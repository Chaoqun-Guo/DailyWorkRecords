# 开发与插件 SDK 手册

目标是从一个隔离工作区完成一次可验证的改动。工程流程和交付范围见[开发流程](DEVELOPMENT.md)，存储与鉴权见[架构](ARCHITECTURE.md)。以下示例使用合成数据。当前工作树中的 plugins 可能正被后端直接挂载，**先在独立源码检出中开发**。不要把示例写到现用目录或在项目根直接启动 pytest、Uvicorn 或 Compose。

## 同步状态读取

登录后用 `GET /api/v1/sync/overview` 读取界面摘要。返回信封的 data 包含 sync_enabled、status、last_sync_at、error_code、error_message、files_synced 和 files_failed。原 `GET /api/v1/sync/status` 保留完整诊断字段。客户端只在概览返回 HTTP 404 时兼容旧端点。未认证、网络错误或超时不得解释为本地模式或触发同步。插件仍按 SDK 授权边界访问数据。

## 建立开发副本

在纯源码检出中准备 Python 3.11、系统 Git、Make、Node 和 Chrome/Chromium。容器检查另需本机 Docker 和 Compose。依赖按 [requirements.txt](../backend/requirements.txt) 安装。仅在没有虚拟环境的新检出中执行前两行。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
make doctor
make trace
make dev
```

dev 在临时副本监听 127.0.0.1 随机端口。按控制台显示的临时路径在本机查看一次性配置，勿输出凭证。改源后重启副本，临时数据随进程结束清理。前端无需 npm 打包。测试用例从根 tests 目录收集，范围见[质量标准](QUALITY.md)。

### 核心功能的最小改动路径

1. 对照 `frontend/js/app.js` 的页面和 `router.js` 的 Hash 参数，先记录实际交互、异常提示及刷新结果。新资源还需检查 Service Worker、镜像复制规则和导航。
2. 沿 `pages/notes.js → api.js → routers/records.py → schemas/record.py → services/record_service.py → repositories/record_repo.py` 核对同一字段。前端 `api.post("/records", {title: "样例", content: "正文"})` 返回已解包数据。上传传 FormData，下载按 blob 处理。异步操作要防重复点击，超时后按 ID 查证。
3. 使用 Pydantic 校验、FastAPI 依赖授权与 `ok_response`。按领域抛 AppError，保留请求标识，不回传内部路径和凭据。受限 Token 接口独立核对作用域。优先调用服务层，避免另写 SQL 更新单边索引。
4. 影响正文时同时核对 Frontmatter、版本、关联、附件、双链及搜索。使用现有 mutation、FileBatch 和连接上下文。变更 Schema 时同步维护新建与旧库迁移、回读和失败恢复。不要在普通启动中自动修改旧库。
5. 用真实页面、授权 API 和存储回读完成一轮，再测无权限、重复操作与注入失败。任务关闭前按[文档联动](DEVELOPMENT.md#doc-sync)修订手册。

### 批量记录及维护错误

管理员调用 `POST /api/v1/records/batch`，例如 `{"ids":["记录ID一","记录ID二"],"action":"organize","payload":{"project_id":null,"tags":["复核"]}}`。null 保留原项目，标签去重追加。一次请求内共同提交，成功回读 affected 和记录详情。重复 ID 返回 422，目标失效先刷新。不要用另一次 add_tags 拼接同一整理操作。

生成 ZIP 若因留存保护返回 409，先检查现有文件。初始化中断冻结后写请求返回 503，插件停止写入和重试，按运维手册核对恢复状态。

### 演练与运行状态

以下接口均要求管理员登录。批量追加标签时对 `POST /api/v1/records/batch` 传 `{"ids":["记录ID"],"action":"add_tags","payload":{"tags":["复核"]}}`。检查 affected，再回读原记录和检索结果。此操作不改变整理状态。

- `POST /api/v1/backup/system-archives/{filename}/rehearse` 从列表选择服务器上的加密包。禁止传密钥、目标路径。成功核对 verified、isolated、sha256 及 restored_counts.db 等于 1。不存在返回 404，包无法验真返回 400，演练冲突、空间不足或一致性失败返回 409，异常中止可能返回 503。
- `GET /api/v1/system/recovery/status` 的 gate.writers 给出 source 和 elapsed_ms。active_writers 不含其他进程。只有 lock_info.operation 为 system.initialize 且 check_available 为真时，才由管理员点击触发 `GET /api/v1/system/recovery/initialization-check`。禁止轮询或预取。仅使用锁内的文件名和摘要，响应不缓存，原锁保留。
- `GET /api/v1/plugins/scheduler/jobs` 增加 running。手动 `POST /api/v1/plugins/scheduler/jobs/{plugin_id}/run` 同一插件执行中返回 409，停用返回 403。成功响应仍需检查 data.status 是否为 ok，error 表示回调异常，错误信息仅含异常类型。自动调度遇重叠本轮不执行。

### 每日内容 ZIP 计划

认证后使用 `GET /api/v1/backup/schedule` 查询。更新时用 PUT 发送完整配置，例如 `{"auto_backup_enabled":true,"auto_backup_time":"03:30","auto_backup_keep":7}`。保存成功只说明计划已生效。服务时区当天已到计划点且未成功时，调度器会在可用时补一次，并按原上限轮换手动与自动 ZIP。通过 last_auto_backup_date 和 `GET /api/v1/backup/archives` 回查。非法时间和超出 1 至 90 的份数返回 422。插件不要另行定时调用手动快照接口补跑。

### 项目里程碑按来源任务对齐

登录后请求 `GET /api/v1/projects/{pid}/milestones`，读取 data.items 和 total。项目详情的 milestones 也返回当前 task_status 和建议目标 align_to。任务 done 映射 completed，todo、doing 映射 pending。已一致、已取消或来源不可用时 align_to 为 null，保留里程碑独立编辑能力。

仅在用户点击对齐时调用 `POST /api/v1/projects/{pid}/milestones/{mid}/align-task`，发送上次读取的两个状态，例如 `{"task_status":"done","milestone_status":"pending"}`。服务端计算目标，成功后重新 GET。状态过期、无有效目标或重复提交返回 409，项目或里程碑不存在返回 404。失败或超时先回读，禁止自动重试写入。普通 PUT 仍是独立编辑。插件的项目服务保持原有详情字段，不能通过该服务调用任务对齐。

### 历史任务查询

登录后请求 `GET /api/v1/tasks/history?page=1&page_size=50` 或 `GET /api/v1/tasks?scope=history`。插件可使用已授权的任务服务 list_history 或 list_tasks(scope="history")。默认按最近完成排序，可显式指定 sort=priority 等排序。due_after 和 due_before 是含边界的截止日范围，指定范围会排除无截止日任务。历史与 active 允许重叠，合并统计时按 ID 去重。重新打开后再查询，历史不再包含该任务。

### 收件箱转化

使用登录会话调用 `POST /api/v1/records/{id}/convert`，例如 `{"target":"task","title":"核对报表"}`。target 仅接受 task、problem、knowledge。省略 title 时取原题或正文首行前 80 字，显式标题去除首尾空白后须为 1 到 300 字。仅采集凭据不具备转化权限。201 返回 data.record 与 data.target，后者按目标类型回读详情。原记录详情以 conversion.type、conversion.id 定位，目标详情以 source_record_id 回查。注意 conversion_available 和 source_record_available 为 false 时不要生成跳转。

记录不存在返回 404，非收件箱、重复转化或写锁冲突返回 409，非法参数或无效项目返回 422。超时先 GET 原记录核对。提交后按目标派发 task.created、problem.created 或 knowledge.created，再派发 record.updated。两次通知不构成跨插件事务，订阅者按实体 ID 去重，不能从通知缺失推断创建失败。

### 外部接入与参数示例

以下是隔离客户端的协议样例。省略真实授权头。普通用户入口见[使用手册](USER_GUIDE.md)。读回时同时检查返回实体的 id、status、source 和项目归属，禁止把开发令牌写进示例或版本库。

|目的|调用与数据|核对方式|
|---|---|---|
|采集到 Inbox|POST /api/v1/ingest/inbox，JSON 为 `{"content":"周会待补充","tags":["会议"]}`|仅给 ingest:write，期望 HTTP 201、status 为 inbox。加标题后应为 active，source 仍为 inbox。撤销后重试应失败|
|剪藏|POST /api/v1/ingest/clip，使用 clipper:write，传 title 与 selection_text 或 content_markdown|验证目标实体、出处与 clip.saved 事件。只读身份不得写入|
|检索|GET /api/v1/search?q=周会&mode=hybrid&page=1&page_size=20|对照 fts、semantic、hybrid，分页大小 1 至 100，核对 items、total 与 mode|
|状态修改|PATCH /api/v1/tasks/{task_id}/status，JSON 为 `{"status":"done"}`|读取同 ID 核对状态和完成时间，再查今日列表及日报素材|
|工具发现|POST /api/v1/mcp，JSON 为 `{"jsonrpc":"2.0","id":1,"method":"tools/list"}`|按 JSON-RPC 解析 result 或 error。mcp:read 不允许写入。工具列出不证明调用成功|

工具客户端按 initialize、notifications/initialized、tools/list、tools/call 组织对话。写操作检查工具名与 mcp:write，不能把工具结果直接当命令执行。任务状态工具的已知契约差异见[任务表](PROJECT_STATE.md)。页面登录使用的管理员身份不应下发给自动化工具。

## 创建插件

可从应用中心打开「插件脚手架生成器」，预览清单、入口、文件树和测试后下载。命令行使用 [new_plugin.py](../scripts/new_plugin.py)。以下命令只写新临时目录。

```sh
out="$(mktemp -d)" || exit 1
.venv/bin/python -IB scripts/new_plugin.py --id sample-check --name 核验示例 --preset full --plugins-dir "$out"
```

full 提供前后端骨架。dashboard-widget 包含后端和挂件。scheduler-worker 包含调度及页面。frontend-only 省去后端与测试。以 [generator.py](../plugins/plugin-scaffold/backend/generator.py) 的 PRESETS 为准。传入 `--perm` 时替换预设权限列表，需要多项则重复该参数。默认输出位于仓库 plugins，不要省略隔离目标，也不要用覆盖开关重做已有项目。脚手架测试须在根 tests 中接入并补成行为断言。

### 可运行的最小包

以下三段组成另一个独立样例。ZIP 根下仅有 `sample-check/` 目录。其内依次保存 `plugin.json`、`backend/entry.py`、`frontend/index.js`。不需要模型、外联或业务写权限。

```json
{
  "id": "sample-check",
  "name": "核验示例",
  "version": "0.1.0",
  "description": "显示当前插件 ID",
  "default_enabled": true,
  "permissions": [],
  "backend": {"entry": "backend/entry.py:register"},
  "frontend": {"entry": "frontend/index.js"}
}
```

```python
from app.plugins.sdk import PluginContext
from app.schemas.common import ok_response


