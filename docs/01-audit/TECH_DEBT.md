# 技术债务与问题分级台账（TECH_DEBT）

> **统计汇总**：共计识别 **36 项**可追踪技术债务——**P0: 8 项**、**P1: 12 项**、**P2: 11 项**、**P3: 5 项**。所有编号全局唯一，并在 `FEATURE_MATRIX.md`、`BUSINESS_FLOW_AUDIT.md`、`DATA_INTEGRITY_AUDIT.md`、`FRONTEND_UX_AUDIT.md` 与 `REMEDIATION_ROADMAP.md` 中保持交叉引用一致。

---

## 一、P0：数据安全、权限提权与关键误导/一致性漏洞（8 项）

| ID | 问题描述 | 严重程度 | 影响模块 | 影响流程 | 复现步骤 / 实证依据 | 相关代码位置 | 依赖关系 | 建议解决方案 | 预计阶段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **TD-001** | **`agent-companion` 插件硬编码提权绕过权限边界**：直接以 `auth_scopes={"*"}, is_admin=True` 调 `execute_mcp_tool` | P0 | Plugins / MCP | 外部及插件 MCP 调用 | 查看 `/probe-mcp` 路由，任意有权访问插件的用户可穿透其 manifest 声明调用全系统 MCP 工具 | `plugins/agent-companion/backend/entry.py:241-248` | 无 | 移除硬编码，按用户身份权限或插件声明 scopes 严格校验映射执行 | Phase 2 |
| **TD-002** | **插件 SQLite 代理开放全库敏感表与只读越权改标签**：`read_conn()` 对任意 `*:read` 插件开放 `api_tokens`/`app_config`/`share_links`；`ctx.tags.merge_tags` 暴露给只读插件且不写 MD | P0 | Plugins SDK / Security | 插件数据隔离 | 插件获取 `ctx.db.read_conn()` 后可直接 `SELECT` 敏感配置表；调用 `ctx.tags.merge_tags` 直接变更数据库标签 | `backend/app/plugins/manager.py:238-290, 631-636` | TD-006 | 为插件提供受限视图/只读表白名单（剥离 `api_tokens`/`app_config`/`share_links`）；将 `merge_tags` 划归 `tags:write` 并经由统一 `TagService` | Phase 2 |
| **TD-003** | **插件外呼 DNS-Rebinding / SSRF 防护缺口**：38/38 插件未使用 `ctx.http`，`issue-tracker-sync` 与 `audio-transcriber` 直连 `httpx` 仅做 URL 主机字符串校验，未解析 DNS 后校验内网/回环/元数据 IP | P0 | Plugins / Network Security | 外部同步与转写调用 | 配置解析至 `127.0.0.1` 或 `169.254.169.254` 的域名可绕过字面量 IP 校验 | `plugins/issue-tracker-sync/backend/entry.py:80-98`<br>`plugins/audio-transcriber/backend/entry.py:109-122` | 无 | 收口至 `ctx.http`（执行 `socket.getaddrinfo` 解析校验、禁用重定向内网穿透与 DNS rebinding 防护） | Phase 2 |
| **TD-004** | **本地零备份 + 单向 `rclone sync` 误清远端风险 + `pull_merge` 竞态 + `import_zip` 缺保护**：`data/backups/` 为空；`sync.sh` 若遇 `./worklog` 空挂载会清出 WebDAV 活跃文件；`pull_merge` 无锁且 `import_zip` 无预快照及防解压炸弹上限 | P0 | Sync / Backup / Ops | 灾备与双向同步 | `ls data/backups/` 为空；`/api/v1/backup/schedule` 显示自动备份关闭；阅读 `sync.sh` 与 `pull_merge` 代码确认 | `sync/sync.sh:42-53`<br>`backend/app/services/sync_service.py:523-611`<br>`backend/app/services/backup_service.py:70-98` | 无 | Phase 2 实施前先导出冷备份；在 `sync.sh` 加入空目录安全阈值锁；为 `pull_merge` 加全局写入锁与写入前 SHA 复核；`import_zip` 前置自动快照及总大小限制 | Phase 2 |
| **TD-005** | **回收站永久删除未级联清理版本目录与多态关联，父删不同步子 MD**：`TrashService.permanent_delete` 遗漏 `entity_id`（残留 `versions/{id}/`）、`wikilinks`、`record_versions`、`share_links`、`knowledge_tags`、`record_relations`；`RecordRepo` 遗漏反向双链与分享；`ON DELETE SET NULL` 置空子外键却不改写子 Markdown | P0 | Trash / Records / Tasks / Projects / Problems / Knowledge | 全实体彻底删除与恢复 | 阅读 `TrashService.permanent_delete` 与 `RecordRepo.delete_permanent` 分支对比 | `backend/app/services/trash_service.py:112-168`<br>`backend/app/repositories/record_repo.py:254-264` | TD-032 | 抽离统一的级联删除协调器：按实体清理版本目录、双向 `wikilinks`、`share_links`、`record_versions`、`*_tags`，并先行清除子 Markdown 外键后改 DB | Phase 3 |
| **TD-006** | **标签重命名/合并仅改 SQLite，索引重建后回滚丢失**：`TagRepo` 与 `_PluginTagSDK.merge_tags` 仅改数据库表，不修改关联 Record/Knowledge 的 Markdown Frontmatter | P0 | Knowledge / Tags / Markdown | WF-06 / 标签整理与 Index 重建 | 在知识库重命名标签后执行 `/api/v1/backup/rebuild-index`，标签名变回原样 | `backend/app/repositories/tag_repo.py:126-168`<br>`backend/app/plugins/manager.py:270-290` | TD-002 | 新增 `TagService`，在修改数据库前先批量重写受影响 Markdown Frontmatter 标签数组 | Phase 3 |
| **TD-007** | **WF-03 伪闭环与虚假沉淀提示**：`problems.js` 状态切至 `resolved` 即弹出 `"问题已解决，已沉淀至知识库"`，但后端无任何知识转化创建逻辑，且 `#pd-save` 漏交 `status` | P0 | Problems / Knowledge | WF-03 问题解决->知识沉淀 | 切换问题为已解决后，`/api/v1/knowledge/articles` 行数与 `worklog/knowledge/` 无任何变化 | `frontend/js/pages/problems.js:240-254`<br>`backend/app/services/problem_service.py` | TD-019 | 修正误导提示文案，提供显式“沉淀为知识文档”按钮与后端服务（自动生成含结构化引用和 `source_problem_id` 的知识条目） | Phase 3 |
| **TD-008** | **软删除项目造成 `report_metadata` 路径悬空与完整性误报**：项目软删移至 `trash/projects/{slug}` 时未处理关联项目总结路径，`IntegrityService` 同时报缺文件与 `trash` 未索引 | P0 | Projects / Reports / Integrity | WF-05 / 完整性校验 | 创建项目并生成项目报告后软删项目，调用 `/system/integrity-check` 触发 `missing_files_in_disk` | `backend/app/services/project_service.py`<br>`backend/app/services/integrity_service.py:34-40,68` | TD-017 | 项目软删除/恢复时同步软删或更新 `report_metadata` 状态与路径，并排除恢复中已删除报告 | Phase 3 |

