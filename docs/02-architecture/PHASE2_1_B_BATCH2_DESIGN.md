# Phase 2.1-B Batch 2 Design：ZIP 导入、恢复与插件安装安全加固方案（定稿）

**修订日期**: 2026-12-13  
**状态**: 三项架构决策已由用户确认，本方案为 Batch 2 实施依据；当前未改动任何代码与配置。

---

## 0. 已确认的三项核心决策

| 决策域 | 选定方案 | 核心约束与落地策略 |
|---|---|---|
| **1. 备份密钥策略** | **方案 B：Docker Secret / 只读文件挂载** | 禁止写入镜像、Git、普通环境变量或 `./data/`；优先复用现有宿主机密钥文件，绝不自动生成或覆盖现有密钥。 |
| **2. ZIP 导入语义** | **方案 A：默认 `merge`，显式支持 `replace`** | `replace` 必须由用户显式确认；无论 `merge` 还是 `replace`，全部被替换或移出的文件均进入事务 `undo/` 并受前置系统恢复点保护。 |
| **3. 事务状态持久化** | **方案 A：`data_path/import_tx/<tx_id>/state.json`** | 不修改 SQLite Schema，零数据库迁移风险；配套只读结构化日志与锁文件。 |

---

## 1. 备份密钥安全读取与兼容性方案（只读核验落实）

### 1.1 宿主机与容器环境实测事实（只读检查，未输出密钥明文）

- **宿主机密钥文件**：`/Users/guocq317/.config/dailyworkrecords/system-backup.key`
  - 父目录权限：`0o700`（`drwx------`）
  - 文件权限：`0o600`（`-rw-------`）
  - 文件大小与格式：`43` bytes，无末尾换行符（`raw_len == stripped_len == 43`），满足 `MIN_BACKUP_KEY_LEN = 12` 校验要求。
- **容器运行时权限**：
  - `worklog-backend` 容器当前以 `uid=0(root) gid=0(root)` 运行。
  - `/app/worklog` 与 `/app/data` 宿主权限为 `drwxr-xr-x`。

### 1.2 容器挂载与读取设计（仅设计与规划，未修改配置）

1. **Docker Compose 挂载方案**（二选一等价机制，推荐 Docker Compose `secrets:`）：
   - 在 `docker-compose.yml` 顶层定义 file-based secret：
     - `secrets.system_backup_key.file`: `${WORKLOG_BACKUP_KEY_FILE_HOST:-~/.config/dailyworkrecords/system-backup.key}`
     - `backend` 服务挂载至标准只读路径 `/run/secrets/system_backup_key`（Docker 默认只读挂载，不进入镜像层、不出现在 `docker inspect` 环境变量列表中，不触发普通环境变量泄露）。
   - 同时支持配置项 `WORKLOG_BACKUP_KEY_FILE`（默认探测 `/run/secrets/system_backup_key`），**仅容器内按只读打开**。
2. **密钥解析优先级（`_resolve_backup_key` 扩展）**：
   1) 调用方显式传入的 `X-Backup-Key`（如有，仍可用于单次自定义验证/手工下载恢复）。
   2) 只读密钥文件：`WORKLOG_BACKUP_KEY_FILE` 指向路径（默认 `/run/secrets/system_backup_key`）。
   3) 兼容遗留测试/本地隔离环境：`WORKLOG_BACKUP_KEY` 环境变量（生产 Compose 禁止设置明文普通环境变量）。
   - 任何情况下**绝对禁止**当密钥缺失时在程序内生成随机新密钥或创建空文件覆盖既有密钥。
   - 对密钥文件读取前校验：必须存在、为普通文件（非 symlink 或确认安全路径）、去除换行后长度 `>= 12` 字节；若文件权限在容器内/宿主机非 `0o400/0o440/0o600` 则记录安全告警日志（绝不打印密钥内容）。
3. **非 root 兼容注意事项**：
   - 当前容器运行用户 `uid=0(root)` 可直接读取 `0o600` 只读挂载或 Docker secret 文件；若未来加固容器为非 root 用户，需在 Compose `secrets:` 声明目标 `uid`/`gid`/`mode: 0400`，否则在 macOS VirtioFS 上 `0o600` 宿主机文件会拒绝非匹配 UID 读取。
