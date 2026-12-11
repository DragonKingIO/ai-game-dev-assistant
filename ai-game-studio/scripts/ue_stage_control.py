"""Owner-side RC6 workspace adapter for independent, resumable UE5 stages.

Run from the candidate's ai-game-studio/scripts directory with compatible Python.
This script stages the complete worker before any stage is dispatched. It does
not allocate a workspace and never stops one except for explicit `stop-workspace`.
"""
import argparse
import contextlib
import hashlib
import fcntl
import inspect
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import time
import zipfile

import compute
import workspace_cli
import workspace_stage


HERE = Path(__file__).resolve().parent
WORKER = HERE.parent / "unreal"
DEPLOYMENT = ("ue_stage_control.py", "ue_staged_job.py", "ue_supervisor.py",
              "trusted_job.py", "probe.py", "sysdeps_runner.py", "dev_cache.py")
REMOTE = WORKER / "remote.py"
DEFAULT_WORKER = "/content/studio-{}/ue-staged/src/ue_staged_job.py"
WORKER_STATE = "ue5-active-worker.json"
ENGINE = "UE5ColabLab/engine/Linux_Unreal_Engine_5.8.4.zip"
PROJECT = "UE5ColabLab/project/CityCircuit-final.tgz"
OUTPUT_DRIVE = "UE5ColabLab/staged-results"
STAGE_CHOICES = ("sysdeps", "user", "restore", "editor", "editor-control", "screenshot-low",
                 "screenshot-1080", "blueprint", "pie", "compile-cold", "compile-unchanged",
                 "compile-edited", "package", "game", "persist", "cache-save", "cache-restore")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package(folder):
    for name in DEPLOYMENT:
        source = HERE / name if name == "ue_stage_control.py" else WORKER / name
        if not source.is_file():
            raise ValueError("Incomplete staged worker deployment: " + name)
    sources = {name: HERE / name if name == "ue_stage_control.py" else WORKER / name
               for name in DEPLOYMENT}
    sources["remote.py"] = REMOTE
    content = hashlib.sha256()
    for name, source in sorted(sources.items()):
        content.update(name.encode("ascii") + b"\0" + source.read_bytes() + b"\0")
    output = folder / ("ue5-staged-worker-" + content.hexdigest()[:16] + ".zip")
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in DEPLOYMENT:
            archive.write(sources[name], name)
        archive.write(REMOTE, "remote.py")
    return output, digest(output)


def owner(state, rid, action, **values):
    from argparse import Namespace
    return workspace_cli.route(Namespace(state=Path(state).resolve(), id=rid, action=action, **values))


def command(args):
    """Dispatch from studio.py's normal campaign command, including allocation."""
    if args.action == "workspace-ue5":
        args.action = args.ue5_action
        return main(args)
    return owner(args.state, args.id, args.action)


def remote_code(path, data):
    return (path.read_text() + "\nDATA = json.loads(" + repr(json.dumps(data)) + ")\n"
            + "try:\n"
            + "    _ags_result = main(DATA)\n"
            + "except Exception as _ags_error:\n"
            + "    import traceback\n"
            + "    print('AGS_STAGE_ERROR ' + json.dumps({'type': type(_ags_error).__name__, "
            + "'error': str(_ags_error), 'traceback': traceback.format_exc()}))\n"
            + "    raise\n"
            + "print('AGS_STAGE_JSON ' + json.dumps(_ags_result))\n")


def call(state, rid, path, data, bridge=None):
    source = remote_code(path, data)
    started = time.monotonic()
    if bridge is None:
        with tempfile.TemporaryDirectory(prefix="ue-stage-owner-") as folder:
            script = Path(folder) / "dispatch.py"
            script.write_text(source)
            stdout = owner(state, rid, "workspace-exec", script=script)["stdout"]
    else:
        # prepare() already owns workspace-exec.lock. Do not re-enter route().
        # Send the small controller over the same exec channel as other stages.
        bridge.left()
        stdout = bridge.e.call("exec", *bridge.session, code=source)
    lines = [line[15:] for line in stdout.splitlines()
             if line.startswith("AGS_STAGE_JSON ")]
    if len(lines) != 1:
        failures = [line.removeprefix("AGS_STAGE_ERROR ") for line in stdout.splitlines()
                    if line.startswith("AGS_STAGE_ERROR ")]
        if len(failures) == 1:
            failure = json.loads(failures[0])
            raise RuntimeError(f"Remote {data['action']} failed ({failure['type']}): {failure['error']}")
        raise RuntimeError("Stage did not return one machine-readable result")
    reply = json.loads(lines[0])
    reply["owner_elapsed_s"] = time.monotonic() - started
    return reply


