"""Render the current frame and active camera of a packed .blend on the requested GPU."""
import hashlib
import json
import os
import platform
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from urllib.request import urlopen

RELEASE = "blender-4.3.2-linux-x64"
ARCHIVE_URL = f"https://download.blender.org/release/Blender4.3/{RELEASE}.tar.xz"
ARCHIVE_SHA256 = "4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6"
DEFAULT_DRIVE_VAULT = "AI Game Lab · P0-P1 Pilot/tool-cache"


def _mounted_archive(mount=Path("/content/drive")):
    if not os.path.ismount(mount):
        raise FileNotFoundError("Official Drive mount is unavailable")
    my_drive = (mount / "MyDrive").resolve(strict=True)
    directory = os.environ.get("STUDIO_BLENDER_DRIVE_VAULT", DEFAULT_DRIVE_VAULT)
    relative = PurePosixPath(directory)
    if (not relative.parts or relative.is_absolute() or ".." in relative.parts or relative.as_posix() != directory
            or any(c in directory for c in "\\:") or not all(c.isprintable() for c in directory)
            or len(directory) > 1024):
        raise ValueError("Invalid Blender Drive vault directory")
    vault = (my_drive / relative).resolve(strict=True)
    blob = (vault / "blobs" / ARCHIVE_SHA256[:2] / ARCHIVE_SHA256).resolve(strict=True)
    if (not my_drive.is_relative_to(mount.resolve(strict=True)) or not vault.is_relative_to(my_drive)
            or not blob.is_relative_to(vault) or not blob.is_file()):
        raise ValueError("Invalid mounted Blender archive")
    return blob


def _cache_root():
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    if not base.is_absolute() or ".." in base.parts:
        raise ValueError("Expected an absolute user cache directory")
    root = base / "ai-game-studio-blender"
    uid = os.getuid()
    for directory in (*reversed(root.parents), root):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            directory.mkdir(mode=0o700, exist_ok=True)
            info = directory.lstat()
        sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, uid)
                or (info.st_mode & 0o022 and not sticky)):
            raise ValueError("Unsafe Blender cache directory")
    if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Blender cache must be owner-private")
    return root


def _tree_digest(tree):
    """Seal executable, libraries, resources and relative links as one installation."""
    if not stat.S_ISDIR(tree.lstat().st_mode):
        raise ValueError("Invalid Blender distribution directory")
    binary = tree / "blender"
    if not stat.S_ISREG(binary.lstat().st_mode) or not os.access(binary, os.X_OK):
        raise ValueError("Missing executable in Blender distribution")
    digest = hashlib.sha256()
    pending = [tree]
    while pending:
        directory = pending.pop()
        for path in sorted(directory.iterdir()):
            mode = path.lstat().st_mode
            content = ""
            if stat.S_ISDIR(mode):
                pending.append(path)
            elif stat.S_ISLNK(mode):
                content = os.readlink(path)
                if os.path.isabs(content) or not path.resolve().is_relative_to(tree):
                    raise ValueError("Unexpected external Blender distribution link")
            elif stat.S_ISREG(mode):
                file_digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1 << 20), b""):
                        file_digest.update(block)
                content = file_digest.hexdigest()
            else:
                raise ValueError("Unexpected Blender distribution entry")
            digest.update(json.dumps([str(path.relative_to(tree)), mode, content]).encode() + b"\n")
    return digest.hexdigest()


def _valid_install(install):
    try:
        if not stat.S_ISDIR(install.lstat().st_mode):
            return False
        seal = install / "tree.sha256"
        if not stat.S_ISREG(seal.lstat().st_mode):
            return False
        with seal.open("rb") as stream:
            expected = stream.read(65)
        return len(expected) == 64 and _tree_digest(install / RELEASE).encode() == expected
    except (OSError, ValueError, RuntimeError):
        return False


def _discard(path):
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)


def blender_binary(work, provenance=None):
    """Return the configured executable or a verified per-user Linux cache path."""
    configured = os.environ.get("STUDIO_BLENDER")
    if configured:
        if provenance is not None:
            provenance["source"] = "configured"
        return Path(configured).resolve(strict=True)
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "amd64"):
        raise RuntimeError("Automatic Blender 4.3.2 installation requires Linux x86_64")
    import fcntl

    root = _cache_root()
    install = root / ARCHIVE_SHA256
    binary = install / RELEASE / "blender"
    lock = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stage = root / ".staging"
        _discard(stage)  # A killed installer releases its flock but can leave partial files.
        if _valid_install(install):
            print("Blender runtime source: local installation cache", flush=True)
            if provenance is not None:
                provenance["source"] = "cache"
            return binary
        stage.mkdir(mode=0o700)
        try:
            started = time.monotonic()
            archive = stage / "release.tar.xz"
            digest = hashlib.sha256()
            use_drive = os.environ.get("STUDIO_REQUIRE_DRIVE") == "1"
            source = _mounted_archive().open("rb") if use_drive else urlopen(ARCHIVE_URL, timeout=60)
            with source, archive.open("xb") as out:
                for block in iter(lambda: source.read(1 << 20), b""):
                    digest.update(block)
                    out.write(block)
            if digest.hexdigest() != ARCHIVE_SHA256:
                raise ValueError("Official Blender 4.3.2 archive SHA-256 mismatch")
            subprocess.run(["tar", "-xJf", str(archive), "-C", str(stage)], check=True)
            archive.unlink()
            (stage / "tree.sha256").write_text(_tree_digest(stage / RELEASE), encoding="ascii")
            _discard(install)
            stage.rename(install)
            origin = "mounted Drive" if use_drive else "official download"
            if provenance is not None:
                provenance.update(source="drive" if use_drive else "publisher", archive_sha256=ARCHIVE_SHA256)
            print(f"Blender runtime source: {origin}; prepared in {time.monotonic()-started:.3f} s", flush=True)
        finally:
            _discard(stage)
        return binary
    finally:
        os.close(lock)


