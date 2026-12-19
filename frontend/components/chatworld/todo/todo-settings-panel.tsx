"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { copyToClipboard } from "../../../lib/clipboard";
import { fetchTodoApiKey, rotateTodoApiKey } from "../../../lib/todos";
import { Button, ErrorState, LoadingState } from "../../ui/primitives";
import {
  buildPaSetupPrompt,
  buildQuickTestCommand,
  buildTodoSkillMarkdown,
  normalizeBaseUrl,
} from "./todo-skill-template";

const BASE_URL_STORAGE_KEY = "hannishub:todo-skill-base-url";

/** 待办二级设置页：明文展示 API 密钥与接入地址，提供一键复制的完整 PA Skill（SKILL.md）。 */
export function TodoSettingsPanel() {
  const [apiKey, setApiKey] = useState<string | null>(null);
  const [username, setUsername] = useState("");
  const [origin, setOrigin] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [rotating, setRotating] = useState(false);
  const [confirmRotate, setConfirmRotate] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const copiedTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const currentOrigin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8081";
    setOrigin(currentOrigin);
    try {
      const saved = window.localStorage.getItem(BASE_URL_STORAGE_KEY);
      setBaseUrl(saved && saved.trim() ? saved : currentOrigin);
    } catch {
      setBaseUrl(currentOrigin);
    }
  }, []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetchTodoApiKey()
      .then(info => {
        if (!active) return;
        setApiKey(info.api_key);
        setUsername(info.username);
        setError(null);
      })
      .catch(err => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "读取待办 API 密钥失败");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, []);

  useEffect(() => () => {
    if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
  }, []);

  function updateBaseUrl(next: string) {
    setBaseUrl(next);
    try {
      const trimmed = next.trim();
      if (!trimmed || normalizeBaseUrl(trimmed) === normalizeBaseUrl(origin)) {
        window.localStorage.removeItem(BASE_URL_STORAGE_KEY);
      } else {
        window.localStorage.setItem(BASE_URL_STORAGE_KEY, trimmed);
      }
    } catch {
      // 忽略无痕模式或存储限制
    }
  }

  async function handleCopy(id: string, text: string) {
    const ok = await copyToClipboard(text);
    if (!ok) {
      setError("复制失败，请手动选中复制");
      return;
    }
    setError(null);
    setCopiedId(id);
    if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
    copiedTimerRef.current = window.setTimeout(() => {
      copiedTimerRef.current = null;
      setCopiedId(null);
    }, 1800);
  }

  async function handleRotate() {
    setRotating(true);
    setError(null);
    try {
      const info = await rotateTodoApiKey();
      setApiKey(info.api_key);
      setUsername(info.username);
      setConfirmRotate(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "重新生成密钥失败");
    } finally {
      setRotating(false);
    }
  }

  function handleDownloadSkill() {
    const blob = new Blob([skillMarkdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "SKILL.md";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  const effectiveBaseUrl = normalizeBaseUrl(baseUrl) || origin || "http://127.0.0.1:8081";
  const quickTest = useMemo(
    () => buildQuickTestCommand(effectiveBaseUrl, apiKey ?? ""),
    [effectiveBaseUrl, apiKey],
  );
  const skillMarkdown = useMemo(
    () => buildTodoSkillMarkdown(effectiveBaseUrl, apiKey ?? ""),
    [effectiveBaseUrl, apiKey],
  );
  const paPrompt = useMemo(
    () => buildPaSetupPrompt(effectiveBaseUrl, apiKey ?? ""),
    [effectiveBaseUrl, apiKey],
  );

  return (
    <div className="todo-settings-page">
      <header className="todo-settings-head">
        <div className="todo-settings-head-left">
          <Link href="/todo" className="todo-settings-back">
            <span aria-hidden="true">←</span> 返回待办
          </Link>
          <div>
            <h1 className="todo-settings-title">待办设置 · PA Skill</h1>
            <p className="todo-settings-sub">
              为个人 PA 提供完整的待办增删改查接口与 Skill 模板{username ? `（当前账号：${username}）` : ""}
            </p>
          </div>
        </div>
      </header>

      {error ? <ErrorState message={error} /> : null}

      {loading ? (
        <LoadingState />
      ) : (
        <div className="todo-settings-sections">
          <section className="todo-settings-card" aria-labelledby="todo-api-heading">
            <div className="todo-settings-card-head">
              <div>
                <h2 id="todo-api-heading" className="todo-settings-card-title">API 接入信息</h2>
                <p className="todo-settings-hint">
                  密钥以明文显示，仅可访问当前账号的 <code>/api/todos</code> 接口（增删改查、进度与分区），不会开放终端或系统设置权限。
                </p>
              </div>
            </div>

            <div className="todo-settings-field">
              <div className="todo-settings-label-row">
                <label className="todo-settings-label" htmlFor="todo-base-url">服务地址（Base URL）</label>
                {origin && normalizeBaseUrl(baseUrl) !== normalizeBaseUrl(origin) ? (
                  <button
                    type="button"
                    className="todo-settings-inline-btn"
                    onClick={() => updateBaseUrl(origin)}
                  >
                    恢复当前地址
                  </button>
                ) : null}
              </div>
              <div className="todo-settings-input-row">
                <input
                  id="todo-base-url"
                  className="todo-settings-input"
                  type="text"
                  value={baseUrl}
                  placeholder={origin || "http://127.0.0.1:8081"}
                  onChange={event => updateBaseUrl(event.target.value)}
                />
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  onClick={() => void handleCopy("baseUrl", effectiveBaseUrl)}
                >
                  {copiedId === "baseUrl" ? "已复制" : "复制地址"}
                </Button>
              </div>
              <p className="todo-settings-field-tip">
                修改地址后，下方的测试命令与 Skill 模板会自动同步更新（例如改成局域网 IP 或公网域名）。
              </p>
            </div>

            <div className="todo-settings-field">
              <div className="todo-settings-label-row">
                <span className="todo-settings-label">API 密钥（明文）</span>
              </div>
              <div className="todo-settings-input-row">
                <code className="todo-settings-secret" data-testid="todo-api-key">{apiKey ?? ""}</code>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={!apiKey}
                  onClick={() => apiKey && void handleCopy("apiKey", apiKey)}
                >
                  {copiedId === "apiKey" ? "已复制" : "复制密钥"}
                </Button>
                {confirmRotate ? (
                  <>
                    <Button
                      type="button"
                      size="sm"
                      variant="primary"
                      disabled={rotating}
                      onClick={() => void handleRotate()}
                    >
                      {rotating ? "生成中…" : "确认重新生成"}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="quiet"
                      disabled={rotating}
                      onClick={() => setConfirmRotate(false)}
                    >
                      取消
                    </Button>
                  </>
                ) : (
                  <Button
                    type="button"
                    size="sm"
                    variant="quiet"
                    onClick={() => setConfirmRotate(true)}
                  >
                    重新生成
                  </Button>
                )}
              </div>
              {confirmRotate ? (
                <p className="todo-settings-field-tip is-warn">
                  重新生成后，旧密钥会立即失效，需要把新密钥或新 Skill 更新给 PA。
                </p>
              ) : null}
            </div>

            <div className="todo-settings-field">
              <div className="todo-settings-label-row">
                <span className="todo-settings-label">连通性测试（curl）</span>
                <button
                  type="button"
                  className="todo-settings-inline-btn"
                  onClick={() => void handleCopy("curl", quickTest)}
                >
                  {copiedId === "curl" ? "已复制" : "复制命令"}
                </button>
              </div>
              <pre className="todo-settings-code"><code>{quickTest}</code></pre>
            </div>
          </section>

          <section className="todo-settings-card" aria-labelledby="todo-skill-heading">
            <div className="todo-settings-card-head">
              <div>
                <h2 id="todo-skill-heading" className="todo-settings-card-title">PA Skill 文档（SKILL.md）</h2>
                <p className="todo-settings-hint">
                  已自动填入上面的服务地址与明文密钥。可直接复制给 PA，或下载为 <code>SKILL.md</code> 放进 PA 的 skills 目录。
                </p>
              </div>
              <div className="todo-settings-actions">
                <Button
                  type="button"
                  size="sm"
                  variant="primary"
                  disabled={!apiKey}
                  onClick={() => void handleCopy("skill", skillMarkdown)}
                >
                  {copiedId === "skill" ? "已复制 SKILL.md" : "一键复制 SKILL.md"}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={!apiKey}
                  onClick={() => void handleCopy("prompt", paPrompt)}
                >
                  {copiedId === "prompt" ? "已复制提示词" : "复制给 PA 的安装提示词"}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="quiet"
                  disabled={!apiKey}
                  onClick={handleDownloadSkill}
                >
                  下载 SKILL.md
                </Button>
              </div>
            </div>

            <pre className="todo-settings-code is-tall"><code>{skillMarkdown}</code></pre>
          </section>
        </div>
      )}
    </div>
  );
}
