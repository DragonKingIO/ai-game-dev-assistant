"""Prepare private NVIDIA Vulkan and EGL configuration for headless Chromium."""

from __future__ import annotations

import csv
import gzip
import hashlib
from itertools import chain
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zlib


CUDA_REPO = "https://developer.download.nvidia.com/compute/cuda/repos"
UBUNTU_RELEASES = {"22.04": "ubuntu2204", "24.04": "ubuntu2404"}
LIB_DIRS = (
    Path("/usr/lib64-nvidia"),
    Path("/usr/local/nvidia/lib64"),
    Path("/usr/lib/x86_64-linux-gnu/nvidia/current"),
    Path("/usr/lib/x86_64-linux-gnu"),
)
SYS_VERSION = Path("/sys/module/nvidia/version")
PROC_VERSION = Path("/proc/driver/nvidia/version")
DRIVER_VERSION = r"[0-9]{3}\.[0-9]+(?:\.[0-9]+)?"


class NvidiaBrowserError(RuntimeError):
    """Stable failure code with diagnostics in the chained exception."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail
        if detail and hasattr(self, "add_note"):
            self.add_note(detail)

# Run in a fresh process: ld.so reads LD_LIBRARY_PATH at process startup, and a
# failed native driver initialization must not take down the acceptance worker.
VULKAN_PROBE = r"""
import ctypes as c
import json
from pathlib import Path
import re
import sys

library, manifest, target = sys.argv[1:]
handle, u32 = c.c_void_p, c.c_uint32

def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn

def check(result, name):
    if result != 0:
        raise SystemExit(f'{name} failed with VkResult {result}')

vendor = c.CDLL(library)
lookup = bind(vendor, 'vk_icdGetInstanceProcAddr', handle, handle, c.c_char_p)
address = lookup(None, b'vkEnumerateInstanceVersion')
if not address:
    raise SystemExit('NVIDIA EGL ICD has no Vulkan instance version entry point')
version = u32()
query = c.CFUNCTYPE(c.c_int, c.POINTER(u32))(address)
check(query(c.byref(version)), 'NVIDIA vkEnumerateInstanceVersion')
v = version.value
api = f'{(v >> 22) & 127}.{(v >> 12) & 1023}.{v & 4095}'
Path(manifest).write_text(json.dumps({'file_format_version': '1.0.0', 'ICD': {
    'library_path': library, 'api_version': api}}), encoding='utf-8')

class InstanceCreateInfo(c.Structure):
    _fields_ = [('sType', u32), ('pNext', handle), ('flags', u32),
                ('pApplicationInfo', handle), ('enabledLayerCount', u32),
                ('ppEnabledLayerNames', handle), ('enabledExtensionCount', u32),
                ('ppEnabledExtensionNames', handle)]

class DeviceProperties(c.Structure):
    # VkPhysicalDeviceProperties has this fixed prefix. Reserve aligned storage
    # for the unused UUID, limits and sparse-properties fields of the core ABI.
    _fields_ = [('apiVersion', u32), ('driverVersion', u32), ('vendorID', u32),
                ('deviceID', u32), ('deviceType', u32), ('deviceName', c.c_char * 256),
                ('unused', c.c_uint64 * 128)]

loader = c.CDLL('libvulkan.so.1')
create = bind(loader, 'vkCreateInstance', c.c_int, c.POINTER(InstanceCreateInfo),
              handle, c.POINTER(handle))
destroy = bind(loader, 'vkDestroyInstance', None, handle, handle)
enumerate_devices = bind(loader, 'vkEnumeratePhysicalDevices', c.c_int, handle,
                         c.POINTER(u32), c.POINTER(handle))
properties = bind(loader, 'vkGetPhysicalDeviceProperties', None, handle,
                  c.POINTER(DeviceProperties))
