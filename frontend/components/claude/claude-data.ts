export type SessionStatus = "running" | "waiting" | "done" | "interrupted" | "stopped" | "error";

export interface ClaudeSession {
  id: string;
  title: string;
  cwd: string;
  model: string;
  created: number | null;
  updated: number;
  archived: boolean;
  status: SessionStatus;
  /** 最近一次运行所在服务器，历史对话可能未知 */
  host: string;
  /** 仍有客户端打开着这个对话 */
  open: boolean;
  /** 由本页面启动且正在运行，可以停止 */
  own: boolean;
  error: string;
  parent: string | null;
  relation: "fork" | "launch" | null;
}

export interface ClaudeHost { id: string; label: string; error: string }

export interface ClaudeSnapshot {
  sessions: ClaudeSession[];
  hosts: ClaudeHost[];
  synced: number;
  loading: boolean;
}

export interface ClaudeEvent {
  k: "user" | "text" | "think" | "tool" | "result" | "notice";
  t?: string;
  x?: string;
  id?: string;
  name?: string;
  input?: Record<string, unknown>;
  err?: number;
  more?: string;
}

export interface ClaudeEventPage { events: ClaudeEvent[]; start: number; end: number; revision: number }

export const STATUS_LABEL: Record<SessionStatus, string> = {
  running: "执行中",
  waiting: "等待确认",
  done: "已完成",
  interrupted: "异常中断",
  stopped: "已停止",
  error: "出错",
};

export interface SessionNode { session: ClaudeSession; children: SessionNode[]; latest: number; running: number }
export interface ProjectNode { cwd: string; label: string; trees: SessionNode[]; latest: number; running: number }

export const isActive = (session: ClaudeSession) => session.status === "running" || session.status === "waiting";

/** 按项目目录组织会话：分叉和子任务缩进在父对话下，跟随根对话所在的项目 */
export function buildProjects(sessions: ClaudeSession[]): ProjectNode[] {
  const nodes = new Map(sessions.map(session => [session.id, { session, children: [], latest: session.updated, running: Number(isActive(session)) } as SessionNode]));
  const roots: SessionNode[] = [];
  for (const node of nodes.values()) {
    const parent = node.session.parent ? nodes.get(node.session.parent) : undefined;
    (parent ? parent.children : roots).push(node);
  }
  const settle = (node: SessionNode) => {
    for (const child of node.children) {
      settle(child);
      node.latest = Math.max(node.latest, child.latest);
      node.running += child.running;
    }
    node.children.sort((a, b) => b.latest - a.latest);
  };
  const projects = new Map<string, ProjectNode>();
  for (const root of roots) {
    settle(root);
    const cwd = root.session.cwd || "未知目录";
    const project = projects.get(cwd) ?? { cwd, label: "", trees: [], latest: 0, running: 0 };
    project.trees.push(root);
    project.latest = Math.max(project.latest, root.latest);
    project.running += root.running;
    projects.set(cwd, project);
  }
  const result = [...projects.values()];
  const base = (cwd: string, depth: number) => cwd.split("/").filter(Boolean).slice(-depth).join("/") || cwd;
  for (const project of result) {
    // 目录同名时多显示一级，便于区分
    const duplicate = result.some(other => other !== project && base(other.cwd, 1) === base(project.cwd, 1));
    project.label = base(project.cwd, duplicate ? 2 : 1);
    project.trees.sort((a, b) => b.latest - a.latest);
  }
  return result.sort((a, b) => b.latest - a.latest);
}

export function relativeTime(seconds: number): string {
  if (!seconds) return "";
  const gap = Date.now() / 1000 - seconds;
  if (gap < 60) return "刚刚";
  if (gap < 3600) return `${Math.floor(gap / 60)} 分钟前`;
  if (gap < 86400) return `${Math.floor(gap / 3600)} 小时前`;
  if (gap < 86400 * 7) return `${Math.floor(gap / 86400)} 天前`;
  return new Date(seconds * 1000).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });
}

export type ThreadItem =
  | { kind: "message"; key: string; event: ClaudeEvent }
  | { kind: "work"; key: string; steps: ClaudeEvent[] };

/** 把连续的思考与工具调用合并为一组，正文消息单独成项 */
export function groupEvents(events: ClaudeEvent[]): ThreadItem[] {
  const items: ThreadItem[] = [];
  const seen = new Map<string, number>();
  events.forEach(event => {
    if (event.k === "result") return;
    // 键只取自内容，向前加载更早的消息时已有节点不会重建
    const base = `${event.t}-${event.k}-${event.id ?? event.x?.length}`;
    const count = seen.get(base) ?? 0;
    seen.set(base, count + 1);
    const key = `${base}-${count}`;
    if (event.k === "tool" || event.k === "think") {
      const last = items.at(-1);
      if (last?.kind === "work") last.steps.push(event);
      else items.push({ kind: "work", key, steps: [event] });
    } else {
      items.push({ kind: "message", key, event });
    }
  });
  return items;
}

/** 工具调用的一行摘要：优先取说明，其次命令、路径等关键参数 */
export function toolSummary(event: ClaudeEvent): string {
  const input = event.input ?? {};
  for (const key of ["description", "command", "file_path", "path", "pattern", "query", "url", "skill", "prompt"]) {
    const value = input[key];
    if (typeof value === "string" && value.trim()) return value.trim().split("\n")[0];
  }
  return "";
}
