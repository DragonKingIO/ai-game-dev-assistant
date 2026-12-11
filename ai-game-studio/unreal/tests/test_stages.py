"""Regression fixtures for the isolated staged UE worker. No cloud allocation."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import remote
import ue_staged_job as job
import ue_supervisor
RC6_SCRIPTS = ROOT.parent / "scripts"
sys.path.insert(0, str(RC6_SCRIPTS))
import ue_stage_control as control


class StageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ue-stage-tests-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_root_and_passed_receipt_are_not_latest_attempt(self):
        stage = job.Stage(self.root, "compile-cold")
        self.assertEqual(job.root_for(stage), self.root)
        result = {"source_tree_sha256": "original"}
        stage.update("result", result=result)
        self.assertEqual(stage.finish(), 0)
        passed = json.loads((stage.parent / "passed.json").read_text())
        passed["attempt"] = "not-the-latest"
        (stage.parent / "passed.json").write_text(json.dumps(passed))
        self.assertNotEqual(json.loads((stage.parent / "latest.json").read_text())["attempt"],
                            "not-the-latest")

    def test_project_cache_verifies_every_file_and_inventory(self):
        with mock.patch.object(job, "sha256", side_effect=lambda p: p.read_text()):
            project = self.root / "project"
            project.mkdir()
            (project / "one").write_text("digest-one")
            original = {"one": "digest-one"}
            original.update({f"fixture-{index}": "unused" for index in range(4283)})
            (project / "manifest.json").write_text(json.dumps({
                "engine_zip_sha256": job.ENGINE_SHA, "files": original,
            }))
            with mock.patch.object(job, "verify_project_cache", wraps=job.verify_project_cache) as checked:
                for index in range(4283):
                    path = project / f"fixture-{index}"
                    path.write_text("unused")
                self.assertEqual(checked(project), 4284)
                for index in range(4283):
                    (project / f"fixture-{index}").unlink()
            (project / "one").write_text("corrupt")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                job.verify_project_cache(project)

    def test_sse_split_and_png_validator(self):
        import struct
        import zlib
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        raw = b"\x00\x01\x02\x03"
        data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
        image = self.root / "one.png"
        image.write_bytes(data)
        self.assertEqual(job.png_info(image, 1, 1)["width"], 1)
        image.write_bytes(data + b"trailing")
        with self.assertRaises(ValueError):
            job.png_info(image, 1, 1)

    def test_supervisor_records_normal_signal_and_missing_result(self):
        for number, code in enumerate((0, 7)):
            directory = self.root / str(number)
            ue_supervisor.launch([sys.executable, "-c", f"raise SystemExit({code})"], directory,
                                 directory / "exit.json", directory / "process.log")
            for _ in range(1000):
                result = ue_supervisor.outcome(directory)
                if result["kind"] != "pending":
                    break
            self.assertEqual(result["kind"], "worker_lost")
            self.assertEqual(result["worker"]["returncode"], code)

    def test_supervisor_stop_uses_original_process_group(self):
        directory = self.root / "stop"
        ue_supervisor.launch([sys.executable, "-c", "import time; time.sleep(120)"], directory,
                             directory / "exit.json", directory / "process.log")
        result = ue_supervisor.stop(directory / "exit.json")
        self.assertEqual(result["state"], "exited")
        self.assertEqual(result["signal"], 15)

    def test_background_remote_launch_and_outcome(self):
        run_id = "a" * 32
        base = self.root / ("studio-" + run_id)
        (base / "ue-staged/src").mkdir(parents=True)
        (base / "ue-staged/src/ue_supervisor.py").write_text((ROOT / "ue_supervisor.py").read_text())
        script = base / "ue-staged/src/ue_staged_job.py"
        script.write_text("from pathlib import Path\nimport sys,time\n"
                          f"root=Path({str(base)!r})\n"
                          "(root/'stages/editor').mkdir(parents=True,exist_ok=True)\n"
                          "(root/'stages/editor/attempt').mkdir()\n"
                          "(root/'stages/editor/attempt/status.json').write_text('{\\\"status\\\":\\\"passed\\\"}')\n"
                          "(root/'stages/editor/latest.json').write_text(json.dumps({'attempt':'attempt'}))\n")
        script.write_text("import json\n" + script.read_text())
        worker = base / "ue-staged/src/trusted_job.py"
        worker.write_text("")
        with mock.patch.object(remote, "root", return_value=base):
            result = remote.execute({"run_id": run_id, "stage": "editor", "gpu": "L4",
                                     "engine": "unused", "project": "unused", "timeout": 30,
                                     "worker": str(worker), "output": "unused"}, False)
            self.assertEqual(result["status"]["status"], "passed", result)
            self.assertEqual(remote.outcome({"run_id": run_id, "attempt": "attempt"})["status"]["status"],
                             "passed")

    def test_deployment_and_lock_reentrancy(self):
        self.assertEqual(control.WORKER, ROOT)
        archive, sha = control.package(self.root)
        self.assertEqual(set(zipfile.ZipFile(archive).namelist()), set(control.DEPLOYMENT))
        bridge = mock.Mock()
        bridge.session = ("-s", "session")
        bridge.root = "/content/studio-" + "a" * 32
        bridge.e.call.return_value = "AGS_STAGE_JSON " + json.dumps({"ok": True})
        with tempfile.TemporaryDirectory() as folder:
            reply = control.call(self.root, "a" * 32, ROOT / "remote.py",
                                 {"action": "status", "run_id": "a" * 32}, bridge=bridge)
            self.assertTrue(reply["ok"])
            self.assertEqual(bridge.e.call.call_args.args[:3], ("exec", "-s", "session"))
            self.assertIn("runpy.run_path", bridge.e.call.call_args.kwargs["code"])
            self.assertIn("/ue-stage-rpc.py", bridge.e.call.call_args.kwargs["code"])
            with mock.patch.object(control, "owner") as owner:
                control.call(self.root, "a" * 32, ROOT / "remote.py",
                             {"action": "status", "run_id": "a" * 32}, bridge=bridge)
                owner.assert_not_called()

    def test_failed_stage_publishes_diagnostics(self):
        stage = job.Stage(self.root, "compile-cold")
        (stage.directory / "compile.log").write_text("actual compiler error")
        self.assertEqual(job.finish_stage(stage, error=RuntimeError("failed")), 1)
        receipt = json.loads((stage.directory / "status.json").read_text())
        archive = self.root / receipt["result"]["result_archive"]["artifact"]
        self.assertEqual(job.sha256(archive), receipt["result"]["result_archive"]["sha256"])
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.read("compile.log"), b"actual compiler error")
            self.assertEqual(json.loads(bundle.read("status.json"))["status"], "failed")

    def test_remote_unpack_verifies_each_deployed_file(self):
        run_id = "a" * 32
        base = self.root / ("studio-" + run_id)
        base.mkdir()
        archive, sha = control.package(self.root)
        shutil.copyfile(archive, base / archive.name)
        config = {"run_id": run_id, "archive_sha256": sha,
                  "worker_sha256": {name: control.digest(
                      RC6_SCRIPTS / name if name == "ue_stage_control.py" else ROOT / name)
                      for name in control.DEPLOYMENT}}
        with mock.patch.object(remote, "root", return_value=base):
            self.assertEqual(remote.unpack(config)["deployed"], sorted(control.DEPLOYMENT))
            config["worker_sha256"][control.DEPLOYMENT[0]] = "0" * 64
            with self.assertRaises(ValueError):
                remote.unpack(config)

    def test_chunked_fetch_resumes_and_publishes_only_complete_sha(self):
        payload = bytes(range(256)) * 4000
        expected = hashlib.sha256(payload).hexdigest()
        output = self.root / "result.zip"
        source = self.root / "source"
        args = mock.Mock(state=self.root, id="a" * 32, artifact="artifact.zip",
                         output=output, limit=1000)
        stored = bytearray()

        def write_chunk(reply):
            chunk = payload[reply["offset"]:reply["offset"] + reply["bytes"]]
            source.write_bytes(chunk)
            return {"bytes": len(chunk), "sha256": hashlib.sha256(chunk).hexdigest()}

        def run(state, rid, action, **kwargs):
            if action == "workspace-exec":
                printed = []
                namespace = {"__name__": "__main__", "print": printed.append}
                exec(compile(kwargs["script"].read_text(), str(kwargs["script"]), "exec"), namespace)
                return {"stdout": "\n".join(printed)}
            reply = {"offset": len(stored), "bytes": kwargs["artifact"] and kwargs.get("_bytes")}
            if reply["bytes"] is None:
                remote_part = base / kwargs["artifact"]
                reply["bytes"] = remote_part.stat().st_size
                shutil.copyfile(remote_part, kwargs["output"])
            return write_chunk(reply)

        # Use a real remote process for the file-range checks and RC6's mocked
        # authenticated transfer surface for the two RPC calls.
        base = self.root / ("studio-" + args.id)
        base.mkdir()
        artifact = base / "artifact.zip"
        artifact.write_bytes(payload)
        with mock.patch.object(control.compute, "remote", return_value=str(base)), \
                mock.patch.object(control, "owner", side_effect=run):
            args.offset = 0
            first = control.fetch(args)
            stored.extend(payload[:1000])
            self.assertFalse(first["complete"])
            with self.assertRaises(ValueError):
                args.offset = 500
                control.fetch(args)
            args.offset = first["next_offset"]
            while True:
                reply = control.fetch(args)
                stored.extend(payload[args.offset:reply["next_offset"]])
                if reply["complete"]:
                    break
                args.offset = reply["next_offset"]
        self.assertEqual(output.read_bytes(), payload)
        self.assertFalse(output.with_name("result.zip.part").exists())
        self.assertFalse(output.with_name("result.zip.resume.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
