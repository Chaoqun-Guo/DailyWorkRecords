# V2.1 子项目 A 设计规格：AI 与报告提效（DeepSeek 深度融合）

**版本:** V2.1-A  
**日期:** 2026-11-30  
**前置文档:** `docs/个人工作记录与知识管理系统需求文档.md` (V2.0)  
**架构约束:** 严格遵守 PRD 附录 B（核心功能不得依赖外部 LLM 服务；无 `LLM_API_KEY` 或网络异常时自动优雅降级；报告 AI 润色不修改原始工作记录，且绝不自动覆盖人工编辑版本；Markdown 文件为唯一正文数据源，SQLite 仅存元数据与 FTS5 索引）。

---

## 1. 目标与范围

本子项目聚焦于利用 `LLMService`（默认兼容 DeepSeek `https://api.deepseek.com` / `deepseek-chat`）增强知识问答、汇报润色与问题排查效率，覆盖三项核心能力：

1. **个人知识库 RAG 多轮问答（`POST /api/v1/knowledge/rag-ask`）**：基于 SQLite FTS5 / 关键词检索召回相关工作记录、任务、问题、知识文档与报告，直接读取磁盘 Markdown 原文摘录作为上下文交由 LLM 回答并附带可点击引用来源；未配置 Key 或外部不可用时自动降级展示检索原文摘要。
2. **报告 AI 智能润色预览（`POST /api/v1/reports/{report_id}/ai-polish`）**：对日报、周报、月报、项目总结进行「精简条理 / 汇报摘要 / 技术复盘」风格润色，只返回预览文本供弹窗对比，由用户主动选择「填入编辑器」或「存为新版本（保留历史快照）」。
3. **问题根因与行动项 AI 建议（`POST /api/v1/problems/{problem_id}/ai-suggest`）**：结合当前问题现象、关联工作记录与同项目最近已解决历史问题，结构化输出可能根因与下一步行动项清单，前端支持一键「追加到原因分析」「追加到解决方案」，确认后手动保存。

---

## 2. 后端设计

### 2.1 `LLMService` 统一封装 (`backend/app/services/llm_service.py`)
- 在保留现有 `suggest_tags` 与 `summarize` 行为不变的基础上，新增统一底层方法：
  ```python
  def chat(
      self,
      messages: list[dict[str, str]],
      *,
      temperature: float = 0.3,
      timeout: float = 25.0,
      max_tokens: int | None = None,
  ) -> dict[str, Any]:
  ```
  - 当 `not self.is_configured()` 时返回 `{"available": False, "content": None, "message": "未配置 LLM_API_KEY，已自动降级为本地规则处理。"}`。
  - 调用 `{api_url}/chat/completions`（仅发送裁剪后的消息内容与系统提示词，严禁透出私钥）。
  - 捕获所有 `httpx.HTTPError` / 解析异常并记录脱敏 warning，返回 `{"available": False, "content": None, "message": "LLM 服务暂不可用，已自动降级。"}`。
  - 成功时返回 `{"available": True, "content": text, "message": "ok"}`。
