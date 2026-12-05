"""远端 llama.cpp 控制器单元测试（使用模拟 SSH 输出与临时配置，不干扰线上进程）。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import app as hub_app
from core import auth, llm_relay, relay_remote


SAMPLE_INSPECT_RUNNING = """__GPUS__
0, GPU-aaaa, NVIDIA RTX 6000 Ada Generation, 16473, 49140, 96
1, GPU-bbbb, NVIDIA RTX 6000 Ada Generation, 39577, 49140, 0
__APPS__
3428643, GPU-bbbb, 39100
__PROCS__
3428643 /home/han.li/run/llama.cpp/build/bin/llama-server -m /home/han.li/run/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-AD-Q5_K_M.gguf --port 8080
"""

SAMPLE_INSPECT_IDLE = """__GPUS__
0, GPU-cccc, NVIDIA RTX 6000 Ada Generation, 18000, 49140, 80
4, GPU-dddd, NVIDIA RTX 6000 Ada Generation, 2000, 49140, 1
__APPS__
__PROCS__
"""


class RelayRemoteUnitTest(unittest.TestCase):
    def test_build_launch_command(self):
        cmd = relay_remote.build_launch_command(3, port=8080)
        self.assertIn("CUDA_VISIBLE_DEVICES=3", cmd)
        self.assertIn("nohup setsid env", cmd)
        self.assertIn(relay_remote.LLAMA_SERVER_BIN, cmd)
        self.assertIn("--alias Qwen4-35B-A3B-Uncensored", cmd)
        self.assertIn("-c 819200", cmd)
        self.assertIn("-ctk q8_0", cmd)
        self.assertIn("-ctv q8_0", cmd)
        self.assertIn("/home/han.li/run/llama-server.log", cmd)

        with self.assertRaises(ValueError):
            relay_remote.build_launch_command(-1)

    def test_parse_inspect_output(self):
        gpus, procs = relay_remote._parse_inspect_output(SAMPLE_INSPECT_RUNNING)
        self.assertEqual(len(gpus), 2)
        self.assertEqual(gpus[1]["index"], 1)
        self.assertEqual(gpus[1]["memory_free_mib"], 49140 - 39577)
        self.assertEqual(len(procs), 1)
        self.assertEqual(procs[0]["pid"], 3428643)
        self.assertEqual(procs[0]["gpu_index"], 1)
        self.assertEqual(procs[0]["memory_used_mib"], 39100)

    def test_select_best_gpu(self):
        hosts = [
            {
                "alias": "ISLAB-32",
                "ip": "10.10.2.32",
                "port": 8080,
                "reachable": True,
                "gpus": [
                    {"index": 0, "name": "RTX 6000", "memory_free_mib": 30000, "memory_total_mib": 49140, "utilization_pct": 10},
                ],
            },
            {
                "alias": "ISLAB-33",
                "ip": "10.10.2.33",
                "port": 8080,
                "reachable": True,
                "gpus": [
                    {"index": 4, "name": "RTX 6000", "memory_free_mib": 45000, "memory_total_mib": 49140, "utilization_pct": 5},
                    {"index": 5, "name": "RTX 6000", "memory_free_mib": 45000, "memory_total_mib": 49140, "utilization_pct": 0},
                ],
            },
        ]
        best = relay_remote.select_best_gpu(hosts)
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best["host"], "ISLAB-33")
        # 相同空闲显存时优先利用率更低者
        self.assertEqual(best["gpu_index"], 5)
        self.assertTrue(best["enough_vram"])


class RelayRemoteAsyncTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_settings = auth.SETTINGS_PATH
        self._orig_users_cache = auth._users_cache
        auth.SETTINGS_PATH = Path(self._tmpdir.name) / "settings.json"
        auth._users_cache = None

    def tearDown(self):
        auth.SETTINGS_PATH = self._orig_settings
        auth._users_cache = self._orig_users_cache
        self._tmpdir.cleanup()

    async def test_start_updates_relay_upstream_and_blocks_duplicate(self):
        async def fake_ssh(alias: str, script: str, timeout: float = 15):
            if "__GPUS__" in script:
                return 0, SAMPLE_INSPECT_IDLE, ""
            if "nohup setsid" in script:
                return 0, "98765\n", ""
            return 0, "", ""

        with patch.object(relay_remote, "_run_ssh", side_effect=fake_ssh), \
             patch.object(relay_remote, "_probe_llama_health", new=AsyncMock(return_value="loading")), \
             patch("core.relay_remote.asyncio.sleep", new=AsyncMock()):
            res = await relay_remote.start_remote_llama()

        self.assertEqual(res["launched"]["gpu_index"], 4)
        self.assertEqual(res["launched"]["pid"], 98765)
        cfg = llm_relay.relay_service.load_config()
        self.assertEqual(cfg["upstream_base_url"], res["launched"]["upstream_base_url"])

        # 若已有进程运行中，再次启动应报错拒绝
        async def fake_ssh_running(alias: str, script: str, timeout: float = 15):
            if alias == "ISLAB-32":
                return 0, SAMPLE_INSPECT_RUNNING, ""
            return 0, SAMPLE_INSPECT_IDLE, ""

        with patch.object(relay_remote, "_run_ssh", side_effect=fake_ssh_running), \
             patch.object(relay_remote, "_probe_llama_health", new=AsyncMock(return_value="ready")):
            with self.assertRaises(ValueError) as ctx:
                await relay_remote.start_remote_llama()
            self.assertIn("运行中", str(ctx.exception))

    async def test_stop_remote_llama(self):
        async def fake_ssh(alias: str, script: str, timeout: float = 15):
            if "STOPPED:" in script:
                if alias == "ISLAB-32":
                    return 0, "STOPPED:3428643\n", ""
                return 0, "NONE\n", ""
            return 0, SAMPLE_INSPECT_IDLE, ""

        with patch.object(relay_remote, "_run_ssh", side_effect=fake_ssh):
            res = await relay_remote.stop_remote_llama()

        self.assertEqual(res["errors"], [])
        self.assertEqual(res["stopped"], [{"host": "ISLAB-32", "pids": [3428643]}])

    def test_remote_endpoints_require_admin(self):
        auth.configure_admin("lihan", "password12345")
        client = TestClient(hub_app.app, base_url="http://testserver")
        headers = {"Origin": "http://testserver"}
        self.assertEqual(client.get("/api/llm-relay/remote/status").status_code, 401)
        self.assertEqual(client.post("/api/llm-relay/remote/start", json={}, headers=headers).status_code, 401)
        self.assertEqual(client.post("/api/llm-relay/remote/stop", json={}, headers=headers).status_code, 401)


if __name__ == "__main__":
    unittest.main()
