export interface AiConnectionConfig {
  id: string;
  name: string;
  base_url: string;
  model: string;
  models: string[];
  api_key_configured: boolean;
  created_at?: number;
}

export interface AiSettings {
  ai_configs: AiConnectionConfig[];
  active_ai_config_id: string;
}

export interface AiConnectionTestResult {
  ok?: boolean;
  message: string;
  config_id?: string;
  config_name?: string;
  models?: string[];
  config?: AiConnectionConfig;
}

export interface AiModelTestResult {
  ok?: boolean;
  message: string;
  config_id?: string;
  config_name?: string;
  response?: string;
}

export interface AiUsageEntry {
  label: string;
  used?: number | null;
  total?: number | null;
  remaining?: number | null;
  used_percent?: number | null;
  resets_at?: number | null;
  unit?: string;
}

export interface AiUsageSummary {
  config_id: string;
  config_name?: string;
  provider?: string;
  supported: boolean;
  kind?: string;
  level?: string;
  entries: AiUsageEntry[];
  message?: string;
}

export interface AiUsageResponse {
  usages: AiUsageSummary[];
}

export interface ServiceSummary {
  id: string;
  name: string;
  description: string;
  path: string;
  icon?: string;
}

export interface FileManagerEntry {
  name: string;
  path: string;
  type: "directory" | "file" | "other";
  size: number;
  modified: number;
  extension: string;
  /** 条目本身是符号链接；目录链接可正常进入与上传 */
  symlink?: boolean;
  download_url?: string;
  relative_path?: string;
}

export interface FileManagerDirectoryResponse {
  root_index: number;
  root_path: string;
  path: string;
  entries: FileManagerEntry[];
  cached: boolean;
  generated_at: number;
  expires_at: number;
  cache_ttl_seconds: number;
  max_entries: number;
  truncated: boolean;
}

export interface FileManagerPlyResponse {
  entries: FileManagerEntry[];
  cached: boolean;
  generated_at: number;
  expires_at: number;
}

export interface MarkdownFileResponse {
  root_index: number;
  path: string;
  entries: FileManagerEntry[];
  cached: boolean;
  generated_at: number;
  expires_at: number;
  truncated: boolean;
}

export interface MarkdownDocument {
  root_index: number;
  path: string;
  name: string;
  content: string;
  size: number;
  modified: number;
}

export interface FileManagerDatePlyEntry extends FileManagerEntry {
  root_index: number;
  source_path: string;
  date_folder: string;
  experiment_date: string;
  iteration_number: number | null;
}

export interface FileManagerDatePlyResponse {
  entries: FileManagerDatePlyEntry[];
  start_date: string;
  end_date: string;
  iteration_mode: "latest" | "exact" | "all";
  iteration: number | null;
  cached: boolean;
}

export interface FileManagerUploadResponse {
  root_index: number;
  directory: string;
  path: string;
  name: string;
  size: number;
  overwrite: boolean;
  modified: number;
}

export interface FileManagerSyncResponse {
  targets: string[];
  directory_count: number;
  synced_at: number;
  cache_ttl_seconds: number;
}

export interface FileManagerFavorite {
  id: string;
  name: string;
  root_path: string;
  path: string;
}

export interface FileConnection {
  id: string;
  name: string;
  type: "local" | "ssh";
  host?: string;
  port?: number;
  username?: string;
  auth_type?: string;
  last_test_ok?: boolean | null;
}

export interface FileManagerGitPullResponse {
  root_index: number;
  path: string;
  document_path: string;
  document_exists: boolean;
  repository: boolean;
  updated: boolean;
  output: string;
  pulled_at: number;
}

export interface RemoteFileEntry {
  name: string;
  path: string;
  type: "directory" | "file" | "other";
  size: number;
  modified: number;
  extension: string;
  symlink?: boolean;
}

export interface RemoteFileDirectoryResponse {
  connection_id: string;
  path: string;
  entries: RemoteFileEntry[];
  truncated: boolean;
  max_entries: number;
}

export type RemoteFileDownloadStatus = "queued" | "running" | "completed" | "failed" | "canceled";

export interface RemoteFileDownloadJob {
  id: string;
  connection_id: string;
  connection_name: string;
  remote_path: string;
  name: string;
  size: number;
  downloaded_bytes: number;
  progress: number;
  speed_bytes_per_second: number;
  status: RemoteFileDownloadStatus;
  cancel_requested?: boolean;
  error?: string;
  created_at: number;
  started_at?: number | null;
  completed_at?: number | null;
  download_url?: string;
}

export interface ModelFile {
  name: string;
  path: string;
  size: number;
  modified: number;
}

export interface ModelRepository {
  name: string;
  display_name: string;
  path: string;
  modified: number;
  has_config: boolean;
  has_model_files: boolean;
}

