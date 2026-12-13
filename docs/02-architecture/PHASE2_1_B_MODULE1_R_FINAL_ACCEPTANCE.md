# Phase 2.1-B 模块一剩余整改与最终离线验收

2026-12-14 · 上海时间 · Module 1-R 仅标识本轮工作。编号沿用[综合计划 §3](PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md)、[故障测试计划](PHASE2_1_B_BATCH2_TEST_PLAN.md)及[修订记录](PHASE2_1_B_PLAN_REVIEW_CHANGELOG.md)。

## 1. 授权和结论

**PASS，限定模块一离线技术验收。** G01～G20 在本轮范围通过。WM1-01～09 均为 VERIFIED_OFFLINE。用户 NOT_REVIEWED，生产 NOT_DEPLOYED。341 项收集，330 项通过，11 项线上用例按原规则排除。

授权限工作树内模块一源码、配置、测试和文档及一次性隔离实例。未修改数据库 Schema、归档格式或正式总体计划。保留 Markdown 权威内容、SQLite 元数据与索引、单 Worker、原生 JS、单向 rclone 和 WebDAV 边界。没有启动后续模块。

## 2. 起点与顺序

[管理交接](CODEX_HANDOVER_REPORT.md)时已有 11 状态机及 285 项收集，274 通过，11 项线上用例排除。03、04、06 已有离线证据。其余六项仍有安全边界或证据缺口。生产 backend 是 Batch 1。已按授权复读 14 份上下文，以当前源文件和工作树指纹确认增量。

执行顺序为基线与隔离、连接排空、维护授权与启动顺序、只读密钥、双恢复证明、前端、故障补测与回归。Step 1 先接入替换前的排空断言，才能验证持锁到替换的完整区间。没有调整总体架构。

## 3. 根因、入口及整改

| 范围和修改类、函数 | 缺口与处理 | 核验依据 |
|---|---|---|
| database.py 的 _DatabaseRegistry、_ManagedConnectionProxy、_ManagedCursorProxy、Database.connect / _begin_query / _end_query / _create_managed_cursor / wait_and_drain_connections / assert_drained / managed_backup_to、_read_authorizer | 复现迭代器越界和跨进程持有读连接时仍可声称排空。按进程和规范库路径共享登记表。连接和游标创建、取行、迭代、执行、事务结束、备份与屏障在同一条件锁下准入。仅内建行工厂，拒绝原生回调和未授权属性。允许所有者回滚清理。普通读连接禁止写及关闭 query_only，冻结期间使用只读 URI | D 的协议、工厂、既有连接、游标、长读、事务、关闭异常、并发竞态、备份及跨进程测试。修前新增反例 2 项失败，修后 D 10 项通过 |
| plugins/manager.py 的 _ReadOnlyConnectionProxy、_SafeWriteConnectionProxy 及对应 CursorProxy | execute、executemany、connection 与迭代始终返回受管对象或行。插件调用沿用原权限约束 | D 的 native_connection、same_path 以及插件 SDK 回归 |
| maintenance_gate.py 的 _execution_owner、MaintenanceLease.verify_active、WorkspaceMaintenanceGate.writer_guard / maintenance_guard / freeze / clear_freeze / has_pending_tx | 线程深度或继承上下文可混淆不同请求。改用进程、线程对象、当前 Task 与有效租约对象身份核验。其他 Task 和 AnyIO 线程独立准入。普通写短持 intent 共享锁、全程持维护共享锁。维护先持 intent 独占再排写者并独占维护锁。保留锁文件，进程退出由内核释放 | G 多进程、SIGKILL、意向、超时、任务与线程、租约、单 Worker 和防死锁压力测试 |
| main.create_app / lifespan / start_business / add_request_id / _is_maintenance_write_route，routers/system.py 健康检查、system_recovery_status / system_recovery_unlock | 曾在恢复前挂载插件。单 Worker 检查和恢复先于工作区初始化、建表、认证初始化、LLM 配置、插件入口和调度。冻结保留受控登录、状态和解锁，阻止普通写、插件 API 和健康探针写。核验解锁后启动业务。维护 POST 精确匹配，业务服务自行取锁 | G 的 HTTP 及启动用例，Z 的 14 行样本在挂载前断言数据库和文件已恢复，冻结时不执行 init_schema 或插件挂载 |
| system_backup_service.py 的 validate_backup_key_text、_read_backup_key_file、_resolve_backup_key、SystemBackupService._key / create_system_backup / _run_system_backup_locked / cleanup_interrupted_snapshot / _inspect_with_key / restore_database_from_archive、database_fingerprint | 移除普通环境变量回退。只读打开配置文件，lstat、NOFOLLOW、fstat、身份与读后变化检查，普通文件 0400/0600，仅标准 Secret 路径的 root 文件兼容 0440/0444。检查长度、编码、控制符。显式测试参数要求 pytest、双重 test 环境和临时工作区。导入前验证现有合法命名归档。Compose 仅 backend 声明，拒绝 X-Backup-Key | B、S、Z 的错误密钥、权限、竞态、归档往返、密钥泄漏及 HTTP 反例。docker compose config --quiet 返回 0。没有读取生产密钥正文或验证生产历史包 |
| ImportTxService.run_zip_import / _run_locked / _persist_state / _read_record / _scan_transactions / _record_digest / _plan_digest / _list_live_worklog_files / _verify_snapshot / _verify_files / _rollback_tx / _rollback_files_idempotent / _verified_database / recover_on_startup / unlock_recovery | 原先会清理孤立指针，解锁仅排除同一脏库。改为目录扫描、指针与状态交叉核对、清单及记录摘要、恢复证明。文件和数据库分别复验。冻结先在进程生效，状态持久化失败仍尝试写恢复锁 | Z 故障表及证据冲突专项 |
| safe_archive.validate_and_extract_zip | 校验前解析路径会丢失目录链接信息，错误清理可能波及已有目录。拒绝链接、非空暂存根、截断成员名称。保留原有界上传、流式解压、冲突检查和原子提交 | B 攻击向量、CRC、伪造声明大小、超时、预存文件及 Z 回归 |
| BackupService.import_zip / restore_local_backup 与系统包检查返回过滤、routers/backup.py 的 import_backup / restore_archive、frontend/js/api.js 的 request / get / upload、components/modal.js 的 confirmDialog、settings.js 的 renderSettings、import-recovery.js 的 bindImports / recoveryReady / panel / readStatus / timed | 通用异常原来显示已回滚，状态读失败默认放行。统一两种入口，冲突参数拒绝，上传后的同步操作在单次线程池调用中执行。按编号查证终态，关闭确认窗等同取消 | Z 关联查询与防重，F 真实浏览器及静态资源测试 |

