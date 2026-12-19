/** 待办进度时间轴与排序纯函数（无浏览器副作用，便于单元测试）。 */

export type TimestampValue = number | string;

export interface ProgressRecord {
  id: string;
  text: string;
  created_at: TimestampValue;
  updated_at?: TimestampValue;
}

export interface TimelineItem {
  id: string;
  text: string;
  createdAt: number | null;
  isoTime: string | null;
  kind: "anchor" | "same-day" | "unknown";
  dateText: string;
  dateTimeText: string;
  timeText: string;
  deltaText: string;
}

export type TodoSortMode = "manual" | "priority" | "updated" | "due";

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

/** 将 Unix 秒数或 ISO 8601 时间字符串统一转换为 Unix 秒数，无效值返回 null。 */
export function toEpochSeconds(value: unknown): number | null {
  if (typeof value === "number") {
    if (!Number.isFinite(value) || value <= 0) return null;
    return Number.isNaN(new Date(value * 1000).getTime()) ? null : value;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    const ms = Date.parse(trimmed);
    if (!Number.isFinite(ms) || ms <= 0) return null;
    return ms / 1000;
  }
  return null;
}

/** 将进度记录按真实时间戳从早到晚排序；相同时间戳保持原有相对顺序。 */
export function sortProgressEntries<T extends ProgressRecord>(entries: readonly T[]): T[] {
  return entries
    .map((entry, index) => ({ entry, index, ts: toEpochSeconds(entry.created_at) }))
    .sort((a, b) => {
      if (a.ts !== null && b.ts !== null) {
        return a.ts - b.ts || a.index - b.index;
      }
      if ((a.ts !== null) !== (b.ts !== null)) return a.ts !== null ? -1 : 1;
      return a.index - b.index;
    })
    .map(item => item.entry);
}

/** 合并两组进度记录（按 id 去重）并保持时间顺序稳定。 */
export function mergeProgressEntries<T extends ProgressRecord>(saved: readonly T[], current: readonly T[]): T[] {
  const byId = new Map<string, T>();
  for (const entry of saved) byId.set(entry.id, entry);
  for (const entry of current) byId.set(entry.id, entry);
  return sortProgressEntries([...byId.values()]);
}

/** 将秒数间隔格式化为紧凑短格式（如 +5m、+1h30m、+<1m）。 */
export function formatDurationShort(diffSeconds: number): string {
  if (!Number.isFinite(diffSeconds) || diffSeconds < 0) return "";
  if (diffSeconds < 60) return "+<1m";
  const totalMinutes = Math.floor(diffSeconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours === 0) return `+${minutes}m`;
  if (minutes === 0) return `+${hours}h`;
  return `+${hours}h${minutes}m`;
}

/** 构建完整进度时间轴：首条与跨日显示 YYYY-MM-DD 与 HH:mm，同日后续显示 +时长 与 HH:mm。 */
export function buildProgressTimeline(entries: readonly ProgressRecord[]): TimelineItem[] {
  const sorted = sortProgressEntries(entries);
  let prevValid: { createdAt: number; dayKey: string } | null = null;

  return sorted.map(entry => {
    const ts = toEpochSeconds(entry.created_at);
    if (ts === null) {
      prevValid = null;
      return {
        id: entry.id,
        text: entry.text,
        createdAt: null,
        isoTime: null,
        kind: "unknown",
        dateText: "时间未知",
        dateTimeText: "时间未知",
        timeText: "—",
        deltaText: "",
      };
    }

    const date = new Date(ts * 1000);
    const dayKey = `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
    const timeText = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
    const dateTimeText = `${dayKey} ${timeText}`;
    const isoTime = date.toISOString();

    if (prevValid !== null && prevValid.dayKey === dayKey) {
      const diffSeconds = Math.max(0, ts - prevValid.createdAt);
      const deltaText = formatDurationShort(diffSeconds);
      prevValid = { createdAt: ts, dayKey };
      return {
        id: entry.id,
        text: entry.text,
        createdAt: ts,
        isoTime,
        kind: "same-day",
        dateText: "",
        dateTimeText,
        timeText,
        deltaText,
      };
    }

    prevValid = { createdAt: ts, dayKey };
    return {
      id: entry.id,
      text: entry.text,
      createdAt: ts,
      isoTime,
      kind: "anchor",
      dateText: dayKey,
      dateTimeText,
      timeText,
      deltaText: "",
    };
  });
}

export interface SortableTodo {
  priority: number;
  due_date: string;
  sort: number;
  created_at: TimestampValue;
  updated_at: TimestampValue;
}

/** 按指定模式稳定排序待办。 */
export function sortTodoItems<T extends SortableTodo>(items: readonly T[], mode: TodoSortMode = "manual"): T[] {
  const copy = [...items];
  const createdTs = (item: T) => toEpochSeconds(item.created_at) ?? 0;
  const updatedTs = (item: T) => toEpochSeconds(item.updated_at) ?? createdTs(item);
  const byManual = (a: T, b: T) => a.sort - b.sort || createdTs(a) - createdTs(b);
  if (mode === "due") {
    copy.sort((a, b) => (a.due_date || "9999").localeCompare(b.due_date || "9999") || byManual(a, b));
  } else if (mode === "priority") {
    copy.sort((a, b) => (b.priority || 2) - (a.priority || 2) || byManual(a, b));
  } else if (mode === "updated") {
    copy.sort((a, b) => updatedTs(b) - updatedTs(a) || byManual(a, b));
  } else {
    copy.sort(byManual);
  }
  return copy;
}

/** 阻塞中的任务稳定置顶：组内其余条目保持传入顺序（通常为手动顺序）。 */
export function blockedFirst<T extends { status?: string }>(items: readonly T[]): T[] {
  return [...items.filter(item => item.status === "blocked"), ...items.filter(item => item.status !== "blocked")];
}

/** 本地日历日期 YYYY-MM-DD 前后平移若干天（按日历计算，不受夏令时影响）。 */
export function shiftDay(day: string, delta: number): string {
  const [y, m, d] = day.split("-").map(Number);
  const date = new Date(y, m - 1, d + delta);
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

/** 是否属于「今天」视图（调用方只传未完成的待办）：
 *  今天或更早加入「今天」且仍未完成的（昨天及之前未做完的会顺延），以及截止日期不晚于今天的。
 *  加入日期晚于今天（未来）的不算。 */
export function belongsToToday(todo: { my_day: string; due_date: string }, today: string): boolean {
  return (Boolean(todo.my_day) && todo.my_day <= today) || (Boolean(todo.due_date) && todo.due_date <= today);
}

/** 进度时间的相对显示：今天只显示 HH:MM，昨天显示「昨天 HH:MM」，更早显示 MM-DD HH:MM（非今年带年份）。 */
export function progressTimeLabel(item: Pick<TimelineItem, "kind" | "dateTimeText" | "timeText">, today: string): string {
  if (item.kind === "unknown") return "时间未知";
  const day = item.dateTimeText.slice(0, 10);
  if (day === today) return item.timeText;
  if (day === shiftDay(today, -1)) return `昨天 ${item.timeText}`;
  const [year, month, date] = day.split("-");
  const prefix = year === today.slice(0, 4) ? "" : `${year}-`;
  return `${prefix}${month}-${date} ${item.timeText}`;
}
