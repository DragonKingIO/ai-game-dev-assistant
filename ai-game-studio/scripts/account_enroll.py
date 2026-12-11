"""Owner-terminal enrollment or same-identity reauthorization of a registered Colab slot."""
from contextlib import redirect_stderr, redirect_stdout
import argparse
import hashlib
import getpass
from importlib.resources import files
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import warnings
from unittest.mock import patch

# The worker is launched with -I, using only the package's sibling scripts.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import account_cli
import account_read
import profiles


def configure_parser(parser):
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True, help="Colab CLI Python executable")
    parser.add_argument("alias", help="Existing owner registration alias")
    parser.add_argument("--reauthorize", action="store_true",
                        help="Replace credentials in an occupied isolated slot for its pinned identity")
    parser.add_argument("--confirm", required=True, metavar="REGISTRATION_ID",
                        help="Confirm the immutable ID shown by profiles list")


def require_terminal():
    if not os.isatty(0) or not os.isatty(2):
        raise ValueError("owner_terminal_required")


def first_credentials():
    from colab_cli import auth
    if (auth.KEYRING_SERVICE_NAME, auth.KEYRING_USERNAME) != account_cli.NATIVE:
        raise ValueError("unsupported_cli_interface")
    config = json.loads(files("colab_cli").joinpath("oauth_config.json").read_text())
    # Use the official copy/paste flow with the candidate's controlling-terminal prompt.
    with open("/dev/tty", "w") as tty, redirect_stderr(tty), warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        with patch("builtins.input", lambda prompt: getpass.getpass(prompt, stream=tty)):
            return auth._run_remote_flow(config)


def verified_digest(credentials):
    from google.auth.transport.requests import AuthorizedSession
    with AuthorizedSession(credentials) as session:
        session.trust_env = False
        subject = account_cli.observed_subject(session)
    return account_read.subject_digest("https://accounts.google.com", subject)


def slot_snapshot(storage, slot):
    value = storage.get_password(*slot)
    return None if value is None else hashlib.sha256(value.encode()).digest()


def pinned_digest(fd, name):
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(handle)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid() or info.st_nlink != 1):
            raise ValueError("invalid_pin")
        data = stream.read(65)
    if not re.fullmatch(b"[a-f0-9]{64}", data):
        raise ValueError("invalid_pin")
    return data.decode("ascii")


def enroll(state_dir, alias, confirm, reauthorize=False):
    with profiles.directory_lock(state_dir) as fd:
        row = profiles.load(fd)["accounts"].get(alias)
        if not row or row["id"] != confirm:
            raise ValueError("registration_changed")
        name = "subject-" + row["id"]
        pin = pinned_digest(fd, name)
        if reauthorize and (row["route"] != "isolated" or pin is None):
            raise ValueError("pinned_isolated_slot_required")
        account_cli.compatible()
        slot = profiles.credential_slot(row["id"], row["route"])
        storage = account_cli.mac_storage()
        previous = slot_snapshot(storage, slot)
        if previous is None and reauthorize:
            raise ValueError("slot_empty")
        if previous is not None and not reauthorize:
            raise ValueError("slot_occupied")

    credentials = first_credentials()
    digest = verified_digest(credentials)
    if pin is not None and pin != digest:
        raise ValueError("identity_mismatch")
    payload = credentials.to_json()

    with profiles.directory_lock(state_dir) as fd:
        if profiles.load(fd)["accounts"].get(alias) != row:
            raise ValueError("registration_changed")
        if slot_snapshot(storage, slot) != previous:
            raise ValueError("slot_changed")
        if pinned_digest(fd, name) != pin:
            raise ValueError("pin_changed")
        account_read.check_pin(fd, name, digest, create=not reauthorize)
        storage.set_password(*slot, payload)
    return dict(ok=True, alias=alias, registration_id=confirm, route=row["route"],
                enrolled=True, identity_verified=True)


def run(args):
    require_terminal()
    cmd = [str(args.python.absolute()), "-I", "-B", str(Path(__file__).resolve()),
           str(args.state_dir.absolute()), args.alias, args.confirm]
    if args.reauthorize:
        cmd.append("--reauthorize")
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        raise ValueError("enrollment_worker_failed") from None
    if proc.returncode or result.get("ok") is not True:
        code = result.get("error")
        raise ValueError(code if code in PUBLIC_ERRORS else "enrollment_failed")
    return result


PUBLIC_ERRORS = ("owner_terminal_required", "registration_changed", "slot_occupied",
                 "pinned_isolated_slot_required", "invalid_pin", "pin_changed", "slot_changed",
                 "slot_empty", "identity_mismatch",
                 "unsupported_cli_interface", "unsupported_cli_version", "macos_required",
                 "cannot_disable_keychain_ui", "identity_unavailable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_dir", type=Path)
    parser.add_argument("alias")
    parser.add_argument("confirm")
    parser.add_argument("--reauthorize", action="store_true")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        require_terminal()
        # Only first_credentials opens the actual terminal for the official URL and code.
        with open(os.devnull, "w") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
            result = enroll(args.state_dir, args.alias, args.confirm, args.reauthorize)
    except (Exception, KeyboardInterrupt) as exc:
        code = str(exc)
        print(json.dumps({"ok": False, "error": code if code in PUBLIC_ERRORS else "enrollment_failed"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
