"""Fixed worker for one CPU-approved tiny asset. Receives only digest + asset."""
import hashlib
import json
import os
from pathlib import Path
import platform
import tempfile
import zipfile


# Pinned tools entry of the formal acceptance profile.
TOOL_VAULT = "AI Game Lab · P0-P1 Pilot/tool-cache"
TOOL_SNAPSHOT = "62c1fdad3656ab6a4e42b56df554359531166adb0cd907e4c577ac56fa352264"


MODEL_SNAPSHOT = "a359ed2900c77b7e0b5a952653df177c3e15c5c3895e9e71aa1c3ad8ce5daccf"


def verified_packet(path):
    if not path.is_file():
        raise ValueError("Expected a regular CPU packet")
    with path.open("rb") as stream:
        packet = stream.read(32 + 4096 + 1)
    expected = packet[:32].hex()
    if (not 32 < len(packet) <= 32 + 4096 or expected not in (MODEL_SNAPSHOT, TOOL_SNAPSHOT)
            or hashlib.sha256(packet[32:]).hexdigest() != expected):
        raise ValueError("Expected a verified formal models/tools packet of 1 to 4096 asset bytes")
    return packet


def mounted_manifest(mount=Path("/content/drive"), snapshot=None):
    snapshot = snapshot or TOOL_SNAPSHOT
    vaults = {TOOL_SNAPSHOT: TOOL_VAULT, MODEL_SNAPSHOT: "AI Game Lab · P0-P1 Pilot/model-cache"}
    if snapshot not in vaults:
        raise ValueError("No formal mounted manifest for this digest")
    root = mount / "MyDrive"
    if not os.path.ismount(mount) or not root.is_dir():
        raise ValueError("Official Drive mount is unavailable")
    manifest = (root / vaults[snapshot] / "manifests" / (snapshot + ".json")).resolve(strict=True)
    if not manifest.is_relative_to(root.resolve(strict=True)) or not manifest.is_file():
        raise ValueError("Invalid mounted manifest")
    with manifest.open("rb") as stream:
        data = stream.read(4097)
    return data, snapshot


def restore(source, destination):
    if source is None or source.suffix == ".sha256":
        snapshot = source.read_bytes().hex() if source is not None else None
        data, expected = mounted_manifest(snapshot=snapshot)
        mode = "mounted"
    else:
        with source.open("rb") as stream:
            packet = stream.read(32 + 4096 + 1)
        expected, data = packet[:32].hex(), packet[32:]
        mode = "verified-local-packet" if source.suffix == ".packet" else "local-drive-api"
    if not 0 < len(data) <= 4096:
        raise ValueError("Invalid tiny asset length")
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        restored = Path(directory) / "asset.bin"
        restored.write_bytes(data)
        actual = hashlib.sha256(restored.read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError("Restored file SHA-256 mismatch")
    receipt = dict(recipe="cpu-restore", source=mode, drive_mounted=(mode == "mounted"),
                   bytes=len(data), expected_sha256=expected, actual_sha256=actual)
    with zipfile.ZipFile(destination, "x") as result:
        result.writestr("receipt.json", json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    from google.colab import runtime
    if (not os.environ.get("TBE_RUNTIME_ADDR") or not getattr(runtime, "_IS_EXTERNAL_COLAB", False)
            or platform.system() != "Linux" or list(Path("/dev").glob("nvidia[0-9]*"))
            or not os.sched_getaffinity(0) or not platform.machine()):
        raise RuntimeError("Expected a hosted Linux CPU runtime")
    source = os.environ["STUDIO_INPUT"]
    restore(Path(source) if source else None, Path(os.environ["STUDIO_OUTPUT"]))
