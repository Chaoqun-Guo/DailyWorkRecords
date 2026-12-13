# Phase 2.1-B Batch 2 Test Plan：ZIP 安全、故障注入与状态机全覆盖测试方案（定稿）

**修订日期**: 2026-12-13  
**执行约束**: 所有自动化与故障注入测试必须在 `tmp_path` 独立隔离工作区执行，严禁指向生产路径，验证后须核对 Batch 1 隔离收集及全量回归零破坏。

---

## 1. 密钥文件挂载与兼容策略测试（`KEY-01 ~ KEY-05`）

| 编号 | 场景 | 测试设计与断言 |
|---|---|---|
| `KEY-01` | 从只读密钥文件正常加载 | 在 `tmp_path/secrets/system_backup_key` 创建受保护测试密钥（`0o400`/`0o600`），通过 `WORKLOG_BACKUP_KEY_FILE` 加载；验证加解密恢复点成功且无需设置明文环境变量 |
| `KEY-02` | 拒绝覆盖或自动生成新密钥 | 密钥文件存在且可用，或密钥文件故意损坏/低于 12 字节时发起导入；断言文件内容、inode 与 mtime 完全不变，后者严格 fail-closed (`400 E-4006`) |
| `KEY-03` | 密钥文件不存在且未传 header | 断言 fail-closed 拒绝导入（`400 E-4006`），未创建任何临时文件、恢复点或修改生产数据 |
| `KEY-04` | 与既有归档密钥兼容性校验 | 用旧密钥先生成 `.dwrbackup`，切换不匹配的只读密钥文件后校验/启动导入预检；断言触发 `E-4005` 告警且拒绝覆盖密钥或继续导入 |
| `KEY-05` | 密钥读取不泄露密文 | 检查 `WORKLOG_BACKUP_KEY_FILE` 解析与失败日志输出，断言明文密钥绝不进入 `caplog`、HTTP 响应体与 `state.json` |

---

## 2. ZIP 安全性专项测试（`SEC-ZIP-01 ~ SEC-ZIP-14`）

