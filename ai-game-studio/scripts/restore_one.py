#!/usr/bin/env python3
"""Restore a single digest-pinned small file, optionally framing it for cpu_restore."""
import argparse
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from unittest.mock import patch

LIMIT = 4096


@contextmanager
def existing_session():
    if sys.platform == "darwin":
        import drive_oauth
        if drive_oauth.CONFIG.exists():
            import requests
            with requests.Session() as session:
                session.headers["Authorization"] = "Bearer " + drive_oauth.access_token()
                yield session
            return
    # The 0.8.0 public entry point can fall back to interactive sign-in.
    from colab_cli import auth
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), patch.object(
            auth, "_run_remote_flow", side_effect=ValueError("existing OAuth required")
        ):
            session = auth.get_credentials()
    finally:
        logging.disable(previous)
    with session:
        yield session


def check_response(response):
    if response.status_code != 200:
        reason = "request_failed"
        try:
            error = response.json()["error"]["errors"][0]["reason"]
            if re.fullmatch(r"[A-Za-z_]{1,64}", error):
                reason = error
        except (ValueError, TypeError, KeyError, IndexError):
            pass
        raise ValueError(f"Drive HTTP {response.status_code} {reason}")


def drive_bytes(session, file_id, digest):
    if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", file_id):
        raise ValueError("invalid Drive file ID")
    url = "https://www.googleapis.com/drive/v3/files/" + file_id
    options = dict(allow_redirects=False, timeout=(5, 15))
    with session.get(url, params=dict(fields="id,size,mimeType,capabilities/canDownload,sha256Checksum,trashed",
                                      supportsAllDrives="true"), **options) as response:
        check_response(response)
        meta = response.json()
    size = int(meta.get("size", -1))
    if (meta.get("id") != file_id or meta.get("trashed") or
            meta.get("capabilities", {}).get("canDownload") is not True or
            meta["mimeType"].startswith("application/vnd.google-apps.") or
            not 0 < size <= LIMIT or meta.get("sha256Checksum", digest) != digest):
        raise ValueError("Drive metadata rejected")
    with session.get(url, params=dict(alt="media", supportsAllDrives="true"),
                     headers={"Accept-Encoding": "identity"}, stream=True, **options) as response:
        check_response(response)
        if response.headers.get("Content-Encoding", "identity") != "identity":
            raise ValueError("unexpected Drive content encoding")
        data = response.raw.read(size + 1)
    if len(data) != size:
        raise ValueError("Drive size changed")
    return data


def mount_bytes(root, archive):
    if not isinstance(archive, str) or any(p in ("", ".", "..") for p in archive.split("/")) or "\\" in archive:
        raise ValueError("expected a relative archive path")
    parts = archive.split("/")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        directory = os.open(root, directory_flags)
        stack.callback(os.close, directory)
        for part in parts[:-1]:
            directory = os.open(part, directory_flags, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as src:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
                raise ValueError("mount source must be a small regular file")
            return src.read(LIMIT + 1)


def restore(record, output, root, source="auto", cpu_packet=False):
    digest = record.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("expected pinned SHA-256")
    if cpu_packet and record.get("approved_for_cpu") is not True:
        raise ValueError("CPU approval required")
    data = None
    if source == "mount" or (source == "auto" and "archive" in record):
        try:
            data = mount_bytes(root, record.get("archive"))
            backend = "directory"
        except FileNotFoundError:
            if source == "mount" or "file_id" not in record:
                raise
    if data is None:
        with existing_session() as session:
            data = drive_bytes(session, record.get("file_id"), digest)
        backend = "drive-v3"
    if not 0 < len(data) <= LIMIT or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("size or SHA-256 mismatch")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "verified"
        with stage.open("xb") as out:
            if cpu_packet:
                out.write(bytes.fromhex(digest))
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        stage.replace(output)
    return dict(source=backend, bytes=len(data), sha256=digest, cpu_packet=cpu_packet)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, default=os.getenv("STUDIO_INPUT"))
    parser.add_argument("--output", type=Path, default=os.getenv("STUDIO_OUTPUT"))
    parser.add_argument("--root", type=Path, default="/content/drive/MyDrive")
    parser.add_argument("--source", choices=("mount", "drive", "auto"), default="auto")
    parser.add_argument("--cpu-packet", action="store_true")
    args = parser.parse_args()
    if not args.request or not args.output:
        parser.error("set --request and --output or STUDIO_INPUT and STUDIO_OUTPUT")
    try:
        record = json.loads(args.request.read_text())
        print(json.dumps(restore(record, args.output, args.root, args.source, args.cpu_packet)))
    except Exception as exc:
        # Third-party authentication/network exceptions can contain sensitive URLs.
        message = str(exc) if type(exc) is ValueError and str(exc).startswith("Drive HTTP ") else type(exc).__name__
        sys.exit("Restore failed: " + message)
