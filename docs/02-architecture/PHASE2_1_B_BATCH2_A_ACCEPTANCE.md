# Phase 2.1-B Batch 2-A Acceptance：基础安全能力实施与验收报告

**完成日期**: 2026-12-13  
**授权范围**: 仅实施 Phase 2.1-B Batch 2-A（备份密钥只读挂载与格式校验、统一 ZIP 安全模块 `safe_archive.py`、`IntegrityService.check_strict()`、`WorkspaceMaintenanceGate` 及其全链路并发写协调、单元测试与集成测试）。  
**严格边界**: 未实施 `import_zip` / `restore_local_backup` 导入事务（Batch 2-B）、未改动插件安装/升级逻辑（Batch 2-C）、未改 SQLite Schema、未重建/重启容器、未触碰生产数据或 WebDAV。

---

## 1. 修改与新增文件清单及具体函数

| 文件 | 变更类型 | 核心函数 / 类 / 改动摘要 |
|---|---|---|
| [safe_archive.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/safe_archive.py) | **新增** | `ZipPolicy`（`for_worklog` / `for_plugin`）、`ValidatedZipEntry`、`ValidatedArchiveResult`、`read_upload_bounded()`、`_validate_member_path()`、`_check_external_attr()`、`_assert_no_symlink_ancestors()`、`validate_and_extract_zip()` |
| [maintenance_gate.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/utils/maintenance_gate.py) | **新增** | `WorkspaceMaintenanceGate`（`writer_guard` 非阻塞进入与 `ContextVar` + `TLS` 跨线程重入、`maintenance_guard` 关闸排空在途写操作 + 内核 `fcntl.flock`、`is_recovery_locked`、`status`）、`get_maintenance_gate()` |
| [config.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/config.py) | **修改** | 新增 `worklog_backup_key_file` (`WORKLOG_BACKUP_KEY_FILE`，默认 `/run/secrets/system_backup_key`)、`_validate_backup_key_file_setting()`、`backup_key_file_path` 属性，并禁止密钥文件存放于 `worklog` 或 `data` 目录内 |
| [system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py) | **修改** | 新增 `validate_backup_key_text()`、`_read_backup_key_file()`、升级 `_resolve_backup_key()`（支持只读 secret 文件与严格格式/权限检查）及 `SystemBackupService.verify_key_compatibility()` |
| [integrity_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/integrity_service.py) | **修改** | 保留 `check()` 向后兼容，新增 `IntegrityService.check_strict()`（涵盖 SQLite integrity/FK、附件文件/引用闭环、Markdown Frontmatter 与重复 ID、FTS5 计数差集及 `expected_manifest` 哈希比对，零推断/修改历史附件字段） |
| [docker-compose.yml](file:///Users/guocq317/Downloads/DailyWorkRecords/docker-compose.yml) | **修改** | 顶层新增 `secrets.system_backup_key`（引用宿主机 `${HOME}/.config/dailyworkrecords/system-backup.key`），在 `backend` 服务以只读 secret 挂载至 `/run/secrets/system_backup_key` 并设置 `WORKLOG_BACKUP_KEY_FILE`（未重建/重启线上容器） |
| [database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py) | **修改** | `Database.__init__` 绑定 `self.maintenance_gate = get_maintenance_gate(self.db_path.resolve().parent)`；`Database.transaction()` 在获取 `self.write_lock` **前**进入 `maintenance_gate.writer_guard("db.transaction")` |
| [main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py) | **修改** | 挂载 `app.state.maintenance_gate`；HTTP 中间件对非豁免写方法（`POST`/`PUT`/`PATCH`/`DELETE`）在进路由前进入 `writer_guard` 并标准化返回 `409`/`503`；`_scheduler_loop` 三项后台写任务接入 `writer_guard` |
| [markdown_repo.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/repositories/markdown_repo.py) | **修改** | `MarkdownRepo.__init__` 支持可选 `maintenance_gate`，在 `write_entity`、`move_entity`、`move_to_trash`、`restore_from_trash`、`delete_permanently` 写盘前进入 `_guard()` |
| [sync_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/sync_service.py) | **修改** | `pull_merge`、`resolve_conflict` 在 `_sync_lock()`（跨容器 `sync.lock`）**前**进入 `maintenance_gate.writer_guard`；`trigger_sync` 入口接入 `writer_guard` |
| [attachment_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/attachment_service.py) | **修改** | `upload`、`delete_attachment` 在写删磁盘附件前进入 `writer_guard` |
| [backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py) | **修改** | `cleanup_trash`、`create_local_backup`、`delete_local_backup`、`run_scheduled_backup` 接入 `writer_guard`（`import_zip` / `restore_local_backup` 未提前实现新导入事务） |
| [notification_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/notification_service.py) | **修改** | `run_pending_schedules` 接入 `writer_guard` |
| [manager.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py) | **修改** | `_PluginDatabaseProxy` 提供只读范围受控 `maintenance_gate` 属性（仅暴露 `writer_guard` / `is_recovery_locked`，不放开 `maintenance_guard`）；`run_scheduled_tasks` 接入 `writer_guard`（未修改 `install_zip`） |
| [record_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/record_service.py)、[task_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/task_service.py)、[project_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/project_service.py)、[problem_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/problem_service.py)、[knowledge_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/knowledge_service.py)、[report_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/report_service.py)、[trash_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/trash_service.py) | **修改** | 各服务 `MarkdownRepo(settings.root_path, db.maintenance_gate)` 注入写门控 |
| [test_batch2a_foundation.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_batch2a_foundation.py) / [conftest.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/conftest.py) | **新增/修改** | 新增 8 组覆盖密钥、ZIP 安全、`check_strict()`、维护门控与崩溃/竞态的隔离自动化测试并注册标签 |

---

## 2. 关键实现设计总结

1. **密钥安全读取与 Docker Secret 挂载**：`_resolve_backup_key` 保持 `PBKDF2-HMAC-SHA256` UTF-8 口令派生的完整兼容；按“显式传入 > `WORKLOG_BACKUP_KEY_FILE`（默认 `/run/secrets/system_backup_key`） > 环境变量”优先级只读解析；拦截目录、符号链接、不可读权限（`PermissionError`）、过宽权限（常规文件非 `0o400/0o600` 即 `0o644` 被拒；仅 `/run/secrets/` 属 root 的只读 `0o444/0o440` 可放行）、非法 UTF-8、空字节、控制符与多行文本；缺失/错误时 strict fail-closed，绝不覆盖或自动生成密钥。
2. **统一 ZIP 安全校验（`safe_archive.py`）**：禁止 `lstrip("/")` 放行，拦截 `/`、`\` 开头、UNC、`C:` 盘符、`..`、URL 编码穿越、控制字符、Unicode NFC/NFD 与 `casefold()` 冲突、重复文件、文件-目录碰撞、`external_attr` symlink/特殊文件及父目录已存在 symlink；严格禁用一次性整文件 `zf.read()`，以 64KB 流式分块提取计算真实解压字节、压缩比、超时与 CRC-32 并核对声明 `file_size`。
3. **`IntegrityService.check_strict()`**：在不修改任何数据或推断历史字段的前提下，一次返回分类化 `error_categories`，覆盖 `PRAGMA integrity_check`、`PRAGMA foreign_key_check`、语义可空外键、附件 DB<->磁盘、Markdown 正文/Frontmatter 附件引用、必填字段、同 ID 多路径冲突、5 张 FTS5 活跃记录差集及清单文件大小/SHA-256 核对。
4. **`WorkspaceMaintenanceGate` 门控**：写入侧非阻塞快失败（`409 E-4007`，`RECOVERY_REQUIRED.lock` 存在时 `503 E-5003`），通过 `threading.local` + `ContextVar` 实现同一被准入请求在异步中间件到 AnyIO 工作线程间的安全重入；维护侧关闸后等待 `active_writers == 0` 再持内核 `fcntl.flock(data_path/.maintenance.lock)`，异常退出时内存状态与内核文件锁均由 OS 自动释放，永不死锁。

---

## 3. 调用链与锁顺序审计结果

已核查并在全部写入口落实全局无死锁升序锁链：

- **HTTP 写请求链路**：`HTTP Middleware -> gate.writer_guard()` (设置 `writer_admitted` `ContextVar`) -> `[Service MarkdownRepo._guard]` -> `[SyncService._sync_lock]` -> `[Database.transaction() -> gate.writer_guard -> Database.write_lock]`。
- **直接 Python 服务调用链路**：
  - `SyncService.pull_merge()` / `resolve_conflict()`：先 `gate.writer_guard()` -> 再 `_sync_lock()`（持跨容器 `data_path/logs/sync.lock`）-> 再 `rebuild_index()`（`Database.write_lock`）。
  - `AttachmentService.upload/delete`、`MarkdownRepo` 写盘方法、`BackupService` 本地备份与清理、`NotificationService` 与 `PluginManager` 定时写任务：均在任何文件/DB/锁操作前先进入 `gate.writer_guard()`。
  - `PluginManager._PluginDatabaseProxy.maintenance_gate` 仅授予只读属性 `writer_guard` / `is_recovery_locked`，阻止插件代码反向调用 `maintenance_guard()`。
- **并发竞争验证**：在 `test_batch2a_foundation.py` 中对 `pull_merge` 与 `maintenance_guard -> _sync_lock -> db.transaction` 进行双向多线程并发压测及阻塞排空测试，全程零 ABBA 死锁且无异常错误。

---

## 4. 新增测试、全量离线回归及密钥兼容性实测结果

1. **Batch 2-A 及直接关联安全套件**：
   `.venv/bin/pytest tests/test_batch2a_foundation.py tests/test_config_and_path_safety.py tests/test_system_backup.py tests/test_sync_safety.py -v`  
   -> **30 passed**（0 failed, 0 skipped, 耗时 `16.15s`）。
2. **全量离线回归测试套件（含全部插件/API/回归测试）**：
   `.venv/bin/pytest tests/ -m "not system and not e2e" -q`  
   -> **247 passed**, 11 deselected (`system`/`e2e`)（0 failed, 0 skipped, 耗时 `149.46s`）。
3. **测试收集隔离验证**：
   `.venv/bin/pytest tests/ -m "not system and not e2e" --collect-only -q` -> `247/258 tests collected (11 deselected)`，耗时 `0.37s`。
4. **宿主机真实密钥与现有备份只读兼容性验证（纯内存，零输出密钥明文、零写盘）**：
   - 使用 `/Users/guocq317/.config/dailyworkrecords/system-backup.key`（43 bytes, `-rw-------`）通过 `_resolve_backup_key` + `decrypt_system_payload` 验证：
     - `dwr-system-backup-20261213-120354-001.dwrbackup`：`COMPAT_OK`（`files=82`, `db_integrity=ok`, `attachments=14`）
     - `dwr-system-backup-20261213-121417-001.dwrbackup`：`COMPAT_OK`（`files=80`, `db_integrity=ok`, `attachments=14`）
5. **Compose 配置语法核验**：`docker compose config --quiet` 返回 `0`（仅语法校检，未操作线上容器）。

---

## 5. 历史附件元数据与生产环境未改变证据

- **历史 14 条附件记录保护**：`test_check_strict_all_layers_and_preserves_historical_attachments` 专项验证 `check_strict()` 不修改 `attachments.original_name` 或 `created_at`；生产库全部 14 条附件记录的 `original_name`、`stored_name`、`created_at` 与 Batch 1 终验检查点逐行完全匹配（`attachments_exact_match: True`）。
- **生产 `worklog/` 与 `data/worklog.db`**：
  - `worklog/` 28 个文件大小与 SHA-256 与基线逐字节一致（`worklog_exact_match: True`）。
  - `data/worklog.db` SHA-256 保持 `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc`（`db_sha256_match: True`、`PRAGMA integrity_check=ok`）。
- **WebDAV 与历史归档**：活跃区 `28` 个文件、`.sync/archive/` `657` 个历史归档完全未变。
- **Docker 容器**：`worklog-backend` (`f45e9c9de0d6...`, `sha256:30dd9714...`, `Created=07:49:46Z`, `healthy`)、`worklog-sync`、`worklog-webdav` 均未重建或重启。

---

## 6. 未完成事项及遗留风险（待后续批次授权）

1. **Batch 2-B（尚未实施）**：完整 `ImportTxService`（前置加密恢复点自动生成、`data_path/import_tx/<tx_id>/state.json` 11 状态机、同挂载区 `.tmp.*` 原子替换、`merge`/`replace` 双确认、`undo/` 与从 `.dwrbackup` 还原 SQLite 的 DB 回滚亚步、`main.py` 启动 `recover_on_startup()` 及 `BackupService.import_zip` / `restore_local_backup` 接入与故障注入测试 `FAULT-01~14`）。
2. **Batch 2-C（尚未实施）**：`PluginManager.install_zip` 接入 `ZipPolicy.for_plugin()`、`.plugin_install.lock` 并发锁及 `.backup-<id>-<tx>` 失败回滚重挂载测试 `SEC-PLG-01~08`。
3. **生产容器密钥挂载尚未生效**：`docker-compose.yml` 已配置 `secrets.system_backup_key` 挂载，但因 Batch 2-A 严格禁止重建/重启容器，目前线上运行中的 `worklog-backend` 容器尚未挂载 `/run/secrets/system_backup_key`（待 Batch 2 完整实施后按授权重建生效并实测 macOS Docker Desktop 下 secret 挂载可读性）。
4. **后续 Batch 3～Batch 5**：仍保持未启动。

**Batch 2-A 已全部完成并停止，等待您验收并单独授权启动 Batch 2-B。**
