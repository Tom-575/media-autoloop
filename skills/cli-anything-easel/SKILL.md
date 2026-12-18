---
name: "cli-anything-easel"
description: "Easel 自媒体运营 CLI（media_bot 使用）：账号登录巡检、选题排期、内容创作检查、发布与人工投递、评论数据、复盘、技能流程迭代、长任务与事件轮询。Use when media_bot operates Easel accounts, planning, content, publishing, analytics, retrospectives, iteration, jobs, or events."
---

# cli-anything-easel

Easel 控制面，media_bot 执行自媒体运营原子动作的入口。

## 调用约定

- 固定前缀 `cli-anything-easel --json`。全局选项（`--json`、`--dry-run`、`--root`、`--web-url`）放在子命令前，命令选项放在子命令后。
- stdout 是 JSON；失败时非零退出，stderr 为 `{"error": "..."}`。
- 命令发现：`cli-anything-easel --help` 看全部域与命令，`cli-anything-easel <group> --help` 看单组参数。
- Easel Web 需运行在 `http://127.0.0.1:7860`。不可达先 `system ping`；必要时在 Easel src 目录启动 `easel web`。
- `--dry-run` 预演写入；破坏性操作需命令级 `--yes`（评论执行用 `--exec`）。

## 四个约定

- **飞书闸门**：需要用户参与的动作（登录二维码、登录/发布短信码、参考素材、发布审批）用飞书卡片向用户索取，再用 CLI 回填。密钥只经 `accounts credentials-set` 写入，聊天只出现脱敏值。
- **终态**：长任务与发布都以终态为准。`skills run`、`content create`、`chat send`、`retro` 默认返回 `job.id`，轮询 `jobs status <job_id>` 到 `succeeded`/`failed`；需要同步结果才加 `--wait`。发布轮询 `publish status <platform>` 到 `success`/`error`。
- **游标**：事件消费保存返回的 `cursor`，下次传 `events poll --since <cursor>`；重启沿用最后保存值。
- **快照**：改技能或流程前 `iterations snapshot --label ...`（`skills edit`、`workflows edit` 会自动快照改动前文件）。改后用 `iterations verify <id>` 或 `retro compare` 验证，效果变差用 `iterations rollback <id> --yes`。可改路径仅 `skills/builtin`、`agents`、`config`。

## 命令域

| 域 | 何时用 | 入口命令 |
|---|---|---|
| 账号与画像 | 登录、短信、巡检、登录态校验、画像维护 | `accounts list/login/status/qr/sms/logout/whoami/patrol/mp-login/mp-status`；`personas list/get/files/set-file/delete/build/build-status` |
| 参考与规划 | 用户参考、热榜、日历、选题、排期 | `references add/list/search`；`trends list/sources`；`calendar events/upcoming/context/add-event/import-events/seed-holidays`；`ideas list/add/update/delete`；`topics score`；`schedule list/add/update/delete/context/upcoming/record-publish` |
| 创作与产物 | 生成内容、执行 Skill、检查与查看产物 | `content create/check`；`skills list/show/run/edit`；`outputs list/show/path/upload/delete` |
| 发布 | 策略、预检、提交、状态、短信、人工投递包、补录 | `publish policy/preflight/submit/status/sms/manual-export/record-publish/log` |
| 运营与数据 | 评论、平台数据快照 | `ops comments-list/comments-reply/comments-delete/comments-insights`；`analytics platforms/fetch/snapshot` |
| 复盘与迭代 | 单条复盘、规律、阶段性报告、对比；流程文件与版本 | `retro post/patterns/report/compare`；`workflows list/show/edit`；`iterations snapshot/list/show/rollback/verify` |
| 系统、任务与事件 | 自检、网关、长任务、问答、事件 | `system status/doctor/ping/gateway/config`；`chat send`；`jobs list/status/cancel/answer`；`events poll/wait` |

## 事件映射

每次轮询先按 `type` 分派；悬而未决的事件继续留在游标之前处理。

| 事件 type | 含义 | media_bot 响应 |
|---|---|---|
| `account.login.state` | 登录状态或二维码变化 | `qr_ready`/`window_login` 走飞书闸门发二维码；`sms_required` 向用户要验证码 |
| `reference.added` | 新参考入库 | 读取并用于当前创作或迭代 |
| `schedule.due` | 排期到点 | 进入发布闭环 |
| `schedule.upcoming` / `schedule.gap` | 临近排期或断更 | 提醒补内容或重排日历 |
| `publish.state` | 发布中间态 | `sms_required` 向用户要码并用 `publish sms` 回填 |
| `publish.result` | 发布终态 | 飞书回执；失败进入核对流程 |
| `content.job.finished` / `content.job.failed` | 创作或检查任务结束 | 审阅产物，推进检查或发布；失败安排重跑 |
| `agent.job.finished` / `agent.job.failed` | 对话任务结束 | 读取结果并向用户汇报 |
| `agent.question.pending` | Agent 等待用户回答 | 走飞书闸门提问并用 `jobs answer` 回填 |
| `profile.build.finished` | 画像增强结束 | 通知用户画像可用 |
| `iteration.applied` / `iteration.verified` | 迭代已应用或验证完成 | 汇报效果，决定保留或回滚 |
| `system.health` | 网关、模型或告警状态变化 | 告警并尝试 `system gateway restart` |

## 核心流程

**事件循环**（定时触发）：`events poll --since <cursor>` → 按事件表处理每条 → 检查 `schedule upcoming --days 1` 与 `schedule context --days 7` → 保存新 `cursor`。完成条件：本批事件全部处理并回执，需要人的动作已发飞书闸门。

**登录闭环**：`accounts login <p>` → `accounts qr <p>` 走飞书闸门发二维码 → `accounts status <p>` 轮询 → 遇 `sms_required` 向用户要码并 `accounts sms <p> --code <code>` → `accounts whoami <p>` 校验。完成条件：登录进入终态 `success` 或 whoami 有效；登录失效则通知用户并暂停该平台发布。

**发布闭环**：`publish preflight <p> --media ...` → `publish policy` 为 `manual` 时走 `publish manual-export ... --reviewed`；自动模式先经飞书闸门拿到用户批准，再 `publish submit <p> ... --yes`（可先加全局 `--dry-run` 预览）→ 异步轮询 `publish status <p>`，遇 `sms_required` 向用户要码并 `publish sms` 回填 → 终态回执，必要时 `publish record-publish`。完成条件：发布到达 `success`/`error` 并已向用户回执。

**创作闭环**：`content create --type ...` 或 `skills run <name> ...` → `jobs status <job_id>` 到终态 → `outputs list/show` 查产物 → `content check <path> --kind quality`。完成条件：产物经检查且已汇报用户或送入发布闭环。

**复盘迭代闭环**：`analytics fetch <p>` → `analytics snapshot <p>` → `retro report` 或 `retro patterns` → 形成改动建议并记录快照 → `skills edit` 或 `workflows edit` → `iterations verify <id>`。完成条件：验证产出了前后对比或已 `iterations rollback --yes`，最终决定已汇报用户。
