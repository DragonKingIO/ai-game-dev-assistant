"""Local owner settings for future jobs. No provider, credentials or campaign access."""
import argparse
import contextlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import uuid

# Preserve both existing physical slots when opening a v1 registry.
LEGACY_ROUTES = ("primary", "secondary")
ROUTES = ("isolated", "official", *LEGACY_ROUTES)


def credential_slot(registration_id, route):
    """Return the (service, username) contract; perform no credential operations."""
    require(isinstance(registration_id, str) and re.fullmatch("[0-9a-f]{32}", registration_id),
            "Invalid account registration ID")
    require(route in ROUTES, "Unknown credential route")
    if route == "official":
        service = "google-colab-cli"
    elif route == "isolated":
        service = "ai-game-studio.colab-cli.v2." + registration_id
    else:
        service = "ai-game-studio.colab-cli.v1." + route
    return service, "oauth_token"


ROLES = ("compute", "input", "output")
FILE = "profiles.json"
LIMIT = 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def valid_name(name):
    return isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", name)


def valid_directory(value):
    if not isinstance(value, str) or not value or len(value) > 1024:
        return False
    p = PurePosixPath(value)
    return (p.parts and not p.is_absolute() and p.as_posix() == value and ".." not in p.parts
            and not any(c in value for c in "\\:") and all(c.isprintable() for c in value))


def blank():
    return dict(version=2, accounts={}, resources={}, selection=dict.fromkeys(ROLES))


def validate(s):
    require(isinstance(s, dict) and set(s) == set(blank()) and type(s["version"]) is int
            and s["version"] in (1, 2), "Unsupported or damaged registry")
    accounts, resources, selected = s["accounts"], s["resources"], s["selection"]
    require(all(isinstance(x, dict) for x in (accounts, resources, selected))
            and set(selected) == set(ROLES), "Invalid registry layout")
    ids = set()
    routes = set()
    for collection in (accounts, resources):
        for name, row in collection.items():
            require(valid_name(name) and isinstance(row, dict), "Invalid registration")
            rid = row.get("id")
            require(isinstance(rid, str) and re.fullmatch("[0-9a-f]{32}", rid)
                    and rid not in ids, "Invalid or reused registration ID")
            ids.add(rid)
            if collection is accounts:
                require(set(row) == {"id", "route"}, "Invalid account fields")
                if s["version"] == 1:
                    require(row["route"] in LEGACY_ROUTES, "Invalid version 1 route")
                slot = credential_slot(rid, row["route"])
                require(slot not in routes, "Credential slot already assigned in this registry")
                routes.add(slot)
            else:
                require(set(row) - {"local"} == {"id", "account", "directory", "access"}
                        and valid_name(row["account"]) and row["account"] in accounts
                        and valid_directory(row["directory"]) and row["access"] in ("read", "read-write"),
                        "Invalid resource account, directory or requested access")
                if "local" in row:
                    local = row["local"]
                    require(isinstance(local, dict) and set(local) == {"root", "device", "inode"}
                            and isinstance(local["root"], str) and Path(local["root"]).is_absolute()
                            and ".." not in Path(local["root"]).parts
                            and all(type(local[k]) is int and local[k] >= 0 for k in ("device", "inode")),
                            "Invalid local library binding")
    for role, name in selected.items():
        if name is None:
            continue
        items = accounts if role == "compute" else resources
        require(valid_name(name) and name in items, "Unknown selection")
        require(role != "output" or items[name]["access"] == "read-write",
                "Output requires a resource registered for read-write")