def register(ctx: PluginContext):
    router = ctx.create_router()

    @router.get("/identity")
    def identity():
        return ok_response({"plugin_id": ctx.plugin_id})

    ctx.include_router(router)
```

```js
export async function register(uiCtx) {
  uiCtx.registerRoute("sample-check", {
    label: "核验示例",
    async render(container) {
      const output = document.createElement("p");
      container.replaceChildren(output);
      output.textContent = "正在读取";
      try {
        const value = await uiCtx.api.get("identity");
        output.textContent = value.plugin_id;
      } catch {
        output.textContent = "读取失败，请检查登录和启用状态";
      }
    }
  });
}
```

用隔离管理员打开 `#/sample-check`，应看到 sample-check。核对 `GET /api/v1/plugins/sample-check/identity`。未登录拒绝访问，停用后已登录请求应返回 403 E-4004，重新启用再回读。若页面空白，依次查清单、静态资源、控制台导入错误、注册路径、API 请求和权限。

## 清单与生命周期

- 目录名须等于 id，符合 `^[a-z0-9][a-z0-9-]{0,47}$`。避免核心路由、保留 ID 和同名入口。version、min_app_version 不能替代实际兼容验证。缺省启用，建议显式声明。frontend.style 可指定插件内样式，限制 CSS 作用范围。
- [PluginManager](../backend/app/plugins/manager.py) 先扫描内置，再扫描 data/custom_plugins。即使插件停用也可能导入或注册后端。模块顶层和 register 不应发请求、执行迁移或写入用户内容。通过 ctx.create_router 和 include_router 保留管理员鉴权与启用检查。
- 配置清单 `settings_schema` 示例为 `[{"key":"limit","label":"上限","type":"number","default":5,"min":1,"max":20},{"key":"credential","type":"secret","label":"服务凭据"}]`。后端再次校验输入。ctx.config.get 可返回明文，get_all 默认脱敏。设置页 PUT /plugins/{id}/settings 使用 {"config": {...}} 包装配置。页面留空会省略密钥并保留原值，直接调用接口显式传空字符串则会清除。勿将凭据放到前端代码、返回体或调度日志。
- 文件放 ctx.data_dir，按插件 ID 分区。防越界、限制文件大小，使用临时写与原子替换。升级要考虑私有数据格式和降级兼容。插件的私有文件不随普通工作区 ZIP 迁移。

