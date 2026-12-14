# 开发与插件 SDK 手册

> 本手册面向系统维护者与插件开发者，覆盖本地研发环境、工程规范、测试金字塔以及完整的插件清单、后端 `PluginContext` 与前端 `uiCtx` SDK 契约。

---

## 第 1 章 本地开发环境与工程规范

### 1.1 初始化与启动

仅在全新的隔离副本中启动开发服务。使用独立的工作目录、数据目录、插件目录、密钥文件和端口，关闭外部同步。共享生产挂载的仓库仅使用下方隔离门禁。现有 SQLite 的版本升级见[运维手册](部署与运维手册.md)。

```bash
test -e .env || cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt

# 启动本地热重载后端（托管静态前端与全部插件）
make dev
```

`Makefile` 实际等价命令：
```bash
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port ${WORKLOG_PORT:-8080}
```

### 1.2 核心代码目录组织

```text
├── backend/app/
│   ├── auth.py              # JWT 鉴权、PBKDF2 密码校验、API Token 校验
│   ├── config.py            # Settings (WORKLOG_*, TZ, WEBDAV_*, LLM_*) 与脱敏 JSON 日志
│   ├── database.py          # SQLite WAL 连接管理、20 张表建表与 FTS5 触发器
│   ├── exceptions.py        # AppError 与统一响应信封 {code, message, data, request_id}
│   ├── main.py              # FastAPI 工厂、SPA 静态资源、三路后台调度器
│   ├── plugins/manager.py   # 微内核 PluginManager、PluginContext、PluginConfigStore
│   ├── repositories/        # SQLite CRUD 与 FTS5 查询封装
│   ├── routers/             # 18 个核心 REST API 路由器
│   ├── schemas/             # Pydantic v2 请求/响应模型
│   ├── services/            # 业务逻辑、Markdown 原子落盘、16 步重建、LLM/RAG
│   └── utils/               # file_utils (safe_join/atomic_write)、security_utils 等
├── frontend/
│   ├── index.html           # SPA 主外壳与模块入口
│   ├── css/                 # CSS 变量主题与响应式样式（无预处理器）
│   ├── js/                  # 原生 ES6 模块（pages/、components/、plugin-loader.js 等）
│   └── vendor/              # 本地离线 vendor：markdown-it、DOMPurify、highlight.js
├── plugins/<plugin-id>/     # 18 个官方内置插件
├── scripts/new_plugin.py    # 宿主机命令行插件脚手架生成器
└── tests/                   # 分层自动化测试套件
```

### 1.3 前后端开发铁律

1. **零外部构建依赖（前端）**：严禁引入 Webpack / Vite / npm 构建流程或外部 CDN 脚本；所有页面、组件及插件前端必须为标准原生 ES6+ Module，外部传入 HTML/Markdown 必须经 `DOMPurify` 或 `escapeHtml` 安全渲染。
2. **文件写入原子性（后端）**：修改 `WORKLOG_ROOT` 下任何 Markdown 文件必须通过 `atomic_write_*`（写临时文件 + `os.replace`）执行，避免 `sync` 容器读取半写文件；插件自有状态**禁止写入 `worklog/`**，统一使用 `ctx.data_dir`（落盘到 `data/plugins/<plugin-id>/`）。
3. **不新增重型 Python 依赖**：官方插件与核心能力优先使用 Python 标准库及 [requirements.txt](../backend/requirements.txt) 中现有依赖（如 `httpx`、`PyYAML`、`PyJWT`、`fastapi`、`pydantic`）。

---

## 第 2 章 自动化测试与验证体系

测试标记定义在 [pyproject.toml](../pyproject.toml)：

| 标记 (`-m`) | 用途说明 | 执行条件 |
| --- | --- | --- |
| `unit` | 纯函数、加解密、Frontmatter 解析、Markdown 工具单测 | 离线即可 |
| `api` | 接口 schema、认证鉴权、权限隔离、错误码契约 | 离线即可 |
| `integration` | 多模块协同、SQLite + FTS5、磁盘原子持久化、16 步索引重建 | 离线即可 |
| `smoke` | 健康检查、静态资源、JS 语法检查、核心闭环冒烟 | 离线即可 |
| `regression` | 历史缺陷回归防护（如同字节同步修改、冲突回环、沙箱越权等） | 离线即可 |
| `system` | 真实 Docker 多容器（`:8080` + `:8081` WebDAV + `sync`）联调验证 | 需 `docker compose up -d` |
| `e2e` | 真实部署环境下跨模块完整业务生命周期端到端测试 | 需 `docker compose up -d` |

