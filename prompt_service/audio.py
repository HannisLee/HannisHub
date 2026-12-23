"""提示词语音输入：原音频落盘、转码归档和外部 ASR，任务状态以 JSON 持久化。"""

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import uuid
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from model_manager.asr_audio import (
    ASR_MAX_CHUNK_SECONDS,
    ASR_MIN_CHUNK_SECONDS,
    build_chunks,
    export_mp3_chunk,
    probe_duration,
    speech_intervals,
    split_chunk,
    split_count_for_size,
)

MAX_AUDIO_BYTES = 512 * 1024 * 1024
MAX_REALTIME_AUDIO_BYTES = 16 * 1024 * 1024
MAX_REALTIME_TEXT_HEADER_BYTES = 256 * 1024
MIME_EXTENSIONS = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a", "audio/wav": "wav", "audio/mpeg": "mp3"}
DEFAULT_ASR = {"api_url": "", "api_key": "", "model": "", "language": "", "archive_dir": "", "timeout_seconds": 300}
# MiMo 要求 Base64 字符串不超过 10 MB；Base64 膨胀约 4/3，7 MB 原始 MP3 有安全余量。
EXTERNAL_ASR_TARGET_CHUNK_BYTES = 7 * 1024 * 1024


def resolve_asr_endpoint(config):
    """兼容基础地址与完整端点，自动识别 MiMo 的音频聊天协议。"""
    parsed = urlsplit(config["api_url"])
    path = parsed.path.rstrip("/")
    mimo = config.get("model", "").lower().startswith("mimo-") or (parsed.hostname or "").endswith(".xiaomimimo.com")
    protocol = "chat_audio" if mimo or path.endswith("/chat/completions") else "openai"
    if path in ("", "/v1"):
        path = "/v1/chat/completions" if protocol == "chat_audio" else "/v1/audio/transcriptions"
    elif mimo and path.endswith("/audio/transcriptions"):
        path = path.removesuffix("/audio/transcriptions") + "/chat/completions"
    return protocol, urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def extract_external_asr_text(payload, protocol: str) -> str:
    """从外部 ASR 的 JSON 返回中提取转写文本。"""
    text = None
    if isinstance(payload, dict):
        if protocol == "chat_audio":
            choices = payload.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                message = choices[0].get("message")
                text = message.get("content") if isinstance(message, dict) else None
        else:
            text = payload.get("text")
    return text.strip() if isinstance(text, str) else ""


