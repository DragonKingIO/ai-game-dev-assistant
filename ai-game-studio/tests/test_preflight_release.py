"""Offline reproduction of a bound sessions failure followed by explicit release."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import campaign
import compute
import subject_dispatch


class PreflightRelease(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "compute"
        self.home.mkdir(mode=0o700)
        self.rid = "1" * 32
        self.key = "2" * 64
        self.route = self.root / "subject-routes" / ("studio-" + self.rid)
        self.route.mkdir(parents=True, mode=0o700)
        compute.save(self.route / subject_dispatch.ROUTE, dict(name=self.route.name, id="3"*32,
                     route="official", iss=subject_dispatch.ISSUER, subject_key=self.key, registry=str(self.root)))
        env = patch.dict(os.environ, dict(STUDIO_SUBJECT_LEASE=str(self.route),
                         STUDIO_COMPUTE_STATE=str(self.home), STUDIO_CAMPAIGN_ATTEMPT_ID=self.rid), clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.before = time.time()
        self.proof = self.home / "not_submitted" / (self.rid + ".json")
        self.job = self.home / "job.json"
        self.spec = dict(hardware="cpu", drive=False)
        e = compute.Executor(self.home)
        billing = "Current balance: 30 compute units\nUsage rate: 0/hr\nActive assignments: 0"
        with patch.object(compute, "cli", side_effect=[billing, compute.Transport("sessions failed")]) as cli:
            with self.assertRaisesRegex(compute.Transport, "sessions"):
                e.create(self.spec, .4, 600, self.before)
        self.assertEqual([call.args[1] for call in cli.call_args_list], [["usage"], ["sessions"]])
        self.assertEqual(json.loads(self.job.read_bytes())["phase"], "preflight")
        guard = patch.object(compute, "cli", side_effect=AssertionError("unexpected provider call"))
        guard.start()
        self.addCleanup(guard.stop)
        self.row = dict(id=self.rid, recipe="cpu-godot", hold=".4", prior_debit="0", state="reserved",
                        compute_subject=self.key, before=dict(balance="30", epoch=self.before))
        self.ledger = dict(total="4", reserve="1", attempts=[self.row], multi_meter=dict(version=1,
                           origin=self.key, legacy_count=0, accounts={self.key:dict(
                               baseline="30", last_balance="30", max_observed_debit="0")}))

    def reading(self, **extra):
        return dict(balance="30", rate=0, active=0, epoch=time.time(), compute_subject=self.key) | extra

    def test_status_recovers_once_and_keeps_real_debit(self):
        path = self.root / "campaign.json"
        compute.save(path, self.ledger)
        meter = SimpleNamespace(account=self.key, origin=self.key, check=lambda _: None,
                                usage=lambda _: dict(balance="29.9", rate=0, active=0, epoch=time.time(),
                                                     verified_subject_key=self.key))

        def status():
            with contextlib.redirect_stdout(io.StringIO()) as out:
                campaign.execute(self.root, SimpleNamespace(action="status"), meter=meter)
            return json.loads(out.getvalue())

        self.assertEqual(float(status()["available"]), 2.6)
        self.assertEqual(compute.main(["release"])["phase"], "idle")
        self.assertFalse(self.job.exists())
        self.assertEqual(self.proof.stat().st_mode & 0o777, 0o600)
        for _ in range(2):
            result = status()
            self.assertEqual(float(result["available"]), 2.9)
            attempt, = result["attempts"]
            self.assertEqual((attempt["state"], attempt["hold"]), ("not_submitted", "0"))

    def test_unmatched_proof_or_nonidle_sample_keeps_hold(self):
        compute.main(["release"])
        receipt = json.loads(self.proof.read_bytes())
        for delta in [dict(compute_subject="a"*64), dict(active=1), dict(rate=.1), dict(epoch=self.before)]:
            campaign.reconcile_preflight(self.ledger, self.home, self.reading(**delta))
            self.assertEqual(self.row["hold"], ".4")
        for delta in [dict(attempt_id="b"*32), dict(subject_route_digest="c"*64),
                      dict(compute_subject="d"*64), dict(released_at=self.before-1)]:
            compute.save(self.proof, receipt | delta)
            campaign.reconcile_preflight(self.ledger, self.home, self.reading())
            self.assertEqual(self.row["state"], "reserved")
        self.proof.unlink()
        self.proof.symlink_to(self.route / subject_dispatch.ROUTE)
        with self.assertRaises(OSError):
            campaign.reconcile_preflight(self.ledger, self.home, self.reading())
        self.assertEqual(self.row["hold"], ".4")

    def test_publication_failure_and_interrupted_unlink(self):
        with patch.object(compute, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            compute.main(["release"])
        self.assertTrue(self.job.exists())
        self.assertFalse(self.proof.exists())
        with patch.object(Path, "unlink", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            compute.main(["release"])
        proof = self.proof.read_bytes()
        campaign.reconcile_preflight(self.ledger, self.home, self.reading())
        self.assertEqual(self.row["hold"], ".4")
        with self.assertRaisesRegex(compute.Failure, "release committed"):
            compute.Executor(self.home).create(self.spec, .4, 600, self.before)
        compute.main(["release"])
        self.assertEqual(self.proof.read_bytes(), proof)
        self.assertFalse(self.job.exists())

    def test_busy_or_ambiguous_work_never_mints_proof(self):
        with (self.home / "operation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(compute.main(["release"])["phase"], "release_requested")
        original = json.loads(self.job.read_bytes())
        for delta in [dict(endpoint=None), dict(allocation_attempts=1), dict(subject_route_digest="c"*64)]:
            compute.save(self.job, original | delta)
            with self.assertRaises(compute.Failure):
                compute.main(["release"])
            self.assertTrue(self.job.exists())
            self.assertFalse(self.proof.exists())
        compute.save(self.job, original | dict(phase="allocating"))
        with patch.object(compute.Executor, "cleanup", side_effect=compute.Failure("existing cleanup")):
            with self.assertRaisesRegex(compute.Failure, "existing cleanup"):
                compute.main(["release"])
        self.assertFalse(self.proof.exists())

    def test_conflicting_provider_evidence_retains_reservation(self):
        compute.main(["release"])
        directory = self.home / "terminated"
        directory.mkdir(mode=0o700)
        compute.save(directory / (self.rid + ".json"), {})
        with self.assertRaisesRegex(ValueError, "conflicting"):
            campaign.reconcile_preflight(self.ledger, self.home, self.reading())
        self.assertEqual(self.row["hold"], ".4")

    def test_unclassified_allocation_preserves_route_bound_empty_receipt(self):
        job = json.loads(self.job.read_bytes())
        started = self.before - 100
        self.row["before"]["epoch"] = started - 1
        compute.save(self.job, job | dict(
            phase="release_pending", baseline_idle=True, endpoint=None, prior=[],
            balance=30, debit=0, peak=1, started=started, allocation_started=started,
        ))
        billing = "Current balance: 30 compute units\nUsage rate: 0/hr\nActive assignments: 0"
        sessions = "[colab] No active sessions found on server."
        with patch.object(compute, "cli", side_effect=[sessions, billing, sessions]):
            self.assertEqual(compute.main(["release"])["phase"], "idle")
        self.assertFalse(self.job.exists())
        path = self.home / "terminated" / (self.rid + ".json")
        receipt = json.loads(path.read_bytes())
        self.assertIs(receipt["confirmed_stop"], False)
        self.assertIs(receipt["confirmed_empty"], True)
        campaign.reconcile_terminated(self.ledger, self.home, self.reading(compute_subject="a"*64))
        self.assertEqual(self.row["hold"], ".4")
        campaign.reconcile_terminated(self.ledger, self.home, self.reading())
        self.assertEqual(self.row["failure_category"], "allocation_error_reconciled_empty")
        self.assertEqual(self.row["state"], "released")
        self.assertGreater(float(self.row["hold"]), 0)
        self.assertLess(float(self.row["hold"]), .4)
