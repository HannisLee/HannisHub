"""终端账号：会话按账号隔离、权限边界、只读家目录文件接口与解绑流程（临时 Hub + 临时终端后台）。

测试中把终端账号绑定到当前运行测试的 Linux 用户，终端后台与文件接口此时直接执行、不经过 sudo；
sudo 切换本身依赖服务器上的 sudoers 规则，不在单元测试中验证。
"""
import asyncio
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from tests.test_terminal_restart import ROOT, free_port

PASSWORD = "e2e-test-pass-123"


class TerminalAccountTest(unittest.TestCase):
    def test_home_symlinks(self):
        from fastapi import HTTPException
        from server import user_files

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            home.mkdir()
            (home / "file.txt").write_text("ok")
            (home / "inside").symlink_to(home / "file.txt")
            (home / "outside").symlink_to(home.parent)
            helper = user_files.HELPER.replace("pwd.getpwuid(os.getuid()).pw_dir", repr(str(home)))
            with patch.object(user_files, "HELPER", helper):
                user = getpass.getuser()
                entries = user_files.list_directory(user, "")["entries"]
                self.assertEqual({entry["name"] for entry in entries}, {"file.txt", "inside"})
                self.assertEqual(user_files.resource_response(user, "inside", True).body, b"ok")
                with self.assertRaises(HTTPException) as error:
                    user_files.list_directory(user, "outside")
                self.assertEqual(error.exception.status_code, 403)

    def test_sudo_shell_has_job_control(self):
        """用会另起子进程的假 sudo 验证：子 shell 有作业控制，Ctrl+C 能中断前台命令。"""
        from server import terminal_manager

        async def scenario():
            session = terminal_manager.TerminalSession("测试", "mate", "not-a-real-user")
            try:
                session.write("sleep 60\n")
                await asyncio.sleep(1)
                session.write("\x03")
                session.write("printf 'AFTER_%s' INT\n")
                async with asyncio.timeout(10):
                    while b"AFTER_INT" not in session.scrollback:
                        await asyncio.sleep(.05)
                self.assertNotIn(b"job control", session.scrollback)
            finally:
                await session.terminate("closed")

        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "sudo"
            fake.write_text("#!/bin/bash\n/bin/bash --norc -i\nexit 0\n")
            fake.chmod(0o755)
            with patch.dict(os.environ, {"PATH": f"{directory}:{os.environ['PATH']}", "LC_ALL": "C"}):
                asyncio.run(scenario())

    def test_terminal_account_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            hub_port, backend_port = free_port(), free_port()
            env = dict(os.environ, HANNISHUB_TEST_EXTERNAL_TERMINAL="1", HANNISHUB_DB_PATH=str(work / "test.db"), HANNISHUB_TERMINAL_SETTINGS_PATH=str(work / "settings.json"))
            subprocess.run([sys.executable, "-c", "from core import auth; from pathlib import Path; import os; auth.SETTINGS_PATH=Path(os.environ['HANNISHUB_TERMINAL_SETTINGS_PATH']); auth.configure_admin('lihan', %r); auth.create_user('mate', %r); auth.create_user('guest', %r)" % (PASSWORD, PASSWORD, PASSWORD)], cwd=ROOT, env=env, check=True)
            config = json.loads((work / "settings.json").read_text())
            config["terminal"] = {"backend_port": backend_port}
            for user in config["auth"]["users"]:
                if user["username"] == "mate":
                    # 管理接口不允许绑定 Hub 自身用户，测试直接写配置
                    user["terminal_linux_user"] = getpass.getuser()
                    user["terminal_permissions"] = ["home_files", "prompt_voice", "html_relay"]
            (work / "settings.json").write_text(json.dumps(config))
            processes = []

            def start(args):
                process = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                processes.append(process)
                return process

            def wait_ready(url, expected):
                import time
                for _ in range(150):
                    try:
                        if httpx.get(url, timeout=1).status_code == expected:
                            return
                    except httpx.HTTPError:
                        pass
                    time.sleep(.1)
                self.fail("测试服务未就绪")

            try:
                start(["-m", "server.terminal_service"])
                wait_ready(f"http://127.0.0.1:{backend_port}/internal/health", 403)
                start(["scripts/e2e/launch_test_hub.py", str(work), str(hub_port)])
                wait_ready(f"http://127.0.0.1:{hub_port}/api/auth/status", 200)
                origin = f"http://127.0.0.1:{hub_port}"
                admin = httpx.Client(base_url=origin, headers={"Origin": origin})
                mate = httpx.Client(base_url=origin, headers={"Origin": origin})
                guest = httpx.Client(base_url=origin, headers={"Origin": origin})
                admin.post("/api/auth/login", json={"username": "lihan", "password": PASSWORD}).raise_for_status()
                login = mate.post("/api/auth/login", json={"username": "mate", "password": PASSWORD})
                self.assertEqual(login.json()["role"], "terminal")
                guest.post("/api/auth/login", json={"username": "guest", "password": PASSWORD}).raise_for_status()
                status = mate.get("/api/auth/status").json()
                self.assertTrue(status["terminal"])
                self.assertEqual(status["role"], "terminal")

                self.assertEqual(status["terminal_permissions"], ["home_files", "prompt_voice", "html_relay"])
                for path in ("/files/documents", "/settings/html-relay"):
                    self.assertIn(mate.get(path).status_code, (200, 307, 308))
                self.assertEqual(mate.get("/prompt/api/asr-settings").status_code, 403)
                self.assertEqual(set(mate.get("/prompt/api/asr/availability").json()), {"local_asr"})
                self.assertEqual(mate.post("/prompt/api/asr/realtime", content=b"").status_code, 200)
                self.assertEqual(guest.post("/prompt/api/asr/realtime", content=b"").status_code, 403)
                # 转英文对终端账号开放（空内容在调用模型前被拒绝），普通账号没有终端页，不开放
                self.assertEqual(mate.post("/prompt/api/translate", json={"content": ""}).status_code, 400)
                self.assertEqual(mate.post("/prompt/api/polish", json={"content": "x", "level": "light"}).status_code, 403)
                self.assertEqual(guest.post("/prompt/api/translate", json={"content": ""}).status_code, 403)

                # 上传、轮换和管理只影响本人
                relay = "/api/html-relay"
                key = mate.get(relay).json()["api_key"]
                admin_key = admin.get(relay).json()["api_key"]
                self.assertNotEqual(key, admin_key)
                self.assertEqual(mate.put(relay + "/settings", json={}).status_code, 403)
                headers = {"Authorization": "Bearer " + key}
                page = mate.post(relay + "/publish", headers=headers, content=b"<p>hello</p>").json()
                self.assertEqual(admin.get(relay).json()["pages"], [])
                self.assertEqual(mate.get(relay).json()["pages"][0]["id"], page["id"])
                self.assertEqual(admin.delete(relay + "/pages/" + page["id"]).status_code, 404)
                self.assertEqual(admin.post(relay + "/publish?id=" + page["id"], content=b"changed",
                                            headers={"Authorization": "Bearer " + admin_key}).status_code, 404)
                self.assertEqual(mate.post(relay + "/rotate-key").status_code, 200)
                self.assertEqual(mate.post(relay + "/publish", headers=headers, content=b"x").status_code, 401)
                self.assertEqual(mate.delete(relay + "/pages/" + page["id"]).status_code, 200)

                # 会话按账号隔离
                admin_sid = admin.post("/api/terminal/sessions", json={"title": "管理员"}).json()["session"]["id"]
                mate_sid = mate.post("/api/terminal/sessions", json={"title": "师姐"}).json()["session"]["id"]
                self.assertEqual([s["id"] for s in mate.get("/api/terminal/sessions").json()["sessions"]], [mate_sid])
                self.assertEqual([s["id"] for s in admin.get("/api/terminal/sessions").json()["sessions"]], [admin_sid])
                self.assertEqual(mate.patch(f"/api/terminal/sessions/{admin_sid}", json={"title": "x"}).status_code, 404)
                self.assertEqual(mate.delete(f"/api/terminal/sessions/{admin_sid}").status_code, 404)
                self.assertEqual(admin.get("/api/terminal/sessions").json()["sessions"][0]["title"], "管理员")
                self.assertEqual(guest.get("/api/terminal/sessions").status_code, 403)

                cookie = "; ".join(f"{k}={v}" for k, v in mate.cookies.items())

                async def socket_code(sid):
                    async with connect(f"ws://127.0.0.1:{hub_port}/api/terminal/sessions/{sid}/ws", origin=origin, additional_headers={"Cookie": cookie}) as ws:
                        with self.assertRaises(ConnectionClosed) as ctx:
                            async with asyncio.timeout(10):
                                while True:
                                    await ws.recv()
                        return ctx.exception.rcvd.code

                self.assertEqual(asyncio.run(socket_code(admin_sid)), 4404)

                async def own_socket():
                    async with connect(f"ws://127.0.0.1:{hub_port}/api/terminal/sessions/{mate_sid}/ws", origin=origin, additional_headers={"Cookie": cookie}) as ws:
                        await ws.send(json.dumps({"type": "input", "data": "printf 'MATE_%s' ok\n"}))
                        output = b""
                        async with asyncio.timeout(10):
                            while b"MATE_ok" not in output:
                                message = await ws.recv()
                                if isinstance(message, bytes):
                                    output += message

                asyncio.run(own_socket())

                # 命令组按账号保存，可一键运行
                group = mate.post("/api/terminal/commands", json={"name": "师姐命令", "commands": ["echo hi"]}).json()["command"]
                self.assertEqual(admin.get("/api/terminal/commands").json()["commands"], [])
                run_sid = mate.post(f"/api/terminal/commands/{group['id']}/run").json()["session"]["id"]
                self.assertEqual(len(mate.get("/api/terminal/sessions").json()["sessions"]), 2)

                # 终端账号的权限边界
                for path in ["/api/users", "/api/terminal/notify/settings", "/api/file-manager/settings", "/api/chat-room/messages", "/prompt/api/prompts"]:
                    self.assertEqual(mate.get(path).status_code, 403, path)
                self.assertEqual(mate.get("/chat-lobby", headers={"Accept": "text/html"}).headers.get("location"), "/terminal")
                self.assertEqual(mate.get("/api/gpu-monitor/config").status_code, 200)
                self.assertEqual(guest.get("/api/gpu-monitor/config").status_code, 403)
                self.assertEqual(mate.delete("/gpu-monitor/proxy/api/dashboards/uid/x").status_code, 403)

                # 只读文件接口限定在家目录内
                settings = mate.get("/api/my-files/settings").json()
                self.assertEqual(settings["roots"], [str(Path.home().resolve())])
                self.assertEqual(mate.get("/api/my-files/directory", params={"path": "../"}).status_code, 422)
                self.assertEqual(mate.get("/api/my-files/directory").status_code, 200)
                self.assertEqual(admin.get("/api/my-files/settings").status_code, 403)
                self.assertEqual(guest.get("/api/my-files/settings").status_code, 403)

                # 管理员不能把账号绑定到 Hub 自身用户或系统用户
                self.assertEqual(admin.put("/api/users/guest/terminal", json={"linux_user": getpass.getuser()}).status_code, 400)
                self.assertEqual(admin.put("/api/users/guest/terminal", json={"linux_user": "root"}).status_code, 400)
                self.assertEqual(admin.put("/api/users/lihan/terminal", json={"linux_user": "nobody"}).status_code, 400)
                users = {user["username"]: user for user in admin.get("/api/users").json()["users"]}
                self.assertEqual(users["mate"]["role"], "terminal")
                self.assertEqual(users["guest"]["role"], "regular")

                # 解除绑定：会话结束、原登录失效
                admin.put("/api/users/mate/terminal", json={"linux_user": ""}).raise_for_status()
                self.assertEqual([s["id"] for s in admin.get("/api/terminal/sessions").json()["sessions"]], [admin_sid])
                self.assertEqual(mate.get("/api/terminal/sessions").status_code, 401)
                self.assertNotIn(run_sid, json.dumps(admin.get("/api/terminal/sessions").json()))
                admin.delete(f"/api/terminal/sessions/{admin_sid}").raise_for_status()
            finally:
                for process in reversed(processes):
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()


if __name__ == "__main__":
    unittest.main()
