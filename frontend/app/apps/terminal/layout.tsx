import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import "../../../components/apps/terminal-app.css";

// 覆盖根布局的安装信息：在此页面添加到主屏幕时，得到独立的「掌上终端」图标，而不是 HannisHub
export const metadata: Metadata = {
  title: "掌上终端",
  description: "手机专用的 HannisHub 终端",
  applicationName: "掌上终端",
  manifest: "/apps/terminal/app.webmanifest",
  appleWebApp: { capable: true, title: "掌上终端", statusBarStyle: "black-translucent" },
  icons: {
    icon: [{ url: "/apps/terminal/icon-192.png", type: "image/png", sizes: "192x192" }],
    apple: "/apps/terminal/apple-touch-icon.png",
  },
};

export const viewport: Viewport = {
  themeColor: "#141413",
  width: "device-width",
  initialScale: 1,
  // 界面延伸到状态栏与底部横条之下，由样式避让安全区；底部输入栏自行避让 iPhone 横条；安卓键盘弹出时直接压缩页面高度
  viewportFit: "cover",
  interactiveWidget: "resizes-content",
};

export default function TerminalAppLayout({ children }: { children: ReactNode }) {
  return children;
}
