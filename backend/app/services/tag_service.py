"""Keep tag names, canonical frontmatter and both search indexes in sync."""
import logging

from app.exceptions import AppError
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.tag_repo import TagRepo
from app.services.file_batch import mutation

logger = logging.getLogger("worklog.services.tags")


class TagService:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def change(self, tag_id, *, name=None, color=None, delete=False, merge_into=None):
        if tag_id == merge_into or name is not None and not name.strip():
            raise AppError("E-3001", "请检查标签名称与合并目标", status_code=400)
        with mutation(self, "tags.change") as batch, batch.transaction() as conn:
            def lookup(key):
                row = conn.execute("SELECT name FROM tags WHERE id=?", (key,)).fetchone()
                if not row:
                    raise AppError("E-2001", "标签不存在", status_code=404)
                return row[0]

            old = lookup(tag_id)
            new = lookup(merge_into) if merge_into is not None else None
            if not delete:
                result = TagRepo.update_tag(conn, tag_id, name, color)
                new = result["name"]
            else:
                result = dict(source_tag_id=tag_id, target_tag_id=merge_into,
                              source_name=old, target_name=new)
            if new != old:
                for table, link, col, repo in (
                    ("records", "record_tags", "record_id", RecordRepo),
                    ("knowledge_articles", "knowledge_tags", "article_id", KnowledgeRepo),
                ):
                    for row in conn.execute(f"SELECT t.* FROM {table} t JOIN {link} l "
                                            f"ON t.id=l.{col} WHERE l.tag_id=?", (tag_id,)):
                        meta, body = self.md.read_entity(row["file_path"])
                        tags = meta.get("tags") or []
                        if meta.get("id") != row["id"] or old not in tags:
                            raise AppError("E-4007", "标签索引与文件不一致，请先核验", status_code=409)
                        meta["tags"] = list(dict.fromkeys(new if t == old else t
                                                         for t in tags if new or t != old))
                        batch.entity(row["file_path"], meta, body)
                        if not row["is_deleted"]:
                            repo.sync_fts(conn, row["id"], row["title"], body, meta["tags"])
            if delete:
                TagRepo.delete_or_merge_tag(conn, tag_id, merge_into)
        logger.info("Tag changed", extra={"data": {"tag_id": tag_id, "files": len(batch.changes)}})
        return result
