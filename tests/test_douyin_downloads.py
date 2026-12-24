"""使用临时目录和模拟下载器验证抖音视频下载，不访问抖音。"""

import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from core import auth
from server import douyin_downloads
from tools.douyin import download
from tools.douyin.download import _video_candidates

LINK = "https://www.douyin.com/video/7708232933441588490"


class DouyinDownloadsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.executor.shutdown)
        for mock in (
            patch.dict("os.environ", {"HANNISHUB_DB_PATH": str(Path(tmp.name) / "test.db")}),
            patch.object(auth, "_user_map", return_value={"lihan": {}, "guest": {}}),
            patch.object(douyin_downloads, "_executor", self.executor),
            patch.dict(douyin_downloads._jobs, clear=True),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        app = FastAPI()
        app.add_middleware(auth.AuthMiddleware)
        app.add_middleware(SessionMiddleware, secret_key="test")
        app.include_router(douyin_downloads.router)
        self.client = TestClient(app)

    def call(self, method, path="", owner="lihan", **kwargs):
        with patch.object(auth, "current_username", return_value=owner):
            return self.client.request(method, "/api/douyin/downloads" + path,
                                       headers={"Origin": "http://testserver"}, **kwargs)

    def submit(self, side_effect):
        with patch.object(douyin_downloads, "download_video", side_effect=side_effect):
            response = self.call("POST", json={"text": f"复制打开抖音 {LINK} 看看"})
            self.assertEqual(response.status_code, 202)
            self.executor.submit(lambda: None).result(timeout=5)
        return self.call("GET").json()["downloads"][0]

    @staticmethod
    def save(url, path, max_bytes, **options):
        assert options["full_video"]
        path.write_bytes(b"video")
        return {"title": "标题/第一集 #话题", "source_url": url}

    def test_download_and_fetch_file(self):
        job = self.submit(self.save)
        self.assertEqual((job["status"], job["size"], job["filename"]), ("completed", 5, "标题 第一集.mp4"))
        response = self.call("GET", f"/{job['id']}/file")
        self.assertEqual(response.content, b"video")
        self.assertIn(quote("标题 第一集.mp4"), response.headers["content-disposition"])
        self.assertEqual(self.call("GET", f"/{job['id']}/file", owner="guest").status_code, 403)

    def test_failure_is_reported(self):
        job = self.submit(ValueError("作品不可下载"))
        self.assertEqual((job["status"], job["error"]), ("error", "作品不可下载"))
        self.assertEqual(self.call("GET", f"/{job['id']}/file").status_code, 404)

    def test_rejects_guest_and_foreign_links(self):
        self.assertEqual(self.call("POST", owner="guest", json={"text": LINK}).status_code, 403)
        self.assertEqual(self.call("GET", owner=None).status_code, 401)
        for text in ("https://example.org/video/7708232933441588490", None):
            self.assertEqual(self.call("POST", json={"text": text}).status_code, 400)

    def test_cleanup_removes_only_expired_downloads(self):
        root = douyin_downloads._root()
        root.mkdir(parents=True)
        old, fresh, other = root / f"{'a' * 32}.mp4", root / f"{'b' * 32}.mp4", root / "keep.txt"
        for path in (old, fresh, other):
            path.write_bytes(b"x")
        expired = time.time() - douyin_downloads.KEEP_SECONDS - 1
        os.utime(old, (expired, expired))
        os.utime(other, (expired, expired))
        douyin_downloads._cleanup()
        self.assertEqual({path.name for path in root.iterdir()}, {fresh.name, other.name})

    def test_prefers_highest_resolution_h264_with_sound(self):
        def media(size, width):
            return {"data_size": size, "width": width, "height": width, "url_list": [str(size)]}
        candidates = _video_candidates({
            "bit_rate": [
                {"format": "dash", "play_addr": media(9, 2160)},
                {"format": "mp4", "play_addr": media(5, 720)},
                {"format": "mp4", "is_h265": 1, "play_addr": media(4, 1080)},
                {"format": "mp4", "play_addr": media(6, 1080)},
            ],
        })
        self.assertEqual([size for size, _ in candidates[:3]], [6, 4, 5])

    def test_throttled_mirror_is_replaced_and_not_retried_first(self):
        hosts = []

        def respond(request):
            hosts.append(request.url.host)
            start, end = map(int, request.headers["Range"][6:].split("-"))

            def body():
                for _ in range(end - start + 1):
                    if request.url.host == "slow.test":
                        time.sleep(0.02)
                    yield b"x"
            return httpx.Response(206, headers={"Content-Range": f"bytes {start}-{end}/8"}, content=body())

        urls = ["https://slow.test", "https://fast.test"]
        with patch.object(download, "CHUNK_DEADLINES", (0.03, 5)), \
                httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(download._fetch_range(client, urls, 0, 3, 8), b"xxxx")
            self.assertEqual(download._fetch_range(client, urls, 4, 7, 8), b"xxxx")
        self.assertEqual(hosts, ["slow.test", "fast.test", "fast.test"])


if __name__ == "__main__":
    unittest.main()
