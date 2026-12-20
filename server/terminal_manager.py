"""网页终端组件：在独立后台进程内管理常驻 PTY shell 会话。

- 会话与浏览器连接解耦：WebSocket 断开不结束 shell，重新连接时回放输出缓冲。
- 多个连接可同时接入同一会话，输出同步广播，任意连接都能输入。
- 生命周期：默认不自动空闲回收，会话长期保留直到手动关闭、shell 自行退出或终端后台重启；若配置正数空闲时限，则键盘输入、调整尺寸、新连接接入视为“操作”，超时后自动释放。
- 会话只保存在内存，独立终端后台重启时全部结束，Hub 重启不影响。
- 会话按归属账号（owner）隔离；终端账号的 shell 通过 `sudo -n -u <Linux 用户> -i` 以其绑定的 Linux 用户身份运行，
  需要 sudoers 中存在「后台用户可免密切换到该用户」的定向规则。
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import pwd
import signal
import struct
import subprocess
import sys
import termios
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException, WebSocket
import httpx

from server.terminal_notify import OscNotification, OscNotificationParser, notify_hook_token

# 模块位于子目录，ROOT_DIR 指向项目根目录
ROOT_DIR = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT_DIR / "settings.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "admins": None,  # None 表示最早创建的用户
    "idle_timeout_hours": 0,  # 0 或 None 表示关闭空闲自动回收，会话长期保留
    "max_sessions": 10,
    "shell": None,  # None 表示使用 $SHELL，回退 /bin/bash
    "scrollback_kb": 512,
}
REAPER_INTERVAL_SECONDS = 60
READ_CHUNK = 65536
# 输入写入 PTY 的单次块大小，以及尚未被 shell 读走的输入积压上限（防止异常客户端撑爆内存）
WRITE_CHUNK = 4096
MAX_PENDING_INPUT = 16 * 1024 * 1024
MAX_TITLE_CHARS = 40
CLOSE_RELEASED = 4000
CLOSE_NOT_FOUND = 4404


def load_config() -> dict[str, Any]:
    """读取根 settings.json 中的 terminal 段，缺失字段使用默认值。"""
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    section = data.get("terminal") if isinstance(data, dict) else None
    config = dict(DEFAULT_CONFIG)
    if isinstance(section, dict):
        config.update({key: value for key, value in section.items() if key in DEFAULT_CONFIG})
    # 允许环境变量覆盖空闲时限，便于临时实例测试回收
    override = os.environ.get("HANNISHUB_TERMINAL_IDLE_SECONDS")
    if override:
        try:
            config["idle_timeout_hours"] = float(override) / 3600
        except ValueError:
            pass
    return config


def idle_timeout_seconds() -> float:
    raw = load_config().get("idle_timeout_hours")
    if raw is None:
        return 0.0
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if hours <= 0:
        return 0.0
    return max(1.0, hours * 3600)


# sudo 会另起子进程运行 shell，子 shell 不是会话首进程，无法自行取得控制终端，作业控制与 Ctrl+C 会失效；
# 因此先由会话首进程把 PTY 设为控制终端，再原地替换为 sudo（不用 preexec_fn，避免多线程进程 fork 后死锁）
ACQUIRE_TTY = "import fcntl, os, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); os.execvp(sys.argv[1], sys.argv[1:])"


def _current_user() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return ""


def _shell_command(linux_user: str | None = None) -> list[str]:
    if linux_user and linux_user != _current_user():
        # 以目标用户的登录 shell 运行：sudo -i 会重置环境并进入其家目录；-n 保证缺少免密规则时立即失败而不是卡在密码提示
        return [sys.executable, "-I", "-c", ACQUIRE_TTY, "sudo", "-n", "-u", linux_user, "-i"]
    configured = load_config().get("shell")
    shell = str(Path(str(configured)).expanduser()) if configured else os.environ.get("SHELL") or "/bin/bash"
    if not os.access(shell, os.X_OK):
        shell = "/bin/bash"
    return [shell, "-l"]


class TerminalSession:
    """一个 PTY shell 会话及其所有接入的 WebSocket 连接。"""

    def __init__(self, title: str, owner: str, linux_user: str | None = None):
        self.id = uuid.uuid4().hex[:12]
        self.title = title
        self.owner = owner
        self.linux_user = linux_user or None
        self.created_at = time.time()
        self.last_active = self.created_at
        self.cols = 120
        self.rows = 32
        # 每个连接一个发送队列，保证输出按顺序送达；None 表示结束
        self.clients: dict[WebSocket, asyncio.Queue[bytes | str | None]] = {}
        self.scrollback = bytearray()
        self.scrollback_limit = max(64, int(load_config().get("scrollback_kb") or 512)) * 1024
        self.closed = False
        self._loop = asyncio.get_running_loop()
        # 待写入 PTY 的输入；大段粘贴时 PTY 输入缓冲会写满，剩余部分等可写事件再继续
        self._pending_input = bytearray()
        self._writer_registered = False
        # 实时解析 PTY 输出中的 OSC 9 / 777 / 99 通知序列（无浏览器连接时也持续生效）
        self._osc_parser = OscNotificationParser()
        self._notify_tasks: set[asyncio.Task[Any]] = set()

        master_fd, slave_fd = os.openpty()
        self._set_winsize(slave_fd, self.rows, self.cols)
        env = dict(os.environ)
        env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor", "HANNISHUB_TERMINAL": self.id})
        try:
            self.process = subprocess.Popen(
                _shell_command(self.linux_user),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=str(Path.home()),
                env=env,
                start_new_session=True,
                close_fds=True,
            )
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            raise
        os.close(slave_fd)
        self.master_fd = master_fd
        os.set_blocking(master_fd, False)
        self._loop.add_reader(master_fd, self._on_readable)

    @staticmethod
    def _set_winsize(fd: int, rows: int, cols: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def touch(self) -> None:
        self.last_active = time.time()

    def info(self) -> dict[str, Any]:
        timeout = idle_timeout_seconds()
        return {
            "id": self.id,
            "title": self.title,
            "pid": self.process.pid,
            "created_at": self.created_at,
            "last_active": self.last_active,
            "expires_in": max(0, int(self.last_active + timeout - time.time())) if timeout > 0 else None,
            "clients": len(self.clients),
        }

    # ---------- 输出 ----------

    def _on_readable(self) -> None:
        try:
            data = os.read(self.master_fd, READ_CHUNK)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            # shell 已退出（EIO / EOF）
            self._loop.create_task(manager.close(self.id, reason="exit"))
            return
        self.scrollback += data
        overflow = len(self.scrollback) - self.scrollback_limit
        if overflow > 0:
            del self.scrollback[:overflow]
        for queue in self.clients.values():
            # 连接长时间读不动时断开它，避免积压无限增长；浏览器会自动重连并回放
            if queue.qsize() > 4096:
                queue.put_nowait(None)
                continue
            queue.put_nowait(data)
        if self.linux_user:
            # 终端账号的任务通知会广播给管理员，暂不上报
            return
        events = self._osc_parser.feed(data)
        for item in events:
            task = self._loop.create_task(self._report_osc_notification(item))
            self._notify_tasks.add(task)
            task.add_done_callback(self._notify_tasks.discard)

    async def _report_osc_notification(self, item: OscNotification) -> None:
        """将终端输出中捕获到的 OSC 通知上报给本机 Hub，不阻塞 PTY 读写。"""
        try:
            hub_url = os.environ.get("HANNISHUB_HUB_URL", "http://127.0.0.1:8081").rstrip("/")
            token = notify_hook_token()
            payload = {
                "session_id": self.id,
                "session_title": self.title,
                "tool": item.tool,
                "event": item.event,
                "summary": f"{item.title}：{item.body}" if item.title else item.body,
                "detail": item.detail,
            }
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                await client.post(
                    f"{hub_url}/api/terminal/notify/hook",
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                )
        except Exception:
            pass

    # ---------- 输入 ----------

    def write(self, data: str) -> None:
        """追加输入并尽量立即写入；写不完的部分交给事件循环的可写回调，绝不阻塞事件循环。

        旧实现在 PTY 输入缓冲写满时 sleep 重试，会卡住整个事件循环，shell 的回显输出无人读取，
        shell 写输出被阻塞后又不再读取输入，形成死锁——大段粘贴时整个 Hub 失去响应。
        """
        if self.closed or not data:
            return
        self.touch()
        payload = data.encode("utf-8", errors="replace")
        if len(self._pending_input) + len(payload) > MAX_PENDING_INPUT:
            # shell 长时间不读输入（例如被挂起）时丢弃本次输入，避免内存无限增长
            return
        self._pending_input += payload
        self._flush_input()

    def _flush_input(self) -> None:
        while self._pending_input and not self.closed:
            try:
                written = os.write(self.master_fd, self._pending_input[:WRITE_CHUNK])
            except BlockingIOError:
                break
            except OSError:
                self._pending_input.clear()
                break
            del self._pending_input[:written]
        if self._pending_input and not self.closed:
            if not self._writer_registered:
                self._loop.add_writer(self.master_fd, self._flush_input)
                self._writer_registered = True
        elif self._writer_registered:
            self._stop_writer()

    def _stop_writer(self) -> None:
        if self._writer_registered:
            self._writer_registered = False
            try:
                self._loop.remove_writer(self.master_fd)
            except Exception:
                pass

    def resize(self, cols: int, rows: int) -> None:
        if self.closed:
            return
        cols = min(max(int(cols), 10), 1000)
        rows = min(max(int(rows), 4), 500)
        self.touch()
        if (cols, rows) == (self.cols, self.rows):
            return
        self.cols, self.rows = cols, rows
        try:
            self._set_winsize(self.master_fd, rows, cols)
        except OSError:
            pass

    # ---------- 释放 ----------

    async def terminate(self, reason: str) -> None:
        if self.closed:
            return
        self.closed = True
        self._stop_writer()
        self._pending_input.clear()
        try:
            self._loop.remove_reader(self.master_fd)
        except Exception:
            pass
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGHUP)
            except ProcessLookupError:
                pass
            for _ in range(30):
                if self.process.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            if self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.close(self.master_fd)
        except OSError:
            pass
        message = json.dumps({"type": reason}, ensure_ascii=False)
        for queue in self.clients.values():
            queue.put_nowait(message)
            queue.put_nowait(None)


class TerminalManager:
    """内存中的终端会话表与空闲回收。"""

    def __init__(self) -> None:
        self.sessions: dict[str, TerminalSession] = {}
        self._counter = 0

    def list(self, owner: str | None = None) -> list[dict[str, Any]]:
        """列出会话；指定 owner 时只返回该账号的会话（不指定仅供内部通知解析使用）。"""
        items = [session for session in self.sessions.values() if owner is None or session.owner == owner]
        return [session.info() for session in sorted(items, key=lambda item: item.created_at)]

    def get(self, session_id: str, owner: str | None = None) -> TerminalSession:
        session = self.sessions.get(session_id)
        if not session or session.closed or (owner is not None and session.owner != owner):
            raise HTTPException(status_code=404, detail="终端不存在或已释放")
        return session

    def create(self, owner: str, title: str | None = None, linux_user: str | None = None) -> dict[str, Any]:
        # 会话上限按账号计算，避免终端账号占满管理员的名额
        limit = int(load_config().get("max_sessions") or 10)
        if sum(1 for session in self.sessions.values() if session.owner == owner) >= limit:
            raise HTTPException(status_code=409, detail=f"最多同时保留 {limit} 个终端，请先关闭不用的终端")
        self._counter += 1
        name = _clean_title(title) or f"终端 {self._counter}"
        try:
            session = TerminalSession(name, owner, linux_user)
        except OSError as error:
            raise HTTPException(status_code=500, detail=f"无法启动 shell：{error}") from error
        self.sessions[session.id] = session
        return session.info()

    def run(self, owner: str, title: str, commands: list[str], linux_user: str | None = None) -> dict[str, Any]:
        """新建一个终端并立即把命令序列排入 PTY 输入。"""
        info = self.create(owner, title, linux_user)
        session = self.get(info["id"])
        # shell 尚未完成登录初始化时，内核 PTY 输入缓冲会保留这些字节；使用统一的非阻塞写入路径
        session.write("".join(f"{command}\n" for command in commands))
        return info

    def rename(self, session_id: str, title: Any, owner: str | None = None) -> dict[str, Any]:
        session = self.get(session_id, owner)
        name = _clean_title(title)
        if not name:
            raise HTTPException(status_code=400, detail="名称不能为空")
        session.title = name
        return session.info()

    async def close(self, session_id: str, reason: str = "closed", owner: str | None = None) -> bool:
        session = self.sessions.get(session_id)
        if not session or (owner is not None and session.owner != owner):
            return False
        self.sessions.pop(session_id, None)
        await session.terminate(reason)
        return True

    async def close_owner(self, owner: str) -> int:
        """结束某账号的全部会话（账号删除或终端绑定变更时调用）。"""
        targets = [sid for sid, session in self.sessions.items() if session.owner == owner]
        for session_id in targets:
            await self.close(session_id, reason="closed")
        return len(targets)

    async def reap_idle(self) -> int:
        timeout = idle_timeout_seconds()
        if timeout <= 0:
            return 0
        now = time.time()
        expired = [sid for sid, session in self.sessions.items() if now - session.last_active > timeout]
        for session_id in expired:
            await self.close(session_id, reason="released")
        return len(expired)

    async def reaper_loop(self) -> None:
        interval = REAPER_INTERVAL_SECONDS
        if os.environ.get("HANNISHUB_TERMINAL_IDLE_SECONDS"):
            interval = 1
        while True:
            await asyncio.sleep(interval)
            try:
                await self.reap_idle()
            except Exception:
                pass

    async def shutdown_all(self) -> None:
        for session_id in list(self.sessions):
            await self.close(session_id, reason="released")

    async def attach(self, session_id: str, websocket: WebSocket, owner: str | None = None) -> None:
        """接入一个 WebSocket：回放缓冲，然后循环处理输入，断开时只移除连接。"""
        session = self.sessions.get(session_id)
        if not session or session.closed or (owner is not None and session.owner != owner):
            await websocket.close(code=CLOSE_NOT_FOUND, reason="not_found")
            return
        await websocket.accept()
        session.touch()
        queue: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        if session.scrollback:
            queue.put_nowait(bytes(session.scrollback))
        session.clients[websocket] = queue

        async def sender() -> None:
            while True:
                item = await queue.get()
                if item is None:
                    await websocket.close(code=CLOSE_RELEASED)
                    return
                if isinstance(item, bytes):
                    # 合并积压的输出，减少帧数
                    chunks = [item]
                    while not queue.empty() and isinstance(queue._queue[0], bytes):  # type: ignore[attr-defined]
                        chunks.append(queue.get_nowait())  # type: ignore[arg-type]
                    await websocket.send_bytes(b"".join(chunks))
                else:
                    await websocket.send_text(item)

        send_task = asyncio.create_task(sender())
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                kind = message.get("type")
                if kind == "input" and isinstance(message.get("data"), str):
                    session.write(message["data"])
                elif kind == "resize":
                    try:
                        session.resize(int(message.get("cols")), int(message.get("rows")))
                    except (TypeError, ValueError):
                        continue
        except Exception:
            pass
        finally:
            session.clients.pop(websocket, None)
            send_task.cancel()


def _clean_title(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:MAX_TITLE_CHARS]


manager = TerminalManager()