### 声明式事件订阅

可信插件可在 plugin.json 的 backend 中声明主题和回调。下例在入口文件中接收事件，沿用现有 SDK 权限。

```json
{"id":"event-probe","version":"1.0.0","backend":{"entry":"entry.py:register","subscriptions":{"record.created":"receive"}}}
```

```python
def register(ctx):
    pass  # 入口仍可注册路由或调度

def receive(ctx, topic, payload):
    return {"has_id": bool(payload.get("id"))}
```

名称须指向入口模块内定义的公开同步函数，接受 ctx、topic、payload 三个位置参数。主题用 1 至 120 位英文字母、数字、点、冒号、下划线或连字符，以字母或数字开头。通配符只允许旧式显式注册。同一插件禁止为声明主题再手动注册相同主题或星号。装配冲突、函数缺失或签名错误会导致装载失败，覆盖安装由原安装事务回退。旧插件仍用 ctx.subscribe_event 注册双参数回调。

管理员查询 `GET /api/v1/plugins` 的 mounted、enabled、event_topics。停用保留绑定但停止新派发。卸载移除订阅，重新安装会绑定新版本回调。事件递归上限按调用上下文计算。事件载荷仅传业务所需字段，避免在返回值和日志中留下隐私。

## 后端能力与约束

[公共入口](../backend/app/plugins/sdk.py) 导出 PluginContext、emit_app_event、parse_json_object。实际权限由 manager.py 检查。不得导入私有管理器、绕过代理或直接拼接宿主文件。脚手架允许的权限集与运行时检查有差异。

