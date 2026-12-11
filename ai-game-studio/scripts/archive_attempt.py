"""Owner-only handoff of a released campaign delivery into STUDIO_JOB_STATE.

Usage: python3 scripts/archive_attempt.py --campaign-dir /absolute/formal/budget ATTEMPT_ID
Pin the returned file with --sha256 HEX (required for fixed recipes). Use the real campaign directory,
not a symlink. Legacy L4 acceptance uses the recorded profile.json and acceptance.zip paths.
Fixed recipes use the bound campaign and its attempt-specific ZIP, lease route and stop receipt.
"""
import argparse
from decimal import InvalidOperation
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
import wave
import zipfile
import zlib

import acceptance
import cpu_blender
import cpu_kokoro
import cpu_ue_project
import godot_receipt
import job_service as jobs
import multi_meter
import subject_dispatch

require = jobs.require


def trusted_file(path, name):
    require(path.is_absolute() and ".." not in path.parts and path.name == name,
            f"Expected an absolute path to {name}")
    for parent in path.parents:
        if parent.is_symlink():
            # macOS uses system-owned aliases such as /var and /tmp.
            require(parent.lstat().st_uid == 0, "Untrusted directory symlink")
        info = parent.stat()
        if parent.is_mount():
            break
        require(info.st_uid in (0, os.getuid()) and
                (not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX),
                "Unsafe source directory")
    return jobs.private(path)


def read_source(path, name, limit):
    path = trusted_file(path, name)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(os.path.samestat(info, path.lstat()) and 0 < info.st_size <= limit,
                "Invalid source file or size")
        data = stream.read(info.st_size + 1)
        require(len(data) == info.st_size, "Source file changed")
    return data


def released_attempt(ledger, attempt_id):
    matches = [a for a in ledger["attempts"] if a["id"] == attempt_id]
    require(len(matches) == 1, "Expected one matching attempt")
    attempt = matches[0]
    require(attempt["state"] == "released" and type(attempt.get("exit_code")) is int
            and attempt["exit_code"] == 0, "Attempt did not finish successfully and release")
    return attempt


def recorded_paths(ledger, attempt):
    require(attempt.get("recipe", "l4-acceptance") == "l4-acceptance", "Unsupported campaign recipe")
    argv = attempt["arguments"]
    require(isinstance(argv, list) and len(argv) % 2 == 0 and all(type(x) is str for x in argv),
            "Malformed acceptance arguments")
    options = dict(zip(argv[::2], argv[1::2]))
    require(len(options) == len(argv) // 2 and {"--profile", "--output"} <= options.keys()
            <= {"--profile", "--output", "--timeout", "--allocation-attempts"},
            "Ambiguous or unexpected acceptance arguments")
    output = Path(options["--output"])
    for other in ledger["attempts"]:
        if other is attempt or other.get("exit_code") != 0:
            continue
        args = other.get("arguments", [])
        for index, arg in enumerate(args):
            value = args[index + 1] if arg == "--output" and index + 1 < len(args) else None
            if isinstance(arg, str) and arg.startswith("--output="):
                value = arg.partition("=")[2]
            if value:
                require(Path(value).resolve() != output.resolve(), "Successful attempts share an output")
    return Path(options["--profile"]), output


def l4_delivery(ledger, attempt, expected_sha):
    profile_path, output_path = recorded_paths(ledger, attempt)
    profile_bytes = read_source(profile_path, "profile.json", 65536)
    profile = json.loads(profile_bytes)
    acceptance.cloud_acceptance.validate(profile)
    data = read_source(output_path, "acceptance.zip", jobs.FILE_LIMIT)
    digest = hashlib.sha256(data).hexdigest()
    require(expected_sha in (None, digest), "Delivery ZIP digest mismatch")
    report = acceptance.verify_delivery(io.BytesIO(data), profile)
    require(report["status"] == "passed" and report["seed"] == profile["seed"],
            "Delivery failed or profile seed mismatch")
    artifacts = report["artifacts"]
    if "source" in profile:
        require(artifacts["beacon.ts"]["sha256"] == profile["source"]["member_sha256"],
                "Recovered project member digest mismatch")
    source = dict(profile=str(profile_path), profile_sha256=hashlib.sha256(profile_bytes).hexdigest(),
                  output=str(output_path))
    return data, digest, artifacts, source


