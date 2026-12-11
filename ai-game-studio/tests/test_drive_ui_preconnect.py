"""Fixed helper only: normal browser preconnect during a single local handoff; no cloud or auth."""
import http.client
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import drive_ui

class LoopbackPage(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.dir=Path(self.tmp.name)
    def request(self,p,method,path,headers):
        conn=http.client.HTTPConnection('127.0.0.1',p.server.server_port,timeout=1.0)
        try:
            conn.request(method,path,headers=headers);resp=conn.getresponse()
            return resp.status,dict(resp.headers),resp.read()
        finally:conn.close()
    def test_idle_browser_connection_does_not_hold_handoff_or_shutdown(self):
        with drive_ui.DrivePage(self.dir) as p:
            # Closed over this test's own server. Leave one ordinary preconnect idle.
            idle=socket.create_connection(p.server.server_address,timeout=1);self.addCleanup(idle.close)
            self.assertEqual(p.server.server_address[0],'127.0.0.1')
            status,headers,_=self.request(p,'GET','/'+p.token,{})
            self.assertEqual(status,200);self.assertEqual(headers['Cache-Control'],'no-store')
            # Local fixture, not a real Google link, and there is no credential input.
            p.url_file.write_text('https://example.invalid/fixture')
            status,_,_=self.request(p,'POST','/'+p.token,{'Origin':'http://'+p.host})
            self.assertEqual(status,200);self.assertTrue(p.done.is_file())
            started=time.monotonic()
        self.assertLess(time.monotonic()-started,1.0)
        self.assertFalse(p.thread.is_alive());self.assertFalse(p.page_file.exists())
        self.assertEqual(idle.recv(1),b'')
    def test_accepted_socket_has_bounded_idle_io(self):
        with patch.object(drive_ui,'IO_IDLE_SECONDS',0.15),drive_ui.DrivePage(self.dir) as p:
            with socket.create_connection(p.server.server_address,timeout=1) as idle:
                self.assertEqual(idle.recv(1),b'')
            self.assertTrue(p.server.daemon_threads)
    def test_host_path_origin_readiness_and_no_external_authorization(self):
        with drive_ui.DrivePage(self.dir) as p:
            path='/'+p.token; origin={'Origin':'http://'+p.host}
            self.assertEqual(self.request(p,'GET','/not-the-token',{})[0],404)
            self.assertEqual(self.request(p,'GET',path,{'Host':'not-the-bound-host'})[0],404)
            self.assertEqual(self.request(p,'POST',path,origin)[0],409)
            p.url_file.write_text('https://example.invalid/fixture')
            for headers in ({},{'Origin':'https://not-the-origin.invalid'},dict(origin,Host='not-the-bound-host')):
                self.assertEqual(self.request(p,'POST',path,headers)[0],403)
            self.assertFalse(p.done.exists())

if __name__=='__main__':unittest.main(verbosity=2)
