"""
HannisHub 模型管理子服务：本机模型与受管进程管理。
通过单页面 WebUI 管理 llama-server 及其他本机服务进程。
"""

import asyncio
import logging
import csv
import json
import math
import os
import re
import shlex
import signal
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from core import database
from core.auth import ADMIN_USERNAME, current_username
from model_manager import ai_settings
from model_manager.asr_audio import (
    ASR_MAX_CHUNK_SECONDS,
    ASR_MIN_CHUNK_SECONDS,
    build_chunks as _asr_build_chunks,
    export_flac_chunk,
    probe_duration as _asr_probe_duration,
    speech_intervals as _asr_speech_intervals,
    split_chunk as _asr_split_chunk,
    split_count_for_size,
)
from urllib.parse import unquote

from tools.douyin.download import download_video, parse_share_text

import httpx
import psutil
import tqdm as _tqdm_module
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.requests import ClientDisconnect

# ── 路径常量 ──────────────────────────────────────────────
APP_DIR = Path(__file__).resolve().parent
SETTINGS_PATH = APP_DIR / "settings.json"
LEGACY_MODEL_PARAMS_PATH = APP_DIR / "model_params.json"
LEGACY_LAST_LAUNCH_PATH = APP_DIR / "last_launch.json"
LEGACY_GPU_HISTORY_PATH = APP_DIR / "gpu_history.json"
LEGACY_CUSTOM_SERVICES_PATH = APP_DIR / "custom_services.json"
LEGACY_MANAGED_PROCESS_RECORDS_PATH = APP_DIR / "managed_processes.json"
MODEL_PARAMS_KEY = "model_params"
GPU_HISTORY_KEY = "gpu_history"
CUSTOM_SERVICES_KEY = "custom_services"
MANAGED_PROCESS_RECORDS_KEY = "managed_processes"
OPENAI_API_BASE_URL_KEY = "openai_api_base_url"
OPENAI_API_KEY_KEY = "openai_api_key"
AI_SETTINGS_KEYS = {
    OPENAI_API_BASE_URL_KEY,
    OPENAI_API_KEY_KEY,
    "openai_api_model",
    "asr_extraction_prompt",
}
INTERNAL_SETTINGS_KEYS = {
    MODEL_PARAMS_KEY,
    GPU_HISTORY_KEY,
    CUSTOM_SERVICES_KEY,
    MANAGED_PROCESS_RECORDS_KEY,
}

# ── 全局进程状态 ──────────────────────────────────────────
_settings_lock = threading.RLock()
_current_process: Optional[subprocess.Popen] = None
_current_command: Optional[list] = None
_current_model: Optional[str] = None
_current_port: Optional[int] = None
_current_host: Optional[str] = None
_managed_processes: dict[int, dict] = {}
_managed_process_records: dict[int, dict] = {}
_managed_process_records_loaded: bool = False
_process_lock = threading.Lock()

# ── GPU 历史状态 ───────────────────────────────────────
_gpu_history_lock = threading.Lock()
_last_gpu_sample_ts: float = 0
GPU_SAMPLE_INTERVAL_SECONDS = 5
GPU_HISTORY_UI_MAX_HOURS = 24

# ── 下载任务状态 ───────────────────────────────────────
_download_tasks: dict[str, dict] = {}
_download_lock = threading.Lock()

# ── Qwen3 ASR 临时转写 ────────────────────────────────────
ASR_MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024
ASR_TARGET_CHUNK_BYTES = 16 * 1024 * 1024
ASR_COMPLETION_TOKENS_PER_SECOND = 12
ASR_MIN_COMPLETION_TOKENS = 256
ASR_MAX_COMPLETION_TOKENS = 8192
logger = logging.getLogger("uvicorn.error")
SERVICE_CATEGORIES = {"asr", "llm", "ocr"}
GPU_PROTECTED_PROCESS_NAMES = {
    "xorg",
    "xorg.wrap",
    "gnome-shell",
    "gdm",
    "gdm-session-worker",
    "gnome-session-binary",
    "gnome-remote-desktop-daemon",
    "plasmashell",
    "kwin_x11",
    "kwin_wayland",
    "cinnamon",
    "mate-session",
    "xfce4-session",
}
# 上传文件不再按扩展名限制。所有能够被 FFmpeg 解码的媒体都会在本地导出为
# FLAC 切片后再送给 ASR 服务，扩展名仅用于保留原始文件名和帮助 FFmpeg 判断格式。
ASR_MAX_FILENAME_SUFFIX_LENGTH = 16
# ASR 历史记录保存在根目录 data/hannishub.db 的 asr_records 表（按账号 owner 隔离）；
# 以下为旧版共享 JSON 存储位置，仅用于启动时一次性迁移。
LEGACY_ASR_HISTORY_DIR = APP_DIR / "data" / "asr_history"
LEGACY_ASR_JOB_DIR = APP_DIR / "data" / "asr_jobs"
ASR_EXTRACTION_PROMPT_KEY = "asr_extraction_prompt"
ASR_DEFAULT_EXTRACTION_PROMPT = (
    "以下内容是一个抖音视频的音频转写。请去除口头禅、重复、无关寒暄和其他冗余内容，"
    "准确提炼视频真正要传达的关键信息。请用清晰、简洁的中文输出；保留必要的事实、观点、"
    "步骤、数字和结论，不要编造或补充原文没有的信息。"
)
# 上传音频与 FLAC 切片的任务目录，按记录 ID 平铺，成功后删除
ASR_JOB_DIR = APP_DIR.parent / "data" / "asr_jobs"
ASR_MAX_CONCURRENT_TASKS = 1
ASR_READY_TIMEOUT_SECONDS = 15 * 60
ASR_READY_POLL_SECONDS = 2
_asr_task_semaphore = threading.Semaphore(ASR_MAX_CONCURRENT_TASKS)
_asr_background_tasks: set[asyncio.Task] = set()

app = FastAPI(title="HannisHub 模型管理")

# ── 反向代理 ────────────────────────────────────────────
_proxy_client: Optional[httpx.AsyncClient] = None


def _get_proxy_client() -> httpx.AsyncClient:
    """获取或创建 llama-server 代理客户端"""
    global _proxy_client
    settings = _load_settings()
    host = settings.get("host", "0.0.0.0")
    port = settings.get("port", 8083)
    base_url = f"http://127.0.0.1:{port}"
    if _proxy_client is None or str(_proxy_client.base_url) != base_url:
        if _proxy_client is not None:
            # 基地址变了，关闭旧的
            import asyncio
            try:
                asyncio.get_event_loop().create_task(_proxy_client.aclose())
            except Exception:
                pass
        _proxy_client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(300.0, connect=5.0),
        )
    return _proxy_client


# ── 工具函数 ──────────────────────────────────────────────

def _load_settings_raw() -> dict:
    """读取 settings.json 原始内容，文件不存在或解析失败返回空 dict"""
    try:
        if SETTINGS_PATH.exists():
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def _expand_settings_paths(data: dict) -> dict:
    """展开 settings 中需要后端访问的路径字段"""
    result = dict(data)
    for key in ("model_dir",):
        if key in result and isinstance(result[key], str):
            result[key] = str(Path(result[key]).expanduser())
    return result


def _load_settings() -> dict:
    """读取 settings.json，对路径字段自动展开 ~"""
    return _expand_settings_paths(_load_settings_raw())


def _load_public_settings() -> dict:
    """读取前端设置页需要展示的配置"""
    settings = _load_settings()
    legacy_keys = {
        "llama_server_path", "host", "port", "extra_args", "log_file",
        "auto_kill_port", "protected_ports",
    }
    public_settings = {
        key: value for key, value in settings.items()
        if key not in INTERNAL_SETTINGS_KEYS | legacy_keys | AI_SETTINGS_KEYS
    }
    return public_settings


def _write_settings_raw(data: dict):
    """原子写入 settings.json"""
    tmp_fd, tmp_path = tempfile.mkstemp(
        dir=str(APP_DIR), suffix=".json.tmp"
    )
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, str(SETTINGS_PATH))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _save_settings(data: dict) -> dict:
    """保存 settings.json，返回展开路径后的完整 settings"""
    with _settings_lock:
        existing = _load_settings_raw()
        existing.update({
            "model_dir": str(data.get("model_dir") or "").strip(),
            "gpu_history_hours": data.get("gpu_history_hours", 2),
        })
        # AI 连接与提示词已迁移到根目录 ai_settings.json，由统一设置模块管理。
        # 新版服务由每条启动命令自包含，不再保留 llama.cpp 单实例配置。
        for key in (
            "llama_server_path", "host", "port", "extra_args", "log_file",
            "auto_kill_port", "protected_ports", MODEL_PARAMS_KEY,
        ):
            existing.pop(key, None)
        _write_settings_raw(existing)
    return _load_public_settings()


def _save_settings_state(key: str, value):
    """保存 settings.json 中的内部状态字段"""
    with _settings_lock:
        settings = _load_settings_raw()
        settings[key] = value
        _write_settings_raw(settings)


def _load_json_file(path: Path):
    """读取旧版 JSON 状态文件，失败返回 None"""
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        pass
    return None


def _cleanup_legacy_state_file(path: Path):
    """迁移成功后删除旧版状态文件"""
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _legacy_model_params() -> dict:
    """读取旧版模型启动参数，并兼容 last_launch.json"""
    params = _load_json_file(LEGACY_MODEL_PARAMS_PATH)
    if not isinstance(params, dict):
        params = {}
    last = _load_json_file(LEGACY_LAST_LAUNCH_PATH)
    if isinstance(last, dict):
        model = last.get("model")
        if model and model not in params:
            params[model] = {
                "port": last.get("port", 8083),
                "extra_args": last.get("extra_args", ""),
            }
    return params


def _migrate_legacy_state_files():
    """将旧版分散 JSON 状态迁移到 settings.json"""
    with _settings_lock:
        settings = _load_settings_raw()
        changed = False

        if MODEL_PARAMS_KEY not in settings:
            params = _legacy_model_params()
            if params:
                settings[MODEL_PARAMS_KEY] = params
                changed = True

        if CUSTOM_SERVICES_KEY not in settings:
            services = _load_json_file(LEGACY_CUSTOM_SERVICES_PATH)
            if isinstance(services, dict):
                settings[CUSTOM_SERVICES_KEY] = services
                changed = True

        if MANAGED_PROCESS_RECORDS_KEY not in settings:
            records = _load_json_file(LEGACY_MANAGED_PROCESS_RECORDS_PATH)
            if isinstance(records, dict):
                settings[MANAGED_PROCESS_RECORDS_KEY] = records
                changed = True
            elif isinstance(records, list):
                settings[MANAGED_PROCESS_RECORDS_KEY] = {"processes": records}
                changed = True

        if GPU_HISTORY_KEY not in settings:
            history = _load_json_file(LEGACY_GPU_HISTORY_PATH)
            if isinstance(history, dict) and isinstance(history.get("samples"), list):
                settings[GPU_HISTORY_KEY] = history
                changed = True

        if changed:
            _write_settings_raw(settings)

        for path in (
            LEGACY_MODEL_PARAMS_PATH,
            LEGACY_LAST_LAUNCH_PATH,
            LEGACY_CUSTOM_SERVICES_PATH,
            LEGACY_MANAGED_PROCESS_RECORDS_PATH,
            LEGACY_GPU_HISTORY_PATH,
        ):
            _cleanup_legacy_state_file(path)


_migrate_legacy_state_files()


def _migrate_model_params_to_services():
    """将旧版 model_params（按模型路径记忆的启动参数）迁移为 llama.cpp 注册服务"""
    with _settings_lock:
        settings = _load_settings_raw()
        params = settings.get(MODEL_PARAMS_KEY, {})
        if not isinstance(params, dict) or not params:
            return
        services = settings.get(CUSTOM_SERVICES_KEY, {})
        if not isinstance(services, dict):
            services = {}
        # 幂等：已存在同 model 路径的 llama 注册项则跳过
        existing_models = {
            svc.get("model")
            for svc in services.values()
            if isinstance(svc, dict) and svc.get("service_type") == "llama"
        }
        changed = False
        for model_path, param in params.items():
            if not isinstance(model_path, str) or not model_path.strip():
                continue
            if model_path in existing_models:
                continue
            param = param if isinstance(param, dict) else {}
            try:
                port = int(param.get("port") or 8080)
            except (TypeError, ValueError):
                port = 8080
            extra_args = str(param.get("extra_args") or "").strip()
            service_id = f"svc_{uuid.uuid4().hex[:12]}"
            services[service_id] = {
                "id": service_id,
                "name": Path(model_path).name,
                "service_type": "llama",
                "model": model_path,
                "port": port,
                "extra_args": extra_args,
                "gpu_indexes": [],
                "command": None,
                "created_at": time.time(),
            }
            changed = True
        if changed:
            settings[CUSTOM_SERVICES_KEY] = services
            settings[MODEL_PARAMS_KEY] = {}
            _write_settings_raw(settings)


# 不再自动把旧 model_params 生成 llama.cpp 服务；新版只管理完整启动命令。


def _llama_server_paths_from_env_value(value: str) -> list[Path]:
    """从环境变量值推断可能的 llama-server 路径"""
    if not value or not isinstance(value, str):
        return []

    base = Path(value).expanduser()
    candidates = []
    if base.is_file():
        candidates.append(base)
    elif base.is_dir():
        candidates.extend([
            base / "llama-server",
            base / "bin" / "llama-server",
            base / "build" / "bin" / "llama-server",
            base / "build" / "examples" / "server" / "llama-server",
        ])
    return candidates


def _detect_llama_cpp_environment() -> dict:
    """检测环境变量和 PATH 中可用的 llama-server"""
    env_name_candidates = {
        "LLAMA_CPP",
        "LLAMA_CPP_PATH",
        "LLAMA_CPP_DIR",
        "LLAMACPP_PATH",
        "LLAMACPP_DIR",
        "LLAMA_SERVER",
        "LLAMA_SERVER_PATH",
    }
    env_matches = []
    candidates = []
    seen_paths = set()

    def add_candidate(path: Path, source: str, env_name: Optional[str] = None):
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            resolved = path.expanduser()
        key = str(resolved)
        if key in seen_paths:
            return
        seen_paths.add(key)
        exists = resolved.is_file()
        executable = exists and os.access(resolved, os.X_OK)
        if exists:
            candidates.append({
                "path": key,
                "source": source,
                "env_name": env_name,
                "executable": executable,
            })

    for name, value in sorted(os.environ.items()):
        upper_name = name.upper()
        is_llama_env = (
            upper_name in env_name_candidates
            or ("LLAMA" in upper_name and "CPP" in upper_name)
        )
        if not is_llama_env:
            continue
        env_matches.append(name)
        for path in _llama_server_paths_from_env_value(value):
            add_candidate(path, f"环境变量 {name}", name)

    which_path = shutil.which("llama-server")
    if which_path:
        add_candidate(Path(which_path), "PATH")

    best = next((item for item in candidates if item["executable"]), None)
    if best is None and candidates:
        best = candidates[0]

    return {
        "found": best is not None,
        "path": best["path"] if best else "",
        "source": best["source"] if best else "",
        "executable": best["executable"] if best else False,
        "env_matches": env_matches,
        "candidates": candidates,
    }


