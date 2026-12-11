"""Bind the owner campaign to a verified Colab subject and keep the route for recovery."""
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
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import time
from types import SimpleNamespace

import account_read
import compute
import job_service
import profiles


def paths():
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    private = home / ".local/state/ai-game-studio"
    return private / "jobs", private / "settings", home / ".local/share/uv/tools/google-colab-cli/bin/python3"


def read_origin(settings):
    with profiles.directory_lock(settings) as fd:
        f = os.open("campaign-origin.sha256", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(f, "rb") as pin:
            info = os.fstat(pin.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
                raise ValueError("Unsafe campaign origin identity")
            raw = pin.read(65)
    if not re.fullmatch(b"[0-9a-f]{64}", raw):
        raise ValueError("Invalid campaign origin identity")
    return raw.decode("ascii")


def build(directory, args):
    jobs, settings, python = paths()
    if directory != job_service.campaign_dir(jobs):
        raise ValueError("Account routing requires the registered owner campaign")
    info = directory.stat()
    origin = read_origin(settings)
    ledger = job_service.read_json(directory / "campaign.json", 1 << 20)
    expected_endpoint = (info.st_dev, info.st_ino)
    provider = SimpleNamespace(state_dir=settings, python=python)
    resume = args.action == "resume"
    route_root = directory / "subject-routes"
    alias = getattr(args, "account", None)
    existing = None
    if resume:
        import subject_dispatch
        attempt = ledger["attempts"][-1] if ledger["attempts"] else {}
        if not re.fullmatch("[0-9a-f]{32}", attempt.get("id", "")):
            raise ValueError("Missing original attempt")
        existing = route_root / ("studio-" + attempt["id"])
        with profiles.directory_lock(existing) as fd:
            row = subject_dispatch.read_route(fd, existing)
        if row["registry"] != str(settings):
            raise ValueError("Original lease registry mismatch")
        key = row["subject_key"]
        import multi_meter
        lease = job_service.read_json(multi_meter.compute_dir(directory, ledger, key) / "job.json")
        route_digest = subject_dispatch.fingerprint(row)
        if (lease.get("subject_lease") != str(existing) or lease.get("subject_route_digest") != route_digest
                or lease.get("campaign_attempt_id") != attempt["id"]):
            raise ValueError("Original compute lease and account route differ")
        if alias is not None:
            with profiles.directory_lock(settings) as fd:
                selected = profiles.load(fd)["accounts"].get(alias)
            if selected != {"id": row["id"], "route": row["route"]}:
                raise ValueError("Resume requires the original account")
    else:
        with profiles.directory_lock(settings) as fd:
            registry = profiles.load(fd)
            alias = alias or registry["selection"]["compute"]
            row = registry["accounts"].get(alias)
        if not row:
            raise ValueError("Select an authorized Colab account")
        identity = account_read.read_provider(provider, row, "identity")
        subject = identity["sub"]
        key = account_read.subject_digest(identity["issuer"], subject)
        with profiles.directory_lock(settings) as fd:
            if profiles.load(fd)["accounts"].get(alias) != row:
                raise ValueError("Selected registration changed")
            account_read.check_pin(fd, "subject-" + row["id"], key, False)
    expected_subject = os.getenv("STUDIO_EXPECTED_COMPUTE_SUBJECT")
    expected_id = os.getenv("STUDIO_EXPECTED_REGISTRATION")
    if (expected_subject, expected_id) != (None, None) and (key, row["id"]) != (expected_subject, expected_id):
        raise ValueError("Queued task identity differs from the authorized account")
    if resume and attempt.get("compute_subject") != key:
        raise ValueError("Saved route does not match the original attempt")

    class AccountBinding:
        account = key

        def check(self, candidate):
            st = candidate.stat()
            if candidate != directory or (st.st_dev, st.st_ino) != expected_endpoint:
                raise ValueError("Campaign binding changed")

        def usage(self, candidate):
            self.check(candidate)
            if existing:
                proc = subject_dispatch.invoke(existing, ["usage"], 45, route_digest=route_digest)
                if proc.returncode:
                    raise ValueError("Original account usage unavailable")
                balance, rate = compute.usage(proc.stdout)
                counts = re.findall(r"^Active assignments: (\d+)\s*$", proc.stdout, re.M)
                if len(counts) != 1:
                    raise ValueError("Original account usage is incomplete")
                count = int(counts[0])
            else:
                fields = account_read.read_provider(provider, row, "usage", subject)
                balance, rate, count = (fields[n] for n in ("balance_cu", "rate_cu_per_hour", "active_assignments"))
            # Ledger telemetry retains the precision of the original CLI readings.
            claim = dict(verified_subject_key=key) if existing else dict(iss="https://accounts.google.com", sub=subject)
            return dict(**claim, balance=format(balance, ".2f"),
                        active=count, rate=rate, epoch=time.time())

        def invoke(self, command, *, check, env):
            import subject_dispatch as bridge
            self.check(directory)
            rid = env["STUDIO_CAMPAIGN_ATTEMPT_ID"]
            if not re.fullmatch("[0-9a-f]{32}", rid):
                raise ValueError("Invalid attempt identity")
            if existing:
                route = existing
                if route.name != "studio-" + rid:
                    raise ValueError("Resume attempt identity changed")
            else:
                from multi_meter import PrelaunchNotSubmitted
                try:
                    route_root.mkdir(mode=0o700, exist_ok=True)
                    route = bridge.bind(route_root, "studio-" + rid, settings, row["id"], row["route"],
                                        "https://accounts.google.com", subject)
                except (OSError, ValueError) as exc:
                    raise PrelaunchNotSubmitted("local account route creation failed: " + str(exc)) from exc
            try:
                proc = subprocess.Popen(command, env=dict(env, STUDIO_SUBJECT_LEASE=str(route)))
            except (FileNotFoundError, PermissionError) as exc:
                if existing:
                    raise
                from multi_meter import PrelaunchNotSubmitted
                raise PrelaunchNotSubmitted("compute process could not be started: " + str(exc)) from exc
            with proc:
                code = proc.wait()
            result = subprocess.CompletedProcess(command, code)
            if check:
                result.check_returncode()
            return result

    binding = AccountBinding()
    binding.origin = origin
    return binding


def seal_origin(alias):
    """Owner attests which verified native registration funded the existing campaign."""
    import fcntl
    from campaign import private_state_file
    jobs, settings, python = paths()
    directory = job_service.campaign_dir(jobs)
    import campaign
    with campaign.private_lock_file(directory / "campaign.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = job_service.read_json(directory / "campaign.json", 1 << 20)
        with profiles.directory_lock(settings) as fd:
            row = profiles.load(fd)["accounts"].get(alias)
        if not row or row["route"] != "official":
            raise ValueError("Original campaign requires a registered native account")
        args = SimpleNamespace(state_dir=settings, python=python)
        identity = account_read.read_provider(args, row, "identity")
        key = account_read.subject_digest(identity["issuer"], identity["sub"])
        usage = account_read.read_provider(args, row, "usage", identity["sub"])
        if usage["rate_cu_per_hour"] or usage["active_assignments"] or any(directory.glob("compute*/job.json")):
            raise ValueError("Original account or campaign has active work")
        if ledger.get("multi_meter", {}).get("origin", key) != key:
            raise ValueError("Original budget account differs")
        with profiles.directory_lock(settings) as fd:
            if profiles.load(fd)["accounts"].get(alias) != row:
                raise ValueError("Registration changed")
            account_read.check_pin(fd, "subject-" + row["id"], key, False)
            account_read.check_pin(fd, "campaign-origin.sha256", key, True)
    return {"origin_pinned": True, "alias": alias, "ledger_modified": False}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Pin the owner-confirmed original account of an existing budget.")
    parser.add_argument("--confirm-original", required=True, metavar="ALIAS")
    try:
        print(json.dumps(seal_origin(parser.parse_args().confirm_original)))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Original account pin failed: {exc}\n")
