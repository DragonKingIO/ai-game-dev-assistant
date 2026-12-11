"""Fixed public TripoSR job for the campaign compute executor."""
import errno
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

import asset_format
from public_cache import download

INPUT_SHA = "086a49328e81b6003c76050ca57cf8b070f8739ba101dcd7a641bd1a14438a69"
HERE = Path(__file__).resolve().parent
MODEL_FILES = json.loads((HERE / "triposr-files.json").read_bytes())


def bundle(path):
    from l4_object import BOOTSTRAP
    modules = HERE.parent / "modules"
    with zipfile.ZipFile(path, "x") as archive:
        archive.writestr(zipfile.ZipInfo("__main__.py"), BOOTSTRAP.replace("'l4_object'", "'t4_triposr'"))
        for root, names in [(HERE, ("t4_triposr.py", "triposr-files.json", "asset_format.py",
                                    "runtime_profile.py", "public_cache.py")),
                            (modules, ("triposr.py", "cloud_acceptance.py", "drive_sync.py",
                                       "drive_restore.py", "blender_render.py"))]:
            for name in names:
                archive.writestr(zipfile.ZipInfo(name), (root / name).read_bytes())


def setup(name, profile, folder):
    import cloud_acceptance as cloud
    tree = folder / "src"
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    git = ["git", "-C", str(tree)]
    subprocess.run([*git, "fetch", "--depth=1", "https://github.com/VAST-AI-Research/TripoSR.git",
                    cloud.TRIPO_REV], check=True)
    subprocess.run([*git, "checkout", "--detach", "FETCH_HEAD"], check=True)
    if subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip() != cloud.TRIPO_REV:
        raise ValueError("TripoSR revision mismatch")
    cloud.adapt_tripo(tree, folder.parent / "dino-config.json")
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip",
                    str(folder / "env")], check=True)
    python = folder / "env/bin/python"
    subprocess.run([str(python), "-m", "pip", "install", *sorted(cloud.OVERLAY_PINS),
                    "omegaconf==2.3.0", "scikit-image", "einops", "imageio"], check=True)
    return python, tree


def restore_models(work, cache, progress):
    start = time.monotonic()
    hits = []
    for record in MODEL_FILES:
        name = record["path"]
        progress["stage"] = name
        if download(cache, record):
            hits.append(name)
        target = work / name.replace("triposr/", "tsr-weights/")
        target.parent.mkdir(exist_ok=True)
        cached = cache / name
        try:
            os.link(cached, target)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.copyfile(cached, target)
    return {"hits": hits, "restore_seconds": round(time.monotonic() - start, 3)}


def generate(work, progress):
    import cloud_acceptance as cloud
    from google.colab import runtime
    if (not getattr(runtime, "_IS_EXTERNAL_COLAB", False) or not os.getenv("TBE_RUNTIME_ADDR")
            or os.environ.get("STUDIO_LEASE_GPU") != "T4"
            or os.path.ismount("/content/drive") or os.environ["STUDIO_REQUIRE_DRIVE"] != "0"):
        raise RuntimeError("expected unmounted Colab")
    source = Path(os.environ["STUDIO_INPUT"])
    if asset_format.digest(source.read_bytes()) != INPUT_SHA:
        raise ValueError("fixture hash mismatch")
    cache = Path.home() / ".cache/ai-game-studio/triposr/5b521936"
    cache.mkdir(mode=0o700, exist_ok=True, parents=True)
    models = restore_models(work, cache, progress)
    os.environ["STUDIO_EXPECT_GPU"] = "T4"
    model = work / "model.glb"
    progress["stage"] = "source_setup_or_inference"
    backend_file = work / "backend.json"
    os.environ["STUDIO_TRIPO_BACKEND_RECEIPT"] = str(backend_file)
    metrics = cloud.infer("triposr", {}, work, source, model, setup=setup)
    progress["stage"] = "mesh_validation"
    data = model.read_bytes()
    return dict(recipe="t4-triposr", input_sha256=INPUT_SHA, models=MODEL_FILES,
                revision=cloud.TRIPO_REV, drive_mounted=False, metrics=metrics,
                backends=json.loads(backend_file.read_bytes()),
                mesh=asset_format.inspect_glb(data), glb_sha256=asset_format.digest(data),
                model_cache=models)


def verify(path):
    with zipfile.ZipFile(path) as archive:
        if archive.namelist() == ["receipt.json"] and archive.getinfo("receipt.json").file_size <= 1024:
            error = json.loads(archive.read("receipt.json"))
            raise ValueError(f'{error["stage"]}: {error["error"]}')
        if (archive.namelist() != ["receipt.json", "model.glb"]
                or archive.getinfo("receipt.json").file_size > 8192
                or archive.getinfo("model.glb").file_size > asset_format.LIMIT):
            raise ValueError("unexpected archive")
        report = json.loads(archive.read("receipt.json"))
        data = archive.read("model.glb")
    m = report["metrics"]
    if (not isinstance(m, dict)
            or set(m) != {"device", "torch", "inference_seconds", "peak_allocated_bytes"}
            or not isinstance(m["device"], str) or not isinstance(m["torch"], str)
            or not m["torch"].strip() or type(m["inference_seconds"]) not in (int, float)):
        raise ValueError("invalid CUDA metric schema")
    if (report["recipe"] != "t4-triposr" or report["drive_mounted"] is not False
            or report["input_sha256"] != INPUT_SHA or report["models"] != MODEL_FILES
            or report["revision"] != "107cefdc244c39106fa830359024f6a2f1c78871"
            or report["mesh"] != asset_format.inspect_glb(data) or report["glb_sha256"] != asset_format.digest(data)
            or "T4" not in m["device"].split()
            or type(m["peak_allocated_bytes"]) != int or m["peak_allocated_bytes"] <= 0
            or not 0 < m["inference_seconds"] <= 1800):
        raise ValueError("invalid mesh or CUDA receipt")
    # Archived results predate reusable public model files.
    if "model_cache" in report:
        cache = report["model_cache"]
        paths = [row["path"] for row in MODEL_FILES]
        if (not isinstance(cache, dict) or set(cache) != {"hits", "restore_seconds"}
                or not isinstance(cache["hits"], list)
                or cache["hits"] != [path for path in paths if path in cache["hits"]]
                or type(cache["restore_seconds"]) not in (int, float)
                or not math.isfinite(cache["restore_seconds"]) or cache["restore_seconds"] < 0):
            raise ValueError("invalid model cache receipt")
    # Preserve historic receipts; only new runs carry per-stage backend evidence.
    if "backends" in report:
        stages = report["backends"]
        if (not isinstance(stages, dict) or set(stages) != {"inference_device", "mesh_backend", "mesh_seconds"}
                or stages["inference_device"] != "cuda"
                or stages["mesh_backend"] != "skimage.measure.marching_cubes/cpu"
                or type(stages["mesh_seconds"]) not in (int, float)
                or not 0 <= stages["mesh_seconds"] <= m["inference_seconds"]):
            raise ValueError("invalid TripoSR backend receipt")
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        work = Path(tmp)
        progress = {"stage": "runtime"}
        with zipfile.ZipFile(os.environ["STUDIO_OUTPUT"], "x") as archive:
            try:
                report = generate(work, progress)
            except Exception as exc:
                archive.writestr("receipt.json", json.dumps(dict(progress, error=type(exc).__name__)))
            else:
                archive.writestr("receipt.json", json.dumps(report))
                archive.write(work / "model.glb", "model.glb")
