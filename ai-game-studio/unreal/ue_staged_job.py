"""Independent UE5 stages inside an existing, owned Linux Colab workspace.

This worker never allocates a VM, handles OAuth or releases a lease. Its owner
invokes one stage through the standard workspace-exec CLI.
"""
import argparse
import base64
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import uuid
import zipfile

from ue_supervisor import atomic_json, enter_private_loopback, launch


ENGINE_SHA = "cdff1e0c02010eb4fcf9c38d293cfd0f1afda09272256c146d73db52f570f607"
ENGINE_BYTES = 39819212076
PROJECT_SHA = "5577d0106537da0a967a8a71d03a65d2dde564abae60cbdc18c7b1ca17c97385"
PROJECT_BYTES = 89615879
MAP = "/Game/CloudDrive/CityCircuit"
STAGES = ("sysdeps", "user", "restore", "editor", "editor-control", "screenshot-low", "screenshot-1080", "blueprint", "pie",
          "compile-cold", "compile-unchanged", "compile-edited", "package", "game", "persist",
          "cache-save", "cache-restore")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def relative(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or "\\" in value or "\0" in value or any(
            part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("Expected a relative POSIX path")
    return path


def private_directory(path, user):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Unsafe private directory")
    if os.getuid() == 0:
        shutil.chown(path, user.pw_name, user.pw_gid)
        path.chmod(0o700)
    info = path.stat()
    if info.st_uid != user.pw_uid or info.st_mode & 0o077:
        raise ValueError("Private directory ownership or permissions mismatch")
    return path


def private_file(path, content, user):
    if path.is_symlink() or os.path.lexists(path):
        raise ValueError("Refusing to replace an existing private job input")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(content)
    if os.getuid() == 0:
        shutil.chown(path, user.pw_name, user.pw_gid)
    return path


def block_standalone_sockets():
    """Confine the offline packaged executable and all children without VM admin capabilities."""
    sandbox = ctypes.CDLL("libseccomp.so.2")
    sandbox.seccomp_init.argtypes = [ctypes.c_uint32]
    sandbox.seccomp_init.restype = ctypes.c_void_p
    sandbox.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    sandbox.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    sandbox.seccomp_load.argtypes = [ctypes.c_void_p]
    sandbox.seccomp_release.argtypes = [ctypes.c_void_p]
    sandbox.seccomp_release.restype = None
    policy = sandbox.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not policy:
        raise RuntimeError("Could not initialize the standalone process network filter")
    try:
        for call in (b"socket", b"socketpair", b"io_uring_setup"):
            syscall = sandbox.seccomp_syscall_resolve_name(call)
            if syscall < 0 or sandbox.seccomp_rule_add(policy, 0x00050000 | errno.EPERM, syscall, 0):
                raise RuntimeError("Could not add a standalone process network guard")
        if sandbox.seccomp_load(policy) != 0:
            raise RuntimeError("Could not enforce the standalone process network guard")
    finally:
        sandbox.seccomp_release(policy)


def verify_standalone_network_guard(user):
    check = (
        "import socket\n"
        "for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):\n"
        "    try: socket.socket(family, socket.SOCK_STREAM)\n"
        "    except PermissionError: continue\n"
        "    raise SystemExit('socket construction unexpectedly allowed')\n"
    )
    subprocess.run([sys.executable, "-I", "-B", "-c", check], user=user.pw_uid, group=user.pw_gid,
                   preexec_fn=block_standalone_sockets, check=True, timeout=10, capture_output=True)
    return {"method": "seccomp", "socket_creation": "blocked", "worker_uid": user.pw_uid}


class Stage:
    def __init__(self, root, name, attempt=None):
        root = Path(root).resolve()
        self.parent = root / "stages" / name
        self.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        pending = self.parent / "latest.json"
        reserved = None
        if pending.is_file():
            candidate = json.loads(pending.read_text())
            if candidate.get("pending") is True:
                reserved = self.parent / candidate["attempt"]
        self.directory = reserved or self.parent / uuid.uuid4().hex[:12]
        if self.directory.is_symlink():
            self.directory = self.directory.resolve(strict=True)
            if not self.directory.is_relative_to(root / "attempts"):
                raise ValueError("Reserved stage attempt escaped the owned workspace")
        if reserved is None and attempt is not None:
            reserved = self.directory
            self.directory = self.directory.resolve(strict=True)
            if not self.directory.is_relative_to(root / "attempts"):
                raise ValueError("Reserved stage attempt escaped the owned workspace")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=reserved is not None)
        if reserved is not None and any(path.name not in ("exit.json", "process.log")
                                       for path in self.directory.iterdir()):
            raise ValueError("Reserved background attempt is already in use")
        self.name = name
        self.started = time.monotonic()
        self.record = {"schema": "ai-game-studio/ue-staged/v1", "stage": name,
                       "status": "running", "started_unix": time.time()}
        boot = Path("/proc/sys/kernel/random/boot_id")
        if boot.is_file():
            self.record["boot_id"] = boot.read_text().strip()
        self.update("started")
        atomic_json(self.parent / "latest.json", {"attempt": self.directory.name})

    def update(self, event, **values):
        self.record.update(values, event=event, elapsed_s=round(time.monotonic() - self.started, 3))
        atomic_json(self.directory / "status.json", self.record)

    def finish(self, error=None):
        self.record.update(status="failed" if error else "passed", finished_unix=time.time())
        if error:
            self.record.update(error=str(error)[:1000], error_type=type(error).__name__)
        self.update("finished")
        if not error:
            atomic_json(self.parent / "passed.json", {
                "attempt": self.directory.name,
                "boot_id": self.record.get("boot_id"),
                "finished_unix": self.record["finished_unix"],
                "result_sha256": hashlib.sha256(json.dumps(
                    self.record.get("result"), sort_keys=True).encode()).hexdigest(),
            })
        return int(bool(error))


def read_private_log(path):
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path)}


def resource_sample(*roots):
    sample = {"loadavg": Path("/proc/loadavg").read_text().split()[:3],
              "disk": {str(root): shutil.disk_usage(root).free for root in roots}}
    memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines()
                  if line.startswith(("MemTotal:", "MemAvailable:")))
    sample["memory_kib"] = memory
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        result = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                                 "--format=csv,noheader,nounits"], text=True, capture_output=True, timeout=5)
        if result.returncode == 0:
            sample["nvidia"] = result.stdout.strip().splitlines()
    return sample


def run_process(user, argv, env, cwd, log, stage, timeout, terminate=True, drop_privileges=True,
                block_network=False, private_network=False):
    """Own a new session and retain the real exit status, including signals."""
    def prepare_child():
        if private_network:
            enter_private_loopback()
        if drop_privileges and os.getuid() == 0:
            os.initgroups(user.pw_name, user.pw_gid)
            os.setgid(user.pw_gid)
            os.setuid(user.pw_uid)
        if block_network:
            block_standalone_sockets()
        os.umask(0o077)

    with log.open("ab") as stream:
        process = subprocess.Popen(list(map(str, argv)), cwd=cwd, env=env,
                                   stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                   start_new_session=True, preexec_fn=prepare_child)
    stage.update("process_started", pid=process.pid, argv=list(map(str, argv)))
    if private_network:
        stage.update("worker_network_protected", worker_network={"method": "private_loopback",
                                                                 "worker_uid": user.pw_uid})
    deadline = time.monotonic() + timeout
    last_copy = None
    try:
        while process.poll() is None:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{stage.name} exceeded {timeout} seconds")
            if stage.name == "restore":
                archive = Path("/var/tmp") / f".studio-ue-intake-{user.pw_uid}/engine_archive"
                if archive.is_file():
                    with contextlib.suppress(FileNotFoundError):
                        sample = (archive.stat().st_size, time.monotonic())
                        progress = {"bytes": sample[0], "expected_bytes": ENGINE_BYTES}
                        if last_copy:
                            progress["bytes_per_second"] = round(
                                (sample[0] - last_copy[0]) / (sample[1] - last_copy[1]), 1)
                        stage.record["engine_transfer"] = progress
                        last_copy = sample
            stage.update("process_running", pid=process.pid, log=read_private_log(log),
                         resources=resource_sample(Path.cwd()))
            time.sleep(10)
        stage.update("process_exited", returncode=process.returncode,
                     signal=-process.returncode if process.returncode < 0 else None)
        if process.returncode:
            raise RuntimeError(f"{stage.name} exited with status {process.returncode}")
        return {"returncode": process.returncode, "log": read_private_log(log)}
    finally:
        if terminate and process.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
            stage.update("process_stopped", returncode=process.returncode)


def environment(user, gpu, run_id, state):
    keys = ("PATH", "LANG", "LD_LIBRARY_PATH", "VK_DRIVER_FILES", "VK_ICD_FILENAMES",
            "CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES", "NVIDIA_DRIVER_CAPABILITIES")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    home = private_directory(state / "home", user)
    runtime = private_directory(home / "runtime", user)
    env.update(HOME=str(home), USER=user.pw_name, LOGNAME=user.pw_name,
               XDG_CONFIG_HOME=str(home / ".config"), XDG_RUNTIME_DIR=str(runtime),
               DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1", SDL_AUDIODRIVER="dummy",
               LANG="C.UTF-8", STUDIO_EXPECT_GPU=gpu, STUDIO_UE_EVIDENCE_ATTEMPT=run_id,
               STUDIO_UE_CACHE_PROJECT="CityCircuit")
    if Path("/usr/lib64-nvidia").is_dir():
        env["LD_LIBRARY_PATH"] = "/usr/lib64-nvidia:" + env.get("LD_LIBRARY_PATH", "")
    if Path("/usr/bin/dotnet").is_file():
        sdk = subprocess.check_output(["readlink", "-f", "/usr/bin/dotnet"], text=True).strip()
        # The SDK wrapper alone cannot guarantee this value for UBT children.
        env["DOTNET_ROOT"] = str(Path(sdk).parent)
    return env


