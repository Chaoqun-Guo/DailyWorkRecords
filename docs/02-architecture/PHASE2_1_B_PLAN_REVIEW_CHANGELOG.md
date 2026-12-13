# Phase 2.1-B 综合实施计划：审查意见修订变更记录（CHANGELOG）

**修订日期**: 2026-12-13  
**适用文档**:
- [PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md)
- [PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)

---

## 逐项审查意见修订对照

### 1. 模块一：导入事务与数据库恢复生命周期（`DEF-B2-01`）

- **原设计**：仅概要提及当 `db_rebuild_started` 发生后回滚需从 `.dwrbackup` 提取 `worklog.db` 并清理 `-wal`/`-shm`，未写出完整的连接停止/协调、校验、重连、历史 14 条附件一致性检查与解锁前置条件，也未覆盖回滚中多次崩溃点测试及 `allow_production_overwrite` 的调用链禁用约定。
- **审查发现的问题**：若 DB 替换前后连接未排空或仅恢复一半（文件恢复完而 DB 未替换、DB 已替换而状态未落盘、恢复完成前崩溃）即退出或解锁 `RECOVERY_REQUIRED.lock`，会造成库与盘永久撕裂甚至丢失历史附件字段；且若外部参数可传 `allow_production_overwrite=True` 将绕过恢复防线。
- **修订内容**：在计划 `§3.2` 新增 7 步完整数据库恢复生命周期（排空 `active_writers==0` + `write_lock` -> `.dwrbackup` 解压并验 `integrity_check` -> 清 `-wal`/`-shm` -> `fsync + os.replace` -> 重开连接执行 `integrity_check`、`foreign_key_check`、`check_strict()` -> 校验 14 条历史附件样本指纹未改 -> 最后方允许撤除 `RECOVERY_REQUIRED.lock`）；强制规定 `allow_production_overwrite=True` 仅允许内部受信任 `ImportTxService` 回滚通路使用，绝对禁止通过 API/参数/普通服务传入。
- **新增测试要求**：补充 4 项二次崩溃恢复用例：`FAULT-15`（`files_restored` 后、`db_restored` 前崩溃重启）；`FAULT-16`（DB `os.replace` 后、恢复状态持久化前崩溃重启）；`FAULT-17`（DB 恢复后、完整性验证前崩溃重启）；`FAULT-18`（恢复成功后重复重启幂等核验）。
- **对实施顺序的影响**：模块一内先行加固完整 DB 恢复与亚步状态持久化（`WM1-05`、`WM1-08`），不改变五大模块整体先后顺序。
- **尚未解决的问题**：需待模块一编码阶段实际编写 `ImportTxService` 与 `FAULT-15~18` 测试验证。

### 2. 模块一与模块四：统一锁顺序（基于源码实证）

- **原设计**：仅概括复用 `WorkspaceMaintenanceGate` 与 `sync.lock`，未按真实代码列出全部锁的精确获取/释放顺序、超时行为及尚未接入的入口缺口。
- **审查发现的问题**：对照 `database.py`、`sync_service.py`、`backup_service.py`、`system_init_service.py`、`maintenance_gate.py` 源码发现：`BackupService.import_zip`、`restore_local_backup`、`SystemInitService.initialize` 当前完全没有进入 `maintenance_guard()`，且跨容器互斥仍必须在 `L0-M` 与 `L1` 之后按确定顺序获取 `data_path/logs/sync.lock`，不可混用或逆序。
- **修订内容**：在计划 `§2` 绘制完整源码实证锁台账（`L0`、`L0-M`、`L1`、`L2`、`L3`、`L4`、`L-PLG`）与全局严格升序获取/逆序释放规则（写入 `L0 -> [L2] -> L4`；维护 `L0-M -> L1 -> L2 -> [L3] -> L4`），明确 `drain_timeout=10s`、非阻塞快失败（`409`/`503`）、`L2` 被 `worklog-sync` 占用时的立即退出策略及内核 `flock` 崩溃自动释放语义。
- **新增测试要求**：在模块一与模块四验收中增加全调用链锁序验证与 `SystemInitService` vs CRUD/Sync 并发竞态测试。
- **对实施顺序的影响**：无顺序变更，进一步确立模块一先落地门控范式、模块四再统一接入 `SystemInitService` 与 `pull_merge`。
- **尚未解决的问题**：模块四实施前需复测 `SystemInitService.initialize` 与 `pull_merge` 的锁接入用例。

