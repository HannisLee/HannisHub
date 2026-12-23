// 实时语音输入引擎：Web Audio 16kHz PCM 采集 + 轻量能量 VAD + 滚动预览与停顿定稿。
import { API_PATHS, apiFetch } from "./api";
import { errorMessage } from "./format";

const TARGET_SAMPLE_RATE = 16_000;
const SPEECH_RMS_THRESHOLD = 0.012;
const PRE_ROLL_SAMPLES = Math.round(TARGET_SAMPLE_RATE * 0.35);
const MIN_FINAL_SAMPLES = Math.round(TARGET_SAMPLE_RATE * 0.25);
const MIN_PREVIEW_SAMPLES = Math.round(TARGET_SAMPLE_RATE * 0.45);
const LOCAL_PREVIEW_INTERVAL_MS = 900;
const LOCAL_PAUSE_MS = 750;
const LOCAL_MAX_SEGMENT_SEC = 12;
const EXTERNAL_PAUSE_MS = 950;
const EXTERNAL_MAX_SEGMENT_SEC = 15;
// 完整重转写的单次请求上限，超长录音在末段最安静处切开。
// 不宜再加大：后端的噪声重复过滤按唯一字符占比判断，单段英文过长会被误判为无效语音。
const FULL_MAX_SAMPLES = TARGET_SAMPLE_RATE * 90;
const FULL_CUT_SEARCH_SAMPLES = TARGET_SAMPLE_RATE * 20;

export type RealtimeAsrEngine = "local" | "external" | "";

export interface RealtimeTranscriptUpdate {
  text: string;
  committed: string;
  partial: string;
  engine: RealtimeAsrEngine;
}

export interface RealtimeVoiceResult {
  text: string;
  engine: RealtimeAsrEngine;
  hadError: boolean;
  /** 文本来自整段录音的完整重转写；false 表示仅为滚动转写结果 */
  complete: boolean;
}

export interface RealtimeVoiceSession {
  stop: () => Promise<RealtimeVoiceResult>;
  abort: () => void;
}

interface RealtimeAsrResponse {
  text?: string;
  engine?: RealtimeAsrEngine;
}

/** 拼接两段转写文本：英文/数字边界补空格，中文直接衔接。 */
export function joinTranscript(left: string, right: string): string {
  const a = left.trim();
  const b = right.trim();
  if (!a) return b;
  if (!b) return a;
  const needSpace = /[A-Za-z0-9]$/.test(a) && /^[A-Za-z0-9]/.test(b);
  return needSpace ? `${a} ${b}` : `${a}${b}`;
}

/** 将 UTF-8 字符串编码为 Base64，供请求头安全传递实时转写文本。 */
export function encodeUtf8Base64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

function downsampleTo16kInt16(input: Float32Array, inputSampleRate: number): Int16Array {
  if (inputSampleRate === TARGET_SAMPLE_RATE) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i += 1) {
      const s = Math.max(-1, Math.min(1, input[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }
  const ratio = inputSampleRate / TARGET_SAMPLE_RATE;
  const outLength = Math.max(1, Math.floor(input.length / ratio));
  const out = new Int16Array(outLength);
  for (let i = 0; i < outLength; i += 1) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const next = Math.min(idx + 1, input.length - 1);
    const frac = pos - idx;
    const sample = input[idx] * (1 - frac) + input[next] * frac;
    const clamped = Math.max(-1, Math.min(1, sample));
    out[i] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
  }
  return out;
}

function encodeWav16k(chunks: Int16Array[]): Blob {
  let totalSamples = 0;
  for (const chunk of chunks) totalSamples += chunk.length;
  const dataBytes = totalSamples * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);
  const writeString = (offset: number, value: string) => {
    for (let i = 0; i < value.length; i += 1) view.setUint8(offset + i, value.charCodeAt(i));
  };
  writeString(0, "RIFF");
  view.setUint32(4, 36 + dataBytes, true);
  writeString(8, "WAVE");
  writeString(12, "fmt ");
  view.setUint32(16, 16, true); // PCM
  view.setUint16(20, 1, true); // Linear PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, TARGET_SAMPLE_RATE, true);
  view.setUint32(28, TARGET_SAMPLE_RATE * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeString(36, "data");
  view.setUint32(40, dataBytes, true);
  const pcm = new Int16Array(buffer, 44);
  let offset = 0;
  for (const chunk of chunks) {
    pcm.set(chunk, offset);
    offset += chunk.length;
  }
  return new Blob([buffer], { type: "audio/wav" });
}

/** 把整段录音切成不超过单次请求上限的若干部分，切点选在每部分末尾最安静的采集块之后。 */
function splitFullRecording(chunks: Int16Array[]): Int16Array[][] {
  const parts: Int16Array[][] = [];
  let part: Int16Array[] = [];
  let samples = 0;
  let quietest = Infinity;
  let cut = 0;
  for (const chunk of chunks) {
    if (samples + chunk.length > FULL_MAX_SAMPLES) {
      parts.push(part.slice(0, cut));
      part = part.slice(cut);
      samples = part.reduce((sum, item) => sum + item.length, 0);
      quietest = Infinity;
    }
    part.push(chunk);
    samples += chunk.length;
    if (samples >= FULL_MAX_SAMPLES - FULL_CUT_SEARCH_SAMPLES) {
      let energy = 0;
      for (const value of chunk) energy += value * value;
      energy /= chunk.length || 1;
      if (energy <= quietest) {
        quietest = energy;
        cut = part.length;
      }
    }
  }
  if (part.length) parts.push(part);
  return parts;
}

/** 完整重转写整段录音，每部分失败时重试一次。 */
async function transcribeFull(chunks: Int16Array[], signal: AbortSignal): Promise<{ text: string; engine: RealtimeAsrEngine }> {
  let text = "";
  let engine: RealtimeAsrEngine = "";
  for (const part of splitFullRecording(chunks)) {
    const blob = encodeWav16k(part);
    const result = await postRealtimeWav(blob, signal).catch(error => {
      if (signal.aborted) throw error;
      return postRealtimeWav(blob, signal);
    });
    text = joinTranscript(text, result.text || "");
    engine = result.engine || engine;
  }
  return { text, engine };
}

function frameRms(samples: Float32Array): number {
  if (!samples.length) return 0;
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i];
  return Math.sqrt(sum / samples.length);
}

