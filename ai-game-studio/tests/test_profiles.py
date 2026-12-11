from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import profiles


class ProfilesCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "registry"
        self.state.mkdir(mode=0o700)
        self.env = dict(PATH="/usr/bin:/bin", HOME=str(self.root), TMPDIR=str(self.root))

    def cli(self, *args, ok=True):
        p = subprocess.run([sys.executable, "-B", str(SCRIPTS / "studio.py"), "profiles",
                            "--state-dir", str(self.state), *args], env=self.env,
                           capture_output=True, text=True, timeout=15)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(p.stdout)

    def account(self, name="cpu", route="primary"):
        return self.cli("add", "account", name, "--route", route)

    def resource(self, name, account, directory, mode="read", ok=True):
        return self.cli("add", "resource", name, "--account", account,
                        "--directory", directory, "--access", mode, ok=ok)

    def test_independent_roles_and_no_claims(self):
        self.account()
        self.account("library", "secondary")
        self.resource("engine", "library", "引擎/版本一")
        self.resource("export", "cpu", "outputs", "read-write")
        view = self.cli("select", "--compute", "cpu", "--input", "engine", "--output", "export")
        self.assertEqual(view["selection"], dict(compute="cpu", input="engine", output="export"))
        self.assertEqual(self.cli("list"), view)
        self.assertEqual(view["authorization_status"], "not_verified")
        self.assertEqual(view["resource_access_status"], "not_verified")
        self.assertIsNone(view["balance_cu"])
        self.assertEqual(self.cli("select", "--compute", "library")["selection"]["output"], "export")
        self.assertEqual(list(self.root.iterdir()), [self.state])
        self.assertEqual((self.state / profiles.FILE).stat().st_mode & 0o777, 0o600)

    def test_atomic_invalid_selection_and_bad_paths(self):
        self.account()
        self.resource("ro", "cpu", "assets")
        before = self.cli("list")
        for bad in ("../x", "/x", "a//b", "a/./b", ".", "a/../b", "https://host/", "a\\b", "a\nb"):
            self.resource("bad", "cpu", bad, ok=False)
        self.resource("missing", "unknown", "assets", ok=False)
        self.cli("select", "--compute", "cpu", "--output", "ro", ok=False)
        self.cli("select", "--input", "unknown", ok=False)
        self.cli("add", "account", "alias", "--route", "primary", ok=False)
        self.cli("select", ok=False)
        self.assertEqual(before, self.cli("list"))

    def test_remove_and_reregister(self):
        old = self.account()["accounts"]["cpu"]["id"]
        self.resource("cpu", "cpu", "assets", "read-write")
        self.cli("select", "--compute", "cpu", "--input", "cpu", "--output", "cpu")
        self.cli("remove", "account", "cpu", ok=False)
        view = self.cli("remove", "resource", "cpu")
        self.assertEqual(view["selection"], dict(compute="cpu", input=None, output=None))
        self.assertIsNone(self.cli("remove", "account", "cpu")["selection"]["compute"])
        self.assertNotEqual(self.account()["accounts"]["cpu"]["id"], old)

    def test_concurrent_writes(self):
        self.account()
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda n: self.resource(f"r{n}", "cpu", f"folder/{n}"), range(12)))
        self.assertEqual(len(self.cli("list")["resources"]), 12)

    def test_failed_replace_preserves_state(self):
        self.account()
        path = self.state / profiles.FILE
        original = path.read_bytes()
        with profiles.directory_lock(self.state) as fd, patch.object(os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                profiles.save(fd, profiles.blank())
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.state.iterdir()), [path])

    def test_corrupt_or_redirected_state_rejected(self):
        self.assertFalse(self.cli("list")["accounts"])
        self.assertFalse(list(self.state.iterdir()))
        path = self.state / profiles.FILE
        target = self.root / "other"
        target.write_text("untouched")
        path.symlink_to(target)
        self.cli("list", ok=False)
        self.assertEqual(target.read_text(), "untouched")
        path.unlink()
        path.write_text('{"version":1,"version":2}')
        path.chmod(0o600)
        self.cli("add", "account", "cpu", "--route", "primary", ok=False)
        self.assertEqual(path.read_text(), '{"version":1,"version":2}')
        path.unlink()
        self.assertEqual(self.cli("list")["accounts"], {})
        self.state.chmod(0o755)
        self.cli("list", ok=False)
        self.state.chmod(0o700)
        link = self.root / "alias"
        link.symlink_to(self.state)
        self.state = link
        self.cli("list", ok=False)

    def test_slot_contract(self):
        for route in ("primary", "secondary"):
            self.assertEqual(profiles.credential_slot("f" * 32, route),
                             ("ai-game-studio.colab-cli.v1." + route, "oauth_token"))
        self.assertEqual(profiles.credential_slot("f" * 32, "official"),
                         ("google-colab-cli", "oauth_token"))

    def test_dynamic_registrations_and_slot_stability(self):
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda n: self.cli("add", "account", f"a{n}"), range(16)))
        accounts = self.cli("list")["accounts"]
        slots = set()
        for row in accounts.values():
            self.assertEqual(row["route"], "isolated")
            service, user = profiles.credential_slot(row["id"], row["route"])
            self.assertEqual((service, user), ("ai-game-studio.colab-cli.v2." + row["id"], "oauth_token"))
            slots.add(service)
        self.assertEqual(len(slots), 16)
        self.assertEqual(self.cli("select", "--compute", "a1")["accounts"], accounts)
        self.cli("remove", "account", "a1")
        row = self.cli("add", "account", "a1")["accounts"]["a1"]
        self.assertNotIn(profiles.credential_slot(row["id"], row["route"])[0], slots)

    def test_official_slot_explicit_and_exclusive(self):
        self.account("first", "official")
        row = self.cli("add", "account", "other")["accounts"]["other"]
        before = self.cli("list")
        self.cli("route", "other", "--route", "official", ok=False)
        self.cli("add", "account", "extra", "--route", "official", ok=False)
        self.assertEqual(self.cli("list"), before)
        self.cli("route", "first", "--route", "isolated")
        view = self.cli("route", "other", "--route", "official")
        self.assertEqual(view["accounts"]["other"], dict(id=row["id"], route="official"))
        self.assertIsNone(view["balance_cu"])
        self.assertEqual(view["authorization_status"], "not_verified")

    def test_v1_read_and_atomic_upgrade(self):
        self.account()
        self.resource("assets", "cpu", "engine")
        self.cli("select", "--compute", "cpu", "--input", "assets")
        path = self.state / profiles.FILE
        old = json.loads(path.read_text())
        old["version"] = 1
        path.write_text(json.dumps(old))
        original = path.read_bytes()
        self.assertEqual(self.cli("list")["version"], 2)
        self.cli("add", "account", "duplicate", "--route", "primary", ok=False)
        self.assertEqual(path.read_bytes(), original)
        self.cli("add", "account", "third")
        saved = json.loads(path.read_text())
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["accounts"]["cpu"], old["accounts"]["cpu"])
        self.assertEqual(saved["resources"], old["resources"])
        self.assertEqual(saved["selection"], old["selection"])
        old["accounts"]["cpu"]["route"] = "official"
        path.write_text(json.dumps(old))
        self.cli("list", ok=False)