BLENDER_RECIPES = ("cpu-blender-cache", "cpu-blender-restore")
T4_RECIPES = ("t4-blender-render", "t4-triposr", "t4-h5", "t4-godot-vulkan")
SDXL_HARDWARE = {"t4-object-infer": "T4", "l4-object-infer": "L4"}
FIXED_RECIPES = ("cpu-godot", "cpu-godot-native", "cpu-kokoro", "cpu-ue-project", *BLENDER_RECIPES, "l4-trellis", *T4_RECIPES, *SDXL_HARDWARE)
FRAME_LIMIT = 32 << 20


def check_frame(frame):
    require(len(frame) >= 45 and frame.startswith(bytes.fromhex("89504e470d0a1a0a0000000d49484452")),
            "Invalid Blender PNG")
    width, height = struct.unpack_from(">II", frame, 16)
    require(0 < width <= 16384 and 0 < height <= 16384, "Invalid Blender frame dimensions")
    offset = 8
    has_pixels = False
    while offset + 12 <= len(frame):
        size, tag = struct.unpack_from(">I4s", frame, offset)
        end = offset + 8 + size
        require(end + 4 <= len(frame), "Truncated Blender PNG chunk")
        require(zlib.crc32(memoryview(frame)[offset + 4:end]) == struct.unpack_from(">I", frame, end)[0],
                "Invalid Blender PNG checksum")
        has_pixels |= tag == b"IDAT" and size > 0
        if tag == b"IEND":
            require(has_pixels and size == 0 and end + 4 == len(frame), "Invalid Blender PNG end")
            return
        offset = end + 4
    raise ValueError("Incomplete Blender PNG")


def stopped_route(directory, ledger, attempt, hardware):
    attempt_id = attempt["id"]
    subject = attempt["compute_subject"]
    meter = ledger["multi_meter"]
    require(type(meter["legacy_count"]) is int and 0 <= meter["legacy_count"] <= len(ledger["attempts"])
            and meter["version"] == 1 and meter["origin"] in meter["accounts"] and subject in meter["accounts"]
            and multi_meter.owner_of(ledger, ledger["attempts"].index(attempt)) == subject,
            "Invalid metered attempt owner")
    before, after = attempt["before"], attempt["after"]
    require(before["compute_subject"] == after["compute_subject"] == subject
            and type(after["active"]) is int and after["active"] == 0
            and type(after["rate"]) in (int, float) and after["rate"] == 0, "Missing settled subject reading")
    home = directory / "subject-routes" / ("studio-" + attempt_id)
    with subject_dispatch.profiles.directory_lock(home) as fd:
        route = subject_dispatch.read_route(fd, home)
    require(route["subject_key"] == subject, "Lease subject mismatch")
    runtime = multi_meter.compute_dir(directory, ledger, subject)
    if os.path.lexists(runtime / "job.json"):
        lease = json.loads(read_source(runtime / "job.json", "job.json", 65536))
        require(lease["campaign_attempt_id"] != attempt_id, "Attempt still holds compute lease")
    name = attempt_id + ".json"
    stop = json.loads(read_source(runtime / "terminated" / name, name, 65536))
    label = "CPU" if hardware == "cpu" else hardware
    try:
        started, ended, rate, debit = (multi_meter.amount(stop[key])
                                      for key in ("started", "ended", "peak_rate", "debit"))
    except InvalidOperation:
        raise ValueError(f"Invalid {label} termination accounting") from None
    require(stop["attempt_id"] == attempt_id and stop["hardware"] == hardware
            and stop["confirmed_stop"] is True and ended >= started and rate > 0 and debit >= 0,
            f"Invalid {label} termination receipt")
    return route


