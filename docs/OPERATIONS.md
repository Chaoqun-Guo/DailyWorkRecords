# 部署、运维与故障恢复手册

先核对[实际版本和本机基线](PROJECT_STATE.md)、[授权边界](../AGENTS.md)与目标主机。以下命令是分场景的操作参考。现用仓库混有真实挂载，禁止把新装、测试或演练命令直接套到现用环境。

|目的|入口|停止条件|
|---|---|---|
|开发或离线验证|make doctor、make dev、make offline|路径重叠、真实配置、工作区不是临时副本|
|准备发布|make release-check、make context、make webdav，另验实际镜像|缺依赖、镜像、备份或迁移演练证据|
|生产变更|记录目标、批准项目、可恢复版本和窗口|未逐项授权、数据或版本不明、存在冻结|
|同步排障|先查状态、挂载、日志和差异，只读核对|有未提交事务、来源骤减、拟删除或同名冲突未明确|

生产部署、容器启停重建、迁移、导入、批改、索引重建、删除覆盖恢复、删除真实备份、修改密钥或 WebDAV、上传、推送和付费均须各自明确授权。授权只覆盖指定目标和本次范围。Git 提交不备份数据。故障时先保全原件，严禁删锁、覆盖旧库或自动回填。

## 开发和测试环境

在独立源码检出按[开发手册](PLUGIN_SDK.md)准备依赖。make dev 建立一次性副本，按终端显示的临时目录查阅一次性密码，仅访问输出的 127.0.0.1 随机端口。结束后销毁。make offline 使用独立工作区、SQLite、插件、HOME、临时目录与测试配置，禁用真实同步。现用 plugins 宿主目录可能直接供生产读取，不要原地修改。

Docker 演练要用独立清单、唯一项目与容器名、新目录和临时凭据。禁用外部卷、外联与真实同步，端口只绑定回环或不发布。检查最终解析的服务名、挂载真实路径、网络、卷、端口、启动命令和镜像 ID。原清单有固定容器名，单改 `-p` 不能隔离。备份、恢复和迁移先在可丢弃副本验证。

## 配置与首次部署

[Compose](../docker-compose.yml) 从项目配置插值，再分别注入服务。[Settings](../backend/app/config.py) 原生运行还会读取当前目录 .env，禁止额外字段。不要让原生服务读取含 SYNC_MODE 等 Compose 专属变量的文件。[示例](../.env.example) 只作字段提示，不可直接上线。

|配置|来源与约束|
|---|---|
|WORKLOG_ROOT、WORKLOG_DATA_DIR、WORKLOG_PLUGINS_DIR|原生运行明确设置互不冲突的目录。Compose 固定映射 ./worklog、./data、./plugins 到 /app 下对应位置，plugins 只读。修改 .env 路径不会移动挂载|
|WORKLOG_ENV|隔离门禁使用 test。禁止用更改环境标志绕过路径保护|
|WORKLOG_SECRET_KEY、WORKLOG_ADMIN_PASSWORD|分别设置强随机签名密钥和独立初始密码。前者也影响加密配置，不能随意替换。初次初始化后认证以 app_config 中的哈希为准|
|WORKLOG_BACKUP_KEY_HOST_FILE、WORKLOG_BACKUP_KEY_FILE|前者为 Compose 宿主 Secret 源，默认 ~/.config/dailyworkrecords/system-backup.key。后者为后端读取路径，容器内固定 /run/secrets/system_backup_key|
|WORKLOG_PORT、WEBDAV_PORT|默认宿主端口 8080、8081。原映射未限制到回环，先限制暴露范围|
|TZ、LOG_LEVEL、MAX_UPLOAD_SIZE|默认 Asia/Shanghai、INFO、20971520 字节。普通附件上限、ZIP 策略、插件与反代限制分别生效|
|WEBDAV_URL、WEBDAV_USER、WEBDAV_PASS|内置目标为 `http://webdav:8081`，外部目标使用经验证的 HTTPS。客户端和内置服务共用变量，勿使用默认凭据|
|SYNC_ENABLED、SYNC_INTERVAL|默认 false、300 秒。禁用调度不会关闭独立 WebDAV 服务|
|SYNC_MODE|仅 sync 读取。新环境明确设置 copy 或经审查的 mirror。缺省 legacy 兼容旧镜像行为|
|SYNC_REQUIRE_MOUNT、SYNC_MIN_SOURCE_FILES、SYNC_MAX_SHRINK_RATIO|默认 true、1、50，最后一项为文件数允许下降百分比|
|SYNC_MAX_DELETE、SYNC_MAX_DELETE_RATIO、SYNC_TIMEOUT_SEC|默认 20、50%、600 秒。copy 强制删除数上限为 0。不要用提高阈值处理异常|
|LLM_API_KEY、LLM_API_URL、LLM_MODEL|可选。另查设置页的运行时配置。核对提供方、发送范围和配额，不在日志输出密钥|

