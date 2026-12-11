"""Package the owned UE validation project's build products and filesystem DDC."""
import gzip
import hashlib
import io
import json
from pathlib import PurePosixPath
import os
import stat
import subprocess
import tarfile


MAX_BYTES = 24 << 30
ROOTS = {"native": {"UE5ColabSmoke.uproject", "Source", "Config", "Content",
                    "Binaries", "Intermediate", "Plugins"}, "ddc": None}
PROJECT_UBT_CONFIG = "Saved/UnrealBuildTool/BuildConfiguration.xml"
HOME_UBT_CONFIG = {
    ".config/Unreal Engine/UnrealBuildTool/BuildConfiguration.xml",
    ".config/Epic/UnrealEngine/Intermediate/Build/UnrealBuildTool.Env.BuildConfiguration.xml",
}
# Only UBT's empty defaults belong in this fixed fixture cache. In particular,
# never archive a worker's toolchain credentials or arbitrary home configuration.
DEFAULT_UBT_CONFIG = {
    "55497edee9ac79430c13a230e53dcc12ad645984115e5a6236b03dced779b929",
    "1ca25f9ed48cd44cfb43fa3f35291ee15f445efdcc2ebccb544fb0f11011910f",
}
UBT_ENTRIES = {"native/" + PROJECT_UBT_CONFIG} | {"ubt-home/" + path for path in HOME_UBT_CONFIG}


def cache_member(name):
    path = PurePosixPath(name)
    if (str(path) != name or path.is_absolute() or len(path.parts) < 2
            or ".." in path.parts or "\\" in name):
        raise ValueError("Invalid development cache member")
    if name in UBT_ENTRIES:
        return path
    root, category = path.parts[:2]
    if root not in ROOTS or (ROOTS[root] is not None and category not in ROOTS[root]):
        raise ValueError("Unexpected native project cache member")
    return path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(output, identity, native, ddc, home):
    entries = {}
    for prefix, source in (("native", native), ("ddc", ddc)):
        for path in source.rglob("*"):
            name = prefix + "/" + path.relative_to(source).as_posix()
            if prefix == "native" and path.relative_to(source).parts[0] not in ROOTS["native"]:
                continue
            if path.is_symlink():
                raise ValueError("Symbolic links cannot be persisted in UE caches")
            if path.is_file():
                entries[name] = path
            elif not path.is_dir():
                raise ValueError("Special files cannot be persisted in UE caches")
    for name in UBT_ENTRIES:
        root, path = name.split("/", 1)
        anchor = home if root == "ubt-home" else native
        source = anchor / path
        if (source.resolve() != anchor.resolve() / path or not source.is_file() or source.stat().st_size > 4096
                or digest(source) not in DEFAULT_UBT_CONFIG):
            raise ValueError("Expected the fixed fixture's generated UBT configuration: " + name)
        entries[name] = source
    ensure_complete(entries)
    if sum(path.stat().st_size for path in entries.values()) > MAX_BYTES:
        raise ValueError("Development cache exceeds the uncompressed size limit")
    inventory = {name: digest(path) for name, path in sorted(entries.items())}
    metadata = json.dumps({"schema": 2, "identity": identity, "files": inventory},
                          sort_keys=True, separators=(",", ":")).encode()
    with output.open("xb") as stream, gzip.GzipFile(fileobj=stream, mode="wb", mtime=0, filename="") as zipped, \
            tarfile.open(mode="w", fileobj=zipped) as archive:
        header = tarfile.TarInfo("cache.json")
        header.size = len(metadata)
        archive.addfile(header, io.BytesIO(metadata))
        for name, path in sorted(entries.items()):
            archive.add(path, name, recursive=False)
    return inventory


def ensure_complete(entries):
    if ("native/UE5ColabSmoke.uproject" not in entries
            or not any(name.startswith("native/Source/") for name in entries)
            or not any(name.startswith("native/Binaries/Linux/") for name in entries)
            or not any(name.startswith("native/Intermediate/") for name in entries)
            or not any(name.startswith("ddc/") for name in entries)):
        raise ValueError("Expected native project, build products and filesystem DDC")


