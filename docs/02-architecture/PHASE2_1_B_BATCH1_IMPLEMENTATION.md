# Phase 2.1-B Batch 1 Implementation：生产路径与配置安全加固

**完成日期**: 2026-12-13  
**实施范围**: 严格限定于 Phase 2.1-B Batch 1（`R21B-004` + 测试/生产环境隔离 + 高危工作区路径保护 + 修复 `tests/test_subproject_d.py` 顶层导入污染），未触及 Batch 2～Batch 5。

---

## 1. 变更文件清单与修改原因

| 文件 | 修改内容摘要 | 解决的风险 |
|---|---|---|
| [config.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/config.py) | 1. `SettingsConfigDict(extra="forbid")`。<br>2. 移除 `WORKLOG_ROOT`、`WORKLOG_DATA_DIR` 的 `./worklog`、`./data` 静态默认值，改为空串校验并显式报错。<br>3. 增加 `validate_safe_directory_path`、`paths_overlap`、`get_protected_production_paths`、`is_test_runtime`、`assert_safe_workspace_target`，并新增可选 `WORKLOG_ENV` 校验。 | 彻底消除未知/错误参数（如 `root_dir`、`data_dir`）被静默忽略并回落到生产目录的风险；拦截空路径、系统根目录、父子嵌套目录、以及测试态指向生产路径。 |
| [main.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/main.py) | 仅在非测试运行态（`not is_test_runtime()[0]`）模块加载时构建默认 `app = create_app()`；测试态通过 PEP 562 `__getattr__("app")` 按需加载。 | 防止测试模块导入 `app.main` 时提前使用非隔离 `.env` 初始化 `./data/logs/worklog.log` 与 `./data/worklog.db`；同时保持生产 `uvicorn app.main:app` 启动兼容。 |
| [database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py) | 在 `Database.init_schema()` 执行 `self.connect()` 之前校验父目录非危险系统目录，且在测试运行态下禁止初始化受保护生产目录（`403 E-4003`）。 | 阻断错误路径或误配置在服务直接初始化 `Database` 时写入或创建生产 SQLite 数据库。 |
| [backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py) | 在 `import_zip`、`rebuild_index`、`restore_local_backup` 入口调用 `assert_safe_workspace_target`；`restore_local_backup` 强制要求显式 `target_worklog_dir` 参数并与当前工作区匹配。 | 防止高危备份/索引重构操作在工作区配置异常、被篡改、缺少显式目标或处于测试态时写入受保护生产目录。 |
| [backup.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/routers/backup.py) | `POST /api/v1/backup/import` 与 `POST /api/v1/backup/archives/{filename}/restore` 显式传入 `target_worklog_dir=request.app.state.settings.root_path`。 | 在保持现有前端 API 调用兼容的同时，确保所有 REST 恢复/导入入口显式绑定经认证的工作区路径。 |
| [system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py) | 将 `restore_system_backup` 的目标路径护栏统一接入 `assert_safe_workspace_target`，并强制先检查 `target_worklog_dir`/`target_data_dir` 非空与非嵌套，再解析备份密钥。 | 统一路径嵌套拦截、危险根目录校验及多信号生产环境防护，避免目录包含关系绕过原有相等判断。 |
| [system_init_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_init_service.py) | 在 `SystemInitService.initialize()` 清空任何数据表或目录前执行 `assert_safe_workspace_target(..., operation="system_initialize")`。 | 防止测试态或错误配置误触发选择性系统初始化清空生产目录。 |
| [test_subproject_d.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_subproject_d.py) | 移除模块顶层 `from app.main import create_app`，改为在 `webdav_env` fixture 内部延迟导入。 | 修复 `pytest --collect-only` 阶段触发 `create_app()` 污染宿主机 `./data/` 的问题。 |
| [test_ai_subproject_a.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_ai_subproject_a.py) / [test_reports_search_and_llm.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_reports_search_and_llm.py) | 为 5 处仅构造 `Settings(LLM_API_KEY=...)` 的离线单元测试补充 `isolated_env` fixture。 | 消除测试隐式依赖宿主机 `.env` 或旧默认相对生产路径的脆弱假设。 |
| [test_config_and_path_safety.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_config_and_path_safety.py) / [conftest.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/conftest.py) | 新增 11 个测试函数覆盖全部 12 项 Batch 1 安全与回归场景，并在 `conftest.py` 注册金字塔标签。 | 为配置校验、环境隔离与高危路径保护提供持久化回归保护。 |

---

## 2. 关键安全机制设计说明

### 2.1 多信号运行环境识别（`is_test_runtime`）

不依赖单一环境变量字符串，同时综合以下独立信号：

1. `"pytest" in sys.modules`（测试运行器已加载）。
2. `PYTEST_CURRENT_TEST` 非空。
3. `sys.argv[0]` 包含 `pytest`。
4. `WORKLOG_ENV == "test"`。
5. `Settings` 中的测试凭据特征（`WORKLOG_ADMIN_PASSWORD == "test-pass-123"` 或 `WORKLOG_SECRET_KEY` 以 `"test-secret-key"` 开头）。

### 2.2 统一路径关系与护栏校验（`assert_safe_workspace_target`）

1. **非空与危险路径拒绝**：拦截空串、空白、空字节以及 `/`、`/etc`、`/usr`、`/bin`、`/sbin`、`/var`、`/tmp`、`/System`、`/Library`、`/Users`、`/root`、`/app` 等关键目录。
2. **重叠与嵌套拒绝**：使用 `paths_overlap(a, b)` 同时检查 `ra == rb`、`ra in rb.parents`、`rb in ra.parents`，阻止 `worklog`、`data`、`plugins` 目录相同或父子嵌套。
3. **跨环境与同工作区护栏**：
   - `restore_local_backup`、`restore_system_backup` 强制要求显式目标目录。
   - 测试态下若解析路径落入 `<repo>/worklog`、`<repo>/data`、`/app/worklog` 或 `/app/data`（及其子目录），直接抛出 `403 E-4003` 或 `ValidationError`。

---

## 3. 未修改范围与后续部署说明

- 本批次未修改 `worklog/` 正文与附件、未修改 `./data/worklog.db` 业务数据或附件历史 `original_name`/`created_at`、未触碰 `.sync/archive/`（657 个历史归档）、未变更 `sync.sh` 或 WebDAV 配置，也未提前实施 Batch 2～Batch 5。
- 当前运行中的 Docker 容器 `worklog-backend` 仍运行 Phase 2.0.1-R / 2.1-A 阶段构建的镜像；由于 Batch 1 未包含生产容器重建授权，代码已在宿主机源码与离线全量测试套件验证完毕，是否立即重建 `worklog-backend` 镜像可由用户决定或于后续批次统一部署。