def check_sdk(engine, env, log):
    bundled = engine / "Engine/Binaries/ThirdParty/DotNet/10.0/linux-x64/dotnet"
    probe = subprocess.run([bundled, "--info"], env=env, capture_output=True, timeout=45)
    if probe.returncode:
        if "DOTNET_ROOT" not in env:
            raise RuntimeError("The bundled .NET failed and no system DOTNET_ROOT is available")
        versions = subprocess.check_output(["/usr/bin/dotnet", "--list-sdks"], env=env,
                                           text=True, timeout=30)
        if not re.search(r"^10\.", versions, re.M):
            raise RuntimeError("A working .NET 10 SDK is required")
        temporary = bundled.with_name(".studio-dotnet")
        temporary.write_text('#!/bin/sh\nexport DOTNET_ROOT="' + env["DOTNET_ROOT"] +
                             '"\nexec /usr/bin/dotnet "$@"\n')
        temporary.chmod(0o755)
        temporary.replace(bundled)
        with log.open("ab") as stream:
            subprocess.run([bundled, "--info"], env=env, stdout=stream, stderr=stream,
                           timeout=30, check=True)
    return {"dotnet_root": env.get("DOTNET_ROOT"), "sdk_checked": True}


def hardware_proof(run_id, gpu, env, user):
    source = Path(__file__).with_name("probe.py").read_bytes()
    code = (
        "import base64,hashlib,json\nfrom pathlib import Path\n"
        f"src=base64.b64decode({base64.b64encode(source).decode()!r}).decode()\n"
        "module={'__name__':'studio_vulkan_probe'}\n"
        "exec(compile(src,'probe.py','exec'),module)\n"
        f"v=module['smoke']({gpu!r})\n"
        f"v.update(attempt_id={run_id!r},probe_sha256=hashlib.sha256(src.encode()).hexdigest(),"
        "linux_boot_sha256=hashlib.sha256(Path('/proc/sys/kernel/random/boot_id').read_bytes()).hexdigest())\n"
        "print(json.dumps(v))\n"
    )
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code], env=env,
                            user=user.pw_uid, group=user.pw_gid,
                            extra_groups=os.getgrouplist(user.pw_name, user.pw_gid),
                            capture_output=True, text=True, timeout=30, check=True)
    proof = json.loads(result.stdout)
    if not proof.get("smoke_passed") or proof.get("booked_model") != gpu:
        raise RuntimeError(f"Vulkan hardware proof for {gpu} failed: {proof.get('reason', 'device mismatch')}")
    return proof


def verify_selected_gpu(log, proof):
    choices = re.findall(
        r"LogVulkanRHI:\s*Creating Vulkan Device using VkPhysicalDevice[^\r\n]*\r?\n"
        r"[^\r\n]*?LogVulkanRHI:\s*Display:\s*-\s*DeviceName:\s*([^\r\n]+)", log)
    if not choices or any(name.strip() != proof["vk_name"] for name in choices):
        raise ValueError("UE did not select the verified physical Vulkan device")
    if re.search(r"(?:LogRHI|LogVulkanRHI):[^\n]*(?:Using (?:NullRHI|Null RHI)|"
                 r"Selected (?:device|GPU):[^\n]*(?:llvmpipe|lavapipe|swiftshader))", log, re.I):
        raise ValueError("Software or null rendering is not accepted")
    return proof["vk_name"]


