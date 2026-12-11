"""Run an owner's trusted H5 project's existing build and QA scripts."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time


def run(project, evidence, timeout):
    project = project.resolve(strict=True)
    manifest = json.loads((project / "package.json").read_text())
    scripts = manifest.get("scripts", {})
    if not all(isinstance(scripts.get(name), str) and scripts[name].strip() for name in ("build", "test")):
        raise ValueError("Expected a trusted npm project with build and test scripts")
    if not 1 <= timeout <= 3600:
        raise ValueError("Choose a timeout between 1 and 3600 seconds")
    evidence.mkdir(parents=True, exist_ok=False)
    report = {"ok": False, "package": manifest.get("name"), "stages": {}, "artifacts": []}
    start = time.monotonic()
    try:
        for name in ("build", "test"):
            stage = report["stages"][name] = {}
            began = time.monotonic()
            with (evidence / (name + ".log")).open("xb") as log:
                proc = subprocess.Popen(["npm", "run", name], cwd=project, stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                        env=dict(os.environ, CI="1", npm_config_offline="true"))
                try:
                    stage["exit"] = proc.wait(timeout=max(0, timeout - (began - start)))
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
                    raise
                finally:
                    stage["seconds"] = round(time.monotonic() - began, 3)
            if stage["exit"]:
                return report
        dist = project / "dist"
        if not (dist / "index.html").is_file():
            raise ValueError("Expected a built dist/index.html")
        for path in sorted(dist.rglob("*")):
            if path.is_symlink():
                raise ValueError("Unexpected symlink in dist")
            if path.is_file():
                h = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        h.update(chunk)
                report["artifacts"].append({"file": str(path.relative_to(project)), "bytes": path.stat().st_size,
                                            "sha256": h.hexdigest()})
        report["ok"] = True
    except subprocess.TimeoutExpired:
        report["error"] = "Project build/test exceeded the task deadline"
    finally:
        (evidence / "run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report
