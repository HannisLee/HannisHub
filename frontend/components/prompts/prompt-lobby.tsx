"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { API_PATHS, apiFetch, encodePath, jsonBody } from "../../lib/api";
import { copyToClipboard, singleLinePromptText } from "../../lib/clipboard";
import { errorMessage, formatDate } from "../../lib/format";
import type {
  PromptLobbyColor,
  PromptLobbyItem,
  PromptLobbyLabel,
  PromptLobbyResponse,
} from "../../lib/types";
import { Icon } from "../ui/icon";
import { Button, ErrorState, LoadingState } from "../ui/primitives";
import styles from "./prompt-lobby.module.css";

const VIEW_STORAGE_KEY = "hannishub_prompt_lobby_view";
const ALL_FILTER = "__all__";
const PINNED_FILTER = "__pinned__";
const UNLABELED_FILTER = "__unlabeled__";

const LABEL_COLORS: Array<{ id: PromptLobbyColor; label: string; hex: string }> = [
  { id: "terracotta", label: "赤陶", hex: "#e08262" },
  { id: "amber", label: "琥珀", hex: "#e0b354" },
  { id: "sage", label: "青苔", hex: "#6ec282" },
  { id: "sky", label: "晴蓝", hex: "#73a8dc" },
  { id: "violet", label: "丁香", hex: "#a98ee6" },
  { id: "rose", label: "蔷薇", hex: "#e07b9b" },
  { id: "slate", label: "石板", hex: "#a8a69d" },
];

type ViewMode = "grid" | "split";

interface EditorDraft {
  id: string | null;
  title: string;
  content: string;
  note: string;
  labels: string[];
  pinned: boolean;
}

const EMPTY_DRAFT: EditorDraft = {
  id: null,
  title: "",
  content: "",
  note: "",
  labels: [],
  pinned: false,
};

function toneClass(color: PromptLobbyColor | string): string {
  const key = `tone_${color}` as keyof typeof styles;
  return styles[key] || styles.tone_terracotta;
}

function displayTitle(item: PromptLobbyItem): string {
  if (item.title.trim()) return item.title.trim();
  const firstLine = item.content.split(/\r?\n/).find(line => line.trim()) || item.content;
  return firstLine.trim().slice(0, 64) || "未命名提示词";
}

function lineCount(text: string): number {
  if (!text) return 0;
  return text.split("\n").length;
}

