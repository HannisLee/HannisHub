"""仅使用临时库和临时目录验证 Jasna 单文件票据及断点下载。"""

import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from core import auth, database
from server import file_manager, jasna_links, jasna_manager


class JasnaLinksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.library = root / "jasna" / "file"
        self.source = self.library / ("a" * 32) / "测试 #1.MP4"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"0123456789")
        for mock in (
            patch.dict("os.environ", {"HANNISHUB_DB_PATH": str(root / "test.db")}),
            patch.object(file_manager, "JASNA_UPLOAD_ROOT", self.library),
            patch.object(auth, "_user_map", return_value={"lihan": {}, "guest": {}}),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        app = FastAPI()
        app.add_middleware(auth.AuthMiddleware)
        app.add_middleware(SessionMiddleware, secret_key="test")
        app.include_router(jasna_links.router)
        self.client = TestClient(app)
        self.endpoint = "/api/jasna/download-links"
        self.origin = {"Origin": "http://testserver"}

    def issue(self, owner="lihan", **payload):
        with patch.object(auth, "current_username", return_value=owner):
            return self.client.post(self.endpoint, json=payload, headers=self.origin)

    def test_scope_and_auth(self):
        response = self.client.post(self.endpoint, headers=self.origin, json={"path": str(self.source)})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.issue("guest", path=str(self.source)).status_code, 403)
        self.assertEqual(self.issue(path=str(self.source), task_id="other").status_code, 400)
        self.assertEqual(self.issue(task_id="missing").status_code, 404)
        link = self.library / "link.mp4"
        link.symlink_to(self.source)
        partial = self.source.with_name(".upload")
        partial.write_bytes(b"partial")
        temp = self.source.with_name("input_0123456789ab.mp4")
        temp.write_bytes(b"input")
        for path in (link, partial, temp, self.library / ".." / ".." / "test.db", self.library):
            self.assertEqual(self.issue(path=str(path)).status_code, 404)

    def test_raw_ranges_expiry_and_signature(self):
        response = self.issue(path=str(self.source))
        self.assertEqual(response.status_code, 200)
        url = response.json()["path"]
        self.assertTrue(url.endswith(".mp4"))
        self.assertNotIn("测试", url)
        head = self.client.head(url)
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.headers["content-length"], "10")
        self.assertEqual(head.headers["accept-ranges"], "bytes")
        self.assertIn("%23", head.headers["content-disposition"])
        for part, content in (("0-4", b"01234"), ("5-", b"56789"), ("-2", b"89")):
            r = self.client.get(url, headers={"Range": "bytes=" + part, "If-Range": head.headers["etag"]})
            self.assertEqual(r.status_code, 206)
            self.assertEqual(r.content, content)
        self.assertEqual(self.client.get(url, headers={"Range": "bytes=12-"}).status_code, 416)
        self.assertEqual(self.client.get(url.replace(".mp4", ".avi")).status_code, 404)
        self.assertEqual(self.client.get(url.replace(url.split("/")[-2], "A" * 43)).status_code, 404)
        with patch.object(jasna_links.time, "time", return_value=response.json()["expires_at"]):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.source.unlink()
        self.source.write_bytes(b"replacement")
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_output_and_access_log(self):
        result = self.library.parent / "outside.mp4"
        result.write_bytes(b"output")
        with database.connect() as conn:
            conn.execute("INSERT INTO jasna_results(owner,id,created,summary,path,signature) VALUES(?,?,?,?,?,?)",
                         ("lihan", "done", 0, "{}", str(result), json.dumps(jasna_manager._output_signature(result))))
        self.assertEqual(self.issue(path=str(result)).status_code, 404)
        url = self.issue(task_id="done").json()["path"]
        self.assertEqual(self.client.get(url).content, b"output")
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 1, "%s %s %s", ("ip", "GET", url), None)
        logging.getLogger("uvicorn.access").filter(record)
        self.assertNotIn(url, record.getMessage())
        jasna_manager.delete_task("done", "lihan")
        self.assertEqual(self.client.get(url).status_code, 404)
