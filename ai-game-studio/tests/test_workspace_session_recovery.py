"""Structured Colab 0.8 assignment recovery, with no provider allocation."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import os
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import subject_worker


class StructuredSessions(unittest.TestCase):
    def test_listing_uses_only_public_assignment_fields(self):
        now = datetime.now(timezone.utc)
        assignment = SimpleNamespace(
            endpoint="l4-endpoint",
            accelerator=SimpleNamespace(value="L4"),
            machine_shape=SimpleNamespace(name="STANDARD"),
            variant=SimpleNamespace(name="GPU"),
            runtime_proxy_info=SimpleNamespace(token="private-token", url="https://private.invalid",
                                               expires_at=lambda: now + timedelta(seconds=60)),
        )
        client = SimpleNamespace(list_assignments=lambda: [assignment])
        class Store:
            def __init__(self):
                self.saved = None

            def list(self):
                return {} if self.saved is None else {self.saved.name: self.saved}

            def add(self, state):
                self.saved = state

        store = Store()
        self.assertEqual(subject_worker.sessions_listing(client, store),
                         "[?] l4-endpoint | Hardware: L4 | Shape: STANDARD | Variant: GPU\n")
        subject_worker.rebind_assignment(client, store, "studio-" + "a" * 32, "l4-endpoint")
        state = store.saved
        self.assertEqual((state.name, state.endpoint, state.token, state.accelerator),
                         ("studio-" + "a" * 32, "l4-endpoint", "private-token", "L4"))
        self.assertTrue(subject_worker.sessions_listing(client, store).startswith("[" + state.name + "]"))

    def test_worker_writes_structured_listing_to_stdout(self):
        route = Path("/private/unused")
        with patch.object(subject_worker, "dispatch", return_value="[?] endpoint | Hardware: L4 | rest\n"), \
                patch("pathlib.Path.mkdir"), patch("pathlib.Path.chmod"), patch.dict(
                    "os.environ", {}, clear=True), redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            status = subject_worker.main([str(route), "0" * 64, "sessions"])
        self.assertEqual(status, 0)
        self.assertEqual(output.getvalue(), "[?] endpoint | Hardware: L4 | rest\n")

    def test_drive_consent_requests_have_bounded_timeouts(self):
        calls = []

        class Credentials:
            def request(self, method, url, **kwargs):
                calls.append((method, kwargs))
                return SimpleNamespace(text='{"success": true}')

        with tempfile.TemporaryDirectory() as folder:
            stop = SimpleNamespace(is_set=lambda: False, wait=lambda interval: False)
            result = subject_worker.watch_drive_consent(
                Path(folder), Credentials(), "https://colab.invalid/consent", stop,
                limit=1, status_code=lambda response: 200)
        self.assertEqual(result, "observed")
        self.assertEqual([method for method, _ in calls], ["GET", "POST"])
        self.assertTrue(all(kwargs["timeout"] == 15 for _, kwargs in calls))

    def test_drive_watch_uses_the_verified_assignment_endpoint(self):
        from unittest.mock import Mock

        route = Path("/private/unused")
        row = {"name": "studio-" + "a" * 32, "registry": "/private/registry",
               "iss": "https://accounts.google.com"}
        uri = "https://accounts.google.com/o/oauth2/v2/auth?state=fixture"

        def request_consent(**kwargs):
            from colab_cli.commands import automation
            automation.show_drive_auth_url(uri)

        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "mkdir"), patch.object(Path, "chmod"), \
                patch.dict(os.environ, {
                "STUDIO_WORKSPACE_ENDPOINT": "assigned-endpoint", "STUDIO_INTERACTIVE_DRIVE": "1"}), \
                patch.object(subject_worker, "publish_drive_consent", return_value=False), \
                patch("native_mount_window.validate_cli"), \
                patch.object(subject_worker.subject_auth, "official_session"), \
                patch.object(subject_worker.bridge.profiles, "directory_lock"), \
                patch.object(subject_worker.bridge, "read_route", return_value=row), \
                patch.object(subject_worker.bridge, "fingerprint", return_value="0" * 64), \
                patch.object(subject_worker.subject_auth, "compatible"), \
                patch.object(subject_worker.subject_auth, "observed_subject", return_value="one"), \
                patch.object(subject_worker.bridge, "subject_digest", return_value="0" * 64), \
                patch.object(subject_worker, "sessions_listing"), \
                patch("colab_cli.cli.app", side_effect=request_consent), \
                patch.object(subject_worker.threading, "Thread") as thread:
            row["subject_key"] = "0" * 64
            subject_worker.dispatch(route, "0" * 64, ["drivemount", "-s", row["name"], "/content/drive"])
        args = thread.call_args.kwargs["args"]
        self.assertEqual(args[2], "https://colab.research.google.com/tun/m/"
                         "credentials-propagation/assigned-endpoint")

    def test_workspace_drive_handoff_passes_the_assignment_endpoint(self):
        from unittest.mock import Mock

        home = Path("/private/state/subject-routes/studio-" + "a" * 32)
        job = {"name": home.name, "workspace": True,
               "campaign_attempt_id": "a" * 32, "endpoint": "assigned-endpoint"}
        real_is_file = Path.is_file
        with patch.dict(os.environ, {"STUDIO_INTERACTIVE_DRIVE": "1"}), \
                patch.object(subject_worker.bridge, "check_args"), \
                patch.object(subject_worker.bridge, "snapshot", return_value="0" * 64), \
                patch.object(subject_worker.bridge.Path, "is_file", new=lambda self: (
                    str(self).endswith("/compute/job.json") or real_is_file(self))), \
                patch.object(subject_worker.bridge.Path, "read_text", return_value=json.dumps(job)), \
                patch("drive_consent.mount", return_value=Mock(returncode=0)) as mount:
            subject_worker.bridge.invoke(home, ["drivemount", "-s", home.name, "/content/drive"], 5)
        env = mount.call_args.args[1]
        self.assertEqual(env["STUDIO_WORKSPACE_ENDPOINT"], "assigned-endpoint")

if __name__ == "__main__":
    unittest.main()
