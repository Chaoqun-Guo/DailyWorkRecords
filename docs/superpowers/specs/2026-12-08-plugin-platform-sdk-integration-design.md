# 插件平台能力深度接入与 SDK 治理设计规格

**版本:** V2.5  
**日期:** 2026-12-08  
**范围:** 全面补齐「当前存在的接入短板与架构差距」中的四大能力：核心业务路由自动接入跨插件 Event Bus、完善 `PluginContext` 公开 SDK 并清除全部插件对私有属性/内部服务的直接耦合、补齐任务域 `EntityAction` 插槽并拓展工具插件就地联动、以及落地运行时读写权限强代理（`_ReadOnlyServiceProxy`）。

**全局约束:**
- 零数据库表结构变更，零破坏现有 38 个插件的功能与历史测试断言。
- 核心业务事件发射必须经过异常隔离，不得因任何插件订阅方异常影响核心 CRUD 返回结果；`workflow-pipelines` 默认预置流水线保持 `enabled: False`（按需一键开启），避免未启用规则静默产生意外记录或 `.md` 文件。
- 所有插件不得直接访问 `ctx._manager` 或跨层导入 `app.services.*`，统一通过 `PluginContext` 与 `app.plugins.sdk` 公开契约访问平台能力。

---

## 1. 核心业务路由接入跨插件 Event Bus 自动发射

### 1.1 事件发射器辅助函数 (`backend/app/plugins/manager.py`)
新增辅助函数 `emit_app_event(request_or_manager, topic: str, payload: dict[str, Any] | None = None, *, source: str = "core") -> list[dict[str, Any]]`：
- 从 `Request.app.state.plugin_manager` 或直接传入的 `PluginManager` 获取总线实例；
- 在内部用 `try/except` 隔离所有错误（即使未挂载插件管理器或监听器异常也绝不抛出到主请求链路）；
- 对核心实体的敏感正文字段仅透传安全摘要元数据（`id`、`title`、`content`/`summary`、`type`、`status`、`tags`、`project_id` 等）。

### 1.2 核心接入点
1. **`backend/app/routers/records.py`**：
   - `POST /api/v1/records` 成功创建后发射 `record.created`；
   - `PUT /api/v1/records/{record_id}` 成功更新后发射 `record.updated`。
2. **`backend/app/routers/tasks.py`**：
   - `POST /api/v1/tasks` 成功创建后发射 `task.created`；
   - `PATCH /api/v1/tasks/{task_id}/status` 变更至 `"done"` 或 `PUT /api/v1/tasks/{task_id}` 状态切至 `"done"` 时发射 `task.completed`（其余状态变更发射 `task.updated`）。
3. **`backend/app/routers/problems.py`**：
   - `POST /api/v1/problems` 成功创建后发射 `problem.created`；
   - `PATCH /api/v1/problems/{problem_id}/status` 或 `PUT` 状态切至 `"resolved"` 时发射 `problem.resolved`（其余发射 `problem.updated`）。
4. **`backend/app/routers/knowledge.py`**：
   - `POST /api/v1/knowledge/articles` 成功创建后发射 `knowledge.created`；
   - `PUT /api/v1/knowledge/articles/{article_id}` 成功更新后发射 `knowledge.updated`。
5. **`backend/app/routers/ingest.py`**：
   - `POST /api/v1/ingest/clip` 成功剪藏入库后发射 `clip.saved`；
   - `POST /api/v1/ingest/inbox` 成功写入收件箱后发射 `record.created`。

### 1.3 `workflow-pipelines` 与 `automation-rules` 响应升级
- `plugins/workflow-pipelines/backend/entry.py`：
  - 将 `PRESET_PIPELINES` 初始 `enabled` 设为 `False`（避免未授权自动写库影响现有工作流测试与用户空间，保留前端一键启用开关）；
  - `action_type` 扩展支持 `"send_notification"`（调用 `ctx.notify.trigger(...)` 向系统推送渠道广播消息）；
  - `trigger_topic` 支持上述全部标准核心事件。
