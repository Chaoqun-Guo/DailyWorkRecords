# 系统架构与设计文档

本文描述仓库中的实现。运行中的镜像、数据库版本和补丁见[项目状态](PROJECT_STATE.md)，长期取舍见[决策](DECISIONS.md)。系统面向单用户。网页、API 和业务调度共享一个后端进程，同步另有进程。不要在同一工作区横向扩展多个写入者。

主程序版本取自 [app.__version__](../backend/app/__init__.py)。FastAPI 与 OpenAPI、健康探针、系统配置、MCP 初始化和新加密包的清单及系统元数据共用此值。插件最低主程序版本按 FastAPI 实例版本比较。数据库结构版本、插件版本和备份格式独立管理，验真旧包不改写原标识。

## 运行拓扑与信任边界

```mermaid
flowchart LR
  U[浏览器与同源插件] -->|静态文件和 HTTP| A[FastAPI 单 Worker]
  X[采集工具与 MCP] -->|受限令牌| A
  V[分享访客] -->|分享码与可选口令| A
  A --> G[鉴权与维护门控]
  G --> S[服务与仓储]
  T[进程内调度器] --> G
  G --> P[PluginManager]
  P --> S
  P --> D[插件数据与配置]
  S --> W[worklog 正文与附件]
  S --> B[(SQLite WAL)]
  S --> J[撤销记录与备份]
  W -->|只读| R[sync 容器]
  R -->|定时或手动上行| DAV[内置或外部 WebDAV]
  DAV -->|显式预览与拉取| S
  S --> E[可选模型与通知服务]
```

[Compose](../docker-compose.yml) 将后端、同步和内置 WebDAV 分开。后端 Python 3.11、FastAPI、Pydantic、SQLite，前端使用原生 ES 模块。浏览器不持有数据库连接。插件后端与宿主处于同一解释器，插件前端能访问同源资源。声明权限只约束受控入口。外部模型、订阅、工单、消息和同步端点均会跨越本机边界。

## 启动与并发

1. [main.py](../backend/app/main.py) 创建应用。Settings 从环境及当前目录配置取值，检查根目录、测试环境与路径关系。启动检查单 Worker，再处理导入、附件和待完成的文件事务。前一层冻结后不继续启动业务。
2. 可写时检查库结构，创建所需目录，初始化表、认证与模型配置，装载插件，再启动调度循环。库状态由 [database.py](../backend/app/database.py) 的结构判断和 `user_version` 共同决定。旧结构需显式迁移。
3. 中间件管理请求标识和写门控。恢复锁期间，API 非 GET 请求仅放行登录与专用解锁路径，插件 API 也受限。仍要经过路由自己的权限检查。维护中不能靠另开进程绕开锁。
4. 进程内循环每轮先等待 30 秒，再检查通知、计划备份和插件作业。执行时间影响下一轮。自动内容 ZIP 按服务时区检查当日计划点和最近成功日期，在当天首次可执行时补跑。通知与插件仍各自判断是否执行。sync 的间隔、进程与日志单独配置。
5. SQLite 开启 WAL、外键与 5000 ms busy timeout。连接代理限制关闭后的操作。读使用 `db.read_conn()`，写使用服务已有事务。维护门控、SQLite 事务、文件撤销和同步锁各保护不同资源。

## 一条记录如何落地

```mermaid
sequenceDiagram
  participant UI as 记录页
  participant API as records 路由
  participant S as RecordService
  participant F as FileBatch
  participant DB as SQLite
  UI->>API: POST /api/v1/records
  API->>S: RecordCreate
  S->>F: 暂存 Frontmatter 与正文
  S->>DB: 事务内登记记录、标签、附件、双链与 FTS
  F->>F: 写撤销副本和标记，校验前像，替换后回读
  F->>DB: 写入同事务提交凭据
  DB-->>S: 提交结果
  S-->>UI: 经路由返回记录
  UI->>API: 按 ID 重新查询
```

[RecordService](../backend/app/services/record_service.py) 生成 UUID，将业务日期与创建时间分开。显式 status 优先，否则按 source 或 type 判断收件箱。标题、归属、时间等元数据与正文一同序列化，正文中的标签、附件引用和双链参与索引。更新时同时核对路径迁移、版本与旧引用释放。

