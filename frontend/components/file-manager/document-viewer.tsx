"use client";

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { errorMessage, formatBytes, formatDate } from "../../lib/format";
import { copyToClipboard } from "../../lib/clipboard";
import type {
  FileConnection,
  FileManagerDirectoryResponse,
  FileManagerEntry,
  MarkdownDocument,
} from "../../lib/types";
import { Button, EmptyState, ErrorState, LoadingState } from "../ui/primitives";
import { FileConnectionBar } from "./file-connection-bar";
import { useShell } from "../layout/shell-context";
import { GaussianSplatPreview, SPLAT_EXTENSIONS } from "./gaussian-splat-preview";
import katex from "katex";
import "katex/dist/katex.min.css";

type MarkdownLinkHandler = (path: string) => void;

const DEFAULT_DOCUMENT_FOLDER = "/home/lihan/reproduce/RadioGS-stage1";
// 默认文档位置：远程连接「38-ushas」下的 Lumimotion-stage2-perlight/LIHAN 目录
const DEFAULT_DOCUMENT_CONNECTION_ID = "conn_04fcedd5d11f";
const DEFAULT_REMOTE_DOCUMENT_FOLDER = "Lumimotion-stage2-perlight/LIHAN";
// 默认位置只在首次迁移时应用一次，之后用户手动切换的位置照常保存
const DEFAULT_LOCATION_VERSION_KEY = "hannishub_document_default_location_version";
const DEFAULT_LOCATION_VERSION = "remote-lumimotion-v1";
const DOCUMENT_LOCATION_KEY = "hannishub_document_viewer_location";
const REMOTE_LOCATION_KEY = "hannishub_document_viewer_remote_locations";
const ACTIVE_CONN_KEY = "hannishub_doc_active_connection";
const INDEX_WIDTH_KEY = "hannishub_document_index_width";
const INDEX_COLLAPSED_KEY = "hannishub_document_index_collapsed";
// 多文档标签：仅文档查看页启用，保存在本机浏览器，不影响其他设备
const DOCUMENT_TABS_KEY = "hannishub_document_tabs";
const MAX_DOCUMENT_TABS = 20;
const IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "jfif", "gif", "webp", "avif", "apng", "bmp", "ico", "svg", "tif", "tiff", "heic", "heif", "jxl"]);
const MARKDOWN_EXTENSIONS = new Set(["md", "markdown", "mdown", "mkdn"]);

/** 已打开的文档标签：连接、开放目录与相对路径唯一确定一个文档 */
interface DocumentTab {
  connectionId: string;
  rootIndex: number;
  folder: string;
  path: string;
}

function documentTabKey(tab: Pick<DocumentTab, "connectionId" | "rootIndex" | "path">): string {
  return JSON.stringify([tab.connectionId, tab.rootIndex, tab.path]);
}

function documentTabName(path: string): string {
  return path.split("/").filter(Boolean).pop() || path;
}

function parentFolder(path: string): string {
  return path.split("/").slice(0, -1).join("/");
}

function readDocumentTabs(): DocumentTab[] {
  try {
    const raw = JSON.parse(window.localStorage.getItem(DOCUMENT_TABS_KEY) || "[]");
    if (!Array.isArray(raw)) return [];
    return raw.filter((item): item is DocumentTab => typeof item?.connectionId === "string" && typeof item?.rootIndex === "number" && typeof item?.path === "string" && typeof item?.folder === "string").slice(0, MAX_DOCUMENT_TABS);
  } catch {
    return [];
  }
}

interface SavedDocumentLocation {
  root: string;
  folder: string;
  document: string;
}

/** 读取并校验文档页上次浏览位置；顶层目录按展开后的真实路径匹配。 */
function readSavedDocumentLocation(storage: Pick<Storage, "getItem">, resolvedRoots: string[]): SavedDocumentLocation | null {
  try {
    const saved = JSON.parse(storage.getItem(DOCUMENT_LOCATION_KEY) || "null") as Partial<SavedDocumentLocation> | null;
    if (!saved || typeof saved.root !== "string" || typeof saved.folder !== "string" || typeof saved.document !== "string") return null;
    const rootIndex = resolvedRoots.indexOf(saved.root);
    if (rootIndex < 0) return null;
    const folderParts = saved.folder ? saved.folder.split("/") : [];
    const documentParts = saved.document ? saved.document.split("/") : [];
    if (folderParts.some(part => !part || part === "." || part === "..") || documentParts.some(part => !part || part === "." || part === "..")) return null;
    if (saved.document && saved.document.split("/").slice(0, -1).join("/") !== saved.folder) return null;
    return { root: resolvedRoots[rootIndex], folder: saved.folder, document: saved.document };
  } catch {
    return null;
  }
}

interface RemoteDocumentLocation { folder: string; document: string }

function readRemoteLocations(): Record<string, RemoteDocumentLocation> {
  try {
    const value = JSON.parse(window.localStorage.getItem(REMOTE_LOCATION_KEY) || "{}");
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  } catch {
    return {};
  }
}

function readRemoteLocation(connectionId: string): RemoteDocumentLocation {
  const value = readRemoteLocations()[connectionId];
  if (!value || typeof value.folder !== "string" || typeof value.document !== "string" ||
      (value.document && (value.document.split("/").slice(0, -1).join("/") || (value.document.startsWith("/") ? "/" : "")) !== value.folder)) {
    return { folder: "", document: "" };
  }
  return value;
}

function fileKind(path: string): "markdown" | "image" | "pdf" | "html" | "splat" | "other" {
  const name = path.split("/").pop() || "";
  const extension = name.includes(".") ? name.split(".").pop()?.toLowerCase() || "" : "";
  if (MARKDOWN_EXTENSIONS.has(extension)) return "markdown";
  if (IMAGE_EXTENSIONS.has(extension)) return "image";
  if (extension === "pdf") return "pdf";
  if (extension === "html" || extension === "htm") return "html";
  if (SPLAT_EXTENSIONS.has(extension)) return "splat";
  return "other";
}

/** 主目录内使用 ~，其他位置保留绝对路径。 */
function displayHomePath(path: string, home: string): string {
  if (!home) return path;
  const normalizedHome = home.replace(/\/+$/, "") || "/";
  if (path === normalizedHome) return "~";
  if (normalizedHome !== "/" && path.startsWith(`${normalizedHome}/`)) return `~${path.slice(normalizedHome.length)}`;
  if (normalizedHome === "/" && path.startsWith("/")) return `~${path}`;
  return path;
}

function isMarkdownFile(entry: FileManagerEntry): boolean {
  return entry.type === "file" && MARKDOWN_EXTENSIONS.has(entry.extension);
}

function datePrefixValue(name: string): number | null {
  const match = name.match(/^(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})/);
  if (!match) return null;
  const value = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return Number.isNaN(value) ? null : value;
}

function compareDocumentEntries(left: FileManagerEntry, right: FileManagerEntry): number {
  if (left.type !== right.type) return left.type === "directory" ? -1 : 1;
  const leftDate = datePrefixValue(left.name);
  const rightDate = datePrefixValue(right.name);
  if (leftDate !== null && rightDate !== null && leftDate !== rightDate) return rightDate - leftDate;
  if (leftDate !== null && rightDate === null) return -1;
  if (rightDate !== null && leftDate === null) return 1;
  if (left.modified !== right.modified) return right.modified - left.modified;
  return left.name.localeCompare(right.name, "zh-CN", { numeric: true });
}

