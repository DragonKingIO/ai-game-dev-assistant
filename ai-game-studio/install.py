#!/usr/bin/env python3
"""Install relative skill links. MCP configuration is emitted only on request."""
import sys
if sys.version_info < (3, 12) and __name__ == "__main__":  # ai-game-studio interpreter selection
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    for _dir in (_here, os.path.join(_here, 'scripts'), os.path.join(os.path.dirname(_here), 'scripts')):
        if os.path.isfile(os.path.join(_dir, '_pyguard.py')):
            sys.path.insert(0, _dir)
            import _pyguard
            _pyguard.ensure()
            break
import argparse
import fcntl
import json
import os
import sys
import tempfile
from pathlib import Path

NAME = "ai-game-studio"
# (project skill directory, user skill directory)
CLIENTS = {
    "antigravity": (".agents/skills", ".gemini/config/skills"),
    "codex": (".agents/skills", ".agents/skills"),
    "claude": (".claude/skills", ".claude/skills"),
    "gemini": (".gemini/skills", ".gemini/skills"),
    "cursor": (".cursor/skills", ".cursor/skills"),
    "opencode": (".opencode/skills", ".config/opencode/skills"),
    "copilot": (".github/skills", ".copilot/skills"),
}
HTTP_URL_FIELDS = {"antigravity": "serverUrl", "cursor": "url", "gemini": "httpUrl"}


def template(client, http_url=None):
    if http_url is not None:
        key = HTTP_URL_FIELDS[client]
        return json.dumps({"mcpServers": {NAME: {key: http_url}}}, indent=2)
    script = "<SKILL_ROOT>/scripts/mcp_server.py"
    command = {"command": "python3", "args": [script]}
    if client == "codex":
        return '[mcp_servers.ai-game-studio]\ncommand = "python3"\nargs = ["' + script + '"]'
    if client == "opencode":
        data = {"mcp": {NAME: {"type": "local", "command": ["python3", script]}}}
    elif client == "copilot":
        data = {"mcpServers": {NAME: {"type": "local", **command, "tools": ["*"]}}}
    else:
        data = {"mcpServers": {NAME: command}}
    return json.dumps(data, indent=2)


def directory(root, relative, create=False):
    """Reject redirected client/state directories before modifying their children."""
    path = root
    for component in Path(relative).parts:
        path = path / component
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("expected ordinary directory: " + str(path))
        if create:
            path.mkdir(exist_ok=True)
    return path


def read_state(path):
    if path.is_symlink():
        raise ValueError("refusing symlinked installer ledger")
    if not path.exists():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("format") != 1 or not isinstance(state.get("links"), dict):
        raise ValueError("unrecognized installer ledger")
    links = state["links"]
    if any(client not in CLIENTS or not isinstance(target, str) or not target or os.path.isabs(target)
           for client, target in links.items()):
        raise ValueError("invalid installer ledger")
    return links


def save_state(path, links):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump({"format": 1, "links": links}, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink()
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def set_link(path, old, new):
    if old == new:
        return
    if old is None:
        path.symlink_to(new, target_is_directory=True)
    else:
        if not path.is_symlink() or os.readlink(path) != old:
            raise ValueError("link changed: " + str(path))
        if new is None:
            path.unlink()
        else:
            with tempfile.TemporaryDirectory(dir=path.parent) as staging:
                tmp = Path(staging) / "link"
                tmp.symlink_to(new, target_is_directory=True)
                os.replace(tmp, path)


def apply(action, clients, root, user, source):
    root = root.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("install root must be a directory")
    source = source.expanduser().resolve()
    if action != "uninstall":
        for rel in ("SKILL.md", "scripts/studio.py", "scripts/mcp_server.py"):
            if not (source / rel).is_file():
                raise ValueError("incomplete skill source: " + rel)
        if root == source or source in root.parents:
            raise ValueError("choose an install root outside the skill source")
    state_dir = directory(root, ".ai-game-studio-installer")
    if action == "uninstall" and not state_dir.exists():
        return {client: "unmanaged" for client in clients}
    state_dir = directory(root, ".ai-game-studio-installer", create=True)
    # Lock the persistent directory inode, never a replaceable/unlinked lockfile.
    fd = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        ledger = state_dir / ("user.json" if user else "project.json")
        before = read_state(ledger)
        other = read_state(state_dir / ("project.json" if user else "user.json"))
        after = dict(before)
        changes, status = [], {}
        for client in clients:
            rel = CLIENTS[client][int(user)]
            link = directory(root, rel) / NAME
            owned = before.get(client)
            current = os.readlink(link) if link.is_symlink() else None
            if action == "uninstall" and owned is None:
                status[client] = "unmanaged"
                continue
            owners = {target for key, target in before.items() if CLIENTS[key][int(user)] == rel}
            if os.path.lexists(link) and (current is None or owners != {current}):
                raise ValueError("destination is unowned or modified: " + str(link))
            if any(CLIENTS[key][int(not user)] == rel for key in other):
                raise ValueError("destination managed by the other scope: " + str(link))
            target = None if action == "uninstall" else os.path.relpath(source, link.parent)
            if target is not None and source == link.resolve() and not link.is_symlink():
                raise ValueError("destination would contain a self-link")
            if action == "install" and owned and owned != target:
                raise ValueError("use upgrade to change an installed source")
            if target is None:
                after.pop(client, None)
            else:
                after[client] = target
            status[client] = "unchanged" if current == target and owned == target else action
        # Several clients discover the same physical project link.
        for rel in dict.fromkeys(CLIENTS[key][int(user)] for key in clients if status[key] != "unmanaged"):
            targets = {target for key, target in after.items() if CLIENTS[key][int(user)] == rel}
            if len(targets) > 1:
                raise ValueError("upgrade clients sharing a destination together: " + str(root / rel / NAME))
            target = next(iter(targets), None)
            link = root / rel / NAME
            current = os.readlink(link) if link.is_symlink() else None
            if current != target:
                changes.append((rel, link, current, target))
        done = []
        try:
            for rel, link, old, new in changes:
                if new is not None:
                    directory(root, rel, create=True)
                set_link(link, old, new)
                done.append((link, old, new))
            if before != after:
                save_state(ledger, after)
        except BaseException:
            for link, old, new in reversed(done):
                set_link(link, new, old)
            raise
        return status
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "upgrade", "uninstall", "template"))
    parser.add_argument("--client", action="append", choices=(*CLIENTS, "all"), required=True)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--project", type=Path, help="project root (default: current directory)")
    scope.add_argument("--home", type=Path, help="explicit user root, or a temporary home")
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--http-url", help="Streamable HTTP MCP endpoint for Antigravity, Cursor or Gemini CLI")
    args = parser.parse_args(argv)
    clients = list(CLIENTS) if "all" in args.client else list(dict.fromkeys(args.client))
    if args.http_url is not None and (args.action != "template" or len(clients) != 1 or clients[0] not in HTTP_URL_FIELDS):
        parser.error("--http-url requires a template for one of: " + ", ".join(HTTP_URL_FIELDS))
    if args.action == "template":
        for client in clients:
            if len(clients) > 1:
                print("### " + client)
            print(template(client, args.http_url))
        return 0
    try:
        result = apply(args.action, clients, args.home or args.project or Path.cwd(), args.home is not None, args.source)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