**新装顺序**

1. 选择空目录与已审查版本。准备宿主目录、足够磁盘空间及只允许管理用户读取的配置。签名、管理员、WebDAV、备份均使用不同凭据。在启动前将独立备份密钥另行离线保管。使用非符号链接普通文件，单行 UTF-8，去空白至少 12 字符、文件最多 4096 字节。建议随机 32 字节以上再编码，权限 0400 或 0600，核对容器内实际可读。默认 Secret 目标对 root 文件另允许 0440 或 0444。禁止把密钥正文写入命令行、.env、HTTP 头或 Git。API 拒绝 X-Backup-Key。
2. 仅单 Worker。先禁用同步。用本机受控配置限制发布地址，例如后端绑定 `127.0.0.1:8080:8080`。反向代理开启 TLS，保留 Host、授权头和转发协议，校准请求体与超时上限。内置 WebDAV 不需要宿主访问时不要向外发布端口。配置外部目标时尤其注意 sync 的 depends_on 与内置服务共用凭据，先在独立编排里解除不需要的依赖和监听。
3. 仅在获准的新安装目标校验清单和镜像。backend 由 backend/Dockerfile 构建，sync 由 docker/sync.Dockerfile 构建。预先核对实际镜像 ID 与候选一致。下列示例仅启动已具备本地镜像的新后端。端口变化时相应替换。

```sh
docker compose config --quiet
docker compose config --services
docker compose config --images
docker compose up -d --no-deps --no-build --pull never backend
docker compose ps
curl --noproxy '*' -fsS http://127.0.0.1:8080/api/v1/system/health
```

4. 核对登录、SQLite、FTS5、可写性、插件、挂载和首次加密备份。健康探针会创建并删除临时文件。需要内置 WebDAV 时，先核凭据及暴露范围，再独立启动服务。真实同步须另行授权。先保持 sync 停止，核对目标和恢复点。要在页面预览，backend 必须配置 SYNC_ENABLED=true 和有效 WEBDAV_URL，获准后按需单独重建 backend。预览并排查同名冲突，确认客户端指向同一目标且模式正确后，最后启动 sync。容器一启动就可能上行。
5. 配置变更需重建受影响服务才会载入，restart 不会替换容器环境。保留旧镜像和受控配置。按服务执行 `docker compose stop -t 30 sync` 等命令前核查是否空闲、是否授权。禁止整组拆除、删卷或无差别重建。

## 备份、验真与恢复

|方式|包含与排除|如何验收|
|---|---|---|
|内容 ZIP|worklog 正文与附件，排除 .sync 和临时文件。不含原库、插件私有数据、配置及密钥|解包前校验，在隔离副本回读正文、关联与附件|
|加密系统包 .dwrbackup|SQLite 一致快照、工作区、插件数据、自定义代码及元信息。不含 .env、密钥、内置源码、日志、备份和 WebDAV 两区|回读密文 SHA-256、验真、隔离恢复，再比较逻辑指纹、外键与文件清单|
|独立恢复材料|原镜像、内置插件版本、签名密钥、独立备份密钥、受控配置以及必要的远端副本|逐项关联相同时间点，密钥与归档分开保管。同机副本不能证明异地灾备|