def extract(source, staging, identity):
    with tarfile.open(source, "r:*") as archive:
        members = archive.getmembers()
        if (not members or len(members) > 60_000 or not all(m.isfile() for m in members)
                or sum(m.size for m in members) > MAX_BYTES):
            raise ValueError("Invalid development cache archive")
        names = {member.name for member in members}
        if len(names) != len(members) or "cache.json" not in names:
            raise ValueError("Missing or duplicate development cache metadata")
        header = archive.getmember("cache.json")
        if not 0 < header.size <= 16 << 20:
            raise ValueError("Invalid development cache metadata size")
        with archive.extractfile(header) as stream:
            metadata = json.load(stream)
        expected = metadata.get("files")
        schema = metadata.get("schema")
        if (schema not in (1, 2) or metadata.get("identity") != identity
                or not isinstance(expected, dict) or set(expected) != names - {"cache.json"}):
            raise ValueError("Development cache environment or inventory differs")
        ubt_files = UBT_ENTRIES.intersection(expected)
        if (schema == 1 and ubt_files) or (schema == 2 and (
                ubt_files != UBT_ENTRIES
                or any(expected[name] not in DEFAULT_UBT_CONFIG for name in UBT_ENTRIES))):
            raise ValueError("Development cache UBT configuration differs")
        ensure_complete(expected)
        for member in members:
            if member.name == "cache.json":
                continue
            target = staging / cache_member(member.name)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with archive.extractfile(member) as stream, target.open("xb") as out:
                checksum = hashlib.sha256()
                while block := stream.read(4 << 20):
                    out.write(block)
                    checksum.update(block)
            if checksum.hexdigest() != expected[member.name]:
                raise ValueError("Development cache entry differs: " + member.name)
            target.chmod(0o700 if member.mode & 0o111 else 0o600)
            os.utime(target, (member.mtime, member.mtime))
    return expected


def publish_restored(staging, native, ddc, user, home):
    if os.path.lexists(native):
        raise FileExistsError("A local native project already exists")
    incoming = staging / "ddc"
    ubt_configs = []
    for name in sorted(HOME_UBT_CONFIG):
        source = staging / "ubt-home" / name
        if not source.is_file():
            continue
        target = home / name
        if target.resolve() != home.resolve() / name or (os.path.lexists(target) and (
                not target.is_file() or digest(target) != digest(source)
                or target.stat().st_mtime_ns != source.stat().st_mtime_ns)):
            raise ValueError("Existing UBT configuration differs from the requested cache")
        ubt_configs.append((source, target))
    reused = 0
    for path in incoming.rglob("*"):
        if path.is_dir():
            continue
        target = ddc / path.relative_to(incoming)
        if os.path.lexists(target):
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode) or digest(target) != digest(path):
                raise ValueError("Existing DDC entry differs from the requested cache")
            reused += 1
    subprocess.run(["chown", "-R", f"{user.pw_uid}:{user.pw_gid}", str(staging)],
                   check=True, timeout=60)
    added = 0
    for path in incoming.rglob("*"):
        if not path.is_file():
            continue
        target = ddc / path.relative_to(incoming)
        if not target.exists():
            parent = ddc
            for part in path.relative_to(incoming).parts[:-1]:
                parent /= part
                if not os.path.lexists(parent):
                    parent.mkdir(mode=0o700)
                    os.chown(parent, user.pw_uid, user.pw_gid)
                elif parent.is_symlink() or not parent.is_dir():
                    raise ValueError("Unexpected DDC directory")
            os.link(path, target)
            added += 1
    for source, target in ubt_configs:
        if target.exists():
            continue
        parent = home
        for part in target.relative_to(home).parts[:-1]:
            parent /= part
            if not parent.exists():
                parent.mkdir(mode=0o700)
                os.chown(parent, user.pw_uid, user.pw_gid)
            elif parent.is_symlink() or not parent.is_dir():
                raise ValueError("Unexpected UBT configuration directory")
        os.link(source, target)
    (staging / "native").rename(native)
    return {"ddc_entries_added": added, "ddc_entries_reused": reused,
            "ubt_configuration_files": len(ubt_configs) + int((native / PROJECT_UBT_CONFIG).is_file())}
