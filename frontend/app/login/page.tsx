"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { apiFetch } from "../../lib/api";
import { canVisitPage, homeFor, type AccountRole } from "../../lib/navigation";
import { DocumentTitle } from "../../components/layout/document-title";

interface AuthStatus {
  authenticated: boolean;
  configured: boolean;
  username?: string | null;
  role?: AccountRole | null;
}

interface AuthResponse {
  ok: boolean;
  username: string;
  role?: AccountRole | null;
}

function nextPath(username: string | null | undefined, role?: AccountRole | null): string {
  const home = homeFor(username, role);
  const value = new URLSearchParams(window.location.search).get("next");
  if (!value?.startsWith("/") || value.startsWith("//") || value.includes("\\")) return home;
  const next = new URL(value, window.location.origin);
  if (next.origin !== window.location.origin || next.pathname === "/" || next.pathname.replace(/\/$/, "") === "/login") return home;
  return canVisitPage(username, next.pathname, role) ? next.pathname + next.search + next.hash : home;
}

export default function LoginPage() {
  const router = useRouter();
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void apiFetch<AuthStatus>("/api/auth/status")
      .then(value => {
        setStatus(value);
        if (value.authenticated) router.replace(nextPath(value.username, value.role));
      })
      .catch(reason => setError(reason instanceof Error ? reason.message : "无法读取登录状态"));
  }, [router]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    if (!status) return;
    if (!status.configured && password !== confirmPassword) {
      setError("两次输入的密码不一致");
      return;
    }
    setBusy(true);
    try {
      const result = await apiFetch<AuthResponse>(status.configured ? "/api/auth/login" : "/api/auth/setup", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      router.replace(nextPath(result.username, result.role));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "操作失败，请稍后重试");
      setBusy(false);
    }
  }

  return (
    <main className="login-page">
      <DocumentTitle title="登录" />
      <section className="login-panel" aria-labelledby="login-title">
        <div className="brand-lockup login-brand">
          <span className="brand-mark" aria-hidden="true"><img src="/icon-192.png" alt="" width={38} height={38} /></span>
          <div><strong>HannisHub</strong><span>本地管理工作台</span></div>
        </div>
        <h1 id="login-title">{status?.configured ? "登录" : "初始化管理员账号"}</h1>
        <p className="login-description">{status?.configured ? "登录后管理本机模型、GPU、远程服务器与提示词。" : "第一次使用时创建一个本地管理员账号。"}</p>
        {error ? <div className="error-state" role="alert"><strong>无法继续</strong><span>{error}</span></div> : null}
        {!status && !error ? <div className="login-loading"><span className="loading-line" />正在检查工作区…</div> : null}
        {status ? <form className="form-grid login-form" onSubmit={submit}>
          <label className="field"><span className="field-label">用户名</span><input required minLength={3} maxLength={64} value={username} onChange={event => setUsername(event.target.value)} autoComplete="username" /></label>
          <label className="field"><span className="field-label">密码</span><input required minLength={8} type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete={status.configured ? "current-password" : "new-password"} /></label>
          {!status.configured ? <label className="field"><span className="field-label">确认密码</span><input required minLength={8} type="password" value={confirmPassword} onChange={event => setConfirmPassword(event.target.value)} autoComplete="new-password" /></label> : null}
          <button className="button button-primary button-lg" type="submit" disabled={busy}>{busy ? "处理中…" : status.configured ? "登录 HannisHub" : "创建管理员账号"}</button>
        </form> : null}
        <p className="login-footer">服务地址：FastAPI · 8081</p>
      </section>
    </main>
  );
}
