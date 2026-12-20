"""Check workspace lifecycle and idle metering without a Colab allocation."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compute
import workspace_cli
import campaign


class WorkspaceRecovery(unittest.TestCase):
    def test_owner_a100_uses_same_cap_for_plan_and_recovery(self):
        self.assertNotIn("A100", compute.FLOOR)
        quote = workspace_cli.estimate("A100", Decimal("5"), 18)
        self.assertTrue(quote["fits"])
        self.assertEqual(quote["seconds"], compute.estimate_workspace_seconds("A100", Decimal("5"), 18))
        self.assertFalse(workspace_cli.estimate("A100", Decimal("5"), 19)["fits"])
        with self.assertRaises(compute.Failure):
            compute.estimate_workspace_seconds("A100", Decimal("5"), 19)

    def test_premium_workspace_plan_and_recovery_agree(self):
        for hardware, minutes in (("H100",7),("G4",13)):
            self.assertNotIn(hardware, compute.FLOOR)
            quote = workspace_cli.estimate(hardware,Decimal("5"),minutes)
            self.assertTrue(quote["fits"])
            self.assertEqual(quote["seconds"], compute.estimate_workspace_seconds(hardware,Decimal("5"),minutes))
            self.assertFalse(workspace_cli.estimate(hardware,Decimal("5"),minutes+1)["fits"])
            with self.assertRaises(compute.Failure):
                compute.estimate_workspace_seconds(hardware,Decimal("5"),minutes+1)

    def test_cpu_provider_enum_preserves_exact_lease_matching(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            executor = compute.Executor(state)
            executor.job = {"name": "studio-test-cpu", "hardware": "cpu",
                            "endpoint": "cpu-endpoint", "prior": []}
            self.assertEqual(executor.locate(
                "[studio-test-cpu] cpu-endpoint | Hardware: NONE | Shape: STANDARD | Variant: CPU\n"),
                "cpu-endpoint")
            with self.assertRaisesRegex(compute.Failure, "identity mismatch"):
                executor.locate(
                    "[studio-test-cpu] other-endpoint | Hardware: NONE | Shape: STANDARD | Variant: CPU\n")

    def test_new_timeout_rebinds_the_one_new_assignment_instead_of_allocating_again(self):
        rid = "c" * 32
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            route = state / "subject-routes" / ("studio-" + rid)
            job = dict(hardware="L4", drive=True, workspace=True, budget=5.0, timeout=5925,
                       started=1000, phase="allocating", name="studio-" + rid,
                       campaign_attempt_id=rid, subject_lease=str(route), subject_route_digest="0" * 64)
            job.update(prior=[], baseline_idle=True, endpoint=None, allocation_started=1010,
                       debit=0, balance=190.0, peak=3.0)
            compute.save(state / "job.json", job)
            executor = compute.Executor(state)
            executor.wall = 1100
            executor.mono = time.monotonic()
            executor.job = job
            with patch.object(executor, "now", return_value=1100):
                endpoint = executor.locate(
                    "[?] recovered-l4 | Hardware: L4 | Shape: STANDARD | Variant: GPU\n",
                    recover_orphan=True)
            self.assertEqual(endpoint, "recovered-l4")
            self.assertEqual(executor.job["endpoint"], "recovered-l4")
            self.assertTrue(executor.job["recovered_unnamed_assignment"])

    def test_lost_new_resumes_without_allocating_or_adopting_other_work(self):
        rid = "a" * 32
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            route = state / "subject-routes" / ("studio-" + rid)
            job = dict(hardware="L4", drive=True, workspace=True, budget=5.0, timeout=5925,
                       started=1000, phase="release_pending", name="studio-" + rid,
                       campaign_attempt_id=rid, subject_lease=str(route), subject_route_digest="0" * 64,
                       prior=[], baseline_idle=True, endpoint=None, allocation_started=1010,
                       debit=0, balance=191.17, peak=3.0)
            compute.save(state / "job.json", job)
            executor = compute.Executor(state)
            executor.wall = 1100
            executor.mono = time.monotonic()
            executor.job = job
            spec = dict(hardware="L4", drive=True, workspace=True)
            subject_worker = __import__("subject_worker")
            calls = []

            def cli(home, args, timeout, code=None, **kwargs):
                calls.append(args)
                if args[0] == "usage":
                    return CompletedProcess(args, 0, "Current balance: 190 compute units\n"
                                            "Usage rate: 3/hr\nActive assignments: 1\n", "")
                if args[0] == "sessions":
                    rebound = any(row[0] == "rebind" for row in calls)
                    return CompletedProcess(args, 0, {"result": [{"endpoint": "l4-endpoint", "accelerator": "L4",
                                        "machine_shape": "STANDARD", "variant": "GPU",
                                        **({"name": job["name"]} if rebound else {})}]}, "")
                if args[0] == "rebind":
                    return CompletedProcess(args, 0, "", "")
                self.fail("Recovery must not allocate a replacement")

            with patch("subject_dispatch.invoke", side_effect=cli), patch.dict(
                    "os.environ", STUDIO_CAMPAIGN_ATTEMPT_ID=rid), patch(
                    "subject_dispatch.snapshot", return_value="0" * 64), patch.object(
                    executor, "now", return_value=1100):
                executor.create(spec, 5.0, 5925, 1100)
            self.assertEqual([row[0] for row in calls], ["usage", "sessions", "rebind", "sessions"])
            self.assertEqual(executor.job["endpoint"], "l4-endpoint")
            self.assertEqual(executor.job["phase"], "allocating")
            self.assertNotIn("recovered_unnamed_assignment", executor.job)

            rebound = dict(job, endpoint="l4-endpoint", phase="release_pending",
                           recovered_unnamed_assignment=True)
            executor.job = rebound
            self.assertEqual(executor.locate(
                f"[{job['name']}] l4-endpoint | Hardware: L4 | Shape: STANDARD | Variant: GPU\n",
                recover_orphan=True), "l4-endpoint")

            job.update(endpoint="l4-endpoint")
            compute.save(state / "job.json", job)
            recovered = compute.Executor(state)
            def unavailable(home, args, timeout, code=None, **kwargs):
                if args[0] == "usage":
                    return CompletedProcess(args, 0, "Current balance: 190 compute units\n"
                                            "Usage rate: 3/hr\nActive assignments: 1\n", "")
                if args[0] == "sessions":
                    return CompletedProcess(args, 0, {"result": []}, "")
                self.fail("Missing assignment must not trigger another provider mutation")
            with patch("subject_dispatch.invoke", side_effect=unavailable), patch.object(
                recovered, "now", return_value=1100), self.assertRaisesRegex(
                    compute.Failure, "orphan|unavailable"):
                recovered.create(spec, 5.0, 5925, 1100)


class WorkspaceTests(unittest.TestCase):
    def test_interactive_drive_forwarding_uses_the_full_official_window(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            compute.save(state / "job.json", dict(workspace=True, started=1000, timeout=3000))
            executor = compute.Executor(state)
            with patch.dict(os.environ, STUDIO_INTERACTIVE_DRIVE="1"), \
                    patch.object(executor, "left", return_value=3000), \
                    patch("compute.cli", return_value=CompletedProcess([], 0, "", "")) as call:
                executor.call("drivemount", "-s", "studio-" + "a" * 32, "/content/drive")
            self.assertEqual(call.call_args.args[2], 1125)

    def test_thirty_minute_plan_requires_budget_including_release(self):
        data = workspace_cli.estimate("T4", Decimal(".33"), 30)
        self.assertEqual(data["max_planned_seconds"], 321)
        self.assertEqual(data["planned_cu_including_release"], "1.57")
        self.assertFalse(data["fits"])
        self.assertFalse(data["allocated"])
        self.assertTrue(workspace_cli.estimate("T4", Decimal("1.57"), 30)["fits"])
        self.assertEqual(workspace_cli.estimate("T4", Decimal(".33"), None)["seconds"], 321)

    def test_start_confirmation_is_required_in_both_launch_modes(self):
        parser = argparse.ArgumentParser()
        workspace_cli.add_arguments(parser.add_subparsers(dest="action", required=True))
        command = ["workspace-start", "--hardware", "T4", "--account", "current",
                   "--minutes", "30", "--batch-cap-cu", "1.57"]
        for mode in ([], ["--background"]):
            with self.subTest(mode=mode), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    parser.parse_args([*command, *mode])
                confirmed = parser.parse_args([*command, *mode, "--confirm-start"])
                self.assertTrue(confirmed.confirm_start)
                self.assertEqual(confirmed.background, bool(mode))

    def test_detached_start_uses_same_ledger_and_private_log(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            campaign = state / "campaign.py"
            campaign.write_text(
                "import json, os, sys\n"
                "print(json.dumps({'args': sys.argv[1:], 'session': os.getsid(0),"
                " 'stdin_eof': not sys.stdin.read(1)}))\n")
            args = SimpleNamespace(state=state, hardware="T4", minutes=30, batch_cap_cu="1.57",
                                   account="current", retry_blocked=False, native_drive=True)
            launch = workspace_cli.subprocess.Popen
            children = []

            def remember(*argv, **kwargs):
                child = launch(*argv, **kwargs)
                children.append(child)
                return child

            with (
                patch.object(workspace_cli, "__file__", str(state / "workspace_cli.py")),
                patch.object(workspace_cli, "private_ledger", return_value={}),
                patch.object(workspace_cli.multi_meter, "remaining", return_value=Decimal(".33")),
                patch.object(workspace_cli.subprocess, "Popen", side_effect=remember),
            ):
                with self.assertRaisesRegex(ValueError, "exceeds the available budget"):
                    workspace_cli.start_background(args)
                self.assertEqual(children, [])
                self.assertEqual(list(state.glob("*.log")), [])
                with patch.object(workspace_cli.multi_meter, "remaining", return_value=Decimal("1.57")):
                    reply = workspace_cli.start_background(args)
            self.assertEqual(len(children), 1)
            with children[0] as child:
                self.assertEqual(child.wait(timeout=5), 0)
            self.assertEqual(reply["phase"], "start_requested")
            self.assertFalse(reply["quote"]["allocated"])
            path = Path(reply["log"])
            self.assertEqual(path.parent, state)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            data = json.loads(path.read_text())
            self.assertTrue(data["stdin_eof"])
            self.assertEqual(data["session"], reply["supervisor_pid"])
            self.assertNotEqual(data["session"], os.getsid(0))
            self.assertEqual(data["args"], [
                "--state", str(state), "workspace-start", "--confirm-start", "--hardware", "T4",
                "--account", "current", "--batch-cap-cu", "1.57", "--minutes", "30", "--native-drive",
            ])

    def test_idle_checks_preserve_lease_until_owner_stops(self):
        self.check_lifecycle("owner_requested")

    def test_workspace_stop_reconciles_deleted_lease_in_official_ledger(self):
        rid = "a" * 32
        subject = "b" * 64
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            runtime = state / "compute"
            runtime.mkdir()
            compute.save(runtime / "job.json", dict(workspace=True, campaign_attempt_id=rid))
            receipt = runtime / "terminated" / (rid + ".json")
            receipt.parent.mkdir()
            compute.save(receipt, dict(attempt_id=rid, started=1000, ended=1046,
                                       peak_rate=3, debit=0, confirmed_stop=True))
            ledger = {"attempts": [{"id": rid, "recipe": "workspace", "state": "finished",
                                    "compute_subject": subject, "hold": "5", "prior_debit": "0",
                                    "before": {"balance": "100", "epoch": 900}}],
                      "multi_meter": {"version": 1, "origin": subject, "legacy_count": 0,
                                      "accounts": {subject: {"max_observed_debit": "0", "last_balance": "100"}}}}
            compute.save(state / "campaign.json", ledger)
            args = SimpleNamespace(action="workspace-stop", id=rid, state=state)
            with patch("workspace_cli.reconcile_workspace_release", return_value={"state": "released"}) as reconcile, \
                    patch("compute.subject_route", return_value=state / "subject-routes" / ("studio-" + rid)), \
                    patch("subprocess.run", return_value=CompletedProcess([], 0, '{"phase":"idle"}', "")), \
                    patch("campaign_binding.build", return_value=SimpleNamespace(
                        origin=subject, account=subject,
                        usage=lambda _: dict(verified_subject_key=subject, balance="99.90",
                                             rate=0, active=0, epoch=1100))), \
                    patch("workspace_cli.multi_meter.compute_dir", return_value=runtime), \
                    patch("job_service.campaign_dir", return_value=state), \
                    patch("campaign_binding.read_origin", return_value="0" * 64), \
                    patch("campaign_binding.paths", return_value=(state, state, "/unused")), \
                    patch("time.time", return_value=1100):
                reply = workspace_cli.route(args)
            self.assertEqual(reply["state"], "released")
            reconcile.assert_called_once()
            self.assertEqual(reconcile.call_args.args[:2], (state, rid))
            self.assertEqual(reconcile.call_args.args[2].account, subject)
            (runtime / "job.json").unlink()
            with patch("job_service.campaign_dir", return_value=state), \
                    patch("campaign_binding.build", return_value=SimpleNamespace(
                    origin=subject, account=subject,
                    usage=lambda _: dict(verified_subject_key=subject, balance="99.90",
                                         rate=0, active=0, epoch=1100))):
                result = workspace_cli.reconcile_workspace_release(state, rid)
            self.assertEqual(result["state"], "released")
            self.assertEqual(json.loads((state / "campaign.json").read_text())["attempts"][0]["hold"], "0.11")

    def test_workspace_drive_must_be_confirmed_before_ready(self):
        self.check_lifecycle("owner_requested", drive="ready")
        self.check_lifecycle("owner_requested", drive="transient-probe")
        self.check_lifecycle("mount_unconfirmed", drive="missing")

    def test_workspace_fetch_publishes_only_verified_file(self):
        name = "studio-" + "a" * 32
        payload = b"acceptance artifact"
        digest = hashlib.sha256(payload).hexdigest()
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            remote = directory / "frame.png"
            remote.write_bytes(payload)
            destination = directory / "local.png"
            downloaded = b"changed after probe"

            def call(command, *args, code=None):
                self.assertEqual(args[:2], ("-s", name))
                if command == "exec":
                    with redirect_stdout(StringIO()) as stdout:
                        exec(code.replace("/content/" + name, str(directory)), {})
                    return stdout.getvalue()
                self.assertEqual(command, "download")
                self.assertEqual(args[2], "/content/" + name + "/frame.png")
                args[3].write_bytes(downloaded)

            executor = SimpleNamespace(job={"name": name}, call=call)
            session = ("-s", name)
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                workspace_cli.fetch(executor, session, remote.name, destination)
            self.assertFalse(destination.exists())
            downloaded = payload
            result = workspace_cli.fetch(executor, session, remote.name, destination)
            self.assertEqual(result, {"artifact": remote.name, "bytes": len(payload), "sha256": digest})
            self.assertEqual(destination.read_bytes(), payload)
            with self.assertRaisesRegex(ValueError, "new file"):
                workspace_cli.fetch(executor, session, remote.name, destination)
            with self.assertRaisesRegex(ValueError, "artifact filename"):
                workspace_cli.fetch(executor, session, "../frame.png", directory / "other.png")

    def test_thirty_minutes_idle_does_not_trigger_local_release(self):
        self.check_lifecycle("owner_requested", simulate_idle=True)

    def test_idle_checks_settle_a_provider_ended_lease(self):
        self.check_lifecycle("provider_ended")

    def test_transient_session_reads_do_not_close_the_workspace(self):
        self.check_lifecycle("owner_requested", transient_reads=2)

    def test_transient_usage_reads_do_not_close_the_workspace(self):
        self.check_lifecycle("owner_requested", transient_usage_reads=3)

    def test_usage_failure_expires_even_while_the_exact_assignment_is_listed(self):
        self.check_lifecycle("metering_expired", transient_usage_reads=4)

    def test_usage_failure_and_unknown_inventory_trigger_release(self):
        self.check_lifecycle("both_unavailable", transient_reads=1, transient_usage_reads=1)

    def test_usage_failure_and_another_assignment_trigger_release(self):
        self.check_lifecycle("extra_assignment", transient_usage_reads=1)

    def test_permission_denial_does_not_enter_degraded_metering(self):
        self.check_lifecycle("usage_denied", transient_usage_reads=1)

    def test_degraded_usage_projects_unobserved_charges(self):
        job = dict(started=0, timeout=2000, balance=2.1, account_reserve=1,
                   budget=2, peak=3, debit=1.01, workspace_deadline=2000,
                   workspace_usage_degraded=True, workspace_usage_verified_at=100)
        self.assertAlmostEqual(compute.remaining(job, 100), 33)
        self.assertAlmostEqual(compute.workspace_seconds_left(job, 130), 3)

    def test_failed_reconnect_preserves_both_errors_and_the_lease(self):
        self.check_lifecycle("monitoring_failed", transient_reads=3)

    def test_read_retries_do_not_wait_behind_a_shortened_budget(self):
        self.check_lifecycle("budget_changed", transient_reads=1)

    def check_lifecycle(self, reason, transient_reads=0, transient_usage_reads=0, simulate_idle=False, drive=None):
        rid = "a" * 32
        name = "studio-" + rid
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            executor = compute.Executor(state)
            closed = False
            remaining_failures = transient_reads
            remaining_usage_failures = transient_usage_reads
            monitoring_errors = []
            intervals = []
            idle_elapsed = 0
            drive_probes = [0]
            actual_now = executor.now

            def create(spec, cap, seconds, start):
                self.assertEqual(spec, {"hardware": "T4", "drive": drive is not None, "workspace": True})
                executor.job = dict(spec, budget=cap, timeout=seconds, started=start, name=name,
                                    campaign_attempt_id=rid, phase="allocating", peak=3, balance=10,
                                    debit=0, prior=[], endpoint=None,
                                    subject_lease=str(state / name), subject_route_digest="0" * 64)
                executor.persist()

            def cli(_, args, timeout, code, *, route_digest=None):
                nonlocal remaining_failures, remaining_usage_failures
                if args[0] == "sessions":
                    if intervals and remaining_failures:
                        remaining_failures -= 1
                        monitoring_errors.append(args[0])
                        if remaining_failures == 0 and reason == "monitoring_failed":
                            return CompletedProcess(args, 1, "", "HTTP 503: service unavailable")
                        raise TimeoutExpired(args, timeout)
                    if reason == "monitoring_failed" and len(monitoring_errors) == transient_reads:
                        raise OSError("release listing unavailable")
                    stdout = ("[colab] No active sessions found on server.\n" if closed else
                              f"[{name}] chosen-endpoint | Hardware: T4 | alive\n")
                    if not closed and reason == "extra_assignment" and not remaining_usage_failures:
                        stdout += "[other] unrelated-endpoint | Hardware: T4 | alive\n"
                elif args[0] == "usage":
                    if intervals and remaining_usage_failures:
                        remaining_usage_failures -= 1
                        monitoring_errors.append(args[0])
                        if reason == "owner_requested" and remaining_usage_failures < 2:
                            raise TimeoutExpired(args, timeout)
                        error = "HTTP 403: permission denied" if reason == "usage_denied" else ""
                        return CompletedProcess(args, 1, "", error)
                    rate = 0 if closed else 12 if reason == "budget_changed" and intervals else 3
                    stdout = (f"Current balance: 10 compute units\nUsage rate: {rate}/hr\n"
                              f"Active assignments: {int(not closed)}\n")
                elif args[0] == "stop":
                    self.assertIn(reason, ("owner_requested", "budget_changed", "mount_unconfirmed",
                                          "metering_expired", "both_unavailable", "extra_assignment",
                                          "usage_denied"))
                    self.assertEqual(tuple(args), ("stop", "-s", name))
                    return stop()
                elif args[0] == "drivemount":
                    self.assertTrue(drive)
                    self.assertEqual(tuple(args), ("drivemount", "-s", name, "/content/drive"))
                    stdout = "requested\n"
                elif args[0] == "exec":
                    if "STUDIO_DRIVE_READY" in code:
                        self.assertTrue(drive)
                        self.assertEqual(timeout, compute.DRIVE_PROBE_RPC)
                        if drive == "transient-probe":
                            drive_probes[0] += 1
                            if drive_probes[0] == 1:
                                raise TimeoutExpired(args, timeout)
                        elif drive:
                            drive_probes[0] += 1
                        stdout = "STUDIO_DRIVE_READY\n" if drive in ("ready", "transient-probe") else ""
                    else:
                        self.assertIn("STUDIO_ARMED", code)
                        stdout = "STUDIO_ARMED\n"
                else:
                    self.fail(f"Unexpected provider command {args[0]}")
                return CompletedProcess(args, 0, stdout, "")

            def stop():
                nonlocal closed
                closed = True
                return CompletedProcess([], 0, "[colab] Session terminated.\n", "")

            def idle_sleep(interval):
                nonlocal idle_elapsed
                if executor.job["phase"] == "release_pending" and reason == "monitoring_failed":
                    return
                if executor.job["phase"] != "workspace":
                    return  # A mount probe is still initializing the workspace.
                intervals.append(interval)
                if simulate_idle:
                    idle_elapsed += 600
                if reason == "metering_expired" and executor.job.get("workspace_usage_degraded"):
                    idle_elapsed += 40
                self.assertEqual(json.loads(executor.lease.read_text())["phase"], "workspace")
                if len(intervals) == 3 + transient_reads + transient_usage_reads:
                    if reason == "owner_requested":
                        (state / (name + ".cancel")).touch()
                    elif reason == "provider_ended":
                        stop()
                self.assertLessEqual(len(intervals), 3 + transient_reads + transient_usage_reads,
                                     "workspace stayed open after closure")

            with (
                patch.dict("os.environ", {"STUDIO_SUBJECT_LEASE": str(state / name)}),
                patch.object(executor, "create", side_effect=create),
                patch.object(executor, "now", side_effect=lambda: actual_now() + idle_elapsed),
                patch("subject_dispatch.invoke", side_effect=cli) as provider,
                patch.object(compute.time, "sleep", side_effect=idle_sleep),
                redirect_stdout(StringIO()) as out,
                redirect_stderr(StringIO()) as diagnostics,
            ):
                args = (SimpleNamespace(hardware="T4", budget_cu=2, timeout=2100)
                        if simulate_idle or reason == "metering_expired" else
                        SimpleNamespace(hardware="T4", budget_cu=.4, timeout=90))
                args.drive = drive is not None
                if reason == "mount_unconfirmed":
                    with self.assertRaisesRegex(compute.Failure, "Drive mount unconfirmed"):
                        executor.workspace(args)
                elif reason == "monitoring_failed":
                    with self.assertRaisesRegex(compute.Failure,
                                               "sessions failed .*HTTP 503; cleanup: .*sessions unavailable"):
                        executor.workspace(args)
                elif reason == "budget_changed":
                    with self.assertRaisesRegex(compute.Transport, "sessions timed out"):
                        executor.workspace(args)
                elif reason in {"metering_expired", "both_unavailable", "extra_assignment", "usage_denied"}:
                    expected = {"metering_expired": "usage grace expired", "both_unavailable": "sessions timed out",
                                "extra_assignment": "another active assignment", "usage_denied": "HTTP 403"}
                    with self.assertRaisesRegex(compute.Failure, expected[reason]):
                        executor.workspace(args)
                else:
                    result = executor.workspace(args)
            expected_errors = 3 if reason == "metering_expired" else transient_reads + transient_usage_reads
            self.assertEqual(len(monitoring_errors), expected_errors)
            if transient_reads:
                self.assertIn("sessions timed out", diagnostics.getvalue())
            if reason == "monitoring_failed":
                self.assertEqual(json.loads(executor.lease.read_text())["phase"], "release_pending")
                self.assertFalse((state / "terminated").exists())
                return
            if reason == "budget_changed":
                self.assertEqual(len(intervals), 1)
                self.assertFalse(executor.lease.exists())
                self.assertEqual(json.loads((state / "terminated" / (rid + ".json")).read_text())["peak_rate"], 12)
                return
            commands = [c.args[1][0] for c in provider.call_args_list]
            if reason in {"metering_expired", "both_unavailable", "extra_assignment", "usage_denied"}:
                self.assertEqual(commands.count("stop"), 1)
                self.assertFalse(executor.lease.exists())
                if reason == "usage_denied":
                    self.assertNotIn("workspace_metering_degraded", diagnostics.getvalue())
                return
            if drive:
                mount = commands.index("drivemount")
                self.assertEqual(commands[mount - 1:mount + 2], ["exec", "drivemount", "exec"])
            if reason == "mount_unconfirmed":
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(commands.count("stop"), 1)
                self.assertFalse(executor.lease.exists())
                return
            self.assertEqual(result["reason"], reason)
            if transient_usage_reads:
                events = [json.loads(line)["event"] for line in diagnostics.getvalue().splitlines()]
                self.assertEqual(events.count("workspace_metering_degraded"), transient_usage_reads)
                self.assertIn("workspace_metering_recovered", events)
                self.assertEqual(commands[:11], [
                    "sessions", "usage", "exec", "usage", "sessions", "usage",
                    "sessions", "usage", "sessions", "usage", "sessions",
                ])
            if simulate_idle:
                self.assertGreaterEqual(idle_elapsed, 1800)
            ready = json.loads(out.getvalue())
            self.assertEqual(ready["workspace_id"], rid)
            self.assertEqual(commands.count("exec"), 1 + drive_probes[0] if drive else 1)
            self.assertEqual(commands.count("stop"), int(reason == "owner_requested"))
            self.assertFalse(executor.lease.exists())
            proof = json.loads((state / "terminated" / (rid + ".json")).read_text())
            self.assertTrue(proof["confirmed_stop"])
            self.assertEqual(proof.get("provider_ended", False), reason == "provider_ended")
