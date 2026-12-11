"""Restore a SHA-addressed v1 Drive snapshot to a single verified runtime ZIP."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import zipfile


def vault_root(relative=None, mount=Path("/content/drive")):
    override = os.getenv("STUDIO_DRIVE_VAULT")
    if override and relative is None:
        return Path(override).resolve(strict=True)
    if not os.path.ismount(mount) or not (mount / "MyDrive").is_dir():
        raise RuntimeError("Owner-mounted Drive or STUDIO_DRIVE_VAULT required")
    root = (mount / "MyDrive").resolve(strict=True)
    if relative is None:
        relative = "AI-Game-Cache"
    if not isinstance(relative, str) or not relative or any(
        part in ("", ".", "..") for part in relative.split("/")
    ) or "\\" in relative:
        raise ValueError("Expected a vault path relative to MyDrive")
    vault = (root / relative).resolve(strict=True)
    if not vault.is_relative_to(root) or not vault.is_dir():
        raise ValueError("Vault outside MyDrive or missing")
    return vault


def member(vault, rel):
    p = (vault / rel).resolve(strict=True)
    if not p.is_relative_to(vault.resolve()) or not p.is_file():
        raise ValueError("Invalid vault entry")
    return p


def sha(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Invalid SHA-256")
    return value


def restore(request, dest, vault=None):
    record = json.loads(request.read_bytes())
    snapshot = sha(record["snapshot"])
    if vault is None:
        vault = vault_root(record.get("vault"))
    manifest = member(vault, "manifests/" + snapshot + ".json")
    if manifest.stat().st_size > 64*1024**2:
        raise ValueError("Manifest too large")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != snapshot:
        raise ValueError("Manifest checksum mismatch")
    record = json.loads(raw)
    if record.get("format") != 1 or not isinstance(record.get("files"), dict):
        raise ValueError("Unsupported snapshot")
    items = record["files"]
    if len(items) > 100000:
        raise ValueError("Too many members")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "restored.zip"
        with zipfile.ZipFile(stage, "w", zipfile.ZIP_STORED) as out:
            for name, entry in sorted(items.items()):
                path = PurePosixPath(name)
                if (not path.parts or path.as_posix() != name or path.is_absolute() or ".." in path.parts
                        or any(c in name for c in ("\\", ":", "\x00"))
                        or any(str(parent) in items for parent in path.parents)):
                    raise ValueError("Invalid manifest path")
                digest = sha(entry["sha256"])
                blob = member(vault, "blobs/" + digest[:2] + "/" + digest)
                size = blob.stat().st_size
                if size != entry["bytes"]:
                    raise ValueError("Blob size mismatch")
                h = hashlib.sha256()
                with blob.open("rb") as src, out.open(name, "w", force_zip64=True) as target:
                    for block in iter(lambda: src.read(2**20), b""):
                        h.update(block)
                        target.write(block)
                if h.hexdigest() != digest:
                    raise ValueError("Blob checksum mismatch")
        stage.replace(dest)


if __name__ == "__main__":
    restore(Path(os.environ["STUDIO_INPUT"]), Path(os.environ["STUDIO_OUTPUT"]))
