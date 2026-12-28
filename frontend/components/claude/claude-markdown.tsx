"use client";

import { memo, useState, type ReactNode } from "react";
import { copyToClipboard } from "../../lib/clipboard";

/** 行内语法：代码、加粗、删除线、斜体与链接。全部以 React 节点输出，不注入 HTML。 */
function inline(text: string): ReactNode[] {
  return text.split(/(`+[^`]+`+|\*\*[^*]+\*\*|~~[^~]+~~|\[[^\]\n]+\]\([^)\s]+\)|https?:\/\/[^\s<>()，。；）]+|\*[^*\s][^*\n]*\*)/g).map((part, index) => {
    if (!part) return null;
    if (/^`[^]*`$/.test(part)) return <code key={index}>{part.replace(/^`+|`+$/g, "")}</code>;
    if (/^\*\*[^]+\*\*$/.test(part)) return <strong key={index}>{inline(part.slice(2, -2))}</strong>;
    if (/^~~[^]+~~$/.test(part)) return <del key={index}>{part.slice(2, -2)}</del>;
    const link = part.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
    if (link) return /^https?:\/\//i.test(link[2]) ? <a key={index} href={link[2]} target="_blank" rel="noopener noreferrer">{link[1]}</a> : <code key={index} title={link[2]}>{link[1].replace(/`/g, "")}</code>;
    if (/^https?:\/\//.test(part)) return <a key={index} href={part} target="_blank" rel="noopener noreferrer">{part}</a>;
    if (/^\*.+\*$/.test(part)) return <em key={index}>{part.slice(1, -1)}</em>;
    return part;
  });
}

function CodeBlock({ text, language }: { text: string; language: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    if (!await copyToClipboard(text)) return;
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }
  return <div className="cc-code"><div><span>{language || "文本"}</span><button type="button" onClick={copy}>{copied ? "已复制" : "复制"}</button></div><pre><code>{text}</code></pre></div>;
}

const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const cells = (line: string) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, "|"));

function parse(source: string): ReactNode[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const out: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const key = i;
    const fence = line.match(/^\s*(`{3,}|~{3,})\s*(\S*)/);
    if (!line.trim()) { i += 1; continue; }
    if (fence) {
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) body.push(lines[i++]);
      i += 1;
      out.push(<CodeBlock key={key} text={body.join("\n")} language={fence[2]} />);
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      const Tag = heading[1].length === 1 ? "h3" : heading[1].length === 2 ? "h4" : "h5";
      out.push(<Tag key={key}>{inline(heading[2])}</Tag>);
      i += 1;
      continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push(<hr key={key} />); i += 1; continue; }
    if (/^\s*>/.test(line)) {
      const body: string[] = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) body.push(lines[i++].replace(/^\s*> ?/, ""));
      out.push(<blockquote key={key}>{parse(body.join("\n"))}</blockquote>);
      continue;
    }
    if (line.includes("|") && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(lines[i + 1] ?? "") && lines[i + 1].includes("-")) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) rows.push(cells(lines[i++]));
      out.push(<div className="cc-table" key={key}><table><thead><tr>{head.map((cell, c) => <th key={c}>{inline(cell)}</th>)}</tr></thead><tbody>{rows.map((row, r) => <tr key={r}>{head.map((_, c) => <td key={c}>{inline(row[c] ?? "")}</td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    const first = line.match(LIST);
    if (first) {
      // 列表项连同缩进更深的后续行一起递归解析，支持嵌套列表和代码块
      const indent = first[1].length;
      const ordered = /\d/.test(first[2]);
      const items: string[] = [];
      while (i < lines.length) {
        const match = lines[i].match(LIST);
        if (!match || match[1].length > indent + 1 || /\d/.test(match[2]) !== ordered) break;
        const body = [match[3]];
        i += 1;
        while (i < lines.length) {
          const depth = lines[i].length - lines[i].trimStart().length;
          if (lines[i].trim() ? depth <= indent + 1 : (lines[i + 1] ?? "").search(/\S/) <= indent + 1) break;
          body.push(lines[i].slice(Math.min(depth, indent + match[2].length + 1)));
          i += 1;
        }
        items.push(body.join("\n"));
        if (!lines[i]?.trim() && LIST.test(lines[i + 1] ?? "")) i += 1;
      }
      const Tag = ordered ? "ol" : "ul";
      out.push(<Tag key={key} start={ordered ? parseInt(first[2], 10) : undefined}>{items.map((item, n) => <li key={n}>{item.includes("\n") ? parse(item) : inline(item)}</li>)}</Tag>);
      continue;
    }
    const body = [line.trim()];
    i += 1;
    while (i < lines.length && lines[i].trim() && !/^\s*(#{1,6}\s|>|`{3,}|~{3,}|\|)/.test(lines[i]) && !LIST.test(lines[i])) body.push(lines[i++].trim());
    out.push(<p key={key}>{inline(body.join("\n"))}</p>);
  }
  return out;
}

export const ClaudeMarkdown = memo(function ClaudeMarkdown({ text }: { text: string }) {
  return <div className="cc-markdown">{parse(text)}</div>;
});
