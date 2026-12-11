import argparse
import contextlib
import io
import json
import os
import pty
import select
import signal
import time
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import account_enroll as en
import profiles
import studio


class Enroll(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.state = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.rid = "1" * 32
        row = {"id": self.rid, "route": "isolated"}
        with profiles.directory_lock(self.state) as fd:
            registry = profiles.blank()
            registry["accounts"]["sample"] = row
            profiles.save(fd, registry)
        self.mock = lambda obj, name: self.stack.enter_context(patch.object(obj, name))
        self.mock(en, "require_terminal")
        self.compat = self.mock(en.account_cli, "compatible")
        self.storage = self.mock(en.account_cli, "mac_storage").return_value
        self.storage.get_password.return_value = None
        self.flow = self.mock(en, "first_credentials")
        self.flow.return_value.to_json.return_value = "fixture-only"
        self.identity = self.mock(en, "verified_digest")
        self.identity.return_value = "a" * 64

    def enroll(self):
        return en.enroll(self.state, "sample", self.rid)

    def test_verified_new_slot(self):
        result = self.enroll()
        slot = profiles.credential_slot(self.rid, "isolated")
        self.storage.set_password.assert_called_once_with(*slot, "fixture-only")
        self.identity.assert_called_once_with(self.flow.return_value)
        self.assertEqual(set(result), {"ok", "enrolled", "identity_verified", "alias", "registration_id", "route"})
        self.assertTrue(result["enrolled"])
        self.assertEqual((self.state / ("subject-" + self.rid)).read_text(), "a" * 64)

    def test_bad_confirmation(self):
        with self.assertRaisesRegex(ValueError, "registration_changed"):
            en.enroll(self.state, "sample", "2" * 32)
        self.compat.assert_not_called()
        self.flow.assert_not_called()

    def test_occupied_or_locked_slot(self):
        self.storage.get_password.return_value = ""
        with self.assertRaisesRegex(ValueError, "slot_occupied"):
            self.enroll()
        self.storage.get_password.side_effect = OSError()
        with self.assertRaises(OSError):
            self.enroll()
        self.flow.assert_not_called()
        self.storage.set_password.assert_not_called()

    def test_slot_occupied_during_consent(self):
        self.storage.get_password.side_effect = [None, "other"]
        with self.assertRaisesRegex(ValueError, "slot_changed"):
            self.enroll()
        self.storage.set_password.assert_not_called()

    def test_existing_pin_mismatch_and_identity_failure(self):
        with profiles.directory_lock(self.state) as fd:
            en.account_read.check_pin(fd, "subject-" + self.rid, "b" * 64, True)
        with self.assertRaisesRegex(ValueError, "identity_mismatch"):
            self.enroll()
        self.identity.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            self.enroll()
        self.storage.set_password.assert_not_called()

    def test_official_flow_uses_hidden_terminal_input(self):
        from types import SimpleNamespace
        def remote(config):
            self.assertEqual(config, {"installed": {}})
            return input("fixture prompt")
        auth = SimpleNamespace(KEYRING_SERVICE_NAME="google-colab-cli", KEYRING_USERNAME="oauth_token",
                               _run_remote_flow=remote)
        # Test the original function after removing just its test double.
        with patch.dict(sys.modules, {"colab_cli": SimpleNamespace(auth=auth)}), patch(
                "builtins.open", return_value=io.StringIO()), patch.object(en, "files") as files, patch.object(
                en.getpass, "getpass", return_value="fixture response") as hidden:
            files.return_value.joinpath.return_value.read_text.return_value = '{"installed":{}}'
            self.assertEqual(self.original_flow(), "fixture response")
            hidden.assert_called_once()

    original_flow = staticmethod(en.first_credentials)

    def test_worker_launch_and_error_redaction(self):
        args = argparse.Namespace(python=Path(sys.executable), state_dir=self.state,
                                  alias="sample", confirm=self.rid, reauthorize=True)
        with patch.object(subprocess, "run", return_value=Mock(returncode=1, stdout='{"error":"private details"}')) as run:
            with self.assertRaisesRegex(ValueError, "^enrollment_failed$"):
                en.run(args)
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[1:3], ["-I", "-B"])
            self.assertNotIn("stdin", run.call_args.kwargs)
            self.assertEqual(cmd[-1], "--reauthorize")

    def test_public_command_refuses_non_terminal(self):
        p = subprocess.run([sys.executable, "-B", str(SCRIPTS/"studio.py"), "account-enroll",
                            "--state-dir", str(self.state), "--python", "/nonexistent", "sample",
                            "--confirm", self.rid], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stderr)["error"], "owner_terminal_required")

    def test_named_enroll_dispatch(self):
        argv = ["studio.py", "account-enroll", "--state-dir", str(self.state),
                "--python", sys.executable, "sample", "--confirm", self.rid]
        with patch.object(sys, "argv", argv), patch.object(en, "run", return_value={"ok":True}) as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(studio.main(), 0)
            args = run.call_args.args[0]
            self.assertEqual((args.python, args.state_dir, args.alias, args.confirm),
                             (Path(sys.executable), self.state, "sample", self.rid))

    def test_reauthorize_requires_pinned_isolated_occupied_slot(self):
        self.storage.get_password.return_value = "revoked-fixture"
        with self.assertRaisesRegex(ValueError, "pinned_isolated_slot_required"):
            en.enroll(self.state, "sample", self.rid, True)
        with profiles.directory_lock(self.state) as fd:
            en.account_read.check_pin(fd, "subject-" + self.rid, "a" * 64, True)
        self.storage.get_password.return_value = None
        with self.assertRaisesRegex(ValueError, "slot_empty"):
            en.enroll(self.state, "sample", self.rid, True)
        with profiles.directory_lock(self.state) as fd:
            s = profiles.load(fd)
            s["accounts"]["sample"]["route"] = "official"
            profiles.save(fd, s)
        self.storage.get_password.return_value = "occupied"
        with self.assertRaisesRegex(ValueError, "pinned_isolated_slot_required"):
            en.enroll(self.state, "sample", self.rid, True)
        self.flow.assert_not_called()
        self.storage.set_password.assert_not_called()

    def test_reauthorize_refuses_identity_or_slot_change(self):
        with profiles.directory_lock(self.state) as fd:
            en.account_read.check_pin(fd, "subject-" + self.rid, "a" * 64, True)
        self.storage.get_password.return_value = "revoked"
        self.identity.return_value = "b" * 64
        with self.assertRaisesRegex(ValueError, "identity_mismatch"):
            en.enroll(self.state, "sample", self.rid, True)
        self.identity.return_value = "a" * 64
        self.storage.get_password.side_effect = ["revoked", "concurrently-refreshed"]
        with self.assertRaisesRegex(ValueError, "slot_changed"):
            en.enroll(self.state, "sample", self.rid, True)
        self.storage.set_password.assert_not_called()

    def test_registration_changed_while_waiting(self):
        def change():
            with profiles.directory_lock(self.state) as fd:
                s = profiles.load(fd)
                s["accounts"]["sample"]["route"] = "official"
                profiles.save(fd, s)
            return Mock()
        self.flow.side_effect = change
        with self.assertRaisesRegex(ValueError, "registration_changed"):
            self.enroll()
        self.storage.set_password.assert_not_called()

    def test_pin_persistence_error_prevents_slot_write(self):
        with patch.object(en.account_read, "check_pin", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.enroll()
        self.storage.set_password.assert_not_called()

    def test_real_pty_first_enroll_and_explicit_replacement(self):
        # Exercise studio -> isolated worker -> main -> production terminal prompt.
        # Substitute only the provider, its config, identity response, and secret store.
        fixture = self.state / "fixture.py"
        fixture.write_text("""
import json, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
sys.path.insert(0, sys.argv.pop(1))
import account_enroll as en
state = Path(sys.argv[1])
slot = state / "fixture-slot"
pin = state / ("subject-" + sys.argv[3])
class Storage:
    def get_password(self, service, user):
        return slot.read_text() if slot.exists() else None
    def set_password(self, service, user, value):
        assert pin.read_text() == "a" * 64
        slot.write_text(value)
def flow(config):
    code = input("Fixture consent: ")
    assert code == "fixture-answer"
    return SimpleNamespace(to_json=lambda: "verified-fixture")
en.account_cli.compatible = lambda: None
en.account_cli.mac_storage = Storage
en.verified_digest = lambda creds: "a" * 64
en.files = Mock()
en.files.return_value.joinpath.return_value.read_text.return_value = "{}"
auth = SimpleNamespace(KEYRING_SERVICE_NAME="google-colab-cli", KEYRING_USERNAME="oauth_token",
                       _run_remote_flow=flow)
sys.modules["colab_cli"] = SimpleNamespace(auth=auth)
sys.exit(en.main())
""")
        interpreter = self.state / "fixture-python"
        interpreter.write_text("#!/bin/sh\nshift 3\nexec " +
                               shlex.join([sys.executable, "-I", "-B", str(fixture), str(SCRIPTS)]) +
                               ' "$@"\n')
        interpreter.chmod(0o700)
        public = [sys.executable, "-B", str(SCRIPTS / "studio.py")]
        for extra in ([], ["--reauthorize"]):
            if extra:
                (self.state / "fixture-slot").write_text("revoked-fixture")
            argv = public + ["account-enroll", "--state-dir", str(self.state), "--python",
                             str(interpreter), "sample", "--confirm", self.rid, *extra]
            pid, master = pty.fork()
            if pid == 0:
                os.execv(sys.executable, argv)
            transcript = b""
            finished = False
            try:
                deadline = time.monotonic() + 10
                while b"Fixture consent: " not in transcript:
                    left = deadline - time.monotonic()
                    self.assertGreater(left, 0, transcript)
                    self.assertTrue(select.select([master], [], [], left)[0], transcript)
                    chunk = os.read(master, 8192)
                    self.assertTrue(chunk, transcript)
                    transcript += chunk
                # A second process needs the same registry lock while consent is pending.
                probe = subprocess.run(public + ["profiles", "--state-dir", str(self.state),
                                       "select", "--compute", "sample"], capture_output=True,
                                       text=True, timeout=3, check=True)
                self.assertEqual(json.loads(probe.stdout)["selection"]["compute"], "sample")
                os.write(master, b"fixture-answer\n")
                while True:
                    left = deadline - time.monotonic()
                    self.assertGreater(left, 0, transcript)
                    self.assertTrue(select.select([master], [], [], left)[0], transcript)
                    try:
                        chunk = os.read(master, 8192)
                    except OSError as exc:
                        import errno
                        if exc.errno != errno.EIO:
                            raise
                        break
                    if not chunk:
                        break
                    transcript += chunk
                _, status = os.waitpid(pid, 0)
                finished = True
                self.assertEqual(status, 0, transcript)
                self.assertIn(b'"enrolled": true', transcript)
                self.assertNotIn(b"fixture-answer", transcript)
                self.assertEqual((self.state / "fixture-slot").read_text(), "verified-fixture")
            finally:
                if not finished:
                    os.killpg(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                os.close(master)
