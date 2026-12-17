# media-operation

本地优先、Agent-Native 的自媒体自动化生产与多平台运营系统：基于 **Easel 底座 + Autoloop 飞书拍板范式 + 幂等 SQLite 台账 + 可插拔发布扩展**。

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
│   ├── easel_bridge.py   # Easel/成片目录转 manifest 桥梁与定时巡检生成器
│   ├── analytics.py      # 24h/7d 数据快照归因与飞书运营复盘日报
│   ├── channels_extra.py # WordPress REST API 长文与播客 RSS 校验适配器
│   ├── bili_qr.py        # B站 TV 端扫码推飞书卡片 & 自动持久化 Cookie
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
