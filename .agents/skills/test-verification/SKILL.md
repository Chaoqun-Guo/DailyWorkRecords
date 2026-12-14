---
name: test-verification
description: 验证 DailyWorkRecords 的测试、回归、故障恢复和技术验收。
---

以用户请求和仓库证据为输入。遵守根 [AGENTS.md](../../../AGENTS.md) 与[九步流程](../../../docs/DEVELOPMENT_WORKFLOW.md)，核对[状态](../../../docs/PROJECT_STATUS.md)。

输入为待验版本与验收条款。先 make doctor，检查顶层副作用。用 scripts/quality.py test 指定测试文件，再运行 make offline。事务注入应核验真实文件与重开数据库，区分模拟与进程终止。

验收要求如下。记录版本、命令、收集、通过、排除、警告、退出码和未覆盖窗口。未经核验不得提升状态。

交付精简结论、证据与剩余风险。写入限任务范围，测试限脱敏副本。生产、外传、收费、破坏性操作和重大决策单独授权。未获授权仅停止相关操作，完成其余范围后收尾。