在项目根按[工作流](DEVELOPMENT_WORKFLOW.md)执行离线门禁。收集数以本次实际输出为准。测试临时副本与候选工作树的源码都必须保持一致。实机套件包含真实写入、删除及同步，须另行授权并确认目标。

```bash
make doctor
make static
make compose
make collect
make test
.venv/bin/python -IB scripts/quality.py test tests/test_consistency_and_init_trash.py
make release-check
```

### 接口与插件兼容性

- `POST /api/v1/system/initialize` 必填 resources、confirm_text 和 admin_password。确认词为 INIT。成功时 recovery_point 为已验真的加密归档文件名，首次空工作区可为 null。
- `POST /api/v1/notifications/trigger` 返回 sent_count、failed_count、total_channels 和 results。没有启用渠道返回 409，全部投递失败返回 502，部分成功要看逐渠道状态。SMTP 在 use_ssl 为 false 时默认启用 use_starttls。
- `POST /api/v1/backup/rebuild-index` 遇悬空关联返回 409，data.dangling_relations 列明实体、路径、字段和缺失目标。内部维护参数 repair_proven_dangling_fks 默认关闭，HTTP 和自动导入均不会触发修复。
- 插件标签合并和 HTTP 标签改名共用 TagService。插件升级失败会尝试回退旧版本。插件列表出现 recovery_failed 时保留恢复资料，调用者不得绕过隔离重装。
- 后台通知事件支持 plugin_event、sync_alert、backup_alert、system_alert。调度以本地时区运行，处理重试、冷却和并发互斥。外部投递与本地事务无法原子提交，异常退出可能产生重复投递。

---

## 第 3 章 快速创建新插件（脚手架与热安装）

### 3.1 方式一：宿主机 CLI（生成到 `./plugins/<id>`）

使用 [scripts/new_plugin.py](../scripts/new_plugin.py)：

```bash
.venv/bin/python scripts/new_plugin.py \
  --id weekly-digest-helper \
  --name "周报辅助助手" \
  --preset full \
  --perm records:read --perm llm:invoke \
  --description "定制周报素材助手"
```

支持的 `--preset` 模板（定义于 [generator.py](../plugins/plugin-scaffold/backend/generator.py)）：
- `full`：全栈插件（后端接口 + 前端独立路由页 + 首页挂件 + 样式 + pytest 模板）
- `dashboard-widget`：纯/带后端的首页概览挂件模板
- `scheduler-worker`：含后台定时任务的纯后端/轻量配置型插件
- `frontend-only`：零后端接口纯前端视图扩展

### 3.2 方式二：Web 可视化脚手架与 ZIP 热安装

1. 在左侧栏打开 **🧱 插件脚手架生成器**（`#/plugin-scaffold`），可视化填写 ID、权限、配置 Schema 并实时预览源码文件树，点击「打包下载 ZIP」。
2. 在 **⚙️ 系统配置 → 插件管理** 中点击「上传并安装 ZIP 插件」（接口 `POST /api/v1/plugins/install-zip`），支持立即热挂载与「升级覆盖 / 卸载自定义插件」。

**ZIP 安装包强校验规范**：
- 压缩包体积不得超过 **5MB**（`5 * 1024 * 1024` 字节）。
- 必须且只能包含**一个**顶层目录 `<plugin-id>/`，禁止包含符号链接、`..` 路径穿越或绝对路径。
- `<plugin-id>` 必须匹配 `^[a-z0-9][a-z0-9-]{0,47}$`，不得使用保留 ID（`all`、`core`、`system`、`admin`、`plugins`），且不得与已有内置只读插件同名。
- `<plugin-id>/plugin.json` 中的 `id` 字段必须与顶层目录名完全一致。

