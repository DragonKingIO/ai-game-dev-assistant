"""Shared POSIX job service. State and grants are controlled by the local owner.

STUDIO_JOB_STATE points to a mode-0700 directory. To register one cloud run,
create profiles/NAME/{profile.json,authorization.json} and bind the existing campaign directory with owner-bind.
Use private directories and owner-only files. All clients must share STUDIO_JOB_STATE. authorization.json contains timeout (seconds, 1..3600)
and profile_sha256. Native mounting requires the local grant to set native_drive to true.
On activated multi-meter ledgers the owner must also supply account (alias), registration
(32 hex) and compute_subject (64 hex digest) in authorization.json. Legacy grants omit all three.
Submission consumes the grant even if launch fails.
Clients can reference only a preset name or a completed job, never a path.
"""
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
import base64
import contextlib
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import signal
import stat
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid
import zipfile

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import asset_format
import asset_preview
import compute
import multi_meter
import profiles
import account_read
import studio

OPS = ["fixture", "inspect", "backup", "restore", "cloud"]
ID = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
PROFILE = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,47}$"}
OP = {"type": "string", "enum": OPS}
TOOLS = {
    "capabilities": ("List registered capabilities and supported job operations.", {}, []),
    "doctor": ("Check local dependencies without allocation.", {}, []),
    "balance": ("Read Colab account credit and the shared campaign budget separately, without allocation. "
                "Use estimate with a registered cloud profile to check task-specific authorization.", {}, []),
    "estimate": ("Show the planning cost and registered campaign ceiling.",
                 {"operation": OP, "profile": PROFILE}, ["operation"]),
    "plan": ("Plan without allocating compute.", {"task": {"type": "string", "maxLength": 2048}}, ["task"]),
    "job_submit": ("Submit fixture, inspect, backup, restore, or a preregistered cloud profile. "
                   "Asset operations require source_job_id. Cloud requires profile.",
                   {"operation": OP, "source_job_id": ID, "profile": PROFILE}, ["operation"]),
    **{f"job_{key}": (description, {"job_id": ID}, ["job_id"]) for key, description in {
        "status": "Get durable job state.", "logs": "Read job lifecycle events.",
        "cancel": "Request cancellation."}.items()},
}
LIVE = {"queued", "running", "cancelling"}
PAGE = 192 * 1024
TOOLS["job_result"] = ("Read a completed result by ID. Use metadata_only=true for its name, bytes, SHA-256 and "
                       "recorded archive members without the file payload. To download, start at offset=0 and use "
                       "exactly the returned next_offset until it is null. Set artifact to a recorded PNG filename "
                       "for the original archived image. For a minimal static GLB use preview=png.",
                       {"job_id": ID, "offset": {"type": "integer", "minimum": 0, "multipleOf": PAGE},
                        "metadata_only": {"type": "boolean"},
                        "artifact": {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.png$"},
                        "preview": {"type": "string", "enum": ["png"]}},
                       ["job_id"])
INLINE = 1024 * 1024
IMAGE_LIMIT = 512 * 1024
FILE_LIMIT = 128 << 20
MAX_JOBS = 256
MAX_ACTIVE = 2
FILENAMES = {"import": "asset.glb", "fixture": "asset.glb", "inspect": "inspection.json", "backup": "backup.zip",
             "restore": "asset.glb", "cloud": "acceptance.zip"}


class Rejected(ValueError):
    pass


class LocalCancellation(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Rejected(message)


def tools_list():
    return [{"name": name, "description": description,
             "inputSchema": {"type": "object", "properties": copy.deepcopy(fields),
                             "required": list(required), "additionalProperties": False}}
            for name, (description, fields, required) in TOOLS.items()]


def validate(name, args):
    require(isinstance(name, str) and name in TOOLS and type(args) is dict, "Unknown tool or invalid arguments")
    _, fields, required = TOOLS[name]
    require(set(required) <= args.keys() <= fields.keys(), "Unexpected or missing argument")
    for key, value in args.items():
        field = fields[key]
        if key == "offset":
            require(type(value) is int and 0 <= value <= FILE_LIMIT and value % PAGE == 0, "Invalid page offset")
            continue
        if key == "metadata_only":
            require(type(value) is bool, "metadata_only must be boolean")
            continue
        require(type(value) is str and 0 < len(value) <= field.get("maxLength", 128)
                and value.strip() and "\0" not in value, "Invalid " + key)
        if "enum" in field:
            require(value in field["enum"], "Unsupported operation")
        if "pattern" in field:
            require(re.fullmatch(field["pattern"], value), "Invalid " + key)
    require(not args.get("metadata_only") or {"offset", "preview", "artifact"}.isdisjoint(args),
            "metadata_only cannot be combined with offset, preview or artifact")
    require("artifact" not in args or {"offset", "preview"}.isdisjoint(args),
            "artifact cannot be combined with offset or preview")
    if name in {"estimate", "job_submit"}:
        op = args["operation"]
        require(("profile" in args) == (op == "cloud"), "Cloud requires a registered profile name")
        if name == "job_submit":
            require(("source_job_id" in args) == (op in {"inspect", "backup", "restore"}),
                    "Unexpected or missing source_job_id")


def private(path, directory=False):
    s = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(s.st_mode) and s.st_uid == os.getuid() and not (s.st_mode & 0o077)
            and (directory or s.st_nlink == 1), "Unsafe service state permissions or file type")
    return path


def root():
    default = Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local/state")) / "ai-game-studio/jobs"
    path = Path(os.getenv("STUDIO_JOB_STATE", default)).expanduser()
    require(path.is_absolute() and ".." not in path.parts, "Invalid state directory")
    # Reject replaceable parent components (allow the OS sticky temporary directory).
    # Walk both the supplied hierarchy and real ancestry (macOS /var is a symlink).
    for parent in dict.fromkeys([*reversed(path.parents), *reversed(path.resolve().parents)]):
        if parent.is_symlink():
            require(parent.lstat().st_uid == 0, "Unsafe state parent symlink")
        if not parent.exists():
            parent.mkdir(mode=0o700, exist_ok=True)
        info = parent.stat()
        require(info.st_uid in {0, os.getuid()} and
                (not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX), "Unsafe state parent")
    path.mkdir(mode=0o700, exist_ok=True)
    return private(path, True).resolve()


def read_json(path, limit=65536):
    with private(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "State file exceeds limit")
    return json.loads(raw)


@contextlib.contextmanager
def locked(directory):
    fd = os.open(private(directory, True), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def event(job, status):
    job["status"] = status
    job["logs"].append({"time": time.time(), "status": status})


def public(job):
    return {k: job[k] for k in ("job_id", "operation", "status")}


def fetch(directory, job_id):
    location = directory / job_id
    require(location.exists(), "Unknown job ID")
    path = private(location, True) / "state.json"
    job = read_json(path)
    if job["status"] in LIVE:
        fd = os.open(location, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return job
            event(job, "interrupted")
            compute.save(path, job)
        finally:
            os.close(fd)
    return job


FIXED_CPU_RECIPES = ("cpu-godot", "cpu-godot-native", "cpu-kokoro", "cpu-h5")
FIXED_NO_INPUT_RECIPES = (*FIXED_CPU_RECIPES, "t4-h5")
PUBLIC_INPUTS = {"t4-triposr": ("input.png", "--tripo-input"),
                 "t4-godot-vulkan": ("input.zip", "--godot-vulkan-input"),
                 "l4-trellis": ("input.png", "--trellis-input"),
                 "l4-object-infer": ("weight.url", "--weight-url-file"),
                 "t4-object-infer": ("weight.url", "--weight-url-file")}


def campaign_dir(directory):
    binding = read_json(directory / "campaign-binding.json")
    path = Path(binding["directory"])
    require(path.is_absolute() and path.resolve(strict=True) == path, "Invalid campaign binding")
    info = private(path, True).stat()
    require([info.st_dev, info.st_ino] == binding["identity"], "Campaign directory replaced")
    private(path / "campaign.json")
    return path


def remaining_budget(ledger):
    if "multi_meter" in ledger:
        multi_meter.balance_policy(ledger)
        return multi_meter.remaining(ledger)
    from campaign import amount, available
    require("budget_extensions" not in ledger, "Budget extensions require a verified multi-account campaign")
    require(0 < amount(ledger["reserve"]) < amount(ledger["total"]) <= 5, "Invalid campaign ceiling")
    return available(ledger, amount(ledger["baseline"]))


ACCOUNT_FIELDS = {"account", "registration", "compute_subject"}


def selected_account(directory, campaign, ledger, settings, *, verify=False):
    fields = ACCOUNT_FIELDS.intersection(settings)
    if "multi_meter" not in ledger:
        require(not fields, "Account-specific grant requires an activated campaign")
        return None
    require(fields == ACCOUNT_FIELDS, "Owner grant must specify the compute account")
    alias, registration, key = (settings[k] for k in ("account", "registration", "compute_subject"))
    require(profiles.valid_name(alias) and isinstance(registration, str)
            and re.fullmatch("[a-f0-9]{32}", registration) and isinstance(key, str)
            and re.fullmatch("[a-f0-9]{64}", key), "Invalid owner account grant")
    import campaign_binding
    jobs, registry, python = campaign_binding.paths()
    require(directory == jobs and campaign == campaign_dir(jobs), "Account routing requires the owner campaign")
    origin = campaign_binding.read_origin(registry)
    require(ledger["multi_meter"]["origin"] == origin, "Campaign origin differs")
    with profiles.directory_lock(registry) as fd:
        row = profiles.load(fd)["accounts"].get(alias)
        require(row is not None and row["id"] == registration, "Compute registration changed")
        account_read.check_pin(fd, "subject-" + registration, key, False)
    if verify:
        provider = SimpleNamespace(state_dir=registry, python=python)
        identity = account_read.read_provider(provider, row, "identity")
        require(account_read.subject_digest(identity["issuer"], identity["sub"]) == key,
                "Registered compute identity changed")
        with profiles.directory_lock(registry) as fd:
            require(profiles.load(fd)["accounts"].get(alias) == row, "Compute registration changed")
            account_read.check_pin(fd, "subject-" + row["id"], key, False)
    info = campaign.stat()
    return dict(alias=alias, registration=row["id"], route=row["route"], subject=key,
                origin=origin, campaign_identity=[info.st_dev, info.st_ino])


def bind(directory, path):
    path = path.resolve(strict=True)
    info = private(path, True).stat()
    ledger = read_json(path / "campaign.json", 1 << 20)
    remaining_budget(ledger)
    studio.publish(directory / "campaign-binding.json", json.dumps(
        {"directory": str(path), "identity": [info.st_dev, info.st_ino]}).encode())


def recipe_input(preset, recipe):
    path = private(preset / PUBLIC_INPUTS[recipe][0])
    if recipe == "t4-triposr":
        from t4_triposr import INPUT_SHA
        require(path.stat().st_size <= 16 << 20 and compute.sha(path) == INPUT_SHA, "Wrong fixed PNG")
    elif recipe == "l4-trellis":
        from l4_trellis import fixture_ok
        require(fixture_ok(path), "Wrong fixed TRELLIS PNG")
    elif recipe == "t4-godot-vulkan":
        from t4_godot_vulkan import input_ok
        require(input_ok(path), "Wrong fixed Godot Vulkan fixture")
    else:
        from cpu_object import tickets
        tickets(None, path)
    return path


def public_recipe_input(preset, spec, settings):
    require(type(spec) is dict and "batch_cap_cu" in settings and "native_drive" not in settings,
            "Unapproved public recipe")
    if set(spec) == {"recipe"} and spec["recipe"] in FIXED_NO_INPUT_RECIPES:
        require(settings["timeout"] == 600, "Fixed recipe requires a 600-second authorization")
        return None
    require(set(spec) == {"recipe", "input_sha256"} and spec["recipe"] in PUBLIC_INPUTS
            and settings["timeout"] == 1800, "Unapproved public recipe")
    source = recipe_input(preset, spec["recipe"])
    require(compute.sha(source) == spec["input_sha256"], "Registered input changed")
    return source


def retry_options(spec, settings):
    if "retry_attempt" not in settings:
        return []
    attempt = settings["retry_attempt"]
    require(settings.get("action") == "retry-blocked" and "native_drive" not in settings
            and isinstance(spec, dict) and spec.get("recipe") in (
                "t4-object-infer", "l4-object-infer", "l4-trellis")
            and isinstance(attempt, str) and re.fullmatch(ID["pattern"], attempt),
            "Invalid owner retry attempt")
    return ["--retry-attempt", attempt]


def grant(directory, name, *, verify=False):
    profiles = directory / "profiles"
    preset = profiles / name
    auth = preset / "authorization.json"
    if not auth.exists():
        raise Rejected("No unspent local authorization (0 CU)")
    private(profiles, True)
    private(preset, True)
    settings = read_json(auth)
    require(type(settings) is dict and {"timeout", "profile_sha256"} <= set(settings)
            <= ({"timeout", "profile_sha256", "batch_cap_cu", "native_drive", "action", "retry_attempt"}
                | ACCOUNT_FIELDS)
            and type(settings["timeout"]) is int and 1 <= settings["timeout"] <= 3600,
            "Invalid local authorization")
    profile = private(preset / "profile.json")
    require(profile.stat().st_size <= 65536 and compute.sha(profile) == settings["profile_sha256"],
            "Registered profile digest mismatch")
    require(settings.get("action", "run") in ("run", "retry-blocked"), "Invalid campaign action")
    spec = read_json(profile)
    retry = retry_options(spec, settings)
    if settings.get("native_drive") is not True:
        public_recipe_input(preset, spec, settings)
    elif isinstance(spec, dict):
        require(spec.get("recipe") not in (*FIXED_NO_INPUT_RECIPES, "t4-godot-vulkan"),
                "Fixed recipe requires unmounted Drive")
    campaign = campaign_dir(directory)
    ledger = read_json(campaign / "campaign.json", 1 << 20)
    cap = remaining_budget(ledger)
    use_balance = multi_meter.balance_policy(ledger)
    require(not (use_balance or ledger.get("budget_extensions")) or "batch_cap_cu" in settings,
            "An explicit per-attempt CU cap is required for this campaign")
    require(not multi_meter.has_lease(campaign, ledger), "Compute lease requires owner reconciliation")
    account = selected_account(directory, campaign, ledger, settings, verify=verify)
    if retry:
        require(account is not None, "Retry requires a verified account")
    if isinstance(spec, dict) and spec.get("recipe") in ("t4-h5", "t4-godot-vulkan"):
        require(account is not None, "T4 graphics acceptance requires a verified account")
    if "multi_meter" in ledger:
        meter = ledger["multi_meter"]["accounts"].get(account["subject"])
        if use_balance:
            require(not multi_meter.unsettled(campaign, ledger), "Compute lease requires owner reconciliation")
            # A one-shot owner grant still sets the cap. Campaign launch refreshes the verified balance.
            cap = multi_meter.balance_available(ledger, dict(balance=meter["last_balance"] if meter else 0,
                                                            rate=0, active=0))
        elif meter is not None:
            cap = min(cap, multi_meter.amount(meter["last_balance"]))
    if "batch_cap_cu" in settings:
        batch_cap = multi_meter.amount(settings["batch_cap_cu"])
        require(0 < batch_cap <= 5, "Invalid registered batch cap")
        cap = min(cap, batch_cap)
    require(cap > 0, "No remaining campaign authorization")
    return preset, settings, float(cap), account


def job_folders(directory):
    jobs = [p for p in directory.iterdir() if re.fullmatch(ID["pattern"], p.name)]
    require(len(jobs) < MAX_JOBS, "Job storage is full")
    return jobs


def submit(directory, args):
    jobs = job_folders(directory)
    active = 0
    for p in jobs:
        if (p / "state.json").exists():
            current = fetch(directory, p.name)
            if current["status"] in LIVE:
                active += 1
                require(args["operation"] != "cloud" or current["operation"] != "cloud", "Cloud worker busy")
    require(active < MAX_ACTIVE, "Job concurrency limit reached")
    op = args["operation"]
    if "source_job_id" in args:
        source = fetch(directory, args["source_job_id"])
        expected = {"backup"} if op == "restore" else {"fixture", "restore", "import"}
        require(source["status"] == "succeeded" and source["operation"] in expected, "Incompatible source job")
    if op == "cloud":
        preset, settings, _, account = grant(directory, args["profile"], verify=True)
    job_id = uuid.uuid4().hex
    folder = directory / job_id
    folder.mkdir(mode=0o700)
    job = dict(args, job_id=job_id, logs=[])
    event(job, "queued")
    compute.save(folder / "state.json", job)
    lease = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lease, fcntl.LOCK_EX)
        if op == "cloud":
            payload = private(preset / "profile.json").read_bytes()
            require(len(payload) <= 65536 and hashlib.sha256(payload).hexdigest() == settings["profile_sha256"],
                    "Registered profile changed")
            studio.publish(folder / "profile.json", payload)
            spec = json.loads(payload)
            if settings.get("native_drive") is not True and spec["recipe"] in PUBLIC_INPUTS:
                source = recipe_input(preset, spec["recipe"])
                data = source.read_bytes()
                require(hashlib.sha256(data).hexdigest() == spec["input_sha256"], "Registered input changed")
                studio.publish(folder / source.name, data)
            compute.save(folder / "compute-account.json", account)
            os.rename(preset / "authorization.json", folder / "authorization.json")
            require(read_json(folder / "authorization.json") == settings, "Authorization changed")
        proc = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "_worker", job_id, str(lease)],
                                env=dict(os.environ, STUDIO_JOB_STATE=str(directory)),
                                pass_fds=(lease,), start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=proc.wait, daemon=True).start()
    except Exception:
        event(job, "failed")
        compute.save(folder / "state.json", job)
        raise
    finally:
        os.close(lease)
    return public(job)


