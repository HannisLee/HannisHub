/**
 * 网页终端分组布局：最多横向 3 列 × 竖向 2 行，支持规整网格与每列独立 1/2 行的非对称布局（如左 2 右 1）。
 * 标签可以是终端会话 id，也可以是停靠的功能面板（提示词 PROMPT_TAB、文档查看 DOCS_TAB）。
 * 布局只保存在本机浏览器 localStorage，不影响终端后台。所有函数都是纯函数，返回新对象。
 */

export const PROMPT_TAB = "__prompt__";
export const DOCS_TAB = "__docs__";
export const DOCS_TAB_PREFIX = "__docs__:";
export const MAX_COLS = 3;
export const MAX_ROWS = 2;

export function isDocsTab(id: string | null | undefined): boolean {
  return typeof id === "string" && (id === DOCS_TAB || id.startsWith(DOCS_TAB_PREFIX));
}

export function isPanelTab(id: string | null | undefined): boolean {
  return id === PROMPT_TAB || isDocsTab(id);
}

export function listDocsTabs(layout: TerminalLayout): string[] {
  return layout.groups.flatMap(group => group.tabs.filter(id => isDocsTab(id)));
}

export function nextDocsTabId(layout: TerminalLayout): string {
  const existing = new Set(listDocsTabs(layout));
  for (let n = 1; n < 1000; n += 1) {
    const candidate = `${DOCS_TAB_PREFIX}${n}`;
    if (!existing.has(candidate)) return candidate;
  }
  return `${DOCS_TAB_PREFIX}${Date.now()}`;
}

const LAYOUT_STORAGE_KEY = "hannishub_terminal_layout";
// 旧版单标签栏的排序与活动标签，首次载入时迁移到第一个分组
const LEGACY_ORDER_KEY = "hannishub_terminal_order";
const LEGACY_ACTIVE_KEY = "hannishub_terminal_active";

export interface TerminalGroup {
  tabs: string[];
  active: string | null;
}

export interface TerminalLayout {
  cols: number;
  rows: number;
  /** 每列各自的行数（1 或 2），长度等于 cols；全部相等时为规整网格 */
  colRows: number[];
  /** 每列 / 每行的相对宽高（fr），拖动分隔条时调整 */
  colSizes: number[];
  rowSizes: number[];
  /** 按行优先排列存在的格位：先排第 0 行各列，再排第 1 行中 colRows[c] === 2 的列 */
  groups: TerminalGroup[];
  focused: number;
  /** 临时最大化的分组，null 表示正常网格 */
  zoomed: number | null;
}

export interface AsymmetricPreset {
  id: string;
  label: string;
  shortLabel: string;
  colRows: number[];
  colSizes: number[];
}

export const ASYMMETRIC_PRESETS: readonly AsymmetricPreset[] = [
  { id: "2-1", label: "左 2 右 1（左上下终端 + 右半屏整高）", shortLabel: "左2右1", colRows: [2, 1], colSizes: [1, 1] },
  { id: "1-2", label: "左 1 右 2（左半屏整高 + 右上下终端）", shortLabel: "左1右2", colRows: [1, 2], colSizes: [1, 1] },
  { id: "2-2-1", label: "左 2 中 2 右 1（四终端 + 最右整高）", shortLabel: "2·2·1", colRows: [2, 2, 1], colSizes: [1, 1, 1] },
];

function clampInt(value: unknown, min: number, max: number, fallback: number): number {
  const number = typeof value === "number" && Number.isFinite(value) ? Math.round(value) : fallback;
  return Math.min(Math.max(number, min), max);
}

function sizesOf(value: unknown, count: number): number[] {
  const list = Array.isArray(value) ? value : [];
  return Array.from({ length: count }, (_, index) => {
    const item = list[index];
    return typeof item === "number" && Number.isFinite(item) && item > 0.05 ? item : 1;
  });
}

function normalizeColRows(raw: unknown, cols: number, fallbackRows: number): number[] {
  const list = Array.isArray(raw) ? raw : [];
  return Array.from({ length: cols }, (_, index) => clampInt(list[index], 1, MAX_ROWS, fallbackRows));
}

function emptyGroups(count: number): TerminalGroup[] {
  return Array.from({ length: count }, () => ({ tabs: [], active: null }));
}

