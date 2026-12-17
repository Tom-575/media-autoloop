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
| **飞书 `media_bot`** | **人机交互通道** | 卡片 2.0 批阅、扫码二维码投递、发布链接回执、飞书多维表格同步 |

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
```