def _validate_extra_args(extra: str) -> Optional[str]:
    """
    校验 extra_args，返回错误信息或 None（表示通过）。
    """
    if not extra or not extra.strip():
        return None
    try:
        tokens = shlex.split(extra)
    except ValueError as e:
        return f"Extra args 解析失败: {e}"
    # 禁止 shell 注入字符
    dangerous = {"|", ">", "<", ";", "&", "`", "$", "(", ")", "#"}
    for t in tokens:
        if any(c in t for c in dangerous):
            return f"Extra args 包含不允许的字符: '{t}'"
    return None


def _load_model_params() -> dict:
    """从 settings.json 读取所有模型的启动参数"""
    _migrate_legacy_state_files()
    params = _load_settings_raw().get(MODEL_PARAMS_KEY, {})
    return params if isinstance(params, dict) else {}


def _save_model_param(model: str, port: int, extra_args: str):
    """保存单个模型的启动参数到 settings.json"""
    params = _load_model_params()
    params[model] = {"port": port, "extra_args": extra_args}
    _save_settings_state(MODEL_PARAMS_KEY, params)


def _load_custom_services() -> dict:
    """从 settings.json 读取自定义服务注册表"""
    _migrate_legacy_state_files()
    _migrate_custom_services_to_commands()
    services = _load_settings_raw().get(CUSTOM_SERVICES_KEY, {})
    return services if isinstance(services, dict) else {}


def _save_custom_services(data: dict):
    """保存自定义服务注册表到 settings.json"""
    _save_settings_state(CUSTOM_SERVICES_KEY, data)


def _load_managed_process_records_file() -> dict[int, dict]:
    """从 settings.json 读取受管进程持久化记录"""
    _migrate_legacy_state_files()
    data = _load_settings_raw().get(MANAGED_PROCESS_RECORDS_KEY, {})
    if isinstance(data, dict):
        records = data.get("processes", [])
    elif isinstance(data, list):
        records = data
    else:
        records = []
    result = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        try:
            pid = int(record.get("pid"))
        except (TypeError, ValueError):
            continue
        result[pid] = record
    return result


def _save_managed_process_records_file():
    """保存受管进程持久化记录到 settings.json"""
    records = sorted(
        _managed_process_records.values(),
        key=lambda item: item.get("started_at") or 0,
        reverse=True,
    )
    _save_settings_state(MANAGED_PROCESS_RECORDS_KEY, {"processes": records})


def _process_create_time(pid: int) -> Optional[float]:
    """读取进程创建时间，用于避免服务重启后误认复用 PID"""
    try:
        return psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return None


def _process_matches_record(proc: psutil.Process, record: dict) -> bool:
    """判断当前 PID 是否仍是记录中的受管进程"""
    expected = record.get("process_create_time")
    if expected is None:
        return False
    try:
        return abs(float(proc.create_time()) - float(expected)) < 1
    except (TypeError, ValueError, psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _record_from_item(pid: int, item: dict, running: bool = True) -> dict:
    """从内存受管进程生成可持久化记录"""
    model_value = item.get("model") or ""
    display_name = item.get("display_name") or Path(model_value).name
    port = item.get("port")
    host = item.get("host")
    url = f"http://{host}:{port}" if host and port else None
    return {
        "pid": pid,
        "model": item.get("model"),
        "model_name": display_name,
        "display_name": display_name,
        "service_kind": item.get("service_kind", "command"),
        "service_type": item.get("service_type", "command"),
        "service_category": item.get("service_category", "llm"),
        "service_id": item.get("service_id"),
        "host": item.get("host"),
        "port": item.get("port"),
        "url": url,
        "proxy_url": f"/llama-process/{pid}/" if port else None,
        "command": shlex.join(item.get("command", [])),
        "command_tokens": item.get("command", []),
        "gpu_indexes": item.get("gpu_indexes", []),
        "log_file": item.get("log_file"),
        "started_at": item.get("started_at"),
        "process_create_time": item.get("process_create_time"),
        "running": running,
    }


def _restore_managed_process_records():
    """从持久化记录恢复仍存活的受管进程"""
    global _managed_process_records_loaded
    if _managed_process_records_loaded:
        return

    records = _load_managed_process_records_file()
    for pid, record in records.items():
        record = dict(record)
        record["pid"] = pid
        record["running"] = False
        try:
            proc = psutil.Process(pid)
            if _process_matches_record(proc, record):
                command = record.get("command_tokens")
                if not isinstance(command, list) or not command:
                    command_text = record.get("command", "")
                    try:
                        command = shlex.split(command_text) if command_text else []
                    except ValueError:
                        command = []
                _managed_processes[pid] = {
                    "process": proc,
                    "command": command,
                    "model": record.get("model"),
                    "display_name": record.get("display_name") or record.get("model_name"),
                    "service_kind": record.get("service_kind", "command"),
                    "service_type": record.get("service_type", "command"),
                    "service_category": record.get("service_category"),
                    "service_id": record.get("service_id"),
                    "host": record.get("host", "0.0.0.0"),
                    "port": record.get("port"),
                    "gpu_indexes": record.get("gpu_indexes", []),
                    "log_file": record.get("log_file"),
                    "started_at": record.get("started_at"),
                    "process_create_time": record.get("process_create_time"),
                }
                record["running"] = True
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
            pass
        _managed_process_records[pid] = record

    _managed_process_records_loaded = True
    _sync_current_from_managed(persist=False)


def _command_tokens(command: str) -> list:
    """校验启动命令的引号，并返回用于识别模型和端口的 token。"""
    if not command or not command.strip():
        raise HTTPException(status_code=400, detail="启动命令不能为空")
    try:
        tokens = shlex.split(command)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"启动命令解析失败: {e}")
    if not tokens:
        raise HTTPException(status_code=400, detail="启动命令不能为空")
    return tokens


def _find_conda_executable() -> Optional[str]:
    """查找可供后台命令使用的 Conda 可执行文件。"""
    conda_path = shutil.which("conda")
    if conda_path:
        return conda_path
    candidates = []
    conda_exe = os.environ.get("CONDA_EXE")
    if conda_exe:
        candidates.append(Path(conda_exe).expanduser())
    for name in ("miniconda3", "anaconda3", "mambaforge", "miniforge3"):
        candidates.append(Path.home() / name / "bin" / "conda")
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _prepare_service_command(command: str) -> str:
    """为后台环境补全命令依赖，保留用户保存的原始命令。"""
    tokens = _command_tokens(command)
    if not tokens or tokens[0] != "conda":
        return command
    conda_path = _find_conda_executable()
    if not conda_path:
        return command
    return re.sub(r"^\s*conda(?=\s|$)", shlex.quote(conda_path), command, count=1)


def _get_option_value(tokens: list, names: set) -> Optional[str]:
    """从命令参数中读取 --key value 或 --key=value"""
    for i, token in enumerate(tokens):
        for name in names:
            if token == name and i + 1 < len(tokens):
                return tokens[i + 1]
            prefix = f"{name}="
            if token.startswith(prefix):
                return token[len(prefix):]
    return None


def _set_option_value(tokens: list, name: str, value: str) -> list:
    """设置或追加命令参数 --key value"""
    result = list(tokens)
    for i, token in enumerate(result):
        if token == name:
            if i + 1 < len(result):
                result[i + 1] = value
            else:
                result.append(value)
            return result
        prefix = f"{name}="
        if token.startswith(prefix):
            result[i] = f"{name}={value}"
            return result
    result.extend([name, value])
    return result


def _infer_custom_service_name(tokens: list, command: str) -> str:
    """从自定义命令中推断服务名"""
    # Python 的 ``-m`` 表示模块，不应在存在 --model 时误认成模型路径。
    model_value = _get_option_value(tokens, {"--model", "--model-path", "--model_name", "--model-name"})
    if model_value is None:
        model_value = _get_option_value(tokens, {"-m"})
    if model_value:
        name = _model_name_from_value(model_value) or Path(model_value).name
        if name:
            return name
    for token in reversed(tokens):
        if token.startswith("-"):
            continue
        if "/" in token or "\\" in token:
            name = Path(token).name
            if name:
                return name
    return Path(tokens[0]).name if tokens else command[:32]


def _infer_service_category(raw: dict) -> str:
    """从旧服务的名称、模型和命令中推断服务类别。"""
    identity = " ".join(str(raw.get(key) or "") for key in (
        "name", "model", "command", "display_name", "model_name",
    )).lower()
    return "asr" if "asr" in identity else "llm"


def _normalize_custom_service(raw: dict) -> dict:
    """校验并标准化通用本地服务注册数据。"""
    service_id = str(raw.get("id") or f"svc_{uuid.uuid4().hex[:12]}")
    created_at = raw.get("created_at") or time.time()
    name = str(raw.get("name") or "").strip()
    command = str(raw.get("command", "")).strip()
    tokens = _command_tokens(command)
    port_value = _get_option_value(tokens, {"--port"})
    port = None
    if port_value not in (None, ""):
        try:
            parsed_port = int(port_value)
            if 0 < parsed_port <= 65535:
                port = parsed_port
        except (TypeError, ValueError):
            pass
    if not name:
        name = _infer_custom_service_name(tokens, command)
    service_category = str(raw.get("service_category") or "").strip().lower()
    if not service_category:
        service_category = _infer_service_category(raw)
    if service_category not in SERVICE_CATEGORIES:
        raise HTTPException(status_code=400, detail="服务类型只能是 ASR、OCR 或标准 LLM")
    return {
        "id": service_id,
        "name": name,
        "service_type": "command",
        "service_category": service_category,
        "model": None,
        "port": port,
        "gpu_indexes": _parse_gpu_indexes(raw.get("gpu_indexes", [])),
        "command": command,
        "auto_start": bool(raw.get("auto_start", False)),
        "created_at": created_at,
    }


def _migrate_custom_services_to_commands():
    """将旧 llama.cpp / vLLM 注册项迁移为可直接运行的完整命令。"""
    with _settings_lock:
        settings = _load_settings_raw()
        services = settings.get(CUSTOM_SERVICES_KEY, {})
        if not isinstance(services, dict):
            return
        changed = False
        migrated = {}
        for service_id, raw in services.items():
            if not isinstance(raw, dict):
                continue
            data = dict(raw)
            if not str(data.get("command") or "").strip() and data.get("service_type") == "llama":
                binary = str(settings.get("llama_server_path") or "").strip()
                model = str(data.get("model") or "").strip()
                if binary and model:
                    command = [binary, "-m", model]
                    if data.get("port"):
                        command += ["--port", str(data["port"])]
                    extra_args = str(data.get("extra_args") or "").strip()
                    if extra_args:
                        try:
                            command += shlex.split(extra_args)
                        except ValueError:
                            pass
                    data["command"] = shlex.join(command)
            if not str(data.get("command") or "").strip():
                # 无法安全推导命令的旧记录原样保留，避免丢失用户配置。
                migrated[service_id] = raw
                continue
            try:
                normalized = _normalize_custom_service(data)
            except HTTPException:
                migrated[service_id] = raw
                continue
            migrated[normalized["id"]] = normalized
            changed = changed or normalized != raw
        if changed:
            settings[CUSTOM_SERVICES_KEY] = migrated
            _write_settings_raw(settings)


def _to_int(value, default=0) -> int:
    """将 nvidia-smi 的数值字段转为 int，N/A 或空值返回默认值"""
    if value is None:
        return default
    text = str(value).strip()
    if not text or text.upper() == "N/A":
        return default
    try:
        return int(float(text))
    except ValueError:
        return default


def _get_gpu_history_hours(settings: Optional[dict] = None) -> float:
    """读取 GPU 历史小时数设置，默认 2 小时"""
    if settings is None:
        settings = _load_settings()
    try:
        hours = float(settings.get("gpu_history_hours", 2))
    except (TypeError, ValueError):
        hours = 2
    return min(max(hours, 0.25), 168)


def _load_gpu_history() -> dict:
    """从 settings.json 读取 GPU 历史"""
    _migrate_legacy_state_files()
    data = _load_settings_raw().get(GPU_HISTORY_KEY, {})
    if isinstance(data, dict) and isinstance(data.get("samples"), list):
        return data
    return {"samples": []}


def _save_gpu_history(data: dict):
    """保存 GPU 历史到 settings.json"""
    _save_settings_state(GPU_HISTORY_KEY, data)


def _append_gpu_history_sample(gpus: list, retention_hours: float):
    """按最小采样间隔写入 GPU 历史；保留时长与前端查看窗口解耦"""
    global _last_gpu_sample_ts

    now = time.time()
    with _gpu_history_lock:
        if now - _last_gpu_sample_ts < GPU_SAMPLE_INTERVAL_SECONDS:
            return

        history = _load_gpu_history()
        sample = {
            "timestamp": now,
            "gpus": [
                {
                    "index": gpu["index"],
                    "name": gpu.get("name", ""),
                    "gpu_util": gpu.get("gpu_util", 0),
                    "used_mem": gpu.get("used_mem"),
                    "total_mem": gpu.get("total_mem"),
                }
                for gpu in gpus
            ],
        }
        # 前端提供 24 小时查看窗口，因此即使用户保留设置较小，也至少保留 25 小时。
        keep_seconds = (max(retention_hours, GPU_HISTORY_UI_MAX_HOURS) + 1) * 3600
        cutoff = now - keep_seconds
        samples = [
            s for s in history.get("samples", [])
            if float(s.get("timestamp", 0) or 0) >= cutoff
        ]
        samples.append(sample)
        _save_gpu_history({"samples": samples})
        _last_gpu_sample_ts = now


def _history_by_gpu(history_hours: float) -> dict:
    """按 GPU index 整理最近 X 小时 util 历史"""
    cutoff = time.time() - history_hours * 3600
    history = _load_gpu_history()
    by_gpu = {}
    for sample in history.get("samples", []):
        ts = float(sample.get("timestamp", 0) or 0)
        if ts < cutoff:
            continue
        for gpu in sample.get("gpus", []):
            index = _to_int(gpu.get("index"), default=-1)
            if index < 0:
                continue
            point = {
                "timestamp": ts,
                "gpu_util": _to_int(gpu.get("gpu_util")),
            }
            used_mem = gpu.get("used_mem")
            total_mem = gpu.get("total_mem")
            if isinstance(used_mem, (int, float)) and isinstance(total_mem, (int, float)):
                point["used_mem"] = used_mem
                point["total_mem"] = total_mem
            by_gpu.setdefault(index, []).append(point)
    return by_gpu


def _gpus_from_history(history_hours: float) -> list:
    """nvidia-smi 不可用时，从本地历史文件恢复每卡波形数据"""
    history = _load_gpu_history()
    by_gpu = _history_by_gpu(history_hours)
    latest = {}
    for sample in history.get("samples", []):
        ts = float(sample.get("timestamp", 0) or 0)
        for gpu in sample.get("gpus", []):
            index = _to_int(gpu.get("index"), default=-1)
            if index < 0:
                continue
            if index not in latest or ts >= latest[index]["timestamp"]:
                latest[index] = {
                    "timestamp": ts,
                    "name": gpu.get("name", f"GPU {index}"),
                    "gpu_util": _to_int(gpu.get("gpu_util")),
                    "used_mem": gpu.get("used_mem"),
                    "total_mem": gpu.get("total_mem"),
                }

    gpus = []
    for index in sorted(by_gpu):
        info = latest.get(index, {})
        gpus.append({
            "index": index,
            "name": info.get("name", f"GPU {index}"),
            "driver_version": "",
            "uuid": "",
            "bus_id": "",
            "gpu_util": info.get("gpu_util", 0),
            "used_mem": info.get("used_mem"),
            "total_mem": info.get("total_mem"),
            "temperature": None,
            "process_count": 0,
            "users": [],
            "processes": [],
            "history": by_gpu.get(index, []),
            "stale": True,
        })
    return gpus


