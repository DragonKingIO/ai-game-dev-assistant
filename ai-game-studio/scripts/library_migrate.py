"""Copy one pinned snapshot between registered POSIX resource vaults."""
from contextlib import contextmanager
import fcntl
from io import BytesIO
import os
from pathlib import PurePosixPath
import uuid

import profiles
from library_restore import DIR, check_vault, directory, file_under, read_manifest, registered_vault, sha, transfer


@contextmanager
def make_directories(root, *names):
    fd = os.dup(root)
    try:
        for name in names:
            try:
                os.mkdir(name, mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            else:
                os.fsync(fd)
            child = os.open(name, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def copy_verified(fd, name, expected, open_source):
    def verify_existing():
        with file_under(fd, name) as stream:
            profiles.require(os.fstat(stream.fileno()).st_size == expected[1] and transfer(stream) == expected,
                             "Destination content checksum mismatch")

    try:
        verify_existing()
    except FileNotFoundError:
        pass
    else:
        return False

    temp = ".copy-" + uuid.uuid4().hex
    handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as dest, open_source() as source:
            profiles.require(transfer(source, dest) == expected, "Source content checksum mismatch")
            dest.flush()
            os.fsync(dest.fileno())
        with file_under(fd, temp) as staged:
            profiles.require(transfer(staged) == expected, "Staged content checksum mismatch")
        try:
            os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        except FileExistsError:
            verify_existing()
            return False
        os.fsync(fd)
        return True
    finally:
        os.unlink(temp, dir_fd=fd)


def snapshot_blobs(files):
    profiles.require(len(files) <= 100000, "Too many snapshot members")
    blobs = {}
    total = 0
    for name, record in files.items():
        profiles.require(profiles.valid_directory(name) and
                         not any(str(parent) in files for parent in PurePosixPath(name).parents),
                         "Invalid snapshot member path")
        profiles.require(isinstance(record, dict) and type(record.get("bytes")) is int
                         and 0 <= record["bytes"] <= 64 << 30, "Invalid snapshot member size")
        digest = sha(record.get("sha256"))
        size = record["bytes"]
        profiles.require(blobs.setdefault(digest, size) == size, "Conflicting snapshot blob sizes")
        total += size
        profiles.require(total <= 64 << 30, "Snapshot exceeds size limit")
    return blobs


def copy_snapshot(args):
    with profiles.directory_lock(args.state_dir) as settings_fd:
        registry = profiles.load(settings_fd)
        info = os.fstat(settings_fd)
    resources = registry["resources"]
    selection = registry["selection"]
    source = args.source if args.source is not None else selection["input"]
    target = args.target if args.target is not None else selection["output"]
    profiles.require(source in resources and target in resources and source != target,
                     "Choose two distinct registered resources")
    profiles.require(resources[target]["access"] == "read-write", "Destination needs read-write registration")
    (src_path, src_id), (dst_path, dst_id) = map(registered_vault, (resources[source], resources[target]))
    settings_id = (info.st_dev, info.st_ino)
    digest = sha(args.snapshot)
    copied = new_bytes = 0
    with directory(os.path.abspath(args.state_dir), {src_id, dst_id}) as registry_check:
        profiles.require(os.path.samestat(os.fstat(registry_check), info),
                         "Registry directory changed")
    with directory(src_path, {dst_id, settings_id}) as src, directory(dst_path, {src_id, settings_id}) as dst:
        check_vault(src, src_id)
        check_vault(dst, dst_id)
        # Serialize competing copies to this vault while account queries and
        # work on other vaults continue independently.
        fcntl.flock(dst, fcntl.LOCK_EX)
        raw, files = read_manifest(src, digest)
        blobs = snapshot_blobs(files)
        for blob, size in sorted(blobs.items()):
            with make_directories(dst, "blobs", blob[:2]) as folder:
                if copy_verified(folder, blob, (blob, size), lambda: file_under(src, f"blobs/{blob[:2]}/{blob}")):
                    copied += 1
                    new_bytes += size
        with make_directories(dst, "manifests") as folder:
            copy_verified(folder, digest + ".json", (digest, len(raw)), lambda: BytesIO(raw))
    if args.activate:
        with profiles.directory_lock(args.state_dir) as settings_fd:
            profiles.require(os.path.samestat(os.fstat(settings_fd), info), "Registry directory changed")
            current = profiles.load(settings_fd)
            profiles.require(all(current["resources"].get(alias) == resources[alias] for alias in (source, target)),
                             "Resource registration changed during copy; verified files were retained")
            chosen = current["selection"]
            profiles.require(chosen["input"] == selection["input"]
                             and (args.target is not None or chosen["output"] == target),
                             "Resource selection changed during copy; verified files were retained")
            with directory(dst_path, {src_id, settings_id}) as dst:
                check_vault(dst, dst_id)
            chosen["input"] = target
            profiles.save(settings_fd, current)
            selection = chosen
    return dict(scope="posix-vault", snapshot=digest, source=source, target=target,
                files=len(files), copied_blobs=copied, reused_blobs=len(blobs)-copied,
                new_blob_bytes=new_bytes, activated=args.activate, selection=dict(selection))
