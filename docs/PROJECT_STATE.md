# 项目状态与任务池

当前公开版本和本机运行版本为 [v2.1.0](https://github.com/Chaoqun-Guo/DailyWorkRecords/releases/tag/v2.1.0)（b1a8928，2026-12-20）。含 T-017 至 T-021 的同步、手册、工作台与插件更新。最新提交以 `git log -1 --oneline` 为准，运行 `make resume` 对照本机检查点与 Git 现场。接手基线 e98638b，用户确认的历史 Markdown 删除见 834eb47。原始需求与增量附录已按编号并入[统一需求](REQUIREMENTS.md)，按[文档联动表](DEVELOPMENT.md#doc-sync)执行。

本机于 2026-12-20 12:42（北京时间）仅重建 backend 407ce6ed3231 / 镜像 65de1e97e65a。原 sync 9b6ae2d1da7d / 镜像 7609a685f331 与内置 WebDAV 保持运行。copy 每 300 秒调度，不传播删除、不自动拉取。部署前已出现 SOURCE_EMPTY，空工作区受保护，未向远端写入测试数据，详见 T-022。库 v1 未迁移，密钥只读，升级前加密恢复点由新旧后端验真。回退须另授权，使用 dailyworkrecords-backend:pre-v2.1.0（48c8ff4d171f）与 5d2d637 的宿主插件配套，保留现用同步镜像。历史部署见 T-015、T-017，数据边界见 D03、D06。工程验收与历史业务签收分别记录。

## 唯一任务表

每行按编号关联[需求](REQUIREMENTS.md)。目标栏含范围及原因，代码和测试列是根相对位置，待办的测试列为复核入口，不能推断通过。证据列为 docs/evidence 下文件名或 NONE。风险等级见[开发流程](DEVELOPMENT.md)。仅按当前授权执行，不能从优先级推定授权。

|任务|需求|类型|级别|目标与原因|依赖|验收|技术|用户|生产|实现|测试|证据|剩余风险|下一步|必跑|
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
|T-001|R-01|MAINTENANCE|P0|重建自治工程体系，修复检查点对已删文件和固定分支的依赖|本地 Git、CLI、虚拟环境|V01–V10 可追溯，失败拒绝关闭，安全恢复并隔离回归|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|scripts/checkpoint.py|tests/test_engineering_gates.py|T-001.json|历史业务签收独立|本项停止，等待新授权|release|
|T-002|R-08|RELEASE|P0|旧部署与候选不同，核对单进程、Secret、旧库、备份、同步窗口及实机兼容性（原 WM5-03）|发布授权及同版本隔离副本|升级和恢复演练后核对健康、业务与指纹|DEFERRED|NOT_REVIEWED|DEPLOYED|backend/app/cli/migrate.py|tests/test_system_e2e_live.py|NONE|升级见 T-015，隔离实机 11 项已补验见 T-016，外部模型使用替身|历史独立发布单不重复执行；真实外部服务效果未验|release|
|T-003|R-09|AUDIT|P0|复核插件身份、数据库代理及外呼最小权限（TD-001～003），T-021 整改调试身份，复核其他插件权限|合成身份与网络替身|未授权操作被拒且正常授权可用|PENDING|NOT_REVIEWED|UNKNOWN|plugins/agent-companion/backend/entry.py|tests/test_plugin_sdk_integration.py|NONE|同进程权限边界|审计 manager.py 和实际调用链，补负例|release|
|T-004|R-07|MAINTENANCE|P0|原 OFFSITE-01～03 缺独立灾备目标|资源及外传授权|接入、上传验真、异地恢复比对|DEFERRED|DEFERRED|NOT_DEPLOYED|backend/app/services/system_backup_service.py|tests/test_system_backup.py|NONE|同宿主失效|待独立介质及明确许可|release|
|T-005|R-06|BUG|P1|MCP 更新任务调用 update_status，TaskService 定义 change_status（TD-009）|隔离任务和作用域|合法请求状态回读且越权拒绝|DEFERRED|NOT_REVIEWED|UNKNOWN|backend/app/routers/mcp.py|tests/test_phase4_platform_upgrades.py|NONE|T-020 已覆盖写作用域与状态回读|并入 T-020 验收，不单独执行旧单|release|
|T-006|R-04|BUG|P1|解决问题即提示已沉淀，后端 change_status 只更新问题（TD-007）|确认是否独立建文章|提示与知识查询结果一致|DEFERRED|NOT_REVIEWED|UNKNOWN|frontend/js/pages/problems.js|tests/test_problems.py|NONE|T-020 已核验方案随状态保存并可查|并入 T-020 验收，不自动创建独立文章|release|
|T-007|R-03|BUG|P1|手写项目总结写盘后仅当次渲染，未见总结列表读取路由，统计有分页截断（TD-013）|历史格式及大样本|重载可查，跨页统计准确|DEFERRED|NOT_REVIEWED|UNKNOWN|backend/app/services/project_service.py|tests/test_projects.py|NONE|T-020 已核验手写总结和 501 条统计|并入 T-020 验收，历史异常文件另查|release|
|T-008|R-05|TECH_DEBT|P2|全局 LIKE 分页前聚合全部匹配项，语义候选有上限（TD-014）|多语言数据集|验证排序、翻页与召回边界|PENDING|NOT_REVIEWED|UNKNOWN|backend/app/repositories/search_repo.py|tests/test_knowledge_search_dashboard.py|NONE|T-020 已核关键词跨页，语义仍是有限候选|量测大库耗时与语义候选窗口|release|
|T-009|R-08|AUDIT|P0|历史 TD-004～006、008、015～018、028 涉及同步、恢复、附件及跨实体一致性，已有整改但缺逐项重验|合成故障与旧库|逐项复现或给出反证，核对原库与文件|UNKNOWN|NOT_REVIEWED|UNKNOWN|backend/app/services/integrity_service.py|tests/test_mixed_recovery.py|NONE|禁止猜测历史元数据|先查删改、恢复和重建后关联|release|
|T-010|R-02|AUDIT|P1|旧清单其余 TD-010～012、019～027、029～036 涉及采集转化、深链、通知、授权、交互和测试覆盖|e98638b 历史审计与对应源码|逐条核验并为可复现问题单独编号|UNKNOWN|NOT_REVIEWED|UNKNOWN|frontend/js/pages/notes.js|tests/test_integration_and_regression.py|NONE|历史判断可能过期|优先检查收件箱及深链闭环|release|
|T-011|R-07|AUDIT|P1|系统加密包 API 未见设置页操作链，内容 ZIP 不能覆盖原库|合成密钥与隔离副本|明确管理入口及可恢复边界|PENDING|NOT_REVIEWED|UNKNOWN|backend/app/routers/backup.py|tests/test_system_backup.py|NONE|误用内容恢复|核对系统包和内容包用户路径|release|
|T-012|R-01|TECH_DEBT|P2|镜像 Python 3.11 与本机不同，依赖范围和 rclone latest 漂移|目标平台缓存|同镜像构建可追溯且通过回归|PENDING|NOT_REVIEWED|UNKNOWN|backend/requirements.txt|tests/test_health.py|NONE|版本不一致|记录解析版本、评估锁定|release|
|T-013|R-08|AUDIT|P1|12 月 15 日中断期间服务重新启动且空目录数量变化，历史触发来源 UNKNOWN|可用的历史运维证据|区分健康探针与其他变更，核实中断期间触发来源|UNKNOWN|NOT_REVIEWED|UNKNOWN|docker-compose.yml|tests/test_live_safety.py|NONE|当前运行正常，旧事件未归因|后续按授权查历史事件，禁自动启停或同步|release|
|T-014|R-09|BUG|P1|PDF 工具箱点击处理报错或长时间等待|插件请求、PyMuPDF、隔离浏览器|处理等待有界，失败可见可重试，中文文件生成下载及历史回读成功|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/pdf-toolkit/frontend/index.js|tests/test_pdf_toolkit_browser.py|T-014.json|超时后服务端可能仍在执行|本项停止，等待新授权|test|
|T-015|R-01|RELEASE|P0|将 PDF 修复合入主分支并提交、推送、发布和本地部署|T-014、T-002、远端、备份及兼容性|完整门禁，主分支远端一致，发布可追溯，部署后健康和业务验证|CLOSED|NOT_REVIEWED|DEPLOYED|scripts/quality.py|tests/test_system_backup.py|T-015.json|插件仍直挂，后续改动须隔离；回退须核库版本|本项停止，等待新授权|release|
|T-016|R-01|MAINTENANCE|P1|提交既有 62 项历史 Markdown 删除并完成实机测试|main、origin、本机隔离容器及实机护栏|远端删除集完全相同，保留历史，11 项实机套件隔离运行，复核在用服务|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|docs/PROJECT_STATE.md|tests/test_live_safety.py|T-016.json|实机写入仅限独立目标|本项停止，等待新授权|test|
|T-017|R-08|BUG|P1|清空后新工作区触发旧文件数骤降保护，自动同步中止|同步脚本、rclone、Compose 与状态接口|新工作区可安全上传，保留远端独有文件和既有熔断，错误可诊断，验证自动周期|CLOSED|NOT_REVIEWED|DEPLOYED|sync/sync.sh|tests/test_sync_safety.py|T-017.json|copy 保留远端独有文件，切回镜像须另审删除清单|本项停止，等待新授权|test|
|T-018|R-01|MAINTENANCE|P1|历史需求分散、手册缺漏，按代码统一并约束后续同步|源码、清单、历史规格及回执|需求合并可追溯，操作与契约经核对，文档遗漏可拦截|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|docs/REQUIREMENTS.md|tests/test_engineering_gates.py|T-018.json|外部服务与历史签收不推定|本项停止，等待新授权|test|
|T-019|R-01|MAINTENANCE|P2|合并后仍留三个重复入口，手册文件名中英混用|文档索引、技能和验收脚本|删除指定跳转页，英文命名、引用和门禁通过，保留正文与历史证据|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|docs/DEVELOPMENT.md|tests/test_engineering_gates.py|T-019.json|站外旧书签需改用新入口|本项停止，等待新授权|test|
|T-020|R-09|BUG|P1|审计六模块及全部内置插件，修复初始化遗漏使用历史、拉取未确认|隔离业务、插件、WebDAV|R-02 至 R-05 与 R-07、R-08 核验联动，插件逐项核对，选定重置可回读，取消拉取零写入|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/system_init_service.py|tests/test_business_loops.py|T-020.json|外部服务及历史行为按实际证据限定|本项停止，等待新授权|release|
|T-021|R-09|BUG|P1|整改插件审计发现的真实触发、重复执行、剪藏漏事件、调试授权和历史写入问题|T-020 与独立 codex/T021-plugin-integration 工作树|确认或取消可验证，流水线无失败重放，站内剪藏联动，调试受限且 ZIP 不泄露凭据，演示历史异常可见|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/workflow-pipelines/backend/entry.py|tests/test_phase4_platform_upgrades.py|T-021.json|源码直挂，后续仍需配套后端切换|本项停止，等待新授权|release|
|T-022|R-01|RELEASE|P0|合并、发布 v2.1.0 并部署到本机|T-020、T-021、GitHub、Docker 和验真恢复点|完整回归、版本发布、同版部署和关键读取通过|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/main.py|tests/test_health.py|T-022.json|插件直挂，回退需同版源码|本项停止，等待新授权|release|
|T-023|R-09|ENHANCEMENT|P0|按优先级处理 T-002 至 T-013 任务池，补齐权限、备份与查询闭环|独立 codex/T023-backlog，合成服务和旧库|逐项复核，修复可复现主链，执行完整回归，隔离阻塞项|DEFERRED|NOT_REVIEWED|NOT_DEPLOYED|backend/app/plugins/manager.py|tests/test_plugin_sdk_integration.py|NONE|主树尚未切版，插件为现用直挂。开发验收见 codex/T023-backlog，提交 a8141d1、6ed6edb、83d5f25、08ddaf0|先 git worktree list，主树运行 `.venv/bin/python -IB "$CANDIDATE/scripts/checkpoint.py" resume`（CANDIDATE 为候选工作树路径），以该分支任务表至 T-028 为准，勿重做|release|

历史索引以 `git show e98638b:docs/PROJECT_STATUS.md`、`git show e98638b:docs/01-audit/TECH_DEBT.md` 和该提交的 PRODUCT_BACKLOG 为线索。曾记载 WM1～5 离线 408 通过、11 实机排除。历史报告不能代替当前验证。已关闭行仅保留最近一组，按[流程](DEVELOPMENT.md)用 Git 和证据文件归档。最新测试按任务证据及检查点查看。
