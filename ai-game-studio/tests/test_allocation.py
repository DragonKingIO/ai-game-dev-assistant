"""Offline allocation, identity and lease regressions."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from test_compute import compute


EMPTY = "[colab] No active sessions found on server."
METER = "Current balance: 10 compute units\nUsage rate: 0/hr\nActive assignments: 0"


class AllocationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        script = self.root / "input.py"
        script.touch()
        self.args = compute.parser().parse_args([
            "run", "--script", str(script), "--hardware", "L4", "--budget-cu", "1",
            "--allocation-attempts", "2", "--timeout", "180", "--output", str(self.root / "result")])
        self.executor = compute.Executor(self.root)
        self.attempts = []
        self.inventory = EMPTY
        self.meter = METER
        self.allocate = lambda: None
        self.clock = 1000
        for target, name, side in [(compute, "cli", self.cli),
                                   (compute.time, "sleep", self.sleep),
                                   (self.executor, "now", lambda: self.clock)]:
            mock = patch.object(target, name, side_effect=side)
            mock.start()
            self.addCleanup(mock.stop)

    def sleep(self, seconds):
        self.clock += seconds

    def cli(self, home, args, timeout, code=None):
        if args[0] == "sessions":
            return self.inventory
        if args[0] == "usage":
            return self.meter
        if args[0] == "new":
            self.attempts.append(json.loads(self.executor.lease.read_text()))
            self.allocate()
            raise compute.ServiceUnavailable("new HTTP 503")
        self.fail(f"unexpected command {args[0]}")

    def test_account_reserve_rechecks_lower_balance_before_provider_submission(self):
        route = self.root / ("studio-" + "a" * 32)
        self.meter = METER.replace("10 compute", "1.69 compute")
        with patch.dict(os.environ, STUDIO_CAMPAIGN_ACCOUNT_RESERVE=".70"), patch.object(
                compute, "subject_route", return_value=route), patch.dict(
                sys.modules, subject_dispatch=SimpleNamespace(snapshot=lambda _: "b" * 64)), patch.object(
                self.executor, "release_preflight") as release:
            with self.assertRaisesRegex(compute.Failure, "protected reserve"):
                self.executor.create({"hardware": "L4"}, 1, 180, 1000)
            release.assert_called_once()
        self.assertEqual(self.attempts, [])
        self.assertEqual(self.executor.job["phase"], "preflight")

    def test_persistent_unavailability_blocks_reentry_and_recovers_by_release(self):
        with self.assertRaisesRegex(compute.Failure, "503"):
            self.executor.run(self.args)
        self.assertEqual([j["hardware"] for j in self.attempts], ["L4", "L4"])
        saved = compute.Executor(self.root)
        self.assertEqual(saved.job["allocation_blocked"], "HTTP 503")
        with self.assertRaisesRegex(compute.Failure, "existing lease"):
            saved.run(self.args)
        self.assertEqual(len(self.attempts), 2)
        self.clock += compute.RESERVE
        self.executor.cleanup()
        self.assertFalse(self.executor.lease.exists())
        receipt = json.loads((self.root / "blocked" / (saved.job["name"] + ".json")).read_text())
        self.assertEqual((receipt["http_status"], receipt["outcome"]), (503, "reconciled_empty"))

    def test_explicit_candidates_keep_original_meter_and_deadline(self):
        self.args.allocation_attempts = 2
        self.args.hardware_candidate = ["T4"]
        self.allocate = lambda: setattr(self, "meter", METER.replace("10 compute", "9.8 compute"))
        with self.assertRaisesRegex(compute.Failure, "503"):
            self.executor.run(self.args)
        self.assertEqual([j["hardware"] for j in self.attempts], ["L4", "T4"])
        self.assertEqual(len({j["name"] for j in self.attempts}), 1)
        for job in self.attempts:
            self.assertEqual((job["started"], job["balance"], job["peak"]), (1000, 10, 3))
        self.assertAlmostEqual(self.attempts[-1]["debit"], 0.2)

    def test_owned_session_after_503_uses_verified_endpoint(self):
        self.args.hardware_candidate = ["cpu"]
        def allocated():
            name = self.executor.job["name"]
            self.inventory = f"[{name}] owned | Hardware: L4 | Shape: STANDARD"
            self.meter = METER.replace("assignments: 0", "assignments: 1")
        self.allocate = allocated
        with patch.object(self.executor, "work", return_value={"ok": True}), patch.object(
                self.executor, "cleanup"):
            self.assertTrue(self.executor.run(self.args)["ok"])
        self.assertEqual(len(self.attempts), 1)
        self.assertEqual(self.executor.job["endpoint"], "owned")
        self.assertEqual(self.executor.job["hardware"], "L4")

    def test_reserve_exhausted_before_second_attempt(self):
        self.allocate = lambda: setattr(self, "meter", METER.replace("0/hr", "50/hr"))
        with self.assertRaisesRegex(compute.Failure, "budget"):
            self.executor.run(self.args)
        self.assertEqual(len(self.attempts), 1)

    def test_ambiguous_inventory_and_wrong_hardware_prevent_retry(self):
        for inventory in ("[foreign] other | Hardware: L4 | Shape: STANDARD",
                          "[{name}] ep | Hardware: CPU | Shape: STANDARD", "malformed"):
            with self.subTest(inventory=inventory):
                self.inventory = EMPTY
                self.executor = compute.Executor(self.root)
                self.allocate = lambda: setattr(self, "inventory", inventory.format(
                    name=self.executor.job["name"]))
                self.attempts.clear()
                with self.assertRaises(compute.Failure):
                    self.executor.run(self.args)
                self.assertEqual(len(self.attempts), 1)
                self.executor.lease.unlink()

    def test_hidden_assignment_count_prevents_retry(self):
        self.allocate = lambda: setattr(self, "meter", METER.replace("assignments: 0", "assignments: 1"))
        with self.assertRaisesRegex(compute.Failure, "inventory unconfirmed"):
            self.executor.run(self.args)
        self.assertEqual(len(self.attempts), 1)

    def test_unclassified_error_and_nonfailure_cleanup_report_both(self):
        def fail():
            raise compute.Transport("connection lost")
        self.allocate = fail
        with patch.object(self.executor, "cleanup", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(compute.Failure, "connection lost; cleanup: disk full"):
                self.executor.run(self.args)
        self.assertEqual(len(self.attempts), 1)


class DiagnosticTest(unittest.TestCase):
    def test_only_explicit_http_status_is_retryable(self):
        for message, retry in [("HTTP 503: private", True), ("service unavailable", False),
                               ("request id 503", False), ("HTTP 5030", False), ("HTTP 429", False),
                               ("HTTP Error 503: busy", True), ("<Response [503]>", True),
                               ("HTTP 503; HTTP 403", False)]:
            with self.subTest(message=message), patch.object(
                    subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", message)):
                with self.assertRaises(compute.Transport) as error:
                    compute.cli(Path("."), ["new"])
                self.assertEqual(isinstance(error.exception, compute.ServiceUnavailable), retry)
                self.assertNotIn("private", str(error.exception))

    def test_status_conflict_and_unlabeled_numbers_stay_unclassified(self):
        for message in ("HTTP 503 service unavailable; HTTP 412", "request id 429 or 403"):
            with self.subTest(message=message), patch.object(
                    subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", message)):
                with self.assertRaises(compute.Transport) as caught:
                    compute.cli(Path("."), ["new"])
                self.assertIs(type(caught.exception), compute.Transport)
                self.assertEqual(str(caught.exception), "new failed (exit 1)")
