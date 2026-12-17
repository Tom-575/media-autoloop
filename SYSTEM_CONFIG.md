# Easel · agent_autoloop · 飞书 Bot 配置与关系手册

## 1. 三者职责与协同关系

```text
[1 个本地统一调度服务（agent_autoloop / media_op）]
   ├── 项目 A：media_operation ──▶ 专属飞书 media_bot (cli_aba9e0fac1f81d0d) ──▶ 你（飞书批阅 / 收链接）
   │        └── 桥接 Easel：选题生产 · kivi_ai 画像 · Boss 工作台(:18999) · 3 平台分发 + 归因
   └── 项目 B：auto_xianyu    ──▶ 专属飞书 xianyu_bot (待建独立 App ID)    ──▶ 你（闲鱼审批 / 告警）
```

| 组件 | 核心定位 | 负责什么 | 不负责什么 |
| :--- | :--- | :--- | :--- |
| **Easel** | **内容大脑 + Boss 看板** | 热点发现、6 维画像（`kivi_ai`）、文案/成片生产、Web 看板（`18999` 端口）、平台发布脚本 | 不做多项目全局路由；本身无跨重启幂等锁 |
| **agent_autoloop / `media_op`** | **确定性调度内核** | 幂等防重发（SQLite 唯一键）、状态机、事件/回调路由、多项目→多 Bot 隔离 | 不直接代替大模型写稿，不共用项目业务库 |
| **飞书 Bot（一项目一 Bot）** | **人机交互通道** | 卡片 2.0 选择题拍板、扫码二维码投递、发布成功链接回执、多维表格状态同步 | 每个项目独立 `App ID`，互相绝不串消息 |

> **关键机制**：飞书只限制**同一个 `App ID`** 不能同时开两条长连接；不同项目的 Bot（`media_bot` 与 `xianyu_bot`）可在同一个本地服务进程内各自维护一条 `wss://` 长连接。

---

## 2. 配置文件与关键路径清单

| 模块 | 文件 / 路径 | 关键配置项 |
| :--- | :--- | :--- |
| **Easel 模型大脑** | `E:\project\OPC\ai_media\services\easel\src\.env` | `EASEL_CHAT_TRANSPORT=api`、`EASEL_DIRECT_API_BASE_URL`、`EASEL_DIRECT_API_MODEL=deepseek-v4.1-flash`、`EASEL_DIRECT_API_KEY` |
| **Easel 账号画像** | `E:\project\OPC\ai_media\services\easel\src\profiles\kivi_ai\` | `identity / audience / style / platforms / preferences / memory` |
| **media_bot 凭据** | `E:\project\OPC\media_operation\.env` | `FEISHU_APP_ID=cli_aba9e0fac1f81d0d`、`FEISHU_RECEIVE_ID`（`union_id`）、`FEISHU_BITABLE_APP_TOKEN` |
| **多项目 Bot 路由** | `E:\project\OPC\media_operation\projects.example.json` | 映射 `media_operation` 与 `auto_xianyu` 各自的 `workspace` 与独立飞书环境变量 |
| **持久化登录凭证** | `C:\Users\Administrator\.media_operation\profiles\` | 如 `bilibili_main-test\cookies.json`；在线台账见[飞书多维表格](https://ucnfz3bnggu6.feishu.cn/base/Hm3ObG1pKa7LmzsQ8macr2u5npc) |

---

## 3. 常用运行与验证命令

```powershell
# 1. 一键巡检 Cookie + 校验飞书长连接 + 拉起 Easel Boss 工作台 (http://127.0.0.1:18999/)
powershell -ExecutionPolicy Bypass -File E:\project\OPC\media_operation\scripts\start_media_bot.ps1

# 2. 跑通成片目录的端到端适配分发（加 --dry-run 预览，去掉则实发）
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe -m media_op.pipeline --project-dir "E:\project\OPC\ai_media_v1\films\addy-ambition-90" --dry-run

# 3. 运行全量单元测试（当前 18/18 通过）
E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
