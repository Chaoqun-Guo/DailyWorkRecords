# V2.1 子项目 D 设计规格：WebDAV 双向合并与冲突 Diff、只读分享、定时自动备份

**版本:** V2.1-D  
**日期:** 2026-11-30  
**前置文档:** `docs/个人工作记录与知识管理系统需求文档.md` (V2.0)  
**架构约束:** 严格遵守 PRD 附录 B（`worklog-sync` 容器保持对 `./worklog` 只读挂载 `:ro`；同步操作排除 `.tmp` 与 `.sync/`；文件写入采用临时文件+原子重命名；`share_links` 与配置表在 16 步 SQLite 重建中保留；零外部重型依赖，前后端保持零构建原生技术栈）。

---

## 1. 目标与边界

本子项目完成多端同步治理与数据容灾/共享闭环，包含三大模块：

1. **WebDAV 双向拉取合并与冲突行级 Diff 高亮**：在不破坏 `worklog-sync` 只读上行备份的前提下，由后端通过 WebDAV HTTP (`PROPFIND` 递归 `Depth: 1` + `GET`) 对比远端与本地文件变化，安全合并到本地 `worklog/`（双改自动落盘 `.conflict-<ts>` 副本），并提供逐行 Diff 结构化对比接口与红绿高亮解决界面。
2. **只读知识分享链接**：支持为工作记录（`record`）、知识文档（`knowledge`）、报告（`report`）生成可带有效期、可选访问密码与一键吊销的只读分享链接，提供免管理员登录的独立阅读页 `#/share/<share_code>`。
3. **定时自动 ZIP 备份与轮转留存**：在 `worklog_data_dir/backups/` 下保存本地 ZIP 快照，支持按配置时间每日自动备份并按最大保留份数自动清理旧档，同时支持历史快照列表下载、手动立即备份、删除与一键恢复。

---

## 2. 模块一：WebDAV 双向合并与逐行 Diff

### 2.1 远端扫描与基线清单
- **安全递归扫描 (`SyncService._list_remote_files`)**：
  - 使用 `httpx` 向 `WEBDAV_URL` 发送 `PROPFIND`（`Depth: 1`）并利用标准库 `xml.etree.ElementTree` 解析 `DAV:` `response` 节点（兼容带命名空间与不带命名空间标签），逐层遍历子目录（对路径做 URL `unquote`、去除 `WEBDAV_URL` 挂载前缀，严格过滤 `..`、绝对路径逃逸、`.tmp`、`*.tmp.*`、`.sync/`）。
  - 收集远端文件 `{ rel_path, size, etag, last_modified }`；若 `SYNC_ENABLED=false` 或 `WEBDAV_URL` 为空则抛出 `AppError("E-3001", "未启用或未配置 WebDAV 服务", status_code=400)`。
- **本地基线记录 (`data/logs/sync-manifest.json`)**：
  - 记录上次双向检查/拉取或冲突处理后各路径的 `{ remote_etag, remote_size, local_sha256 }`。
  - 若文件首次开启双向合并尚无基线，则通过「本地文件 SHA-256 与远端下载字节 SHA-256 比对」判断是否实质一致，避免无差别覆盖或误报冲突。

### 2.2 差异预览与拉取合并规则
- **`GET /api/v1/sync/remote-preview`**（`require_auth`）：
  - 只读对比远端清单、本地 `worklog/` 与 `sync-manifest.json`，返回：
    ```json
    {
      "remote_only": [{"path": "...", "size": 320, "last_modified": "..."}],
      "remote_newer": [{"path": "...", "remote_size": 410, "local_size": 380}],
      "local_only": ["..."],
      "conflicts_potential": [{"path": "...", "remote_size": 410, "local_size": 395}],
      "summary": {"remote_only": 1, "remote_newer": 0, "local_only": 2, "conflicts_potential": 0}
    }
    ```
