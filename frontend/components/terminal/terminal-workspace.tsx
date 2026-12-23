"use client";

import dynamic from "next/dynamic";
import { createPortal } from "react-dom";
import { Fragment, useCallback, useEffect, useRef, useState, type CSSProperties, type DragEvent as ReactDragEvent, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { singleLinePromptText } from "../../lib/clipboard";
import { TERMINAL_TASK_EVENT, type TerminalTaskNoticeDetail } from "../../lib/online-notice-events";
import {
  ASYMMETRIC_PRESETS,
  MAX_COLS,
  MAX_ROWS,
  PROMPT_TAB,
  SPLITTER_PX,
  TABBAR_PX,
  activateTab,
  addTab,
  applyColRows,
  dockDocs,
  dockPrompt,
  focusGroup,
  gridTemplate,
  groupCell,
  groupOfTab,
  isDocsTab,
  isPanelTab,
  isUniformLayout,
  layoutLabel,
  listDocsTabs,
  loadLayout,
  moveTab,
  neighborGroup,
  reconcileLayout,
  removeTab,
  resetSizes,
  resizeGrid,
  saveLayout,
  splitSizes,
  undockDocs,
  undockPrompt,
  type AsymmetricPreset,
  type TerminalLayout,
} from "../../lib/terminal-layout";
import type { TerminalCommandGroup, TerminalCommandGroupList, TerminalSession, TerminalSessionList } from "../../lib/types";
import { PromptFloat, PromptPad } from "../prompts/prompt-float";
import { Icon } from "../ui/icon";
import { Button } from "../ui/primitives";
import { useShell } from "../layout/shell-context";
import type { TerminalEndReason } from "./terminal-view";
import { TerminalGuide } from "./terminal-guide";

/** 本地会话：expiresAt 为按服务端剩余秒数换算的本地释放时刻（毫秒）；null 表示长期保留不自动释放 */
type LocalSession = TerminalSession & { expiresAt: number | null };

function withDeadline(session: TerminalSession): LocalSession {
  return { ...session, expiresAt: session.expires_in != null ? Date.now() + session.expires_in * 1000 : null };
}

const TerminalView = dynamic(() => import("./terminal-view"), { ssr: false });
const DocumentViewer = dynamic(() => import("../file-manager/document-viewer").then(mod => mod.DocumentViewer), { ssr: false });

const LIST_REFRESH_MS = 30_000;
/** 拖动标签时使用的自定义 MIME，避免把外部拖入的文件 / 文本当成标签 */
const TAB_MIME = "application/x-hannishub-terminal-tab";
// 触摸拖动：按住超过该时长进入拖动；手指先移动超过 slop 则视为滑动标签栏，不进入拖动
const TOUCH_DRAG_DELAY_MS = 250;
const TOUCH_DRAG_SLOP_PX = 10;
// 拖动期间阻止浏览器把手指移动解释为平移页面或标签栏
function blockTouchPan(event: TouchEvent) {
  if (event.cancelable) event.preventDefault();
}
interface TouchTabDrag {
  id: string;
  pointerId: number;
  el: HTMLElement;
  startX: number;
  startY: number;
  dragging: boolean;
  timer: number | undefined;
}

const END_NOTICE: Record<TerminalEndReason, string> = {
  exit: "已退出",
  released: "已被释放",
  closed: "已在其他页面关闭",
  missing: "已不存在（可能 Hub 已重启）",
  forbidden: "无权访问",
};

function formatRemaining(seconds: number): string {
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)} 小时 ${Math.floor((seconds % 3600) / 60)} 分`;
  if (seconds >= 60) return `${Math.floor(seconds / 60)} 分钟`;
  return `${Math.max(0, Math.floor(seconds))} 秒`;
}

function commandsFromText(value: string): string[] {
  return value.split(/\r?\n/).map(item => item.trim()).filter(Boolean);
}

interface FloatingPoint { x: number; y: number }

/** 拖放落点提示：放到某组某标签前 / 后，targetId 为 null 表示放到该组末尾 */
interface DropHint { group: number; targetId: string | null; after: boolean }

/** 分隔条拖动状态：kind 为 col 时调整第 index 与 index + 1 列 */
interface SplitDrag { kind: "col" | "row"; index: number; pointerId: number }

/** 布局选择器：3 × 2 规整网格框选 + 常用非对称三屏/多屏预设 */
function LayoutPicker({
  layout,
  onPick,
  onPickPreset,
  onReset,
}: {
  layout: TerminalLayout;
  onPick: (cols: number, rows: number) => void;
  onPickPreset: (preset: AsymmetricPreset) => void;
  onReset: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [hover, setHover] = useState<{ cols: number; rows: number } | null>(null);
  const [hoverPreset, setHoverPreset] = useState<AsymmetricPreset | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const uniform = isUniformLayout(layout);
  const preview = hover ?? { cols: layout.cols, rows: layout.rows };

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      if (rootRef.current && event.target instanceof Node && !rootRef.current.contains(event.target)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") setOpen(false); };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function isPresetActive(preset: AsymmetricPreset): boolean {
    return (
      layout.colRows.length === preset.colRows.length
      && preset.colRows.every((r, index) => layout.colRows[index] === r)
    );
  }

  return (
    <div className="terminal-layout-picker" ref={rootRef}>
      <button
        type="button"
        className="terminal-command-manage terminal-layout-button"
        aria-expanded={open}
        aria-haspopup="dialog"
        title="分组布局：3 × 2 规整网格或左 2 右 1 等非对称预设"
        onClick={() => { setOpen(value => !value); setHover(null); setHoverPreset(null); }}
      >
        <Icon name="layout" />
        {layoutLabel(layout)}
      </button>
      {open ? (
        <div className="terminal-layout-popover" role="dialog" aria-label="选择分组布局">
          <div className="terminal-layout-grid" onPointerLeave={() => setHover(null)} style={{ gridTemplateColumns: `repeat(${MAX_COLS}, 1fr)` }}>
            {Array.from({ length: MAX_ROWS }, (_, row) => Array.from({ length: MAX_COLS }, (_, col) => {
              const lit = (hover ? true : uniform) && col < preview.cols && row < preview.rows;
              return (
                <button
                  type="button"
                  key={`${col}-${row}`}
                  className={`terminal-layout-cell${lit ? " is-lit" : ""}`}
                  aria-label={`横向 ${col + 1} 组，竖向 ${row + 1} 组`}
                  onPointerEnter={() => { setHover({ cols: col + 1, rows: row + 1 }); setHoverPreset(null); }}
                  onFocus={() => { setHover({ cols: col + 1, rows: row + 1 }); setHoverPreset(null); }}
                  onClick={() => { onPick(col + 1, row + 1); setOpen(false); }}
                />
              );
            }))}
          </div>
          <div className="terminal-layout-presets" onPointerLeave={() => setHoverPreset(null)}>
            {ASYMMETRIC_PRESETS.map(preset => (
              <button
                key={preset.id}
                type="button"
                className={`terminal-layout-preset${isPresetActive(preset) ? " is-active" : ""}`}
                title={preset.label}
                aria-label={preset.label}
                onPointerEnter={() => { setHoverPreset(preset); setHover(null); }}
                onFocus={() => { setHoverPreset(preset); setHover(null); }}
                onClick={() => { onPickPreset(preset); setOpen(false); }}
              >
                <span
                  className="terminal-layout-preset-icon"
                  style={{ gridTemplateColumns: `repeat(${preset.colRows.length}, 1fr)` }}
                  aria-hidden="true"
                >
                  {preset.colRows.map((rowsInCol, colIdx) => (
                    <span key={colIdx} className="terminal-layout-preset-col">
                      {Array.from({ length: rowsInCol }, (_, rIdx) => (
                        <span key={rIdx} className="terminal-layout-preset-box" />
                      ))}
                    </span>
                  ))}
                </span>
                <span className="terminal-layout-preset-name">{preset.shortLabel}</span>
              </button>
            ))}
          </div>
          <p className="terminal-layout-caption">
            {hoverPreset
              ? hoverPreset.label
              : hover || uniform
                ? `横向 ${preview.cols} 组 × 竖向 ${preview.rows} 组`
                : `当前：${layoutLabel(layout)}`}
            <span>缩减时多出的标签并入相邻分组</span>
          </p>
          <button type="button" className="terminal-layout-reset" onClick={() => { onReset(); setOpen(false); }}>均分各组尺寸</button>
        </div>
      ) : null}
    </div>
  );
}

export function TerminalWorkspace() {
  const [sessions, setSessions] = useState<LocalSession[]>([]);
  const [layout, setLayout] = useState<TerminalLayout | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [connected, setConnected] = useState<Record<string, boolean>>({});
  const [selectionModes, setSelectionModes] = useState<Record<string, boolean>>({});
  const [editing, setEditing] = useState<{ id: string; value: string } | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [timeoutSeconds, setTimeoutSeconds] = useState(0);
  const [now, setNow] = useState(0);
  const [commandGroups, setCommandGroups] = useState<TerminalCommandGroup[]>([]);
  const [commandsLoaded, setCommandsLoaded] = useState(false);
  const [commandError, setCommandError] = useState("");
  const [commandDialogOpen, setCommandDialogOpen] = useState(false);
  const [commandEditingId, setCommandEditingId] = useState<string | null>(null);
  const [commandName, setCommandName] = useState("");
  const [commandText, setCommandText] = useState("");
  const [commandSaving, setCommandSaving] = useState(false);
  const [commandFormError, setCommandFormError] = useState("");
  const [managerOpen, setManagerOpen] = useState(false);
  const [runningCommandId, setRunningCommandId] = useState<string | null>(null);
  const [floatPosition, setFloatPosition] = useState<FloatingPoint | null>(null);
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dropHint, setDropHint] = useState<DropHint | null>(null);
  const [splitDrag, setSplitDrag] = useState<SplitDrag | null>(null);
  const [lastTerminalId, setLastTerminalId] = useState<string | null>(null);
  const [taskAlerts, setTaskAlerts] = useState<Record<string, { event: "completed" | "attention"; summary: string }>>({});
  const [docsTitles, setDocsTitles] = useState<Record<string, string>>({});
  const layoutRef = useRef<TerminalLayout | null>(null);
  const sessionsRef = useRef<LocalSession[]>([]);
  const gridRef = useRef<HTMLDivElement | null>(null);
  const pasteFns = useRef(new Map<string, (text: string) => void>());
  const floatDragRef = useRef<{ startX: number; startY: number; originX: number; originY: number } | null>(null);
  // 触摸设备长按标签后拖动：移动端不触发 HTML5 拖放，改用指针事件
  const touchTabRef = useRef<TouchTabDrag | null>(null);
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);
  useEffect(() => {
    layoutRef.current = layout;
  }, [layout]);

  // 终端任务通知只发给管理员，终端账号不调用确认接口
  const notifyEnabled = useShell()?.role !== "terminal";
  const ackTerminalNotify = useCallback((sessionId: string) => {
    if (!notifyEnabled || !sessionId || isPanelTab(sessionId)) return;
    void apiFetch(`${API_PATHS.terminalNotify}/ack`, {
      method: "POST",
      body: jsonBody({ session_id: sessionId }),
    }).catch(() => {});
  }, [notifyEnabled]);

  // 监听全局终端任务完成/待确认事件，为后台标签页打上未读状态标记；若正盯着当前终端则直接确认已读
  useEffect(() => {
    const onTaskEvent = (event: Event) => {
      const detail = (event as CustomEvent<TerminalTaskNoticeDetail>).detail;
      if (!detail || !detail.session_id) return;
      const cur = layoutRef.current;
      const focusedActive = cur?.groups[cur.focused]?.active;
      const focused = !document.hidden && document.hasFocus();
      if (focused && focusedActive === detail.session_id) {
        ackTerminalNotify(detail.session_id);
        return;
      }
      setTaskAlerts(prev => ({
        ...prev,
        [detail.session_id]: {
          event: detail.event === "attention" ? "attention" : "completed",
          summary: detail.body || detail.title || "任务已完成",
        },
      }));
    };
    window.addEventListener(TERMINAL_TASK_EVENT, onTaskEvent);
    return () => window.removeEventListener(TERMINAL_TASK_EVENT, onTaskEvent);
  }, [ackTerminalNotify]);

  // 切换焦点到某个有提醒标记的标签页，或窗口重新获得焦点时，自动消除当前聚焦标签页的圆点并取消待发邮件
  const activeAlertTabId = layout?.groups[layout.focused]?.active ?? null;
  useEffect(() => {
    if (!activeAlertTabId || isPanelTab(activeAlertTabId)) return;
    const clearIfFocused = () => {
      if (document.hidden || !document.hasFocus()) return;
      setTaskAlerts(prev => {
        if (!(activeAlertTabId in prev)) return prev;
        ackTerminalNotify(activeAlertTabId);
        const next = { ...prev };
        delete next[activeAlertTabId];
        return next;
      });
    };
    clearIfFocused();
    window.addEventListener("focus", clearIfFocused);
    document.addEventListener("visibilitychange", clearIfFocused);
    return () => {
      window.removeEventListener("focus", clearIfFocused);
      document.removeEventListener("visibilitychange", clearIfFocused);
    };
  }, [activeAlertTabId, ackTerminalNotify]);

  // 布局仅保存在本机浏览器
  useEffect(() => {
    if (layout) saveLayout(layout);
  }, [layout]);

  const updateLayout = useCallback((change: (current: TerminalLayout) => TerminalLayout) => {
    setLayout(current => (current ? change(current) : current));
  }, []);

  // 点击通知跳转 /terminal?session=<id> 时自动切换到目标终端
  useEffect(() => {
    if (!loaded || !layout || typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const targetId = params.get("session");
    if (!targetId) return;
    if (!sessions.some(item => item.id === targetId)) return;
    updateLayout(current => activateTab(current, targetId));
    setTaskAlerts(prev => {
      if (!(targetId in prev)) return prev;
      const next = { ...prev };
      delete next[targetId];
      return next;
    });
    params.delete("session");
    const nextQuery = params.toString();
    window.history.replaceState(null, "", `${window.location.pathname}${nextQuery ? `?${nextQuery}` : ""}`);
  }, [loaded, layout, sessions, updateLayout]);

  const refresh = useCallback(async () => {
    try {
      const data = await apiFetch<TerminalSessionList>(`${API_PATHS.terminal}/sessions`);
      setNow(Date.now());
      const incoming = data.sessions.map(withDeadline);
      setSessions(incoming);
      setLayout(current => reconcileLayout(current ?? loadLayout(), incoming.map(item => item.id)));
      setTimeoutSeconds(data.idle_timeout_seconds);
      setError("");
    } catch (reason) {
      setLayout(current => current ?? loadLayout());
      setError(reason instanceof Error ? reason.message : "无法读取终端列表");
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    // 首次载入与定时刷新：同步其他页面/设备上新建或关闭的终端与剩余时间
    const first = window.setTimeout(() => void refresh(), 0);
    const timer = window.setInterval(() => void refresh(), LIST_REFRESH_MS);
    const clock = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(timer);
      window.clearInterval(clock);
    };
  }, [refresh]);

  const refreshCommands = useCallback(async () => {
    try {
      const data = await apiFetch<TerminalCommandGroupList>(`${API_PATHS.terminal}/commands`);
      setCommandGroups(data.commands);
      setCommandError("");
    } catch (reason) {
      setCommandError(reason instanceof Error ? reason.message : "无法读取命令组");
    } finally {
      setCommandsLoaded(true);
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => void refreshCommands(), 0);
    const interval = window.setInterval(() => void refreshCommands(), LIST_REFRESH_MS);
    return () => {
      window.clearTimeout(timer);
      window.clearInterval(interval);
    };
  }, [refreshCommands]);

  /** 新会话加入列表，并放进指定分组（默认当前聚焦分组）后激活 */
  function adoptSession(session: TerminalSession, groupIndex?: number) {
    const local = withDeadline(session);
    setSessions(current => [...current.filter(item => item.id !== local.id), local]);
    if (local.expiresAt !== null && session.expires_in !== null) {
      setNow(local.expiresAt - session.expires_in * 1000);
    }
    updateLayout(current => addTab(current, local.id, groupIndex ?? current.focused));
    setLastTerminalId(local.id);
  }

  async function createSession(groupIndex?: number) {
    setCreating(true);
    setNotice("");
    try {
      const data = await apiFetch<{ session: TerminalSession }>(`${API_PATHS.terminal}/sessions`, { method: "POST", body: jsonBody({}) });
      adoptSession(data.session, groupIndex);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "新建终端失败");
    } finally {
      setCreating(false);
    }
  }

  function openCommandDialog(group?: TerminalCommandGroup) {
    ensureFloatPosition();
    setManagerOpen(false);
    setCommandDialogOpen(true);
    setCommandEditingId(group?.id ?? null);
    setCommandName(group?.name ?? "");
    setCommandText(group?.commands.join("\n") ?? "");
    setCommandFormError("");
  }

  function closeCommandDialog() {
    setCommandDialogOpen(false);
  }

  function ensureFloatPosition() {
    setFloatPosition(current => current ?? {
      x: Math.max(8, window.innerWidth - Math.min(560, window.innerWidth - 16) - 32),
      y: 84,
    });
  }

  function onFloatPointerDown(event: ReactPointerEvent<HTMLElement>) {
    if (!floatPosition || event.button !== 0 || event.target instanceof Element && event.target.closest("button")) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    floatDragRef.current = { startX: event.clientX, startY: event.clientY, originX: floatPosition.x, originY: floatPosition.y };
  }

  function onFloatPointerMove(event: ReactPointerEvent<HTMLElement>) {
    const drag = floatDragRef.current;
    if (!drag) return;
    const width = Math.min(560, window.innerWidth - 16);
    setFloatPosition({
      x: Math.min(Math.max(drag.originX + event.clientX - drag.startX, 8), Math.max(8, window.innerWidth - width - 8)),
      y: Math.min(Math.max(drag.originY + event.clientY - drag.startY, 8), Math.max(8, window.innerHeight - 96)),
    });
  }

  function onFloatPointerUp(event: ReactPointerEvent<HTMLElement>) {
    if (floatDragRef.current) event.currentTarget.releasePointerCapture(event.pointerId);
    floatDragRef.current = null;
  }

  async function saveCommandGroup() {
    const name = commandName.trim();
    const commands = commandsFromText(commandText);
    if (!name) {
      setCommandFormError("请填写命令组名称");
      return;
    }
    if (!commands.length) {
      setCommandFormError("至少填写一条命令");
      return;
    }
    setCommandSaving(true);
    setCommandFormError("");
    try {
      const path = commandEditingId
        ? `${API_PATHS.terminal}/commands/${encodeURIComponent(commandEditingId)}`
        : `${API_PATHS.terminal}/commands`;
      const data = await apiFetch<{ command: TerminalCommandGroup }>(path, {
        method: commandEditingId ? "PATCH" : "POST",
        body: jsonBody({ name, commands }),
      });
      setCommandGroups(current => {
        if (!commandEditingId) return [...current, data.command];
        return current.map(item => (item.id === commandEditingId ? data.command : item));
      });
      setCommandDialogOpen(false);
      setNotice(`已保存命令组「${data.command.name}」`);
    } catch (reason) {
      setCommandFormError(reason instanceof Error ? reason.message : "保存命令组失败");
    } finally {
      setCommandSaving(false);
    }
  }

  async function deleteCommandGroup(group: TerminalCommandGroup) {
    if (!window.confirm(`删除命令组「${group.name}」？`)) return;
    try {
      await apiFetch(`${API_PATHS.terminal}/commands/${encodeURIComponent(group.id)}`, { method: "DELETE" });
      setCommandGroups(current => current.filter(item => item.id !== group.id));
      if (commandEditingId === group.id) closeCommandDialog();
    } catch (reason) {
      setCommandError(reason instanceof Error ? reason.message : "删除命令组失败");
    }
  }

  async function runCommandGroup(group: TerminalCommandGroup) {
    setRunningCommandId(group.id);
    setNotice("");
    try {
      const data = await apiFetch<{ session: TerminalSession }>(
        `${API_PATHS.terminal}/commands/${encodeURIComponent(group.id)}/run`,
        { method: "POST" },
      );
      adoptSession(data.session);
      setError("");
      setNotice("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "执行命令组失败");
    } finally {
      setRunningCommandId(null);
    }
  }

  const removeLocal = useCallback((id: string) => {
    const next = sessionsRef.current.filter(item => item.id !== id);
    sessionsRef.current = next;
    setSessions(next);
    updateLayout(current => removeTab(current, id));
  }, [updateLayout]);

  async function closeSession(session: LocalSession) {
    if (!window.confirm(`关闭「${session.title}」？其中正在运行的程序会被结束。`)) return;
    try {
      await apiFetch(`${API_PATHS.terminal}/sessions/${encodeURIComponent(session.id)}`, { method: "DELETE" });
    } catch {
      // 已不存在时同样从列表移除
    }
    removeLocal(session.id);
  }

  const onEnded = useCallback((id: string, reason: TerminalEndReason) => {
    const session = sessionsRef.current.find(item => item.id === id);
    if (session && reason !== "closed") setNotice(`「${session.title}」${END_NOTICE[reason]}`);
    removeLocal(id);
  }, [removeLocal]);

  const onActivity = useCallback((id: string) => {
    if (timeoutSeconds <= 0) return;
    // 本地估算：有输入即视为重新计时，定时刷新时以服务端为准
    const deadline = Date.now() + timeoutSeconds * 1000;
    setSessions(current => current.map(item => (item.id === id && item.expiresAt !== null && item.expiresAt < deadline - 60_000 ? { ...item, expiresAt: deadline } : item)));
  }, [timeoutSeconds]);

  const onStatus = useCallback((id: string, value: boolean) => {
    setConnected(current => (current[id] === value ? current : { ...current, [id]: value }));
  }, []);

  const registerPaste = useCallback((id: string, paste: ((text: string) => void) | null) => {
    if (paste) pasteFns.current.set(id, paste);
    else pasteFns.current.delete(id);
  }, []);

  async function commitRename() {
    if (!editing) return;
    const { id, value } = editing;
    setEditing(null);
    const title = value.trim();
    if (!title || sessions.find(item => item.id === id)?.title === title) return;
    try {
      const data = await apiFetch<{ session: TerminalSession }>(`${API_PATHS.terminal}/sessions/${encodeURIComponent(id)}`, { method: "PATCH", body: jsonBody({ title }) });
      setSessions(current => current.map(item => (item.id === id ? { ...item, title: data.session.title } : item)));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重命名失败");
    }
  }

  function onRenameKey(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter") void commitRename();
    if (event.key === "Escape") setEditing(null);
  }

  function selectTab(id: string) {
    updateLayout(current => activateTab(current, id));
    if (!isPanelTab(id)) setLastTerminalId(id);
  }

  // ---- 标签拖放：同组排序、跨组移动、拖到分组内容区放到末尾 ----

  function isTabDrag(event: ReactDragEvent) {
    return draggingId !== null && event.dataTransfer.types.includes(TAB_MIME);
  }

  function onTabDragStart(event: ReactDragEvent<HTMLElement>, id: string) {
    // 触摸拖动已接管时取消原生拖放，避免两条路径同时生效
    if (touchTabRef.current) {
      event.preventDefault();
      return;
    }
    setDraggingId(id);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData(TAB_MIME, id);
    const label = id === PROMPT_TAB
      ? "提示词"
      : isDocsTab(id)
        ? (docsTitles[id] || "文档")
        : sessions.find(item => item.id === id)?.title ?? id;
    event.dataTransfer.setData("text/plain", label);
  }

  function endDrag() {
    setDraggingId(null);
    setDropHint(null);
  }

  // 触摸拖动：落点由手指坐标经 elementFromPoint 计算，与鼠标拖放共用 DropHint 与 moveTab
  function hintAtPoint(x: number, y: number): DropHint | null {
    const zone = document.elementFromPoint(x, y)?.closest<HTMLElement>("[data-drop-group]");
    if (!zone?.dataset.dropGroup) return null;
    const group = Number(zone.dataset.dropGroup);
    const tab = zone.closest<HTMLElement>("[data-tab-id]");
    if (tab?.dataset.tabId) {
      const rect = tab.getBoundingClientRect();
      return { group, targetId: tab.dataset.tabId, after: x > rect.left + rect.width / 2 };
    }
    return { group, targetId: null, after: false };
  }

  function clearTouchTab() {
    const state = touchTabRef.current;
    if (!state) return;
    window.clearTimeout(state.timer);
    if (state.dragging) {
      document.removeEventListener("touchmove", blockTouchPan);
      try { state.el.releasePointerCapture(state.pointerId); } catch { /* 指针可能已释放 */ }
    }
    touchTabRef.current = null;
  }

  function onTabTouchDown(event: ReactPointerEvent<HTMLElement>, id: string) {
    if (event.pointerType !== "touch" || event.button !== 0 || editing?.id === id) return;
    if (event.target instanceof Element && event.target.closest("button, input")) return;
    clearTouchTab();
    const el = event.currentTarget;
    const pointerId = event.pointerId;
    const startX = event.clientX;
    const startY = event.clientY;
    const timer = window.setTimeout(() => {
      const state = touchTabRef.current;
      if (!state || state.id !== id) return;
      state.timer = undefined;
      state.dragging = true;
      try { el.setPointerCapture(pointerId); } catch { /* 部分浏览器不支持捕获，仍可通过坐标计算落点 */ }
      document.addEventListener("touchmove", blockTouchPan, { passive: false });
      setDraggingId(id);
    }, TOUCH_DRAG_DELAY_MS);
    touchTabRef.current = { id, pointerId, el, startX, startY, dragging: false, timer };
  }

  function onTabTouchMove(event: ReactPointerEvent<HTMLElement>) {
    const state = touchTabRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    if (!state.dragging) {
      if (Math.hypot(event.clientX - state.startX, event.clientY - state.startY) > TOUCH_DRAG_SLOP_PX) clearTouchTab();
      return;
    }
    const hint = hintAtPoint(event.clientX, event.clientY);
    setDropHint(current => {
      if (!hint) return null;
      return current && current.group === hint.group && current.targetId === hint.targetId && current.after === hint.after ? current : hint;
    });
  }

  function onTabTouchUp(event: ReactPointerEvent<HTMLElement>) {
    const state = touchTabRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    if (state.dragging) {
      const hint = hintAtPoint(event.clientX, event.clientY);
      const id = state.id;
      endDrag();
      if (hint && hint.targetId !== id) updateLayout(current => moveTab(current, id, hint.group, hint.targetId, hint.after));
    }
    clearTouchTab();
  }

  function onTabTouchCancel(event: ReactPointerEvent<HTMLElement>) {
    const state = touchTabRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    if (state.dragging) endDrag();
    clearTouchTab();
  }

  function hintFromTab(event: ReactDragEvent<HTMLElement>, group: number, targetId: string): DropHint {
    const rect = event.currentTarget.getBoundingClientRect();
    return { group, targetId, after: event.clientX > rect.left + rect.width / 2 };
  }

  function onDragOverHint(event: ReactDragEvent<HTMLElement>, hint: DropHint) {
    if (!isTabDrag(event)) return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "move";
    setDropHint(current => (current && current.group === hint.group && current.targetId === hint.targetId && current.after === hint.after ? current : hint));
  }

  function onDropHint(event: ReactDragEvent<HTMLElement>, hint: DropHint) {
    if (!isTabDrag(event)) return;
    event.preventDefault();
    event.stopPropagation();
    const id = draggingId;
    endDrag();
    if (!id || hint.targetId === id) return;
    updateLayout(current => moveTab(current, id, hint.group, hint.targetId, hint.after));
  }

  function onTabKeyDown(event: ReactKeyboardEvent<HTMLElement>, group: number, id: string) {
    if (event.target !== event.currentTarget || !layout) return;
    const arrows: Record<string, "left" | "right" | "up" | "down"> = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };
    const direction = arrows[event.key];
    if (event.altKey && event.shiftKey && direction) {
      // Alt + Shift + 方向键：把标签移到相邻分组
      event.preventDefault();
      const target = neighborGroup(layout, group, direction);
      if (target >= 0) updateLayout(current => moveTab(current, id, target, null, false));
    } else if (event.altKey && (direction === "left" || direction === "right")) {
      // Alt + 左右方向键：组内调整顺序
      event.preventDefault();
      const tabs = layout.groups[group].tabs;
      const index = tabs.indexOf(id);
      const right = direction === "right";
      const target = tabs[index + (right ? 1 : -1)];
      if (target) updateLayout(current => moveTab(current, id, group, target, right));
    } else if (event.key === "Enter") selectTab(id);
  }

  // ---- 分隔条：拖动调整相邻两列 / 两行的占比，双击均分 ----

  function onSplitPointerDown(event: ReactPointerEvent<HTMLElement>, kind: "col" | "row", index: number) {
    if (event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    setSplitDrag({ kind, index, pointerId: event.pointerId });
  }

  function onSplitPointerMove(event: ReactPointerEvent<HTMLElement>) {
    const grid = gridRef.current;
    if (!splitDrag || !grid || !layout || event.pointerId !== splitDrag.pointerId) return;
    const rect = grid.getBoundingClientRect();
    const { kind, index } = splitDrag;
    const sizes = kind === "col" ? layout.colSizes : layout.rowSizes;
    const total = sizes.reduce((sum, size) => sum + size, 0);
    // 可分配给内容轨道的总长度（扣除分隔条与每行固定高度的标签栏）
    const available = kind === "col"
      ? rect.width - (layout.cols - 1) * SPLITTER_PX
      : rect.height - layout.rows * TABBAR_PX - (layout.rows - 1) * SPLITTER_PX;
    if (available <= 0) return;
    let start = kind === "col" ? rect.left : rect.top + TABBAR_PX;
    for (let i = 0; i < index; i += 1) start += sizes[i] / total * available + SPLITTER_PX + (kind === "row" ? TABBAR_PX : 0);
    const pairPx = (sizes[index] + sizes[index + 1]) / total * available;
    const position = (kind === "col" ? event.clientX : event.clientY) - start - SPLITTER_PX / 2;
    const minRatio = Math.min(0.45, (kind === "col" ? 180 : 100) / pairPx);
    const next = splitSizes(sizes, index, position / pairPx, minRatio);
    updateLayout(current => (kind === "col" ? { ...current, colSizes: next } : { ...current, rowSizes: next }));
  }

  function onSplitPointerUp(event: ReactPointerEvent<HTMLElement>) {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    setSplitDrag(null);
  }

  const remainingOf = (session: LocalSession): number | null => (
    session.expiresAt !== null ? Math.max(0, (session.expiresAt - now) / 1000) : null
  );
  const sessionById = new Map(sessions.map(item => [item.id, item]));
  const promptDocked = layout ? groupOfTab(layout, PROMPT_TAB) >= 0 : false;
  const docsTabs = layout ? listDocsTabs(layout) : [];
  const multiGroup = layout ? layout.groups.length > 1 : false;

  /** 某个标签当前是否显示：是所在分组的活动标签，且该分组未被其他分组的最大化遮住 */
  const isShown = (id: string) => {
    if (!layout) return false;
    const group = groupOfTab(layout, id);
    return group >= 0 && layout.groups[group].active === id && groupCell(layout, group) !== null;
  };
  const focusedGroup = layout?.groups[layout.focused];
  const focusedTabId = focusedGroup?.active ?? null;
  const focusedSession = focusedTabId && !isPanelTab(focusedTabId) ? sessionById.get(focusedTabId) ?? null : null;
  // 状态栏与「粘贴到终端」的目标：优先聚焦分组的终端，其次最近使用且仍可见的终端，再其次任一可见终端
  const targetSession = focusedSession
    ?? (lastTerminalId && isShown(lastTerminalId) ? sessionById.get(lastTerminalId) ?? null : null)
    ?? sessions.find(item => isShown(item.id))
    ?? null;
  const remaining = targetSession ? remainingOf(targetSession) : null;
  const storageStatus = commandError
    ? "存储读取失败"
    : !commandsLoaded
      ? "存储读取中…"
      : commandGroups.length
        ? `已存 ${commandGroups.length} 组`
        : "尚未存储";

  function pasteToTerminal(text: string): string {
    if (!targetSession) return "没有可见的终端";
    const paste = pasteFns.current.get(targetSession.id);
    const content = singleLinePromptText(text);
    if (!paste || !content) return "终端尚未就绪";
    paste(content);
    updateLayout(current => activateTab(current, targetSession.id));
    return `已粘贴到「${targetSession.title}」`;
  }

  useEffect(() => {
    if (!commandDialogOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeCommandDialog();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [commandDialogOpen]);

  const template = layout ? gridTemplate(layout) : null;
  const slotStyle = (id: string): CSSProperties | undefined => {
    if (!layout) return undefined;
    const cell = groupCell(layout, groupOfTab(layout, id));
    return cell ? { gridColumn: cell.column, gridRow: cell.bodyRow } : undefined;
  };

  function renderTab(group: number, id: string) {
    if (!layout) return null;
    const isPrompt = id === PROMPT_TAB;
    const isDocs = isDocsTab(id);
    const isPanel = isPrompt || isDocs;
    const session = isPanel ? null : sessionById.get(id);
    if (!isPanel && !session) return null;
    const docsIndex = isDocs ? docsTabs.indexOf(id) : -1;
    const defaultDocsLabel = docsTabs.length > 1 && docsIndex >= 0 ? `文档 ${docsIndex + 1}` : "文档";
    const title = isPrompt ? "提示词" : isDocs ? (docsTitles[id] || defaultDocsLabel) : session!.title;
    const selected = layout.groups[group].active === id;
    const alert = isPanel ? undefined : taskAlerts[id];
    const hintClass = dropHint && dropHint.group === group && dropHint.targetId === id ? (dropHint.after ? " is-drop-after" : " is-drop-before") : "";
    return (
      <div
        key={id}
        role="tab"
        aria-selected={selected}
        tabIndex={0}
        className={`terminal-tab${selected ? " is-active" : ""}${isPanel ? " is-prompt" : ""}${draggingId === id ? " is-dragging" : ""}${alert ? ` has-alert is-alert-${alert.event}` : ""}${hintClass}`}
        data-tab-id={id}
        data-drop-group={group}
        draggable={editing?.id !== id}
        onContextMenu={event => { if (touchTabRef.current) event.preventDefault(); }}
        onPointerDown={event => onTabTouchDown(event, id)}
        onPointerMove={onTabTouchMove}
        onPointerUp={onTabTouchUp}
        onPointerCancel={onTabTouchCancel}
        onDragStart={event => onTabDragStart(event, id)}
        onDragEnd={endDrag}
        onDragOver={event => onDragOverHint(event, hintFromTab(event, group, id))}
        onDrop={event => onDropHint(event, hintFromTab(event, group, id))}
        onClick={() => {
          selectTab(id);
          if (alert) {
            ackTerminalNotify(id);
            setTaskAlerts(prev => {
              if (!(id in prev)) return prev;
              const next = { ...prev };
              delete next[id];
              return next;
            });
          }
        }}
        onKeyDown={event => onTabKeyDown(event, group, id)}
        onDoubleClick={() => { if (session) setEditing({ id, value: session.title }); }}
        title={isPrompt
          ? "提示词 · 拖动可移到其他分组 · × 收回为浮动按钮"
          : isDocs
            ? `${title} · 拖动可移到其他分组 · × 关闭此文档标签`
            : `${alert ? `[${alert.event === "attention" ? "需要确认" : "已完成"}] ${alert.summary}\n` : ""}${title} · 拖动排序或拖到其他分组，Alt + 方向键组内排序，Alt + Shift + 方向键移到相邻分组 · 双击重命名${remainingOf(session!) !== null ? ` · 约 ${formatRemaining(remainingOf(session!)!)}后因无操作释放` : ""}`}
      >
        {isPrompt
          ? <Icon name="prompts" className="terminal-tab-icon" />
          : isDocs
            ? <Icon name="documents" className="terminal-tab-icon" />
            : <span className={`terminal-tab-dot${connected[id] ? " is-online" : ""}`} />}
        {editing?.id === id ? (
          <input
            className="terminal-tab-input"
            value={editing.value}
            autoFocus
            maxLength={40}
            onChange={event => setEditing({ id, value: event.target.value })}
            onBlur={() => void commitRename()}
            onKeyDown={onRenameKey}
            onClick={event => event.stopPropagation()}
          />
        ) : (
          <span className="terminal-tab-title">{title}</span>
        )}
        {alert ? (
          <span
            className={`terminal-tab-alert-dot is-${alert.event}`}
            aria-label={alert.event === "attention" ? "等待确认" : "任务已完成"}
          />
        ) : null}
        <button
          type="button"
          className="terminal-tab-close"
          aria-label={isPrompt ? "收回提示词面板" : isDocs ? `关闭 ${title}` : `关闭 ${title}`}
          title={isPrompt ? "收回为浮动按钮（草稿保留）" : isDocs ? "关闭此文档标签" : "关闭终端"}
          onClick={event => {
            event.stopPropagation();
            if (isPrompt) updateLayout(undockPrompt);
            else if (isDocs) {
              updateLayout(current => undockDocs(current, id));
              setDocsTitles(prev => {
                if (!(id in prev)) return prev;
                const next = { ...prev };
                delete next[id];
                return next;
              });
            } else void closeSession(session!);
          }}
        >
          <Icon name="close" />
        </button>
      </div>
    );
  }

  return (
    <div className="terminal-workspace">
      <div className="terminal-commandbar">
        <TerminalGuide />
        <div className="terminal-command-list" aria-label="已保存的终端命令组">
          {commandGroups.map(group => (
            <button
              type="button"
              className="terminal-command-chip"
              key={group.id}
              onClick={() => void runCommandGroup(group)}
              disabled={runningCommandId === group.id}
              title={`在当前分组新建终端并执行：\n${group.commands.join("\n")}`}
            >
              <span className="terminal-command-name">{group.name}</span>
            </button>
          ))}
          {commandsLoaded && !commandGroups.length ? <span className="terminal-command-empty">尚无命令组</span> : null}
        </div>
        <span className={`terminal-storage-status${commandError ? " is-error" : ""}`}>{storageStatus}</span>
        <button type="button" className="terminal-command-new" onClick={() => openCommandDialog()} title="新建命令组">
          <Icon name="plus" />
          新建
        </button>
        <button type="button" className="terminal-command-manage" onClick={() => { ensureFloatPosition(); setManagerOpen(true); setCommandDialogOpen(false); }} title="管理命令组">
          管理
        </button>
        <span className="terminal-commandbar-divider" aria-hidden="true" />
        {layout ? (
          <>
            <LayoutPicker
              layout={layout}
              onPick={(cols, rows) => updateLayout(current => resizeGrid(current, cols, rows))}
              onPickPreset={preset => updateLayout(current => applyColRows(current, preset.colRows, preset.colSizes))}
              onReset={() => updateLayout(resetSizes)}
            />
            <button
              type="button"
              className="terminal-command-manage terminal-prompt-dock"
              aria-pressed={docsTabs.length > 0}
              title={docsTabs.length > 0 ? `已开 ${docsTabs.length} 个文档标签，点击再新建一个文档标签` : "新建文档查看分组面板（支持多开）"}
              onClick={() => updateLayout(current => dockDocs(current))}
            >
              <Icon name="documents" />
              {docsTabs.length > 0 ? `文档 +` : "文档"}
            </button>
            <button
              type="button"
              className="terminal-command-manage terminal-prompt-dock"
              aria-pressed={promptDocked}
              title={promptDocked ? "把提示词收回为浮动按钮" : "把提示词停靠为一个分组面板"}
              onClick={() => updateLayout(current => (groupOfTab(current, PROMPT_TAB) >= 0 ? undockPrompt(current) : dockPrompt(current)))}
            >
              <Icon name="prompts" />
              提示词
            </button>
          </>
        ) : null}
      </div>

      {error ? <div className="terminal-message is-error">{error}</div> : null}
      {notice ? (
        <div className="terminal-message">
          {notice}
          <button type="button" className="terminal-message-dismiss" onClick={() => setNotice("")} aria-label="关闭提示"><Icon name="close" /></button>
        </div>
      ) : null}

      {layout && template ? (
        <div
          ref={gridRef}
          className={`terminal-grid${multiGroup ? " is-multi" : ""}${splitDrag ? ` is-resizing is-resizing-${splitDrag.kind}` : ""}${draggingId ? " is-dragging-tab" : ""}`}
          style={{ gridTemplateColumns: template.columns, gridTemplateRows: template.rows }}
        >
          {layout.groups.map((group, index) => {
            const cell = groupCell(layout, index);
            if (!cell) return null;
            const focused = layout.focused === index;
            const appendHint: DropHint = { group: index, targetId: null, after: false };
            return (
              <Fragment key={`group-${index}`}>
                <div
                  className={`terminal-tabbar${focused ? " is-focused" : ""}${dropHint?.group === index && dropHint.targetId === null ? " is-drop-target" : ""}`}
                  style={{ gridColumn: cell.column, gridRow: cell.tabRow }}
                  role="tablist"
                  data-drop-group={index}
                  aria-label={multiGroup ? `终端分组 ${index + 1}` : "终端列表"}
                  onPointerDown={() => updateLayout(current => focusGroup(current, index))}
                  onDragOver={event => onDragOverHint(event, appendHint)}
                  onDrop={event => onDropHint(event, appendHint)}
                >
                  <div className="terminal-tabs">
                    {group.tabs.map(id => renderTab(index, id))}
                  </div>
                  <button type="button" className="terminal-new" onClick={() => void createSession(index)} disabled={creating} title="在此分组新建终端" aria-label="在此分组新建终端">
                    <Icon name="plus" />
                  </button>
                  {multiGroup ? (
                    <button
                      type="button"
                      className="terminal-new terminal-zoom"
                      onClick={() => updateLayout(current => ({ ...current, focused: index, zoomed: current.zoomed === index ? null : index }))}
                      title={layout.zoomed === index ? "还原分组布局" : "临时最大化此分组"}
                      aria-label={layout.zoomed === index ? "还原分组布局" : "最大化此分组"}
                      aria-pressed={layout.zoomed === index}
                    >
                      <Icon name={layout.zoomed === index ? "restore" : "maximize"} />
                    </button>
                  ) : null}
                </div>
                <div
                  className={`terminal-group-body${focused ? " is-focused" : ""}`}
                  style={{ gridColumn: cell.column, gridRow: cell.bodyRow }}
                  onPointerDown={() => updateLayout(current => focusGroup(current, index))}
                >
                  {!group.tabs.length ? (
                    <div className="terminal-empty">
                      {loaded && sessions.length === 0 && !promptDocked ? (
                        timeoutSeconds > 0 ? (
                          <p>还没有终端。终端在关闭网页后继续运行，{formatRemaining(timeoutSeconds)}无操作后自动释放。</p>
                        ) : (
                          <p>还没有终端。终端在关闭网页后继续运行，会长期保留直到手动关闭或终端后台重启。</p>
                        )
                      ) : (
                        <p>{multiGroup ? `空分组 ${index + 1}：把上方的标签拖到这里，或新建一个终端。` : "把标签拖到这里，或新建一个终端。"}</p>
                      )}
                      <div className="terminal-empty-actions">
                        <Button onClick={() => void createSession(index)} disabled={creating}>新建终端</Button>
                        <Button variant="secondary" onClick={() => updateLayout(current => dockDocs(current, index))}>放入文档</Button>
                        {!promptDocked ? (
                          <Button variant="secondary" onClick={() => updateLayout(current => addTab(current, PROMPT_TAB, index))}>放入提示词</Button>
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                </div>
              </Fragment>
            );
          })}

          {layout.zoomed === null ? Array.from({ length: layout.cols - 1 }, (_, index) => (
            <div
              key={`split-col-${index}`}
              className={`terminal-splitter is-col${splitDrag?.kind === "col" && splitDrag.index === index ? " is-active" : ""}`}
              style={{ gridColumn: index * 2 + 2, gridRow: "1 / -1" }}
              role="separator"
              aria-orientation="vertical"
              title="拖动调整宽度，双击均分"
              onPointerDown={event => onSplitPointerDown(event, "col", index)}
              onPointerMove={onSplitPointerMove}
              onPointerUp={onSplitPointerUp}
              onPointerCancel={onSplitPointerUp}
              onDoubleClick={() => updateLayout(current => ({ ...current, colSizes: current.colSizes.map(() => 1) }))}
            />
          )) : null}
          {layout.zoomed === null ? Array.from({ length: layout.rows - 1 }, (_, index) => {
            if (isUniformLayout(layout)) {
              return (
                <div
                  key={`split-row-${index}`}
                  className={`terminal-splitter is-row${splitDrag?.kind === "row" && splitDrag.index === index ? " is-active" : ""}`}
                  style={{ gridColumn: "1 / -1", gridRow: index * 3 + 3 }}
                  role="separator"
                  aria-orientation="horizontal"
                  title="拖动调整高度，双击均分"
                  onPointerDown={event => onSplitPointerDown(event, "row", index)}
                  onPointerMove={onSplitPointerMove}
                  onPointerUp={onSplitPointerUp}
                  onPointerCancel={onSplitPointerUp}
                  onDoubleClick={() => updateLayout(current => ({ ...current, rowSizes: current.rowSizes.map(() => 1) }))}
                />
              );
            }
            // 非对称网格：仅在包含 2 行的列渲染横向分隔条，不穿过整高列
            return layout.colRows.map((rowsInCol, colIdx) => (rowsInCol > index + 1 ? (
              <div
                key={`split-row-${index}-col-${colIdx}`}
                className={`terminal-splitter is-row${splitDrag?.kind === "row" && splitDrag.index === index ? " is-active" : ""}`}
                style={{ gridColumn: colIdx * 2 + 1, gridRow: index * 3 + 3 }}
                role="separator"
                aria-orientation="horizontal"
                title="拖动调整高度，双击均分"
                onPointerDown={event => onSplitPointerDown(event, "row", index)}
                onPointerMove={onSplitPointerMove}
                onPointerUp={onSplitPointerUp}
                onPointerCancel={onSplitPointerUp}
                onDoubleClick={() => updateLayout(current => ({ ...current, rowSizes: current.rowSizes.map(() => 1) }))}
              />
            ) : null));
          }) : null}

          {/* 终端实例始终是网格的直接子元素、按会话 id 保持稳定，跨分组移动只改网格位置，不会重建 xterm 或断开连接 */}
          {sessions.map(session => {
            const shown = isShown(session.id);
            const group = groupOfTab(layout, session.id);
            return (
              <div
                key={session.id}
                className="terminal-slot"
                style={slotStyle(session.id)}
                hidden={!shown}
                onPointerDownCapture={() => {
                  setLastTerminalId(session.id);
                  if (group >= 0) updateLayout(current => focusGroup(current, group));
                }}
                onFocusCapture={() => {
                  setLastTerminalId(session.id);
                  if (group >= 0) updateLayout(current => focusGroup(current, group));
                }}
              >
                <TerminalView
                  sessionId={session.id}
                  active={shown}
                  focused={shown && group === layout.focused}
                  selectionMode={!!selectionModes[session.id]}
                  onEnded={onEnded}
                  onActivity={onActivity}
                  onStatus={onStatus}
                  registerPaste={registerPaste}
                />
              </div>
            );
          })}
          {docsTabs.map(docId => (
            <div
              key={docId}
              className="terminal-slot terminal-docs-slot"
              style={slotStyle(docId)}
              hidden={!isShown(docId)}
              onPointerDownCapture={() => updateLayout(current => focusGroup(current, groupOfTab(current, docId)))}
            >
              <DocumentViewer
                onTitleChange={name => {
                  setDocsTitles(prev => {
                    if ((prev[docId] || "") === name) return prev;
                    const next = { ...prev };
                    if (name) next[docId] = name;
                    else delete next[docId];
                    return next;
                  });
                }}
              />
            </div>
          ))}
          {promptDocked ? (
            <div
              key={PROMPT_TAB}
              className="terminal-slot terminal-prompt-slot"
              style={slotStyle(PROMPT_TAB)}
              hidden={!isShown(PROMPT_TAB)}
              onPointerDownCapture={() => updateLayout(current => focusGroup(current, groupOfTab(current, PROMPT_TAB)))}
            >
              <PromptPad
                className="is-docked"
                extraAction={{
                  label: targetSession ? "粘贴到终端" : "无可见终端",
                  title: targetSession
                    ? `合并为单行后粘贴到「${targetSession.title}」（不按回车），Ctrl + Enter 同样可用`
                    : "先在任一分组打开终端",
                  disabled: !targetSession,
                  onRun: pasteToTerminal,
                }}
              />
            </div>
          ) : null}

          {/* 拖动标签时覆盖在各分组内容区上的落点，避免 xterm 吞掉拖放事件 */}
          {draggingId ? layout.groups.map((group, index) => {
            const cell = groupCell(layout, index);
            if (!cell) return null;
            const hint: DropHint = { group: index, targetId: null, after: false };
            const active = dropHint?.group === index && dropHint.targetId === null;
            return (
              <div
                key={`drop-${index}`}
                className={`terminal-drop-zone${active ? " is-active" : ""}`}
                data-drop-group={index}
                style={{ gridColumn: cell.column, gridRow: cell.bodyRow }}
                onDragOver={event => onDragOverHint(event, hint)}
                onDragLeave={() => setDropHint(current => (current === hint || current?.group === index && current.targetId === null ? null : current))}
                onDrop={event => onDropHint(event, hint)}
              >
                <span>{group.tabs.includes(draggingId) ? "放到本组末尾" : `移到分组 ${index + 1}`}</span>
              </div>
            );
          }) : null}
        </div>
      ) : <div className="terminal-grid" />}

      {targetSession ? (
        <div className="terminal-statusbar">
          {multiGroup ? <span className="terminal-statusbar-title">{targetSession.title}</span> : null}
          <span>PID {targetSession.pid}</span>
          <span>{connected[targetSession.id] ? "已连接" : "连接中…"}</span>
          {remaining !== null ? <span>约 {formatRemaining(remaining)}后因无操作释放</span> : null}
          <button type="button" className="terminal-selection-toggle" aria-pressed={!!selectionModes[targetSession.id]} title="开启后可跨行拖选，拖到上下边缘或滚动滚轮可延长选区" onClick={() => setSelectionModes(current => ({ ...current, [targetSession.id]: !current[targetSession.id] }))}>文字选择 {selectionModes[targetSession.id] ? "开" : "关"}</button>
        </div>
      ) : null}

      {layout && !promptDocked ? <PromptFloat /> : null}

      {commandDialogOpen ? createPortal(
        <section
          className="terminal-command-dialog"
          style={floatPosition ? { left: floatPosition.x, top: floatPosition.y } : undefined}
          role="dialog"
          aria-modal="false"
          aria-labelledby="terminal-command-dialog-title"
        >
          <header
            className="terminal-command-dialog-header"
            onPointerDown={onFloatPointerDown}
            onPointerMove={onFloatPointerMove}
            onPointerUp={onFloatPointerUp}
            onPointerCancel={onFloatPointerUp}
          >
            <div>
              <p className="terminal-command-dialog-kicker">Terminal Quick Commands</p>
              <h2 id="terminal-command-dialog-title">{commandEditingId ? "编辑命令组" : "新建命令组"}</h2>
            </div>
            <button type="button" className="terminal-command-dialog-close" onClick={closeCommandDialog} aria-label="关闭">
              <Icon name="close" />
            </button>
          </header>
          <label className="field">
            <span className="field-label">名称</span>
            <input value={commandName} maxLength={40} autoFocus onChange={event => setCommandName(event.target.value)} placeholder="例如：构建前端" />
          </label>
          <label className="field">
            <span className="field-label">命令（每行一条）</span>
            <textarea value={commandText} rows={8} onChange={event => setCommandText(event.target.value)} placeholder={"npm run typecheck\nnpm run build"} />
          </label>
          <div className="terminal-command-dialog-hint">可以先在终端实际执行并确认结果，再把命令复制到这里逐行保存。</div>
          {commandFormError ? <p className="terminal-command-dialog-error" role="alert">{commandFormError}</p> : null}
          <footer className="terminal-command-dialog-actions">
            <Button variant="quiet" onClick={closeCommandDialog}>取消</Button>
            <Button onClick={() => void saveCommandGroup()} disabled={commandSaving}>{commandSaving ? "保存中…" : "保存"}</Button>
          </footer>
        </section>,
        document.body,
      ) : null}

      {managerOpen ? createPortal(
        <section
          className="terminal-command-manager"
          style={floatPosition ? { left: floatPosition.x, top: floatPosition.y } : undefined}
          role="dialog"
          aria-modal="false"
          aria-labelledby="terminal-command-manager-title"
        >
          <header
            className="terminal-command-dialog-header"
            onPointerDown={onFloatPointerDown}
            onPointerMove={onFloatPointerMove}
            onPointerUp={onFloatPointerUp}
            onPointerCancel={onFloatPointerUp}
          >
            <div>
              <p className="terminal-command-dialog-kicker">Terminal Quick Commands</p>
              <h2 id="terminal-command-manager-title">管理命令组</h2>
            </div>
            <button type="button" className="terminal-command-dialog-close" onClick={() => setManagerOpen(false)} aria-label="关闭">
              <Icon name="close" />
            </button>
          </header>
          {commandGroups.length ? (
            <ul className="terminal-command-manager-list">
              {commandGroups.map(group => (
                <li key={group.id}>
                  <div>
                    <strong>{group.name}</strong>
                    <pre>{group.commands.join("\n")}</pre>
                  </div>
                  <div>
                    <Button variant="secondary" size="sm" onClick={() => openCommandDialog(group)}>修改</Button>
                    <Button variant="danger" size="sm" onClick={() => void deleteCommandGroup(group)}>删除</Button>
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="terminal-command-manager-empty">还没有可管理的命令组。</p>
          )}
        </section>,
        document.body,
      ) : null}
    </div>
  );
}
