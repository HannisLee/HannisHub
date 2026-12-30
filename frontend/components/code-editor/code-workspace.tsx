"use client";

import dynamic from "next/dynamic";
import { useState } from "react";
import { useShell } from "../layout/shell-context";
import "./code-editor.css";
import type { CodeLanguage } from "./code-editor";

// 编辑器只在浏览器中运行，单独分包，不影响其他页面的加载体积
const CodeEditor = dynamic(() => import("./code-editor"), {
  ssr: false,
  loading: () => <div className="code-loading">正在载入编辑器…</div>,
});

const LANGUAGES: { id: CodeLanguage; label: string }[] = [
  { id: "python", label: "Python" },
  { id: "cuda", label: "CUDA" },
];

export function CodeWorkspace() {
  const username = useShell()?.username ?? "";
  const [language, setLanguage] = useState<CodeLanguage>("python");
  const [saveFailed, setSaveFailed] = useState(false);

  return (
    <div className="code-workspace">
      <div className="code-toolbar">
        <div className="segmented" role="tablist" aria-label="代码语言">
          {LANGUAGES.map(item => (
            <button key={item.id} type="button" role="tab" aria-selected={language === item.id} onClick={() => setLanguage(item.id)}>{item.label}</button>
          ))}
        </div>
        <span className={saveFailed ? "code-status is-error" : "code-status"} role="status">
          {saveFailed ? "保存失败，请先复制代码备份" : "自动保存在当前浏览器"}
        </span>
      </div>
      <CodeEditor key={username} username={username} language={language} onSaveFailed={setSaveFailed} />
    </div>
  );
}
