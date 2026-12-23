"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage, formatBytes, formatDate } from "../../lib/format";
import { useShell } from "../layout/shell-context";
import { Button, Card, CardHeader, EmptyState, ErrorState, Field, LoadingState } from "../ui/primitives";

type RelayPage = { id: string; title: string; size: number; created: number; updated: number; url: string };

type RelayStatus = {
  api_key: string;
  public_base_url: string;
  effective_base_url: string;
  publish_url: string;
  max_bytes: number;
  pages: RelayPage[];
};

/** 生成给 Agent 的 Skill 文本（SKILL.md），已内嵌上传地址与密钥，可直接复制。 */
function buildSkill(status: RelayStatus): string {
  const { publish_url: url, api_key: key } = status;
  return `---
name: html-relay
description: 把本机生成的单个 HTML 报告/页面发布成可公网访问的链接。当需要给用户展示 HTML 报告、可视化结果、实验总结，或用户说"发我链接""给我看看报告"时使用。
---

# HTML 中转发布

服务器上没法直接给用户看 HTML 时，用本 Skill 把单个 HTML 文件上传到 HannisHub，拿到公网链接发给用户。

## 要求
- 只能是**单个自包含 HTML 文件**：CSS / JS 内联；图片用 base64 data URI 内联或引用公网 CDN。不要引用本机相对路径资源（不会被上传）。
- 大小上限 ${Math.round(status.max_bytes / 1024 / 1024)} MB。
- 页面在沙箱中打开（脚本可运行，但没有 localStorage / Cookie）。

## 发布
\`\`\`bash
curl -sS -X POST "${url}" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: text/html; charset=utf-8" \\
  --data-binary @report.html
\`\`\`
返回 JSON：\`{"id": "...", "title": "...", "url": "${status.effective_base_url}/p/...", ...}\`，把其中的 \`url\` 发给用户。

可选查询参数：
- \`?title=标题\`：指定列表中显示的标题（默认取 HTML 的 <title>）。
- \`?id=<已有id>\`：覆盖已发布的页面，链接保持不变（更新同一份报告时使用）。

没有 curl 时：
\`\`\`bash
python3 -c "import sys,urllib.request as u;print(u.urlopen(u.Request('${url}',data=open(sys.argv[1],'rb').read(),headers={'Authorization':'Bearer ${key}','Content-Type':'text/html; charset=utf-8'})).read().decode())" report.html
\`\`\`

## 注意
- 链接任何人可打开（链接本身不可猜测），不要发布含密钥、密码等敏感内容的页面。
- 发布后直接把 url 回复给用户即可，不要再尝试在本地起 HTTP 服务。
`;
}

