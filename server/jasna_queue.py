"""Jasna 持久队列与 import 目录扫描。调度器仅通过私有套接字派发，不终止正在修复的 CLI。"""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field

from core import auth, database
from server import file_manager, jasna_client, jasna_manager


class Batch(BaseModel):
    profile_name: str = ""
    configs: list[dict[str, Any]] = Field(min_length=1)


class Move(BaseModel):
    before: int | None = None  # 移到该等待项之前，为空时移到末尾


# 正在启动的项始终在最前，其次是失败项，等待项按手动顺序排列。
_ORDER = "ORDER BY submitted IS NULL, error IS NULL, COALESCE(position,id), id"


def _ensure_dispatcher() -> None:
    if os.environ.get("HANNISHUB_JASNA_SOCKET") or os.environ.get("HANNISHUB_DB_PATH"):
        return
    try:
        subprocess.run(["systemctl", "--user", "start", "hannishub-jasna-queue.service"],
                       check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, "无法启动 Jasna 队列服务") from exc


def has_pending(owner: str) -> bool:
    with database.connect() as conn:
        return bool(conn.execute("SELECT 1 FROM jasna_queue WHERE owner=? AND error IS NULL LIMIT 1",
                                 (owner,)).fetchone())


def snapshot(owner: str) -> dict:
    with database.connect() as conn:
        rows = conn.execute(f"SELECT id,input,profile,submitted,error FROM jasna_queue WHERE owner=? {_ORDER}",
                            (owner,)).fetchall()
    data = jasna_client.task_request("list", owner)
    data.pop("version", None)
    root = file_manager.jasna_dir("import")
    try:
        while not root.exists() and root != root.parent:
            root = root.parent
        data["disk_free_bytes"] = shutil.disk_usage(root).free
    except OSError:
        data["disk_free_bytes"] = None
    # 启动请求与列表刷新可能交错，同一文件只显示一次。
    data["queue"] = [dict(row) for row in rows if not any(
        t["input"] == row["input"] and (t["status"] == "running" or
        (row["submitted"] is not None and t["created_at"] >= row["submitted"])) for t in data["tasks"]
    )]
    return data


