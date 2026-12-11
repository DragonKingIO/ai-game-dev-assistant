"""Read-only account command contracts. All provider and keyring data are fixtures."""
from argparse import Namespace
from contextlib import nullcontext
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import account_cli as cli
import profiles


class AccountQueries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.row = dict(id="a"*32, route="official")
        registry = profiles.blank()
        registry["accounts"]["owner"] = self.row
        with profiles.directory_lock(self.root) as fd:
            profiles.save(fd, registry)
        self.session = Mock()
        self.session.get.return_value.status_code = 200
        self.session.get.return_value.json.return_value = {"sub":"test-sub","email":"unused"}
        self.open = Mock(return_value=nullcontext(self.session))
        self.usage = Mock(return_value=dict(balance_cu=1.0,rate_cu_per_hour=0.0,active_assignments=0))

    def query(self, command, **updates):
        args = Namespace(command=command,state_dir=self.root,id=self.row["id"],route="official",expected_sub=None)
        vars(args).update(updates)
        return cli.run(args,self.open,self.usage)

    def test_subject_pin_and_single_usage(self):
        pin = self.query("identity")
        self.assertNotIn("email",pin)
        self.assertEqual(pin["issuer"],"https://accounts.google.com")
        result = self.query("usage",expected_sub=pin["sub"])
        self.usage.assert_called_once_with(self.session)
        self.assertEqual(set(result),{"registration_id","route","balance_cu","rate_cu_per_hour","active_assignments"})

    def test_rejects_missing_pin_changed_identity_and_stale_registry(self):
        for fields in ({},{"expected_sub":"different"},{"expected_sub":"test-sub","route":"isolated"},
                       {"expected_sub":"test-sub","id":"b"*32}):
            with self.subTest(fields=fields), self.assertRaises(cli.Refused):
                self.query("usage",**fields)
        self.usage.assert_not_called()

    def test_only_read_operations(self):
        for cmd in ("enroll","delete-slot","unlink","allocate"):
            with self.assertRaises(cli.Refused):
                self.query(cmd)
        self.open.assert_not_called()

    def test_real_cli_rejects_unknown_registration_before_keychain(self):
        proc = subprocess.run([sys.executable,"-B",str(SCRIPTS/"account_cli.py"),"--state-dir",str(self.root),
                               "--id","b"*32,"--route","official","--expected-sub-stdin","usage"],
                              input="test-sub\n",capture_output=True,text=True)
        self.assertEqual(proc.returncode,1)
        self.assertEqual(json.loads(proc.stdout),{"ok":False,"error":"registration_changed"})

    def test_official_loader_uses_only_selected_slot_and_no_persistent_write(self):
        try:
            from colab_cli import auth
        except ImportError:
            self.skipTest("requires official CLI interpreter")
        storage = Mock()
        for route in ("official","isolated"):
            row = dict(self.row,route=route)
            def load(_):
                self.assertEqual(auth.LEGACY_TOKEN_PATH,"/dev/null/no-legacy")
                auth._get_token_from_keyring()
                auth._save_token_to_keyring("synthetic")
                with self.assertRaises(cli.Refused):
                    auth._run_remote_flow({})
                return Mock()
            with patch.object(auth,"_get_google_auth_credentials",side_effect=load):
                with cli.official_session(row, storage) as session:
                    self.assertFalse(session.trust_env)
                    with self.assertRaises(cli.Refused):
                        session.request("POST",cli.USERINFO)
            storage.get_password.assert_called_with(*profiles.credential_slot(row["id"],route))
        storage.set_password.assert_not_called()
        storage.delete_password.assert_not_called()
