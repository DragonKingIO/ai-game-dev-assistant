"""Bounded, public TRELLIS image-to-mesh job for a managed Colab L4 lease."""
import json
import math
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import time
import zipfile

import asset_format
from public_cache import download

HERE = Path(__file__).resolve().parent
RECIPE = "l4-trellis"
INPUT_SHA = "a75f6cf0435eaa75d19532c48d548693abe775287a59effdde5d197420d77763"
FIXTURE_BYTES = 150842
MESH_LIMIT = 32 << 20
ARCHIVE_LIMIT = MESH_LIMIT + (64 << 10)
TIMEOUT = 1800
MODEL_FILES = json.loads((HERE / "trellis-files.json").read_bytes())
REVISIONS = {
    "TRELLIS": "193e0502b5cb3eb5997ec457d5340e95d09b158e",
    "FlexiCubes": "815e075a2a400d06c48d94c347674344ed6ae5c5",
    "utils3d": "9a4eb15e4021b67b12c460c7057d642626897ec8",
}
UV_WHEEL = {
    "path": "uv-0.13.4-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
    "url": "https://files.pythonhosted.org/packages/4b/a1/de02c0913726728eca56ee258875cbba9c7b0572c63f494fd9f55c7852e3/uv-0.13.4-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
    "bytes": 17181168,
    "sha256": "05e4332791b4d55b6dde8695b7fa6079b26991519f44760887c5dfbd5ca4fe53",
}
FLEXICUBES_SOURCE_SHA = "fe443b5225680969c706644931a4f723e7137ce8007758c1870b6841af2d4238"
PYTHON = "3.10.22"
STAGES = ("runtime", "input", "public_weights", "source_setup", "python_setup", "cuda_inference", "mesh_validation")


def fixture_ok(path):
    if not path.is_file() or path.stat().st_size != FIXTURE_BYTES:
        return False
    return asset_format.digest(path.read_bytes()) == INPUT_SHA


def bundle(path):
    bootstrap = """import runpy, sys, tempfile, zipfile
with tempfile.TemporaryDirectory() as code:
    with zipfile.ZipFile(sys.argv[0]) as archive:
        archive.extractall(code)
    sys.path.insert(0, code)
    runpy.run_module('l4_trellis', run_name='__main__')
"""
    sources = [HERE / "l4_trellis.py", HERE / "trellis-files.json", HERE / "trellis-lock.txt",
               HERE / "asset_format.py", HERE / "public_cache.py",
               HERE.parent / "modules/trellis_mesh.py"]
    with zipfile.ZipFile(path, "x") as archive:
        archive.writestr(zipfile.ZipInfo("__main__.py"), bootstrap)
        for source in sources:
            archive.writestr(zipfile.ZipInfo(source.name), source.read_bytes())


def checkout(repo, revision, target, env):
    git = ["git", "-C", str(target)]
    subprocess.run(["git", "init", "-q", str(target)], env=env, check=True, timeout=20)
    subprocess.run([*git, "fetch", "--depth=1", repo, revision], env=env, check=True, timeout=120)
    subprocess.run([*git, "checkout", "--detach", "-q", "FETCH_HEAD"], env=env, check=True, timeout=20)
    if subprocess.check_output([*git, "rev-parse", "HEAD"], env=env, text=True, timeout=10).strip() != revision:
        raise ValueError("Upstream revision mismatch")


def patch_flexicubes_source(path):
    # The pinned wheel initializes kaolin.non_commercial even when only
    # kaolin.utils.testing is requested. All decoder calls check shape only.
    original = path.read_bytes()
    if asset_format.digest(original) != FLEXICUBES_SOURCE_SHA:
        raise ValueError("Unexpected pinned FlexiCubes source")
    shape_check = b"""# AI Game Studio adaptation for the decoder's shape-only checks.
def check_tensor(tensor, shape, *, throw):
    actual = tensor.shape
    valid = len(actual) == len(shape) and all(
        size is None or size == actual[index] for index, size in enumerate(shape)
    )
    if throw and not valid:
        raise ValueError("Tensor does not have the expected shape")
    return valid
"""
    path.write_bytes(original.replace(b"from kaolin.utils.testing import check_tensor\n", shape_check, 1))


