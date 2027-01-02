# 自主开发流程

从项目根使用 Codex。先看 [AGENTS](../AGENTS.md)，再看[当前状态](PROJECT_STATE.md)。[官方指令规则](https://developers.openai.com/codex/guides/agents-md/)按全局、仓库根至当前目录加载，同层优先 AGENTS.override.md，其次 AGENTS.md 再到配置的回退名，每层取一份。近目录指令后合并，默认项目上限 32 KiB（project_doc_max_bytes）。[技能发现规则](https://developers.openai.com/codex/skills/)从当前目录到仓库根扫描 .agents/skills。默认可由描述匹配或显式使用 `$dwr-maintenance` 等。客户端有差异时直接按根指令读取对应文件。更改后开新会话，以 `codex debug prompt-input '继续开发'` 本地检查首尾及技能路径，不保存或传播整个输入。

## 从请求到交付

1. **恢复**。运行 `make resume`、`git status -sb -uall`、`git diff --stat`、`git diff --cached --stat`、`git log -1`、`git check-ignore .env worklog/ data/ backend/data/worklog.db`。核对工程差异归属、检查点、相关需求和风险。仅查必要历史。只读审计只给发现和证据。明确要求整改时继续实施。
2. **需求**。整理场景、成功和失败结果、边界、权限、非功能指标及未决业务点。在 REQUIREMENTS 追加或沿用 R 编号，在 PROJECT_STATE 追加 T 编号。记录原话脱敏摘要、授权和不能做的事。
3. **设计**。对照架构和决策，从交互到存储明确依赖、兼容、有效性、锁、失败补偿、迁移、回滚和测试。仅长期取舍进 DECISIONS。
4. **规划**。小任务用检查点的待办，复杂任务按可验证依赖拆行。明确每行必跑范围。包括 UI、数据、安全、文档和验收。普通步骤不逐项请示。
5. **实施**。缺陷先复现并留失败证据，再修根因补回归。重构先建行为基准，优化比较同负载。功能先锁定正反契约，再贯通界面、服务和数据。沿用既有风格、类型和错误信封，禁止占位成功。
6. **闭环**。实测入口、API、服务、持久化、刷新回读。按影响测试增删改查、分页排序、附件关联、重启、权限、错误反馈与跨模块联动。
7. **自动测试**。按[质量规范](QUALITY.md)做定向、集成和回归，在更改前后记检查点。只在临时副本运行应用和测试。 新测试在模块内显式标注层级或登记 tests/conftest.py，见[测试分组](QUALITY.md#测试分组)。新增实机用例必须显式标注 system 或 e2e，禁止落入离线套件。
8. **独立审查**。初测后由只读审查任务或独立轮次反查 diff、契约和 G01～G18。记录复现位置、严重性及残余风险。一个文件同一时间一个写入者。
9. **整改**。失败时保留原因、失败命令、退出码和影响，补反例后重跑。连续失败且无新证据时停止该项，留 VERIFICATION_FAILED 或 BLOCKED，并做其余安全工作。
10. **验收**。按证据完成技术判定。用户验收与上线单列。缺任何适用强制结论不能关单。
11. **版本**。按下方文档联动表同步受影响手册、债务、变更记录及证据。明确路径审查和提交，提交后再写检查点。
12. **交付**。开发通过后立即按[日常交付范围](OPERATIONS.md#routine-delivery)衔接合并、推送、部署与核验。简报变更、测试、边界、剩余风险、生产状态及需决定事项。继续已授权计划，范围用完即停。

## 开发约定

Python 3.11 为镜像基准。使用 venv、backend/requirements.txt、Node、Docker Compose 和 Chrome/Chromium。缺依赖时在新的独立环境创建 venv 后安装需求，禁止覆盖现有环境。版本范围与 pip check 不保证镜像兼容。运行方法见[运维手册](OPERATIONS.md)。

- 服务按实体复用 schemas、router、service、repo，统一鉴权、参数校验、错误码、请求 ID 与脱敏日志。避免循环依赖及进程级无界共享状态。
- 明确实体 ID、文件和库的权威字段。使用连接上下文、事务与维护门控，检验关联、索引、附件与回滚。迁移必须支持已知旧结构隔离演练、重复执行和失败还原。
- 原生 ES 模块沿用 api、router、组件和样式，处理加载、空态、失败、重复点击、异步竞态和跨页刷新。对不可信文本转义。浏览器验证真实操作。
- 按 [SDK 示例](PLUGIN_SDK.md)和当前 sdk.py、manager.py 开发。最小声明权限，数据和配置按插件分区，通过 SDK 和授权事件联动。验证安装、升级、停用、卸载、调度清理与失败回退。若 plugins 是生产直接挂载源，在单独工程工作区实施和提交，未获授权不得修改挂载源。

<a id="doc-sync"></a>
## 每次开发同步修订文档

项目手册集中在 docs/，文件名使用英文大写单词和单下划线，扩展名为 .md，例如 USER_GUIDE.md。正文沿用中文。优先更新现有入口，新增手册先登记至 scripts/checkpoint.py 的 DOCS。改名时同步 README、指令、技能、脚本、测试和文内链接，历史验收证据保留原版本路径。

分析时先列受影响读者和入口，实施时同步改正文，提交前按实际结果校对。覆盖所有命中的行。不要另建版本附录、复制任务状态或用空改动过门禁。

|发生的变化|同一任务中修订的入口|审查问题|
|---|---|---|
|新功能、行为、规则、已知限制|[合并需求](REQUIREMENTS.md) 与对应使用或操作手册|编号、来源、成功、失败和验收是否清楚|
|页面、快捷键、提示、数据后果|[使用手册](USER_GUIDE.md)|按实际入口能否走通，更新前后有何风险|
|新增、改名或下线插件|需求中的清单、使用手册的应用入口，涉及契约时更新 [SDK](PLUGIN_SDK.md)|清单 ID、路由、前置条件、权限和卸载后果能否核实|
|API、SDK、事件、开发工具|[开发与插件 SDK](PLUGIN_SDK.md)、[架构](ARCHITECTURE.md)相关段落|样例能否运行，兼容与错误路径是否明确|
|模型、边界、事务、持久化|架构及必要的 [决策](DECISIONS.md)|能否定位权威数据、迁移和恢复证据|
|配置、部署、同步、备份、授权|[运维手册](OPERATIONS.md)，影响用户时更新使用手册|是否列出默认值、停止条件、验证和回退|
|流程、测试、门禁|本页与[质量标准](QUALITY.md)，按影响更新 AGENTS 和对应技能|失败是否真被拦截，断点与证据是否可追溯|

同时按影响更新 README 的导航和 CHANGELOG。内部修复即使界面无变化，也要在对应设计或质量章节补充实际约束、回归条件或故障定位。纯审计和只发布既有产物按原范围执行，包含代码改动时先建对应开发任务。不要为满足检查改无关手册。

## 唯一任务表与检查点

逐行使用 PROJECT_STATE 表头和紧凑管道格式，不在单元格内放管道。实现和测试列各写一个实际文件，更多路径进证据。新建前可指向现有承载模块和测试入口。类型 FEATURE、ENHANCEMENT、BUG、REFACTOR、SECURITY、PERFORMANCE、TECH_DEBT、MAINTENANCE、RELEASE、AUDIT。P0 数据、安全或核心阻断，P1 主链和一致性，P2 一般功能与维护，P3 体验。问题行包含根因或 UNKNOWN、影响、验证和整改建议。

通常 PENDING → IN_PROGRESS → IMPLEMENTED_UNVERIFIED → VERIFIED → CLOSED，满足关闭条件可由脚本直接从待验进入 CLOSED。另有 VERIFICATION_FAILED、BLOCKED、DEFERRED、UNKNOWN。用户列 NOT_REVIEWED、ACCEPTED、REJECTED、DEFERRED、WAIVED 或 UNKNOWN。生产列 NOT_DEPLOYED、DEPLOYED、ROLLED_BACK 或 UNKNOWN。历史已关行在有对应证据提交后按需归档，以 docs/evidence 文件名和 `git log -S'|T-编号|' -- docs/PROJECT_STATE.md` 查找，禁止复用编号。

每个重要节点执行下式，替换为真实工程摘要。

```sh
.venv/bin/python -IB scripts/checkpoint.py save T-编号 '当前步骤' '下一具体动作' \
  --request '脱敏原需' --scope '已授权范围' --done '已完成' --tests '已跑及结果' \
  --remaining '未做步骤及未跑检查' --decision '相关决策' --blocked '阻塞或无'
```

本机 docs/.checkpoint.json 只记录最近工作，自动取时间、分支、HEAD、工程路径和差异指纹，以文件锁、同目录临时写、fsync 和原子替换持久化。任务状态只在表中维护。开始、关键操作前、改动后、测试后、整改后、验收、阻塞、提交后和结束立即写。禁止密钥、私人内容和未脱敏路径。安全过滤不替代人工审查。

收到“继续”“恢复任务”等，先 make resume。出现 DRIFT、缺失、损坏或运行中断时对照当前树、索引、提交和回执重建断点。检查点只筛选工程路径，必须核查完整 Git 差异。已做步骤有可靠证据则跳过，正在执行的步骤结果为 UNKNOWN，先查副作用再安全复测。仅恢复原授权，CLOSED 不重放，待办、阻塞和延期不自动执行。跨机器只有已提交状态与证据可用。

## Git

可用独立本地任务分支。先区分历史差异、用户文件和本次工作。只 stage 逐项核过的路径，共用文件分块。检查 `git diff --check`、`git diff --cached --check`、暂存文件名和内容，排除密钥、令牌、个人记录、数据库与侧车、附件、配置、备份、日志和生成物。已有暂存不得夹带；必要时用隔离索引或暂停提交。按范围创建可恢复本地提交，标题写入本任务编号（如 fix(T-017)），实现提交与关单之间不得混入其他任务，使用 `git show --stat HEAD` 和状态复核，更新检查点。禁止 add .、强制覆盖、清理未知路径、破坏历史或未经授权 Push。仅清理经用户指定且已合入的临时工作树，逐项检查忽略文件和挂载，保留证据及回退点。代码回退先在隔离分支以反向提交核验，数据恢复另行处理。

性能变更先在隔离副本运行 `.venv/bin/python -IB scripts/quality.py test tests/test_next.py::test_volume` 获取同负载基准，再比较查询调用、分配峰值和结果顺序。涉及装配与备份时同时复核失败隔离、摘要变化及旧客户端行为。详见[验收标准](QUALITY.md)。
