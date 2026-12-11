import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from drive_consent import mount

class DriveConsentTest(unittest.TestCase):
    def test_bound_account_route_uses_the_consent_stdout(self):
        import subject_dispatch
        import workspace_cli
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ("studio-" + "a" * 32)
            home.mkdir()
            observed = {}
            def receive(command, env, state, timeout, *, capture_prompt):
                observed.update(state=state, capture_prompt=capture_prompt, timeout=timeout)
                return subprocess.CompletedProcess(command, 0, "", "")
            with mock.patch.object(subject_dispatch, "check_args"), \
                    mock.patch.object(subject_dispatch, "snapshot", return_value="0" * 64), \
                    mock.patch("drive_consent.mount", side_effect=receive), \
                    mock.patch.dict(os.environ, {"STUDIO_INTERACTIVE_DRIVE": "1",
                                                          "STUDIO_DRIVE_LOCAL_PAGE": "1"}):
                reply = subject_dispatch.invoke(home, ["drivemount", "-s", home.name, "/content/drive"], 90)
            self.assertEqual(reply.returncode, 0)
            self.assertEqual(observed, {"state": home, "capture_prompt": True, "timeout": 90})

    def test_authorization_confirmation_reaches_the_original_process(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            uri = "https://accounts.google.com/test-fixture"
            code = ("import pathlib,os,sys\n"
                    f"p=pathlib.Path({str(state)!r})\n"
                    "p.joinpath('drive-authorization.url').write_text(" + repr(uri + "\n") + ")\n"
                    "print('Press Enter after you have granted access...', flush=True)\n"
                    "assert sys.stdin.readline() == '\\n'\n")
            def owner():
                link = state / "drive-authorization.url"
                for _ in range(200):
                    if link.exists():
                        time.sleep(.05)
                        (state / "drive-authorization.done").touch()
                        return
                    time.sleep(.01)
            thread = threading.Thread(target=owner)
            thread.start()
            reply = mount([sys.executable, "-c", code], os.environ, state, 3)
            thread.join()
            self.assertEqual(reply.returncode, 0)

    def test_private_link_waits_for_owner_ack_then_expires(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            link = state / "drive-authorization.url"
            observed = []
            def owner():
                for _ in range(100):
                    if link.exists() and link.stat().st_size:
                        observed.append((link.read_text().strip(), stat.S_IMODE(link.stat().st_mode)))
                        (state / "drive-authorization.done").touch()
                        return
                    time.sleep(.02)
            responder = threading.Thread(target=owner)
            responder.start()
            uri = "https://accounts.google.com/test-fixture"
            try:
                reply = mount([sys.executable, "-c",
                               f"print('Google Drive Authorization needed\\n{uri}',flush=True); input()"],
                              os.environ, state, 3)
            finally:
                responder.join()
            self.assertEqual(reply.returncode, 0)
            self.assertEqual(observed, [(uri, 0o600)])
            self.assertFalse(list(state.iterdir()))