export function PromptLobby() {
  const [labels, setLabels] = useState<PromptLobbyLabel[]>([]);
  const [items, setItems] = useState<PromptLobbyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [activeFilter, setActiveFilter] = useState<string>(ALL_FILTER);
  const [search, setSearch] = useState("");
  const [viewMode, setViewMode] = useState<ViewMode>("grid");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // 弹窗与轻量浮层状态
  const [inspectItemId, setInspectItemId] = useState<string | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [draft, setDraft] = useState<EditorDraft>(EMPTY_DRAFT);
  const [saving, setSaving] = useState(false);
  const [quickLabelOpen, setQuickLabelOpen] = useState(false);
  const [quickLabelName, setQuickLabelName] = useState("");
  const [quickLabelColor, setQuickLabelColor] = useState<PromptLobbyColor>("terracotta");
  const [manageOpen, setManageOpen] = useState(false);
  const [manageDrafts, setManageDrafts] = useState<Record<string, { name: string; color: PromptLobbyColor }>>({});
  const [inlineLabelName, setInlineLabelName] = useState("");

  const toastTimerRef = useRef<number | null>(null);
  const copiedTimerRef = useRef<number | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const quickPopoverRef = useRef<HTMLDivElement | null>(null);

  const showToast = useCallback((message: string) => {
    setToast(message);
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => setToast(""), 2200);
  }, []);

  const loadLobby = useCallback(async () => {
    try {
      const data = await apiFetch<PromptLobbyResponse>(API_PATHS.promptLobby);
      setLabels(data.labels || []);
      setItems(data.items || []);
      setError("");
    } catch (value) {
      setError(errorMessage(value));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadLobby();
    try {
      const savedView = window.localStorage.getItem(VIEW_STORAGE_KEY);
      if (savedView === "grid" || savedView === "split") setViewMode(savedView);
    } catch {
      // 忽略存储不可用
    }
    return () => {
      if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
      if (copiedTimerRef.current) window.clearTimeout(copiedTimerRef.current);
    };
  }, [loadLobby]);

  // 键盘快捷键：/ 聚焦搜索，Esc 关闭浮层/弹窗
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        if (editorOpen) setEditorOpen(false);
        else if (inspectItemId) setInspectItemId(null);
        else if (manageOpen) setManageOpen(false);
        else if (quickLabelOpen) setQuickLabelOpen(false);
        return;
      }
      const target = event.target as HTMLElement | null;
      const typing = target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable);
      if (!typing && event.key === "/" && !editorOpen && !inspectItemId && !manageOpen) {
        event.preventDefault();
        searchInputRef.current?.focus();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [editorOpen, inspectItemId, manageOpen, quickLabelOpen]);

  // 点击外部关闭快速新建 Label 浮层
  useEffect(() => {
    if (!quickLabelOpen) return;
    function onPointerDown(event: MouseEvent) {
      if (quickPopoverRef.current && !quickPopoverRef.current.contains(event.target as Node)) {
        setQuickLabelOpen(false);
      }
    }
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [quickLabelOpen]);

  const labelMap = useMemo(() => {
    const map = new Map<string, PromptLobbyLabel>();
    for (const label of labels) map.set(label.id, label);
    return map;
  }, [labels]);

  const counts = useMemo(() => {
    const byLabel = new Map<string, number>();
    let pinned = 0;
    let unlabeled = 0;
    for (const item of items) {
      if (item.pinned) pinned += 1;
      if (!item.labels.length) unlabeled += 1;
      for (const labelId of item.labels) {
        byLabel.set(labelId, (byLabel.get(labelId) || 0) + 1);
      }
    }
    return { byLabel, pinned, unlabeled };
  }, [items]);

  const filteredItems = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    return items.filter(item => {
      if (activeFilter === PINNED_FILTER && !item.pinned) return false;
      if (activeFilter === UNLABELED_FILTER && item.labels.length > 0) return false;
      if (activeFilter !== ALL_FILTER && activeFilter !== PINNED_FILTER && activeFilter !== UNLABELED_FILTER) {
        if (!item.labels.includes(activeFilter)) return false;
      }
      if (!keyword) return true;
      const labelNames = item.labels.map(id => labelMap.get(id)?.name || "").join(" ");
      return `${item.title}\n${item.content}\n${item.note}\n${labelNames}`.toLowerCase().includes(keyword);
    });
  }, [items, activeFilter, search, labelMap]);

  const activeSplitItem = useMemo(() => {
    if (!filteredItems.length) return null;
    return filteredItems.find(item => item.id === selectedId) || filteredItems[0];
  }, [filteredItems, selectedId]);

  const inspectItem = useMemo(
    () => (inspectItemId ? items.find(item => item.id === inspectItemId) || null : null),
    [items, inspectItemId],
  );

  function switchView(next: ViewMode) {
    setViewMode(next);
    try {
      window.localStorage.setItem(VIEW_STORAGE_KEY, next);
    } catch {
      // 忽略
    }
  }

  function handleCopy(item: PromptLobbyItem, singleLine = false) {
    const text = singleLine ? singleLinePromptText(item.content) : item.content;
    if (!text) return;
    setCopiedId(item.id);
    if (copiedTimerRef.current) window.clearTimeout(copiedTimerRef.current);
    copiedTimerRef.current = window.setTimeout(() => setCopiedId(null), 1600);
    showToast(singleLine ? "已单行复制到剪贴板" : "已复制提示词");
    void copyToClipboard(text).then(ok => {
      if (!ok) showToast("复制失败，请手动选中复制");
    });
  }

  function openCreateModal() {
    const defaultLabels = activeFilter !== ALL_FILTER && activeFilter !== PINNED_FILTER && activeFilter !== UNLABELED_FILTER
      && labelMap.has(activeFilter)
      ? [activeFilter]
      : [];
    setDraft({ ...EMPTY_DRAFT, labels: defaultLabels });
    setInlineLabelName("");
    setEditorOpen(true);
  }

  function openEditModal(item: PromptLobbyItem) {
    setInspectItemId(null);
    setDraft({
      id: item.id,
      title: item.title,
      content: item.content,
      note: item.note,
      labels: [...item.labels],
      pinned: item.pinned,
    });
    setInlineLabelName("");
    setEditorOpen(true);
  }

  async function savePrompt() {
    if (saving) return;
    if (!draft.content.trim()) {
      showToast("请先输入提示词内容");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const payload = {
        title: draft.title,
        content: draft.content,
        note: draft.note,
        labels: draft.labels,
        pinned: draft.pinned,
      };
      const saved = draft.id
        ? await apiFetch<PromptLobbyItem>(`${API_PATHS.promptLobby}/items/${encodePath(draft.id)}`, {
            method: "PUT",
            body: jsonBody(payload),
          })
        : await apiFetch<PromptLobbyItem>(`${API_PATHS.promptLobby}/items`, {
            method: "POST",
            body: jsonBody(payload),
          });
      setEditorOpen(false);
      setSelectedId(saved.id);
      showToast(draft.id ? "提示词已更新" : "已收集到提示词大厅");
      await loadLobby();
    } catch (value) {
      setError(errorMessage(value));
    } finally {
      setSaving(false);
    }
  }

  async function togglePin(item: PromptLobbyItem) {
    setError("");
    try {
      await apiFetch<PromptLobbyItem>(`${API_PATHS.promptLobby}/items/${encodePath(item.id)}`, {
        method: "PUT",
        body: jsonBody({ pinned: !item.pinned }),
      });
      showToast(item.pinned ? "已取消置顶" : "已置顶");
      await loadLobby();
    } catch (value) {
      setError(errorMessage(value));
    }
  }

  async function removePrompt(item: PromptLobbyItem) {
    if (!window.confirm(`确定删除「${displayTitle(item)}」吗？`)) return;
    setError("");
    try {
      await apiFetch(`${API_PATHS.promptLobby}/items/${encodePath(item.id)}`, { method: "DELETE" });
      if (inspectItemId === item.id) setInspectItemId(null);
      if (selectedId === item.id) setSelectedId(null);
      showToast("已删除提示词");
      await loadLobby();
    } catch (value) {
      setError(errorMessage(value));
    }
  }

  async function createLabel(name: string, color?: PromptLobbyColor): Promise<PromptLobbyLabel | null> {
    const trimmed = name.trim();
    if (!trimmed) return null;
    setError("");
    try {
      const created = await apiFetch<PromptLobbyLabel>(`${API_PATHS.promptLobby}/labels`, {
        method: "POST",
        body: jsonBody({ name: trimmed, color: color || "" }),
      });
      await loadLobby();
      showToast(`已创建 Label「${created.name}」`);
      return created;
    } catch (value) {
      setError(errorMessage(value));
      return null;
    }
  }

  async function submitQuickLabel() {
    const created = await createLabel(quickLabelName, quickLabelColor);
    if (!created) return;
    setQuickLabelName("");
    setQuickLabelOpen(false);
    setActiveFilter(created.id);
  }

  async function submitInlineLabel() {
    const created = await createLabel(inlineLabelName);
    if (!created) return;
    setInlineLabelName("");
    setDraft(current => ({
      ...current,
      labels: current.labels.includes(created.id) ? current.labels : [...current.labels, created.id],
    }));
  }

  function openManageLabels() {
    const next: Record<string, { name: string; color: PromptLobbyColor }> = {};
    for (const label of labels) next[label.id] = { name: label.name, color: label.color };
    setManageDrafts(next);
    setQuickLabelOpen(false);
    setManageOpen(true);
  }

  async function saveManagedLabel(labelId: string) {
    const entry = manageDrafts[labelId];
    if (!entry || !entry.name.trim()) return;
    setError("");
    try {
      await apiFetch<PromptLobbyLabel>(`${API_PATHS.promptLobby}/labels/${encodePath(labelId)}`, {
        method: "PUT",
        body: jsonBody({ name: entry.name.trim(), color: entry.color }),
      });
      await loadLobby();
      showToast("Label 已更新");
    } catch (value) {
      setError(errorMessage(value));
    }
  }

  async function removeLabel(label: PromptLobbyLabel) {
    if (!window.confirm(`确定删除 Label「${label.name}」吗？关联提示词不会被删除。`)) return;
    setError("");
    try {
      await apiFetch(`${API_PATHS.promptLobby}/labels/${encodePath(label.id)}`, { method: "DELETE" });
      if (activeFilter === label.id) setActiveFilter(ALL_FILTER);
      await loadLobby();
      showToast(`已删除 Label「${label.name}」`);
    } catch (value) {
      setError(errorMessage(value));
    }
  }

  const activeFilterName = useMemo(() => {
    if (activeFilter === ALL_FILTER) return "全部提示词";
    if (activeFilter === PINNED_FILTER) return "置顶提示词";
    if (activeFilter === UNLABELED_FILTER) return "未分类";
    return labelMap.get(activeFilter)?.name || "全部提示词";
  }, [activeFilter, labelMap]);

  return (
    <div className={styles.workspace}>
      {/* 顶部紧凑条：小巧的 Label 框 + 搜索 + 视图切换 + 小新增按钮 */}
      <div className={styles.topBar}>
        <div className={styles.labelRailWrap} ref={quickPopoverRef}>
          <div className={styles.labelRail} role="tablist" aria-label="Label 筛选">
            <button
              type="button"
              role="tab"
              aria-selected={activeFilter === ALL_FILTER}
              className={`${styles.labelPill} ${activeFilter === ALL_FILTER ? styles.labelPillActive : ""}`}
              onClick={() => setActiveFilter(ALL_FILTER)}
            >
              <span>全部</span>
              <span className={styles.labelCount}>{items.length}</span>
            </button>

            {counts.pinned > 0 ? (
              <button
                type="button"
                role="tab"
                aria-selected={activeFilter === PINNED_FILTER}
                className={`${styles.labelPill} ${activeFilter === PINNED_FILTER ? styles.labelPillActive : ""}`}
                onClick={() => setActiveFilter(PINNED_FILTER)}
              >
                <span className={`${styles.labelDot} ${styles.tone_terracotta} ${styles.dotColored}`} />
                <span>置顶</span>
                <span className={styles.labelCount}>{counts.pinned}</span>
              </button>
            ) : null}

            {labels.map(label => (
              <button
                key={label.id}
                type="button"
                role="tab"
                aria-selected={activeFilter === label.id}
                className={`${styles.labelPill} ${activeFilter === label.id ? styles.labelPillActive : ""}`}
                onClick={() => setActiveFilter(label.id)}
              >
                <span className={`${styles.labelDot} ${toneClass(label.color)} ${styles.dotColored}`} />
                <span>{label.name}</span>
                <span className={styles.labelCount}>{counts.byLabel.get(label.id) || 0}</span>
              </button>
            ))}

            {labels.length > 0 && counts.unlabeled > 0 ? (
              <button
                type="button"
                role="tab"
                aria-selected={activeFilter === UNLABELED_FILTER}
                className={`${styles.labelPill} ${activeFilter === UNLABELED_FILTER ? styles.labelPillActive : ""}`}
                onClick={() => setActiveFilter(UNLABELED_FILTER)}
              >
                <span>未分类</span>
                <span className={styles.labelCount}>{counts.unlabeled}</span>
              </button>
            ) : null}
          </div>

          <div className={styles.labelRailTools}>
            <button
              type="button"
              className={`${styles.tinyIconBtn} ${quickLabelOpen ? styles.tinyIconBtnActive : ""}`}
              title="新建 Label"
              aria-label="新建 Label"
              onClick={() => {
                setQuickLabelColor(LABEL_COLORS[labels.length % LABEL_COLORS.length].id);
                setQuickLabelOpen(open => !open);
              }}
            >
              + Label
            </button>
            {labels.length > 0 ? (
              <button
                type="button"
                className={styles.tinyIconBtn}
                title="管理 Label"
                onClick={openManageLabels}
              >
                管理
              </button>
            ) : null}
          </div>

          {quickLabelOpen ? (
            <div className={styles.popover} role="dialog" aria-label="新建 Label">
              <div className={styles.popoverTitle}>
                <span>新建 Label</span>
                <button type="button" className={styles.tinyIconBtn} onClick={() => setQuickLabelOpen(false)}>×</button>
              </div>
              <input
                className={styles.popoverInput}
                type="text"
                value={quickLabelName}
                onChange={event => setQuickLabelName(event.target.value)}
                onKeyDown={event => { if (event.key === "Enter") void submitQuickLabel(); }}
                placeholder="例如：代码审查、写作、系统指令"
                maxLength={24}
                autoFocus
              />
              <div className={styles.colorRow}>
                {LABEL_COLORS.map(color => (
                  <button
                    key={color.id}
                    type="button"
                    className={`${styles.colorSwatch} ${quickLabelColor === color.id ? styles.colorSwatchActive : ""}`}
                    style={{ background: color.hex }}
                    title={color.label}
                    aria-label={color.label}
                    onClick={() => setQuickLabelColor(color.id)}
                  />
                ))}
              </div>
              <div className={styles.popoverActions}>
                <Button size="sm" variant="quiet" type="button" onClick={() => setQuickLabelOpen(false)}>取消</Button>
                <Button size="sm" type="button" disabled={!quickLabelName.trim()} onClick={() => void submitQuickLabel()}>创建</Button>
              </div>
            </div>
          ) : null}
        </div>

        <div className={styles.actions}>
          <div className={styles.searchWrap}>
            <svg className={styles.searchIcon} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>
            <input
              ref={searchInputRef}
              className={styles.searchInput}
              type="text"
              value={search}
              onChange={event => setSearch(event.target.value)}
              placeholder="搜索提示词 (/)"
              aria-label="搜索提示词"
            />
            {search ? (
              <button type="button" className={styles.searchClear} aria-label="清空搜索" onClick={() => setSearch("")}>×</button>
            ) : null}
          </div>

          <div className={styles.viewSwitch} role="group" aria-label="展示模式">
            <button
              type="button"
              className={`${styles.viewBtn} ${viewMode === "grid" ? styles.viewBtnActive : ""}`}
              onClick={() => switchView("grid")}
              title="卡片画廊模式"
            >
              画廊
            </button>
            <button
              type="button"
              className={`${styles.viewBtn} ${viewMode === "split" ? styles.viewBtnActive : ""}`}
              onClick={() => switchView("split")}
              title="分栏大阅读模式"
            >
              阅读
            </button>
          </div>

          <button type="button" className={styles.addBtn} onClick={openCreateModal}>
            <Icon name="plus" />
            <span>新增</span>
          </button>
        </div>
      </div>

      {error ? <ErrorState message={error} /> : null}

      {/* 主展示框：大面积深色画廊 / 大阅读框 */}
      <section className={styles.stage} aria-label="提示词展示区">
        <div className={styles.stageMeta}>
          <span>
            <strong>{activeFilterName}</strong> · 共 {filteredItems.length} 条
            {search.trim() ? `（筛选自 ${items.length} 条）` : ""}
          </span>
          <span>点击卡片可全屏阅读，右上角支持切换大阅读分栏</span>
        </div>

        {loading ? (
          <LoadingState label="正在加载提示词大厅…" />
        ) : !filteredItems.length ? (
          <div className={styles.emptyStage}>
            <h2 className={styles.emptyTitle}>
              {items.length ? "没有匹配的提示词" : "提示词大厅还没有收藏"}
            </h2>
            <p className={styles.emptyDesc}>
              {items.length
                ? "试试切换其他 Label 或清空搜索关键词。"
                : "把你常用的系统提示词、写作模板、代码指令收集在这里，按 Label 归类，随时一键取用。"}
            </p>
            {!items.length ? (
              <button type="button" className={styles.addBtn} onClick={openCreateModal}>
                <Icon name="plus" />
                <span>收藏第一条提示词</span>
              </button>
            ) : null}
          </div>
        ) : viewMode === "grid" ? (
          <div className={styles.grid}>
            {filteredItems.map(item => (
              <article
                key={item.id}
                className={`${styles.card} ${item.pinned ? styles.cardPinned : ""}`}
                onClick={() => setInspectItemId(item.id)}
              >
                <div className={styles.cardHead}>
                  <h3 className={styles.cardTitle} title={displayTitle(item)}>{displayTitle(item)}</h3>
                  <button
                    type="button"
                    className={`${styles.cardPinBtn} ${item.pinned ? styles.cardPinActive : ""}`}
                    title={item.pinned ? "取消置顶" : "置顶"}
                    aria-label={item.pinned ? "取消置顶" : "置顶"}
                    onClick={event => {
                      event.stopPropagation();
                      void togglePin(item);
                    }}
                  >
                    <Icon name="star" />{item.pinned ? <span>置顶</span> : null}
                  </button>
                </div>

                <div className={styles.cardPreview}>{item.content}</div>

                {item.note ? <p className={styles.cardNote} title={item.note}>{item.note}</p> : null}

                <div className={styles.cardFoot} onClick={event => event.stopPropagation()}>
                  <div className={styles.cardTags}>
                    {item.labels.map(labelId => {
                      const label = labelMap.get(labelId);
                      if (!label) return null;
                      return (
                        <span
                          key={label.id}
                          className={`${styles.chip} ${toneClass(label.color)} ${styles.chipColored}`}
                        >
                          {label.name}
                        </span>
                      );
                    })}
                    {!item.labels.length ? (
                      <span className={styles.labelCount}>{item.content.length.toLocaleString("zh-CN")} 字</span>
                    ) : null}
                  </div>

                  <div className={styles.cardBtns}>
                    <button
                      type="button"
                      className={`${styles.miniBtn} ${copiedId === item.id ? styles.miniBtnCopied : ""}`}
                      onClick={() => handleCopy(item, false)}
                    >
                      {copiedId === item.id ? "已复制" : "复制"}
                    </button>
                    <button
                      type="button"
                      className={styles.miniBtn}
                      onClick={() => openEditModal(item)}
                    >
                      编辑
                    </button>
                  </div>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <div className={styles.splitWrap}>
            <div className={styles.splitList} role="listbox" aria-label="提示词列表">
              {filteredItems.map(item => {
                const selected = activeSplitItem?.id === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    className={`${styles.splitItem} ${selected ? styles.splitItemActive : ""}`}
                    onClick={() => setSelectedId(item.id)}
                  >
                    <span className={styles.splitItemTitle}>
                      {item.pinned ? "置顶 · " : ""}{displayTitle(item)}
                    </span>
                    <span className={styles.splitItemSnippet}>{item.content}</span>
                    {item.labels.length ? (
                      <span className={styles.cardTags}>
                        {item.labels.slice(0, 3).map(labelId => {
                          const label = labelMap.get(labelId);
                          if (!label) return null;
                          return (
                            <span
                              key={label.id}
                              className={`${styles.chip} ${toneClass(label.color)} ${styles.chipColored}`}
                            >
                              {label.name}
                            </span>
                          );
                        })}
                      </span>
                    ) : null}
                  </button>
                );
              })}
            </div>

            {activeSplitItem ? (
              <article className={styles.splitReader}>
                <div className={styles.readerHead}>
                  <div>
                    <h2 className={styles.readerTitle}>{displayTitle(activeSplitItem)}</h2>
                    <div className={styles.readerMeta}>
                      <span>{activeSplitItem.content.length.toLocaleString("zh-CN")} 字符 · {lineCount(activeSplitItem.content)} 行</span>
                      <span>更新于 {formatDate(activeSplitItem.updated_at)}</span>
                      {activeSplitItem.labels.map(labelId => {
                        const label = labelMap.get(labelId);
                        if (!label) return null;
                        return (
                          <span
                            key={label.id}
                            className={`${styles.chip} ${toneClass(label.color)} ${styles.chipColored}`}
                          >
                            {label.name}
                          </span>
                        );
                      })}
                    </div>
                  </div>
                  <div className={styles.readerActions}>
                    <Button size="sm" type="button" onClick={() => handleCopy(activeSplitItem, false)}>
                      {copiedId === activeSplitItem.id ? "已复制" : "复制全文"}
                    </Button>
                    <Button size="sm" variant="secondary" type="button" onClick={() => handleCopy(activeSplitItem, true)}>
                      单行复制
                    </Button>
                    <Button size="sm" variant="secondary" type="button" onClick={() => void togglePin(activeSplitItem)}>
                      {activeSplitItem.pinned ? "取消置顶" : "置顶"}
                    </Button>
                    <Button size="sm" variant="secondary" type="button" onClick={() => openEditModal(activeSplitItem)}>
                      编辑
                    </Button>
                    <Button size="sm" variant="danger" type="button" onClick={() => void removePrompt(activeSplitItem)}>
                      删除
                    </Button>
                  </div>
                </div>

                {activeSplitItem.note ? <div className={styles.readerNote}>{activeSplitItem.note}</div> : null}

                <pre className={styles.readerContent}>{activeSplitItem.content}</pre>
              </article>
            ) : null}
          </div>
        )}
      </section>

      {/* 卡片点击后的大阅读详情弹窗 */}
      {inspectItem ? (
        <div className={styles.backdrop} role="dialog" aria-modal="true" aria-label={displayTitle(inspectItem)} onClick={() => setInspectItemId(null)}>
          <div className={styles.modal} onClick={event => event.stopPropagation()}>
            <div className={styles.modalHead}>
              <div>
                <h2 className={styles.readerTitle}>{displayTitle(inspectItem)}</h2>
                <div className={styles.readerMeta}>
                  <span>{inspectItem.content.length.toLocaleString("zh-CN")} 字符 · {lineCount(inspectItem.content)} 行</span>
                  <span>更新于 {formatDate(inspectItem.updated_at)}</span>
                  {inspectItem.labels.map(labelId => {
                    const label = labelMap.get(labelId);
                    if (!label) return null;
                    return (
                      <span
                        key={label.id}
                        className={`${styles.chip} ${toneClass(label.color)} ${styles.chipColored}`}
                      >
                        {label.name}
                      </span>
                    );
                  })}
                </div>
              </div>
              <button type="button" className={styles.modalClose} aria-label="关闭" onClick={() => setInspectItemId(null)}>×</button>
            </div>

            {inspectItem.note ? <div className={styles.readerNote}>{inspectItem.note}</div> : null}

            <pre className={styles.readerContent}>{inspectItem.content}</pre>

            <div className={styles.modalFoot}>
              <div className={styles.readerActions}>
                <Button size="sm" variant="secondary" type="button" onClick={() => void togglePin(inspectItem)}>
                  {inspectItem.pinned ? "取消置顶" : "置顶"}
                </Button>
                <Button size="sm" variant="secondary" type="button" onClick={() => openEditModal(inspectItem)}>
                  编辑
                </Button>
                <Button size="sm" variant="danger" type="button" onClick={() => void removePrompt(inspectItem)}>
                  删除
                </Button>
              </div>
              <div className={styles.readerActions}>
                <Button size="sm" variant="secondary" type="button" onClick={() => handleCopy(inspectItem, true)}>
                  单行复制
                </Button>
                <Button size="sm" type="button" onClick={() => handleCopy(inspectItem, false)}>
                  {copiedId === inspectItem.id ? "已复制" : "复制全文"}
                </Button>
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {/* 新增 / 编辑提示词弹窗 */}
      {editorOpen ? (
        <div className={styles.backdrop} role="dialog" aria-modal="true" aria-label={draft.id ? "编辑提示词" : "新增提示词"} onClick={() => setEditorOpen(false)}>
          <div
            className={styles.modal}
            onClick={event => event.stopPropagation()}
            onKeyDown={event => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault();
                void savePrompt();
              }
            }}
          >
            <div className={styles.modalHead}>
              <h2 className={styles.modalTitle}>{draft.id ? "编辑提示词" : "收藏新提示词"}</h2>
              <button type="button" className={styles.modalClose} aria-label="关闭" onClick={() => setEditorOpen(false)}>×</button>
            </div>

            <div className={styles.modalBody}>
              <label className={styles.field}>
                <span className={styles.fieldLabel}>
                  <span>标题（可选，留空自动取首行）</span>
                  <span>{draft.title.length}/80</span>
                </span>
                <input
                  className={styles.input}
                  type="text"
                  value={draft.title}
                  onChange={event => setDraft(current => ({ ...current, title: event.target.value }))}
                  placeholder="例如：代码重构审查专家 / 论文润色指令"
                  maxLength={80}
                />
              </label>

              <div className={styles.field}>
                <span className={styles.fieldLabel}>
                  <span>Label 标签（可多选）</span>
                  <span>已选 {draft.labels.length} 个</span>
                </span>
                <div className={styles.labelPicker}>
                  {labels.map(label => {
                    const selected = draft.labels.includes(label.id);
                    return (
                      <button
                        key={label.id}
                        type="button"
                        className={`${styles.labelChoice} ${selected ? styles.labelChoiceSelected : ""}`}
                        onClick={() => setDraft(current => ({
                          ...current,
                          labels: selected
                            ? current.labels.filter(id => id !== label.id)
                            : [...current.labels, label.id],
                        }))}
                      >
                        <span className={`${styles.labelDot} ${toneClass(label.color)} ${styles.dotColored}`} />
                        <span>{label.name}</span>
                      </button>
                    );
                  })}
                  <span className={styles.inlineLabelCreate}>
                    <input
                      className={styles.inlineLabelInput}
                      type="text"
                      value={inlineLabelName}
                      onChange={event => setInlineLabelName(event.target.value)}
                      onKeyDown={event => {
                        if (event.key === "Enter") {
                          event.preventDefault();
                          void submitInlineLabel();
                        }
                      }}
                      placeholder="+ 新建 Label"
                      maxLength={24}
                    />
                    {inlineLabelName.trim() ? (
                      <button type="button" className={styles.miniBtn} onClick={() => void submitInlineLabel()}>添加</button>
                    ) : null}
                  </span>
                </div>
              </div>

              <label className={styles.field}>
                <span className={styles.fieldLabel}>
                  <span>提示词正文</span>
                  <span>{draft.content.length.toLocaleString("zh-CN")} 字符 · Ctrl/Cmd + Enter 保存</span>
                </span>
                <textarea
                  className={styles.textarea}
                  value={draft.content}
                  onChange={event => setDraft(current => ({ ...current, content: event.target.value }))}
                  placeholder="在这里粘贴或编写你收集的提示词…"
                  spellCheck={false}
                  autoFocus
                />
              </label>

              <label className={styles.field}>
                <span className={styles.fieldLabel}>
                  <span>备注 / 适用场景（可选）</span>
                  <span>{draft.note.length}/500</span>
                </span>
                <input
                  className={styles.input}
                  type="text"
                  value={draft.note}
                  onChange={event => setDraft(current => ({ ...current, note: event.target.value }))}
                  placeholder="记录来源、推荐模型或使用注意点"
                  maxLength={500}
                />
              </label>
            </div>

            <div className={styles.modalFoot}>
              <label className={styles.pinToggle}>
                <input
                  type="checkbox"
                  checked={draft.pinned}
                  onChange={event => setDraft(current => ({ ...current, pinned: event.target.checked }))}
                />
                <span>置顶展示</span>
              </label>
              <div className={styles.modalButtons}>
                <Button size="sm" variant="quiet" type="button" onClick={() => setEditorOpen(false)}>取消</Button>
                <Button size="sm" type="button" disabled={saving || !draft.content.trim()} onClick={() => void savePrompt()}>
                  {saving ? "保存中…" : draft.id ? "保存修改" : "收藏提示词"}
                </Button>
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {/* Label 管理弹窗 */}
      {manageOpen ? (
        <div className={styles.backdrop} role="dialog" aria-modal="true" aria-label="管理 Label" onClick={() => setManageOpen(false)}>
          <div className={`${styles.modal} ${styles.modalCompact}`} onClick={event => event.stopPropagation()}>
            <div className={styles.modalHead}>
              <h2 className={styles.modalTitle}>管理 Label</h2>
              <button type="button" className={styles.modalClose} aria-label="关闭" onClick={() => setManageOpen(false)}>×</button>
            </div>
            <div className={styles.manageList}>
              {labels.map(label => {
                const entry = manageDrafts[label.id] || { name: label.name, color: label.color };
                const changed = entry.name.trim() !== label.name || entry.color !== label.color;
                return (
                  <div key={label.id} className={styles.manageRow}>
                    <button
                      type="button"
                      className={styles.colorSwatch}
                      style={{ background: LABEL_COLORS.find(c => c.id === entry.color)?.hex || "#e08262" }}
                      title="点击切换颜色"
                      onClick={() => {
                        const idx = LABEL_COLORS.findIndex(c => c.id === entry.color);
                        const nextColor = LABEL_COLORS[(idx + 1) % LABEL_COLORS.length].id;
                        setManageDrafts(current => ({
                          ...current,
                          [label.id]: { ...entry, color: nextColor },
                        }));
                      }}
                    />
                    <input
                      className={styles.manageRowInput}
                      type="text"
                      value={entry.name}
                      maxLength={24}
                      onChange={event => setManageDrafts(current => ({
                        ...current,
                        [label.id]: { ...entry, name: event.target.value },
                      }))}
                      onKeyDown={event => {
                        if (event.key === "Enter" && changed) void saveManagedLabel(label.id);
                      }}
                    />
                    <span className={styles.labelCount}>{counts.byLabel.get(label.id) || 0}</span>
                    {changed ? (
                      <button type="button" className={styles.miniBtn} onClick={() => void saveManagedLabel(label.id)}>保存</button>
                    ) : null}
                    <button
                      type="button"
                      className={`${styles.miniBtn} ${styles.miniBtnDanger}`}
                      onClick={() => void removeLabel(label)}
                    >
                      删除
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      ) : null}

      {toast ? <div className={styles.toast} role="status">{toast}</div> : null}
    </div>
  );
}
