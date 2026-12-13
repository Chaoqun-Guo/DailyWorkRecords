# AGENTS.md

# Personal Work & Knowledge Management System

## 1. Project Mission

This project is a personal work management and knowledge management system.

The system must provide an integrated workflow covering:

Capture → Organize → Execute → Review → Knowledge Accumulation → Retrieval.

It is not a collection of independent CRUD modules.

All modules must cooperate through consistent business entities, explicit service contracts, and reliable data relationships.

## 2. Existing Architecture Preservation

Before making architectural or implementation changes:

1. Inspect the actual repository structure.
2. Identify the existing technology stack.
3. Read existing architecture and business documentation.
4. Identify working features and existing data.
5. Compare actual implementation with the approved requirements.
6. Never assume that the planned architecture matches the current implementation.

Preserve existing working functionality unless a documented migration is approved.

## 3. Technology Constraints

The established project baseline is:

- Python with Conda.
- FastAPI backend.
- SQLite for metadata and rebuildable indexes.
- Markdown files as the authoritative source for note and knowledge content.
- HTML, CSS and native JavaScript frontend.
- FastAPI-hosted static frontend.
- Docker Compose deployment.
- ./worklog for Markdown content and attachments.
- ./data for SQLite and application metadata.
- Separate rclone synchronization container.
- WebDAV as the remote backup destination.

Do not replace these technologies without explicit approval.

Do not introduce a frontend framework, microservices, distributed message broker, or additional database without demonstrating a concrete requirement.

## 4. Business Architecture

The system includes:

- Dashboard
- Inbox
- Notes
- Tasks
- Projects
- Problems
- Reports
- Knowledge
- Search
- Settings

These modules are logically connected.

Every feature must identify:

- Its business owner.
- Its input and output.
- Its related entities.
- Its dependent modules.
- Its state transitions.
- Its persistence behavior.
- Its downstream effects.

## 5. Business Closure

A feature is not complete merely because its UI or API exists.

A complete feature must include:

- Real user interaction.
- Input validation.
- Business logic.
- Data persistence.
- Correct state transitions.
- Cross-module integration where required.
- Success and failure feedback.
- Logging.
- Appropriate tests.

## 6. Data Ownership and Integrity

Markdown files are authoritative for note and knowledge content.

SQLite stores metadata, relationships, application state where appropriate, and rebuildable search indexes.

Never silently create conflicting sources of truth.

All file and index updates must have a documented consistency and recovery strategy.

Never allow the synchronization container to modify the source worklog directory.

Do not delete, overwrite, or migrate existing user data without backup and explicit approval.

## 7. Module Integration

Use explicit service interfaces for synchronous business operations.

Use lightweight application-level events where asynchronous decoupling is beneficial.

Use workflow orchestration only for multi-step business processes that require it.

Avoid unnecessary direct module dependencies and circular imports.

Do not make every module depend on every other module.

## 8. API and Frontend Contracts

Maintain consistent API request and response schemas.

Frontend behavior must reflect actual backend results.

Handle loading, empty, success, validation-error, server-error, and retry states.

Never simulate successful operations when the backend operation failed.

Avoid duplicate API implementations and inconsistent endpoint conventions.

## 9. Change Management

Before implementation:

1. Inspect the relevant code.
2. Identify affected modules.
3. Explain the proposed changes.
4. Identify data migration risks.
5. Define acceptance criteria.

After implementation:

1. Run relevant tests.
2. Verify API behavior.
3. Verify database persistence.
4. Verify cross-module effects.
5. Verify UI behavior.
6. Run regression tests.
7. Update documentation.

Keep changes small, reviewable, and reversible.

## 10. Definition of Done

A feature can only be marked VERIFIED when:

- The actual user workflow works.
- Backend execution is real.
- Data persistence is correct.
- Related modules behave correctly.
- Failure scenarios are handled.
- Relevant automated tests pass.
- End-to-end verification has evidence.

Never claim success based only on generated code or successful page rendering.

## 11. Reporting

For every implementation task, report:

- Completed functionality.
- Modified files.
- API changes.
- Database changes.
- Module integration changes.
- Tests executed.
- Test results.
- Known limitations.
- Remaining risks.

Do not hide incomplete work.

## 12. Codex 接管后的工作入口

以上第 1–11 节继续有效。先读本文件、[项目状态](docs/PROJECT_STATUS.md)、[开发与验收流程](docs/DEVELOPMENT_WORKFLOW.md)和任务相关设计，再查分支、HEAD、暂存、未暂存与未跟踪文件，核对授权、真实调用链、迁移风险、验收条件和停止点。每次会话重新实测动态信息，勿把旧报告中的数量、镜像和指纹固化为规则。

- 业务范围见 [REMEDIATION_SCOPE.md](REMEDIATION_SCOPE.md) 的 WF-01 至 WF-06。需求见 [PRD](docs/个人工作记录与知识管理系统需求文档.md) 和 [增量附录](docs/需求文档增量附录（V2.1~V2.2）.md)。从 [架构基线](docs/01-audit/CURRENT_ARCHITECTURE.md) 和 [接管报告](docs/02-architecture/CODEX_HANDOVER_REPORT.md) 追到源码。
- 统一治理阶段按[综合实施计划](docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md)、[审查修订](docs/02-architecture/PHASE2_1_B_PLAN_REVIEW_CHANGELOG.md)和[验收矩阵](docs/02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)执行。旧批次的设计与验收保留为历史证据。冲突要标明日期、依据与实际差距，不能以实现偏差改变已确认设计。
- 保留 Python / Conda 技术基线。仓库实际使用 Makefile 与项目 .venv，容器使用 backend/Dockerfile 中的 Python slim 镜像。禁止擅自切换环境、改构建链或为跑测试升级生产依赖。backend/app 下为 FastAPI 路由、schemas、services、repositories、plugins 与 utils，frontend 下为原生静态前端，plugins 为内置代码，tests 为测试，scripts 为工具，docker 和 sync 为部署及同步，docs 为项目记录。
- 笔记、知识正文及实体 Frontmatter 以 worklog 为准，附件原件、版本、回收站同在其下。data/worklog.db 还拥有应用配置、令牌、分享、通知和不可无损推导的元数据。data/plugins 是插件运行数据，data/custom_plugins 为安装代码。每次文件与索引双写须说明失败补偿、重试、恢复和跨模块影响。生产按实际挂载识别，保护 data/backups、data/logs、data/webdav 及其 .sync/archive。同步容器只读源目录，同机 WebDAV 不具备异地灾备能力。

