import type { IconName } from "../components/ui/icon";

export interface NavItem {
  href: string;
  label: string;
  /** 浏览器标签页标题，未设置时回退到 label */
  title?: string;
  icon: IconName;
  /** 仅管理员可见 */
  adminOnly?: boolean;
}

export interface NavGroup {
  /** 本地布局使用的稳定标识，排序与折叠状态都按它保存 */
  id: string;
  label: string;
  items: NavItem[];
}

/** 管理员与普通账号登录后的默认页面 */
export const ADMIN_HOME = "/terminal";
export const REGULAR_HOME = "/chat-lobby";
/** 终端账号（绑定了本机 Linux 用户）只能使用终端、手机 App 安装页、集群 GPU 监控与修改自己的密码 */
export const TERMINAL_HOME = "/terminal";
const TERMINAL_PAGES = [TERMINAL_HOME, "/settings/users", "/gpu-monitor", "/apps"];

/** 账号角色：与后端 /api/auth/status 的 role 一致 */
export type AccountRole = "admin" | "terminal" | "regular";

export const navigation: NavGroup[] = [
  {
    id: "apps",
    label: "App",
    items: [
      { href: "/apps", label: "手机 App", icon: "phone", adminOnly: true },
    ],
  },
  {
    id: "chatworld",
    label: "聊天大厅",
    items: [
      { href: "/chat-lobby", label: "聊天大厅", icon: "lobby" },
      { href: "/chat", label: "聊天室", icon: "chat" },
      { href: "/todo", label: "待办", icon: "tasks" },
      { href: "/private-chat", label: "私聊", icon: "chat", adminOnly: true },
    ],
  },
  {
    id: "agents",
    label: "Agent",
    items: [
      { href: "/claude", label: "Claude 对话", icon: "code", adminOnly: true },
    ],
  },
  {
    id: "code",
    label: "代码",
    items: [
      { href: "/code", label: "在线代码", icon: "code", adminOnly: true },
    ],
  },
  {
    id: "prompts",
    label: "提示词",
    items: [
      { href: "/prompts", label: "提示词", icon: "prompts" },
      { href: "/prompts/lobby", label: "提示词大厅", icon: "promptLobby" },
    ],
  },
  {
    id: "models",
    label: "模型管理",
    items: [
      { href: "/llama/models", label: "推理服务", icon: "models" },
      { href: "/llama/gpu", label: "GPU 监控", icon: "gpu" },
      { href: "/gpu-monitor", label: "集群 GPU", title: "集群 GPU 监控", icon: "gpu", adminOnly: true },
      { href: "/llama/asr", label: "ASR 转写", icon: "asr" },
      { href: "/llama/ocr", label: "OCR识别", icon: "documents" },
      { href: "/jasna", label: "Jasna 修复", title: "Jasna 视频修复", icon: "video", adminOnly: true },
      { href: "/douyin", label: "抖音下载", title: "抖音视频下载", icon: "download", adminOnly: true },
      { href: "/llama/settings", label: "模型设置", icon: "settings" },
    ],
  },
  // 远程服务器分组暂时从侧栏隐藏，页面与组件代码保留，取消注释即可恢复
  // {
  //   id: "server",
  //   label: "远程服务器",
  //   items: [
  //     { href: "/server/connections", label: "服务器连接", icon: "connections" },
  //     { href: "/server/tasks", label: "远程任务", icon: "tasks" },
  //   ],
  // },
  {
    id: "settings",
    label: "设置",
    items: [
      { href: "/settings/global", label: "全局设置", icon: "settings", adminOnly: true },
      { href: "/browser", label: "远程浏览器", icon: "browser", adminOnly: true },
      { href: "/desktop", label: "远程桌面", icon: "desktop", adminOnly: true },
      { href: "/t3code", label: "T3 Code", icon: "code", adminOnly: true },
      { href: "/settings/proxy", label: "代理服务", icon: "connections", adminOnly: true },
      { href: "/settings/relay", label: "中转站", icon: "connections", adminOnly: true },
      { href: "/settings/html-relay", label: "HTML 中转", icon: "documents", adminOnly: true },
      { href: "/settings", label: "AI 能力", icon: "settings" },
      { href: "/settings/big-label", label: "大Label", icon: "settings" },
      { href: "/settings/users", label: "用户管理", icon: "users" },
      { href: "/files", label: "文件游览", icon: "files" },
      // 服务器文件已整合进文件游览顶部的服务器连接切换栏，侧栏入口隐藏
      // { href: "/files/server", label: "服务器文件", title: "服务器文件", icon: "downloads" },
      { href: "/files/documents", label: "文档查看", icon: "documents" },
      // 点云预览暂时从侧栏隐藏，页面与组件代码保留，取消注释即可恢复
      // { href: "/files/point-clouds", label: "点云预览", icon: "pointcloud" },
      { href: ADMIN_HOME, label: "终端", icon: "terminal", adminOnly: true },
    ],
  },
];

/** 取导航项对应的浏览器标签标题，未显式设置时使用导航标签 */
export function navTitle(item: NavItem): string {
  return item.title ?? item.label;
}

export function isActivePath(pathname: string, href: string): boolean {
  if (href === "/files") return pathname === "/files";
  if (href === "/prompts") return pathname === "/prompts" || pathname === "/prompts/";
  if (href === "/settings") return pathname === "/settings" || pathname === "/settings/";
  if (href === "/files/point-clouds" && pathname === "/point-clouds") return true;
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** 管理员账号：可访问全部页面 */
export function isAdmin(username: string | null | undefined): boolean {
  return username === "lihan";
}

/** 账号登录后的默认页面 */
export function homeFor(username: string | null | undefined, role?: AccountRole | null): string {
  if (isAdmin(username)) return ADMIN_HOME;
  return role === "terminal" ? TERMINAL_HOME : REGULAR_HOME;
}

/** 普通用户只能使用聊天大厅、聊天室、ASR、OCR 和工位待办页面；终端账号按授权显示额外页面。 */
export function canVisitPage(username: string | null | undefined, pathname: string, role?: AccountRole | null, permissions: string[] = []): boolean {
  if (isAdmin(username)) return true;
  if (role === "terminal") {
    const path = pathname.replace(/\/$/, "");
    if (path === "/files/documents") return permissions.includes("home_files");
    if (path === "/settings/html-relay") return permissions.includes("html_relay");
  }
  const pages = role === "terminal" ? TERMINAL_PAGES : [REGULAR_HOME, "/chat", "/llama/asr", "/llama/ocr", "/todo"];
  return pages.some(path => pathname === path || pathname === `${path}/`);
}
