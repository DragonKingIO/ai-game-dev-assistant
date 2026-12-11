"""Shared service acceptance. All provider calls use test doubles."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import job_service as svc
import campaign_binding
import profiles

FIXTURE_SHA = "1acc4dd88c3fbbde803aaf33fcc651fc0459ab00d2b4437bd6dec43f63897479"


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "jobs"
        env = patch.dict(os.environ, STUDIO_JOB_STATE=str(self.state), STUDIO_COLAB_CLI="/nonexistent")
        env.start()
        self.addCleanup(env.stop)
        self.state = self.state.resolve()
        self.registry = self.state.parent / "settings"
        self.registry.mkdir(mode=0o700)
        self.subject = svc.multi_meter.subject_key("https://accounts.google.com", "fixture-origin")
        self.registration = dict(id="1"*32, route="official")
        registry = profiles.blank()
        registry["accounts"]["owner"] = self.registration
        registry["selection"]["compute"] = "owner"
        with profiles.directory_lock(self.registry) as fd:
            profiles.save(fd, registry)
            for name in ("campaign-origin.sha256", "subject-" + self.registration["id"]):
                svc.account_read.check_pin(fd, name, self.subject, True)
        for stub in (patch.object(campaign_binding, "paths", return_value=(self.state,self.registry,Path(sys.executable))),
                     patch.object(svc.account_read, "read_provider", return_value=dict(
                         issuer="https://accounts.google.com", sub="fixture-origin"))):
            stub.start()
            self.addCleanup(stub.stop)

    def adopt(self, ledger):
        from types import SimpleNamespace
        return svc.multi_meter.observe(ledger, SimpleNamespace(account=self.subject,origin=self.subject),
                    dict(iss="https://accounts.google.com",sub="fixture-origin",balance="100",rate=0,active=0,epoch=1))

    def worker_snapshot(self, folder, campaign, profile):
        ledger = svc.read_json(campaign / "campaign.json")
        svc.compute.save(folder / "compute-account.json", svc.selected_account(self.state, campaign, ledger, svc.read_json(folder / "authorization.json")))
        preset = self.state / "profiles" / profile
        svc.studio.publish(folder / "profile.json", (preset/"profile.json").read_bytes())
        return {"profile":profile}


    def invoke(self, name, **args):
        result = svc.call(name, args)
        self.assertTrue(result["ok"], result)
        return result

    def finish(self, job_id):
        for _ in range(200):
            result = self.invoke("job_status", job_id=job_id)
            if result["status"] not in svc.LIVE:
                return result["status"]
            time.sleep(.025)
        self.fail("Job remained active")

    def completed(self, operation, **args):
        jid = self.invoke("job_submit", operation=operation, **args)["job_id"]
        self.assertEqual(self.finish(jid), "succeeded")
        return self.invoke("job_result", job_id=jid)

    def test_fixture_backup_restore_across_processes(self):
        raw = subprocess.check_output([sys.executable, "-B", str(SCRIPTS / "studio.py"),
                                      "call", "job_submit", '{"operation":"fixture"}'])
        jid = json.loads(raw)["job_id"]
        self.assertEqual(self.finish(jid), "succeeded")
        result = self.invoke("job_result", job_id=jid)
        self.assertEqual(result["sha256"], FIXTURE_SHA)
        self.assertTrue(result["report"]["roundtrip"])
        inspection = self.completed("inspect", source_job_id=jid)
        self.assertEqual(inspection["report"]["asset"]["triangles"], 1)
        archive = self.completed("backup", source_job_id=jid)
        restored = self.completed("restore", source_job_id=archive["job_id"])
        data = base64.b64decode(restored["data_base64"], validate=True)
        self.assertEqual(restored["data_base64"], result["data_base64"])
        self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (528, FIXTURE_SHA))
        events = self.invoke("job_logs", job_id=jid)["logs"]
        self.assertEqual([e["status"] for e in events], ["queued", "running", "succeeded"])
        self.assertEqual(self.invoke("job_cancel", job_id=jid)["status"], "succeeded")
        for path in self.state.rglob("*"):
            self.assertFalse(path.stat().st_mode & 0o077)

    def test_no_grant_no_launch_or_path_input(self):
        with patch.object(subprocess, "Popen", side_effect=AssertionError):
            for bad in ({"operation": "cloud", "profile": "demo"}, {"operation": "cloud", "profile": "../demo"},
                        {"operation": "fixture", "input": "/etc/passwd"}, {"operation": "release"},
                        {"operation": "backup", "source_job_id": "../etc/passwd"},
                        {"operation": "cloud", "profile": "demo", "budget_cu": 5}):
                self.assertFalse(svc.call("job_submit", bad)["ok"])
        self.assertEqual(self.invoke("estimate", operation="cloud", profile="demo")["authorized_cu"], 0)
        self.assertEqual(self.invoke("estimate", operation="fixture")["estimated_cu"], 0)
        self.assertFalse(svc.call("job_result", {"job_id": "a"*32, "offset": True})["ok"])

    def test_read_tools(self):
        tools = svc.tools_list()
        self.assertEqual(len(tools), len({t["name"] for t in tools}))
        for t in tools:
            self.assertFalse(t["inputSchema"]["additionalProperties"])
        self.assertIn("fixture", self.invoke("capabilities")["operations"])
        self.assertFalse(self.invoke("plan", task="asset-check")["allocated"])
        with patch.object(svc.account_read, "run", return_value=dict(
                balance_cu=7, rate_cu_per_hour=0, active_assignments=0, alias="private-name")) as reader:
            result = self.invoke("balance")
            self.assertEqual(result, dict(ok=True, balance_cu=7, rate_cu_per_hour=0, active_assignments=0,
                                          campaign_budget=dict(status="unbound", remaining_cu=0),
                                          compute_units_requested=0))
            self.assertEqual(reader.call_args.args[0].alias, "owner")

    def test_balance_reports_shared_budget_independently_of_provider_credit(self):
        campaign = self.state.parent / "formal"
        campaign.mkdir(mode=0o700)
        ledger = dict(total="3", reserve="1.1", baseline="100", max_observed_debit="0",
                      attempts=[dict(id="a" * 32, prior_debit="0", hold="1.9")])
        self.adopt(ledger)
        ledger_path = campaign / "campaign.json"
        svc.compute.save(ledger_path, ledger)
        svc.bind(svc.root(), campaign)
        before = ledger_path.read_bytes()
        with patch.object(svc.account_read, "run", return_value=dict(
                balance_cu=100, rate_cu_per_hour=0, active_assignments=0)):
            result = self.invoke("balance")
            self.assertEqual(result["balance_cu"], 100)
            self.assertEqual(result["campaign_budget"], dict(
                status="bound", total_cu=3, protected_reserve_cu=1.1, remaining_cu=0, lease_present=False))
            self.assertEqual(self.invoke("estimate", operation="cloud", profile="ungranted")["authorized_cu"], 0)
            self.assertEqual(ledger_path.read_bytes(), before)
            ledger_path.chmod(0o644)
            self.assertFalse(svc.call("balance", {})["ok"])

    def test_interruption_and_permissions(self):
        folder = svc.root() / ("a" * 32)
        folder.mkdir(mode=0o700)
        path = folder / "state.json"
        svc.compute.save(path, dict(job_id=folder.name, operation="fixture", status="running", logs=[]))
        self.assertEqual(self.finish(folder.name), "interrupted")
        path.chmod(0o644)
        self.assertFalse(svc.call("job_status", {"job_id": folder.name})["ok"])
        path.unlink()
        path.symlink_to("/etc/passwd")
        self.assertFalse(svc.call("job_logs", {"job_id": folder.name})["ok"])
        self.state.chmod(0o755)
        self.assertFalse(svc.call("job_submit", {"operation": "fixture"})["ok"])

    def test_paging(self):
        folder = svc.root() / ("e" * 32)
        folder.mkdir(mode=0o700)
        data = bytes(range(256)) * 5059
        svc.studio.publish(folder / "acceptance.zip", data)
        svc.compute.save(folder / "state.json", dict(job_id=folder.name, operation="cloud", status="succeeded",
                                                    logs=[], report={}))
        args = dict(job_id=folder.name)
        chunks = []
        while True:
            result = self.invoke("job_result", **args)
            chunk = base64.b64decode(result["data_base64"], validate=True)
            self.assertLessEqual(len(chunk), svc.PAGE)
            self.assertEqual(len(chunk), result["chunk_bytes"])
            chunks.append(chunk)
            if result["next_offset"] is None:
                break
            args["offset"] = result["next_offset"]
        self.assertEqual(b"".join(chunks), data)
        self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
        for offset in (-1, 3, svc.PAGE * 100):
            self.assertFalse(svc.call("job_result", dict(job_id=folder.name, offset=offset))["ok"])

    def test_result_metadata_lists_sealed_artifacts_without_reading_payload(self):
        folder = svc.root() / ("e" * 32)
        folder.mkdir(mode=0o700)
        data = b"test archive"
        digest = hashlib.sha256(data).hexdigest()
        artifact = folder / "acceptance.zip"
        svc.studio.publish(artifact, data)
        files = {"front.png": {"bytes": 500, "sha256": "a" * 64}}
        job = dict(job_id=folder.name, operation="cloud", status="succeeded", logs=[],
                   report={"artifacts": files}, metadata={"bytes": len(data), "sha256": digest})
        svc.compute.save(folder / "state.json", job)
        open_file = Path.open

        def forbid_payload(path, *args, **kwargs):
            self.assertNotEqual(path, artifact)
            return open_file(path, *args, **kwargs)

        with patch.object(Path, "open", forbid_payload):
            summary = self.invoke("job_result", job_id=folder.name, metadata_only=True)
        self.assertEqual(summary, dict(ok=True, job_id=folder.name, status="succeeded", operation="cloud",
                                       filename="acceptance.zip", bytes=len(data), sha256=digest,
                                       page_size_bytes=svc.PAGE, artifacts=files))
        downloaded = self.invoke("job_result", job_id=folder.name, metadata_only=False)
        self.assertEqual(base64.b64decode(downloaded["data_base64"]), data)
        for args in ({"metadata_only": "true"}, {"metadata_only": 1},
                     {"metadata_only": True, "offset": 0}, {"metadata_only": True, "preview": "png"}):
            with self.subTest(args=args):
                self.assertFalse(svc.call("job_result", {"job_id": folder.name, **args})["ok"])

    def test_concurrent_reservations_and_cancel(self):
        # Hold worker startup at its first state transition, as during a slow import.
        real_popen = subprocess.Popen
        readers = []
        def launch(args, **kwargs):
            rd, wr = os.pipe()
            readers.append(wr)
            kwargs["pass_fds"] += (rd,)
            proc = real_popen([args[0], "-c", "import os,sys; os.read(int(sys.argv[1]),1);"
                               "os.execv(sys.executable,sys.argv[2:])", str(rd), *args], **kwargs)
            os.close(rd)
            return proc
        with patch.object(subprocess, "Popen", side_effect=launch):
            with ThreadPoolExecutor(6) as pool:
                results = list(pool.map(lambda _: svc.call("job_submit", {"operation":"fixture"}), range(6)))
        ids = [r["job_id"] for r in results if r["ok"]]
        try:
            self.assertEqual(len(ids), svc.MAX_ACTIVE)
            for jid in ids:
                self.assertEqual(self.invoke("job_cancel", job_id=jid)["status"], "cancelling")
        finally:
            for fd in readers:
                os.close(fd)
        for jid in ids:
            self.assertEqual(self.finish(jid), "cancelled")

    def test_owner_import(self):
        from make_fixture import triangle
        path = self.state.parent / "triangle.glb"
        path.write_bytes(triangle())
        cmd = [sys.executable, "-B", str(SCRIPTS / "job_service.py"), "owner-import", str(path)]
        result = json.loads(subprocess.check_output(cmd))
        self.assertEqual(result["sha256"], FIXTURE_SHA)
        path.write_bytes(b"invalid")
        self.assertFalse(svc.import_asset(path)["ok"])
        self.assertEqual(self.completed("inspect", source_job_id=result["job_id"])["report"]["sha256"], FIXTURE_SHA)
        backup = self.completed("backup", source_job_id=result["job_id"])
        self.assertEqual(self.completed("restore", source_job_id=backup["job_id"])["sha256"], FIXTURE_SHA)
        link = path.with_suffix(".link")
        link.symlink_to(path)
        self.assertFalse(svc.import_asset(link)["ok"])
        fifo = path.with_suffix(".fifo")
        os.mkfifo(fifo)
        self.assertFalse(svc.import_asset(fifo)["ok"])
        with path.open("wb") as f:
            f.truncate(svc.asset_format.LIMIT + 1)
        self.assertFalse(svc.import_asset(path)["ok"])
        self.assertFalse(svc.call("owner-import", {"path": str(path)})["ok"])

    def test_cloud_cancel_targets_only_its_compute_lease(self):
        directory = svc.root()
        folder = directory / ("a" * 32)
        folder.mkdir(mode=0o700)
        campaign = self.state.parent.resolve() / "formal"
        campaign.mkdir(mode=0o700)
        svc.compute.save(campaign / "campaign.json", dict(total="5", reserve="1", baseline="100", attempts=[], max_observed_debit="0"))
        svc.bind(directory, campaign)
        runtime = campaign / "compute"
        runtime.mkdir(mode=0o700)
        svc.compute.save(folder / "state.json", {"status":"running"})
        preset = directory / "profiles" / "one"
        preset.mkdir(mode=0o700,parents=True)
        preset.parent.chmod(0o700)
        svc.compute.save(preset/"profile.json",{})
        svc.compute.save(folder / "authorization.json", {"timeout":20, "native_drive": True,
                                     "profile_sha256":svc.compute.sha(preset/"profile.json")})
        job = self.worker_snapshot(folder,campaign,"one")
        run_name = "studio-" + "c" * 32
        marker = runtime / (run_name + ".cancel")
        attempt = "d" * 32

        def launch(argv, **kwargs):
            self.assertEqual(Path(argv[2]), SCRIPTS / "campaign.py")
            self.assertEqual(argv[3:8], ["--state", str(campaign), "run", "--native-drive", "--"])
            svc.compute.save(folder / "state.json", {"status":"cancelling"})
            ledger = svc.read_json(campaign / "campaign.json")
            self.assertEqual(kwargs["env"]["STUDIO_EXPECTED_CAMPAIGN_MODE"], "legacy")
            self.assertNotIn("STUDIO_EXPECTED_COMPUTE_SUBJECT", kwargs["env"])
            ledger["attempts"].append(dict(id=attempt,mcp_job_id=folder.name,
                                           hold="1",prior_debit="0",arguments=argv[10:]))
            svc.compute.save(campaign / "campaign.json", ledger)
            svc.compute.save(runtime / "job.json", {"name":run_name, "campaign_attempt_id":"unrelated"})
            return proc

        def advance(_):
            stages.append(marker.exists())
            if len(stages) == 1:
                svc.compute.save(runtime / "job.json", {"name":run_name, "campaign_attempt_id":attempt})
            else:
                (runtime / "job.json").unlink()

        from unittest.mock import Mock
        proc = Mock(returncode=1)
        proc.poll.side_effect = [None, None, 1]
        stages = []
        with patch.object(subprocess, "Popen", side_effect=launch), patch.object(time, "sleep", side_effect=advance):
            svc.cloud(folder, job, 42)
        self.assertEqual(stages, [False, True])

    def test_approved_batch_cap_survives_job_worker_dispatch(self):
        from unittest.mock import Mock
        directory = svc.root()
        campaign = self.state.parent.resolve() / "formal"
        campaign.mkdir(mode=0o700)
        svc.compute.save(campaign / "campaign.json", dict(total="5", reserve="1.1", baseline="100",
                                                          attempts=[], max_observed_debit="0.11"))
        svc.bind(directory, campaign)
        preset = directory / "profiles" / "test"
        preset.parent.mkdir(mode=0o700)
        preset.mkdir(mode=0o700)
        svc.compute.save(preset / "profile.json", {})
        settings = dict(timeout=60, native_drive=True, batch_cap_cu="0.50", profile_sha256=svc.compute.sha(preset / "profile.json"))
        auth = preset / "authorization.json"
        for value in (None, False, 1, "true"):
            grant = settings.copy()
            if value is None:
                del grant["native_drive"]
            else:
                grant["native_drive"] = value
            svc.compute.save(auth, grant)
            original = auth.read_bytes()
            with patch.object(subprocess, "Popen") as launch:
                self.assertFalse(svc.call("job_submit", {"operation":"cloud", "profile":"test"})["ok"])
                launch.assert_not_called()
            self.assertEqual(self.invoke("estimate", operation="cloud", profile="test")["authorized_cu"], 0)
            self.assertEqual(auth.read_bytes(), original)
        ledger = svc.read_json(campaign / "campaign.json")
        self.adopt(ledger)
        svc.compute.save(campaign / "campaign.json", ledger)
        settings.update(account="owner", registration=self.registration["id"], compute_subject=self.subject)
        svc.compute.save(preset / "authorization.json", settings)
        self.assertEqual(self.invoke("estimate", operation="cloud", profile="test")["authorized_cu"], 0.5)
        folder = directory / ("a" * 32)
        folder.mkdir(mode=0o700)
        svc.compute.save(folder / "authorization.json", settings)
        svc.compute.save(folder / "state.json", {"status": "running"})
        job = self.worker_snapshot(folder,campaign,"test")
        with patch.object(subprocess, "Popen", return_value=Mock(returncode=1)) as launch:
            with self.assertRaisesRegex(svc.Rejected, "Campaign failed"):
                svc.cloud(folder, job, 42)
        argv = launch.call_args.args[0]
        self.assertEqual(argv[5:12], ["--account","owner","run", "--native-drive", "--batch-cap-cu", "0.50", "--"])
        self.assertEqual(launch.call_args.kwargs["env"]["STUDIO_EXPECTED_COMPUTE_SUBJECT"],self.subject)
        self.assertEqual(launch.call_args.kwargs["env"]["STUDIO_EXPECTED_REGISTRATION"],self.registration["id"])

    def test_public_recipes_share_campaign_and_return_only_their_receipt(self):
        from unittest.mock import Mock
        import transfer_worker
        import t4_triposr
        import l4_trellis
        import t4_godot_vulkan
        directory = svc.root()
        campaign = self.state.parent.resolve() / "formal"
        campaign.mkdir(mode=0o700)
        ledger = dict(total="5", reserve="1", baseline="100", max_observed_debit="0", attempts=[])
        svc.compute.save(campaign / "campaign.json", ledger)
        svc.bind(directory, campaign)
        profiles = directory / "profiles"
        profiles.mkdir(mode=0o700)
        for recipe in sorted(svc.PUBLIC_INPUTS, key=lambda item: item != "t4-triposr"):
            filename, flag = svc.PUBLIC_INPUTS[recipe]
            with self.subTest(recipe=recipe):
                routed = recipe != "t4-triposr"
                if routed and "multi_meter" not in ledger:
                    self.adopt(ledger)
                    svc.compute.save(campaign / "campaign.json", ledger)
                preset = profiles / recipe
                preset.mkdir(mode=0o700)
                data = (b"fixture" if recipe in ("t4-triposr", "l4-trellis", "t4-godot-vulkan") else
                        f"https://{transfer_worker.MODEL_HOST}/fixed?Expires={int(time.time())+600}&Signature=test&Key-Pair-Id=test".encode())
                digest = hashlib.sha256(data).hexdigest()
                svc.studio.publish(preset / filename, data)
                svc.compute.save(preset / "profile.json", dict(recipe=recipe, input_sha256=digest))
                settings = dict(timeout=1800, batch_cap_cu=".25", action="retry-blocked",
                                profile_sha256=svc.compute.sha(preset / "profile.json"))
                retry_attempt = "c" * 32 if recipe in ("l4-trellis", "l4-object-infer", "t4-object-infer") else None
                retry_args = []
                if retry_attempt:
                    settings["retry_attempt"] = retry_attempt
                    retry_args = ["--retry-attempt", retry_attempt]
                if routed:
                    settings.update(account="owner", registration=self.registration["id"], compute_subject=self.subject)
                svc.compute.save(preset / "authorization.json", settings)
                with patch.object(t4_triposr, "INPUT_SHA", digest), \
                     patch.object(l4_trellis, "INPUT_SHA", digest), \
                     patch.object(l4_trellis, "FIXTURE_BYTES", len(data)), \
                     patch.object(t4_godot_vulkan, "input_ok", lambda path: path.read_bytes() == b"fixture"), \
                     patch.object(subprocess, "Popen") as worker:
                    self.assertEqual(self.invoke("estimate", operation="cloud", profile=recipe)["authorized_cu"], .25)
                    job = self.invoke("job_submit", operation="cloud", profile=recipe)
                    worker.assert_called_once()
                    folder = directory / job["job_id"]
                    self.assertFalse((preset / "authorization.json").exists())
                    def launch(argv, **kwargs):
                        routing = ["--account", "owner"] if routed else []
                        self.assertEqual(argv[3:], ["--state", str(campaign), *routing, "retry-blocked", "--recipe",
                                         recipe, "--batch-cap-cu", ".25", *retry_args, flag, str(folder / filename)])
                        self.assertEqual(kwargs["env"]["STUDIO_MCP_JOB_ID"], folder.name)
                        row = dict(id=svc.uuid.uuid4().hex, recipe=recipe, exit_code=0, mcp_job_id=folder.name, hold="0", prior_debit="0")
                        if routed:
                            row["compute_subject"] = self.subject
                        if retry_attempt:
                            row["retry_of"] = retry_attempt
                        ledger["attempts"].extend([row, dict(row, id="b"*32, mcp_job_id="other-job")])
                        svc.compute.save(campaign / "campaign.json", ledger)
                        svc.studio.publish(campaign / (row["id"] + "-" + recipe + ".zip"), b"test receipt")
                        return Mock(returncode=0)
                    with patch.object(subprocess, "Popen", side_effect=launch):
                        self.assertEqual(svc.cloud(folder, svc.read_json(folder / "state.json"), 42)["recipe"], recipe)
                    self.assertEqual((folder / "acceptance.zip").read_bytes(), b"test receipt")

    def test_retry_attempt_restricted_to_owner_granted_fixed_gpu_recipe(self):
        attempt = "a" * 32
        with self.assertRaises(svc.Rejected):
            svc.validate("job_submit", {"operation": "cloud", "profile": "trellis", "retry_attempt": attempt})
        for recipe, action, original, other in (
                ("cpu-godot", "retry-blocked", attempt, {}),
                ("l4-trellis", "run", attempt, {}),
                ("l4-trellis", "retry-blocked", "../other", {}),
                ("l4-trellis", "retry-blocked", attempt, {"native_drive": True})):
            with self.subTest(recipe=recipe, action=action, original=original, other=other):
                with self.assertRaisesRegex(svc.Rejected, "Invalid owner retry attempt"):
                    svc.retry_options({"recipe": recipe}, dict(action=action, retry_attempt=original, **other))

    def test_cpu_godot_fixed_profile_dispatch_and_receipt(self):
        self.check_fixed_cpu_recipe("cpu-godot")

    def test_cpu_godot_native_fixed_profile_dispatch_and_receipt(self):
        self.check_fixed_cpu_recipe("cpu-godot-native")

    def test_cpu_kokoro_fixed_profile_dispatch_and_receipt(self):
        self.check_fixed_cpu_recipe("cpu-kokoro")

    def test_cpu_h5_fixed_profile_dispatch_and_receipt(self):
        self.check_fixed_cpu_recipe("cpu-h5")

    def test_t4_h5_fixed_profile_dispatch_and_receipt(self):
        self.check_fixed_cpu_recipe("t4-h5", hardware="T4")

    def check_fixed_cpu_recipe(self, recipe, hardware="cpu"):
        from unittest.mock import Mock
        directory = svc.root()
        campaign = self.state.parent / "campaign"
        campaign.mkdir(mode=0o700)
        ledger = dict(total="3", reserve="1", baseline="100", max_observed_debit="0", attempts=[])
        self.adopt(ledger)
        svc.compute.save(campaign / "campaign.json", ledger)
        svc.bind(directory, campaign)
        preset = directory / "profiles" / recipe
        preset.parent.mkdir(mode=0o700)
        preset.mkdir(mode=0o700)
        args = dict(operation="cloud", profile=recipe)
        spec = {"recipe": recipe}
        approval = dict(timeout=600, batch_cap_cu=".25", account="owner",
                        registration=self.registration["id"], compute_subject=self.subject)
        auth = preset / "authorization.json"

        def approve(profile, settings):
            svc.compute.save(preset / "profile.json", profile)
            svc.compute.save(auth, dict(settings, profile_sha256=svc.compute.sha(preset / "profile.json")))

        self.assertIn(recipe, self.invoke("capabilities")["public_campaign_recipes"])
        with patch.object(subprocess, "Popen") as worker:
            for profile, settings in (
                (dict(spec, input_sha256="0" * 64), approval),
                (dict(spec, script="custom"), approval),
                (dict(spec, text="custom"), approval),
                (dict(spec, voice="custom"), approval),
                (spec, dict(approval, timeout=599)),
                (spec, {k: v for k, v in approval.items() if k != "batch_cap_cu"}),
                (spec, dict(approval, batch_cap_cu=0)),
                (spec, dict(approval, native_drive=True)),
                (spec, dict(approval, compute_subject="f" * 64)),
            ):
                with self.subTest(profile=profile, fields=settings):
                    approve(profile, settings)
                    self.assertFalse(svc.call("job_submit", args)["ok"])
                    self.assertTrue(auth.exists())
            worker.assert_not_called()
            approve(spec, approval)
            estimate = self.invoke("estimate", **args)
            self.assertEqual(estimate["authorized_cu"], .25)
            self.assertEqual(estimate["planning_floor_cu"], svc.compute.FLOOR[hardware] * (600 + svc.compute.RESERVE) / 3600)
            folder = directory / self.invoke("job_submit", **args)["job_id"]
            worker.assert_called_once()
        self.assertFalse(auth.exists())
        self.assertEqual(self.invoke("estimate", **args)["authorized_cu"], 0)
        job = svc.read_json(folder / "state.json")
        attempt_id = "d" * 32

        def launch(argv, **kwargs):
            self.assertEqual(argv[3:], ["--state", str(campaign), "--account", "owner", "run",
                                        "--recipe", recipe, "--batch-cap-cu", ".25"])
            env = kwargs["env"]
            diagnostics = kwargs["stdout"]
            self.assertEqual(stat.S_IMODE(os.fstat(diagnostics.fileno()).st_mode), 0o600)
            self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
            diagnostics.write(b"owner diagnostic only\n")
            self.assertEqual(env["STUDIO_EXPECTED_COMPUTE_SUBJECT"], self.subject)
            self.assertEqual(env["STUDIO_EXPECTED_REGISTRATION"], self.registration["id"])
            ledger["attempts"].append(dict(id=attempt_id, recipe=recipe, compute_subject=self.subject,
                                           mcp_job_id=env["STUDIO_MCP_JOB_ID"], hold=".25", prior_debit="0", exit_code=0))
            svc.compute.save(campaign / "campaign.json", ledger)
            svc.studio.publish(campaign / (f"{attempt_id}-{recipe}.zip"), b"fixture receipt")
            return Mock(returncode=0)

        with patch.object(subprocess, "Popen", side_effect=launch) as campaign_process:
            svc.compute.save(folder / "state.json", dict(job, status="cancelling"))
            self.assertEqual(svc.cloud(folder, job, 42), {})
            campaign_process.assert_not_called()
            svc.compute.save(folder / "state.json", job)
            self.assertEqual(svc.cloud(folder, job, 42), dict(attempt_id=attempt_id, recipe=recipe))
        self.assertEqual((folder / "acceptance.zip").read_bytes(), b"fixture receipt")

    def test_owner_approved_secondary_account_and_launch_rechecks(self):
        from types import SimpleNamespace
        directory = svc.root()
        campaign = self.state.parent / "formal"
        campaign.mkdir(mode=0o700)
        ledger = dict(total="3", reserve="1", baseline="100", max_observed_debit="0",
                      attempts=[dict(id="a" * 32, prior_debit="0", hold=".3", mcp_job_id="historical")])
        svc.compute.save(campaign / "campaign.json", ledger)
        svc.bind(directory, campaign)
        rid = "2" * 32
        raw = "fixture-secondary"
        key = svc.multi_meter.subject_key("https://accounts.google.com", raw)
        with profiles.directory_lock(self.registry) as fd:
            registry = profiles.load(fd)
            registry["accounts"]["other"] = dict(id=rid, route="isolated")
            profiles.save(fd, registry)  # The default remains owner.
            svc.account_read.check_pin(fd, "subject-" + rid, key, True)
        preset = directory / "profiles" / "fixed"
        preset.parent.mkdir(mode=0o700)
        preset.mkdir(mode=0o700)
        svc.compute.save(preset / "profile.json", {})
        legacy = dict(timeout=30, native_drive=True, profile_sha256=svc.compute.sha(preset / "profile.json"))
        settings = dict(legacy, account="other", registration=rid, compute_subject=key)
        auth = preset / "authorization.json"
        args = dict(operation="cloud", profile="fixed")

        def rejected(grant):
            svc.compute.save(auth, grant)
            with patch.object(subprocess, "Popen") as launch:
                self.assertFalse(svc.call("job_submit", args)["ok"])
                launch.assert_not_called()
            self.assertEqual(svc.read_json(auth), grant)

        rejected(settings)
        self.assertNotIn("multi_meter", svc.read_json(campaign / "campaign.json"))
        self.adopt(ledger)
        svc.multi_meter.observe(ledger, SimpleNamespace(account=key, origin=self.subject),
                                dict(iss="https://accounts.google.com", sub=raw, balance=".8", active=0,
                                     rate=0, epoch=1))
        svc.compute.save(campaign / "campaign.json", ledger)
        rejected(legacy)
        rejected(dict(legacy, account="other"))
        rejected(dict(settings, registration="3" * 32))
        rejected(dict(settings, compute_subject=self.subject))
        pin = self.registry / ("subject-" + rid)
        original = pin.with_suffix(".saved")
        pin.rename(original)
        pin.symlink_to(original)
        rejected(settings)
        pin.unlink()
        original.rename(pin)
        self.assertEqual(self.invoke("estimate", **args)["authorized_cu"], .8)
        runtime = svc.multi_meter.compute_dir(campaign, ledger, key)
        runtime.mkdir(mode=0o700)
        svc.compute.save(runtime / "job.json", {})
        rejected(settings)
        (runtime / "job.json").unlink()
        provider = svc.account_read.read_provider
        provider.return_value = dict(issuer="https://accounts.google.com", sub=raw)
        with patch.object(subprocess, "Popen"):
            response = self.invoke("job_submit", **args)
        folder = directory / response["job_id"]
        account = svc.read_json(folder / "compute-account.json")
        self.assertEqual((account["alias"], account["registration"], account["subject"]), ("other", rid, key))
        for value in (raw, key, rid):
            self.assertNotIn(value, json.dumps(response))
        self.assertNotIn(raw, json.dumps(account))
        with self.assertRaises(svc.Rejected):
            svc.owned_attempts(ledger, account, "historical")
        job = svc.read_json(folder / "state.json")
        # Both runtime directories contain the same lease name. Only the selected
        # subject's matching attempt may receive the cancellation marker.
        from unittest.mock import Mock
        attempt_id = "d" * 32
        lease_name = "studio-" + "f" * 32
        other_runtime = campaign / "compute"
        other_runtime.mkdir(mode=0o700)
        lease_record = dict(name=lease_name, campaign_attempt_id=attempt_id)
        proc = Mock(returncode=1)
        proc.poll.side_effect = [None, 1]

        def launch_campaign(argv, **kwargs):
            self.assertEqual(argv[5:7], ["--account", "other"])
            self.assertEqual(kwargs["env"]["STUDIO_EXPECTED_COMPUTE_SUBJECT"], key)
            self.assertEqual(kwargs["env"]["STUDIO_EXPECTED_REGISTRATION"], rid)
            self.assertEqual(kwargs["env"]["STUDIO_EXPECTED_CAMPAIGN_MODE"], "multi_meter")
            for target in (runtime, other_runtime):
                svc.compute.save(target / "job.json", lease_record)
            ledger["attempts"].append(dict(id=attempt_id, mcp_job_id=folder.name, compute_subject=key,
                                           prior_debit="0", hold="0"))
            svc.compute.save(campaign / "campaign.json", ledger)
            svc.compute.save(folder / "state.json", dict(job, status="cancelling"))
            return proc

        with patch.object(subprocess, "Popen", side_effect=launch_campaign), patch.object(
                time, "sleep", side_effect=lambda _: (runtime / "job.json").unlink()):
            svc.cloud(folder, job, 42)
        self.assertTrue((runtime / (lease_name + ".cancel")).exists())
        self.assertFalse((other_runtime / (lease_name + ".cancel")).exists())
        self.assertEqual(svc.read_json(other_runtime / "job.json"), lease_record)
        svc.compute.save(folder / "state.json", job)
        with patch.object(subprocess, "Popen") as launch:
            provider.return_value = dict(issuer="https://accounts.google.com", sub="changed")
            with self.assertRaisesRegex(svc.Rejected, "identity changed"):
                svc.cloud(folder, job, 42)
            provider.return_value["sub"] = raw
            svc.compute.save(preset / "profile.json", {"updated": True})
            with self.assertRaisesRegex(svc.Rejected, "profile changed"):
                svc.cloud(folder, job, 42)
            with profiles.directory_lock(self.registry) as fd:
                registry["accounts"]["other"]["id"] = "3" * 32
                profiles.save(fd, registry)
            with self.assertRaisesRegex(svc.Rejected, "registration changed"):
                svc.cloud(folder, job, 42)
            launch.assert_not_called()

    def test_budget_extension_records_approval_once_and_preserves_holds(self):
        import campaign

        directory = svc.root()
        state = self.state.parent / "formal"
        state.mkdir(mode=0o700)
        ledger = dict(total="5.00", reserve="1.10", baseline="100", max_observed_debit="0",
                      attempts=[dict(state="released", hold="3.90", prior_debit="0")])
        self.adopt(ledger)
        path = state / "campaign.json"
        svc.compute.save(path, ledger)
        svc.bind(directory, state)

        def extend(approval_id, units="1.57", expected="5"):
            argv = ["campaign", "--state", str(state), "extend-budget", "--approval-id", approval_id,
                    "--additional-cu", units, "--expected-total-cu", expected, "--confirm-owner-approval"]
            with patch.object(sys, "argv", argv), patch("builtins.print") as printed:
                campaign.main()
            return json.loads(printed.call_args.args[0])

        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected process")):
            self.assertEqual(extend("approval-one"), dict(approval_id="approval-one", recorded=True,
                             total_cu="6.57", remaining_cu="1.57", allocated=False))
            updated = path.read_bytes()
            self.assertFalse(extend("approval-one")["recorded"])
            for terms in (("approval-one", "1.58", "5"), ("approval-two", "1.57", "5"),
                          ("approval-two", ".001", "6.57")):
                with self.assertRaises(ValueError):
                    extend(*terms)
            self.assertEqual(path.read_bytes(), updated)
        extended = self.assert_ledger_history(path, ledger)
        self.assertEqual(str(svc.remaining_budget(extended)), "1.57")
        self.assertEqual(len(extended["budget_extensions"]), 1)
        with patch.object(svc.account_read, "run", return_value=dict(
                balance_cu=100, rate_cu_per_hour=0, active_assignments=0)):
            self.assertEqual(self.invoke("balance")["campaign_budget"], dict(
                status="bound", total_cu=6.57, protected_reserve_cu=1.1,
                remaining_cu=1.57, lease_present=False))
        # Appending a hand-edited record without the correct prior total fails closed.
        extended["budget_extensions"][0]["previous_total_cu"] = "0"
        with self.assertRaisesRegex(ValueError, "invalid budget extension history"):
            svc.remaining_budget(extended)
        self.assertEqual(self.invoke("estimate", operation="cloud", profile="ungranted")["authorized_cu"], 0)

    def assert_ledger_history(self, path, original):
        extended = svc.read_json(path)
        self.assertEqual({key: value for key, value in extended.items() if key != "budget_extensions"}, original)
        return extended

    def test_balance_authorization_on_registered_idle_campaign_preserves_history(self):
        import campaign

        directory = svc.root()
        state = self.state.parent / "formal"
        state.mkdir(mode=0o700)
        ledger = dict(total="5", reserve="1.10", baseline="100", max_observed_debit="0", attempts=[])
        self.adopt(ledger)
        path = state / "campaign.json"
        svc.compute.save(path, ledger)
        svc.bind(directory, state)
        lease = state / "compute/job.json"
        lease.parent.mkdir(mode=0o700)
        lease.touch()
        with self.assertRaisesRegex(ValueError, "Reconcile the existing campaign"):
            campaign.authorize_balance(state, "owner-ok", "5")
        self.assertEqual(svc.read_json(path), ledger)
        lease.unlink()
        self.assertTrue(campaign.authorize_balance(state, "owner-ok", "5")["recorded"])
        self.assertFalse(campaign.authorize_balance(state, "owner-ok", "5")["recorded"])
        with self.assertRaisesRegex(ValueError, "already recorded"):
            campaign.authorize_balance(state, "other", "5")
        applied = svc.read_json(path)
        self.assertTrue(svc.multi_meter.balance_policy(applied))
        self.assertEqual({k: v for k, v in applied.items() if k != "account_balance_authorization"}, ledger)

    def test_budget_extension_refuses_outstanding_lease_and_grant(self):
        import campaign
        from argparse import Namespace

        directory = svc.root()
        state = self.state.parent / "formal"
        state.mkdir(mode=0o700)
        ledger = dict(total="5", reserve="1.10", baseline="100", max_observed_debit="0", attempts=[])
        self.adopt(ledger)
        path = state / "campaign.json"
        svc.compute.save(path, ledger)
        svc.bind(directory, state)
        original = path.read_bytes()
        lease = state / "compute/job.json"
        lease.parent.mkdir(mode=0o700)
        lease.touch()
        with self.assertRaisesRegex(ValueError, "Reconcile the existing campaign"):
            campaign.extend_budget(state, "test", "1.57", "5")
        lease.unlink()
        auth = directory / "profiles/existing/authorization.json"
        auth.parent.mkdir(parents=True)
        auth.touch()
        with self.assertRaisesRegex(ValueError, "outstanding cloud grants"):
            campaign.extend_budget(state, "test", "1.57", "5")
        self.assertEqual(path.read_bytes(), original)
        auth.unlink()
        queued = directory / ("a" * 32)
        queued.mkdir(mode=0o700)
        svc.compute.save(queued / "state.json", dict(operation="cloud", status="queued"))
        with self.assertRaisesRegex(ValueError, "queued or active cloud job"):
            campaign.extend_budget(state, "test", "1.57", "5")
        self.assertEqual(path.read_bytes(), original)
        svc.compute.save(queued / "state.json", dict(operation="cloud", status="cancelled"))
        campaign.extend_budget(state, "test", "1.57", "5")
        args = Namespace(action="run", arguments=[], recipe="cpu-probe", batch_cap_cu=None)
        from types import SimpleNamespace
        meter = SimpleNamespace(check=lambda _: None)
        with self.assertRaisesRegex(ValueError, "per-attempt CU cap"):
            campaign.execute(state, args, meter=meter)

    def test_shared_campaign_and_one_shot_grant(self):
        from campaign import available
        directory = svc.root()
        campaign = self.state.parent.resolve() / "formal"
        campaign.mkdir(mode=0o700)
        ledger = dict(total="3", reserve="1", baseline="100", attempts=[], max_observed_debit="0.5")
        svc.compute.save(campaign / "campaign.json", ledger)
        svc.bind(directory, campaign)
        profiles = directory / "profiles"
        profiles.mkdir(mode=0o700)
        for name in ("first", "second"):
            preset = profiles / name
            preset.mkdir(mode=0o700)
            svc.compute.save(preset / "profile.json", {})
            svc.compute.save(preset / "authorization.json",
                             dict(timeout=40, native_drive=True, profile_sha256=svc.compute.sha(preset / "profile.json")))
            self.assertEqual(self.invoke("estimate", operation="cloud", profile=name)["authorized_cu"],
                             float(available(ledger, 100)))
        # Stop before provider contact. The first caller consumes its grant durably.
        with patch.object(subprocess, "Popen", side_effect=OSError):
            self.assertFalse(svc.call("job_submit", {"operation":"cloud", "profile":"first"})["ok"])
        self.assertFalse((profiles / "first/authorization.json").exists())
        self.assertEqual(self.invoke("estimate", operation="cloud", profile="first")["authorized_cu"], 0)
        self.assertEqual(self.invoke("estimate", operation="cloud", profile="second")["authorized_cu"], 1.5)

        # A metering stub holds the real campaign process before any acceptance
        # work. It implements usage only and cannot allocate resources.
        svc.compute.save(profiles / "first/authorization.json",
                         dict(timeout=40, native_drive=True, profile_sha256=svc.compute.sha(profiles / "first/profile.json")))
        meter = self.state.parent / "fake-provider"
        gate = self.state.parent / "meter-ready"
        meter.write_text("#!/usr/bin/env python3\nimport sys,time,pathlib\n"
                         "assert sys.argv[-1] == 'usage'\n"
                         "p=pathlib.Path(" + repr(str(gate)) + ")\n"
                         "for i in range(100):\n if p.exists(): break\n time.sleep(.05)\n"
                         "print('Current balance: 100 compute units\\nUsage rate: 0/hr\\nActive assignments: 0')\n")
        meter.chmod(0o700)
        with patch.dict(os.environ, STUDIO_COLAB_CLI=str(meter)):
            jid = self.invoke("job_submit", operation="cloud", profile="first")["job_id"]
            try:
                rejected = svc.call("job_submit", {"operation":"cloud", "profile":"second"})
                self.assertEqual(rejected, {"ok": False, "error": "Cloud worker busy"})
            finally:
                gate.touch()
            self.assertEqual(self.finish(jid), "failed")  # empty profile rejected by acceptance
        attempts = json.loads((campaign / "campaign.json").read_text())["attempts"]
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["hold"], "1.5")
        self.assertEqual(self.invoke("estimate", operation="cloud", profile="second")["authorized_cu"], 0)


if __name__ == "__main__":
    unittest.main()
