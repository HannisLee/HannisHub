import type { Terminal } from "@xterm/xterm";

// 移动端触摸滚动。xterm 的滚动层 .xterm-viewport 被渲染层 .xterm-screen 覆盖，
// 手指拖动落到不可滚动的元素上，浏览器便把下拉识别为页面刷新。
// 这里在终端区域的捕获阶段接管单指纵向拖动，并阻止默认行为与 xterm 自身的触摸处理重复滚动：
// - 普通缓冲区：滚动回滚区；
// - 程序开启了鼠标上报（如 tmux、部分 TUI）：发送 SGR 滚轮事件，由程序自己滚动；
// - 备用缓冲区（vim、less 等）且无鼠标上报：发送方向键，与常见移动终端行为一致。
export function bindTerminalTouchScroll(host: HTMLElement, screen: HTMLElement, term: Terminal) {
  let tracking = false;
  let lastX = 0;
  let lastY = 0;
  // 不足一行的拖动量保留到下次，避免慢速拖动完全不滚动
  let remainder = 0;

  const rowHeight = () => {
    const height = screen.getBoundingClientRect().height;
    return term.rows > 0 && height > 0 ? height / term.rows : 0;
  };

  const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

  // lines 为正表示手指上移、内容向下滚动（看更靠后的内容）
  const sendWheel = (down: boolean, x: number, y: number) => {
    const rect = screen.getBoundingClientRect();
    const col = clamp(Math.floor((x - rect.left) / (rect.width / term.cols)) + 1, 1, term.cols);
    const row = clamp(Math.floor((y - rect.top) / (rect.height / term.rows)) + 1, 1, term.rows);
    term.input(`\x1b[<${down ? 65 : 64};${col};${row}M`);
  };

  const sendArrow = (down: boolean, count: number) => {
    const key = down ? "B" : "A";
    const prefix = term.modes.applicationCursorKeysMode ? "\x1bO" : "\x1b[";
    term.input((prefix + key).repeat(count));
  };

  const onStart = (event: TouchEvent) => {
    tracking = event.touches.length === 1;
    if (!tracking) return;
    lastX = event.touches[0].clientX;
    lastY = event.touches[0].clientY;
    remainder = 0;
  };

  const onMove = (event: TouchEvent) => {
    // 终端区域内的所有触摸移动都自行处理：阻止浏览器下拉刷新和页面滚动，也阻止事件继续传给 xterm。
    event.preventDefault();
    event.stopPropagation();
    if (!tracking || event.touches.length !== 1) return;
    const touch = event.touches[0];
    const dy = lastY - touch.clientY;
    lastX = touch.clientX;
    lastY = touch.clientY;
    const height = rowHeight();
    if (!height) return;
    if (remainder * dy < 0) remainder = 0;
    remainder += dy / height;
    const lines = Math.trunc(remainder);
    remainder -= lines;
    if (lines === 0) return;
    const count = Math.abs(lines);
    if (term.modes.mouseTrackingMode !== "none") {
      for (let i = 0; i < count; i += 1) sendWheel(lines > 0, lastX, lastY);
    } else if (term.buffer.active.type === "alternate") {
      sendArrow(lines > 0, count);
    } else {
      term.scrollLines(lines);
    }
  };

  const onEnd = () => {
    tracking = false;
  };

  const options = { capture: true } as const;
  host.addEventListener("touchstart", onStart, { ...options, passive: true });
  host.addEventListener("touchmove", onMove, { ...options, passive: false });
  host.addEventListener("touchend", onEnd, options);
  host.addEventListener("touchcancel", onEnd, options);
  return () => {
    host.removeEventListener("touchstart", onStart, options);
    host.removeEventListener("touchmove", onMove, options);
    host.removeEventListener("touchend", onEnd, options);
    host.removeEventListener("touchcancel", onEnd, options);
  };
}