---

## 二、P1：核心流程断点、运行崩溃、契约不匹配与测试隔离缺陷（12 项）

| ID | 问题描述 | 严重程度 | 影响模块 | 影响流程 | 复现步骤 / 实证依据 | 相关代码位置 | 依赖关系 | 建议解决方案 | 预计阶段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **TD-009** | **MCP `update_task_status` 调用不存在的方法必崩 (`AttributeError`)** | P1 | MCP / Tasks | 外部 AI MCP 工具修改任务 | 调用 MCP `update_task_status` 将调 `TaskService.update_status`（实际为 `change_status`） | `backend/app/routers/mcp.py:263-265`<br>`backend/app/services/task_service.py:243` | 无 | 改为调用 `change_status` 并补全 MCP 工具单元测试 | Phase 2 |
| **TD-010** | **插件发送自定义通知撞数据库 `CHECK` 约束报错 `IntegrityError`** | P1 | Notifications / Plugins | 插件事件总线告警/推送 | 插件调 `ctx.notify` -> `send_custom` 传入 `event_type="plugin_event"`，被 `notification_logs` 约束拒绝 | `backend/app/services/notification_service.py:686-690`<br>`backend/app/database.py:351` | 无 | 在数据库迁移中扩展 `notification_logs.event_type` 枚举范围（保留旧行兼容迁移） | Phase 2 |
| **TD-011** | **WF-01 Inbox 转化出口单一及状态硬覆盖**：无法一键将 Inbox 转为 Task/Problem/Knowledge；详情强制 `type="note"` 且无 `type` 编辑；批量加标签强改 `organized`；`classify_inbox` 缺原状态校验与清空 `project_id` 能力 | P1 | Notes / Inbox / Tasks / Problems / Knowledge | WF-01 采集->整理 | 进入 `#/notes?view=inbox` 尝试分类或批量打标签验证 | `frontend/js/pages/notes.js:646, 670-712, 903-916`<br>`backend/app/services/record_service.py:354-369` | TD-021 | 后端增加 `/records/{id}/convert`（支持转为 task/problem/knowledge）；分离批量标签与状态归档动作；允许清空项目关联 | Phase 3 |
| **TD-012** | **WF-02 任务完成不更新关联里程碑、历史任务筛选异常与深链失效**：`TaskService` 不联动 `milestones`；`tasks.js` 默认 `scope="active"` 隐藏无期已完任务；`entityHref("task", id)` 丢 ID 且 `tasks.js` 忽略路由参数 | P1 | Tasks / Projects / Search / Utils | WF-02 & WF-06 跳转追溯 | 完成绑定了里程碑的任务查看项目里程碑；或从搜索点击任务条目跳 `#/tasks` | `backend/app/services/task_service.py:208-245`<br>`frontend/js/pages/tasks.js:17,288`<br>`frontend/js/utils.js:45` | 无 | 任务状态切换时联动检查更新 `source_type='task'` 里程碑；支持 `#/tasks/{id}` 与 `?project_id=...` 深链；修正 `active/history` 筛选逻辑 | Phase 3 |
| **TD-013** | **WF-04 / WF-05 统计/报告截断失真与项目复盘刷新丢失**：报告聚合适用 `page_size=200/500/1000` 静默丢漏；项目详情统计截断 200（分母含取消任务）且时间线 100；`create_summary` 写盘不入库且无读取接口 | P1 | Reports / Projects | WF-04 日周月报 & WF-05 复盘 | 新建项目复盘摘要后刷新页面即消失；审查 `ReportService` 与 `ProjectService` 分页参数 | `backend/app/services/report_service.py:254-410`<br>`backend/app/services/project_service.py:116-130,355-357,470-487` | 无 | 改用无截断聚合/分页循环遍历汇总；进度统计排除 `cancelled`；补全项目摘要列表/读取 API 或并入 `report_metadata` | Phase 3 |
| **TD-014** | **WF-06 FTS5 退化为 `LIKE` 检索，向量检索仅取最近 200~400 条且漏日期过滤** | P1 | Search / RAG / Knowledge / Reports / Tasks | WF-06 全局检索与 RAG 问答 | 查看 `SearchRepo.search_all` 全部采用 `LIKE '%q%' LIMIT 100`；`VectorSearchService` 每表限取最新 200~400 行 | `backend/app/repositories/search_repo.py:49-277`<br>`backend/app/services/vector_search_service.py:97-234`<br>`backend/app/repositories/{knowledge,report,task}_repo.py` | 无 | `SearchRepo` 与各 Repo 统一改用 FTS5 `MATCH` + `bm25()`；为 `TaskRepo` 补齐正文全文搜索；放宽或持久化向量索引避免老文档不可检索 | Phase 3 |
| **TD-015** | **`SystemInitService` 键名不匹配与确认绕过**：清 `dashboard:layout` 而真实键为 `dashboard:modules`（且未清 `plugins:nav_prefs`）；`confirm_text` 与 `admin_password` 均为空时绕过确认 | P1 | System / Settings / Dashboard | 系统选择性重置 | 调用 Preview 或执行清理 `system_prefs` 后仪表盘布局与大模型配置未按预期清理 | `backend/app/services/system_init_service.py:150, 237, 595`<br>`backend/app/routers/system.py:192-197` | 无 | 对齐 `system:llm_config`、`dashboard:modules`、`plugins:nav_prefs`；强制至少校验一次确认文本或管理员密码 | Phase 2 |
| **TD-016** | **Markdown-SQLite 双写顺序倒置、缺事务补偿与附件上传编辑竞态**：先写盘后事务导致 DB 异常不回滚；更新记录先改原文件再拍版本快照；里程碑/删附件先 DB/删文件；`notes.js` 上传附件立即重绘干掉 2s 防抖内容 | P1 | Core Services / Notes Frontend | 所有实体写入与编辑器保存 | 在 `notes.js` 编辑文字后立刻上传附件观察未满 2s 的输入丢失；审计各 Service 写入顺序 | `frontend/js/pages/notes.js:788-792`<br>`frontend/js/markdown-editor.js:502-504`<br>`record_service.py:251-271`, `project_service.py:290-347` | TD-021 | `notes.js` 上传前先强制 `await editor.saveNow()`；后端统一先快照再覆写、建立文件改动异常处理回滚，并将过程纳入统一锁保护 | Phase 3 |
| **TD-017** | **`IntegrityService` 覆盖残缺与 `rebuild_index` 元数据失真**：校验仅查 `records.project_id`；重建会丢失附件原始文件名、里程碑时间与回收站时间 | P1 | Integrity / Backup | 完整性校验与灾难重建 | 构造无效 `tasks.project_id` 调用 `/system/integrity-check` 仍返回一致 | `backend/app/services/integrity_service.py:42-48`<br>`backend/app/services/backup_service.py:100-536` | TD-008 | 将各表外键、附件、版本与 FTS 行数纳入完整性检查；将 `original_name` 等关键元数据补充序列化进 Markdown/索引清单 | Phase 3 |
| **TD-018** | **回收站恢复同名项目静默删新库且恢复漏重建双链** | P1 | Trash / Projects / Records | 实体软删恢复 | 软删项目 `foo` -> 新建同名 `foo` -> 从回收站恢复老 `foo`，`atomic_move` 执行 `rmtree` 覆盖；恢复任务/知识未调 `WikilinkRepo.sync_links` | `backend/app/services/trash_service.py:35-108`<br>`backend/app/utils/file_utils.py:76-78`<br>`record_service.py:398-402` | TD-005 | 恢复遇到同名 `slug` 时报错提示重命名或自动加后缀冲突保护；恢复时全量调用 `WikilinkRepo.sync_links` | Phase 3 |
| **TD-019** | **前端全局异常未捕获、弹窗关闭 Promise 死锁、Toast XSS 与第 2 页深链失效**：`modal.js` 关窗不 resolve；6 大业务页大量操作缺 `try/catch`/防连击；`toast.js` 直接插 `innerHTML`；第 2 页起知识文章深链打不开 | P1 | Frontend Core & Pages | 全站 UI 交互稳定性 | 关闭确认框观察调用栈永不继续；访问第 21 篇之后知识文档深链 | `frontend/js/components/{modal,toast}.js`<br>`frontend/js/pages/{notes,tasks,projects,problems,reports,knowledge,settings}.js` | 无 | 修复 `confirmDialog` 全路径 `resolve(false)`；转义 Toast 输出；封装通用异步按钮守卫与错误重试组件；`knowledge.js` 直接按 ID 拉取详情 | Phase 4 |
| **TD-020** | **测试宿主日志污染、49 个测试无 marker 与 35 个孤儿插件数据目录**：`test_subproject_d.py:13` 导入触发 `create_app()`；`conftest.py` 漏 12 文件 + 2 用例；`data/plugins/` 残存 35 个 `live-hot-*` | P1 | Tests / Plugins Lifecycle | CI 门禁与插件卸载 | 未设环境变量跑 `pytest --collect-only` 触发宿主 `./data/logs/worklog.log` 写入；`ls data/plugins/` 统计 35 个 `live-hot-*` | `tests/test_subproject_d.py:13`<br>`tests/conftest.py:55-82`<br>`backend/app/routers/plugins.py:180` | 无 | `test_subproject_d.py` 改用懒加载导入；补全 `conftest.py` 全量 marker；清理确认后的测试残留目录并优化热测试清理参数 | Phase 2 & 5 |

