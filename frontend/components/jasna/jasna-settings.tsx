import { JasnaPath } from "./jasna-path";
import { useState } from "react";
import {
  CODEC_OPTIONS,
  DEINTERLACE_OPTIONS,
  DENOISE_OPTIONS,
  DLSS5_PRESET_OPTIONS,
  DLSS5_STYLE_OPTIONS,
  FRAME_GEN_OPTIONS,
  LOG_LEVEL_OPTIONS,
  LTX_VAE_OPTIONS,
  POST_EXPORT_OPTIONS,
  RESTORATION_MODEL_OPTIONS,
  RETARGET_FPS_OPTIONS,
  RTX_QUALITY_OPTIONS,
  RTX_STRENGTH_OPTIONS,
  UPSCALE_OPTIONS,
  VIDEO_ENCODER_OPTIONS,
  VR_MODE_OPTIONS,
  type JasnaConfig,
} from "./jasna-config";

import type { ReactNode } from "react";

const tabs = ["模型", "检测", "放大", "输出", "图片"];
const levels = ["简洁", "高级", "专家"];
type Key = keyof JasnaConfig;

export function JasnaSettings({
  config: c,
  change,
  detectors,
  start,
  canStart,
}: {
  config: JasnaConfig;
  change: <K extends Key>(key: K, value: JasnaConfig[K]) => void;
  detectors: string[];
  start: () => void;
  canStart: boolean;
}) {
  const [level, setLevel] = useState(2);
  const [tab, setTab] = useState(0);
  const expert = level === 2;
  const supportsVbr = c.codec === "hevc" && c.video_encoder === "gpu";
  const ltx = c.restoration_model_name.startsWith("ltx");
  const basic = c.restoration_model_name === "basicvsrpp";

  function row(key: Key, label: string, control: ReactNode, style = "", help = "") {
    const flag = key === "adaptive_vbr" ? "单个视频启动时按源视频短边确定上限，替代自定义编码参数" : "--" + key.replaceAll("_", "-");
    return (
      <div className={`js-row ${style}`}>
        <span>
          {label} <small title={help || flag}>ⓘ</small>
        </span>
        {control}
      </div>
    );
  }
  function field(key: Key, label: string, wide = true, placeholder = "") {
    if (key === "lut" || key === "working_directory")
      return row(
        key,
        label,
        <JasnaPath
          label={label}
          placeholder={placeholder}
          extension={key === "lut" ? ".cube" : undefined}
          value={c[key]}
          onChange={(v) => change(key, v)}
        />,
        "wide",
      );
    const numeric = typeof c[key] === "number";
    return row(
      key,
      label,
      <input
        aria-label={label}
        type={numeric ? "number" : "text"}
        placeholder={placeholder}
        value={String(c[key])}
        onChange={(e) => change(key, numeric ? Number(e.target.value) : e.target.value)}
      />,
      wide ? "wide" : "",
    );
  }
  function select(key: Key, label: string, options: { value: string; label: string }[]) {
    const short: Record<string, string> = {
      auto: "自动",
      none: "关闭",
      gpu: "GPU",
      cpu: "CPU",
      hevc: "HEVC (H.265)",
      ltx: "v2　标准画质 · 推荐",
      "ltx-4step": "v2　高画质 · 约慢 1.5 倍",
      "ltx-basic": "v1　基础画质 · 速度较快",
      "ltx-v1": "v1　标准画质",
      "ltx-4step-v1": "v1　高画质",
      "ltx-8step": "v1　高阶画质 · 约慢 2.5 倍",
      "ltx-undistilled": "v1　顶级画质 · 约慢 5 倍",
    };
    return row(
      key,
      label,
      <select
        title={options.find((o) => o.value === c[key])?.label}
        aria-label={label}
        value={String(c[key])}
        onChange={(e) => change(key, typeof c[key] === "number" ? Number(e.target.value) : e.target.value)}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.value === c[key] ? short[o.value] || o.label.split("（")[0] : o.label}
          </option>
        ))}
      </select>,
    );
  }
  function toggle(key: Key, label: string, style = "") {
    return row(
      key,
      label,
      <input
        aria-label={label}
        type="checkbox"
        role="switch"
        checked={Boolean(c[key])}
        onChange={(e) => change(key, e.target.checked)}
      />,
      style,
    );
  }
  function range(key: Key, label: string, min: number, max: number, step = 1, fallback = 0) {
    const value = Number(c[key] === "" ? fallback : c[key]);
    return row(
      key,
      label,
      <div className="js-range">
        <input
          type="range"
          aria-label={label}
          min={min}
          max={Math.max(max, value)}
          step={step}
          value={value}
          onChange={(e) => change(key, typeof c[key] === "string" ? e.target.value : Number(e.target.value))}
        />
        <output>{value.toFixed(step < 1 ? 2 : 0)}</output>
      </div>,
    );
  }
  function segments(items: string[], current: number, choose: (v: number) => void) {
    return (
      <div className="js-segments">
        {items.map((item, i) => (
          <button key={item} aria-pressed={current === i} onClick={() => choose(i)}>
            {item}
          </button>
        ))}
      </div>
    );
  }
  function unavailable(label: string) {
    return (
      <div className="js-row" title="当前 Jasna CLI 未提供此选项">
        <span>
          {label} <small>ⓘ</small>
        </span>
        <select disabled aria-label={label}>
          <option>由 CLI 处理</option>
        </select>
      </div>
    );
  }
  const cq =
    (c.video_encoder === "cpu" ? { hevc: 22, h264: 20, av1: 30 } : { hevc: 28, h264: 25, av1: 35 })[c.codec] ?? 28;
  return (
    <>
      <div className="js-level">
        {segments(levels, level, setLevel)} <small title="切换参数显示范围，已设置的值会保留">ⓘ</small>
      </div>
      {segments(tabs, tab, setTab)}
      <div className="js-fields">
        {tab === 0 && (
          <>
            <div className="js-models">
              {[
                ["basicvsrpp", "BasicVSR++", "速度快", basic],
                ["ltx", "LTX", "画质最好，速度慢", ltx],
                ["none", "无", "只改善整个视频", !basic && !ltx],
              ].map(([value, name, description, active]) => (
                <label key={String(value)}>
                  <input
                    type="radio"
                    name="model"
                    checked={!!active}
                    onChange={() => {
                      change("restoration_model_name", String(value));
                      if (value === "none" || (value === "ltx" && c.secondary_restoration !== "rtx-super-res"))
                        change("secondary_restoration", "none");
                    }}
                  />
                  <strong>{name}</strong>
                  <span>{description}</span>
                </label>
              ))}
            </div>
            {ltx && (
              <div className="js-group">
                {expert && (
                  <div className="js-row" title="当前 CLI 未提供此选项">
                    只修复有马赛克的场景 <input type="checkbox" role="switch" disabled />
                  </div>
                )}
                {select(
                  "restoration_model_name",
                  "模型",
                  RESTORATION_MODEL_OPTIONS.filter((o) => o.value.startsWith("ltx")),
                )}
                {toggle("ltx_fast", "快速模式")}
                {level > 0 && (
                  <>
                    {row(
                      "ltx_seed",
                      "种子",
                      <div className="js-line">
                        <input
                          type="number"
                          aria-label="种子"
                          value={c.ltx_seed}
                          onChange={(e) => change("ltx_seed", Number(e.target.value))}
                        />
                        <button
                          title="随机种子"
                          onClick={() => change("ltx_seed", Math.floor(Math.random() * 2147483647))}
                        >
                          ↻
                        </button>
                      </div>,
                    )}
                    {toggle("ltx_large_canvas", "大马赛克更清晰")}
                    {row(
                      "ltx_auto_split",
                      "仅大马赛克用 LTX",
                      <div className="js-range">
                        <input
                          aria-label="仅大马赛克用 LTX"
                          type="checkbox"
                          role="switch"
                          checked={c.ltx_auto_split > 0}
                          onChange={(e) => change("ltx_auto_split", e.target.checked ? 9 : 0)}
                        />
                        <input
                          aria-label="分流阈值"
                          type="range"
                          min="1"
                          max="100"
                          value={c.ltx_auto_split || 9}
                          disabled={!c.ltx_auto_split}
                          onChange={(e) => change("ltx_auto_split", Number(e.target.value))}
                        />
                        <output>{c.ltx_auto_split}%</output>
                      </div>,
                      "",
                      "小于画面高度指定比例的马赛克交给 BasicVSR++",
                    )}
                    {range("ltx_overlap", "LTX 重叠（帧）", 17, 49, 8)}
                  </>
                )}
                {expert && (
                  <>
                    {select("ltx_vae_encoder", "LTX 编码器", LTX_VAE_OPTIONS)}
                    {select("ltx_vae_decoder", "LTX 解码器", LTX_VAE_OPTIONS)}
                    {toggle("ltx_trial", "试用模式（速度测试）")}
                  </>
                )}
              </div>
            )}
            {basic && (
              <div className="js-group">
                {select("denoise", "降噪", DENOISE_OPTIONS)}
                {level > 0 && (
                  <>
                    {toggle("compile_basicvsrpp", "编译加速")}
                    {field("max_clip_size", "最大片段长度", false)}
                    {field("temporal_overlap", "时间重叠", false)}
                  </>
                )}
              </div>
            )}
            {level > 0 && (
              <>
                {select("deinterlace", "去隔行", DEINTERLACE_OPTIONS)}
                {expert && unavailable("视频解码器")}
                {toggle("fp16", "FP16 模式", "js-group")}
              </>
            )}
            {expert && (
              <details>
                <summary>模型路径、硬件与串流</summary>
                {field("restoration_model_path", "修复模型路径")}
                {field("device", "指定 GPU 设备", false, "自动")}
                {field("batch_size", "批处理大小", false, "自动")}
                {select("log_level", "日志级别", LOG_LEVEL_OPTIONS)}
                {toggle("no_progress", "隐藏进度条")}
                {toggle("stream", "HLS 实时串流")}
                {c.stream && (
                  <>
                    {field("stream_host", "监听地址")}
                    {field("stream_port", "端口", false)}
                    {field("stream_segment_duration", "分片秒数", false)}
                    {toggle("no_browser", "不打开浏览器")}
                  </>
                )}
              </details>
            )}
          </>
        )}
        {tab === 1 && (
          <>
            {select(
              "detection_model",
              "检测模型",
              detectors.map((value) => ({ value, label: value })),
            )}
            {range("detection_score_threshold", "检测阈值", 0, 1, 0.01, 0.35)}
            {select("vr_mode", "VR180 模式", VR_MODE_OPTIONS)}
            {level > 0 && (
              <>
                {range("max_detection_gap", "最大检测间隙", 0, 10)}
                {range("min_detection_duration", "最短检测持续帧数", 0, 10)}
                {toggle("scene_detection", "镜头切换检测", "js-group")}
              </>
            )}
            {expert && (
              <details>
                <summary>自定义检测与扫描</summary>
                {field("detection_model_path", "检测模型路径")}
                {field("scan_output", "扫描输出路径")}
                {field("scan_interval", "扫描间隔（秒）", false)}
              </details>
            )}
          </>
        )}
        {tab === 2 && (
          <>
            <h4>整个视频</h4>
            {select("upscale", "放大视频", UPSCALE_OPTIONS)}
            {c.upscale !== "none" && (
              <>
                {field("upscale_height", "目标高度", false)}
                {range("upscale_strength", "放大强度", 0, 1, 0.01)}
                {c.upscale === "rtx-super-res" && (
                  <>
                    {select("upscale_rtx_quality", "质量", RTX_QUALITY_OPTIONS)}
                    {select("upscale_rtx_denoise", "降噪", RTX_STRENGTH_OPTIONS)}
                    {select("upscale_rtx_deblur", "去模糊", RTX_STRENGTH_OPTIONS)}
                  </>
                )}
                {c.upscale === "dlss5" && (
                  <>
                    {select("upscale_dlss5_preset", "预设", DLSS5_PRESET_OPTIONS)}
                    {select("upscale_dlss5_style", "风格", DLSS5_STYLE_OPTIONS)}
                    {range("upscale_dlss5_intensity", "强度", 0, 2, 0.01)}
                  </>
                )}
              </>
            )}
            <h4>修复区域</h4>
            <div className="js-radios">
              {[
                ["none", "无"],
                ["unet-4x", "UNet 4x（高质量，快速）"],
                ["tvai", "Topaz TVAI（高质量，慢）"],
                ["rtx-super-res", "RTX Super Res（质量尚可，非常快）"],
              ].map(([value, label]) => (
                <label key={value}>
                  <input
                    type="radio"
                    name="secondary"
                    disabled={value !== "none" && !basic && !(ltx && value === "rtx-super-res")}
                    checked={c.secondary_restoration === value}
                    onChange={() => change("secondary_restoration", value)}
                  />
                  {label}
                </label>
              ))}
            </div>
            {ltx && <p>使用 LTX 时只能选 RTX Super Res。改用 BasicVSR++ 即可选择其他选项。</p>}
            {c.secondary_restoration === "rtx-super-res" && (
              <>
                {basic && range("rtx_scale", "放大倍率", 2, 4, 2)}
                {select("rtx_quality", "质量", RTX_QUALITY_OPTIONS)}
                {select("rtx_denoise", "降噪", RTX_STRENGTH_OPTIONS)}
                {select("rtx_deblur", "去模糊", RTX_STRENGTH_OPTIONS)}
              </>
            )}
            {c.secondary_restoration === "tvai" && (
              <>
                {field("tvai_ffmpeg_path", "TVAI FFmpeg 路径")}
                {field("tvai_model", "模型", false)}
                {select(
                  "tvai_scale",
                  "放大倍率",
                  ["1", "2", "4"].map((value) => ({ value, label: value + "×" })),
                )}
                {field("tvai_args", "自定义参数")}
                {range("tvai_workers", "并发数", 1, 16)}
                {toggle("tvai_denoise", "降噪")}
              </>
            )}
          </>
        )}
        {tab === 3 && (
          <>
            {expert && unavailable("文件冲突")}
            {select("codec", "编解码器", CODEC_OPTIONS)}
            {range("cq", "质量 (CQ)", 0, 63, 1, cq)}
            {supportsVbr && toggle("adaptive_vbr", "自适应码率上限 (VBR)")}
            {supportsVbr && c.adaptive_vbr && (
              <small>按源视频短边选择 HEVC 上限，音频拷贝。≤720p 为 1.5 Mbps，≤1080p 为 3.5 Mbps，更高为 8.5 Mbps。</small>
            )}
            {level > 0 && (
              <>
                {field("output_pattern", "预设文件名模板")}
                {select("video_encoder", "视频编码器", VIDEO_ENCODER_OPTIONS)}
                {expert && unavailable("过时的进度")}
                {range("sharpen", "锐化", 0, 1, 0.01)}
                {select("retarget_high_fps", "将 60 FPS 降至 30 FPS", RETARGET_FPS_OPTIONS)}
                {select("frame_generation", "补帧", FRAME_GEN_OPTIONS)}
                {toggle("fmp4", "处理过程中即可播放（fMP4）")}
                {field("lut", "色彩 LUT (.cube)", true, "服务器路径")}
              </>
            )}
            {expert && (
              <>
                {toggle("split_encode", "分割编码")}
                {!(supportsVbr && c.adaptive_vbr) && field("encoder_settings", "自定义参数")}
                {field("working_directory", "工作目录")}
                {select("post_export_action", "队列完成后", POST_EXPORT_OPTIONS)}
                {c.post_export_action === "command" && field("post_export_command", "队列完成后的命令")}
                {field("post_export_video_command", "每个视频完成后的命令")}
                {field("segments", "处理片段")}
              </>
            )}
          </>
        )}
        {tab === 4 && (
          <>
            <p>静态图片会自动使用 Jasna 找到马赛克，并用 SD 1.5 模型重绘。视频会忽略这些设置。</p>
            <div className="js-row">
              模型 <span>SD 1.5 · {c.image_restoration_model_name}</span>
            </div>
            <button
              className="js-primary"
              onClick={start}
              disabled={!canStart}
              title="使用当前参数处理队列中的图片"
            >
              处理图片
            </button>
            {range("sd15_steps", "步数", 1, 200)}
            {range("sd15_strength", "强度", 0.05, 0.7, 0.01)}
            {range("sd15_variants", "变体数量", 1, 32)}
            {level > 0 && (
              <div className="js-pair">
                {field("sd15_seed", "种子", false)}
                {toggle("sd15_freeu", "FreeU")}
              </div>
            )}
          </>
        )}
      </div>
    </>
  );
}
