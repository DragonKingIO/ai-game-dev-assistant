"""Offline integration tests. All requests target temporary state on loopback/stdio."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "scripts/mcp_server.py"
SERVICE = ROOT / "scripts/service.py"
TOOLS = {"capabilities", "doctor", "balance", "estimate", "plan", "job_submit",
         "job_status", "job_logs", "job_cancel", "job_result"}


def rpc(method, params=None, request_id=1):
    req = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if request_id is not None:
        req["id"] = request_id
    return req


def initialize():
    return rpc("initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "test", "version": "1"},
                              "capabilities": {}})


def call(name, arguments=None):
    return rpc("tools/call", {"name": name, "arguments": arguments or {}})


class LocalState(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, STUDIO_JOB_STATE=str(self.root / "jobs"), PYTHONDONTWRITEBYTECODE="1")

    def stdio(self, *requests):
        data = b"".join(json.dumps(r).encode() + b"\n" for r in requests)
        proc = subprocess.run([sys.executable, "-B", str(SERVER)], input=data, capture_output=True,
                              check=True, env=self.env, timeout=10)
        self.assertEqual(proc.stderr, b"")
        return [json.loads(line) for line in proc.stdout.splitlines()]


class Stdio(LocalState):
    def test_jobs_only_and_denials(self):
        first, init, listed, removed, args, pong = self.stdio(
            rpc("tools/list"), initialize(), rpc("notifications/initialized", request_id=None),
            rpc("tools/list"), call("run", {"input": "/tmp/example", "budget_cu": 1}),
            call("job_submit", {"operation": "fixture", "script": "x"}), rpc("ping"))
        self.assertIn("error", first)
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual({tool["name"] for tool in listed["result"]["tools"]}, TOOLS)
        self.assertEqual(removed["error"]["code"], -32602)
        self.assertTrue(args["result"]["isError"])
        self.assertEqual(pong["result"], {})


@unittest.skipUnless(sys.platform == "darwin", "requires a macOS user launchd domain")
class LaunchAgentHTTP(LocalState):
    def setUp(self):
        super().setUp()
        self.state = self.root / "mcp"
        self.addCleanup(self.control, "stop")
        self.started = self.control("start")
        self.config = json.loads((self.state / "config.json").read_bytes())
        self.headers = {"Authorization": "Bearer " + self.config["token"], "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}

    def control(self, op):
        proc = subprocess.run([sys.executable, "-B", str(SERVICE), op, "--state-dir", str(self.state)],
                              check=True, capture_output=True, text=True, env=self.env, timeout=25)
        return json.loads(proc.stdout)

    def request(self, request=None, headers=None, method="POST"):
        c = http.client.HTTPConnection("127.0.0.1", self.config["port"], timeout=8)
        try:
            c.request(method, "/mcp", json.dumps(request) if request is not None else None,
                      self.headers if headers is None else headers)
            r = c.getresponse()
            raw = r.read()
            return r.status, dict(r.getheaders()), json.loads(raw) if raw else None
        finally:
            c.close()

    def connect(self):
        self.headers.pop("Mcp-Session-Id", None)
        status, headers, init = self.request(initialize())
        self.assertEqual(status, 200)
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.headers["Mcp-Session-Id"] = headers["Mcp-Session-Id"]
        self.assertEqual(self.request(rpc("notifications/initialized", request_id=None))[0], 202)

    def tool(self, name, args=None):
        code, _, msg = self.request(call(name, args))
        self.assertEqual(code, 200)
        result = msg["result"]
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(result["isError"], not payload["ok"])
        return payload

    def test_security_session_and_protocol(self):
        for change, expected in [({"Authorization": ""}, 401), ({"Authorization": "Bearer invalid"}, 401),
                                 ({"Host": "untrusted.invalid"}, 403), ({"Origin": "null"}, 403),
                                 ({"Origin": "https://untrusted.invalid"}, 403), ({"Accept": "text/plain"}, 406),
                                 ({"Content-Type": "text/plain"}, 415), ({"MCP-Protocol-Version": "other"}, 400)]:
            with self.subTest(change=change):
                self.assertEqual(self.request(initialize(), dict(self.headers, **change))[0], expected)
        self.assertEqual(self.request(rpc("tools/list"))[0], 400)
        self.connect()
        self.assertEqual(self.request(method="GET")[0], 405)
        self.assertEqual(self.request(rpc("tools/list"), dict(self.headers, **{"MCP-Protocol-Version": "2025-06-18"}))[0], 400)
        self.assertFalse(self.tool("job_submit", {"operation": "fixture", "budget_cu": 5})["ok"])
        self.assertFalse(self.tool("job_submit", {"operation": "cloud", "profile": "../x"})["ok"])
        self.assertFalse(self.tool("job_submit", {"operation": "cloud", "profile": "unregistered"})["ok"])
        self.assertEqual(self.request(method="DELETE")[0], 200)
        self.assertEqual(self.request(rpc("tools/list"))[0], 404)

    def test_restart_crash_recovery_and_shared_result(self):
        self.assertEqual(self.started, self.control("start"))
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.state / "config.json").stat().st_mode & 0o777, 0o600)
        self.connect()
        job = self.tool("job_submit", {"operation": "fixture"})
        self.assertTrue(job["ok"], job)
        key = {"job_id": job["job_id"]}
        for _ in range(100):
            if self.tool("job_status", key)["status"] == "succeeded":
                break
            time.sleep(.05)
        first = self.tool("job_result", key)
        self.assertTrue(first["ok"], first)
        data = base64.b64decode(first["data_base64"], validate=True)
        self.assertEqual(data[:4], b"glTF")
        self.assertEqual(hashlib.sha256(data).hexdigest(), first["sha256"])
        _, shared = self.stdio(initialize(), rpc("notifications/initialized", request_id=None), call("job_result", key))
        self.assertEqual(json.loads(shared["result"]["content"][0]["text"]), first)
        restarted = self.control("restart")
        self.assertNotEqual(self.started["pid"], restarted["pid"])
        self.assertEqual(self.started["url"], restarted["url"])
        self.assertEqual(self.request(rpc("tools/list"))[0], 404)
        os.kill(restarted["pid"], signal.SIGKILL)
        for _ in range(100):
            recovered = self.control("status")
            if recovered.get("status") == "running" and recovered["pid"] != restarted["pid"]:
                break
            time.sleep(.1)
        self.assertEqual(recovered["url"], restarted["url"])
        self.assertNotEqual(recovered["pid"], restarted["pid"])
        self.connect()
        self.assertEqual(self.tool("job_result", key), first)
        self.assertEqual(self.control("stop"), {"status": "stopped"})
        self.assertEqual(self.control("status"), {"status": "stopped"})
        with self.assertRaises(ConnectionRefusedError):
            self.request(rpc("ping"))


if __name__ == "__main__":
    unittest.main()
