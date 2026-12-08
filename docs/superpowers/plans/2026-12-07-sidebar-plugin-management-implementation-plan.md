# 左侧边栏插件分级管理与全部插件应用中心实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 38+ 插件实现侧边栏分级管理（常用置顶 + 5 大可折叠分类 + 实时过滤 + 悬停置顶/隐藏出侧栏而不停用后端 + 固定底部入口）以及独立的「全部插件应用中心（`#/apps`）」。

**Architecture:** 复用 SQLite `app_config` 表持久化 `plugins:nav_prefs`，在 `PluginManager` 内置 5 大业务分类映射与默认精选置顶策略并暴露 `/api/v1/plugins/preferences` 接口；前端将 `#sidebar` 划分为顶部核心导航、中部独立滚动的插件分区、底部固定的全部插件/系统配置锚定区，并新增 `#/apps` 应用中心与设置页、`⌘K` 命令面板联动。

**Tech Stack:** Python / FastAPI / SQLite (`app_config`) + Vanilla ESM JavaScript + CSS Flex Layout + Pytest + Headless Chrome CDP E2E。

**Spec:** `docs/superpowers/specs/2026-12-07-sidebar-plugin-management-design.md`

## Global Constraints

- 零数据库表结构迁移：复用 SQLite 现有 `app_config` 表（`key="plugins:nav_prefs"`）。
- 零破坏性兼容：38 个现有插件业务源码不变；旧接口 `/api/v1/plugins/order`、前端 `nav-plugin-item` / `nav-drag-handle` / `ensureSidebarDragOrdering` 与 `⌘K` 命令面板保持完全兼容。
- 启用与隐藏解耦：从侧边栏隐藏插件绝不停用插件，路由直达、`⌘K`、`#/apps`、定时任务、Event Bus 与 Dashboard 挂件全部保持正常。

---

### Task 1: 后端分类元信息与导航偏好接口 (`PluginManager` + `plugins` Router)

**Files:**
- Modify: `backend/app/plugins/manager.py`
- Modify: `backend/app/routers/plugins.py`
- Test: `tests/test_sidebar_plugin_management.py`

**Interfaces:**
- Consumes: `PluginManager.db`, `PluginManager._discovered`, `PluginManager.is_enabled`
- Produces:
  - `PLUGIN_CATEGORIES`, `BUILTIN_PLUGIN_CATEGORIES`, `DEFAULT_PINNED_PLUGINS`
  - `PluginManager.PREFS_CONFIG_KEY = "plugins:nav_prefs"`
  - `PluginManager.get_plugin_preferences() -> dict[str, Any]`
  - `PluginManager.update_plugin_preferences(payload: dict[str, Any]) -> dict[str, Any]`
  - `PluginManager.reset_plugin_preferences() -> dict[str, Any]`
  - `PluginManager.get_plugin_info(...)` 增加 `category`, `category_label`, `category_icon`
  - `GET / PUT / DELETE /api/v1/plugins/preferences`

- [ ] **Step 1: Write failing backend tests (`tests/test_sidebar_plugin_management.py`)**
  覆盖：
  1. 38 个内置插件均有合法分类（无遗漏），`GET /api/v1/plugins` 与 `/active` 包含 `category`/`category_label`/`category_icon`；
  2. 默认偏好返回精选置顶（含 `daily-hotspots`、`web-clipper`、`focus-timer`、`pdf-toolkit`、`image-studio`、`habit-okr`、`workflow-pipelines`）、5 个默认折叠分组、`hidden=[]`、`customized=False`；
  3. `PUT /api/v1/plugins/preferences` 支持置顶/隐藏互斥规范化、允许清空置顶列表（`customized=True` 且不再回退默认）、`record_recent` 最多保留 5 条；
  4. `DELETE /api/v1/plugins/preferences` 恢复默认精选与全部折叠；
  5. 设为 `hidden` 的插件仍保持 `enabled=True` 且后台路由可正常响应 200。
- [ ] **Step 2: Run test to verify it fails**
  Run: `.venv/bin/pytest tests/test_sidebar_plugin_management.py -v`
- [ ] **Step 3: Implement categories & preferences in `manager.py` and `routers/plugins.py`**
- [ ] **Step 4: Run tests to verify pass**
  Run: `.venv/bin/pytest tests/test_sidebar_plugin_management.py -v`

---

### Task 2: 前端侧边栏三段式布局、分级渲染、置顶/隐藏/过滤与折叠记忆

