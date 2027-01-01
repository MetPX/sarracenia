# This file is part of sarracenia.
# The sarracenia suite is Free and is proudly provided by the Government of Canada
# Copyright (C) Her Majesty The Queen in Right of Canada, 2008-2020
#
# Sarracenia repository: https://github.com/MetPX/sarracenia
# Documentation: https://github.com/MetPX/sarracenia
#
########################################################################
#  This program is free software; you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation; version 2 of the License.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program; if not, write to the Free Software
#  Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA 02111-1307  USA
#
#

# the real AMQP library... not this one...
import amqp
import copy
import json
import uuid

import logging

import re

import sarracenia
from sarracenia.postformat import PostFormat
from sarracenia.moth import Moth
from sarracenia.interruptible_sleep import interruptible_sleep
import os
import ssl

import time
from urllib.parse import unquote

logger = logging.getLogger(__name__)
"""
amqp_ss_maxlen 

the maximum length of a "short string", as per AMQP protocol, in bytes.

"""
amqp_ss_maxlen = 255

default_options = {
    'auto_delete': False,
    'batch': 25,
    'durable': True,
    'exchange': 'default',
    'exchangeDeclare': True,
    'expire': None,
    'logLevel': 'info',
    'persistent': True,
    'prefetch': 25,
    'queueBind': True,
    'queueDeclare': True,
    'reset': False,
    'subtopic': [],
    'messageDebugDump': False,
    'topicPrefix': ['v03'],
    'vhost': '/',
}



