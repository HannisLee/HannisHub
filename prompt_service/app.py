"""在线提示词输入服务：三档 AI 润色与无分组归档历史管理。"""

import json
import os
import sys
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
if str(ROOT_DIR) not in sys.path:
    # 独立启动子服务时补充项目根目录，以复用统一 AI 配置模块。
    sys.path.insert(0, str(ROOT_DIR))

from model_manager import ai_settings

SETTINGS_PATH = APP_DIR / "settings.json"
PROMPT_MAX_CHARS = 2_000_000
GROUP_MAX_COUNT = 100
GROUP_NAME_MAX_CHARS = 40
# 空字符串代表「无分组」，它是固定分组，始终排在自定义分组之前
UNGROUPED_ID = ""
_SETTINGS_LOCK = threading.RLock()
DEFAULT_SETTINGS = {"prompts": [], "groups": []}

@asynccontextmanager
async def lifespan(_: FastAPI):
    """独立运行时管理语音归档任务，Hub 挂载时由主应用管理。"""
    await audio_service.start()
    try:
        yield
    finally:
        await audio_service.stop()


app = FastAPI(title="HannisHub Prompt", lifespan=lifespan)
router = APIRouter()


def _now_iso() -> str:
    """生成 UTC ISO 时间，用于排序和页面展示。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _index_response() -> FileResponse:
    """返回页面文件，并禁用浏览器缓存，确保发布后立即使用新前端逻辑。"""
    return FileResponse(
        APP_DIR / "index.html",
        headers={
            "Cache-Control": "no-store, max-age=0, must-revalidate",
        },
    )


def _read_settings() -> dict:
    """读取本地 JSON 配置；损坏时返回空配置。"""
    with _SETTINGS_LOCK:
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                prompts = data.get("prompts", [])
                groups = data.get("groups", [])
                return {
                    **data,
                    "prompts": [item for item in prompts if isinstance(item, dict)]
                    if isinstance(prompts, list)
                    else [],
                    "groups": [item for item in groups if isinstance(item, dict)]
                    if isinstance(groups, list)
                    else [],
                }
        except (OSError, json.JSONDecodeError):
            pass
        return {"prompts": [], "groups": []}


def _write_settings(data: dict) -> None:
    """原子写入本地 JSON 配置。"""
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = SETTINGS_PATH.with_suffix(".json.tmp")
    with _SETTINGS_LOCK:
        temp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp_path, SETTINGS_PATH)


def _public_group(item: dict) -> dict:
    """返回前端需要的分组字段。"""
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or "") or "未命名分组",
        "created_at": item.get("created_at") or _now_iso(),
    }


def _public_prompt(item: dict) -> dict:
    """返回前端需要的提示词字段，group_id 为空字符串表示无分组。"""
    return {
        "id": str(item.get("id") or ""),
        "content": str(item.get("content") or ""),
        "raw_content": str(item.get("raw_content") or item.get("content") or ""),
        "polished_content": str(item.get("polished_content") or ""),
        "group_id": str(item.get("group_id") or "") if item.get("group_id") else UNGROUPED_ID,
        "favorite": bool(item.get("favorite")),
        "created_at": item.get("created_at") or _now_iso(),
        "updated_at": item.get("updated_at") or item.get("created_at") or _now_iso(),
    }


def _sorted_prompts() -> list[dict]:
    """收藏提示词置顶，其余按更新时间倒序返回。"""
    data = _read_settings()
    known_groups = {str(item.get("id")) for item in data["groups"]}
    ordered: list[dict] = []
    # 先倒序再稳定排序：同一秒内写入的多条记录也能保持“最新的在最上面”
    for item in reversed(data["prompts"]):
        prompt = _public_prompt(item)
        if prompt["group_id"] and prompt["group_id"] not in known_groups:
            # 分组被删除或数据被手工修改时回落到无分组，避免条目在页面里消失
            prompt["group_id"] = UNGROUPED_ID
        ordered.append(prompt)
    ordered.sort(
        key=lambda item: (item["favorite"], str(item["updated_at"])),
        reverse=True,
    )
    return ordered


def _group_list() -> list[dict]:
    """按存储顺序返回分组，顺序即页面上下关系。"""
    return [_public_group(item) for item in _read_settings()["groups"]]


def _normalize_text(payload: dict, field: str, *, required: bool) -> str:
    """校验归档里的纯文本字段，可选字段允许空字符串。"""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    value = payload.get(field)
    if value is None:
        if required:
            raise HTTPException(status_code=400, detail="提示词内容不能为空")
        return ""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field} 必须是字符串")
    if required and not value.strip():
        raise HTTPException(status_code=400, detail="提示词内容不能为空")
    if len(value) > PROMPT_MAX_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"提示词过长，最多 {PROMPT_MAX_CHARS} 个字符",
        )
    return value


def _normalize_content(payload: dict) -> str:
    """校验归档展示内容并返回纯文本字符串。"""
    return _normalize_text(payload, "content", required=True)


def _normalize_group_name(payload: dict, existing: Optional[dict] = None) -> str:
    """校验分组名称。"""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    name = str(payload.get("name") or "").strip()
    if not name and existing is not None:
        name = str(existing.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="分组名称不能为空")
    if len(name) > GROUP_NAME_MAX_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"分组名称最长 {GROUP_NAME_MAX_CHARS} 个字符",
        )
    return name


def _find_prompt(prompts: list[dict], prompt_id: str) -> Optional[dict]:
    """按 ID 查找提示词。"""
    return next((item for item in prompts if str(item.get("id")) == prompt_id), None)


def _find_group(groups: list[dict], group_id: str) -> Optional[dict]:
    """按 ID 查找分组，无分组返回 None。"""
    if not group_id:
        return None
    return next((item for item in groups if str(item.get("id")) == group_id), None)


def _resolve_group_id(groups: list[dict], value: object) -> str:
    """把请求里的 group_id 解析成合法分组，空值统一归入无分组。"""
    group_id = str(value or "").strip()
    if not group_id:
        return UNGROUPED_ID
    if _find_group(groups, group_id) is None:
        raise HTTPException(status_code=404, detail="分组不存在")
    return group_id


@app.get("/")
async def root(request: Request):
    """独立运行时跳转到 /prompt，Hub 挂载时返回页面。"""
    if request.url.path.rstrip("/").endswith("/prompt"):
        return _index_response()
    return RedirectResponse(url="/prompt")


@app.get("/prompt")
@app.get("/prompt/")
async def index():
    """返回在线提示词输入页面。"""
    return _index_response()


# Hub 挂载时子应用收到 /api/...；独立运行时页面在 /prompt/ 下会请求 /prompt/api/...
# 因此同一组 API 在文件末尾同时注册两个前缀，前端统一使用相对路径。


@router.get("/health")
async def health():
    """健康检查。"""
    return JSONResponse({"ok": True, "service": "prompt"})


@router.get("/prompts")
async def list_prompts():
    """读取归档提示词列表与分组列表。"""
    return JSONResponse(
        {
            "prompts": _sorted_prompts(),
            "groups": _group_list(),
            "max_group_count": GROUP_MAX_COUNT,
        }
    )


@router.post("/polish")
async def polish_prompt(request: Request):
    """使用项目统一 AI 配置按 light、standard、deep 三档润色。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    return JSONResponse(await ai_settings.polish_prompt(payload.get("content"), payload.get("level")))