def asset(folder, job):
    op = job["operation"]
    dest = folder / FILENAMES[op]
    if op == "fixture":
        import runpy
        data = runpy.run_path(str(HERE.parent / "tests/make_fixture.py"))["triangle"]()
        src = folder / "fixture.glb"
        studio.publish(src, data)
        backup = folder / "backup.zip"
        studio.asset_task(SimpleNamespace(command="backup-file", input=src, output=backup))
        report = studio.asset_task(SimpleNamespace(command="restore-file", input=backup, output=dest))
        require(dest.read_bytes() == data, "Fixture round trip failed")
        return dict(report, roundtrip=True)
    src = folder.parent / job["source_job_id"]
    source = private(src / ("backup.zip" if op == "restore" else "asset.glb"))
    require(source.stat().st_size <= asset_format.LIMIT + 65536, "Input exceeds size limit")
    command = {"inspect": "analyze-file", "restore": "restore-file", "backup": "backup-file"}[op]
    report = studio.asset_task(SimpleNamespace(command=command, input=source, output=dest))
    if op == "inspect":
        studio.publish(dest, json.dumps(report).encode())
    return report


def owned_attempts(ledger, account, job_id):
    matches = [(i, row) for i, row in enumerate(ledger["attempts"]) if row.get("mcp_job_id") == job_id]
    if not matches:
        return []
    if account is None:
        require("multi_meter" not in ledger, "Legacy campaign mode changed")
        return matches
    meter = ledger.get("multi_meter")
    require(meter is not None and meter["origin"] == account["origin"], "Campaign meter identity mismatch")
    remaining_budget(ledger)
    require(all(multi_meter.owner_of(ledger, i) == account["subject"] for i, _ in matches),
            "Campaign receipt belongs to another compute account")
    return matches


