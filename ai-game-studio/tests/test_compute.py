"""Offline contract tests. The CLI double executes the actual uploaded Python worker."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]/"scripts"/"compute.py"
spec = importlib.util.spec_from_file_location("studio_compute", SOURCE)
compute = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compute)

FAKE = r'''#!/usr/bin/env python3
import json,os,shutil,sys,time
from pathlib import Path
root=Path(os.environ["FAKE_ROOT"])
auth,flag,config,cmd,*args=sys.argv[1:]
assert auth in ("--auth=oauth2","--auth=adc") and flag=="--config"
p=root/"active"
run=root/"vm"
run.mkdir(exist_ok=True)
mode=(root/"mode").read_text()
with (root/"commands").open("a") as f: print(cmd,file=f)
active=json.loads(p.read_text()) if p.exists() else None
if cmd=="usage":
    if active and mode=="missing-meter": sys.exit(2)
    balance="0.00" if active and mode=="debit" else "30.00"
    rate="900.0" if active and mode=="spike" else "0.00"
    print(f"Current balance: {balance} compute units\nUsage rate: {rate}/hr\nActive assignments: {int(bool(active))}")
elif cmd=="sessions":
    if active:
        name,hw=active
        ep="foreign" if mode=="replace" and (run/"armed").exists() else "owned"
        print(f"[{name}] {ep} | Hardware: {hw} | Shape: STANDARD | Variant: DEFAULT")
    else:
        print("[colab] No active sessions found on server.")
elif cmd=="new":
    assert not active and args[0]=="-s"
    if mode=="unavailable":
        print("HTTP 503: service unavailable [sensitive-marker]", file=sys.stderr)
        sys.exit(1)
    p.write_text(json.dumps([args[1],args[3] if len(args)==4 and args[2]=="--gpu" else "CPU"]))
    if mode=="lost-new":sys.exit(1)
else:
    assert active and args[:2]==["-s",active[0]]
    if cmd=="stop":
        if mode=="no-stop": sys.exit(2)
        p.unlink()
        print("[colab] Session terminated.")
    elif cmd=="drivemount":
        assert args[2:]==["/content/drive"] and (run/"armed").exists()
        if mode=="mount-error": sys.exit(2)
        if mode=="consent-required":
            print("official Drive authorization required", file=sys.stderr)
            sys.exit(1)
        if mode!="missing-drive": (run/"drive/MyDrive").mkdir(parents=True)
    elif cmd=="upload":
        shutil.copyfile(args[2],run/Path(args[3]).name)
    elif cmd=="download":
        if mode=="download-timeout" and not (run/"download-failed").exists():
            (run/"download-failed").touch()
            sys.exit(2)
        shutil.copyfile(run/Path(args[2]).name,args[3])
        if mode=="corrupt":Path(args[3]).write_bytes(b"truncated")
    elif cmd=="exec":
        assert args[2]=="--timeout" and 0 < float(args[3]) <= 60
        code=sys.stdin.read().replace("/content/"+active[0],str(run))
        if "STUDIO_ARMED" in code:
            # VM watchdog requires the real Colab runtime; tested separately.
            (run/"armed").write_text(str(os.getppid()))
            print("STUDIO_ARMED")
        elif "STUDIO_DRIVE_READY" in code:
            from unittest.mock import patch
            with patch("os.path.ismount", return_value=(run/"drive").exists()):
                exec(code.replace("/content/drive",str(run/"drive")), {})
        elif "STUDIO_LAUNCHED" in code:
            exec(code,{})
            marker=run/"lose-reply-once"
            if mode=="lost-launch" and not marker.exists():
                marker.touch()
                sys.exit(2)
        else:
            if mode=="timeout":
                time.sleep(10)
            for _ in range(50):
                if (run/"result.json").exists():break
                time.sleep(.01)
            exec(code,{})
    else:
        sys.exit(3)
'''

SCRIPT = """import os
from pathlib import Path
inp=os.environ['STUDIO_INPUT']
data=Path(inp).read_bytes() if inp else b'empty'
out=Path(os.environ['STUDIO_OUTPUT'])
assert out.suffix=='.bin'
out.write_bytes(data+b'!')
with (out.parent/'launch-count').open('a') as f:f.write('1')
"""


class ComputeTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.state=self.root/"state"
        self.fake=self.root/"fake-colab"
        self.fake.write_text(FAKE)
        self.fake.chmod(0o700)
        self.script=self.root/"job with spaces.py"
        self.script.write_text(SCRIPT)
        self.input=self.root/"input file.bin"
        self.input.write_bytes(bytes(range(256)))
        self.out=self.root/"out.bin"
        self.mode("")
        self.env=dict(os.environ,STUDIO_COMPUTE_STATE=str(self.state),
                      STUDIO_COLAB_CLI=str(self.fake),FAKE_ROOT=str(self.root))
        self.args=["run","--script",str(self.script),"--hardware","cpu","--budget-cu","1",
                   "--timeout","90","--input",str(self.input),"--output",str(self.out)]

    def mode(self,name):
        (self.root/"mode").write_text(name)

    def start(self,args):
        return subprocess.Popen([sys.executable,"-B",str(SOURCE),*args],env=self.env,
                                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)

    def invoke(self,args,ok=True):
        proc=self.start(args)
        out,err=proc.communicate(timeout=18)
        self.assertEqual(proc.returncode==0,ok,(out,err))
        return json.loads(out) if ok else err

    def wait_for(self,path):
        for _ in range(400):
            if path.exists():return
            time.sleep(.01)
        self.fail("timed out waiting for "+path.name)

    def calls(self):
        p=self.root/"commands"
        return p.read_text().splitlines() if p.exists() else []

    def test_run_binary_and_reconnect_after_lost_launch(self):
        self.mode("lost-launch")
        result=self.invoke(self.args)
        self.assertEqual(result["sha256"],compute.sha(self.out))
        self.assertEqual(self.out.read_bytes(),self.input.read_bytes()+b"!")
        self.assertEqual((self.root/"vm/launch-count").read_text(),"1")
        self.assertNotIn("drivemount",self.calls())
        self.assertEqual(self.calls().count("new"),1)
        self.assertEqual(self.calls().count("stop"),1)
        self.assertEqual(self.invoke(["status"])["phase"],"idle")

    def test_trellis_download_reassembles_multiple_chunks(self):
        png = self.root / "fixture.png"
        png.write_bytes(b"input")
        result = self.root / "output.zip"
        self.script.write_text("import os\nfrom pathlib import Path\n"
                               "Path(os.environ['STUDIO_OUTPUT']).write_bytes(b'a' * (5 << 20))\n")
        reply = self.invoke(["run", "--script", str(self.script), "--input", str(png),
                             "--output", str(result), "--hardware", "L4", "--budget-cu", "1",
                             "--timeout", "90", "--chunked-download"])
        self.assertEqual((reply["sha256"], result.stat().st_size), (compute.sha(result), 5 << 20))
        self.assertEqual(self.calls().count("download"), 2)
        self.assertEqual(self.calls().count("stop"), 1)

    def test_worker_failure_retains_allowlisted_stage_and_releases(self):
        self.script.write_text('''import json, os
from pathlib import Path
Path(os.environ['STUDIO_FAILURE_RECEIPT']).write_text(json.dumps(dict(
    worker='blender-cycles', stage='select_device', reason='no_matching_device')))
raise SystemExit(1)
''')
        self.assertIn("remote script failed (exit 1); Blender Cycles select_device / no_matching_device",
                      self.invoke(self.args, False))
        self.assertEqual(self.calls().count("stop"), 1)
        self.assertEqual(self.invoke(["status"])["phase"], "idle")
        self.assertEqual(compute.worker_error(dict(code=1, detail=dict(
            worker="blender-cycles", stage="render", reason="private URL"))), "remote script failed (exit 1)")

    def test_l4_and_optional_input(self):
        i=self.args.index("--input")
        del self.args[i:i+2]
        self.args[self.args.index("cpu")]="L4"
        self.assertEqual(self.invoke(self.args)["hardware"],"L4")

    def test_chunked_result_transfer_survives_download_failure_and_resumes(self):
        png = self.root / "fixture.png"
        png.write_bytes(b"input")
        output = self.root / "result.zip"
        self.script.write_text("import os\nfrom pathlib import Path\n"
                               "Path(os.environ['STUDIO_OUTPUT']).write_bytes(b'a' * (5 << 20))\n")
        args = ["run", "--script", str(self.script), "--hardware", "L4", "--budget-cu", "1",
                "--timeout", "90", "--input", str(png), "--output", str(output),
                "--chunked-download"]
        self.mode("download-timeout")
        first = self.invoke(args, False)
        self.assertIn("result transfer pending", first)
        saved = compute.Executor(self.state)
        self.assertEqual(saved.job["phase"], "result_pending")
        self.assertTrue(saved.lease.exists())
        self.mode("")
        result = self.invoke(args)
        self.assertEqual((output.stat().st_size, result["sha256"]), (5 << 20, compute.sha(output)))
        self.assertEqual(self.invoke(["status"])["phase"], "idle")

    def test_drive_mount_before_upload(self):
        self.invoke([*self.args, "--drive"])
        calls = self.calls()
        self.assertLess(calls.index("drivemount"), calls.index("upload"))
        self.assertEqual(calls.count("drivemount"), 1)
        self.assertEqual(self.out.read_bytes(), self.input.read_bytes()+b"!")

    def test_blender_drive_vault_reaches_worker_after_mount(self):
        vault = "New library/Blender 缓存"
        self.input = self.input.rename(self.input.with_suffix(".blend"))
        self.args[self.args.index("--input") + 1] = str(self.input)
        self.args[self.args.index("--hardware") + 1] = "T4"
        self.script.write_text('''import os
from pathlib import Path
assert os.environ['STUDIO_REQUIRE_DRIVE'] == '1'
Path(os.environ['STUDIO_OUTPUT']).write_text(os.environ['STUDIO_BLENDER_DRIVE_VAULT'], encoding='utf-8')
''')
        args = [*self.args, "--blender-drive-vault", vault]
        self.assertIn("requires a canonical directory", self.invoke(args, False))
        self.assertEqual(self.calls(), [])
        self.invoke([*args, "--drive"])
        self.assertEqual(self.out.read_text(encoding="utf-8"), vault)
        calls = self.calls()
        self.assertLess(calls.index("drivemount"), calls.index("upload"))
        self.assertEqual(calls.count("stop"), 1)

    def test_unconfirmed_drive_releases_before_upload(self):
        for mode in ("mount-error", "missing-drive", "consent-required"):
            with self.subTest(mode=mode):
                self.mode(mode)
                before = len(self.calls())
                error = self.invoke([*self.args, "--drive"], False)
                calls = self.calls()[before:]
                self.assertIn("Drive mount unconfirmed", error)
                if mode == "consent-required":
                    self.assertIn("official Drive authorization required", error)
                    self.assertEqual(calls.count("drivemount"), 1)
                    self.assertEqual(calls.count("stop"), 1)
                self.assertNotIn("upload", calls)
                self.assertFalse((self.root/"active").exists())
                self.assertFalse((self.state/"job.json").exists())

    def test_blender_drive_evidence_survives_release(self):
        self.check_blender_evidence_survives_release(drive=True)

    def test_blender_publisher_evidence_survives_release(self):
        self.check_blender_evidence_survives_release(drive=False)

    def check_blender_evidence_survives_release(self, *, drive):
        scene = self.input.rename(self.input.with_suffix(".blend"))
        self.args[self.args.index("--input") + 1] = str(scene)
        self.args[self.args.index("--hardware") + 1] = "T4"
        self.out = self.out.with_suffix(".png")
        self.args[self.args.index("--output") + 1] = str(self.out)
        source = "drive" if drive else "publisher"
        self.script.write_text('''import hashlib, json, os
from pathlib import Path
frame = b'fixture image bytes'
Path(os.environ['STUDIO_OUTPUT']).write_bytes(frame)
report = dict(runtime=dict(source=RUNTIME_SOURCE, archive_sha256='4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6'),
              cycles=dict(version='4.3.2', engine='CYCLES', device='GPU', backend='OPTIX', devices=['Tesla T4']),
              prepare_seconds=1, render_seconds=2, memory=dict(samples=2, peak_device_used_mib=640),
              frame_sha256=hashlib.sha256(frame).hexdigest())
Path(os.environ['STUDIO_BLENDER_RECEIPT']).write_text(json.dumps(report))
'''.replace("RUNTIME_SOURCE", repr(source)))
        args = [*self.args, "--drive" if drive else "--blender-evidence", "--cycles-backend", "OPTIX"]
        result = self.invoke(args)
        evidence = json.loads(self.out.with_suffix(".evidence.json").read_bytes())
        self.assertEqual(evidence["frame_sha256"], result["sha256"])
        self.assertEqual(evidence["memory"]["peak_device_used_mib"], 640)
        self.assertEqual(self.calls().count("stop"), 1)
        self.assertFalse((self.root/"active").exists())
        with self.assertRaisesRegex(compute.Failure, "Invalid Blender"):
            compute.blender_evidence(evidence, result["sha256"], "T4", "CUDA", drive=drive)
        with self.assertRaisesRegex(compute.Failure, "Invalid Blender"):
            compute.blender_evidence(evidence, result["sha256"], "T4", "OPTIX", drive=not drive)

    def test_preflight_consumes_timeout(self):
        executor = compute.Executor(self.root)
        with patch.object(executor, "now", side_effect=[100.5, 101]), patch.object(
            compute, "cli", return_value="Current balance: 30 compute units\nUsage rate: 0/hr"
        ) as cli:
            with self.assertRaisesRegex(compute.Failure, "timeout"):
                executor.create({"hardware": "cpu"}, 1, 1, 100)
            cli.assert_called_once_with(self.root, ["usage"], 0.5)
        self.assertFalse(executor.lease.exists())

    def test_cleanup_shares_one_deadline_and_retains_lease(self):
        executor = compute.Executor(self.root)
        executor.job = {"name": "studio-test", "hardware": "cpu", "endpoint": "owned", "prior": []}
        rows = "[studio-test] owned | Hardware: CPU | Shape: STANDARD"
        with patch.object(compute.time, "monotonic", side_effect=[0, 69, 71, 75]), patch.object(
            compute, "cli", side_effect=[rows, "[colab] Session terminated."]
        ) as cli:
            with self.assertRaisesRegex(compute.Failure, "release deadline"):
                executor.cleanup()
            self.assertEqual([call.args[2] for call in cli.call_args_list], [6, 4])
        self.assertEqual(json.loads(executor.lease.read_text())["phase"], "release_pending")

    def test_cleanup_keeps_stop_ack_across_inventory_timeout(self):
        executor = compute.Executor(self.root)
        attempt = "a" * 32
        executor.job = dict(name="studio-" + attempt, hardware="T4", endpoint="owned", prior=[],
                            campaign_attempt_id=attempt, started=executor.now(), peak=3, debit=0)
        rows = f"[studio-{attempt}] owned | Hardware: T4 | Shape: STANDARD"
        empty = "[colab] No active sessions found on server."
        billing = "Current balance: 100 compute units\nUsage rate: 0/hr\nActive assignments: 0"
        with patch.object(compute, "cli", side_effect=[rows, "[colab] Session terminated.",
                                                    compute.TransientTransport("sessions timed out"),
                                                    empty, billing]) as provider:
            executor.cleanup()
        proof = json.loads((self.root / "terminated" / (attempt + ".json")).read_text())
        self.assertTrue(proof["confirmed_stop"])
        self.assertFalse(executor.lease.exists())
        self.assertEqual([call.args[1][0] for call in provider.call_args_list],
                         ["sessions", "stop", "sessions", "sessions", "usage"])

    def test_unavailable_allocation_preserves_both_diagnostics(self):
        self.mode("unavailable")
        error = self.invoke(self.args,False)
        self.assertIn("503",error)
        self.assertIn("cleanup",error)
        self.assertNotIn("sensitive-marker",error)
        self.assertEqual(self.calls().count("new"),1)
        self.assertEqual(self.invoke(["status"])["phase"],"release_pending")

    def test_invalid_budgets_never_allocate(self):
        i=self.args.index("--budget-cu")
        self.invoke(self.args[:i]+self.args[i+2:],False)
        for value in ("0","-1","nan","inf","1e-20"):
            with self.subTest(value=value):
                self.invoke(self.args[:i+1]+[value]+self.args[i+2:],False)
        self.assertNotIn("new",self.calls())
        self.assertFalse((self.state/"job.json").exists())

    def test_meter_faults_release_owned_vm(self):
        for mode in ("debit","spike","missing-meter","lost-new"):
            with self.subTest(mode=mode):
                self.mode(mode)
                self.invoke(self.args,False)
                self.assertFalse((self.root/"active").exists())
                self.assertFalse((self.state/"job.json").exists())
                self.assertFalse(self.out.exists())

    def test_timeout_and_atomic_output(self):
        self.mode("timeout")
        self.args[self.args.index("90")]="1.3"
        self.out.write_bytes(b"old")
        self.invoke(self.args,False)
        self.assertEqual(self.out.read_bytes(),b"old")
        self.assertFalse((self.root/"active").exists())

    def test_script_failure_and_transfer_corruption(self):
        self.out.write_bytes(b"old")
        self.mode("corrupt")
        self.invoke(self.args,False)
        self.assertEqual(self.out.read_bytes(),b"old")
        self.assertFalse((self.root/"active").exists())
        self.mode("")
        self.script.write_text("raise SystemExit(23)")
        # Each new real allocation has a fresh /content tree.
        import shutil
        shutil.rmtree(self.root/"vm")
        self.assertIn("23",self.invoke(self.args,False))
        self.assertEqual(self.out.read_bytes(),b"old")

    def test_cancellation_lock_and_sigterm(self):
        self.mode("timeout")
        proc=self.start(self.args)
        self.wait_for(self.root/"vm/result.json")
        self.assertTrue(self.invoke(["status"])["busy"])
        self.assertIn("lock",self.invoke(self.args,False))
        self.assertEqual(self.invoke(["release"])["phase"],"release_requested")
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=10)
        self.assertNotEqual(proc.returncode,0)
        self.assertFalse((self.root/"active").exists())
        self.assertFalse((self.state/"job.json").exists())

    def test_crash_recovery_identity_and_repeat_release(self):
        self.mode("timeout")
        proc=self.start(self.args)
        self.wait_for(self.root/"vm/result.json")
        proc.kill()
        proc.communicate(timeout=12)
        self.mode("replace")
        self.assertIn("identity mismatch",self.invoke(["release"],False))
        self.assertNotIn("stop",self.calls())
        self.assertEqual(self.invoke(["status"])["phase"],"release_pending")
        self.mode("no-stop")
        self.invoke(["release"],False)
        self.assertTrue((self.state/"job.json").is_file())
        self.mode("")
        self.invoke(["release"])
        self.invoke(["release"])
        self.assertFalse((self.root/"active").exists())

    def test_resume_hard_interruption_downloads_without_rerun(self):
        self.mode("timeout")
        proc=self.start(self.args)
        self.wait_for(self.root/"vm/result.json")
        proc.kill()
        proc.communicate(timeout=12)
        self.mode("")
        lease = self.state/"job.json"
        legacy = json.loads(lease.read_text())
        del legacy["drive"]
        lease.write_text(json.dumps(legacy))
        self.assertIn("existing lease", self.invoke([*self.args, "--drive"], False))
        self.invoke(self.args)
        self.assertEqual(self.out.read_bytes(),self.input.read_bytes()+b"!")
        self.assertEqual((self.root/"vm/launch-count").read_text(),"1")
        self.assertEqual(self.calls().count("new"),1)

    def test_missing_or_nonfinite_telemetry_rejected(self):
        for raw in ("", "Current balance: NaN compute units\nUsage rate: 1/hr",
                    "Current balance: 4 compute units\nUsage rate: -2/hr"):
            with self.assertRaises(compute.Failure):
                compute.usage(raw)


if __name__=="__main__":
    unittest.main()
