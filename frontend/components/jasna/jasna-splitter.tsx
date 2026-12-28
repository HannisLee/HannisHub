import { useLayoutEffect, useRef, useState } from "react";

const KEY = "hannishub.jasna.queueWidth";
const MIN_LEFT = 280;
const MIN_RIGHT = 340;

function savedWidth() {
  try {
    return Number(window.localStorage.getItem(KEY)) || null;
  } catch {
    return null;
  }
}

/** 左栏与预设区之间的分隔条，宽度保存在当前浏览器，双击恢复默认。 */
export function JasnaSplitter() {
  const bar = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(savedWidth);

  // 直接写入容器变量，拖动时不必重绘整个队列。
  useLayoutEffect(() => {
    const style = bar.current?.parentElement?.style;
    if (width) style?.setProperty("--queue-width", width + "px");
    else style?.removeProperty("--queue-width");
    try {
      if (width) window.localStorage.setItem(KEY, String(width));
      else window.localStorage.removeItem(KEY);
    } catch {
      // 浏览器禁用存储时仅本次有效
    }
  }, [width]);

  function resize(next: number) {
    const total = bar.current?.parentElement?.clientWidth ?? 0;
    setWidth(Math.round(Math.max(MIN_LEFT, Math.min(next, total - MIN_RIGHT))));
  }

  return (
    <div
      ref={bar}
      className="js-splitter"
      role="separator"
      aria-orientation="vertical"
      aria-label="调整左右宽度"
      aria-valuenow={width ?? undefined}
      tabIndex={0}
      title="拖动调整宽度，双击恢复默认"
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove={(e) => {
        if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
        const parent = e.currentTarget.parentElement;
        if (parent) resize(e.clientX - parent.getBoundingClientRect().left);
      }}
      onDoubleClick={() => setWidth(null)}
      onKeyDown={(e) => {
        const step = e.key === "ArrowLeft" ? -20 : e.key === "ArrowRight" ? 20 : 0;
        if (!step) return;
        e.preventDefault();
        resize(e.currentTarget.offsetLeft + step);
      }}
    />
  );
}
