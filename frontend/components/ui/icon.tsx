import type { ReactNode, SVGProps } from "react";

export type IconName = "phone" | "keyboard" | "overview" | "models" | "processes" | "gpu" | "downloads" | "asr" | "settings" | "connections" | "tasks" | "prompts" | "promptLobby" | "files" | "documents" | "pointcloud" | "panelCollapse" | "panelExpand" | "chat" | "lobby" | "users" | "smile" | "attach" | "download" | "file" | "terminal" | "browser" | "desktop" | "code" | "plus" | "close" | "chevronDown" | "grip" | "layout" | "maximize" | "restore" | "menu" | "folder" | "star" | "check" | "video";

const paths: Record<IconName, ReactNode> = {
  phone: <><rect x="6.5" y="2.5" width="11" height="19" rx="2.5" /><path d="M10.5 18.5h3" /></>,
  keyboard: <><rect x="2.5" y="6" width="19" height="12" rx="2" /><path d="M6 9.5h.01M9 9.5h.01M12 9.5h.01M15 9.5h.01M18 9.5h.01M6 12.25h.01M18 12.25h.01M8.5 15h7" /></>,
  overview: <><path d="M3 11.5 12 4l9 7.5v8.25a.75.75 0 0 1-.75.75H15v-5.25H9v5.25H3.75a.75.75 0 0 1-.75-.75Z" /></>,
  models: <><rect x="4" y="4" width="16" height="16" rx="2" /><path d="M8 8h8M8 12h8M8 16h4" /></>,
  processes: <><path d="M5 4v16M5 12h6M11 12l3-3M11 12l3 3M15 7h4v12h-4" /></>,
  gpu: <><rect x="6" y="6" width="12" height="12" rx="2" /><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4M9 9h6v6H9z" /></>,
  downloads: <><path d="M12 3v12M7.5 10.5 12 15l4.5-4.5M4 20h16" /></>,
  asr: <><rect x="9" y="3" width="6" height="12" rx="3" /><path d="M6 11a6 6 0 0 0 12 0M12 17v4M8 21h8" /></>,
  settings: <><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-2.12 2.12-.06-.06a1.7 1.7 0 0 0-1.88-.34 1.7 1.7 0 0 0-1.03 1.56V20.3h-3v-.08A1.7 1.7 0 0 0 10.68 18.66a1.7 1.7 0 0 0-1.88.34l-.06.06-2.12-2.12.06-.06A1.7 1.7 0 0 0 7.02 15a1.7 1.7 0 0 0-1.56-1.03h-.08v-3h.08A1.7 1.7 0 0 0 7.02 9.94 1.7 1.7 0 0 0 6.68 8.06L6.62 8 8.74 5.88l.06.06a1.7 1.7 0 0 0 1.88.34 1.7 1.7 0 0 0 1.03-1.56v-.08h3v.08a1.7 1.7 0 0 0 1.03 1.56 1.7 1.7 0 0 0 1.88-.34l.06-.06L19.8 8l-.06.06a1.7 1.7 0 0 0-.34 1.88 1.7 1.7 0 0 0 1.56 1.03h.08v3h-.08A1.7 1.7 0 0 0 19.4 15Z" /></>,
  connections: <><path d="M9.5 14.5 7 17a3 3 0 0 1-4.24-4.24l3-3A3 3 0 0 1 10 9.5M14.5 9.5 17 7a3 3 0 0 1 4.24 4.24l-3 3A3 3 0 0 1 14 14.5M8.5 15.5l7-7" /></>,
  tasks: <><rect x="4" y="4" width="16" height="16" rx="2" /><path d="M8 9h8M8 13h5M8 17h8" /></>,
  prompts: <><path d="M5 4.5h14v12H9l-4 3v-15Z" /><path d="M8 8h8M8 12h5" /></>,
  promptLobby: <><rect x="3.5" y="4.5" width="7" height="7" rx="1.5" /><rect x="13.5" y="4.5" width="7" height="7" rx="1.5" /><rect x="3.5" y="14.5" width="7" height="5" rx="1.5" /><rect x="13.5" y="14.5" width="7" height="5" rx="1.5" /></>,
  files: <><path d="M4 6.5A1.5 1.5 0 0 1 5.5 5h3.2l1.8 2h8A1.5 1.5 0 0 1 20 8.5v9A1.5 1.5 0 0 1 18.5 19h-13A1.5 1.5 0 0 1 4 17.5v-11Z" /><path d="M8 12h8M8 16h5" /></>,
  documents: <><path d="M6 3.5h8l4 4v13H6a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2Z" /><path d="M14 3.5v4h4M8 12h8M8 16h6" /></>,
  pointcloud: <><circle cx="6" cy="8" r="1.5" /><circle cx="12" cy="5" r="1.5" /><circle cx="18" cy="9" r="1.5" /><circle cx="9" cy="16" r="1.5" /><circle cx="16" cy="18" r="1.5" /><path d="m7.25 8.75 3.5-2.5m2.5.25 3.5 1.75m-8.5 6.5 1.5-5m2.5 7 3.5-6" /></>,
  panelCollapse: <><rect x="3" y="4.5" width="18" height="15" rx="2.5" /><path d="M9.5 4.5v15" /><path d="m16.5 9.5-2.75 2.5 2.75 2.5" /></>,
  chat: <><path d="M3.5 4.5h12v9H8l-4.5 3.5v-12.5Z" /><path d="M15.5 8.5h5v11l-3-2.5H9.5v-3.5" /></>,
  lobby: <><rect x="3.5" y="4.5" width="17" height="15" rx="2" /><path d="M3.5 12h17M9.2 4.5v15M14.8 4.5v15" /></>,
  users: <><circle cx="9" cy="8" r="3.25" /><path d="M3 19.5c0-3.3 2.7-5.5 6-5.5s6 2.2 6 5.5" /><path d="M15.5 4.9a3.25 3.25 0 0 1 0 6.2M17.5 14.3c2 .7 3.5 2.6 3.5 5.2" /></>,
  smile: <><circle cx="12" cy="12" r="9" /><path d="M8.5 14.5a4.5 4.5 0 0 0 7 0" /><path d="M9 9.5v.5M15 9.5v.5" /></>,
  attach: <><path d="m20 11.5-7.8 7.8a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8" /></>,
  download: <><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5M5 19.5h14" /></>,
  file: <><path d="M6.5 3.5h7l4 4v13h-11a1 1 0 0 1-1-1v-15a1 1 0 0 1 1-1Z" /><path d="M13.5 3.5v4h4" /></>,
  terminal: <><rect x="3" y="4.5" width="18" height="15" rx="2" /><path d="m7 9.5 3 2.5-3 2.5M12.5 15h4.5" /></>,
  browser: <><rect x="3" y="4.5" width="18" height="15" rx="2" /><path d="M3 9h18M6.5 6.75h.01M9.25 6.75h.01" /></>,
  desktop: <><rect x="3" y="4" width="18" height="12.5" rx="2" /><path d="M8.5 20h7M12 16.5V20" /></>,
  code: <><path d="m8.5 8-4 4 4 4M15.5 8l4 4-4 4M13.5 5.5l-3 13" /></>,
  plus: <><path d="M12 5v14M5 12h14" /></>,
  chevronDown: <><path d="m6 9 6 6 6-6" /></>,
  grip: <><path d="M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01" /></>,
  close: <><path d="m6.5 6.5 11 11M17.5 6.5l-11 11" /></>,
  layout: <><rect x="3.5" y="4.5" width="17" height="15" rx="2" /><path d="M12 4.5v15M3.5 12h17" /></>,
  maximize: <><path d="M4.5 9.5v-5h5M19.5 9.5v-5h-5M4.5 14.5v5h5M19.5 14.5v5h-5" /></>,
  restore: <><path d="M9.5 4.5v5h-5M14.5 4.5v5h5M9.5 19.5v-5h-5M14.5 19.5v-5h5" /></>,
  menu: <><path d="M4 7h16M4 12h16M4 17h16" /></>,
  folder: <><path d="M4 6.5A1.5 1.5 0 0 1 5.5 5h3.2l1.8 2h8A1.5 1.5 0 0 1 20 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 17.5v-11Z" /></>,
  star: <><path d="m12 4 2.47 5.01 5.53.8-4 3.9.94 5.5L12 16.6l-4.94 2.6.94-5.5-4-3.9 5.53-.8Z" /></>,
  check: <><path d="m5 12.5 4.5 4.5L19 7.5" /></>,
  video: <><rect x="3" y="5.5" width="13.5" height="13" rx="2" /><path d="m16.5 10 4.5-2.75v9.5L16.5 14" /></>,
  panelExpand: <><rect x="3" y="4.5" width="18" height="15" rx="2.5" /><path d="M9.5 4.5v15" /><path d="m14 9.5 2.75 2.5L14 14.5" /></>,
};

export function Icon({ name, title, ...props }: SVGProps<SVGSVGElement> & { name: IconName; title?: string }) {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden={title ? undefined : true} role={title ? "img" : undefined} {...props}>{title ? <title>{title}</title> : null}{paths[name]}</svg>;
}
