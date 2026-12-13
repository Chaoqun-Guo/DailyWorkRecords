# Phase 2.1-B 模块一实施准备报告（只读检查）

**生成日期**: 2026-12-13  
**阶段定位**: Phase 2.1-B 综合治理与系统加固阶段——模块一（`WM1-01 ~ WM1-09`）实施前只读技术准备  
**唯一设计依据**:
1. [PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md)
2. [PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)
3. [PHASE2_1_B_PLAN_REVIEW_CHANGELOG.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_PLAN_REVIEW_CHANGELOG.md)

> [!IMPORTANT]
> **声明**：本报告仅基于只读源码审查、静态调用链追踪与离线测试收集结果编写。**本报告不构成任何代码实施、数据库迁移、生产数据操作或容器部署授权。** 本阶段未修改任何源码、测试、配置、Schema 或生产数据。

---

## 1. 准备结论与当前代码基线

### 1.1 准备结论

- **架构就绪度**：**有条件就绪（可进入模块一受控实施，前提是先落齐基础连接注册表/屏障与跨进程 `flock` 门控）**。
- **关键基线发现**：Batch 1（配置/路径隔离）与 Batch 2-A（`safe_archive.py`、`check_strict()`、`WorkspaceMaintenanceGate` 单进程原型、只读 Secret 密钥校验）已在宿主机代码与测试中落地；但模块一核心目标组件（`ImportTxService`、跨进程 `LOCK_SH` + `.maintenance.intent`、`Database` 连接注册表与维护屏障、`MaintenanceLease` 与 `SystemBackupService` 统一 `L0-M` 协调、新路由/前端契约）**当前均尚未实施**。

### 1.2 实证代码与测试基线

