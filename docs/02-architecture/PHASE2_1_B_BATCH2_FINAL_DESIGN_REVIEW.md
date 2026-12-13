# Phase 2.1-B Batch 2 Final Design Consistency Review：最终设计一致性复核报告

**复核日期**: 2026-12-13  
**复核对象**:
1. [PHASE2_1_B_BATCH2_DESIGN.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_BATCH2_DESIGN.md)
2. [PHASE2_1_B_BATCH2_TEST_PLAN.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_BATCH2_TEST_PLAN.md)
3. [PHASE2_1_B_BATCH2_RISK_REGISTER.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_BATCH2_RISK_REGISTER.md)

**源码核对依据**: `backend/app/services/system_backup_service.py`、`backend/app/services/backup_service.py`、`backend/app/services/sync_service.py`、`backend/app/services/integrity_service.py`、`backend/app/plugins/manager.py`、`backend/app/database.py`、`backend/app/main.py`、`backend/app/utils/file_utils.py`、`sync/sync.sh`、`sync/filter-rules.txt`、`docker-compose.yml`。

---

## 1. 最终复核结论

**复核结论：`CONDITIONAL PASS`（有条件通过）**

**判定依据**：三份设计文档在总体架构、已确认的三项决策落地（Docker Secret 只读挂载、`merge` 默认 + 双确认可 undo `replace`、`data_path/import_tx/` 零 Schema 事务状态机）、独立插件安全边界及写冻结锁定等方面高度自洽且与宿主机/容器实况相符；但在与现有源码（尤其是 `sync_service.py` 锁序、`backup_service.py` `rebuild_index` 提交边界、`system_backup_service.py` 回滚参数与重启密钥可用性）交叉核对后，识别出 **4 项必须在编码实施前/实施首步一并修正的设计细化缺陷**（详见第 3、4 节）。修复这 4 项设计细节后即可安全进入 Batch 2 编码实施阶段。

---

## 2. 三份设计文档的一致性审查结果

| 交叉核对维度 | `DESIGN.md` | `RISK_REGISTER.md` | `TEST_PLAN.md` | 一致性判定 |
|---|---|---|---|---|
| **决策 1：备份密钥（只读挂载/Secret）** | §1 明确 `/run/secrets/system_backup_key` 只读读取与 Fail-Closed | `R21B-NEW-2` 对齐挂载密钥与不覆盖策略 | `KEY-01~05` 验证只读读取与不泄露/不覆盖 | ⚠️ 存在轻微缺口：密钥格式（不仅限于长度）与不可读/过宽权限测试用例未显式列入 `KEY-01~05` |
| **决策 2：`merge` / `replace` 语义** | §6 明确 `merge` 与双确认 `replace` 均留存 `undo/` | `R21B-008A` 对应对齐 | `MODE-01~02` 覆盖双方与冲突拦截 | ✅ 一致 |
| **决策 3：事务状态机与零 Schema 变更** | §5 定义 `state.json` 11 状态机与 `503` 写冻结 | `R21B-002`, `R21B-NEW-3` 对齐 | `FAULT-01~14` 覆盖全部状态 | ⚠️ 存在关键细节缺口：`rebuild_index` 已提交后回滚需显式覆盖 `worklog.db` 从 `.dwrbackup` 恢复与拆分亚步 |
| **跨 bind mount 与并发锁协调** | §2.2, §4.2 描述 `data_path/import_tx` 与 5 级锁序 | `R21B-NEW-1` 对齐 | `LOCK-01~03` 覆盖 CRUD/sync 互斥 | ⚠️ 与 `sync_service.py` 源码比对发现潜在 ABBA 锁序与未排空在途写请求问题 |
| **插件 ZIP 独立事务** | §8 独立 `ZipPolicy`、`.plugin_install.lock` 与旧版回滚重挂载 | `R21B-016A/B` 对齐 | `SEC-PLG-01~08` 覆盖全场景 | ✅ 一致 |

---

## 3. 六个重点复核项目的逐项结论

### 3.1 备份密钥（对照 `system_backup_service.py` `_resolve_backup_key` / `decrypt_system_payload`）

- **源码核实**（`backend/app/services/system_backup_service.py:70-139`）：
  - `_resolve_backup_key()` 对输入执行 `.strip()` 并校验 `len(key) >= 12`（`MIN_BACKUP_KEY_LEN`），随后 `_derive_aes_key()` 直接以 `passphrase.encode("utf-8")` 作为 `PBKDF2HMAC(SHA256, 600_000)` 的密码输入，GCM 绑定 44 字节 `HEADER_STRUCT` AAD，密文/密钥不匹配触发 `InvalidTag -> AppError("E-4005")`。
