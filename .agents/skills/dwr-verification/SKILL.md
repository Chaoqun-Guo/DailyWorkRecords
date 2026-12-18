---
name: dwr-verification
description: DailyWorkRecords 验收、代码审查、回归、安全审计、故障注入、数据一致性和端到端核验。
---

输入为需求行、任务、候选 diff 和环境。按 docs/QUALITY.md 先定适用门禁，再核对 make doctor 与 make trace。只读审计不改候选或关闭任务。
独立从用户动作逆查持久化与刷新结果，用 make integration、make consistency、make e2e 或定向测试验证。在临时副本注入写失败、并发或重启，比较文件、附件、索引、SQLite、插件与冻结证据。分开记录 Mock、浏览器、真实隔离和未执行项。
输出按风险排序的可复现发现、命令、退出码、指纹与 G01～G18 结论。修复后复跑受影响链路。目标不明、真实服务、证据缺失或重复失败时停止相应验证并报告，禁止以跳过或豁免关闭。
G15 对照实际 diff 和文档联动表逐项核验入口、异常后果、样例和权限。make trace 通过后还须查对应手册正文与实现提交，缺漏退回整改。