@router.post("/translate")
async def translate_prompt(request: Request):
    """使用 DeepSeek 把当前文本润色并转成英文。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    return JSONResponse(await ai_settings.translate_prompt(payload.get("content")))


@router.get("/polish-settings")
async def read_polish_settings():
    """读取提示词页面的三档润色指令。"""
    return JSONResponse(ai_settings.get_public_prompt_polish_settings())


@router.put("/polish-settings")
async def update_polish_settings(request: Request):
    """保存提示词页面的三档润色指令。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    return JSONResponse(
        ai_settings.save_prompt_polish_prompts(
            payload.get("prompts"),
            payload.get("reasoning_effort"),
        )
    )


@router.post("/prompts")
async def create_prompt(request: Request):
    """归档当前提示词；新界面统一使用无分组列表。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    content = _normalize_content(payload)
    raw_content = _normalize_text(payload, "raw_content", required=True) if "raw_content" in payload else content
    polished_content = _normalize_text(payload, "polished_content", required=False)
    now = _now_iso()
    with _SETTINGS_LOCK:
        data = _read_settings()
        item = {
            "id": f"prompt_{uuid.uuid4().hex[:12]}",
            "content": content,
            "raw_content": raw_content,
            "polished_content": polished_content,
            "group_id": UNGROUPED_ID,
            "favorite": False,
            "created_at": now,
            "updated_at": now,
        }
        data["prompts"].append(item)
        _write_settings(data)
    return JSONResponse(_public_prompt(item), status_code=201)


@router.put("/prompts/{prompt_id}")
async def update_prompt(prompt_id: str, request: Request):
    """更新归档提示词内容或所属分组。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    # content 与 group_id 至少传一个，只传分组时保留原内容
    content = _normalize_content(payload) if "content" in payload else None
    raw_content = _normalize_text(payload, "raw_content", required=True) if "raw_content" in payload else None
    polished_content = _normalize_text(payload, "polished_content", required=False) if "polished_content" in payload else None
    with _SETTINGS_LOCK:
        data = _read_settings()
        item = _find_prompt(data["prompts"], prompt_id)
        if item is None:
            raise HTTPException(status_code=404, detail="提示词不存在")
        if content is None and raw_content is None and polished_content is None and "group_id" not in payload:
            raise HTTPException(status_code=400, detail="没有需要更新的字段")
        if "group_id" in payload:
            item["group_id"] = _resolve_group_id(data["groups"], payload.get("group_id"))
        if content is not None:
            item["content"] = content
        if raw_content is not None:
            item["raw_content"] = raw_content
        if polished_content is not None:
            item["polished_content"] = polished_content
        # 恢复后再次归档等同于更新同一条记录，保留原记录时间与列表位置
        item["updated_at"] = item.get("updated_at") or item.get("created_at") or _now_iso()
        _write_settings(data)
        updated = dict(item)
    return JSONResponse(_public_prompt(updated))