|调用|最低条件及注意事项|
|---|---|
|ctx.iter_markdown(domain, ids=None)|仅 records 或 knowledge，须对应域 :read 或 :write。返回未软删实体的 id、title、type、updated_at 和 content，记录另有 record_date。|
|ctx.records、tasks、projects、problems、knowledge、reports、attachments|对应域的 :read 只放行 _READ_ONLY_ALLOWED_METHODS 内方法，如 ctx.tasks.list_today。:write 可获得对应服务，未授权返回 403 E-1003|
|ctx.search.search、ctx.rag.ask|搜索可用 search:read 或受支持实体的读取权限。RAG 同时需 llm:invoke 和记录或知识的读写权限之一|
|ctx.llm.chat、ctx.llm.assist|需 llm:invoke。只发送必要上下文，响应按不可信内容处理|
|ctx.http.get、ctx.http.post、ctx.notify.send|外联用 network:outbound。通知另需 notifications:send。流式访问使用 ctx.http.client(timeout=...)，默认不跟随跳转，不继承代理环境。每次实际请求拒绝非公网解析及嵌入身份的 URL。检查地址、限时、响应大小和重试幂等|
|ctx.tags、ctx.db|标签可见性由知识、记录或标签域授权。合并仅限 knowledge:write 或 tags:write。读代理按实体表限制访问，项目和双链分别声明 projects:read、wikilinks:read。多实体共用的 record_versions 不对数据库代理开放。直接事务要求 db:write。db:read 和 db:write 也不能访问配置、令牌、分享及其他未列入白名单的表。没有行级隔离，业务写入优先走服务|
|ctx.project_knowledge(pid) / ctx.project_knowledge()|同时需要 projects 与 knowledge 的读权限（对应写权限也可）。传入项目 ID 返回属主与引用去重后的活动文档摘要，不含正文。省略参数返回项目 ID 到篇数的映射，缺项为 0。无原始双链表权限。|
|ctx.register_scheduler(300, tick, name="汇总")|需 scheduler:register。无参同步函数，最短 30 秒，同一插件只保留最后一项，最近 50 条日志在内存。手动运行也要防重复|
|ctx.subscribe_event("record.created", handler)、ctx.emit_event(topic, payload)|handler 接收 topic 和 payload。支持星号订阅，同步派发，最多三层递归，停用跳过，最近 60 条事件。按来源与实体 ID 去重，不能依赖事件持久重放|

检索未指定类型时使用可读实体域，显式跨域请求返回 403。插件 search:read 是跨实体搜索权限。与插件清单不同，外部 API Token 不签发尚无专用接口的 tasks:write、search:read。知识版本通过 GET /api/v1/knowledge/articles/{id}/versions 列出，指定 number 查询单份。POST /api/v1/backup/system-archives/{filename}/verify 成功时 sha256 为密文摘要。GET /api/v1/system/integrity-check?strict=true 包含 error_categories。422 响应的 fields 仅含校验位置。

任务与问题的 HTTP 更新只有从其他状态转到 done 或 resolved 时才发 task.completed 或 problem.resolved，再次保存派发普通 updated 事件。调用服务本身不会自动触发路由事件。不要把多次事件当成多次用户授权。

RSS 和今日热点的 `POST /fetch` 分别返回 discarded_feeds、discarded_sources，表示来源变更或请求被更新后忽略的数量，不计入成功或失败。例，第一次单源拉取未结束时再次拉取同一源，第一次返回成功 0、失败 0、忽略 1。前端应重新读取列表。RSS 的 feeds/batch 只接受 delete，items/batch 支持 delete 和 save_knowledge，未知操作返回 400。