**连接边界。** backend/app 内活库 SQLite 入口统一为 Database.connect。业务 GET、鉴权、后台、完整性、插件、索引重建和在线备份通过 read_conn、transaction、init_schema 或 managed_backup_to。其他 sqlite3.connect 限独立新建的在线备份目标、只读暂存快照检查、解密检查、离线还原检查及同目录替换前检查，均有显式关闭。共享访问锁覆盖受支持进程中连接的完整生命周期。排空阶段先阻止准入，等待自然结束，再发 interrupt，仍须所有者实际关闭。独占访问锁和注册表归零持续至受控重开验证结束。进程内登记无法覆盖自行绕开协议的外部 SQLite 客户端、任意恶意 Python 或不支持 flock 的文件系统。

**锁序。** 普通变更取 L0，导入取 L0-M → L1 → L2，快照复用有效租约，仅 SystemBackupService 取 L3。独立完整备份取 L0-M → L3。普通 ZIP 备份沿用 L0。真实争用中拒绝新写、插件安装、系统备份、本地还原或第二次导入。底层替换还核对租约、同一工作区、活动事务、回滚阶段、文件名与密文摘要，普通布尔参数无法授权。

## 4. 持久化与恢复判据

- 原有 11 状态不变。先原子落 state.json，再更新或清理 active_tx.json，文件与目录同步。允许指针滞后一步。新记录附规范 JSON 摘要，计划覆盖事务、模式、包摘要、恢复点、变更与暂存清单及附件指纹。记录摘要用于检查意外损坏，不能抵御可同时改写全部本地文件的攻击者。
- 提交前的中断清理暂存并保留已发布快照。提交后先验证密文 SHA-256、解密认证、归档清单与逻辑指纹。undo 缺失时仅允许使用原快照。比较业务路径集合和每个文件的 SHA-256，按备份规则忽略 .sync、临时文件和 .DS_Store。重启仍复验已写标记。
- DB 已开始变更或哈希变化时，从原包取 db/worklog.db，禁止重建索引替代。目标同目录写入 0600 临时库并同步文件，独立只读执行 integrity_check 与 foreign_key_check。持屏障复核连接、事务、游标和查询归零，清理 WAL/SHM，原子替换并同步父目录。
- 独占窗口内仅开放核验者读连接。比较 user_version、排序后的 schema、各表全部行的带类型值摘要多重集，包含 FTS 及其底层表、令牌和附件。另验完整性、外键、check_strict、历史 id / original_name / created_at。验证后复查归零。文件和 DB 证明齐全才结束回滚。物理页布局可变化。
- 恢复失败时维持冻结。人工先隔离还原指定包并核验，正式替换另行授权。解锁须持维护锁并匹配失败事务、活动指针和恢复锁，重做上述证明。缺日志、快照冲突、额外文件、仅改令牌名称、未排空均不能凭确认解锁。若证据无法补全，保留现场，禁止手删锁。旧事务若缺少新版证明，进入人工核验。

