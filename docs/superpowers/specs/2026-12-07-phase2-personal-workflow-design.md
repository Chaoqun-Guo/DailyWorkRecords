# 生态扩展阶段 2 设计规格：个人工作流高频刚需插件

**版本:** V2.3-Phase2  
**日期:** 2026-12-07  
**范围:** 补齐个人效率管理与高敏感隐私工作流空白，新增 5 个独立微插件：`habit-okr`、`people-crm`、`expense-ledger`、`private-vault`、`note-history`。  
**架构约束:**
- 零核表侵入：5 个插件业务状态分别隔离存储于 `ctx.data_dir` 的 JSON/快照文件中，不改动核心 SQLite Schema。
- 严格通过 `ctx.create_router()` 挂载路由并强制执行 `require_auth` 与实时启用检查（`E-4004`）。
- 零外部 CDN，原生 ESM 前端；`private-vault` 使用浏览器原生 `window.crypto.subtle`（`PBKDF2-SHA256` + `AES-GCM 256`）完成客户端端到端加密，后端仅持久化密文载荷，明文不进库、不进 FTS5/RAG、不进明文日志。
- 与已有生态无缝联动：`habit-okr` / `people-crm` 支持将关键结果或承诺转为核心系统待办任务，`expense-ledger` 支持从 `focus-timer` 只读导入专注工时，`note-history` 复用核心 `records` 原生版本表并补齐知识文章快照与双栏/统一行级红绿 Diff，同时向工作记录与知识库详情注入快捷动作按钮。

---

## 1. 插件矩阵总览

| 插件 ID | 名称 | 路由 | Dashboard 小组件 | 核心职责 |
| :--- | :--- | :--- | :--- | :--- |
| `habit-okr` | 习惯打卡与 OKR 追踪 | `#/habit-okr` | `habit-okr-widget` | 每日/每周习惯打卡、连续 Streak 与 12 周 SVG 热力图、季度 OKR 加权进度、KR 转任务与复盘归档 |
| `people-crm` | 协作者与 1v1 沟通档案 | `#/people-crm` | `people-crm-widget` | 协作者/人脉档案、超期跟进预警、1v1 沟通记录与承诺跟踪、承诺转任务与 AI 会前简报 |
| `expense-ledger` | 工时账单与报销台账 | `#/expense-ledger` | `expense-ledger-widget` | 差旅/消费发票台账（含凭据上传）、计费工时管理、导入 `focus-timer` 时长、SVG 分布图及 XLSX/CSV/MD 导出 |
| `private-vault` | 私密加密保险箱 | `#/private-vault` | `private-vault-widget` | 浏览器端 PBKDF2 + AES-GCM 客户端加密笔记本、独立主密码解锁/锁屏、重加密换密与加密备份导出 |
| `note-history` | 文档历史快照与 Diff | `#/note-history` | `note-history-widget` | 工作记录与知识文章统一历史版本浏览器、手动快照、标准库 `difflib` 逐行红绿 Diff 与安全回滚 |

---

## 2. 插件详细规格

### 2.1 `habit-okr`（习惯打卡与 OKR 追踪）
- **数据模型 (`ctx.data_dir / "data.json"`)**：
  - `habits`: `[{id, title, frequency: "daily"|"weekly"|"workday", target_per_week, category, project_id, archived, checkins: {"YYYY-MM-DD": count}, created_at, updated_at}]`
  - `okrs`: `[{id, cycle, title, project_id, owner, key_results: [{id, title, start_value, target_value, current_value, unit, weight, status: "on_track"|"at_risk"|"behind"}], created_at, updated_at}]`
- **计算逻辑**：
  - **Streak 计算**：按 `Asia/Shanghai` 当地日期向前回溯计算连续完成天数（daily 为连续达标天数，weekly 按目标周次计算本周进度），并输出过去 84 天（12 周 × 7 天）纯 SVG 打卡热力图。
  - **OKR 加权总进度**：对每条 KR 计算 `clamp((current - start) / (target - start), 0, 1)`，按权重加权平均得到 Objective 百分比。
- **路由**：
  - `GET /state`, `POST /habits`, `PATCH /habits/{id}`, `DELETE /habits/{id}`, `POST /habits/{id}/checkin` (`{date, delta}`)
  - `POST /okrs`, `PATCH /okrs/{id}`, `DELETE /okrs/{id}`, `POST /okrs/{id}/to-task` (`{kr_id, due_date, priority}`)
  - `GET /heatmap`, `POST /export-review` (`{target: "record"|"knowledge", cycle}`)

### 2.2 `people-crm`（协作者与 1v1 沟通档案）
- **数据模型 (`ctx.data_dir / "contacts.json"`)**：
  - `contacts`: `[{id, name, role, relation: "manager"|"peer"|"report"|"client"|"mentor"|"other", contact_info, project_id, followup_days, last_contact_date, tags, notes, interactions: [{id, date, topic, summary, commitments: [str], sync_record_id}], created_at, updated_at}]`
- **业务逻辑**：
  - 筛选过滤（按 `relation`、关键词、是否逾期未跟进 `overdue_only`）。
  - 1v1 互动记录支持：① 可选同步创建一条 `meeting` 工作记录；② 将 `commitments` 一键转为系统任务（`ctx.tasks.create_task`）。
  - 会前准备简报（`POST /contacts/{id}/prep-brief`）：汇总历史互动要点与未闭环承诺，支持 `ctx.llm` 提炼，离线时规则聚合。