## 13. 授权、交付与 Git

逐项区分只读审计、方案设计、本地代码实施、隔离测试、生产部署、生产数据变更、破坏性操作和外部数据上传八类权限。设计批准不授予实施权，实施批准不授予部署权，部署批准也不授予任意数据操作权。核对本轮对象、范围和环境，不能从历史授权、验收意见、工具能力或旧计划推定新授权。

按依赖制定步骤，复用已有组件，维持接口兼容，限制文件和依赖变动，避免重复实现和无关重构。异常须显式处理，高危路径无法证明安全时拒绝继续，审计日志需脱敏。完整模块已获授权时连续完成普通子任务，每步定向测试，失败先查明并在授权内修复复测，再回归。超出模块、需改变已确认决策、需破坏性操作、部署、生产数据变更或外部上传时，未获对应授权须停下确认。遇无法解决的数据安全阻塞或发现越界变化立即停止，保留证据，不自行回退。到达约定停止点即停止。

保留既有未提交修改和用途不明的未跟踪文件。未经授权禁止 git reset --hard、git clean -fd、git clean -fdx、checkout/restore 覆盖、自动 stash、提交、推送、强推、删除分支或改写历史。结束时提供 Git diff 摘要，分开列出暂存、未暂存、未跟踪及本次净变化。同步更新实施报告、状态、测试及故障证据、风险登记、验收矩阵、[技术债务](docs/01-audit/TECH_DEBT.md)和[变更记录](CHANGELOG.md)。技术验证与用户验收各自记录，豁免、延期、代码存在和离线通过均不能代替生产验证。

## 14. 测试、数据与秘密边界

- 测试收集也会导入代码。先审计 fixtures、顶层导入、子进程、工作目录、.env、环境覆盖、Settings 大写别名和缓存。用独立临时根、SQLite、worklog、插件代码与数据、测试密钥、日志、模拟同步端。逐一解析真实路径，证明与生产、历史库、密钥及挂载无相等、父子、符号链接或其他映射重叠。涉及仓库根回退的用例在脱敏副本执行。无法证明隔离则不运行，记录未执行原因。禁触生产，禁默认运行 live/system/e2e。
- 新功能附自动化测试，事务和并发增加故障、进程退出与恢复验证。分别记录 collected、passed、failed、skipped、deselected、xfailed、xpassed 及未执行。不得删测试、放松断言、无故跳过或改预期掩盖问题。
- 先核实路径、权限、授权及恢复点。未经明确授权不得删除或覆盖生产文件、清库、导入、恢复、重建索引、改 Schema、批修元数据、清理备份或历史插件、改 WebDAV 活跃或归档区、改密钥、上传数据、重建或重启生产容器。保留历史 attachments.original_name 和 created_at 异常，不猜测原名或刷新时间，不以重建覆盖。保留 live-hot-*、backend/data/worklog.db、历史归档和系统备份。
- 密钥不得进入日志、Git、文档或普通环境变量。系统备份主密钥仅由需用的生产服务通过已确认的只读文件挂载读取，禁止 HTTP Header（包括 X-Backup-Key）传输。测试用独立密钥，禁止自动生成、替换、重置生产密钥。检查容器时仅投影必要字段，不输出 Env、命令凭证或完整配置。

## 15. 并发与恢复硬门禁

- 普通业务写入 `L0 -> [L2] -> L4`，插件安装、升级、卸载 `L0 -> L-PLG -> L4`，高危维护 `L0-M -> L1 -> L2 -> [L3] -> L4`，严格反向释放。L0 只与维护互斥，普通写间仍可并发。跨进程用真实共享/排他 flock、意向锁和有界等待，不可以线程锁替代。不得逆序或从普通锁升级。维护 HTTP 入口避免重复获取普通写锁，仍要鉴权并由服务进入维护门控。
- 独立完整备份走 L0-M → L3，与插件数据和配置变更互斥。已有维护窗口仅传受信的有效 MaintenanceLease 或等效内部授权，只有 SystemBackupService 获取 L3，快照结束释放后再进入 L4。L2 对应共享 logs/sync.lock。保持单 worker 守卫。
- SQLite 代理不能暴露原生连接或游标。维护屏障同时覆盖新连接、已有连接的新查询和新游标，检查、准入与替换全程排除竞态。写锁不证明排空，interrupt() 仅请求中断，由所有者完成关闭。连接、事务、游标三项均归零才可处理 WAL/SHM、替换数据库。排空或关闭失败禁止替换。
- 高危操作先验证恢复点。保存可重放 undo，持久化意图及亚步，日志原子写，文件与目录按需 fsync。仅在同文件系统内使用 os.replace，跨挂载先复制到目标同区并校验。数据库只从已验证的原库快照恢复，禁止用 rebuild_index() 替代。分别核对文件清单和数据库还原、integrity_check、foreign_key_check、严格一致性及历史附件指纹。证据缺失、恢复失败或未完成时保持写冻结，禁止自动解锁。
