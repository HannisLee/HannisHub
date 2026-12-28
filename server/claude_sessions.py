"""Claude 对话：从 GPU 服务器增量采集 Claude Code 会话，提供列表、阅读、归档与发送。

两台服务器的 /home 是同一个 NFS，会话文件只需从任意一台读取；进程状态则要分别核验。
展示事件按会话保存在 data/claude_sessions/<会话 ID>.jsonl，索引与归档状态保存在 SQLite。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import auth, database

LOGGER = logging.getLogger("hannishub.claude")
REMOTE_SCRIPT = Path(__file__).with_name("claude_remote.py")
# 顺序即读取会话文件的优先级，前一台不可用时换下一台
HOSTS: list[dict[str, str]] = [
    {"id": "38", "alias": "ISLAB-38", "label": "38 服务器"},
    {"id": "40", "alias": "ISLAB-40", "label": "40 服务器"},
]
ACTIVE_INTERVAL = 4.0  # 页面打开时
IDLE_INTERVAL = 300.0  # 无人查看时
VIEWER_TTL = 30.0
PAGE_EVENTS = 200
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def data_dir() -> Path:
    """事件文件目录跟随数据库位置，测试使用临时库时不会写入线上 data/。"""
    return database.db_path().parent / "claude_sessions"


def call_remote(alias: str, request: dict[str, Any], timeout: float = 120) -> dict[str, Any]:
    """把脚本和请求经标准输入交给远端 python3，请求内容不出现在命令行中。"""
    source = f"import json\nREQ = json.loads({json.dumps(json.dumps(request))})\n" + REMOTE_SCRIPT.read_text()
    control = Path(tempfile.gettempdir()) / f"hannishub-ssh-{os.getuid()}"
    control.mkdir(mode=0o700, exist_ok=True)
    command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "ServerAliveInterval=10",
               "-o", "ControlMaster=auto", "-o", f"ControlPath={control}/%C", "-o", "ControlPersist=120",
               alias, "python3 -"]
    try:
        # 复用连接的后台主进程会继承 stderr，写入文件而不是管道，避免等待它退出
        with tempfile.TemporaryFile() as stderr:
            done = subprocess.run(command, input=source.encode(), stdout=subprocess.PIPE, stderr=stderr, timeout=timeout)
            stderr.seek(0)
            message = stderr.read().decode("utf-8", "replace").strip()
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("连接或读取超时") from exc
    except OSError as exc:
        raise RuntimeError(f"无法执行 ssh：{exc}") from exc
    if done.returncode:
        raise RuntimeError((message.splitlines() or ["SSH 连接失败"])[-1][:300])
    try:
        return json.loads(done.stdout)
    except ValueError as exc:
        raise RuntimeError("服务器返回了无法解析的内容") from exc


def _timestamp(value: str | None) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None
    except ValueError:
        return None


class Store:
    """采集状态。进程状态只在内存中，Hub 重启后首次同步即可恢复。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.hosts: dict[str, dict[str, Any]] = {}
        self.present: set[str] | None = None
        self.last_sync = 0.0
        self.last_view = 0.0
        self.loading = True
        self.wake: asyncio.Event | None = None

    # ---------- 同步 ----------

    def sync(self) -> bool:
        """执行一轮同步，返回是否还有未读完的内容。"""
        with self.lock:
            with database.connect() as conn:
                known = {row["id"]: [row["offset"], row["anchor"]]
                         for row in conn.execute("SELECT id,offset,anchor FROM claude_sessions WHERE owner=?",
                                                 (auth.ADMIN_USERNAME,))}

            def pull(host: dict[str, str], files: bool) -> dict[str, Any] | None:
                try:
                    result = call_remote(host["alias"], {"action": "sync", "files": files, "known": known if files else {}})
                    self.hosts[host["id"]] = {"error": "", "live": result["live"], "runs": result["runs"]}
                    return result
                except (RuntimeError, KeyError) as exc:
                    previous = self.hosts.get(host["id"], {"live": [], "runs": []})
                    self.hosts[host["id"]] = {**previous, "error": str(exc)}
                    return None

            with ThreadPoolExecutor(len(HOSTS)) as pool:
                results = list(pool.map(lambda pair: pull(pair[1], pair[0] == 0), enumerate(HOSTS)))
            source = results[0]
            if source is None:
                for host in HOSTS[1:]:
                    source = None if self.hosts[host["id"]]["error"] else pull(host, True)
                    if source is not None:
                        break
            if source is None or "files" not in source:
                return False
            for item in source["files"]:
                self._store(item)
            self.present = set(source["ids"])
            self.last_sync = time.time()
            self.loading = bool(source["more"])
            return self.loading

    def _store(self, item: dict[str, Any]) -> None:
        sid, meta = item["id"], item["meta"]
        if not UUID.fullmatch(sid):
            return
        folder = data_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / f"{sid}.jsonl"
        with database.connect() as conn:
            row = conn.execute("SELECT * FROM claude_sessions WHERE owner=? AND id=?",
                               (auth.ADMIN_USERNAME, sid)).fetchone()
        old: dict[str, Any] = dict(row) if row else {"revision": 0, "archived": 0, "size": 0}
        if item["reset"]:
            old = {"revision": old["revision"] + 1, "archived": old["archived"], "size": 0}
        lines = b"".join(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
                         for event in item["events"])
        # 先按索引中的长度截断，再追加：上次写到一半时异常退出也不会重复或损坏
        with open(path, "r+b" if path.exists() else "w+b") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.truncate(old["size"])
            handle.seek(old["size"])
            handle.write(lines)
        first = old.get("first_prompt") or next((e["x"][:200] for e in item["events"] if e["k"] == "user"), "")
        values = {
            "offset": item["offset"], "anchor": item["anchor"], "size": old["size"] + len(lines),
            "revision": old["revision"], "archived": old["archived"], "first_prompt": first,
            "cwd": old.get("cwd") or meta.get("cwd") or "",
            "root": old.get("root") or meta.get("root") or "",
            "custom_title": meta.get("custom_title", old.get("custom_title") or ""),
            "ai_title": meta.get("ai_title") or old.get("ai_title") or "",
            "model": meta.get("model") or old.get("model") or "",
            "parents": json.dumps(meta["parents"]) if "parents" in meta else old.get("parents") or "[]",
            "created": old.get("created") or _timestamp(meta.get("created")),
            "updated": _timestamp(meta.get("updated")) or old.get("updated"),
        }
        columns = ",".join(values)
        with database.connect() as conn:
            conn.execute(f"INSERT OR REPLACE INTO claude_sessions(owner,id,{columns}) "
                         f"VALUES(?,?,{','.join('?' * len(values))})",
                         (auth.ADMIN_USERNAME, sid, *values.values()))

    async def loop(self) -> None:
        """后台同步：有人查看时高频，平时低频；首次采集分批连续执行。"""
        self.wake = asyncio.Event()
        while True:
            more = False
            try:
                more = await asyncio.to_thread(self.sync)
            except Exception:
                LOGGER.exception("Claude 对话同步失败")
            if more:
                continue
            self.wake.clear()
            interval = ACTIVE_INTERVAL if time.time() - self.last_view < VIEWER_TTL else IDLE_INTERVAL
            try:
                await asyncio.wait_for(self.wake.wait(), interval)
            except asyncio.TimeoutError:
                pass

    def viewed(self) -> None:
        idle = time.time() - self.last_view >= VIEWER_TTL
        self.last_view = time.time()
        if idle and self.wake:
            self.wake.set()

    # ---------- 状态 ----------

    def states(self) -> dict[str, dict[str, Any]]:
        """合并各服务器的进程登记，得到每个会话的状态。"""
        best: dict[str, tuple[tuple[bool, float], dict[str, Any]]] = {}
        for host in HOSTS:
            info = self.hosts.get(host["id"])
            if not info:
                continue
            for item in info["live"]:
                status = "done"
                if item["status"] == "waiting":
                    status = "waiting" if item["alive"] else "interrupted"
                elif item["status"] not in (None, "idle"):
                    status = "running" if item["alive"] else "interrupted"
                self._pick(best, item["id"], item["alive"], item["updated"],
                           {"status": status, "host": host["id"], "open": item["alive"], "own": False, "error": ""})
            for run in info["runs"]:
                error = run.get("error", "")
                status = "running" if run["alive"] else "stopped" if error == "已手动停止" else "error" if error else "done"
                # Hub 自己的运行最清楚结果：同时存在客户端登记时略微优先
                self._pick(best, run["id"], run["alive"], run["started"] + (1e9 if run["alive"] else 0),
                           {"status": status, "host": host["id"], "open": run["alive"], "own": run["alive"], "error": error})
        return {key: value for key, (_, value) in best.items()}

    @staticmethod
    def _pick(best: dict, key: str, alive: bool, when: float, value: dict[str, Any]) -> None:
        rank = (alive, when)
        if key and (key not in best or rank > best[key][0]):
            best[key] = (rank, {**value, "when": when})


