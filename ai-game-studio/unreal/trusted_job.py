"""Single-script UE 5.8.4 job. Inputs, VM prerequisites and examples: references/unreal.md."""
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import zipfile
import zlib

ENGINE_SHA = "cdff1e0c02010eb4fcf9c38d293cfd0f1afda09272256c146d73db52f570f607"
ENGINE_BYTES = 39819212076
GIB = 1 << 30
PINNED = {}  # fd -> (SHA-256, st_dev, st_ino) verified by root before the privilege drop
ACTIONS = {"restore", "render", "compile", "package", "mcp"}
PROJECT_FIELDS = {"engine_archive", "project_archive", "project_sha256", "snapshot", "uproject"}
EXTRA = {"restore": set(), "compile": {"target", "incremental_source"}, "package": {"map", "target"},
         "render": {"map", "camera", "width", "height", "verify_mcp"}, "mcp": {"tool", "arguments"}}
MAP = re.compile(r"/Game/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\Z")
UBT_ACTION = re.compile(r"\s*\[\d+/\d+\]\s+(Compile|Link|WriteMetadata)(?:\s+\[[^\]]+\])?\s+(.+)")


def relative(name):
    if not isinstance(name, str) or not name or "\\" in name or "\0" in name:
        raise ValueError("Expected a relative POSIX path")
    path = PurePosixPath(name)
    if path.is_absolute() or any(p in {"", ".", ".."} for p in name.split("/")):
        raise ValueError("Unsafe relative path")
    return path


def object_json(stream):
    data = stream.read((1 << 20) + 1)
    if len(data) > 1 << 20:
        raise ValueError("job.json exceeds 1 MiB")
    cfg = json.loads(data)
    if not isinstance(cfg, dict):
        raise ValueError("Expected a JSON object")
    return cfg


def read_job(src):
    src.seek(0)
    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z:
            if z.namelist().count("job.json") != 1:
                raise ValueError("ZIP needs exactly one job.json")
            with z.open("job.json") as f:
                cfg = object_json(f)
    else:
        src.seek(0)
        cfg = object_json(src)
    action = cfg.get("action")
    if action not in ACTIONS:
        raise ValueError("Unknown UE action")
    allowed = {"action"} | EXTRA[action]
    if action != "mcp":
        allowed |= PROJECT_FIELDS
    if cfg.keys() - allowed:
        raise ValueError("Unknown job fields")
    for key in ("uproject", "project_archive", "engine_archive"):
        if key in cfg:
            relative(cfg[key])
    if action != "mcp" and not str(cfg.get("uproject", "")).endswith(".uproject"):
        raise ValueError("Set uproject relative to the project payload")
    if ("project_archive" in cfg) != ("project_sha256" in cfg):
        raise ValueError("Mounted project archives require project_sha256")
    for key in ("project_sha256", "snapshot"):
        if key in cfg and not re.fullmatch("[a-f0-9]{64}", cfg[key]):
            raise ValueError("Expected lowercase SHA-256")
    if "snapshot" in cfg and "project_archive" in cfg:
        raise ValueError("Choose one project source")
    if action in {"render", "package"} and not MAP.fullmatch(cfg.get("map", "")):
        raise ValueError("Set map to a /Game/... asset name")
    if "target" in cfg and not re.fullmatch("[A-Za-z][A-Za-z0-9_]*", cfg["target"]):
        raise ValueError("Invalid UBT target")
    if "incremental_source" in cfg:
        source = relative(cfg["incremental_source"])
        if len(source.parts) < 2 or source.parts[0] != "Source" or source.suffix != ".cpp":
            raise ValueError("Expected a project-relative C++ source under Source/")
    for k in ("width", "height"):
        if k in cfg and (type(cfg[k]) is not int or not 64 <= cfg[k] <= 4096):
            raise ValueError("Resolution must be 64..4096 per axis")
    if "camera" in cfg and not isinstance(cfg["camera"], str):
        raise ValueError("Expected a camera actor label")
    if "verify_mcp" in cfg and type(cfg["verify_mcp"]) is not bool:
        raise ValueError("Expected a boolean verify_mcp")
    if action == "mcp":
        if cfg.get("tool", "list_toolsets") not in {"list_toolsets", "describe_toolset", "call_tool"}:
            raise ValueError("Unknown official MCP tool")
        if not isinstance(cfg.get("arguments", {}), dict):
            raise ValueError("Expected tool arguments object")
    return cfg


def digest(stream):
    stream.seek(0)
    h = hashlib.sha256()
    while chunk := stream.read(4 << 20):
        h.update(chunk)
    stream.seek(0)
    return h.hexdigest()


def file_sha(path):
    with path.open("rb") as src:
        return digest(src)


