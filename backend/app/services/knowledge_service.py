"""Knowledge base, long-term memory, tech articles, tags, and backlinks service."""

from __future__ import annotations

import logging
import re
import sqlite3
import uuid
from collections import defaultdict, deque
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.services.file_batch import mutation, validate_links
from app.services.inbox_links import source_detail
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.tag_repo import TagRepo
from app.repositories.wikilink_repo import (
    WikilinkRepo,
    append_manual_wikilink,
    remove_manual_wikilink,
    resolve_manual_link_target,
)
from app.schemas.knowledge import KnowledgeCreate, KnowledgeUpdate
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.knowledge")


class KnowledgeService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def _article_path(self, art_type: str, art_id: str) -> str:
        folder = "memory" if art_type == "memory" else "articles"
        return f"knowledge/{folder}/{art_id}.md"

    def _frontmatter(self, row: dict[str, Any], tags: list[str]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": row["type"],
            "title": row["title"],
            "source_url": row.get("source_url", ""),
            "project_id": row.get("project_id") or "",
            "tags": tags,
            "reading_status": row["reading_status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_article(self, req: KnowledgeCreate) -> dict[str, Any]:
        with mutation(self, "knowledge.create_article") as batch:
            with batch.transaction() as conn:
                created = self.stage_create(batch, conn, req)
            return self.get_article(created["id"])

    def stage_create(self, batch, conn, req: KnowledgeCreate, *, source_record_id=None):
        """Stage the file and indexes in the caller's transaction."""
        art_id = str(uuid.uuid4())
        ts = now_iso(self.settings.tz)
        file_path = self._article_path(req.type, art_id)
        reading_status = "read" if req.type == "memory" and req.reading_status == "unread" else req.reading_status
        row = {
            "id": art_id,
            "type": req.type,
            "title": req.title.strip(),
            "project_id": req.project_id or None,
            "reading_status": reading_status,
            "source_url": req.source_url,
            "created_at": ts,
            "updated_at": ts,
            "file_path": file_path,
        }
        meta = self._frontmatter(row, req.tags)
        if source_record_id:
            meta["source_record_id"] = source_record_id
        batch.entity(file_path, meta, req.content)
        validate_links(conn, row)
        KnowledgeRepo.insert(conn, row)
        synced_tags = TagRepo.sync_knowledge_tags(conn, art_id, req.tags, ts)
        WikilinkRepo.sync_links(conn, "knowledge", art_id, req.content, ts)
        KnowledgeRepo.sync_fts(conn, art_id, row["title"], req.content, synced_tags)
        return {**row, "tags": synced_tags, "content": req.content}

    def get_article(self, article_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = KnowledgeRepo.get_by_id(conn, article_id)
            if not row:
                raise AppError("E-2001", "知识文档不存在", status_code=404)
            tags = KnowledgeRepo.get_tag_names(conn, article_id)
            backlinks = WikilinkRepo.get_backlinks(conn, "knowledge", article_id, row["title"])
            outgoing_links = WikilinkRepo.get_outgoing_links(conn, "knowledge", article_id)
        meta, body = self.md.read_entity(row["file_path"])
        return {
            **source_detail(self.db, meta),
            **row,
            "is_deleted": bool(row.get("is_deleted", 0)),
            "tags": tags,
            "content": body,
            "backlinks": backlinks,
            "outgoing_links": outgoing_links,
        }

    def list_articles(
        self,
        art_type: str | None = None,
        reading_status: str | None = None,
        project_id: str | None = None,
        tag: str | None = None,
        page: int = 1,
        page_size: int = 20,
        *,
        q: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        has_source: bool | None = None,
        sort: str = "-updated_at",
    ) -> tuple[list[dict[str, Any]], int]:
        with self.db.read_conn() as conn:
            rows, total = KnowledgeRepo.list_articles(
                conn,
                art_type,
                reading_status,
                project_id,
                tag,
                page,
                page_size,
                q=q,
                start_date=start_date,
                end_date=end_date,
                has_source=has_source,
                sort=sort,
            )
            items = []
            for r in rows:
                tags = KnowledgeRepo.get_tag_names(conn, r["id"])
                items.append({**r, "is_deleted": False, "tags": tags})
        return items, total

    def update_article(self, article_id: str, req: KnowledgeUpdate) -> dict[str, Any]:
        with mutation(self, "knowledge.update_article") as batch:
            with self.db.read_conn() as conn:
                existing = KnowledgeRepo.get_by_id(conn, article_id)
                if not existing:
                    raise AppError("E-2001", "知识文档不存在", status_code=404)
                old_tags = KnowledgeRepo.get_tag_names(conn, article_id)

            old_meta, old_body = self.md.read_entity(existing["file_path"])
            ts = now_iso(self.settings.tz)
            new_tags = req.tags if req.tags is not None else old_tags
            new_body = req.content if req.content is not None else old_body
            norm_proj_id = (req.project_id.strip() or None) if req.project_id is not None else existing["project_id"]
            updated = {
                **existing,
                "title": req.title.strip() if req.title is not None else existing["title"],
                "project_id": norm_proj_id,
                "reading_status": req.reading_status if req.reading_status is not None else existing["reading_status"],
                "source_url": req.source_url if req.source_url is not None else existing["source_url"],
                "updated_at": ts,
            }
            batch.entity(existing["file_path"], {**old_meta, **self._frontmatter(updated, new_tags)}, new_body)
            with batch.transaction() as conn:
                validate_links(conn, updated, existing)
                if old_body != new_body or existing["title"] != updated["title"]:
                    version = RecordRepo.next_version_number(conn, "knowledge", article_id)
                    path = f"versions/{article_id}/v{version}.md"
                    if batch.target(path).exists() or old_meta.get("id") != article_id:
                        raise AppError("E-4007", "知识版本或文档标识冲突", status_code=409)
                    batch.entity(path, old_meta, old_body)
                    RecordRepo.add_version(conn, "knowledge", article_id, version, path,
                                           "编辑前快照", "manual-edited", ts)
                KnowledgeRepo.update(conn, article_id, updated)
                if norm_proj_id and norm_proj_id != existing["project_id"]:
                    conn.execute("""DELETE FROM wikilinks WHERE source_type='project' AND source_id=?
                                    AND target_type='knowledge' AND target_id=?""", (norm_proj_id, article_id))
                synced_tags = TagRepo.sync_knowledge_tags(conn, article_id, new_tags, ts)
                WikilinkRepo.sync_links(conn, "knowledge", article_id, new_body, ts)
                KnowledgeRepo.sync_fts(conn, article_id, updated["title"], new_body, synced_tags)
            return self.get_article(article_id)

    def article_versions(self, article_id: str, number: int | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            if not KnowledgeRepo.get_by_id(conn, article_id):
                raise AppError("E-2001", "知识文档不存在", status_code=404)
            versions = RecordRepo.list_versions(conn, "knowledge", article_id)
        if number is None:
            return {"items": [{"version": row["version_number"], "created_at": row["created_at"]}
                              for row in versions]}
        path = f"versions/{article_id}/v{number}.md"
        if not any(row["version_number"] == number and row["file_path"] == path for row in versions):
            raise AppError("E-2001", "该版本不存在", status_code=404)
        meta, body = self.md.read_entity(path)
        if meta.get("id") != article_id or meta.get("type") not in ("memory", "article"):
            raise AppError("E-4007", "历史版本与文档不符", status_code=409)
        return {"version": number, "title": meta.get("title", ""), "content": body}

    def soft_delete_article(self, article_id: str) -> None:
        with mutation(self, "knowledge.soft_delete_article") as batch:
            with self.db.read_conn() as conn:
                existing = KnowledgeRepo.get_by_id(conn, article_id)
            if not existing:
                raise AppError("E-2001", "知识文档不存在", status_code=404)
            ts = now_iso(self.settings.tz)
            trash_path = batch.move_to_trash(existing["file_path"], "knowledge", article_id)
            with batch.transaction() as conn:
                KnowledgeRepo.mark_deleted(conn, article_id, ts, trash_path)

    def get_index(self, group_by: str = "project") -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            if group_by == "tag":
                tags = TagRepo.list_tags(conn)
                groups = []
                for t in tags:
                    recs, _ = RecordRepo.list_records(conn, tag=t["name"], page=1, page_size=50)
                    arts, _ = KnowledgeRepo.list_articles(conn, tag=t["name"], page=1, page_size=50)
                    groups.append({"tag": t, "records": recs, "articles": arts})
                return groups

            projects = ProjectRepo.list_projects(conn)
            groups = []
            for p in projects:
                recs, _ = RecordRepo.list_records(conn, project_id=p["id"], page=1, page_size=50)
                arts, _ = KnowledgeRepo.list_articles(conn, project_id=p["id"], page=1, page_size=50)
                probs, _ = ProblemRepo.list_problems(
                    conn, status="resolved", project_id=p["id"], page=1, page_size=50
                )
                groups.append(
                    {"project": p, "records": recs, "articles": arts, "resolved_problems": probs}
                )
            return groups

    def get_backlinks(self, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            title = ""
            if entity_type == "knowledge":
                row = KnowledgeRepo.get_by_id(conn, entity_id)
                title = row["title"] if row else ""
            elif entity_type == "record":
                row = RecordRepo.get_by_id(conn, entity_id)
                title = row["title"] if row else ""
            elif entity_type == "problem":
                row = ProblemRepo.get_by_id(conn, entity_id)
                title = row["title"] if row else ""
            elif entity_type == "project":
                row = ProjectRepo.get_by_id(conn, entity_id)
                title = row["name"] if row else ""
            return WikilinkRepo.get_backlinks(conn, entity_type, entity_id, title)

    @staticmethod
    def _escape_like(value: str) -> str:
        """Escape SQL LIKE wildcard characters."""
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def _load_active_nodes(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        """Load active nodes across projects, knowledge, records, and problems."""
        nodes: dict[str, dict[str, Any]] = {}

        for r in conn.execute(
            "SELECT id, name, status, updated_at FROM projects WHERE is_deleted = 0"
        ).fetchall():
            nid = f"project:{r['id']}"
            nodes[nid] = {
                "id": nid,
                "entity_type": "project",
                "entity_id": r["id"],
                "title": r["name"],
                "subtitle": r["status"],
                "project_id": None,
                "updated_at": r["updated_at"],
            }

        for r in conn.execute(
            "SELECT id, type, title, project_id, reading_status, updated_at FROM knowledge_articles WHERE is_deleted = 0"
        ).fetchall():
            nid = f"knowledge:{r['id']}"
            nodes[nid] = {
                "id": nid,
                "entity_type": "knowledge",
                "entity_id": r["id"],
                "title": r["title"],
                "subtitle": f"{r['type']} · {r['reading_status']}",
                "project_id": r["project_id"] or None,
                "updated_at": r["updated_at"],
            }

        for r in conn.execute(
            "SELECT id, type, title, project_id, record_date, updated_at FROM records WHERE is_deleted = 0"
        ).fetchall():
            nid = f"record:{r['id']}"
            title = (r["title"] or "").strip() or f"工作记录 ({r['record_date']})"
            nodes[nid] = {
                "id": nid,
                "entity_type": "record",
                "entity_id": r["id"],
                "title": title,
                "subtitle": f"{r['type']} · {r['record_date']}",
                "project_id": r["project_id"] or None,
                "updated_at": r["updated_at"],
            }

        for r in conn.execute(
            "SELECT id, title, status, severity, project_id, updated_at FROM problems WHERE is_deleted = 0"
        ).fetchall():
            nid = f"problem:{r['id']}"
            nodes[nid] = {
                "id": nid,
                "entity_type": "problem",
                "entity_id": r["id"],
                "title": r["title"],
                "subtitle": f"{r['status']} · {r['severity']}",
                "project_id": r["project_id"] or None,
                "updated_at": r["updated_at"],
            }

        return nodes

    @staticmethod
    def _build_edges(
        conn: sqlite3.Connection,
        nodes: dict[str, dict[str, Any]],
        include_project_edges: bool,
    ) -> list[dict[str, str]]:
        """Collect deduplicated wikilink and optional project affiliation edges."""
        edges: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()

        def _add_edge(source: str, target: str, kind: str) -> None:
            key = (source, target, kind)
            if key not in seen:
                seen.add(key)
                edges.append({"source": source, "target": target, "kind": kind})

        title_lookup: dict[str, str] = {}
        type_priority = ("project", "problem", "record", "knowledge")
        for etype in type_priority:
            for nid, node in nodes.items():
                if node["entity_type"] != etype:
                    continue
                if node["title"]:
                    title_lookup[node["title"]] = nid

        wl_rows = conn.execute(
            """
            SELECT source_type, source_id, target_type, target_id, target_title
            FROM wikilinks
            """
        ).fetchall()
        for r in wl_rows:
            src = f"{r['source_type']}:{r['source_id']}"
            if src not in nodes:
                continue
            if r["target_type"] and r["target_id"]:
                tgt = f"{r['target_type']}:{r['target_id']}"
            else:
                tgt = title_lookup.get(r["target_title"] or "", "")
            if tgt and tgt in nodes:
                _add_edge(src, tgt, "wikilink")

        if include_project_edges:
            for nid, node in nodes.items():
                proj_id = node["project_id"]
                if proj_id:
                    tgt = f"project:{proj_id}"
                    if tgt in nodes and nid != tgt:
                        _add_edge(nid, tgt, "project")

        return edges

    @staticmethod
    def _bfs_reachable(
        center_key: str, edges: list[dict[str, str]], depth: int
    ) -> set[str]:
        """Return node IDs reachable within `depth` undirected hops from `center_key`."""
        adj: dict[str, set[str]] = defaultdict(set)
        for e in edges:
            adj[e["source"]].add(e["target"])
            adj[e["target"]].add(e["source"])

        visited: set[str] = {center_key}
        queue: deque[tuple[str, int]] = deque([(center_key, 0)])
        while queue:
            curr, dist = queue.popleft()
            if dist >= depth:
                continue
            for nb in adj.get(curr, ()):
                if nb not in visited:
                    visited.add(nb)
                    queue.append((nb, dist + 1))
        return visited

    @staticmethod
    def _compute_degrees(
        node_ids: set[str], edges: list[dict[str, str]]
    ) -> dict[str, int]:
        """Compute undirected degree for each node in `node_ids`."""
        degrees = {nid: 0 for nid in node_ids}
        for e in edges:
            src, tgt = e["source"], e["target"]
            if src in degrees and tgt in degrees:
                degrees[src] += 1
                if tgt != src:
                    degrees[tgt] += 1
        return degrees

    def get_graph(
        self,
        center_type: str | None = None,
        center_id: str | None = None,
        depth: int = 1,
        project_id: str | None = None,
        entity_type: str | None = None,
        include_isolated: bool = True,
        include_project_edges: bool = True,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Build knowledge graph nodes, edges, and summary statistics."""
        center_type = (center_type or "").strip() or None
        center_id = (center_id or "").strip() or None
        if bool(center_type) != bool(center_id):
            raise AppError("E-3001", "center_type 和 center_id 必须同时提供", status_code=400)

        with self.db.read_conn() as conn:
            nodes_map = self._load_active_nodes(conn)
            edges = self._build_edges(conn, nodes_map, include_project_edges)

        if center_type and center_id:
            center_key = f"{center_type}:{center_id}"
            if center_key not in nodes_map:
                raise AppError("E-2001", "中心节点不存在", status_code=404)
            reachable = self._bfs_reachable(center_key, edges, depth)
            nodes_map = {nid: n for nid, n in nodes_map.items() if nid in reachable}
            edges = [e for e in edges if e["source"] in reachable and e["target"] in reachable]

        if project_id:
            project_node_key = f"project:{project_id}"
            references = {e["target"] for e in edges
                          if e["source"] == project_node_key and e["target"].startswith("knowledge:")}
            nodes_map = {
                nid: n
                for nid, n in nodes_map.items()
                if n["project_id"] == project_id or nid == project_node_key or nid in references
            }
            edges = [e for e in edges if e["source"] in nodes_map and e["target"] in nodes_map]

        if entity_type:
            allowed_types = {t.strip() for t in entity_type.split(",") if t.strip()}
            if allowed_types:
                nodes_map = {
                    nid: n for nid, n in nodes_map.items() if n["entity_type"] in allowed_types
                }
                edges = [
                    e for e in edges if e["source"] in nodes_map and e["target"] in nodes_map
                ]

        degrees = self._compute_degrees(set(nodes_map), edges)

        if not include_isolated:
            nodes_map = {nid: n for nid, n in nodes_map.items() if degrees[nid] > 0}
            edges = [e for e in edges if e["source"] in nodes_map and e["target"] in nodes_map]

        truncated = False
        node_list = list(nodes_map.values())
        if len(node_list) > limit:
            truncated = True
            node_list = sorted(
                node_list,
                key=lambda n: (degrees[n["id"]], n["updated_at"]),
                reverse=True,
            )[:limit]
            kept_ids = {n["id"] for n in node_list}
            edges = [e for e in edges if e["source"] in kept_ids and e["target"] in kept_ids]
            degrees = self._compute_degrees(kept_ids, edges)

        final_nodes = [
            {
                "id": n["id"],
                "entity_type": n["entity_type"],
                "entity_id": n["entity_id"],
                "title": n["title"],
                "subtitle": n["subtitle"],
                "project_id": n["project_id"],
                "degree": degrees[n["id"]],
            }
            for n in node_list
        ]
        isolated_count = sum(1 for n in final_nodes if n["degree"] == 0)

        return {
            "nodes": final_nodes,
            "edges": edges,
            "stats": {
                "total_nodes": len(final_nodes),
                "total_edges": len(edges),
                "isolated_count": isolated_count,
                "truncated": truncated,
            },
        }

    def add_manual_link(
        self,
        article_id: str,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        target_title: str = "",
    ) -> dict[str, Any]:
        """Manually associate a knowledge article with another entity via [[wikilink]]."""
        art = self.get_article(article_id)
        resolved_type, resolved_id, resolved_title = resolve_manual_link_target(
            self.db,
            source_type="knowledge",
            source_id=article_id,
            target_type=target_type,
            target_id=target_id,
            target_title=target_title,
        )
        new_content, already = append_manual_wikilink(
            art.get("content") or "", resolved_title, resolved_id
        )
        if already:
            return {
                "article": art,
                "target_title": resolved_title,
                "target_type": resolved_type,
                "target_id": resolved_id,
                "already_linked": True,
            }

        updated = self.update_article(article_id, KnowledgeUpdate(content=new_content))
        return {
            "article": updated,
            "target_title": resolved_title,
            "target_type": resolved_type,
            "target_id": resolved_id,
            "already_linked": False,
        }

    def remove_manual_link(
        self,
        article_id: str,
        *,
        target_title: str = "",
        target_id: str | None = None,
    ) -> dict[str, Any]:
        """Remove a manual [[wikilink]] association from a knowledge article's Markdown content."""
        art = self.get_article(article_id)
        cleaned_text = remove_manual_wikilink(
            self.db, art.get("content") or "", target_title=target_title, target_id=target_id
        )
        updated = self.update_article(article_id, KnowledgeUpdate(content=cleaned_text))
        return {"article": updated, "removed": True}

    def suggest_links(
        self, q: str = "", limit: int = 12, entity_type: str | None = None
    ) -> list[dict[str, Any]]:
        """Suggest active entities for [[wikilink]] autocomplete and manual linking."""
        q_clean = q.strip()
        q_lower = q_clean.lower()

        sql = """
            SELECT entity_type, entity_id, title, subtitle, updated_at
            FROM (
                SELECT 'knowledge' AS entity_type, id AS entity_id, title,
                       type || ' · ' || reading_status AS subtitle, updated_at
                FROM knowledge_articles
                WHERE is_deleted = 0 AND TRIM(title) != ''
                UNION ALL
                SELECT 'record' AS entity_type, id AS entity_id, title,
                       type || ' · ' || record_date AS subtitle, updated_at
                FROM records
                WHERE is_deleted = 0 AND TRIM(title) != ''
                UNION ALL
                SELECT 'problem' AS entity_type, id AS entity_id, title,
                       status || ' · ' || severity AS subtitle, updated_at
                FROM problems
                WHERE is_deleted = 0 AND TRIM(title) != ''
                UNION ALL
                SELECT 'project' AS entity_type, id AS entity_id, name AS title,
                       status AS subtitle, updated_at
                FROM projects
                WHERE is_deleted = 0 AND TRIM(name) != ''
            )
        """
        clauses: list[str] = []
        params_list: list[Any] = []
        if entity_type:
            clauses.append("entity_type = ?")
            params_list.append(entity_type)
        if q_lower:
            clauses.append("LOWER(title) LIKE ? ESCAPE '\\'")
            params_list.append(f"%{self._escape_like(q_lower)}%")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)

        with self.db.read_conn() as conn:
            rows = conn.execute(sql, tuple(params_list)).fetchall()

        candidates = [dict(r) for r in rows]
        if entity_type:
            candidates = [c for c in candidates if c["entity_type"] == entity_type]
        if q_lower:
            # Filter in Python too so non-ASCII case folding stays consistent with SQL
            candidates = [c for c in candidates if q_lower in c["title"].lower()]
            candidates.sort(key=lambda c: c["updated_at"], reverse=True)
            candidates.sort(key=lambda c: 0 if c["title"].lower().startswith(q_lower) else 1)
        else:
            candidates.sort(key=lambda c: c["updated_at"], reverse=True)

        return [
            {
                "entity_type": c["entity_type"],
                "entity_id": c["entity_id"],
                "title": c["title"],
                "subtitle": c["subtitle"],
                "insert_text": c["title"],
            }
            for c in candidates[:limit]
        ]
