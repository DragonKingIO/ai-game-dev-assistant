"""Run the packaged acceptance CLI against one cumulative, local CU authorization."""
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
from decimal import Decimal, ROUND_CEILING
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

import compute
import multi_meter

CPU_PROBE_CAP = Decimal("0.50")
CPU_PROBE_TIMEOUT = 600

def amount(value):
    n = Decimal(str(value))
    if not n.is_finite() or n < 0:
        raise ValueError("invalid CU")
    return n

def gpu_retry_target(ledger, meter, recipe, private_tools, attempt_id):
    if meter is None or "multi_meter" not in ledger:
        raise ValueError("GPU retry requires a verified account")
    if not re.fullmatch("[a-f0-9]{32}", attempt_id):
        raise ValueError("Invalid retry attempt ID")
    attempts = ledger["attempts"]
    for index in reversed(range(len(attempts))):
        row = attempts[index]
        if (row.get("recipe") != recipe or multi_meter.owner_of(ledger, index) != meter.account
                or row.get("private_tools", True) != private_tools or row.get("state") == "not_submitted"):
            continue
        if (row["id"] == attempt_id and row["state"] == "externally_blocked"
                and amount(row["hold"]) == 0 and row.get("exit_code") != 0):
            return row["id"]
        break
    raise ValueError("Retry requires the latest settled allocation block for the same account and inputs")


def sdxl_diagnostic_retry(directory, ledger, meter, attempt_id):
    """Allow one owner-directed replay of the legacy opaque T4 failure."""
    if not re.fullmatch("[a-f0-9]{32}", attempt_id) or meter is None or "multi_meter" not in ledger:
        raise ValueError("Diagnostic retry requires a verified account and original attempt ID")
    for index in reversed(range(len(ledger["attempts"]))):
        row = ledger["attempts"][index]
        if row.get("recipe") != "t4-object-infer" or row.get("state") == "not_submitted":
            continue
        if (index < ledger["multi_meter"]["legacy_count"] and row["id"] == attempt_id
                and multi_meter.owner_of(ledger, index) == meter.account
                and row["state"] == "released" and row.get("exit_code") == 1
                and row.get("weight") is True and row.get("private_tools") is False):
            lease_dir = multi_meter.attempt_dir(directory, ledger, index)
            stop = compute.private_preflight_json(lease_dir / "terminated" / (attempt_id + ".json"), 4096)
            if stop.get("attempt_id") == attempt_id and stop.get("hardware") == "T4" and stop.get("confirmed_stop") is True:
                receipt = directory / (attempt_id + "-t4-object-infer.zip")
                import cpu_object
                try:
                    with zipfile.ZipFile(io.BytesIO(cpu_object.private_bytes(receipt, 1024))) as bundle:
                        if (bundle.namelist() == ["receipt.json"] and bundle.getinfo("receipt.json").file_size <= 256
                                and json.loads(bundle.read("receipt.json")) == {
                                    "status": "failed", "stage": "sdxl_inference", "reason": "CalledProcessError", "returncode": 1}):
                            return
                except (OSError, ValueError, zipfile.BadZipFile):
                    raise ValueError("Invalid legacy SDXL receipt") from None
        break
    raise ValueError("Diagnostic retry requires the original released T4 SDXL failure and no later attempt")


def available(ledger, balance):
    observed = max(amount(ledger["max_observed_debit"]), amount(ledger["baseline"]) - balance)
    held = Decimal(0)
    for attempt in ledger["attempts"]:
        held = max(held, amount(attempt["prior_debit"])) + amount(attempt["hold"])
    return max(Decimal(0), amount(ledger["total"]) - amount(ledger["reserve"]) - max(observed, held))

def owned_attempts(ledger, meter, recipe):
    """Return submitted attempts for one recipe belonging to the selected account."""
    if "multi_meter" not in ledger:
        return [(index, row) for index, row in enumerate(ledger["attempts"])
                if row.get("recipe") == recipe and row.get("state") != "not_submitted"]
    if meter is None:
        raise ValueError("verified compute binding required")
    return [(index, row) for index, row in enumerate(ledger["attempts"])
            if row.get("recipe") == recipe
            and row.get("state") != "not_submitted"
            and multi_meter.owner_of(ledger, index) == meter.account]

def sample(directory):
    raw = compute.cli(directory, ["usage"])
    balance, rate = compute.usage(raw)
    matches = re.findall(r"^Active assignments: (\d+)\s*$", raw, re.M)
    if len(matches) != 1:
        raise ValueError("missing active assignment count")
    return dict(balance=str(balance), rate=rate, active=int(matches[0]), epoch=time.time())

def reconcile_empty(ledger, directory, reading):
    if not ledger["attempts"] or reading["active"] or reading["rate"]:
        return
    attempt = ledger["attempts"][-1]
    if (directory / "job.json").exists() or amount(attempt["hold"]) == 0:
        return
    for path in (directory / "blocked").glob("*.json"):
        receipt = json.loads(path.read_text())
        if (receipt.get("attempt_id") == attempt["id"] and (receipt.get("http_status") == 503
                or receipt.get("provider_reason") == "service unavailable")
                and receipt.get("outcome") == "reconciled_empty"
                and amount(attempt["before"]["balance"]) == amount(reading["balance"])):
            attempt.update(state="externally_blocked", hold="0", after=reading)
            return

def reconcile_preflight(ledger, directory, reading):
    if not ledger["attempts"] or reading["active"] or reading["rate"]:
        return
    attempt = ledger["attempts"][-1]
    subject = attempt.get("compute_subject")
    if (not subject or subject != reading.get("compute_subject")
            or attempt["state"] not in ("reserved", "finished") or os.path.lexists(directory / "job.json")):
        return
    rid = attempt["id"]
    if not re.fullmatch("[0-9a-f]{32}", rid):
        raise ValueError("invalid campaign attempt identity")
    proofs = directory / "not_submitted"
    path = proofs / (rid + ".json")
    if not os.path.lexists(path):
        return
    if compute.conflicting_release(directory, rid):
        raise ValueError("conflicting compute release receipts")
    import profiles
    with profiles.directory_lock(proofs):
        receipt = compute.read_preflight_receipt(path)
    _, expected = compute.preflight_identity(directory, rid)
    released = receipt.pop("released_at")
    if (receipt != expected or expected["compute_subject"] != subject
            or released < attempt["before"]["epoch"] or released > reading["epoch"]):
        return
    attempt.update(state="not_submitted", hold="0", failure_category="preflight_released", after=reading)


def confirmed_empty(directory, attempt, reading, receipt):
    subject = attempt.get("compute_subject")
    if (not subject or subject != reading.get("compute_subject")
            or receipt.get("attempt_id") != attempt["id"]
            or receipt.get("confirmed_empty") is not True or receipt.get("confirmed_stop") is not False):
        return False
    _, identity = compute.preflight_identity(directory, attempt["id"])
    return (receipt.get("subject_route_digest") == identity["subject_route_digest"]
            and subject == identity["compute_subject"]
            and attempt["before"]["epoch"] <= receipt["started"] <= receipt["ended"] <= reading["epoch"])