class Guard:
    def __init__(self, state, rid, runtime, route, lease):
        self.state, self.rid = state, rid
        self.runtime, self.route, self.lease = runtime, route, lease

    def __call__(self):
        ledger = workspace_cli.private_ledger(self.state)
        attempt = ledger["attempts"][-1]
        with (self.runtime / "job.json").open() as stream:
            job = json.load(stream)
        if (attempt.get("id") != self.rid or attempt.get("recipe") != "workspace"
                or job.get("name") != "studio-" + self.rid or not job.get("workspace")
                or job.get("campaign_attempt_id") != self.rid or job.get("phase") != "workspace"
                or job.get("endpoint") != self.lease["endpoint"]
                or job.get("hardware") != self.lease["hardware"]
                or job.get("subject_route_digest") != self.lease["subject_route_digest"]
                or compute.subject_route(self.runtime, job) != self.route):
            raise ValueError("Original workspace identity changed")
        import campaign
        import fcntl
        with campaign.private_lock_file(self.runtime / "operation.lock") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            raise ValueError("Original workspace supervisor has stopped")


def prepare(args, folder):
    archive, sha = package(folder)
    # The transferred ZIP is the immutable source of the worker inventory.
    # Local candidate files may change while the transfer is running.
    with zipfile.ZipFile(archive) as bundle:
        worker_hashes = {name: hashlib.sha256(bundle.read(name)).hexdigest()
                         for name in DEPLOYMENT + ("remote.py",)}
    state = args.state.resolve()
    ledger = workspace_cli.private_ledger(state)
    attempt = ledger["attempts"][-1]
    if attempt.get("id") != args.id or attempt.get("recipe") != "workspace":
        raise ValueError("The requested workspace is not the current owned workspace")
    runtime = workspace_cli.multi_meter.compute_dir(state, ledger, attempt["compute_subject"])
    lease = json.loads((runtime / "job.json").read_text())
    route = state / "subject-routes" / ("studio-" + args.id)
    guard = Guard(state, args.id, runtime, route, lease)
    executor = compute.Executor(runtime)
    if not executor.locate(executor.call("sessions")):
        raise ValueError("Original workspace is not listed on its account")
    import campaign
    with campaign.private_lock_file(runtime / "workspace-exec.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        bridge = workspace_stage.Bridge(executor, ("-s", lease["name"]), guard)
        receipt = workspace_stage.stage(bridge, runtime, args.id, archive, archive.name, sha,
                                        internal=False)
        reply = call(state, args.id, REMOTE, {
            "action": "unpack", "run_id": args.id, "archive_sha256": sha, "archive": archive.name,
            "worker_sha256": worker_hashes,
        }, bridge=bridge)
        remote_source = checked_worker_path(args.id, reply["path"])
        reply["handoff"] = call(state, args.id, REMOTE,
                                {"action": "prepare-deployment", "run_id": args.id,
                                 "path": str(remote_source), "files": DEPLOYMENT + ("remote.py",)},
                                bridge=bridge)
        active = state / "subject-routes" / ("studio-" + args.id) / WORKER_STATE
        record = {"workspace_id": args.id, "path": reply["path"], "worker_sha256": worker_hashes}
        temporary = active.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, indent=2, sort_keys=True))
        temporary.chmod(0o600)
        os.replace(temporary, active)
        return {"deployment": receipt, "worker_sha256": sha, "remote": reply}


def worker_path(state, rid):
    path = state / "subject-routes" / ("studio-" + rid) / WORKER_STATE
    return str(remote_worker_path(state, rid) / "ue_staged_job.py")


def remote_worker_path(state, rid):
    path = state / "subject-routes" / ("studio-" + rid) / WORKER_STATE
    with path.open("rb") as stream:
        record = json.load(stream)
    if record.get("workspace_id") != rid:
        raise ValueError("Active staged worker belongs to another workspace")
    return checked_worker_path(rid, record.get("path", ""))


