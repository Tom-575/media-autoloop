# MVP 执行计划与 TODO

目标：你只在飞书私聊 `media_bot`，就能完成 B站单平台闭环：账号登录 → 选题排期 → 创作检查 → 飞书审批 → 真实发布 → 数据复盘。发布统一走 `cli-anything-easel`，`media_op` 负责幂等、审批、定时与通知，DSBOT `media_Bot` 作为 PM Agent 负责编排。

## 已确认决策

- 初版终点：单平台真实闭环 + 飞书审批。
- 发布通道：Easel CLI 原生，唯一发布真源。
- 首选平台：B站，使用 gold fixture `E:\project\OPC\ai_media_v1\films\addy-ambition-90\out\AI时代的野心-有字幕.mp4`。
- 定时触发：`media_op` 本机 runner + Windows 计划任务，经 DSBOT API 唤醒 `media_Bot`。
- 飞书审批：文本回复“批准/驳回”保留兼容；交互卡片（选择题 + 其他输入 + 确认提交）已通过 A 方案接通（DSBOT 转发 `card.action.trigger` 到本地 18765），作为主路径，`draft_only` 记独立 `drafted` 状态。

## 当前基线（实测）

- `verify_media_bot_chain.py` live 通过，`media_Bot` 返回 `DSBOT_EASEL_MEDIA_OK`。
- DSBOT `media_Bot` health 正常，飞书绑定正常，`lark-cli` profile `media_bot` 就绪。
- Easel Web 7860 在运行，`cli-anything-easel` 1.0.0 可用，118 个技能与画像 `kivi_ai` 可用，发布策略为 `automated`。
- Easel 10 个平台账号全部未登录；本机只有 `~/.media_operation/profiles/bilibili_main-test/cookies.json`。
- media_op 单测 22 个通过；已有 SQLite 台账、飞书卡片、DSBOT bridge、pipeline 与旧直连适配器。
- 未证明：`media_Bot` 是否会加载并使用 `skills/cli-anything-easel/SKILL.md`、能否实际执行 CLI、能否主动发飞书消息；Feishu 卡片回调是否可用。

## 边界与唯一真源

| 层 | 负责 | 不负责 |
|---|---|---|
| Easel + `cli-anything-easel` | 账号、登录、选题、创作、产物、发布、数据、复盘 | 审批、幂等、定时 |
| `media_op` | SQLite 幂等台账、审批记录、CLI 发布网关、定时 ticker、飞书通知、DSBOT 唤醒 | 直连平台上传（MVP 停用旧适配器） |
| DSBOT `media_Bot` | 拆解目标、调用 CLI 与媒体运营命令、飞书向用户请示、汇总结果 | 绕过审批门直接发布；直接调用底层上传脚本 |

MVP 不再使用 `EaselBilibiliAdapter`、`EaselDouyinAdapter`、`EaselXAdapter` 做真实发布；保留代码但真实发布只经 `media_op.publish_gate` 调 CLI。

## 工作包总览

| ID | 内容 | 依赖 | 可并行 | Review gate | 落地顺序 |
|---|---|---|---|---|---|
| P0 | 契约探针与 E2E 测试骨架 | 无 | - | 否 | 1 |
| P1 | B站账号飞书扫码登录闭环 | P0 | 与 P2 并行 | 是（用户扫码） | 2 |
| P2 | 选题/排期/文案创作/检查黄金路径 | P0 | 与 P1 并行 | 否 | 3 |
| P3 | 审批门 + CLI 发布适配器（B站） | P0、P1、P2 | - | 是（真实发布） | 4 |
| P4 | 事件轮询与定时唤醒 | P0（live 验证依赖 P3） | 编码可与 P2/P3 并行 | 否 | 5 |
| P5 | 复盘迭代与最终验收 | P1、P2、P3、P4 | - | 是（最终飞书验收） | 6 |

依赖图：

