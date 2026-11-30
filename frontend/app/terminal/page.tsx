import { AppShell } from "../../components/layout/app-shell";
import { TerminalWorkspace } from "../../components/terminal/terminal-workspace";

export default function TerminalPage() {
  // 浮动提示词由工作区渲染：停靠为分组面板时隐藏浮动按钮
  return (
    <AppShell contentClassName="terminal-page">
      <TerminalWorkspace />
    </AppShell>
  );
}
