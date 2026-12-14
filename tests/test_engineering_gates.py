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
