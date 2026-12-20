#!/usr/bin/env python3
"""Budgeted single-file jobs using the authenticated official Colab CLI (POSIX)."""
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
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid

# Planning floors, not provider quotes. Observed account-wide rates can raise them.
FLOOR = {"cpu": 1.0, "L4": 3.0, "T4": 3.0}
# Conservative reservation rates for owner workspaces, not price quotes.
# The higher live rate always wins. Fixed recipes retain their verified devices.
WORKSPACE_FLOOR = {**FLOOR, "A100": 15.0, "G4": 20.0, "H100": 36.0}
RESERVE = 75
RPC = 20
DRIVE_PROBE_RPC = 60
DRIVE_PROBE_ATTEMPTS = 3
DRIVE_PROBE_DELAY = 5
DOWNLOAD_RPC = 45
DOWNLOAD_CHUNK = 4 << 20
POLL = 5
MAX_ALLOCATION_ATTEMPTS = 2
WORKSPACE_INVENTORY_RETRIES = 2
WORKSPACE_USAGE_GRACE = 120


class Failure(Exception):
    pass


class ResultTransferFailure(Failure):
    """The worker finished, but the result needs the same lease for retry."""


class Transport(Failure):
    pass


class TransientTransport(Transport):
    pass


class UnavailableReason(TransientTransport):
    pass


class ServiceUnavailable(TransientTransport):
    pass


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_preflight_json(path, limit):
    import stat
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or not 0 < info.st_size <= limit):
            raise Failure("unsafe preflight file")
        return json.loads(stream.read(limit + 1))


def read_preflight_receipt(path):
    receipt = private_preflight_json(path, 1024)
    if (not isinstance(receipt, dict) or type(receipt.get("released_at")) not in (int, float)
            or type(receipt.get("schema_version")) is not int
            or not math.isfinite(receipt["released_at"]) or receipt["released_at"] <= 0):
        raise Failure("invalid preflight release time")
    return receipt


def preflight_identity(home, attempt_id):
    import profiles
    import subject_dispatch
    if not isinstance(attempt_id, str) or not re.fullmatch("[0-9a-f]{32}", attempt_id):
        raise Failure("invalid preflight attempt identity")
    route = home.parent / "subject-routes" / ("studio-" + attempt_id)
    with profiles.directory_lock(route) as fd:
        row = subject_dispatch.read_route(fd, route)
    return route, dict(schema_version=1, outcome="not_submitted", phase="preflight",
                       attempt_id=attempt_id, compute_subject=row["subject_key"],
                       subject_route_digest=subject_dispatch.fingerprint(row))


def conflicting_release(home, attempt_id):
    return (os.path.lexists(home / "terminated" / (attempt_id + ".json")) or
            os.path.lexists(home / "blocked" / ("studio-" + attempt_id + ".json")))