def cloud(folder, job, lease):
    directory = folder.parent
    campaign = campaign_dir(directory)
    settings = read_json(folder / "authorization.json")
    snapshot = folder / "compute-account.json"
    account = read_json(snapshot) if os.path.lexists(snapshot) else None
    ledger = read_json(campaign / "campaign.json", 1 << 20)
    fresh = selected_account(directory, campaign, ledger, settings, verify=True)
    require(fresh == account, "Compute account or campaign changed")
    preset_name = job.get("profile")
    require(isinstance(preset_name, str) and re.fullmatch(PROFILE["pattern"], preset_name),
            "Missing original registered profile")
    preset = private(private(directory / "profiles", True) / preset_name, True)
    require(all(compute.sha(private(p / "profile.json")) == settings["profile_sha256"] for p in (preset, folder)),
            "Registered profile changed before launch")
    spec = read_json(folder / "profile.json")
    retry = retry_options(spec, settings)
    if retry:
        require(account is not None, "Retry requires a verified account")
    native = settings.get("native_drive") is True
    limits = ["--batch-cap-cu", str(settings["batch_cap_cu"])] if "batch_cap_cu" in settings else []
    args = ["--profile", str(folder / "profile.json"), "--output", str(folder / FILENAMES["cloud"]),
            "--timeout", str(settings["timeout"])]
    options = ["--native-drive", *limits, "--", *args]
    if not native:
        recipe = spec["recipe"]
        source = public_recipe_input(folder, spec, settings)
        options = ["--recipe", recipe, *limits, *retry]
        if source is not None:
            options.extend([PUBLIC_INPUTS[recipe][1], str(source)])
    with locked(directory):
        if read_json(folder / "state.json")["status"] == "cancelling":
            return {}
        env = dict(os.environ, STUDIO_MCP_JOB_ID=folder.name,
                   STUDIO_EXPECTED_CAMPAIGN_MODE="multi_meter" if account else "legacy")
        routing = []
        if account:
            routing = ["--account", account["alias"]]
            env.update(STUDIO_EXPECTED_COMPUTE_SUBJECT=account["subject"],
                       STUDIO_EXPECTED_REGISTRATION=account["registration"])
        else:
            env.pop("STUDIO_EXPECTED_COMPUTE_SUBJECT", None)
            env.pop("STUDIO_EXPECTED_REGISTRATION", None)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(folder / "campaign-diagnostics.log", flags, 0o600), "wb") as diagnostics:
            proc = subprocess.Popen([sys.executable, "-B", str(HERE / "campaign.py"), "--state", str(campaign),
                                     *routing, settings.get("action", "run"), *options], pass_fds=(lease,), env=env,
                                    stdout=diagnostics, stderr=subprocess.STDOUT)
    while proc.poll() is None:
        if read_json(folder / "state.json")["status"] == "cancelling":
            # Only notify the compute lease assigned to this exact campaign invocation.
            ledger = read_json(campaign / "campaign.json", 1 << 20)
            matches = owned_attempts(ledger, account, folder.name)
            if len(matches) == 1:
                index, attempt = matches[0]
                current = multi_meter.attempt_dir(campaign, ledger, index) / "job.json"
                try:
                    private(current.parent, True)
                    remote = read_json(current)
                except FileNotFoundError:
                    time.sleep(.25)
                    continue
                if (remote.get("campaign_attempt_id") == attempt["id"]
                        and re.fullmatch(r"studio-[a-f0-9]{32}", remote["name"])):
                    marker = current.parent / (remote["name"] + ".cancel")
                    try:
                        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
                    except FileExistsError:
                        pass
        time.sleep(.25)
    ledger = read_json(campaign / "campaign.json", 1 << 20)
    matches = owned_attempts(ledger, account, folder.name)
    require(len(matches) <= 1, "Ambiguous campaign attempt")
    if matches:
        runtime = multi_meter.attempt_dir(campaign, ledger, matches[0][0])
        if (runtime / "job.json").exists():
            require(read_json(runtime / "job.json").get("campaign_attempt_id") != matches[0][1]["id"],
                    "Compute lease requires owner reconciliation")
    require(proc.returncode == 0 or read_json(folder / "state.json")["status"] == "cancelling",
            "Campaign failed; consult local campaign ledger")
    if proc.returncode == 0:
        require(len(matches) == 1, "Missing campaign receipt")
        _, row = matches[0]
        require(row["exit_code"] == 0 and re.fullmatch(ID["pattern"], row["id"])
                and (not retry or row.get("retry_of") == settings["retry_attempt"])
                and (row.get("native_drive") is True if native else row.get("recipe") == recipe),
                "Unexpected campaign receipt")
    if not native and proc.returncode == 0:
        receipt = private(campaign / (row["id"] + "-" + recipe + ".zip"))
        require(receipt.stat().st_size <= FILE_LIMIT, "Receipt exceeds size limit")
        studio.publish(folder / FILENAMES["cloud"], receipt.read_bytes())
        return {"attempt_id": row["id"], "recipe": recipe}
    return {}


