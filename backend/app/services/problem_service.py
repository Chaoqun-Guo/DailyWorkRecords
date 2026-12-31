"""Business logic for Problem tracking and knowledge resolution."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.services.project_activity import changed
from app.services.file_batch import check_project_links, mutation, validate_links
from app.services.inbox_links import source_detail
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.wikilink_repo import WikilinkRepo
from app.schemas.problem import ProblemCreate, ProblemUpdate
from app.services.llm_service import LLMService, parse_json_object
from app.utils.markdown_utils import build_problem_body, extract_problem_sections
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.problems")

_BULLET_PREFIX_RE = re.compile(r"^(?:[-*•]+|\d+[.)、])\s*")


def _clean_str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if item is not None and str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _format_suggest_summary(root_cause_suggestions: list[str], action_items: list[str]) -> str:
    rc_lines = "\n".join(f"- {item}" for item in root_cause_suggestions) or "- 暂无"
    act_lines = "\n".join(f"- {item}" for item in action_items) or "- 暂无"
    return f"### 可能根因假设\n\n{rc_lines}\n\n### 推荐行动项\n\n{act_lines}"


def _extract_suggestions_from_text(text: str) -> tuple[list[str], list[str]]:
    """Fallback parser when an available LLM response is plain text instead of JSON."""
    root_causes: list[str] = []
    actions: list[str] = []
    bucket = "action"
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(kw in line for kw in ("根因", "原因假设", "可能原因")):
            bucket = "root"
            if line.startswith("#") or line.endswith((":", "：")):
                continue
        elif any(kw in line for kw in ("行动", "建议", "排查步骤", "下一步")):
            bucket = "action"
            if line.startswith("#") or line.endswith((":", "：")):
                continue
        cleaned = _BULLET_PREFIX_RE.sub("", line).strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        if bucket == "root":
            root_causes.append(cleaned)
        else:
            actions.append(cleaned)

    if not root_causes and not actions and (text or "").strip():
        actions = [text.strip()]
    return root_causes, actions


def _build_offline_checklist(
    row: dict[str, Any],
    phenomenon: str,
    related_recs: list[dict[str, Any]],
    hist_problems: list[dict[str, Any]],
) -> tuple[list[str], list[str]]:
    severity = (row.get("severity") or "medium").lower()
    root_causes: list[str] = []
    actions: list[str] = []

    if severity in ("critical", "high"):
        root_causes.append("高优先级异常通常与近期变更、核心资源池耗尽（连接/线程/内存）或上游突发流量有关。")
        actions.append("【紧急止损】先确认影响范围并准备降级/回滚预案，优先恢复核心业务可用性。")
    else:
        root_causes.append("可能存在边界输入未校验、配置参数不一致或局部依赖响应退化。")

    if phenomenon:
        root_causes.append(f"围绕当前现象（{phenomenon[:80]}）排查对应模块的状态流转、异常日志与超时配置。")
    else:
        root_causes.append("补充完整问题现象与触发条件描述，以缩小根因排查范围。")

    if hist_problems:
        titles = "、".join(f"「{p['title']}」" for p in hist_problems[:2])
        root_causes.append(f"参考同项目历史已解决问题 {titles}，核查是否存在复发或共性配置缺陷。")

    actions.append("【复现与日志验证】收集触发时间窗内的错误堆栈、请求参数与系统指标，确认最小复现路径。")
    if related_recs:
        actions.append(
            f"【关联记录交叉核对】结合已关联的 {len(related_recs)} 条工作记录（如「{related_recs[0].get('title') or related_recs[0]['id'][:8]}」）核对时间线与现场上下文。"
        )
    else:
        actions.append("【关联记录交叉核对】检索并关联问题发生前后的部署、变更或排障记录，补齐上下文线索。")
    actions.append("【修复后验证】完成修复或配置调整后执行回归测试与指标观察，并在问题单中沉淀最终根因与解决方案。")
    return root_causes, actions


class ProblemService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def _frontmatter(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": "problem",
            "title": row["title"],
            "status": row["status"],
            "severity": row["severity"],
            "project_id": row.get("project_id") or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "resolved_at": row.get("resolved_at") or "",
        }

    def create_problem(self, req: ProblemCreate) -> dict[str, Any]:
        with mutation(self, "problem.create_problem") as batch:
            with batch.transaction() as conn:
                created = self.stage_create(batch, conn, req)
            return created

    def stage_create(self, batch, conn, req: ProblemCreate, *, source_record_id=None):
        """Stage the file and indexes in the caller's transaction."""
        pid = str(uuid.uuid4())
        ts = now_iso(self.settings.tz)
        file_path = f"problems/{pid}.md"
        resolved_at = ts if req.status == "resolved" else None
        row = {
            "id": pid,
            "title": req.title.strip(),
            "phenomenon": req.phenomenon,
            "root_cause": req.root_cause,
            "solution": req.solution,
            "status": req.status,
            "project_id": req.project_id or None,
            "severity": req.severity,
            "created_at": ts,
            "updated_at": ts,
            "resolved_at": resolved_at,
            "file_path": file_path,
        }
        body = build_problem_body(req.phenomenon, req.root_cause, req.solution)
        meta = self._frontmatter(row)
        if source_record_id:
            meta["source_record_id"] = source_record_id
        batch.entity(file_path, meta, body)
        validate_links(conn, row)
        ProblemRepo.insert(conn, row)
        ProblemRepo.sync_fts(conn, pid, row["title"], req.phenomenon, req.root_cause, req.solution)
        WikilinkRepo.sync_links(conn, "problem", pid, body, ts)
        saved = ProblemRepo.get_by_id(conn, pid)
        return {**(saved or row), "is_deleted": False, "content": body}

    def _read_problem_sections(self, row: dict[str, Any]) -> tuple[dict, str, dict[str, str]]:
        try:
            meta, body = self.md.read_entity(row["file_path"])
            return meta, body, extract_problem_sections(body)
        except AppError:
            return {}, "", {
                "phenomenon": row["phenomenon"],
                "root_cause": row["root_cause"],
                "solution": row["solution"],
            }

    def get_problem(self, problem_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = ProblemRepo.get_by_id(conn, problem_id)
            if not row:
                raise AppError("E-2001", "问题记录不存在", status_code=404, detail=problem_id)
            recs, _ = RecordRepo.list_records(conn, problem_id=problem_id, page=1, page_size=50)
            backlinks = WikilinkRepo.get_backlinks(conn, "problem", problem_id, row["title"])
        meta, body, secs = self._read_problem_sections(row)
        return {
            **source_detail(self.db, meta),
            **row,
            **secs,
            "is_deleted": bool(row.get("is_deleted", 0)),
            "content": body,
            "related_records": recs,
            "backlinks": backlinks,
        }

    def list_problems(
        self,
        status: str | None = None,
        severity: str | None = None,
        project_id: str | None = None,
        q: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        sort: str = "-updated_at",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        with self.db.read_conn() as conn:
            rows, total = ProblemRepo.list_problems(
                conn,
                status=status,
                severity=severity,
                project_id=project_id,
                q=q,
                start_date=start_date,
                end_date=end_date,
                sort=sort,
                page=page,
                page_size=page_size,
            )
        return [{**r, "is_deleted": bool(r.get("is_deleted", 0))} for r in rows], total

    def update_problem(self, problem_id: str, req: ProblemUpdate) -> dict[str, Any]:
        return self.update_problem_with_previous(problem_id, req)[0]

    def update_problem_with_previous(self, problem_id: str, req: ProblemUpdate) -> tuple[dict[str, Any], str]:
        with mutation(self, "problem.update") as batch:
            return self._update_problem(batch, problem_id, req)

    def _update_problem(self, batch, problem_id, req):
        with self.db.read_conn() as conn:
            existing = ProblemRepo.get_by_id(conn, problem_id)
        if not existing:
            raise AppError("E-2001", "问题记录不存在", status_code=404, detail=problem_id)

        ts = now_iso(self.settings.tz)
        new_status = req.status if req.status is not None else existing["status"]
        resolved_at = existing.get("resolved_at")
        if new_status == "resolved" and existing["status"] != "resolved":
            resolved_at = ts
        elif new_status != "resolved":
            resolved_at = None

        norm_proj_id = (req.project_id.strip() or None) if req.project_id is not None else existing["project_id"]
        updated = {
            **existing,
            "title": req.title.strip() if req.title is not None else existing["title"],
            "phenomenon": req.phenomenon if req.phenomenon is not None else existing["phenomenon"],
            "root_cause": req.root_cause if req.root_cause is not None else existing["root_cause"],
            "solution": req.solution if req.solution is not None else existing["solution"],
            "status": new_status,
            "severity": req.severity if req.severity is not None else existing["severity"],
            "project_id": norm_proj_id,
            "resolved_at": resolved_at,
            "updated_at": ts,
        }
        body = build_problem_body(updated["phenomenon"], updated["root_cause"], updated["solution"])
        old_meta, _ = self.md.read_entity(existing["file_path"])
        batch.entity(existing["file_path"], {**old_meta, **self._frontmatter(updated)}, body)
        with batch.transaction() as conn:
            validate_links(conn, updated, existing)
            check_project_links(conn, updated, existing, req.confirm_cross_project, target="problem")
            ProblemRepo.update(conn, problem_id, updated)
            changed(conn, "problem", existing, updated)
            ProblemRepo.sync_fts(
                conn,
                problem_id,
                updated["title"],
                updated["phenomenon"],
                updated["root_cause"],
                updated["solution"],
            )
            WikilinkRepo.sync_links(conn, "problem", problem_id, body, ts)
        return self.get_problem(problem_id), existing["status"]

    def change_status(self, problem_id: str, status: str) -> dict[str, Any]:
        return self.update_problem(problem_id, ProblemUpdate(status=status))  # type: ignore[arg-type]

    def get_related_records(self, problem_id: str) -> tuple[list[dict[str, Any]], int]:
        with self.db.read_conn() as conn:
            if not ProblemRepo.get_by_id(conn, problem_id):
                raise AppError("E-2001", "问题记录不存在", status_code=404)
            return RecordRepo.list_records(conn, problem_id=problem_id, page=1, page_size=100)

    def soft_delete(self, problem_id: str) -> None:
        with mutation(self, "problem.soft_delete") as batch:
            with self.db.read_conn() as conn:
                existing = ProblemRepo.get_by_id(conn, problem_id)
            if not existing:
                raise AppError("E-2001", "问题记录不存在", status_code=404)
            ts = now_iso(self.settings.tz)
            trash_path = batch.move_to_trash(existing["file_path"], "problems", problem_id)
            with batch.transaction() as conn:
                ProblemRepo.mark_deleted(conn, problem_id, ts, trash_path)

    def ai_suggest(self, problem_id: str) -> dict[str, Any]:
        """Generate root-cause hypotheses and action recommendations for a problem."""
        with self.db.read_conn() as conn:
            row = ProblemRepo.get_by_id(conn, problem_id)
            if not row:
                raise AppError("E-2001", "问题记录不存在", status_code=404, detail=problem_id)
            related_recs, _ = RecordRepo.list_records(
                conn, problem_id=problem_id, page=1, page_size=5
            )
            hist_problems: list[dict[str, Any]] = []
            if row.get("project_id"):
                resolved_rows, _ = ProblemRepo.list_problems(
                    conn,
                    status="resolved",
                    project_id=row["project_id"],
                    page=1,
                    page_size=5,
                )
                hist_problems = [p for p in resolved_rows if p["id"] != problem_id][:3]

        _, _, secs = self._read_problem_sections(row)
        phenomenon = secs.get("phenomenon") or row.get("phenomenon") or ""
        root_cause = secs.get("root_cause") or row.get("root_cause") or ""
        solution = secs.get("solution") or row.get("solution") or ""

        rec_blocks: list[str] = []
        for rec in related_recs:
            try:
                _, rec_body = self.md.read_entity(rec["file_path"])
                excerpt = rec_body.strip()[:300]
            except AppError:
                excerpt = ""
            rec_title = rec.get("title") or rec["id"][:8]
            rec_blocks.append(f"- [{rec.get('record_date', '')}] {rec_title}：{excerpt or '（无正文摘要）'}")

        hist_blocks: list[str] = []
        for hp in hist_problems:
            _, _, hp_secs = self._read_problem_sections(hp)
            hp_rc = hp_secs.get("root_cause") or hp.get("root_cause") or "未填写"
            hp_sol = hp_secs.get("solution") or hp.get("solution") or "未填写"
            hist_blocks.append(f"- {hp['title']} | 根因：{hp_rc[:150]} | 方案：{hp_sol[:150]}")

        system_prompt = (
            "你是资深研发排障助手。请结合当前问题现象、关联工作记录及同项目历史已解决问题，"
            "给出客观务实的根因假设与可执行的排查行动建议。\n"
            "必须严格输出如下 JSON 对象，不要包含无关前后缀：\n"
            '{"root_cause_suggestions": ["根因假设1", "根因假设2"], "action_items": ["行动项1", "行动项2"]}'
        )
        user_prompt = (
            f"问题标题：{row['title']}\n"
            f"严重程度：{row['severity']} | 当前状态：{row['status']}\n"
            f"问题现象：\n{phenomenon or '（未填写）'}\n\n"
            f"已有原因分析：{root_cause or '（暂未分析）'}\n"
            f"已有解决方案：{solution or '（暂未填写）'}\n\n"
            "关联工作记录：\n" + ("\n".join(rec_blocks) if rec_blocks else "- 暂无关联记录") + "\n\n"
            "同项目历史已解决参考问题：\n" + ("\n".join(hist_blocks) if hist_blocks else "- 暂无历史参考")
        )

        chat_res = LLMService(self.settings).chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt[:6000]},
            ],
            temperature=0.3,
            timeout=30.0,
        )

        if not chat_res["available"] or chat_res["content"] is None:
            rc_list, act_list = _build_offline_checklist(row, phenomenon, related_recs, hist_problems)
            return {
                "available": False,
                "problem_id": problem_id,
                "root_cause_suggestions": rc_list,
                "action_items": act_list,
                "summary_markdown": _format_suggest_summary(rc_list, act_list),
                "message": chat_res["message"],
            }

        parsed = parse_json_object(chat_res["content"])
        rc_list = _clean_str_list(parsed.get("root_cause_suggestions")) if parsed else []
        act_list = _clean_str_list(parsed.get("action_items")) if parsed else []
        if not rc_list and not act_list:
            rc_list, act_list = _extract_suggestions_from_text(chat_res["content"])

        return {
            "available": True,
            "problem_id": problem_id,
            "root_cause_suggestions": rc_list,
            "action_items": act_list,
            "summary_markdown": _format_suggest_summary(rc_list, act_list),
            "message": "ok",
        }