def trellis_retry_target(directory, ledger, meter, index, attempt_id):
    row = ledger["attempts"][index]
    after = row.get("after") or {}
    error = "TRELLIS retry requires the original settled L4 allocation failure and same account"
    if (row["id"] != attempt_id or not re.fullmatch("[a-f0-9]{32}", attempt_id)
            or multi_meter.owner_of(ledger, index) != meter.account
            or row.get("exit_code") != 1 or after.get("active") != 0 or after.get("rate") != 0):
        raise ValueError(error)
    if row["state"] == "externally_blocked" and amount(row["hold"]) == 0:
        return attempt_id
    if row["state"] != "released" or row.get("failure_category") != "allocation_error_reconciled_empty":
        raise ValueError(error)
    runtime = multi_meter.attempt_dir(directory, ledger, index)
    receipt = compute.private_preflight_json(runtime / "terminated" / (attempt_id + ".json"), 4096)
    if (receipt.get("hardware") != "L4" or amount(receipt["debit"]) != 0
            or amount(after["balance"]) != amount(row["before"]["balance"])
            or not confirmed_empty(runtime, row, after, receipt)):
        raise ValueError(error)
    return attempt_id


def recover_finished_stop(directory, ledger, reading, attempt_id):
    """Recover a missing receipt from an authenticated, private official CLI history."""
    from datetime import datetime
    import hashlib
    import subject_dispatch

    attempts = ledger["attempts"]
    if (not attempts or not re.fullmatch("[a-f0-9]{32}", attempt_id)
            or multi_meter.has_lease(directory, ledger)):
        raise ValueError("Stop recovery requires an idle campaign and the last attempt ID")
    row = attempts[-1]
    subject = row.get("compute_subject")
    if (row["id"] != attempt_id or row["state"] != "finished" or row.get("exit_code") != 0
            or not subject or reading.get("compute_subject") != subject
            or reading["active"] or reading["rate"]):
        raise ValueError("Stop recovery requires the successful last attempt and its idle original account")
    runtime = multi_meter.compute_dir(directory, ledger, subject)
    if compute.conflicting_release(runtime, attempt_id):
        raise ValueError("A release receipt already exists; use ordinary campaign status")
    route, identity = compute.preflight_identity(runtime, attempt_id)
    if identity["compute_subject"] != subject:
        raise ValueError("The original compute route changed")
    history = route / "cli-home/.config/colab-cli/history" / (route.name + ".jsonl")
    for parent in history.parents:
        if parent == route:
            break
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Expected private original Colab CLI history directory")
    with private_state_file(history) as stream:
        raw = stream.read((1 << 20) + 1)
    if not 0 < len(raw) <= 1 << 20:
        raise ValueError("Missing or oversized Colab CLI history")
    events = [json.loads(line) for line in raw.splitlines()]
    if any(not isinstance(entry, dict) for entry in events):
        raise ValueError("Invalid Colab CLI history entry")
    lifecycle = [entry for entry in events if entry.get("event_type") in ("session_created", "session_terminated")]
    if ([event["event_type"] for event in lifecycle] != ["session_created", "session_terminated"]
            or lifecycle != [events[0], events[-1]] or lifecycle[-1].get("reason") != "user_requested"):
        raise ValueError("Expected one official session creation and an acknowledged user stop")
    try:
        times = [datetime.fromisoformat(event["timestamp"]) for event in lifecycle]
        if any(value.utcoffset() is None for value in times):
            raise ValueError("Missing event timezone")
        created, stopped = (value.timestamp() for value in times)
    except (ValueError, TypeError, KeyError):
        raise ValueError("Invalid Colab CLI lifecycle timestamps") from None
    hardware = lifecycle[0].get("accelerator")
    if hardware not in ("T4", "L4") or not row["before"]["epoch"] <= created <= stopped <= reading["epoch"]:
        raise ValueError("Official stop history does not match the original attempt window")
    proc = subject_dispatch.invoke(route, ["sessions"], compute.RPC,
                                   route_digest=identity["subject_route_digest"])
    if proc.returncode or compute.assignments(proc.stdout):
        raise ValueError("Original account runtime inventory is not empty")
    dest = runtime / "terminated"
    dest.mkdir(mode=0o700, exist_ok=True)
    compute.save(dest / (attempt_id + ".json"), dict(
        attempt_id=attempt_id, started=row["before"]["epoch"], ended=stopped,
        hardware=hardware, peak_rate=compute.FLOOR[hardware],
        debit=str(max(Decimal(0), amount(row["before"]["balance"]) - amount(reading["balance"]))),
        confirmed_stop=True, source="official_cli_history", official_history_sha256=hashlib.sha256(raw).hexdigest(),
        subject_route_digest=identity["subject_route_digest"], preserve_reserved_hold=True))
    compute.sync_directory(dest)


def reconcile_terminated(ledger, directory, reading):
    if not ledger["attempts"] or reading["active"] or reading["rate"] or (directory / "job.json").exists():
        return
    attempt = ledger["attempts"][-1]
    # Keep the settlement sample attached to the release interval. Later
    # account-wide changes are still charged to the budget by observe/sample.
    if attempt.get("state") == "released":
        return
    path = directory / "terminated" / (attempt["id"] + ".json")
    if not path.is_file():
        return
    receipt = compute.private_preflight_json(path, 4096)
    if receipt.get("attempt_id") != attempt["id"]:
        return
    empty = receipt.get("confirmed_empty") is True and receipt.get("confirmed_stop") is False
    if empty:
        if "multi_meter" not in ledger or not confirmed_empty(directory, attempt, reading, receipt):
            return
    elif receipt.get("confirmed_stop") is not True:
        return
    elapsed = amount(receipt["ended"]) - amount(receipt["started"])
    if elapsed < 0 or amount(receipt["peak_rate"]) <= 0:
        raise ValueError("invalid release interval or rate")
    provision = (elapsed + compute.RESERVE) * amount(receipt["peak_rate"]) / 3600
    provision = max(provision, amount(receipt["debit"]),
                    amount(attempt["before"]["balance"]) - amount(reading["balance"]))
    if "multi_meter" in ledger and receipt.get("preserve_reserved_hold") is True:
        provision = max(provision, amount(attempt["hold"]))
    attempt.update(hold=str(provision.quantize(Decimal(".01"), rounding=ROUND_CEILING)),
                   state="released", after=reading)
    if empty:
        attempt["failure_category"] = "allocation_error_reconciled_empty"

