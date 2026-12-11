"""Sync a full logical ZIP snapshot to an explicitly available content-addressed vault."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile
import zipfile


def vault_root():
    override = os.getenv("STUDIO_DRIVE_VAULT")
    if override:
        return Path(override).resolve(strict=True)
    mount = Path("/content/drive")
    if not os.path.ismount(mount) or not (mount / "MyDrive").is_dir():
        raise RuntimeError("Owner-mounted Drive or STUDIO_DRIVE_VAULT required")
    return mount / "MyDrive" / "AI-Game-Cache"


def safe_name(s):
    p = PurePosixPath(s)
    if (not p.parts or p.as_posix() != s or p.is_absolute() or ".." in p.parts
            or any(c in s for c in ("\\", ":", "\x00"))):
        raise ValueError("Invalid snapshot path")
    return p


def transfer(src, dest=None):
    h = hashlib.sha256()
    size = 0
    for block in iter(lambda: src.read(2**20), b""):
        h.update(block)
        size += len(block)
        if dest is not None:
            dest.write(block)
    return h.hexdigest(), size


def contained(vault, path):
    if not path.resolve().is_relative_to(vault.resolve()):
        raise ValueError("Vault member points outside vault")
    return path


def sync(source, vault):
    items = {}
    new_bytes = 0
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        if len(entries) > 100000 or sum(e.file_size for e in entries) > 64*1024**3:
            raise ValueError("Snapshot too large")
        names, dirs, files = set(), set(), set()
        for info in entries:
            path = safe_name(info.orig_filename.removesuffix("/"))
            mode = stat.S_IFMT(info.external_attr >> 16)
            if (path in names or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or any(a in files for a in path.parents) or info.flag_bits & 1):
                raise ValueError("Invalid ZIP member")
            names.add(path)
            dirs.update(path.parents)
            if info.is_dir():
                dirs.add(path)
            else:
                if path in dirs:
                    raise ValueError("File/directory conflict")
                files.add(path)
        for info in entries:
            if info.is_dir():
                continue
            with archive.open(info) as src:
                digest, size = transfer(src)
            dest = contained(vault, vault / "blobs" / digest[:2] / digest)
            if dest.exists():
                with dest.open("rb") as existing:
                    if transfer(existing) != (digest, size):
                        raise ValueError("Corrupt cached blob")
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
                    stage = Path(tmp) / "data"
                    with archive.open(info) as src, stage.open("xb") as out:
                        if transfer(src, out) != (digest, size):
                            raise ValueError("Source changed during sync")
                    with stage.open("rb") as written:
                        if transfer(written) != (digest, size):
                            raise IOError("Staged blob digest mismatch")
                    stage.replace(dest)
                new_bytes += size
            items[info.filename] = {"sha256": digest, "bytes": size}
    data = json.dumps({"format": 1, "files": items}, sort_keys=True, separators=(",", ":")).encode()
    snapshot = hashlib.sha256(data).hexdigest()
    manifest = contained(vault, vault / "manifests" / (snapshot + ".json"))
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=manifest.parent) as tmp:
        stage = Path(tmp) / "manifest"
        stage.write_bytes(data)
        stage.replace(manifest)
    if manifest.read_bytes() != data:
        raise IOError("Published manifest digest mismatch")
    return {"snapshot": snapshot, "files": len(items), "new_blob_bytes": new_bytes}


if __name__ == "__main__":
    receipt = sync(Path(os.environ["STUDIO_INPUT"]), vault_root())
    dest = Path(os.environ["STUDIO_OUTPUT"])
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        p = Path(tmp) / "receipt"
        p.write_text(json.dumps(receipt) + "\n")
        p.replace(dest)