export interface CustomService {
  id: string;
  name: string;
  command: string;
  service_category: "llm" | "asr" | string;
  service_type?: string;
  gpu_indexes?: number[];
  port?: number | null;
  created_at?: number;
}

export interface ManagedProcess {
  pid: number;
  model?: string | null;
  model_name?: string | null;
  display_name?: string | null;
  service_id?: string | null;
  service_category?: string | null;
  service_kind?: string | null;
  service_type?: string | null;
  command?: string | null;
  command_tokens?: string[];
  host?: string | null;
  port?: number | null;
  gpu_indexes?: number[];
  log_file?: string | null;
  started_at?: number | null;
  running?: boolean;
  process_create_time?: number | null;
}

export interface GpuProcess {
  pid: number;
  gpu_pid?: number | null;
  gpu_index?: number | null;
  process_type?: string | null;
  used_mem?: number | null;
  process_name?: string | null;
  username?: string | null;
  command?: string | null;
  model_name?: string | null;
  display_name?: string | null;
  service_id?: string | null;
  managed?: boolean;
}

export interface GpuHistoryPoint {
  timestamp: number;
  gpu_util: number;
  used_mem?: number | null;
  total_mem?: number | null;
}

export interface GpuStatus {
  index: number;
  name?: string | null;
  driver_version?: string | null;
  uuid?: string | null;
  bus_id?: string | null;
  gpu_util?: number | null;
  used_mem?: number | null;
  total_mem?: number | null;
  temperature?: number | null;
  process_count?: number;
  users?: string[];
  history?: GpuHistoryPoint[];
  processes?: GpuProcess[];
}

export interface GpuResponse {
  ok?: boolean;
  error?: string | null;
  history_hours?: number;
  gpus?: GpuStatus[];
  managed_processes?: ManagedProcess[];
  gpu_processes?: GpuProcess[];
}

export interface DownloadTask {
  id: string;
  repo: string;
  filename?: string | null;
  target_dir?: string | null;
  running: boolean;
  done: boolean;
  error?: string | null;
  progress?: number;
  progress_n?: number;
  progress_total?: number;
  created_at?: number;
  updated_at?: number;
  cancel_requested?: boolean;
}

export interface DownloadStatus {
  running: boolean;
  done: boolean;
  repo?: string | null;
  filename?: string | null;
  target_dir?: string | null;
  error?: string | null;
  progress?: number;
  downloads?: DownloadTask[];
}

export interface LlamaSettings {
  model_dir?: string;
  gpu_history_hours?: number;
  [key: string]: unknown;
}

export interface AsrRecord {
  id: string;
  name?: string;
  filename?: string;
  source_url?: string | null;
  uploaded_at?: number;
  status?: string;
  progress?: number;
  progress_detail?: string;
  error?: string | null;
  created_at?: string;
  updated_at?: string;
  duration?: number;
}

export interface AsrInfo {
  ok: boolean;
  ready: boolean;
  pid: number;
  name: string;
  max_chunk_seconds: number;
}

export interface Connection {
  id: string;
  name: string;
  host: string;
  port: number;
  username: string;
  auth_type: "key" | "password" | "agent" | string;
  private_key_path?: string;
  timezone?: string;
  timezone_auto?: boolean;
  last_test_at?: string | null;
  last_test_ok?: boolean | null;
  last_test_message?: string | null;
  server_time?: string | null;
  server_epoch?: number | null;
  key_installed?: boolean;
  key_installed_at?: string | null;
}

export interface RemoteTime {
  server_time: string;
  timezone: string;
  epoch?: number;
}

export interface RemoteTask {
  id: string;
  name: string;
  connection_id: string;
  connection_name?: string;
  execution_mode: "codex" | "terminal" | string;
  project_dir?: string;
  executor?: string;
  model?: string;
  reasoning_effort?: string;
  prompt_source?: "direct" | "file" | string;
  prompt?: string;
  prompt_file?: string;
  output_file?: string;
  command: string;
  schedule_type: "immediate" | "daily" | "weekly" | "once" | string;
  run_time?: string;
  run_date?: string;
  weekdays?: number[];
  enabled: boolean;
  running?: boolean;
  last_run_at?: string | null;
  last_status?: string;
  last_message?: string;
  last_output?: string;
  last_exit_code?: number | null;
  next_run_at?: string | null;
  timezone?: string;
  log_file?: string;
  log_cwd?: string;
}

export interface PromptGroup {
  id: string;
  name: string;
  created_at?: string;
}

export interface PromptItem {
  id: string;
  content: string;
  raw_content?: string;
  polished_content?: string;
  group_id?: string;
  favorite?: boolean;
  created_at?: string;
  updated_at?: string;
}

export type PromptPolishLevel = "light" | "standard" | "deep";

export type PromptPolishPrompts = Record<PromptPolishLevel, string>;
export type PromptReasoningEffort = "auto" | "low" | "medium" | "high";

