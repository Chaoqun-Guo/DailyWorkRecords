# 项目状态与任务池

当前公开版本为 [v2.3.0](https://github.com/Chaoqun-Guo/DailyWorkRecords/releases/tag/v2.3.0)（ca4fc5b，2026-12-28），主程序版本、兼容性及发布审计见 [T-055](evidence/T-055.json)、[T-056](evidence/T-056.json)。最新提交以 `git log -1 --oneline` 为准，运行 `make resume` 核对本机检查点。接手基线 e98638b，历史 Markdown 删除见 834eb47。原始需求与增量附录已按编号并入[统一需求](REQUIREMENTS.md)，按[文档联动表](DEVELOPMENT.md#doc-sync)执行。

本机运行 v2.3.0 后续开发版。最新验收 5df3627，见 [T-079](evidence/T-079.json)。2027-01-01T09:18:48+08:00 已新建加密恢复点并验证密文、清单和 SQLite v1，保留旧包。已快进 main，重建 backend。容器 4e21c3a6fb9a，镜像 dailyworkrecords-backend:t079-5f39d182（20d5fe861d72）。回退保留 048e0dc 配套插件与 dailyworkrecords-backend:t078-ddc36aa4，回退需另行授权。未迁库或创建标签。

已核对运行文件摘要、挂载、鉴权、健康、严格一致性、恢复门控、38 个插件及项目关联。已只读检查跨项目报告模板入口和周报列表，未在现用环境生成报告。生产只读抽查，写入使用隔离数据。原第三方核验边界见 [T-068](evidence/T-068.json)。

原 sync 9b6ae2d1da7d 与内置 WebDAV cb7327667533 保持运行。copy 每 300 秒调度，不传播删除、不自动拉取。空源保护 SOURCE_EMPTY 仍阻断上传，界面将其与读取失败分开显示。 T-024 为随源码分发的测试设施，不进入生产运行镜像。工程验收与历史业务签收分别记录。

## 唯一任务表

每行按编号关联[需求](REQUIREMENTS.md)。目标栏含范围及原因，代码和测试列是根相对位置，待办的测试列为复核入口，不能推断通过。证据列为 docs/evidence 下文件名或 NONE。风险等级见[开发流程](DEVELOPMENT.md)。仅按当前授权执行，不能从优先级推定授权。

|任务|需求|类型|级别|目标与原因|依赖|验收|技术|用户|生产|实现|测试|证据|剩余风险|下一步|必跑|
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
|T-001|R-01|MAINTENANCE|P0|重建自治工程体系，修复检查点对已删文件和固定分支的依赖|本地 Git、CLI、虚拟环境|V01–V10 可追溯，失败拒绝关闭，安全恢复并隔离回归|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|scripts/checkpoint.py|tests/test_engineering_gates.py|T-001.json|历史业务签收独立|本项停止，等待新授权|release|
|T-002|R-08|RELEASE|P0|旧部署与候选不同，核对单进程、Secret、旧库、备份、同步窗口及实机兼容性（原 WM5-03）|发布授权及同版本隔离副本|升级和恢复演练后核对健康、业务与指纹|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/cli/migrate.py|tests/test_notifications_reliability.py|T-002.json|现用版本及恢复见证据，外部模型使用替身，空源上传仍受保护|本项停止，等待新授权|release|
|T-003|R-09|AUDIT|P0|复核插件身份、数据库代理及外呼最小权限（TD-001～003），T-021 整改调试身份，复核其他插件权限|合成身份与网络替身|未授权操作被拒且正常授权可用|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/agent-companion/backend/entry.py|tests/test_plugin_sdk_integration.py|T-003.json|同进程可信插件，非沙箱。真实外呼未验|本项停止，等待新授权|release|
|T-004|R-07|MAINTENANCE|P0|原 OFFSITE-01～03 缺独立灾备目标|资源及外传授权|接入、上传验真、异地恢复比对|BLOCKED|DEFERRED|NOT_DEPLOYED|backend/app/services/system_backup_service.py|tests/test_system_backup.py|T-004.json|本机隔离演练通过，无法覆盖同宿主故障。独立异地接入、传输和恢复均未执行|依 D04 保持阻塞，待独立目标及外传授权后核验异地上传、下载验真和隔离恢复|release|
|T-005|R-06|BUG|P1|MCP 更新任务调用 update_status，TaskService 定义 change_status（TD-009）|隔离任务和作用域|合法请求状态回读且越权拒绝|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/routers/mcp.py|tests/test_business_loops.py|T-005.json|T-020 已覆盖写作用域与状态回读|本项停止，等待新授权|release|
|T-006|R-04|BUG|P1|解决问题即提示已沉淀，后端 change_status 只更新问题（TD-007）|确认是否独立建文章|提示与知识查询结果一致|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/problems.js|tests/test_problems.py|T-006.json|T-020 已核验方案随状态保存并可查|本项停止，等待新授权|release|
|T-007|R-03|BUG|P1|手写项目总结写盘后仅当次渲染，未见总结列表读取路由，统计有分页截断（TD-013）|历史格式及大样本|重载可查，跨页统计准确|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_service.py|tests/test_projects.py|T-007.json|T-020 已核验手写总结和 501 条统计|本项停止，等待新授权|release|
|T-008|R-05|TECH_DEBT|P2|全局 LIKE 分页前聚合全部匹配项，语义候选有上限（TD-014）|多语言数据集|验证排序、翻页与召回边界|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/repositories/search_repo.py|tests/test_knowledge_search_dashboard.py|T-008.json|语义窗口有限，混合模式保留全量关键词候选|本项停止，等待新授权|release|
|T-009|R-08|AUDIT|P0|历史 TD-004～006、008、015～018、028 涉及同步、恢复、附件及跨实体一致性，已有整改但缺逐项重验|合成故障与旧库|逐项复现或给出反证，核对原库与文件|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/integrity_service.py|tests/test_backlog_integrity.py|T-009.json|真实历史元数据 UNKNOWN，不靠重建还原|本项停止，等待新授权|release|
|T-010|R-02|AUDIT|P1|旧清单其余 TD-010～012、019～027、029～036 涉及采集转化、深链、通知、授权、交互和测试覆盖|e98638b 历史审计与对应源码|逐条核验并为可复现问题单独编号|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/notes.js|tests/test_business_loops.py|T-010.json|详见证据 TD 明细，规则和工程余项见 T-026、T-027。旧 API 纯空白行为后续见 T-028|本项停止，等待新授权|release|
|T-011|R-07|ENHANCEMENT|P1|系统加密包 API 未见设置页操作链，内容 ZIP 不能覆盖原库|合成密钥与隔离副本|明确管理入口及可恢复边界|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/routers/backup.py|tests/test_system_backup.py|T-011.json|下载需安全上下文，异地演练见 T-004|本项停止，等待新授权|release|
|T-012|R-01|TECH_DEBT|P2|镜像 Python 3.11 与本机不同，依赖范围和 rclone latest 漂移|目标平台缓存|同镜像构建可追溯且通过回归|CLOSED|NOT_REVIEWED|DEPLOYED|backend/Dockerfile|tests/test_health.py|T-012.json|复用已核验的 arm64 依赖层，未验证联网冷构建|本项停止，等待新授权|release|
|T-013|R-08|AUDIT|P1|12 月 15 日中断期间服务重新启动且空目录数量变化，核查技术触发来源|可用的历史运维证据|区分健康探针与其他变更，核实中断期间触发来源|CLOSED|NOT_REVIEWED|UNKNOWN|docker-compose.yml|tests/test_health.py|T-013.json|平台启动时序可核，具体操作者、旧后端逐次启动和各目录来源 UNKNOWN|本项停止，等待新授权|release|
|T-014|R-09|BUG|P1|PDF 工具箱点击处理报错或长时间等待|插件请求、PyMuPDF、隔离浏览器|处理等待有界，失败可见可重试，中文文件生成下载及历史回读成功|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/pdf-toolkit/frontend/index.js|tests/test_pdf_toolkit_browser.py|T-014.json|超时后服务端可能仍在执行|本项停止，等待新授权|test|
|T-015|R-01|RELEASE|P0|将 PDF 修复合入主分支并提交、推送、发布和本地部署|T-014、T-002、远端、备份及兼容性|完整门禁，主分支远端一致，发布可追溯，部署后健康和业务验证|CLOSED|NOT_REVIEWED|DEPLOYED|scripts/quality.py|tests/test_system_backup.py|T-015.json|插件仍直挂，后续改动须隔离；回退须核库版本|本项停止，等待新授权|release|
|T-016|R-01|MAINTENANCE|P1|提交既有 62 项历史 Markdown 删除并完成实机测试|main、origin、本机隔离容器及实机护栏|远端删除集完全相同，保留历史，11 项实机套件隔离运行，复核在用服务|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|docs/PROJECT_STATE.md|tests/test_live_safety.py|T-016.json|实机写入仅限独立目标|本项停止，等待新授权|test|
|T-017|R-08|BUG|P1|清空后新工作区触发旧文件数骤降保护，自动同步中止|同步脚本、rclone、Compose 与状态接口|新工作区可安全上传，保留远端独有文件和既有熔断，错误可诊断，验证自动周期|CLOSED|NOT_REVIEWED|DEPLOYED|sync/sync.sh|tests/test_sync_safety.py|T-017.json|copy 保留远端独有文件，切回镜像须另审删除清单|本项停止，等待新授权|test|
|T-018|R-01|MAINTENANCE|P1|历史需求分散、手册缺漏，按代码统一并约束后续同步|源码、清单、历史规格及回执|需求合并可追溯，操作与契约经核对，文档遗漏可拦截|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|docs/REQUIREMENTS.md|tests/test_engineering_gates.py|T-018.json|外部服务与历史签收不推定|本项停止，等待新授权|test|
|T-019|R-01|MAINTENANCE|P2|合并后仍留三个重复入口，手册文件名中英混用|文档索引、技能和验收脚本|删除指定跳转页，英文命名、引用和门禁通过，保留正文与历史证据|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|docs/DEVELOPMENT.md|tests/test_engineering_gates.py|T-019.json|站外旧书签需改用新入口|本项停止，等待新授权|test|
|T-020|R-09|BUG|P1|审计六模块及全部内置插件，修复初始化遗漏使用历史、拉取未确认|隔离业务、插件、WebDAV|R-02 至 R-05 与 R-07、R-08 核验联动，插件逐项核对，选定重置可回读，取消拉取零写入|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/system_init_service.py|tests/test_business_loops.py|T-020.json|外部服务及历史行为按实际证据限定|本项停止，等待新授权|release|
|T-021|R-09|BUG|P1|整改插件审计发现的真实触发、重复执行、剪藏漏事件、调试授权和历史写入问题|T-020 与独立 codex/T021-plugin-integration 工作树|确认或取消可验证，流水线无失败重放，站内剪藏联动，调试受限且 ZIP 不泄露凭据，演示历史异常可见|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/workflow-pipelines/backend/entry.py|tests/test_phase4_platform_upgrades.py|T-021.json|源码直挂，后续仍需配套后端切换|本项停止，等待新授权|release|
|T-022|R-01|RELEASE|P0|合并、发布 v2.1.0 并部署到本机|T-020、T-021、GitHub、Docker 和验真恢复点|完整回归、版本发布、同版部署和关键读取通过|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/main.py|tests/test_health.py|T-022.json|插件直挂，回退需同版源码|本项停止，等待新授权|release|
|T-023|R-09|ENHANCEMENT|P0|按优先级处理 T-002 至 T-013 任务池，补齐权限、备份与查询闭环|独立 codex/T023-backlog，合成服务和旧库|逐项复核，修复可复现主链，执行完整回归，隔离阻塞项|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/plugins/manager.py|tests/test_plugin_sdk_integration.py|T-023.json|异地、归因、规则和长期改造分别跟踪|本项停止，等待新授权|release|
|T-024|R-01|MAINTENANCE|P2|TD-020，27 个模块 247 项未分类，分组门禁易漏测|pytest 收集钩子和分组规则|全收集无项目标记缺口，未知模块缺标记报错，实机隔离保持|CLOSED|NOT_REVIEWED|NOT_DEPLOYED|tests/conftest.py|tests/test_engineering_gates.py|T-024.json|分组重叠，不可相加|本项停止，等待新授权|release|
|T-025|R-06|BUG|P2|TD-029，清理失效令牌一次绑定全部 ID 会超 SQLite 参数上限|TokenRepo 与事务|低参数限额下正确计数、保留活跃令牌、失败整批回滚|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/repositories/token_repo.py|tests/test_subproject_c.py|T-025.json|受控 SQLite 验证，未清理现用令牌|本项停止，等待新授权|release|
|T-026|R-07|ENHANCEMENT|P2|定时内容 ZIP 错过计划分钟后当天补一次，既有联动项已拆至 T-033、T-035 和 T-036|调度、计划配置、快照发布与原留存策略|当天到点后仅成功一次，不跨天追补，失败可重试，轮换及加密包边界不变|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/backup_service.py|tests/test_subproject_d.py|T-026.json|原留存上限可能轮换手动 ZIP|本项停止，等待新授权|release|
|T-027|R-09|TECH_DEBT|P2|TD-026、029、032、033、036，直接读取 Markdown、整包内存、旧表、跨页竞态及依赖弃用，详见 T-010 分项|扩展 SDK、兼容矩阵与历史数据策略|SDK 受控读正文、ZIP 峰值与导航竞态回归、旧库兼容和依赖警告核验|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/plugins/manager.py|tests/test_plugin_sdk_integration.py|T-027.json|同进程可信插件，旧表保留，上游依赖告警须持续跟踪|本项停止，等待新授权|release|
|T-028|R-06|SECURITY|P0|用户确认网页和 API 均拒绝纯空白口令，其他密码保留首尾空格，防止误公开|分享创建与验证、D08|拒绝不落库，空串仍公开，精确匹配含空格口令，旧链接不改写|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/share_service.py|tests/test_shares_manage.py|T-028.json|已公开的旧分享不自动加密|本项停止，等待新授权|release|
|T-029|R-01|RELEASE|P0|把任务池和分享口令修复合入主分支、发布 v2.2.0 并本地部署|b7ee502、GitHub、隔离门禁和加密恢复点|版本一致，完整回归，远端标签和主分支可追溯，本机健康与严格完整性通过|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/main.py|tests/test_health.py|T-029.json|插件随版本配套回退，实际上传与异地恢复未验|本项停止，等待新授权|release|
|T-030|R-08|BUG|P1|系统配置整页 Failed to fetch，同步状态请求未到达时并行加载整体失败|系统配置、恢复门控和同步状态|独立读取，单项断网不阻断其他模块，明确未知并可重试，保留恢复与拉取保护|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/settings.js|tests/test_business_loops.py|T-030.json|原浏览器拦截或网络中断的具体原因未证实|本项停止，等待新授权|release|
|T-031|R-07|BUG|P1|初始化将插件私有数据和配置捆绑，无法单选|初始化服务、插件管理器与设置页|两类独立预览和确认，单选互保、双选清除，历史、调度和权限一致，保留未选资源|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/system_init_service.py|tests/test_system_init.py|T-031.json|不可在现用环境试清除|本项停止，等待新授权|release|
|T-032|R-07|ENHANCEMENT|P1|按插件筛选初始化，保留规则订阅，自动装配插件声明|初始化预览、插件清单、运行时和前端|按插件选择，默认保留声明的定义，未选插件不变，非法选择拒绝，自动发现和重挂通过|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/system_init_service.py|tests/test_system_init.py|T-032.json|旧客户端需刷新，清单与后端须配套切换|本项停止，等待新授权|release|
|T-033|R-02|FEATURE|P1|收件箱转为任务、问题或知识，保留原记录、可追溯并避免重复|记录与目标服务、FileBatch、记录页面|三类转化与原记录双向回读，防重、并发和失败回滚，浏览器操作通过|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/record_service.py|tests/test_records.py|T-033.json|旧版写回或手改文件头可能丢失来源|本项停止，等待新授权|release|
|T-034|R-08|RELEASE|P1|交付 T-033，固化后续交付偏好，清理已合入的 T027、T032 工作树|候选镜像、加密备份、GitHub main|离线及隔离镜像验证、合并推送、验真恢复点、部署回读和安全清理|CLOSED|NOT_REVIEWED|DEPLOYED|docs/OPERATIONS.md|tests/test_records.py|T-034.json|回退旧版应避免写回转化来源|本项停止，等待新授权|release|
|T-035|R-03|ENHANCEMENT|P2|历史任务显示所有已完成项，覆盖提前完成和无截止日|任务查询、历史视图与部署|两条查询入口默认按完成时间倒序，筛选分页、重新打开和看板列表兼容，验证后交付|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/repositories/task_repo.py|tests/test_tasks.py|T-035.json|历史和活跃任务允许重叠|本项停止，等待新授权|release|
|T-036|R-03|ENHANCEMENT|P2|里程碑显示关联任务当前状态，差异时可手动对齐|项目详情、来源任务、里程碑事务与发布|显示实时状态，手动单向对齐可回读，重开不自动改，过期和失效来源无写入|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_service.py|tests/test_projects.py|T-036.json|跨页操作可能过期|本项停止，等待新授权|release|
|T-037|R-07|BUG|P0|ZIP 高压缩比回读失败仍轮换，手动留存缺保护|原导入策略和调度|重复正文可导回，坏包、异常配置和时钟不误删旧包|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/backup_service.py|tests/test_audit_regression.py|T-037.json|内容包不替代系统包|本项停止，等待新授权|release|
|T-038|R-07|BUG|P0|初始化跨阶段失败、悬空附件及残留分享|维护门、同步锁和恢复点|中断冻结可跨重启，保护未选引用，核验严格一致性及回收站分享|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/system_init_service.py|tests/test_audit_regression.py|T-038.json|冻结后需人工核验|本项停止，等待新授权|release|
|T-039|R-02|BUG|P1|批量整理中途失效时仅部分提交|记录事务、页面|批量整理及其追加标签原子提交，失败反馈与刷新正确|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/record_service.py|tests/test_audit_regression.py|T-039.json|旧页面可能仍分次请求，超时先回读|本项停止，等待新授权|release|
|T-040|R-07|ENHANCEMENT|P1|初始化中断后识别恢复点并支持隔离恢复演练|加密备份、恢复门和设置|验真后临时恢复并严格核对，失败拒绝通过，不解冻或覆盖现用数据|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/system_backup_service.py|tests/test_delivery.py|T-040.json|本机演练不含异地和外部依赖|本项停止，等待新授权|release|
|T-041|R-08|ENHANCEMENT|P1|维护门显示写入来源，防止手动与调度并发重入|维护门及插件调度|活动来源和时长可查，重复触发被拦截，完成或异常后可再执行|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/plugins/manager.py|tests/test_delivery.py|T-041.json|单 Worker 进程内|本项停止，等待新授权|release|
|T-042|R-05|ENHANCEMENT|P2|全文检索跨模块筛选与工作记录批量加标签|搜索页面与批量事务|筛选重置与翻页无误选，仅选中记录加标签，保留整理状态并刷新|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/search.js|tests/test_business_loops.py|T-042.json|仅本页|本项停止，等待新授权|release|
|T-043|R-09|ENHANCEMENT|P2|声明式事件订阅自动装配及生命周期查看|插件装载、事件总线与管理页|声明订阅可查可派发，停用卸载生效，异常安装回滚且不重复派发|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/plugins/manager.py|tests/test_delivery.py|T-043.json|仅可信插件|本项停止，等待新授权|release|
|T-044|R-07|ENHANCEMENT|P1|留存预览、演练履历与异常预警|备份与完整性接口|预览不删包，演练成功失败可查并提示异常|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/routers/backup.py|tests/test_workflows.py|T-044.json|异地恢复仍阻塞|本项停止，等待新授权|release|
|T-045|R-05|ENHANCEMENT|P1|五类实体双向追溯|索引、业务表和搜索|双端查证、跳转，排除已删对象|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/repositories/search_repo.py|tests/test_workflows.py|T-045.json|仅可核实关联|本项停止，等待新授权|release|
|T-046|R-05|ENHANCEMENT|P2|常用筛选、跨页批量和快捷操作|检索与批量接口|可保存恢复删除，跨页可控且条件变化清空|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/search.js|tests/test_workflows.py|T-046.json|浏览器本机留存|本项停止，等待新授权|release|
|T-047|R-09|ENHANCEMENT|P2|插件依赖兼容与健康监测|插件清单与运行态|依赖缺失、版本、循环及作业异常可见|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/plugins/manager.py|tests/test_workflows.py|T-047.json|仅可信插件|本项停止，等待新授权|release|
|T-048|R-05|PERFORMANCE|P2|降低大结果集分页开销|SQLite 关键词检索|对照排序、总数和查询成本|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/repositories/search_repo.py|tests/test_workflows.py|T-048.json|混合检索仍需全候选|本项停止，等待新授权|release|
|T-049|R-07|ENHANCEMENT|P1|每日完整性巡检与恢复点预警|维护门与配置|按日防重、站内可见异常并可停用|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/inspection.py|tests/test_workbench.py|T-049.json|仅本机告警|本项停止，等待新授权|release|
|T-050|R-03|ENHANCEMENT|P1|工作台聚焦到期任务与进度|今日任务|逾期优先、进度和任务详情可核对|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/dashboard_service.py|tests/test_workbench.py|T-050.json|按本机配置时区|本项停止，等待新授权|release|
|T-051|R-04|FEATURE|P1|问题派生任务与知识、报告来源追溯|业务详情和 Markdown|显式派生可双向查证，报告展示生成来源|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/report_service.py|tests/test_workbench.py|T-051.json|历史来源不补造|本项停止，等待新授权|release|
|T-052|R-09|ENHANCEMENT|P2|按声明依赖装配及生命周期检查|插件管理器|依赖优先、异常可诊断、生命周期可核对|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/plugins/manager.py|tests/test_workbench.py|T-052.json|仅可信插件|本项停止，等待新授权|release|
|T-053|R-02|ENHANCEMENT|P2|全局快捷操作与移动批量编辑|搜索和记录事务|快捷创建、跨页改项目确认及窄屏可用|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/search.js|tests/test_workbench.py|T-053.json|仅选中记录|本项停止，等待新授权|release|
|T-054|R-05|PERFORMANCE|P2|慢查询、资源与大样本压测|SQLite 和运行时|脱敏有界统计、压力下核对结果|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/database.py|tests/test_workbench.py|T-054.json|进程内采样|本项停止，等待新授权|release|
|T-055|R-01|RELEASE|P1|项目审计与 v2.3.0 发布准入|84ba5cb、隔离镜像及原仓库|版本一致、全回归、镜像及升级恢复核验通过，备份与回退可追溯|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/__init__.py|tests/test_health.py|T-055.json|T-004 异地验收独立阻塞|本项停止，等待新授权|release|
|T-056|R-01|MAINTENANCE|P2|消除六处主程序版本重复维护|FastAPI、MCP、健康、配置与系统包|版本只有一个来源，各入口和新包元数据一致，原备份可验真|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/__init__.py|tests/test_system_backup.py|T-056.json|旧包保留原标识|本项停止，等待新授权|release|
|T-057|R-08|BUG|P1|项目回收与备份一致性|项目与插件联合回归|回收中及还原后严格检查与演练正常|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/integrity_service.py|tests/test_project_integration.py|T-057.json|不追补旧数据|本项停止，等待新授权|release|
|T-058|R-09|BUG|P1|复盘隔离与保存防重|项目与插件联合回归|切换和失败不串写，重试不重复|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/project-retro-aggregator/backend/entry.py|tests/test_project_integration.py|T-058.json|去重限保留的回执|本项停止，等待新授权|release|
|T-059|R-09|BUG|P1|插件重载可靠性|项目与插件联合回归|并发注册唯一，失败保留可用入口|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/plugin-loader.js|tests/test_business_loops.py|T-059.json|个别模块异常需重试|本项停止，等待新授权|release|
|T-060|R-03|BUG|P1|里程碑校验和知识多项目引用|项目与插件联合回归|拒绝跨项目来源，取消引用保留原归属|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_service.py|tests/test_project_integration.py|T-060.json|引用依赖原库|本项停止，等待新授权|release|
|T-061|R-09|ENHANCEMENT|P1|插件事件与项目上下文|项目与插件联合回归|写入后派发，阻止循环，流水线保留项目|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/plugins/manager.py|tests/test_project_integration.py|T-061.json|进程内通知|本项停止，等待新授权|release|
|T-062|R-03|FEATURE|P2|完善项目资料、任务、问题与资源入口|项目与插件联合回归|项目内可编辑、查看关联并直达详情|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/projects.js|tests/test_business_loops.py|T-062.json|工具需启用|本项停止，等待新授权|release|
|T-063|R-03|FEATURE|P2|项目历史、风险、进度与计划|项目与插件联合回归|状态变化可追溯、风险及进度有据可查|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_service.py|tests/test_project_integration.py|T-063.json|限最近 500 条状态变化|本项停止，等待新授权|release|
|T-064|R-03|FEATURE|P2|补充项目管理，解决多项目跟进和记录入口缺失|现有任务、里程碑、问题、记录|聚合可筛选，结项提示可下钻，项目内新增记录回读|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/projects.js|tests/test_project_integration.py|T-064.json|提示不自动结项|本项停止，等待新授权|release|
|T-065|R-08|AUDIT|P1|第二轮深度审计与关联缺陷复核|T-064 与隔离副本|核心六模块、插件、故障恢复和跨项目一致性有证据，关联阻断问题已修复|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_service.py|tests/test_business_loops.py|T-065.json|异地验收独立|本项停止，等待新授权|release|
|T-066|R-06|SECURITY|P0|项目回收后原报告在公开分享与检索仍可读，查询缺回收过滤|报告及分享服务|回收后分享、详情、列表与检索均不可见，还原后有效链接恢复|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/repositories/report_repo.py|tests/test_project_integration.py|T-066.json|不自动吊销|本项停止，等待新授权|release|
|T-067|R-03|BUG|P1|旧页面缺少正文及知识角色校验，记录仅校验日期格式|项目编辑与工作记录|冲突不覆盖、不误解除归属，拒绝无效日期，切换失败保留草稿|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_service.py|tests/test_project_integration.py|T-067.json|兼容未带预期值的旧调用|本项停止，等待新授权|release|
|T-068|R-09|AUDIT|P1|真实第三方服务联动全面实测|公开源、专用目标及授权|逐项核对远端响应、本地回读、送达和未测边界|BLOCKED|NOT_REVIEWED|NOT_DEPLOYED|backend/app/plugins/manager.py|tests/test_plugin_sdk_integration.py|T-068.json|首测两项失败，复核分见 T-069、T-070，缺专用目标|等待可用视觉密钥和专用目标，模型调用不重放|integration|
|T-069|R-09|AUDIT|P1|F-112 用户确认未提供对应视觉 API 密钥，首测 404 根因未定|视觉接口协议、合成调用授权|仅一次识别合成校验词，失败明确提示，人工编辑可用|BLOCKED|NOT_REVIEWED|NOT_DEPLOYED|plugins/ocr-clipper/backend/entry.py|tests/test_new_plugins_suite.py|NONE|见 T-068，不得盲改地址或转发密钥|待提供匹配的服务配置和另行授权后再验，不重试|integration|
|T-070|R-09|BUG|P2|F-132 预置 36氪 源多次返回 HTML，无法解析订阅，远端原因 UNKNOWN|可用公开订阅|可读源能入库，非订阅响应有明确提示且不影响其他源及旧缓存|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/daily-hotspots/backend/entry.py|tests/test_daily_hotspots.py|T-070.json|上游内容和可用性可变化，自建源不自动改址|本项停止，等待新授权|release|
|T-071|R-09|BUG|P1|审查 RSS 与今日热点刷新过程中旧结果覆盖新配置、已移除源恢复和缓存不一致|单进程调度与插件 API|并发编辑不丢失，旧响应不混入，清空源后仅显式恢复，缓存计数随删除更新|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/rss-digest/backend/entry.py|tests/test_subscription_refresh.py|T-071.json|外部源可用性不在本项|本项停止，等待新授权|release|
|T-072|R-03|BUG|P1|任务管理项目过滤器无法过滤，排查其他页面同类问题|项目选项及分页查询|项目可选择，按项目限制结果，切换与清空生效，核对同类页面|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/pages/tasks.js|tests/test_project_filters.py|T-072.json|项目列表读取失败需可恢复|本项停止，等待新授权|release|
|T-073|R-03|BUG|P1|按审计顺序整改跨项目误操作、选项过期和复盘漏计|项目上下文与关联完整性|切换隔离详情、关联可核验、插件和新建继承项目、记录可分页检索、复盘含引用|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/project-filters.js|tests/test_project_integration.py|T-073.json|历史跨项目关联只提示，未归属对象不触发确认|本项停止，等待新授权|release|
|T-074|R-03|ENHANCEMENT|P1|增强项目依赖预警、记录进展、插件追踪和阶段报告，第三轮集成审计|项目计划与事件总线|预警和建议可解释，记录和插件可追溯，阶段报告与项目口径一致，隔离核验跨项目和异常|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_activity.py|tests/test_project_integration.py|T-074.json|瞬时事件不替代历史|本项停止，等待新授权|release|
|T-075|R-03|ENHANCEMENT|P1|项目工作分解与关键路径|项目计划和前置关系|可编辑层次与工期，识别环和阻塞，显示关键路径和预测|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/project_activity.py|tests/test_project_integration.py|T-075.json|估算非承诺|本项停止，等待新授权|release|
|T-076|R-02|ENHANCEMENT|P1|工作记录关联推荐|当前项目有效条目|按内容推荐任务问题知识，手动采纳，回读链接|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/record_matches.py|tests/test_project_integration.py|T-076.json|相似度不代表正确性|本项停止，等待新授权|release|
|T-077|R-09|ENHANCEMENT|P1|流水线执行历史与失败重试|插件事件和生命周期|保存脱敏历史，追踪产物，安全重试防重放|CLOSED|NOT_REVIEWED|DEPLOYED|plugins/workflow-pipelines/backend/entry.py|tests/test_project_integration.py|T-077.json|结果不明禁止重放|本项停止，等待新授权|release|
|T-078|R-03|ENHANCEMENT|P2|项目驾驶舱|项目进展和变化|可解释健康度、趋势和风险分布，能定位项目|CLOSED|NOT_REVIEWED|DEPLOYED|frontend/js/components/project-list.js|tests/test_project_integration.py|T-078.json|历史窗口有限|本项停止，等待新授权|release|
|T-079|R-04|ENHANCEMENT|P2|跨项目报告与阶段对比|项目与报告|汇总所选项目，选择模板，比较阶段，保存回读|CLOSED|NOT_REVIEWED|DEPLOYED|backend/app/services/portfolio.py|tests/test_project_integration.py|T-079.json|人工复核共享范围|本项停止，等待新授权|release|
|T-080|R-08|ENHANCEMENT|P2|全局数据治理预览|关联和完整性|检测孤立数据与异常关联，提供无写入处置预览|IMPLEMENTED_UNVERIFIED|NOT_REVIEWED|NOT_DEPLOYED|backend/app/services/integrity_service.py|tests/test_project_integration.py|NONE|预览不修改数据|按序实施和验证|release|

历史索引以 `git show e98638b:docs/PROJECT_STATUS.md`、`git show e98638b:docs/01-audit/TECH_DEBT.md` 和该提交的 PRODUCT_BACKLOG 为线索。曾记载 WM1～5 离线 408 通过、11 实机排除。历史报告不能代替当前验证。已关闭行仅保留最近一组，按[流程](DEVELOPMENT.md)用 Git 和证据文件归档。最新测试按任务证据及检查点查看。
