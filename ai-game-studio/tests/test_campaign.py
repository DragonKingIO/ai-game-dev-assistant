import json
import os
import shutil
import subprocess
import tempfile
import sys
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from campaign import available, owned_attempts, reconcile_empty, reconcile_terminated, recover_finished_stop, trellis_retry_target
from compute import save
import multi_meter

class CampaignBudgetTest(unittest.TestCase):
    def test_recipe_duplicate_check_is_scoped_to_selected_account(self):
        first = "a" * 64
        second = "b" * 64
        ledger = dict(
            multi_meter=dict(legacy_count=0, origin=first),
            attempts=[
                dict(recipe="l4-trellis", state="released", compute_subject=first),
                dict(recipe="l4-trellis", state="released", compute_subject=second),
            ],
        )
        self.assertEqual(owned_attempts(ledger, SimpleNamespace(account=first), "l4-trellis"), [(0, ledger["attempts"][0])])
        self.assertEqual(owned_attempts(ledger, SimpleNamespace(account=second), "l4-trellis"), [(1, ledger["attempts"][1])])

    def test_not_submitted_attempt_does_not_consume_recipe_slot(self):
        owner = "a" * 64
        ledger = dict(
            multi_meter=dict(legacy_count=0, origin=owner),
            attempts=[dict(recipe="l4-trellis", state="not_submitted", compute_subject=owner)],
        )
        self.assertEqual(owned_attempts(ledger, SimpleNamespace(account=owner), "l4-trellis"), [])

    def test_historical_debit_and_reserve_reduce_current_allowance(self):
        ledger = dict(baseline="104.96", total="5", reserve="1.1",
                      max_observed_debit="0.00", attempts=[])
        self.assertEqual(available(ledger, Decimal("104.76")), Decimal("3.70"))

    def test_interrupted_hold_and_refund_do_not_create_new_budget(self):
        ledger = dict(baseline="104.96", total="5", reserve="1.1",
                      max_observed_debit="0.01", attempts=[dict(hold="3.89", prior_debit="0.01")])
        self.assertEqual(available(ledger, Decimal("105.00")), Decimal("0"))

    def test_settle_only_matching_reconciled_empty_receipt(self):
        ledger = dict(attempts=[dict(id="second", hold="3.9", before=dict(balance="104.96"))])
        reading = dict(balance="104.96", rate=0, active=0)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            receipts = directory / "blocked"
            receipts.mkdir()
            path = receipts / "receipt.json"
            for match, outcome, expected in [("old","reconciled_empty","3.9"),
                                              ("second","unconfirmed","3.9"),
                                              ("second","reconciled_empty","0")]:
                path.write_text(json.dumps(dict(attempt_id=match, http_status=503, outcome=outcome)))
                reconcile_empty(ledger, directory, reading)
                self.assertEqual(ledger["attempts"][0]["hold"], expected)
        self.assertEqual(ledger["attempts"][0]["state"], "externally_blocked")

    def test_confirmed_stop_keeps_rate_and_release_reserve(self):
        ledger = dict(attempts=[dict(id="example",hold="3.9",before=dict(balance="104.96"))])
        reading = dict(balance="104.96",rate=0,active=0)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "terminated").mkdir()
            save(root / "terminated/example.json", dict(
                attempt_id="example", confirmed_stop=True, started=1000, ended=1046,
                peak_rate=3, debit=0))
            reconcile_terminated(ledger, root, reading)
            self.assertEqual(ledger["attempts"][0]["hold"],"0.11")

    def test_later_account_debit_preserves_released_attempt_settlement(self):
        subject = "b" * 64
        before = dict(balance="100", epoch=1000)
        after = dict(balance="100", epoch=1050, active=0, rate=0, compute_subject=subject)
        attempt = dict(id="example", hold="0.11", prior_debit="0", before=before,
                       after=after, state="released", compute_subject=subject)
        original = deepcopy(attempt)
        ledger = dict(total="5", reserve="1.1", attempts=[attempt], multi_meter=dict(
            version=1, origin=subject, legacy_count=0,
            accounts={subject: dict(baseline="100", last_balance="100", max_observed_debit="0",
                                    last_sample_epoch=1050)}))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "terminated").mkdir()
            save(root / "terminated/example.json", dict(
                attempt_id="example", confirmed_stop=True, started=1000, ended=1046,
                peak_rate=3, debit=0))
            reading = multi_meter.observe(ledger, SimpleNamespace(account=subject, origin=subject),
                                          dict(balance="97.57", epoch=2000, active=0, rate=0,
                                               verified_subject_key=subject))
            reconcile_terminated(ledger, root, reading)
        self.assertEqual(attempt, original)
        self.assertEqual(ledger["multi_meter"]["accounts"][subject]["max_observed_debit"], "2.43")
        self.assertEqual(multi_meter.remaining(ledger), Decimal("1.47"))

    def test_trellis_retry_requires_same_account_and_proven_empty_allocation(self):
        rid = "a" * 32
        subject = "b" * 64
        route_digest = "c" * 64
        row = dict(id=rid, recipe="l4-trellis", compute_subject=subject,
                   state="released", exit_code=1, hold=".19",
                   failure_category="allocation_error_reconciled_empty",
                   before=dict(balance="100", epoch=10),
                   after=dict(balance="100", epoch=50, active=0, rate=0, compute_subject=subject))
        ledger = dict(multi_meter=dict(legacy_count=0, origin=subject), attempts=[row])
        proof = dict(hardware="L4", attempt_id=rid, subject_route_digest=route_digest,
                     confirmed_empty=True, confirmed_stop=False, started=20, ended=30, debit=0)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / "compute" / "terminated" / (rid + ".json")
            path.parent.mkdir(parents=True)
            identity = dict(compute_subject=subject, subject_route_digest=route_digest)
            with patch("compute.preflight_identity", return_value=(None, identity)):
                meter = SimpleNamespace(account=subject)
                save(path, proof)
                self.assertEqual(trellis_retry_target(state, ledger, meter, 0, rid), rid)
                with self.assertRaisesRegex(ValueError, "same account"):
                    trellis_retry_target(state, ledger, SimpleNamespace(account="d" * 64), 0, rid)
                for change in ({"hardware": "T4"}, {"confirmed_stop": True}, {"debit": .1},
                               {"subject_route_digest": "e" * 64}, {"ended": 51}):
                    with self.subTest(change=change):
                        save(path, proof | change)
                        with self.assertRaisesRegex(ValueError, "original settled L4"):
                            trellis_retry_target(state, ledger, meter, 0, rid)

    def test_recover_official_stop_only_when_original_account_is_idle_and_keep_hold(self):
        rid, subject = "a" * 32, "b" * 64
        before = dict(balance="100", epoch=10)
        after = dict(balance="100", epoch=50, active=0, rate=0, compute_subject=subject)
        row = dict(id=rid, compute_subject=subject, state="finished", exit_code=0, hold=".33", before=before)
        ledger = dict(multi_meter=dict(origin=subject, accounts={subject: {}}), attempts=[row])
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            runtime = directory / "compute"
            runtime.mkdir(mode=0o700)
            route = directory / "subject-routes" / ("studio-" + rid)
            history = route / "cli-home/.config/colab-cli/history" / (route.name + ".jsonl")
            history.parent.mkdir(parents=True)
            for parent in history.parents:
                if parent == directory:
                    break
                parent.chmod(0o700)
            events = [
                dict(event_type="session_created", timestamp="1970-01-01T00:00:20+00:00", accelerator="T4"),
                dict(event_type="session_terminated", timestamp="1970-01-01T00:00:30+00:00", reason="pruned"),
            ]
            def write_history():
                history.write_text("".join(json.dumps(event) + "\n" for event in events))
                history.chmod(0o600)

            write_history()
            identity = dict(compute_subject=subject, subject_route_digest="c" * 64)
            with patch("compute.preflight_identity", return_value=(route, identity)), patch(
                "subject_dispatch.invoke",
                return_value=SimpleNamespace(returncode=0, stdout="[other] ep | Hardware: T4 | active"),
            ) as provider:
                with self.assertRaisesRegex(ValueError, "acknowledged user stop"):
                    recover_finished_stop(directory, ledger, after, rid)
                provider.assert_not_called()
                events[-1]["reason"] = "user_requested"
                write_history()
                with self.assertRaisesRegex(ValueError, "inventory is not empty"):
                    recover_finished_stop(directory, ledger, after, rid)
                provider.return_value.stdout = "[colab] No active sessions found on server."
                recover_finished_stop(directory, ledger, after, rid)
            proof = json.loads((runtime / "terminated" / (rid + ".json")).read_text())
            self.assertEqual((proof["source"], proof["ended"]), ("official_cli_history", 30))
            reconcile_terminated(ledger, runtime, after)
            self.assertEqual((row["state"], row["hold"]), ("released", "0.33"))