项目筛选值与详情选择分开管理。变更项目时先检查未保存编辑，再清空旧选择，详情请求须核对当前选择或挂载节点。插件路由带项目 ID 时由宿主先验证。复盘使用 PluginContext.project_knowledge，详情走知识项目查询条件，计数按项目与知识 ID 的并集去重，不开放整张 wikilinks 表。

按 D16，FileBatch 写事务在目标存在性校验后检查记录与任务、问题的项目差异，也反查被移项实体的活动工作记录。冲突返回 409，未确认批次整体撤销。确认仅作为本次请求参数，不写入文件头或数据库。严格检查的 cross_project_links 列出有效跨项目关系，无法据此区分历史数据和已确认操作，不计为断链。无库表迁移。

收件箱转化由 RecordService.convert_inbox 在维护门控和同步锁内执行。单个 FileBatch 与 SQLite 写事务检查 inbox 状态、文件 ID、转化标记和归档路径，复用目标服务 stage_create 写实体和索引，移动原记录并更新同一行。原正文与附件绑定保持不变。失败沿用撤销日志。目标的 source_record_id 和原记录的 conversion（type、id）在各自 Markdown 文件头持久化，编辑时保留。来源关系独立于可改派的 task_id、problem_id 和正文双链，不写旧 record_relations 表，无需迁库。详情通过 inbox_links 按 ID 核对非删除行，不可用时保留历史标记。不得手改或丢弃这两个字段，旧版写回目标可能丢失来源。

项目、任务、问题和知识写入、里程碑文本、报告及历史版本沿用文件撤销日志。新关联在 SQLite 写事务内校验，保留未变的历史关联。回收站恢复记录、问题和知识时重算正文双链。任务不属于 wikilinks 表支持的来源类型。知识标题或正文改变会把旧值存到 versions 下，由 record_versions 按 knowledge 关联。

清理失效 API 令牌时，TokenRepo 只选取已撤销或已过期的 ID，在路由开启的同一写事务内用 executemany 复用单参数删除语句，失败整批回滚。操作不会自动触发。

[FileBatch](../backend/app/services/file_batch.py) 记录修改前后摘要和事务号。恢复时对照 `data/logs/files-pending.json`、`data/file_undo` 与 app_config 的提交凭据，决定核验提交结果或撤销。文件已被并发修改时拒绝覆盖，无法证明一致时冻结。附件、内容导入、插件安装各有不同日志与补偿逻辑，不能期待 SQL 回滚自动撤销任意磁盘写入。

## 数据模型与权威来源

|范围|持久化关系|排查重点|
|---|---|---|
|正文|worklog 下 inbox/ID.md 或 records/业务日期/ID.md，另有 tasks、projects、problems、reports、knowledge 等实体文件|按表内 file_path 核对正文和 Frontmatter，不能由标题猜路径|
|记录关系|records、record_versions、record_relations、record_tags、tags、attachments|附件实体与原名、时间、归属分别验真。版本和回收站也占空间|
|执行|projects 与 tasks、milestones、problems、records 关联|状态时间、里程碑来源、归档和删除语义按实体处理|
|知识与报告|knowledge_articles、knowledge_tags、wikilinks、report_metadata|双链目标、报告时期、项目归属和版本不能仅靠全文检索还原|
|检索|records、tasks、problems、knowledge、reports 对应五张 FTS5 虚表|[搜索仓储](../backend/app/repositories/search_repo.py) 用 LIKE 匹配索引内容。语义排序受候选窗口限制|
|控制信息|app_config、api_tokens、share_links、sync_status、notification_channels、notification_logs|配置、认证版本、凭证摘要、加密值和历史投递需要原库。日志并非完整数据库副本|
|扩展|plugins 为内置源码，data/custom_plugins 为安装代码，data/plugins 为私有数据|按 ID 核对清单、设置、数据、挂载及代码版本|
|备份与同步|data/backups、data/logs、内置服务 data/webdav|内容 ZIP、加密系统包、远端工作副本与归档各有用途，不能互换|

### 关系与删除语义

以下为核心外键的子集。数据库级删除规则仅在实际删除行时触发，归档、软删除和跨文件清理由服务单独处理。

