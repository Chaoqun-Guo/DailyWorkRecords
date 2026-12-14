---
name: release-management
description: 准备 DailyWorkRecords 版本发布、容器构建、受控迁移和回退方案。
---

以用户请求和仓库证据为输入。遵守根 [AGENTS.md](../../../AGENTS.md) 与[九步流程](../../../docs/DEVELOPMENT_WORKFLOW.md)，核对[状态](../../../docs/PROJECT_STATUS.md)。

从候选版本和目标环境检查配置、单 Worker、卷、密钥、兼容性及依赖。在隔离环境验证旧库迁移、快照和回退。执行 make release-check，列出未完成门禁。

验收要求如下。提交发布清单和恢复条件。到生产、真实数据或外传边界停止，列出对象、操作、风险及独立授权请求。

交付精简结论、证据与剩余风险。写入限任务范围，测试限脱敏副本。生产、外传、收费、破坏性操作和重大决策单独授权。未获授权仅停止相关操作，完成其余范围后收尾。
