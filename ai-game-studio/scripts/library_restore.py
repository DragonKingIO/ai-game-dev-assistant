"""Owner CLI only: restore one pinned member of an existing local v1 content vault."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import uuid

import profiles
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "modules"))
from drive_restore import sha
from drive_sync import transfer

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def directory(path, excluded=()):
    path = Path(path)
    profiles.require(path.is_absolute() and path.anchor == "/" and ".." not in path.parts,
                     "Expected absolute directory without traversal")
    fd = os.open("/", DIR)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
            if excluded:
                info = os.fstat(fd)
                profiles.require((info.st_dev, info.st_ino) not in excluded, "Unsafe output location")
        yield fd
    finally:
        os.close(fd)


def binding(root, relative):
    profiles.require(profiles.valid_directory(relative), "Invalid registered directory")
    with directory(Path(root) / relative) as fd:
        info = os.fstat(fd)
        return dict(root=str(root), device=info.st_dev, inode=info.st_ino)


@contextmanager
def file_under(fd, name):
    parts = Path(name).parts
    parent = os.dup(fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIR, dir_fd=parent)
            os.close(parent)
            parent = child
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], flags, dir_fd=parent), "rb") as stream:
            profiles.require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "Expected regular vault file")
            yield stream
    finally:
        os.close(parent)


def registered_vault(row):
    local = row.get("local")
    profiles.require(local is not None, "Resource has no registered local backend")
    return Path(local["root"]) / row["directory"], (local["device"], local["inode"])


def check_vault(fd, identity):
    info = os.fstat(fd)
    profiles.require((info.st_dev, info.st_ino) == identity, "Registered library directory changed")


def read_manifest(fd, digest):
    with file_under(fd, "manifests/" + digest + ".json") as manifest:
        raw = manifest.read((64 << 20) + 1)
    profiles.require(len(raw) <= 64 << 20 and hashlib.sha256(raw).hexdigest() == digest,
                     "Manifest size or SHA-256 mismatch")
    doc = json.loads(raw)
    profiles.require(isinstance(doc, dict) and type(doc.get("format")) is int
                     and doc["format"] == 1 and isinstance(doc.get("files"), dict),
                     "Invalid v1 manifest")
    return raw, doc["files"]


def restore(args):
    with profiles.directory_lock(args.state_dir) as settings:
        registry = profiles.load(settings)
        registry_stat = os.fstat(settings)
    alias = registry["selection"]["input"]
    profiles.require(alias is not None, "Select an input resource")
    row = registry["resources"][alias]
    vault, identity = registered_vault(row)
    digest = sha(args.snapshot)
    profiles.require(profiles.valid_directory(args.member), "Invalid relative member name")
    output = Path(args.output).absolute()
    registry_path = Path(args.state_dir).absolute()
    profiles.require(".." not in output.parts and not output.is_relative_to(vault)
                     and not output.is_relative_to(registry_path), "Unsafe output location")
    excluded = {identity, (registry_stat.st_dev, registry_stat.st_ino)}
    with directory(vault) as fd, directory(output.parent, excluded) as dest:
        check_vault(fd, identity)
        _, files = read_manifest(fd, digest)
        entry = files.get(args.member)
        profiles.require(isinstance(entry, dict) and type(entry.get("bytes")) is int
                         and 0 <= entry["bytes"] <= 64 << 30, "Missing or invalid member")
        expected = sha(entry.get("sha256"))
        with file_under(fd, f"blobs/{expected[:2]}/{expected}") as src:
            profiles.require(os.fstat(src.fileno()).st_size == entry["bytes"], "Blob size mismatch")
            temp = ".restore-" + uuid.uuid4().hex
            handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dest)
            try:
                with os.fdopen(handle, "wb") as dst:
                    actual, size = transfer(src, dst)
                    profiles.require((actual, size) == (expected, entry["bytes"]), "Blob checksum mismatch")
                    dst.flush()
                    os.fsync(dst.fileno())
                os.link(temp, output.name, src_dir_fd=dest, dst_dir_fd=dest)
            finally:
                os.unlink(temp, dir_fd=dest)
    return dict(scope="local", resource=alias, registration_id=row["id"], snapshot=digest,
                member=args.member, bytes=size, sha256=actual)