- `plugins/automation-rules/backend/entry.py`：订阅 `record.created`、`task.completed`、`problem.resolved`、`clip.saved`，若配置了匹配的自动规则可在事件到来时异步记录匹配或触发通知（保持仅对用户开启的实时规则生效）。

---

## 2. 完善 `PluginContext` 公开 SDK 并清除全部插件私有耦合

### 2.1 `PluginContext` 新增公开能力 (`backend/app/plugins/manager.py`)
1. `ctx.is_enabled() -> bool`：返回当前插件在 `PluginManager` 中的实时启用状态。
2. `ctx.register_im_bot_handler(handler: Callable[[str, dict[str, Any]], dict[str, Any]]) -> None`：公开注册 IM 机器人回调钩子；`PluginManager` 暴露 `dispatch_im_bot(platform, payload)` 供 `ingest.py:/bot-webhook` 调用。
3. `ctx.parse_json_object(text: str) -> dict[str, Any] | None`（静态/实例方法 + `app.plugins.sdk.parse_json_object` 导出）：统一提供结构化 JSON 解析辅助，不再直接 import `app.services.llm_service`。
4. `ctx.search`（只读检索服务代理 `_PluginSearchSDK`）：
   - 权限校验：至少声明 `records:read`、`knowledge:read`、`tasks:read`、`problems:read`、`reports:read` 或 `search:read` 之一；
   - 暴露 `search(q, types=None, project_id=None, start_date=None, end_date=None, mode="hybrid", page=1, page_size=20)` 委托 `SearchService`。
5. `ctx.rag`（只读知识库 RAG 代理 `_PluginRagSDK`）：
   - 权限校验：要求 `llm:invoke` 且至少具备 `knowledge:read` 或 `records:read`；
   - 暴露 `ask(question, top_k=6)` 委托 `RagService`。
6. `ctx.notify`（通知推送代理 `_PluginNotifySDK`）：
   - 权限校验：要求 `notifications:send` 或 `network:outbound`；
   - 暴露 `list_channels()` 与 `trigger(event_type, title, content)` 委托 `NotificationService`。

### 2.2 既有 13 处插件私有耦合全面迁移
- 将 `automation-rules`、`daily-hotspots`、`ical-agenda`、`rss-digest` 中的 `ctx._manager.is_enabled(ctx.plugin_id)` 全部改为 `ctx.is_enabled()`。
- 将 `im-bot-gateway` 中的 `ctx._manager._im_bot_handler` 改为 `ctx.register_im_bot_handler(...)`，将 `RagService` 直接导入改为 `ctx.rag`（并补齐 `plugin.json` 所需 `knowledge:read` / `llm:invoke` 权限），更新 `ingest.py` 使用 `mgr.dispatch_im_bot(...)`。
- 将 `audio-transcriber`、`doc-importer`、`flashcard-review`、`job-tracker`、`meeting-action-extractor`、`ocr-clipper`、`slide-brief-exporter`、`web-clipper` 中 `from app.services.llm_service import parse_json_object` 改为 `from app.plugins.sdk import parse_json_object`（同步新建轻量公开出口模块 `backend/app/plugins/sdk.py` re-export `PluginContext` 与 `parse_json_object`）。

---

## 3. 补齐任务页插槽与工具链 `EntityAction` 就地联动

1. **核心任务页补齐插槽 (`frontend/js/pages/tasks.js`)**：
   - 在 `openTaskModal(existing)` 编辑已有任务详情区加入 `<div id="tm-plugin-actions" class="entity-plugin-actions"></div>`；
   - 在 `onMount` 中先以 `existing`、拉取详情后以 `det` 调用 `mountEntityActions(box.querySelector("#tm-plugin-actions"), "task", det || existing)`（注意确保从插件动作跳转前自动关闭当前模态框避免残留遮罩）。