instance = handle()
info = InstanceCreateInfo(sType=1)  # VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO
check(create(c.byref(info), None, c.byref(instance)), 'vkCreateInstance')
try:
    count = u32()
    check(enumerate_devices(instance, c.byref(count), None), 'vkEnumeratePhysicalDevices')
    devices = (handle * count.value)()
    check(enumerate_devices(instance, c.byref(count), devices), 'vkEnumeratePhysicalDevices')
    names = []
    for device in devices[:count.value]:
        props = DeviceProperties()
        properties(device, c.byref(props))
        name = props.deviceName.decode(errors='replace')
        if props.vendorID != 0x10DE or props.deviceType != 2:  # DISCRETE_GPU
            raise SystemExit(f'Unexpected Vulkan device: {name} (vendor {props.vendorID:#x})')
        names.append(name)
    if not any(re.fullmatch(r'(?:(?:NVIDIA|Tesla) )*' + target, name, re.I) for name in names):
        raise SystemExit(f'NVIDIA {target} missing from Vulkan devices: {names}')
finally:
    destroy(instance, None)
"""


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise RuntimeError("NVIDIA graphics preparation deadline exceeded")
    return seconds


def _run(args, deadline, *, limit, env=None, allowed=(0,)):
    timeout = min(limit, _remaining(deadline))
    with subprocess.Popen(
        args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise RuntimeError(f"{args[0]} timed out") from None
        if proc.returncode not in allowed:
            detail = (stderr.strip() or stdout.strip())[-1500:]
            cause = subprocess.CalledProcessError(proc.returncode, args, stdout, stderr)
            raise RuntimeError(f"{args[0]} exited {proc.returncode}: {detail}") from cause
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def _hardware(target):
    try:
        report = _run([
            "nvidia-smi", "--query-gpu=name,driver_version,memory.total",
            "--format=csv,noheader,nounits",
        ], time.monotonic() + 8, limit=8)
    except (OSError, RuntimeError) as exc:
        code = "driver-mismatch" if "Driver/library version mismatch" in str(exc) else "nvidia-unavailable"
        raise NvidiaBrowserError(code) from exc
    names = {"Tesla T4", "NVIDIA T4", "NVIDIA Tesla T4"} if target == "T4" else {"NVIDIA L4"}
    for row in csv.reader(report.stdout.splitlines(), skipinitialspace=True):
        if len(row) != 3:
            continue
        name, driver, vram = (field.strip() for field in row)
        if name in names:
            break
    else:
        raise NvidiaBrowserError("nvidia-unavailable") from RuntimeError(
            f"nvidia-smi did not report an NVIDIA {target}: {report.stdout.strip()}")

    if not re.fullmatch(DRIVER_VERSION, driver) or not re.fullmatch(r"[0-9]{1,8}", vram) or int(vram) <= 0:
        raise NvidiaBrowserError("nvidia-unavailable") from RuntimeError(
            f"Invalid nvidia-smi driver or VRAM for {name}: {driver!r}, {vram!r}")
    for path, pattern in (
        (SYS_VERSION, rf"({DRIVER_VERSION})$"),
        (PROC_VERSION, rf"^NVRM version:[^\n]*?\s({DRIVER_VERSION})(?=\s|$)"),
    ):
        try:
            value = path.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, PermissionError):
            # A container can expose working NVML without mounting these files.
            continue
        except (OSError, UnicodeError) as exc:
            raise NvidiaBrowserError("nvidia-unavailable") from exc
        match = re.match(pattern, value)
        if not match:
            raise NvidiaBrowserError("nvidia-unavailable") from RuntimeError(
                f"Cannot determine the loaded NVIDIA version from {path}")
        if match[1] != driver:
            raise NvidiaBrowserError("driver-mismatch") from RuntimeError(
                f"NVIDIA kernel/NVML mismatch: {path} reports {match[1]}, nvidia-smi reports {driver}")
    return {"gpu": name, "driver": driver, "vram_mib": int(vram)}


def _probe(library, paths, work, target, deadline):
    vulkan = work / "nvidia-vulkan.json"
    egl = work / "nvidia-egl.json"
    overrides = {
        "LD_LIBRARY_PATH": os.pathsep.join(map(str, dict.fromkeys((library.parent, *paths)))),
        "VK_DRIVER_FILES": str(vulkan),
        "VK_ICD_FILENAMES": str(vulkan),
        "__EGL_VENDOR_LIBRARY_FILENAMES": str(egl),
        "XDG_RUNTIME_DIR": str(work / "runtime"),
        "XDG_CACHE_HOME": str(work / "cache"),
    }
    egl.write_text(json.dumps({"file_format_version": "1.0.0", "ICD": {
        "library_path": str(library),
    }}), encoding="utf-8")
    env = {**os.environ, **overrides, "DISPLAY": "", "WAYLAND_DISPLAY": ""}
    _run([sys.executable, "-I", "-B", "-c", VULKAN_PROBE, str(library), str(vulkan), target],
         deadline, limit=12, env=env)
    return overrides


def _fetch(url, destination, max_size, deadline, *, limit):
    _run([
        "curl", "--disable", "--proto", "=https", "--fail", "--silent", "--show-error",
        "--connect-timeout", "8", "--max-filesize", str(max_size),
        "--output", str(destination), url,
    ], deadline, limit=limit)


def _package_rows(index, driver, deadline):
    branch = driver.split(".")[0]
    names = {f"libnvidia-{kind}-{branch}" for kind in ("gl", "eglcore", "gpucomp")}
    rows = {}
    fields = {}
    with gzip.open(index, "rt", encoding="utf-8") as stream:
        previous = None
        for line in chain(stream, ("\n",)):
            _remaining(deadline)
            if line.strip():
                if not line[0].isspace() and ": " in line:
                    key, value = line.rstrip("\n").split(": ", 1)
                    fields[key] = value
                    previous = key
                elif line[0].isspace() and previous == "Depends":
                    fields[previous] += " " + line.strip()
                continue
            name, version = fields.get("Package"), fields.get("Version", "")
            if (name in names and fields.get("Architecture") == "amd64"
                    and re.fullmatch(re.escape(driver) + r"-[A-Za-z0-9.+~]+", version)):
                rows[name, version] = fields
            fields = {}
            previous = None
    return rows


def _package_set(rows, driver, repo, deadline):
    branch = driver.split(".")[0]
    gl, eglcore, gpucomp = (f"libnvidia-{kind}-{branch}" for kind in ("gl", "eglcore", "gpucomp"))
    versions = [version for name, version in rows if name == gl]
    if not versions:
        raise RuntimeError(f"{repo} has no amd64 {gl} for the exact NVIDIA driver {driver}")
    version = versions[0]
    for candidate in versions[1:]:
        # Debian revisions differ within a driver release. Keep related
        # packages on a single revision and use Debian's version ordering.
        comparison = _run(["dpkg", "--compare-versions", candidate, "gt", version],
                          deadline, limit=3, allowed=(0, 1))
        if comparison.returncode == 0:
            version = candidate
    graphics = rows[gl, version]
    packages = [graphics]
    # CUDA repo places EGL core in libnvidia-gl on 580.82.07. Include
    # separate graphics support packages when the repo publishes them.
    dependencies = re.split(r"[\s,|()]", graphics.get("Depends", ""))
    for name in (eglcore, gpucomp):
        package = rows.get((name, version))
        if package:
            packages.append(package)
        elif name in dependencies:
            raise RuntimeError(f"{repo} is missing required {name} {version}")

    records = []
    for package in packages:
        filename = f"{package['Package']}_{version}_amd64.deb"
        digest = package.get("SHA256", "")
        size = package.get("Size", "")
        if (package.get("Filename") not in (filename, f"./{filename}")
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not re.fullmatch(r"[0-9]{1,9}", size)
                or not 0 < int(size) <= (400 << 20)):
            raise RuntimeError(f"Invalid NVIDIA repository record for {filename}")
        records.append((filename, int(size), digest))
    return records


def _extract_packages(driver, work, deadline):
    os_release = Path("/etc/os-release")
    if not os_release.is_file():
        os_release = Path("/usr/lib/os-release")
    distro = dict(line.split("=", 1) for line in os_release.read_text(encoding="utf-8").splitlines()
                  if line.startswith(("ID=", "VERSION_ID=")))
    distro = {key: value.strip('"\'') for key, value in distro.items()}
    release = UBUNTU_RELEASES.get(distro.get("VERSION_ID")) if distro.get("ID") == "ubuntu" else None
    if not release:
        raise RuntimeError("Exact NVIDIA package fallback supports Ubuntu 22.04 and 24.04 x86_64")
    repo = f"{CUDA_REPO}/{release}/x86_64"
    extracted = work / "graphics"
    extracted.mkdir()
    with tempfile.TemporaryDirectory(prefix="packages-", dir=work) as downloads:
        downloads = Path(downloads)
        index = downloads / "Packages.gz"
        _fetch(f"{repo}/Packages.gz", index, 16 << 20, deadline, limit=20)
        rows = _package_rows(index, driver, deadline)
        for filename, size, digest in _package_set(rows, driver, repo, deadline):
            archive = downloads / filename
            _fetch(f"{repo}/{filename}", archive, size, deadline, limit=120)
            if archive.stat().st_size != size:
                raise RuntimeError(f"Size mismatch for {filename}")
            checksum = hashlib.sha256()
            with archive.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1 << 20), b""):
                    _remaining(deadline)
                    checksum.update(chunk)
            if checksum.hexdigest() != digest:
                raise RuntimeError(f"SHA-256 mismatch for {filename}")
            _run(["dpkg-deb", "--extract", str(archive), str(extracted)], deadline, limit=45)
            archive.unlink()
    return extracted / "usr/lib/x86_64-linux-gnu"


def prepare(root: Path, target: str) -> tuple[dict[str, str], dict[str, str | int]]:
    """Return subprocess environment overrides and the NVML hardware receipt.

    ``root`` is a caller-owned working directory. Keep the private directory
    created beneath it alive until Chromium exits. The caller launches headless
    Chromium with ANGLE Vulkan and software rasterization disabled, and checks
    the actual WebGL renderer for acceptance.
    """
    if target not in ("T4", "L4"):
        raise ValueError("NVIDIA browser target must be T4 or L4")
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "amd64"):
        raise NvidiaBrowserError("nvidia-unavailable") from RuntimeError(
            "NVIDIA browser preparation requires Linux x86_64")
    hardware = _hardware(target)
    driver = hardware["driver"]
    filename = f"libEGL_nvidia.so.{driver}"
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="nvidia-browser-", dir=root))
    try:
        (work / "runtime").mkdir(mode=0o700)
        (work / "cache").mkdir(mode=0o700)
        inherited = [Path(path) for path in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)]
        paths = tuple(dict.fromkeys(path.resolve() for path in (
            *LIB_DIRS, *inherited, root, root / "lib", root / "lib/usr/lib/x86_64-linux-gnu",
        ) if path.is_absolute() and path.is_dir()))
        errors = []
        tried = set()
        local_deadline = time.monotonic() + 24
        for path in paths:
            library = (path / filename).resolve()
            if library in tried or library.name != filename or not library.is_file():
                continue
            tried.add(library)
            try:
                return _probe(library, paths, work, target, local_deadline), hardware
            except (OSError, RuntimeError) as exc:
                errors.append(f"{library}: {exc}")

        deadline = time.monotonic() + 120
        try:
            private_lib = _extract_packages(driver, work, deadline)
        except (OSError, EOFError, RuntimeError, UnicodeError, zlib.error) as exc:
            installed = "; ".join(errors) if errors else "no usable exact-version EGL library found"
            raise NvidiaBrowserError("driver-package-unavailable", f"NVIDIA {target} driver {driver}. "
                                     f"Installed: {installed}") from exc
        try:
            library = (private_lib / filename).resolve()
            if library.name != filename or not library.is_relative_to(private_lib) or not library.is_file():
                raise RuntimeError(f"Private graphics packages lack {filename}")
            return _probe(library, paths, work, target, deadline), hardware
        except (OSError, RuntimeError) as exc:
            installed = "; ".join(errors) if errors else "no usable exact-version EGL library found"
            raise NvidiaBrowserError("icd-unavailable", f"NVIDIA {target} driver {driver}. "
                                     f"Installed: {installed}") from exc
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
