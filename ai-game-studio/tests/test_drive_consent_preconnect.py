"""End-to-end original consent controller + patched local page, synthetic subprocess only."""
import concurrent.futures, http.client, importlib.util, os
from pathlib import Path
import socket, sys, tempfile, time, unittest
from urllib.parse import urlsplit

F=Path(__file__).resolve().parents[1];sys.path.insert(0,str(F/'scripts'))
import drive_ui
def wait_for(p):
    end=time.monotonic()+2
    while time.monotonic()<end:
        if p.exists() and p.stat().st_size:return
        time.sleep(.01)
    raise AssertionError('fixture handoff did not become ready')

class Consent(unittest.TestCase):
    def test_finished_mount_cleanup_returns_while_browser_preconnect_is_open(self):
        path=F/'scripts/drive_consent.py'
        spec=importlib.util.spec_from_file_location('original_consent_fixture',path)
        original=importlib.util.module_from_spec(spec);spec.loader.exec_module(original)
        self.assertIs(original.DrivePage,drive_ui.DrivePage)
        with tempfile.TemporaryDirectory() as td,concurrent.futures.ThreadPoolExecutor(max_workers=1) as run:
            folder=Path(td);env=dict(os.environ,STUDIO_DRIVE_LOCAL_PAGE='1')
            fixture=[sys.executable,'-c',"print('Google Drive Authorization needed\\nhttps://accounts.google.com/test-fixture',flush=True);input();print('Mounted fixture')"]
            job=run.submit(original.mount,fixture,env,folder,4)
            wait_for(folder/'drive-local.url');url=urlsplit((folder/'drive-local.url').read_text().strip())
            with socket.create_connection(('127.0.0.1',url.port),timeout=2) as idle:
                wait_for(folder/'drive-authorization.url')
                conn=http.client.HTTPConnection('127.0.0.1',url.port,timeout=1)
                try:
                    conn.request('POST',url.path,headers={'Origin':'http://'+url.netloc})
                    response=conn.getresponse();response.read();self.assertEqual(response.status,200)
                finally:conn.close()
                reply=job.result(timeout=2)
                self.assertEqual(reply.returncode,0);self.assertIn('Mounted fixture',reply.stdout);self.assertEqual(idle.recv(1),b'')
            self.assertFalse(list(folder.iterdir()))
if __name__=='__main__':unittest.main(verbosity=2)
