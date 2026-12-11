""" msg_pclean module: base module for propagation tests and cleanup for Sarracenia components (in flow test)
    Used by https://github.com/MetPX/sr_insects test suite for CI/CD.
"""

import logging

from sarracenia import timestr2flt, nowflt
from sarracenia.flowcb import FlowCB

logger = logging.getLogger(__name__)


class PClean(FlowCB):
    """ Base plugin class that is used in shovel pclean_f9x:

     - it checks if the propagation was ok.
     - it randomly set a test in the watch f40.conf for propagation
     - it posts the product again (more test in shovel clean_f91) which is propagated too
     - it remove the original product

    It also uses a file delay to tolerate a maximum lag for the test

    The posted message contains a tag in the header for the test performed which is the extension used for the test
    """
    def __init__(self, options):
        super().__init__(options,logger)
        self.test_extension_list = ['.slink', '.hlink', '.moved']
        self.ext_key = 'pclean_ext'
        self.ext_count = 0
        # no hardlink support, so hlinks cannot be searched for here.
        self.all_fxx_dirs = [
            '',  # (w)ritten by: sarra f20
            'sent_by_tsource2send',  # w: sender f50, (r)read by: post2_f61 
            'posted_by_shim',  # w: shim f63, 
            'posted_by_srpost_test2',  # w: subscribe ftp_f70
        ]  
        logger.info("Harlink support included")
        self.all_fxx_hlink_dirs = [
            'downloaded_by_sub_amqp',  # (w)ritten by: subscribe amqp f30, (r)ead: watch/f50, poll/f62  
            'downloaded_by_sub_rabbitmqtt',  # w: subscribe mqtt f30
            'downloaded_by_sub_u',  # w: subscribe sub_u f60
            'downloaded_by_sub_cp',  # w: subscribe sub_cp f61
            'recd_by_srpoll_test1' # w: subscribe q_f71
        ]

    def build_path_dict(self, fxx_dirs, relpath, ext=''):
        """ This build paths necessary to pclean tests

        It is a subset of all flow test path based on fxx download directory provided.

        :param root: usually the sarra dev doc root directory
        :param fxx_dirs: a list of the flow test directory needed
        :param relpath: the relative path of the file (starting with the date) without the forward slash
        :param ext: the extension from the extension test (optional)
        :return: a dictionnary of all paths built
        """
        results = {}
        for fxx_dir in fxx_dirs:
            results[f"{fxx_dir}{ext}"] = relpath.replace(
                self.all_fxx_hlink_dirs[0], fxx_dir)
        return results

    def get_extension(self, relpath):
        """ Check whether the extension is in the header

        :param msg: the msg used for the test
        :return: the value corresponding to the extension key in the msg header
        """
        from pathlib import Path

        return Path(relpath).suffix