def worker(job_id, lease):
    os.umask(0o077)
    directory = root()
    folder = directory / job_id
    path = folder / "state.json"
    with locked(directory):
        job = read_json(path)
        require(job["status"] in {"queued", "cancelling"}, "Worker cannot replay this job")
        if job["status"] == "cancelling":
            event(job, "cancelled")
            compute.save(path, job)
            return
        event(job, "running")
        compute.save(path, job)
    error = None
    report = {}
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT, FILE_LIMIT))
        if job["operation"] == "cloud":
            report = cloud(folder, job, lease)
        else:
            resource.setrlimit(resource.RLIMIT_CPU, (15, 20))
            def check_cancel(signum, frame):
                if read_json(path)["status"] == "cancelling":
                    raise LocalCancellation

            signal.signal(signal.SIGALRM, check_cancel)
            signal.setitimer(signal.ITIMER_REAL, .25, .25)
            try:
                report = asset(folder, job)
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
        artifact = folder / FILENAMES[job["operation"]]
        if artifact.exists():
            artifact = private(artifact)
            require(artifact.stat().st_size <= FILE_LIMIT, "Result exceeds size limit")
            metadata = {"bytes": artifact.stat().st_size, "sha256": compute.sha(artifact)}
        else:
            require(read_json(path)["status"] == "cancelling", "Missing result")
    except LocalCancellation:
        pass
    except Exception as exc:
        error = str(exc) if isinstance(exc, Rejected) else "Operation failed"
    with locked(directory):
        job = read_json(path)
        if error:
            job["error"] = error
            event(job, "failed")
        elif job["status"] == "cancelling":
            event(job, "cancelled")
        else:
            job["metadata"] = metadata
            job["report"] = report
            event(job, "succeeded")
        compute.save(path, job)


