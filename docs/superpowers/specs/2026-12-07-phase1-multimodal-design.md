# 生态扩展阶段 1 设计规格：多模态与办公数据生态插件

**版本:** V2.3-Phase1  
**日期:** 2026-12-07  
**范围:** 第一阶段补齐多模态输入与办公数据可视化空白，新增三个独立微插件：`audio-transcriber`、`data-studio`、`diagram-studio`。  
**架构约束:**
- 严格遵循既有微内核插件规范（`plugin.json`、`backend/entry.py:register(ctx)`、`frontend/index.js`、`frontend/style.css`）。
- 后端路由通过 `ctx.create_router()` 创建，强制执行 `require_auth` 与插件实时启用状态拦截（`E-4004`）。
- 前端保持原生 ESM 零构建、零外部 CDN（支持纯离线/内网 Docker 运行）。
- 新增 Python 依赖仅允许轻量纯 Python 包：`openpyxl>=3.1.0,<4.0.0`（不引入 `pandas`、`numpy`、`whisper`、`torch` 等重型依赖）；SVG 光栅化 PNG 复用已安装的 `pymupdf` / `pillow`。
- 所有持久化落盘集中在 `ctx.data_dir` 下，使用 `safe_join`、`atomic_write_text`、`atomic_write_bytes`，外部 URL 请求复用 SSRF 校验，无 LLM/STT Key 时必须具备完整的本地降级闭环。

---

## 1. 整体结构与插件矩阵

| 插件 ID | 名称 | 前端路由 | Dashboard 小组件 | 核心职责 |
| :--- | :--- | :--- | :--- | :--- |
| `audio-transcriber` | 音频与会议录音转写 | `#/audio-transcriber` | `audio-transcriber-widget` | 录音/音频上传 + Whisper 兼容 STT + 字幕解析 + AI 纪要整理 + 音频/文本归档 |
| `data-studio` | 表格与数据透视工坊 | `#/data-studio` | `data-studio-widget` | XLSX/CSV/TSV/JSON/站内 Markdown 表格解析、清洗筛选、分组透视、纯 SVG 图表与导出归档 |
| `diagram-studio` | 图表与架构白板 | `#/diagram-studio` | `diagram-studio-widget` | 本地 Mermaid 风格结构图编译器（流程图/时序图/ER图/思维导图）+ AI 绘图 + 原生 Canvas 白板 |

---

## 2. 插件一：`audio-transcriber`（音频与会议录音转写）

### 2.1 清单与配置 (`plugins/audio-transcriber/plugin.json`)
- `permissions`: `["attachments:write", "records:read", "records:write", "knowledge:read", "knowledge:write", "llm:invoke", "network:outbound"]`
- `settings_schema`:
  - `stt_api_url` (`string`, default `""`): OpenAI Whisper 兼容语音转文字 API 基地址或完整端点（留空时仅启用本地字幕解析与浏览器实时听写）
  - `stt_api_key` (`secret`, required `false`): 语音识别 API Key
  - `stt_model` (`string`, default `"whisper-1"`): 模型名称
  - `max_file_mb` (`number`, min `1`, max `200`, default `50`): 音频/字幕上传上限
  - `max_history` (`number`, min `5`, max `100`, default `30`): 历史记录留存上限
  - `default_target` (`select`, `["record", "knowledge"]`, default `"record"`): 默认归档目标

### 2.2 数据存储与离线处理逻辑
- **存储目录**：
  - `ctx.data_dir / "history.json"`: 记录 `job_id`, `mode`, `title`, `filename`, `media_filename`, `duration_seconds`, `language`, `segments` (`[{start, end, speaker, text}]`), `transcript`, `refined_markdown`, `action_items`, `source_mode` (`whisper_api` | `subtitle_parse` | `browser_speech` | `audio_metadata_only`), `created_at`。
  - `ctx.data_dir / "media/"`: 保存上传音频副本（受白名单扩展名 `.mp3,.wav,.m4a,.webm,.ogg,.flac,.aac` 及大小限制保护）。
