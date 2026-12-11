"""Manage the two owner-only macOS agents for the Cloudflare MCP endpoint."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

from service import private_dir, stage_runtime, write_private

PREFIX = "local.ai-game-studio.cloudflare."
DOMAIN = f"gui/{os.getuid()}"
SETTINGS = Path.home() / ".config/ai-game-studio/cloudflare"
STATE = Path.home() / "Library/Application Support/ai-game-studio/cloudflare"
AGENTS = Path.home() / "Library/LaunchAgents"


def label(name):
    return PREFIX + name


def loaded(name):
    return subprocess.run(["launchctl", "print", DOMAIN + "/" + label(name)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def plist_path(name):
    return AGENTS / (label(name) + ".plist")


def private_file(path):
    st = path.lstat()
    if path.is_symlink() or not path.is_file() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError(f"Require an owner-only file at {path}")


def install_agent(name, command, environment):
    path = plist_path(name)
    log = STATE / (name + ".log")
    if not log.exists():
        write_private(log, b"")
    private_file(log)
    spec = {"Label": label(name), "ProgramArguments": command, "RunAtLoad": True,
            "KeepAlive": True, "ThrottleInterval": 10, "Umask": 0o077,
            "EnvironmentVariables": environment, "StandardErrorPath": str(STATE / (name + ".log"))}
    # An existing deployment is upgraded with explicit stop/start.
    if path.exists():
        private_file(path)
        if plistlib.loads(path.read_bytes()) != spec:
            raise ValueError(f"Existing {name} configuration differs. Stop before upgrading.")
    if loaded(name):
        if not path.exists():
            raise ValueError(f"Existing loaded label has no matching plist: {label(name)}")
        return False
    if not path.exists():
        write_private(path, plistlib.dumps(spec))
    try:
        subprocess.run(["launchctl", "bootstrap", DOMAIN, str(path)], check=True)
    except subprocess.CalledProcessError:
        if not loaded(name):
            path.unlink(missing_ok=True)
        raise
    return True


def stop(name):
    path = plist_path(name)
    if not path.exists():
        if loaded(name):
            raise ValueError(f"Unmanaged loaded label {label(name)}")
        return
    private_file(path)
    if plistlib.loads(path.read_bytes()).get("Label") != label(name):
        raise ValueError(f"LaunchAgent label conflict at {path}")
    if loaded(name):
        subprocess.run(["launchctl", "bootout", DOMAIN + "/" + label(name)], check=True)
    path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--python", default=sys.executable, help="Python with the origin JWT dependencies")
    parser.add_argument("--cloudflared", default=shutil.which("cloudflared"))
    args = parser.parse_args()
    if args.action == "start":
        if not args.cloudflared or not os.access(args.cloudflared, os.X_OK):
            parser.error("Specify the installed cloudflared executable")
        private_dir(STATE)
        private_dir(SETTINGS)
        for name in ["origin.json", "tunnel.token"]:
            private_file(SETTINGS / name)
        python = os.path.abspath(args.python)
        subprocess.run([python, "-c", "import jwt, cryptography"], check=True)
        origin = stage_runtime(STATE).with_name("cloudflare_mcp.py")
        AGENTS.mkdir(parents=True, exist_ok=True)
        env = {key: os.environ[key] for key in
               ("PATH", "STUDIO_JOB_STATE", "STUDIO_COLAB_CLI", "STUDIO_COLAB_AUTH", "XDG_STATE_HOME")
               if key in os.environ}
        started = install_agent("origin", [python, "-B", str(origin), "--config", str(SETTINGS / "origin.json")], env)
        try:
            install_agent("connector", [os.path.abspath(args.cloudflared), "tunnel", "--no-autoupdate",
                          "--metrics", "127.0.0.1:0", "run", "--token-file", str(SETTINGS / "tunnel.token")], {})
        except Exception:
            if started:
                stop("origin")
            raise
    elif args.action == "stop":
        for name in ("connector", "origin"):
            stop(name)
    for name in ("origin", "connector"):
        print(f"{name}: {'loaded' if loaded(name) else 'stopped'}")


if __name__ == "__main__":
    main()