async function detectLocalAsr(): Promise<boolean> {
  try {
    const settings = await apiFetch<{ local_asr: { available: boolean } }>(`${API_PATHS.prompts}/asr/availability`);
    return Boolean(settings.local_asr?.available);
  } catch {
    return true;
  }
}

async function postRealtimeWav(blob: Blob, signal?: AbortSignal): Promise<RealtimeAsrResponse> {
  const response = await fetch(`${API_PATHS.prompts}/asr/realtime`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "audio/wav" },
    body: blob,
    signal,
  });
  const text = await response.text();
  let data: Record<string, unknown> = {};
  if (text) {
    try {
      data = JSON.parse(text) as Record<string, unknown>;
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : `HTTP ${response.status}`;
    throw new Error(detail);
  }
  return {
    text: typeof data.text === "string" ? data.text : "",
    engine: data.engine === "local" || data.engine === "external" ? data.engine : "",
  };
}

/**
 * 在已有 MediaStream 上启动实时语音转写会话。
 * 调用方负责管理 MediaStream 的创建与停止，便于与录音归档共享同一个麦克风流。
 */
export async function startRealtimeVoice(options: {
  stream: MediaStream;
  onUpdate: (update: RealtimeTranscriptUpdate) => void;
  onError?: (message: string) => void;
  /** 停止后用整段录音再完整转写一次，成功时以其结果取代滚动文本 */
  fullPass?: boolean;
}): Promise<RealtimeVoiceSession> {
  const { stream, onUpdate, onError, fullPass = false } = options;
  const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AudioCtx) throw new Error("当前浏览器不支持 Web Audio 实时采集");

  const localAvailable = await detectLocalAsr();
  const enablePreview = localAvailable;
  const pauseMs = localAvailable ? LOCAL_PAUSE_MS : EXTERNAL_PAUSE_MS;
  const maxSegmentSamples = TARGET_SAMPLE_RATE * (localAvailable ? LOCAL_MAX_SEGMENT_SEC : EXTERNAL_MAX_SEGMENT_SEC);

  const audioContext = new AudioCtx();
  if (audioContext.state === "suspended") {
    await audioContext.resume().catch(() => undefined);
  }
  const source = audioContext.createMediaStreamSource(stream);
  // ScriptProcessorNode 兼容性最广，且不依赖额外静态 AudioWorklet 文件。
  const processor = audioContext.createScriptProcessor(4096, 1, 1);
  const silentGain = audioContext.createGain();
  silentGain.gain.value = 0;
  source.connect(processor);
  processor.connect(silentGain);
  silentGain.connect(audioContext.destination);

  let closed = false;
  let aborted = false;
  let hadError = false;
  let committed = "";
  let partial = "";
  let partialEpoch = -1;
  let lastEngine: RealtimeAsrEngine = "";
  let segmentEpoch = 0;

  let preRollChunks: Int16Array[] = [];
  let preRollSamples = 0;
  let segmentChunks: Int16Array[] = [];
  let segmentSamples = 0;
  let hasSpeech = false;
  let lastSpeechAt = 0;
  let lastPreviewAt = 0;
  let previewInFlight = false;
  let previewAbort: AbortController | null = null;
  let finalQueue: Promise<void> = Promise.resolve();
  const fullChunks: Int16Array[] = [];
  let heardSpeech = false;
  const fullAbort = new AbortController();

  const emit = () => {
    if (aborted) return;
    onUpdate({
      text: joinTranscript(committed, partial),
      committed,
      partial,
      engine: lastEngine,
    });
  };

  const reportError = (value: unknown) => {
    if (aborted) return;
    hadError = true;
    onError?.(errorMessage(value));
  };

  const enqueueFinal = (chunks: Int16Array[], finalEpoch: number) => {
    if (!chunks.length) return;
    const blob = encodeWav16k(chunks);
    finalQueue = finalQueue.then(async () => {
      if (aborted) return;
      try {
        const result = await postRealtimeWav(blob);
        if (aborted) return;
        if (result.engine) lastEngine = result.engine;
        const text = (result.text || "").trim();
        if (text) committed = joinTranscript(committed, text);
        // 仅清理属于该句或更早句子的预览，不覆盖已经开始的新一句预览
        if (partialEpoch <= finalEpoch) partial = "";
        emit();
      } catch (value) {
        reportError(value);
      }
    });
  };

  const triggerPreview = (chunks: Int16Array[], epoch: number) => {
    previewInFlight = true;
    lastPreviewAt = Date.now();
    const controller = new AbortController();
    previewAbort = controller;
    const blob = encodeWav16k(chunks);
    void postRealtimeWav(blob, controller.signal)
      .then(result => {
        if (aborted || closed || epoch !== segmentEpoch) return;
        if (result.engine) lastEngine = result.engine;
        const text = (result.text || "").trim();
        if (text) {
          partial = text;
          partialEpoch = epoch;
          emit();
        }
      })
      .catch(value => {
        if (controller.signal.aborted || aborted || closed) return;
        reportError(value);
      })
      .finally(() => {
        if (previewAbort === controller) previewAbort = null;
        previewInFlight = false;
      });
  };

  const finalizeCurrentSegment = () => {
    if (!hasSpeech) return;
    const snapshot = segmentChunks;
    const total = segmentSamples;
    const finishedEpoch = segmentEpoch;
    segmentChunks = [];
    segmentSamples = 0;
    hasSpeech = false;
    preRollChunks = [];
    preRollSamples = 0;
    segmentEpoch += 1;
    previewAbort?.abort();
    previewAbort = null;
    if (total >= MIN_FINAL_SAMPLES) {
      enqueueFinal(snapshot, finishedEpoch);
    } else if (partialEpoch <= finishedEpoch) {
      partial = "";
      emit();
    }
  };

  processor.onaudioprocess = event => {
    if (closed) return;
    const input = event.inputBuffer.getChannelData(0);
    const rms = frameRms(input);
    const pcm = downsampleTo16kInt16(input, audioContext.sampleRate);
    const now = Date.now();
    if (fullPass) fullChunks.push(pcm);

    if (rms >= SPEECH_RMS_THRESHOLD) {
      heardSpeech = true;
      if (!hasSpeech) {
        hasSpeech = true;
        segmentChunks = [...preRollChunks];
        segmentSamples = preRollSamples;
        preRollChunks = [];
        preRollSamples = 0;
        lastPreviewAt = now;
      }
      lastSpeechAt = now;
      segmentChunks.push(pcm);
      segmentSamples += pcm.length;
    } else if (hasSpeech) {
      segmentChunks.push(pcm);
      segmentSamples += pcm.length;
    } else {
      preRollChunks.push(pcm);
      preRollSamples += pcm.length;
      while (preRollSamples > PRE_ROLL_SAMPLES && preRollChunks.length > 1) {
        const dropped = preRollChunks.shift();
        if (dropped) preRollSamples -= dropped.length;
      }
    }

    if (!hasSpeech) return;

    const silenceMs = now - lastSpeechAt;
    if (silenceMs >= pauseMs || segmentSamples >= maxSegmentSamples) {
      finalizeCurrentSegment();
      return;
    }

    if (
      enablePreview &&
      !previewInFlight &&
      segmentSamples >= MIN_PREVIEW_SAMPLES &&
      now - lastPreviewAt >= LOCAL_PREVIEW_INTERVAL_MS
    ) {
      triggerPreview([...segmentChunks], segmentEpoch);
    }
  };

  const teardownAudio = () => {
    if (closed) return;
    closed = true;
    processor.onaudioprocess = null;
    try { source.disconnect(); } catch { /* ignore */ }
    try { processor.disconnect(); } catch { /* ignore */ }
    try { silentGain.disconnect(); } catch { /* ignore */ }
    void audioContext.close().catch(() => undefined);
  };

  return {
    stop: async () => {
      teardownAudio();
      finalizeCurrentSegment();
      // 全程未检测到人声时不提交，避免模型对静音产生幻觉文本
      if (fullPass && heardSpeech) {
        try {
          const full = await transcribeFull(fullChunks, fullAbort.signal);
          if (full.text) {
            aborted = true; // 丢弃仍在排队的滚动结果，避免覆盖完整文本
            return { text: full.text, engine: full.engine, hadError, complete: true };
          }
        } catch (value) {
          reportError(value);
        }
      }
      await finalQueue;
      const finalText = joinTranscript(committed, partial);
      partial = "";
      committed = finalText;
      if (!aborted) emit();
      return { text: finalText, engine: lastEngine, hadError, complete: false };
    },
    abort: () => {
      aborted = true;
      fullAbort.abort();
      previewAbort?.abort();
      previewAbort = null;
      teardownAudio();
    },
  };
}
