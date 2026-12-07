"""Problem Pattern Miner plugin backend: keyword extraction, clustering, and SOP drafting."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.knowledge import KnowledgeCreate

_ALNUM_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{1,31}")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_EN_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "have", "has", "had",
    "are", "was", "were", "not", "but", "can", "will", "all", "use", "used",
    "using", "into", "when", "where", "what", "which", "who", "how", "why",
    "one", "two", "out", "off", "set", "get", "put", "post", "run", "true",
    "false", "none", "error", "issue", "problem", "failed", "failure", "bug",
    "check", "fix", "fixed", "info", "warn", "debug", "test", "case", "data",
    "item", "list", "status", "result", "value", "type", "name", "file", "line",
}

_CN_STOPWORDS = {
    "问题", "异常", "报错", "失败", "错误", "无法", "没有", "出现", "导致",
    "进行", "处理", "需要", "可以", "因为", "所以", "已经", "通过", "使用",
    "相关", "系统", "服务", "情况", "时候", "检查", "发现", "确认", "解决",
    "方案", "原因", "根因", "现象", "我们", "一个", "这个", "那个", "以及",
    "或者", "如果", "但是", "由于", "目前", "暂时", "可能", "建议", "如下",
    "之后", "之前", "发生", "部分", "主要", "存在", "查看", "排查", "定位",
    "修复", "增加", "减少", "修改", "调整", "重新", "开始", "结束", "返回",
    "信息", "内容", "状态", "记录", "时间", "操作", "环境", "版本", "默认",
    "支持", "包含", "对应", "以下", "以上", "其他", "其中", "同时", "再次",
}

_CN_EDGE_PARTICLES = set("的了在是和与及或被把将从对向于着过也都太很更最不没为给让使这那此该每各某其之而但并且虽")

_SEVERITY_RANK = {
    "critical": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
}


class DraftSopRequest(BaseModel):
    cluster_key: str = ""
    keyword: str = ""
    title: str | None = None
    problem_ids: list[str] = Field(..., min_length=1)
    use_ai: bool = True


class SaveSopRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)
    project_id: str | None = None


def _is_valid_alnum_keyword(tok: str) -> bool:
    cleaned = tok.strip("._:-/").lower()
    if len(cleaned) < 2 or len(cleaned) > 32:
        return False
    if cleaned in _EN_STOPWORDS:
        return False
    # Keep 3-digit HTTP / error codes (4xx / 5xx) or tokens containing letters
    if cleaned.isdigit():
        return len(cleaned) == 3 and cleaned[0] in ("4", "5")
    if not any("a" <= ch <= "z" for ch in cleaned):
        return False
    # Skip version-like tokens such as v1 / 1.0 unless meaningful
    if re.fullmatch(r"v\d+(?:\.\d+)*", cleaned):
        return False
    return True


def extract_technical_keywords(text: str) -> list[str]:
    """Extract lowercase tech terms/error codes and meaningful 2-4 char CJK n-grams."""
    if not text:
        return []

    seen: set[str] = set()
    keywords: list[str] = []

    def _add(kw: str) -> None:
        if kw not in seen:
            seen.add(kw)
            keywords.append(kw)

    for match in _ALNUM_TOKEN_RE.finditer(text):
        raw = match.group(0).strip("._:-/").lower()
        if _is_valid_alnum_keyword(raw):
            _add(raw)

    for match in _CJK_SEQ_RE.finditer(text):
        seq = match.group(0)
        seq_len = len(seq)
        for n in (4, 3, 2):
            if seq_len < n:
                continue
            for i in range(seq_len - n + 1):
                gram = seq[i : i + n]
                if gram[0] in _CN_EDGE_PARTICLES or gram[-1] in _CN_EDGE_PARTICLES:
                    continue
                if gram in _CN_STOPWORDS:
                    continue
                if any(ch in _CN_EDGE_PARTICLES for ch in gram[1:-1]) and n >= 3:
                    continue
                _add(gram)

    return keywords


def _max_severity(problems: list[dict[str, Any]]) -> str:
    best = "low"
    best_rank = 0
    for p in problems:
        sev = (p.get("severity") or "medium").lower()
        rank = _SEVERITY_RANK.get(sev, 1)
        if rank > best_rank:
            best_rank = rank
            best = sev
    return best


def _build_clusters(
    problems: list[dict[str, Any]],
    *,
    min_size: int,
    top_k: int,
    group_by_project: bool = False,
) -> list[dict[str, Any]]:
    if not problems:
        return []

    problem_by_id = {p["id"]: p for p in problems}
    kw_to_pids: dict[str, set[str]] = defaultdict(set)
    kw_title_hits: dict[str, int] = defaultdict(int)
    kw_is_alnum: dict[str, bool] = {}

    for p in problems:
        pid = p["id"]
        title_kws = set(extract_technical_keywords(p.get("title") or ""))
        body_text = " ".join(
            part
            for part in (
                p.get("title") or "",
                p.get("phenomenon") or "",
                p.get("root_cause") or "",
                p.get("solution") or "",
            )
            if part
        )
        all_kws = set(extract_technical_keywords(body_text))
        for kw in all_kws:
            kw_to_pids[kw].add(pid)
            if kw in title_kws:
                kw_title_hits[kw] += 1
            if kw not in kw_is_alnum:
                kw_is_alnum[kw] = kw.isascii()

    candidates: list[tuple[str, set[str]]] = [
        (kw, pids) for kw, pids in kw_to_pids.items() if len(pids) >= min_size
    ]

    # Prefer higher frequency, more title hits, alphanumeric/longer terms
    candidates.sort(
        key=lambda item: (
            -len(item[1]),
            -kw_title_hits[item[0]],
            -(1 if kw_is_alnum.get(item[0]) else 0),
            -len(item[0]),
            item[0],
        )
    )

    selected: list[tuple[str, set[str], str]] = []
    for kw, pids in candidates:
        skip = False
        for existing_kw, existing_pids, _ in selected:
            inter = len(pids & existing_pids)
            union = len(pids | existing_pids)
            jaccard = inter / union if union else 0.0
            # Skip redundant sub-ngrams or near-identical problem clusters
            if (kw in existing_kw or existing_kw in kw) and pids <= existing_pids:
                skip = True
                break
            if jaccard >= 0.85 and pids <= existing_pids:
                skip = True
                break
        if not skip:
            digest = hashlib.sha1(kw.encode("utf-8")).hexdigest()[:10]
            selected.append((kw, pids, f"kw-{digest}"))
        if len(selected) >= top_k * 2:
            break

    if group_by_project:
        proj_groups: dict[str, set[str]] = defaultdict(set)
        proj_names: dict[str, str] = {}
        for p in problems:
            if p.get("project_id"):
                proj_groups[p["project_id"]].add(p["id"])
                proj_names[p["project_id"]] = p.get("project_name") or p["project_id"][:8]
        for proj_id, pids in proj_groups.items():
            if len(pids) >= min_size:
                pname = proj_names[proj_id]
                digest = hashlib.sha1(proj_id.encode("utf-8")).hexdigest()[:10]
                selected.append((f"项目:{pname}", pids, f"proj-{digest}"))

    clusters: list[dict[str, Any]] = []
    for kw, pids, cluster_key in selected:
        c_problems = [problem_by_id[pid] for pid in pids if pid in problem_by_id]
        c_problems.sort(
            key=lambda p: (
                -_SEVERITY_RANK.get((p.get("severity") or "medium").lower(), 1),
                p.get("created_at") or "",
            )
        )
        count = len(c_problems)
        resolved_count = sum(1 for p in c_problems if p.get("status") == "resolved")
        resolution_rate = round((resolved_count / count) * 100.0, 1) if count else 0.0
        max_sev = _max_severity(c_problems)
        proj_names_list = sorted(
            {p["project_name"] for p in c_problems if p.get("project_name")}
        )
        clusters.append(
            {
                "cluster_key": cluster_key,
                "keyword": kw,
                "count": count,
                "resolved_count": resolved_count,
                "resolution_rate": resolution_rate,
                "max_severity": max_sev,
                "project_names": proj_names_list,
                "problems": [
                    {
                        "id": p["id"],
                        "title": p["title"],
                        "status": p["status"],
                        "severity": p["severity"],
                        "project_id": p.get("project_id"),
                        "project_name": p.get("project_name"),
                        "created_at": p.get("created_at"),
                    }
                    for p in c_problems
                ],
            }
        )

    clusters.sort(
        key=lambda c: (
            -c["count"],
            -_SEVERITY_RANK.get(c["max_severity"], 1),
            -c["resolution_rate"],
            c["keyword"],
        )
    )
    return clusters[:top_k]


def _build_deterministic_sop(
    topic: str,
    rows: list[dict[str, Any]],
) -> str:
    count = len(rows)
    resolved = [r for r in rows if r["status"] == "resolved"]
    max_sev = _max_severity(rows)
    res_rate = round((len(resolved) / count) * 100.0, 1) if count else 0.0
    proj_names = sorted({r["project_name"] for r in rows if r.get("project_name")})

    lines: list[str] = [
        f"# 《{topic}》排查 SOP 与防呆清单",
        "",
        f"> 聚合样本：{count} 个同类问题 ｜ 已解决：{len(resolved)} 个（解决率 {res_rate}%）｜ 最高严重等级：`{max_sev}`"
        + (f" ｜ 涉及项目：{'、'.join(proj_names)}" if proj_names else ""),
        "",
        "## 1. 模式概览与关联问题索引",
        "",
    ]
    for r in rows:
        proj_txt = f" · 项目：{r['project_name']}" if r.get("project_name") else ""
        lines.append(f"- `[{r['severity'].upper()}/{r['status']}]` [[{r['title']}]]{proj_txt}")
    lines.append("")

    # 2. 典型现象
    lines.extend(["## 2. 典型现象", ""])
    phenomena = [
        (r["title"], (r.get("phenomenon") or "").strip())
        for r in rows
        if (r.get("phenomenon") or "").strip()
    ]
    if not phenomena:
        lines.append("- 历史问题单暂未记录详细现象描述，请补充监控告警阈值、错误日志特征与复现条件。")
    else:
        for title, ph in phenomena:
            lines.append(f"- **{title}**：{ph}")
    lines.append("")

    # 3. 常见根因
    lines.extend(["## 3. 常见根因", ""])
    causes = [
        (r["title"], (r.get("root_cause") or "").strip())
        for r in rows
        if (r.get("root_cause") or "").strip()
    ]
    if not causes:
        lines.append("- 尚无已沉淀根因，建议按「近期变更 -> 资源与连接池 -> 上下游超时/配置差异」顺序排查。")
    else:
        for title, rc in causes:
            lines.append(f"- **{title}**：{rc}")
    lines.append("")

    # 4. 标准解决与验证步骤
    lines.extend(["## 4. 标准解决与验证步骤", ""])
    solutions = [
        (r["title"], (r.get("solution") or "").strip())
        for r in rows
        if (r.get("solution") or "").strip()
    ]
    if not solutions:
        lines.extend([
            "1. **现场保护与止损**：保留关键错误堆栈与现场指标，必要时先执行限流、降级或版本回滚。",
            "2. **定位验证**：结合上方典型现象复核相关配置、依赖状态与最近发布记录。",
            "3. **修复回归**：完成修复后进行端到端冒烟验证，确认核心指标恢复正常。",
        ])
    else:
        for idx, (title, sol) in enumerate(solutions, start=1):
            lines.append(f"{idx}. **参考案例「{title}」**：{sol}")
        lines.append(f"{len(solutions) + 1}. **修复后验证**：确认监控报错清零、延迟与资源占用恢复基线后再关闭问题单。")
    lines.append("")

    # 5. 防呆与预防清单
    lines.extend(["## 5. 防呆与预防清单", ""])
    checklist = [
        f"针对「{topic}」建立关键错误日志/指标告警，确保异常第一时间暴露。",
        "上线前核查关联配置项、超时参数与资源上限（连接数/内存/并发队列）是否设置合理默认值。",
        "在 CI/回归测试中补充该类边界场景用例，防止同类故障再次引入。",
    ]
    if max_sev in ("critical", "high"):
        checklist.insert(0, "高严重度风险：准备可一键执行的降级开关或快速回滚预案，并定期演练。")
    for item in checklist:
        lines.append(f"- [ ] {item}")

    return "\n".join(lines).strip()


def register(ctx: PluginContext) -> None:
    """Register problem-pattern-miner routes on the plugin router."""
    router = ctx.create_router()

    @router.get("/clusters")
    def list_problem_clusters(
        min_size: int | None = Query(default=None, ge=1, le=50),
        top_k: int | None = Query(default=None, ge=1, le=50),
        group_by_project: bool = Query(default=False),
    ) -> dict[str, Any]:
        cfg_min_size = int(ctx.config.get("min_cluster_size", 2) or 2)
        cfg_top_k = int(ctx.config.get("top_k", 8) or 8)
        eff_min_size = min_size if min_size is not None else max(1, cfg_min_size)
        eff_top_k = top_k if top_k is not None else max(1, cfg_top_k)

        with ctx.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT
                    p.id,
                    p.title,
                    p.phenomenon,
                    p.root_cause,
                    p.solution,
                    p.status,
                    p.severity,
                    p.project_id,
                    p.created_at,
                    pr.name AS project_name
                FROM problems p
                LEFT JOIN projects pr ON pr.id = p.project_id AND pr.is_deleted = 0
                WHERE p.is_deleted = 0
                ORDER BY p.created_at DESC
                """
            ).fetchall()

        problems = [dict(r) for r in rows]
        clusters = _build_clusters(
            problems,
            min_size=eff_min_size,
            top_k=eff_top_k,
            group_by_project=group_by_project,
        )

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "clusters": clusters,
                "total_problems": len(problems),
                "min_size": eff_min_size,
                "top_k": eff_top_k,
            },
        }

    @router.post("/draft-sop")
    def draft_sop(body: DraftSopRequest) -> dict[str, Any]:
        clean_ids = list(dict.fromkeys(pid.strip() for pid in body.problem_ids if pid.strip()))
        if not clean_ids:
            raise AppError("E-3001", "请至少选择一个问题记录生成 SOP", status_code=400)

        placeholders = ",".join("?" for _ in clean_ids)
        with ctx.db.read_conn() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        p.id,
                        p.title,
                        p.phenomenon,
                        p.root_cause,
                        p.solution,
                        p.status,
                        p.severity,
                        p.project_id,
                        p.created_at,
                        pr.name AS project_name
                    FROM problems p
                    LEFT JOIN projects pr ON pr.id = p.project_id AND pr.is_deleted = 0
                    WHERE p.id IN ({placeholders}) AND p.is_deleted = 0
                    ORDER BY p.created_at DESC
                    """,
                    clean_ids,
                ).fetchall()
            ]

        if not rows:
            raise AppError("E-2001", "选中的问题记录不存在或已删除", status_code=404)

        topic = (body.keyword or "").strip() or (rows[0]["title"][:24] if rows else "高频问题")
        if topic.startswith("项目:"):
            topic = topic[3:].strip() or "项目故障"
        sop_title = (body.title or "").strip() or f"《{topic}》排查 SOP 与防呆清单"

        proj_ids = {r["project_id"] for r in rows if r.get("project_id")}
        common_project_id = next(iter(proj_ids)) if len(proj_ids) == 1 else None

        markdown = _build_deterministic_sop(topic, rows)
        ai_used = False
        ai_message = "已使用本地规则归纳生成排查 SOP"

        if body.use_ai:
            llm = ctx.llm
            if llm.is_configured():
                incident_blocks = []
                for idx, r in enumerate(rows, start=1):
                    incident_blocks.append(
                        f"### 案例 {idx}: {r['title']} [{r['severity']}/{r['status']}]\n"
                        f"- 现象: {(r.get('phenomenon') or '无')}\n"
                        f"- 根因: {(r.get('root_cause') or '无')}\n"
                        f"- 解决: {(r.get('solution') or '无')}"
                    )
                prompt = (
                    f"模式关键词：{topic}\n关联问题数：{len(rows)}\n\n"
                    + "\n\n".join(incident_blocks)
                )
                try:
                    pm_max_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
                except (TypeError, ValueError):
                    pm_max_tok = 0
                res = llm.chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是 SRE 与故障复盘专家。请严格基于用户提供的历史故障案例，"
                                "编写一份可复用的 Markdown《排查 SOP 与防呆清单》，包含：\n"
                                "1. 典型现象特征\n2. 常见根因分析\n3. 标准排查与解决步骤（有序列表）\n"
                                "4. 防呆与预防清单（Markdown `- [ ]` 复选框）\n"
                                "严禁编造案例中不存在的系统名称、命令或指标结论。"
                            ),
                        },
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.2,
                    max_tokens=(pm_max_tok if pm_max_tok > 0 else None),
                    timeout=30.0,
                )
                if res["available"] and res["content"]:
                    ai_used = True
                    ai_message = "已由 LLM 归纳《排查 SOP 与防呆清单》"
                    ai_body = res["content"].strip()
                    if not ai_body.startswith("#"):
                        markdown = f"# {sop_title}\n\n{ai_body}"
                    else:
                        markdown = ai_body
                else:
                    ai_message = res["message"]
            else:
                ai_message = "未配置 LLM_API_KEY，已自动降级为本地聚合 SOP"

        suggested_tags = ["SOP", "防呆清单"]
        if topic and topic not in suggested_tags:
            suggested_tags.append(topic[:24])

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "cluster_key": body.cluster_key,
                "keyword": topic,
                "title": sop_title,
                "markdown": markdown,
                "tags": suggested_tags,
                "project_id": common_project_id,
                "problem_count": len(rows),
                "ai_used": ai_used,
                "ai_message": ai_message,
            },
        }

    @router.post("/save-sop", status_code=201)
    def save_sop(body: SaveSopRequest) -> dict[str, Any]:
        title = body.title.strip()
        content = body.content.strip()
        if not title or not content:
            raise AppError("E-3001", "SOP 标题与正文内容不能为空", status_code=400)

        clean_tags = [str(t).strip().lstrip("#") for t in body.tags if str(t).strip()]
        if not clean_tags:
            clean_tags = ["SOP", "防呆清单"]

        created = ctx.knowledge.create_article(
            KnowledgeCreate(
                type="memory",
                title=title,
                content=content,
                project_id=body.project_id or None,
                reading_status="read",
                tags=clean_tags,
            )
        )

        return {
            "code": 0,
            "message": "排查 SOP 已沉淀到知识库（长期记忆）",
            "data": {
                "id": created["id"],
                "title": created["title"],
                "type": created["type"],
                "reading_status": created["reading_status"],
                "tags": created["tags"],
                "href": f"#/knowledge/{created['id']}",
            },
        }

    ctx.include_router(router)
