"""Jasna 修复前后的色彩留档。原片会被自动删除，只保存格式信息和缩小的原始像素色块。

手动对比：python -m server.jasna_color 原片 成片
"""

from __future__ import annotations

import base64
import json
import os
import statistics
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any

GRID = (64, 36)
SAMPLES = 12
COLOR_FIELDS = ("color_range", "color_space", "color_transfer", "color_primaries")
STREAM_FIELDS = ("codec_name", "codec_tag_string", "profile", "level", "width", "height", "pix_fmt", *COLOR_FIELDS,
                 "chroma_location", "field_order", "r_frame_rate", "avg_frame_rate", "bit_rate", "start_time")


def archive_path(log_path: Path) -> Path:
    return log_path.parent / "color" / f"{log_path.stem}.json"


def _ffprobe(args: list[str], data: bytes | None = None) -> dict[str, Any]:
    result = subprocess.run(["ffprobe", "-v", "error", *args, "-of", "json"],
                            input=data, capture_output=True, check=True, timeout=30)
    return json.loads(result.stdout)


def _pick(stream: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {key: stream.get(key, "unknown") for key in fields}


def _bitstream_tags(path: Path, codec: str) -> dict[str, Any] | None:
    """去掉封装后读取码流自身的色彩标签。封装与码流不一致时，不同播放器显示会不同。"""
    if codec not in ("hevc", "h264"):
        return None
    try:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:V:0", "-c", "copy",
                              "-frames:v", "30", "-f", codec, "-"],
                             stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30).stdout
        return _pick(_ffprobe(["-f", codec, "-show_streams", "-i", "pipe:0"], raw)["streams"][0], COLOR_FIELDS)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        return None


def _grid(path: Path, second: float) -> bytes | None:
    """取一帧缩成 64×36 的 YUV 数值。输入输出固定为同一范围，避免 ffmpeg 改动原始数值。"""
    width, height = GRID
    try:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-threads", "2", "-ss", f"{second:.3f}", "-i", str(path), "-map", "0:V:0",
             "-frames:v", "1", "-vf", f"scale={width}:{height}:flags=area:in_range=tv:out_range=tv,format=yuv444p",
             "-f", "rawvideo", "-"],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return raw if len(raw) == width * height * 3 else None


def _means(raw: bytes) -> list[float]:
    size = GRID[0] * GRID[1]
    return [round(sum(raw[i * size:(i + 1) * size]) / size, 2) for i in range(3)]


def _displayed_rgb(yuv: list[float], stream: dict[str, Any]) -> list[float]:
    """按标签估算播放器显示的平均颜色。未标注时按常见做法：高清用 BT.709，标清用 BT.601。"""
    matrix = stream["color_space"]
    if matrix.startswith("bt2020"):
        kr, kb = 0.2627, 0.0593
    elif matrix == "bt709" or (matrix == "unknown" and int(stream["height"]) >= 720):
        kr, kb = 0.2126, 0.0722
    else:
        kr, kb = 0.299, 0.114
    y, u, v = yuv[0], yuv[1] - 128, yuv[2] - 128
    if stream["color_range"] != "pc":
        y, u, v = (y - 16) * 255 / 219, u * 255 / 224, v * 255 / 224
    red, blue = y + 2 * (1 - kr) * v, y + 2 * (1 - kb) * u
    return [round(x, 2) for x in (red, (y - kr * red - kb * blue) / (1 - kr - kb), blue)]


def describe(path: Path) -> dict[str, Any]:
    info = _ffprobe(["-show_streams", "-show_format", str(path)])
    stream = next(s for s in info["streams"]
                  if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic"))
    return {"name": path.name, "size": path.stat().st_size,
            "duration": float(info["format"].get("duration") or 0),
            "format": info["format"].get("format_name"), "format_tags": info["format"].get("tags", {}),
            "stream": _pick(stream, STREAM_FIELDS), "side_data": stream.get("side_data_list", []),
            "bitstream": _bitstream_tags(path, stream["codec_name"])}


def compare(source: Path, output: Path) -> dict[str, Any]:
    before, after = describe(source), describe(output)
    length = min(before["duration"], after["duration"])
    samples = []
    for index in range(SAMPLES):
        second = length * (index + 1) / (SAMPLES + 1)
        grids = [_grid(path, second) for path in (source, output)]
        if None in grids:
            continue
        yuv = [_means(raw) for raw in grids]
        rgb = [_displayed_rgb(mean, side["stream"]) for mean, side in zip(yuv, (before, after))]
        samples.append({"second": round(second, 3), "yuv": yuv, "rgb": rgb,
                        "grid": [base64.b64encode(zlib.compress(raw)).decode() for raw in grids]})
    # 取中位数，个别采样点落在转场附近时不影响结论。
    shift = {name: [round(statistics.median(s[name][1][i] - s[name][0][i] for s in samples), 2) for i in range(3)]
             for name in ("yuv", "rgb")} if samples else None
    changed = {key: [before["stream"][key], after["stream"][key]] for key in COLOR_FIELDS + ("pix_fmt",)
               if before["stream"][key] != after["stream"][key]}
    return {"created": time.time(), "grid_format": "zlib+base64 yuv444p 64x36", "source": before, "output": after,
            "changed_tags": changed, "shift": shift, "samples": samples}


def summary(record: dict[str, Any]) -> str:
    def tags(side: str) -> str:
        stream = record[side]["stream"]
        return "/".join(str(stream[key]) for key in ("codec_name", "pix_fmt", *COLOR_FIELDS))
    text = f"原片 {tags('source')}，成片 {tags('output')}"
    if record["shift"]:
        text += "，像素偏移 YUV {} {} {}".format(*(f"{x:+.2f}" for x in record["shift"]["yuv"]))
        text += "，显示偏移 RGB {} {} {}".format(*(f"{x:+.2f}" for x in record["shift"]["rgb"]))
    return text


def archive(log_path: Path, source: Path, output: Path, **extra: Any) -> str:
    """保存一次修复的对比档案，返回写入任务日志的摘要。"""
    record = {**extra, **compare(source, output)}
    path = archive_path(log_path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "w", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=1)
    return summary(record)


if __name__ == "__main__":
    print(summary(compare(Path(sys.argv[1]), Path(sys.argv[2]))))