### 3. 模块三：Schema 迁移边界与 `user_version` 版本管理

- **原设计**：提出在 `Database.init_schema()` 中自动检测并迁移 `notification_logs` 表的 `CHECK` 约束至 `user_version = 1`。
- **审查发现的问题**：若普通启动在未满足“迁移前已存在有效加密恢复点”及授权的前提下自动执行 DDL 迁移，存在绕过安全前检直接修改生产库的隐患；且单纯依赖 `PRAGMA user_version` 在异常场景下可能与真实 `sqlite_master` DDL 脱节。
- **修订内容**：在计划 `§3.7` 调整迁移边界——(1) 全新空库通过 `SCHEMA_SQL` 直接创建新版表并设 `user_version=1`；(2) 存量库检测实际 DDL 字符串（而非仅信 `user_version`），普通启动若未满足前置快照校验与显式迁移授权则禁止静默改写生产库；(3) 生产首次迁移必须由受控迁移入口先生成并核验 `.dwrbackup` 恢复点后在 `BEGIN IMMEDIATE` 中无损重建；(4) 为历史旧版 `.dwrbackup` 提供隔离恢复副本升级能力。
- **新增测试要求**：在 `WM3-06` 强制补齐 8 项测试：(1) 行数一致；(2) 原有行全字段一致；(3) 原索引/字段/约束保留；(4) 新事件类型写入成功；(5) 重复迁移幂等无副作用；(6) `user_version` 与真实 DDL 不一致安全自检；(7) 迁移中途崩溃回滚后库可用；(8) 历史旧版备份在隔离副本成功升级。
- **对实施顺序的影响**：保持模块三位于模块一之后、模块四之前，前置安全加密快照工具已在 Batch 2-A/模块一就绪。
- **尚未解决的问题**：需待用户正式批准模块一～五执行后进入模块三落实迁移脚本与 8 项测试。

### 4. 模块四：悬空外键自动修复约束与附件删除恢复

- **原设计**：在 `R21B-005`（`WM4-04`）提出遇悬空外键直接置空 SQL 字段并上报，对删附件失败后的补偿过程描述较简略。
- **审查发现的问题**：不区分来源将全部悬空外键默认置空会破坏关联线索甚至误改历史语义；若删物理附件与删 DB/Markdown 顺序或故障恢复缺失，失败时会遗留幽灵引用或丢失物理文件。
- **修订内容**：在计划 `§3.9` 彻底废除“默认直接置空悬空外键”，改为：默认发现并记录 `(entity_type, entity_id, file_path, fk_field, missing_ref_id)` 纳入完整性报告，仅对可证明安全的关系提供独立、明确、可审计的修复接口，**未经授权绝不批量修改生产历史库**；对 `AttachmentService.delete_attachment` 增加“先同区原子移入 `.deleting-*.tmp` -> 改 Markdown 与 DB 事务 -> 成功后再清理临时文件，失败即原位原子还原”的两阶段删除恢复机制。
- **新增测试要求**：补充悬空外键只报不私改验证、可证明安全关系的显式审计修复测试，以及删附件时 DB/MD 提交失败自动还原物理附件文件的故障注入测试。
- **对实施顺序的影响**：无阶段拆分调整，仍在模块四实施。
- **尚未解决的问题**：模块四实施时需核查 `RecordRepo` / `ProblemRepo` / `TaskRepo` 插入时针对悬空 ID 的外键行为与告警存储方式。

### 5. 模块二：插件运行时完整回滚