/** 计算每个分组索引对应的 (col, row, spanFull)；规整网格下顺序与旧版 row * cols + col 完全一致 */
export function groupCoords(colRows: readonly number[]): Array<{ col: number; row: number; spanFull: boolean }> {
  const maxRows = Math.max(1, ...colRows);
  const coords: Array<{ col: number; row: number; spanFull: boolean }> = [];
  for (let row = 0; row < maxRows; row += 1) {
    for (let col = 0; col < colRows.length; col += 1) {
      if (row < colRows[col]) {
        coords.push({ col, row, spanFull: maxRows > 1 && colRows[col] === 1 });
      }
    }
  }
  return coords;
}

export function isUniformLayout(layout: Pick<TerminalLayout, "colRows">): boolean {
  return layout.colRows.every(r => r === layout.colRows[0]);
}

export function layoutLabel(layout: Pick<TerminalLayout, "cols" | "rows" | "colRows">): string {
  if (isUniformLayout(layout)) return `${layout.cols} × ${layout.rows}`;
  const preset = ASYMMETRIC_PRESETS.find(
    item => item.colRows.length === layout.colRows.length && item.colRows.every((r, i) => r === layout.colRows[i]),
  );
  return preset ? preset.shortLabel : layout.colRows.join("·");
}

export function defaultLayout(): TerminalLayout {
  return { cols: 1, rows: 1, colRows: [1], colSizes: [1], rowSizes: [1], groups: emptyGroups(1), focused: 0, zoomed: null };
}

/** 校正任意来源（本地存储、旧版本）的布局：数量匹配、标签去重、活动标签有效 */
export function normalizeLayout(raw: unknown): TerminalLayout {
  const source = (raw && typeof raw === "object" ? raw : {}) as Partial<TerminalLayout>;
  const cols = clampInt(source.cols, 1, MAX_COLS, 1);
  const rawRows = clampInt(source.rows, 1, MAX_ROWS, 1);
  const colRows = normalizeColRows(source.colRows, cols, rawRows);
  const rows = Math.max(1, ...colRows);
  const count = colRows.reduce((sum, r) => sum + r, 0);
  const seen = new Set<string>();
  const rawGroups = Array.isArray(source.groups) ? source.groups : [];
  const groups = Array.from({ length: count }, (_, index) => {
    const group = rawGroups[index] as Partial<TerminalGroup> | undefined;
    const tabs = (Array.isArray(group?.tabs) ? group.tabs : []).filter((id): id is string => {
      if (typeof id !== "string" || !id || seen.has(id)) return false;
      seen.add(id);
      return true;
    });
    const active = typeof group?.active === "string" && tabs.includes(group.active) ? group.active : tabs[0] ?? null;
    return { tabs, active };
  });
  const zoomed = typeof source.zoomed === "number" && source.zoomed >= 0 && source.zoomed < count && count > 1 ? source.zoomed : null;
  return {
    cols,
    rows,
    colRows,
    colSizes: sizesOf(source.colSizes, cols),
    rowSizes: sizesOf(source.rowSizes, rows),
    groups,
    focused: clampInt(source.focused, 0, count - 1, 0),
    zoomed,
  };
}

export function loadLayout(): TerminalLayout {
  try {
    const raw = window.localStorage.getItem(LAYOUT_STORAGE_KEY);
    if (raw) return normalizeLayout(JSON.parse(raw));
    const order: unknown = JSON.parse(window.localStorage.getItem(LEGACY_ORDER_KEY) || "[]");
    const tabs = Array.isArray(order) ? order.filter((id): id is string => typeof id === "string") : [];
    const active = window.localStorage.getItem(LEGACY_ACTIVE_KEY);
    return normalizeLayout({ groups: [{ tabs, active }] });
  } catch {
    return defaultLayout();
  }
}

export function saveLayout(layout: TerminalLayout): void {
  try {
    window.localStorage.setItem(LAYOUT_STORAGE_KEY, JSON.stringify(layout));
  } catch {
    return;
  }
}

export function groupOfTab(layout: TerminalLayout, id: string): number {
  return layout.groups.findIndex(group => group.tabs.includes(id));
}

function withGroups(layout: TerminalLayout, groups: TerminalGroup[]): TerminalLayout {
  return { ...layout, groups };
}

