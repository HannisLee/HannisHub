"""Grafana 集群 GPU 监控反向代理单元测试。"""

import unittest

import httpx
from fastapi import HTTPException

from server import grafana_proxy


class _DummyConnection:
    def __init__(self, path: str, query: bytes = b""):
        self.scope = {"path": path, "query_string": query}


class GrafanaProxyTest(unittest.TestCase):
    def test_rewrite_html_updates_base_suburl_crossorigin_and_shim(self):
        html = (
            '<!DOCTYPE html><html><head>'
            '<base href="/" />'
            '<link rel="stylesheet" href="public/build/grafana.dark.css" />'
            '<link rel="icon" href="/favicon.ico" />'
            '<script>window.grafanaBootData = { settings: {"appSubUrl":"","appUrl":"http://localhost:3000/"} };</script>'
            '<script nonce="" src="public/build/runtime.js" type="module" crossorigin="anonymous"></script>'
            '</head><body></body></html>'
        )
        out = grafana_proxy._rewrite_html(html)
        self.assertIn('data-hannishub-grafana-shim="1"', out)
        self.assertIn('<base href="/gpu-monitor/proxy/" />', out)
        self.assertIn('"appSubUrl":"/gpu-monitor/proxy"', out)
        self.assertIn('href="/gpu-monitor/proxy/favicon.ico"', out)
        self.assertNotIn('crossorigin="anonymous"', out)
        self.assertLess(out.index('data-hannishub-grafana-shim="1"'), out.index('grafanaBootData'))

    def test_rewrite_css_prefixes_root_urls(self):
        css = 'body{background:url(/public/img/bg.png);src:url("/public/fonts/a.woff2");x:url(https://a/b.png)}'
        out = grafana_proxy._rewrite_css(css)
        self.assertIn("url(/gpu-monitor/proxy/public/img/bg.png)", out)
        self.assertIn('url("/gpu-monitor/proxy/public/fonts/a.woff2")', out)
        self.assertIn("url(https://a/b.png)", out)

    def test_upstream_url_http_ws_and_traversal(self):
        http_url, origin = grafana_proxy._upstream_url(
            _DummyConnection("/gpu-monitor/proxy/d/QGG3e8J4k/gpu-monitor", b"orgId=1&refresh=5s"),
            websocket=False,
        )
        self.assertEqual(http_url, f"{grafana_proxy.DEFAULT_UPSTREAM_BASE}/d/QGG3e8J4k/gpu-monitor?orgId=1&refresh=5s")
        self.assertEqual(origin, grafana_proxy.DEFAULT_UPSTREAM_BASE)

        ws_url, _ = grafana_proxy._upstream_url(
            _DummyConnection("/gpu-monitor/proxy/api/live/ws"),
            websocket=True,
        )
        self.assertTrue(ws_url.startswith("ws://"))
        self.assertTrue(ws_url.endswith("/api/live/ws"))

        with self.assertRaises(HTTPException):
            grafana_proxy._upstream_url(_DummyConnection("/gpu-monitor/proxy/../etc/passwd"))
        with self.assertRaises(HTTPException):
            grafana_proxy._upstream_url(_DummyConnection("/other/path"))

    def test_response_headers_allow_sameorigin_iframe_and_strip_cookie(self):
        upstream = httpx.Response(
            302,
            headers={
                "X-Frame-Options": "deny",
                "Content-Security-Policy": "frame-ancestors 'none'",
                "Set-Cookie": "grafana_session=abc; Path=/",
                "Location": "http://localhost:3000/d/QGG3e8J4k/gpu-monitor?orgId=1",
                "Content-Type": "text/html",
            },
        )
        headers = grafana_proxy._build_response_headers(
            upstream,
            f"{grafana_proxy.DEFAULT_UPSTREAM_BASE}/",
            include_content_encoding=False,
        )
        self.assertEqual(headers["x-frame-options"], "SAMEORIGIN")
        self.assertEqual(headers["content-security-policy"], "frame-ancestors 'self'")
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(headers["location"], "/gpu-monitor/proxy/d/QGG3e8J4k/gpu-monitor?orgId=1")


if __name__ == "__main__":
    unittest.main()
