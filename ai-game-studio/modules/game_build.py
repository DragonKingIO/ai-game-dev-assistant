"""Export a trusted Godot or LayaAir project ZIP using preinstalled tools."""
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile


def unpack(source, dest):
    # dest is a new private directory. Never restore mode bits or links.
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        if len(entries) > 50000 or sum(i.file_size for i in entries) > 8 * 1024**3:
            raise ValueError("Project archive exceeds extraction limits")
        seen = set()
        for info in entries:
            # miniprogram-ci emits "./" and "./game.js" for root entries.
            if info.orig_filename == "./" and info.is_dir():
                if "." in seen or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFDIR) or info.flag_bits & 1 or info.file_size:
                    raise ValueError("Invalid project root entry")
                seen.add(".")
                continue
            name = info.orig_filename.removeprefix("./").removesuffix("/")
            p = PurePosixPath(name)
            mode = stat.S_IFMT(info.external_attr >> 16)
            if (not p.parts or p.is_absolute() or p.as_posix() != name or ".." in p.parts
                    or any(c in name for c in ("\\", ":", "\x00")) or name in seen
                    or mode not in (0, stat.S_IFREG, stat.S_IFDIR) or info.flag_bits & 1):
                raise ValueError("Unsafe or duplicate archive member")
            seen.add(name)
            target = dest / p
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, target.open("xb") as out:
                    shutil.copyfileobj(src, out, 1024**2)


def run_godot(cmd, stage):
    # Godot can report a failed export with exit status 0. Keep its diagnostics
    # visible and do not publish an archive from a failed build.
    with tempfile.TemporaryFile() as log:
        result = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT)
        log.seek(0)
        error = False
        for line in log:
            sys.stderr.write(line.decode("utf-8", errors="replace"))
            error |= line.startswith((b"ERROR:", b"SCRIPT ERROR:"))
        if result.returncode:
            result.check_returncode()
        if error:
            raise RuntimeError(f"Godot {stage} reported errors despite exit status 0")


def build(project, dist):
    settings = project / "studio-target.json"
    request = json.loads(settings.read_text()) if settings.exists() else {}
    if (project / "project.godot").is_file():
        target = request.get("target", "Web")
        if target not in ("Web", "Android"):
            raise ValueError("Expected Web or Android")
        cmd = [os.getenv("STUDIO_GODOT", "godot"), "--headless", "--path", str(project)]
        is_web = target == "Web"
        product = dist / ("index.html" if is_web else "game.apk")
        import_cmd = [*cmd, "--import"]
        export_cmd = [*cmd, "--export-release" if is_web else "--export-debug", target, str(product)]
        if is_web:
            run_godot(import_cmd, "import")
            run_godot(export_cmd, "export")
        else:
            # Android emits ERROR lines even for successful debug exports,
            # including when falling back to the default project icon.
            subprocess.run(import_cmd, check=True)
            subprocess.run(export_cmd, check=True)
        if is_web and not list(dist.glob("*.wasm")):
            raise ValueError("Missing WebAssembly runtime")
    elif len(list(project.glob("*.laya"))) == 1:
        target = request.get("target", "WeChat")
        if target not in ("Web", "WeChat"):
            raise ValueError("Expected Web or WeChat for LayaAir")
        staged = Path.cwd() / "runtime/bin/layaair"
        cli = os.getenv("STUDIO_LAYA") or (str(staged) if staged.is_file() else "layaair")
        is_web = target == "Web"
        subprocess.run([cli, "build", "web" if is_web else "wxgame",
                        "-p", str(project), "-o", str(dist)], check=True)
        product = dist / ("index.html" if is_web else "game.js")
    else:
        raise ValueError("Expected project.godot or one .laya project at ZIP root")
    if not product.is_file() or not product.stat().st_size:
        raise ValueError("Build output missing")


def main():
    source = Path(os.environ["STUDIO_INPUT"])
    dest = Path(os.environ["STUDIO_OUTPUT"]).absolute()
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        root = Path(tmp)
        project, dist = root / "project", root / "dist"
        project.mkdir()
        dist.mkdir()
        unpack(source, project)
        build(project, dist)
        with zipfile.ZipFile(root / "result.zip", "w", zipfile.ZIP_DEFLATED) as out:
            for p in sorted(dist.rglob("*")):
                if p.is_symlink() or not (p.is_file() or p.is_dir()):
                    raise ValueError("Unsupported build artifact")
                if p.is_file():
                    out.write(p, p.relative_to(dist))
        (root / "result.zip").replace(dest)


if __name__ == "__main__":
    main()