```mermaid
erDiagram
  projects |o--o{ tasks : groups
  projects |o--o{ problems : tracks
  projects |o--o{ records : contains
  projects ||--o{ milestones : owns
  projects |o--o{ report_metadata : scopes
  tasks |o--o{ records : relates
  problems |o--o{ records : explains
  records |o--o{ attachments : binds
  records ||--o{ record_tags : tagged
  tags ||--o{ record_tags : labels
```

- 恢复演练复用 SystemBackupService，在服务端新建的私有临时目录还原，逐文件比对 SHA-256，核对当前 Schema 与严格完整性后清理。单进程仅允许一个演练。初始化日志额外绑定加密包摘要，冻结态只能请求只读诊断。未加载恢复出的代码，不调用解锁。
- 维护门按执行所有者登记最外层写入类别和单调时钟起点。嵌套不重复计数，跨进程仍靠文件锁。插件作业按插件 ID 原子检查间隔并占位，回调在互斥区外执行，结束必释放占位。
- 搜索页带项目条件，当前页的记录勾选随查询序号失效。仅提交所选 ID 至 add_tags，成功刷新标签候选和结果，查询状态独立于 AI 问答。
- 记录批量操作在同一 mutation、FileBatch 与 SQLite 事务内逐条暂存。整理时合并项目与追加标签，删除、恢复复用单条暂存逻辑。原子性限单个请求。
- 内容 ZIP 按导入策略预解压、归一化和检查重复 ID，超压缩比的成员改用存储模式。versions/实体ID/v数字.md 的不同版本分组检查。根层 worklog/ 与 DWR-EMPTY.json 为保留路径。空工作区只写格式标记，导入不落该文件。轮换前再读新包，阻止异常时间、非法份数和空包淘汰有效内容。此检查不涵盖目标库冲突及整机恢复。
- 自动 ZIP 在维护门控和插件共享锁内检查计划。单 Worker 内的可重入锁串行化计划修改、手动快照、删除与自动轮换，手动和自动快照均取跨进程同步锁。临时文件刷盘后，在 app_config 的 auto_backup_pending_zip 记录计划日、自动包文件名与 SHA-256，再以硬链接发布。完成轮换后同事务写入 last_auto_backup_date 并清除待确认记录。当天重试对已发布包比对摘要再完成轮换，文件缺失可重新生成。初始化备份资源时一并清除这两个字段。无数据库结构变更。
- 里程碑按 source_type 和 source_id 引用任务，包括能匹配任务的旧时间线引用。仅通过已鉴权的项目路由启用对齐，插件项目服务保持原有读取范围。网页项目详情和里程碑列表用 LEFT JOIN 一次取回同项目或无项目且未删除的任务状态。task_status 与 align_to 只在读取时计算。任务状态变化不写里程碑。手动对齐与普通修改复用 ProjectService.update_milestone，在维护门控和同步锁内开启 BEGIN IMMEDIATE，核对项目、来源和两侧预期状态，再用 FileBatch 提交 milestones.md 和 SQLite。完成时间取点击对齐时的服务端时间，改回待完成则清空。无表结构变更，旧版仍能读取已对齐结果。
- 项目物理删除时里程碑级联删除，任务、问题、记录、报告的 project_id 置空。删除任务或问题也会将记录上的对应引用置空。观察数据库之外，还需核对 Frontmatter、搜索项和页面关联。
- 记录物理删除时关联表级联，附件的 record_id 置空。仅凭外键不能判定附件字节是否保留。附件落盘以日期和 ID 命名，下载名另从库内取得。
- record_versions 同时覆盖 record、report、knowledge，以 entity_type、record_id 和 version_number 联合唯一。不能只按 record_id 判断版本归属。

### 从搜索词到结果列表

