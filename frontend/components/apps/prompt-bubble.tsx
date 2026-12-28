"use client";

import { useRef, useState, type PointerEvent } from "react";
import { PromptPad } from "../prompts/prompt-float";
import { Icon } from "../ui/icon";

const POSITION_KEY = "hannishub_terminal_app_prompt_position";
const SIZE = 48;
const DRAG_THRESHOLD = 6;

interface Point { x: number; y: number }

function readPosition(): Point {
  try {
    const value = JSON.parse(window.localStorage.getItem(POSITION_KEY) || "null") as Point | null;
    if (value && Number.isFinite(value.x) && Number.isFinite(value.y)) return value;
  } catch {
    // 存储不可用或内容损坏时使用默认位置
  }
  return { x: window.innerWidth - SIZE - 12, y: window.innerHeight - SIZE - 80 };
}

interface PromptBubbleProps {
  open: boolean;
  ready: boolean;
  onToggle: () => void;
  onSend: (text: string) => void;
}

/**
 * 手机端提示词浮钮：编辑区与电脑端共用 PromptPad。
 * 实际位置由样式限制在键盘上方的可见区域内，因此键盘弹出时会自动上移，收起后回到原处。
 */
export function PromptBubble({ open, ready, onToggle, onSend }: PromptBubbleProps) {
  const [position, setPosition] = useState(readPosition);
  const drag = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null);

  function onPointerDown(event: PointerEvent<HTMLButtonElement>) {
    if (event.button !== 0) return;
    const rect = event.currentTarget.getBoundingClientRect();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, y: event.clientY, left: rect.left, top: rect.top, moved: false };
  }

  function onPointerMove(event: PointerEvent<HTMLButtonElement>) {
    const start = drag.current;
    if (!start || open) return;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    if (!start.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    start.moved = true;
    setPosition({ x: start.left + dx, y: start.top + dy });
  }

  function onPointerUp() {
    if (!drag.current?.moved) return;
    try {
      window.localStorage.setItem(POSITION_KEY, JSON.stringify(position));
    } catch {
      return;
    }
  }

  return (
    <>
      <button
        type="button"
        className={`tapp-bubble${open ? " is-open" : ""}`}
        style={open ? undefined : {
          left: `clamp(8px, ${position.x}px, 100vw - ${SIZE + 8}px)`,
          top: `clamp(var(--tapp-top, 0px) + 56px, ${position.y}px, var(--tapp-top, 0px) + var(--tapp-height, 100dvh) - ${SIZE + 8}px)`,
        }}
        aria-label={open ? "收起提示词" : "打开提示词"}
        aria-expanded={open}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => { drag.current = null; }}
        onClick={() => {
          const moved = drag.current?.moved;
          drag.current = null;
          if (!moved) onToggle();
        }}
      >
        <Icon name={open ? "close" : "prompts"} />
      </button>
      {open ? (
        <section className="tapp-prompt" role="dialog" aria-label="提示词">
          <PromptPad autoFocus onEscape={onToggle} extraAction={{ label: "发送", title: "发送到当前终端并回车", disabled: !ready, clearAfterRun: true, primary: true, onRun: onSend }} />
        </section>
      ) : null}
    </>
  );
}