/**
 * 文件接口前缀：管理员走文件管理接口；终端账号走只限其家目录的只读接口 /api/my-files。
 * 同一页面内账号固定不变，由 DocumentViewer 渲染时设定，Markdown 渲染等模块函数共用。
 */
const MY_FILES_API = "/api/my-files";
const fileApiState: { base: string } = { base: API_PATHS.fileManager };
function fileApi(): string {
  return fileApiState.base;
}

function resourceUrl(rootIndex: number, path: string, connectionId?: string): string {
  if (connectionId && connectionId !== "local") {
    return `${fileApi()}/remote/${encodeURIComponent(connectionId)}/resource?${new URLSearchParams({ path })}`;
  }
  return `${fileApi()}/resource?${new URLSearchParams({ root: String(rootIndex), path })}`;
}

function normalizeLocalReference(reference: string, sourcePath: string): string | null {
  const value = reference.trim().replace(/^<|>$/g, "").split(/[?#]/, 1)[0];
  if (!value || value.startsWith("/") || value.startsWith("#") || /^[a-z][a-z\d+.-]*:/i.test(value)) return null;
  const parts = sourcePath.split("/").slice(0, -1);
  for (const part of value.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (!parts.length) return null;
      parts.pop();
      continue;
    }
    parts.push(part);
  }
  return parts.join("/");
}

/** 仅将 KaTeX 生成的可信标记交给浏览器；错误公式保留原文，不影响其余文档。 */
function MarkdownMath({ source, display = false, inline = false }: { source: string; display?: boolean; inline?: boolean }) {
  const rendered = useMemo(() => {
    try {
      return { html: katex.renderToString(source, { displayMode: display, trust: false, strict: "ignore", maxSize: 20 }), error: "" };
    } catch {
      return { html: "", error: "公式无法解析，显示 LaTeX 原文" };
    }
  }, [source, display]);
  const Tag = display && !inline ? "div" : "span";
  return rendered.error
    ? <Tag className={`markdown-math${display ? " is-display" : ""} markdown-math-error`} title={rendered.error}>{source}</Tag>
    : <Tag className={`markdown-math${display ? " is-display" : ""}`} dangerouslySetInnerHTML={{ __html: rendered.html }} />;
}

/** 图片标签只提取白名单属性，再由 React 创建元素，不执行文档中的 HTML。 */
function parseHtmlImage(token: string): { src: string; alt: string; title?: string; style: CSSProperties } | null {
  if (!/^<img\b/i.test(token)) return null;
  const attributes: Record<string, string> = Object.create(null);
  const pattern = /([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
  for (const match of token.slice(4, -1).matchAll(pattern)) {
    const name = match[1].toLowerCase();
    if (!["src", "alt", "title", "width", "height"].includes(name) || name in attributes) continue;
    attributes[name] = (match[2] ?? match[3] ?? match[4] ?? "").replace(/&(?:amp|quot|apos|lt|gt|#\d+|#x[\da-f]+);/gi, entity => {
      const names: Record<string, string> = { amp: "&", quot: '"', apos: "'", lt: "<", gt: ">" };
      const value = entity.slice(1, -1).toLowerCase();
      if (value in names) return names[value];
      const codePoint = value.startsWith("#x") ? parseInt(value.slice(2), 16) : Number(value.slice(1));
      return codePoint > 0 && codePoint <= 0x10ffff ? String.fromCodePoint(codePoint) : "�";
    });
  }
  const style: CSSProperties = {};
  for (const dimension of ["width", "height"] as const) {
    const value = attributes[dimension];
    if (value && /^\d+(?:\.\d+)?(?:px|%)?$/.test(value)) style[dimension] = /(?:px|%)$/.test(value) ? value : `${value}px`;
  }
  return { src: attributes.src || "", alt: attributes.alt || "", title: attributes.title, style };
}

// 公式和图片标签先于强调符号匹配，避免公式下标与图片路径被拆开；代码仍作为完整 token 保留。
const INLINE_TOKEN_PATTERN = /(<img\b(?:[^"'<>]|"[^"]*"|'[^']*')*>|!?\[[^\]]*\]\((?:<[^>]+>|[^)\s]+)(?:\s+["'][^"']*["'])?\)|`+[^`]+`+|\\[$\\]|\$\$(?:\\[\s\S]|[^$\\])+?\$\$|\\\[(?:\\(?!\])[^]|[^\\])+?\\\]|\\\((?:\\(?!\))[^]|[^\\])+?\\\)|\$(?!\s|\$)(?:\\[^]|[^$\\\n])*?[^\s\\$]\$(?!\d)|\*\*[^*]+\*\*|__[^_]+__|\*[^*]+\*|_[^_]+_)/gi;

function inlineMarkdown(
  value: string,
  rootIndex: number,
  sourcePath: string,
  onOpenMarkdown: MarkdownLinkHandler,
  keyPrefix: string,
  connectionId?: string,
): ReactNode[] {
  const tokenPattern = new RegExp(INLINE_TOKEN_PATTERN);
  const result: ReactNode[] = [];
  const appendText = (text: string) => text.split("\n").forEach((part, index) => {
    if (index) result.push(<br key={`${keyPrefix}-br-${result.length}`} />);
    result.push(part);
  });
  let cursor = 0;
  let match: RegExpExecArray | null;
  let tokenIndex = 0;
  while ((match = tokenPattern.exec(value))) {
    if (match.index > cursor) appendText(value.slice(cursor, match.index));
    const token = match[0];
    const key = `${keyPrefix}-${tokenIndex++}`;
    const image = token.match(/^!\[([^\]]*)\]\((<[^>]+>|[^)\s]+)(?:\s+["'][^"']*["'])?\)$/);
    const htmlImage = parseHtmlImage(token);
    const link = token.match(/^\[([^\]]*)\]\((<[^>]+>|[^)\s]+)(?:\s+["'][^"']*["'])?\)$/);
    if (image || htmlImage) {
      const reference = htmlImage?.src ?? image![2];
      const alt = htmlImage?.alt ?? image![1];
      const imagePath = normalizeLocalReference(reference, sourcePath);
      result.push(
        imagePath ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            className={`markdown-image${htmlImage ? " is-inline" : ""}`}
            key={key}
            src={resourceUrl(rootIndex, imagePath, connectionId)}
            alt={alt}
            title={htmlImage?.title}
            style={htmlImage?.style}
            loading="lazy"
          />
        ) : (
          <span className="markdown-missing-image" key={key}>
            图片：{alt || reference}
          </span>
        )
      );
    } else if (link) {
      const localPath = normalizeLocalReference(link[2], sourcePath);
      if (localPath?.match(/\.(md|markdown|mdown|mkdn)$/i)) {
        result.push(
          <button className="markdown-link-button" type="button" key={key} onClick={() => onOpenMarkdown(localPath)}>
            {link[1]}
          </button>
        );
      } else if (localPath) {
        result.push(
          <a className="markdown-link" key={key} href={resourceUrl(rootIndex, localPath, connectionId)} target="_blank" rel="noreferrer">
            {link[1]}
          </a>
        );
      } else {
        const href = link[2].replace(/^<|>$/g, "");
        result.push(
          <a
            className="markdown-link"
            key={key}
            href={href}
            target={href.startsWith("#") ? undefined : "_blank"}
            rel={href.startsWith("#") ? undefined : "noreferrer"}
          >
            {link[1]}
          </a>
        );
      }
    } else if (token.startsWith("`")) {
      result.push(<code key={key}>{token.replace(/^`+|`+$/g, "")}</code>);
    } else if (token === "\\$" || token === "\\\\") {
      result.push(token.slice(1));
    } else if (token.startsWith("$") || token.startsWith("\\(") || token.startsWith("\\[")) {
      const display = token.startsWith("$$") || token.startsWith("\\[");
      const delimiterLength = token.startsWith("$") && !display ? 1 : 2;
      // 行内出现的展示公式使用 span，保持段落 HTML 有效。
      result.push(<MarkdownMath key={key} source={token.slice(delimiterLength, -delimiterLength)} display={display} inline />);
    } else if (token.startsWith("**") || token.startsWith("__")) {
      result.push(<strong key={key}>{inlineMarkdown(token.slice(2, -2), rootIndex, sourcePath, onOpenMarkdown, `${key}-strong`, connectionId)}</strong>);
    } else {
      result.push(<em key={key}>{inlineMarkdown(token.slice(1, -1), rootIndex, sourcePath, onOpenMarkdown, `${key}-em`, connectionId)}</em>);
    }
    cursor = match.index + token.length;
  }
  if (cursor < value.length) appendText(value.slice(cursor));
  return result;
}

function splitTableRow(line: string): string[] {
  const tokens: string[] = [];
  const protectedLine = line.trim().replace(/^\||\|$/g, "").replace(INLINE_TOKEN_PATTERN, token => `\u0000${tokens.push(token) - 1}\u0000`);
  return protectedLine.split("|").map(cell => cell.replace(/\u0000(\d+)\u0000/g, (_, index) => tokens[Number(index)]).trim());
}

function isTableDivider(line: string): boolean {
  return /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line);
}

