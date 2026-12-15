"use client";

import { useEffect, useState } from "react";
import { AppShell } from "../../components/layout/app-shell";

interface T3CodeTarget {
  id: string;
  label: string;
  url: string;
}

const DEFAULT_TARGETS: T3CodeTarget[] = [
  { id: "local", label: "本机", url: "/t3code/proxy/" },
];

const ACTIVE_TARGET_STORAGE_KEY = "hannishub:t3code-active-target";

export default function T3CodePage() {
  const [targets, setTargets] = useState<T3CodeTarget[]>(DEFAULT_TARGETS);
  const [activeId, setActiveId] = useState<string>("local");
  const [mountedIds, setMountedIds] = useState<string[]>(["local"]);
  const [reloadNonce, setReloadNonce] = useState<Record<string, number>>({});

  useEffect(() => {
    let cancelled = false;
    fetch("/api/t3code/targets", { credentials: "same-origin" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { targets?: T3CodeTarget[] } | null) => {
        if (cancelled || !data?.targets?.length) return;
        setTargets(data.targets);
        try {
          const saved = window.localStorage.getItem(ACTIVE_TARGET_STORAGE_KEY);
          if (saved && data.targets.some((item) => item.id === saved)) {
            setActiveId(saved);
            setMountedIds((prev) => (prev.includes(saved) ? prev : [...prev, saved]));
          }
        } catch {
          // 忽略浏览器禁用存储时的异常
        }
      })
      .catch(() => {
        // 保持默认本机目标
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const activeTarget = targets.find((item) => item.id === activeId) ?? targets[0];

  function selectTarget(id: string) {
    setActiveId(id);
    setMountedIds((prev) => (prev.includes(id) ? prev : [...prev, id]));
    try {
      window.localStorage.setItem(ACTIVE_TARGET_STORAGE_KEY, id);
    } catch {
      // 忽略浏览器禁用存储时的异常
    }
  }

  function reloadActive() {
    if (!activeTarget) return;
    setReloadNonce((prev) => ({
      ...prev,
      [activeTarget.id]: (prev[activeTarget.id] ?? 0) + 1,
    }));
  }

  return (
    <AppShell contentClassName="t3code-page">
      <div className="t3code-workspace">
        <div className="t3code-toolbar" role="tablist" aria-label="T3 Code 服务器切换">
          <div className="t3code-tabs">
            {targets.map((target) => {
              const isActive = target.id === activeTarget?.id;
              return (
                <button
                  key={target.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className={`t3code-tab${isActive ? " is-active" : ""}`}
                  onClick={() => selectTarget(target.id)}
                >
                  {target.label}
                </button>
              );
            })}
          </div>
          <div className="t3code-actions">
            <button
              type="button"
              className="t3code-action-btn"
              onClick={reloadActive}
              title="刷新当前 T3 Code 页面"
            >
              刷新
            </button>
            {activeTarget ? (
              <a
                className="t3code-action-btn"
                href={activeTarget.url}
                target="_blank"
                rel="noopener noreferrer"
                title="在新标签页独立打开当前服务器"
              >
                新标签页打开
              </a>
            ) : null}
          </div>
        </div>
        <div className="t3code-frames">
          {targets
            .filter((target) => mountedIds.includes(target.id))
            .map((target) => {
              const isActive = target.id === activeTarget?.id;
              const nonce = reloadNonce[target.id] ?? 0;
              return (
                <iframe
                  key={`${target.id}-${nonce}`}
                  className={`t3code-frame${isActive ? " is-active" : ""}`}
                  title={`T3 Code - ${target.label}`}
                  src={target.url}
                  allow="clipboard-read; clipboard-write; fullscreen; microphone"
                />
              );
            })}
        </div>
      </div>
    </AppShell>
  );
}
