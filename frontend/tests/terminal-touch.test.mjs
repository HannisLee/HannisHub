import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import ts from "typescript";

function load(path) {
  const loaded = { exports: {} };
  const source = fs.readFileSync(new URL(path, import.meta.url), "utf8");
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  new Function("exports", "module", compiled)(loaded.exports, loaded);
  return loaded.exports;
}

const { bindTerminalTouchScroll } = load("../lib/terminal-touch.ts");

// 模拟 xterm 的行列与像素尺寸：每行 20px，共 10 行
function fakeEnvironment({ mouseTrackingMode = "none", bufferType = "normal", applicationCursorKeysMode = false } = {}) {
  const host = new EventTarget();
  const screen = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 400, height: 200 }) };
  const term = {
    rows: 10,
    cols: 20,
    modes: { mouseTrackingMode, applicationCursorKeysMode },
    buffer: { active: { type: bufferType } },
    scrollCalls: [],
    inputs: [],
    scrollLines(lines) { this.scrollCalls.push(lines); },
    input(data) { this.inputs.push(data); },
  };
  return { host, screen, term };
}

function touchEvent(type, points) {
  const event = new Event(type, { cancelable: true, bubbles: true });
  event.touches = points.map(([clientX, clientY]) => ({ clientX, clientY }));
  return event;
}

function drag(host, ys, x = 100) {
  host.dispatchEvent(touchEvent("touchstart", [[x, ys[0]]]));
  const prevented = [];
  for (const y of ys.slice(1)) {
    const move = touchEvent("touchmove", [[x, y]]);
    host.dispatchEvent(move);
    prevented.push(move.defaultPrevented);
  }
  host.dispatchEvent(touchEvent("touchend", []));
  return prevented;
}

test("普通缓冲区上滑回滚区，按行数滚动", () => {
  const { host, screen, term } = fakeEnvironment();
  bindTerminalTouchScroll(host, screen, term);
  // 每段上移 20px 等于 1 行，两段共 2 行
  drag(host, [200, 180, 160]);
  assert.deepEqual(term.scrollCalls, [1, 1]);
  assert.deepEqual(term.inputs, []);
});

test("下滑向上滚动，不足一行的拖动量会累积", () => {
  const { host, screen, term } = fakeEnvironment();
  bindTerminalTouchScroll(host, screen, term);
  drag(host, [100, 110, 120, 130]); // 每次 10px，累计 30px = 1.5 行
  assert.deepEqual(term.scrollCalls, [-1]);
});

test("所有纵向拖动都阻止默认行为，避免触发页面下拉刷新", () => {
  const { host, screen, term } = fakeEnvironment();
  bindTerminalTouchScroll(host, screen, term);
  const prevented = drag(host, [200, 190, 180]);
  assert.deepEqual(prevented, [true, true]);
});

test("备用缓冲区（如 vim）发送方向键", () => {
  const { host, screen, term } = fakeEnvironment({ bufferType: "alternate" });
  bindTerminalTouchScroll(host, screen, term);
  drag(host, [200, 180]); // 上移 20px = 1 行 -> 向下方向键
  assert.deepEqual(term.inputs, ["\x1b[B"]);
  assert.deepEqual(term.scrollCalls, []);
});

test("备用缓冲区在应用光标模式下使用 SS3 前缀", () => {
  const { host, screen, term } = fakeEnvironment({ bufferType: "alternate", applicationCursorKeysMode: true });
  bindTerminalTouchScroll(host, screen, term);
  drag(host, [180, 200]); // 下移 20px = 1 行 -> 向上方向键
  assert.deepEqual(term.inputs, ["\x1bOA"]);
});

test("开启鼠标上报的程序收到 SGR 滚轮事件", () => {
  const { host, screen, term } = fakeEnvironment({ mouseTrackingMode: "any" });
  bindTerminalTouchScroll(host, screen, term);
  drag(host, [200, 180], 100); // 上移 1 行 -> 向下滚轮，x=100 落在第 6 列
  assert.deepEqual(term.inputs, ["\x1b[<65;6;10M"]);
  assert.deepEqual(term.scrollCalls, []);
});

test("多指触摸不滚动，但仍阻止默认行为", () => {
  const { host, screen, term } = fakeEnvironment();
  bindTerminalTouchScroll(host, screen, term);
  host.dispatchEvent(touchEvent("touchstart", [[100, 200], [150, 200]]));
  const move = touchEvent("touchmove", [[100, 150], [150, 150]]);
  host.dispatchEvent(move);
  assert.equal(move.defaultPrevented, true);
  assert.deepEqual(term.scrollCalls, []);
});

test("解绑后不再接管触摸", () => {
  const { host, screen, term } = fakeEnvironment();
  const dispose = bindTerminalTouchScroll(host, screen, term);
  dispose();
  const move = touchEvent("touchmove", [[100, 100]]);
  host.dispatchEvent(move);
  assert.equal(move.defaultPrevented, false);
});