- **原设计**：重点描述 `custom_plugins/<pid>` 目录备份（`.backup`）与挂载异常时清理路由和 `sys.modules`，未显式覆盖 `_scheduled_jobs`、`_event_subscribers`、`_im_bot_handler`、`plugins_data` 变动以及“旧版无法重新挂载”时的隔离锁定状态。
- **审查发现的问题**：对照 `PluginManager.__init__` 与 `mount_single_plugin` 真实源码，插件挂载还会修改 `_event_subscribers`、`_scheduled_jobs`、`_im_bot_handler` 及 `data_path/plugins/<pid>`；一旦升级崩溃或旧版重挂载亦失败，必须彻底阻止该损坏插件继续运行或写库。
- **修订内容**：在计划 `§3.4`、`§3.5` 补充覆盖 FastAPI 路由、后台任务、事件订阅、IM 处理器、`sys.modules`、插件上下文与 `plugins_data` 备份的全范围回滚；增加旧版重挂载失败时进入 `recovery_failed` 状态（保留旧文件与诊断信息、禁用并拦截该插件全部写请求与调度任务）；补充启动残留 `.tx-*` 清理/自动回滚机制。
- **新增测试要求**：在 `WM2-05` 明确增加 5 类新测试：(1) 新版目录替换失败；(2) 新版路由注册中途失败；(3) 初始化成功但后台任务注册失败；(4) 旧版重新挂载失败（验证进入 `recovery_failed` 且写操作被阻断）；(5) 安装进程中断后重启恢复。
- **对实施顺序的影响**：无，模块二仍独立并行于模块一核心逻辑之后。
- **尚未解决的问题**：需结合现有 38 个插件加载架构验证完整回归。

### 6. 模块五：补充 Phase 0 `TD-001 ~ TD-008` 技术债务追踪

- **原设计**：`ACCEPTANCE_MATRIX.md` 仅追踪 `R21B-001~018`、`DEF-B2-01~04` 与 `NEW-1~3`，未显式列出 Phase 0 原始 `TD-001 ~ TD-008` 映射及状态。
- **审查发现的问题**：缺少与 `docs/01-audit/TECH_DEBT.md` P0 台账的显式映射，可能导致混淆哪些已覆盖、哪些属于域外延期项（如 `TD-001/002/003/007`）。
- **修订内容**：在 [PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md) 第一节新增 `TD-001 ~ TD-008` 全量台账，明确标出 `PARTIAL_IMPLEMENTED` (`TD-004`, `TD-008`)、`PLANNED` (`TD-005`, `TD-006`)、`DEFERRED` (`TD-002`) 与 `OUT_OF_SCOPE` (`TD-001`, `TD-003`, `TD-007`)，严禁虚标为 `VERIFIED`。
- **对实施顺序的影响**：无，明确了 Phase 2.1-B 的结项边界。
- **尚未解决的问题**：`TD-001/002/003/007` 需后续单独规划插件安全专项与 WF-03 修复。

### 7. `X-Backup-Key` 安全边界修正

- **原设计**：模块一任务 `WM1-07` 原计划在 `/backup/import` 路由透传 `X-Backup-Key` 请求头。
- **审查发现的问题**：主系统备份加密密钥属于高敏感基础设施凭据，通过 HTTP 请求头传递存在代理日志/网关截获暴露面，且违背决策 1“采用 Docker Secret 只读挂载，不走 HTTP/普通环境变量”的初衷。
- **修订内容**：在计划 `§3.1` 与 `WM1-02`/`WM1-07` 明确**禁止通过 HTTP 请求头 `X-Backup-Key` 传输系统备份主密钥**，导入恢复与后台快照统一仅从只读密钥文件挂载机制读取（`/run/secrets/system_backup_key`），并计划清理/禁用原接口中的 `X-Backup-Key` 头传参路径。
- **新增测试要求**：在 `KEY` 系列验收中增加 HTTP 接口拒绝通过请求头传入主密钥覆盖或读取默认仅依赖只读密钥文件校验的检查。
- **对实施顺序的影响**：直接合并进模块一实施，简化前端弹窗交互且提升安全性。
- **尚未解决的问题**：需同步移除 `routers/backup.py` 中历史 `X-Backup-Key` 头定义。

### 8. 异地灾备明确标注 `DEFERRED_WAITING_FOR_RESOURCES`

- **原设计**：验收矩阵尚未单独列出异地备份的延期追踪章节。
- **审查发现的问题**：防止后续综合验收误将本地/隔离测试替代异地灾备通过。
- **修订内容**：在验收矩阵第三节新增异地灾备追踪表，将目标配置、实际异地上传、跨机灾难恢复演练三项明确标为 **`DEFERRED_WAITING_FOR_RESOURCES`**。
- **对实施顺序的影响**：不阻塞 Phase 2.1-B 本地核心安全加固结项，但清晰标记待后续资源就绪另行开启。
- **尚未解决的问题**：等待用户明确确定外部异地存储目标并单独授权实施。

