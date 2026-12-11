"""Google Drive desktop OAuth for the trusted Mac controller. Standard library only."""
import argparse
import base64
import contextlib
import ctypes as C
import fcntl
import hashlib
import http.server
import json
import os
from pathlib import Path
import resource
import secrets
import stat
import sys
import time
from urllib import error, parse, request

SCOPE = "https://www.googleapis.com/auth/drive.file"
SERVICE = b"studio-p0-production.drive.oauth.v1"
CONFIG = Path.home() / ".config/studio-p0/drive-desktop.json"
TOKEN = "https://oauth2.googleapis.com/token"
ABOUT = "https://www.googleapis.com/drive/v3/about?fields=kind"


class OAuthError(Exception):
    pass


def mac_only():
    if sys.platform != "darwin":
        raise OAuthError("Mac controller required")


def client_config():
    mac_only()
    try:
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise OAuthError("private Desktop client configuration missing or inaccessible") from None
    with os.fdopen(fd) as f:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
            raise OAuthError("Desktop JSON must be an owner-only regular file")
        try:
            data = json.load(f)["installed"]
            for key in ("project_id", "client_id", "client_secret"):
                if not isinstance(data[key], str) or not data[key]:
                    raise ValueError
            if not data["client_id"].endswith(".apps.googleusercontent.com"):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise OAuthError("invalid Google Desktop client JSON") from None
    return data


class Keychain:
    def __init__(self, client_id):
        mac_only()
        self.sec = C.CDLL("/System/Library/Frameworks/Security.framework/Security")
        self.cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.check(self.sec.SecKeychainSetUserInteractionAllowed(False))
        self.account = client_id.encode()
        self.chain = C.c_void_p()
        path = Path.home() / "Library/Keychains/login.keychain-db"
        self.check(self.sec.SecKeychainOpen(os.fsencode(path), C.byref(self.chain)))

    def close(self):
        self.cf.CFRelease(self.chain)

    @staticmethod
    def check(status):
        if status:
            raise OAuthError(f"Keychain OSStatus {status}")

    def item(self, operation, value=None):
        length, data, item = C.c_uint32(), C.c_void_p(), C.c_void_p()
        args = (self.chain, len(SERVICE), SERVICE, len(self.account), self.account)
        read = operation == "read"
        status = self.sec.SecKeychainFindGenericPassword(
            *args, C.byref(length) if read else None, C.byref(data) if read else None, C.byref(item))
        if status == -25300:
            if operation == "store":
                raw = value.encode()
                self.check(self.sec.SecKeychainAddGenericPassword(*args, len(raw), raw, None))
                return
            if operation == "status":
                return False
            raise OAuthError("initial authorization required")
        self.check(status)
        try:
            if read:
                return C.string_at(data, length.value).decode()
            if operation == "store":
                raw = value.encode()
                self.check(self.sec.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw))
            return True
        finally:
            if data.value:
                self.sec.SecKeychainItemFreeContent(None, data)
            self.cf.CFRelease(item)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def google(url, fields=None, bearer=None):
    req = request.Request(url, data=parse.urlencode(fields).encode() if fields else None)
    if bearer:
        req.add_header("Authorization", "Bearer " + bearer)
    try:
        with request.build_opener(NoRedirect()).open(req, timeout=25) as response:
            return json.load(response)
    except error.HTTPError as exc:
        with exc:
            body = exc.read(32768)
        reason = next((v for v in (b'invalid_grant', b'invalid_client', b'SERVICE_DISABLED')
                       if v in body), b'request_failed').decode()
        raise OAuthError(f"Google HTTP {exc.code} {reason}") from None
    except (OSError, ValueError, error.URLError):
        raise OAuthError("Google network or response error") from None


def token_response(config, grant):
    result = google(TOKEN, dict(client_id=config["client_id"], client_secret=config["client_secret"], **grant))
    initial = grant["grant_type"] == "authorization_code"
    if result.get("scope", "" if initial else SCOPE).split() != [SCOPE]:
        raise OAuthError("unexpected granted scope")
    if result.get("token_type", "").lower() != "bearer" or not result.get("access_token"):
        raise OAuthError("incomplete bearer response")
    if initial and not result.get("refresh_token"):
        raise OAuthError("Google did not grant offline access")
    return result


@contextlib.contextmanager
def session(config):
    # Serialize initial authorization and refresh, including refresh-token rotation.
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        with contextlib.closing(Keychain(config["client_id"])) as keychain:
            yield keychain
    finally:
        os.close(fd)


def access_token():
    """Return a short-lived bearer to trusted Mac code in memory."""
    config = client_config()
    with session(config) as keychain:
        result = token_response(config, dict(grant_type="refresh_token", refresh_token=keychain.item("read")))
        if result.get("refresh_token"):
            keychain.item("store", result["refresh_token"])
        return result["access_token"]


def authorize(config):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise OAuthError("authorize requires a local interactive terminal")
    if input(f'Authorize project {config["project_id"]} for drive.file? Type AUTHORIZE: ') != "AUTHORIZE":
        raise OAuthError("cancelled")
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

    class Callback(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = parse.urlsplit(self.path)
            q = parse.parse_qs(parts.query)
            valid = (parts.path == "/callback" and self.headers.get("Host") == authority
                     and q.get("state") == [state])
            if valid and (q.get("error") or len(q.get("code", [])) == 1):
                self.server.answer = None if q.get("error") else q["code"][0]
                self.send_response(200)
            else:
                self.send_response(400)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b"Return to the Mac terminal.")

        def setup(self):
            super().setup()
            self.connection.settimeout(2)

    with session(config) as keychain, http.server.HTTPServer(("127.0.0.1", 0), Callback) as server:
        authority = f"127.0.0.1:{server.server_port}"
        redirect = f"http://{authority}/callback"
        print("https://accounts.google.com/o/oauth2/v2/auth?" + parse.urlencode(dict(
            client_id=config["client_id"], redirect_uri=redirect, scope=SCOPE, response_type="code",
            state=state, code_challenge=challenge, code_challenge_method="S256",
            access_type="offline", prompt="consent", include_granted_scopes="false")), flush=True)
        deadline = time.monotonic() + 180
        server.timeout = 1
        while time.monotonic() < deadline and not hasattr(server, "answer"):
            server.handle_request()
        if not getattr(server, "answer", None):
            raise OAuthError("consent denied or timed out")
        result = token_response(config, dict(grant_type="authorization_code", code=server.answer,
                                            redirect_uri=redirect, code_verifier=verifier))
        probe(result["access_token"])
        keychain.item("store", result["refresh_token"])


def probe(token):
    if google(ABOUT, bearer=token).get("kind") != "drive#about":
        raise OAuthError("unexpected Drive API response")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["status", "authorize", "verify"])
    action = p.parse_args().action
    if action == "verify":
        probe(access_token())
    elif action == "authorize":
        authorize(client_config())
    else:
        with contextlib.closing(Keychain(client_config()["client_id"])) as keychain:
            if not keychain.item("status"):
                raise OAuthError("no matching Keychain item")
    print(f"{action}: OK")


if __name__ == "__main__":
    try:
        main()
    except (OAuthError, OSError) as exc:
        sys.exit(str(exc) if isinstance(exc, OAuthError) else "local operation failed")
