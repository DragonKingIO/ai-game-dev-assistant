"""Stage a user-maintained Linux runtime from a digest-pinned private Drive ZIP."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import zipfile


def rel(value):
    if not isinstance(value,str) or not value or value.startswith("/") or "\\" in value or any(p in ("",".","..") for p in value.split("/")):
        raise ValueError("Expected a relative POSIX path")
    return PurePosixPath(value)


def validate(profile):
    if not isinstance(profile,dict) or set(profile)-{"archive","sha256","env","python"}:
        raise ValueError("Unknown runtime profile field")
    rel(profile["archive"])
    digest=profile["sha256"]
    if not isinstance(digest,str) or len(digest)!=64 or set(digest)-set("0123456789abcdef"):
        raise ValueError("Expected SHA-256 of runtime archive")
    for key,value in profile.get("env",{}).items():
        if key not in {"PYTHONPATH","STUDIO_BLENDER","STUDIO_GODOT","STUDIO_SDXL_WEIGHTS","STUDIO_TRIPOSR","STUDIO_TRIPOSG","STUDIO_TRELLIS","STUDIO_KOKORO","STUDIO_REALESRGAN"}:
            raise ValueError("Unsupported runtime setting")
        rel(value)
    if "python" in profile:
        rel(profile["python"])


def execute(profile, job, drive_root="/content/drive/MyDrive"):
    validate(profile)
    drive=Path(drive_root).resolve(strict=True)
    archive=(drive/rel(profile["archive"])).resolve(strict=True)
    if not archive.is_relative_to(drive):
        raise ValueError("Archive outside MyDrive")
    h=hashlib.sha256()
    with archive.open("rb") as src:
        for block in iter(lambda:src.read(4<<20),b""):
            h.update(block)
    if h.hexdigest()!=profile["sha256"]:
        raise ValueError("Runtime archive digest differs")
    target=Path.cwd()/"runtime"
    target.mkdir()
    with zipfile.ZipFile(archive) as z:
        if sum(i.file_size for i in z.infolist())>shutil.disk_usage(target).free:
            raise ValueError("Insufficient instance disk for staged runtime")
        for member in z.infolist():
            path=target/rel(member.filename.rstrip("/"))
            mode=member.external_attr>>16
            if stat.S_IFMT(mode) not in (0,stat.S_IFDIR,stat.S_IFREG):
                raise ValueError("Only regular files and directories are supported")
            if member.is_dir():
                path.mkdir(parents=True,exist_ok=True)
                continue
            path.parent.mkdir(parents=True,exist_ok=True)
            with z.open(member) as src,path.open("xb") as dst:
                shutil.copyfileobj(src,dst,1<<20)
            path.chmod(0o700 if mode & 0o111 else 0o600)
    env=dict(os.environ)
    for key,value in profile.get("env",{}).items():
        env[key]=str((target/rel(value)).resolve(strict=True))
    program=Path.cwd()/"module_job.py"
    program.write_text(job)
    executable=target/rel(profile["python"]) if "python" in profile else sys.executable
    subprocess.run([str(executable),str(program)],check=True,env=env)
