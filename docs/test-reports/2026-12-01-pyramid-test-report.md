# 全层级软件测试报告（单元 / 接口 / 集成 / 冒烟 / 回归 / 系统 / 端到端）

- **报告日期**：2026-12-01（`Asia/Shanghai`）
- **测试基础设施**：[pyproject.toml](../../pyproject.toml) 注册标准分层 Markers（`unit`、`api`、`integration`、`smoke`、`regression`、`system`、`e2e`）；[conftest.py](../../tests/conftest.py) 统一配置隔离测试环境与分层标注，并新增专项套件 [test_integration_and_regression.py](../../tests/test_integration_and_regression.py) 与实机系统/端到端套件 [test_system_e2e_live.py](../../tests/test_system_e2e_live.py)。
- **统一执行总结果**：
  - `find frontend/js -name '*.js' -exec node --check {} +`：退出码 `0`
  - `.venv/bin/pytest tests/ -v`：**110 passed, 14 warnings in 20.80s**（0 failed, 0 skipped）
  - 测试后留存演示数据核验：`GET /api/v1/system/integrity-check` 返回 `is_consistent: true`，`total_md_files: 17`，你之前保留查看的全部演示内容及个人任务完好无损。

---

## 一、各测试层级执行结果明细

| 测试层级 | 执行命令 | 用例数 / 结果 | 耗时 | 核心验证目标与覆盖内容 |
| --- | --- | --- | --- | --- |
| **单元测试 (`unit`)** | `.venv/bin/pytest tests/ -m "unit" -q` | **50 passed** | `4.82s` | 安全路径 `safe_join`、原子写入、密码哈希与 Token 加密 (`enc_v1$` CTR+HMAC)、Markdown Frontmatter/WikiLink 解析、AI JSON 解析/降级逻辑，以及在 Node ESM 下直接执行前端 [auth.js](../../frontend/js/auth.js) 与 [utils.js](../../frontend/js/utils.js) 纯函数单测 |
| **接口测试 (`api`)** | `.venv/bin/pytest tests/ -m "api" -q` | **75 passed** | `11.10s` | 全部核心受保护路由未登录 `401`（`E-1001`）、无效/吊销 Token `401`（`E-1002`）、错误 ID `404`（`E-2001`）、Schema 校验 `422`、路径穿越 `400`（`E-4003`）、`wl_` Token 越权隔离、Share 密码鉴权与隐私隔离契约 |
| **集成测试 (`integration`)** | `.venv/bin/pytest tests/ -m "integration" -q` | **87 passed** | `12.45s` | FastAPI + SQLite + FTS5 + 磁盘 Markdown/Versions/Attachments 跨模块联合工作流：项目→里程碑→任务完成→补记记录+PNG附件→问题解决→前向双链知识文档→日报生成→全文检索→ZIP导出→16 步索引重建（保留 Token/通知配置/分享/里程碑）→完整性检查 |
| **冒烟测试 (`smoke`)** | `.venv/bin/pytest tests/ -m "smoke" -v` | **10 passed** | `2.07s` | 离线 + 实机健康探针 (`/api/v1/system/health`)、登录与登出失效、配置密钥掩码、全部 SPA HTML/CSS/JS 模块与交互控件可达性验证 |
| **回归测试 (`regression`)** | `.venv/bin/pytest tests/ -m "regression" -v` | **39 passed** | `7.73s` | 历史及本轮缺陷防复发：`B-6` 报告不覆盖人工编辑、`rebuild_index` 跳过 `.conflict-` 文件、手写 `projects/*/summaries/*.md` (`type: summary`) 不误报 `integrity-check` 异常、前向 `[[wikilink]]` 建图、WebDAV `multistatus>` 尾部容错、BusyBox 同秒同步状态、[sync.sh](../../sync/sync.sh)/[filter-rules.txt](../../sync/filter-rules.txt) 防冲突循环、[app.js](../../frontend/js/app.js) 匿名 `#/share` 防轮询跳 `#/login` |
| **系统测试 (`system`)** | `.venv/bin/pytest tests/ -m "system" -v` | **3 passed** | `7.42s` | 真实 Docker Compose 多容器系统（`worklog-backend` `:8080` + `worklog-webdav` `:8081` + `worklog-sync` `:ro`）：向 WebDAV 实机写入远端测试 Markdown → `GET /sync/remote-preview` 检出 `remote_only` → `POST /sync/pull-merge` 拉取入库 → `GET /search` FTS5 命中 → 双端清理同步确认一致 |
| **端到端测试 (`e2e`)** | `.venv/bin/pytest tests/ -m "e2e" -v` | **1 passed** | `7.21s` | 实机全业务生命周期贯穿：登录 → 项目与里程碑 → 任务完成 → 外部 Token Webhook 采集入 Inbox → 整理归档/传图/版本回滚 → 前向双链建图 → 问题 DeepSeek AI 分析 → 日报 B-6 防护/DeepSeek AI 润色/版本回滚 → DeepSeek 在线 RAG 问答 → 加密只读分享验密解锁 → 通知渠道与本地备份下载 → 全量清理临时对象并确认现有数据完好 |

---

## 二、验证边界说明

- 环境内未安装 `playwright`、`selenium`、`google-chrome` 或 `chromium`，因此**前端交互层**已通过 `node --check`、Node ESM 纯函数单测及静态控件 Smoke 断言覆盖，未运行无头浏览器 DOM 鼠标点击测试。
- **外部 IM / 邮件投递**（飞书/钉钉加签、SMTP SSL/STARTTLS）在集成层通过 Mock 验证签名与异常隔离，未向外部真实群组或邮箱发出干扰消息。
