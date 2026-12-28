import { AppShell } from "../../components/layout/app-shell";
import { ClaudePanel } from "../../components/claude/claude-panel";

export default function ClaudePage() {
  return <AppShell contentClassName="claude-page"><ClaudePanel /></AppShell>;
}
