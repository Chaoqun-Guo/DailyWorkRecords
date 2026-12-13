# Phase 2.1-B 模块一：ZIP 导入事务、数据库恢复生命周期与密钥安全边界实施报告

**报告日期**: 2026-12-13  
**实施范围**: `WM1-01 ~ WM1-09`、`DEF-B2-01`、`DEF-B2-04`、`DEF-B2-05`、`DEF-B2-07`、`R21B-002`、`R21B-003`、`R21B-008`、`R21B-NEW-1`、`R21B-NEW-3` 及 `DEF-B2-02` / `DEF-B2-03` / `DEF-B2-06` 的模块一侧边界  
**实施边界**: 仅完成本地源码改造、隔离测试与全量离线回归验证；**严格未修改生产数据、未重建/重启生产 Docker 容器、未进入模块二至模块五**。

---

## 1. 已完成功能摘要

1. **不可绕过 SQLite 连接生命周期注册表与安全维护屏障（`WM1-05` / `DEF-B2-07`）**
   - 在 [database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py) 实现 `_ManagedConnectionProxy`、`_ManagedCursorProxy` 与 `DatabaseMaintenanceBarrierError`，并使用模块级 `WeakKeyDictionary`（`_RAW_HANDLES`、`_CURSOR_OWNERS`、`_RAW_HANDLES_DB`）隐藏原生 `sqlite3.Connection` / `sqlite3.Cursor` 实例，阻断 `_raw` / `backup()` / `iterdump()` 等逃逸。
   - 在 [manager.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py) 对 `_ReadOnlyConnectionProxy`、`_ReadOnlyCursorProxy`、`_SafeWriteConnectionProxy` 与 `_SafeWriteCursorProxy` 采用 `_PLUGIN_PROXY_CONNS` 映射隔离，阻止插件侧通过 `_conn` / `_cur` 绕过拦截。
   - 在 [system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py) 的 `_create_sqlite_snapshot()` 移除裸 `sqlite3.connect(src_path)`，改为 `self.db.managed_backup_to(staging_db)`。
   - 实现 8 步数据库安全关闭与恢复屏障（`begin_maintenance_barrier` / `wait_and_drain_connections` / `set_barrier_verification_owner` / `end_maintenance_barrier`）：优先自然排空，超时发 `interrupt()` 请求并由连接所有者自关闭；强制 `active_connections == 0 && active_transactions == 0 && open_cursors == 0` 三项归零门禁方可清理 `-wal`/`-shm` 并双 `fsync` 原子替换；排空超时或关闭异常时 fail-closed 中止替换并保持 `RECOVERY_REQUIRED.lock`。

2. **跨进程 `WorkspaceMaintenanceGate`、单 Worker 守卫与统一锁顺序（`WM1-01` / `DEF-B2-05` / `DEF-B2-06`）**
   - 在 [maintenance_gate.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/maintenance_gate.py) 落地决策方案 B 跨进程文件锁协议：
     - 普通写入 `writer_guard()` 对 `.maintenance.intent` 尝试 `LOCK_SH|LOCK_NB`（非阻塞探针）并全程持 `.maintenance.lock` `LOCK_SH|LOCK_NB`，同时携带 `ContextVar` 协同放行机制（在维护门控已持 `EX` 时仅同请求链受控内部事务重入）。
     - 维护操作 `maintenance_guard()` 先非阻塞持 `.maintenance.intent` `LOCK_EX|LOCK_NB` 阻断跨进程/同进程新写入，排空在途 writer 后，轮询 `.maintenance.lock` `LOCK_EX|LOCK_NB` 直至所有跨进程写入者退出，产出生效不可伪造令牌 `MaintenanceLease`。
   - 在 [main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py) 添加 `_assert_single_worker_runtime()`（拒绝 `WEB_CONCURRENCY>1` / `UVICORN_WORKERS>1` / `--workers>1`，`503 E-5003`），并添加 `_is_maintenance_write_route()` 豁免中间件对 `/api/v1/backup/import`、`/api/v1/backup/system-archives`、`/api/v1/system/recovery/unlock` 及 `/api/v1/backup/archives/*/restore` 的前置 `writer_guard()` 包裹，避免自死锁（`409 E-4007`）。
   - 在 [system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py) 明确 `L3`（`.system_backup.lock`）唯一所有权：外部持有 `MaintenanceLease` 时跳过外层再取 `L0-M`，但 `L3` 始终仅由 `create_system_backup()` 内部唯一获取；`restore_system_backup(..., allow_overwrite_production=True)` 受 `_TrustedRollbackCapability` 强类型令牌约束，禁止普通调用方越权覆写生产路径。
   - 在 [manager.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py) 为 `set_enabled`、`install_zip`、`uninstall_plugin` 接入 `L0 writer_guard()`，确保系统恢复与完整系统备份期间（`L0-M`）阻止并发插件配置及 `plugins_data` 变更（返 `409 E-4007`）。

