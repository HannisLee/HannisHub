"use client";

import { useMemo, useState } from "react";
import { Icon } from "../ui/icon";
import { buildProjects, isActive, relativeTime, STATUS_LABEL, type ClaudeSession, type ClaudeSnapshot, type SessionNode } from "./claude-data";

const COLLAPSE_KEY = "hannishub:claude-collapsed";
const PREVIEW = 8;

function readCollapsed(): Set<string> {
  try {
    return new Set(JSON.parse(window.localStorage.getItem(COLLAPSE_KEY) || "[]") as string[]);
  } catch {
    return new Set();
  }
}

export function StatusMark({ session }: { session: ClaudeSession }) {
  return <span className={`cc-status is-${session.status}`}><i aria-hidden />{STATUS_LABEL[session.status]}</span>;
}

interface ListProps {
  data: ClaudeSnapshot;
  selected: string | null;
  onSelect: (id: string) => void;
  onNew: (cwd: string) => void;
  onArchive: (session: ClaudeSession) => void;
}

export function ClaudeList({ data, selected, onSelect, onNew, onArchive }: ListProps) {
  const [search, setSearch] = useState("");
  const [archived, setArchived] = useState(false);
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const query = search.trim().toLowerCase();
  const projects = useMemo(() => buildProjects(data.sessions.filter(session => session.archived === archived
    && (!query || `${session.title}\n${session.cwd}`.toLowerCase().includes(query)))), [data.sessions, archived, query]);
  const running = data.sessions.filter(isActive).length;

  function toggle(key: string) {
    const next = new Set(collapsed);
    if (!next.delete(key)) next.add(key);
    setCollapsed(next);
    try { window.localStorage.setItem(COLLAPSE_KEY, JSON.stringify([...next])); } catch { /* 浏览器禁用存储时仅本次有效 */ }
  }

  function renderNode(node: SessionNode, depth: number) {
    const { session, children } = node;
    const folded = !query && collapsed.has(session.id);
    const hiddenRunning = folded && node.running > Number(isActive(session));
    return (
      <li key={session.id}>
        <div className={`cc-row${session.id === selected ? " is-selected" : ""}`} style={{ paddingLeft: 10 + Math.min(depth, 6) * 18 }}>
          {children.length
            ? <button type="button" className="cc-fold" aria-expanded={!folded} aria-label={folded ? "展开子对话" : "收起子对话"} onClick={() => toggle(session.id)}><Icon name="chevronDown" /></button>
            : <span className="cc-fold" />}
          <button type="button" className="cc-row-main" aria-current={session.id === selected || undefined} onClick={() => onSelect(session.id)} title={session.title}>
            <span className="cc-row-title">{session.title}</span>
            <span className="cc-row-meta">
              <StatusMark session={session} />
              {hiddenRunning ? <span className="cc-status is-running"><i aria-hidden />子对话执行中</span> : null}
              {depth ? <span>{session.relation === "launch" ? "子任务" : "分叉"}</span> : null}
              <span>{relativeTime(session.updated)}</span>
              {session.host ? <span>{session.host}</span> : null}
            </span>
          </button>
          <button type="button" className="cc-row-action" onClick={() => onArchive(session)} title={children.length ? "连同子对话一起处理" : undefined}>{archived ? "恢复" : "归档"}</button>
        </div>
        {children.length && !folded ? <ul>{children.map(child => renderNode(child, depth + 1))}</ul> : null}
      </li>
    );
  }

  return (
    <nav className="cc-list" aria-label="Claude 对话列表">
      <div className="cc-list-head">
        <button type="button" className="cc-new" onClick={() => onNew("")}><Icon name="plus" />新建对话</button>
        <input type="search" value={search} onChange={event => setSearch(event.target.value)} placeholder="搜索标题或目录" aria-label="搜索对话" />
        <div className="cc-tabs" role="group" aria-label="对话范围">
          <button type="button" aria-pressed={!archived} onClick={() => setArchived(false)}>对话</button>
          <button type="button" aria-pressed={archived} onClick={() => setArchived(true)}>已归档</button>
          <span>{running ? `${running} 个执行中` : "没有执行中的对话"}</span>
        </div>
      </div>
      <div className="cc-tree">
        {data.hosts.filter(host => host.error).map(host => <p className="cc-host-error" key={host.id} title={host.error}>{host.label}连接失败，状态可能不是最新</p>)}
        {data.loading ? <p className="cc-hint">正在读取服务器上的历史对话…</p> : null}
        {projects.map(project => {
          const folded = !query && collapsed.has(project.cwd);
          const all = query || expanded.has(project.cwd);
          const visible = all ? project.trees : project.trees.filter((tree, index) => index < PREVIEW || tree.running);
          return (
            <section key={project.cwd}>
              <div className="cc-project">
                <button type="button" onClick={() => toggle(project.cwd)} aria-expanded={!folded} title={project.cwd}>
                  <Icon name="folder" /><strong>{project.label}</strong>
                  <span>{project.running ? `${project.running} 个执行中` : project.trees.length}</span>
                </button>
                {archived ? null : <button type="button" className="cc-project-new" onClick={() => onNew(project.cwd)} aria-label={`在 ${project.label} 中新建对话`} title="在此项目中新建对话"><Icon name="plus" /></button>}
              </div>
              {folded ? null : <ul>{visible.map(tree => renderNode(tree, 0))}</ul>}
              {!folded && visible.length < project.trees.length ? <button type="button" className="cc-more" onClick={() => setExpanded(new Set(expanded).add(project.cwd))}>显示其余 {project.trees.length - visible.length} 个</button> : null}
            </section>
          );
        })}
        {!projects.length && !data.loading ? <p className="cc-hint">{query ? "没有匹配的对话" : archived ? "还没有归档的对话" : "还没有对话"}</p> : null}
      </div>
    </nav>
  );
}
