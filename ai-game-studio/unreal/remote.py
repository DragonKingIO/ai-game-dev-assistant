"""Dispatch one staged operation inside an already-owned RC6 workspace."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def root(run_id):
    if len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id):
        raise ValueError("Invalid workspace identity")
    return Path("/content/studio-" + run_id)


def unpack(config):
    base = root(config["run_id"])
    import re
    name = config.get("archive", "ue5-staged-worker.zip")
    if not isinstance(name, str) or not re.fullmatch(r"ue5-staged-worker(?:-[0-9a-f]{16})?\.zip", name):
        raise ValueError("Invalid staged worker archive name")
    archive = base / name
    if sha256(archive) != config["archive_sha256"]:
        raise ValueError("Staged deployment checksum mismatch")
    target = base / "ue-staged"
    target.mkdir(mode=0o700, exist_ok=True)
    content = hashlib.sha256(config["archive_sha256"].encode("ascii"))
    for filename, expected in sorted(config["worker_sha256"].items()):
        content.update(filename.encode("ascii") + b"\0" + expected.encode("ascii") + b"\0")
    source = target / ("src-" + content.hexdigest()[:16])
    if not source.exists():
        with tempfile.TemporaryDirectory(dir=target) as temporary, zipfile.ZipFile(archive) as bundle:
            prepared = Path(temporary) / "worker"
            prepared.mkdir(mode=0o700)
            for name, expected in config["worker_sha256"].items():
                if not re.fullmatch(r"[a-zA-Z0-9_]+\.py", name):
                    raise ValueError("Invalid staged worker filename")
                data = bundle.read(name)
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError("Unpacked worker checksum mismatch")
                path = prepared / name
                path.write_bytes(data)
                path.chmod(0o700)
            prepared.rename(source)
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Unsafe staged worker directory")
    for name, expected in config["worker_sha256"].items():
        if not re.fullmatch(r"[a-zA-Z0-9_]+\.py", name):
            raise ValueError("Invalid staged worker filename")
        path = source / name
        if path.is_symlink() or not path.is_file() or sha256(path) != expected:
            raise ValueError("Existing staged worker differs from this deployment: " + name)
    return {"deployed": sorted(config["worker_sha256"]), "path": str(source)}


def execute(config, background):
    base = root(config["run_id"])
    worker = Path(config["worker"]).parent
    if worker.parent != base / "ue-staged" or not worker.name.startswith("src-"):
        raise ValueError("Stage does not use a verified content-bound deployment")
    if str(worker) not in sys.path:
        sys.path.insert(0, str(worker))
    stages = base / "stages" / config["stage"]
    stages.mkdir(parents=True, exist_ok=True)
    marker = base / "ue-staged-start.json"
    if marker.exists() and json.loads(marker.read_text()).get("run_id") != config["run_id"]:
        raise ValueError("Worker workspace identity mismatch")
    argv = [sys.executable, "-B", str(worker / "ue_staged_job.py"), config["stage"],
            config["run_id"], "--worker", str(worker / "trusted_job.py"),
            "--gpu", config["gpu"], "--engine", config["engine"], "--project", config["project"],
            "--timeout", str(config["timeout"]), "--output", config["output"]]
    if config.get("build_archive"):
        argv += ["--build-archive", config["build_archive"], "--build-sha256", config["build_sha256"],
                 "--build-size", str(config["build_size"])]
    if config.get("cache_archive"):
        argv += ["--cache-archive", config["cache_archive"], "--cache-sha256", config["cache_sha256"]]
    if config["stage"] == "editor":
        mode = config.get("editor_capture", "capture_boulevard")
        dimensions = {"capture_low": (640, 360), "capture_boulevard": (1920, 1080)}
        width, height = dimensions[mode]
        argv += ["--tool", mode, "--width", str(width), "--height", str(height)]
    elif config["stage"] in ("editor-control", "screenshot-1080"):
        argv += ["--tool", "capture_boulevard", "--width", "1920", "--height", "1080"]
    elif config["stage"] == "screenshot-low":
        argv += ["--tool", "capture_low"]
    if background:
        # A unique attempt path avoids coupling launch to the first status RPC.
        import uuid
        from ue_supervisor import atomic_json, launch
        attempt = uuid.uuid4().hex[:12]
        if config["stage"] == "editor":
            argv += ["--attempt", attempt]
        directory = base / "attempts" / attempt
        directory.mkdir(mode=0o700, parents=True)
        (stages / attempt).symlink_to(directory, target_is_directory=True)
        atomic_json(stages / "latest.json", {"attempt": attempt, "pending": True})
        record = launch(argv, base, directory / "exit.json", directory / "process.log")
        return {"stage": config["stage"], "attempt": attempt,
                "supervised": True, "worker": record}
    result = subprocess.run(argv, cwd=worker, timeout=config["timeout"] + 120,
                            capture_output=True, text=True)
    latest = stages / "latest.json"
    if result.returncode and not latest.exists():
        (stages / "process.log").write_text(result.stdout + result.stderr)
    if latest.exists():
        attempt = json.loads(latest.read_text())["attempt"]
        status = json.loads((stages / attempt / "status.json").read_text())
    else:
        status = {"status": "missing", "stdout": result.stdout[-4000:], "stderr": result.stderr[-4000:]}
    return {"stage": config["stage"], "attempt": attempt if latest.exists() else None,
            "returncode": result.returncode, "status": status}


def outcome(config):
    directory = root(config["run_id"]) / "stages"
    if config.get("stage") is not None:
        matches = [directory / config["stage"] / config["attempt"]]
    else:
        matches = list(directory.glob("*/" + config["attempt"]))
    if len(matches) != 1 or not matches[0].is_symlink():
        raise ValueError("Stage attempt is not uniquely identified")
    resolved = {match.resolve(strict=True) for match in matches}
    if len(resolved) != 1:
        raise ValueError("Stage attempt is not uniquely identified")
    directory = resolved.pop()
    attempts = (root(config["run_id"]) / "attempts").resolve(strict=True)
    if directory.parent != attempts or not directory.is_dir():
        raise ValueError("Stage attempt escapes the owned workspace")
    terminal = directory / "exit.json"
    result = {"attempt": config["attempt"], "directory": str(directory)}
    if terminal.exists():
        result["worker"] = json.loads(terminal.read_text())
    status = directory / "status.json"
    if status.is_file():
        result["status"] = json.loads(status.read_text())
    elif result.get("worker", {}).get("state") == "exited":
        log = directory / "process.log"
        if log.is_file():
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 4096))
                result["process_log_tail"] = stream.read().decode(errors="replace")
    return result


def status(config):
    reply = {"run_id": config["run_id"], "stages": []}
    base = root(config["run_id"]) / "stages"
    for latest in sorted(base.glob("*/latest.json")):
        directory = latest.parent / json.loads(latest.read_text())["attempt"]
        if (directory / "status.json").is_file():
            reply["stages"].append(json.loads((directory / "status.json").read_text()))
    return reply


def main(config):
    if config.get("run_id") is None:
        raise ValueError("Workspace identity is required")
    root(config["run_id"])
    action = config.get("action")
    if action == "unpack":
        return unpack(config)
    if action == "prepare-deployment":
        import pwd
        import shutil
        base = root(config["run_id"])
        source = Path(config["path"])
        if (source.parent != base / "ue-staged" or not source.name.startswith("src-")
                or source.is_symlink() or not source.is_dir()):
            raise ValueError("Unsafe deployment handoff")
        if os.getuid() != 0:
            raise ValueError("Deployment handoff requires root")
        try:
            user = pwd.getpwnam("ue5lab")
        except KeyError:
            # The user stage performs this handoff on a new workspace.
            return {"path": str(source), "state": "pending_user_stage"}
        for directory in (base / "ue-staged", source):
            if directory.is_symlink() or not directory.is_dir():
                raise ValueError("Unsafe deployment directory")
            shutil.chown(directory, user.pw_name, user.pw_gid)
            directory.chmod(0o700)
        for name in config["files"]:
            path = source / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("Unsafe deployed worker file")
            shutil.chown(path, user.pw_name, user.pw_gid)
            path.chmod(0o700)
        return {"path": str(source), "uid": user.pw_uid, "mode": "0700"}
    if action == "run":
        return execute(config, False)
    if action == "launch":
        return execute(config, True)
    if action == "outcome":
        return outcome(config)
    if action == "status":
        return status(config)
    if action == "latest":
        parent = root(config["run_id"]) / "stages" / config["stage"]
        latest = parent / "latest.json"
        if not latest.is_file():
            return {"stage": config["stage"], "worker": None}
        attempt = json.loads(latest.read_text())["attempt"]
        result = outcome({"run_id": config["run_id"], "stage": config["stage"], "attempt": attempt})
        command = parent / attempt / "command.json"
        if command.is_file():
            result["command"] = json.loads(command.read_text())
        editor_exit = parent / attempt / "editor-exit.json"
        if config["stage"] == "editor" and editor_exit.is_file():
            result["editor"] = json.loads(editor_exit.read_text())
        return result
    if action == "stop":
        from ue_supervisor import stop
        base = root(config["run_id"])
        latest = base / "stages/editor/latest.json"
        if not latest.is_file():
            return {"editor": "not_started"}
        directory = latest.parent / json.loads(latest.read_text())["attempt"]
        return {"editor": stop(directory / "editor-exit.json")}
    raise ValueError("Unsupported staged action")
