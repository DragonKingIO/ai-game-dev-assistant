"""Remote worker. Runs only inside the named, supervised Colab workspace."""
from pathlib import Path
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import time
import zipfile


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(cfg):
    root = Path("/content") / ("studio-" + cfg["id"])
    if root.resolve() != root or Path.cwd() != root:
        raise ValueError("wrong workspace")
    start = time.perf_counter()
    import bpy
    from PIL import Image
    spec = cfg["spec"]
    files = {}
    for name in spec["files"]:
        p = root / name
        if p.is_symlink() or not p.is_file():
            raise ValueError("missing or unsafe benchmark input")
        files[name] = digest(p)
    spec["files"] = files
    spec["blender"] = bpy.app.version_string
    gpu = subprocess.check_output(["nvidia-smi","--query-gpu=name,memory.total",
        "--format=csv,noheader,nounits"], text=True, timeout=8).strip().splitlines()
    if len(gpu) != 1:
        raise ValueError("expected one GPU")
    name, mib = gpu[0].rsplit(",", 1)
    if not re.fullmatch(cfg["expected"], name.strip(), re.I):
        raise ValueError("provider GPU does not match the leased model")
    if spec["scene"]:
        bpy.ops.wm.open_mainfile(filepath=str(root / spec["scene"]), use_scripts=False)
        prepare = lambda k: bpy.context.scene.frame_set(k)
    else:
        # Explicit owner-trusted setup script. No local execution of scene code.
        prepare = runpy.run_path(str(root / spec["driver"]))["prepare_frame"]
    prefs = bpy.context.preferences.addons["cycles"].preferences
    prefs.compute_device_type = spec["backend"]
    prefs.refresh_devices()
    for d in prefs.devices:
        d.use = d.type == spec["backend"]
    devices = [d.name for d in prefs.devices if d.use]
    if len(devices) != 1 or not re.fullmatch(cfg["expected"], devices[0], re.I):
        raise ValueError("need one compatible Cycles GPU and no CPU rendering")
    result = dict(schema="studio/cycles-v1", workspace=cfg["id"], hardware=cfg["hardware"],
                  gpu=name.strip(), device=devices[0], memory_mib=int(mib), spec=spec,
                  setup_s=time.perf_counter()-start, frames=[])
    base = cfg["key"]
    with zipfile.ZipFile(base+".partial","x") as out:
        for i, k in enumerate(spec["frames"]):
            path = root / (base+"-"+str(i)+".jpg")
            begin = time.perf_counter()
            prepare(k)
            scene = bpy.context.scene
            scene.render.engine = "CYCLES"
            scene.cycles.device = "GPU"
            scene.cycles.samples = spec["samples"]
            scene.render.resolution_percentage = 100
            scene.render.resolution_x,scene.render.resolution_y = spec["size"]
            scene.render.image_settings.file_format = "JPEG"
            scene.render.image_settings.quality = 97
            scene.render.filepath = str(path)
            if [d.name for d in prefs.devices if d.use] != devices:
                raise ValueError("device selection changed")
            ready = time.perf_counter()
            if "FINISHED" not in bpy.ops.render.render(write_still=True):
                raise ValueError("render cancelled")
            end = time.perf_counter()
            with Image.open(path) as img:
                if img.size != tuple(spec["size"]) or not any(a != b for a,b in img.convert("RGB").getextrema()):
                    raise ValueError("blank or wrong-sized frame")
            out.write(path, f"{i}.jpg")
            result["frames"].append(dict(index=k, seconds=end-begin, render_s=end-ready,
                                         sha256=digest(path)))
            print("frame", k, end-begin, flush=True)
            path.unlink()
        result["epoch"] = time.time()
        out.writestr("report.json",json.dumps(result,allow_nan=False))
    os.rename(base+".partial",base+".zip")


if __name__ == "__main__":
    run(json.loads(sys.argv[1]))
