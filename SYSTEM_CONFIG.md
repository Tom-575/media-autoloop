# Easel · media_op · 飞书 `media_bot` 配置与关系手册

## 1. 三者职责与协同关系

```text
[Easel (内容大脑 + Boss 工作台 :18999)]
        │  产出成片 / 文案 / 画像 (kivi_ai)
        ▼
[media_op (本地确定性调度与发布内核)]
        │  幂等台账 (SQLite) · 平台适配器 (B站/抖音/X/WP/RSS) · 24h/7d 复盘
        ▼
[飞书 media_bot (cli_aba9e0fac1f81d0d)] ──▶ 你（飞书批阅卡片 / 扫码二维码 / 收链接 / 多维表格）
```

| 组件 | 核心定位 | 负责什么 |
| :--- | :--- | :--- |
| **Easel** | **内容大脑 + Boss 看板** | 热点发现、6 维画像（`kivi_ai`）、文案/成片生产、Web 看板（`18999` 端口）、平台发布脚本 |
| **`media_op`** | **确定性调度内核** | 幂等防重发（SQLite 唯一键）、状态机、多平台适配器、24h/7d 数据归因 |
| **DSbot `media_Bot`** | **PM Bot 运行层** | 接收 `media_op` External API 事件；用户飞书消息经 DSbot IM 进入该 Bot；工作目录为 `media_operation` |
| **飞书 `media_bot`** | **人机交互通道** | 卡片 2.0 批阅、扫码二维码投递、发布链接回执、飞书多维表格同步、与 DSbot IM 长连接互通 |

### DSbot 接入（media_Bot）

- DSbot Web：`http://127.0.0.1:3080`，数据目录 `E:\DEV\DSH\.dsh`，External API 监听 `http://127.0.0.1:17830`。
- Bot：`media_Bot`（`session-3b441b0f-c5c0-4188-913b-f0e28c4336f9`），模型 `hncodeai/deepseek-v4.1-flash`，工作目录 `E:\project\OPC\media_operation`。
- IM 连接：`im_3b083944`，飞书应用 `cli_aba9e0fac1f81d0d`（`media_bot`），已预配对 TOM（`ou_acff756ccfa45674f6b813d89d26f477`）并绑定私聊 `oc_c54b472793865638a43aedc8db5897ef`。
- `media_op` 通过 `.env` 中的 `DS_BOT_API_ENDPOINT` / `DS_BOT_MEDIA_BOT_ID` / `DS_BOT_API_TOKEN` 调用 External API；令牌作用域为 `read,message`，目标白名单仅含 `media_Bot`。
- 主动发飞书通知：Bot 内可执行 `lark-cli --profile media_bot im +messages-send --chat-id $FEISHU_MEDIA_CHAT_ID --text "..."`。

---

## 2. 配置文件与关键路径清单

| 模块 | 文件 / 路径 | 关键配置项 |
| :--- | :--- | :--- |
| **Easel 模型大脑** | `E:\project\OPC\ai_media\services\easel\src\.env` | `EASEL_CHAT_TRANSPORT=api`、`EASEL_DIRECT_API_BASE_URL`、`EASEL_DIRECT_API_MODEL=deepseek-v4.1-flash`、`EASEL_DIRECT_API_KEY` |
| **Easel 账号画像** | `E:\project\OPC\ai_media\services\easel\src\profiles\kivi_ai\` | `identity / audience / style / platforms / preferences / memory` |
| **`media_bot` 凭据** | `E:\project\OPC\media_operation\.env` | `FEISHU_APP_ID=cli_aba9e0fac1f81d0d`、`FEISHU_RECEIVE_ID`（`union_id`）、`FEISHU_BITABLE_APP_TOKEN` |
| **持久化登录凭证** | `C:\Users\Administrator\.media_operation\profiles\` | 如 `bilibili_main-test\cookies.json`；在线台账见[飞书多维表格](https://ucnfz3bnggu6.feishu.cn/base/Hm3ObG1pKa7LmzsQ8macr2u5npc) |

---

## 3. 常用运行与验证命令

```powershell
# 1. 一键巡检 Cookie + 校验飞书长连接 + 拉起 Easel Boss 工作台 (http://127.0.0.1:18999/)
powershell -ExecutionPolicy Bypass -File E:\project\OPC\media_operation\scripts\start_media_bot.ps1

# 2. 跑通成片目录的端到端适配分发（加 --dry-run 预览，去掉则实发）
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe -m media_op.pipeline --project-dir "E:\project\OPC\ai_media_v1\films\addy-ambition-90" --dry-run

# 3. 运行全量单元测试
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 4. 验证 Easel <-> DSbot(media_Bot) <-> 飞书(media_bot) 全链路（真实 API + 状态 + lark-cli）
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe scripts\verify_media_bot_chain.py

# 5. MVP 端到端探针：base / cli / feishu / content / m5
python scripts\verify_e2e_chain.py --stage base

# 6. 发布审批门（SQLite 台账，建议使用系统 python）
python -m media_op.publish_gate status "<idempotency_key>"

# 7. 定时巡检 + Windows 计划任务（每 15 分钟）
python -m media_op.scheduler --state-dir data tick
powershell -ExecutionPolicy Bypass -File scripts\install_scheduler.ps1
```

## 4. MVP 运行边界

- 发布唯一真源：`cli-anything-easel`；`media_op.publish_gate` 负责审批记录、台账幂等与结果通知，旧直连适配器 MVP 停用。
- 当前 Easel 为 API 直连模式（`transport=api`），Skill 调用返回 409；内容生成与复盘自动降级 `chat send`。
- 统一上报：所有用户可见消息（登录二维码/结果、发布审批、发布结果、流水线结果）统一经 `media_op.dsbot_bridge.DSBotReporter` 提交 DSbot `media_Bot`，由 DSbot 决定是否上报飞书；`media_op` 不再直连飞书发消息。`feishu_daemon` 仅保留卡片回调接收与原地更新。
- 登录回调：`media_op.easel_login --env .env watch --interval 3` 常驻轮询进行中的登录，状态变化即上报 DSbot。`scripts/start_media_bot.ps1` 会自动拉起。
- 账号登录：`media_op.easel_login` 通过 DSbot 上报二维码/短信/结果；当前 B站、抖音、小红书、快手、视频号已登录（whoami 有效）。
- 卡片回调：DSBOT 长连接接收 `card.action.trigger` → 转发本地 `http://127.0.0.1:18765/feishu/card-action` → `media_op.feishu_daemon` 写台账、PATCH 卡片、DSBot API 通知 media_Bot。DSBOT 侧补丁在 `E:\DEV\DSH\.dsh\profiles\web\node_modules\ds-bot\src\host\im\index.js`，备份 `.mediaop-bak`，改后需重启 `dsh web --port 3080 --no-open`。
- 定时状态：`data/scheduler_state.json`（游标、上次唤醒、登录平台集合）；首次 tick 只建基线不唤醒。
- 报告与日志：`test-artifacts/harvest/mvp-acceptance/`、`test-artifacts/harvest/scheduler/tick.log`。
- 故障排查：卡片点击无反馈先查 18765 与 `test-artifacts/harvest/feishu-daemon/card-actions.jsonl`；定时异常查 `MediaOpScheduler` 计划任务和 tick 日志。
- 重置游标：停用计划任务后清空 `data/scheduler_state.json`（写 `{}`），再跑一次 `python -m media_op.scheduler --state-dir data tick` 建基线；首次 tick 不唤醒。
