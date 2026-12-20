"""Record non-secret engineering progress. Never invoke a model or inspect runtime data."""
import argparse
from datetime import datetime
import fcntl
import hashlib
import json
import platform
import runpy
import importlib.metadata
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "docs/.checkpoint.json"
STATES = "PENDING IN_PROGRESS IMPLEMENTED_UNVERIFIED VERIFICATION_FAILED VERIFIED BLOCKED DEFERRED UNKNOWN CLOSED".split()
TYPES = "FEATURE ENHANCEMENT BUG REFACTOR SECURITY PERFORMANCE TECH_DEBT MAINTENANCE RELEASE AUDIT".split()
SKILLS = ("development", "maintenance", "verification", "release")
DOCS = ["README.md", "AGENTS.md", "CHANGELOG.md", "Makefile", ".gitignore",
        *("docs/" + name + ".md" for name in ("REQUIREMENTS", "ARCHITECTURE", "DECISIONS",
                                             "DEVELOPMENT", "QUALITY", "OPERATIONS",
                                             "PLUGIN_SDK", "USER_GUIDE")),
        *(".agents/skills/dwr-" + name + "/SKILL.md" for name in SKILLS)]
RELEASE_FILES = {"Makefile", ".gitignore", ".dockerignore", "backend/Dockerfile",
                 "docker/sync.Dockerfile", "backend/requirements.txt", "backend/constraints.txt", "pyproject.toml",
                 "sync/filter-rules.txt", "frontend/manifest.json", "frontend/icon.svg"}


def git(*args):
    return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=ROOT, text=True).strip()


