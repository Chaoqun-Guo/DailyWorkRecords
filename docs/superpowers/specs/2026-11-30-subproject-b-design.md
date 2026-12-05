# V2.1 子项目 B 设计规格：知识图谱、编辑器升级与三态主题系统

**版本:** V2.1-B  
**日期:** 2026-11-30  
**前置文档:** `docs/个人工作记录与知识管理系统需求文档.md` (V2.0)  
**架构约束:** 严格遵守 PRD 附录 B（Markdown 文件为唯一正文数据源；SQLite 仅存元数据与可重建索引；零构建原生 ES6+ 前端，不引入外部构建链路与 CDN 运行时依赖）。

---

## 1. 目标与边界

本子项目聚焦知识连接探索与写作阅读体验升级，覆盖四大能力：

1. **知识图谱可视化（全局图谱 + 局部焦点）**：在知识库新增「关系图谱」页签展示所有未软删除实体（工作记录、知识文档、问题记录、项目）的 `[[双链]]` 与项目归属关系网络；在记录/知识/问题详情页提供当前节点的 1 跳局部关系图并支持一键聚焦到全局图谱。
2. **Markdown 编辑器增强**：在保留既有粘贴传图与分屏预览基础上，补齐可折叠标题大纲目录（TOC）、输入 `[[` 的实时双链联想自动补全、文件拖拽上传高亮反馈与专注全屏模式。
3. **三态主题系统**：支持 `light`（浅色）、`dark`（深色）、`system`（跟随系统）三态切换与 `localStorage` 持久化；清理硬编码浅色样式并适配代码高亮与图表/热力图配色，页面启动零闪烁应用主题。
4. **移动端体验优化**：改善小屏下编辑器工具栏滚动、弹窗最大高度与滚动条、触控按钮最小点击区域，以及移动端抽屉侧边栏点击外部遮罩关闭体验。

---

## 2. 后端设计（API 与索引查询）

### 2.1 新增路由（挂载于 `/api/v1/knowledge`，需登录鉴权）

#### A. `GET /api/v1/knowledge/graph`
- **Query 参数**：
  - `center_type: str | None`（可选值：`record` / `knowledge` / `problem` / `project`）
  - `center_id: str | None`（与 `center_type` 配对使用，为空时返回全局图谱）
  - `depth: int = 1`（`1 <= depth <= 2`，仅当指定中心节点时生效，抽取从中心出发的 1~2 跳无向邻接子图）
  - `project_id: str | None`（按所属项目过滤节点；指定项目时也会保留该项目节点自身）
  - `entity_type: str | None`（逗号分隔实体类型过滤，如 `knowledge,record`）
  - `include_isolated: bool = True`（是否包含度数为 0 的孤立节点）
  - `include_project_edges: bool = True`（是否为有 `project_id` 的实体自动生成 `belongs_to` 关系边）
  - `limit: int = 200`（`1 <= limit <= 500`，节点上限保护，优先保留度数高与近期更新的节点）
- **数据构建逻辑（`KnowledgeService.get_graph`）**：
  1. 从 SQLite 读取未软删除（`is_deleted = 0`）的四类实体：`projects`、`knowledge_articles`、`records`、`problems`，构造标准节点 `{ id, entity_type, entity_id, title, subtitle, project_id, updated_at, degree }`，其中全局唯一图节点 ID 为 `"{entity_type}:{entity_id}"`。
  2. 从 `wikilinks` 表读取边：仅保留 `target_type IS NOT NULL AND target_id IS NOT NULL` 且两端节点均在活跃实体集合内的已解析 `wikilink` 边（边类型 `kind: "wikilink"`）；同源同目标多条引用去重合并。
  3. 若 `include_project_edges=True`，为具备 `project_id` 的 `knowledge`/`record`/`problem` 生成 `{ source, target: "project:{project_id}", kind: "project" }` 边。
  4. 若同时提供 `center_type` 与 `center_id`，执行 BFS 抽取 `depth` 跳邻接子图（保留子图内部所有相互连接边）；未找到中心节点时抛出 `AppError("E-2001", "中心节点不存在", status_code=404)`。
  5. 应用 `project_id`、`entity_type`、`include_isolated` 与 `limit` 裁剪，统计每个输出节点的实际度数 `degree`，返回：
     ```json
     {
       "nodes": [
         {
           "id": "knowledge:uuid-1",
           "entity_type": "knowledge",
           "entity_id": "uuid-1",
           "title": "FastAPI 架构笔记",
           "subtitle": "memory · read",
           "project_id": "proj-1",
           "degree": 3
         }
       ],
       "edges": [
         {
           "source": "record:uuid-2",
           "target": "knowledge:uuid-1",
           "kind": "wikilink"
         }
       ],
       "stats": {
         "total_nodes": 12,
         "total_edges": 15,
         "isolated_count": 2,
         "truncated": false
       }
     }
     ```