- **格式与兼容性核查结论**：
  - 宿主机 `/Users/guocq317/.config/dailyworkrecords/system-backup.key` 实测为 `43` 字节无换行 UTF-8 字符串（`0o600`），容器 `worklog-backend` 运行身份 `uid=0(root)`。
  - **审查发现（见 Defect-3）**：不能仅以 `len >= 12` 判断密钥文件有效——设计必须显式要求 UTF-8 可解码、拒绝二进制控制字符/空字节、拒绝多行/空文件内容，并要求仅剥离首尾空白/换行；同时必须在任何破坏性操作前对**现有两份归档**（`dwr-system-backup-20261213-120354-001.dwrbackup` 与 `dwr-system-backup-20261213-121417-001.dwrbackup`）同时完成纯内存只读解密验证，不可仅挑一份验证。
  - 失败时严格 fail-closed，绝不覆盖或生成新密钥。

### 3.2 事务状态机（对照 `DESIGN.md §5`、`backup_service.py` `import_zip` / `rebuild_index`）

- **逐项检查 11 状态**：`PRECHECK -> SNAPSHOT_CREATING -> SNAPSHOT_VERIFIED -> STAGING -> STAGING_VALIDATED -> COMMITTING -> POST_VALIDATING -> COMMITTED / ROLLING_BACK / ROLLED_BACK / FAILED_NEEDS_MANUAL_RECOVERY`。
- **审查发现（见 Defect-1，高优先级）**：
  1. **文件提交完成 vs SQLite 提交边界撕裂**：`DESIGN.md §5.3` 将“写 `root_path`”与“`rebuild_index()`（内部调用 `with self.db.transaction(): ...` 立即 commit SQLite）”合并在同一个 `COMMITTING` 状态内，**缺少子步骤落盘标志及明确的 DB 回滚来源说明**：
     - 情况 A（文件替换完成、DB `rebuild_index()` 尚未提交即崩溃）：此时只需用 `undo/` + 删除 `created_files` 还原 `worklog/`，`worklog.db` 仍为原状。
     - 情况 B（DB `rebuild_index()` 已提交，但在更新状态为 `COMMITTED` 前崩溃，或 `POST_VALIDATING` 失败）：**此时 `worklog.db` 已经被新数据覆盖！** `undo/` 目录只保存了 `worklog/` 业务文件而未保存 `worklog.db`；如果回滚只还原 `undo/` 再跑 `rebuild_index()`，会丢失原数据库中的 `attachments.original_name`、`created_at` 与其它非重建字段！因此**必须明确规定：当子步骤已进入 `db_rebuild_started` 时，`ROLLING_BACK` 必须从 `SNAPSHOT_VERIFIED` 的 `.dwrbackup` 提取 `db/worklog.db`（校验 `integrity_check=ok` 后清理 `-wal/-shm` 并原子替换目标 DB），再配合 `undo/` 完成幂等还原！**
     - 情况 C（容器重启回滚时密钥依赖）：如果此前某个导入允许使用仅在内存传入的 `X-Backup-Key`（且与挂载密钥不一致），崩溃重启后 `recover_on_startup()` 将无法解密 `snapshot_filename` 中的 `db/worklog.db`！因此必须明文禁止生产导入使用与服务器持久恢复密钥不一致的临时随机口令创建导入恢复点（或同时验证挂载密钥可用）。
  2. **回滚中再次崩溃幂等性**：`ROLLING_BACK` 需在 `state.json` 持久化原子亚步（`files_restored`、`db_restored`），且删除 `created_files` 使用 `missing_ok=True`、覆盖 `undo/` 使用 `atomic_write_bytes`，确保重启重入回滚 100% 幂等；若仍失败则写入 `RECOVERY_REQUIRED.lock` 永久冻结全部写 API（`503 E-5003`）。

### 3.3 并发与锁（对照 `sync_service.py`、`_exclusive_backup_lock`、`Database.write_lock`、`plugins/manager.py`）

- **源码核实**：
  - `SyncService._sync_lock`（`sync_service.py:113-165`）通过 `data_path/logs/sync.lock` 同时持进程内 `_IN_PROC_SYNC_LOCK` 与跨进程 `fcntl.flock(LOCK_EX | LOCK_NB)`，与 `worklog-sync` 容器 `sync/sync.sh` 共用同一锁文件（Phase 2.1-A 已验收）。
  - `SyncService.pull_merge()`（`sync_service.py:628, 716`）与 `resolve_conflict()`（`sync_service.py:326, 336`）的真实持锁顺序是：**先持有 `sync.lock`，再调用 `BackupService.rebuild_index()` 从而获取 `Database.write_lock`**。
  - `SystemBackupService._exclusive_backup_lock()`（`system_backup_service.py:195-218`）使用 `_GLOBAL_SYSTEM_BACKUP_LOCK` + `data/.system_backup.lock`。
  - `PluginManager`（`plugins/manager.py`）使用独立目录 `data_path/custom_plugins/`，当前确实缺少安装锁。
