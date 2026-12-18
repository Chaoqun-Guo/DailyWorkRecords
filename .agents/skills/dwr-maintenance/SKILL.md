---
name: dwr-maintenance
description: DailyWorkRecords 继续开发、从断点恢复、核验历史任务、更新状态与工程规则、依赖、文档及技术债务治理。
---

输入为简短续做指令或维护范围。读 AGENTS.md、docs/PROJECT_STATE.md，运行 make resume 和 git status -sb -uall，比较检查点 HEAD、文件、授权和证据。漂移时核对实际 diff，重验失效证据。中断操作先查结果，尤其不得重放迁移、同步或提交。
按 docs/DEVELOPMENT.md 仅恢复已授权未完项，缺断点从任务行和 Git 重建。维护时核对实际依赖和规则发现，运行 make trace、make doctor 及受影响回归。输出唯一状态、恢复点、风险与下一步。不清理旧材料或扩大授权。无活动工作、无法确认归属或涉及生产时停止相应操作。