#### B. `GET /api/v1/knowledge/link-suggest`
- **Query 参数**：
  - `q: str = ""`（关键词，为空时返回最近更新的可用节点）
  - `limit: int = 12`（`1 <= limit <= 30`）
- **查询逻辑（`KnowledgeService.suggest_links`）**：
  - 跨 `knowledge_articles`、`records`、`problems`、`projects`（均为 `is_deleted = 0` 且标题非空）执行大小写不敏感子串匹配（`LIKE`），按精确前缀匹配优先、其次 `updated_at DESC` 排序，返回：
    ```json
    {
      "items": [
        {
          "entity_type": "knowledge",
          "entity_id": "uuid-1",
          "title": "Docker 排错指南",
          "subtitle": "知识文档 · 技术资料",
          "insert_text": "Docker 排错指南"
        }
      ]
    }
    ```

### 2.2 Schema 定义
- 在 `backend/app/schemas/knowledge.py` 新增 `GraphNode`、`GraphEdge`、`GraphStats`、`KnowledgeGraphResponse`、`LinkSuggestItem` 响应模型（用于类型校验与 OpenAPI 文档清晰度）。

---

## 3. 前端设计

### 3.1 知识图谱组件 (`frontend/js/components/graph-view.js` & 样式)
- **渲染引擎**：零依赖原生 `SVG` + 轻量弹簧斥力物理模拟（短步长迭代 + 冷却停止，节点拖拽时局部唤醒；支持 `requestAnimationFrame` 并随主题 CSS 变量自动染色）。
- **视觉编码**：
  - `knowledge`：主色调蓝（`--color-primary`）
  - `record`：成功绿（`--color-success`）
  - `problem`：告警橙/红（`--color-warning`）
  - `project`：紫/青色（`--color-accent`，新增主题变量）
  - 节点半径随连接度在 `10px ~ 22px` 间缩放；`wikilink` 边为实线箭头/线段，`project` 关联边为半透明虚线。
- **交互能力**：
  - 画布拖拽平移、鼠标滚轮缩放、缩放按钮（`+` / `-` / `适应画布` / `重新布局`）。
  - 节点拖拽固定（松开后可双击节点跳转详情，单击节点选中并显示详情面板）。
  - 鼠标悬停任意节点：高亮该节点及其 1 跳邻接节点与连接边，其余节点降低透明度。
- **全局与局部双入口**：
  1. `frontend/js/pages/knowledge.js`：顶部页签新增 `关系图谱`（`tab = "graph"`），并支持通过 `#/knowledge/graph` 或 `#/knowledge/graph?center=<entity_type>:<entity_id>`（由 `router.js` 解析 `param === "graph"` 与 `query.get("center")`）从其它页面直接跳入并聚焦指定中心节点；图谱工具栏支持类型筛选、项目筛选、显示/隐藏项目连线、显示/隐藏孤立节点、节点关键词搜索高亮。
  2. `knowledge.js`（文章详情）、`notes.js`（工作记录详情）、`problems.js`（问题详情）：在反向链接区域下方新增可折叠卡片「关系预览（1 跳图谱）」，调用 `/knowledge/graph?center_type=...&center_id=...&depth=1` 渲染紧凑高度（`260px`）交互图谱，并提供「在全局图谱中展开」按钮。

