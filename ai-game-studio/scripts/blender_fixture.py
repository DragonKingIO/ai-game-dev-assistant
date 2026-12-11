"""Bake the bundled minimal QA scene in a private directory on the owner host."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


def run(output):
    if os.path.lexists(output):
        raise FileExistsError(output)
    binary = os.getenv("STUDIO_BLENDER") or shutil.which("blender")
    if not binary:
        raise ValueError("Background Blender is required")
    script = Path(__file__).resolve().parents[1] / "modules/blender_qa_fixture.py"
    with tempfile.TemporaryDirectory(dir=output.parent.resolve(strict=True)) as tmp:
        work = Path(tmp)
        assets = work / "artifacts"
        subprocess.run([binary, "--background", "--factory-startup", "--disable-autoexec",
                        "--python-exit-code", "1", "--python", str(script), "--", str(assets)],
                       cwd=work, stdin=subprocess.DEVNULL, stdout=sys.stderr,
                       timeout=300, check=True)
        receipt = json.loads((assets / "receipt.json").read_bytes())
        archive = work / "bundle.zip"
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED) as bundle:
            for name in ("QA.blend", "QA_LOD0.glb", "QA_LOD1.glb", "albedo.png", "receipt.json"):
                bundle.write(assets / name, name)
        os.link(archive, output)
    return receipt
