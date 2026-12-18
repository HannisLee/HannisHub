"""LLM API 中转站单元测试（使用临时配置文件与本机临时模拟上游，不触碰线上配置与外网）。"""

import gzip
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as hub_app
from core import auth, llm_relay, responses_bridge
from model_manager import ai_settings as ai_settings_module
from prompt_service import app as prompt_service_app


class _MockUpstreamHandler(BaseHTTPRequestHandler):
    """模拟内网 LLM / ASR API 服务（支持 /v1/models、/v1/chat/completions、/v1/audio/transcriptions）。"""

    last_headers: dict[str, str] = {}
    last_raw_body: bytes = b""

    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        _MockUpstreamHandler.last_headers = {k.lower(): v for k, v in self.headers.items()}
        if self.path == "/":
            accept_enc = self.headers.get("Accept-Encoding", "")
            if "gzip" not in accept_enc.lower():
                body = b"Error: gzip is not supported by this browser"
                self.send_response(500)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = gzip.compress(b"<!doctype html><html><body>llama.cpp webui</body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/v1/models":
            body = json.dumps({"data": [{"id": "qwen3-32b"}, {"id": "deepseek-r1"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        _MockUpstreamHandler.last_headers = {k.lower(): v for k, v in self.headers.items()}
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b""
        _MockUpstreamHandler.last_raw_body = raw
        if self.path == "/v1/audio/transcriptions":
            body = json.dumps({
                "text": "language Chinese<asr_text>你好，这是 ASR 中转测试",
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        data = json.loads((raw.decode("utf-8") if raw else "") or "{}")
        if self.path == "/v1/chat/completions":
            if data.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n',
                    b"data: [DONE]\n\n",
                ]
                for chunk in chunks:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                return
            body = json.dumps({
                "id": "chatcmpl-test",
                "model": data.get("model", "qwen3-32b"),
                "choices": [{"message": {"role": "assistant", "content": "OK from mock"}}],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


class LlmRelayUnitTest(unittest.TestCase):
    def test_normalize_config_validation(self):
        cfg = llm_relay.normalize_config({
            "enabled": True,
            "upstream_base_url": "http://192.168.1.10:8000/v1/",
            "upstream_api_key": "inner-key",
            "relay_api_key": "sk-hub-12345678",
            "public_base_url": "https://hub.example.com/",
            "timeout_seconds": 120,
        })
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["upstream_base_url"], "http://192.168.1.10:8000/v1")
        self.assertEqual(cfg["public_base_url"], "https://hub.example.com")
        self.assertEqual(cfg["timeout_seconds"], 120)

        with self.assertRaises(ValueError):
            llm_relay.normalize_config({
                "enabled": True,
                "upstream_base_url": "",
                "enabled_provider_ids": [],
                "relay_api_key": "sk-hub-12345678",
            })
        with self.assertRaises(ValueError):
            llm_relay.normalize_config({"upstream_base_url": "ftp://192.168.1.10/v1", "relay_api_key": "sk-hub-12345678"})
        with self.assertRaises(ValueError):
            llm_relay.normalize_config({"relay_api_key": "short"})
        with self.assertRaises(ValueError):
            llm_relay.normalize_config({"timeout_seconds": 5, "relay_api_key": "sk-hub-12345678"})

    def test_build_upstream_url(self):
        self.assertEqual(
            llm_relay.build_upstream_url("http://127.0.0.1:8000", "v1/chat/completions"),
            "http://127.0.0.1:8000/v1/chat/completions",
        )
        self.assertEqual(
            llm_relay.build_upstream_url("http://127.0.0.1:8000/v1", "v1/chat/completions"),
            "http://127.0.0.1:8000/v1/chat/completions",
        )
        self.assertEqual(
            llm_relay.build_upstream_url("http://127.0.0.1:8000/v1/", "chat/completions", "a=1"),
            "http://127.0.0.1:8000/v1/chat/completions?a=1",
        )
        self.assertEqual(
            llm_relay.build_upstream_url("https://open.bigmodel.cn/api/paas/v4", "v1/chat/completions"),
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        )
        self.assertEqual(
            llm_relay.webui_upstream_root("http://127.0.0.1:8083/v1/"),
            "http://127.0.0.1:8083",
        )
        self.assertEqual(
            llm_relay.webui_upstream_root("http://127.0.0.1:8083"),
            "http://127.0.0.1:8083",
        )

    def test_extract_client_api_key(self):
        self.assertEqual(
            llm_relay.extract_client_api_key({"authorization": "Bearer sk-abc"}),
            ("sk-abc", "authorization"),
        )
        self.assertEqual(
            llm_relay.extract_client_api_key({"x-api-key": "sk-ant"}),
            ("sk-ant", "x-api-key"),
        )
        self.assertEqual(
            llm_relay.extract_client_api_key({"x-goog-api-key": "sk-gem"}),
            ("sk-gem", "x-goog-api-key"),
        )


class LlmRelayIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_settings = auth.SETTINGS_PATH
        self._orig_users_cache = auth._users_cache
        auth.SETTINGS_PATH = Path(self._tmpdir.name) / "settings.json"
        auth._users_cache = None

        # 重置中转服务状态
        llm_relay.relay_service.active_requests = 0
        llm_relay.relay_service.total_requests = 0
        llm_relay.relay_service.failed_requests = 0
        llm_relay.relay_service.auth_failures = 0
        llm_relay.relay_service.last_request_at = None
        llm_relay.relay_service.last_error = None
        llm_relay.relay_service.asr_total_requests = 0
        llm_relay.relay_service.asr_failed_requests = 0
        llm_relay.relay_service.asr_last_request_at = None
        llm_relay.relay_service.asr_last_error = None
        llm_relay.relay_service.prompts_total_requests = 0
        llm_relay.relay_service.prompts_failed_requests = 0
        llm_relay.relay_service.prompts_last_request_at = None
        llm_relay.relay_service.prompts_last_error = None
        llm_relay.relay_service._no_responses_bases.clear()
        self._orig_asr_provider = llm_relay.relay_service._local_asr_provider
        self._orig_asr_resolver = llm_relay.relay_service._local_asr_model_resolver
        self._orig_prompt_settings = prompt_service_app.SETTINGS_PATH
        prompt_service_app.SETTINGS_PATH = Path(self._tmpdir.name) / "prompt_settings.json"

        # 启动临时模拟内网 LLM 服务
        self._upstream = ThreadingHTTPServer(("127.0.0.1", 0), _MockUpstreamHandler)
        self._upstream_port = self._upstream.server_address[1]
        self._upstream_url = f"http://127.0.0.1:{self._upstream_port}/v1"
        self._thread = threading.Thread(target=self._upstream.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        prompt_service_app.SETTINGS_PATH = self._orig_prompt_settings
        llm_relay.relay_service.configure_local_asr(self._orig_asr_provider, self._orig_asr_resolver)
        self._upstream.shutdown()
        self._upstream.server_close()
        auth.SETTINGS_PATH = self._orig_settings
        auth._users_cache = self._orig_users_cache
        self._tmpdir.cleanup()

    def test_relay_forwarding_and_auth(self):
        client = TestClient(hub_app.app, base_url="http://testserver")

        # 1. 未启用时返回 503
        resp = client.get("/relay/v1/models")
        self.assertEqual(resp.status_code, 503)

        # 2. CORS 预检放行
        opt = client.options("/relay/v1/chat/completions")
        self.assertEqual(opt.status_code, 204)
        self.assertEqual(opt.headers.get("access-control-allow-origin"), "*")

        # 3. 启用中转并配置内网地址与密钥
        snap = llm_relay.relay_service.apply_config({
            "enabled": True,
            "upstream_base_url": self._upstream_url,
            "upstream_api_key": "internal-secret-key",
            "relay_api_key": "sk-hub-external-token",
        })
        self.assertTrue(snap["config"]["enabled"])

        # 4. 缺少或错误中转密钥 -> 401
        r_no_key = client.get("/relay/v1/models")
        self.assertEqual(r_no_key.status_code, 401)
        r_bad_key = client.get("/relay/v1/models", headers={"Authorization": "Bearer wrong-key"})
        self.assertEqual(r_bad_key.status_code, 401)
        self.assertEqual(llm_relay.relay_service.auth_failures, 2)

        # 5. 正确密钥转发 GET /relay/v1/models，并注入内网密钥
        r_models = client.get(
            "/relay/v1/models",
            headers={"Authorization": "Bearer sk-hub-external-token"},
        )
        self.assertEqual(r_models.status_code, 200)
        self.assertEqual(r_models.json()["data"][0]["id"], "qwen3-32b")
        self.assertEqual(_MockUpstreamHandler.last_headers.get("authorization"), "Bearer internal-secret-key")

        # 6. 正确密钥转发普通对话 POST /relay/v1/chat/completions（无需 Origin/Cookie）
        r_chat = client.post(
            "/relay/v1/chat/completions",
            headers={"Authorization": "Bearer sk-hub-external-token"},
            json={"model": "qwen3-32b", "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(r_chat.status_code, 200)
        self.assertEqual(r_chat.json()["choices"][0]["message"]["content"], "OK from mock")

        # 7. 流式 SSE 转发
        r_stream = client.post(
            "/relay/v1/chat/completions",
            headers={"Authorization": "Bearer sk-hub-external-token"},
            json={"model": "qwen3-32b", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(r_stream.status_code, 200)
        self.assertIn("text/event-stream", r_stream.headers.get("content-type", ""))
        self.assertIn("data: [DONE]", r_stream.text)

        # 8. 清空内网密钥后，不把中转密钥泄露给内网
        llm_relay.relay_service.apply_config({"upstream_api_key": ""})
        r_models_nokey = client.get(
            "/relay/v1/models",
            headers={"Authorization": "Bearer sk-hub-external-token"},
        )
        self.assertEqual(r_models_nokey.status_code, 200)
        self.assertNotIn("authorization", _MockUpstreamHandler.last_headers)

    def test_admin_test_api_endpoint(self):
        auth.configure_admin("lihan", "password12345")
        client = TestClient(hub_app.app, base_url="http://testserver")
        headers = {"Origin": "http://testserver"}

        # 未登录禁止访问测试接口
        self.assertEqual(
            client.post("/api/llm-relay/test", json={"mode": "models"}, headers=headers).status_code,
            401,
        )

        # 管理员登录
        login = client.post(
            "/api/auth/login",
            json={"username": "lihan", "password": "password12345"},
            headers=headers,
        )
        self.assertEqual(login.status_code, 200)

        # 测试模型列表接口
        res_models = client.post(
            "/api/llm-relay/test",
            json={"mode": "models", "upstream_base_url": self._upstream_url},
            headers=headers,
        )
        self.assertEqual(res_models.status_code, 200)
        payload = res_models.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["models"], ["qwen3-32b", "deepseek-r1"])

        # 测试对话接口（未传模型时自动探测首个模型）
        res_chat = client.post(
            "/api/llm-relay/test",
            json={"mode": "chat", "upstream_base_url": self._upstream_url, "message": "ping"},
            headers=headers,
        )
        self.assertEqual(res_chat.status_code, 200)
        chat_payload = res_chat.json()
        self.assertTrue(chat_payload["ok"])
        self.assertEqual(chat_payload["model"], "qwen3-32b")
        self.assertEqual(chat_payload["reply"], "OK from mock")

    def test_relay_webui_proxy_admin_only(self):
        auth.configure_admin("lihan", "password12345")
        llm_relay.relay_service.apply_config({
            "enabled": False,
            "upstream_base_url": self._upstream_url,
            "upstream_api_key": "llama-secret",
        })
        client = TestClient(hub_app.app, base_url="http://testserver")
        headers = {"Origin": "http://testserver"}

        # 未登录无法访问 /relay-webui/
        self.assertEqual(client.get("/relay-webui/", follow_redirects=False).status_code, 401)

        # 管理员登录
        self.assertEqual(
            client.post("/api/auth/login", json={"username": "lihan", "password": "password12345"}, headers=headers).status_code,
            200,
        )

        # /relay-webui 重定向到 /relay-webui/
        redir = client.get("/relay-webui", follow_redirects=False)
        self.assertEqual(redir.status_code, 307)
        self.assertEqual(redir.headers.get("location"), "/relay-webui/")

        # /relay-webui/ 正确转发到上游根路径（自动剥离 /v1），移除 X-Frame-Options 并注入内网密钥
        page = client.get("/relay-webui/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("llama.cpp webui", page.text)
        self.assertNotIn("x-frame-options", {k.lower() for k in page.headers.keys()})
        self.assertEqual(_MockUpstreamHandler.last_headers.get("authorization"), "Bearer llama-secret")

        # WebUI 内发起流式对话也能正常透传
        stream = client.post(
            "/relay-webui/v1/chat/completions",
            headers=headers,
            json={"model": "qwen3-32b", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(stream.status_code, 200)
        self.assertIn("data: [DONE]", stream.text)

    def test_ai_provider_model_routing_and_aggregation(self):
        # 模拟一个独立的 AI 能力供应商（复用本机 mock 上游端口，但要求独立密钥）
        fake_providers = [
            {
                "id": "prov_glm",
                "name": "GLM",
                "base_url": f"http://127.0.0.1:{self._upstream_port}/v1",
                "api_key": "glm-provider-key",
                "model": "glm-5.3",
                "models": ["glm-5.3", "glm-5.3-flash"],
            },
        ]
        client = TestClient(hub_app.app, base_url="http://testserver")

        with patch.object(ai_settings_module, "get_ai_connections", return_value=fake_providers):
            llm_relay.relay_service.apply_config({
                "enabled": True,
                "upstream_base_url": "http://127.0.0.1:1",  # 故意指向未监听端口，模拟内网 llama.cpp 已休眠
                "upstream_api_key": "",
                "relay_api_key": "sk-hub-provider-test",
                "enabled_provider_ids": ["prov_glm"],
            })

            # 1. GET /relay/v1/models 在内网休眠时仍返回已启用供应商的模型列表
            r_models = client.get(
                "/relay/v1/models",
                headers={"Authorization": "Bearer sk-hub-provider-test"},
            )
            self.assertEqual(r_models.status_code, 200)
            model_ids = [item["id"] for item in r_models.json()["data"]]
            self.assertIn("glm-5.3", model_ids)
            self.assertIn("glm-5.3-flash", model_ids)

            # 2. 按精确模型名路由到 GLM 供应商，自动注入供应商密钥，且不刷新内网显卡空闲计时
            llm_relay.relay_service.last_activity_mono -= 3600
            before_mono = llm_relay.relay_service.last_activity_mono
            r_chat = client.post(
                "/relay/v1/chat/completions",
                headers={"Authorization": "Bearer sk-hub-provider-test"},
                json={"model": "glm-5.3", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(r_chat.status_code, 200)
            self.assertEqual(r_chat.json()["model"], "glm-5.3")
            self.assertEqual(_MockUpstreamHandler.last_headers.get("authorization"), "Bearer glm-provider-key")
            self.assertEqual(llm_relay.relay_service.last_activity_mono, before_mono)

            # 3. 支持 "供应商名/模型名" 前缀路由并自动剥离前缀
            r_prefix = client.post(
                "/relay/v1/chat/completions",
                headers={"Authorization": "Bearer sk-hub-provider-test"},
                json={"model": "GLM/glm-5.3-flash", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(r_prefix.status_code, 200)
            self.assertEqual(r_prefix.json()["model"], "glm-5.3-flash")

            # 4. status_snapshot 不泄露供应商原始 api_key，只返回 has_api_key
            snap = llm_relay.relay_service.status_snapshot()
            self.assertEqual(len(snap["providers"]), 1)
            self.assertTrue(snap["providers"][0]["has_api_key"])
            self.assertNotIn("api_key", snap["providers"][0])

    def test_responses_api_bridge_fallback_stream_and_json(self):
        # 1. 请求体转换（含 instructions、function_call、function_call_output 与 tools）
        chat_req = responses_bridge.responses_to_chat_request({
            "model": "glm-5.4",
            "instructions": "Be concise.",
            "input": [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "check weather"}]},
                {"type": "function_call", "call_id": "call_1", "name": "get_weather", "arguments": '{"city":"Tokyo"}'},
                {"type": "function_call_output", "call_id": "call_1", "output": "Sunny 20C"},
            ],
            "tools": [
                {"type": "function", "name": "get_weather", "description": "Get weather", "parameters": {"type": "object"}},
                {"type": "web_search"},
            ],
            "stream": True,
        })
        self.assertEqual(chat_req["messages"][0], {"role": "system", "content": "Be concise."})
        self.assertEqual(chat_req["messages"][1], {"role": "user", "content": "check weather"})
        self.assertEqual(chat_req["messages"][2]["role"], "assistant")
        self.assertEqual(chat_req["messages"][2]["tool_calls"][0]["id"], "call_1")
        self.assertEqual(chat_req["messages"][3], {"role": "tool", "tool_call_id": "call_1", "content": "Sunny 20C"})
        self.assertEqual(len(chat_req["tools"]), 1)
        self.assertEqual(chat_req["tools"][0]["function"]["name"], "get_weather")

        # 2. 端到端自动降级：mock 上游对 /v1/responses 返回 404，中转站自动转 /v1/chat/completions
        client = TestClient(hub_app.app, base_url="http://testserver")
        llm_relay.relay_service.apply_config({
            "enabled": True,
            "upstream_base_url": self._upstream_url,
            "upstream_api_key": "",
            "relay_api_key": "sk-hub-bridge-key",
            "enabled_provider_ids": [],
        })

        # 非流式 /relay/v1/responses
        r_json = client.post(
            "/relay/v1/responses",
            headers={"Authorization": "Bearer sk-hub-bridge-key"},
            json={"model": "glm-5.4", "input": "hello", "stream": False},
        )
        self.assertEqual(r_json.status_code, 200)
        body = r_json.json()
        self.assertEqual(body["object"], "response")
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["output"][0]["content"][0]["text"], "OK from mock")
        self.assertIn(self._upstream_url, llm_relay.relay_service._no_responses_bases)

        # 流式 /relay/v1/responses（直接命中缓存走桥接，返回标准 SSE 事件并含 response.completed）
        r_sse = client.post(
            "/relay/v1/responses",
            headers={"Authorization": "Bearer sk-hub-bridge-key"},
            json={"model": "glm-5.4", "input": "hello", "stream": True},
        )
        self.assertEqual(r_sse.status_code, 200)
        self.assertIn("text/event-stream", r_sse.headers.get("content-type", ""))
        self.assertIn("event: response.created", r_sse.text)
        self.assertIn("event: response.output_text.delta", r_sse.text)
        self.assertIn("event: response.completed", r_sse.text)

    def test_asr_relay_local_custom_realtime_and_admin_probe(self):
        client = TestClient(hub_app.app, base_url="http://testserver")
        wav_bytes = llm_relay._build_silent_wav(0.5)

        # 1. ASR 中转未启用时返回 503
        r_disabled = client.post(
            "/relay/asr/realtime",
            content=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(r_disabled.status_code, 503)

        # 2. 单独启用 ASR 中转（LLM 中转保持关闭）并注入模拟本机受管 ASR
        llm_relay.relay_service.configure_local_asr(
            lambda: {
                "pid": 4321,
                "port": self._upstream_port,
                "display_name": "Qwen3-ASR-1.7B",
                "command": ["qwen-asr-serve", "/models/Qwen3-ASR-1.7B"],
            },
            lambda cmd: cmd[1] if len(cmd) > 1 else "Qwen3-ASR-1.7B",
        )
        snap = llm_relay.relay_service.apply_config({
            "enabled": False,
            "asr_enabled": True,
            "relay_api_key": "sk-hub-asr-token",
        })
        self.assertTrue(snap["config"]["asr_enabled"])
        self.assertEqual(snap["asr_status"]["effective_source"], "local")
        self.assertTrue(snap["asr_status"]["local_asr"]["available"])

        # 3. 密钥错误 -> 401
        r_unauth = client.get("/relay/asr/health", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(r_unauth.status_code, 401)

        # 4. 健康探测
        auth_headers = {"Authorization": "Bearer sk-hub-asr-token"}
        r_health = client.get("/relay/asr/health", headers=auth_headers)
        self.assertEqual(r_health.status_code, 200)
        self.assertEqual(r_health.json()["source"], "local")
        self.assertTrue(r_health.json()["ready"])

        # 5. OpenAI 兼容 /relay/v1/audio/transcriptions（自动映射模型名 + 清洗 Qwen <asr_text> 标签）
        r_oai = client.post(
            "/relay/v1/audio/transcriptions",
            headers=auth_headers,
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
            data={"model": "whisper-1", "response_format": "json"},
        )
        self.assertEqual(r_oai.status_code, 200)
        self.assertEqual(r_oai.json()["text"], "你好，这是 ASR 中转测试")
        self.assertIn(b"/models/Qwen3-ASR-1.7B", _MockUpstreamHandler.last_raw_body)

        # 6. response_format=text 返回纯文本
        r_text = client.post(
            "/relay/v1/audio/transcriptions",
            headers=auth_headers,
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
            data={"response_format": "text"},
        )
        self.assertEqual(r_text.status_code, 200)
        self.assertEqual(r_text.text, "你好，这是 ASR 中转测试")

        # 7. 低延迟实时分片 /relay/asr/realtime（原始 audio/wav 与 multipart 均支持）
        r_rt_raw = client.post(
            "/relay/asr/realtime",
            headers={**auth_headers, "Content-Type": "audio/wav"},
            content=wav_bytes,
        )
        self.assertEqual(r_rt_raw.status_code, 200)
        self.assertEqual(r_rt_raw.json(), {"text": "你好，这是 ASR 中转测试", "engine": "local"})

        r_rt_mp = client.post(
            "/relay/v1/asr/realtime",
            headers=auth_headers,
            files={"file": ("chunk.wav", wav_bytes, "audio/wav")},
        )
        self.assertEqual(r_rt_mp.status_code, 200)
        self.assertEqual(r_rt_mp.json()["engine"], "local")

        # 8. 自定义内网 ASR 地址与密钥转发
        llm_relay.relay_service.apply_config({
            "asr_upstream_base_url": f"http://127.0.0.1:{self._upstream_port}",
            "asr_upstream_api_key": "custom-asr-secret",
            "asr_default_model": "custom-asr-v1",
        })
        r_custom = client.post(
            "/relay/v1/audio/transcriptions",
            headers=auth_headers,
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
            data={"model": "whisper-1"},
        )
        self.assertEqual(r_custom.status_code, 200)
        self.assertEqual(_MockUpstreamHandler.last_headers.get("authorization"), "Bearer custom-asr-secret")
        self.assertIn(b"custom-asr-v1", _MockUpstreamHandler.last_raw_body)

        # 9. 管理员连通性测试接口 /api/llm-relay/test-asr
        auth.configure_admin("lihan", "password12345")
        login = client.post(
            "/api/auth/login",
            json={"username": "lihan", "password": "password12345"},
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(login.status_code, 200)
        r_probe = client.post(
            "/api/llm-relay/test-asr",
            headers={"Origin": "http://testserver"},
            json={},
        )
        self.assertEqual(r_probe.status_code, 200)
        probe_data = r_probe.json()
        self.assertTrue(probe_data["ok"])
        self.assertEqual(probe_data["source"], "custom")

    def test_prompts_relay_crud_and_sync(self):
        client = TestClient(hub_app.app, base_url="http://testserver")

        # 1. 未启用时返回 503
        self.assertEqual(client.get("/relay/prompts").status_code, 503)

        # 2. 独立启用提示词同步中转（LLM 中转保持关闭）
        snap = llm_relay.relay_service.apply_config({
            "enabled": False,
            "prompts_enabled": True,
            "relay_api_key": "sk-hub-prompt-sync",
        })
        self.assertTrue(snap["config"]["prompts_enabled"])
        self.assertEqual(snap["prompts_status"]["prompt_count"], 0)

        # 3. 鉴权失败 -> 401
        self.assertEqual(
            client.get("/relay/prompts", headers={"Authorization": "Bearer bad"}).status_code,
            401,
        )

        headers = {"Authorization": "Bearer sk-hub-prompt-sync"}

        # 4. 新增提示词，HannisHub 本机存储立即可见
        r_create = client.post(
            "/relay/prompts",
            headers=headers,
            json={"content": "第一条 Win32 语音提示词", "raw_content": "第一条语音原文"},
        )
        self.assertEqual(r_create.status_code, 201)
        created = r_create.json()
        prompt_id = created["id"]
        self.assertEqual(created["content"], "第一条 Win32 语音提示词")
        self.assertEqual(len(prompt_service_app._sorted_prompts()), 1)

        # 5. 读取单条与列表（含关键词搜索）
        r_get = client.get(f"/relay/prompts/{prompt_id}", headers=headers)
        self.assertEqual(r_get.status_code, 200)
        self.assertEqual(r_get.json()["raw_content"], "第一条语音原文")

        r_list = client.get("/relay/prompts?q=Win32", headers=headers)
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(r_list.json()["total"], 1)

        # 6. 修改内容与收藏状态
        r_upd = client.put(
            f"/relay/prompts/{prompt_id}",
            headers=headers,
            json={"content": "已润色的提示词", "polished_content": "已润色的提示词", "favorite": True},
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertTrue(r_upd.json()["favorite"])
        self.assertEqual(r_upd.json()["content"], "已润色的提示词")

        # 7. 批量双向同步：新增一条 + 幂等去重 + 保护较新的服务端版本
        r_sync = client.post(
            "/relay/prompts/sync",
            headers=headers,
            json={
                "items": [
                    {
                        "id": prompt_id,
                        "content": "旧版本不应覆盖",
                        "updated_at": "2020-01-01T00:00:00+00:00",
                    },
                    {
                        "id": "win32_hist_001",
                        "content": "本地历史迁移条目",
                        "created_at": "2026-12-18T01:00:00+00:00",
                        "updated_at": "2026-12-18T01:00:00+00:00",
                    },
                ],
                "deleted_ids": [],
            },
        )
        self.assertEqual(r_sync.status_code, 200)
        sync_data = r_sync.json()
        self.assertEqual(sync_data["created"], 1)
        self.assertEqual(sync_data["skipped"], 1)
        self.assertEqual(len(sync_data["prompts"]), 2)
        by_id = {item["id"]: item for item in sync_data["prompts"]}
        self.assertEqual(by_id[prompt_id]["content"], "已润色的提示词")
        self.assertEqual(by_id["win32_hist_001"]["content"], "本地历史迁移条目")

        # 8. 删除一条提示词
        r_del = client.delete(f"/relay/prompts/{prompt_id}", headers=headers)
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(len(prompt_service_app._sorted_prompts()), 1)


if __name__ == "__main__":
    unittest.main()