function isBlockStart(line: string): boolean {
  return /^\s*(\$\$|\\\[|#{1,6}\s+|```|~~~|>\s?|[-*+]\s+|\d+\.\s+|([-*_])(?:\s*\2){2,}\s*$)/.test(line);
}

function MarkdownContent({
  content,
  rootIndex,
  sourcePath,
  onOpenMarkdown,
  connectionId,
}: {
  content: string;
  rootIndex: number;
  sourcePath: string;
  onOpenMarkdown: MarkdownLinkHandler;
  connectionId?: string;
}) {
  const lines = content.replace(/\r\n?/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let index = 0;
  let blockIndex = 0;

  if (lines[0]?.trim() === "---") {
    const ending = lines.slice(1).findIndex(line => line.trim() === "---");
    if (ending >= 0) index = ending + 2;
  }
  const inline = (text: string, key: string) => inlineMarkdown(text, rootIndex, sourcePath, onOpenMarkdown, key, connectionId);

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }
    const key = `block-${blockIndex++}`;
    const mathOpening = line.match(/^\s*(\$\$|\\\[)/);
    if (mathOpening) {
      const closing = mathOpening[1] === "$$" ? "$$" : "\\]";
      const mathLines = [line.slice(mathOpening[0].length)];
      let end = index;
      // 只接受第一个结束标记后没有正文的公式块，未闭合时继续按普通文本显示。
      const closingPattern = closing === "$$" ? /(?<!\\)\$\$/ : /\\\]/;
      while (!closingPattern.test(mathLines[mathLines.length - 1]) && end + 1 < lines.length) mathLines.push(lines[++end]);
      const lastLine = mathLines[mathLines.length - 1];
      const closingIndex = lastLine.search(closingPattern);
      if (closingIndex >= 0 && !lastLine.slice(closingIndex + closing.length).trim()) {
        mathLines[mathLines.length - 1] = lastLine.slice(0, closingIndex);
        const source = mathLines.join("\n").trim();
        blocks.push(<MarkdownMath key={key} source={source} display />);
        index = end + 1;
        continue;
      }
    }
    const fence = line.match(/^\s*(```+|~~~+)\s*([^\s]*)/);
    if (fence) {
      const marker = fence[1];
      const language = fence[2];
      const codeLines: string[] = [];
      index += 1;
      while (index < lines.length && !new RegExp(`^\\s*${marker[0]}{${marker.length},}\\s*$`).test(lines[index])) codeLines.push(lines[index++]);
      if (index < lines.length) index += 1;
      blocks.push(<pre className="markdown-code" key={key}><code data-language={language || undefined}>{codeLines.join("\n")}</code></pre>);
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (heading) {
      const level = heading[1].length;
      const Tag = `h${level}` as "h1" | "h2" | "h3" | "h4" | "h5" | "h6";
      blocks.push(<Tag key={key}>{inline(heading[2], key)}</Tag>);
      index += 1;
      continue;
    }
    if (/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      blocks.push(<hr key={key} />);
      index += 1;
      continue;
    }
    if (line.startsWith(">")) {
      const quote: string[] = [];
      while (index < lines.length && lines[index].startsWith(">")) quote.push(lines[index++].replace(/^>\s?/, ""));
      blocks.push(<blockquote key={key}><MarkdownContent content={quote.join("\n")} rootIndex={rootIndex} sourcePath={sourcePath} onOpenMarkdown={onOpenMarkdown} connectionId={connectionId} /></blockquote>);
      continue;
    }
    if (line.includes("|") && isTableDivider(lines[index + 1] || "")) {
      const headers = splitTableRow(line);
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && lines[index].includes("|") && lines[index].trim()) rows.push(splitTableRow(lines[index++]));
      blocks.push(<div className="markdown-table-wrap" key={key}><table><thead><tr>{headers.map((cell, cellIndex) => <th key={`${key}-head-${cellIndex}`}>{inline(cell, `${key}-head-${cellIndex}`)}</th>)}</tr></thead><tbody>{rows.map((row, rowIndex) => <tr key={`${key}-row-${rowIndex}`}>{headers.map((_, cellIndex) => <td key={`${key}-cell-${rowIndex}-${cellIndex}`}>{inline(row[cellIndex] || "", `${key}-cell-${rowIndex}-${cellIndex}`)}</td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    const unordered = line.match(/^\s*[-*+]\s+(.+)$/);
    const ordered = line.match(/^\s*\d+\.\s+(.+)$/);
    if (unordered || ordered) {
      const items: string[] = [];
      const pattern = ordered ? /^\s*\d+\.\s+(.+)$/ : /^\s*[-*+]\s+(.+)$/;
      while (index < lines.length) {
        const item = lines[index].match(pattern);
        if (!item) break;
        items.push(item[1]);
        index += 1;
      }
      const List = ordered ? "ol" : "ul";
      blocks.push(<List key={key}>{items.map((item, itemIndex) => <li key={`${key}-${itemIndex}`}>{inline(item, `${key}-${itemIndex}`)}</li>)}</List>);
      continue;
    }
    const paragraph: string[] = [line];
    index += 1;
    while (index < lines.length && lines[index].trim() && !isBlockStart(lines[index]) && !(lines[index].includes("|") && isTableDivider(lines[index + 1] || ""))) paragraph.push(lines[index++]);
    blocks.push(<p key={key}>{inline(paragraph.join("\n"), key)}</p>);
  }
  return <article className="markdown-content">{blocks}</article>;
}

function ImageLightbox({ src, name, onClose }: { src: string; name: string; onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const zoomRef = useRef(1);
  const zoomAnchorRef = useRef<{ x: number; y: number; relativeX: number; relativeY: number } | null>(null);
  const dragRef = useRef<{ pointerId: number; x: number; y: number; scrollLeft: number; scrollTop: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [fitWidth, setFitWidth] = useState(0);

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => { dialog?.close(); };
  }, []);

  const applyZoom = useCallback((value: number, anchor?: { x: number; y: number }) => {
    const viewport = viewportRef.current;
    const image = viewport?.querySelector("img");
    const rect = image?.getBoundingClientRect();
    const point = anchor && rect && rect.width && rect.height
      ? { x: (anchor.x - rect.left) / rect.width, y: (anchor.y - rect.top) / rect.height }
      : null;
    const next = Math.min(8, Math.max(0.25, Math.round(value * 100) / 100));
    if (next === zoomRef.current) return;
    zoomAnchorRef.current = point && anchor ? { x: anchor.x, y: anchor.y, relativeX: point.x, relativeY: point.y } : null;
    zoomRef.current = next;
    setZoom(next);
  }, []);

  useLayoutEffect(() => {
    const anchor = zoomAnchorRef.current;
    const viewport = viewportRef.current;
    const image = viewport?.querySelector("img");
    if (anchor && viewport && image) {
      const resized = image.getBoundingClientRect();
      viewport.scrollLeft += resized.left + anchor.relativeX * resized.width - anchor.x;
      viewport.scrollTop += resized.top + anchor.relativeY * resized.height - anchor.y;
    }
    zoomAnchorRef.current = null;
  }, [zoom]);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    function handleWheel(event: WheelEvent) {
      if (!event.deltaY) return;
      event.preventDefault();
      applyZoom(zoomRef.current * (event.deltaY < 0 ? 1.1 : 1 / 1.1), { x: event.clientX, y: event.clientY });
    }
    viewport.addEventListener("wheel", handleWheel, { passive: false });
    return () => viewport.removeEventListener("wheel", handleWheel);
  }, [applyZoom]);

  function changeZoom(delta: number) {
    applyZoom(zoomRef.current + delta);
  }

  return (
    <dialog ref={dialogRef} className="document-image-lightbox" aria-label={`${name} 图片查看`} onClose={onClose}>
      <div className="document-image-lightbox-bar">
        <strong title={name}>{name}</strong>
        <div className="document-image-lightbox-actions">
          <Button variant="secondary" size="sm" type="button" onClick={() => changeZoom(-0.25)} aria-label="缩小图片">−</Button>
          <Button variant="secondary" size="sm" type="button" onClick={() => applyZoom(1)} aria-label="重置图片缩放">{Math.round(zoom * 100)}%</Button>
          <Button variant="secondary" size="sm" type="button" onClick={() => changeZoom(0.25)} aria-label="放大图片">＋</Button>
          <Button variant="secondary" size="sm" type="button" onClick={onClose}>关闭</Button>
        </div>
      </div>
      <div ref={viewportRef} className={`document-image-lightbox-viewport${dragging ? " is-dragging" : ""}`}
        onPointerDown={event => {
          if (event.pointerType !== "mouse" || event.button !== 0) return;
          const viewport = event.currentTarget;
          dragRef.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, scrollLeft: viewport.scrollLeft, scrollTop: viewport.scrollTop };
          viewport.setPointerCapture(event.pointerId);
          setDragging(true);
          event.preventDefault();
        }}
        onPointerMove={event => {
          const drag = dragRef.current;
          if (!drag || drag.pointerId !== event.pointerId) return;
          event.currentTarget.scrollLeft = drag.scrollLeft - (event.clientX - drag.x);
          event.currentTarget.scrollTop = drag.scrollTop - (event.clientY - drag.y);
        }}
        onPointerUp={event => { if (dragRef.current?.pointerId === event.pointerId) { dragRef.current = null; setDragging(false); } }}
        onPointerCancel={() => { dragRef.current = null; setDragging(false); }}
        onLostPointerCapture={() => { dragRef.current = null; setDragging(false); }}>

        {/* 使用图片元素隔离 SVG，缩放后允许滚动查看细节。 */}
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={src} alt={name} draggable={false} style={fitWidth ? { width: `${fitWidth * zoom}px` } : undefined} onLoad={event => {
          const image = event.currentTarget;
          const viewport = image.parentElement;
          if (!viewport || !image.naturalWidth || !image.naturalHeight) return;
          const scale = Math.min(1, (viewport.clientWidth - 32) / image.naturalWidth, (viewport.clientHeight - 32) / image.naturalHeight);
          setFitWidth(Math.max(1, image.naturalWidth * scale));
        }} />
      </div>
    </dialog>
  );
}

export function DocumentViewer({ onTitleChange, multiTab = false }: { onTitleChange?: (title: string) => void; multiTab?: boolean } = {}) {
  // 终端账号：仅本机家目录、只读，不显示服务器连接栏，HTML 以静态沙箱方式预览
  const limited = useShell()?.role === "terminal";
  // 布局 effect 先于下方各读取 effect 执行，保证首次请求即使用正确的接口前缀
  useLayoutEffect(() => {
    fileApiState.base = limited ? MY_FILES_API : API_PATHS.fileManager;
  }, [limited]);
  // 连接与常用目录
  const [connections, setConnections] = useState<FileConnection[]>([
    { id: "local", name: "本机", type: "local" },
  ]);
  const [activeConnectionId, setActiveConnectionId] = useState<string>("local");
  const [commonDirectories, setCommonDirectories] = useState<string[]>([]);

  const [roots, setRoots] = useState<string[]>([]);
  const [resolvedRoots, setResolvedRoots] = useState<string[]>([]);
  const [rootIndex, setRootIndex] = useState(0);
  const [folder, setFolder] = useState("");
  const [directory, setDirectory] = useState<FileManagerDirectoryResponse | null>(null);
  const [selectedPath, setSelectedPath] = useState("");
  const [markdownDocument, setMarkdownDocument] = useState<MarkdownDocument | null>(null);
  const [homeDir, setHomeDir] = useState("");
  const [loadingFiles, setLoadingFiles] = useState(true);
  const [loadingDocument, setLoadingDocument] = useState(false);
  const [initialized, setInitialized] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (copyTimer.current) clearTimeout(copyTimer.current); }, []);
  const [error, setError] = useState("");
  const [previewError, setPreviewError] = useState(false);
  const [imageExpanded, setImageExpanded] = useState(false);
  const [pdfExpanded, setPdfExpanded] = useState(false);
  const [htmlPreview, setHtmlPreview] = useState<{ key: string; url: string; error: string } | null>(null);
  const htmlFrameRef = useRef<HTMLIFrameElement>(null);
  const [indexWidth, setIndexWidth] = useState(300);
  const [indexCollapsed, setIndexCollapsed] = useState(false);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const [documentTabs, setDocumentTabs] = useState<DocumentTab[]>([]);
  const [documentTabsReady, setDocumentTabsReady] = useState(false);


  const restoredDirectoryRef = useRef<FileManagerDirectoryResponse | null>(null);

  useEffect(() => {
    if (!multiTab) return;
    setDocumentTabs(readDocumentTabs());
    setDocumentTabsReady(true);
  }, [multiTab]);

  useEffect(() => {
    if (!multiTab || !documentTabsReady) return;
    try {
      window.localStorage.setItem(DOCUMENT_TABS_KEY, JSON.stringify(documentTabs));
    } catch {
      // 存储不可用时仅失去标签记忆
    }
  }, [documentTabs, documentTabsReady, multiTab]);

  const isRemote = activeConnectionId !== "local";
  const activeConnection = connections.find(c => c.id === activeConnectionId);
  const selectedEntry = directory?.entries.find(entry => entry.type !== "directory" && entry.path === selectedPath);
  const selectedKind = fileKind(selectedPath);
  const activeDocTitle = selectedEntry?.name || (markdownDocument && markdownDocument.path === selectedPath ? markdownDocument.name : "");
  useEffect(() => {
    onTitleChange?.(activeDocTitle);
  }, [activeDocTitle, onTitleChange]);
  const framedPreview = selectedKind === "pdf" || selectedKind === "html" || selectedKind === "splat";
  const currentTabRoot = isRemote ? 0 : rootIndex;
  const activeTabKey = selectedPath ? documentTabKey({ connectionId: activeConnectionId, rootIndex: currentTabRoot, path: selectedPath }) : "";
  const htmlPreviewKey = `${activeConnectionId}:${rootIndex}:${selectedPath}`;
  const currentHtmlPreview = htmlPreview?.key === htmlPreviewKey ? htmlPreview : null;
  const previewUrl = selectedKind === "html" && !limited ? currentHtmlPreview?.url || "" : resourceUrl(rootIndex, selectedPath, activeConnectionId);

  useLayoutEffect(() => {
    if (selectedKind === "html" && previewUrl) htmlFrameRef.current?.contentWindow?.focus();
  }, [pdfExpanded, selectedKind, previewUrl]);

  useEffect(() => {
    if (selectedKind !== "html" || limited) return;
    let active = true;
    const controller = new AbortController();
    apiFetch<{ url: string }>(`${fileApi()}/html-preview-ticket`, {
      method: "POST", body: jsonBody({ root: rootIndex, path: selectedPath, connection_id: activeConnectionId }), signal: controller.signal,
    }).then(value => {
      if (active) setHtmlPreview({ key: htmlPreviewKey, url: value.url, error: "" });
    }).catch(reason => {
      if (active) setHtmlPreview({ key: htmlPreviewKey, url: "", error: errorMessage(reason) });
    });
    return () => { active = false; controller.abort(); };
  }, [selectedKind, selectedPath, rootIndex, activeConnectionId, htmlPreviewKey, limited]);

  useEffect(() => {
    function handleMessage(event: MessageEvent) {
      if (event.source === htmlFrameRef.current?.contentWindow && event.data?.type === "hannishub-html-escape") setPdfExpanded(false);
    }
    window.addEventListener("message", handleMessage);
    return () => window.removeEventListener("message", handleMessage);
  }, []);

  useEffect(() => {
    if (!pdfExpanded) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") setPdfExpanded(false);
    }
    window.addEventListener("keydown", handleKey);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener("keydown", handleKey);
    };
  }, [pdfExpanded]);

  useEffect(() => {
    try {
      const width = Number(window.localStorage.getItem(INDEX_WIDTH_KEY));
      // 从浏览器存储恢复布局，服务端渲染时使用默认值。
      // eslint-disable-next-line react-hooks/set-state-in-effect
      if (width >= 220 && width <= 700) setIndexWidth(width);
      setIndexCollapsed(window.localStorage.getItem(INDEX_COLLAPSED_KEY) === "true");
    } catch {
      // 浏览器禁用存储时使用默认布局。
    }
  }, []);

  function updateIndexWidth(width: number) {
    const available = workspaceRef.current?.clientWidth || 960;
    const next = Math.round(Math.max(220, Math.min(700, Math.max(220, available - 260), width)));
    setIndexWidth(next);
    try { window.localStorage.setItem(INDEX_WIDTH_KEY, String(next)); } catch { /* 忽略 */ }
  }

  function toggleIndex() {
    const next = !indexCollapsed;
    setIndexCollapsed(next);
    try { window.localStorage.setItem(INDEX_COLLAPSED_KEY, String(next)); } catch { /* 忽略 */ }
  }


  // 载入可用连接
  const loadConnections = useCallback(async () => {
    try {
      const data = await apiFetch<{ connections: FileConnection[] }>(`${fileApi()}/connections`);
      if (data.connections?.length) {
        setConnections(data.connections);
      }
    } catch {
      // 容错降级
    }
  }, []);

  // 载入常用目录
  const loadCommonDirectories = useCallback(async () => {
    try {
      const data = await apiFetch<{ directories: string[] }>(`${fileApi()}/common-directories`);
      if (Array.isArray(data.directories)) {
        setCommonDirectories(data.directories);
      }
    } catch {
      // 容错
    }
  }, []);

  // 保存常用目录
  const handleSaveCommonDirectories = useCallback(async (dirs: string[]) => {
    const res = await apiFetch<{ directories: string[] }>(`${fileApi()}/common-directories`, {
      method: "PUT",
      body: jsonBody({ directories: dirs }),
    });
    setCommonDirectories(res.directories || []);
  }, []);

  useEffect(() => {
    void loadConnections();
    void loadCommonDirectories();
  }, [loadConnections, loadCommonDirectories]);

  // 本机 settings 载入
  useEffect(() => {
    let active = true;
    apiFetch<{ roots: string[]; resolved_roots: string[]; home_dir: string }>(`${fileApi()}/settings`)
      .then(async value => {
        if (!active) return;
        setHomeDir(value.home_dir || "");
        const nextRoots = value.roots || [];
        const nextResolvedRoots = value.resolved_roots || nextRoots;
        let nextRootIndex = 0;
        let nextFolder = "";
        let nextDocumentPath = "";
        let nextDirectory: FileManagerDirectoryResponse | null = null;

        try {
          let savedConn: string | null = window.localStorage.getItem(ACTIVE_CONN_KEY);
          let applyDefault = false;
          try {
            applyDefault = !limited && window.localStorage.getItem(DEFAULT_LOCATION_VERSION_KEY) !== DEFAULT_LOCATION_VERSION;
            if (applyDefault) {
              window.localStorage.setItem(ACTIVE_CONN_KEY, DEFAULT_DOCUMENT_CONNECTION_ID);
              window.localStorage.setItem(DEFAULT_LOCATION_VERSION_KEY, DEFAULT_LOCATION_VERSION);
              savedConn = DEFAULT_DOCUMENT_CONNECTION_ID;
            }
          } catch {
            // 存储不可用时使用原有逻辑
          }
          if (savedConn && savedConn !== "local" && !limited) {
            setActiveConnectionId(savedConn);
            const saved = applyDefault
              ? { folder: DEFAULT_REMOTE_DOCUMENT_FOLDER, document: "" }
              : readRemoteLocation(savedConn);
            setFolder(saved.folder);
            setSelectedPath(saved.document);
            setLoadingDocument(Boolean(saved.document) && fileKind(saved.document) === "markdown");
            setRoots(nextRoots);
            setResolvedRoots(nextResolvedRoots);
            setInitialized(true);
            return;
          }
        } catch {
          // 忽略
        }

        let saved: SavedDocumentLocation | null = null;
        try {
          saved = readSavedDocumentLocation(window.localStorage, nextResolvedRoots);
        } catch {
          /* 忽略 */
        }
        if (saved) {
          try {
            const data = await apiFetch<FileManagerDirectoryResponse>(
              `${fileApi()}/directory?${new URLSearchParams({
                root: String(nextResolvedRoots.indexOf(saved.root)),
                path: saved.folder,
              })}`
            );
            if (!active) return;
            nextRootIndex = data.root_index;
            nextFolder = data.path;
            nextDirectory = data;
            nextDocumentPath = data.entries.some(entry => entry.path === saved?.document) ? saved.document : "";
          } catch {
            // 回退
          }
        }
        if (!nextDirectory) {
          const defaultRootIndex = nextResolvedRoots.findIndex(
            root => DEFAULT_DOCUMENT_FOLDER === root || DEFAULT_DOCUMENT_FOLDER.startsWith(`${root.replace(/\/+$/, "")}/`)
          );
          if (defaultRootIndex >= 0) {
            const rootPath = nextResolvedRoots[defaultRootIndex].replace(/\/+$/, "");
            nextRootIndex = defaultRootIndex;
            nextFolder = DEFAULT_DOCUMENT_FOLDER.slice(rootPath.length).replace(/^\/+/, "");
          }
        }
        setRoots(nextRoots);
        setResolvedRoots(nextResolvedRoots);
        setRootIndex(nextRootIndex);
        setFolder(nextFolder);
        setSelectedPath(nextDocumentPath);
        setLoadingDocument(Boolean(nextDocumentPath) && fileKind(nextDocumentPath) === "markdown");
        if (nextDirectory) {
          restoredDirectoryRef.current = nextDirectory;
          setDirectory(nextDirectory);
        }
        if (!nextRoots.length) setLoadingFiles(false);
        setInitialized(true);
      })
      .catch(value => {
        if (active) {
          setError(errorMessage(value));
          setLoadingFiles(false);
          setInitialized(true);
        }
      });
    return () => {
      active = false;
    };
  }, [limited]);

  // 读取目录条目（区分本机与远程 SSH）
  useEffect(() => {
    if (!initialized || (activeConnectionId === "local" && !roots.length)) return;
    if (activeConnectionId === "local" && restoredDirectoryRef.current) {
      const value = restoredDirectoryRef.current;
      restoredDirectoryRef.current = null;
      setDirectory(value);
      setSelectedPath(current => {
        const markdownFiles = value.entries.filter(isMarkdownFile);
        const nextPath = value.entries.some(entry => entry.type !== "directory" && entry.path === current) ? current : markdownFiles.sort(compareDocumentEntries)[0]?.path || "";
        if (nextPath !== current) {
          setMarkdownDocument(null);
          setLoadingDocument(Boolean(nextPath) && fileKind(nextPath) === "markdown");
        }
        return nextPath;
      });
      setError("");
      setLoadingFiles(false);
      return;
    }

    let active = true;
    setLoadingFiles(true);
    const directoryUrl =
      activeConnectionId !== "local"
        ? `${fileApi()}/remote/${encodeURIComponent(activeConnectionId)}/directory?path=${encodeURIComponent(folder)}`
        : `${fileApi()}/directory?${new URLSearchParams({ root: String(rootIndex), path: folder })}`;

    apiFetch<FileManagerDirectoryResponse>(directoryUrl)
      .then(value => {
        if (!active) return;
        setDirectory(value);
        setSelectedPath(current => {
          const markdownFiles = value.entries.filter(isMarkdownFile);
          const nextPath = value.entries.some(entry => entry.type !== "directory" && entry.path === current) ? current : markdownFiles.sort(compareDocumentEntries)[0]?.path || "";
          if (nextPath !== current) {
            setMarkdownDocument(null);
            setLoadingDocument(Boolean(nextPath) && fileKind(nextPath) === "markdown");
          }
          return nextPath;
        });
        setError("");
      })
      .catch(value => {
        if (active) setError(errorMessage(value));
      })
      .finally(() => {
        if (active) setLoadingFiles(false);
      });
    return () => {
      active = false;
    };
  }, [roots, rootIndex, folder, activeConnectionId, initialized]);

  // 读取 Markdown 内容（区分本机与远程 SSH）
  useEffect(() => {
    if (!initialized || !selectedPath) return;
    if (fileKind(selectedPath) !== "markdown") return;
    let active = true;
    const markdownUrl =
      activeConnectionId !== "local"
        ? `${fileApi()}/remote/${encodeURIComponent(activeConnectionId)}/markdown?path=${encodeURIComponent(selectedPath)}`
        : `${fileApi()}/markdown?${new URLSearchParams({ root: String(rootIndex), path: selectedPath })}`;

    apiFetch<MarkdownDocument>(markdownUrl)
      .then(value => {
        if (active) setMarkdownDocument(value);
      })
      .catch(value => {
        if (active) setError(errorMessage(value));
      })
      .finally(() => {
        if (active) setLoadingDocument(false);
      });
    return () => {
      active = false;
    };
  }, [rootIndex, selectedPath, activeConnectionId, initialized]);

  // 只保存成功读取的位置，避免加载失败覆盖上次记录。
  useEffect(() => {
    if (!initialized) return;
    try {
      window.localStorage.setItem(ACTIVE_CONN_KEY, activeConnectionId);
      if (!directory || loadingFiles || loadingDocument) return;
      const openedDocument = selectedEntry && (selectedKind !== "markdown" || markdownDocument?.path === selectedPath) ? selectedPath : "";
      if (activeConnectionId === "local") {
        if (directory.root_index !== rootIndex || directory.path !== folder) return;
        window.localStorage.setItem(DOCUMENT_LOCATION_KEY, JSON.stringify({ root: resolvedRoots[rootIndex], folder, document: openedDocument }));
      } else {
        const locations = readRemoteLocations();
        locations[activeConnectionId] = { folder: directory.path, document: openedDocument };
        window.localStorage.setItem(REMOTE_LOCATION_KEY, JSON.stringify(locations));
      }
    } catch {
      // 浏览器禁用存储时仍可正常浏览。
    }
  }, [initialized, resolvedRoots, rootIndex, folder, directory, markdownDocument, selectedPath, loadingFiles, loadingDocument, activeConnectionId, selectedEntry, selectedKind]);

  const visibleEntries = useMemo(() => {
    return [...(directory?.entries || [])].sort(compareDocumentEntries);
  }, [directory]);

  function handleSwitchConnection(connId: string) {
    if (connId === activeConnectionId) return;
    let nextFolder = "";
    let nextDocument = "";
    if (connId === "local") {
      let saved: SavedDocumentLocation | null = null;
      try { saved = readSavedDocumentLocation(window.localStorage, resolvedRoots); } catch { /* 浏览器禁用存储 */ }
      if (saved) {
        setRootIndex(resolvedRoots.indexOf(saved.root));
        nextFolder = saved.folder;
        nextDocument = saved.document;
      }
    } else {
      const saved = readRemoteLocation(connId);
      nextFolder = saved.folder;
      nextDocument = saved.document;
    }
    setLoadingFiles(true);
    setDirectory(null);
    setPdfExpanded(false);
    setActiveConnectionId(connId);
    setFolder(nextFolder);
    setSelectedPath(nextDocument);
    setLoadingDocument(Boolean(nextDocument) && fileKind(nextDocument) === "markdown");
    setMarkdownDocument(null);
    setCopyStatus("");
    setPreviewError(false);
  }

  function chooseRoot(nextRoot: number) {
    if (nextRoot === rootIndex) return;
    setCopyStatus("");
    setPreviewError(false);
    setLoadingFiles(true);
    setDirectory(null);
    setRootIndex(nextRoot);
    setFolder("");
    setSelectedPath("");
    setMarkdownDocument(null);
  }

  function openMarkdown(path: string) {
    const parentPath = path.split("/").slice(0, -1).join("/");
    if (parentPath !== folder) openDirectory(parentPath, path);
    selectDocument(path);
    window.requestAnimationFrame(() => window.document.querySelector(".document-reader")?.scrollTo({ top: 0, behavior: "smooth" }));
  }

  function openDirectory(path: string, documentPath = "") {
    if (path === folder && directory) {
      if (documentPath) selectDocument(documentPath);
      return;
    }
    setLoadingFiles(true);
    setDirectory(null);
    setFolder(path);
    setPdfExpanded(false);
    setCopyStatus("");
    setPreviewError(false);
    setMarkdownDocument(null);
    setSelectedPath(documentPath);
    setLoadingDocument(Boolean(documentPath) && fileKind(documentPath) === "markdown");
  }

  function selectDocument(path: string) {
    if (multiTab && path) {
      const tab: DocumentTab = { connectionId: activeConnectionId, rootIndex: currentTabRoot, folder: parentFolder(path), path };
      setDocumentTabs(current => {
        const key = documentTabKey(tab);
        if (current.some(item => documentTabKey(item) === key)) return current;
        return [...current, tab].slice(-MAX_DOCUMENT_TABS);
      });
    }
    if (path === selectedPath) return;
    setPdfExpanded(false);
    setLoadingDocument(fileKind(path) === "markdown");
    setMarkdownDocument(null);
    setPreviewError(false);
    setError("");
    setSelectedPath(path);
  }

  function activateDocumentTab(tab: DocumentTab) {
    const key = documentTabKey({ connectionId: tab.connectionId, rootIndex: tab.rootIndex, path: tab.path });
    if (key === activeTabKey) return;
    setPdfExpanded(false);
    setCopyStatus("");
    setPreviewError(false);
    setError("");
    const sameLocation = tab.connectionId === activeConnectionId && tab.rootIndex === currentTabRoot && tab.folder === folder;
    if (sameLocation) {
      selectDocument(tab.path);
      return;
    }
    setLoadingFiles(true);
    setDirectory(null);
    if (tab.connectionId !== activeConnectionId) setActiveConnectionId(tab.connectionId);
    setRootIndex(tab.rootIndex);
    setFolder(tab.folder);
    setSelectedPath(tab.path);
    setLoadingDocument(fileKind(tab.path) === "markdown");
    setMarkdownDocument(null);
  }

  function closeDocumentTab(tab: DocumentTab) {
    const key = documentTabKey(tab);
    const index = documentTabs.findIndex(item => documentTabKey(item) === key);
    const remaining = documentTabs.filter(item => documentTabKey(item) !== key);
    setDocumentTabs(remaining);
    if (key !== activeTabKey) return;
    const next = remaining[Math.min(Math.max(index, 0), remaining.length - 1)];
    if (next) {
      activateDocumentTab(next);
      return;
    }
    setPdfExpanded(false);
    setMarkdownDocument(null);
    setLoadingDocument(false);
    setSelectedPath("");
  }

  return (
    <section className="document-viewer">
      {multiTab ? (
        <div className="document-tabbar" role="tablist" aria-label="已打开的文档">
          {documentTabs.map(tab => {
            const key = documentTabKey(tab);
            const selected = key === activeTabKey;
            const name = documentTabName(tab.path);
            return (
              <div
                key={key}
                role="tab"
                tabIndex={0}
                aria-selected={selected}
                className={`document-tab${selected ? " is-active" : ""}`}
                title={tab.path}
                onClick={() => activateDocumentTab(tab)}
                onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); activateDocumentTab(tab); } }}
              >
                <span className="document-tab-title">{name}</span>
                <button
                  type="button"
                  className="document-tab-close"
                  aria-label={`关闭 ${name}`}
                  title="关闭此文档标签"
                  onClick={event => { event.stopPropagation(); closeDocumentTab(tab); }}
                >×</button>
              </div>
            );
          })}
        </div>
      ) : null}
      {/* 顶部服务器连接与常用目录切换栏 */}
      {limited ? null : <FileConnectionBar
        connections={connections}
        activeConnectionId={activeConnectionId}
        onSelectConnection={handleSwitchConnection}
        commonDirectories={commonDirectories}
        onSelectCommonDirectory={dir => openDirectory(dir)}
        onRefreshConnections={loadConnections}
        onSaveCommonDirectories={handleSaveCommonDirectories}
      />}

      {error ? <ErrorState message={error} /> : null}
      <div className="document-index-head">
        <button type="button" className="document-index-toggle" onClick={toggleIndex} aria-label={indexCollapsed ? "展开文件列表" : "折叠文件列表"} title={indexCollapsed ? "展开文件列表" : "折叠文件列表"} aria-expanded={!indexCollapsed}>
          {indexCollapsed ? "›" : "‹"}
        </button>
        <nav className="document-index-breadcrumb" aria-label="当前目录路径">
          <button type="button" onClick={() => openDirectory("")}>
            {isRemote ? "~" : displayHomePath(resolvedRoots[rootIndex] || roots[rootIndex] || "", homeDir)}
          </button>
          {folder.split("/").filter(Boolean).map((segment, index, segments) => (
            <span key={`${index}-${segment}`}>
              <b>/</b>
              <button type="button" onClick={() => openDirectory(`${folder.startsWith("/") ? "/" : ""}${segments.slice(0, index + 1).join("/")}`)}>{segment}</button>
            </span>
          ))}
        </nav>
        {!isRemote && roots.length > 1 ? (
          <select value={rootIndex} onChange={event => chooseRoot(Number(event.target.value))} aria-label="选择开放目录">
            {roots.map((root, index) => <option key={root} value={index}>{resolvedRoots[index] || root}</option>)}
          </select>
        ) : null}
        <Button variant="secondary" size="sm" type="button" disabled={!directory} onClick={async () => {
          const path = isRemote
            ? directory?.path.startsWith("/") ? displayHomePath(directory.path, directory.root_path) : `~${directory?.path ? `/${directory.path}` : ""}`
            : displayHomePath(`${(resolvedRoots[rootIndex] || "").replace(/\/$/, "")}${folder ? `/${folder}` : ""}` || "/", homeDir);
          setCopyStatus(path && await copyToClipboard(path) ? "已复制" : "复制失败");
          if (copyTimer.current) clearTimeout(copyTimer.current);
          copyTimer.current = setTimeout(() => setCopyStatus(""), 3000);
        }}>{copyStatus || "复制路径"}</Button>
      </div>

      <div ref={workspaceRef} className={`document-workspace${indexCollapsed ? " is-index-collapsed" : ""}${framedPreview && selectedEntry ? " is-pdf" : ""}`} style={{ "--document-index-width": `${indexWidth}px` } as CSSProperties}>
        <aside className="document-index">
          {!indexCollapsed ? <>
          <div className="document-file-list">
            {loadingFiles ? (
              <LoadingState label="正在读取当前文件夹…" />
            ) : folder ? (
              <button type="button" className="document-file document-folder-entry" onClick={() => openDirectory(folder.split("/").slice(0, -1).join("/"))}>
                <strong>↑ 上一级</strong>
                <span>返回父文件夹</span>
              </button>
            ) : null}
            {!loadingFiles && visibleEntries.length
              ? visibleEntries.map(entry => (
                  <div className="document-file-row" key={entry.path}>
                    <button
                      className={`document-file${entry.type === "directory" ? " document-folder-entry" : ""}${entry.path === selectedPath ? " is-selected" : ""}`}
                      type="button"
                      onClick={() => entry.type === "directory" ? openDirectory(entry.path) : selectDocument(entry.path)}
                      title={entry.path}
                    >
                      <strong>{entry.type === "directory" ? "□ " : ""}{entry.name}</strong>
                      <span>{entry.type === "directory" ? (entry.symlink ? "软链接文件夹" : "文件夹") : formatDate(entry.modified)}</span>
                    </button>
                    <a className="document-file-download" href={resourceUrl(rootIndex, entry.path, activeConnectionId).replace("/resource?", "/download?")} download aria-label={`下载 ${entry.name}`} title={`下载 ${entry.name}`}>
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5" /></svg>
                    </a>
                  </div>
                ))
              : null}
            {!loadingFiles && !visibleEntries.length ? (
              <EmptyState
                title="这个文件夹为空"
                detail="可通过上级目录或常用目录切换位置。"
              />
            ) : null}
          </div>
          <div className="document-index-resizer" role="separator" aria-label="调整文件列表宽度" aria-orientation="vertical" aria-valuemin={220} aria-valuemax={700} aria-valuenow={indexWidth} tabIndex={0}
            onPointerDown={event => { event.currentTarget.setPointerCapture(event.pointerId); }}
            onPointerMove={event => { if (event.currentTarget.hasPointerCapture(event.pointerId) && workspaceRef.current) updateIndexWidth(event.clientX - workspaceRef.current.getBoundingClientRect().left); }}
            onKeyDown={event => { if (event.key === "ArrowLeft" || event.key === "ArrowRight") { event.preventDefault(); updateIndexWidth(indexWidth + (event.key === "ArrowRight" ? 16 : -16)); } }} />
          </> : null}
        </aside>
        <main className={`document-reader${framedPreview && selectedEntry ? " is-pdf" : ""}`}>
          {loadingDocument ? (
            <LoadingState label="正在打开文档…" />
          ) : selectedEntry && selectedKind !== "markdown" ? (
            <>
              <header className="document-reader-head">
                <h1 title={selectedEntry.name}>{selectedEntry.name}</h1>
                <small>{formatBytes(selectedEntry.size)} · {formatDate(selectedEntry.modified)}</small>
              </header>
              {selectedKind === "image" ? (
                previewError ? <EmptyState title="无法显示图片" detail="文件可能已损坏，或浏览器不支持此图片格式。" /> :
                // 图片地址来自受限资源接口，SVG 作为图片加载。
                <div className="document-image-preview-wrap">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img className="document-image-preview" src={resourceUrl(rootIndex, selectedPath, activeConnectionId)} alt={selectedEntry.name} onError={() => setPreviewError(true)} />
                  <Button variant="secondary" size="sm" type="button" onClick={() => setImageExpanded(true)}>全屏查看</Button>
                </div>
              ) : selectedKind === "splat" ? (
                <GaussianSplatPreview resourceUrl={previewUrl} name={selectedEntry.name} size={selectedEntry.size} expanded={pdfExpanded} onToggleExpanded={() => setPdfExpanded(value => !value)} />
              ) : selectedKind === "html" && !previewUrl ? (
                currentHtmlPreview?.error ? <ErrorState message={currentHtmlPreview.error} /> : <LoadingState label="正在打开 HTML 文档…" />
              ) : framedPreview ? (
                <div className={`document-pdf-container${pdfExpanded ? " is-expanded" : ""}`} role={pdfExpanded ? "dialog" : undefined} aria-modal={pdfExpanded ? true : undefined} aria-label={pdfExpanded ? `${selectedEntry.name} 全屏查看` : undefined}>
                  <div className="document-pdf-actions">
                    {pdfExpanded ? <strong title={selectedEntry.name}>{selectedEntry.name}</strong> : null}
                    {selectedKind === "html" ? <span className="muted-line">HTML 交互预览</span> : null}
                    <a className="document-pdf-open" href={previewUrl} target="_blank" rel="noopener noreferrer">新标签页打开</a>
                    <Button variant="secondary" size="sm" type="button" onClick={() => setPdfExpanded(value => !value)}>{pdfExpanded ? "退出全屏" : "全屏查看"}</Button>
                  </div>
                  {selectedKind === "html" ? (
                    <iframe ref={htmlFrameRef} key={previewUrl} className="document-pdf-preview document-html-preview" title={`${selectedEntry.name} 预览`} src={previewUrl} sandbox="allow-scripts" allow="fullscreen" allowFullScreen referrerPolicy="no-referrer" onLoad={() => htmlFrameRef.current?.contentWindow?.focus()} />
                  ) : <iframe className="document-pdf-preview" title={`${selectedEntry.name} 预览`} src={`${previewUrl}#view=FitH&navpanes=0`} />}
                </div>
              ) : <EmptyState title="暂不支持预览此文件" detail="目前支持 Markdown、HTML、图片、SVG、PDF 和 3D 高斯 PLY。" />}
            </>
          ) : markdownDocument && markdownDocument.path === selectedPath ? (
            <>
              <header className="document-reader-head">
                <h1 title={markdownDocument.name}>{markdownDocument.name.replace(/\.(md|markdown|mdown|mkdn)$/i, "")}</h1>
                <small>
                  {formatBytes(markdownDocument.size)} · {formatDate(markdownDocument.modified)}
                </small>
              </header>
              <MarkdownContent
                content={markdownDocument.content}
                rootIndex={rootIndex}
                sourcePath={markdownDocument.path}
                onOpenMarkdown={openMarkdown}
                connectionId={isRemote ? activeConnectionId : "local"}
              />
            </>
          ) : (
            <EmptyState
              title="选择文件开始查看"
              detail="支持查看 Markdown、HTML、图片、SVG、PDF 和 3D 高斯 PLY。"
            />
          )}
        </main>
      </div>
      {imageExpanded && selectedEntry && selectedKind === "image" ? (
        <ImageLightbox src={resourceUrl(rootIndex, selectedPath, activeConnectionId)} name={selectedEntry.name} onClose={() => setImageExpanded(false)} />
      ) : null}
    </section>
  );
}
