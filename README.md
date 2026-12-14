# Personal Worklog & Knowledge Management System（个人工作记录与知识管理系统）

**Local-first、Markdown-first、可插拔微内核架构**的个人工作记录、知识管理与效率工作台。

---

## 核心能力全景

### 1. 九大核心业务页面 + 只读分享页
- **Dashboard（首页概览）**：今日 KPI 指标、待办进度、活跃项目进度条、最近记录、90/365 天记录热力图，以及 **「🧩 自定义模块」**（支持核心 5 模块 + 全部 18 个插件挂件自由勾选展示与鼠标拖拽排序）。
- **Notes / Inbox（工作记录与收件箱）**：零门槛碎片捕获、批量整理、补记日期、浏览器语音转文字、实时双链 `[[...]]` 联想补全、可折叠大纲 TOC、拖拽上传附件、2 秒防抖自动保存与版本历史回滚。
- **Tasks（任务管理）**：Kanban 四列看板（`todo / doing / done / cancelled`）、列表视图、今日到期与逾期提醒视图。
- **Projects（项目管理）**：项目列表、里程碑管理、时间线视图与项目阶段总结。
- **Problems（问题追踪）**：现象 / 原因 / 解决方案三段式排查、关联记录、AI 根因与行动项建议。
- **Reports（智能报告）**：纯规则三段式日报 / 周报 / 月报 / 项目总结引擎（不修改原记录、不覆盖人工编辑），可选 DeepSeek AI 润色对比预览与版本快照回滚。
- **Knowledge（个人知识库）**：长期记忆、技术资料、已解决问题库、全局与 1 跳局部知识图谱、反向链接与 RAG 多轮溯源问答。
- **Search（全局检索）**：基于 SQLite FTS5 的跨实体（记录/任务/问题/知识/报告）全文检索与 `<mark>` 上下文摘要高亮。
- **Settings（系统治理与扩展中心）**：WebDAV 状态与双向拉取合并、冲突逐行红绿 Diff 处理、API Token（外部写入 Inbox）、多渠道消息推送（飞书/钉钉/Webhook/SMTP）、定时自动 ZIP 备份与还原、16 步 SQLite 全量重建、数据完整性检查、插件管理与拖拽排序。
- **Share（免登录只读分享页）**：支持为单条记录、知识文章或报告签发带有效期、可选访问密码与一键吊销的只读外链 `#/share/<code>`。

### 2. 微内核插件生态（内置 18 个官方插件 + ZIP 热插拔）
系统内置完整前后端隔离微内核插件体系，侧边栏扩展菜单与「系统配置 → 插件管理」均支持**鼠标按住拖拽实时排序**：
- **高效捕获与外部接入**：`web-clipper`（网页剪藏）、`ocr-clipper`（截图 OCR）、`doc-importer`（多格式文档批量拆解）、`git-activity-sync`（Git 提交同步）、`rss-digest`（RSS 定时简报）。
- **个人效率与日程**：`focus-timer`（番茄钟与工时）、`job-tracker`（求职进程看板）、`ical-agenda`（RFC 5545 日历订阅与会议导入）、`snippet-vault`（代码与命令片段速查）。
- **聚合洞察与知识治理**：`daily-context-aggregator`（每日事实流）、`project-retro-aggregator`（项目复盘白皮书）、`problem-pattern-miner`（高频故障 SOP 挖掘）、`semantic-linker`（TF-IDF 隐含双链推荐）、`skill-radar-aggregator`（SVG 个人能力雷达）、`flashcard-review`（SM-2 间隔重复闪卡）、`vault-janitor`（知识库健康体检）、`slide-brief-exporter`（16:9 HTML5 幻灯片导出）。
- **扩展研发**：`plugin-scaffold`（可视化插件脚手架生成器）与宿主机命令行 [scripts/new_plugin.py](./scripts/new_plugin.py)。

---

## 文档导航

| 文档 | 说明 | 路径 |
| --- | --- | --- |
| **用户使用手册** | 日常工作流、快捷键、外部采集/推送/同步、18 个插件逐一操作指南、首页与侧边栏自定义 | [docs/用户使用手册.md](./docs/用户使用手册.md) |
| **系统架构与设计文档** | 三容器拓扑、数据存储边界、20 张 SQLite 表与 16 步重建、插件微内核、全量 API 路由总览 | [docs/系统架构与设计文档.md](./docs/系统架构与设计文档.md) |
| **开发与插件 SDK 手册** | 本地开发与测试金字塔、零构建前端规范、`plugin.json` / `PluginContext` / 前端 `uiCtx` 全量 SDK、脚手架与热安装规范 | [docs/开发与插件SDK手册.md](./docs/开发与插件SDK手册.md) |
| **部署与运维手册** | Docker Compose 部署、环境变量安全加固、WebDAV 配置、HTTPS 反代、日志排查与灾备恢复演练 | [docs/部署与运维手册.md](./docs/部署与运维手册.md) |
| **需求规格基线（V2.0）** | 原始核心业务 PRD、DDL、Markdown Frontmatter 模板与基础契约 | [docs/个人工作记录与知识管理系统需求文档.md](./docs/个人工作记录与知识管理系统需求文档.md) |
| **需求增量附录（V2.1~V2.2）** | V2.1 子项目 A~D 需求汇总 + V2.2 插件微内核、18 插件与首页/侧栏自定义需求 | [docs/需求文档增量附录（V2.1~V2.2）.md](./docs/需求文档增量附录（V2.1~V2.2）.md) |
| **V2.1 专题设计规格** | 子项目 A / B / C / D 详细设计与实施计划 | [docs/superpowers/specs/](./docs/superpowers/specs) |
| **测试验收报告** | 各阶段全量测试、金字塔测试与浏览器端到端实测验收记录 | [docs/test-reports/](./docs/test-reports) |

---

## 快速启动

以下命令只用于新建的隔离工作区。已有工作区先看[部署与升级条件](docs/部署与运维手册.md)，保留原配置及数据。启动不会自动迁移旧库。新建部署须先准备仅后端可读的系统备份密钥文件。生产发布、迁移、真实数据操作与同步分别授权。

### 方式一：Docker Compose 一键部署（推荐）

系统包含三个协同容器：`worklog-backend`（`:8080` Web + API）、`worklog-webdav`（`:8081` 本地内置 WebDAV 服务，可用于测试或局域网同步）、`worklog-sync`（只读挂载 `./worklog` 执行 rclone 自动上行同步）。

```bash
test -e .env || cp .env.example .env
# 强烈建议修改 .env 中的 WORKLOG_SECRET_KEY、WORKLOG_ADMIN_PASSWORD 与 WEBDAV_PASS
docker compose up -d --build
```

浏览器访问 `http://localhost:8080`（默认端口由 `WORKLOG_PORT` 控制）。

### 方式二：本地 Python 开发启动

```bash
test -e .env || cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
make dev
```

---

## 常用运维与研发命令

[开发流程](docs/DEVELOPMENT_WORKFLOW.md) · [状态](docs/PROJECT_STATUS.md) · [检查点](docs/TASK_CHECKPOINT.md)。make test 仅在临时副本执行离线测试。

```bash
# 先检查隔离前提，再在独立临时副本收集与验证
make doctor
make static
make offline
.venv/bin/python -IB scripts/quality.py test tests/test_engineering_gates.py

# 快速创建新插件骨架
.venv/bin/python scripts/new_plugin.py --id my-helper --name "我的插件" --preset full

# 生产启停需另行明确授权
make up
make down
make logs
```
