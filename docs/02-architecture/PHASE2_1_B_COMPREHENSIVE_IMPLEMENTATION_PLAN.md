# Phase 2.1-B 综合治理与系统加固阶段：统一实施计划（修订定稿）

**修订日期**: 2026-12-13  
**基线前提**: Phase 2.1-B Batch 1（生产已部署验收）与 Batch 2-A（宿主机源码与 247 项离线测试通过）已完成；本计划已按架构审查意见及确认默认决策完成修订。  
**当前状态**: 规划定稿阶段，**未获得代码实施与生产部署授权**，未改动任何业务代码、测试、配置、Schema 或生产数据。

---

## 1. 项目目标与实施边界

### 1.1 总体目标

将原 Batch 2-B、Batch 2-C、Batch 3、Batch 4、Batch 5 合并为统一项目阶段，按技术依赖顺序逐模块实施与验证，最终统一验收：

1. **工作模块一**：ZIP 导入事务与崩溃自动恢复（彻底解决 `DEF-B2-01` 与 `X-Backup-Key` 安全边界）。
2. **工作模块二**：插件 ZIP 安装/升级事务与全运行时回滚。
3. **工作模块三**：通知与定时任务可靠性升级 + 受控无损 Schema 迁移。
4. **工作模块四**：系统初始化、`pull_merge` 暂存回滚、回收站收口、悬空外键审计策略与附件删改双向恢复。
5. **工作模块五**：全系统集成测试、Phase 0 技术债务（`TD-001 ~ TD-008`）及异地延期边界追踪、生产统一验收。

### 1.2 计划默认决策（仅作设计基准，不代表生产操作授权）

1. **数据库迁移**：采用无损表迁移扩展 `notification_logs.event_type CHECK`，生产首次迁移前必先创建并校验加密 `.dwrbackup` 恢复点，附回滚与兼容性全套测试。
2. **`SystemInitService`（`R21B-017`）**：采用选项 A——首次初始化不要求备份；已初始化系统执行破坏性初始化前，**必须创建并验证加密恢复点，失败则 fail-closed 阻断初始化**。
3. **生产变更窗口**：模块一～四全部通过隔离测试及模块五离线验收后，再另行申请授权统一部署（重建 `worklog-backend`）；本计划文本批复不代表自动获得生产变更授权。
4. **历史遗留数据冻结原则**：生产库既有 **14 条 `attachments` 记录的 `original_name`（UUID）与 `created_at` 异常**、宿主 `./data/plugins/` 35 个历史 `live-hot-*` 目录、`backend/data/worklog.db` 及 WebDAV `.sync/archive/`（657 归档）一律保持原样，**绝不推断、修复、覆盖或清理**。

---

## 2. 统一并发锁顺序（基于真实源码调用链实证）

### 2.1 真实源码锁对象核对

经逐一核对现有后端与同步代码，实际锁对象与职责如下：

| 层级 | 锁标识 | 代码位置 | 作用范围 | 释放与崩溃清理特性 |
|---|---|---|---|---|
| **L0（写入侧）** | `WorkspaceMaintenanceGate.writer_guard()` | `maintenance_gate.py:71-112` | HTTP 写中间件（`main.py:165-176`）、`_scheduler_loop`（`main.py:85-115`）、`MarkdownRepo`、`Database.transaction()`、`SyncService`、`AttachmentService`、`BackupService`、`NotificationService`、`PluginManager.run_scheduled_tasks` | **现况实证缺陷**：当前仅检查进程内 `_maintenance_active`（`L42`）并在内存计数 `_active_writers`（`L43`），**未对 `.maintenance.lock` 获取 `LOCK_SH`**；且 `PluginManager.install_zip` 与 `SystemInitService` 尚未接入。**修订设计（方案 B）**：普通写入先验 `RECOVERY_REQUIRED.lock`（`503 E-5003`），再非阻塞检测 `.maintenance.intent`（`LOCK_SH\|LOCK_NB`）并对 `data_path/.maintenance.lock` 持有 `fcntl.flock(LOCK_SH\|LOCK_NB)` 跨进程共享锁，任一阻塞立即快失败 `409 E-4007` |
| **L0-M（维护侧）** | `WorkspaceMaintenanceGate.maintenance_guard()` | `maintenance_gate.py:157-185` | `ImportTxService`、（模块四待接入）`SystemInitService`、独立 Schema 迁移 CLI、`DB 恢复` | **现况实证**：当前仅排空本进程 `_active_writers == 0` 后取 `.maintenance.lock` `LOCK_EX\|LOCK_NB`。**修订设计（方案 B）**：先对 `.maintenance.intent` 取 `LOCK_EX\|LOCK_NB`（内核自动清理死进程锁，拒绝双维护并发返 `409`），排空本进程写入者并轮询 `.maintenance.lock` `LOCK_EX\|LOCK_NB`（直跨进程所有 `LOCK_SH` 释放或 `drain_timeout` 超时安全退回），随后独占持有 `.maintenance.lock` `LOCK_EX` |
| **L1** | `import_tx.lock` | 模块一待建（`data_path/import_tx/.import_tx.lock`） | 串行化导入与恢复事务、受控迁移 | 线程锁 + `fcntl.flock(LOCK_EX\|LOCK_NB)`，冲突返 `409 E-4007`，崩溃自动解锁 |
| **L2** | `SyncService._sync_lock` / `sync.sh flock` | `sync_service.py`、`sync/sync.sh` | 跨容器共享 `data_path/logs/sync.lock` | `_IN_PROC_SYNC_LOCK` + `fcntl.flock(LOCK_EX\|LOCK_NB)`，**不得使用线程锁代替跨容器 `sync.lock`** |
| **L3** | `SystemBackupService._exclusive_backup_lock` | `system_backup_service.py:290-316, 484` | `data_path/.system_backup.lock`（完整系统备份独占锁） | **`L3` 唯一所有权归 `SystemBackupService.create_system_backup()` 内部独占管理**；使用非重入 `_GLOBAL_SYSTEM_BACKUP_LOCK` + `fcntl.flock(LOCK_EX\|LOCK_NB)`，**严禁任何调用方外层重复获取 `L3`**；因包含 `plugins_data` 与 `app_config`，调用前必须处于 `L0-M` 维护窗口内 |
| **L-PLG（接入统一体系）** | `custom_plugins/.plugin_install.lock` | 模块二待建（`plugins/manager.py:1040-1130` 接入） | 插件 ZIP 安装/升级/卸载串行化，保护 `custom_plugins/`、`plugins_data` 与 `app_config` | **禁止与 `L0-M` 并发**：`install_zip` / `uninstall_plugin` 必须**先**进入 `L0 (writer_guard 非阻塞)` 再取 `L-PLG (flock LOCK_EX)`，避免插件升级与系统备份/导入恢复互相覆盖 `plugins_data/` 与 `app_config` |
| **L4** | `Database.write_lock` | `database.py:385` | 单次 SQLite `BEGIN IMMEDIATE` 写事务 | `threading.RLock()`（注：仅保护单次写事务线程序列化，**不等同于全部 SQLite 连接已关闭**；DB 文件物理恢复前须走连接排空屏障） |