def fixed_delivery(directory, ledger, attempt, expected_sha):
    recipe = attempt["recipe"]
    trellis = recipe == "l4-trellis"
    if recipe == "t4-blender-render":
        require(expected_sha is not None, "Blender archive requires the downloaded PNG SHA-256")
        route = stopped_route(directory, ledger, attempt, "T4")
        name = f"{attempt['id']}-{recipe}.png"
        frame = read_source(directory / name, name, FRAME_LIMIT)
        require(hashlib.sha256(frame).hexdigest() == expected_sha, "Delivery PNG digest mismatch")
        require("render_sha256" not in attempt or attempt["render_sha256"] == expected_sha,
                "Ledger PNG digest mismatch")
        check_frame(frame)
        evidence = None
        if attempt.get("require_blender_evidence"):
            evidence_name = f"{attempt['id']}-{recipe}.evidence.json"
            evidence = read_source(directory / evidence_name, evidence_name, 4096)
            require(hashlib.sha256(evidence).hexdigest() == attempt.get("blender_evidence_sha256"),
                    "Ledger Blender evidence digest mismatch")
            jobs.compute.blender_evidence(json.loads(evidence), expected_sha, "T4", attempt.get("cycles_backend"),
                                          drive=not attempt.get("blender_publisher_evidence"))
        buffer = io.BytesIO()
        artifacts = {"render.png": {"bytes": len(frame), "sha256": expected_sha}}
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(zipfile.ZipInfo("render.png"), frame)
            if evidence is not None:
                archive.writestr(zipfile.ZipInfo("evidence.json"), evidence)
                artifacts["evidence.json"] = {"bytes": len(evidence), "sha256": attempt["blender_evidence_sha256"]}
        data = buffer.getvalue()
        return data, hashlib.sha256(data).hexdigest(), artifacts, {"route_digest": subject_dispatch.fingerprint(route)}

    sdxl_hardware = SDXL_HARDWARE.get(recipe)
    label = f"{sdxl_hardware} SDXL" if sdxl_hardware else "L4 TRELLIS" if trellis else "CPU"
    tripo = recipe == "t4-triposr"
    h5_gpu = recipe == "t4-h5"
    godot_gpu = recipe == "t4-godot-vulkan"
    if tripo:
        label = "T4 TripoSR"
    if h5_gpu:
        label = "T4 H5"
    if godot_gpu:
        label = "T4 Godot Vulkan"
    require(expected_sha is not None, f"{label} archive requires the returned ZIP SHA-256")
    hardware = sdxl_hardware or ("T4" if recipe in T4_RECIPES else "L4" if trellis else "cpu")
    route = stopped_route(directory, ledger, attempt, hardware)
    name = f"{attempt['id']}-{recipe}.zip"
    # Kokoro bounds its two uncompressed members at 2 MiB. Allow ZIP headers too.
    limit = (2 << 20) + 65536 if recipe == "cpu-kokoro" else godot_receipt.ARCHIVE_LIMIT
    if recipe == "cpu-godot-native":
        limit = godot_receipt.NATIVE_ARCHIVE_LIMIT
    if recipe in BLENDER_RECIPES:
        limit = (8 << 20) + 65536
    elif recipe == "cpu-ue-project":
        limit = 65536
    elif trellis:
        import l4_trellis
        limit = l4_trellis.ARCHIVE_LIMIT
    elif tripo:
        limit = jobs.asset_format.LIMIT + 16384
    elif h5_gpu:
        limit = 5 << 20
    elif godot_gpu:
        import t4_godot_vulkan
        limit = t4_godot_vulkan.ARCHIVE_LIMIT
    elif sdxl_hardware:
        limit = (4 << 20) + 16384
    data = read_source(directory / name, name, limit)
    digest = hashlib.sha256(data).hexdigest()
    require(expected_sha == digest, "Delivery ZIP digest mismatch")
    # Validate the exact bytes that will be published, independent of later source changes.
    if recipe == "cpu-kokoro":
        try:
            row = cpu_kokoro.validate(io.BytesIO(data))
        except (wave.Error, EOFError) as exc:
            raise ValueError("Invalid Kokoro WAV") from exc
        require(row["sha256"] == attempt.get("wav_sha256"), "Ledger WAV digest mismatch")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            size = archive.getinfo("voice.wav").file_size
        artifacts = {"voice.wav": {"bytes": size, "sha256": row["sha256"]}}
    elif recipe == "cpu-ue-project":
        row = cpu_ue_project.validate(io.BytesIO(data))
        require(row["snapshot"] == attempt.get("ue_snapshot"), "Ledger UE snapshot mismatch")
        with zipfile.ZipFile(io.BytesIO(data)) as receipt:
            size = receipt.getinfo("CloudDrive.uproject").file_size
        artifacts = {"CloudDrive.uproject": {"bytes": size, "sha256": row["descriptor_sha256"]}}
    elif recipe in BLENDER_RECIPES:
        row = cpu_blender.check(io.BytesIO(data))
        require(row["scene_sha256"] == attempt.get("scene_sha256"), "Ledger scene digest mismatch")
        if recipe == "cpu-blender-restore":
            parent = attempt.get("scene_pin", {}).get("sha256", cpu_blender.SCENE_SHA)
            require(row.get("parent_sha256") == parent and row["scene_sha256"] != parent,
                    "Original scene digest mismatch")
        else:
            require("parent_sha256" not in row, "Unexpected restore in cache delivery")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            size = archive.getinfo("fixture.blend").file_size
        artifacts = {"fixture.blend": {"bytes": size, "sha256": row["scene_sha256"]}}
    elif sdxl_hardware:
        import l4_object
        require(type(attempt.get("private_tools")) is bool, "Missing pinned SDXL object set")
        row = l4_object.verify(io.BytesIO(data), attempt["private_tools"], sdxl_hardware)
        require(row["boot_sha256"] == attempt.get("boot_sha256")
                and attempt.get("image_sha256", row["image_sha256"]) == row["image_sha256"]
                and all(attempt.get(key) == value for key, value in row["metrics"].items()),
                "Ledger SDXL runtime mismatch")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            frame = archive.read(l4_object.IMAGE)
        check_frame(frame)
        artifacts = {l4_object.IMAGE: {"bytes": len(frame), "sha256": row["image_sha256"]}}
    elif h5_gpu:
        import cpu_h5
        require(digest == attempt.get("h5_receipt_sha256"), "Ledger H5 receipt digest mismatch")
        with tempfile.NamedTemporaryFile() as snapshot:
            snapshot.write(data)
            snapshot.flush()
            artifacts = cpu_h5.validate(Path(snapshot.name), gpu=True)["artifacts"]
    elif godot_gpu:
        require(digest == attempt.get("godot_vulkan_receipt_sha256"), "Ledger Godot Vulkan receipt digest mismatch")
        with tempfile.NamedTemporaryFile() as snapshot:
            snapshot.write(data)
            snapshot.flush()
            artifacts = t4_godot_vulkan.validate(Path(snapshot.name))["artifacts"]
    elif trellis or tripo:
        if tripo:
            from t4_triposr import verify
        else:
            from l4_trellis import verify
        try:
            row = verify(io.BytesIO(data))
        except (IndexError, struct.error) as exc:
            raise ValueError(f"Invalid {label} mesh receipt") from exc
        require(row["glb_sha256"] == attempt.get("glb_sha256"), "Ledger GLB digest mismatch")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            size = archive.getinfo("model.glb").file_size
        artifacts = {"model.glb": {"bytes": size, "sha256": row["glb_sha256"]}}
    else:
        with tempfile.NamedTemporaryFile() as snapshot:
            snapshot.write(data)
            snapshot.flush()
            artifacts = godot_receipt.validate(Path(snapshot.name), native=recipe == "cpu-godot-native")["artifacts"]
        require(artifacts["fixture.pck"]["sha256"] == attempt["pck_sha256"], "Ledger PCK digest mismatch")
        if recipe == "cpu-godot-native":
            require(artifacts["standalone/fixture.x86_64"]["sha256"] == attempt.get("native_elf_sha256"),
                    "Ledger Linux export digest mismatch")
    return data, digest, artifacts, {"route_digest": subject_dispatch.fingerprint(route)}