**内容交换。** 管理员 `POST /api/v1/backup/export` 下载 ZIP。设置页本地快照写 data/backups。自动计划默认关，默认 03:00、保留 7 份，可设 1 至 90。手动生成快照同样可能轮转删除旧 ZIP。错过计划分钟不能假定补发。需保留旧档时优先下载并单独保管，删除另获授权。

导入或从本地快照恢复前，核对可恢复系统包并演练。ZIP 限压缩 256 MiB、单文件 64 MiB、展开 512 MiB、10000 文件、压缩比 100、深度 16。拒绝越界和链接，嵌套归档仅允许特定附件路径。反代更小的限制会先拦截。merge 默认保留包外文件，replace 会删除包外内容，均需按界面输入 RESTORE。120 秒等待结束不代表事务终止，记录 tx_id 再查询恢复状态。

内容 ZIP 上传和本地恢复直接使用可定位文件，在暂存前后分块校验摘要。遇到 E-4009 核对源文件和事务状态。HTTP 导出先生成临时文件，下载分块返回。本地快照先写同目录临时文件并刷盘，通过硬链接发布完整文件，成功后按原计划轮换。部署前检查临时目录容量、备份目录写入及同卷硬链接支持。备份目录与 ZIP 不接受符号链接。监测磁盘和内存时还要计入解压、单文件提交、浏览器下载 Blob 及加密系统包。

**系统恢复点。** 管理员在 `/api/v1/backup/system-archives` 用 POST 创建、GET 列表。对返回文件名调用 `POST /api/v1/backup/system-archives/{filename}/verify` 和 `GET /api/v1/backup/system-archives/{filename}/download`。检查 data/backups/system 下产物和下载摘要。后端使用已挂载密钥，另行保存原签名密钥。不要把设置中的内容快照当作此接口。

完整还原当前为服务层流程。按 [系统包测试](../tests/test_system_backup.py) 用 `SystemBackupService.restore_system_backup(blob, None, target_worklog_dir=..., target_data_dir=...)` 指向两个明确、空白、不重叠的隔离目录。核对文件摘要、数据库逻辑指纹、附件原名与时间、配置解密、插件版本、关键业务和重启读取。旧库按下节验证兼容。严禁将演练输出直接覆盖生产。切换、还原和密钥更改都需明确授权。

### 初始化与账户

仅重置选中资源时也先核对 GET /api/v1/system/initialize/preview，保存并验真独立恢复点。backups 会删除 data/backups 顶层 ZIP 并重置计划，保留 system 子目录。system_prefs 会清除同步状态、拉取清单和日志，下一次比较缺少历史参照。plugins_data 必须从当次预览选择插件，核对每个目标的保留项、是否另选清除，以及筛选外已选项。无声明的插件将清空全部私有文件。异常声明、未安装插件和遗留目录不得手工推断处理。plugins_config 会清除插件密钥和启停设置，重置排序、恢复内置插件，核对自动任务是否应继续运行。预览为全局基数，分别统计非空插件目录与最近使用记录、插件配置记录，不含内存和浏览器暂存。零计数也可能有暂存。运行数据只重挂所选已挂载插件。清单和后端必须配套切换，回退后关闭旧页面再刷新。旧版裸 plugins_data 可能清空全部插件数据甚至配置，新版拒绝该格式。先关闭其他客户端，核验系统包可解密。重挂失败时磁盘可能已改变，暂停写入，检查恢复点和插件状态，不要直接重复初始化。输入 INIT 和管理员密码是二次确认，操作前仍需明确授权。初始化不能找回密码。忘记密码时保留原库和凭据材料，先核实可用会话和受控恢复点，不能通过改 .env、删库或重建索引重置。

## 候选构建与现用环境切换

Python 与 rclone 基础镜像按清单摘要锁定。Compose、同步镜像和协议门禁使用同一 rclone 摘要。Python 依赖以 requirements.txt 指定兼容范围，镜像另用 [constraints.txt](../backend/constraints.txt) 约束 Linux arm64、Python 3.11 解析结果。更新基础镜像时先在目标平台核实可用性、pip check 与完整回归。系统包、其他平台和重新下载的分发包仍需单独核验，摘要锁定不保证逐字节可重建。

