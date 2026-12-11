import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules"))
sys.path.insert(0, str(ROOT / "scripts"))
from drive_sync import sync


class LibraryRestore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "registry"
        self.state.mkdir(mode=0o700)
        self.member = "models/asset.bin"
        self.entries = {}
        self.cli("add", "account", "compute")
        self.cli("select", "--compute", "compute")
        for alias, data in (("east", b"east\x00\xff"), ("west", b"west\x00\xfe")):
            base = self.root / alias
            vault = base / "lib/v1"
            vault.mkdir(parents=True)
            archive = self.root / (alias + ".zip")
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr(self.member, data)
                z.writestr("ignored.txt", b"not selected")
            snap = sync(archive, vault)["snapshot"]
            self.cli("add", "account", alias)
            self.cli("add", "resource", alias, "--account", alias, "--directory", "lib/v1",
                     "--local-root", base)
            self.entries[alias] = data, snap, vault

    def cli(self, *argv, ok=True):
        p = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/studio.py"), "profiles",
                            "--state-dir", self.state, *argv], capture_output=True, text=True, timeout=10,
                           env=dict(os.environ, STUDIO_DRIVE_VAULT=str(self.root / "east/lib/v1")))
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(p.stdout)

    def restore(self, snapshot, dest, ok=True, member=None):
        return self.cli("restore-file", "--snapshot", snapshot, "--member", member or self.member,
                        "--output", dest, ok=ok)

    def test_switch_and_integrity(self):
        out = self.root / "out"
        self.restore(self.entries["east"][1], out, False)
        for alias in ("east", "west"):
            data, snap, vault = self.entries[alias]
            chosen = self.cli("select", "--input", alias)
            self.assertEqual(chosen["selection"]["compute"], "compute")
            registry_before = (self.state / "profiles.json").read_bytes()
            result = self.restore(snap, out)
            self.assertEqual(result["registration_id"], chosen["resources"][alias]["id"])
            self.assertEqual((out.read_bytes(), result["sha256"], result["bytes"]),
                             (data, hashlib.sha256(data).hexdigest(), len(data)))
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            self.restore(snap, out, False)
            self.assertEqual(out.read_bytes(), data)
            out.unlink()
            self.assertEqual(registry_before, (self.state / "profiles.json").read_bytes())
        self.restore(self.entries["east"][1], out, False)
        self.restore(snap, out, False, "../asset.bin")
        blob = vault / "blobs" / result["sha256"][:2] / result["sha256"]
        blob.write_bytes(b"X" * len(data))
        self.restore(snap, out, False)
        self.assertFalse(out.exists())
        self.assertFalse(list(self.root.glob(".restore-*")))
        (vault / "manifests" / (snap + ".json")).write_text("{}")
        self.restore(snap, out, False)
        self.assertFalse(out.exists())

    def test_directory_binding(self):
        _, snap, vault = self.entries["east"]
        self.cli("select", "--input", "east")
        self.cli("add", "resource", "bad", "--account", "east", "--directory", "../lib",
                 "--local-root", self.root, ok=False)
        vault.rename(vault.with_name("old"))
        vault.symlink_to(vault.with_name("old"), target_is_directory=True)
        out = self.root / "out"
        self.restore(snap, out, False)
        vault.unlink()
        vault.mkdir()
        self.restore(snap, out, False)
        self.cli("add", "resource", "labels-only", "--account", "east", "--directory", "lib/v1")
        self.cli("select", "--input", "labels-only")
        self.restore(snap, out, False)
        self.assertFalse(out.exists())

    def test_copy_snapshot_deduplicates_and_only_selects_verified_destination(self):
        data, snapshot, source = self.entries["east"]
        _, west_snapshot, dest = self.entries["west"]
        self.cli("select", "--input", "east")
        args = ("copy-snapshot", "--snapshot", snapshot)
        self.cli(*args, "--target", "west", ok=False)
        self.cli("add", "resource", "target", "--account", "west", "--directory", "lib/v1",
                 "--access", "read-write", "--local-root", self.root / "west")
        self.cli("select", "--output", "target")
        alias = self.cli("add", "resource", "alias", "--account", "east", "--directory", "lib/v1",
                         "--access", "read-write", "--local-root", self.root / "east")
        self.assertIn("alias", alias["resources"])
        self.cli(*args, "--target", "alias", "--activate", ok=False)
        sha = hashlib.sha256(data).hexdigest()
        original_blob = source / "blobs" / sha[:2] / sha
        original_blob.write_bytes(b"z" * len(data))
        self.cli(*args, "--activate", ok=False)
        self.assertFalse((dest / "manifests" / (snapshot + ".json")).exists())
        self.assertEqual(self.cli("list")["selection"]["input"], "east")
        original_blob.write_bytes(data)
        moved = self.cli(*args)
        self.assertEqual((moved["copied_blobs"], moved["reused_blobs"], moved["new_blob_bytes"]),
                         (1, 1, len(data)))
        self.assertEqual(moved["selection"]["input"], "east")
        warm = self.cli(*args, "--activate")
        self.assertEqual((warm["copied_blobs"], warm["reused_blobs"], warm["new_blob_bytes"]), (0, 2, 0))
        self.assertEqual(warm["selection"], dict(compute="compute", input="target", output="target"))
        self.assertTrue((dest / "manifests" / (west_snapshot + ".json")).is_file())
        self.assertTrue((source / "manifests" / (snapshot + ".json")).is_file())
        output = self.root / "recovered.bin"
        self.assertEqual(self.restore(snapshot, output)["sha256"], sha)
        self.assertEqual(output.read_bytes(), data)

    def test_activating_verified_copy_preserves_concurrent_compute_selection(self):
        import library_migrate

        self.cli("add", "resource", "target", "--account", "west", "--directory", "lib/v1",
                 "--access", "read-write", "--local-root", self.root / "west")
        self.cli("select", "--input", "east", "--output", "target")
        args = SimpleNamespace(state_dir=self.state, source=None, target=None,
                               snapshot=self.entries["east"][1], activate=True)
        copy_file = library_migrate.copy_verified

        def select_during_transfer(*file_args):
            self.cli("select", "--compute", "west")
            return copy_file(*file_args)

        with patch.object(library_migrate, "copy_verified", side_effect=select_during_transfer):
            receipt = library_migrate.copy_snapshot(args)
        expected = dict(compute="west", input="target", output="target")
        self.assertEqual(receipt["selection"], expected)
        self.assertEqual(self.cli("list")["selection"], expected)

    def test_case_alias_cannot_write_into_vault_or_registry(self):
        _, snap, vault = self.entries["east"]
        self.cli("select", "--input", "east")
        for target in (vault, self.state):
            alias = target.with_name(target.name.upper())
            if not alias.exists() or not alias.samefile(target):
                self.skipTest("Requires a case-insensitive volume")
            child = target / "subdir"
            child.mkdir()
            self.restore(snap, alias / "subdir" / "unexpected", ok=False)
            self.assertFalse((child / "unexpected").exists())