---

## 三、P2：重要功能补全、接口/性能与权限细节优化（11 项）

| ID | 问题描述 | 严重程度 | 影响模块 | 影响流程 | 相关代码位置 | 依赖 | 建议解决方案 | 预计阶段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **TD-021** | **外键前置校验缺失触发 500 `IntegrityError`** | P2 | Records / Tasks / Problems / Knowledge / Ingest | 实体关联创建/更新 | `record_service.py`, `task_service.py`, `problem_service.py`, `knowledge_service.py`, `ingest.py:119,138` | 无 | Service 写操作前统一校验关联 ID 是否存在且未软删，返回 404/400 `AppError` | Phase 3 |
| **TD-022** | **422 校验细节被吞、401 跳转报错闪烁、分享页 500 误报** | P2 | Frontend `api.js` / `share.js` | 全局请求与分享浏览 | `frontend/js/api.js:22-45`<br>`frontend/js/pages/share.js:182-185` | 无 | 拼接 `data.detail` 展示校验字段错；401 重定向时抑制错误 toast；区分 404 与 5xx 错误状态 | Phase 4 |
| **TD-023** | **报告 `final` 定稿不可达 & 知识文档无版本快照** | P2 | Reports / Knowledge | WF-04 & 知识版本追溯 | `database.py:195,210`<br>`frontend/js/pages/reports.js:56`<br>`knowledge_service.py` | 无 | 补全报告定稿状态流转或移除虚假选项；为知识文档接入 `record_versions` | Phase 4 |
| **TD-024** | **定时通知/备份 `HH:MM` 窗口漏发、状态先写不重试及 SMTP 强制 STARTTLS** | P2 | Notifications / Backup | 每日定时推送与自动备份 | `notification_service.py:453,758-785`<br>`backup_service.py:719-737` | 无 | 改用“当天已过目标时间窗口且未成功执行”判定；仅全成功或部分成功更新日期；按配置开关 `starttls` | Phase 4 |
| **TD-025** | **作用域 Token 死权限 (`tasks:write`/`search:read`)、只读触发 DB 写锁、分享爆破无限流与路由越层直连 Repo** | P2 | Auth / Shares / Routers | API 鉴权与分层架构 | `schemas/ingest.py:11-19`, `auth.py:218`, `share_service.py:296`, `routers/{tokens,knowledge,ingest}.py` | 无 | 清理或落地死权限、降低 `last_used_at` 写频、为 `/shares/{token}/verify` 加限流、抽离 `TokenService` 与 `TagService` | Phase 2 & 4 |
| **TD-026** | **插件非 SDK 导入、直穿 `MarkdownRepo`、缺 `category` 与异常捕获不完整** | P2 | Plugins 微内核 (38个) | 插件开发与运行时隔离 | `plugins/{project-retro-aggregator,secret-redactor,semantic-linker,plugin-scaffold}`<br>`frontend/js/plugin-loader.js` | TD-002, TD-003 | 统一从 `app.plugins.sdk` 导入并撤除直连 `MarkdownRepo`；补全 manifest `category`；前端增加异步渲染 catch 与 `api.download` | Phase 2 & 4 |
| **TD-027** | **前端列表与下拉硬截断 20/50/100 条且统计数量显示矛盾** | P2 | Frontend (`state`/`tasks`/`projects`/`problems`/`knowledge`) | 列表浏览与关联选择 | `state.js:17`, `tasks.js:288`, `projects.js:116-120,169,554`, `problems.js:182`, `knowledge.js:726` | 无 | 为看板、项目详情子清单、已解决问题补充分页或“加载更多”；改为远程搜索下拉框，统一 `total` 展示口径 | Phase 4 |
| **TD-028** | **附件删除不清理 Record Markdown Frontmatter 与更新记录不解绑旧附件** | P2 | Attachments / Records | 记录多媒体附件生命周期 | `record_service.py:292-293`<br>`attachment_service.py:76-87` | TD-016 | 支持差量解绑，并在删除附件时同步更新关联记录 Frontmatter | Phase 3 |
| **TD-029** | **内存分页、整包 ZIP 内存缓冲、`IN(...)` 999 参数上限及日志脱敏漏项** | P2 | Services / Repos / Sync | 大数据量性能与日志安全 | `record_service.py:420`, `share_service.py:137`, `sync_service.py:33-37,190`, `backup_service.py`, `token_repo.py:120` | 无 | `SyncService.get_logs` 改为流式尾部读取并补全 `webdav_user`/`llm_api_key` 脱敏；分块执行批量 SQL | Phase 4 |
| **TD-030** | **治理/架构文档多处与实际脱节及陈旧空库文件** | P2 | Docs / Repo Hygiene | 工程治理 | `docs/系统架构与设计文档.md`, `README.md`, `backend/data/worklog.db` | 无 | 在 Phase 2/5 统一刷新架构文档（38 插件、25 表对象、`.venv`/Docker 环境），确认后清理空库残留 | Phase 2 & 5 |
| **TD-031** | **核心 RAG/向量/插件安全边界负向单测缺失及 19 个插件缺活体 E2E** | P2 | Tests | 回归质量门禁 | `tests/` | TD-020 | 补全安全边界负向测试、RAG/VectorSearch 测试及剩余插件活体链路覆盖 | Phase 5 |

