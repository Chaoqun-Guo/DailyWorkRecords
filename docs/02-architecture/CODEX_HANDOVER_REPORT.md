# DailyWorkRecords 项目接管报告

2026-12-13 · Antigravity → Codex · Phase 2.1-B · 本地工作树审计

## 1. 结论与停止点

**项目管理交接完成，Module 1 尚不满足整体验收门禁。** 代码、测试、历史设计和原验收记录均已保留。当前可复现已有离线结果，可进入获授权的验收差距复审。没有授权修改实现、测试、生产配置或数据，未推进任何工作模块。

已恢复阶段、依赖、工作树与运行镜像之间的关系。无法完整恢复未提交改动的逐行作者及顺序、全部用户签收记录、生产镜像内逐文件版本或未保存的历史过程输出。现有结果不能证明容器 Secret 兼容、真实浏览器交互、全部故障窗口和异地恢复。下文对生产只做观测，代码结论指当前本地工作树。

## 2. 环境和来源

- 工作目录就是 Git 根 DailyWorkRecords。macOS 27.2.1，Darwin 27.2.0 arm64。系统 python3 和 .venv 为 3.15.3，未激活 Conda，已列出 base 和四个命名环境。Makefile 使用 .venv，backend/Dockerfile 以 python:3.11-slim 运行 uvicorn。保留 Python/Conda 约束，未迁移环境。
- .venv 元数据对照 backend/requirements.txt，15 项直接依赖版本均在约束内，未另验全部 extra。FastAPI 0.165.0、uvicorn 0.55.0、Pydantic 2.14.4、pydantic-settings 2.16.3、cryptography 51.0.1、httpx 0.29.0、pytest 8.4.2、pytest-asyncio 0.26.0。Docker CLI 29.10.2，Compose v5.8.1，`docker compose config --quiet` 成功。未安装或升级依赖。
- Git main，HEAD `e946a16e24471e824702bffc9e45a86754a606db`（12-08，插件、MCP、混合搜索、PWA、SDK 等），本地 origin/main 同点。前两次提交为 1521032（12-07，筛选、批量、初始化和插件）与 3281523（12-05，V2.2 初版）。无 tag。未 fetch。README 和架构文档的 18、用户手册标题的 19 与实测 38 个 plugin.json 不同，代码随提交继续扩充。FastAPI 和 routers/system.py 仍声明 2.0.0。
- 接管前 `git --no-optional-locks status --short -uall` 有 134 M、60 ??，暂存为空。跟踪差异 +11087/−1554，backend 23、frontend 3、plugins 99、sync 1、Compose 1、tests 7。未跟踪包括 .agents 3、根治理文件 3、backend 4、docs 42、tests 8。未将这些变动计为接管开发成果。
- **有代码和报告支持**的工作包括 Settings、路径护栏、备份、同步、维护门控和导入事务。四个未跟踪后端文件为 services/{import_tx_service,system_backup_service}.py、utils/{maintenance_gate,safe_archive}.py。模块一 3 组新测试和另外 5 份配置、基础设施、插件、同步、备份测试均在现场。**部分完成**见下文 WM1。**无法逐项确认**的插件批量编辑、样式、平台功能和测试调整保留原样，离线通过不能证明全部实机交互或责任人。旧报告中的“未改动”指当轮与其起始工作树相比，不能解读为与 HEAD 一致。

### 文档与规则继承

接管前扫描 README 和 docs 下 73 份 Markdown，含根目录需求与手册 6、01-audit 8、02-architecture 32、remediation 2、superpowers 计划及设计 21、test-reports 4，未发现同名 Markdown。按业务范围、修订记录、文件时间、历史部署标识和实际符号交叉判定。未跟踪报告无 Git 版本链，mtime 仅作辅助。

