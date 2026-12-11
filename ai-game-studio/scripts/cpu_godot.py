"""Bundle and execute the pinned Godot Linux CPU smoke job on the selected Colab VM."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
from itertools import chain
import json
import os
from pathlib import Path
import tempfile
import urllib.request
import zipfile
import zlib

from godot_receipt import (EDITOR_BYTES, EDITOR_SHA, LINUX_TEMPLATE_BYTES, LINUX_TEMPLATE_PACKED_BYTES,
                           LINUX_TEMPLATE_SHA, TEMPLATE_BYTES, TEMPLATE_SHA, require)

URL = "https://github.com/godotengine/godot-builds/releases/download/4.7.2-stable/Godot_v4.7.2-stable_linux.x86_64.zip"
LINUX_TEMPLATE_OFFSET = 834960686
TEMPLATE_URL = "https://github.com/godotengine/godot-builds/releases/download/4.7.2-stable/Godot_v4.7.2-stable_export_templates.tpz"


def bundle(dest, *, native=False):
    scripts = Path(__file__).resolve().parent
    with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED) as z:
        for name in ("godot_fixture.py", "godot_receipt.py", "cpu_godot.py"):
            target = "__main__.py" if name == "cpu_godot.py" and not native else name
            z.writestr(zipfile.ZipInfo(target), (scripts / name).read_bytes())
        if native:
            z.writestr(zipfile.ZipInfo("__main__.py"), "from cpu_godot import main\nmain(native=True)\n")


def verified_file(path, expected_size, expected_sha):
    if not path.is_file() or path.stat().st_size != expected_size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected_sha


def cached_release(directory, url, expected_size, expected_sha):
    path = directory / (expected_sha + ".zip")
    if verified_file(path, expected_size, expected_sha):
        return path, True
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        temp = Path(stream.name)
    try:
        digest, size = hashlib.sha256(), 0
        with urllib.request.urlopen(url, timeout=45) as src, temp.open("wb") as dst:
            for chunk in iter(lambda:src.read(1 << 20), b""):
                size += len(chunk)
                if size > expected_size:
                    raise ValueError("Official Godot archive exceeds size bound")
                digest.update(chunk)
                dst.write(chunk)
        if size != expected_size or digest.hexdigest() != expected_sha:
            raise ValueError("Official Godot archive digest mismatch")
        temp.replace(path)
        return path, False
    finally:
        temp.unlink(missing_ok=True)


class RangeIgnored(ValueError):
    pass


def template_chunk(bounds):
    start, end = bounds
    req = urllib.request.Request(TEMPLATE_URL, headers={
        "Range": f"bytes={start}-{end}", "Accept-Encoding": "identity",
    })
    with urllib.request.urlopen(req, timeout=30) as response:
        if response.status == 200:
            # A mirror may ignore Range. Do not accidentally read the full archive.
            raise RangeIgnored("Godot mirror ignored template range")
        require(response.status == 206 and response.geturl().startswith("https://")
                and response.headers.get("Content-Range") == f"bytes {start}-{end}/{TEMPLATE_BYTES}"
                and response.headers.get("Content-Encoding", "identity") == "identity",
                "Unexpected Godot template range")
        size = end - start + 1
        chunk = response.read(size + 1)
        require(len(chunk) == size, "Incomplete Godot template range")
        return chunk


def fetch_linux_member(destination):
    stop = LINUX_TEMPLATE_OFFSET + LINUX_TEMPLATE_PACKED_BYTES
    block = 2 << 20
    ranges = [(start, min(stop, start + block) - 1) for start in range(LINUX_TEMPLATE_OFFSET, stop, block)]
    try:
        first = template_chunk(ranges[0])
    except RangeIgnored:
        return False
    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
    digest = hashlib.sha256()
    size = 0
    with ThreadPoolExecutor(max_workers=4) as pool, destination.open("xb") as stream:
        for chunk in chain((first,), pool.map(template_chunk, ranges[1:])):
            data = decoder.decompress(chunk, LINUX_TEMPLATE_BYTES - size + 1)
            size += len(data)
            require(size <= LINUX_TEMPLATE_BYTES and not decoder.unconsumed_tail and not decoder.unused_data,
                    "Unpacked Godot template exceeds member bounds")
            stream.write(data)
            digest.update(data)
    require(decoder.eof and size == LINUX_TEMPLATE_BYTES and digest.hexdigest() == LINUX_TEMPLATE_SHA,
            "Godot Linux template checksum mismatch")
    return True


def cached_linux_template(cache):
    """Return the exact x86_64 release member when supported; preserve the TPZ fallback."""
    from godot_fixture import install_template

    target = cache / (LINUX_TEMPLATE_SHA + ".elf")
    with target.with_suffix(".lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if verified_file(target, LINUX_TEMPLATE_BYTES, LINUX_TEMPLATE_SHA):
            return target, True, "member_cache"
        full_archive = cache / (TEMPLATE_SHA + ".zip")
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            work = Path(tmp)
            if verified_file(full_archive, TEMPLATE_BYTES, TEMPLATE_SHA):
                candidate = install_template(full_archive, work)
                require(verified_file(candidate, LINUX_TEMPLATE_BYTES, LINUX_TEMPLATE_SHA),
                        "Cached Godot archive member checksum mismatch")
                source = "archive_cache"
            else:
                candidate = work / "linux_release.x86_64"
                if not fetch_linux_member(candidate):
                    zip_path, hit = cached_release(cache, TEMPLATE_URL, TEMPLATE_BYTES, TEMPLATE_SHA)
                    return zip_path, hit, None
                source = "release_range"
            candidate.chmod(0o700)
            candidate.replace(target)
        return target, source == "archive_cache", source


def main(*, native=False):
    from godot_fixture import run
    output = Path(os.environ["STUDIO_OUTPUT"])
    cache = Path.home()/".cache/ai-game-studio/godot"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        import time
        started = time.monotonic()
        editor, editor_hit = cached_release(cache, URL, EDITOR_BYTES, EDITOR_SHA)
        editor_ms = round((time.monotonic() - started) * 1000)
        if native:
            started = time.monotonic()
            templates, templates_hit, source = cached_linux_template(cache)
            downloads = {"editor_ms": editor_ms, "editor_cache_hit": editor_hit,
                         "templates_ms": round((time.monotonic() - started) * 1000),
                         "templates_cache_hit": templates_hit}
            if source:
                downloads.update(templates_source=source,
                                 templates_transfer_bytes=0 if templates_hit else LINUX_TEMPLATE_PACKED_BYTES)
                run(editor, output, member_template=templates, downloads=downloads)
            else:
                run(editor, output, templates=templates, downloads=downloads)
        else:
            run(editor, output)
    except Exception as exc:
        if output.exists():
            raise
        # Let compute retrieve the diagnostic; the campaign validator rejects a failure receipt.
        import urllib.error
        reason = ("HTTP " + str(exc.code)) if isinstance(exc, urllib.error.HTTPError) else str(exc)
        if "://" in reason:
            reason = type(exc).__name__
        with zipfile.ZipFile(output,"x") as z:
            z.writestr("failure.json",json.dumps({"error":reason[-8192:],"type":type(exc).__name__}))


if __name__ == "__main__":
    main()
