"""Validate the bounded receipt and artifacts returned by the Godot CPU fixture."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import zipfile

EDITOR_SHA = "cadd3204e728a35d3f13adb7fd0d7902636b79f6b95c40c265eb73b6c35329e4"
EDITOR_BYTES = 77860424
TEMPLATE_SHA = "f298490b8d44d934be425a5a65a51bf15f422428b229a06a6e11d9ffea248011"
TEMPLATE_BYTES = 1281349702
LINUX_TEMPLATE_BYTES = 73519416
LINUX_TEMPLATE_SHA = "d9f79ab89b5ae369aeed11c6052d402e8218cd503bf85b4a235f9c30c46a7c63"
LINUX_TEMPLATE_PACKED_BYTES = 28311148
VERSION = "4.7.2.stable.official.ed1daf0bf"
STAGES = ("version", "import", "edit", "source", "export", "packed")
LIMITS = {"receipt.json": 8192, "Main.tscn": 16384, "fixture.pck": 4 << 20,
          **{s + ".log": 65536 for s in STAGES}}
NATIVE_STAGES = (*STAGES, "native_export", "native_run")
NATIVE_LIMITS = {**LIMITS, "standalone/fixture.x86_64": 80 << 20, "standalone/fixture.pck": 4 << 20,
                 "native_export.log": 65536, "native_run.log": 65536}
ARCHIVE_LIMIT = sum(LIMITS.values()) + 16384
NATIVE_ARCHIVE_LIMIT = sum(NATIVE_LIMITS.values()) + 65536


def require(value, message):
    if not value:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pck_members(data):
    require(len(data) >= 108, "short PCK")
    magic, version, major, minor, patch, flags, base, directory = struct.unpack_from("<4s5I2Q", data)
    require((magic, version, major, minor, patch) == (b"GDPC", 4, 4, 7, 2)
            and flags == 2 and 40 <= base <= directory <= len(data) - 4, "unexpected PCK header")
    count, = struct.unpack_from("<I", data, directory)
    require(0 < count <= 256, "invalid PCK member count")
    cursor = directory + 4
    names = set()
    for _ in range(count):
        require(cursor + 4 <= len(data), "short PCK directory")
        length, = struct.unpack_from("<I", data, cursor)
        cursor += 4
        require(0 < length <= 1024 and cursor + length + 36 <= len(data), "invalid PCK entry")
        name = data[cursor:cursor+length].rstrip(b"\0").decode()
        cursor += length
        start, size, digest, flags = struct.unpack_from("<QQ16sI", data, cursor)
        cursor += 36
        require(flags == 0 and name not in names and base + start + size <= directory, "invalid PCK payload")
        payload = data[base+start:base+start+size]
        require(hashlib.md5(payload).digest() == digest, "PCK member checksum mismatch")
        names.add(name)
    return names


def linux_x86_64_elf(data):
    return len(data) >= 64 and data[:7] == b"\x7fELF\x02\x01\x01" and data[18:20] == b"\x3e\x00"


def validate(path, *, native=False):
    limits = NATIVE_LIMITS if native else LIMITS
    order = NATIVE_STAGES if native else STAGES
    require(0 < path.stat().st_size <= (NATIVE_ARCHIVE_LIMIT if native else ARCHIVE_LIMIT), "invalid result ZIP size")
    with zipfile.ZipFile(path) as z:
        if z.namelist() == ["failure.json"] and z.getinfo("failure.json").file_size <= 16384:
            failure = json.loads(z.read("failure.json"))
            raise ValueError(str(failure.get("error", "Godot worker failed"))[:8192])
        members = z.infolist()
        require(len(members) == len(limits) and set(z.namelist()) == set(limits), "unexpected result members")
        for m in members:
            allowed = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) if native else (zipfile.ZIP_STORED,)
            require(m.compress_type in allowed and 0 < m.file_size <= limits[m.filename],
                    "invalid member size or compression")
            if m.filename == "standalone/fixture.x86_64":
                require(m.create_system == 3 and m.external_attr >> 16 == 0o100755,
                        "Linux export is missing ZIP executable metadata")
        data = {name: z.read(name) for name in limits}
    receipt = json.loads(data.pop("receipt.json"))
    require(receipt["fixture"] == ("godot-linux-native-v1" if native else "godot-linux-cpu-v1") and receipt["platform"] == "Linux/x86_64"
            and receipt["editor_sha256"] == EDITOR_SHA and receipt["editor_bytes"] == EDITOR_BYTES,
            "unexpected fixture, platform or editor")
    require(receipt["artifacts"] == {k: {"bytes": len(v), "sha256": sha(v)} for k,v in data.items()},
            "artifact digest mismatch")
    stages = receipt["stages"]
    require(list(stages) == list(order), "missing or unordered stages")
    for stage in order:
        require(stages[stage]["exit"] == 0 and type(stages[stage]["elapsed_ms"]) is int
                and stages[stage]["elapsed_ms"] >= 0, "invalid stage result")
        log = data[stage + ".log"].decode()
        require("SCRIPT ERROR:" not in log and "ERROR:" not in log, "Godot diagnostic in stage " + stage)
    require(VERSION in data["version.log"].decode().splitlines(), "incorrect engine version")
    for stage, marker in (("edit", "STUDIO_EDIT saved=1 surfaces=1"),
                          ("source", "STUDIO_RUN source vertices=3"),
                          ("packed", "STUDIO_RUN packed vertices=3")):
        require(marker in data[stage + ".log"].decode().splitlines(), "missing " + stage + " evidence")
    scene = data["Main.tscn"].decode()
    require(re.search(r'\[node name="EditedTriangle" type="MeshInstance3D" parent="\."', scene)
            and 'res://triangle.obj' in scene, "saved scene lacks edited mesh")
    packs = [data["fixture.pck"]]
    if native:
        identity = (receipt.get("template_sha256"), receipt.get("template_bytes"))
        member = identity == (LINUX_TEMPLATE_SHA, LINUX_TEMPLATE_BYTES)
        require(member or identity == (TEMPLATE_SHA, TEMPLATE_BYTES), "unexpected export template provenance")
        downloads = receipt.get("downloads", {})
        fields = {"editor_ms", "editor_cache_hit", "templates_ms", "templates_cache_hit"}
        if member:
            fields |= {"templates_source", "templates_transfer_bytes"}
        require(set(downloads) == fields
                and all(type(downloads[k]) is int and downloads[k] >= 0 for k in ("editor_ms", "templates_ms"))
                and all(type(downloads[k]) is bool for k in ("editor_cache_hit", "templates_cache_hit")),
                "invalid release download metrics")
        if member:
            expected_tags = {"release_range": (LINUX_TEMPLATE_PACKED_BYTES, False),
                             "archive_cache": (0, True), "member_cache": (0, True)}
            source = downloads["templates_source"]
            require(isinstance(source, str) and source in expected_tags
                    and type(downloads["templates_transfer_bytes"]) is int
                    and (downloads["templates_transfer_bytes"], downloads["templates_cache_hit"]) == expected_tags[source]
                    and sha(data["standalone/fixture.x86_64"]) == LINUX_TEMPLATE_SHA, "invalid Linux template evidence")
        require(linux_x86_64_elf(data["standalone/fixture.x86_64"]), "expected exported Linux x86_64 ELF")
        require("STUDIO_RUN standalone vertices=3" in data["native_run.log"].decode().splitlines(),
                "missing standalone execution evidence")
        packs.append(data["standalone/fixture.pck"])
    for pack in packs:
        names = pck_members(pack)
        require({"project.binary", "triangle.obj.import"} <= names
                and bool({"Main.tscn", "Main.tscn.remap"} & names)
                and any(n.startswith(".godot/imported/triangle.obj-") for n in names),
                "missing exported project, scene or imported mesh")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    print(json.dumps(validate(args.result, native=args.native), indent=2))