def _parse_csv_lines(output: str) -> list:
    """解析 nvidia-smi CSV 输出"""
    if not output.strip():
        return []
    return [
        [cell.strip() for cell in row]
        for row in csv.reader(output.splitlines(), skipinitialspace=True)
        if row
    ]


def _run_nvidia_smi(args: list) -> tuple[Optional[list], Optional[str]]:
    """执行 nvidia-smi 查询，返回 CSV 行或错误信息"""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return None, "未找到 nvidia-smi，请确认已安装 NVIDIA 驱动和工具"

    try:
        proc = subprocess.run(
            [nvidia_smi, *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "nvidia-smi 查询超时"
    except OSError as e:
        return None, f"nvidia-smi 执行失败: {e}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return None, detail or f"nvidia-smi 返回错误码 {proc.returncode}"

    return _parse_csv_lines(proc.stdout), None


def _run_nvidia_smi_text(args: list) -> tuple[Optional[str], Optional[str]]:
    """执行 nvidia-smi 并保留原始输出，用于解析非 CSV 的进程表。"""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return None, "未找到 nvidia-smi，请确认已安装 NVIDIA 驱动和工具"
    try:
        proc = subprocess.run(
            [nvidia_smi, *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "nvidia-smi 查询超时"
    except OSError as exc:
        return None, f"nvidia-smi 执行失败: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return None, detail or f"nvidia-smi 返回错误码 {proc.returncode}"
    return proc.stdout, None


def _model_name_from_value(value: str, require_model_hint: bool = False) -> Optional[str]:
    """从模型参数值中提取可读模型名"""
    if not value:
        return None
    text = value.strip().strip("'\"")
    if not text or text.startswith("-"):
        return None
    if text.lower().endswith(".gguf"):
        return Path(text).name
    if "/" in text or "\\" in text:
        name = Path(text).name
        if name and (
            not require_model_hint
            or re.search(r"(model|gguf|llama|qwen|deepseek|mistral|mixtral|gemma|yi|hy-)", name, re.I)
        ):
            return name
        return None
    if re.search(r"(model|gguf|llama|qwen|deepseek|mistral|mixtral|gemma|yi|hy-)", text, re.I):
        return text
    return None


def _infer_model_name(cmdline: list) -> str:
    """从进程命令行推断模型名，无法识别返回 Unknown"""
    if not cmdline:
        return "Unknown"

    tokens = [str(t) for t in cmdline if str(t).strip()]
    model_flags = {"--model", "-m", "--model-path", "--model_name", "--model-name"}
    model_prefixes = (
        "--model=",
        "--model-path=",
        "--model_name=",
        "--model-name=",
    )

    for i, token in enumerate(tokens):
        for prefix in model_prefixes:
            if token.startswith(prefix):
                name = _model_name_from_value(token[len(prefix):])
                if name:
                    return name
        if token in model_flags and i + 1 < len(tokens):
            name = _model_name_from_value(tokens[i + 1])
            if name:
                return name

    for token in tokens:
        if token.lower().endswith(".gguf"):
            return Path(token.strip("'\"")).name

    for token in tokens:
        name = _model_name_from_value(token, require_model_hint=True)
        if name:
            return name

    return "Unknown"


def _get_process_detail(pid: int) -> dict:
    """读取进程用户名和命令行，权限不足时返回兜底值"""
    detail = {
        "username": "Unknown",
        "command": "",
        "cmdline": [],
    }
    try:
        proc = psutil.Process(pid)
        try:
            detail["username"] = proc.username() or "Unknown"
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            pass
        try:
            cmdline = proc.cmdline()
            detail["cmdline"] = cmdline
            detail["command"] = shlex.join(cmdline) if cmdline else ""
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            pass
    except (psutil.AccessDenied, psutil.NoSuchProcess, ValueError):
        pass
    return detail


def _current_service_pid_set() -> set[int]:
    """返回当前管理服务自身及其祖先 PID，禁止通过 GPU 进程接口停止。"""
    protected = {os.getpid()}
    try:
        proc = psutil.Process(os.getpid())
        for parent in proc.parents():
            if parent.pid == 1:
                break
            protected.add(parent.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        pass
    return protected


def _is_protected_gpu_process(pid: int, process_name: str = "", command: str = "") -> bool:
    """识别桌面组件和当前管理服务，避免误停图形会话或 HannisHub。"""
    if pid <= 1 or pid in _current_service_pid_set():
        return True
    candidates = {Path(str(process_name or "")).name.lower()}
    try:
        for token in shlex.split(command or ""):
            candidates.add(Path(token).name.lower())
    except ValueError:
        candidates.add(Path(str(command or "")).name.lower())
    return bool(candidates & GPU_PROTECTED_PROCESS_NAMES)


def _stop_external_process(pid: int) -> str:
    """停止一个非受管 GPU 进程；只做终止，不修改受管进程记录。"""
    if pid <= 1:
        raise HTTPException(status_code=400, detail="不能停止系统关键进程")
    if pid in _current_service_pid_set():
        raise HTTPException(status_code=400, detail="不能停止 HannisHub 管理服务")
    try:
        proc = psutil.Process(pid)
        process_name = proc.name()
        command = " ".join(proc.cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError) as exc:
        raise HTTPException(status_code=404, detail="进程不存在或无法读取") from exc
    if _is_protected_gpu_process(pid, process_name, command):
        raise HTTPException(status_code=400, detail="桌面图形进程受保护，不能在此停止")
    try:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        return f"{process_name}({pid})"
    except psutil.NoSuchProcess:
        return f"{process_name}({pid})"
    except (psutil.AccessDenied, PermissionError) as exc:
        raise HTTPException(status_code=403, detail="没有权限停止该进程") from exc
    except psutil.Error as exc:
        raise HTTPException(status_code=500, detail=f"停止进程失败: {exc}") from exc


def _is_process_running(proc) -> bool:
    """判断 Popen 或 psutil.Process 是否仍在运行"""
    if proc is None:
        return False
    if isinstance(proc, subprocess.Popen):
        return proc.poll() is None
    if isinstance(proc, psutil.Process):
        try:
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
    return False


def _sync_current_from_managed(persist: bool = True):
    """用最新存活的受管实例同步旧版单实例状态"""
    global _current_process, _current_command, _current_model, _current_port, _current_host

    _restore_managed_process_records()
    live_items = [
        item for item in _managed_processes.values()
        if _is_process_running(item.get("process"))
    ]
    dead_pids = [
        pid for pid, item in _managed_processes.items()
        if not _is_process_running(item.get("process"))
    ]
    for pid in dead_pids:
        if pid in _managed_process_records:
            _managed_process_records[pid]["running"] = False
        _managed_processes.pop(pid, None)

    for pid, item in _managed_processes.items():
        _managed_process_records[pid] = _record_from_item(pid, item, running=True)

    if not live_items:
        _current_process = None
        _current_command = None
        _current_model = None
        _current_port = None
        _current_host = None
        if persist:
            _save_managed_process_records_file()
        return

    latest = max(live_items, key=lambda item: item.get("started_at", 0))
    _current_process = latest["process"]
    _current_command = latest["command"]
    _current_model = latest["model"]
    _current_port = latest["port"]
    _current_host = latest["host"]
    if persist:
        _save_managed_process_records_file()


def _managed_process_snapshot() -> dict[int, dict]:
    """获取当前存活受管进程快照"""
    with _process_lock:
        _sync_current_from_managed()
        result = {}
        for pid, item in _managed_processes.items():
            proc = item["process"]
            if not _is_process_running(proc):
                continue
            model_value = item.get("model") or ""
            display_name = item.get("display_name") or Path(model_value).name
            result[pid] = {
                "pid": pid,
                "model": item.get("model"),
                "model_name": display_name,
                "display_name": display_name,
                "service_kind": item.get("service_kind", "command"),
                "service_type": item.get("service_type", "command"),
                "service_category": item.get("service_category", "llm"),
                "service_id": item.get("service_id"),
                "host": item["host"],
                "port": item["port"],
                "url": f"http://{item['host']}:{item['port']}" if item.get("host") and item.get("port") else None,
                "proxy_url": f"/llama-process/{pid}/" if item.get("port") else None,
                "command": shlex.join(item["command"]),
                "command_tokens": item["command"],
                "gpu_indexes": item.get("gpu_indexes", []),
                "log_file": item.get("log_file"),
                "started_at": item.get("started_at"),
                "process_create_time": item.get("process_create_time"),
                "running": True,
            }
        return result


def _managed_process_records_snapshot() -> list:
    """获取当前运行期所有已知受管进程记录"""
    live = _managed_process_snapshot()
    records = {pid: dict(record) for pid, record in _managed_process_records.items()}
    for pid, record in live.items():
        records[pid] = {**records.get(pid, {}), **record, "running": True}
    return sorted(records.values(), key=lambda item: item.get("started_at") or 0, reverse=True)


def _managed_process_pid_map(managed: dict[int, dict]) -> dict[int, int]:
    """建立受管 PID 及其子进程 PID 到受管根 PID 的映射"""
    result = {}
    for root_pid in managed:
        result[root_pid] = root_pid
        try:
            root_proc = psutil.Process(root_pid)
            for child in root_proc.children(recursive=True):
                result[child.pid] = root_pid
        except (psutil.AccessDenied, psutil.NoSuchProcess, ValueError):
            continue
    return result


def _create_process_log_path(service_kind: str, display_name: str, port: Optional[int]) -> Path:
    """为受管进程生成日志文件路径"""
    safe_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", display_name).strip("_") or service_kind
    ts = time.strftime("%Y%m%d-%H%M%S")
    log_dir = APP_DIR / "logs" / "services"
    log_dir.mkdir(parents=True, exist_ok=True)
    port_label = str(port) if port else "process"
    return log_dir / f"{service_kind}-{safe_name}-{port_label}-{ts}.log"


def _parse_gpu_indexes(value) -> list[int]:
    """解析前端传入的 GPU index 列表"""
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",") if p.strip()]
    elif isinstance(value, list):
        parts = value
    else:
        raise HTTPException(status_code=400, detail="GPU 选择格式错误")

    result = []
    for part in parts:
        try:
            index = int(part)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"GPU index 非法: {part}")
        if index < 0:
            raise HTTPException(status_code=400, detail=f"GPU index 非法: {part}")
        if index not in result:
            result.append(index)
    return result


def _managed_process_on_port(port: int) -> Optional[int]:
    """返回占用端口的受管进程 PID"""
    for pid, item in _managed_processes.items():
        if item.get("port") == port and _is_process_running(item.get("process")):
            return pid
    return None


def _parse_nvidia_smi_process_rows(output: str) -> list[dict]:
    """解析 nvidia-smi 默认进程表，包含 compute 与 graphics 进程。"""
    rows: list[dict] = []
    for line in output.splitlines():
        text = line.strip()
        if not text.startswith("|") or not text.endswith("|"):
            continue
        match = re.fullmatch(
            r"\s*(\d+)\s+(?:\S+\s+){2}(\d+)\s+([CG])\s+(.+?)\s+([0-9.]+)\s*([KMGT]iB)\s*",
            text[1:-1],
            re.I,
        )
        if not match:
            continue
        value = float(match.group(5))
        unit = match.group(6).upper()
        multiplier = {"KIB": 1 / 1024, "MIB": 1, "GIB": 1024, "TIB": 1024 * 1024}
        rows.append({
            "gpu_index": _to_int(match.group(1), default=-1),
            "pid": _to_int(match.group(2), default=-1),
            "process_type": match.group(3).upper(),
            "process_name": match.group(4) or "unknown",
            "used_mem": int(value * multiplier.get(unit, 1)),
        })
    return rows


def _collect_gpu_status(history_hours: Optional[float] = None) -> dict:
    """采集 GPU 和进程信息；history_hours 为空时使用全局设置"""
    settings = _load_settings()
    if history_hours is None:
        history_hours = _get_gpu_history_hours(settings)
    managed = _managed_process_snapshot()
    managed_pid_map = _managed_process_pid_map(managed)
    gpu_fields = [
        "index",
        "name",
        "driver_version",
        "uuid",
        "pci.bus_id",
        "utilization.gpu",
        "memory.used",
        "memory.total",
        "temperature.gpu",
    ]
    gpu_rows, gpu_error = _run_nvidia_smi([
        f"--query-gpu={','.join(gpu_fields)}",
        "--format=csv,noheader,nounits",
    ])
    if gpu_error:
        history_gpus = _gpus_from_history(history_hours)
        return {
            "ok": bool(history_gpus),
            "error": gpu_error,
            "stale": bool(history_gpus),
            "history_hours": history_hours,
            "managed_processes": list(managed.values()),
            "gpu_processes": [],
            "gpus": history_gpus,
        }

    gpus = []
    uuid_to_gpu = {}
    bus_id_to_gpu = {}
    for row in gpu_rows or []:
        if len(row) < len(gpu_fields):
            continue
        gpu = {
            "index": _to_int(row[0]),
            "name": row[1],
            "driver_version": row[2],
            "uuid": row[3],
            "bus_id": row[4],
            "gpu_util": _to_int(row[5]),
            "used_mem": _to_int(row[6]),
            "total_mem": _to_int(row[7]),
            "temperature": _to_int(row[8]),
            "process_count": 0,
            "users": [],
            "processes": [],
        }
        gpus.append(gpu)
        if gpu["uuid"]:
            uuid_to_gpu[gpu["uuid"]] = gpu
        if gpu["bus_id"]:
            bus_id_to_gpu[gpu["bus_id"]] = gpu

    retention_hours = max(_get_gpu_history_hours(settings), GPU_HISTORY_UI_MAX_HOURS)
    _append_gpu_history_sample(gpus, retention_hours)
    history = _history_by_gpu(history_hours)
    for gpu in gpus:
        gpu["history"] = history.get(gpu["index"], [])

    compute_fields = ["gpu_uuid", "gpu_bus_id", "pid", "used_memory", "process_name"]
    compute_rows, compute_error = _run_nvidia_smi([
        f"--query-compute-apps={','.join(compute_fields)}",
        "--format=csv,noheader,nounits",
    ])
    process_output, process_table_error = _run_nvidia_smi_text([])
    process_rows = _parse_nvidia_smi_process_rows(process_output or "")
    process_error = compute_error or process_table_error
    compute_memory_by_pid = {
        _to_int(row[2], default=-1): _to_int(row[3])
        for row in (compute_rows or [])
        if len(row) >= len(compute_fields)
    }
    gpu_index_to_gpu = {gpu["index"]: gpu for gpu in gpus}

    managed_rows = {}

    def _merge_managed_gpu_row(root_pid: int, gpu: dict, process: dict):
        """将同一个受管服务在多张 GPU 上的占用合并成一行"""
        managed_info = managed.get(root_pid, {})
        row = managed_rows.setdefault(root_pid, {
            **managed_info,
            "gpu": [],
            "gpu_name": [],
            "gpu_util": 0,
            "used_mem": 0,
            "total_mem": 0,
            "temperature": None,
            "username": process.get("username", "Unknown"),
            "process_name": process.get("process_name", ""),
            "gpu_process_pids": [],
        })
        if gpu["index"] not in row["gpu"]:
            row["gpu"].append(gpu["index"])
        if gpu["name"] and gpu["name"] not in row["gpu_name"]:
            row["gpu_name"].append(gpu["name"])
        row["gpu_util"] = max(_to_int(row.get("gpu_util")), _to_int(gpu.get("gpu_util")))
        row["used_mem"] = _to_int(row.get("used_mem")) + _to_int(process.get("used_mem"))
        if gpu["index"] not in row.setdefault("_total_mem_indexes", []):
            row["_total_mem_indexes"].append(gpu["index"])
            row["total_mem"] = _to_int(row.get("total_mem")) + _to_int(gpu.get("total_mem"))
        temp = gpu.get("temperature")
        if temp is not None:
            row["temperature"] = temp if row["temperature"] is None else max(row["temperature"], temp)
        if process.get("username") and row["username"] == "Unknown":
            row["username"] = process["username"]
        if process.get("process_name") and not row["process_name"]:
            row["process_name"] = process["process_name"]
        gpu_pid = process.get("gpu_pid")
        if gpu_pid and gpu_pid not in row["gpu_process_pids"]:
            row["gpu_process_pids"].append(gpu_pid)
    gpu_processes: list[dict] = []
    if not process_table_error:
        for row in process_rows:
            gpu = gpu_index_to_gpu.get(row["gpu_index"])
            gpu_pid = row["pid"]
            if gpu is None or gpu_pid <= 0:
                continue
            proc_detail = _get_process_detail(gpu_pid)
            if _is_protected_gpu_process(
                gpu_pid,
                row.get("process_name", ""),
                proc_detail.get("command", ""),
            ):
                continue

            root_pid = managed_pid_map.get(gpu_pid, gpu_pid)
            managed_info = managed.get(root_pid, {})
            is_managed = root_pid in managed
            process = {
                "pid": root_pid,
                "gpu_pid": gpu_pid,
                "gpu_index": gpu["index"],
                "process_type": row.get("process_type"),
                "used_mem": compute_memory_by_pid.get(gpu_pid, row.get("used_mem")),
                "process_name": row.get("process_name") or proc_detail.get("command") or "unknown",
                "username": proc_detail["username"],
                "command": managed_info.get("command") or proc_detail["command"],
                "model_name": managed_info.get("model_name") or _infer_model_name(proc_detail["cmdline"]),
                "model": managed_info.get("model"),
                "display_name": managed_info.get("display_name") or managed_info.get("model_name") or row.get("process_name"),
                "service_id": managed_info.get("service_id"),
                "host": managed_info.get("host"),
                "port": managed_info.get("port"),
                "url": managed_info.get("url"),
                "proxy_url": managed_info.get("proxy_url"),
                "gpu_indexes": managed_info.get("gpu_indexes", []),
                "started_at": managed_info.get("started_at"),
                "managed": is_managed,
            }
            gpu["processes"].append(process)
            gpu_processes.append(process)
            if is_managed:
                _merge_managed_gpu_row(root_pid, gpu, process)

    for gpu in gpus:
        users = sorted({
            p["username"]
            for p in gpu["processes"]
            if p.get("username") and p.get("username") != "Unknown"
        })
        gpu["process_count"] = len(gpu["processes"])
        gpu["users"] = users

    managed_processes = []
    for pid, item in managed.items():
        row = managed_rows.get(pid, {})
        if not row:
            fallback_gpus = [
                gpu for gpu in gpus
                if gpu["index"] in (item.get("gpu_indexes") or [])
            ]
            if fallback_gpus:
                row = {
                    "gpu": [gpu["index"] for gpu in fallback_gpus],
                    "gpu_name": [gpu["name"] for gpu in fallback_gpus if gpu.get("name")],
                    "gpu_util": max(_to_int(gpu.get("gpu_util")) for gpu in fallback_gpus),
                    "used_mem": None,
                    "total_mem": sum(_to_int(gpu.get("total_mem")) for gpu in fallback_gpus),
                    "temperature": max(_to_int(gpu.get("temperature")) for gpu in fallback_gpus),
                }
        if row:
            row = dict(row)
            row.pop("_total_mem_indexes", None)
            if isinstance(row.get("gpu"), list):
                row["gpu"] = ", ".join(str(v) for v in row["gpu"])
            if isinstance(row.get("gpu_name"), list):
                row["gpu_name"] = ", ".join(row["gpu_name"])
        managed_processes.append({
            **item,
            "gpu": None,
            "gpu_name": "",
            "gpu_util": None,
            "used_mem": None,
            "total_mem": None,
            "temperature": None,
            "username": "Unknown",
            "process_name": "",
            **row,
        })

    return {
        "ok": True,
        "error": process_error,
        "stale": False,
        "history_hours": history_hours,
        "managed_processes": managed_processes,
        "gpu_processes": gpu_processes,
        "gpus": gpus,
    }


def _build_command(settings: dict, overrides: dict) -> list:
    """拼接 llama-server 启动命令：基础参数 + extra_args"""
    s = {**settings, **overrides}
    cmd = [s["llama_server_path"], "-m", s["model"]]
    cmd += ["--host", str(s.get("host", "0.0.0.0"))]
    cmd += ["--port", str(s.get("port", 8080))]

    extra = s.get("extra_args", "").strip()
    if extra:
        cmd += shlex.split(extra)

    return cmd


def _build_custom_command(service: dict) -> list:
    """构建自定义服务启动命令，按注册命令原样执行"""
    cmd = _command_tokens(service["command"])
    if not cmd or cmd[0] != "conda":
        return cmd

    # 后台以 systemd 等方式启动时，PATH 可能未包含 Conda 的安装目录。
    # 为 conda run 解析绝对路径，避免 Qwen3-ASR 等服务因找不到 conda 而无法启动。
    conda_path = shutil.which("conda")
    if not conda_path:
        candidates = []
        conda_exe = os.environ.get("CONDA_EXE")
        if conda_exe:
            candidates.append(Path(conda_exe).expanduser())
        for name in ("miniconda3", "anaconda3", "mambaforge", "miniforge3"):
            candidates.append(Path.home() / name / "bin" / "conda")

        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                conda_path = str(candidate)
                break

    if conda_path:
        cmd[0] = conda_path
    return cmd


def _kill_port_occupant(port: int, protected: list) -> Optional[dict]:
    """
    杀掉占用指定端口的进程。
    返回被杀进程信息 {"pid": ..., "name": ...} 或 None。
    """
    if port in protected:
        return None

    killed = []
    for conn in psutil.net_connections(kind="inet"):
        if conn.laddr and conn.laddr.port == port and conn.status == "LISTEN":
            pid = conn.pid
            if pid is None or pid == 1:
                continue
            try:
                proc = psutil.Process(pid)
                proc_name = proc.name()
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except psutil.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                killed.append({"pid": pid, "name": proc_name})
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    return killed[0] if killed else None


def _stop_one_process(item: dict) -> str:
    """停止单个受管进程"""
    proc = item["process"]
    info = f"PID {proc.pid}"
    processes = []
    try:
        root = psutil.Process(proc.pid)
        processes = root.children(recursive=True) + [root]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass

    if processes:
        for child in processes:
            try:
                child.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        gone, alive = psutil.wait_procs(processes, timeout=3)
        for child in alive:
            try:
                child.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        psutil.wait_procs(alive, timeout=2)
    elif _is_process_running(proc):
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except (subprocess.TimeoutExpired, psutil.TimeoutExpired):
            proc.kill()
            proc.wait(timeout=2)
    _managed_processes.pop(proc.pid, None)
    if proc.pid in _managed_process_records:
        _managed_process_records[proc.pid]["running"] = False
    return info


def _clear_service_log():
    """清空服务日志文件"""
    try:
        settings = _load_settings()
        log_file = settings.get("log_file", "./logs/llama-server.log")
        log_path = Path(log_file)
        if not log_path.is_absolute():
            log_path = APP_DIR / log_path
        if log_path.exists():
            open(log_path, "w", encoding="utf-8").close()
    except OSError:
        pass


def _stop_process_internal(pid: Optional[int] = None, clear_log: bool = True) -> Optional[str]:
    """停止受管 llama-server 进程，pid 为空时停止全部"""
    _sync_current_from_managed()
    stopped = []

    if pid is not None:
        item = _managed_processes.get(pid)
        if item is None:
            return None
        stopped.append(_stop_one_process(item))
    else:
        for item in list(_managed_processes.values()):
            stopped.append(_stop_one_process(item))

    _sync_current_from_managed()
    if clear_log and stopped:
        _clear_service_log()

    return ", ".join(stopped) if stopped else None


# ── 常驻服务自动拉起 ──────────────────────────────────────
AUTO_START_INTERVAL_SECONDS = 30
# 用户在网页上手动停止的常驻服务，本次后端运行期间不再自动拉起；后端重启后恢复。
_auto_start_paused: set[str] = set()


def _adopt_external_service(service: dict) -> Optional[int]:
    """识别不是由网页按钮启动的同一服务（如终端或 systemd 拉起），纳入受管进程。

    判定依据：服务端口的监听进程，其自身或祖先进程的命令行包含注册命令里的绝对路径参数
    （模型目录或启动脚本）。纳入时以满足条件的最上层祖先作为受管根进程。
    """
    port = service.get("port")
    if not port:
        return None
    try:
        tokens = shlex.split(service.get("command") or "")
    except ValueError:
        return None
    markers = [t for t in tokens if t.startswith("/") and len(t) > 8]
    if not markers:
        return None
    try:
        conns = psutil.net_connections(kind="tcp")
    except (psutil.AccessDenied, OSError):
        return None
    listeners = {c.pid for c in conns if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid}
    for lpid in listeners:
        try:
            chain = [psutil.Process(lpid)]
            while len(chain) < 8:
                parent = chain[-1].parent()
                if parent is None or parent.pid <= 1:
                    break
                chain.append(parent)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        matched = []
        for proc in chain:
            try:
                cmdline = " ".join(proc.cmdline())
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                break
            if any(m in cmdline for m in markers):
                matched.append(proc)
            elif matched:
                break
        if not matched:
            continue
        root = matched[-1]
        if root.pid in _managed_processes:
            return root.pid
        gpu_indexes = _parse_gpu_indexes(service.get("gpu_indexes") or [])
        _managed_processes[root.pid] = {
            "process": root,
            "command": tokens,
            "model": f"command:{service['id']}",
            "display_name": service["name"],
            "service_kind": "command",
            "service_type": "command",
            "service_category": service.get("service_category", "llm"),
            "service_id": service["id"],
            "host": "127.0.0.1",
            "port": port,
            "gpu_indexes": gpu_indexes,
            "log_file": None,
            "started_at": root.create_time(),
            "process_create_time": root.create_time(),
        }
        _managed_process_records[root.pid] = _record_from_item(root.pid, _managed_processes[root.pid], running=True)
        _save_managed_process_records_file()
        logger.info("已识别外部启动的服务 %s（PID %s）", service["name"], root.pid)
        return root.pid
    return None


async def ensure_auto_start_services():
    """对标记 auto_start 的服务：已在运行则识别纳管，未运行则拉起。"""
    for service in list(_load_custom_services().values()):
        service_id = service.get("id")
        if not service.get("auto_start") or service_id in _auto_start_paused:
            continue
        with _process_lock:
            _sync_current_from_managed()
            running = any(
                item.get("service_id") == service_id and _is_process_running(item.get("process"))
                for item in _managed_processes.values()
            )
            if not running:
                running = await asyncio.to_thread(_adopt_external_service, service) is not None
        if running:
            continue
        # 端口被其他进程占用时不强行启动，避免与别的服务（如 8085 上的 LLM）冲突
        port = service.get("port")
        if port and await asyncio.to_thread(_port_in_use, int(port)):
            continue
        try:
            await start_server({"service_id": service_id})
            logger.info("已自动拉起常驻服务 %s", service.get("name"))
        except Exception as exc:
            logger.warning("自动拉起 %s 失败: %s", service.get("name"), exc)


def _port_in_use(port: int) -> bool:
    """判断本机端口是否已有监听进程。"""
    try:
        return any(
            c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
            for c in psutil.net_connections(kind="tcp")
        )
    except (psutil.AccessDenied, OSError):
        return False


async def auto_start_watchdog():
    """后台循环：保证常驻服务持续运行。"""
    while True:
        try:
            await ensure_auto_start_services()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("常驻服务巡检异常: %s", exc)
        await asyncio.sleep(AUTO_START_INTERVAL_SECONDS)


# ── Qwen3 ASR 音频转写 ────────────────────────────────────

def _is_asr_service(item: dict) -> bool:
    """判断受管实例是否为 ASR 服务，兼容未迁移的旧进程记录。"""
    category = str(item.get("service_category") or "").lower()
    if category in SERVICE_CATEGORIES:
        return category == "asr"
    service_id = item.get("service_id")
    if service_id:
        service = _load_custom_services().get(service_id)
        if isinstance(service, dict):
            return service.get("service_category") == "asr"
    return _infer_service_category(item) == "asr"


def _get_asr_service_item() -> dict:
    """读取唯一运行中的 ASR 受管实例。"""
    with _process_lock:
        _sync_current_from_managed()
        matches = [
            (pid, item) for pid, item in _managed_processes.items()
            if _is_process_running(item.get("process")) and _is_asr_service(item)
        ]
        if not matches:
            raise HTTPException(status_code=404, detail="没有运行中的 ASR 服务")
        if len(matches) > 1:
            raise HTTPException(status_code=409, detail="检测到多个 ASR 服务，请仅保留一个运行实例")
        pid, item = matches[0]
        return {
            "pid": pid,
            "port": item.get("port"),
            "display_name": item.get("display_name") or "Qwen3-ASR-1.7B",
            "command": list(item.get("command") or []),
        }


def get_running_ocr_service() -> dict:
    """返回运行中的小米 OCR 受管实例，供 Hub 的 OCR 识别记录模块调用其接口。"""
    with _process_lock:
        _sync_current_from_managed()
        for pid, item in _managed_processes.items():
            if item.get("service_id") == "xiaomi_ocr_0" and _is_process_running(item.get("process")) and item.get("port"):
                return {"pid": pid, "port": item.get("port")}
    raise HTTPException(status_code=503, detail="OCR 服务未运行，请先启动 Xiaomi OCR 0")


def get_running_asr_service() -> dict:
    """返回唯一运行中的 ASR 实例信息，供同进程的提示词模块复用。"""
    return _get_asr_service_item()


def transcribe_with_managed_asr(
    item: dict, input_path: Path, work_dir: Path, on_progress=None,
) -> dict:
    """使用受管 ASR 的 FFmpeg 切片流程同步转写一个音频文件。"""
    with _asr_task_semaphore:
        return _transcribe_qwen3_asr(item, input_path, work_dir, on_progress)


def transcribe_realtime_with_managed_asr(
    item: dict, audio_bytes: bytes, duration: float = 10.0,
) -> str:
    """将 WAV 音频直接提交给受管本机 ASR，供实时语音输入的滚动转写与停止后的整段重转写。"""
    port = int(item.get("port") or 0)
    if not port:
        raise RuntimeError("本机 ASR 服务端口无效")
    endpoint = f"http://127.0.0.1:{port}/v1/audio/transcriptions"
    model = _qwen3_asr_model_from_command(item.get("command") or [])
    safe_duration = max(1.0, min(600.0, float(duration or 10.0)))
    # 停止后的重转写片段较长，超时随音频时长放宽
    timeout = httpx.Timeout(max(30.0, safe_duration), connect=3.0)
    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            endpoint,
            data={
                "model": model,
                "response_format": "json",
                "max_completion_tokens": _asr_max_completion_tokens(safe_duration),
            },
            files={"file": ("chunk.wav", audio_bytes, "audio/wav")},
        )
    if response.is_error:
        detail = response.text.strip()[-400:]
        raise RuntimeError(f"本机 ASR 返回 HTTP {response.status_code}：{detail}")
    return _asr_extract_text(response.json())


def _qwen3_asr_model_from_command(command: list) -> str:
    """从 qwen-asr-serve 命令中读取模型位置。"""
    tokens = []
    for token in command:
        try:
            tokens.extend(shlex.split(str(token)))
        except ValueError:
            tokens.append(str(token))
    for index, token in enumerate(tokens):
        if Path(str(token)).name == "qwen-asr-serve" and index + 1 < len(tokens):
            model = str(tokens[index + 1]).strip()
            if model and not model.startswith("-"):
                return model
    model = _get_option_value(tokens, {"--model", "-m", "--model-path"})
    return model or "Qwen3-ASR-1.7B"


def _asr_max_completion_tokens(duration: float) -> int:
    """按片段时长限制生成 token 数，避免噪声触发无限重复输出。"""
    return max(
        ASR_MIN_COMPLETION_TOKENS,
        min(ASR_MAX_COMPLETION_TOKENS, math.ceil(duration * ASR_COMPLETION_TOKENS_PER_SECOND)),
    )


def _export_asr_chunk(input_path: Path, chunk_path: Path, start: float, end: float) -> int:
    """导出一个 FLAC 转写片段并返回其实际文件大小。"""
    return export_flac_chunk(input_path, chunk_path, start, end)


def _asr_split_count_for_size(duration: float, file_size: int) -> int:
    """根据本机 ASR 的 16 MB 目标大小估算二次切片数。"""
    return split_count_for_size(duration, file_size, ASR_TARGET_CHUNK_BYTES, ASR_MIN_CHUNK_SECONDS)


def _asr_extract_text(response: dict) -> str:
    """兼容 Qwen ASR 的 text 与 OpenAI choices 两种返回格式。"""
    text = response.get("text")
    if not isinstance(text, str):
        choices = response.get("choices")
        if isinstance(choices, list) and choices:
            text = choices[0].get("message", {}).get("content")
    if not isinstance(text, str):
        return ""
    text = re.sub(r"language\s+\S+\s*<asr_text>", " ", text, flags=re.I)
    text = text.replace("<asr_text>", " ")
    text = re.sub(r"\s+", " ", text).strip()
    if text:
        compact = re.sub(r"[\s\W]+", "", text, flags=re.UNICODE)
        # 噪声片段可能让模型无限输出同一个短词；唯一字符占比极低时视为无效语音。
        # 正常英文也会反复使用少量字母，阈值必须明显低于自然语音的观测值。
        if len(compact) >= 240 and len(set(compact)) / len(compact) < 0.02:
            return ""
    return text


def _asr_upload_suffix(filename: str) -> str:
    """返回可安全用于临时文件的扩展名；未知格式仍交给 FFmpeg 按内容探测。"""
    suffix = Path(filename).suffix.lower()
    if re.fullmatch(rf"\.[a-z0-9]{{1,{ASR_MAX_FILENAME_SUFFIX_LENGTH}}}", suffix):
        return suffix
    return ".bin"


def _wait_for_asr_ready(on_progress=None) -> dict:
    """等待唯一受管 ASR 的健康接口就绪，避免模型初始化期间发起转写。"""
    if on_progress:
        on_progress("queued", 0, "正在等待 ASR 服务初始化完成")
    deadline = time.monotonic() + ASR_READY_TIMEOUT_SECONDS
    with httpx.Client(timeout=httpx.Timeout(3.0, connect=1.0)) as client:
        while True:
            try:
                item = _get_asr_service_item()
                port = int(item.get("port") or 0)
                if port and client.get(f"http://127.0.0.1:{port}/health").is_success:
                    return item
            except (HTTPException, httpx.HTTPError, ValueError, TypeError):
                pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("等待 ASR 服务就绪超时，请检查服务进程和日志；原始音频已保留")
            time.sleep(min(ASR_READY_POLL_SECONDS, remaining))


def _transcribe_qwen3_asr(item: dict, input_path: Path, work_dir: Path, on_progress=None) -> dict:
    """等待服务就绪后，按时长和大小切片并逐片请求本机 ASR。"""
    item = _wait_for_asr_ready(on_progress)
    if on_progress:
        on_progress("processing", 0, "正在读取音频信息")
    total_duration = _asr_probe_duration(input_path)
    if on_progress:
        on_progress("processing", 1, f"已读取音频时长：{total_duration:.1f} 秒")
    chunks = _asr_build_chunks(
        _asr_speech_intervals(
            input_path,
            total_duration,
            lambda value: on_progress and on_progress(
                "processing", max(1, round(value * 100)), "FFmpeg 正在分析音频和静音位置"
            ),
        ),
        total_duration,
    )
    if not chunks:
        raise RuntimeError("未从音频中检测到可转写内容")
    if on_progress:
        on_progress("processing", 100, f"FFmpeg 分析完成，已规划 {len(chunks)} 个转写片段")

    endpoint = f"http://127.0.0.1:{int(item['port'])}/v1/audio/transcriptions"
    model = _qwen3_asr_model_from_command(item.get("command") or [])
    # FLAC 的压缩率随音频内容变化很大，不能只按时长判断是否会超过 vLLM
    # 的文件大小限制。导出后超过安全阈值的片段会被继续二分（或多分）。
    pending_chunks = list(chunks)
    completed_chunks = 0
    chunk_serial = 0
    chunk_position = 0
    texts: list[str] = []
    timeout = httpx.Timeout(300.0, connect=10.0)
    with httpx.Client(timeout=timeout) as client:
        while chunk_position < len(pending_chunks):
            start, end = pending_chunks[chunk_position]
            duration = end - start
            chunk_serial += 1
            chunk_path = work_dir / f"chunk-{chunk_serial:03d}.flac"
            total_chunks = len(pending_chunks)
            current_progress = round(completed_chunks / total_chunks * 100)
            if on_progress:
                on_progress(
                    "transcribing", current_progress,
                    f"FFmpeg 正在转码第 {chunk_position + 1}/{total_chunks} 个片段",
                )
            file_size = _export_asr_chunk(input_path, chunk_path, start, end)

            if file_size > ASR_TARGET_CHUNK_BYTES:
                split_count = _asr_split_count_for_size(duration, file_size)
                if split_count < 2:
                    raise RuntimeError(
                        f"第 {completed_chunks + 1} 段 FLAC 大小为 "
                        f"{file_size / 1024 / 1024:.1f} MB，无法在保证至少 "
                        f"{ASR_MIN_CHUNK_SECONDS} 秒长度的前提下继续切分"
                    )
                pending_chunks[chunk_position:chunk_position + 1] = _asr_split_chunk(
                    start, end, split_count
                )
                if on_progress:
                    on_progress("transcribing", current_progress, "片段较大，FFmpeg 正在重新切分")
                try:
                    chunk_path.unlink()
                except OSError:
                    pass
                continue

            with chunk_path.open("rb") as audio_file:
                if on_progress:
                    on_progress(
                        "transcribing", current_progress,
                        f"ASR 正在转写第 {chunk_position + 1}/{total_chunks} 个片段",
                    )
                response = client.post(
                    endpoint,
                    data={
                        "model": model,
                        "response_format": "json",
                        "max_completion_tokens": _asr_max_completion_tokens(duration),
                    },
                    files={"file": (chunk_path.name, audio_file, "audio/flac")},
                )
            if response.is_error:
                detail = response.text.strip()[-1200:]
                # 即使本地阈值以下，也以服务端的实际限制为准，遇到文件过大
                # 的 400 响应继续细分一次，避免服务配置比预期更严格时直接失败。
                if (
                    response.status_code == 400
                    and "Maximum file size exceeded" in detail
                ):
                    split_count = _asr_split_count_for_size(duration, file_size)
                    if split_count >= 2:
                        pending_chunks[chunk_position:chunk_position + 1] = _asr_split_chunk(
                            start, end, split_count
                        )
                        if on_progress:
                            on_progress("transcribing", current_progress, "服务限制文件大小，正在重新切分")
                        try:
                            chunk_path.unlink()
                        except OSError:
                            pass
                        continue
                raise RuntimeError(
                    f"第 {completed_chunks + 1} 段转写失败（HTTP "
                    f"{response.status_code}）：{detail}"
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError(f"第 {completed_chunks + 1} 段返回了非 JSON 内容") from exc
            if isinstance(payload, dict) and payload.get("error"):
                raise RuntimeError(f"第 {completed_chunks + 1} 段转写失败：{payload['error']}")
            text = _asr_extract_text(payload if isinstance(payload, dict) else {})
            if text:
                texts.append(text)
            completed_chunks += 1
            chunk_position += 1
            if on_progress:
                on_progress(
                    "transcribing",
                    round(completed_chunks / len(pending_chunks) * 100),
                    f"已完成 {completed_chunks}/{len(pending_chunks)} 个片段",
                )
            try:
                chunk_path.unlink()
            except OSError:
                pass

    transcript = "\n\n".join(texts).strip()
    if not transcript:
        raise RuntimeError("服务未返回可用文字，请确认音频内容和 ASR 服务日志")
    return {
        "text": transcript,
        "chunks": completed_chunks,
        "duration": round(total_duration, 1),
    }


_ASR_ACTIVE_STATUSES = ("uploading", "downloading", "queued", "processing", "transcribing")
# 允许由业务代码更新的列，防止拼接 SQL 时混入任意列名
_ASR_UPDATABLE_COLUMNS = {
    "name", "duration", "chunks", "text_length", "status", "progress", "progress_detail",
    "error", "transcript", "extraction", "source_url",
}


def _asr_request_owner(request: Request) -> str:
    """读取当前登录账号作为 ASR 记录归属；中间件已拦截未登录请求，这里仍做兜底。"""
    session = request.scope.get("session")
    username = current_username(session) if isinstance(session, dict) else None
    if not username:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return username


def _asr_history_snapshot(record: dict) -> dict:
    """生成不含全文的历史记录摘要。"""
    status = record.get("status") or "completed"
    progress = record.get("progress")
    if not isinstance(progress, (int, float)):
        progress = 100 if status == "completed" else 0
    return {
        "id": record.get("id"),
        "name": record.get("name"),
        "original_filename": record.get("original_filename"),
        "source_url": record.get("source_url"),
        "uploaded_at": record.get("uploaded_at"),
        "duration": record.get("duration"),
        "chunks": record.get("chunks"),
        "text_length": record.get("text_length", 0),
        "status": status,
        "progress": max(0, min(100, round(progress))),
        "progress_detail": record.get("progress_detail") or "",
        "error": record.get("error"),
        "has_extraction": record.get("extraction") is not None,
    }


def _asr_history_snapshots(owner: str) -> list[dict]:
    """按上传时间倒序返回指定账号的历史记录摘要（不读取全文列）。"""
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT id, name, original_filename, uploaded_at, duration, chunks, text_length, status, progress, "
            "progress_detail, error, source_url, extraction IS NOT NULL AS has_extraction "
            "FROM asr_records WHERE owner = ? ORDER BY uploaded_at DESC",
            (owner,),
        ).fetchall()
    snapshots = []
    for row in rows:
        record = dict(row)
        record["extraction"] = "" if record.pop("has_extraction") else None
        snapshots.append(_asr_history_snapshot(record))
    return snapshots


def _create_asr_history_record(filename: str, owner: str, source_url: str | None = None) -> dict:
    """为指定账号创建 ASR 历史记录；媒体只保存在任务目录。"""
    record_id = f"asr_{uuid.uuid4().hex}"
    record = {
        "id": record_id,
        "owner": owner,
        "name": (Path(filename).stem.strip() or "未命名转写")[:160],
        "original_filename": filename,
        "source_url": source_url,
        "uploaded_at": time.time(),
        "status": "queued" if source_url else "uploading",
        "progress": 0,
        "progress_detail": "正在等待下载抖音视频" if source_url else "正在接收上传",
    }
    with database.connect() as conn:
        conn.execute(
            f"INSERT INTO asr_records({', '.join(record)}) VALUES ({', '.join('?' for _ in record)})",
            tuple(record.values()),
        )
    return _asr_history_snapshot(record)


def _update_asr_history_record(record_id: str, changes: dict) -> dict:
    """按记录 ID 更新一条 ASR 历史记录并返回摘要（后台任务调用，不校验归属）。"""
    columns = [key for key in changes if key in _ASR_UPDATABLE_COLUMNS]
    with database.connect() as conn:
        if columns:
            conn.execute(
                f"UPDATE asr_records SET {', '.join(f'{key} = ?' for key in columns)} WHERE id = ?",
                (*[changes[key] for key in columns], record_id),
            )
        row = conn.execute("SELECT * FROM asr_records WHERE id = ?", (record_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="转写历史不存在")
    return _asr_history_snapshot(dict(row))


def _complete_asr_history_record(record_id: str, result: dict) -> dict:
    """保存完成后的全文并将历史记录改为已完成。"""
    return _update_asr_history_record(record_id, {
        "transcript": result["text"],
        "duration": result["duration"],
        "chunks": result["chunks"],
        "text_length": len(result["text"]),
        "status": "completed",
        "progress": 100,
        "progress_detail": "转写完成",
        "error": None,
    })


def _make_asr_progress_reporter(record_id: str):
    """创建限流的任务进度写入器，避免 FFmpeg 高频输出造成频繁写库。"""
    last_status = None
    last_progress = -1
    last_detail = ""
    last_saved_at = 0.0

    def report(status: str, progress: int | float, detail: str):
        nonlocal last_status, last_progress, last_detail, last_saved_at
        progress = max(0, min(100, round(progress)))
        if status == last_status:
            progress = max(progress, last_progress)
        now = time.monotonic()
        changed = status != last_status or progress != last_progress or detail != last_detail
        if not changed:
            return
        if (
            status == last_status
            and detail == last_detail
            and progress - last_progress < 2
            and now - last_saved_at < 0.8
        ):
            return
        _update_asr_history_record(record_id, {
            "status": status,
            "progress": progress,
            "progress_detail": detail[:300],
            "error": None,
        })
        last_status = status
        last_progress = progress
        last_detail = detail
        last_saved_at = now

    return report


def _run_asr_history_task(record_id: str, item: dict, input_path: Path, work_dir: Path, source_url: str | None = None):
    """按队列执行一个转写任务，并将结果写回数据库。"""
    with _asr_task_semaphore:
        report_progress = _make_asr_progress_reporter(record_id)
        completed = False
        try:
            if source_url and not input_path.is_file():
                report_progress("downloading", 0, "正在下载抖音视频")
                work_dir.mkdir(parents=True, exist_ok=True)
                temporary_media = work_dir / "download.mp4.tmp"
                media = download_video(source_url, temporary_media, ASR_MAX_UPLOAD_BYTES)
                changes = {"source_url": media["source_url"]}
                if media["title"]:
                    changes["name"] = media["title"]
                _update_asr_history_record(record_id, changes)
                temporary_media.replace(input_path)
            result = _transcribe_qwen3_asr(item, input_path, work_dir, report_progress)
            _complete_asr_history_record(record_id, result)
            completed = True
        except Exception as exc:
            try:
                _update_asr_history_record(record_id, {
                    "status": "error",
                    "progress_detail": "抖音视频下载失败" if source_url and not input_path.is_file() else "处理失败",
                    "error": str(exc)[:1500],
                })
            except Exception:
                pass
        finally:
            if completed:
                shutil.rmtree(work_dir, ignore_errors=True)
            else:
                # 失败时保留原始音频，便于之后重试；仅清理可再生成的 FLAC 切片。
                for pattern in ("chunk-*.flac", "*.tmp"):
                    for path in work_dir.glob(pattern):
                        try:
                            path.unlink()
                        except OSError:
                            pass


async def recover_interrupted_asr_tasks():
    """扫描服务重启前未完成的任务（不分账号），重新排队并等待 ASR 就绪。"""
    recoverable = []
    with database.transaction() as conn:
        rows = conn.execute(
            f"SELECT id, status, original_filename, source_url FROM asr_records WHERE status IN ({', '.join('?' for _ in _ASR_ACTIVE_STATUSES)})",
            _ASR_ACTIVE_STATUSES,
        ).fetchall()
        for row in rows:
            record_id = str(row["id"] or "")
            if row["status"] == "uploading":
                changes = ("error", "上传中断", "上传未完成，服务已重启；请重新上传原始文件")
            else:
                work_dir = ASR_JOB_DIR / record_id
                input_path = work_dir / f"audio{_asr_upload_suffix(str(row['original_filename'] or 'audio'))}"
                source_url = row["source_url"]
                if record_id and (input_path.is_file() or source_url):
                    detail = "服务重启后重新等待下载" if source_url and not input_path.is_file() else "服务重启后继续等待转写队列"
                    changes = ("queued", detail, None)
                    recoverable.append((record_id, input_path, work_dir, source_url))
                else:
                    changes = ("error", "服务重启后未找到音频", "服务重启后未找到音频，无法继续转写")
            status, detail, error = changes
            conn.execute(
                "UPDATE asr_records SET status = ?, progress = CASE WHEN ? = 'queued' THEN 0 ELSE progress END, "
                "progress_detail = ?, error = ? WHERE id = ?",
                (status, status, detail, error, record_id),
            )

    for record_id, input_path, work_dir, source_url in recoverable:
        _schedule_asr_task(record_id, input_path, work_dir, source_url)
    return len(recoverable)


def _schedule_asr_task(record_id: str, input_path: Path, work_dir: Path, source_url: str | None = None):
    args = (record_id, {}, input_path, work_dir)
    task = asyncio.create_task(asyncio.to_thread(_run_asr_history_task, *args, **({"source_url": source_url} if source_url else {})))
    _asr_background_tasks.add(task)
    task.add_done_callback(_asr_background_tasks.discard)


def _find_asr_history_record(record_id: str, owner: str | None = None) -> dict:
    """按 ID 获取一条历史记录（含全文）；指定 owner 时只返回该账号的记录，否则与不存在一样 404。"""
    with database.connect() as conn:
        if owner is None:
            row = conn.execute("SELECT * FROM asr_records WHERE id = ?", (record_id,)).fetchone()
        else:
            row = conn.execute("SELECT * FROM asr_records WHERE id = ? AND owner = ?", (record_id, owner)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="转写历史不存在")
    return dict(row)


def _read_asr_history_text(record: dict, field: str, missing_detail: str) -> str:
    """读取历史记录的全文或提取结果列。"""
    value = record.get(field)
    if value is None:
        raise HTTPException(status_code=404, detail=missing_detail)
    return str(value)


def _get_asr_extraction_prompt(owner: str) -> str:
    """读取账号的 ASR 信息提取提示词：管理员使用 ai_settings.json（也是全站默认值），其他账号未自定义时沿用默认值。"""
    if owner != ADMIN_USERNAME:
        custom = database.get_user_setting(owner, ASR_EXTRACTION_PROMPT_KEY)
        if custom:
            return custom
    return ai_settings.get_asr_extraction_prompt()


def _save_asr_extraction_prompt(owner: str, prompt: object) -> str:
    """保存账号的 ASR 信息提取提示词；普通账号保存到数据库，互不影响。"""
    if owner == ADMIN_USERNAME:
        return ai_settings.save_asr_extraction_prompt(prompt)
    value = ai_settings.normalize_asr_extraction_prompt(prompt)
    database.set_user_setting(owner, ASR_EXTRACTION_PROMPT_KEY, value)
    return value


def _save_asr_extraction(record_id: str, text: str) -> dict:
    """保存一条 ASR 信息提取结果。"""
    return _update_asr_history_record(record_id, {"extraction": text})


async def _extract_asr_history(record_id: str, owner: str) -> tuple[dict, str]:
    """调用已配置的 OpenAI 兼容 API，提取 ASR 转写中的关键信息。"""
    record = _find_asr_history_record(record_id, owner)
    if (record.get("status") or "completed") != "completed":
        raise HTTPException(status_code=409, detail="仅已完成的转写可以提取信息")
    source_text = _read_asr_history_text(record, "transcript", "转写文本不存在")
    if not source_text.strip():
        raise HTTPException(status_code=400, detail="转写文本为空，无法提取")

    result = await ai_settings.chat_completion(
        [
            {"role": "system", "content": _get_asr_extraction_prompt(owner)},
            {"role": "user", "content": f"请处理以下音频转写：\n\n{source_text}"},
        ],
        temperature=0.2,
    )
    text = str(result["content"])
    snapshot = _save_asr_extraction(record_id, text)
    return snapshot, text


def _delete_asr_history_record(record_id: str, owner: str) -> dict:
    """删除指定账号已结束的 ASR 历史记录，并清理中断上传或失败任务保留的音频。"""
    with database.transaction() as conn:
        row = conn.execute("SELECT * FROM asr_records WHERE id = ? AND owner = ?", (record_id, owner)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="转写历史不存在")
        if row["status"] in _ASR_ACTIVE_STATUSES:
            raise HTTPException(status_code=409, detail="转写进行中，暂时不能删除")
        conn.execute("DELETE FROM asr_records WHERE id = ?", (record_id,))
    if re.fullmatch(r"asr_[0-9a-f]{32}", record_id):
        shutil.rmtree(ASR_JOB_DIR / record_id, ignore_errors=True)
    return _asr_history_snapshot(dict(row))


def purge_asr_user(owner: str) -> int:
    """删除账号时清理其全部 ASR 记录、任务音频与个人提示词。"""
    with database.transaction() as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM asr_records WHERE owner = ?", (owner,))]
        conn.execute("DELETE FROM asr_records WHERE owner = ?", (owner,))
    for record_id in ids:
        if re.fullmatch(r"asr_[0-9a-f]{32}", record_id):
            shutil.rmtree(ASR_JOB_DIR / record_id, ignore_errors=True)
    database.purge_owner_settings(owner)
    return len(ids)


def migrate_legacy_asr_storage() -> int:
    """把旧版共享的 ASR 历史（records.json + 全文 txt）迁移进数据库，全部归属管理员账号。

    同时把旧任务目录 model_manager/data/asr_jobs 移到根目录 data/asr_jobs；迁移完成后旧历史目录改名为
    asr_history.migrated 留作备份。重复执行是安全的（已存在的记录 ID 会跳过）。
    """
    migrated = 0
    if LEGACY_ASR_JOB_DIR.is_dir():
        ASR_JOB_DIR.mkdir(parents=True, exist_ok=True)
        for job in LEGACY_ASR_JOB_DIR.iterdir():
            if not (ASR_JOB_DIR / job.name).exists():
                shutil.move(str(job), str(ASR_JOB_DIR / job.name))
        try:
            LEGACY_ASR_JOB_DIR.rmdir()
        except OSError:
            pass
    index_path = LEGACY_ASR_HISTORY_DIR / "records.json"
    if not index_path.is_file():
        return 0
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        logger.exception("ASR 旧历史索引无法读取，跳过迁移")
        return 0
    records = data.get("records", []) if isinstance(data, dict) else []

    def read_text(record: dict, field: str) -> str | None:
        filename = Path(str(record.get(field) or "")).name
        if not filename:
            return None
        try:
            return (LEGACY_ASR_HISTORY_DIR / filename).read_text(encoding="utf-8")
        except OSError:
            return None

    with database.transaction() as conn:
        for record in records:
            if not isinstance(record, dict) or not record.get("id"):
                continue
            progress = record.get("progress")
            values = {
                "id": str(record["id"]),
                "owner": ADMIN_USERNAME,
                "name": str(record.get("name") or "未命名转写")[:160],
                "original_filename": str(record.get("original_filename") or ""),
                "uploaded_at": float(record.get("uploaded_at") or 0),
                "duration": record.get("duration"),
                "chunks": record.get("chunks"),
                "text_length": int(record.get("text_length") or 0),
                "status": str(record.get("status") or "completed"),
                "progress": progress if isinstance(progress, (int, float)) else 0,
                "progress_detail": str(record.get("progress_detail") or ""),
                "error": record.get("error"),
                "transcript": read_text(record, "transcript_file"),
                "extraction": read_text(record, "extraction_file"),
            }
            migrated += conn.execute(
                f"INSERT OR IGNORE INTO asr_records({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
                tuple(values.values()),
            ).rowcount
    backup = LEGACY_ASR_HISTORY_DIR.with_name("asr_history.migrated")
    if not backup.exists():
        LEGACY_ASR_HISTORY_DIR.rename(backup)
    logger.info("ASR 旧历史已迁移进数据库：%s 条，归属 %s", migrated, ADMIN_USERNAME)
    return migrated


# ── API 端点 ──────────────────────────────────────────────

@app.get("/")
async def index():
    """返回 index.html"""
    return FileResponse(APP_DIR / "index.html")


@app.get("/icon.png")
async def get_icon():
    """返回网站图标"""
    return FileResponse(APP_DIR / "icon.png", media_type="image/png")


@app.get("/asr")
async def qwen3_asr_page():
    """返回固定地址的 ASR 专用转写页。"""
    return FileResponse(APP_DIR / "index.html")


@app.get("/asr/{pid}")
async def redirect_legacy_qwen3_asr_page(pid: int, request: Request):
    """兼容旧版带 PID 的 ASR 页面地址。"""
    root_path = str(request.scope.get("root_path") or "").rstrip("/")
    return RedirectResponse(url=f"{root_path}/asr", status_code=307)


@app.get("/chat/{pid}")
async def generic_chat_page(pid: int):
    """返回指定标准 LLM 服务的通用聊天页。"""
    return FileResponse(APP_DIR / "index.html")


@app.get("/api/asr/history")
async def get_asr_history(request: Request):
    """获取当前账号的 ASR 转写历史摘要。"""
    return JSONResponse({"records": _asr_history_snapshots(_asr_request_owner(request))})


@app.get("/api/asr/history/{record_id}/text")
async def get_asr_history_text(record_id: str, request: Request):
    """读取当前账号一条 ASR 转写历史的全文。"""
    record = _find_asr_history_record(record_id, _asr_request_owner(request))
    text = _read_asr_history_text(record, "transcript", "转写文本不存在")
    return JSONResponse({"record": _asr_history_snapshot(record), "text": text})


@app.get("/api/asr/history/{record_id}/extraction")
async def get_asr_history_extraction(record_id: str, request: Request):
    """读取当前账号一条 ASR 历史已保存的信息提取结果。"""
    record = _find_asr_history_record(record_id, _asr_request_owner(request))
    text = _read_asr_history_text(record, "extraction", "尚未提取信息")
    return JSONResponse({"record": _asr_history_snapshot(record), "text": text})


@app.post("/api/asr/history/{record_id}/extraction")
async def extract_asr_history(record_id: str, request: Request):
    """调用 OpenAI 兼容模型提取当前账号一条 ASR 转写的关键信息。"""
    record, text = await _extract_asr_history(record_id, _asr_request_owner(request))
    return JSONResponse({"ok": True, "record": record, "text": text})


@app.patch("/api/asr/history/{record_id}")
async def update_asr_history_name(record_id: str, request: Request, body: dict = None):
    """更新当前账号 ASR 历史记录名称。"""
    owner = _asr_request_owner(request)
    name = str((body or {}).get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="记录名称不能为空")
    if len(name) > 160:
        raise HTTPException(status_code=400, detail="记录名称不能超过 160 个字符")
    _find_asr_history_record(record_id, owner)
    return JSONResponse({"ok": True, "record": _update_asr_history_record(record_id, {"name": name})})


@app.delete("/api/asr/history/{record_id}")
async def delete_asr_history(record_id: str, request: Request):
    """删除当前账号一条已结束的 ASR 转写历史。"""
    record = _delete_asr_history_record(record_id, _asr_request_owner(request))
    return JSONResponse({"ok": True, "record": record})


@app.get("/api/asr/extraction-settings")
async def get_asr_extraction_settings(request: Request):
    """读取当前账号的 ASR 信息提取提示词。"""
    return JSONResponse({"prompt": _get_asr_extraction_prompt(_asr_request_owner(request))})


@app.put("/api/asr/extraction-settings")
async def update_asr_extraction_settings(request: Request, body: dict = None):
    """更新当前账号的 ASR 信息提取提示词。"""
    prompt = _save_asr_extraction_prompt(_asr_request_owner(request), (body or {}).get("prompt"))
    return JSONResponse({"ok": True, "prompt": prompt})


@app.get("/api/asr")
async def get_qwen3_asr_info():
    """获取固定 ASR 页面所需的唯一实例信息。"""
    item = _get_asr_service_item()
    ready = False
    try:
        port = int(item.get("port") or 0)
        if port:
            async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=1.0)) as client:
                ready = (await client.get(f"http://127.0.0.1:{port}/health")).is_success
    except (httpx.HTTPError, ValueError, TypeError):
        pass
    return JSONResponse({
        "ok": True,
        "ready": ready,
        "pid": item["pid"],
        "name": item["display_name"],
        "max_chunk_seconds": ASR_MAX_CHUNK_SECONDS,
    })


