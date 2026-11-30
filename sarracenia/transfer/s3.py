# This file is part of sarracenia.
# The sarracenia suite is Free and is proudly provided by the Government of Canada
# Copyright (C) Her Majesty The Queen in Right of Canada, 2008-2021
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

import logging
import os
import sarracenia
import sys
import paramiko
import stat
import json

from sarracenia.transfer import Transfer

import boto3, botocore
from boto3.s3.transfer import TransferConfig

logger = logging.getLogger(__name__)


class S3(Transfer):
    """
    Simple Storage Service (S3)  ( https://en.wikipedia.org/wiki/Amazon_S3 ) 


    built with: 
        boto3's S3 client (https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3.html)
    """

    #  ----------------------- MAGIC METHODS ----------------------

    def __init__(self, proto, options):

        super().__init__(proto, options)

        logger.debug("sr_s3 __init__")

        self.o.add_option('s3_get_sr3_metadata', 'flag', False)

        self.s3_client_config = botocore.config.Config(
                user_agent_extra= 'Sarracenia/' + sarracenia.__version__
            )

        self.s3_transfer_config = TransferConfig()
        if hasattr(self.o, 'byteRateMax'):
            self.s3_transfer_config.max_bandwidth = self.o.byteRateMax


        self.__init()
    

    ##  --------------------- PRIVATE METHODS ---------------------
        
    def __init(self):
        Transfer.init(self)

        logger.debug("sr_s3 __init")
        self.connected = False
        self.client = None
        self.details = None
        self.seek = True
        self.sendTo = None

        self.bucket = None
        self.access_point_name = None
        self.client_args = {}

        self.path = ""
        self.cwd = ""

        self.entries = {}

        self._Metadata_Key = 'sarracenia_v3'

    def __credentials(self) -> bool:
        logger.debug('%s', self.sendTo)

        try:
            ok, details = self.o.credentials.get(self.sendTo)
            if details:
                url = details.url

            # handle Access Point ARN URLs: s3://arn:aws:s3:<region>:<account-id>:accesspoint/<access-point-name>
            netloc = url.netloc.rsplit('@', 1)[-1]
            if netloc.startswith('arn:') and ':accesspoint/' in details.url.geturl():
                # first part of the path is the Access Point name
                path_parts = url.path.lstrip('/').split('/', 1)
                self.bucket = netloc + '/' + path_parts[0]
                self.access_point_name = path_parts[0]
            # normal s3://bucket-name or ARN s3://arn:aws:s3:::bucket-name
            else:
                self.bucket = details.url.hostname
                self.access_point_name = None

            if url.username != '':
                self.client_args['aws_access_key_id'] = url.username
            if url.password != '':
                self.client_args['aws_secret_access_key'] = url.password
            if hasattr(details, 's3_session_token'):
                self.client_args['aws_session_token'] = details.s3_session_token
            if hasattr(details, 's3_endpoint'):
                self.client_args['endpoint_url'] = details.s3_endpoint
            # equivalent to --no-sign-request with the s3 CLI
            if hasattr(details, 's3_anonymous') and details.s3_anonymous:
                self.s3_client_config = self.s3_client_config.merge(
                                            botocore.config.Config(signature_version=botocore.UNSIGNED))

            return True

        except:
            logger.error(f"sr_s3/credentials: unable to get credentials for {self.sendTo}")
            logger.debug('Exception details: ', exc_info=True)

        return False
    

    ##  ---------------------- PUBLIC METHODS ---------------------

    def cd(self, path):
        logger.debug('sr_s3 cd %s', path)
        self.cwd = os.path.dirname(path)
        self.path = path.strip('/') + "/"

        # when using Access Point, the AP name is already in self.bucket so remove it from the path
        if self.access_point_name is not None:
            if self.path.startswith(self.access_point_name + '/'):
                self.path = self.path[len(self.access_point_name)+1 : ]
            elif self.path == self.access_point_name:
                self.path = ''

    def cd_forced(self, path):
        self.cd(path)

    def check_is_connected(self) -> bool:
        logger.debug("sr_s3 check_is_connected")

        if not self.connected:
            return False

        if self.sendTo != self.o.sendTo:
            self.close()
            return False

        return True

    def chmod(self, perms):
        logger.debug('sr_s3 chmod %s', perms)
        return
        
    def close(self):
        logger.debug("sr_s3 close")
        self.connected = False
        self.client = None
        self.sendTo = None
        self.access_point_name = None
        return

    def connect(self) -> bool:
        logger.debug("creating boto3 client")

        self.sendTo = self.o.sendTo

        self.__credentials()

        try:
            self.client = boto3.client('s3', config=self.s3_client_config, **self.client_args)
            
            # does the bucket exist?
            exists = False
            response = None
            try:
                response = self.client.head_bucket(Bucket=self.bucket)
                exists = True
                logger.debug('bucket exists: %s', response)
            except botocore.exceptions.ClientError as e:
                status_code = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
                # 403 Forbidden means that we don't have permission to head_bucket, but the bucket
                # may actually exist, and we might still be able to download files from it. If we
                # get 403, assume the bucket exists and do not try to create it below.
                if status_code == 403:
                    logger.warning(f"Cannot determine if bucket {self.bucket} exists: {e}")
                    # this response should give us the region
                    if 'x-amz-bucket-region' in e.response.get("ResponseMetadata", {}).get("HTTPHeaders", ""):
                        response = e.response
                    exists = True
                elif status_code == 404:
                    logger.debug(f"Bucket {self.bucket} does not exist: {e}")
                    exists = False
                else:
                    logger.warning(f"Unknown error when checking if bucket {self.bucket} exists: {e}")
                    logger.debug("Exception details:", exc_info=True)
                    exists = False
            
            # try to create the bucket if it doesn't exist
            if not exists:
                try:
                    # TODO: should support other parameters like ACL, etc.
                    self.client.create_bucket(Bucket=self.bucket)
                    response = self.client.head_bucket(Bucket=self.bucket)
                    logger.info(f"bucket {self.bucket} was created successfully")
                    exists = True
                except Exception as e:
                    logger.error(f"cannot access bucket {self.bucket}. {e} ({response})")
                    logger.debug("Exception details:", exc_info=True)

            if exists and response is not None:
                try:
                    loc = response['ResponseMetadata']['HTTPHeaders']['x-amz-bucket-region']
                except:
                    loc = 'Unknown Location'
                logger.info(f"Connected to bucket {self.bucket} in {loc}")
                self.connected = True

            return exists

        except botocore.exceptions.ClientError as e:
            logger.error(f"unable to establish boto3 connection: {e}")
        except botocore.exceptions.NoCredentialsError as e:
            logger.error(f"unable to establish boto3 connection, no credentials: {e}")
        except Exception as e:
            logger.error(f"Something else happened: {e}", exc_info=True)
            
        return False 

    def delete(self, path):
        logger.debug('deleting %s', path)
        self.client.delete_object(Bucket=self.bucket, Key=path)

    def get(self,
            msg,
            remote_file,
            local_file,
            remote_offset=0,
            local_offset=0,
            length=0, exactLength=False) -> int:
        
        logger.debug('sr_s3 get; self.bucket: %s , self.path: %s', self.bucket, self.path)

        file_key = self.path + remote_file
        logger.debug('get s3://%s/%s to %s', self.bucket, file_key, local_file)

        self.client.download_file(Bucket=self.bucket, Key=file_key, Filename=local_file, Config=self.s3_transfer_config)

        rw_length = os.stat(local_file).st_size

        return rw_length

    def getcwd(self):
        if self.client:
            return self.cwd
        else:
            return None
    
    def ls(self):
        logger.debug('ls-ing items in %s/%s', self.bucket, self.path)

        self.entries = {}

        paginator = self.client.get_paginator('list_objects_v2')
        page_iterator  = paginator.paginate(Bucket=self.bucket, Prefix=self.path, Delimiter='/')

        for page in page_iterator:
            if 'Contents' in page:
                for obj in page['Contents']:
                    filename = obj['Key'].replace(self.path, '', 1)
                    if filename == "":
                        continue
                    
                    entry = paramiko.SFTPAttributes()

                    # this is very slow and not needed most of the time, so it's disabled by default
                    if getattr(self.o, 's3_get_sr3_metadata', False):
                        obj_metadata = self.client.head_object(Bucket=self.bucket, Key=obj['Key'])['Metadata']
                        if self._Metadata_Key in obj_metadata:
                            sr_metadata = json.loads(obj_metadata[self._Metadata_Key])
                            entry.sr_mtime = sr_metadata['mtime']
                            entry.sr_identity = sr_metadata['identity']
                    
                    if 'LastModified' in obj:
                        t = obj["LastModified"].timestamp()
                        entry.st_atime = t
                        entry.st_mtime = t
                    if 'Size' in obj:
                        entry.st_size = obj['Size']
                        
                    
                    entry.st_mode = 0o644

                    self.entries[filename] = entry

            if 'CommonPrefixes' in page:
                for prefix in page['CommonPrefixes']:
                    logger.debug('Found folder %s', prefix['Prefix'])

                    filename = prefix['Prefix'].replace(self.path, '', 1).rstrip("/")
                    if filename == "":
                        continue

                    entry = paramiko.SFTPAttributes()
                    entry.st_mode = 0o755 | stat.S_IFDIR
        
                    self.entries[filename] = entry

        logger.debug('self.entries=%s', self.entries)
        return self.entries
    
    def mkdir(self, remote_dir):
        logger.debug('mkdir %s; %s', remote_dir, self.path)
        return

    def put(self,
            msg,
            local_file,
            remote_file,
            local_offset=0,
            remote_offset=0,
            length=0) -> int:
        logger.debug('sr_s3 put; %s %s', local_file, remote_file)

        file_key = self.path + remote_file
        logger.debug('put %s to s3://%s/%s', local_file, self.bucket, file_key)
        logger.debug('msg=%s', msg)

        extra_args = {
            'Metadata': {
                self._Metadata_Key: json.dumps({
                        'identity': msg['identity'],
                        'mtime': msg['mtime'],
                    })
            }
        }

        # upload
        try:
            self.client.upload_file( Filename=local_file, Bucket=self.bucket, Key=file_key, Config=self.s3_transfer_config, ExtraArgs=extra_args)

            write_size = self.client.get_object_attributes(Bucket=self.bucket, Key=file_key, ObjectAttributes=['ObjectSize'])['ObjectSize']
            return write_size
        except Exception as e:
            logger.error(f"Something went wrong with the upload: {e}", exc_info=True)
            return -1

    def registered_as() -> list:
        return ['s3']
    
    def rename(self, remote_old, remote_new):
        logger.debug('remote_old=%s; remote_new=%s', remote_old, remote_new)
        self.client.copy_object(Bucket=self.bucket, CopySource=self.bucket + "/" + remote_old, Key=remote_new)
        self.client.delete_object(Bucket=self.bucket, Key=remote_old)
    
    def rmdir(self, path):
        logger.debug('%s', path)
        paginator = self.client.get_paginator('list_objects_v2')
        pages = paginator.paginate(Bucket=self.bucket, Prefix=path + "/")

        delete_us = dict(Objects=[])
        for item in pages.search('Contents'):
            delete_us['Objects'].append(dict(Key=item['Key']))

            # flush once aws limit reached
            if len(delete_us['Objects']) >= 500:
                self.client.delete_objects(Bucket=self.bucket, Delete=delete_us)
                delete_us = dict(Objects=[])

        # flush rest
        if len(delete_us['Objects']):
            self.client.delete_objects(Bucket=self.bucket, Delete=delete_us)

    def umask(self):
        logger.debug("umask")
        return