RENDER = """
import bpy, os
from pathlib import Path

status = Path(os.environ['STUDIO_CYCLES_STATUS'])
status.write_text('open_scene/invalid_scene')
scene = bpy.context.scene
if scene.camera is None:
    raise ValueError("Scene needs an active camera")
backend = os.environ.get("STUDIO_CYCLES_BACKEND", scene.get("studio_cycles_backend", "CUDA"))
if backend not in ("CUDA", "OPTIX"):
    raise ValueError("Expected CUDA or OPTIX")
prefs = bpy.context.preferences.addons["cycles"].preferences
status.write_text('select_device/backend_initialization_failed')
prefs.compute_device_type = backend
prefs.refresh_devices()
hardware = os.environ.get("STUDIO_LEASE_GPU", "L4")
if hardware not in ("L4", "T4"):
    raise RuntimeError("Unsupported Cycles GPU")
for dev in prefs.devices:
    dev.use = dev.type == backend and hardware in dev.name.split()
if not any(dev.use for dev in prefs.devices):
    status.write_text('select_device/no_matching_device')
    raise RuntimeError(f"No matching Cycles {hardware} device")
scene.render.engine = "CYCLES"
scene.cycles.device = "GPU"
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = os.environ["STUDIO_FRAME"]
status.write_text('render/blender_exit_nonzero')
bpy.ops.render.render(write_still=True)
"""

DEVICE_RECEIPT = """
import json
Path(os.environ['STUDIO_CYCLES_RECEIPT']).write_text(json.dumps({
    'version': bpy.app.version_string, 'engine': scene.render.engine,
    'device': scene.cycles.device, 'backend': prefs.compute_device_type,
    'devices': [d.name for d in prefs.devices if d.use],
}))
"""


def sample_memory(stop, metrics):
    while not stop.is_set():
        try:
            raw = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                text=True, timeout=3, stderr=subprocess.DEVNULL)
            used = int(raw.strip())  # Multiple GPUs would make this reading ambiguous.
            if used < 0:
                return
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        metrics["samples"] += 1
        metrics["peak_device_used_mib"] = max(used, metrics["peak_device_used_mib"] or 0)
        stop.wait(1)


def main():
    stage, reason = "prepare_input", "runtime_error"
    try:
        src = Path(os.environ["STUDIO_INPUT"]).resolve(strict=True)
        dest = Path(os.environ["STUDIO_OUTPUT"]).absolute()
        with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
            work = Path(folder)
            frame = work / "frame.png"
            status = work / "cycles-status"
            device = work / "cycles.json"
            telemetry = os.getenv("STUDIO_BLENDER_RECEIPT")
            provenance = {} if telemetry else None
            stage = "install_blender"
            started = time.monotonic()
            binary = blender_binary(work, provenance)
            prepare_seconds = time.monotonic() - started
            stage, reason = "open_scene", "blender_exit_nonzero"
            memory = {"samples": 0, "peak_device_used_mib": None}
            stop = threading.Event()
            sampler = threading.Thread(target=sample_memory, args=(stop, memory)) if telemetry else None
            started = time.monotonic()
            if sampler:
                sampler.start()
            try:
                subprocess.run([str(binary), "--background", "--factory-startup",
                                "--disable-autoexec", str(src), "--python-exit-code", "1",
                                "--python-expr", RENDER + (DEVICE_RECEIPT if telemetry else "")], check=True,
                               env=dict(os.environ, STUDIO_FRAME=str(frame), STUDIO_CYCLES_STATUS=str(status),
                                        STUDIO_CYCLES_RECEIPT=str(device)))
            except subprocess.CalledProcessError:
                try:
                    with status.open() as stream:
                        marker = stream.read(80)
                except (OSError, UnicodeError):
                    marker = ""
                if marker in ("open_scene/invalid_scene", "select_device/backend_initialization_failed",
                              "select_device/no_matching_device", "render/blender_exit_nonzero"):
                    stage, reason = marker.split("/")
                raise
            finally:
                render_seconds = time.monotonic() - started
                if sampler:
                    stop.set()
                    sampler.join()
            stage, reason = "validate_frame", "invalid_frame"
            with frame.open("rb") as stream:
                if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise ValueError("Blender did not produce PNG")
            if telemetry:
                digest = hashlib.sha256()
                with frame.open("rb") as stream:
                    for block in iter(lambda: stream.read(1 << 20), b""):
                        digest.update(block)
                report = {"runtime": provenance, "cycles": json.loads(device.read_bytes()),
                          "prepare_seconds": prepare_seconds, "render_seconds": render_seconds,
                          "memory": memory, "frame_sha256": digest.hexdigest()}
                with Path(telemetry).open("x", encoding="utf-8") as stream:
                    json.dump(report, stream, allow_nan=False)
            frame.replace(dest)
    except Exception as exc:
        if stage == "install_blender":
            if isinstance(exc, ValueError) and str(exc).startswith("Official Blender"):
                reason = "archive_integrity"
            elif isinstance(exc, FileNotFoundError) and os.environ.get("STUDIO_REQUIRE_DRIVE") == "1":
                reason = "archive_unavailable"
        report = os.environ.get("STUDIO_FAILURE_RECEIPT")
        if report:
            try:
                Path(report).write_text(json.dumps(dict(worker="blender-cycles", stage=stage, reason=reason)))
            except OSError:
                pass
        raise


if __name__ == "__main__":
    main()