class AMQP(Moth):
    """
       implementation of the Moth API for the amqp library, which is built to talk to rabbitmq brokers in 0.8 and 0.9
       AMQP dialects.

       to allow acknowledgements we map: AMQP' 'delivery_tag' to the 'ack_id'

       additional AMQP specific options:

       exchangeDeclare  - declare exchanges before use.
       queueBind        - bind queue to exchange before use.
       queueDeclare     - declare queue before use.

    """

    def _msgRawToDict(self, raw_msg) -> sarracenia.Message:
        if raw_msg is not None:
            body = raw_msg.body

            if self.o['messageDebugDump']:
                logger.info('raw message start')
                if not ('content_type' in raw_msg.properties):
                    logger.warning('message is missing content-type header')
                if body:
                    logger.info(f'body: type: {type(body)} ({len(body):d} bytes) {body}')
                else:
                    logger.info('had no body')
                if raw_msg.headers:
                    logger.info( f"headers: type: {type(raw_msg.headers)} ({len(raw_msg.headers):d} elements) {raw_msg.headers}" )
                else:
                    logger.info('had no headers')
                if raw_msg.properties:
                    logger.info( f"properties: {raw_msg.properties}" )
                else:
                    logger.info('had no properties')
                if raw_msg.delivery_info: 
                    logger.info( f"delivery info: {raw_msg.delivery_info}" )
                else:
                    logger.info('had no delivery info')
                logger.info('raw message end')



            if type(body) is bytes:
                try:
                    body = raw_msg.body.decode("utf8")
                except Exception as ex:
                    logger.error(
                        f'ignoring message. UTF8 encoding expected. raw message received: {ex}')
                    logger.debug('Exception details: ', exc_info=True)
                    self.channel.basic_ack( raw_msg.delivery_info['delivery_tag'])
                    return None

            if 'content_type' in raw_msg.properties:
                content_type = raw_msg.properties['content_type']
            else:
                content_type = None

            msg = PostFormat.importAny( body, raw_msg.headers, content_type, self.o )
            if not msg:
                logger.error('Decode failed, discarding message')
                self.channel.basic_ack( raw_msg.delivery_info['delivery_tag'])
                return None

            topic = raw_msg.delivery_info['routing_key'].replace(
                '%23', '#').replace('%22', '*')
            msg['exchange'] = raw_msg.delivery_info['exchange']

            msg.deriveSource( self.o )
            msg.deriveTopics( self.o, topic )

            # keep track of which connection and channel the msg came from
            msg['ack_id'] = { 'delivery_tag':  raw_msg.delivery_info['delivery_tag'], 
                              'channel_id':    raw_msg.channel.channel_id, 
                              'connection_id': self.connection_id,
                              'broker':        self.broker,
                            }
            msg['local_offset'] = 0
            msg['_deleteOnPost'] |= set( ['ack_id', 'exchange', 'local_offset', 'subtopic'])
            if not msg.validate():
                if hasattr(self,'channel'):
                    self.channel.basic_ack(msg['ack_id']['delivery_tag'])
                logger.error(f'message acknowledged and discarded: {msg}')
                msg = None
        else:
            msg = None

        return msg

    # length of an AMQP short string (used for headers and many properties)
    amqp_ss_maxlen = 255

    def __init__(self, props, is_subscriber) -> None:
        """
           connect to broker, depending on message_strategy stubborness, remain connected.
           
        """

        super().__init__(props, is_subscriber)

        now = time.time()
        self.last_qDeclare = now
        self.next_connect_time = now
        self.next_connect_failures = 0

        logging.basicConfig(
            format=
            '%(asctime)s [%(levelname)s] %(name)s %(funcName)s %(message)s')

        # update self.o (already set by super().__init__) with AMQP-specific defaults,
        # then re-apply props so they take priority.
        self.o.update(default_options)
        self.o.update(props)

        self.first_setup = True
        self._stop_requested = False

        me = f"{__class__.__module__}.{__class__.__name__}"

        if ('settings' in self.o) and (me in self.o['settings']):
            for s in self.o['settings'][me]:
                self.o[s] = self.o['settings'][me][s]

            if 'logLevel' in self.o['settings'][me]:
                logger.setLevel(self.o['logLevel'].upper())

        # timeout option is a float and default is 0.0. basic_publish wants int or None for no timeout
        try:
            if 'timeout' in self.o and self.o['timeout']:
                self.timeout = int(self.o['timeout'])
            else:
                self.timeout = None
        except Exception as err:
            logger.debug('Set AMQP timeout to None. Exception details: ', exc_info=True)
            self.timeout = None

        self.connection = None
        self.connection_id = None
        self.broker = None
        self.next_message = 0

    def __connect(self, broker) -> bool:
        """
          connect to broker. 
          returns True if connected, false otherwise.
          * side effect: self.channel set to a new channel.

          Expect caller to handle errors.
        """
        if broker.url.hostname:
            host = broker.url.hostname
            if broker.url.port is None:
                if (broker.url.scheme[-1] == 's'):
                    host += ':5671'
                else:
                    host += ':5672'
            else:
                host += f':{broker.url.port}'
        else:
            logger.critical( f"invalid broker specification: {broker} " )
            return False

        # if needed, set the vhost using the broker URL's path
        vhost = self.o['vhost']
        # if the URL path is '/' or '', no vhost is specified and the default vhost from self.o
        # will be used. Otherwise, strip off leading or trailing slashes.
        if broker.url.path != '/' and broker.url.path != '':
            vhost = broker.url.path.strip('/')

        if broker.url.scheme[-1] == 's':
            if self.o['tlsRigour'] == 'lax':
                sslarg = {
                    'cert_reqs' : ssl.CERT_NONE,
                    'ssl_version':  ssl.PROTOCOL_TLS,
                    'server_hostname': None
                }
            elif self.o['tlsRigour'] == 'strict':
                sslarg = {
                      'cert_reqs' : ssl.CERT_REQUIRED,  # aka ssl.VerifyMode
                      'ssl_version':  ssl.PROTOCOL_TLS_CLIENT,
                      #'ciphers': set(ssl.OP_NO_TLSv1|ssl.OP_NO_TLSv1_1),
                      'server_hostname': broker.url.hostname
                }
            else:
                sslarg = True 
        else:
            sslarg=False
        
        self.connection = amqp.Connection(host=host,
                                          userid=broker.url.username,
                                          password=broker.url.password,
                                          login_method=broker.login_method,
                                          virtual_host=vhost,
                                          ssl=sslarg,
                                          client_properties={'product':'MetPX Sarracenia (sr3)',
                                                             'product_version':sarracenia.__version__,
                                                            },
                                          connect_timeout=self.timeout,
                                          read_timeout=self.timeout,
                                          write_timeout=self.timeout,
                                          )
        self.connection_id = str(uuid.uuid4()) + ("_sub" if self.is_subscriber else "_pub")
        self.broker = host + '/' + vhost
        if hasattr(self.connection, 'connect'):
            # check for amqp 1.3.3 and 1.4.9 because connect doesn't exist in those older versions
            self.connection.connect()

        self.management_channel = self.connection.channel(1)
        self.channel = self.connection.channel(2)
        return True

    def metricsReport(self):

        if 'no' in self.o and self.o['no'] < 2 and self.is_subscriber and self.connection and self.connection.connected:
            # control frequency of checks for queue size. hardcoded for now.
            next_time = self.last_qDeclare + 30
            now=time.time()
            if next_time <= now:
                self._queueDeclare(passive=True)
                self.last_qDeclare=now

        super().metricsReport()

        return self.metrics

    def _queueDeclare(self,passive=False) ->  int:

        subscription=self.o['subscriptions'][self.o['subscription_index']]
        queue=subscription['queue']
        broker = subscription['broker']

        if 'mismatch' in queue and queue['mismatch']:
           logger.critical( f"configuration invalid. Cannot change {queue['mismatch']} queue properties without a cleanup.")
           logger.critical( f" used to have: {self.o['old_subscriptions']} " )
           return -2

        try:
            # from sr_consumer.build_connection...
            if not self.connection or not self.connection.connected:
                if not self.__connect(broker):
                    logger.critical('could not connect to {str(broker)}')
                    if hasattr(self,'metrics'):
                        self.metrics['brokerQueuedMessageCount'] = -2
                    return -2

            #FIXME: test self.first_setup and props['reset']... delete queue...
            broker_str = str(broker)

            if queue['declare'] and queue['name']:

                args = {}
                if 'expire' in queue and queue['expire'] is not None :
                    x = int(queue['expire'] * 1000)
                    if x > 0: args['x-expires'] = x
                if 'messageAgeMax' in self.o and self.o['messageAgeMax']:
                    x = int(self.o['messageAgeMax'] * 1000)
                    if x > 0: args['x-message-ttl'] = x
                if 'type' in queue and queue['type'] is not None:
                    x = queue['type']
                    if x in ['classic', 'quorum', 'stream']: args['x-queue-type'] = x
                # values in amqp_queue_args will override any values that were just set above
                if 'amqp_queue_args' in queue and queue['amqp_queue_args'] is not None:
                    args.update(queue['amqp_queue_args'])

                #FIXME: convert expire, message_ttl to proper units.
                if self.o['dry_run']:
                    logger.info( f"queue declare (dry run) {queue['name']} (as: {broker_str}) " )
                    msg_count=0
                else:
                    qname, msg_count, consumer_count = self.management_channel.queue_declare(
                        queue['name'],
                        passive=passive,
                        durable=queue['durable'],
                        exclusive=False,
                        auto_delete=queue['auto_delete'],
                        nowait=False,
                        arguments=args)
                    if not passive:
                        logger.info( f"queue declared {queue['name']} (as: {broker_str}), (messages waiting: {msg_count})" )

                if hasattr(self,'metrics'):
                   self.metrics['brokerQueuedMessageCount'] = msg_count
                return msg_count

        except Exception as err:
            logger.error(
                    f'connecting to: {queue["name"]}, durable: {queue["durable"]}, expire: {queue["expire"]}, auto_delete={queue["auto_delete"]}'
                )
            logger.error( f"failed queue declare to {broker.url.hostname}: {err}" )
            logger.debug('Exception details: ', exc_info=True)

        if hasattr(self,'metrics'):
            self.metrics['brokerQueuedMessageCount'] = -1

        return -1

    def getSetup(self) -> None:
        """
        Setup so we can get messages.

        if message_strategy is stubborn, will loop here forever.
             connect, declare queue, apply bindings.
        """

        if self._stop_requested:
            return

        elif 'broker' not in self.o or self.o['broker'] is None:
            logger.critical( f"no broker given" )
            return

        subscription=self.o['subscriptions'][self.o['subscription_index']]
        queue=subscription['queue']
        broker=subscription['broker']

        start = time.time()
        if start < self.next_connect_time:
            if start > self.next_message:
                logger.critical( f"too soon to connect again to {str(broker)} index={self.o['subscription_index']} will try in: {self.next_connect_time-start:.2f} seconds" )
                self.next_message=start+5
            return

        # It does not really matter how it fails, the recovery approach is always the same:
        # tear the whole thing down, and start over.
        try:
            # from sr_consumer.build_connection...
            if not self.__connect(broker):
                self.setEbo(start)
                self.connection = None
                return
            
            if self.o['prefetch'] != 0:
                # using global False because RabbitMQ Quorum Queues don't support Global QoS, issue #1233
                self.channel.basic_qos(0, queue['prefetch'], False)

            # only first/lead instance needs to declare a queue and bindings.
            if 'no' in self.o and self.o['no'] >= 2:
                self.metricsConnect()
                self.next_connect_failures = 0
                return

            #logger.info('getSetup connected to {}'.format(self.o['broker'].url.hostname) )

            #FIXME: test self.first_setup and props['reset']... delete queue...
            broker_str = str(broker)

            # from Queue declare
            msg_count = self._queueDeclare()
            
            if msg_count == -2: return

            if queue['bind'] and queue['name']:
                for b in subscription['bindings']:
                    #exchange, prefix, subtopic = tup
                    if 'exchange' in b:
                        exchange = b['exchange'] 
                    else:
                        logger.critical( f" cannot bind! AMQP v0.9 requires an exchange setting " )
                        exchange=None

                    prefix= b['prefix'] if 'prefix' in b else None
                    topic = b['topic']

                    if self.o['dry_run']:
                        logger.info( f"binding (dry run) {queue['name']} with {topic} to {exchange} (as: {broker_str}) "  )
                    else:
                        logger.info( f"binding {queue['name']} with {topic} to {exchange} (as: {broker_str})" )
                        if exchange:
                            self.management_channel.queue_bind(queue['name'], exchange, topic)

                for b in subscription['bindings_to_remove']:
                    if 'exchange' in b:
                        exchange = b['exchange'] 
                    else:
                        logger.critical( f" cannot bind! AMQP v0.9 requires an exchange setting " )
                    prefix= b['prefix'] if 'prefix' in b else None
                    topic = b['topic']
                    if self.o['dry_run']:
                        logger.info( f"unbinding (dry run) {queue['name']} with {topic} from {exchange} (as: {broker_str}) "  )
                    else:
                        logger.info( f"unbinding {queue['name']} with {topic} from {exchange} (as: {broker_str})" )
                        if exchange:
                            self.management_channel.queue_unbind(queue['name'], exchange, topic)


            # Setup Successfully Complete!
            self.metricsConnect()
            self.next_connect_failures = 0
            logger.debug('getSetup ... Done!')
            return

        except Exception as err:
            logger.error(
                f'connecting to: {queue["name"]}, durable: {queue["durable"]}, expire: {queue["expire"]}, auto_delete={queue["auto_delete"]}'
            )
            logger.error( f"failed connection to {str(broker)}: {err}" )
            logger.debug('Exception details: ', exc_info=True)
            self.setEbo(start)
            self.connection = None


    def putSetup(self) -> None:

        if self._stop_requested:
            return

        start = time.time()

        if start < self.next_connect_time:
            if start > self.next_message :
                logger.critical( f"too soon to connect to {str(self.o['broker'])}. Will try again in: {self.next_connect_time-start:.2f} seconds" )
                self.next_message=start+5
            return

        # It does not really matter how it fails, the recovery approach is always the same:
        # tear the whole thing down, and start over.
        try:
            if self.o['broker'] is None:
                logger.critical( f"no broker given" )
                return

            if not self.__connect(self.o['broker']):
                self.setEbo(start)
                self.connection = None
                return

            # transaction mode... confirms would be better...
            self.channel.tx_select()
            broker_str = str(self.o['broker'])

            logger.debug('putSetup ... 1. connected to %s', broker_str)

            if self.o['exchangeDeclare']:
                logger.debug(f"putSetup ... 1. declaring {self.o['exchange']}")
                if type(self.o['exchange']) is not list:
                    self.o['exchange'] = [self.o['exchange']]
                for x in self.o['exchange']:
                    if self.o['dry_run']:
                        logger.info( f"exchange declare (dry run): {x} (as: {broker_str})" )
                    else:
                        self.channel.exchange_declare(
                            x,
                            'topic',
                            auto_delete=self.o['auto_delete'],
                            durable=self.o['durable'])
                        logger.info(f'exchange declared: {x} (as: {broker_str})')

            # Setup Successfully Complete!
            self.metricsConnect()
            self.next_connect_failures = 0
            logger.debug('putSetup ... Done!')

        except Exception as err:
            logger.error(
                "failed to connect or declare exchanges {}@{} on {}: {}"
                .format(self.o['exchange'], self.o['broker'].url.username,
                        self.o['broker'].url.hostname, err))
            logger.debug('Exception details: ', exc_info=True)
            self.setEbo(start)
            self.connection=None
            self.close()

    def putCleanUp(self) -> None:

        try:
            for x in self.o['exchange']:
                try:
                    if self.o['dry_run']:
                        logger.info(f"deleted exchange (dry run): {x} (if unused)")
                    else:
                        if hasattr(self,'channel'):
                            self.channel.exchange_delete(x, if_unused=True)
                        logger.info(f"deleted exchange: {x}")
                except amqp.exceptions.PreconditionFailed as err:
                    err_msg = str(err).replace("Exchange.delete: (406) PRECONDITION_FAILED - exchange ", "")
                    logger.warning(f"failed to delete exchange: {err_msg}")
        except Exception as err:
            logger.error( f"failed on {str(self.o['broker'])} with {err}" ) 
            logger.debug('Exception details: ', exc_info=True)

    def getCleanUp(self) -> None:

        if not 'subscriptions' in self.o:
            return 

        s=self.o['subscriptions'][self.o['subscription_index']]
        q=s['queue']
        try:
            if self.o['dry_run']:
                logger.info(f"deleting queue (dry run) {q['name']}" )
            else:
                logger.info(f"deleting queue {q['name']}" )
                if hasattr(self,'channel'):
                    self.channel.queue_delete(q['name'])
        except Exception as err:
            logger.error( f"failed to {str(s['broker'])} with {err}" )
            logger.debug('Exception details: ', exc_info=True)

    def newMessages(self, wait_time=0.1) -> list:
        """ Args:
                wait_time (float): maximum time in seconds to wait for a new message.
        """
        if not self.is_subscriber:  #build_consumer
            logger.error("getting from a publisher")
            return []

        ml = []
        m = self.getNewMessage(wait_time=wait_time)
        if m is not None:
            fetched = 1
            ml.append(m)
            while fetched < self.o['batch']:
                # using a short wait time here, if we have *some* messages already, no need
                # to wait a long time to get a full batch, just return what we already have.
                m = self.getNewMessage(wait_time=0.01)
                if m is None:
                    break
                ml.append(m)
                fetched += 1

        return ml

    def getNewMessage(self, wait_time=0.1) -> sarracenia.Message:
        """ Retrieve a new message using AMQP basic.get (polling for messages one at a time).
            Args:
                wait_time (float): ignored for basic.get.
        """

        if not self.is_subscriber:  #build_consumer
            logger.error("getting from a publisher")
            return None

        subscription=self.o['subscriptions'][self.o['subscription_index']]
        queue=subscription['queue']
    
        try:
            if not self.connection:
                self.getSetup()

            if (not hasattr(self,'channel')) or (not hasattr(self,'connection')) or not self.connection:
                return None

            raw_msg = self.channel.basic_get(queue['name'])
            if (raw_msg is None) and (self.connection.connected):
                return None
            else:
                self.metrics['rxByteCount'] += len(raw_msg.body)
                try: 
                    msg = self._msgRawToDict(raw_msg)
                    msg['subscription_index'] = self.o['subscription_index']
                    msg['_deleteOnPost'] |= set( ['subscription_index'] )
                except Exception as err:
                    logger.error(f"message decode failed. raw message: {raw_msg.body}" )
                    logger.debug('Exception details: ', exc_info=True)
                    msg = None
                if msg is None:
                    self.metrics['rxBadCount'] += 1
                    return None
                else:
                    self.metrics['rxGoodCount'] += 1
                self.metrics['rxLast'] = sarracenia.nowstr()
                if hasattr(self.o, 'fixed_headers'):
                    for k in self.o.fixed_headers:
                        msg[k] = self.o.fixed_headers[k]

                logger.debug('new msg: %s', msg)
                return msg
        except Exception as err:
            logger.warning(f"failed {queue['name']}: {err}")
            logger.debug('Exception details: ', exc_info=True)

        if not self.o['message_strategy']['stubborn']:
            return None

        logger.warning('lost connection to broker')
        self.close()
        time.sleep(1)
        return None

    def ack(self, m: sarracenia.Message) -> bool:
        """
           do what you need to acknowledge that processing of a message is done.
           NOTE: AMQP delivery tags (we call them ack_id) are scoped per channel. "Deliveries must be 
           acknowledged on the same channel they were received on. Acknowledging on a different channel 
           will result in an "unknown delivery tag" protocol exception and close the channel."
        """
        if not self.is_subscriber:  #build_consumer
            logger.error("getting from a publisher")
            return False

        # silent success. retry messages will not have an ack_id, and so will not require acknowledgement.
        if not 'ack_id' in m:
            #logger.warning( f"no ackid present" )
            return True

        # when the connection/channel/broker doesn't match the current, don't attempt to ack, it will fail
        if (m['ack_id']['connection_id'] != self.connection_id
            or m['ack_id']['channel_id'] != self.channel.channel_id
            or m['ack_id']['broker'] != self.broker):
            logger.warning(f"failed for {m['ack_id']}. Does not match the current connection {self.connection_id}," +
                           f" channel {self.channel.channel_id} or broker {self.broker}")
            del m['ack_id']
            m['_deleteOnPost'].remove('ack_id')
            return False
        
        try:
            if hasattr(self, 'channel'): 
                self.channel.basic_ack(m['ack_id']['delivery_tag'])
                del m['ack_id']
                m['_deleteOnPost'].remove('ack_id')
                return True
            else:
                logger.warning(f"Can't ack {m['ack_id']}, don't have a channel")
                del m['ack_id']
                m['_deleteOnPost'].remove('ack_id')
            
        except Exception as err:
            logger.warning(f"failed for tag: {m['ack_id']}: {err}")
            logger.debug('Exception details: ', exc_info=True)
            # No point in trying to ack again if the connection is broken
            del m['ack_id']
            m['_deleteOnPost'].remove('ack_id')
            self.close()

        return False
            
    def putNewMessage(self,
                      message: sarracenia.Message,
                      content_type: str = 'application/json',
                      exchange: str = None ) -> bool:
        """
        put a new message out, to the configured exchange by default.
        """

        if self.is_subscriber:  #build_consumer
            logger.error("publishing from a consumer")
            return False

        # Check connection and channel status, try to reconnect if not connected
        if (not self.connection) or (not self.connection.connected) or (not self.channel.is_open):
            try:
                self.close()
                self.putSetup()
                if (not self.connection) or (not self.connection.connected) or (not self.channel.is_open):
                    return False
            except Exception as err:
                logger.warning(f"failed, connection was closed/broken and could not be re-opened {exchange}: {err}")
                logger.debug('Exception details: ', exc_info=True)
                return False

        # Shallow copy: only top-level keys are deleted (_deleteOnPost), nested dicts are read-only
        # copy.copy(message) produces a sarracenia.Message object
        body = copy.copy(message)

        if 'format' in self.o:
            version=self.o['format']
        else:
            version = body['_format']


        if '_deleteOnPost' in body:
            # FIXME: need to delete because building entire JSON object at once.
            # makes this routine alter the message. Ideally, would use incremental
            # method to build json and _deleteOnPost would be a guide of what to skip.
            # library for that is jsonfile, but not present in repos so far.
            for k in body['_deleteOnPost']:
                if k in body:
                    del body[k]
            del body['_deleteOnPost']

        if not exchange:
            if (type(self.o['exchange']) is list):
                if (len(self.o['exchange']) > 1):
                    if ( 'exchangeSplit' in self.o) and self.o['exchangeSplit'] > 1:
                        exchange = self.o['exchange'][self.splitPick(message)]
                    else:
                        logger.error(
                            f"do not know which exchange to publish to: {self.o['exchange']}")
                        return False
                else:
                    exchange = self.o['exchange'][0]
            else:
                exchange = self.o['exchange']

        if 'messageAgeMax' in self.o and self.o['messageAgeMax']:
            ttl = "%d" * int(
                sarracenia.durationToSeconds(self.o['messageAgeMax']) * 1000)
        else:
            ttl = "0"
        
        if 'persistent' in self.o:
            deliv_mode = 2 if self.o['persistent'] else 1
        else:
            deliv_mode = 2

        raw_body, headers, content_type = PostFormat.exportAny( body, version, self.o['topicPrefix'], self.o )

        topic = '.'.join(headers['topic'])
        topic = topic.replace('#', '%23')
        topic = topic.replace('*', '%22')

        if len(topic) >= 255:  # ensure topic is <= 255 characters
            logger.error("message topic too long, truncating")
            mxlen = amqp_ss_maxlen
            while (topic.encode("utf8")[mxlen - 1] & 0xc0 == 0xc0):
                mxlen -= 1
            topic = topic.encode("utf8")[0:mxlen].decode("utf8")

        if self.o['messageDebugDump']:
            logger.info( f"raw message body: version: {version} type: {type(raw_body)} {raw_body} " )
            logger.info(f"raw message headers: type: {type(headers)} value: {headers}")

        if not 'posts' in message: 
            message['posts'] = []
        message['posts'].append( { 'broker':str(self.o['broker']), 'topic': topic, 'exchange':exchange } ) 
        message['_deleteOnPost'] |= set( ['posts'] )
        del headers['topic']

        if headers :  
            for k in headers:
                if (type(headers[k]) is str) and (len(headers[k]) >=
                                                      amqp_ss_maxlen):
                    logger.error(f"message header {k} too long, dropping")
                    continue

        AMQP_Message = amqp.Message(raw_body,
                                        content_type=content_type,
                                        application_headers=headers,
                                        expire=ttl,
                                        delivery_mode=deliv_mode)
        self.metrics['txByteCount'] += len(raw_body) 
        if headers:
            self.metrics['txByteCount'] += len(''.join(str(headers)))
        self.metrics['txLast'] = sarracenia.nowstr()

        body=raw_body
        ebo = 1
        try:
            logger.debug('trying to publish body: %s headers: %s to %s under: %s ', body, headers, exchange, topic)
            self.channel.basic_publish(AMQP_Message, exchange, topic, timeout=self.timeout)
            self.channel.tx_commit()
            logger.debug(f"published body: {body} headers: {headers} to {exchange} under: {topic} ")
            self.metrics['txGoodCount'] += 1
            return True  # no failure == success :-)

        except Exception as err:
            logger.warning(f"failed {exchange}: {err}")
            logger.debug('Exception details: ', exc_info=True)

            self.metrics['txBadCount'] += 1
            # Issue #466: commenting this out until message_strategy stubborn is working correctly (Issue #537)
            # Always return False when an error occurs and use the DiskQueues to retry, instead of looping. This should
            # eventually be configurable with message_strategy stubborn
            # if True or not self.o['message_strategy']['stubborn']:
            #     return False

            self.close()
            return False # instead of looping

    def close(self) -> None:
        try:
            if self.connection:
                self.connection.collect()
                self.connection.close()

        except Exception as err:
            logger.error(f"sr_amqp/close 2: {err}")
            logger.debug("sr_amqp/close 2 Exception details:", exc_info=True)
        # FIXME toclose not useful as we don't close channels anymore
        self.metricsDisconnect()
        self.connection = None
        self.connection_id = None
        self.broker = None