3. **11 状态 `ImportTxService`、全链路原子提交与崩溃自动恢复（`WM1-02 ~ WM1-08` / `DEF-B2-01` / `R21B-NEW-1,3`）**
   - 在 [file_utils.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/file_utils.py) 新增 `fsync_dir()`、`atomic_write_json()` 并将 `atomic_write_bytes(..., sync_dir=True)` 强化为写入 `.tmp` → 文件 `os.fsync()` → `os.replace()` → 父目录 `os.fsync()`。
   - 新增 [import_tx_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/import_tx_service.py)，实现完整 11 状态事务机（`PRECHECK -> SNAPSHOT_CREATING -> SNAPSHOT_VERIFIED -> STAGING -> STAGING_VALIDATED -> COMMITTING -> POST_VALIDATING -> COMMITTED / ROLLING_BACK / ROLLED_BACK / FAILED_NEEDS_MANUAL_RECOVERY`）：
     - 严格执行 `L0-M -> L1 (.import_tx.lock) -> L2 (.sync.lock) -> [L3] -> L4` 锁顺序。
     - `PRECHECK` 验证只读密钥文件可读且兼容、检查 `root_path` 与 `data_path` 剩余空间（不足返 `507 E-4008`）、校验导入模式（默认 `merge`，`replace` 必须显式 `confirm_replace=True`）。
     - 导入前强制执行 `SystemBackupService.create_system_backup(maintenance_lease=lease)` + `inspect_system_backup()` 双重校验（失败立即 fail-closed 退出，零落盘）。
     - 通过 [safe_archive.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/safe_archive.py) 进行流式 ZIP 安全边界扫描、Frontmatter 与 ID 同群冲突检测（`409 E-4009`）、`undo/backup` 与 `undo/removed` 同区备份，再执行原子文件切换与 `BackupService.rebuild_index()`。
     - 对未发生内容变更的已有附件保留其原始 `original_name` 与 `created_at`；提交前验证 `IntegrityService.check_strict()`（含 `replace` 全量 SHA-256 清单与 `merge` 新入文件清单）及未变更附件元数据一致性。
     - 提交或后验任一步骤失败触发 `_rollback_tx()`：幂等撤销文件（`undo/` 损坏时自动从前置 `.dwrbackup` 还原）+ 若 `db_rebuild_started` / `db_committed` / 库哈希变更，则经 8 步数据库安全屏障调用 `restore_database_from_archive()` 从前置 `.dwrbackup` 恢复原库（包括 `api_tokens`、`share_links`、14 条历史附件原貌等全部表），严禁以 `rebuild_index()` 冒充 DB 回滚。
     - 任意回滚或排空失败记录 `dirty_db_sha256` 并写入 `data/import_tx/RECOVERY_REQUIRED.lock`，冻结全局写入（`503 E-5003`）。
   - 在 [main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py) `lifespan` 启动最前端执行 `ImportTxService(db, settings).recover_on_startup()`，并调整当处于 `RECOVERY_REQUIRED` 锁态时跳过 `init_schema` / `ensure_auth_initialized` / `hydrate_llm_settings` 写初始化以避免服务启动崩溃，同时在 [auth.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/auth.py) 使 `ensure_auth_initialized()` 优先通过只读连接检查 `app_config`，保证管理员在冻结态下可正常登录并访问 `/api/v1/system/recovery/status` 与 `/api/v1/system/recovery/unlock`。

