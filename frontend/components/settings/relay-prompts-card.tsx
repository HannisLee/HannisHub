"use client";

import { useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage, formatDate } from "../../lib/format";
import { Badge, Button, Card, CardHeader, ErrorState } from "../ui/primitives";

export type PromptsRelayStatus = {
  prompt_count: number;
  group_count: number;
  total_requests: number;
  failed_requests: number;
  last_request_at: string | null;
  last_error: string | null;
};

export type PromptsRelayConfigSlice = {
  relay_api_key: string;
  prompts_enabled: boolean;
};

export function buildWin32PromptSyncGuide(origin: string, apiKey: string): string {
  const cleanOrigin = origin.replace(/\/+$/, "");
  const baseUrl = `${cleanOrigin}/relay/prompts`;
  const syncUrl = `${cleanOrigin}/relay/prompts/sync`;
  return `请为当前 Win32 桌面项目接入 HannisHub 提示词云端同步接口，实现与 HannisHub 服务器端提示词历史记录的双向联动与云端备份（以 HannisHub 服务器为主存储，本地仅做缓存与离线队列）。

## 1. 接入信息与鉴权
- 基础地址：\`${baseUrl}\`
- 批量同步地址：\`${syncUrl}\`
- 鉴权方式：所有请求在 HTTP Header 携带：
  \`Authorization: Bearer ${apiKey}\`
  （同样兼容 \`x-api-key: ${apiKey}\`）
- 内容格式：UTF-8 JSON（\`Content-Type: application/json; charset=utf-8\`），Win32 端可用 WinHTTP / libcurl / WinInet 发起请求。

## 2. 提示词数据结构
每条提示词 JSON 字段如下：
\`\`\`json
{
  "id": "prompt_a1b2c3d4e5f6",
  "content": "最终展示/复制的提示词正文",
  "raw_content": "ASR 语音转写原始文本（可选，默认同 content）",
  "polished_content": "润色后的文本（可选，默认空字符串）",
  "group_id": "",
  "favorite": false,
  "created_at": "2026-12-18T06:00:00+00:00",
  "updated_at": "2026-12-18T06:00:00+00:00"
}
\`\`\`

## 3. 接口清单
1. **读取全部 / 增量拉取**：\`GET ${baseUrl}\`
   - 可选 Query 参数：\`since=<ISO时间>\`（仅返回更新时间 >= since 的条目）、\`q=<关键词>\`、\`limit=<条数>\`。
   - 返回：\`{"prompts": [...], "groups": [...], "total": 42, "server_time": "..."}\`（收藏置顶，其余按 \`updated_at\` 倒序）。
2. **新增一条提示词**：\`POST ${baseUrl}\`
   - Body：\`{"content": "...", "raw_content": "...", "polished_content": "", "favorite": false}\`（可选自定义 \`id\`、\`created_at\`、\`updated_at\`）。
   - 返回 HTTP 201 及服务端保存后的完整条目；HannisHub 网页端「提示词」页面立即同步可见。
3. **修改一条提示词**：\`PUT ${baseUrl}/{id}\`（也支持 \`PATCH\`）
   - Body 传需修改的字段（\`content\` / \`raw_content\` / \`polished_content\` / \`favorite\` / \`group_id\`），服务端自动刷新 \`updated_at\`。
4. **收藏 / 取消收藏**：\`PUT ${baseUrl}/{id}/favorite\`，Body：\`{"favorite": true}\`。
5. **删除一条提示词**：\`DELETE ${baseUrl}/{id}\`，返回 \`{"ok": true, "id": "..."}\`。
6. **批量双向同步（推荐用于首次迁移与定时同步）**：\`POST ${syncUrl}\`
   - Body：
     \`\`\`json
     {
       "items": [ /* 本地新增或修改过的提示词数组 */ ],
       "deleted_ids": [ /* 本地删除的提示词 ID 数组 */ ]
     }
     \`\`\`
   - 服务端按 \`id\` 幂等合并（\`updated_at\` 较新者胜出，不传 \`id\` 时按 \`(content, created_at)\` 去重），返回合并统计与最新全量 \`prompts\` 列表：
     \`{"ok": true, "created": 1, "updated": 0, "skipped": 0, "deleted": 0, "prompts": [...], "groups": [...], "server_time": "..."}\`。

## 4. Win32 客户端联动与备份建议
1. **启动与首次迁移**：程序启动时把本地已有历史记录通过 \`POST ${syncUrl}\` 一次性上传合并，并用返回的 \`prompts\` 刷新本地列表与缓存文件，同时记录 \`server_time\`。
2. **实时写入**：在 Win32 端用 ASR 转写生成/编辑提示词并保存时，立即在后台线程调用 \`POST ${baseUrl}\` 或 \`PUT ${baseUrl}/{id}\`；收藏与删除同理；若当前断网则先写入本地待同步队列，联网后自动走 \`POST ${syncUrl}\` 补传。
3. **跨端拉取**：程序切回前台或每隔 30–60 秒调用 \`GET ${baseUrl}\`（或带 \`since\`），把在 HannisHub 网页端新建/编辑的提示词同步到 Win32 本地列表。
4. **线程安全**：所有网络请求放在工作线程执行，完成后通过 \`PostMessage\` 通知 UI 线程刷新列表，避免阻塞 Win32 消息循环。`;
}

