"""Verify the selected Google identity and query its Colab usage without allocating."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from types import SimpleNamespace

import profiles

USAGE_FIELDS = ("balance_cu", "rate_cu_per_hour", "active_assignments")


def subject_digest(issuer, subject):
    if issuer != "https://accounts.google.com" or not isinstance(subject, str) or not re.fullmatch(r"[!-~]{1,255}", subject):
        raise ValueError("Invalid Google identity response")
    return hashlib.sha256(json.dumps([issuer, subject], separators=(",", ":")).encode()).hexdigest()


def read_provider(args, row, operation, subject=None):
    command = [str(args.python.absolute()), "-B", str(Path(__file__).with_name("account_cli.py")),
               "--state-dir", str(args.state_dir), "--id", row["id"], "--route", row["route"]]
    if subject is not None:
        command.append("--expected-sub-stdin")
    try:
        proc = subprocess.run([*command, operation], input=subject or "", text=True, capture_output=True, timeout=50)
        value = json.loads(proc.stdout)
    except (subprocess.TimeoutExpired, ValueError):
        raise ValueError("Colab account check timed out or returned an invalid response") from None
    if proc.returncode or value.get("ok") is not True:
        reason = value.get("error")
        raise ValueError(reason if reason in {"authorization_required", "identity_mismatch", "identity_unavailable",
                         "registration_changed", "keychain_unavailable", "unsupported_cli_version"} else "Colab account check failed")
    if value.get("registration_id") != row["id"] or value.get("route") != row["route"]:
        raise ValueError("Registration changed during provider check")
    return value


def check_pin(fd, name, digest, create, allow_missing=False):
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        if allow_missing:
            return
        if not create:
            raise ValueError("Initial owner identity confirmation required (--pin-first)") from None
        handle = os.open(name, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600, dir_fd=fd)
        with os.fdopen(handle, "wb") as pin:
            pin.write(digest.encode("ascii"))
            pin.flush()
            os.fsync(pin.fileno())
        os.fsync(fd)
        return
    with os.fdopen(handle, "rb") as pin:
        info = os.fstat(pin.fileno())
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid() or info.st_nlink != 1):
            raise ValueError("Unsafe stored account identity")
        if pin.read(65) != digest.encode("ascii"):
            raise ValueError("Google identity changed; original registration is still pinned")


def run(args, reader=read_provider, *, expected_registration=None):
    def registered(fd):
        row = profiles.load(fd)["accounts"].get(args.alias)
        if not row:
            raise ValueError("Unknown Colab account alias")
        return row
    with profiles.directory_lock(args.state_dir) as fd:
        row = registered(fd)
        if expected_registration is not None and row != expected_registration:
            raise ValueError("Registration changed")
    identity = reader(args, row, "identity")
    subject = identity["sub"]
    digest = subject_digest(identity["issuer"], subject)
    name = "subject-" + row["id"]
    with profiles.directory_lock(args.state_dir) as fd:
        if registered(fd) != row:
            raise ValueError("Registration changed")
        check_pin(fd, name, digest, False, allow_missing=args.pin_first)
    result = reader(args, row, "usage", subject)
    with profiles.directory_lock(args.state_dir) as fd:
        if registered(fd) != row:
            raise ValueError("Registration changed")
        check_pin(fd, name, digest, args.pin_first)
    return dict(alias=args.alias, authenticated=True, **{key: result[key] for key in USAGE_FIELDS})


STATUS_CODES = {
    "authorization_required": "authorization_required",
    "Initial owner identity confirmation required (--pin-first)": "identity_confirmation_required",
    "Google identity changed; original registration is still pinned": "identity_mismatch",
    "identity_mismatch": "identity_mismatch",
    "identity_unavailable": "identity_unavailable",
    "keychain_unavailable": "keychain_unavailable",
    "unsupported_cli_version": "unsupported_cli_version",
}


def list_registered(args, reader=read_provider):
    with profiles.directory_lock(args.state_dir) as fd:
        registry = profiles.load(fd)
    default = registry["selection"]["compute"]
    checked = {}
    for alias, registration in sorted(registry["accounts"].items()):
        query = SimpleNamespace(state_dir=args.state_dir, python=args.python, alias=alias, pin_first=False)
        row = {"registration_id": registration["id"], "route": registration["route"]}
        try:
            result = run(query, reader, expected_registration=registration)
        except (ValueError, OSError) as exc:
            row.update(status=STATUS_CODES.get(str(exc), "account_check_failed"),
                       balance_cu=None, rate_cu_per_hour=None, active_assignments=None)
        else:
            row.update(status="verified", **{key: result[key] for key in USAGE_FIELDS})
        checked[alias] = row
    with profiles.directory_lock(args.state_dir) as fd:
        current = profiles.load(fd)
        if current["accounts"] != registry["accounts"] or current["selection"]["compute"] != default:
            raise ValueError("Account registry or default changed during listing; run account-list again")
    return dict(default_compute=default, accounts=checked, compute_units_requested=0)
