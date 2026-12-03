import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "HannisHub",
  description: "本机模型、远程服务器与提示词工作台",
  applicationName: "HannisHub",
  // iOS 主屏幕 Web App：独立窗口打开；状态栏为实色黑底，内容位于状态栏之下，不做 viewport-fit 延伸，避免与固定布局冲突
  appleWebApp: {
    capable: true,
    title: "HannisHub",
    statusBarStyle: "black",
  },
  // 显式声明标签页图标：设置 icons 会覆盖 app/icon.svg 自动生成的 favicon，因此这里一并列出
  icons: {
    icon: [
      { url: "/icon-192.png", type: "image/png", sizes: "192x192" },
      { url: "/icon-512.png", type: "image/png", sizes: "512x512" },
    ],
    apple: "/apple-touch-icon.png",
  },
};

export const viewport: Viewport = {
  themeColor: "#141413",
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="zh-CN">
      <head>
        {/* Next 仅输出 mobile-web-app-capable，iOS Safari 需要带 apple- 前缀的同名标签才会以独立窗口打开 */}
        <meta name="apple-mobile-web-app-capable" content="yes" />
      </head>
      <body>{children}</body>
    </html>
  );
}
