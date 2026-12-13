# Phase 2.1-B Batch 2 Precheck：ZIP 导入、恢复与插件安装安全审计

**审计日期**: 2026-12-13  
**授权范围**: Strictly Read-Only（只读预检与方案设计，未修改任何源码、配置、测试、容器或生产数据）。  
**核查范围**: `R21B-002`、`R21B-003`、`R21B-008`、`R21B-016` 及相关调用链、ZIP 安全边界、回滚能力与生产基线状态。

---

## 1. 完整调用链审计

### 1.1 `import_zip` 调用链

```
前端 #set-zip-import (frontend/js/pages/settings.js:1453-1472)
  └─ confirmDialog(requireWord="RESTORE") -> api.upload("/backup/import", fd)
       └─ POST /api/v1/backup/import (backend/app/routers/backup.py:36-47)
            ├─ data = await file.read()  [整包一次性读入内存，无大小预检]
            └─ BackupService.import_zip(data, target_worklog_dir=settings.root_path)
                 [backend/app/services/backup_service.py:70-112]
                 1. assert_safe_workspace_target(...)             [Batch 1 已接入路径护栏]
                 2. zipfile.ZipFile(io.BytesIO(data), "r")        [解析 Central Directory]
                 3. ensure_worklog_dirs(root)                     [★写目录：若缺失则创建标准子目录]
                 4. for info in zf.infolist():                    [无压缩包前校验、无 staging、无前置系统备份]
                      - safe_join(root, name)
                      - atomic_write_bytes(target, zf.read(info)) [★写磁盘：逐个直接覆盖生产文件，一次性读取条目]
                 5. self.rebuild_index()                          [backup_service.py:114-565]
                      - self.db.init_schema()                     [★写 DB]
                      - with self.db.transaction(): DELETE 19 张索引/业务表并按磁盘 Markdown 重建
                                                                  [★写 DB；注意 attachments 历史 original_name 无法从磁盘恢复]
                 6. 返回 {"extracted_files": extracted, "rebuild": rebuild_stats}
```

#### 逐步状态与可回滚性分析

| 步骤 | 写文件 | 写 DB | 可能异常点 | 异常后已写操作能否撤销 | 是否存在吞异常/误报成功 |
|---|---|---|---|---|---|
| 1. `file.read()` / `ZipFile(...)` | 否 | 否 | OOM、`BadZipFile` | 无写操作 | 否（抛 400 E-4004） |
| 2. 循环内 `zf.read(info)` + `atomic_write_bytes` | **是**（直接覆写 `./worklog/`） | 否 | 中途第 N 个文件 CRC 错、不支持压缩算法(`NotImplementedError`)、加密 ZIP(`RuntimeError`)、文件与目录冲突(`IsADirectoryError`/`NotADirectoryError`)、磁盘满(`E-5001`)、进程崩溃 | **不能撤销**：前 1..N-1 个文件已覆写生产文件，且无导入前快照 | 否（抛异常中断，但磁盘留半成品状态） |
| 3. `rebuild_index()` DELETE + INSERT | 否 | **是**（清空并重建 19 张表） | `_safe_read()` 遇到损坏 Frontmatter；DB 约束错误；中途崩溃 | SQLite 事务本身可回滚 DB，但 **第 2 步已写入的磁盘文件完全无法回滚**，导致 DB（旧）与磁盘（新）撕裂 | **是**：`_safe_read()` 捕获解析异常写入 `errors[]`，仍返回 HTTP 200；且 `IntegrityService.check()` 未在末尾阻断执行 |
| 4. 完成返回 | 否 | 已提交 | 未清理旧遗留文件（`merge` 覆盖语义未在结构层面区分）；`IntegrityService.check()` 未执行 | — | 若包内存在孤立/损坏引用或未清理旧数据，仍返回 `200 ok` |

---

### 1.2 `restore_local_backup` 调用链

```
前端 [data-restore-archive] (frontend/js/pages/settings.js:1572-1598)
  └─ confirmDialog(requireWord="RESTORE") -> api.post(`/backup/archives/${filename}/restore`)
       └─ POST /api/v1/backup/archives/{filename}/restore (backend/app/routers/backup.py:113-125)
            └─ BackupService.restore_local_backup(filename, target_worklog_dir=settings.root_path)
                 [backend/app/services/backup_service.py:703-723]
                 1. assert_safe_workspace_target(..., require_explicit_target=True) [Batch 1 已加固]
                 2. read_local_backup(filename) -> safe_join(data/backups, filename)
                 3. 委托调用 self.import_zip(data, target_worklog_dir=eff_wl)
```