[SearchService](../backend/app/services/search_service.py) 按 types、tags、项目与时间组织过滤。fts 模式由 SQL 在标题与索引列上做 LIKE，转义通配符后在同一读快照内计数，UNION ALL 按更新时间、类型和 ID 倒序分页，仅为当前页构造摘要。混合排序和 RAG 仍取完整的关键词候选。记录按业务日，报告按报告日，任务、问题和知识按创建日筛选。[本地向量服务](../backend/app/services/vector_search_service.py) 将内容分词，对记录和知识各取最近 400 项、任务和问题各 300 项、报告 200 项，按 TF-IDF 相似度选取前 100 项。全文低分时对包含全部查询词的段落按相同 IDF 复核。hybrid 按实体类型与 ID 合并两个序列，使用加权倒数排名融合，再按分值、更新时间排序和分页。总数反映候选集，不能用于整库盘点。索引重建期间服务拒绝查询。问答入口另在 knowledge/rag-ask，需要区分检索材料和模型生成内容。

### 跨模块写入和回读

- 记录详情为每次加载创建独立编辑区，延迟保存只读取本次字段。下拉列表缺项时保留原关联 ID。任务和问题更新通过 FileBatch 与数据库事务提交，HTTP 路由根据同一次更新前后的状态派发完成或解决事件。
- 项目页分页读完关联数据，汇总统计不受列表页长限制。手写总结由 `GET /api/v1/projects/{id}/summaries` 在目标项目 summaries 目录按类型和项目 ID 读取。自动报告单独使用 report_metadata 和报告版本。周报引用当期日报现有正文，重新生成同步报告日期和起止日。
- 初始化写入前持久化 files-pending.json，期间阻断同步。删除记录前快照附件归属，再扫描保留实体和历史版本，保护系统 URL、相对路径和元数据所引用的附件。清回收站时清理对应分享。部分文件及插件操作在 SQL 提交前执行，重挂等在提交后执行。严格一致性通过才撤销标记，异常或启动发现未完成标记时冻结，见 D14。
- 初始化由 app/plugins/reset.py 从扫描结果装配声明式 reset_policy，绑定来源与清单摘要。plugins_data 要求逐项给出 ID 与摘要，维护门、导入锁和同步锁内先校验全部目标、链接及需改写的定义，再按既有规则建立验真恢复点。仅清理所选目录、相关事件与调度历史、导航 recent 的对应项。默认按声明保留文件或原子改写列表中运行字段。未发现或已卸载的遗留目录不自动清理。plugins_config 仅清理插件设置、启停、排序和内置卸载标记。仅重挂所选插件，合选全局配置时统一重挂并重新读取调度间隔，仅重置配置时按插件 ID 保留执行统计和日志，不复用旧回调。system_prefs 单独重置整个导航偏好。插件重挂失败返回错误，文件与数据库跨阶段操作仍需保留并核验恢复点。

RSS 和今日热点在单 Worker 内以来源 ID 标记最新拉取。网络等待在数据锁外，落盘前在锁内重读列表与缓存，合并仍有效的结果。编辑地址、移除来源或较新的同源拉取使旧结果失效，热点停用时也失效。各 JSON 文件独立原子替换，不提供跨文件崩溃事务。热点预设仅在源文件不存在时初始化，空数组表示用户已清空。

本地插件调试入口通过 SDK 服务映射执行实体工具，外部 MCP 网关单独验证令牌和作用域。站内与外部剪藏均在保存后发出 clip.saved。订阅者与来源写入各自提交，流水线中途异常不重放前序动作。演示历史的读改写使用单进程锁与原子替换，异常文件留待核验。

### 兼容与重建

record_relations 为历史兼容表，现行关系来自记录外键和 wikilinks。重建在同一事务内用临时表暂存旧行，重建后仅回填记录及对应任务、项目或问题仍存在的原行，保留原始 ID 和时间，不推断或新建历史关系。无原库时，内容 ZIP 无法恢复这张表。当前库版本仍为 v1。重建时对 YAML 日期和时间显式采用原 SQLite 适配器格式，日期为 ISO，时间用空格分隔且保留时区。分享和 API 令牌统一按 UTC 判断到期，缺失时区按 UTC 解读。

## 浏览器、协议与接口索引

每次路由渲染有独立 DOM 子树。导航序号和当前哈希校验排除迟到的保存结果，只有成功到达的路由更新最近使用。路由切换先检查挂载中 Markdown 编辑器的修订号，等待串行保存队列。旧页面的网络请求可能继续执行，隔离渲染不撤销已提交的写请求。