- **`POST /api/v1/sync/pull-merge`**（`require_auth`）：
  - 遍历远端文件，下载内容并计算远端 `sha256`：
    1. **本地不存在**：通过 `safe_join(root, rel_path)` + `atomic_write_bytes` 写入本地，记为 `pulled`。
    2. **本地存在且 SHA-256 相同**：更新基线 `manifest`，记为 `unchanged`（不产生冲突、不改时间戳）。
    3. **本地存在且内容不同**：
       - 若有历史基线记录且 `local_sha256 == baseline.local_sha256`（仅远端改过、本地未改）：安全用远端版本原子覆盖本地并更新基线，记为 `updated`。
       - 否则（无基线或双方均有独立修改）：**保留本地原文件**，将远端内容写入同目录冲突副本 `<stem>.conflict-<YYYYMMDDHHMMSS><ext>`（与既有 `.conflict-\d+` 正则及 `resolve_conflict` 完全兼容！），记为 `conflicted`。
  - 若 `pulled > 0` 或 `updated > 0`（有业务文件写入本地 `worklog/`），自动调用 `BackupService(self.db, self.settings).rebuild_index()` 同步 SQLite 元数据与 FTS5 索引，并更新 `sync-manifest.json`。
  - 返回 `{ pulled, updated, conflicted, unchanged, rebuilt: bool, conflict_files: [...] }`。

### 2.3 冲突逐行 Diff 与解决增强
- **`GET /api/v1/sync/conflicts/diff?conflict_path=...`**（`require_auth`）：
  - 复用 `safe_join` 与 `_CONFLICT_RE` 校验（不存在或非冲突文件返回 `404 E-2001`）。
  - 检测文本可解码性（若任一方含 `\x00` 或 UTF-8 解码异常则标记 `is_binary: true`，不返回行数组，仅返回大小对比）。
  - 文本文件使用标准库 `difflib.SequenceMatcher` 逐行比对 `original` 与 `conflict`：
    - 输出 `lines: [{ kind: "equal" | "del" | "add", orig_line: int | null, conf_line: int | null, text: str }]` 及统计 `{ equal, added, deleted }`。
- **优化 `resolve_conflict`** (`POST /api/v1/sync/conflicts/resolve`)：
  - 采用冲突副本（`keep="conflict"`）后同步调用 `rebuild_index()`（或刷新基线），确保 SQLite 搜索/列表立即反映采纳后的最新版本，并将冲突清理记录记入结果。

---

## 3. 模块二：只读分享链接

### 3.1 数据库表 (`backend/app/database.py` & `backup_service.py`)
在 `SCHEMA_SQL` 新增 `share_links` 表（在 16 步 `rebuild_index()` 清表时**予以保留**，不被删除）：
```sql
CREATE TABLE IF NOT EXISTS share_links (
    id              TEXT PRIMARY KEY,
    share_code      TEXT NOT NULL UNIQUE,
    entity_type     TEXT NOT NULL CHECK (entity_type IN ('record', 'knowledge', 'report')),
    entity_id       TEXT NOT NULL,
    title_snapshot  TEXT NOT NULL DEFAULT '',
    password_hash   TEXT NOT NULL DEFAULT '',
    expires_at      TEXT,
    view_count      INTEGER NOT NULL DEFAULT 0,
    revoked_at      TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_share_links_code   ON share_links(share_code);
CREATE INDEX IF NOT EXISTS idx_share_links_entity ON share_links(entity_type, entity_id);
```

### 3.2 管理与公开接口 (`ShareService` & `routers/shares.py`)
- **管理接口（前缀 `/api/v1/shares`，`dependencies=[Depends(require_auth)]`）**：
  - `GET /api/v1/shares`（可选 `entity_type`, `entity_id`）：返回分享链接列表（绝不返回 `password_hash`），包含 `has_password: bool`、`is_active: bool`（未吊销且未过期）、`view_count`、`share_path: "#/share/" + share_code`。
  - `POST /api/v1/shares`（`201`）：入参 `{ entity_type: Literal["record","knowledge","report"], entity_id: str, expires_days: int | None (1..3650), password: str | None (max_length=64) }`。校验目标实体存在且未软删（不存在抛 `404 E-2001`）；生成 16 字符 `secrets.token_urlsafe(12)` 作为 `share_code`；若设置非空 `password` 则用现有 `hash_password(...)` 加盐哈希落库；返回创建结果（含 `share_path`）。
  - `DELETE /api/v1/shares/{share_id}`：标记 `revoked_at = COALESCE(revoked_at, now_iso)`，不存在返回 `404 E-2001`。