@app.post("/api/asr/transcriptions")
async def transcribe_with_qwen3_asr(request: Request):
    """接收一个音频文件，创建历史记录并在后台队列转写。"""
    filename = unquote(request.headers.get("x-audio-filename", "audio"))
    filename = Path(filename).name
    suffix = _asr_upload_suffix(filename)
    try:
        content_length = int(request.headers.get("content-length", "0"))
    except ValueError:
        content_length = 0
    if content_length > ASR_MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="音频文件不能超过 4 GB")

    owner = _asr_request_owner(request)
    try:
        history_record = _create_asr_history_record(filename, owner)
        work_dir = ASR_JOB_DIR / history_record["id"]
        work_dir.mkdir(parents=True, exist_ok=True)
        input_path = work_dir / f"audio{suffix}"
        received = 0
        last_upload_progress = -1
        with input_path.open("wb") as output:
            async for chunk in request.stream():
                received += len(chunk)
                if received > ASR_MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="音频文件不能超过 4 GB")
                output.write(chunk)
                if content_length > 0:
                    progress = min(100, round(received / content_length * 100))
                    if progress >= last_upload_progress + 2 or progress == 100:
                        _update_asr_history_record(history_record["id"], {
                            "status": "uploading",
                            "progress": progress,
                            "progress_detail": f"正在接收上传：{progress}%",
                            "error": None,
                        })
                        last_upload_progress = progress
        if received == 0:
            raise HTTPException(status_code=400, detail="请选择要上传的音频文件")
        if content_length > 0 and received != content_length:
            raise HTTPException(status_code=400, detail="上传未完成，请重新上传原始文件")
        history_record = _update_asr_history_record(history_record["id"], {
            "status": "queued",
            "progress": 0,
            "progress_detail": "上传完成，正在等待转写队列",
            "error": None,
        })
    except (ClientDisconnect, asyncio.CancelledError) as exc:
        if "history_record" in locals():
            _update_asr_history_record(history_record["id"], {
                "status": "error",
                "progress_detail": "上传中断",
                "error": "上传连接已中断，请重新上传原始文件",
            })
        if isinstance(exc, asyncio.CancelledError):
            raise
        return JSONResponse({"ok": False, "detail": "上传连接已中断，请重新上传原始文件"}, status_code=400)
    except HTTPException:
        if "history_record" in locals():
            _update_asr_history_record(history_record["id"], {
                "status": "error", "progress_detail": "上传未完成", "error": "上传未完成",
            })
        if "work_dir" in locals():
            shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except OSError as exc:
        if "history_record" in locals():
            _update_asr_history_record(history_record["id"], {
                "status": "error", "progress_detail": "上传保存失败", "error": "上传保存失败",
            })
        if "work_dir" in locals():
            shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"保存上传音频失败：{str(exc)[:500]}") from exc

    _schedule_asr_task(history_record["id"], input_path, work_dir)
    return JSONResponse({"ok": True, "record": history_record}, status_code=202)


