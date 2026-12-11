#!/usr/bin/env python3
"""Expose the restricted jobs API over stdio and loopback Streamable HTTP."""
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
import argparse
import hmac
import os
from pathlib import Path
import json
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
VERSION = (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
EXPOSED = {"capabilities", "doctor", "balance", "estimate", "plan", "job_submit",
           "job_status", "job_logs", "job_cancel", "job_result"}
MAX_FRAME = 1024 * 1024


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def backend():
    # Lazy import keeps protocol diagnostics available for incomplete installations.
    try:
        import job_service
    except ImportError:
        raise RpcError(-32603, "Job service unavailable") from None
    return job_service


def catalog():
    try:
        return [tool for tool in backend().tools_list() if tool["name"] in EXPOSED]
    except Exception:
        raise RpcError(-32603, "Job catalog unavailable") from None


def call_tool(params, zero_cu=False):
    if "task" in params:
        raise RpcError(-32602, "Task-augmented requests are unsupported")
    name = params.get("name")
    values = params.get("arguments", {})
    if not isinstance(values, dict):
        raise RpcError(-32602, "Expected an arguments object")
    if not isinstance(name, str) or name not in {item["name"] for item in catalog()}:
        raise RpcError(-32602, "Unknown tool")
    try:
        result = backend().call(name, values)
        if zero_cu and name == "estimate" and result.get("ok"):
            result["authorized_cu"] = 0
        archived = name == "job_result" and "artifact" in values and result.get("ok")
        receipt = {k: v for k, v in result.items() if k != "data_base64"} if archived else result
        content = [{"type": "text", "text": json.dumps(receipt, ensure_ascii=True, allow_nan=False)}]
        if name == "job_result" and result.get("ok"):
            preview = result
            if "preview" not in values and result.get("operation") == "inspect" and result.get("offset") == 0:
                preview = backend().call(name, {"job_id": values["job_id"], "preview": "png"})
                if preview.get("ok"):
                    content.append({"type": "text", "text": json.dumps(preview, ensure_ascii=True)})
            if preview.get("mime_type") == "image/png":
                content.append({"type": "image", "mimeType": "image/png", "data": preview["data_base64"]})
    except Exception:
        # Never echo paths, subprocess diagnostics or secret-bearing exceptions.
        return {"content": [{"type": "text", "text": "Job service rejected the call"}], "isError": True}
    return {"content": content, "isError": result.get("ok") is False}


class Session:
    def __init__(self, zero_cu=False, audit_tool=None):
        self.audit_tool = audit_tool
        self.zero_cu = zero_cu
        self.phase = "new"
        self.version = None
        self.lock = threading.Lock()
        self.last_seen = time.monotonic()

    def dispatch(self, method, params, notification):
        if notification:
            if method == "notifications/initialized" and self.phase == "negotiated":
                self.phase = "ready"
            return
        if method == "ping":
            return {}
        if method == "initialize":
            if self.phase != "new":
                raise RpcError(-32600, "Session already initialized")
            version = params.get("protocolVersion")
            info = params.get("clientInfo")
            if (not isinstance(version, str) or not isinstance(params.get("capabilities"), dict)
                    or not isinstance(info, dict) or not isinstance(info.get("name"), str)
                    or not isinstance(info.get("version"), str)):
                raise RpcError(-32602, "Expected protocolVersion, capabilities and clientInfo")
            self.phase = "negotiated"
            self.version = version if version in PROTOCOLS else PROTOCOLS[0]
            return {"protocolVersion": self.version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ai-game-studio", "version": VERSION}}
        if method not in ("tools/list", "tools/call"):
            raise RpcError(-32601, "Method not found")
        if self.phase != "ready":
            raise RpcError(-32600, "Complete the initialize handshake first")
        if method == "tools/list":
            if "cursor" in params:
                raise RpcError(-32602, "Unknown cursor")
            return {"tools": catalog()}
        name = params.get("name")
        if self.audit_tool is None or not isinstance(name, str) or name not in EXPOSED:
            return self.invoke(params)
        started = time.monotonic()
        status = "error"
        try:
            result = self.invoke(params)
            if not result.get("isError", True):
                status = "ok"
            return result
        finally:
            self.audit_tool(name, status, time.monotonic() - started)

    def invoke(self, params):
        if self.zero_cu and params.get("name") == "job_submit":
            args = params.get("arguments")
            if not isinstance(args, dict) or args.get("operation") not in ("fixture", "inspect", "backup", "restore"):
                message = json.dumps({"ok": False, "error": "Tunnel session budget is 0 CU"})
                return {"content": [{"type": "text", "text": message}], "isError": True}
        return call_tool(params, zero_cu=self.zero_cu)


def reject_constant(value):
    raise ValueError("Non-JSON number: " + value)


def handle(line, session):
    request_id = None
    try:
        try:
            req = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
        except (ValueError, RecursionError):
            raise RpcError(-32700, "Parse error") from None
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
            raise RpcError(-32600, "Invalid request")
        notification = "id" not in req
        if not notification:
            if type(req["id"]) not in (int, str):
                raise RpcError(-32600, "Expected a string or integer request id")
            request_id = req["id"]
        params = req.get("params", {})
        if not isinstance(params, dict):
            if notification:
                return
            raise RpcError(-32602, "Expected object params")
        result = session.dispatch(req["method"], params, notification)
        if notification:
            return
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except RpcError as exc:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": exc.code, "message": str(exc)}}


class HTTPServer(ThreadingHTTPServer):
    """Authenticated JSON responses over MCP Streamable HTTP; SSE is optional."""

    def __init__(self, port, token=None, *, access=None):
        if (token is None) == (access is None):
            raise ValueError("Choose one authentication method")
        if token is not None and (len(token) < 32 or not token.isascii()):
            raise ValueError("Expected a strong private bearer token")
        self.access = access
        self.token = token
        self.sessions = {}
        self.guard = threading.Lock()
        self.slots = threading.BoundedSemaphore(24)
        super().__init__(("127.0.0.1", port), HTTPHandler)

    def live_session(self, key, now):
        # Callers hold guard throughout lookup and refresh/removal.
        session = self.sessions.get(key)
        if session and now - session.last_seen >= 3600 and not session.lock.locked():
            del self.sessions[key]
            return None
        return session

    def process_request(self, sock, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(sock)
            return
        sock.settimeout(8)
        try:
            super().process_request(sock, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, sock, address):
        try:
            super().process_request_thread(sock, address)
        finally:
            self.slots.release()


class HTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=None, session_id=None):
        data = b"" if body is None else json.dumps(body, allow_nan=False).encode()
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if session_id:
            self.send_header("Mcp-Session-Id", session_id)
        if status == 401:
            self.send_header("WWW-Authenticate", 'Bearer realm="studio"')
        if status == 405:
            self.send_header("Allow", "POST, DELETE")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def authorize(self):
        port = self.server.server_port
        authorities = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        for key in ("Host", "Origin", "Authorization", "Content-Length", "Content-Type",
                    "Mcp-Session-Id", "MCP-Protocol-Version", "Cf-Access-Jwt-Assertion"):
            if len(self.headers.get_all(key, [])) > 1:
                return 400
        self.principal = None
        if self.server.access is not None:
            access = self.server.access
            if host != access.host or (origin is not None and origin != "https://" + access.host):
                return 403
            status, self.principal = access.authenticate(self.headers.get("Cf-Access-Jwt-Assertion"))
            if status:
                return status
        else:
            if host not in authorities or (origin is not None and origin != "http://" + host):
                return 403
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth.encode("latin1"), ("Bearer " + self.server.token).encode()):
                return 401
        if self.path != "/mcp":
            return 404
        version = self.headers.get("MCP-Protocol-Version")
        if version is not None and version not in PROTOCOLS[:3]:
            return 400
        return 0

    def do_GET(self):
        self.reply(self.authorize() or 405)

    def do_DELETE(self):
        error = self.authorize()
        if error:
            return self.reply(error)
        with self.server.guard:
            sid = self.headers.get("Mcp-Session-Id")
            session = self.server.live_session((self.principal, sid), time.monotonic())
            if session and self.headers.get("MCP-Protocol-Version", session.version) != session.version:
                return self.reply(400)
            removed = self.server.sessions.pop((self.principal, sid), None)
        self.reply(200 if removed else (404 if sid else 400))

    def do_POST(self):
        error = self.authorize()
        if error:
            return self.reply(error)
        if self.headers.get_content_type() != "application/json":
            return self.reply(415)
        accepts = {part.split(";")[0].strip().lower() for part in
                   ",".join(self.headers.get_all("Accept", [])).split(",")}
        if not {"application/json", "text/event-stream"} <= accepts:
            return self.reply(406)
        size = self.headers.get("Content-Length", "")
        if self.headers.get_all("Transfer-Encoding") or not size.isascii() or not size.isdigit() or len(size) > 10:
            return self.reply(400)
        if int(size) > MAX_FRAME:
            return self.reply(413)
        data = self.rfile.read(int(size))
        if len(data) != int(size):
            return self.reply(400)
        sid = self.headers.get("Mcp-Session-Id")
        if sid is None:
            # Only a successful initialize may create a server-side session.
            access = self.server.access
            session = Session(zero_cu=access is not None, audit_tool=access.audit_tool if access else None)
            result = handle(data, session)
            if session.phase != "negotiated":
                return self.reply(400, result if result and "error" in result else None)
            if session.version not in PROTOCOLS[:3]:
                session.version = PROTOCOLS[0]
                result["result"]["protocolVersion"] = session.version
            with self.server.guard:
                now = time.monotonic()
                for key in list(self.server.sessions):
                    self.server.live_session(key, now)
                if len(self.server.sessions) >= 128:
                    return self.reply(503)
                sid = secrets.token_urlsafe(32)
                self.server.sessions[self.principal, sid] = session
            return self.reply(200, result, sid)
        with self.server.guard:
            session = self.server.live_session((self.principal, sid), time.monotonic())
            if session is None:
                return self.reply(404)
            if self.headers.get("MCP-Protocol-Version", session.version) != session.version:
                return self.reply(400)
            session.last_seen = time.monotonic()
        with session.lock:
            result = handle(data, session)
        self.reply(202 if result is None else 200, result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--zero-cu", action="store_true", help="Deny cloud submission on this stdio endpoint")
    options = parser.parse_args()
    os.environ.pop("CONTROL_PLANE_API_KEY", None)
    session = Session(zero_cu=options.zero_cu)
    while True:
        line = sys.stdin.buffer.readline(MAX_FRAME + 1)
        if not line:
            return
        if len(line) > MAX_FRAME:
            while line and not line.endswith(b"\n"):
                line = sys.stdin.buffer.readline(MAX_FRAME + 1)
            line = b""
        reply = handle(line, session)
        if reply is not None:
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