[app.js](../frontend/js/app.js) 注册核心页面，[router.js](../frontend/js/router.js) 将 Hash 分为 route、param 和 URLSearchParams。页面使用 state.js 的共享查询数据。项目列表单独读取，以最后发出的请求为准。标签、任务与问题分别保留最近成功结果。[项目筛选](../frontend/js/project-filters.js)在进入相关页面时读取项目，回到窗口或聚焦筛选器时只更新选项，保留选中 ID。列表由各模块按 project_id 请求，分页由服务端过滤后计算。插件加载器合并导航、挂件、实体动作与偏好。Service Worker 的资源缓存不能保证断网写入。登录跳转只负责导航，权限由服务端执行。

[api.js](../frontend/js/api.js) 在请求路径前添加 `/api/v1`，普通成功体含 code、message、data、request_id，调用者取得 data。分页含 items、total、page、page_size、total_pages。错误分支检查 HTTP 状态、业务码及 detail。下载、公开分享和 MCP 应分别核对各自协议。下表按 `backend/app/routers` 文件名列出职责，参数与返回以对应装饰器和 `backend/app/schemas` 为准。

|模块|接口与职责|
|---|---|
|system|/system/health、config、integrity-check、recovery、initialize、llm-config 与 /auth 下的登录、注销、校验和改密|
|dashboard|统计、首页聚合与 layout 布局|
|records|记录、inbox、batch、分类、转化、版本、回滚和关联|
|entity_events|内部通知工具，供直接创建与转化共用，提交后分发目标创建和记录更新事件，无独立 HTTP 入口|
|attachments|上传、按 ID 取文件、删除|
|tasks|任务、today、overdue、history 和状态 PATCH。两条历史查询入口共用 TaskService.list_tasks 与 TaskRepo 的 history 过滤，按未删除且状态为 done 查询。默认用 SQLite julianday 统一时区后按完成时间倒序，同一时刻按截止日倒序、ID 升序稳定分页。缺失完成时间不推断。active 独立按截止日和状态判断。视图切换不迁移文件或改写任务|
|projects|项目、任务、记录、时间线、里程碑、知识关联、归档、阶段总结写入|
|problems|排查、状态 PATCH、相关记录、ai-suggest|
|reports|日、周、月、项目生成，版本、回滚、导出、ai-polish|
|knowledge|文章、标签、图谱、反向引用、联想、模型辅助及 rag-ask|
|search|跨实体检索、过滤与排序|
|trash|跨实体恢复与永久删除。列表查询在 records/trash|
|tokens|采集和工具令牌的签发、撤销与清理|
|ingest|inbox、clip、bot-webhook 等外部入口|
|mcp|POST /mcp 处理工具协议，写工具另核作用域。任务状态工具缺口见任务表|
|shares|/shares 管理分享和批处理，/public/shares 按码访问、验证口令|
|notifications|渠道、测试、计划、手动触发及日志|
|plugins|清单、排序及偏好、启停、配置、ZIP 安装、调度和动态扩展|
|sync|概览 overview 和完整诊断 status 共用 SyncService.get_status。配置页先核实恢复状态，再读取配置，单独加载概览与冲突列表。另有请求上行、连接检测、日志、差异与拉取。|
|backup|内容导入导出、快照计划、索引维护及系统包创建、验真、隔离演练、下载|

## 身份、同步与故障边界

