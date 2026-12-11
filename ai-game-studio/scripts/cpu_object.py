"""Fixed hosted-CPU restore for the private tools manifest and optional public SDXL."""
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import time
import uuid
import zipfile

import transfer_worker

TOOLS = ("private-drive-tools", 1146, "62c1fdad3656ab6a4e42b56df554359531166adb0cd907e4c577ac56fa352264")
WEIGHT = ("official-huggingface-sdxl", 6938078334, "31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b")


def private_bytes(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        meta = os.fstat(stream.fileno())
        if (not stat.S_ISREG(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o600
                or meta.st_uid != os.getuid() or meta.st_size > limit):
            raise ValueError("expected owner-held 0600 ticket file")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized ticket")
    return raw


def tickets(tools_file, weight_file):
    records = []
    for path, (source, size, digest) in ((tools_file, TOOLS), (weight_file, WEIGHT)):
        if path is None:
            continue
        try:
            url = private_bytes(path, 16384).decode("ascii").rstrip("\r\n")
            host, _, _ = transfer_worker.signed_target(url)
            expected = transfer_worker.ATTACHMENT_HOST if source == TOOLS[0] else transfer_worker.MODEL_HOST
            if host != expected:
                raise ValueError("wrong ticket source")
        except (UnicodeError, ValueError, transfer_worker.Failure):
            raise ValueError("invalid, expired or improperly protected " + source + " ticket") from None
        records.append(dict(size=size, sha256=digest, url=url))
    return records


def bundle(path):
    here = Path(__file__).parent
    with zipfile.ZipFile(path, "x") as archive:
        for name, source in (("__main__.py", "cpu_object.py"), ("transfer_worker.py", "transfer_worker.py")):
            archive.writestr(zipfile.ZipInfo(name), (here / source).read_bytes())


def collect(records, cache, boot, context, assets=(TOOLS, WEIGHT)):
    if len(records) not in (1, 2):
        raise ValueError("invalid object count")
    cache.mkdir(mode=0o700, exist_ok=True)
    rows = []
    for record, (source, size, digest) in zip(records, assets):
        context.update(source=source, stage="validate_object")
        if set(record) != {"url", "size", "sha256"} or (record["size"], record["sha256"]) != (size, digest):
            raise ValueError("unregistered asset")
        start = time.monotonic()
        free = shutil.disk_usage(cache).free
        context["stage"] = "check_disk"
        if free < size + (64 << 20):
            raise OSError("insufficient disk")
        context["stage"] = "cold_restore"
        try:
            first = transfer_worker.download(record, cache)
        except transfer_worker.Failure as exc:
            if str(exc) != "interrupted":
                raise
            context["stage"] = "resume_partial"
            first = transfer_worker.download(record, cache)
        context["stage"] = "verified_read"
        if first != "committed" or transfer_worker.download(record, cache) != "cache_hit":
            raise ValueError("unexpected cache state")
        rows.append(dict(source=source, bytes=size, actual_sha256=digest, first=first,
                         second="cache_hit", elapsed_s=round(time.monotonic()-start, 3),
                         disk_free_before=free, disk_free_after=shutil.disk_usage(cache).free))
    return dict(recipe="cpu-object-restore", hardware="cpu", drive_mounted=False,
                boot_sha256=hashlib.sha256(uuid.UUID(boot).bytes).hexdigest(), resources=rows)


def verify(path, weight):
    with zipfile.ZipFile(path) as archive:
        if archive.namelist() != ["receipt.json"] or archive.getinfo("receipt.json").file_size > 4096:
            raise ValueError("invalid object receipt archive")
        r = json.loads(archive.read("receipt.json"))
    if r.get("status") == "failed":
        fields = [r.get(key) for key in ("source", "stage", "reason")]
        if all(isinstance(x, str) and re.fullmatch("[a-zA-Z0-9_-]{1,48}", x) for x in fields):
            raise ValueError("CPU restore failed: " + " / ".join(fields))
        raise ValueError("invalid failure receipt")
    if (set(r) != {"recipe", "hardware", "drive_mounted", "boot_sha256", "resources"}
            or r["recipe"] != "cpu-object-restore" or r["hardware"] != "cpu" or r["drive_mounted"] is not False
            or not re.fullmatch("[0-9a-f]{64}", r["boot_sha256"]) or len(r["resources"]) != 1 + weight):
        raise ValueError("invalid CPU receipt")
    verify_resources(r["resources"])
    return r


def verify_resources(rows, timeout=900, assets=(TOOLS, WEIGHT)):
    for row, (source, size, digest) in zip(rows, assets):
        if (set(row) != {"source","bytes","actual_sha256","first","second","elapsed_s","disk_free_before","disk_free_after"}
                or (row["source"], row["bytes"], row["actual_sha256"], row["first"], row["second"])
                != (source, size, digest, "committed", "cache_hit")
                or not math.isfinite(row["elapsed_s"]) or not 0 <= row["elapsed_s"] <= timeout
                or any(type(row[k]) != int or row[k] < 0 for k in ("disk_free_before","disk_free_after"))):
            raise ValueError("invalid object verification")


def read_records():
    path = Path(os.environ["STUDIO_INPUT"])
    try:
        path.chmod(0o600)
        return json.loads(private_bytes(path, 65536))
    finally:
        path.unlink(missing_ok=True)


def run(context):
    os.umask(0o077)
    records = read_records()
    context["stage"] = "runtime"
    from google.colab import runtime
    if (not os.environ.get("TBE_RUNTIME_ADDR") or not getattr(runtime, "_IS_EXTERNAL_COLAB", False)
            or platform.system() != "Linux" or list(Path("/dev").glob("nvidia[0-9]*"))
            or not os.sched_getaffinity(0) or os.path.ismount("/content/drive")):
        raise RuntimeError("expected unmounted hosted Linux CPU")
    return collect(records, Path.cwd() / "cache", Path("/proc/sys/kernel/random/boot_id").read_text().strip(), context)


def main():
    context = dict(source="worker", stage="read_tickets")
    try:
        report = run(context)
    except Exception as exc:
        reason = type(exc).__name__
        if isinstance(exc, transfer_worker.Failure) and re.fullmatch("[a-z0-9_]{1,48}", str(exc)):
            reason = str(exc)
        report = dict(status="failed", reason=reason, **context)
    with zipfile.ZipFile(os.environ["STUDIO_OUTPUT"], "x") as archive:
        archive.writestr("receipt.json", json.dumps(report))


if __name__ == "__main__":
    main()