def checked_worker_path(rid, value):
    source = PurePosixPath(value)
    expected = PurePosixPath("/content") / ("studio-" + rid) / "ue-staged" / source.name
    if (source != expected
            or not source.name.startswith("src-")):
        raise ValueError("Active staged worker path is unsafe")
    return source


def read_resume(path, artifact):
    if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
        raise ValueError("Missing or unsafe fetch resume receipt")
    receipt = json.loads(path.read_text())
    if receipt.get("artifact") != artifact or receipt.get("version") != 1:
        raise ValueError("Fetch receipt belongs to another artifact")
    return receipt


def fetch(args):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", args.artifact):
        raise ValueError("Expected one workspace artifact basename")
    if not 1 <= args.limit <= (32 << 20) or args.offset < 0:
        raise ValueError("Invalid fetch range")
    if not args.output.parent.is_dir() or os.path.lexists(args.output):
        raise ValueError("Fetch output must be a new file in an existing directory")
    partial = args.output.with_name(args.output.name + ".part")
    resume = args.output.with_name(args.output.name + ".resume.json")
    if args.offset:
        checkpoint = read_resume(resume, args.artifact)
        if (checkpoint["next_offset"] != args.offset
                or not partial.is_file() or partial.is_symlink() or partial.stat().st_nlink != 1
                or partial.stat().st_size != args.offset):
            raise ValueError("Fetch offset or partial file does not match its resume receipt")
        if digest(partial) != checkpoint["partial_sha256"]:
            raise ValueError("Partial artifact differs from the verified resume receipt")
    elif os.path.lexists(partial) or os.path.lexists(resume):
        raise FileExistsError("A previous fetch must resume at its recorded next offset")
    with tempfile.TemporaryDirectory(prefix="ue-stage-fetch-") as folder:
        folder = Path(folder)
        source = folder / "part"
        remote = compute.remote({"name": "studio-" + args.id})
        code = ("from pathlib import Path\nimport json\n"
                f"p=Path({remote!r})/{args.artifact!r}\n"
                f"offset={args.offset}; limit={min(args.limit, 32 << 20)}\n"
                "import hashlib,os,stat\n"
                "with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:\n"
                "    info=os.fstat(f.fileno())\n"
                "    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1: raise ValueError('Unsafe artifact')\n"
                "    size=info.st_size\n"
                "    if size < 1 or not 0 <= offset <= size: raise ValueError('Invalid artifact range')\n"
                "    complete=hashlib.file_digest(f,'sha256').hexdigest()\n"
                "    f.seek(offset); block=f.read(min(limit,size-offset))\n"
                "    part=p.with_name('ue-stage-part-'+str(offset)+'-'+str(size)+'.download')\n"
                "    part.write_bytes(block)\n"
                "print('AGS_STAGE_JSON '+json.dumps({'bytes':len(block),'size':size,'offset':offset,"
                "'artifact_sha256':complete,'part':part.name,"
                "'sha256':__import__('hashlib').sha256(block).hexdigest()}))\n")
        script = folder / "read.py"
        script.write_text(code)
        reply = owner(args.state, args.id, "workspace-exec", script=script)
        lines = [line[15:] for line in reply["stdout"].splitlines()
                 if line.startswith("AGS_STAGE_JSON ")]
        if len(lines) != 1:
            raise RuntimeError("Artifact range could not be inspected")
        receipt = json.loads(lines[0])
        if receipt["bytes"]:
            got = owner(args.state, args.id, "workspace-fetch", artifact=receipt["part"],
                        output=source)
            if (got["bytes"] != receipt["bytes"] or got["sha256"] != receipt["sha256"]):
                raise ValueError("Artifact range digest differs from inspection")
            with partial.open("r+b" if partial.exists() else "xb") as out:
                out.seek(args.offset)
                out.write(source.read_bytes())
                out.flush()
                os.fsync(out.fileno())
        if args.offset and receipt["artifact_sha256"] != checkpoint["artifact_sha256"]:
            raise ValueError("Remote artifact changed during a resumed fetch")
        receipt.update(next_offset=args.offset + receipt["bytes"], output=str(args.output),
                       complete=args.offset + receipt["bytes"] == receipt["size"])
        if receipt["complete"]:
            if digest(partial) != receipt["artifact_sha256"]:
                raise ValueError("Complete artifact checksum mismatch")
            os.link(partial, args.output)
            partial.unlink()
            resume.unlink(missing_ok=True)
        else:
            checkpoint = {"version": 1, "artifact": args.artifact, "size": receipt["size"],
                          "artifact_sha256": receipt["artifact_sha256"],
                          "next_offset": receipt["next_offset"], "partial_sha256": digest(partial)}
            temporary = resume.with_suffix(".tmp")
            temporary.write_text(json.dumps(checkpoint, indent=2))
            temporary.chmod(0o600)
            os.replace(temporary, resume)
            receipt["resume"] = str(resume)
        return receipt


