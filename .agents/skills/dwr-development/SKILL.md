---
name: dwr-development
description: DailyWorkRecords 新增或修改功能、插件、修复缺陷、局部重构和性能优化时执行完整开发与交付。
---

输入为用户目标、相关 R 编号和工作树。先读 AGENTS.md 和 docs/DEVELOPMENT.md，核对 make resume，登记 T 编号、授权与边界用例。缺陷先隔离复现，性能先记录对照。
沿 pages → routers → services → repositories → 文件与库画出受影响路径，检查插件动作、迁移和回退。按最小依赖顺序实现并补测试，确认刷新回读和异常反馈。每个重要节点更新断点。
按 docs/QUALITY.md 运行定向及回归，交 dwr-verification 独立复核，整改后重跑。输出证据、必要文档、范围明确的本地提交和交付摘要。禁止接入真实服务或改生产。门禁失败保留未完成状态，重大规则决定或权限不足时只停受阻部分，授权任务完成即停。
需求分析时按 docs/DEVELOPMENT.md 的文档联动表选择受影响手册。新增、修复、修改和优化须随实现修订相应正文及示例，禁止只改日志或状态。提交后按 docs/QUALITY.md 填写 implementationCommit、documentation 和必要的 documentationBase。
