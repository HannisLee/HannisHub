"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { copyToClipboard, singleLinePromptText } from "../../lib/clipboard";
import { useMobilePlatform, useStandalone } from "../../lib/pwa";
import type { AuthStatus, TerminalCommandGroup, TerminalCommandGroupList, TerminalSession, TerminalSessionList } from "../../lib/types";
import { Icon } from "../ui/icon";
import { ShellContext, type ShellInfo } from "../layout/shell-context";
import { PromptPad } from "../prompts/prompt-float";
import { InstallSteps } from "./install-steps";
import type { TerminalScreenHandle } from "./terminal-screen";

const TerminalScreen = dynamic(() => import("./terminal-screen"), { ssr: false });

const FONT_KEY = "hannishub_terminal_app_font";
const KEYS_KEY = "hannishub_terminal_app_keys";
const FONT_MIN = 12;
const FONT_MAX = 28;
const FONT_DEFAULT = 18;
const REFRESH_MS = 30_000;

type Panel = "switch" | "menu" | "text";
interface InstallPromptEvent extends Event { prompt: () => Promise<unknown> }

function errorText(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback;
}

/**
 * 单独调校的手机：按屏幕物理像素识别，与系统「显示大小」无关。
 * width 是界面按多宽来排版，越小界面越大；未列出的手机按 390 排版。
 */
const TUNED_PHONES = [{ short: 1200, long: 2608, width: 335 }];

function tunedWidth(): number | null {
  const { width, height } = window.screen;
  const ratio = window.devicePixelRatio;
  const near = (value: number, target: number) => Math.abs(value * ratio - target) <= target * 0.02;
  return TUNED_PHONES.find(item => near(Math.min(width, height), item.short) && near(Math.max(width, height), item.long))?.width ?? null;
}

/** 按手机屏幕短边换算的界面倍率：390px 宽为 1，更宽的手机等比放大；键盘弹出和横屏不影响结果 */
function uiScale(tuned = true): number {
  if (!navigator.maxTouchPoints) return 1;
  const { width, height } = window.screen;
  const own = tuned ? tunedWidth() : null;
  return own ? Math.min(width, height) / own : Math.min(1.4, Math.max(1, Math.min(width, height) / 390));
}

function defaultFontSize(): number {
  // 终端字号不跟随单机放大，否则每行字数太少
  return Math.min(FONT_MAX, Math.round(FONT_DEFAULT * uiScale(false)));
}

function readFontSize(): number {
  try {
    const value = Number(window.localStorage.getItem(FONT_KEY));
    return value >= FONT_MIN && value <= FONT_MAX ? value : defaultFontSize();
  } catch {
    return defaultFontSize();
  }
}

function readShowKeys(): boolean {
  try {
    return window.localStorage.getItem(KEYS_KEY) === "1";
  } catch {
    return false;
  }
}

/** 让应用始终等于可见区域：iOS 弹出键盘时不会压缩页面，需要跟随 visualViewport */
function useVisibleViewport() {
  useEffect(() => {
    const view = window.visualViewport;
    const root = document.documentElement;
    // iOS 主屏幕应用收起键盘后上报的高度和偏移可能残留，此时直接占满整屏
    const iosApp = (navigator as Navigator & { standalone?: boolean }).standalone === true;
    const update = () => {
      root.style.setProperty("--u", `${uiScale()}px`);
      // 安卓开启「桌面版网站」时忽略 viewport 声明，按 980px 宽排版再缩小显示，输入时还会自动放大局部。
      // 此时让应用贴合当前可见区域，并放大回手机宽度：无论浏览器缩放到多少都正好铺满
      const wide = !!view && !iosApp && navigator.maxTouchPoints > 0 && window.innerWidth > window.screen.width * 1.05;
      const zoom = wide ? view.width / window.screen.width : 1;
      root.style.setProperty("--tapp-zoom", String(zoom));
      root.style.setProperty("--tapp-left", `${wide ? view.offsetLeft / zoom : 0}px`);
      root.style.setProperty("--tapp-width", wide ? `${window.screen.width}px` : "100%");
      const height = (view?.height ?? window.innerHeight) / zoom;
      const fullHeight = wide ? window.innerHeight * window.screen.width / window.innerWidth : window.innerHeight;
      // 键盘已遮住底部横条时，不再为它留白
      const keyboard = fullHeight - height > 120;
      const full = iosApp && !keyboard;
      root.style.setProperty("--tapp-height", full ? "100vh" : `${height}px`);
      root.style.setProperty("--tapp-top", `${full ? 0 : (view?.offsetTop ?? 0) / zoom}px`);
      root.classList.toggle("tapp-keyboard", keyboard);
    };
    update();
    view?.addEventListener("resize", update);
    view?.addEventListener("scroll", update);
    window.addEventListener("resize", update);
    return () => {
      view?.removeEventListener("resize", update);
      view?.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
      root.classList.remove("tapp-keyboard");
    };
  }, []);
}