---

## 第二轮：最终技术审查修订对照（Items 9–13）

### 9. `WorkspaceMaintenanceGate` 跨进程写入隔离（决策方案 B + `DEF-B2-05`）

- **原设计**：将 Batch 2-A 已落地的 `WorkspaceMaintenanceGate` 视为已具备完整跨进程写入与维护隔离能力。
- **审查发现的问题**：逐行核验 `backend/app/utils/maintenance_gate.py:40-45, 71-185` 后发现：`_cond`、`_maintenance_active`、`_active_writers` 与 `_maint_op_lock` 均为进程内内存状态；`writer_guard()`（`L71-112`）仅检查内存 `_maintenance_active` 并未对 `data_path/.maintenance.lock` 获取共享 `flock`；`maintenance_guard()`（`L157-185`）仅排空进程内 `_active_writers == 0` 后才加排他锁。若存在多 worker 或独立 CLI/进程写入，将绕过维护门控。此外 `SystemInitService` 与 `PluginManager.install_zip` 尚未接入门控。
- **修订内容**：
  - 在计划 `§2.1`、`§2.2` 明确**采用方案 B（跨进程共享/排他 `fcntl.flock`）+ 单 Worker 运行时守卫**：普通写入 `writer_guard()` 对 `.maintenance.intent` 非阻塞探 `LOCK_SH|LOCK_NB` 并全程持 `.maintenance.lock` `LOCK_SH|LOCK_NB`，维护态立刻快失败 `409 E-4007`；维护 `maintenance_guard()` 先持 `.maintenance.intent LOCK_EX|LOCK_NB`（内核防崩溃残留）再轮询 `.maintenance.lock LOCK_EX|LOCK_NB` 排空跨进程所有 `LOCK_SH` 写者；同时在 `lifespan` 启动自检校验单 worker 契约（对应 `backend/Dockerfile` 默认单 worker）。
  - 在 [PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md) 诚实保持 `DEF-B2-02` 为 `PARTIAL_IMPLEMENTED`，新增独立缺陷 `DEF-B2-05`（当前状态 `PLANNED`）。
- **新增测试要求**：新增跨进程 `writer_guard` vs `maintenance_guard` 互锁与 `SIGKILL` 崩溃自愈测试，以及 `WEB_CONCURRENCY=2` 启动阻断测试。
- **对实施顺序的影响**：并入模块一前置基础任务 `WM1-01`，确保所有导入、恢复与迁移在真正跨进程门控保护下执行。
- **尚未解决的问题**：当前宿主机 `maintenance_gate.py` 仍保持 Batch 2-A 原实现（本轮未修改源码），待模块一授权编码时落实。

### 10. `L-PLG` 与系统导入/备份事务的互斥（`DEF-B2-06`）

- **原设计**：在计划 `§2.1` 中将 `L-PLG`（`custom_plugins/.plugin_install.lock`）描述为“与 worklog 数据导入完全正交的独立分支”。
- **审查发现的问题**：实证核验 `backend/app/plugins/manager.py:1040-1130` 可知，`install_zip` / 升级 / 卸载不仅写入 `custom_plugins/<pid>`，还会修改 `data_path/plugins/<pid>`（`plugins_data`）与 SQLite `app_config`；而 `SystemBackupService` 备份范围与 `ImportTxService` 恢复范围同样覆盖 `plugins_data` 与 `worklog.db`（`app_config`）。两者并发必生半新半旧快照或恢复覆写竞态。
- **修订内容**：在计划 `§2.1`、`§2.2`、`§3.5` 中取消 `L-PLG` 的“正交豁免”，将其并入全局统一升序锁：`install_zip` / `uninstall_plugin` 必须**先**进入 `L0 (writer_guard 非阻塞跨进程共享锁)` -> 再获取 `L-PLG (.plugin_install.lock LOCK_EX)` -> `L4 (db.write_lock)`，严禁反向持 `L-PLG` 申请 `L0-M`；系统备份/恢复/导入在 `L0-M` 下运行并排空全部在途 `L0`，彻底消除 `plugins_data` 与 `app_config` 竞争。新增 `DEF-B2-06`。
- **新增测试要求**：插件升级持 `L-PLG` 窗口并发发起系统导入/备份、以及 `L0-M` 期间插件上传快失败 `409 E-4007` 的集成测试。
- **对实施顺序的影响**：跨模块一与模块二统一共享锁序，无需拆乱现有五模块顺序。
- **尚未解决的问题**：需待模块一落实方案 B 跨进程门控与模块二落实 `.plugin_install.lock` 时联调验真。

