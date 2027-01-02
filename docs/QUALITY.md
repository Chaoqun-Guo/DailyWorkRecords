# 质量门禁与技术验收

## 统一入口

在仓库根执行。make 调用 `.venv/bin/python -IB scripts/quality.py`，成功为 0，失败非零。需精确子进程退出码时直接执行 Python 入口。失败保留终端摘要和脱敏原因，不把整份日志纳入 Git。

|命令|实际范围|
|---|---|
|make doctor / make static|忽略规则、隔离路径、依赖及 Node 版本 / Python 3.11 语法与 JS 模块语法，不含静态类型证明|
|make trace / make resume|登记、证据、核心链接、技能和规则检查 / 断点与 Git 现场对照|
|make backend / make integration|unit 或 api 标记 / integration 标记，其他层单独运行，完整回归不依赖这两个过滤器|
|make frontend / make e2e|静态资源与侧栏 / 真实无头浏览器、回环桥与 TestClient 覆盖导入恢复、PDF、六模块和插件路由、初始化与拉取确认。浏览器的 WebDAV 差异与合并使用替身，协议另验|
|make consistency|跨资源、附件、连接、ZIP、加密备份、插件事务和混合恢复|
|make collect / make test / make offline|收集全部 / 执行离线 / 收集并执行离线。单项用 Python 入口追加 test tests/test_auth.py 等|
|make compose / make release-check|临时配置静默解析 / trace、隔离、依赖、静态、Compose、收集与完整离线回归|
|make context / make webdav|单独执行本机合成 BuildKit 过滤 / 无宿主挂载的 rclone 隔离协议、合并及本机加密传输恢复。另跑这两个门禁，异地验收独立取证，见运维手册|

禁止在源树直接 pytest。门禁只复制允许的工程输入，拒绝路径重叠、链接和敏感路径。临时 HOME、TMPDIR、.env、插件、Markdown、SQLite、附件及测试密钥独立，关闭同步，不继承服务配置。Python sitecustomize 阻止出站 IP 连接和外部解析，浏览器使用独立配置及本机随机端口。此保护不覆盖任意原生程序或子进程，新增外联须使用替身或禁网容器。实机 system/e2e 明确 NOT_RUN。通过只覆盖实际选择范围。空套件、非零、跳过、预期失败均不得充当验证通过。类型、性能、安全、故障注入等按风险追加并记证据。

## 测试分组

收集时先应用 tests/conftest.py 的模块映射，再核对每项至少具有 unit、api、integration、smoke、regression、system、e2e 之一。缺少分组以 UsageError 拒绝收集。分组可重叠，不得相加作为总数。离线套件仍排除 system 和 e2e，实机验证须另行指定隔离目标。

## Definition of Done