def private_state_path(path):
    path = path.absolute()
    if ".." in path.parts or path.is_symlink():
        raise ValueError("Invalid campaign state path")
    for parent in dict.fromkeys([*reversed(path.parents), *reversed(path.resolve().parents)]):
        if parent.is_symlink() and parent.lstat().st_uid != 0:
            raise ValueError("Unsafe campaign ancestor symlink")
        if not parent.exists():
            parent.mkdir(mode=0o700, exist_ok=True)
        info = parent.stat()
        if (info.st_uid not in (0, os.getuid()) or
                (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
            raise ValueError("Unsafe campaign ancestor permissions")
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Expected private campaign state directory")
    return path.resolve()


def private_state_file(path, *, create=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    fd = os.open(path, flags, 0o600)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        os.close(fd)
        raise ValueError("Expected private campaign state file")
    return os.fdopen(fd, "rb")


def private_lock_file(path):
    # flock() on an O_NONBLOCK descriptor can fail with EAGAIN on macOS even
    # when no process owns the lock. State readers still use private_state_file.
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        os.close(fd)
        raise ValueError("Expected private campaign lock file")
    return os.fdopen(fd, "rb")


def execute(directory, args, *, meter=None):
    path = directory / "campaign.json"
    if args.action == "init":
        if meter is not None or getattr(args, "account", None) is not None:
            raise ValueError("account binding requires an existing cumulative campaign")
        if os.path.lexists(path):
            raise ValueError("campaign already exists")
        total, reserve, baseline = map(amount, (args.total, args.reserve, args.baseline))
        if not 0 < reserve < total <= 5 or baseline <= 0:
            raise ValueError("expected 0 < reserve < total <= 5 and a positive original balance")
        compute.save(path, dict(total=str(total), reserve=str(reserve), baseline=str(baseline),
                                max_observed_debit="0", attempts=[]))
        return
    with private_state_file(path) as stream:
        ledger = json.load(stream)
    if "budget_extensions" in ledger and "multi_meter" not in ledger:
        raise ValueError("Budget extensions require a verified multi-account campaign")
    expected_mode = os.environ.get("STUDIO_EXPECTED_CAMPAIGN_MODE")
    live_mode = "multi_meter" if "multi_meter" in ledger else "legacy"
    if expected_mode is not None and expected_mode != live_mode:
        raise ValueError("Campaign accounting changed since task approval")
    if meter is None:
        if "multi_meter" in ledger or getattr(args, "account", None) is not None:
            raise ValueError("verified compute binding required")
    else:
        meter.check(directory)
    use_balance = multi_meter.balance_policy(ledger)
    cap = getattr(args, "batch_cap_cu", None)
    if (use_balance or ledger.get("budget_extensions")) and args.action in ("run", "retry-blocked") and cap is None:
        raise ValueError("An explicit per-attempt CU cap is required for this campaign")
    if cap is not None:
        cap = amount(cap)
        if args.action not in ("run", "retry-blocked") or not 0 < cap <= 5:
            raise ValueError("batch cap requires a new attempt and 0 < CU <= 5")
    forwarded = list(getattr(args, "arguments", []))
    if forwarded[:1] == ["--"]:
        forwarded.pop(0)
    if any(x.startswith(("--budget", "--recipe")) for x in forwarded):
        raise ValueError("campaign controls the budget and recipe")
    recipe = getattr(args, "recipe", None) or "l4-acceptance"
    if args.action == "resume" and ledger["attempts"]:
        recipe = ledger["attempts"][-1].get("recipe", "l4-acceptance")
        if recipe == "workspace":
            requested_hardware = getattr(args, "hardware", None)
            requested_minutes = getattr(args, "minutes", None)
            args.hardware = ledger["attempts"][-1].get("workspace_hardware")
            args.minutes = ledger["attempts"][-1].get("workspace_minutes")
            if (requested_hardware is not None and requested_hardware != args.hardware
                    or requested_minutes is not None and requested_minutes != args.minutes):
                raise ValueError("Workspace resume requires the original hardware and retention window")
    workspace = recipe == "workspace"
    if workspace and (meter is None
                      or live_mode != "multi_meter"
                      or (args.action != "resume" and cap is None)):
        raise ValueError("Workspace recovery requires its original budget and verified account")
    tripo = recipe == "t4-triposr"
    trellis = recipe == "l4-trellis"
    object_gpu = recipe in ("l4-object-infer", "t4-object-infer")
    h5_gpu = recipe == "t4-h5"
    godot_gpu = recipe == "t4-godot-vulkan"
    gpu = tripo or trellis or object_gpu or h5_gpu or godot_gpu
    blender = recipe == "t4-blender-render"
    hardware = "T4" if blender or tripo or h5_gpu or godot_gpu or recipe == "t4-object-infer" else "L4"
    obj = object_gpu or recipe == "cpu-object-restore"
    h5 = h5_gpu or recipe == "cpu-h5"
    godot_native = recipe == "cpu-godot-native"
    godot = godot_native or recipe == "cpu-godot"
    kokoro = recipe == "cpu-kokoro"
    ue_project = recipe == "cpu-ue-project"
    blender_restore = recipe == "cpu-blender-restore"
    blender_cache = blender_restore or recipe == "cpu-blender-cache"
    cpu = recipe == "cpu-h5" or ue_project or blender_cache or kokoro or godot or recipe in ("cpu-probe", "cpu-restore", "cpu-object-restore")
    native = getattr(args, "native_drive", False)
    tools_file = getattr(args, "tools_url_file", None)
    weight_file = getattr(args, "weight_url_file", None)
    blend = getattr(args, "blend", None)
    backend = getattr(args, "cycles_backend", None)
    if backend is not None and not blender:
        raise ValueError("Cycles backend requires the T4 Blender recipe")
    if blender and args.action == "resume":
        backend = ledger["attempts"][-1].get("cycles_backend")
    scene_ticket=getattr(args, "scene_ticket", None)
    pin_name = getattr(args, "scene_pin", None)
    registry = getattr(args, "resource_registry", None)
    pin = None
    blender_drive_vault = None
    if blender and args.action == "resume":
        if registry is not None or pin_name is not None:
            raise ValueError("Blender resume uses the original resource selection")
        blender_drive_vault = ledger["attempts"][-1].get("blender_drive_vault")
        if blender_drive_vault is not None:
            import profiles
            if not profiles.valid_directory(blender_drive_vault):
                raise ValueError("Invalid reserved Blender Drive directory")
    elif blender and registry is not None:
        if not native or pin_name is not None:
            raise ValueError("Blender resource selection requires native Drive and no scene pin")
        import profiles
        with profiles.directory_lock(registry) as fd:
            state = profiles.load(fd)
            source = state["resources"].get(state["selection"]["input"])
            if source is None:
                raise ValueError("Select a registered Blender input vault first")
            blender_drive_vault = source["directory"]
    elif args.action == "resume" and blender_restore:
        pin = ledger["attempts"][-1].get("scene_pin")
        if "scene_pin" in ledger["attempts"][-1]:
            import resource_pin
            resource_pin.validate_recorded(pin)
        if ((pin_name is not None and (pin is None or pin_name != pin["pin"]))
                or (pin is None and registry is not None)):
            raise ValueError("Resume requires the originally reserved scene identity")
        # The supplied connector ticket is checked against the reservation below.
        # Current profile selection (or subsequent removal) cannot retarget it.
    elif registry is not None or pin_name is not None:
        if not blender_restore or registry is None or pin_name is None:
            raise ValueError("Scene pin and registry require cpu-blender-restore")
        import profiles
        import resource_pin
        with profiles.directory_lock(registry) as fd:
            pin = resource_pin.selected(fd, profiles.load(fd), pin_name)
    if pin is not None and not 16 <= pin["size"] < 8 << 20:
        raise ValueError("Outside the supported Blender scene envelope")
    if ue_project or blender_restore:
        import cpu_object
        import transfer_worker
        if scene_ticket is None:
            raise ValueError("Private project restore requires a scene ticket")
        scene_ticket_data = cpu_object.private_bytes(scene_ticket, 32768)
        if pin is None:
            scene_url = scene_ticket_data.decode("ascii").strip()
        else:
            envelope = json.loads(scene_ticket_data)
            if (not isinstance(envelope, dict) or set(envelope) != {"drive_id", "url"}
                    or envelope["drive_id"] != pin["drive_id"]):
                raise ValueError("Connector ticket does not identify the selected Drive object")
            scene_url = envelope["url"]
        try:
            host, _, expires = transfer_worker.signed_target(scene_url)
        except transfer_worker.Failure:
            raise ValueError("Invalid private scene ticket") from None
        if host != transfer_worker.ATTACHMENT_HOST or expires < time.time()+120:
            raise ValueError("Invalid or expiring private scene ticket")
    elif scene_ticket is not None:
        raise ValueError("A scene ticket requires cpu-blender-restore or cpu-ue-project")
    if ue_project:
        if native or forwarded or (args.action != "resume" and cap is None):
            raise ValueError("cpu-ue-project requires a batch cap, fixed arguments and an unmounted CPU")
        import cpu_ue_project
    if blender_cache:
        import cpu_blender
        if native or (args.action != "resume" and cap is None):
            raise ValueError("cpu-blender-cache requires a batch cap and an unmounted CPU")
    if kokoro:
        import cpu_kokoro
        if native or (args.action != "resume" and cap is None):
            raise ValueError("cpu-kokoro requires a batch cap and an unmounted CPU")
    if h5:
        if native or (args.action != "resume" and cap is None):
            raise ValueError("H5 requires a batch cap and unmounted Drive")
        if h5_gpu and (forwarded or meter is None or "multi_meter" not in ledger):
            raise ValueError("T4 H5 requires fixed arguments and a verified campaign account")
        import cpu_h5
    if godot:
        if native or (args.action != "resume" and cap is None):
            raise ValueError("Godot CPU recipes require a batch cap and an unmounted CPU")
        import cpu_godot
        import godot_receipt
    godot_input = getattr(args, "godot_vulkan_input", None)
    if godot_gpu:
        import t4_godot_vulkan
        if (meter is None or live_mode != "multi_meter" or not godot_input or native or forwarded
                or (args.action != "resume" and cap is None)):
            raise ValueError("Godot Vulkan requires a verified account, the fixed fixture and an approved cap")
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".zip") as fixture_check:
            with godot_input.open("rb") as source:
                godot_input_bytes = source.read((2 << 20) + 1)
            if len(godot_input_bytes) > 2 << 20:
                raise ValueError("Godot Vulkan fixture exceeds its upload limit")
            fixture_check.write(godot_input_bytes)
            fixture_check.flush()
            if not t4_godot_vulkan.input_ok(Path(fixture_check.name)):
                raise ValueError("Godot Vulkan fixture integrity failed")
    elif godot_input is not None:
        raise ValueError("--godot-vulkan-input requires t4-godot-vulkan")
    if blender:
        if forwarded or tools_file or weight_file:
            raise ValueError("T4 Blender accepts only its local scene and campaign budget")
        if args.action != "resume" and (not blend or blend.suffix.lower() != ".blend" or not blend.is_file() or cap is None):
            raise ValueError("T4 Blender requires an existing .blend and --batch-cap-cu")
    elif blend:
        raise ValueError("--blend requires the T4 Blender recipe")
    if any("://" in x for x in forwarded):
        raise ValueError("URL arguments prohibited")
    if args.action != "status" and not cpu and not gpu and not blender and not native and not workspace:
        raise ValueError("unattended model resources unavailable before allocation")
    if (tools_file or weight_file) and not obj:
        raise ValueError("ticket files require an object recipe")
    fixture = getattr(args, "tripo_input", None)
    if tripo:
        import t4_triposr
        if args.action != "resume" and cap is None:
            raise ValueError("t4-triposr requires --batch-cap-cu")
        if not fixture or native or forwarded or compute.sha(fixture) != t4_triposr.INPUT_SHA:
            raise ValueError("t4-triposr requires the fixed input PNG and unmounted Drive")
    elif fixture:
        raise ValueError("--tripo-input requires t4-triposr")
    trellis_fixture = getattr(args, "trellis_input", None)
    retry_target = getattr(args, "retry_attempt", None)
    diagnostic_trellis = getattr(args, "diagnose_trellis_retrieval", None)
    if diagnostic_trellis and (not trellis or args.action != "run" or cap is None or meter is None):
        raise ValueError("Expected an owner CLI TRELLIS retrieval diagnostic")
    if trellis:
        import l4_trellis
        if meter is None or "multi_meter" not in ledger:
            raise ValueError("TRELLIS requires the verified campaign account")
        if (not trellis_fixture or native or forwarded or not l4_trellis.fixture_ok(trellis_fixture)
                or (args.action != "resume" and cap is None)):
            raise ValueError("TRELLIS requires the fixed PNG, unmounted Drive and an approved batch cap")
        if args.action != "resume":
            prior = owned_attempts(ledger, meter, recipe)
            if diagnostic_trellis:
                error = "TRELLIS retrieval diagnostic requires the last failed and stopped L4 run on the original account"
                if (not re.fullmatch("[a-f0-9]{32}", diagnostic_trellis) or not prior):
                    raise ValueError(error)
                matches = [(i, row) for i, row in prior if row["id"] == diagnostic_trellis]
                if len(matches) != 1:
                    raise ValueError(error)
                index, row = matches[0]
                later_owned = [(i, later) for i, later in prior if i > index]
                derived = [later for _, later in prior if later.get("retrieval_diagnostic_of") == diagnostic_trellis]
                if (row["id"] != diagnostic_trellis
                        or row.get("state") != "released" or row.get("exit_code") != 1
                        or row.get("failure_category") in ("allocation_error_reconciled_empty", "preflight_released")
                        or row.get("after", {}).get("active") != 0 or row.get("after", {}).get("rate") != 0
                        or any(later.get("exit_code") == 0 for later in derived)
                        or any(later.get("recipe") == recipe and later.get("retrieval_diagnostic_of") == diagnostic_trellis
                               and later.get("state") not in ("released", "externally_blocked")
                               for _, later in later_owned)
                        or (directory / (diagnostic_trellis + "-l4-trellis.zip")).exists()):
                    raise ValueError(error)
                runtime = multi_meter.attempt_dir(directory, ledger, index)
                proof = compute.private_preflight_json(runtime / "terminated" / (diagnostic_trellis + ".json"), 4096)
                if (proof.get("attempt_id"), proof.get("hardware"), proof.get("confirmed_stop")) != (
                        diagnostic_trellis, "L4", True):
                    raise ValueError(error)
            elif args.action == "retry-blocked" and len(prior) == 1:
                index, first = prior[0]
                if retry_target is not None:
                    retry_target = trellis_retry_target(directory, ledger, meter, index, retry_target)
                elif (first is not ledger["attempts"][-1] or first["state"] != "externally_blocked"
                      or amount(first["hold"]) != 0 or multi_meter.owner_of(ledger, index) != meter.account):
                    raise ValueError("TRELLIS retry requires --retry-attempt with the original L4 attempt ID")
            elif prior or args.action == "retry-blocked":
                raise ValueError("TRELLIS already attempted on this campaign for the selected account")
    elif trellis_fixture:
        raise ValueError("--trellis-input requires l4-trellis")
    diagnostic_retry = getattr(args, "diagnose_sdxl_attempt", None)
    if diagnostic_retry is not None:
        if args.action != "run" or recipe != "t4-object-infer" or tools_file or cap is None or not weight_file:
            raise ValueError("SDXL diagnostic retry requires public T4 inference and an approved batch cap")
        sdxl_diagnostic_retry(directory, ledger, meter, diagnostic_retry)
    if retry_target is not None:
        if args.action != "retry-blocked" or not (object_gpu or trellis) or cap is None:
            raise ValueError("--retry-attempt requires retry-blocked, a supported GPU recipe and --batch-cap-cu")
        if object_gpu:
            retry_target = gpu_retry_target(ledger, meter, recipe, bool(tools_file), retry_target)
    if obj:
        import cpu_object
        if gpu and (not weight_file or native or forwarded or (args.action != "resume" and cap is None)):
            raise ValueError("SDXL inference requires a public checkpoint ticket, an approved cap, fixed arguments and unmounted Drive")
        if not gpu and (not tools_file or native):
            raise ValueError("cpu-object-restore requires a private tools ticket and unmounted CPU")
        if gpu and args.action != "resume":
            prior = [row for _, row in owned_attempts(ledger, meter, recipe)]
            last = prior[-1] if prior else {}
            settled = last.get("after") or {}
            repeated_public_run = (not tools_file and args.action == "run"
                                   and last.get("private_tools") is False
                                   and last.get("state") == "released" and last.get("exit_code") == 0
                                   and settled.get("active") == 0 and amount(settled.get("rate", 1)) == 0)
            if retry_target is None and diagnostic_retry is None and not repeated_public_run and any(
                    row.get("state") != "externally_blocked" or args.action != "retry-blocked"
                    or row.get("private_tools", True) == bool(tools_file) for row in prior):
                raise ValueError("SDXL object inference already attempted; resolve the prior outcome before a new run")
            if tools_file:
                from verify_cpu_rebuild import verify
                verify(directory)
        records = cpu_object.tickets(tools_file, weight_file)
    registration = getattr(args, "registration", None)
    packet_path = getattr(args, "verified_local_packet", None)
    if (registration or packet_path) and recipe != "cpu-restore":
        raise ValueError("--registration applies only to cpu-restore")
    if not cpu and not gpu and not blender and recipe != "l4-acceptance" and not workspace:
        raise ValueError("unknown campaign recipe")
    if cpu and forwarded:
        raise ValueError("CPU recipes take no forwarded arguments")
    if native and packet_path:
        raise ValueError("verified packet uses an unmounted CPU")
    if (recipe == "cpu-restore" and args.action != "resume" and
            not (native or registration or packet_path)):
        raise ValueError("explicit source or native-drive required before allocation")
    if meter is None:
        reading = sample(directory)
        ledger["max_observed_debit"] = str(max(amount(ledger["max_observed_debit"]),
                                               amount(ledger["baseline"]) - amount(reading["balance"])))
        compute_dir = directory / "compute"
        prior_debit = ledger["max_observed_debit"]
        reconcile_subject = True
    else:
        reading = multi_meter.observe(ledger, meter, meter.usage(directory))
        multi_meter.remaining(ledger)  # validate before publishing the new credit landmark
        compute.save(path, ledger)
        compute_dir = multi_meter.compute_dir(directory, ledger, meter.account)
        prior_debit = ledger["multi_meter"]["accounts"][meter.account]["max_observed_debit"]
        last = len(ledger["attempts"]) - 1
        reconcile_subject = last >= 0 and multi_meter.owner_of(ledger, last) == meter.account
    recover_id = getattr(args, "recover_stop", None)
    if recover_id is not None:
        if meter is None or not reconcile_subject:
            raise ValueError("Stop recovery requires the original verified Colab account")
        recover_finished_stop(directory, ledger, reading, recover_id)
    if reconcile_subject:
        reconcile_preflight(ledger, compute_dir, reading)
        reconcile_empty(ledger, compute_dir, reading)
        reconcile_terminated(ledger, compute_dir, reading)
    compute.save(path, ledger)
    limit = multi_meter.remaining(ledger) if meter is not None else available(ledger, amount(reading["balance"]))
    if use_balance:
        limit = multi_meter.balance_available(ledger, reading)
        if multi_meter.unsettled(directory, ledger):
            limit = Decimal(0)
    if args.action == "status":
        historical_total = str(multi_meter.total_authorization(ledger))
        budget = {"authorized_total_cu": historical_total}
        if use_balance:
            budget = dict(authorized_total_cu=None, historical_authorized_total_cu=historical_total,
                          policy="account_balance")
        print(json.dumps(dict(available=str(limit), reading=reading, **budget, **ledger)))
        return
    if args.action == "resume":
        if not reconcile_subject:
            raise ValueError("resume requires the original compute subject")
        if not ledger["attempts"] or not (compute_dir / "job.json").is_file():
            raise ValueError("no interrupted compute lease to resume")
        attempt = ledger["attempts"][-1]
        if attempt["arguments"] != forwarded or attempt["state"] != "reserved":
            raise ValueError("resume requires the original reserved invocation")
        limit = amount(attempt["hold"])
        if "batch_cap_cu" in attempt and not (
                0 < limit == amount(attempt["reserved_cu"]) <= amount(attempt["batch_cap_cu"])):
            raise ValueError("resume reservation exceeds or differs from the original approval")
        if obj and (bool(tools_file) != attempt.get("private_tools", True) or bool(weight_file) != attempt.get("weight") or (not gpu and limit > Decimal(".40"))):
            raise ValueError("resume requires original object set and ceiling")
        if (attempt.get("restore_mode") == "mounted" or attempt.get("native_drive")) and not native:
            raise ValueError("native Drive resume requires explicit opt-in")
        if workspace:
            if (attempt.get("workspace_hardware") != args.hardware
                    or attempt.get("workspace_minutes") != args.minutes):
                raise ValueError("Workspace resume requires the original hardware and retention window")
            if args.hardware not in compute.WORKSPACE_FLOOR or not 0 < limit <= 5:
                raise ValueError("Workspace resume requires its original safe CU cap")
        if blender and native and not attempt.get("native_drive"):
            raise ValueError("Blender resume requires the original runtime source")
        if cpu or gpu or blender:
            lease = json.loads((compute_dir / "job.json").read_text())
            if (lease.get("campaign_attempt_id") != attempt["id"] or
                    not 0 < limit == amount(attempt["reserved_cu"]) <= (Decimal("5") if gpu or blender else CPU_PROBE_CAP)):
                raise ValueError("CPU probe resume requires its original lease and budget")
    else:
        # A partial reservation can leave CU available while its lease still needs cleanup.
        if multi_meter.has_lease(directory, ledger) or (ledger["attempts"] and
                ledger["attempts"][-1]["state"] in ("reserved", "finished")):
            raise ValueError("previous reservation needs reconciliation before a new attempt")
        blocked = bool(ledger["attempts"] and ledger["attempts"][-1]["state"] == "externally_blocked")
        if retry_target is None and blocked != (args.action == "retry-blocked"):
            raise ValueError("external block requires explicit retry-blocked after conditions change")
        if limit <= 0 or reading["active"] or reading["rate"]:
            raise ValueError("no available allowance or existing account activity")
        if meter is not None:
            limit = min(limit, amount(reading["balance"]))
            if limit <= 0:
                raise ValueError("selected account has no CU balance")
        if cap is not None:
            limit = min(limit, cap)
        if workspace:
            import workspace_cli
            quote = workspace_cli.estimate(args.hardware, limit, args.minutes)
            if not quote["fits"] or limit != cap:
                raise ValueError("Requested workspace time or CU exceeds the available budget: "
                                 + json.dumps(quote, separators=(",", ":")))
        if cpu:
            limit = min(limit, Decimal(".40") if obj else CPU_PROBE_CAP)
        attempt = dict(id=uuid.uuid4().hex, before=reading, hold=str(limit), state="reserved", arguments=forwarded,
                       prior_debit=prior_debit)
        if trellis:
            attempt["chunked_download"] = True
        if diagnostic_trellis:
            attempt["retrieval_diagnostic_of"] = diagnostic_trellis
        if use_balance:
            attempt["account_reserve_cu"] = ledger["reserve"]
        if retry_target is not None:
            attempt["retry_of"] = retry_target
        if diagnostic_retry is not None:
            attempt["diagnostic_retry_of"] = diagnostic_retry
        if pin is not None:
            attempt["scene_pin"] = pin
        if meter is not None:
            attempt["compute_subject"] = meter.account
        job_id = os.environ.get("STUDIO_MCP_JOB_ID")
        if job_id is not None:
            if not re.fullmatch(r"[a-f0-9]{32}", job_id):
                raise ValueError("invalid MCP job id")
            attempt["mcp_job_id"] = job_id
        if cap is not None:
            attempt.update(batch_cap_cu=str(cap), reserved_cu=str(limit))
        if cpu or gpu or blender or workspace:
            attempt.update(recipe=recipe, reserved_cu=str(limit))
        if workspace:
            attempt.update(workspace_hardware=args.hardware, workspace_minutes=args.minutes)
        if native:
            attempt["native_drive"] = True
        if blender and meter is not None:
            attempt["require_blender_evidence"] = True
            if not native:
                attempt["blender_publisher_evidence"] = True
        if blender_drive_vault is not None:
            attempt["blender_drive_vault"] = blender_drive_vault
        if obj:
            attempt["weight"] = bool(weight_file)
            attempt["private_tools"] = bool(tools_file)
        if recipe == "cpu-restore":
            attempt["restore_mode"] = "mounted"
            if packet_path:
                from cpu_restore import verified_packet
                packet = verified_packet(packet_path)
                target = directory / (attempt["id"] + "-asset.packet")
                with target.open("xb") as stream:
                    stream.write(packet)
                attempt.update(restore_mode="verified-local-packet", asset_sha256=packet[:32].hex())
            elif registration:
                from restore_one import restore
                target = directory / (attempt["id"] + "-asset.bin")
                record = json.loads(registration.read_text())
                try:
                    verified = restore(record, target, None, source="drive", cpu_packet=True)
                except ValueError as exc:
                    if not native or not re.fullmatch(r"Drive HTTP 403 [A-Za-z_]+", str(exc)):
                        raise
                    from cpu_restore import MODEL_SNAPSHOT, TOOL_SNAPSHOT
                    digest = record["sha256"]
                    if digest not in (MODEL_SNAPSHOT, TOOL_SNAPSHOT):
                        raise ValueError("Drive HTTP 403 and no registered mounted path for this SHA") from None
                    target.with_suffix(".sha256").write_bytes(bytes.fromhex(digest))
                    attempt.update(drive_api_status=403, asset_sha256=digest)
                else:
                    attempt.update(restore_mode="local-drive-api", asset_sha256=verified["sha256"])
        if blender:
            scene = directory / (attempt["id"] + ".blend")
            with blend.open("rb") as source, scene.open("xb") as target:
                shutil.copyfileobj(source, target)
            attempt["blend_sha256"] = compute.sha(scene)
            if backend:
                attempt["cycles_backend"] = backend
        ledger["attempts"].append(attempt)
    compute.save(path, ledger)  # crash or missing accounting leaves the full allowance held
    if workspace:
        seconds = (compute.estimate_workspace_seconds(args.hardware, limit, args.minutes)
                   if args.action == "resume" else quote["seconds"])
        command = [str(Path(__file__).with_name("compute.py")), "workspace", "--hardware", args.hardware,
                   "--timeout", str(seconds)]
        if native:
            command.append("--drive")
    elif cpu or gpu or blender:
        if blender:
            scene = directory.resolve() / (attempt["id"] + ".blend")
            if compute.sha(scene) != attempt["blend_sha256"]:
                raise ValueError("reserved scene digest mismatch")
        receipt = directory.resolve() / (attempt["id"] + "-" + recipe + ".zip")
        script = Path(__file__).with_name(recipe.replace("-", "_") + ".py")
        if blender:
            receipt = receipt.with_suffix(".png")
            script = Path(__file__).resolve().parents[1] / "modules" / "blender_render.py"
        timeout = 600 if h5_gpu else 1800 if gpu or blender else 900 if obj else CPU_PROBE_TIMEOUT
        command = [str(Path(__file__).with_name("compute.py")), "run", "--hardware", hardware if gpu or blender else "cpu",
                   "--allocation-attempts", "1", "--timeout", str(timeout),
                   "--script", str(script), "--output", str(receipt)]
        if attempt.get("chunked_download"):
            command.append("--chunked-download")
        if blender:
            command.extend(["--input", str(scene)])
            if attempt.get("blender_publisher_evidence"):
                command.append("--blender-evidence")
            if backend:
                command.extend(["--cycles-backend", backend])
            if native:
                command.append("--drive")
            if blender_drive_vault is not None:
                command.extend(["--blender-drive-vault", blender_drive_vault])
        elif recipe == "cpu-probe" and native or attempt.get("restore_mode") == "mounted":
            command.append("--drive")
            if recipe == "cpu-restore" and "asset_sha256" in attempt:
                command.extend(["--input", str(directory.resolve() / (attempt["id"] + "-asset.sha256"))])
        elif recipe == "cpu-restore":
            suffix = ".packet" if attempt["restore_mode"] == "verified-local-packet" else ".bin"
            command.extend(["--input", str(directory.resolve() / (attempt["id"] + "-asset" + suffix))])
    else:
        command = [str(Path(__file__).with_name("acceptance.py")), "--native-drive", *forwarded]
    def invoke():
        runner = subprocess.run if meter is None else meter.invoke
        env = dict(os.environ, STUDIO_COMPUTE_STATE=str(compute_dir.resolve()),
                   STUDIO_CAMPAIGN_ATTEMPT_ID=attempt["id"], BROWSER="false")
        env.pop("STUDIO_CAMPAIGN_ACCOUNT_RESERVE", None)
        if "account_reserve_cu" in attempt:
            env["STUDIO_CAMPAIGN_ACCOUNT_RESERVE"] = str(amount(attempt["account_reserve_cu"]))
        try:
            return runner([sys.executable, *command, "--budget-cu", str(limit)], check=False, env=env)
        except multi_meter.PrelaunchNotSubmitted as primary:
            try:
                if meter is not None:
                    attempt["failure_category"] = "prelaunch_hold_retained"
                    if (args.action != "resume" and not multi_meter.has_lease(directory, ledger)
                            and not os.path.lexists(compute_dir / "terminated" / (attempt["id"] + ".json"))):
                        attempt.update(state="not_submitted", hold="0", failure_category="prelaunch_not_submitted")
                    compute.save(path, ledger)
            except Exception as secondary:
                # Keep the bridge exception, its cause and the secondary exception for the owner.
                primary.settlement_error = secondary
                if hasattr(primary, "add_note"):
                    primary.add_note("Unable to confirm persistence of prelaunch settlement")
                print("Unable to confirm persistence of prelaunch settlement", file=sys.stderr)
            raise

    if h5 or ue_project or godot or godot_gpu or kokoro or blender_cache:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            script = Path(tmp).resolve() / "worker.pyz"
            if h5:
                cpu_h5.bundle(script, gpu=h5_gpu)
            elif ue_project:
                cpu_ue_project.bundle(script)
            elif godot:
                cpu_godot.bundle(script, native=godot_native)
            elif godot_gpu:
                t4_godot_vulkan.bundle(script)
                fixed_scene = script.parent / "input.zip"
                fixed_scene.write_bytes(godot_input_bytes)
                command.extend(["--input", str(fixed_scene)])
            else:
                worker = cpu_kokoro if kokoro else cpu_blender
                worker.bundle(script)
            if ue_project or blender_restore:
                ticket=script.parent/"scene.ticket"
                with os.fdopen(os.open(ticket,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as stream:
                    if ue_project:
                        json.dump(dict(url=scene_url, sha256=cpu_ue_project.SHA, size=cpu_ue_project.SIZE), stream)
                    elif pin is None:
                        stream.write(scene_url)
                    else:
                        json.dump(dict(url=scene_url, sha256=pin["sha256"], size=pin["size"]), stream)
                command.extend(["--input", str(ticket), "--ticket-recipe", recipe])
                if args.action == "resume":
                    command.append("--resume-ticket")
            command[command.index("--script") + 1] = str(script)
            proc = invoke()
        if proc.returncode == 0:
            try:
                if h5:
                    cpu_h5.validate(receipt, gpu=h5_gpu)
                    if h5_gpu:
                        attempt["h5_receipt_sha256"] = compute.sha(receipt)
                elif ue_project:
                    attempt["ue_snapshot"] = cpu_ue_project.validate(receipt)["snapshot"]
                elif godot:
                    verified = godot_receipt.validate(receipt, native=godot_native)
                    attempt["pck_sha256"] = verified["artifacts"]["fixture.pck"]["sha256"]
                    if godot_native:
                        attempt["native_elf_sha256"] = verified["artifacts"]["standalone/fixture.x86_64"]["sha256"]
                elif godot_gpu:
                    t4_godot_vulkan.validate(receipt)
                    attempt["godot_vulkan_receipt_sha256"] = compute.sha(receipt)
                elif blender_cache:
                    checked=cpu_blender.check(receipt)
                    parent_sha = pin["sha256"] if pin else cpu_blender.SCENE_SHA
                    if blender_restore and (checked.get("parent_sha256") != parent_sha
                                            or checked["scene_sha256"] == parent_sha):
                        raise ValueError("Prior scene or edited output mismatch")
                    attempt["scene_sha256"] = checked["scene_sha256"]
                else:
                    attempt["wav_sha256"] = cpu_kokoro.validate(receipt)["sha256"]
            except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
                print(f"{recipe} receipt failed: {exc}", file=sys.stderr)
                proc.returncode = 1
    elif tripo or trellis:
        module, source = (t4_triposr, fixture) if tripo else (l4_trellis, trellis_fixture)
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            script = Path(tmp).resolve() / "worker.pyz"
            module.bundle(script)
            command[command.index("--script") + 1] = str(script)
            # Preserve the same bytes and filename for upload and interrupted-lease verification.
            staged = script.parent / "input.png"
            if trellis:
                shutil.copyfile(source, staged)
                if not module.fixture_ok(staged):
                    raise ValueError("TRELLIS input changed before upload")
            command.extend(["--input", str(staged if trellis else source.resolve())])
            proc = invoke()
        if proc.returncode == 0:
            try:
                report = module.verify(receipt)
            except (ValueError, OSError, KeyError, IndexError, TypeError, struct.error, zipfile.BadZipFile) as exc:
                print(f"{recipe} receipt failed: {exc}", file=sys.stderr)
                proc.returncode = 1
            else:
                metrics = report["metrics"]
                attempt.update(device=metrics["device"], torch=metrics["torch"],
                               inference_seconds=metrics["inference_seconds"],
                               peak_allocated_bytes=metrics["peak_allocated_bytes"],
                               glb_sha256=report["glb_sha256"])
    elif obj:
        with tempfile.TemporaryDirectory(prefix=".object-upload-", dir=directory) as tmp:
            work = Path(tmp).resolve()
            script = work / "worker.pyz"
            if gpu:
                import l4_object
                l4_object.bundle(script, hardware)
            else:
                cpu_object.bundle(script)
            ticket = work / "input.ticket"
            with os.fdopen(os.open(ticket, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                json.dump(records, stream)
            command[command.index("--script") + 1] = str(script)
            command.extend(["--input", str(ticket)])
            proc = invoke()
        if proc.returncode == 0:
            try:
                verified = l4_object.verify(receipt, bool(tools_file), hardware) if gpu else cpu_object.verify(receipt, bool(weight_file))
            except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
                print(str(exc) if str(exc).startswith(("CPU restore failed: ", f"{hardware} failed: ")) else f"Invalid {hardware} receipt" if gpu else "Invalid CPU receipt", file=sys.stderr)
                proc.returncode = 1
            else:
                if gpu:
                    attempt.update(verified["metrics"])
                    attempt["image_sha256"] = verified["image_sha256"]
                attempt["boot_sha256"] = verified["boot_sha256"]
    else:
        proc = invoke()
    if blender and proc.returncode == 0 and attempt.get("require_blender_evidence"):
        try:
            with private_state_file(receipt.with_suffix(".evidence.json")) as stream:
                raw = stream.read(4097)
            if len(raw) > 4096:
                raise ValueError("Oversized Blender evidence")
            frame_sha = compute.sha(receipt)
            compute.blender_evidence(json.loads(raw), frame_sha, "T4", backend,
                                     drive=not attempt.get("blender_publisher_evidence"))
        except (OSError, ValueError, compute.Failure) as exc:
            print(f"Blender render evidence rejected: {type(exc).__name__}", file=sys.stderr)
            proc.returncode = 1
        else:
            attempt.update(render_sha256=frame_sha, blender_evidence_sha256=hashlib.sha256(raw).hexdigest())
    attempt.update(exit_code=proc.returncode,
                   state="reserved" if (compute_dir / "job.json").exists() else "finished")
    compute.save(path, ledger)
    try:
        if meter is None:
            attempt["after"] = sample(directory)
        else:
            attempt["after"] = multi_meter.observe(ledger, meter, meter.usage(directory))
            compute.save(path, ledger)
    except (compute.Failure, ValueError, OSError, ArithmeticError, KeyError, TypeError) as exc:
        attempt["meter_error"] = str(exc) if meter is None else type(exc).__name__
        compute.save(path, ledger)
        raise ValueError(f"acceptance exit {proc.returncode}; final usage check: {attempt['meter_error']}") from exc
    reconcile_preflight(ledger, compute_dir, attempt["after"])
    reconcile_empty(ledger, compute_dir, attempt["after"])
    reconcile_terminated(ledger, compute_dir, attempt["after"])
    compute.save(path, ledger)
    return proc.returncode


def require_idle_policy_change(directory, jobs, ledger, action):
    import job_service

    if multi_meter.unsettled(directory, ledger):
        raise ValueError("Reconcile the existing campaign before " + action)
    if any((jobs / "profiles").glob("*/authorization.json")):
        raise ValueError("Resolve outstanding cloud grants before " + action)
    for folder in job_service.job_folders(jobs):
        state = folder / "state.json"
        if state.exists():
            job = job_service.read_json(state)
            if job["operation"] == "cloud" and job["status"] in job_service.LIVE:
                raise ValueError("Wait for the queued or active cloud job to settle")


def extend_budget(directory, approval_id, additional_cu, expected_total):
    """Record owner-authorized CU under the existing campaign and job-store locks."""
    import campaign_binding
    import job_service

    jobs, _, _ = campaign_binding.paths()
    if directory != job_service.campaign_dir(jobs):
        raise ValueError("Budget extension requires the registered owner campaign")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", approval_id):
        raise ValueError("Invalid owner approval ID")
    additional = multi_meter.extension_amount(additional_cu)
    expected = multi_meter.amount(expected_total)
    path = directory / "campaign.json"
    with job_service.locked(jobs):
        if directory != job_service.campaign_dir(jobs):
            raise ValueError("Campaign binding changed")
        with private_state_file(path) as stream:
            ledger = json.load(stream)
        if "multi_meter" not in ledger:
            raise ValueError("Budget extension requires a verified multi-account campaign")
        total = multi_meter.total_authorization(ledger)
        remaining = multi_meter.remaining(ledger)
        previous = next((entry for entry in ledger.get("budget_extensions", [])
                         if entry["approval_id"] == approval_id), None)
        if previous is not None:
            if (multi_meter.amount(previous["additional_cu"]), multi_meter.amount(previous["previous_total_cu"])) != (additional, expected):
                raise ValueError("Approval ID is already recorded with different terms")
            return {"approval_id": approval_id, "recorded": False, "total_cu": str(total),
                    "remaining_cu": str(remaining), "allocated": False}
        if total != expected:
            raise ValueError("Cumulative authorization changed since approval")
        if multi_meter.balance_policy(ledger):
            raise ValueError("Fixed CU extensions are inactive under account-balance authorization")
        require_idle_policy_change(directory, jobs, ledger, "adding CU")
        ledger.setdefault("budget_extensions", []).append({"approval_id": approval_id, "additional_cu": str(additional),
                                                          "previous_total_cu": str(total)})
        remaining = multi_meter.remaining(ledger)
        compute.save(path, ledger)
        compute.sync_directory(directory)
    return {"approval_id": approval_id, "recorded": True, "total_cu": str(total + additional),
            "remaining_cu": str(remaining), "allocated": False}



def authorize_balance(directory, approval_id, expected_total):
    """Record the owner policy change in the original metered campaign."""
    import campaign_binding
    import job_service

    jobs, _, _ = campaign_binding.paths()
    with job_service.locked(jobs):
        if directory != job_service.campaign_dir(jobs):
            raise ValueError("Account-balance authorization requires the registered owner campaign")
        path = directory / "campaign.json"
        with private_state_file(path) as stream:
            ledger = json.load(stream)
        if "multi_meter" not in ledger or not multi_meter.approval_id_valid(approval_id):
            raise ValueError("Expected a verified campaign and a valid owner approval ID")
        multi_meter.remaining(ledger)  # Validate historical authorization and metering.
        total = multi_meter.total_authorization(ledger)
        if total != amount(expected_total):
            raise ValueError("Historical authorization changed since approval")
        policy = dict(approval_id=approval_id, previous_total_cu=str(total))
        existing = multi_meter.balance_policy(ledger)
        if existing and ledger["account_balance_authorization"] != policy:
            raise ValueError("An account-balance authorization is already recorded")
        if not existing:
            require_idle_policy_change(directory, jobs, ledger, "changing authorization")
            ledger["account_balance_authorization"] = policy
            compute.save(path, ledger)
            compute.sync_directory(directory)
    return dict(**policy, recorded=not existing, policy="account_balance",
                protected_reserve_cu=ledger["reserve"], allocated=False)


def main(*, meter=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", required=True, type=Path)
    p.add_argument("--account", dest="global_account", help="owner-registered compute account")
    cmds = p.add_subparsers(dest="action", required=True)
    init = cmds.add_parser("init")
    for key in ("total", "reserve", "baseline"):
        init.add_argument("--" + key, required=True)
    status = cmds.add_parser("status")
    status.add_argument("--account")
    status.add_argument("--recover-stop", metavar="ATTEMPT_ID",
                        help="Owner-only recovery from the original official Colab CLI stop history")
    extension = cmds.add_parser("extend-budget", help="Record separately approved CU in the existing campaign")
    extension.add_argument("--approval-id", required=True)
    extension.add_argument("--additional-cu", required=True)
    extension.add_argument("--expected-total-cu", required=True)
    extension.add_argument("--confirm-owner-approval", action="store_true", required=True)
    balance = cmds.add_parser("authorize-account-balance", help="Record owner authorization to use selected account balances")
    balance.add_argument("--approval-id", required=True)
    balance.add_argument("--expected-total-cu", required=True)
    balance.add_argument("--confirm-owner-approval", action="store_true", required=True)
    import workspace_cli
    workspace_cli.add_arguments(cmds)
    for name in ("run", "resume", "retry-blocked"):
        action = cmds.add_parser(name)
        action.add_argument("--account")
        action.add_argument("--native-drive", action="store_true")
        action.add_argument("--tripo-input", type=Path)
        action.add_argument("--trellis-input", type=Path)
        action.add_argument("--godot-vulkan-input", type=Path)
        action.add_argument("--tools-url-file", type=Path)
        action.add_argument("--scene-ticket", type=Path)
        action.add_argument("--scene-pin", help="Immutable pin in the selected input resource")
        action.add_argument("--resource-registry", type=Path, help="Private owner profiles directory")
        action.add_argument("--weight-url-file", type=Path)
        if name == "retry-blocked":
            action.add_argument("--retry-attempt", help="Original settled GPU allocation failure ID for SDXL or TRELLIS")
        if name != "resume":
            action.add_argument("--recipe", choices=("cpu-probe", "cpu-restore", "cpu-object-restore", "cpu-godot", "cpu-godot-native", "t4-godot-vulkan", "cpu-kokoro", "cpu-h5", "t4-h5", "cpu-blender-cache", "cpu-blender-restore", "cpu-ue-project", "l4-object-infer", "t4-object-infer", "t4-blender-render", "t4-triposr", "l4-trellis"), help="fixed acceptance recipe")
            action.add_argument("--blend", type=Path, help="packed scene for t4-blender-render")
            action.add_argument("--cycles-backend", choices=("CUDA", "OPTIX"), help="override the Blender scene backend")
            source = action.add_mutually_exclusive_group()
            source.add_argument("--verified-local-packet", type=Path, help="owner-only formal models/tools CPU packet")
            source.add_argument("--registration", type=Path, help="local Drive registration for cpu-restore")
            action.add_argument("--batch-cap-cu", help="per-attempt approval in CU (0 < cap <= 5)")
        if name == "run":
            action.add_argument("--diagnose-trellis-retrieval", help="Replay one confirmed stopped L4 result-transfer failure with the same account")
            action.add_argument("--diagnose-sdxl-attempt", help="Replay a settled legacy T4 SDXL failure once with stage diagnostics")
        action.add_argument("arguments", nargs=argparse.REMAINDER)
    args = p.parse_args()
    if args.global_account is not None and getattr(args, "account", None) is not None:
        p.error("specify --account only once")
    if getattr(args, "account", None) is None:
        args.account = args.global_account
    os.umask(0o077)
    args.state = private_state_path(args.state)
    if args.action in ("workspace-plan", "workspace-start"):
        workspace_cli.gpu_schedule.choose(args, workspace_cli.estimate)
    if args.action in workspace_cli.DIRECT_ACTIONS:
        reply = workspace_cli.route(args)
        if hasattr(args, "selection"):
            reply["selection"] = args.selection
        print(json.dumps(reply))
        return
    if args.action == "workspace-start":
        if args.background:
            reply = workspace_cli.start_background(args)
            if hasattr(args, "selection"):
                reply["selection"] = args.selection
            print(json.dumps(reply))
            return
        args.action = "retry-blocked" if args.retry_blocked else "run"
        args.recipe = "workspace"
    with private_lock_file(args.state / "campaign.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "authorize-account-balance":
            if args.account is not None:
                raise ValueError("Account-balance authorization applies to the shared campaign")
            print(json.dumps(authorize_balance(args.state, args.approval_id, args.expected_total_cu)))
            return
        if args.action == "extend-budget":
            if args.account is not None:
                raise ValueError("Additional authorization applies to the shared campaign")
            print(json.dumps(extend_budget(args.state, args.approval_id, args.additional_cu, args.expected_total_cu)))
            return
        if meter is None and args.action != "init":
            bound = args.account is not None
            if not bound:
                with private_state_file(args.state / "campaign.json") as stream:
                    bound = "multi_meter" in json.load(stream)
            if bound:
                try:
                    from campaign_binding import build
                except ImportError as exc:
                    raise ValueError("verified compute binding unavailable") from exc
                meter = build(args.state, args)
                if meter is None:
                    raise ValueError("verified compute binding required")
        return execute(args.state, args, meter=meter)

if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, ArithmeticError, compute.Failure, multi_meter.PrelaunchNotSubmitted) as exc:
        sys.exit(str(exc))