- **本地解析与离线兜底**：
  - `.srt` / `.vtt` / `.lrc` / `.txt` 解析器：统一提取时间戳起止（秒或 `HH:MM:SS`）、可选 `[说话人]` 或 `Speaker:` 前缀与纯文本正文。
  - `.wav` 元数据探查：使用标准库 `wave` 读取声道数、采样率、帧数并计算精确时长。
  - **STT 外部接口调用**：若配置 `stt_api_url` 且通过 `app.utils.security_utils.validate_external_http_url` 校验（禁止内网 SSRF 地址），以 `multipart/form-data` 请求 `{base}/v1/audio/transcriptions`（支持自动补全路径或直接使用完整 `/audio/transcriptions` 地址），兼容 `verbose_json` / `json` / `text` 返回格式。
  - **未配置 STT 时**：音频仍可安全托管预览、附带基础技术参数占位草稿供人工/浏览器 `SpeechRecognition` 补充；字幕文件可直接零网络完成时间轴解析。
  - **AI 整理 (`ai-refine`)**：调用 `ctx.llm` 输出 `summary`、`cleaned_transcript`、`decisions`、`action_items`、`tags`；LLM 未配置时，使用规则引擎按句段提炼摘要、关键词与待办行（如包含「需要/跟进/TODO/确认/下周」等线索句）。

### 2.3 API 路由 (`plugins/audio-transcriber/backend/entry.py`)
- `GET /history` & `DELETE /history` & `DELETE /history/{job_id}`: 列表、单条删除、清空历史并清理关联音频文件。
- `GET /media/{job_id}`: 安全校验后返回音频流（`FileResponse`）。
- `POST /transcribe`: 接收上传音频（`file`）与表单参数（`title`, `language`, `auto_refine`），保存音频，按配置尝试 Whisper API 或离线降级，可选执行 AI 整理，写入历史并返回结果。
- `POST /parse-transcript`: 接收字幕文本或 `.srt`/`.vtt`/`.lrc`/`.txt` 文件，解析分段与正文，可选执行 AI 整理。
- `POST /ai-refine`: 对历史 `job_id` 或传入的纯文本重新执行 AI 整理（支持修改后二次润色）。
- `POST /save-to-vault`: 将音频附件（如存在 `media_filename`，通过 `ctx.attachments.upload` 托管）及整理后的 Markdown 正文保存为工作记录（`record`）或知识库文档（`knowledge`）。

### 2.4 前端界面与跨插件联动
- 双模式工作台：
  1. **录音 / 音频上传**：内置浏览器 `MediaRecorder` 麦克风录制 + 同步 `SpeechRecognition` 实时字幕预览（兼容检测，不支持时友好降级为单纯音频录制/文件上传），支持拖拽音频文件。
  2. **字幕 / 逐字稿导入**：支持上传 `.srt`/`.vtt`/`.lrc`/`.txt` 或直接粘贴文本。
- 结果区提供「时间戳分段列表」「Markdown 整理正文可编辑区」「音频播放器」，以及：
  - 一键保存至工作记录 / 知识库（可选关联原音频附件）
  - 一键「送入会议纪要提取器」（将正文写入 `localStorage` key `worklog_audio_to_meeting_text` 并跳转 `#/meeting-extractor`）。

---

## 3. 插件二：`data-studio`（表格与数据透视工坊）

### 3.1 清单与配置 (`plugins/data-studio/plugin.json`)
- `permissions`: `["attachments:write", "records:read", "records:write", "knowledge:read", "knowledge:write", "llm:invoke"]`
- `settings_schema`:
  - `max_file_mb` (`number`, min `1`, max `50`, default `20`): 表格文件大小上限
  - `max_preview_rows` (`number`, min `20`, max `1000`, default `200`): 单次前端返回最大预览行数
  - `max_history` (`number`, min `5`, max `100`, default `30`): 历史数据集上限
  - `default_target` (`select`, `["knowledge", "record"]`, default `"knowledge"`): 默认归档目标

### 3.2 数据模型与处理引擎
- **解析器支持**：
  - `.xlsx`（通过 `openpyxl.load_workbook(..., read_only=True, data_only=True)` 解析全部工作表名，支持按 `sheet_name` 切换预览，最多限制单表 20,000 行避免内存飙升）
  - `.csv` / `.tsv`（UTF-8 / GB18030 自动容错解码 + `csv.Sniffer`/分隔符探测）
  - `.json`（对象数组或 `{rows/items/data}` 结构自动展平）
  - Markdown 表格文本解析器（支持直接解析工作记录/知识文档中提取的 `| col | ... |` 表格）
