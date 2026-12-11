"""Fixed Linux T4 Vulkan Mobile render of the historical Cloud Beacon project."""

from contextlib import ExitStack, contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import select
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib

from godot_receipt import EDITOR_BYTES, EDITOR_SHA, VERSION, require, sha

RECIPE = "t4-godot-vulkan"
DRIVER = "580.82.07"
GLX = f"libGLX_nvidia.so.{DRIVER}"
T4_NAMES = {"Tesla T4", "NVIDIA T4", "NVIDIA Tesla T4"}
INPUT_SHA256 = "43a76595a7dc73916b80a69d1b2fb750c761464b9f1b587a2390b64353c98ba6"
INPUT_BYTES = 359380
INPUT_FILES = {
    "Stage.tscn": 1455,
    "beacon.glb": 284568,
    "beacon.glb.import": 1133,
    "beacon_beacon_albedo.png": 68406,
    "beacon_beacon_albedo.png.import": 1030,
    "capture.gd": 1367,
    "capture.gd.uid": 20,
    "project.godot": 513,
}
ARTIFACT_LIMITS = {"front.png": 2 << 20, "turn.png": 2 << 20, "godot.log": 256 << 10}
RESULT_LIMITS = {"receipt.json": 8192, **ARTIFACT_LIMITS}
GPU_SAMPLES = "gpu-samples.csv"
GPU_SAMPLE_LIMIT = 16 << 10
GPU_INTERVAL_MS = 200
GPU_SAMPLE_ERRORS = {"sampler_start_failed", "sampler_ended_early", "sampler_cleanup_failed",
                     "no_samples", "invalid_samples"}
ARCHIVE_LIMIT = sum(RESULT_LIMITS.values()) + GPU_SAMPLE_LIMIT + 16384
FAILURE_LIMIT = 4096
WIDTH, HEIGHT = 800, 600
# Keep the remaining lease time for staging, collection and teardown.
WORKER_SECONDS = 270
STAGE_SECONDS = {"input": 2, "hardware": 8, "graphics": 80, "editor": 110,
                 "import": 32, "xvfb": 8, "render": 42}
AV_ERRORS = (OSError, ValueError, RuntimeError, EOFError, struct.error, zipfile.BadZipFile, zlib.error)


def bundle(dest: Path):
    scripts = Path(__file__).resolve().parent
    with zipfile.ZipFile(dest, "x") as archive:
        for member, source in (
            ("__main__.py", "t4_godot_vulkan.py"),
            ("cpu_godot.py", "cpu_godot.py"),
            ("godot_fixture.py", "godot_fixture.py"),
            ("godot_receipt.py", "godot_receipt.py"),
            ("nvidia_browser.py", "nvidia_browser.py"),
        ):
            info = zipfile.ZipInfo(member)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, (scripts / source).read_bytes())


def _read_regular(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit, "invalid file type or size")
        data = stream.read(limit + 1)
        require(len(data) == info.st_size, "file size changed during read")
        return data


def _members(archive, limits):
    members = archive.infolist()
    require(len(members) == len(limits) and set(archive.namelist()) == set(limits),
            "unexpected ZIP members")
    for info in members:
        kind = stat.S_IFMT(info.external_attr >> 16) if info.create_system == 3 else 0
        require(info.orig_filename == info.filename and kind in (0, stat.S_IFREG)
                and not info.is_dir() and not (info.external_attr & 0x10)
                and not (info.flag_bits & 1) and info.compress_type == zipfile.ZIP_STORED
                and 0 < info.file_size == info.compress_size <= limits[info.filename],
                "invalid ZIP member")
    return {info.filename: archive.read(info) for info in members}


def _input(path):
    content = _read_regular(path, INPUT_BYTES)
    require(len(content) == INPUT_BYTES and sha(content) == INPUT_SHA256, "unexpected Beacon input ZIP digest")
    with zipfile.ZipFile(BytesIO(content)) as archive:
        data = _members(archive, INPUT_FILES)
    require({name: len(value) for name, value in data.items()} == INPUT_FILES, "unexpected Beacon input sizes")
    return data


