"""Offline regression tests for catalog dispatch, staging, and snapshot integrity."""
import sys
if sys.version_info < (3, 12) and __name__ == "__main__":  # ai-game-studio interpreter selection
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    for _dir in (_here, os.path.join(_here, 'scripts'), os.path.join(os.path.dirname(_here), 'scripts')):
        if os.path.isfile(os.path.join(_dir, '_pyguard.py')):
            sys.path.insert(0, _dir)
            import _pyguard
            _pyguard.ensure()
            break
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_render
import drive_restore
import drive_sync
import prepare_job

ROOT = Path(__file__).resolve().parents[1]


class Modules(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_godot_export_error_with_zero_exit_prevents_publication(self):
        editor = self.root / "godot"
        editor.write_text("#!/bin/sh\n"
                          "if [ \"$4\" = --import ]; then exit 0; fi\n"
                          "printf '<html>' > \"$6\"\n"
                          "printf wasm > \"${6%.html}.wasm\"\n"
                          "printf 'ERROR: Could not save project.binary\\n' >&2\n"
                          "exit 0\n")
        editor.chmod(0o700)
        source, output = self.root / "project.zip", self.root / "result.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("project.godot", "config_version=5\n")
        result = subprocess.run([sys.executable, ROOT / "scripts/studio.py", "engine-build", source, output],
                                env=dict(os.environ, STUDIO_GODOT=str(editor)), capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERROR: Could not save project.binary", result.stderr)
        self.assertIn("Godot export reported errors despite exit status 0", result.stderr)
        self.assertFalse(output.exists())

    def test_matrix(self):
        catalog = json.loads((ROOT / "references/catalog.json").read_text())
        self.assertEqual(len(catalog), len({r["id"] for r in catalog}))
        for row in catalog:
            with self.subTest(row=row["id"]):
                self.assertIn(row["status"], {"实测通过", "部分通过", "实验性", "尚未验证"})
                self.assertTrue(row["aliases"] and row["evidence_status"])
                self.assertIsInstance(row["drive"], bool)
                self.assertIsInstance(row["input_required"], bool)
                if row["script"]:
                    self.assertTrue((ROOT / row["script"]).is_file())
                    self.assertIn(row["hardware"], {"cpu", "L4", "T4"})
                    if row["id"] in {"music", "sound-effects"}:
                        self.assertEqual(row["script"], "modules/game_audio.py")
                        self.assertFalse(row["input_required"])
                    else:
                        self.assertTrue(row["input_required"])

    def blender_archive(self):
        fixture = io.BytesIO()
        binary = b'#!/bin/sh\nprintf "\\211PNG\\r\\n\\032\\n" > "$STUDIO_FRAME"\n'
        with tarfile.open(fileobj=fixture, mode="w:xz") as tar:
            entry = tarfile.TarInfo(blender_render.RELEASE + "/blender")
            entry.mode, entry.size = 0o755, len(binary)
            tar.addfile(entry, io.BytesIO(binary))
            support = tarfile.TarInfo(blender_render.RELEASE + "/lib/resource")
            support.size = 4
            tar.addfile(support, io.BytesIO(b"data"))
        return fixture.getvalue()

    def blender_environment(self):
        data = self.blender_archive()
        for mock in (patch.dict(os.environ, STUDIO_BLENDER="", STUDIO_REQUIRE_DRIVE="0",
                                XDG_CACHE_HOME=str(self.root.resolve() / "user-cache")),
                     patch.object(blender_render.platform, "system", return_value="Linux"),
                     patch.object(blender_render.platform, "machine", return_value="x86_64"),
                     patch.object(blender_render, "ARCHIVE_SHA256", hashlib.sha256(data).hexdigest())):
            mock.start()
            self.addCleanup(mock.stop)
        return data

    def test_blender_official_download_then_render(self):
        official = blender_render.ARCHIVE_SHA256
        data = self.blender_environment()
        source = self.root / "scene.blend"
        source.touch()
        output = self.root / "result.png"
        with patch.dict(os.environ, STUDIO_INPUT=str(source), STUDIO_OUTPUT=str(output)), patch.object(
                blender_render, "urlopen", side_effect=lambda *a, **kw: io.BytesIO(data)) as fetch:
            with patch.object(blender_render, "ARCHIVE_SHA256", official), self.assertRaisesRegex(ValueError, "SHA-256"):
                blender_render.main()
            self.assertFalse(output.exists())
            blender_render.main()
            fetch.assert_called_with(blender_render.ARCHIVE_URL, timeout=60)
        self.assertEqual(output.read_bytes(), b"\x89PNG\r\n\x1a\n")

    def test_blender_concurrent_cold_and_warm_hit(self):
        data = self.blender_environment()
        with patch.object(blender_render, "urlopen", side_effect=lambda *a, **kw: io.BytesIO(data)) as fetch:
            with ThreadPoolExecutor(4) as pool:
                paths = list(pool.map(blender_render.blender_binary, [self.root / str(i) for i in range(4)]))
            fetch.assert_called_once()
        self.assertEqual(len(set(paths)), 1)
        binary = paths[0]
        self.assertEqual(binary.parents[1].name, hashlib.sha256(data).hexdigest())
        self.assertEqual(binary.parents[2].stat().st_mode & 0o777, 0o700)
        before = binary.stat()
        with patch.object(blender_render, "urlopen", side_effect=AssertionError), patch.object(
                subprocess, "run", side_effect=AssertionError):
            warm = blender_render.blender_binary(self.root / "another-job").stat()
        self.assertEqual((warm.st_ino, warm.st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    def test_blender_cache_corruption_and_interruption(self):
        data = self.blender_environment()
        root = blender_render._cache_root()
        install = root / blender_render.ARCHIVE_SHA256
        with patch.object(blender_render, "urlopen", side_effect=lambda *a, **kw: io.BytesIO(data)) as fetch:
            with patch.object(subprocess, "run", side_effect=InterruptedError), self.assertRaises(InterruptedError):
                blender_render.blender_binary(self.root)
            self.assertFalse(install.exists())
            # SIGKILL can leave an incomplete extraction in the private staging directory.
            stale = root / ".staging"
            stale.mkdir()
            (stale / "partial").touch()
            binary = blender_render.blender_binary(self.root)
            self.assertFalse(stale.exists())
            lib = binary.parent / "lib/resource"
            lib.write_bytes(b"oops")
            blender_render.blender_binary(self.root)
            self.assertEqual(lib.read_bytes(), b"data")
            binary.chmod(0o600)
            blender_render.blender_binary(self.root)
            self.assertTrue(os.access(binary, os.X_OK))
            self.assertEqual(fetch.call_count, 4)

    def test_blender_drive_archive_verifies_before_install_without_network(self):
        archive = self.blender_environment()
        mount = self.root / "drive"
        digest = blender_render.ARCHIVE_SHA256
        blob = mount / "MyDrive/AI Game Lab · P0-P1 Pilot/tool-cache/blobs" / digest[:2] / digest
        blob.parent.mkdir(parents=True)
        mounted_archive = blender_render._mounted_archive
        with patch.dict(os.environ, STUDIO_REQUIRE_DRIVE="1",
                        STUDIO_BLENDER_DRIVE_VAULT=blender_render.DEFAULT_DRIVE_VAULT), patch.object(
                blender_render, "_mounted_archive", side_effect=lambda: mounted_archive(mount)), patch.object(
                blender_render.os.path, "ismount", side_effect=lambda path: Path(path) == mount), patch.object(
                blender_render, "urlopen", side_effect=AssertionError("Unexpected network download")):
            with self.assertRaises(FileNotFoundError):
                blender_render.blender_binary(self.root)
            blob.write_bytes(b"bad bytes")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                blender_render.blender_binary(self.root)
            blob.write_bytes(archive)
            binary = blender_render.blender_binary(self.root)
            self.assertTrue(os.access(binary, os.X_OK))
            blob.unlink()
            self.assertEqual(blender_render.blender_binary(self.root), binary)

    def test_blender_render_emits_device_and_runtime_evidence(self):
        source = self.root / "scene.blend"
        source.touch()
        output = self.root / "frame.png"
        receipt = self.root / "blender-evidence.json"
        devices = dict(version="4.3.2", engine="CYCLES", device="GPU", backend="CUDA", devices=["Tesla T4"])

        def prepare(work, provenance):
            provenance.update(source="drive", archive_sha256=blender_render.ARCHIVE_SHA256)
            return Path("blender-fixture")

        def render(args, *, check, env):
            self.assertIn("prefs.compute_device_type", args[-1])
            Path(env["STUDIO_FRAME"]).write_bytes(b"\x89PNG\r\n\x1a\n")
            Path(env["STUDIO_CYCLES_RECEIPT"]).write_text(json.dumps(devices))

        def sample(stop, memory):
            memory.update(samples=1, peak_device_used_mib=512)

        with patch.dict(os.environ, STUDIO_INPUT=str(source), STUDIO_OUTPUT=str(output),
                        STUDIO_BLENDER_RECEIPT=str(receipt)), patch.object(blender_render, "blender_binary", prepare), \
                patch.object(blender_render.subprocess, "run", render), patch.object(blender_render, "sample_memory", sample):
            blender_render.main()
        report = json.loads(receipt.read_bytes())
        self.assertEqual(report["cycles"], devices)
        self.assertEqual(report["runtime"], dict(source="drive", archive_sha256=blender_render.ARCHIVE_SHA256))
        self.assertEqual(report["memory"], dict(samples=1, peak_device_used_mib=512))
        self.assertEqual(report["frame_sha256"], hashlib.sha256(output.read_bytes()).hexdigest())

    def test_blender_selects_new_drive_vault_and_rejects_escape(self):
        mount = self.root / "drive"
        digest = blender_render.ARCHIVE_SHA256
        my_drive = mount / "MyDrive"
        old = my_drive / blender_render.DEFAULT_DRIVE_VAULT / "blobs" / digest[:2] / digest
        new = my_drive / "New library/Blender 缓存/blobs" / digest[:2] / digest
        for blob in (old, new):
            blob.parent.mkdir(parents=True)
            blob.write_bytes(b"fixture")
        with patch.object(blender_render.os.path, "ismount", return_value=True), patch.dict(
                os.environ, STUDIO_BLENDER_DRIVE_VAULT="New library/Blender 缓存"):
            self.assertEqual(blender_render._mounted_archive(mount), new.resolve())
            new.unlink()
            with self.assertRaises(FileNotFoundError):
                blender_render._mounted_archive(mount)
            new.symlink_to(old)
            with self.assertRaisesRegex(ValueError, "Invalid mounted Blender archive"):
                blender_render._mounted_archive(mount)
            for invalid in ("../other", "/tmp/cache", "new//cache", "new/./cache"):
                with self.subTest(invalid=invalid), patch.dict(os.environ, STUDIO_BLENDER_DRIVE_VAULT=invalid):
                    with self.assertRaisesRegex(ValueError, "Invalid Blender Drive vault directory"):
                        blender_render._mounted_archive(mount)

    def test_blender_configured_binary_bypasses_cache_and_unsafe_cache_rejected(self):
        self.blender_environment()
        root = blender_render._cache_root()
        root.chmod(0o755)
        with patch.object(blender_render, "urlopen", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "owner-private"):
                blender_render.blender_binary(self.root)
            configured = self.root / "custom"
            configured.touch()
            with patch.dict(os.environ, STUDIO_BLENDER=str(configured)):
                self.assertEqual(blender_render.blender_binary(self.root), configured.resolve())

    def test_sync_dedup_restore_and_corruption(self):
        vault = self.root / "vault"
        archive = self.root / "in.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("a/data", b"asset")
            z.writestr("b", b"asset")
        receipt = drive_sync.sync(archive, vault)
        self.assertEqual(receipt["new_blob_bytes"], 5)
        second = drive_sync.sync(archive, vault)
        self.assertEqual(second["snapshot"], receipt["snapshot"])
        self.assertEqual(second["new_blob_bytes"], 0)
        request = self.root / "receipt.json"
        request.write_text(json.dumps(receipt))
        dest = self.root / "restored.zip"
        drive_restore.restore(request, dest, vault)
        with zipfile.ZipFile(dest) as z:
            self.assertEqual(z.read("a/data"), z.read("b"))
            self.assertEqual(z.read("b"), b"asset")
        next((vault/"blobs").glob("*/*")).write_bytes(b"wrong")
        preserved = dest.read_bytes()
        with self.assertRaisesRegex(ValueError, "checksum"):
            drive_restore.restore(request, dest, vault)
        self.assertEqual(dest.read_bytes(), preserved)

    def test_historical_vault_requires_confirmed_mount(self):
        mount = self.root / "drive"
        historical = mount / "MyDrive" / "project" / "model-cache"
        historical.mkdir(parents=True)
        with patch.dict(os.environ, {"STUDIO_DRIVE_VAULT": ""}):
            with self.assertRaisesRegex(RuntimeError, "mounted Drive"):
                drive_restore.vault_root("project/model-cache", mount)
            with patch.object(os.path, "ismount", return_value=True):
                self.assertEqual(drive_restore.vault_root("project/model-cache", mount), historical.resolve())
                with self.assertRaises(ValueError):
                    drive_restore.vault_root("../escape", mount)

    def test_no_drive_prepared_job(self):
        # An executable Linux-compatible fixture reads an adjacent staged resource.
        runtime = self.root / "tools.zip"
        with zipfile.ZipFile(runtime, "w") as z:
            cli = zipfile.ZipInfo("bin/layaair")
            cli.external_attr = 0o100755 << 16
            z.writestr(cli, '#!/bin/sh\nset -eu\ncat "$(dirname "$0")/weight" > "$6/game.js"\n')
            z.writestr("bin/weight", b"runtime payload")
        profile = self.root / "profile.json"
        profile.write_text(json.dumps({"archive":runtime.name, "sha256":hashlib.sha256(runtime.read_bytes()).hexdigest()}))
        project = self.root/"project.zip"
        with zipfile.ZipFile(project, "w") as z:
            z.writestr("Demo.laya", "{}")
        output_dir = self.root/"prepared"
        rec = prepare_job.prepare("laya-wechat", profile, project, output_dir)
        self.assertFalse(rec["drive"])
        worker = self.root/"vm"
        worker.mkdir()
        result = worker/"final.zip"
        subprocess.run([sys.executable, rec["script"]], cwd=worker, check=True,
                       env=dict(os.environ, STUDIO_INPUT=rec["input"], STUDIO_OUTPUT=str(result)))
        with zipfile.ZipFile(result) as z:
            self.assertEqual(z.read("game.js"), b"runtime payload")
        runtime.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            prepare_job.prepare("laya-wechat", profile, project, self.root/"rejected")
        self.assertFalse((self.root/"rejected").exists())

    def test_trellis_worker_does_not_shadow_upstream(self):
        catalog = json.loads((ROOT / "references/catalog.json").read_text())
        entry = next(row for row in catalog if row["id"] == "trellis")
        worker = ROOT / entry["script"]
        upstream = self.root / "upstream" / "trellis" / "__init__.py"
        upstream.parent.mkdir(parents=True)
        upstream.touch()
        probe = "import importlib.util, sys; sys.path.insert(0, sys.argv[1]); print(importlib.util.find_spec('trellis').origin)"
        result = subprocess.check_output([sys.executable, "-B", "-c", probe, str(worker.parent)],
                                         env=dict(os.environ, PYTHONPATH=str(upstream.parent.parent)),
                                         cwd=self.root, text=True)
        self.assertEqual(Path(result.strip()).resolve(), upstream.resolve())

    def test_trellis_flexicubes_shape_check_and_source_pin(self):
        import l4_trellis

        source = self.root / "flexicubes.py"
        original = b"from kaolin.utils.testing import check_tensor\n"
        source.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "pinned FlexiCubes source"):
            l4_trellis.patch_flexicubes_source(source)
        self.assertEqual(source.read_bytes(), original)
        with patch.object(l4_trellis, "FLEXICUBES_SOURCE_SHA", hashlib.sha256(original).hexdigest()):
            l4_trellis.patch_flexicubes_source(source)
        scope = {}
        exec(source.read_text(), scope)
        check = scope["check_tensor"]
        tensor = SimpleNamespace(shape=(9, 3))
        self.assertTrue(check(tensor, (None, 3), throw=False))
        self.assertFalse(check(tensor, (9, 4), throw=False))
        self.assertFalse(check(tensor, (9,), throw=False))
        with self.assertRaises(ValueError):
            check(tensor, (9, 4), throw=True)


if __name__ == "__main__":
    unittest.main()
