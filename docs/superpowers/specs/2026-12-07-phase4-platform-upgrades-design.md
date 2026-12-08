# 生态扩展阶段 4 设计规格：平台底座与交互体验补强

**版本:** V2.3-Phase4  
**日期:** 2026-12-07  
**范围:** 完成系统全站交互与底座最后四大拼图升级：混合向量语义检索（Hybrid Search + RAG 增强）、跨插件事件总线与 `workflow-pipelines` 流水线编排插件、全局 `Cmd/Ctrl+K` 命令面板（Command Palette）、以及 PWA 离线外壳与桌面/移动端安装支持。  
**架构约束:**
- 零重型 ML 依赖：混合向量检索采用纯 Python 中英文 N-gram + TF-IDF 稀疏局部向量及 RRF 排序融合（`1/(60+r)`），可选配置 OpenAI 兼容 Embeddings API。
- 默认 `GET /api/v1/search` 保持 `mode="fts"`（可传入 `mode="semantic"` 或 `mode="hybrid"`），100% 兼容既有所有检索测试。
- PWA Service Worker (`sw.js`) 严格遵守隐私与认证安全原则：**所有 `/api/` 接口永远 Network-Only，绝不缓存含鉴权凭据或业务数据响应**；仅缓存静态外壳（HTML/CSS/JS/vendor）。
- 跨插件事件总线内置异常隔离与防死循环保护，不因单个订阅方失败影响主业务链路。

---

## 1. 混合向量语义检索 (`vector_search_service.py` + `search.py` + `rag_service.py` + `search.js`)
- **文档向量索引 (`VectorSearchService`)**：
  - 扫描未删除的 `records`、`tasks`、`problems`、`knowledge_articles`、`reports`，抽取标题与正文的混合词元：ASCII 英文词元 + 中文 2-gram/3-gram 滑窗词元，计算平滑 TF-IDF 权重稀疏向量与 L2 归一化范数（缓存于 `data/logs/vector_index.json`）；
  - 可选配置 Embeddings 接口（从设置或环境变量读取 `LLM_API_URL` / `LLM_API_KEY` 若显式启用 `use_api_embedding=True`），离线时零异常无缝纯局部运行；
  - `search_semantic(q, types, project_id, start_date, end_date, min_similarity=0.08)` 返回带 `similarity` 分数与正文摘录片段的结果项。
- **RRF 混合融合 (`SearchService.search(..., mode="fts"|"semantic"|"hybrid")`)**：
  - `hybrid` 模式并行拉取 FTS5 结果列表与语义向量结果列表，计算倒数排名融合分 `rrf_score = 1/(60 + rank_fts) + 1/(60 + rank_vec)`，去重后按融合分降序分页返回，同时保留 `match_mode`（`fts` / `semantic` / `hybrid`）标记；
  - `RagService._retrieve_ranked_hits` 当 FTS5 命中数低于 `top_k` 时自动调用 `search_semantic(..., min_similarity=0.08)` 融合语义相似文档（空库或完全无关查询仍返回空集）。

## 2. 跨插件事件总线与流水线编排 (`manager.py` + `workflow-pipelines` 插件)
- **核心 Event Bus (`PluginManager` / `PluginContext`)**：
  - 新增 `ctx.emit_event(topic, payload)`、`ctx.subscribe_event(topic, fn)`、`mgr.emit_event(topic, payload, source=...)`、`mgr.list_recent_events()`；
  - 单次触发最大递归深度防护（防止流水线循环触发）+ 订阅回调异常吞吐日志隔离。
  - 在工作记录创建、任务完成等核心入口支持发布标准事件，也可由插件或用户手动触发事件。
- **插件 `workflow-pipelines`（路由 `#/workflow-pipelines`，Widget `workflow-pipelines-widget`）**：
  - 管理跨插件流水线：`{id, name, enabled, trigger_topic, keyword_filter, action_type, action_config, run_count, last_run_at}`；
  - 内置 3 条典型一键/预置跨插件串联模板：
    1. `record.created` → 若正文含敏感特征/较长正文，自动生成「安全检查与双链整理待办」；
    2. `task.completed` → 自动追加一条「完成里程碑日志」工作记录并记录关联标签；
    3. `clip.saved` → 自动抽取重点并沉淀摘要卡片到知识记忆库（`memory`）。
  - 支持在线创建、切换启用、手动试运行/模拟触发事件 (`POST /trigger`)、查看事件总线近期流水线日志。

## 3. 全局命令面板 (`command-palette.js` + `app.js` + `components.css`)
- **全局交互升级**：
  - 按 `Cmd/Ctrl+K` 或点击顶栏搜索框旁 `⌘K` 快捷徽标打开居中模糊检索命令面板（`#cmd-palette-backdrop` / `#cmd-palette-input`）；顶部搜索框 `#global-search-input` 本身仍保留回车直搜功能。
  - 命令来源聚合：
    - 核心导航（概览、工作记录、任务看板、项目、问题、周报月报、知识库、全文搜索、系统配置）；
    - 动态加载的所有启用插件（通过 `plugin-loader.js` 新增导出 `getRegisteredRoutes()`，实时列出全部 38 个插件页面及图标）；
    - 快速动作（新建快速记录、快速任务、快速问题、切换深浅色主题）；
    - 当输入文本时动态附加「🔍 全文搜索：“关键词”」与「✨ 混合语义搜索：“关键词”」条目。

## 4. PWA 离线外壳与移动端适配 (`manifest.json` + `sw.js` + `icon.svg` + `index.html` + `main.py`)
- `frontend/manifest.json`：`name="Worklog · 个人工作记录与知识管理系统"`、`short_name="Worklog"`、`start_url="/"`、`display="standalone"`、`icons=[icon.svg]`。
- `frontend/icon.svg`：自适应圆角矢量图标。
- `frontend/sw.js`：缓存静态核心资源（`/`, `/manifest.json`, `/icon.svg`, `/css/*.css`, `/js/app.js`, `/vendor/*.js`），拦截 `fetch` 时对所有 `/api/` 与非 `GET` 请求直接放行走网络（Network-Only）。
- `backend/app/main.py` 暴露 `/manifest.json`、`/sw.js`（带 `Cache-Control: no-cache`）、`/icon.svg`（返回 200）。