设置中的加密系统包与下方 ZIP 操作互不相通。验真和下载由管理员发起，客户端只比较密文摘要。完整性检查采用严格模式，检查异常项再决定恢复路径。共享链接的验证限流保存在单 Worker 内存，按来源地址和分享码分组，每 60 秒 5 次，成功清除，重启丢失。代理后的多个用户可能共用同一来源。

## v2.2.0 升级提示

从 v2.1.0 的库 v1 升级不迁库。先核验加密恢复点和严格一致性，停 backend 后快进直挂插件，再仅用已验镜像重建 backend。保留原 sync、WebDAV 和调度。核对健康、OpenAPI、配置版本、插件、检索和备份回读。刷新客户端，检查自定义插件的实体权限、标签写入与公网访问限制。分享创建拒绝纯空白，非空密码按原值校验。旧客户端请勿自动去除首尾空格。新签发外部令牌不支持尚无对应接口的 tasks:write 和 search:read。

回退需另行授权，配套使用 v2.1.0 旧镜像与该版本插件的独立检出，核对挂载、旧版对新知识版本的处理及分享口令差异。回退后避免新建空白口令分享，保留版本文件和原库，不直接覆盖数据。若兼容性不明，先在副本复核。

## v2.1.0 升级提示

从已升级到库 v1 的 v2.0.0 实例更新，无需再次迁库。核对存储、只读密钥、冻结状态和加密恢复点。预构建候选镜像，保留在用镜像摘要与宿主插件源码提交。直挂 plugins 的实例先停 backend 再快进源码，仅用验过的镜像重建 backend。确认健康接口与 OpenAPI 为 2.1.0，刷新客户端，检查插件、检索、完整性和既有调度。旧客户端未提交 PULL 时会收到 422。现有 copy 调度无需重启或改模式。

回退时使用独立检出的旧插件目录与原后端镜像配对，核对只读挂载，保持 copy 同步镜像和配置。旧后端不要求 PULL，回退后停用手动拉取入口直至重新升级。不得为代码回退重置数据库或直接覆盖工作树。

## 冻结、迁移与回滚

- 健康 503 且 recovery_required 表示恢复冻结。E-5002 需核对具体健康项。出现 E-5003、维护冲突或待完成标记时停止新写入。保留原 worklog、数据库及 WAL/SHM、data/import_tx 中的 RECOVERY_REQUIRED.lock、快照、附件和插件事务目录、data/logs/files-pending.json 与 data/file_undo。
- 先查 `GET /api/v1/system/recovery/status`。验明事务类型与编号，在副本按日志和快照证明恢复。`POST /api/v1/system/recovery/unlock` 只适用于满足条件、已恢复且可验证的对应导入失败事务。它无法替代文件、附件或插件修复。拒绝解锁时保留现场，禁止删锁、反复重提导入或重建索引。
- 正常启动检查 notification_logs 结构和 user_version。已有库先在隔离副本的后端模块目录运行 `python -m app.cli.migrate --action migrate-schema --verify-only`。0 为当前，2 为已知待迁或版本不符，1 为中止。空库、未知或未来结构应先查明。此探测不验证备份密钥。
- 在副本演练升级与回退。生产获准后暂停写入与同步，留存前后镜像、配置、挂载、版本与恢复点。用同一候选镜像、明确挂载和只读 Secret 在维护窗口执行 `python -m app.cli.migrate --action migrate-schema`。迁移器先创建、验真加密包，再事务升级。再次探测，并核对通知历史、外键、附件和完整性，再启动后端。
- 插件变更须与对应后端同步部署，尤其 agent-companion 依赖同版 MCP 实体方法。不要在已挂载插件目录直接切换分支。新扩展包不再嵌入令牌。旧 ZIP 如含令牌应单独保管并评估撤销，不能据此自动改密或删包。
- 发布前运行三项准备门禁，记录依赖与基础镜像摘要，实际构建两镜像并隔离验证。上线上限为已授权服务，重建时禁用隐式拉取和依赖启动。先确认后端健康、登录和业务回读，再恢复原先获准的调度。检查日志、数据、下一轮定时执行、意外重启和回退状态。
- 健康异常、冻结或数据不符时停止推进。经批准隔离写入者，先核对旧镜像能否读取当前库、挂载插件与配置。兼容时按原摘要回退代码，不兼容则单独批准后按同一恢复点还原整组资源。核对摘要、行数、外键、健康与业务后恢复写入。没有可靠恢复点时不盲目降级。