---

## 第 4 章 插件包规范与 `plugin.json` 清单

标准目录结构：

```text
plugins/<plugin-id>/
├── plugin.json          # 必需：插件清单、权限、后端/前端入口与配置 Schema
├── backend/
│   └── entry.py         # 可选：导出 register(ctx: PluginContext)
├── frontend/
│   ├── index.js         # 可选：导出 async function register(uiCtx)
│   └── style.css        # 可选：插件独立样式（建议使用唯一类名前缀避免冲突）
└── tests/               # 可选：随脚手架生成的单元/接口测试用例
```

`plugin.json` 完整示例：

```json
{
  "id": "my-helper",
  "name": "我的助手",
  "version": "1.0.0",
  "min_app_version": "2.0.0",
  "description": "一句话说明功能边界与数据流向",
  "author": "local",
  "default_enabled": true,
  "permissions": ["records:read", "records:write", "llm:invoke", "scheduler:register"],
  "backend": {
    "entry": "backend/entry.py:register"
  },
  "frontend": {
    "entry": "frontend/index.js",
    "style": "frontend/style.css"
  },
  "settings_schema": [
    { "key": "mode", "label": "默认模式", "type": "select", "options": ["fast", "deep"], "default": "fast" },
    { "key": "limit", "label": "数量上限", "type": "number", "min": 1, "max": 100, "default": 20 },
    { "key": "auto_sync", "label": "开启自动处理", "type": "boolean", "default": false },
    { "key": "api_token", "label": "外部秘钥", "type": "secret", "default": "" }
  ]
}
```

### 允许声明的权限清单（`permissions`）与设置字段类型（`settings_schema`）

- **可用权限（17 项）**：
  - 核心实体读写：`records:read`、`records:write`、`knowledge:read`、`knowledge:write`、`attachments:read`、`attachments:write`、`tasks:read`、`tasks:write`、`projects:read`、`projects:write`、`problems:read`、`problems:write`、`reports:read`、`reports:write`
  - 系统能力扩展：`llm:invoke`（调用 `ctx.llm`）、`scheduler:register`（调用 `ctx.register_scheduler`）、`network:outbound`（访问公网 HTTP，建议配合本地 IP/内网 SSRF 防护校验）
- **`settings_schema` 支持的 `type`**：
  - `string`（文本输入框）
  - `secret`（密文输入，写入时由内核使用 `WORKLOG_SECRET_KEY` 加密存储为 `enc_v1$`；读取给前端时仅返回 `<key>_configured` 与 `<key>_masked`；传空字符串 `""` 表示清空密钥，不传该键则保留原密钥）
  - `boolean`（开关）
  - `number`（整数，支持 `min` / `max` 校验）
  - `select`（下拉单选，配合 `options` 数组）

---

## 第 5 章 后端插件 SDK（`PluginContext`）

插件入口 `def register(ctx: PluginContext) -> None:` 在应用启动（或 ZIP 热安装）时调用，获得受控的 `ctx` 对象（见 [manager.py](../backend/app/plugins/manager.py)）：

| 属性 / 方法 | 返回 / 行为说明 | 所需声明权限 |
| --- | --- | --- |
| `ctx.plugin_id` / `ctx.plugin_dir` / `ctx.manifest` | 插件只读元信息与目录 `Path` | 无 |
| `ctx.data_dir` | 返回 `./data/plugins/<plugin-id>/` 并自动创建目录（与 `worklog/` 完全隔离） | 无 |
| `ctx.config.get_all(include_secrets=True\|False)` | 读取合并默认值后的插件配置；`get(key, default=None)` 获取单项 | 无 |
| `ctx.config.update(incoming)` | 校验并持久化配置（`secret` 自动加密） | 无 |
| `ctx.logger` | 返回带脱敏格式化的专属 `logging.Logger("worklog.plugin.<id>")` | 无 |
| `ctx.create_router()` / `ctx.include_router(router)` | 创建前缀固定为 `/api/v1/plugins/<id>`、已注入登录鉴权与启用态检查的 FastAPI `APIRouter` 并挂载 | 无 |
| `ctx.records` / `ctx.knowledge` / `ctx.attachments` / `ctx.tasks` / `ctx.projects` / `ctx.problems` / `ctx.reports` | 返回对应核心 Service 实例（`RecordService`、`KnowledgeService` 等） | 需声明对应 `<domain>:read` 或 `<domain>:write` |
| `ctx.llm` | 返回已配置 `Settings` 的 `LLMService` 实例（含 `chat`、`summarize`、`suggest_tags`） | `llm:invoke` |
| `ctx.register_scheduler(interval_seconds, fn, name="")` | 注册后台定时任务（最小间隔钳制为 30 秒，停用插件时自动跳过调度，支持在控制面板查看日志与手动触发） | `scheduler:register` |