---

## 四、P3：代码整洁度与体验打磨（5 项）

| ID | 问题描述 | 严重程度 | 影响模块 | 影响流程 | 相关代码位置 | 依赖 | 建议解决方案 | 预计阶段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **TD-032** | **只写死表 `record_relations` 及重复逻辑清理** | P3 | Database / Repos / Services | 数据存储整洁度 | `database.py:152-164`, `record_repo.py:73-108`, `trash_service.py` vs `record_service.py` vs `backup_service.py`, `share_service.py:29` | TD-005 | 确认废弃后移除 `record_relations` 同步与死方法，合并 3 处回收站逻辑与 2 处过期判定 | Phase 4 |
| **TD-033** | **未知路由静默落回 Dashboard、切页无竞态取消、退出编辑丢改动 & 二次保存** | P3 | Frontend Core (`router`/`markdown-editor`/`reports`) | 全局导航与编辑保护 | `router.js:56-59`, `markdown-editor.js:201-225`, `reports.js:349-352` | 无 | 未知路由给出清晰提示；加导航 token 与脏数据离开提示；`saveNow()` 清除挂起定时器 | Phase 4 |
| **TD-034** | **轻量交互缺陷：速记可连击与跨日缺 `backfill`、Dashboard 复选未回滚、`apps.js` 打断输入法、删标签无确认** | P3 | Frontend Pages | 日常高频操作体验 | `app.js:78-198`, `dashboard.js:428-440`, `apps.js:194-203`, `knowledge.js:660,718` | TD-019 | 补全提交禁用、补录日期判断、复选回滚、局部刷新卡片列表及删标签确认框 | Phase 4 |
| **TD-035** | **Search/Notes URL 过滤参数未传递、空格密码边界、`authMediaUrl` 及 `LIKE` 通配符转义** | P3 | Frontend & SQL Utils | 深链与边缘输入 | `search.js:16`, `notes.js:101`, `login.js:28`, `share.js:283`, `utils.js:56`, `search_repo.py` | TD-014 | 对齐 URL 查询参数，规范空密码校验与通配符转义 | Phase 4 |
| **TD-036** | **`tests` 中 `sqlite3` / `TestClient` / `pymupdf` / `pytest_asyncio` 20 条废弃告警收敛** | P3 | Tests / Backend SQLite Adapter | 测试可维护性 | `backend/app/services/backup_service.py:352` 等测试运行输出 | 无 | 显式传入 ISO 字符串代替 Python `datetime` 对象绑定，消除 3.12+ 废弃警告 | Phase 5 |