@app.post("/api/asr/transcriptions/douyin")
async def transcribe_douyin_video(request: Request, body: dict):
    """接收抖音分享链接，在当前账号下创建下载及转写任务。"""
    owner = _asr_request_owner(request)
    text = body.get("text")
    if not isinstance(text, str) or len(text) > 4096:
        raise HTTPException(status_code=400, detail="请输入不超过 4096 字的抖音分享文案")
    try:
        source_url, _ = parse_share_text(text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record = _create_asr_history_record("抖音视频.mp4", owner, source_url)
    work_dir = ASR_JOB_DIR / record["id"]
    _schedule_asr_task(record["id"], work_dir / "audio.mp4", work_dir, source_url)
    return JSONResponse({"ok": True, "record": record}, status_code=202)


@app.get("/api/settings")
async def get_settings():
    """读取 settings.json"""
    return JSONResponse(_load_public_settings())


@app.post("/api/settings")
async def save_settings(data: dict):
    """保存 settings.json"""
    try:
        saved = _save_settings(data)
        return JSONResponse({"ok": True, "data": saved})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/openai/test")
async def test_openai_compatible_api():
    """使用已保存的密钥测试 OpenAI 兼容 API 的模型列表接口。"""
    config = ai_settings.get_ai_config()
    base_url = config[ai_settings.OPENAI_API_BASE_URL_KEY]
    api_key = config[ai_settings.OPENAI_API_KEY_KEY]
    if not base_url:
        raise HTTPException(status_code=400, detail="请先在 AI 设置中保存 API 地址")

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
            response = await client.get(f"{base_url}/models", headers=headers)
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail=f"连接失败：{str(exc)[:300]}") from exc

    if response.is_error:
        raise HTTPException(status_code=502, detail=f"服务返回 HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        return JSONResponse({"ok": True, "message": f"连接成功（HTTP {response.status_code}）"})

    models = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(models, list):
        model_names = [str(item.get("id") or "") for item in models if isinstance(item, dict)]
        model_names = [name for name in model_names if name]
        suffix = f"：{', '.join(model_names[:3])}" if model_names else ""
        return JSONResponse({
            "ok": True,
            "message": f"连接成功，获取到 {len(models)} 个模型{suffix}",
            "models": model_names,
        })
    return JSONResponse({"ok": True, "message": f"连接成功（HTTP {response.status_code}）"})


@app.get("/api/detect-llama-cpp")
async def detect_llama_cpp():
    """检测环境变量或 PATH 中是否存在 llama.cpp 的 llama-server"""
    return JSONResponse(_detect_llama_cpp_environment())


@app.get("/api/models")
async def get_models():
    """扫描 model_dir 下所有 .gguf 文件（递归）"""
    settings = _load_settings()
    model_dir = settings.get("model_dir", "")
    models = []

    if model_dir and Path(model_dir).is_dir():
        for p in sorted(Path(model_dir).rglob("*.gguf")):
            try:
                stat = p.stat()
                models.append({
                    "name": p.name,
                    "path": str(p),
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                })
            except OSError:
                pass

    return JSONResponse({"models": models, "model_dir": model_dir})


@app.get("/api/model-repositories")
async def get_model_repositories():
    """扫描 model_dir 下的全量仓库目录"""
    settings = _load_settings()
    model_dir = settings.get("model_dir", "")
    repositories = []

    if model_dir and Path(model_dir).is_dir():
        for p in sorted(Path(model_dir).iterdir()):
            if not p.is_dir() or p.name.startswith("."):
                continue
            try:
                stat = p.stat()
                repositories.append({
                    "name": p.name,
                    "display_name": p.name.replace("--", "/"),
                    "path": str(p),
                    "modified": stat.st_mtime,
                    "has_config": (p / "config.json").is_file(),
                    "has_model_files": any(
                        child.is_file() and child.suffix.lower() in {".safetensors", ".bin", ".gguf"}
                        for child in p.iterdir()
                    ),
                })
            except OSError:
                pass

    return JSONResponse({"repositories": repositories, "model_dir": model_dir})


@app.get("/api/custom-services")
async def get_custom_services(request: Request):
    """读取自定义服务注册表"""
    services = sorted(
        _load_custom_services().values(),
        key=lambda item: item.get("created_at", 0),
    )
    if request.session.get("user") != "lihan":
        services = [{key: item.get(key) for key in ("id", "name", "service_category", "gpu_indexes")} for item in services if item.get("service_category") in {"asr", "ocr"}]
    return JSONResponse({"services": services})


@app.post("/api/custom-services")
async def save_custom_service(data: dict):
    """注册或更新自定义服务"""
    services = _load_custom_services()
    payload = dict(data or {})
    service_id = str(payload.get("id") or "")
    if service_id and service_id in services:
        payload = {**services[service_id], **payload}
    service = _normalize_custom_service(payload)
    services[service["id"]] = service
    _save_custom_services(services)
    return JSONResponse({"ok": True, "service": service})


@app.delete("/api/custom-services/{service_id}")
async def delete_custom_service(service_id: str):
    """删除自定义服务注册项"""
    services = _load_custom_services()
    if service_id not in services:
        raise HTTPException(status_code=404, detail=f"自定义服务不存在: {service_id}")
    service = services.pop(service_id)
    _save_custom_services(services)
    return JSONResponse({"ok": True, "service": service})


@app.get("/api/status")
async def get_status():
    """获取当前 llama-server 运行状态"""
    with _process_lock:
        _sync_current_from_managed()
        running = _is_process_running(_current_process)
        url = None
        if running and _current_host and _current_port:
            url = f"http://{_current_host}:{_current_port}"

        result = {
            "running": running,
            "pid": _current_process.pid if running else None,
            "command": shlex.join(_current_command) if running and _current_command else None,
            "model": _current_model if running else None,
            "host": _current_host if running else None,
            "port": _current_port if running else None,
            "url": url,
        }

    result["processes"] = list(_managed_process_snapshot().values())
    return JSONResponse(result)


@app.get("/api/gpus")
async def get_gpus(history_hours: Optional[float] = Query(None, ge=0.25, le=168)):
    """获取 GPU 状态和 GPU 进程列表；history_hours 可临时覆盖前端查看窗口"""
    return JSONResponse(_collect_gpu_status(history_hours))


@app.post("/api/gpu-processes/stop")
async def stop_gpu_process(body: dict = None):
    """停止一个 GPU 进程；受管进程走原有停止链路，桌面进程受保护。"""
    body = body or {}
    try:
        pid = int(body.get("pid"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="PID 必须是整数") from exc
    if pid <= 0:
        raise HTTPException(status_code=400, detail="PID 必须是正整数")

    gpu_status = await asyncio.to_thread(_collect_gpu_status)
    gpu_targets = {
        target_pid
        for process in gpu_status.get("gpu_processes", [])
        for target_pid in (process.get("pid"), process.get("gpu_pid"))
        if target_pid
    }
    if pid not in gpu_targets:
        raise HTTPException(status_code=404, detail="指定的进程当前不在 GPU 进程列表中")

    process = next(
        (
            item for item in gpu_status.get("gpu_processes", [])
            if item.get("pid") == pid or item.get("gpu_pid") == pid
        ),
        None,
    )
    root_pid = _to_int((process or {}).get("pid"), default=pid)
    with _process_lock:
        if root_pid in _managed_processes:
            info = _stop_process_internal(pid=root_pid, clear_log=False)
            return JSONResponse({"ok": True, "status": "stopped", "detail": f"Stopped {info}"})

    detail = await asyncio.to_thread(_stop_external_process, pid)
    return JSONResponse({"ok": True, "status": "stopped", "detail": f"Stopped {detail}"})


@app.get("/api/managed-processes")
async def get_managed_processes(request: Request):
    """获取当前运行期已知受管进程记录。"""
    records = _managed_process_records_snapshot()
    if request.session.get("user") != "lihan":
        records = [{key: item.get(key) for key in ("pid", "service_id", "running", "port")} for item in records if item.get("service_category") in {"asr", "ocr"}]
    return JSONResponse({"processes": records})


@app.post("/api/start")
async def start_server(body: dict = None, request: Request = None):
    """启动一个已注册的本地命令服务。"""
    global _current_process, _current_command, _current_model, _current_port, _current_host

    body = body or {}
    service_id = str(body.get("service_id") or "").strip()
    if not service_id:
        # 兼容旧版前端请求；新接口只使用 service_id。
        legacy_ref = str(body.get("model") or "")
        if ":" in legacy_ref:
            service_id = legacy_ref.split(":", 1)[1]
    if not service_id:
        raise HTTPException(status_code=400, detail="启动必须指定已注册服务的 service_id")

    custom_service = _load_custom_services().get(service_id)
    if custom_service is None:
        raise HTTPException(status_code=400, detail=f"注册服务不存在: {service_id}")
    if request is not None and request.session.get("user") != "lihan" and custom_service.get("service_category") not in {"asr", "ocr"}:
        raise HTTPException(status_code=403, detail="仅管理员可启动该服务")
    _auto_start_paused.discard(service_id)
    command = str(custom_service.get("command") or "").strip()
    _command_tokens(command)
    port = custom_service.get("port")
    host = "127.0.0.1" if port else None
    gpu_indexes = _parse_gpu_indexes(custom_service.get("gpu_indexes") or [])
    with _process_lock:
        _sync_current_from_managed()
        for item in _managed_processes.values():
            if item.get("service_id") == service_id and _is_process_running(item.get("process")):
                raise HTTPException(status_code=409, detail=f"服务已在运行（PID {item['process'].pid}）")

        display_name = custom_service["name"]
        service_type = "command"
        service_category = custom_service.get("service_category", "llm")
        # nohup 负责脱离终端，Popen 的 stdout/stderr 重定向确保所有输出进入独立日志文件。
        cmd = ["nohup", "bash", "-lc", _prepare_service_command(command)]
        model_for_record = f"command:{custom_service['id']}"
        log_path = _create_process_log_path(service_type, display_name, port)

        env = os.environ.copy()
        if gpu_indexes:
            env["CUDA_VISIBLE_DEVICES"] = ",".join(str(i) for i in gpu_indexes)

        # 启动进程
        try:
            log_fh = open(log_path, "a", encoding="utf-8")
            proc = subprocess.Popen(
                cmd,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"启动失败: {str(e)}"
            )

        process_create_time = _process_create_time(proc.pid)
        _managed_processes[proc.pid] = {
            "process": proc,
            "command": cmd,
            "model": model_for_record,
            "display_name": display_name,
            "service_kind": "command",
            "service_type": service_type,
            "service_category": service_category,
            "service_id": service_id,
            "host": host,
            "port": port,
            "gpu_indexes": gpu_indexes,
            "log_file": str(log_path),
            "started_at": time.time(),
            "process_create_time": process_create_time,
        }
        _managed_process_records[proc.pid] = _record_from_item(proc.pid, _managed_processes[proc.pid], running=True)
        _save_managed_process_records_file()

        _current_process = proc
        _current_command = cmd
        _current_model = model_for_record
        _current_port = port
        _current_host = host

    result = {
        "ok": True,
        "pid": proc.pid,
        "host": host,
        "port": port,
        "url": f"http://{host}:{port}" if host and port else None,
        "proxy_url": f"/llama-process/{proc.pid}/" if port else None,
        "command": shlex.join(cmd),
        "service_kind": "command",
        "service_type": service_type,
        "service_category": service_category,
        "display_name": display_name,
        "log_file": str(log_path),
        "gpu_indexes": gpu_indexes,
    }
    return JSONResponse(result)


@app.post("/api/stop")
async def stop_server(body: dict = None):
    """停止 llama-server"""
    if body is None:
        body = {}
    pid = body.get("pid")
    pid = int(pid) if pid not in (None, "") else None

    with _process_lock:
        # 网页手动停止的常驻服务本次运行期间不再自动拉起
        for item in list(_managed_processes.values()):
            if (pid is None or item["process"].pid == pid) and item.get("service_id"):
                _auto_start_paused.add(item["service_id"])
        info = _stop_process_internal(pid=pid, clear_log=(pid is None))
        if info is None:
            return JSONResponse({"ok": True, "status": "already_stopped"})
        return JSONResponse({"ok": True, "status": "stopped", "detail": f"Stopped {info}"})


@app.post("/api/restart")
async def restart_server(body: dict = None):
    """重启指定的受管命令服务。"""
    if body is None:
        body = {}
    pid = body.get("pid")
    pid = int(pid) if pid not in (None, "") else None

    with _process_lock:
        _sync_current_from_managed()
        if pid is not None:
            item = _managed_processes.get(pid)
        else:
            item = _managed_processes.get(_current_process.pid) if _current_process else None

        if item is None:
            raise HTTPException(
                status_code=400,
                detail="没有可重启的参数（进程不存在或已停止）"
            )

        service_id = item.get("service_id")
        if not service_id:
            raise HTTPException(status_code=400, detail="该进程没有关联的已注册服务，无法重启")
        _stop_process_internal(pid=item["process"].pid, clear_log=False)

    return await start_server({"service_id": service_id})


@app.get("/api/model-params")
async def get_model_params():
    """获取所有模型的启动参数"""
    return JSONResponse(_load_model_params())


@app.get("/api/logs")
async def get_logs(pid: Optional[int] = None):
    """读取当前运行中受管进程的日志尾部。"""
    log_path = None
    live_records = [item for item in _managed_process_records_snapshot() if item.get("running")]
    if pid is not None:
        record = {item["pid"]: item for item in live_records}.get(pid)
        if record is None:
            raise HTTPException(status_code=404, detail=f"当前运行中的受管进程不存在: {pid}")
        log_file = record.get("log_file")
        if log_file:
            log_path = Path(log_file)
    else:
        if live_records and live_records[0].get("log_file"):
            log_path = Path(live_records[0]["log_file"])

    if log_path is None:
        return JSONResponse({"logs": "", "path": ""})

    if not log_path.is_absolute():
        log_path = APP_DIR / log_path

    if not log_path.exists():
        return JSONResponse({"logs": "", "path": str(log_path)})

    try:
        lines = log_path.read_text(errors="replace").splitlines()
        return JSONResponse({"logs": "\n".join(lines[-200:]), "path": str(log_path)})
    except Exception as e:
        return JSONResponse({"logs": f"读取日志失败: {str(e)}", "path": str(log_path)})


# ── 下载 API ────────────────────────────────────────────

def _download_label(task: dict) -> str:
    """生成下载任务显示名"""
    filename = task.get("filename")
    return f"{task.get('repo')}/{filename}" if filename else f"{task.get('repo')} 全量"


def _download_task_snapshot(task: dict) -> dict:
    """生成下载任务 API 快照"""
    progress = None
    total = int(task.get("progress_total") or 0)
    downloaded = int(task.get("progress_n") or 0)
    if total > 0:
        pct = min(max(downloaded / total * 100, 0), 100)
        progress = {
            "downloaded": downloaded,
            "total": total,
            "percentage": round(pct, 1),
            "downloaded_mb": round(downloaded / 1024 / 1024, 1),
            "total_mb": round(total / 1024 / 1024, 1),
        }
    return {
        "id": task["id"],
        "running": bool(task.get("running")),
        "done": bool(task.get("done")),
        "cancel_requested": bool(task.get("cancel_requested")),
        "repo": task.get("repo"),
        "filename": task.get("filename"),
        "target_dir": task.get("target_dir"),
        "error": task.get("error"),
        "progress": progress,
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
        "label": _download_label(task),
        "log_file": task.get("log_file"),
    }


def _download_task_snapshots() -> list[dict]:
    """按创建时间倒序返回下载任务列表"""
    with _download_lock:
        tasks = sorted(
            _download_tasks.values(),
            key=lambda item: item.get("created_at") or 0,
            reverse=True,
        )
        return [_download_task_snapshot(task) for task in tasks]


def _make_download_tqdm(task_id: str):
    """创建绑定到指定下载任务的 tqdm 类"""
    class _TaskDownloadTqdm(_tqdm_module.tqdm):
        """将字节下载进度写入指定任务状态。"""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._track = kwargs.get("unit") == "B"
            if self._track:
                with _download_lock:
                    task = _download_tasks.get(task_id)
                    if task:
                        task["progress_n"] = 0
                        task["updated_at"] = time.time()

        def update(self, n=1):
            result = super().update(n)
            if self._track:
                with _download_lock:
                    task = _download_tasks.get(task_id)
                    if task:
                        task["progress_n"] = self.n
                        task["updated_at"] = time.time()
            return result

    return _TaskDownloadTqdm


@app.post("/api/download")
async def download_model(body: dict = None):
    """从 Hugging Face 下载模型"""
    if body is None:
        body = {}

    repo = body.get("repo", "").strip()
    filename = body.get("filename", "").strip()
    force_download = body.get("force_download", False)

    if not repo:
        raise HTTPException(status_code=400, detail="请输入仓库名")

    # 校验仓库格式：owner/repo
    if not re.match(r'^[a-zA-Z0-9_.\-]+\/[a-zA-Z0-9_.\-]+$', repo):
        raise HTTPException(status_code=400, detail="仓库名格式错误，应为 owner/repo（如 tencent/Hy-MT2-7B-GGUF）")
    # 指定文件名时校验：必须 .gguf 结尾（留空则全量下载整个仓库）
    if filename and not re.match(r'^[a-zA-Z0-9_.\-]+\.gguf$', filename):
        raise HTTPException(status_code=400, detail="文件名格式错误，必须以 .gguf 结尾（留空则全量下载）")

    settings = _load_settings()
    model_dir = settings.get("model_dir", "")
    if not model_dir:
        raise HTTPException(status_code=400, detail="未设置模型目录")

    # 确保 model_dir 存在
    Path(model_dir).mkdir(parents=True, exist_ok=True)

    # 全量下载目标目录为 model_dir/owner--repo，单文件为 model_dir
    if filename:
        target_dir = model_dir
    else:
        target_dir = os.path.join(model_dir, repo.replace("/", "--"))
    Path(target_dir).mkdir(parents=True, exist_ok=True)

    task_id = f"dl_{uuid.uuid4().hex[:12]}"
    download_log = APP_DIR / "logs" / "downloads" / f"{task_id}.log"
    download_log.parent.mkdir(parents=True, exist_ok=True)
    progress_total = 0

    # 预获取远程文件总大小
    try:
        from huggingface_hub import HfApi
        api = HfApi()
        if filename:
            # 单文件：找匹配的 sibling
            model_info = api.model_info(repo_id=repo, files_metadata=True)
            for sibling in (model_info.siblings or []):
                if sibling.rfilename == filename:
                    progress_total = sibling.size or 0
                    break
        else:
            # 全量：所有文件大小求和
            info = api.repo_info(repo_id=repo, files_metadata=True)
            progress_total = sum(
                s.size for s in (info.siblings or []) if s.size
            )
    except Exception:
        pass

    now = time.time()
    task = {
        "id": task_id,
        "repo": repo,
        "filename": filename or None,
        "target_dir": target_dir,
        "force_download": force_download,
        "log_file": str(download_log),
        "running": True,
        "done": False,
        "cancel_requested": False,
        "error": None,
        "progress_n": 0,
        "progress_total": progress_total,
        "created_at": now,
        "updated_at": now,
    }
    with _download_lock:
        _download_tasks[task_id] = task

    def _do_download():
        """后台线程执行下载"""
        tag = f"[{repo}/{filename}]" if filename else f"[{repo} 全量]"
        try:
            size_info = f" ({progress_total / 1024 / 1024:.1f} MB)" if progress_total else ""
            log_msg = f"{tag} 开始下载到 {target_dir}{size_info}\n"
            download_log.write_text(log_msg, encoding="utf-8")
            tqdm_class = _make_download_tqdm(task_id)

            if filename:
                from huggingface_hub import hf_hub_download
                path = hf_hub_download(
                    repo_id=repo,
                    filename=filename,
                    local_dir=target_dir,
                    force_download=force_download,
                    tqdm_class=tqdm_class,
                )
            else:
                from huggingface_hub import snapshot_download
                path = snapshot_download(
                    repo_id=repo,
                    local_dir=target_dir,
                    force_download=force_download,
                    tqdm_class=tqdm_class,
                )

            with _download_lock:
                current = _download_tasks.get(task_id, {})
                cancel_requested = bool(current.get("cancel_requested"))
                current["done"] = True
                current["running"] = False
                current["updated_at"] = time.time()
                if cancel_requested:
                    current["error"] = "已请求取消，下载线程已结束"
            with open(download_log, "a", encoding="utf-8") as f:
                if cancel_requested:
                    f.write(f"{tag} 已收到取消请求，下载线程结束: {path}\n")
                else:
                    f.write(f"{tag} 下载完成: {path}\n")
        except Exception as e:
            with _download_lock:
                current = _download_tasks.get(task_id, {})
                current["error"] = str(e)
                current["done"] = True
                current["running"] = False
                current["updated_at"] = time.time()
            with open(download_log, "a", encoding="utf-8") as f:
                f.write(f"{tag} 下载失败: {e}\n")

    threading.Thread(target=_do_download, daemon=True).start()

    return JSONResponse({
        "ok": True,
        "task": _download_task_snapshot(task),
        "id": task_id,
        "repo": repo,
        "filename": filename or None,
        "target_dir": target_dir,
        "message": "下载已启动",
    })


@app.get("/api/download/status")
async def download_status():
    """查询下载任务状态"""
    downloads = _download_task_snapshots()
    latest = downloads[0] if downloads else {}
    return JSONResponse({
        "running": any(item.get("running") for item in downloads),
        "done": latest.get("done", False),
        "repo": latest.get("repo"),
        "filename": latest.get("filename"),
        "target_dir": latest.get("target_dir"),
        "error": latest.get("error"),
        "progress": latest.get("progress"),
        "downloads": downloads,
    })


@app.post("/api/download/cancel")
async def cancel_download(body: dict = None):
    """标记取消指定下载任务"""
    if body is None:
        body = {}
    task_id = body.get("task_id") or body.get("id")

    with _download_lock:
        task = None
        if task_id:
            task = _download_tasks.get(str(task_id))
        else:
            running = [
                item for item in _download_tasks.values()
                if item.get("running")
            ]
            if running:
                task = max(running, key=lambda item: item.get("created_at") or 0)

        if task is None:
            return JSONResponse({"ok": True, "status": "no_download_running"})

        task["cancel_requested"] = True
        task["updated_at"] = time.time()
        log_file = task.get("log_file")
        snapshot = _download_task_snapshot(task)

    if log_file:
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"[{_download_label(task)}] 已请求取消\n")
        except OSError:
            pass

    return JSONResponse({"ok": True, "status": "cancel_requested", "task": snapshot})


@app.get("/api/download/logs")
async def get_download_logs(task_id: Optional[str] = None):
    """读取指定下载任务日志尾部"""
    downloads = _download_task_snapshots()
    task = None
    with _download_lock:
        if task_id:
            task = _download_tasks.get(task_id)
        elif downloads:
            task = _download_tasks.get(downloads[0]["id"])

    if task is None:
        return JSONResponse({"logs": "", "downloads": downloads})

    download_log = Path(task.get("log_file", ""))
    if not download_log.is_absolute():
        download_log = APP_DIR / download_log
    if not download_log.exists():
        return JSONResponse({"logs": "", "task_id": task["id"], "downloads": downloads})

    try:
        lines = download_log.read_text(errors="replace").splitlines()
        return JSONResponse({
            "logs": "\n".join(lines[-100:]),
            "task_id": task["id"],
            "path": str(download_log),
            "downloads": downloads,
        })
    except Exception as e:
        return JSONResponse({
            "logs": f"读取日志失败: {str(e)}",
            "task_id": task["id"],
            "path": str(download_log),
            "downloads": downloads,
        })


async def _proxy_request_to_base(base_url: str, path: str, request: Request):
    """将请求转发到指定 llama-server 基地址"""
    headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
    body = await request.body()
    accept = request.headers.get("accept", "")
    need_stream = "text/event-stream" in accept

    if need_stream:
        client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(300.0, connect=5.0),
        )
        upstream_request = client.build_request(
            method=request.method,
            url=f"/{path}",
            headers=headers,
            content=body if body else None,
            params=request.query_params,
        )
        upstream_response = await client.send(upstream_request, stream=True)

        async def stream_response():
            try:
                async for chunk in upstream_response.aiter_bytes():
                    yield chunk
            finally:
                await upstream_response.aclose()
                await client.aclose()

        excluded = {"content-length", "content-encoding", "transfer-encoding", "content-type"}
        return StreamingResponse(
            stream_response(),
            status_code=upstream_response.status_code,
            media_type=upstream_response.headers.get("content-type", "text/event-stream"),
            headers={k: v for k, v in upstream_response.headers.items() if k.lower() not in excluded},
        )

    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(300.0, connect=5.0),
    ) as client:
        resp = await client.request(
            method=request.method,
            url=f"/{path}",
            headers=headers,
            content=body if body else None,
            params=request.query_params,
        )
    excluded = {"content-length", "content-encoding", "transfer-encoding"}
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        headers={k: v for k, v in resp.headers.items() if k.lower() not in excluded},
    )