def publish(dest, text):
    with tempfile.NamedTemporaryFile(mode="w", dir=dest.parent, encoding="utf8",
                                     prefix=".checkpoint.tmp.", delete=False) as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, dest)
    fd = os.open(dest.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def pending_paths(point):
    """Compare engineering blobs even when main still treats them as untracked."""
    tree = {}
    for entry in git("ls-tree", "-rz", point).split("\0"):
        if "\t" in entry:
            info, name = entry.split("\t", 1)
            tree[name] = info.split()[-1]
    names = git("ls-files", "-co", "--exclude-standard", "-z").split("\0")
    for name in sorted(set(names).union(tree)):
        manual = name in tree and re.fullmatch(r"docs/[\w（）.~\-]+\.md", name)
        if name in ("docs/TASK_CHECKPOINT.md", "docs/.checkpoint.json") or not (manual or re.fullmatch(r"[a-zA-Z0-9_./-]+", name)):
            continue
        if (name not in tree and name not in RELEASE_FILES and name not in DOCS and name != "docs/PROJECT_STATE.md"
                and not name.startswith(("scripts/", "backend/app/", ".agents/", "frontend/",
                                         "tests/", "sync/", "plugins/", "docs/evidence/"))):
            continue
        path = ROOT / name
        if Path(name).is_absolute() or {"data", "worklog", "private", "secrets", ".."}.intersection(Path(name).parts):
            continue
        if (path.suffix not in (".md", ".py", ".js", ".html", ".css", ".sh", ".yml", ".yaml")
                and name not in RELEASE_FILES and not name.startswith("docs/evidence/") and not re.fullmatch(r"plugins/[^/]+/plugin\.json", name)):
            continue
        if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1 or name not in tree:
            yield name
            continue
        data = path.read_bytes()
        digest = hashlib.new("sha256" if len(tree[name]) == 64 else "sha1",
                             f"blob {len(data)}\0".encode() + data).hexdigest()
        if digest != tree[name]:
            yield name


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe_text(value):
    require(isinstance(value, str) and 0 < len(value.strip()) <= 600 and not re.search(
        r"(?i)([\n\r]|://|/Users/|Bearer\s|sk-[a-z0-9_-]{12}|(?:key|pass\w*|secret|token)\s*[:=])", value),
        "Use short redacted engineering facts only")
    return value


def local(name):
    path = ROOT / name
    require(not {"data", "worklog", "secrets", "private", ".git", ".env"}.intersection(Path(name).parts)
            and not Path(name).is_absolute() and ".." not in path.parts and path.resolve() == path
            and path.is_file() and path.stat().st_nlink == 1, f"Missing or unsafe input: {name}")
    return path


def now():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def rows(filename, prefix, count):
    result = {}
    for line in local("docs/" + filename + ".md").read_text().splitlines():
        if not line.startswith("|") or line.startswith(("|---", "|任务|", "|需求|")):
            continue
        if prefix == "R" and re.match(r"^\|(?:编号|[FN]-[0-9]+)\|", line):
            continue
        fields = [x.strip() for x in line.strip("|").split("|")]
        key = fields[0]
        require(re.fullmatch(prefix + r"-[0-9]+", key) and key not in result and
                len(fields) == count and all(fields), f"Malformed/duplicate {filename} row {key}")
        result[key] = fields
    require(result, "Missing registry")
    return result


def tasks():
    return rows("PROJECT_STATE", "T", 16)


def snapshot(scope, guard=None):
    """Fingerprint candidate code, configuration, tooling and authoritative rules."""
    h = hashlib.sha256()
    paths = set(DOCS)
    paths.update(filter(None, git("ls-files", "-co", "--exclude-standard", "-z", "--", *scope).split("\0")))
    for name in sorted(paths):
        if guard and name not in DOCS:
            guard(name)
        f = local(name)
        h.update(f"{name}\0{f.stat().st_mode & 0o111}\0".encode())
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def environment():
    packages = sorted((dist.name, dist.version) for dist in importlib.metadata.distributions())
    return dict(python=platform.python_version(), os=platform.system(), arch=platform.machine(),
                packages=hashlib.sha256(json.dumps(packages).encode()).hexdigest())


def receipt(task):
    require(re.fullmatch(r"T-[0-9]+", task), "Invalid task")
    return ROOT / f"docs/.gate-{task}.json"


def matches(row, kind, targets):
    return (kind == row[15] and kind in {"release", "offline", "integration", "e2e", "frontend",
                                         "backend", "consistency", "test"}
            and re.fullmatch(r"tests/test_[a-z0-9_]+\.py", row[11])
            and "system_e2e_live" not in row[11]
            and targets == ([row[11]] if kind == "test" else []))


def command(row, group=None):
    if group is None:
        group = [row[0]]
    require(isinstance(group, list) and row[0] in group
            and all(isinstance(t, str) and re.fullmatch(r"T-[0-9]+", t) for t in group)
            and len(set(group)) == len(group) and (len(group) == 1 or row[15] == "release"),
            "Invalid release group")
    flags = " ".join("--task " + tid for tid in group)
    target = " " + row[11] if row[15] == "test" else ""
    return f".venv/bin/python -IB scripts/quality.py {row[15]}{target} {flags}"


def contract(row):
    # Keep changing progress, deployment and review fields outside the test identity.
    fields = row[:7] + row[10:12] + [row[15]]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def validate(row, evidence):
    tid, req, _, _, _, _, criterion, _, _, _, code, test, *_ = row
    require(evidence["task"] == tid and evidence["requirement"] == req and
            evidence["criterion"] == criterion and evidence["implementation"] == code and
            evidence["test"] == test, "Evidence trace mismatch")
    run = evidence["run"]
    require(run["task"] == tid and run["status"] == "PASS" and type(run["exit"]) is int
            and run["exit"] == 0 and run["kind"] == row[15]
            and run["contract"] == contract(row) and run["command"] == command(row, run.get("group")) and run["environment"] and run["summary"]
            and re.fullmatch("[0-9a-f]{64}", run["fingerprint"])
            and datetime.fromisoformat(run["time"]).tzinfo, "Missing or failed test receipt")
    require(evidence["boundary"].strip() and evidence["review"].strip(), "Review and boundary required")
    gates = evidence["gates"]
    require(set(gates) == {f"G{i:02}" for i in range(1, 19)}, "Require G01–G18")
    for key, value in gates.items():
        allowed = ("PASS ",) if key in {"G01", "G09", "G11", "G14", "G16", "G17", "G18"} else ("PASS ", "N/A ")
        require(value.startswith(allowed) and value.split(" ", 1)[1].strip(), f"Unverified {key}")


def fresh(tid, evidence):
    run = evidence["run"]
    last = json.loads(local(f"docs/.gate-{tid}.json").read_text())
    require(last == run, "Latest local receipt missing, failed or superseded")
    qa = runpy.run_path(str(local("scripts/quality.py")))
    require(run["fingerprint"] == snapshot(qa["SCOPE"], qa["guard"]) and run["environment"] == environment(),
            "Stale evidence: re-run verification")


def check_catalog(requirements, manual, architecture, plugins, pages, routers, variables, previous=""):
    """Check maintained inventories, not arbitrary Markdown examples or runtime data."""
    for prefix, minimum in (("F", 164), ("N", 18)):
        ids = re.findall(rf"^\|{prefix}-(\d+)\|", requirements, re.M)
        prior = set(re.findall(rf"^\|{prefix}-(\d+)\|", previous, re.M))
        require(len(set(map(int, ids))) == len(ids) and prior.issubset(ids)
                and all(f"{n:02}" in ids for n in range(1, minimum + 1)),
                f"Missing or duplicate {prefix} requirement")
    entries = re.findall(r"^\|F-\d+\|`([a-z0-9-]+)`\|([^|]+)\|", requirements, re.M)
    require(len(entries) == len(plugins) and dict(entries) == plugins, "Plugin catalog drift")
    for page in pages:
        require(re.search(rf"`#/{re.escape(page)}(?:`|/|[?])", manual), f"Undocumented UI route: {page}")
    for module in routers:
        require(f"|{module}|" in architecture, f"Undocumented router: {module}")
    require(not variables, "Missing operations settings: " + ", ".join(sorted(variables)))


def check_manual_names(paths):
    for path in paths:
        require(re.fullmatch(r"docs/[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*\.md", path),
                "Invalid project manual filename. Use UPPER_SNAKE_CASE.md in docs/")


def documentation_trace():
    # Check registered manuals and tracked files, never inspect private untracked notes.
    managed = {p for p in DOCS if p.startswith("docs/")} | {"docs/PROJECT_STATE.md"}
    tracked = {p for p in git("ls-files", "-z", "--", "docs").split("\0")
               if re.fullmatch(r"docs/[^/]+\.md", p, re.I) and (ROOT / p).exists()}
    check_manual_names(managed | tracked)
    require(tracked <= managed, "Register new project manuals in checkpoint.DOCS")

    def read(name):
        return local(name).read_text(encoding="utf-8")

    plugins = {}
    pages = set()

    def routes(path):
        pages.update(re.findall(r"""\bregisterRoute\(\s*["']([^"']+)["']""", read(path)))

    routes("frontend/js/app.js")
    manifests = git("ls-files", "-co", "--exclude-standard", "-z", "--", "plugins/*/plugin.json")
    for path in filter(None, manifests.split("\0")):
        if not re.fullmatch(r"plugins/[a-z0-9-]+/plugin\.json", path):
            continue
        info = json.loads(read(path))
        pid = Path(path).parent.name
        require(info["id"] == pid, "Manifest ID differs from directory")
        plugins[pid] = info["name"]
        entry = (info.get("frontend") or {}).get("entry")
        if entry:
            require(not Path(entry).is_absolute(), "Invalid frontend entry")
            routes(f"plugins/{pid}/{entry}")

    routers = {p.stem for p in (ROOT / "backend/app/routers").glob("*.py") if p.name != "__init__.py"}
    settings = set(re.findall(r'alias="([A-Z_0-9]+)"', read("backend/app/config.py")))
    settings.update(re.findall(r"\$\{([A-Z_0-9]+)", read("docker-compose.yml")))
    settings.discard("HOME")
    documented = set(re.findall(r"\b[A-Z_0-9]+\b", read("docs/OPERATIONS.md")))
    check_catalog(read("docs/REQUIREMENTS.md"), read("docs/USER_GUIDE.md"),
                  read("docs/ARCHITECTURE.md"), plugins, pages, routers, settings - documented,
                  git("show", "HEAD:docs/REQUIREMENTS.md"))


def check_documentation(row, evidence):
    """Only new engineering closures require an implementation-linked manual delta."""
    if row[2] in ("AUDIT", "RELEASE"):
        return
    paths = evidence.get("documentation")
    manuals = {p for p in DOCS if p.startswith("docs/") and p.endswith(".md")}
    require(isinstance(paths, list) and paths and all(p in manuals for p in paths),
            "Missing authoritative documentation changes")
    if row[2] == "FEATURE":
        require("docs/REQUIREMENTS.md" in paths, "Feature needs requirements")
    commit = evidence.get("implementationCommit", "")
    require(bool(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit)), "Missing implementation commit")
    base = evidence.get("documentationBase", commit + "^")
    require(base == commit + "^" or bool(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base)),
            "Invalid documentation base")
    require(commit == git("rev-parse", "HEAD"), "Implementation commit must be current HEAD")
    require(evidence["gates"]["G15"].startswith("PASS "), "G15 must pass for development")
    git("merge-base", "--is-ancestor", base, commit)
    subjects = git("log", "--format=%s", f"{base}..{commit}").splitlines()
    task_id = rf"(?<![A-Za-z0-9]){re.escape(row[0])}(?![A-Za-z0-9])"
    require(subjects and all(re.search(task_id, title) for title in subjects),
            "Documentation range must contain only commits for this task")
    changed = git("diff", "--no-renames", "--diff-filter=AM", "--name-only", "-z", base, commit, "--", *paths)
    require(set(paths) <= set(changed.split("\0")), "Declared manual not changed in implementation")
    for name in paths:
        require(git("rev-parse", f"{commit}:{name}") == git("hash-object", "--", name),
                f"Uncommitted manual changes: {name}")