4. **API 密钥边界、流式上传与前端 UI 闭环（`WM1-02, 07, 08` / `DEF-B2-03`）**
   - 在 [backup.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/routers/backup.py) 彻底禁用 HTTP `X-Backup-Key` 请求头（`/import`、`/archives/{filename}/restore`、`/system-archives`、`/system-archives/{filename}/verify` 统一拒收 `400 E-4006`）；`/import` 接入 `read_upload_bounded()` 并支持 `mode` / `confirm_replace`。
   - 在 [backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py) 将 `export_zip` 包裹在 `writer_guard()`，并将 `import_zip` 与 `restore_local_backup` 统一收口委托 `ImportTxService.run_zip_import()`。
   - 在 [system.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/routers/system.py) 新增 `GET /api/v1/system/recovery/status` 与 `POST /api/v1/system/recovery/unlock`（强制检查 `db_restored` / 非脏库、SQLite `integrity_check`、`foreign_key_check`、`check_strict()` 与历史附件指纹）。
   - 在 [settings.js](file:///Users/guocq317/Downloads/DailyWorkRecords/frontend/js/pages/settings.js) 新增导入模式选择器 `#set-zip-import-mode`、`replace` 不可逆风险二次确认弹窗、事务状态展示及 `RECOVERY_REQUIRED` 冻结提示横幅与 `#btn-recovery-unlock` 操作。

---

## 2. 修改与新增文件清单

### 2.1 后端与前端源码（不含生产配置与镜像文件）
| 文件 | 变更类型 | 核心职责 |
|---|---|---|
| [backend/app/database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py) | 修改 | SQLite 受管代理与游标/事务注册表、维护屏障、安全所有者自关闭、`managed_backup_to()` |
| [backend/app/utils/maintenance_gate.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/maintenance_gate.py) | 修改 | 跨进程 `.maintenance.intent` + `.maintenance.lock` (`LOCK_SH`/`LOCK_EX`) 门控与 `MaintenanceLease` |
| [backend/app/utils/file_utils.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/file_utils.py) | 修改 | `fsync_dir()`、`atomic_write_json()`、写后目录 `fsync` |
| [backend/app/services/import_tx_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/import_tx_service.py) | 新增 | `ImportTxService` 11 状态事务机、前导快照、合并/替换提交、DB 回滚、启动恢复、`unlock_recovery` |
| [backend/app/services/system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py) | 修改 | 托管连接备份、`L3` 唯一所有权、`_TrustedRollbackCapability`、`restore_database_from_archive()` |
| [backend/app/services/backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py) | 修改 | `export_zip` `writer_guard`、将 `import_zip`/`restore_local_backup` 委托至 `ImportTxService` |
| [backend/app/plugins/manager.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py) | 修改 | `WeakKeyDictionary` 代理隔离及 `set_enabled`/`install_zip`/`uninstall_plugin` `L0` 门控接入 |
| [backend/app/auth.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/auth.py) | 修改 | `ensure_auth_initialized()` 先行只读探测，保障冻结态下登录可核验解锁 |
| [backend/app/main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py) | 修改 | 单 Worker 运行守卫、维护路由中间件豁免、`lifespan` 启动恢复前置调用（含模块四钩子注释） |
| [backend/app/routers/backup.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/routers/backup.py) | 修改 | 禁用 HTTP `X-Backup-Key` 头、`read_upload_bounded()`、`mode`/`confirm_replace` 参数接入 |
| [backend/app/routers/system.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/routers/system.py) | 修改 | 新增 `/api/v1/system/recovery/status` 与 `/api/v1/system/recovery/unlock` |
| [frontend/js/pages/settings.js](file:///Users/guocq317/Downloads/DailyWorkRecords/frontend/js/pages/settings.js) | 修改 | 恢复冻结态横幅与解锁按钮、`merge`/`replace` 导入模式、二次确认与状态反馈 |

### 2.2 测试与文档
| 文件 | 变更类型 | 说明 |
|---|---|---|
| [tests/test_sqlite_connection_lifecycle.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_sqlite_connection_lifecycle.py) | 新增 | 7 项 SQLite 连接/游标生命周期与屏障专项测试 |
| [tests/test_cross_process_maintenance_gate.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_cross_process_maintenance_gate.py) | 新增 | 6 项跨进程 `flock`、`SIGKILL`、单 Worker 守卫、`L3` 所有权与并发无死锁测试 |
| [tests/test_zip_import_tx_and_recovery.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_zip_import_tx_and_recovery.py) | 新增 | 14 项 `KEY`、`MODE`、`SEC-ZIP`、`LOCK`、`FAULT-01~21`、`SIGKILL` 启动恢复与 API 端到端测试 |
| [tests/conftest.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/conftest.py) | 修改 | `isolated_env` 自动挂载隔离的 `0o600` 备份密钥文件（`WORKLOG_BACKUP_KEY_FILE`） |
| [tests/test_system_backup.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_system_backup.py) | 修改 | 适配密钥文件模式与校验 HTTP `X-Backup-Key` 被拒收（`400 E-4006`） |
| [tests/test_config_and_path_safety.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_config_and_path_safety.py) | 修改 | 在 `create_local_backup` 前置入至少 1 份非空 `.md` 文件以符合非空归档安全基线 |
| [docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md) | 修改 | 仅更新模块一对应条目证据与状态；未触动模块二～五与异地灾备状态 |

> **未改动基线确认**：`backend/app/utils/safe_archive.py`、`backend/app/config.py`、`backend/app/services/integrity_service.py`、`backend/app/services/sync_service.py`、`docker-compose.yml`、`backend/Dockerfile` SHA-256 与 Step 0 基线完全一致。

---

## 3. 全仓 `sqlite3.connect` 审计与锁顺序实证

### 3.1 `backend/` 下全部 `sqlite3.connect(` 出现位置
1. `backend/app/database.py:870` (`Database.connect()`) —— 唯一活库连接工厂，强制走注册表、`begin_maintenance_barrier` 检查与 `_ManagedConnectionProxy`。
2. `backend/app/database.py:897` (`Database.managed_backup_to()`) —— 仅用于向独立隔离 `staging_db_path` 写入 `.backup()` 目标，且源连接全程经 `_RAW_HANDLES` 受控读取。
3. `backend/app/services/system_backup_service.py:354, 856, 937, 1025` —— 均以只读 URI (`file:...?mode=ro`, `uri=True`) 检查临时沙箱副本（`staging_db` / `tmp_db` / `stage_db`），**零活库 `worklog.db` 裸连接绕过**。

### 3.2 统一锁顺序实证
- **常规写路径**: `L0 (writer_guard: .maintenance.intent SH + .maintenance.lock SH)` → `[业务锁如 L2 .sync.lock / 插件执行]` → `L4 (Database.write_lock + SQLite BEGIN IMMEDIATE)`
- **导入/恢复/启动恢复维护路径**: `L0-M (maintenance_guard: .maintenance.intent EX 阻新 + 排空 writer + .maintenance.lock EX)` → `L1 (.import_tx.lock)` → `L2 (.sync.lock)` → `[L3 (.system_backup.lock，仅 create_system_backup 内部唯一获取)]` → `L4` / `_db_maintenance_barrier`
- **HTTP 中间件豁免路径**: `_is_maintenance_write_route` 仅放行 `/api/v1/backup/import`、`/api/v1/backup/system-archives`、`/api/v1/system/recovery/unlock`、`/api/v1/backup/archives/*/restore`，防止外层取 `L0` 与服务内层 `L0-M` 自死锁。

---

## 4. 自动化测试与故障注入结果

### 4.1 模块一专项验证套件
执行命令：
```bash
.venv/bin/pytest tests/test_zip_import_tx_and_recovery.py tests/test_sqlite_connection_lifecycle.py tests/test_cross_process_maintenance_gate.py -v --tb=short
```
结果：**27 passed, 0 failed**（耗时 21.96s）：
- `tests/test_sqlite_connection_lifecycle.py`: **7/7 passed**（注册表追踪、屏障阻断查询与新游标、`_raw`/`_conn` 逃逸拦截、长读 `interrupt()` 后所有者自关、未关闭连接/游标超时 fail-closed、屏障与并发读竞态、`SystemBackupService` 托管连接验证）。
- `tests/test_cross_process_maintenance_gate.py`: **6/6 passed**（真实多进程 `flock` 互斥与排空、多进程 `SIGKILL` 后锁恢复、单 Worker 启动守卫、`HTTP` 维护路由不自死锁、`create_system_backup` 持 `MaintenanceLease` 的 `L3` 唯一所有权与插件互斥、并发无 ABBA 死锁压测）。
- `tests/test_zip_import_tx_and_recovery.py`: **14/14 passed**，覆盖：
  - `KEY-01~05`（缺失/不可读密钥 `400 E-4006` 且不漏密钥日志、禁用 `X-Backup-Key`）
  - `MODE-01~02`（`merge` 保留包外文件与未变更附件元数据、同实体 ID 跨路径冲突 `409 E-4009`、`replace` 无确认被拒及双确认原子清理）
  - `SEC-ZIP`（路径穿越 `..`、符号链接条目、`ZipPolicy` 超限 HTTP 413 `E-4001` 拦截）
  - `LOCK-01~03`（`.sync.lock` 与并发导入互斥 `409 E-4007`）
  - `FAULT-01~07, 09, 10, 13, 14`（空间不足 `507 E-4008`、前置快照/核验失败 fail-closed、畸形 ZIP/Frontmatter 错误回滚、`rebuild_index` 失败全库回滚、后验失败回滚、`COMMITTED` 幂等清理）
  - `FAULT-08a/08b/11/15/16/17/18`（真实子进程 `SIGKILL` 于 `SNAPSHOT_VERIFIED` / `STAGING` / `AFTER_FILES_COMMITTED` / `AFTER_DB_COMMITTED` 与回滚中二次崩溃及重复重启幂等，恢复 `api_tokens` 与历史附件指纹）
  - `FAULT-12/19/20/21`（未关闭连接 `FAULT-19`、未关闭游标 `FAULT-20`、数据库原子替换失败 `FAULT-21` 进入 `RECOVERY_REQUIRED.lock`、冻结态下重启、未修库拒解锁 `409 E-5003`、离线修复复验解锁成功及历史附件零篡改）

### 4.2 全量离线回归测试
执行命令：
1. `.venv/bin/pytest tests --collect-only -q` → **285 tests collected**（原基线 258 项 + 本次新增 27 项，无测试丢失）。
2. `.venv/bin/pytest tests -m "not system and not e2e" -q` → **274 passed, 11 deselected (live system/e2e)**（耗时 3m14s，**0 failed, 0 skipped**）。

---

## 5. 生产数据保护与只读复核证据

在所有代码修改与全量测试结束后执行只读对照（对比 `module1_step0_baseline.json`）：
- `./worklog/` 全部 **28 个文件**：大小与 SHA-256 **100% 匹配**，零写入/删除。
- `./data/worklog.db` SHA-256：`fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc`（与基线 **100% 一致**）。
- 生产 `PRAGMA integrity_check = ok`、`PRAGMA foreign_key_check = 0`。
- 生产 `attachments` 表 **14 条历史记录** 的 `(id, original_name, created_at)` 指纹与基线 **100% 一致**，严格未作改动。
- `./data/backups/system/` 既有归档（`dwr-system-backup-20261213-120354-001.dwrbackup`、`dwr-system-backup-20261213-121417-001.dwrbackup`）完整保留；`./data/import_tx/` 不存在（测试均在隔离临时目录执行）。

---

## 6. 未完成事项与边界声明

1. 本阶段仅完成了**本地代码实施与隔离环境验证**，尚未构建新 Docker 镜像或部署到生产容器（需后续统一/模块五部署阶段在授权后进行）。
2. 模块二（插件安装/升级全运行时回滚事务）、模块三（通知可靠性与独立迁移 CLI）、模块四（`pull_merge` 暂存事务、`AttachmentTxService`、`TrashService`、`SystemInitService`、`TagRepo` 一致性）、模块五（生产部署与端到端联调）均严格未在本模块实施。
3. 远程系统/Docker 容器集成用例（`tests/test_system_e2e_live.py` 等 11 项 `system`/`e2e` 用例）按执行边界未在离线阶段运行。