def archive(campaign_dir, attempt_id, expected_sha=None):
    require(re.fullmatch(jobs.ID["pattern"], attempt_id), "Invalid attempt ID")
    if expected_sha is not None:
        require(re.fullmatch(r"[0-9a-f]{64}", expected_sha), "Invalid SHA-256")
    campaign_lock = trusted_file(campaign_dir / "campaign.lock", "campaign.lock")
    with campaign_lock.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        ledger = json.loads(read_source(campaign_dir / "campaign.json", "campaign.json", 1 << 20))
        attempt = released_attempt(ledger, attempt_id)
        fixed_recipe = attempt.get("recipe") in FIXED_RECIPES
        if fixed_recipe:
            directory = jobs.root()
            require(jobs.campaign_dir(directory) == campaign_dir, "Expected bound formal campaign")
            data, digest, artifacts, source = fixed_delivery(campaign_dir, ledger, attempt, expected_sha)
        else:
            data, digest, artifacts, source = l4_delivery(ledger, attempt, expected_sha)
            directory = jobs.root()
        metadata = {"bytes": len(data), "sha256": digest}
        summary = {"attempt_id": attempt_id, "status": "passed", "artifacts": {
            name: {key: entry[key] for key in ("bytes", "sha256")} for name, entry in artifacts.items()}}
        if fixed_recipe:
            summary["recipe"] = attempt["recipe"]
        job = dict(job_id=attempt_id, operation="cloud", logs=[], metadata=metadata, report=summary,
                   archive_source=dict(campaign=str(campaign_dir.resolve()), **source))
        folder = directory / attempt_id
        filename = jobs.FILENAMES["cloud"]
        with jobs.locked(directory):
            if fixed_recipe:
                require(jobs.campaign_dir(directory) == campaign_dir, "Campaign binding changed")
            if os.path.lexists(folder):
                old = jobs.read_json(jobs.private(folder, True) / "state.json")
                require(old.get("status") == "succeeded" and
                        all(old.get(k) == v for k, v in job.items() if k != "logs"),
                        "Existing job conflicts with archive")
                artifact = jobs.private(folder / filename)
                require(artifact.stat().st_size == len(data) and jobs.compute.sha(artifact) == digest,
                        "Existing archived bytes conflict")
                return dict(jobs.public(old), **metadata, created=False)
            jobs.job_folders(directory)
            with tempfile.TemporaryDirectory(dir=directory, prefix=".archive-") as staging:
                staged = Path(staging) / attempt_id
                staged.mkdir(mode=0o700)
                jobs.studio.publish(staged / filename, data)
                jobs.event(job, "succeeded")
                jobs.compute.save(staged / "state.json", job)
                staged.rename(folder)
            return dict(jobs.public(job), **metadata, created=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign-dir", required=True, type=Path)
    parser.add_argument("--sha256", help="expected SHA-256 of the complete downloaded file")
    parser.add_argument("attempt_id")
    args = parser.parse_args()
    try:
        print(json.dumps(archive(args.campaign_dir, args.attempt_id, args.sha256)))
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
        parser.exit(1, f"Archive rejected: {exc}\n")


if __name__ == "__main__":
    main()