class CampaignCLITest(unittest.TestCase):
    """Exercise the real CLI, lock, ledger writes and subprocess budget handoff locally."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.state = root / "ledger"
        self.script = root / "campaign.py"
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        for name in ("campaign.py", "compute.py", "multi_meter.py", "workspace_cli.py",
                     "gpu_schedule.py", "gpu_preflight.py", "cycles_probe.py"):
            shutil.copyfile(scripts / name, root / name)
        provider = root / "local-meter"
        provider.write_text(
            "#!/bin/sh\n"
            'test "$4" = usage || exit 2\n'
            "echo 'Current balance: 100 compute units'\n"
            "echo 'Usage rate: 0.00/hr'\n"
            "echo 'Active assignments: 0'\n"
        )
        provider.chmod(0o700)
        (root / "acceptance.py").write_text("""
import json, os, sys
from pathlib import Path
state = Path(os.environ['STUDIO_COMPUTE_STATE'])
attempt = json.loads((state.parent / 'campaign.json').read_text())['attempts'][-1]
assert attempt['state'] == 'reserved'
assert attempt['id'] == os.environ['STUDIO_CAMPAIGN_ATTEMPT_ID']
assert sys.argv[1:] == ['--native-drive', *attempt['arguments'], '--budget-cu', attempt['hold']]
state.mkdir(exist_ok=True)
(state / 'job.json').write_text('{}')
sys.exit(7)
""")
        self.env = dict(os.environ, STUDIO_COLAB_CLI=str(provider), STUDIO_COLAB_AUTH="oauth2")
        self.invoke("init", "--baseline", "100", "--total", "5", "--reserve", "1.10")

    def invoke(self, *args, expected=0):
        proc = subprocess.run([sys.executable, "-B", str(self.script), "--state", str(self.state), *args],
                              capture_output=True, text=True, env=self.env, timeout=10)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        return proc

    def ledger(self):
        return json.loads((self.state / "campaign.json").read_text())

    def test_partial_persist_resume_and_pending_cleanup(self):
        args = ("--", "--profile", "local")
        self.invoke("run", "--native-drive", "--batch-cap-cu", "1.50", *args, expected=7)
        attempt, = self.ledger()["attempts"]
        self.assertEqual((attempt["batch_cap_cu"], attempt["reserved_cu"], attempt["hold"], attempt["exit_code"]),
                         ("1.50", "1.50", "1.50", 7))
        self.invoke("run", "--native-drive", "--batch-cap-cu", "5", *args, expected=1)
        self.invoke("resume", "--native-drive", "--batch-cap-cu", "5", *args, expected=2)
        self.invoke("resume", "--native-drive", "--", "--profile", "other", expected=1)
        self.invoke("resume", "--native-drive", *args, expected=7)
        self.assertEqual(self.ledger()["attempts"][0]["id"], attempt["id"])
        self.assertEqual([a["hold"] for a in self.ledger()["attempts"]], ["1.50"])

    def test_ceiling_and_retry_after_empty_receipt(self):
        self.invoke("run", "--native-drive", "--batch-cap-cu", "5", "--", expected=7)
        attempt, = self.ledger()["attempts"]
        self.assertEqual(attempt["hold"], "3.90")
        directory = self.state / "compute"
        (directory / "job.json").unlink()
        (directory / "blocked").mkdir()
        (directory / "blocked/503.json").write_text(json.dumps(
            dict(attempt_id=attempt["id"], http_status=503, outcome="reconciled_empty")))
        self.invoke("run", "--native-drive", "--batch-cap-cu", "1.50", "--", expected=1)
        self.invoke("retry-blocked", "--native-drive", "--batch-cap-cu", "0.50", "--", expected=7)
        old, new = self.ledger()["attempts"]
        self.assertEqual((old["state"], old["hold"], old["reserved_cu"]), ("externally_blocked", "0", "3.90"))
        self.assertEqual((new["state"], new["hold"]), ("reserved", "0.50"))

    def test_invalid_cap_preserves_ledger(self):
        original = (self.state / "campaign.json").read_bytes()
        for value in ("0", "-1", "NaN", "Inf", "-Infinity", "5.0001", "invalid"):
            with self.subTest(value=value):
                self.invoke("run", "--native-drive", "--batch-cap-cu=" + value, "--", expected=1)
                self.assertEqual((self.state / "campaign.json").read_bytes(), original)

    def test_uncapped_legacy_attempt_can_resume(self):
        self.invoke("run", "--native-drive", "--", expected=7)
        self.invoke("resume", "--native-drive", "--", expected=7)
        attempt, = self.ledger()["attempts"]
        self.assertNotIn("batch_cap_cu", attempt)
        self.assertEqual(attempt["hold"], "3.90")

    def test_next_batch_clips_to_remaining_after_confirmed_release(self):
        self.invoke("run", "--native-drive", "--batch-cap-cu", "3.50", "--", expected=7)
        first, = self.ledger()["attempts"]
        directory = self.state / "compute"
        (directory / "job.json").unlink()
        receipts = directory / "terminated"
        receipts.mkdir()
        save(receipts / (first["id"] + ".json"), dict(
            attempt_id=first["id"], confirmed_stop=True, started=1000,
            ended=1046, peak_rate=3, debit=3.1))
        self.invoke("run", "--native-drive", "--batch-cap-cu", "1.50", "--", expected=7)
        released, reserved = self.ledger()["attempts"]
        self.assertEqual((released["state"], released["hold"]), ("released", "3.10"))
        self.assertEqual((reserved["batch_cap_cu"], reserved["reserved_cu"], reserved["hold"]),
                         ("1.50", "0.80", "0.80"))

    def setup_cpu_runtime(self, mode=""):
        # Keep the real campaign, compute executor, uploaded source, and worker.
        # Only the provider CLI and the remote machine's hardware/Colab APIs are simulated.
        from test_compute import FAKE
        root = self.script.parent
        shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts/cpu_probe.py", root / "cpu_probe.py")
        provider = Path(self.env["STUDIO_COLAB_CLI"])
        fake = FAKE.replace('else "30.00"', 'else "100.00"')
        if mode == "missing-drive":
            probe = 'elif "STUDIO_DRIVE_READY" in code:'
            self.assertIn(probe, fake)
            fake = fake.replace(probe, probe + '\n            sys.exit(2)')
        fake = fake.replace('if "STUDIO_ARMED" in code:', '''
        if mode == 'interrupt-once' and not (root/'interrupted').exists():
            import signal
            (root/'interrupted').touch()
            os.kill(os.getppid(), signal.SIGKILL)
            sys.exit(1)
        if "STUDIO_ARMED" in code:''')
        provider.write_text(fake)
        (root / "mode").write_text(mode)
        (root / "sitecustomize.py").write_text("""
