"""Portable offline accounting and campaign routing tests with fictional wallets."""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"scripts"))
import campaign
import multi_meter as mm

ISS = "https://accounts.google.com"
A, B = "origin-test-subject", "second-test-subject"


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name).resolve()
        self.authority = self.state.stat()
        # Fictional wallet, two settled jobs and a blocked request.
        self.old = dict(total="4.50", reserve=".70", baseline="40.00", max_observed_debit=".20",
                        attempts=[dict(id=str(i), hold=h, prior_debit=d, before={"balance":"39.80"},
                                       state="externally_blocked" if h=="0" else "released")
                                  for i,(h,d) in enumerate([(".35","0"),(".25",".15"),("0",".20")])])
        self.available = "3.20"
        self.path = self.state/"campaign.json"
        campaign.compute.save(self.path, self.old)
        self.path.chmod(0o600)
        for target in (socket.socket, campaign.compute, subprocess):
            attr = "connect" if target is socket.socket else "cli" if target is campaign.compute else "run"
            guard = patch.object(target, attr, side_effect=AssertionError("forbidden provider/process call"))
            guard.start()
            self.addCleanup(guard.stop)
        self.tick = 2000000000
        self.balance = {A:"39.80", B:"12.00"}
        self.callback = lambda *args, **kwargs: self.fail("unexpected compute invocation")

    def binding(self, subject=A, issuer=ISS, actual=None):
        def usage(directory):
            self.assertEqual(directory, self.state)
            self.tick += 1
            return dict(iss=issuer, sub=actual or subject, balance=self.balance[subject],
                        epoch=self.tick, active=0, rate=0)
        return mm.Binding(campaign_identity=(self.authority.st_dev, self.authority.st_ino),
                          origin_claims=(ISS,A), compute_claims=(issuer,subject),
                          usage=usage, invoke=lambda *a, **kw:self.callback(*a, **kw))

    def call(self, meter, action="status", cap=None):
        out = io.StringIO()
        args = SimpleNamespace(action=action, arguments=[], recipe="cpu-probe", batch_cap_cu=cap)
        with contextlib.redirect_stdout(out):
            code = campaign.execute(self.state, args, meter=meter)
        return Decimal(json.loads(out.getvalue())["available"]) if action=="status" else code

    def read(self):
        return json.loads(self.path.read_bytes())

    def test_legacy_exact_parity_and_no_second_adoption(self):
        self.assertEqual(len(self.old["attempts"]),3)
        for n in range(len(self.old["attempts"])+1):
            prefix = dict(self.old, attempts=self.old["attempts"][:n])
            expected = campaign.available(prefix, Decimal("39.80"))
            ledger = json.loads(json.dumps(prefix))
            b = self.binding()
            mm.observe(ledger,b,b.usage(self.state))
            self.assertEqual(mm.remaining(ledger),expected)
        self.assertEqual(self.call(self.binding()),Decimal(self.available))
        self.assertEqual(self.read()["attempts"],self.old["attempts"])
        self.assertEqual(self.call(self.binding(B)), Decimal("3.20"))
        self.assertEqual((self.read()["reserve"],self.read()["total"]),(".70","4.50"))
        with self.assertRaises(ValueError):
            self.call(self.binding(B),"init")
        self.assertEqual(len(self.read()["multi_meter"]["accounts"]),2)

    def test_account_balance_policy_keeps_historical_debits_and_protects_selected_wallet(self):
        a, b = self.binding(), self.binding(B)
        self.call(a)
        self.call(b)
        ledger = self.read()
        ledger["multi_meter"]["accounts"][a.account]["max_observed_debit"] = "80"
        ledger["account_balance_authorization"] = dict(approval_id="test-balance", previous_total_cu="4.50")
        campaign.compute.save(self.path, ledger)
        self.assertEqual(mm.remaining(ledger), Decimal(0))
        self.balance[B] = "1.10"
        self.assertEqual(self.call(b), Decimal(".40"))
        self.assertEqual(self.call(a), Decimal("39.10"))
        with self.assertRaisesRegex(ValueError, "per-attempt CU cap"):
            self.call(b, "run")
        self.balance[B] = ".65"
        self.assertEqual(self.call(b), 0)
        self.assertEqual(self.read()["attempts"], ledger["attempts"])

    def test_drive_blender_requires_metered_evidence_before_success(self):
        meter = self.binding()
        self.call(meter)
        scene = self.state / "scene.blend"
        scene.touch()
        args = SimpleNamespace(action="retry-blocked", arguments=[], recipe="t4-blender-render",
                               batch_cap_cu=".40", blend=scene, native_drive=True, cycles_backend="CUDA")
        frame = b"fixture"

        def deliver(argv, **kwargs):
            output = Path(argv[argv.index("--output") + 1])
            output.write_bytes(frame)
            output.chmod(0o600)
            if args.action == "run":
                evidence = output.with_suffix(".evidence.json")
                campaign.compute.save(evidence, dict(
                    runtime=dict(source="drive", archive_sha256="4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6"),
                    cycles=dict(version="4.3.2", device="GPU", engine="CYCLES", backend="CUDA", devices=["Tesla T4"]),
                    prepare_seconds=2, render_seconds=4, memory=dict(samples=0, peak_device_used_mib=None),
                    frame_sha256=campaign.compute.sha(output)))
            return subprocess.CompletedProcess(argv, 0)

        self.callback = deliver
        diagnostics = io.StringIO()
        with contextlib.redirect_stderr(diagnostics):
            self.assertEqual(campaign.execute(self.state, args, meter=meter), 1)
        self.assertIn("Blender render evidence rejected", diagnostics.getvalue())
        ledger = self.read()
        self.assertTrue(ledger["attempts"][-1]["require_blender_evidence"])
        self.assertEqual(ledger["attempts"][-1]["exit_code"], 1)
        self.assertNotIn("render_sha256", ledger["attempts"][-1])
        # Stand in for a settled failure so the second fixture invocation is eligible.
        ledger["attempts"][-1]["state"] = "released"
        campaign.compute.save(self.path, ledger)
        args.action = "run"
        self.assertEqual(campaign.execute(self.state, args, meter=meter), 0)
        row = self.read()["attempts"][-1]
        evidence = self.state / (row["id"] + "-t4-blender-render.evidence.json")
        self.assertEqual(row["blender_evidence_sha256"], campaign.compute.sha(evidence))
        self.assertEqual(row["render_sha256"], json.loads(evidence.read_bytes())["frame_sha256"])

    def test_credits_switch_alias_delayed_debit(self):
        a,b = self.binding(),self.binding(B)
        self.call(a)
        self.call(b)
        self.balance[B]="52"  # credit exceeds opening balance
        self.call(b)
        self.balance[B]="51.75"
        alias = self.binding(B, "accounts.google.com")
        self.assertEqual(self.call(alias),Decimal("2.95"))
        self.assertEqual(self.call(b),Decimal("2.95"))  # repeated balance
        self.balance[A]="39.77"  # old origin hold floor still dominates
        self.assertEqual(self.call(a),Decimal("2.95"))
        self.balance[B]="65"
        self.call(alias)
        self.balance[B]="63.5"
        self.assertEqual(self.call(b),Decimal("1.45"))
        self.assertEqual(self.call(a),Decimal("1.45"))
        rows=self.read()["multi_meter"]["accounts"]
        self.assertEqual(len(rows),2)
        self.assertEqual(Decimal(rows[b.account]["max_observed_debit"]),Decimal("1.75"))
        self.assertEqual(Decimal(rows[a.account]["max_observed_debit"]),Decimal(".23"))

    def test_legacy_highwater_survives_credit_then_drop(self):
        self.balance[A]="180"
        a=self.binding()
        self.call(a)
        self.balance[A]="178"
        self.assertEqual(self.call(a),Decimal("1.60"))
        self.assertEqual(self.read()["multi_meter"]["accounts"][a.account]["max_observed_debit"],"2.20")

    def test_worker_verified_subject_key(self):
        a=self.binding()
        r=a.usage(self.state)
        del r["iss"], r["sub"]
        r["verified_subject_key"]=a.account
        a.usage=lambda _:dict(r)
        self.assertEqual(self.call(a),Decimal(self.available))
        before=self.path.read_bytes()
        for extra in ({"sub":"injected"}, {"iss":ISS}, {"alias":"bogus"},
                      {"verified_subject_key":self.binding(B).account}, {"verified_subject_key":"invalid"}):
            a.usage=lambda _:dict(r, **extra)
            with self.assertRaises(ValueError):
                self.call(a)
            self.assertEqual(self.path.read_bytes(),before)

    def test_trusted_prelaunch_only(self):
        a=self.binding()
        self.call(a)
        error=mm.PrelaunchNotSubmitted("verified route could not start")
        def never_started(*args,**kwargs):
            raise error
        self.callback=never_started
        with self.assertRaises(mm.PrelaunchNotSubmitted) as caught:
            self.call(a,"retry-blocked",".40")
        self.assertIs(caught.exception,error)
        self.assertNotIn("verified route could not start", self.path.read_text())
        row=self.read()["attempts"][-1]
        self.assertEqual((row["hold"],row["state"],row["failure_category"]),
                         ("0","not_submitted","prelaunch_not_submitted"))
        self.assertEqual(self.call(a),Decimal(self.available))
        def live(argv, **kw):
            env=kw["env"]
            d=Path(env["STUDIO_COMPUTE_STATE"])
            d.mkdir(exist_ok=True)
            campaign.compute.save(d/"job.json",dict(campaign_attempt_id=env["STUDIO_CAMPAIGN_ATTEMPT_ID"]))
            raise error
        self.callback=live
        with self.assertRaises(mm.PrelaunchNotSubmitted):
            self.call(a,"run",".40")
        self.callback=never_started
        with self.assertRaises(mm.PrelaunchNotSubmitted):
            self.call(a,"resume")
        self.assertEqual(self.read()["attempts"][-1]["hold"],"0.40")
        self.assertEqual(self.read()["attempts"][-1]["state"],"reserved")
        self.assertEqual(self.read()["attempts"][-1]["failure_category"],"prelaunch_hold_retained")

    def test_prelaunch_secondary_write_failure_preserves_primary(self):
        a=self.binding()
        self.call(a)
        primary=mm.PrelaunchNotSubmitted("route unavailable")
        secondary=OSError("disk error")
        root=ValueError("original bridge error")
        def refuse(*args, **kwargs):
            raise primary from root
        self.callback=refuse
        save=campaign.compute.save
        def write(path, ledger):
            if ledger["attempts"][-1]["state"]=="not_submitted":
                raise secondary
            save(path,ledger)
        with patch.object(campaign.compute,"save",write), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
                mm.PrelaunchNotSubmitted) as caught:
            self.call(a,"retry-blocked",".40")
        self.assertIs(caught.exception,primary)
        self.assertIs(primary.__cause__,root)
        self.assertIs(primary.settlement_error,secondary)
        row=self.read()["attempts"][-1]
        self.assertEqual((row["state"],row["hold"]),("reserved","0.40"))

    def test_wrong_origin_authority_or_credentials(self):
        before=self.path.read_bytes()
        for b in (self.binding(B),self.binding(actual=B)):
            with self.assertRaises(ValueError):
                self.call(b)
            self.assertEqual(self.path.read_bytes(),before)
        b=self.binding()
        b.campaign_identity=(0,0)
        with self.assertRaises(ValueError):
            self.call(b)
        self.assertEqual(self.path.read_bytes(),before)

    def test_failed_final_read_keeps_hold_until_original_release(self):
        a,b = self.binding(),self.binding(B)
        self.call(a)
        self.call(b)
        def failed_run(argv, **opts):
            env=opts["env"]; d=Path(env["STUDIO_COMPUTE_STATE"])
            self.assertEqual(d,self.state/("compute-"+b.account))
            d.mkdir()
            rid=env["STUDIO_CAMPAIGN_ATTEMPT_ID"]
            row=self.read()["attempts"][-1]
            self.assertEqual((row["id"],row["compute_subject"],row["hold"],row["prior_debit"]),
                             (rid,b.account,"0.40","0"))
            (d/"terminated").mkdir()
            campaign.compute.save(d/"terminated"/(rid+".json"),dict(confirmed_stop=True,attempt_id=rid,
                started=0,ended=45,peak_rate=3,debit=".04"))  # (45+75)*3/3600=.10
            b.usage=lambda directory:a.usage(directory)
            return SimpleNamespace(returncode=1)
        self.callback=failed_run
        with self.assertRaisesRegex(ValueError,"final usage check"):
            self.call(b,"retry-blocked",".40")
        self.assertEqual(self.read()["attempts"][-1]["state"],"finished")
        self.assertEqual(self.call(a),Decimal("2.80"))
        with self.assertRaisesRegex(ValueError,"previous reservation"):
            self.call(a,"run",".4")
        with self.assertRaisesRegex(ValueError,"original compute subject"):
            self.call(a,"resume")
        self.assertEqual(self.call(self.binding(B)),Decimal("3.10"))
        self.assertEqual(self.read()["attempts"][-1]["state"],"released")
        self.balance[B]="11.92"  # already provisioned, no double count
        self.assertEqual(self.call(self.binding(B)),Decimal("3.10"))
        self.balance[B]="11.80"  # exceeds provision
        self.assertEqual(self.call(self.binding(B)),Decimal("3.00"))

    def test_crash_after_reservation_blocks_switch_even_without_lease(self):
        a,b=self.binding(),self.binding(B)
        self.call(a)
        self.balance[B]="0.12"
        def crash(*args,**kwargs):
            raise OSError("interrupted")
        self.callback=crash
        with self.assertRaises(OSError):
            self.call(b,"retry-blocked",".4")
        row=self.read()["attempts"][-1]
        self.assertEqual((row["state"],row["hold"]),("reserved","0.12"))
        with self.assertRaisesRegex(ValueError,"previous reservation"):
            self.call(a,"run",".4")
        self.assertEqual(self.call(a),Decimal("3.08"))

    def test_prior_debit_floor_is_per_subject_and_budget_is_global(self):
        a,b=self.binding(),self.binding(B)
        self.call(a)
        self.call(b)
        self.balance[B]="10"  # B charged 2 CU
        self.assertEqual(self.call(b),Decimal("1.20"))
        def crash(*args,**kwargs):
            raise OSError("interrupted")
        self.callback=crash
        with self.assertRaises(OSError):
            self.call(b,"retry-blocked",".4")
        row=self.read()["attempts"][-1]
        self.assertEqual(row["prior_debit"],"2.00")
        self.assertEqual(self.call(a),Decimal(".80"))
        self.balance[A]="35"
        self.assertEqual(self.call(a),0)

    def test_new_wallet_never_supplies_new_authorization(self):
        a,b=self.binding(),self.binding(B)
        self.call(a)
        self.balance[B]="500"
        self.call(b)
        self.balance[B]="496.88"
        self.assertEqual(self.call(b),Decimal(".08"))
        def crash(*args,**kwargs):
            raise OSError("interrupted")
        self.callback=crash
        with self.assertRaises(OSError):
            self.call(b,"retry-blocked","1.25")
        row=self.read()["attempts"][-1]
        self.assertEqual(Decimal(row["hold"]),Decimal(".08"))
        self.assertEqual(self.call(a),0)

    def test_credit_landmark_survives_reconciliation_error(self):
        a=self.binding()
        self.call(a)
        self.balance[A]="110"
        with patch.object(campaign, "reconcile_empty", side_effect=ValueError("bad receipt")):
            with self.assertRaises(ValueError):
                self.call(a)
        self.assertEqual(self.read()["multi_meter"]["accounts"][a.account]["last_balance"],"110")
        self.balance[A]="108.5"
        self.assertEqual(self.call(self.binding()),Decimal("2.10"))

    def test_wrong_wallet_cannot_clear_blocked_hold(self):
        a,b=self.binding(),self.binding(B)
        self.call(a)
        def block(argv, **kw):
            env=kw["env"]
            d=Path(env["STUDIO_COMPUTE_STATE"])
            rid=env["STUDIO_CAMPAIGN_ATTEMPT_ID"]
            (d/"blocked").mkdir(parents=True)
            # Missing or ambiguous provider evidence must leave the hold in place.
            self.pending=d/"blocked"/(rid+".json")
            self.blocked=dict(attempt_id=rid, provider_reason="service unavailable",outcome="unknown")
            campaign.compute.save(self.pending,self.blocked)
            return SimpleNamespace(returncode=1)
        self.callback=block
        self.call(b,"retry-blocked",".40")
        self.assertEqual(self.call(a),Decimal("2.80"))
        self.blocked["outcome"]="reconciled_empty"
        campaign.compute.save(self.pending,self.blocked)
        self.assertEqual(self.call(a),Decimal("2.80"))
        self.assertEqual(self.call(self.binding(B)),Decimal("3.20"))
        self.assertEqual(self.call(self.binding(B)),Decimal("3.20"))

    def test_main_lazy_binding_and_no_legacy_fallback(self):
        def cli(*argv):
            with patch.object(sys, "argv", ["campaign", "--state", str(self.state), *argv]), contextlib.redirect_stdout(io.StringIO()):
                campaign.main()
        orig = self.path.read_bytes()
        module = SimpleNamespace(build=lambda d, args: None)
        with patch.dict(sys.modules, campaign_binding=module):
            with self.assertRaisesRegex(ValueError, "verified compute binding"):
                cli("status","--account","first")
            self.assertEqual(self.path.read_bytes(),orig)
            seen = []
            def adapter(directory, args):
                self.assertEqual(directory, self.state.resolve())
                seen.append(args.account)
                return self.binding()
            module.build = adapter
            cli("--account", "first", "status")
            cli("status")
            self.assertEqual(seen, ["first", None])
            module.build = lambda d, args: None
            with self.assertRaisesRegex(ValueError,"verified compute binding"):
                cli("status")
            with self.assertRaisesRegex(ValueError,"verified compute binding"):
                self.call(None)
        with patch.dict(sys.modules,campaign_binding=None), self.assertRaisesRegex(ValueError,"binding unavailable"):
            cli("status")

    def test_legacy_status_does_not_resolve_identity(self):
        module=SimpleNamespace(build=lambda *args:self.fail("unexpected verifier"))
        argv=["campaign","--state",str(self.state),"status"]
        with patch.dict(sys.modules,campaign_binding=module), patch.object(sys,"argv",argv), patch.object(
                campaign, "sample", return_value=dict(balance="39.80",active=0,rate=0,epoch=1)), contextlib.redirect_stdout(io.StringIO()):
            campaign.main()
        self.assertEqual(self.read(),self.old | {"max_observed_debit":"0.20"})

    def test_stale_conflicting_and_busy_opening_readings(self):
        a,b=self.binding(),self.binding(B)
        self.call(a)
        busy=b.usage(self.state)
        busy["active"]=1
        b.usage=lambda _:busy
        before=self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.call(b)
        self.assertEqual(before,self.path.read_bytes())
        r=a.usage(self.state); r["epoch"]=self.tick-1; r["balance"]="0"
        a.usage=lambda _:r
        last = self.read()["multi_meter"]["accounts"][a.account]["last_sample_epoch"]
        for epoch in (last,last-1):
            r["epoch"]=epoch
            with self.assertRaises(ValueError):
                self.call(a)
            self.assertEqual(before,self.path.read_bytes())


if __name__=="__main__":
    unittest.main(verbosity=2)
