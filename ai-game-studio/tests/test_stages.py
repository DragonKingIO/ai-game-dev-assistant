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
import time
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "unreal"))
import remote
import dev_cache
import ue_staged_job as job
import ue_supervisor
RC6_SCRIPTS = ROOT / "scripts"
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
        self.assertEqual(job.root_for(stage).resolve(), self.root.resolve())
        attempt = self.root / "attempts/background"
        attempt.mkdir(parents=True)
        parent = self.root / "stages/editor"
        parent.mkdir(parents=True)
        (parent / "background").symlink_to(attempt, target_is_directory=True)
        (parent / "latest.json").write_text('{"attempt": "background", "pending": true}')
        background = job.Stage(self.root, "editor")
        self.assertEqual(job.root_for(background).resolve(), self.root.resolve())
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
            original.update({f"fixture-{index}": "unused" for index in range(4282)})
            (project / "manifest.json").write_text(json.dumps({
                "engine_zip_sha256": job.ENGINE_SHA, "files": original,
            }))
            with mock.patch.object(job, "verify_project_cache", wraps=job.verify_project_cache) as checked:
                for index in range(4282):
                    path = project / f"fixture-{index}"
                    path.write_text("unused")
                self.assertEqual(checked(project), 4283)
                for index in range(4282):
                    (project / f"fixture-{index}").unlink()
            (project / "one").write_text("corrupt")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                job.verify_project_cache(project)

    def test_private_directory_tightens_an_existing_controlled_directory(self):
        directory = self.root / "private"
        directory.mkdir(mode=0o755)
        with mock.patch.object(job.os, "getuid", return_value=0), \
                mock.patch.object(job.shutil, "chown"):
            job.private_directory(directory, mock.Mock(pw_name="owner", pw_uid=directory.stat().st_uid,
                                                        pw_gid=directory.stat().st_gid))
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)

    def test_private_job_input_is_exclusive_and_worker_owned(self):
        path = self.root / "input.json"
        user = mock.Mock(pw_name="owner", pw_uid=1001, pw_gid=1001)
        with mock.patch.object(job.os, "getuid", return_value=0), \
                mock.patch.object(job.shutil, "chown") as chown:
            job.private_file(path, '{"action":"restore"}', user)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        chown.assert_called_once_with(path, "owner", 1001)
        with self.assertRaisesRegex(ValueError, "Refusing to replace"):
            job.private_file(path, "changed", user)

    def test_ubt_actions_accepts_the_linux_no_uba_suffix(self):
        log = self.root / "compile.log"
        log.write_text("[4/6] Compile UE5ColabSmoke.cpp [NoUba]\n"
                       "[5/6] Link libUnrealEditor-UE5ColabSmoke.so [NoUba]\n")
        receipt = job.ubt_actions(log)
        self.assertEqual(receipt["compile_actions"], 1)
        self.assertEqual(receipt["link_actions"], 1)
        self.assertEqual(receipt["actions"][0]["value"], "UE5ColabSmoke.cpp")

    def test_restored_cache_incremental_build_rejects_a_second_compile_action(self):
        native = self.root / "work/UE5ColabSmoke"
        source = native / "Source/UE5ColabSmoke/UE5ColabSmoke.cpp"
        source.parent.mkdir(parents=True)
        stage = job.Stage(self.root, "compile-edited")
        compile_line = "[1/3] Compile UE5ColabSmoke.cpp\n"
        for compiler_output, should_pass in (
            (compile_line, True),
            (compile_line + "[2/3] Compile AnotherFile.cpp\n", False),
        ):
            with self.subTest(should_pass=should_pass):
                source.write_text("// baseline\n")
                baseline = {"source_sha256": job.sha256(source), "project": str(native)}

                def passed_stage(_, name):
                    if name == "compile-cold":
                        raise FileNotFoundError
                    return None, {"result": baseline}

                def compile_fixture(*args, **kwargs):
                    (stage.directory / "compile.log").write_text(compiler_output + "[3/3] Link Fixture.so\n")

                args = mock.Mock(gpu="L4", run_id="owned", timeout=10)
                with mock.patch.object(job, "passed_stage", side_effect=passed_stage), \
                        mock.patch.object(job, "environment", return_value={}), \
                        mock.patch.object(job, "check_sdk", return_value={}), \
                        mock.patch.object(job, "prepare_project_ddc"), \
                        mock.patch.object(job, "run_process", side_effect=compile_fixture):
                    if should_pass:
                        result = job.compile_stage(args, self.root, None, self.root, self.root, stage)
                        self.assertEqual(result["receipt"]["compile_actions"], 1)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "exactly the expected source file"):
                            job.compile_stage(args, self.root, None, self.root, self.root, stage)
                        receipt = json.loads((stage.directory / "receipt.json").read_text())
                        self.assertEqual(receipt["compile_actions"], 2)

    def test_development_cache_preserves_build_files_and_rejects_changed_environment(self):
        native, ddc, home = self.root / "native", self.root / "ddc", self.root / "home"
        for path in ("UE5ColabSmoke.uproject", "Source/Fixture.cpp",
                     "Binaries/Linux/fixture", "Intermediate/fixture.o"):
            entry = native / path
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text(path)
            entry.chmod(0o700)
            os.utime(entry, (1234, 1234))
        ddc.mkdir()
        (ddc / "a.udd").write_bytes(b"ddc")
        default_xml = (b'<?xml version="1.0" encoding="utf-8" ?>\n'
                       b'<Configuration xmlns="https://www.unrealengine.com/BuildConfiguration">\n'
                       b'</Configuration>\n')
        env_xml = (b'<?xml version="1.0" encoding="UTF-8"?>\n'
                   b'<Configuration xmlns="https://www.unrealengine.com/BuildConfiguration" />')
        for name in dev_cache.UBT_ENTRIES:
            root, path = name.split("/", 1)
            xml = (home if root == "ubt-home" else native) / path
            xml.parent.mkdir(parents=True, exist_ok=True)
            xml.write_bytes(env_xml if xml.name.startswith("UnrealBuildTool.Env.") else default_xml)
            os.utime(xml, (1290, 1290))
        archive = self.root / "fixture.tgz"
        identity = {"native_path": "/stable/native", "gpu": "L4"}
        inventory = dev_cache.build(archive, identity, native, ddc, home)
        with self.assertRaisesRegex(ValueError, "environment or inventory"):
            dev_cache.extract(archive, self.root / "reject", dict(identity, gpu="T4"))
        target = self.root / "cache-restore"
        self.assertEqual(dev_cache.extract(archive, target, identity), inventory)
        binary = target / "native/Binaries/Linux/fixture"
        self.assertEqual(binary.read_text(), "Binaries/Linux/fixture")
        self.assertEqual(binary.stat().st_mode & 0o777, 0o700)
        self.assertEqual(binary.stat().st_mtime, 1234)
        self.assertEqual((target / "ddc/a.udd").read_bytes(), b"ddc")
        restored_home = self.root / "restored-home"
        restored_home.mkdir()
        restored_native = self.root / "restored-native"
        user = mock.Mock(pw_uid=os.getuid(), pw_gid=os.getgid())
        with mock.patch.object(dev_cache.subprocess, "run"):
            receipt = dev_cache.publish_restored(target, restored_native, ddc, user, restored_home)
        self.assertEqual(receipt["ubt_configuration_files"], 3)
        for name in dev_cache.UBT_ENTRIES:
            root, path = name.split("/", 1)
            xml = (restored_home if root == "ubt-home" else restored_native) / path
            self.assertEqual(dev_cache.digest(xml), inventory[name])
            self.assertEqual(xml.stat().st_mtime, 1290)
        (native / dev_cache.PROJECT_UBT_CONFIG).write_text("non-default configuration")
        with self.assertRaisesRegex(ValueError, "generated UBT configuration"):
            dev_cache.build(self.root / "unsafe.tgz", identity, native, ddc, home)

    def test_restore_keeps_root_only_for_the_trusted_drive_pinning_entry(self):
        stage = mock.Mock()
        stage.directory = self.root
        user = mock.Mock(pw_name="ue5lab", pw_uid=1001, pw_gid=1001)
        worker = self.root / "trusted_job.py"
        worker.touch()
        args = mock.Mock(worker=worker)
        popen = mock.Mock()
        popen.pid = 12345
        popen.poll.return_value = 0
        popen.returncode = 0
        with mock.patch.object(job.subprocess, "Popen", return_value=popen) as spawn:
            result = job.run_process(user, [sys.executable, "-B", str(worker)], {}, self.root,
                                     self.root / "restore.log", stage, 10, drop_privileges=False)
        self.assertEqual(result["returncode"], 0)
        child = spawn.call_args.kwargs["preexec_fn"]
        with mock.patch.object(job.os, "getuid", return_value=0), \
                mock.patch.object(job.os, "initgroups") as groups, \
                mock.patch.object(job.os, "setuid") as setuid:
            child()
        groups.assert_not_called()
        setuid.assert_not_called()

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

    def test_editor_launches_from_the_project_directory(self):
        from types import SimpleNamespace

        engine = self.root / "engine-state"
        marker = engine / "engine/.studio-engine-sha256"
        marker.parent.mkdir(parents=True)
        marker.write_text(job.ENGINE_SHA + "\n")
        project = self.root / "project-state/work/CityCircuit.uproject"
        project.parent.mkdir(parents=True)
        (project.parent / "Saved").mkdir()
        (project.parent / "Saved/studio-editor-world-ready").touch()
        stage = job.Stage(self.root, "editor")
        wrapper = stage.directory / "exit.json"
        wrapper.write_text('{"state":"running","pid":54321}')
        launched = []

        def launch_editor(command, cwd, exit_record, log, **kwargs):
            self.assertEqual(exit_record, stage.directory / "editor-exit.json")
            self.assertTrue(kwargs["private_network"])
            launched.append((command, cwd))
            (project.parent / "Saved/studio-editor-world-ready").touch()
            Path(exit_record).write_text(json.dumps({"state": "running"}))
            Path(log).write_text("R4_DRIVING_TOOLSET_REGISTERED True\n")
            return {"pid": 12345, "network_namespace": "net:[12345]"}

        args = SimpleNamespace(gpu="L4", run_id="a" * 32, width=1920, height=1080,
                               timeout=1, tool="round4")
        real_read_text = Path.read_text
        with mock.patch.object(job, "passed_stage"), \
                mock.patch.object(job, "prepare_work", return_value=project), \
                mock.patch.object(job, "graphics_environment", return_value={}), \
                mock.patch.object(job, "environment", return_value={}), \
                mock.patch.object(job, "prepare_project_ddc", return_value={}), \
                mock.patch.object(job, "launch", side_effect=launch_editor), \
                mock.patch.object(job, "socket_owned", return_value=True), \
                mock.patch.object(job, "hardware_proof", return_value={"vk_name": "NVIDIA L4"}), \
                mock.patch.object(job, "verify_selected_gpu"), \
                mock.patch.object(job.shutil, "chown"), \
                mock.patch.object(job, "resource_sample", return_value={}), \
                mock.patch.object(Path, "read_text", new=lambda path, *args, **kwargs: (
                    "fixture-boot\n" if str(path) == "/proc/sys/kernel/random/boot_id"
                    else real_read_text(path, *args, **kwargs))):
            job.editor_stage(args, self.root, SimpleNamespace(pw_name="owner", pw_uid=1000, pw_gid=1000),
                             engine, self.root / "project-state", stage)
        self.assertEqual(len(launched), 1)
        self.assertEqual(launched[0][1], project.parent)
        self.assertEqual(json.loads(wrapper.read_text())["pid"], 54321)

    def test_background_remote_launch_and_outcome(self):
        run_id = "a" * 32
        base = self.root / ("studio-" + run_id)
        (base / "ue-staged/src-fixture").mkdir(parents=True)
        (base / "ue-staged/src-fixture/ue_supervisor.py").write_text((ROOT / "unreal/ue_supervisor.py").read_text())
        script = base / "ue-staged/src-fixture/ue_staged_job.py"
        script.write_text("from pathlib import Path\nimport sys\n"
                          "try:\n"
                          f" base=Path({str(base)!r})\n"
                          " attempt='attempt' if '--attempt' not in sys.argv else sys.argv[sys.argv.index('--attempt')+1]\n"
                          " parent=base/'stages'/'editor'; parent.mkdir(parents=True,exist_ok=True)\n"
                          " target=base/'attempts'/attempt if (base/'attempts').is_dir() else parent/attempt\n"
                          " target.mkdir(exist_ok='--attempt' in sys.argv)\n"
                          " import json\n"
                          " options={key:sys.argv[sys.argv.index('--'+key)+1] for key in ('width','height','tool')}\n"
                          " (target/'status.json').write_text(json.dumps(dict(status='passed',options=options)))\n"
                          " (parent/'latest.json').write_text(json.dumps({'attempt':attempt}))\n"
                          "except Exception:\n"
                          " import traceback;traceback.print_exc()\n"
                          " raise\n")
        script.write_text("import json\n" + script.read_text())
        worker = base / "ue-staged/src-fixture/trusted_job.py"
        worker.write_text("")
        with mock.patch.object(remote, "root", return_value=base):
            config = {"run_id": run_id, "stage": "editor", "gpu": "L4",
                                     "engine": "unused", "project": "unused", "timeout": 30,
                      "worker": str(worker), "output": "unused"}
            result = remote.execute(config, False)
            self.assertEqual(result["status"]["status"], "passed", result)
            self.assertEqual(result["status"]["options"],
                             {"width": "1920", "height": "1080", "tool": "capture_boulevard"})
            with self.assertRaisesRegex(ValueError, "uniquely identified"):
                remote.outcome({"run_id": run_id, "attempt": "attempt"})
            launched = remote.execute(dict(config, editor_capture="capture_low"), True)
            attempt = launched["attempt"]
            deadline = time.monotonic() + 5
            current = remote.outcome({"run_id": run_id, "attempt": attempt})
            while (current.get("status", {}).get("status") != "passed"
                   or current["worker"]["state"] != "exited") and time.monotonic() < deadline:
                time.sleep(.02)
                current = remote.outcome({"run_id": run_id, "attempt": attempt})
            final = current
            self.assertEqual(final["worker"]["state"], "exited", final)
            self.assertEqual(final["status"]["status"], "passed", final)
            self.assertEqual(final["status"]["options"],
                             {"width": "640", "height": "360", "tool": "capture_low"})

    def test_background_outcome_ignores_same_id_in_other_stages(self):
        run_id = "b" * 32
        base = self.root / ("studio-" + run_id)
        target = base / "attempts/attempt"
        target.mkdir(parents=True)
        other = base / "attempts/other"
        other.mkdir()
        (target / "status.json").write_text('{"status":"passed"}')
        for name, attempt in (("editor", target), ("pie", target)):
            (base / "stages" / name).mkdir(parents=True)
            (base / "stages" / name / "attempt").symlink_to(attempt, target_is_directory=True)
        (base / "stages/pie/other").symlink_to(other, target_is_directory=True)
        with mock.patch.object(remote, "root", return_value=base):
            with self.assertRaisesRegex(ValueError, "uniquely identified"):
                remote.outcome({"run_id": run_id, "attempt": "attempt"})
            result = remote.outcome({"run_id": run_id, "stage": "editor", "attempt": "attempt"})
            self.assertEqual(result["status"]["status"], "passed")

    def test_deployment_and_lock_reentrancy(self):
        self.assertEqual(control.WORKER, ROOT / "unreal")
        archive, sha = control.package(self.root)
        self.assertEqual(set(zipfile.ZipFile(archive).namelist()), set(control.DEPLOYMENT) | {"remote.py"})
        bridge = mock.Mock()
        bridge.session = ("-s", "session")
        bridge.root = "/content/studio-" + "a" * 32
        bridge.e.call.return_value = "AGS_STAGE_JSON " + json.dumps({"ok": True})
        with tempfile.TemporaryDirectory() as folder:
            reply = control.call(self.root, "a" * 32, ROOT / "unreal/remote.py",
                                 {"action": "status", "run_id": "a" * 32}, bridge=bridge)
            self.assertTrue(reply["ok"])
            self.assertEqual(bridge.e.call.call_args.args[:3], ("exec", "-s", "session"))
            self.assertIn('AGS_STAGE_JSON', bridge.e.call.call_args.kwargs["code"])
            self.assertIn('"action": "status"', bridge.e.call.call_args.kwargs["code"])
            bridge.put.assert_not_called()
            bridge.left.assert_called_once_with()
            with mock.patch.object(control, "owner") as owner:
                control.call(self.root, "a" * 32, ROOT / "unreal/remote.py",
                             {"action": "status", "run_id": "a" * 32}, bridge=bridge)
                owner.assert_not_called()

    def test_prepare_parser_does_not_require_stage_timeout(self):
        import argparse

        parser = argparse.ArgumentParser()
        control.configure_parser(parser)
        args = parser.parse_args(["prepare", "--id", "a" * 32])
        with mock.patch.object(control, "prepare", return_value={"ok": True}) as prepare:
            self.assertEqual(control.main(args), {"ok": True})
        prepare.assert_called_once()

    def test_sysdeps_does_not_require_the_user_it_prepares(self):
        with mock.patch.object(job, "sysdeps_stage", return_value={"ok": True}) as stage:
            args = mock.Mock(run_id="a" * 32, stage="sysdeps", gpu="L4")
            with mock.patch.object(job, "Stage"), \
                    mock.patch.object(job, "finish_stage", return_value=0), \
                    mock.patch.object(job.os, "getuid", return_value=0), \
                    mock.patch.object(job.sys, "platform", "linux"), \
                    mock.patch.object(job.pwd, "getpwnam", side_effect=KeyError("missing user")), \
                    mock.patch.object(job, "fcntl"), \
                    mock.patch.object(job.Path, "open", mock.mock_open()):
                self.assertEqual(job.execute(args), 0)
        stage.assert_called_once()

    def test_sysdeps_passes_a_log_stream_to_the_runner(self):
        directory = self.root / "sysdeps"
        directory.mkdir()
        stage = mock.Mock(directory=directory)
        process = mock.Mock()
        process.wait.return_value = 0
        (directory / "sysdeps.json").write_text('{"ok": true}')
        with mock.patch.object(job.subprocess, "Popen", return_value=process) as popen:
            result = job.sysdeps_stage(mock.Mock(timeout=30), self.root, stage)
        self.assertTrue(result["ok"])
        self.assertEqual(popen.call_args.kwargs["stdout"].name, str(directory / "sysdeps.log"))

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

    def test_successful_stage_archive_contains_terminal_receipt(self):
        stage = job.Stage(self.root, "game")
        self.assertEqual(job.finish_stage(stage, result={"gpu": "Tesla T4"}), 0)
        receipt = json.loads((stage.directory / "status.json").read_text())
        artifact = receipt["result"]["result_archive"]
        archive = self.root / artifact["artifact"]
        self.assertEqual(job.sha256(archive), artifact["sha256"])
        with zipfile.ZipFile(archive) as bundle:
            bundled = json.loads(bundle.read("status.json"))
        self.assertEqual(bundled["status"], "passed")
        self.assertEqual(bundled["result"], {"gpu": "Tesla T4"})

    def test_remote_unpack_verifies_each_deployed_file(self):
        run_id = "a" * 32
        base = self.root / ("studio-" + run_id)
        base.mkdir()
        archive, sha = control.package(self.root)
        shutil.copyfile(archive, base / archive.name)
        config = {"run_id": run_id, "archive_sha256": sha, "archive": archive.name,
                  "worker_sha256": {**{name: control.digest(
                      control.HERE / name if name == "ue_stage_control.py" else ROOT / "unreal" / name)
                                       for name in control.DEPLOYMENT}, "remote.py": control.digest(ROOT / "unreal/remote.py")}}
        with mock.patch.object(remote, "root", return_value=base):
            self.assertEqual(remote.unpack(config)["deployed"], sorted(control.DEPLOYMENT + ("remote.py",)))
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