import os, sys
from pathlib import Path
if Path(sys.argv[0]).name == 'job.py':
    import types, platform
    from unittest.mock import patch
    colab = types.ModuleType('google.colab')
    colab.runtime = types.SimpleNamespace(_IS_EXTERNAL_COLAB=True)
    sys.modules['google'] = types.ModuleType('google')
    sys.modules['google.colab'] = colab
    os.environ['TBE_RUNTIME_ADDR'] = 'fixture'
    drive = Path(os.environ['FAKE_ROOT']) / 'vm/drive'
    patch('platform.system', return_value='Linux').start()
    patch('platform.machine', return_value='x86_64').start()
    patch('os.sched_getaffinity', create=True, return_value={0,1}).start()
    patch('os.path.ismount', side_effect=lambda p: str(p)=='/content/drive' and drive.is_dir()).start()
    real_is_dir = Path.is_dir
    def is_dir(path):
        if str(path) == '/content/drive/MyDrive':
            return real_is_dir(drive/'MyDrive')
        return real_is_dir(path)
    patch.object(Path, 'is_dir', is_dir).start()
    patch.object(Path, 'glob', return_value=iter(())).start()
""")
        self.env.update(FAKE_ROOT=str(root), PYTHONPATH=str(root), PYTHONDONTWRITEBYTECODE="1")

    def test_cpu_probe_retry_resume_and_receipt(self):
        import zipfile
        self.setup_cpu_runtime("interrupt-once")
        ledger = self.ledger()
        ledger["attempts"].append(dict(id="old", prior_debit="0", hold="0", state="externally_blocked"))
        (self.state / "campaign.json").write_text(json.dumps(ledger))
        self.invoke("run", "--native-drive", "--recipe", "cpu-probe", expected=1)
        # A killed compute subprocess exits by signal. Campaign persists its lease for resume.
        self.invoke("retry-blocked", "--native-drive", "--recipe", "cpu-probe", expected=247)
        attempt = self.ledger()["attempts"][-1]
        lease = json.loads((self.state / "compute/job.json").read_text())
        self.assertEqual((lease["hardware"], lease["drive"], lease["timeout"], lease["budget"]),
                         ("cpu", True, 600, 0.50))
        self.assertEqual((lease["input"], set(lease["uploads"])), ("", {"job.py"}))
        self.assertEqual(attempt["recipe"], "cpu-probe")
        self.invoke("resume", "--native-drive", "--recipe", "cpu-probe", expected=2)
        self.invoke("resume", "--native-drive", "--", "--profile", "other", expected=1)
        self.invoke("resume", "--native-drive")
        final = self.ledger()["attempts"][-1]
        self.assertEqual((final["id"], final["state"], final["reserved_cu"]), (attempt["id"], "released", "0.50"))
        with zipfile.ZipFile(self.state / (final["id"] + "-cpu-probe.zip")) as z:
            self.assertEqual(z.namelist(), ["receipt.json"])
            result = json.loads(z.read("receipt.json"))
        self.assertEqual(result, dict(recipe="cpu-probe", system="Linux", architecture="x86_64",
                                     available_cpus=2, colab_runtime=True, drive_mounted=True))
        calls = (self.script.parent / "commands").read_text().splitlines()
        for name in ("new", "drivemount", "upload", "download", "stop"):
            self.assertEqual(calls.count(name), 1, name)
        self.assertFalse((self.state / "compute/job.json").exists())

    def test_cpu_requires_mount_and_honors_smaller_cap(self):
        self.setup_cpu_runtime("missing-drive")
        self.invoke("run", "--native-drive", "--recipe", "cpu-probe", "--batch-cap-cu", "0.25", expected=1)
        attempt, = self.ledger()["attempts"]
        self.assertEqual((attempt["state"], attempt["reserved_cu"]), ("released", "0.25"))
        self.assertFalse(list(self.state.glob("*.zip")))
        calls = (self.script.parent / "commands").read_text().splitlines()
        self.assertIn("stop", calls)
        self.assertNotIn("upload", calls)

    def test_cpu_probe_detects_mount_lost_after_preflight(self):
        self.setup_cpu_runtime()
        root = self.script.parent
        with (root / "sitecustomize.py").open("a") as site:
            site.write("\nif Path(sys.argv[0]).name == 'job.py':\n    patch('os.path.ismount', return_value=False).start()\n")
        self.invoke("run", "--native-drive", "--recipe", "cpu-probe", expected=1)
        self.assertFalse(list(self.state.glob("*.zip")))
        calls = (root / "commands").read_text().splitlines()
        self.assertEqual([calls.count(c) for c in ("drivemount","upload","stop")], [1,1,1])

    def test_cpu_rejects_all_forwarded_arguments_before_reserving(self):
        for flag in ("--script", "--hardware", "--hardware-candidate", "--input", "--output",
                     "--timeout", "--allocation-attempts", "--profile", "--recipe"):
            with self.subTest(flag=flag):
                self.invoke("run", "--recipe", "cpu-probe", "--", flag, "other", expected=1)
        self.assertEqual(self.ledger()["attempts"], [])

    def setup_restore_runtime(self, mode=""):
        import hashlib
        self.setup_cpu_runtime(mode)
        root = self.script.parent
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        for name in ("cpu_restore.py", "restore_one.py"):
            shutil.copyfile(scripts / name, root / name)
        # Substitute local OAuth + HTTPS, retain registration checks and media reading.
        with (root / "restore_one.py").open("a") as source:
            source.write("""