def number(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("expected a finite positive number")
    return value


def usage(raw):
    def field(key, suffix):
        hits = re.findall(r"^" + key + r":\s*([0-9]+(?:\.[0-9]+)?)" + suffix + r"\s*$", raw, re.M)
        if len(hits) != 1 or not math.isfinite(float(hits[0])):
            raise Failure("invalid billing telemetry")
        return float(hits[0])
    return field("Current balance", " compute units"), field("Usage rate", "/hr")


def assignments(raw):
    if isinstance(raw, dict) and "result" in raw:
        if os.environ.get("STUDIO_DEBUG_RECOVERY") == "1":
            print("SESSION_ENVELOPE", json.dumps({"keys": sorted(raw), "result_type": type(raw["result"]).__name__,
                  "item_shapes": [sorted(item) if isinstance(item, dict) else type(item).__name__
                                  for item in raw["result"]] if isinstance(raw["result"], list) else []}), file=sys.stderr)
        raise Failure("structured provider inventory reached the text parser")
    rows = {}
    for line in raw.splitlines():
        if line.startswith("[colab]") or not line.strip():
            continue
        match = re.fullmatch(r"\[([^\]]+)\] (\S+) \| Hardware: (\S+) \| .+", line)
        if not match:
            raise Failure("unrecognized assignment listing")
        name, endpoint, hardware = match.groups()
        if endpoint in rows:
            raise Failure("ambiguous assignment listing")
        # Colab's structured inventory can expose the raw accelerator enum.
        if hardware == "NONE":
            hardware = "CPU"
        rows[endpoint] = (name, hardware)
    if not rows and "[colab] No active sessions found on server." not in raw.splitlines():
        raise Failure("incomplete assignment listing")
    return rows


def remaining(job, now):
    elapsed = max(0, now - job["started"])
    peak = job["peak"]
    limit = min(job["budget"], job["balance"] - job.get("account_reserve", 0))
    debit = job["debit"]
    if job.get("workspace_usage_degraded"):
        debit += max(0, now - job["workspace_usage_verified_at"]) * peak / 3600
    spent = max(debit, elapsed * peak / 3600)
    return min(job["timeout"] - elapsed, (limit - spent) / peak * 3600 - RESERVE)


def workspace_seconds_left(job, now):
    left = min(remaining(job, now), job["workspace_deadline"] - now)
    if job.get("workspace_usage_degraded"):
        left = min(left, job["workspace_usage_verified_at"] + WORKSPACE_USAGE_GRACE - now)
    return left


def workspace_read_retryable(command, error):
    # A bare nonzero CLI exit has no provider classification. A known client,
    # permission, or identity error must still fail closed.
    return isinstance(error, TransientTransport) or re.fullmatch(
        rf"{command} failed \(exit \d+\)", str(error)) is not None


def estimate_workspace_seconds(hardware, cap, minutes):
    """Recreate the exact original reservation without allocating another VM."""
    from decimal import Decimal
    if hardware not in WORKSPACE_FLOOR or not 0 < cap <= 5:
        raise Failure("invalid workspace reservation")
    maximum = max(0, int(Decimal(cap) * 3600 / Decimal(str(WORKSPACE_FLOOR[hardware]))) - RESERVE)
    seconds = minutes * 60 if minutes is not None else maximum
    if not 0 < seconds <= maximum:
        raise Failure("workspace reservation exceeds its original hardware cap")
    return seconds


def subject_route(home, job):
    requested = os.environ.get("STUDIO_SUBJECT_LEASE")
    if job is not None:
        if "subject_lease" not in job:
            if requested is not None or "subject_route_digest" in job:
                raise Failure("conflicting lease route")
            return None
        pinned = job["subject_lease"]
        if requested is not None and requested != pinned:
            raise Failure("conflicting lease route")
        if not isinstance(job.get("subject_route_digest"), str) or not re.fullmatch(
                r"[0-9a-f]{64}", job["subject_route_digest"]):
            raise Failure("missing private route fingerprint")
    else:
        if requested is None:
            return None
        pinned = requested
    if not isinstance(pinned, str) or not Path(pinned).is_absolute():
        raise Failure("invalid private lease path")
    path = Path(pinned)
    if str(path) != pinned or ".." in path.parts or not re.fullmatch(r"studio-[0-9a-f]{32}", path.name):
        raise Failure("invalid private lease path")
    if job is not None and path.name != job.get("name"):
        raise Failure("private lease name mismatch")
    return path


def legacy_cli(home, args, timeout, code):
    auth = os.environ.get("STUDIO_COLAB_AUTH", "oauth2")
    if auth not in ("adc", "oauth2"):
        raise Failure("invalid STUDIO_COLAB_AUTH")
    cmd = [os.environ.get("STUDIO_COLAB_CLI", "colab"), "--auth=" + auth,
           "--config", str(home / "sessions.json"), *map(str, args)]
    env = dict(os.environ, BROWSER="/usr/bin/true %s", COLAB_CLI_ASSIGN_RETRIES="0", NO_COLOR="1")
    if args[0] == "drivemount" and os.environ.get("STUDIO_INTERACTIVE_DRIVE") == "1":
        from drive_consent import mount
        return mount(cmd, env, home, timeout)
    return subprocess.run(cmd, input=code or "", text=True, capture_output=True,
                          timeout=timeout, env=env)


def cli(home, args, timeout=RPC, code=None):
    try:
        job = json.loads((home / "job.json").read_text())
        if not isinstance(job, dict):
            raise Failure("invalid compute lease")
    except FileNotFoundError:
        job = None
    route = subject_route(home, job)
    try:
        if route is None:
            proc = legacy_cli(home, args, timeout, code)
        else:
            if (job is None or job.get("phase") == "preflight") and args[0] not in ("usage", "sessions"):
                raise Failure("compute operation requires a persisted allocation lease")
            import subject_dispatch
            proc = subject_dispatch.invoke(route, args, timeout, code,
                                           route_digest=job["subject_route_digest"] if job else None)
    except subprocess.TimeoutExpired as exc:
        if args[0] == "drivemount" and os.environ.get("STUDIO_INTERACTIVE_DRIVE") == "1":
            raise Transport("official Drive mount timed out") from None
        prompt = exc.stdout or b""
        if isinstance(prompt, str):
            prompt = prompt.encode()
        if args[0] == "drivemount" and b"drive authorization needed" in prompt.lower():
            raise Transport("official Drive authorization required") from exc
        raise TransientTransport(f"{args[0]} timed out") from exc
    except OSError as exc:
        raise Transport(f"{args[0]} unavailable") from exc
    if proc.returncode:
        # Raw CLI diagnostics can contain proxy URLs or credential material.
        diagnostic = (proc.stdout + "\n" + proc.stderr).lower()
        category = ""
        if args[0] == "drivemount" and (
                proc.stderr.strip() == "official Drive authorization required"
                or "drive authorization needed" in diagnostic):
            raise Transport("official Drive authorization required")
        statuses = re.findall(
            r"\b(?:http(?:/\d+(?:\.\d+)?)?(?: error)?\s+|status(?: code)?\s*[:=]\s*)"
            r"([1-5]\d{2})\b", diagnostic)
        statuses.extend(re.findall(r"\b([45]\d{2}) (?:server error|client error|service unavailable)\b",
                                   diagnostic))
        statuses.extend(re.findall(r"<response \[([1-5]\d{2})\]>", diagnostic))
        if set(statuses) == {"503"}:
            raise ServiceUnavailable(f"{args[0]} failed (exit {proc.returncode}) HTTP 503")
        elif not statuses and "service unavailable" in diagnostic:
            raise UnavailableReason(f"{args[0]} failed (exit {proc.returncode}): service unavailable (HTTP status not reported)")
        elif len(set(statuses)) == 1:
            category = " HTTP " + statuses[0]
            if statuses[0] in ("429", "500", "502", "504"):
                raise TransientTransport(f"{args[0]} failed (exit {proc.returncode}){category}")
        raise Transport(f"{args[0]} failed (exit {proc.returncode}){category}")
    if args[0] == "sessions" and not isinstance(proc.stdout, str):
        import subject_worker
        return subject_worker.safe_sessions_reply(proc.stdout)
    return proc.stdout


# The VM backstop has its own monotonic deadline and survives client disconnects.
WATCHDOG = """
import os, sys, time
from pathlib import Path
from google.colab import runtime
root = Path.cwd()
if not os.environ.get('TBE_RUNTIME_ADDR') or not getattr(runtime, '_IS_EXTERNAL_COLAB', False):
    sys.exit(1)
boot = Path('/proc/sys/kernel/random/boot_id').read_text()
end = float(sys.argv[1])
(root/'armed').write_text(str(os.getpid()))
while time.monotonic() < end:
    limit = root/'deadline'
    if limit.exists():
        end = min(end, float(limit.read_text()))
    time.sleep(min(1, max(0, end-time.monotonic())))
while Path('/proc/sys/kernel/random/boot_id').read_text() == boot:
    try:
        runtime.unassign()
        break
    except Exception:
        time.sleep(2)
"""

WORKER = """
import hashlib, json, os, subprocess, sys
from pathlib import Path
root = Path.cwd()
cfg = json.loads(sys.argv[1])
env = dict(os.environ, STUDIO_LEASE_GPU=cfg['hardware'], STUDIO_INPUT=str(root/cfg['input']) if cfg['input'] else '',
           STUDIO_OUTPUT=str(root/cfg['output']), STUDIO_REQUIRE_DRIVE='1' if cfg['drive'] else '0',
           STUDIO_FAILURE_RECEIPT=str(root/'failure.json'))
if 'cycles_backend' in cfg:
    env['STUDIO_CYCLES_BACKEND'] = cfg['cycles_backend']
env.pop('STUDIO_BLENDER_DRIVE_VAULT', None)
if 'blender_drive_vault' in cfg:
    env['STUDIO_BLENDER_DRIVE_VAULT'] = cfg['blender_drive_vault']
env.pop('STUDIO_BLENDER_RECEIPT', None)
if cfg.get('blender_evidence') or (cfg['drive'] and cfg['input'] == 'input.blend' and cfg['output'] == 'output.png'):
    env['STUDIO_BLENDER_RECEIPT'] = str(root/'blender-evidence.json')
try:
    result = subprocess.run([sys.executable, str(root/'job.py')], env=env,
                            stdin=subprocess.DEVNULL)
    receipt = {'code': result.returncode}
    if result.returncode == 0:
        h = hashlib.sha256()
        with open(env['STUDIO_OUTPUT'], 'rb') as f:
            for data in iter(lambda:f.read(1048576), b''):
                h.update(data)
        receipt['sha256'] = h.hexdigest()
        receipt['bytes'] = Path(env['STUDIO_OUTPUT']).stat().st_size
        evidence = env.get('STUDIO_BLENDER_RECEIPT')
        if evidence and Path(evidence).is_file():
            with open(evidence, 'rb') as f:
                data = f.read(4097)
            if len(data) > 4096:
                raise ValueError('Oversized Blender evidence')
            receipt['blender'] = json.loads(data)
    else:
        diagnostic = root/'failure.json'
        try:
            with diagnostic.open('rb') as stream:
                detail = stream.read(513)
            if len(detail) <= 512:
                receipt['detail'] = json.loads(detail)
        except (OSError, ValueError):
            pass
except Exception as exc:
    receipt = {'code': -1, 'error': type(exc).__name__}
tmp = root/'result.tmp'
tmp.write_text(json.dumps(receipt))
tmp.replace(root/'result.json')
"""


def worker_error(receipt):
    code = receipt.get("code")
    if type(code) is not int or not -255 <= code <= 255:
        raise Transport("invalid worker exit code")
    message = f"remote script failed (exit {code})"
    detail = receipt.get("detail")
    if (isinstance(detail, dict) and set(detail) == {"worker", "stage", "reason"}
            and detail["worker"] == "blender-cycles"
            and detail["stage"] in ("prepare_input", "install_blender", "open_scene", "select_device", "render", "validate_frame")
            and detail["reason"] in ("backend_initialization_failed", "no_matching_device", "blender_exit_nonzero",
                                     "invalid_scene", "invalid_frame", "archive_integrity", "archive_unavailable",
                                     "runtime_error")):
        message += f"; Blender Cycles {detail['stage']} / {detail['reason']}"
    return message


def blender_evidence(report, digest, hardware, backend=None, *, drive=True):
    """Check the installed runtime and the GPU reported by Cycles itself."""
    def require(condition):
        if not condition:
            raise Failure("Invalid Blender rendering evidence")

    require(isinstance(report, dict) and set(report) == {
        "runtime", "cycles", "prepare_seconds", "render_seconds", "memory", "frame_sha256"})
    require(report["frame_sha256"] == digest and hardware in ("T4", "L4"))
    for key in ("prepare_seconds", "render_seconds"):
        value = report[key]
        require(type(value) in (int, float) and 0 <= value <= 86400)
    runtime = report["runtime"]
    require(isinstance(runtime, dict) and runtime in (
        {"source": "drive" if drive else "publisher",
         "archive_sha256": "4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6"},
        {"source": "cache"}))
    cycles = report["cycles"]
    require(isinstance(cycles, dict) and set(cycles) == {"version", "engine", "device", "backend", "devices"})
    require(cycles["version"] == "4.3.2" and cycles["engine"] == "CYCLES" and cycles["device"] == "GPU"
            and cycles["backend"] in ("CUDA", "OPTIX") and (backend is None or backend == cycles["backend"]))
    devices = cycles["devices"]
    require(isinstance(devices, list) and len(devices) == 1 and isinstance(devices[0], str)
            and re.fullmatch(r"[A-Za-z0-9 ._()-]{1,96}", devices[0]) and hardware in devices[0].split())
    memory = report["memory"]
    require(isinstance(memory, dict) and set(memory) == {"samples", "peak_device_used_mib"})
    count, peak = memory["samples"], memory["peak_device_used_mib"]
    require(type(count) is int and 0 <= count <= 86400 and (
        (peak is None and count == 0) or (count > 0 and type(peak) is int and 0 <= peak <= 1048576)))
    return report

def remote(job):
    return "/content/" + job["name"]


def arm_code(job, seconds):
    return f"""from pathlib import Path
import os, subprocess, sys, time
r=Path({remote(job)!r})
r.mkdir(mode=0o700, exist_ok=True)
if not (r/'armed').exists():
    p=subprocess.Popen([sys.executable,'-c',{WATCHDOG!r},str(time.monotonic()+{seconds!r})],
        cwd=r,start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    for _ in range(60):
        if (r/'armed').exists() or p.poll() is not None: break
        time.sleep(.1)
os.kill(int((r/'armed').read_text()),0)
print('STUDIO_ARMED')
"""


def launch_code(job):
    keys = ("input", "output", "drive", "hardware")
    keys += tuple(key for key in ("cycles_backend", "blender_drive_vault", "blender_evidence") if key in job)
    cfg = json.dumps({k: job[k] for k in keys})
    return f"""from pathlib import Path
import hashlib, os, subprocess, sys
r=Path({remote(job)!r})
os.kill(int((r/'armed').read_text()),0)
if not (r/'launched').exists():
    for name, digest in {job['uploads']!r}.items():
        h=hashlib.sha256()
        with (r/name).open('rb') as f:
            for b in iter(lambda:f.read(1048576), b''): h.update(b)
        assert h.hexdigest()==digest
    (r/'launched').touch(exist_ok=False)
    with (r/'job.log').open('wb') as log:
        subprocess.Popen([sys.executable,'-c',{WORKER!r},{cfg!r}],cwd=r,
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
print('STUDIO_LAUNCHED')
"""


PREFLIGHT_FIELDS = {
    "hardware", "drive", "input", "output", "destination", "uploads", "attempt_limit",
    "hardware_candidates", "budget", "timeout", "started", "phase", "name", "campaign_attempt_id",
    "subject_lease", "subject_route_digest", "ticket_asset", "cycles_backend", "workspace", "blender_drive_vault",
    "blender_evidence", "account_reserve", "chunked_download",
}


def ticket_asset(path, recipe, upload_digest):
    import cpu_object
    import transfer_worker
    raw = cpu_object.private_bytes(path, 32768)
    if hashlib.sha256(raw).hexdigest() != upload_digest:
        raise Failure("ticket changed during validation")
    try:
        if recipe == "cpu-blender-restore" and not raw.startswith(b"{"):
            import cpu_blender
            record = dict(url=raw.decode("ascii"), sha256=cpu_blender.SCENE_SHA, size=cpu_blender.SCENE_SIZE)
            kind = "fixed"
        else:
            record = json.loads(raw)
            kind = "envelope"
        if (not isinstance(record, dict) or set(record) != {"url", "size", "sha256"}
                or type(record["size"]) is not int or record["size"] <= 0
                or not re.fullmatch("[a-f0-9]{64}", record["sha256"])):
            raise ValueError()
        host, _, expiry = transfer_worker.signed_target(record["url"])
        if host != transfer_worker.ATTACHMENT_HOST or expiry < time.time() + 120:
            raise ValueError()
    except (ValueError, TypeError, KeyError, transfer_worker.Failure):
        raise Failure("invalid renewable connector ticket") from None
    return dict(recipe=recipe, kind=kind, sha256=record["sha256"], size=record["size"])


def ticket_cell(job, body):
    # Serialize the remote probe with any launch RPC still completing after lost acknowledgement.
    from textwrap import indent
    return ("from pathlib import Path\nimport fcntl, os\n"
            f"r=Path({remote(job)!r})\n"
            "with (r/'ticket.lock').open('a') as guard:\n"
            "    fcntl.flock(guard, fcntl.LOCK_EX)\n" + indent(body, "    "))


class Executor:
    def __init__(self, home):
        self.home = home
        self.lease = home / "job.json"
        try:
            self.job = json.loads(self.lease.read_text())
            self.job.setdefault("drive", False)  # leases predating optional Drive
        except FileNotFoundError:
            self.job = None
        self.wall = time.time()
        self.mono = time.monotonic()

    def now(self):
        return max(time.time(), self.wall + time.monotonic() - self.mono)

    def persist(self):
        save(self.lease, self.job)

    def left(self):
        if (self.home / (self.job["name"] + ".cancel")).exists():
            raise Failure("release requested")
        now = self.now()
        if self.job["phase"] == "workspace":
            if (self.job.get("workspace_usage_degraded")
                    and now >= self.job["workspace_usage_verified_at"] + WORKSPACE_USAGE_GRACE):
                raise Failure("workspace usage grace expired")
            left = workspace_seconds_left(self.job, now)
        else:
            left = remaining(self.job, now)
        if left <= 0:
            raise Failure("budget or timeout reached")
        return left

    def call(self, *args, code=None):
        limit = (90 if args[0] == "new" else DOWNLOAD_RPC if args[0] == "download"
                 and self.job.get("chunked_download") else RPC if args[0] != "drivemount" else 480)
        # One assignment request only. Live funds, lease and release reserve still bound it.
        if args[0] == "new" and self.job.get("workspace") and "--gpu" in args:
            limit = 145
        if code is not None and "STUDIO_DRIVE_READY" in code:
            limit = DRIVE_PROBE_RPC
        if args[0] == "drivemount" and os.environ.get("STUDIO_INTERACTIVE_DRIVE") == "1":
            # The patched official mount has an 1080-second SDK window and an
            # 1125-second CLI window. The owner controller must not kill it at
            # 480 seconds while Google authorization is still being propagated.
            limit = 1125
        timeout = min(limit, self.left())
        if args[0] == "exec":
            args = (*args, "--timeout", str(timeout))
        return cli(self.home, args, timeout, code)

    def meter(self):
        requested_at = self.now()
        raw = self.call("usage")
        balance, rate = usage(raw)
        j = self.job
        if j.get("baseline_idle") and (rate != 0 or balance != j["balance"] or
                re.findall(r"^Active assignments:\s*(\d+)\s*$", raw, re.M) != ["0"]):
            j["baseline_idle"] = False
        j["peak"] = max(j["peak"], rate)
        j["debit"] = max(j["debit"], j["balance"] - balance)
        if j.get("workspace"):
            j["workspace_usage_verified_at"] = requested_at
            j.pop("workspace_usage_degraded", None)
        self.persist()
        self.left()
        return raw

    def locate(self, raw, *, recover_orphan=False):
        j = self.job
        rows = assignments(raw)
        matches = [ep for ep,(name,_) in rows.items() if name == j["name"]]
        if len(matches) > 1:
            raise Failure("ambiguous job identity")
        if not matches:
            if recover_orphan:
                if (j.get("recovered_unnamed_assignment") and j.get("endpoint") in rows
                        and rows[j["endpoint"]][1] == j["hardware"].upper()):
                    return j["endpoint"]
                unknown = [(ep, row) for ep, row in rows.items()
                           if ep not in j["prior"] and row[0] == "?"]
                if (j.get("baseline_idle") and j.get("workspace") and not j.get("endpoint")
                        and not j.get("stop_acknowledged") and len(unknown) == 1
                        and len(rows) == len(j["prior"]) + 1
                        and unknown[0][1][1] == j["hardware"].upper()
                        and 0 <= self.now() - j.get("allocation_started", j["started"]) < j["timeout"]):
                    j["endpoint"] = unknown[0][0]
                    j["recovered_unnamed_assignment"] = True
                    self.persist()
                    return unknown[0][0]
                raise Failure("orphan assignment is not uniquely recoverable; lease retained")
            if j["endpoint"] in rows or (not j["endpoint"] and set(rows)-set(j["prior"])):
                raise Failure("unattributed assignment; lease retained")
            return None
        ep = matches[0]
        if (ep in j["prior"] or rows[ep][1] != j["hardware"].upper()
                or j["endpoint"] not in (None, ep)):
            raise Failure("assignment identity mismatch; lease retained")
        if not j["endpoint"]:
            j["endpoint"] = ep
            self.persist()
        return ep

    def blocked_receipt(self, outcome):
        j = self.job
        directory = self.home / "blocked"
        directory.mkdir(mode=0o700, exist_ok=True)
        save(directory / (j["name"] + ".json"), dict(
            schema_version=1, job_name=j["name"], attempt_id=j.get("campaign_attempt_id"),
            http_status=503 if j["allocation_blocked"] == "HTTP 503" else None,
            provider_reason="service unavailable", allocation_attempts=j["allocation_attempts"],
            outcome=outcome, observed_at=self.now(), errors=j.get("allocation_errors", [])))

    def release_preflight(self):
        """Under operation.lock, commit cancellation before removing the recoverable lease."""
        import profiles
        j = self.job
        saved = private_preflight_json(self.lease, 1 << 20)
        saved.setdefault("drive", False)
        if saved != j:
            raise Failure("preflight lease changed; retained")
        route, proof = preflight_identity(self.home, j.get("campaign_attempt_id"))
        if (j.get("phase") != "preflight" or subject_route(self.home, j) != route
                or j["subject_route_digest"] != proof["subject_route_digest"]
                or conflicting_release(self.home, proof["attempt_id"])
                or not j.keys() <= PREFLIGHT_FIELDS):
            raise Failure("ambiguous preflight lease; retained")
        directory = self.home / "not_submitted"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / (proof["attempt_id"] + ".json")
        with profiles.directory_lock(directory) as fd:
            if os.path.lexists(path):
                previous = read_preflight_receipt(path)
                if {k: v for k, v in previous.items() if k != "released_at"} != proof:
                    raise Failure("conflicting preflight release; lease retained")
            else:
                save(path, dict(proof, released_at=self.now()))
            os.fsync(fd)
        sync_directory(self.home)
        self.lease.unlink()
        (self.home / (j["name"] + ".cancel")).unlink(missing_ok=True)
        sync_directory(self.home)

    def cleanup(self, *, retain_blocked=False):
        j = self.job
        route = subject_route(self.home, j)
        if j.get("phase") == "preflight":
            if j.get("campaign_attempt_id") is not None:
                raise Failure("preflight lease requires explicit release")
            # Old standalone leases without a campaign reservation.
            self.lease.unlink()
            (self.home / (j["name"] + ".cancel")).unlink(missing_ok=True)
            return
        j["phase"] = "release_pending"
        self.persist()
        deadline = time.monotonic() + RESERVE

        def release_call(*args):
            left = deadline - time.monotonic()
            if left <= 0:
                raise Failure("release deadline reached; retry release")
            return cli(self.home, args, min(RPC, left))

        for attempt in range(3):
            try:
                inventory = release_call("sessions")
                if j.get("allocation_blocked") and assignments(inventory):
                    j["baseline_idle"] = False
                    self.persist()
                ep = self.locate(inventory)
                if ep:
                    reply = release_call("stop", "-s", j["name"])
                    if "[colab] Session terminated." not in reply.splitlines():
                        raise Transport("missing stop acknowledgement")
                    j["stop_acknowledged"] = True
                    self.persist()
                    if self.locate(release_call("sessions")):
                        raise Transport("release not yet confirmed")
                else:
                    # An empty local CLI store can mask failed auth as an empty inventory.
                    billing = release_call("usage")
                    balance, rate = usage(billing)
                    if j.get("allocation_blocked") and (balance != j["balance"] or rate != 0 or
                            re.findall(r"^Active assignments:\s*(\d+)\s*$", billing, re.M) != ["0"]):
                        j["baseline_idle"] = False
                        self.persist()
                    if not j["endpoint"] and self.now() - j.get("allocation_started", j["started"]) < RESERVE:
                        raise Failure("allocation outcome unknown; retry release after 75 seconds")
                if j.get("allocation_blocked"):
                    outcome = "unconfirmed"
                    if (not ep and not j["endpoint"] and j.get("baseline_idle") and not j["debit"]
                            and rate == 0 and balance == j["balance"]
                            and re.findall(r"^Active assignments:\s*(\d+)\s*$", billing, re.M) == ["0"]
                            and not assignments(release_call("sessions"))):
                        outcome = "reconciled_empty"
                    if retain_blocked:
                        raise Failure("blocked allocation; use release to reconcile the lease")
                    self.blocked_receipt(outcome)
                attempt_id = j.get("campaign_attempt_id")
                reclaimed = j.get("workspace") and not ep and j.get("endpoint")
                if reclaimed and (inventory is None or assignments(inventory) or rate != 0 or
                        re.findall(r"^Active assignments:\s*(\d+)\s*$", billing, re.M) != ["0"]
                        or assignments(release_call("sessions"))):
                    raise Transport("workspace closure not yet confirmed")
                if attempt_id and (j.get("stop_acknowledged") or reclaimed) and re.fullmatch(r"[0-9a-f]{32}", attempt_id):
                    receipts = self.home / "terminated"
                    receipts.mkdir(mode=0o700, exist_ok=True)
                    save(receipts / (attempt_id + ".json"), dict(
                        attempt_id=attempt_id, started=j["started"], ended=self.now(),
                        peak_rate=j["peak"], debit=j["debit"], hardware=j["hardware"],
                        confirmed_stop=True, **({"provider_ended": True} if reclaimed else {})))
                    sync_directory(receipts)
                if route and attempt_id and not j["endpoint"] and not j.get("allocation_blocked"):
                    if (not j.get("baseline_idle") or assignments(inventory) or rate != 0
                            or re.findall(r"^Active assignments:\s*(\d+)\s*$", billing, re.M) != ["0"]
                            or assignments(release_call("sessions"))):
                        raise Failure("allocation outcome unresolved; reservation retained")
                    receipts = self.home / "terminated"
                    receipts.mkdir(mode=0o700, exist_ok=True)
                    receipt_path = receipts / (attempt_id + ".json")
                    evidence = dict(attempt_id=attempt_id, started=j["started"], peak_rate=j["peak"],
                                    hardware=j["hardware"], confirmed_stop=False, confirmed_empty=True,
                                    subject_route_digest=j["subject_route_digest"])
                    if os.path.lexists(receipt_path):
                        existing = private_preflight_json(receipt_path, 4096)
                        if {k: v for k, v in existing.items() if k not in ("ended", "debit")} != evidence:
                            raise Failure("conflicting allocation clearance; reservation retained")
                    else:
                        save(receipt_path, dict(evidence, ended=self.now(),
                                                debit=max(j["debit"], j["balance"] - balance, 0)))
                    sync_directory(receipts)
                self.lease.unlink()
                (self.home / (j["name"] + ".cancel")).unlink(missing_ok=True)
                return
            except Transport as exc:
                if attempt == 2:
                    raise Failure(f"release unconfirmed: {exc}; retry release with the same CLI authorization") from exc
                time.sleep(min(1, max(0, deadline - time.monotonic())))

    def create(self, spec, cap, seconds, started):
        def preflight(cmd):
            left = seconds - (self.now() - started)
            if left <= 0:
                raise Failure("timeout reached before allocation")
            return cli(self.home, [cmd], min(RPC, left))

        resuming = self.job is not None
        route = subject_route(self.home, self.job)
        if route:
            import subject_dispatch
            if os.path.lexists(self.home / "not_submitted" / (route.name[7:] + ".json")):
                raise Failure("preflight release committed; finish release")
            attempt = os.environ.get("STUDIO_CAMPAIGN_ATTEMPT_ID")
            if attempt and route.name != "studio-" + attempt:
                raise Failure("attempt and private route disagree")
            if not self.job:
                self.job = dict(**spec, budget=cap, timeout=seconds, started=started,
                                phase="preflight", name=route.name, campaign_attempt_id=route.name[7:],
                                subject_lease=str(route),
                                subject_route_digest=subject_dispatch.snapshot(route))
                self.persist()
                sync_directory(self.home)
            started = self.job["started"]
        billing = preflight("usage")
        balance, rate = usage(billing)
        raw_sessions = preflight("sessions")
        rows = assignments(raw_sessions)
        if resuming and self.job["phase"] == "preflight":
            original = {"hardware": self.job["hardware"], "drive": self.job.get("drive", False)}
            if self.job.get("workspace"):
                original["workspace"] = True
            comparable = {key: spec[key] for key in original}
            if comparable != original or cap != self.job["budget"] or seconds != self.job["timeout"]:
                raise Failure("workspace recovery arguments differ from the original lease")
            # No assignment has been submitted. Resume this exact preflight as
            # a new allocation instead of requiring a nonexistent endpoint.
            resuming = False
        if resuming:
            if (self.job["phase"] not in ("allocating", "armed", "running", "workspace", "release_pending")
                    or self.job.get("workspace") is not True
                    or spec != {"hardware": self.job["hardware"], "drive": self.job.get("drive", False),
                                "workspace": True}
                    or cap != self.job["budget"] or seconds != self.job["timeout"]):
                raise Failure("workspace recovery arguments differ from the original lease")
            if not self.locate(raw_sessions, recover_orphan=True):
                raise Failure("original workspace assignment is unavailable")
            if self.job.get("recovered_unnamed_assignment"):
                self.left()
                endpoint = self.job["endpoint"]
                if rows[endpoint][0] != self.job["name"]:
                    os.environ["STUDIO_RECOVER_ENDPOINT"] = endpoint
                    try:
                        cli(self.home, ["rebind", "-s", self.job["name"], endpoint],
                            min(RPC, self.left()))
                    finally:
                        os.environ.pop("STUDIO_RECOVER_ENDPOINT", None)
                if not self.locate(preflight("sessions")):
                    raise Failure("recovered workspace session is not bound to its original name")
                self.job.pop("recovered_unnamed_assignment")
            self.job["phase"] = "allocating"
            self.persist()
            return
        reserve = os.environ.get("STUDIO_CAMPAIGN_ACCOUNT_RESERVE")
        if reserve is not None:
            if not route:
                raise Failure("account reserve requires a verified campaign lease")
            reserve = float(reserve)
            if not math.isfinite(reserve) or reserve <= 0:
                raise Failure("invalid account reserve")
        idle = not rows and rate == 0 and re.findall(r"^Active assignments:\s*(\d+)\s*$", billing, re.M) == ["0"]
        failure = None
        if (spec.get("workspace") or reserve is not None) and not idle:
            failure = Failure("allocation requires an idle compute account")
        elif reserve is not None and cap > balance - reserve + 1e-9:
            failure = Failure("account balance fell below the reservation and protected reserve")
        if failure is not None:
            if reserve is not None:
                try:
                    self.release_preflight()
                except (OSError, ValueError, Failure) as cleanup_error:
                    raise Failure(f"{failure}; cleanup: {cleanup_error}") from failure
            raise failure
        if reserve is not None:
            self.job["account_reserve"] = reserve
        if not route:
            self.job = dict(**spec, budget=cap, timeout=seconds, started=started,
                            name="studio-"+uuid.uuid4().hex)
        rates = WORKSPACE_FLOOR if spec.get("workspace") else FLOOR
        self.job.update(allocation_started=self.now(), peak=max(rates[spec["hardware"]],rate),
                        debit=0, balance=balance, prior=list(rows), endpoint=None, phase="allocating")
        self.job.update(baseline_idle=idle,
                        campaign_attempt_id=route.name[7:] if route else os.environ.get("STUDIO_CAMPAIGN_ATTEMPT_ID"))
        self.left()
        j = self.job
        candidates = spec.get("hardware_candidates", [spec["hardware"]])
        limit = spec.get("attempt_limit", 1)
        for attempt in range(limit):
            hardware = candidates[min(attempt, len(candidates) - 1)]
            j.update(hardware=hardware, peak=max(j["peak"], rates[hardware]),
                     allocation_attempts=attempt + 1, allocation_started=self.now())
            self.left()
            self.persist()
            if route:
                sync_directory(self.home)  # allocating must survive a crash before provider submission
            args = ["new", "-s", j["name"]]
            if hardware != "cpu":
                args.extend(["--gpu", hardware])
            try:
                try:
                    self.call(*args)
                except TransientTransport:
                    # The official CLI can assign the VM and fail before its
                    # local session name is persisted. Recover that one exact
                    # assignment before considering any provider-side retry.
                    if not self.confirm_inventory(rows):
                        raise
                return
            except (ServiceUnavailable, UnavailableReason) as allocation_error:
                j.setdefault("allocation_errors", []).append(str(allocation_error))
                self.persist()
                try:
                    if attempt + 1 < limit:
                        time.sleep(min(attempt + 1, self.left()))
                    if self.confirm_inventory(rows):
                        return
                except Failure as exc:
                    raise Failure(f"{allocation_error}; {exc}") from exc
                if attempt + 1 == limit or isinstance(allocation_error, UnavailableReason):
                    j.update(phase="release_pending", allocation_blocked=(
                        "HTTP 503" if isinstance(allocation_error, ServiceUnavailable) else "service unavailable"))
                    self.persist()
                    self.blocked_receipt("pending")
                    raise Failure(f"allocation blocked: {allocation_error}") from allocation_error

    def confirm_inventory(self, prior_rows):
        billing = self.meter()
        raw = self.call("sessions")
        ep = self.locate(raw)
        if ep:
            return ep
        counts = re.findall(r"^Active assignments:\s*(\d+)\s*$", billing, re.M)
        rows = assignments(raw)
        if (len(counts) != 1 or int(counts[0]) != len(rows)
                or rows != prior_rows):
            raise Failure("allocation inventory unconfirmed; lease retained")
        return None

    def mount_drive(self, session):
        try:
            self.call("drivemount", *session, "/content/drive")
            # An exec timeout is an idle kernel wait, not proof that FUSE failed.
            # Allow initialization to settle without an open-ended polling loop.
            probe = (
                "from pathlib import Path\nimport os,json\n"
                "ready=os.path.ismount('/content/drive') and Path('/content/drive/MyDrive').is_dir()\n"
                "print('STUDIO_DRIVE_READY' if ready else 'STUDIO_DRIVE_NOT_READY')\n"
                "print('STUDIO_DRIVE_PROBE '+json.dumps({'mount':os.path.ismount('/content/drive'),"
                "'my_drive':Path('/content/drive/MyDrive').is_dir()}))")
            last_error = "verification not attempted"
            for attempt in range(1, DRIVE_PROBE_ATTEMPTS + 1):
                try:
                    result = self.call("exec", *session, code=probe)
                except TransientTransport as exc:
                    last_error = f"probe {attempt}: command channel timed out"
                    print(json.dumps({"event": "drive_probe_transport_timeout",
                                      "attempt": attempt, "error": str(exc)}),
                          file=sys.stderr, flush=True)
                else:
                    if "STUDIO_DRIVE_READY" in result.splitlines():
                        return
                    detail = [line[19:] for line in result.splitlines()
                              if line.startswith("STUDIO_DRIVE_PROBE ")]
                    last_error = f"probe {attempt}: mount directory not ready"
                    print(json.dumps({"event": "drive_probe_not_ready", "attempt": attempt,
                                      "observed": json.loads(detail[0]) if len(detail) == 1 else None}),
                          file=sys.stderr, flush=True)
                if attempt < DRIVE_PROBE_ATTEMPTS:
                    time.sleep(min(DRIVE_PROBE_DELAY, self.left()))
            raise Transport(last_error)
        except Transport as exc:
            raise Failure(f"Drive mount unconfirmed: {exc}") from exc

    def download_result(self, session, root, receipt, part):
        output = self.job["output"]
        if not self.job.get("chunked_download"):
            try:
                self.call("download", *session, root + "/" + output, part)
            except Transport as exc:
                raise ResultTransferFailure("result transfer pending; resume the original lease") from exc
            return
        size = receipt.get("bytes")
        if type(size) is not int or not 0 < size <= (32 << 20) + (64 << 10):
            raise Failure("invalid TRELLIS result size")
        existing = part.stat().st_size if part.exists() else 0
        if existing > size:
            raise Failure("partial result exceeds the recorded result size")
        with part.open("ab") as stream:
            for offset in range(existing, size, DOWNLOAD_CHUNK):
                length = min(DOWNLOAD_CHUNK, size - offset)
                name = f"result-part-{offset}"
                code = f"""from pathlib import Path
r = Path({root!r})
with (r / {output!r}).open('rb') as source:
    source.seek({offset!r})
    data = source.read({length!r})
if len(data) != {length!r}:
    raise ValueError('short result chunk')
(r / {name!r}).write_bytes(data)
print('STUDIO_PART_READY')
"""
                try:
                    prepared = self.call('exec', *session, code=code)
                except Transport as exc:
                    raise ResultTransferFailure("result transfer pending; resume the original lease") from exc
                if 'STUDIO_PART_READY' not in prepared.splitlines():
                    raise ResultTransferFailure("result transfer pending; resume the original lease")
                piece = part.with_name(name)
                try:
                    self.call("download", *session, root + "/" + name, piece)
                except Transport as exc:
                    raise ResultTransferFailure("result transfer pending; resume the original lease") from exc
                if piece.stat().st_size != length:
                    raise ResultTransferFailure("result transfer pending; resume the original lease")
                with piece.open("rb") as source:
                    stream.write(source.read(DOWNLOAD_CHUNK))
                piece.unlink()
                stream.flush()
                os.fsync(stream.fileno())
                self.job["download_offset"] = offset + length
                self.persist()

    def work(self, files, dest):
        j = self.job
        if not self.locate(self.call("sessions")):
            raise Failure("owned assignment unavailable")
        self.meter()
        session = ["-s", j["name"]]
        def cell(code, marker):
            raw = self.call("exec", *session, code=code)
            if marker not in raw.splitlines():
                raise Transport("missing remote acknowledgement")
        if j["phase"] == "allocating":
            ttl = self.left()
            cell(arm_code(j, ttl), "STUDIO_ARMED")
            j["phase"] = "armed"
            self.persist()
        if j["phase"] == "armed" and j["drive"]:
            self.mount_drive(session)
            j["phase"] = "mounted"
            self.persist()
        launch_job = j
        if j.get("ticket_asset") and j["phase"] == "armed":
            digest = sha(files["input.ticket"])
            if digest != self.ticket_digest:
                raise Failure("ticket changed before staging")
            wire = "input-" + digest + ".ticket"
            probe = ticket_cell(j, f"""os.kill(int((r/'armed').read_text()),0)
if (r/'launched').exists():
    print('STUDIO_ALREADY_LAUNCHED')
else:
    fd=os.open(r/{wire!r}, os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    os.close(fd)
    (r/'ticket.generation').write_text({digest!r})
    print('STUDIO_TICKET_READY')
""")
            markers = [line for line in self.call("exec", *session, code=probe).splitlines()
                       if line in ("STUDIO_ALREADY_LAUNCHED", "STUDIO_TICKET_READY")]
            if markers == ["STUDIO_ALREADY_LAUNCHED"]:
                j["phase"] = "running"
                self.persist()
            elif markers == ["STUDIO_TICKET_READY"]:
                j["uploads"]["input.ticket"] = digest
                self.persist()
                files = {"job.py": files["job.py"], wire: files["input.ticket"]}
                launch_job = dict(j, input=wire, uploads={"job.py": j["uploads"]["job.py"], wire: digest})
            else:
                raise Transport("ambiguous ticket staging acknowledgement")
        elif j["phase"] == "armed" and j["input"] == "input.ticket":
            # A lost launch acknowledgement must not re-upload a consumed capability.
            root = remote(j)
            probe = (f"from pathlib import Path\nimport os\nr=Path({root!r})\n"
                     "if (r/'launched').exists(): print('STUDIO_ALREADY_LAUNCHED')\n"
                     "else:\n"
                     "    p=r/'input.ticket'\n"
                     "    fd=os.open(p, os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW, 0o600)\n"
                     "    os.fchmod(fd, 0o600)\n    os.close(fd)\n    print('STUDIO_TICKET_READY')")
            markers = self.call("exec", *session, code=probe).splitlines()
            if "STUDIO_ALREADY_LAUNCHED" in markers:
                j["phase"] = "running"
                self.persist()
            elif "STUDIO_TICKET_READY" not in markers:
                raise Transport("private upload staging unconfirmed")
        if j["phase"] in ("armed", "mounted"):
            for name, path in files.items():
                self.meter()
                self.call("upload", *session, path, remote(j)+"/"+name)
            self.meter()
            launch = launch_code(launch_job)
            if j.get("ticket_asset"):
                launch = ticket_cell(j, "if not (r/'launched').exists() and "
                                     f"(r/'ticket.generation').read_text() != {digest!r}:\n"
                                     "    raise RuntimeError('superseded ticket')\n" + launch)
            cell(launch, "STUDIO_LAUNCHED")
            j["phase"] = "running"
            self.persist()
        while True:
            self.meter()
            root = remote(j)
            code = (f"from pathlib import Path\nimport time\nr=Path({root!r})\n"
                    f"(r/'deadline.tmp').write_text(str(time.monotonic()+{self.left()!r}))\n"
                    "(r/'deadline.tmp').replace(r/'deadline')\np=r/'result.json'\n"
                    "print('STUDIO_RESULT '+(p.read_text() if p.exists() else 'null'))")
            raw = self.call("exec", *session, code=code)
            lines=[s[14:] for s in raw.splitlines() if s.startswith("STUDIO_RESULT ")]
            if len(lines)!=1:
                raise Transport("missing worker status")
            receipt=json.loads(lines[0])
            if receipt is not None:
                break
            time.sleep(min(POLL, self.left()))
        if type(receipt.get("code")) is not int or receipt["code"] != 0:
            raise Failure(worker_error(receipt))
        evidence = None
        if j.get("blender_evidence") or ("blender" in receipt and j["drive"] and j["input"] == "input.blend" and j["output"] == "output.png"):
            report = blender_evidence(receipt.get("blender"), receipt["sha256"], j["hardware"],
                                      j.get("cycles_backend"), drive=j["drive"])
            evidence = (json.dumps(report, sort_keys=True, allow_nan=False) + "\n").encode("ascii")
        part = dest.with_name("." + dest.name + "." + j["name"] + ".part")
        self.download_result(session, root, receipt, part)
        if sha(part) != receipt["sha256"]:
            if j.get("chunked_download"):
                part.unlink(missing_ok=True)
                self.job.pop("download_offset", None)
                self.persist()
                raise ResultTransferFailure("result checksum mismatch; retry the original lease")
            raise Transport("output checksum mismatch")
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            staged_output = Path(tmp) / "output"
            os.link(part, staged_output)
            self.meter()
            if evidence is not None:
                sidecar = dest.with_suffix(".evidence.json")
                staged = Path(tmp) / "evidence"
                staged.write_bytes(evidence)
                try:
                    os.link(staged, sidecar)
                except FileExistsError:
                    with os.fdopen(os.open(sidecar, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as previous:
                        if not stat.S_ISREG(os.fstat(previous.fileno()).st_mode) or previous.read(len(evidence) + 1) != evidence:
                            raise Failure("Conflicting Blender evidence file")
            os.link(staged_output, dest)
        part.unlink(missing_ok=True)
        return {"ok":True,"sha256":receipt["sha256"],"hardware":j["hardware"],
                "budget_cu":j["budget"],"elapsed_before_release_s":round(self.now()-j["started"],2),
                "observed_account_debit_before_release_cu":j["debit"],
                "planning_rate_cu_per_hour":j["peak"]}

    def workspace(self, args):
        if (self.job is not None and self.job.get("phase") not in (
                "preflight", "allocating", "armed", "running", "workspace", "release_pending")):
            raise Failure("workspace requires a new, verified campaign lease")
        if self.job is None and not subject_route(self.home, None):
            raise Failure("workspace requires a verified campaign lease")
        if args.budget_cu > 5:
            raise Failure("preview limit is 5 CU per workspace")
        close_reason = "limit"
        try:
            self.create({"hardware": args.hardware, "drive": getattr(args, "drive", False), "workspace": True},
                        args.budget_cu, args.timeout, self.now())
            if not self.locate(self.call("sessions")):
                raise Failure("owned workspace unavailable")
            self.meter()
            j = self.job
            initial = self.left()
            session = ("-s", j["name"])
            raw = self.call("exec", *session, code=arm_code(j, initial))
            if "STUDIO_ARMED" not in raw.splitlines():
                raise Failure("workspace watchdog was not confirmed")
            if j["drive"]:
                self.mount_drive(session)
            deadline = self.now() + min(initial, self.left())
            j.update(phase="workspace", workspace_deadline=min(j.get("workspace_deadline", deadline), deadline))
            self.persist()
            print(json.dumps({"ok": True, "workspace_id": j["campaign_attempt_id"],
                              "phase": "workspace", "hardware": j["hardware"],
                              "budget_cu": j["budget"], "estimated_release_epoch": j["workspace_deadline"]}),
                  flush=True)
            inventory_retries = 0
            while True:
                try:
                    was_degraded = j.get("workspace_usage_degraded")
                    try:
                        self.meter()
                    except Transport as exc:
                        if not workspace_read_retryable("usage", exc):
                            raise
                        j["workspace_usage_degraded"] = True
                        self.persist()
                        print(json.dumps({"event": "workspace_metering_degraded",
                                          "expires_at": j["workspace_usage_verified_at"] + WORKSPACE_USAGE_GRACE,
                                          "error": str(exc)}), file=sys.stderr, flush=True)
                        self.left()
                    else:
                        if was_degraded:
                            print(json.dumps({"event": "workspace_metering_recovered"}),
                                  file=sys.stderr, flush=True)
                    try:
                        inventory = self.call("sessions")
                        endpoint = self.locate(inventory)
                    except Transport as exc:
                        inventory_retries += 1
                        print(json.dumps({"event": "workspace_inventory_error", "consecutive": inventory_retries,
                                          "error": str(exc)}), file=sys.stderr, flush=True)
                        now = self.now()
                        if (not workspace_read_retryable("sessions", exc)
                                or inventory_retries > WORKSPACE_INVENTORY_RETRIES
                                or j.get("workspace_usage_degraded")
                                or now + remaining(j, now) < j["workspace_deadline"] - 2):
                            raise
                        time.sleep(min(POLL, self.left()))
                        continue
                    inventory_retries = 0
                    if not endpoint:
                        close_reason = "provider_ended"
                        break
                    if j.get("workspace_usage_degraded") and set(assignments(inventory)) != {endpoint}:
                        raise Failure("workspace usage unverified with another active assignment")
                    # Idle workspaces perform account telemetry, with no periodic kernel activity.
                    # A shorter authorization window is sent to the watchdog only when it changes.
                    now = self.now()
                    delay = remaining(j, now)
                    revised = now + delay
                    if revised < j["workspace_deadline"] - 2:
                        if j.get("workspace_usage_degraded"):
                            raise Failure("workspace billing estimate shortened during degraded metering")
                        root = remote(j)
                        code = (f"from pathlib import Path\nimport time\nr=Path({root!r})\n"
                                f"(r/'deadline.tmp').write_text(str(time.monotonic()+{delay!r}))\n"
                                "(r/'deadline.tmp').replace(r/'deadline')\nprint('STUDIO_LIMIT')")
                        response = self.call("exec", *session, code=code)
                        if "STUDIO_LIMIT" not in response.splitlines():
                            raise Failure("workspace deadline update was not confirmed")
                        j["workspace_deadline"] = revised
                        self.persist()
                    time.sleep(min(POLL, self.left()))
                except Failure as exc:
                    if str(exc) == "release requested":
                        close_reason = "owner_requested"
                        break
                    if str(exc) == "budget or timeout reached":
                        break
                    raise
        except BaseException as primary:
            if os.environ.get("STUDIO_DEBUG_RECOVERY") == "1":
                import traceback
                traceback.print_exc()
            if self.lease.exists() and self.job["phase"] != "preflight":
                try:
                    self.cleanup(retain_blocked=True)
                except BaseException as cleanup_error:
                    raise Failure(f"{str(primary) or type(primary).__name__}; cleanup: "
                                  f"{str(cleanup_error) or type(cleanup_error).__name__}") from primary
            raise
        self.cleanup()
        return {"ok": True, "phase": "released", "reason": close_reason}

    def run(self, args):
        if args.budget_cu > 5:
            raise Failure("preview limit is 5 CU per job")
        started = self.now()
        dest=args.output.absolute()
        if not dest.parent.is_dir() or dest.is_dir():
            raise Failure("output requires an existing parent directory and a file destination")
        files={"job.py":args.script.resolve()}
        inp = "input"+args.input.suffix if args.input else ""
        if inp:
            files[inp]=args.input.resolve()
        if dest in files.values() or not all(p.is_file() for p in files.values()):
            raise Failure("invalid input/script or overlapping output path")
        spec=dict(hardware=args.hardware,drive=args.drive,input=inp,output="output"+dest.suffix,
                  destination=str(dest),uploads={n:sha(p) for n,p in files.items()})
        if getattr(args, "chunked_download", False):
            if args.hardware != "L4" or inp != "input.png" or dest.suffix != ".zip":
                raise Failure("chunked retrieval requires the L4 PNG-to-ZIP recipe")
            spec["chunked_download"] = True
        if self.job and bool(self.job.get("chunked_download")) != bool(spec.get("chunked_download")):
            raise Failure("resume requires the original result transfer mode")
        if getattr(args, "blender_evidence", False):
            if args.hardware not in ("T4", "L4") or inp != "input.blend" or dest.suffix != ".png":
                raise Failure("Blender evidence requires a packed scene and GPU PNG render")
            spec["blender_evidence"] = True
        if self.job and bool(self.job.get("blender_evidence")) != bool(spec.get("blender_evidence")):
            raise Failure("resume requires the original Blender evidence mode")
        cycles_backend = getattr(args, "cycles_backend", None)
        if cycles_backend:
            if args.hardware not in ("T4", "L4") or inp != "input.blend":
                raise Failure("Cycles backend requires a packed Blender scene on a GPU")
            spec["cycles_backend"] = cycles_backend
        if self.job and self.job.get("cycles_backend") != cycles_backend:
            raise Failure("resume requires the original Cycles backend")
        drive_vault = getattr(args, "blender_drive_vault", None)
        if drive_vault is not None:
            import profiles
            if (not args.drive or args.hardware not in ("T4", "L4") or inp != "input.blend"
                    or not profiles.valid_directory(drive_vault)):
                raise Failure("Blender Drive vault requires a canonical directory and a packed GPU scene with Drive")
            spec["blender_drive_vault"] = drive_vault
        if self.job and self.job.get("blender_drive_vault") != drive_vault:
            raise Failure("resume requires the original Blender Drive vault")
        candidates = getattr(args, "hardware_candidate", None) or []
        if args.allocation_attempts != 1:
            spec["attempt_limit"] = args.allocation_attempts
        if candidates:
            spec["hardware_candidates"] = list(dict.fromkeys([args.hardware, *candidates]))
        recipe = getattr(args, "ticket_recipe", None)
        resume_ticket = getattr(args, "resume_ticket", False)
        if resume_ticket and (not recipe or not self.job):
            raise Failure("ticket resume requires its original lease")
        if recipe:
            attempt = os.environ.get("STUDIO_CAMPAIGN_ATTEMPT_ID", "")
            if (not re.fullmatch("[a-f0-9]{32}", attempt) or args.hardware != "cpu" or args.drive
                    or args.allocation_attempts != 1 or candidates or inp != "input.ticket"
                    or args.input.is_symlink() or (self.job and
                    (not resume_ticket or self.job.get("campaign_attempt_id") != attempt))):
                raise Failure("ticket renewal requires its original fixed CPU campaign")
            self.ticket_digest = spec["uploads"][inp]
            spec["ticket_asset"] = ticket_asset(args.input, recipe, self.ticket_digest)
        if self.job and self.job.get("ticket_asset") and not recipe:
            raise Failure("resume requires the original ticket recipe")
        if self.job:
            saved = dict(self.job)
            if saved.get("hardware_candidates"):
                saved["hardware"] = saved["hardware_candidates"][0]
            expected = dict(spec, budget=args.budget_cu, timeout=args.timeout)
            if recipe:
                if saved["phase"] not in ("preflight", "allocating", "armed", "running", "result_pending"):
                    raise Failure("incompatible ticket resume phase")
                if saved["phase"] == "preflight" and (not subject_route(self.home, self.job)
                        or not saved.keys() <= PREFLIGHT_FIELDS):
                    raise Failure("ambiguous preflight lease")
                # Only the capability bytes may differ. All other keys, including job.py
                # and the original content identity, still pass the ordinary comparison.
                if "ticket_asset" in saved:
                    if not re.fullmatch("[0-9a-f]{64}", saved["uploads"].get(inp) or ""):
                        raise Failure("invalid leased ticket digest")
                    expected["uploads"] = {**spec["uploads"], inp: saved["uploads"].get(inp)}
                else:
                    # Pre-upgrade leases have no trustworthy content identity.
                    # Only an exact replay can use their original transport.
                    del expected["ticket_asset"]
                    del spec["ticket_asset"]
            if (saved["phase"] == "release_pending" or
                    saved.get("attempt_limit", 1) != args.allocation_attempts or
                    saved.get("hardware_candidates") != spec.get("hardware_candidates") or
                    any(saved.get(k) != v for k, v in expected.items())):
                raise Failure("existing lease; resume with identical arguments or use release")
        try:
            if not self.job or self.job.get("phase") == "preflight":
                if recipe and self.job:
                    self.job["uploads"] = spec["uploads"].copy()
                    self.persist()
                    started = self.job["started"]
                self.create(spec,args.budget_cu,args.timeout,started)
            while True:
                try:
                    result = self.work(files,dest)
                    break
                except Transport:
                    retries = self.job.get("work_retries", 0)
                    if retries >= 2:
                        raise
                    self.job["work_retries"] = retries + 1
                    self.persist()
                    time.sleep(min(1, self.left()))
        except BaseException as primary:
            if os.environ.get("STUDIO_DEBUG_RECOVERY") == "1":
                import traceback
                traceback.print_exc()
            if isinstance(primary, ResultTransferFailure) and self.lease.exists() and self.job.get("phase") not in ("preflight", "release_pending"):
                self.job["phase"] = "result_pending"
                self.job["result_transfer_error"] = str(primary)
                self.persist()
                raise
            if self.lease.exists() and self.job.get("phase") != "preflight":
                try:
                    self.cleanup(retain_blocked=True)
                except BaseException as cleanup_error:
                    raise Failure(f"{str(primary) or type(primary).__name__}; cleanup: {str(cleanup_error) or type(cleanup_error).__name__}") from primary
            raise
        if self.lease.exists():
            self.cleanup()
        return result


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    commands=p.add_subparsers(dest="cmd",required=True)
    run=commands.add_parser("run")
    run.add_argument("--script",type=Path,required=True)
    run.add_argument("--hardware",choices=list(FLOOR),required=True)
    run.add_argument("--allocation-attempts", type=int, choices=range(1, MAX_ALLOCATION_ATTEMPTS + 1), default=1)
    run.add_argument("--hardware-candidate", choices=list(FLOOR), action="append",
                     help="explicit alternative after a confirmed allocation HTTP 503 (repeatable)")
    run.add_argument("--budget-cu",type=number,required=True)
    run.add_argument("--timeout",type=number,required=True)
    run.add_argument("--drive", action="store_true", help="mount Google Drive at /content/drive")
    run.add_argument("--ticket-recipe", choices=("cpu-blender-restore", "cpu-ue-project"))
    run.add_argument("--resume-ticket", action="store_true")
    run.add_argument("--chunked-download", action="store_true")
    run.add_argument("--cycles-backend", choices=("CUDA", "OPTIX"))
    run.add_argument("--blender-evidence", action="store_true", help="Require a verified Cycles PNG receipt")
    run.add_argument("--blender-drive-vault", help="canonical Blender vault directory under MyDrive")
    run.add_argument("--input",type=Path)
    run.add_argument("--output",type=Path,required=True)
    workspace = commands.add_parser("workspace")
    workspace.add_argument("--hardware", choices=list(WORKSPACE_FLOOR), required=True)
    workspace.add_argument("--budget-cu", type=number, required=True)
    workspace.add_argument("--timeout", type=number, required=True)
    workspace.add_argument("--drive", action="store_true")
    commands.add_parser("status")
    release = commands.add_parser("release")
    release.add_argument("--workspace-id")
    return p


def main(argv=None):
    args=parser().parse_args(argv)
    home=Path(os.environ.get("STUDIO_COMPUTE_STATE", Path(os.environ.get(
        "XDG_STATE_HOME",Path.home()/".local/state"))/"ai-game-studio/compute")).expanduser().resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (home/"operation.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            busy=False
        except BlockingIOError:
            busy=True
        executor=Executor(home)
        j=executor.job
        subject_route(home, j)
        if args.cmd == "release" and args.workspace_id is not None and (
                not j or not j.get("workspace") or j.get("campaign_attempt_id") != args.workspace_id):
            raise Failure("workspace identity changed")
        if args.cmd=="status":
            status = dict(ok=True,busy=busy,phase=j["phase"] if j else "idle",
                        hardware=j["hardware"] if j else None, lease=bool(j))
            if j and j.get("allocation_blocked"):
                status.update(allocation_blocked=j["allocation_blocked"], allocation_attempts=j["allocation_attempts"])
            return status
        if busy:
            if args.cmd=="release" and j:
                (home/(j["name"]+".cancel")).touch(mode=0o600)
                return dict(ok=True,phase="release_requested")
            raise Failure("another operation holds the compute lock")
        if args.cmd=="release":
            if j and j.get("phase") == "preflight":
                executor.release_preflight()
            elif j:
                executor.cleanup()
            return dict(ok=True,phase="idle")
        return executor.workspace(args) if args.cmd == "workspace" else executor.run(args)


if __name__ == "__main__":
    os.umask(0o077)
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        print(json.dumps(main()))
    except (Failure, ValueError, OSError, KeyboardInterrupt) as err:
        print(json.dumps({"ok":False,"error":str(err) or "interrupted"}), file=sys.stderr)
        sys.exit(1)
