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
            # Read the pre-opened Drive file as the worker. Pin the local copy
            # before unzip so a mounted file cannot change between hash and use.
            local_zip = work / "official.zip"
            with zipfile.ZipFile(source) as z:
                required = sum((i.file_size + 4095) // 4096 * 4096 for i in z.infolist()
                               if not i.filename.endswith((".sym", ".debug")))
            if shutil.disk_usage(state).free < ENGINE_BYTES + required + 6 * GIB:
                raise ValueError("Insufficient local disk for engine staging")
            source.seek(0)
            checksum = hashlib.sha256()
            with local_zip.open("xb") as out:
                while chunk := source.read(8 << 20):
                    checksum.update(chunk)
                    out.write(chunk)
            if checksum.hexdigest() != ENGINE_SHA:
                raise ValueError("Official engine SHA-256 mismatch")
            staging = work / "engine"
            staging.mkdir()
            proc = subprocess.run(["unzip", "-qo", str(local_zip), "-x", "*.sym", "*.debug",
                                   "-d", str(staging)], timeout=3600)
            if proc.returncode not in (0, 1):
                raise RuntimeError("Engine extraction failed")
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
    device = re.search(r"LogVulkanRHI: Creating Vulkan Device[^\n]*\n[^\n]*?DeviceName:\s*([^\r\n]+)", text)
    if not device or not re.search(r"NVIDIA", device[1], re.I):
        raise RuntimeError("Missing selected NVIDIA Vulkan device evidence")
    info = {"device": device[1].strip(), "width": width, "height": height, "launch_to_frame_s": frame_seconds}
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
             "-MaxParallelActions=3"], env, project.parent, output, 3600)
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
         "-clientconfig=Development", "-skipbuild", "-nocompileeditor", "-cook", "-map=" + cfg["map"],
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
    default_fs.symlink_to(fs, target_is_directory=True)
    # Zen owns its on-disk format. Give it a stable absolute path across temporary homes.
    env["UE-ZenDataPath"] = env["UE_ZenDataPath"] = str(zen)
    return {"scope": key, "isolation": "owner_project" if owner_project else "snapshot"}


def perform(cfg, src, archive, engine_zip, out, state):
    action = cfg["action"]
    report = {"action": action, "ok": True}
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
                '<bAllowUBAExecutor>false</bAllowUBAExecutor><MaxParallelActions>3</MaxParallelActions>'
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
        archive = mounted(handles, cfg, "project_archive")
        engine_zip = mounted(handles, cfg, "engine_archive")
        # Drop privileges permanently before reading project files or executing UE.
        # Parent owns atomic output publication; child inherits open Drive files.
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
