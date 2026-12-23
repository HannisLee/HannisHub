"""终端账号的只读文件接口：在其绑定 Linux 用户的家目录内浏览目录、读取 Markdown 与原始文件。

Hub 进程以管理员的 Linux 用户运行，不能直接替终端账号读文件，否则符号链接等方式可以读到管理员的文件。
因此每次读取都通过 `sudo -n -u <Linux 用户>` 以目标用户身份执行一段固定的 Python 辅助代码，
文件权限完全由操作系统按目标用户判断；辅助代码另外把路径限定在其家目录内，与界面上的浏览范围一致。
目标用户与 Hub 进程用户相同时（仅测试场景）直接执行，不经过 sudo。
"""

from __future__ import annotations

import json
import mimetypes
import os
import pwd
import subprocess
from typing import Any
from urllib.parse import urlencode

from fastapi import HTTPException
from fastapi.responses import Response

PYTHON = "/usr/bin/python3"
TIMEOUT_SECONDS = 30
MAX_DIRECTORY_ENTRIES = 1_000
MAX_MARKDOWN_FILE_BYTES = 3 * 1024 * 1024
MAX_RESOURCE_BYTES = 200 * 1024 * 1024
MARKDOWN_EXTENSIONS = {"md", "markdown", "mdown", "mkdn"}
# 这些类型可能在同源页面里执行脚本，一律以沙箱方式返回
ACTIVE_CONTENT_TYPES = {"text/html", "application/xhtml+xml", "image/svg+xml", "text/xml", "application/xml"}

# 以目标用户身份运行的辅助代码：argv = [op, 相对路径, 上限]；错误以 JSON 写到 stderr 并以退出码 3 结束
HELPER = r'''
import json, os, pwd, stat, sys

def fail(status, detail):
    sys.stderr.write(json.dumps({"status": status, "detail": detail}, ensure_ascii=False))
    sys.exit(3)

op, rel, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
home = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
target = os.path.realpath(os.path.join(home, rel)) if rel else home
if target != home and not target.startswith(home + os.sep):
    fail(403, "只能访问自己的家目录")
try:
    # 固定已解析的对象，防止检查后路径被软链接替换。后续读取也使用同一描述符。
    fd = os.open(target, os.O_PATH)
    target = "/proc/self/fd/%d" % fd
    actual = os.readlink(target)
    if actual != home and not actual.startswith(home + os.sep):
        fail(403, "只能访问自己的家目录")
    info = os.fstat(fd)
except OSError:
    fail(404, "文件不存在或无法读取")

if op == "list":
    if not stat.S_ISDIR(info.st_mode):
        fail(404, "目录不存在或无法读取")
    entries = []
    try:
        with os.scandir(target) as iterator:
            for item in iterator:
                if len(entries) >= limit:
                    break
                try:
                    symlink = item.is_symlink()
                    child = os.open(item.name, os.O_PATH, dir_fd=fd)
                    try:
                        actual = os.readlink("/proc/self/fd/%d" % child)
                        if actual != home and not actual.startswith(home + os.sep):
                            continue
                        st = os.fstat(child)
                    finally:
                        os.close(child)
                    if stat.S_ISDIR(st.st_mode):
                        kind = "directory"
                    elif stat.S_ISREG(st.st_mode):
                        kind = "file"
                    else:
                        kind = "other"
                except OSError:
                    continue
                name = item.name
                extension = name.rsplit(".", 1)[1].lower() if kind == "file" and "." in name.strip(".") else ""
                entries.append({"name": name, "type": kind, "size": st.st_size if kind == "file" else 0,
                                "modified": st.st_mtime, "extension": extension, "symlink": symlink})
    except OSError:
        fail(404, "目录不存在或无法读取")
    sys.stdout.write(json.dumps({"home": home, "entries": entries}, ensure_ascii=False))
elif op == "read":
    if not stat.S_ISREG(info.st_mode):
        fail(404, "只能读取普通文件")
    if info.st_size > limit:
        fail(413, "文件过大，超过 %d MB" % (limit // (1024 * 1024)))
    try:
        with open(target, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        fail(404, "文件不存在或无法读取")
    if len(data) > limit:
        fail(413, "文件过大，超过 %d MB" % (limit // (1024 * 1024)))
    sys.stdout.buffer.write(json.dumps({"size": info.st_size, "modified": info.st_mtime}).encode() + b"\n" + data)
elif op == "home":
    sys.stdout.write(json.dumps({"home": home}))
else:
    fail(400, "未知操作")
'''


def _current_user() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return ""


