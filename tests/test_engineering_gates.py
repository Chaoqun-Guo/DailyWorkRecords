"""Use only temporary fixtures, never the real checkpoint or index."""
import json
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
    dest = tmp_path / "docs/.checkpoint.json"
    monkeypatch.setitem(ctx, "DEST", dest)
    monkeypatch.setitem(ctx, "ROOT", tmp_path)
    monkeypatch.setitem(ctx, "git", lambda *args: "fixture")
    dest.parent.mkdir()
    registry = dest.parent / "PROJECT_STATE.md"
    registry.write_text("|T-99|R-01|BUG|P1|新目标|Git|可恢复|UNKNOWN|UNKNOWN|UNKNOWN|a|b|NONE|未知|核对|test|")
    ck["record"]("T-99", "UNKNOWN", "未收到结果", "安全重跑")
    registry.write_text(registry.read_text().replace("|UNKNOWN|", "|IN_PROGRESS|", 1))
    ck["record"]("T-99", "IN_PROGRESS", "复测通过", "收尾")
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


def test_resume_drift_and_no_replay(tmp_path, monkeypatch, capsys):
    ck = load("checkpoint")
    ctx = ck["resume"].__globals__
    doc = tmp_path / "docs"
    doc.mkdir()
    monkeypatch.setitem(ctx, "ROOT", tmp_path)
    monkeypatch.setitem(ctx, "DEST", doc / ".checkpoint.json")
    monkeypatch.setitem(ctx, "git", lambda *args: "fixture")
    registry = doc / "PROJECT_STATE.md"
    registry.write_text("|T-1|R-1|BUG|P1|目标|Git|验收|IN_PROGRESS|UNKNOWN|UNKNOWN|a|b|NONE|风险|核对|test|")
    ck["record"]("T-1", "IN_PROGRESS", "修改后中断", "重跑定向测试")
    ck["resume"]()
    assert "重跑定向测试" in capsys.readouterr().out
    point = json.loads((doc / ".checkpoint.json").read_text())
    del point["changes"]
    (doc / ".checkpoint.json").write_text(json.dumps(point))
    ck["resume"]()
    assert "DRIFT" in capsys.readouterr().out
    ck["record"]("T-1", "IN_PROGRESS", "已核对", "重跑定向测试")
    monkeypatch.setitem(ctx, "git", lambda *args: "new-head")
    ck["resume"]()
    assert "DRIFT" in capsys.readouterr().out
    registry.write_text(registry.read_text().replace("IN_PROGRESS", "CLOSED"))
    ck["resume"]()
    out = capsys.readouterr().out
    assert "STOP" in out and "重跑定向测试" not in out


def test_closure_fails_closed(tmp_path, monkeypatch):
    ck = load("checkpoint")
    ctx = ck["close"].__globals__
    monkeypatch.setitem(ctx, "ROOT", tmp_path)
    monkeypatch.setitem(ctx, "DOCS", [])
    monkeypatch.setitem(ctx, "SKILLS", [])
    monkeypatch.setitem(ctx, "git", lambda *args: "")
    doc = tmp_path / "docs"
    (doc / "evidence").mkdir(parents=True)
    (tmp_path / "AGENTS.md").write_text("rules")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/quality.py").write_text("SCOPE = ()\nguard = None")
    (doc / "REQUIREMENTS.md").write_text("|R-1|SPEC|目标|边界|")
    registry = doc / "PROJECT_STATE.md"
    registry.write_text("|T-1|R-1|BUG|P1|目标|Git|可恢复|IMPLEMENTED_UNVERIFIED|UNKNOWN|UNKNOWN|a|b|NONE|风险|核对|test|")
    for name in ("a", "b"):
        (tmp_path / name).touch()
    with pytest.raises(ValueError, match="Missing"):
        ck["close"]("T-1")
    run = dict(task="T-1", status="PASS", kind="test", exit=1, time=ck["now"](), command=ck["command"](ck["tasks"]()["T-1"]),
               environment=ck["environment"](), contract=ck["contract"](ck["tasks"]()["T-1"]), summary="1 passed", fingerprint=ck["snapshot"](()))
    evidence = dict(task="T-1", requirement="R-1", criterion="可恢复", implementation="a", test="b",
                    run=run, boundary="offline", review="independent", gates={})
    path = doc / "evidence/T-1.json"
    path.write_text(json.dumps(evidence))
    with pytest.raises(ValueError, match="failed"):
        ck["close"]("T-1")
    run["exit"] = 0
    path.write_text(json.dumps(evidence))
    with pytest.raises(ValueError, match="G01"):
        ck["close"]("T-1")
    evidence["gates"] = {f"G{i:02}": "PASS fixture" for i in range(1, 19)}
    path.write_text(json.dumps(evidence))
    ck["receipt"]("T-1").write_text(json.dumps(dict(run, status="FAIL")))
    with pytest.raises(ValueError, match="superseded"):
        ck["close"]("T-1")
    ck["receipt"]("T-1").write_text(json.dumps(run))
    changed = ck["tasks"]()["T-1"]
    changed[6] = "新验收"
    with pytest.raises(ValueError, match="failed"):
        ck["validate"](changed, dict(evidence, criterion=changed[6]))
    monkeypatch.setitem(ctx, "DOCS", ["AGENTS.md"])
    with pytest.raises(ValueError, match="Stale"):
        ck["close"]("T-1")
    assert "CLOSED" not in registry.read_text()
    monkeypatch.setitem(ctx, "DOCS", [])
    ck["close"]("T-1")
    assert "CLOSED" in registry.read_text()
    ck["trace"]()


@pytest.mark.parametrize("case", ["", "<testcase><skipped/></testcase>", "<testcase><failure/></testcase>"])
def test_no_incomplete_reports(tmp_path, case):
    path = tmp_path / "report.xml"
    path.write_text(f"<testsuite>{case}</testsuite>")
    with pytest.raises(SystemExit):
        load("quality")["check_report"](path)


def test_targeted_success_cannot_replace_release():
    check = load("checkpoint")["matches"]
    row = [""] * 16
    row[11], row[15] = "tests/test_auth.py", "release"
    assert not check(row, "test", [row[11]])
    assert check(row, "release", [])
    row[15] = "test"
    assert not check(row, "test", ["tests/test_health.py"])
    assert check(row, "test", [row[11]])


def test_offline_guard_denies_network():
    import sitecustomize
    with pytest.raises(PermissionError):
        sitecustomize.deny_network("socket.connect", (None, ("127.0.0.1", 8080)))
    with pytest.raises(PermissionError):
        sitecustomize.deny_network("socket.getaddrinfo", ("example.invalid", 443))