from unittest.mock import MagicMock
@contextmanager
def existing_session():
    session = MagicMock()
    def get(url, params, **options):
        assert url == "https://www.googleapis.com/drive/v3/files/local-id"
        assert options["allow_redirects"] is False
        response = MagicMock()
        response.status_code = 403 if (Path(__file__).parent / "deny-api").exists() else 200
        response.json.return_value = dict(id="local-id", size=14, mimeType="application/octet-stream",
                                          capabilities=dict(canDownload=True),
                                          error=dict(errors=[dict(reason="accessNotConfigured")]))
        response.headers = {}
        response.raw.read.return_value = b"studio-fixture"
        return response
    session.get.side_effect = get
    # requests.Response.__enter__ returns the response itself.
    class Context:
        def get(self, *args, **kwargs):
            response = session.get(*args, **kwargs)
            response.__enter__.return_value = response
            return response
    yield Context()
""")
        self.registration = root / "registration.json"
        self.record = dict(file_id="local-id", approved_for_cpu=True,
                           sha256=hashlib.sha256(b"studio-fixture").hexdigest())
        self.registration.write_text(json.dumps(self.record))

    def test_restore_resume_without_mount_or_remote_identity(self):
        import zipfile
        self.setup_restore_runtime("interrupt-once")
        self.invoke("run", "--recipe", "cpu-restore", "--registration", str(self.registration),
                    "--batch-cap-cu", "0.25", expected=247)
        attempt, = self.ledger()["attempts"]
        job = json.loads((self.state / "compute/job.json").read_text())
        self.assertEqual((job["hardware"], job["budget"], job["drive"], job["timeout"]),
                         ("cpu", 0.25, False, 600))
        self.assertEqual(set(job["uploads"]), {"job.py", "input.bin"})
        self.registration.unlink()
        self.invoke("resume")
        root = self.script.parent
        self.assertEqual((root / "vm/input.bin").read_bytes(),
                         bytes.fromhex(self.record["sha256"]) + b"studio-fixture")
        calls = (root / "commands").read_text().splitlines()
        self.assertEqual((calls.count("new"), calls.count("stop"), calls.count("drivemount")), (1, 1, 0))
        self.assertEqual(self.ledger()["attempts"][0]["state"], "released")
        with zipfile.ZipFile(self.state / (attempt["id"] + "-cpu-restore.zip")) as z:
            self.assertEqual(z.namelist(), ["receipt.json"])
            result = json.loads(z.read("receipt.json"))
        self.assertEqual((result["bytes"], result["actual_sha256"], result["expected_sha256"]),
                         (14, self.record["sha256"], self.record["sha256"]))

    def test_restore_fails_before_allocation(self):
        self.setup_restore_runtime()
        for changes in (dict(approved_for_cpu=False), dict(sha256="0"*64), dict(file_id="../other")):
            self.registration.write_text(json.dumps(dict(self.record, **changes)))
            self.invoke("run", "--recipe", "cpu-restore", "--registration", str(self.registration), expected=1)
        self.invoke("run", "--recipe", "cpu-probe", "--registration", str(self.registration), expected=1)
        self.assertEqual(self.ledger()["attempts"], [])
        self.assertNotIn("new", (self.script.parent / "commands").read_text().splitlines())

    def test_restore_worker_rejects_corruption_empty_and_oversize(self):
        from cpu_restore import restore
        root = self.script.parent
        for packet in (bytes(32), bytes(33), bytes(32+4097)):
            (root/"packet").write_bytes(packet)
            with self.assertRaises(ValueError):
                restore(root/"packet", root/"receipt.zip")
            self.assertFalse((root/"receipt.zip").exists())

    def test_restore_403_mounts_once_and_rejects_missing_manifest(self):
        self.setup_restore_runtime()
        from cpu_restore import MODEL_SNAPSHOT
        self.registration.write_text(json.dumps(dict(self.record, sha256=MODEL_SNAPSHOT)))
        (self.script.parent / "deny-api").touch()
        denied = self.invoke("run", "--recipe", "cpu-restore", "--registration", str(self.registration), expected=1)
        self.assertIn("Drive HTTP 403", denied.stderr)
        self.assertEqual(self.ledger()["attempts"], [])
        self.assertNotIn("new", (self.script.parent / "commands").read_text().splitlines())
        self.invoke("run", "--native-drive", "--recipe", "cpu-restore", "--registration", str(self.registration), expected=1)
        attempt, = self.ledger()["attempts"]
        self.assertEqual((attempt["drive_api_status"], attempt["restore_mode"], attempt["state"]),
                         (403, "mounted", "released"))
        self.assertEqual(attempt["reserved_cu"], "0.50")
        calls = (self.script.parent / "commands").read_text().splitlines()
        self.assertEqual([calls.count(c) for c in ("new","drivemount","upload","stop")], [1,1,2,1])
        self.assertFalse(list(self.state.glob("*.zip")))

    def test_mounted_manifest_restores_and_compares_independent_sha(self):
        import hashlib
        import zipfile
        from unittest.mock import patch
        import cpu_restore
        mount = self.script.parent / "drive"
        data = b'{"files":{},"format":1}'
        expected = hashlib.sha256(data).hexdigest()
        path = mount / "MyDrive" / cpu_restore.TOOL_VAULT / "manifests" / (expected + ".json")
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        output = self.state / "test.zip"
        read_manifest = cpu_restore.mounted_manifest
        with patch.object(cpu_restore, "TOOL_SNAPSHOT", expected), patch("os.path.ismount", return_value=True), \
                patch.object(cpu_restore, "mounted_manifest", side_effect=lambda snapshot=None: read_manifest(mount, snapshot)):
            cpu_restore.restore(None, output)
            with zipfile.ZipFile(output) as z:
                receipt = json.loads(z.read("receipt.json"))
            self.assertEqual((receipt["source"], receipt["actual_sha256"], receipt["drive_mounted"]),
                             ("mounted", expected, True))
            output.unlink()
            path.write_bytes(data+b"!")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                cpu_restore.restore(None, output)
            self.assertFalse(output.exists())

    def test_restore_403_reads_registered_real_manifest_in_simulated_mount(self):
        import zipfile
        from cpu_restore import MODEL_SNAPSHOT
        self.setup_restore_runtime()
        root = self.script.parent
        self.registration.write_text(json.dumps(dict(self.record, sha256=MODEL_SNAPSHOT)))
        (root / "deny-api").touch()
        fixture = Path(__file__).with_name("restore-model-manifest.json")
        # Map only fixture filesystem calls made by the simulated Linux worker.
        with (root / "sitecustomize.py").open("a") as site:
            site.write("""