**Files:**
- Modify: `frontend/index.html`
- Modify: `frontend/css/layout.css`
- Modify: `frontend/js/plugin-loader.js`
- Modify: `frontend/js/app.js`
- Modify: `frontend/js/router.js` (如有需要高亮或通知记录最近访问)

**Interfaces:**
- Consumes: `GET/PUT/DELETE /api/v1/plugins/preferences`, `PUT /api/v1/plugins/order`, `GET /api/v1/plugins/active`
- Produces:
  - `getPluginPrefs() -> { pinned, hidden, collapsed_groups, recent, categories, customized }`
  - `updatePluginPrefs(patch) -> Promise<prefs>`
  - `resetPluginPrefs() -> Promise<prefs>`
  - `applySidebarPreset(mode: "default" | "minimal" | "expand_all") -> Promise<prefs>`
  - `renderSidebarPlugins()`（即时重绘常用置顶、可折叠分类组、悬停操作按钮与全部插件计数）
  - `recordRecentPluginRoute(route)`

- [ ] **Step 1: Update `frontend/index.html` & `frontend/css/layout.css`**
  拆分核心导航、独立滚动插件容器（`#nav-plugins-region`）和固定底部区（`#sidebar-bottom-nav`含 `#/apps` 与 `#/settings`，及 `.sidebar-footer`），增加分组标题、折叠箭头、数量徽章、悬停操作按钮（`📌`/`🙈`）和过滤框样式。
- [ ] **Step 2: Implement categorized sidebar & preference mutations in `frontend/js/plugin-loader.js`**
  加载 `/plugins/preferences`（附带容错降级），按 `pinned` + 5 个手风琴分类重绘插件列表；保留 `#nav-list` 与 `.nav-plugin-item`、`⋮⋮` 拖拽排序 (`ensureSidebarDragOrdering`)、`getRegisteredRoutes()` 完整元数据（含 `category`、`category_label`、`category_icon`、`pinned`、`hidden`）。
- [ ] **Step 3: Wire recent route tracking & sidebar close delegation in `frontend/js/app.js`**

---

### Task 3: 「全部插件应用中心 (`#/apps`)」、设置页/命令面板联动与全量测试验证

**Files:**
- Create: `frontend/js/pages/apps.js`
- Modify: `frontend/css/components.css`
- Modify: `frontend/js/app.js` (register `"apps"` route)
- Modify: `frontend/js/components/command-palette.js` (add `#/apps` core command)
- Modify: `frontend/js/pages/settings.js` (show category + sidebar pin/hidden badge + link to `#/apps`)
- Modify: `tests/test_frontend_smoke.py`
- Modify: `/Users/guocq317/.gemini/antigravity/brain/ab7a1571-73be-4401-91cd-5ff842d3611c/scratch/verify_all_ui_functional.py`

**Interfaces:**
- Consumes: `getPluginPrefs`, `updatePluginPrefs`, `resetPluginPrefs`, `applySidebarPreset`, `getRegisteredRoutes`, `/plugins` API
- Produces: `renderApps(container)` (`#/apps` route)

- [ ] **Step 1: Build `frontend/js/pages/apps.js` & CSS in `components.css`**
  包含工作模式切换条（默认推荐 / 极简模式 / 全部展开）、最近访问快捷条、分类 Tabs、搜索与状态过滤、插件宫格卡片（打开、置顶/取消、侧栏显示/仅后台运行、启用/停用、配置入口）。
- [ ] **Step 2: Register `#/apps`, update `command-palette.js` & `settings.js`**
- [ ] **Step 3: Extend `tests/test_frontend_smoke.py` and run offline pytest suite**
  Run: `.venv/bin/pytest tests/test_sidebar_plugin_management.py tests/test_frontend_smoke.py -v`
  Run: `.venv/bin/pytest tests/ -m "not system and not e2e" -q`
- [ ] **Step 4: Rebuild Docker (`worklog-backend`) & run full live E2E + Chrome CDP verification**
  Run: `docker compose up -d --build backend`
  Run: `.venv/bin/pytest tests/test_system_e2e_live.py -q`
  Run: `.venv/bin/python .../verify_all_ui_functional.py`（验证默认 7 项置顶 + 5 大分组折叠、过滤、悬停置顶/隐藏、`#/apps` 模式预设、底部系统配置固定可见，以及全部 38 个插件路由可访问且零报错）