|编号|需有的证据|
|---|---|
|G01|需求逐项对应可观察验收结果|
|G02|实现无占位、假成功、未完成分支|
|G03|职责、依赖、兼容与现有架构一致|
|G04|UI、API、服务、数据模型及错误契约一致|
|G05|从真实入口走通业务、刷新及反馈|
|G06|保存、回读、更新及适用的恢复实证|
|G07|异常、边界、失败重试和错误提示|
|G08|文件、索引、附件、关系、插件数据一致|
|G09|最小权限、输入校验、脱敏、密钥与测试隔离|
|G10|并发、事务、锁、资源释放和失败恢复|
|G11|适用自动化实际通过，无隐藏跳过|
|G12|多模块真实集成与必要的外部替身边界|
|G13|受影响的历史行为回归|
|G14|独立审查完成，阻断问题已整改并复测|
|G15|按[文档联动表](DEVELOPMENT.md#doc-sync)核对所有受影响正文和样例，证据列出实际路径及适用边界|
|G16|需求、代码、命令、环境、版本、结果可追溯|
|G17|范围清楚，敏感检查及安全本地恢复点|
|G18|开发、离线、集成、用户签收与生产状态分开|

## 资源及兼容性回归

T-027 的上传内存测试从 multipart 暂存完成开始，到交给导入服务为止。8 MiB 测试包的额外 Python 分配峰值应低于 2 MiB。另测真实事务、来源改变、客户端断开、快照写入失败、旧库迁移和有效关系重建。不要将这一数值当作整个恢复流程的内存上限。浏览器回归覆盖慢页晚到、保存失败留页、并发跳转只保存一次与未确认润色稿。

升级 Python 或锁定依赖时检查完整告警来源。SQLite 日期隐式适配警告在导入用例中视为错误。单独跟踪 Starlette TestClient、pytest-asyncio、PyMuPDF 和底层绑定的兼容性，保留上游告警，禁止整体屏蔽。

## 文档一致性检查

make trace 核查登记表、手册本地文件链接、原有 F 和 N 编号、内置插件 ID 与名称、静态注册的页面入口、核心路由文件及 Compose 和 Settings 的配置名。所有现有手册进入候选指纹。docs/ 顶层已跟踪的 Markdown 手册和登记项须使用英文大写文件名，单词用下划线分隔。新增手册须登记在 scripts/checkpoint.py 的 DOCS，独立状态表 PROJECT_STATE.md 除外。动态路由、表述准确性、跨页锚点、示例及隐私边界仍需独立审查。清单或代码变动应先更新正文。退役功能保留编号并说明替代路径，不能删号。下线插件的历史 F 行改用普通文字说明，第二列不再使用反引号标记活跃清单 ID。

新工程任务在证据顶层填 implementationCommit（完整实现提交哈希）和 documentation（本任务已修订的权威手册路径数组）。默认比较实现提交与第一父提交。跨多提交时添加 documentationBase，填写任务开始前的完整祖先提交哈希。实现提交必须是关单时的 HEAD，范围内每个提交标题均须包含独立任务编号，例如 docs(T-018)。G15 必须 PASS。列出的手册须有新增或修改且与磁盘一致。FEATURE 必含 docs/REQUIREMENTS.md。README、状态、变更日志、验收记录不能单独满足。只读 AUDIT 和纯 RELEASE 不强制改手册。旧证据保留当时的契约。G15 仍须逐项检查内容与改动相符。

## 同版本联合回归

只有同一个候选、都登记 release 的活动任务可共用一次执行。例 `.venv/bin/python -IB scripts/quality.py release --task T-003 --task T-009`。重复编号、范围不符、候选或任务漂移均拒绝。每项单独记录契约、完整命令和回执。失败时不得以同组其他证据代替。分别复核 G01～G18 并逐项 close。开发提交标题须包含对应任务号。

## 如何关单

1. 先在任务末列写必跑套件。小改用 test 并登记完整测试文件，专项可选 backend、frontend、integration、consistency、e2e，常规回归 offline，初始化、发布和大范围用 release。其他适用项仍须单独通过。禁止因失败缩小范围。任务进入 IMPLEMENTED_UNVERIFIED。
2. 执行 `.venv/bin/python -IB scripts/quality.py release --task T-编号`，按登记替换套件。test 后须在 --task 前写登记文件。绑定运行先把本机 docs/.gate-T-编号.json 设 UNKNOWN，结束写 PASS 或 FAIL。定向命令不能覆盖更大范围的绑定回执。保留失败原因和重验结果。检查环境或指纹变化，代码、依赖、配置、规则、验收标准或目标环境变化须重新核验受影响项。
3. 以 docs/evidence/T-018.json 为格式示例，证据文件按任务命名。复制本次原始回执到 run，填任务、需求、标准、实现位置、测试位置、边界、审查和全部 gates。每项用 PASS 加具体依据或 N/A 加可核对理由。不得用不适用、豁免、skip 或 xfail 掩盖缺陷。证据范围区分静态、Mock、真实集成、浏览器、离线和生产。自动检查结构和回执，证据语义由独立审查负责。
4. 先确认可恢复的实现提交。运行 `.venv/bin/python -IB scripts/checkpoint.py close T-编号` 校验最新回执、候选指纹、状态及全部门禁并原子改表。再 make trace、复查差异、提交状态与证据、更新断点。手改表不能替代此流程。历史证据仅证明记录时的版本，不能当新候选通行证。

发布还须符合[运维准入与回退](OPERATIONS.md)。离线回归不包含真实业务镜像构建、实机写入、异地恢复或生产验证。任一必需验证未过不得发布。

### 大数据量与并发读回归

`tests/test_next.py::test_volume` 在隔离库构造万条任务及检索项，读取百条 Markdown 记录。检查列表调用计数小于 30、推荐请求的 Python 分配峰值小于 4 MiB、分页去重及四个线程对六类接口的读回。合成索引和元数据不能作为真实数据一致性证据。保留运行时耗时供对比，不用单次时延承诺吞吐量。
