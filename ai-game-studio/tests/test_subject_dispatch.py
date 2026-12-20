from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
import json
import time
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"scripts"))
import compute
import subject_dispatch as bridge
import profiles

class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.reg, self.root, self.meter = [root/n for n in ("settings","routes","meter")]
        for d in (self.reg,self.root,self.meter): d.mkdir(mode=0o700)
        self.name = "studio-"+"1"*32
        self.registry = profiles.blank()
        self.a = dict(id="a"*32,route="isolated")
        self.b = dict(id="b"*32,route="official")
        self.registry["accounts"].update(first=self.a,second=self.b)
        self.registry["selection"]["compute"]="first"
        self.save()
        for row, sub in ((self.a,"one"),(self.b,"two")):
            pin=self.reg/("subject-"+row["id"])
            pin.write_text(bridge.subject_digest(bridge.ISSUER,sub))
            pin.chmod(0o600)
        self.home=bridge.bind(self.root,self.name,self.reg,self.a["id"],self.a["route"],bridge.ISSUER,"one")
        self.scenario("one")
        (root/"subject_worker.py").symlink_to(HERE/"subject_worker_fixture.py")
        for override in (patch.object(bridge, "HERE", root), patch.dict(os.environ, {}, clear=True)):
            override.start()
            self.addCleanup(override.stop)

    def save(self):
        with profiles.directory_lock(self.reg) as fd: profiles.save(fd,self.registry)

    def scenario(self, sub, **more):
        (self.home/"scenario").write_text(json.dumps(dict(sub=sub,**more)))

    def events(self):
        return [json.loads(line) for line in (self.home/"test-events").read_text().splitlines()]

    def active(self):
        compute.save(self.meter/"job.json",dict(name=self.name,subject_lease=str(self.home),
                     subject_route_digest=bridge.snapshot(self.home),phase="running"))

    def test_verified_session_and_removed_registration(self):
        self.active()
        self.registry["selection"]["compute"]="second"
        del self.registry["accounts"]["first"]
        self.save()
        self.assertEqual(compute.usage(compute.cli(self.meter,["usage"])),(3,0))
        self.assertEqual(compute.assignments(compute.cli(self.meter,["sessions"])),{})
        events=self.events()
        for i,kind in [(0,"usage"),(3,"sessions")]:
            self.assertEqual(events[i],["slot",profiles.credential_slot(self.a["id"],"isolated")[0]])
            self.assertEqual(events[i+1][0],"identity")
            self.assertEqual(events[i+2],[kind,events[i+1][1]])

    def test_switch_during_exec_serializes_same_lease(self):
        self.active()
        self.scenario("one", block_exec=True)
        def wait_for(name):
            end = time.monotonic() + 5
            while not (self.home / name).exists():
                if time.monotonic() >= end:
                    self.fail("Timed out waiting for " + name)
                time.sleep(0.02)

        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(compute.cli, self.meter, ["exec","-s",self.name,"--timeout","20"],20,"pass")
            try:
                wait_for("exec-started")
                second = pool.submit(compute.cli, self.meter, ["usage"],20)
                wait_for("lease-contended")
                switch = Namespace(state_dir=self.reg, profile_action="select",
                                   compute="second", input=None, output=None)
                result = pool.submit(profiles.run, switch).result(timeout=3)
                self.assertEqual(result["selection"]["compute"], "second")
                self.assertFalse(first.done())
                self.assertFalse(second.done())
            finally:
                (self.home / "release-exec").touch()
            first.result(timeout=5)
            self.assertEqual(compute.usage(second.result(timeout=5)), (3,0))
        events = self.events()
        self.assertEqual([e[0] for e in events],
                         ["slot","identity","exec-start","exec-end","slot","identity","usage"])
        self.assertEqual(events[0], events[4])
        self.assertEqual(events[1][1], events[2][1])
        self.assertEqual(events[1][1], events[3][1])
        self.assertEqual(events[5][1], events[6][1])

    def test_switched_identity_cannot_stop(self):
        self.active()
        self.scenario("two")
        with self.assertRaises(compute.Transport): compute.cli(self.meter,["stop","-s",self.name])
        self.assertEqual([e[0] for e in self.events()],["slot","identity"])

    def test_original_lease_stop(self):
        self.active()
        (self.home/"cli-home/sessions.json").write_text(json.dumps({self.name:dict(
            name=self.name,token="fake",url="https://fixture.invalid",endpoint="test-ep",
            token_expires_at="2099-01-01T00:00:00Z")}))
        self.assertIn("Session terminated",compute.cli(self.meter,["stop","-s",self.name]))
        events=self.events()
        self.assertEqual(events[-1],["stop",events[1][1],"test-ep"])

    def test_drive_consent_waits_for_owner_on_the_bound_lease(self):
        self.active()
        (self.home / "cli-home/sessions.json").write_text(json.dumps({self.name: dict(
            name=self.name, token="fake", url="https://fixture.invalid", endpoint="test-ep",
            token_expires_at="2099-01-01T00:00:00Z")}))
        uri = "https://accounts.google.com/o/oauth2/v2/auth?state=fixture-consent"
        self.scenario("one", drive_url=uri)
        args = ["drivemount", "-s", self.name, "/content/drive"]
        link = self.home / "drive-authorization.url"
        ack = self.home / "drive-authorization.done"
        page = self.home / "drive-local.url"
        with self.assertRaisesRegex(compute.Transport, "official Drive authorization required"):
            compute.cli(self.meter, args, 4)
        self.assertFalse(link.exists())
        with patch.dict(os.environ, STUDIO_INTERACTIVE_DRIVE="1", STUDIO_DRIVE_LOCAL_PAGE="1"), ThreadPoolExecutor() as pool:
            future = pool.submit(compute.cli, self.meter, args, 6)
            deadline = time.monotonic() + 4
            while not (link.exists() and link.stat().st_size):
                if future.done():
                    self.fail(f"Mount exited before handoff: {future.exception()}")
                self.assertLess(time.monotonic(), deadline, "Drive handoff missing")
                time.sleep(.02)
            self.assertEqual(link.read_text().strip(), uri)
            self.assertEqual(link.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("drive-propagate", [row[0] for row in self.events()])
            page_url = page.read_text()
            with urlopen(page_url, timeout=2) as response:
                self.assertIn(uri, response.read().decode())
            request = Request(page_url, data=b"", headers={"Origin": "http://" + urlsplit(page_url).netloc})
            with urlopen(request, timeout=2) as response:
                self.assertEqual(response.status, 200)
            self.assertEqual(future.result(timeout=5), "")
        self.assertFalse(link.exists())
        self.assertFalse(ack.exists())
        self.assertFalse(page.exists())
        events = self.events()
        identity = next(row for row in reversed(events) if row[0] == "identity")
        self.assertIn(["drive-consent-check", identity[1]], events)
        self.assertEqual([row[0] for row in events[-2:]], ["consent-endpoint", "drive-propagate"])
        self.assertEqual(events[-1], ["drive-propagate", identity[1]])
        for log in (self.home / "cli-home").rglob("*.jsonl"):
            self.assertNotIn(uri, log.read_text())

    def test_drive_consent_timeout_and_mcp_keep_mount_closed(self):
        self.active()
        (self.home / "cli-home/sessions.json").write_text(json.dumps({self.name: dict(
            name=self.name, token="fake", url="https://fixture.invalid", endpoint="test-ep",
            token_expires_at="2099-01-01T00:00:00Z")}))
        self.scenario("one", drive_url="https://accounts.google.com/o/oauth2/v2/auth?state=fixture-consent")
        args = ["drivemount", "-s", self.name, "/content/drive"]
        with patch.dict(os.environ, STUDIO_INTERACTIVE_DRIVE="1"):
            with self.assertRaisesRegex(compute.Transport, "official Drive mount timed out"):
                compute.cli(self.meter, args, 2)
            with patch.dict(os.environ, STUDIO_MCP_JOB_ID="0" * 32):
                with self.assertRaisesRegex(compute.Transport, "official Drive authorization required"):
                    compute.cli(self.meter, args, 4)
        self.assertEqual(list(self.home.glob("drive-authorization.*")), [])
        events = [row[0] for row in self.events()]
        self.assertEqual(events.count("drive-consent-check"), 2)
        self.assertNotIn("drive-propagate", events)

    def test_empty_slot_no_enrollment(self):
        self.scenario("one",missing=True)
        result=bridge.invoke(self.home,["usage"],10)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(result.stdout,"")
        self.assertEqual([e[0] for e in self.events()],["slot"])

    def test_conflicting_route_and_modified_snapshot(self):
        self.active()
        with patch.dict(os.environ,STUDIO_SUBJECT_LEASE=str(self.home)+"2"):
            with self.assertRaises(compute.Failure): compute.cli(self.meter,["usage"])
        f=self.home/bridge.ROUTE
        row=json.loads(f.read_text());row["route"]="official";f.write_text(json.dumps(row))
        with self.assertRaises(compute.Transport): compute.cli(self.meter,["sessions"])
        self.assertFalse((self.home/"test-events").exists())

    def test_missing_route_cannot_fall_back(self):
        self.active()
        (self.home/bridge.ROUTE).unlink()
        with self.assertRaises(compute.Transport):compute.cli(self.meter,["sessions"])
        self.assertFalse((self.home/"test-events").exists())

    def test_bind_conflict_and_preexisting_pin(self):
        with self.assertRaises(FileExistsError):bridge.bind(self.root,self.name,self.reg,self.b["id"],"official",bridge.ISSUER,"two")
        with self.assertRaises(ValueError):bridge.bind(self.root,"studio-"+"3"*32,self.reg,self.a["id"],"isolated",bridge.ISSUER,"two")

    def test_preflight_is_persisted_before_first_call(self):
        executor=compute.Executor(self.meter)
        original=bridge.invoke
        sequence=[]
        def inspect(home, args, *rest, **kw):
            job=json.loads(executor.lease.read_text())
            self.assertEqual(job["campaign_attempt_id"],self.name[7:])
            self.assertEqual(job["subject_lease"],str(self.home))
            self.assertEqual(kw["route_digest"],job["subject_route_digest"])
            sequence.append((args[0],job["phase"]))
            return original(home,args,*rest,**kw)
        with patch.dict(os.environ,STUDIO_SUBJECT_LEASE=str(self.home)),patch.object(bridge,"invoke",inspect):
            with self.assertRaisesRegex(compute.Failure,"HTTP 503"):
                executor.create(dict(hardware="cpu",drive=False),1,120,executor.now())
        self.assertEqual(sequence[:3],[("usage","preflight"),("sessions","preflight"),("new","allocating")])
        self.assertEqual(json.loads(executor.lease.read_text())["name"],self.name)

    def test_preflight_release_and_legacy(self):
        self.active()
        e=compute.Executor(self.meter);e.job["phase"]="preflight";e.persist();e.cleanup()
        self.assertFalse(e.lease.exists())
        proc=subprocess.CompletedProcess([],0,"legacy","")
        with patch.object(compute,"legacy_cli",return_value=proc) as legacy:
            self.assertEqual(compute.cli(self.meter,["usage"]),"legacy")
            legacy.assert_called_once()
        compute.save(self.meter/"job.json",dict(name="legacy"))
        with patch.dict(os.environ,STUDIO_SUBJECT_LEASE=str(self.home)):
            with self.assertRaises(compute.Failure):compute.cli(self.meter,["sessions"])

    def test_no_mutation_before_persist(self):
        with patch.dict(os.environ,STUDIO_SUBJECT_LEASE=str(self.home)):
            with self.assertRaises(compute.Failure):compute.cli(self.meter,["new","-s",self.name])
        self.assertFalse((self.home/"test-events").exists())

    def test_official_cli_handled_allocation_errors_keep_status(self):
        self.active()
        for status in (400, 412):
            with self.subTest(status=status):
                self.scenario("one", allocation_status=status)
                with self.assertRaisesRegex(compute.Transport, f"^new failed \\(exit 1\\) HTTP {status}$") as caught:
                    compute.cli(self.meter, ["new", "-s", self.name, "--gpu", "L4"])
                self.assertNotIsInstance(caught.exception, (compute.ServiceUnavailable, compute.UnavailableReason))

    def test_preflight_retry_preserves_route_without_env(self):
        spec=dict(hardware="cpu",drive=False)
        e=compute.Executor(self.meter)
        with patch.dict(os.environ,STUDIO_SUBJECT_LEASE=str(self.home)),patch.object(
                compute,"cli",side_effect=compute.Transport("read failed")):
            with self.assertRaises(compute.Transport):e.create(spec,1,120,e.now())
        e=compute.Executor(self.meter)
        self.assertEqual(e.job["phase"],"preflight")
        with self.assertRaisesRegex(compute.Failure,"HTTP 503"):
            e.create(spec,1,120,e.now())
        self.assertEqual(e.job["name"],self.name)
        self.assertEqual(e.job["campaign_attempt_id"],self.name[7:])
        self.assertEqual(self.events()[0][0],"slot")

    def test_gpu_one_bounded_request_does_not_extend_polling(self):
        with patch.object(bridge.subprocess,"run") as run:
            for args, deadline, inner in ((["new","-s",self.name,"--gpu","H100"],145,125),
                                          (["new","-s",self.name,"--gpu","G4"],105,95),
                                          (["new","-s",self.name,"--gpu","A100"],90,65),
                                          (["new","-s",self.name,"--gpu","A100"],30,20),
                                          (["new","-s",self.name,"--gpu","L4"],90,65),
                                          (["new","-s",self.name,"--gpu","T4"],90,65),
                                          (["new","-s",self.name],90,15),
                                          (["usage"],20,15)):
                bridge.invoke(self.home,args,deadline)
                options=run.call_args.kwargs
                self.assertEqual(options["timeout"],deadline)
                self.assertEqual(options["env"]["COLAB_CLI_REQUEST_TIMEOUT"],str(inner))
                self.assertEqual(options["env"]["COLAB_CLI_ASSIGN_RETRIES"],"0")

    def test_allocation_reports_timeout_without_raw_provider_text(self):
        import subject_worker, logging
        from contextlib import redirect_stderr
        from io import StringIO
        error = type("ReadTimeout", (Exception,), {})("sensitive test value")
        stream = StringIO()
        with patch.object(subject_worker, "dispatch", side_effect=error), \
             patch.object(subject_worker.os, "umask"), patch.object(logging, "disable"), redirect_stderr(stream):
            status = subject_worker.main([str(self.home), "0"*64, "new", "-s", self.name, "--gpu", "A100"])
        self.assertEqual(status, 1)
        raw = (self.home/subject_worker.NEW_FAILURE).read_text()
        record = json.loads(raw)
        self.assertEqual((record["op"], record["category"]), ("new", "allocation_ReadTimeout"))
        self.assertNotIn("sensitive test value", raw + stream.getvalue())

    def test_argv(self):
        prefix=["-s",self.name]
        for cmd,tail in [("new",[]),("new",["--gpu","L4"]),("new",["--gpu","A100"]),("new",["--gpu","G4"]),("new",["--gpu","H100"]),("stop",[]),
                         ("drivemount",["/content/drive"]),("exec",["--timeout","10"]),
                         ("upload",["/tmp/i","/content/"+self.name+"/input.zip"]),
                         ("download",["/content/"+self.name+"/output.zip","/tmp/o"])]:
            bridge.check_args(self.name,[cmd,*prefix,*tail])
        for args in [["login"],["whoami"],["stop","-s","another"],["usage","--auth=adc"],
                     ["new",*prefix,"--gpu","A100","--high-mem"],["new",*prefix,"--gpu","H100","--extra"],["new",*prefix,"--gpu","UNKNOWN"],["new",*prefix,"--high-mem"],["exec",*prefix,"--timeout","nan"]]:
            with self.assertRaises(ValueError):bridge.check_args(self.name,args)

if __name__ == "__main__": unittest.main()
