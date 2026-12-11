"""One-time loopback handoff for a live Colab Drive mount."""
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import socket
import threading


IO_IDLE_SECONDS = 3.0


class _LoopbackServer(ThreadingHTTPServer):
    """Accept a Chrome preconnect without assigning it the server's control thread."""
    daemon_threads = True
    block_on_close = False

    def __init__(self, handler):
        self._clients = set()
        self._clients_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), handler)

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(IO_IDLE_SECONDS)
        with self._clients_lock:
            self._clients.add(client)
        return client, address

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self._clients_lock:
                self._clients.discard(request)

    def disconnect_clients(self):
        # Accept has already stopped. Wake even a speculative socket that sent no HTTP.
        with self._clients_lock:
            clients = tuple(self._clients)
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # It finished while the snapshot was being drained.


class DrivePage:
    def __init__(self, directory):
        self.url_file = directory / "drive-authorization.url"
        self.done = directory / "drive-authorization.done"
        self.page_file = directory / "drive-local.url"
        self.token = secrets.token_urlsafe(24)

    def __enter__(self):
        page = self
        self._lifecycle = threading.Lock()
        self._closed = False

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, content):
                data = content.encode()
                self.send_response(status)
                for k, v in {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
                             "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY",
                             "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'",
                             "Content-Length": str(len(data))}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def allowed(self):
                return self.headers.get("Host") == page.host and self.path == "/" + page.token

            def do_GET(self):
                if not self.allowed():
                    return self.reply(404, "")
                if not page.url_file.exists():
                    return self.reply(200, '<meta http-equiv="refresh" content="2">正在等待 Google 授权页…')
                link = html.escape(page.url_file.read_text().strip(), quote=True)
                self.reply(200, '<meta charset="utf-8"><title>授权 Colab 读取 Drive</title>'
                           '<h2>授权本次 Colab 实例</h2><p>用本次任务指定的 Google 账号打开 Google 授权页并同意。'
                           '后台检测到官方授权回执后会自动继续挂载，无需再点其他按钮。</p>'
                           f'<p><a target="_blank" rel="noreferrer" href="{link}">① 打开 Google 授权页</a></p>'
                           '<p>Google 页面完成后可以关闭此页。实际挂载结果由云端独立核验。</p>')

            def do_POST(self):
                if not self.allowed() or self.headers.get("Origin") != "http://" + page.host:
                    return self.reply(403, "")
                if not page.url_file.is_file():
                    return self.reply(409, "授权请求尚未就绪")
                with page._lifecycle:
                    if page._closed:
                        return  # Context closed; a queued POST must not signal a later mount.
                    page.done.touch(mode=0o600)
                self.reply(200, "已通知后台继续。实际挂载结果由云端核验，可以关闭此页。")

        self.server = _LoopbackServer(Handler)
        self.host = "127.0.0.1:" + str(self.server.server_port)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.page_file.write_text("http://" + self.host + "/" + self.token)
        return self

    def __exit__(self, *_):
        with self._lifecycle:
            self._closed = True
        try:
            self.server.shutdown()
        finally:
            try:
                self.server.server_close()
                self.server.disconnect_clients()
                self.thread.join(timeout=1.0)
            finally:
                self.page_file.unlink(missing_ok=True)