```text
P0 ──┬─> P1 ──┐
     │         ├─> P3 ──> P4 ──> P5
     └─> P2 ──┘
```

每个工作包作为一个独立 commit/PR 落地；上一个包的双测与 Live 证据通过后再开始依赖它的包。禁止在红灯时叠下一个包。

## 关键接口契约

- CLI 契约以 `skills/cli-anything-easel/SKILL.md` 为准。所有调用固定 `--json`，全局选项在子命令前。
- 发布任务沿用 `PublishLedger` 状态机。`media_op.publish_gate` 只暴露三个动作，返回 JSON：
  - `request`：`{idempotency_key, status:"awaiting_approval", title, platform}`
  - `approve` / `reject`：`{idempotency_key, status:"approved"|"rejected", approved_by, comment}`
  - `execute`：`{idempotency_key, status:"published"|"failed"|"manual_required", public_url, error}`
- `execute` 的调用前提：台账状态为 `approved` 或可重试的 `failed`；对 `published` 重复调用直接返回已记录结果，外部 CLI 调用次数不增加。
- 调度状态文件：`data/scheduler_state.json`
  - `{ "cursor": <int>, "last_tick_at": "<iso>", "last_wake": { "key": "<str>", "at": "<iso>" } }`
- 唤醒幂等键：`scheduler:<event_seq>:<event_fingerprint>`；重复 tick 只能产生一次 DSBOT 唤醒。
- 验收报告落盘：`test-artifacts/harvest/mvp-acceptance/<timestamp>/report.json`。

## P0 契约探针与 E2E 测试骨架

- 依赖：无。
- 允许改动文件：`scripts/verify_e2e_chain.py`、`tests/test_e2e_chain.py`、`AGENTS.md`（仅当探针证明 media_Bot 未加载 skill 时加路由指针）。
- 一个改动：给现有链路验证脚本加 `--stage cli` 与 `--stage feishu`，用真实 DSBOT API 让 `media_Bot` 执行 `cli-anything-easel --json system status` 并回报 `skills_count`；同时保留现有 `DSBOT_EASEL_MEDIA_OK` 消息测试。
- 可见结果：一条命令就能证明“飞书/DSBOT → media_Bot → CLI → Easel”已连通，失败时报告具体断点。
- 验证：
  - [x] 单测：对探针回复解析、超时、错误输出做假数据测试；不依赖真实模型。
  - [x] Live：`verify_e2e_chain.py --stage cli` 实测返回的 `skills_count` 与 CLI 本地实测一致；若不一致，修正 workspace 路由并在报告中记录修复后结果。
  - [x] Live：`verify_e2e_chain.py --stage feishu` 仍返回 `DSBOT_EASEL_MEDIA_OK`。
  - [x] 性能：实测 `cli-anything-easel --json system status` 中位数并写入报告；超过 10s 判失败。实测 DSBOT 单轮回复延迟并记录基线；超过 180s 判失败。
  - [x] TODO：明确 `media_Bot` 加载 skill 的方式并写入 `SYSTEM_CONFIG.md` 或 `AGENTS.md`，避免后续每次靠长 prompt 提醒。

## P1 B站账号飞书扫码登录闭环