初始化通过 `GET /api/v1/system/initialize/preview` 读取 resources 中 plugins_data 的 plugins。核心扫描内置和上传插件，自动生成复选项，无需注册清理回调或修改页面。清单可添加如下字段。

```json
{
  "reset_policy": {
    "label": "RSS 订阅源",
    "keep": {
      "feeds.json": {
        "last_fetched_at": null,
        "last_error": "",
        "item_count": 0
      }
    }
  }
}
```

keep 只接受 ctx.data_dir 顶层 JSON 文件名（ASCII 字母、数字、下划线、短横线加 .json）。值为 null 时原样保留文件。值为对象时文件必须是对象数组，只重置行内已存在的指定统计字段，其他字段原样保留。未声明的私有文件默认清除。声明无效时不可选，清理不执行插件自定义脚本。设置与密钥仍用 settings_schema 和 ctx.config。自动化规则保留 fired.json，避免清历史后重复触发。

管理员向 `POST /api/v1/system/initialize` 提交 confirm_text 为 INIT、admin_password 和 resources。以下为 resources 构造示例，rss 取自本次预览。

```js
const resources = [{ id: "plugins_data", targets: [
  { id: rss.id, revision: rss.revision, clear_definitions: false }
] }];
```

仅在该插件声明保留项且用户明确勾选时传 true。另追加字符串 plugins_config 会重置全部插件配置、启停、排序与内置卸载标记。旧版裸字符串 plugins_data 或空列表返回 422，重复插件、过期 revision 或异常保留文件返回 409，重新预览后再确认。禁止降级为全量请求。成功按 initialized、plugin_data_ids 与 removed_counts 回读，计数并非文件数。

运行数据只重挂所选已挂载插件，配置重建全局插件上下文，注册函数应可重复运行并保留已有私有文件。默认模板须与历史分开。调度按重挂后的间隔重新计时，单独重置配置会保留历史统计。重挂失败应核对恢复点，禁止把旧日志写回。业务实体、附件、通知等单独管理。

网页剪藏成功入库后与外部剪藏一样派发 clip.saved。订阅失败可留部分结果，手动广播返回 503 时先核对事件日志和目标数据，不自动重放。IM 的 simulate 是真实调用。两者的手动执行按钮均先确认。

agent-companion 的调试台只开放现有清单许可的任务、记录、知识和项目工具。写入需传布尔值 confirm_write=true，仍受 SDK 域权限约束。工具函数复用 execute_entity_tool 的参数转换，插件只通过 ctx 取服务。该入口不支持问题域或模型调用。扩展生成接口忽略旧 api_token 字段，ZIP 内不保存令牌。

### 批量读取正文

内置插件和脚手架使用 `from app.plugins.sdk import PluginContext`。例如清单声明 records:read 后，在请求处理函数中按 ID 读取。

```python
for row in ctx.iter_markdown("records", selected_ids):
    excerpt = row["content"][:160]
```

省略 ids 表示全部有效实体，空列表返回空。ID 去重后每 400 个查询，批内按更新时间倒序，按 ID 对应结果，不依赖输入顺序。迭代期间占用只读连接，及时消费，勿跨请求保留。不得传路径。权限不足、域外路径、链接重定向或正文 ID 不符会拒绝访问。文件缺失或无法解析时记警告并返回空正文，不能据此判定原文为空或安全。扫描工具保持只读，修改仍须使用对应域写服务。

## 前端扩展

- register 可返回清理函数，释放监听器、定时器和待处理请求。render 的首个参数是本次路由独立的页面容器，异步回写前检查 isConnected。第二参数含 route、param 和 query，query 为 URLSearchParams。同名路由可能覆盖旧处理器。见 [plugin-loader.js](../frontend/js/plugin-loader.js)。
- uiCtx.api 支持 get、post、put、patch、del、upload、download。下载可用 `await uiCtx.api.download("export")` 获取 blob 和 contentDisposition，默认 GET。相对路径自动加插件前缀，开头带斜线则从核心 API 根解析。不要重复写 /api/v1。用 textContent、escapeHtml 或 renderSafeMarkdown 处理非可信文本。
- registerDashboardWidget 接收 id、title、defaultHidden 和 render(el)。保持 id 稳定以保留布局。registerEntityAction 接收实体类名和含 id、label、onClick 的对象，按 record、task、project、problem、knowledge、report 核对注入位置。异步挂件与动作自行捕获异常并恢复按钮，卸载后不能回写旧页面。
- 参考 focus-timer 挂件、project-retro-aggregator 项目动作和 pdf-toolkit 上传、等待取消及历史查询。必要时调用 refreshLookups 更新跨页选项。