def graphics_environment(env, state, user):
    if not (env.get("VK_DRIVER_FILES") or env.get("VK_ICD_FILENAMES")):
        import trusted_job
        temporary = state / "graphics"
        temporary.mkdir(exist_ok=True)
        trusted_job.graphics_env(env, temporary)
    manifest = Path(env.get("VK_DRIVER_FILES") or env.get("VK_ICD_FILENAMES", ""))
    if not manifest.is_file():
        raise ValueError("No readable Vulkan ICD")
    content = manifest.read_bytes()
    target = state / "icd.json"
    with tempfile.NamedTemporaryFile(dir=state, prefix="icd-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fchown(stream.fileno(), user.pw_uid, user.pw_gid)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    env["VK_DRIVER_FILES"] = env["VK_ICD_FILENAMES"] = str(target)
    return env


def prepare_project_ddc(engine_state, project_state, env, user):
    """Run the existing DDC policy as ue5lab in a disposable staging directory."""
    code = (
        "import json, os, sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\nfrom trusted_job import prepare_ddc\n"
        "state, work, home = map(Path, sys.argv[2:5])\n"
        "result = prepare_ddc(state, state / 'engine', sys.argv[5], "
        "'CloudDrive/CloudDrive.uproject', work, home, os.environ)\n"
        "print(json.dumps({'result': result, 'zen': os.environ['UE_ZenDataPath']}))\n"
    )
    home = Path(env["HOME"])
    with tempfile.TemporaryDirectory(prefix="ddc-seed-", dir=engine_state) as temporary:
        work = Path(temporary)
        seed = project_state / "project/Cache/FilesystemDDC"
        link = home / ".config/Epic/UnrealEngine/Common/DerivedDataCache"
        if not link.is_symlink() and seed.is_dir():
            target = work / "project"
            shutil.copytree(seed, target / "Cache/FilesystemDDC")
            shutil.copyfile(project_state / "project/manifest.json", target / "manifest.json")
        subprocess.run(["chown", "-R", f"{user.pw_uid}:{user.pw_gid}", str(work)],
                       check=True, timeout=30)
        process = subprocess.run(
            [sys.executable, "-I", "-B", "-c", code, str(Path(__file__).resolve().parent),
             str(engine_state), str(work), str(home), PROJECT_SHA],
            user=user.pw_uid, group=user.pw_gid, extra_groups=os.getgrouplist(user.pw_name, user.pw_gid),
            env=env, capture_output=True, text=True, timeout=60,
        )
        if process.returncode:
            raise RuntimeError("Unreal DDC preparation failed: " + process.stderr[-2000:])
        receipt = json.loads(process.stdout)
    env["UE-ZenDataPath"] = env["UE_ZenDataPath"] = receipt["zen"]
    scope = receipt["result"]
    return scope


def unpack_project(archive, destination):
    destination.mkdir(mode=0o700)
    with tarfile.open(archive, "r:*") as source:
        seen = set()
        for member in source:
            path = relative(member.name)
            if path in seen or not (member.isfile() or member.isdir()):
                raise ValueError("Unexpected or duplicate project archive member")
            seen.add(path)
            target = destination / path
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as inp, target.open("xb") as out:
                    shutil.copyfileobj(inp, out)
                target.chmod(0o600)
    manifest = json.loads((destination / "manifest.json").read_text())
    if manifest.get("engine_zip_sha256") != ENGINE_SHA:
        raise ValueError("Project manifest belongs to a different engine")
    for name, expected in manifest["files"].items():
        if sha256(destination / relative(name)) != expected:
            raise ValueError("Project file checksum mismatch: " + name)
    if len(manifest["files"]) != 4283:
        raise ValueError("Expected the pinned project and DDC inventory")
    return len(manifest["files"])


def verify_project_cache(project_dir):
    """A cache marker never substitutes for hashing the admitted project files."""
    manifest_path = project_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    files = manifest.get("files")
    if manifest.get("engine_zip_sha256") != ENGINE_SHA or not isinstance(files, dict):
        raise ValueError("Project cache has an invalid manifest")
    if len(files) != 4283:
        raise ValueError("Expected the pinned project and DDC inventory")
    for name, expected in files.items():
        target = project_dir / relative(name)
        if target.is_symlink() or not target.is_file() or sha256(target) != expected:
            raise ValueError("Project cache checksum mismatch: " + name)
    actual = {path.relative_to(project_dir).as_posix() for path in project_dir.rglob("*")
              if path.is_file()}
    if actual != set(files) | {"manifest.json"}:
        raise ValueError("Project cache contains unexpected or missing files")
    return len(files)


def prepare_work(state, user):
    work = private_directory(state / "work", user)
    target = work / "CloudDrive"
    if not target.is_dir():
        shutil.copytree(state / "project/CloudDrive", target)
        if os.getuid() == 0:
            subprocess.run(["chown", "-R", f"{user.pw_uid}:{user.pw_gid}", str(target)], check=True)
    controls = {
        "Content/Python/cloud_drive_tools.py": "aa8182b266b1332ca1443ba89ba1fc51fc0754c7421d86823b012fa4ca0b7f34",
        "Content/CloudDrive/CityCircuit.umap": "25f483c7b4b78b502a378575ba2c4841bcecadc2bb4d080fc35461d653c61e3b",
        "Content/CloudDrive/BP_RoadMarker.uasset": "e5b629a4f765ca11ed4a8b41a3229ded409a6e5a04ac32bb0e3683e90df844f1",
    }
    for name, expected in controls.items():
        if sha256(target / name) != expected:
            raise ValueError("Pinned project control or asset mismatch: " + name)
    disable_crash_upload(target / "Config/DefaultEngine.ini")
    probe = target / "Content/Python/studio_capture_low.py"
    probe.write_text('''import json
import unreal
from pathlib import Path
import toolset_registry

@unreal.uclass()
class StudioCaptureTools(unreal.ToolsetDefinition):
    @toolset_registry.tool_call
    @staticmethod
    def capture_low(width: int = 640, height: int = 360) -> str:
        """Capture the pinned editor camera at the accepted 640 by 360 size."""
        if width != 640 or height != 360:
            raise ValueError("This stage accepts only 640 by 360")
        cameras = [a for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
                   if a.get_actor_label() == "Boulevard camera"]
        if len(cameras) != 1:
            raise RuntimeError("Pinned camera actor is missing")
        destination = str(Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "Boulevard-low.png")
        unreal.AutomationLibrary.take_high_res_screenshot(width, height, destination, camera=cameras[0])
        return destination

    @toolset_registry.tool_call
    @staticmethod
    def blueprint_probe(attempt: str) -> str:
        """Create a separate Blueprint, modify its graph and reopen the saved package."""
        if len(attempt) != 12 or any(c not in "0123456789abcdef" for c in attempt):
            raise ValueError("Invalid stage attempt suffix")
        name = "BP_StudioAcceptance_" + attempt
        path = "/Game/StudioAcceptance/" + name
        if unreal.EditorAssetLibrary.does_asset_exist(path):
            raise RuntimeError("Blueprint stage asset already exists")
        blueprints = unreal.BlueprintEditorLibrary
        asset = blueprints.create_blueprint_asset_with_parent(path, unreal.Actor)
        if not asset:
            raise RuntimeError("Could not create the Blueprint")
        graph = blueprints.add_function_graph(asset, "VerifySavedGraph")
        if not graph or not blueprints.compile_blueprint(asset):
            raise RuntimeError("Blueprint compile failed")
        editors = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
        if not unreal.EditorAssetLibrary.save_loaded_asset(asset, only_if_is_dirty=False):
            raise RuntimeError("Blueprint save failed")
        if not editors.open_editor_for_assets([asset]):
            raise RuntimeError("Initial Blueprint editor open failed")
        if editors.close_all_editors_for_asset(asset) < 1:
            raise RuntimeError("Blueprint editor did not close")
        reloaded, error = unreal.EditorLoadingAndSavingUtils.reload_packages(
            [asset.get_outer()], unreal.ReloadPackagesInteractionMode.ASSUME_POSITIVE)
        if not reloaded:
            raise RuntimeError("Blueprint package reload failed: " + str(error))
        reopened = unreal.EditorAssetLibrary.load_asset(path)
        if (not reopened or not blueprints.find_graph(reopened, "VerifySavedGraph")
                or not editors.open_editor_for_assets([reopened])):
            raise RuntimeError("Saved Blueprint graph could not be opened")
        result = {"asset": reopened.get_path_name(), "generated_class": reopened.generated_class().get_path_name(),
                  "graph": "VerifySavedGraph", "created": True, "compiled": True,
                  "saved": True, "reloaded": True, "reopened": True}
        unreal.log("STUDIO_BLUEPRINT_RESULT " + json.dumps(result, sort_keys=True))
        return json.dumps(result, sort_keys=True)

    @toolset_registry.tool_call
    @staticmethod
    def set_boulevard_camera_label() -> str:
        """Set the existing pinned camera's actor label through editor scripting."""
        cameras = [a for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
                   if a.get_actor_label() == "Boulevard camera"]
        if len(cameras) != 1:
            raise RuntimeError("Pinned camera actor is missing")
        cameras[0].set_actor_label("Boulevard camera")
        return cameras[0].get_actor_label()

from toolset_registry.registration import Registration
_studio_capture_registration = Registration([StudioCaptureTools])
unreal.log("STUDIO_CAPTURE_TOOLS_REGISTERED " + str(_studio_capture_registration.register()))
''')
    if os.getuid() == 0:
        shutil.chown(probe, user.pw_name, user.pw_gid)
    probe.chmod(0o600)
    init = target / "Content/Python/init_unreal.py"
    original_startup = init.read_text() if init.is_file() else ""
    startup = original_startup
    if "import studio_capture_low\n" not in startup:
        startup += "\nimport studio_capture_low\n"
    marker = "# AI Game Studio staged readiness"
    if marker not in startup:
        startup += '''
# AI Game Studio staged readiness
import pathlib
import unreal

def _studio_ready_tick(delta_seconds):
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    if world and world.get_path_name().split('.')[0] == "/Game/CloudDrive/CityCircuit":
        unreal.unregister_slate_post_tick_callback(_studio_ready_handle)
        pathlib.Path(r"''' + str(target / "Saved/studio-editor-world-ready") + '''").write_text(world.get_path_name())

_studio_ready_handle = unreal.register_slate_post_tick_callback(_studio_ready_tick)
'''
    if startup != original_startup:
        init.write_text(startup)
        if os.getuid() == 0:
            shutil.chown(init, user.pw_name, user.pw_gid)
        init.chmod(0o600)
    return target / "CloudDrive.uproject"


def restore(args, root, user, engine_state, project_state, stage):
    passed_stage(stage, "sysdeps")
    passed_stage(stage, "user")
    mount = Path("/content/drive/MyDrive").resolve(strict=True)
    engine = (mount / relative(args.engine)).resolve(strict=True)
    project = (mount / relative(args.project)).resolve(strict=True)
    if not engine.is_relative_to(mount) or not project.is_relative_to(mount):
        raise ValueError("Archive escaped the authorized Drive mount")
    if engine.stat().st_size != ENGINE_BYTES or project.stat().st_size != PROJECT_BYTES:
        raise ValueError("Unexpected pinned archive size")
    private_directory(engine_state, user)
    private_directory(project_state, user)
    project_dir = project_state / "project"
    if (project_dir / "manifest.json").is_file():
        files = verify_project_cache(project_dir)
    else:
        files = unpack_project(project, project_dir)
    stage.update("project_verified", project_sha256=PROJECT_SHA, project_files=files)
    marker = engine_state / "engine/.studio-engine-sha256"
    if not marker.is_file() or marker.read_text() != ENGINE_SHA:
        if (engine_state / "engine").exists():
            raise ValueError("Refusing to replace an unverified engine cache")
        if os.getuid() == 0:
            shutil.chown(stage.directory, user.pw_name, user.pw_gid)
            stage.directory.chmod(0o700)
        descriptor = private_file(stage.directory / "input.json", json.dumps({
            "action": "restore", "uproject": "CloudDrive/CloudDrive.uproject",
            "engine_archive": args.engine, "project_archive": args.project,
            "project_sha256": PROJECT_SHA,
        }), user)
        result = stage.directory / "restore.zip"
        env = dict(os.environ, STUDIO_INPUT=str(descriptor), STUDIO_OUTPUT=str(result),
                   STUDIO_UE_DRIVE=str(mount), STUDIO_UE_STATE=str(engine_state),
                   STUDIO_UE_USER=user.pw_name)
        # The trusted job reads Drive as root, pins both private archives, then
        # permanently drops privileges before reading project files or UE code.
        run_process(user, [sys.executable, "-B", str(args.worker)], env, stage.directory,
                    stage.directory / "restore.log", stage, args.timeout, drop_privileges=False)
        with zipfile.ZipFile(result) as archive:
            report = json.loads(archive.read("report.json"))
        if not report.get("ok"):
            raise RuntimeError(report.get("error", "Engine restore failed"))
    engine_root = engine_state / "engine"
    version = json.loads((engine_root / "Engine/Build/Build.version").read_text())
    if tuple(version.get(key) for key in ("MajorVersion", "MinorVersion", "PatchVersion")) != (5, 8, 4):
        raise ValueError("Unexpected restored engine version")
    prepare_work(project_state, user)
    return {"engine_root": str(engine_root), "project_dir": str(project_dir),
            "engine_sha256": ENGINE_SHA, "project_sha256": PROJECT_SHA, "project_files": files,
            "archive_regular_files_including_manifest": files + 1}


def mcp_request(session, method, params=None, number=0):
    with open("/proc/self/ns/net", "rb") as original, \
            open(f"/proc/{session['editor_pid']}/ns/net", "rb") as target:
        if os.fstat(target.fileno()).st_ino == os.fstat(original.fileno()).st_ino:
            raise RuntimeError("Editor control requires an isolated network namespace")
        os.setns(target.fileno(), os.CLONE_NEWNET)
        try:
            return request_loopback_mcp(session, method, params, number)
        finally:
            os.setns(original.fileno(), os.CLONE_NEWNET)


def request_loopback_mcp(session, method, params, number):
    version = session["version"]
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if method != "notifications/initialized":
        body["id"] = number
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": version}
    if session["id"]:
        headers["Mcp-Session-Id"] = session["id"]
    import http.client
    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=60)
    try:
        connection.request("POST", "/mcp", json.dumps(body), headers)
        response = connection.getresponse()
        session["id"] = response.getheader("Mcp-Session-Id") or session["id"]
        payload = response.read((8 << 20) + 1)
        if response.status not in (200, 202) or len(payload) > (8 << 20):
            raise RuntimeError("Invalid local MCP response")
        if method == "notifications/initialized":
            return None
        if payload.startswith((b"event:", b"data:")):
            lines = []
            for line in payload.splitlines():
                if line.startswith(b"data:"):
                    value = line[5:]
                    lines.append(value[1:] if value.startswith(b" ") else value)
            if not lines:
                raise RuntimeError("MCP event stream did not contain a data event")
            payload = b"\n".join(lines)
        reply = json.loads(payload)
        if reply.get("id") != number or "result" not in reply or "error" in reply:
            raise RuntimeError("MCP request failed")
        return reply["result"]
    finally:
        connection.close()