| 来源 | 处理和有效范围 |
|---|---|
| AGENTS.md 原 1–11 节、GEMINI.md、REMEDIATION_SCOPE.md、.agents/rules/01-remediation-governance.md | 保留技术基线、六条工作流、业务闭环、数据和 Git 保护。GEMINI 作为历史背景，长期约束汇入根规则 |
| .agents/rules/02-readonly-audit-guard.md 与 .agents/skills/system-audit/SKILL.md | 沿用只读审计方法和禁改边界。Phase 1 输出目录约定仅用于该阶段，本轮按用户指定交接文件落盘 |
| docs/remediation/GOVERNANCE_BASELINE.md、audit-report.md、01-audit | “待 Phase 1”、文件更名等为历史时间点。保留早期故障、审计、债务和验收证据，不能据此重启旧阶段 |
| Antigravity 的规则发现、斜杠命令和专用代理 | 工具配置不迁为 Codex 授权或自动动作。根目录存在 .agents/rules 和 skills，未见 .agent、.codex、.github、CLAUDE.md 或独立 workflows。未删除原配置 |
| [2.1-B 预检](PHASE2_1_B_PRECHECK.md)、[整改方案](PHASE2_1_B_REMEDIATION_PLAN.md)、[总风险](PHASE2_1_B_RISK_REGISTER.md) | 12:44 的 Settings 忽略错参、直接解压等是整改前事实。Batch 1 验收和当前代码优先用于判断进展 |
| [Batch 2 设计](PHASE2_1_B_BATCH2_DESIGN.md)、[测试计划](PHASE2_1_B_BATCH2_TEST_PLAN.md)、[专项风险](PHASE2_1_B_BATCH2_RISK_REGISTER.md)、[最终设计评审](PHASE2_1_B_BATCH2_FINAL_DESIGN_REVIEW.md) | 16:00–16:03 形成有条件通过意见。保留模式、风险与故障定义，按后续修订补足数据库、附件、密钥、锁及迁移条件 |
| [Batch 2-A 验收](PHASE2_1_B_BATCH2_A_ACCEPTANCE.md)、[综合计划](PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md)、[三轮修订](PHASE2_1_B_PLAN_REVIEW_CHANGELOG.md) | 16:19 为基础设施快照。16:43 修订定稿统一五模块，取代原批次执行顺序。设计权威仍为该计划和已确认决策 |
| [模块一准备](PHASE2_1_B_MODULE1_IMPLEMENTATION_PREPARATION.md)、[原实施报告](PHASE2_1_B_MODULE1_IMPLEMENTATION_REPORT.md)、[综合矩阵](PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#codex-wm1) | 16:50 准备时尚缺 ImportTxService。17:20 的实施报告、矩阵及现场服务和测试证实后续已实施。原文保留，新的复核限定 VERIFIED 的实际覆盖 |

早期备份、部署、同步和各批次的测试、生产、用户验收状态详见[项目状态](../PROJECT_STATUS.md)。未找到独立项目 CHANGELOG 或 ADR 台账，原 PLAN_REVIEW_CHANGELOG 只记设计审查。增设[项目变更记录](../../CHANGELOG.md)，继续引用原决策，未另立 ADR 或债务编号。

## 3. 实际架构与调用链

下列 Python 路径相对 backend/app。用户数据归属由路径解析和挂载共同确定。

### 运行与边界

1. config.py 的 Settings 从构造参数、进程环境、工作目录 .env 和默认值解析，大写别名、extra=forbid，路径 resolve、危险目录和嵌套检查。pytest、测试环境及测试凭证信号保护仓库和容器的数据根。get_settings 缓存，测试切换需重置。根 .env 指向 ./worklog、./data，未发现当前 shell 的同名工作区覆盖。生产 Compose 显式映射 /app/worklog、/app/data、/app/plugins。插件路径和直接文件访问还需外层隔离。
2. main.py:131–153,226–290,330–341 构造时设置滚动日志、Database、PluginManager，注册 API、插件路由与静态资源。普通导入可能创建应用，测试运行时可懒加载。lifespan 在接收流量前执行单 worker 检查、目录准备和导入恢复，冻结时跳过 Schema、认证初始化及 LLM 配置加载。路由注册和插件入口加载实际早于 lifespan，与定稿“挂载前恢复”有时序差距。后台循环在门控下调度通知、内容备份和插件任务，关闭时取消。
3. frontend/index.html → js/app.js、router.js 哈希导航 → pages 与 components。api.js 统一 /api/v1、鉴权、FormData、错误和下载，401 清会话，state.js 保存查找表和保存状态。refreshLookups 捕获异常后未提示。plugin-loader.js 注册页面、侧栏和挂件，apps.js 及 settings.js 管理插件偏好、安装、恢复等。FastAPI 服务静态资源。PWA 和 Node 语法测试不替代浏览器验收。
4. API 经 routers、schemas、Services 与 repositories 访问 SQLite 和 MarkdownRepo。并非所有路径都经独立服务，标签管理仍有直接仓储调用。auth.py、请求 ID、异常响应、日志和维护中间件横跨模块。插件由 manager.py 扫描 plugin.json，加载 backend/entry.py、前端资源、事件订阅和任务。权限代理受限但不代表进程隔离。

### 业务与数据

| 工作流 | 当前实现和残余差距 |
|---|---|
| WF-01 采集 → Inbox → 整理 | notes.js / records 与 ingest → RecordService.create_record、classify_inbox。Inbox 是记录视图。先写 Markdown，再事务更新索引、关系、附件、双链与 FTS（record_service.py:133–180）。整理和跨实体转换仍受 TD-011 约束 |
| WF-02 笔记 → 项目 → 任务 | ProjectService.create_project、TaskService.create_task/change_status 写项目 README 和任务文件并维护库中关联。完成任务与里程碑联动不能从状态更新推定，见 TD-012 |
| WF-03 问题 → 解决 → 知识 | ProblemService.change_status 与 KnowledgeService.create_article 分离。问题已解决不足以证明知识文章已生成。TagRepo.update_tag/delete_or_merge_tag 只改库的路径有重建漂移风险 |
| WF-04 记录 → 报告 | ReportService.generate_daily/weekly/monthly 汇总数据，写报告、版本与 report_metadata。分页、定稿等限制见 TD-013/023 |
| WF-05 项目 → 时间线 → 复盘 | projects.js、项目里程碑、时间线与 create_summary，另有 generate_project_report。写摘要与报告登记不是同一调用链，软删除和刷新回读待验证 |
| WF-06 搜索 → 历史实体 | SearchService、SearchRepo、向量与 RAG 服务。建有 records、knowledge、problems、tasks、reports 五组 FTS5，但 search_repo.py:49,100,144,188,237 的主要关键词条件仍为 LIKE。Dashboard 聚合和只读分享另有入口 |

- worklog 内 UTF-8 Markdown 和 YAML Frontmatter 是内容权威，涵盖 records、projects、tasks、problems、knowledge、reports，另有 attachments 原件、trash 和 versions。markdown_repo.py 与 utils/file_utils.py:53–89 用目标目录临时文件、文件 fsync、replace、目录 fsync。单文件原子性不覆盖整个文件和库事务。普通服务双写仍有补偿缺口，如 record_service.py:266–271。
- database.py 定义 20 张普通表与 5 张虚拟表。WAL、外键及事务写锁支持数据访问。SQLite 持有 app_config、授权令牌、分享、通知渠道和日志、同步状态等独立信息。附件原名、时间、部分关系和历史字段无法只靠文件无损推导。BackupService.rebuild_index 先初始化再清理可衍生表并扫描文件重建，保留应用配置等，不能作为原库回滚。IntegrityService.check_strict 检查 SQLite、外键、文件与索引、引用、Frontmatter、重复 ID、附件、FTS 和传入清单。
- 可变插件私有文件在 data/plugins，安装代码在 data/custom_plugins，配置和部分状态在 app_config，路由、订阅、作业等存在内存中。内置 plugins 目录是代码。manager.py:1208–1309 有普通门控与安装暂存，未形成 WM2 的 L-PLG 和完整运行时回滚。
- AttachmentService.upload/delete 使用门控并操作原件与库。删除仍有直接 unlink，AttachmentTxService 只见未来钩子。TrashService.restore/permanent_delete 和 BackupService.cleanup_trash 分立。SystemInitService.preview/initialize 有路径检查，routers/system.py:234–239 的确认条件和已初始化系统强制恢复点仍待 WM4。NotificationService.send_custom 默认事件与 notification_logs CHECK 存在不匹配，定时分支提前记录日期。未发现 app/cli/migrate，不能假定已迁移。

### 备份、恢复与同步

- 内容 ZIP 由 BackupService.export_zip 遍历 worklog，排除临时及 .sync 文件，受 L0 保护。导入和本地 ZIP 恢复进入 ImportTxService。完整系统包由 SystemBackupService 使用受管 SQLite 在线快照、worklog、plugins_data、custom_plugins、可用的非秘密配置和清单生成，PBKDF2 与 AES-GCM 加密并校验。排除 .env、备份主密钥、既有备份、日志、WebDAV 等。内置代码和外部秘密须另行具备。
- restore_system_backup 面向明确的隔离目标，恢复 DB、worklog、插件数据及安装代码。在线导入失败走 undo 和必要的快照原库恢复，不等同于部署整机。系统包创建内部独占 L3，外部无租约时先取 L0-M。显式传入 > 文件 > 环境变量的历史实现与定稿 §3.1 有差距。四个相关 HTTP 写入口已显式拒收 X-Backup-Key。2.0.1-R 历史调用方式不得沿用。
- Compose 默认网络 dailyworkrecords_default。backend 的 worklog 和 data 可写，plugins 只读。sync 只读映射 worklog 到 /data/worklog，读写 data/logs 到 /var/log/rclone。webdav 读写 data/webdav 到 /data/webdav。后端也能通过整个 data 挂载看到这些子目录。宿主工作区与 WebDAV 数据的设备号相同。项目 .env 目标主机为 webdav，未输出凭证。
- sync/sync.sh:176–365 以共享日志目录内 sync.lock 做跨容器排他协调，检查挂载、源结构、数量和收缩比例，预演删除、解析失败拒绝、数量与比例熔断、超时、max-delete、update 和 .sync/archive 归档。filter-rules 排除临时、冲突和 .sync。SyncService._sync_lock 对应 data/logs/sync.lock，历史报告简称 .sync.lock，不另设锁。pull_merge 复核内容并写入或生成冲突副本，再重建索引，仍缺全量暂存和失败事务（627–728）。未主动触发同步。
- 本地备份、同机 WebDAV、异地灾备分别追踪。前两者不能抵御同机丢失。用户已确认密钥另存。OFFSITE-01 至 03 按[原方案](OFFSITE_BACKUP_PROPOSAL.md)等待资源，不外传、不演练，不计技术通过。

## 4. 模块一恢复点与验收边界

**唯一逐项状态表为[综合矩阵新增九行](PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#codex-wm1)**，含源码、测试、风险、用户状态及下一步。WM1-03/04/06 在测试范围离线通过，其余六项有实现和未关闭差距。无逐项用户签收。没有另起项目阶段。

1. WM1-01/02。普通 writer_guard 以 .maintenance.intent 共享探测，再持 .maintenance.lock 共享锁。维护窗口先持意向排他，再排空、取得排他锁与 MaintenanceLease。单 worker 守卫检查环境与命令行。普通写入共享 L0，不能串行化全部业务。HTTP 导入、创建完整备份、本地恢复、解锁豁免外层普通锁，由服务取得维护锁。导入按 L0-M → L1（import_tx/.import_tx.lock）→ L2 → 短持 L3 → L4，逆序退出。跨线程或同线程不同协程的授权归属需补证。
2. WM1-03/04/06/07。settings.js 选择模式和确认 → routers/backup.py → BackupService.import_zip 或 restore_local_backup → run_zip_import。上传限量，空间和密钥预检后创建并复验加密快照。安全解压至 data/import_tx/<tx_id>/staging，规范化路径、检查重复和实体冲突，制定 undo。默认 merge 保留包外文件，replace 需确认。跨卷复制后在目标同区原子发布。索引重建后恢复未变附件字段并做严格校验。状态读取失败的默认值与错误提示并不总能反映后端实际结果。
3. 11 状态由 state.json 和 active_tx.json 跟踪。正常链为 PRECHECK → SNAPSHOT_CREATING → SNAPSHOT_VERIFIED → STAGING → STAGING_VALIDATED → COMMITTING → POST_VALIDATING → COMMITTED。提交期失败进入 ROLLING_BACK → ROLLED_BACK 或 FAILED_NEEDS_MANUAL_RECOVERY。提交前失败可直接收尾。文件依 undo 或前置包回退，数据库恢复另有标志。
4. WM1-05/08。Database 连接及游标代理登记、阻新查询、自然排空、interrupt 请求、所有者关闭，归零后从加密快照提取同区临时 DB，文件 fsync、临时库检查、再次确认归零、处理 WAL/SHM、替换、父目录 fsync，受限重开再检查。启动扫描未结事务，失败路径写 RECOVERY_REQUIRED.lock，提供 GET /api/v1/system/recovery/status 与 POST /api/v1/system/recovery/unlock。**登记范围、代理迭代、状态丢失和人工恢复证明**仍须满足[原风险登记中的复核要求](PHASE2_1_B_BATCH2_RISK_REGISTER.md)。这些是静态审查结论，未在生产复现故障。

<a id="tests"></a>
## 5. 测试基线与 WM1-09

在宿主原目录直接运行有风险。test_config_and_path_safety.py:205–289 引用仓库 data 和 .env，test_system_e2e_live.py 在 fixture 中访问真实服务。先审计 pyproject.toml、conftest、顶层导入、子进程和同步替身，随后白名单复制当前工作树到 /private/tmp/dwr-handover-p4ucwqo0（本轮专用，结束自动回收）。没有在生产根运行 pytest。

- 通过 git ls-files -co --exclude-standard 枚举 backend/app、frontend、plugins、sync、scripts/new_plugin.py、tests、pyproject.toml、docker-compose.yml、.env.example。逐文件解析检查无链接并比较内容。360 文件，按路径排序的 {相对路径: SHA256} 以 Python json.dumps(sort_keys=True) 序列化后 SHA-256 为 `a5afa0856f4582bde822837522ceab500f2e83cf02330ab02849fe852769e5b8`，测试结束副本输入漂移 0。
- 仅沿用项目解释器和已装依赖。临时根与仓库无相等或嵌套，副本无生产 data、worklog、backend/data、真实 .env 和密钥。使用独立 HOME、TMPDIR、PYTHONPATH，禁用户包与字节码，WORKLOG_ENV=test、SYNC_ENABLED=false，合成 .env 指向副本 mock-worklog、mock-data、plugins。预检实际 Settings 解析与 db_path、受保护路径、挂载密钥不存在、无同步地址或模型密钥。用例以 tmp_path、独立 0600 测试密钥或缺失密钥负例、临时插件与模拟 rclone/WebDAV 运行。原自动化测试未编辑。
- 下列命令仅描述通过上述预检后在副本执行的参数。PY 指原项目 .venv/bin/python 的绝对路径。未在生产启动应用、访问实机 API 或运行浏览器。

```sh
"$PY" -B -m pytest -p no:cacheprovider -q --tb=short tests --collect-only
"$PY" -B -m pytest -p no:cacheprovider -q --tb=short tests/test_config_and_path_safety.py tests/test_batch2a_foundation.py
"$PY" -B -m pytest -p no:cacheprovider -q --tb=short tests/test_zip_import_tx_and_recovery.py tests/test_sqlite_connection_lifecycle.py tests/test_cross_process_maintenance_gate.py
"$PY" -B -m pytest -p no:cacheprovider -q --tb=short tests -m "not system and not e2e"
```

| 选择 | collected | 实际执行 | passed | failed | skipped | deselected | xfailed | xpassed | warnings | 耗时 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 只收集 | 285 | 0 | — | — | — | 0 | — | — | 未单计 | 1.62 s |
| 路径与基础设施 | 20 | 20 | 20 | 0 | 0 | 0 | 0 | 0 | 20 | 5.11 s |
| 模块一专项 | 27 | 27 | 27 | 0 | 0 | 0 | 0 | 0 | 74 | 24.19 s |
| 完整离线回归 | 285 | 274 | 274 | 0 | 0 | 11 | 0 | 0 | 98 | 203.03 s |

四条命令退出码均为 0，无收集或执行错误。未执行为 11 项 live system/e2e，可能写生产或触发同步，按授权排除。两组定向已包含于回归，去重为 274 项。未逐条归类警告。离线包括 TestClient、SQLite、文件恢复、前端静态资源、Node 和插件测试，不证明生产已部署。

### 故障编号逐项核对

Z、D、G 分别指上述三份模块一测试。以实际注入点为准。早期 Batch 2 计划仅到 14，后续以综合计划及准备报告为准。

| 编号 | 实际证据 | 边界 |
|---|---|---|
| 01、02 | Z:303 空间不足 | 01 有断言。02 未见在 PRECHECK 独立终止的测试 |
| 03、04、05、06 | Z:312–339 模拟快照、校验、损坏包、非法 Frontmatter。Z:449–488 在 SNAPSHOT_VERIFIED、STAGING 真 SIGKILL | 仅后两处有该组真实终止证据 |
| 07、08a、08b | Z:340–354 模拟部分写失败，449–488 在文件提交后、库提交后分别终止并重启 | 07 替换方法模拟异常，未实际耗尽磁盘 |
| 09、10 | Z:355–381 重建与严格校验故障 | 有回滚和指纹断言 |
| 11、15、16、17、18 | Z:489–525 在文件还原后、库替换函数返回后、库还原标记后终止，复启再恢复 | 验证重复启动。AFTER_DB_REPLACED 在父目录 fsync 之后 |
| 12、13、14 | Z:526–631 二次故障、冻结、人工解锁，392–405 残留 COMMITTED，383–391 本地恢复重建错误 | 不覆盖所有缺失状态与错误快照，14 注入点是重建 |
| 19、20、21 | Z:632,770 对未归还连接和游标超时，526–550 模拟恢复函数失败。D:140–280 长读中断、所有者关闭、关闭异常及屏障竞态。G:64–172 真实跨进程锁及终止 | 与定稿 19–21 分配不同。恢复函数整段替身不能证明 replace 至目录 fsync 之间崩溃的安全性，关闭异常与终止窗口仍需联验 |

KEY、MODE、SEC-ZIP、LOCK 有测试实证，包括临时密钥、确认、冲突、限额及并发。G:242 的插件互斥覆盖维护时拒绝安装等，不能推定 WM2 运行态升级回滚完成。以上差距解释了复现历史 274 通过后仍保留 WM1-09 开放的原因。

<a id="baseline"></a>
## 6. 生产保护证据

数据采样 A 为 2026-12-13T17:24:44.260990+08:00，B 为 2026-12-13T17:32:59.764893+08:00。在测试与管理文件写入前和回归完成后分别读取。采样是两个时间点的观测，运行系统未停机，不声称区间内无瞬时变化。容器以定向 docker inspect 读取，不取 Env 或命令行，未调用有临时写探针的健康接口。

| 对象 | A → B | 两端一致的 SHA-256 |
|---|---|---|
| data/worklog.db | 839680 → 839680 B，mtime 均为 2026-12-13T15:38:48.395709+08:00 | `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc` |
| SQLite 侧文件 | 两端均未见 -wal、-shm、-journal | 无文件 |
| attachments | 14 → 14 行，三字段指纹不变 | `7cb09f081e2908e47c30aa5e54f71ba7e745270aefcbbb7afd4ef01461b3c304` |
| backend/data/worklog.db | 历史库 462848 → 462848 B，mtime 不变，仅文件哈希 | `f8fcb16395b57e9b0fab84cb6ea02a0c96d752ed771bf4ce12ab71ecd582a071` |
| worklog | 28 → 28 文件，18360209 B | `6535e647fe0078662500db6f37e073c38634d50fc47eca73ba8e7f1f3815637f` |
| data/plugins | 50 → 50 文件，5479004 B | `a870a8e1db20de615df3a9a12373a6c66edfa81ae1ed2c808f233e998817203c` |
| data/custom_plugins | 0 → 0 文件，0 B | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` |
| data/backups | 4 → 4 文件，57979181 B | `fcc6f982023557a6325143e57919c7989406c116d9154769082822b3c15c7020` |
| data/webdav 活跃区（排除 .sync） | 28 → 28 文件，18360209 B | `6535e647fe0078662500db6f37e073c38634d50fc47eca73ba8e7f1f3815637f` |
| data/webdav/.sync/archive | 657 → 657 文件，19436152 B | `e53004e900e4426ca80fb9d9d9e39c40234ab31545705084e1a126f14103486c` |

各目录另比对相对目录集合、文件大小、纳秒 mtime 和内容哈希，以上六组均一致。data/plugins 直属目录 66 → 66，其中 live-hot-* 35 → 35。两次检查 data/import_tx 未见。附件异常沿用历史记录，此次只核验三字段是否漂移，未推测原始名称或重写时间。

**读取方法。** 先确认没有侧文件，用 SQLite URI `mode=ro&immutable=1` 仅查询 `SELECT id, original_name, created_at FROM attachments ORDER BY id`，关闭后再次核对库文件哈希、mtime、大小和侧文件状态，若变化则弃用该结果。未执行 checkpoint、备份、恢复、重建、写入或迁移。未把历史完整性检查当成本次实测。生产密钥仅 stat，模式 0600，前后 mtime 一致，未读取或散列其正文，不据此断言内容核验通过。

**目录指纹复算。** 对各根下普通文件，分别取相对路径 UTF-8 字节和原始文件字节的 SHA-256 小写十六进制，组成二元数组，按第一列升序排列。清单和附件查询行分别按 Python `json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8')` 后再取 SHA-256。路径用散列代替明文以减少敏感信息。首尾 worklog 逐项比较新增 0、删除 0、内容差异 0。

<details>
<summary>worklog 两次共用的逐文件 SHA-256 清单（左为相对路径摘要，右为文件摘要）</summary>

```text
0cd2842696b32f810162461152e176ffcb1962b4b1605917c75a404fcc5c4d47  2915e81fffb834e706df8a36dfd8564846ac91f239e436a7391acc72c03a9ae7
103f047d05bf757aef9f4d873e8017f6c06be2adbc1d8882fd7975594f3f92d9  856af5deb397ec2a5899deced7076d7233980106635815af0f42f57b8e40a103
1ee2d6c9c6c9d026b4c8af09cbaba866f243b3b352f85df146ecafdcb8f98e1b  8b147266e2f227db76142b74e160bf54221b6b3df857094763a788059077dd65
38720fa88f105689f570307d1a795db7ffad14b27e7dcc216f7b3ac7f1f41e14  924b5a9cb3a11f05d400b74d907df78532133f1c61b6907a51316d7cd109403c
443b3d5063d3d4aeb9e38ea578fa4c01f806360aac281aa024199f58cd0ad8a1  30fb92807c6174228d9801b9fd159aa12fe3516620b3c71c26b1af618ae5a107
4907b4874e27dedffd8035240fbfce94fe9ea17abcf121a9adbebea420a6df84  5021edb3179aab04804ef6d6884d99b2e81eac65bcc1ad6d17eb3a965092010f
50984600961fcef67a10e1b278e6e3fc92a662ba624ec8d47e3241c64d1dca30  94955eee863d164e4d263ee697667d5bee56ab3bf4d5cb1cada057a2555b7a90
54e0e1c64983540ed761a09ef078563cdb048ff49ea12af519945f1a55e2c16e  bebcc614741ced8def5c6c99548a4134d3b144cadd8ac791ee21a065db5e5a41
59ae254482b30ba459af028b78819cb4167a81f59dd9bfda8493359517cb4d13  67d9860e5ebe9632c22956effc9bc1e6cee821ac4f42b4fbfcc9b27bb4986efb
6059d8060fa5d308d80c2257389c7216d0dbb60f21114fea124d0582806a1b5e  2b174a6f798d7c98ebdd0d842ab9bef925a82f6036a242cdcd16eca0c80d958a
67549ff94564b20c0ed20cf1b8ac206c3764baaae1fbadfa38f65e43f2279371  f866d80c9c549b0fad55af903a8247ab3ec42ab5b3bf1ce3504bb24eefe2052a
716759a58be358ae12bf1452ecc41f15b1962cd19a222ca631aba81d30962302  5fc718450c4616fa224e12b8803446cb88fb88555ee77a3d173936cec5ef5dea
7557bf70b6d25df9a04ede897cf0cc59674342492b03dcea8d63251ef46fe419  91d6acea9682813250ba46ecaac176603a2e81c8e45bd61dd6bf651854efd61a
89cb937f99495f3571e8ffa660fcca3a6c919a2f2e04fa35ac6790ddbf6abe1d  9117bd5510f59698516bc42fd7ef334de650bea11a3465545e19e9301d2c5c0e
8b2df37b77b3d53c9b48d2f649898f2afe857032a679472d8050b43a64d6705b  94da64a3fbe7e8f59d351995187919c665efca1150c730c05cb6b10e1c635c58
94353c718ef0799556ba4dcb3a5a15e1b835f5defe3c3a1c0ece17f535f62d39  be53b074f7e95f3723ac4f6d922a4893767e696268e0826d6d10d5fc8c9eb340
99de3a52234fdb1420f60b5daccd710acabc6af492604d5716a7380ed8342c2f  3b6db07705f078b57aa331c90bb9f0e0cb6cf50de33c00d504a770f1bcd45648
b0124a0cda1aaaaab50097f028f8b41b8656ed0e5238b1a16c47166aa2b8e486  a75fb168a0bca2bcc2bc3b480cfa6b5dde96f0216448ecd06dde83675abc0c34
b6de8b87626795f0a9aa7ab9cd1ed0ca6b56c7a65aa0324f88d694ffff7d8c3d  104d7fbae336663968baa1a05da58bb49dbe145228040d044b24a68cb4079664
b7b072e231cbdb0e9be544d6b647353c2e8e915f1792ac97388782d217e8e3ba  8c6f7f4a56e5b887e63b4ce88eff291c3811b43d9d2000d2d556f04e59d486e2
d4532d7532efcde29d69c79b6cbc2ec85201a9e0c27739c6bc86597403716f01  e58700e260e9d75097358c37acd7e34e020042f2220a94d9bc9b468cf71f798b
d9ab1e49ef5d4cb6165c98d55998b8724195a2c0191286be56179de6f74ea9e7  a0bfbdfdcb57328d70b06cddf0594a7ca79b275824c67f42feccae6873b785e2
e64ba8f82864d3406c293949bcbbe74fb7c00de343ca226d71eda05c516e5a7e  196d6e7d9f6006d3a7765d17187eb426fa2a99e75e3769b52e0f723fe08546be
e8645f3b0e70d211f9914931c3da77b3c4fb4ef9bae3911f6a055deecb02b1c9  b95c8007638578400fb0014ba1937952ab99d80ae27b40831e685b19b97b7aaf
e8fde26a7d22f71ab0e492ea7aea06859d862762db1747a5a5222b60c7f63fc3  1898655704956293a6f1ba2bc75350d32af64c4fa12a7bf59e8fb0c2075334f1
ed646a83e4dee11fb4047def845c7d268b1b50d141e8b064bf47f67db3b60d32  1dcc7536438a095ef7f2528442a7b58d2175270c0dced708b53b3f92fa9bf7bb
f01f29db3bcc5d86f3e86caedb49e6ab815c2b873a7c3239379cd42e4523fc0f  0c58c2875ebc34713d363a377fcdf3d2d610c03f2525a14360384944e11ed6de
fa6bb6e4951f343882fb3177fca7d5652063e5c3caafec416137c2d3c898e5db  0d7a5fa36e279a6da3612dbb5bffd4217706b33159972679538518832b30fac3
```

</details>

**备份文件。** 两份密文大小和哈希均与[历史清单](PHASE2_0_1_BACKUP_INVENTORY.md)吻合。此次未解密，宿主机历史兼容记录见 Batch 2-A §4。生产容器没有 Secret，容器内对两份归档的兼容性未验证。

| 类型 | 字节（两端相同） | 两端 SHA-256 |
|---|---:|---|
| .json | 133 | `154af15537379120a7042ea33c255bef8df0431a436f8a9af0326c8637cc1276` |
| .dwrbackup | 20735165 | `bb2592b30cd6b95d8374a9f867250c6bb9c08f40b3d267f2ab98a537e43e2ed2` |
| .dwrbackup | 20735718 | `c08dd67bd888dc0e5306fc79df803eff8945448392aad2457e774c73c13c77d5` |
| .zip | 16508165 | `2c724f05ea2504a46726c0ae51882ba1b3630f1676ac014bf167d7d0faf8b404` |

**容器。** 下列每项前后相同。RestartCount 均为 0，网络和挂载与第 3 节一致，三个容器均无 /run/secrets/system_backup_key 挂载。backend 的运行镜像与 Batch 1 记录完全一致。当前 Compose 三服务均声明该 Secret，不能直接部署这一工作树。未进入容器执行命令。

| 服务 | 容器 ID | 镜像 ID（sha256） | 启动时间 UTC / 状态 |
|---|---|---|---|
| worklog-backend | `f45e9c9de0d6d6fbe4a2939b3843795d6e19baa5784261659d571376610a4cc3` | `30dd97144acf55a5f38cd855e824e6ebcbafc66d5936dd025d06c6283daeda45` | 12-13 07:49:46 running / healthy |
| worklog-sync | `2c78b5432e7746d9c951619f36736901b78f70df9249aab2d5d1813293cef0e6` | `212cfa0fa6c12bbd33d5079713450c38128c3209d836507b400d7b1a3a32f25d` | 12-13 04:37:55 running / 未配健康检查 |
| worklog-webdav | `cb7327667533e1ff387fbdb466e9b12df7a9f8734b26b5fbe51486d93fa25b8c` | `8bced3de42b41797edd0ef1d32be43162d47503307e6ad696f906d35afba243f` | 12-10 01:24:39 running / 未配健康检查 |

**观测到的后台变化。** data/logs 仍为 7 文件，总字节 1971169 → 1972055。sync-state 的 finished_at 由 17:20:32 变为 17:30:37，均为 success、退出 0、失败 0、源和远端 28。sync.log 记录 17:25:34–35、17:30:37 两轮启动和完成，与定时同步相符。worklog.log、sync-manifest.json、sync.lock 未变。没有人工发起同步，所列变化归于已有服务的周期活动。未观测到其他不明内容差异。

| 变化文件 | 大小 A → B（B） | SHA-256 前 16 位 A → B |
|---|---|---|
| rclone.log | 827349 → 827783 | `3d0b43fd0876c3c4` → `ef2072eebd2ace9d` |
| sync-baseline.json | 77 → 77 | `49a576a0d8c206d2` → `c40c8249e8dc31ae` |
| sync-state.json | 568 → 568 | `836c7ec9b090155b` → `3b119cd48bdecd05` |
| sync.log | 326535 → 326987 | `96f8a9860db3ab7d` → `37c169df3ab44a9a` |

## 7. 管理文件、复核与后续授权

| 管理入口 | 权威范围及维护 |
|---|---|
| [AGENTS.md](../../AGENTS.md) | 原 1–11 节保留，追加授权、Git、测试安全、恢复和长期工程规则 |
| [PROJECT_STATUS.md](../PROJECT_STATUS.md) | 每次交付刷新动态基线、阶段、授权与停止点 |
| [DEVELOPMENT_WORKFLOW.md](../DEVELOPMENT_WORKFLOW.md) | 技术门禁、报告模板、验收和独立生产流程 |
| [CHANGELOG.md](../../CHANGELOG.md) | 日期、范围、测试、部署与报告链接 |
| [TECH_DEBT.md](../01-audit/TECH_DEBT.md) | 保留 TD-001–036 原始条目，追加分组状态和证据 |
| [专项风险](PHASE2_1_B_BATCH2_RISK_REGISTER.md)和[综合矩阵](PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#codex-wm1) | 沿用原编号追加当前差距、逐任务证据与关闭条件。总计划和三轮审查负责设计，不在接管中重写 |
| 本报告 | 本次审计证据和决策依据，后续变动写入后续实施报告 |

**Git 交付核对。** 本次 4 份新文档和 4 份追加文档，均在未跟踪范围。前后跟踪文件差异统计相同，`git diff --binary` 的 SHA-256 为 `ffd3a5d2f68003f886417c5a3b3c87922dedf533a2ec2c951a72d2c4686deee1`，暂存差异为空。另以 `git ls-files -co --exclude-standard -z` 枚举，对接管前 446 个文件逐一比对原始哈希及追加前缀，避免 git diff 漏掉未跟踪成果。既有源码、测试、API、Schema、模块集成、Dockerfile、Compose 与生产配置没有本次改动，未删除、暂存、提交、推送或改写历史。运行目录另按第 6 节比对。

**下一步。** 先申请模块一验收差距复审，优先核对 WM1-05 的代理和排空范围、WM1-01 的请求隔离及恢复时序。再按依赖收口 02 的密钥来源、08 的双恢复证据、07 的前端状态和 09 的故障窗口。P0 阻断未解除前不建议签收。修补须另获本地实施与隔离测试授权，生产相关动作和外传仍需分别授权。模块一完成后停在用户验收，模块二至五沿原计划等待。

本次管理接管至此停止，未继续实现业务，未部署或修改生产数据，等待下一阶段授权。
