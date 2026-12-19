import { AppShell } from "../../../../components/layout/app-shell";
import { TodoSettingsPanel } from "../../../../components/chatworld/todo/todo-settings-panel";

/** 工位待办二级设置页：API 密钥与 PA Skill 配置 */
export default function TodoSettingsPage() {
  return <AppShell><TodoSettingsPanel /></AppShell>;
}
