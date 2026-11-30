export const PRIVATE_MESSAGE_EVENT = "lobby-private-chat";
export const ROOM_MESSAGE_EVENT = "hannishub-chat-room-message";
export const TERMINAL_TASK_EVENT = "hannishub-terminal-task";

export interface TerminalTaskNoticeDetail {
  id: string;
  session_id: string;
  session_title: string;
  tool: string;
  tool_label: string;
  event: "completed" | "attention";
  event_label: string;
  title: string;
  body: string;
  desktop: boolean;
  in_app: boolean;
}