@router.put("/prompts/{prompt_id}/favorite")
async def update_prompt_favorite(prompt_id: str, request: Request):
    """收藏或取消收藏提示词，收藏项在归档列表置顶。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    favorite = payload.get("favorite")
    if type(favorite) is not bool:
        raise HTTPException(status_code=400, detail="favorite 必须是布尔值")
    with _SETTINGS_LOCK:
        data = _read_settings()
        item = _find_prompt(data["prompts"], prompt_id)
        if item is None:
            raise HTTPException(status_code=404, detail="提示词不存在")
        item["favorite"] = favorite
        _write_settings(data)
        updated = dict(item)
    return JSONResponse(_public_prompt(updated))


@router.delete("/prompts/{prompt_id}")
async def delete_prompt(prompt_id: str):
    """删除归档提示词。"""
    with _SETTINGS_LOCK:
        data = _read_settings()
        item = _find_prompt(data["prompts"], prompt_id)
        if item is None:
            raise HTTPException(status_code=404, detail="提示词不存在")
        data["prompts"] = [
            current for current in data["prompts"]
            if str(current.get("id")) != prompt_id
        ]
        _write_settings(data)
    return JSONResponse({"ok": True})


@router.get("/groups")
async def list_groups():
    """读取分组列表。"""
    return JSONResponse({"groups": _group_list(), "max_group_count": GROUP_MAX_COUNT})


@router.post("/groups")
async def create_group(request: Request):
    """新建分组，追加到分组顺序末尾。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    name = _normalize_group_name(payload)
    with _SETTINGS_LOCK:
        data = _read_settings()
        if len(data["groups"]) >= GROUP_MAX_COUNT:
            raise HTTPException(status_code=400, detail=f"分组数量已达上限 {GROUP_MAX_COUNT}")
        if any(str(item.get("name") or "").strip() == name for item in data["groups"]):
            raise HTTPException(status_code=400, detail="已存在同名分组")
        item = {
            "id": f"group_{uuid.uuid4().hex[:12]}",
            "name": name,
            "created_at": _now_iso(),
        }
        data["groups"].append(item)
        _write_settings(data)
    return JSONResponse(_public_group(item), status_code=201)


@router.put("/groups/order")
async def order_groups(request: Request):
    """按前端拖动结果重排分组上下顺序。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    order = payload.get("order") if isinstance(payload, dict) else None
    if not isinstance(order, list):
        raise HTTPException(status_code=400, detail="order 必须是分组 ID 数组")
    with _SETTINGS_LOCK:
        data = _read_settings()
        current = {str(item.get("id")): item for item in data["groups"]}
        new_order = [str(value) for value in order if str(value) in current]
        # 未出现在 order 中的分组按原顺序补在后面，避免前端漏传导致分组丢失
        new_order += [group_id for group_id in current if group_id not in new_order]
        data["groups"] = [current[group_id] for group_id in new_order]
        _write_settings(data)
    return JSONResponse({"groups": _group_list()})


@router.put("/groups/{group_id}")
async def rename_group(group_id: str, request: Request):
    """重命名分组。"""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
    with _SETTINGS_LOCK:
        data = _read_settings()
        item = _find_group(data["groups"], group_id)
        if item is None:
            raise HTTPException(status_code=404, detail="分组不存在")
        name = _normalize_group_name(payload, existing=item)
        if any(
            str(current.get("id")) != group_id
            and str(current.get("name") or "").strip() == name
            for current in data["groups"]
        ):
            raise HTTPException(status_code=400, detail="已存在同名分组")
        item["name"] = name
        _write_settings(data)
        updated = dict(item)
    return JSONResponse(_public_group(updated))


@router.delete("/groups/{group_id}")
async def delete_group(group_id: str):
    """删除分组，组内提示词移动到无分组。"""
    with _SETTINGS_LOCK:
        data = _read_settings()
        item = _find_group(data["groups"], group_id)
        if item is None:
            raise HTTPException(status_code=404, detail="分组不存在")
        data["groups"] = [
            current for current in data["groups"]
            if str(current.get("id")) != group_id
        ]
        moved = 0
        for prompt in data["prompts"]:
            if str(prompt.get("group_id") or "") == group_id:
                prompt["group_id"] = UNGROUPED_ID
                moved += 1
        _write_settings(data)
    return JSONResponse({"ok": True, "moved": moved})


# 统一注册 API 路由：Hub 挂载模式和独立运行模式共用同一组处理函数
from prompt_service.audio import AudioService

audio_service = AudioService(APP_DIR, _read_settings, _write_settings, _SETTINGS_LOCK)
router.include_router(audio_service.router)
app.include_router(router, prefix="/api")
app.include_router(router, prefix="/prompt/api")
