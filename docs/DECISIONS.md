# 工程决策索引

| 决策 | 生效范围与依据 |
|---|---|
| 工程自治，2026-12-14 | 产品负责人明确委托 Codex 完整本地工程生命周期及已批准治理计划。旧逐步审批停止点仅供追溯。[权限边界](../AGENTS.md)和[流程](DEVELOPMENT_WORKFLOW.md)生效，独立只读请求止于审计。 |
| 业务与存储 | [业务流程](../REMEDIATION_SCOPE.md)、[架构](01-audit/CURRENT_ARCHITECTURE.md)。Markdown 正文和 Frontmatter 权威，SQLite 元数据不能以重建替代备份。技术基线不变。 |
| 锁、证据与恢复 | [综合计划](02-architecture/PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md)、[修订记录](02-architecture/PHASE2_1_B_PLAN_REVIEW_CHANGELOG.md)、[离线验收](02-architecture/PHASE2_1_B_MODULE1_R_FINAL_ACCEPTANCE.md)。保留原始附件名和时间，双证据不足冻结。 |
| 发布与异地 | [矩阵](02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)。OFFSITE-01～03 延期已确认，资源和外传授权未取得。生产部署和数据变更各自需明确授权。 |
| 规则发现 | 依据 [AGENTS.md 发现顺序](https://developers.openai.com/codex/guides/agents-md/) 和 [项目技能目录](https://developers.openai.com/codex/skills/)，在仓库根使用 AGENTS.md、.agents/skills/*/SKILL.md。核验时检查子目录覆盖和 CLI 实际输入。 |
| 跨模块治理，2026-12-14 | [离线候选](02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md)以文件撤销日志和 SQLite 提交标识协调工作区写入，附件另用原批准的九状态协议。缺失关联先阻断重建，显式维护需删除证明及验真恢复点。旧库仅经受控 CLI 升级。 |
| 用户确认的生产状态，2026-12-14 | 保留主动初始化后的空业务工作区。WebDAV 留存原内容。不得默认拉取、覆盖、同步或清理。此确认不授予发布、数据操作或外传权限。 |
