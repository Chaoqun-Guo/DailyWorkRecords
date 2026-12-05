# 单租户上线前全量功能与闭环验收报告

- **验收日期**：2026-12-02 08:58（`Asia/Shanghai`）
- **部署环境**：Docker Compose（`worklog-backend` `:8080` Up 23h healthy、`worklog-webdav` `:8081` Up 26h、`worklog-sync` `:ro` 重建运行正常，三服务均配置 `restart: unless-stopped`）
- **验收结论**：**通过（PASS，可投入单租户正式运行）**

---

## 一、本轮跨夜自检发现并彻底修复的隐患

1. **修复通用 WebDAV 下“同字节长度修改”被 `rclone sync` 静默跳过的问题**
   - **现象**：用户修改工作记录 `8262db0a-0f07-4e87-a401-81a7698036c2.md`（调整标签顺序与更新时间后文件仍为 `852` 字节，本地时间 `08:44:00`，WebDAV 远端时间 `08:28:32`）后，[sync.sh](../../sync/sync.sh) 原 `rclone sync` 在通用 WebDAV（`vendor = other`）下仅对比字节长度 `Sizes identical` 而跳过上传，导致拉取合并（`pull-merge`）时产生 3 个冗余冲突副本。
   - **修复**：在 [sync.sh](../../sync/sync.sh#L52-L53) 增加 `--use-server-modtime --update` 参数，使本地更新时间戳较新的同长度文件可被准确识别并推送至 WebDAV；在 [test_integration_and_regression.py](../../tests/test_integration_and_regression.py#L211-L212) 增加对应回归断言，已重建重启 `worklog-sync` 并清理全部 3 个冗余冲突文件，实机重跑 `pull-merge` 与 `remote-preview` 均收敛归零（`conflicted=0`、`conflicts=0`）。

---

## 二、最后一次修改后的全量验收结果

| 测试维度 | 执行命令 | 实测结果 | 耗时 |
| --- | --- | --- | --- |
| **前端 JS 语法检查** | `find frontend/js -name '*.js' -exec node --check {} +` | 退出码 `0` | — |
| **单元测试 (`unit`)** | `.venv/bin/pytest tests/ -m "unit" -q` | **50 passed** | `4.82s` |
| **接口测试 (`api`)** | `.venv/bin/pytest tests/ -m "api" -q` | **75 passed** | `11.55s` |
| **集成测试 (`integration`)** | `.venv/bin/pytest tests/ -m "integration" -q` | **87 passed** | `12.63s` |
| **冒烟测试 (`smoke`)** | `.venv/bin/pytest tests/ -m "smoke" -q` | **10 passed** | `1.85s` |
| **回归测试 (`regression`)** | `.venv/bin/pytest tests/ -m "regression" -q` | **39 passed** | `7.75s` |
| **系统测试 (`system`)** | `.venv/bin/pytest tests/ -m "system" -q` | **3 passed** | `5.98s` |
| **端到端测试 (`e2e`)** | `.venv/bin/pytest tests/ -m "e2e" -q` | **1 passed** | `5.75s` |
| **全量统一执行** | `.venv/bin/pytest tests/ -v` | **110 passed, 14 warnings**（0 failed, 0 skipped） | `20.04s` |

---

## 三、实机运行状态与生产上线前建议

1. **当前实机数据与同步一致性（测试后复核）**
   - `GET /api/v1/system/health`：`healthy`
   - `GET /api/v1/system/integrity-check`：`is_consistent: true`（`total_md_files: 16`，缺失文件 `0`、未建索引 `0`、断链 `0`、Frontmatter 损坏 `0`）
   - `GET /api/v1/sync/conflicts`：`0` 个冲突文件
   - `GET /api/v1/sync/remote-preview`：`remote_only=0`、`remote_newer=0`、`local_only=0`、`conflicts_potential=0`
2. **正式运行前建议操作**
   - **替换默认 `WEBDAV_PASS`**：安全检查显示 `.env` 中 `WORKLOG_ADMIN_PASSWORD` 与 `WORKLOG_SECRET_KEY`（≥32位）已非默认值，但 `WEBDAV_PASS` 仍为初始默认值，建议在 `.env` 中修改为高强度密码后重启 `webdav` / `sync` / `backend`。
   - **按需清理演示测试数据**：此前保留供你浏览检查的示例项目/日志/分享/Token/快照目前仍完整留存在库中，正式启程前如需清理，可按本地临时演示清单 `demo_seed_manifest.json` 精确删除（完整保留你原有个人任务及数据）。
   - **公网暴露加固**：若通过公网访问，请在 `:8080` 前配置 Nginx / Caddy 反代以启用 HTTPS 与登录接口防爆破限流。

*(注：前端交互层已覆盖语法检查、Node ESM 纯函数单测及静态控件 Smoke 断言，当前环境未安装无头浏览器故未执行真实浏览器 DOM 点击；飞书/钉钉/SMTP 推送投递在测试中通过 Mock 校验，未向外部真实账号发信。)*