def setup(work, cache, progress):
    # Start with only the host settings necessary for the GPU driver and public network.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR", "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES")
           if key in os.environ}
    env.update(UV_PYTHON_INSTALL_DIR=str(cache / "python"), UV_CACHE_DIR=str(cache / "uv-cache"),
               UV_LINK_MODE="copy", UV_NO_CONFIG="1", PIP_CONFIG_FILE=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               ATTN_BACKEND="xformers", SPARSE_ATTN_BACKEND="xformers", SPARSE_BACKEND="spconv",
               SPCONV_ALGO="native", USE_TF="0", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               PYTHONNOUSERSITE="1", NUMBA_CACHE_DIR=str(cache / "numba"),
               TORCH_EXTENSIONS_DIR=str(cache / "torch-extensions"))
    progress["stage"] = "source_setup"
    tree = work / "TRELLIS"
    utils = work / "utils3d"
    mesh_source = tree / "trellis/representations/mesh/flexicubes"
    checkout("https://github.com/microsoft/TRELLIS.git", REVISIONS["TRELLIS"], tree, env)
    checkout("https://github.com/MaxtirError/FlexiCubes.git", REVISIONS["FlexiCubes"], mesh_source, env)
    patch_flexicubes_source(mesh_source / "flexicubes.py")
    checkout("https://github.com/EasternJournalist/utils3d.git", REVISIONS["utils3d"], utils, env)
    progress["stage"] = "python_setup"
    download(cache, UV_WHEEL)
    uv_dir = work / "uv"
    subprocess.run([sys.executable, "-m", "pip", "--isolated", "install", "--no-index", "--no-deps",
                    "--target", str(uv_dir), str(cache / UV_WHEEL["path"])], env=env, check=True, timeout=80)
    uv = uv_dir / "bin/uv"
    subprocess.run([str(uv), "venv", "--managed-python", "--python", PYTHON, str(work / "env")],
                   env=env, check=True, timeout=180)
    python = work / "env/bin/python"
    if subprocess.check_output([str(python), "-V"], env=env, text=True, timeout=10).strip() != f"Python {PYTHON}":
        raise ValueError("Python version mismatch")
    subprocess.run([str(uv), "pip", "install", "--only-binary", ":all:", "--no-deps",
                    "--python", str(python), "--requirement", str(HERE / "trellis-lock.txt"),
                    "--index", "https://download.pytorch.org/whl/cu121", "--default-index", "https://pypi.org/simple",
                    "--index-strategy", "unsafe-best-match"],
                   env=env, check=True, timeout=650)
    subprocess.run([str(uv), "pip", "check", "--python", str(python)], env=env, check=True, timeout=25)
    env["PYTHONPATH"] = os.pathsep.join(map(str, (tree, utils)))
    return python, env


def generate(work, cache, progress):
    from google.colab import runtime
    if (not getattr(runtime, "_IS_EXTERNAL_COLAB", False) or not os.getenv("TBE_RUNTIME_ADDR")
            or os.environ.get("STUDIO_LEASE_GPU") != "L4" or os.environ.get("STUDIO_REQUIRE_DRIVE") != "0"
            or os.path.ismount("/content/drive") or (platform.system(), platform.machine()) != ("Linux", "x86_64")):
        raise ValueError("Expected hosted unmounted Colab L4")
    libc = os.confstr("CS_GNU_LIBC_VERSION").split()
    if libc[0] != "glibc" or tuple(map(int, libc[1].split("."))) < (2, 35):
        raise ValueError("Expected glibc 2.35 or later for pinned Open3D wheel")
    gpu = subprocess.check_output(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                                  "--format=csv,noheader,nounits"], text=True, timeout=10).strip().splitlines()
    if len(gpu) != 1:
        raise ValueError("Expected one NVIDIA L4")
    name, mib, driver = (field.strip() for field in gpu[0].split(","))
    if name != "NVIDIA L4" or int(mib) < 20000:
        raise ValueError("Unexpected GPU or available VRAM")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not re.fullmatch(r"[0-9a-f-]{36}", boot):
        raise ValueError("Invalid Linux boot identifier")
    progress["stage"] = "input"
    source = Path(os.environ["STUDIO_INPUT"])
    if not fixture_ok(source):
        raise ValueError("Wrong fixed TRELLIS PNG")
    progress["stage"] = "public_weights"
    began = time.monotonic()
    cached = sum(download(cache / "weights", record) for record in MODEL_FILES)
    download_s = time.monotonic() - began
    began = time.monotonic()
    python, env = setup(work, cache, progress)
    setup_s = time.monotonic() - began
    model = work / "model.glb"
    metrics_path = work / "metrics.json"
    env.update(STUDIO_INPUT=str(source), STUDIO_OUTPUT=str(model), STUDIO_TRELLIS=str(cache / "weights"),
               STUDIO_TRELLIS_METRICS=str(metrics_path))
    progress["stage"] = "cuda_inference"
    subprocess.run([str(python), str(HERE / "trellis_mesh.py")], env=env, check=True, timeout=240)
    progress["stage"] = "mesh_validation"
    if not 20 <= model.stat().st_size <= MESH_LIMIT:
        raise ValueError("Output GLB outside TRELLIS limit")
    data = model.read_bytes()
    return dict(recipe=RECIPE, input_sha256=INPUT_SHA, models=MODEL_FILES, revisions=REVISIONS,
                drive_mounted=False, boot_sha256=asset_format.digest(boot.encode()), driver=driver,
                gpu_mib=int(mib), metrics=json.loads(metrics_path.read_bytes()), cached_weights=cached,
                download_seconds=download_s, setup_seconds=setup_s,
                mesh=asset_format.inspect_glb(data, limit=MESH_LIMIT), glb_sha256=asset_format.digest(data))


