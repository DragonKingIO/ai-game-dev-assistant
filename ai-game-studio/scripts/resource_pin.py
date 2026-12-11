"""Private, immutable connector object identities under the profiles registry lock."""
import json
import os
import re
import stat
import uuid

import profiles


def validate(pin):
    profiles.require(isinstance(pin, dict) and set(pin) == {"drive_id", "sha256", "size"}
                     and isinstance(pin["drive_id"], str)
                     and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", pin["drive_id"])
                     and isinstance(pin["sha256"], str) and re.fullmatch("[0-9a-f]{64}", pin["sha256"])
                     and type(pin["size"]) is int and 0 < pin["size"] < 2**63,
                     "Invalid Drive object pin")
    return pin


def validate_recorded(row):
    profiles.require(isinstance(row, dict) and set(row) ==
                     {"resource", "registration_id", "pin", "drive_id", "size", "sha256"}
                     and profiles.valid_name(row["resource"]) and profiles.valid_name(row["pin"])
                     and isinstance(row["registration_id"], str)
                     and re.fullmatch("[0-9a-f]{32}", row["registration_id"]),
                     "Invalid reserved resource registration")
    validate({key: row[key] for key in ("drive_id", "sha256", "size")})


def filename(state, alias, name):
    profiles.require(profiles.valid_name(alias) and alias in state["resources"]
                     and profiles.valid_name(name), "Unknown resource or invalid pin name")
    return "pin-" + state["resources"][alias]["id"] + "-" + name + ".json"


def register(fd, state, args):
    target = filename(state, args.resource, args.name)
    pin = validate(dict(drive_id=args.drive_id, sha256=args.sha256, size=args.size))
    tmp = ".pin-" + uuid.uuid4().hex
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "w") as out:
            json.dump(pin, out)
            out.flush()
            os.fsync(out.fileno())
        os.link(tmp, target, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        os.unlink(tmp, dir_fd=fd)
    os.fsync(fd)
    return dict(resource=args.resource, pin=args.name, **pin)


def selected(fd, state, name):
    alias = state["selection"]["input"]
    target = filename(state, alias, name)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(target, flags, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        profiles.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                         and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= 2048,
                         "Unsafe resource pin")
        pin = validate(json.loads(stream.read(2049)))
    return dict(resource=alias, registration_id=state["resources"][alias]["id"], pin=name, **pin)
