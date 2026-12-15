"""T3 Code 反向代理单元测试：HTML/CSS 重写、路径安全校验与重定向改写。"""

import unittest

import httpx
from fastapi import HTTPException

from server import t3code_proxy


class _DummyConnection:
    def __init__(self, path: str, query: bytes = b""):
        self.scope = {"path": path, "query_string": query}


class T3CodeProxyTest(unittest.TestCase):
    def test_rewrite_html_prefixes_root_assets_and_injects_shim(self):
        html = (
            '<!doctype html><html><head>'
            '<link rel="icon" href="/favicon.ico" />'
            '<script type="module" src="/assets/index-abc.js"></script>'
            '<script src="https://example.com/a.js"></script>'
            '<a href="//cdn.example.com/b">x</a>'
            '</head><body><img src="/apple-touch-icon.png" /></body></html>'
        )
        out = t3code_proxy._rewrite_html(html)
        self.assertIn('data-hannishub-t3code-shim="1"', out)
        self.assertIn('href="/t3code/proxy/favicon.ico"', out)
        self.assertIn('src="/t3code/proxy/assets/index-abc.js"', out)
        self.assertIn('src="/t3code/proxy/apple-touch-icon.png"', out)
        self.assertIn('src="https://example.com/a.js"', out)
        self.assertIn('href="//cdn.example.com/b"', out)
        # shim 必须在所有 module script 之前插入
        self.assertLess(out.index('data-hannishub-t3code-shim="1"'), out.index('index-abc.js'))

    def test_rewrite_css_prefixes_root_urls(self):
        css = 'body{background:url(/assets/bg.png);src:url("/assets/font.woff2");x:url(https://a/b.png)}'
        out = t3code_proxy._rewrite_css(css)
        self.assertIn("url(/t3code/proxy/assets/bg.png)", out)
        self.assertIn('url("/t3code/proxy/assets/font.woff2")', out)
        self.assertIn("url(https://a/b.png)", out)

    def test_upstream_url_rejects_traversal(self):
        self.assertEqual(
            t3code_proxy._upstream_url(_DummyConnection("/t3code/proxy/api/projects", b"a=1"), "http"),
            f"http://127.0.0.1:{t3code_proxy.DEFAULT_PORT}/api/projects?a=1",
        )
        self.assertEqual(
            t3code_proxy._upstream_url(_DummyConnection("/t3code/proxy/"), "http"),
            f"http://127.0.0.1:{t3code_proxy.DEFAULT_PORT}/",
        )
        with self.assertRaises(HTTPException):
            t3code_proxy._upstream_url(_DummyConnection("/t3code/proxy/../etc/passwd"), "http")
        with self.assertRaises(HTTPException):
            t3code_proxy._upstream_url(_DummyConnection("/other/path"), "http")

    def test_response_headers_allow_sameorigin_iframe_and_rewrite_redirect(self):
        upstream = httpx.Response(
            302,
            headers={
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "frame-ancestors 'none'",
                "Location": "/threads/123?tab=diff",
                "Content-Type": "text/html",
            },
        )
        headers = t3code_proxy._build_response_headers(
            upstream,
            "http://127.0.0.1:3773/",
            include_content_encoding=False,
        )
        self.assertEqual(headers["x-frame-options"], "SAMEORIGIN")
        self.assertEqual(headers["content-security-policy"], "frame-ancestors 'self'")
        self.assertEqual(headers["location"], "/t3code/proxy/threads/123?tab=diff")

    def test_remote_target_rewrite_and_upstream_url(self):
        target = t3code_proxy.ProxyTarget(key="remote:71", port=13771, prefix_no_slash="/t3code/remote/71")
        self.assertEqual(
            t3code_proxy._upstream_url(_DummyConnection("/t3code/remote/71/api/projects"), "http", target),
            "http://127.0.0.1:13771/api/projects",
        )
        html = '<head><script type="module" src="/assets/app.js"></script></head>'
        out = t3code_proxy._rewrite_html(html, target.prefix_no_slash)
        self.assertIn('const P = "/t3code/remote/71";', out)
        self.assertIn('src="/t3code/remote/71/assets/app.js"', out)


if __name__ == "__main__":
    unittest.main()
