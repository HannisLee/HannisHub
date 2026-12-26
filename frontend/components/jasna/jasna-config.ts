/** Jasna CLI 参数类型、默认值与枚举选项（与 `jasna --help` 对齐） */

export interface JasnaConfig {
  // 输入输出
  input: string;
  output: string;
  output_pattern: string;
  working_directory: string;
  segments: string;
  fmp4: boolean;
  scan_output: string;
  scan_interval: number;
  // 视频修复 & LTX
  restoration_model_name: string;
  restoration_model_path: string;
  ltx_large_canvas: boolean;
  ltx_overlap: number;
  ltx_vae_encoder: string;
  ltx_vae_decoder: string;
  ltx_seed: number;
  ltx_fast: boolean;
  ltx_trial: boolean;
  ltx_auto_split: number;
  // BasicVSR++
  compile_basicvsrpp: boolean;
  max_clip_size: number;
  temporal_overlap: number;
  denoise: string;
  // 二次修复 & RTX / TVAI
  secondary_restoration: string;
  rtx_scale: number;
  rtx_quality: string;
  rtx_denoise: string;
  rtx_deblur: string;
  tvai_ffmpeg_path: string;
  tvai_model: string;
  tvai_scale: number;
  tvai_args: string;
  tvai_workers: number;
  tvai_denoise: boolean;
  // 全画面超分
  upscale: string;
  upscale_height: number;
  upscale_strength: number;
  upscale_rtx_quality: string;
  upscale_rtx_denoise: string;
  upscale_rtx_deblur: string;
  upscale_dlss5_preset: string;
  upscale_dlss5_style: string;
  upscale_dlss5_intensity: number;
  // 检测与 VR
  detection_model: string;
  detection_model_path: string;
  detection_score_threshold: string;
  max_detection_gap: number;
  min_detection_duration: number;
  scene_detection: boolean;
  vr_mode: string;
  // 编码与画面处理
  codec: string;
  video_encoder: string;
  cq: string;
  adaptive_vbr: boolean;
  encoder_settings: string;
  split_encode: boolean;
  lut: string;
  sharpen: string;
  deinterlace: string;
  retarget_high_fps: string;
  frame_generation: string;
  // 图片修复 (SD 1.5)
  image_restoration_model_name: string;
  sd15_steps: number;
  sd15_strength: number;
  sd15_freeu: boolean;
  sd15_seed: number;
  sd15_variants: number;
  // 流媒体模式
  stream: boolean;
  stream_host: string;
  stream_port: number;
  stream_segment_duration: number;
  no_browser: boolean;
  // 硬件与运行
  device: string;
  batch_size: string;
  fp16: boolean;
  log_level: string;
  no_progress: boolean;
  // 导出后动作
  post_export_action: string;
  post_export_command: string;
  post_export_video_command: string;
}

export interface JasnaProfile {
  name: string;
  config: JasnaConfig;
  builtin?: boolean;
  updated_at?: number;
}

export interface JasnaInfo {
  binary_path: string;
  exists: boolean;
  version: string;
  activated: boolean;
  activation_output: string;
  weights: {
    entries: string[];
    detection_models: string[];
    ltx_installed: boolean;
  };
  default_config: JasnaConfig;
}

export interface QueuedFile {
  id: number;
  input: string;
  profile: string;
  submitted: number | null;
  error: string | null;
}

export interface TaskList {
  disk_free_bytes: number | null;
  tasks: JasnaTaskSummary[];
  queue: QueuedFile[];
}

export interface JasnaTaskSummary {
  id: string;
  owner: string;
  profile_name: string;
  input: string;
  output: string;
  model: string;
  command: string;
  status: "running" | "completed" | "failed" | "stopped";
  returncode: number | null;
  created_at: number;
  finished_at: number | null;
  downloadable: boolean;
  log_count: number;
  last_line: string;
  logs?: string[];
}