**现状评估**：
- 已兼容 Batch 1 `assert_safe_workspace_target`，拒绝缺省或错配目标路径。
- 因为直接复用 `import_zip()`，**完全继承 `import_zip` 的全部安全与一致性缺口**：恢复前未创建加密系统还原点、直接边解压边覆写 `worklog/`、无 ZIP 炸弹/symlink 检查、若本地 ZIP（仅内容备份，不含 `app_config`/`share_links`/`attachments.original_name`）在恢复中途失败，生产 `worklog/` 会停留在新旧混合的中间状态；即使成功，`attachments.original_name` 也会退化为 UUID 文件名（因 `rebuild_index()` 仅能读取附件文件名，第 504 行将 `original_name` 设为 `af.name`）。

---

### 1.3 `PluginManager.install_zip` 调用链

```
POST /api/v1/plugins/install-zip (backend/app/routers/plugins.py:127-136)
  ├─ raw_bytes = await file.read()
  └─ PluginManager.install_zip(raw_bytes, overwrite=overwrite)
       [backend/app/plugins/manager.py:1040-1130]
       1. 检查非空及 len(zip_bytes) <= MAX_PLUGIN_ZIP_BYTES (5MB)
       2. zipfile.ZipFile(io.BytesIO(zip_bytes))
       3. 校验 member：禁止 `/`、`..`、stat.S_ISLNK；要求统一 `<plugin-id>/` 前缀且 `plugin.json.id == plugin_id`
       4. 检查不可覆盖 builtin 插件；若 custom 已存在且 overwrite=False 则 409
       5. staging_dir = custom_root / f".staging-{plugin_id}" [★无并发锁！并发安装同插件会互斥破坏 staging]
       6. 解压至 staging_dir：使用 zf.read(info.filename) [★无解压总量/文件数/压缩比/单文件上限，可 5MB 炸弹展开数 GB]
       7. 若 target_dir.exists(): shutil.rmtree(target_dir); staging_dir.rename(target_dir)
          [★风险：先 rmtree 删除旧版本再 rename，rename 失败或卸载/热加载异常时不恢复旧版本]
       8. self.mount_single_plugin(plugin_id)
          - 若挂载抛异常：except Exception 仅记录 load_error，仍返回 201 OK（未回滚已落盘或已覆写的目录）
```

---

## 2. ZIP 安全性专项检查对比矩阵

### 2.1 路径安全逐项检查

| 安全检查项 | `BackupService.import_zip` | `PluginManager.install_zip` | `SystemBackupService` |
|---|---|---|---|
| `../` 路径穿越 | `safe_join` 校验 `".." in p.parts` 及 `resolve().is_relative_to()` | 校验 `".." in raw_name.split("/")` 及 `safe_join` | 校验 `".." in parts` |
| Unix 绝对路径 (`/etc/passwd`) | ⚠️ 漏洞：`name = info.filename.lstrip("/")` **主动剥离前导 `/` 后继续写入**！ | 拦截 `raw_name.startswith("/")` | 拦截 `raw_name.startswith("/")` |
| Windows 盘符路径 (`C:\...`) | ❌ 未检查冒号/盘符；Linux 上按普通文件名创建 | ❌ 未检查 `C:` 等盘符前缀 | ❌ 未显式禁止盘符 |
| Windows 反斜杠穿越 (`..\..\x`) | ❌ Linux/macOS 上 `Path("..\\x").parts` 不会按 `\` 分割，**可能把含反斜杠字面文件名写入目标目录** | 部分：先 `.replace("\\", "/")` 后按 `/` 分割 | ❌ 仅检查 `startswith("\\")` 及 `Path.parts` |
| UNC 路径 (`\\server\share`) | ❌ `lstrip("/")` 不处理 `\\` | `.replace("\\", "/")` 后变为 `//server/...`，`startswith("/")` 拒绝 | 部分：拦截前导 `\` |
| 混合斜杠 / Unicode 规范化 / URL 编码冲突 | ❌ 未做 `unicodedata.normalize('NFC', ...)` 与路径规范化去重 | ❌ 同左 | ❌ 未做 NFC 规范化 |
| `.` / 空段 / 隐藏危险段 | 仅跳过空 `name` 和 `.tmp` | 过滤空段，但未显式拦截 `.` / 控制字符 | 未过滤控制字符 |
| 符号链接 (`external_attr` symlink bit) | ❌ **完全未检查**（虽 `atomic_write_bytes` 写普通文件不创建 symlink，但 ZIP 内包含 symlink 成员时将其链接目标文本作为文件内容直接写入正常路径，或覆盖重要文件！） | ✅ 校验 `stat.S_ISLNK((info.external_attr >> 16) & 0o170000)` | ✅ 校验 `member.issym() / islnk()` |
| 已存在符号链接父目录 TOCTOU 逃逸 | 部分依赖 `Path.resolve()`，但写入时无逐级 `lstat` / `O_NOFOLLOW` 校验 | 同左 | 同左 |
| 大小写不敏感文件系统路径冲突（macOS APFS/Docker VirtioFS） | ❌ **未检查**（`README.md` 与 `readme.md` 可并存清单后相互覆盖） | ❌ **未检查** | ❌ 未检查 |