def unpack(src, dest, bundle=False):
    """Only regular files/directories in a fresh staging directory. Never follow archive links."""
    seen = set()
    total = 0
    limit = min(64 * GIB, shutil.disk_usage(dest).free - (64 << 20))

    def member(name, size, isdir):
        nonlocal total
        path = relative(name.rstrip("/"))
        if bundle:
            if path == PurePosixPath("job.json") or (isdir and str(path) == "project"):
                return None
            if path.parts[0] != "project" or len(path.parts) < 2:
                raise ValueError("Bundle files belong under project/")
            path = PurePosixPath(*path.parts[1:])
        if path in seen:
            raise ValueError("Duplicate project member")
        seen.add(path)
        total += size
        if total > limit or len(seen) > 500000:
            raise ValueError("Project exceeds staging limits")
        target = dest / path
        if isdir:
            target.mkdir(exist_ok=True, parents=True)
            return None
        target.parent.mkdir(exist_ok=True, parents=True)
        return target

    src.seek(0)
    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as archive:
            for item in archive.infolist():
                mode = item.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise ValueError("Unsupported ZIP member type")
                target = member(item.filename, item.file_size, item.is_dir())
                if target:
                    with archive.open(item) as inp, target.open("xb") as out:
                        shutil.copyfileobj(inp, out, 1 << 20)
                    target.chmod(0o700 if mode & 0o111 else 0o600)
    else:
        src.seek(0)
        with tarfile.open(fileobj=src, mode="r|*") as archive:
            for item in archive:
                if not (item.isfile() or item.isdir()):
                    raise ValueError("Unsupported tar member type")
                target = member(item.name, item.size, item.isdir())
                if target:
                    with archive.extractfile(item) as inp, target.open("xb") as out:
                        shutil.copyfileobj(inp, out, 1 << 20)
                    target.chmod(0o700 if item.mode & 0o111 else 0o600)


def inventory(root):
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Unexpected snapshot symlink")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = file_sha(path)
    return result