def stop_owned_editor(args):
    reply = call(args.state, args.id, REMOTE,
                 {"action": "stop", "run_id": args.id})
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        latest = call(args.state, args.id, REMOTE,
                      {"action": "latest", "run_id": args.id, "stage": "editor"})
        if latest.get("editor", {}).get("state") == "exited":
            return {"stop": reply, "editor": latest["editor"]}
        time.sleep(1)
    raise TimeoutError("Editor stop was requested but the supervisor has not recorded its exit")


def ensure_editor(args):
    latest = call(args.state, args.id, REMOTE,
                  {"action": "latest", "run_id": args.id, "stage": "editor"})
    record = latest.get("editor") or {}
    command = latest.get("command") or {}
    tool = "capture_low" if args.name == "screenshot-low" else "capture_boulevard"
    dimensions = (640, 360) if tool == "capture_low" else (1920, 1080)
    if record.get("state") == "running":
        if (command.get("tool"), command.get("width"), command.get("height")) == (tool, *dimensions):
            return latest
        record = stop_owned_editor(args)["editor"]
    if command and record.get("state") != "exited":
        raise RuntimeError("Previous editor has no terminal process record")
    data = {"run_id": args.id, "worker": worker_path(args.state, args.id),
            "action": "launch", "stage": "editor", "gpu": args.gpu, "engine": args.engine,
            "project": args.project, "timeout": args.timeout, "output": args.output_drive,
            "editor_capture": tool}
    reply = call(args.state, args.id, REMOTE, data)
    result = wait_stage(args, reply)
    status = result.get("status") or {}
    if status.get("status") != "passed":
        error = status.get("error") or f"worker exit {result.get('worker', {}).get('returncode')}"
        raise RuntimeError(f"Editor startup attempt {reply['attempt']} failed: {error}")
    return result


def wait_stage(args, reply):
    attempt = reply.get("attempt")
    if not attempt:
        raise RuntimeError("The remote stage did not return an attempt ID")
    deadline = time.monotonic() + args.timeout + 150
    transient_errors = 0
    while time.monotonic() < deadline:
        try:
            result = call(args.state, args.id, REMOTE, {
                "action": "outcome", "run_id": args.id, "attempt": attempt})
        except (BlockingIOError, compute.TransientTransport):
            transient_errors += 1
            if transient_errors >= 4:
                raise RuntimeError("Stage polling interrupted; resume with poll --attempt " + attempt)
            time.sleep(5)
            continue
        transient_errors = 0
        worker = result.get("worker") or {}
        if worker.get("state") == "exited" or result.get("status", {}).get("status") in ("passed", "failed"):
            return result
        time.sleep(5)
    raise TimeoutError("Stage is still running or its terminal receipt is unavailable; "
                       "resume with poll --attempt " + attempt)