## 五、2026-12-13 接管状态与验证依据

保留以上发现时的等级、影响、建议和阶段。下表按原编号补充现状，范围行适用于其中每一项。原表的复现与代码列是发现依据，解决证据须另附。没有独立关闭证据的项均继续保留，不根据全套测试通过自动关闭。阶段交叉项的计划与最新门禁见[综合矩阵](../02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)和[风险补充](../02-architecture/PHASE2_1_B_BATCH2_RISK_REGISTER.md)。

| 原编号 | 接管状态 | 可核对证据与剩余工作 |
|---|---|---|
| TD-001、003、007 | OUT_OF_SCOPE（本阶段），仍开放 | 矩阵第一节。agent-companion/backend/entry.py:246–247 仍有宽权限，外呼和问题转知识需各自验收 |
| TD-002 | 部分延期，未关闭 | 数据库生命周期代理的测试只覆盖部分边界，表级权限需专项核验，标签写回关联 WM4-04 |
| TD-004 | IN_PROGRESS | 2.1-A 同步与本地备份已有证据，WM1 见接管矩阵，sync_service.py:627–727 的拉取仍需 WM4-03 |
| TD-005、006、008 | 待 WM4，008 已有部分检测 | trash_service.py:30–168、tag_repo.py:126–168、integrity_service.py:104 起。检测不能代替级联、重建和恢复复测 |
| TD-009、011–014、019 | 开放，未取得逐项关闭证据 | 沿用各行代码与复现依据。search_repo.py 仍使用 LIKE，前端和业务链需专项交互验证 |
| TD-010、024 | 待 WM3 对应部分 | notification_service.py:686,745–785 与 database.py 的 notification_logs 约束，未见受控迁移入口。调度和邮件另需回归 |
| TD-015–018 | 部分基础设施已实现，未关闭 | 初始化确认、双写、元数据及恢复冲突参见原行和 WM4。严格检查已有 B 组测试，未证明历史数据可重建 |
| TD-020 | IN_PROGRESS | Batch 1 收集隔离与本次临时副本回归。保留原历史目录，未逐项证明 marker 和插件生命周期闭环 |
| TD-021–023、025–029 | 开放，未获整项验证 | 依原行复现与代码位置。附件关联见 WM4，ZIP 限额已有离线证据，未关闭性能和脱敏整项 |
| TD-030 | IN_PROGRESS | [接管报告](../02-architecture/CODEX_HANDOVER_REPORT.md)记录版本、插件数量和环境差异。历史库仅登记保护，未经授权不得清理 |
| TD-031–036 | 开放，未获整项验证 | 依原行证据。此次未跑实机测试，离线仍有警告，未将警告总数与历史类别逐条对应 |

