"""Offline executor/run regressions. Never contact a provider."""
import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import compute
import transfer_worker


class Renewal(unittest.TestCase):
    def setUp(self):
        stack = self.stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.remote = self.root / "remote"
        self.remote.mkdir()
        (self.remote / "armed").write_text(str(os.getpid()))
        stack.enter_context(patch.object(compute, "remote", return_value=str(self.remote)))
        self.attempt = "a" * 32
        stack.enter_context(patch.dict(os.environ, STUDIO_CAMPAIGN_ATTEMPT_ID=self.attempt))
        stack.enter_context(patch.object(compute, "cli", side_effect=AssertionError("unexpected provider call")))
        self.worker = self.root / "fixed.pyz"
        self.worker.write_bytes(b"fixed worker fixture")
        self.ticket = self.root / "scene.ticket"
        self.out = self.root / "receipt.zip"
        self.args = compute.parser().parse_args(["run", "--script",str(self.worker),"--input",str(self.ticket),
            "--output",str(self.out),"--hardware","cpu","--budget-cu",".4","--timeout","600",
            "--ticket-recipe","cpu-blender-restore","--resume-ticket"])
        self.write_ticket("first")
        self.original = compute.sha(self.ticket)
        self.job = dict(hardware="cpu",drive=False,input="input.ticket",output="output.zip",
            destination=str(self.out),uploads={"job.py":compute.sha(self.worker),"input.ticket":self.original},
            ticket_asset=compute.ticket_asset(self.ticket,self.args.ticket_recipe,self.original),
            campaign_attempt_id=self.attempt,phase="armed",name="studio-"+self.attempt,endpoint="ep",
            prior=[], started=time.time()-30,peak=1,debit=.01,balance=4,budget=.4,timeout=600,allocation_attempts=1)
        self.write_ticket("replacement")
        self.commands=[]
        self.launches=[]
        self.spawn = stack.enter_context(patch.object(compute.subprocess,"Popen"))
        self.output_bytes=b"fixture result"
        self.status = dict(code=0,sha256=hashlib.sha256(self.output_bytes).hexdigest())

    def write_ticket(self, signature, **changes):
        expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)
        url = "https://"+transfer_worker.ATTACHMENT_HOST+"/fixture?"+urlencode(
            dict(sp="r",sr="b",sig=signature,se=expires.isoformat()))
        self.ticket.write_text(json.dumps(dict(url=url,sha256="c"*64,size=900) | changes))
        self.ticket.chmod(0o600)

    def executor(self, phase):
        self.job["phase"]=phase
        compute.save(self.root/"job.json", self.job)
        executor=compute.Executor(self.root)
        executor.cleanup=Mock()
        executor.call=Mock(side_effect=self.provider)
        return executor

    def provider(self,cmd,*args,code=None):
        self.commands.append(cmd)
        if cmd=="usage":
            return "Current balance: 4 compute units\nUsage rate: 0/hr\nActive assignments: 1"
        if cmd=="sessions":
            return f"[{self.job['name']}] ep | Hardware: CPU | owned"
        if cmd=="upload":
            Path(args[-1]).write_bytes(Path(args[-2]).read_bytes())
            return ""
        if cmd=="download":
            Path(args[-1]).write_bytes(self.output_bytes)
            return ""
        if cmd=="exec":
            if "STUDIO_RESULT " in code:
                return "STUDIO_RESULT "+json.dumps(self.status)
            if "STUDIO_LAUNCHED" in code:
                self.launches.append(code)
            result=io.StringIO()
            with contextlib.redirect_stdout(result):
                exec(code, {})
            return result.getvalue()
        self.fail("unexpected compute operation: "+cmd)

    def test_armed_refresh_and_generation_fence(self):
        executor=self.executor("armed")
        executor.run(self.args)
        self.assertEqual(self.commands.count("upload"),2)
        self.assertEqual(self.spawn.call_count,1)
        self.assertEqual(executor.job["uploads"]["input.ticket"],compute.sha(self.ticket))
        self.assertEqual(self.out.read_bytes(),self.output_bytes)
        self.assertEqual(self.job["started"],executor.job["started"])
        self.assertEqual(self.job["debit"],executor.job["debit"])
        self.assertNotIn("replacement",executor.lease.read_text())
        # A delayed old RPC cannot launch after the next armed probe selects another digest.
        (self.remote/"launched").unlink()
        (self.remote/"ticket.generation").write_text("0"*64)
        with self.assertRaisesRegex(RuntimeError,"superseded"):
            exec(self.launches[0],{})
        self.assertEqual(self.spawn.call_count,1)

    def test_lost_launch_ack(self):
        (self.remote/"launched").touch()
        executor=self.executor("armed")
        executor.run(self.args)
        self.assertEqual(executor.job["uploads"]["input.ticket"],self.original)
        self.assertNotIn("upload",self.commands)
        self.spawn.assert_not_called()

    def test_running(self):
        executor=self.executor("running")
        executor.run(self.args)
        self.assertEqual(self.commands.count("exec"),1)
        self.assertNotIn("upload",self.commands)
        self.spawn.assert_not_called()

    def test_allocating_only_adopts_existing_endpoint(self):
        executor=self.executor("allocating")
        self.job["endpoint"]=None
        executor.job["endpoint"]=None
        executor.run(self.args)
        self.assertEqual(executor.job["endpoint"],"ep")
        self.assertNotIn("new",self.commands)

    def test_preflight_preserves_start_and_only_submits_first_request(self):
        executor=self.executor("preflight")
        j=executor.job
        for k in ("endpoint","prior","balance","debit","peak","allocation_attempts"):
            del j[k]
        j.update(subject_lease=str(self.root/j["name"]),subject_route_digest="0"*64)
        executor.persist()
        executor.work=Mock(return_value={"ok":True})
        executor.call=Mock(return_value="")
        with patch.object(compute,"cli",side_effect=["Current balance: 4 compute units\nUsage rate: 0/hr\nActive assignments: 0",
                    "[colab] No active sessions found on server."]):
            executor.run(self.args)
        executor.call.assert_called_once_with("new","-s",j["name"])
        self.assertEqual((j["started"],j["budget"],j["allocation_attempts"]),(self.job["started"],.4,1))
        self.assertEqual(j["uploads"]["input.ticket"],compute.sha(self.ticket))

    def test_fail_closed(self):
        for field,value in (("budget",.6),("timeout",900),("campaign_attempt_id","b"*32),
                            ("phase","release_pending"),("phase","mounted"),("phase","preflight"),
                            ("ticket_asset",None)):
            with self.subTest(field=field):
                executor=self.executor("armed")
                executor.job[field]=value
                with self.assertRaises(compute.Failure):
                    executor.run(self.args)
        executor=self.executor("armed")
        del executor.job["ticket_asset"]
        with self.assertRaises(compute.Failure):
            executor.run(self.args)
        for change in (dict(size=901),dict(sha256="0"*64),dict(url="https://invalid.test/no-ticket")):
            self.write_ticket("new", **change)
            with self.assertRaises(compute.Failure):
                self.executor("armed").run(self.args)
        self.write_ticket("new")
        self.worker.write_bytes(b"different worker")
        with self.assertRaises(compute.Failure):
            self.executor("armed").run(self.args)
        (self.root/"job.json").unlink()
        with self.assertRaisesRegex(compute.Failure,"original lease"):
            compute.Executor(self.root).run(self.args)
        self.assertEqual(self.commands,[])

    def test_new_reservation_then_process_restart_with_rotated_ue_ticket(self):
        self.args.ticket_recipe = "cpu-ue-project"
        self.args.resume_ticket = False
        first = compute.Executor(self.root)
        first.call = Mock(return_value="")
        first.work = Mock(side_effect=KeyboardInterrupt)
        first.cleanup = Mock()  # simulate abrupt process death after submission
        with patch.object(compute, "cli", side_effect=[
            "Current balance: 4 compute units\nUsage rate: 0/hr\nActive assignments: 0",
            "[colab] No active sessions found on server.",
        ]), self.assertRaises(KeyboardInterrupt):
            first.run(self.args)
        first.call.assert_called_once_with("new", "-s", first.job["name"])
        frozen = {k: first.job[k] for k in ("started", "name", "budget", "allocation_attempts",
                                            "allocation_started", "campaign_attempt_id", "ticket_asset")}
        self.job["name"] = frozen["name"]
        self.write_ticket("later-signature")
        self.args.resume_ticket = True
        resumed = compute.Executor(self.root)
        resumed.cleanup = Mock()
        resumed.call = Mock(side_effect=self.provider)
        resumed.run(self.args)
        self.assertEqual({k: resumed.job[k] for k in frozen}, frozen)
        self.assertNotIn("new", self.commands)
        self.assertNotIn("later-signature", resumed.lease.read_text())

    def test_expired_preflight_never_submits(self):
        executor = self.executor("preflight")
        j = executor.job
        for k in ("endpoint", "prior", "balance", "debit", "peak", "allocation_attempts"):
            del j[k]
        j.update(started=time.time()-601, subject_lease=str(self.root/j["name"]), subject_route_digest="1"*64)
        executor.persist()
        with self.assertRaisesRegex(compute.Failure, "timeout"):
            executor.run(self.args)
        self.assertNotIn("new", self.commands)

    def test_ambiguous_probe_never_uploads(self):
        executor=self.executor("armed")
        executor.call.side_effect=lambda cmd,*a,**kw: ("STUDIO_TICKET_READY\nSTUDIO_ALREADY_LAUNCHED"
                                                       if cmd=="exec" else self.provider(cmd,*a,**kw))
        with patch.object(compute.time,"sleep"), self.assertRaises(compute.Transport):
            executor.run(self.args)
        self.assertNotIn("upload",self.commands)
        self.assertEqual(self.original,executor.job["uploads"]["input.ticket"])


if __name__=="__main__":
    unittest.main()
