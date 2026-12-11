"""Fixed Linux H5 acceptance with explicit SwiftShader or NVIDIA Vulkan."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
import zipfile
import zlib

# Stable channel from the Chrome for Testing manifest. Node is the latest non-prerelease
# in nodejs.org/dist/index.json; its digest comes from that release's SHASUMS256.txt.
CHROME = "158.0.8127.107"
NODE = "v26.14.0"
CHROME_URL = f"https://storage.googleapis.com/chrome-for-testing-public/{CHROME}/linux64/chrome-headless-shell-linux64.zip"
NODE_URL = f"https://nodejs.org/dist/{NODE}/node-{NODE}-linux-x64.tar.xz"
CHROME_SHA = "a471489f6d63a8bf235009d2a74f4465e9adff3c79eb8620602775a284b999af"
# The NVIDIA recipe uses full Chrome in unified headless mode.
NVIDIA_CHROME_URL = f"https://storage.googleapis.com/chrome-for-testing-public/{CHROME}/linux64/chrome-linux64.zip"
NVIDIA_CHROME_SHA = "6cd5523dce2a8fe69e1578f36602afcee2ddda3d89ca8030abe25d60929353f7"
NODE_SHA = "9d71dc178e15eb59247e7acfc863b1ad501d0c8feffbec81ff775d43cfb0e8f1"
LOCK_SHA = "b776197380fa5ae4a2bbb513e48332bf3a7bb2dccecb2965c223e10f7b069c07"
PACKAGES = {"three":"0.187.0", "babylonjs":"9.38.1", "phaser":"4.2.1",
            "playwright-core":"1.65.2", "eventemitter3":"5.0.4"}
ENGINE_VERSIONS = {"three":"187", "babylon":PACKAGES["babylonjs"], "phaser":PACKAGES["phaser"]}
FILES = ("package.json", "package-lock.json", "qa.mjs", "scene.js")
FIXTURE = "h5_cpu_fixture"
REGISTRY = "https://registry.npmjs.org"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify_lock(raw):
    if sha(raw) != LOCK_SHA:
        raise ValueError("Unexpected H5 npm lock")
    packages = dict(json.loads(raw)["packages"])
    del packages[""]
    if set(packages) != {"node_modules/" + name for name in PACKAGES}:
        raise ValueError("Unexpected H5 npm package")
    for name, version in PACKAGES.items():
        row = packages["node_modules/" + name]
        if (row["version"] != version or row["resolved"] != f"{REGISTRY}/{name}/-/{name}-{version}.tgz"
                or not row["integrity"].startswith("sha512-")
                or len(base64.b64decode(row["integrity"][7:], validate=True)) != 64):
            raise ValueError("Invalid H5 npm integrity record")


def bundle(dest, *, gpu=False):
    if not all(re.fullmatch("[0-9a-f]{64}", value) for value in (NVIDIA_CHROME_SHA if gpu else CHROME_SHA, NODE_SHA)):
        raise ValueError("Runtime archive pin unavailable")
    here = Path(__file__).parent
    verify_lock((here / FIXTURE / "package-lock.json").read_bytes())
    with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED) as z:
        for src, name in [(Path(__file__), "__main__.py"), (here/"h5_check.py", "h5_check.py"),
                          *((here/FIXTURE/f, FIXTURE+"/"+f) for f in FILES)]:
            z.writestr(zipfile.ZipInfo(name), src.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        if gpu:
            z.writestr(zipfile.ZipInfo("nvidia_browser.py"), (here/"nvidia_browser.py").read_bytes(),
                       compress_type=zipfile.ZIP_DEFLATED)


def download(url, digest, dest, *, limit=180 << 20):
    h = hashlib.sha256()
    with urlopen(url, timeout=30) as src, dest.open("xb") as out:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            if out.tell() + len(chunk) > limit:
                raise ValueError("Unexpected runtime archive size")
            h.update(chunk)
            out.write(chunk)
    if h.hexdigest() != digest:
        raise ValueError("Runtime archive checksum mismatch")


def png_check(data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid H5 PNG signature")
    pos, packed, channels = 8, bytearray(), 0
    while pos + 12 <= len(data):
        size = int.from_bytes(data[pos:pos+4], "big")
        tag = data[pos+4:pos+8]
        end = pos+8+size
        chunk = data[pos+8:end]
        if end+4 > len(data) or zlib.crc32(tag+chunk) != int.from_bytes(data[end:end+4], "big"):
            raise ValueError("Damaged H5 PNG")
        if pos == 8:
            if tag != b"IHDR" or size != 13:
                raise ValueError("Invalid H5 PNG header")
            w,h,depth,color,comp,filt,interlace = struct.unpack(">IIBBBBB",chunk)
            if (w,h,depth,comp,filt,interlace) != (480,320,8,0,0,0) or color not in (2,6):
                raise ValueError("Unexpected H5 frame format")
            channels = 3 if color == 2 else 4
        if tag == b"IDAT":
            packed.extend(chunk)
        pos = end+4
        if tag == b"IEND":
            if size or pos != len(data):
                raise ValueError("Invalid H5 PNG end")
            stride = 1+480*channels
            decoder = zlib.decompressobj()
            try:
                pixels = decoder.decompress(packed, stride*320+1)
            except zlib.error:
                raise ValueError("Damaged H5 compressed pixels") from None
            if (not decoder.eof or decoder.unused_data or len(pixels) != stride*320
                    or any(f > 4 for f in pixels[::stride])):
                raise ValueError("Invalid H5 pixel data")
            return
    raise ValueError("Incomplete H5 PNG")


def validate(path, *, gpu=False):
    if Path(path).stat().st_size > 5 << 20:
        raise ValueError("Oversized H5 archive")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if names == ["failure.json"] and z.getinfo(names[0]).file_size < 512:
            raise ValueError(format_failure(json.loads(z.read(names[0])), gpu=gpu))
        files = {name+".png" for name in ENGINE_VERSIONS}
        if (len(names) != 4 or set(names) != files | {"report.json"}
                or any(i.file_size > 1 << 20 for i in z.infolist()) or z.getinfo("report.json").file_size > 8192):
            raise ValueError("Unexpected H5 receipt entries")
        row = json.loads(z.read("report.json"))
        required = {"backend","platform","browser","node","lock_sha256","engines","artifacts","timings"}
        stages = set(STAGES[1:]) - (set() if gpu else {"nvidia"})
        if (not isinstance(row, dict) or set(row) != (required | {"gpu"} if gpu else required)
                or row["backend"] != ("nvidia-vulkan" if gpu else "cpu-swiftshader")
                or row["platform"] != "linux-x64" or row["browser"] != CHROME
                or row["node"] != NODE or row["lock_sha256"] != LOCK_SHA
                or set(row["artifacts"]) != files or set(row["engines"]) != set(ENGINE_VERSIONS)
                or set(row["timings"]) != stages):
            raise ValueError("Unexpected H5 receipt environment")
        if gpu:
            validate_gpu(row["gpu"])
        durations = list(row["timings"].values())
        hashes = set()
        for name, version in ENGINE_VERSIONS.items():
            stats = row["engines"][name]
            data = z.read(name+".png")
            png_check(data)
            digest = sha(data)
            if (not isinstance(stats, dict) or set(stats) != {"version","geometry","clicks","renderer","seconds","before_sha256"}
                    or stats["version"] != version or type(stats["clicks"]) is not int or stats["clicks"] != 1
                    or type(stats["geometry"]) is not int or stats["geometry"] < 1
                    or not isinstance(stats["renderer"], str) or len(stats["renderer"]) > 256
                    or not stats["renderer"].isprintable() or not valid_renderer(stats["renderer"], gpu)
                    or not re.fullmatch("[0-9a-f]{64}",stats["before_sha256"]) or stats["before_sha256"] == digest
                    or row["artifacts"][name+".png"] != dict(bytes=len(data),sha256=digest) or digest in hashes):
                raise ValueError("Invalid H5 interaction evidence")
            hashes.add(digest)
            durations.append(stats["seconds"])
        if any(type(t) not in (float,int) or not math.isfinite(t) or not 0 <= t <= 600 for t in durations):
            raise ValueError("Invalid H5 stage timing")
        return row


def valid_renderer(renderer, gpu):
    if not gpu:
        return "swiftshader" in renderer.lower()
    return (re.search(r"Vulkan.*NVIDIA.*\bT4\b", renderer, re.I) is not None
            and re.search(r"swiftshader|llvmpipe|lavapipe|software", renderer, re.I) is None)


def validate_gpu(row):
    if (not isinstance(row, dict)
            or set(row) != {"gpu", "driver", "vram_mib", "sampled_peak_vram_mib",
                            "sampled_peak_utilization_percent", "samples"}
            or row["gpu"] not in ("Tesla T4", "NVIDIA T4", "NVIDIA Tesla T4")
            or not isinstance(row["driver"], str) or not re.fullmatch(r"\d{3}\.\d+(?:\.\d+)?", row["driver"])
            or any(type(row[key]) is not int for key in ("vram_mib", "sampled_peak_vram_mib",
                                                        "sampled_peak_utilization_percent", "samples"))
            or not 1 <= row["samples"] <= 400 or not 0 <= row["sampled_peak_vram_mib"] <= row["vram_mib"]
            or not 10000 <= row["vram_mib"] <= 18000 or not 0 <= row["sampled_peak_utilization_percent"] <= 100):
        raise ValueError("Invalid H5 GPU telemetry")


STAGES = ("environment", "node_install", "browser_install", "npm_install", "browser_deps", "nvidia", "build", "test")


QA_STEPS = ("launch", "load", "geometry", "renderer", "idle-frame", "click", "changed-frame", "page-errors")
ERROR_CODES = ("qa-failed", "timeout", "missing-library", "browser-exited", "network", "http-error",
               "checksum", "command-failed", "missing-tool", "integrity", "invalid-environment", "worker-error")
LIBRARIES = {
    "libnss3.so", "libnspr4.so", "libatk-1.0.so.0", "libatk-bridge-2.0.so.0", "libcups.so.2",
    "libXcomposite.so.1", "libXdamage.so.1", "libXfixes.so.3", "libXrandr.so.2", "libX11.so.6",
    "libxcb.so.1", "libxkbcommon.so.0", "libgbm.so.1", "libasound.so.2", "libdrm.so.2",
    "libdbus-1.so.3", "libpango-1.0.so.0", "libcairo.so.2", "libexpat.so.1", "libglib-2.0.so.0",
    "libXext.so.6", "libXcursor.so.1", "libXi.so.6", "libXrender.so.1", "libatspi.so.0",
    "libnssutil3.so", "libsmime3.so", "libXss.so.1", "libX11-xcb.so.1", "libvulkan.so.1",
}


def diagnostics(stage, exc, log=b""):
    # Only classify fixed literals. Paths, URLs, argv, messages and log fragments stay local.
    if isinstance(exc, HTTPError):
        code = "http-error"
    elif isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) or b"TimeoutError" in log:
        code = "timeout"
    elif isinstance(exc, URLError):
        code = "network"
    elif isinstance(exc, FileNotFoundError):
        code = "missing-tool"
    elif isinstance(exc, subprocess.CalledProcessError):
        code = "command-failed"
    elif str(exc) == "Runtime archive checksum mismatch":
        code = "checksum"
    elif stage == "environment":
        code = "invalid-environment"
    elif stage == "nvidia":
        code = getattr(exc, "code", None)
        if code not in NVIDIA_ERRORS:
            code = "nvidia-unavailable"
    else:
        code = "qa-failed" if stage in ("build", "test") else "worker-error"
    row = dict(stage=stage, code=code)
    steps = re.findall(rb"^H5_STEP (three|babylon|phaser|browser) ([a-z-]+)\r?$", log, re.M)
    if steps:
        engine, step = (field.decode("ascii") for field in steps[-1])
        if step in QA_STEPS:
            row.update(engine=engine, step=step)
    if b"error while loading shared libraries:" in log:
        row["code"] = "missing-library"
        for lib in sorted(LIBRARIES):
            if b"error while loading shared libraries: " + lib.encode() + b":" in log:
                row["library"] = lib
                break
    elif b"EINTEGRITY" in log:
        row["code"] = "integrity"
    elif b"Target page, context or browser has been closed" in log:
        row["code"] = "browser-exited"
    return row


NVIDIA_ERRORS = ("nvidia-unavailable", "driver-mismatch", "driver-package-unavailable", "icd-unavailable")


def format_failure(row, *, gpu=False):
    if not isinstance(row, dict):
        return "Invalid H5 failure receipt"
    fields = [(row.get("stage"), STAGES), (row.get("code"), (*ERROR_CODES, *NVIDIA_ERRORS)),
              (row.get("engine"), (*ENGINE_VERSIONS, "browser")), (row.get("step"), QA_STEPS),
              (row.get("library"), tuple(LIBRARIES))]
    return ("T4 H5 failure: " if gpu else "CPU H5 failure: ") + " / ".join(
        value for value, allowed in fields if value in allowed)


def log_tail(path):
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 32768))
        return stream.read(32768)


def main():
    import h5_check
    output = Path(os.environ["STUDIO_OUTPUT"]).absolute()
    stage = "environment"
    log = b""
    gpu = False
    try:
        with zipfile.ZipFile(sys.argv[0]) as src:
            gpu = "nvidia_browser.py" in src.namelist()
        if (platform.system() != "Linux" or platform.machine() != "x86_64" or os.environ.get("STUDIO_INPUT")
                or os.environ.get("STUDIO_LEASE_GPU", "cpu") != ("T4" if gpu else "cpu")):
            raise ValueError("Expected fixed Linux x86_64 job")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root/"project"
            project.mkdir()
            with zipfile.ZipFile(sys.argv[0]) as src:
                for name in FILES:
                    (project/name).write_bytes(src.read(FIXTURE+"/"+name))
            verify_lock((project/"package-lock.json").read_bytes())
            timings = {}
            stage = "node_install"
            start = time.monotonic()
            archive = root/"node.tar.xz"
            download(NODE_URL,NODE_SHA,archive)
            subprocess.run(["tar","-xJf",archive,"-C",root],check=True,timeout=90)
            archive.unlink()
            os.environ["PATH"] = str(root/f"node-{NODE}-linux-x64"/"bin")+os.pathsep+os.environ["PATH"]
            timings[stage] = time.monotonic()-start
            stage = "browser_install"
            start = time.monotonic()
            browser = root/"browser.zip"
            if gpu:
                download(NVIDIA_CHROME_URL, NVIDIA_CHROME_SHA, browser, limit=208_053_173)
            else:
                download(CHROME_URL, CHROME_SHA, browser)
            subprocess.run(["unzip","-q",browser,"-d",root],check=True,timeout=90)
            browser.unlink()
            os.environ["H5_CHROME"] = str(root/("chrome-linux64/chrome" if gpu else "chrome-headless-shell-linux64/chrome-headless-shell"))
            os.environ.pop("STUDIO_H5_NVIDIA", None)
            timings[stage] = time.monotonic()-start
            stage = "npm_install"
            start = time.monotonic()
            with (root/"npm.log").open("wb") as npm_log:
                install = subprocess.run(["npm","ci","--ignore-scripts","--no-audit","--no-fund","--registry",REGISTRY,
                            "--cache",root/"npm-cache"],cwd=project,stdout=npm_log,stderr=subprocess.STDOUT,timeout=150)
            if install.returncode:
                log = log_tail(root/"npm.log")
                install.check_returncode()
            timings[stage] = time.monotonic()-start
            stage = "browser_deps"
            start = time.monotonic()
            with (root/"browser-deps.log").open("wb") as dep_log:
                deps = subprocess.run(["node", "node_modules/playwright-core/cli.js", "install-deps", "chromium"],
                                      cwd=project, stdout=dep_log, stderr=subprocess.STDOUT, timeout=210)
            if deps.returncode:
                log = log_tail(root/"browser-deps.log")
                deps.check_returncode()
            timings[stage] = time.monotonic()-start
            gpu_info = None
            sampler = None
            if gpu:
                stage = "nvidia"
                start = time.monotonic()
                import nvidia_browser
                driver_env, gpu_info = nvidia_browser.prepare(root, "T4")
                os.environ.update(driver_env, STUDIO_H5_NVIDIA="T4")
                timings[stage] = time.monotonic()-start
                with (root/"gpu-samples.csv").open("xb") as telemetry:
                    sampler = subprocess.Popen(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu",
                         "--format=csv,noheader,nounits", "--loop-ms=500"], stdout=telemetry,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            stage = "build"
            try:
                report = h5_check.run(project,root/"evidence",90 if gpu else 150)
            finally:
                if sampler is not None:
                    sampler.terminate()
                    try:
                        sampler.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        sampler.kill()
                        sampler.wait(timeout=3)
            if not report["ok"]:
                stage = list(report["stages"])[-1]
                log = log_tail(root/"evidence"/(stage+".log"))
                if report.get("error"):
                    raise TimeoutError("H5 QA budget elapsed")
                raise ValueError("Fixed H5 QA failed")
            for name in ("build","test"):
                timings[name] = report["stages"][name]["seconds"]
            stage = "test"
            results = project/"results"
            row = json.loads((results/"report.json").read_bytes())
            row.update(platform="linux-x64",lock_sha256=LOCK_SHA,timings=timings)
            if gpu:
                pairs = re.findall(r"(?m)^(\d+),\s*(\d+)$", (root/"gpu-samples.csv").read_text())
                if not pairs:
                    raise ValueError("Missing GPU telemetry")
                memory, utilization = zip(*[(int(mem), int(util)) for mem,util in pairs])
                row["gpu"] = dict(gpu_info, samples=len(pairs), sampled_peak_vram_mib=max(memory),
                                  sampled_peak_utilization_percent=max(utilization))
            receipt = root/"receipt.zip"
            with zipfile.ZipFile(receipt,"x",zipfile.ZIP_DEFLATED) as z:
                z.writestr("report.json",json.dumps(row))
                for name in ENGINE_VERSIONS:
                    z.write(results/(name+".png"),name+".png")
            validate(receipt, gpu=gpu)
            with output.open("xb") as dest:
                dest.write(receipt.read_bytes())
    except Exception as exc:
        if output.exists():
            raise
        with zipfile.ZipFile(output,"x") as z:
            z.writestr("failure.json",json.dumps(diagnostics(stage, exc, log)))


if __name__ == "__main__":
    main()
