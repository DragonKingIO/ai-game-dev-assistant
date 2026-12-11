"""The campaign can recover its exact workspace lease without allocating a replacement."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import campaign
import compute
import multi_meter


class WorkspaceResume(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.state.chmod(0o700)
        subject = "a" * 64
        self.subject = subject
        self.runtime = self.state / "compute"
        self.runtime.mkdir(mode=0o700)
        attempt = {
            "id": "b" * 32,
            "state": "reserved",
            "recipe": "workspace",
            "compute_subject": subject,
            "arguments": [],
            "hold": "5.00",
            "reserved_cu": "5.00",
            "batch_cap_cu": "5.00",
            "workspace_hardware": "L4",
            "workspace_minutes": None,
            "native_drive": True,
            "before": {"balance": "191.17", "epoch": 1},
            "prior_debit": "0",
        }
        self.ledger = {
            "total": "5.00",
            "reserve": "1.10",
            "attempts": [attempt],
            "multi_meter": {
                "version": 1,
                "legacy_count": 0,
                "origin": subject,
                "accounts": {subject: {"baseline": "191.17", "last_balance": "191.17",
                                       "max_observed_debit": "0"}},
            },
        }
        compute.save(self.state / "campaign.json", self.ledger)
        compute.save(self.runtime / "job.json", {
            "campaign_attempt_id": attempt["id"],
            "workspace": True,
            "phase": "release_pending",
            "hardware": "L4",
        })

    def test_resume_preserves_id_cap_hardware_and_drive(self):
        meter = SimpleNamespace(
            account=self.subject,
            origin=self.subject,
            invoke=self.invoke,
            check=lambda directory: None,
            usage=lambda directory: {"verified_subject_key": self.subject, "balance": "191.17",
                                     "epoch": 100, "active": 1, "rate": 3.0},
        )
        self.invocations = []
        args = SimpleNamespace(action="resume", account=None, native_drive=True,
                               forwarded=[], tools_file=None,
                               weight_file=None, recipe=None, blend=None, cycles_backend=None,
                               tripo_input=None, trellis_fixture=None, retry_attempt=None,
                               scene_ticket=None, scene_pin=None, resource_registry=None,
                               godot_vulkan_input=None, blender_drive_vault=None,
                               diagnostic_trellis=None, recover_stop=None,
                               allocation_attempts=1, hardware_candidate=[], resume_ticket=False,
                               chunked_download=False, blender_evidence=False)
        campaign.execute(self.state, args, meter=meter)
        self.assertEqual(len(self.invocations), 1)
        command, environment = self.invocations[0]
        self.assertEqual(command[1:4], [str(Path(compute.__file__).resolve()), "workspace", "--hardware"])
        self.assertEqual(command[4:7], ["L4", "--timeout", str(compute.estimate_workspace_seconds("L4", 5.0, None))])
        self.assertEqual(command[7:], ["--drive", "--budget-cu", "5.00"])
        self.assertEqual(environment["STUDIO_CAMPAIGN_ATTEMPT_ID"], "b" * 32)
        saved = json.loads((self.state / "campaign.json").read_text())["attempts"][0]
        self.assertEqual(saved["id"], "b" * 32)
        self.assertEqual(saved["hold"], "5.00")

    def invoke(self, command, *, check, env):
        self.invocations.append((command, env))
        return SimpleNamespace(returncode=1)

    def test_recovery_rejects_changed_hardware_or_retention(self):
        self.assertEqual(compute.estimate_workspace_seconds("L4", 5.0, None), 5925)
        meter = SimpleNamespace(account=self.subject, origin=self.subject, check=lambda directory: None,
                                usage=lambda directory: {"verified_subject_key": self.subject,
                                                         "balance": "191.17", "epoch": 100,
                                                         "active": 1, "rate": 3.0})
        for hardware, minutes in (("T4", None), ("L4", 30)):
            with self.subTest(hardware=hardware, minutes=minutes), self.assertRaisesRegex(
                    ValueError, "original hardware and retention"):
                campaign.execute(self.state, SimpleNamespace(
                    action="resume", account=None, native_drive=True, hardware=hardware, minutes=minutes,
                    forwarded=[], tools_file=None, weight_file=None, recipe=None, blend=None,
                    cycles_backend=None, tripo_input=None, trellis_fixture=None, retry_attempt=None,
                    scene_ticket=None, scene_pin=None, resource_registry=None, godot_vulkan_input=None,
                    blender_drive_vault=None, diagnostic_trellis=None), meter=meter)


if __name__ == "__main__":
    unittest.main()