- **公开只读接口（前缀 `/api/v1/public/shares`，无管理员鉴权）**：
  - 公共有效性检查：若 `share_code` 不存在、已吊销 (`revoked_at IS NOT NULL`)、已过期 (`now_utc >= expires_dt`)，或关联原实体已软删除/物理缺失，统一返回 `404 E-2001`（`"分享链接不存在或已失效"`）。
  - **`GET /api/v1/public/shares/{share_code}`**：
    - 检查请求头 `X-Share-Token`（可为空）：当 `password_hash` 非空时，校验该短效 JWT（`HS256` 签名校验 `aud == "share"` 且 `share_code == share_code` 且未过期）；
    - 若需密码但未通过校验：仅返回 `{ share_code, requires_password: true, unlocked: false, title, entity_type, expires_at }`（**绝不泄露正文、标签或任何文件内容**）。
    - 若无需密码或已解锁：从磁盘读取最新 Markdown body（仅暴露安全展示字段 `{ share_code, requires_password, unlocked: true, entity_type, title, content, tags, updated_at, expires_at, view_count }`，剥离 `file_path`、`project_id` 等私有内部字段），并在事务内 `view_count = view_count + 1`。
  - **`POST /api/v1/public/shares/{share_code}/verify`**：
    - 入参 `{ password: str }`，校验 `verify_password(password, row["password_hash"])`；错误抛出 `401 E-1003`（`"访问密码错误"`）；通过签发 12 小时有效的只读分享 JWT（`{"sub": "share", "aud": "share", "share_code": share_code, "exp": ...}`），前端存入 `sessionStorage` 并随 `X-Share-Token` 重试读取内容。

### 3.3 公开阅读前端 (`frontend/js/pages/share.js` & `router.js`)
- `router.js`：将 `"share"` 加入免登录白名单（`!authed && route !== "login" && route !== "share"` 才跳转 `#/login`），且 `showShell = authed && route !== "login" && route !== "share"`；`window.location.hash` 为 `#/share/<share_code>` 时渲染居中精致阅读卡片（支持当前浅/深主题切换、代码高亮与 Markdown 安全渲染 `renderSafeMarkdown`；如设密则先显示密码解锁框）。
- `notes.js`、`knowledge.js`、`reports.js` 详情栏新增 `🔗 分享` 按钮（打开分享创建弹窗，可设有效期与可选密码，生成后一键复制完整 `origin + "/#/share/" + share_code` 链接）。
- `settings.js` 新增「🔗 分享链接管理」列表（查看访问次数、状态并一键吊销）。

---

## 4. 模块三：定时自动 ZIP 备份与轮转留存

