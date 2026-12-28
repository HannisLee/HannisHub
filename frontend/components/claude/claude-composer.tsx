"use client";

import { useState, type KeyboardEvent, type ReactNode } from "react";
import { Button } from "../ui/primitives";
import type { ClaudeHost } from "./claude-data";

export interface SendOptions { prompt: string; host: string; mode: string; model: string }

const PREFS_KEY = "hannishub:claude-composer";

function readPrefs(): Omit<SendOptions, "prompt"> {
  const fallback = { host: "38", mode: "", model: "" };
  try {
    return { ...fallback, ...JSON.parse(window.localStorage.getItem(PREFS_KEY) || "{}") };
  } catch {
    return fallback;
  }
}

interface ComposerProps {
  hosts: ClaudeHost[];
  /** 继续对话时默认使用它上次所在的服务器 */
  preferredHost?: string;
  placeholder: string;
  submitLabel: string;
  disabled?: boolean;
  note?: ReactNode;
  autoFocus?: boolean;
  /** 返回是否发送成功，失败时保留输入内容 */
  onSend: (options: SendOptions) => Promise<boolean>;
}

export function ClaudeComposer({ hosts, preferredHost, placeholder, submitLabel, disabled, note, autoFocus, onSend }: ComposerProps) {
  const [prompt, setPrompt] = useState("");
  const [prefs, setPrefs] = useState(readPrefs);
  const [host, setHost] = useState(preferredHost || prefs.host);
  const [sending, setSending] = useState(false);

  function remember(next: typeof prefs) {
    setPrefs(next);
    try { window.localStorage.setItem(PREFS_KEY, JSON.stringify(next)); } catch { /* 浏览器禁用存储时仅本次有效 */ }
  }

  async function submit() {
    const text = prompt.trim();
    if (!text || sending || disabled) return;
    setSending(true);
    const sent = await onSend({ ...prefs, host, prompt: text });
    setSending(false);
    if (sent) setPrompt("");
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // 输入法选词时的回车不触发发送
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void submit();
  }

  return (
    <form className="cc-composer" onSubmit={event => { event.preventDefault(); void submit(); }}>
      {note}
      <textarea value={prompt} onChange={event => setPrompt(event.target.value)} onKeyDown={onKeyDown} placeholder={placeholder} aria-label="消息内容" rows={2} autoFocus={autoFocus} disabled={sending} />
      <div>
        <select aria-label="服务器" value={host} onChange={event => { setHost(event.target.value); remember({ ...prefs, host: event.target.value }); }}>
          {hosts.map(item => <option key={item.id} value={item.id}>{item.label}{item.error ? "（连接失败）" : ""}</option>)}
        </select>
        <select aria-label="权限" value={prefs.mode} onChange={event => remember({ ...prefs, mode: event.target.value })}>
          <option value="">权限跟随服务器设置</option>
          <option value="plan">只做规划</option>
          <option value="acceptEdits">自动接受编辑</option>
          <option value="auto">自动判断</option>
        </select>
        <select aria-label="模型" value={prefs.model} onChange={event => remember({ ...prefs, model: event.target.value })}>
          <option value="">默认模型</option>
          <option value="fable">Fable</option>
          <option value="opus">Opus</option>
          <option value="sonnet">Sonnet</option>
          <option value="haiku">Haiku</option>
        </select>
        <Button size="sm" type="submit" disabled={!prompt.trim() || sending || disabled}>{sending ? "正在发送…" : submitLabel}</Button>
      </div>
    </form>
  );
}