def fingerprint(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def restore_project(cfg, src, archive, state, work):
    project = work / "project"
    if "snapshot" in cfg:
        base = state / "snapshots" / cfg["snapshot"]
        shutil.copytree(base, project, symlinks=True)
    else:
        project.mkdir()
        if archive:
            if digest(archive) != cfg["project_sha256"]:
                raise ValueError("Project archive checksum mismatch")
            unpack(archive, project)
        else:
            if not zipfile.is_zipfile(src):
                raise ValueError("Supply project/ in the ZIP, a mounted archive, or snapshot")
            unpack(src, project, bundle=True)
    files = inventory(project)
    key = fingerprint(files)
    if "snapshot" in cfg and key != cfg["snapshot"]:
        raise ValueError("Snapshot content mismatch")
    if "manifest.json" in files:
        manifest = json.loads((project / "manifest.json").read_bytes())
        if manifest.get("engine_zip_sha256") != ENGINE_SHA or manifest.get("files") != {
                n: h for n, h in files.items() if n != "manifest.json"}:
            raise ValueError("Checkpoint manifest mismatch")
    descriptor = project / relative(cfg["uproject"])
    if not descriptor.is_file():
        raise ValueError("Project descriptor missing")
    json.loads(descriptor.read_text(encoding="utf-8-sig"))
    if cfg["action"] == "restore" and "snapshot" not in cfg:
        dest = state / "snapshots" / key
        dest.parent.mkdir(exist_ok=True)
        if dest.exists():
            if fingerprint(inventory(dest)) != key:
                raise ValueError("Existing snapshot damaged")
        else:
            project.rename(dest)
    return descriptor, {"snapshot": key, "files": len(files)}


def engine_root(source, state, work, preset):
    root = state / "engine" if source or not preset else Path(preset)
    marker = root / ".studio-engine-sha256"
    if source:
        if root.exists():
            if not marker.is_file() or marker.read_text() != ENGINE_SHA:
                raise ValueError("Unverified engine cache")
        else:
            if os.fstat(source.fileno()).st_size != ENGINE_BYTES:
                raise ValueError("Expected official Linux UE 5.8.4 archive")
            # Root pins a verified local copy before fork: Drive FUSE checks the caller
            # uid on every read, so the dropped worker cannot use inherited Drive handles.
            st = os.fstat(source.fileno())
            pinned = PINNED.get(source.fileno()) == (ENGINE_SHA, st.st_dev, st.st_ino)
            local_zip = Path(source.name) if pinned else work / 'official.zip'
            if shutil.disk_usage(state).free < (0 if pinned else ENGINE_BYTES) + unpacked(source) + 6 * GIB:
                raise ValueError('Insufficient local disk for engine staging')
            if not pinned:
                source.seek(0)
                checksum = hashlib.sha256()
                with local_zip.open('xb') as out:
                    while chunk := source.read(8 << 20):
                        checksum.update(chunk)
                        out.write(chunk)
                if checksum.hexdigest() != ENGINE_SHA:
                    raise ValueError('Official engine SHA-256 mismatch')
            staging = work / "engine"
            staging.mkdir()
            proc = subprocess.run(["unzip", "-qo", str(local_zip), "-x", "*.sym", "*.debug",
                                   "-d", str(staging)], timeout=3600)
            if proc.returncode not in (0, 1):
                raise RuntimeError("Engine extraction failed")
            if not pinned:
                local_zip.unlink()
            verify_engine(staging)
            (staging / marker.name).write_text(ENGINE_SHA)
            staging.rename(root)
    if not preset and not source and (not marker.is_file() or marker.read_text() != ENGINE_SHA):
        raise ValueError("Supply engine_archive or provision STUDIO_UE_ENGINE")
    verify_engine(root)
    return root


def verify_engine(root):
    ver = json.loads((root / "Engine/Build/Build.version").read_text())
    if tuple(ver.get(k) for k in ("MajorVersion", "MinorVersion", "PatchVersion")) != (5, 8, 4):
        raise ValueError("Expected UE 5.8.4")
    if not os.access(root / "Engine/Binaries/Linux/UnrealEditor", os.X_OK):
        raise ValueError("UnrealEditor unavailable")


_STUDIO_PROBE_B64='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'
# ISOLATED T4 CONTROL + VALIDATION ADAPTER; no Google credentials, Drive operations, or lifted quotas.
def _ue_receipt(log,proof=None):
    import re
    if proof is None:raise ValueError('no independently measured graphics evidence')
    if not (proof.get('smoke_passed') is True and proof.get('graphics_queue_created') is True and proof.get('vk_vendor')=='0x10de'
            and proof.get('booked_model')=='T4' and proof.get('vk_name') in ('Tesla T4','NVIDIA T4','NVIDIA Tesla T4')
            and proof.get('identity')=='matched_nvidia_smi_and_vulkan_PCI_BDF_vendor_device_UUID'
            and re.fullmatch(r'0x[0-9a-f]{4}',str(proof.get('vk_device',''))) and re.fullmatch(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]',str(proof.get('pci_bdf','')))
            and all(re.fullmatch(r'[0-9a-f]{64}',str(proof.get(k,''))) for k in ('uuid_sha256','linux_boot_sha256'))
            and re.fullmatch(r'[0-9a-f]{32}',str(proof.get('attempt_id','')))):raise ValueError('incomplete independent T4 provenance')
    choices=re.findall(r'LogVulkanRHI:\s*Creating Vulkan Device using VkPhysicalDevice[^\r\n]*\r?\n[^\r\n]*?LogVulkanRHI:\s*Display:\s*-\s*DeviceName:\s*([^\r\n]+)',log)
    if not choices or any(n.strip()!=proof['vk_name'] for n in choices) or re.search(r'(?:LogRHI|LogVulkanRHI):[^\n]*(?:Using (?:NullRHI|Null RHI)|Selected (?:device|GPU):[^\n]*(?:llvmpipe|lavapipe|swiftshader))',log,re.I):raise ValueError('actual UE RHI did not select the physically verified GPU')
    return proof['vk_name']
def _ue_guard(min_available):
    import os,re,shutil
    from pathlib import Path
    r=int(re.search(r'^MemAvailable:\s+(\d+) kB$',Path('/proc/meminfo').read_text(),re.M)[1])*1024
    c=Path('/sys/fs/cgroup');m=c/'memory.max';u=c/'memory.current'
    if m.is_file() and u.is_file():
        v=m.read_text().strip()
        if v!='max':r=min(r,max(0,int(v)-int(u.read_text().strip())))
    if r<min_available*(1<<30):raise RuntimeError('insufficient live RAM headroom; isolated stage stopped')
    return r
def _ue_one_process():
    import os
    allowed=sorted(os.sched_getaffinity(0))
    if not allowed:raise RuntimeError('cannot verify available CPU set')
    os.sched_setaffinity(0,set(allowed[:min(2,len(allowed))]))
def _ue_probe():
    import subprocess,sys,os,json,hashlib,base64,zlib,re
    from pathlib import Path
    attempt=os.getenv('STUDIO_UE_EVIDENCE_ATTEMPT','')
    if not re.fullmatch('[0-9a-f]{32}',attempt):raise ValueError('no bound guest lease for fresh GPU verification')
    env={k:os.environ[k] for k in ('PATH','LANG','LD_LIBRARY_PATH','VK_DRIVER_FILES','VK_ICD_FILENAMES','NVIDIA_VISIBLE_DEVICES','NVIDIA_DRIVER_CAPABILITIES','CUDA_VISIBLE_DEVICES') if k in os.environ}
    src=zlib.decompress(base64.b64decode(_STUDIO_PROBE_B64));ret=subprocess.run([sys.executable,'-I','-B','-c',src.decode()],env=env,capture_output=True,text=True,timeout=15,check=True)
    p=json.loads(ret.stdout);p.update(attempt_id=attempt,probe_sha256=hashlib.sha256(src).hexdigest(),linux_boot_sha256=hashlib.sha256(Path('/proc/sys/kernel/random/boot_id').read_bytes()).hexdigest())
    if not p.get('smoke_passed'):raise ValueError('T4 preflight failed on this specific VM')
    return p

def graphics_env(env, work):
    if env.get("VK_DRIVER_FILES") or env.get("VK_ICD_FILENAMES"):
        return
    # Stock Colab exposes a vendor library but may omit its ICD manifest.
    directory = Path("/usr/lib64-nvidia")
    if directory.exists():
        driver = subprocess.check_output(["nvidia-smi", "--query-gpu=driver_version",
                                          "--format=csv,noheader"], text=True, timeout=15).splitlines()[0].strip()
        library = directory / ("libEGL_nvidia.so." + driver)
        if not library.is_file():
            raise ValueError("NVIDIA userspace and driver do not match")
        icd = work / "nvidia.json"
        icd.write_text(json.dumps({"file_format_version": "1.0.0", "ICD": {
            "library_path": str(library), "api_version": "1.3.0"}}))
        env.update(VK_DRIVER_FILES=str(icd), VK_ICD_FILENAMES=str(icd))


def run(args, env, cwd, log, timeout, ready=None):
    """Own exactly this command group. Clean up children on success, timeout or failure."""
    with log.open("ab") as output:
        proc = subprocess.Popen(list(map(str, args)), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                _ue_guard(1.5)
                if ready and ready():
                    return
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{Path(args[0]).name} timed out")
                time.sleep(.5)
            if proc.returncode or (ready and not ready()):
                raise RuntimeError(f"{Path(args[0]).name} failed (exit {proc.returncode})")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def valid_png(path, width, height):
    if not path.is_file():
        return False
    with path.open("rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            return False
        pixels = False
        for n in range(100000):
            header = f.read(8)
            if len(header) != 8:
                return False
            size, typ = struct.unpack(">I4s", header)
            if size > 128 << 20:
                return False
            data, check = f.read(size), f.read(4)
            if len(check) != 4 or zlib.crc32(typ + data) != int.from_bytes(check, "big"):
                return False
            if n == 0 and (typ != b"IHDR" or data[:8] != struct.pack(">II", width, height)):
                return False
            pixels |= typ == b"IDAT" and size > 0
            if typ == b"IEND":
                return pixels and size == 0 and not f.read(1)
    return False


# Executed by the editor's PythonScriptPlugin during startup of the disposable project.
CAPTURE = """
import time, unreal
from pathlib import Path
_started = time.monotonic()
def _studio_capture(dt):
    if time.monotonic() - _started < 5:
        return
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    if not world or world.get_path_name().split('.')[0] != MAP:
        return
    unreal.unregister_slate_post_tick_callback(_studio_handle)
    try:
        camera = None
        if LABEL:
            cameras = [a for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
                       if isinstance(a, unreal.CameraActor) and a.get_actor_label() == LABEL]
            if len(cameras) != 1:
                raise ValueError("Camera label must match exactly one camera actor")
            camera = cameras[0]
        unreal.AutomationLibrary.take_high_res_screenshot(W, H, DEST, camera=camera)
    except Exception as exc:
        Path(ERR).write_text(str(exc))
_studio_handle = unreal.register_slate_post_tick_callback(_studio_capture)
"""


def render(cfg, root, project, env, work, log):
    width, height = cfg.get("width", 1920), cfg.get("height", 1080)
    frame, err = work / "frame.png", work / "capture.error"
    hook = project.parent / "Content/Python/init_unreal.py"
    hook.parent.mkdir(parents=True, exist_ok=True)
    vals = dict(MAP=cfg["map"], LABEL=cfg.get("camera"), W=width, H=height, DEST=str(frame), ERR=str(err))
    # Run in an independent globals dict so project hooks cannot accidentally shadow the callback.
    with hook.open("a", encoding="utf8") as f:
        f.write(f"\nexec({CAPTURE!r}, {vals!r})\n")
    mcp = None
    frame_seconds = None
    verify_mcp = cfg.get("verify_mcp", False)

    def ready():
        nonlocal mcp, frame_seconds
        if err.exists():
            raise RuntimeError(err.read_text()[:300])
        if not valid_png(frame, width, height):
            return False
        if frame_seconds is None:
            frame_seconds = time.monotonic() - started
        if verify_mcp and mcp is None:
            text = log.read_text(errors="replace")
            if not re.search(r"LogHttpListener: Created new HttpListener on 127\.0\.0\.1:8000\s*$", text, re.M):
                return False
            mcp = mcp_call({"tool": "list_toolsets"})
        return True
    graphics_env(env, work)
    started = time.monotonic()
    run([root / "Engine/Binaries/Linux/UnrealEditor", project, cfg["map"], "-vulkan", "-RenderOffScreen",
         "-EnablePlugins=PythonScriptPlugin,EditorScriptingUtilities", "-Unattended", "-NoSplash", "-nosound",
         "-NoLiveCoding", f"-ResX={width}", f"-ResY={height}", "-ForceRes", "-stdout", "-FullStdOutLogOutput",
         *(["-ModelContextProtocolStartServer"] if verify_mcp else [])],
        env, project.parent, log, 1200, ready)
    text = log.read_text(errors="replace")
    proof=_ue_probe()
    selected=_ue_receipt(text,proof)
    info={"device":selected,"hardware_proof":proof,"width":width,"height":height,"launch_to_frame_s":frame_seconds}
    if mcp is not None:
        info["mcp"] = mcp
    return info, [(frame, "frame.png"), (log, "logs/render.log")]


def check_sdk(root, state, env, log):
    sdk = root / "Engine/Binaries/ThirdParty/DotNet/10.0/linux-x64/dotnet"
    try:
        run([sdk, "--info"], env, root, log, 30)
        return
    except (RuntimeError, OSError):
        if root != state / "engine":
            raise RuntimeError("Provision a working SDK 10 for the preset engine") from None
    # Only update our verified, VM-local extraction. Never patch a supplied engine.
    system = Path("/usr/bin/dotnet")
    versions = subprocess.check_output([system, "--list-sdks"], text=True, env=env, timeout=30)
    if not re.search(r"^10\.", versions, re.M):
        raise RuntimeError("Provision the Linux dotnet-sdk-10.0 package")
    tmp = sdk.with_name(".studio-dotnet")
    tmp.write_text('#!/bin/sh\nexport DOTNET_ROOT="$(dirname "$(readlink -f /usr/bin/dotnet)")"\nexec /usr/bin/dotnet "$@"\n')
    tmp.chmod(0o755)
    tmp.replace(sdk)
    run([sdk, "--info"], env, root, log, 30)


def files_under(folder, prefix):
    artifacts = []
    for p in sorted(folder.rglob("*")):
        if p.is_symlink() and (not p.is_file() or not p.resolve().is_relative_to(folder.resolve())):
            raise ValueError("Unsupported artifact symlink")
        if p.is_file():
            artifacts.append((p, prefix + "/" + p.relative_to(folder).as_posix()))
    return artifacts


def is_elf(path):
    with path.open("rb") as f:
        return f.read(4) == b"\x7fELF"


def compile_stages(source, target, work, diagnostics):
    """Exercise one target in one disposable project with the same UBT arguments."""
    if not source.is_file() or source.is_symlink():
        raise ValueError("Incremental source is missing from the restored project")
    initial = file_sha(source)
    receipts, logs = {}, []
    for stage in ("cold", "unchanged", "edited"):
        log = work / (stage + ".log")
        if stage == "edited":
            # Alter one translation unit in the staging copy. Its original snapshot is immutable.
            with source.open("ab") as stream:
                stream.write(b"\n// AI Game Studio incremental compile check.\n")
        started = time.monotonic()
        try:
            target(log)
        except Exception:
            if log.is_file():
                with log.open("rb") as stream, diagnostics.open("ab") as summary:
                    stream.seek(max(0, log.stat().st_size - 3072))
                    summary.write(f"\nUBT stage: {stage}\n".encode())
                    shutil.copyfileobj(stream, summary)
            raise
        seconds = time.monotonic() - started
        no_work = False
        actions = []
        with log.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if re.search(r"\bTarget is up to date\b", line, re.I):
                    no_work = True
                if match := UBT_ACTION.match(line):
                    actions.append((match[1], match[2].strip()))
        compiled_source = any(task == "Compile" and value.split()[0].rsplit("/", 1)[-1] == source.name
                              for task, value in actions if value)
        receipts[stage] = {"elapsed_s": seconds,
                           "compile_actions": sum(task == "Compile" for task, _ in actions),
                           "link_actions": sum(task == "Link" for task, _ in actions),
                           "target_up_to_date": no_work,
                           "compiled_changed_source": compiled_source, "source_sha256": file_sha(source)}
        logs.append((log, "logs/" + log.name))
    if (receipts["cold"]["source_sha256"] != initial or receipts["unchanged"]["source_sha256"] != initial
            or not receipts["cold"]["compiled_changed_source"] or receipts["unchanged"]["compile_actions"]
            or not receipts["unchanged"]["target_up_to_date"] or receipts["unchanged"]["link_actions"]
            or not receipts["edited"]["compiled_changed_source"] or receipts["edited"]["source_sha256"] == initial
            or receipts["edited"]["compile_actions"] >= receipts["cold"]["compile_actions"]):
        raise RuntimeError("UBT logs did not establish an incremental recompile")
    return receipts, logs


def build(cfg, root, project, env, work, log):
    scripts = root / "Engine/Build/BatchFiles"
    def target(name, output=log):
        if not re.fullmatch("[A-Za-z][A-Za-z0-9_]*", name):
            raise ValueError("Invalid project target name")
        run([scripts / "Linux/Build.sh", name, "Linux", "Development", project, "-NoUBA",
             "-MaxParallelActions=1"], env, project.parent, output, 3600)
    editor = project.stem + "Editor"
    if cfg["action"] == "compile":
        name = cfg.get("target", editor)
        receipt = {"target": name}
        logs = []
        if "incremental_source" in cfg:
            if any((project.parent / d).exists() for d in ("Binaries", "Intermediate")):
                raise ValueError("Incremental check requires a source-only project for the cold build")
            source = project.parent / relative(cfg["incremental_source"])
            if not source.resolve().is_relative_to(project.parent.resolve()):
                raise ValueError("Incremental source escaped the restored project")
            stages, logs = compile_stages(source, lambda output: target(name, output), work, log)
            receipt["incremental"] = {"source": cfg["incremental_source"], "stages": stages}
        else:
            target(name)
        artifacts = files_under(project.parent / "Binaries/Linux", "Binaries/Linux")
        if not any(is_elf(p) for p, _ in artifacts):
            raise RuntimeError("Build completed without a project ELF product")
        return receipt, artifacts + logs
    # UAT skips editor compilation. A freshly restored native project needs the editor module for cook.
    if (project.parent / "Source").is_dir():
        target(editor)
    game = cfg.get("target", project.stem)
    target(game)
    package = work / "package"
    run([scripts / "RunUAT.sh", "BuildCookRun", f"-project={project}", f"-target={game}", "-platform=Linux",
         "-clientconfig=Development", "-skipbuild", "-nocompileeditor", "-cook", "-AdditionalCookerOptions=-CookProcessCount=1", "-map=" + cfg["map"],
         "-stage", "-pak", "-package", "-archive", f"-archivedirectory={package}", "-noP4",
         "-unattended", "-utf8output"], env, project.parent, log, 7200)
    products = files_under(package, "package")
    if not any(p.suffix == ".pak" and p.stat().st_size for p, _ in products) or not any(
            p.name in {game, game + "-Linux-Development", "UnrealGame"} and is_elf(p) for p, _ in products):
        raise RuntimeError("Missing packaged game ELF or cooked PAK")
    return {"target": game, "map": cfg["map"]}, products + [(log, "logs/package.log")]


def mcp_call(cfg):
    """Use Epic's initialized Streamable HTTP session on the VM's IPv4 loopback."""
    session, version = None, "2025-11-25"
    def request(method, params, seq=None):
        nonlocal session, version
        body = dict(jsonrpc="2.0", method=method, params=params)
        if seq is not None:
            body["id"] = seq
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": version}
        if session:
            headers["Mcp-Session-Id"] = session
        conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=60)
        try:
            conn.request("POST", "/mcp", json.dumps(body), headers)
            response = conn.getresponse()
            if response.status not in {200, 202}:
                raise RuntimeError(f"UE MCP returned HTTP {response.status}")
            session = response.getheader("Mcp-Session-Id") or session
            if seq is None:
                return
            if "text/event-stream" in response.getheader("Content-Type", ""):
                event, size = [], 0
                while size < 8 << 20:
                    line = response.readline((1 << 20) + 1)
                    size += len(line)
                    if line.startswith(b"data:"):
                        event.append(line[5:].strip())
                    if (not line or not line.strip()) and event:
                        message = json.loads(b"\n".join(event))
                        if message.get("id") == seq:
                            break
                        event.clear()
                    if not line:
                        raise RuntimeError("MCP stream ended before response")
                else:
                    raise ValueError("MCP response too large")
            else:
                raw = response.read((8 << 20) + 1)
                if len(raw) > 8 << 20:
                    raise ValueError("MCP response too large")
                message = json.loads(raw)
            if message.get("id") != seq or "result" not in message or "error" in message:
                raise RuntimeError(f"UE MCP {method} failed")
            result = message["result"]
            if result.get("isError"):
                raise RuntimeError(f"UE MCP {method} reported a tool error")
            return result
        finally:
            conn.close()

    init = request("initialize", {"protocolVersion": version, "capabilities": {},
                   "clientInfo": {"name": "studio-ue-job", "version": "1"}}, 1)
    version = init["protocolVersion"]
    try:
        request("notifications/initialized", {})
        tools = request("tools/list", {}, 2)["tools"]
        tool = cfg.get("tool", "list_toolsets")
        if tool not in {t["name"] for t in tools}:
            raise RuntimeError("Official MCP tool unavailable")
        result = request("tools/call", {"name": tool, "arguments": cfg.get("arguments", {})}, 3)
        return {"protocol": version, "tool": tool, "result": result}
    finally:
        if session:
            conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
            try:
                conn.request("DELETE", "/mcp", headers={"Mcp-Session-Id": session, "MCP-Protocol-Version": version})
                conn.getresponse().close()
            except OSError:
                pass
            finally:
                conn.close()


def write_result(out, report, artifacts=()):
    out.seek(0)
    out.truncate()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        files = {}
        for path, name in artifacts:
            z.write(path, name)
            files[name] = {"bytes": path.stat().st_size, "sha256": file_sha(path)}
        z.writestr("report.json", json.dumps(dict(report, artifacts=files), ensure_ascii=False, indent=2))


def prepare_ddc(state, root, snapshot, uproject, work, home, env):
    """Called after project verification, under the private worker state's job lock."""
    marker = root / ".studio-engine-sha256"
    if root == state / "engine" and marker.is_file() and marker.read_text() == ENGINE_SHA:
        engine_id = {"archive": ENGINE_SHA}
    else:
        # A provisioned 5.8.4 editor need not be the pinned distribution.
        engine_id = {"root": str(root.resolve()), "build": file_sha(root / "Engine/Build/Build.version"),
                     "editor": file_sha(root / "Engine/Binaries/Linux/UnrealEditor")}
    owner_project = os.environ.get("STUDIO_UE_CACHE_PROJECT")
    if owner_project is None:
        identity = {"snapshot": snapshot}
    elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", owner_project):
        # Operator-supplied, never taken from an uploaded descriptor or job.json.
        identity = {"owner_project": owner_project}
    else:
        raise ValueError("Invalid owner DDC project identifier")
    # Older scopes may already contain an imported seed of unknown compatibility.
    key = fingerprint(dict(seed_policy=2, uid=os.getuid(), engine=engine_id, identity=identity, project=uproject))
    scope = state / ("ddc-" + key)
    fs = scope / "FilesystemDDC"
    zen = scope / "ZenData"
    seed = work / "project/Cache/FilesystemDDC"
    # restore_project verified the pinned archive digest and all entries when a
    # manifest was present. Only a managed engine has that same archive identity.
    import_seed = engine_id.get("archive") == ENGINE_SHA and (work / "project/manifest.json").is_file()
    for folder in (scope, fs, zen):
        if folder == fs and import_seed and not os.path.lexists(fs) and seed.is_dir():
            # Same filesystem, already manifest-checked. Never overwrite newer entries.
            seed.rename(fs)
        folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Expected private worker-owned DDC directory")
    if seed.is_dir():
        shutil.rmtree(seed)  # staging copy; the source archive/snapshot stays immutable
    default_fs = home / ".config/Epic/UnrealEngine/Common/DerivedDataCache"
    default_fs.parent.mkdir(parents=True, exist_ok=True)
    if default_fs.is_symlink():
        if default_fs.resolve(strict=True) != fs.resolve(strict=True):
            raise ValueError("Existing DDC link belongs to another project scope")
    elif default_fs.exists():
        raise ValueError("Refusing to replace an unmanaged DDC directory")
    else:
        default_fs.symlink_to(fs, target_is_directory=True)
    # Zen owns its on-disk format. Give it a stable absolute path across temporary homes.
    env["UE-ZenDataPath"] = env["UE_ZenDataPath"] = str(zen)
    return {"scope": key, "isolation": "owner_project" if owner_project else "snapshot"}


def perform(cfg, src, archive, engine_zip, out, state):
    action=cfg['action'];_ue_one_process();_ue_guard(8 if action in ('compile','package') else 5)
    if action=='package' and shutil.disk_usage('/var/tmp').free < 20*(1<<30):raise RuntimeError('insufficient temporary storage for an additional cooked build')
    report={'action':action,'ok':True,'execution_variant':'RC5-base + isolated T4 adapter (not stock RC5)'}
    if action == "mcp":
        write_result(out, report | mcp_call(cfg))
        return
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise ValueError("STUDIO_UE_STATE must be a private directory owned by the UE worker")
    # Serialize shared engine preparation and UBT/UAT's engine-side writes.
    with (state / "job.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=state) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        work = Path(tmp)
        started = time.monotonic()
        root = engine_root(engine_zip, state, work, os.environ.get("STUDIO_UE_ENGINE"))
        if action in ("render", "compile", "package"):
            report["engine_prepare_s"] = time.monotonic() - started
        project, receipt = restore_project(cfg, src, archive, state, work)
        report.update(receipt, engine_version="5.8.4")
        products = []
        if action == "restore":
            products = files_under(state / "snapshots" / receipt["snapshot"], "project")
        else:
            env = {k: os.environ[k] for k in ("PATH", "VK_DRIVER_FILES", "VK_ICD_FILENAMES",
                                               "LD_LIBRARY_PATH", "USER", "LOGNAME") if k in os.environ}
            home, runtime = work / "home", work / "runtime"
            runtime.mkdir(mode=0o700)
            conf = home / ".config/Unreal Engine/UnrealBuildTool"
            conf.mkdir(parents=True)
            (conf / "BuildConfiguration.xml").write_text(
                '<Configuration xmlns="https://www.unrealengine.com/BuildConfiguration"><BuildConfiguration>'
                '<bAllowUBAExecutor>false</bAllowUBAExecutor><MaxParallelActions>1</MaxParallelActions>'
                '</BuildConfiguration></Configuration>')
            report["ddc"] = prepare_ddc(state, root, receipt["snapshot"], cfg["uproject"], work, home, env)
            env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_RUNTIME_DIR=str(runtime),
                       DOTNET_CLI_TELEMETRY_OPTOUT="1", SDL_AUDIODRIVER="dummy", LANG="C.UTF-8")
            if Path("/usr/lib64-nvidia").is_dir():
                env["LD_LIBRARY_PATH"] = "/usr/lib64-nvidia:" + env.get("LD_LIBRARY_PATH", "")
            log = work / "ue.log"
            try:
                if action == "render":
                    info, products = render(cfg, root, project, env, work, log)
                else:
                    check_sdk(root, state, env, log)
                    info, products = build(cfg, root, project, env, work, log)
            except Exception:
                if log.exists():
                    with log.open("rb") as f:
                        f.seek(max(0, log.stat().st_size - 4096))
                        print(f.read().decode(errors="replace"), file=sys.stderr)
                raise
            report.update(info)
        write_result(out, report, products)


def mounted(stack, cfg, key):
    if key not in cfg:
        return None
    mount = Path(os.environ.get("STUDIO_UE_DRIVE", "/content/drive/MyDrive")).resolve(strict=True)
    source = (mount / relative(cfg[key])).resolve(strict=True)
    if not source.is_relative_to(mount) or not source.is_file():
        raise ValueError("Expected a regular archive within the authorized mount")
    return stack.enter_context(source.open("rb"))


def unpacked(source):
    with zipfile.ZipFile(source) as z:
        return sum((i.file_size + 4095) // 4096 * 4096 for i in z.infolist()
                   if not i.filename.endswith(('.sym', '.debug')))


def pin(stack, cfg, key, intake, user, sha, size=None):
    # As root: copy a mounted archive into a private local file, verify it, and
    # hand the worker only that copy (owned by the worker, mode 0400).
    with contextlib.ExitStack() as drive:
        source = mounted(drive, cfg, key)
        if source is None:
            return None
        if size is not None and os.fstat(source.fileno()).st_size != size:
            raise ValueError('Unexpected mounted archive size')
        if key == 'engine_archive' and shutil.disk_usage(intake).free < size + unpacked(source) + 6 * GIB:
            raise ValueError('Insufficient local disk for engine staging')
        source.seek(0)
        dest = intake / key
        dest.unlink(missing_ok=True)
        checksum = hashlib.sha256()
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        with open(fd, 'wb') as out:
            while chunk := source.read(8 << 20):
                checksum.update(chunk)
                out.write(chunk)
            os.fchown(out.fileno(), user.pw_uid, user.pw_gid)
    if checksum.hexdigest() != sha:
        dest.unlink()
        raise ValueError('Pinned ' + key + ' SHA-256 mismatch')
    handle = stack.enter_context(dest.open('rb'))
    info = os.fstat(handle.fileno())
    PINNED[handle.fileno()] = (sha, info.st_dev, info.st_ino)
    return handle


def dispatch(src, out):
    if sys.platform != "linux":
        raise RuntimeError("UE jobs require a Linux VM")
    cfg = read_job(src)
    if os.getuid() == 0:
        account = os.environ.get("STUDIO_UE_USER", "ue5lab")
        try:
            user = pwd.getpwnam(account)
        except KeyError:
            if account != "ue5lab":
                raise ValueError("Provision the configured non-root UE account") from None
            subprocess.run(["useradd", "--create-home", "--shell", "/bin/bash", "ue5lab"],
                           check=False, timeout=30)
            user = pwd.getpwnam(account)
    else:
        user = pwd.getpwuid(os.getuid())
    if user.pw_uid == 0:
        raise RuntimeError("UE requires a non-root worker")
    state = Path(os.environ.get("STUDIO_UE_STATE", f"/var/tmp/studio-ue-{user.pw_uid}")).absolute()
    with contextlib.ExitStack() as handles:
        if os.getuid() == 0 and cfg.keys() & {'project_archive', 'engine_archive'}:
            # Root reads Drive; the worker only receives private, verified local copies.
            intake = Path('/var/tmp') / ('.studio-ue-intake-' + str(user.pw_uid))
            with contextlib.suppress(FileExistsError):
                intake.mkdir(mode=0o711)
            info = intake.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
                raise ValueError('Unsafe intake directory')
            intake.chmod(0o711)
            handles.callback(shutil.rmtree, intake, True)
            archive = pin(handles, cfg, 'project_archive', intake, user, cfg.get('project_sha256'))
            marker = state / 'engine' / '.studio-engine-sha256'
            cached = not os.environ.get('STUDIO_UE_ENGINE') and marker.is_file() and marker.read_text() == ENGINE_SHA
            engine_zip = None if cached else pin(handles, cfg, 'engine_archive', intake, user, ENGINE_SHA, ENGINE_BYTES)
        else:
            archive = mounted(handles, cfg, 'project_archive')
            engine_zip = mounted(handles, cfg, 'engine_archive')
        # Drop privileges permanently before reading project files or executing UE.
        # Parent owns atomic output publication; child inherits root-verified local copies.
        pid = os.fork()
        if pid == 0:
            def cancel(signum, frame):
                raise InterruptedError("UE job cancelled")
            signal.signal(signal.SIGTERM, cancel)
            try:
                if os.getuid() == 0:
                    os.initgroups(user.pw_name, user.pw_gid)
                    os.setgid(user.pw_gid)
                    os.setuid(user.pw_uid)
                os.chdir("/tmp")
                os.umask(0o077)
                os.environ.update(USER=user.pw_name, LOGNAME=user.pw_name)
                perform(cfg, src, archive, engine_zip, out, state)
                out.flush()
            except BaseException as exc:
                traceback.print_exc()
                with contextlib.suppress(Exception):
                    write_result(out, {"action": cfg["action"], "ok": False, "error": str(exc)})
                    out.flush()
                os._exit(1)
            os._exit(0)
        def forward(signum, frame):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
        old_term = signal.signal(signal.SIGTERM, forward)
        old_int = signal.signal(signal.SIGINT, forward)
        try:
            _, status = os.waitpid(pid, 0)
        finally:
            signal.signal(signal.SIGTERM, old_term)
            signal.signal(signal.SIGINT, old_int)
        if not os.WIFEXITED(status):
            raise RuntimeError("UE worker interrupted")
        return os.WEXITSTATUS(status)


def main():
    output = Path(os.environ["STUDIO_OUTPUT"])
    output.parent.mkdir(parents=True, exist_ok=True)
    source = Path(os.environ["STUDIO_INPUT"])
    if source.resolve() == output.resolve():
        raise ValueError("Input and output must differ")
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        name = Path(tmp.name)
    try:
        with name.open("w+b") as out:
            try:
                with source.open("rb") as src:
                    code = dispatch(src, out)
            except Exception as exc:
                print(str(exc), file=sys.stderr)
                write_result(out, {"ok": False, "error": str(exc)})
                code = 1
        name.replace(output)
        return code
    finally:
        name.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