### 2.2 真实代码锁链核验与修正结论（含方案 B 决策）

1. **真实源码现状与偏差结论**：
   - 核验 `backend/app/utils/maintenance_gate.py:40-45, 71-185` 确认：Batch 2-A 的 `WorkspaceMaintenanceGate` 当前仅在进程内通过 `_cond` / `_maintenance_active` / `_active_writers` 协调（`writer_guard()` 不取 `.maintenance.lock`），若 Uvicorn 启用多 worker 或外部独立进程（如独立迁移 CLI）与服务并存，普通写入会绕过维护门控。
   - **明确技术决策——选择方案 B（跨进程共享/排他锁隔离）+ 单 Worker 运行时纵深防御**：
     - 保留单 worker 部署基线（`backend/Dockerfile` 为 `uvicorn app.main:app --host 0.0.0.0 --port 8080`，无 `--workers`），并在 `main.py` `lifespan` 增加显式单 worker 检查守卫（若检测到 `WEB_CONCURRENCY` / `UVICORN_WORKERS > 1` 则拒绝启动或记录阻断级错误）；
     - **同时落地跨进程 `fcntl.flock` 协议（`DEF-B2-05`）**：使多进程/CLI 与后台均受同一内核锁协调——普通写入通过 `.maintenance.intent (LOCK_SH|LOCK_NB)` + `.maintenance.lock (LOCK_SH|LOCK_NB)` 实现零阻塞快速冲突检测与跨进程在途写入声明；维护端通过 `.maintenance.intent (LOCK_EX|LOCK_NB)` 声明维护意图并轮询 `.maintenance.lock (LOCK_EX|LOCK_NB)` 排空跨进程写者。进程被 `SIGKILL` 杀掉时由 OS 内核自动回收两把锁，彻底杜绝残留锁死。
   - 入口覆盖审计：`BackupService.import_zip()`、`restore_local_backup()`、`SystemInitService`、`PluginManager.install_zip()` / `uninstall_plugin()`、`Database` 独立 CLI 迁移均须按以下全局唯一升序接入，绝不允许任何写入口绕过。
2. **系统备份、插件升级与 `L-PLG` 统一跨进程互斥及 `L3` 锁所有权（`DEF-B2-06`）**：
   - 核验 `plugins/manager.py:1040-1130` 与 `system_backup_service.py:488-509`、`backup_service.py:53-69, 665-778` 可知：
     - **完整系统备份（`.dwrbackup`）**：`SystemBackupService.create_system_backup()` 实际打包 `worklog/`、`db/worklog.db`（含 `app_config`）、`plugins_data`（`data_path/plugins`）与 `custom_plugins/`。**只要包含 `plugins_data` 和 `app_config`，就必须纳入与插件安装/升级/卸载统一的跨进程维护协调机制**：开始前必须进入 `L0-M` 阻止新建插件安装/升级/卸载并排空在途插件事务；系统备份、系统导入、恢复及 Schema 迁移期间（`L0-M` 持锁窗口内）一概禁止插件安装、升级、卸载（`install_zip`/`uninstall_plugin` 经 `L0` 立即 `409 E-4007` 拒绝）；无论 API 手动备份（`POST /api/v1/backup/system-archives`）、定时触发的系统备份还是 `ImportTxService`/`cli.migrate`/`SystemInitService` 前置快照，**必须遵循完全相同的 `L0-M -> ... -> L3` 锁协议**。
     - **普通 worklog 备份区分**：`BackupService.export_zip()` / `create_local_backup()` / `run_scheduled_backup()` 实证只扫描 `self.settings.root_path`（Markdown 与附件，排除 `.tmp`/`.sync`），**不包含** `worklog.db`、`app_config`、`plugins_data/`、`custom_plugins/`；因此按实际数据范围只需维持现有 **`L0 (writer_guard)`** 与普通写入/`L0-M` 系统维护互斥，不需要升级为 `L0-M`，亦无需阻断正交的插件操作（若未来新增定时完整系统备份，则强制走完整系统备份 `L0-M -> L3` 协议）。
   - **`L3` 锁所有权与维护窗口传递（禁止依赖 `threading.RLock()` 解决跨进程重入）**：
     - 实证 `system_backup_service.py:294, 484` 在 `create_system_backup()` 内部直接获取非重入锁 `_GLOBAL_SYSTEM_BACKUP_LOCK` + `fcntl.flock(LOCK_EX|LOCK_NB)`（`L3`）。因此严格规定：**`L3 (.system_backup.lock)` 的唯一所有权归 `SystemBackupService.create_system_backup()` 内部所有，任何外层调用方（`ImportTxService`、`python -m app.cli.migrate`、`SystemInitService`、`routers/backup.py`）一律禁止自行获取 `L3`**，彻底杜绝同一进程/跨进程嵌套抢 `L3` 自锁。
     - 当 `ImportTxService` 或 `app.cli.migrate` 需要在同一连续维护窗口内“先做迁前/导前快照、再执行文件替换或 DDL 迁移”时：外层一次性获取 `L0-M (.maintenance.intent + .maintenance.lock EX) -> L1 -> L2`，随后将持有当前真实内核 `EX` 锁描述符校验标识的 **`MaintenanceLease` 租约对象**传给 `SystemBackupService.create_system_backup(maintenance_lease=lease)`（**绝不使用 `threading.RLock()` 掩盖跨进程重入**）。`create_system_backup()` 验证 `lease` 有效后，不重复争抢 `L0-M`，仅在当前维护窗口内独占获取/释放 `L3` 完成快照；若是单独调用 `POST /api/v1/backup/system-archives`（`maintenance_lease=None`），则由 `create_system_backup()` 自行按 `L0-M -> L3` 获取与释放。
