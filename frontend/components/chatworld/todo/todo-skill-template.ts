/** 生成供个人 PA（Agent Skills）直接使用的 HannisHub 待办 SKILL.md 与配置提示词。 */

export function normalizeBaseUrl(raw: string): string {
  return raw.trim().replace(/\/+$/, "");
}

export function buildQuickTestCommand(baseUrl: string, apiKey: string): string {
  const base = normalizeBaseUrl(baseUrl) || "http://127.0.0.1:8081";
  const key = apiKey || "<YOUR_TODO_API_KEY>";
  return `curl -sS -H "Authorization: Bearer ${key}" "${base}/api/todos"`;
}

export function buildTodoSkillMarkdown(baseUrl: string, apiKey: string): string {
  const base = normalizeBaseUrl(baseUrl) || "http://127.0.0.1:8081";
  const key = apiKey || "<YOUR_TODO_API_KEY>";

  return `---
name: hannishub-todo
description: 管理 HannisHub 工位待办（增删改查待办、管理分区、记录任务进度、更新优先级/截止日期/今天视图/子任务与执行状态）。当用户提到待办、任务清单、今天要做什么、记一条待办、更新任务进度或清理已完成任务时使用此 skill。
---

# HannisHub 待办管理 Skill

通过 HannisHub HTTP API 直接读写用户的个人待办清单（按账号隔离，与网页端 \`/todo\` 实时同步）。

## 接入配置

- **Base URL**: \`${base}\`
- **API Key**: \`${key}\`
- **认证请求头**: \`Authorization: Bearer ${key}\`（也可使用 \`X-Todo-Api-Key: ${key}\`）

> 建议在 shell 中先设置变量，避免重复粘贴：
> \`\`\`bash
> TODO_BASE="${base}"
> TODO_KEY="${key}"
> \`\`\`

## 核心操作（增删改查）

### 1. 查询待办与分区（支持筛选）

\`\`\`bash
# 查询全部分区与全部待办
curl -sS -H "Authorization: Bearer ${key}" "${base}/api/todos"

# 查询「今天」待完成（含顺延的未完成项与已逾期项，传入当天 YYYY-MM-DD）
curl -sS -H "Authorization: Bearer ${key}" "${base}/api/todos?today=$(date +%F)"

# 按分区名或分区 ID、完成状态、执行状态、优先级、关键词筛选
curl -sS -H "Authorization: Bearer ${key}" \\
  "${base}/api/todos?space=%E5%B7%A5%E4%BD%9C&done=false&status=in_progress"

# 按关键词搜索（匹配标题、备注、清单、子任务、进度记录）
curl -sS -H "Authorization: Bearer ${key}" "${base}/api/todos?q=关键词"

# 查询单条待办详情
curl -sS -H "Authorization: Bearer ${key}" "${base}/api/todos/<todo_id>"
\`\`\`

**查询参数说明（均为可选，可任意组合）：**
- \`space\`: 分区 ID 或分区名称（如 \`工作\`）
- \`done\`: \`true\` 或 \`false\`
- \`status\`: \`not_started\`（待开始）/ \`in_progress\`（进行中）/ \`blocked\`（阻塞中）
- \`list\`: 清单名称（空字符串表示未分类）
- \`priority\`: \`3\`（P0 高）/ \`2\`（P1 默认）/ \`1\`（P2 低）
- \`today\`: 当天日期 \`YYYY-MM-DD\`，筛选未完成且 \`my_day <= today\` 或 \`due_date <= today\` 的待办
- \`q\`: 关键词模糊搜索

### 2. 新建待办

\`\`\`bash
curl -sS -X POST "${base}/api/todos" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "title": "整理本周项目周报",
    "space": "<可选：分区 ID，不传则放进第一个分区>",
    "list": "项目",
    "priority": 3,
    "due_date": "2026-12-25",
    "my_day": "2026-12-20",
    "status": "not_started",
    "note": "包含进度风险与下周计划"
  }'
\`\`\`

### 3. 修改待办（部分更新）

只需传要修改的字段：

\`\`\`bash
# 切换执行状态 / 优先级 / 截止日期 / 加入今天 / 移动分区
curl -sS -X PATCH "${base}/api/todos/<todo_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "status": "in_progress",
    "priority": 3,
    "my_day": "2026-12-20"
  }'

# 标记已完成（恢复未完成传 "done": false）
curl -sS -X PATCH "${base}/api/todos/<todo_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"done": true}'

# 更新子任务（需传完整 subtasks 数组，每项含 id/title/done，最多 50 个）
curl -sS -X PATCH "${base}/api/todos/<todo_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "subtasks": [
      {"id": "sub1", "title": "汇总数据", "done": true},
      {"id": "sub2", "title": "发送邮件", "done": false}
    ]
  }'
\`\`\`

### 4. 追加进度记录（推荐用于日常进展汇报）

\`\`\`bash
# 仅追加一条进度记录
curl -sS -X POST "${base}/api/todos/<todo_id>/progress" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"text": "已完成初稿，等待评审"}'

# 追加进度并同步切换状态或直接标记完成
curl -sS -X POST "${base}/api/todos/<todo_id>/progress" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"text": "评审通过并已发布", "done": true}'
\`\`\`

### 5. 删除待办 / 清理已完成

\`\`\`bash
# 删除单条待办
curl -sS -X DELETE -H "Authorization: Bearer ${key}" "${base}/api/todos/<todo_id>"

# 清理已完成待办（可选传 space 或 list 限定范围）
curl -sS -X POST "${base}/api/todos/clear-completed" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"space": "<可选：分区 ID>"}'
\`\`\`

### 6. 分区管理

\`\`\`bash
# 获取全部分区
curl -sS -H "Authorization: Bearer ${key}" "${base}/api/todos/spaces"

# 新建分区（名称最多 12 字）
curl -sS -X POST "${base}/api/todos/spaces" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"name": "学习"}'

# 重命名分区
curl -sS -X PATCH "${base}/api/todos/spaces/<space_id>" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"name": "个人"}'

# 删除分区（分区非空时需指定 move_to=<目标分区ID> 或 delete_todos=true）
curl -sS -X DELETE -H "Authorization: Bearer ${key}" \\
  "${base}/api/todos/spaces/<space_id>?move_to=<target_space_id>"
\`\`\`

## 字段规范速查

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| \`title\` | string | 必填，最多 200 字 |
| \`note\` | string | 备注，最多 4000 字，支持换行 |
| \`list\` | string | 所属清单名，最多 24 字，空字符串表示未分类 |
| \`priority\` | integer | \`3\`=P0（高）、\`2\`=P1（默认）、\`1\`=P2（低） |
| \`status\` | string | \`not_started\`（待开始）、\`in_progress\`（进行中）、\`blocked\`（阻塞中），与 \`done\` 独立 |
| \`done\` | boolean | 是否已完成 |
| \`due_date\` | string | 截止日期 \`YYYY-MM-DD\`，空字符串表示清除 |
| \`my_day\` | string | 加入「今天」的日期 \`YYYY-MM-DD\`，空字符串表示移出今天 |
| \`space\` | string | 所属分区 ID（12 位十六进制） |
| \`subtasks\` | array | \`[{"id": "短英文数字", "title": "...", "done": false}]\`，最多 50 项 |

## PA 操作建议

1. **先查后改**：新建前先 \`GET /api/todos\` 确认分区 ID 与是否已有同类待办，避免重复创建。
2. **进展用进度接口**：用户口述“某任务推进到哪一步了”时，优先调用 \`POST /api/todos/{id}/progress\` 追加时间线记录，而不是覆盖 \`note\`。
3. **“今天要做”设 \`my_day\`**：用户说“今天要做 XXX”时设 \`my_day\` 为当天日期，不必误设 \`due_date\`；明确说了截止日才设 \`due_date\`。
4. **删除谨慎**：删除待办或清理已完成前，确认目标 ID 无误；批量删除前先向用户列出将要删除的条目。
`;
}

export function buildPaSetupPrompt(baseUrl: string, apiKey: string): string {
  const skill = buildTodoSkillMarkdown(baseUrl, apiKey);
  return `请将下面这份 HannisHub 待办管理 Skill 保存为你的技能（建议目录名 \`hannishub-todo/SKILL.md\`），以后我让你查看、添加、修改、更新进度或删除待办时，直接按这份 Skill 调用接口操作我的待办清单：\n\n\`\`\`markdown\n${skill}\`\`\``;
}