## 5. 测试索引与完整故障矩阵

测试文件均在 tests/。以下短名用于定位，函数名省略 test_ 前缀。

| 代号 | 文件及新增函数 |
|---|---|
| D | test_sqlite_connection_lifecycle.py · same_path_barrier_and_proxy_protocol、owner_close_transaction_leak_and_snapshot_failure、cross_process_reader_blocks_swap |
| G | test_cross_process_maintenance_gate.py · task_and_thread_isolation_and_lease_identity、startup_defers_side_effects_and_exact_maintenance_routes。子进程管道通过 communicate 回收 |
| B | test_batch2a_foundation.py · production_key_policy_and_open_race、zip_corruption_and_staging_safety。跨日孤儿附件夹具显式建目录 |
| Z | test_zip_import_tx_and_recovery.py · 新增下表 C、E、W、L、T、U、H、P、J，另有 correlated_status_and_replay、key_history_import_preflight。_run_crash_child 支持重启再次终止 |
| S、F | test_system_backup.py 沿用。test_frontend_smoke.py 同时断言设置页接入及新模块确认词。新增 test_import_recovery_browser.py 的 browser_import_and_recovery 与 import_recovery.html |

| Z 索引 | 函数 |
|---|---|
| A | fault_01_to_07_09_10_13_14_and_historical_fingerprint_preserved |
| B8 | fault_08a_08b_and_precommit_real_sigkill_startup_recovery |
| R | fault_11_15_16_17_18_rollback_mid_crash_sigkill_and_idempotent_restart |
| M | fault_12_and_19_20_21_double_fault_recovery_required_lock_and_manual_unlock |
| C | fault_crash_windows |
| E | fault_recovery_evidence |
| W | fault_real_commit_and_db_drain |
| L | fault_14_local_post_validation |
| T | fault_19_20_transaction_drain |
| U | unlock_requires_positive_proof |
| H | 14_historical_rows_and_recovery_before_mount |
| P | commit_window_excludes_writes_restore_and_external_sync |
| J | failed_state_persistence_keeps_freeze |

**证据读法。** 下列行均在本轮 80 项专项中通过。双验指 _proof 实比初始文件路径及 SHA-256 和 SQLite 全表逻辑摘要。清表示无待恢复锁，冻表示锁保留且未放行。C 每次确认子进程返回 -SIGKILL，执行两轮启动检查、零活跃连接、旧文件保留和临时快照清理。B8、R、H、M 另经 TestClient lifespan。重启列计恢复调用，无需重启记 0。失败冻结用例不声称脏库已恢复。