- **离线测试收集**（`.venv/bin/pytest tests --collect-only -q -m "not system and not e2e"`）：**`247/258 tests collected (11 deselected) in 0.46s`**（未运行测试写盘，收集阶段未污染生产库）。
- **核心基线文件最新落盘状态**：
  - [backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py)：`import_zip` 仍直接 `zf.read(info)` 写生产目录后调用 `rebuild_index()`；`routers/backup.py:41` 仍直接 `await file.read()` 且第 150、161 行仍接收 `X-Backup-Key` HTTP 请求头。
  - [maintenance_gate.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/maintenance_gate.py#L40-L185)：`writer_guard()` 仅检查内存 `_maintenance_active` 并未对 `.maintenance.lock` 加 `LOCK_SH`。
  - [database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py#L381-L458)：`connect()` 直接返回原生 `sqlite3.Connection`，`read_conn()` 无连接注册表、无游标跟踪、不进入 `writer_guard()` 也不检查维护屏障。
  - [system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py#L290-L508)：`create_system_backup()` 内部持有独占 `L3`（`_GLOBAL_SYSTEM_BACKUP_LOCK` + `.system_backup.lock`），尚未接入 `L0-M` 维护协调与 `MaintenanceLease`，且第 341 行直接调用原生 `sqlite3.connect()` 读取源库。
  - 缺失模块：`backend/app/services/import_tx_service.py`（未建）、`backend/app/cli/`（目录不存在）。

---

## 2. 模块一 `WM1` 任务与总体计划映射

| 任务编号 | 计划要求与核心内容 | 对应风险 / 审查缺陷 | 涉及文件 |
|---|---|---|---|
| **WM1-01** | `ImportTxService`（`data_path/import_tx/<tx_id>/state.json` 11 状态机 + 亚步持久化 + `RECOVERY_REQUIRED.lock` 503 冻结）+ **跨进程门控方案 B**（`.maintenance.intent` + `.maintenance.lock` `LOCK_SH`/`LOCK_EX`、`MaintenanceLease`、单 worker 启动自检） | `R21B-002`, `R21B-NEW-3`, `DEF-B2-02`, `DEF-B2-05` | `maintenance_gate.py`, `main.py`, `import_tx_service.py` |
| **WM1-02** | 导入前强制加密 `.dwrbackup` 快照、磁盘空间校验、只读密钥文件校验（`400 E-4006` fail-closed）；明确 `SystemBackupService.create_system_backup()` 唯一 `L3` 所有权及强制 `L0-M` / `MaintenanceLease` 协调 | `R21B-002`, `DEF-B2-03`, `DEF-B2-06`, `R21B-NEW-2` | `system_backup_service.py`, `import_tx_service.py` |
| **WM1-03** | `safe_archive.validate_and_extract_zip(..., ZipPolicy.for_worklog())` 流式提取至 `data_path/import_tx/<tx_id>/staging/` + `read_upload_bounded()` | `R21B-003` | `routers/backup.py`, `import_tx_service.py`, `safe_archive.py` (复用) |
| **WM1-04** | 实现 `mode="merge"`（保留包外文件、同 ID 多路径冲突拦截、保留未变附件元数据）与双重确认 `mode="replace"`（孤儿迁入 `undo/removed/`）；同挂载点 `.tmp.*` 原子替换 + 父目录 `fsync` | `R21B-008`, `R21B-NEW-1` | `import_tx_service.py`, `file_utils.py` |
| **WM1-05** | **8 步 SQLite 连接安全关闭与原子恢复生命周期**（`_db_maintenance_barrier`、全入口连接/游标/事务注册表、所有者安全关闭、`active_connections==0 && active_transactions==0 && open_cursors==0` 硬门禁、清 `-wal/-shm`、双 `fsync` 原子换库、14 条历史附件校验）；**禁用/移除 HTTP `X-Backup-Key` 头** | `DEF-B2-01`, `DEF-B2-03`, `DEF-B2-07` | `database.py`, `import_tx_service.py`, `system_backup_service.py`, `routers/backup.py` |
| **WM1-06** | 提交后强制调用 `IntegrityService.check_strict()`，任一异常分类自动触发 `ROLLING_BACK` | `R21B-008` | `import_tx_service.py`, `integrity_service.py` (调用) |
| **WM1-07** | 重构 `BackupService.import_zip` / `restore_local_backup`（区分普通 worklog 备份 `L0` 与完整系统备份 `L0-M -> L3`）、`routers/backup.py`（`mode`/`confirm_replace`）与 `frontend/js/pages/settings.js` | `TD-004`, `R21B-002`, `R21B-003` | `backup_service.py`, `routers/backup.py`, `frontend/js/pages/settings.js` |
| **WM1-08** | `main.py` `lifespan` 启动挂载路由器前先执行 `ImportTxService.recover_on_startup()`；新增 `POST /api/v1/system/recovery/unlock`（复验 `check_strict()` 通过方准解锁） | `R21B-NEW-3` | `main.py`, `routers/system.py`, `import_tx_service.py` |
| **WM1-09** | 编写 `tests/test_zip_import_tx_and_recovery.py` 等专项测试，覆盖 `KEY`、`SEC-ZIP`、`MODE`、`LOCK`、`FAULT-01~21`、系统备份 vs 插件升级并发及 SQLite 连接安全关闭 6 类场景 | 全部 `WM1` 风险与 `DEF-B2-01/03/04/05/06/07` | `tests/test_zip_import_tx_and_recovery.py`, `tests/test_batch2a_foundation.py` (补充或独立文件) |

---

## 3. 文件和函数级修改清单（限模块一范围）

| 文件路径 | 操作类型 | 计划修改函数 / 类 | 核心变更点 |
|---|---|---|---|
| [database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py) | **修改** | `Database.__init__`, `connect()`, `read_conn()`, `transaction()`, `init_schema()`, 新增 `_ManagedConnectionProxy`, `_ManagedCursorProxy`, `begin_maintenance_barrier()`, `drain_and_wait_owners()`, `end_maintenance_barrier()`, `connection_stats()` | 追踪全入口连接/游标/所有者/活跃事务；对连接和游标全部 query/cursor 入口施加维护屏障；超时发 `interrupt()` 后等待连接所有者自关；校验三项归零；禁跨线程强关 |
| [maintenance_gate.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/maintenance_gate.py) | **修改** | `WorkspaceMaintenanceGate.writer_guard()`, `maintenance_guard()`, 新增 `MaintenanceLease`, `current_maintenance_lease()` | 升级为方案 B：`.maintenance.intent` (`LOCK_SH`/`LOCK_EX`) + `.maintenance.lock` (`LOCK_SH`/`LOCK_EX`) 跨进程互斥；`maintenance_guard` 产出不可伪造 `MaintenanceLease`（绑定活跃核内 `EX` fd）；非阻塞 `409 E-4007` / `503 E-5003` |
| [file_utils.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/file_utils.py) | **修改** | 新增 `fsync_dir(dir_path)`；增强 `atomic_write_bytes()` / 新增 `atomic_replace_and_fsync_dir()` | 为 `state.json` 更新与 DB 文件原子替换补齐父目录 `dir_fd` `os.fsync` |
| `backend/app/services/import_tx_service.py` | **新增** | `ImportTxService`（`run_zip_import`, `run_local_restore`, `recover_on_startup`, `unlock_recovery`, `_prepare_tx`, `_create_pre_snapshot`, `_apply_files_tx`, `_commit_db_and_validate`, `_rollback_tx`） | 11 状态意图/亚步持久化（含双 `fsync`）、前置 `.dwrbackup` 验真、merge/replace 语义、DB 8 步安全还原、`check_strict()`、14 条附件基线对比、`RECOVERY_REQUIRED.lock` 冻结 |
| [system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py) | **修改** | `create_system_backup()`, `_create_sqlite_snapshot()`, `restore_system_backup()` | `create_system_backup()` 接受可选 `maintenance_lease`：未传时自行进入 `L0-M`，传入时校验 `MaintenanceLease` 有效，始终由内部 `_exclusive_backup_lock()` **唯一获取 `L3`**；`_create_sqlite_snapshot()` 纳入维护协调/或注册只读快照句柄；收敛 `allow_overwrite_production=True` 仅允许内部受信凭据/方法调用 |
| [backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py) | **修改** | `export_zip()`, `import_zip()`, `restore_local_backup()`, `create_system_backup()`, `verify_system_backup()`, `cleanup_trash()` (仅补入口锁一致性) | `import_zip` / `restore_local_backup` 委托 `ImportTxService`（按统一 `L0-M -> L1 -> L2 -> L3 -> L4`）；`export_zip` 明确进入 `L0 (writer_guard)` 与普通 `run_scheduled_backup()` 保持 `L0` |
| [routers/backup.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/routers/backup.py) | **修改** | `import_backup()`, `restore_archive()`, `create_system_archive()`, `verify_system_archive()` | `import_backup` 改用 `read_upload_bounded()` 并透传 `mode`、`confirm_replace`；**删除/禁用 `X-Backup-Key` HTTP 请求头接收主密钥**（统一走 `settings.backup_key_file_path`） |
| [routers/system.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/routers/system.py) | **修改** | 新增 `recovery_status()`, `unlock_recovery()` | 提供恢复冻结状态只读查询与复验 `check_strict()` 后的 `POST /api/v1/system/recovery/unlock` |
| [main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py) | **修改** | `create_app()` -> `lifespan()` | 启动校验 `WEB_CONCURRENCY` / `UVICORN_WORKERS <= 1`（多 worker fail-closed）；挂载业务路由前调用 `ImportTxService(db, settings).recover_on_startup()`；确保 `Integrity`/恢复阻塞时维持 `RECOVERY_REQUIRED.lock` |
| [config.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/config.py) | **核查/微调** | `assert_safe_workspace_target()` | 确认 `import_zip` 在生产工作区（`require_same_workspace=True`）启用时须经 `ImportTxService`；避免外部误传 `allow_production_overwrite=True` 绕过门禁 |
| [settings.js](file:///Users/guocq317/Downloads/DailyWorkRecords/frontend/js/pages/settings.js) | **修改** | `#set-zip-import` 与 `[data-restore-archive]` 处理函数（`L1453-1595` 附近） | 新增 `merge`/`replace` 模式选择、高危 `replace` 双重确认提示、恢复锁定 `503` 错误及成功校验展示（仅真实反映后端返回值） |
| `tests/test_zip_import_tx_and_recovery.py` | **新增** | `WM1-09` 全套测试函数（见第 8 节） | 覆盖 ZIP 安全、密钥、并发门控、连接关闭生命周期、`FAULT-01~21` 等 |

> **跨模块边界严守**：本次不实现 [attachment_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/attachment_service.py) 9 状态删附件（归模块四 `WM4-04`）、不改造 [plugins/manager.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py) 插件 ZIP 事务（归模块二 `WM2`）、不实施 `app/cli/migrate.py` DDL 迁移（归模块三 `WM3`）。但在 `WM1` 中必须检查并预留兼容接口，且在模块一测试中用模拟并发验证与插件/备份的 `L0`/`L0-M` 互斥契约。

---

## 4. 关键调用链与锁依赖分析

### 4.1 `import_zip` / `restore_local_backup` 目标闭环调用链

```mermaid
sequenceDiagram
    participant C as "Frontend / API (/backup/import)"
    participant W as "HTTP Middleware (main.py:171)"
    participant R as "routers/backup.py"
    participant S as "ImportTxService"
    participant G as "WorkspaceMaintenanceGate (L0-M)"
    participant B as "SystemBackupService (L3)"
    participant D as "Database (Barrier + Registry + L4)"

    C->>R: POST /backup/import (mode, confirm_replace)
    R->>R: read_upload_bounded() 流式限流读取
    R->>S: run_zip_import(data, mode, confirm_replace)
    S->>G: L0-M maintenance_guard() -> .maintenance.intent EX -> 排空所有跨进程 L0 LOCK_SH -> .maintenance.lock EX (yield MaintenanceLease)
    S->>S: L1 (.import_tx.lock) -> L2 (logs/sync.lock 跨容器非阻塞, 占则409退回)
    S->>B: create_system_backup(maintenance_lease=lease) [内部唯一取 L3, 校验 Secret Key, 仅打包后释放 L3]
    B-->>S: SNAPSHOT_VERIFIED (.dwrbackup)
    S->>S: safe_archive.validate_and_extract_zip(ZipPolicy.for_worklog()) -> staging/
    S->>S: 原子替换 worklog 文件 + undo/ 备份 (双 fsync 写 state.json)
    S->>D: L4 rebuild_index() 提交 SQLite + FTS5
    S->>S: IntegrityService.check_strict()
    alt 校验通过
        S->>S: COMMITTED -> 清理 staging/undo -> 退出 L2 -> L1 -> L0-M
    else 任一校验失败或崩溃恢复
        S->>D: begin_maintenance_barrier() -> 等待所有注册连接/游标/事务归零(owner self-close)
        S->>B: 提取已验 .dwrbackup DB -> 清 WAL/SHM -> 双 fsync os.replace -> 重建连接校验(含14条附件)
        alt 回滚完全通过
            S->>S: ROLLED_BACK -> 解除 barrier -> 退 L2 -> L1 -> L0-M
        else 连接排空超时 / close失败 / 校验失败
            S->>S: 写入 RECOVERY_REQUIRED.lock (503 E-5003) 中止换库 -> 退锁等待人工处理
        end
    end
```

### 4.2 当前真实源码存在的关键链路缺口与计划差异记录

1. **HTTP 写中间件与维护操作冲突隐患（必处理！）**：
   - 核验 [main.py:169-172](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py#L169-L172)：所有 `POST /api/*`（包括 `/api/v1/backup/import`、`/api/v1/backup/archives/{filename}/restore`、`/api/v1/backup/system-archives`）都会在 HTTP 中间件层先进入 `db.maintenance_gate.writer_guard(...)`（`L0`）！
   - **冲突实证**：[maintenance_gate.py:131-137](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/maintenance_gate.py#L131-L137) 明确规定：`if self._writer_depth() > 0 and self._maintenance_depth() == 0: raise AppError("E-4007", "不能在普通写操作上下文内部切换为维护门控", status_code=409)`！
   - **重要影响**：因此模块一实施时，[main.py:168](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py#L168) 的 `exempt_write`（或维护路由识别列表）**必须同步把进入 `maintenance_guard()` 的高危维护路由（`/api/v1/backup/import`、`/api/v1/backup/archives/*/restore`、`/api/v1/backup/system-archives`、`POST /api/v1/system/recovery/unlock` 等）从 HTTP 中间件自动加 `writer_guard` 中豁免**，改为由服务入口直接申请 `maintenance_guard()`；否则请求进路由器后调用 `maintenance_guard()` 会百分之百被中间件 `writer_depth == 1` 拦截报 `409`！（该细节未在总体计划写出，已在准备报告显式标出）。
2. **`assert_safe_workspace_target` 生产覆盖细节（[config.py:324-325](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/config.py#L324-L325)）**：
   - 现状 `import_zip` 设为 `require_same_workspace=True`、`allow_production_overwrite=False`，在非测试环境会因 L324 `if require_same_workspace and not in_test and dst in (cfg_root, cfg_data): continue` 放行；而 `SystemBackupService.restore_system_backup()` 设为 `require_same_workspace=False`，回滚覆盖生产路径必须传 `allow_overwrite_production=True` —— 模块一必须使用服务内部私有凭证（而非布尔开关）限制仅 `ImportTxService` 经过验证的回滚路径能调用生产覆写。
3. **`BackupService.cleanup_trash()` 锁跨越不均（[backup_service.py:556-567](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py#L556-L567)）**：
   - 第 557 行 `with self.db.maintenance_gate.writer_guard(...)` 仅包住第 558 行时间计算即退出，第 567 行进入 `db.transaction()` 重新获取 `writer_guard`（顺带覆盖第 584/586 行删文件）。功能上 `db.transaction()` 仍持有 `writer_guard`，但代码结构易误读，需注意边界。
4. **`BackupService.export_zip()` 直调缺 `L0`**：
   - 通过 `POST /api/v1/backup/export` 时 HTTP 中间件持有 `writer_guard`；但内部代码若直接调用 `export_zip()`（非经 `create_local_backup`）则未加 `writer_guard`，应在模块一为 `export_zip()` 补齐自身重入安全 `writer_guard`。
5. **`rebuild_index()` 绝对不能替代数据库恢复（实证证据）**：
   - 核验 [backup_service.py:145-167, 493-518](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py#L493-L518)：`rebuild_index()` 仅清空并重建 Markdown 可衍生表（丢弃 `api_tokens`、`notification_logs`、`share_links` 绑定逻辑及原 `attachments.original_name` / `created_at` —— Step 12 直接写入 `af.name` 与 `ts_now`！）。因此一旦在 DB 写入阶段失败，**必须通过前置 `.dwrbackup` 恢复原 `worklog.db` 字节副本**，绝不允许以 `rebuild_index()` 冒充数据库回滚。

---

## 5. SQLite 连接注册表完整入口清单

经全仓扫描 `backend/`、`plugins/`、`scripts/` 全部 `.py` 文件的 `sqlite3.connect`、`read_conn()`、`connect()`、`transaction()` 调用点，整理实际入口清单如下：

| 类别 | 创建入口（文件 / 函数 / 行号） | 连接所有者 | 当前生命周期与游标管理 | 是否纳入注册表 | 维护屏障覆盖情况 | 当前退出机制 |
|---|---|---|---|---|---|---|
| **核心封装：事务写** | `database.py` `Database.transaction()` (`L445-457`) | 持有锁的工作线程 | `L0 -> RLock -> connect() -> BEGIN IMMEDIATE -> yield -> commit/rollback -> close()`；调用方内部执行 `conn.execute(...)` 隐式建游标 | **否**（待建） | `writer_guard` 拦入口，**但已打开连接上的新查询与未追踪游标无屏障** | Owner 在 `finally` 调 `conn.close()` |
| **核心封装：只读查询** | `database.py` `Database.read_conn()` (`L437-442`) | HTTP 线程 / 调度线程 / 插件线程 / CLI | `connect() -> yield -> close()`；完全不进入 `writer_guard()` | **否**（待建） | **无维护屏障**（`GET` 请求不经过 HTTP `writer_guard` 中间件，可在恢复换库期间任意读与持续执行查询） | Owner 在 `finally` 调 `conn.close()` |
| **核心底层：DDL 启动初始化** | `database.py` `Database.init_schema()` (`L397-434`) | 启动主线程 / `rebuild_index` 线程 | `with write_lock: conn = self.connect() -> executescript -> commit -> close()` | **否**（待建） | 无独立屏障检测（除 `rebuild_index` 外不进 `writer_guard`） | `finally` 调 `conn.close()` |
| **原生裸调用（生产源库）** | `system_backup_service.py` `_create_sqlite_snapshot()` (`L341`) | 备份工作线程 | 直接 `sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)` 执行 `.backup()` | **否（绕过 `Database`！）** | **完全绕过 `Database` 屏障与连接注册表** | `finally` 调 `src_conn.close()` |
| **原生裸调用（暂存隔离库）** | `system_backup_service.py` (`L342, L351, L834, L908`) | 备份/校验线程 | 打开临时 `staging_db` / `inspect.db` / `stage_db`（**非 `settings.db_path`**） | 不操作 `db_path` | 仅作用于独立临时文件路径（需防止误指 `db_path`） | `finally` 调 `close()` |
| **认证鉴权模块** | `auth.py`: `ensure_auth_initialized` (`L29`), `get_token_version` (`L52`), `authenticate_user` (`L75`), `invalidate_tokens` (`L91`), 另 `L104, 121, 204, 218` | 请求线程 / 启动线程 | 通过 `db.read_conn()` 与 `db.transaction()` | 通过 `Database` 间接纳入 | 其中的 `read_conn()`（`L52, 75, 104, 204`）在当前无屏障 | 上下文退出关闭 |
| **HTTP 路由与 18 个业务服务** | `routers/{ingest,knowledge,system,tokens}` 与 `services/{attachment,backup,dashboard,integrity,knowledge,llm,notification,problem,project,rag,record,report,search,share,sync,system_init,task,trash,vector_search}` 及 `repositories/wikilink_repo` | FastAPI 请求线程池 (`anyio.to_thread`) | 全部通过 `db.read_conn()` 与 `db.transaction()` | 通过 `Database` 间接纳入 | `POST/PUT/PATCH/DELETE` 经 HTTP 中间件 `writer_guard`（见前文维护路由冲突）；**全部 `GET` 只读路由完全裸露于 `read_conn()`** | 上下文退出关闭 |
| **后台调度器 `_scheduler_loop`** | `main.py` (`L81-141`): `NotificationService.run_pending_schedules`、`BackupService.run_scheduled_backup`、`PluginManager.run_scheduled_tasks` | `asyncio.to_thread` 后台工作线程 | 外层持 `writer_guard()`，内部多次进出 `read_conn()` 与 `transaction()` | 通过 `Database` 间接纳入 | 受 `writer_guard` 互斥，但内部一旦进入 `read_conn()` 无连接级跟踪 | 上下文退出关闭 |
| **插件 SDK 代理与 13 个插件** | `plugins/manager.py`: `_PluginDatabaseProxy.read_conn/transaction` (`L255-274`)、`PluginManager` (`L451..1644`)；13 个插件 `plugins/*/backend/entry.py` | 插件路由线程 / 插件定时任务线程 | 插件调用 `ctx.db.read_conn()`，经过 `_ReadOnlyConnectionProxy` / `_SafeWriteConnectionProxy` 转发至底层 `conn` | 通过 `Database` 间接纳入（**但 Proxy `__getattr__` 暴露原生能力！**） | **`_ReadOnlyConnectionProxy.__getattr__` (`L196`) 与 `_SafeWriteConnectionProxy.__getattr__` (`L226`) 直接透传原生 `conn.cursor()` 等属性，可绕过方法包装** | 上下文退出关闭 |
| **独立 CLI（计划模块三）** | `backend/app/cli/migrate.py`（未建，模块三落地） | 独立 CLI 进程 | 启动后创建 `Database(settings.db_path)` | 需统一由 `Database` 管理并走跨进程 `L0-M` | 同一 `Database` 屏障机制 + 跨进程 `L0-M` 保护 | CLI 进程退出释放 |

> **关键核查结论**：除 [system_backup_service.py:341](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py#L341) 存在一处直接 `sqlite3.connect(src_path)` 绕过 `Database` 外，全仓所有业务路由、服务、认证与 38 个插件体系均通过 `Database.read_conn()` / `Database.transaction()` 访问 `worklog.db`。然而 `Database.connect()` 当前直接暴露原生 `sqlite3.Connection`，形成了硬门禁 A 所指出的严重绕过路径。

---

## 6. 需要解决的绕过路径与并发风险（含硬门禁 A 与硬门禁 B）

### 6.1 硬门禁 A：SQLite 维护屏障不可绕过缺口清单

对照硬门禁 A 的 6 项要求，**当前架构尚缺以下具体实现**：

1. **原生 `sqlite3.Connection` 与 `Cursor` 绕过路径（最大缺口）**：
   - 当前 [database.py:391](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py#L391) 返回原始 `sqlite3.Connection`；即便在 `read_conn()` 入口拦截，**已打开的连接仍可通过 `conn.execute()`、`conn.executemany()`、`conn.executescript()` 或获取原生 `cur = conn.cursor()` 后调 `cur.execute()` 执行全新 SQL 查询**，完全绕过屏障。
   - 必须实施 **`_ManagedConnectionProxy` + `_ManagedCursorProxy`** 替换原生返回：
     - 拦截 `execute` / `executemany` / `executescript` / `cursor` / `commit` / `rollback` / `close` 等全部入口；
     - 在每个 Proxy 执行方法入口获取轻量原子状态锁检查 `_db_maintenance_barrier` 并递减/递增在途查询与 `open_cursors` 计数（**确保“检查连接数/屏障”与“新查询启动”同处于同一短锁原子临界区内，彻底消灭 TOCTOU 竞态**）；
     - 同时封堵 [plugins/manager.py:196, 226](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py#L196) `__getattr__` 对底层原始 `_conn` / `cursor` 的直接透传风险（当底层已是 `_ManagedConnectionProxy` 时自然受控，且额外限制插件不得通过内部私有属性取原始 C 连接）。
2. **`SystemBackupService._create_sqlite_snapshot()` 直连绕过**：
   - [system_backup_service.py:341](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py#L341) 绕过 `Database` 直接打开 `src_path`；需改为经 `self.db.managed_readonly_backup_snapshot(...)`（纳入注册表与屏障管理）或保证仅在 `L0-M` 维护锁保护下通过受管快照连接打开并显式注销归零。
3. **`Database.read_conn()` 未受门控与连接注册表约束**：
   - `read_conn()` 必须接受维护屏障检查并在打开后即时登记 `{conn_id, owner_ident, opened_at, active_tx, open_cursors}`；若在维护屏障期间调用直接拒绝。
4. **跨线程强关与未排空风险**：
   - 禁止维护线程对属于其他线程的 `sqlite3.Connection` 调 `close()`；维护超时后只能发 `conn.interrupt()` 通知，等待连接所有者捕获中断、退出并由所有者 `close()`；**若超时后 `active_connections`、`active_transactions` 或 `open_cursors` 任一 `> 0`，必须中止数据库替换并保留 `RECOVERY_REQUIRED.lock`**。

### 6.2 跨进程维护门控（`L0` / `L0-M`）绕过风险与补充检查

1. **当前绕过路径**：[maintenance_gate.py:71-112](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/maintenance_gate.py#L71-L112) 不持 `.maintenance.lock` 共享锁；外部独立进程或误配多 worker Uvicorn 的普通写入会直接穿透 `_maintenance_active`。必须通过 `.maintenance.intent` + `.maintenance.lock` (`LOCK_SH|LOCK_NB` vs `LOCK_EX|LOCK_NB`) + `main.py` 单 worker 启动检验闭环。
2. **HTTP 中间件自反锁（必须在 `WM1` 解决）**：如第 4.2 节所述，维护/导入/系统备份/解锁路由器必须列入 `exempt_write` 免除自动 `writer_guard`，改由内部明确走 `maintenance_guard()`。
3. **跨进程 `MaintenanceLease` 与 `L3` 唯一所有权**：`SystemBackupService.create_system_backup()` 目前无条件获取 `L3`，调用方绝不可外部先拿 `L3`；且未传 `MaintenanceLease` 时（如直接通过 `POST /api/v1/backup/system-archives`）`create_system_backup()` 必须先进入 `L0-M` 阻断插件升级并排空在途插件/写者后再拿 `L3`。

### 6.3 硬门禁 B：普通业务写入并发安全分析与模块四兼容建议

- **真实并发现状排查**（以 [record_service.py:165-178, 250-280](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/record_service.py#L250-L280) 和 [attachment_service.py:77-88](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/attachment_service.py#L77-L88) 为例）：
  1. `L0 (writer_guard()` 的跨进程 `LOCK_SH)` **仅保证“普通写入 vs 系统级维护（`L0-M`）”互斥**，允许多个普通业务请求并行进入。
  2. `RecordService.update_record()` 先读 DB & MD，再调 `md.write_entity()`，最后另开 `db.transaction()`（`L4`）。两段之间没有“记录级业务锁（`L-REC`）”，并发修改同一 `record_id` 或并发 `update_record()` + `delete_attachment()` 存在 **Markdown 覆盖丢失与 MD/DB 撕裂竞态**。
- **对模块一的约束结论**：
  - 模块一的 `L0` 共享 `LOCK_SH` 设计**完全支持且不会妨碍模块四增加细粒度业务锁**——前提是保持现有 `_writer_depth()`（`ContextVar` + `TLS`）重入计数规则，以及禁止在业务锁（未来模块四可在 `L0` 内增设进程/跨进程级 `L-REC` / `L-ATT` 锁，顺序 **`L0 -> [L-REC / L-ATT] -> L4`**）内部反向申请 `L0-M` 或 `L2`。模块四届时只需在 `update_record` 与 9 状态意图先行 `delete_attachment` 内在 `L0` 之后、`md.write_entity` 与 `db.transaction` 之前包入细粒度业务互斥锁即可平滑闭环。

---

## 7. 模块一内部实施顺序（严格按代码依赖）

经实际调用链核查，模块一内部应严格按以下 **6 步依赖顺序** 推进代码编写与单元测试验证（不得倒置）：

1. **Step 1：连接注册表、Proxy 包装与数据库维护屏障（`database.py` + `file_utils.py`）**
   - 先落盘 `fsync_dir` 原语与 `Database` 连接/游标注册表（`_ManagedConnectionProxy` / `_ManagedCursorProxy`）、`_db_maintenance_barrier` 及三项归零判断逻辑（`active_connections`, `active_transactions`, `open_cursors`）；并将 `SystemBackupService._create_sqlite_snapshot()` 纳入安全快照路径。
   - **理由**：后续 `ImportTxService` 崩溃恢复与连接安全排空测试完全依赖 `Database` 原生绕过路径封堵。
2. **Step 2：跨进程维护门控升级与 `MaintenanceLease`（`maintenance_gate.py` + `main.py`）**
   - 落地 `.maintenance.intent` + `.maintenance.lock` 方案 B 跨进程协议、`MaintenanceLease` 窗口凭证、单 worker 启动检验，并更新 `main.py` 中间件豁免列表（防止维护接口触发自反 `writer_depth` 冲突）。
   - **理由**：`SystemBackupService`、`ImportTxService`、以及后台/HTTP/插件全部入站控制依赖真正跨进程的 `L0`/`L0-M`。
3. **Step 3：完整系统备份锁协调与密钥接口收敛（`system_backup_service.py` + `backup_service.py` + `routers/backup.py`）**
   - 更新 `create_system_backup(maintenance_lease=...)` 接入 `L0-M`（独占 `L3`）、明确 `export_zip` 守卫 `L0`、收敛 `restore_system_backup` 生产覆盖内部受信任机制、**移除 `routers/backup.py` `X-Backup-Key` 请求头传递主密钥**。
   - **理由**：前置系统备份快照与安全密钥是 `ImportTxService` 开启破坏性工作区操作之前的不可跳过硬前置。
4. **Step 4：`ImportTxService` 全状态机、staging、merge/replace 与 8 步 DB 恢复（`import_tx_service.py` + `backup_service.py` + `config.py`）**
   - 结合 `safe_archive`、`IntegrityService.check_strict()`、`SystemBackupService`、双 `fsync` `state.json` 及步骤 1~3 实现完整导入事务与 DB 恢复（包含 14 条历史附件校验）。
5. **Step 5：启动自动恢复、解锁端点与前端契约对齐（`main.py` + `routers/system.py` + `routers/backup.py` + `settings.js`）**
   - 在 `lifespan` 路由挂载前运行 `ImportTxService.recover_on_startup()`，增加 `POST /api/v1/system/recovery/unlock` 与只读状态端点，重构 `settings.js` 上传与模式确认 UI。
6. **Step 6：全量专项单元测试、连接生命周期测试与故障注入回归（`tests/test_zip_import_tx_and_recovery.py`）**
   - 先验全部新增负面与崩溃用例，最后运行全量离线回归测试套件（`pytest -m "not system and not e2e"`）。

---

## 8. 模块一测试与故障注入准备矩阵

> 约定：所有测试仅使用隔离 `tmp_path` 与独立 `Settings` / `Database`；多进程 `SIGKILL` 测试通过独立子进程脚本执行，绝不触碰宿主机 `./worklog/` 与 `./data/worklog.db`。

| 用例编号 / 建议函数名（建议文件：`tests/test_zip_import_tx_and_recovery.py`） | 关联风险 | 测试目的 | 测试数据要求 | 预期结果 | 多进程 / `SIGKILL` | 隔离环境说明 |
|---|---|---|---|---|---|---|
| `test_zip_import_security_and_limits` | `R21B-003` | 验证路径穿越、symlink、Windows 路径、Unicode/大小写重名、目录文件碰撞、ZIP 炸弹（真实流式字节/压缩比）、空/加密 ZIP、上传超限 | 构造内存恶意 ZIP 字节流与超大流 | 全部在写 `staging/` 或进 `worklog` 前被 `safe_archive` 拦截并净清理 `staging/` | 否 | `tmp_path` 隔离目录 |
| `test_import_fails_closed_without_valid_key_or_snapshot` | `R21B-002`, `DEF-B2-03`, `R21B-NEW-2` | 缺密钥文件、宽权限 `0o644`、密钥报错、HTTP 尝试传 `X-Backup-Key` 被忽略/拒绝、磁盘空间不足阻断 | 无/坏权限 key 文件、HTTP 请求头伪造 `X-Backup-Key` | 一律 fail-closed（`400 E-4006` 等），生产与测试工作区零改动 | 否 | `tmp_path` 隔离目录 |
| `test_import_modes_merge_and_confirmed_replace` | `R21B-008`, `R21B-NEW-1` | 验证默认 `mode="merge"`（保留包外文件）、拒绝未确认 `mode="replace"`、确认 `replace` 移入 `undo/removed/`、同 `id` 跨路径拦截 | 含新增/更新/缺省文件的合规工作区 ZIP | `merge` 保留包外文件；`replace` 需显式确认且可由 `undo/removed/` 完整回滚 | 否 | `tmp_path` 隔离目录 |
| `test_cross_process_writer_vs_maintenance_and_multiworker_guard` | `DEF-B2-02`, `DEF-B2-05` | 验证跨进程 `writer_guard()`（`.maintenance.intent` + `LOCK_SH`）与 `maintenance_guard()`（`LOCK_EX`）互斥；验证 `WEB_CONCURRENCY=2` 启动拒启 | `subprocess` 子进程持 `writer_guard` / `maintenance_guard` 互测、`WEB_CONCURRENCY=2` 环境变量 | 维护态另一进程写立返 `409 E-4007`；写者 `SIGKILL` 后父进程立刻获 `LOCK_EX`；多 worker 启动阻断 | **是（多进程 + `SIGKILL`）** | `tmp_path` 隔离目录 |
| `test_system_backup_vs_plugin_upgrade_and_local_backup_locks` | `DEF-B2-06` | 完整系统备份（API/模拟定时含 `plugins_data`/`app_config`）与插件 `install_zip` 互斥；普通 `export_zip` / `run_scheduled_backup` 仅持 `L0` | 构造带 `plugins_data` 与 `app_config` 的独立工作区及测试插件包 | 系统备份期间插件升级快失败 `409`；在途 `create_system_backup` 等待/阻塞插件，且外部禁重取 `L3` | **是（并发线程/多进程）** | `tmp_path` 隔离目录 |
| `test_db_barrier_blocks_raw_conn_and_cursor_and_drains_long_read` | `DEF-B2-07` (硬门禁 A) | 验证屏障后 `read_conn()`、`connect()`、**已打开连接新 `execute()` 及已创建 `cursor.execute()`** 均被阻断；验证长读事务自然退出排空；验证连接与游标归零 | 线程内开启慢查询 / 长 `read_conn` + 未关闭游标 | 新查全被 `DatabaseMaintenanceBarrierError` 拦截；所有者退出后计数归零方允许替换 DB | 多线程并发 | `tmp_path` 隔离库 |
| `test_db_interrupt_waits_owner_exit_and_timeout_aborts_with_lock` | `DEF-B2-07` (硬门禁 A) | (1) 阻塞 SQL 收 `conn.interrupt()` 后所有者捕获退出并安全自关；(2) 后台连接/游标死活不释放导致超时；(3) 模拟 `conn.close()` 抛异常 | 构造阻塞自定义 SQLite 函数/睡眠查询、后台僵死连接与 mock 失败 `close()` | 场景 1 安全退出替换；场景 2/3 **中止恢复、绝不强关或替换库文件、保留 `RECOVERY_REQUIRED.lock` (`503 E-5003`)** | 多线程并发 | `tmp_path` 隔离库 |
| `test_fault_injection_files_committed_db_crash_and_double_faults` | `DEF-B2-01`, `DEF-B2-04`, `DEF-B2-07` | 覆盖 `FAULT-01~21`：文件已换但 DB 未提交、DB 已 `rebuild_index` 提交但 `COMMITTED` 未落盘、`check_strict` 失败回滚、`files_restored` 后/`db os.replace` 前后/目录 `fsync` 窗口 `SIGKILL`、重复重启幂等、**历史附件异常样本字段零漂移** | 含定制历史 `original_name`/`created_at` 附件行样本 + 崩溃桩与 `SIGKILL` 子进程 | 全状态下重启自愈；已提交 DB 必还原 `.dwrbackup` 原始库与历史字段（绝不用 `rebuild_index` 替代），清理 `-wal/-shm` | **是（多进程 + `SIGKILL`）** | `tmp_path` 隔离目录 |
| `test_recovery_lock_freeze_and_strict_unlock` | `R21B-NEW-3` | 二次恢复失败触发 `RECOVERY_REQUIRED.lock` 后所有 API 写操作返回 `503 E-5003`；未修复前拒绝解锁；人工修正复验全绿后 `POST /system/recovery/unlock` 成功 | 手工制造损坏状态触发双故障 + `/recovery/unlock` 测试 | 冻结期间读写拦截正确；仅当 `check_strict()` 全一致方允许解锁 | 否 | `tmp_path` 隔离目录 |

---

## 9. 生产环境保护措施

实施阶段（后续另获授权后）与当前均须严格遵守：

1. **只读基线保护**：所有离线开发与 `pytest` 均运行在临时 `tmp_path`，依托 Batch 1 路径防线严禁接触 `<repo>/worklog`（28 文件）、`<repo>/data/worklog.db`、`./data/backups/system/`（既有 2 份 `.dwrbackup`）、`./data/plugins/`（35 个 `live-hot-*` 目录）、`backend/data/worklog.db` 与 WebDAV `.sync/archive/`（657 文件）。
2. **历史 14 条附件异常绝对冻结**：模块一 `ImportTxService` 回滚校验及单元测试仅记录只读指纹对比前后零差异，**严禁推理、重写或补全历史 `original_name` 与 `created_at`**。
3. **密钥不可触碰与不降级**：密钥仅保留于 `~/.config/dailyworkrecords/system-backup.key` 及容器 `/run/secrets/system_backup_key` 只读挂载，实施测试中禁止使用真实生产密钥文件路径或覆盖密钥文件。
4. **分步验证原则**：禁止为了过测而绕过或减弱 `check_strict()`、`assert_safe_workspace_target()` 或 DB 三项归零硬件门禁。

---

## 10. 实施前置条件和未决问题

### 10.1 实施前置条件

1. **获得用户对本实施准备报告的确认及“模块一代码实施”正式授权**。
2. 明确处理本文第 4.2 节实证发现的 **HTTP 中间件维护路由豁免**（[main.py:168](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py#L168)）：将高危维护 API 路由从自动 `writer_guard` 豁免，由各维护入口亲自进入 `maintenance_guard()`。
3. 核定生产环境部署前后无外部宿主机脚本（如旁路 sqlite CLI）持续打开生产 `worklog.db` 导致单进程维护等待超期。

### 10.2 未决问题（待模块一编码阶段内决定与验证）

1. **`SystemBackupService._create_sqlite_snapshot()` 是否迁移至 `Database` 方法**：需决定是在 `Database` 新增 `open_managed_backup_source()` 注册并受屏障管控，还是保留只读 URI 打开但必须在 `L0-M` 跨进程排空后由受管方法包裹注册跟踪（推荐后者纳入 `Database` 统一连接清单以彻底消除绕过）。
2. **连接超时诊断输出规范**：当发生 `DEF-B2-07` 排空超时（保留 `RECOVERY_REQUIRED.lock`）时，需向管理员日志/API 返回精确未释放连接的 `owner_thread`、`opened_at` 与 `open_cursors` 数量以便定位排障，且不泄露敏感数据。
3. **跨进程多 Uvicorn Worker 测试方式**：测试环境中除直接多进程 Python `subprocess` 外，后续部署还需确认生产启动脚本与容器环境变量无残留 `WEB_CONCURRENCY > 1`。

---

## 11. 模块一验收证据清单（实施完成后交付基准）

仅当后续实施满足并提交下列真实执行证据后，模块一方可申请验收：

1. 全量修改与新增文件 diff 审阅，确认未越界触及模块二～五或未授权文件。
2. [PHASE2_1_B_MODULE1_IMPLEMENTATION_PREPARATION.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_MODULE1_IMPLEMENTATION_PREPARATION.md) 第 8 节所列全部新增单元测试及多进程 `SIGKILL` 崩溃恢复用例 100% 通过记录。
3. 原有离线全量回归测试套件（`247`+ 项）完整执行并通过，无跳测或降级断言。
4. 硬门禁 A 专项证明代码走查与实测证据（连接与游标代理、`check_and_run` 原子屏障、所有者自关、三项归零判断、超时保 `RECOVERY_REQUIRED.lock` 阻断换库）。
5. 硬门禁 B 兼容设计确认（`L0` 重入 depth 与后续 `L0 -> [L-REC/L-ATT] -> L4` 扩展可行性验证）。
6. 宿主机生产 `worklog/`（28 文件）、`data/worklog.db`（SHA-256、14 条历史附件样本）及现有 `.dwrbackup` 零变化一致性核验输出。

---

## 12. 最终授权声明

> **本报告属于只读实施准备产物，严格受限于“模块一实施准备”授权范围。在获得用户明确批准启动模块一代码实施前，严禁开始任何业务源码、测试代码、配置文件或生产环境的修改操作。**
