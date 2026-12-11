#!/usr/bin/env python3
"""Offline, read-only source check for RC2's pinned Blender 4.3.2 Linux archive."""
import argparse
import errno
import hashlib
import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT_INTERNAL = ("MyDrive", "tool-cache", "blobs")
CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Pin:
    size: int
    sha256: str


ARCHIVE = Pin(368852356, "4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6")
PARTS = (
    ("blender-4.3.2-Linux.part00", Pin(100663296, "1caba028834e45885f5f122fbcbc318ae501a83b9a96d4114bbedc99b6db6364")),
    ("blender-4.3.2-Linux.part01", Pin(100663296, "46a28a8b6b3ab3c4130825766ac75e56eaf73c7c050c7044c3573cb66a3164cf")),
    ("blender-4.3.2-Linux.part02", Pin(100663296, "83320a6d0bf3e20754dadd51004e570c2a8ced56da858b25b58156bceba79dd0")),
    ("blender-4.3.2-Linux.part03", Pin(66862468, "bc310c3875075f0687fccc6eaac1723f5dadcbd3114764b79de3a5007487a369")),
)


def check_file(root, rel, pin, concat=None):
    """Open only the requested descendant, without following directory or file symlinks."""
    try:
        dirs = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        here = os.open(root, dirs)
        try:
            for component in rel[:-1]:
                nxt = os.open(component, dirs, dir_fd=here)
                os.close(here)
                here = nxt
            fd = os.open(rel[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=here)
        finally:
            os.close(here)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return {"status": "not_regular"}
            if info.st_size != pin.size:
                return {"status": "wrong_size", "bytes": info.st_size}
            h = hashlib.sha256()
            size = 0
            while size < pin.size:
                block = stream.read(min(CHUNK, pin.size - size))
                if not block:
                    break
                size += len(block)
                h.update(block)
                if concat is not None:
                    concat.update(block)
            if size != pin.size or stream.read(1):
                return {"status": "size_changed", "hashed_bytes": size}
            got = h.hexdigest()
            return {"status": "verified" if got == pin.sha256 else "wrong_digest",
                    "bytes": size, "sha256": got}
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return {"status": "missing"}
        if exc.errno in (errno.EACCES, errno.EPERM):
            return {"status": "permission_denied"}
        return {"status": "unreadable", "errno": exc.errno}


def inspect_source(drive_root=None, parts_dir=None, mode="fixture", pin=ARCHIVE, parts=PARTS, prefix=ROOT_INTERNAL):
    canonical = {"status": "not_checked"}
    if drive_root is not None:
        if mode == "mounted" and not os.path.ismount(drive_root):
            canonical = {"status": "not_a_mountpoint"}
        else:
            canonical = check_file(drive_root, prefix + (pin.sha256[:2], pin.sha256), pin)

    split = {"status": "not_checked"}
    if parts_dir is not None:
        joined = hashlib.sha256()
        checks = []
        for name, item_pin in parts:
            checks.append(dict(name=name, **check_file(parts_dir, (name,), item_pin, joined)))
        match = all(r["status"] == "verified" for r in checks)
        split = {"status": "invalid", "files": checks}
        if match:
            size = sum(row["bytes"] for row in checks)
            combined = joined.hexdigest()
            split.update(status="verified" if size == pin.size and combined == pin.sha256 else "invalid",
                         combined_bytes=size, combined_sha256=combined)

    source = canonical["status"] == "verified"
    result = {"source_mode": mode, "archive_expected_bytes": pin.size, "archive_expected_sha256": pin.sha256,
              "canonical": canonical, "parts": split, "canonical_source_verified": source,
              "runtime_render_verified": False}
    if source and split["status"] != "invalid":
        result["result"] = "canonical_source_verified"
        return 0, result
    if not source and split["status"] == "verified" and canonical["status"] in ("missing", "not_checked"):
        result["result"] = "parts_verified_canonical_unverified"
        return 2, result
    result["result"] = "preflight_failed"
    return 1, result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--drive-root", type=Path, help="already mounted Drive root, or fixture root containing MyDrive")
    ap.add_argument("--parts-dir", type=Path, help="optional directory containing the four names pinned in RC2")
    ap.add_argument("--mode", choices=("fixture", "mounted"), default="fixture",
                    help="mounted requires the supplied Drive root to be a mountpoint; does not prove provider identity")
    ap.add_argument("--vault-relative", default="tool-cache", help="Owner-selected cache vault path relative to MyDrive")
    a = ap.parse_args()
    bits=a.vault_relative.split("/")
    if any(x in ("", ".", "..") or "\\" in x or not x.isprintable() for x in bits): ap.error("expected relative cache path")
    if a.drive_root is None and a.parts_dir is None:
        ap.error("provide --drive-root or --parts-dir")
    if a.mode == "mounted" and a.drive_root is None:
        ap.error("mounted mode requires --drive-root")
    code, result = inspect_source(a.drive_root, a.parts_dir, a.mode, prefix=("MyDrive",*bits,"blobs"))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