def close(tid):
    with local("scripts/quality.py").open("rb") as gate, Path(__file__).open("rb") as mutex:
        fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(mutex, fcntl.LOCK_EX)
        trace()
        row = tasks()[tid]
        require(row[7] in ("IMPLEMENTED_UNVERIFIED", "VERIFIED"), "Not ready for closure")
        evidence = json.loads(local(f"docs/evidence/{tid}.json").read_text())
        validate(row, evidence)
        fresh(tid, evidence)
        check_documentation(row, evidence)
        path = local("docs/PROJECT_STATE.md")
        lines = path.read_text().splitlines(keepends=True)
        idx, = [i for i, line in enumerate(lines) if line.startswith(f"|{tid}|")]
        row[7], row[12], row[14] = "CLOSED", tid + ".json", "本项停止，等待新授权"
        lines[idx] = "|" + "|".join(row) + "|\n"
        publish(path, "".join(lines))
        print("CLOSED", tid)


def trace():
    if "docs/REQUIREMENTS.md" in DOCS:
        documentation_trace()
    for name in [*DOCS, "docs/PROJECT_STATE.md"]:
        path = local(name)
        if name.endswith(".md"):
            for link in re.findall(r"\]\(([^ )]+)\)", path.read_text()):
                if not link.startswith(("https://", "#")):
                    require((path.parent / link.split("#")[0]).is_file(), f"Broken link in {name}: {link}")
    rules = local("AGENTS.md").read_text()
    require(len(rules.encode()) <= 32768 and not (ROOT / "AGENTS.override.md").exists(), "Check rule scope")
    for skill in SKILLS:
        name = "dwr-" + skill
        body = local(f".agents/skills/{name}/SKILL.md").read_text()
        require(name in rules and body.startswith(f"---\nname: {name}\ndescription: ") and
                "\n---\n" in body[4:], f"Invalid skill: {name}")
    requirements = rows("REQUIREMENTS", "R", 4)
    registry = tasks()
    for tid, row in registry.items():
        _, req, kind, priority, _, _, _, status, user, prod, code, test, ref, *_ = row
        require(req in requirements and kind in TYPES and priority in ("P0", "P1", "P2", "P3")
                and status in STATES and user in ("NOT_REVIEWED", "ACCEPTED", "REJECTED", "DEFERRED",
                                                   "WAIVED", "UNKNOWN")
                and prod in ("NOT_DEPLOYED", "DEPLOYED", "ROLLED_BACK", "UNKNOWN"), f"Invalid {tid}")
        local(code)
        local(test)
        require(row[15] in ("release", "test", "offline", "backend", "integration", "e2e", "frontend", "consistency"),
                "Unknown mandatory suite")
        require(ref in {"NONE", tid + ".json"}, "Unexpected evidence filename")
        if ref != "NONE":
            evidence = json.loads(local("docs/evidence/" + ref).read_text())
            require(evidence["task"] == tid, "Evidence belongs to a different task")
        if status in {"CLOSED", "VERIFIED"}:
            require(ref != "NONE", "Missing acceptance evidence")
            validate(row, evidence)
            # Historical results stay scoped to their recorded fingerprints.
            historical = git("ls-tree", "--name-only", "HEAD", "--", "docs/evidence/" + ref)
            old = git("show", "HEAD:docs/PROJECT_STATE.md").splitlines() if historical else []
            original = next((line.strip("|").split("|") for line in old if line.startswith(f"|{tid}|")), None)
            if (not original or len(original) != 16 or original[7] != status or original[12] != ref
                    or contract(original) != contract(row) or git("diff", "HEAD", "--", historical)):
                fresh(tid, evidence)
                check_documentation(row, evidence)
    print(f"Trace OK: {len(requirements)} requirements, {len(registry)} tasks")