- [auth.py](../backend/app/auth.py) 初始化管理员验证信息，JWT 使用 HS256 和版本检查，有效期七天。改密后检查旧会话失效。外部 Token 按摘要、有效期和作用域检查，受限入口也可接受管理员 JWT 的完整权限，采集令牌不能反向访问管理员接口。分享口令仅适用于指定分享。
- 插件正文扫描通过 ctx.iter_markdown 的受限域查询和 MarkdownRepo 完成。目录、扩展名和正文 ID 必须与授权实体一致。
- 插件连接在交付代理前安装 SQLite authorizer，按业务表白名单限制查询及写入。检索与 RAG 限定声明域。插件外呼经 SDK 在传输时核验所有解析地址，连接已核验 IP 并保留主机名及 TLS SNI。插件仍在同进程内运行，只安装可信代码。
- 插件管理器在执行入口前验证 backend.subscriptions，入口完成后绑定当前上下文。列表按实际挂载和运行时订阅表显示主题。卸载清回调，失败升级按原安装事务重新装配。事件嵌套上限按 ContextVar 分开计数，独立调用不互占深度。
- [插件管理器](../backend/app/plugins/manager.py) 负责发现和挂载，SDK 代理、调度、事件与前端资源契约见[开发手册](PLUGIN_SDK.md)。应用配置密钥与系统包密钥分离。[系统备份服务](../backend/app/services/system_backup_service.py) 用 PBKDF2-HMAC-SHA256 派生密钥，通过 AES-256-GCM 保护归档。验真时还需校验内部清单和数据库逻辑指纹。
- [同步脚本](../sync/sync.sh) 只读工作区并写共享日志。后端 [SyncService](../backend/app/services/sync_service.py) 对照状态文件与数据库的事件时间，按清单判断拉取差异。手动拉取先 GET remote-preview，再由用户输入 PULL。POST pull-merge 必须带 confirm_text，确认仅表示同意本次操作，不锁定预览快照。上行计数基线与拉取清单用途不同。copy 保留远端独有文件，mirror 可能删除。内置 WebDAV 与主数据同宿主。
- 请求故障按时间和 request_id 关联服务日志。同步另看状态文件、计数和锁。导入按 tx_id 查结果，冻结时保存所有证明材料。处置和回退见[运维手册](OPERATIONS.md)。

## 查询、追溯与运行诊断

精准检索用 SQLite 3.35 及以上的 MATERIALIZED CTE 复用窄键集。每个实体来源只做一次匹配，键包含 FTS rowid、类型、业务 ID 与更新时间。同一读事务获取总数和页键后，按命中类型批量取回正文，再按页键顺序生成摘要。减少重复 LIKE 和排序临时正文，仍需遍历关键词候选。全量融合路径沿用原投影。性能对照见 tests/test_workflows.py。

追溯按需调用 SearchService 所在模块的 trace，读取收件箱转化文件头，再按 SQLite 快照核对活动目标、record_relations、记录外键、已解析双链和索引中的显式标记。入向标记按类型扫描索引，出向从本条提取。单个目标只显示最高优先级关系。统计周期按记录日、已完成任务完成日和已解决问题解决日匹配日报、周报、月报。周期与同项目为动态上下文，未持久化历史采纳推断。浏览器常用搜索由 localStorage 单独维护，勾选 ID 仅在搜索页内存中存活。

演练写入由管理员 POST 包装，app_config.auto_backup_drills 表示键名 auto_backup_drills 对应的限长 JSON，事务内读改写。冻结诊断直接调用只读还原核查，绕过履历写入。插件诊断从已发现清单、当前挂载、启停、调度和事件环形记录计算，沿用单进程生命周期。无新增表或生产迁移。

### 巡检、生成依据与监控

- 单 Worker 调度每轮检查自动巡检开关，默认关闭。到期后由 Inspection 获取维护门，排空写者并再次核对日期。原库严格检查和最新加密包验真分开记录异常类别，在 app_config 中保存 auto_backup_inspect 开关与 auto_backup_inspection_result 最近结果。沿用冻结保护，失败不修复。工作台在读取今日任务时附带最近提醒。
- 任务聚焦由 TaskRepo.list_today 已有范围派生，稳定分组保留组内原顺序。问题详情通过既有任务或文章创建接口写入来源标记。搜索跨页改项目沿用 records/batch 的 assign_project 文件事务。只提交勾选 ID，不按关键词批改整库。
- ReportService 生成时将分组 ID 写入 Markdown 文件头 generation_sources。日报待办取实际展示的前八条，周报包含引用的日报，月报含统计输入，项目报告包括用于总数的记录和未取消任务。编辑延续、再生成替换、回滚取目标快照。查询时核对文件 ID 和版本，分类型批量解析当前有效标题，不推断旧版本来源或创建新表。
- PluginManager._assembly 用有向图排列启动和初始化的候选，实际重装仍限已选范围。缺失、版本异常和环在诊断中可见。直挂目录、插件数据与导航偏好不由装配器改写。
- 受控 SQLite 游标计时覆盖 execute、executemany、executescript 和 fetch 系列，按单次驱动调用统计，逐行迭代不逐项计数。保留最近 20 次至少 100 ms 的样本，按动词白名单分类，不存 SQL、参数、游标或连接详情。统计限本进程当前库实例。