3. **强制全局唯一锁获取/释放顺序（绝不允许逆序）**：
   - **普通业务写入 / 普通 worklog 备份（`export_zip` / `run_scheduled_backup`） / `pull_merge` / `resolve_conflict` / 后台调度**：
     - 获取：`L0 (writer_guard 跨进程 LOCK_SH 非阻塞)` -> [`L2 (_sync_lock)` 若同步操作] -> [`L4 (db.write_lock)` 若写库]
     - 释放：`L4 -> [L2] -> L0`
   - **插件安装 / 升级 / 卸载**：
     - 获取：`L0 (writer_guard 跨进程 LOCK_SH 非阻塞)` -> `L-PLG (.plugin_install.lock LOCK_EX)` -> `L4 (db.write_lock, 若写 app_config)`
     - 释放：`L4 -> L-PLG -> L0`（**严禁**在持 `L-PLG` 后反过来尝试升级 `L0-M`）
   - **独立完整系统备份（API / 定时完整系统备份，未预先持维护窗口）**：
     - 获取：`L0-M (maintenance_guard 跨进程排空 .maintenance.lock EX)` -> `L3 (_exclusive_backup_lock, 归 create_system_backup 内部获取)`（内部仅通过只读 `sqlite3.Connection.backup` 创建快照，不进入 `L4`）
     - 释放：`L3 -> L0-M`
   - **高危维护事务（`import_zip` / `restore_local_backup` / `SystemInitService` / DB 恢复 / 独立 Schema 迁移 CLI）**：
     - 获取：`L0-M (maintenance_guard 跨进程 EX)` -> `L1 (.import_tx.lock)` -> `L2 (logs/sync.lock)` -> [持 `MaintenanceLease` 调 `create_system_backup(maintenance_lease=lease)`，内部短暂获取/释放 `L3` 完成快照后立即释放 `L3`] -> `L4 (db.write_lock, 提交或执行 BEGIN IMMEDIATE 迁移)`
     - 释放：`L4 -> L2 -> L1 -> L0-M`（`finally` 逐层保证；`L3` 在快照步骤结束后即已释放，与 `L4` 无嵌套；若 `L2 sync.lock` 正被 `worklog-sync` 容器占用，立即快失败 `409 E-4007` 退回，绝不持 `L0-M` 死等）
4. **无 ABBA 死锁证明**：
   - 所有写入者与插件安装者在抢占 `L-PLG`、`L2`、`L4` **之前** 均须先持有 `L0 (LOCK_SH)`，且 `L0` **绝不阻塞等待 `L0-M`**（见 `.maintenance.intent` 或 `.maintenance.lock EX` 立即 `BlockingIOError` -> `409`）。
   - `L0-M` 在获取 `L1`/`L2`/`L3`/`L4` **之前** 已通过跨进程 `LOCK_EX` 确认全系统（包括 HTTP worker、插件升级进程、后台调度、外部 CLI）没有任何在途 `L0` 持有者，因此系统内不存在同时持有 `L-PLG`/`L2`/`L4` 等待 `L0-M` 的环路。
   - **生命周期边界**：`main.py:77` `Database.init_schema()` 仅在启动阶段路由挂载前执行；后续独立 Schema 迁移由专门 CLI 在 `L0-M -> L1 -> L2 -> L3 -> L4` 链条下执行。

---

## 3. 五个工作模块的详细技术设计与任务清单

### 模块一：ZIP 导入事务、数据库恢复生命周期与 `X-Backup-Key` 安全边界

#### 3.1 `X-Backup-Key` 安全边界修正（关键安全要求）

- **禁止通过 HTTP 请求头传输系统备份加密密钥**：`ImportTxService`、`BackupService.import_zip`、`restore_local_backup` 以及生产部署后的 `/api/v1/backup/system-archives` 路由，系统备份加密密钥**一律仅从已验收的只读密钥文件挂载机制读取**（`/run/secrets/system_backup_key` / `WORKLOG_BACKUP_KEY_FILE`，辅以单元测试隔离场景下的文件/内部显式测试传参），**严禁通过 HTTP `X-Backup-Key` 请求头、普通环境变量、日志、Docker 镜像或 SQLite 传输/存储系统加密密钥**。
- 模块一需同步清理或禁用 `routers/backup.py` 中通过 `X-Backup-Key` 请求头传递主密钥的入口（若后续扩展需管理员单次人工操作口令，仅限离线 CLI 工具读取本地文件/交互终端 `getpass`，且日志一律掩码不可落盘）。

#### 3.2 完整 SQLite 连接生命周期与安全关闭规范（`DEF-B2-01` / `DEF-B2-07`）

核验 `backend/app/database.py:385, 437-442` 可知，当前 `Database.write_lock` 仅是 `threading.RLock()`（只串行化写事务，**不等同于全部 SQLite 连接已关闭**），而 `read_conn()` 每次均独立调用 `sqlite3.connect(str(self.db_path), check_same_thread=False)` 且无连接注册表。同时，**不能将跨线程强制调用 `interrupt()+close()` 视为安全关闭所有 SQLite 连接的方式**——在连接所有者（线程/协程）仍在执行游标或未退出释放资源时直接关闭或覆写文件，会导致句柄竞争、未定义行为甚至库损坏。因此建立以下严格安全关闭与恢复生命周期：

1. **锁与写入阻断前置确认**：持有 `L0-M (maintenance_guard 全进程跨进程排空)` + `L1` + `L2 (sync.lock)`。
2. **激活数据库维护屏障（DB Maintenance Barrier）**：在 `Database` 上置位 `_db_maintenance_barrier = True`，立即拒绝一切新连接、新查询与新事务进入（覆盖 `read_conn()`、`connect()`、`transaction()` 以及已有长连接上的新查询入口，均快速抛出 `DatabaseMaintenanceBarrierError`）。
3. **全局连接注册表追踪（覆盖全部创建入口）**：`Database` 内部统一追踪所有连接创建入口——包括 HTTP 请求路径、`_scheduler_loop` 后台线程、`PluginManager` / `_PluginDatabaseProxy`、独立 CLI（如 `app.cli.migrate`）、`SystemBackupService`、`IntegrityService` 等全部服务——精确记录每个活跃实例的：**连接句柄、所属线程/所有者标识、活跃游标数（open cursors）及活跃事务状态**（非连接所有者线程严禁擅自直接调 `close()` 销毁仍在执行的句柄）。
4. **自然排空优先 + `interrupt()` 中断通知 + 连接所有者归还关闭**：
   - 第一阶段优先等待所有在途连接使用者在 `conn_drain_timeout` 内自然完成当前语句/事务并由**连接所有者自己退出上下文、清理游标并调用 `close()` 注销**。
   - 若到达温和等待阈值后仍有长读或阻塞 SQL 未退出，维护协调器可调用 `conn.interrupt()` **仅向 SQLite 内核发送中断请求**，并继续等待连接所有者捕获 `sqlite3.OperationalError: interrupted`、回滚/释放全部游标与事务资源并执行所有权 `close()` 注销；**严禁在连接使用者尚未退出并归还控制权时强行跨线程 `close()` 或推进物理文件替换**。
