/** 生成供个人 PA（Agent Skills）直接使用的 HannisHub 待办 SKILL.md 与配置提示词。 */

export function normalizeBaseUrl(raw: string): string {
  return raw.trim().replace(/\/+$/, "");
}

export function buildQuickTestCommand(baseUrl: string, apiKey: string): string {
  const base = normalizeBaseUrl(baseUrl) || "http://127.0.0.1:8081";
  const key = apiKey || "<YOUR_TODO_API_KEY>";
  return `curl -sS -A "HannisHub-PA/1.0" -H "Authorization: Bearer ${key}" "${base}/api/todos"`;
}

export function buildTodoSkillMarkdown(baseUrl: string, apiKey: string): string {
  const base = normalizeBaseUrl(baseUrl) || "http://127.0.0.1:8081";
  const key = apiKey || "<YOUR_TODO_API_KEY>";

  return `---
name: hannishub-todo
description: 管理 HannisHub 个人待办（增删改查待办、批量更新、管理分区、追加/编辑/删除进度记录、更新优先级/截止日期/今天视图/子任务与执行状态）。当用户提到待办、任务清单、每日早报汇报、今天要做什么、记一条待办、更新/修正任务进度或清理已完成任务时使用此 skill。
---

# HannisHub 待办管理 Skill

通过 HannisHub HTTP API 直接读写用户的个人待办清单（按账号隔离，与网页端 \`/todo\` 实时同步）。

## 接入配置

- **Base URL**: \`${base}\`
- **API Key**: \`${key}\`
- **认证请求头**: \`Authorization: Bearer ${key}\`（也可使用 \`X-Todo-Api-Key: ${key}\`）
- **User-Agent 要求（重要）**: 线上域名经过 Cloudflare 代理，若使用空 UA 或脚本库默认 UA（如部分 Python/Node 客户端默认值）可能被 Cloudflare 以 \`403 (error 1010)\` 拦截。**所有请求请显式携带正常 User-Agent**（例如 \`User-Agent: HannisHub-PA/1.0\` 或常见浏览器 UA）。

> 建议在 shell 中先设置变量：
> \`\`\`bash
> TODO_BASE="${base}"
> TODO_KEY="${key}"
> TODO_UA="HannisHub-PA/1.0"
> \`\`\`

## 核心操作

### 1. 查询待办与分区（支持筛选与只读日期计算）

\`\`\`bash
# 查询全部分区与全部待办（响应含 computed_as_of，默认 Asia/Shanghai 当天）
curl -sS -A "HannisHub-PA/1.0" -H "Authorization: Bearer ${key}" "${base}/api/todos"

# 查询「今天」待完成（含顺延的未完成项与已逾期项，并指定计算基准日）
curl -sS -A "HannisHub-PA/1.0" -H "Authorization: Bearer ${key}" "${base}/api/todos?today=$(date +%F)"

# 按分区名或分区 ID、完成状态、执行状态、优先级、关键词筛选
curl -sS -A "HannisHub-PA/1.0" -H "Authorization: Bearer ${key}" \\
  "${base}/api/todos?space=%E5%B7%A5%E4%BD%9C&done=false&status=in_progress"

# 按关键词搜索（匹配标题、备注、清单、子任务、进度记录）
curl -sS -A "HannisHub-PA/1.0" -H "Authorization: Bearer ${key}" "${base}/api/todos?q=关键词"

# 查询单条待办详情（可带 ?today=YYYY-MM-DD 指定只读计算字段基准日）
curl -sS -A "HannisHub-PA/1.0" -H "Authorization: Bearer ${key}" "${base}/api/todos/<todo_id>"
\`\`\`

**查询参数说明（均为可选，可任意组合）：**
- \`space\`: 分区 ID 或分区名称（如 \`工作\`）
- \`done\`: \`true\` 或 \`false\`
- \`status\`: \`not_started\`（待开始）/ \`in_progress\`（进行中）/ \`blocked\`（阻塞中）/ \`done\`（已完成）
- \`list\`: 清单名称（空字符串表示未分类）
- \`priority\`: \`3\`（P0 高）/ \`2\`（P1 默认）/ \`1\`（P2 低）
- \`today\`: 基准日期 \`YYYY-MM-DD\`，既用于筛选「今天」未完成项，也作为 \`is_overdue\` / \`overdue_days\` / \`days_until_due\` / \`carried_days\` 的计算基准日（不传时按 \`Asia/Shanghai\` 当天计算）
- \`q\`: 关键词模糊搜索

### 2. 新建待办

\`\`\`bash
curl -sS -A "HannisHub-PA/1.0" -X POST "${base}/api/todos" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "title": "整理本周项目周报",
    "space": "<可选：分区 ID，不传则放进第一个分区>",
    "list": "项目",
    "priority": 2,
    "due_date": "2026-12-25",
    "my_day": "2026-12-20",
    "status": "not_started",
    "note": "包含进度风险与下周计划"
  }'
\`\`\`

### 3. 修改待办（部分更新）

只需传要修改的字段；**未知字段（如把 \`due_date\` 拼错成 \`dueDate\`）会被直接拒绝并返回 400**：

\`\`\`bash
# 切换执行状态 / 优先级 / 截止日期 / 加入今天 / 移动分区
curl -sS -A "HannisHub-PA/1.0" -X PATCH "${base}/api/todos/<todo_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "status": "in_progress",
    "priority": 3,
    "my_day": "2026-12-20"
  }'

# 标记已完成（传 done=true 或 status="done" 效果相同，均写入 completed_at 且不改动子任务）
curl -sS -A "HannisHub-PA/1.0" -X PATCH "${base}/api/todos/<todo_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"done": true}'

# 恢复未完成：传 {"done": false} 回到 not_started；或直接传 {"status": "in_progress"} 恢复并设为该状态
curl -sS -A "HannisHub-PA/1.0" -X PATCH "${base}/api/todos/<todo_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"status": "in_progress"}'

# 更新子任务（需传完整 subtasks 数组，最多 50 个且 id 不可重复）
curl -sS -A "HannisHub-PA/1.0" -X PATCH "${base}/api/todos/<todo_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "subtasks": [
      {"id": "sub1", "title": "汇总数据", "done": true},
      {"id": "sub2", "title": "发送邮件", "done": false}
    ]
  }'
\`\`\`

### 4. 原子批量更新（最多 50 条）

适合一次标完成多条并分别补记进度；**任一条 id 不存在或字段非法则整批回滚并返回 400（指明出错项）**：

\`\`\`bash
curl -sS -A "HannisHub-PA/1.0" -X POST "${base}/api/todos/batch-update" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "items": [
      {"id": "<todo_id_1>", "patch": {"done": true}, "progress_text": "已完成（补记）"},
      {"id": "<todo_id_2>", "patch": {"status": "in_progress", "priority": 3}}
    ]
  }'
\`\`\`

返回 \`{"updated": [...], "computed_as_of": "YYYY-MM-DD"}\`，顺序与传入 \`items\` 一致。

### 5. 进度记录（追加 / 编辑 / 删除）

每条进度含稳定 \`id\`、\`text\`、\`created_at\`、\`updated_at\`（ISO 8601 \`+08:00\`）：

\`\`\`bash
# 追加进度记录（可选同时传 status 或 done，遵守 done/status 不变量）
curl -sS -A "HannisHub-PA/1.0" -X POST "${base}/api/todos/<todo_id>/progress" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"text": "已完成初稿，等待评审", "status": "in_progress"}'

# 修改已有进度记录文本（返回更新后的完整待办）
curl -sS -A "HannisHub-PA/1.0" -X PATCH "${base}/api/todos/<todo_id>/progress/<progress_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"text": "已完成初稿并提交评审"}'

# 删除指定进度记录（返回更新后的完整待办）
curl -sS -A "HannisHub-PA/1.0" -X DELETE \\
  -H "Authorization: Bearer ${key}" \\
  "${base}/api/todos/<todo_id>/progress/<progress_id>"
\`\`\`

### 6. 删除待办 / 清理已完成 / 排序

\`\`\`bash
# 删除单条待办
curl -sS -A "HannisHub-PA/1.0" -X DELETE -H "Authorization: Bearer ${key}" "${base}/api/todos/<todo_id>"

# 清理已完成待办（可选传 space 或 list 限定范围）
curl -sS -A "HannisHub-PA/1.0" -X POST "${base}/api/todos/clear-completed" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"space": "<可选：分区 ID>"}'

# 手动重排待办
curl -sS -A "HannisHub-PA/1.0" -X POST "${base}/api/todos/reorder" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"ids": ["<todo_id_1>", "<todo_id_2>"]}'
\`\`\`

### 7. 分区管理

\`\`\`bash
# 获取全部分区
curl -sS -A "HannisHub-PA/1.0" -H "Authorization: Bearer ${key}" "${base}/api/todos/spaces"

# 新建分区（名称最多 12 字）
curl -sS -A "HannisHub-PA/1.0" -X POST "${base}/api/todos/spaces" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"name": "学习"}'

# 重命名分区
curl -sS -A "HannisHub-PA/1.0" -X PATCH "${base}/api/todos/spaces/<space_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"name": "个人"}'

# 重排分区
curl -sS -A "HannisHub-PA/1.0" -X POST "${base}/api/todos/spaces/reorder" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"ids": ["<space_id_1>", "<space_id_2>"]}'

# 删除分区（分区非空时需指定 move_to=<目标分区ID> 或 delete_todos=true）
curl -sS -A "HannisHub-PA/1.0" -X DELETE -H "Authorization: Bearer ${key}" \\
  "${base}/api/todos/spaces/<space_id>?move_to=<target_space_id>"
\`\`\`

## 字段规范与不变量

| 字段 | 类型 | 约束 / 说明 |
| --- | --- | --- |
| \`title\` | string | 必填，去空白后非空，\`<= 200\` 字（超长返回 400） |
| \`note\` | string | 备注，\`<= 4000\` 字，支持换行（超长返回 400） |
| \`list\` | string | 所属清单名，\`<= 24\` 字，空字符串表示未分类 |
| \`priority\` | integer | **严格整数 \`1\` / \`2\` / \`3\`**：\`3\`=P0（高）、\`2\`=P1（默认）、\`1\`=P2（低）；传 0 或越界返回 400 |
| \`status\` | string | \`not_started\` / \`in_progress\` / \`blocked\` / \`done\` |
| \`done\` | boolean | **严格不变量：\`done=true\` 当且仅当 \`status="done"\`** |
| \`due_date\` | string | 截止日期 \`YYYY-MM-DD\` 或空字符串 \`""\`（清除） |
| \`my_day\` | string | 加入「今天」的日期 \`YYYY-MM-DD\` 或空字符串 \`""\`（移出今天） |
| \`my_day_set_at\` | string \\| null | 只读，\`my_day\` 设为非空或变更时的 ISO 8601 时间（\`+08:00\`），清空 \`my_day\` 时同步清空 |
| \`space\` | string | 所属分区 ID（12 位十六进制），必须为当前账号存在的分区 |
| \`subtasks\` | array | \`[{"id": "短英文数字", "title": "...", "done": false}]\`，最多 50 项且 \`id\` 不可重复 |
| \`created_at\` / \`updated_at\` / \`completed_at\` | string \\| null | 只读，ISO 8601 带 \`+08:00\` 时区偏移；任何修改都会刷新 \`updated_at\`；\`done_at\` 为兼容别名 |
| \`is_overdue\` / \`overdue_days\` | boolean / int | 只读，未完成且 \`due_date < computed_as_of\` 时为 \`true\` 及逾期天数，否则 \`false\` / \`0\` |
| \`days_until_due\` | int \\| null | 只读，距截止天数（可为负，今天到期为 0），无 \`due_date\` 时为 \`null\` |
| \`carried_days\` | int | 只读，未完成且 \`my_day < computed_as_of\` 时的顺延天数，否则 \`0\` |
| \`computed_as_of\` | string | 只读，上述计算字段使用的基准日 \`YYYY-MM-DD\`（取 \`today\` 参数或 \`Asia/Shanghai\` 当天） |

**状态与完成态不变量规则：**
- 传 \`done: true\` 或 \`status: "done"\` -> \`done=true, status="done"\`，写入 \`completed_at\`（已有不覆盖），不自动勾选子任务。
- 传 \`done: false\` 且不传 \`status\` -> \`done=false, status="not_started"\`，清空 \`completed_at\`。
- 传 \`done: false\` 且传 \`status\`（非 \`done\`）-> \`done=false\`，设为该 \`status\`，清空 \`completed_at\`。
- 对已完成条目直接传 \`status: "not_started" | "in_progress" | "blocked"\` -> 恢复未完成并设为该 \`status\`，清空 \`completed_at\`。
- 同时传冲突的 \`done\` 与 \`status\`（如 \`done: true, status: "in_progress"\`）返回 \`400\`。
- 字段校验失败返回 \`400\`，响应体含 \`{"detail": "<field>: <原因>", "error": "<原因>", "field": "<field>"}\`。

## 操作纪律

1. **先查后改**：新建前先 \`GET /api/todos\` 确认分区 ID 与是否已有同类待办，避免重复创建。
2. **批量操作优先用 \`batch-update\`**：一次处理多条（如早报后批量标完成并补记进度）时调用 \`POST /api/todos/batch-update\`，保证原子性。
3. **进展用进度接口**：用户口述任务进展时优先用 \`POST /api/todos/{id}/progress\` 追加记录；记错时用 \`PATCH/DELETE /api/todos/{id}/progress/{progress_id}\` 修正或删除，不要覆盖 \`note\`。
4. **“今天要做”设 \`my_day\`**：用户说“今天要做 XXX”时设 \`my_day\` 为当天日期，不误设 \`due_date\`；明确说了截止日才设 \`due_date\`。
5. **周期事项手动新建**：系统不设重复规则，周期任务完成后由 agent 按需手动新建下一条。
6. **汇报直接用计算字段**：早报/逾期统计直接读 \`is_overdue\`、\`overdue_days\`、\`days_until_due\`、\`carried_days\` 与 \`computed_as_of\`，无需客户端重复计算。
7. **删除谨慎**：删除待办或清理已完成前先核对 ID；批量删除前先向用户确认。
`;
}

export function buildPaSetupPrompt(baseUrl: string, apiKey: string): string {
  const skill = buildTodoSkillMarkdown(baseUrl, apiKey);
  return `请将下面这份 HannisHub 待办管理 Skill 保存为你的技能（建议目录名 \`hannishub-todo/SKILL.md\`），以后我让你查看、添加、修改、更新进度或删除待办时，直接按这份 Skill 调用接口操作我的待办清单：\n\n\`\`\`markdown\n${skill}\`\`\``;
}
