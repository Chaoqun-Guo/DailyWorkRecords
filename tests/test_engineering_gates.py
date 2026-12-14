"""Use only temporary fixtures, never the real checkpoint or index."""
import runpy
from pathlib import Path

import pytest


def load(name):
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / (name + ".py")))


def test_gate_denies_private_paths(tmp_path):
    qa = load("quality")
    for item in ["../other", "/worklog", ".env", "tests/data/test.py", "worklog/n.md",
                 "app.key", "data/private", "secrets/token", "backend/data/worklog.db"]:
        with pytest.raises(SystemExit):
            qa["guard"](item)
    qa["guard"]("tests/test_file.py")
    with pytest.raises(SystemExit):
        qa["copy_workspace"](qa["ROOT"] / "nested")


def test_checkpoint_durable_and_redacted(tmp_path, monkeypatch):
    ck = load("checkpoint")
    dest = tmp_path / "point.md"
    ck["publish"](dest, "verified")
    with monkeypatch.context() as m:
        def fail(*a):
            raise OSError("interrupted before rename")
        m.setattr(ck["os"], "replace", fail)
        with pytest.raises(OSError):
            ck["publish"](dest, "unverified")
    assert dest.read_text() == "verified"
    with pytest.raises(ValueError):
        ck["record"]("ENG-01", "IN_PROGRESS", "password=fixture", "next")
    ctx = ck["record"].__globals__
    monkeypatch.setitem(ctx, "DEST", dest)
    monkeypatch.setitem(ctx, "ROOT", tmp_path)
    monkeypatch.setitem(ctx, "git", lambda *args: "fixture")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/PRODUCT_BACKLOG.md").write_text("| ENG-99 | 新目标 | P1 |")
    dest.write_text("## 操作流水（上海时间）\n")
    ck["record"]("ENG-99", "UNKNOWN", "未收到结果", "安全重跑")
    ck["record"]("ENG-99", "COMPLETED", "复测通过", "收尾")
    assert all(x in dest.read_text() for x in ("新目标", "未收到结果", "复测通过", "收尾"))


def test_resume_detects_release_inputs_without_listing_private_paths(tmp_path, monkeypatch):
    pending = load("checkpoint")["pending_paths"]
    inputs = {".dockerignore", "backend/Dockerfile", "docker/sync.Dockerfile",
              "backend/requirements.txt", "frontend/manifest.json", "frontend/icon.svg",
              "sync/filter-rules.txt", "plugins/example/plugin.json", "pyproject.toml"}
    changed = inputs | {"docs/部署与运维手册.md"}
    names = changed | {"data/private.md", "scripts/private/example.py", "docs/TASK_CHECKPOINT.md"}
    tree = "".join(f"100644 blob {'0' * 40}\t{name}\0" for name in names)
    monkeypatch.setitem(pending.__globals__, "ROOT", tmp_path)
    monkeypatch.setitem(pending.__globals__, "git", lambda op, *args:
                        tree if op == "ls-tree" else "docs/私人记录.md\0scripts/local.json\0")
    assert set(pending("fixture")) == changed
    scope = load("quality")["SCOPE"]
    assert all(any(path == root or path.startswith(root + "/") for root in scope) for path in inputs)