export const DEFAULT_JASNA_CONFIG: JasnaConfig = {
  input: "",
  output: "",
  output_pattern: "{original}_out",
  working_directory: "",
  segments: "",
  fmp4: false,
  scan_output: "",
  scan_interval: 1.0,
  restoration_model_name: "ltx",
  restoration_model_path: "",
  ltx_large_canvas: false,
  ltx_overlap: 17,
  ltx_vae_encoder: "auto",
  ltx_vae_decoder: "auto",
  ltx_seed: 20260923,
  ltx_fast: false,
  ltx_trial: false,
  ltx_auto_split: 9,
  compile_basicvsrpp: true,
  max_clip_size: 90,
  temporal_overlap: 8,
  denoise: "none",
  secondary_restoration: "none",
  rtx_scale: 4,
  rtx_quality: "high",
  rtx_denoise: "medium",
  rtx_deblur: "none",
  tvai_ffmpeg_path: "",
  tvai_model: "iris-2",
  tvai_scale: 4,
  tvai_args: "",
  tvai_workers: 2,
  tvai_denoise: false,
  upscale: "none",
  upscale_height: 2160,
  upscale_strength: 1.0,
  upscale_rtx_quality: "high",
  upscale_rtx_denoise: "none",
  upscale_rtx_deblur: "none",
  upscale_dlss5_preset: "m",
  upscale_dlss5_style: "default",
  upscale_dlss5_intensity: 1.0,
  detection_model: "rfdetr-v6",
  detection_model_path: "",
  detection_score_threshold: "",
  max_detection_gap: 2,
  min_detection_duration: 2,
  scene_detection: true,
  vr_mode: "auto",
  codec: "hevc",
  video_encoder: "gpu",
  cq: "",
  adaptive_vbr: false,
  encoder_settings: "",
  split_encode: false,
  lut: "",
  sharpen: "",
  deinterlace: "off",
  retarget_high_fps: "auto",
  frame_generation: "none",
  image_restoration_model_name: "sd-15-jav",
  sd15_steps: 25,
  sd15_strength: 0.6,
  sd15_freeu: true,
  sd15_seed: 0,
  sd15_variants: 1,
  stream: false,
  stream_host: "0.0.0.0",
  stream_port: 8765,
  stream_segment_duration: 4.0,
  no_browser: true,
  device: "",
  batch_size: "",
  fp16: true,
  log_level: "info",
  no_progress: false,
  post_export_action: "none",
  post_export_command: "",
  post_export_video_command: "",
};

export interface SelectOption<T = string> {
  value: T;
  label: string;
  hint?: string;
}

export const RESTORATION_MODEL_OPTIONS: SelectOption[] = [
  { value: "ltx", label: "ltx（标准质量 LTX · 推荐）", hint: "细节丰富，支持者模型" },
  { value: "ltx-4step", label: "ltx-4step（高质量 LTX 4-Step）", hint: "比 ltx 更多细节，约慢 1.5 倍" },
  { value: "basicvsrpp", label: "basicvsrpp（BasicVSR++ · 快速）", hint: "速度快，适合普通批量处理" },
  { value: "ltx-basic", label: "ltx-basic（基础质量 v1）", hint: "比 ltx 快约 1.7 倍，画面偏柔和" },
  { value: "ltx-v1", label: "ltx-v1（标准质量 v1）" },
  { value: "ltx-4step-v1", label: "ltx-4step-v1（高质量 v1）" },
  { value: "ltx-8step", label: "ltx-8step（高阶质量 v1）", hint: "约慢 2.5 倍" },
  { value: "ltx-undistilled", label: "ltx-undistilled（顶级质量 v1）", hint: "约慢 5 倍" },
  { value: "none", label: "none（不修复马赛克，仅画质增强）", hint: "配合超分/补帧/LUT/锐化使用" },
];

export const LTX_OVERLAP_OPTIONS: SelectOption<number>[] = [
  { value: 17, label: "17 帧（默认，较快）" },
  { value: 25, label: "25 帧" },
  { value: 33, label: "33 帧（旧版高重叠模式）" },
  { value: 41, label: "41 帧" },
  { value: 49, label: "49 帧（最高重叠）" },
];

export const LTX_VAE_OPTIONS: SelectOption[] = [
  { value: "auto", label: "auto（自动：ltx 用 full，ltx-basic 用 half/max）" },
  { value: "full", label: "full（最清晰，最慢）" },
  { value: "half", label: "half（较快，均衡）" },
  { value: "max", label: "max（最快，略柔和）" },
];

export const DENOISE_OPTIONS: SelectOption[] = [
  { value: "none", label: "关闭（none）" },
  { value: "low", label: "轻度（low）" },
  { value: "medium", label: "中度（medium）" },
  { value: "high", label: "强力（high）" },
];

