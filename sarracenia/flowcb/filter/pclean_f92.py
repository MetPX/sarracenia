""" msg_pclean_f90 module: second file propagation test for Sarracenia components (in flow test)
"""

from difflib import Differ
import filecmp
import logging
import os
import random

from sarracenia.flowcb.pclean import PClean
from sarracenia import timestr2flt, nowflt

logger = logging.getLogger(__name__)


class PClean_F92(PClean):
    """ This plugin that manage the removal of every file

     - it fails if one removal failed
    """
    def after_accept(self, worklist):
        import os

        logger.info(f"start len(worklist.incoming) = {len(worklist.incoming)}")

        outgoing = []

        #print( f" {self.all_fxx_dirs=}  {self.all_fxx_hlink_dirs=} " )
        #fxx_dirs = self.all_fxx_dirs[1:2] + self.all_fxx_dirs[6:]
        fxx_dirs = [ self.all_fxx_hlink_dirs[0] ] + self.all_fxx_dirs[2:] +  [ self.all_fxx_hlink_dirs[4] ] 
        #print( f" {fxx_dirs=} "  )

        for msg in worklist.incoming:
            result = True
            ext = self.get_extension('/' + msg['relPath'])
            logger.info( f"relPath={msg['relPath']} ext: {ext} in {self.test_extension_list} ?" )

            if ext in self.test_extension_list:
                f20_path = '/' + msg['relPath'].replace(
                    f"{self.all_fxx_dirs[1]}/", self.all_fxx_dirs[0])
                f20_path = f20_path.replace(ext, '')
                try:
                    os.unlink(f20_path)
                    logger.info(f"unlinked 1: {f20_path}")
                except FileNotFoundError as err:
                    logger.error(f"could not unlink 1 in {f20_path}: {err}")
                    logger.debug("Exception details:", exc_info=True)
                    result = False

                
                path_dict = self.build_path_dict(fxx_dirs,
                                                 '/' + msg['relPath'])
                for fxx_dir, path in path_dict.items():
                    try:
                        os.unlink(path)
                        logger.info(f"unlinked 2: {path}")
                        if ext != '.moved':
                            os.unlink(path.replace(ext, ''))
                            logger.info(f"unlinked 3: {path.replace(ext, '')}")
                    except OSError as err:
                        logger.error(f"could not unlink 2or3 in {fxx_dir}: {err}")
                        logger.debug("Exception details:", exc_info=True)
                        result = False
            if result:
                logger.debug('passing to pclean_f92')
                outgoing.append(msg)
            else:
                worklist.rejected.append(msg)

        worklist.incoming = outgoing
        logger.info(f"len(worklist.incoming) = {len(worklist.incoming)}")
        logger.info(f"len(worklist.rejected) = {len(worklist.rejected)}")



if __name__ == '__main__':
    import types
    k=PClean_F92([]);
    worklist = types.SimpleNamespace()
    worklist.ok = []
    worklist.incoming = []
    worklist.failed = []
    worklist.rejected = []
  
    k.after_accept(worklist)

