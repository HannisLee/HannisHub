"use client";

import { useSyncExternalStore } from "react";

export type MobilePlatform = "ios" | "android" | "desktop";

function detectPlatform(): MobilePlatform {
  const agent = navigator.userAgent;
  if (/Android/i.test(agent)) return "android";
  // iPadOS 默认使用桌面 UA，靠触点数区分真正的 Mac
  if (/iPhone|iPad|iPod/i.test(agent) || (/Macintosh/i.test(agent) && navigator.maxTouchPoints > 1)) return "ios";
  return "desktop";
}

function detectStandalone(): boolean {
  return window.matchMedia("(display-mode: standalone)").matches
    || (navigator as Navigator & { standalone?: boolean }).standalone === true;
}

const subscribeNever = () => () => {};

/** 当前设备平台；静态导出的 HTML 中统一为 desktop，载入后再切换 */
export function useMobilePlatform(): MobilePlatform {
  return useSyncExternalStore<MobilePlatform>(subscribeNever, detectPlatform, () => "desktop");
}

/** 是否已从主屏幕图标以独立窗口打开 */
export function useStandalone(): boolean {
  return useSyncExternalStore(subscribeNever, detectStandalone, () => false);
}
