# Phase 2.1-B Batch 1 Precheck：生产路径与配置安全加固

**核查日期**: 2026-12-13  
**授权范围**: Phase 2.1-B Batch 1（`R21B-004` + 测试/生产环境隔离 + 高危工作区路径保护 + 修复 `tests/test_subproject_d.py` 顶层导入污染）  
**只读前检基准**: 在未改动任何业务代码与生产数据前完成现状盘点与不可变检查点保存。

---

## 1. 生产数据保护检查点（Pre-Batch 1 Baseline）

检查点记录文件：`scratch/batch1_checkpoint.json`（记录时间 `2026-12-13T15:37:52+0800`）。

| 检查项 | 实施前基线值 | 说明 |
|---|---|---|
| `./worklog/` 文件数 | 28（14 Markdown + 14 附件） | 全部文件 SHA-256 已记录 |
| `./data/worklog.db` 大小 | 839,680 bytes | WAL 模式开启 |
| `./data/worklog.db` SHA-256 | `04aac0a4e2ced583c898384d9f8c3e8bae3ecb498c7340cc1d3c82768dc66449` | — |
| `PRAGMA integrity_check` | `ok` | — |
| `.sync/archive/` 历史归档 | 657（不触碰） | Batch 1 禁止清理或修改 |

---

## 2. 现有代码与调用点盘点

### 2.1 `backend/app/config.py`（`Settings`）

当前问题位置与事实：

1. `Settings.model_config`（第 22-26 行）设置了 `extra="ignore"`：
   - 任意错误参数（如历史误用的 `Settings(root_dir=..., data_dir=...)`）会被 Pydantic 静默丢弃，不会报错。
2. 核心路径字段存在静态相对生产路径默认值（第 28-30 行）：
   - `worklog_root: str = Field(default="./worklog", alias="WORKLOG_ROOT")`
   - `worklog_data_dir: str = Field(default="./data", alias="WORKLOG_DATA_DIR")`
   - `worklog_plugins_dir: str = Field(default="./plugins", alias="WORKLOG_PLUGINS_DIR")`
   - 当错误参数被忽略、或环境变量/配置缺失时，`Settings` 会静默回落至 `./worklog` 和 `./data`。
3. 缺少路径安全性与关系校验：
   - 未拒绝空字符串/纯空白路径。
   - 未拦截系统关键根目录（如 `/`、`/etc`、`/usr` 等）。
   - 未拦截 `worklog_root` 与 `worklog_data_dir` 相同或互相嵌套覆盖。
   - 未在测试运行期对指向生产目录（如仓库 `./worklog`、`./data` 或 `/app/worklog`、`/app/data`）的配置进行隔离拦截。

已核实宿主机 `.env` 变量名清单（仅核查键名，不输出密文值）：
`WORKLOG_ROOT`, `WORKLOG_DATA_DIR`, `WORKLOG_SECRET_KEY`, `WORKLOG_ADMIN_PASSWORD`, `WORKLOG_PORT`, `TZ`, `LOG_LEVEL`, `MAX_UPLOAD_SIZE`, `SYNC_ENABLED`, `WEBDAV_URL`, `WEBDAV_USER`, `WEBDAV_PASS`, `SYNC_INTERVAL`, `LLM_API_KEY`, `LLM_API_URL`, `LLM_MODEL`。  
上述 16 个键全部已在 `Settings` 中声明，`extra="forbid"` 与当前 `.env` 完全兼容。

### 2.2 `backend/app/main.py` 与 `tests/test_subproject_d.py`

1. `backend/app/main.py:198` 在模块顶层直接执行 `app = create_app()`。
2. 全仓检索确认，`tests/test_subproject_d.py:13` 是唯一在模块顶层执行 `from app.main import create_app` 的测试文件（实际仅在第 105 行 `webdav_env` fixture 内调用）。
3. 当运行 `pytest --collect-only` 时，导入 `test_subproject_d.py` 会立即触发 `backend/app/main.py:198`，在任何 `isolated_env` fixture 生效之前读取宿主机 `.env`，调用 `setup_logging()` 写入 `./data/logs/worklog.log`，并调用 `Database.init_schema()` 访问 `./data/worklog.db`。

### 2.3 全部 `Settings(...)` 与 `create_app(...)` 调用方清单

