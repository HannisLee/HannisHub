"""仅使用临时库和临时目录验证 Jasna 单文件票据及断点下载。"""

import json
from types import SimpleNamespace
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, unquote

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from core import auth, database
from server import file_manager, jasna_client, jasna_links, jasna_manager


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

    def test_check_uploads(self):
        (self.source.parent / ".upload").write_bytes(b"partial")
        (self.library / "根目录.mp4").write_bytes(b"abc")
        (self.library / "cache").mkdir()
        (self.library / "cache" / "中间.mp4").write_bytes(b"abc")
        (self.source.parent / "a_b.mp4").write_bytes(b"abc")
        cases = [("测试 #1.MP4", 10, True), ("测试 #1.MP4", 11, False), ("别的.MP4", 10, False),
                 ("根目录.mp4", 3, True), ("中间.mp4", 3, False), (".upload", 7, False), ("a\\b.mp4", 3, True)]
        body = {"files": [{"name": name, "size": size} for name, size, _ in cases]}
        for owner, status in (("guest", 403), ("lihan", 200)):
            with patch.object(auth, "current_username", return_value=owner):
                response = self.client.post("/api/jasna/uploads/check", json=body, headers=self.origin)
            self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()["duplicates"], [expected for *_, expected in cases])

    def delete(self, *paths, owner="lihan", tasks=()):
        with patch.object(auth, "current_username", return_value=owner), \
                patch.object(jasna_client, "task_request", return_value={"tasks": list(tasks)}):
            return self.client.post("/api/jasna/files/delete", json={"paths": [str(p) for p in paths]},
                                    headers=self.origin).status_code

    def test_delete_files(self):
        result = self.source.with_name("测试 #1_out.MP4")
        result.write_bytes(b"result")
        outside = self.library.parent.parent / "outside.mp4"
        outside.write_bytes(b"keep")
        link = self.library / "link.mp4"
        link.symlink_to(outside)
        self.assertEqual(self.delete(self.source, owner="guest"), 403)
        # 整批校验：混入任一非法路径时，合法文件也不删除
        for bad in (outside, link, self.library / ".." / ".." / "outside.mp4", self.source.parent, self.library):
            self.assertEqual(self.delete(self.source, bad), 400)
        for task in ({"input": str(self.source)}, {"input": "/x", "output": str(result)},
                     {"input": str(self.library)}):
            self.assertEqual(self.delete(self.source, result, tasks=[{"status": "running", **task}]), 409)
        with database.transaction() as conn:
            conn.execute("INSERT INTO jasna_queue(owner,input,profile,config) VALUES('lihan',?,'','{}')",
                         (str(self.source),))
        self.assertEqual(self.delete(self.source), 409)
        self.assertTrue(self.source.exists() and result.exists() and outside.exists())
        with database.transaction() as conn:
            conn.execute("DELETE FROM jasna_queue")
        self.assertEqual(self.delete(result, tasks=[{"status": "completed", "input": str(self.source)}]), 200)
        self.assertTrue(self.source.exists())
        self.assertEqual(self.delete(self.source), 200)
        self.assertFalse(self.source.parent.exists())
        self.assertTrue(self.library.is_dir() and outside.exists())

    def test_upload_size_limit(self):
        def check(size):
            return file_manager._upload_parameters(
                {"file_path": "4K.mp4", "size": size, "chunk_size": 8 * 1024**2}, "lihan", file_manager.JASNA_MAX_BYTES)
        self.assertEqual(check(25 * 1024**3)[1], 25 * 1024**3)
        with self.assertRaises(HTTPException) as err:
            check(25 * 1024**3 + 1)
        self.assertEqual(err.exception.status_code, 413)
        self.assertIn("25 GB", err.exception.detail)

    def test_copy_counts(self):
        def counts(owner="lihan"):
            with patch.object(auth, "current_username", return_value=owner):
                return self.client.get("/api/jasna/copies")
        self.assertEqual(self.client.get("/api/jasna/copies").status_code, 401)
        self.assertEqual(counts("guest").status_code, 403)
        self.assertEqual(counts().json(), {"copies": {}})
        for expected in (1, 2):
            self.assertEqual(self.issue(path=str(self.source)).status_code, 200)
            self.assertEqual(counts().json(), {"copies": {str(self.source): expected}})
        self.source.write_bytes(b"replaced file")
        self.assertEqual(counts().json(), {"copies": {}})
        self.issue(path=str(self.source))
        self.assertEqual(counts().json(), {"copies": {str(self.source): 1}})
        self.source.unlink()
        self.assertEqual(counts().json(), {"copies": {}})

    def test_raw_ranges_permanent_and_signature(self):
        response = self.issue(path=str(self.source))
        self.assertEqual(response.status_code, 200)
        url = response.json()["path"]
        self.assertEqual(url.rsplit("/", 1)[1], quote(self.source.name, safe=""))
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
        self.assertEqual(self.client.get(url.replace(".MP4", ".avi")).status_code, 404)
        self.assertEqual(self.client.get(url.replace(url.split("/")[-2], "A" * 43)).status_code, 404)
        self.assertIsNone(response.json()["expires_at"])
        with patch.object(jasna_links.time, "time", return_value=4102444800):
            self.issue(path=str(self.source))
            self.assertEqual(self.client.get(url).content, b"0123456789")
        self.source.unlink()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.source.write_bytes(b"replacement")
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_migrate_active_ticket_and_issue_from_old_hub(self):
        # 用旧版表验证原网址续传，在迁移前已过期的票据不能重新生效。
        active, expired, later = ("a" * 43, "b" * 43, "c" * 43)
        def insert(conn, token, delta):
            conn.execute(
                "INSERT INTO jasna_links VALUES(?,?,?,?,?,unixepoch()+?)",
                (jasna_links._digest(token), "lihan", None, str(self.source),
                 json.dumps(jasna_manager._output_signature(self.source)), delta),
            )

        with patch.object(database, "_MIGRATIONS", database._MIGRATIONS[:17]):
            with database.connect() as conn:
                insert(conn, active, 3600)
                insert(conn, expired, -3600)
        database._initialized_path = None
        with database.connect() as conn:
            insert(conn, later, 86400)
        with patch.object(jasna_links.time, "time", return_value=4102444800):
            for token in (active, later):
                url = jasna_links.DIRECT + token + "/jasna.mp4"
                result = self.client.get(url, headers={"Range": "bytes=5-"})
                self.assertEqual(result.status_code, 206)
                self.assertEqual(result.content, b"56789")
            self.assertEqual(self.client.get(jasna_links.DIRECT + expired + "/jasna.mp4").status_code, 404)

    def test_original_name_and_legacy_resume(self):
        source = self.source.rename(self.source.with_name("日文 あ #1 + 100% & ?%.MP4"))
        url = self.issue(path=str(source)).json()["path"]
        prefix, name = url.rsplit("/", 1)
        self.assertEqual(unquote(name), source.name)
        self.assertNotIn("?", name)
        self.assertNotIn("#", name)
        head = self.client.head(url)
        self.assertEqual(head.status_code, 200)
        self.assertIn(name, head.headers["content-disposition"])
        legacy = prefix + "/jasna.mp4"
        self.assertEqual(self.client.head(legacy).headers["etag"], head.headers["etag"])
        resumed = self.client.get(legacy, headers={"Range": "bytes=5-", "If-Range": head.headers["etag"]})
        self.assertEqual(resumed.status_code, 206)
        self.assertEqual(resumed.content, b"56789")
        self.assertEqual(self.client.get(prefix + "/another.mp4").status_code, 404)

    def test_lan_only_link(self):
        host = "192.168.3.191"
        with patch.object(jasna_links.socket, "socket") as socket:
            socket.return_value.__enter__.return_value.getsockname.return_value = (host, 43210)
            origin = jasna_links._lan_origin(SimpleNamespace(scope={"server": ("127.0.0.1", 18090)}))
        self.assertEqual(origin, "http://192.168.3.191:18090")
        with patch.object(jasna_links, "_lan_origin", return_value=origin):
            link = self.issue(path=str(self.source), lan=True).json()
        self.assertEqual(link["lan_origin"], origin)
        url = origin + link["path"]
        local = TestClient(self.client.app, client=("192.168.3.42", 51000))
        remote = TestClient(self.client.app, client=("203.0.113.1", 51001))
        head = local.head(url)
        self.assertEqual(head.status_code, 200)
        resumed = local.get(url, headers={"Range": "bytes=5-", "If-Range": head.headers["etag"]})
        self.assertEqual(resumed.status_code, 206)
        self.assertEqual(resumed.content, b"56789")
        self.assertEqual(remote.get(url).status_code, 404)
        self.assertEqual(local.get(url, headers={"Host":"external.invalid"}).status_code, 404)
        self.assertEqual(remote.get(url.replace("lan.", "")).status_code, 404)

    def test_output_and_access_log(self):
        result = self.library.parent / "测试 #1_out_2.mp4"
        result.write_bytes(b"output")
        with database.connect() as conn:
            conn.execute("INSERT INTO jasna_results(owner,id,created,summary,path,signature) VALUES(?,?,?,?,?,?)",
                         ("lihan", "done", 0, "{}", str(result), json.dumps(jasna_manager._output_signature(result))))
        self.assertEqual(self.issue(path=str(result)).status_code, 404)
        url = self.issue(task_id="done").json()["path"]
        self.assertEqual(unquote(url.rsplit("/", 1)[1]), result.name)
        self.assertEqual(self.client.get(url).content, b"output")
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 1, "%s %s %s", ("ip", "GET", url), None)
        logging.getLogger("uvicorn.access").filter(record)
        self.assertNotIn(url, record.getMessage())
        jasna_manager.delete_task("done", "lihan")
        self.assertEqual(self.client.get(url).status_code, 404)