def tree_state(head):
    paths = list(pending_paths(head))
    h = hashlib.sha256()
    for name in paths:
        path = ROOT / name
        h.update(name.encode())
        if path.is_file() and path.resolve() == path and path.stat().st_nlink == 1:
            h.update(hashlib.sha256(path.read_bytes()).digest())
    h.update(git("status", "--porcelain", "-uall").encode())
    return dict(paths=paths, changes=h.hexdigest())


def record(task, status, event, next_step, *, done="见最近事件", tests="UNKNOWN",
           remaining="待执行适用门禁", blocked="无", decision="见 docs/DECISIONS.md",
           scope="AGENTS.md 本地工程范围，无生产和外传授权", request=None):
    for value in (event, next_step, done, tests, remaining, blocked, decision, scope):
        safe_text(value)
    with Path(__file__).open("rb") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        row = tasks()[task]
        require(status in STATES and row[7] == status, "Checkpoint must match task state")
        if status in ("VERIFIED", "CLOSED"):
            trace()
        previous = json.loads(local("docs/.checkpoint.json").read_text()) if DEST.exists() else {}
        history = previous.get("events", [])[-7:] if previous.get("task") == task else []
        head = git("rev-parse", "HEAD")
        point = dict(task=task, request=safe_text(request or row[4]), goal=row[6], authorization=scope,
                     step=event, done=done, pending=remaining, branch=git("branch", "--show-current"),
                     head=head, recovery=head, **tree_state(head), tests=tests,
                     decision=decision, blocked=blocked, next=next_step, updated=now(),
                     events=history + [event])
        require(DEST.parent.resolve() == DEST.parent, "Unsafe checkpoint directory")
        publish(DEST, json.dumps(point, ensure_ascii=False, indent=2) + "\n")
        print(task, status, point["updated"], head[:12])