export function HtmlRelayPanel() {
  const shell = useShell();
  const allowed = shell?.admin || shell?.permissions?.includes("html_relay");
  const [status, setStatus] = useState<RelayStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [actionError, setActionError] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [showKey, setShowKey] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const data = await apiFetch<RelayStatus>(API_PATHS.htmlRelay);
      setStatus(data);
      setBaseUrl(data.public_base_url);
      setLoadError("");
    } catch (error) {
      setLoadError(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (allowed) void refresh();
  }, [allowed, refresh]);

  const skill = useMemo(() => (status ? buildSkill(status) : ""), [status]);

  if (!allowed) return null;

  async function run(action: () => Promise<RelayStatus | null>, success: string) {
    setBusy(true);
    setActionError("");
    setNotice("");
    try {
      const data = await action();
      if (data) {
        setStatus(data);
        setBaseUrl(data.public_base_url);
      }
      setNotice(success);
    } catch (error) {
      setActionError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function copy(label: string, value: string) {
    const ok = await copyToClipboard(value);
    setNotice(ok ? `已复制${label}。` : `复制${label}失败，请手动选中复制。`);
  }

  const saveBaseUrl = (value: string) => run(
    () => apiFetch<RelayStatus>(`${API_PATHS.htmlRelay}/settings`, { method: "PUT", body: jsonBody({ public_base_url: value }) }),
    "公网地址已保存，Skill 文本已同步更新。",
  );

  const rotate = () => {
    if (!window.confirm("重新生成密钥后，已分发给 Agent 的旧 Skill 会立即失效，确定继续？")) return;
    void run(() => apiFetch<RelayStatus>(`${API_PATHS.htmlRelay}/rotate-key`, { method: "POST" }), "已生成新密钥，请重新复制 Skill。");
  };

  const remove = (page: RelayPage) => {
    if (!window.confirm(`删除「${page.title}」？公开链接将立即失效。`)) return;
    void run(async () => {
      await apiFetch(`${API_PATHS.htmlRelay}/pages/${encodeURIComponent(page.id)}`, { method: "DELETE" });
      return apiFetch<RelayStatus>(API_PATHS.htmlRelay);
    }, "页面已删除。");
  };

  const origin = typeof window !== "undefined" ? window.location.origin : "";

  return (
    <>
      <header className="page-header">
        <div>
          <h1 className="page-title">HTML 中转</h1>
          <p className="page-description">把 Agent 在服务器上生成的单个 HTML 报告上传到 Hub，返回可公网访问的链接。把下方 Skill 复制给 Agent 即可。</p>
        </div>
      </header>

      {loading ? <LoadingState label="正在读取 HTML 中转配置…" /> : null}
      {loadError ? <ErrorState message={loadError} /> : null}
      {notice ? <p className="card-footer-note" role="status">{notice}</p> : null}
      {actionError ? <ErrorState message={actionError} /> : null}

      {status ? (
        <div className="stack-grid">
          <Card>
            <CardHeader
              title="Agent Skill"
              description="已内嵌上传地址与密钥。保存为 Agent 的 skills/html-relay/SKILL.md，或直接粘贴到对话 / AGENTS.md 中。"
              actions={<Button type="button" onClick={() => void copy(" Skill", skill)}>复制 Skill</Button>}
            />
            <pre style={{ maxHeight: 360, overflow: "auto", padding: 12, borderRadius: 8, fontSize: 12, lineHeight: 1.55, whiteSpace: "pre-wrap", wordBreak: "break-all", background: "var(--color-surface-2, rgba(127,127,127,0.08))" }}>
              {showKey ? skill : skill.split(status.api_key).join("hrelay_••••••••")}
            </pre>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
              <Button type="button" variant="secondary" size="sm" onClick={() => setShowKey(value => !value)}>{showKey ? "隐藏密钥" : "显示密钥"}</Button>
              <Button type="button" variant="secondary" size="sm" onClick={() => void copy("密钥", status.api_key)}>复制密钥</Button>
              <Button type="button" variant="danger" size="sm" disabled={busy} onClick={rotate}>重新生成密钥</Button>
            </div>
          </Card>

          {shell?.admin ? <Card>
            <CardHeader title="公网地址" description={`返回给 Agent 的链接前缀，当前生效：${status.effective_base_url}`} />
            <form
              style={{ display: "flex", gap: 8, alignItems: "flex-end", flexWrap: "wrap" }}
              onSubmit={event => { event.preventDefault(); void saveBaseUrl(baseUrl); }}
            >
              <Field label="公网访问地址" hint="留空则使用请求的 Host；经 FRP / 反代访问时建议填写，如 https://models.lihan.online">
                <input type="text" value={baseUrl} placeholder={origin} onChange={event => setBaseUrl(event.target.value)} disabled={busy} style={{ minWidth: 320 }} />
              </Field>
              {origin && baseUrl !== origin ? (
                <Button type="button" variant="secondary" disabled={busy} onClick={() => void saveBaseUrl(origin)}>使用当前地址</Button>
              ) : null}
              <Button type="submit" disabled={busy}>保存</Button>
            </form>
          </Card> : null}

          <Card>
            <CardHeader title="已发布页面" description={`共 ${status.pages.length} 个；链接无需登录即可访问，页面脚本在隔离沙箱中运行。`} actions={<Button type="button" variant="secondary" size="sm" disabled={busy} onClick={() => void refresh()}>刷新</Button>} />
            {status.pages.length === 0 ? <EmptyState title="还没有发布的页面" detail="把 Skill 交给 Agent 后，它上传的 HTML 会出现在这里。" /> : (
              <div style={{ display: "grid", gap: 8 }}>
                {status.pages.map(page => (
                  <div key={page.id} style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", padding: "8px 0", borderBottom: "1px solid var(--color-border, rgba(127,127,127,0.15))" }}>
                    <div style={{ flex: "1 1 260px", minWidth: 0 }}>
                      <a href={page.url} target="_blank" rel="noreferrer" style={{ fontWeight: 600, wordBreak: "break-all" }}>{page.title}</a>
                      <div className="field-hint">{formatBytes(page.size)} · 更新于 {formatDate(page.updated)} · <code>{page.id}</code></div>
                    </div>
                    <Button type="button" variant="secondary" size="sm" onClick={() => void copy("链接", page.url)}>复制链接</Button>
                    <Button type="button" variant="danger" size="sm" disabled={busy} onClick={() => remove(page)}>删除</Button>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>
      ) : null}
    </>
  );
}
