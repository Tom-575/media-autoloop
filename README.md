# media-operation

本地优先、Agent-Native 的自媒体自动化生产与多平台运营系统：基于 **Easel 底座 + 飞书 Bot 拍板 + 幂等 SQLite 台账 + 可插拔发布扩展**。

## 核心架构

参见 [自媒体自动化生产与运营方案设计.md](./自媒体自动化生产与运营方案设计.md) 与 [架构图](./media_operation_architecture.svg)。

## 目录结构

```text
media_operation/
├── media_op/
│   ├── ledger.py         # SQLite 幂等发布台账与状态机（防重发核心）
│   ├── feishu_card.py    # 飞书卡片 2.0 批阅构建、发送、传图与回调校验
│   ├── feishu_daemon.py  # 单实例飞书事件/卡片回调路由与本地服务
│   ├── publisher.py      # 可插拔渠道适配器（B站/抖音/X）与发布编排器
│   ├── autopilot.py      # 规则驱动的多平台自动分发与 Cookie 巡检
│   ├── pipeline.py       # 一键端到端流水线（成片 → 分发 → 复盘快照）
│   ├── dsbot_bridge.py   # Easel/media_op <-> DSbot(media_Bot) External API 客户端
│   ├── easel_bridge.py   # Easel/成片目录转 manifest 桥梁与定时巡检生成器
│   ├── easel_cli.py      # cli-anything-easel 子进程 JSON 桥接
│   ├── easel_login.py    # Easel 账号登录 + DSbot 二维码/短信/结果上报 + watch 监听
│   ├── publish_gate.py   # 审批门 + 幂等台账 + Easel CLI 发布网关
│   ├── scheduler.py      # events poll / 排期 / 账号巡检 -> DSBOT 唤醒
│   ├── analytics.py      # 24h/7d 数据快照归因与飞书运营复盘日报
│   ├── channels_extra.py # WordPress REST API 长文与播客 RSS 校验适配器
│   ├── bili_qr.py        # B站 TV 端扫码经 DSbot 上报 & 自动持久化 Cookie
│   └── accounts.py       # 平台持久化账号台账 & 飞书多维表格同步
├── tests/
│   └── test_ledger_and_feishu.py
├── .env.example          # 飞书应用凭据模板（禁止提交 .env）
├── accounts.md           # 账号与持久化 Profile 镜像清单
└── pyproject.toml
```

## 快速开始

1. 复制 `.env.example` 为 `.env` 并填入飞书自建应用凭据。
2. 运行单元测试（验证 3 次重复触发 0 重发与飞书卡片校验）：

```powershell
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

3. 干跑测试飞书批阅卡片输出：

```powershell
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe -m media_op.feishu_card --dry-run
```

4. 验证 Easel <-> DSbot(`media_Bot`) <-> 飞书(`media_bot`) 链路（需 DSbot Web 已启动）：

```powershell
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe scripts\verify_media_bot_chain.py
```

## MVP：B站单平台飞书闭环

范围与验收见 [MVP_PLAN.md](./MVP_PLAN.md)。

```powershell
# 1. 端到端探针（base / cli / feishu / content / m5，可单独指定）
python scripts\verify_e2e_chain.py --stage base
python scripts\verify_e2e_chain.py --stage content
python scripts\verify_e2e_chain.py --stage m5

# 2. B站登录：飞书收二维码，扫码完成后校验
python -m media_op.easel_login login bilibili
python -m media_op.easel_login verify bilibili

# 3. 发布审批门：request 发飞书审批卡，用户回复后 approve + execute
python -m media_op.publish_gate request --content-id mvp-p3-addy-ambition-90 --platform bilibili --account-id main --title "标题" --media "E:\project\OPC\ai_media_v1\films\addy-ambition-90\out\AI时代的野心-有字幕.mp4" --description "描述" --tags "AI,Agent"
python -m media_op.publish_gate execute "<idempotency_key>" --dry-run
python -m media_op.publish_gate approve "<idempotency_key>" --by "<user_open_id>"
python -m media_op.publish_gate execute "<idempotency_key>"

# 4. 定时巡检：首次 tick 建基线，之后有新事件才唤醒 media_Bot
python -m media_op.scheduler --state-dir data tick
powershell -ExecutionPolicy Bypass -File scripts\install_scheduler.ps1
```

说明：当前 Easel 运行在 API 直连模式，`content create`、`content check`、`retro report` 等 Skill 调用会返回 409；`verify_e2e_chain.py` 会自动降级为 `chat send` 并记录 `fallbacks`。B站真实发布统一走 `cli-anything-easel`，旧直连适配器保留但 MVP 不使用。

### 审核卡片回调链路（A 方案）

1. `media_op.publish_gate request` 通过 DSbot 上报交互审批卡片（单选 `choice` + 自定义输入 `other` + 确认提交按钮），由 `media_Bot` 报到飞书，卡片绑定真实台账任务与幂等键。
2. 飞书 `card.action.trigger` 事件由 DSBOT 唯一长连接接收；DSBOT 的 `ds-bot` IM 处理器把 `media_*` / 带 `idempotency_key` 的卡片动作 POST 到本地 `http://127.0.0.1:18765/feishu/card-action`（可用环境变量 `MEDIA_OP_CARD_CALLBACK_URL` 覆盖）。
3. 本地 `media_op.feishu_daemon` 更新台账、PATCH 卡片为“已批阅”，再经 DSBot API 通知 `media_Bot` 继续后续流程（批准后由 media_Bot 调 `publish_gate execute`，不自动重复发布）。
4. 启动：`python -m media_op.feishu_daemon --env .env`；`start_media_bot.ps1` 会自动拉起。DSBOT 侧补丁位于 profile `ds-bot/src/host/im/index.js`，原文件备份为 `index.js.mediaop-bak`，重启 DSBOT 后生效。

### 故障排查与重置

- 查看服务：`http://127.0.0.1:18765/health`、`http://127.0.0.1:7860/api/status`、DSBOT `health()`。
- 卡片点击无反馈：确认 18765 在监听、DSBOT 已加载 `ds-bot` 转发补丁并重启，查看 `test-artifacts/harvest/feishu-daemon/card-actions.jsonl`。
- 重置调度游标：停止 `MediaOpScheduler` 计划任务，删除或改写 `data/scheduler_state.json`（清空为 `{}`），再执行一次 `python -m media_op.scheduler --state-dir data tick` 建基线；日志见 `test-artifacts/harvest/scheduler/tick.log`。
- 停止/启动计划任务：`schtasks /Change /TN MediaOpScheduler /DISABLE` 与 `/ENABLE`；卸载：`powershell -ExecutionPolicy Bypass -File scripts\install_scheduler.ps1 -Unregister`。
- 发布卡执行失败：先 `python -m media_op.publish_gate status "<key>"` 看台账；`manual_required` 或平台侧结果不明时先人工核对，不要直接重试。
