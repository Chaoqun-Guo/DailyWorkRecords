# 左侧边栏插件分级管理与全部插件应用中心设计规格

**版本:** V2.4  
**日期:** 2026-12-07  
**范围:** 重构左侧边栏对扩展插件的组织与展示方式，解耦「插件启用（后台运行）」与「侧边栏展示（置顶/分组/隐藏）」，并新增独立的「全部插件应用中心（`#/apps`）」，解决 38+ 插件在侧边栏平铺过长、挤占系统配置入口的问题。

**架构约束:**
- **零数据库表结构迁移**：复用 SQLite 现有 `app_config` 表持久化导航偏好（`key="plugins:nav_prefs"`）。
- **零破坏性兼容**：38 个现有内置插件源码与业务路由保持不变；旧接口 `GET/PUT/DELETE /api/v1/plugins/order`、插件内部 `uiCtx.registerRoute(...)` 签名以及 `⌘K` 全局命令面板保持 100% 兼容。
- **启用与隐藏解耦**：被用户设为「从侧边栏隐藏」的插件仍保持 `enabled=true`，其后端 API、定时任务、`Event Bus` 监听、Dashboard 挂件、实体快捷动作、`⌘K` 命令面板跳转与 `#/apps` 入口均继续正常工作。

---

## 1. 业务分类与开箱默认策略

### 1.1 五大业务分类字典
`PluginManager` 内置 5 个标准业务分类（支持在 `plugin.json` 中显式声明 `"category"` 字段覆盖；内置 38 个插件通过映射表自动归类；未知第三方自定义插件未声明 `category` 时归入 `"other"` 兜底分组）：

| 分类 ID | 显示图标与名称 | 涵盖内置插件 ID |
| --- | --- | --- |
| `capture` | 📥 采集与同步 | `web-clipper`, `ocr-clipper`, `doc-importer`, `ical-agenda`, `git-activity-sync`, `rss-digest`, `obsidian-notion-bridge`, `im-bot-gateway`, `issue-tracker-sync` |
| `media` | 🎨 文档与多媒体 | `pdf-toolkit`, `image-studio`, `audio-transcriber`, `data-studio`, `diagram-studio`, `slide-brief-exporter` |
| `knowledge` | 🧠 知识与 AI | `daily-hotspots`, `daily-context-aggregator`, `meeting-action-extractor`, `problem-pattern-miner`, `project-retro-aggregator`, `semantic-linker`, `skill-radar-aggregator`, `flashcard-review`, `snippet-vault`, `reading-tracker`, `agent-companion` |
| `personal` | 👤 个人与隐私 | `focus-timer`, `job-tracker`, `habit-okr`, `people-crm`, `expense-ledger`, `private-vault`, `note-history` |
| `automation` | ⚙️ 自动化与工程 | `automation-rules`, `workflow-pipelines`, `secret-redactor`, `vault-janitor`, `plugin-scaffold` |
| `other` | 🧩 其他扩展 | 仅当存在未声明合法分类的自定义插件时动态渲染 |

### 1.2 开箱默认呈现（首次访问未自定义时）
- **默认精选置顶（7 项）**：`["daily-hotspots", "web-clipper", "focus-timer", "pdf-toolkit", "image-studio", "habit-okr", "workflow-pipelines"]`（自动过滤为当前存在且已启用的插件），固定展示在左侧 `⭐ 常用置顶` 分组。
- **默认分类折叠**：5 个业务分类默认均处于折叠状态（`collapsed_groups = ["capture", "media", "knowledge", "personal", "automation"]`），点击分组标题即可展开/折叠并自动持久化；不默认隐藏任何已启用插件。

---

## 2. 后端设计 (`backend/app/plugins/manager.py` + `backend/app/routers/plugins.py`)

### 2.1 偏好存储结构 (`app_config` -> `plugins:nav_prefs`)
```json
{
  "pinned": ["daily-hotspots", "web-clipper"],
  "hidden": ["vault-janitor", "secret-redactor"],
  "collapsed_groups": ["capture", "media", "knowledge", "personal", "automation"],
  "recent": ["pdf-toolkit", "diagram-studio"]
}
```
- 通过检测 `app_config` 是否存在 `plugins:nav_prefs` 行区分「从未配置过（返回默认精选与全部折叠，`customized: false`）」与「用户主动修改/清空（严格按存储数组返回，`customized: true`）」。
- **互斥规范化**：同一个插件 ID 不能同时处于 `pinned` 与 `hidden`；若一次请求将插件加入 `pinned`，自动从 `hidden` 移除；若加入 `hidden`，自动从 `pinned` 移除。
- `recent` 列表最多保留最近 5 条有效插件 ID（去重、最近访问在前）。

### 2.2 API 端点
- `GET /api/v1/plugins/preferences`：返回当前导航偏好、分类元数据列表 `categories`、`defaults` 与 `customized` 标志。
- `PUT /api/v1/plugins/preferences`：支持部分或完整更新 `{ pinned?, hidden?, collapsed_groups?, record_recent? }`，返回规范化后的最新偏好对象。
- `DELETE /api/v1/plugins/preferences`：删除 `plugins:nav_prefs`，立即恢复默认精选置顶与全部折叠配置。
- `GET /api/v1/plugins` 与 `GET /api/v1/plugins/active`：在每个插件信息中补充 `category` 与 `category_label` / `category_icon` 字段，供前端分组与筛选复用。

