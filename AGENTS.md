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

## 12. 长期授权与会话入口（2026-12-14）

用户为产品负责人，决定重要业务规则、产品方向和高风险授权。Codex 负责工程闭环。每次从 [项目状态](docs/PROJECT_STATUS.md)、[需求池](docs/PRODUCT_BACKLOG.md)、[决策索引](docs/DECISIONS.md)、[开发流程](docs/DEVELOPMENT_WORKFLOW.md) 恢复上下文。核实 Git 分支、HEAD、暂存、工作树和未跟踪项，再对照实际源码、设计、债务与验收证据。历史停止点仅描述当时授权。GEMINI.md 和 .agents/rules 是补充资料，权限以当前用户指令和本文件为准。

明确的功能或修复请求授权需求分析、可逆设计、本地前后端及插件开发、局部重构、隔离迁移/故障测试、独立测试容器、审查整改、文档和经验证的本地分支与提交。低风险细节自主决定并简记。按依赖连续执行已批准的 Phase 2.1-B 一至五的离线工作，不等待逐步或逐模块审批，不依赖外部 Prompt。仅审计、仅咨询、仅设计请求保持原范围。实质阻塞只暂停相关操作，继续安全独立项。

以下各项须用户另行明确授权，互不推定。生产部署或容器启停重建，生产配置、认证凭证和真实密钥变更，生产迁移、导入、恢复、索引重建及数据修改或删除，清理历史备份和插件数据，改写 WebDAV 或主动生产同步，代码或数据外传、Git Push、付费资源和外部费用，重大不兼容迁移、变更已确认重要业务规则、破坏性 Git 操作。不得通过配置或规则绕过。确有重大需求歧义或隐私风险才集中请示。

## 13. 按意图加载 .agents/skills 下的 SKILL.md

- 新功能、扩展插件、产品改进 → feature-development。报错、数据异常、功能回归 → bug-fix。
- 审查改动或安全边界 → code-review。明确的全系统只读审计 → system-audit，保持只读。
- 测试、恢复演练、验收 → test-verification。版本、构建、迁移或发布准备 → release-management。
- 状态接续、技术债和工程规范 → project-maintenance。以主要意图为入口，按需组合，普通需求自动完成验证、审查、必要修复和交付。

## 14. 工程与数据防线

保留 Conda 技术约束、现有 .venv 和 Dockerfile 工具链。关注 [WF-01 至 WF-06](REMEDIATION_SCOPE.md)。SQLite 还独立拥有令牌、分享、配置、通知、附件等不可推导数据。保留历史 original_name / created_at，禁止猜测或自动修正。保护生产 data、worklog、backend/data、live-hot-*、插件数据、备份及 WebDAV 活跃和归档区。异地灾备继续延期，延期同意与技术验收分离。

- 先运行 `make doctor`，通过 `make offline` 或 `.venv/bin/python scripts/quality.py test tests/test_x.py` 在白名单临时副本收集和测试。禁止在生产项目根直接跑 pytest 或默认执行 live/system/e2e。检查子进程、挂载、临时路径及外部调用，无法确认隔离不运行。
- 备份主密钥只走受保护只读文件，禁止 HTTP、普通环境变量、日志和 Git 泄漏。导入前必须验证加密快照。部署验证独立于本地验证。
- 保护所有历史改动，逐项选择可归属文件或片段，不用 git add .、自动 stash、清理或覆盖。禁止提交真实配置、密钥、个人记录、附件或数据库。范围不清先隔离。版本点不替代数据备份。
- 失败定位后整改复测，不删测试、不降低断言、不无故跳过。技术验证、用户签收、部署状态分列。只对有实测证据的范围下结论。

## 15. 并发与恢复硬门禁

- 普通业务写入 `L0 -> [L2] -> L4`，插件安装、升级、卸载 `L0 -> L-PLG -> L4`，高危维护 `L0-M -> L1 -> L2 -> [L3] -> L4`，严格反向释放。L0 只与维护互斥，普通写间仍可并发。跨进程用真实共享/排他 flock、意向锁和有界等待，不可以线程锁替代。不得逆序或从普通锁升级。维护 HTTP 入口避免重复获取普通写锁，仍要鉴权并由服务进入维护门控。
- 独立完整备份走 L0-M → L3，与插件数据和配置变更互斥。已有维护窗口仅传受信的有效 MaintenanceLease 或等效内部授权，只有 SystemBackupService 获取 L3，快照结束释放后再进入 L4。L2 对应共享 logs/sync.lock。保持单 worker 守卫。
- SQLite 代理不能暴露原生连接或游标。维护屏障同时覆盖新连接、已有连接的新查询和新游标，检查、准入与替换全程排除竞态。写锁不证明排空，interrupt() 仅请求中断，由所有者完成关闭。连接、事务、游标三项均归零才可处理 WAL/SHM、替换数据库。排空或关闭失败禁止替换。
- 高危操作先验证恢复点。保存可重放 undo，持久化意图及亚步，日志原子写，文件与目录按需 fsync。仅在同文件系统内使用 os.replace，跨挂载先复制到目标同区并校验。数据库只从已验证的原库快照恢复，禁止用 rebuild_index() 替代。分别核对文件清单和数据库还原、integrity_check、foreign_key_check、严格一致性及历史附件指纹。证据缺失、恢复失败或未完成时保持写冻结，禁止自动解锁。

## 16. 中断与续执行

“继续”“继续执行”“继续开发”“恢复任务”“继续上次未完成的工作”“从断点继续”“额度恢复了，继续执行”等触发 project-maintenance。先核对本文件、项目状态、[唯一动态检查点](docs/TASK_CHECKPOINT.md)、Git 和真实测试证据。无结果的意图记 UNKNOWN，已写未验记 IMPLEMENTED_UNVERIFIED。源码与可验证证据优先，不能以 COMPLETED 跳过核对。按[更新时机](docs/DEVELOPMENT_WORKFLOW.md#resume)在重要步骤前后原子记录，再直接继续依赖满足的安全工作。不得要求用户重贴 Prompt。
