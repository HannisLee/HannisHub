import { AppShell } from "../../components/layout/app-shell";
import { CodeWorkspace } from "../../components/code-editor/code-workspace";

export default function CodePage() {
  return <AppShell contentClassName="code-page"><CodeWorkspace /></AppShell>;
}
