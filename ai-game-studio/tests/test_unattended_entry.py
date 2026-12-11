import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import campaign
import cpu_object as obj
import transfer_worker as transfer
import verify_cpu_rebuild


class Entry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "campaign.json"
        self.state.touch(mode=0o600)
        self.state.write_text(json.dumps(dict(total="2", reserve=".4", baseline="10", max_observed_debit="0", attempts=[])))

    def test_default_gate(self):
        with patch.object(campaign, "sample", side_effect=AssertionError):
            for args in ([], ["--recipe", "cpu-restore"]):
                with patch.object(sys, "argv", ["campaign", "--state", str(self.root), "run", *args]):
                    with self.assertRaisesRegex(ValueError, "before allocation"):
                        campaign.main()
        self.assertFalse(json.loads(self.state.read_bytes())["attempts"])

    def test_transfer_policy(self):
        rows = [dict(size=size, sha256=digest, url="private") for _,size,digest in (obj.TOOLS,obj.WEIGHT)]
        cache = self.root / "cache"
        with patch.object(transfer, "download", side_effect=[
                transfer.Failure("interrupted"), "committed", "cache_hit", "committed", "cache_hit"]) as download:
            report = obj.collect(rows, cache, str(uuid.uuid4()), {})
            self.assertEqual([call.args[1] for call in download.call_args_list], [cache]*5)
            self.assertEqual(len(report["resources"]), 2)
        with patch.object(transfer, "download", side_effect=transfer.Failure("refresh_url")) as download:
            with self.assertRaises(transfer.Failure):
                obj.collect(rows, cache, str(uuid.uuid4()), {})
            download.assert_called_once()
        self.assertTrue(cache.is_dir())

    def test_rebuild_verifier(self):
        ledger = json.loads(self.state.read_bytes())
        receipts = self.root / "compute/terminated"
        receipts.mkdir(parents=True)
        ids = [uuid.uuid4().hex, uuid.uuid4().hex]
        rows = [dict(source=source, bytes=size, actual_sha256=digest, first="committed",
                     second="cache_hit", elapsed_s=3, disk_free_before=size*2, disk_free_after=size)
                for source, size, digest in (obj.TOOLS, obj.WEIGHT)]
        for rid in ids:
            boot = (rid * 2)
            ledger["attempts"].append(dict(id=rid, state="released", exit_code=0, recipe="cpu-object-restore",
                                           weight=True, boot_sha256=boot, after=dict(active=0, rate=0)))
            (receipts / (rid+".json")).write_text(json.dumps(dict(confirmed_stop=True, hardware="cpu", attempt_id=rid)))
            with zipfile.ZipFile(self.root/(rid+"-cpu-object-restore.zip"), "x") as arc:
                arc.writestr("receipt.json", json.dumps(dict(recipe="cpu-object-restore", hardware="cpu",
                             drive_mounted=False, boot_sha256=boot, resources=rows)))
        self.state.write_text(json.dumps(ledger))
        self.assertTrue(verify_cpu_rebuild.verify(self.root)["both_restored_weight"])
        ledger["attempts"][-1] = ledger["attempts"][0]
        self.state.write_text(json.dumps(ledger))
        with self.assertRaisesRegex(ValueError, "distinct boot"):
            verify_cpu_rebuild.verify(self.root)

    def test_worker_failure_receipt(self):
        archive = self.root / "job.pyz"
        obj.bundle(archive)
        ticket = self.root / "input.ticket"
        ticket.write_text("private-marker")
        ticket.chmod(0o600)
        out = self.root / "out.zip"
        proc = subprocess.run([sys.executable, "-B", str(archive)], cwd=self.root,
                              env={"STUDIO_INPUT":str(ticket), "STUDIO_OUTPUT":str(out)},
                              capture_output=True)
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(ticket.exists())
        self.assertNotIn(b"private-marker", proc.stdout + proc.stderr + out.read_bytes())
        with self.assertRaisesRegex(ValueError, "worker / read_tickets / JSONDecodeError"):
            obj.verify(out, False)

    def test_scoped_dispatch(self):
        records = [dict(url="secret-marker", size=obj.TOOLS[1], sha256=obj.TOOLS[2])]
        def invoke(argv, **kwargs):
            self.assertNotIn("--drive", argv)
            self.assertEqual(argv[argv.index("--timeout")+1], "900")
            self.assertEqual(argv[argv.index("--budget-cu")+1], "0.40")
            self.assertNotIn("secret-marker", str(argv))
            ticket = Path(argv[argv.index("--input")+1])
            self.assertEqual(ticket.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(ticket.read_bytes()), records)
            return subprocess.CompletedProcess(argv, 1)
        with patch.object(sys, "argv", ["campaign", "--state", str(self.root), "run", "--recipe",
                "cpu-object-restore", "--tools-url-file", "fixture"]), patch.object(obj, "tickets", return_value=records), patch.object(
                campaign, "sample", return_value=dict(balance="10", rate=0, active=0)), patch.object(
                campaign.subprocess, "run", side_effect=invoke):
            self.assertEqual(campaign.main(), 1)
        self.assertFalse(list(self.root.glob(".object-upload-*")))
        self.assertNotIn("secret-marker", self.state.read_text())


if __name__ == "__main__":
    unittest.main()