| FAULT | Z 函数 | 实际注入位置和方法 | 要求 | 实际文件、DB 与锁结果 | 重启 |
|---|---|---|---|---|---|
| 01 | A | PRECHECK 前模拟 disk_usage 余量不足 | E-4008 | 拒绝，文件不变，未进入 DB 提交，清 | 0 |
| 02 | C | PRECHECK 已落盘后 SIGKILL | 安全中止 | 双验，清 | 2 |
| 03 | A、C | 创建函数模拟异常，SNAPSHOT_CREATING 及加密临时文件 fsync 后首次自检入口 SIGKILL | 不发布残包 | 双验，临时包已清，旧包在，清 | 0 / 2 |
| 04 | A、C、B8 | 模拟检查返回无效，SNAPSHOT_VERIFIED 后 SIGKILL | 拒绝无效包，保留有效恢复点 | 双验，清 | 0 / 2 |
| 05 | A、C | 损坏 ZIP、STAGING 后 SIGKILL | 拒绝并清理 | 双验，清 | 0 / 2 |
| 06 | A、C | 损坏 Frontmatter，STAGING_VALIDATED 后 SIGKILL | 不发布 | 双验，清 | 0 / 2 |
| 07 | W、A | 第二次业务文件 os.replace 重定向到不存在目录，另模拟 errno.ENOSPC，A 补部分文件 | 撤销第一写 | 原子写失败，进入回滚，双验，清 | 0 |
| 08 | C | 第一份业务文件真实 rename 后 SIGKILL | 撤销部分写入 | 双验，清 | 2 |
| 08a | C、B8 | AFTER_FILES_COMMITTED 后 SIGKILL | DB 提交前恢复 | 双验，清 | 2 |
| 08b | C、B8、H | AFTER_DB_COMMITTED 后 SIGKILL | 已提交库恢复原快照 | 双验，14 条模拟历史附件逐行相同，挂载前完成，清 | 1 / 多次 |
| 09 | A | rebuild_index 抛错 | 原库回滚 | 文件散列、附件、令牌、integrity_check 通过，清 | 0 |
| 10 | A、C | 首次严格检查模拟失败，POST_VALIDATING 处 SIGKILL | 阻断提交 | 双验，清 | 0 / 2 |
| 11 | C、R | 回滚写完文件尚未记标记时 SIGKILL，同一事务启动恢复再杀三次 | 可反复恢复 | 双验，清 | 多次 |
| 12 | E、M、J、U | 删除 undo 并损坏快照，模拟底层还原失败及失败记录落盘失败 | 冻结并核验人工修复 | 双损坏保留现场。M 文件已还原、DB 未恢复时登录可用，写入和导入 503，解锁 409，隔离还原原库后通过。U 排除多文件及逻辑错库 | 0 / 多次 |
| 13 | A | COMMITTED 人工遗留同编号活动指针 | 禁止重放 | 仅清指针，文件保持提交后摘要，无重新导入 | 1 |
| 14 | L、A | 本地 ZIP 还原首次 POST_VALIDATING 失败，另模拟重建失败 | 回到还原前 | L 双验，清 | 0 |
| 15 | R、C | AFTER_FILES_RESTORED、BEFORE_DB_REPLACE 分别 SIGKILL | 继续完成 DB 恢复 | 文件复验、原库双验，清 | 多次 |
| 16 | C | DB_RENAMED_BEFORE_DIR_FSYNC 实际替换完成且父目录尚未同步时 SIGKILL | 可重做 | 双验，清 | 多次 |
| 17 | C、R | DB_DIR_SYNCED、AFTER_DB_REPLACED 后、重开核验前 SIGKILL | 重新核验 | 双验，清 | 多次 |
| 18 | C、R | AFTER_DB_RESTORED 和 BEFORE_ROLLED_BACK 分别 SIGKILL | 终态幂等 | 双验，清，第二次恢复无重复修改 | 多次 |
| 19 | T natural / timeout | 在 DB 提交后保持真实 BEGIN 读事务，分别自然归还或超期 | 仅排空后替换 | 自然结束双验清，超期冻且未进入替换 | 0 |
| 20 | T interrupt、D long_read_interrupt_and_owner_self_close | SQLite 递归 SQL 运行时实际 interrupt | 等待所有者回滚和关闭 | 捕获中断，线程退出、登记为零，双验清 | 0 |
| 21 | W、C、D、Z 原 fault_19_drain_timeout 和 fault_20_unclosed_cursor | 后台连接及游标不归还，代理 close 抛错，真实残留 WAL/SHM，模拟 unlink 失败，真实 replace 目标不存在，另见 16 | 任一未确认即停 | 失败时文件已还原、未完成 DB 发布、冻。正常侧文件清理在替换前和目录同步后检查，双验清 | 0 / 多次 |

按新版计划修正证据映射。旧 M 用例模拟整个还原方法失败，不能证明真实替换断点。旧 fault_20_unclosed_cursor 属于 21。17 的核验前窗口采用 DB_DIR_SYNCED，AFTER_DB_RESTORED 属于核验后。真实 ENOENT 与模拟 ENOSPC 分列，未耗尽磁盘。SIGKILL 证明进程终止窗口，不覆盖物理断电或硬件故障。

