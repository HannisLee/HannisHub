"use client";

import { useEffect, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { getAdminNotifySnapshot } from "../../lib/admin-notify";
import { playChatDing } from "../../lib/chat-notify";
import { canUseDesktopNotifications, showDesktopNotification } from "../../lib/desktop-notify";
import { isAdmin } from "../../lib/navigation";
import {
  PRIVATE_MESSAGE_EVENT,
  ROOM_MESSAGE_EVENT,
  TERMINAL_TASK_EVENT,
  type TerminalTaskNoticeDetail,
} from "../../lib/online-notice-events";
import type { AuthStatus } from "../../lib/types";
import { useRouter } from "next/navigation";

const TITLE = "HannisHub 在线广播测试";
const BODY = "管理员向当前在线的会话发送了一条测试通知。";

interface ActiveNotice {
  id: string;
  kind: "broadcast" | "terminal";
  title: string;
  body: string;
  sessionId?: string;
}

function showBroadcast(id: string) {
  showDesktopNotification(TITLE, {
    body: BODY,
    icon: "/icon.svg",
    tag: `hannishub-broadcast-${id}`,
    silent: true,
  }, () => {});
}

export function OnlineNotices({ username }: { username: string }) {
  const router = useRouter();
  const [notice, setNotice] = useState<ActiveNotice | null>(null);
  const [permissionStatus, setPermissionStatus] = useState("");

  useEffect(() => {
    let active = true;
    let socket: WebSocket | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    let attempts = 0;
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const origin = process.env.NEXT_PUBLIC_HANNISHUB_WS_ORIGIN || `${protocol}//${location.host}`;

    function openTerminalSession(sessionId?: string) {
      if (sessionId) {
        void apiFetch(`${API_PATHS.terminalNotify}/ack`, {
          method: "POST",
          body: jsonBody({ session_id: sessionId }),
        }).catch(() => {});
        router.push(`/terminal?session=${encodeURIComponent(sessionId)}`);
      } else {
        router.push("/terminal");
      }
    }

    function connect() {
      socket = new WebSocket(`${origin}/api/notifications/ws`);
      socket.onopen = () => { attempts = 0; };
      socket.onmessage = async event => {
        try {
          const payload = JSON.parse(event.data);
          const { id, type, name, text } = payload;
          // 聊天事件仅触发刷新，消息内容由现有认证接口返回。
          if (type === "private-chat" || type === "chat-room") {
            window.dispatchEvent(new Event(type === "private-chat" ? PRIVATE_MESSAGE_EVENT : ROOM_MESSAGE_EVENT));
            return;
          }
          if (typeof id !== "string" || !/^[a-f0-9]{32}$/.test(id)) return;
          // 用当前 Cookie 复验，避免已从其他标签页退出的页面继续显示通知。
          const session = await apiFetch<AuthStatus>("/api/auth/status", { cache: "no-store" });
          if (!active || !session.authenticated || session.username !== username) return;

          if (type === "terminal-task") {
            const detail = payload as TerminalTaskNoticeDetail;
            window.dispatchEvent(new CustomEvent<TerminalTaskNoticeDetail>(TERMINAL_TASK_EVENT, { detail }));
            const title = typeof detail.title === "string" && detail.title ? detail.title : "终端任务提醒";
            const body = typeof detail.body === "string" ? detail.body : "";
            const sessionId = typeof detail.session_id === "string" ? detail.session_id : "";

            const onTerminalPage = location.pathname === "/terminal" || location.pathname === "/terminal/";
            if (detail.in_app !== false && !onTerminalPage) {
              playChatDing();
              setNotice({ id, kind: "terminal", title, body, sessionId });
              setPermissionStatus("");
              clearTimeout(expiry);
              expiry = setTimeout(() => setNotice(null), 15000);
            }
            const pageUnfocused = document.hidden || !document.hasFocus();
            if (detail.desktop !== false && (pageUnfocused || !onTerminalPage)) {
              showDesktopNotification(title, {
                body: body.slice(0, 240),
                icon: "/icon.svg",
                tag: `hannishub-terminal-${sessionId || id}`,
                silent: true,
              }, () => openTerminalSession(sessionId));
            }
            return;
          }

          if (type === "lobby-say") {
            if ((!document.hidden && document.hasFocus()) || typeof name !== "string" || typeof text !== "string") return;
            if (isAdmin(username) && !getAdminNotifySnapshot().desktop) return;
            showDesktopNotification(`大厅 · ${name}`, {
              body: text,
              icon: "/icon.svg",
              tag: `hannishub-lobby-${id}`,
              silent: true,
            }, () => router.push("/chat-lobby"));
            return;
          }
          setNotice({ id, kind: "broadcast", title: TITLE, body: BODY });
          setPermissionStatus("");
          showBroadcast(id);
          clearTimeout(expiry);
          expiry = setTimeout(() => setNotice(null), 20000);
        } catch { /* 无效消息或会话确认失败时忽略该次广播 */ }
      };
      socket.onclose = event => {
        if (active && ![4401, 4403].includes(event.code)) {
          retry = setTimeout(connect, Math.min(1000 * 2 ** attempts++, 15000));
        }
      };
    }

    connect();
    return () => {
      active = false;
      clearTimeout(retry);
      clearTimeout(expiry);
      socket?.close();
    };
  }, [router, username]);

  async function enableDesktop() {
    if (!notice) return;
    try {
      const permission = await Notification.requestPermission();
      if (permission === "granted") {
        if (notice.kind === "broadcast") showBroadcast(notice.id);
        setPermissionStatus("已允许桌面通知。");
      } else {
        setPermissionStatus(permission === "denied" ? "请在地址栏的站点设置中允许通知。" : "尚未授权桌面通知。");
      }
    } catch {
      setPermissionStatus("浏览器未能申请通知权限。");
    }
  }

  if (!notice) return null;
  return (
    <section className="chat-toast online-notice" aria-label={notice.title}>
      <div
        className="chat-toast-body"
        style={notice.kind === "terminal" ? { cursor: "pointer" } : undefined}
        onClick={notice.kind === "terminal" ? () => {
          const sid = notice.sessionId;
          setNotice(null);
          if (sid) {
            void apiFetch(`${API_PATHS.terminalNotify}/ack`, {
              method: "POST",
              body: jsonBody({ session_id: sid }),
            }).catch(() => {});
          }
          router.push(sid ? `/terminal?session=${encodeURIComponent(sid)}` : "/terminal");
        } : undefined}
      >
        <strong className="chat-toast-title" role="status">{notice.title}</strong>
        <span>{notice.body}</span>
        {notice.kind === "terminal" ? (
          <span style={{ fontSize: "0.78rem", opacity: 0.8 }}>点击跳转到对应终端</span>
        ) : null}
        {notice.kind === "broadcast" && canUseDesktopNotifications() && Notification.permission !== "granted" && !permissionStatus
          ? <button type="button" className="chat-toast-title" onClick={enableDesktop}>允许桌面通知</button>
          : null}
        {permissionStatus ? <span role="status">{permissionStatus}</span> : null}
      </div>
      <button type="button" className="chat-toast-close" onClick={() => setNotice(null)} aria-label="关闭通知">×</button>
    </section>
  );
}
