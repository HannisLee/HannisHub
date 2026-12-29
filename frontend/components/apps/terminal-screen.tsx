"use client";

import "@xterm/xterm/css/xterm.css";
import { useEffect, useRef, useState } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { API_PATHS } from "../../lib/api";
import { bindTerminalTouchScroll } from "../../lib/terminal-touch";

export interface TerminalScreenHandle {
  /** 按 bracketed paste 规则粘贴；enter 为 true 时随后补一个回车 */
  paste: (text: string, enter?: boolean) => void;
  /** 回滚区与当前屏幕的纯文本 */
  text: () => string;
}

interface TerminalScreenProps {
  sessionId: string;
  fontSize: number;
  onStatus: (connected: boolean) => void;
  onEnded: (message: string) => void;
  onHandle: (handle: TerminalScreenHandle | null) => void;
  /** 是否显示底部按键栏，默认隐藏 */
  showKeys: boolean;
  onPaste: () => void;
}

const MAX_RETRY_DELAY = 10_000;
/** 切到后台超过该时长后连接可能已失效但未报错，回到前台时主动重连 */
const STALE_HIDDEN_MS = 20_000;
const REPEAT_DELAY_MS = 380;
const REPEAT_INTERVAL_MS = 70;

function socketUrl(id: string): string {
  const origin = process.env.NEXT_PUBLIC_HANNISHUB_WS_ORIGIN
    || `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}`;
  return `${origin}${API_PATHS.terminal}/sessions/${encodeURIComponent(id)}/ws`;
}

/** 单个字符对应的 Ctrl 控制码，没有对应控制码时返回原字符 */
function controlCode(value: string): string {
  const code = value.toUpperCase().charCodeAt(0);
  if (code >= 64 && code <= 95) return String.fromCharCode(code - 64);
  return value === " " ? "\x00" : value;
}