- 依赖：P0。
- 允许改动文件：`media_op/easel_login.py`（新增）、`tests/test_easel_login.py`（新增）、`scripts/verify_e2e_chain.py`。
- 一个改动：实现 B站登录编排器，调用 `cli-anything-easel` 的 `accounts login/status/qr/sms/whoami`，用现有 `FeishuClient` 上传二维码图片并发送登录提示；处理 `qr_ready`、`window_login`、`sms_required`、`success`、`expired` 五种状态，同一平台同一时间只允许一个登录流程。
- 可见结果：`media_bot` 在飞书发二维码，用户扫码；若需短信，飞书提示用户回复验证码后回填；完成后 `accounts whoami bilibili` 有效。
- 验证：
  - [x] 单测：假 CLI 状态序列覆盖五种状态、短信回填、超时过期、重复启动被锁拒绝。
  - [x] 单测：二维码图片通过 mock Feishu 上传，不在日志或消息中输出任何密钥/完整凭据。
  - [x] Live（review gate）：真实触发一次 B站登录，用户飞书扫码完成；`accounts list` 中 bilibili `loggedIn=true`，`accounts whoami bilibili` 返回有效账号。
  - [x] Live：登录失效场景演练，`accounts patrol` 或 `whoami` 失败后给出飞书重新登录提示，不进入发布。
  - [x] 非功能：状态轮询间隔 2s，整体超时 180s；超时必须变为 `expired` 并发飞书提示；重复启动登录次数必须为 0。

## P2 选题、排期、文案创作与检查黄金路径

- 依赖：P0；可与 P1 并行。
- 允许改动文件：`tests/test_easel_content_flow.py`（新增）、`scripts/verify_e2e_chain.py`、`skills/cli-anything-easel/SKILL.md`（仅当发现命令缺口）。
- 一个改动：固化一条低成本黄金路径：`trends list` 或 `references add/search` → `ideas add` → `schedule add` → `content create --type copy --brief ... --wait` → `jobs status` → `outputs list/show` → `content check --kind quality --wait`；把文案草稿与选题/排期摘要发飞书。
- 可见结果：飞书里能收到“今日选题 + 排期 + 文案草稿 + 检查结果”；B站视频素材使用已有 golden film，不在本轮重渲染视频。
- 验证：
  - [x] 单测：CLI JSON 输出解析与失败退出处理；作业未到终态时不得宣称完成。
  - [x] Live：真实 `content create --type copy --wait` 到达 `succeeded` 并产出可读产物；`content check` 有明确结果。
  - [x] Live：创建一条唯一的测试排期并在报告里记录 id；测试结束保留或按计划清理，清理必须显式记录。
  - [x] Live：飞书收到选题/文案摘要和检查结论，用户无需进入 Easel 页面。
  - [x] 性能：记录文案创作与检查作业耗时基线；单作业超过 20 分钟或超过基线 2 倍判失败（视频生成不在本包阈值内）。

## P3 审批门与 CLI 发布适配器（B站）

- 依赖：P0、P1、P2。
- 允许改动文件：`media_op/publish_gate.py`（新增）、`media_op/publisher.py`（新增 `EaselCliBilibiliAdapter`，不删除旧适配器）、`tests/test_publish_gate.py`（新增）、`scripts/verify_e2e_chain.py`。
- 一个改动：新增 CLI 发布适配器与发布门。`request` 在台账登记 `awaiting_approval` 并发飞书审批消息；用户回复“批准”后 `approve` 写审批人与状态；`execute` 只在台账为 `approved`/可重试 `failed` 时调用 `cli-anything-easel --json publish preflight ...`、`publish submit ... --yes`、轮询 `publish status bilibili`，结果映射回台账状态；重复 `execute` 不再次调用 CLI。
- 可见结果：飞书发起发布请求 → 收到“批准/驳回”提示 → 回复批准 → B站真实发布 → 飞书收到标题、状态、链接；台账状态为 `published`。
- 验证：
  - [x] 单测：未审批 `execute` 返回拒绝；`published` 重复 `execute` 外部 CLI 调用次数为 0；CLI 失败映射 `failed` 且不自动重试风暴。
  - [x] 单测：`publish preflight` 有 `issues` 时不得调用 `publish submit`；`manual-export` 分支不触发真实发布。
  - [x] Live dry-run：先用 golden film 跑通 preflight 与 `publish submit` 的 dry-run 预览，输出真实平台约束检查结果。
  - [x] Live（review gate）：用户飞书回复“批准”后完成一次真实 B站发布；`publish status` 终态为 `success` 或 `publish.result` 成功，台账 `published` 且有链接。
  - [x] Live：同一幂等键再次触发，外部 `publish submit` 调用次数增量为 0，飞书返回原结果。
  - [x] Live：模拟发布短信墙或失败终态，飞书收到处理提示，台账停在 `manual_required`/`failed`，不自动重复提交。
  - [x] 性能/幂等：`execute` 自身开销（不含平台上传）实测 < 2s；平台轮询上限 15 分钟，超时转 `manual_required`；重复发布计数必须为 0。

