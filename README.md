# DailyWorkRecords · 个人工作记录与知识管理系统

本地优先、面向单用户的工作台。以 Markdown 记录工作，关联任务、项目和问题，整理为知识与报告。FastAPI 提供 API 与原生 JS 页面，SQLite 保存索引和业务元数据。插件清单在 `plugins/*/plugin.json`，其中包含较早手册未覆盖的扩展。

使用见[用户手册](docs/用户使用手册.md)。在这个混合工作区先运行 `make doctor`，再用 `make dev` 启动临时开发副本。请勿在仓库根直接启动应用、pytest 或 Compose 服务。完整离线检查用 `make release-check`，不会发布。

|要做的事|入口|
|---|---|
|给 Codex 提需求、继续任务|[长期指令](AGENTS.md) · [项目状态与任务池](docs/PROJECT_STATE.md)|
|查功能和设计依据|[有效需求](docs/REQUIREMENTS.md) · [实际架构](docs/ARCHITECTURE.md) · [决策](docs/DECISIONS.md)|
|开发与验收|[开发流程](docs/DEVELOPMENT.md) · [质量标准](docs/QUALITY.md) · [插件 SDK 示例](docs/开发与插件SDK手册.md)|
|部署、迁移、恢复|[运维手册](docs/部署与运维手册.md) · [变更记录](CHANGELOG.md)|

保留的 V2.x 规格、[旧设计](docs/系统架构与设计文档.md)与旧手册示例用于历史对照。实际状态以当前入口、源码和可复验证据为准。历史计划不授权执行。