def mcp_start(pid):
    session = {"version": "2025-11-25", "id": None, "editor_pid": pid}
    result = mcp_request(session, "initialize", {"protocolVersion": session["version"], "capabilities": {},
                                                "clientInfo": {"name": "ue5-staged-acceptance", "version": "1"}}, 1)
    session["version"] = result["protocolVersion"]
    mcp_request(session, "notifications/initialized")
    return session


def mcp_call(session, name, arguments=None):
    result = mcp_request(session, "tools/call", {"name": name, "arguments": arguments or {}}, 2)
    if result.get("isError"):
        raise RuntimeError("MCP tool returned an error")
    return result


def project_call(session, tool, arguments=None):
    toolset = ("studio_capture_low.StudioCaptureTools" if tool in (
        "capture_low", "set_boulevard_camera_label", "blueprint_probe"
    ) else "cloud_drive_tools.DrivingLabTools")
    result = mcp_call(session, "call_tool", {"toolset_name": toolset,
                                            "tool_name": tool, "arguments": arguments or {}})
    content = result.get("content", [])
    if len(content) != 1 or content[0].get("type") != "text":
        raise RuntimeError("Unexpected project tool response")
    return json.loads(content[0]["text"])["returnValue"]


def editor_ready(stage, engine_state, args):
    editor_dir = latest_stage(stage, "editor")
    descriptor = json.loads((editor_dir / "command.json").read_text())
    pid = descriptor["pid"]
    process = Path("/proc", str(pid))
    exe = engine_state / "engine/Engine/Binaries/Linux/UnrealEditor"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if descriptor.get("boot_id") != boot:
        raise RuntimeError("The editor receipt belongs to a different cloud instance")
    if (not process.exists() or process.joinpath("exe").resolve() != exe
            or process.stat().st_uid != pwd.getpwnam("ue5lab").pw_uid):
        raise RuntimeError("The editor launched by the editor stage is no longer running")
    outcome_path = editor_dir / "editor-exit.json"
    outcome = json.loads(outcome_path.read_text())
    if outcome.get("state") != "running" or outcome.get("pid") != pid:
        raise RuntimeError("The supervised editor has exited")
    network = os.readlink(process / "ns/net")
    if (network != descriptor.get("network_namespace") or network != outcome.get("network_namespace")
            or network == os.readlink("/proc/self/ns/net")):
        raise RuntimeError("The editor namespace no longer matches its private launch receipt")
    supervisor = Path("/proc", str(outcome.get("supervisor_pid")))
    if (not supervisor.is_dir() or supervisor.stat().st_uid != pwd.getpwnam("ue5lab").pw_uid
            or os.getpgid(outcome["supervisor_pid"]) != outcome["supervisor_pid"]
            or os.getpgid(pid) != outcome.get("pgid")):
        raise RuntimeError("The editor supervisor is not the expected worker process")
    log = editor_dir / "editor.log"
    text = log.read_text(errors="replace")
    if "R4_DRIVING_TOOLSET_REGISTERED True" not in text or not socket_owned(pid):
        raise RuntimeError("Editor has not registered its owned MCP tools")
    if not (Path(descriptor["project"]).parent / "Saved/studio-editor-world-ready").is_file():
        raise RuntimeError("Editor has not ticked the requested map into its editable world")
    user = pwd.getpwnam("ue5lab")
    env = graphics_environment(environment(user, args.gpu, args.run_id, engine_state), engine_state, user)
    proof = hardware_proof(args.run_id, args.gpu, env, user)
    verify_selected_gpu(text, proof)
    session = mcp_start(pid)
    if project_call(session, "drive_sample") != "no PIE world":
        raise RuntimeError("Editor is not in its initial edit state")
    stage.update("editor_attached", editor_pid=pid, gpu=proof["vk_name"], hardware_proof=proof)
    return session, descriptor


def root_for(stage):
    return stage.directory.parents[1] if stage.directory.parent.name == "attempts" else stage.directory.parents[2]


def latest_stage(stage, name):
    parent = root_for(stage) / "stages" / name
    latest = json.loads((parent / "latest.json").read_text())["attempt"]
    return parent / latest


def passed_stage(stage, name):
    parent = root_for(stage) / "stages" / name
    receipt = json.loads((parent / "passed.json").read_text())
    directory = parent / receipt["attempt"]
    record = json.loads((directory / "status.json").read_text())
    if (record.get("status") != "passed" or record.get("stage") != name
            or record.get("boot_id") != receipt.get("boot_id")
            or record.get("boot_id") != Path("/proc/sys/kernel/random/boot_id").read_text().strip()):
        raise ValueError(f"The {name} receipt is not valid on this instance")
    return directory, record


def socket_owned(pid):
    inodes = set()
    for descriptor in Path("/proc", str(pid), "fd").iterdir():
        try:
            match = re.fullmatch(r"socket:\[(\d+)\]", os.readlink(descriptor))
        except FileNotFoundError:
            continue
        if match:
            inodes.add(match.group(1))
    listeners = []
    for protocol in ("tcp", "tcp6"):
        path = Path("/proc", str(pid), "net", protocol)
        if path.is_file():
            for line in path.read_text().splitlines()[1:]:
                fields = line.split()
                if fields[3] == "0A" and int(fields[1].split(":")[1], 16) == 8000:
                    listeners.append((fields[1].split(":")[0], fields[9]))
    return bool(listeners) and all(host in ("0100007F", "00000000000000000000000001000000",
                                           "0000000000000000FFFF00000100007F") and inode in inodes
                                  for host, inode in listeners)


def editor_stage(args, root, user, engine_state, project_state, stage):
    passed_stage(stage, "restore")
    passed_stage(stage, "user")
    project = prepare_work(project_state, user)
    existing = [path for path in Path("/proc").glob("[0-9]*/exe")
                if path.exists() and path.resolve() == engine_state / "engine/Engine/Binaries/Linux/UnrealEditor"]
    if existing:
        raise RuntimeError("An editor from this verified engine is already running")
    executable = engine_state / "engine/Engine/Binaries/Linux/UnrealEditor"
    if (engine_state / "engine/.studio-engine-sha256").read_text().strip() != ENGINE_SHA:
        raise ValueError("Verified engine is unavailable")
    env = graphics_environment(environment(user, args.gpu, args.run_id, engine_state), engine_state, user)
    proof = hardware_proof(args.run_id, args.gpu, env, user)
    ddc = prepare_project_ddc(engine_state, project_state, env, user)
    command = [executable, project, MAP, "-vulkan", "-RenderOffScreen", "-Unattended", "-NoSplash",
               "-nosound", "-NoLiveCoding", f"-ResX={args.width}", f"-ResY={args.height}", "-ForceRes",
               "-ModelContextProtocolStartServer", "-stdout", "-FullStdOutLogOutput"]
    runtime = stage.directory / "editor-runtime"
    runtime.mkdir(mode=0o700)
    shutil.chown(stage.directory, user.pw_name, user.pw_gid)
    shutil.chown(runtime, user.pw_name, user.pw_gid)
    editor_exit = stage.directory / "editor-exit.json"
    ready = Path(project).parent / "Saved/studio-editor-world-ready"
    ready.unlink(missing_ok=True)
    record = launch(list(map(str, command)), project.parent, editor_exit,
                    stage.directory / "editor.log", user=user.pw_name, env=env, private_network=True)
    stage.update("editor_spawned", **record)
    atomic_json(stage.directory / "command.json", {
        "pid": record["pid"], "width": args.width, "height": args.height,
        "project": str(project), "tool": args.tool, "run_id": args.run_id,
        "network_namespace": record["network_namespace"],
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
    })
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        terminal = json.loads(editor_exit.read_text())
        if terminal.get("state") == "exited":
            raise RuntimeError("Editor exited during startup with return code " + str(terminal.get("returncode")))
        text = (stage.directory / "editor.log").read_text(errors="replace")
        if "R4_DRIVING_TOOLSET_REGISTERED True" in text and socket_owned(record["pid"]):
            if ready.is_file():
                verify_selected_gpu(text, proof)
                stage.update("editor_ready", gpu=proof["vk_name"], hardware_proof=proof,
                             resources=resource_sample(engine_state, project_state))
                break
        stage.update("editor_starting", editor_pid=record["pid"],
                     log=read_private_log(stage.directory / "editor.log"),
                     resources=resource_sample(engine_state, project_state))
        time.sleep(5)
    else:
        raise TimeoutError("Editor did not reach the owned MCP-ready state")
    # Readiness belongs to this editor receipt. Later control stages revalidate it.
    return {"editor_pid": record["pid"], "width": args.width, "height": args.height,
            "tool": args.tool, "ddc": ddc, "gpu": proof["vk_name"],
            "result": "owned editor ready with MCP and verified Vulkan hardware"}