export default function TerminalScreen({ sessionId, fontSize, onStatus, onEnded, onHandle, showKeys, onPaste }: TerminalScreenProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<(() => void) | null>(null);
  const ctrlRef = useRef(false);
  const [ctrl, setCtrl] = useState(false);
  const initialFontSize = useRef(fontSize);
  const callbacks = useRef({ onStatus, onEnded, onHandle });
  useEffect(() => { callbacks.current = { onStatus, onEnded, onHandle }; }, [onStatus, onEnded, onHandle]);

  function updateCtrl(value: boolean) {
    ctrlRef.current = value;
    setCtrl(value);
  }

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const css = getComputedStyle(document.documentElement);
    const token = (name: string) => css.getPropertyValue(name).trim();
    const term = new Terminal({
      theme: {
        background: token("--color-bg"), foreground: token("--color-text-primary"),
        cursor: token("--color-brand"), cursorAccent: token("--color-bg"),
        black: "#2A2927", red: "#D86A5E", green: "#8DBF73", yellow: "#D9B45B",
        blue: "#7FA6D1", magenta: "#C08BC4", cyan: "#7DB9B0", white: "#D8D6CE",
        brightBlack: "#85827A", brightRed: "#E8877B", brightGreen: "#A6D48C", brightYellow: "#E9CB7A",
        brightBlue: "#9DBEE3", brightMagenta: "#D4A6D8", brightCyan: "#9AD1C8", brightWhite: "#FAF9F5",
      },
      fontFamily: token("--font-mono") || "monospace",
      fontSize: initialFontSize.current,
      lineHeight: 1.2,
      cursorBlink: true,
      scrollback: 5000,
    });
    const fitAddon = new FitAddon();
    term.loadAddon(fitAddon);
    term.open(host);
    // FitAddon 固定为滚动条预留 15px，手机滚动条不占位，这里按实际字宽把列数补满整屏
    const fit = () => {
      fitAddon.fit();
      const cell = (host.querySelector(".xterm-screen")?.clientWidth ?? 0) / term.cols;
      const cols = cell > 0 ? Math.floor(host.clientWidth / cell) : 0;
      if (cols > term.cols) term.resize(cols, term.rows);
    };
    termRef.current = term;

    let socket: WebSocket | null = null;
    let disposed = false;
    let ended = false;
    let retryDelay = 500;
    let retryTimer: number | undefined;
    let fitTimer: number | undefined;
    let enterTimer: number | undefined;
    let hiddenAt = 0;

    const send = (message: object) => {
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
    };
    // 键盘弹出有动画，稍等稳定后再同步，避免连续改变 PTY 尺寸
    const scheduleFit = () => {
      window.clearTimeout(fitTimer);
      fitTimer = window.setTimeout(() => {
        if (disposed || document.hidden || !host.clientWidth || !host.clientHeight) return;
        fit();
        send({ type: "resize", cols: term.cols, rows: term.rows });
      }, 80);
    };
    fitRef.current = scheduleFit;

    const finish = (message: string) => {
      if (ended) return;
      ended = true;
      callbacks.current.onEnded(message);
    };

    const connect = () => {
      window.clearTimeout(retryTimer);
      if (disposed || ended) return;
      const ws = new WebSocket(socketUrl(sessionId));
      ws.binaryType = "arraybuffer";
      socket = ws;
      ws.onopen = () => {
        if (socket !== ws) return;
        retryDelay = 500;
        // 服务端会回放输出缓冲，先清屏避免内容重复
        term.reset();
        // 必须在回放到达前定好列数，否则内容先按默认 80 列解析，再缩窄会错位
        if (host.clientWidth && host.clientHeight) fit();
        scheduleFit();
        callbacks.current.onStatus(true);
      };
      ws.onmessage = event => {
        if (socket !== ws) return;
        if (typeof event.data !== "string") {
          term.write(new Uint8Array(event.data as ArrayBuffer));
          return;
        }
        try {
          const type = (JSON.parse(event.data) as { type?: string }).type;
          if (type === "exit") finish("终端已退出");
          else if (type === "closed") finish("终端已在其他设备关闭");
          else if (type === "released") finish("终端已被释放");
        } catch {
          return;
        }
      };
      ws.onclose = event => {
        if (socket !== ws) return;
        socket = null;
        if (disposed || ended) return;
        callbacks.current.onStatus(false);
        if (event.code === 4404) return finish("终端已不存在");
        if (event.code === 4403 || event.code === 4401) return finish("无权访问，请重新登录");
        if (event.code === 4000) return finish("终端已被释放");
        retryTimer = window.setTimeout(connect, retryDelay);
        retryDelay = Math.min(retryDelay * 2, MAX_RETRY_DELAY);
      };
    };

    const reconnect = () => {
      const old = socket;
      socket = null;
      old?.close();
      retryDelay = 500;
      callbacks.current.onStatus(false);
      connect();
    };
    const onVisibility = () => {
      if (document.hidden) { hiddenAt = Date.now(); return; }
      if (!socket || (hiddenAt && Date.now() - hiddenAt > STALE_HIDDEN_MS)) reconnect();
      else scheduleFit();
    };

    const dataListener = term.onData(data => {
      let value = data;
      if (ctrlRef.current && data.length === 1) {
        value = controlCode(data);
        ctrlRef.current = false;
        setCtrl(false);
      }
      send({ type: "input", data: value });
    });
    const observer = new ResizeObserver(scheduleFit);
    observer.observe(host);
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", reconnect);
    void document.fonts.ready.then(scheduleFit);
    const screen = host.querySelector<HTMLElement>(".xterm-screen");
    const unbindTouch = screen ? bindTerminalTouchScroll(host, screen, term) : null;

    callbacks.current.onHandle({
      paste: (text, enter) => {
        term.paste(text);
        // 与粘贴内容分开发送，否则部分命令行工具会把回车当成粘贴的一部分
        if (enter) enterTimer = window.setTimeout(() => send({ type: "input", data: "\r" }), 100);
      },
      text: () => {
        const buffer = term.buffer.active;
        const lines: string[] = [];
        for (let index = 0; index < buffer.length; index += 1) {
          const line = buffer.getLine(index);
          if (!line) continue;
          const content = line.translateToString(!buffer.getLine(index + 1)?.isWrapped);
          if (line.isWrapped && lines.length) lines[lines.length - 1] += content;
          else lines.push(content);
        }
        return lines.join("\n").trimEnd();
      },
    });
    connect();

    return () => {
      disposed = true;
      window.clearTimeout(retryTimer);
      window.clearTimeout(fitTimer);
      window.clearTimeout(enterTimer);
      observer.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", reconnect);
      unbindTouch?.();
      dataListener.dispose();
      socket?.close();
      callbacks.current.onHandle(null);
      term.dispose();
      termRef.current = null;
      fitRef.current = null;
    };
  }, [sessionId]);

  useEffect(() => {
    const term = termRef.current;
    if (!term || term.options.fontSize === fontSize) return;
    term.options.fontSize = fontSize;
    fitRef.current?.();
  }, [fontSize]);

  function press(data: string) {
    updateCtrl(false);
    termRef.current?.input(data);
  }

  function arrow(letter: "A" | "B") {
    const application = termRef.current?.modes.applicationCursorKeysMode;
    press(ctrlRef.current ? `\x1b[1;5${letter}` : `${application ? "\x1bO" : "\x1b["}${letter}`);
  }

  return (
    <>
      <div className="tapp-screen"><div ref={hostRef} /></div>
      {showKeys ? (
        <div className="tapp-keys" role="toolbar" aria-label="终端按键">
          <Key label="Esc" onPress={() => press("\x1b")} />
          <Key label="Tab" repeat onPress={() => press("\t")} />
          <Key label="Ctrl" pressed={ctrl} onPress={() => updateCtrl(!ctrlRef.current)} />
          <Key label="^C" name="Ctrl 加 C，中断" onPress={() => press("\x03")} />
          <Key label="↑" name="上" repeat onPress={() => arrow("A")} />
          <Key label="↓" name="下" repeat onPress={() => arrow("B")} />
          <Key label="粘贴" onPress={onPaste} />
        </div>
      ) : null}
    </>
  );
}

/** 按键栏按钮：点按不抢走终端焦点（键盘保持原状），repeat 的按键长按连发 */
function Key({ label, name, pressed, repeat = false, onPress }: {
  label: string; name?: string; pressed?: boolean; repeat?: boolean; onPress: () => void;
}) {
  const timer = useRef<number | undefined>(undefined);
  const repeated = useRef(false);
  const latest = useRef(onPress);
  useEffect(() => { latest.current = onPress; }, [onPress]);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  function start() {
    repeated.current = false;
    if (!repeat) return;
    const tick = () => {
      repeated.current = true;
      latest.current();
      timer.current = window.setTimeout(tick, REPEAT_INTERVAL_MS);
    };
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(tick, REPEAT_DELAY_MS);
  }
  const stop = () => window.clearTimeout(timer.current);

  return (
    <button
      type="button"
      aria-label={name}
      aria-pressed={pressed}
      onMouseDown={event => event.preventDefault()}
      onContextMenu={event => event.preventDefault()}
      onPointerDown={start}
      onPointerUp={stop}
      onPointerLeave={stop}
      onPointerCancel={stop}
      onClick={() => {
        if (repeated.current) { repeated.current = false; return; }
        onPress();
      }}
    >{label}</button>
  );
}