---

## 3. 前端侧边栏分级交互 (`frontend/index.html` + `layout.css` + `plugin-loader.js`)

### 3.1 侧边栏三段式 Flex 布局
将 `#sidebar` 改造为固定视口高度的纵向弹性布局，确保核心入口与底部设置入口永不被长插件列表挤出视野：
1. **顶部固定核心区**（`#nav-list`）：`首页概览`、`工作记录`、`任务管理`、`项目管理`、`问题追踪`、`报告管理`、`知识库`、`全文搜索`（8 个核心主模块）。
2. **中部独立滚动插件区**（`#nav-plugins-region`，`flex: 1; min-height: 0; overflow-y: auto`）：
   - **即时过滤输入条**（`#sidebar-plugin-filter`）：输入关键字时自动临时展开匹配到的分类分组，清空后恢复原有折叠记忆；支持快捷清空按钮。
   - **⭐ 常用置顶分组**（`data-plugin-group="pinned"`）：按 `/api/v1/plugins/order` 顺序展示置顶插件，保留 `⋮⋮` 鼠标指针拖拽排序能力，悬停右侧显示 `📌` 取消置顶按钮。
   - **📂 5 大分类手风琴分组**（`data-plugin-group="<category>"`）：标题栏展示折叠箭头、分类名与可见插件数量徽章；组内插件行保留 `data-route` 与 `data-plugin-nav` 属性，悬停右侧显示轻量快捷图标：
     - `📌`（置顶到常用区 / 取消置顶）
     - `🙈` / `×`（从侧边栏隐藏，不停止后台能力）
3. **底部固定锚定区**（`#sidebar-bottom-nav` + `.sidebar-footer`）：
   - `🧩 全部插件`（`href="#/apps"`，`data-route="apps"`，附带插件数量微章）
   - `⚙️ 系统配置`（`href="#/settings"`，`data-route="settings"`）
   - `+ 快速记录` 主按钮

### 3.2 访问追踪与路由高亮相容
- 保留每个侧边栏插件项的 `.nav-plugin-item[data-plugin-nav][data-route]` 结构及事件代理关闭移动端抽屉行为。
- 每次路由跳转命中某个插件页时，前端自动通过异步防抖/非阻塞方式向 `PUT /api/v1/plugins/preferences` 提交 `record_recent`（不阻塞页面渲染）；若当前命中的插件位于折叠分组内，自动临时展开对应分组或高亮其置顶项。

---

## 4. 全部插件应用中心 (`frontend/js/pages/apps.js`) 与多页面联动

### 4.1 `#/apps` 应用中心功能
- **顶部工作模式预设工具栏**：
  - `✨ 默认推荐`（调用 `DELETE /api/v1/plugins/preferences` 恢复 7 项置顶 + 5 组折叠）
  - `🎯 极简模式`（将非置顶插件全部设为侧栏隐藏，仅保留已置顶项）
  - `📂 全部展开侧栏`（清空 `hidden` 与 `collapsed_groups`，侧栏展示所有启用插件）
- **最近使用条**（若 `recent` 非空，横向快速按钮直达最近访问的插件）。
- **多维筛选条**：关键词搜索 + 分类标签 Tab（全部 / 5 大分类 / 其他）+ 状态过滤（全部 / 已置顶 / 仅后台隐藏 / 已启用 / 已停用）。
- **插件宫格卡片**：展示名称、分类徽章、版本号、简介、启用与侧栏可见状态，提供内联操作按钮：
  - `打开`（跳转至插件路由 `#/<route>`）
  - `📌 置顶 / 取消置顶`
  - `👁️ 侧栏显示 / 仅后台隐藏`
  - `启用 / 停用`
  - `配置`（跳转 `#/settings` 插件配置区或直接联动）

### 4.2 全局命令面板与系统设置联动
- `frontend/js/components/command-palette.js`：`CORE_COMMANDS` 新增 `{ title: "全部插件应用中心", subtitle: "分组浏览、置顶与管理所有扩展插件", icon: "🧩", route: "apps" }`；即使某插件被设为「仅后台隐藏」，`⌘K` 依然保留其快捷跳转条目。
- `frontend/js/pages/settings.js`：「扩展插件管理」卡片增加「`🧩 全部插件视图 (#/apps)`」快捷按钮，并在每行插件徽章区展示所属分类与 `已置顶` / `侧栏已隐藏（后台运行）` 状态标记。

---

## 5. 验证方案
1. **后端自动化测试 (`tests/test_sidebar_plugin_management.py`)**：验证 38 插件分类完整覆盖、默认偏好与持久化读写、置顶/隐藏互斥规则、重置恢复默认、以及「侧栏隐藏但仍启用」插件路由与事件响应正常。
2. **前端冒烟与 Chrome CDP 全量 E2E (`tests/test_frontend_smoke.py` + `verify_all_ui_functional.py`)**：
   - 验证默认 7 项置顶 + 5 个默认折叠分组渲染；
   - 验证左侧快捷过滤、点击展开折叠、悬停置顶/隐藏交互；
   - 验证底部「全部插件」与「系统配置」固定在可视区域；
   - 验证 `#/apps` 应用中心模式切换（极简模式/全部展开/恢复默认）、筛选与卡片直达跳转；
   - 验证全量 38 个插件路由、0 Console Error、0 HTTP >=400 及数据一致性 `is_consistent: True`。