2. **高频工具插件新增 `registerEntityAction` 就地交互**：
   - `pdf-toolkit`：为 `record`、`knowledge`、`report` 注册「`📄 导出 PDF`」，直接调用 `uiCtx.api.post("md-to-pdf", ...)` 生成并弹窗提示下载/预览。
   - `secret-redactor`：为 `record`、`knowledge`、`problem` 注册「`🛡️ 脱敏检查`」，调用 `text-check` 在弹窗展示命中风险，针对 `record`/`knowledge` 可直接点击就地执行脱敏保存。
   - `flashcard-review`：为 `record`、`knowledge`、`problem` 注册「`🃏 制成闪卡`」，打开制卡确认/调用提取接口沉淀复习卡片。
   - `workflow-pipelines`：为 `record`、`task`、`problem`、`knowledge` 注册「`⛓️ 触发流水线`」，按当前实体内容发射对应标准事件并反馈命中结果。

---

## 4. 运行时细粒度读写权限强制隔离 (`_ReadOnlyServiceProxy`)

### 4.1 服务只读白名单代理
在 `backend/app/plugins/manager.py` 定义 `_READ_ONLY_ALLOWED_METHODS` 白名单表与 `_ReadOnlyServiceProxy(target, domain, plugin_id)`：
- `records`: `{"get_record", "get_versions", "list_records", "list_trash"}`
- `knowledge`: `{"get_article", "get_backlinks", "get_graph", "get_index", "list_articles", "suggest_links"}`
- `tasks`: `{"get_task", "list_history", "list_overdue", "list_tasks", "list_today"}`
- `projects`: `{"get_project", "get_timeline", "list_projects"}`
- `problems`: `{"get_problem", "get_related_records", "list_problems"}`
- `reports`: `{"export_markdown", "get_daily", "get_report", "get_versions", "list_reports"}`
- `attachments`: `{"get_download_info"}`

### 4.2 拦截规则
- 在 `ctx.records`、`ctx.knowledge`、`ctx.tasks`、`ctx.projects`、`ctx.problems`、`ctx.reports`、`ctx.attachments` 访问器中：
  - 若既无 `<domain>:read` 也无 `<domain>:write`：抛出 `403`（`AppError("E-1003", ...)`）；
  - 若声明了 `<domain>:write`：返回完整 Service 实例；
  - 若仅声明 `<domain>:read`：返回 `_ReadOnlyServiceProxy`；访问允许清单内的只读方法正常转发，访问写方法或未列入白名单的变更方法时立即抛出 `AppError("E-1003", f"插件 {plugin_id} 仅拥有 {domain}:read 只读权限，禁止调用写操作 {name}", status_code=403)`。

---

## 5. 验证标准
1. **静态隔离门禁测试**：全库扫描 `plugins/*/backend/**/*.py`，断言 **0 处 `ctx._manager`** 引用、**0 处 `from app.services...`** 直接导入。
2. **SDK、权限与事件总线单测 (`tests/test_plugin_sdk_integration.py`)**：
   - 验证核心 CRUD/剪藏/解决故障自动向 Event Bus 发射对应主题事件，且已开启的流水线自动联动执行，异常订阅方不破坏核心返回；
   - 验证 `ctx.is_enabled()`、`ctx.search`、`ctx.rag`、`ctx.notify`、`ctx.register_im_bot_handler`、`parse_json_object` 均按权限门禁正常工作；
   - 验证 `_ReadOnlyServiceProxy` 对只读插件允许 `list_*`/`get_*` 并对 `create_*`/`update_*`/`delete_*` 返回 `403`。
3. **全量测试 + Chrome CDP E2E**：覆盖任务编辑弹窗中的 `#tm-plugin-actions` 实体动作、`pdf-toolkit`/`secret-redactor`/`flashcard-review`/`workflow-pipelines` 就地实体动作点击及全系统 0 报错回归。