- **列画像（Column Profiling）**：
  - 为每列计算 `name`, `inferred_type` (`number` | `date` | `boolean` | `text`), `non_empty`, `missing`, `unique_count`, 数值列附加 `min`, `max`, `sum`, `avg`。
- **过滤、排序与透视聚合（Pivot Engine）**：
  - 过滤规则：支持全表关键词过滤 + 按指定列条件过滤（`contains` / `eq` / `gt` / `lt` / `not_empty`）。
  - 分组聚合：按 `group_by` 列（支持空值归为 `(空)`）分组，对 `value_col` 计算 `count` / `sum` / `avg` / `min` / `max`，支持按聚合值降序/升序与 Top-N 截断（默认前 20 项）。
- **纯 SVG 图表生成器**：
  - 根据透视结果在后端确定性生成自适应宽度、坐标轴、数值标签的纯 SVG：支持 `bar`（柱状图）、`line`（折线图）、`pie`（环形分布图），完全离线零外部依赖，且可直接预览和作为 `.svg` 附件上传归档。
- **CSV 公式注入防护**：导出 CSV 时对以 `=`, `+`, `-`, `@`, `\t`, `\r` 开头的文本单元格（非合法纯数值）可安全保留内部展示或做安全处理，XLSX 导出显式区分数值与字符串单元格。

### 3.3 API 路由 (`plugins/data-studio/backend/entry.py`)
- `GET /history` & `DELETE /history` & `DELETE /history/{job_id}`: 历史数据集管理与文件清理。
- `GET /files/{job_id}`: 下载最新导出产物（`.xlsx` / `.csv` / `.md` / `.svg`）。
- `GET /vault-sources` & `GET /vault-source/{entity_type}/{entity_id}`: 扫描工作记录与知识库中含 Markdown 表格的条目并提取表格供一键导入分析。
- `POST /import`: 接收上传文件、粘贴文本或站内表格，解析工作表列表、列统计与前 N 行预览，持久化数据集快照并生成 `dataset_id` (`job_id`)。
- `POST /pivot`: 基于 `dataset_id` 执行工作表切换、条件过滤、排序、分组透视聚合与 SVG 图表渲染，并可选生成 AI / 本地数据洞察结论。
- `POST /export`: 基于当前筛选/透视结果导出 `.xlsx` / `.csv` / `.md` / `.svg` 文件并写入 `outputs/`。
- `POST /save-to-vault`: 将数据洞察正文 + Markdown 表格 +（可选）生成的 SVG 图表附件或 XLSX 文件附件保存为工作记录或知识文章。

---

## 4. 插件三：`diagram-studio`（图表与架构白板）

### 4.1 清单与配置 (`plugins/diagram-studio/plugin.json`)
- `permissions`: `["attachments:write", "records:read", "records:write", "knowledge:read", "knowledge:write", "llm:invoke"]`
- `settings_schema`:
  - `default_theme` (`select`, `["slate", "blueprint", "warm"]`, default `"slate"`): 图表默认配色主题
  - `max_history` (`number`, min `5`, max `100`, default `30`): 历史图稿上限
  - `default_target` (`select`, `["knowledge", "record"]`, default `"knowledge"`): 默认归档目标

### 4.2 双引擎设计（结构图编译器 + 交互白板）
- **引擎 A：本地确定性结构图编译器（Mermaid 子集 → SVG）**
  - 纯 Python 解析并按层级/泳道计算坐标、箭头路径、标签框，输出规范化的 XML/SVG（自动防 XSS HTML 转义）：
    1. **流程图 (`flowchart` / `graph`)**：支持 `TD`/`TB`/`LR`/`RL` 方向，识别节点形状 `A[矩形]`、`B(圆角)`、`C{决策菱形}`、`D[(数据库)]`、`E((圆形))`，以及连线 `-->`、`-.->`、`==>`、`-->|标签|`，使用拓扑分层（Topological Layering）布局并处理回边弧线。
    2. **时序图 (`sequenceDiagram`)**：解析 `participant` / `actor`、消息线 `->>` / `-->>` / `->` 及标注文本，绘制顶部参与者框、垂直生命线、水平/自反消息箭头与返回虚线。
    3. **ER / 类关系图 (`erDiagram` / `classDiagram`)**：解析实体/类字段块与关联关系，布局为多列卡片与连线。
    4. **思维导图 (`mindmap`)**：解析缩进层级节点树，自动生成清晰的左右分枝或树状 SVG 导图。
    5. **兜底文本图**：遇到未知方言时，智能提取关系/列表行绘制结构化卡片图而非报错空白。
  - **SVG → PNG 光栅化**：后端使用 `pymupdf.open(stream=svg_bytes, filetype="svg")` 渲染 `Pixmap(dpi=180)` 转 PNG 字节流（异常时使用 Pillow 兜底），供高清下载与归档。
  - **AI 绘图 (`ai-generate`)**：输入需求文本（或从站内工作记录/知识文章导入），调用 `ctx.llm` 生成结构图源码；未配置 LLM 时提供 6 套高频预置架构模板（系统架构、请求链路时序、排查决策树、ER 模型、项目里程碑导图、微服务分层）。
