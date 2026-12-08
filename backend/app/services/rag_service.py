"""Personal Knowledge RAG Q&A service grounded in local Markdown files."""

from __future__ import annotations

import html
import re
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.report_repo import ReportRepo
from app.repositories.search_repo import SearchRepo
from app.repositories.task_repo import TaskRepo
from app.schemas.knowledge import RagAskRequest
from app.services.llm_service import LLMService
from app.services.vector_search_service import VectorSearchService

VALID_ENTITY_TYPES = frozenset({"record", "task", "problem", "knowledge", "report"})

CONVERSATIONAL_STOP_WORDS = (
    "为什么",
    "怎么样",
    "怎么办",
    "是什么",
    "有哪些",
    "有没有",
    "请问",
    "如何",
    "怎么",
    "什么",
    "一下",
    "关于",
    "我的",
    "可以",
    "哪些",
    "多少",
    "哪里",
    "在哪",
    "是否",
)
CONVERSATIONAL_STOP_SET = frozenset(CONVERSATIONAL_STOP_WORDS)

ENTITY_REPOS: dict[str, Any] = {
    "record": RecordRepo,
    "task": TaskRepo,
    "problem": ProblemRepo,
    "knowledge": KnowledgeRepo,
    "report": ReportRepo,
}

MAX_KEYWORDS = 6
MAX_DOC_CHARS = 900
MAX_CONTEXT_CHARS = 5500
MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 1000
MAX_SNIPPET_CHARS = 220

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,}")
_STOP_SPLIT_RE = re.compile(
    "|".join(re.escape(w) for w in sorted(CONVERSATIONAL_STOP_WORDS, key=len, reverse=True))
)


def _strip_html(text: str) -> str:
    unescaped = html.unescape(text or "")
    return " ".join(_HTML_TAG_RE.sub("", unescaped).split())


def _extract_keywords(question: str) -> list[str]:
    """Extract up to 6 deduplicated ASCII words and CJK terms >= 2 chars."""
    cleaned = _STOP_SPLIT_RE.sub(" ", (question or "").strip())
    raw_tokens = _TOKEN_RE.findall(cleaned)

    terms: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        key = tok.lower()
        if len(tok) < 2 or tok in CONVERSATIONAL_STOP_SET or key in seen:
            return
        seen.add(key)
        terms.append(tok)

    for tok in raw_tokens:
        _add(tok)
        if len(terms) >= MAX_KEYWORDS:
            return terms[:MAX_KEYWORDS]

    # Add 2-char CJK sub-terms for long CJK phrases when space remains
    for tok in raw_tokens:
        if len(terms) >= MAX_KEYWORDS:
            break
        if len(tok) >= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", tok):
            for i in range(len(tok) - 1):
                _add(tok[i : i + 2])
                if len(terms) >= MAX_KEYWORDS:
                    break

    return terms[:MAX_KEYWORDS]


def _parse_type_set(types: str | None) -> set[str] | None:
    if not types:
        return None
    parsed = {t.strip() for t in types.split(",") if t.strip()}
    if not parsed:
        return None
    invalid = parsed - VALID_ENTITY_TYPES
    if invalid:
        raise AppError(
            "E-3001",
            f"不支持的检索类型: {', '.join(sorted(invalid))}",
            status_code=400,
        )
    return parsed


