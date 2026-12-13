# Phase 2.1-B Batch 1 Acceptance：生产部署与最终验收

**最终验收日期**: 2026-12-13  
**阶段状态**: **Batch 1 生产部署与最终验收通过**，已停止等待用户单独授权启动 Batch 2。

---

## 1. 部署前后容器与镜像信息

| 项目 | 部署前 | 部署后 |
|---|---|---|
| 服务范围 | 仅操作 `backend`（`sync` 与 `webdav` 未触碰） | 仅重建 `worklog-backend` |
| `worklog-backend` 容器 ID | `1c7e362ce7a19774bfa8be80ad63ffa5231220fb7b089a3a22df7afd16305f63` | `f45e9c9de0d6d6fbe4a2939b3843795d6e19baa5784261659d571376610a4cc3` |
| `worklog-backend` 镜像 ID | `sha256:37d31d67e488681b23e0effd80b340083ebd062d265c49ca20d1219c7019b7dd` | `sha256:30dd97144acf55a5f38cd855e824e6ebcbafc66d5936dd025d06c6283daeda45` |
| `worklog-backend` 创建时间 | `2026-12-13T04:28:48.961193548Z` | `2026-12-13T07:49:46.336284346Z` |
| `worklog-backend` 状态与健康度 | `running` (`healthy`) | `running` (`healthy`) |
| `worklog-sync` 容器/镜像 | `2c78b5432e77...` / `sha256:212cfa0f...` (`running`) | **未变** (`2c78b5432e77...` / `sha256:212cfa0f...`, `running`) |
| `worklog-webdav` 容器/镜像 | `cb7327667533...` / `sha256:8bced3de...` (`running`) | **未变** (`cb7327667533...` / `sha256:8bced3de...`, `running`) |

### 执行的部署命令与结果

- 构建与重建命令：`docker compose build backend && docker compose up -d --no-deps backend`
- 执行结果：exit code 0；镜像 `dailyworkrecords-backend` 构建完成（`sha256:30dd97144acf55a5f38cd855e824e6ebcbafc66d5936dd025d06c6283daeda45`），`worklog-backend` 在不重启 `sync`/`webdav` 且不触动数据卷的前提下重建并在健康检查通过后稳定运行；`docker logs --tail 30 worklog-backend` 显示 `Uvicorn running on http://0.0.0.0:8080`，无 Settings 校验错误与敏感信息泄露。

---

## 2. 生产运行环境、配置与只读 API 验证结果

### 2.1 容器内配置与路径保护验证

通过 `docker exec worklog-backend python -c "..."` 实测确认：

- `Settings()` 正常加载，`root_path=/app/worklog`、`data_path=/app/data`、`plugins_path=/app/plugins`。
- `is_test_runtime(s)` 返回 `(False, [])`，证明测试环境保护逻辑在生产容器中未产生误判。
- `assert_safe_workspace_target(s, operation="prod_same_workspace_ok", require_same_workspace=True)` 返回 `(/app/worklog, /app/data)`，正常生产路径未被误拦截。
- `Settings(root_dir='/tmp/a', data_dir='/tmp/b')` 与 `Settings(_env_file=None, WORKLOG_ROOT='', WORKLOG_DATA_DIR='/tmp/b')` 均被 `ValidationError` 拒绝。
- `assert_safe_workspace_target(s, operation="restore_system_backup", target_worklog_dir=s.root_path, target_data_dir=s.data_path, require_explicit_target=True, require_same_workspace=False, allow_production_overwrite=False)` 正确拦截并抛出 `AppError("E-4003", status_code=403)`。

### 2.2 生产只读 API 验证（`http://127.0.0.1:8080`）

| 端点 | HTTP 状态 | 返回结果摘要 |
|---|---|---|
| `GET /api/v1/system/health` | `200` | `status="healthy"`, `sqlite="ok"`, `fts5="ok"`, `worklog_writable=true` |
| `GET /api/v1/system/config` | `200` | `code=0`, `total_files=28`, `db_size_bytes=839680`, `sync_enabled=True` |
| `GET /api/v1/system/integrity-check` | `200` | `code=0`, `is_consistent=true`, `total_md_files=14`, `missing_files_in_disk=[]`, `unindexed_files_in_disk=[]`, `broken_relations=[]` |
| `GET /api/v1/backup/system-archives` | `200` | `code=0`, `total=2` |

全过程未调用任何写入、`import_zip`、`restore_*`、`rebuild_index` 或初始化接口。

---

## 3. 生产数据与 WebDAV 一致性核验

