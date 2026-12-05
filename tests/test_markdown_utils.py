from pathlib import Path
import pytest

from app.repositories.markdown_repo import MarkdownRepo
from app.utils.markdown_utils import (
    build_problem_body,
    dump_markdown,
    extract_inline_tags,
    extract_problem_sections,
    extract_urls,
    extract_wikilinks,
    parse_markdown,
)


def test_frontmatter_roundtrip():
    meta = {
        "id": "11111111-1111-4111-8111-111111111111",
        "type": "note",
        "title": "测试标题：中文",
        "tags": ["Python", "SQLite"],
    }
    body = "# 标题\n\n正文内容。"
    raw = dump_markdown(meta, body)
    parsed_meta, parsed_body = parse_markdown(raw)
    assert parsed_meta["id"] == meta["id"]
    assert parsed_meta["title"] == "测试标题：中文"
    assert parsed_meta["tags"] == ["Python", "SQLite"]
    assert parsed_body == body


def test_extract_inline_tags_wikilinks_and_urls():
    body = """
今天排查 #SQLite 锁超时，参考了 [[系统设计]] 和 [[uuid-123|参考文档]]。
链接：https://example.com/docs/sqlite 。
```python
# 代码注释里的 #not_a_tag 不应提取
url = "http://ignored.local"
```
"""
    tags = extract_inline_tags(body)
    assert tags == ["SQLite"]

    links = extract_wikilinks(body)
    assert links == ["系统设计", "uuid-123"]

    urls = extract_urls(body)
    assert urls == ["https://example.com/docs/sqlite"]


def test_problem_sections_roundtrip():
    body = build_problem_body("接口返回 500", "连接未关闭", "使用 contextmanager")
    sections = extract_problem_sections(body)
    assert sections["phenomenon"] == "接口返回 500"
    assert sections["root_cause"] == "连接未关闭"
    assert sections["solution"] == "使用 contextmanager"


def test_markdown_repo_write_trash_restore_and_version(tmp_path: Path):
    repo = MarkdownRepo(tmp_path)
    meta = {"id": "rec-1", "type": "note", "title": "V1"}
    repo.write_entity("records/2026-11-30/rec-1.md", meta, "First body")
    m, b = repo.read_entity("records/2026-11-30/rec-1.md")
    assert m["title"] == "V1"
    assert b == "First body"

    snap_rel = repo.save_version_snapshot("rec-1", 1, m, b)
    assert (tmp_path / snap_rel).exists()

    trash_rel = repo.move_to_trash("records/2026-11-30/rec-1.md", "records", "rec-1")
    assert not (tmp_path / "records/2026-11-30/rec-1.md").exists()
    assert (tmp_path / trash_rel).exists()

    restored_rel = repo.restore_from_trash(trash_rel, "records/2026-11-30/rec-1.md")
    assert restored_rel == "records/2026-11-30/rec-1.md"
    assert (tmp_path / restored_rel).exists()