- **审查发现（见 Defect-2，高优先级）**：
  1. **潜在 ABBA 死锁**：`DESIGN.md §4.2` 要求 `ImportTxService` 先开 `WorkspaceMaintenanceGate`，再取 `import_tx.lock -> sync.lock -> .system_backup.lock -> db.write_lock`；若 `pull_merge()` 或 CRUD 已先获取 `sync.lock` 或正在执行中再碰写门控（阻塞等待），而 `ImportTxService` 等待它们退出，就会造成锁反转死锁！必须明确规定：`WorkspaceMaintenanceGate` 对 CRUD 与 `pull_merge` 只能做**非阻塞立即拒绝（`try_enter` 失败直接返 `409`）**，且必须记录 `active_writers` 引用计数，在 `ImportTxService` 打开写冻结后**排空在途（in-flight）写请求归零**，再开始创建系统快照与切换。
  2. **跨容器同步锁策略**：导入事务必须实际调用与 `SyncService` 相同的跨进程 `fcntl.flock(data_path/logs/sync.lock)`（绝不只依赖 Python 线程锁）。若 `sync` 容器正在执行同步占用锁，明确返回 `409 E-4007`（或释放写门控后退避，防止卡住线上同步周期）。

### 3.4 ZIP 与 `replace` 安全（对照 `backup_service.py:70-112`、`file_utils.py:33-49`）

- **复核结论**：`DESIGN.md §3`、`§6` 与 `RISK_REGISTER.md` 已全面覆盖所有 13 类路径穿越向量（取消 `lstrip("/")`、Windows 盘符/反斜杠、UNC、控制字符、symlink `external_attr` + 父目录 `lstat`、NFC/casefold、文件-目录碰撞）、ZIP 炸弹流式限额（256MB 上传/64MB 单文件/512MB 总量/10,000 条/100:1 压缩比/60s 超时）、异常结构（加密/不支持算法/空包/CRC 损坏），以及 `merge` / 双确认 `replace` + `undo/removed/` 全量可逆语义。
- **细节校准**：明确 `BackupService.export_zip` 在 `merge` / `replace` 前导出的 ZIP 均按 `safe_archive` 同标准校验，禁止将旧 `.sync` 或 `.tmp` 元数据注入工作区。

### 3.5 数据完整性与历史异常（对照 `integrity_service.py`、`backup_service.py:490-518`）

- **复核结论**：
  - `DESIGN.md §7` 定义的 `IntegrityService.check_strict()` 已覆盖 SQLite `integrity_check`、`foreign_key_check`、Markdown Frontmatter 必填字段（不再吞异常返 200）、MD<->DB 1:1 双向一致、附件文件物理存在与引用闭环、清单哈希比对与 FTS5 计数校验；任一失败触发自动回滚。
  - **历史异常约束确认**：对生产库既有 14 条 `attachments` 记录的 `original_name`（退化为 UUID）与 `created_at`（`2026-12-13T11:41:49+08:00`）异常，Batch 2 设计仅保护导入期间**未改动附件**不因 `rebuild_index` 再次丢失原名，**绝不推断、猜测或篡改上述 14 条既有历史异常记录**。

### 3.6 测试方案（对照 `PHASE2_1_B_BATCH2_TEST_PLAN.md`）

- **覆盖性核查结论**：
  - `SEC-ZIP-01~14`、`MODE-01~02`、`LOCK-01~03`、`SEC-PLG-01~08` 覆盖全面且严格隔离在 `tmp_path`。
  - **两项待补强测试缺口（见 Defect-3 & Defect-4）**：
    1. `KEY-01~05` 尚未显式包含：**密钥文件不可读（`chmod 0o000` / `PermissionError`）**、**密钥路径为目录或异常 symlink**、**过宽权限警告（`0o644`）** 以及 **同时验证全量存量归档兼容性**。
    2. `FAULT-08` 将文件与 DB 写入视作单一 `COMMITTING` 崩溃点，需拆分为 **`FAULT-08A`（文件写完、DB 未提交即崩溃重启）** 与 **`FAULT-08B`（文件与 DB 均提交完成、状态尚未更新至 `COMMITTED` 即崩溃重启——校验原 DB `attachments.original_name` 也随快照回滚）**。

---

## 4. 必须在 Batch 2 实施前解决的设计缺陷