### 2.2 ZIP 炸弹与资源耗尽指标对比

| 安全指标 | `BackupService.import_zip` | `PluginManager.install_zip` | `SystemBackupService` |
|---|---|---|---|
| 压缩包总体积（上传） | ❌ Router `await file.read()` **无上限** | ✅ 5MB (`MAX_PLUGIN_ZIP_BYTES`) | 外部文件读取 |
| 单文件解压大小 | ❌ **无上限** | ❌ **无上限**（仅限制压缩后 ZIP <=5MB，可构造高压缩比全零文件解压成数 GB） | ✅ 512MB |
| 总解压大小 | ❌ **无上限** | ❌ **无上限** | ✅ 4GB |
| 文件/条目数量 | ❌ **无上限** | ❌ **无上限** | ✅ 50,005 |
| 压缩比检测 | ❌ **无检测** | ❌ **无检测** | ❌ 未显式检压缩比（依赖总量上限） |
| 路径长度 / 文件名长度 | ❌ **无限制** | ❌ **无限制** | ❌ 无显式字节长度限制 |
| 流式解压计数 vs 一次性读取 | ❌ 使用 `zf.read(info)` 一次性读入内存，**先分配大内存且信任未解压前大小** | ❌ 使用 `zf.read(info.filename)` 一次性读入内存 | 使用 `fobj.read()` 但先累加了 tar `member.size` |
| 解压耗时限制 | ❌ **无** | ❌ **无** | ❌ **无** |
| 嵌套归档 | 允许把 `.zip`/`.tar.gz` 当普通附件，但不递归解压 | 未禁止 `.zip` 嵌入但不会自动解包 | 仅内部单一 tar.gz |

### 2.3 ZIP 结构异常检查矩阵

| 结构异常类型 | `import_zip` 当前表现 | `install_zip` 当前表现 | 建议统一策略 |
|---|---|---|---|
| 重复文件名（含大小写归一化冲突） | ❌ 后写覆盖前写，静默覆盖 | ❌ 后写覆盖前写 | 严格拒绝（`400 E-4004`） |
| 重复目录项 / 显式空目录 | 忽略 `is_dir()`，未校验目录与文件同名冲突 | 同左 | 校验并阻止同名文件与目录冲突 |
| 文件与目录名称冲突 (`a` 与 `a/b.md`) | ❌ 运行到第二项时抛未捕获 `FileExistsError`/`NotADirectoryError`/`IsADirectoryError`，导致 500 且磁盘半成品 | 同左，抛 500 并污染 staging | Staging 前集合校验：任何文件的父前缀不得等于另一文件路径 |
| 中央目录与实际字节不一致（伪造 `file_size`） | ❌ 无流式真实字节计数器 | ❌ 同左 | 流式按 64KB chunk 读取，同步累计**真实解压字节数**而非信任 `info.file_size` |
| CRC 校验失败 (`zipfile.BadZipFile` 子类场景) | 抛出 `BadZipFile`（在写部分文件后才发现，导致 400 或 500） | 在写 staging 中途抛 `BadZipFile`，导致 500 | Staging 阶段即全量流式读取+校验 CRC，全部通过前绝不碰生产目录 |
| 加密 ZIP (`flag_bits & 0x1`) | ❌ 运行时抛 `RuntimeError`，未转成 `AppError` -> 500 | ❌ 同左 -> 500 | 预检 `info.flag_bits & 0x1`，立即返回 `400 E-4004` 明确拒绝加密 ZIP |
| 不支持的压缩算法 (`DEFLATE64`/`ZSTD` 等) | ❌ 运行时抛 `NotImplementedError` -> 500 | ❌ 同左 -> 500 | 预检仅允许 `{ZIP_STORED, ZIP_DEFLATED}` |
| 空 ZIP（0 个有效文件） | 允许通过并**清空重建全部 19 张 SQLite 表为 0 记录**！ | 拦截空压缩包 | 空有效内容包在 `import_zip` 必须拒绝（防止误导性全库清空） |
| 损坏 ZIP / 伪造超大中央目录 | `BadZipFile` 截获；无 EOCD/CD 条目数量限制 | 同左 | 先检查压缩包大小 + 条目数上限，再逐条校验 |
| 特殊文件类型（FIFO/设备/符号链接/硬链接） | ❌ 未检查 `external_attr` | 仅检查 `S_ISLNK` | 严格只允许常规文件/目录属性，禁止 symlink、FIFO、设备节点、特殊位 |

---

## 3. 已有防护（Batch 1 已解决）vs 仍未解决问题核实