## 安装、升级、卸载和回退

仅在隔离实例测试可信代码。`POST /api/v1/plugins/install-zip` 使用 multipart 的 file 和 overwrite。单顶层目录，压缩包最多 5 MiB，单文件 10 MiB，展开 32 MiB，300 文件，压缩比 50，深度 12，解包时限 15 秒。拒绝路径穿越、符号链接、嵌套归档及覆盖内置插件。参见 [安装事务](../backend/app/plugins/install_tx.py) 与 [归档保护](../backend/app/utils/safe_archive.py)。

1. 核对源码、依赖、路由冲突、权限、外发内容和旧数据兼容，保存旧版包、设置及私有数据恢复点。安装后核对 active 清单、静态资源、权限拒绝、重启和数据回读。
2. 更新同名自定义插件需明确 overwrite。失败时检查旧目录、路由、作业和配置是否恢复。遇 recovery_failed 保留现场，禁止再次覆盖。不能用停用代替卸载。
3. `DELETE /api/v1/plugins/{plugin_id}` 会清理配置和启用状态，默认保留私有数据，purge_data=true 会删除。内置仅标记卸载，可 POST 对应 /restore，自定义卸载移除代码，恢复需原包。恢复代码不会自动找回已删设置或数据。
4. 在独立副本运行下列测试，再补插件自己的正反用例、浏览器和跨模块回归。涉及实际部署的步骤另按[运维手册](OPERATIONS.md)核准。

```sh
.venv/bin/python -IB scripts/quality.py test tests/test_plugin_scaffold.py tests/test_plugin_sdk_integration.py tests/test_plugin_zip_tx.py
make frontend
```

## 声明兼容要求与读取诊断

可信插件可在 plugin.json 顶层添加以下字段。最低版本按一至三段非负十进制数字比较，每段最多九位，缺位补零。示例要求主程序至少 2.2、依赖插件至少 1.0。预发布后缀会提示格式异常。

```json
{"min_app_version":"2.2.0","requires_plugins":{"automation-rules":"1.0"}}
```

管理员插件列表的 health 包含 host、compatible、state、issues、job、last_run、event_ok。按 ID 递归检查缺失、未挂载、停用、版本下限和循环，每项最多声明 64 个依赖，路径到 32 层会告警。启动及初始化重装按已安装 requires_plugins 的拓扑顺序优先挂载依赖，不改用户指定的导航顺序。每个插件仍单独装卸。循环及其受阻项在可排序部分后按发现顺序尝试，缺失或版本不匹配保留兼容告警。列表 depends_on、required_by 是直接依赖和直接使用者。管理页提示停用、卸载影响或不兼容启用风险。不会下载、自动启停或级联卸载。热安装不自动重挂其他插件。插件仍须处理依赖不可用。最近一次作业错误或最近 60 条事件内该插件最后一次处理失败会提示核查。回调正常返回不代表外部业务已成功。

## 管理员查询示例

- GET `/api/v1/search/trace?kind=task&key=abc&page=1` 使用实际 ID，返回 items、more 和 marker。类型为 record、task、problem、knowledge、report。不存在或回收站返回 404。标记写入索引正文，问题使用结构化章节。追溯仅在请求时扫描，避免逐行预取。
- GET `/api/v1/backup/system-archives` 增加 drills 和 warnings。POST `/api/v1/backup/system-archives/{filename}/rehearse` 仍使用服务端密钥，历史记录失败时应核对后再试。上述管理接口需登录，插件无需也不应代存管理员凭据。

### 工作台管理接口

以下使用管理员登录态，路径相对 /api/v1。插件应使用已授权服务接口，不代存管理凭据。

|入口|契约|
|---|---|
|GET /backup/inspection|enabled、time、alerts。尚未巡检时 time 为空。|
|PUT /backup/inspection|请求体 `{"enabled":true}`，仅接受布尔值。关闭传 false。|
|POST /backup/inspection|手动获取独占维护窗口执行巡检。检查 alerts 判断结果，忙碌时重试，冻结时禁止。|
|GET /dashboard/today|inspection 为最近巡检状态。today_tasks 的 focus 为 overdue、due、doing、done。|
|GET /reports/{id}/sources?page=1|known 区分未知和空输入，items 每页最多 30 项。available 为假时不提供跳转。版本冲突 409，需核对原文件。|
|GET /system/performance|calls、slow、threshold_ms、samples、连接计数、peak_mib、cpu_seconds。慢调用包含操作、动词、毫秒和 Unix 秒级时间。|

