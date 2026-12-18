# 实际架构

代码基线见[项目状态](PROJECT_STATE.md)。下图描述仓库候选。部署中的镜像需单独核对。

```mermaid
flowchart TD
  UI[原生 ES 模块 / Hash 路由] --> API[FastAPI 单 worker /api/v1]
  Ext[采集与 MCP 客户端] --> API
  API --> S[业务服务和维护门控]
  Timer[进程内调度] --> S
  Timer --> P[PluginManager / PluginContext]
  API --> P
  P --> S
  P --> PD[data/plugins 与 custom_plugins]
  S --> Repo[repositories]
  Repo --> DB[(SQLite WAL / FTS5)]
  Repo --> FS[worklog 正文和附件]
  S --> B[data/backups 与事务日志]
  FS -->|只读挂载| R[sync 容器]
  R -->|rclone 上行| DAV[配置的 WebDAV]
  DAV -->|后端预览与拉取| S
```

- `backend/app/main.py` 创建应用，检查单 Worker，启动前处理恢复，挂载静态站点、插件与 20 组核心 router（含公开分享）。请求 ID 串联 JSON 日志，维护或恢复锁限制写入和插件访问。调度循环驱动通知、自动备份及插件，不另设队列。健康入口 `GET /api/v1/system/health`，运行日志由 config.py 轮转，sync 独立写日志和 manifest。无据可确认独立监控平台。
- `frontend/js/app.js`、router.js、state.js 和 pages 负责登录、首页、笔记、任务、项目、问题、报告、知识、搜索、设置、应用和分享。api.js 发请求，markdown-editor.js 编辑，import-recovery.js 管理恢复交互。无打包步骤。静态页面守卫只用于导航。后端 auth.py 使用管理员 JWT 与版本、受限 Token，公开分享由独立路由控制。配置见 config.Settings，读环境及当前目录 .env，管理设置另存 app_config。
- `routers` 组织 system/auth、实体 CRUD、dashboard/search、attachments/trash、tokens/ingest/mcp、notifications、shares、plugins、backup/sync。schemas 校验，services 编排，repositories 访问 SQLite 或 Markdown；以具体装饰器、异常处理及实际响应为准。外部推送、模型、网络插件和同步是独立信任边界。
- `database.py` 定义 schema v1，外键和 busy_timeout，记录、任务、问题、知识、报告五类 FTS5 表。项目关联任务、问题、记录及里程碑，记录关联版本、附件、标签和链接，知识也有标签，报告持有路径。Markdown 正文及 Frontmatter 依实体 ID 回读，SQLite 还保存令牌、配置、分享、通知、同步和不可推导元数据。FTS 建表不证明查询使用 MATCH。
- 数据库连接代理约束读写和生命周期。file_batch 在文件撤销和 SQLite 提交之间协调，附件、ZIP 导入、插件安装另有事务协议。不能假定任意文件写入随 SQL 自动回滚。启动遇旧通知结构需显式迁移，恢复证明不足保持冻结。内容 ZIP 和 PBKDF2 / AES-256-GCM 系统包覆盖不同，见[运维](部署与运维手册.md)。
- `plugins/*/plugin.json` 声明内置插件，data/custom_plugins 提供自定义插件，manager.py 管理发现、权限、加密配置、路由和调度。sdk.py 暴露 PluginContext 和事件，plugin-loader.js 加载页面、挂件和动作。安装与运行保护见 install_tx.py。插件为同进程 Python 和同源 JS，权限代理不提供 OS 沙箱。只安装可信代码。逐项清单以清单文件为准，接口示例见[SDK 手册](开发与插件SDK手册.md)。
- Compose 中 backend 构建自 Python 3.11-slim，挂载 worklog、data、只读 plugins 和单独备份 Secret。sync 只读源目录并共享 data/logs，校验挂载、源规模、删除比例和锁，远端归档位于 .sync/archive。镜像与无删除上传的成功计数按模式隔离，具体切换条件见运维手册。内置 webdav 基于 rclone，挂载 data/webdav。实际目标由配置决定，同机存储不构成异地灾备。