export interface PromptPolishSettings {
  prompts: PromptPolishPrompts;
  defaults: PromptPolishPrompts;
  reasoning_effort: PromptReasoningEffort;
  reasoning_effort_options?: Record<PromptReasoningEffort, string>;
}

export interface PromptPolishResult {
  content: string;
  level: PromptPolishLevel;
  model: string;
  reasoning_effort?: PromptReasoningEffort;
}

export interface ApiErrorShape {
  detail?: string;
  error?: string;
  message?: string;
}

export interface ChatAttachment {
  id: string;
  name: string;
  size: number;
  mime: string;
  /** image 在页面内显示，file 显示为文件卡片 */
  kind: "image" | "file";
  width?: number;
  height?: number;
}

export interface ChatRoomMessage {
  id: number;
  /** 发送者浏览器标识；早期消息可能缺失 */
  client_id?: string;
  /** 客户端生成的消息编号，用于确认本地乐观发送的消息 */
  nonce?: string;
  /** 图片或文件附件 */
  attachment?: ChatAttachment;
  nickname: string;
  content: string;
  created_at: number;
}

export interface ChatRoomProfile {
  nickname: string;
  /** 空字符串、emoji 文本或图片 data URL */
  avatar: string;
  updated_at: number;
  /** 已绑定登录账号：名字与头像取自聊天大厅「我的房间」 */
  linked?: boolean;
}

/** 一条自己发送的消息的已读回执：应读人群中已读与未读的 client_id */
export interface ChatReceipt {
  read: string[];
  unread: string[];
}

export interface ChatRoomMessages {
  messages: ChatRoomMessage[];
  total: number;
  /** 在线的 client_id 列表 */
  online: string[];
  profiles_version: number;
  /** 仅在资料版本变化时返回 */
  profiles?: Record<string, ChatRoomProfile>;
  /** 回执数据版本；请求携带的版本与之不同时才返回 receipts */
  reads_version: number;
  /** 自己最近发送的消息的已读回执，键为消息 id */
  receipts?: Record<string, ChatReceipt>;
}

export interface AuthStatus {
  authenticated: boolean;
  configured: boolean;
  username?: string | null;
  /** 是否可使用网页终端（管理员与终端账号） */
  terminal?: boolean;
  terminal_permissions?: string[];
  /** 账号角色：admin 管理员、terminal 终端账号、regular 普通账号 */
  role?: "admin" | "terminal" | "regular" | null;
}

export interface TerminalSession {
  id: string;
  title: string;
  pid: number;
  created_at: number;
  last_active: number;
  /** 距离因无操作被释放的剩余秒数；null 表示不自动释放，长期保留 */
  expires_in: number | null;
  clients: number;
}

export interface TerminalSessionList {
  sessions: TerminalSession[];
  /** 空闲自动释放时限（秒）；0 表示关闭自动释放 */
  idle_timeout_seconds: number;
}

export interface TerminalCommandGroup {
  id: string;
  name: string;
  commands: string[];
  created_at: number;
  updated_at: number;
}

export interface TerminalCommandGroupList {
  commands: TerminalCommandGroup[];
}

export interface HubUser {
  username: string;
  created_at: number;
  /** 是否为当前登录账号 */
  is_self: boolean;
  role?: "admin" | "terminal" | "regular";
  /** 终端账号绑定的本机 Linux 用户 */
  terminal_linux_user?: string | null;
}

export type OcrTask = "document" | "kie" | "vqa";

export interface OcrRecord {
  id: string;
  name: string;
  filename: string;
  extension: string;
  kind: "image" | "pdf";
  size: number;
  task: OcrTask;
  fields?: string;
  question?: string;
  /** ocr：直接调用 OCR 服务；pdf_text：PDF 先解析为 Markdown 再交给文本模型做字段提取 / 问答 */
  pipeline?: "ocr" | "pdf_text";
  status: "queued" | "running" | "completed" | "error";
  progress?: number;
  progress_detail?: string;
  error?: string | null;
  warning?: string;
  pages?: number | null;
  chars?: number;
  latency_ms?: number | null;
  created_at: string;
  updated_at?: string;
}

export type PromptLobbyColor = "terracotta" | "amber" | "sage" | "sky" | "violet" | "rose" | "slate";

export interface PromptLobbyLabel {
  id: string;
  name: string;
  color: PromptLobbyColor;
  sort: number;
  created_at: number;
  updated_at: number;
}

export interface PromptLobbyItem {
  id: string;
  title: string;
  content: string;
  note: string;
  labels: string[];
  pinned: boolean;
  created_at: number;
  updated_at: number;
}

export interface PromptLobbyResponse {
  labels: PromptLobbyLabel[];
  items: PromptLobbyItem[];
  colors: PromptLobbyColor[];
}
