# Phase 2.1-B：数据操作安全加固实施前核查（PHASE2_1_B_PRECHECK）

> **审计日期**：2026-12-13  
> **审计范围**：Strictly Read-Only 对 `pull_merge`、ZIP 导入/解压安全、生产路径隔离、数据一致性与通知机制的当前真实源码与数据库状态进行核查。  
> **合规声明**：未修改任何生产代码、数据库 Schema、用户 Markdown/附件或 `.sync/archive/`；严守边界，未尝试修复或推测已知 `attachments` 历史 `original_name` / `created_at` 异常。

---

## 1. 当前实证基线核查

| 检查域 | 实测现状 | 依据位置 |
| --- | --- | --- |
| **生产数据库只读核验** | `PRAGMA foreign_key_check` = `[]`（0 断链）；`notification_channels=0`、`notification_logs=0`；`attachments=14`（14/14 存在且磁盘文件均在，`record_id IS NULL`） | `./data/worklog.db` (`mode=ro`) |
| **通知日志表约束实证** | `sqlite_master` 显示 `CHECK (event_type IN ('daily_summary', 'overdue_reminder', 'test'))`，`status IN ('success', 'failed')` | [database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py#L347-L358) |
| **`pull_merge` 锁与覆盖现状** | Phase 2.1-A 已接入 `SyncService._sync_lock` 与单文件落盘前 `live_sha` 复核，但仍存在下载中途失败部分落盘、`rebuild_index()` 在失败后照常执行、以及业务写接口与 `pull_merge` 未统一锁协调的问题 | [sync_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/sync_service.py#L625-L734) |
| **`import_zip` 解压与恢复现状** | `BackupService.import_zip()` 仍直接 `zf.read(info)` 写入 `self.settings.root_path`：无预快照、无暂存目录、无压缩比/单文件/总量限制、不检符号链接、`lstrip("/")` 仅去前导斜杠而非拒绝绝对路径 | [backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py#L70-L98) |
| **配置与路径隔离现状** | `Settings` 使用 `SettingsConfigDict(env_file=".env", extra="ignore")`，模块 `app.main` 导入时立即执行 `create_app()`；除 Phase 2.0.1 新增的 `SystemBackupService` 外，其余恢复/重建/初始化服务无生产路径护栏或工作区身份标记 | [config.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/config.py#L19-L51), [main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py#L198) |
| **插件包解压对比** | `PluginManager.install_zip()` 已具备符号链接阻断、5MB 包上限及 `.staging-{id}` 暂存替换，但仍缺少解压后总量上限与重复条目名检测 | [manager.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/plugins/manager.py#L1040-L1117) |
| **通知机制与同步故障联动** | `NotificationService.send_custom` 默认用 `event_type="plugin_event"` 会触发数据库 `CHECK` 约束崩溃；`_scheduler_loop` 不监听 `sync-state.json` 失败；定时推送在发前先写 `last_*_push_date` 导致失败不重试 | [notification_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/notification_service.py#L686-L690,L745-L787), [main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py#L75-L107) |

---

## 2. 六大审计域核心结论摘要

1. **`pull_merge`（3.1）**：并发锁已与 `sync.sh` 打通，但缺少“全量拉取至暂存区后再原子应用”与失败回滚机制，且与普通 CRUD 服务并发时仍有落盘间隙。
2. **ZIP 导入（3.2）**：属于高危操作缺口——`import_zip` 缺乏导前快照、缺原子暂存与失败回滚、缺导入后完整性校验，且目前会触发全库 `rebuild_index` 抹除不可重建元数据。
3. **生产路径保护（3.3）**：`Settings` 的 `extra="ignore"` 静默丢参及无目录身份校验，仍是测试或运维脚本误伤生产环境的根因。
4. **ZIP 解压安全（3.4）**：`BackupService.import_zip` 对 ZIP 炸弹、符号链接、绝对路径、重复路径、反斜杠均无防线。
5. **数据一致性（3.5）**：`rebuild_index` 在 `PRAGMA foreign_keys=ON` 下遇单条悬空外键即全库崩溃；父实体删除、`TagRepo` 改名、附件删改均未形成“Markdown <-> SQLite”双向闭环。
6. **通知机制（3.6）**：`notification_logs` `CHECK` 约束与服务调用契约直接冲突，同步/备份失败无主动推送通路，调度先落状态再发送造成失推漏推与静默失败。
