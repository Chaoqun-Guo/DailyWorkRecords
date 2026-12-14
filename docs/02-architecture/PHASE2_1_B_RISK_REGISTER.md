# Phase 2.1-B：数据操作与通知机制安全风险登记册（PHASE2_1_B_RISK_REGISTER）

> **登记规模**：共核实 **18 项** 风险与问题——**P0: 6 项**、**P1: 7 项**、**P2: 5 项**（明确区分“真实漏洞”、“潜在风险”与“代码质量问题”）。全部证据均核对自当前仓库实存源码与 SQLite 结构。

---

## 一、P0 级严重风险（6 项）

### R21B-001：`pull_merge` 中途失败导致部分文件落盘及缺乏跨实体写操作锁协调
- **风险等级 / 性质**：**P0 / 真实漏洞**
- **涉及文件和函数**：`backend/app/services/sync_service.py` -> `SyncService.pull_merge()` (`L625-L734`)；`RecordService` / `TaskService` / `ProblemService` / `KnowledgeService` / `ProjectService`
- **具体代码证据**：`pull_merge()` 在 `for rel in sorted(remote_files):` 下载循环内直接调用 `atomic_write_bytes(target, remote_bytes)` (`L669, L695`) 与 `atomic_write_bytes(conflict_target, ...)` (`L663, L704`)；若第 N 个文件返回 HTTP >= 400 (`L653`) 或网络中断，前 N-1 个文件已被写入 `settings.root_path` 且 `finally` 块依然执行 `rebuild_index()` (`L722-L724`)。同时，普通实体写服务（如 `RecordService.update_record`）未获取 `_sync_lock` 或统一文件写锁，可在 `live_sha` 检查 (`L690`) 与 `atomic_write_bytes` (`L695`) 之间并发写盘。
- **触发条件**：拉取多文件时网络中途中断、或用户同时编辑正被 `pull_merge` 更新的本地文件。
- **可能产生的实际影响**：本地 `worklog/` 处于半合并撕裂状态并重建入库；窄窗口并发编辑仍可能被覆盖丢失。
- **建议整改方案**：① 拉取远端字节至临时暂存目录，全部下载并校验通过后再逐一应用（应用前持 `_sync_lock` 并先留还原点或采用双阶段替换，失败时回滚已覆盖文件）；② 为实体 Markdown 写操作引入轻量实体级/目录写锁协调或统一通过 `worklog` 写入门控。
- **是否需要数据库结构变更**：否。
- **是否影响现有用户数据**：否（仅增强写入原子性）。
- **自动化测试方案**：`mock httpx` 模拟 3 文件拉取到第 3 个文件抛 `502`，断言前 2 个本地文件与 DB 回滚恢复原值；并发线程同时改本地文件断言不丢失任何更新。

### R21B-002：`import_zip` / `restore_local_backup` 导入前缺乏可恢复系统快照且无回滚机制
- **风险等级 / 性质**：**P0 / 真实漏洞**
- **涉及文件和函数**：`backend/app/services/backup_service.py` -> `BackupService.import_zip()` (`L70-L98`)、`restore_local_backup()` (`L708-L711`)；`backend/app/routers/backup.py` -> `import_backup` (`L35-L42`)、`restore_archive` (`L109-L116`)
- **具体代码证据**：`import_zip` 入口直接 `ensure_worklog_dirs(root)` 并覆盖写入文件 (`L92-L94`)，随后调用 `rebuild_index()` (`L96`)，全程未创建任何自动预备份快照；而旧 `export_zip` 本身不包含 `worklog.db` 与 `app_config` 等元数据。
- **触发条件**：用户上传错误/损坏的 ZIP、或从历史本地 ZIP 执行覆盖恢复失败或后悔。
- **可能产生的实际影响**：生产 `./worklog`、附件及依赖 `rebuild_index` 的 SQLite 元数据（`original_name` 等）被不可逆覆盖，无一键回退手段。
- **建议整改方案**：执行任何 ZIP 覆盖导入/恢复前，强制在 `./data/backups/` 生成“导入前完整还原点”（包含 `worklog/` + SQLite `.backup()` 一致性快照或 `SystemBackupService` 加密快照，不要求用户额外口令时至少做隔离带内本地快照目录 + 元数据备份），在失败时自动回滚并保留还原点。
- **是否需要数据库结构变更**：否。
- **是否影响现有用户数据**：否。
- **自动化测试方案**：上传合法/半损 ZIP 触发导入，验证导入前 `pre-import` 还原点自动产生，且在 `rebuild_index` 抛异常时原 `worklog` 与 `worklog.db` 完整回滚还原。