- **`SEC-ZIP-01~06`（路径与符号链接攻击）**：覆盖 `../`、前导 `/`（验证禁用 `lstrip("/")`）、Windows `C:\...` 与 `..\..\`、UNC `\\server\share`、空字节/控制符/URL 编码、`external_attr` symlink/FIFO/设备节点、已存在父目录 symlink TOCTOU 穿透、重复条目、Unicode NFC/NFD 与大小写冲突（`Note.md` vs `note.md`）。全部返回 `400 E-4003/E-4004`，staging 与目标目录零写入。
- **`SEC-ZIP-07~14`（炸弹、结构异常与流式限制）**：50KB->1GB 高压缩比炸弹、单文件 >64MB、总解压 >512MB、伪造中央目录 `file_size` 头部、>10,000 条目、>512B 路径、CRC-32 损坏、截断 ZIP、加密 ZIP (`flag_bits & 0x1`)、不支持压缩算法（非 0/8）、空有效内容包（防止清库）、文件与目录同名冲突（`records/a` vs `records/a/b.md`）、超时阈值、内存非一次性全载验证。

---

## 3. `merge` / `replace` 语义与并发锁测试（`MODE-01 ~ LOCK-04`）

| 编号 | 场景 | 测试设计与断言 |
|---|---|---|
| `MODE-01` | 默认 `merge` 保留包外文件与冲突阻断 | 导入部分笔记覆盖更新同名文件，验证原工作区其余文件保留、返回 `diff_summary`；若导入包中含与现存文件同 `id` 不同 `file_path` 冲突，于 `STAGING_VALIDATED` 拒绝 `409 E-4009` |
| `MODE-02` | `replace` 必须显式双确认 | 仅传 `mode="replace"` 未传 `confirm_replace=true` 时拒绝（`400`）；传全确认后移出包外旧孤儿文件并备份到 `undo/removed/`，回滚时完整还原旧文件 |
| `LOCK-01` | 导入与 CRUD 写并发冲突 | 在 `COMMITTING` 窗口模拟并发 `POST /api/v1/records`、笔记编辑与 `pull_merge`；验证 CRUD 被写冻结门禁拒绝（`409 E-4007`），不污染快照时间点 |
| `LOCK-02` | 导入与 `sync.lock` 跨进程互斥 | 模拟外部持锁 `data_path/logs/sync.lock` 时发起 `import_zip`；验证导入尊重 `sync.lock` 协调规则不交错写 `worklog/` |
| `LOCK-03` | 双导入 / 备份并发互斥 | 两线程并发调用 `import_zip` 与 `restore_local_backup`；验证 `import_tx.lock` 仅放行一个并拒绝对方 `409` |

---

## 4. 全状态故障注入与崩溃重启测试（`FAULT-01 ~ FAULT-14`）

覆盖状态机**每个关键状态**中断、容器重启、磁盘写入失败及回滚二次失败：

| 编号 | 注入状态 / 故障点 | 注入方式与验证目标 |
|---|---|---|
| `FAULT-01` | `PRECHECK` 失败（空间不足） | monkeypatch `shutil.disk_usage` 返回不足空间 -> 拒绝 `E-4008`，未建锁或状态残余 |
| `FAULT-02` | `PRECHECK` 进程强制退出 | 写入目录前模拟终止 -> 工作区与 DB 零变化 |
| `FAULT-03` | `SNAPSHOT_CREATING` 备份失败 / 进程退出 | mock `create_system_backup` 中途抛异常或进程退出 -> 不动生产目录，残留 `.tmp-sysbak-*` 清理，老备份完整保留 |
| `FAULT-04` | `SNAPSHOT_VERIFIED` 校验失败 / 进程退出 | mock `inspect_system_backup` 校验报错（或状态写完即崩溃并模拟重启）-> Fail-Closed 拒绝导入；重启后自动清理事务锁并保留有效恢复点 |
| `FAULT-05` | `STAGING` 进程退出或 ZIP 流损坏 | 第 3 个文件流中途抛 `BadZipFile` / 模拟进程退出 -> staging 清理，`ROLLED_BACK`，生产目录与 DB 零字节变动 |
| `FAULT-06` | `STAGING_VALIDATED` 一致性报错 / 进程退出 | 包内含非法 Frontmatter 或缺失引用附件，或在 `STAGING_VALIDATED` 后模拟退出重启 -> 拒绝 `422`，重启后安全收尾，生产目录零改动 |
| `FAULT-07` | `COMMITTING` 写入磁盘阶段部分失败（`ENOSPC` / `E-5001`） | 第 1 个文件写入成功、第 2 个文件 `atomic_write_bytes` 抛 `E-5001` -> 自动进入 `ROLLING_BACK`，用 `undo/` 还原第 1 个文件并删除新增文件，工作区逐字节回到导入前状态 |
| `FAULT-08` | `COMMITTING` 写入中途进程崩溃 + **容器重启恢复** | 在已写部分新文件且 `state.json` 为 `COMMITTING` 时跳过后续步骤模拟崩溃，再调用 `create_app()`（触发 `lifespan` `recover_on_startup()`）-> 启动阶段自动完成幂等回滚至导入前一致性状态 |
| `FAULT-09` | `COMMITTING` 数据库 `rebuild_index` 失败 | mock `rebuild_index` 在 DB 写入阶段抛异常 -> DB 事务回滚，同时 `ImportTxService` 自动还原已被覆写的 `worklog/`，既有附件 `original_name` 与 `created_at` 保持不变 |
| `FAULT-10` | `POST_VALIDATING` 完整性验证失败 / 进程崩溃重启 | 注入 `IntegrityService.check_strict()` 失败（或崩溃）-> 阻断 `COMMITTED`，自动或重启后回滚工作区与 DB 至导入前快照 |
| `FAULT-11` | `ROLLING_BACK` 中途再次崩溃 + 重启幂等恢复 | 在 `ROLLING_BACK` 还原半程后模拟重启 -> 验证再次触发恢复不产生重复删除或错乱，仍可靠恢复至一致状态 |
| `FAULT-12` | **回滚彻底失败（二次故障）+ 写操作全局冻结** | 破坏 `undo/` 且 mock `.dwrbackup` 回滚异常 -> 状态持久化为 `FAILED_NEEDS_MANUAL_RECOVERY` 并写入 `RECOVERY_REQUIRED.lock`；断言后续**所有业务写 API（`POST /records`、`PUT /tasks` 等）及新 `import_zip` 均返回 `503 E-5003` 被阻塞**，直至手工恢复并通过 `check_strict()` 解锁 |
| `FAULT-13` | `COMMITTED` 后重启重复防御 | 在已写 `COMMITTED` 且故意保留未删 `active_tx.json` 时重启 -> 验证启动仅作收尾清理，**绝不重复提交或再次回滚** |
| `FAULT-14` | `restore_local_backup` 故障注入恢复 | 对本地 `.zip` 恢复过程注入 `POST_VALIDATING` 失败，验证自动还原恢复前状态 |

---

## 5. 插件 ZIP 独立事务与回滚测试（`SEC-PLG-01 ~ SEC-PLG-08`）

| 编号 | 场景 | 验证目标 |
|---|---|---|
| `SEC-PLG-01` | 独立事务边界验证 | 插件安装过程**不触发** `ImportTxService` 或 `SystemBackupService` 快照；无 `.key` 文件时也能正常安装自定义插件 |
| `SEC-PLG-02` | 路径穿越、Symlink 与大小写冲突 | 拦截 `plugin-a/../../evil.py`、`S_ISLNK`、`entry.py` + `ENTRY.py` |
| `SEC-PLG-03` | <=5MB ZIP 内的解压炸弹与条目上限 | >32MB 解压量或 >300 文件或 >50:1 压缩比被拒绝 `400/413` |
| `SEC-PLG-04` | 升级失败保留旧目录并重挂载 | 已挂载 v1 插件；用损坏语法的 `entry.py` v2 覆盖安装 (`overwrite=True`) -> 新包被卸除，v1 `.backup` 目录还原并**重新挂载成功**，v1 API 仍返回 `200`，升级请求返回明确错误码（非 201） |
| `SEC-PLG-05` | 挂载抛异常后不残留 `sys.modules` / 路由 | 验证失败插件残留路由已清除 |
| `SEC-PLG-06` | Staging 写磁盘失败（首次安装与升级） | 磁盘写出错时清理 staging，首次安装不留残缺插件目录，升级自动回滚旧版 |
| `SEC-PLG-07` | 并发安装同一插件竞争测试 | 双线程并发安装同插件 ID -> 互斥锁返回 `409` 或有序串行，无目录交叉破坏 |
| `SEC-PLG-08` | 拒绝覆盖内置插件与嵌套 `.zip` | 内置只读插件返回 `403`；内嵌 `.zip/.tar` 拒绝 |

---

## 6. 回归与验收门禁

1. 全部 `KEY-01~05`、`SEC-ZIP-01~14`、`MODE-01~02`、`LOCK-01~03`、`FAULT-01~14`、`SEC-PLG-01~08` 测试在独立 `tmp_path` 全部通过。
2. Batch 1 `tests/test_config_and_path_safety.py` 与全量离线回归测试（`239+` 用例）全部通过且 `pytest --collect-only` 零生产污染。
3. 生产容器部署后复检现有 `.dwrbackup` 兼容性、读写锁定行为与数据一致性。