def preview_result(directory, args):
    require(args.get("offset", 0) == 0, "PNG preview has only one page")
    with locked(directory):
        job = fetch(directory, args["job_id"])
        require(job["status"] == "succeeded", "Job has no completed result")
        source_id = job.get("source_job_id") if job["operation"] == "inspect" else args["job_id"]
        require(isinstance(source_id, str) and re.fullmatch(ID["pattern"], source_id), "Invalid preview source")
        source = fetch(directory, source_id)
        require(source["operation"] in ("import", "fixture", "restore") and source["status"] == "succeeded",
                "Preview requires a registered GLB")
        path = private(directory / source_id / "asset.glb")
        with path.open("rb") as stream:
            data = stream.read(asset_preview.MAX_BYTES + 1)
        require(len(data) <= asset_preview.MAX_BYTES, "Preview GLB exceeds size limit")
        digest = asset_format.digest(data)
        require(digest == source["report"]["sha256"], "Preview source digest changed")
        if job["operation"] == "inspect":
            require(digest == job["report"]["sha256"], "Inspection source digest changed")
    try:
        png, report = asset_preview.render(data)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError, struct.error):
        raise Rejected("Unsupported or invalid geometry for minimal GLB preview") from None
    size = len(png)
    return dict(public(job), filename="preview.png", mime_type="image/png", bytes=size,
                sha256=asset_format.digest(png), report=report, offset=0, chunk_bytes=size,
                next_offset=None, data_base64=base64.b64encode(png).decode("ascii"))


