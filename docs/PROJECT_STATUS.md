# DailyWorkRecords 项目状态

更新于 2026-12-15（上海时间）。本页是跨会话入口。先读 [AGENTS.md](../AGENTS.md) 和 [开发流程](DEVELOPMENT_WORKFLOW.md)，再核对实际工作树、运行环境和本轮授权。

**Phase 2.1-B 离线技术验收完成。** [综合报告](02-architecture/PHASE2_1_B_OFFLINE_ACCEPTANCE.md)和[当前矩阵](02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#wm5-offline)覆盖工程自治、WM1～4、WM5 离线范围。408 项通过。用户功能签收 NOT_REVIEWED，生产 NOT_DEPLOYED。WM5-03 BLOCKED，生产操作需要独立授权。

**保留空工作区。** 2026-12-14 用户确认已主动初始化生产业务内容。21:48 只读核对本地文件、附件和业务记录已清空，数据库版本 0。WebDAV 活跃区 28 文件、归档 657，定时同步因 SOURCE_EMPTY 停止推送。不得自动同步、恢复或清理。下方历史数据只用于对照。

## 版本与工作树

1-R 完成后 136 个跟踪差异、68 个未跟踪，暂存为空。以下交接数字保留作为历史起点。

- 需求和架构基线 V2.2，FastAPI 与系统接口声明 2.0.0。无 Git 版本标签，不能据此推定生产构建版本。生产按镜像确认。
- 本地 main，HEAD `e946a16e24471e824702bffc9e45a86754a606db`，与本地 origin/main 引用一致，未联网刷新远端。接管前 134 个跟踪文件有未暂存差异，60 个未跟踪，暂存为空。接管后仍为 134 个跟踪差异，64 个未跟踪，暂存为空。本次 4 个新文件、4 个在原未跟踪文档上追加。保留其余遗留内容，未提交或推送。
- 恢复开发必须使用现有工作树。仅从 HEAD 检出将缺失治理改动、模块一服务、工具、专项测试和多份报告。无法从 Git 单独还原这些修改的作者、批次提交或审批过程。

## 历史完成证据

技术结论限各报告当时的范围，生产部署与用户签收分列。NOT_REVIEWED 表示未取得单独签收记录，不否定历史工程验收。

| 阶段 | 已交付内容 | 技术证据 | 用户状态 | 生产 | 报告 |
|---|---|---|---|---|---|
| 2.0.1 | 完整系统加密备份、隔离恢复 | VERIFIED_OFFLINE，定向 6，回归 222 通过 | NOT_REVIEWED | 当期未部署，后由 R 上线 | [实施](02-architecture/PHASE2_0_1_IMPLEMENTATION.md) |
| 2.0.1-R | 后端部署、备份 API、加密归档和目标评估 | VERIFIED_PRODUCTION，限定本地备份创建、校验和下载 | NOT_REVIEWED | 已部署，旧后端镜像后被替换 | [实施](02-architecture/PHASE2_0_1_R_IMPLEMENTATION.md) |
| 2.1-A | 同步锁、删除熔断、归档保护 | VERIFIED_PRODUCTION，历史 227 通过，锁与同步实测 | NOT_REVIEWED | 已部署，当前 sync 镜像前缀吻合 | [终验](02-architecture/PHASE2_1_A_FINAL_ACCEPTANCE.md) |
| 2.1-B Batch 1 | Settings、路径及测试隔离 | VERIFIED_PRODUCTION，历史 52 定向、239 回归通过 | NOT_REVIEWED | 已部署，当前后端镜像吻合 | [验收](02-architecture/PHASE2_1_B_BATCH1_ACCEPTANCE.md) |
| 2.1-B Batch 2-A | ZIP 安全、严格检查、维护门控、密钥文件基础设施 | VERIFIED_OFFLINE，历史 30 定向、247 回归通过，宿主兼容性有记录 | NOT_REVIEWED | 未部署，容器挂载待验证 | [验收](02-architecture/PHASE2_1_B_BATCH2_A_ACCEPTANCE.md) |
| 2.1-B Module 1 | 导入事务、连接生命周期、恢复、密钥边界 | IN_PROGRESS，接管复跑 27 定向、274 回归通过，仍有硬门禁差距 | NOT_REVIEWED | 未部署 | [原实施报告](02-architecture/PHASE2_1_B_MODULE1_IMPLEMENTATION_REPORT.md) · [接管复核](02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#codex-wm1) |
| 2.1-B Module 1-R | 同一模块剩余整改和离线验收 | VERIFIED_OFFLINE，341 收集，330 通过，11 排除 | NOT_REVIEWED | NOT_DEPLOYED | [最终验收](02-architecture/PHASE2_1_B_MODULE1_R_FINAL_ACCEPTANCE.md) |

## 当前进度与依赖

- [九项当前矩阵](02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md#wm1-r)及 G01～G20 见最终报告。接管时的 IN_PROGRESS 和依赖阻塞记录仅用于追溯。
- 模块二、三依赖模块一，模块四依赖一、三，模块五离线验证已覆盖一至四。保留 [统一计划 §4](02-architecture/PHASE2_1_B_COMPREHENSIVE_IMPLEMENTATION_PLAN.md)。
- 原始风险入口为[总登记](02-architecture/PHASE2_1_B_RISK_REGISTER.md)、[Batch 2 登记与接管补充](02-architecture/PHASE2_1_B_BATCH2_RISK_REGISTER.md)和[技术债务](01-audit/TECH_DEBT.md)。以原编号追踪，禁止将单次回归通过当作风险销项。

## 历史生产实测摘要

2026-12-14 16:56 初始化前复核容器仍为原部署。生产数据库、worklog、附件、备份和 WebDAV 两区保持基线。热点插件自动刷新两份缓存，同步日志和状态更新。工作树 Compose 仅 backend 声明密钥。下面为交接当日记录。

| 对象 | 2026-12-13 只读采样结果 |
|---|---|
| Docker | backend f45e9c9de0d6，镜像 30dd97144acf，running/healthy。sync 2c78b5432e77，镜像 212cfa0fa6c1。webdav cb7327667533，镜像 8bced3de42b4。后两者 running，无健康检查。完整 ID 见[保护证据](02-architecture/CODEX_HANDOVER_REPORT.md#baseline) |
| SQLite | data/worklog.db，839680 B，mtime 15:38:48.395709 +08:00，SHA-256 `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc`。首轮未见 WAL/SHM。14 条附件历史异常保留，未猜名或刷新时间。backend/data/worklog.db 单独保护 |
| worklog 和插件 | 28 文件，18360209 B。内置插件 38 个。data/plugins 直属目录 66 个，其中 live-hot-* 35 个，数据文件 50 个。data/custom_plugins 无文件。首轮未见 data/import_tx |
| 备份 | 本地内容 ZIP 1 份、加密系统包 2 份、状态 JSON 1 份。用户确认系统备份密钥有独立副本，本次未读取密钥正文或解密历史包 |
| 同步 | 同宿主同设备 WebDAV，活跃 28 文件，.sync/archive 657 文件。首轮同步状态 success。不能算作异地恢复点 |
| Secret | 当前三个容器 Mounts 均无目标 Secret。工作树 Compose 语法通过，三个服务均声明了密钥，实际挂载和容器内兼容性尚未验证。部署前须核准最小授权范围 |

OFFSITE-01 至 03（目标接入、上传、异地恢复演练）均为 DEFERRED_WAITING_FOR_RESOURCES。用户确认延期，延期决定 ACCEPTED，三项技术成果尚未签收，未据此推定 WAIVED_BY_USER。待异地机器或存储和独立外传授权。

## 当前工作与下一步

[检查点](TASK_CHECKPOINT.md)为单一动态入口。ENG-01 已验证。Codex 0.177.3 实测加载根指令和七项技能，独立任务与中断续执行验证通过。工程与路径定向 14 项通过。WebDAV 隔离补验后，make release-check 收集 419，离线 408 通过，11 实机排除，253 警告。核验摘要见综合报告。

保留 main e946a16 及其原有工作树，未改暂存。继承工程基线 52715da，机制 68159c2，插件及通知后端 8774f42，业务候选 fc3ee4b，构建与检查点修订 bc5ab16，实机测试入口与清理保护 ad13b1f，探针排他锁与真实 rclone 隔离测试 f92ea67。独立合成构建检查保留 314 项，排除全部 37 个反例。用 git log -1 codex/phase21b-local 查最新本地版本。使用 git diff --name-status 52715da codex/phase21b-local 核实交付路径，再与检查点、当前源码实查比对。

当前没有剩余已授权离线实施项。后续收到简短续执行指令时先核验真实状态及新增授权。有缺口先补安全项。生产迁移、服务重建、真实历史包解密及实机测试待独立授权。空工作区须保留。实机写测试限独立授权且可丢弃的隔离目标，须核准[实机前置条件](部署与运维手册.md#live-target)。本地缓存 rclone v1.76.0 未执行单独的 HTTP 写删条件，已在禁网容器核验排他锁保护与服务层合并。未验证生产实例。同步策略未决，异地继续延期。
