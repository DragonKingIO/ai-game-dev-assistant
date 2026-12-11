"""Verify the bytes of historical evidence in a local source checkout."""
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
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

ROOT = Path(__file__).resolve().parents[1]


def verify(source, manifest):
    entries = manifest["evidence"]
    if manifest["schema_version"] != 1 or not isinstance(entries, list) or not entries:
        raise ValueError("invalid evidence manifest")
    seen = set()
    failures = 0
    for entry in entries:
        name = entry["path"]
        relative = PurePosixPath(name)
        if (not relative.parts or relative.is_absolute() or relative.as_posix() != name
                or ".." in relative.parts or "\\" in name or name in seen):
            raise ValueError("invalid or duplicate evidence path")
        seen.add(name)
        size, expected = entry["bytes"], entry["sha256"]
        if type(size) is not int or size < 0 or not re.fullmatch("[0-9a-f]{64}", expected):
            raise ValueError("invalid size or SHA-256")
        path = source / relative
        try:
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError("expected regular file without symlinks")
            if path.stat().st_size != size:
                raise ValueError("size mismatch")
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(1 << 20):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                raise ValueError("SHA-256 mismatch")
        except (OSError, RuntimeError, ValueError) as exc:
            reason = type(exc).__name__ if isinstance(exc, (OSError, RuntimeError)) else str(exc)
            print(f"FAIL {name} ({reason})", file=sys.stderr)
            failures += 1
    print(f"{len(entries) - failures}/{len(entries)} evidence files matched")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=ROOT.parent / "ue5-colab-feasibility")
    args = parser.parse_args()
    try:
        manifest = json.loads((ROOT / "references/provenance.json").read_text(encoding="utf-8"))
        return verify(args.source_root.resolve(), manifest)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"Invalid evidence manifest or source ({type(exc).__name__})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