def archived_image(job, path, filename):
    from archive_attempt import check_frame

    require(job["operation"] == "cloud" and isinstance(job.get("archive_source"), dict),
            "Image retrieval requires an owner-archived cloud result")
    member = job["report"].get("artifacts", {}).get(filename)
    require(isinstance(member, dict), "PNG is not a recorded archive artifact")
    size = member["bytes"]
    require(type(size) is int and 0 < size <= IMAGE_LIMIT, "Archived PNG exceeds image size limit")
    try:
        with zipfile.ZipFile(path) as archive:
            matches = [info for info in archive.infolist() if info.filename == filename]
            require(len(matches) == 1, "PNG member is missing or ambiguous")
            info = matches[0]
            require(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG) and not info.flag_bits & 1
                    and info.orig_filename == filename and info.file_size == size,
                    "Archived PNG entry changed")
            with archive.open(info) as stream:
                data = stream.read(size + 1)
    except (zipfile.BadZipFile, NotImplementedError):
        raise Rejected("Invalid result archive") from None
    require(len(data) == size and asset_format.digest(data) == member["sha256"], "Archived PNG checksum changed")
    try:
        check_frame(data)
    except ValueError:
        raise Rejected("Invalid archived PNG") from None
    width, height = struct.unpack_from(">II", data, 16)
    require(width <= 4096 and height <= 4096, "Archived PNG dimensions exceed image limit")
    return dict(public(job), filename=filename, mime_type="image/png", bytes=size,
                sha256=member["sha256"], width=width, height=height,
                data_base64=base64.b64encode(data).decode("ascii"))


