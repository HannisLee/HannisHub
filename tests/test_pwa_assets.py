"""验证 PWA 清单与图标可在未登录时读取，且磁盘上存在对应文件。"""
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.auth import PUBLIC_PATHS, ROOT_DIR, AuthMiddleware

PWA_PUBLIC_FILES = {
    "/apple-touch-icon.png": "apple-touch-icon.png",
    "/icon-192.png": "icon-192.png",
    "/icon-512.png": "icon-512.png",
    "/icon-maskable-512.png": "icon-maskable-512.png",
    **{f"/apps/terminal/{name}": f"apps/terminal/{name}" for name in (
        "app.webmanifest", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "icon-maskable-512.png",
    )},
}


class PwaAssetsTest(unittest.TestCase):
    def setUp(self):
        application = FastAPI()
        application.add_middleware(AuthMiddleware)

        @application.api_route("/{path:path}", methods=["GET"])
        async def catch(path: str):
            return {"ok": True}

        self.client = TestClient(application, base_url="http://testserver")

    def test_pwa_paths_are_public(self):
        self.assertIn("/manifest.webmanifest", PUBLIC_PATHS)
        for path in PWA_PUBLIC_FILES:
            self.assertIn(path, PUBLIC_PATHS)

    def test_anonymous_reads_are_not_redirected_to_login(self):
        with patch("core.auth.current_username", return_value=None):
            for path in ["/manifest.webmanifest", "/apps/terminal/", *PWA_PUBLIC_FILES]:
                response = self.client.get(path, follow_redirects=False)
                self.assertEqual(response.status_code, 200, path)

    def test_app_center_requires_login(self):
        with patch("core.auth.current_username", return_value=None):
            response = self.client.get("/apps/", headers={"Accept": "text/html"}, follow_redirects=False)
            self.assertEqual(response.status_code, 307)

    def test_icon_files_exist_in_public_dir(self):
        public_dir = ROOT_DIR / "frontend" / "public"
        for filename in PWA_PUBLIC_FILES.values():
            self.assertTrue((public_dir / filename).is_file(), filename)


if __name__ == "__main__":
    unittest.main()