def input_ok(path: Path) -> bool:
    try:
        _input(path)
    except AV_ERRORS:
        return False
    return True


def _json_object(data):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON field")
        return obj

    obj = json.loads(data, object_pairs_hook=unique)
    require(isinstance(obj, dict), "expected JSON object")
    return obj


def _paeth(left, up, corner):
    estimate = left + up - corner
    a, b, c = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
    if a <= b and a <= c:
        return left
    return up if b <= c else corner


def _scanline(row, previous, channels, filt):
    if filt == 0:
        return row
    if filt == 1:
        for i in range(channels, len(row)):
            row[i] = (row[i] + row[i - channels]) & 255
    elif filt == 2:
        for i, up in enumerate(previous):
            row[i] = (row[i] + up) & 255
    else:
        for i, up in enumerate(previous):
            left = row[i - channels] if i >= channels else 0
            if filt == 3:
                predictor = (left + up) // 2
            else:
                corner = previous[i - channels] if i >= channels else 0
                predictor = _paeth(left, up, corner)
            row[i] = (row[i] + predictor) & 255
    return row


def _png_pixels(data):
    """Decode Godot's non-interlaced RGB8/RGBA8 output into comparable RGBA pixels."""
    require(data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 45, "invalid PNG signature")
    pos, channels = 8, 0
    payload = bytearray()
    saw_idat = after_idat = ended = False
    while pos + 12 <= len(data):
        count, chunk = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + count
        require(end + 4 <= len(data), "truncated PNG chunk")
        body = data[pos + 8:end]
        crc, = struct.unpack_from(">I", data, end)
        require(zlib.crc32(chunk + body) == crc, "PNG chunk checksum mismatch")
        if pos == 8:
            require(chunk == b"IHDR" and count == 13, "missing PNG header")
            width, height, depth, color, compression, filt, interlace = struct.unpack(">IIBBBBB", body)
            require((width, height, depth, compression, filt, interlace) == (WIDTH, HEIGHT, 8, 0, 0, 0)
                    and color in (2, 6), "expected 800x600 RGB8/RGBA8 PNG")
            channels = 3 if color == 2 else 4
        elif chunk == b"IDAT":
            require(not after_idat, "nonconsecutive PNG image chunks")
            saw_idat = True
            payload.extend(body)
        elif chunk == b"IEND":
            require(count == 0 and end + 4 == len(data), "invalid PNG end")
            ended = True
            break
        else:
            require(re.fullmatch(rb"[A-Za-z]{4}", chunk) and chunk[0] & 32 and chunk != b"tRNS",
                    "unsupported PNG chunk")
            after_idat = saw_idat
        pos = end + 4
    require(ended and payload, "incomplete PNG")
    stride = WIDTH * channels
    expected = HEIGHT * (stride + 1)
    inflater = zlib.decompressobj()
    raw = inflater.decompress(payload, expected + 1)
    require(len(raw) == expected and inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail,
            "invalid PNG image data length or stream")
    pixels = bytearray(WIDTH * HEIGHT * channels)
    previous = bytearray(stride)
    for y in range(HEIGHT):
        start = y * (stride + 1)
        filt = raw[start]
        require(filt <= 4, "invalid PNG scanline filter")
        previous = _scanline(bytearray(raw[start + 1:start + 1 + stride]), previous, channels, filt)
        pixels[y * stride:(y + 1) * stride] = previous
    require(pixels != pixels[:channels] * (WIDTH * HEIGHT), "blank Beacon frame")
    if channels == 4:
        return pixels
    rgba = bytearray(b"\xff" * (WIDTH * HEIGHT * 4))
    for ch in range(3):
        rgba[ch::4] = pixels[ch::3]
    return rgba


