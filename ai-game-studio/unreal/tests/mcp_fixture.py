"""Local HTTP fixtures for ue_staged_job's MCP helpers.

Run directly with ``python3 tests/mcp_fixture.py`` from the staged acceptance
folder. Only 127.0.0.1:8000 is used; no Studio service or cloud job is invoked.
"""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
import threading
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ue_staged_job


class MCPHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        self.server.requests.append({
            "path": self.path,
            "headers": dict(self.headers.items()),
            "body": body,
        })
        response = self.server.responder(self, body)
        payload = response.get("payload", b"")
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode()
        self.send_response(response.get("status", 200))
        for name, value in response.get("headers", {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


class MCPFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.server = HTTPServer(("127.0.0.1", 8000), MCPHandler)
        except OSError as error:
            raise unittest.SkipTest(
                "The fixture requires an unused local TCP port 8000: " + str(error)
            )
        cls.server.requests = []
        cls.server.responder = cls.default_response
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.server.requests.clear()
        self.server.responder = self.default_response

    @staticmethod
    def default_response(handler, body):
        method = body["method"]
        if method == "notifications/initialized":
            return {"status": 202}
        result = {
            "initialize": {"protocolVersion": "2025-11-25"},
            "tools/call": {"content": []},
        }.get(method, {"ok": True})
        return {
            "payload": {"jsonrpc": "2.0", "id": body.get("id"), "result": result},
            "headers": {"Content-Type": "application/json"},
        }

    def request(self, method="tools/list", params=None, number=7, session=None):
        session = session or {"version": "2025-11-25", "id": None}
        return ue_staged_job.mcp_request(session, method, params, number)

    def test_normal_json_request(self):
        session = {"version": "2025-11-25", "id": None}
        result = self.request(session=session, params={"cursor": "next"})
        self.assertEqual(result, {"ok": True})
        request = self.server.requests[0]
        self.assertEqual(request["path"], "/mcp")
        self.assertEqual(request["body"], {
            "jsonrpc": "2.0", "method": "tools/list",
            "params": {"cursor": "next"}, "id": 7,
        })
        self.assertEqual(request["headers"]["Accept"], "application/json, text/event-stream")
        self.assertEqual(request["headers"]["Content-Type"], "application/json")
        self.assertEqual(request["headers"]["MCP-Protocol-Version"], "2025-11-25")
        self.assertNotIn("Mcp-Session-Id", request["headers"])

    def test_sse_response(self):
        result = {"tools": [{"name": "call_tool"}]}
        event = (
            b"event: message\r\n"
            b"data: " + json.dumps({"jsonrpc": "2.0", "id": 7, "result": result}).encode() + b"\r\n\r\n"
        )
        self.server.responder = lambda handler, body: {
            "payload": event,
            "headers": {"Content-Type": "text/event-stream"},
        }
        self.assertEqual(self.request(), result)

    def test_sse_multiline_data(self):
        result = {"tools": [{"name": "call_tool"}]}
        event = (
            b"event: message\n"
            b"data: {\"jsonrpc\":\"2.0\",\"id\":7,\n"
            b"data: \"result\":{\"tools\":[{\"name\":\"call_tool\"}]}}\n\n"
        )
        self.server.responder = lambda handler, body: {
            "payload": event,
            "headers": {"Content-Type": "text/event-stream"},
        }
        self.assertEqual(self.request(), result)

    def test_start_negotiates_protocol_and_propagates_session(self):
        def respond(handler, body):
            response = self.default_response(handler, body)
            if body["method"] == "initialize":
                response["payload"]["result"]["protocolVersion"] = "2025-06-18"
                response["headers"]["Mcp-Session-Id"] = "local-fixture-session"
            return response

        self.server.responder = respond
        session = ue_staged_job.mcp_start()
        self.assertEqual(session, {"version": "2025-06-18", "id": "local-fixture-session"})
        self.assertEqual([item["body"]["method"] for item in self.server.requests],
                         ["initialize", "notifications/initialized"])
        initialize, initialized = self.server.requests
        self.assertEqual(initialize["body"]["params"]["clientInfo"]["name"],
                         "ue5-staged-acceptance")
        self.assertEqual(initialize["headers"]["MCP-Protocol-Version"], "2025-11-25")
        self.assertNotIn("id", initialized["body"])
        self.assertEqual(initialized["headers"]["Mcp-Session-Id"], "local-fixture-session")
        self.assertEqual(initialized["headers"]["MCP-Protocol-Version"], "2025-06-18")

    def test_mcp_call_and_project_call(self):
        def respond(handler, body):
            arguments = body["params"]["arguments"]
            if arguments.get("tool_name") == "drive_sample":
                result = {"content": [{"type": "text", "text": json.dumps({
                    "returnValue": "no PIE world",
                })}]}
            else:
                result = {"content": [], "isError": False}
            return {"payload": {"jsonrpc": "2.0", "id": body["id"], "result": result}}

        self.server.responder = respond
        session = {"version": "2025-11-25", "id": "existing-session"}
        direct = ue_staged_job.mcp_call(session, "list_toolsets", {"verbose": True})
        project = ue_staged_job.project_call(session, "drive_sample")
        self.assertEqual(direct, {"content": [], "isError": False})
        self.assertEqual(project, "no PIE world")
        direct_body, project_body = [item["body"] for item in self.server.requests]
        self.assertEqual(direct_body["params"],
                         {"name": "list_toolsets", "arguments": {"verbose": True}})
        self.assertEqual(project_body["params"], {
            "name": "call_tool",
            "arguments": {
                "toolset_name": "cloud_drive_tools.DrivingLabTools",
                "tool_name": "drive_sample", "arguments": {},
            },
        })
        self.assertTrue(all(item["body"]["id"] == 2 for item in self.server.requests))
        self.assertTrue(all(item["headers"]["Mcp-Session-Id"] == "existing-session"
                            for item in self.server.requests))

    def test_http_error_response(self):
        self.server.responder = lambda handler, body: {"status": 500, "payload": b"failure"}
        with self.assertRaisesRegex(RuntimeError, "Invalid local MCP response"):
            self.request()

    def test_rpc_error_response(self):
        self.server.responder = lambda handler, body: {"payload": {
            "jsonrpc": "2.0", "id": body["id"],
            "error": {"code": -32601, "message": "Method not found"},
        }}
        with self.assertRaisesRegex(RuntimeError, "MCP request failed"):
            self.request()

    def test_wrong_response_id(self):
        self.server.responder = lambda handler, body: {"payload": {
            "jsonrpc": "2.0", "id": body["id"] + 1, "result": {},
        }}
        with self.assertRaisesRegex(RuntimeError, "MCP request failed"):
            self.request()

    def test_oversized_response(self):
        self.server.responder = lambda handler, body: {
            "payload": b" " * ((8 << 20) + 1),
            "headers": {"Content-Type": "application/json"},
        }
        with self.assertRaisesRegex(RuntimeError, "Invalid local MCP response"):
            self.request()

    def test_tool_error(self):
        self.server.responder = lambda handler, body: {"payload": {
            "jsonrpc": "2.0", "id": body["id"],
            "result": {"isError": True, "content": [{"type": "text", "text": "failed"}]},
        }}
        session = {"version": "2025-11-25", "id": None}
        with self.assertRaisesRegex(RuntimeError, "MCP tool returned an error"):
            ue_staged_job.mcp_call(session, "call_tool")

    def test_unexpected_project_response(self):
        self.server.responder = lambda handler, body: {"payload": {
            "jsonrpc": "2.0", "id": body["id"],
            "result": {"content": [{"type": "image", "data": "not-text"}]},
        }}
        session = {"version": "2025-11-25", "id": None}
        with self.assertRaisesRegex(RuntimeError, "Unexpected project tool response"):
            ue_staged_job.project_call(session, "drive_sample")


if __name__ == "__main__":
    unittest.main(verbosity=2)