### 11. SQLite 全连接生命周期排空与双 `fsync` 原子恢复（`DEF-B2-07`）

- **原设计**：在 `§3.2` 假定持有 `L0-M`、`L1`、`L2` 与 `Database.write_lock` 后即可删除 `-wal`/`-shm` 并 `os.replace` 替换 `worklog.db`。
- **审查发现的问题**：核验 `backend/app/database.py:385, 437-442` 发现：`Database.write_lock` 只是进程内 `threading.RLock()`，而 `read_conn()` 每次独立创建 `sqlite3.connect(...)` 且无活跃句柄追踪。仅持 `write_lock` 不代表无长读连接或后台未关闭句柄，此时清理 `-wal`/`-shm` 或覆盖 `.db` 存在损坏风险；且原设计只强调临时文件 `fsync`，缺少替换后父目录 `dir_fd` `fsync`。
- **修订内容**：将 `§3.2` 扩展为 8 步连接排空恢复周期：激活 `_db_maintenance_barrier` 阻断新 `read_conn()`/`connect()`/`transaction()` -> 从活跃连接注册表等待或 `interrupt()+close()` 排空全连接至计数 `== 0` -> 检查并清理 `-wal`/`-shm` -> 临时 `.db` `os.fsync` + `os.replace` + **父目录 `dir_fd` `os.fsync`** -> 解除屏障重建连接 -> 全量 `integrity_check` / `foreign_key_check` / `check_strict()` / 14 条历史附件指纹验证 -> 最后释放 `RECOVERY_REQUIRED.lock`。新增 `DEF-B2-07`。
- **新增测试要求**：在 `WM1-09` 增加 `FAULT-19`（长只读 `read_conn` 未释放阻塞与中断注销）、`FAULT-20`（未显式关闭的后台读句柄+WAL 帧残余恢复）、`FAULT-21`（`os.replace`/目录 `fsync` 窗口 `SIGKILL` 崩溃重启动）。
- **对实施顺序的影响**：并入模块一 `WM1-05` / `WM1-09`，需先在 `database.py` 增加轻量连接注册与屏障支持。
- **尚未解决的问题**：待模块一编码阶段对 `database.py` 与 `import_tx_service.py` 实施并测试。

### 12. 附件两阶段删除持久化事务状态机与 `SIGKILL` 启动恢复（`DEF-B2-08`）

- **原设计**：在 `§3.9` 第 2 点采用进程内 `try/except` 控制 `.deleting-<att_id>.tmp` 暂存与异常还原。
- **审查发现的问题**：核验 `backend/app/services/attachment_service.py:76-87` 现状为先物理 `unlink()` 后 `db.transaction()`；若仅升级为内存 `try/except`，当文件已重命名为 `.deleting-*.tmp`、甚至 Markdown 已解绑后发生进程 `SIGKILL` / 容器重启，内存上下文丢失会导致物理暂存孤儿无法自动识别还原。
- **修订内容**：在 `§3.9` 设计持久化 `data_path/attachment_tx/<tx_id>.json`（6 状态机：`PREPARED -> FILE_STAGED -> MARKDOWN_UPDATED -> DB_COMMITTED -> COMPLETED / ROLLBACK_REQUIRED`，内含原文件路径、临时路径及 Record Frontmatter undo 快照），并在 `main.py` `lifespan` 路由挂载前运行 `AttachmentTxService.recover_on_startup()` 扫描恢复或前向完成。新增 `DEF-B2-08`。
- **新增测试要求**：在 `WM4-05` 增补真实多进程 `SIGKILL`（`os.kill(..., signal.SIGKILL)`）于 `FILE_STAGED`、`MARKDOWN_UPDATED`、`DB_COMMITTED` 三处强杀后新进程重启自愈测试。
- **对实施顺序的影响**：仍在模块四（`WM4-04`/`WM4-05`）实施，启动挂接复用模块一建立的 `lifespan` 恢复流程框架。
- **尚未解决的问题**：待模块四编码及真实 `SIGKILL` 测试验证。