E 的 15 个变体包括状态丢失、截断、未知值、活动指针缺失、损坏、错号、多活动目录、快照缺失、损坏、错误摘要、路径、计划缺失、标记与实物冲突、undo 单独缺失与双损坏。单缺 undo 用认证快照完成双验，其余保持冻结，重复启动和人工解锁均未绕过。

## 6. 其余专项与前端

| 编号 | 证据与结论 |
|---|---|
| KEY-01～05 | B 的 backup_key_file_reading_and_permissions、backup_key_compatibility_check_with_mounted_file、production_key_policy_and_open_race，Z 的 key_01_05_and_no_secret_leak、key_history_import_preflight 和 API 反例，S 的 WAL 归档往返。文件读取、禁止覆盖、缺失拒绝、错误密钥兼容性预检及日志/状态保护通过 |
| SEC-ZIP-01～06 | B safe_archive_path_traversal_and_structural_rejections、zip_corruption_and_staging_safety 与 Z sec_zip_attacks。相对、绝对、Windows、UNC、编码、控制字符、特殊节点、链接、重复、大小写和 Unicode 冲突均拒绝 |
| SEC-ZIP-07～14 | B safe_archive_zip_bomb_limits_crc_and_encryption、read_upload_bounded_rejects_oversized、zip_corruption_and_staging_safety。高压缩比、单项及总量、数量、路径、伪造大小、CRC、截断、加密、算法、空包、路径冲突、超时与有界读取。容量使用缩小阈值等价触发，未做宿主极限压力测量 |
| MODE-01/02 | Z mode_01_02_merge_replace_conflict_and_unchanged_attachment_preservation、api_import_replace_confirmation_and_x_backup_key_disabled、correlated_status_and_replay。默认 merge、异路径同 ID 拒绝、replace 双确认、保留未变附件、包外文件及变更计数通过 |
| LOCK-01～03 | P、Z lock_01_02_03_sync_lock_and_concurrent_import_exclusion、G 全组、B pull_merge_race。真实进程持 sync.lock，COMMITTING 并发 CRUD、合并、还原、完整备份均 409。测试计划标题提及 04，表内仅定义 01～03，另验 L3 唯一所有权及插件互斥 |

**API 与交互。** POST /api/v1/backup/import 和 /api/v1/backup/archives/{filename}/restore 接受可选 tx_id，客户端使用 tx- 加 32 位随机十六进制，服务端拒绝复用。保留无编号调用，结果附 diff_summary。GET /api/v1/system/recovery/status 可按 tx_id 查 transaction，仅传编号与状态，未找到返回 null。POST /api/v1/system/recovery/unlock 需有效认证和双证据。

F 使用临时 HOME、独立 Chrome 配置、127.0.0.1 随机端口、FastAPI TestClient 和合成 ZIP。加载真实 ES 模块、输入 RESTORE 和测试密码，原生文件输入完成 merge、查询已提交状态并核对落盘。其余交互使用浏览器真实 DOM 和模拟 API，覆盖替换确认与取消、防重、回滚、409、503、密钥拒绝、超时、断网、状态缺失、其他事务、人工恢复、解锁失败。设置页在状态未知或冻结时仅展示核验入口。每次恢复选择回到 merge，未决编号保存在当前标签页 sessionStorage，刷新按原编号核实，无自动重发。未覆盖生产 UI、跨设备会话或真实外网故障。

## 7. 运行记录与警告

每次重新从 git ls-files 的跟踪及未跟踪项中仅复制 backend/app、frontend、plugins、sync、scripts/new_plugin.py、tests、pyproject.toml、docker-compose.yml 与 .env.example。逐项检查真实路径、文件字节和目录不重叠。临时根在 /private/tmp，独立 HOME、TMPDIR、PYTHONPATH、模拟工作区、插件与密钥，临时生成 .env，WORKLOG_ENV=test、SYNC_ENABLED=false。预检 Settings 路径、空 WebDAV 与模型凭据、缺省密钥不存在。未复制 data、worklog、backend/data、生产配置或密钥。

最终分组与全量副本含 363 文件，路径到 SHA-256 映射的排序 JSON 摘要均为 `f6841b8d7fbba99122b2e54b14e3d24a2cf353458783d33f18cabfe05a5bdd83`，测试后源文件漂移 0。使用项目 .venv Python 3.15.3 在副本调用 python -B -m pytest -p no:cacheprovider -q --tb=short。Dockerfile 的 Python 3.11 未在本机独立运行。140 个后端和测试 Python 文件通过 3.11 语法模式解析，4 个变更 JS 文件通过 Node 模块语法检查。语法验证不能证明运行时依赖兼容。