/** 从组内移除标签；若它是活动标签，改为激活相邻标签 */
function dropFromGroup(group: TerminalGroup, id: string): TerminalGroup {
  const index = group.tabs.indexOf(id);
  if (index < 0) return group;
  const tabs = group.tabs.filter(item => item !== id);
  const active = group.active === id ? tabs[Math.min(index, tabs.length - 1)] ?? null : group.active;
  return { tabs, active };
}

/**
 * 与服务端会话列表对齐：删除已不存在的会话标签（功能面板标签保留），
 * 新出现的会话（其他页面或设备新建）追加到当前聚焦分组。
 */
export function reconcileLayout(layout: TerminalLayout, sessionIds: string[]): TerminalLayout {
  const alive = new Set(sessionIds);
  let changed = false;
  let groups = layout.groups.map(group => {
    let next = group;
    for (const id of group.tabs) {
      if (!isPanelTab(id) && !alive.has(id)) {
        next = dropFromGroup(next, id);
        changed = true;
      }
    }
    return next;
  });
  const placed = new Set(groups.flatMap(group => group.tabs));
  const missing = sessionIds.filter(id => !placed.has(id));
  if (missing.length) {
    changed = true;
    groups = groups.map((group, index) => (index === layout.focused
      ? { tabs: [...group.tabs, ...missing], active: group.active ?? missing[0] }
      : group));
  }
  return changed ? withGroups(layout, groups) : layout;
}

export function removeTab(layout: TerminalLayout, id: string): TerminalLayout {
  const index = groupOfTab(layout, id);
  if (index < 0) return layout;
  return withGroups(layout, layout.groups.map((group, g) => (g === index ? dropFromGroup(group, id) : group)));
}

/** 把标签加入指定分组末尾（已在其他分组则先移出），并激活、聚焦该分组 */
export function addTab(layout: TerminalLayout, id: string, groupIndex = layout.focused): TerminalLayout {
  return moveTab(layout, id, groupIndex, null, false);
}

/**
 * 移动标签：targetId 为 null 时放到分组末尾，否则放到 targetId 之前（after 为 true 时之后）。
 * 跨组移动后目标组激活该标签并获得焦点；原分组改为激活相邻标签。
 */
export function moveTab(layout: TerminalLayout, id: string, groupIndex: number, targetId: string | null, after: boolean): TerminalLayout {
  if (groupIndex < 0 || groupIndex >= layout.groups.length || id === targetId) return layout;
  const groups = layout.groups.map(group => dropFromGroup(group, id));
  const target = groups[groupIndex];
  const tabs = [...target.tabs];
  const position = targetId ? tabs.indexOf(targetId) : -1;
  tabs.splice(position < 0 ? tabs.length : position + (after ? 1 : 0), 0, id);
  groups[groupIndex] = { tabs, active: id };
  return { ...layout, groups, focused: groupIndex, zoomed: layout.zoomed === null ? null : groupIndex };
}

export function activateTab(layout: TerminalLayout, id: string): TerminalLayout {
  const index = groupOfTab(layout, id);
  if (index < 0) return layout;
  const group = layout.groups[index];
  if (group.active === id && layout.focused === index) return layout;
  return { ...layout, focused: index, groups: layout.groups.map((item, g) => (g === index ? { ...item, active: id } : item)) };
}

export function focusGroup(layout: TerminalLayout, index: number): TerminalLayout {
  return layout.focused === index || index < 0 || index >= layout.groups.length ? layout : { ...layout, focused: index };
}

/**
 * 切换到指定的每列行数分布（同时覆盖规整网格与非对称预设）：
 * 保留仍在范围内的分组位置，被裁掉的格子中的标签并入同一行或同一列最近的保留分组，不丢失任何终端。
 */
