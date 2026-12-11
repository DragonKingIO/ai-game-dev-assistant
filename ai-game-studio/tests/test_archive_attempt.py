"""Offline owner archive regression. All ledger and job files are temporary."""
import base64
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave
import zipfile
import zlib

from make_fixture import triangle

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import archive_attempt as owner
import cpu_object
import cpu_kokoro
import godot_receipt as godot
import job_service as jobs
import l4_trellis
import l4_object
import t4_triposr


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name).resolve()
        self.dst = self.src / "jobs"
        env = patch.dict(os.environ, STUDIO_JOB_STATE=str(self.dst))
        env.start()
        self.addCleanup(env.stop)
        self.jid = "b" * 32
        self.profile = self.src / "profile.json"
        self.output = self.src / "acceptance.zip"
        self.ledger = self.src / "campaign.json"
        (self.src / "campaign.lock").touch(mode=0o600)
        cache = {"vault": "demo/vault", "snapshot": "a" * 64}
        runtime = {"archive": "runtime/archive.zip", "sha256": "c" * 64}
        jobs.compute.save(self.profile, dict(models=cache, tools=cache, triposr=runtime, sdxl=runtime,
                                             seed=9, prompt="unit test"))
        self.attempt = dict(id=self.jid, state="released", exit_code=0,
                            arguments=["--profile", str(self.profile), "--output", str(self.output),
                                       "--timeout", "180", "--allocation-attempts", "1"])
        self.save_ledger()
        self.members = {"concept.png": b"concept", "model.glb": b"m" * (jobs.INLINE + 1),
                        "render.png": b"render"}
        self.report = dict(status="passed", seed=9, stages={name: {"status": "passed"} for name in
                           ("restore_sdxl", "sdxl", "restore_triposr", "triposr", "restore_blender", "blender")},
                           artifacts={name: dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                                      for name, data in self.members.items()})
        self.write_zip()

    def write_zip(self):
        with zipfile.ZipFile(self.output, "w") as z:
            for name, data in self.members.items():
                z.writestr(name, data)
            z.writestr("report.json", json.dumps(self.report))
        self.output.chmod(0o600)

    def save_ledger(self):
        jobs.compute.save(self.ledger, {"attempts": [self.attempt]})

    def archive(self):
        return owner.archive(self.src, self.jid)

    def test_cli_and_concurrent_replay_with_paginated_bytes(self):
        expected = self.output.read_bytes()
        ledger_before = self.ledger.read_bytes()
        cmd = [sys.executable, "-B", str(SCRIPTS / "archive_attempt.py"), "--campaign-dir", str(self.src),
               "--sha256", hashlib.sha256(expected).hexdigest(), self.jid]
        with ThreadPoolExecutor(max_workers=3) as pool:
            receipts = list(pool.map(lambda _: json.loads(subprocess.check_output(cmd)), range(3)))
        self.assertEqual(sum(r["created"] for r in receipts), 1)
        self.assertEqual(self.ledger.read_bytes(), ledger_before)
        self.assertEqual(jobs.call("job_status", {"job_id": self.jid})["status"], "succeeded")
        data = bytearray()
        while True:
            page = jobs.call("job_result", {"job_id": self.jid, "offset": len(data)})
            self.assertTrue(page["ok"], page)
            self.assertEqual(page["report"]["artifacts"], self.report["artifacts"])
            self.assertEqual(page["sha256"], receipts[0]["sha256"])
            data.extend(base64.b64decode(page["data_base64"], validate=True))
            if page["next_offset"] is None:
                break
            self.assertEqual(page["next_offset"], len(data))
        self.assertEqual(data, expected)
        self.assertFalse(any(path.stat().st_mode & 0o077 for path in self.dst.rglob("*")))
        self.assertNotIn("archive_attempt", jobs.TOOLS)

    def test_ineligible_attempts(self):
        for change in (dict(state="reserved"), dict(state="finished"), dict(exit_code=1),
                       dict(exit_code=False), dict(recipe="cpu-probe"), dict(id="a"*32)):
            with self.subTest(change=change), patch.dict(self.attempt, change):
                self.save_ledger()
                with self.assertRaises(ValueError):
                    self.archive()
        for attempts in ([self.attempt]*2, []):
            jobs.compute.save(self.ledger, {"attempts": attempts})
            with self.assertRaises(ValueError):
                self.archive()
        self.assertFalse(self.dst.exists())

    def test_two_successful_attempts_claim_same_bytes(self):
        other = dict(self.attempt, id="e"*32)
        jobs.compute.save(self.ledger, {"attempts": [self.attempt, other]})
        with self.assertRaisesRegex(ValueError, "share an output"):
            self.archive()
        self.assertFalse(self.dst.exists())

    def test_unsafe_sources_and_arguments(self):
        for args in (self.attempt["arguments"] + ["--profile", str(self.profile)],
                     ["--profile", "../profile.json", "--output", str(self.output)],
                     ["--profile", str(self.profile), "--output", str(self.src / "other.zip")]):
            with patch.dict(self.attempt, arguments=args):
                self.save_ledger()
                with self.assertRaises(ValueError):
                    self.archive()
        self.save_ledger()
        original = self.output.rename(self.src / "elsewhere")
        self.output.symlink_to(original)
        with self.assertRaises(ValueError):
            self.archive()
        self.output.unlink()
        os.link(original, self.output)
        with self.assertRaises(ValueError):
            self.archive()
        self.output.unlink()
        original.rename(self.output)
        self.output.chmod(0o666)
        with self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(self.dst.exists())

    def test_bad_receipts_and_conflicts(self):
        with self.assertRaisesRegex(ValueError, "ZIP digest"):
            owner.archive(self.src, self.jid, "0"*64)
        self.archive()
        original_zip = self.output.read_bytes()
        self.members["concept.png"] = b"corrupt"
        self.write_zip()
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.archive()
        self.output.write_bytes(original_zip)
        folder = self.dst / self.jid
        path = folder / jobs.FILENAMES["cloud"]
        path.write_bytes(bytes(path.stat().st_size))
        with self.assertRaisesRegex(ValueError, "archived bytes"):
            self.archive()
        jobs.compute.save(folder / "state.json", {"job_id": self.jid, "operation": "fixture", "status": "queued"})
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.archive()
        self.assertEqual(jobs.read_json(folder / "state.json")["status"], "queued")

    def test_partial_delivery_and_busy_campaign(self):
        with (self.src / "campaign.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.archive()
        self.report["stages"]["blender"]["status"] = "failed"
        self.report["status"] = "failed"
        del self.members["render.png"], self.report["artifacts"]["render.png"]
        self.write_zip()
        with self.assertRaisesRegex(ValueError, "Delivery failed"):
            self.archive()
        self.assertFalse(self.dst.exists())

    def test_failure_before_publish_is_retryable(self):
        with patch.object(jobs.compute, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.archive()
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertTrue(self.archive()["created"])


class FixedArchiveChecks:
    hardware = "cpu"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.campaign = root / "campaign"
        self.campaign.mkdir(mode=0o700)
        self.jobs = root / "jobs"
        self.jobs.mkdir(mode=0o700)
        env = patch.dict(os.environ, STUDIO_JOB_STATE=str(self.jobs))
        env.start()
        self.addCleanup(env.stop)
        self.jid = "b" * 32
        self.subject = "c" * 64
        self.origin = "d" * 64
        self.save = jobs.compute.save
        binding = self.campaign.stat()
        self.binding = dict(directory=str(self.campaign), identity=[binding.st_dev, binding.st_ino])
        self.save(self.jobs / "campaign-binding.json", self.binding)
        (self.campaign / "campaign.lock").touch(mode=0o600)
        home = self.campaign / "subject-routes" / ("studio-" + self.jid)
        home.mkdir(parents=True, mode=0o700)
        self.route_file = home / "lease-route.json"
        self.route = dict(name=home.name, iss=owner.subject_dispatch.ISSUER, id="e"*32,
                          route="official", subject_key=self.subject, registry=str(root / "unused-settings"))
        self.save(self.route_file, self.route)
        self.runtime = self.campaign / ("compute-" + self.subject)
        (self.runtime / "terminated").mkdir(parents=True, mode=0o700)
        self.stop_file = self.runtime / "terminated" / (self.jid + ".json")
        self.stop = dict(attempt_id=self.jid, confirmed_stop=True, hardware=self.hardware,
                         started=1, ended=2, peak_rate=1, debit=0)
        self.save(self.stop_file, self.stop)
        self.output = self.campaign / f"{self.jid}-{self.recipe}.zip"
        self.make_members()
        self.write_zip()
        self.row = dict(id=self.jid, recipe=self.recipe, state="released", exit_code=0,
                        before=dict(compute_subject=self.subject),
                        after=dict(compute_subject=self.subject, active=0, rate=0),
                        compute_subject=self.subject)
        self.row[self.digest_field] = godot.sha(self.members[self.artifact])
        self.ledger = dict(attempts=[self.row], multi_meter=dict(version=1, origin=self.origin,
                           accounts={self.origin: {}, self.subject: {}}, legacy_count=0))
        self.save(self.campaign / "campaign.json", self.ledger)

    def write_zip(self):
        with zipfile.ZipFile(self.output, "w") as archive:
            for name, data in self.members.items():
                archive.writestr(name, data)
        self.output.chmod(0o600)
        self.sha = godot.sha(self.output.read_bytes())

    def archive(self):
        return owner.archive(self.campaign, self.jid, self.sha)

    def test_studio_cli_exact_bytes_replay_and_public_fields(self):
        cli = [sys.executable, "-B", str(SCRIPTS / "studio.py"), "archive-attempt",
               "--state", str(self.campaign), "--sha256", self.sha, self.jid]
        created = json.loads(subprocess.check_output(cli))
        self.assertTrue(created["created"])
        self.assertFalse(self.archive()["created"])
        public = jobs.call("job_result", {"job_id": self.jid})
        self.assertEqual(base64.b64decode(public.pop("data_base64")), self.output.read_bytes())
        self.assertEqual(public["sha256"], self.sha)
        report = public["report"]
        self.assertEqual(set(report), {"status", "attempt_id", "recipe", "artifacts"})
        self.assertEqual(report["recipe"], self.recipe)
        self.assertEqual(report["artifacts"][self.artifact],
                         {"bytes": len(self.members[self.artifact]), "sha256": self.row[self.digest_field]})
        metadata = json.dumps([created, public, jobs.call("job_logs", {"job_id": self.jid}),
                               jobs.call("job_status", {"job_id": self.jid})])
        for private in (str(self.campaign.parent), self.subject, self.route["id"], "registry", "archive_source"):
            self.assertNotIn(private, metadata)

    def test_origin_subject_uses_original_compute_directory(self):
        self.ledger["multi_meter"]["origin"] = self.subject
        self.save(self.campaign / "campaign.json", self.ledger)
        self.runtime.rename(self.campaign / "compute")
        self.assertTrue(self.archive()["created"])

    def test_requires_formal_binding_and_original_lease_subject(self):
        for path, record, overrides in (
                (self.jobs / "campaign-binding.json", self.binding, {"identity": [0, 0]}),
                (self.route_file, self.route, {"subject_key": self.origin}),
                (self.route_file, self.route, {"name": "studio-" + "f"*32}),
                (self.stop_file, self.stop, {"confirmed_stop": 1}),
                (self.stop_file, self.stop, {"hardware": "L4" if self.hardware != "L4" else "T4"}),
                (self.stop_file, self.stop, {"attempt_id": "f"*32})):
            with self.subTest(fields=list(overrides)):
                self.save(path, dict(record, **overrides))
                with self.assertRaises(ValueError):
                    self.archive()
                self.save(path, record)
        self.save(self.runtime / "job.json", dict(campaign_attempt_id=self.jid))
        with self.assertRaisesRegex(ValueError, "holds compute lease"):
            self.archive()
        (self.runtime / "job.json").unlink()
        other = self.campaign / "compute" / "terminated"
        other.mkdir(parents=True)
        self.stop_file.rename(other / self.stop_file.name)
        with self.assertRaises(FileNotFoundError):
            self.archive()
        self.assertFalse((self.jobs / self.jid).exists())

    def test_requires_settlement_both_digests_and_valid_zip(self):
        for digest in (None, "0"*64):
            with self.assertRaises(ValueError):
                owner.archive(self.campaign, self.jid, digest)
        for change in ({self.digest_field: "0"*64}, dict(exit_code=False), dict(state="finished"),
                       dict(after=dict(compute_subject=self.origin, active=0, rate=0)),
                       dict(after=dict(compute_subject=self.subject, active=1, rate=0))):
            with patch.dict(self.row, change):
                self.save(self.campaign / "campaign.json", self.ledger)
                with self.assertRaises(ValueError):
                    self.archive()
        self.save(self.campaign / "campaign.json", self.ledger)
        self.members[self.artifact] = b"corrupt"
        self.write_zip()
        with self.assertRaises(ValueError):
            self.archive()
        self.assertFalse((self.jobs / self.jid).exists())


class GodotArchiveTests(FixedArchiveChecks, unittest.TestCase):
    recipe = "cpu-godot"
    digest_field = "pck_sha256"
    artifact = "fixture.pck"

    def make_members(self):
        # Minimal v4 PCK directory with four separately checksummed payloads.
        names = [b"project.binary", b"triangle.obj.import", b"Main.tscn", b".godot/imported/triangle.obj-demo"]
        entries = bytearray()
        for offset, name in enumerate(names):
            entries.extend(struct.pack("<I", len(name)) + name)
            entries.extend(struct.pack("<QQ16sI", offset, 1, hashlib.md5(b"x").digest(), 0))
        pack = struct.pack("<4s5I2Q", b"GDPC", 4, 4, 7, 2, 2, 104, 108).ljust(104, bytes(1))
        self.members = {"fixture.pck": pack + b"xxxx" + struct.pack("<I", 4) + entries,
                        "Main.tscn": b'[node name="EditedTriangle" type="MeshInstance3D" parent="."] res://triangle.obj'}
        logs = [godot.VERSION, "import", "STUDIO_EDIT saved=1 surfaces=1", "STUDIO_RUN source vertices=3",
                "export", "STUDIO_RUN packed vertices=3"]
        self.members.update({stage+".log": log.encode() for stage, log in zip(godot.STAGES, logs)})
        artifacts = {name: dict(bytes=len(data), sha256=godot.sha(data)) for name, data in self.members.items()}
        receipt = dict(fixture="godot-linux-cpu-v1", platform="Linux/x86_64", editor_sha256=godot.EDITOR_SHA,
                       editor_bytes=godot.EDITOR_BYTES, artifacts=artifacts,
                       stages={stage: dict(exit=0, elapsed_ms=1) for stage in godot.STAGES})
        self.members["receipt.json"] = json.dumps(receipt).encode()


class KokoroArchiveTests(FixedArchiveChecks, unittest.TestCase):
    recipe = "cpu-kokoro"
    digest_field = "wav_sha256"
    artifact = "voice.wav"

    def make_members(self):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as audio:
            audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            audio.writeframes(struct.pack("<hh", 1000, -1000) * 1200)
        data = stream.getvalue()
        receipt = dict(system="Linux", backend=["CPUExecutionProvider"], frames=2400,
                       weights={name: sha for name, (_, sha) in cpu_kokoro.FILES.items()},
                       cached_recheck=len(cpu_kokoro.FILES), sha256=hashlib.sha256(data).hexdigest())
        self.members = {"receipt.json": json.dumps(receipt).encode(), "voice.wav": data}

    def test_matching_hashes_still_require_fixed_model_and_cpu_backend(self):
        receipt = json.loads(self.members["receipt.json"])
        for change in (dict(backend=["CUDAExecutionProvider"]), dict(weights={}), dict(cached_recheck=0)):
            with self.subTest(change=change):
                self.members["receipt.json"] = json.dumps(dict(receipt, **change)).encode()
                self.write_zip()
                with self.assertRaisesRegex(ValueError, "Invalid backend, model or artifact receipt"):
                    self.archive()
                self.assertFalse((self.jobs / self.jid).exists())


class TrellisArchiveTests(FixedArchiveChecks, unittest.TestCase):
    recipe = "l4-trellis"
    hardware = "L4"
    digest_field = "glb_sha256"
    artifact = "model.glb"

    def make_members(self):
        glb = triangle()
        json_size, = struct.unpack_from("<I", glb, 12)
        doc = json.loads(glb[20:20 + json_size])
        doc["meshes"][0]["primitives"] *= 100
        chunk = json.dumps(doc).encode()
        chunk += b" " * (-len(chunk) % 4)
        binary_chunk = glb[20 + json_size:]
        model = (struct.pack("<4sIII4s", b"glTF", 2, 20 + len(chunk) + len(binary_chunk), len(chunk), b"JSON")
                 + chunk + binary_chunk)
        receipt = dict(recipe=self.recipe, input_sha256=l4_trellis.INPUT_SHA, models=l4_trellis.MODEL_FILES,
                       revisions=l4_trellis.REVISIONS, drive_mounted=False, boot_sha256="a"*64,
                       driver="550.54.15", gpu_mib=23000, cached_weights=0, download_seconds=1, setup_seconds=1,
                       metrics=dict(device="NVIDIA L4", cuda="12.1", torch="2.4.0+cu121", seed=42,
                                    peak_allocated_bytes=1024, inference_seconds=1),
                       glb_sha256=godot.sha(model), mesh=jobs.asset_format.inspect_glb(model))
        self.members = {"receipt.json": json.dumps(receipt).encode(), "model.glb": model}

    def test_zip_bound_and_digest_checked_before_verifier(self):
        with patch.object(l4_trellis, "verify", wraps=l4_trellis.verify) as verify:
            for pin in (None, "0"*64):
                with self.assertRaisesRegex(ValueError, "ZIP"):
                    owner.archive(self.campaign, self.jid, pin)
            with patch.object(l4_trellis, "ARCHIVE_LIMIT", self.output.stat().st_size - 1):
                with self.assertRaisesRegex(ValueError, "source file or size"):
                    self.archive()
            verify.assert_not_called()
        self.assertFalse((self.jobs / self.jid).exists())

    def test_matching_hashes_still_require_validated_l4_receipt(self):
        receipt = json.loads(self.members["receipt.json"])
        receipt["metrics"]["device"] = "NVIDIA T4"
        self.members["receipt.json"] = json.dumps(receipt).encode()
        self.write_zip()
        with self.assertRaisesRegex(ValueError, "Invalid TRELLIS mesh or CUDA receipt"):
            self.archive()
        self.assertFalse((self.jobs / self.jid).exists())


class TripoSRArchiveTests(FixedArchiveChecks, unittest.TestCase):
    recipe = "t4-triposr"
    hardware = "T4"
    digest_field = "glb_sha256"
    artifact = "model.glb"

    def make_members(self):
        model = triangle()
        receipt = dict(recipe=self.recipe, input_sha256=t4_triposr.INPUT_SHA, models=t4_triposr.MODEL_FILES,
                       revision="107cefdc244c39106fa830359024f6a2f1c78871", drive_mounted=False,
                       metrics=dict(device="Tesla T4", torch="2.14.1+cu130", peak_allocated_bytes=1024,
                                    inference_seconds=1),
                       glb_sha256=godot.sha(model), mesh=jobs.asset_format.inspect_glb(model))
        self.members = {"receipt.json": json.dumps(receipt).encode(), "model.glb": model}


class SDXLT4ArchiveTests(FixedArchiveChecks, unittest.TestCase):
    recipe = "t4-object-infer"
    hardware = "T4"
    digest_field = "image_sha256"
    artifact = "concept.png"

    def make_members(self):
        def chunk(tag, body):
            return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
        frame = (b"\x89PNG\r\n\x1a\n"
                 + chunk(b"IHDR", struct.pack(">IIBBBBB", 896, 768, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(bytes(768 * (896 * 3 + 1)))) + chunk(b"IEND", b""))
        source, size, digest = cpu_object.WEIGHT
        self.metrics = dict(device="Tesla T4", torch="fixture", peak_allocated_bytes=100, inference_seconds=2)
        self.model_report = dict(recipe=self.recipe, hardware=self.hardware, drive_mounted=False,
                                 boot_sha256="a" * 64, prompt=l4_object.PROMPT, metrics=self.metrics,
                                 resources=[dict(source=source, bytes=size, actual_sha256=digest, first="committed",
                                                 second="cache_hit", elapsed_s=1, disk_free_before=size, disk_free_after=1)],
                                 image_sha256=godot.sha(frame))
        self.members = {"receipt.json": json.dumps(self.model_report).encode(), self.artifact: frame}

    def setUp(self):
        super().setUp()
        self.row.update(private_tools=False, boot_sha256=self.model_report["boot_sha256"], **self.metrics)
        self.save(self.campaign / "campaign.json", self.ledger)

    def test_archive_rejects_unmatched_runtime(self):
        self.row["boot_sha256"] = "b" * 64
        self.save(self.campaign / "campaign.json", self.ledger)
        with self.assertRaisesRegex(ValueError, "runtime mismatch"):
            self.archive()


class BlenderT4ArchiveTests(FixedArchiveChecks, unittest.TestCase):
    recipe = "t4-blender-render"
    hardware = "T4"
    digest_field = "render_sha256"
    artifact = "render.png"

    def make_members(self):
        frame, _ = jobs.asset_preview.render(triangle())
        self.members = {"render.png": frame}

    def write_zip(self):
        self.output = self.output.with_suffix(".png")
        self.output.write_bytes(self.members[self.artifact])
        self.output.chmod(0o600)
        self.sha = godot.sha(self.output.read_bytes())

    def test_studio_cli_exact_bytes_replay_and_public_fields(self):
        cli = [sys.executable, "-B", str(SCRIPTS / "studio.py"), "archive-attempt",
               "--state", str(self.campaign), "--sha256", self.sha, self.jid]
        self.assertTrue(json.loads(subprocess.check_output(cli))["created"])
        self.assertFalse(self.archive()["created"])
        result = jobs.call("job_result", {"job_id": self.jid})
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(result["data_base64"]))) as bundle:
            self.assertEqual(bundle.namelist(), [self.artifact])
            self.assertEqual(bundle.read(self.artifact), self.output.read_bytes())
        self.assertEqual(result["report"]["artifacts"][self.artifact]["sha256"], self.sha)

    def test_drive_render_archive_includes_pinned_evidence(self):
        evidence = self.output.with_suffix(".evidence.json")
        self.save(evidence, dict(runtime=dict(source="drive", archive_sha256=
                      "4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6"),
                  cycles=dict(version="4.3.2", engine="CYCLES", device="GPU", backend="CUDA", devices=["Tesla T4"]),
                  prepare_seconds=3, render_seconds=5, memory=dict(samples=0, peak_device_used_mib=None),
                  frame_sha256=self.sha))
        evidence_sha = jobs.compute.sha(evidence)
        self.row.update(require_blender_evidence=True, blender_evidence_sha256=evidence_sha, cycles_backend="CUDA")
        self.save(self.campaign / "campaign.json", self.ledger)
        self.assertTrue(self.archive()["created"])
        result = jobs.call("job_result", {"job_id": self.jid})
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(result["data_base64"]))) as bundle:
            self.assertEqual(bundle.read("evidence.json"), evidence.read_bytes())
        evidence.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "evidence digest mismatch"):
            self.archive()


if __name__ == "__main__":
    unittest.main()
