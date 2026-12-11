"""Signed Access assertions and real loopback requests. No external issuer or Colab needed."""
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer as KeyServer
import io
import json
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cloudflare_mcp
from mcp_server import HTTPServer
from test_transport import rpc, initialize, call

try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    jwt = None

ISSUER = "https://demo.cloudflareaccess.com"
HOST = "studio.example.org"
EMAIL = "owner@example.org"
AUD = "sample-application"


@unittest.skipUnless(jwt, "requires optional PyJWT[crypto]")
class CloudflareOrigin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.private.public_key()))
        body = json.dumps({"keys": [dict(key, kid="local-key", use="sig", alg="RS256")]}).encode()

        class Keys(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/cdn-cgi/access/certs":
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = KeyServer(("127.0.0.1", 0), Keys)
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.key_url = f"http://127.0.0.1:{server.server_port}/cdn-cgi/access/certs"

    def setUp(self):
        self.access = cloudflare_mcp.AccessVerifier(ISSUER, AUD, [EMAIL], HOST)
        self.assertEqual(self.access.client.uri, ISSUER + "/cdn-cgi/access/certs")
        self.access.client = jwt.PyJWKClient(self.key_url)
        self.server = HTTPServer(0, access=self.access)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.token = self.sign()

    def sign(self, changes=None, missing=None, key=None, kid="local-key"):
        claims = dict(iss=ISSUER, aud=[AUD], exp=int(time.time()) + 300,
                      type="app", sub="local-user", email=EMAIL)
        claims.update(changes or {})
        if missing:
            del claims[missing]
        return jwt.encode(claims, key or self.private, algorithm="RS256", headers={"kid": kid})

    def request(self, msg=None, headers=None, method="POST", path="/mcp"):
        h = {"Host": HOST, "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "Cf-Access-Jwt-Assertion": self.token}
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
        try:
            c.request(method, path, json.dumps(msg), {k: v for k, v in h.items() if v is not None})
            res = c.getresponse()
            data = res.read()
            return res.status, res.getheader("Mcp-Session-Id"), json.loads(data) if data else None
        finally:
            c.close()

    def test_idle_session_expires_without_another_initialize(self):
        for method in ("POST", "DELETE"):
            with self.subTest(method=method):
                status, sid, _ = self.request(initialize())
                self.assertEqual(status, 200)
                with self.server.guard:
                    session, = self.server.sessions.values()
                    session.last_seen -= 3601
                status, _, _ = self.request(rpc("ping"), {"Mcp-Session-Id": sid}, method=method)
                self.assertEqual(status, 404)
                self.assertFalse(self.server.sessions)

    def test_claims_signature_and_authentication(self):
        for token in [None, "bad", self.sign(key=self.other), self.sign(kid="unknown"),
                      self.sign({"iss": ISSUER + "/"}), self.sign({"aud": ["other"]}),
                      self.sign({"exp": 0}), self.sign({"nbf": int(time.time()) + 120}),
                      self.sign({"type": "org"}), self.sign({"sub": ""}),
                      *(self.sign(missing=k) for k in ("iss", "aud", "exp", "sub", "email", "type"))]:
            h = {"Cf-Access-Jwt-Assertion": token, "Authorization": "Bearer test",
                 "Cf-Access-Authenticated-User-Email": EMAIL}
            self.assertEqual(self.request(initialize(), h)[0], 401)
        self.assertEqual(self.request(initialize(), {"Cf-Access-Jwt-Assertion": self.sign({"email": EMAIL.upper()})})[0], 403)
        self.assertEqual(self.server.sessions, {})

    def test_authority_and_methods(self):
        for h in [{"Host": "127.0.0.1"}, {"Host": HOST + ".example"}, {"Origin": "null"},
                  {"Origin": "http://" + HOST}, {"Origin": "https://elsewhere.test"}]:
            self.assertEqual(self.request(initialize(), h)[0], 403)
        for method in ("GET", "DELETE", "POST"):
            self.assertEqual(self.request(headers={"Cf-Access-Jwt-Assertion": None}, method=method)[0], 401)
        self.assertEqual(self.request(initialize(), {"Origin": "https://" + HOST})[0], 200)
        self.assertEqual(self.request(initialize(), path="/other")[0], 404)

    def test_session_budget_and_audit(self):
        status, sid, _ = self.request(initialize())
        self.assertEqual(status, 200)
        h = {"Mcp-Session-Id": sid}
        other = dict(h, **{"Cf-Access-Jwt-Assertion": self.sign({"sub": "other-user"})})
        self.assertEqual(self.request(rpc("ping"), other)[0], 404)
        self.assertEqual(self.request(headers=other, method="DELETE")[0], 404)
        self.assertEqual(self.request(rpc("ping"), dict(h, **{"Cf-Access-Jwt-Assertion": self.sign({"exp": 1})}))[0], 401)
        self.assertEqual(self.request(rpc("notifications/initialized", request_id=None), h)[0], 202)
        audit = io.StringIO()
        with contextlib.redirect_stderr(audit):
            with patch("mcp_server.call_tool", side_effect=AssertionError("cloud dispatch must be blocked")):
                _, _, result = self.request(call("job_submit", {"operation": "cloud", "profile": "private"}), h)
                self.assertTrue(result["result"]["isError"])
            _, _, result = self.request(call("plan", {"task": "GLB 检查"}), h)
            self.assertFalse(result["result"]["isError"])
            self.request(call("unrecognized-private-input"), h)
        events = [json.loads(line) for line in audit.getvalue().splitlines()]
        self.assertEqual([(e["tool"], e["status"]) for e in events], [("job_submit", "error"), ("plan", "ok")])
        for e in events:
            self.assertEqual(set(e), {"event", "time_unix_ms", "tool", "status", "duration_ms"})
        self.assertEqual(self.request(headers=h, method="DELETE")[0], 200)
        self.assertEqual(self.request(rpc("ping"), h)[0], 404)

    def test_jwks_cache_and_outage(self):
        with patch.object(self.access.client, "get_signing_keys",
                          wraps=self.access.client.get_signing_keys) as fetch:
            self.assertEqual(self.access.authenticate(self.token)[0], 0)
            self.assertEqual(self.access.authenticate(self.sign(kid="unknown"))[0], 401)
            self.assertEqual(self.access.authenticate(self.token)[0], 0)
            self.assertEqual(fetch.call_count, 1)
        self.access.refreshed -= 301
        self.access.retry_after -= 301
        with patch.object(self.access.client, "get_signing_keys", side_effect=OSError("offline")):
            self.assertEqual(self.access.authenticate(self.token)[0], 401)
            self.assertEqual(self.access.authenticate(self.token)[0], 401)

    def test_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "origin.json"
            path.write_text(json.dumps(dict(hostname=HOST, audience=AUD, issuer=ISSUER, email=EMAIL)))
            path.chmod(0o600)
            self.assertEqual(cloudflare_mcp.load_config(path)[1], 18796)
            link = path.with_suffix(".link")
            link.symlink_to(path)
            with self.assertRaises(OSError):
                cloudflare_mcp.load_config(link)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                cloudflare_mcp.load_config(path)

    def test_local_latency(self):
        start = time.perf_counter()
        status, sid, _ = self.request(initialize())
        cold = (time.perf_counter() - start) * 1000
        self.assertEqual(status, 200)
        samples = []
        for _ in range(100):
            start = time.perf_counter()
            self.assertEqual(self.request(rpc("ping"), {"Mcp-Session-Id": sid})[0], 200)
            samples.append((time.perf_counter() - start) * 1000)
        print(json.dumps({"metric": "loopback_http_ms", "cold_init_with_local_jwks": round(cold, 3),
                          "warm_ping_n": len(samples), "warm_p50": round(statistics.median(samples), 3),
                          "warm_p95": round(sorted(samples)[94], 3)}))


if __name__ == "__main__":
    unittest.main()
