"""Offline contracts for fixed T4 recipes. Compute and telemetry are test doubles."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from make_fixture import triangle

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import campaign
import t4_triposr as tripo


class T4Campaign(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = self.root / "campaign.json"
        campaign.compute.save(self.ledger, dict(total="2", reserve=".4", baseline="10",
                              max_observed_debit="0", attempts=[]))
        self.scene = self.root / "fixture.blend"
        self.scene.write_bytes(b"offline fixture")
        self.model = triangle()
        self.metrics = dict(device="NVIDIA T4", torch="fixture", peak_allocated_bytes=100,
                            inference_seconds=1)

    def receipt(self, path, metrics, **extra):
        report = dict(recipe="t4-triposr", input_sha256=tripo.INPUT_SHA, models=tripo.MODEL_FILES,
                      revision="107cefdc244c39106fa830359024f6a2f1c78871", drive_mounted=False,
                      glb_sha256=tripo.asset_format.digest(self.model),
                      mesh=tripo.asset_format.inspect_glb(self.model), metrics=metrics, **extra)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("receipt.json", json.dumps(report))
            archive.writestr("model.glb", self.model)

    def invoke(self, args, compute):
        with patch.object(sys, "argv", ["campaign", "--state", str(self.root), *args]), patch.object(
                campaign, "sample", return_value=dict(balance="10", active=0, rate=0)), patch.object(
                campaign.subprocess, "run", side_effect=compute):
            return campaign.main()

    def test_tripo_validated_metrics_and_reservation(self):
        def complete(argv, **kwargs):
            spec = campaign.compute.parser().parse_args(argv[2:])
            self.assertEqual((spec.hardware, spec.budget_cu, spec.drive), ("T4", .2, False))
            with zipfile.ZipFile(spec.script) as bundle:
                helper = Path(tripo.__file__).with_name("public_cache.py")
                self.assertEqual(bundle.read(helper.name), helper.read_bytes())
            self.receipt(spec.output, self.metrics)
            return subprocess.CompletedProcess(argv, 0)
        with patch.object(tripo, "INPUT_SHA", campaign.compute.sha(self.scene)):
            rc = self.invoke(["run", "--recipe", "t4-triposr", "--tripo-input", str(self.scene),
                              "--batch-cap-cu", ".2"], complete)
        self.assertEqual(rc, 0)
        attempt, = json.loads(self.ledger.read_bytes())["attempts"]
        self.assertEqual(attempt["reserved_cu"], "0.2")
        self.assertEqual({k: attempt[k] for k in self.metrics}, self.metrics)

    def test_tripo_receipt_schema(self):
        path = self.root / "returned.zip"
        for update in ({"future_metric": 0}, {"torch": []}, {"inference_seconds": True}):
            with self.subTest(update=update):
                self.receipt(path, dict(self.metrics, **update))
                with self.assertRaises(ValueError):
                    tripo.verify(path)

    def test_tripo_stage_backends(self):
        path = self.root / "returned.zip"
        expected = dict(inference_device="cuda", mesh_backend="skimage.measure.marching_cubes/cpu",
                        mesh_seconds=0.2)
        self.receipt(path, self.metrics, backends=expected)
        self.assertEqual(tripo.verify(path)["backends"], expected)
        for changed in (dict(inference_device="cpu"), dict(mesh_backend="cuda"), dict(mesh_seconds=2)):
            self.receipt(path, self.metrics, backends=dict(expected, **changed))
            with self.assertRaisesRegex(ValueError, "backend receipt"):
                tripo.verify(path)

    def test_tripo_cache_receipt_uses_registered_names_and_finite_timing(self):
        path = self.root / "returned.zip"
        expected = {"hits": [item["path"] for item in tripo.MODEL_FILES], "restore_seconds": 0.24}
        self.receipt(path, self.metrics, model_cache=expected)
        self.assertEqual(tripo.verify(path)["model_cache"], expected)
        for update in ({"hits": ["private/file"]}, {"hits": expected["hits"] * 2},
                       {"restore_seconds": float("inf")}, {"restore_seconds": True}):
            with self.subTest(update=update):
                path.unlink()
                self.receipt(path, self.metrics, model_cache=dict(expected, **update))
                with self.assertRaisesRegex(ValueError, "model cache receipt"):
                    tripo.verify(path)

    def test_blender_interrupted_lease_resumes_same_scene_and_cap(self):
        specs = []
        def compute(argv, **kwargs):
            spec = campaign.compute.parser().parse_args(argv[2:])
            specs.append((spec.hardware, spec.budget_cu, spec.input.read_bytes(), spec.script.name, spec.cycles_backend))
            if len(specs) == 1:
                lease = self.root / "compute/job.json"
                lease.parent.mkdir(exist_ok=True)
                campaign.compute.save(lease, dict(campaign_attempt_id=kwargs["env"]["STUDIO_CAMPAIGN_ATTEMPT_ID"]))
                return subprocess.CompletedProcess(argv, 1)
            return subprocess.CompletedProcess(argv, 0)
        self.assertEqual(self.invoke(["run", "--recipe", "t4-blender-render", "--blend", str(self.scene),
                                      "--cycles-backend", "OPTIX", "--batch-cap-cu", ".3"], compute), 1)
        self.scene.write_bytes(b"later owner edit")
        self.assertEqual(self.invoke(["resume"], compute), 0)
        self.assertEqual(specs, [("T4", .3, b"offline fixture", "blender_render.py", "OPTIX")] * 2)

    def test_campaign_state_rejects_shared_permissions(self):
        self.ledger.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private campaign state file"):
            self.invoke(["status"], AssertionError)
        self.ledger.chmod(0o600)
        self.root.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private campaign state directory"):
            self.invoke(["status"], AssertionError)

    def test_blender_native_drive_is_bound_to_attempt(self):
        calls = []

        def compute(argv, **kwargs):
            args = campaign.compute.parser().parse_args(argv[2:])
            calls.append((args.drive, args.cycles_backend))
            if len(calls) == 1:
                lease = self.root / "compute/job.json"
                lease.parent.mkdir(exist_ok=True)
                campaign.compute.save(lease, dict(campaign_attempt_id=kwargs["env"]["STUDIO_CAMPAIGN_ATTEMPT_ID"]))
                return subprocess.CompletedProcess(argv, 1)
            return subprocess.CompletedProcess(argv, 0)

        self.assertEqual(self.invoke(["run", "--recipe", "t4-blender-render", "--native-drive",
                                      "--blend", str(self.scene), "--cycles-backend", "OPTIX",
                                      "--batch-cap-cu", ".3"], compute), 1)
        with self.assertRaisesRegex(ValueError, "resume requires explicit opt-in"):
            self.invoke(["resume"], AssertionError)
        self.assertEqual(self.invoke(["resume", "--native-drive"], compute), 0)
        self.assertEqual(calls, [(True, "OPTIX")] * 2)

    def test_blender_selected_vault_is_frozen_across_resume(self):
        import profiles

        registry = self.root.resolve() / "profiles"
        registry.mkdir(mode=0o700)
        state = profiles.blank()
        state["accounts"]["storage"] = dict(id="a" * 32, route="isolated")
        state["resources"]["moved"] = dict(id="b" * 32, account="storage",
                                           directory="Models/Blender 缓存", access="read")
        state["resources"]["later"] = dict(id="c" * 32, account="storage",
                                           directory="Another cache", access="read")
        state["selection"]["input"] = "moved"
        with profiles.directory_lock(registry) as fd:
            profiles.save(fd, state)
        calls = []

        def compute(argv, **kwargs):
            args = campaign.compute.parser().parse_args(argv[2:])
            calls.append(args.blender_drive_vault)
            if len(calls) == 1:
                lease = self.root / "compute/job.json"
                lease.parent.mkdir(exist_ok=True)
                campaign.compute.save(lease, dict(campaign_attempt_id=kwargs["env"]["STUDIO_CAMPAIGN_ATTEMPT_ID"]))
                return subprocess.CompletedProcess(argv, 1)
            return subprocess.CompletedProcess(argv, 0)

        opt = ["--resource-registry", str(registry)]
        run = ["run", "--recipe", "t4-blender-render", "--blend", str(self.scene), "--batch-cap-cu", ".3"]
        with self.assertRaisesRegex(ValueError, "requires native Drive"):
            self.invoke(run + opt, AssertionError)
        self.assertEqual(self.invoke(run + opt + ["--native-drive"], compute), 1)
        state["selection"]["input"] = "later"
        with profiles.directory_lock(registry) as fd:
            profiles.save(fd, state)
        with self.assertRaisesRegex(ValueError, "original resource selection"):
            self.invoke(["resume", "--native-drive", *opt], AssertionError)
        self.assertEqual(self.invoke(["resume", "--native-drive"], compute), 0)
        self.assertEqual(calls, ["Models/Blender 缓存"] * 2)