| 文件 | 行号 | 调用方式 | 兼容性影响评估 |
|---|---|---|---|
| `backend/app/config.py` | 80 | `Settings()`（`get_settings()`） | 依赖 `.env` 或显式环境变量提供 `WORKLOG_ROOT` / `WORKLOG_DATA_DIR` |
| `tests/conftest.py` | 14-43 | `isolated_env` 设置 `WORKLOG_ROOT`、`WORKLOG_DATA_DIR` 至 `tmp_path`，`client` 延迟导入 `create_app` | 已隔离 |
| `tests/test_system_backup.py` | 32 | `Settings(_env_file=None, WORKLOG_ROOT=..., WORKLOG_DATA_DIR=..., ...)` | 已隔离，全部必填字段已显式传入 |
| `tests/test_sync_safety.py` | 432 | `Settings(_env_file=None, WORKLOG_ROOT=..., WORKLOG_DATA_DIR=..., ...)` | 已隔离 |
| `tests/test_ai_subproject_a.py` | 20, 44, 73, 85, 100 | `Settings(LLM_API_KEY=...)`（未传路径，未声明 `isolated_env`） | 去掉路径静态默认与开启测试路径拦截后，需为这 5 处单元测试补充 `isolated_env` |
| `tests/test_reports_search_and_llm.py` | 9 | `Settings(LLM_API_KEY=" sk-test-123 ")`（未声明 `isolated_env`） | 同上，需补充 `isolated_env` |

### 2.4 高危数据操作入口清单

| 入口方法 | 文件位置 | 当前路径校验状况 | 整改要求 |
|---|---|---|---|
| `Database.init_schema` | `backend/app/database.py:394` | 无生产路径与危险路径检查 | 在测试运行期拒绝初始化生产 `data/` 数据库；拒绝危险根目录 |
| `BackupService.import_zip` | `backend/app/services/backup_service.py:70` | 仅调用 `ensure_worklog_dirs(self.settings.root_path)` | 执行前统一校验目标工作区安全性及环境一致性；支持显式目标校验 |
| `BackupService.rebuild_index` | `backend/app/services/backup_service.py:100` | 无工作区环境校验，直接清空索引表并重建 | 执行前校验工作区路径合法性与测试/生产环境隔离 |
| `BackupService.restore_local_backup` | `backend/app/services/backup_service.py:685` | 直接读取本地归档后委托 `import_zip` | 增加明确目标工作区校验与路径保护，拒绝未确认或跨环境覆盖 |
| `SystemBackupService.restore_system_backup` | `backend/app/services/system_backup_service.py:760` | 已有 `target_worklog_dir`/`target_data_dir` 与 `forbidden_paths`，未复用统一工作区校验且未检查父子目录嵌套 | 接入统一工作区与路径关系校验，增强嵌套与多信号生产环境检测 |
| `SystemInitService.initialize` | `backend/app/services/system_init_service.py:265` | 直接删除选中业务表和目录，无工作区路径保护 | 执行前校验目标工作区与运行环境一致，阻止测试代码误清空生产目录 |

---

## 3. Batch 1 变更与风险控制计划

1. **配置校验加固（`backend/app/config.py`）**：
   - 将 `extra` 从 `"ignore"` 改为 `"forbid"`，拒绝未知参数及 `.env` 未声明键。
   - 移除 `WORKLOG_ROOT` 与 `WORKLOG_DATA_DIR` 的静默相对生产路径默认值，要求显式非空配置。
   - 增加路径合法性、系统根目录黑名单、`root_path / data_path / plugins_path` 相等或嵌套重叠校验。
   - 建立多信号运行环境识别（同时参考 `PYTEST_CURRENT_TEST`、`sys.modules["pytest"]`、`WORKLOG_ENV`、测试凭据特征及受保护生产路径指纹），拒绝测试运行态配置指向生产路径。
2. **延迟模块导入初始化（`backend/app/main.py`）**：
   - 当处于 pytest 会话中时避免模块导入即刻执行 `create_app()`（通过 PEP 562 `__getattr__` 按需兼容），同时保持生产 `uvicorn app.main:app` 启动不变。
3. **高危操作路径护栏（`Database`、`BackupService`、`SystemBackupService`、`SystemInitService`）**：
   - 在写磁盘、清空索引或初始化数据库前执行统一路径护栏检查，防止错误参数或跨环境操作污染生产数据。
4. **测试修复与负向覆盖（`tests/test_subproject_d.py`、兼容测试及新增 `tests/test_config_and_path_safety.py`）**：
   - 移除 `test_subproject_d.py` 顶层 `from app.main import create_app`。
   - 补齐 12+ 项配置与路径安全自动化测试，并验证 `pytest --collect-only` 及全量离线回归通过且生产文件 SHA-256 与数据库零变化。