## 项目联动与提交事件

在路由 render(container, { query }) 中用 query.get("project_id") 读取项目建议值。只从有效项目中预选，用户确认操作后再写入。切换项目要废弃旧请求、禁用未就绪的保存操作。插件清单请求串行刷新，失败保留原入口。单个模块加载失败会提示，其他模块继续注册。退出清空注册并作废进行中的刷新。

带 project_id 的插件路由会先刷新项目选项并核对来源，失效或读取失败时停止挂载。项目全景复盘使用自己的实时列表，项目失效时禁用保存并允许重新选择。插件从 query.get("project_id") 读取来源，避免用第一个项目替代。已有进行中的计时保持原归属。

记录创建、更新、收件箱整理、批量整理、任务与问题更新如返回 HTTP 409 且 code 为 E-CROSS-PROJECT，必须先告知用户分项目统计的后果并征得确认，再以同一请求体附加顶层布尔字段 `confirm_cross_project: true` 重试。SDK 例如 `RecordUpdate(task_id=task_id, confirm_cross_project=True)`。此字段仅作用于本次请求。后台自动化遇到冲突应停下提示，不能默认确认。其他 409 仍按各自契约处理。

通过 ctx.records、ctx.knowledge、ctx.tasks、ctx.problems 的直接创建或更新方法写入后，SDK 自动发出单数域名的 created、updated 事件。任务首次切到 done 使用 task.completed，问题切到 resolved 使用 problem.resolved。不要手动重复发送。写入异常不发，事件回调内的服务写入、自动化规则和工作流流水线不自动再广播。事件属当前进程的尽力通知，不能作为持久化队列。流水线新条目承接有效来源 project_id。

GET /projects/{id}/progress 返回项目当前计划摘要、tasks、problems、ready、waiting、alerts 和 events。事件仅从当前进程最近 60 条中筛选。来源需要匹配 project_id、实体 id 和受支持的主题，目标只解析 workflow-pipelines 的有效产物。失败订阅只显示插件标识。不能据此判断操作幂等或补发事件。不要依赖内部事件字段。

启用复盘后，GET /plugins/project-retro-aggregator/projects/{project_id}/outputs 返回 items 和 total。每项仅含 kind、id、当前 title 和保存 time。原项目及当前归属必须一致，回收的实体不返回，项目不存在返回 404。查询失败时仍可使用独立的报告与附件入口。

复盘插件专用 POST /plugins/project-retro-aggregator/save 接受可选 request_id（UUID）。同一请求重试复用原值，修改正文或目标必须更换。冲突返回 409。临时网络失败先查历史，回执限最近 100 条且可被移除。该插件专用提交接口不开放任意文件路径或额外数据库权限。

### 跟进清单及并发更新

以下为鉴权后 /api/v1 下的相对路径。GET /projects?include_follow_up=true 在每项增加 follow_up，含 tasks、milestones、issues 三类待结数，以及 overdue、upcoming 两项时间统计。时间统计是子集，不参与待结合计。默认查询保持原结构。

PUT /projects/{id} 编辑主页时同时传 content 和上次回读的 expected_content。资料编辑对应 expected_name、expected_description、expected_plan。DELETE /projects/{id}/knowledge-links/{article_id}?expected_role=reference 只解除独立引用，owner 只解除主归属。旧客户端省略预期字段仍可调用，但没有相应冲突检测。遇 409 保留草稿并重新读取，禁止直接移除预期字段重试。工作记录创建和更新传入不存在的日历日期返回 422。

GET /shares 的 suspended 表示目标暂不可用且链接尚未吊销或过期。此时 is_active 为 false。项目复盘深链的 project_id 失效时等待重选，不自动替换。

### 项目工作分解与关键路径

PUT /projects/{id} 修改 plan.parents（子任务 ID 到上级 ID）或 plan.durations（任务 ID 到整数自然日）须传上次读取的 expected_plan。旧客户端省略这两个字段保留原值，传空对象清空。冲突 409，越界、跨项目或成环 422。GET /projects/{id}/progress 的 schedule 返回 tree、critical、incomplete、days、start、end 和 variance。正偏差表示晚于目标。

### 工作记录关联推荐

GET /records/{id}/suggestions 返回 revision 和 items。POST 同路径提交 kind、id、title、revision，返回更新后的记录。目标或记录变化、重复采纳、正文代码块未闭合导致双链无法解析时拒绝写入并返回 409。

### 流水线执行历史与失败重试