def enqueue(owner: str, batch: Batch) -> dict:
    configs = []
    for raw in batch.configs:
        config = jasna_manager.normalize_config(raw)
        try:
            config = jasna_manager.place_output(config)
            jasna_manager.build_cli_args(config, require_input=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        source = Path(str(config["input"]).strip()).expanduser()
        if not source.is_absolute() or not (source.is_file() or source.is_dir()):
            raise HTTPException(400, "请选择服务器上已存在的文件或目录")
        config["input"] = str(source)
        configs.append(config)
    for config in configs[:-1]:
        config.update(post_export_action="none", post_export_command="")
    # 不持有 SQLite 写锁等待修复进程，后者完成任务时也需要写入同一数据库。
    state = snapshot(owner)
    seen = {row["input"] for row in state["queue"]}
    seen.update(t["input"] for t in state["tasks"] if t["status"] == "running")
    _ensure_dispatcher()
    with database.transaction() as conn:
        seen.update(row["input"] for row in conn.execute("SELECT input FROM jasna_queue WHERE owner=?", (owner,)))
        for config in configs:
            if config["input"] in seen:
                raise HTTPException(409, "所选文件已在队列中，请刷新后重试")
            seen.add(config["input"])
            conn.execute("INSERT INTO jasna_queue(owner,input,profile,config) VALUES(?,?,?,?)",
                         (owner, config["input"], batch.profile_name, json.dumps(config, ensure_ascii=False)))
    return {"added": len(configs)}


def remove(owner: str, item_id: int) -> dict:
    with database.transaction() as conn:
        removed = conn.execute("DELETE FROM jasna_queue WHERE owner=? AND id=? AND submitted IS NULL",
                               (owner, item_id))
        if not removed.rowcount:
            raise HTTPException(409, "任务已开始或已移出队列")
    return {"ok": True}


def move(owner: str, item_id: int, target: Move) -> dict:
    """调整等待项顺序；只在现有排序值之间重新分配，新入队项的编号仍然最大。"""
    with database.transaction() as conn:
        rows = conn.execute(f"SELECT id,config,COALESCE(position,id) AS rank FROM jasna_queue "
                            f"WHERE owner=? AND submitted IS NULL AND error IS NULL {_ORDER}", (owner,)).fetchall()
        old = [row["id"] for row in rows]
        if item_id not in old or (target.before is not None and target.before not in old):
            raise HTTPException(409, "队列已变化，请重新拖动")
        if target.before == item_id:
            return {"ok": True}
        order = [i for i in old if i != item_id]
        order.insert(len(order) if target.before is None else order.index(target.before), item_id)
        for rank, moved in zip([row["rank"] for row in rows], order):
            conn.execute("UPDATE jasna_queue SET position=? WHERE owner=? AND id=?", (rank, owner, moved))
        if order[-1] != old[-1]:
            # 队列结束动作跟随队尾，不能因拖动而丢失或误触发关机。
            configs = {row["id"]: json.loads(row["config"]) for row in rows}
            previous, last = configs[old[-1]], configs[order[-1]]
            last.update(post_export_action=previous.get("post_export_action", "none"),
                        post_export_command=previous.get("post_export_command", ""))
            previous.update(post_export_action="none", post_export_command="")
            for changed in (old[-1], order[-1]):
                conn.execute("UPDATE jasna_queue SET config=? WHERE owner=? AND id=?",
                             (json.dumps(configs[changed], ensure_ascii=False), owner, changed))
    return {"ok": True}


_SETTLE_SECONDS = 20
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
_watched: dict[str, tuple[str, float]] = {}


def _being_written(path: Path) -> bool:
    """借助内核读租约判断是否仍有进程（如 sftp-server）以写方式打开文件。"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
    except OSError as exc:
        return exc.errno == errno.EAGAIN
    finally:
        os.close(fd)
    return False


def scan_imports(owner: str) -> int:
    """把 import 中已传完的新文件按当前生效预设加入队列，同一文件版本只自动入队一次。"""
    folder = file_manager.jasna_dir("import")
    for path in (folder, file_manager.jasna_dir("output")):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with database.connect() as conn:
        seen = dict(conn.execute("SELECT path,signature FROM jasna_imports WHERE owner=?", (owner,)).fetchall())
    now = time.monotonic()
    present, watched, added = set(), {}, 0
    for path in sorted(folder.iterdir()):
        key = str(path)
        present.add(key)
        if (path.name.startswith(".") or path.is_symlink()
                or path.suffix.lower() not in jasna_manager.VIDEO_EXTENSIONS | _IMAGE_EXTENSIONS):
            continue
        try:
            if not path.is_file() or not path.stat().st_size:
                continue
            signature = file_manager.jasna_import_signature(path)
            if seen.get(key) == signature:
                continue
            previous = _watched.get(key)
            watched[key] = previous if previous and previous[0] == signature else (signature, now)
            if now - watched[key][1] < _SETTLE_SECONDS or _being_written(path):
                continue
        except FileNotFoundError:
            continue  # 扫描期间被移走
        _add_import(owner, path, signature)
        added += 1
    _watched.clear()
    _watched.update(watched)
    gone = [(owner, key) for key in seen if key not in present]
    if gone:
        with database.transaction() as conn:
            conn.executemany("DELETE FROM jasna_imports WHERE owner=? AND path=?", gone)
    return added


def _add_import(owner: str, path: Path, signature: str) -> None:
    profiles = jasna_manager.list_profiles(owner)
    profile = next(p for p in profiles["profiles"] if p["name"] == profiles["active"])
    # 自动入队不执行关机等队列结束动作。
    config = {**profile["config"], "input": str(path), "post_export_action": "none", "post_export_command": ""}
    error = None
    try:
        config = jasna_manager.place_output(config)
        jasna_manager.build_cli_args(config, require_input=True)
        if path.suffix.lower() in jasna_manager.VIDEO_EXTENSIONS and not jasna_manager._check_video(path):
            error = "无法读取视频，文件可能没有传完，重新上传后会自动入队"
    except (ValueError, TypeError) as exc:
        error = str(exc)
    with database.transaction() as conn:
        conn.execute("DELETE FROM jasna_queue WHERE owner=? AND input=? AND error IS NOT NULL", (owner, str(path)))
        conn.execute("INSERT OR IGNORE INTO jasna_queue(owner,input,profile,config,error) VALUES(?,?,?,?,?)",
                     (owner, str(path), profile["name"], json.dumps(config, ensure_ascii=False), error))
        conn.execute("INSERT OR REPLACE INTO jasna_imports(owner,path,signature) VALUES(?,?,?)",
                     (owner, str(path), signature))


def dispatch_one(owner: str) -> None:
    """只领取队首；进程重启后按路径及提交时间核对可能已经送达的请求。"""
    with database.connect() as conn:
        item = conn.execute(f"SELECT * FROM jasna_queue WHERE owner=? AND error IS NULL {_ORDER} LIMIT 1",
                            (owner,)).fetchone()
    if not item:
        return
    key = (owner, item["id"])
    state = jasna_client.task_request("list", owner)
    tasks = state["tasks"]
    if item["submitted"] is not None and any(t["input"] == item["input"] and
                                             t["created_at"] >= item["submitted"] for t in tasks):
        with database.transaction() as conn:
            conn.execute("DELETE FROM jasna_queue WHERE owner=? AND id=?", key)
        return
    if any(t["status"] == "running" for t in tasks):
        return
    if item["submitted"] is not None and time.time() - item["submitted"] < 30:
        return
    if state.get("version") != jasna_client.SERVICE_VERSION and jasna_client.restart_service():
        return  # 修复后台已换成新代码，下一轮再派发
    with database.transaction() as conn:
        claimed = conn.execute("UPDATE jasna_queue SET submitted=? WHERE owner=? AND id=? AND submitted IS ?",
                               (time.time(), *key, item["submitted"]))
        if not claimed.rowcount:
            return
        # 拖动可能在读取队首后改写了结束动作，领取后重新读取参数。
        config = json.loads(conn.execute("SELECT config FROM jasna_queue WHERE owner=? AND id=?", key)
                            .fetchone()["config"])
        if conn.execute("SELECT 1 FROM jasna_queue WHERE owner=? AND id<>? AND error IS NULL", key).fetchone():
            config.update(post_export_action="none", post_export_command="")
    try:
        source = Path(item["input"])
        if not (source.is_file() or source.is_dir()):
            raise HTTPException(400, "源文件已不存在")
        try:
            config = jasna_manager.place_output(config)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        jasna_client.task_request("start", owner, config=config, profile_name=item["profile"])
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise
        # 停止信号已发出但旧 CLI 尚未退出时稍后再试。
        error = None if "已有 Jasna 修复任务运行中" in str(exc.detail) else str(exc.detail)
        with database.transaction() as conn:
            conn.execute("UPDATE jasna_queue SET submitted=NULL,error=? WHERE owner=? AND id=?", (error, *key))
        return
    with database.transaction() as conn:
        conn.execute("DELETE FROM jasna_queue WHERE owner=? AND id=?", key)


if __name__ == "__main__":
    # 检查租约的瞬间若有写入方打开文件，内核会发送 SIGIO，默认动作是终止进程。
    signal.signal(signal.SIGIO, signal.SIG_IGN)
    while True:
        try:
            scan_imports(auth.ADMIN_USERNAME)
        except Exception:
            logging.exception("扫描 Jasna import 目录失败，稍后重试")
        try:
            # Jasna 仅开放给唯一管理员；隔离实例由临时 Hub 控制访问。
            dispatch_one(auth.ADMIN_USERNAME)
        except Exception:
            logging.exception("Jasna 队列派发失败，将重新核对后台状态")
        time.sleep(2)
