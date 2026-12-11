"""Wait for one owned child and publish its terminal state before its RPC returns."""
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import time


def enter_private_loopback():
    """Join a fresh loopback-only namespace while keeping the actual guest UID."""
    configure = (
        "import subprocess,sys\n"
        "subprocess.run(['/usr/sbin/ip','link','set','dev','lo','up'],check=True)\n"
        "print('ready',flush=True)\n"
        "sys.stdin.buffer.read(1)\n"
    )
    with subprocess.Popen(["/usr/bin/unshare", "--user", "--map-root-user", "--net",
                           sys.executable, "-I", "-B", "-c", configure],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as holder:
        try:
            if not select.select([holder.stdout], [], [], 6)[0] or holder.stdout.readline() != b"ready\n":
                raise RuntimeError("Could not initialize a private loopback interface")
            with open(f"/proc/{holder.pid}/ns/net", "rb") as namespace:
                os.setns(namespace.fileno(), os.CLONE_NEWNET)
            if [name for _, name in socket.if_nameindex()] != ["lo"]:
                raise RuntimeError("Private namespace exposed a non-loopback interface")
            return os.readlink("/proc/self/ns/net")
        finally:
            holder.stdin.close()
            try:
                holder.wait(timeout=2)
            except subprocess.TimeoutExpired:
                holder.kill()
                holder.wait(timeout=2)


def stop(record_path):
    """Stop only the recorded child session, never an unrelated process group."""
    import signal
    record = json.loads(Path(record_path).read_text())
    if record.get("state") != "running":
        return record
    import os
    if os.getpgid(record["pid"]) != record["pgid"]:
        raise RuntimeError("The supervised process group no longer matches")
    os.killpg(record["pgid"], signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        current = json.loads(Path(record_path).read_text())
        if current.get("state") == "exited":
            return current
        time.sleep(0.1)
    os.killpg(record["pgid"], signal.SIGKILL)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        current = json.loads(Path(record_path).read_text())
        if current.get("state") == "exited":
            return current
        time.sleep(0.1)
    raise RuntimeError("The supervised child did not exit")


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True))
    os.replace(temporary, path)


def launch(argv, directory, record_path, log_path, user=None, env=None, private_network=False):
    """Return only after the supervisor has recorded its own and the child's PID."""
    directory.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(record_path) or os.path.lexists(log_path):
        raise FileExistsError("This stage launch already has a log or terminal record")
    # launch() uses the real workspace root, whereas the child runs in its source directory.
    # Resolve the log before changing directories or it is accidentally written into /content.
    record_path = Path(record_path).absolute()
    log_path = Path(log_path).absolute()
    code = (
        "import json,os,pathlib,subprocess,sys,time\n"
        "from ue_supervisor import atomic_json, enter_private_loopback\n"
        "root=pathlib.Path(sys.argv[1]); record=pathlib.Path(sys.argv[2]); log=pathlib.Path(sys.argv[3])\n"
        "started=time.time()\n"
        "user=json.loads(sys.argv[5]); env=json.loads(sys.argv[6])\n"
        "try: network=enter_private_loopback() if json.loads(sys.argv[7]) else None\n"
        "except Exception as exc:\n"
        "    atomic_json(record,{'state':'launcher_failed','supervisor_pid':os.getpid(),'error':str(exc)})\n"
        "    raise SystemExit(1)\n"
        "if user:\n"
        "    if os.getuid() != 0: raise RuntimeError('Privilege drop requires root')\n"
        "    import pwd\n"
        "    account=pwd.getpwnam(user); os.initgroups(user,account.pw_gid)\n"
        "    os.setgid(account.pw_gid); os.setuid(account.pw_uid)\n"
        "os.umask(0o077)\n"
        "with log.open('xb') as stream:\n"
        "    child=subprocess.Popen(json.loads(sys.argv[4]),cwd=root,stdin=subprocess.DEVNULL,"
        "stdout=stream,stderr=subprocess.STDOUT,start_new_session=True,env=env)\n"
        "atomic_json(record,{'state':'running','supervisor_pid':os.getpid(),'pid':child.pid,"
        "'started_unix':started,'pgid':os.getpgid(child.pid),'network_namespace':network})\n"
        "code=child.wait()\n"
        "atomic_json(record,{'state':'exited','supervisor_pid':os.getpid(),'pid':child.pid,"
        "'started_unix':started,'ended_unix':time.time(),'returncode':code,"
        "'signal':-code if code<0 else None})\n"
    )
    with open(os.devnull, "wb") as null:
        process = subprocess.Popen(
            [sys.executable, "-B", "-c", code, str(directory), str(record_path), str(log_path),
             json.dumps(list(map(str, argv))), json.dumps(user), json.dumps(env), json.dumps(private_network)],
            cwd=Path(__file__).resolve().parent, stdin=null, stdout=null, stderr=null,
            start_new_session=True,
        )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if record_path.is_file():
            record = json.loads(record_path.read_text())
            if record.get("supervisor_pid") == process.pid:
                if record.get("state") == "launcher_failed":
                    process.wait(timeout=3)
                    raise RuntimeError(record["error"])
                return record
        if process.poll() is not None:
            break
        time.sleep(0.01)
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=5)
    raise RuntimeError("Supervisor did not acknowledge the child")


def outcome(directory):
    """An exited worker without its result is terminal, never another pending sample."""
    terminal = directory / "exit.json"
    result = directory / "result.zip"
    if not terminal.is_file():
        return {"kind": "outcome_unknown"}
    record = json.loads(terminal.read_text())
    if record.get("state") == "running":
        return {"kind": "pending", "worker": record}
    if record.get("state") != "exited" or record.get("returncode") is None:
        return {"kind": "outcome_unknown", "worker": record}
    reply = {"kind": "exited", "worker": record, "result_present": result.is_file()}
    if result.is_file():
        reply["result_bytes"] = result.stat().st_size
    else:
        reply["kind"] = "worker_lost"
    return reply


def main():
    # Direct execution is a small local fixture. Production uses launch().
    if len(sys.argv) != 4:
        raise SystemExit("ue_supervisor.py DIRECTORY RESULT_EXPECTED EXIT_CODE")
    directory = Path(sys.argv[1])
    code = (
        "import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); "
        "p.write_bytes(b'fixture') if sys.argv[2]=='yes' else None; "
        "print('child-ready',flush=True); time.sleep(0.05); sys.exit(int(sys.argv[3]))"
    )
    print(launch([sys.executable, "-B", "-c", code, "result.zip", sys.argv[2], sys.argv[3]],
                 directory, directory / "exit.json", directory / "process.log"))
    while outcome(directory)["kind"] == "pending":
        time.sleep(0.01)
    print(outcome(directory))


if __name__ == "__main__":
    main()