## 项目上下文与一致性

- 项目详情从 SQLite 和对应 README 汇合。POST /projects 的 template 可取 blank、research、delivery。模板任务及独立里程碑与项目共用文件撤销日志和 SQL 事务，提交后才分发任务事件。PUT /projects/{id} 保留正文和扩展文件头。plan 包含 goal、start、end 及以任务 ID 映射前置 ID 的 predecessors。网页随更新提交 expected_plan，计划冲突返回 409。修改依赖须同项目、无环。
- project_activity 在状态变更事务中写 app_config 的 project.activity:{id}，仅保留最近 500 次类型、标识、状态与时间。时间线只解析当前项目可见实体的标题。迁出、回收或删除后不展示原事件，项目彻底删除或初始化时清理对应键。页面按时间线计算趋势。
- GET /projects/{id}/progress 与 ReportService.generate_project_report 共用 project_activity.project_snapshot。在写锁内用一次 SQLite 读事务取当前主归属有效实体和里程碑，核对项目 README 标识与计划。按应用时区和记录日期汇总，按实体 ID 关联记录和状态。进展接口只返回项目内有效前置指针，失效项保持等待。编辑仍用项目详情原计划作并发比较并确认清理。报告从快照渲染，沿用版本与来源保护，排除插件事件、记录正文和外项目条目。
- PluginManager 以私有项目和实体标识筛选近期事件，再与当前有效实体求交。仅展示受支持主题、来源、时间、失败插件和已核对的流水线目标。复盘成果由插件按历史与当前归属独立查询。两者不新增索引、事件持久化或后台写入。
- 知识主归属在 knowledge_articles.project_id 与 Markdown。独立引用在 wikilinks（project → knowledge），列表和检索用并集，图谱显示关联。项目或文档永久删除时清理对应边。原库原地重建索引时在同一事务暂存并恢复有效引用。回收中的项目仍是历史关联目标，严格检查验证索引路径和文件，新增关系要求活动实体。
- 复盘正文、索引与插件目录的 retros.json 共用 FileBatch。固定内部目标只映射到该插件历史，单进程锁串行化历史操作。回执保留期内，重复 UUID 和相同请求回读原目标，内容变化拒绝。提交后事件失败记录警告，不重复写入。事件边界见插件手册。

### 项目跟进、回收与写入竞争

项目列表按需用 SQLite 在同一查询内合并未删除的 todo、doing 任务和 pending、missed 里程碑，关联问题使用原有未解决数。逾期和七日窗口以系统时区日期计算，未排期项只进入待结清单。结项检查从详情及原分页面板读取实体，不保存派生计数，不改变项目或任务状态。

编辑器离开前等待保存队列，项目更新在写锁内与 README 正文、资料旧值和原计划比对。知识解除时在事务中比较主归属与引用角色。手写总结在文件事务内核对项目。生成或编辑项目报告取得写锁后复查所属项目及 summaries 路径，防止回收操作后重建旧目录。

报告可见性由 report_repo.visible_report 统一限制。详情、列表、关键词、语义候选、混合检索及公开分享排除回收路径和无有效项目的项目报告。内部还原与完整性检查保留原索引及正文。分享列表按当前目标可用性计算暂停，撤销和过期优先，暂停不写回链接或改变截止日。

### 项目工作分解与关键路径

计划沿用项目 README 与 expected_plan。层次和前置关系是两个独立的有向无环图。schedule 只统计待办和进行中，以今天与计划起日较晚者开始，按拓扑顺序累加自身剩余天数，所有最长链均标为关键。已完成前置视为释放，取消或移出视为不可用。存在无法计算的活动项时不输出总工期。

### 工作记录关联推荐

record_matches 对已保存记录提取连续中文双字及英文数字词，以候选标题命中比例排名。只查当前主归属，过滤现有关系。在 mutation 内重新读取记录指纹、候选和标题，按原记录文件事务写入，提交后通知。候选正文不返回，不调用模型。