5. **零残余硬门禁与超时 Fail-Closed 中止**：
   - 替换之前必须实时核验三项指标同时归零：**`active_connections == 0`、`active_transactions == 0`、`open_cursors == 0`**。
   - 若超过最大排空超时后上述任一计数仍不为零、或连接所有者关闭连接抛出异常，**立即中止 DB 恢复流程，保留 `RECOVERY_REQUIRED.lock`（维持 `503 E-5003` 全站写冻结），严格禁止继续覆盖或替换数据库文件**！
6. **在零活跃状态检验恢复点、清理 WAL/SHM 并双 `fsync` 原子替换**：
   - 仅当第 5 步全部归零后：使用只读密钥文件解密 `SNAPSHOT_VERIFIED` 记录的 `.dwrbackup`，将 `db/worklog.db` 解压至目标同目录暂存文件 `.tmp-restore-<tx>-<uuid>.db`，以独立临时只读连接执行 `PRAGMA integrity_check == 'ok'` 并 `close()`；
   - 在无任何句柄打开主库的前提下清除目标 `worklog.db-wal` 与 `worklog.db-shm`；
   - 对 `.tmp-restore-*.db` 调用 `os.fsync(fd)` -> `os.replace(tmp_db, settings.db_path)` -> 打开 `settings.db_path.parent` 目录 fd 调用 `os.fsync(dir_fd)`。
7. **解除屏障、重建连接与全层校验**：仍处于 `L0-M` 锁保护下解除 `_db_maintenance_barrier`，重建连接执行 `PRAGMA integrity_check == 'ok'`、`PRAGMA foreign_key_check == []`、`IntegrityService.check_strict()` 与**历史 14 条附件样本指纹零漂移对比**。
8. **最终解锁与权限限缩**：仅当 `files_restored=True`、`db_restored=True` 且第 7 步全通过后，方可迁移状态至 `ROLLED_BACK` 并清除 `RECOVERY_REQUIRED.lock`。`allow_production_overwrite=True` 仅允许 `ImportTxService` 内部可信恢复通路使用，严禁任何 API/普通服务传入。

#### 3.3 任务清单（模块一 `WM1-01 ~ WM1-09`）

- `WM1-01`: 实现 `ImportTxService`（`data_path/import_tx/<tx_id>/state.json` 11 状态机 + 亚步追踪 + `RECOVERY_REQUIRED.lock` 503 写冻结）及 **Batch 2-A 门控跨进程升级（`DEF-B2-05`：方案 B `.maintenance.intent` + `.maintenance.lock` `LOCK_SH`/`LOCK_EX` 协议、`MaintenanceLease` 窗口租约对象与单 worker 启动检测）**。
- `WM1-02`: 接入强制前置 `.dwrbackup` 快照与空间门禁（密钥仅走只读 secret 文件，无密钥 fail-closed `400 E-4006`）；明确 `SystemBackupService.create_system_backup()` 唯一持有 `L3` 并在未持 `MaintenanceLease` 时强制经 `L0-M` 跨进程排空。
- `WM1-03`: 接入 `safe_archive.validate_and_extract_zip(..., ZipPolicy.for_worklog())` 至 `data_path/import_tx/<tx_id>/staging/`。
- `WM1-04`: 实现 `mode="merge"` 与双重确认 `mode="replace"`（同区 `.tmp.*` 原子替换）。
- `WM1-05`: 实现上述 8 步完整 DB 连接安全关闭（所有者关闭 + `active_connections==0`/`active_transactions==0`/`open_cursors==0` 门禁 + 超时中止）、双 `fsync` 恢复生命周期（`DEF-B2-01` / `DEF-B2-07`），并清除/禁用 `routers/backup.py` `X-Backup-Key` 请求头传递主密钥。
- `WM1-06`: 提交后强制运行 `IntegrityService.check_strict()`，不通过即转入 `ROLLING_BACK`。
- `WM1-07`: 重构 `BackupService.import_zip` / `restore_local_backup`（区分普通 worklog 备份 `L0` 与完整系统备份 `L0-M -> L3` 一致协议）、`routers/backup.py` 及 `frontend/js/pages/settings.js`。
- `WM1-08`: `main.py` `lifespan` 启动挂载路由器前先运行 `ImportTxService.recover_on_startup()` 与 `AttachmentTxService.recover_on_startup()`；增加 `POST /api/v1/system/recovery/unlock`。
- `WM1-09`: 编写 `tests/test_zip_import_tx_and_recovery.py` 与多进程门控/连接生命周期测试，覆盖 `KEY`、`SEC-ZIP`、`MODE`、`LOCK`、`FAULT-01~18`，以及**新增 `DEF-B2-07` 专项测试（`FAULT-19` 长读事务自然排空与超期阻断、`FAULT-20` 连接正执行 SQL 触发 `interrupt()` 后等待所有者退出释放、`FAULT-21` 后台连接未释放/游标未清导致屏障超时并保留 `RECOVERY_REQUIRED.lock`、连接 `close()` 异常中止替换、`os.replace`/目录 `fsync` 窗口 `SIGKILL` 崩溃）**。

---

### 模块二：插件 ZIP 安装事务与完整运行时回滚

#### 3.4 插件完整运行时状态回滚边界（基于 `manager.py` 实证）

