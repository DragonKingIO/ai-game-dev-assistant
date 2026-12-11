"""Offline tests for the standalone job and evidence returned after failure."""
import hashlib
import io
import json
import os
import shutil
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import acceptance
import cloud_acceptance as job
import drive_sync


def png(width, height):
    # Header-only test double for the real renderer outputs.
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)


class AcceptanceTests(unittest.TestCase):
    def test_source_archive_limits_and_atomic_publication(self):
        archive = self.root / "source.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name in ("tripo/first", "tripo/second"):
                info = tarfile.TarInfo(name)
                info.size = 3
                tar.addfile(info, io.BytesIO(b"abc"))
        for setting, limit in (("TRIPO_SOURCE_FILE_BYTES", 2), ("TRIPO_SOURCE_FILES", 1),
                               ("TRIPO_SOURCE_TOTAL_BYTES", 4)):
            with self.subTest(setting=setting), patch.object(job, setting, limit):
                with self.assertRaises(ValueError):
                    job.unpack_tripo(archive, self.work)
                self.assertEqual(list(self.work.iterdir()), [])
        job.unpack_tripo(archive, self.work)
        self.assertEqual((self.work / "tripo/second").read_bytes(), b"abc")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.output = self.root / "result.zip"
        archive = self.root / "source.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for name in [job.CHECKPOINT, *job.TRIPO, job.BLENDER]:
                bundle.writestr(name, name)
        self.vault = self.root / "vault"
        snapshot = drive_sync.sync(archive, self.vault)["snapshot"]
        cache = {"vault": "example/cache", "snapshot": snapshot}
        runtime = {"archive": "example/python.zip", "sha256": "0"*64}
        self.profile = dict(models=cache, tools=cache, sdxl=runtime, triposr=runtime,
                            prompt="A toy on a plain background", seed=42)

    def pipeline(self, optix_failed=False):
        concept = png(896, 768)
        mesh = struct.pack("<4sII", b"glTF", 2, 16) + b"mesh"

        def infer(name, profile, work, src, dest):
            if name == "triposr":
                self.assertEqual(src.read_bytes(), concept)
                dest.write_bytes(mesh)
            else:
                self.assertEqual(json.loads(src.read_bytes())["seed"], 42)
                dest.write_bytes(concept)
            return {}

        def render(work, src, dest, backend="CUDA"):
            self.assertEqual(src.read_bytes(), mesh)
            if backend == "OPTIX" and optix_failed:
                raise RuntimeError("Unavailable in fixture")
            dest.write_bytes(png(640, 640))
            return {"blender_version": "fixture", "engine": "CYCLES", "scene_device": "GPU",
                    "backend": backend, "devices": ["NVIDIA L4"]}

        def exchange(binary, src, dest):
            self.assertEqual(src.read_bytes(), mesh)
            dest.write_bytes(mesh if dest.suffix == ".glb" else b"Kaydara FBX Binary  \x00\x1a\x00fixture")
            counts = dict(mesh_objects=1, vertices=3, triangles=1)
            return dict(format=dest.suffix[1:], blender_version="fixture", empty_scene_before_reimport=True,
                        source_geometry=counts, reimport_geometry=counts)

        with patch.object(job.drive_restore, "vault_root", return_value=self.vault), patch.object(
                job, "infer", side_effect=infer), patch.object(job, "render", side_effect=render), patch.object(
                job, "exchange", side_effect=exchange):
            job.run(self.profile, self.work, self.output)
        with zipfile.ZipFile(self.output) as bundle:
            report = json.loads(bundle.read("report.json"))
            self.assertEqual(set(bundle.namelist()), {"report.json", *report["artifacts"]})
            for name, record in report["artifacts"].items():
                raw = bundle.read(name)
                self.assertEqual(record, {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        return report

    def historical_profile(self):
        project = b"export const beacon = 1;"
        archive = self.vault / "workstation.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            member = tarfile.TarInfo(job.PROJECT_MEMBER)
            member.size = len(project)
            tar.addfile(member, io.BytesIO(project))
        self.profile.update(
            source={"archive": "example/workstation.tar.gz",
                    "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    "member_sha256": hashlib.sha256(project).hexdigest()},
            sdxl={"repo": job.COMFY_REPO, "revision": job.COMFY_REV, "tag": "v0.3.59"},
            triposr=dict(self.profile["models"], revision=job.TRIPO_REV, python="3.13.16"))
        return project

    def test_project_recovery_and_handoff(self):
        expected = self.historical_profile()
        report = self.pipeline()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["stages"]["restore_project"]["details"]["member"], job.PROJECT_MEMBER)
        with zipfile.ZipFile(self.output) as bundle:
            self.assertEqual(bundle.read("beacon.ts"), expected)

    def test_project_integrity_before_models(self):
        self.historical_profile()
        for key in ("sha256", "member_sha256"):
            with self.subTest(key=key), patch.dict(self.profile["source"], {key: "0"*64}):
                report = self.pipeline()
                self.assertEqual(report["stages"]["restore_project"]["status"], "failed")
                self.assertEqual(report["stages"]["restore_sdxl"]["status"], "skipped")
                self.assertEqual(report["artifacts"], {})
                (self.work / "beacon.ts").unlink(missing_ok=True)

    def test_overlay_incompatible_after_verified_restore(self):
        self.historical_profile()
        source = self.root / "overlay-input.zip"
        with zipfile.ZipFile(source, "w") as bundle:
            bundle.writestr("runtime.json", json.dumps(dict(git=job.TRIPO_REV, python="3.13.16",
                                                         platform="incompatible")))
        overlay = self.profile["triposr"]
        overlay["snapshot"] = drive_sync.sync(source, self.vault)["snapshot"]
        with patch.object(job.drive_restore, "vault_root", return_value=self.vault), patch.object(
                job.subprocess, "run") as command, self.assertRaisesRegex(ValueError, "Incompatible"):
            job.setup_historical("triposr", overlay, self.work)
        self.assertEqual(command.call_count, 1)  # Only venv setup, before any pip invocation.
        self.assertTrue((self.work / "overlay/runtime.json").is_file())

    def test_handoff_and_artifacts(self):
        report = self.pipeline()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(set(report["artifacts"]), {"concept.png", "model.glb", "render.png"})

    def test_corrupt_blob_keeps_concept(self):
        digest = hashlib.sha256(job.TRIPO[0].encode()).hexdigest()
        (self.vault / "blobs" / digest[:2] / digest).write_bytes(b"x"*len(job.TRIPO[0]))
        report = self.pipeline()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(set(report["artifacts"]), {"concept.png"})
        self.assertEqual(report["stages"]["restore_triposr"]["error_type"], "ValueError")
        self.assertEqual(report["stages"]["triposr"]["status"], "skipped")

    def test_controller_verifies_each_delivered_artifact(self):
        report = self.pipeline()
        self.assertEqual(acceptance.verify_delivery(self.output, self.profile), report)
        with zipfile.ZipFile(self.output) as original:
            files = {name: original.read(name) for name in original.namelist()}
        files["concept.png"] = bytes(len(files["concept.png"]))
        with zipfile.ZipFile(self.output, "w") as changed:
            for name, data in files.items():
                changed.writestr(name, data)
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            acceptance.verify_delivery(self.output, self.profile)

    def test_extensions_run_after_core_and_verify_independently(self):
        self.profile["extensions"] = ["fbx", "glb", "optix"]
        report = self.pipeline(optix_failed=True)
        self.assertEqual(acceptance.verify_delivery(self.output, self.profile), report)
        self.assertEqual((report["status"], report["core_status"]), ("failed", "passed"))
        self.assertEqual(list(report["stages"])[-4:], ["blender", "optix", "glb", "fbx"])
        self.assertEqual(report["stages"]["optix"]["status"], "failed")
        self.assertEqual(set(report["artifacts"]), {"concept.png", "model.glb", "render.png",
                                                    "exchange.glb", "exchange.fbx"})

    def test_optix_requires_actual_optix_receipt(self):
        self.profile["extensions"] = ["optix"]
        report = self.pipeline()
        self.assertEqual(acceptance.verify_delivery(self.output, self.profile)["status"], "passed")
        self.assertIn("render-optix.png", report["artifacts"])
        report["stages"]["optix"]["details"]["backend"] = "CUDA"
        with zipfile.ZipFile(self.output) as bundle:
            files = {name: bundle.read(name) for name in bundle.namelist()}
        with zipfile.ZipFile(self.output, "w") as bundle:
            for name, raw in files.items():
                bundle.writestr(name, json.dumps(report) if name == "report.json" else raw)
        with self.assertRaisesRegex(ValueError, "OptiX"):
            acceptance.verify_delivery(self.output, self.profile)

    def test_core_failure_skips_requested_extensions(self):
        self.profile["extensions"] = ["glb", "fbx"]
        self.historical_profile()
        self.profile["source"]["sha256"] = "0"*64
        report = self.pipeline()
        self.assertEqual(acceptance.verify_delivery(self.output, self.profile), report)
        self.assertEqual(report["core_status"], "failed")
        self.assertTrue(all(report["stages"][name]["status"] == "skipped" for name in self.profile["extensions"]))

    def test_extensions_allowlist(self):
        for invalid in ("optix", [True], ["glb", "glb"], ["other"], [{"backend": "CUDA"}]):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                job.validate(dict(self.profile, extensions=invalid))

    @unittest.skipUnless(shutil.which("blender"), "requires local Blender")
    def test_real_blender_exchange_roundtrips(self):
        from make_fixture import triangle
        src = self.root / "input.glb"
        src.write_bytes(triangle())
        for name in ("glb", "fbx"):
            with self.subTest(name=name):
                output = self.root / job.EXTENSIONS[name]
                details = job.exchange(shutil.which("blender"), src, output)
                acceptance.verify_extension(name, {"details": details})
                self.assertEqual(details["reimport_geometry"], dict(mesh_objects=1, vertices=3, triangles=1))
                self.assertGreater(output.stat().st_size, 0)

    def test_invalid_profile_before_compute(self):
        self.profile["models"]["vault"] = "../escape"
        src = self.root / "profile.json"
        src.write_text(json.dumps(self.profile))
        with patch.object(acceptance.subprocess, "run") as compute, self.assertRaises(ValueError):
            acceptance.main(["--native-drive", "--profile", str(src), "--output", str(self.output),
                             "--budget-cu", "1", "--timeout", "180"])
        compute.assert_not_called()

    def test_cli_compute_returns_partial_from_isolated_worker(self):
        from test_compute import FAKE
        fake = self.root / "fake-colab"
        fake.write_text(FAKE)
        fake.chmod(0o700)
        (self.root / "mode").touch()
        src = self.root / "profile.json"
        src.write_text(json.dumps(self.profile))
        env = dict(os.environ, PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1",
                   STUDIO_COLAB_CLI=str(fake), FAKE_ROOT=str(self.root),
                   STUDIO_COMPUTE_STATE=str(self.root / "state"))
        result = subprocess.run([sys.executable, str(ROOT / "scripts/acceptance.py"), "--native-drive",
                                 "--profile", str(src), "--budget-cu", "1", "--timeout", "180",
                                 "--output", str(self.output)], cwd=self.root, env=env,
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        with zipfile.ZipFile(self.output) as bundle:
            report = json.loads(bundle.read("report.json"))
            self.assertEqual(report["stages"]["restore_sdxl"]["status"], "failed")
        calls = (self.root / "commands").read_text().splitlines()
        self.assertLess(calls.index("drivemount"), calls.index("upload"))
        self.assertLess(calls.index("download"), calls.index("stop"))


if __name__ == "__main__":
    unittest.main()