def normalize_path(value: str) -> str:
    """把前端传来的相对路径规范为不含 . / .. 的形式；绝对路径与越界路径直接拒绝。"""
    if "\x00" in value:
        raise HTTPException(status_code=422, detail="路径包含非法字符")
    parts: list[str] = []
    for part in value.replace("\\", "/").split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            raise HTTPException(status_code=422, detail="路径不能包含 ..")
        parts.append(part)
    return "/".join(parts)


def _run(linux_user: str, op: str, path: str, limit: int) -> bytes:
    """以目标用户身份执行辅助代码，返回其标准输出。"""
    command = [PYTHON, "-I", "-c", HELPER, op, path, str(limit)]
    if linux_user != _current_user():
        command = ["sudo", "-n", "-u", linux_user, "--", *command]
    try:
        result = subprocess.run(command, capture_output=True, timeout=TIMEOUT_SECONDS, cwd="/", env={"LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"})
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="读取超时") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"无法读取文件：{exc}") from exc
    if result.returncode == 3:
        try:
            error = json.loads(result.stderr.decode("utf-8", errors="replace"))
            raise HTTPException(status_code=int(error["status"]), detail=str(error["detail"]))
        except (ValueError, KeyError, TypeError):
            pass
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", errors="replace")
        if "password" in message or "パスワード" in message or "密码" in message:
            raise HTTPException(status_code=500, detail="终端账号缺少 sudo 定向切换规则，请联系管理员")
        raise HTTPException(status_code=500, detail="读取失败")
    return result.stdout


def home_dir(linux_user: str) -> str:
    return str(json.loads(_run(linux_user, "home", "", 0))["home"])


def settings_payload(linux_user: str) -> dict[str, Any]:
    """与文件管理的 settings 接口同构：唯一的顶层目录是用户家目录。"""
    home = home_dir(linux_user)
    return {"roots": [home], "resolved_roots": [home], "home_dir": home}


def list_directory(linux_user: str, path: str) -> dict[str, Any]:
    """与文件管理的 directory 接口同构，供文档查看器直接复用。"""
    safe_path = normalize_path(path)
    data = json.loads(_run(linux_user, "list", safe_path, MAX_DIRECTORY_ENTRIES))
    entries = []
    for item in data["entries"]:
        item_path = f"{safe_path}/{item['name']}" if safe_path else item["name"]
        entry = {**item, "path": item_path}
        if item["type"] == "file":
            entry["download_url"] = f"/api/my-files/download?{urlencode({'root': 0, 'path': item_path})}"
        entries.append(entry)
    entries.sort(key=lambda entry: (entry["type"] != "directory", entry["name"].lower()))
    return {
        "root_index": 0,
        "root_path": data["home"],
        "path": safe_path,
        "entries": entries,
        "cached": False,
        "truncated": len(entries) >= MAX_DIRECTORY_ENTRIES,
        "max_entries": MAX_DIRECTORY_ENTRIES,
    }


def _read(linux_user: str, path: str, limit: int) -> tuple[dict[str, Any], bytes]:
    safe_path = normalize_path(path)
    if not safe_path:
        raise HTTPException(status_code=422, detail="请选择文件")
    output = _run(linux_user, "read", safe_path, limit)
    header, _, data = output.partition(b"\n")
    return json.loads(header), data


def read_markdown(linux_user: str, path: str) -> dict[str, Any]:
    safe_path = normalize_path(path)
    name = safe_path.rsplit("/", 1)[-1]
    if name.rsplit(".", 1)[-1].lower() not in MARKDOWN_EXTENSIONS:
        raise HTTPException(status_code=422, detail="只能查看 Markdown 文件")
    meta, data = _read(linux_user, safe_path, MAX_MARKDOWN_FILE_BYTES)
    return {
        "root_index": 0, "path": safe_path, "name": name,
        "content": data.decode("utf-8-sig", errors="replace"), "size": meta["size"], "modified": meta["modified"],
    }


def resource_response(linux_user: str, path: str, download: bool) -> Response:
    """返回原始文件；可能执行脚本的类型加沙箱，避免在 Hub 同源页面内运行。"""
    safe_path = normalize_path(path)
    name = safe_path.rsplit("/", 1)[-1]
    _, data = _read(linux_user, safe_path, MAX_RESOURCE_BYTES)
    media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if media_type in ACTIVE_CONTENT_TYPES:
        headers["Content-Security-Policy"] = "sandbox; script-src 'none'; object-src 'none'; form-action 'none'"
    disposition = "attachment" if download else "inline"
    from urllib.parse import quote
    headers["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(name)}"
    return Response(content=data, media_type=media_type, headers=headers)