class AudioService:
    def __init__(self, app_dir, read_settings, write_settings, settings_lock):
        self.app_dir = Path(app_dir)
        self.read_settings = read_settings
        self.write_settings = write_settings
        self.settings_lock = settings_lock
        self.task = None
        self.wake = asyncio.Event()
        self.upload_lock = asyncio.Lock()
        self.local_asr_provider = None
        self.local_asr_transcriber = None
        self.local_asr_realtime_transcriber = None
        self.router = APIRouter()
        self.router.add_api_route("/asr-settings", self.settings, methods=["GET"])
        self.router.add_api_route("/asr-settings", self.save_settings, methods=["PUT"])
        self.router.add_api_route("/asr/availability", self.availability, methods=["GET"])
        self.router.add_api_route("/asr/realtime", self.realtime_transcribe, methods=["POST"])
        self.router.add_api_route("/recordings", self.list_recordings, methods=["GET"])
        self.router.add_api_route("/recordings/{recording_id}", self.upload, methods=["POST"])
        self.router.add_api_route("/recordings/{recording_id}", self.delete, methods=["DELETE"])
        self.router.add_api_route("/recordings/{recording_id}/retry", self.retry, methods=["POST"])
        self.router.add_api_route("/recordings/{recording_id}/audio", self.audio, methods=["GET"])

    def configure_local_asr(self, provider, transcriber, realtime_transcriber=None):
        """由 Hub 注入模型管理模块的本机 ASR 探测与转写能力。"""
        self.local_asr_provider = provider
        self.local_asr_transcriber = transcriber
        self.local_asr_realtime_transcriber = realtime_transcriber

    def config(self):
        return {**DEFAULT_ASR, **self.read_settings().get("external_asr", {})}

    async def availability(self):
        """语音输入仅需判断本机引擎是否可用。"""
        return {"local_asr": {"available": bool(self.local_asr())}}

    async def settings(self):
        config = self.config()
        protocol, endpoint = resolve_asr_endpoint(config)
        directory = Path(config["archive_dir"] or self.app_dir / "data" / "recordings").expanduser().resolve()
        local = self.local_asr()
        local_asr = {
            "available": bool(local),
            "name": str(local.get("display_name") or "本机 ASR") if local else "",
            "pid": local.get("pid") if local else None,
        }
        return {**config, "ffmpeg_available": bool(shutil.which("ffmpeg")), "protocol": protocol,
                "resolved_api_url": endpoint if config["api_url"] else "", "resolved_archive_dir": str(directory),
                "local_asr": local_asr}

    def local_asr(self):
        """读取唯一运行中的本机 ASR；未运行或独立部署时返回 None。"""
        if not callable(self.local_asr_provider):
            return None
        try:
            item = self.local_asr_provider()
        except HTTPException:
            return None
        if not isinstance(item, dict) or not item.get("port"):
            return None
        return item

    async def save_settings(self, request: Request):
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "请求体必须是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        current = self.config()
        config = {}
        for field in ("api_url", "api_key", "model", "language", "archive_dir"):
            value = payload.get(field, current[field])
            if not isinstance(value, str) or len(value) > 4096 or "\n" in value or "\r" in value:
                raise HTTPException(400, f"{field} 必须是单行字符串，最长 4096 字符")
            config[field] = value.strip()
        parsed = urlsplit(config["api_url"])
        if config["api_url"] and (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment):
            raise HTTPException(400, "API 地址必须是完整的 HTTP 或 HTTPS 转写端点")
        timeout = payload.get("timeout_seconds", self.config()["timeout_seconds"])
        if type(timeout) is not int or not 10 <= timeout <= 3600:
            raise HTTPException(400, "超时必须为 10 至 3600 秒的整数")
        config["timeout_seconds"] = timeout
        with self.settings_lock:
            data = self.read_settings()
            data["external_asr"] = config
            self.write_settings(data)
        # 原归档目录保存在每条记录中，修改目录不会影响历史音频。
        for item in self.records():
            if item["status"] == "waiting_config":
                self.update(item["id"], status="queued", error="")
        await self.start()
        self.wake.set()
        return await self.settings()

    def records(self):
        return list(self.read_settings().get("recordings", []))

    def find(self, recording_id):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", recording_id):
            raise HTTPException(400, "录音 ID 格式无效")
        item = next((item for item in self.records() if item["id"] == recording_id), None)
        if item is None:
            raise HTTPException(404, "录音不存在")
        return item

    def update(self, recording_id, **changes):
        with self.settings_lock:
            data = self.read_settings()
            for item in data.get("recordings", []):
                if item["id"] == recording_id:
                    item.update(changes)
                    self.write_settings(data)
                    return dict(item)
        raise HTTPException(404, "录音不存在")

    async def realtime_transcribe(self, request: Request):
        """低延迟实时语音转写：直接转写短 WAV 音频片段，不经过磁盘归档与长音频切片。"""
        mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if mime and mime not in ("audio/wav", "audio/x-wav", "application/octet-stream"):
            raise HTTPException(415, "实时语音转写仅支持 audio/wav 格式")
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_REALTIME_AUDIO_BYTES:
                raise HTTPException(413, "实时语音片段最大为 16 MB")
            chunks.append(chunk)
        audio_bytes = b"".join(chunks)
        if len(audio_bytes) <= 44:
            return {"text": "", "engine": ""}
        # 16 kHz 16-bit 单声道 PCM 约 32000 B/s
        duration = max(1.0, (len(audio_bytes) - 44) / 32000.0)

        local = self.local_asr()
        if local and callable(self.local_asr_realtime_transcriber):
            try:
                text = await asyncio.to_thread(
                    self.local_asr_realtime_transcriber, local, audio_bytes, duration,
                )
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                raise HTTPException(502, f"本机实时 ASR 转写失败：{detail}") from exc
            return {"text": str(text or "").strip(), "engine": "local"}

        config = self.config()
        if not config["api_url"]:
            raise HTTPException(503, "未检测到本机 ASR 且未配置外部 ASR")
        try:
            text = await self._transcribe_realtime_external(audio_bytes, config)
        except HTTPException:
            raise
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise HTTPException(502, "外部 ASR 网络异常、超时或响应格式无效") from exc
        except Exception as exc:
            detail = str(exc).strip() or exc.__class__.__name__
            raise HTTPException(502, f"外部实时 ASR 转写失败：{detail}") from exc
        return {"text": text, "engine": "external"}

    async def _transcribe_realtime_external(self, wav_bytes: bytes, config: dict) -> str:
        """调用外部 ASR 转写单个短 WAV 片段。"""
        protocol, endpoint = resolve_asr_endpoint(config)
        headers = {"Authorization": f"Bearer {config['api_key']}"} if config["api_key"] else {}
        # 整段重转写的音频较长，超时不低于音频时长
        timeout = max(min(60, max(10, int(config.get("timeout_seconds") or 60))), len(wav_bytes) / 32000)
        async with httpx.AsyncClient(timeout=timeout) as client:
            if protocol == "chat_audio":
                audio_mime = "audio/wav"
                encoded_bytes = wav_bytes
                if shutil.which("ffmpeg"):
                    process = await asyncio.create_subprocess_exec(
                        "ffmpeg", "-nostdin", "-v", "error", "-f", "wav", "-i", "pipe:0",
                        "-vn", "-ac", "1", "-ar", "16000", "-codec:a", "libmp3lame", "-b:a", "64k",
                        "-f", "mp3", "pipe:1",
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stdout, _ = await asyncio.wait_for(process.communicate(wav_bytes), timeout=30)
                    if process.returncode == 0 and stdout:
                        audio_mime = "audio/mpeg"
                        encoded_bytes = stdout
                audio_data = f"data:{audio_mime};base64," + base64.b64encode(encoded_bytes).decode("ascii")
                payload = {
                    "model": config["model"] or "mimo-v2.5-asr",
                    "messages": [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": audio_data}}]}],
                    "asr_options": {"language": config["language"] or "auto"},
                    "stream": False,
                }
                response = await client.post(endpoint, headers=headers, json=payload)
            else:
                fields = {"response_format": "json"}
                if config["model"]:
                    fields["model"] = config["model"]
                if config["language"]:
                    fields["language"] = config["language"]
                response = await client.post(
                    endpoint,
                    headers=headers,
                    data=fields,
                    files={"file": ("chunk.wav", wav_bytes, "audio/wav")},
                )
        if not response.is_success:
            raise RuntimeError(f"外部 ASR 返回 HTTP {response.status_code}")
        return extract_external_asr_text(response.json(), protocol)

    def public(self, item):
        return {key: value for key, value in item.items() if key not in ("raw_path", "converted_path", "sha256", "realtime_text", "realtime_engine")}

    async def list_recordings(self):
        return {"recordings": [self.public(item) for item in reversed(self.records())],
                "deleted_recordings": self.read_settings().get("deleted_recordings", [])}

    async def upload(self, recording_id: str, request: Request):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", recording_id):
            raise HTTPException(400, "录音 ID 格式无效")
        mime = request.headers.get("content-type", "").split(";")[0].strip()
        if mime not in MIME_EXTENSIONS:
            raise HTTPException(415, "不支持的录音格式")
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError as exc:
            raise HTTPException(400, "Content-Length 无效") from exc
        if length < 0 or length > MAX_AUDIO_BYTES:
            raise HTTPException(413, "录音最大为 512 MB")
        realtime_text = ""
        realtime_engine = ""
        raw_realtime_header = request.headers.get("x-realtime-text", "").strip()
        if raw_realtime_header:
            if len(raw_realtime_header) > MAX_REALTIME_TEXT_HEADER_BYTES:
                raise HTTPException(400, "实时转写文本头过长")
            try:
                realtime_text = base64.b64decode(raw_realtime_header, validate=True).decode("utf-8").strip()
            except Exception as exc:
                raise HTTPException(400, "X-Realtime-Text 必须是有效的 UTF-8 Base64") from exc
            engine_header = request.headers.get("x-realtime-engine", "").strip()
            if engine_header in ("local", "external"):
                realtime_engine = engine_header
        # 串行写入和不可变 ID 避免重试、多标签页同时上传覆盖原音频。
        async with self.upload_lock:
            if recording_id in self.read_settings().get("deleted_recordings", []):
                raise HTTPException(410, "录音已删除，不能重新上传")
            existing = next((item for item in self.records() if item["id"] == recording_id), None)
            directory = Path(self.config()["archive_dir"] or self.app_dir / "data" / "recordings").expanduser().resolve()
            directory.mkdir(parents=True, exist_ok=True)
            temp = directory / f".{recording_id}.{uuid.uuid4().hex}.part"
            digest = hashlib.sha256()
            size = 0
            try:
                with temp.open("xb") as output:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > MAX_AUDIO_BYTES:
                            raise HTTPException(413, "录音最大为 512 MB")
                        digest.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if not size or (length and size != length):
                    raise HTTPException(400, "音频为空或上传不完整")
                if existing:
                    if digest.hexdigest() != existing["sha256"]:
                        raise HTTPException(409, "相同 ID 已保存不同音频，请保留本地副本")
                    return self.public(existing)
                raw_path = directory / f"{recording_id}.{MIME_EXTENSIONS[mime]}"
                os.replace(temp, raw_path)
                item = {
                    "id": recording_id, "created_at": datetime.now(timezone.utc).isoformat(),
                    "size": size, "mime_type": mime, "sha256": digest.hexdigest(),
                    "raw_path": str(raw_path), "converted_path": "", "status": "queued",
                    "text": "", "error": "", "archive_dir": str(directory), "engine": "",
                    "progress": 0, "progress_detail": "",
                    "realtime_text": realtime_text, "realtime_engine": realtime_engine,
                }
                with self.settings_lock:
                    data = self.read_settings()
                    data.setdefault("recordings", []).append(item)
                    self.write_settings(data)
            finally:
                temp.unlink(missing_ok=True)
        await self.start()
        self.wake.set()
        return self.public(item)

    async def delete(self, recording_id: str):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", recording_id):
            raise HTTPException(400, "录音 ID 格式无效")
        # 等待上传落盘后再删除；处理中的任务由用户在完成后删除，避免后台重建文件。
        async with self.upload_lock:
            with self.settings_lock:
                data = self.read_settings()
                item = next((item for item in data.get("recordings", []) if item["id"] == recording_id), None)
                if item and item["status"] == "processing":
                    raise HTTPException(409, "录音正在处理，请完成后再删除")
                if item:
                    raw = Path(item["raw_path"])
                    paths = {raw, raw.with_name(f"{recording_id}.archive.mp3"), raw.with_name(f"{recording_id}.txt")}
                    if item.get("converted_path"):
                        paths.add(Path(item["converted_path"]))
                    for path in paths:
                        path.unlink(missing_ok=True)
                data["recordings"] = [item for item in data.get("recordings", []) if item["id"] != recording_id]
                # 保留删除标记，阻止断网重试或另一个标签页把已删除的录音重新上传。
                deleted = data.setdefault("deleted_recordings", [])
                if recording_id not in deleted:
                    deleted.append(recording_id)
                self.write_settings(data)
        return {"ok": True}

    async def retry(self, recording_id: str):
        item = self.find(recording_id)
        if item["status"] not in ("queued", "processing", "done"):
            item = self.update(recording_id, status="queued", error="")
        await self.start()
        self.wake.set()
        return self.public(item)

    async def audio(self, recording_id: str, converted: bool = False):
        item = self.find(recording_id)
        path = Path(item["converted_path"] if converted else item["raw_path"])
        if not path.is_file():
            raise HTTPException(404, "音频文件不存在")
        return FileResponse(path, filename=path.name, media_type="audio/mpeg" if converted else item["mime_type"])

    async def start(self):
        if self.task is None or self.task.done():
            for item in self.records():
                if item["status"] == "processing":
                    self.update(item["id"], status="queued", error="")
            self.task = asyncio.create_task(self.worker())
            self.wake.set()

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None

    async def transcode(self, source: Path, target: Path):
        if not shutil.which("ffmpeg"):
            raise RuntimeError("服务器未安装 ffmpeg，原音频已归档；安装后可重试")
        temp = target.with_suffix(".tmp.mp3")
        spawning = asyncio.create_task(asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(source),
            "-vn", "-ac", "1", "-ar", "16000", "-codec:a", "libmp3lame", "-b:a", "64k", str(temp),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        ))
        try:
            process = await asyncio.shield(spawning)
        except asyncio.CancelledError:
            # 创建子进程期间重启服务也必须回收 ffmpeg，避免遗留后台进程。
            process = await spawning
            if process.returncode is None:
                process.kill()
                await process.wait()
            temp.unlink(missing_ok=True)
            raise
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
            if process.returncode or not temp.is_file() or not temp.stat().st_size:
                raise RuntimeError("转码失败，原音频已保留：" + stderr.decode(errors="replace")[-500:])
            os.replace(temp, target)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            temp.unlink(missing_ok=True)

    async def transcribe_local(self, service, source, recording_id):
        """复用模型管理的 FFmpeg 静音检测、切片和 FLAC 转码流程。"""
        if not callable(self.local_asr_transcriber):
            raise RuntimeError("Hub 未注入本机 ASR 转写能力")
        work_dir = source.parent / f".{source.stem}.asr-work"
        shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        last_detail = ""
        last_report_at = 0.0

        def report(_status, progress, detail):
            nonlocal last_detail, last_report_at
            now = time.monotonic()
            if detail == last_detail or now - last_report_at < 0.8:
                return
            last_detail, last_report_at = detail, now
            try:
                self.update(recording_id, progress=max(0, min(100, int(progress))), progress_detail=str(detail)[:300])
            except HTTPException:
                # 服务重启或记录被清理时，后台线程允许静默结束进度写入。
                pass

        try:
            result = await asyncio.to_thread(self.local_asr_transcriber, service, source, work_dir, report)
        except Exception as exc:
            detail = str(exc).strip() or exc.__class__.__name__
            raise RuntimeError(f"本机 ASR 转写失败：{detail}") from exc
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
        if not isinstance(result, dict) or not isinstance(result.get("text"), str) or not result["text"].strip():
            raise RuntimeError("本机 ASR 未返回有效的转写文本")
        return result

    async def transcribe_external(self, source: Path, recording_id: str, config: dict):
        """复用静音检测和切片流程，逐段调用外部 ASR 后合并文本。"""
        work_dir = source.parent / f".{source.stem}.external-asr-work"
        shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.update(recording_id, progress=1, progress_detail="外部 ASR 正在读取音频信息")
            total_duration = await asyncio.to_thread(probe_duration, source)
            self.update(recording_id, progress=2, progress_detail="外部 ASR 正在分析音频和静音位置")

            last_report_at = 0.0

            def report_analysis(value: float):
                nonlocal last_report_at
                now = time.monotonic()
                if value < 1.0 and now - last_report_at < 0.8:
                    return
                last_report_at = now
                self.update(
                    recording_id,
                    progress=max(2, min(8, round(value * 8))),
                    progress_detail="外部 ASR 正在分析音频和静音位置",
                )

            intervals = await asyncio.to_thread(speech_intervals, source, total_duration, report_analysis)
            chunks = build_chunks(intervals, total_duration, ASR_MAX_CHUNK_SECONDS)
            if not chunks:
                raise RuntimeError("外部 ASR 未检测到可转写内容")
            self.update(
                recording_id,
                progress=8,
                progress_detail=f"外部 ASR 分析完成，已规划 {len(chunks)} 个转写片段",
            )

            fields = {"response_format": "json"}
            if config["model"]:
                fields["model"] = config["model"]
            if config["language"]:
                fields["language"] = config["language"]
            headers = {"Authorization": f"Bearer {config['api_key']}"} if config["api_key"] else {}
            protocol, endpoint = resolve_asr_endpoint(config)
            pending_chunks = list(chunks)
            completed_chunks = 0
            chunk_serial = 0
            chunk_position = 0
            texts: list[str] = []
            async with httpx.AsyncClient(timeout=config["timeout_seconds"]) as client:
                while chunk_position < len(pending_chunks):
                    start, end = pending_chunks[chunk_position]
                    duration = end - start
                    chunk_serial += 1
                    chunk_path = work_dir / f"chunk-{chunk_serial:03d}.mp3"
                    total_chunks = len(pending_chunks)
                    current_progress = max(8, round(8 + completed_chunks / total_chunks * 92))
                    self.update(
                        recording_id,
                        progress=current_progress,
                        progress_detail=f"外部 ASR 正在转码第 {chunk_position + 1}/{total_chunks} 个片段",
                    )
                    file_size = await asyncio.to_thread(export_mp3_chunk, source, chunk_path, start, end)

                    # MP3 使用固定 64 kbps 重编码；若第三方限制比预期更严格，则按实际
                    # 文件大小继续切分，仍保留本机流程的最短 15 秒保护。
                    if file_size > EXTERNAL_ASR_TARGET_CHUNK_BYTES:
                        split_count = split_count_for_size(
                            duration, file_size, EXTERNAL_ASR_TARGET_CHUNK_BYTES, ASR_MIN_CHUNK_SECONDS,
                        )
                        if split_count < 2:
                            raise RuntimeError(
                                f"第 {completed_chunks + 1} 段外部 ASR MP3 大小为 "
                                f"{file_size / 1024 / 1024:.1f} MB，无法在保证至少 "
                                f"{ASR_MIN_CHUNK_SECONDS} 秒长度的前提下继续切分"
                            )
                        pending_chunks[chunk_position:chunk_position + 1] = split_chunk(start, end, split_count)
                        self.update(recording_id, progress=current_progress, progress_detail="外部 ASR 片段较大，正在重新切分")
                        chunk_path.unlink(missing_ok=True)
                        continue

                    self.update(
                        recording_id,
                        progress=current_progress,
                        progress_detail=f"外部 ASR 正在转写第 {chunk_position + 1}/{total_chunks} 个片段",
                    )
                    if protocol == "chat_audio":
                        audio_data = "data:audio/mpeg;base64," + base64.b64encode(chunk_path.read_bytes()).decode("ascii")
                        payload = {
                            "model": config["model"] or "mimo-v2.5-asr",
                            "messages": [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": audio_data}}]}],
                            "asr_options": {"language": config["language"] or "auto"},
                            "stream": False,
                        }
                        response = await client.post(endpoint, headers=headers, json=payload)
                    else:
                        with chunk_path.open("rb") as audio:
                            response = await client.post(
                                endpoint,
                                headers=headers,
                                data=fields,
                                files={"file": (chunk_path.name, audio, "audio/mpeg")},
                            )
                    if not response.is_success:
                        # 避免第三方错误页回显请求密钥，仅保存状态码。
                        raise RuntimeError(
                            f"外部 ASR 第 {completed_chunks + 1} 段返回 HTTP {response.status_code}，"
                            "请检查地址、Key、模型和服务音频限制"
                        )
                    result = response.json()
                    text = extract_external_asr_text(result, protocol)
                    if text:
                        texts.append(text)
                    completed_chunks += 1
                    chunk_position += 1
                    self.update(
                        recording_id,
                        progress=max(8, round(8 + completed_chunks / len(pending_chunks) * 92)),
                        progress_detail=f"外部 ASR 已完成 {completed_chunks}/{len(pending_chunks)} 个片段",
                    )
                    chunk_path.unlink(missing_ok=True)

            transcript = "\n\n".join(texts).strip()
            if not transcript:
                raise RuntimeError("外部 ASR 未返回有效的转写文本")
            return {"text": transcript, "chunks": completed_chunks}
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    async def process(self, item):
        recording_id = item["id"]
        self.update(recording_id, status="processing", error="", progress=0, progress_detail="")
        try:
            raw = Path(item["raw_path"])
            target = raw.with_name(f"{recording_id}.archive.mp3")
            if not target.is_file():
                await self.transcode(raw, target)
            self.update(recording_id, converted_path=str(target))
            realtime_text = str(item.get("realtime_text") or "").strip()
            if realtime_text:
                # 实时语音输入已定稿：保留原音频与 MP3 归档，不再重复调用离线 ASR。
                raw.with_name(f"{recording_id}.txt").write_text(realtime_text, encoding="utf-8")
                engine = item.get("realtime_engine") if item.get("realtime_engine") in ("local", "external") else ""
                self.update(
                    recording_id,
                    status="done",
                    text=realtime_text,
                    error="",
                    engine=engine,
                    progress=100,
                    progress_detail="实时语音转写完成",
                )
                return
            local = self.local_asr()
            if local:
                # 本机服务优先；长录音会在本机流程中按静音切成 FLAC 片段逐段提交。
                self.update(recording_id, engine="local", progress_detail="本机 ASR 正在分析并切片转写")
                result = await self.transcribe_local(local, target, recording_id)
                text = result["text"].strip()
                raw.with_name(f"{recording_id}.txt").write_text(text, encoding="utf-8")
                chunks = result.get("chunks")
                detail = f"本机 ASR 完成，共转写 {chunks} 个片段" if isinstance(chunks, int) else "本机 ASR 转写完成"
                self.update(recording_id, status="done", text=text, error="", progress=100, progress_detail=detail)
                return
            self.update(recording_id, engine="external", progress_detail="正在调用外部 ASR")
            config = self.config()
            if not config["api_url"]:
                self.update(recording_id, status="waiting_config", error="原音频与转码音频已归档，未检测到本机 ASR，请配置外部 ASR", engine="")
                return
            result = await self.transcribe_external(target, recording_id, config)
            text = result["text"].strip()
            chunks = result.get("chunks")
            detail = f"外部 ASR 完成，共转写 {chunks} 个片段" if isinstance(chunks, int) else "外部 ASR 转写完成"
            text_path = raw.with_name(f"{recording_id}.txt")
            text_path.write_text(text, encoding="utf-8")
            self.update(recording_id, status="done", text=text, error="", progress=100, progress_detail=detail)
        except asyncio.CancelledError:
            self.update(recording_id, status="queued", error="服务重启后继续处理")
            raise
        except (httpx.HTTPError, json.JSONDecodeError):
            self.update(recording_id, status="failed", error="外部 ASR 网络异常、超时或响应不是 JSON；原音频和转码归档均保留，可重试")
        except Exception as exc:
            self.update(recording_id, status="failed", error=str(exc)[:600])

    async def worker(self):
        while True:
            await self.wake.wait()
            self.wake.clear()
            for item in self.records():
                # 上一条任务等待期间，后续排队记录可能已被删除。
                current = next((current for current in self.records() if current["id"] == item["id"]), None)
                if current and current["status"] == "queued":
                    await self.process(current)
