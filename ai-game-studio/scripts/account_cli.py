"""Read identity or usage for one owner-selected Colab registration; never allocate."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import ctypes
from importlib.metadata import version
from importlib.resources import files
import json
import logging
import math
import os
import re
import sys
from unittest.mock import patch

import profiles

NATIVE = ("google-colab-cli", "oauth_token")
USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"


class Refused(Exception):
    """Only fixed, public error codes may be returned."""


def compatible():
    if (version("google-colab-cli"), version("keyring")) != ("0.8.0", "25.7.0"):
        raise Refused("unsupported_cli_version")


def mac_storage():
    if sys.platform != "darwin":
        raise Refused("macos_required")
    from keyring.backends.macOS import Keyring
    # Keychain access that requires a security dialog must fail in this process.
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    disable = security.SecKeychainSetUserInteractionAllowed
    disable.argtypes = [ctypes.c_ubyte]
    disable.restype = ctypes.c_int32
    if disable(False) != 0:
        raise Refused("cannot_disable_keychain_ui")
    return Keyring()


def official_session(row, storage=None):
    from colab_cli import auth
    from google.auth.transport.requests import AuthorizedSession

    compatible()
    if (auth.KEYRING_SERVICE_NAME, auth.KEYRING_USERNAME) != NATIVE:
        raise Refused("unsupported_cli_interface")
    slot = profiles.credential_slot(row["id"], row["route"])
    storage = mac_storage() if storage is None else storage
    read_failed = False

    def read_slot():
        nonlocal read_failed
        try:
            return auth._run_with_timeout(lambda: storage.get_password(*slot),
                                          timeout=auth.KEYRING_TIMEOUT_SECONDS)
        except Exception:
            read_failed = True
            raise Refused("keychain_unavailable") from None

    def deny_login(config):
        raise Refused("keychain_unavailable" if read_failed else "authorization_required")

    # Use the official loader and its normal refresh, scoped to this single CLI
    # process. Refreshed credentials live only in memory; skip legacy migration.
    with patch.object(auth, "_get_token_from_keyring", read_slot), patch.object(
            auth, "_save_token_to_keyring", lambda _: None), patch.object(
            auth, "LEGACY_TOKEN_PATH", "/dev/null/no-legacy"), patch.object(
            auth, "_run_remote_flow", deny_login):
        credentials = auth._get_google_auth_credentials(str(files("colab_cli").joinpath("oauth_config.json")))

    class QuerySession(AuthorizedSession):
        def request(self, method, url, **kwargs):
            if method.upper() != "GET" or url not in (
                    USERINFO, "https://colab.research.google.com/tun/m/ccu-info"):
                raise Refused("unsupported_provider_request")
            kwargs.update(timeout=15, allow_redirects=False)
            return super().request(method, url, **kwargs)

    session = QuerySession(credentials, max_refresh_attempts=0)
    session.trust_env = False
    return session


def observed_subject(session):
    response = session.get(USERINFO, timeout=15, allow_redirects=False)
    if response.status_code != 200:
        raise Refused("identity_unavailable")
    sub = response.json().get("sub")
    if not isinstance(sub, str) or not re.fullmatch(r"[!-~]{1,255}", sub):
        raise Refused("identity_unavailable")
    return sub


def usage(session):
    from colab_cli.client import Client, Prod
    info = Client(Prod(), session).get_consumption_user_info()
    balance, rate, count = info.paid_compute_units_balance, info.consumption_rate_hourly, info.assignments_count
    if not all(math.isfinite(x) and x >= 0 for x in (balance, rate)) or count < 0:
        raise Refused("invalid_provider_usage")
    return dict(balance_cu=balance, rate_cu_per_hour=rate, active_assignments=count)


def run(args, session_factory=official_session, usage_reader=usage):
    if args.command not in ("identity", "usage"):
        raise Refused("unsupported_operation")
    if args.command == "usage" and not args.expected_sub:
        raise Refused("expected_subject_required")
    with profiles.directory_lock(args.state_dir) as fd:
        registry = profiles.load(fd)
        rows = [row for row in registry["accounts"].values() if row["id"] == args.id]
        if len(rows) != 1 or rows[0]["route"] != args.route:
            raise Refused("registration_changed")
        with session_factory(rows[0]) as session:
            subject = observed_subject(session)
            if args.expected_sub is not None and subject != args.expected_sub:
                raise Refused("identity_mismatch")
            result = dict(registration_id=args.id, route=args.route)
            if args.command == "identity":
                return dict(**result, issuer="https://accounts.google.com", sub=subject)
            return dict(**result, **usage_reader(session))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--id", required=True, help="Immutable account registration ID")
    parser.add_argument("--route", choices=profiles.ROUTES, required=True)
    pin = parser.add_mutually_exclusive_group()
    pin.add_argument("--expected-sub")
    pin.add_argument("--expected-sub-stdin", action="store_true")
    parser.add_argument("command", choices=("identity", "usage"))
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    if args.expected_sub_stdin:
        args.expected_sub = sys.stdin.readline(257).rstrip("\n")
    # No CLI diagnostics, OAuth payloads or request headers in machine output.
    try:
        with open(os.devnull, "w") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
            result = run(args)
    except Refused as exc:
        print(json.dumps({"ok":False,"error":str(exc)}))
        return 1
    except Exception:
        print(json.dumps({"ok":False,"error":"operation_failed"}))
        return 1
    print(json.dumps(dict(ok=True, **result), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
