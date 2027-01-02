# DailyWorkRecords · 个人工作记录与知识管理系统

个人工作台。把随手记录关联到任务、项目和问题，再整理成知识或报告。Markdown 保存正文，SQLite 同时保存索引和不可从正文恢复的业务信息。核心记录、查询和规则报告可以在本地使用。模型、外部采集、通知、插件外联与 WebDAV 依配置工作。

项目计划中的甘特图可按预计工期定位超载任务。工作记录详情提供本地分类和关联回顾。操作见[使用手册](docs/USER_GUIDE.md)。

升级前请查看[部署与回退说明](docs/OPERATIONS.md)。报告编辑客户端需回传读取时的版本号。

|现在要做什么|从这里开始|
|---|---|
|第一次登录、记一条工作、生成日报|[用户使用手册](docs/USER_GUIDE.md)|
|查插件入口、PDF 处理或同步提示|[应用中心与插件速查](docs/USER_GUIDE.md#应用中心与插件速查) · [同步与备份](docs/USER_GUIDE.md#同步备份与危险操作)|
|查产品范围、原需求及后续扩展|[合并需求文档](docs/REQUIREMENTS.md) · [任务、缺口和部署状态](docs/PROJECT_STATE.md)|
|理解存储、接口、权限、并发和恢复|[系统架构与设计](docs/ARCHITECTURE.md) · [长期决策](docs/DECISIONS.md)|
|开发功能或插件|[开发与插件 SDK 手册](docs/PLUGIN_SDK.md) · [自主开发流程](docs/DEVELOPMENT.md) · [质量与验收](docs/QUALITY.md)|
|安装、发布、迁移、排障或回滚|[部署与运维手册](docs/OPERATIONS.md) · [变更记录](CHANGELOG.md)|
|交给 Codex 开发或从断点继续|[长期工程指令](AGENTS.md) · [文档联动规则](docs/DEVELOPMENT.md#doc-sync)|

开发者在准备好依赖的独立检出中运行 `make doctor` 和 `make trace`，再用 `make dev` 启动临时副本。`make release-check` 运行离线发布检查，不会部署。当前工作区可能挂载真实数据与插件，禁止直接在仓库根运行 pytest、启动业务服务或进行覆盖式导入。

工作台按逾期和到期时间分组展示今日进度。问题可派生任务和知识，报告可查生成来源。命令面板直达今日、逾期和巡检入口，搜索结果可批量改项目。管理员可按需开启站内巡检并查看慢调用和进程指标。

系统配置支持对加密系统包执行[隔离恢复演练](docs/OPERATIONS.md#init-failure)，并可预览 ZIP 轮换、查看演练履历、写入来源与插件健康。全文搜索支持双向关联追溯、本机常用条件和可选跨页追加标签。项目详情可直接进入[限定范围的搜索和批量加标签](docs/USER_GUIDE.md#报告知识与搜索)。

**备份请同时保护原库与文件。** 内容 ZIP、同步副本和索引重建都不能替代完整、已验真的系统备份。
