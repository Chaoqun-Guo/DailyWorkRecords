# Phase 2.1-B Batch 2 Risk Register：ZIP 导入、恢复与插件安装安全风险清单（定稿）

**修订日期**: 2026-12-13  
**同步依据**: 已结合用户确认的三项决策（Docker Secret / 只读挂载密钥；默认 `merge` + 双确认可 undo 的 `replace`；`data_path/import_tx/<tx_id>/state.json` 零 Schema 变更状态机）校准风险控制点与验收要求。

---

## 风险登记表

| 风险编号 | 严重程度 | 关联文件和函数 | 触发条件 | 可能造成的后果 | 现有防护 | 建议修复措施（已按定稿决策校准） | 验收方法 |
|---|---|---|---|---|---|---|---|
| **R21B-002** | **P0** | `backup_service.py`: `import_zip`, `restore_local_backup`<br>`routers/backup.py`: `import_backup`, `restore_archive` | 导入/本地恢复在磁盘覆写、`rebuild_index` 或容器崩溃重启中途中断 | `./worklog/` Markdown 与附件无法回滚，SQLite 与磁盘新旧撕裂；缺少系统级快照还原配置与附件 `original_name` | 仅依赖前端 `confirmDialog("RESTORE")` 口头提示；Batch 1 已加路径护栏 | 接入 `ImportTxService`：前置强制生成并校验加密 `.dwrbackup` 快照（Fail-Closed）+ `data_path/import_tx/<tx_id>/state.json` 11 状态机 + `undo/` 快速回滚 + 启动崩溃自愈 | 覆盖 `FAULT-01~14`：在每个状态中断/崩溃/磁盘错/回滚二次失败注入下验证恢复及 `503` 写冻结 |
| **R21B-003A** | **P0** | `backup_service.py`: `import_zip` (L91-106) | 上传高压缩比 DEFLATE 炸弹、海量小文件、伪造 `file_size` 头部或超大上传流 | `await file.read()` 与 `zf.read()` 直接 OOM 或撑爆宿主机磁盘 | 无压缩包流式截断、单文件/总量/条目数/压缩比上限 | 抽出 `safe_archive.py` 执行流式 64KB 分块解压计数（`256MB` ZIP / `64MB` 单文件 / `512MB` 总量 / `10,000` 条 / `100:1` 压缩比 / `60s` 超时） | `SEC-ZIP-07~14` 验证全部拦截且内存平稳 |
| **R21B-003B** | **P1** | `backup_service.py`: `import_zip` (L94-105)<br>`file_utils.py`: `safe_join` | ZIP 内含 `/abs`、`C:\`、`..\..\`、UNC `\\server\share`、symlink `external_attr`、父目录已有 symlink TOCTOU、Unicode NFD/NFC 或大小写冲突 | `lstrip("/")` 放行绝对路径；symlink 内容伪装写盘；macOS APFS/VirtioFS 大小写覆盖冲突；文件-目录同名碰撞引发 500 半成品 | 仅做 `lstrip("/")` + `safe_join` | 取消 `lstrip("/")`，全面拒绝绝对路径/盘符/反斜杠/控制字符/symlink/特殊位，做 NFC+`casefold` 判重、父子目录冲突集合检测及逐级父目录 `lstat` | `SEC-ZIP-01~06` 全覆盖 400 拒收且零写入 |
| **R21B-003C** | **P1** | `backup_service.py`: `import_zip` | 上传加密 ZIP (`flag_bits & 0x1`)、非 `{0,8}` 压缩算法、CRC 错或 0 有效文件空 ZIP | 加密/不支持算法抛未处理异常成 500；空 ZIP 通过并清空重建 19 张 SQLite 表为 0 条记录 | 仅捕获 `BadZipFile` | 预检标志位与压缩方法、拒绝 0 有效业务文件空包、流式全包 CRC-32 验证 | `SEC-ZIP-10~13` 验证返回明确 400 且零数据损失 |
| **R21B-008A** | **P1** | `backup_service.py`: `import_zip`, `rebuild_index`<br>`integrity_service.py`: `check` | 1. 需清理旧工作区残留文件却无显式模式。<br>2. 含损坏 frontmatter 或断链附件的 MD 导入后 `_safe_read()` 吞异常仍返回 200 | 导入后产生跨路径同 ID 冲突、孤儿文件或损坏 Markdown，调用方误信返回成功 | 无语义区分与强验证阻断 | **定稿方案 A**：默认 `merge`（阻断同 ID 跨路径冲突并报 diff）；显式双确认 `replace` 先移出旧孤儿文件至 `undo/removed/`；提交后运行 `check_strict()` 失败即自动回滚 | `MODE-01~02` + `FAULT-10` 全部通过 |
| **R21B-008B** | **P1** | `backup_service.py`: `rebuild_index` (L504) | 内容 ZIP 导入调用 `rebuild_index` 清表重建 | 覆盖既有未变更附件的 `original_name` 为 UUID 且刷新 `created_at` | 无 | 在提交前从原 DB 读取既有附件 `original_name`/`created_at` 映射予以保留（不修改既有异常历史记录）；若失败回滚直接从 `dwrbackup` 恢复原 DB | `FAULT-09` 验证回滚及正常导入后未变附件元数据完好 |
| **R21B-016A** | **P0** | `plugins/manager.py`: `install_zip` (L1040-1117) | 插件 5MB ZIP 炸弹、超多小文件、并发同时安装同一 `plugin_id`、或内嵌压缩归档 | 瞬时 OOM/磁盘打满；并发写同一 `.staging-<id>` 导致插件代码损坏 | 仅检外部 ZIP <= 5MB 与 `S_ISLNK` | 使用独立 `ZipPolicy.for_plugin()`（5MB ZIP / 10MB 单文件 / 32MB 总量 / 300 条 / 50:1 / 禁嵌归档）+ `.plugin_install.lock` 互斥锁 | `SEC-PLG-01~03,07,08` 全部通过 |
| **R21B-016B** | **P1** | `plugins/manager.py`: `install_zip` (L1111-1130) | `overwrite=True` 升级插件时，`rmtree(target_dir)` 后重命名失败或 `mount_single_plugin` 语法/导入报错 | 原可用插件目录已被彻底删除，损坏新版本残留且仍返回 `201 OK`（仅写 `load_error`） | 仅捕获异常写 `load_error` | 旧版先原子备份为 `.backup-<id>-<tx>`；挂载失败立即清除失败路由/模块并还原旧目录+重新挂载旧版插件，返回明确 400/500 错误 | `SEC-PLG-04~06` 验证旧版自动恢复继续可用 |
| **R21B-NEW-1** | **P1** | `docker-compose.yml`, `sync/filter-rules.txt` | 容器内 `/app/data` 与 `/app/worklog` 跨挂载 `os.replace()`；或在 `worklog/` 建非 `.tmp` 临时目录导致与 `worklog-sync` 竞争 | 跨 bind mount 抛 `EXDEV`；`sync.sh` 将 staging 当业务文档统计/同步并在清理后误触发收缩熔断 | 无 | **定稿**：Staging/Journal/Undo 全放 `data_path/import_tx/`；按固定锁序持 `WorkspaceMaintenanceGate` -> `import_tx.lock` -> `sync.lock` -> `.system_backup.lock` -> `db.write_lock`，并在 `root_path` 同区用 `*.tmp.*` 原子替换 | `LOCK-01~03` 验证无 `EXDEV` 且与 CRUD/sync 互斥正常 |
| **R21B-NEW-2** | **P1** | `system_backup_service.py`: `_resolve_backup_key`, `docker-compose.yml` | 容器部署 `worklog-backend` 时宿主机 `~/.config/dailyworkrecords/system-backup.key` 未挂载、权限不适或与已有归档不匹配 | 导入前强制快照因无密钥 Fail-Closed 阻塞；若错将新随机密钥写入会覆盖既有加密资产或导致新旧归档密钥分裂 | `_resolve_backup_key` 仅读参数与环境变量，容器内当前无密钥 | **定稿方案 B**：通过 Docker Secret / 只读挂载宿主机密钥至 `/run/secrets/system_backup_key`（`0o600`, `43B`, root 可读）；严禁写镜像/Git/普通环境变量或自动覆盖生成新密钥；若不可用/不匹配严格 Fail-Closed | `KEY-01~05` 验证只读密钥加载、不覆盖原文件及 Fail-Closed |
| **R21B-NEW-3** | **P0** | `main.py` (`lifespan`), `import_tx_service.py`, API 写入守卫 | 导入在 `COMMITTING`/`ROLLING_BACK` 崩溃重启且回滚二次失败进入 `FAILED_NEEDS_MANUAL_RECOVERY`，系统未锁死后续写入 | 用户与同步任务在已损坏半成品上继续写入新笔记或覆盖恢复点，彻底破坏灾难恢复窗口 | 无启动事务恢复与写冻结机制 | `lifespan` 启动优先执行 `recover_on_startup()`；进入 `FAILED_NEEDS_MANUAL_RECOVERY` 即写 `RECOVERY_REQUIRED.lock` 冻结全部写入请求（返回 `503 E-5003`）直至人工恢复并通过 `check_strict()` 解锁 | `FAULT-08,10,11,12,13` 验证启动恢复与 `503` 写冻结 |

## 2026-12-13 Codex 接管复核补充

原表保留批次设计时的风险描述。下列条目沿用综合计划及验收矩阵编号，表示当前工作树静态复核和专项测试的差距，均待处理。没有对生产注入故障，也没有据此断言生产已发生损坏。路径以 backend/app 为基准。

| 关联项 | 级别 | 现有证据与影响 | 解除阻断所需证据 |
|---|---|---|---|
| DEF-B2-07 / DEF-B2-01 | P0 | database.py:457–478 的迭代返回原生迭代器，取行检查仅判关闭状态（552–554）。注册表按 Database 实例建立（652–667），同一路径多实例的排空边界未证实。现有测试覆盖常规查询、长读与关闭异常，不能证明所有句柄均受控 | 先核实代理所有返回值、工厂与回调边界、单实例约束或同库统一排空，再验证旧连接和竞争期间的三项归零，失败不得替换 |
| R21B-NEW-3 / DEF-B2-01 | P0 | services/import_tx_service.py:968–973 在状态文件缺失时清理活动标记并放行。1017–1083 的人工失败分支未要求文件和原库各自还原的正向证据，脏库哈希不同和结构通过不能证明还原了指定快照。784–796 在落冻结锁前还依赖状态文件写成功 | 缺失、损坏或无法持久化证据时持续阻写。独立核验文件与指定快照原库、历史指纹、外键和严格检查，错误恢复点不得解锁 |
| DEF-B2-05 / R21B-NEW-3 | P0 | utils/maintenance_gate.py:116–145,200–225 以线程深度及上下文决定重入。main.py:236–264 的异步 HTTP 请求会跨 await，同线程独立请求的归属仍需证明。main.py:139–153,270–290 的插件注册早于 lifespan 恢复。routers/system.py:57–61 健康探针会写临时文件 | 验证并发独立请求不能继承其他请求许可、冻结和维护边界有效、插件启动顺序与探针副作用受控 |
| DEF-B2-03 / R21B-NEW-2 | P1，部署阻断 | services/system_backup_service.py:157–181 仍有普通环境变量回退。docker-compose.yml 除 backend 外还向 sync、webdav 声明主密钥，当前三容器均未实际挂载 | 依据定稿 §3.1 核准最小挂载范围、文件缺失拒绝、隔离兼容性和反向测试。生产挂载与两份历史包验证需 WM5 独立授权 |
| DEF-B2-04 / DEF-B2-07 | P1，涉及 P0 恢复门禁 | 现有 SIGKILL 在 DB 恢复函数返回后触发，不能替代 replace 与父目录 fsync 之间的进程终止。FAULT-02 也缺独立断言 | 对照定稿和准备报告逐窗口给出持久化状态、重启、再次故障、侧文件与原库比对证据 |
| R21B-008 / R21B-NEW-3 | P1 | frontend/js/pages/settings.js:990–992,1533–1539 在状态请求失败时默认未冻结，对非 503 导入错误笼统提示已回滚。网络中断不能推定事务结果 | 隔离浏览器验证未知态、失败重查、重试、取消、禁用和恢复反馈与后端一致 |

下一次获准实施时先处理影响 WM1-05/01 的底层边界，按[矩阵接管复核](PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#codex-wm1)逐项补证。不得按旧表或单次通过数量自动销项。

## 2026-12-14 Module 1-R 离线复核

按[最终报告](PHASE2_1_B_MODULE1_R_FINAL_ACCEPTANCE.md) §5、§7、§10 更新。完整离线回归 341 项收集，330 通过，11 项线上测试排除。原交接判断保留，用户 NOT_REVIEWED，生产 NOT_DEPLOYED。

| 风险 | 本模块离线处置与状态 | 未覆盖的边界 |
|---|---|---|
| DEF-B2-01/04/07、R21B-NEW-3 | VERIFIED_OFFLINE，路径级登记、访问锁、屏障、关闭失败冻结、双证明、独立 SIGKILL 及反复启动 | 物理断电、非受管客户端、现场卷和极限容量 |
| DEF-B2-02/05/06 | 模块一 VERIFIED_OFFLINE，意向与共享锁、身份租约、启动顺序、备份与插件写互斥 | 02 跨模块锁序及 06 插件事务仍待对应模块集成 |
| DEF-B2-03、R21B-NEW-2 | 文件密钥与最小挂载声明 VERIFIED_OFFLINE | 生产挂载和容器历史包兼容仍阻断部署 |
| R21B-003/008、R21B-NEW-1 | ZIP 暂存、模式、同区原子提交、失败状态核实 VERIFIED_OFFLINE | 生产跨挂载和资源限额另验 |
| DEF-B2-08/09 | 状态不变 | 归模块四和三，未启动 |

异地三项仍 DEFERRED_WAITING_FOR_RESOURCES。本轮无生产部署授权。


## 2026-12-14 综合复核

[更新矩阵](PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#wm5-offline)及[验收报告](PHASE2_1_B_OFFLINE_ACCEPTANCE.md)记录 R21B-001～018 和 DEF-B2-01～09 的本地控制点。插件并发、迁移、附件意图日志、合并撤销及报告级联已验证至离线范围。生产的 Secret、历史包、存量库迁移和真实同步仍未验收。

用户确认本地空工作区为主动初始化结果。远端仍保留旧内容，SOURCE_EMPTY 已阻断同步。保持原状，禁止将远端自动视为恢复源或删除目标。新旧数据共存和远端留存策略需要单独确认。同步脚本变更不会随仅重建 backend 生效。
