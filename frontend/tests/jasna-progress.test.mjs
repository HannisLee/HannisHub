import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import ts from "typescript";

const source = fs.readFileSync(new URL("../components/jasna/jasna-progress.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const handlers = {};
new Function("exports", compiled.outputText)(handlers);
const { repairProgress } = handlers;

const task = { id: "a", model: "ltx-4step", status: "running", last_line: "" };
const read = (logs, previous) => repairProgress({ ...task, logs }, previous);

test("LTX 只采信外层进度，忽略子任务、普通日志和旧快照", () => {
  const noise = ["Loading 100%|████| 4/4", "0%|  | 0/4 [00:00<?, ?it/s]", "GPU 99%", "INFO: ready"];
  assert.equal(read(noise), undefined);
  const first = read(["LTX 1/4 scan:  12%|  | 120/1000 [00:03<00:22, 40.0frame/s]", ...noise]);
  assert.equal(first.percent, 3);
  assert.equal(first.eta, "00:22");
  assert.equal(first.fps, "40.0");
  assert.equal(read(noise, first), first);
  assert.equal(read(["LTX 1/4 scan:  9%"], first), first);
  const second = read(["LTX 2/4 restore: 0%", ...noise], first);
  assert.equal(second.percent, 25);
  assert.equal(read(["LTX 1/4 scan: 100%"], second), second);
  assert.equal(repairProgress({ ...task, id: "b" }, second), undefined);
});

test("帧计数优先，最后一帧仍需等待成功状态", () => {
  const progress = read(["LTX 4/4 compose:  53%|████| 16/30 [00:00<00:00, 116.90frame/s]"]);
  assert.equal(progress.percent, 88);
  assert.match(progress.label, /4\/4 合成/);
  assert.equal(read(["LTX 4/4 compose: 100%"], progress).percent, 99);
  assert.equal(repairProgress({ ...task, status: "completed" }, progress).percent, 100);
  assert.equal(repairProgress({ ...task, status: "failed" }, progress).percent, 88);
});

test("普通修复进度不受上传、下载百分比影响", () => {
  const progress = repairProgress({ ...task, model: "basicvsrpp", logs: ["修复中 37%", "download: 99%"] });
  assert.equal(progress.percent, 37);
});