### 3.2 Markdown 编辑器增强 (`frontend/js/markdown-editor.js` & `frontend/css/markdown.css`)
- **大纲目录（TOC）**：
  - 解析 `ta.value` 中的标题行：逐行扫描时追踪围栏代码块（```` ``` ```` 或 `~~~`），仅在代码块外匹配 `^(#{1,4})\s+(.+)$`，生成 `{ level, text, lineIndex, headingIndex }`。
  - 工具栏新增 `大纲` 切换按钮，在编辑器主体旁侧/右侧抽屉展示可点击目录；点击标题项时：若当前含预览区（`split` / `preview`），滚动预览区对应序号 `<h1..h4>` 至视口内；若为纯编辑模式（`edit`），将光标定位至该行并滚动 `<textarea>`。
- **`[[双链]]` 实时输入联想**：
  - 监听 `ta` 的 `input` / `keyup` / `click` 事件，检查光标前文本是否命中 `\[\[([^\]\n]{0,60})$`（且光标未位于闭合 `]]` 之后）。
  - 命中时防抖（`150ms`）请求 `GET /api/v1/knowledge/link-suggest?q=<query>&limit=10`，在编辑器内展示悬浮菜单（基于光标所在行估算/锚定定位，确保不超出编辑器边界）。
  - 键盘交互：`ArrowDown` / `ArrowUp` 移动高亮，`Enter` 或 `Tab` 将未闭合的 `[[<query>` 替换为 `[[<title>]]` 并移动光标至 `]]` 后，`Escape` 或失去焦点后关闭浮层。
- **拖拽上传 + 粘贴传图体验**：
  - 为 `.md-editor` 添加 `dragenter` / `dragover` / `dragleave` / `drop` 事件处理，拖入文件时展示半透明引导遮罩「释放即可上传并插入 Markdown 引用」，复用 `handleFileUpload(file)`。
  - 若拖拽/粘贴为非图片附件或校验失败，复用统一 Toast 提示。
- **专注全屏模式**：
  - 工具栏新增 `全屏` 按钮（切换 `.md-editor--fullscreen` 固定全屏布局，`z-index` 高于侧边栏与顶栏），按 `Escape`（且未打开双链补全弹窗时）退出全屏。

### 3.3 三态主题系统 (`variables.css`, `markdown.css`, `components.css`, `layout.css`, `index.html`, `app.js`)
- **主题状态流转**：
  - 支持三种模式：`light`（浅色）、`dark`（深色）、`system`（跟随系统 `prefers-color-scheme: dark`）。
  - 持久化至 `localStorage.getItem("worklog_theme")`，默认 `system`。
  - 在 `frontend/index.html` `<head>` 内嵌一段同步轻量初始化脚本，在首帧绘制前根据 `localStorage` 与 `matchMedia` 设置 `document.documentElement.dataset.theme = "light" | "dark"` 及 `dataset.themeMode`，消除刷新闪白。
  - 顶部栏 `#topbar` 右侧新增主题循环切换按钮（依次切换 `跟随系统 → 浅色 → 深色`，悬停/文字清晰显示当前模式），同时监听 `window.matchMedia("(prefers-color-scheme: dark)")` 变化实时更新。
- **CSS 变量与硬编码清理**：
  - `variables.css` 补充 `--color-code-bg`、`--color-accent`、`--color-heatmap-0..4` 等语义变量，并在 `:root[data-theme="dark"]` 下完整重定义浅/深背景、文本、边框、阴影、状态徽章柔和背景与滚动条颜色。
  - 将 `markdown.css` 中 `.markdown-body pre` 硬编码的 `#f6f8fa` 替换为 `var(--color-code-bg)`；在 `markdown.css` 增加 `[data-theme="dark"] .hljs*` 深色语法高亮覆盖规则，确保深色模式下代码块清晰易读。

### 3.4 移动端体验优化 (`responsive.css`, `markdown.css`, `components.css`, `app.js`)
- 编辑器工具栏 `.md-toolbar` 在 `<= 768px` 改为单行/紧凑可横向滚动，编辑+预览 `split` 模式下在移动端自动上下分栏避免左右挤压；TOC 面板在窄屏下改为悬浮或顶部折叠抽屉。
- 弹窗 `.modal-box` 在移动端约束 `max-height: 90dvh`、顶部居中留白与内部滚动，按钮触控高度满足 `min-height: 36px`。
- 移动端通过 `#menu-toggle-btn` 打开侧边栏 `.sidebar.mobile-open` 时，点击主内容区域遮罩或路由切换后自动收起抽屉。

---

## 4. 测试与验证策略

1. **后端自动化测试（`tests/test_knowledge_graph.py`）**：
   - 覆盖全局图谱节点/边聚合、孤立节点过滤开关、`wikilink` 边去重、软删除实体排除。
   - 覆盖中心节点 1 跳 / 2 跳子图抽取及不存在中心节点返回 `404 / E-2001`。
   - 覆盖 `/api/v1/knowledge/link-suggest` 跨四类实体模糊检索与排序。
   - 验证索引重建（`rebuild-index`）后图谱与双链建议保持 100% 一致。
2. **前端静态与运行时验证**：
   - 全量 `node --check frontend/js/**/*.js` 语法检查与现有 `test_frontend_smoke.py`（ES Module 导入路径 200 检查）。
   - Docker 构建部署至 `http://localhost:8080` 后，通过真实 HTTP 请求验证 `/api/v1/knowledge/graph`、`/api/v1/knowledge/link-suggest` 及新静态组件文件加载，确保原有 37 项 + 新增用例全部通过。