export function applyColRows(layout: TerminalLayout, rawColRows: readonly number[], nextColSizes?: readonly number[]): TerminalLayout {
  const nextCols = clampInt(rawColRows.length, 1, MAX_COLS, 1);
  const nextColRows = normalizeColRows(rawColRows, nextCols, 1);
  const nextRows = Math.max(1, ...nextColRows);
  const sameShape =
    nextCols === layout.cols
    && nextColRows.length === layout.colRows.length
    && nextColRows.every((r, i) => r === layout.colRows[i]);
  if (sameShape && !nextColSizes) return layout;

  const oldCoords = groupCoords(layout.colRows);
  const newCoords = groupCoords(nextColRows);
  const coordToIndex = new Map<string, number>();
  newCoords.forEach((coord, idx) => coordToIndex.set(`${coord.col},${coord.row}`, idx));

  const mapIndex = (g: number) => {
    const old = oldCoords[g] ?? { col: 0, row: 0 };
    const col = Math.min(old.col, nextCols - 1);
    const row = Math.min(old.row, nextColRows[col] - 1);
    return coordToIndex.get(`${col},${row}`) ?? 0;
  };

  const groups = emptyGroups(newCoords.length);
  layout.groups.forEach((group, g) => {
    const old = oldCoords[g] ?? { col: 0, row: 0 };
    const targetIdx = mapIndex(g);
    const target = groups[targetIdx];
    const keepsPosition = old.col < nextCols && old.row < nextColRows[old.col];
    target.tabs.push(...group.tabs);
    if (keepsPosition || !target.active) target.active = group.active ?? target.active;
  });

  const colSizes = nextColSizes
    ? sizesOf(nextColSizes, nextCols)
    : Array.from({ length: nextCols }, (_, index) => layout.colSizes[index] ?? 1);
  const rowSizes = Array.from({ length: nextRows }, (_, index) => layout.rowSizes[index] ?? 1);
  return normalizeLayout({
    cols: nextCols,
    rows: nextRows,
    colRows: nextColRows,
    colSizes,
    rowSizes,
    groups,
    focused: mapIndex(layout.focused),
    zoomed: null,
  });
}

/** 改变规整网格行列数 */
export function resizeGrid(layout: TerminalLayout, cols: number, rows: number): TerminalLayout {
  const nextCols = clampInt(cols, 1, MAX_COLS, 1);
  const nextRows = clampInt(rows, 1, MAX_ROWS, 1);
  return applyColRows(layout, Array.from({ length: nextCols }, () => nextRows));
}

export function resetSizes(layout: TerminalLayout): TerminalLayout {
  return { ...layout, colSizes: layout.colSizes.map(() => 1), rowSizes: layout.rowSizes.map(() => 1) };
}

/**
 * 拖动分隔条：把相邻两轨（index 与 index + 1）的总量按 ratio（0~1，前一轨占比）重新分配，
 * 每轨不少于 minRatio。
 */
export function splitSizes(sizes: number[], index: number, ratio: number, minRatio = 0.12): number[] {
  if (index < 0 || index + 1 >= sizes.length) return sizes;
  const pair = sizes[index] + sizes[index + 1];
  const clamped = Math.min(Math.max(ratio, minRatio), 1 - minRatio);
  const next = [...sizes];
  next[index] = pair * clamped;
  next[index + 1] = pair * (1 - clamped);
  return next;
}

/** 功能面板停靠位置：优先最后一个空分组，否则最右侧/最后一组 */
export function dockTarget(layout: TerminalLayout): number {
  for (let index = layout.groups.length - 1; index >= 0; index -= 1) {
    if (!layout.groups[index].tabs.length) return index;
  }
  return layout.groups.length - 1;
}

/** CSS Grid 轨道：列为「内容 | 6px 分隔条 | 内容…」，行为「标签栏 | 内容 | 分隔条 | 标签栏 | 内容」 */
export const SPLITTER_PX = 6;
export const TABBAR_PX = 36;

export function gridTemplate(layout: TerminalLayout): { columns: string; rows: string } {
  if (layout.zoomed !== null) return { columns: "minmax(0, 1fr)", rows: `${TABBAR_PX}px minmax(0, 1fr)` };
  const columns = layout.colSizes.map(size => `minmax(0, ${size.toFixed(4)}fr)`).join(` ${SPLITTER_PX}px `);
  const rows = layout.rowSizes.map(size => `${TABBAR_PX}px minmax(0, ${size.toFixed(4)}fr)`).join(` ${SPLITTER_PX}px `);
  return { columns, rows };
}

/** 分组在网格中的位置（1 起始的 grid line）；最大化时其他分组返回 null；整高列跨第 2~5 行 */
export function groupCell(layout: TerminalLayout, index: number): { column: number; tabRow: number; bodyRow: string | number } | null {
  if (layout.zoomed !== null) return index === layout.zoomed ? { column: 1, tabRow: 1, bodyRow: 2 } : null;
  const coord = groupCoords(layout.colRows)[index];
  if (!coord) return null;
  const column = coord.col * 2 + 1;
  const tabRow = coord.row * 3 + 1;
  const bodyRow = coord.spanFull ? `2 / ${layout.rows * 3}` : coord.row * 3 + 2;
  return { column, tabRow, bodyRow };
}