def dispatch(name, args):
    if name == "capabilities":
        return {"capabilities": studio.inventory(), "operations": list(OPS), "public_campaign_recipes": sorted((*PUBLIC_INPUTS, *FIXED_NO_INPUT_RECIPES))}
    if name == "plan":
        return studio.plan(args["task"])
    if name == "doctor":
        return studio.doctor()
    directory = root()
    if name == "job_result" and "preview" in args:
        return preview_result(directory, args)
    if name == "balance":
        import campaign_binding
        jobs, registry, python = campaign_binding.paths()
        require(jobs == directory, "Account routing requires the owner job store")
        with profiles.directory_lock(registry) as fd:
            alias = profiles.load(fd)["selection"]["compute"]
        require(alias is not None, "Select a registered compute account")
        reading = account_read.run(SimpleNamespace(state_dir=registry, python=python, alias=alias, pin_first=False))
        budget = {"status": "unbound", "remaining_cu": 0}
        if os.path.lexists(directory / "campaign-binding.json"):
            campaign = campaign_dir(directory)
            ledger = read_json(campaign / "campaign.json", 1 << 20)
            budget = {
                "status": "bound",
                "total_cu": float(multi_meter.total_authorization(ledger)),
                "protected_reserve_cu": float(multi_meter.amount(ledger["reserve"])),
                "remaining_cu": float(remaining_budget(ledger)),
                "lease_present": multi_meter.has_lease(campaign, ledger),
            }
            if multi_meter.balance_policy(ledger):
                capacity = multi_meter.balance_available(ledger, dict(balance=reading["balance_cu"],
                    active=reading["active_assignments"], rate=reading["rate_cu_per_hour"]))
                budget.update(policy="account_balance", historical_total_cu=budget["total_cu"], total_cu=None,
                              remaining_cu=0 if multi_meter.unsettled(campaign, ledger) else float(capacity))
        return {key: reading[key] for key in account_read.USAGE_FIELDS} | {
            "campaign_budget": budget, "compute_units_requested": 0,
        }
    with locked(directory):
        if name == "estimate":
            if args["operation"] == "cloud":
                try:
                    preset, settings, cap, _ = grant(directory, args["profile"])
                except (Rejected, FileNotFoundError):
                    return {"authorized_cu": 0, "allocated": False}
                hardware = "L4"
                if not settings.get("native_drive"):
                    recipe = read_json(preset / "profile.json")["recipe"]
                    if recipe in FIXED_CPU_RECIPES:
                        hardware = "cpu"
                    elif recipe.startswith("t4-"):
                        hardware = "T4"
                floor = compute.FLOOR[hardware] * (settings["timeout"] + compute.RESERVE) / 3600
                return {"planning_floor_cu": floor, "authorized_cu": cap, "allocated": False}
            return {"estimated_cu": 0, "authorized_cu": 0, "allocated": False}
        if name == "job_submit":
            return submit(directory, args)
        job = fetch(directory, args["job_id"])
        folder = directory / job["job_id"]
        if name == "job_cancel" and job["status"] in {"queued", "running"}:
            event(job, "cancelling")
            compute.save(folder / "state.json", job)
        result = public(job)
        if "error" in job:
            result["error"] = job["error"]
        if name == "job_logs":
            result["logs"] = job["logs"]
        if name == "job_result":
            require(job["status"] == "succeeded", "Job has no completed result")
            path = private(folder / FILENAMES[job["operation"]])
            size = path.stat().st_size
            require(size <= FILE_LIMIT, "Result exceeds size limit")
            metadata = job.get("metadata") or {"bytes": size, "sha256": compute.sha(path)}
            require(size == metadata["bytes"], "Result size changed")
            if args.get("metadata_only"):
                result.update(filename=path.name, bytes=size, sha256=metadata["sha256"], page_size_bytes=PAGE)
                if "artifacts" in job["report"]:
                    result["artifacts"] = job["report"]["artifacts"]
                return result
            if "artifact" in args:
                return archived_image(job, path, args["artifact"])
            offset = args.get("offset", 0)
            require(offset == 0 or offset < size, "Offset beyond result")
            count = size if "offset" not in args and size <= INLINE else PAGE
            with path.open("rb") as stream:
                stream.seek(offset)
                chunk = stream.read(count)
            end = offset + len(chunk)
            result.update(filename=path.name, **metadata, report=job["report"], offset=offset,
                          chunk_bytes=len(chunk), next_offset=end if end < size else None,
                          data_base64=base64.b64encode(chunk).decode("ascii"))
        return result


