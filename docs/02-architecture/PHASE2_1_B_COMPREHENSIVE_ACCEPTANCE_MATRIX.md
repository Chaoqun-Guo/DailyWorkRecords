# Phase 2.1-B 综合治理与系统加固阶段：统一验收追踪矩阵（修订定稿）

**修订日期**: 2026-12-13  
**修订依据**: 已补充 Phase 0 P0 技术债务 `TD-001 ~ TD-008` 追踪、异地灾备明确延期状态 `DEFERRED_WAITING_FOR_RESOURCES`，前序审查修订，以及**最后一轮最终设计审查定向修订**：`DEF-B2-08` 9 状态意图先行附件删除协议与 4 类崩溃窗口、`DEF-B2-07` 连接所有者安全关闭与三项归零硬门禁、完整系统备份（含 `plugins_data`/`app_config`）与插件升级统一 `L0-M` 互斥及 `L3` 唯一所有权、`WM1->WM2/WM3` 硬集成依赖、以及 `app.cli.migrate` 禁止跨进程锁重入/无 `RLock` 掩盖规则。

---

## 状态图例

- `VERIFIED`：已完成代码实施、自动化验证与（如适用）部署验证。
- `PARTIAL_IMPLEMENTED`：基础支撑已落地（Batch 2-A），完整流程待对应模块实施验收。
- `PLANNED`：已纳入 Phase 2.1-B 模块一～五实施计划，待计划批复后实施。
- `DEFERRED`：延期至后续 Phase 处理。
- `OUT_OF_SCOPE`：不属于 Phase 2.1-B 数据/备份治理本阶段实施范围（已在 Phase 0 台账归口他阶段）。
- `DEFERRED_WAITING_FOR_RESOURCES`：因外部资源/存储目标尚未确定而延期，**未通过技术实现或演练验证**。

---

## 一、Phase 0 P0 技术债务追踪（`TD-001 ~ TD-008`）

| 编号 | 对应原始问题 | 严重程度 | 是否被 R21B / DEF 覆盖 | 对应 WM 任务 | 测试证据 | 当前状态 | 未解决原因与后续风险 / 处理建议 |
|---|---|---|---|---|---|---|---|
| **TD-001** | `agent-companion` 插件硬编码 `auth_scopes={"*"}, is_admin=True` 绕过权限边界 | P0 | **否**（属插件 SDK/权限域，非数据操作模块） | — | 无 Phase 2.1-B 改动测试 | **`OUT_OF_SCOPE`** | 本阶段聚焦数据/备份/通知安全；遗留风险为插件鉴权越权，建议在插件安全专项移除硬编码并映射实际用户权限 |
| **TD-002** | 插件 SQLite 代理开放 `api_tokens`/`app_config`/`share_links` 读取及 `ctx.tags.merge_tags` 跨权改库 | P0 | **部分**（`merge_tags` 不写 MD 关联 `R21B-005`/`TD-006`） | 标签写回关联 **`WM4-04`**（插件 DB 表过滤属插件安全专项） | 待插件安全测试 + `WM4-05` 标签一致性测试 | **`DEFERRED`** | Batch 2-A 仅通过 `_WriterGateProxy` 限制插件不得调 `maintenance_guard`；SQLite 只读表脱敏剥离需插件安全专项统筹兼容测试，暂延期避免影响 38 个现有插件运行 |
| **TD-003** | 插件外呼未强制经 `ctx.http` 解析防 DNS-Rebinding / SSRF | P0 | **否** | — | 无 | **`OUT_OF_SCOPE`** | 属插件网络沙箱重构域，未纳入 Phase 2.1-B 数据治理范围，需专项改造相关外部同步插件 |
| **TD-004** | 本地零备份、单向 `rclone sync` 误清远端、`pull_merge` 竞态与 `import_zip` 缺快照/防炸弹 | P0 | **是**（Phase 2.0/2.1-A + `R21B-001, 002, 003` + `DEF-B2-01`） | **`WM1-01~09`** + **`WM4-03`** | Phase 2.1-A 已验收同步锁/熔断；**模块一 `WM1-01~09` 隔离验证已通过**（`test_zip_import_tx_and_recovery.py`, `test_sqlite_connection_lifecycle.py`, `test_cross_process_maintenance_gate.py`, 27/27 PASS）；`pull_merge` 暂存事务待 **`WM4`** | **`PARTIAL_IMPLEMENTED`** | 同步侧与 **`import_zip`/`restore_local_backup` 事务闭环、跨进程门控与库连接生命周期已实施并隔离验证**；`pull_merge` 暂存事务尚待 **`WM4-03`** 完成闭环 |
| **TD-005** | 回收站永久删除未级联清理 `versions/{id}/`、`wikilinks`、`share_links`，父删未写回子 MD | P0 | **是**（`R21B-013, R21B-018`） | **`WM4-02`** | 待 `WM4-05` 级联删除与恢复测试 | **`PLANNED`** | 纳入模块四统一收口 `TrashService` 彻底清理与父删 MD 写回 |
| **TD-006** | `TagRepo` 改名/合并仅改 SQLite 不写回 Markdown，重建后回滚丢失 | P0 | **是**（`R21B-005`） | **`WM4-04`** | 待 `WM4-05` 标签改名重建测试 | **`PLANNED`** | 纳入模块四通过标签服务先行写回受影响 Markdown Frontmatter |
| **TD-007** | Problems 页面切至 `resolved` 虚假弹窗提示“已沉淀至知识库” | P0 | **否**（属业务工作流 WF-03 前端/知识转化） | — | 无 | **`OUT_OF_SCOPE`** | 属 WF-03 业务流修复阶段（Phase 3），不属 Phase 2.1-B 数据安全范畴 |
| **TD-008** | 软删除项目致关联 `report_metadata` 路径悬空与完整性误报 | P0 | **部分**（完整性检出关联 `R21B-013`） | **`WM4-02` / `WM4-04`** | `check_strict()` 已能检出悬空报告；路径联动修复待模块四/工作流完善 | **`PARTIAL_IMPLEMENTED`** | `check_strict()` 已具备严格检出能力（不假绿灯），项目软删同步报告路径联动需谨慎不破坏历史报告文件 |