依据 [manager.py:732-765, 956-1040](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py#L732-L765)，热加载/升级插件除磁盘目录 `custom_plugins/<id>` 外，还会触及全部运行时与持久化资源：

1. FastAPI 路由器挂载：`app.router.routes` 与 `self._routers[plugin_id]`
2. 后台调度任务：`self._scheduled_jobs`（`j["plugin_id"] == plugin_id`）
3. 事件订阅总线：`self._event_subscribers[topic][plugin_id]` 与 `self._im_bot_handler`
4. 模块缓存与上下文：`sys.modules["worklog_plugin_<pid>"]`、`self._contexts[plugin_id]`、`self._mounted_plugin_ids`、`self._discovered[plugin_id]`
5. 插件运行库与配置：`data_path/plugins/<plugin_id>/`（如插件自建 SQLite/KV 存储）与 `app_config` 中的 `plugin:<pid>:*` / `plugins:uninstalled` 键。

#### 3.5 两阶段安装/升级与失败回滚规范

- **事务前置准备（遵循全局锁序 `DEF-B2-06`）**：先进入 `L0 (WorkspaceMaintenanceGate.writer_guard 非阻塞跨进程共享锁)`（若系统导入/恢复/迁移 `L0-M` 正在运行或 `RECOVERY_REQUIRED.lock` 存在则立即被拒 `409`/`503`；插件升级持 `L0` 期间亦阻止 `L0-M` 抢占备份/恢复 `plugins_data` 与 `app_config`），再获取独立互斥锁 `L-PLG`（`custom_plugins/.plugin_install.lock` `fcntl.flock` + 实例 `threading.Lock`）；使用 `safe_archive.validate_and_extract_zip(..., ZipPolicy.for_plugin())` 解包至 `.tx-<pid>-<uuid>/staging`；记录待安装事务元数据至 `custom_plugins/.tx-<pid>-<uuid>/tx.json`（不复用 `ImportTxService`）。
- **升级前快照（`overwrite=True`）**：
  - 捕获当前内存快照状态（`was_enabled`、`uninstalled` 状态、是否已挂载），备份 `data_path/plugins/<pid>/`（若存在且非空）至 `.tx-<pid>-<uuid>/pdata_backup/`，并将旧 `custom_plugins/<pid>` 原子移至 `.tx-<pid>-<uuid>/code_backup/`（先从内存卸载路由/任务/事件/`sys.modules`）。
- **安装切换与异常处理**：
  - 将 `staging/` 重命名为 `custom_plugins/<pid>`，刷新扫描并执行 `mount_single_plugin(pid)`。
  - 若**目录切换、依赖导入、路由注册、事件订阅或定时任务注册任一步失败**：
    1) 立即清理半加载的新插件路由（`_remove_plugin_routes`）、`_scheduled_jobs`、`_event_subscribers`、`_contexts`、`_im_bot_handler` 与 `sys.modules`；
    2) 移除损坏的新代码目录，原子还原 `code_backup/` 与 `pdata_backup/`（若有变动）并恢复原有 `app_config` 标记；
    3) 尝试重新 `mount_single_plugin(pid)` 恢复旧版本运行态。
  - **旧版亦无法重新挂载时（Double Fault Recovery Failure）**：将该插件标为显式 `recovery_failed` 状态（持久化保留在 `custom_plugins/.recovery_failed/<pid>.json`，**不删除** `code_backup`/旧版文件与完整诊断日志），将插件置为禁用状态并拦截其路由、调度任务及写操作（返回 `503` 提示待人工排障修复），绝不悄然吞错返回 `201 OK`。
- **重启清理/恢复**：`PluginManager.mount_plugins` 启动时扫描残留的 `custom_plugins/.tx-*` 未完成安装目录：若未切换前中断则安全清理 staging；若已移除原目录但有 `code_backup/`，则自动回退还原旧版插件目录后再正常发现挂载。

#### 3.6 任务清单（模块二 `WM2-01 ~ WM2-05`）

- `WM2-01`: `.plugin_install.lock` 并发锁 + `.tx-<pid>-<uuid>` 事务状态目录机制。
- `WM2-02`: 接入 `safe_archive.read_upload_bounded` 与 `ZipPolicy.for_plugin()`。
- `WM2-03`: 升级前完整快照（代码目录 + `plugins_data` + `app_config` + 内存注册列表）及两阶段原子替换。
- `WM2-04`: 完整卸载与回滚引擎（路由/定时任务/事件/`sys.modules`/目录/`plugins_data`）及 `recovery_failed` 写阻断状态，启动 `scan_plugins` 前自愈残留 `.tx-*`。
- `WM2-05`: 新增 `tests/test_plugin_zip_tx.py`，涵盖原 `SEC-PLG-01~08`、**模块二新增 5 类运行态与重挂载故障测试**（目录替换失败、路由注册中途失败、初始化成功但后台任务注册失败、旧版重挂载失败->进入 `recovery_failed` 且阻断写、安装进程中断后重启恢复），以及**完整系统备份（含 `plugins_data`/`app_config`）/ 定时备份 vs 插件安装升级并发互斥测试**。

---

### 模块三：通知与定时任务可靠性与 Schema 迁移边界

#### 3.7 `notification_logs` Schema 迁移、`PRAGMA user_version` 策略与独立受控迁移入口（`DEF-B2-09`）

经检查 [database.py:397-435](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py#L397-L435)，当前数据库 `SCHEMA_SQL` 未显式管理 `PRAGMA user_version`（现库值为 `0`）。为确保普通应用启动在任何情况下都不静默改写存量生产库，并解决触发 `SchemaMigrationRequiredError` 后如何受控恢复启动的问题，制定以下规范：

1. **版本与 DDL 真实判定策略**：
   - 规定 `CURRENT_SCHEMA_VERSION = 1`。
   - **全新空库**（不存在 `notification_logs` 表，如隔离临时库或首次部署空库）：`SCHEMA_SQL` 直接创建新版扩展 `CHECK (event_type IN ('daily_summary', 'overdue_reminder', 'test', 'plugin_event', 'sync_alert', 'backup_alert', 'system_alert'))` 表并设置 `PRAGMA user_version = 1;`。
   - **存量库普通启动兼容性检查（只读拦截、绝不静默改表）**：启动时以 `sqlite_master` 中 `notification_logs` 真实 `CREATE TABLE` DDL 与 `PRAGMA user_version` 进行只读核对（即使 `user_version` 被误置为 `1` 但真实 `CHECK` 仍缺新事件类型，仍以真实 DDL 为准）；若检测到存量库尚未升级，普通 FastAPI 应用立即抛出 `SchemaMigrationRequiredError` 并显式指引执行独立受控迁移入口，**绝不在普通 `lifespan` 中静默修改存量生产数据库**。
2. **独立受控 CLI / Docker 一次性迁移入口（`backend/app/cli/migrate.py`）**：
   - **执行入口**：容器部署执行 `docker compose run --rm --no-deps backend python -m app.cli.migrate --action migrate-schema`（本地离线环境直接 `python -m app.cli.migrate --action migrate-schema`，另提供 `--verify-only` 只读检查参数）。
   - **安全执行闭环**：
     1) **密钥读取与校验**：仅从 `WORKLOG_BACKUP_KEY_FILE`（生产为 Docker Secret 只读挂载 `/run/secrets/system_backup_key`）读取并校验备份主密钥，缺钥/权限异常即 fail-closed 退出非零。
     2) **严格升序加锁与 `L3` 唯一所有权（绝不重入嵌套，绝不用 `RLock` 掩盖）**：
        - **CLI 外层仅一次性申请连续维护窗口**：`app.cli.migrate` 依次获取 `L0-M (.maintenance.intent + .maintenance.lock EX 跨进程独占)` -> `L1 (.import_tx.lock)` -> `L2 (logs/sync.lock)`，得到包含内核 `EX` 锁描述符校验信息的 `MaintenanceLease`；**CLI 严禁自行获取 `L3`**！
     3) **同窗口迁前加密恢复点生成与验证**：CLI 将上述 `maintenance_lease` 传入 `SystemBackupService.create_system_backup(maintenance_lease=lease)`；`create_system_backup()` 校验证实外层维护窗口活跃后，由备份服务**唯一获取并持有 `L3 (.system_backup.lock)`** 生成 `.dwrbackup` 并即时解密验真，快照完立即释放 `L3`（既保障迁前快照与 DDL 迁移之间**零维护窗口空隙**，又彻底避免任何跨进程 `L3` 嵌套重入或自锁）。任一步失败即中止退出非零并退出外层锁。
     4) **DDL 检测与事务化无损重建**：CLI 在仍持有同一 `L0-M -> L1 -> L2` 窗口的前提下获取 `L4 (db.write_lock)`，在 `BEGIN IMMEDIATE` 中建 `notification_logs_new` -> `INSERT INTO notification_logs_new SELECT * FROM notification_logs` -> 核对行数与原始记录严格相等 -> 替换表并重建原有索引 -> 写入 `PRAGMA user_version = 1` -> `COMMIT`（此时 `L3` 已提前释放，不存在 `L3` 与 `L4` 嵌套或逆序）。
     5) **迁移后全量校验与失败回滚**：校验 `PRAGMA integrity_check == 'ok'`、`PRAGMA foreign_key_check == []`、新约束可插入 `'plugin_event'`/`'sync_alert'`/`'backup_alert'`，并比对历史 14 条附件指纹零变动；若事务阶段失败自动 `ROLLBACK` 保持原表完整，若后续阶段出现不可逆错误则指引/支持利用已校验的迁前 `.dwrbackup` 恢复原库。最后逆序退出 `L4 -> L2 -> L1 -> L0-M`。
   - **历史旧版 `.dwrbackup`（`user_version = 0`）升级**：提供面向隔离恢复副本的显式 `upgrade_restored_database_schema(db_path)`，支持在隔离测试或灾备恢复流程中安全升级旧备份副本。