def resume():
    registry = tasks()
    head = git("rev-parse", "HEAD")
    print(git("log", "-1", "--oneline"), git("status", "-sb", "-uall"))
    active = [row[0] for row in registry.values() if row[7] in
              ("IN_PROGRESS", "IMPLEMENTED_UNVERIFIED", "VERIFICATION_FAILED", "VERIFIED")]
    print("Review active tasks:", active)
    if not DEST.exists():
        print("No local checkpoint. Reconcile registry, authorization, diff and Git before acting.")
        return
    try:
        point = json.loads(local("docs/.checkpoint.json").read_text())
        row = registry[point["task"]]
        require(all(point.get(key) for key in ("head", "updated", "next")), "Incomplete checkpoint")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise SystemExit("DRIFT: reconcile the damaged or archived checkpoint with Git and registry") from exc
    print(point["task"], row[7], point["updated"])
    if (point["head"] != head or point.get("branch") != git("branch", "--show-current")
            or point.get("changes") != tree_state(head)["changes"]):
        print("DRIFT: reconcile actual Git and evidence before resuming")
    if row[7] in ("CLOSED", "BLOCKED", "DEFERRED", "PENDING", "UNKNOWN"):
        print("STOP: no automatic execution for this task")
    else:
        print(json.dumps(point, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("resume")
    commands.add_parser("trace")
    commands.add_parser("close").add_argument("task")
    save = commands.add_parser("save")
    for arg in ("task", "event", "next_step"):
        save.add_argument(arg)
    for arg in ("request", "scope", "done", "tests", "remaining", "decision", "blocked"):
        save.add_argument("--" + arg, required=True)
    args = vars(parser.parse_args())
    action = args.pop("action")
    if action == "save":
        record(status=tasks()[args["task"]][7], **args)
    elif action == "close":
        close(args["task"])
    elif action == "resume":
        resume()
    else:
        trace()