## WebDAV 与排障

先在本机查看 `docker compose ps`、`docker compose logs --tail 80 backend sync` 和 data/logs。日志可能含路径、错误正文或凭据，转发前只保留脱敏错误码、时间和必要请求标识。切勿分享完整 inspect 或展开配置。系统配置局部读取失败时，分别核对浏览器网络面板和后端对 `GET /api/v1/sync/overview`、`GET /api/v1/sync/conflicts` 的访问记录。若请求未送达，检查浏览器请求拦截、代理及网络。不要为此重置同步基线。核心配置失败时核对 `GET /api/v1/system/config` 与恢复状态。同步状态见 `GET /api/v1/sync/status`、sync-state.json、sync.log 与 rclone.log。手动请求只发信号，连接测试只证明 PROPFIND 能访问。

|症状|核查与处理|
|---|---|
|本地模式或时间不变|检查启用值、目标地址、调度容器和共享日志挂载。区分浏览器刷新与实际执行周期|
|SOURCE_MISSING、挂载异常、SOURCE_EMPTY、SOURCE_ANOMALOUS_SHRINK|确认只读源、标准子目录、历史基线和当前文件数，挂载丢失先恢复挂载|
|FILES_PENDING 或 LOCK_CONTENDED|本轮返回 75，仅记 sync.log，不覆盖旧状态。先核对时间，保留事务证明，检查写入和恢复进程，禁止并行重跑或删锁|
|REMOTE_PROBE_FAILED、超时|核对地址、容器网络、TLS、身份和权限。容器内 localhost 指向自身|
|REMOTE_DELETE_THRESHOLD_EXCEEDED|停止镜像，核对拟删清单、挂载和归档。不能用放宽阈值消除告警|
|REMOTE_VERIFY_FAILED|远端计数无法核实或 copy 后下降。保护当前基线，核查并发写入、目录、原文件字节和归档|
|SYNC_MODE_REQUIRED 或 SYNC_MODE_INVALID|确认实际环境。已有 copy 基线时缺省模式拒绝自动回到镜像，空值或拼写错误也会阻断|

工作区重新开始且需保留旧远端时，先只读检查同名冲突、差异和原件。获准后在本机配置持久设置 `SYNC_MODE=copy`，确认候选镜像、只读源、目标、挂载与间隔后重建 sync。copy 使用 rclone copy 和零删除预算，不传播本地删除，不自动拉取。--update 可能跳过较新的远端文件，实际替换时旧版进入 .sync/archive。核对首轮与下一轮退出码、计数、旧文件和新增字节，不能只看成功图标。

sync-baseline.json 为镜像基线，sync-copy-baseline.json 为上传基线，sync-manifest.json 用于拉取比较。不要重置基线、自动拉取或改用旧同步镜像。切换 mirror 可能传播删除，须另审清单并授权。前后端须配套升级。只读核对 `GET /api/v1/sync/remote-preview` 后，经本次明确授权才能提交 `POST /api/v1/sync/pull-merge` 和 `{"confirm_text":"PULL"}`。旧的无请求体调用返回 422。确认不会锁定远端版本，超时应先核对工作区和清单。pull-merge 会写本地并更新索引，双方变化或同名差异无基线时要检查冲突副本。恢复原始数据库不能靠远端正文或索引重建。

<a id="live-target"></a>
### 实机验证目标和停止条件

测试文件 `tests/test_system_e2e_live.py` 含登录、同步、插件安装、业务写入及永久删除。先核准目标和操作范围。保留空工作区的生产实例不能作为可写测试目标。隔离实例验证结果单列，生产验收仍按原门禁执行。

