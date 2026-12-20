"""Owner-side controls for one budgeted Colab work session."""
from decimal import Decimal, ROUND_CEILING
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import compute
import multi_meter
import gpu_schedule


DIRECT_ACTIONS = ("workspace-benchmark", "workspace-plan", "workspace-status", "workspace-drive-confirm", "workspace-exec", "workspace-fetch", "workspace-stage", "workspace-blender", "workspace-stop", "workspace-ue5")
FETCH_LIMIT = 32 << 20


def estimate(hardware, cap, minutes):
    rate = Decimal(str(compute.WORKSPACE_FLOOR[hardware]))
    maximum = max(0, int(cap * 3600 / rate) - compute.RESERVE)
    requested = minutes * 60 if minutes is not None else maximum
    cost = (Decimal(requested + compute.RESERVE) * rate / 3600).quantize(
        Decimal(".01"), rounding=ROUND_CEILING)
    return {"hardware": hardware, "planning_rate_cu_per_hour": float(rate),
            "cap_cu": str(cap), "max_planned_seconds": maximum,
            "seconds": requested, "planned_cu_including_release": str(cost),
            "fits": 0 < requested <= maximum, "allocated": False}


def add_arguments(commands):
    gpu_schedule.arguments(commands)
    for name in ("workspace-plan", "workspace-start"):
        action = commands.add_parser(name)
        action.add_argument("--hardware", choices=(*compute.WORKSPACE_FLOOR, "auto"), required=True)
        action.add_argument("--benchmarks", nargs="+", type=Path, help="comparable workspace-benchmark archives for auto")
        action.add_argument("--exclude-gpu", action="append", choices=tuple(gpu_schedule.gpu_preflight.MODELS), default=[])
        action.add_argument("--min-memory-mib", type=int, default=0)
        action.add_argument("--minutes", type=int, choices=range(1, 301), metavar="MINUTES")
        action.add_argument("--batch-cap-cu", required=name == "workspace-start")
        if name == "workspace-start":
            action.add_argument("--account", required=True)
            action.add_argument("--native-drive", action="store_true", help="mount the selected account's Drive before workspace use")
            action.add_argument("--confirm-start", action="store_true", required=True,
                                help="the owner approved this account, hardware, CU cap and retention window")
            action.add_argument("--background", action="store_true",
                                help="detach the workspace supervisor from this terminal")
            action.add_argument("--retry-blocked", action="store_true")
        else:
            action.add_argument("--account", help="owner-registered compute account")
    confirm = commands.add_parser("workspace-drive-confirm")
    confirm.add_argument("--id", required=True)
    commands.add_parser("workspace-status")
    for name in ("workspace-exec", "workspace-fetch", "workspace-stage", "workspace-blender", "workspace-stop"):
        action = commands.add_parser(name)
        action.add_argument("--id", required=True)
        if name == "workspace-stage":
            action.add_argument("--input", type=Path, required=True)
            action.add_argument("--sha256", required=True, help="complete local object SHA-256")
            action.add_argument("--artifact", required=True, help="new single remote basename")
        if name == "workspace-blender":
            action.add_argument("--archive", type=Path, required=True, help="verified official Blender 4.3.2 Linux x64 tar.xz")
            action.add_argument("--scene", type=Path, required=True)
            action.add_argument("--scene-sha256", required=True)
            action.add_argument("--output", type=Path, required=True, help="local PNG output (no overwrite)")
            action.add_argument("--release-on-finish", action="store_true", help="stop/reconcile this exact live workspace on success, failure, or Ctrl-C")
        if name == "workspace-exec":
            action.add_argument("--script", type=Path, required=True)
        if name == "workspace-fetch":
            action.add_argument("--artifact", required=True, help="file in the owned workspace directory")
            action.add_argument("--output", type=Path, required=True)


def private_ledger(state):
    import campaign
    import campaign_binding
    import job_service
    import fcntl

    jobs, _, _ = campaign_binding.paths()
    if state != job_service.campaign_dir(jobs):
        raise ValueError("Workspace requires the official campaign directory")
    with campaign.private_state_file(state / "campaign.json") as stream:
        ledger = json.load(stream)
    if "multi_meter" not in ledger:
        raise ValueError("Workspace requires an initialized account binding")
    return ledger


