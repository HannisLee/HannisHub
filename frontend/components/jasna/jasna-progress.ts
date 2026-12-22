import type { JasnaTaskSummary } from "./jasna-config";

export interface RepairProgress {
  taskId: string;
  percent: number;
  stage?: number;
  label?: string;
  stagePercent?: number;
  fps?: string;
  eta?: string;
}

// 只读取外层进度条。模型加载、显存占用和单个窗口的迭代也会输出百分比。
function parseLine(raw: string, ltx: boolean, taskId: string): RepairProgress | undefined {
  const line = raw.replace(/\x1b\[[0-9;?]*[a-zA-Z]/g, "").trim();
  const phase = line.match(/\bLTX\s+([1-4])\s*\/\s*4\s+([^:|%]+):\s*(\d+(?:\.\d+)?)\s*%/i);
  const other = ltx
    ? line.match(/^(?:overall|总进度)\s*:?\s*(\d+(?:\.\d+)?)\s*%/i)
    : (line.match(
        /^(?:overall|total|video|restor(?:e|ing|ation)|processing|progress|修复中|处理进度|总进度)\s*:?\s*(\d+(?:\.\d+)?)\s*%/i,
      ) ?? line.match(/^(\d+(?:\.\d+)?)%(?=\|.*(?:frame\/s|fps))/i));
  const match = phase ?? other;
  if (!match) return;
  const value = Number(phase ? phase[3] : match[1]);
  if (value > 100) return;
  const stage = phase ? Number(phase[1]) : undefined;
  const tail = line.slice((match.index ?? 0) + match[0].length);
  const counts = tail.match(/\|\s*(\d+)\s*\/\s*(\d+)\s*\[/);
  // tqdm 百分比会四舍五入，优先使用真实计数。
  const fraction =
    counts && Number(counts[2]) > 0 ? Math.min(1, Number(counts[1]) / Number(counts[2])) : Number(value) / 100;
  const stagePercent = Math.floor(fraction * 100 + 1e-8);
  const label = phase?.[2].trim();
  const translated = label
    ?.replace(/^scan$/i, "扫描")
    .replace(/^restore$/i, "修复")
    .replace(/^compose$/i, "合成");
  return {
    taskId,
    stage,
    stagePercent,
    label: stage ? `${stage}/4 ${translated} · ${stagePercent}%` : undefined,
    // 四阶段按进度等分，不表示耗时占比。保留最后 1% 等待写出成功。
    percent: Math.min(99, stage ? Math.floor(((stage - 1) * 100 + stagePercent) / 4) : stagePercent),
    fps: line.match(/([\d.]+)\s*(?:fps|frames?\/s)/i)?.[1],
    eta: line.match(/(?:<|ETA[: ]+)([\d:]+)/i)?.[1],
  };
}

export function repairProgress(task: JasnaTaskSummary, previous?: RepairProgress): RepairProgress | undefined {
  if (task.status === "completed") return { taskId: task.id, percent: 100 };
  let best = previous?.taskId === task.id ? previous : undefined;
  const lines = task.logs?.length ? task.logs : [task.last_line];
  for (const raw of lines) {
    for (const line of raw.split(/[\r\n]/)) {
      const next = parseLine(line, task.model.startsWith("ltx"), task.id);
      if (!next) continue;
      if (best?.stage && (!next.stage || next.stage < best.stage)) continue;
      if (best && next.stage === best.stage && (next.stagePercent ?? 0) < (best.stagePercent ?? 0)) continue;
      if (!best || next.percent >= best.percent) best = next;
    }
  }
  return best;
}