/** 安卓返回键 / 边缘返回手势：先关面板，再回列表，最后才退出应用 */
function useBackGuard(depth: number, onBack: () => void) {
  const guarded = useRef(false);
  const ignoreNext = useRef(false);
  const latest = useRef(onBack);
  useEffect(() => { latest.current = onBack; }, [onBack]);
  useEffect(() => {
    const onPop = () => {
      if (ignoreNext.current) { ignoreNext.current = false; return; }
      if (!guarded.current) return;
      guarded.current = false;
      latest.current();
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  useEffect(() => {
    if (depth > 0 && !guarded.current) {
      guarded.current = true;
      window.history.pushState({}, "");
    } else if (depth === 0 && guarded.current) {
      guarded.current = false;
      ignoreNext.current = true;
      window.history.back();
    }
  }, [depth]);
}

export function TerminalApp() {
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [error, setError] = useState("");
  useVisibleViewport();

  const load = useCallback(async () => {
    try {
      setAuth(await apiFetch<AuthStatus>("/api/auth/status"));
      setError("");
    } catch (reason) {
      setError(errorText(reason, "无法连接 HannisHub"));
    }
  }, []);

  useEffect(() => {
    const first = window.setTimeout(() => void load(), 0);
    const expired = () => setAuth(current => current && { ...current, authenticated: false });
    window.addEventListener("hannishub:unauthorized", expired);
    return () => {
      window.clearTimeout(first);
      window.removeEventListener("hannishub:unauthorized", expired);
    };
  }, [load]);

  async function logout() {
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } catch (reason) {
      window.alert(errorText(reason, "退出失败"));
    }
    await load();
  }

  let content: ReactNode;
  if (!auth) {
    content = (
      <div className="tapp-center">
        <p role="status">{error || "正在连接…"}</p>
        {error ? <button type="button" className="tapp-button" onClick={() => void load()}>重试</button> : null}
      </div>
    );
  } else if (!auth.authenticated) {
    content = <Login configured={auth.configured} onDone={load} />;
  } else if (!auth.terminal) {
    content = (
      <div className="tapp-center">
        <p>账号 {auth.username} 没有终端权限。</p>
        <button type="button" className="tapp-button" onClick={() => void logout()}>换个账号</button>
      </div>
    );
  } else {
    // 提示词编辑区按账号角色决定是否显示语音与归档
    const shell: ShellInfo = {
      username: auth.username ?? "", admin: auth.role === "admin", permissions: auth.terminal_permissions,
      role: auth.role ?? null, immersive: true, logout,
    };
    content = <ShellContext.Provider value={shell}><Workspace key={auth.username} admin={shell.admin} onLogout={logout} /></ShellContext.Provider>;
  }
  return <main className="tapp">{content}</main>;
}

function Login({ configured, onDone }: { configured: boolean; onDone: () => Promise<void> }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await apiFetch("/api/auth/login", { method: "POST", body: jsonBody({ username, password }) });
      await onDone();
    } catch (reason) {
      setError(errorText(reason, "登录失败"));
    }
    setBusy(false);
  }

  return (
    <div className="tapp-scroll">
      <form className="tapp-login" onSubmit={submit}>
        <img src="/apps/terminal/icon-192.png" alt="" width={64} height={64} />
        <h1>登录掌上终端</h1>
        {configured ? null : <p>还没有管理员账号，请先在电脑上打开 HannisHub 完成初始化。</p>}
        <label>用户名<input required value={username} onChange={event => setUsername(event.target.value)} autoComplete="username" autoCapitalize="none" autoCorrect="off" /></label>
        <label>密码<input required type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="current-password" /></label>
        {error ? <p className="tapp-error" role="alert">{error}</p> : null}
        <button type="submit" className="tapp-button is-primary" disabled={busy || !configured}>{busy ? "正在登录…" : "登录"}</button>
      </form>
      <InstallHint />
    </div>
  );
}