| 核验项 | 部署前基线（`batch1_deploy_precheck.json`） | 部署后实测 | 对比结果 |
|---|---|---|---|
| `./worklog/` 文件总数 | 28（14 Markdown + 14 附件） | 28 | 一致 |
| `./worklog/` 全量文件 SHA-256 | 已逐个记录 | 28/28 逐字节匹配 | **EXACT MATCH (`True`)** |
| `./data/worklog.db` 大小 | 839,680 bytes | 839,680 bytes | 一致 |
| `./data/worklog.db` mtime | `2026-12-13T15:38:48+08:00` | `2026-12-13T15:38:48+08:00` | 一致 |
| `./data/worklog.db` SHA-256 | `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc` | `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc` | **EXACT MATCH (`True`)** |
| SQLite `PRAGMA integrity_check` | `ok` | `ok` | 通过 |
| 核心业务表记录数 | `records=3`, `tasks=0`, `projects=0`, `problems=0`, `knowledge_articles=11`, `attachments=14`, `tags=2`, `report_metadata=0`, `app_config=13`, `sync_status=197`, `share_links=0`, `api_tokens=0`, `notification_channels=0`, `notification_logs=0` | 完全相同 | **EXACT MATCH (`True`)** |
| 附件历史元数据（`original_name`、`created_at` 等 14 条记录） | 已全量记录 | 与部署前完全一致，未作任何修改 | **EXACT MATCH (`True`)** |
| WebDAV `.sync/archive/` 归档数与活跃区文件数 | 657 个历史归档 / 28 个活跃文件 | 657 个历史归档 / 28 个活跃文件 | 一致 |

### 历史数据库哈希变化说明（保留审计连续性）

- 在 Batch 1 任何代码编辑与重构尚未开始前的 `15:37:52`（`scratch/batch1_checkpoint.json`）至 `15:38:48` 之间，`./data/worklog.db` 的 SHA-256 曾由 `04aac0a4e2ced583c898384d9f8c3e8bae3ecb498c7340cc1d3c82768dc66449` 变为 `fce4b60d84dcff3eb1d9f1e40ceaf0b79084a61e3d89bb5845428f1f6bd5a3dc`（文件大小始终为 `839680` bytes，业务表记录未发生异常变更），该变化早于 Batch 1 修复实施前产生（例如当时未修复的测试收集期或运行态 WAL 操作）。
- 自 Batch 1 代码修改、宿主机全部 239 项离线回归测试、测试收集期隔离验证，直到本次仅重建 `worklog-backend` 生产部署与部署后全部 API 核验结束，数据库文件大小、mtime（`15:38:48+08:00`）与 SHA-256（`fce4b60d...`）均保持零字节变化。上述历史记录完整保留，未覆盖或伪装任何基线。

---

## 4. Definition of Done 逐项终验

| 验收条目 | 状态 | 证据位置 |
|---|---|---|
| `Settings` 拒绝未知参数及 `root_dir`/`data_dir` 等错误参数，不静默回落默认生产路径 | PASSED | [config.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/config.py)、[test_config_and_path_safety.py](file:///Users/guocq317/Downloads/DailyWorkRecords/tests/test_config_and_path_safety.py) |
| 目录相等、父子嵌套、`plugins` 重叠及系统根目录校验 + 多信号测试/生产隔离 | PASSED | `paths_overlap` / `is_test_runtime`、宿主机及容器内双验证 |
| 高危操作路径保护（`import_zip`、`restore_local_backup`、`rebuild_index`、`restore_system_backup`、`SystemInitService.initialize`、`Database.init_schema`） | PASSED | [backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/backup_service.py)、[system_backup_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_backup_service.py)、[system_init_service.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/services/system_init_service.py)、[database.py](file:///Users/guocq317/Downloads/DailyWorkRecords/backend/app/database.py) |
| 修复 `test_subproject_d.py` 顶层导入污染与全量离线回归通过 | PASSED | 52 passed + 239 passed（11 deselected）、`--collect-only` 零污染 |
| 仅重建 `worklog-backend` 且容器运行新构建镜像并达到 `healthy` | PASSED | `f45e9c9de0d6...` / 镜像 `sha256:30dd9714...` |
| 生产只读 API 与生产路径行为验证正常、无配置误判 | PASSED | `/system/health`、`/system/config`、`/system/integrity-check`、`/backup/system-archives` 均 `200` |
| 生产 `worklog/` 28 文件、DB、附件元数据与 `.sync/archive/` 657 个归档零非预期变更 | PASSED | 第 3 节前后逐字节对比表 |

---

## 5. 未完成事项与遗留风险

以下内容属于后续授权批次范围，本阶段按边界严格未实施：

1. **Batch 2（未启动）**：`import_zip` staging 临时目录回滚机制及 ZIP 炸弹（总解压体积、文件数、压缩比）上限校验。
2. **Batch 3（未启动）**：`pull_merge` 跨进程并发锁与文件-数据库事务原子性加固。
3. **Batch 4（未启动）**：`notification_logs` CHECK 约束扩展与同步失败告警通知闭环。
4. **Batch 5（未启动）**：`SystemInitService` `system_prefs` 键一致性与剩余中低优先级边界修复。
5. **历史附件元数据异常**：14 条历史附件的 `original_name` / `created_at` 保持原样未修改。

---

## 6. 最终验收结论

**Phase 2.1-B Batch 1（配置安全、测试/生产隔离、高危工作区路径护栏及生产 `worklog-backend` 部署）全部满足验收标准，结论为 PASSED（已验收）。**  
当前已停止后续实施，等待用户决定是否授权启动 **Batch 2**。
