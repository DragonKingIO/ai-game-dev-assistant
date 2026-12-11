"""Owner-only offline build using a trusted, preinstalled miniprogram-ci SDK."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from game_build import unpack


def hash_stream(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def offline_command(work):
    if sys.platform == "darwin":
        policy = ('(version 1)(allow default)(deny network*)(deny file-write*)'
                  '(allow file-write* (subpath (param "WORK")) (literal "/dev/null"))')
        return ["/usr/bin/sandbox-exec", "-D", "WORK=" + str(work), "-p", policy]
    if sys.platform.startswith("linux"):
        return ["unshare", "--user", "--map-root-user", "--net", "--"]
    raise ValueError("A macOS sandbox or Linux network namespace is required")


def run(sdk, source, destination):
    sdk = sdk.resolve(strict=True)
    destination = destination.absolute()
    if os.path.lexists(destination):
        raise FileExistsError("Output directory already exists")
    node = shutil.which("node")
    if not node:
        raise ValueError("Node.js required")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        work = Path(tmp).resolve()
        project = work / "project"
        project.mkdir()
        with source.open("rb") as stream:
            input_hash = hash_stream(stream)
            unpack(stream, project)
        config = json.loads((project / "project.config.json").read_text(encoding="utf-8"))
        root = (project / (config.get("miniprogramRoot") or ".")).resolve()
        root.relative_to(project)
        if config.get("compileType") != "game" or not all((root / f).is_file() for f in ("game.js", "game.json")):
            raise ValueError("Expected a WeChat game with game.js and game.json")
        home, temp = work / "home", work / "tmp"
        home.mkdir()
        temp.mkdir()
        env = dict(PATH=os.path.dirname(node) + os.pathsep + os.defpath,
                   HOME=str(home), CFFIXED_USER_HOME=str(home), TMPDIR=str(temp),
                   XDG_CACHE_HOME=str(home / "cache"))
        cmd = offline_command(work) + [node, str(Path(__file__).with_suffix(".cjs")), str(sdk), str(project)]
        status = subprocess.run(cmd, cwd=work, env=env, stdout=sys.stderr).returncode
        if status:
            raise ValueError(f"Offline SDK process exited with status {status}")
        archive = work / "compiled.zip"
        receipt_path = work / "receipt.json"
        receipt = json.loads(receipt_path.read_text())
        expected = {item["name"]: item["sha256"] for item in receipt["files"]}
        observed = {}
        with zipfile.ZipFile(archive) as bundle:
            for item in bundle.infolist():
                if item.is_dir():
                    continue
                name = item.filename.removeprefix("./")
                if name in observed:
                    raise ValueError("Duplicate compiled ZIP entry")
                with bundle.open(item) as stream:
                    observed[name] = hash_stream(stream)
        if expected != observed:
            raise ValueError("Compiled ZIP differs from SDK result")
        with archive.open("rb") as stream:
            receipt.update(inputSha256=input_hash, zipSha256=hash_stream(stream), sdkExit=status)
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        destination.mkdir(mode=0o700)
        try:
            archive.rename(destination / archive.name)
            receipt_path.rename(destination / receipt_path.name)
        except BaseException:
            shutil.rmtree(destination)
            raise
    return {"output": str(destination / archive.name), "receipt": str(destination / receipt_path.name)}
