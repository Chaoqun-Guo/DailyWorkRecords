# 有效需求与功能基线

面向个人工作者的单用户本地工作台。快速采集，按项目和任务整理，记录问题与解决过程，沉淀知识，生成可追溯报告。核心路径不依赖外部模型。编号永久唯一，按[任务表](PROJECT_STATE.md)需求列反查工作与证据。新需求追加行并写清来源、失败分支与可观察结果。未排期的能力不创建虚假完成任务。

CONFIRMED 来自本次指令。SPEC 继承[原需求](个人工作记录与知识管理系统需求文档.md)第 3、4、9、14 章和[附录](需求文档增量附录（V2.1~V2.2）.md)实际 F-87～128 行。AS_BUILT 为源码观察，ASSUMPTION 需验证。下表列出实现边界，除已绑定实测场景外完整性均为 NEEDS_VERIFICATION。旧文档中数量、接口与完成声明不能覆盖现状。

|需求|来源|目标与验收标准|当前证据入口及边界|
|---|---|---|---|
|R-01|CONFIRMED|自然语言驱动本地交付，保护历史修改，能断点续做，强制验证失败不得关闭，禁止未授权发布|AGENTS.md、scripts/quality.py、tests/test_engineering_gates.py，按 V01～V10 验收|
|R-02|SPEC|首页布局、收件箱、记录与附件，采集后可整理、补记、编辑、版本回看、删除恢复；刷新不丢输入或关联|dashboard、notes、record_service、attachment_tx_service；test_records、test_attachment_tx，历史转化路径需复核|
|R-03|SPEC|任务看板与列表可切换状态，项目里程碑、时间线及总结重开可查，统计包含全部匹配项|tasks、projects、project_service；test_tasks、test_projects，手写总结回读部分实现|
|R-04|SPEC|问题追踪现象、原因、解决方案和关联记录，已解决问题可检索。日报至项目报告尊重手改，AI 建议由用户选择应用|problems、reports、problem_service、report_service；test_problems、test_reports，知识沉淀提示仅界面可见，独立建文未证实|
|R-05|SPEC|知识、标签、双链、图谱、搜索、问答，命中可回原文，无模型可用核心检索，筛选翻页结果一致|knowledge、search、rag_service、search_repo；test_knowledge_graph、test_ai_subproject_a，全文召回有上限|
|R-06|SPEC + AS_BUILT|管理员登录与失效控制，最小权限采集、分享过期与撤销、通知脱敏与幂等。外部 MCP 工具读写符合 scope|auth、shares、ingest、notifications、mcp；test_auth、test_subproject_c、test_notifications_reliability。外部 API 有意独立，MCP 状态工具静态契约不匹配，真实渠道 UNKNOWN|
|R-07|CONFIRMED|内容导入导出与完整系统备份分开。校验 ZIP、密钥和归档，失败回滚，证据不足冻结，原库和附件原名时间可核对|backup、system_backup_service、import_tx_service；test_system_backup、test_zip_import_tx_and_recovery。加密包创建验真下载见 API，完整还原见服务层|
|R-08|CONFIRMED|保护生产路径，写入受维护锁和连接生命周期约束，文件、索引、关联一致。同步预览冲突、空源和超限删除中止，归档保留|sync.sh、sync_service、database、file_batch；test_sync_safety、test_sqlite_connection_lifecycle、test_consistency_and_init_trash。真实同步、灾备和部署不继承离线结果|
|R-09|SPEC + AS_BUILT|插件可发现、启停、排序、配置、调度和卸载，扩展路由、挂件、实体动作可操作。数据隔离且安装失败可回退|plugins/*/plugin.json、plugin-loader、manager、install_tx；test_plugin_zip_tx、test_plugin_sdk_integration。附录 18 项之外另见音频、图像、PDF、工作流与自动化等清单，逐项端到端 UNKNOWN。PDF 工具箱处理须可停止等待，失败可见可重试，不重复提交，结果可下载、刷新历史回读（test_pdf_toolkit_browser）|

非功能要求包括 Markdown 可迁移、前端原生模块、移动布局与主题、输入校验、错误可见、日志脱敏、数据最小外传、并发失败可恢复。新增性能要求先录负载、硬件和测量指标再比较。禁止以索引代替原库或推算历史附件元数据。无法恢复的原始签收和性能阈值为 UNKNOWN。
