"""持有单轨修复进程、任务状态及日志的独立后台。"""

from __future__ import annotations

import fcntl
import os
from typing import Any, Literal

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from server import jasna_manager
from server.jasna_client import SERVICE_VERSION, socket_path

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class TaskRequest(BaseModel):
    action: Literal["list", "get", "start", "stop", "delete"]
    owner: str
    task_id: str = ""
    config: dict[str, Any] | None = None
    profile_name: str = ""


@app.post("/task")
def task(request: TaskRequest):
    """仅信任同一 Linux 账号下的 Hub，由 Hub 校验会话并填入账号。"""
    task_id, owner = request.task_id, request.owner
    try:
        if request.action == "list":
            return {"tasks": jasna_manager.list_tasks(owner), "version": SERVICE_VERSION}
        if request.action == "get":
            return jasna_manager.get_task(task_id, owner)
        if request.action == "start":
            if request.config is None:
                raise ValueError("config 必须是对象")
            return jasna_manager.start_task(owner, request.config, request.profile_name)
        if request.action == "stop":
            return jasna_manager.stop_task(task_id, owner)
        jasna_manager.delete_task(task_id, owner)
        return {"ok": True}
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def main() -> None:
    path = socket_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Jasna 套接字目录必须是当前用户的私有目录（0700）")
    # 禁止重复执行本模块时替换正在服务的 Unix 套接字。
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            uvicorn.run(app, uds=str(path), workers=1, access_log=False)
        finally:
            if path.is_socket():
                path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
