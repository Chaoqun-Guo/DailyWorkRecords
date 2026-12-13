# Phase 2.1-B：数据操作与通知机制安全加固整改方案（PHASE2_1_B_REMEDIATION_PLAN）

> **规划原则**：按 **P0 -> P1 -> P2** 分层分批落地，遵循“先保路径隔离与防炸弹护栏 -> 再修复原子性导入/合并与通知数据库约束 -> 最后对齐双向一致性与清理冗余”。每批改动均附带独立回滚策略与清晰验收标准，**本阶段暂不执行任何生产代码编辑或数据库迁移**。

---

## 一、整改分组、依赖关系与实施顺序

```text
[Batch 1 / P0 基座] R21B-004 生产路径保护 & Settings 校验
       │
       ├──► [Batch 2 / P0 导入安全] R21B-002 导入前快照 + R21B-003/016 ZIP 解压安全 + R21B-008 导入后核验
       │
       ├──► [Batch 3 / P0 合并与一致性] R21B-001/007 pull_merge 暂存原子回滚 + R21B-005/009/013 索引/外键/附件/清理加固
       │
       └──► [Batch 4 / P0-P1 通知体系] R21B-006 DB CHECK 迁移 ──► R21B-010 同步/备份故障告警 + R21B-011/012/014/015 调度与重试可靠性
                                                                       │
                                                                       ▼
                                                        [Batch 5 / P2 收尾] R21B-017 SystemInit 修复 + R21B-018 回收站接口收口
```

---

## 二、分阶段详细整改方案与验收标准

### Batch 1（P0）：工作区环境标识与 `Settings` 生产路径硬防线
- **涵盖编号**：`R21B-004`
- **具体改造**：
  1. 在 [config.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/config.py) 为 `Settings` 增加前置校验器：显式检测并拒绝常见误传字段名（如 `root_dir`, `data_dir`, `db_path`）抛 `ValueError`，防止静默回退到 `./worklog` / `./data`（仍允许 `.env` 中无关系统变量通过 `extra="ignore"` 存在）。
  2. 为 `./data/.worklog-env.json` / `app_config` 建立工作区角色声明，并在 `BackupService.import_zip`、`restore_local_backup`、`SystemInitService.initialize` 等高危入口统一复用生产路径/防测试误写校验。
  3. 同步修正 `tests/test_subproject_d.py:13` 等模块顶层导入，防止 `pytest --collect-only` 在 fixture 生效前创建宿主 `worklog.log`。
- **回滚方案**：恢复 `config.py` 与 `test_subproject_d.py` 原始 git 改动即可秒级回退，无 DB 与文件结构变更。
- **验收标准**：`Settings(root_dir="/tmp/x")` 必报错；`pytest --collect-only` 不修改宿主 `./data/` 与 `./worklog/`；已有 `227` 离线测试全过。

