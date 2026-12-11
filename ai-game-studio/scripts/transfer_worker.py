"""Download one trusted HTTPS object into a private POSIX cache."""
import datetime
import fcntl
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MODEL_HOST = "us.aws.cdn.hf.co"
MODEL_SIZE = 6938078334
MODEL_SHA = "31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b"
ATTACHMENT_HOST = "sdmntprcentralus.oaiusercontent.com"
CHUNK = 1024 * 1024
MAX_TTL = 3600


class Failure(Exception):
    pass


def signed_target(url):
    if (not isinstance(url, str) or not url.isascii() or len(url) > 16384
            or re.search(r"[\x00-\x20\x7f\\#]", url)):
        raise Failure("invalid_source")
    try:
        parsed = urlsplit(url)
        host = parsed.netloc
        if (parsed.scheme != "https" or not parsed.path.startswith("/")
                or parsed.path == "/" or parsed.path.startswith("//")
                or host not in (ATTACHMENT_HOST, MODEL_HOST)):
            raise Failure("invalid_source")
        query = parse_qs(parsed.query, keep_blank_values=True)
        if any(k.lower() in {"access_token", "refresh_token", "oauth_token",
                             "authorization", "id_token"} for k in query):
            raise Failure("invalid_source")
        now = time.time()
        if host == ATTACHMENT_HOST:
            if (query.get("sp") != ["r"] or query.get("sr") != ["b"]
                    or any(len(query.get(k, [])) != 1 or not query[k][0].strip()
                           for k in ("sig", "se"))):
                raise Failure("invalid_attachment_ticket")
        elif any(len(query.get(k, [])) != 1 or not query[k][0].strip()
                 for k in ("Expires", "Signature", "Key-Pair-Id")):
            raise Failure("invalid_model_ticket")
        expires = now + MAX_TTL
        if "Expires" in query:
            expires = min(expires, int(query["Expires"][0]))
        if "se" in query:
            deadline = datetime.datetime.fromisoformat(query["se"][0].replace("Z", "+00:00"))
            if deadline.tzinfo is None:
                raise Failure("invalid_validity")
            expires = min(expires, deadline.timestamp())
        if expires <= now:
            raise Failure("refresh_url")
        target = parsed.path + ("?" + parsed.query if parsed.query else "")
        return host, target, expires
    except (ValueError, OverflowError):
        raise Failure("invalid_source") from None


def matches(path, size, digest):
    if not path.exists() or path.stat().st_size != size:
        return False
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest() == digest


def receive(part, size, offset, host, target, expires):
    conn = http.client.HTTPSConnection(host, timeout=20, context=ssl.create_default_context())
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    try:
        conn.request("GET", target, headers=headers)
        response = conn.getresponse()
        status = response.status
        if status in (401, 403, 404, 410):
            raise Failure("refresh_url")
        if status == 416 and offset:
            if response.getheader("Content-Range") != f"bytes */{size}":
                raise Failure("object_size_conflict")
            return "restart"
        if status not in (200, 206):
            raise Failure(f"http_{status}")
        if response.getheader("Content-Encoding", "identity") != "identity":
            raise Failure("unexpected_encoding")
        if status == 206 and response.getheader("Content-Range") != f"bytes {offset}-{size-1}/{size}":
            raise Failure("invalid_range")
        if status == 200:
            offset = 0
        remaining = size - offset
        length = response.getheader("Content-Length")
        if length is not None and length != str(remaining):
            raise Failure("length_conflict")
        with part.open("ab" if offset else "wb") as out:
            while True:
                if time.time() >= expires:
                    raise Failure("refresh_url")
                block = response.read1(min(CHUNK, remaining + 1))
                if not block:
                    break
                if len(block) > remaining:
                    raise Failure("length_conflict")
                out.write(block)
                remaining -= len(block)
            if remaining:
                raise Failure("interrupted")
        return "received"
    except (socket.timeout, ConnectionError, http.client.HTTPException, ssl.SSLError, socket.gaierror):
        raise Failure("interrupted") from None
    finally:
        conn.close()


def download(manifest, cache):
    if not isinstance(manifest, dict) or set(manifest) != {"size", "sha256", "url"}:
        raise Failure("invalid_manifest")
    size, digest = manifest["size"], manifest["sha256"]
    if (type(size) is not int or size < 0 or not isinstance(digest, str)
            or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise Failure("invalid_manifest")
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    final, part = cache / digest, cache / (digest + ".part")
    with (cache / (digest + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if matches(final, size, digest):
            return "cache_hit"
        if final.exists():
            if final.stat().st_size != size and matches(final, final.stat().st_size, digest):
                raise Failure("object_size_conflict")
            final.unlink()
        if not matches(part, size, digest):
            host, target, expires = signed_target(manifest["url"])
            if host == MODEL_HOST and (size != MODEL_SIZE or digest != MODEL_SHA):
                raise Failure("model_identity_conflict")
            offset = part.stat().st_size if part.exists() else 0
            if offset >= size and part.exists():
                part.unlink()
                offset = 0
            if receive(part, size, offset, host, target, expires) == "restart":
                part.unlink()
                receive(part, size, 0, host, target, expires)
            if not matches(part, size, digest):
                part.unlink(missing_ok=True)
                raise Failure("integrity_failure")
        with part.open("rb") as completed:
            os.fsync(completed.fileno())
        os.replace(part, final)
        directory = os.open(cache, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return "committed"


def main():
    try:
        if len(sys.argv) != 2:
            raise Failure("usage_worker_py_CACHE_DIR")
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            raise Failure("invalid_manifest")
        result = download(json.loads(raw), Path(sys.argv[1]))
    except Failure as exc:
        result = str(exc)
    except (ValueError, UnicodeError, RecursionError):
        result = "invalid_manifest"
    except OSError:
        result = "io_failure"
    print(json.dumps({"status": result}))
    return 0 if result in ("cache_hit", "committed") else 1


if __name__ == "__main__":
    sys.exit(main())