@contextlib.contextmanager
def directory_lock(path):
    import fcntl

    # Pin components through directory descriptors; never follow caller-supplied symlinks.
    path = Path(os.path.abspath(path))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "State directory must be owner-owned and mode 0700")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def load(fd):
    try:
        handle = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return blank()
    with os.fdopen(handle, "rb") as src:
        st = os.fstat(handle)
        require(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600
                and st.st_uid == os.getuid() and st.st_nlink == 1, "Unsafe registry file")
        data = src.read(LIMIT + 1)
    require(len(data) <= LIMIT, "Registry too large")
    def distinct(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate registry field")
        return obj
    state = json.loads(data, object_pairs_hook=distinct)
    validate(state)
    state["version"] = 2
    return state


def save(fd, state):
    validate(state)
    raw = (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode()
    require(len(raw) <= LIMIT, "Registry too large")
    tmp = ".profiles-" + uuid.uuid4().hex
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as dst:
            dst.write(raw)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(tmp, FILE, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=fd)
        except FileNotFoundError:
            pass


def run(args):
    if args.profile_action == "restore-file":
        from library_restore import restore
        return restore(args)
    if args.profile_action == "copy-snapshot":
        from library_migrate import copy_snapshot
        return copy_snapshot(args)
    with directory_lock(args.state_dir) as fd:
        s = load(fd)
        if args.profile_action in ("pin-object", "selected-pin"):
            import resource_pin
            if args.profile_action == "pin-object":
                return resource_pin.register(fd, s, args)
            return resource_pin.selected(fd, s, args.name)
        if args.profile_action == "add":
            require(valid_name(args.name), "Use a local alias of 1-48 lowercase ASCII characters")
            items = s[args.kind + "s"]
            require(args.name not in items, "Alias already registered")
            row = {"id": uuid.uuid4().hex}
            if args.kind == "account":
                row["route"] = args.route
            else:
                row.update(account=args.account, directory=args.directory, access=args.access)
                if getattr(args, "local_root", None) is not None:
                    from library_restore import binding
                    row["local"] = binding(args.local_root, args.directory)
            items[args.name] = row
        elif args.profile_action == "route":
            require(args.name in s["accounts"], "Account alias not registered")
            s["accounts"][args.name]["route"] = args.route
        elif args.profile_action == "select":
            updates = {r: getattr(args, r) for r in ROLES if getattr(args, r) is not None}
            require(updates, "Select at least one role")
            s["selection"].update(updates)
        elif args.profile_action == "remove":
            items = s[args.kind + "s"]
            require(args.name in items, "Alias not registered")
            if args.kind == "account":
                require(all(r["account"] != args.name for r in s["resources"].values()),
                        "Remove dependent resource registrations first")
            del items[args.name]
            roles = ("compute",) if args.kind == "account" else ("input", "output")
            for role in roles:
                if s["selection"][role] == args.name:
                    s["selection"][role] = None
        if args.profile_action != "list":
            save(fd, s)
    return dict(**s, authorization_status="not_verified", balance_cu=None,
                resource_access_status="not_verified")


def configure_parser(parser):
    parser.add_argument("--state-dir", required=True, help="Existing private 0700 settings directory")
    commands = parser.add_subparsers(dest="profile_action", required=True)
    add = commands.add_parser("add").add_subparsers(dest="kind", required=True)
    account = add.add_parser("account")
    account.add_argument("name")
    account.add_argument("--route", choices=ROUTES, default="isolated")
    resource = add.add_parser("resource")
    resource.add_argument("name")
    resource.add_argument("--account", required=True)
    resource.add_argument("--directory", required=True, help="Canonical path relative to the resource root")
    resource.add_argument("--access", choices=("read", "read-write"), default="read")
    resource.add_argument("--local-root", type=Path, help="Existing absolute root containing the registered vault directory")
    restore = commands.add_parser("restore-file", help="Verify and restore one member of the selected local input")
    restore.add_argument("--snapshot", required=True)
    restore.add_argument("--member", required=True)
    restore.add_argument("--output", required=True, type=Path)
    copy = commands.add_parser("copy-snapshot", help="Verify and copy a snapshot between registered POSIX vaults")
    copy.add_argument("--snapshot", required=True)
    copy.add_argument("--source", help="Read from this resource alias or the selected input")
    copy.add_argument("--target", help="Write to this resource alias or the selected output")
    copy.add_argument("--activate", action="store_true", help="Select the destination as input after verification")
    pin = commands.add_parser("pin-object", help="Register an immutable connector object identity")
    pin.add_argument("resource")
    pin.add_argument("name")
    pin.add_argument("--drive-id", required=True)
    pin.add_argument("--sha256", required=True)
    pin.add_argument("--size", required=True, type=int)
    commands.add_parser("selected-pin").add_argument("name")
    commands.add_parser("list")
    route = commands.add_parser("route", help="Assign a routing mode to an existing registration")
    route.add_argument("name")
    route.add_argument("--route", choices=("isolated", "official"), required=True)
    select = commands.add_parser("select")
    for role in ROLES:
        select.add_argument("--" + role)
    remove = commands.add_parser("remove")
    remove.add_argument("kind", choices=("account", "resource"))
    remove.add_argument("name")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    configure_parser(parser)
    try:
        print(json.dumps(run(parser.parse_args()), ensure_ascii=False))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"profiles: {exc}\n")


if __name__ == "__main__":
    main()