### 13. `SchemaMigrationRequiredError` 独立 CLI / Docker 一次性迁移入口（`DEF-B2-09`）

- **原设计**：要求存量库在普通启动时若未满足迁移前备份前置条件则抛出 `SchemaMigrationRequiredError` 阻断静默改库，但未给出应用无法正常启动后的可操作外部执行入口。
- **审查发现的问题**：若普通启动在未升级存量库上抛错退出，而缺失独立于 Web 服务的迁移命令行入口与容器 `run --rm` 流程，则运维无法完成密钥校验、迁前备份、升锁与 DDL 重建，形成启停死锁。
- **修订内容**：在 `§3.7` 与 `WM3-01` 补充完整独立 CLI 入口设计（`backend/app/cli/migrate.py`，调用形式 `python -m app.cli.migrate --action migrate-schema` 及容器一次性命令 `docker compose run --rm --no-deps backend python -m app.cli.migrate --action migrate-schema`，支持 `--verify-only`）：覆盖只读 Secret 读取密钥校验、全局锁序 `L0-M -> L1 -> L2 -> L3 -> L4`、强建并验真迁前 `.dwrbackup`、真实 DDL 与 `user_version` 双重检查、`BEGIN IMMEDIATE` 无损重建、迁移后全检与失败回滚，普通启动保留纯只读兼容性阻断。新增 `DEF-B2-09`。
- **新增测试要求**：在 `WM3-06` 增加 CLI `--verify-only`、无密钥阻断迁移、迁前备份及事务中途注入异常回滚后原库可用性测试。
- **对实施顺序的影响**：仍在模块三落实，依赖模块一落地的跨进程 `L0-M` 与成熟 `SystemBackupService`。
- **尚未解决的问题**：待模块三实施并在隔离容器环境验证 `docker compose run --rm --no-deps` 全流程。

---

## 第三轮：最终设计审查修订对照（Items 14–18）

### 14. `DEF-B2-08`：附件删除事务修订为意图先行协议（Write-Ahead Intent）

- **原设计**：`§3.9` 第 2 点采用 6 状态机（`PREPARED -> FILE_STAGED -> MARKDOWN_UPDATED -> DB_COMMITTED -> COMPLETED / ROLLBACK_REQUIRED`），在文件移动、MD 更新、DB 删除完成后才落盘对应状态。
- **审查发现的问题**：若操作已成功执行但对应已完成状态尚未落盘前进程崩溃，恢复器仅靠原状态名无法判断真实操作进度，且原设计未强制双 `fsync`（含父目录 `dir_fd`）、未存完整数据库行快照/文件与 MD 哈希，亦未规定 `DB_COMMIT_INTENT` 查实与无法确认时保持 `RECOVERY_REQUIRED.lock`。
- **修订内容**：
  - 升级为 **9 状态意图先行协议**：`PREPARED -> FILE_STAGE_INTENT -> FILE_STAGED -> MARKDOWN_UPDATE_INTENT -> MARKDOWN_UPDATED -> DB_COMMIT_INTENT -> DB_COMMITTED -> COMPLETED / ROLLBACK_REQUIRED`。
  - 规定每次状态落盘均须“写临时文件 -> 文件 `fsync` -> 原子 `os.replace` -> 父目录 `dir_fd` `fsync`”；初始事务日志持久保存完整附件 DB 行快照、原文件路径、文件 SHA-256、Markdown 原文内容及 SHA-256（保留生产 14 条历史异常不变，严禁自动补写或重构 `original_name`/`created_at`）。
  - 启动恢复改为**三方事实交叉核对**：结合磁盘存在性/哈希、MD 内容/哈希与 SQLite 行查询裁决；在 `DB_COMMIT_INTENT` 必实查 DB 行是否已提交删除；**无法确认提交结果或三方矛盾时强制保留 `RECOVERY_REQUIRED.lock`（`503 E-5003`），严禁猜测性修复**。
