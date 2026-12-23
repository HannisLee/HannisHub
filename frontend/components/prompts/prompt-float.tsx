"use client";

import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { useShell } from "../layout/shell-context";
import { copyToClipboard, singleLinePromptText } from "../../lib/clipboard";
import { errorMessage } from "../../lib/format";
import { startRealtimeVoice, type RealtimeVoiceSession } from "../../lib/realtime-voice";
import { Icon } from "../ui/icon";
import { Button } from "../ui/primitives";

/**
 * 可拖动的浮动提示词：点击展开输入框，仅提供复制与归档；终端页还可把同一编辑区停靠为分组面板。
 * 归档写入提示词模块同一后台（/prompt/api/prompts），会出现在「提示词」页的归档列表中。
 */

const POSITION_KEY = "hannishub_prompt_float_position";
const DRAFT_KEY = "hannishub_prompt_float_draft";
const BUBBLE = 44;
const EDGE = 8;
const GAP = 8;
const PANEL_WIDTH = 380;
const PANEL_HEIGHT = 260;
const DRAG_THRESHOLD = 4;

interface Point { x: number; y: number }

function clampPoint(point: Point): Point {
  return {
    x: Math.min(Math.max(point.x, EDGE), window.innerWidth - BUBBLE - EDGE),
    y: Math.min(Math.max(point.y, EDGE), window.innerHeight - BUBBLE - EDGE),
  };
}

function readJson<T>(key: string): T | null {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    return;
  }
}

/** 面板放在按钮左上方，空间不足时翻到右侧或下方，并始终保留在视口内。 */
function panelPlacement(bubble: Point): { left: number; top: number; width: number; height: number } {
  const width = Math.min(PANEL_WIDTH, window.innerWidth - EDGE * 2);
  const height = Math.min(PANEL_HEIGHT, window.innerHeight - BUBBLE - GAP - EDGE * 2);
  const preferLeft = bubble.x + BUBBLE - width;
  const left = Math.min(Math.max(preferLeft >= EDGE ? preferLeft : bubble.x, EDGE), window.innerWidth - width - EDGE);
  const above = bubble.y - GAP - height;
  const top = above >= EDGE ? above : Math.min(bubble.y + BUBBLE + GAP, window.innerHeight - height - EDGE);
  return { left, top, width, height };
}

interface PromptPadProps {
  /** 停靠模式下的额外操作，例如粘贴到终端 */
  extraAction?: { label: string; title?: string; disabled?: boolean; onRun: (text: string) => string | void } | null;
  autoFocus?: boolean;
  className?: string;
  onEscape?: () => void;
}

/**
 * 提示词编辑区：输入框 + 复制 / 归档，浮动面板与终端分组停靠面板共用。
 * 草稿实时写入 localStorage，两种形态之间切换不丢内容。
 */
