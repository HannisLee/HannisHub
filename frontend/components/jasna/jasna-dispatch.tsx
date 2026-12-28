import { useRef, useState } from "react";
import { Icon } from "../ui/icon";
import type { JasnaTaskSummary, QueuedFile } from "./jasna-config";
import type { RepairProgress } from "./jasna-progress";

/** 左栏布局：两区各占一半，或其中一区占满、另一区仅留标题。 */
export type PaneView = "split" | "queue" | "files";

export function PaneTitle({
  name,
  count,
  collapsed,
  toggle,
}: {
  name: string;
  count: number;
  collapsed: boolean;
  toggle: () => void;
}) {
  return (
    <button
      className="js-pane-title"
      aria-expanded={!collapsed}
      title={(collapsed ? "展开" : "收起") + name}
      onClick={toggle}
    >
      <span className="js-caret" aria-hidden="true" />
      <strong>
        {name} <b>{count}</b>
      </strong>
    </button>
  );
}

export function PaneExpand({ full, toggle }: { full: boolean; toggle: () => void }) {
  return (
    <button className="js-pane-expand" onClick={toggle}>
      {full ? "恢复半高" : "展开全高"}
    </button>
  );
}

const basename = (path: string) => path.split("/").pop() || path;

export function JasnaDispatch({
  view,
  setView,
  running,
  progress,
  queue,
  moveQueued,
  removeQueued,
  stop,
  history,
}: {
  view: PaneView;
  setView: (view: PaneView) => void;
  running?: JasnaTaskSummary;
  progress?: RepairProgress;
  queue: QueuedFile[];
  moveQueued: (id: number, before: number | null) => void;
  removeQueued: (id: number) => void;
  stop: (id: string) => void;
  history: (id?: string) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<{ id: number; before: number | null }>();
  const collapsed = view === "files";
  const waiting = queue.filter((q) => q.submitted === null && !q.error).map((q) => q.id);
  const count = queue.filter((q) => !q.error).length + (running ? 1 : 0);

  function move(id: number, before: number | null) {
    const next = waiting[waiting.indexOf(id) + 1] ?? null;
    if (before !== id && before !== next) moveQueued(id, before);
  }

  // 指针拖动同时支持鼠标和触屏，也不会与拖入文件上传的原生拖放混淆。
  function beginDrag(event: React.PointerEvent, id: number) {
    const box = scroller.current;
    if (event.button !== 0 || !box) return;
    event.preventDefault();
    let y = event.clientY;
    let before: number | null = id;
    const locate = () => {
      const rows = [...box.querySelectorAll<HTMLElement>("[data-wait]")];
      const next = rows.find((row) => {
        const rect = row.getBoundingClientRect();
        return rect.top + rect.height / 2 > y;
      });
      before = next ? Number(next.dataset.wait) : null;
      setDrag((old) => (old?.id === id && old.before === before ? old : { id, before }));
    };
    // 停在上下边缘时持续滚动，便于拖到屏幕外的位置。
    const timer = window.setInterval(() => {
      const rect = box.getBoundingClientRect();
      if (y < rect.top + 32) box.scrollTop -= 10;
      else if (y > rect.bottom - 32) box.scrollTop += 10;
      else return;
      locate();
    }, 25);
    const listeners = new AbortController();
    const finish = (commit: boolean) => {
      window.clearInterval(timer);
      listeners.abort();
      setDrag(undefined);
      if (commit) move(id, before);
    };
    const { signal } = listeners;
    window.addEventListener(
      "pointermove",
      (e) => {
        y = e.clientY;
        locate();
      },
      { signal },
    );
    window.addEventListener("pointerup", () => finish(true), { signal });
    window.addEventListener("pointercancel", () => finish(false), { signal });
    window.addEventListener("blur", () => finish(false), { signal });
    window.addEventListener("keydown", (e) => e.key === "Escape" && finish(false), { signal });
  }

  function moveByKey(event: React.KeyboardEvent, id: number) {
    const index = waiting.indexOf(id);
    if (event.key === "ArrowUp" && index > 0) move(id, waiting[index - 1]);
    else if (event.key === "ArrowDown" && index < waiting.length - 1) move(id, waiting[index + 2] ?? null);
    else return;
    event.preventDefault();
  }

  return (
    <section className="js-pane js-dispatch" data-collapsed={collapsed}>
      <div className="js-line js-section-title">
        <PaneTitle
          name="处理队列"
          count={count}
          collapsed={collapsed}
          toggle={() => setView(collapsed ? "split" : "files")}
        />
        {collapsed && running && (
          <small className="js-pane-summary" title={running.input}>
            {progress ? progress.percent + "% · " : ""}
            {basename(running.input)}
          </small>
        )}
        <button onClick={() => history()}>历史</button>
      </div>
      <div className="js-pane-body" ref={scroller}>
        {!running && !queue.length && <p>队列为空，上传新文件或勾选已有文件加入队列</p>}
        {running && (
          <div className="js-item" data-stage="running">
            <strong title={running.input}>{basename(running.input)}</strong>
            <div className="js-line js-file-meta">
              <span className="js-stage">{progress?.label || "修复中"}</span>
              <button onClick={() => history(running.id)}>日志</button>
              <button title="停止处理" onClick={() => stop(running.id)}>
                停止当前
              </button>
            </div>
            <div className="js-line js-meter js-repair">
              <progress aria-label="修复进度" max={100} value={progress?.percent} />
              <output>{progress ? progress.percent + "%" : "…"}</output>
            </div>
          </div>
        )}
        {queue.map((item) => {
          const index = waiting.indexOf(item.id);
          const movable = index >= 0;
          const mark =
            drag && movable
              ? drag.before === item.id
                ? "before"
                : drag.before === null && index === waiting.length - 1
                  ? "after"
                  : undefined
              : undefined;
          return (
            <div
              className="js-line js-wait"
              key={item.id}
              data-wait={movable ? item.id : undefined}
              data-dragging={drag?.id === item.id || undefined}
              data-mark={mark}
            >
              {movable && (
                <button
                  className="js-grip"
                  title="拖动调整处理顺序，也可用上下方向键"
                  aria-label={"调整 " + basename(item.input) + " 的处理顺序"}
                  onPointerDown={(e) => beginDrag(e, item.id)}
                  onKeyDown={(e) => moveByKey(e, item.id)}
                >
                  <Icon name="grip" />
                </button>
              )}
              <div>
                <strong title={item.input}>{basename(item.input)}</strong>
                <small>
                  {item.error || (item.submitted ? "正在启动" : "等待处理")} · {item.profile}
                </small>
              </div>
              {movable && (
                <button
                  disabled={index === 0}
                  title="移到等待项最前，当前任务完成后处理"
                  onClick={() => move(item.id, waiting[0])}
                >
                  置顶
                </button>
              )}
              {/* 失败项不会再执行，且会阻止同一文件重新入队，需要保留清理入口。 */}
              {item.error && <button onClick={() => removeQueued(item.id)}>移出</button>}
            </div>
          );
        })}
      </div>
      <PaneExpand full={view === "queue"} toggle={() => setView(view === "queue" ? "split" : "queue")} />
    </section>
  );
}