后续按原编号追加日期、状态、实际验证命令与报告链接。跨阶段保留原发现，不重编历史编号。

## 2026-12-14 Module 1-R 增量证据

TD-004 中导入保护、回滚来源核实、同步锁竞争和受控解锁分项为 VERIFIED_OFFLINE。见[最终报告](../02-architecture/PHASE2_1_B_MODULE1_R_FINAL_ACCEPTANCE.md) §5～7。341 项收集，330 通过，11 项线上测试排除。保留同步全链路、生产部署和异地资源边界，未关闭整项。TD-002 仅增强连接生命周期，未验收插件表级授权。TD-005/006/008 及其他原有条目维持既有归属。用户 NOT_REVIEWED，生产 NOT_DEPLOYED。


## 2026-12-14 模块二至五离线复核

沿用[矩阵](../02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#wm5-offline)与[测试证据](../02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md)。TD-004 的拉取整批回退、TD-005 回收站级联、TD-006 标签写回和 TD-008 项目报告路径往返与重建均 VERIFIED_OFFLINE。TD-002 标签合并写回已覆盖，表级授权仍开放。TD-001、003、007 保持原范围。TD-010、024 的通知约束、投递退避和 SMTP 分项通过。TD-015～018 仅更新初始化确认、附件事务和已演练的文件与索引一致性分项。TD-020、030 的隔离和可追溯版本点有新增证据。其余条目未整体销项。

生产服务未升级，实际库仍为版本 0。用户主动初始化后保留本地空工作区及远端原内容。禁止以技术债清理为由改动真实数据。