#### 3.8 任务清单（模块三 `WM3-01 ~ WM3-06`）

- `WM3-01`: 实现基于实际 DDL 核验 + `PRAGMA user_version = 1` 的普通启动只读兼容阻断（`SchemaMigrationRequiredError`）与独立受控迁移 CLI（`backend/app/cli/migrate.py`，含密钥读取、全链锁、强制迁前 `.dwrbackup` 验真、事务重建与回滚）。
- `WM3-02`: 修复 `run_pending_schedules()` 窗口投递（`>= target_time` 且今日未成功）、失败重试退避、仅成功至少 1 渠道（或明确零可用渠道）才落日期，以及单事务 CAS 原子防重锁（`R21B-011`, `R21B-015`）。
- `WM3-03`: 隔离 `insert_log` 异常（降级写结构化日志但不覆盖投递结果），API 返回明确 `sent_count`/`failed_count`/错误详情，解除 `build_daily_summary` 100 条截断（`R21B-012`）。
- `WM3-04`: 邮件通知增加 `use_starttls` 配置项支持，解决内网无 TLS SMTP 失败（`R21B-014`）。
- `WM3-05`: 调度增加同步/备份故障监控，基于 `sync-state.json` 与 `.last_backup_status.json` 错误指纹带冷却时间发送 `sync_alert` / `backup_alert`（`R21B-010`）。
- `WM3-06`: 编写 `tests/test_notifications_reliability.py`，**全部 8 项迁移测试必须齐备**：(1) 迁移前后 `notification_logs` 行数一致；(2) 原有行全字段值逐列一致；(3) 原有索引/字段/约束保留；(4) `plugin_event`/`sync_alert`/`backup_alert` 成功写入；(5) 重复执行幂等无副作用；(6) `user_version` 与真实 DDL 不一致时安全自检处理；(7) 迁移中途注入异常崩溃回滚后原库完整可用；(8) 历史旧版 `user_version=0` `.dwrbackup` 隔离恢复后成功升级验证。

---

### 模块四：系统初始化、回收站、合并暂存与数据完整性治理

#### 3.9 悬空外键与附件删除恢复策略修订（重点修订）

1. **彻底修正 `rebuild_index()` 悬空外键策略（禁止默认直接置空！）**：
   - 不再在 `rebuild_index()` 中直接静默将悬空外键 `SET NULL` 掩盖历史问题。
   - **默认行为**：在构建外键前预扫目标实体 ID 集合；若发现某条 Markdown Frontmatter 引用的 `project_id` / `task_id` / `problem_id` 在重建集里不存在：
     1) **记录明细而不破坏语义关联**：准确记录 `(entity_type, entity_id, file_path, fk_field, missing_ref_id)` 至 `dangling_relations[]` 并在 SQLite 插入时避免触发未捕获异常整库崩溃（例如记录错误并在审计报告中置入 `IntegrityService` 可检出项/受控隔离标记）；
     2) **显式、可证明安全、可审计的修复接口**：仅针对**可证明安全**的孤儿引用（例如已彻底删除的实体已无磁盘文件及回收站残余且经管理员显式确认审计调用 `repair_proven_dangling_fks=True` + 先导备份还原点）才逐条审计写回 Markdown 并记录变更日志；**对无法证明安全的历史关系保持原样，未经明确授权绝不批量改写生产历史库**。