def call(name, arguments):
    try:
        validate(name, arguments)
        return {"ok": True, **dispatch(name, dict(arguments))}
    except Rejected as exc:
        return {"ok": False, "error": str(exc)}
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RuntimeError, compute.Failure):
        return {"ok": False, "error": "Service state or local provider unavailable"}


def import_asset(path):
    """Import a local regular GLB into owner-private storage. Local CLI/API only."""
    try:
        directory = root()
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            require(stat.S_ISREG(info.st_mode) and 20 <= info.st_size <= asset_format.LIMIT,
                    "Expected a bounded regular GLB")
            data = source.read(asset_format.LIMIT + 1)
        require(len(data) == info.st_size, "Asset size changed during import")
        asset = asset_format.inspect_glb(data)
        metadata = {"bytes": len(data), "sha256": asset_format.digest(data)}
        report = dict(metadata, asset=asset)
        with locked(directory):
            job_folders(directory)
            jid = uuid.uuid4().hex
            folder = directory / jid
            folder.mkdir(mode=0o700)
            job = dict(job_id=jid, operation="import", logs=[], metadata=metadata, report=report)
            event(job, "queued")
            compute.save(folder / "state.json", job)
            studio.publish(folder / FILENAMES["import"], data)
            event(job, "succeeded")
            compute.save(folder / "state.json", job)
        return {"ok": True, **public(job), **metadata}
    except Rejected as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:
        return {"ok": False, "error": "Unable to import regular indexed GLB"}


def main():
    parser = argparse.ArgumentParser(description="Local owner asset import and internal job worker")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("owner-import").add_argument("path", type=Path)
    commands.add_parser("owner-bind").add_argument("campaign", type=Path)
    runner = commands.add_parser("_worker")
    runner.add_argument("job_id")
    runner.add_argument("lease", type=int)
    args = parser.parse_args()
    if args.command == "owner-bind":
        bind(root(), args.campaign)
        return 0
    if args.command == "owner-import":
        result = import_asset(args.path)
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    require(re.fullmatch(ID["pattern"], args.job_id), "Invalid job ID")
    require(os.path.samestat(os.fstat(args.lease), (root() / args.job_id).stat()), "Invalid worker lease")
    worker(args.job_id, args.lease)
    return 0


if __name__ == "__main__":
    sys.exit(main())