@app.api_route("/llama-process/{pid}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
@app.api_route("/llama-process/{pid}/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_to_managed_llama(pid: int, request: Request, path: str = ""):
    """按 PID 反向代理到受管 llama-server 实例"""
    with _process_lock:
        _sync_current_from_managed()
        item = _managed_processes.get(pid)
        if item is None:
            raise HTTPException(status_code=404, detail=f"受管进程不存在: {pid}")
        if request.session.get("user") != "lihan" and (item.get("service_category") != "ocr" or path != "api/health" or request.method != "GET"):
            raise HTTPException(status_code=403, detail="仅管理员可访问该服务")
        base_url = f"http://127.0.0.1:{item['port']}"

    try:
        response = await _proxy_request_to_base(base_url, path, request)
        if request.method == "GET" and item.get("service_category") == "ocr" and isinstance(response, Response) and not isinstance(response, StreamingResponse):
            content_type = response.headers.get("content-type", "")
            if any(kind in content_type for kind in ("text/html", "javascript", "application/json")):
                prefix = f"/llama-manager/llama-process/{pid}"
                content = response.body.decode("utf-8")
                for root in ("/api/", "/example_pics/", "/img/", "/katex/", "/style.css", "/app.js", "/i18n.js", "/showcase.json"):
                    content = content.replace(root, prefix + root)
                if "text/html" in content_type:
                    content = content.replace('href="/"', f'href="{prefix}/"')
                    if item.get("service_id") == "xiaomi_ocr_0" and request.query_params.get("embedded") == "1":
                        # 嵌入工作台复用官方交互及接口，样式使用统一前端的设计变量。
                        content = content.replace(f'class="brand" href="{prefix}/"', 'class="brand" href="/llama/ocr" target="_top"', 1)
                        tokens = (APP_DIR.parent / "frontend/app/globals.css").read_text(encoding="utf-8").split("\n}\n", 1)[0] + "\n}"
                        style = (APP_DIR / "ocr_workspace.css").read_text(encoding="utf-8")
                        script = """<script>window.addEventListener('load',function(){function size(){window.parent.postMessage({type:'hannishub-ocr-height',height:document.body.scrollHeight},location.origin)}new ResizeObserver(size).observe(document.body);size()});</script>"""
                        content = content.replace("</head>", f"<style>{tokens}\n{style}</style></head>", 1).replace("</body>", script + "</body>", 1)
                    elif item.get("service_id") == "xiaomi_ocr_0":
                        # 调整小米工作台默认显示大小，保留浏览器自身缩放功能。
                        content = content.replace("</head>", "<style>html { zoom: 1.25; }</style></head>", 1)
                headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-encoding")}
                response = Response(content=content, status_code=response.status_code, headers=headers)
        return response
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="llama-server 未运行或无法连接")
    except httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"代理请求失败: {str(e)}")


