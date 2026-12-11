import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
import zlib
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "modules")]
import campaign
import cloud_acceptance
import cpu_object
import l4_object
import verify_cpu_rebuild


class L4Object(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "campaign.json"
        self.state.touch(mode=0o600)
        self.state.write_text(json.dumps(dict(total="2", reserve=".4", baseline="10",
                                              max_observed_debit="0", attempts=[])))
        self.argv = ["campaign", "--state", str(self.root), "run", "--recipe", "l4-object-infer",
                     "--tools-url-file", "tools", "--weight-url-file", "weight"]

    def test_gate_before_reservation(self):
        for extra in ([], ["--", "--drive"], ["--", "unexpected"], ["--native-drive"]):
            with self.subTest(extra=extra), patch.object(sys, "argv", self.argv + extra), patch.object(
                    campaign, "sample", side_effect=AssertionError), self.assertRaises(ValueError):
                campaign.main()
            self.assertFalse(json.loads(self.state.read_bytes())["attempts"])

    def test_parse_real_compute_argv(self):
        def inspect(argv, **kwargs):
            parsed = campaign.compute.parser().parse_args(argv[2:])
            self.assertEqual((parsed.hardware, parsed.allocation_attempts, parsed.hardware_candidate,
                              parsed.drive, parsed.budget_cu), ("L4", 1, None, False, 1.6))
            self.assertTrue(zipfile.is_zipfile(parsed.script))
            self.assertEqual(parsed.input.stat().st_mode & 0o777, 0o600)
            return subprocess.CompletedProcess(argv, 1)
        with patch.object(sys, "argv", self.argv + ["--batch-cap-cu", "3"]), patch.object(
                verify_cpu_rebuild, "verify") as gate, patch.object(cpu_object, "tickets", return_value=[]), patch.object(
                campaign, "sample", return_value=dict(balance="10", active=0, rate=0)), patch.object(
                campaign.subprocess, "run", side_effect=inspect) as invoke:
            self.assertEqual(campaign.main(), 1)
            with self.assertRaisesRegex(ValueError, "already attempted"):
                campaign.main()
            gate.assert_called_once_with(self.root)
            invoke.assert_called_once()

    def test_public_checkpoint_accepts_first_and_released_success_without_private_cpu_proof(self):
        argv = [arg for arg in self.argv if arg not in ("--tools-url-file", "tools")]
        argv += ["--batch-cap-cu", ".3"]
        baseline = json.loads(self.state.read_bytes())
        previous = dict(id="1" * 32, recipe="l4-object-infer", state="released", private_tools=False, weight=True,
                        exit_code=0, after=dict(active=0, rate=0), hold=".1", prior_debit="0")
        old_failure = dict(previous, id="2" * 32, exit_code=1)
        for attempts in ([], [old_failure, previous]):
            with self.subTest(attempts=len(attempts)), patch.object(
                    sys, "argv", argv), patch.object(verify_cpu_rebuild, "verify", side_effect=AssertionError), \
                    patch.object(cpu_object, "tickets", return_value=[]), patch.object(
                        campaign, "sample", return_value=dict(balance="10", active=0, rate=0)), \
                    patch.object(campaign.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as launch:
                self.state.write_text(json.dumps(dict(baseline, attempts=attempts)))
                self.assertEqual(campaign.main(), 1)
                launch.assert_called_once()
                command = campaign.compute.parser().parse_args(launch.call_args.args[0][2:])
                self.assertEqual((command.allocation_attempts, command.budget_cu, command.drive), (1, .3, False))

        self.state.write_text(json.dumps(dict(baseline, attempts=[previous, old_failure])))
        with patch.object(sys, "argv", argv), patch.object(campaign, "sample", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "already attempted"):
                campaign.main()

    def test_retry_after_other_recipe_requires_latest_block_and_same_account(self):
        first = "1" * 32
        owner = "a" * 64
        block = dict(id=first, compute_subject=owner, recipe="l4-object-infer",
                     state="externally_blocked", private_tools=False, hold="0", exit_code=1)
        ledger = dict(attempts=[block, dict(recipe="cpu-h5", compute_subject=owner, state="released")],
                      multi_meter=dict(legacy_count=0))
        input_args = (ledger, SimpleNamespace(account=owner), block["recipe"], False, first)
        self.assertEqual(campaign.gpu_retry_target(*input_args), first)
        with self.assertRaises(ValueError):
            campaign.gpu_retry_target(ledger, SimpleNamespace(account="b" * 64), block["recipe"], False, first)
        with self.assertRaises(ValueError):
            campaign.gpu_retry_target(ledger, input_args[1], block["recipe"], True, first)
        ledger["attempts"].append(dict(block, id="2" * 32, state="released"))
        with self.assertRaises(ValueError):
            campaign.gpu_retry_target(*input_args)

    def test_sdxl_diagnostic_retry_consumes_latest_legacy_failure_once(self):
        original = "1" * 32
        owner = "a" * 64
        row = dict(id=original, recipe="t4-object-infer", state="released", weight=True,
                   private_tools=False, exit_code=1)
        ledger = dict(attempts=[row], multi_meter=dict(legacy_count=1, origin=owner))
        meter = SimpleNamespace(account=owner)
        stopped = self.root / "compute" / "terminated"
        stopped.mkdir(parents=True)
        campaign.compute.save(stopped / (original + ".json"), dict(
            attempt_id=original, hardware="T4", confirmed_stop=True))
        bundle = self.root / (original + "-t4-object-infer.zip")
        with zipfile.ZipFile(bundle, "x") as result:
            result.writestr("receipt.json", json.dumps(dict(status="failed", stage="sdxl_inference",
                                                           reason="CalledProcessError", returncode=1)))
        bundle.chmod(0o600)
        campaign.sdxl_diagnostic_retry(self.root, ledger, meter, original)
        with self.assertRaisesRegex(ValueError, "original released"):
            campaign.sdxl_diagnostic_retry(self.root, ledger, SimpleNamespace(account="b" * 64), original)
        ledger["attempts"].append(dict(row, id="2" * 32, compute_subject=owner))
        with self.assertRaisesRegex(ValueError, "no later attempt"):
            campaign.sdxl_diagnostic_retry(self.root, ledger, meter, original)

    def test_generate_and_verify(self):
        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
        real_infer = cloud_acceptance.infer
        def infer(name, profile, work, source, dest):
            __import__("inspect").signature(real_infer).bind(name, profile, work, source, dest)
            self.assertEqual((name, profile["revision"]), ("sdxl", cloud_acceptance.COMFY_REV))
            self.assertEqual(json.loads(source.read_bytes()), l4_object.PROMPT)
            self.assertEqual((work / cloud_acceptance.CHECKPOINT).read_bytes(), b"verified fixture")
            header = struct.pack(">IIBBBBB", 896, 768, 8, 2, 0, 0, 0)
            dest.write_bytes(bytes.fromhex("89504e470d0a1a0a") + chunk(b"IHDR", header) +
                             chunk(b"IDAT", zlib.compress(bytes(768*(896*3+1)))) + chunk(b"IEND", b""))
            return dict(device="NVIDIA L4", torch="fixture", inference_seconds=2, peak_allocated_bytes=100)
        rows = [dict(source=s, bytes=n, actual_sha256=h, first="committed", second="cache_hit",
                     elapsed_s=1, disk_free_before=n, disk_free_after=1) for s,n,h in (cpu_object.TOOLS, cpu_object.WEIGHT)]
        (self.root / "cache").mkdir()
        (self.root / "cache" / cpu_object.WEIGHT[2]).write_bytes(b"verified fixture")
        with patch.object(cpu_object, "collect", return_value=dict(resources=rows, boot_sha256="a"*64)), patch.object(
                cloud_acceptance, "infer", side_effect=infer):
            report = l4_object.generate([1, 2], self.root, str(uuid.uuid4()), {})
        path = self.root / "result.zip"
        with zipfile.ZipFile(path, "x") as archive:
            archive.writestr("receipt.json", json.dumps(report))
            archive.write(self.root / l4_object.IMAGE, l4_object.IMAGE)
        self.assertEqual(l4_object.verify(path)["metrics"], report["metrics"])

    def test_failure_receipt(self):
        path = self.root / "out.zip"
        def fail(context):
            context["stage"] = "setup_dependencies"
            raise subprocess.CalledProcessError(19, ["secret-ticket"])
        with patch.dict(os.environ, STUDIO_OUTPUT=str(path)), patch.object(l4_object, "run", side_effect=fail):
            l4_object.main()
        self.assertNotIn(b"secret-ticket", path.read_bytes())
        with self.assertRaisesRegex(ValueError, "L4 failed: setup_dependencies / CalledProcessError / rc=19"):
            l4_object.verify(path)

    def test_bundle_starts_without_provider(self):
        script, ticket, out = [self.root / n for n in ("job.py", "input.ticket", "out.zip")]
        l4_object.bundle(script)
        ticket.write_text("private-marker")
        subprocess.run([sys.executable, "-B", str(script)], cwd=self.root,
                       env=dict(os.environ, STUDIO_INPUT=str(ticket), STUDIO_OUTPUT=str(out)), check=True)
        self.assertFalse(ticket.exists())
        with self.assertRaisesRegex(ValueError, "read_tickets / JSONDecodeError"):
            l4_object.verify(out)