def wait_for_frame(stage, pid, log, frame, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not Path("/proc", str(pid)).exists():
            raise RuntimeError("Editor exited before screenshot completion; inspect the supervisor terminal record")
        if frame.is_file():
            return
        stage.update("capture_waiting", editor_pid=pid, log=read_private_log(log))
        time.sleep(2)
    raise TimeoutError("Editor screenshot did not arrive before the stage deadline")


def png_info(path, width, height):
    import struct
    import zlib
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Missing PNG")
    offset = 8
    compressed = []
    dimensions = None
    channels = None
    while offset + 12 <= len(data):
        size, kind = struct.unpack(">I4s", data[offset:offset + 8])
        chunk = data[offset + 8:offset + 8 + size]
        checksum = int.from_bytes(data[offset + 8 + size:offset + 12 + size], "big")
        if len(chunk) != size or zlib.crc32(kind + chunk) != checksum:
            raise ValueError("Invalid PNG chunk")
        if kind == b"IHDR":
            dimensions = struct.unpack(">II", chunk[:8])
            if chunk[9] not in (2, 6) or chunk[8] != 8 or chunk[10:] != b"\0\0\0":
                raise ValueError("Unsupported PNG format")
            channels = 3 if chunk[9] == 2 else 4
        if kind == b"IDAT":
            compressed.append(chunk)
        offset += 12 + size
        if kind == b"IEND":
            if size != 0:
                raise ValueError("Invalid PNG terminator")
            break
    if dimensions != (width, height) or not compressed or offset != len(data) or channels is None:
        raise ValueError("Screenshot dimensions or structure mismatch")
    decompressor = zlib.decompressobj()
    row = width * channels + 1
    raw = decompressor.decompress(b"".join(compressed), height * row + 1)
    if (len(raw) != height * row or not decompressor.eof or decompressor.unused_data
            or decompressor.unconsumed_tail or any(raw[y * row] > 4 for y in range(height))):
        raise ValueError("Unexpected PNG encoding")
    return {"width": width, "height": height, "bytes": len(data), "sha256": sha256(path),
            "visual_quality": "not human reviewed"}


def capture_via_tool(session, tool, path, width, height):
    # Both tools belong to the pinned project, including the small resolution probe.
    returned = project_call(session, tool)
    if Path(returned).resolve() != path.resolve():
        raise ValueError("Unexpected editor screenshot path")
    return returned


def wait_registered(stage, pid, log, marker, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not Path("/proc", str(pid)).exists():
            raise RuntimeError("Editor exited before the requested tool was registered")
        if marker in log.read_text(errors="replace") and socket_owned(pid):
            return
        stage.update("editor_waiting", editor_pid=pid, waiting_for=marker,
                     log=read_private_log(log))
        time.sleep(2)
    raise TimeoutError("Editor did not register the requested project tool")


def screenshot_stage(args, root, user, engine_state, project_state, stage):
    session, descriptor = editor_ready(stage, engine_state, args)
    width, height = descriptor["width"], descriptor["height"]
    project = project_state / "work/CloudDrive"
    expected_tool = "capture_low" if stage.name == "screenshot-low" else "capture_boulevard"
    if descriptor.get("tool") != expected_tool:
        raise ValueError("Restart the editor with the matching screenshot tool")
    if descriptor["run_id"] != args.run_id:
        raise ValueError("Editor receipt does not belong to this workspace")
    if expected_tool == "capture_boulevard":
        path = project / "Saved/Boulevard.png"
    else:
        path = project / "Saved/Boulevard-low.png"
        wait_registered(stage, descriptor["pid"], latest_stage(stage, "editor") / "editor.log",
                        "STUDIO_CAPTURE_TOOLS_REGISTERED True", args.timeout)
    path.unlink(missing_ok=True)
    capture_via_tool(session, expected_tool, path, width, height)
    wait_for_frame(stage, descriptor["pid"], latest_stage(stage, "editor") / "editor.log", path, args.timeout)
    info = png_info(path, width, height)
    shutil.copyfile(path, stage.directory / "frame.png")
    return {"frame": info, "gpu": stage.record["gpu"], "project_tool": expected_tool,
            "frame_path": str(stage.directory / "frame.png")}


def editor_control_stage(args, root, user, engine_state, project_state, stage):
    """Verify generic MCP discovery separately from project screenshot or PIE."""
    session, descriptor = editor_ready(stage, engine_state, args)
    tools = mcp_request(session, "tools/list", number=3).get("tools", [])
    names = {tool.get("name") for tool in tools}
    if not {"list_toolsets", "describe_toolset", "call_tool"} <= names:
        raise RuntimeError("Official editor MCP tools are not available")
    return {"tools": sorted(names), "editor_pid": descriptor["pid"],
            "gpu": stage.record["gpu"], "edit_state": True}


def collect_result(stage, result, receipt):
    """Publish one self-contained stage result in the owner workspace root."""
    name = stage.name + "-" + stage.directory.name + ".zip"
    output = root_for(stage) / name
    artifacts = {}
    for filename in ("frame.png", "blueprint.uasset", "editor.log", "process.log", "compile.log", "package.log", "game.log",
                     "sysdeps.log", "sysdeps-apt.log", "sysdeps-dotnet.log",
                     "receipt.json", "command.json", "exit.json", "editor-exit.json"):
        path = stage.directory / filename
        if path.is_file():
            artifacts[filename] = path
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr("status.json", json.dumps(receipt, indent=2, sort_keys=True))
        for filename, path in artifacts.items():
            archive.write(path, filename)
    result["result_archive"] = {"artifact": name, "sha256": sha256(output),
                                "bytes": output.stat().st_size}
    return result


def blueprint_stage(args, root, user, engine_state, project_state, stage):
    session, descriptor = editor_ready(stage, engine_state, args)
    attempt = stage.directory.name
    name = "BP_StudioAcceptance_" + attempt
    reply = json.loads(project_call(session, "blueprint_probe", {"attempt": attempt}))
    expected = "/Game/StudioAcceptance/" + name + "." + name
    if (reply.get("asset") != expected or reply.get("graph") != "VerifySavedGraph"
            or reply.get("generated_class") != expected + "_C"
            or not all(reply.get(key) is True for key in ("created", "compiled", "saved", "reloaded", "reopened"))):
        raise RuntimeError("Blueprint creation, modification or reopening was not verified")
    saved = Path(descriptor["project"]).parent / "Content/StudioAcceptance" / (name + ".uasset")
    if not saved.is_file() or not saved.stat().st_size:
        raise RuntimeError("Blueprint package was not written")
    output = stage.directory / "blueprint.uasset"
    shutil.copyfile(saved, output)
    return {"blueprint": reply, "artifact": {"bytes": output.stat().st_size, "sha256": sha256(output)},
            "gpu": stage.record["gpu"]}


def pie_stage(args, root, user, engine_state, project_state, stage):
    session, descriptor = editor_ready(stage, engine_state, args)
    if project_call(session, "start_drive") != "Play in Editor requested":
        raise RuntimeError("PIE start was not acknowledged")
    started = time.monotonic()
    try:
        deadline = started + min(90, args.timeout)
        while time.monotonic() < deadline:
            value = project_call(session, "drive_sample")
            if value not in ("no PIE world", "no wheeled vehicle"):
                first = json.loads(value)
                break
            stage.update("pie_waiting")
            time.sleep(1)
        else:
            raise TimeoutError("No PIE vehicle was observed")
        time.sleep(4)
        second = json.loads(project_call(session, "drive_sample"))
        if first["world"] != second["world"] or not re.fullmatch(
                r"/Game/CloudDrive/UEDPIE_\d+_CityCircuit\.CityCircuit", first["world"]):
            raise RuntimeError("Samples are not from one CityCircuit PIE world")
        if first["car"] != second["car"]:
            raise RuntimeError("PIE vehicle identity changed")
        distance = ((second["position_cm"][0] - first["position_cm"][0]) ** 2 +
                    (second["position_cm"][1] - first["position_cm"][1]) ** 2) ** 0.5
        if distance < 100 or second["forward_speed"] < 50:
            raise RuntimeError("PIE did not demonstrate actual vehicle movement")
        result = {"world": first["world"], "car": first["car"], "samples": [first, second],
                  "delta_xy_cm": distance}
    finally:
        if project_call(session, "end_drive") != "PIE end requested":
            raise RuntimeError("PIE end was not acknowledged")
    if project_call(session, "drive_sample") != "no PIE world":
        raise RuntimeError("Editor did not return to edit state")
    return {"pie": result, "pie_ended": True, "seconds": time.monotonic() - started,
            "gpu": stage.record["gpu"]}


def prepare_native_project(project_state, user, reset=False):
    work = private_directory(project_state / "work", user)
    target = work / "UE5ColabSmoke"
    if reset or not target.is_dir():
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(project_state / "project/UE5ColabSmoke", target)
        if reset:
            configure_native_project(target)
        if os.getuid() == 0:
            subprocess.run(["chown", "-R", f"{user.pw_uid}:{user.pw_gid}", str(target)], check=True)
    return target


def ubt_actions(path):
    text = path.read_text(errors="replace")
    actions = re.findall(r"^\s*\[\d+/\d+\]\s+(Compile|Link|WriteMetadata)(?:\s+\[[^\]]+\])?\s+(.+)", text, re.M)
    actions = [(kind, re.sub(r"\s+\[NoUba\]\s*$", "", value).strip())
               for kind, value in actions]
    return {"elapsed_log": read_private_log(path),
            "compile_actions": sum(kind == "Compile" for kind, _ in actions),
            "link_actions": sum(kind == "Link" for kind, _ in actions),
            "target_up_to_date": bool(re.search(r"\bTarget is up to date\b", text, re.I)),
            "actions": [{"kind": kind, "value": value} for kind, value in actions]}


def configure_native_project(source):
    """Apply the fixed C++ fixture settings from the successful Round 4 recipe."""
    descriptor = source / "UE5ColabSmoke.uproject"
    data = json.loads(descriptor.read_text(encoding="utf-8-sig"))
    plugins = data.setdefault("Plugins", [])
    if not any(row.get("Name") == "ChaosVehiclesPlugin" for row in plugins):
        plugins.append({"Name": "ChaosVehiclesPlugin", "Enabled": True})
        descriptor.write_text(json.dumps(data, indent=2))
    # The pinned native fixture already contains assets. Overlay the verified
    # editor fixture on this disposable copy and retain its native-only assets.
    shutil.copytree(source.parent / "CloudDrive/Content", source / "Content", dirs_exist_ok=True)
    with (source / "Config/DefaultEngine.ini").open("a") as stream:
        stream.write("\n[/Script/EngineSettings.GameMapsSettings]\nGameDefaultMap=" + MAP
                     + "\nGlobalDefaultGameMode=/Script/UE5ColabSmoke.ColabSmokeGameMode\n")
    disable_crash_upload(source / "Config/DefaultEngine.ini")


def disable_crash_upload(config):
    settings = "\n[CrashReportClient]\nbAgreeToCrashUpload=false\nbSendUnattendedBugReports=false\n"
    if not config.is_file() or settings not in config.read_text():
        with config.open("a") as stream:
            stream.write(settings)


def compile_stage(args, root, user, engine_state, project_state, stage):
    passed_stage(stage, "restore")
    passed_stage(stage, "user")
    source = project_state / "work/UE5ColabSmoke/Source/UE5ColabSmoke/UE5ColabSmoke.cpp"
    _, unchanged_record = passed_stage(stage, "compile-unchanged")
    unchanged = unchanged_record["result"]
    baseline = unchanged["source_sha256"]
    if sha256(source) != baseline or str(source.parents[2]) != unchanged["project"]:
        raise RuntimeError("The edited compile source differs from the verified no-op build")
    cold_actions = None
    try:
        _, cold_record = passed_stage(stage, "compile-cold")
    except FileNotFoundError:
        passed_stage(stage, "cache-restore")
    else:
        cold = cold_record["result"]
        if (cold["source_tree_sha256"] != unchanged["source_tree_sha256"]
                or cold["source_sha256"] != baseline or cold["project"] != unchanged["project"]):
            raise RuntimeError("The cold and unchanged compile receipts differ")
        cold_actions = cold["receipt"]["compile_actions"]
    env = environment(user, args.gpu, args.run_id, engine_state)
    log = stage.directory / "compile.log"
    sdk = check_sdk(engine_state / "engine", env, log)
    prepare_project_ddc(engine_state, project_state, env, user)
    with source.open("ab") as stream:
        stream.write(b"\n// AI Game Studio staged incremental compile.\n")
    command = [engine_state / "engine/Engine/Build/BatchFiles/Linux/Build.sh", "UE5ColabSmokeEditor",
               "Linux", "Development", source.parents[2] / "UE5ColabSmoke.uproject",
               "-NoUBA", "-MaxParallelActions=3"]
    started = time.monotonic()
    run_process(user, command, env, source.parents[2], log, stage, args.timeout, private_network=True)
    receipt = ubt_actions(log)
    receipt.update(elapsed_s=time.monotonic() - started, source_sha256=sha256(source),
                   compiled_changed_source=any(item["kind"] == "Compile" and Path(item["value"]).name == source.name
                                                for item in receipt["actions"]))
    (stage.directory / "receipt.json").write_text(json.dumps(receipt, indent=2))
    if (receipt["compile_actions"] != 1 or not receipt["compiled_changed_source"]
            or receipt["source_sha256"] == baseline
            or (cold_actions is not None and receipt["compile_actions"] >= cold_actions)):
        raise RuntimeError("Edited build did not recompile exactly the expected source file")
    return {"phase": "edited", "receipt": receipt, "sdk": sdk, "project": str(source.parents[2])}


def compile_base_stage(args, root, user, engine_state, project_state, stage, phase):
    passed_stage(stage, "restore")
    passed_stage(stage, "user")
    source = prepare_native_project(project_state, user, reset=phase == "cold")
    env = environment(user, args.gpu, args.run_id, engine_state)
    log = stage.directory / "compile.log"
    sdk = check_sdk(engine_state / "engine", env, log)
    prepare_project_ddc(engine_state, project_state, env, user)
    project = source / "UE5ColabSmoke.uproject"
    source_file = source / "Source/UE5ColabSmoke/UE5ColabSmoke.cpp"
    command = [engine_state / "engine/Engine/Build/BatchFiles/Linux/Build.sh", "UE5ColabSmokeEditor",
               "Linux", "Development", project, "-NoUBA", "-MaxParallelActions=3"]
    started = time.monotonic()
    run_process(user, command, env, source, log, stage, args.timeout, private_network=True)
    receipt = ubt_actions(log)
    receipt.update(elapsed_s=time.monotonic() - started, source_sha256=sha256(source_file),
                   compiled_changed_source=any(item["kind"] == "Compile" and Path(item["value"]).name == source_file.name
                                                for item in receipt["actions"]))
    if phase == "cold" and not receipt["compiled_changed_source"]:
        raise RuntimeError("Cold UBT build did not compile the specified source")
    if phase == "unchanged" and (receipt["compile_actions"] or receipt["link_actions"] or not receipt["target_up_to_date"]):
        raise RuntimeError("Unchanged UBT build was not a no-op")
    (stage.directory / "receipt.json").write_text(json.dumps(receipt, indent=2))
    tree = hashlib.sha256()
    for path in sorted((source / "Source").rglob("*")):
        if path.is_file():
            tree.update(path.relative_to(source).as_posix().encode() + b"\0" + sha256(path).encode())
    return {"phase": phase, "receipt": receipt, "sdk": sdk, "project": str(source),
            "source_sha256": sha256(source_file), "source_tree_sha256": tree.hexdigest()}


def package_stage(args, root, user, engine_state, project_state, stage):
    passed_stage(stage, "restore")
    passed_stage(stage, "user")
    source = prepare_native_project(project_state, user)
    env = environment(user, args.gpu, args.run_id, engine_state)
    log = stage.directory / "package.log"
    sdk = check_sdk(engine_state / "engine", env, log)
    _, edited = passed_stage(stage, "compile-edited")
    if edited["result"].get("project") != str(source):
        raise ValueError("Package must use the project from the edited compile")
    prepare_project_ddc(engine_state, project_state, env, user)
    build = engine_state / "engine/Engine/Build/BatchFiles"
    project = source / "UE5ColabSmoke.uproject"
    for target in ("UE5ColabSmokeEditor", "UE5ColabSmoke"):
        run_process(user, [build / "Linux/Build.sh", target, "Linux", "Development", project,
                           "-NoUBA", "-MaxParallelActions=3"], env, source, log, stage, args.timeout,
                    private_network=True)
    output = stage.directory / "package"
    private_directory(stage.directory, user)
    private_directory(output, user)
    run_process(user, [build / "RunUAT.sh", "BuildCookRun", f"-project={project}", "-target=UE5ColabSmoke",
                       "-platform=Linux", "-clientconfig=Development", "-skipbuild", "-nocompileeditor",
                       "-cook", "-AdditionalCookerOptions=-CookProcessCount=1", f"-map={MAP}",
                       "-stage", "-pak", "-package", "-archive", f"-archivedirectory={output}",
                       "-noP4", "-unattended", "-utf8output"], env, source, log, stage, args.timeout,
                private_network=True)
    files = [path for path in output.rglob("*") if path.is_file()]
    if not any(path.suffix == ".pak" and path.stat().st_size for path in files) or not any(
            path.name in ("UE5ColabSmoke", "UE5ColabSmoke-Linux-Development") and path.read_bytes()[:4] == b"\x7fELF" for path in files):
        raise RuntimeError("Packaged ELF or cooked PAK is missing")
    # The package is normally larger than the owner CLI's 32 MiB single-file
    # transfer. Chunked fetch is provided by the staged controller.
    result = stage.directory / "package.zip"
    with zipfile.ZipFile(result, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for path in files:
            archive.write(path, "package/" + path.relative_to(output).as_posix())
    return {"target": "UE5ColabSmoke", "map": MAP, "package_files": len(files),
            "result_zip_sha256": sha256(result), "result_zip": str(result), "sdk": sdk}


def game_stage(args, root, user, engine_state, project_state, stage):
    passed_stage(stage, "user")
    stage.update("worker_network_protected", worker_network=verify_standalone_network_guard(user))
    private_directory(engine_state, user)
    private_directory(project_state, user)
    if args.build_archive:
        package = restore_game_archive(args, stage)
        expected = args.build_sha256
    else:
        package_dir, package_record = passed_stage(stage, "package")
        package = package_dir / "package.zip"
        expected = package_record["result"]["result_zip_sha256"]
    package_sha = sha256(package)
    if package_sha != expected:
        raise ValueError("Packaged archive differs from the passed package receipt")
    extracted = project_state / ("packaged-" + package_sha)
    if not os.path.lexists(extracted):
        with tempfile.TemporaryDirectory(prefix="packaged-", dir=project_state) as directory:
            staging = Path(directory) / "image"
            staging.mkdir(mode=0o700)
            with zipfile.ZipFile(package) as archive:
                for member in archive.infolist():
                    target = staging / relative(member.filename)
                    if member.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(member) as inp, target.open("xb") as out:
                            shutil.copyfileobj(inp, out)
                        if member.external_attr >> 16 & 0o111:
                            target.chmod(0o700)
            subprocess.run(["chown", "-R", f"{user.pw_uid}:{user.pw_gid}", str(staging)],
                           check=True, timeout=30)
            staging.rename(extracted)
    private_directory(extracted, user)
    launchers = list(extracted.glob("package/*/UE5ColabSmoke.sh"))
    if len(launchers) != 1:
        raise ValueError("Expected the packaged Linux launcher")
    launcher = launchers[0]
    binary = launcher.parent / "UE5ColabSmoke/Binaries/Linux/UE5ColabSmoke"
    with binary.open("rb") as stream:
        if stream.read(4) != b"\x7fELF":
            raise ValueError("Expected the packaged Linux ELF")
    env = graphics_environment(environment(user, args.gpu, args.run_id, engine_state), engine_state, user)
    proof = hardware_proof(args.run_id, args.gpu, env, user)
    log = stage.directory / "game.log"
    launch_time = time.time()
    run_process(user, [launcher, MAP, "-vulkan", "-RenderOffScreen", "-nosound", "-unattended", "-NoMessaging",
                       "-ForceRes", "-ResX=1920", "-ResY=1080", "-CloudDriveBenchmark", "-stdout",
                       "-FullStdOutLogOutput"], env, launcher.parent, log, stage, args.timeout,
                block_network=True)
    text = log.read_text(errors="replace")
    verify_selected_gpu(text, proof)
    match = re.findall(r"LogColabSmoke: Display: DRIVE_BENCH pawn=(\S+) throttle=(\d+) distance_cm=([\d.]+) frames=(\d+) seconds=([\d.]+) fps=([\d.]+)", text)
    if (len(match) != 1 or "LogExit: Exiting." not in text
            or not re.search(r"LogColabSmoke: Display: COLAB_SMOKE_START_PLAY map=CityCircuit(?:\s|$)", text)
            or "Benchmark timeout" in text):
        raise RuntimeError("Packaged game did not complete its benchmark")
    pawn, throttle, distance, frames, seconds, fps = match[0]
    if (throttle != "1" or float(distance) < 100 or int(frames) < 10
            or not 9.9 <= float(seconds) <= 90 or float(fps) <= 0
            or abs(int(frames) / float(seconds) - float(fps)) > max(1, float(fps) * .03)):
        raise RuntimeError("Packaged game benchmark result is invalid")
    result = {"benchmark": {"pawn": pawn, "distance_cm": float(distance), "frames": int(frames),
                            "seconds": float(seconds), "fps": float(fps)}, "gpu": proof["vk_name"],
              "package_sha256": package_sha, "source": "private_drive" if args.build_archive else "workspace",
              "log": read_private_log(log)}
    frames_found = [path for directory in (launcher.parent, Path(env["HOME"]))
                    for path in directory.rglob("DriveGame.png") if path.is_file()
                    and not path.is_symlink() and path.stat().st_mtime >= launch_time - 1]
    if len(frames_found) == 1:
        try:
            result["frame"] = png_info(frames_found[0], 1920, 1080)
            shutil.copyfile(frames_found[0], stage.directory / "frame.png")
        except ValueError as exc:
            result["frame_error"] = str(exc)
    return result


def restore_game_archive(args, stage):
    started = time.monotonic()
    drive = Path("/content/drive/MyDrive").resolve(strict=True)
    source = (drive / relative(args.build_archive)).resolve(strict=True)
    if (not os.path.ismount("/content/drive") or not source.is_relative_to(drive)
            or not source.is_file() or source.stat().st_size != args.build_size):
        raise ValueError("Expected the pinned build on the verified private Drive mount")
    destination = stage.directory / "drive-package.zip"
    checksum = hashlib.sha256()
    with source.open("rb") as stream, destination.open("xb") as output:
        copied = 0
        while block := stream.read(8 << 20):
            output.write(block)
            checksum.update(block)
            copied += len(block)
    if copied != args.build_size or checksum.hexdigest() != args.build_sha256:
        destination.unlink()
        raise ValueError("Restored build size or SHA-256 mismatch")
    stage.update("drive_build_verified", package_bytes=copied, package_sha256=args.build_sha256,
                 package_restore_seconds=round(time.monotonic() - started, 3))
    return destination


def development_cache(args, user, engine_state, project_state, stage):
    import dev_cache

    passed_stage(stage, "restore")
    env = environment(user, args.gpu, args.run_id, engine_state)
    distro = platform.freedesktop_os_release()
    dotnet = subprocess.check_output(["/usr/bin/dotnet", "--version"], env=env,
                                     text=True, timeout=20).strip()
    native = project_state / "work/UE5ColabSmoke"
    scope = prepare_project_ddc(engine_state, project_state, env, user)["scope"]
    ddc = engine_state / ("ddc-" + scope) / "FilesystemDDC"
    identity = {"engine_sha256": ENGINE_SHA, "project_sha256": PROJECT_SHA,
                "architecture": platform.machine(), "os": [distro["ID"], distro["VERSION_ID"]],
                "gpu": args.gpu, "sdk": dotnet, "native_path": str(native), "ddc_scope": scope}
    drive = Path("/content/drive/MyDrive").resolve(strict=True)
    if not os.path.ismount("/content/drive"):
        raise ValueError("Development cache requires the authorized Drive mount")
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="ue-dev-cache-", dir=engine_state) as work:
        scratch = Path(work)
        local = scratch / "cache.tgz"
        if stage.name == "cache-save":
            if not any((root_for(stage) / "stages" / phase / "passed.json").is_file()
                       for phase in ("compile-cold", "compile-unchanged", "compile-edited")):
                raise ValueError("Run a verified native build before saving its cache")
            inventory = dev_cache.build(local, identity, native, ddc, Path(env["HOME"]))
            checksum = sha256(local)
            output = (drive / relative(args.output)).resolve()
            if not output.is_relative_to(drive):
                raise ValueError("Development cache destination escaped the mount")
            output.mkdir(parents=True, exist_ok=True)
            target = output / ("UE5-development-" + checksum + ".tgz")
            if not os.path.lexists(target):
                partial = output / ("." + target.name + "." + stage.directory.name + ".partial")
                with local.open("rb") as source, partial.open("xb") as dest:
                    shutil.copyfileobj(source, dest, 8 << 20)
                    dest.flush()
                    os.fsync(dest.fileno())
                if sha256(partial) != checksum or os.path.lexists(target):
                    raise RuntimeError("Cannot publish the verified development cache")
                partial.rename(target)
            if target.is_symlink() or sha256(target) != checksum:
                raise RuntimeError("Development cache readback failed")
            return {"archive": target.relative_to(drive).as_posix(), "sha256": checksum,
                    "files": len(inventory), "bytes": local.stat().st_size,
                    "seconds": round(time.monotonic() - began, 3), "identity": identity}

        source = (drive / relative(args.cache_archive)).resolve(strict=True)
        if (not source.is_relative_to(drive) or not source.is_file()
                or not 0 < source.stat().st_size <= dev_cache.MAX_BYTES):
            raise ValueError("Expected a pinned cache file on private Drive")
        with source.open("rb") as inp, local.open("xb") as dest:
            shutil.copyfileobj(inp, dest, 8 << 20)
        if sha256(local) != args.cache_sha256:
            raise ValueError("Development cache archive SHA-256 mismatch")
        stage.update("cache_archive_verified", cache_bytes=local.stat().st_size)
        staging = scratch / "restore"
        staging.mkdir()
        inventory = dev_cache.extract(local, staging, identity)
        result = dev_cache.publish_restored(staging, native, ddc, user, Path(env["HOME"]))
    return dict(result, files=len(inventory), sha256=args.cache_sha256,
                seconds=round(time.monotonic() - began, 3), identity=identity)


def persist_stage(args, root, user, engine_state, project_state, stage):
    passed_stage(stage, "restore")
    mount = Path("/content/drive/MyDrive").resolve(strict=True)
    output = (mount / relative(args.output)).resolve()
    if not output.is_relative_to(mount):
        raise ValueError("Persist destination escaped the authorized mount")
    project = project_state / "work"
    if not project.is_dir():
        raise ValueError("No staged project to persist")
    destination = output / "CityCircuit-staged.tgz"
    temporary = root / "CityCircuit-staged.tgz.tmp"
    files = []
    for name in ("CloudDrive", "UE5ColabSmoke"):
        base = project / name
        for path in base.rglob("*"):
            if path.is_file() and not path.is_symlink() and not any(part in (
                    "Saved", "Intermediate", "Binaries", "DerivedDataCache", "__pycache__") for part in path.relative_to(base).parts):
                files.append(path)
    manifest = {"engine_zip_sha256": ENGINE_SHA, "source_project_sha256": PROJECT_SHA,
                "files": {path.relative_to(project).as_posix(): sha256(path) for path in files}}
    descriptor = root / "staged-manifest.json"
    descriptor.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    with tarfile.open(temporary, "w:gz", compresslevel=2) as archive:
        for path in sorted(files):
            archive.add(path, arcname=path.relative_to(project).as_posix(), recursive=False)
        archive.add(descriptor, arcname="manifest.json", recursive=False)
    checksum = sha256(temporary)
    if destination.is_file() and not destination.is_symlink() and sha256(destination) == checksum:
        temporary.unlink()
        return {"destination": str(destination), "deduplicated": True, "sha256": checksum,
                "files": len(files)}
    if os.path.lexists(destination):
        raise FileExistsError("A different persisted project already exists at this destination")
    output.mkdir(parents=True, exist_ok=True)
    staged = root / "CityCircuit-staged.tgz.upload"
    temporary.replace(staged)
    with staged.open("rb") as source, destination.open("xb") as target:
        shutil.copyfileobj(source, target)
        target.flush()
        os.fsync(target.fileno())
    if sha256(destination) != checksum:
        raise RuntimeError("Persisted project checksum mismatch")
    staged.unlink()
    return {"destination": str(destination), "deduplicated": False, "sha256": checksum,
            "files": len(files), "scope": "project source/config/content; fixed engine and original DDC archives reused"}


def execute(args):
    if os.getuid() != 0 or not sys.platform.startswith("linux"):
        raise RuntimeError("Run inside the owned Linux Colab workspace as root")
    if not re.fullmatch(r"[0-9a-f]{32}", args.run_id):
        raise ValueError("Invalid owned workspace ID")
    if args.gpu not in ("L4", "T4"):
        raise ValueError("Unsupported booked GPU")
    root = Path("/content") / ("studio-" + args.run_id)
    user = pwd.getpwnam("ue5lab") if args.stage not in ("user", "sysdeps") else None
    engine_state = Path("/var/tmp") / ("studio-ue-" + str(user.pw_uid)) if user is not None else None
    # UBT retains absolute paths. Use the same project location across fresh leases
    # with matching engine and worker identity so a restored cache can be reused.
    project_state = engine_state / "project-state" if engine_state else None
    if args.stage in ("status", "stop"):
        return utility(args, root)
    stage = Stage(root, args.stage, attempt=args.attempt)
    try:
        with (root / "stage-execution.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.stage == "user":
                result = user_stage(root, stage)
                user = pwd.getpwnam("ue5lab")
            elif args.stage == "sysdeps":
                result = sysdeps_stage(args, root, stage)
            elif args.stage == "restore":
                passed_stage(stage, "user")
                result = restore(args, root, user, engine_state, project_state, stage)
            elif args.stage == "editor":
                result = editor_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage in ("screenshot-low", "screenshot-1080"):
                result = screenshot_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage == "blueprint":
                result = blueprint_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage == "editor-control":
                result = editor_control_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage == "pie":
                result = pie_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage in ("compile-cold", "compile-unchanged"):
                result = compile_base_stage(args, root, user, engine_state, project_state, stage,
                                            args.stage.removeprefix("compile-"))
            elif args.stage == "compile-edited":
                result = compile_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage == "package":
                result = package_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage == "game":
                result = game_stage(args, root, user, engine_state, project_state, stage)
            elif args.stage in ("cache-save", "cache-restore"):
                result = development_cache(args, user, engine_state, project_state, stage)
            elif args.stage == "persist":
                result = persist_stage(args, root, user, engine_state, project_state, stage)
            else:
                raise ValueError(args.stage)
            return finish_stage(stage, result)
    except Exception as error:
        traceback.print_exc()
        for log in stage.directory.glob("*.log"):
            if log.is_file():
                with log.open("rb") as stream:
                    stream.seek(max(0, log.stat().st_size - 16384))
                    stage.record.setdefault("diagnostic_log_tails", {})[log.name] = stream.read().decode(
                        errors="replace")
        return finish_stage(stage, error=error)


def finish_stage(stage, result=None, error=None):
    """Every terminal stage, including a failure, has an owner-fetchable ZIP."""
    if error is None:
        stage.update("publishing_result", result=result)
        # Describe the completed work in the archive. Publish the live passed
        # marker only once the archive has been written and hashed.
        receipt = dict(stage.record, status="passed", event="finished", finished_unix=time.time())
        result = collect_result(stage, result, receipt)
        stage.update("result_published", result=result)
        return stage.finish()
    stage.finish(error)
    result = collect_result(stage, dict(stage.record), stage.record)
    stage.update("result_published", result=result)
    return 1


def user_stage(root, stage):
    try:
        user = pwd.getpwnam("ue5lab")
    except KeyError:
        # Do not rely on an existing instance having run another setup script.
        uid = next((number for number in range(1000, 60000)
                    if all(number != entry.pw_uid for entry in pwd.getpwall())), None)
        if uid is None:
            raise RuntimeError("No UID is available for the isolated UE account")
        subprocess.run(["useradd", "--uid", str(uid), "--user-group", "--create-home",
                        "--home-dir", str(root / "home-ue5lab"), "--shell", "/usr/sbin/nologin",
                        "ue5lab"], check=True, timeout=30)
        user = pwd.getpwnam("ue5lab")
    if user.pw_uid < 1000 or user.pw_name != "ue5lab":
        raise ValueError("Expected the dedicated unprivileged UE account")
    if not user.pw_passwd.startswith(("!", "*", "x")):
        raise ValueError("The UE worker account has an unexpected password state")
    deployment = root / "ue-staged"
    if os.getuid() == 0 and deployment.is_dir() and not deployment.is_symlink():
        for directory in [deployment, *[path for path in deployment.iterdir() if path.is_dir()]]:
            shutil.chown(directory, user.pw_name, user.pw_gid)
            directory.chmod(0o700)
            for name in ("ue_stage_control.py", "ue_staged_job.py", "ue_supervisor.py",
                         "trusted_job.py", "probe.py", "sysdeps_runner.py", "remote.py", "dev_cache.py"):
                path = directory / name
                if not path.exists():
                    continue
                if path.is_symlink() or not path.is_file():
                    raise ValueError("Unsafe staged deployment file")
                shutil.chown(path, user.pw_name, user.pw_gid)
                path.chmod(0o700)
    for directory in (root, root / "stages", root / "attempts"):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Unsafe workspace directory")
        if os.getuid() == 0:
            shutil.chown(directory, user.pw_name, user.pw_gid)
            directory.chmod(0o700)
        info = directory.stat()
        if info.st_uid != user.pw_uid or info.st_mode & 0o077:
            raise ValueError("Workspace ownership or permissions mismatch: " + str(directory))
    return {"user": user.pw_name, "uid": user.pw_uid, "gid": user.pw_gid}


def sysdeps_stage(args, root, stage):
    log = stage.directory / "sysdeps.log"
    with log.open("ab") as stream:
        process = subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("sysdeps_runner.py")),
                                    str(stage.directory)], cwd=root, stdout=stream, stderr=subprocess.STDOUT)
    try:
        code = process.wait(timeout=args.timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise TimeoutError("System dependency preparation exceeded its stage timeout") from None
    if code or not (stage.directory / "sysdeps.json").is_file():
        raise RuntimeError("System dependency preparation did not publish a receipt")
    receipt = json.loads((stage.directory / "sysdeps.json").read_text())
    if not receipt.get("ok"):
        raise RuntimeError("Unreal system dependencies are incomplete")
    return receipt


def utility(args, root):
    if args.stage == "stop":
        latest = root / "stages/editor/latest.json"
        if latest.is_file():
            editor = root / "stages/editor" / json.loads(latest.read_text())["attempt"]
            command = editor / "command.json"
            if command.is_file():
                from ue_supervisor import stop
                stop(editor / "editor-exit.json")
        print(json.dumps({"run_id": args.run_id, "stop_requested": True}))
        return 0
    records = []
    for path in sorted((root / "stages").glob("*/latest.json")):
        directory = path.parent / json.loads(path.read_text())["attempt"]
        status = directory / "status.json"
        if status.is_file():
            value = json.loads(status.read_text())
            records.append({key: value.get(key) for key in ("stage", "status", "event", "elapsed_s", "pid",
                                                            "returncode", "error", "error_type")})
    print(json.dumps({"run_id": args.run_id, "stages": records}, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=STAGES + ("status", "stop"))
    parser.add_argument("run_id")
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--engine", default="UE5ColabLab/engine/Linux_Unreal_Engine_5.8.4.zip")
    parser.add_argument("--project", default="UE5ColabLab/project/CityCircuit-final.tgz")
    parser.add_argument("--output", default="UE5ColabLab/staged-results")
    parser.add_argument("--gpu", choices=("L4", "T4"), default="L4")
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=360)
    parser.add_argument("--tool", choices=("capture_boulevard", "capture_low"))
    parser.add_argument("--attempt", help="the reserved attempt of the remote background supervisor")
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--build-archive")
    parser.add_argument("--build-sha256")
    parser.add_argument("--build-size", type=int)
    parser.add_argument("--cache-archive")
    parser.add_argument("--cache-sha256")
    args = parser.parse_args()
    build = (args.build_archive, args.build_sha256, args.build_size)
    if any(value is not None for value in build) and (
            args.stage != "game" or not all(build)
            or not re.fullmatch(r"[0-9a-f]{64}", args.build_sha256)
            or not 0 < args.build_size <= 32 << 30):
        parser.error("A Drive build requires the game stage, relative path, SHA-256 and byte count")
    if args.stage == "cache-restore":
        if not args.cache_archive or not re.fullmatch(r"[0-9a-f]{64}", args.cache_sha256 or ""):
            parser.error("Cache restore requires a Drive path and SHA-256")
    elif args.cache_archive is not None or args.cache_sha256 is not None:
        parser.error("Cache inputs apply only to cache-restore")
    if args.tool is None:
        args.tool = "capture_boulevard" if (args.width, args.height) == (1920, 1080) else "capture_low"
    if args.tool == "capture_boulevard" and (args.width, args.height) != (1920, 1080):
        parser.error("The historical capture tool requires 1920x1080")
    if args.tool == "capture_low" and (args.width, args.height) != (640, 360):
        parser.error("The low-resolution capture tool requires 640x360")
    if args.stage == "screenshot-1080" and args.tool != "capture_boulevard":
        parser.error("The editor control stages require the historical 1920x1080 capture tool")
    if args.stage == "screenshot-low" and args.tool != "capture_low":
        parser.error("The low-resolution stage requires the low-resolution editor tool")
    if args.stage not in ("status", "stop") and args.worker is None:
        parser.error("--worker is required for execution stages")
    return execute(args)


if __name__ == "__main__":
    sys.exit(main())

