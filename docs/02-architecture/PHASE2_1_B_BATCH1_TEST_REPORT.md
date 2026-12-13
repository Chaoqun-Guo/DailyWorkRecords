# Phase 2.1-B Batch 1 Test Report：配置校验与路径隔离验证

**测试执行日期**: 2026-12-13  
**执行环境**: 宿主机 Conda/Venv（`.venv/bin/pytest`）+ 全部 `tmp_path` 独立隔离目录与独立 SQLite 数据库

---

## 1. 测试执行总览

| 测试命令 | 范围 | 结果 | 耗时 |
|---|---|---|---|
| `.venv/bin/pytest tests/test_config_and_path_safety.py tests/test_subproject_d.py tests/test_system_backup.py tests/test_ai_subproject_a.py tests/test_reports_search_and_llm.py -q` | Batch 1 新增测试及直接受影响测试套件 | **52 passed**（0 failed, 0 skipped） | 22.10s |
| `.venv/bin/pytest tests/ -m "not system and not e2e" -q` | 全量离线回归套件（除 `system`/`e2e` 标记外全部测试） | **239 passed**, 11 deselected (`system`/`e2e`)（0 failed, 0 skipped） | 141.74s |
| `.venv/bin/pytest tests/ -m "not system and not e2e" --collect-only -q` | 测试收集期零污染核验 | **239/250 collected**, exit code 0；收集前后 DB/Log SHA-256 完全一致 | 0.45s |

---

## 2. Batch 1 专项场景覆盖清单（`tests/test_config_and_path_safety.py`）

| 要求场景 | 对应测试函数 | 实测结果 |
|---|---|---|
| 1. 正确环境变量加载 | `test_valid_environment_loads_isolated` | PASS — 正确解析隔离路径且不与受保护生产路径重叠 |
| 2. 未知配置参数拒绝 | `test_unknown_settings_parameters_rejected` | PASS — `extra="forbid"` 对未知字段抛出 `ValidationError` |
| 3. `root_dir` 等历史错误参数拒绝 | `test_legacy_wrong_params_root_dir_and_data_dir_rejected` | PASS — `root_dir` / `data_dir` 抛出 `ValidationError` |
| 4. `WORKLOG_ROOT` 缺失/空白安全失败 | `test_missing_or_empty_worklog_root_fails_safely` | PASS — 省略、空串、纯空白及空字节均抛出 `ValidationError` |
| 5. `WORKLOG_DATA_DIR` 缺失/空白安全失败 | `test_missing_or_empty_worklog_data_dir_fails_safely` | PASS — 省略、空串、纯空白及空字节均抛出 `ValidationError` |
| 6. 测试环境路径与生产路径冲突拒绝 | `test_test_runtime_rejects_production_paths` | PASS — 拦截 `<repo>/worklog`、`<repo>/data`、`/app/worklog`、`/app/data`，并验证清除 `PYTEST_CURRENT_TEST` 后多信号检测仍生效 |
| 7. 目录重叠、父子嵌套与系统根目录拒绝 | `test_overlapping_and_nested_paths_rejected` | PASS — 同路径、父子嵌套、`plugins` 重叠及 `/`/`/etc`/`/tmp` 全部拒绝 |
| 8. 错误/生产路径不能触发生产 DB 初始化 | `test_invalid_or_prod_path_cannot_init_production_db` | PASS — `Database(<repo>/data/worklog.db).init_schema()` 抛出 `403 E-4003`，`/worklog.db` 抛出 `ValueError`，生产 DB SHA-256 零变化 |
| 9. `pytest --collect-only` 不污染生产环境 | `test_pytest_collect_only_does_not_pollute_production` | PASS — `test_subproject_d.py` 顶部无 `app.main` 导入，`--collect-only` 前后生产 DB 与日志文件 SHA-256 零变化 |
| 10. 正常生产配置仍能启动 | `test_normal_production_config_boots_cleanly` | PASS — 无 `pytest` 子进程加载宿主机 `.env` 输出 `OK`，且 `WORKLOG_ENV="production"` 隔离 FastAPI 应用启动并返回 `/api/v1/system/health` 200 |
| 11. 正常测试配置仍能运行 | `test_normal_test_config_runs_cleanly` | PASS — `TestClient`、`auth_headers`、`GET /api/v1/system/health`、写入 `/api/v1/records` 均写入 `isolated_env["worklog"]` |
| 12. 高危操作工作区路径保护 | `test_high_risk_operations_path_guards` | PASS — `restore_local_backup` 缺目标报错 `400 E-4003`、错目标报错 `403 E-4003`、显式目标正常成功；`restore_system_backup` 拒绝父子嵌套 `400 E-4003`；篡改路径后 `import_zip`/`rebuild_index`/`SystemInitService.initialize`/`assert_safe_workspace_target` 全部拒绝 `403` |

---

## 3. 生产数据一致性核验证据

### 3.1 `worklog/` 目录核对

- Pre-Batch 1 基线（`scratch/batch1_checkpoint.json`，`15:37:52+0800`）：**28** 个文件（14 篇 Markdown + 14 个附件）。
- Post-Batch 1 核验：**28** 个文件，全部 28 个文件 SHA-256 与基线逐字节完全一致（`worklog_hashes_exact_match: True`），所有文件 mtime 保持 `2026-12-13T11:41:49`。

### 3.2 `data/worklog.db` 与 `pytest --collect-only` 隔离验证

- `data/worklog.db` 大小保持 `839680` bytes，核心记录数一致（`records=3`, `knowledge_articles=11`, `attachments=14`, `sync_status=197`, `app_config=13`），`PRAGMA integrity_check` 为 `ok`。
- 说明：在 Batch 1 代码修改尚未开始前的 `15:38:48`（相对 `15:37:52` 检查点），`worklog.db` 文件哈希曾由 `04aac0a4e2ced583c898384d9f8c3e8bae3ecb498c7340cc1d3c82768dc66449` 变为 `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc`（文件大小与业务记录未变）。自 Batch 1 修复实施及随后的全部 52 项定向测试、239 项全量离线测试以及 `pytest --collect-only` 执行期间，`worklog.db` mtime 始终固定在 `1797147528.395709`（`15:38:48`）、SHA-256 始终保持 `fce4b60d...`，`data/logs/worklog.log`（SHA-256 `c67e4fc6...`）亦零字节变化。