- 新增 JSON 容错解析辅助 `parse_json_object(text: str) -> dict[str, Any] | None`（剥离 ```json 代码围栏后安全 `json.loads`），供结构化建议解析复用。

### 2.2 个人知识库 RAG 多轮问答 (`POST /api/v1/knowledge/rag-ask`)
- **请求体 (`RagAskRequest` in `schemas/knowledge.py`)**：
  - `question: str`（`min_length=1, max_length=2000`）
  - `history: list[RagMessage] = []`（每项 `{ role: Literal["user", "assistant"], content: str }`，服务端截取最近 6 条、单条截断至 1000 字符）
  - `project_id: str | None = None`
  - `types: str | None = None`（逗号分隔：`record,task,problem,knowledge,report`）
  - `top_k: int = Field(default=6, ge=1, le=10)`
- **检索与原文加载流程 (`KnowledgeService.rag_ask(...)` 或独立 `RagService`)**：
  1. 若 `db.rebuilding` 为 `True`，按 `SearchService` 同规则抛出 `AppError("E-5003", "索引重建中，请稍后重试", status_code=503)`。
  2. **多阶段关键词召回（不依赖外置向量库）**：
     - 阶段一：用完整 `question.strip()` 调用 `SearchRepo.search_all(conn, query=question, ...)`。
     - 阶段二：若阶段一结果不足 `top_k`，对 `question` 提取中英文词元（去除常见停用词与标点，按长度与词序取最多 5 个关键词），依次检索并按 `(entity_type, id)` 去重叠加命中得分，优先保留匹配关键词更多且更新时间较新的条目，截断前 `top_k` 条。
  3. **读取磁盘 Markdown 原文**：根据召回条目的 `(entity_type, id)` 查询对应表 `file_path`（跳过软删除与缺失文件），通过 `MarkdownRepo.read_entity(file_path)` 读取原始 Markdown 正文（失败则回退到检索摘要），按单篇上限 `900` 字符、总上下文预算 `5500` 字符拼装带索引编号 `[1]`, `[2]`... 的参考材料块，并构建引用数组：
     ```json
     {
       "index": 1,
       "entity_type": "knowledge",
       "id": "uuid",
       "title": "文档标题",
       "date": "2026-11-30",
       "project_id": "proj-1",
       "snippet": "原文摘要或检索高亮片段"
     }
     ```
  4. **LLM 生成与降级**：
     - 若检索无命中条目：直接返回 `available` 状态，提示未检索到相关本地工作记录或知识文档（不再伪造答案）。
     - 若命中至少 1 篇：组装严格提示词（要求仅依据 `[1]..[N]` 本地材料作答并在句尾标注对应 `[编号]`，不得编造未出现的事实）调用 `LLMService.chat(...)`。
     - 若 `LLMService.chat` 返回 `available=False`，构建本地降级总结（列出匹配条目与原文摘录清单），返回 `{ "available": false, "answer": fallback_md, "citations": [...], "message": ... }`。

### 2.3 报告 AI 智能润色预览 (`POST /api/v1/reports/{report_id}/ai-polish`)
- **请求体 (`ReportPolishRequest` in `schemas/report.py`)**：
  - `style: Literal["concise", "executive", "technical"] = "concise"`
  - `instructions: str = Field(default="", max_length=500)`
- **处理逻辑 (`ReportService.ai_polish(...)`)**：
  1. 根据 `report_id` 读取 `report_metadata`（不存在抛出 `AppError("E-2001", "报告不存在", status_code=404)`）及磁盘报告正文。
  2. **绝不写入磁盘或数据库**：仅以原报告为材料，依据所选风格（`concise` 精简条理版 / `executive` 领导汇报摘要版 / `technical` 技术复盘细节版）和 `instructions` 构造严格提示词（要求保留所有真实项目名、任务结果、数字与时间范围，不得虚构完成项）。
  3. 调用 `LLMService.chat(...)`。若不可用，返回 `{"available": False, "report_id": report_id, "style": style, "original_content": raw_body, "polished_content": raw_body, "message": llm_resp["message"]}`；若成功，返回润色后 `polished_content`。
  4. 用户在前端预览确认后，如需落盘，直接复用现有 `PUT /api/v1/reports/{report_id}`，自动留存历史快照并更新状态为 `edited`。

### 2.4 问题根因与行动项 AI 建议 (`POST /api/v1/problems/{problem_id}/ai-suggest`)
- **处理逻辑 (`ProblemService.ai_suggest(problem_id: str)`)**：
  1. 读取问题详情（不存在抛出 `404 E-2001`）、关联的工作记录列表（最多取最近 5 条的摘要/片段），以及同项目下最多 3 条最近 `status = 'resolved'` 历史问题的根因与方案摘要作为类比经验。
  2. 调用 `LLMService.chat(...)`，要求返回严格 JSON：
     ```json
     {
       "root_cause_suggestions": ["假设 1...", "假设 2..."],
       "action_items": ["行动项 1...", "行动项 2..."]
     }
     ```
     若模型返回非标准 JSON，则做安全文本拆行回退（`parse_json_object` 失败时按列表项抽取），并生成格式化 `summary_markdown`。
  3. 当 LLM 未配置或不可用时，返回 `available: False` 及基于问题严重等级（`severity`）与关联记录的本地规则排查检查清单（`root_cause_suggestions` + `action_items`），保证前端不崩溃、不空页。

---

## 3. 前端设计

### 3.1 「全文搜索」页集成 AI 知识问答 (`frontend/js/pages/search.js` & `components.css`)
- 在页面顶部保留原有关键字搜索框的同时，新增可切换/展开的 **「🤖 AI 知识问答」面板**（支持「全文检索」与「AI 问答」标签切换，或清晰分区展示，默认保持原搜索输入框可用，避免影响快捷键 `Ctrl+K` 聚焦 `#sr-q`）。
- AI 问答区提供：
  - 项目范围筛选、实体类型筛选（复用页面筛选状态或独立选择器）
  - 多轮对话消息流（用户提问 + AI 回答安全渲染 `renderSafeMarkdown`）
  - 每条 AI 回答下方渲染可点击的 **引用来源芯片/卡片**（`[1] 实体标签 · 标题 · 日期`，使用 `entityHref(c.entity_type, c.id)` 跳转）
  - 当 `available === false` 时明确提示「当前处于离线降级模式，以下为基于本地全文检索匹配的原文摘录」
  - 「清空对话」按钮与输入框 `Ctrl+Enter` / 发送按钮提交。

