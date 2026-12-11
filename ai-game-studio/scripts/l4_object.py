"""One unmounted hosted L4, two registered objects, one fixed ComfyUI image."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

import cpu_object
import sdxl_diagnostics as diagnostic

PROMPT = {"prompt": "A red lighthouse on a rocky island in daylight, watercolor", "seed": 42}
IMAGE = "concept.png"
BOOTSTRAP = """import runpy, sys, tempfile, zipfile
with tempfile.TemporaryDirectory() as code:
    with zipfile.ZipFile(sys.argv[0]) as archive:
        archive.extractall(code)
    sys.path.insert(0, code)
    runpy.run_module('l4_object', run_name='__main__')
"""


def bundle(path, hardware="L4"):
    if hardware not in ("L4", "T4"):
        raise ValueError("Unsupported GPU")
    scripts = Path(__file__).parent
    modules = scripts.parent / "modules"
    sources = [scripts / (name + ".py") for name in
               ("l4_object", "sdxl_diagnostics", "cpu_object", "transfer_worker", "runtime_profile")]
    sources.extend(modules / (name + ".py") for name in
                   ("cloud_acceptance", "sdxl", "blender_render", "drive_restore", "drive_sync"))
    with zipfile.ZipFile(path, "x") as archive:
        archive.writestr(zipfile.ZipInfo("__main__.py"), "import os\nos.environ['STUDIO_EXPECT_GPU'] = " + repr(hardware) + "\n" + BOOTSTRAP)
        for source in sources:
            archive.writestr(zipfile.ZipInfo(source.name), source.read_bytes())


def generate(records, work, boot, context):
    import cloud_acceptance as cloud
    context["stage"] = "validate_objects"
    if len(records) not in (1, 2):
        raise ValueError("expected pinned SDXL checkpoint")
    cache = work / "cache"
    assets = (cpu_object.WEIGHT,) if len(records) == 1 else (cpu_object.TOOLS, cpu_object.WEIGHT)
    restored = cpu_object.collect(records, cache, boot, context, assets)
    context["stage"] = "stage_checkpoint"
    checkpoint = work / cloud.CHECKPOINT
    checkpoint.parent.mkdir()
    os.link(cache / cpu_object.WEIGHT[2], checkpoint)
    prompt = work / "prompt.json"
    prompt.write_text(json.dumps(PROMPT))
    image = work / IMAGE
    context["stage"] = "sdxl_inference"
    hardware = os.environ.get("STUDIO_EXPECT_GPU", "L4")
    status = work / "sdxl-status.json"
    try:
        metrics = cloud.infer("sdxl", {"revision": cloud.COMFY_REV, "diagnostic": status}, work, prompt, image)
    except Exception as exc:
        context["failure"] = diagnostic.collect(status, exc, context["stage"])
        raise
    return dict(recipe=hardware.lower() + "-object-infer", hardware=hardware, drive_mounted=False,
                boot_sha256=restored["boot_sha256"], resources=restored["resources"],
                prompt=PROMPT, metrics=metrics, image_sha256=hashlib.sha256(image.read_bytes()).hexdigest())


def verify(path, private_tools=True, hardware="L4"):
    with zipfile.ZipFile(path) as archive:
        if archive.namelist() == ["receipt.json"] and archive.getinfo("receipt.json").file_size < 512:
            failure = json.loads(archive.read("receipt.json"))
            if diagnostic.valid(failure):
                detail = f'{hardware} failed: {failure["stage"]} / {failure["reason"]}'
                if "module" in failure:
                    detail += " / module=" + failure["module"]
                if failure["returncode"] is not None:
                    detail += f' / rc={failure["returncode"]}'
                raise ValueError(detail)
            raise ValueError("invalid L4 failure receipt")
        if (archive.namelist() != ["receipt.json", IMAGE] or archive.getinfo("receipt.json").file_size > 8192
                or not 0 < archive.getinfo(IMAGE).file_size <= 4 << 20):
            raise ValueError("invalid L4 output archive")
        r = json.loads(archive.read("receipt.json"))
        image = archive.read(IMAGE)
    if (r["recipe"] != hardware.lower() + "-object-infer" or r["hardware"] != hardware or r["drive_mounted"] is not False
            or not re.fullmatch("[0-9a-f]{64}", r["boot_sha256"]) or len(r["resources"]) != 1 + private_tools
            or r["prompt"] != PROMPT or hashlib.sha256(image).hexdigest() != r["image_sha256"]
            or not image.startswith(bytes.fromhex("89504e470d0a1a0a0000000d494844520000038000000300"))
            or not image.endswith(bytes.fromhex("0000000049454e44ae426082"))):
        raise ValueError("invalid L4 image or receipt")
    assets = (cpu_object.TOOLS, cpu_object.WEIGHT) if private_tools else (cpu_object.WEIGHT,)
    cpu_object.verify_resources(r["resources"], timeout=1800, assets=assets)
    metrics = r["metrics"]
    if (set(metrics) != {"device", "torch", "inference_seconds", "peak_allocated_bytes"}
            or not isinstance(metrics["device"], str) or hardware not in metrics["device"].split() or type(metrics["peak_allocated_bytes"]) != int
            or metrics["peak_allocated_bytes"] <= 0 or not math.isfinite(metrics["inference_seconds"])
            or not 0 < metrics["inference_seconds"] <= 1800):
        raise ValueError("invalid CUDA inference metrics")
    return r


def run(context):
    records = cpu_object.read_records()
    context["stage"] = "runtime"
    from google.colab import runtime
    if (not os.getenv("TBE_RUNTIME_ADDR") or not getattr(runtime, "_IS_EXTERNAL_COLAB", False)
            or os.path.ismount("/content/drive")):
        raise RuntimeError("expected unmounted hosted Colab")
    devices = subprocess.check_output(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], text=True).splitlines()
    if len(devices) != 1 or os.getenv("STUDIO_EXPECT_GPU", "L4") not in devices[0].split():
        raise RuntimeError("unexpected GPU allocation")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        work = Path(tmp)
        report = generate(records, work, boot, context)
        context["stage"] = "write_output"
        with zipfile.ZipFile(os.environ["STUDIO_OUTPUT"], "x") as archive:
            archive.writestr("receipt.json", json.dumps(report))
            archive.write(work / IMAGE, IMAGE)


def main():
    os.umask(0o077)
    context = {"stage": "read_tickets"}
    try:
        run(context)
    except Exception as exc:
        failure = context.get("failure")
        if not diagnostic.valid(failure):
            failure = diagnostic.failure(context["stage"], exc)
        with zipfile.ZipFile(os.environ["STUDIO_OUTPUT"], "w") as archive:
            archive.writestr("receipt.json", json.dumps(failure))


if __name__ == "__main__":
    main()
