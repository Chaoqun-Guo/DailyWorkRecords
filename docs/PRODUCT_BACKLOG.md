# 产品与工程需求池

按用户目标登记，具体故障编号及结果见[矩阵](02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)，不重复拆号。

| ID | 需求 | 优先级 | 状态 | 依赖 | 验收及代码入口 | 测试 | 完成日期 |
|---|---|---|---|---|---|---|---|
| ENG-01 | 自主交付、隔离质量门禁与版本点，额度中断后用“继续执行”核验并续做批准计划 | P0 | COMPLETED | WM1 基线 | AGENTS.md、scripts/quality.py，短需求可接续 | 规则发现与隔离反例 | 2026-12-14 |
| WM1 | 导入恢复安全 | P0 | VERIFIED_OFFLINE | Batch 2-A | import_tx_service，双恢复证明 | test_zip_import_tx_and_recovery | 2026-12-14 |
| WM2 | 插件事务 | P0 | VERIFIED_OFFLINE | WM1 | plugins/manager，完整回退 | test_plugin_zip_tx | 2026-12-14 |
| WM3 | 调度和兼容迁移 | P0 | VERIFIED_OFFLINE | WM1 | notification_service，锁及无损迁移 | test_notifications_reliability | 2026-12-14 |
| WM4 | 文件、索引和事务治理 | P0 | VERIFIED_OFFLINE | WM1、3 | services，三方实证恢复与一致性 | test_consistency_and_init_trash | 2026-12-14 |
| WM5 | 综合离线回归与恢复 | P0 | VERIFIED_OFFLINE | WM1～4 | 混合演练、实机入口与 WebDAV 探针保护 | 完整离线套件、test_live_safety 及独立 webdav 门禁 | 2026-12-15 |
| WM5-03 | 生产验证 | P0 | BLOCKED | 离线门禁及独立授权 | 单 Worker、迁移、Secret 和备份兼容性 | live，未运行 | — |

[当期证据](02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md)覆盖 WM5-01、02 和 04 的离线复核。原生产数据保持条件因用户有意初始化已变化。保留本地空状态，停止点为 WM5-03。OFFSITE-01～03 按原计划延期。
