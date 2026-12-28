"use client";

import { useState } from "react";
import { copyToClipboard } from "../../lib/clipboard";
import { useMobilePlatform, useStandalone } from "../../lib/pwa";
import { Button, PageHeader } from "../ui/primitives";
import { InstallSteps } from "./install-steps";

/** 可单独安装到手机的应用；新增应用时在 /apps/<名称>/ 下提供自己的清单与图标 */
const APPS = [
  { href: "/apps/terminal/", name: "掌上终端", icon: "/apps/terminal/icon-192.png", detail: "大字号、带提示词浮窗，和电脑端共用同一批终端" },
];

export function AppCenter() {
  const platform = useMobilePlatform();
  const standalone = useStandalone();
  const [message, setMessage] = useState("");

  async function copyLink(href: string) {
    const url = new URL(href, window.location.origin).href;
    setMessage(await copyToClipboard(url) ? "网址已复制，发到手机上用浏览器打开" : `复制失败，请手动输入：${url}`);
  }

  return (
    <div className="app-center">
      <PageHeader kicker="App" title="手机 App" description="每个 App 单独安装到手机桌面，有自己的图标和窗口。" />
      <ul className="app-center-list">
        {APPS.map(app => (
          <li key={app.href}>
            <img src={app.icon} alt="" width={56} height={56} />
            <div><strong>{app.name}</strong><span>{app.detail}</span></div>
            <div className="app-center-actions">
              {/* 整页跳转，确保浏览器读取的是该应用自己的安装清单 */}
              <a className="button button-primary button-md" href={app.href}>打开</a>
              <Button variant="secondary" onClick={() => void copyLink(app.href)}>复制网址</Button>
            </div>
          </li>
        ))}
      </ul>
      {message ? <p role="status" className="app-center-message">{message}</p> : null}
      {standalone ? <p className="app-center-message">你正在已安装的 HannisHub 里，这里无法安装其他 App。请复制网址，到浏览器里打开。</p> : null}
      <div className="app-center-guides">
        {platform !== "android" ? <section><h2>iPhone / iPad</h2><InstallSteps platform="ios" /></section> : null}
        {platform !== "ios" ? <section><h2>安卓</h2><InstallSteps platform="android" /></section> : null}
      </div>
    </div>
  );
}