- **新增测试要求**：在 `WM4-05` 与矩阵 `DEF-B2-08` 增补 4+1 个 `SIGKILL` 崩溃窗口：文件移动成功但 `FILE_STAGED` 未写入、MD 修改成功但 `MARKDOWN_UPDATED` 未写入、SQLite 删除提交成功但 `DB_COMMITTED` 未写入、暂存清理成功但 `COMPLETED` 未写入，以及不可确认状态维持 `RECOVERY_REQUIRED.lock`。
- **对实施顺序的影响**：仍在模块四实施（依赖模块一确立的 `RECOVERY_REQUIRED.lock` 门禁框架）。
- **尚未解决的问题**：待模块四编码及真实 `SIGKILL` 故障注入测试验收。

### 15. `DEF-B2-07`：SQLite 连接生命周期安全关闭（禁止盲目跨线程强关）

- **原设计**：`§3.2` 第 3 步允许超时后跨线程直接调用 `conn.interrupt()` 后强制 `conn.close()` 并注销句柄，然后继续替换数据库文件。
- **审查发现的问题**：`sqlite3` 连接被其他线程/协程游标占用期间，强制跨线程 `close()` 并不安全，甚至在连接所有者未退出前直接覆盖替换 DB 文件会导致未定义行为与崩溃；同时未覆盖全连接入口游标与活跃事务数归零校验。
- **修订内容**：在计划 `§3.2` 与矩阵 `DEF-B2-07` 明确：
  1) `_db_maintenance_barrier` 阻断新连接、新查询与新事务；
  2) 全局连接注册表覆盖 HTTP、`read_conn()`/`connect()`/`transaction()`、`_scheduler_loop`、后台任务、`PluginManager`/`_PluginDatabaseProxy`、独立 CLI 与各业务服务全部创建入口，追踪连接句柄、活跃游标数、连接所有者及活跃事务；
  3) 优先等待自然退出，超时后仅发 `conn.interrupt()` 请求中断，**必须等待连接所有者退出并由所有者自行 `close()` 释放资源**；
  4) **严格硬门禁**：`active_connections == 0`、`active_transactions == 0` 且 `open_cursors == 0` 方可清 `-wal/-shm` 与双 `fsync` 替换 DB；**超时仍未排空或 `close()` 失败时立即中止恢复、保留 `RECOVERY_REQUIRED.lock`、禁止替换数据库**。
- **新增测试要求**：增补长读事务、连接正执行 SQL 收 `interrupt()` 后等所有者退出释放、后台连接未释放、连接 `close()` 失败、屏障超时中止并保锁及进程崩溃 6 类专项测试。
- **对实施顺序的影响**：在模块一 `WM1-05`、`WM1-09` 内直接落地，无需跨模块返工。
- **尚未解决的问题**：待模块一编码阶段在 `database.py` 建立统一追踪注册表并测试验证。

### 16. 完整系统备份与插件升级统一互斥及 `L3` 唯一所有权

- **原设计**：`§2.2` 对“API 单独创建完整系统备份与插件升级”是否统一进入 `L0-M` 以及普通 worklog 备份的区分、定时备份协议和 `L3` 所有权未给出逐条实证界定。
- **审查发现的问题**：核验 `backend/app/services/system_backup_service.py:290-316, 472-508` 实证 `create_system_backup()` 打包 `plugins_data`、`custom_plugins` 与 `db/worklog.db`（`app_config`）且自身内部独占持有非重入 `L3`（`_GLOBAL_SYSTEM_BACKUP_LOCK` + `.system_backup.lock`），目前外部调用未进 `L0-M`；而 `backup_service.py:53-69, 665-778` 的普通 worklog 备份仅打包 `./worklog/` 持 `L0`。
- **修订内容**：在计划 `§2.1`、`§2.2` 与矩阵 `DEF-B2-06` 明确：
  1) **完整系统备份（含 `plugins_data`/`app_config`）无论由 API、定时任务还是前置恢复触发，必须纳入统一 `L0-M` 跨进程维护协调**——开始前阻止新插件安装/升级/卸载并排空在途插件事务；
  2) 系统备份、导入、恢复与 Schema 迁移窗口（`L0-M`）内全面禁止插件安装/升级/卸载（`409` 拦截）；
  3) **普通 worklog 备份**（`export_zip`/`create_local_backup`/`run_scheduled_backup`）因仅涉及 `./worklog/`，保留 `L0 (writer_guard)` 不误升 `L0-M`；
  4) **`L3` 唯一所有权归 `SystemBackupService.create_system_backup()`**，严禁调用方外层重复取 `L3`。
