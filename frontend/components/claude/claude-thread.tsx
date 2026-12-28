"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { API_PATHS, apiFetch, ApiError } from "../../lib/api";
import { ClaudeMarkdown } from "./claude-markdown";
import { groupEvents, toolSummary, type ClaudeEvent, type ClaudeEventPage } from "./claude-data";

export interface PendingMessage { id: string; text: string; sentAt: number }

function Step({ event, result, live }: { event: ClaudeEvent; result?: ClaudeEvent; live: boolean }) {
  if (event.k === "think") return <details className="cc-step"><summary><b>思考</b><span>{event.x?.split("\n")[0]}</span></summary><pre>{event.x}</pre></details>;
  const state = result ? (result.err ? "失败" : "") : live ? "进行中" : "";
  return (
    <details className={`cc-step${result?.err ? " is-error" : ""}`}>
      <summary><b>{event.name}</b><span>{toolSummary(event)}</span>{state ? <em>{state}</em> : null}</summary>
      {Object.entries(event.input ?? {}).map(([key, value]) => <div key={key}><small>{key}</small><pre>{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre></div>)}
      {result ? <div><small>结果</small><pre>{result.x || "（无输出）"}</pre></div> : null}
    </details>
  );
}

function WorkGroup({ steps, results, live }: { steps: ClaudeEvent[]; results: Map<string, ClaudeEvent>; live: boolean }) {
  const tools = steps.filter(step => step.k === "tool");
  const failed = tools.filter(step => results.get(step.id ?? "")?.err).length;
  const current = tools.at(-1);
  return (
    <details className="cc-work">
      <summary>
        <span className={live ? "cc-work-live" : undefined}>{live && current ? `正在执行 ${current.name}` : tools.length ? `执行了 ${tools.length} 步操作` : "思考过程"}</span>
        {live && current ? <small>{toolSummary(current)}</small> : null}
        {failed ? <small>{failed} 步失败</small> : null}
      </summary>
      <div>{steps.map((step, index) => <Step key={step.id ?? index} event={step} result={results.get(step.id ?? "")} live={live} />)}</div>
    </details>
  );
}

const clock = (value?: string) => value ? new Date(value).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";

/** 对话正文。由父组件以会话 ID 作为 key，切换对话时整体重建。 */
export function ClaudeThread({ id, running, pending }: { id: string; running: boolean; pending: PendingMessage | null }) {
  const [page, setPage] = useState<ClaudeEventPage | null>(null);
  const [error, setError] = useState("");
  const [older, setOlder] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const previousHeight = useRef<number | null>(null);
  const url = `${API_PATHS.claude}/sessions/${id}/events`;

  useEffect(() => {
    let stopped = false;
    let timer = 0;
    let current: ClaudeEventPage | null = null;
    async function poll() {
      let delay = 2500;
      try {
        if (!document.hidden || !current) {
          const next = await apiFetch<ClaudeEventPage>(current ? `${url}?after=${current.end}` : url);
          if (stopped) return;
          setError("");
          if (current && next.revision !== current.revision) {
            current = null;
            delay = 0;
          } else if (!current) {
            current = next;
            setPage(next);
          } else if (next.end > current.end) {
            current = { ...current, end: next.end };
            setPage(value => value && { ...value, events: [...value.events, ...next.events], end: next.end });
            delay = 200;
          }
        }
      } catch (reason) {
        if (stopped) return;
        // 刚创建的对话还没写入服务器，继续等待即可
        if (!(reason instanceof ApiError && reason.status === 404)) setError(reason instanceof Error ? reason.message : "读取失败");
      }
      timer = window.setTimeout(poll, delay);
    }
    void poll();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [url]);

  const events = useMemo(() => page?.events ?? [], [page]);
  const items = useMemo(() => groupEvents(events), [events]);
  const results = useMemo(() => new Map(events.filter(event => event.k === "result").map(event => [event.id ?? "", event])), [events]);
  const showPending = pending && !events.some(event => event.k === "user" && event.x === pending.text && Date.parse(event.t ?? "") > pending.sentAt - 120_000);

  useLayoutEffect(() => {
    const node = scroller.current;
    if (!node) return;
    if (previousHeight.current !== null) {
      node.scrollTop += node.scrollHeight - previousHeight.current;
      previousHeight.current = null;
    } else if (pinned.current) {
      node.scrollTop = node.scrollHeight;
    }
  }, [items, showPending, running]);

  async function loadOlder() {
    if (!page) return;
    setOlder(true);
    try {
      const next = await apiFetch<ClaudeEventPage>(`${url}?before=${page.start}`);
      if (next.revision !== page.revision) return;
      previousHeight.current = scroller.current?.scrollHeight ?? null;
      setPage(value => value && { ...value, events: [...next.events, ...value.events], start: next.start });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "读取失败");
    } finally {
      setOlder(false);
    }
  }

  return (
    <div className="cc-scroll" ref={scroller} onScroll={event => {
      const node = event.currentTarget;
      pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight < 80;
    }}>
      <div className="cc-thread">
        {page && page.start > 0 ? <button type="button" className="cc-more" disabled={older} onClick={loadOlder}>{older ? "正在读取…" : "显示更早的内容"}</button> : null}
        {!page && !error ? <p className="cc-hint">{pending ? "已启动，正在等待服务器写入对话…" : "正在读取对话…"}</p> : null}
        {items.map((item, index) => {
          if (item.kind === "work") return <WorkGroup key={item.key} steps={item.steps} results={results} live={running && index === items.length - 1} />;
          const { event } = item;
          if (event.k === "user") return <div className="cc-user" key={item.key} title={clock(event.t)}><span className="visually-hidden">你：</span>{event.x}</div>;
          if (event.k === "notice") return event.more
            ? <details className="cc-notice" key={item.key}><summary>{event.x}</summary><ClaudeMarkdown text={event.more} /></details>
            : <p className={`cc-notice${event.err ? " is-error" : ""}`} key={item.key}>{event.x}</p>;
          return <div className="cc-reply" key={item.key} title={clock(event.t)}><ClaudeMarkdown text={event.x ?? ""} /></div>;
        })}
        {showPending ? <div className="cc-user">{pending.text}</div> : null}
        {running || showPending ? <p className="cc-working" role="status"><i aria-hidden />{running ? "Claude 正在执行" : "正在启动"}</p> : null}
        {error ? <p className="cc-notice is-error" role="alert">{error}</p> : null}
      </div>
    </div>
  );
}
