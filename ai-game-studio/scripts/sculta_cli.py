"""Owner-only Sculta-Pipe adapter. Geometry only, no rendering or network jobs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from asset_format import digest, inspect_glb

MAX_SOURCE = 256 * 1024
MAX_GLB = 64 * 1024 * 1024


def configure(parser):
    parser.add_argument("input", type=Path, help="Trusted UTF-8 .sculta script")
    parser.add_argument("--output", type=Path, required=True, help="New multi-part .glb file")


def executable():
    override = os.environ.get("STUDIO_SCULTA")
    if override:
        path = Path(override)
        if not path.is_absolute():
            raise ValueError("STUDIO_SCULTA must be an absolute executable path")
    else:
        path = Path(shutil.which("sculta") or Path.home() / ".local/bin/sculta")
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("Install the optional Sculta CLI or set STUDIO_SCULTA. See references/sculta.md")
    return str(path.resolve())


def run(args, publish):
    src, dest = args.input, args.output
    if src.suffix.lower() != ".sculta" or not src.is_file():
        raise ValueError("Expected a regular .sculta source file")
    if dest.suffix.lower() != ".glb" or os.path.lexists(dest):
        raise ValueError("Choose a new .glb output path")
    with src.open("rb") as stream:
        code = stream.read(MAX_SOURCE + 1)
    if len(code) > MAX_SOURCE or not code.decode("utf-8").strip():
        raise ValueError("Expected nonempty UTF-8 source up to 256 KiB")
    exe = executable()
    with tempfile.TemporaryDirectory() as tmp:
        start = time.monotonic()
        try:
            version = subprocess.run([exe, "--version"], cwd=tmp, capture_output=True,
                                     timeout=5, check=True).stdout.decode().strip()
            if not version.startswith("sculta "):
                raise ValueError("Expected the native Sculta CLI")
            proc = subprocess.run([exe, "eval", "--strict", "--no-fs", "--scene", "--json",
                                   "--out", "scene.glb"], input=code, capture_output=True,
                                  timeout=60, cwd=tmp)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise ValueError("Sculta timed out or could not report its version") from exc
        if proc.returncode:
            detail = (proc.stderr or proc.stdout).decode(errors="replace")[:800]
            raise ValueError(f"Sculta export failed ({proc.returncode}) {detail}")
        report = json.loads(proc.stdout)
        parts = report.get("parts", {})
        if not report.get("ok") or not parts or report.get("boolean_approximate"):
            raise ValueError("Expected exact, nonempty Sculta geometry")
        for name, part in parts.items():
            if (not part.get("watertight") or not part.get("consistent_winding")
                    or any(part.get(k) != 0 for k in ("non_manifold_edges", "non_manifold_verts",
                                                      "boundary_edges", "degenerate_faces", "nan_verts"))):
                raise ValueError(f"Geometry check failed for {name}")
        out = Path(tmp) / "scene.glb"
        if out.is_symlink() or not out.is_file() or out.stat().st_size > MAX_GLB:
            raise ValueError("Missing or oversized Sculta output")
        data = out.read_bytes()
    info = inspect_glb(data, limit=MAX_GLB)
    publish(dest, data)
    return {"ok": True, "operation": "sculta", "engine": version, "allocated": False,
            "source_sha256": digest(code), "output": str(dest), "bytes": len(data),
            "sha256": digest(data), "parts_checked": len(parts), "asset": info,
            "elapsed_ms": round(1000 * (time.monotonic() - start), 2)}