2. **附件删除持久化事务与意图先行协议（Write-Ahead Intent Protocol — `DEF-B2-08`）**：
   - 经检查 [attachment_service.py:76-87](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/attachment_service.py#L76-L87)，当前实现直接物理 `unlink()` 后再进 `db.transaction()`。若在任何物理变更/MD 改写/DB 删除之后、状态落盘之前发生 `SIGKILL`，非意图先行协议将无法区分操作是否发生。改为严格**意图先行（Write-Ahead Intent）的 9 状态持久化协议**（`data_path/attachment_tx/<tx_id>.json`）：
     - **持久化原语强制要求**：**每个状态更新都必须经过“写同目录 `.tmp` 临时文件 -> 文件描述符 `os.fsync(fd)` -> `os.replace()` 原子替换 -> 父目录 `dir_fd` `os.fsync(dir_fd)`”**，确保掉电或 `SIGKILL` 后状态文件要么停留在上一个完整版本、要么处于完整新版本，绝无半截 JSON。
     - **完整初始快照字段**：事务建立之初即持久保存：**完整附件数据库行快照**（`id, record_id, stored_name, original_name, mime_type, size_bytes, created_at` 全部列；同时严禁触碰生产库既有 14 条历史异常记录的自动修复/重建）、物理文件原路径 `orig_path`、暂存路径 `temp_path = .deleting-<att_id>.tmp`、**物理文件原 `sha256`**、关联 Record Markdown 路径及**修改前完整 `md_original_content` 与 `md_original_sha256`**。
     - **9 状态意图先行流转**：
       1) `PREPARED`（在 `L0` 下锁定目标并持久化上述完整 DB 行、文件哈希、MD 原文及哈希快照）；
       2) `FILE_STAGE_INTENT`（移动文件**前**落盘，标记即将把 `orig_path` 移至 `temp_path`）；
       3) `FILE_STAGED`（原子 `os.replace(orig_path, temp_path)` 且父目录 `fsync` 成功后落盘）；
       4) `MARKDOWN_UPDATE_INTENT`（改写 Record Markdown **前**落盘，标记即将解绑）；
       5) `MARKDOWN_UPDATED`（写回解绑后的 Record Markdown 并 `fsync` 成功后落盘）；
       6) `DB_COMMIT_INTENT`（执行 SQLite `DELETE FROM attachments WHERE id = ?` 事务**前**落盘）；
       7) `DB_COMMITTED`（SQLite 删除事务提交返回后立即落盘）；
       8) `COMPLETED`（删除暂存文件 `temp_path` 后更新终态或清理）；
       9) `ROLLBACK_REQUIRED`（任一步未到 `DB_COMMITTED` 发生显式业务失败时迁入并执行核验回滚）。
     - **启动实证核对恢复机制（`AttachmentTxService.recover_on_startup()`，禁止仅凭状态名推断）**：
       - 启动路由前扫描未完 `attachment_tx/*.json`，**必须同时实查真实磁盘文件（`orig_path`/`temp_path` 存在性与 SHA-256）、真实 Record Markdown（内容与 SHA-256）及真实 SQLite `attachments` 行（按 `att_id` 查询）**，按三方事实联合裁决：
         - **`PREPARED` / `FILE_STAGE_INTENT`**（涵盖“文件已移动、`FILE_STAGED` 未写入”窗口）：核对磁盘若 `temp_path` 已存在且哈希匹配、而 `orig_path` 不存在，则说明移动已完成 -> 将 `temp_path` 原子移回 `orig_path`；若 `orig_path` 仍在则直接回滚清理。
         - **`FILE_STAGED` / `MARKDOWN_UPDATE_INTENT`**（涵盖“Markdown 已修改、`MARKDOWN_UPDATED` 未写入”窗口）：实核 Record Markdown 与 `md_original_sha256` 若已变化 -> 用事务内保存的 `md_original_content` 原子还原 MD 并校验哈希一致，再将 `temp_path` 移回 `orig_path`。
         - **`MARKDOWN_UPDATED` / `ROLLBACK_REQUIRED`**：核对 `attachments` 行尚在 -> 先用 `md_original_content` 还原 MD（按实际盘面验证），再还原 `temp_path` -> `orig_path`。
         - **`DB_COMMIT_INTENT`**（涵盖“SQLite 删除已提交、`DB_COMMITTED` 未写入”窗口）：**必须先实查 SQLite `SELECT * FROM attachments WHERE id = ?` 核实删除事务是否实际提交**：若行**仍存在**（未提交），则回滚 Markdown（若已改）与物理文件 `temp_path -> orig_path`；若行**已不存在**（已实际提交删除，且 MD 与 `temp_path` 状态一致符合删除前向条件），则安全推进前向完成清理 `temp_path` 并闭合 `COMPLETED`。
         - **`DB_COMMITTED`**（涵盖“暂存文件已清理、`COMPLETED` 未写入”窗口）：实核 SQLite 行已不在且 MD 已解绑 -> 若 `temp_path` 仍在则 `unlink(temp_path)`，若 `temp_path` 已被清理则直接闭合 `COMPLETED` 并移除事务日志。
         - **无法确认或三方证据矛盾（Fail-Closed）**：若 `orig_path` 与 `temp_path` 均不存在（且未到达 `DB_COMMITTED`/行仍在）、磁盘哈希不匹配、或 DB 查询/恢复写异常导致**无法确认提交状态与数据真值**，**立即写入/保留 `RECOVERY_REQUIRED.lock`（`503 E-5003` 全站冻结），严禁任何猜测性自动补行或重构历史 14 条附件 `original_name`/`created_at`**！
     - **故障注入测试矩阵（`WM4-05`）**：覆盖 Python 异常注入及多进程 `SIGKILL` 真实强杀在全部 4 个关键崩溃窗口：**(1) 文件移动成功但 `FILE_STAGED` 未写入（停在 `FILE_STAGE_INTENT`）**；**(2) Markdown 修改成功但 `MARKDOWN_UPDATED` 未写入（停在 `MARKDOWN_UPDATE_INTENT`）**；**(3) SQLite 删除提交成功（以及未提交对照）但 `DB_COMMITTED` 未写入（停在 `DB_COMMIT_INTENT`）**；**(4) 暂存文件清理成功但 `COMPLETED` 未写入（停在 `DB_COMMITTED`）**；以及第 5 类**三方矛盾/无法确认状态触发 `RECOVERY_REQUIRED.lock` 冻结**。

#### 3.10 任务清单（模块四 `WM4-01 ~ WM4-05`）

- `WM4-01`: `SystemInitService`（`R21B-017`）：
  - 修正 `_SYSTEM_PREF_KEYS` 为 `"system:llm_config"`, `"dashboard:modules"`, `"plugins:nav_prefs"`；
  - 强制要求 `/system/initialize` 必须提供有效确认（`confirm_text=="INIT"` 且验证管理员密码，不可全省略绕过）；
  - 接入 `WorkspaceMaintenanceGate.maintenance_guard()`，且按照默认决策：**首次初始化不强制备份；已初始化系统执行破坏性初始化前必须创建并验证加密恢复点，失败则 fail-closed 阻断**。
- `WM4-02`: 回收站收口与级联清理（`R21B-018`, `R21B-013`）：
  - 将 `BackupService.cleanup_trash` 与 `RecordService` 彻底删除收口到 `TrashService`，补齐 `versions/{id}/`、`wikilinks`、`share_links` 清理及项目同 `slug` 恢复冲突拦截；对只写不读废弃 `record_relations` 停止冗余写入（保留 DDL 向后兼容历史备份）。
- `WM4-03`: `SyncService.pull_merge()` 暂存与原子回滚（`R21B-001`, `R21B-007`）：
  - 全量拉取至 `data_path/sync_staging/` 校验 SHA-256 后进入 `L0 -> L2 (_sync_lock)` 应用并生成 `undo`，中途网络/HTTP 错误零修改回滚；相等字节直接对齐记录不生成多余 `.conflict`。
