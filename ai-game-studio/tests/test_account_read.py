import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import account_read
import profiles


class ReadAccount(unittest.TestCase):
    def test_pin_cannot_be_overwritten_and_no_subject_returned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            args = SimpleNamespace(state_dir=root, alias="main", pin_first=False)
            with profiles.directory_lock(root) as fd:
                registry = profiles.blank()
                registry["accounts"]["main"] = dict(id="a"*32, route="official")
                profiles.save(fd, registry)
            subject = "fixture-one"
            calls = []

            def provider(args, row, action, expected=None):
                calls.append(action)
                if action == "identity":
                    return dict(issuer="https://accounts.google.com", sub=subject)
                self.assertEqual(expected, subject)
                return dict(balance_cu=2, active_assignments=0, rate_cu_per_hour=0)

            with self.assertRaisesRegex(ValueError, "confirmation"):
                account_read.run(args, provider)
            self.assertEqual(calls, ["identity"])
            args.pin_first = True
            result = account_read.run(args, provider)
            self.assertNotIn("sub", result)
            pin = root / ("subject-" + "a"*32)
            stored = pin.read_bytes()
            self.assertEqual(len(stored), 64)
            self.assertEqual(os.stat(pin).st_mode & 0o777, 0o600)
            args.pin_first = False
            self.assertEqual(account_read.run(args, provider), result)
            subject = "fixture-two"
            calls.clear()
            args.pin_first = True
            with self.assertRaisesRegex(ValueError, "identity changed"):
                account_read.run(args, provider)
            self.assertEqual(calls, ["identity"])
            self.assertEqual(pin.read_bytes(), stored)

    def test_list_checks_all_accounts_without_pinning_or_switching(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            args = SimpleNamespace(state_dir=root, python=Path(sys.executable))
            issuer = "https://accounts.google.com"
            with profiles.directory_lock(root) as fd:
                registry = profiles.blank()
                for alias, seed in zip(("active", "empty", "unconfirmed"), "abc"):
                    registry["accounts"][alias] = dict(id=seed * 32, route="isolated")
                registry["selection"]["compute"] = "active"
                profiles.save(fd, registry)
                account_read.check_pin(fd, "subject-" + "a" * 32,
                                       account_read.subject_digest(issuer, "fixture"), True)
            before = {file.name: file.read_bytes() for file in root.iterdir()}
            usage_calls = []

            def provider(query, row, operation, expected=None):
                if query.alias == "empty":
                    raise ValueError("authorization_required")
                if operation == "identity":
                    return dict(issuer=issuer, sub="fixture")
                usage_calls.append(query.alias)
                self.assertEqual(expected, "fixture")
                return dict(balance_cu=2.5, active_assignments=1, rate_cu_per_hour=3)

            report = account_read.list_registered(args, provider)
            self.assertEqual(report["default_compute"], "active")
            self.assertEqual(report["compute_units_requested"], 0)
            checked = report["accounts"]
            self.assertEqual(checked["active"]["status"], "verified")
            self.assertEqual(checked["active"]["balance_cu"], 2.5)
            self.assertEqual(checked["empty"]["status"], "authorization_required")
            self.assertIsNone(checked["empty"]["balance_cu"])
            self.assertEqual(checked["unconfirmed"]["status"], "identity_confirmation_required")
            self.assertEqual(usage_calls, ["active"])
            self.assertEqual({file.name: file.read_bytes() for file in root.iterdir()}, before)

    def test_list_rejects_a_default_changed_during_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            args = SimpleNamespace(state_dir=root, python=Path(sys.executable))
            with profiles.directory_lock(root) as fd:
                registry = profiles.blank()
                registry["accounts"]["main"] = dict(id="a" * 32, route="official")
                profiles.save(fd, registry)

            def provider(*args):
                with profiles.directory_lock(root) as fd:
                    registry["selection"]["compute"] = "main"
                    profiles.save(fd, registry)
                raise ValueError("authorization_required")

            with self.assertRaisesRegex(ValueError, "default changed"):
                account_read.list_registered(args, provider)