---

## 二、Phase 2.1-B 风险与审查缺陷统一追踪（`R21B-001~018`、`DEF-B2-01~09` & `R21B-NEW-1~3`）

| 风险/缺陷 ID | 等级 | 核心问题描述 | 归属工作模块 | 关键涉及代码 | 计划测试/验证证据 | 当前状态 | 最终验收结果 |
|---|---|---|---|---|---|---|---|
| **R21B-001** | P0 | `pull_merge` 中途失败致部分文件落盘及跨写锁协调 | Batch 2-A + **模块四 (`WM4-03`)** | `sync_service.py`, `maintenance_gate.py` | 门控并发压测已过；`pull_merge` 断网回滚待 `WM4-05` | `PARTIAL_IMPLEMENTED` | 待模块四 |
| **R21B-002** | P0 | `import_zip` / `restore_local_backup` 缺导前系统恢复点与回滚 | Batch 1 + Batch 2-A + **模块一 (`WM1-01~09`)** | `import_tx_service.py`, `backup_service.py`, `system_backup_service.py` | `test_zip_import_tx_and_recovery.py` 14 项用例全过（含 `FAULT-01~21`、真实 `SIGKILL` 崩溃与启动恢复） | **`VERIFIED`（隔离全量通过；待生产部署）** | 模块一已闭环验收（未执行生产部署） |
| **R21B-003** | P0 | `import_zip` 缺 ZIP 炸弹限制、symlink、路径安全与冲突检查 | Batch 2-A + **模块一 (`WM1-03, 07`)** | `safe_archive.py`, `import_tx_service.py`, `backup_service.py`, `routers/backup.py` | `test_safe_archive_*` + `test_sec_zip_attacks_and_upload_limit_rejected_before_writes` + `test_mode_01_02` 冲突检验全过 | **`VERIFIED`（隔离全量通过；待生产部署）** | 模块一已闭环验收（未执行生产部署） |
| **R21B-004** | P0 | `Settings` 静默丢参回落生产路径，测试污染收集期 | **Batch 1（已完成）** | `config.py`, `main.py`, `database.py`, `test_subproject_d.py` | `test_config_and_path_safety.py` + 生产部署验证 | **`VERIFIED`** | **已验收** |
| **R21B-005** | P0 | `rebuild_index` 悬空外键整库崩溃 & 标签改名不回写 MD | **模块四 (`WM4-04`)** | `backup_service.py`, `tag_repo.py` | 悬空外键审计记报（不直接置空）+ 安全显式修复测试 | `PLANNED` | 待模块四 |
| **R21B-006** | P0 | `notification_logs.event_type` `CHECK` 约束与插件/告警事件冲突 | **模块三 (`WM3-01`)** | `database.py`, `notification_service.py` | 受控迁前备份 + `WM3-06` 8 项迁移测试 | `PLANNED` | 待模块三 |
| **R21B-007** | P1 | `pull_merge` manifest 写入时机及同内容冗余 `.conflict` | **模块四 (`WM4-03`)** | `sync_service.py` | 模块四同内容免冲突及异常回滚测试 | `PLANNED` | 待模块四 |
| **R21B-008** | P1 | `import_zip` 旧文件语义及导入后缺强完整性验收 | Batch 2-A + **模块一 (`WM1-04, 06`)** | `integrity_service.py`, `import_tx_service.py`, `frontend/js/pages/settings.js` | `test_mode_01_02` (`merge`/`replace`+确认门禁) + `FAULT-09/10` + `POST_VALIDATING` `check_strict()` 全过 | **`VERIFIED`（隔离全量通过；待生产部署）** | 模块一已闭环验收（未执行生产部署） |
| **R21B-009** | P1 | 附件解绑、删附件顺序风险与正文附件引用遗漏 | Batch 2-A + **模块四 (`WM4-04, WM4-05`)** | `attachment_service.py`, `attachment_tx_service.py`, `record_service.py`, `backup_service.py` | 9 状态意图先行删除 + 4 崩溃窗口恢复测试（不动 14 行历史） | `PLANNED` | 待模块四 |
| **R21B-010** | P1 | 同步失败与备份失败缺少主动通知渠道告警 | **模块三 (`WM3-05`)** | `main.py`, `notification_service.py` | 失败状态指纹去重告警单测 | `PLANNED` | 待模块三 |
| **R21B-011** | P1 | 定时推送先落状态后发送、精确分钟漏发及无重试 | **模块三 (`WM3-02`)** | `notification_service.py` | 窗口补发与失败退避重试测试 | `PLANNED` | 待模块三 |
| **R21B-012** | P1 | 全渠道失败仍返 200、`insert_log` 吞异常、日报 100 条截断 | **模块三 (`WM3-03`)** | `notification_service.py`, `routers/notifications.py` | 渠道失败透出及超 100 条汇总测试 | `PLANNED` | 待模块三 |
| **R21B-013** | P1 | `IntegrityService` 覆盖残缺与 `TrashService` 漏清理级联 | Batch 2-A + **模块四 (`WM4-02`)** | `integrity_service.py`, `trash_service.py` | `check_strict()` 已验收；级联彻底删除待模块四 | `PARTIAL_IMPLEMENTED` | 待模块四 |
| **R21B-014** | P2 | 邮件通知非 SSL 模式硬编码 `starttls()` | **模块三 (`WM3-04`)** | `notification_service.py` | SMTP mock TLS 开关单测 | `PLANNED` | 待模块三 |
| **R21B-015** | P2 | 多 worker/并发调度每日推送缺乏原子 CAS 防重 | Batch 2-A + **模块三 (`WM3-02`)** | `notification_service.py` | 并发防重幂等测试 | `PLANNED` | 待模块三 |
| **R21B-016** | P0/P1 | 插件 `install_zip` 缺炸弹上限/互斥锁、缺全运行时/系统备份互斥及数据回滚 | Batch 2-A + **模块一/二 (`WM2-01~05`)** | `safe_archive.py`, `plugins/manager.py`, `system_backup_service.py` | 5 项新运行态/重挂载失败+`recovery_failed`+系统备份并发互斥测试 | `PARTIAL_IMPLEMENTED` | 待模块二 |
| **R21B-017** | P2 | `SystemInitService` 键名不匹配、确认绕过与缺导前快照 | **模块四 (`WM4-01`)** | `system_init_service.py`, `routers/system.py` | 键名对齐+强制确认+已初始化强备份门禁测试 | `PLANNED` | 待模块四 |
| **R21B-018** | P2 | 3 处重复回收站代码与只写 `record_relations` 表 | **模块四 (`WM4-02`)** | `trash_service.py`, `backup_service.py`, `record_service.py` | 统一回收站清理与回归测试 | `PLANNED` | 待模块四 |
| **DEF-B2-01** | P0 | DB 已提交后回滚缺完整关闭连接/清 WAL/还原 `.dwrbackup` DB/校验链路及 `allow_production_overwrite` 越权风险 | **模块一 (`WM1-05`)** | `import_tx_service.py`, `system_backup_service.py` (`_TrustedRollbackCapability`, `restore_database_from_archive`) | `test_fault_11_15_16_17_18_*` + `test_fault_08a_08b_*[AFTER_DB_COMMITTED]` + `test_system_backup_maintenance_lease_*` 全过 | **`VERIFIED`（隔离全量通过；待生产部署）** | 模块一已闭环验收 |
| **DEF-B2-02** | P1 | 统一锁顺序与 `WorkspaceMaintenanceGate` 排空防死锁 | Batch 2-A + **模块一 (`WM1-01`)** + 模块四 | `maintenance_gate.py`, `database.py`, `plugins/manager.py`, `system_backup_service.py` | `test_cross_process_maintenance_gate.py` + `test_lock_01_02_03` 全过；模块四 `pull_merge` 暂存锁编排待模块四 | `PARTIAL_IMPLEMENTED` | 模块一跨进程门控与锁序已验证；模块四待集成 |
| **DEF-B2-03** | P1 | 密钥只读挂载格式/权限/全归档兼容性与禁 HTTP 头传递 | Batch 2-A + **模块一 (`WM1-02`)** + **模块五 (`WM5-03`)** | `system_backup_service.py`, `routers/backup.py`, `import_tx_service.py` | `KEY-01~05` + `X-Backup-Key` 拒收 (`400 E-4006`) + 宿主机双归档兼容验证通过；生产容器挂载复验待模块五 | `PARTIAL_IMPLEMENTED` | 模块一密钥边界与 API 禁传头已验证；容器实测待模块五 |
| **DEF-B2-04** | P1 | `FAULT-08` 细分为 DB 提交前/提交后及回滚期二次崩溃 | **模块一 (`WM1-09`)** | `tests/test_zip_import_tx_and_recovery.py` | `FAULT-08a/08b` + `FAULT-11/15/16/17/18`（含真实 `SIGKILL`）全过 | **`VERIFIED`（隔离全量通过）** | 模块一已闭环验收 |
| **R21B-NEW-1** | P1 | 跨 `/app/data` 与 `/app/worklog` 绑定挂载 `EXDEV` 与 `sync.sh` 隔离 | Batch 2-A + **模块一 (`WM1-04`)** | `import_tx_service.py`, `file_utils.py`, `settings.py` | `atomic_write_bytes(..., sync_dir=True)` 同区原子替换 + `undo/` `import_tx/` 同区持久化全过 | **`VERIFIED`（隔离全量通过；待生产部署）** | 模块一已闭环验收 |
| **R21B-NEW-2** | P1 | Docker Secret 只读挂载与 Fail-Closed | Batch 2-A + **模块一** + **模块五 (`WM5-03`)** | `docker-compose.yml`, `system_backup_service.py`, `import_tx_service.py` | 缺失/短密钥 `400 E-4006` Fail-Closed 已测通；Docker Secret 容器运行复验待模块五 | `PARTIAL_IMPLEMENTED` | 待模块五部署复验 |
| **R21B-NEW-3** | P0 | 启动崩溃恢复与二次失败 `RECOVERY_REQUIRED.lock` 写冻结 | Batch 2-A + **模块一 (`WM1-08`)** | `maintenance_gate.py`, `import_tx_service.py`, `main.py`, `auth.py`, `routers/system.py` | `FAULT-12/19/20/21` + 启动期 `recover_on_startup()` + `/system/recovery/status|unlock` + `settings.js` 横幅全过 | **`VERIFIED`（隔离全量通过；待生产部署）** | 模块一已闭环验收 |

