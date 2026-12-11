"""Forward the official CLI's headless Drive consent prompt for one active lease."""
from contextlib import nullcontext
from drive_ui import DrivePage
import os
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

def mount(cmd, env, state, seconds, *, capture_prompt=True):
    """Return a CompletedProcess. The supervisor acknowledges only after user consent."""
    link = state / "drive-authorization.url"
    ack = state / "drive-authorization.done"
    for p in (link, ack):
        p.unlink(missing_ok=True)
    deadline = time.monotonic() + seconds
    ui = DrivePage(state) if env.get("STUDIO_DRIVE_LOCAL_PAGE") == "1" else nullcontext()
    with ui, tempfile.TemporaryFile() as log, tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(cmd, env=dict(env, PYTHONUNBUFFERED="1"), stdin=subprocess.PIPE,
                                stdout=log, stderr=subprocess.STDOUT if capture_prompt else errors,
                                start_new_session=True)
        try:
            while proc.poll() is None:
                size = os.fstat(log.fileno()).st_size
                recent = os.pread(log.fileno(), min(size, 65536), max(0, size - 65536))
                if capture_prompt and not link.exists() and b"Google Drive Authorization needed" in recent:
                    for raw in re.findall(rb"https://[^\s<>]+", recent.split(b"Authorization needed")[-1]):
                        url = raw.decode("ascii", errors="ignore")
                        parsed = urlsplit(url)
                        if parsed.hostname != "accounts.google.com" or parsed.username or parsed.password:
                            continue
                        with open(link, "x", opener=lambda p, f: os.open(p, f, 0o600)) as f:
                            f.write(url + "\n")
                        break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, seconds, output=recent)
                observed = state / "drive-consent-observed"
                automatic = False
                if observed.is_file():
                    import json
                    try:
                        proof = json.loads(observed.read_text())
                        automatic = proof.get("lease") == state.name and proof.get("observed") is True
                    except (OSError, ValueError):
                        pass
                if ((ack.exists() or automatic) and link.exists()
                        and link.stat().st_size and not proc.stdin.closed):
                    try:
                        proc.stdin.write(b"\n")
                        proc.stdin.flush()
                    except BrokenPipeError:
                        # The mount process can exit just as the owner confirms.
                        pass
                    finally:
                        try:
                            proc.stdin.close()
                        except BrokenPipeError:
                            pass
                time.sleep(min(.3, remaining))
            log.seek(0)
            errors.seek(0)
            return subprocess.CompletedProcess(cmd, proc.returncode, log.read().decode(errors="replace"),
                                               errors.read().decode(errors="replace"))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if not proc.stdin.closed:
                proc.stdin.close()
            for p in (link, ack):
                p.unlink(missing_ok=True)