| 测试范围 | 收集 | 通过 | 失败 | 跳过 | 排除 | xfailed / xpassed | 警告 | 秒 | 退出码 |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|
| tests --collect-only | 341 | — | 0 | 0 | 0 | — | 见下 | 1.61 | 0 |
| test_config_and_path_safety + B | 22 | 22 | 0 | 0 | 0 | 0 / 0 | 20 | 5.40 | 0 |
| D 10 + G 8 + Z 62 | 80 | 80 | 0 | 0 | 0 | 0 / 0 | 227 | 65.17 | 0 |
| S 5 + 前端 smoke 7 | 12 | 12 | 0 | 0 | 0 | 0 / 0 | 8 | 14.67 | 0 |
| F 独立真实 Chrome，开发中 | 1 | 1 | 0 | 0 | 0 | 0 / 0 | 10 | 7.38 | 0 |
| tests -k 'plugin or sync' -m 'not system and not e2e' | 341 | 109 | 0 | 0 | 232 | 0 / 0 | 38 | 89.51 | 0 |
| tests -m 'not system and not e2e'，含 F | 341 | 330 | 0 | 0 | 11 | 0 / 0 | 253 | 246.82 | 0 |

各组有重叠。完整回归只排除原有 11 项线上 system/e2e。收集阶段出现 SWIG、ByteString、Starlette/httpx 弃用提示，pytest 收集摘要未列总警告数。执行阶段另有 asyncio 事件循环策略、sqlite3 默认日期适配器弃用和构造重复 ZIP 名称的预期 UserWarning。未见未关闭 SQLite、文件、未等待协程、未结束后台线程、遗留子进程或锁资源警告。未更改警告过滤规则。

修复过程保留失败证据。最初 SQLite 两项新反例失败，修复后专项通过。前端旧静态测试只在 settings.js 中搜索确认词，现分别验证接入和实际模块。首轮全量 338 收集，325 通过、2 失败、11 排除、237 警告、244.72 秒、退出 1。跨日测试夹具未创建固定日期目录，普通 mode=ro 重开后可能留下侧文件。已建目录并将正常读改为 query_only 与授权回调，冻结仍只读，增加替换前后实物检查。六项定向复验通过，新增 14 行、跨进程同步竞争和失败落盘三项复验通过。最终结果见表。

## 8. 工作树与改动清单

main，HEAD `e946a16e24471e824702bffc9e45a86754a606db`。交接前遗留 134 个跟踪差异和 60 个未跟踪。交接新增 4 份文档并修改 4 份原未跟踪文档，1-R 起点 134 / 64。按接管记录划分，未提交变更无法从 Git 证明个人作者。起点 450 份文件逐项比较。最终 136 / 68，暂存为空，无删除。git diff --binary 摘要从 `ffd3a5d2f68003f886417c5a3b3c87922dedf533a2ec2c951a72d2c4686deee1` 变为 `07c24d210624ec78ca07d6b56958d3ce5ac2b1853ced3265322772d0866a52d5`。含历史差异的普通统计为 136 文件，+11179 / −1599，不能直接当作本轮行数。

本轮修改 19 份已有源码、配置或测试，新增 3 份。另修改原有 5 份未跟踪文档并新增本报告，共涉及 28 份。表列文件散列前 16 位用于定位，实际按完整 SHA-256 比对。