### 2.2 最终技术审查新增风险与缺陷台账（`DEF-B2-05 ~ DEF-B2-09`）

> 以下 5 项均处于 **`PLANNED`** 状态；在对应代码实施、故障注入测试与验收证据齐全前，**严禁标记为 `VERIFIED`**。

| 编号（归属模块 / 等级） | 问题描述 | 代码涉及范围 | 设计修订 | 自动化测试 | 故障注入场景 | 验收证据 | 当前状态 |
|---|---|---|---|---|---|---|---|
| **DEF-B2-05**<br>（模块一 `WM1-01` / Batch 2-A 补强 · **P0**） | `WorkspaceMaintenanceGate` `_maintenance_active`/`_active_writers` 仅存进程内内存、`writer_guard()` 未对 `.maintenance.lock` 获取跨进程共享锁 | `backend/app/utils/maintenance_gate.py`, `backend/app/main.py` (`_assert_single_worker_runtime`, `_is_maintenance_write_route`) | 已实施**方案 B + 单 Worker 纵深防御**：`writer_guard()` 对 `.maintenance.intent` 探 `LOCK_SH\|LOCK_NB` 并全程持 `.maintenance.lock LOCK_SH\|LOCK_NB`；`maintenance_guard()` 持 `.maintenance.intent LOCK_EX\|LOCK_NB` 再取 `.maintenance.lock LOCK_EX\|LOCK_NB`；`lifespan` 禁止 `workers>1` 误配 | 已测跨进程互斥/超时/排空、`WEB_CONCURRENCY=2`/`--workers=2` 启动阻断及 HTTP 维护路由豁免中间件死锁修复 | 跨进程子进程持 `writer_guard` (`LOCK_SH`) 遭 `SIGKILL` 后父进程立刻成功取 `LOCK_EX` | `tests/test_cross_process_maintenance_gate.py` (6/6 PASS) | **`VERIFIED`（隔离全量通过；待生产部署）** |
| **DEF-B2-06**<br>（模块一 & 模块二 `WM1-02/07, WM2-01/05` · **P0/P1**） | `install_zip` 修改 `custom_plugins/`、`app_config` 与 `plugins_data/`，与包含同一资产的 `SystemBackupService.create_system_backup()` 及恢复事务共享数据交集 | `backend/app/plugins/manager.py`, `backend/app/services/system_backup_service.py`, `backend/app/services/backup_service.py`, `import_tx_service.py` | **模块一侧已完成**：`PluginManager.set_enabled/install_zip/uninstall_plugin` 接入 `L0 writer_guard`；`create_system_backup()` 支持 `MaintenanceLease` 并持 `L3` 唯一所有权；系统维护期间 `L0` 拒插件变更 (`409 E-4007`)；普通 `export_zip`/`create_local_backup` 保持 `L0` | `test_system_backup_maintenance_lease_l3_ownership_and_plugin_exclusion` PASS；插件安装完整运行态回滚与 `L-PLG` 留待**模块二** | 完整系统备份 `L0-M -> L3` 与插件变更 `L0` 互斥验证通过；插件升级中途/重挂载失败回滚注入待**模块二** | `tests/test_cross_process_maintenance_gate.py`（模块一侧证）；`test_plugin_zip_tx.py`（待模块二） | **`PARTIAL_IMPLEMENTED`（模块一门控与 L3 互斥已完成，插件安装全运行时事务待模块二）** |
| **DEF-B2-07**<br>（模块一 `WM1-05, WM1-09` · **P0**） | `Database.write_lock` 仅为进程内 `RLock`、`read_conn()` 无注册跟踪，且跨线程直接 `interrupt()+close()` 替换 DB 文件存在崩溃风险 | `backend/app/database.py` (`_ManagedConnectionProxy`, `_ManagedCursorProxy`, `WeakKeyDictionary` 私密隔离), `backend/app/plugins/manager.py`, `backend/app/services/system_backup_service.py`, `backend/app/services/import_tx_service.py` | 已实施 8 步安全关闭生命周期：`_db_maintenance_barrier` 阻新连接/查询/事务、全入口连接/游标/事务注册表、优先自然排空、`interrupt()` 请求后由连接所有者自关闭、强制 `active_connections==0 && active_transactions==0 && open_cursors==0` 方可清 `-wal/-shm` 与双 `fsync` 替换；**超时未排空或 `close()` 失败中止替换并写入/保留 `RECOVERY_REQUIRED.lock`** | `tests/test_sqlite_connection_lifecycle.py` (7/7 PASS) + `test_fault_19_*` + `test_fault_20_*` + `sqlite3.connect` 全仓扫描确认零活库裸连接泄漏 | 长读等待/超时 `interrupt()` 后所有者自关、未释连接/游标 (`FAULT-19/20`) 阻断替换、原生 `_raw`/`_conn` 逃逸阻断、竞争并发读阻断、数据库恢复失败保锁 (`FAULT-21`) | `tests/test_sqlite_connection_lifecycle.py` (7/7 PASS) & `tests/test_zip_import_tx_and_recovery.py` | **`VERIFIED`（隔离全量通过；待生产部署）** |
| **DEF-B2-08**<br>（模块四 `WM4-04, WM4-05` · **P0/P1**） | `AttachmentService.delete_attachment`（`attachment_service.py:76-87`）直接先删文件后删 DB；**非意图先行协议**在文件/MD/DB 完成操作后、状态落盘前崩将无法分辨真实状态；不可只按状态名推测修复 | `backend/app/services/attachment_service.py:76-87`, `backend/app/services/attachment_tx_service.py` (新建), `backend/app/main.py` (`lifespan`) | 制定 **9 状态意图先行协议（Write-Ahead Intent）**：`PREPARED -> FILE_STAGE_INTENT -> FILE_STAGED -> MARKDOWN_UPDATE_INTENT -> MARKDOWN_UPDATED -> DB_COMMIT_INTENT -> DB_COMMITTED -> COMPLETED / ROLLBACK_REQUIRED`；每次状态更新强制“临时文件+`fsync`+原子替换+父目录 `fsync`”；日志保存完整 DB 行、原路径、文件 `sha256`、MD 原文及 `sha256`；启动恢复必须**三方实证核对**（在 `DB_COMMIT_INTENT` 必查 SQLite 行是否已删），**无法确认即保持 `RECOVERY_REQUIRED.lock`**，严禁碰历史 14 条附件异常 | `WM4-05`：9 状态意图先行与双 `fsync` 落盘单测；三方真实状态交叉核对（含 `DB_COMMIT_INTENT` 已提交 vs 未提交双向分支）；历史 14 条 `original_name`/`created_at` 零篡改断言 | **4+1 意图先行 `SIGKILL` 崩溃窗口**：(1) 文件移动成功、`FILE_STAGED` 未写入（停 `FILE_STAGE_INTENT`）；(2) MD 修改成功、`MARKDOWN_UPDATED` 未写入（停 `MARKDOWN_UPDATE_INTENT`）；(3) SQLite 删除已提交、`DB_COMMITTED` 未写入（停 `DB_COMMIT_INTENT`）；(4) 暂存清理成功、`COMPLETED` 未写入（停 `DB_COMMITTED`）；(5) 三方证据矛盾/不可确认提交结果时维持 `RECOVERY_REQUIRED.lock` | `tests/test_consistency_and_init_trash.py` 9 状态意图先行与 `SIGKILL` 崩溃恢复日志（待实施） | **`PLANNED`** |
| **DEF-B2-09**<br>（模块三 `WM3-01, WM3-06` · **P0**） | 普通启动对未升级存量库抛 `SchemaMigrationRequiredError` 后需独立 CLI 入口；且需核查 CLI 调 `SystemBackupService.create_system_backup()` 是否存在 `L3` 嵌套重入锁死风险（不得依赖 `RLock` 掩盖跨进程重入） | `backend/app/database.py`, `backend/app/cli/migrate.py` (新建), `backend/app/services/system_backup_service.py:290-316, 484`, `docker-compose.yml` | 新增 `python -m app.cli.migrate --action migrate-schema`（支持 `--verify-only`）：CLI 外层一次性持 `L0-M -> L1 -> L2` 生成连续 `MaintenanceLease` 后调 `create_system_backup(maintenance_lease=lease)`，**`L3` 仅由备份服务内部唯一取放、CLI 绝不自取 `L3`**，快照后在同窗口内取 `L4` 跑 `BEGIN IMMEDIATE` 迁移（零窗口间隙、无 `L3` 嵌套、无 `RLock` 掩盖） | `WM3-06` 迁移 8 项 + CLI `--verify-only` / 无密钥拒迁 / `MaintenanceLease` 防嵌套调用验证 / `L3` 调用方禁自取断言 | **CLI 迁移崩溃与锁重入测试**：(1) 外层传 `MaintenanceLease` 连续快照+迁移成功无自锁；(2) 验证外层误加 `L3` 立刻被检测失败；(3) 快照后与 `BEGIN IMMEDIATE` 中途退出/异常回滚后原库无损 | `tests/test_notifications_reliability.py` CLI 迁移与锁所有权测试日志（待实施） | **`PLANNED`** |