export function RelayPromptsCard({
  config,
  promptsStatus,
  effectiveOrigin,
  onStatusUpdated,
}: {
  config: PromptsRelayConfigSlice;
  promptsStatus: PromptsRelayStatus;
  effectiveOrigin: string;
  onStatusUpdated: (nextStatus: unknown) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [saveError, setSaveError] = useState("");
  const [showPrompt, setShowPrompt] = useState(false);

  async function togglePromptsEnabled(nextEnabled: boolean) {
    setBusy(true);
    setSaveError("");
    setNotice("");
    try {
      const data = await apiFetch(API_PATHS.llmRelay, {
        method: "PUT",
        body: jsonBody({ prompts_enabled: nextEnabled }),
      });
      onStatusUpdated(data);
      setNotice(nextEnabled ? "提示词同步中转已启用。" : "提示词同步中转已停用。");
    } catch (error) {
      setSaveError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function copyField(label: string, value: string) {
    if (!value) return;
    const ok = await copyToClipboard(value);
    setNotice(ok ? `已复制${label}。` : `复制${label}失败，请手动选中复制。`);
  }

  const promptsUrl = `${effectiveOrigin}/relay/prompts`;
  const syncUrl = `${effectiveOrigin}/relay/prompts/sync`;
  const curlListCmd = `curl "${promptsUrl}" \\\n  -H "Authorization: Bearer ${config.relay_api_key}"`;
  const win32Prompt = buildWin32PromptSyncGuide(effectiveOrigin, config.relay_api_key);

  return (
    <Card>
      <CardHeader
        title="提示词云端同步中转"
        description="对外开放 HannisHub 提示词读写与批量双向同步接口，复用上方「中转 API Key」鉴权，与本机「提示词」页面共用同一份云端存储，实现多端联动与实时备份。"
        titleActions={
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <Badge tone={config.prompts_enabled ? "success" : "neutral"}>
              {config.prompts_enabled ? "已启用" : "已停用"}
            </Badge>
            <Badge tone="neutral">
              云端 {promptsStatus.prompt_count} 条提示词
            </Badge>
          </div>
        }
        actions={
          <Button
            type="button"
            variant={config.prompts_enabled ? "secondary" : "primary"}
            disabled={busy}
            onClick={() => void togglePromptsEnabled(!config.prompts_enabled)}
          >
            {config.prompts_enabled ? "停用提示词同步" : "启用提示词同步"}
          </Button>
        }
      />

      {promptsStatus.last_error ? (
        <p role="alert" className="card-footer-note" style={{ color: "var(--status-error, #e5534b)" }}>
          最近错误：{promptsStatus.last_error}
        </p>
      ) : null}

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))",
          gap: 12,
          marginTop: 12,
        }}
      >
        <div>
          <div className="field-hint">云端提示词</div>
          <div style={{ fontSize: 18, fontWeight: 600 }}>{promptsStatus.prompt_count}</div>
        </div>
        <div>
          <div className="field-hint">累计同步请求</div>
          <div style={{ fontSize: 18, fontWeight: 600 }}>{promptsStatus.total_requests}</div>
        </div>
        <div>
          <div className="field-hint">失败次数</div>
          <div style={{ fontSize: 18, fontWeight: 600 }}>{promptsStatus.failed_requests}</div>
        </div>
        <div>
          <div className="field-hint">最近请求</div>
          <div style={{ fontSize: 14, fontWeight: 500, marginTop: 4 }}>
            {promptsStatus.last_request_at ? formatDate(promptsStatus.last_request_at) : "暂无"}
          </div>
        </div>
      </div>

      <div
        style={{
          display: "grid",
          gap: 10,
          marginTop: 16,
          padding: 12,
          borderRadius: 8,
          background: "var(--surface-2, rgba(255,255,255,0.03))",
          border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
        }}
      >
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
          <div style={{ minWidth: 0 }}>
            <div className="field-hint">提示词读写地址（GET 列表 / POST 新增 / PUT|DELETE /&#123;id&#125;）</div>
            <code style={{ fontSize: 13, wordBreak: "break-all" }}>{promptsUrl}</code>
          </div>
          <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("提示词读写地址", promptsUrl)}>
            复制地址
          </Button>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
          <div style={{ minWidth: 0 }}>
            <div className="field-hint">批量双向同步地址（POST 合并上传并拉取全量最新列表）</div>
            <code style={{ fontSize: 13, wordBreak: "break-all" }}>{syncUrl}</code>
          </div>
          <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("批量同步地址", syncUrl)}>
            复制地址
          </Button>
        </div>

        <div className="field-hint">
          鉴权密钥直接复用上方「中转 API Key」（Header 携带 <code>Authorization: Bearer &lt;中转 API Key&gt;</code>）。
        </div>
      </div>

      {saveError ? <ErrorState message={saveError} /> : null}
      {notice ? <p className="card-footer-note">{notice}</p> : null}

      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 14 }}>
        <Button type="button" variant="primary" onClick={() => void copyField("Win32 提示词同步接入提示词", win32Prompt)}>
          复制 Win32 同步提示词
        </Button>
        <Button type="button" variant="secondary" onClick={() => setShowPrompt(v => !v)}>
          {showPrompt ? "收起同步提示词" : "查看同步提示词"}
        </Button>
      </div>

      {showPrompt ? (
        <div style={{ display: "grid", gap: 8, marginTop: 14 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <span className="field-hint">Win32 本地项目提示词联动与云端同步接入提示词（已自动填入当前地址与密钥）</span>
            <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("Win32 同步提示词", win32Prompt)}>
              复制全部
            </Button>
          </div>
          <pre
            style={{
              margin: 0,
              padding: 10,
              borderRadius: 6,
              background: "var(--surface-2, rgba(255,255,255,0.03))",
              border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
              fontSize: 12,
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
              maxHeight: 360,
              overflowY: "auto",
            }}
          >
            {win32Prompt}
          </pre>
        </div>
      ) : null}

      <div style={{ display: "grid", gap: 8, marginTop: 14 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <span className="field-hint">外网 curl 测试示例（读取提示词列表）</span>
          <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("curl 提示词列表命令", curlListCmd)}>
            复制命令
          </Button>
        </div>
        <pre
          style={{
            margin: 0,
            padding: 10,
            borderRadius: 6,
            background: "var(--surface-2, rgba(255,255,255,0.03))",
            border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
            fontSize: 12,
            overflowX: "auto",
          }}
        >
          {curlListCmd}
        </pre>
      </div>
    </Card>
  );
}