### R21B-003：`import_zip` 缺乏 ZIP 炸弹限制、符号链接检测、绝对路径拒绝、重复条目检查与暂存原子解压
- **风险等级 / 性质**：**P0 / 真实漏洞**
- **涉及文件和函数**：`backend/app/services/backup_service.py` -> `BackupService.import_zip()` (`L70-L98`)
- **具体代码证据**：① `L84` `name = info.filename.lstrip("/")` 剥离前导 `/` 而非拒绝绝对路径，也未替换 `\` 反斜杠或检查 `\x00`；② 未检查 `(info.external_attr >> 16) & 0o170000` 是否为 `stat.S_IFLNK`（符号链接）或特殊设备文件；③ 未校验文件数量上限、单文件解压上限、累计解压字节上限及压缩比，`L93` 直接 `zf.read(info)` 一次性读入全部解压字节（ZIP 炸弹直接 OOM）；④ 未校验重复文件名；⑤ 直接写入 `root` 而非先写入临时暂存区校验通过后再移动。
- **触发条件**：恶意或损坏 ZIP 包（如含 `../`、`/abs`、`\`、符号链接、重复路径、超高压缩比载荷、>50,000 条目）。
- **可能产生的实际影响**：内存耗尽拒绝服务 (DoS)、写入符号链接突破 `safe_join`、中断时破坏部分工作区文件。
- **建议整改方案**：引入与 `SystemBackupService` 同等级别的 ZIP 安全验证器（绝对路径/反斜杠/`..`/符号链接/重复名零容忍、流式分块解压计数限制压缩比与总上限、先解入临时目录全部校验通过后才切换/同步至目标目录）。
- **是否需要数据库结构变更**：否。
- **是否影响现有用户数据**：否。
- **自动化测试方案**：分别构造 ZIP 炸弹（高压缩比/超总量）、符号链接成员、绝对路径 `/etc/x`、`a\..\b`、重复路径、超出文件数上限与第 2 项损坏触发回滚用例。

### R21B-004：`Settings` 配置静默忽略错参并加载 `.env` 默认落入生产路径，且高危数据操作缺乏工作区身份防线
- **风险等级 / 性质**：**P0 / 真实漏洞**
- **涉及文件和函数**：`backend/app/config.py` -> `Settings` (`L19-L51`)；`backend/app/main.py` (`L61-L65, L198`)；`tests/test_subproject_d.py` (`L13`)；`BackupService.import_zip` / `rebuild_index` / `SystemInitService`
- **具体代码证据**：`Settings` 定义 `SettingsConfigDict(env_file=".env", extra="ignore")` 且默认 `worklog_root="./worklog"`、`worklog_data_dir="./data"`。曾直接引发 Phase 2.0 传递 `Settings(root_dir=..., data_dir=...)` 被静默忽略从而改写生产库与 `./worklog/`；此外 `main.py:198` 模块导入即运行 `create_app()` 写入宿主 `./data/logs/worklog.log`。除 `SystemBackupService` 外，其他导入/重建/初始化方法均没有禁止测试代码覆盖生产路径的校验。
- **触发条件**：测试脚本/维护脚本误传字段名（`root_dir`）、在未设隔离环境变量时导入 `app.main`，或在非生产预期下执行还原/初始化。
- **可能产生的实际影响**：测试或错误脚本直接覆写、重建或清空真实用户生产数据与数据库元数据。
- **建议整改方案**：① 在 `Settings` 添加显式参数拦截（拒绝误传 `root_dir`/`data_dir` 等已知易混淆关键字并告警/报错，同时保留对未知外部 `.env` 变量兼容性）；② 延迟或受控初始化 `main.py` 全局 `app`（或修正 `test_subproject_d.py:13` 等顶层导入）；③ 为 `./worklog/` 与 `./data/` 引入环境身份标识文件（例如 `.worklog-env.json` 标记 `environment="production"`）并在核心恢复/导入/初始化入口增设受保护路径与确认防线。
- **是否需要数据库结构变更**：否（`app_config` 可增加可选键值，无需改表 DDL）。
- **是否影响现有用户数据**：否（只增安全护栏）。
- **自动化测试方案**：单测传 `Settings(root_dir="/tmp/x")` 必须显式抛出 `ValidationError`/`ValueError` 而不是静默回退 `./worklog`；单测验证未显式授权时恢复/导入接口拒绝从测试环境写入标记为生产路径的目录。

### R21B-005：`rebuild_index` 遇单条悬空外键导致整库重建崩溃，且标签/父删/附件未能双向同步至 Markdown
- **风险等级 / 性质**：**P0 / 真实漏洞**
- **涉及文件和函数**：`backend/app/services/backup_service.py` -> `rebuild_index()` (`L100-L536`)；`TrashService.permanent_delete()` (`trash_service.py:112-L168`)；`TagRepo.update_tag()` / `delete_or_merge_tag()` (`tag_repo.py:126-L168`)
- **具体代码证据**：`Database.connect()` 每次开启 `PRAGMA foreign_keys = ON`，`rebuild_index` 在单一大事务内直接用 Frontmatter 中的 `project_id`/`task_id`/`problem_id` 插入 SQLite (`L354`)，一旦任一被删除或手工编辑的 Markdown 残留已消失的外键 ID，`sqlite3.IntegrityError` 将回滚全部重建；同时 `TrashService` 彻底删除父实体或 `TagRepo` 重命名/合并标签只改 SQLite 不写回受影响子/关联 Markdown Frontmatter。
- **触发条件**：导入旧 ZIP 中存在已删除项目关联的记录，或重命名标签后执行索引重建。
- **可能产生的实际影响**：`import_zip` / `rebuild_index` 全盘失败；或标签改名/合并/解除关联在重建后回滚丢失。
- **建议整改方案**：① `TagService` 与 `TrashService` 修改关联或标签时先行写回受影响 Markdown Frontmatter 再更新 SQLite；② `rebuild_index()` 在插入子记录前检查已加载的实体 ID 集合，若遇到孤立外键则记入 `warnings`/`errors` 并按策略清理或置空（避免单条坏数据阻断整库重建），导入/重建结束后强制执行 `PRAGMA integrity_check`。
- **是否需要数据库结构变更**：否。
- **是否影响现有用户数据**：仅在后续修复标签/清理时影响对应 Frontmatter；**现有异常附件元数据和生产库本阶段不作改动**。
- **自动化测试方案**：构造含不存在 `project_id` 的 Markdown 执行 `rebuild_index()` 断言不崩溃且上报断链；构造标签改名后执行 `rebuild_index()` 断言保留新标签名。

### R21B-006：`notification_logs.event_type` 数据库 `CHECK` 约束与插件/系统事件直接冲突引发崩溃
- **风险等级 / 性质**：**P0 / 真实漏洞**
- **涉及文件和函数**：`backend/app/database.py` (`L347-L358`)；`backend/app/services/notification_service.py` -> `send_custom()` (`L686-L690`)；`backend/app/plugins/manager.py` -> `_PluginNotifySDK.send()` (`L139-L140`)
- **具体代码证据**：`notification_logs` 表硬编码 `CHECK (event_type IN ('daily_summary', 'overdue_reminder', 'test'))`，而 `send_custom` 默认参数为 `event_type="plugin_event"` 并写入该表 (`L503`)，在存在启用的通知渠道时必然触发 `sqlite3.IntegrityError: CHECK constraint failed: event_type`。
- **触发条件**：任意插件通过 `ctx.notify.send(...)` 发送自定义通知，或系统尝试将同步/备份失败告警写入通知日志（只要数据库中存在至少 1 条启用渠道）。
- **可能产生的实际影响**：插件自动化通知与系统故障告警彻底不可用并抛出 500 数据库异常。
- **建议整改方案**：编写安全的非破坏性 SQLite 迁移（新建过渡表迁移既有行 `INSERT INTO ... SELECT ...` 并扩展允许枚举：`daily_summary`, `overdue_reminder`, `test`, `plugin_event`, `sync_alert`, `backup_alert`, `system_alert`），并在服务层/Schema 明确白名单校验。
- **是否需要数据库结构变更**：**是**（需对 `notification_logs` 执行建新表拷贝迁移以放宽 `CHECK` 约束）。
- **是否影响现有用户数据**：否（现库 `notification_logs=0`，但迁移脚本必须安全兼容任意现有数据无损拷贝）。
- **自动化测试方案**：启用渠道后调用 `send_custom(..., event_type="plugin_event")` 与 `"sync_alert"` 断言投递与 `notification_logs` 落库全成功，并验证历史行升级迁移后无丢失。

---

## 二、P1 级重要风险（7 项）

| 编号 | 等级/性质 | 涉及文件与函数 | 代码证据与触发条件 | 实际影响 | 建议整改方案 | DB 变更 / 影响数据 | 测试方案 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **R21B-007** | **P1 / 潜在风险** | `sync_service.py` (`pull_merge` L644-L725) | `pull_merge` 写 manifest 仅在 `finally` (`L720`)，若中途失败后部分写入，且若本地新建文件与远端同名 (`l_info is None && target.is_file()`) 未先做 SHA 比对就直接生成冲突 | 局部状态不一致及冗余冲突文件 | 改为先暂存下载全部远端变更 -> 批量应用 -> 异常回滚暂存；相等字节时直接复用记录而不生成多余 `.conflict` | 否 / 否 | 模拟同内容并发新建与中途断网验证零冗余冲突与回滚 |
| **R21B-008** | **P1 / 潜在风险** | `backup_service.py` (`import_zip` L70-L98, `rebuild_index`) | `import_zip` 对旧文件不清除、对重建后既不跑 `PRAGMA integrity_check` 也不调用 `IntegrityService.check()` | 导入残余幽灵文件混入索引，潜在数据库异常未检出 | 明确覆盖模式/合并模式，导入完成后强制校验 `PRAGMA integrity_check == 'ok'` 与一致性报告并随响应返回 | 否 / 否 | 验证导入后残余脏文件处理及自动健康验证触发 |
| **R21B-009** | **P1 / 真实漏洞** | `attachment_service.py:76-87`, `record_service.py:292-293`, `backup_service.py:475-500` | ① `RecordService.update_record` 只调用 `bind_to_record` 不解绑旧附件；② `AttachmentService.delete_attachment` 先 `unlink()` 再删 DB，且不清除 Record Markdown Frontmatter；③ `rebuild_index` Step 12 只看 `fm.get("attachments")` 忽略正文附件链接 | 产生孤立附件、`record_id` 悬空或错误丢失引用；文件已删但 DB 删除失败时数据残缺 | 先更新 Markdown 与 DB 再删除物理文件（或事务提交后清理文件并加补偿）；支持附件差量解绑；`rebuild_index` 同时扫描正文 `/api/v1/attachments/{id}` 绑定 `record_id`（不改动现有历史生产数据） | 否 / 否（仅修复代码逻辑，不动现有 14 行历史元数据） | 单测更新记录移除附件后验证 `record_id` 解绑；删附件验证 DB/文件同步 |
| **R21B-010** | **P1 / 真实漏洞** | `main.py:75-107`, `sync/sync.sh`, `notification_service.py` | `_scheduler_loop` 仅跑 `run_pending_schedules()`、`run_scheduled_backup()`、`run_scheduled_tasks()`，完全不监测 `sync-state.json` 的 `status="failed"` 或备份失败状态 | 同步熔断或备份失败后，管理员收不到任何站外告警通知 | 在调度器/状态监听服务引入去重告警机制（依据 `sync-state.json` 时间戳/错误码变化且带冷却时间触发 `sync_alert` / `backup_alert`） | 依赖 R21B-006 / 否 | 单测模拟 `sync-state.json` 状态从 `success` 转为 `failed` 验证触发单次告警并抑制重复刷屏 |
| **R21B-011** | **P1 / 真实漏洞** | `notification_service.py:745-787` (`run_pending_schedules`) | `L763-766` 与 `L776-779` 在 `_dispatch_to_enabled_channels` 之前写入 `last_daily_push_date=today`；且 `hhmm == target_time` 精确分钟比较 | 渠道暂时不可达时当日不会重试导致漏推；重启/调度跨分钟边界漏推 | 改为“当前时间 >= 目标时间且今日未成功送达”触发；仅当至少 1 个渠道投递成功（或明确配置无可用渠道）才标记当日完成，失败则记录退避重试 | 否 / 否 | 模拟第一次 HTTP 超时失败、第二次恢复后验证当日可成功补发；模拟跨分钟重启仍可补发 |
| **R21B-012** | **P1 / 潜在风险** | `notification_service.py:459-505,646-677`, `routers/notifications.py:65-94` | `trigger()` 所有渠道全部失败时仍返回 `200 ok_response`；`insert_log` 与网络发送未做异常隔离导致日志写失败覆盖真实投递结果；`build_daily_summary` 截断 100 条 | 运维/前端误以为推送成功而实际全部失败；大工作量日报消息内容残缺 | 响应体/前端明确透出投递成功/失败明细；日志写入异常降级记录 `logger.error` 而不吞掉渠道真实投递状态；日报摘要解除 100 条截断 | 否 / 否 | 模拟全部渠道失败验证响应/日志精确反映 `failed_count` 与错误状态 |
| **R21B-013** | **P1 / 真实漏洞** | `integrity_service.py:42-48`, `trash_service.py:112-168` | `IntegrityService` 仅查 `records.project_id`，遗漏其余 5 处外键、`attachments` 磁盘存在性、FTS5 一致性检查；`TrashService` 彻底删除遗漏 `versions/{id}/` 与反向 `wikilinks`/`share_links` | 数据损坏后 `integrity-check` 假绿灯；彻底删除产生孤儿版本目录和死链接 | 扩展 `IntegrityService` 检查全部实体外键、附件文件双向存在性及 5 张 FTS5 计数；补全 `TrashService` 级联清理 | 否 / 否 | 单测造孤立附件、断链 `tasks.project_id` 验证均能被 `integrity-check` 精确检出 |

---

## 三、P2 级一般风险与质量改进（5 项）

| 编号 | 等级/性质 | 涉及文件与函数 | 关键证据与影响 | 建议整改方案 | DB 变更 / 影响数据 | 测试方案 |
| --- | --- | --- | --- | --- | --- | --- |
| **R21B-014** | **P2 / 潜在风险** | `notification_service.py:453-454` (`_send_email`) | `use_ssl=False` 时硬编码调用 `server.starttls()`，导致无 TLS 本地/内网测试 SMTP 中继报错 | 增加可选 `use_starttls` 或支持纯 SMTP 回退/配置项 | 否 / 否 | 单测 mock `smtplib.SMTP` 验证开关行为 |
| **R21B-015** | **P2 / 潜在风险** | `notification_service.py:745-787` | 调度状态读取与日期更新非单事务 CAS 检查，若多 worker 并发启动可能在同一分钟发送双份每日推送 | 使用基于数据库事务条件更新/进程锁做防重幂等锁 | 否 / 否 | 并发双线程调 `run_pending_schedules()` 仅发送一次 |
| **R21B-016** | **P2 / 潜在风险** | `plugins/manager.py:1040-1117` (`install_zip`) | 校验了 5MB 压缩包体积、路径穿越与符号链接，但未校验解压后单文件与总大小限制及重复条目 | 为 `install_zip` 补充解压总上限 (`20MB`) 与重复路径名拒绝 | 否 / 否 | 构造重复文件名或解压膨胀插件包验证被拒 |
| **R21B-017** | **P2 / 潜在风险** | `system_init_service.py:150,237,595`, `routers/system.py:192-197` | 清理错键名 `dashboard:layout`（实际 `dashboard:modules`）、漏 `plugins:nav_prefs`；省略确认字段时绕过确认 | 修正键名清单，强制要求必须提供 `confirm_text` 或 `admin_password` 校验 | 否 / 否 | 验证省略确认字段被 400 拒绝且正确重置模块布局键 |
| **R21B-018** | **P2 / 代码质量** | `backup_service.py:538-588` vs `trash_service.py` vs `record_service.py:383-444`, `database.py:152-164` | 3 处重复回收站删除/恢复逻辑口径不一；`record_relations` 表全库只写不读 | 合并收口为统一 `TrashService` 清理接口；待 Phase 3/4 评估后停写废弃 `record_relations` | 否 / 否 | 统一调用方后运行现有回收站全套回归测试 |


## 2026-12-14 综合复核

[更新矩阵](PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#wm5-offline)及[验收报告](PHASE2_1_B_OFFLINE_ACCEPTANCE.md)记录 R21B-001～018 和 DEF-B2-01～09 的本地控制点。插件并发、迁移、附件意图日志、合并撤销及报告级联已验证至离线范围。生产的 Secret、历史包、存量库迁移和真实同步仍未验收。

用户确认本地空工作区为主动初始化结果。远端仍保留旧内容，SOURCE_EMPTY 已阻断同步。保持原状，禁止将远端自动视为恢复源或删除目标。新旧数据共存和远端留存策略需要单独确认。同步脚本变更不会随仅重建 backend 生效。