---

## 三、异地灾备专项追踪（明确延期）

| 编号 | 追踪事项 | 关联设计文档 | 当前状态 | 说明 |
|---|---|---|---|---|
| **OFFSITE-01** | 异地备份目标选择与配置（WebDAV / 对象存储 / 异地 NAS） | `OFFSITE_BACKUP_PROPOSAL.md` | **`DEFERRED_WAITING_FOR_RESOURCES`** | 用户尚未确认具体外部存储目标与凭证资源，禁止自行创建或采购资源 |
| **OFFSITE-02** | 异地加密系统备份实际上传与定期调度 | `OFFSITE_BACKUP_PROPOSAL.md` | **`DEFERRED_WAITING_FOR_RESOURCES`** | 尚未实际执行任何异地上传，**不得标为 `VERIFIED`** |
| **OFFSITE-03** | 异地备份拉取与跨宿主机灾难恢复演练 | `OFFSITE_BACKUP_PROPOSAL.md` | **`DEFERRED_WAITING_FOR_RESOURCES`** | 尚未执行实际异地恢复演练，**不得标为技术验证通过** |

<a id="codex-wm1"></a>
## 四、2026-12-13 Codex 接管复核 · WM1

以上各行作为历史验收快照保留。下表按综合计划 §3.3 复核本地工作树，作为交接当时 WM1 技术状态。原 VERIFIED 只沿用至已有测试直接覆盖的范围。按任务整体判定，已发现缺口记 IN_PROGRESS，已有实现但缺验证记 IMPLEMENTED_UNVERIFIED。未找到逐项用户签收记录，NOT_REVIEWED 表示未取得可核对的签收证据。生产统一验证仍待 WM5。