- `WM4-04`: 双向一致性与附件/外键/标签治理（`R21B-005`, `R21B-009`, `DEF-B2-08`）：
  - 落地修订后的悬空外键发现上报+可证明安全显式审计修复策略；`rebuild_index` Step 12 扫描正文 `/api/v1/attachments/{id}`（严禁触碰生产既有 14 条异常）；基于 **9 状态意图先行协议（Write-Ahead Intent + 双重 `fsync` + 三方实证恢复 + `RECOVERY_REQUIRED.lock` 未知冻结）** 的 `AttachmentService` / `AttachmentTxService` 删除机制；`RecordService` 附件差量解绑；`TagService` 改名/合并同步写回 Markdown Frontmatter。
- `WM4-05`: 编写 `tests/test_consistency_and_init_trash.py`，验证上述全链路及故障恢复（含 `SystemInit` 首次无备份放行 vs 已初始化强备份门禁、附件删异常与 4 个 `SIGKILL` 意图先行崩溃窗口及无法确认提交结果时维持 `RECOVERY_REQUIRED.lock`、悬空外键不上报假绿灯且不乱置空）。

---

### 模块五：全系统集成测试、债务追踪与最终验收

- `WM5-01`: 运行全部模块自动化测试 + 离线全量回归测试套件（`tests/ -m "not system and not e2e"`）。
- `WM5-02`: 在完全隔离临时目录/容器执行端到端混合灾难演练（导入、插件升级失败回滚、Schema 迁移升级、崩溃重启）。
- `WM5-03`: **经用户单独授权生产部署后**，先生成迁移前加密 `.dwrbackup` -> 仅重建 `worklog-backend` 加载 `/run/secrets/system_backup_key`（不启用 `X-Backup-Key` HTTP 传主密钥）、执行受控 `notification_logs` Schema 迁移 -> 验证 `healthy`、两份历史 `.dwrbackup`（`120354`、`121417`）兼容解密及 `test_system_e2e_live.py`。
- `WM5-04`: 全面对照 [PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)（含 Phase 0 `TD-001 ~ TD-008` 与异地延期项状态）、复检生产 28 文件 SHA-256、历史 14 条附件原样保留与 WebDAV 28/657 状态，出具最终综合验收报告。

---

## 4. 技术依赖关系图（Mermaid · 集成与验收真实前置约束）

> 说明：**独立代码准备**（如模块二 `ZipPolicy.for_plugin()` 校验适配、模块三调度重试与 TLS 开关代码）可早期并行编写；但**任何模块进入集成锁定、故障恢复与验收通过前，均受下列硬前置依赖约束**（模块二依赖模块一完成跨进程 `L0` 与 `L0-M` 门控互斥基座；模块三迁移 CLI 依赖模块一完成 `L0-M`、`MaintenanceLease`、只读密钥校验与 `SystemBackupService` `L3` 锁所有权模型）。

```mermaid
flowchart TD
    B1["已完成：Batch 1 (Settings/路径防线)"] --> B2A["已完成：Batch 2-A (safe_archive / check_strict / 单进程Gate / Secret只读密钥)"]

    B2A --> WM1["模块一（基础与核心闭环）：ImportTx + 连接安全关闭 + 跨进程L0/L0-M门控 + MaintenanceLease & L3所有权"]

    WM1 -->|"硬依赖：跨进程L0/L0-M互斥与系统备份协调"| WM2["模块二（集成与验收）：插件ZIP事务 + 全运行时/数据回滚"]
    B2A -.->|"允许并行准备：ZipPolicy.for_plugin 与卸载列表"| WM2

    WM1 -->|"硬依赖：L0-M / MaintenanceLease / 密钥读取 / 统一L3备份锁"| WM3["模块三（集成与验收）：通知可靠性 + 受控CLI Schema迁移"]
    B1 -.->|"允许并行准备：重试退避 / STARTTLS / 100条限解除"| WM3

    WM1 --> WM4["模块四：SystemInit前置快照 / Trash统一 / pull_merge暂存 / 悬空外键 / 意图先行附件删除"]
    WM3 --> WM4

    WM1 --> WM5["模块五：全系统集成测试、混合演练、(授权后)部署验证与终验矩阵"]
    WM2 --> WM5
    WM3 --> WM5
    WM4 --> WM5
```

---

## 5. 数据库 Schema 变更、共享组件与预计修改文件

- **Schema 变更**：仅模块三对 `notification_logs` 做唯一一次受控无损表重建（扩充 `event_type CHECK` + `PRAGMA user_version = 1`），遵循先导备份与前置条件检查，其余模块零 DDL 变动。
- **共享组件**：统一复用 `safe_archive.py`、`WorkspaceMaintenanceGate`（升级为方案 B 跨进程 `flock` 门控）、`SyncService._sync_lock`、`SystemBackupService`、`IntegrityService.check_strict()`、`AttachmentTxService` 与模块四收口后的 `TrashService`。
- **预计改动文件**：在原定清单基础上，明确包含 `backend/app/utils/maintenance_gate.py`（跨进程共享/排他锁）、`backend/app/database.py`（连接注册表/阻断屏障/只读启动 Schema 兼容检测）、`backend/app/cli/migrate.py`（独立受控 Schema 迁移 CLI）、`backend/app/services/attachment_tx_service.py`（附件两阶段持久化事务与启动恢复）以及禁用 `routers/backup.py` `X-Backup-Key` 头；同时新增多进程 `SIGKILL` 与跨进程 `writer_guard` 测试用例。

---

## 6. 最终综合验收标准（Exit Gate）

只有全部满足以下条款，Phase 2.1-B 方可宣布终验通过：

1. 模块一～五任务与退出标准全部达成；
2. 综合验收矩阵内 Phase 2.1-B 范围风险（`R21B-001~018`、`DEF-B2-01~09`、`R21B-NEW-1~3`、`TD-004/005/006/008`）全部达到 `VERIFIED`，范围外/资源阻塞项（`TD-001/002/003/007` 与异地备份 3 项）诚实保持 `OUT_OF_SCOPE` / `DEFERRED_WAITING_FOR_RESOURCES`，**严禁虚标为 `VERIFIED`**；
3. 全量离线测试、新增崩溃与故障注入测试及（授权后）生产只读 API/密钥兼容核验全过；
4. 生产 `worklog/`（28 文件）、14 条历史附件元数据、`live-hot-*`、WebDAV `.sync/archive/`（657 文件）全程零破坏。
