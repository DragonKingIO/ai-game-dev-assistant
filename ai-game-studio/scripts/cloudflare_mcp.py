#!/usr/bin/env python3
"""Run the 0 CU MCP origin behind Cloudflare Access Managed OAuth."""
import argparse
import json
import os
import stat
import re
import threading
import sys
import time

from mcp_server import HTTPServer

LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


class AccessVerifier:
    def __init__(self, issuer, audience, emails, host):
        if not re.fullmatch(r"https://" + LABEL + r"\.cloudflareaccess\.com", issuer):
            raise ValueError("Expected an HTTPS Cloudflare Access team issuer")
        if not re.fullmatch(LABEL + r"(?:\." + LABEL + r")+", host) or len(host) > 253:
            raise ValueError("Expected the exact public DNS hostname")
        if not audience or audience.strip() != audience:
            raise ValueError("Expected an application audience")
        self.emails = frozenset(emails)
        if not self.emails or any(not re.fullmatch(r"[^\s@*]+@[^\s@*]+", e) for e in self.emails):
            raise ValueError("Expected exact allowed email addresses")
        try:
            import jwt
            from jwt.algorithms import RSAAlgorithm  # Ensure the optional crypto backend is present.
        except ImportError:
            raise RuntimeError("Install PyJWT[crypto]>=2.10.1,<3 for the Cloudflare origin") from None
        self.jwt = jwt
        self.issuer = issuer
        self.audience = audience
        self.host = host
        self.client = jwt.PyJWKClient(issuer + "/cdn-cgi/access/certs", timeout=4)
        self.keys = {}
        self.refreshed = float("-inf")
        self.retry_after = float("-inf")
        self.lock = threading.Lock()

    @staticmethod
    def audit_tool(name, status, seconds):
        record = {"event": "mcp_tool", "time_unix_ms": time.time_ns() // 1_000_000,
                  "tool": name, "status": status, "duration_ms": round(seconds * 1000, 3)}
        print(json.dumps(record), file=sys.stderr, flush=True)

    def signing_key(self, kid):
        with self.lock:
            now = time.monotonic()
            if now - self.refreshed < 300 and kid in self.keys:
                return self.keys[kid]
            if now >= self.retry_after:
                self.retry_after = now + 10
                keys = self.client.get_signing_keys(refresh=True)
                self.keys = {k.key_id: k.key for k in keys if k.key_type == "RSA"}
                self.refreshed = now
            if now - self.refreshed < 300:
                return self.keys.get(kid)
            return None

    def authenticate(self, token):
        denied = (401, None)
        if not token or len(token) > 16384:
            return denied
        try:
            header = self.jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not 1 <= len(kid) <= 256:
                return denied
            key = self.signing_key(kid)
            if key is None:
                return denied
            claims = self.jwt.decode(token, key, algorithms=["RS256"], issuer=self.issuer,
                                     audience=self.audience,
                                     options={"require": ["iss", "aud", "exp", "sub", "email", "type"]})
            if claims["type"] != "app" or not isinstance(claims["sub"], str) or not claims["sub"]:
                return denied
            if type(claims["exp"]) is not int or claims["iss"] != self.issuer:
                return denied
            email = claims["email"]
            if not isinstance(email, str) or email not in self.emails:
                return 403, None
            return 0, (claims["sub"], email)
        except (self.jwt.PyJWTError, ValueError, TypeError, OverflowError, OSError):
            return denied


def load_config(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)):
            raise ValueError("Expected an owner-private regular config (0400 or 0600)")
        raw = source.read(16385)
    if len(raw) > 16384:
        raise ValueError("Config exceeds 16 KiB")
    config = json.loads(raw)
    required = {"hostname", "issuer", "audience", "email"}
    if not isinstance(config, dict) or not required <= config.keys() <= required | {"port"}:
        raise ValueError("Expected hostname, issuer, audience, email and optional port")
    if any(not isinstance(config[k], str) for k in required):
        raise ValueError("Configuration fields must be strings")
    port = config.get("port", 18796)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Expected TCP port 1 through 65535")
    verifier = AccessVerifier(config["issuer"], config["audience"], [config["email"]], config["hostname"])
    return verifier, port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Owner-private JSON with hostname, issuer, audience, email, port")
    args = parser.parse_args()
    try:
        access, port = load_config(args.config)
        with HTTPServer(port, access=access) as server:
            print(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}/mcp", "budget_cu": 0}), flush=True)
            server.serve_forever()
    except (RuntimeError, ValueError, OSError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
