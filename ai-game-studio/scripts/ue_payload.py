"""Prepare one owner CLI workspace-exec payload from the checked acceptance ZIP."""
import argparse
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path


WORKER_SHA256 = "1ee1aeb334c4067c61884c389a61297c6280d925b0f94e1d511d673aab02ddec"
ENGINE = "UE5ColabLab/engine/Linux_Unreal_Engine_5.8.4.zip"
PROJECT_SHA = "5577d0106537da0a967a8a71d03a65d2dde564abae60cbdc18c7b1ca17c97385"
MAP = "/Game/CloudDrive/CityCircuit"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True, help="Reviewed distribution ZIP (not an engine download)")
    parser.add_argument("--bundle-sha256", required=True, help="Expected SHA-256 from trusted distributor, not calculated from an untrusted upload")
    parser.add_argument("workspace_id")
    parser.add_argument("stage", choices=("cold", "warm", "compile", "package"))
    parser.add_argument("--project-archive", required=True, help="Confirmed project path relative to MyDrive")
    parser.add_argument("--engine-archive", default=ENGINE, help="Confirmed engine path relative to MyDrive")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{32}", args.workspace_id):
        parser.error("Expected the issued workspace ID")
    for path in (args.engine_archive, args.project_archive):
        if any(part in {"", ".", ".."} for part in path.split("/")) or "\\" in path or "\0" in path:
            parser.error("Expected a relative MyDrive path")

    # Verify and consume the very same bytes; neither a file path nor a
    # sidecar delivered alongside an arbitrary ZIP is a release trust anchor.
    if not args.bundle.is_file() or args.bundle.stat().st_size > (16 << 20):
        parser.error("expected distribution ZIP of at most 16 MiB")
    data = args.bundle.read_bytes()
    if not re.fullmatch(r"[a-f0-9]{64}",args.bundle_sha256) or hashlib.sha256(data).hexdigest() != args.bundle_sha256:
        raise ValueError("Acceptance ZIP differs from the expected trusted SHA-256")
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        # Independently retain the reviewed worker hash. A caller-supplied ZIP hash alone is insufficient.
        worker_info = bundle.getinfo("ai-game-studio/unreal/job.py")
        if worker_info.file_size > 1 << 20: raise ValueError("Unexpected worker size")
        job = bundle.read(worker_info)
        if hashlib.sha256(job).hexdigest() != WORKER_SHA256: raise ValueError("UE worker is not the reviewed version")

    stage = args.stage
    cfg = {"project_archive": args.project_archive, "project_sha256": PROJECT_SHA}
    if stage == "cold":
        cfg["engine_archive"] = args.engine_archive
    if stage in {"cold", "warm"}:
        cfg.update(action="render", uproject="CloudDrive/CloudDrive.uproject", map=MAP,
                   camera="Boulevard camera", width=1920, height=1080, verify_mcp=stage == "cold")
    else:
        cfg.update(action=stage, uproject="UE5ColabSmoke/UE5ColabSmoke.uproject")
        if stage == "compile":
            cfg.update(target="UE5ColabSmokeEditor", incremental_source="Source/UE5ColabSmoke/UE5ColabSmoke.cpp")
        else:
            cfg.update(target="UE5ColabSmoke", map=MAP)

    workspace = "/content/studio-" + args.workspace_id
    source = f'''from pathlib import Path
import json, os, subprocess, sys

root = Path({workspace!r})
drive = Path("/content/drive")
if not root.is_dir() or root.is_symlink() or not os.path.ismount(drive):
    raise RuntimeError("Expected the owned workspace and a real Drive mount")
mount = (drive / "MyDrive").resolve(strict=True)
stage = {stage!r}
cfg = {cfg!r}
for field in ("engine_archive", "project_archive"):
    if field in cfg:
        archive = (mount / cfg[field]).resolve(strict=True)
        size = 39819212076 if field == "engine_archive" else 89615879
        if not archive.is_relative_to(mount) or not archive.is_file() or archive.stat().st_size != size:
            raise ValueError("Archive unavailable or wrong size: " + field)

worker = root / f"ue-{{stage}}.py"
descriptor = root / f"ue-{{stage}}.json"
output = root / f"ue-{{stage}}.zip"
log = root / f"ue-{{stage}}.log"
with worker.open("xb") as stream:
    stream.write({job!r})
with descriptor.open("x", encoding="utf-8") as stream:
    json.dump(cfg, stream)
with log.open("xb") as stream:
    env = dict(os.environ, STUDIO_UE_DRIVE=str(mount), STUDIO_INPUT=str(descriptor), STUDIO_OUTPUT=str(output))
    env.pop("STUDIO_UE_ENGINE", None)
    proc = subprocess.Popen([sys.executable, "-B", str(worker)], env=env, cwd=root,
                            stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                            start_new_session=True)
print(json.dumps({{"stage": stage, "worker_pid": proc.pid, "result": output.name, "log": log.name}}))
'''
    if len(source.encode("utf-8")) > 65536:
        raise ValueError("Payload exceeds workspace-exec input cap")
    print(source, end="")


if __name__ == "__main__":
    main()