### 4.1 本地归档目录与文件名校验 (`BackupService`)
- 本地归档目录：`self.settings.data_path / "backups"`（确保写入 `WORKLOG_DATA_DIR/backups/`，排除在 `worklog/` 业务源目录外避免污染业务 Markdown 与 WebDAV 镜像）。
- 归档文件名校验正则：`^worklog-backup-[A-Za-z0-9_-]+\.zip$`，配合 `safe_join` 严格阻断任意路径穿越。
- 新增 `BackupService` 方法：
  - `create_local_backup(max_keep: int | None = None) -> dict`: 生成最新 ZIP（复用 `export_zip()`），原子写入 `data/backups/worklog-backup-<YYYYMMDD-HHMMSS>.zip`（同名附加秒/微后缀防冲突），若指定 `max_keep >= 1` 则按文件名/修改时间倒序保留最新 `max_keep` 份，删除超出旧文件并返回 `{ filename, size_bytes, created_at, pruned }`。
  - `list_local_backups() -> list[dict]`: 返回按修改时间倒序的 `{ filename, size_bytes, created_at }` 列表。
  - `read_local_backup(filename: str) -> bytes`: 校验文件名与路径后读取字节流。
  - `delete_local_backup(filename: str) -> None`: 删除指定归档。
  - `restore_local_backup(filename: str) -> dict`: 读取对应本地 ZIP 调用既有 `import_zip(data)` 恢复业务文件并自动执行 16 步 SQLite 重建。
  - `get_backup_schedule()` / `update_backup_schedule(...)` / `run_scheduled_backup(now_override: datetime | None = None)`:
    - 规则存 `app_config`：`auto_backup_enabled`（默认 `False`）、`auto_backup_time`（`HH:MM`，默认 `"03:00"`）、`auto_backup_keep`（1..90，默认 `7`）、`last_auto_backup_date`。
    - 在 `main.py` 现有 30 秒异步调度协程中复用调用 `BackupService(db, settings).run_scheduled_backup()`，每日命中时刻幂等生成 1 份快照并按 `auto_backup_keep` 轮转清理。

### 4.2 备份归档接口 (`routers/backup.py`) & UI (`settings.js`)
- 新增路由（均继承 `require_auth`）：
  - `GET /api/v1/backup/schedule` & `PUT /api/v1/backup/schedule`
  - `GET /api/v1/backup/archives`
  - `POST /api/v1/backup/archives`（`201`，立即创建服务器本地备份并按当前 `auto_backup_keep` 留存轮转）
  - `GET /api/v1/backup/archives/{filename}/download`
  - `POST /api/v1/backup/archives/{filename}/restore`
  - `DELETE /api/v1/backup/archives/{filename}`
- `settings.js` 的「💾 数据备份与恢复」卡片内集成：定时自动备份开关/时间/保留份数保存、立即服务器本地备份、历史归档列表（大小、时间、下载、恢复二次确认、删除）。

---

## 5. 测试与验证策略

1. **后端自动化测试 (`tests/test_subproject_d.py`)**：
   - **WebDAV 双向与 Diff 测试**：模拟 WebDAV HTTP (`PROPFIND` XML + `GET`) 测试 `remote-preview` 与 `pull-merge`（仅远端新增拉取、内容一致不变、基线未改安全更新、双方独立修改生成 `.conflict-<ts>` 保留原文件且自动重建索引）；测试 `GET /sync/conflicts/diff` 输出 `equal`/`add`/`del` 行结构与二进制保护；测试 `resolve_conflict` 采纳冲突副本更新索引。
   - **只读分享测试**：创建 `record`/`knowledge`/`report` 分享链接；验证无密码公开获取并累计 `view_count`、剥离私有内部字段；验证有密码链接未解锁不返回正文、错密 `401 E-1003`、正确密码解锁签发范围 JWT 可读；验证吊销/过期/原实体软删后返回 `404`；验证 `share_links` 经历 16 步 `rebuild_index()` 完整留存。
   - **自动备份与留存轮转测试**：测试 `create_local_backup` + `max_keep=2` 自动淘汰最旧备份；测试归档下载/删除/路径穿越阻断 (`400`/`403`)/从历史归档 `restore` 恢复被误删文件；测试 `run_scheduled_backup(now_override=...)` 同日幂等性与配置持久化。
2. **全量验证与实容器联调**：
   - 运行 `node --check` 与全量 `pytest tests/ -v`。
   - 重建 Docker `backend`，结合本地运行中的 `worklog-webdav`（`:8081`）实际验证远端差异预览、双向拉取合并、冲突 Diff、匿名 `#/share/<code >` 阅读解锁与服务器本地 ZIP 定时备份归档闭环。
