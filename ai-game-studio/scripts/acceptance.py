"""Run a one-VM acceptance job from the extracted distribution."""
import sys
if sys.version_info < (3, 12) and __name__ == "__main__":  # ai-game-studio interpreter selection
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    for _dir in (_here, os.path.join(_here, 'scripts'), os.path.join(os.path.dirname(_here), 'scripts')):
        if os.path.isfile(os.path.join(_dir, '_pyguard.py')):
            sys.path.insert(0, _dir)
            import _pyguard
            _pyguard.ensure()
            break
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules"))
import cloud_acceptance


def worker_source():
    paths = [ROOT / "modules" / (name + ".py") for name in
             ("cloud_acceptance", "drive_restore", "drive_sync", "blender_render", "blender_exchange", "sdxl", "triposr")]
    paths.append(ROOT / "scripts/runtime_profile.py")
    files = {p.name: p.read_text() for p in paths}
    return f"""from pathlib import Path
import subprocess, sys, tempfile
with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
    root = Path(tmp)
    for name, source in {files!r}.items():
        (root / name).write_text(source)
    subprocess.run([sys.executable, str(root / 'cloud_acceptance.py')], check=True)
"""


def verify_extension(name, row):
    details = row.get("details", {})
    if not details.get("blender_version"):
        raise ValueError("Missing Blender version")
    if name == "optix":
        devices = details.get("devices")
        if (details.get("backend") != "OPTIX" or details.get("engine") != "CYCLES"
                or details.get("scene_device") != "GPU" or details.get("dimensions") != [640, 640]
                or not isinstance(devices, list) or not devices
                or any(not isinstance(d, str) or "L4" not in d.split() for d in devices)):
            raise ValueError("Missing OptiX L4 render evidence")
    else:
        if details.get("format") != name or details.get("empty_scene_before_reimport") is not True:
            raise ValueError("Missing clean-scene exchange evidence")
        for key in ("source_geometry", "reimport_geometry"):
            counts = details.get(key, {})
            if any(type(counts.get(k)) is not int or counts[k] <= 0
                   for k in ("vertices", "mesh_objects", "triangles")):
                raise ValueError("Missing geometry counts")
        if details["source_geometry"]["triangles"] != details["reimport_geometry"]["triangles"]:
            raise ValueError("Exchange triangle count differs")


def verify_delivery(path, profile):
    """Reconcile returned stage receipts with downloaded bytes before reporting success."""
    outputs = {"restore_sdxl": None, "sdxl": "concept.png", "restore_triposr": None,
               "triposr": "model.glb", "restore_blender": None, "blender": "render.png"}
    if "source" in profile:
        outputs = {"restore_project": "beacon.ts", **outputs}
    outputs.update({k: v for k, v in cloud_acceptance.EXTENSIONS.items() if k in profile.get("extensions", [])})
    with zipfile.ZipFile(path) as bundle:
        members = bundle.namelist()
        if len(set(members)) != len(members) or bundle.getinfo("report.json").file_size > 1024 * 1024:
            raise ValueError("Invalid acceptance archive directory")
        report = json.loads(bundle.read("report.json"))
        if set(report["stages"]) != set(outputs):
            raise ValueError("Incomplete acceptance stage receipts")
        expected = set()
        failed = False
        core_failed = False
        for name, filename in outputs.items():
            row = report["stages"][name]
            status = row["status"]
            if name in cloud_acceptance.EXTENSIONS and row.get("output") != filename:
                raise ValueError("Missing extension output name")
            if status == "passed" and not core_failed:
                if name in cloud_acceptance.EXTENSIONS:
                    verify_extension(name, row)
                if filename:
                    expected.add(filename)
            elif status == "failed" and not core_failed:
                core_failed = name not in cloud_acceptance.EXTENSIONS
                failed = True
            elif status != "skipped" or not core_failed:
                raise ValueError(f"Inconsistent acceptance stage: {name}")
        if profile.get("extensions") and report.get("core_status") != ("failed" if core_failed else "passed"):
            raise ValueError("Inconsistent core outcome")
        if report["status"] != ("failed" if failed else "passed"):
            raise ValueError("Inconsistent acceptance outcome")
        if set(report["artifacts"]) != expected or set(members) != expected | {"report.json"}:
            raise ValueError("Artifact receipts differ from archive members")
        for name in expected:
            info = bundle.getinfo(name)
            receipt = report["artifacts"][name]
            if not 0 < info.file_size <= 128 << 20 or info.file_size != receipt["bytes"]:
                raise ValueError(f"Invalid artifact size: {name}")
            h = hashlib.sha256()
            with bundle.open(info) as src:
                for block in iter(lambda: src.read(1 << 20), b""):
                    h.update(block)
            if h.hexdigest() != receipt["sha256"]:
                raise ValueError(f"Artifact checksum mismatch: {name}")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--budget-cu", required=True)
    parser.add_argument("--timeout", required=True)
    parser.add_argument("--allocation-attempts", type=int, choices=(1, 2), default=1)
    parser.add_argument("--native-drive", action="store_true", help="explicitly allow native Drive mounting")
    args = parser.parse_args(argv)
    if not args.native_drive:
        parser.error("unattended model resources unavailable before allocation")
    profile = json.loads(args.profile.read_bytes())
    cloud_acceptance.validate(profile)
    if args.output.exists():
        parser.error("Choose a new output file")
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "job.py"
        script.write_text(worker_source())
        request = Path(tmp) / "profile.json"
        request.write_text(json.dumps(profile, sort_keys=True))
        result = subprocess.run([sys.executable, str(ROOT / "scripts/compute.py"), "run",
                                 "--hardware", "L4", "--drive", "--budget-cu", args.budget_cu,
                                 "--allocation-attempts", str(args.allocation_attempts),
                                 "--timeout", args.timeout, "--script", str(script),
                                 "--input", str(request), "--output", str(args.output)])
    if result.returncode:
        return result.returncode
    report = verify_delivery(args.output, profile)
    summary = {"status": report["status"], "output": str(args.output)}
    if profile.get("extensions"):
        summary["core_status"] = report["core_status"]
        summary["extensions"] = {name: report["stages"][name]["status"] for name in profile["extensions"]}
    for name, stage in report["stages"].items():
        if stage["status"] == "failed":
            summary["failed_stage"] = name
            summary["error_type"] = stage["error_type"]
            break
    print(json.dumps(summary))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
