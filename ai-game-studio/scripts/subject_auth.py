"""Non-enrolling session adapter derived from the reviewed account-selection CLI."""
import ctypes
from importlib.metadata import version
from importlib.resources import files
import os
import pwd
import re
import sys
from unittest.mock import patch

import keyring
from keyring.backend import KeyringBackend

import profiles

NATIVE = ("google-colab-cli", "oauth_token")
USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"


class Refused(Exception):
    """Only fixed, public error codes may be returned."""


class RegisteredSlot(KeyringBackend):
    priority = 0

    def __init__(self, row, storage):
        self.slot = profiles.credential_slot(row["id"], row["route"])
        self.storage = storage
        self.missing = False
        self.failed = False

    def _call(self, method, service, username, *args):
        if (service, username) != NATIVE:
            raise Refused("unexpected_keyring_request")
        try:
            return getattr(self.storage, method)(*self.slot, *args)
        except Exception:
            self.failed = True
            raise Refused("keychain_unavailable") from None

    def get_password(self, service, username):
        value = self._call("get_password", service, username)
        self.missing = value is None
        return value

    def set_password(self, service, username, value):
        self._call("set_password", service, username, value)

    def delete_password(self, service, username):
        raise Refused("interactive_deletion_required")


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
    if (auth.KEYRING_SERVICE_NAME, auth.KEYRING_USERNAME) != NATIVE:
        raise Refused("unsupported_cli_interface")
    # Security.framework resolves the login keychain against the OS user's home.
    # The official CLI gets the disposable lease HOME again before it opens any state.
    login_home = pwd.getpwuid(os.getuid()).pw_dir
    with patch.dict(os.environ, HOME=login_home):
        return _load_session(auth, row, storage)


def _load_session(auth, row, storage):
    slot = RegisteredSlot(row, storage if storage is not None else mac_storage())
    keyring.set_keyring(slot)

    def first_authorization(config):
        if slot.failed:
            raise Refused("keychain_unavailable")
        raise Refused("authorization_required" if slot.missing else "credential_unavailable")

    # Official get_credentials refreshes an expired credential. It can swallow a
    # storage error; inspect the adapter result before permitting a provider read.
    with patch.object(auth, "LEGACY_TOKEN_PATH", "/dev/null/no-legacy"), patch.object(
            auth, "_run_remote_flow", first_authorization):
        session = auth.get_credentials(str(files("colab_cli").joinpath("oauth_config.json")),
                                       provider=auth.AuthProvider.OAUTH2)
    if slot.failed:
        session.close()
        raise Refused("keychain_unavailable")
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