源码相对 backend/app，前端相对仓库根。测试位于 tests/，Z 为 test_zip_import_tx_and_recovery.py，D 为 test_sqlite_connection_lifecycle.py，G 为 test_cross_process_maintenance_gate.py，B 为 test_batch2a_foundation.py，S 为 test_system_backup.py。专项 Z/D/G 合计 27 项通过。详见[测试对照](CODEX_HANDOVER_REPORT.md#tests)和[风险登记补充](PHASE2_1_B_BATCH2_RISK_REGISTER.md)。

| 任务编号 | 任务描述 | 实施状态 | 源码证据 | 测试证据 | 风险 | 用户验收状态 | 下一步 |
|---|---|---|---|---|---|---|---|
| WM1-01 | 11 状态、冻结、跨进程门控、租约和单 worker | IN_PROGRESS | services/import_tx_service.py:126–154,489–652,722–799，utils/maintenance_gate.py:116–399，main.py:73–129 | G:64–309 多进程、SIGKILL、HTTP、租约，Z:449–525 重启 | DEF-B2-05、NEW-3，同线程请求隔离、冻结持久化 | NOT_REVIEWED | 与 05 先审请求归属和丢失状态的阻写 |
| WM1-02 | 空间与主密钥、强制加密快照、唯一 L3 | IN_PROGRESS | services/import_tx_service.py:247,477–552，services/system_backup_service.py:157–181,475–499 | Z:151,303–327，G:242，B:78,153，S:158 | DEF-B2-03/06，环境回退和多服务 Secret | NOT_REVIEWED | 核准只读文件边界并补缺文件反例，WM5 再验容器 |
| WM1-03 | 有界上传、安全 ZIP 暂存和规范化 | VERIFIED_OFFLINE | routers/backup.py:46–65，utils/safe_archive.py:112–220 起，services/import_tx_service.py:276–328 | B:191,256,344，Z:328,720 | R21B-003，限制不等于生产容量保证 | NOT_REVIEWED | 保留限制、畸形包与冲突回归 |
| WM1-04 | merge、显式确认 replace、undo、目标同区原子写 | VERIFIED_OFFLINE | services/import_tx_service.py:380–447,657–721,808–876，utils/file_utils.py:53–89 | Z:193,340,456,682 | R21B-008、NEW-1，未在真实跨挂载环境演练 | NOT_REVIEWED | 保留未变附件与包外文件断言，另验真实挂载 |
| WM1-05 | SQLite 代理、屏障、排空、WAL/SHM、原库替换、禁用密钥头 | IN_PROGRESS | database.py:433–478,649–917，services/import_tx_service.py:878–938，services/system_backup_service.py:998–1047，routers/backup.py:37–59,135–195 | D 全组，Z:526,632,682,770，S:383 | DEF-B2-01/07，迭代代理和同库连接覆盖不足 | NOT_REVIEWED | 首先查清全部返回边界、归零范围和真实替换窗口 |
| WM1-06 | 提交后严格一致性和未变附件检查 | VERIFIED_OFFLINE | services/import_tx_service.py:606–652，services/integrity_service.py:104–373 | B:365，Z:366,489 | R21B-008，校验范围不证明恢复来源 | NOT_REVIEWED | 保留异常分类与提交失败回滚回归，联验 08 |
| WM1-07 | 导入和本地恢复统一调用、API、设置页 | IN_PROGRESS | services/backup_service.py:71,684，routers/backup.py:46,135，frontend/js/pages/settings.js:990–992,1479–1539,1640–1675 | Z:383,682，G:199，前端静态 smoke，浏览器未验 | R21B-008、NEW-3，未知状态被显示为已回滚或未冻结 | NOT_REVIEWED | 核实结果反馈并补独立浏览器交互 |
| WM1-08 | 启动恢复、状态查询与受控解锁 | IN_PROGRESS | main.py:139–153,270–290，routers/system.py:175–212，services/import_tx_service.py:946–1085 | Z:456,489,526 覆盖正常重启与特定脏库拒绝 | NEW-3、DEF-B2-01，丢失日志、恢复来源、加载顺序 | NOT_REVIEWED | 缺证保持冻结，核实双恢复证明，附件事务按 WM4 |
| WM1-09 | 专项、故障、多进程和回归 | IN_PROGRESS | services/import_tx_service.py:515–610,735–773,893–914，services/system_backup_service.py:1036–1044 | Z、D、G，实际窗口见报告 | DEF-B2-04/07，FAULT-02 和替换至目录同步窗口证据不足 | NOT_REVIEWED | 对照每个注入点补齐并重新全量回归 |

NEW-n 对应 R21B-NEW-n。模块整体 IN_PROGRESS，WM2/WM3 集成验收 BLOCKED。异地三项继续 DEFERRED_WAITING_FOR_RESOURCES，用户已确认资源延期，未取得技术验收或无条件豁免。


<a id="wm1-r"></a>
## 五、2026-12-14 Module 1-R 当前结论

[最终验收报告](PHASE2_1_B_MODULE1_R_FINAL_ACCEPTANCE.md) §5 定义证据代号，§7 记录 341 收集、330 通过、11 排除，§10 列出 G01～G20。以下九行取代接管时点的当前判断，生产均为 NOT_DEPLOYED。

| 任务 | 接管技术状态 | 本轮结果 | 关键证据 | 最终技术状态 | 用户验收 |
|---|---|---|---|---|---|
| WM1-01 | IN_PROGRESS | 任务身份、跨进程门控、状态持久化 | G、Z-J/P | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-02 | IN_PROGRESS | 文件唯一生产来源、兼容性预检、Secret 最小授权 | B、S、Z-KEY、G | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-03 | VERIFIED_OFFLINE | 暂存根保护、成员名检查、边界回归 | B SEC-ZIP、Z 上传 | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-04 | VERIFIED_OFFLINE | 合并、替换确认、分步撤销回归 | Z MODE、C/W | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-05 | IN_PROGRESS | 同库登记、查询屏障、独占替换 | D、Z-T/W/C | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-06 | VERIFIED_OFFLINE | 严格校验失败回滚、历史字段验证 | B、Z-A/L/H | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-07 | IN_PROGRESS | 编号关联、未知状态、防重、冻结 | Z API、F | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-08 | IN_PROGRESS | 启动顺序、证据冲突冻结、解锁双证 | G、Z-E/M/U/H/J | VERIFIED_OFFLINE | NOT_REVIEWED |
| WM1-09 | IN_PROGRESS | 补故障窗口、浏览器、全量回归 | FAULT 表、专项、离线全集 | VERIFIED_OFFLINE | NOT_REVIEWED |

DEF-B2-02 和 06 仅更新本模块锁序与互斥证据。模块二插件安装事务、模块三迁移及模块四附件事务未实施。正式用户验收、生产 Secret 和容器内历史归档验证仍待办理。


<a id="wm5-offline"></a>
## 2026-12-14 综合离线复核及 12 月 15 日补验

本节更新上方各时点记录。业务版本 fc3ee4b，测试版本 f92ea67，详见[综合证据](PHASE2_1_B_OFFLINE_ACCEPTANCE.md)。VERIFIED_OFFLINE 限本地技术范围，用户功能签收 NOT_REVIEWED，生产 NOT_DEPLOYED。

| 工作包 | 关联条目 | 证据 | 技术状态 |
|---|---|---|---|
| WM1-01～09 | R21B-002、003、004、008，DEF-B2-01～05、07，NEW-1～3 | [1-R 验收](PHASE2_1_B_MODULE1_R_FINAL_ACCEPTANCE.md)，导入回滚、连接、路径、密钥、浏览器及全量回归 | VERIFIED_OFFLINE，DEF-B2-03、NEW-2 实机部分 BLOCKED |
| WM2-01～05 | R21B-016、DEF-B2-02、06 | test_plugin_zip_tx 的限额、双故障、互斥、重启恢复及 SDK 回归 | VERIFIED_OFFLINE |
| WM3-01、06 | R21B-006、DEF-B2-09 | test_notifications_reliability 旧包、无损迁移、幂等与故障测试 | VERIFIED_OFFLINE |
| WM3-02～05 | R21B-010、011、012、014、015 | 同文件的告警、重试、摘要与 SMTP，test_subproject_c 和设置页 | VERIFIED_OFFLINE |
| WM4-01、05 | R21B-017 | test_system_init、test_consistency_and_init_trash 和浏览器双校验 | VERIFIED_OFFLINE |
| WM4-02、05 | R21B-013、018 | test_trash_all_entities、记录回归及项目报告路径、分享和版本清理 | VERIFIED_OFFLINE |
| WM4-03、05 | R21B-001、007 | test_subproject_d、test_sync_safety 和文件撤销与强杀测试 | VERIFIED_OFFLINE |
| WM4-04、05 | R21B-005、009，DEF-B2-08 | test_attachment_tx、标签、外键、索引及恢复冲突 | VERIFIED_OFFLINE |
| WM5-01、02 | 全量与组合演练 | f92ea67 收集 419，408 通过，11 实机排除，253 警告。混合恢复通过。构建过滤另验 314 项输入和 37 项排除 | VERIFIED_OFFLINE |
| WM5-03 | 生产验证 | 16 项入口及探针保护测试与独立 rclone 容器验证通过，生产尚未验证。未授权生产发布、备份、迁移、真实历史解密、live 联调或主动同步 | BLOCKED |
| WM5-04 | 证据和基线核对 | 原基线 28 文件、14 附件行后由用户主动初始化清空，按用户要求保留空状态。WebDAV 28/657 未变，SOURCE_EMPTY 阻断。旧数据不变条件不再成立 | 只读差异复核完成，生产未验收 |

TD-001、003、007 继续 OUT_OF_SCOPE。TD-002 仅标签写回覆盖，插件权限债务仍开放。TD-004 的导入、同步合并与本地备份保护已离线验证。TD-005、006、008 对应回收站级联、标签写回、项目报告往返与重建通过离线测试。OFFSITE-01～03 继续 DEFERRED_WAITING_FOR_RESOURCES，延期决定不等于技术通过。