同一事件命中多条规则时，每条动作成功后先保存执行历史及该规则计数，再开始下一条。订阅器整体失败时查单条状态，已成功和结果不确定的动作不得整批重放。执行历史和规则文件分开写入，断电或磁盘失败时先按目标及历史核对。

报告写入 `PUT /reports/{id}` 及日报编辑在 JSON 中传 `{"expected_version":2,"content":"正文"}`，下一次用成功响应的 `version`。旧客户端未传版本只兼容首次编辑 v1 或新建日报。生成请求可带同名字段，项目生成与版本回滚通过查询参数传递。重新生成需确认时沿用确认响应的版号。409 表示重新获取并人工合并，不可用新版号盲重试。

GET /plugins/workflow-pipelines/executions 返回持久历史。插件数据 executions.json 按 max_executions_history 保留最近 10 至 200 条（默认 50），无事件正文。POST /plugins/workflow-pipelines/executions/{id}/retry 仅对可重建的记录、任务、知识事件执行一项非通知动作。不重发事件。旧项、重复或变化返回 409，来源已删除可返回 404。初始化运行数据清理历史，定义保留沿用原策略。

### 项目驾驶舱

GET /projects?include_follow_up=true 各项新增 dashboard。health 取 overdue、attention、normal 或 clear，history 逐日返回 day、done、reopened，limited 表示项目变化达 500 条窗口上限。默认项目查询无此字段。

### 跨项目报告与阶段对比

POST /reports/portfolio/generate 传 start_date、end_date、project_ids 和 template（brief 或 detail）。日期均含首尾，项目不可重复。404 表示项目无效，422 表示范围不合法。重写人工稿沿用 force_new_version 确认。报告详情 portfolio 返回原模板及项目 ID，来源缺失需重选。

### 全局数据治理预览

认证 GET /system/governance-preview 提供 read_only、consistent 和 groups。组含 severity、label、count、action 和最多 50 条 samples。仅返回定位标识和建议，不回传正文。不得将提示用作自动处置依据。


### 计划评审与事件诊断

认证 GET /projects/{id}/progress 的 review.revision 供 POST /projects/{id}/planning 使用。每次操作传 revision、action。保存基线用 baseline 和 confirmation 为 BASELINE。试算用 simulate 及 estimates（活动任务 ID 到 1～3650 整数或 null），返回 schedule 和 confirmation。应用用 apply 原样回传两项输入和试算确认值。先核对 review.stale，再由用户明确确认才能用 repair 和 confirmation 为 REPAIR。写入成功后重新 GET。409 表示版本冲突或预览失效，422 表示输入不合法。确认值不代替认证。

progress.links 的 left、right 是实体端点，forward 和 reverse 列出各方向的依据。workload 按日升序返回 14 个点，含 records、completed、resolved、reopened。治理预览 plans 只提供待核对的项目 id、name 和失效项 count，null 表示原件需人工核查。

GET /plugins/workflow-pipelines/events 每项返回 topic、source、emitted_at、subscriber_count、failed 插件 ID 列表及 outcomes 的 plugin_id 和 ok。原来的 payload_keys、订阅返回值与错误原文不再回传。请改用状态及插件 ID 排查，不能根据事件状态自动广播。

### 负载、记录建议和恢复核对接口

- `GET /projects/{id}/progress` 中 `schedule.starts` 和 `deadlines` 按任务 ID 给出预计起止日期。`load` 为 `{start,end,count}` 数组，区间内并行任务相同，空闲区间省略。
- 记录详情的 `suggested_type` 和 `GET /records/{id}/suggestions` 的 `classification` 可为空。非空时仅向原建议路径 POST 服务端返回的 `kind`、`id`、`title` 和本次 `revision`，例如 `kind=classification`、`id=meeting`。409 时重新读建议，不重放写入。`review` 返回记录标识、日期、标题与原因，不含其他记录正文。
- 管理员清单的 `affected_plugins` 包含间接使用者并排除自身。已知装载失败的提供方会阻止后续依赖方在本轮启动或重装注册。缺失声明目标、版本告警及循环沿用兼容策略。订阅器收到独立数据副本，抛出异常或 SystemExit 计为失败，不回滚已完成的业务动作。插件仍是进程内可信代码。
- `GET /backup/inspection` 可能附带 `archive`，其中 `drill` 取 matched、pending、failed、changed 或 unknown。只有 matched 表示巡检时该密文与有效演练匹配。`POST /backup/system-archives/{filename}/rehearse?expected_sha256=…` 可传验真返回的 64 位小写十六进制摘要，格式错误返回 422，摘要不符返回 409。旧调用仍可省略，网页始终传入。