if Path(sys.argv[0]).name == 'job.py':
    orig_resolve = Path.resolve
    def resolve(path, *args, **kwargs):
        if str(path).startswith('/content/drive/'):
            path = drive / path.relative_to('/content/drive')
        return orig_resolve(path, *args, **kwargs)
    patch.object(Path, 'resolve', resolve).start()
""")
        provider = Path(self.env["STUDIO_COLAB_CLI"])
        code = provider.read_text().replace('elif cmd=="upload":', """
        manifest = root/"vm/drive/MyDrive/AI Game Lab · P0-P1 Pilot/model-cache/manifests"/MANIFEST_NAME
        manifest.parent.mkdir(parents=True)
        shutil.copyfile(root/"fixture", manifest)
    elif cmd=="upload":""".replace("MANIFEST_NAME", repr(MODEL_SNAPSHOT + ".json")))
        provider.write_text(code)
        shutil.copyfile(fixture, root / "fixture")
        self.invoke("run", "--native-drive", "--recipe", "cpu-restore", "--registration", str(self.registration))
        attempt, = self.ledger()["attempts"]
        with zipfile.ZipFile(self.state / (attempt["id"] + "-cpu-restore.zip")) as z:
            receipt = json.loads(z.read("receipt.json"))
        self.assertEqual((receipt["source"], receipt["bytes"], receipt["actual_sha256"]),
                         ("mounted", 508, MODEL_SNAPSHOT))
        calls = (root / "commands").read_text().splitlines()
        self.assertEqual([calls.count(c) for c in ("new", "drivemount", "stop")], [1,1,1])

    def test_verified_packet_cli_real_asset_without_api_or_mount(self):
        import zipfile
        from cpu_restore import MODEL_SNAPSHOT
        self.setup_cpu_runtime()
        root = self.script.parent
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        shutil.copyfile(scripts / "cpu_restore.py", root / "cpu_restore.py")
        raw = Path(__file__).with_name("restore-model-manifest.json").read_bytes()
        packet = root / "local.bin"
        packet.write_bytes(bytes.fromhex(MODEL_SNAPSHOT) + raw)
        self.invoke("run", "--recipe", "cpu-restore", "--batch-cap-cu", "0.50",
                    "--verified-local-packet", str(packet))
        attempt, = self.ledger()["attempts"]
        self.assertEqual((attempt["state"], attempt["asset_sha256"], attempt["reserved_cu"]),
                         ("released", MODEL_SNAPSHOT, "0.50"))
        calls = (root/"commands").read_text().splitlines()
        self.assertEqual([calls.count(c) for c in ("new","upload","drivemount","stop")], [1,2,0,1])
        self.assertEqual((root/"vm/input.packet").read_bytes(), packet.read_bytes())
        with zipfile.ZipFile(self.state / (attempt["id"] + "-cpu-restore.zip")) as z:
            receipt = json.loads(z.read("receipt.json"))
        self.assertEqual((receipt["source"], receipt["bytes"], receipt["actual_sha256"],
                          receipt["drive_mounted"]), ("verified-local-packet", 508, MODEL_SNAPSHOT, False))

    def test_verified_packet_rejects_unknown_sha_tampering_and_size(self):
        import hashlib
        from cpu_restore import MODEL_SNAPSHOT
        self.setup_restore_runtime()
        packet = self.script.parent/"local.bin"
        for contents in (hashlib.sha256(b"x").digest()+b"x", bytes.fromhex(MODEL_SNAPSHOT)+b"x",
                         bytes.fromhex(MODEL_SNAPSHOT), bytes.fromhex(MODEL_SNAPSHOT)+bytes(4097)):
            packet.write_bytes(contents)
            self.invoke("run","--recipe","cpu-restore","--verified-local-packet",str(packet),expected=1)
        self.invoke("run","--recipe","cpu-restore","--verified-local-packet",str(packet),
                    "--registration", str(self.registration), expected=2)
        self.assertFalse(self.ledger()["attempts"])
        self.assertNotIn("new",(self.script.parent/"commands").read_text().splitlines())