def configure_parser(parser):
    sub = parser.add_subparsers(dest="ue5_action", required=True)
    for name in ("prepare", "stage", "launch", "status", "poll", "editor-control",
                 "stop-editor", "fetch"):
        action = sub.add_parser(name)
        action.add_argument("--id", required=True)
        if name in ("stage", "launch", "editor-control"):
            action.add_argument("--name", choices=STAGE_CHOICES,
                                required=name != "editor-control")
            action.add_argument("--gpu", choices=("L4", "T4"), default="L4")
            action.add_argument("--engine", default=ENGINE)
            action.add_argument("--project", default=PROJECT)
            action.add_argument("--output-drive", default=OUTPUT_DRIVE)
            action.add_argument("--timeout", type=int, default=3600)
            action.add_argument("--build-archive", help="Private Drive build path, relative to MyDrive")
            action.add_argument("--build-sha256")
            action.add_argument("--build-size", type=int)
            action.add_argument("--cache-archive", help="Private Drive cache path, relative to MyDrive")
            action.add_argument("--cache-sha256")
        if name == "poll":
            action.add_argument("--attempt", required=True)
        if name == "fetch":
            action.add_argument("--artifact", required=True)
            action.add_argument("--output", type=Path, required=True)
            action.add_argument("--offset", type=int, default=0)
            action.add_argument("--limit", type=int, default=32 << 20)


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "stage", "launch", "status", "poll", "editor-control",
                                           "stop-editor", "fetch", "stop-workspace"))
    parser.add_argument("--state", type=Path, default=Path.home() / ".local/state/ai-game-studio/campaign")
    parser.add_argument("--id", required=True)
    parser.add_argument("--name", choices=STAGE_CHOICES)
    parser.add_argument("--attempt")
    parser.add_argument("--gpu", choices=("L4", "T4"), default="L4")
    parser.add_argument("--engine", default=ENGINE)
    parser.add_argument("--project", default=PROJECT)
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--output-drive", default=OUTPUT_DRIVE)
    parser.add_argument("--artifact")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=32 << 20)
    parser.add_argument("--build-archive")
    parser.add_argument("--build-sha256")
    parser.add_argument("--build-size", type=int)
    parser.add_argument("--cache-archive")
    parser.add_argument("--cache-sha256")
    args = args or parser.parse_args()
    if not hasattr(args, "action"):
        args.action = args.ue5_action
    if getattr(args, "timeout", 3600) <= 0:
        parser.error("Stage timeout must be positive")
    if not re.fullmatch(r"[0-9a-f]{32}", args.id):
        parser.error("Expected the owned workspace ID")
    build = {key: getattr(args, key, None) for key in ("build_archive", "build_sha256", "build_size")}
    if any(value is not None for value in build.values()) and (
            getattr(args, "name", None) != "game" or not all(build.values())
            or not re.fullmatch(r"[0-9a-f]{64}", build["build_sha256"])
            or not 0 < build["build_size"] <= 32 << 30):
        parser.error("A Drive build requires the game stage, relative path, SHA-256 and byte count")
    cache_archive = getattr(args, "cache_archive", None)
    cache_sha256 = getattr(args, "cache_sha256", None)
    if getattr(args, "name", None) == "cache-restore":
        if not cache_archive or not re.fullmatch(r"[0-9a-f]{64}", cache_sha256 or ""):
            parser.error("Cache restore requires a Drive path and SHA-256")
    elif cache_archive is not None or cache_sha256 is not None:
        parser.error("Cache inputs apply only to cache-restore")
    if args.action == "fetch":
        if not args.artifact or not args.output:
            parser.error("fetch requires --artifact and --output")
        return fetch(args)
    if args.action == "stop-workspace":
        return owner(args.state, args.id, "workspace-stop")
    if args.action == "stop-editor":
        return stop_owned_editor(args)
    with tempfile.TemporaryDirectory(prefix="ue-stage-deploy-") as folder:
        if args.action == "prepare":
            return prepare(args, Path(folder))
        data = {"run_id": args.id, "worker": worker_path(args.state, args.id)}
        if args.action == "status":
            data.update(action="status")
        elif args.action == "poll":
            if not args.attempt:
                parser.error("poll requires --attempt")
            data.update(action="outcome", attempt=args.attempt)
        elif args.action == "editor-control":
            args.name = "editor-control"
        if args.action in ("stage", "launch", "editor-control"):
            if args.name in ("screenshot-low", "screenshot-1080", "blueprint", "pie", "editor-control"):
                ensure_editor(args)
        if args.action in ("stage", "launch", "editor-control"):
            if not args.name:
                parser.error("This action requires --name")
            # A worker may legitimately run for an hour. Launch it remotely and
            # poll its independently persisted status rather than hold one exec
            # RPC open until the CLI's idle timeout aborts the owner command.
            data.update(action="launch" if args.action in ("stage", "launch") else "run", stage=args.name,
                        gpu=args.gpu, engine=args.engine, project=args.project, timeout=args.timeout,
                        output=args.output_drive)
            if build["build_archive"]:
                data.update(build)
            if cache_archive:
                data.update(cache_archive=cache_archive, cache_sha256=cache_sha256)
        reply = call(args.state, args.id, REMOTE, data)
        if args.action != "stage":
            return reply
        return wait_stage(args, reply)


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
