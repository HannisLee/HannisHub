"""验证 3DGS 查看器宿主页面与子仓库静态资源的挂载、鉴权与路径限制。"""
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.auth import AuthMiddleware
from server import gaussian_viewer


@unittest.skipUnless(gaussian_viewer.is_available(), "GaussianViewer 子仓库未检出")
class GaussianViewerTest(unittest.TestCase):
    def setUp(self):
        application = FastAPI()
        application.add_middleware(AuthMiddleware)
        application.include_router(gaussian_viewer.router)
        application.mount(gaussian_viewer.MEDIA_MOUNT, gaussian_viewer.media_app())
        self.client = TestClient(application, base_url="http://testserver")

    def test_anonymous_access_is_rejected(self):
        with patch("core.auth.current_username", return_value=None):
            for path in [gaussian_viewer.VIEWER_PATH, f"{gaussian_viewer.MEDIA_MOUNT}/optimized-vscode-supersplat.js"]:
                response = self.client.get(path, follow_redirects=False)
                self.assertIn(response.status_code, {302, 303, 307, 401}, path)

    def test_host_page_loads_plugin_scripts(self):
        with patch("core.auth.current_username", return_value="lihan"):
            response = self.client.get(gaussian_viewer.VIEWER_PATH)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["x-frame-options"], "SAMEORIGIN")
        body = response.text
        self.assertIn('<base href="/gaussian-viewer/media/supersplat/">', body)
        self.assertIn("acquireVsCodeApi", body)
        self.assertIn("../optimized-vscode-supersplat.js", body)
        # 只允许加载本站文件管理接口的资源
        self.assertIn("'/api/file-manager/'", body)

    def test_media_files_served_and_traversal_blocked(self):
        with patch("core.auth.current_username", return_value="lihan"):
            ok = self.client.get(f"{gaussian_viewer.MEDIA_MOUNT}/supersplat/index.css")
            self.assertEqual(ok.status_code, 200)
            outside = self.client.get(f"{gaussian_viewer.MEDIA_MOUNT}/../package.json")
            self.assertNotEqual(outside.status_code, 200)
            encoded = self.client.get(f"{gaussian_viewer.MEDIA_MOUNT}/%2e%2e/package.json")
            self.assertNotEqual(encoded.status_code, 200)


if __name__ == "__main__":
    unittest.main()
