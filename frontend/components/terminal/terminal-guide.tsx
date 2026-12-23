"use client";

import { useRef, useState } from "react";
import { copyToClipboard } from "../../lib/clipboard";
import { Icon } from "../ui/icon";
import { Button } from "../ui/primitives";

const topics = ["SSH 免密", "命令组", "分区窗口"];
const prompt = `请在当前 HannisHub 终端的 Linux 账号下，帮我配置 SSH 公钥登录。
服务器为【域名或 IP】，端口为【22】，远程用户名为【用户名】，别名用 gpu01。
先检查当前用户、已有 SSH 配置和公钥。保留原有配置，遇到同名别名或需要新建密钥时先问我。只把公钥追加到远端账号的 authorized_keys，不要读取或发送私钥。
首次连接请让我通过可信渠道核对主机指纹，保留主机密钥检查。需要密码或密钥口令时暂停，让我在终端直接输入。
最后用 ssh -o BatchMode=yes gpu01 'whoami && hostname' 验证，告诉我实际登录的账号和主机名。`;

function Example({ text, label }: { text: string; label: string }) {
  const [result, setResult] = useState("");
  return (
    <div className="terminal-guide-example">
      <pre>{text}</pre>
      <Button size="sm" variant="secondary" onClick={async () => {
        setResult(await copyToClipboard(text) ? "已复制" : "请手动选中上方文本复制");
      }}>{result || label}</Button>
    </div>
  );
}

export function TerminalGuide() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [topic, setTopic] = useState(0);
  return (
    <>
      <button type="button" className="terminal-command-manage terminal-guide-trigger" aria-haspopup="dialog" onClick={() => dialog.current?.showModal()}>
        使用说明
      </button>
      <dialog className="terminal-guide" ref={dialog} aria-labelledby="terminal-guide-title">
        <header>
          <h2 id="terminal-guide-title">终端使用说明</h2>
          <button type="button" className="terminal-command-dialog-close" aria-label="关闭使用说明" onClick={() => dialog.current?.close()}><Icon name="close" /></button>
        </header>
        <nav aria-label="使用说明章节">
          {topics.map((name, index) => (
            <button type="button" key={name} aria-pressed={topic === index} onClick={() => setTopic(index)}>{name}</button>
          ))}
        </nav>
        <section key={topic}>
          {topic === 0 ? <>
            <h3>让 Agent 帮你配置免密登录</h3>
            <p>在网页终端里启动 Agent。复制下面的提示词，把【】中的内容换成服务器信息，再发给 Agent。请在终端提示时自行输入密码，别把密码或私钥粘贴到对话里。</p>
            <Example text={prompt} label="复制给 Agent 的提示词" />
            <p>核对返回的用户名和主机名。验证通过后，输入 <code>ssh gpu01</code> 即可连接。若密钥设有口令，可请 Agent 帮你检查当前会话的 ssh-agent。</p>
            <a href="https://man.openbsd.org/ssh_config" target="_blank" rel="noreferrer">查看 OpenSSH 配置手册 ↗</a>
          </> : topic === 1 ? <>
            <h3>一键连接常用服务器</h3>
            <ol>
              <li>在本机终端试跑 <code>ssh gpu01</code>，确认连对服务器后输入 <code>exit</code> 返回本机。</li>
              <li>点顶部的「新建」，名称填「训练服务器」，命令框填下面这一行。若你用了其他别名，请替换 gpu01。</li>
            </ol>
            <Example text="ssh gpu01" label="复制命令" />
            <ol start={3}>
              <li>点「保存」，再点目标分区的标签栏。点击顶部的「训练服务器」，该分区会新开一个终端并连接。</li>
              <li>每台服务器可以各建一组。点「管理」可编辑或删除已保存的命令组。</li>
            </ol>
            <p>命令框每行一条。连接服务器时只保存 SSH 命令，等登录成功后再输入远端命令。不要在命令组中保存密码。</p>
          </> : <>
            <h3>左边跑任务，右边看日志</h3>
            <div className="terminal-guide-layout" aria-hidden="true"><span>训练服务器 · 运行任务</span><span>第二个终端 · 查看日志</span></div>
            <ol>
              <li>点「管理」旁的布局按钮，单窗口时显示「1 × 1」。选择网格第一行第二格「2 × 1」，左右各有一个分区。</li>
              <li>点击左侧标签栏，再点「训练服务器」。点击右侧标签栏，再点一次同一命令组，即可在两个独立终端操作同一台服务器。</li>
              <li>把已有标签拖到另一分区即可移动，触屏上先长按再拖动。也可把「文档」或「提示词」拖到旁边对照使用。</li>
              <li>拖动分隔线调整大小，双击恢复均分。点分组右上角的最大化按钮可临时放大，再点一次还原。</li>
            </ol>
            <p>想回到单窗口，选「1 × 1」即可合并标签。终端标签上的 × 会关闭该会话，可能中断任务。</p>
          </>}
        </section>
      </dialog>
    </>
  );
}