4. **现有备份密钥兼容性验证方案（Fail-Closed 前置验证）**：
   - 部署后运维验收及事务启动校验时，使用挂载的 `/run/secrets/system_backup_key` 对 `./data/backups/system/` 现有最新 `.dwrbackup`（如 `dwr-system-backup-20261213-121417-001.dwrbackup`）执行**纯内存只读解密与清单验证**（`SystemBackupService.inspect_system_backup`，不落地任何文件）。
   - 若解密失败（`E-4005`），说明挂载密钥与历史归档密钥不一致，**立即禁止自动覆盖密钥，拒绝依赖该密钥的导入事务并告警**。

---

## 2. 总体架构与跨挂载边界约束

### 2.1 方案选型结论

对比直接覆盖（无快照回滚）、同目录切换（跨 Docker bind mount 报 `EXDEV`）与分级事务架构后，采用 **“Staging 在 `data_path/import_tx/` + 加密恢复点前置门禁 + 目标挂载点 `.tmp.*` 原子替换 + `undo/` 快速回滚 + 11 状态机”**。

### 2.2 Staging 位置与跨文件系统（Bind Mount / `os.replace`）分析

| 路径 | 宿主机来源 | 容器内挂载点 | 文件系统/同步特征 |
|---|---|---|---|
| `data_path` | `./data` | `/app/data` | 独立 bind mount；存放 `worklog.db`、`backups/system/`、**`import_tx/`** |
| `root_path` | `./worklog` | `/app/worklog` | 独立 bind mount；受 `worklog-sync` (`sync/filter-rules.txt`) 只读监控 |

**关键工程约束与解法**：

1. **为什么 Staging 与事务目录必须放在 `data_path/import_tx/<tx_id>/`**：
   - `sync/filter-rules.txt` 仅豁免 `*.tmp`、`*.tmp.*`、`*.conflict-*`、`.sync/**`；若将未完成解压包放入 `worklog/`，不仅可能绕过统计基线（导致 `sync.sh` 文件计数失真并在清理后触发异常收缩熔断），还可能干扰 `IntegrityService` 与 `rebuild_index`。
   - 将 `staging/`、`manifest.json`、`state.json`、`undo/` 全部收拢在 `data_path/import_tx/<tx_id>/`，与业务 Markdown 完全物理隔离。
2. **为什么不能对 `staging/file` -> `root_path/file` 直接执行 `os.replace()`**：
   - 在 `worklog-backend` 容器中 `/app/data` 与 `/app/worklog` 属于两个独立 Docker bind mount，跨挂载执行 `os.replace()` 会触发 `OSError: [Errno 18] Invalid cross-device link (EXDEV)`。
3. **跨挂载点安全替换做法**：
   - `COMMITTING` 阶段先在同源复制原文件到 `data_path/import_tx/<tx_id>/undo/` 留底；
   - 再调用 `atomic_write_bytes(target_in_root, staged_bytes)`：该函数在 `target_in_root.parent`（**严格处于 `/app/worklog` 同一挂载文件系统内**）生成 `.name.tmp.<pid>.<hex>`，执行 `flush + os.fsync`，然后在**同一挂载点内**调用 `os.replace(tmp_path, target_in_root)`，既消除 `EXDEV`，又使写入过程中的临时文件名天然符合 `sync/filter-rules.txt` 的 `*.tmp.*` 忽略规则。

---

## 3. ZIP 安全校验流水线（`backend/app/utils/safe_archive.py`）

构建独立、只读预检与流式限额解压工具，分别向 Worklog 导入与插件安装提供独立 `ZipPolicy`。

### 3.1 `ZipPolicy` 限额对比

| 安全指标 | Worklog ZIP 策略 | Plugin ZIP 独立策略 | 实施手段 |
|---|---|---|---|
| 上传压缩包大小 | `256 MiB` | `5 MiB` | Router 分块流式读取计数，超限立刻 `413` |
| 单文件真实解压字节 | `64 MiB` | `10 MiB` | `64KB` 分块读取实际流出字节（**禁止用 `zf.read()`**） |
| 全包真实解压总量 | `512 MiB` | `32 MiB` | 全局字节累加，不信任伪造的 `info.file_size` |
| 条目数限制 | `10,000` 条（且至少 `1` 个有效内容文件） | `300` 条 | 含空包（0 有效业务文件）拦截，防止清库 |
| 最大压缩比 | `100 : 1` | `50 : 1` | 实际读取 `>= 64KB` 时检 `actual / max(compress_size, 1)` |
| 路径/文件名长度 | 相对路径 UTF-8 `<= 512B`；单段 `<= 200B` | 同左，目录深度 `<= 12` | UTF-8 字节长检查 |
| 解压耗时限制 | `60s` 检查点预算 | `15s` 检查点预算 | 循环内 `time.monotonic()` 校验 |
| 压缩算法与加密 | 仅允许 `{ZIP_STORED(0), ZIP_DEFLATED(8)}`；拦截 `flag_bits & 0x1` | 同左 | 加密/不支持算法统一转 `400 E-4004`，绝不抛 500 |
| 嵌套归档 | 仅 `attachments/` 允许 `.zip` 作为普通附件存放，**不自动解压**；`md` 目录禁放 `.zip` | **拒绝内嵌 `.zip/.tar/.gz/.whl` 压缩包** | 成员后缀核验 |

