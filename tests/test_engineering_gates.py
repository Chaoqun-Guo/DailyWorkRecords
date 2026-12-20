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
    changed = inputs | {"docs/OPERATIONS.md"}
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
    with pytest.raises(ValueError, match="documentation"):
        ck["close"]("T-1")
    assert "CLOSED" not in registry.read_text()
    manual = "docs/DEVELOPMENT.md"
    (tmp_path / manual).write_text("fixture")
    monkeypatch.setitem(ctx, "DOCS", [manual])
    def fixture_git(op, *args):
        if op == "rev-parse" and args == ("HEAD",):
            return "b" * 40
        return {"diff": manual, "log": "fix(T-1): fixture"}.get(op, "")

    monkeypatch.setitem(ctx, "git", fixture_git)
    run["fingerprint"] = ck["snapshot"](())
    ck["receipt"]("T-1").write_text(json.dumps(run))
    evidence.update(documentation=[manual], implementationCommit="b" * 40)
    path.write_text(json.dumps(evidence))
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


def test_documentation_catalog_guards():
    check = load("checkpoint")["check_catalog"]
    rows = [f"|F-{n:02}|name|P0|goal|" for n in range(1, 165)]
    rows += [f"|N-{n:02}|goal|" for n in range(1, 19)]
    rows[147] = "|F-148|`sample`|示例|入口|"
    spec = "\n".join(rows)
    args = [spec, "`#/sample`", "|system|健康|", {"sample": "示例"}, {"sample"}, {"system"}, set()]
    check(*args)
    with pytest.raises(ValueError, match="F requirement"):
        check(*args, previous=spec + "\n|F-165|later|new|goal|")
    with pytest.raises(ValueError, match="F requirement"):
        check(spec.replace("F-164", "F-165"), *args[1:])
    for i, bad in [(0, spec.replace("F-01", "F-02")), (0, spec.replace("N-18", "N-19")),
                   (1, "`#/sample-new`"), (2, "|systems|健康|"), (3, {"new": "示例"}),
                   (6, {"NEW_SETTING"})]:
        with pytest.raises(ValueError):
            check(*args[:i], bad, *args[i + 1:])


def test_documentation_requires_real_changes(monkeypatch):
    check = load("checkpoint")["check_documentation"]
    row = ["T-123", "R-01", "FEATURE"]
    path = "docs/REQUIREMENTS.md"
    evidence = {"implementationCommit": "a" * 40}
    for paths in ([], ["CHANGELOG.md"], ["docs/PROJECT_STATE.md"], ["docs/USER_GUIDE.md"]):
        with pytest.raises(ValueError):
            check(row, dict(evidence, documentation=paths))
    evidence["documentation"] = [path]
    evidence["gates"] = {"G15": "PASS manual verified"}
    replies = {"diff": "", "merge-base": "", "hash-object": "later", "rev-parse": "original",
               "log": "fix(T-123): example"}
    head = "c" * 40

    def fake_git(op, *args):
        if op == "rev-parse" and args == ("HEAD",):
            return head
        return replies[op]

    monkeypatch.setitem(check.__globals__, "git", fake_git)
    with pytest.raises(ValueError, match="current HEAD"):
        check(row, evidence)
    head = evidence["implementationCommit"]
    with pytest.raises(ValueError, match="G15"):
        check(row, dict(evidence, gates={"G15": "N/A unrelated"}))
    with pytest.raises(ValueError, match="not changed"):
        check(row, evidence)
    replies["diff"] = path + "\0"
    with pytest.raises(ValueError, match="Uncommitted"):
        check(row, evidence)
    replies["hash-object"] = "original"
    check(row, evidence)
    evidence["documentationBase"] = "b" * 40
    replies["log"] += "\ndocs(T-1234): unrelated prior task"
    with pytest.raises(ValueError, match="only commits"):
        check(row, evidence)


def test_project_manual_filenames():
    ck = load("checkpoint")
    check = ck["check_manual_names"]
    check(["docs/PROJECT_STATE.md", "docs/PLUGIN_SDK.md", "docs/USER_GUIDE.md"])
    for name in ("手册", "user-guide", "User_Guide", "DOC__NAME"):
        with pytest.raises(ValueError, match="manual filename"):
            check([f"docs/{name}.md"])


def test_release_images_and_constraints_match():
    root = Path(__file__).resolve().parents[1]
    backend = (root / "backend/Dockerfile").read_text()
    sync = (root / "docker/sync.Dockerfile").read_text().splitlines()[0].split()[1]
    assert "@sha256:" in sync and "@sha256:" in backend.splitlines()[0]
    assert sync in (root / "docker-compose.yml").read_text()
    assert sync in (root / "scripts/check_webdav.py").read_text()
    assert "-c constraints.txt" in backend
    from packaging.requirements import Requirement
    pins = {}
    for line in (root / "backend/constraints.txt").read_text().splitlines():
        if line and not line.startswith("#"):
            name, version = line.split("==")
            assert name.lower() not in pins
            pins[name.lower()] = version
    for line in (root / "backend/requirements.txt").read_text().splitlines():
        if line and not line.startswith("#"):
            req = Requirement(line)
            assert pins[req.name.lower()] in req.specifier


def test_release_group_requires_membership_and_exact_scope():
    ck = load("checkpoint")
    row = ["T-3"] + [""] * 14 + ["release"]
    assert ck["command"](row, ["T-2", "T-3"]).endswith("release --task T-2 --task T-3")
    for invalid in ([], ["T-2"], ["T-3", "T-3"], ["T-3", "bad"]):
        with pytest.raises(ValueError):
            ck["command"](row, invalid)
    row[15] = "test"
    with pytest.raises(ValueError):
        ck["command"](row, ["T-2", "T-3"])


def test_collection_requires_known_layers(request):
    from types import SimpleNamespace
    from tests.conftest import TEST_LAYERS, pytest_collection_modifyitems

    assert all(any(m.name in TEST_LAYERS for m in item.iter_markers()) for item in request.session.items)
    new = SimpleNamespace(fspath="test_unassigned.py", nodeid="unassigned",
                          iter_markers=lambda: iter([pytest.mark.asyncio.mark]))
    with pytest.raises(pytest.UsageError, match="Missing DWR test layer"):
        pytest_collection_modifyitems([new])
    new.iter_markers = lambda: iter([pytest.mark.unit.mark])
    pytest_collection_modifyitems([new])
