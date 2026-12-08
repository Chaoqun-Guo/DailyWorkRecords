# 生态扩展阶段 3 设计规格：外部系统与 AI Agent 开放生态

**版本:** V2.3-Phase3  
**日期:** 2026-12-07  
**范围:** 打通外部效率工具与 AI Agent 双向互联通道，包含：多 Scope `wl_` Token 鉴权升级、核心 `/api/v1/mcp` JSON-RPC 2.0 端点、`/api/v1/ingest/clip` 扩展剪藏接口、`/api/v1/ingest/bot-webhook` 双向机器人回调，以及 3 个伴侣插件（`agent-companion`、`im-bot-gateway`、`issue-tracker-sync`）。  
**架构约束:**
- 零核心表结构迁移：复用既有 `api_tokens.scope` TEXT 列存储逗号分隔 Scope 列表，既有 `"ingest:write"` Token 完全向后兼容。
- 最小权限原则：`require_scoped_auth(*accepted_scopes)` 校验管理员 JWT 或带对应 Scope 的活跃 `wl_` Token（缺 Scope 返回 `403 E-1003`）。
- 外部出站请求（GitHub/Gitea/GitLab Issues）必须经 SSRF URL 校验与密钥加密存储。

---

## 1. 核心网关层升级

### 1.1 多 Scope Token (`auth.py`, `schemas/ingest.py`, `routers/tokens.py`, `settings.js`)
- 支持 Scope 清单：`ingest:write`, `mcp:read`, `mcp:write`, `clipper:write`, `bot:chat`, `tasks:write`, `search:read`。
- `TokenCreateRequest` 兼容旧字段 `{name, expires_days}`（默认 `scopes=["ingest:write"]`），并新增 `scopes: list[str] = Field(default_factory=lambda: ["ingest:write"])`；返回结构保留 `scope` 字符串同时附加 `scopes: list[str]`。
- `require_scoped_auth(*required_scopes)`：管理员 JWT 直接放行；`wl_` Token 校验哈希、未吊销、未过期并检查 `token_scopes & set(required_scopes)`（任一命中或 `"*"` 即放行，否则抛 `403 E-1003`）。

### 1.2 核心 MCP Server 端点 (`backend/app/routers/mcp.py`, `/api/v1/mcp`)
- 遵循 JSON-RPC 2.0 & MCP 协议规范：
  - `initialize` → 返回 `protocolVersion`, `capabilities: {tools, resources}`, `serverInfo`
  - `ping` → 返回 `{}`
  - `tools/list` → 返回工具定义列表与 JSON Schema（需要 `mcp:read` 或 `mcp:write`）
  - `tools/call` → 执行指定工具：
    - 只读工具（仅需 `mcp:read` 或 `mcp:write`）：`search_vault`, `ask_rag`, `list_records`, `list_tasks`, `list_projects`, `get_entity`
    - 写入工具（强校验 `mcp:write`）：`create_record`, `create_task`, `update_task_status`, `create_problem`, `create_knowledge`
  - `resources/list` & `resources/read` → 将工作记录/知识文章映射为 `worklog://record/{id}`、`worklog://knowledge/{id}` 只读资源。

### 1.3 快捷剪藏与机器人入口 (`backend/app/routers/ingest.py`)
- `POST /api/v1/ingest/clip`（允许 `clipper:write` / `ingest:write` / 管理员 JWT）：接收 `{url, title, content_markdown, selection_text, target: "knowledge"|"record", tags}`，校验 URL 后存入知识库或工作记录，供 Chrome 剪藏扩展直连。
- `POST /api/v1/ingest/bot-webhook`（允许 `bot:chat` Token、管理员 JWT、或匹配 `im-bot-gateway` 配置的验证密钥 + 飞书 Challenge 握手）：校验 `plugin_manager.is_enabled("im-bot-gateway")` 后委托指令处理引擎执行 `/note`, `/inbox`, `/todo`, `/ask`, `/today`, `/help`。

---

## 2. 阶段 3 三大伴侣插件

### 2.1 `agent-companion` — MCP 与浏览器扩展工坊（路由 `#/agent-companion`）
- **Chromium Manifest V3 剪藏扩展 ZIP 生成 (`POST /export-extension-zip`)**：将预配置的后端 Base URL 与用户的 `wl_` Token 打包进可即装的 `manifest.json` + `popup.html` + `popup.js` + `content.js` ZIP 包（未留存明文 Token 到服务端磁盘）。
- **AI IDE / Agent 配置与 Stdio 桥接导出**：
  - 生成 Cursor / Claude Desktop / Antigravity `mcpServers` JSON 片段；
  - 下载纯 Python 标准库 `worklog_mcp_bridge.py`（从 stdin 读取 JSON-RPC 并通过 HTTPS/HTTP POST 转发至 `/api/v1/mcp`）。
- **在线 MCP 调试台 (`POST /probe-mcp`)**：管理员可直接在界面中列出 MCP Tools、填写 JSON 参数试用执行并查看审计结果。

### 2.2 `im-bot-gateway` — IM 双向交互机器人网关（路由 `#/im-bot-gateway`）
- **配置 (`settings_schema`)**：`webhook_verify_token` (`secret`), `default_reply_format`, `allow_rag_ask` (`boolean`)。
- **指令引擎**：
  - `/note <正文>` / `/inbox <正文>` → 创建工作记录（支持 `#标签`）
  - `/todo <标题> [P0|P1|P2|P3] [YYYY-MM-DD]` → 创建核心待办任务
  - `/ask <问题>` → 调用 `RagService.ask` 返回引用来源与答复
  - `/today` → 聚合当日任务与最近记录概要
  - `/help` → 返回帮助清单
- **多平台负载适配**：支持通用 `{text}`、飞书 `{type:"url_verification", challenge}` / `{event:{message:{content}}}`、Telegram `{message:{text, chat:{id}}}`、Slack `{text}`。
- **管理界面 (`#/im-bot-gateway`)**：提供交互式「机器人负载模拟器 (`POST /simulate`)」、入站审计日志列表与清空及小组件 `im-bot-gateway-widget`。

### 2.3 `issue-tracker-sync` — 外部 Issue / 工单双向同步（路由 `#/issue-tracker-sync`）
- **平台支持**：GitHub Issues (`api.github.com/repos/{owner}/{repo}/issues`)、Gitea (`{base}/api/v1/repos/{owner}/{repo}/issues`)、GitLab (`{base}/api/v4/projects/{id}/issues`)，以及本地 JSON 导入离线兜底。
- **核心功能**：
  - 经过 SSRF 校验拉取 Issues（`POST /fetch`）并缓存至插件目录；
  - 幂等导入至系统 **Tasks（待办任务）** 或 **Problems（问题追踪）**（`POST /import-issues`，通过 `issue_links.json` 记录 `ext_key -> entity_id` 防重复创建）；
  - 当本地关联任务标记 `done` 或用户主动点击时，`POST /push-status` 向远端平台回写关闭状态或状态评论（`PATCH/POST`）。
  - Dashboard Widget `issue-tracker-sync-widget`。