### 3.2 路径规范化与结构安全校验

1. **禁止 `lstrip("/")` 放行**：原始成员名以 `/`、`\` 开头（含 UNC `\\server\share`）或匹配 Windows 盘符 `^[A-Za-z]:` 直接 `400 E-4003`。
2. **反斜杠、控制字符与非法段**：拒绝 `\x00`、ASCII 控制字符、URL 编码穿越（检查原始与 `unquote` 不可包含 `..` 或控制符）、任意 `""` / `"."` / `".."` 段，以及 `.sync/**` / `.tmp` / `.conflict-` 系统保留前缀/文件名。
3. **符号链接与父目录 TOCTOU 防护**：
   - 从 `info.external_attr >> 16` 提取 POSIX st_mode，非 `0` 时拒绝 `S_ISLNK`、FIFO、字符/块设备、Socket。
   - 写出到 staging 与落盘目标前，遍历父目录链确认无已存在的符号链接，并拒绝向 symlink 写文件。
4. **Unicode NFC、大小写冲突与文件-目录名碰撞**：
   - 将相对路径按 `unicodedata.normalize("NFC", rel)` 规范化，按 `norm.casefold()` 判重，拒绝大小写冲突与 NFC/NFD 同名冲突（保护 APFS 与 Docker VirtioFS）。
   - 预先构建 `seen_files` 与 `seen_parent_dirs`（及显式目录），强制 `seen_files & seen_parent_dirs == set()`，杜绝 `a` 与 `a/b.md` 冲突引发半成品崩溃。
5. **真实 CRC 与大小一致性校验**：分块读取至 EOF，确保底层 Python `zipfile` 完整校验 CRC-32 并核对实际读取字节数等于 `info.file_size`。

---

## 4. 前置系统备份、Fail-Closed 门禁与并发锁协调

### 4.1 强制前置加密恢复点（Fail-Closed）

`import_zip` 与 `restore_local_backup` 在进入 `STAGING` 修改任何生产资产之前，必须顺序通过：

1. **磁盘空间门禁**：核查 `data_path` 与 `root_path` 剩余可用空间满足：
   `free_bytes >= current_worklog_bytes * 2 + current_db_bytes * 3 + max_staged_bytes + 256 MiB`。空间不足直接 `507 / 400 E-4008`。
2. **密钥与锁准备**：通过 `/run/secrets/system_backup_key`（或显式传入）读取密钥；无有效密钥直接 `400 E-4006` Fail-Closed。
3. **加密恢复点生成与自检**：调用 `SystemBackupService.create_system_backup()` 生成 `.dwrbackup`（涵盖 SQLite 在线快照、`worklog/`、`plugins_data/`、`custom_plugins/`、`manifest.json`）并完成自检解压与 SQLite `integrity_check=ok`。任一步失败立即中止，**绝不降级继续导入**。

### 4.2 严格无死锁并发锁层级（Worklog 导入 vs CRUD vs Sync vs 其他恢复）

SQLite 与文件系统无法跨资源共享同一锁，必须按以下**全局唯一严格升序**获取锁（绝不逆序获取，彻底避免死锁）：

1. **进程内写冻结门控（`WorkspaceMaintenanceGate`）**：在 `SNAPSHOT_CREATING`、`COMMITTING`、`POST_VALIDATING`、`ROLLING_BACK` 期间阻断所有普通业务 CRUD（Records/Tasks/Projects/Problems/Knowledge/Reports/Attachments/Trash/Settings 写入）与并发 `pull_merge`、`system_initialize`，立即返回 `409 Conflict (E-4007)`，保证导入前系统备份与随后切换处于同一时间点（允许前端查询进度与只读健康检查）。
2. **导入事务排他锁（`data_path/import_tx/.import_tx.lock`）**：进程内 `threading.Lock` + 跨进程 `fcntl.flock(LOCK_EX | LOCK_NB)`，拒绝同时发起两个 `import_zip` / `restore_local_backup` / `restore_system_backup`。
3. **跨容器同步互斥锁（`data_path/logs/sync.lock`）**：与 Phase 2.1-A 已验收的 `worklog-sync/sync.sh` 及 `SyncService.pull_merge` 共用同一文件锁；若 `sync` 正在执行则短暂等待或返回 `409 E-3004`，确保提交期间 `worklog-sync` 既不计数也不上传半写入目录。
4. **系统备份锁（`data_path/.system_backup.lock`）**：生成恢复点期间由 `SystemBackupService` 持有。
5. **数据库写锁（`Database.write_lock`）**：提交期执行 `rebuild_index` 时持有。

---

## 5. 可恢复事务状态机与崩溃恢复架构

### 5.1 为什么必须使用事务状态机

SQLite `BEGIN IMMEDIATE` 只能保障 `.db` 内部的 ACID，无法回滚已经覆写或删除的 `./worklog/*.md` 与 `./worklog/attachments/*`。因此必须以“持久化事务状态文件 + 加密系统恢复点 + `undo/` 反向操作集 + 启动自愈”构成跨资源 Saga 状态机。

### 5.2 状态文件结构（`data_path/import_tx/`）

- `data_path/import_tx/active_tx.json`：指向当前活跃 `tx_id`（通过临时文件 `fsync + os.replace` 原子更新）。
- `data_path/import_tx/<tx_id>/state.json`：记录 `tx_id`, `mode` (`merge`/`replace`), `state`, `snapshot_filename`, `created_at`, `updated_at`, `error`, `created_files[]`, `overwritten_files[]`, `removed_files[]`, `completed_steps[]`。
- `data_path/import_tx/RECOVERY_REQUIRED.lock`：当自动回滚二次失败进入 `FAILED_NEEDS_MANUAL_RECOVERY` 时写入，持久化保留失败事务 ID 与推荐恢复 `.dwrbackup` 文件名。

### 5.3 11 状态迁移规则

| 状态 | 允许操作 | 下一正常状态 | 失败/崩溃处理 |
|---|---|---|---|
| `PRECHECK` | Batch 1 路径校验、空间/密钥检查、抢占全局锁 | `SNAPSHOT_CREATING` | 未修改数据，清理锁与空事务目录 |
| `SNAPSHOT_CREATING` | 持久化预记快照计划，调用 `SystemBackupService` 创建备份 | `SNAPSHOT_VERIFIED` | 未动生产目录，清理残留半备份，退出报错 |
| `SNAPSHOT_VERIFIED` | 已验证 `.dwrbackup` 完整可用，记录确切 `snapshot_filename` | `STAGING` | 保留有效恢复点，零修改直接退出 |
| `STAGING` | 按 `ZipPolicy` 分块流式解压至 `<tx>/staging/` | `STAGING_VALIDATED` | 清理 `staging/`，标 `ROLLED_BACK` |
| `STAGING_VALIDATED` | 解析待导入 MD Frontmatter、附件引用、模式语义校验，生成 `manifest.json` 与差异清单 | `COMMITTING` | 清理 `staging/`，标 `ROLLED_BACK` |
| `COMMITTING` | 按差异清单先备份被覆盖/待清理文件至 `undo/`，用 `atomic_write_bytes` 同文件系统写 `root_path`，随后执行 `rebuild_index()`（保留未变更附件原元数据） | `POST_VALIDATING` | **立即转 `ROLLING_BACK`** |
| `POST_VALIDATING` | 调用 `IntegrityService.check_strict()` 验证 DB、MD、附件、FTS5 与哈希清单 | `COMMITTED` | **验证不通过 -> 立即转 `ROLLING_BACK`** |
| `COMMITTED` | 原子删除 `active_tx.json`、清理 `staging/` 与 `undo/`，**保留前置 `.dwrbackup`** | 终态 | 幂等清理临时目录，绝不重复提交 |
| `ROLLING_BACK` | 幂等反向还原：`undo/` 覆盖还原 + 删除 `created_files`；若磁盘/DB 出现缺损则由受信任内部上下文从 `snapshot_filename` 恢复工作区与 DB | `ROLLED_BACK` / `FAILED_NEEDS_MANUAL_RECOVERY` | 二次异常 -> `FAILED_NEEDS_MANUAL_RECOVERY` |
| `ROLLED_BACK` | 清理 `active_tx.json` 与 `staging/`，`IntegrityService` 复检原态正常后释放锁 | 终态 | 幂等完成收尾，绝不重复回滚 |
| `FAILED_NEEDS_MANUAL_RECOVERY` | 写入 `RECOVERY_REQUIRED.lock`，输出 CRITICAL 日志（含 `.dwrbackup` 文件名，不含密钥） | 人工恢复后解除 | **永久冻结全部写入操作**直到完成人工恢复与完整性核验 |

### 5.4 容器重启自动恢复与写操作冻结机制

1. **容器启动自愈（`main.py` `lifespan` 启动阶段）**：
   - 在挂载完路由与启动后台 `_scheduler_loop()` **之前**同步调用 `ImportTxService.recover_on_startup()`。
   - 若存在 `RECOVERY_REQUIRED.lock` 或 `state == FAILED_NEEDS_MANUAL_RECOVERY`：维持全局写冻结态。
   - 若 `active_tx.json` 处于 `COMMITTING`、`POST_VALIDATING`、`ROLLING_BACK`：直接按 `state.json` 幂等完成回滚（先用 `undo/`；若已损毁或不完整且密钥可用，则从已验证的 `snapshot_filename` 全量还原隔离/原工作区与 SQLite 并执行 `PRAGMA integrity_check`），成功后切换为 `ROLLED_BACK` 并清理 `active_tx.json`；若失败则落入 `FAILED_NEEDS_MANUAL_RECOVERY`。
   - 若处于 `STAGING`、`STAGING_VALIDATED`、`SNAPSHOT_CREATING`、`SNAPSHOT_VERIFIED`：生产目录尚未写入，直接安全清理 `staging/` 与 `active_tx.json`（保留已验证 `.dwrbackup`）并标记 `ROLLED_BACK`。
   - 若处于 `COMMITTED` 或 `ROLLED_BACK`：仅清理遗留 `active_tx.json` / 临时目录，不重放。
2. **恢复失败阻止正常写操作机制**：
   - FastAPI 写请求守卫中间件（及 `Database.transaction()` 二级防线）在收到 `POST/PUT/PATCH/DELETE`（`/api/v1/auth/*` 与明确人工恢复校验端点除外）时检查 `RECOVERY_REQUIRED.lock`：
   - 存在即刻返回 **HTTP `503 Service Unavailable`（`E-5003`）**，防止用户在损坏半成品上继续写入笔记或同步，直到管理员按 `SYSTEM_RESTORE_RUNBOOK.md` 从 `snapshot_filename` 恢复并通过 `POST /api/v1/system/recovery/unlock`（强制复验 `IntegrityService.check_strict()` 全绿后才准解除锁定）。

---

## 6. `merge` 与 `replace` 语义及冲突处理规则

| 维度 | `mode = "merge"`（默认） | `mode = "replace"`（显式可选） |
|---|---|---|
| **用户确认** | 需前端输入 `RESTORE` 确认（+ 可选预览 diff 摘要） | **双重强确认**：API 必须显式传入 `mode="replace"` 且 `confirm_replace=true`；前端要求明确提示“将清理压缩包外多余业务文件并全部可 undo/快照恢复” |
| **同路径既有文件** | 备份旧文件至 `undo/` 后由 staging 新内容覆盖 | 备份旧文件至 `undo/` 后由 staging 新内容覆盖 |
| **包外既有业务文件** | **保留**在生产 `worklog/`，写入前检查与待导入记录是否存在 **同 `id` 不同 `file_path`**（存在同 ID 跨路径冲突则拒绝并在 `STAGING_VALIDATED` 报错 `409 E-4009`） | **先全量备份至 `undo/removed/`**，再从 `root_path` 移出包外业务文件，消除历史孤儿残留 |
| **系统保留文件** | 不触碰 `.sync/` 与 `.DS_Store` | 同左 |
| **附件 `original_name` 保护** | 读取快照 SQLite 中未变更附件的 `original_name` / `created_at`，避免 `rebuild_index` 将未更换附件覆盖为 UUID；失败回滚可直接恢复原 DB | 同左 |

---

## 7. 导入后完整性验证（`IntegrityService.check_strict`）

在 `POST_VALIDATING` 阶段依次核对（**任一项失败直接阻断提交并触发 `ROLLING_BACK`**）：

1. SQLite `PRAGMA integrity_check == "ok"` 与 `PRAGMA foreign_key_check == []`。
2. 全量工作区非 `.tmp`/`.conflict-` Markdown 均可解析且 Frontmatter 必填字段（`id`, `type`, `title`/`name`, `created_at`/`updated_at`）齐全——彻底禁止 `rebuild_index` 吞掉解析异常后返回 `200`。
3. 磁盘 Markdown 与 SQLite 记录 1:1 双向一致（`missing_files_in_disk == []`、`unindexed_files_in_disk == []`、`broken_relations == []`、无重复 `id`）。
4. 数据库 `attachments` 每行对应物理文件存在且非空；Markdown 正文/Frontmatter 引用的附件文件存在且无断链。
5. 提交后磁盘全部写入文件 SHA-256 与 `<tx>/manifest.json` 完全匹配。
6. FTS5 五张虚表行数与主表未删除记录一致且抽样检索正常。

---

## 8. 插件 ZIP 独立安全事务与失败回滚策略

`PluginManager.install_zip` **完全独立**，不复用 `ImportTxService` 或 `SystemBackupService`：

1. **独立并发锁**：`custom_plugins/.plugin_install.lock`（`fcntl.flock`）+ 实例 `threading.Lock`，冲突返回 `409 Conflict`。
2. **独立 staging 与校验**：使用 `ZipPolicy.for_plugin()` 解压至 `custom_plugins/.tx-<plugin_id>-<uuid>`；校验 `plugin.json`（含必填 `id`, `name`, `version`, `entry` 存在性且不越界），**绝不修改现存插件**。
3. **安全升级与回滚流程（`overwrite=True`）**：
   - 阶段 A（内存卸载）：移除旧插件路由 `_remove_plugin_routes`、定时任务与 `sys.modules[module_name]` 缓存（保留旧 `plugins_data/<plugin_id>` 不删）。
   - 阶段 B（原子双阶段切换）：将旧 `custom_plugins/<plugin_id>` 原子重命名为 `custom_plugins/.backup-<plugin_id>-<tx>`（而非先 `rmtree` 删除！）；再将 `.tx-<plugin_id>-<uuid>` 重命名为 `custom_plugins/<plugin_id>`。
   - 阶段 C（热加载与失败回滚）：调用 `mount_single_plugin(plugin_id)`。若挂载/依赖导入/路由注册抛出任何异常：**立即卸除失败路由与 `sys.modules` 残留 -> 移除损坏的新 `<plugin_id>` -> 将 `.backup-<plugin_id>-<tx>` 移回原名 -> 重新 `mount_single_plugin(plugin_id)` 恢复原可用版本与路由** -> 返回明确 `400/500` 错误（不再仅记 `load_error` 却返回 201 OK！）。
   - 阶段 D：挂载成功后清理 `.backup-<plugin_id>-<tx>` 与临时锁，并返回插件元数据。

---

## 9. 与 Batch 1 兼容性及拟修改清单（当前未实施）

- **Batch 1 兼容**：继续强制调用 `assert_safe_workspace_target`，测试态下阻断任何针对生产目录的写操作；内部自动回滚恢复仅作用于经过事务持久化授权的当前工作区（测试期工作区仍在 `tmp_path` 内）。
- **无 SQLite Schema 变更**：完全遵守决策 3（方案 A），事务状态全部通过 `data_path/import_tx/` 原子 JSON 持久化。
- **拟新增/修改文件（待后续授权实施）**：
  - 新增：`backend/app/utils/safe_archive.py`、`backend/app/services/import_tx_service.py`、`tests/test_zip_import_and_plugin_security.py`
  - 修改：`backend/app/services/system_backup_service.py`（密钥文件读取支持 `/run/secrets/system_backup_key`）、`backend/app/services/backup_service.py`、`backend/app/services/integrity_service.py`、`backend/app/routers/backup.py`、`backend/app/plugins/manager.py`、`backend/app/main.py`、`docker-compose.yml`（补充 secret/只读密钥文件挂载）、`frontend/js/pages/settings.js`（支持 `merge`/`replace` 选择与明确确认提示）。
