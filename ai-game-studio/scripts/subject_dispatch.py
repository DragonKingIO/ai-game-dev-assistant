"""Private owner-side bridge for the compute executor. No public dispatch API."""
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import stat
import subprocess
import sys

HERE = Path(__file__).resolve().parent
import profiles
from account_read import check_pin, subject_digest

ISSUER = "https://accounts.google.com"
ROUTE = "lease-route.json"
NAME = r"studio-[0-9a-f]{32}"
OFFICIAL_PYTHON = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/share/uv/tools/google-colab-cli/bin/python3"


def validate(row):
    if set(row) != {"name", "id", "route", "iss", "subject_key", "registry"}:
        raise ValueError("invalid lease route")
    if not re.fullmatch(NAME, row["name"]) or row["iss"] != ISSUER or not re.fullmatch(r"[0-9a-f]{64}", row["subject_key"]):
        raise ValueError("invalid lease identity")
    if not Path(row["registry"]).is_absolute():
        raise ValueError("invalid registry")
    profiles.credential_slot(row["id"], row["route"])


def bind(root, name, registry, registration_id, route, issuer, subject):
    return bind_digest(root, name, registry, registration_id, route, subject_digest(issuer, subject))


def bind_digest(root, name, registry, registration_id, route, key):
    """Reserve an unused lease home from a trusted, already approved job snapshot."""
    root, registry = Path(root).absolute(), Path(registry).absolute()
    if root == registry:
        raise ValueError("separate registry and lease directories required")
    row = dict(name=name, id=registration_id, route=route, iss=ISSUER, subject_key=key, registry=str(registry))
    validate(row)
    with profiles.directory_lock(registry) as reg:
        if {"id": registration_id, "route": route} not in profiles.load(reg)["accounts"].values():
            raise ValueError("registration changed")
        check_pin(reg, "subject-" + registration_id, key, False)
        with profiles.directory_lock(root) as parent:
            os.mkdir(name, 0o700, dir_fd=parent)
            home = root / name
            with profiles.directory_lock(home) as fd:
                os.mkdir("cli-home", 0o700, dir_fd=fd)
                private = os.open(ROUTE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
                with os.fdopen(private, "w") as out:
                    json.dump(row, out)
                    out.flush()
                    os.fsync(out.fileno())
                os.fsync(fd)
            os.fsync(parent)
    return home


def read_route(fd, home):
    raw = os.open(ROUTE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(raw, "rb") as src:
        st = os.fstat(raw)
        if (not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600 or
                st.st_uid != os.getuid() or st.st_nlink != 1 or not 0 < st.st_size <= 8192):
            raise ValueError("unsafe lease route")
        row = json.loads(src.read(8193))
    validate(row)
    if row["name"] != home.name:
        raise ValueError("lease name mismatch")
    return row


def fingerprint(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def snapshot(home):
    with profiles.directory_lock(home) as fd:
        return fingerprint(read_route(fd, Path(home)))


def check_args(name, args):
    if args in (["usage"], ["sessions"]):
        return
    if len(args) < 3 or args[1:3] != ["-s", name]:
        raise ValueError("expected the bound session")
    cmd, tail = args[0], args[3:]
    if cmd == "new" and tail in ([], ["--gpu", "L4"], ["--gpu", "T4"], ["--gpu", "A100"], ["--gpu", "H100"], ["--gpu", "G4"]):
        return
    if (cmd == "stop" and not tail) or (cmd == "drivemount" and tail == ["/content/drive"]):
        return
    if (cmd == "rebind" and tail == [os.environ.get("STUDIO_RECOVER_ENDPOINT")]
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,127}", tail[0] or "")):
        return
    if cmd == "exec" and len(tail) == 2 and tail[0] == "--timeout":
        seconds = float(tail[1])
        if math.isfinite(seconds) and seconds > 0:
            return
    if cmd in ("upload", "download") and len(tail) == 2:
        local, remote = tail if cmd == "upload" else reversed(tail)
        if Path(local).is_absolute() and str(PurePosixPath(remote).parent) == "/content/" + name:
            if remote == str(PurePosixPath(remote)) and PurePosixPath(remote).name not in (".", ".."):
                return
    raise ValueError("unsupported compute operation")


# Local wall allowance for exec: worker auth + kernel websocket setup (+ one preamble reconnect).
# The remote idle limit (--timeout) is unchanged.
EXEC_CONNECT_ALLOWANCE = 50


def invoke(home, args, timeout, code=None, *, route_digest=None):
    """Return CompletedProcess with compute.cli's existing stdout/error protocol."""
    home = Path(home).absolute()
    argv = list(map(str, args))
    check_args(home.name, argv)
    if code and argv[0] != "exec":
        raise ValueError("stdin code is only valid for exec")
    private = home / "cli-home"
    env = dict(CFFIXED_USER_HOME=pwd.getpwuid(os.getuid()).pw_dir, HOME=str(private), XDG_CONFIG_HOME=str(private / "config"),
               XDG_CACHE_HOME=str(private / "cache"), PATH="/usr/bin:/bin", NO_COLOR="1",
               BROWSER="/usr/bin/false", COLAB_CLI_ASSIGN_RETRIES="0", COLAB_CLI_REQUEST_TIMEOUT="15", REQUEST_TIMEOUT="20")
    # GPU assignment POST can outlive the ordinary 15 s polling timeout.
    # Allow one response within the existing outer deadline, never repeat the POST.
    if argv[0] == "new" and argv[3:4] == ["--gpu"]:
        env["COLAB_CLI_REQUEST_TIMEOUT"] = str(max(1, min(125 if timeout > 90 else 65, int(timeout) - 10)))
    if route_digest is None:
        route_digest = snapshot(home)
    command = [str(OFFICIAL_PYTHON), "-I", "-B", str(HERE / "subject_worker.py"),
               str(home), route_digest, *argv]
    if (argv[0] == "drivemount" and os.environ.get("STUDIO_INTERACTIVE_DRIVE") == "1"
            and not os.environ.get("STUDIO_MCP_JOB_ID")):
        env["STUDIO_INTERACTIVE_DRIVE"] = "1"
        env["REQUEST_TIMEOUT"] = "25"
        job_path = home.parent.parent / "compute" / "job.json"
        if not job_path.is_file():
            from glob import glob
            candidates = glob(str(home.parent.parent / "compute-*/job.json"))
            if len(candidates) == 1:
                job_path = Path(candidates[0])
        if job_path.is_file():
            job = json.loads(job_path.read_text())
            if (job.get("name") != home.name or not job.get("workspace")
                    or job.get("campaign_attempt_id") != home.name.removeprefix("studio-")
                    or not isinstance(job.get("endpoint"), str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,127}", job["endpoint"])):
                raise ValueError("current workspace endpoint is unavailable")
            env["STUDIO_WORKSPACE_ENDPOINT"] = job["endpoint"]
        if os.environ.get("STUDIO_DRIVE_LOCAL_PAGE") == "1":
            env["STUDIO_DRIVE_LOCAL_PAGE"] = "1"
        from drive_consent import mount
        return mount(command, env, home, timeout, capture_prompt=True)
    return subprocess.run(command, input=code or "", text=True, capture_output=True,
                          timeout=timeout + (EXEC_CONNECT_ALLOWANCE if argv[0] == "exec" else 0), env=env, start_new_session=True)
