"""Prepare a registered module and its private Linux runtime for upload without Drive."""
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
import shutil
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import runtime_profile


def prepare(module, profile_path, source, destination):
    entries = json.loads((ROOT / "references/catalog.json").read_text())
    entry = next((item for item in entries if item["id"] == module), None)
    if entry and entry["id"] == "auto-rig":
        raise ValueError("Use studio.py auto-rig with a local GLB")
    if not entry or not entry["script"] or entry["drive"] or entry["script"] == "unreal/job.py":
        raise ValueError("Choose a registered asset or game build module")
    profile = json.loads(profile_path.read_text())
    runtime_profile.validate(profile)
    archive = (profile_path.parent / profile["archive"]).resolve(strict=True)
    destination = destination.absolute()
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "prepared"
        stage.mkdir()
        h = hashlib.sha256()
        with zipfile.ZipFile(stage / "input.zip", "x", zipfile.ZIP_STORED) as bundle:
            with archive.open("rb") as src, bundle.open("runtime.zip", "w", force_zip64=True) as out:
                for block in iter(lambda: src.read(4 << 20), b""):
                    h.update(block)
                    out.write(block)
            if h.hexdigest() != profile["sha256"]:
                raise ValueError("Local runtime archive SHA-256 mismatch")
            bundle.write(source, "payload")
        profile["archive"] = "runtime.zip"
        script = (ROOT / entry["script"]).read_text()
        wrapper = Path(runtime_profile.__file__).read_text()
        # The uploaded entry contains the registered job and digest. The input
        # ZIP supplies only the two data streams and never selects the job.
        wrapper += '''
import tempfile
with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
    root = Path(temp)
    with zipfile.ZipFile(os.environ["STUDIO_INPUT"]) as bundle:
        if sorted(bundle.namelist()) != ["payload", "runtime.zip"]:
            raise ValueError("Expected payload and runtime.zip")
        for name in ("payload", "runtime.zip"):
            with bundle.open(name) as src, (root/name).open("xb") as out:
                shutil.copyfileobj(src, out, 4 << 20)
    os.environ["STUDIO_INPUT"] = str(root/"payload")
'''
        wrapper += f"    execute({profile!r}, {script!r}, root)\n"
        (stage / "job.py").write_text(wrapper)
        destination.mkdir()  # Exclusive reservation; never replace a caller's directory.
        try:
            for name in ("job.py", "input.zip"):
                (stage / name).rename(destination / name)
        except BaseException:
            shutil.rmtree(destination)
            raise
    return {"hardware": entry["hardware"], "script": str(destination/"job.py"),
            "input": str(destination/"input.zip"), "drive": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module")
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.module, args.runtime, args.input, args.output_dir), indent=2))