def _godot_log(data, adapters):
    lines = data.decode("utf-8").splitlines()
    require(not any(re.match(r"\s*(?:SCRIPT )?ERROR:", line) for line in lines), "Godot reported an error")
    version = [i for i, line in enumerate(lines) if line.startswith("Godot Engine v")]
    devices = [(i, line) for i, line in enumerate(lines) if "Using Device #" in line]
    ready = [(i, line) for i, line in enumerate(lines) if line.startswith("BEACON_READY")]
    captured = [i for i, line in enumerate(lines) if line == "BEACON_CAPTURED"]
    require(len(version) == len(devices) == len(ready) == len(captured) == 1,
            "expected one Godot run with one selected device and both Beacon markers")
    device_index, device_line = devices[0]
    ready_index, ready_line = ready[0]
    require(version[0] < device_index < ready_index < captured[0], "unexpected Beacon marker order")
    require(lines[version[0]].startswith(f"Godot Engine v{VERSION} - "), "unexpected Godot editor version")
    device = re.fullmatch(r"Vulkan (1\.\d+\.\d+) - Forward Mobile - Using Device #(\d+): NVIDIA - (.+)", device_line)
    require(device is not None and device[3] in adapters, "Godot did not select the required NVIDIA Vulkan Mobile device")
    require(ready_line.startswith("BEACON_READY "), "invalid BEACON_READY marker")
    scene = _json_object(ready_line[len("BEACON_READY "):])
    expected = {"adapter": device[3], "driver": "vulkan", "platform": "Linux", "renderer": "mobile",
                "meshes": 1, "surfaces": 5, "triangles": 2792}
    require(scene == expected and all(type(scene[key]) is int for key in ("meshes", "surfaces", "triangles")),
            "unexpected Beacon scene or renderer metrics")
    return {"vulkan_version": device[1], "device_index": int(device[2]), **scene}


def _artifacts(data):
    return {name: {"bytes": len(value), "sha256": sha(value)} for name, value in data.items()}


def _safe_text(value, limit):
    value = re.sub(r"https?://\S+", "[URL removed]", str(value))
    value = " ".join(re.sub(r"[^ -~\n\t]", " ", value).split())
    return value[:limit]


def _summarize_gpu_samples(raw, hardware):
    rows = [re.fullmatch(rb"([0-9]{1,3}), *([A-Za-z0-9 ]{1,30}), *([0-9]{1,6}), *(N/A|\[N/A\]|[0-9]{1,3})", line)
            for line in raw.splitlines()]
    require(0 < len(rows) <= 240 and all(rows), "invalid render-window NVML samples")
    require(len({row[1] for row in rows}) == 1
            and all(row[2].decode().strip() == hardware["gpu"] for row in rows), "ambiguous sampled GPU")
    memory = [int(row[3]) for row in rows]
    utilization = [int(row[4]) for row in rows if row[4].isdigit()]
    require(max(memory) <= hardware["vram_mib"] and max(utilization, default=0) <= 100,
            "render-window NVML sample out of bounds")
    return {"status": "sampled", "interval_ms": GPU_INTERVAL_MS, "samples": len(rows),
            "sampled_peak_vram_mib": max(memory), "utilization_samples": len(utilization),
            "sampled_peak_utilization_percent": max(utilization, default=None)}


def _check_gpu_sampling(receipt, data, hardware):
    if "gpu_sampling" not in receipt:  # Preview.31 ZIPs have no render-window telemetry.
        require(GPU_SAMPLES not in data, "unexpected legacy GPU sample member")
        return
    summary = receipt["gpu_sampling"]
    require(type(summary) is dict, "invalid GPU sampling summary")
    if GPU_SAMPLES in data:
        expected = _summarize_gpu_samples(data[GPU_SAMPLES], hardware)
    else:
        reason = summary.get("reason")
        require(type(reason) is str and reason in GPU_SAMPLE_ERRORS, "unknown GPU sampling failure reason")
        expected = {"status": "unavailable", "reason": reason, "interval_ms": GPU_INTERVAL_MS}
    require(summary == expected and all(type(summary[key]) is type(value) for key, value in expected.items()),
            "GPU sampling summary differs from its evidence")


