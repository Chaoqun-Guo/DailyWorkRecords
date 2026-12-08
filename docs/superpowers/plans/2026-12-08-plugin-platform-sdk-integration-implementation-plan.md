# 插件平台能力深度接入与 SDK 治理实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 完成核心 Event Bus 自动发射、完善 `PluginContext` 公开 SDK 与 `_ReadOnlyServiceProxy` 权限隔离、消除现有 13 处插件私有耦合，并补齐任务页与 4 个工具插件的 `EntityAction` 就地联动。

**Architecture:** 在 `manager.py` 抽取公开 SDK 模块 `app.plugins.sdk` 与只读服务代理 `_ReadOnlyServiceProxy`，并在核心 5 个路由注入 `emit_app_event` 异常隔离发射器；前端于 `tasks.js` 补齐 `mountEntityActions` 并在 4 个高频工具插件接入实体动作回调。

**Tech Stack:** FastAPI / Python / SQLite / Vanilla ESM JS / Pytest / Chrome CDP。

**Spec:** `docs/superpowers/specs/2026-12-08-plugin-platform-sdk-integration-design.md`

---

### Task 1: 完善 `PluginContext` SDK、`_ReadOnlyServiceProxy` 与 `sdk.py`

**Files:**
- Create: `backend/app/plugins/sdk.py`
- Modify: `backend/app/plugins/manager.py`
- Modify: `backend/app/routers/ingest.py` (`dispatch_im_bot`)
- Test: `tests/test_plugin_sdk_integration.py`

- [ ] **Step 1:** 编写失败单测验证 `ctx.is_enabled()`、`ctx.search`、`ctx.rag`、`ctx.notify`、`ctx.register_im_bot_handler`、`_ReadOnlyServiceProxy` 只读放行/写操作拦截 403，以及零私有耦合静态检查。
- [ ] **Step 2:** 实现 `backend/app/plugins/sdk.py` 与 `manager.py` 中的公开 SDK 代理、权限隔离代理、`emit_app_event` 与 `dispatch_im_bot`。
- [ ] **Step 3:** 运行 `pytest tests/test_plugin_sdk_integration.py -v` 确认通过。

---

### Task 2: 迁移全部既有插件私有耦合 + 接入核心路由自动事件发射

**Files:**
- Modify: `backend/app/routers/records.py`, `tasks.py`, `problems.py`, `knowledge.py`, `ingest.py`
- Modify: `plugins/automation-rules/backend/entry.py`
- Modify: `plugins/daily-hotspots/backend/entry.py`
- Modify: `plugins/ical-agenda/backend/entry.py`
- Modify: `plugins/rss-digest/backend/entry.py`
- Modify: `plugins/im-bot-gateway/backend/entry.py`, `plugins/im-bot-gateway/plugin.json`
- Modify: `plugins/workflow-pipelines/backend/entry.py`, `plugins/workflow-pipelines/plugin.json`
- Modify: `plugins/{audio-transcriber,doc-importer,flashcard-review,job-tracker,meeting-action-extractor,ocr-clipper,slide-brief-exporter,web-clipper}/backend/entry.py`

- [ ] **Step 1:** 在 5 个核心路由接入 `emit_app_event(...)`；升级 `workflow-pipelines` 默认 `enabled: False` 并支持 `send_notification` 动作；升级 `automation-rules` 订阅核心事件。
- [ ] **Step 2:** 迁移上述 13 个插件消除 `ctx._manager` 与 `from app.services...` 直接依赖。
- [ ] **Step 3:** 运行静态门禁 + SDK/EventBus 单测 + 现有 Phase 1~4 测试确认 0 回归。

---

### Task 3: 补齐任务页 `EntityAction` 插槽与工具链就地联动

**Files:**
- Modify: `frontend/js/pages/tasks.js`
- Modify: `plugins/pdf-toolkit/frontend/index.js`
- Modify: `plugins/secret-redactor/frontend/index.js`
- Modify: `plugins/flashcard-review/frontend/index.js`
- Modify: `plugins/workflow-pipelines/frontend/index.js`
- Modify: `tests/test_frontend_smoke.py`
- Modify: `/Users/guocq317/.gemini/antigravity/brain/ab7a1571-73be-4401-91cd-5ff842d3611c/scratch/verify_all_ui_functional.py`

- [ ] **Step 1:** 在 `tasks.js` 的 `openTaskModal` 挂载 `mountEntityActions(..., "task", ...)`。
- [ ] **Step 2:** 为 `pdf-toolkit`、`secret-redactor`、`flashcard-review`、`workflow-pipelines` 注册实用的 `registerEntityAction`。
- [ ] **Step 3:** 更新 `test_frontend_smoke.py` 与 Chrome CDP `verify_all_ui_functional.py` 验证所有实体插槽交互与全量 JS 语法。
- [ ] **Step 4:** 重建 Docker (`docker compose up -d --build backend`) 并完成全量离线测试 + 线上 E2E + Chrome CDP 全量验证。