| 路径 | 1-R 前 | 1-R 后 |
|---|---|---|
| backend/app/database.py | f124afd83723b629 | 6cf28f5ac841754e |
| backend/app/main.py | 9607a80634f47489 | dd0816865657d071 |
| backend/app/plugins/manager.py | c3abab4f26b87846 | a39fe629f6c831b8 |
| backend/app/routers/backup.py | dcc43c3eae611386 | 069f07e05c602ea3 |
| backend/app/routers/system.py | 09c2a9ad2e0c2c1c | 208f822106ed2e6e |
| backend/app/services/backup_service.py | bc19a814a8e142f0 | bc2fa7171cfd557c |
| backend/app/services/import_tx_service.py | ce96103288317934 | 8aed7d71467b684d |
| backend/app/services/system_backup_service.py | e6f85e447f25dcd9 | 27df1d152116e484 |
| backend/app/utils/maintenance_gate.py | 8fc74227091bd2a1 | f93b998cb6e53e73 |
| backend/app/utils/safe_archive.py | 07b7afd28e025a34 | d697bc39e19b4f2b |
| docker-compose.yml | 1146602241005338 | 34fb47fc9b959fd1 |
| frontend/js/api.js | 28b8739fd75c5b1d | bb42996ea5551b7a |
| frontend/js/components/modal.js | 222efc8ddccc1ae2 | ce3754d1e4e03ff6 |
| frontend/js/import-recovery.js | 新增 | 138fd9c47497bc81 |
| frontend/js/pages/settings.js | f9d7c3580770896b | ae0490960a1982cf |
| tests/import_recovery.html | 新增 | b0a96e01ab67739b |
| tests/test_batch2a_foundation.py | 4df52b2cdf413021 | 9ea06c7af4d559fd |
| tests/test_cross_process_maintenance_gate.py | 67ea17748929d652 | ef7e8933bbb53e75 |
| tests/test_frontend_smoke.py | 8e7862c75f06a496 | 731efff621924b1c |
| tests/test_import_recovery_browser.py | 新增 | 019520a7eec4f1fa |
| tests/test_sqlite_connection_lifecycle.py | 9c8b9d262861b56c | 12bd3db5a6d133d9 |
| tests/test_zip_import_tx_and_recovery.py | d3c19bbea89a576b | a6407f71969b7572 |

文档为 docs/PROJECT_STATUS.md、docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md、docs/02-architecture/PHASE2_1_B_BATCH2_RISK_REGISTER.md、docs/01-audit/TECH_DEBT.md、CHANGELOG.md 和本报告。AGENTS.md、开发流程、接管报告、原实施报告、总体计划未改。未暂存、提交、推送或覆盖原工作树。

## 9. 生产保护复核

