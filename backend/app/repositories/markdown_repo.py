"""Markdown file persistence repository (atomic writes, versions, trash)."""

from __future__ import annotations

import shutil
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from app.exceptions import AppError
from app.utils.file_utils import atomic_move, atomic_write_text, safe_join
from app.utils.markdown_utils import dump_markdown, parse_markdown


class MarkdownRepo:
    """File-system repository managing canonical Markdown entities under WORKLOG_ROOT."""

    def __init__(self, worklog_root: Path, maintenance_gate: Any | None = None) -> None:
        self.root = worklog_root.resolve()
        self._gate = maintenance_gate

    def _guard(self, operation: str) -> Any:
        if self._gate is not None:
            return self._gate.writer_guard(operation)
        return nullcontext()

    def resolve_rel(self, rel_path: str) -> Path:
        return safe_join(self.root, rel_path)

    def write_entity(self, rel_path: str, frontmatter: dict[str, Any], body: str) -> Path:
        with self._guard("md.write_entity"):
            target = self.resolve_rel(rel_path)
            content = dump_markdown(frontmatter, body)
            atomic_write_text(target, content)
            return target

    def read_entity(self, rel_path: str) -> tuple[dict[str, Any], str]:
        target = self.resolve_rel(rel_path)
        if not target.is_file():
            raise AppError("E-2001", "Markdown 文件不存在", status_code=404, detail=rel_path)
        raw = target.read_text(encoding="utf-8")
        return parse_markdown(raw)

    def read_raw(self, rel_path: str) -> str:
        target = self.resolve_rel(rel_path)
        if not target.is_file():
            raise AppError("E-2001", "文件不存在", status_code=404, detail=rel_path)
        return target.read_text(encoding="utf-8")

    def move_entity(self, old_rel_path: str, new_rel_path: str) -> Path:
        with self._guard("md.move_entity"):
            src = self.resolve_rel(old_rel_path)
            dst = self.resolve_rel(new_rel_path)
            if src == dst:
                return dst
            if not src.exists():
                raise AppError("E-2001", "源文件不存在", status_code=404, detail=old_rel_path)
            atomic_move(src, dst)
            return dst

    def move_to_trash(self, rel_path: str, entity_type: str, entity_id_or_slug: str) -> str:
        with self._guard("md.move_to_trash"):
            src = self.resolve_rel(rel_path)
            if entity_type == "projects":
                # Project is a directory: projects/{slug}/README.md -> trash/projects/{slug}
                proj_dir = src.parent
                trash_rel = f"trash/projects/{entity_id_or_slug}"
                dst = self.resolve_rel(trash_rel)
                if proj_dir.exists():
                    atomic_move(proj_dir, dst)
                return f"{trash_rel}/README.md"

            trash_rel = f"trash/{entity_type}/{entity_id_or_slug}.md"
            dst = self.resolve_rel(trash_rel)
            if src.exists():
                atomic_move(src, dst)
            return trash_rel

    def restore_from_trash(self, trash_rel_path: str, target_rel_path: str) -> str:
        with self._guard("md.restore_from_trash"):
            src = self.resolve_rel(trash_rel_path)
            dst = self.resolve_rel(target_rel_path)
            if trash_rel_path.startswith("trash/projects/"):
                src_dir = src.parent
                dst_dir = dst.parent
                if src_dir.exists():
                    atomic_move(src_dir, dst_dir)
                return target_rel_path
            if src.exists():
                atomic_move(src, dst)
            return target_rel_path

    def save_version_snapshot(
        self, entity_id: str, version_num: int, frontmatter: dict[str, Any], body: str
    ) -> str:
        rel_path = f"versions/{entity_id}/v{version_num}.md"
        self.write_entity(rel_path, frontmatter, body)
        return rel_path

    def delete_permanently(self, rel_path: str, entity_id: str | None = None) -> None:
        with self._guard("md.delete_permanently"):
            target = self.resolve_rel(rel_path)
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            if entity_id:
                ver_dir = self.resolve_rel(f"versions/{entity_id}")
                if ver_dir.is_dir():
                    shutil.rmtree(ver_dir)