### 3.1 Batch 1 已确认解决项

- **`assert_safe_workspace_target` 路径护栏**：已在 `BackupService.import_zip`、`BackupService.rebuild_index`、`BackupService.restore_local_backup` 与 `SystemBackupService.restore_system_backup` 入口生效。
- **显式目标路径检查**：`restore_local_backup` 已强制 `target_worklog_dir`，且 REST 路由显式绑定 `request.app.state.settings.root_path`。
- **生产部署与运行时验证**：`worklog-backend` 容器（`f45e9c9de0d6...`）已加载上述 Batch 1 护栏。

### 3.2 Batch 2 仍未解决问题（全部复核确认存在）

1. **`R21B-002`（仍存在）**：`import_zip` 与 `restore_local_backup` 执行前**完全没有创建任何加密系统备份或本地还原点**；直接边解包边覆盖 `worklog/`，中途失败或重启无回滚能力。
2. **`R21B-003`（仍存在）**：`import_zip` 无文件数量/单文件体积/总解压体积/压缩比/流式读取保护，使用 `lstrip("/")` 放行绝对路径，未检 symlink、Windows/Unicode 冲突、加密 ZIP、压缩算法及文件-目录名冲突。
3. **`R21B-008`（仍存在）**：`import_zip` 仅执行 `merge` 式覆盖同名文件，**没有清理或显式区分旧文件残留语义**；导入后不调用 `IntegrityService.check()`，且 `rebuild_index()` 捕获 Markdown 解析错误后仅存入 `errors[]` 仍正常返回 200。
4. **`R21B-016`（仍存在）**：`PluginManager.install_zip` 仍使用 `zf.read()` 无压缩比/解压总量/文件数保护、无安装互斥锁（并发同 ID 安装会竞争 `.staging-<id>`）、覆写时先 `shutil.rmtree(target_dir)` 再 `rename`，且热挂载失败时不回滚磁盘文件。

---

## 4. 生产环境只读现状核验（2026-12-13 15:52+08:00）

| 检查项目 | 只读核验结果 | 说明 |
|---|---|---|
| `worklog-backend` 容器 | `f45e9c9de0d6d6fbe4a2939b3843795d6e19baa5784261659d571376610a4cc3` (`sha256:30dd9714...`, healthy) | 运行正常，仅加载 Batch 1 代码 |
| `worklog-sync` / `worklog-webdav` | 均 `running` | 未修改、未重启 |
| 生产 `data/worklog.db` | 大小 `839,680` bytes，mtime `2026-12-13T15:38:48+08:00`，SHA-256 `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc` | `PRAGMA integrity_check = ok` |
| 生产 `worklog/` | 共 28 个文件（14 Markdown + 14 附件） | 全部文件与 SHA-256 与 Batch 1 终验一致 |
| 本地内容备份 `./data/backups/` | 1 份：`worklog-backup-20261213-114139.zip`（16,508,165 bytes，SHA-256 `2c724f05ea2504a46726c0ae51882ba1b3630f1676ac014bf167d7d0faf8b404`） | 仅内容备份，不含 SQLite |
| 加密系统备份 `./data/backups/system/` | 2 份：<br>- `dwr-system-backup-20261213-120354-001.dwrbackup`（20,735,165 bytes，`bb2592b3...`）<br>- `dwr-system-backup-20261213-121417-001.dwrbackup`（20,735,718 bytes，`c08dd67b...`）<br>`.last_backup_status.json`: `status="success"` (`2026-12-13T12:14:17+08:00`) | 元数据完整 |
| **备份密钥现状（关键发现）** | 宿主机 `~/.config/dailyworkrecords/system-backup.key` 存在（43 bytes，权限 `0o600`，目录 `0o700`）；**容器 `worklog-backend` 内 `WORKLOG_BACKUP_KEY` 环境变量未设置 (`False`)**，宿主机环境变量亦未设置 | 若导入前强制自动加密系统备份，服务端无可用密钥时会 fail-closed，必须明确密钥传入/挂载方案（需用户决策） |
| 磁盘剩余空间与挂载 | `./data` 与 `/app/worklog`、`/app/data` 剩余可用 **45.39 GiB**（48,742,400,000 bytes / 96% 已用提示需留意空间阈值） | Docker 中 `/app/worklog` 与 `/app/data` 为**两个独立 bind mount**，跨挂载不能使用 `os.replace()` |
| 进行中任务与锁文件 | 无任何进行中的导入/恢复事务或 `.tmp` staging；存在零字节锁文件 `data/.system_backup.lock` (`0o644`)、`data/logs/sync.lock` (`0o644`) | 系统干净 |
| WebDAV 状态 | 活跃区 28 个文件，`.sync/archive/` 657 个历史归档 | 均未触碰 |