def _receipt(path):
    with zipfile.ZipFile(BytesIO(_read_regular(path, ARCHIVE_LIMIT))) as archive:
        if archive.namelist() == ["failure.json"]:
            failure = _json_object(_members(archive, {"failure.json": FAILURE_LIMIT})["failure.json"])
            raise ValueError("T4 Godot worker failed: " + _safe_text(failure.get("error", "unknown failure"), 1000))
        limits = RESULT_LIMITS | ({GPU_SAMPLES: GPU_SAMPLE_LIMIT} if GPU_SAMPLES in archive.namelist() else {})
        data = _members(archive, limits)
    receipt = _json_object(data.pop("receipt.json"))
    require(set(receipt) - {"gpu_sampling"} == {"fixture", "platform", "input_sha256", "editor_sha256", "editor_bytes",
                                               "editor_cache_hit", "hardware", "timings_ms", "render", "artifacts"}
            and receipt["fixture"] == RECIPE and receipt["platform"] == "Linux/x86_64"
            and receipt["input_sha256"] == INPUT_SHA256 and receipt["editor_sha256"] == EDITOR_SHA
            and type(receipt["editor_bytes"]) is int and receipt["editor_bytes"] == EDITOR_BYTES
            and type(receipt["editor_cache_hit"]) is bool,
            "unexpected worker, input or editor provenance")
    hardware = receipt["hardware"]
    require(isinstance(hardware, dict) and set(hardware) == {"gpu", "driver", "vram_mib", "icd", "graphics_source"}
            and hardware["gpu"] in T4_NAMES and hardware["driver"] == DRIVER
            and type(hardware["vram_mib"]) is int and hardware["vram_mib"] > 0
            and hardware["icd"] == GLX and hardware["graphics_source"] in ("system", "private"),
            "unexpected NVIDIA hardware or GLX driver")
    _check_gpu_sampling(receipt, data, hardware)
    timings = receipt["timings_ms"]
    require(isinstance(timings, dict) and set(timings) == {*STAGE_SECONDS, "total"}
            and all(type(value) is int and value >= 0 for value in timings.values())
            and all(timings[name] <= seconds * 1000 for name, seconds in STAGE_SECONDS.items())
            and sum(timings[name] for name in STAGE_SECONDS) - len(STAGE_SECONDS) <= timings["total"]
            <= WORKER_SECONDS * 1000, "unexpected worker timings")
    artifacts = _artifacts(data)
    require(receipt["artifacts"] == artifacts
            and all(type(entry["bytes"]) is int for entry in receipt["artifacts"].values()),
            "artifact digest mismatch")
    render = _godot_log(data["godot.log"], T4_NAMES)
    require(receipt["render"] == render
            and all(type(receipt["render"][key]) is int for key in ("device_index", "meshes", "surfaces", "triangles")),
            "receipt differs from the Godot render log")
    require(_png_pixels(data["front.png"]) != _png_pixels(data["turn.png"]),
            "front.png and turn.png have identical decoded pixels")
    return {"artifacts": artifacts, "receipt": receipt}


def validate(path: Path) -> dict:
    try:
        return _receipt(path)
    except (KeyError, TypeError, RecursionError, *AV_ERRORS) as exc:
        raise ValueError(_safe_text(exc, 1200)) from exc


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("stage deadline reached")
    return seconds


def _stop(proc, *, graceful=False):
    if graceful and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        else:
            return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=2)