- **路由**：
  - `GET /contacts`（支持过滤参数）, `POST /contacts`, `PATCH /contacts/{id}`, `DELETE /contacts/{id}`
  - `POST /contacts/{id}/interactions`, `DELETE /contacts/{id}/interactions/{iid}`
  - `POST /contacts/{id}/commitment-to-task`, `POST /contacts/{id}/prep-brief`

### 2.3 `expense-ledger`（工时账单与发票报销台账）
- **数据模型 (`ctx.data_dir / "ledger.json"`)**：
  - `expenses`: `[{id, title, amount, currency, category, expense_date, project_id, status: "pending"|"submitted"|"reimbursed", receipt_attachment_id, note, created_at}]`
  - `billables`: `[{id, title, hours, hourly_rate, amount, currency, work_date, client_or_project, status: "unbilled"|"billed"|"paid", source_session_id, created_at}]`
- **关键联动**：
  - `POST /expenses/upload-receipt` 通过 `ctx.attachments.upload` 安全托管票据图片（PNG/JPG/WebP/PDF）。
  - `POST /billables/import-focus` 只读读取 `ctx.settings.data_path / "plugins" / "focus-timer" / "sessions.json"` 中未导入过的 `mode == "focus"` 专注记录（按 `source_session_id` 幂等去重），按默认小时费率折算计费工时。
  - `GET /summary` 输出报销与工时分状态统计及纯 SVG 分类消费分布图；`POST /export` 导出 `.xlsx`（`openpyxl` 双 Sheet：报销明细 + 工时账单）/ `.csv` / `.md`；`POST /save-to-vault` 归档对账/报销汇总。

### 2.4 `private-vault`（客户端 Web Crypto E2EE 私密笔记本）
- **端到端加密协议**：
  - 后端仅持久化 `ctx.data_dir / "vault.json"`：
    ```json
    {
      "initialized": true,
      "kdf": {"alg": "PBKDF2-SHA256", "iterations": 200000, "salt_b64": "..."},
      "verifier": {"iv_b64": "...", "ciphertext_b64": "..."},
      "notes": [{"id": "...", "iv_b64": "...", "ciphertext_b64": "...", "created_at": "...", "updated_at": "..."}]
    }
    ```
  - 后端严格拒绝接收任何疑似明文字段（如非密文载荷或空 `iv_b64`/`ciphertext_b64`），且绝不创建任何核心 `records` / `knowledge` / `FTS5` 索引记录。
  - 前端在用户首次设置主密码时生成随机 16B `salt`，用 `crypto.subtle.deriveKey` 派生不可导出或内存临时 `AES-GCM` 256-bit 密钥；解锁时先解密 `verifier`（预期明文 `"WORKLOG_PRIVATE_VAULT_OK_V1"`），验证通过后方可解密笔记标题、分类与正文。
  - 支持一键锁定清除内存密钥、无操作超时自动锁定、修改主密码（批量重加密全部笔记并原子提交 `POST /vault/rekey`）与导出加密 JSON 快照。
- **路由**：
  - `GET /vault/status`, `POST /vault/init`, `GET /vault/notes`, `POST /vault/notes`, `PUT /vault/notes/{id}`, `DELETE /vault/notes/{id}`, `POST /vault/rekey`, `GET /vault/export`

### 2.5 `note-history`（单篇文档历史快照与行级 Diff）
- **统一覆盖范围**：
  - `record`（工作记录）：读取 `ctx.records.get_versions(record_id)` 及当前正文，支持调用 `ctx.records.rollback_version(record_id, version_number)` 回滚。
  - `knowledge`（知识文章）：在 `ctx.data_dir / "snapshots" / "{article_id}.json"` 维护按版本号递增的只读快照链；创建快照前记录时间戳与摘要备注；回滚时先自动为当前正文拍一张回滚前安全快照，再调用 `ctx.knowledge.update_article(...)` 恢复目标版本内容与标题。
- **逐行 Diff 算法**：
  - 使用标准库 `difflib.SequenceMatcher(None, left_lines, right_lines).get_opcodes()` 生成结构化行级差异列表 `[{kind: "equal"|"insert"|"delete"|"replace", left_line, right_line, left_text, right_text}]` 与增删行计数 `{added, deleted, unchanged}`。
- **跨模块快捷挂载**：
  - 前端通过 `uiCtx.registerEntityAction("record", ...)` 与 `uiCtx.registerEntityAction("knowledge", ...)` 注入「🕒 历史对比」按钮，点击携带 `?type=...&id=...` 直达 `#/note-history`。
- **路由**：
  - `GET /entities`（关键词搜索工作记录与知识文章列表）
  - `GET /snapshots/{entity_type}/{entity_id}` & `POST /snapshots/{entity_type}/{entity_id}`
  - `POST /diff`（对比任意历史版本与当前版本或任意两历史版本）
  - `POST /restore`（执行回滚并返回最新状态）

---

## 3. 权限与测试清单

- 所有 5 个插件均设置 `"default_enabled": true` 并提供清晰的 `settings_schema` 与 Dashboard 小组件。
- 后端/集成测试文件 `tests/test_phase2_workflow_plugins.py` 需完整覆盖：鉴权与停用拦截（5 个插件全覆盖）、习惯连胜与 OKR 加权计算、1v1 承诺转核心任务、报销与 `focus-timer` 幂等导入 + XLSX 导出、私密保险箱零明文密文存储与原子换密（且不入 FTS5）、工作记录与知识库版本 Diff 与安全回滚（含回滚前保护快照）。
- 前端 Smoke 测试 (`tests/test_frontend_smoke.py`) 与 Chrome CDP 全量 UI 交互脚本 (`verify_all_ui_functional.py`) 覆盖全部 34 个插件，确保 0 异常与库盘一致。