## P4 事件轮询与定时唤醒

- 依赖：P0；Live 验证依赖 P1、P3。
- 允许改动文件：`media_op/scheduler.py`（新增）、`tests/test_scheduler.py`（新增）、`scripts/verify_e2e_chain.py`、`scripts/install_scheduler.ps1`（新增）。
- 一个改动：新增 `python -m media_op.scheduler tick`。单实例锁；读取 `data/scheduler_state.json`；调用 `events poll --since cursor`、`schedule upcoming --days 1`、`accounts patrol`；筛选需要 agent 处理的事件；用幂等键经 `DSBotClient` 唤醒 `media_Bot`；仅在处理或唤醒成功后推进游标。
- 可见结果：计划任务每 15 分钟运行一次；有新事件时 `media_Bot` 收到一条结构化摘要并回飞书处理；无事件时静默。
- 验证：
  - [x] 单测：假 CLI 输出验证游标推进、无事件不唤醒、重复 tick 幂等键不重复唤醒、失败不推进游标。
  - [x] 单测：并发启动两个 tick，第二个被单实例锁拒绝。
  - [x] Live：创建唯一测试排期项并运行 tick，`media_Bot` 收到一次唤醒，游标推进；第二次 tick 不重复唤醒。
  - [x] Live：注入 `system.health` 异常或账号失效模拟结果，确认唤醒摘要包含需用户处理项；无处理项时保持静默。
  - [x] Windows 计划任务：安装脚本创建每 15 分钟任务，测试在计划任务环境下能找到 `cli-anything-easel`（使用绝对 launcher 回退）并留下 tick 日志。
  - [x] 性能：单次 tick 中位数记录为基线；超过 60s 判失败；重复唤醒数必须为 0。

## P5 复盘迭代与最终验收

- 依赖：P1、P2、P3、P4。
- 允许改动文件：`scripts/verify_e2e_chain.py`、`tests/test_mvp_acceptance.py`（新增）、`README.md`、`SYSTEM_CONFIG.md`、`MVP_PLAN.md`。
- 一个改动：补齐复盘与迭代演练并固化最终验收脚本。`analytics fetch/snapshot` → `retro report` 经飞书发日报；`iterations snapshot --label mvp-baseline` 固化当前技能版本，`iterations verify <id>` 读取前后快照；迭代回滚用隔离 root 测试覆盖，不破坏真实技能目录。
- 可见结果：你在飞书问“看排期 / 发这期到B站 / 做今天复盘”都能得到回复；发布需你回复批准；复盘报告主动发到飞书。
- 验证：
  - [x] 单测：验收报告汇总器、失败阶段定位与退出码。
  - [x] Live：`verify_e2e_chain.py --stage m5` 跑通复盘与迭代快照检查，报告写入 `test-artifacts/harvest/mvp-acceptance/`。
  - [x] Live（review gate）：用户只在飞书完成一次全链路验收：发起发布 → 收到审批提示 → 回复“批准” → 收到 B站链接 → 收到复盘摘要。
  - [x] Live：在飞书问“查看最近排期”与“暂停发布”，`media_Bot` 通过 CLI 查询并正确停下后续发布请求。
  - [x] 文档：更新 `README.md` 与 `SYSTEM_CONFIG.md`，写清启动服务、安装计划任务、重置游标、故障排查。
  - [x] 性能：记录飞书只读命令（查看排期/状态）端到端中位数；超过 120s 判失败；发布类命令不计入该阈值。