export const SECONDARY_OPTIONS: SelectOption[] = [
  { value: "none", label: "无（none）" },
  { value: "rtx-super-res", label: "NVIDIA RTX Super Res（支持 LTX / BasicVSR++）" },
  { value: "unet-4x", label: "UNet 4x（需激活，仅 BasicVSR++）" },
  { value: "tvai", label: "Topaz Video AI（仅 Windows）" },
];

export const RTX_QUALITY_OPTIONS: SelectOption[] = [
  { value: "low", label: "低（low）" },
  { value: "medium", label: "中（medium）" },
  { value: "high", label: "高（high · 默认）" },
  { value: "ultra", label: "极高（ultra）" },
];

export const RTX_STRENGTH_OPTIONS: SelectOption[] = [
  { value: "none", label: "关闭（none）" },
  { value: "low", label: "低（low）" },
  { value: "medium", label: "中（medium）" },
  { value: "high", label: "高（high）" },
  { value: "ultra", label: "极高（ultra）" },
];

export const UPSCALE_OPTIONS: SelectOption[] = [
  { value: "none", label: "不超分（none）" },
  { value: "rtx-super-res", label: "RTX Video Super Resolution（极快，NVIDIA）" },
  { value: "span", label: "SPAN（快速 AI 超分）" },
  { value: "realplksr", label: "RealPLKSR（高细节去压缩，较慢）" },
  { value: "dlss5", label: "DLSS 5（仅 Windows RTX 40/50）" },
];

export const DLSS5_PRESET_OPTIONS: SelectOption[] = [
  { value: "m", label: "m（默认，重建更多精细纹理）" },
  { value: "l", label: "l（精细纹理）" },
  { value: "k", label: "k" },
  { value: "j", label: "j" },
  { value: "default", label: "default" },
];

export const DLSS5_STYLE_OPTIONS: SelectOption[] = [
  { value: "default", label: "default（默认）" },
  { value: "natural", label: "natural（自然）" },
  { value: "cinematic", label: "cinematic（电影感）" },
];

export const VR_MODE_OPTIONS: SelectOption[] = [
  { value: "auto", label: "auto（自动识别 VR180）" },
  { value: "off", label: "off（始终按普通平面视频处理）" },
  { value: "sbs", label: "sbs（强制左右分屏 VR）" },
  { value: "sbs-fisheye", label: "sbs-fisheye（左右分屏鱼眼 VR）" },
  { value: "tb", label: "tb（强制上下分屏 VR）" },
];

export const CODEC_OPTIONS: SelectOption[] = [
  { value: "hevc", label: "HEVC / H.265（默认）" },
  { value: "h264", label: "H.264 / AVC" },
  { value: "av1", label: "AV1" },
  { value: "ffv1", label: "FFV1（无损，CPU，体积极大）" },
  { value: "prores", label: "ProRes 422 HQ（剪辑用，CPU）" },
];

export const VIDEO_ENCODER_OPTIONS: SelectOption[] = [
  { value: "gpu", label: "GPU 硬件编码（默认，不支持时自动回退 CPU）" },
  { value: "cpu", label: "CPU 软件编码（x264 / x265 / SVT-AV1）" },
];

export const DEINTERLACE_OPTIONS: SelectOption[] = [
  { value: "off", label: "关闭（off）" },
  { value: "fast", label: "快速去隔行（fast）" },
  { value: "double", label: "倍帧去隔行（double，帧率翻倍）" },
];

export const RETARGET_FPS_OPTIONS: SelectOption[] = [
  { value: "auto", label: "auto（默认：仅 LTX 将 60fps 降至 30fps）" },
  { value: "on", label: "on（所有模型均将 60fps 降至 30fps）" },
  { value: "off", label: "off（保持原帧率）" },
];

export const FRAME_GEN_OPTIONS: SelectOption[] = [
  { value: "none", label: "关闭（none）" },
  { value: "2x", label: "2x（RTX 视频补帧，需 RTX 40/50 系）" },
];

export const LOG_LEVEL_OPTIONS: SelectOption[] = [
  { value: "info", label: "info（推荐，便于查看进度）" },
  { value: "warning", label: "warning" },
  { value: "error", label: "error（CLI 默认）" },
  { value: "debug", label: "debug（详细调试）" },
];

export const POST_EXPORT_OPTIONS: SelectOption[] = [
  { value: "none", label: "无（none）" },
  { value: "command", label: "执行自定义命令（command）" },
  { value: "shutdown", label: "完成后立即关机（shutdown）" },
];