| 缺陷编号 | 风险等级 | 问题位置 | 具体缺陷描述 | 实施前必须落实的修正要求 |
|---|---|---|---|---|
| **DEF-B2-01** | **P0** | `DESIGN.md §5.3, §5.4`<br>`system_backup_service.py:760` | `undo/` 不包含 `worklog.db`；若在 `rebuild_index()` 提交后崩溃或 `POST_VALIDATING` 失败，仅回滚 `undo/` 会导致 DB 与文件撕裂或丢失原 `original_name`。此外，调用 `restore_system_backup` 还原原工作区时，需说明如何合法绕过 `require_same_workspace=False` 对当前 `settings.root_path/data_path` 的保护校验而不破坏 Batch 1 测试护栏。 | 1. 明确 `ROLLING_BACK` 记录 `db_restored` 亚步：一旦已进入 DB 重建即从已验证的 `.dwrbackup` 提取 `db/worklog.db` 并清 `-wal/-shm` 原子还原。<br>2. 强制重启恢复场景依赖服务器挂载 `/run/secrets/system_backup_key`（禁止用一次性随机 header 口令作唯一加密源）。<br>3. 明确内部受信任回滚传递 `allow_production_overwrite=True` 仅在 `ImportTxService` 持有效 `state.json` 时使用，HTTP 恢复入口保持禁止直传该标志，且 Batch 1 对测试态 `<repo>/worklog`/`<repo>/data` 的物理拦截永不放开。 |
| **DEF-B2-02** | **P1** | `DESIGN.md §4.2`<br>`sync_service.py:113, 628` | `WorkspaceMaintenanceGate` 缺少“在途写请求排空（active writers drain）”机制；且 `pull_merge()` 在 `sync.lock` 内调 `rebuild_index()`，若写门控使用阻塞等待可能引发 ABBA 死锁。 | 明确 `WorkspaceMaintenanceGate` 采用“写入侧非阻塞快失败（`try_enter` 冲突立即 `409`）+ 维护侧开启开关并等待 `active_writers == 0` 排空”模式，且所有写入/同步入口在获取 `sync.lock` 与 `db.write_lock` **之前** 先进入门控。 |
| **DEF-B2-03** | **P1** | `DESIGN.md §1`<br>`TEST_PLAN.md §1` (`KEY-01~05`) | 1. 未对 43-byte 密钥文件约定 UTF-8/不可含控制符/拒绝二进制或损坏内容等格式校检。<br>2. `KEY-01~05` 缺少密钥文件不可读（`PermissionError`）、非普通文件、过宽权限（`0o644`）告警用例；且兼容性验证需明确对**所有现存 `.dwrbackup` 逐一验证**（空目录时跳过）。 | 在实施 `SystemBackupService` 密钥文件加载器时强制验证：普通文件（或合法 Docker secret 绑定）、UTF-8 可解码、不含控制字符/空字节、`strip()` 后 `>= 12` 字符、权限过宽记录告警；补齐 `KEY-06/07` 负向测试用例。 |
| **DEF-B2-04** | **P1** | `TEST_PLAN.md §4` (`FAULT-08`) | `FAULT-08` 未区分“文件改完但 DB 未提交”与“文件与 DB 均提交但状态未落盘”两个不同恢复路径。 | 实施 `tests/test_zip_import_and_plugin_security.py` 时拆分为 `FAULT-08A`（验证 `undo/` 还原 + 原 DB 未损）与 `FAULT-08B`（验证从 `.dwrbackup` 连同 DB 一起回滚并保住未修改前附件 `original_name`）。 |

---

## 5. 可以留到实施阶段验证的问题

1. **Docker Compose `secrets.file` 在 macOS Docker Desktop 上的展开与挂载权限**：待 Batch 2 实施并授权重建 `backend` 容器时，实测 Compose 对 `${HOME}/.config/dailyworkrecords/system-backup.key` 或环境变量路径挂载 `/run/secrets/system_backup_key` 的可读性及对现有 `120354`、`121417` 两份 `.dwrbackup` 的纯内存只读解密验证结果。
2. **大附件/多文件包提交期耗时与前端上传超时匹配**：待实施中采用 `64KB` 分块流式上传、预检和同区 `atomic_write_bytes` 实测吞吐耗时。
3. **`docker-compose.yml` 与 `frontend/js/pages/settings.js` 的最终联动联调**：含 `merge`/`replace` UI 确认流程及 `503 E-5003` 恢复锁定提示展示。

---

## 6. 复核期间环境与数据只读核验声明

本次复核仅新增本评审报告 [PHASE2_1_B_BATCH2_FINAL_DESIGN_REVIEW.md](file:///Users/guocq317/Downloads/DailyWorkRecords/docs/02-architecture/PHASE2_1_B_BATCH2_FINAL_DESIGN_REVIEW.md)，未对源码、配置、测试、容器、`./worklog/`、`./data/worklog.db` 或 WebDAV 做任何修改；已停止并等待用户决定是否按第 4 节修正意见授权启动 **Batch 2 代码实施**。
