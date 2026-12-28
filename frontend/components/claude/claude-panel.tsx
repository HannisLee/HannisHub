"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { Button } from "../ui/primitives";
import { Icon } from "../ui/icon";
import { ClaudeComposer, type SendOptions } from "./claude-composer";
import { isActive, type ClaudeSession, type ClaudeSnapshot } from "./claude-data";
import { ClaudeList, StatusMark } from "./claude-list";
import { ClaudeThread, type PendingMessage } from "./claude-thread";
import "./claude.css";

type View = { kind: "empty" } | { kind: "new"; cwd: string } | { kind: "session"; id: string };

const message = (reason: unknown) => reason instanceof Error ? reason.message : "操作失败";

function initialView(): View {
  const id = new URLSearchParams(window.location.search).get("s");
  return id ? { kind: "session", id } : { kind: "empty" };
}

export function ClaudePanel() {
  const [data, setData] = useState<ClaudeSnapshot | null>(null);
  const [view, setView] = useState<View>(initialView);
  const [error, setError] = useState("");
  const [pending, setPending] = useState<PendingMessage | null>(null);
  const [stopping, setStopping] = useState(false);

  const refresh = useCallback(async () => {
    const next = await apiFetch<ClaudeSnapshot>(`${API_PATHS.claude}/sessions`);
    setData(next);
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer = 0;
    async function poll() {
      try {
        if (!document.hidden) await refresh();
      } catch (reason) {
        if (!stopped) setError(message(reason));
      }
      if (!stopped) timer = window.setTimeout(poll, 3000);
    }
    const onVisible = () => { if (!document.hidden) { window.clearTimeout(timer); void poll(); } };
    document.addEventListener("visibilitychange", onVisible);
    void poll();
    return () => { stopped = true; window.clearTimeout(timer); document.removeEventListener("visibilitychange", onVisible); };
  }, [refresh]);

  function open(next: View) {
    setView(next);
    setError("");
    // 选中的对话写入地址，刷新后仍停留在原处
    window.history.replaceState(window.history.state, "", next.kind === "session" ? `?s=${next.id}` : window.location.pathname);
  }

  async function archive(session: ClaudeSession) {
    try {
      await apiFetch(`${API_PATHS.claude}/sessions/${session.id}/archive`, { method: "PUT", body: jsonBody({ archived: !session.archived }) });
      await refresh();
    } catch (reason) {
      setError(message(reason));
    }
  }

  async function send(options: SendOptions, target: { session?: string; fork?: boolean; cwd?: string }): Promise<boolean> {
    setError("");
    try {
      const sentAt = Date.now();
      const { id } = await apiFetch<{ id: string }>(`${API_PATHS.claude}/messages`, { method: "POST", body: jsonBody({ ...options, ...target }) });
      setPending({ id, text: options.prompt, sentAt });
      if (id !== target.session) open({ kind: "session", id });
      void refresh().catch(() => undefined);
      return true;
    } catch (reason) {
      setError(message(reason));
      return false;
    }
  }

  async function stop(id: string) {
    setStopping(true);
    try {
      await apiFetch(`${API_PATHS.claude}/sessions/${id}/stop`, { method: "POST" });
      await refresh();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setStopping(false);
    }
  }

  const session = view.kind === "session" ? data?.sessions.find(item => item.id === view.id) : undefined;
  const parent = session?.parent ? data?.sessions.find(item => item.id === session.parent) : undefined;
  const projects = useMemo(() => [...new Set((data?.sessions ?? []).toSorted((a, b) => b.updated - a.updated).map(item => item.cwd).filter(Boolean))], [data]);

  if (!data) return <p className="cc-hint">{error || "正在载入对话…"}</p>;
  const active = !!session && isActive(session);
  const mustFork = !!session && session.open;

  return (
    <div className={`cc${view.kind === "empty" ? "" : " has-view"}`}>
      <ClaudeList data={data} selected={view.kind === "session" ? view.id : null} onSelect={id => open({ kind: "session", id })} onNew={cwd => open({ kind: "new", cwd })} onArchive={archive} />
      <section className="cc-main" aria-label="对话内容">
        {view.kind === "empty" ? <div className="cc-empty"><p>从左侧选择一个对话查看进展，或新建对话。</p>{error ? <p className="cc-notice is-error" role="alert">{error}</p> : null}</div> : null}
        {view.kind === "new" ? <NewSession key={view.cwd} cwd={view.cwd} projects={projects} data={data} error={error} onBack={() => open({ kind: "empty" })} onSend={send} /> : null}
        {view.kind === "session" ? (
          <>
            <header className="cc-head">
              <button type="button" className="cc-back" onClick={() => open({ kind: "empty" })}>返回列表</button>
              <div>
                <h1 title={session?.title}>{session?.title ?? "新对话"}</h1>
                {session ? <p>
                  <StatusMark session={session} />
                  {session.host ? <span>{data.hosts.find(host => host.id === session.host)?.label}</span> : null}
                  <span title={session.cwd}>{session.cwd}</span>
                  {parent ? <button type="button" onClick={() => open({ kind: "session", id: parent.id })}>{session.relation === "launch" ? "启动自" : "分叉自"}：{parent.title}</button> : null}
                </p> : null}
              </div>
              {session?.own ? <Button size="sm" variant="danger" disabled={stopping} onClick={() => stop(session.id)}>{stopping ? "正在停止…" : "停止"}</Button> : null}
              {session ? <Button size="sm" variant="secondary" onClick={() => archive(session)}>{session.archived ? "恢复" : "归档"}</Button> : null}
            </header>
            <ClaudeThread key={view.id} id={view.id} running={session?.status === "running"} pending={pending?.id === view.id ? pending : null} />
            {session?.error ? <p className="cc-notice is-error cc-foot">{session.error}</p> : null}
            {error ? <p className="cc-notice is-error cc-foot" role="alert">{error}</p> : null}
            {session ? <ClaudeComposer
              key={`composer-${view.id}`}
              hosts={data.hosts}
              preferredHost={session.host}
              placeholder={mustFork ? "输入内容，将从这里分叉出新对话继续" : "继续这个对话"}
              submitLabel={mustFork ? "分叉并发送" : "发送"}
              note={mustFork ? <p>{active ? "这个对话正在执行。" : "这个对话仍在 Claude 客户端中打开。"}发送会分叉出一个新对话，不影响原对话。</p> : null}
              onSend={options => send(options, { session: session.id, fork: mustFork })}
            /> : null}
          </>
        ) : null}
      </section>
    </div>
  );
}

function NewSession({ cwd, projects, data, error, onBack, onSend }: {
  cwd: string;
  projects: string[];
  data: ClaudeSnapshot;
  error: string;
  onBack: () => void;
  onSend: (options: SendOptions, target: { cwd: string }) => Promise<boolean>;
}) {
  const [path, setPath] = useState(cwd || projects[0] || "");
  return (
    <div className="cc-create">
      <button type="button" className="cc-back" onClick={onBack}>返回列表</button>
      <h1>新建对话</h1>
      <label><span><Icon name="folder" />项目目录</span>
        <input value={path} onChange={event => setPath(event.target.value)} list="cc-projects" placeholder="/home/…" spellCheck={false} />
        <datalist id="cc-projects">{projects.map(item => <option key={item} value={item} />)}</datalist>
      </label>
      {error ? <p className="cc-notice is-error" role="alert">{error}</p> : null}
      <ClaudeComposer hosts={data.hosts} placeholder="描述要让 Claude 做的事" submitLabel="开始" autoFocus disabled={!path.trim()} onSend={options => onSend(options, { cwd: path.trim() })} />
    </div>
  );
}