export function PromptPad({ extraAction = null, autoFocus = false, className = "", onEscape }: PromptPadProps) {
  // 终端账号只保留草稿、复制与粘贴到终端：提示词归档库与 ASR 不对其开放
  const shell = useShell();
  const archiveEnabled = shell?.role !== "terminal";
  const voiceEnabled = archiveEnabled || shell?.permissions?.includes("prompt_voice");
  const [text, setText] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [recording, setRecording] = useState(false);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [voiceSeconds, setVoiceSeconds] = useState(0);
  const [message, setMessage] = useState("");
  const [error, setError] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const messageTokenRef = useRef(0);
  const textRef = useRef("");
  const aliveRef = useRef(true);
  const voiceSessionRef = useRef<RealtimeVoiceSession | null>(null);
  const voiceStreamRef = useRef<MediaStream | null>(null);
  const voiceBaseRef = useRef("");

  useEffect(() => { textRef.current = text; }, [text]);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      voiceSessionRef.current?.abort();
      voiceSessionRef.current = null;
      voiceStreamRef.current?.getTracks().forEach(track => track.stop());
      voiceStreamRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!recording) return;
    const start = Date.now();
    const timer = window.setInterval(() => setVoiceSeconds(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [recording]);

  // 挂载后恢复草稿；延后一帧执行，避免在 effect 中同步 setState
  useEffect(() => {
    const timer = window.setTimeout(() => {
      try {
        setText(window.localStorage.getItem(DRAFT_KEY) || "");
      } catch {
        // 存储不可用时从空白开始
      }
      setLoaded(true);
      if (autoFocus) textareaRef.current?.focus();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [autoFocus]);

  function update(value: string) {
    textRef.current = value;
    setText(value);
    writeStorage(DRAFT_KEY, value || null);
  }

  function composeVoiceDraft(live: string): string {
    const base = voiceBaseRef.current;
    if (!live) return base;
    if (!base) return live;
    return `${base}${base.endsWith("\n") ? "" : "\n"}${live}`;
  }

  async function toggleVoice() {
    if (voiceBusy) return;
    if (recording) {
      const session = voiceSessionRef.current;
      const stream = voiceStreamRef.current;
      voiceSessionRef.current = null;
      voiceStreamRef.current = null;
      setRecording(false);
      setVoiceBusy(true);
      try {
        const result = session ? await session.stop() : { text: "", engine: "" as const, hadError: false };
        stream?.getTracks().forEach(track => track.stop());
        if (!aliveRef.current) return;
        const finalLive = result.text.trim();
        if (finalLive) {
          update(composeVoiceDraft(finalLive));
          showMessage("实时语音完成");
        } else if (!result.hadError) {
          showMessage("未检测到有效语音");
        }
      } catch (value) {
        stream?.getTracks().forEach(track => track.stop());
        if (aliveRef.current) showMessage(`语音停止失败：${errorMessage(value)}`, true);
      } finally {
        if (aliveRef.current) setVoiceBusy(false);
      }
      return;
    }

    setVoiceBusy(true);
    let stream: MediaStream | null = null;
    try {
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
        throw new Error("语音输入需要 HTTPS 或 localhost 安全上下文");
      }
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!aliveRef.current) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      voiceBaseRef.current = textRef.current;
      const session = await startRealtimeVoice({
        stream,
        onUpdate: live => {
          if (!aliveRef.current || !live.text) return;
          update(composeVoiceDraft(live.text));
          const el = textareaRef.current;
          if (el) el.scrollTop = el.scrollHeight;
        },
        onError: msg => {
          if (aliveRef.current) showMessage(`实时语音：${msg}`, true);
        },
      });
      if (!aliveRef.current) {
        session.abort();
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      voiceStreamRef.current = stream;
      voiceSessionRef.current = session;
      setVoiceSeconds(0);
      setRecording(true);
    } catch (value) {
      stream?.getTracks().forEach(track => track.stop());
      if (aliveRef.current) showMessage(errorMessage(value), true);
    } finally {
      if (aliveRef.current) setVoiceBusy(false);
    }
  }

  const showMessage = useCallback((value: string, isError = false) => {
    const token = ++messageTokenRef.current;
    setMessage(value);
    setError(isError);
    window.setTimeout(() => {
      if (messageTokenRef.current === token) setMessage("");
    }, 2400);
  }, []);

  function copy() {
    const content = singleLinePromptText(text);
    if (!content) {
      showMessage("当前提示词为空");
      return;
    }
    const label = content !== text.trim() ? "已复制（单行）" : "已复制";
    void copyToClipboard(content).then(copied => showMessage(copied ? label : "复制失败，请手动选择文本", !copied));
  }

  async function archive() {
    if (archiving) return;
    if (!text.trim()) {
      showMessage("提示词为空，不能归档");
      return;
    }
    const content = text;
    setArchiving(true);
    try {
      await apiFetch(`${API_PATHS.prompts}/prompts`, {
        method: "POST",
        body: jsonBody({ content, raw_content: content, polished_content: "" }),
      });
      // 归档期间若又输入了新内容则保留，避免误清
      setText(current => {
        if (current !== content) return current;
        writeStorage(DRAFT_KEY, null);
        return "";
      });
      showMessage("已归档到提示词");
    } catch (value) {
      showMessage(`归档失败：${errorMessage(value)}`, true);
    } finally {
      setArchiving(false);
    }
  }

  function runExtra() {
    if (!extraAction) return;
    if (!text.trim()) {
      showMessage("当前提示词为空");
      return;
    }
    const result = extraAction.onRun(text);
    if (result) showMessage(result);
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape" && onEscape) onEscape();
    // Ctrl / Cmd + Enter：有额外操作（粘贴到终端）时执行它，否则复制
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      if (extraAction && !extraAction.disabled) runExtra();
      else copy();
    }
  }

  const voiceStatusText = voiceBusy
    ? "处理中…"
    : recording
      ? `实时语音 · ${Math.floor(voiceSeconds / 60)}:${String(voiceSeconds % 60).padStart(2, "0")}`
      : "";

  return (
    <div className={`prompt-pad ${className}`.trim()} onKeyDown={onKeyDown}>
      <textarea
        ref={textareaRef}
        className="prompt-float-input"
        value={text}
        onChange={event => { if (!recording) update(event.target.value); }}
        placeholder={loaded ? "在这里输入或粘贴提示词…" : ""}
        spellCheck={false}
        readOnly={recording}
      />
      <div className="prompt-float-actions">
        <span className={`prompt-float-status${error && !voiceStatusText ? " is-error" : ""}`} role="status">
          {voiceStatusText || message || (text ? `${text.length} 字` : "")}
        </span>
        {voiceEnabled ? <Button
          variant={recording ? "danger" : "secondary"}
          size="sm"
          onClick={() => void toggleVoice()}
          disabled={voiceBusy || archiving}
          title={recording ? "停止实时语音输入" : "开始实时语音输入（追加到当前内容）"}
        >
          {recording ? "停止" : "语音"}
        </Button> : null}
        {extraAction ? (
          <Button variant="secondary" size="sm" onClick={runExtra} disabled={extraAction.disabled || recording || voiceBusy} title={extraAction.title}>{extraAction.label}</Button>
        ) : null}
        <Button variant="secondary" size="sm" onClick={copy} disabled={recording || voiceBusy}>复制</Button>
        {/* 终端账号无权访问提示词归档库，只保留草稿与复制 */}
        {archiveEnabled ? <Button size="sm" onClick={() => void archive()} disabled={archiving || recording || voiceBusy}>{archiving ? "归档中…" : "归档"}</Button> : null}
      </div>
    </div>
  );
}

export function PromptFloat() {
  const [position, setPosition] = useState<Point | null>(null);
  const [open, setOpen] = useState(false);
  const dragRef = useRef<{ startX: number; startY: number; originX: number; originY: number; moved: boolean } | null>(null);

  // 首次挂载：恢复拖动位置（默认右下角）；延后一帧执行，避免在 effect 中同步 setState
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const stored = readJson<Point>(POSITION_KEY);
      const fallback = { x: window.innerWidth - BUBBLE - 24, y: window.innerHeight - BUBBLE - 56 };
      setPosition(clampPoint(stored && Number.isFinite(stored.x) && Number.isFinite(stored.y) ? stored : fallback));
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  // 窗口缩放时把按钮收回视口
  useEffect(() => {
    const onResize = () => setPosition(current => (current ? clampPoint(current) : current));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  function onPointerDown(event: PointerEvent<HTMLButtonElement>) {
    if (!position || event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = { startX: event.clientX, startY: event.clientY, originX: position.x, originY: position.y, moved: false };
  }

  function onPointerMove(event: PointerEvent<HTMLButtonElement>) {
    const drag = dragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (!drag.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    drag.moved = true;
    setPosition(clampPoint({ x: drag.originX + dx, y: drag.originY + dy }));
  }

  function onPointerUp(event: PointerEvent<HTMLButtonElement>) {
    const drag = dragRef.current;
    dragRef.current = null;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    if (!drag) return;
    if (drag.moved) {
      setPosition(current => {
        if (current) writeStorage(POSITION_KEY, JSON.stringify(current));
        return current;
      });
      return;
    }
    setOpen(value => !value);
  }

  if (!position) return null;
  const panel = open ? panelPlacement(position) : null;

  return (
    <>
      <button
        type="button"
        className={`prompt-float-bubble${open ? " is-open" : ""}`}
        style={{ left: position.x, top: position.y }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => { dragRef.current = null; }}
        onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setOpen(value => !value); } }}
        aria-label={open ? "收起提示词" : "打开提示词"}
        aria-expanded={open}
        title="提示词（可拖动）"
      >
        <Icon name={open ? "close" : "prompts"} />
      </button>
      {panel ? (
        <div
          className="prompt-float-panel"
          style={{ left: panel.left, top: panel.top, width: panel.width, height: panel.height }}
          role="dialog"
          aria-label="提示词"
        >
          <PromptPad autoFocus onEscape={() => setOpen(false)} />
        </div>
      ) : null}
    </>
  );
}
