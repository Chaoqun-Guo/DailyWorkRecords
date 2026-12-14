# DailyWorkRecords 项目变更记录

记录跨阶段实际变更。历史实施和验收沿用 [项目状态中的报告索引](docs/PROJECT_STATUS.md)，计划审查沿用[原修订记录](docs/02-architecture/PHASE2_1_B_PLAN_REVIEW_CHANGELOG.md)。本文件从管理权交接开始记录。

| 日期 | 阶段 | 模块 | 类型 | 变更内容 | 影响范围 | 测试状态 | 部署状态 | 报告 |
|---|---|---|---|---|---|---|---|---|
| 2026-12-14 | Phase 2.1-B | Module 1-R | 剩余缺陷整改 | 查询屏障、租约与启动、文件密钥、双恢复证明、状态关联和防重 | 导入及本地还原可选 tx_id，状态查询可按编号核验，无 Schema 变化，Compose 仅 backend 声明 Secret | VERIFIED_OFFLINE，330 通过、11 排除，用户 NOT_REVIEWED | NOT_DEPLOYED | [最终报告](docs/02-architecture/PHASE2_1_B_MODULE1_R_FINAL_ACCEPTANCE.md) |
| 2026-12-13 | Phase 2.1-B | 接管及 WM1 复核 | 项目治理、只读审计 | 继承原规则和实施成果，建立状态、流程、变更及保护证据，向原风险、债务和矩阵追加复核 | 仅管理文档，API、数据库、服务集成和配置无本次变更 | 隔离回归 274 通过，11 实机未执行，98 警告。WM1 未签收 | 未部署 | [接管报告](docs/02-architecture/CODEX_HANDOVER_REPORT.md) |
| 2026-12-14 | 工程自治 | ENG-01 | 工程规则与隔离入口 | 七个技能、续执行、隔离门禁、独立本地恢复分支 | 开发流程，无生产变更 | 规则发现和 14 项定向通过 | NOT_DEPLOYED | [检查点](docs/TASK_CHECKPOINT.md) |
| 2026-12-14 | Phase 2.1-B | WM2～5 本地候选 | 事务恢复、迁移、调度和数据一致性 | 插件升级、通知与 SMTP、初始化、回收站、附件、标签、同步、索引及 UI。新增显式 v1 迁移入口 | VERIFIED_OFFLINE，391 通过，11 排除，253 警告，签收 NOT_REVIEWED | NOT_DEPLOYED，WM5-03 BLOCKED | [综合验收](docs/02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md) |
| 2026-12-14 | Phase 2.1-B | 发布准备与断点 | 修复构建过滤及检查点漏报 | 收紧两个镜像的构建输入，合成验证 314 项保留和 37 项排除，扩展发布摘要和路径检查 | bc5ab16 离线 392 通过，11 排除，253 警告 | NOT_DEPLOYED，WM5-03 BLOCKED | [补验](docs/02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md) |
| 2026-12-14 | Phase 2.1-B | WM5 实机测试准备 | 修正默认连接和共享目录删除 | 显式配置与写操作开关，条件创建、差异校验及单文件清理，无业务 API 或数据库变化 | ad13b1f 离线 403 通过，11 实机排除，253 警告 | NOT_DEPLOYED，WM5-03 BLOCKED | [补验](docs/02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md) |
| 2026-12-15 | Phase 2.1-B | WM5 WebDAV 验证 | 探针排他锁与独立容器回归 | 修正仅靠 HTTP 版本条件的保护，验证同名保留、竞争写删、合并、索引及路径复用 | f92ea67 离线 408 通过，11 实机排除，253 警告，独立 rclone 验证通过 | NOT_DEPLOYED，WM5-03 BLOCKED | [补验](docs/02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md) |