class RagService:
    """Retrieve relevant local Markdown documents and answer grounded questions."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path)

    def _retrieve_ranked_hits(
        self,
        question: str,
        type_set: set[str] | None,
        project_id: str | None,
        top_k: int,
    ) -> list[dict[str, Any]]:
        scored: dict[tuple[str, str], dict[str, Any]] = {}

        def _merge(hits: list[dict[str, Any]], weight: int) -> None:
            for hit in hits:
                key = (hit["entity_type"], hit["id"])
                entry = scored.get(key)
                if entry is None:
                    scored[key] = {
                        "hit": hit,
                        "score": weight,
                        "updated_at": hit.get("updated_at") or "",
                    }
                else:
                    entry["score"] += weight

        with self.db.read_conn() as conn:
            full_hits = SearchRepo.search_all(
                conn,
                query=question,
                types=type_set,
                project_id=project_id,
            )
            _merge(full_hits, weight=5)

            if len(scored) < top_k:
                for kw in _extract_keywords(question):
                    kw_hits = SearchRepo.search_all(
                        conn,
                        query=kw,
                        types=type_set,
                        project_id=project_id,
                    )
                    _merge(kw_hits, weight=2)

        if len(scored) < top_k:
            sem_hits = VectorSearchService(self.db).search_semantic(
                question,
                types=type_set,
                project_id=project_id,
                min_similarity=0.08,
                limit=top_k,
            )
            _merge(sem_hits, weight=2)

        ranked = sorted(
            scored.values(),
            key=lambda item: (item["score"], item["updated_at"]),
            reverse=True,
        )
        return [item["hit"] for item in ranked[:top_k]]

    def _load_contexts(self, hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
        contexts: list[dict[str, Any]] = []
        total_chars = 0

        with self.db.read_conn() as conn:
            for hit in hits:
                if total_chars >= MAX_CONTEXT_CHARS:
                    break
                entity_type = hit["entity_type"]
                entity_id = hit["id"]
                repo = ENTITY_REPOS.get(entity_type)
                if repo is None:
                    continue

                row = repo.get_by_id(conn, entity_id)
                if not row or not row.get("file_path"):
                    continue

                fallback_snippet = _strip_html(hit.get("snippet") or "")
                try:
                    _, body = self.md.read_entity(row["file_path"])
                    raw_text = (body or "").strip() or fallback_snippet
                except (AppError, OSError):
                    raw_text = fallback_snippet

                excerpt = raw_text[:MAX_DOC_CHARS]
                if not excerpt:
                    continue

                remaining = MAX_CONTEXT_CHARS - total_chars
                if len(excerpt) > remaining:
                    if remaining < 80:
                        break
                    excerpt = excerpt[:remaining]

                total_chars += len(excerpt)
                idx = len(contexts) + 1
                clean_snippet = " ".join(excerpt.split())
                if len(clean_snippet) > MAX_SNIPPET_CHARS:
                    clean_snippet = clean_snippet[:MAX_SNIPPET_CHARS] + "..."

                citation = {
                    "index": idx,
                    "entity_type": entity_type,
                    "id": entity_id,
                    "title": hit.get("title") or row.get("title") or entity_id,
                    "date": hit.get("date") or "",
                    "project_id": hit.get("project_id"),
                    "snippet": clean_snippet,
                }
                contexts.append({"citation": citation, "excerpt": excerpt})

        return contexts

    @staticmethod
    def _build_messages(
        req: RagAskRequest, contexts: list[dict[str, Any]]
    ) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    "你是个人工作记录与知识库问答助手。"
                    "请严格基于下面提供的本地资料片段 [1]..[N] 回答用户问题，"
                    "并在关键结论处使用 [编号] 内联标注引用来源。"
                    "严禁编造本地资料中未提及的事实；若资料不足以完整回答，请如实指出。"
                ),
            }
        ]
        for msg in req.history[-MAX_HISTORY_MESSAGES:]:
            messages.append({"role": msg.role, "content": msg.content[:MAX_HISTORY_CHARS]})

        blocks = []
        for item in contexts:
            c = item["citation"]
            header = f"[{c['index']}] ({c['entity_type']} | {c['title']} | {c['date']})"
            blocks.append(f"{header}\n{item['excerpt']}")

        user_prompt = "\n\n".join(blocks) + f"\n\n用户问题：{req.question.strip()}"
        messages.append({"role": "user", "content": user_prompt})
        return messages

    @staticmethod
    def _build_offline_answer(
        contexts: list[dict[str, Any]], reason: str
    ) -> str:
        lines = [
            f"当前未启用外部大模型（{reason}），已为您检索到以下 {len(contexts)} 条本地相关资料：",
            "",
        ]
        for item in contexts:
            c = item["citation"]
            preview = " ".join(item["excerpt"].split())
            if len(preview) > 280:
                preview = preview[:280] + "..."
            lines.append(f"- **[{c['index']}] {c['title']}** (`{c['entity_type']}` · {c['date']})")
            lines.append(f"  > {preview}")
        return "\n".join(lines)

    def ask(self, req: RagAskRequest) -> dict[str, Any]:
        """Answer a user question grounded in retrieved local Markdown documents."""
        if self.db.rebuilding:
            raise AppError("E-5003", "索引重建中，请稍后重试", status_code=503)

        question = req.question.strip()
        type_set = _parse_type_set(req.types)
        llm = LLMService(self.settings)

        hits = self._retrieve_ranked_hits(
            question=question,
            type_set=type_set,
            project_id=req.project_id,
            top_k=req.top_k,
        )
        contexts = self._load_contexts(hits)
        citations = [item["citation"] for item in contexts]

        if not citations:
            return {
                "available": llm.is_configured(),
                "answer": "未检索到与问题相关的本地工作记录或知识文档，请尝试换一组关键词或调整筛选范围。",
                "citations": [],
                "message": "未命中本地资料",
            }

        messages = self._build_messages(req, contexts)
        chat_res = llm.chat(messages, temperature=0.3, timeout=30.0)
        if chat_res["available"] and chat_res["content"] is not None:
            return {
                "available": True,
                "answer": chat_res["content"],
                "citations": citations,
                "message": "ok",
            }

        return {
            "available": False,
            "answer": self._build_offline_answer(contexts, chat_res["message"]),
            "citations": citations,
            "message": chat_res["message"],
        }