def reconcile_workspace_release(state, rid, meter=None):
    """Settle the original subject through its pinned route under the campaign lock."""
    import campaign
    import campaign_binding

    with campaign.private_lock_file(state / "campaign.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = private_ledger(state)
        if not ledger["attempts"] or ledger["attempts"][-1].get("id") != rid:
            raise ValueError("Workspace attempt changed before release reconciliation")
        if meter is None:
            meter = campaign_binding.build(state, SimpleNamespace(action="resume"))
        attempt = ledger["attempts"][-1]
        if meter.origin != ledger["multi_meter"]["origin"] or meter.account != attempt.get("compute_subject"):
            raise ValueError("Workspace release account differs from the original attempt")
        after = multi_meter.observe(ledger, meter, meter.usage(state))
        runtime = multi_meter.compute_dir(state, ledger, meter.account)
        campaign.reconcile_preflight(ledger, runtime, after)
        campaign.reconcile_empty(ledger, runtime, after)
        campaign.reconcile_terminated(ledger, runtime, after)
        compute.save(state / "campaign.json", ledger)
        attempt = ledger["attempts"][-1]
        return {"workspace_id": rid, "state": attempt.get("state"), "active": after["active"], "rate": after["rate"]}


def fetch(executor, session, name, destination):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
        raise ValueError("Expected one workspace artifact filename")
    if os.path.lexists(destination) or not destination.parent.is_dir():
        raise ValueError("Artifact output requires a new file in an existing directory")
    remote = compute.remote(executor.job) + "/" + name
    probe = f"""from pathlib import Path
import hashlib, json, os, stat
p = Path({remote!r})
with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
    info = os.fstat(f.fileno())
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= {FETCH_LIMIT}:
        raise ValueError('Workspace artifact must be a regular file within the transfer limit')
    digest = hashlib.sha256()
    remaining = info.st_size
    while remaining:
        chunk = f.read(min(remaining, 1 << 20))
        if not chunk:
            raise ValueError('Workspace artifact changed during inspection')
        digest.update(chunk)
        remaining -= len(chunk)
    if f.read(1):
        raise ValueError('Workspace artifact changed during inspection')
    print('STUDIO_ARTIFACT ' + json.dumps([info.st_size, digest.hexdigest()]))
"""
    result = executor.call("exec", *session, code=probe)
    records = [line.partition(" ")[2] for line in result.splitlines() if line.startswith("STUDIO_ARTIFACT ")]
    if len(records) != 1:
        raise ValueError("Workspace artifact inspection failed")
    receipt = json.loads(records[0])
    if not isinstance(receipt, list) or len(receipt) != 2:
        raise ValueError("Invalid workspace artifact receipt")
    count, digest = receipt
    if (type(count) is not int or not 0 < count <= FETCH_LIMIT or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ValueError("Invalid workspace artifact receipt")
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        partial = Path(folder).resolve() / "received"
        executor.call("download", *session, remote, partial)
        if partial.stat().st_size != count or compute.sha(partial) != digest:
            raise ValueError("Workspace artifact checksum mismatch")
        os.link(partial, destination)
    return {"artifact": name, "bytes": count, "sha256": digest}



def planning_capacity(args, ledger):
    fixed = multi_meter.remaining(ledger)
    if not multi_meter.balance_policy(ledger):
        return fixed
    if multi_meter.unsettled(args.state, ledger):
        return Decimal(0)
    import campaign_binding
    binding = campaign_binding.build(args.state, args)
    reading = multi_meter.observe(ledger, binding, binding.usage(args.state))
    return multi_meter.balance_available(ledger, reading)

def start_background(args):
    ledger = private_ledger(args.state)
    cap = multi_meter.amount(args.batch_cap_cu)
    if not 0 < cap <= 5:
        raise ValueError("Specify a workspace cap between 0 and 5 CU")
    remaining = planning_capacity(args, ledger)
    quote = estimate(args.hardware, min(cap, remaining), args.minutes)
    if cap > remaining or not quote["fits"]:
        raise ValueError("Requested workspace time or CU exceeds the available budget: "
                         + json.dumps(quote, separators=(",", ":")))
    command = [sys.executable, "-B", str(Path(__file__).with_name("campaign.py")),
               "--state", str(args.state), "workspace-start", "--confirm-start",
               "--hardware", args.hardware, "--account", args.account, "--batch-cap-cu", str(cap)]
    if args.minutes is not None:
        command.extend(("--minutes", str(args.minutes)))
    if args.retry_blocked:
        command.append("--retry-blocked")
    if getattr(args, "native_drive", False):
        command.append("--native-drive")
    fd, log = tempfile.mkstemp(prefix="workspace-start-", suffix=".log", dir=args.state)
    try:
        with os.fdopen(fd, "wb") as stream:
            supervisor = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream,
                                          stderr=subprocess.STDOUT, start_new_session=True)
    except OSError:
        Path(log).unlink(missing_ok=True)
        raise
    return {"ok": True, "phase": "start_requested", "supervisor_pid": supervisor.pid,
            "log": log, "account": args.account, "quote": quote}


def route(args):
    import campaign

    if args.action == "workspace-benchmark":
        return gpu_schedule.benchmark(args, route)
    if args.action == "workspace-ue5":
        import ue_stage_control
        return ue_stage_control.command(args)

    state = args.state
    ledger = private_ledger(state)
    if args.action == "workspace-plan":
        cap = planning_capacity(args, ledger)
        if args.batch_cap_cu is not None:
            requested = multi_meter.amount(args.batch_cap_cu)
            if not 0 < requested <= 5:
                raise ValueError("Specify a workspace cap between 0 and 5 CU")
            cap = min(cap, requested)
        return estimate(args.hardware, cap, args.minutes)

    attempt = next(reversed(ledger["attempts"]), {})
    if attempt.get("recipe") != "workspace":
        if args.action != "workspace-status":
            raise ValueError("No matching workspace")
        return {"ok": True, "phase": "idle"}
    rid = attempt["id"]
    if not re.fullmatch("[a-f0-9]{32}", rid) or getattr(args, "id", rid) != rid:
        raise ValueError("No matching workspace")
    runtime = multi_meter.compute_dir(state, ledger, attempt["compute_subject"])
    if args.action == "workspace-drive-confirm":
        route_dir = state / "subject-routes" / ("studio-" + rid)
        link = route_dir / "drive-authorization.url"
        if not link.is_file() or not link.stat().st_size:
            raise ValueError("No current official Drive authorization request")
        ack = route_dir / "drive-authorization.done"
        if os.path.lexists(ack):
            return {"ok": True, "workspace_id": rid, "phase": "confirmation_already_recorded"}
        ack.touch(mode=0o600)
        return {"ok": True, "workspace_id": rid, "phase": "owner_confirmation_recorded",
                "next": "The original official Drive mount continues; verify workspace-status before UE stages."}
    try:
        with campaign.private_state_file(runtime / "job.json") as stream:
            lease = json.load(stream)
    except FileNotFoundError:
        if args.action != "workspace-status":
            raise ValueError("Workspace has no current lease")
        return {"ok": True, "workspace_id": rid, "phase": attempt["state"]}
    if not lease.get("workspace") or lease["campaign_attempt_id"] != rid:
        raise ValueError("Workspace lease identity changed")
    expected_route = state / "subject-routes" / ("studio-" + rid)
    if compute.subject_route(runtime, lease) != expected_route:
        raise ValueError("Workspace account route changed")
    if args.action == "workspace-status":
        reply = {"ok": True, "workspace_id": rid, "phase": lease["phase"],
                 "hardware": lease["hardware"], "cap_cu": lease["budget"]}
        if lease["phase"] == "workspace":
            now = time.time()
            reply.update(idle_timeout_seconds=None, estimated_release_epoch=lease["workspace_deadline"],
                         planned_seconds_left=max(0, int(compute.workspace_seconds_left(lease, now))),
                         metering="degraded" if lease.get("workspace_usage_degraded") else "live")
            if lease.get("workspace_usage_degraded"):
                reply["metering_grace_expires_epoch"] = (
                    lease["workspace_usage_verified_at"] + compute.WORKSPACE_USAGE_GRACE)
        return reply
    if args.action == "workspace-stop":
        # A completed release unlinks job.json. Bind the original route before
        # shutdown so settlement still verifies that route after unlinking.
        import campaign_binding
        try:
            meter = campaign_binding.build(state, SimpleNamespace(action="resume"))
        except (ValueError, OSError):
            # Do not block a verified stop. Settlement must still fail closed.
            meter = None
        env = dict(os.environ, STUDIO_COMPUTE_STATE=str(runtime), STUDIO_SUBJECT_LEASE=str(expected_route))
        proc = subprocess.run([sys.executable, "-B", str(Path(compute.__file__)), "release",
                               "--workspace-id", rid], env=env, capture_output=True, text=True, timeout=85)
        if proc.returncode:
            raise ValueError(proc.stderr.strip())
        reply = {"workspace_id": rid, **json.loads(proc.stdout)}
        if reply.get("phase") == "idle":
            reply.update(reconcile_workspace_release(state, rid, meter))
        return reply

    if lease["phase"] != "workspace" or not lease.get("endpoint"):
        raise ValueError("Workspace is still starting or closing")
    with campaign.private_lock_file(runtime / "operation.lock") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise ValueError("Workspace supervisor stopped; release the original lease")
    if args.action in ("workspace-stage","workspace-blender"):
        return owner_transfer(args,state,rid,runtime,expected_route,lease)
    # Keep owner file access on this terminal surface. MCP never routes here.
    if args.action == "workspace-exec":
        if not args.script.is_file():
            raise ValueError("Expected a trusted local Python file")
        with args.script.open("rb") as stream:
            source = stream.read(65537)
        if not source or len(source) > 65536:
            raise ValueError("Workspace Python input must be 1 to 65536 bytes")
    with campaign.private_lock_file(runtime / "workspace-exec.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        executor = compute.Executor(runtime)
        if (executor.job is None or executor.job["campaign_attempt_id"] != rid
                or executor.job["phase"] != "workspace"
                or compute.subject_route(runtime, executor.job) != expected_route):
            raise ValueError("Workspace lease changed")
        if not executor.locate(executor.call("sessions")):
            raise ValueError("Colab no longer lists the original workspace")
        session = ("-s", lease["name"])
        if args.action == "workspace-fetch":
            result = fetch(executor, session, args.artifact, args.output.absolute())
        else:
            result = {"stdout": executor.call("exec", *session, code=source.decode("utf-8"))}
    return {"ok": True, "workspace_id": rid, **result}

def stop_reconcile(state,rid):
    from argparse import Namespace
    # The ordinary release action independently rechecks the ID and bound route.
    reply=route(Namespace(action="workspace-stop",state=state,id=rid))
    end=time.monotonic()+90
    while True:
        rows=[a for a in private_ledger(state)["attempts"] if a.get("id")==rid]
        if len(rows)!=1:raise ValueError("cannot verify release of original workspace")
        a=rows[0];after=a.get("after") or {}
        if a.get("state")=="released" and after.get("active")==0 and float(after.get("rate",-1))==0:
            return {"workspace_id":rid,"state":"released","active":0,"rate":0}
        if time.monotonic()>=end:raise ValueError("stop requested but release not yet verified; check campaign status for original ID")
        time.sleep(2)

def owner_transfer(args,state,rid,runtime,expected_route,lease):
    import campaign
    import workspace_stage as stage
    import workspace_blender
    # If another terminal owns this lease for an operation, do not release its workspace.
    armed=False
    result={}
    def guard():
        latest=private_ledger(state)["attempts"][-1]
        with campaign.private_state_file(runtime/"job.json") as f:job=json.load(f)
        if (latest.get("id")!=rid or latest.get("recipe")!="workspace" or job.get("name")!="studio-"+rid
                or not job.get("workspace") or job.get("campaign_attempt_id")!=rid or job.get("phase")!="workspace"
                or job.get("endpoint")!=lease.get("endpoint") or job.get("hardware")!=lease.get("hardware")
                or compute.subject_route(runtime,job)!=expected_route or job.get("subject_route_digest")!=lease.get("subject_route_digest")):
            raise ValueError("original workspace identity changed")
        with campaign.private_lock_file(runtime/"operation.lock") as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:pass
            else:raise ValueError("original workspace supervisor is gone")
    try:
        with campaign.private_lock_file(runtime/"workspace-exec.lock") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);guard()
            executor=compute.Executor(runtime)
            if not executor.locate(executor.call("sessions")):raise ValueError("original workspace not listed on its account")
            armed=bool(getattr(args,"release_on_finish",False))
            bridge=stage.Bridge(executor,("-s",lease["name"]),guard)
            if args.action=="workspace-stage":
                result=stage.stage(bridge,runtime,rid,args.input,args.artifact,args.sha256)
            else:result=workspace_blender.render(bridge,runtime,rid,args)
    finally:
        if armed:
            release=stop_reconcile(state,rid)
            result["release"]=release
    return result