/** 仅在手机浏览器中显示；从桌面图标打开后不再出现 */
function InstallHint() {
  const platform = useMobilePlatform();
  const standalone = useStandalone();
  const [prompt, setPrompt] = useState<InstallPromptEvent | null>(null);
  useEffect(() => {
    const onPrompt = (event: Event) => {
      event.preventDefault();
      setPrompt(event as InstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", onPrompt);
    return () => window.removeEventListener("beforeinstallprompt", onPrompt);
  }, []);
  if (standalone || platform === "desktop") return null;
  return (
    <section className="tapp-install">
      <h2>安装到手机桌面</h2>
      {prompt
        ? <button type="button" className="tapp-button" onClick={() => { void prompt.prompt(); setPrompt(null); }}>安装</button>
        : <InstallSteps platform={platform} />}
    </section>
  );
}

function Workspace({ admin, onLogout }: { admin: boolean; onLogout: () => Promise<void> }) {
  const [sessions, setSessions] = useState<TerminalSession[] | null>(null);
  const [groups, setGroups] = useState<TerminalCommandGroup[]>([]);
  const [currentId, setCurrentId] = useState<string | null>(null);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [connected, setConnected] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fontSize, setFontSize] = useState(readFontSize);
  const [snapshot, setSnapshot] = useState("");
  const [showKeys, setShowKeys] = useState(readShowKeys);
  const handle = useRef<TerminalScreenHandle | null>(null);

  const current = sessions?.find(item => item.id === currentId) ?? null;

  useBackGuard(Number(!!currentId) + Number(!!panel), () => {
    if (panel) setPanel(null);
    else setCurrentId(null);
  });

  const refresh = useCallback(async () => {
    if (document.hidden) return;
    try {
      const [sessionData, commandData] = await Promise.all([
        apiFetch<TerminalSessionList>(`${API_PATHS.terminal}/sessions`),
        apiFetch<TerminalCommandGroupList>(`${API_PATHS.terminal}/commands`),
      ]);
      setSessions(sessionData.sessions);
      setGroups(commandData.commands);
      setError("");
    } catch (reason) {
      setError(errorText(reason, "无法读取终端列表"));
    }
  }, []);

  useEffect(() => {
    const first = window.setTimeout(() => void refresh(), 0);
    const timer = window.setInterval(() => void refresh(), REFRESH_MS);
    const onVisible = () => void refresh();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refresh]);

  // 手机上已看到该终端，取消它尚未发出的提醒邮件
  useEffect(() => {
    if (!admin || !currentId) return;
    const ack = () => {
      if (document.hidden) return;
      void apiFetch(`${API_PATHS.terminalNotify}/ack`, { method: "POST", body: jsonBody({ session_id: currentId }) }).catch(() => {});
    };
    ack();
    document.addEventListener("visibilitychange", ack);
    return () => document.removeEventListener("visibilitychange", ack);
  }, [admin, currentId]);

  function open(id: string) {
    if (id !== currentId) setConnected(false);
    setCurrentId(id);
    setPanel(null);
    setError("");
  }

  /** 新建终端；传入命令组时由后端新建并依次执行 */
  async function create(group?: TerminalCommandGroup) {
    setBusy(true);
    setError("");
    try {
      const path = group ? `/commands/${encodeURIComponent(group.id)}/run` : "/sessions";
      const data = await apiFetch<{ session: TerminalSession }>(`${API_PATHS.terminal}${path}`, { method: "POST", body: jsonBody({}) });
      setSessions(list => [...(list ?? []).filter(item => item.id !== data.session.id), data.session]);
      open(data.session.id);
    } catch (reason) {
      setPanel(null);
      setError(errorText(reason, "新建终端失败"));
    }
    setBusy(false);
  }

  async function rename() {
    if (!current) return;
    const title = window.prompt("终端名称", current.title)?.trim();
    setPanel(null);
    if (!title || title === current.title) return;
    try {
      await apiFetch(`${API_PATHS.terminal}/sessions/${encodeURIComponent(current.id)}`, { method: "PATCH", body: jsonBody({ title }) });
      await refresh();
    } catch (reason) {
      setError(errorText(reason, "重命名失败"));
    }
  }

  async function closeSession() {
    if (!current || !window.confirm(`关闭「${current.title}」？里面正在运行的任务会结束。`)) return;
    try {
      await apiFetch(`${API_PATHS.terminal}/sessions/${encodeURIComponent(current.id)}`, { method: "DELETE" });
      setSessions(list => (list ?? []).filter(item => item.id !== current.id));
      setCurrentId(null);
    } catch (reason) {
      setError(errorText(reason, "关闭失败"));
    }
    setPanel(null);
  }

  function changeFont(step: number) {
    const next = Math.min(FONT_MAX, Math.max(FONT_MIN, fontSize + step));
    setFontSize(next);
    try {
      window.localStorage.setItem(FONT_KEY, String(next));
    } catch {
      return;
    }
  }

  function toggleKeys() {
    const next = !showKeys;
    setShowKeys(next);
    setPanel(null);
    try {
      window.localStorage.setItem(KEYS_KEY, next ? "1" : "0");
    } catch {
      return;
    }
  }

  function sendPrompt(text: string) {
    // 与电脑端一致：合并为单行，避免换行提前触发提交
    handle.current?.paste(singleLinePromptText(text), true);
  }

  async function pasteClipboard() {
    setPanel(null);
    try {
      const text = await navigator.clipboard.readText();
      if (text) handle.current?.paste(text);
    } catch {
      setError("浏览器不允许读取剪贴板，请长按底部输入框粘贴");
    }
  }

  const onHandle = useCallback((value: TerminalScreenHandle | null) => { handle.current = value; }, []);
  const onEnded = useCallback((message: string) => {
    setCurrentId(null);
    setPanel(null);
    setError(message);
    void refresh();
  }, [refresh]);

  const sessionList = (
    <ul className="tapp-list">
      {(sessions ?? []).map(item => (
        <li key={item.id}>
          <button type="button" aria-current={item.id === currentId || undefined} onClick={() => open(item.id)}>
            <Icon name="terminal" />
            <span><strong>{item.title}</strong>{item.id !== currentId && item.clients > 0 ? <small>其他设备正打开着，接入后会改成手机宽度</small> : null}</span>
          </button>
        </li>
      ))}
    </ul>
  );
  const commandList = groups.length ? (
    <>
      <h2>命令组（在新终端里运行）</h2>
      <ul className="tapp-list">
        {groups.map(group => (
          <li key={group.id}><button type="button" disabled={busy} onClick={() => void create(group)}><Icon name="code" /><span><strong>{group.name}</strong></span></button></li>
        ))}
      </ul>
    </>
  ) : null;

  return (
    <>
      {currentId ? (
        <header className="tapp-bar">
          <button type="button" aria-label="返回终端列表" onClick={() => { setPanel(null); setCurrentId(null); }}><Icon name="chevronDown" className="tapp-back" /></button>
          <button type="button" className="tapp-title" onClick={() => setPanel("switch")} aria-label={`切换终端，当前 ${current?.title ?? ""}`}>
            <strong>{current?.title ?? "终端"}</strong>{connected ? <Icon name="chevronDown" /> : <small>正在连接…</small>}
          </button>
          <button type="button" aria-label="新建终端" disabled={busy} onClick={() => void create()}><Icon name="plus" /></button>
          <button type="button" aria-label="更多操作" onClick={() => setPanel("menu")}><Icon name="menu" /></button>
        </header>
      ) : null}
      {error ? <p className="tapp-error is-bar" role="alert">{error}<button type="button" aria-label="关闭提示" onClick={() => setError("")}><Icon name="close" /></button></p> : null}

      {currentId ? (
        <TerminalScreen
          key={currentId}
          sessionId={currentId}
          fontSize={fontSize}
          onStatus={setConnected}
          onEnded={onEnded}
          onHandle={onHandle}
          showKeys={showKeys}
          onPaste={() => void pasteClipboard()}
        />
      ) : (
        <div className="tapp-scroll">
          <div className="tapp-home">
            <h1>掌上终端</h1>
            <button type="button" className="tapp-button is-primary" disabled={busy} onClick={() => void create()}>{busy ? "正在新建…" : "新建终端"}</button>
            {sessions === null ? <p role="status">正在读取…</p> : sessions.length ? <><h2>接入已有终端</h2>{sessionList}</> : <p>现在没有打开的终端。</p>}
            {commandList}
            <button type="button" className="tapp-button is-quiet" onClick={() => void onLogout()}>退出登录</button>
            <p className="tapp-device">屏幕 {window.screen.width}×{window.screen.height}，页面宽 {window.innerWidth}，像素比 {Math.round(window.devicePixelRatio * 100) / 100}</p>
          </div>
          <InstallHint />
        </div>
      )}

      {currentId && panel === "switch" ? <Sheet title="切换终端" onClose={() => setPanel(null)}>{sessionList}{commandList}</Sheet> : null}
      {currentId && panel === "menu" ? (
        <Sheet title={current?.title ?? "终端"} onClose={() => setPanel(null)}>
          <div className="tapp-font">
            <span>字号 {fontSize}</span>
            <button type="button" aria-label="减小字号" disabled={fontSize <= FONT_MIN} onClick={() => changeFont(-1)}>A−</button>
            <button type="button" aria-label="增大字号" disabled={fontSize >= FONT_MAX} onClick={() => changeFont(1)}>A+</button>
          </div>
          <ul className="tapp-list">
            <li><button type="button" onClick={() => void pasteClipboard()}><Icon name="attach" /><span><strong>粘贴</strong></span></button></li>
            <li><button type="button" onClick={() => { setSnapshot(handle.current?.text() ?? ""); setPanel("text"); }}><Icon name="file" /><span><strong>选择和复制文字</strong></span></button></li>
            <li><button type="button" onClick={toggleKeys}><Icon name="terminal" /><span><strong>{showKeys ? "隐藏按键栏" : "显示按键栏"}</strong><small>Esc、Tab、Ctrl、^C、↑↓</small></span></button></li>
            <li><button type="button" onClick={() => void rename()}><Icon name="prompts" /><span><strong>重命名</strong></span></button></li>
            <li><button type="button" className="is-danger" onClick={() => void closeSession()}><Icon name="close" /><span><strong>关闭终端</strong></span></button></li>
          </ul>
        </Sheet>
      ) : null}
      {currentId ? (
        <section className="tapp-dock" aria-label="提示词输入">
          <PromptPad bar extraAction={{ label: "发送", title: "发送到当前终端并回车", disabled: !connected, clearAfterRun: true, primary: true, onRun: sendPrompt }} />
        </section>
      ) : null}
      {currentId && panel === "text" ? <TextSheet text={snapshot} onClose={() => setPanel(null)} /> : null}
    </>
  );
}

function TextSheet({ text, onClose }: { text: string; onClose: () => void }) {
  const [message, setMessage] = useState("");
  const box = useRef<HTMLPreElement>(null);
  // 最新输出在末尾，打开时直接滚到底
  useEffect(() => { if (box.current) box.current.scrollTop = box.current.scrollHeight; }, []);
  return (
    <Sheet title="长按选择文字" onClose={onClose}>
      <pre className="tapp-text" ref={box}>{text || "终端里还没有内容"}</pre>
      <div className="tapp-actions">
        <span role="status">{message}</span>
        <button type="button" className="tapp-button" disabled={!text} onClick={() => void copyToClipboard(text).then(ok => setMessage(ok ? "已复制" : "复制失败"))}>复制全部</button>
      </div>
    </Sheet>
  );
}

function Sheet({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  return (
    <div className="tapp-overlay" onClick={onClose}>
      <section className="tapp-sheet" role="dialog" aria-modal="true" aria-label={title} onClick={event => event.stopPropagation()}>
        <header><h2>{title}</h2><button type="button" aria-label="关闭" onClick={onClose}><Icon name="close" /></button></header>
        {children}
      </section>
    </div>
  );
}
