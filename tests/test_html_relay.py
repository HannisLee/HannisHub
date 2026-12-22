"""HTML 中转：密钥上传、公开访问沙箱与覆盖测试（临时库与内存配置，不读写线上 data/ 与 settings.json）。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as hub_app
from server import html_relay


class HtmlRelayTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        store: dict = {}
        for patcher in (
            patch.dict("os.environ", {"HANNISHUB_DB_PATH": str(Path(self._dir.name) / "test.db")}),
            patch.object(html_relay, "get_settings_section", side_effect=lambda name: dict(store.get(name) or {})),
            patch.object(html_relay, "update_settings_section", side_effect=lambda name, value: store.__setitem__(name, dict(value))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.key = html_relay._ensure_key()["api_key"]
        self.client = TestClient(hub_app.app, base_url="http://testserver")

    def publish(self, body: bytes, key: str | None = None, query: str = ""):
        return self.client.post(
            f"/api/html-relay/publish{query}", content=body,
            headers={"Authorization": f"Bearer {key or self.key}", "Content-Type": "text/html"},
        )

    def test_publish_view_overwrite(self):
        resp = self.publish("<html><title>实验 报告</title><script>1</script>你好</html>".encode())
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["title"], "实验 报告")
        self.assertTrue(data["url"].startswith("http://testserver/p/"))

        page = self.client.get(f"/p/{data['id']}", headers={"Accept": "text/html"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("你好", page.text)
        csp = page.headers["content-security-policy"]
        self.assertIn("sandbox", csp)
        self.assertNotIn("allow-same-origin", csp)

        again = self.publish(b"<p>v2</p>", query=f"?id={data['id']}&title=new")
        self.assertEqual(again.json()["id"], data["id"])
        self.assertIn("v2", self.client.get(f"/p/{data['id']}").text)
        self.assertEqual(self.publish(b"<p>x</p>", query="?id=missing123").status_code, 404)

    def test_rejects_bad_key_and_anonymous_admin(self):
        self.assertEqual(self.publish(b"<p>x</p>", key="hrelay_wrong").status_code, 401)
        self.assertEqual(self.client.post("/api/html-relay/publish", content=b"x").status_code, 401)
        self.assertEqual(self.client.get("/api/html-relay").status_code, 401)
        self.assertEqual(self.client.get("/p/doesnotexist").status_code, 404)
        self.assertEqual(self.publish(b"   ").status_code, 400)


if __name__ == "__main__":
    unittest.main()
