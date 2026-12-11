#!/usr/bin/env python3
"""Manage the user's loopback MCP LaunchAgent. Use --help for local configuration."""
import sys
if sys.version_info < (3, 12) and __name__ == "__main__":  # ai-game-studio interpreter selection
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    for _dir in (_here, os.path.join(_here, 'scripts'), os.path.join(os.path.dirname(_here), 'scripts')):
        if os.path.isfile(os.path.join(_dir, '_pyguard.py')):
            sys.path.insert(0, _dir)
            import _pyguard
            _pyguard.ensure()
            break
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from mcp_server import HTTPServer

DEFAULT = Path.home() / "Library/Application Support/ai-game-studio/mcp"


def private_dir(path):
    for parent in path.resolve().parents:
        if parent.exists():
            info = parent.stat()
            if (info.st_uid not in (0, os.getuid())
                    or info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
                raise ValueError("Unsafe service state parent")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("State directory must be owned by this user with mode 0700")


def write_private(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def config(state):
    path = state / "config.json"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Private config requires mode 0600")
    return json.loads(path.read_text())


def serve(state):
    settings = config(state)
    with HTTPServer(settings["port"], settings["token"]) as server:
        if settings["port"] == 0:
            settings["port"] = server.server_port
            write_private(state / "config.json", json.dumps(settings).encode())
        ready = {"pid": os.getpid(), "url": f"http://127.0.0.1:{server.server_port}/mcp"}
        write_private(state / "ready.json", json.dumps(ready).encode())
        server.serve_forever()


def stage_runtime(state):
    """launchd cannot access removable volumes without desktop privacy grants."""
    root = Path(__file__).resolve().parents[1]
    files = {}
    for pattern in ("VERSION", "scripts/*.py", "scripts/triposr-files.json", "scripts/trellis-files.json", "scripts/trellis-lock.txt", "scripts/h5_cpu_fixture/*.json", "scripts/h5_cpu_fixture/*.mjs", "scripts/h5_cpu_fixture/*.js",
                    "modules/*.py", "modules/cocos_web.cjs", "modules/wechat_ci.cjs",
                    "unreal/*.py", "references/*.json", "tests/make_fixture.py"):
        for path in sorted(root.glob(pattern)):
            if path.is_symlink() or not path.is_file():
                raise ValueError("Expected regular runtime files")
            files[str(path.relative_to(root))] = path.read_bytes()
    digest = hashlib.sha256()
    for name, data in files.items():
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    target = state / ("runtime-" + digest.hexdigest())
    if target.exists():
        if any((target / name).read_bytes() != data for name, data in files.items()):
            raise ValueError("Installed runtime snapshot has changed")
    else:
        temp = Path(tempfile.mkdtemp(dir=state))
        try:
            for name, data in files.items():
                dest = temp / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            temp.rename(target)
        finally:
            if temp.exists():
                shutil.rmtree(temp)
    return target / "scripts/service.py"


class Agent:
    def __init__(self, state):
        self.state = state
        self.label = "local.ai-game-studio.mcp." + hashlib.sha256(os.fsencode(state)).hexdigest()[:16]
        self.domain = f"gui/{os.getuid()}"
        self.target = self.domain + "/" + self.label
        # The default instance returns at login. Custom/test instances last for this login.
        location = Path.home() / "Library/LaunchAgents" if state == DEFAULT else state
        self.plist = location / (self.label + ".plist")

    def launchctl(self, *args, check=True):
        return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True,
                              check=check, timeout=20)

    def status(self):
        proc = self.launchctl("print", self.target, check=False)
        if proc.returncode:
            return {"status": "stopped"}
        pid = re.search(r"^\s*pid = (\d+)$", proc.stdout, re.M)
        try:
            ready = json.loads((self.state / "ready.json").read_text())
        except (FileNotFoundError, ValueError):
            ready = {}
        if pid and ready.get("pid") == int(pid.group(1)):
            return {"status": "running", **ready, "config": str(self.state / "config.json")}
        return {"status": "starting"}

    def start(self, port):
        settings = self.state / "config.json"
        if settings.exists():
            saved = config(self.state)
            if port and port != saved["port"]:
                raise ValueError("Saved port differs; use a separate state directory for another endpoint")
        else:
            write_private(settings, json.dumps({"port": port or 0, "token": secrets.token_urlsafe(32)}).encode())
        fresh = self.status()["status"] == "stopped"
        if fresh:
            args = [sys.executable, "-B", str(stage_runtime(self.state)), "serve", "--state-dir", str(self.state)]
            spec = {"Label": self.label, "ProgramArguments": args, "KeepAlive": True, "RunAtLoad": True,
                    "ThrottleInterval": 2, "Umask": 0o077,
                    "StandardErrorPath": str(self.state / "service.log")}
            spec["EnvironmentVariables"] = {key: os.environ[key] for key in
                                            ("STUDIO_JOB_STATE", "XDG_STATE_HOME", "PATH") if key in os.environ}
            self.plist.parent.mkdir(parents=True, exist_ok=True)
            self.check_plist()
            write_private(self.plist, plistlib.dumps(spec))
            try:
                self.launchctl("bootstrap", self.domain, str(self.plist))
            except subprocess.CalledProcessError:
                if self.status()["status"] == "stopped":
                    self.plist.unlink(missing_ok=True)
                raise
        for _ in range(100):
            result = self.status()
            if result["status"] == "running":
                return result
            time.sleep(.1)
        if fresh:
            self.stop()
        raise RuntimeError("Endpoint did not become ready; check service.log and the saved port")

    def check_plist(self):
        if self.plist.exists():
            data = plistlib.loads(self.plist.read_bytes())
            if data.get("Label") != self.label or data.get("ProgramArguments", [])[-2:] != ["--state-dir", str(self.state)]:
                raise ValueError("LaunchAgent plist ownership conflict")

    def stop(self):
        self.check_plist()
        if self.status()["status"] != "stopped":
            self.launchctl("bootout", self.target)
            for _ in range(100):
                if self.status()["status"] == "stopped":
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("LaunchAgent still loaded")
        self.plist.unlink(missing_ok=True)
        (self.state / "ready.json").unlink(missing_ok=True)
        return {"status": "stopped"}


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Read the bearer token locally from the private config.json. Private reverse proxies "
        "must preserve authorization, rewrite Host to the exact loopback host:port, and "
        "restrict access. Default instance resumes on login; stop disables it."))
    parser.add_argument("action", choices=("start", "stop", "status", "restart", "serve"))
    parser.add_argument("--state-dir", type=Path, default=DEFAULT)
    parser.add_argument("--port", type=int, help="first start only; default selects a free port")
    args = parser.parse_args()
    if args.port is not None and (args.action != "start" or not 0 <= args.port <= 65535):
        parser.error("--port requires start and a port from 0 to 65535")
    state = args.state_dir.expanduser().absolute()
    try:
        private_dir(state)
        if args.action == "serve":
            serve(state)
            return
        agent = Agent(state)
        with (state / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if args.action == "restart":
                agent.stop()
                result = agent.start(None)
            elif args.action == "start":
                result = agent.start(args.port)
            elif args.action == "stop":
                result = agent.stop()
            else:
                result = agent.status()
        print(json.dumps(result))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Service error: {exc}\n")


if __name__ == "__main__":
    main()