store = Store()


def _rows() -> dict[str, dict[str, Any]]:
    with database.connect() as conn:
        return {row["id"]: dict(row) for row in conn.execute(
            "SELECT * FROM claude_sessions WHERE owner=? AND size>0", (auth.ADMIN_USERNAME,))}


def resolve_parents(rows: dict[str, dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """为每个会话选出仍存在的最近父级；缺少派生记录的旧会话按相同的首条消息归组。"""
    parents: dict[str, tuple[str, str]] = {}
    roots: dict[str, list[str]] = {}
    for sid, row in rows.items():
        if row["root"]:
            roots.setdefault(row["root"], []).append(sid)

    def loops(child: str, parent: str) -> bool:
        while parent in parents:
            parent = parents[parent][0]
            if parent == child:
                return True
        return parent == child

    for sid in sorted(rows):
        candidates = json.loads(rows[sid]["parents"])
        for parent, _ in candidates:
            if parent in rows and not loops(sid, parent):
                # 分叉时客户端会同时记录 fork 与 launch，只有 launch 才是由父对话启动的子任务
                forked = any(pid == parent and via != "launch" for pid, via in candidates)
                parents[sid] = (parent, "fork" if forked else "launch")
                break
    for group in roots.values():
        # 同一首条消息说明内容复制自同一源头，内容最少的作为父级
        top = min((sid for sid in group if sid not in parents), key=lambda sid: (rows[sid]["size"], sid), default=None)
        for sid in group:
            if top and sid != top and sid not in parents and not loops(sid, top):
                parents[sid] = (top, "fork")
    return parents


def _summary(row: dict[str, Any], state: dict[str, Any] | None, parent: tuple[str, str] | None) -> dict[str, Any]:
    state = state or {"status": "done", "host": "", "open": False, "own": False, "error": "", "when": 0}
    status, updated = state["status"], row["updated"] or row["created"] or 0
    # 异常退出之后对话又有了新内容，说明已在别处继续，不再显示旧的中断状态
    if status in ("interrupted", "error", "stopped") and updated > state["when"] + 3600:
        status = "done"
    return {
        "id": row["id"], "title": (row["custom_title"] or row["ai_title"] or row["first_prompt"] or "未命名对话").strip()[:200],
        "cwd": row["cwd"], "model": row["model"], "created": row["created"], "updated": updated,
        "archived": bool(row["archived"]), "status": status, "host": state["host"], "open": state["open"],
        "own": state["own"], "error": state["error"] if status == "error" else "",
        "parent": parent[0] if parent else None, "relation": parent[1] if parent else None,
    }


def snapshot() -> dict[str, Any]:
    rows = _rows()
    states, parents = store.states(), resolve_parents(rows)
    return {
        "sessions": [_summary(row, states.get(sid), parents.get(sid)) for sid, row in rows.items()],
        "hosts": [{"id": h["id"], "label": h["label"], "error": store.hosts.get(h["id"], {}).get("error", "")} for h in HOSTS],
        "synced": store.last_sync, "loading": store.loading,
    }


def read_events(path: Path, size: int, before: int | None, after: int | None) -> dict[str, Any]:
    """按字节位置分页：默认取末尾一页，before 向前翻，after 取新增。"""
    if after is not None:
        start, lines, position = min(after, size), [], min(after, size)
        with open(path, "rb") as handle:
            handle.seek(start)
            while position < size and len(lines) < PAGE_EVENTS * 3:
                line = handle.readline()
                position += len(line)
                lines.append(line)
        end = position
    else:
        end = min(size if before is None else before, size)
        start, data = end, b""
        with open(path, "rb") as handle:
            while start > 0 and data.count(b"\n") <= PAGE_EVENTS:
                step = min(256 * 1024, start)
                start -= step
                handle.seek(start)
                data = handle.read(step) + data
        lines = data.splitlines(keepends=True)
        if start > 0:  # 首行可能不完整，留给上一页
            start += len(lines.pop(0))
        for line in lines[:-PAGE_EVENTS]:
            start += len(line)
        lines = lines[-PAGE_EVENTS:]
    return {"events": [json.loads(line) for line in lines if line.strip()], "start": start, "end": end}


def _get(sid: str) -> dict[str, Any]:
    row = _rows().get(sid)
    if row is None:
        raise HTTPException(404, "对话不存在")
    return row


# ---------- 接口 ----------

def require_admin(request: Request) -> None:
    if not auth.is_terminal_admin(auth.current_username(request.session)):
        raise HTTPException(403, "Claude 对话仅对管理员开放")


router = APIRouter(prefix="/api/claude", dependencies=[Depends(require_admin)])


class Archive(BaseModel):
    archived: bool


class Message(BaseModel):
    prompt: str = Field(min_length=1, max_length=200_000)
    host: str
    mode: Literal["", "plan", "acceptEdits", "auto"] = ""
    model: Literal["", "fable", "opus", "sonnet", "haiku"] = ""
    session: str | None = None  # 继续已有对话；为空时在 cwd 新建
    fork: bool = False
    cwd: str = Field(default="", max_length=1000)


@router.get("/sessions")
def list_sessions() -> dict[str, Any]:
    store.viewed()
    return snapshot()


@router.get("/sessions/{sid}/events")
def session_events(sid: str, before: int | None = None, after: int | None = None) -> dict[str, Any]:
    if any(value is not None and value < 0 for value in (before, after)):
        raise HTTPException(400, "位置无效")
    row = _get(sid)
    return {**read_events(data_dir() / f"{sid}.jsonl", row["size"], before, after), "revision": row["revision"]}


@router.put("/sessions/{sid}/archive")
def archive_session(sid: str, payload: Archive) -> dict[str, Any]:
    """归档或恢复，连同其下全部子对话。"""
    rows = _rows()
    if sid not in rows:
        raise HTTPException(404, "对话不存在")
    children: dict[str, list[str]] = {}
    for child, (parent, _) in resolve_parents(rows).items():
        children.setdefault(parent, []).append(child)
    targets, queue = [], [sid]
    while queue:
        targets.append(queue.pop())
        queue.extend(children.get(targets[-1], []))
    with database.transaction() as conn:
        conn.executemany("UPDATE claude_sessions SET archived=? WHERE owner=? AND id=?",
                         [(int(payload.archived), auth.ADMIN_USERNAME, target) for target in targets])
    return {"ids": targets, "archived": payload.archived}


def _host(host_id: str) -> dict[str, str]:
    for host in HOSTS:
        if host["id"] == host_id:
            return host
    raise HTTPException(400, "服务器无效")


_send_lock = threading.Lock()


@router.post("/messages")
def send_message(payload: Message) -> dict[str, Any]:
    """新建对话、继续对话，或从已有对话分叉后继续。"""
    host, prompt = _host(payload.host), payload.prompt.strip()
    if not prompt:
        raise HTTPException(400, "请输入内容")
    request: dict[str, Any] = {"action": "start", "prompt": prompt, "mode": payload.mode, "model": payload.model}
    with _send_lock:
        if payload.session:
            row = _get(payload.session)
            store.sync()  # 以最新状态判断，避免两个客户端同时写同一对话
            state = store.states().get(payload.session, {})
            if store.present is not None and payload.session not in store.present:
                raise HTTPException(409, "服务器上的原对话已被清理，只能查看")
            if not payload.fork:
                if state.get("status") in ("running", "waiting"):
                    raise HTTPException(409, "对话正在执行，请等它完成，或分叉后继续")
                if state.get("open"):
                    raise HTTPException(409, "对话仍在 Claude 客户端中打开，直接发送会造成两边内容不一致，请分叉后继续")
                failed = [h["label"] for h in HOSTS if store.hosts.get(h["id"], {}).get("error")]
                if failed:
                    raise HTTPException(409, f"连不上{'、'.join(failed)}，无法确认对话是否正在执行，可以分叉后继续")
            request["cwd"] = row["cwd"]
            if payload.fork:
                request.update(id=str(uuid.uuid4()), fork_from=payload.session)
            else:
                request.update(id=payload.session, resume=True)
        else:
            cwd = payload.cwd.strip()
            if not cwd.startswith(("/", "~/")):
                raise HTTPException(400, "请填写项目目录的完整路径")
            request.update(id=str(uuid.uuid4()), cwd=cwd)
        try:
            result = call_remote(host["alias"], request, timeout=30)
        except RuntimeError as exc:
            raise HTTPException(502, f"{host['label']}：{exc}") from exc
        if result.get("error"):
            raise HTTPException(409, result["error"])
        if payload.session and not payload.fork:
            with database.connect() as conn:
                conn.execute("UPDATE claude_sessions SET archived=0 WHERE owner=? AND id=?",
                             (auth.ADMIN_USERNAME, payload.session))
        store.sync()
    return {"id": request["id"]}


@router.post("/sessions/{sid}/stop")
def stop_session(sid: str) -> dict[str, Any]:
    state = store.states().get(sid)
    if not UUID.fullmatch(sid) or not state or not state["own"]:
        raise HTTPException(409, "只能停止从本页面启动的对话")
    try:
        result = call_remote(_host(state["host"])["alias"], {"action": "stop", "id": sid}, timeout=30)
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    if result.get("error"):
        raise HTTPException(409, result["error"])
    store.sync()
    return {"ok": True}
