# 全栈系统与插件生态验收测试报告

- **验收日期**：2026-12-04（`Asia/Shanghai`）
- **部署环境**：Docker Compose（`worklog-backend` `:8080`）+ 本地 `.venv` Python 3.15.2 测试套件 + 无头 Chrome CDP 实机交互验证
- **验收结论**：**通过（PASS）**

---

## 一、本阶段新增验证覆盖范围（相对 2026-12-02 报告）

1. **微内核插件平台与 18 个官方插件全覆盖**：
   - 验证插件清单扫描、权限隔离（`E-1003`）、停用拦截（`E-4004`）、加密设置、`data/plugins/` 隔离存储、后台调度中心、ZIP 热安装与卸载、以及全部 18 个内置插件端到端闭环。
   - 验证宿主机脚手架 [new_plugin.py](../../scripts/new_plugin.py) 与内置 `plugin-scaffold` 生成包可合法通过校验与测试。
2. **自定义工作台与指针拖拽排序**：
   - 验证「求职进程管理（`job-tracker`）」全生命周期与看板拖拽流转。
   - 验证左侧边栏扩展插件与设置页插件列表基于 `Pointer Events` 的实时鼠标拖拽排序与恢复默认（`/api/v1/plugins/order`）。
   - 验证首页概览「🧩 自定义模块」全量纳管 **23 个模块（5 核心 + 18 插件挂件）**：包括 `defaultHidden: true` 策略、逐个/全量勾选展示与拖拽排列顺序、清空重渲染及重置恢复默认（`/api/v1/dashboard/layout`）。
3. **无头 Chrome 真实浏览器 DOM 与事件验证（补齐此前报告未覆部分）**：
   - 使用实际 `MouseEvent`（`mousePressed` → `mouseMoved` → `mouseReleased`）驱动拖拽，覆盖登录后深链接回跳、侧栏路由渲染、自定义模块弹窗、实体详情页动作注入（记录/知识/问题/报告/项目）、设置页配置与调度弹窗，确认全程零 JS 运行时异常、零控制台错误、零 HTTP `>= 400` 响应。

---

## 二、测试结果汇总

| 测试批次 | 执行命令 | 实测结果 | 备注 |
| --- | --- | --- | --- |
| **离线全量套件（含 JS 语法、单元、API、集成、冒烟、回归）** | `.venv/bin/pytest tests/ -m "not system and not e2e" -v` | **153 passed**（10 个 `system/e2e` 用例按 marker 排除） | 含全部前后端及 18 个插件 JS 的 `node --check` 逐文件校验 |
| **在线系统与业务端到端测试（真实容器 `:8080`）** | `.venv/bin/pytest tests/test_system_e2e_live.py -v` | **10 passed** | 覆盖完整业务闭环、WebDAV 双向合并、18 个插件、`job-tracker`、ZIP 热插拔等 |
| **无头 Chrome CDP 端到端 UI 交互验收** | `.venv/bin/python .../verify_browser_ui.py` | **退出码 0（全项通过）** | `Runtime exceptions: []`、`Console errors: []`、`HTTP >=400 errors: []` |
| **合并覆盖总计** | 离线 153 + 在线 10 + 浏览器实测 | **163 / 163 用例通过 + 浏览器零报错** | — |

---

## 三、测试后系统洁净度复核

- `GET /api/v1/dashboard/layout`：`{'order': [], 'hidden': []}`（恢复洁净默认状态）
- `GET /api/v1/system/integrity-check`：`is_consistent: True`，`total_md_files: 0`，`missing_files_in_disk: []`，`unindexed_files_in_disk: []`，`broken_relations: []`，`corrupted_frontmatter: []`