A 为 2026-12-13T17:48:23.007632+08:00，B 为 2026-12-14T07:01:13.068646+08:00，均为上海时间。采用[交接报告 §6](CODEX_HANDOVER_REPORT.md#baseline) 的同一采样算法。路径和文件分别取 SHA-256，按相对路径摘要排序后对紧凑 JSON 求哈希。worklog 两端清单与交接报告所列 28 对逐项相同，增删改均为 0。附件仅在无侧文件时用 mode=ro&immutable=1 读取按 id 排序的历史三字段，关闭后复核库文件和侧文件。未读密钥内容。

| 对象 | A → B | SHA-256 或指纹 |
|---|---|---|
| data/worklog.db | 839680 → 839680 B，mtime 均为 2026-12-13T15:38:48.395709+08:00，纳秒时间戳 1797147528395709000 | fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc |
| WAL / SHM / journal | 两端均未见 | 无 |
| attachments | 14 → 14 | 7cb09f081e2908e47c30aa5e54f71ba7e745270aefcbbb7afd4ef01461b3c304 |
| backend/data/worklog.db | 462848 → 462848 B，mtime 相同 | f8fcb16395b57e9b0fab84cb6ea02a0c96d752ed771bf4ce12ab71ecd582a071 |
| worklog | 28 → 28 文件，18360209 B | 6535e647fe0078662500db6f37e073c38634d50fc47eca73ba8e7f1f3815637f |
| data/backups | 4 → 4 文件，57979181 B | fcc6f982023557a6325143e57919c7989406c116d9154769082822b3c15c7020 |
| data/webdav | 28 → 28 文件，18360209 B | 6535e647fe0078662500db6f37e073c38634d50fc47eca73ba8e7f1f3815637f |
| data/webdav/.sync/archive | 657 → 657 文件，19436152 B | e53004e900e4426ca80fb9d9d9e39c40234ab31545705084e1a126f14103486c |
| data/custom_plugins | 0 → 0 文件，0 B | 4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945 |
| data/plugins | 50 → 50 文件，5479004 → 5478836 B。直属目录 66 → 66，live-hot-* 35 → 35 | a870a8e1db20de615df3a9a12373a6c66edfa81ae1ed2c808f233e998817203c → 56916c2f82694858039959ddd7baf10e36083a322ad80430cf60f99ee58c7648 |

**后台活动。** 插件目录指纹有变化。按 A 后的文件 mtime 检查，命中 daily-hotspots/sources.json 与 items.json。来源记录最新抓取为 12-14 05:51:56，两个缓存于 05:52:02 写入，分别为 7 个来源及 500 条缓存。与 plugins/daily-hotspots/backend/entry.py 的 _scheduled_fetch、_run_fetch_batch 顺序写两文件和默认 120 分钟周期相符。未见 live-hot-* 文件在该时段写入。此归因依据时间、缓存元数据及代码，未做系统调用跟踪。初始插件样本保留目录汇总指纹，没有单独存储每个插件文件的旧内容。

同步最近完成从 2026-12-13T17:45:44+08:00 更新到 2026-12-14T06:57:11+08:00，状态 success，失败 0，源和活跃区均为 28。rclone.log、sync.log、sync-baseline.json、sync-state.json 变化，sync-manifest.json、sync.lock、worklog.log 内容不变。符合原有后台同步，未手动触发。应用测试没有使用生产路径、模型凭据或生产 WebDAV。两个采样点不能排除区间内瞬时变化。

**容器。** 两次定向 inspect 的容器及镜像完整 ID 与交接报告 §6 相同，以下列前 12 位。backend f45e9c9de0d6 / 30dd97144acf，running/healthy。sync 2c78b5432e77 / 212cfa0fa6c1、webdav cb7327667533 / 8bced3de42b4 均 running，无健康检查。三者均未实际挂载目标 Secret，sync 对工作区只读。本轮没有部署、启停或重建。

## 10. 门禁、技术状态与剩余边界

| 门禁 | 结果 | 核验依据 |
|---|---|---|
| G01 九项实现 | 通过 | 下表及 §3 |
| G02 受管入口 | 通过 | 活库直接调用复核、代理及插件测试 |
| G03 既有查询屏障 | 通过 | D 取行、执行与关闭竞态 |
| G04 替换前排空 | 通过 | D、T、W，排空失败无替换 |
| G05 请求隔离 | 通过 | G 协程、线程、进程及 P |
| G06 启动顺序 | 通过 | G 冻结与 H 实际未完成事务 |
| G07 生产密钥策略 | 通过，离线 | §3、B/S，不含真实挂载 |
| G08 双恢复 | 通过 | C、H、L、U |
| G09 证据冲突 | 通过 | E、J |
| G10 解锁门槛 | 通过 | M、U、E |
| G11 强制窗口 | 通过 | §5 逐项对应 |
| G12 真实终止与竞争 | 通过 | G、C、B8、R、P |
| G13 前端 | 通过 | F、Z 编号关联 |
| G14 专项 | 通过 | §7 分组均退出 0 |
| G15 离线回归 | 通过 | §7 最新全量 |
| G16 模块一 P0 | 通过 | 已核验范围未发现剩余强制缺口 |
| G17 生产保护 | 通过 | §9，缓存和同步活动单列 |
| G18 未部署 | 通过 | 容器、镜像和启动时间一致 |
| G19 后续模块未启动 | 通过 | §8 文件与职责清单 |
| G20 状态同步 | 通过 | 本报告及五份既有文档 |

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

**原缺陷归属。** DEF-B2-01 双恢复、03 密钥、04 故障细分、05 跨进程及 07 SQLite 的本模块要求离线通过。02 只核验当前锁序，附件事务依赖 WM4。06 仅核验完整备份与插件写互斥，安装升级及运行态回滚归 WM2。08 附件事务归 WM4，09 通知迁移归 WM3。保留其他模块及生产门禁。

**剩余边界。** 逐次预检历史归档及全表逻辑摘要会增加 I/O、内存和维护时间，生产规模未压测。需要保留事务目录和快照。未知结果只允许核验，若请求实际上未达服务器且无记录，应先核对日志，不能推断失败后重发。Chrome 专项依赖可用 Chromium 和本机端口。生产 Python 3.11、同宿主机实际挂载与跨文件系统、受限磁盘真实 ENOSPC、断电及未遵循协议的独立 SQLite 进程均未实测。

**下一步与停止。** 可提交用户正式验收。模块二、三已取得本模块的离线前置证据，仍须按计划独立授权。生产需完成后续整体门禁、单 Worker 和卷权限检查、backend 独占只读 Secret、容器内两份历史加密包兼容检查、独立可回退恢复点、恢复演练和上线授权。OFFSITE-01～03 继续 DEFERRED_WAITING_FOR_RESOURCES，继承延期决定，未做远端上传或恢复。

本轮止于 Module 1-R。未执行 Module 2～5、生产部署、生产写入、迁移、同步触发、外传或 Git 发布。用户 NOT_REVIEWED，生产 NOT_DEPLOYED。