- **引擎 B：原生 Canvas 架构白板（Whiteboard）**
  - 前端独立交互画布（无需任何第三方库），支持工具：`select`（移动/编辑文字）、`rect`、`round`、`diamond`、`circle`、`note`（便签）、`arrow`、`pen`（自由画笔）；支持网格开关、颜色选择、线宽、多步 `Undo/Redo`、清空重置。
  - 白板图元序列化为标准 JSON Schema `{ width, height, background, elements: [...] }`，提交 `/save-whiteboard` 时后端确定性生成对应矢量 `.svg` + 高清 `.png` 并记录工程历史（支持从历史列表一键重新加载 JSON 到白板继续编辑）。

### 4.3 API 路由 (`plugins/diagram-studio/backend/entry.py`)
- `GET /history` & `DELETE /history` & `DELETE /history/{job_id}`
- `GET /files/{job_id}`: 按 `format=svg|png|json|mmd` 下载或内联预览对应产物。
- `GET /templates`: 返回预置多类结构图源码模板。
- `GET /vault-sources` & `GET /vault-source/{entity_type}/{entity_id}`: 支持选取站内文档用于 AI 生成图表。
- `POST /ai-generate`: 根据描述文本与目标图型生成图表源码及解释说明。
- `POST /render`: 编译图表源码为 SVG + PNG，保存版本并写入历史。
- `POST /save-whiteboard`: 保存白板画布 JSON 工程并生成 SVG + PNG 产物写入历史。
- `POST /save-to-vault`: 将图表 PNG/SVG 通过 `ctx.attachments.upload` 挂载，并把图片引用与源码（如适用）存入工作记录或知识文章。

---

## 5. 测试与验收标准

1. **后端单元与集成测试 (`tests/test_phase1_multimodal_plugins.py`)**：
   - 验证 3 个插件的鉴权（未登录 401）与停用拦截（停用后 403 `E-4004`）。
   - `audio-transcriber`：Mock OpenAI Whisper 响应成功路径、无 API Key 下的 WAV 元数据降级路径、`.srt`/`.vtt` 字幕时间轴解析、`ai-refine` 本地规则摘要、`save-to-vault` 附件挂载与历史清理。
   - `data-studio`：真实内存生成多 Sheet `.xlsx` + `.csv` + Markdown 表格导入、过滤与透视聚合数值校验（`sum/avg/count`）、SVG 图表输出有效性、`.xlsx`/`.csv`/`.md`/`.svg` 导出、`save-to-vault` 与路径/格式异常拒绝。
   - `diagram-studio`：4 类结构图语法编译有效 `<svg>` 且拦截脚本标签注入、PNG 光栅化头字节校验、模板拉取、白板 JSON 元素持久化与重载、`save-to-vault` 归档与清理。
2. **前端 Smoke 测试 (`tests/test_frontend_smoke.py`)**：检查 3 个新插件资源、样式、无死链与路由注册。
3. **实时容器系统与无头浏览器 E2E 测试**：
   - 重新构建 Docker 后端镜像后，验证系统健康检查与插件总数（29 个全部启用）。
   - 执行 `tests/test_system_e2e_live.py` 全量通过。
   - 扩展并执行 Chrome CDP 全量 UI 交互脚本 `verify_all_ui_functional.py`，验证 3 个插件页面渲染、核心交互流程（字幕解析/转写、表格导入透视、图表渲染/白板保存及历史清理）、0 控制台报错、0 HTTP >=400 错误及最终库盘一致性 `is_consistent: True`。