def positive_seconds(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 < value <= TIMEOUT


def verify(path):
    with zipfile.ZipFile(path) as archive:
        members = archive.namelist()
        if members == ["failure.json"] and archive.getinfo("failure.json").file_size <= 512:
            failure = json.loads(archive.read("failure.json"))
            stage = failure.get("stage")
            reason = failure.get("error")
            if stage in STAGES and isinstance(reason, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", reason):
                raise ValueError(f"TRELLIS failed: {stage} / {reason}")
            raise ValueError("Invalid TRELLIS failure receipt")
        if (members != ["receipt.json", "model.glb"] or archive.getinfo("receipt.json").file_size > 16384
                or not 20 <= archive.getinfo("model.glb").file_size <= MESH_LIMIT):
            raise ValueError("Invalid TRELLIS archive")
        report = json.loads(archive.read("receipt.json"))
        data = archive.read("model.glb")
    metrics = report["metrics"]
    if (report["recipe"] != RECIPE or report["input_sha256"] != INPUT_SHA or report["models"] != MODEL_FILES
            or report["revisions"] != REVISIONS or report["drive_mounted"] is not False
            or not re.fullmatch(r"[0-9a-f]{64}", report["boot_sha256"])
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", report["driver"])
            or report["glb_sha256"] != asset_format.digest(data)
            or report["mesh"] != asset_format.inspect_glb(data, limit=MESH_LIMIT) or report["mesh"]["triangles"] < 100
            or type(report["cached_weights"]) is not int or not 0 <= report["cached_weights"] <= len(MODEL_FILES)
            or not all(positive_seconds(report[key]) for key in ("download_seconds", "setup_seconds"))
            or type(report["gpu_mib"]) is not int or not 20000 <= report["gpu_mib"] <= 24576
            or metrics["device"] != "NVIDIA L4" or metrics["cuda"] != "12.1" or metrics["torch"] != "2.4.0+cu121"
            or type(metrics["peak_allocated_bytes"]) is not int
            or not 0 < metrics["peak_allocated_bytes"] <= report["gpu_mib"] << 20
            or not positive_seconds(metrics["inference_seconds"]) or metrics["seed"] != 42):
        raise ValueError("Invalid TRELLIS mesh or CUDA receipt")
    return report


def main():
    os.umask(0o077)
    root = Path.cwd()
    cache = root / "trellis-cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    # Compute starts exactly one worker per lease. Task code and weights live on the VM disk.
    import tempfile
    with tempfile.TemporaryDirectory(prefix="trellis-", dir=root) as temporary:
        work = Path(temporary)
        progress = {"stage": "runtime"}
        with zipfile.ZipFile(os.environ["STUDIO_OUTPUT"], "x") as archive:
            try:
                report = generate(work, cache, progress)
            except (OSError, ImportError, KeyError, ValueError, ArithmeticError, RuntimeError, TypeError,
                    struct.error, subprocess.SubprocessError) as exc:
                failure = dict(progress, error=type(exc).__name__)
                code = getattr(exc, "returncode", None)
                if type(code) is int:
                    failure["returncode"] = code
                archive.writestr("failure.json", json.dumps(failure))
            else:
                archive.writestr("receipt.json", json.dumps(report))
                archive.write(work / "model.glb", "model.glb")


if __name__ == "__main__":
    main()