# ── 反向代理 llama-server ──────────────────────────────

@app.api_route("/llama/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_to_llama(path: str, request: Request):
    """反向代理到 llama-server，支持流式响应"""
    client = _get_proxy_client()

    # 构建转发 headers，去掉 host
    headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}

    body = await request.body()

    try:
        # 判断是否需要流式响应（SSE）
        accept = request.headers.get("accept", "")
        need_stream = "text/event-stream" in accept

        if need_stream:
            async def stream_response():
                async with client.stream(
                    method=request.method,
                    url=f"/{path}",
                    headers=headers,
                    content=body if body else None,
                    params=request.query_params,
                ) as resp:
                    async for chunk in resp.aiter_bytes():
                        yield chunk

            return StreamingResponse(
                stream_response(),
                status_code=200,
                media_type="text/event-stream",
            )
        else:
            resp = await client.request(
                method=request.method,
                url=f"/{path}",
                headers=headers,
                content=body if body else None,
                params=request.query_params,
            )
            excluded = {"content-length", "content-encoding", "transfer-encoding"}
            return Response(
                content=resp.content,
                status_code=resp.status_code,
                headers={k: v for k, v in resp.headers.items() if k.lower() not in excluded},
            )
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="llama-server 未运行或无法连接")
    except httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"代理请求失败: {str(e)}")
