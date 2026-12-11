"""Run the SDXL -> TripoSR -> Cycles acceptance job on one Drive-mounted VM."""
from functools import partial
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import sysconfig
import tarfile
from pathlib import Path
import subprocess
import struct
import tempfile
import threading
import time
import zipfile

import blender_render
import drive_restore
import drive_sync
import runtime_profile

CHECKPOINT = "weights/sd_xl_base_1.0.safetensors"
TRIPO = ("tsr-weights/config.yaml", "tsr-weights/model.ckpt", "dino-config.json")
BLENDER = "blender/runtime/" + blender_render.RELEASE + ".tar.xz"


EXTENSIONS = {"optix": "render-optix.png", "glb": "exchange.glb", "fbx": "exchange.fbx"}

COMFY_REPO = "https://github.com/Comfy-Org/ComfyUI.git"
COMFY_REV = "72212fef660bcd7d9702fa52011d089c027a64d8"
TRIPO_REV = "107cefdc244c39106fa830359024f6a2f1c78871"
PROJECT_MEMBER = "h5/src/beacon.ts"
OVERLAY_PINS = {"huggingface_hub==0.36.2", "tokenizers==0.22.2",
                "transformers==4.57.6", "trimesh==5.2.2"}


def validate(profile):
    fields = {"models", "tools", "sdxl", "triposr", "prompt", "seed"}
    if "extensions" in profile:
        fields.add("extensions")
        choices = profile["extensions"]
        if (not isinstance(choices, list) or any(not isinstance(v, str) or v not in EXTENSIONS for v in choices)
                or len(set(choices)) != len(choices)):
            raise ValueError("Expected distinct Blender extensions: optix, glb, fbx")
    historical = "source" in profile
    if set(profile) != (fields | {"source"} if historical else fields):
        raise ValueError("Unexpected acceptance profile fields")
    for key in ("models", "tools"):
        cache = profile[key]
        if set(cache) != {"snapshot", "vault"}:
            raise ValueError("Expected vault and snapshot")
        runtime_profile.rel(cache["vault"])
        drive_restore.sha(cache["snapshot"])
    if historical:
        source = profile["source"]
        if set(source) != {"archive", "sha256", "member_sha256"}:
            raise ValueError("Expected project archive and both checksums")
        runtime_profile.rel(source["archive"])
        drive_restore.sha(source["sha256"])
        drive_restore.sha(source["member_sha256"])
        if profile["sdxl"] != dict(repo=COMFY_REPO, tag="v0.3.59", revision=COMFY_REV):
            raise ValueError("Unexpected ComfyUI source")
        overlay = profile["triposr"]
        if (set(overlay) != {"vault", "snapshot", "revision", "python"}
                or overlay["revision"] != TRIPO_REV or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", overlay["python"])):
            raise ValueError("Unexpected TripoSR overlay")
        runtime_profile.rel(overlay["vault"])
        drive_restore.sha(overlay["snapshot"])
    else:
        for key in ("sdxl", "triposr"):
            runtime_profile.validate(profile[key])
    if not isinstance(profile["prompt"], str) or not profile["prompt"].strip():
        raise ValueError("Expected a prompt")
    if type(profile["seed"]) != int or not 0 <= profile["seed"] < 2**64:
        raise ValueError("Expected unsigned 64-bit seed")


def restore_files(cache, names, target):
    vault = drive_restore.vault_root(cache["vault"])
    snapshot = drive_restore.sha(cache["snapshot"])
    path = drive_restore.member(vault, "manifests/" + snapshot + ".json")
    if path.stat().st_size > 64 << 20:
        raise ValueError("Oversize manifest")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != snapshot:
        raise ValueError("Manifest checksum mismatch")
    manifest = json.loads(raw)
    if manifest["format"] != 1:
        raise ValueError("Expected format 1")
    sizes = {}
    for name in names:
        entry = manifest["files"][name]
        digest = drive_restore.sha(entry["sha256"])
        blob = drive_restore.member(vault, "blobs/" + digest[:2] + "/" + digest)
        if blob.stat().st_size != entry["bytes"]:
            raise ValueError("Blob size mismatch")
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with blob.open("rb") as src, dest.open("xb") as out:
            actual = drive_sync.transfer(src, out)
        if actual != (digest, entry["bytes"]):
            raise ValueError("Blob checksum mismatch")
        sizes[name] = entry["bytes"]
    return sizes


def restore_project(source, output):
    path = Path(source["archive"])
    # Resolve the containing vault through the same mounted Drive check as the caches.
    root = drive_restore.vault_root(path.parent.as_posix())
    archive = drive_restore.member(root, path.name)
    with archive.open("rb") as stream:
        archive_digest, archive_bytes = drive_sync.transfer(stream)
        if archive_digest != source["sha256"]:
            raise ValueError("Project archive checksum mismatch")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as tar:
            matches = [m for m in tar if m.name == PROJECT_MEMBER]
            if len(matches) != 1 or not matches[0].isfile():
                raise ValueError("Missing or ambiguous project file")
            with tar.extractfile(matches[0]) as src, output.open("xb") as dst:
                digest, size = drive_sync.transfer(src, dst)
    if digest != source["member_sha256"]:
        raise ValueError("Project member checksum mismatch")
    return {"member": PROJECT_MEMBER, "sha256": digest, "bytes": size,
            "archive_sha256": archive_digest, "archive_bytes": archive_bytes}


TRIPO_SOURCE_FILES = 8192
TRIPO_SOURCE_FILE_BYTES = 64 << 20
TRIPO_SOURCE_TOTAL_BYTES = 256 << 20


class BoundedTarReader:
    """Count decompressed TAR bytes, including extension records consumed by tarfile."""
    def __init__(self, source):
        self.source = source
        self.remaining = TRIPO_SOURCE_TOTAL_BYTES + (16 << 20)

    def read(self, size):
        data = self.source.read(min(size, self.remaining + 1))
        if len(data) > self.remaining:
            raise ValueError("Overlay TAR stream exceeds size limit")
        self.remaining -= len(data)
        return data


def unpack_tripo(archive, folder):
    tree = folder / "tripo"
    if os.path.lexists(tree):
        raise ValueError("Overlay source already exists")
    with tempfile.TemporaryDirectory(dir=folder) as tmp, gzip.open(archive, "rb") as source, \
            tarfile.open(fileobj=BoundedTarReader(source), mode="r|") as tar:
        stage = Path(tmp)
        total = 0
        for count, member in enumerate(tar, 1):
            path = runtime_profile.rel(member.name)
            if count > TRIPO_SOURCE_FILES or path.parts[0] != "tripo":
                raise ValueError("Unexpected overlay source directory or member count")
            dest = stage / path
            if member.isdir() and member.size == 0:
                dest.mkdir(parents=True, exist_ok=True)
                continue
            total += member.size
            if (not member.isfile() or not 0 <= member.size <= TRIPO_SOURCE_FILE_BYTES
                    or total > TRIPO_SOURCE_TOTAL_BYTES or member.size > shutil.disk_usage(stage).free):
                raise ValueError("Invalid overlay source member type or size")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, dest.open("xb") as dst:
                # TarExtFile restricts reads to the declared member length.
                shutil.copyfileobj(src, dst, 1 << 20)
                if dst.tell() != member.size:
                    raise ValueError("Incomplete overlay member")
        if not (stage / "tripo").is_dir():
            raise ValueError("Missing overlay source tree")
        (stage / "tripo").rename(tree)


def adapt_tripo(tree, config):
    # Replay the three changes made by the historical adapters.py at this revision.
    download = ('hf_hub_download(\n                    repo_id=self.cfg.pretrained_model_name_or_path,'
                '\n                    filename="config.json",\n                )')
    patches = {
        "tsr/models/tokenizers/image.py": [(download, repr(str(config)))],
        "tsr/utils.py": [("import rembg\n", ""), ("        image = rembg.remove(",
                                                  "        import rembg\n        image = rembg.remove(")],
        "tsr/models/isosurface.py": [("from torchmcubes import marching_cubes\n", ""),
                                    ("        self.mc_func: Callable = marching_cubes",
                                     "        from torchmcubes import marching_cubes\n        self.mc_func: Callable = marching_cubes")],
    }
    for filename, pairs in patches.items():
        path = tree / filename
        code = path.read_text()
        for old, new in pairs:
            if code.count(old) != 1:
                raise ValueError("Unexpected TripoSR adapter source")
            code = code.replace(old, new)
        path.write_text(code)


def setup_historical(name, profile, folder):
    status = profile.get("diagnostic") if name == "sdxl" else None
    quiet = {}
    if status:
        import sdxl_diagnostics
        sdxl_diagnostics.mark(status, "setup_venv")
        quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip",
                    str(folder / "env")], check=True, **quiet)
    python = folder / "env/bin/python"
    pip = [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
    if name == "sdxl":
        if status:
            sdxl_diagnostics.mark(status, "setup_source")
        tree = folder / "comfy"
        subprocess.run(["git", "init", "-q", str(tree)], check=True, **quiet)
        git = ["git", "-C", str(tree)]
        subprocess.run([*git, "fetch", "--depth=1", COMFY_REPO, COMFY_REV], check=True, **quiet)
        subprocess.run([*git, "checkout", "--detach", "FETCH_HEAD"], check=True, **quiet)
        if subprocess.check_output([*git, "rev-parse", "HEAD"], text=True, stderr=quiet.get("stderr")).strip() != COMFY_REV:
            raise ValueError("ComfyUI checkout mismatch")
        if status:
            sdxl_diagnostics.mark(status, "setup_dependencies")
        subprocess.run([*pip, "torchsde==0.2.6", "av==19.0.2", "transformers==4.57.6",
                        "safetensors==0.8.0", "einops==0.8.2", "scipy==1.16.3",
                        "sentencepiece==0.2.3", "kornia==0.9.2"], check=True, **quiet)
        return python, tree

    request = folder / "restore.json"
    request.write_text(json.dumps({k: profile[k] for k in ("snapshot", "vault")}))
    archive = folder / "overlay.zip"
    drive_restore.restore(request, archive)
    with zipfile.ZipFile(archive) as bundle:
        # restore() already checked every member's relative path, size and digest.
        bundle.extractall(folder / "overlay")
    overlay = folder / "overlay"
    meta = json.loads((overlay / "runtime.json").read_bytes())
    if (meta["git"] != TRIPO_REV or meta["python"] != profile["python"]
            or meta["python"].split(".")[:2] != sys.version.split()[0].split(".")[:2]
            or meta["platform"] != sysconfig.get_platform()):
        raise ValueError("Incompatible TripoSR overlay")
    pins = (overlay / "requirements.txt").read_text().splitlines()
    if set(pins) != OVERLAY_PINS or set(meta["installed_overlay"]) != OVERLAY_PINS:
        raise ValueError("Unexpected overlay requirements")
    subprocess.run([*pip, "--no-index", "--no-deps", "--find-links", str(overlay / "wheels"),
                    *sorted(OVERLAY_PINS)], check=True)
    tree = folder / "tripo"
    unpack_tripo(overlay / "tripo-source.tar.gz", folder)
    adapt_tripo(tree, folder.parent / "dino-config.json")
    return python, tree


def infer(name, profile, work, source, output, *, setup=setup_historical):
    # execute() owns its cwd/runtime. Each model can use a different Python ABI.
    folder = work / name
    folder.mkdir()
    env = dict(STUDIO_INPUT=str(source), STUDIO_OUTPUT=str(output),
               STUDIO_SDXL_WEIGHTS=str(work / "weights"), STUDIO_TRIPOSR=str(work / "tsr-weights"),
               STUDIO_DINO_CONFIG=str(work / "dino-config.json"),
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    module = Path(__file__).with_name(name + ".py")
    metrics = folder / "metrics.json"
    job = f"""
import json, os, runpy, time, torch
from pathlib import Path
os.environ.update({env!r})
device = torch.cuda.get_device_name()
if os.getenv('STUDIO_EXPECT_GPU', 'L4') not in device.split():
    raise RuntimeError('Unexpected CUDA device')
torch.cuda.synchronize()
torch.cuda.reset_peak_memory_stats()
started = time.monotonic()
runpy.run_path({str(module)!r}, run_name='__main__')
torch.cuda.synchronize()
Path({str(metrics)!r}).write_text(json.dumps(dict(device=device, torch=str(torch.__version__),
    inference_seconds=time.monotonic() - started, peak_allocated_bytes=torch.cuda.max_memory_allocated())))
"""
    previous = Path.cwd()
    try:
        os.chdir(folder)
        if "archive" in profile:
            runtime_profile.execute(profile, job)
        else:
            python, tree = setup(name, profile, folder)
            script = folder / "inference.py"
            script.write_text(job)
            command = [str(python), str(script)]
            quiet = {}
            if name == "sdxl" and profile.get("diagnostic"):
                import sdxl_diagnostics
                status = profile["diagnostic"]
                sdxl_diagnostics.mark(status, "cuda_init")
                env["STUDIO_SDXL_DIAGNOSTIC"] = str(status)
                command.insert(1, sdxl_diagnostics.__file__)
                quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(command, cwd=tree, check=True, **quiet,
                           env=dict(os.environ, PYTHONPATH=str(tree), **env))
    finally:
        os.chdir(previous)
    return json.loads(metrics.read_bytes())


SCENE = """
import bpy, os
from mathutils import Vector
scene = bpy.context.scene
bpy.data.objects.remove(bpy.data.objects["Cube"], do_unlink=True)
bpy.ops.import_scene.gltf(filepath=os.environ["MODEL"])
meshes = [obj for obj in scene.objects if obj.type == "MESH"]
points = [obj.matrix_world @ Vector(v) for obj in meshes for v in obj.bound_box]
low = Vector([min(p[i] for p in points) for i in range(3)])
high = Vector([max(p[i] for p in points) for i in range(3)])
center = (low + high) / 2
camera = scene.camera
camera.location = center + Vector((2, -3, 2)).normalized() * (high - low).length() * 2
camera.rotation_euler = (center - camera.location).to_track_quat('-Z', 'Y').to_euler()
scene.render.resolution_x = scene.render.resolution_y = 640
scene.render.resolution_percentage = 100
scene.cycles.samples = 16
"""


def prepare_blender(work):
    archive = work / BLENDER
    with archive.open("rb") as src:
        if drive_sync.transfer(src)[0] != blender_render.ARCHIVE_SHA256:
            raise ValueError("Unexpected Blender distribution")
    subprocess.run(["tar", "-xJf", str(archive), "-C", str(work)], check=True)


def render(work, model, output, backend="CUDA"):
    if backend == "CUDA":
        prepare_blender(work)
    binary = work / blender_render.RELEASE / "blender"
    metrics_file = work / (backend.lower() + "-device.json")
    receipt = """
import json
from pathlib import Path
selected = [d.name for d in prefs.devices if d.use]
Path(os.environ["STUDIO_CYCLES_RECEIPT"]).write_text(json.dumps({
    "engine": scene.render.engine, "backend": prefs.compute_device_type,
    "devices": selected, "blender_version": bpy.app.version_string,
    "samples": scene.cycles.samples, "scene_device": scene.cycles.device}))
"""
    memory = {"vram_samples": 0, "peak_sampled_device_used_mib": None}
    stop = threading.Event()

    def sample_memory():
        while not stop.is_set():
            try:
                raw = subprocess.check_output(
                    ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                    text=True, timeout=3, stderr=subprocess.DEVNULL)
                rows = raw.strip().splitlines()
                # This recipe requests a single L4. A multi-GPU total would be ambiguous.
                if len(rows) != 1:
                    return
                used = int(rows[0])
            except (OSError, ValueError, subprocess.SubprocessError):
                return
            memory["vram_samples"] += 1
            memory["peak_sampled_device_used_mib"] = max(used, memory["peak_sampled_device_used_mib"] or 0)
            stop.wait(1)

    sampler = threading.Thread(target=sample_memory)
    sampler.start()
    try:
        subprocess.run([str(binary), "--background", "--factory-startup", "--disable-autoexec",
                        "--python-exit-code", "1", "--python-expr", SCENE + blender_render.RENDER + receipt],
                       check=True, env=dict(os.environ, MODEL=str(model), STUDIO_FRAME=str(output),
                                            STUDIO_CYCLES_BACKEND=backend, STUDIO_CYCLES_RECEIPT=str(metrics_file)))
    finally:
        stop.set()
        sampler.join()
    actual = json.loads(metrics_file.read_bytes())
    if (actual["engine"] != "CYCLES" or actual["scene_device"] != "GPU" or actual["backend"] != backend
            or not actual["devices"] or any("L4" not in device.split() for device in actual["devices"])):
        raise ValueError("Missing active Cycles GPU device")
    return {**actual, "device": ", ".join(actual["devices"]), **memory}


def exchange(binary, model, output):
    receipt = output.with_suffix(output.suffix + ".json")
    subprocess.run([str(binary), "--background", "--factory-startup", "--disable-autoexec",
                    "--python-exit-code", "1", "--python", str(Path(__file__).with_name("blender_exchange.py"))],
                   env=dict(os.environ, MODEL=str(model), EXCHANGE_OUTPUT=str(output),
                            EXCHANGE_RECEIPT=str(receipt)), check=True)
    return json.loads(receipt.read_bytes())


def run(profile, work, destination):
    validate(profile)
    prompt = work / "prompt.json"
    prompt.write_text(json.dumps({"prompt": profile["prompt"], "seed": profile["seed"]}))
    concept, model, frame = (work / n for n in ("concept.png", "model.glb", "render.png"))
    stages = [
        ("restore_sdxl", lambda: restore_files(profile["models"], [CHECKPOINT], work), None),
        ("sdxl", lambda: infer("sdxl", profile["sdxl"], work, prompt, concept), concept),
        ("restore_triposr", lambda: restore_files(profile["models"], TRIPO, work), None),
        ("triposr", lambda: infer("triposr", profile["triposr"], work, concept, model), model),
        ("restore_blender", lambda: restore_files(profile["tools"], [BLENDER], work), None),
        ("blender", lambda: render(work, model, frame), frame),
    ]
    project_file = work / "beacon.ts"
    if "source" in profile:
        stages.insert(0, ("restore_project", lambda: restore_project(profile["source"], project_file), project_file))
    for name, filename in EXTENSIONS.items():
        if name in profile.get("extensions", []):
            output = work / filename
            if name == "optix":
                action = partial(render, work, model, output, "OPTIX")
            else:
                action = partial(exchange, work / blender_render.RELEASE / "blender", model, output)
            stages.append((name, action, output))
    core_failed = False
    report = {"status": "passed", "stages": {}, "artifacts": {}, "seed": profile["seed"]}
    with zipfile.ZipFile(destination, "w") as bundle:
        for name, action, artifact in stages:
            row = report["stages"][name] = {"status": "skipped"}
            if name in EXTENSIONS:
                row["output"] = artifact.name
                if name == "optix":
                    row["requested_backend"] = "OPTIX"
            if core_failed:
                continue
            start = time.monotonic()
            try:
                row["details"] = action()
                if artifact:
                    with artifact.open("rb") as src:
                        if artifact.suffix == ".glb":
                            magic, version, length = struct.unpack("<4sII", src.read(12))
                            if (magic, version, length) != (b"glTF", 2, artifact.stat().st_size):
                                raise ValueError("Invalid GLB header")
                        elif artifact.suffix == ".fbx":
                            if src.read(23) != b"Kaydara FBX Binary  \x00\x1a\x00":
                                raise ValueError("Invalid binary FBX header")
                        elif artifact.suffix == ".png":
                            header = src.read(24)
                            if header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
                                raise ValueError("Invalid PNG header")
                            width, height = struct.unpack(">II", header[16:])
                            expected = (896, 768) if artifact == concept else (640, 640)
                            if (width, height) != expected:
                                raise ValueError("Unexpected image dimensions")
                            row["details"]["dimensions"] = [width, height]
                        src.seek(0)
                        digest = drive_sync.transfer(src)[0]
                    bundle.write(artifact, artifact.name)
                    report["artifacts"][artifact.name] = {"sha256": digest, "bytes": artifact.stat().st_size}
                row["status"] = "passed"
            except Exception as exc:
                core_failed = name not in EXTENSIONS
                report["status"] = row["status"] = "failed"
                row["error_type"] = type(exc).__name__
                if isinstance(exc, subprocess.CalledProcessError):
                    row["exit_code"] = exc.returncode
            row["seconds"] = round(time.monotonic() - start, 3)
        if profile.get("extensions"):
            report["core_status"] = "failed" if core_failed else "passed"
        bundle.writestr("report.json", json.dumps(report, indent=2))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
        run(json.loads(Path(os.environ["STUDIO_INPUT"]).read_bytes()),
            Path(temp), Path(os.environ["STUDIO_OUTPUT"]))
