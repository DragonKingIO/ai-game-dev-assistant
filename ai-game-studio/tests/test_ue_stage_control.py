import json
import fcntl
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ue_stage_control as control


class StageControlTest(unittest.TestCase):
    def test_workspace_exec_lock_has_no_false_contention_on_macos(self):
        import campaign
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace-exec.lock"
            path.touch(mode=0o600)
            with campaign.private_lock_file(path) as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with campaign.private_lock_file(path) as contender:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_prepare_reuses_its_lock_owned_bridge_for_deployment_handoff(self):
        import campaign
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            route = state / "subject-routes" / ("studio-" + "a" * 32)
            route.mkdir(parents=True)
            runtime = state / "runtime"
            runtime.mkdir()
            (state / "campaign.json").write_text(json.dumps({
                "multi_meter": {}, "attempts": [{"id": "a" * 32, "recipe": "workspace",
                                                "compute_subject": "subject"}],
            }))
            lease = {"name": "studio-" + "a" * 32, "campaign_attempt_id": "a" * 32,
                     "workspace": True, "phase": "workspace", "hardware": "L4", "endpoint": "endpoint",
                     "subject_route_digest": "digest"}
            (runtime / "job.json").write_text(json.dumps(lease))
            (runtime / "workspace-exec.lock").touch(mode=0o600)
            args = SimpleNamespace(id="a" * 32, state=state)
            calls = []

            def dispatch(state, rid, path, data, bridge=None):
                calls.append((data, bridge))
                if data["action"] == "unpack":
                    return {"path": data_path}
                return {"path": data_path, "uid": 1001, "mode": "0700"}

            data_path = "/content/studio-" + "a" * 32 + "/ue-staged/src-fixture"
            with mock.patch.object(control.workspace_cli, "private_ledger",
                                   return_value=json.loads((state / "campaign.json").read_text())), \
                    mock.patch.object(control.compute, "subject_route", return_value=route), \
                    mock.patch.object(control.workspace_cli.multi_meter, "compute_dir", return_value=runtime), \
                    mock.patch.object(control.compute, "Executor"), \
                    mock.patch.object(control.workspace_stage, "Bridge"), \
                    mock.patch.object(control.workspace_stage, "stage", return_value={"verified": True}), \
                    mock.patch.object(control, "Guard"), \
                    mock.patch.object(control, "call", side_effect=dispatch):
                result = control.prepare(args, state)
            self.assertEqual(result["remote"]["handoff"]["uid"], 1001)
            self.assertEqual(calls[1][0]["action"], "prepare-deployment")
            self.assertIsNotNone(calls[1][1])

    def test_deployment_includes_remote_controller(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            archive, _ = control.package(Path(directory))
            with zipfile.ZipFile(archive) as bundle:
                self.assertEqual(set(bundle.namelist()), set(control.DEPLOYMENT) | {"remote.py"})
                self.assertIn("remote.py", bundle.namelist())

    def test_capture_resolution_switch_uses_the_confirmed_editor_exit(self):
        args = SimpleNamespace(id="a" * 32, state=Path("/private/state"), name="screenshot-low",
                               gpu="T4", engine="engine.zip", project="project.tgz",
                               timeout=300, output_drive="results")
        previous = {"editor": {"state": "running", "pid": 17},
                    "command": {"tool": "capture_boulevard", "width": 1920, "height": 1080}}
        launched = {"attempt": "b" * 12}
        ready = {"status": {"status": "passed"}}
        with (mock.patch.object(control, "call", side_effect=[previous, launched]) as remote_call,
              mock.patch.object(control, "stop_owned_editor", return_value={
                  "editor": {"state": "exited", "pid": 17}}) as stop,
              mock.patch.object(control, "worker_path", return_value="/verified/worker.py"),
              mock.patch.object(control, "wait_stage", return_value=ready) as wait):
            self.assertEqual(control.ensure_editor(args), ready)
        stop.assert_called_once_with(args)
        request = remote_call.call_args.args[3]
        self.assertEqual((request["stage"], request["editor_capture"]), ("editor", "capture_low"))
        wait.assert_called_once_with(args, launched)

    def test_stage_uses_bounded_remote_polls_not_one_long_exec(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            route = state / "subject-routes" / ("studio-" + "a" * 32)
            route.mkdir(parents=True)
            (route / control.WORKER_STATE).write_text(json.dumps({
                "workspace_id": "a" * 32,
                "path": "/content/studio-" + "a" * 32 + "/ue-staged/src-fixture",
            }))
            args = SimpleNamespace(action="stage", id="a" * 32, name="restore", gpu="L4",
                                   engine="engine.zip", project="project.tgz", timeout=3600,
                                   output_drive="results", state=state)
            calls = []

            def dispatch(state, rid, path, data):
                calls.append(data)
                if data["action"] == "launch":
                    return {"attempt": "abc123", "worker": {"state": "running"}}
                return {"attempt": "abc123", "worker": {"state": "running"}}

            with mock.patch.object(control, "call", side_effect=dispatch), \
                    mock.patch.object(control.time, "monotonic", side_effect=[0, 1, 3761]), \
                    mock.patch.object(control.time, "sleep"):
                with self.assertRaisesRegex(TimeoutError, "poll --attempt abc123"):
                    control.main(args)
        self.assertEqual([row["action"] for row in calls], ["launch", "outcome"])
        self.assertNotIn("run", [row["action"] for row in calls])


if __name__ == "__main__":
    unittest.main()