### 流水线执行历史与失败重试

流水线插件在既有互斥锁内先原子记录执行占位，再触发单个动作并记结果。仅同步互斥锁在进入写操作前抛出的 SyncBusy 可进入重试候选。重试核对来源、项目与规则指纹，在一次原子写入中消费旧凭据并保留新动作。动作与文件不能跨介质原子提交，中断保守标为未知，禁止盲重放。

### 项目驾驶舱

仅开启 include_follow_up 的项目列表在同一读事务中批量读取项目聚合、有效任务归属和已留存转换。按 14 个自然日补零，不补造历史。健康度为列表跟进信号，不改变业务状态，不含详情页独立的依赖分析。

### 跨项目报告与阶段对比

报告编辑器串行保存并传递上一版号，页面转换等待未决写入。报告服务在文件批次写锁内检查调用方版本和数据库记录，跨项目生成在提交事务中重新计算正文和来源，两次结果一致才写入。冲突不推进版本。回滚检查快照身份、版本及周期，复制历史日期和来源，保留当前版本为历史。记录的标签与双链解析忽略反引号及波浪线围栏，未闭合时忽略至文末。

基线在采集及读取时验证日期。读取异常保留原值参与修订摘要，进度返回 `review.baseline_error`，治理预览单独标记该项目。显式重设仍须当前修订值和确认，不在读取或重建时自动修复。

portfolio 按当前主归属读取两段统计，记录按业务日期，任务与问题仅计当前完成或已解决且对应时间落入窗口的项。复用 weekly 类型和版本服务，独立文件名由模板、两端日期与项目集合摘要组成。来源保留项目和统计所用实体，不引用其他项目日报正文。无数据库迁移。

### 全局数据治理预览

治理预览汇集 check_strict 的数据库、文件、关系、附件、索引结果，并通过独立只读事务查询附件归属、里程碑来源和已绑定双链的缺失目标。无归属不等同于可删除。盘库扫描不是跨文件系统的原子快照，保留原严格检查判定和回收规则。


### 项目计划、关联与事件核查

项目 README 文件头在 plan 旁保存单份 baseline，包含时间、基线任务 ID 到计划日映射、完成数、目标日与预测。进度接口按当前归属计算相交范围，移出项不显示原标识。计划修订标记涵盖项目 ID、当地日期、计划、基线和任务标题、状态及截止日。模拟和提交复用 schedule，独立计算各链完成日，不完整时保留可算的任务日期，隐藏总预测。

模拟在读事务运行。保存时在维护门控、同步互斥和文件批次事务中重新取任务及原文，复核标记、模拟参数和原文件，保留正文原字节。失效计划与治理预览共用成员判定，只移除键或目标已失效的计划字段。预览与写入分开，无数据库迁移。外部编辑器不受应用锁约束，避免同时编辑。

项目进度在同一读事务聚合当前项目内记录关系和已解析双链，按实体类型与 ID 配对去重，保留箭头方向。工作量使用当前有效行和项目转换记录，日期补零，任务完成存量与驾驶舱的完成事件次数可不同。流水线插件对事件流仅投影元数据和订阅成败，独立于持久执行历史，不自动重试。

### 计划排期与本地推荐

项目进度在原有单次读事务内按前置任务结束日与估时计算起止日。对起始日加一、末日后一日减一，按序数扫描得到成员不变的区间，包含首尾两日。前端仅筛选已有快照。比对实际进展仍用基线与工作量历史。

记录详情返回本地分类线索，采纳时在原文件批次内重算建议、校验类型、状态、日期和正文等修订信息，复用更新服务。复盘只检索同项目有效记录的元数据。推荐按原评分、命中数与标识顺序流式取前三。记录列表在同一读事务内按最多 400 个 ID 分组查询标签与附件，分开聚合避免多表乘积，同序键以记录 ID 降序决胜。正文摘要仍从 Markdown 读取。

插件启动及重装按拓扑次序传播已知装载错误。失败后清理注册资源，保留进程内错误类别供清单重扫使用。事件对各订阅器深拷贝参数。备份巡检复用已有配置键保存包名、密文摘要和演练核对状态，旧巡检无此字段。无库结构变化。
