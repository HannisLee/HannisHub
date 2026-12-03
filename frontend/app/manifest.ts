// Web App Manifest：让 iOS / Android 浏览器可以把 HannisHub 添加到主屏幕，并以独立窗口（无地址栏）打开。
import type { MetadataRoute } from "next";

// 静态导出（output: "export"）必须显式声明，否则构建时报错
export const dynamic = "force-static";

export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/",
    name: "HannisHub",
    short_name: "HannisHub",
    description: "本机模型、远程服务器与提示词工作台",
    lang: "zh-CN",
    start_url: "/",
    scope: "/",
    display: "standalone",
    orientation: "any",
    background_color: "#141413",
    theme_color: "#141413",
    icons: [
      { src: "/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      { src: "/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