示例后端入口：

```python
from __future__ import annotations
from typing import Any
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/ping")
    def ping() -> dict[str, Any]:
        limit = ctx.config.get("limit", 20)
        return ok_response({"plugin": ctx.plugin_id, "limit": limit})

    ctx.include_router(router)
```

---

## 第 6 章 前端插件 SDK（`uiCtx`）

前端模块 `frontend/index.js` 导出 `export async function register(uiCtx)`，可选返回 `cleanup()` 函数在切换用户或卸载插件时执行清理（见 [plugin-loader.js](../frontend/js/plugin-loader.js)）：

| 属性 / 方法 | 用途说明 |
| --- | --- |
| `uiCtx.pluginId` / `uiCtx.plugin` | 当前插件 ID 与服务端清单元信息（含脱敏后 `config`） |
| `uiCtx.api.{get,post,put,del,upload}(path, ...)` | 若 `path` 不以 `/` 开头则自动拼接 `/plugins/<plugin-id>/<path>`（带 JWT 与统一错误提示） |
| `uiCtx.registerRoute(route, { label, icon, render })` | 注册 SPA Hash 路由 `#/<route>` 并在左侧边栏「扩展插件」注入导航项；`render(container, queryParams)` 负责渲染主视图 |
| `uiCtx.registerDashboardWidget({ id, title, defaultHidden, render })` | 注册首页概览挂件，模块唯一标识为 `plugin:<pluginId>:<id>`；建议低频或重交互插件设为 `defaultHidden: true`，由用户在首页「🧩 自定义模块」按需勾选开启；`render(bodyEl)` 负责填充卡片正文 |
| `uiCtx.registerEntityAction(entityType, { id, label, title, onClick })` | 向核心实体详情页注入操作按钮，支持 `entityType` 为 `"record"`、`"knowledge"`、`"problem"`、`"report"`、`"project"`；点击触发 `onClick(entityData)` |
| `uiCtx.openModal` / `uiCtx.confirmDialog` / `uiCtx.showToast` | 复用系统统一模态弹窗、确认对话框与全局 Toast 提示 |
| `uiCtx.escapeHtml` / `uiCtx.renderSafeMarkdown` / `uiCtx.formatTimeShort` | XSS 安全的 HTML 转义、`markdown-it` + `DOMPurify` 安全渲染（支持 `[[双链]]`）与时间格式化 |
| `uiCtx.refreshLookups` / `uiCtx.store` | 获取当前 `projects` / `tags` 缓存或触发全局查找表刷新（在创建新项目/记录/标签后建议调用） |

示例前端入口：

```javascript
export async function register(uiCtx) {
  uiCtx.registerRoute("my-helper", {
    label: "我的助手",
    icon: "✨",
    render: async (container) => {
      const res = await uiCtx.api.get("ping");
      container.innerHTML = `<div class="card"><h3>插件已就绪</h3><p>limit=${uiCtx.escapeHtml(res.limit)}</p></div>`;
    },
  });

  uiCtx.registerDashboardWidget({
    id: "my-helper-card",
    title: "✨ 我的助手概览",
    defaultHidden: true,
    render: async (bodyEl) => {
      const res = await uiCtx.api.get("ping");
      bodyEl.innerHTML = `<div style="font-size:13px">当前上限: ${uiCtx.escapeHtml(res.limit)} · <a href="#/my-helper">打开 →</a></div>`;
    },
  });
}
```