### 3.2 「报告管理」页新增 AI 润色预览 (`frontend/js/pages/reports.js`)
- 报告详情页工具栏新增风格下拉选择（精简条理 / 汇报摘要 / 技术复盘）与 `✨ AI 润色` 按钮。
- 点击后弹出加载状态并打开对比预览模态框：左侧（或上方）显示原文摘要，右侧（或下方）展示 AI 润色预览（支持切换 Markdown 源码与渲染视图）。
- 底部操作按钮：
  - `填入编辑器微调`：关闭弹窗、打开 `editMode = true` 并调用编辑器 `setValue(polished_content)`，由用户手动调整保存。
  - `直接存为新版本`：调用 `PUT /api/v1/reports/{id}` 保存新版本（保留原版快照至版本历史）。
  - `复制结果`：一键复制润色稿。

### 3.3 「问题追踪」页新增 AI 根因与行动项建议 (`frontend/js/pages/problems.js`)
- 在问题详情操作区（或原因分析/解决方案上方）增加 `🤖 AI 分析建议` 按钮。
- 点击后展示建议结果面板/弹窗：分为「可能根因假设」与「推荐行动项」两栏，提供：
  - `追加到原因分析`：将选定/全部根因建议以 Markdown 列表追加到 `#pd-cause` 末尾（不覆盖用户已有输入），提示用户点击「保存分析」。
  - `追加到解决方案`：将行动项建议追加到 `#pd-sol` 末尾，同样由用户确认保存。

---

## 4. 测试与验证策略

1. **后端自动化测试（`tests/test_ai_subproject_a.py`）**：
   - 使用真实 SQLite + Markdown 工作区测试：
     - **降级路径测试**：在未配置 `LLM_API_KEY`（或模拟 httpx 异常）下，验证 `/knowledge/rag-ask`、`/reports/{id}/ai-polish`、`/problems/{id}/ai-suggest` 均返回 HTTP 200 且 `available=False` + 合理降级数据，且报告文件与工作记录文件均未被篡改。
     - **RAG 检索与引用验证**：创建工作记录、知识文档和已解决问题后，测试 `/knowledge/rag-ask` 能精准召回原文内容、支持多关键词回退召回、排除软删除文档、附带准确 `citations`（含正确 `entity_type`、`id`、`title`），并在构造模拟 LLM 响应时正确拼装多轮消息与返回回答。
     - **报告润色版本保护验证**：验证 `/reports/{id}/ai-polish` 不修改报告 `status`/`version` 与磁盘 `.md`；测试存在人工编辑版报告时 AI 润色预览仍完全安全。
     - **问题 AI 建议上下文验证**：验证 `/problems/{id}/ai-suggest` 在缺少问题时返回 `404 E-2001`，正常情况下正确聚合关联记录与同项目已解决历史问题并解析 JSON 建议。
2. **线上真模型联调 & 前端检查**：
   - 运行 `node --check` 与全量 `pytest tests/ -v`。
   - 重新构建并部署 Docker Compose，在存在 `.env` 中 DeepSeek API Key 的实时容器上实测 `rag-ask`、`ai-polish` 与 `ai-suggest` 真实模型响应。