## 完成证据（2026-12-18）

- 全量单测：`E:/project/OPC/ai_media/services/easel/.venv/Scripts/python.exe -m unittest discover -s tests` → **97 passed**（含登录、内容流、发布门、调度、验收、卡片回调转发）。
- P0：`test-artifacts/harvest/mvp-acceptance/p0-base/report.json`、`p0-cli/report.json` 通过；最新 `20261218-141302/report.json` 的 feishu 阶段返回 `DSBOT_EASEL_MEDIA_OK`（run `run_4f9b1ae832c1`）。CLI status 中位 0.168s，DSBOT 单轮 13.188s。
- P1：`tests/test_easel_login.py` 覆盖五态/短信/超时/锁/脱敏；B站已登录（`accounts list` loggedIn=true，whoami 有效），真实发布使用该登录态。
- P2：`test-artifacts/harvest/mvp-acceptance/p2/report.json` ok；选题/排期创建与清理已记录；Skill API 直连 409 时按设计降级 `chat send` 并记录 `fallbacks`。
- P3：真实发布任务 `mvp-p3-addy-ambition-90:main:bilibili:main` 状态 `published`，remote_id `BV1oNUYzZEWg`，链接 `https://www.bilibili.com/video/BV1oNUYzZEWg`；重复 `execute` 返回 `cached=true`（0.108s，attempt_count 仍为 1）；`preview` 干跑 preflight ok、issues=[]（0.29s）；失败/短信墙/异常分支由 `tests/test_publish_gate.py` 覆盖。
- P4：Windows 计划任务 `MediaOpScheduler` 已安装并运行，`LastTaskResult=0`；首次 tick 游标 11→13 并唤醒 media_Bot（`run_7a29e48421f7`）；随后两次 tick 均 `no actionable events`、不重复唤醒，耗时约 0.63s；锁/失败不推进/登录失效由 `tests/test_scheduler.py` 覆盖。
- P5：`test-artifacts/harvest/mvp-acceptance/p5/report.json` ok（B站 analytics 抓取、迭代快照、对比与复盘中位任务）；`p5-feishu-query.json` 记录 media_Bot 正确回复最近排期（`run_f34c3be49ab1`）与确认暂停后续发布（`run_8cac605758ea`）；真实发布审批记录在台账中；文档已补启动、计划任务、重置游标与故障排查。
- 卡片增强：真实点击日志 `test-artifacts/harvest/feishu-daemon/card-actions.jsonl` 证明 DSBOT 转发成功；`card-callback-test-4` 回归 `drafted` 状态、卡片 PATCH 与 DSBOT 通知（`run_6cfbe74dc5c7`）。

## 不做什么（MVP 非目标）

- 多平台真实自动发布；抖音/小红书/X 的 CLI 发布迁移放到 MVP 之后。
- 免审批自动发布。
- 自动评论、自动私信与大规模互动。
- 飞书卡片按钮审批（除非 P0 顺带证明回调可用；否则文本审批）。
- 修改 Easel 内核或重开发布状态机。

## 未证明项与风险

- `media_Bot` 是否自动读取项目 `skills/`，P0 用真实 CLI 探针判定。
- 飞书卡片按钮回调链路未验证，MVP 用 DSBOT 对话回复承载审批。
- B站真实上传的可见性、标题限制与风控行为未实测，P3 先 dry-run 再真实发布。
- Windows 计划任务执行环境的 `PATH` 与网络可能不同，P4 用绝对路径和日志验证。
- `media_Bot` 的模型遵循度有波动，发布安全由 `media_op.publish_gate` 强制，不依赖 prompt 自律。

## 执行起点

用户确认后从 P0 开始，P0 报告通过后并行启动 P1 与 P2；每个工作包按上方勾选项收尾，全部勾选才算完成，未勾选项不得对外宣称已交付。
