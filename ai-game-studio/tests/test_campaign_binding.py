import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import account_read
import campaign_binding
import compute
import profiles
import subject_dispatch


class BoundResume(unittest.TestCase):
    def test_removed_alias_resumes_only_the_original_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            jobs, settings, campaign = [root / n for n in ("jobs", "settings", "campaign")]
            routes = campaign / "subject-routes"
            for p in (jobs, settings, campaign, routes, campaign / "compute"):
                p.mkdir(mode=0o700)
            row = dict(id="1"*32, route="isolated")
            rid = "2"*32
            key = account_read.subject_digest("https://accounts.google.com", "fixture")
            with profiles.directory_lock(settings) as fd:
                reg = profiles.blank()
                reg["accounts"]["first"] = row
                profiles.save(fd, reg)
                for name in ("subject-" + row["id"], "campaign-origin.sha256"):
                    account_read.check_pin(fd, name, key, True)
            route = subject_dispatch.bind_digest(routes, "studio-"+rid, settings, row["id"], row["route"], key)
            compute.save(campaign / "compute/job.json", dict(campaign_attempt_id=rid, subject_lease=str(route),
                         subject_route_digest=subject_dispatch.snapshot(route)))
            compute.save(campaign / "campaign.json", dict(attempts=[dict(id=rid, compute_subject=key)],
                         multi_meter=dict(origin=key)))
            info = campaign.stat()
            compute.save(jobs / "campaign-binding.json", dict(identity=[info.st_dev, info.st_ino], directory=str(campaign)))
            with profiles.directory_lock(settings) as fd:
                profiles.save(fd, profiles.blank())
            response = SimpleNamespace(returncode=0, stdout="Current balance: 10.50 compute units\nUsage rate: 0/hr\nActive assignments: 0\n")
            with patch.object(campaign_binding, "paths", return_value=(jobs, settings, root / "python")), patch.object(
                    subject_dispatch, "invoke", return_value=response) as provider:
                args = SimpleNamespace(action="resume", account=None)
                binding = campaign_binding.build(campaign, args)
                sample = binding.usage(campaign)
                self.assertEqual(sample["verified_subject_key"], key)
                self.assertEqual(sample["balance"], "10.50")
                provider.assert_called_once_with(route, ["usage"], 45, route_digest=subject_dispatch.snapshot(route))
                args.account = "other"
                with self.assertRaisesRegex(ValueError, "original account"):
                    campaign_binding.build(campaign, args)
                args.account = None
                with patch.dict("os.environ", STUDIO_EXPECTED_REGISTRATION="9"*32, STUDIO_EXPECTED_COMPUTE_SUBJECT=key):
                    with self.assertRaisesRegex(ValueError, "Queued task identity"):
                        campaign_binding.build(campaign, args)