/**
 * 停靠功能面板（提示词 / 文档）：有空分组时放入最后一个空分组；否则在列数未满时向右加一整列放入新列；
 * 已是 3 列时作为标签放入右下角分组。
 */
export function dockPanel(layout: TerminalLayout, tabId: string, ratio = 0.5, fullHeightCol = false): TerminalLayout {
  if (groupOfTab(layout, tabId) >= 0) return activateTab(layout, tabId);
  const hasEmpty = layout.groups.some(group => !group.tabs.length);
  if (hasEmpty || layout.cols >= MAX_COLS) return addTab(layout, tabId, dockTarget(layout));
  const average = layout.colSizes.reduce((sum, size) => sum + size, 0) / layout.cols;
  const nextColRows = [...layout.colRows, fullHeightCol ? 1 : layout.rows];
  const nextColSizes = [...layout.colSizes, average * ratio];
  const expanded = applyColRows(layout, nextColRows, nextColSizes);
  // 找到新列顶部的分组索引
  const coords = groupCoords(expanded.colRows);
  const targetIdx = coords.findIndex(coord => coord.col === expanded.cols - 1 && coord.row === 0);
  return addTab(expanded, tabId, targetIdx >= 0 ? targetIdx : expanded.groups.length - 1);
}

/** 取消停靠功能面板：移除标签；若最右一列因此整列为空，则顺带收起这一列 */
export function undockPanel(layout: TerminalLayout, tabId: string): TerminalLayout {
  const index = groupOfTab(layout, tabId);
  if (index < 0) return layout;
  const coords = groupCoords(layout.colRows);
  const removedCol = coords[index]?.col ?? -1;
  const next = removeTab(layout, tabId);
  const lastCol = next.cols - 1;
  const columnEmpty = next.groups.every((group, g) => coords[g]?.col !== lastCol || !group.tabs.length);
  if (next.cols > 1 && removedCol === lastCol && columnEmpty) {
    return applyColRows(next, next.colRows.slice(0, -1), next.colSizes.slice(0, -1));
  }
  return next;
}

export function dockPrompt(layout: TerminalLayout): TerminalLayout {
  return dockPanel(layout, PROMPT_TAB, 0.5, false);
}

export function undockPrompt(layout: TerminalLayout): TerminalLayout {
  return undockPanel(layout, PROMPT_TAB);
}

export function dockDocs(layout: TerminalLayout, groupIndex?: number): TerminalLayout {
  const tabId = nextDocsTabId(layout);
  if (typeof groupIndex === "number" && groupIndex >= 0 && groupIndex < layout.groups.length) {
    return addTab(layout, tabId, groupIndex);
  }
  const existingDocs = listDocsTabs(layout);
  if (existingDocs.length > 0) {
    // 已有文档面板时：优先放入当前聚焦分组或最后一个含文档的分组，方便直接多开对比
    const focused = layout.groups[layout.focused];
    if (focused && focused.tabs.some(id => isDocsTab(id))) {
      return addTab(layout, tabId, layout.focused);
    }
    const lastDocsGroup = groupOfTab(layout, existingDocs[existingDocs.length - 1]);
    return addTab(layout, tabId, lastDocsGroup >= 0 ? lastDocsGroup : layout.focused);
  }
  return dockPanel(layout, tabId, 1.0, true);
}

export function undockDocs(layout: TerminalLayout, tabId: string): TerminalLayout {
  return undockPanel(layout, tabId);
}

/** 相邻分组（用于 Alt + Shift + 方向键把标签移到旁边的分组），不存在时返回 -1 */
export function neighborGroup(layout: TerminalLayout, index: number, direction: "left" | "right" | "up" | "down"): number {
  const coords = groupCoords(layout.colRows);
  const cur = coords[index];
  if (!cur) return -1;
  const delta = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] }[direction];
  const nextCol = cur.col + delta[0];
  if (nextCol < 0 || nextCol >= layout.cols) return -1;
  const nextRow = delta[1] !== 0
    ? cur.row + delta[1]
    : Math.min(cur.row, layout.colRows[nextCol] - 1);
  if (nextRow < 0 || nextRow >= layout.colRows[nextCol]) return -1;
  return coords.findIndex(coord => coord.col === nextCol && coord.row === nextRow);
}