- **新增测试要求**：在 `WM1`/`WM2` 补充完整系统备份（含 `plugins_data`/`app_config`）与插件升级并发测试，以及定时备份与插件升级并发互斥测试。
- **对实施顺序的影响**：确认为 `WM1` 完成门控与锁租约基础后，`WM2` 才能最终联调与验收。
- **尚未解决的问题**：待模块一与模块二按序实施并完成并发测试。

### 17. 模块依赖图修订（明确 `WM1 -> WM2/WM3` 集成前置依赖）

- **原设计**：`§4` Mermaid 图中画为 `B2A -> WM1`、`B2A -> WM2`、`B1 -> WM3`，使模块二、三在图上表现为完全独立于模块一。
- **审查发现的问题**：模块二插件互斥需要模块一的跨进程 `L0`/`L0-M` 门控落地，模块三迁移 CLI 需要模块一的 `L0-M`、`MaintenanceLease`、只读密钥校验与 `L3` 备份锁协调基础能力。
- **修订内容**：重绘计划 `§4` Mermaid 依赖图：用虚线标注允许早期并行编写的准备代码（如 `ZipPolicy.for_plugin`、通知重试与 `STARTTLS`），用实线硬依赖标出 **`WM1 -> WM2`、`WM1 -> WM3`、`WM1 + WM3 -> WM4`、`WM1..WM4 -> WM5`** 真实集成与验收前置约束。
- **对实施顺序的影响**：保持五模块工程执行先后清晰可控，避免模块二/三在无基座时误宣布集成验收完成。
- **尚未解决的问题**：无。

### 18. Schema CLI 锁重入检查（`python -m app.cli.migrate` vs `create_system_backup()`）

- **原设计**：仅说明 `app.cli.migrate` 沿用 `L0-M -> L1 -> L2 -> L3 -> L4` 调用 `create_system_backup()`，未精确界定由谁取 `L3`、是否存在 `L3`/`L0-M` 跨进程重入以及快照与 DDL 如何保在同一维护窗口。
- **审查发现的问题**：若 `app.cli.migrate` 与 `create_system_backup()` 各自取 `L3`（`_GLOBAL_SYSTEM_BACKUP_LOCK.acquire(blocking=False)` + `flock(LOCK_EX|LOCK_NB)`），将发生自锁报错 `409 E-4007`；而若快照后释放 `L0-M` 再取 `L0-M` 做迁移，又会在中间暴露无保护窗口；且不得使用 `threading.RLock()` 敷衍跨进程锁重入。
- **修订内容**：在 `§2.2`、`§3.7` 及矩阵 `DEF-B2-09` 制定唯一可审计锁所有权方案：**`app.cli.migrate` 一次性在外层持 `L0-M -> L1 -> L2` 生成不可伪造的连续窗口租约 `MaintenanceLease`（严禁自取 `L3`），传入 `create_system_backup(maintenance_lease=lease)` 由其唯一获取并释放 `L3`；快照完成释放 `L3` 后，CLI 在仍持有同一 `L0-M -> L1 -> L2` 窗口下获取 `L4 (db.write_lock)` 执行 `BEGIN IMMEDIATE` Schema 迁移**，实现零窗口间隙、零 `L3` 嵌套、零 `RLock` 掩盖与严格升序防死锁。
- **新增测试要求**：在 `WM3-06` 补充 `MaintenanceLease` 同窗口连续快照+迁移测试、外层重复加 `L3` 阻断断言与中途异常回滚验证。
- **对实施顺序的影响**：强化了模块三依赖模块一 `MaintenanceLease` 与 `L3` 改造的前置约束。
- **尚未解决的问题**：待模块一与模块三依次编码并测试闭环。
