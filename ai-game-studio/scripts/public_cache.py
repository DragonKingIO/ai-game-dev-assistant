"""Fetch a fixed public object over HTTPS into a private, reusable runtime cache."""
import fcntl
import hashlib
import subprocess


def file_sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def matches(path, record):
    return (path.is_file() and path.stat().st_size == record["bytes"]
            and file_sha(path) == record["sha256"])


def download(cache, record):
    target = cache / record["path"]
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with target.with_suffix(target.suffix + ".lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if matches(target, record):
            return True
        target.unlink(missing_ok=True)
        part = target.with_suffix(target.suffix + ".part")
        if part.exists() and part.stat().st_size >= record["bytes"] and not matches(part, record):
            part.unlink()
        if not matches(part, record):
            for attempt in range(2):
                # Redirect bodies can exceed small model configs. Exact size and
                # digest are checked independently before publishing to the cache.
                transfer_limit = max(record["bytes"], 64 << 10)
                command = ["curl", "--disable", "--fail", "--silent", "--location", "--proto", "=https",
                           "--proto-redir", "=https", "--connect-timeout", "15", "--max-time", "270",
                           "--max-filesize", str(transfer_limit), "--continue-at", "-", "--output", str(part), record["url"]]
                result = subprocess.run(command, stdin=subprocess.DEVNULL, timeout=280)
                if result.returncode == 0:
                    break
                if result.returncode == 33 and part.exists():
                    # This origin did not accept the existing range.
                    part.unlink()
                if attempt == 1:
                    raise subprocess.CalledProcessError(result.returncode, ["curl"])
            if not matches(part, record):
                part.unlink(missing_ok=True)
                raise ValueError("Public model size or checksum mismatch")
        part.replace(target)
        return False
