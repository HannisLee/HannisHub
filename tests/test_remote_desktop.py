"""远程桌面（Webtop / Selkies）反向代理单元测试。"""

import asyncio
import http.server
import socketserver
import threading
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from core.auth import _regular_user_allowed, _terminal_user_allowed
from server import remote_desktop


class _DummyConnection:
    def __init__(self, path: str, query: bytes = b""):
        self.scope = {"path": path, "query_string": query}


class _MockWebtopHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path == "/":
            body = b"<!doctype html><title>Selkies</title>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/redirect-local":
            self.send_response(302)
            self.send_header("Location", "/sub/page?a=1")
            self.end_headers()
        elif self.path == "/redirect-evil":
            self.send_response(302)
            self.send_header("Location", "https://example.com/phish")
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class RemoteDesktopProxyTest(unittest.TestCase):
    def test_upstream_url_strip_and_keep_prefix(self):
        with patch.object(remote_desktop, "get_settings_section", return_value={"backend_port": 18084}):
            self.assertEqual(
                remote_desktop._upstream(_DummyConnection("/desktop/session/"), "http"),
                "http://127.0.0.1:18084/",
            )
            self.assertEqual(
                remote_desktop._upstream(_DummyConnection("/desktop/session/api/websockets", b"x=1"), "ws"),
                "ws://127.0.0.1:18084/api/websockets?x=1",
            )

        with patch.object(
            remote_desktop,
            "get_settings_section",
            return_value={"backend_port": 18084, "strip_prefix": False},
        ):
            self.assertEqual(
                remote_desktop._upstream(_DummyConnection("/desktop/session/assets/main.js"), "http"),
                "http://127.0.0.1:18084/desktop/session/assets/main.js",
            )

    def test_upstream_rejects_traversal_and_invalid_port(self):
        with patch.object(remote_desktop, "get_settings_section", return_value={"backend_port": 18084}):
            with self.assertRaises(HTTPException):
                remote_desktop._upstream(_DummyConnection("/desktop/session/../secret"), "http")
            with self.assertRaises(HTTPException):
                remote_desktop._upstream(_DummyConnection("/desktop/session/a\\b"), "http")
            with self.assertRaises(HTTPException):
                remote_desktop._upstream(_DummyConnection("/other/path"), "http")

        with patch.object(remote_desktop, "get_settings_section", return_value={"backend_port": 99999}):
            with self.assertRaises(HTTPException) as ctx:
                remote_desktop._upstream(_DummyConnection("/desktop/session/"), "http")
            self.assertEqual(ctx.exception.status_code, 503)

    def test_non_admin_roles_cannot_access_desktop(self):
        for path in ("/desktop", "/desktop/", "/desktop/session/", "/desktop/session/api/websockets"):
            self.assertFalse(_regular_user_allowed(path, "GET"))
            self.assertFalse(_terminal_user_allowed(path, "GET"))

    def test_http_proxy_get_post_and_redirects(self):
        httpd = socketserver.TCPServer(("127.0.0.1", 0), _MockWebtopHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            test_app = FastAPI()

            @test_app.get(remote_desktop.PREFIX_NO_SLASH)
            async def _redir(request: Request):
                return remote_desktop.redirect_to_slash(request)

            @test_app.api_route(
                remote_desktop.PREFIX + "{path:path}",
                methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            )
            async def _proxy(request: Request):
                return await remote_desktop.resource(request)

            with patch.object(remote_desktop, "get_settings_section", return_value={"backend_port": port}):
                client = TestClient(test_app)

                # 无尾斜杠重定向
                r0 = client.get("/desktop/session", follow_redirects=False)
                self.assertEqual(r0.status_code, 307)
                self.assertEqual(r0.headers["location"], "/desktop/session/")

                # 首页转发与响应头加固
                r1 = client.get("/desktop/session/")
                self.assertEqual(r1.status_code, 200)
                self.assertIn("Selkies", r1.text)
                self.assertEqual(r1.headers["x-frame-options"], "SAMEORIGIN")
                self.assertEqual(r1.headers["cache-control"], "no-store")
                self.assertEqual(r1.headers["x-content-type-options"], "nosniff")

                # POST 上传透传
                r2 = client.post("/desktop/session/api/upload", content=b"hello-desktop")
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.content, b"hello-desktop")

                # 同域重定向改写前缀
                r3 = client.get("/desktop/session/redirect-local", follow_redirects=False)
                self.assertEqual(r3.status_code, 302)
                self.assertEqual(r3.headers["location"], "/desktop/session/sub/page?a=1")

                # 跨站重定向拒绝
                r4 = client.get("/desktop/session/redirect-evil", follow_redirects=False)
                self.assertEqual(r4.status_code, 502)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
