"use client";

import { useEffect, useRef } from "react";
import { acceptCompletion, autocompletion, closeBrackets, closeBracketsKeymap, completionKeymap, type CompletionContext, type CompletionSource } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { cpp } from "@codemirror/lang-cpp";
import { globalCompletion, localCompletionSource, python } from "@codemirror/lang-python";
import { bracketMatching, foldGutter, foldKeymap, HighlightStyle, indentOnInput, indentUnit, syntaxHighlighting, syntaxTree } from "@codemirror/language";
import { highlightSelectionMatches, searchKeymap } from "@codemirror/search";
import { EditorState, type Extension } from "@codemirror/state";
import {
  Decoration, drawSelection, EditorView, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers, MatchDecorator, placeholder,
  ViewPlugin, type DecorationSet, type ViewUpdate,
} from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { CUDA_QUALIFIERS, CUDA_VARIABLES, cudaCompletion } from "./cuda-completion";
import { keywordCompletion, torchCompletion } from "./python-completion";

export type CodeLanguage = "python" | "cuda";

const theme = EditorView.theme({
  "&": { color: "var(--color-text-primary)", backgroundColor: "var(--color-bg)", fontSize: "14px" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.6" },
  ".cm-content": { caretColor: "var(--color-text-primary)", padding: "8px 0" },
  ".cm-cursor": { borderLeftColor: "var(--color-text-primary)" },
  ".cm-gutters": { backgroundColor: "var(--color-bg)", color: "var(--color-text-muted)", borderRight: "1px solid var(--color-divider)" },
  ".cm-lineNumbers .cm-gutterElement": { minWidth: "44px" },
  ".cm-activeLine": { backgroundColor: "rgba(255, 255, 255, 0.03)" },
  ".cm-activeLineGutter": { backgroundColor: "transparent", color: "var(--color-text-primary)" },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground": { backgroundColor: "#4A4238" },
  ".cm-selectionMatch": { backgroundColor: "#3A362F" },
  "&.cm-focused .cm-matchingBracket": { backgroundColor: "#454440", outline: "none" },
  ".cm-placeholder": { color: "var(--color-text-muted)" },
  ".cm-cuda-keyword, .cm-cuda-keyword *": { color: "#E08B6D" },
  ".cm-cuda-variable, .cm-cuda-variable *": { color: "#D9B36C" },
  ".cm-panels": { backgroundColor: "var(--color-surface)", color: "var(--color-text-primary)" },
  ".cm-tooltip": { border: "1px solid var(--color-control-border)", borderRadius: "8px", backgroundColor: "var(--color-surface)" },
  ".cm-tooltip.cm-tooltip-autocomplete > ul": { fontFamily: "var(--font-mono)", fontSize: "13px", maxHeight: "18em", maxWidth: "min(400px, 95vw)", borderRadius: "7px" },
  ".cm-tooltip.cm-tooltip-autocomplete > ul > li": { padding: "3px 10px 3px 6px" },
  ".cm-tooltip-autocomplete ul li[aria-selected]": { backgroundColor: "#454440", color: "var(--color-text-primary)" },
  ".cm-completionDetail": { color: "var(--color-text-muted)", fontStyle: "normal" },
  ".cm-completionMatchedText": { color: "var(--color-brand)", textDecoration: "none" },
  ".cm-tooltip.cm-completionInfo": { maxWidth: "420px", padding: "8px 12px", fontSize: "13px", lineHeight: "1.5" },
  ".cm-completionInfo p": { margin: "4px 0 0", color: "var(--color-text-secondary)" },
}, { dark: true });

const highlight = HighlightStyle.define([
  { tag: [tags.keyword, tags.modifier, tags.processingInstruction, tags.self], color: "#E08B6D" },
  { tag: [tags.string, tags.special(tags.string), tags.character], color: "#A3C08B" },
  { tag: [tags.number, tags.bool, tags.null], color: "#D9B36C" },
  { tag: tags.comment, color: "#8F8E89", fontStyle: "italic" },
  { tag: [tags.function(tags.variableName), tags.function(tags.propertyName), tags.function(tags.definition(tags.variableName))], color: "#8FB6DC" },
  { tag: [tags.typeName, tags.className, tags.definition(tags.className), tags.meta], color: "#7FC4B8" },
]);

/** C++ 语法包不认识 CUDA 限定符和内置变量，单独着色 */
const keywordNames = new Set(CUDA_QUALIFIERS.map(item => item[0]));
const cudaMatcher = new MatchDecorator({
  regexp: new RegExp(`\\b(?:${[...CUDA_QUALIFIERS, ...CUDA_VARIABLES].map(item => item[0]).join("|")})\\b`, "g"),
  decoration: match => Decoration.mark({ class: keywordNames.has(match[0]) ? "cm-cuda-keyword" : "cm-cuda-variable" }),
});
const cudaHighlight = ViewPlugin.fromClass(class {
  decorations: DecorationSet;
  constructor(view: EditorView) { this.decorations = cudaMatcher.createDeco(view); }
  update(update: ViewUpdate) { this.decorations = cudaMatcher.updateDeco(update, this.decorations); }
}, { decorations: plugin => plugin.decorations });

/** 注释和字符串里不弹提示；#include 的路径除外 */
function outsideText(source: CompletionSource): CompletionSource {
  return (context: CompletionContext) => {
    const node = syntaxTree(context.state).resolveInner(context.pos, -1).name;
    const line = context.state.doc.lineAt(context.pos).text;
    if (/Comment|String|CharLiteral/.test(node) && !/^\s*#\s*include/.test(line)) return null;
    return source(context);
  };
}

/** import 语句只提示模块内容，不混入关键字和内置函数 */
const outsideImport = (source: CompletionSource): CompletionSource => context =>
  /^\s*(?:from|import)\s/.test(context.state.doc.lineAt(context.pos).text) ? null : source(context);

const languages: Record<CodeLanguage, { sources: CompletionSource[]; extension: Extension; hint: string }> = {
  python: { sources: [torchCompletion, outsideImport(keywordCompletion), outsideImport(localCompletionSource), outsideImport(globalCompletion)], extension: python(), hint: "在这里写 Python 代码" },
  cuda: { sources: [cudaCompletion], extension: [cpp(), cudaHighlight], hint: "在这里写 CUDA 代码" },
};

const storageKey = (username: string, language: CodeLanguage) => `hannishub_code:${username}:${language}`;

function createState(username: string, language: CodeLanguage, onSaveFailed: (failed: boolean) => void): EditorState {
  let doc = "";
  try {
    doc = window.localStorage.getItem(storageKey(username, language)) ?? "";
  } catch {
    onSaveFailed(true);
  }
  const { sources, extension, hint } = languages[language];
  return EditorState.create({
    doc,
    extensions: [
      lineNumbers(), highlightActiveLineGutter(), foldGutter(), history(), drawSelection(), highlightActiveLine(), highlightSelectionMatches(),
      indentUnit.of("    "), EditorState.tabSize.of(4), indentOnInput(), bracketMatching(), closeBrackets(),
      autocompletion({ override: sources.map(outsideText) }),
      // Tab 优先接受提示，没有提示时缩进；Shift+Tab 减少缩进
      keymap.of([{ key: "Tab", run: acceptCompletion }, ...closeBracketsKeymap, ...completionKeymap, ...defaultKeymap, ...searchKeymap, ...historyKeymap, ...foldKeymap, indentWithTab]),
      extension, theme, syntaxHighlighting(highlight), placeholder(hint),
      EditorView.contentAttributes.of({ "aria-label": hint }),
      EditorView.updateListener.of(update => {
        if (!update.docChanged) return;
        try {
          window.localStorage.setItem(storageKey(username, language), update.state.doc.toString());
          onSaveFailed(false);
        } catch {
          onSaveFailed(true);
        }
      }),
    ],
  });
}

interface CodeEditorProps {
  username: string;
  language: CodeLanguage;
  onSaveFailed: (failed: boolean) => void;
}

export default function CodeEditor({ username, language, onSaveFailed }: CodeEditorProps) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  // 两种语言各自保留编辑状态，来回切换不丢撤销记录和光标
  const states = useRef<Partial<Record<CodeLanguage, EditorState>>>({});

  useEffect(() => {
    const editor = new EditorView({ parent: host.current! });
    view.current = editor;
    return () => {
      editor.destroy();
      view.current = null;
    };
  }, []);

  useEffect(() => {
    const editor = view.current;
    if (!editor) return;
    const saved = states.current;
    editor.setState(saved[language] ?? createState(username, language, onSaveFailed));
    editor.focus();
    return () => { saved[language] = editor.state; };
  }, [language, username, onSaveFailed]);

  return <div className="code-editor" ref={host} />;
}