def _logged(args, work, env, log, deadline, *, graphics=False):
    from godot_fixture import child_limits

    with log.open("xb") as stream, subprocess.Popen(
        args, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
        start_new_session=True, preexec_fn=child_limits if graphics else None,
    ) as proc:
        try:
            require(proc.wait(timeout=_remaining(deadline)) == 0, f"{Path(args[0]).name} exited {proc.returncode}")
        except subprocess.TimeoutExpired:
            raise TimeoutError(f"{Path(args[0]).name} exceeded its stage deadline") from None
        finally:
            _stop(proc)


def _sampled_render(args, work, env, log, deadline, hardware):
    sample_file = work / GPU_SAMPLES
    failure = None
    with sample_file.open("xb") as stream:
        try:
            sampler = subprocess.Popen(
                ["nvidia-smi", "--query-gpu=index,name,memory.used,utilization.gpu",
                 "--format=csv,noheader,nounits", f"--loop-ms={GPU_INTERVAL_MS}"],
                env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            sampler = None
            failure = "sampler_start_failed"
        try:
            _logged(args, work, env, log, deadline, graphics=True)
        finally:
            if sampler is not None:
                if sampler.poll() is not None:
                    failure = "sampler_ended_early"
                try:
                    _stop(sampler, graceful=True)
                except (OSError, subprocess.TimeoutExpired):
                    failure = "sampler_cleanup_failed"
    if failure is None:
        try:
            if sample_file.stat().st_size == 0:
                failure = "no_samples"
            else:
                raw = _read_regular(sample_file, GPU_SAMPLE_LIMIT)
                return _summarize_gpu_samples(raw, hardware), raw
        except (OSError, ValueError):
            failure = "invalid_samples"
    return {"status": "unavailable", "reason": failure, "interval_ms": GPU_INTERVAL_MS}, None


def _apt_plan(data):
    install = set()
    for action, package in re.findall(r"(?m)^(Inst|Conf|Remv|Purg)\s+(\S+)", data):
        name = package.removesuffix(":amd64")
        allowed = re.fullmatch(
            r"(?:xvfb|xserver-common|xauth|x11-common|x11-xkb-utils|xkb-data|xfonts-[a-z0-9-]+|lib[a-z0-9.+-]+)",
            name,
        )
        require(action in ("Inst", "Conf") and allowed
                and not re.search(r"nvidia|cuda|dkms|mesa-dri|vulkan-driver", name),
                f"Xvfb apt transaction includes unexpected package action {action} {package}")
        if action == "Inst":
            install.add(name)
    require("xvfb" in install, "signed distro apt metadata does not provide an Xvfb install plan")


def _xvfb_binary(work, env, deadline):
    installed = shutil.which("Xvfb", path=env["PATH"])
    if installed:
        return installed
    apt = shutil.which("apt-get", path=env["PATH"])
    require(apt and os.geteuid() == 0, "Xvfb is missing and the worker cannot use root distro apt")
    release = {}
    for line in Path("/etc/os-release").read_text().splitlines():
        key, _, value = line.partition("=")
        release[key] = value.strip("\"'")
    suite = release.get("VERSION_CODENAME")
    keyring = Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")
    require(release.get("ID") == "ubuntu" and suite in ("jammy", "noble") and keyring.is_file(),
            "Xvfb distro fallback requires the signed Ubuntu jammy or noble archive")
    base = f"deb [arch=amd64 signed-by={keyring}]"
    sources = work / "xvfb-ubuntu.list"
    sources.write_text(f"{base} https://archive.ubuntu.com/ubuntu {suite} main universe\n"
                       f"{base} https://archive.ubuntu.com/ubuntu {suite}-updates main universe\n"
                       f"{base} https://security.ubuntu.com/ubuntu {suite}-security main universe\n")
    apt_env = env | {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"}
    common = [apt, "-o", f"Dir::Etc::sourcelist={sources}", "-o", "Dir::Etc::sourceparts=-",
              "-o", "Acquire::AllowInsecureRepositories=false", "-o", "APT::Get::AllowUnauthenticated=false",
              "-o", "Acquire::AllowDowngradeToInsecureRepositories=false",
              "-o", "Acquire::Retries=0", "-o", "Acquire::https::Timeout=6", "-o", "Acquire::Languages=none",
              "-o", "Acquire::IndexTargets::deb::DEP-11::DefaultEnabled=false",
              "-o", "DPkg::Lock::Timeout=0"]
    install = ["--no-install-recommends", "--no-remove", "-y", "install", "xvfb"]
    end = min(deadline, time.monotonic() + 60)

    def command(label, options, limit):
        log = work / (label + ".log")
        try:
            _logged(options, work, apt_env, log, min(limit, end))
        except (OSError, RuntimeError, ValueError) as exc:
            raise RuntimeError(f"{label}: {_safe_text(exc, 120)} | {_log_tail(log)}") from None
        return log

    def fetch(label, apt_cmd, limit):
        plan = command(label + "-plan", apt_cmd + ["--simulate"] + install, limit)
        _apt_plan(_read_regular(plan, 128 << 10).decode("utf-8"))
        command(label + "-fetch", apt_cmd + ["--download-only"] + install, limit)

    try:
        fetch("xvfb-cached", common, time.monotonic() + 11)
    except (RuntimeError, ValueError, OSError) as cached:
        try:
            command("xvfb-update", common + ["-o", "APT::Update::Error-Mode=any",
                                             "-o", "APT::Get::List-Cleanup=false", "update"],
                    min(end - 14, time.monotonic() + 26))
            fetch("xvfb-refreshed", common, min(end - 8, time.monotonic() + 13))
        except (RuntimeError, ValueError, OSError) as refreshed:
            raise RuntimeError(f"Xvfb package unavailable after one refresh: {_safe_text(refreshed, 700)} "
                               f"| cache: {_safe_text(cached, 220)}") from None
    command("xvfb-install", common + ["--no-download"] + install, min(end, time.monotonic() + 15))
    installed = shutil.which("Xvfb", path=env["PATH"])
    require(installed, "distro apt finished but Xvfb is still absent from the worker PATH")
    return installed


def _graphics(work, env, deadline):
    from nvidia_browser import LIB_DIRS, _extract_packages, _run

    def usable(paths, within=None):
        paths = tuple(dict.fromkeys(path.resolve() for path in paths if path.is_dir()))
        for directory in paths:
            library = (directory / GLX).resolve()
            if (library.name != GLX or not library.is_file()
                    or (within is not None and not library.is_relative_to(within))):
                continue
            settings = {"LD_LIBRARY_PATH": os.pathsep.join(map(str, (library.parent, *paths)))}
            try:
                deps = _run(["ldd", str(library)], deadline, limit=3, env=env | settings)
            except RuntimeError:
                continue
            if "not found" not in deps.stdout:
                return library, settings
        return None

    source = "system"
    selected = usable(LIB_DIRS)
    if selected is None:
        source = "private"
        private = _extract_packages(DRIVER, work, deadline).resolve()
        selected = usable((private, *LIB_DIRS), within=private)
    require(selected is not None, f"no usable {GLX}; check NVIDIA userspace dependencies")
    library, settings = selected
    icd = work / "nvidia-glx.json"
    icd.write_text(json.dumps({"file_format_version": "1.0.0", "ICD": {
        "library_path": str(library), "api_version": "1.3.0",
    }}))
    return settings | {"VK_DRIVER_FILES": str(icd), "VK_ICD_FILENAMES": str(icd),
                       "VK_LOADER_LAYERS_DISABLE": "~implicit~"}, source


def _write_xauth(path, display, cookie):
    # A wildcard family lets Xlib use the cookie for the dynamically numbered local socket.
    fields = (b"", display, b"MIT-MAGIC-COOKIE-1", cookie)
    path.write_bytes(b"\xff\xff" + b"".join(struct.pack(">H", len(value)) + value for value in fields))
    path.chmod(0o600)


@contextmanager
def _display(xvfb, work, env, log, deadline):
    from godot_fixture import child_limits

    auth = work / "Xauthority"
    cookie = os.urandom(16)
    _write_xauth(auth, b"", cookie)
    with log.open("xb") as stream:
        reader, writer = os.pipe()
        try:
            try:
                proc = subprocess.Popen(
                    [xvfb, "-displayfd", str(writer), "-screen", "0", "1024x768x24",
                     "-nolisten", "tcp", "-noreset", "-auth", str(auth)],
                    cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                    pass_fds=(writer,), start_new_session=True, preexec_fn=child_limits,
                )
            finally:
                os.close(writer)
            try:
                number = b""
                while not number.endswith(b"\n") and len(number) < 8:
                    require(select.select([reader], [], [], _remaining(deadline))[0],
                            "Xvfb did not announce a display before timeout")
                    chunk = os.read(reader, 8 - len(number))
                    require(chunk, "Xvfb exited before opening its X11 display")
                    number += chunk
                require(re.fullmatch(rb"[0-9]{1,5}\n", number) and proc.poll() is None,
                        "Xvfb did not start a usable private X11 display")
                _write_xauth(auth, number[:-1], cookie)
                yield {"DISPLAY": ":" + number.decode().strip(), "XAUTHORITY": str(auth)}
            finally:
                _stop(proc, graceful=True)
        finally:
            os.close(reader)


_EDITOR_SETUP = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cpu_godot import URL, cached_release
from godot_fixture import install_editor
from godot_receipt import EDITOR_BYTES, EDITOR_SHA
cache, work = map(Path, sys.argv[2:])
cache.mkdir(mode=0o700, parents=True, exist_ok=True)
archive, hit = cached_release(cache, URL, EDITOR_BYTES, EDITOR_SHA)
install_editor(archive, work)
print(json.dumps({"cache_hit": hit}))
"""


def _elapsed(start):
    return round((time.monotonic() - start) * 1000)


def _log_tail(path):
    if path is None:
        return ""
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 1800))
            return _safe_text(stream.read(1800).decode("utf-8", errors="replace"), 650)
    except OSError:
        return ""


def _run(source, output, work):
    from godot_fixture import BINARY
    from nvidia_browser import _hardware

    start = time.monotonic()
    deadline = start + WORKER_SECONDS
    timings = {}
    phase, log = "input", None

    @contextmanager
    def stage(name, diagnostic=None):
        nonlocal phase, log
        phase, log = name, diagnostic
        began = time.monotonic()
        limit = min(deadline, began + STAGE_SECONDS[name])
        yield limit
        _remaining(limit)
        timings[name] = _elapsed(began)

    try:
        with stage("input"):
            require(platform.system() == "Linux" and platform.machine() == "x86_64"
                    and os.environ.get("STUDIO_LEASE_GPU") == "T4", "expected a Linux x86_64 T4 lease")
            project, captures, runtime = work / "project", work / "captures", work / "runtime"
            for directory in (project, captures, runtime):
                directory.mkdir(mode=0o700)
            for name, contents in _input(source).items():
                if name == "project.godot":
                    contents = contents.replace(
                        b'[editor_plugins]\nenabled=PackedStringArray("res://addons/cloud_edit/plugin.cfg")\n\n',
                        b"", 1,
                    )
                (project / name).write_bytes(contents)
        env = {"HOME": str(work), "PATH": "/usr/local/nvidia/bin:/usr/local/bin:/usr/bin:/bin",
               "LANG": "C.UTF-8", "XDG_RUNTIME_DIR": str(runtime), "GODOT_SILENCE_ROOT_WARNING": "1"}
        with stage("hardware"):
            hardware = _hardware("T4")
            require(hardware["driver"] == DRIVER, f"T4 driver {hardware['driver']} does not match required {DRIVER}")
        with stage("graphics") as end:
            xvfb = _xvfb_binary(work, env, end)
            graphics, graphics_source = _graphics(work, env, end)
            hardware.update(icd=GLX, graphics_source=graphics_source)
        editor_log = work / "editor.log"
        with stage("editor", editor_log) as end:
            cache = Path.home() / ".cache/ai-game-studio/godot"
            _logged([sys.executable, "-I", "-B", "-c", _EDITOR_SETUP,
                     str(Path(__file__).resolve().parent), str(cache), str(work)], work, env, editor_log, end)
            editor_cache_hit = _json_object(_read_regular(editor_log, 8192))["cache_hit"]
        editor = str(work / BINARY)
        import_log = work / "import.log"
        with stage("import", import_log) as end:
            _logged([editor, "--headless", "--path", str(project), "--import"],
                    work, env, import_log, end, graphics=True)
            require(not re.search(rb"(?m)^\s*(?:SCRIPT )?ERROR:", _read_regular(import_log, 256 << 10)),
                    "Godot reported an import error")
        xvfb_log = work / "xvfb.log"
        render_log = work / "godot.log"
        # Own the Xvfb process only for the single render invocation.
        with _render_display(work, env, xvfb, xvfb_log, stage) as display:
            with stage("render", render_log) as end:
                gpu_sampling, samples = _sampled_render(
                    [editor, "--path", str(project), "--display-driver", "x11",
                     "--rendering-driver", "vulkan", "--rendering-method", "mobile", "--audio-driver", "Dummy",
                     "--resolution", "800x600", "--verbose", "--quit-after", "500"],
                    work, env | graphics | display | {"BEACON_CAPTURE": str(captures)},
                    render_log, end, hardware)
        phase, log = "validate", render_log
        data = {name: _read_regular(render_log if name == "godot.log" else captures / name, limit)
                for name, limit in ARTIFACT_LIMITS.items()}
        if samples is not None:
            data[GPU_SAMPLES] = samples
        timings["total"] = _elapsed(start)
        receipt = {"fixture": RECIPE, "platform": "Linux/x86_64", "input_sha256": INPUT_SHA256,
                   "editor_sha256": EDITOR_SHA, "editor_bytes": EDITOR_BYTES, "editor_cache_hit": editor_cache_hit,
                   "hardware": hardware, "gpu_sampling": gpu_sampling,
                   "timings_ms": timings, "render": _godot_log(data["godot.log"], T4_NAMES),
                   "artifacts": _artifacts(data)}
        result = work / "result.zip"
        with zipfile.ZipFile(result, "x") as archive:
            archive.writestr("receipt.json", json.dumps(receipt))
            for name, value in data.items():
                archive.writestr(name, value)
        validate(result)
        _remaining(deadline)
        os.link(result, output)
    except Exception as exc:
        messages = [_safe_text(exc, 350)]
        if exc.__cause__ is not None and phase != "validate":
            messages.append(_safe_text(exc.__cause__, 250))
        tail = _log_tail(log)
        if tail:
            messages.append(tail)
        raise RuntimeError(f"{phase}: " + " | ".join(part for part in messages if part)) from exc


@contextmanager
def _render_display(work, env, xvfb, log, stage):
    with ExitStack() as stack:
        with stage("xvfb", log) as end:
            display = stack.enter_context(_display(xvfb, work, env, log, end))
        yield display


def main():
    output = Path(os.environ["STUDIO_OUTPUT"]).absolute()
    require(not os.path.lexists(output), "result path already exists")
    with tempfile.TemporaryDirectory(prefix=".studio-godot-vulkan-", dir=output.parent) as directory:
        work = Path(directory)
        try:
            _run(Path(os.environ["STUDIO_INPUT"]), output, work)
        except Exception as exc:
            failed = work / "failure.zip"
            reason = _safe_text(exc, 1150) or type(exc).__name__
            with zipfile.ZipFile(failed, "x") as archive:
                archive.writestr("failure.json", json.dumps({"fixture": RECIPE, "error": reason}))
            os.link(failed, output)


if __name__ == "__main__":
    def _terminate(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _terminate)
    main()
