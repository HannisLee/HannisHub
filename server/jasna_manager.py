"""Jasna 视频/图像修复 CLI 后端管理：命令构造、配置文件预设、激活状态与后台任务运行。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from core import database
from server import file_manager, jasna_color

ROOT_DIR = Path(__file__).resolve().parent.parent
SETTINGS_PATH = Path(os.environ.get("HANNISHUB_JASNA_SETTINGS_PATH") or ROOT_DIR / "settings.json").expanduser()
DEFAULT_BINARY_PATH = "~/jasna/jasna-linux-nvidia-0.13.2/jasna"
PROFILES_SETTING_KEY = "jasna_profiles"
# 每个任务一份完整日志，成功、失败或停止后均保留，不随服务重启丢失
LOG_DIR = Path("~/jasna/logs")

# 与 `jasna --help` 对齐的合法枚举值
RESTORATION_MODELS = {
    "basicvsrpp",
    "ltx-basic",
    "ltx",
    "ltx-v1",
    "ltx-4step",
    "ltx-4step-v1",
    "ltx-8step",
    "ltx-undistilled",
    "none",
}
LTX_OVERLAPS = {17, 25, 33, 41, 49}
LTX_VAE_MODES = {"auto", "full", "half", "max"}
DENOISE_LEVELS = {"none", "low", "medium", "high"}
SECONDARY_RESTORATIONS = {"none", "unet-4x", "tvai", "rtx-super-res"}
IMAGE_RESTORATION_MODELS = {"sd-15-jav"}
RTX_SCALES = {2, 4}
RTX_QUALITIES = {"low", "medium", "high", "ultra"}
RTX_STRENGTHS = {"none", "low", "medium", "high", "ultra"}
UPSCALE_MODES = {"none", "rtx-super-res", "span", "realplksr", "dlss5"}
DLSS5_PRESETS = {"default", "j", "k", "l", "m"}
DLSS5_STYLES = {"default", "natural", "cinematic"}
TVAI_SCALES = {1, 2, 4}
VR_MODES = {"auto", "off", "sbs", "sbs-fisheye", "tb"}
CODECS = {"hevc", "h264", "av1", "ffv1", "prores"}
VIDEO_ENCODERS = {"gpu", "cpu"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".ts", ".m2ts", ".mov", ".webm", ".wmv", ".flv", ".m4v",
                    ".mpg", ".mpeg", ".mts", ".3gp"}
DEINTERLACE_MODES = {"off", "fast", "double"}
RETARGET_HIGH_FPS_MODES = {"auto", "on", "off"}
FRAME_GEN_MODES = {"none", "2x"}
LOG_LEVELS = {"debug", "info", "warning", "error"}
POST_EXPORT_ACTIONS = {"none", "shutdown", "command"}

# 供前端初始化和预设合并使用的默认配置（以用户常用的 LTX 为主默认，其余遵循 jasna --help 默认值）
DEFAULT_CONFIG: dict[str, Any] = {
    # 输入输出
    "input": "",
    "output": "",
    "output_pattern": "{original}",
    "working_directory": "",
    "segments": "",
    "fmp4": False,
    "scan_output": "",
    "scan_interval": 1.0,
    # 视频修复 & LTX
    "restoration_model_name": "ltx",
    "restoration_model_path": "",
    "ltx_large_canvas": False,
    "ltx_overlap": 17,
    "ltx_vae_encoder": "auto",
    "ltx_vae_decoder": "auto",
    "ltx_seed": 20260923,
    "ltx_fast": False,
    "ltx_trial": False,
    "ltx_auto_split": 9,
    # BasicVSR++
    "compile_basicvsrpp": True,
    "max_clip_size": 90,
    "temporal_overlap": 8,
    "denoise": "none",
    # 二次修复 & RTX / TVAI
    "secondary_restoration": "none",
    "rtx_scale": 4,
    "rtx_quality": "high",
    "rtx_denoise": "medium",
    "rtx_deblur": "none",
    "tvai_ffmpeg_path": "",
    "tvai_model": "iris-2",
    "tvai_scale": 4,
    "tvai_args": "",
    "tvai_workers": 2,
    "tvai_denoise": False,
    # 全画面超分
    "upscale": "none",
    "upscale_height": 2160,
    "upscale_strength": 1.0,
    "upscale_rtx_quality": "high",
    "upscale_rtx_denoise": "none",
    "upscale_rtx_deblur": "none",
    "upscale_dlss5_preset": "m",
    "upscale_dlss5_style": "default",
    "upscale_dlss5_intensity": 1.0,
    # 检测与 VR
    "detection_model": "rfdetr-v6",
    "detection_model_path": "",
    "detection_score_threshold": "",
    "max_detection_gap": 2,
    "min_detection_duration": 2,
    "scene_detection": True,
    "vr_mode": "auto",
    # 编码与画面处理
    "codec": "hevc",
    "video_encoder": "gpu",
    "cq": "",
    "adaptive_vbr": False,
    "encoder_settings": "",
    "split_encode": False,
    "lut": "",
    "sharpen": "",
    "deinterlace": "off",
    "retarget_high_fps": "auto",
    "frame_generation": "none",
    # 图片修复 (SD 1.5)
    "image_restoration_model_name": "sd-15-jav",
    "sd15_steps": 25,
    "sd15_strength": 0.6,
    "sd15_freeu": True,
    "sd15_seed": 0,
    "sd15_variants": 1,
    # 流媒体模式
    "stream": False,
    "stream_host": "0.0.0.0",
    "stream_port": 8765,
    "stream_segment_duration": 4.0,
    "no_browser": True,
    # 硬件与运行
    "device": "",
    "batch_size": "",
    "fp16": True,
    "log_level": "info",
    "no_progress": False,
    # 导出后动作
    "post_export_action": "none",
    "post_export_command": "",
    "post_export_video_command": "",
}


def _load_hub_settings() -> dict[str, Any]:
    if not SETTINGS_PATH.exists():
        return {}
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def binary_path() -> Path:
    """获取 Jasna 可执行文件路径，展开 ~。"""
    settings = _load_hub_settings()
    raw = str((settings.get("jasna") or {}).get("binary_path") or DEFAULT_BINARY_PATH).strip()
    return Path(raw or DEFAULT_BINARY_PATH).expanduser()


def delete_source_enabled() -> bool:
    """修复成功后是否删除原片，默认保留以便排查画质问题。每次完成时读取，修改后无需重启。"""
    return (_load_hub_settings().get("jasna") or {}).get("delete_source") is True


def list_installed_weights(bin_path: Path | None = None) -> dict[str, list[str]]:
    """扫描 model_weights/ 下已安装的检测与修复权重。"""
    target = (bin_path or binary_path()).parent / "model_weights"
    if not target.is_dir():
        return {"entries": [], "detection_models": ["rfdetr-v6", "rfdetr-vr-v1", "lada-yolo-v4"], "ltx_installed": False}
    entries: list[str] = []
    detection: set[str] = {"rfdetr-v6", "rfdetr-vr-v1", "lada-yolo-v4"}
    ltx_installed = False
    for child in sorted(target.iterdir()):
        entries.append(child.name)
        if child.is_dir() and "ltx" in child.name.lower():
            ltx_installed = True
        if child.is_file():
            if child.name.startswith("rfdetr-") and child.suffix in {".onnx", ".pt"}:
                detection.add(child.stem)
            elif "yolo" in child.name.lower() and child.suffix == ".pt":
                if "v4" in child.name.lower():
                    detection.add("lada-yolo-v4")
                elif "zelefans" in child.name.lower():
                    detection.add("zelefans-vr-yolo-v2")
    return {
        "entries": entries,
        "detection_models": sorted(detection),
        "ltx_installed": ltx_installed,
    }


def _run_quick_cli(args: list[str], timeout: float = 20.0) -> tuple[int, str]:
    exe = binary_path()
    if not exe.exists():
        return 127, f"未找到 Jasna 可执行文件：{exe}"
    try:
        proc = subprocess.run(
            [str(exe), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(exe.parent),
        )
        output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return proc.returncode, output.strip()
    except subprocess.TimeoutExpired:
        return 124, "命令执行超时"
    except Exception as exc:
        return 1, str(exc)


def get_info(check_activation: bool = True) -> dict[str, Any]:
    """返回 Jasna 环境信息、已安装权重与激活状态。"""
    exe = binary_path()
    exists = exe.is_file() and os.access(exe, os.X_OK)
    weights = list_installed_weights(exe)
    version = ""
    activation_output = ""
    activated = False
    if exists:
        rc_v, out_v = _run_quick_cli(["--version"], timeout=10.0)
        if rc_v == 0:
            lines = [line.strip() for line in out_v.splitlines() if line.strip() and not line.strip().startswith("Jasna:")]
            version = lines[-1] if lines else out_v
        if check_activation:
            rc_a, out_a = _run_quick_cli(["--activation-status"], timeout=15.0)
            lines_a = [
                line.strip()
                for line in out_a.splitlines()
                if line.strip() and not line.strip().startswith("Jasna: checking") and not line.strip().startswith("Jasna: installation")
            ]
            activation_output = "\n".join(lines_a)
            activated = rc_a == 0 and ("已激活" in activation_output or "activated" in activation_output.lower()) and "请先" not in activation_output
    return {
        "binary_path": str(exe),
        "exists": exists,
        "version": version,
        "activated": activated,
        "activation_output": activation_output,
        "weights": weights,
        "default_config": DEFAULT_CONFIG,
    }


def activate_license(license_code: str, online: bool = False) -> dict[str, Any]:
    """调用 Jasna CLI 输入许可证码激活。"""
    code = (license_code or "").strip()
    if not code:
        raise ValueError("许可证码不能为空")
    args = ["--license-code", code]
    if online:
        args.append("--online")
    rc, output = _run_quick_cli(args, timeout=30.0)
    lines = [
        line.strip()
        for line in output.splitlines()
        if line.strip() and not line.strip().startswith("Jasna: checking") and not line.strip().startswith("Jasna: installation")
    ]
    cleaned = "\n".join(lines)
    ok = rc == 0 and ("已激活" in cleaned or "activated" in cleaned.lower())
    return {"ok": ok, "returncode": rc, "output": cleaned}


def _to_str(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _to_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _to_int(value: Any, name: str, min_val: int | None = None, max_val: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是整数") from exc
    if min_val is not None and parsed < min_val:
        raise ValueError(f"{name} 不能小于 {min_val}")
    if max_val is not None and parsed > max_val:
        raise ValueError(f"{name} 不能大于 {max_val}")
    return parsed


def _to_float(value: Any, name: str, min_val: float | None = None, max_val: float | None = None) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是数字") from exc
    if min_val is not None and parsed < min_val:
        raise ValueError(f"{name} 不能小于 {min_val}")
    if max_val is not None and parsed > max_val:
        raise ValueError(f"{name} 不能大于 {max_val}")
    return parsed


def _expand_path_if_needed(raw: str) -> str:
    text = raw.strip()
    if not text or text == "-":
        return text
    if text.startswith("~"):
        return str(Path(text).expanduser())
    return text


def normalize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    """将输入配置与默认配置合并，保留已知键。"""
    merged = dict(DEFAULT_CONFIG)
    if isinstance(raw, dict):
        for key in DEFAULT_CONFIG:
            if key in raw:
                merged[key] = raw[key]
    return merged


def build_cli_args(raw_config: dict[str, Any], require_input: bool = False) -> list[str]:
    """将表单配置校验并转换为 Jasna CLI 参数列表（不含可执行文件本身）。"""
    cfg = normalize_config(raw_config)
    args: list[str] = []

    inp = _expand_path_if_needed(_to_str(cfg["input"]))
    if require_input and not inp:
        raise ValueError("请填写输入视频、图片或文件夹路径（--input）")
    if inp:
        args.extend(["--input", inp])

    stream_mode = _to_bool(cfg["stream"], False)
    scan_output = _expand_path_if_needed(_to_str(cfg["scan_output"]))

    if stream_mode:
        args.append("--stream")
        host = _to_str(cfg["stream_host"]) or "0.0.0.0"
        if host != "0.0.0.0":
            args.extend(["--stream-host", host])
        port = _to_int(cfg["stream_port"], "stream_port", 1, 65535)
        if port != 8765:
            args.extend(["--stream-port", str(port)])
        seg_dur = _to_float(cfg["stream_segment_duration"], "stream_segment_duration", 0.5, 60.0)
        if seg_dur != 4.0:
            args.extend(["--stream-segment-duration", str(seg_dur)])
        if _to_bool(cfg["no_browser"], True):
            args.append("--no-browser")
    else:
        out = _expand_path_if_needed(_to_str(cfg["output"]))
        if out:
            args.extend(["--output", out])
        out_pat = _to_str(cfg["output_pattern"])
        if out_pat and out_pat not in ("{original}", "{original}_out"):
            args.extend(["--output-pattern", out_pat])

    if scan_output:
        args.extend(["--scan-output", scan_output])
        scan_interval = _to_float(cfg["scan_interval"], "scan_interval", 0.0, 3600.0)
        if scan_interval != 1.0:
            args.extend(["--scan-interval", str(scan_interval)])

    work_dir = _expand_path_if_needed(_to_str(cfg["working_directory"]))
    if work_dir:
        args.extend(["--working-directory", work_dir])

    # 修复模型
    model = _to_str(cfg["restoration_model_name"]) or "ltx"
    if model not in RESTORATION_MODELS:
        raise ValueError(f"不支持的修复模型：{model}")
    args.extend(["--restoration-model-name", model])

    model_path = _expand_path_if_needed(_to_str(cfg["restoration_model_path"]))
    if model_path:
        args.extend(["--restoration-model-path", model_path])

    is_ltx = model.startswith("ltx")
    if is_ltx:
        if _to_bool(cfg["ltx_large_canvas"], False):
            args.append("--ltx-large-canvas")
        overlap = _to_int(cfg["ltx_overlap"], "ltx_overlap")
        if overlap not in LTX_OVERLAPS:
            raise ValueError(f"ltx_overlap 仅支持 {sorted(LTX_OVERLAPS)}")
        if overlap != 17:
            args.extend(["--ltx-overlap", str(overlap)])
        vae_enc = _to_str(cfg["ltx_vae_encoder"]) or "auto"
        if vae_enc not in LTX_VAE_MODES:
            raise ValueError(f"不支持的 ltx_vae_encoder：{vae_enc}")
        if vae_enc != "auto":
            args.extend(["--ltx-vae-encoder", vae_enc])
        vae_dec = _to_str(cfg["ltx_vae_decoder"]) or "auto"
        if vae_dec not in LTX_VAE_MODES:
            raise ValueError(f"不支持的 ltx_vae_decoder：{vae_dec}")
        if vae_dec != "auto":
            args.extend(["--ltx-vae-decoder", vae_dec])
        seed_raw = _to_str(cfg["ltx_seed"])
        if seed_raw:
            seed = _to_int(seed_raw, "ltx_seed")
            if seed != 20260923:
                args.extend(["--ltx-seed", str(seed)])
        if _to_bool(cfg["ltx_fast"], False):
            args.append("--ltx-fast")
        if _to_bool(cfg["ltx_trial"], False):
            args.append("--ltx-trial")
        auto_split = _to_int(cfg["ltx_auto_split"], "ltx_auto_split", 0, 100)
        if auto_split != 9:
            args.extend(["--ltx-auto-split", str(auto_split)])
    elif model == "basicvsrpp":
        if not _to_bool(cfg["compile_basicvsrpp"], True):
            args.append("--no-compile-basicvsrpp")
        max_clip = _to_int(cfg["max_clip_size"], "max_clip_size", 4, 2000)
        if max_clip != 90:
            args.extend(["--max-clip-size", str(max_clip)])
        temp_overlap = _to_int(cfg["temporal_overlap"], "temporal_overlap", 0, 500)
        if temp_overlap != 8:
            args.extend(["--temporal-overlap", str(temp_overlap)])

    denoise = _to_str(cfg["denoise"]) or "none"
    if denoise not in DENOISE_LEVELS:
        raise ValueError(f"不支持的降噪等级：{denoise}")
    if denoise != "none":
        args.extend(["--denoise", denoise])

    # 二次修复
    secondary = _to_str(cfg["secondary_restoration"]) or "none"
    if secondary not in SECONDARY_RESTORATIONS:
        raise ValueError(f"不支持的二次修复：{secondary}")
    if secondary != "none":
        args.extend(["--secondary-restoration", secondary])
        if secondary == "rtx-super-res":
            rtx_scale = _to_int(cfg["rtx_scale"], "rtx_scale")
            if rtx_scale not in RTX_SCALES:
                raise ValueError("rtx_scale 仅支持 2 或 4")
            if rtx_scale != 4 and not is_ltx:
                args.extend(["--rtx-scale", str(rtx_scale)])
            rtx_q = _to_str(cfg["rtx_quality"]) or "high"
            if rtx_q not in RTX_QUALITIES:
                raise ValueError(f"不支持的 rtx_quality：{rtx_q}")
            if rtx_q != "high":
                args.extend(["--rtx-quality", rtx_q])
            rtx_dn = _to_str(cfg["rtx_denoise"]) or "medium"
            if rtx_dn not in RTX_STRENGTHS:
                raise ValueError(f"不支持的 rtx_denoise：{rtx_dn}")
            if rtx_dn != "medium":
                args.extend(["--rtx-denoise", rtx_dn])
            rtx_db = _to_str(cfg["rtx_deblur"]) or "none"
            if rtx_db not in RTX_STRENGTHS:
                raise ValueError(f"不支持的 rtx_deblur：{rtx_db}")
            if rtx_db != "none":
                args.extend(["--rtx-deblur", rtx_db])
        elif secondary == "tvai":
            tvai_ffmpeg = _expand_path_if_needed(_to_str(cfg["tvai_ffmpeg_path"]))
            if tvai_ffmpeg:
                args.extend(["--tvai-ffmpeg-path", tvai_ffmpeg])
            tvai_model = _to_str(cfg["tvai_model"]) or "iris-2"
            if tvai_model != "iris-2":
                args.extend(["--tvai-model", tvai_model])
            tvai_scale = _to_int(cfg["tvai_scale"], "tvai_scale")
            if tvai_scale not in TVAI_SCALES:
                raise ValueError("tvai_scale 仅支持 1, 2, 4")
            if tvai_scale != 4:
                args.extend(["--tvai-scale", str(tvai_scale)])
            tvai_args = _to_str(cfg["tvai_args"])
            if tvai_args:
                args.extend(["--tvai-args", tvai_args])
            tvai_workers = _to_int(cfg["tvai_workers"], "tvai_workers", 1, 16)
            if tvai_workers != 2:
                args.extend(["--tvai-workers", str(tvai_workers)])
            if _to_bool(cfg["tvai_denoise"], False):
                args.append("--tvai-denoise")

    # 全画面超分
    upscale = _to_str(cfg["upscale"]) or "none"
    if upscale not in UPSCALE_MODES:
        raise ValueError(f"不支持的超分模式：{upscale}")
    if upscale != "none":
        args.extend(["--upscale", upscale])
        up_h = _to_int(cfg["upscale_height"], "upscale_height", 480, 4320)
        if up_h % 2 != 0:
            raise ValueError("upscale_height 必须是偶数（480-4320）")
        if up_h != 2160:
            args.extend(["--upscale-height", str(up_h)])
        up_s = _to_float(cfg["upscale_strength"], "upscale_strength", 0.0, 1.0)
        if up_s != 1.0:
            args.extend(["--upscale-strength", str(up_s)])
        if upscale == "rtx-super-res":
            uq = _to_str(cfg["upscale_rtx_quality"]) or "high"
            if uq not in RTX_QUALITIES:
                raise ValueError(f"不支持的 upscale_rtx_quality：{uq}")
            if uq != "high":
                args.extend(["--upscale-rtx-quality", uq])
            udn = _to_str(cfg["upscale_rtx_denoise"]) or "none"
            if udn not in RTX_STRENGTHS:
                raise ValueError(f"不支持的 upscale_rtx_denoise：{udn}")
            if udn != "none":
                args.extend(["--upscale-rtx-denoise", udn])
            udb = _to_str(cfg["upscale_rtx_deblur"]) or "none"
            if udb not in RTX_STRENGTHS:
                raise ValueError(f"不支持的 upscale_rtx_deblur：{udb}")
            if udb != "none":
                args.extend(["--upscale-rtx-deblur", udb])
        elif upscale == "dlss5":
            dp = _to_str(cfg["upscale_dlss5_preset"]) or "m"
            if dp not in DLSS5_PRESETS:
                raise ValueError(f"不支持的 upscale_dlss5_preset：{dp}")
            if dp != "m":
                args.extend(["--upscale-dlss5-preset", dp])
            ds = _to_str(cfg["upscale_dlss5_style"]) or "default"
            if ds not in DLSS5_STYLES:
                raise ValueError(f"不支持的 upscale_dlss5_style：{ds}")
            if ds != "default":
                args.extend(["--upscale-dlss5-style", ds])
            di = _to_float(cfg["upscale_dlss5_intensity"], "upscale_dlss5_intensity", 0.0, 2.0)
            if di != 1.0:
                args.extend(["--upscale-dlss5-intensity", str(di)])

    # 检测与 VR
    det_model = _to_str(cfg["detection_model"]) or "rfdetr-v6"
    if det_model != "rfdetr-v6":
        args.extend(["--detection-model", det_model])
    det_path = _expand_path_if_needed(_to_str(cfg["detection_model_path"]))
    if det_path:
        args.extend(["--detection-model-path", det_path])
    det_thresh_raw = _to_str(cfg["detection_score_threshold"])
    if det_thresh_raw:
        det_thresh = _to_float(det_thresh_raw, "detection_score_threshold", 0.0, 1.0)
        args.extend(["--detection-score-threshold", str(det_thresh)])
    max_gap = _to_int(cfg["max_detection_gap"], "max_detection_gap", 0, 1000)
    if max_gap != 2:
        args.extend(["--max-detection-gap", str(max_gap)])
    min_dur = _to_int(cfg["min_detection_duration"], "min_detection_duration", 0, 1000)
    if min_dur != 2:
        args.extend(["--min-detection-duration", str(min_dur)])
    if not _to_bool(cfg["scene_detection"], True):
        args.append("--no-scene-detection")

    vr_mode = _to_str(cfg["vr_mode"]) or "auto"
    if vr_mode not in VR_MODES:
        raise ValueError(f"不支持的 VR 模式：{vr_mode}")
    if vr_mode != "auto":
        args.extend(["--vr-mode", vr_mode])

    # 编码与画面后处理
    codec = _to_str(cfg["codec"]) or "hevc"
    if codec not in CODECS:
        raise ValueError(f"不支持的视频编码器：{codec}")
    if codec != "hevc":
        args.extend(["--codec", codec])
    venc = _to_str(cfg["video_encoder"]) or "gpu"
    if venc not in VIDEO_ENCODERS:
        raise ValueError(f"不支持的编码方式：{venc}")
    if venc != "gpu":
        args.extend(["--video-encoder", venc])
    cq_raw = _to_str(cfg["cq"])
    if cq_raw:
        cq = _to_int(cq_raw, "cq", 0, 63)
        args.extend(["--cq", str(cq)])
    enc_settings = _to_str(cfg["encoder_settings"])
    if enc_settings:
        args.extend(["--encoder-settings", enc_settings])
    if _to_bool(cfg["split_encode"], False):
        args.append("--split-encode")
    lut = _expand_path_if_needed(_to_str(cfg["lut"]))
    if lut:
        args.extend(["--lut", lut])
    sharpen_raw = _to_str(cfg["sharpen"])
    if sharpen_raw:
        sharpen = _to_float(sharpen_raw, "sharpen", 0.0, 1.0)
        args.extend(["--sharpen", str(sharpen)])
    deinterlace = _to_str(cfg["deinterlace"]) or "off"
    if deinterlace not in DEINTERLACE_MODES:
        raise ValueError(f"不支持的去隔行模式：{deinterlace}")
    if deinterlace != "off":
        args.extend(["--deinterlace", deinterlace])
    retarget = _to_str(cfg["retarget_high_fps"]) or "auto"
    if retarget not in RETARGET_HIGH_FPS_MODES:
        raise ValueError(f"不支持的高帧率处理模式：{retarget}")
    if retarget != "auto":
        args.extend(["--retarget-high-fps", retarget])
    frame_gen = _to_str(cfg["frame_generation"]) or "none"
    if frame_gen not in FRAME_GEN_MODES:
        raise ValueError(f"不支持的补帧模式：{frame_gen}")
    if frame_gen != "none":
        args.extend(["--frame-generation", frame_gen])
    if _to_bool(cfg["fmp4"], False):
        args.append("--fmp4")
    segments = _to_str(cfg["segments"])
    if segments:
        args.extend(["--segments", segments])

    # 图片修复（仅在非默认时传递）
    img_model = _to_str(cfg["image_restoration_model_name"]) or "sd-15-jav"
    if img_model not in IMAGE_RESTORATION_MODELS:
        raise ValueError(f"不支持的图片修复模型：{img_model}")
    sd15_steps = _to_int(cfg["sd15_steps"], "sd15_steps", 1, 200)
    if sd15_steps != 25:
        args.extend(["--sd15-steps", str(sd15_steps)])
    sd15_strength = _to_float(cfg["sd15_strength"], "sd15_strength", 0.05, 0.7)
    if sd15_strength != 0.6:
        args.extend(["--sd15-strength", str(sd15_strength)])
    if not _to_bool(cfg["sd15_freeu"], True):
        args.append("--no-sd15-freeu")
    sd15_seed = _to_int(cfg["sd15_seed"], "sd15_seed")
    if sd15_seed != 0:
        args.extend(["--sd15-seed", str(sd15_seed)])
    sd15_variants = _to_int(cfg["sd15_variants"], "sd15_variants", 1, 32)
    if sd15_variants != 1:
        args.extend(["--sd15-variants", str(sd15_variants)])

    # 硬件与日志
    device = _to_str(cfg["device"])
    if device:
        args.extend(["--device", device])
    batch_size_raw = _to_str(cfg["batch_size"])
    if batch_size_raw:
        batch_size = _to_int(batch_size_raw, "batch_size", 1, 256)
        args.extend(["--batch-size", str(batch_size)])
    if not _to_bool(cfg["fp16"], True):
        args.append("--no-fp16")
    log_level = _to_str(cfg["log_level"]) or "info"
    if log_level not in LOG_LEVELS:
        raise ValueError(f"不支持的日志级别：{log_level}")
    if log_level != "error":
        args.extend(["--log-level", log_level])
    if _to_bool(cfg["no_progress"], False):
        args.append("--no-progress")

    # 导出后动作
    post_action = _to_str(cfg["post_export_action"]) or "none"
    if post_action not in POST_EXPORT_ACTIONS:
        raise ValueError(f"不支持的导出后动作：{post_action}")
    if post_action != "none":
        args.extend(["--post-export-action", post_action])
    post_cmd = _to_str(cfg["post_export_command"])
    if post_cmd:
        args.extend(["--post-export-command", post_cmd])
    post_video_cmd = _to_str(cfg["post_export_video_command"])
    if post_video_cmd:
        args.extend(["--post-export-video-command", post_video_cmd])

    return args


def place_output(raw_config: dict[str, Any]) -> dict[str, Any]:
    """文件列表中的单个文件统一输出到 output 目录，默认沿用原名。"""
    cfg = dict(raw_config)
    source = file_manager.jasna_library_file(_expand_path_if_needed(_to_str(cfg.get("input"))))
    if source is None:
        return cfg
    pattern = _to_str(cfg.get("output_pattern")) or "{original}"
    if re.search(r"[\\/\x00-\x1f]", pattern) or pattern.startswith("."):
        raise ValueError("文件名模板不能包含路径分隔符或以点开头")
    stem, ext = os.path.splitext(source.name)
    name = pattern.replace("{original}", stem)
    if re.search(r"\.[A-Za-z0-9]{2,5}$", pattern):
        name, ext = os.path.splitext(name)
    cfg["output"] = str(file_manager.jasna_dir("output") / file_manager.jasna_filename(name, ext))
    return cfg


def adaptive_encoding(raw_config: dict[str, Any]) -> dict[str, Any]:
    """启动前按源视频短边选择 HEVC 浮动码率上限，保留修复参数和 CQ。"""
    cfg = normalize_config(raw_config)
    if not _to_bool(cfg["adaptive_vbr"]) or cfg["codec"] != "hevc" or cfg["video_encoder"] != "gpu":
        return cfg
    source = Path(_expand_path_if_needed(_to_str(cfg["input"])))
    if not source.is_file() or source.suffix.lower() not in VIDEO_EXTENSIONS:
        return cfg
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries", "stream=width,height",
             "-of", "json", str(source.absolute())],
            capture_output=True, text=True, check=True, timeout=15,
        )
        stream = json.loads(probe.stdout)["streams"][0]
        short = min(int(stream["width"]), int(stream["height"]))
        if short <= 0:
            raise ValueError("分辨率无效")
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError("无法读取视频分辨率，请检查源文件和 ffprobe，或关闭自适应码率") from exc
    # 纵向视频使用相同档位。两秒缓冲允许短时波动，复杂画面可提高量化值以控制码率。
    limit = 1_500_000 if short <= 720 else 3_500_000 if short <= 1080 else 8_500_000
    cfg["encoder_settings"] = f"rc=vbr,maxrate={limit},bufsize={limit * 2},qmax=51"
    return cfg


def preview_command(raw_config: dict[str, Any]) -> dict[str, Any]:
    """返回即将执行的 CLI 参数列表与可直接复制的 shell 命令字符串。"""
    args = build_cli_args(adaptive_encoding(raw_config), require_input=False)
    full = [str(binary_path()), *args]
    return {
        "args": full,
        "command": shlex.join(full),
    }


# ---------------------------------------------------------------------------
# 配置文件 / 预设管理（按账号持久化在 SQLite user_settings）
# ---------------------------------------------------------------------------

def _builtin_profiles() -> list[dict[str, Any]]:
    now = time.time()
    ltx_default = normalize_config({"restoration_model_name": "ltx"})
    ltx_4step = normalize_config({"restoration_model_name": "ltx-4step"})
    basic_default = normalize_config({"restoration_model_name": "basicvsrpp"})
    return [
        {"name": "LTX 默认", "config": ltx_default, "builtin": True, "updated_at": now},
        {"name": "LTX 4-Step 高质量", "config": ltx_4step, "builtin": True, "updated_at": now},
        {"name": "BasicVSR++ 快速", "config": basic_default, "builtin": True, "updated_at": now},
    ]


def _load_profile_store(owner: str) -> dict[str, Any]:
    raw = database.get_user_setting(owner, PROFILES_SETTING_KEY)
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get("profiles"), list):
                return data
        except Exception:
            pass
    return {"active": "LTX 默认", "profiles": []}


def _save_profile_store(owner: str, store: dict[str, Any]) -> None:
    database.set_user_setting(owner, PROFILES_SETTING_KEY, json.dumps(store, ensure_ascii=False))


def list_profiles(owner: str) -> dict[str, Any]:
    """返回内置预设 + 用户自定义配置文件列表，以及上次选中的名称。"""
    store = _load_profile_store(owner)
    custom = [
        {
            "name": str(item.get("name") or "").strip(),
            "config": normalize_config(item.get("config")),
            "builtin": False,
            "updated_at": float(item.get("updated_at") or 0),
        }
        for item in store.get("profiles", [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    custom_names = {item["name"] for item in custom}
    builtins = [item for item in _builtin_profiles() if item["name"] not in custom_names]
    combined = custom + builtins
    active = str(store.get("active") or "LTX 默认")
    if not any(item["name"] == active for item in combined):
        active = combined[0]["name"] if combined else "LTX 默认"
    return {"active": active, "profiles": combined}


def save_profile(owner: str, name: str, config: dict[str, Any], set_active: bool = True) -> dict[str, Any]:
    """新建或覆盖保存一个配置文件预设。"""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("配置文件名称不能为空")
    if len(clean_name) > 64:
        raise ValueError("配置文件名称不能超过 64 个字符")
    normalized = normalize_config(config)
    store = _load_profile_store(owner)
    profiles = [item for item in store.get("profiles", []) if isinstance(item, dict) and item.get("name") != clean_name]
    profiles.insert(0, {"name": clean_name, "config": normalized, "updated_at": time.time()})
    store["profiles"] = profiles
    if set_active:
        store["active"] = clean_name
    _save_profile_store(owner, store)
    return list_profiles(owner)


def set_active_profile(owner: str, name: str) -> dict[str, Any]:
    """记录当前选中的配置文件名称。"""
    clean_name = (name or "").strip()
    store = _load_profile_store(owner)
    if clean_name:
        store["active"] = clean_name
        _save_profile_store(owner, store)
    return list_profiles(owner)


def delete_profile(owner: str, name: str) -> dict[str, Any]:
    """删除一个用户自定义的配置文件预设。"""
    clean_name = (name or "").strip()
    store = _load_profile_store(owner)
    before = len(store.get("profiles", []))
    profiles = [item for item in store.get("profiles", []) if isinstance(item, dict) and item.get("name") != clean_name]
    if len(profiles) == before:
        raise ValueError("未找到该自定义配置文件（内置预设不可删除）")
    store["profiles"] = profiles
    if store.get("active") == clean_name:
        store["active"] = profiles[0]["name"] if profiles else "LTX 默认"
    _save_profile_store(owner, store)
    return list_profiles(owner)


# ---------------------------------------------------------------------------
# 后台任务运行与实时日志
# ---------------------------------------------------------------------------

def _output_signature(path: Path | None) -> tuple[int, int, int, int] | None:
    """记录普通文件的身份和版本，防止误下载旧文件或后来被替换的结果。"""
    if path is None:
        return None
    try:
        info = path.lstat()
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _log_path(task_id: str) -> Path:
    return LOG_DIR.expanduser() / f"{task_id}.log"


class JasnaTask:
    def __init__(self, task_id: str, owner: str, profile_name: str, config: dict[str, Any], args: list[str]) -> None:
        self.id = task_id
        self.owner = owner
        self.profile_name = profile_name
        self.config = config
        self.args = args
        self.command = shlex.join(args)
        self.input_alias: Path | None = None
        self.output_alias: Path | None = None
        self.output_path: Path | None = None
        self.output_signature: tuple[int, int, int, int] | None = None
        self.status = "running"  # running | completed | failed | stopped
        self.returncode: int | None = None
        self.created_at = time.time()
        self.finished_at: float | None = None
        self.logs: deque[str] = deque(maxlen=400)
        self.log_write_failed = False
        self.proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def append_log(self, line: str) -> None:
        with self._lock:
            self.logs.append(line)
            # 磁盘写满等日志写入错误不能中断任务，内存中仍保留最近日志。
            try:
                path = _log_path(self.id)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with open(fd, "a", encoding="utf-8") as stream:
                    stream.write(line + "\n")
            except OSError:
                if not self.log_write_failed:
                    self.log_write_failed = True
                    logging.exception("Jasna 日志写入失败，任务编号 %s", self.id)

    def snapshot(self, include_logs: bool = False) -> dict[str, Any]:
        with self._lock:
            data: dict[str, Any] = {
                "id": self.id,
                "owner": self.owner,
                "profile_name": self.profile_name,
                "input": self.config.get("input", ""),
                "output": self.config.get("output", ""),
                "model": self.config.get("restoration_model_name", "ltx"),
                "command": self.command,
                "downloadable": self.status == "completed" and self.output_signature is not None,
                "status": self.status,
                "returncode": self.returncode,
                "created_at": self.created_at,
                "finished_at": self.finished_at,
                "log_count": len(self.logs),
                "last_line": self.logs[-1] if self.logs else "",
            }
            if include_logs:
                data["logs"] = list(self.logs)
            return data


_tasks_lock = threading.Lock()
_tasks: dict[str, JasnaTask] = {}
_task_order: deque[str] = deque(maxlen=50)


def _prepare_upload_names(task: JasnaTask) -> None:
    """仅处理文件列表中的单个文件。原件不改名，CLI 使用 work 目录中的临时硬链接。"""
    source = file_manager.jasna_library_file(_expand_path_if_needed(_to_str(task.config.get("input"))))
    if source is None or source.parent == file_manager.jasna_dir("file") or not source.is_file():
        return
    work, finished = file_manager.jasna_dir("work"), file_manager.jasna_dir("output")
    for folder in (work, finished):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    extension = source.suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", extension):
        extension = ""
    task.input_alias = work / f"input_{task.id}{extension}"
    options = dict(task.config, input=str(task.input_alias), output_pattern="")
    if task.output_path is not None and not os.path.isdir(task.output_path):
        ext = task.output_path.suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
            ext = extension
        # output 目录只出现完整成片，完成后在同一磁盘内更名发布。
        folder = work if task.output_path.parent == finished else task.output_path.parent
        task.output_alias = folder / f"output_{task.id}{ext}"
        if os.path.lexists(task.output_alias):
            raise FileExistsError("临时输出文件已存在，请重试")
        options["output"] = str(task.output_alias)
    task.args = [task.args[0], *build_cli_args(options, require_input=True)]
    task.command = shlex.join(task.args)


def _publish_upload_result(temporary: Path, requested: Path) -> Path:
    """同一磁盘内发布已完成的结果；以独占方式占用名称，避免覆盖同名文件。"""
    stem, ext = os.path.splitext(requested.name)
    # 原名接近文件系统长度上限时，优先保留默认后缀。
    suffix = "_out" if stem.endswith("_out") else ""
    stem = stem.removesuffix(suffix)
    for number in range(1, 10001):
        extra = "" if number == 1 else f"_{number}"
        result = requested.with_name(file_manager.jasna_filename(stem, suffix + extra + ext))
        try:
            result.touch(exist_ok=False)
        except FileExistsError:
            continue
        try:
            temporary.replace(result)
        except OSError:
            result.unlink(missing_ok=True)
            raise
        return result
    raise FileExistsError("同名输出文件过多，请修改文件名模板")


def _check_video(path: Path) -> bool:
    """确认存在可读的视频流，探测不可用时保留原片。"""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries", "stream=width,height",
             "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=20,
        )
        return result.returncode == 0 and bool(re.fullmatch(r"[1-9]\d*,[1-9]\d*", result.stdout.strip()))
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False


def _remove_uploaded_video(task: JasnaTask, source: Path, signature: tuple[int, ...]) -> None:
    """成片登记成功后，再核对原片和成片均未被替换。"""
    if (source.parent.is_symlink() or _output_signature(source) != signature
            or _output_signature(task.output_path) != task.output_signature):
        task.append_log("[系统] 文件已变化，保留原片")
        return
    try:
        source.unlink()
        task.append_log("[系统] 成片已验证，已删除上传的源视频")
    except OSError as exc:
        task.append_log(f"[系统] 源视频清理失败：{exc}")


def _run_task_thread(task: JasnaTask, cwd: Path) -> None:
    linked = False
    source = None
    signature = None
    resume = None
    verified = False
    try:
        output = _expand_path_if_needed(_to_str(task.config.get("output")))
        if output and output != "-" and not _to_bool(task.config.get("stream")):
            task.output_path = cwd / output
        _prepare_upload_names(task)
        if task.input_alias:
            source = Path(_expand_path_if_needed(task.config["input"]))
            task.input_alias.hardlink_to(source)
            linked = True
            signature = _output_signature(task.input_alias)
            if task.output_alias:
                folder = task.output_alias.with_name(f".output_{task.id}.jasna-resume")
                if os.path.lexists(folder):
                    raise FileExistsError("临时修复目录已存在，请重试")
                resume = folder
        before = _output_signature(task.output_alias or task.output_path)
        # 同步启动与停止，防止用户立即点击停止后仍创建 CLI。
        with _tasks_lock:
            if task.status != "running":
                return
            proc = subprocess.Popen(
                task.args,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
            task.proc = proc
        if proc.stdout is not None:
            with proc.stdout:
                for raw_line in proc.stdout:
                    line = raw_line.rstrip("\r\n")
                    if line:
                        task.append_log(line)
        rc = proc.wait()
        task.returncode = rc
        if rc == 0 and task.status == "running":
            if task.output_alias and task.output_path:
                if not _output_signature(task.output_alias):
                    raise FileNotFoundError("Jasna 未生成指定的输出文件，请检查日志")
                task.output_path = _publish_upload_result(task.output_alias, task.output_path)
                task.config["output"] = str(task.output_path)
                task.append_log(f"[系统] 输出文件：{task.output_path}")
            after = _output_signature(task.output_path)
            if after != before:
                task.output_signature = after
                if (after and source and signature and task.output_alias and task.output_path
                        and source.parent != file_manager.jasna_dir("output")
                        and source.suffix.lower() in VIDEO_EXTENSIONS):
                    verified = _check_video(task.output_path)
                    if not verified:
                        task.append_log("[系统] 无法验证成片视频流，保留原片")
                    else:
                        # 原片可能随后删除，先留下色彩对比依据。留档失败不影响修复结果。
                        try:
                            task.append_log("[色彩] " + jasna_color.archive(
                                _log_path(task.id), source, task.output_path, task_id=task.id,
                                profile=task.profile_name, command=task.command))
                        except Exception as exc:
                            task.append_log(f"[色彩] 留档失败：{exc}")
        if task.status == "running" and rc != 0:
            task.status = "failed"
    except Exception as exc:
        task.append_log(f"[错误] 启动失败：{exc}")
        task.status = "failed"
    finally:
        # 只清理本任务启动前不存在的临时输出和续修目录，不扫描其他任务。
        if resume and task.output_alias and task.proc and task.proc.poll() is not None:
            for path in (task.output_alias, resume):
                try:
                    if path == resume and not path.is_symlink() and path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink(missing_ok=True)
                except OSError as exc:
                    task.append_log(f"[系统] 临时文件清理失败：{exc}")
        if linked and task.input_alias:
            try:
                task.input_alias.unlink(missing_ok=True)
            except OSError:
                logging.exception("清理 Jasna 临时输入名失败，任务编号 %s", task.id)
        task.finished_at = time.time()
        # Hub 从共享库读取成片，发布「已完成」前必须先提交下载记录。
        if task.status == "running":
            with _tasks_lock:
                if task.output_signature and _tasks.get(task.id) is task:
                    try:
                        summary = {**task.snapshot(), "status": "completed", "downloadable": True}
                        with database.connect() as conn:
                            conn.execute(
                                "INSERT INTO jasna_results(owner,id,created,summary,path,signature) VALUES(?,?,?,?,?,?)",
                                (task.owner, task.id, task.created_at, json.dumps(summary, ensure_ascii=False),
                                 str(task.output_path), json.dumps(task.output_signature)),
                            )
                    except Exception:
                        logging.exception("保存 Jasna 下载记录失败，任务编号 %s", task.id)
                        task.append_log("[错误] 文件已输出，但下载记录写入失败，请检查服务器文件。")
                        task.output_signature = None
                    else:
                        if verified and source and signature and delete_source_enabled():
                            _remove_uploaded_video(task, source, signature)
                task.status = "completed"


def start_task(owner: str, raw_config: dict[str, Any], profile_name: str = "") -> dict[str, Any]:
    """校验参数并启动一个后台 Jasna CLI 任务。"""
    exe = binary_path()
    if not exe.is_file():
        raise ValueError(f"未找到 Jasna 可执行文件：{exe}")
    cfg = adaptive_encoding(raw_config)
    cli_args = build_cli_args(cfg, require_input=True)
    full_args = [str(exe), *cli_args]

    task_id = uuid.uuid4().hex[:12]
    task = JasnaTask(task_id=task_id, owner=owner, profile_name=profile_name, config=cfg, args=full_args)
    with _tasks_lock:
        # 多个浏览器页面也共用同一条修复队列，停止信号发出后等子进程退出。
        if any(t.status == "running" or (t.proc and t.proc.poll() is None) for t in _tasks.values()):
            raise ValueError("已有 Jasna 修复任务运行中，请等待完成后再开始")
        _tasks[task_id] = task
        _task_order.appendleft(task_id)
        # 清理超出窗口的已完成旧任务
        active_ids = set(_task_order)
        for stale_id in list(_tasks.keys()):
            if stale_id not in active_ids and _tasks[stale_id].status != "running":
                _tasks.pop(stale_id, None)

    thread = threading.Thread(target=_run_task_thread, args=(task, exe.parent), daemon=True, name=f"jasna-{task_id}")
    try:
        thread.start()
    except RuntimeError:
        task.status = "failed"
        raise
    return task.snapshot(include_logs=True)


def list_tasks(owner: str) -> list[dict[str, Any]]:
    with _tasks_lock:
        items = {tid: _tasks[tid].snapshot() for tid in _task_order
                 if tid in _tasks and _tasks[tid].owner == owner}
    with database.connect() as conn:
        rows = conn.execute("SELECT id,summary FROM jasna_results WHERE owner=? ORDER BY created DESC LIMIT 50", (owner,))
        for row in rows:
            if row["id"] not in items:
                items[row["id"]] = json.loads(row["summary"])
    return sorted(items.values(), key=lambda item: item["created_at"], reverse=True)[:50]


def get_task(task_id: str, owner: str) -> dict[str, Any]:
    with _tasks_lock:
        task = _tasks.get(task_id)
    if task and task.owner == owner:
        return task.snapshot(include_logs=True)
    with database.connect() as conn:
        row = conn.execute("SELECT summary FROM jasna_results WHERE owner=? AND id=?", (owner, task_id)).fetchone()
    if not row:
        raise KeyError("任务不存在")
    try:
        with _log_path(task_id).open(encoding="utf-8", errors="replace") as stream:
            logs = [line.rstrip("\n") for line in deque(stream, maxlen=400)]
    except OSError:
        logs = ["已恢复下载记录，未找到该任务的日志文件。"]
    return {**json.loads(row["summary"]), "logs": logs}


def download_path(task_id: str, owner: str) -> Path | None:
    with _tasks_lock:
        task = _tasks.get(task_id)
    if task:
        if task.owner != owner or task.status != "completed" or not task.output_signature:
            return None
        path, signature = task.output_path, task.output_signature
    else:
        with database.connect() as conn:
            row = conn.execute("SELECT path,signature FROM jasna_results WHERE owner=? AND id=?",
                               (owner, task_id)).fetchone()
        if not row:
            return None
        path, signature = Path(row["path"]), tuple(json.loads(row["signature"]))
    return path if _output_signature(path) == signature else None


def stop_task(task_id: str, owner: str) -> dict[str, Any]:
    with _tasks_lock:
        task = _tasks.get(task_id)
        if task is None or task.owner != owner:
            raise KeyError("任务不存在")
        if task.status == "running" and task.proc is None:
            task.status = "stopped"
            task.append_log("[系统] 已取消启动")
    if task.status == "running" and task.proc is not None and task.proc.poll() is None:
        task.status = "stopped"
        task.append_log("[系统] 收到停止请求，正在终止进程…")
        try:
            os.killpg(os.getpgid(task.proc.pid), signal.SIGTERM)
        except OSError:
            try:
                task.proc.terminate()
            except OSError:
                pass
    return task.snapshot(include_logs=True)


def delete_task(task_id: str, owner: str) -> None:
    with _tasks_lock:
        task = _tasks.get(task_id)
        if task and task.owner != owner:
            raise KeyError("任务不存在")
        if task and (task.status == "running" or (task.proc and task.proc.poll() is None)):
            raise ValueError("运行中的任务请先停止再删除")
        with database.connect() as conn:
            removed = conn.execute("DELETE FROM jasna_results WHERE owner=? AND id=?", (owner, task_id))
            if not task and not removed.rowcount:
                raise KeyError("任务不存在")
        _tasks.pop(task_id, None)
        try:
            _task_order.remove(task_id)
        except ValueError:
            pass
