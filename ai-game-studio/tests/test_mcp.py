"""Black-box interactive stdio contract tests backed by a local, zero-CU job service."""
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "scripts/mcp_server.py"


def request(number, method, params=None):
    msg = {"jsonrpc": "2.0", "method": method}
    if number is not None:
        msg["id"] = number
    if params is not None:
        msg["params"] = params
    return msg


def initialize(version="2025-11-25"):
    return request(1, "initialize", {"protocolVersion": version, "capabilities": {},
                                     "clientInfo": {"name": "fixture", "version": "1"}})


def call(number, tool, arguments=None):
    params = {"name": tool}
    if arguments is not None:
        params["arguments"] = arguments
    return request(number, "tools/call", params)


READY = [initialize(), request(None, "notifications/initialized")]


class StdioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "jobs"
        self.env = dict(os.environ, STUDIO_JOB_STATE=str(self.state), PYTHONDONTWRITEBYTECODE="1")

    def exchange(self, messages, *flags):
        lines = [m if isinstance(m, bytes) else json.dumps(m).encode() for m in messages]
        result = subprocess.run([sys.executable, "-B", str(SERVER), *flags], cwd=self.root, env=self.env,
                                input=b"\n".join(lines) + b"\n", capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        for reply in replies:
            self.assertEqual(reply["jsonrpc"], "2.0")
            self.assertNotEqual("error" in reply, "result" in reply)
        return replies

    def payload(self, reply):
        result = reply["result"]
        body = json.loads(result["content"][0]["text"])
        self.assertEqual(result["isError"], not body["ok"])
        return body

    def assert_no_jobs(self):
        self.assertEqual(list(self.state.glob("*/state.json")), [])

    def test_tunnel_budget_precedes_cloud_dispatch(self):
        replies = self.exchange(READY + [call(2, "job_submit", {"operation": "cloud", "profile": "l4"}),
                                         call(3, "plan", {"task": "asset-check"})], "--zero-cu")
        self.assertEqual(self.payload(replies[-2])["error"], "Tunnel session budget is 0 CU")
        self.assertTrue(self.payload(replies[-1])["ok"])
        self.assert_no_jobs()

    def test_lifecycle_negotiation_and_schema(self):
        msgs = [request(None, "notifications/initialized"), call(8, "job_submit"),
                initialize("future"), call(2, "job_submit"), request(None, "notifications/initialized"),
                request("catalog", "tools/list"), request(0, "ping")]
        early, init, gated, catalog, pong = self.exchange(msgs)
        self.assertEqual([r["id"] for r in (early, init, gated, catalog, pong)], [8, 1, 2, "catalog", 0])
        self.assertIn("error", early)
        self.assertIn("error", gated)
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(init["result"]["serverInfo"]["version"], (ROOT / "VERSION").read_text().strip())
        self.assertEqual(init["result"]["capabilities"], {"tools": {}})
        tools = {t["name"]: t["inputSchema"] for t in catalog["result"]["tools"]}
        self.assertEqual(set(tools), {"capabilities", "doctor", "balance", "estimate", "plan",
                                     "job_submit", "job_logs", "job_status", "job_result", "job_cancel"})
        self.assertEqual(tools["job_submit"]["required"], ["operation"])
        self.assertFalse(tools["job_submit"]["additionalProperties"])
        self.assertEqual(pong["result"], {})
        self.assertEqual(self.exchange([initialize("2024-11-05")])[0]["result"]["protocolVersion"], "2024-11-05")
        self.assert_no_jobs()

    def test_interactive_client_gets_reply_before_eof(self):
        with subprocess.Popen([sys.executable, "-B", str(SERVER)], cwd=self.root, env=self.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                for msg in READY + [call("plan", "plan", {"task": "asset-check"})]:
                    proc.stdin.write(json.dumps(msg).encode() + b"\n")
                    proc.stdin.flush()
                    if "id" in msg:
                        with selectors.DefaultSelector() as selector:
                            selector.register(proc.stdout, selectors.EVENT_READ)
                            self.assertTrue(selector.select(5), "No live stdio reply")
                        reply = json.loads(proc.stdout.readline())
                        self.assertEqual(reply["id"], msg["id"])
                        if msg["id"] == "plan":
                            self.assertEqual(self.payload(reply)["selection"]["id"], "asset-check")
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)
        self.assert_no_jobs()

    def test_job_dispatch_and_opt_in(self):
        msgs = [call(1, "capabilities"), call(2, "plan", {"task": "车轮; echo text\n第二行"}),
                call(3, "estimate", {"operation": "fixture"}),
                call(4, "estimate", {"operation": "cloud", "profile": "missing"}),
                call(5, "job_submit", {"operation": "cloud", "profile": "missing"})]
        caps, plan, fixture, cloud, rejected = map(self.payload, self.exchange(READY + msgs)[1:])
        self.assertIn("fixture", caps["operations"])
        self.assertFalse(plan["allocated"])
        self.assertEqual(fixture["estimated_cu"], 0)
        self.assertEqual(cloud["authorized_cu"], 0)
        self.assertFalse(rejected["ok"])
        self.assert_no_jobs()

    def test_invalid_calls_cannot_dispatch(self):
        base = {"operation": "fixture"}
        invalid = [{}, {"operation": "exec"}, dict(base, input="a"), dict(base, output="b"),
                   dict(base, runtime="c"), dict(base, script="pass"), dict(base, timeout=7)]
        invalid += [dict(base, budget_cu=n) for n in (-1, 0, 1, True, "1", None, 10**310)]
        msgs = [call(i, "job_submit", params) for i, params in enumerate(invalid, 20)]
        msgs += [call("shape", "job_submit", []), call("unknown", "arbitrary"),
                 call("old", "run", base), call("release", "release"), call(None, "job_submit", base)]
        replies = self.exchange(READY + msgs)[1:]
        self.assertEqual(len(replies), len(msgs) - 1)
        for reply in replies:
            if isinstance(reply["id"], str):
                self.assertEqual(reply["error"]["code"], -32602)
            else:
                self.assertFalse(self.payload(reply)["ok"])
        self.assert_no_jobs()

    def test_bad_frames_then_job_failure_and_recovery(self):
        msgs = [b'{bad', b'[]', b'\xff', b'{"jsonrpc":"2.0","method":"ping","id":null}',
                b'{"jsonrpc":"2.0","method":"tools/call","id":4,"params":{"x":NaN}}',
                request(5, "unimplemented"), *READY, call(9, "job_result", {"job_id": "0" * 32}),
                request(10, "notifications/initialized"), request(11, "ping")]
        replies = self.exchange(msgs)
        self.assertEqual([r["error"]["code"] for r in replies[:6]],
                         [-32700, -32600, -32700, -32600, -32700, -32601])
        self.assertFalse(self.payload(replies[7])["ok"])
        self.assertIn("error", replies[8])
        self.assertEqual(replies[9]["result"], {})
        self.assert_no_jobs()

    def test_option_like_user_values_are_literals(self):
        plan, invalid = self.exchange(READY + [call(4, "plan", {"task": "--help"}),
                                               call(5, "job_submit", {"operation": "--help"})])[1:]
        self.assertFalse(self.payload(plan)["allocated"])
        self.assertFalse(self.payload(invalid)["ok"])
        self.assert_no_jobs()


if __name__ == "__main__":
    unittest.main()