- 在隔离测试副本中显式传入 `--dwr-live-config`，指向仓库外的绝对路径。使用当前用户独占的普通文件，权限 0600，禁止软链接和多重硬链接。按行填写 `名称=值`，不得复制生产 .env 或写入备份主密钥。客户端仅连接本机回环地址，禁用环境代理。配置、端口及命令开关本身不能证明实例隔离。
- 仅核准登录和健康检查时，限定单项 `test_system_docker_health_config_and_assets_live`，提供 WORKLOG_PORT 和 WORKLOG_ADMIN_PASSWORD。该项会登录并检查配置脱敏和静态资源。已配置的测试服务可附带 WEBDAV_PASS 和 LLM_API_KEY 作原值泄露检查。禁止把凭据放入命令行或报告。
- 其他用例还需要 `--dwr-live-writes`。先确认后端、WebDAV、卷、插件数据、同步目标全部为同一组可丢弃的隔离资源，外部服务使用替身，期间无其他写入者。明确 WEBDAV_PORT、WEBDAV_PASS 和实际 WEBDAV_USER，两个端口须不同。若目标不明、缺少授权或不能隔离，停止并标为未验。
- 探针要求支持 WebDAV 排他写锁、锁令牌校验和强 ETag。对新路径请求 LOCK，只有返回 201、有效令牌和可核对的空文件才写入。已有路径返回 200 时仅解锁。持锁写入后及删除前核对字节与版本，写删请求同时携带锁条件和版本条件。异常时停止，保留无法确认归属的文件或记录，禁止删除日期目录、强制重试或向生产同步。
- 锁仅约束遵守同一锁服务的客户端，无法保护直接修改底层文件、其他独立服务实例或整批合并期间的并发变化。锁丢失、状态不明、解锁失败或隔离服务重启时，先核对残留的占位文件、探针、锁和本地记录。禁止退回无条件写删。

<a id="dav-isolation"></a>
### 隔离验证 WebDAV 协议和同步服务

在仓库根运行 `.venv/bin/python -IB scripts/quality.py webdav`。命令要求本地 Docker Unix 套接字以及缓存的 docker/sync.Dockerfile 指定摘要的 rclone 镜像，解析出镜像 ID 后按该 ID 运行，禁止拉取。容器禁用外部网络，根文件系统只读，仅使用临时内存盘，不挂载宿主目录或发布端口。合成请求经标准输入输出传送到容器内部的回环服务。后端使用质量副本中的全新 SQLite 和 Markdown 目录。

门禁核验同名文件保留、竞争写删被拒、探针清理与路径复用，以及服务层预览、合并、再次合并、文件字节、数据库完整性和全文检索。2026-12-15 在缓存 rclone v1.76.0 上实测，仅传 `If-None-Match` 或 `If-Match` 仍可能覆盖或删除文件。不可仅凭服务器返回 ETag 推断它执行了条件判断。此项不验证生产实例、真实认证、定时推送或实机部署。

<a id="build-inputs"></a>
### 构建文件核验

两个服务都从仓库根目录构建。`.dockerignore` 默认排除全部文件，再按后端和同步镜像的 COPY 需求放行源码、静态文件、插件清单、依赖和同步脚本。新增资源类型、变更插件目录结构或修改 COPY 时，同时核对两个 Dockerfile、过滤规则与门禁输入。发布只使用经审查的工程文件，不向构建器提交含运行数据的工作目录。扩展名不能证明文件内容安全。

在仓库根执行 `.venv/bin/python -IB scripts/quality.py context`。该命令在临时目录中用空文件模拟输入与应排除的路径，通过本机 BuildKit 执行禁网的 `FROM scratch` 和 `COPY . /`。导出目录必须与预期清单完全相符。遇到缺失或多余文件，先查路径、隐藏目录、插件资源和规则顺序。此项只验证过滤行为，不运行实际镜像构建、服务启动或生产迁移。Docker 不可用时记录未验证。