### Batch 2（P0）：ZIP 解压安全加固与可回滚导入重构
- **涵盖编号**：`R21B-002`, `R21B-003`, `R21B-008`, `R21B-016`
- **具体改造**：
  1. 抽取统一 `safe_extract_zip_to_staging()` 工具（覆盖 `BackupService.import_zip` 与 `PluginManager.install_zip`）：
     - 拒绝以 `/`、`\` 开头或包含 `..`、`\x00`、盘符与重复路径的条目；
     - 拒绝 `stat.S_ISLNK`、FIFO、设备文件及非常规条目；
     - 实施分块流式读取与硬限制：条目数 `<= 50,000`、单文件 `<= 512 MiB`、总解压 `<= 2 GiB`、最大压缩比保护（`<= 100:1` 当解压 > `10 MiB` 时拒绝，彻底杜绝 ZIP 炸弹 OOM）；
     - 全量解压至隔离 `.staging-import-*` 临时目录，验证全部条目成功后才执行置换。
  2. 导入前快照与失败回滚：
     - `import_zip` 开始覆盖目标前，在本地目录自动创建一个带隔离保护的“导入前全量还原点”（含 `worklog/` 内容 + SQLite `Connection.backup()` 快照，避免仅靠内容 ZIP 丢元数据）；
     - 对 `./worklog` 实施事务化替换，若阶段中任何步骤（写入或 `rebuild_index` 或 `PRAGMA integrity_check`）异常，立即用还原点恢复 `worklog/` 与 `worklog.db`。
  3. 导入收尾强制运行 `PRAGMA integrity_check == 'ok'` 与 `IntegrityService.check()` 并写入结果报告。
- **回滚方案**：仅改动服务层与新工具函数，无 DB DDL 变化；回滚代码即可恢复原行为。
- **验收标准**：新增并运行 ZIP 炸弹、符号链接、绝对路径、重复路径、中断回滚与导入前快照验证测试全部通过。

### Batch 3（P0 / P1）：`pull_merge` 暂存回滚与数据双向一致性闭环
- **涵盖编号**：`R21B-001`, `R21B-005`, `R21B-007`, `R21B-009`, `R21B-013`, `R21B-018`
- **具体改造**：
  1. 重构 `SyncService.pull_merge()`：全部远端待更新/拉取文件先下载并 SHA-256 校验到临时暂存区（避免第 N 个文件 HTTP 失败导致前 N-1 个落盘而无法撤回）；进入最终应用阶段时持有 `_sync_lock`，与实体写操作共享目录锁或按原值快照做失败回滚；若本地与远端内容相等不再产生冗余 `.conflict`。
  2. 修复 `rebuild_index()`：遇到 Markdown 内已失效的 `project_id`/`task_id`/`problem_id` 时先验证目标是否存在，不存在则置空 SQL 字段并写入 `errors` 报告而非让单条孤立记录引发全事务 `IntegrityError` 崩盘；Step 12 附件重建同步扫描正文 `/api/v1/attachments/{id}` 绑定 `record_id`（不改动现有生产数据）。
  3. 修复双向同步缺口：`RecordService.update_record` 补齐移除附件解绑；`AttachmentService.delete_attachment` 调整为校验/更新关联与 DB 后安全删文件；扩充 `IntegrityService.check()` 覆盖全部 6 张表外键、附件文件与 5 张 FTS5 虚表比对；统一收口 `TrashService` 清理逻辑，补全 `versions/{id}` 与 `wikilinks`/`share_links` 级联删除。
- **回滚方案**：纯应用逻辑层补丁，可通过 `git` 精准回退；如引入实体写锁，确保锁文件仅位于 `logs/` 且异常可由内核释放。
- **验收标准**：中途断网回滚测试、高并发覆盖保护测试、脏外键容错重建测试、`IntegrityService` 全外键检测与 Trash 彻底清理单测全过。

### Batch 4（P0 / P1）：通知数据库迁移、故障主动告警与调度可靠性升级
- **涵盖编号**：`R21B-006`, `R21B-010`, `R21B-011`, `R21B-012`, `R21B-014`, `R21B-015`
- **具体改造**：
  1. **非破坏性 SQLite Schema 迁移**：为 `notification_logs` 增加版本迁移（读取现行表定义，创建 `notification_logs_new` 放宽 `event_type CHECK` 支持 `'daily_summary', 'overdue_reminder', 'test', 'plugin_event', 'sync_alert', 'backup_alert', 'system_alert'` -> 全量拷贝既有行 -> 原表重命名切换 -> 重建索引 -> `PRAGMA integrity_check`；**实施迁移前必先生成一次完整加密系统冷备份！**）。
  2. **同步与备份故障主动通知**：在 `_scheduler_loop` 引入轻量状态观测，当 `sync-state.json` 或备份状态出现新失败/熔断时，触发去重后的 `sync_alert` / `backup_alert` 通知（带错误码指纹防连续刷屏）。
  3. **调度可靠投递与重试**：`run_pending_schedules()` 改为“当前时间已到或超过设定时间窗口且当日未成功推送”；使用 DB 原子条件更新防并发重发；仅当投递存在成功通道或确认无启用通道时写入 `last_*_push_date`，失败保留重试机会；修正 `_send_email` 非 SSL 模式硬编码 `starttls()`；`build_daily_summary` 取消 100 条分页上限，API 准确反馈全部失败状态。
- **回滚方案**：如 DB 迁移出错，使用迁移前系统加密备份直接还原 `worklog.db`；逻辑部分纯代码回退。
- **验收标准**：`plugin_event`/`sync_alert`/`backup_alert` 写入 `notification_logs` 无 `IntegrityError`；模拟同步失败 30s 调度可自动告警并防刷屏；模拟渠道超时后二次调度可成功补发；全套通知测试全过。

### Batch 5（P2）：系统重置收口与冗余清理
- **涵盖编号**：`R21B-017`, `R21B-018`
- **具体改造**：修正 `SystemInitService._SYSTEM_PREF_KEYS` 为 `"system:llm_config"`, `"dashboard:modules"`, `"plugins:nav_prefs"`；要求 `/system/initialize` 必须提供有效 `confirm_text` 或 `admin_password`；在确认无消费方后移除重复回收站实现与死表写入。
- **回滚方案**：标准代码回退，不删已有数据。
- **验收标准**：`test_system_init.py` 验证漏参数拦截及仪表盘/插件导航配置正确重置。

---

## 三、待用户确认的实施前提

1. **授权开始 Batch 1–3（纯代码重构，不改数据库 Schema）** 与 **Batch 4（涉及 `notification_logs` SQLite 表迁移）**？
2. 明确通知迁移前是否自动调用 `SystemBackupService` 再留存一份最新加密还原点？
3. 本计划是否严格限定在不触动已知 `attachments` 历史 `original_name` / `created_at` 数据、不动 `.sync/archive/`、不开启异地上传的边界内执行？
