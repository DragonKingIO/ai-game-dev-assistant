"""Owner-only asset exchange using the same Blender module as cloud acceptance."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from asset_format import LIMIT, inspect_glb


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def run(source, output, fmt):
    if fmt not in ("glb", "fbx", "gltf"):
        raise ValueError("Unsupported destination format")
    binary = shutil.which("blender")
    if binary is None:
        raise ValueError("Background Blender is required")
    # Blender locates its bundled Python and assets relative to its executable.
    binary = Path(binary).resolve(strict=True)
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    source = source.resolve(strict=True)
    if source.stat().st_size > LIMIT:
        raise ValueError("GLB exceeds owner CLI input limit")
    raw = source.read_bytes()
    inspect_glb(raw)
    script = Path(__file__).resolve().parents[1] / "modules/blender_exchange.py"
    with tempfile.TemporaryDirectory(dir=output.parent.resolve(strict=True)) as tmp:
        work = Path(tmp)
        model = work / "source.glb"
        model.write_bytes(raw)
        folder = work / "output"
        folder.mkdir()
        receipt = work / "geometry.json"
        dest = folder / ("model." + fmt)
        log_path = work / "blender.log"
        with log_path.open("wb") as log:
            process = subprocess.run([binary, "-b", "--factory-startup", "--disable-autoexec",
                                      "--python-exit-code", "1", "--python", str(script)],
                                     cwd=work, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                     timeout=300, env=dict(os.environ, MODEL=str(model),
                                     EXCHANGE_OUTPUT=str(dest), EXCHANGE_RECEIPT=str(receipt)))
        if process.returncode:
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 64 * 1024))
                sys.stderr.write(log.read().decode("utf-8", errors="replace"))
            raise ValueError(f"Blender exchange failed with exit code {process.returncode}")
        if not dest.is_file() or not dest.stat().st_size:
            raise ValueError("Missing converted model")
        report = json.loads(receipt.read_bytes())
        report["source_sha256"] = hashlib.sha256(raw).hexdigest()
        archive = work / "model.zip"
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED) as bundle:
            report["files"] = []
            for path in sorted(folder.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    name = path.relative_to(folder).as_posix()
                    report["files"].append(dict(path=name, sha256=checksum(path), bytes=path.stat().st_size))
                    bundle.write(path, name)
            bundle.writestr("receipt.json", json.dumps(report))
        os.link(archive, output)
    return report
