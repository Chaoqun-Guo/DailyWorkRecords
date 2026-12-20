"""Repeatable offline gates. No live test execution, deployment or real configuration."""
import argparse
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import secrets
import xml.etree.ElementTree as ET
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCOPE = ("backend/app", "frontend", "plugins", "sync", "scripts", "tests",
         ".dockerignore", "backend/Dockerfile", "backend/requirements.txt", "backend/constraints.txt", "docker/sync.Dockerfile",
         "pyproject.toml", "docker-compose.yml", ".env.example")
FORBIDDEN = {"private", "worklog", "data", "secrets", ".env", ".git", ".venv", "__pycache__"}
EXT = {".py", ".js", ".css", ".json", ".html", ".svg", ".txt", ".sh", ".template"}
PYTEST = ("-m", "pytest", "-p", "no:cacheprovider", "-q", "--tb=short")


def git(*args):
    return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=ROOT)


def guard(name):
    path = Path(name)
    if (not path.parts or path.is_absolute() or path.parts[0] == ".." or ".." in path.parts
            or FORBIDDEN.intersection(path.parts) or path.name.startswith(".env") and name != ".env.example"
            or path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".key", ".pem", ".dwrbackup", ".log"}):
        raise SystemExit("Unsafe file in engineering scope")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def preflight():
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Use the project virtual environment")
    for name in (".env", "data/worklog.db", "worklog/private.md", "backend/data/worklog.db",
                 "secrets/backup.key"):
        git("check-ignore", "--no-index", "--", name)
    for name in git("ls-files", "-z").split(b"\0"):
        if name:
            guard(os.fsdecode(name))
    git("diff", "--check")
    git("diff", "--cached", "--check")


def copy_workspace(dst):
    if dst.resolve() != dst or dst.is_relative_to(ROOT) or ROOT.is_relative_to(dst):
        raise SystemExit("Isolation root overlaps the source")
    files = {}
    for entry in git("ls-files", "-co", "--exclude-standard", "-z", "--", *SCOPE).split(b"\0"):
        if not entry:
            continue
        name = os.fsdecode(entry)
        guard(name)
        src = ROOT / name
        if (not src.is_file() or src.resolve() != src or src.stat().st_nlink != 1
                or (name not in SCOPE and src.suffix not in EXT)):
            raise SystemExit("Refusing link or unexpected asset in copy scope")
        target = dst / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, target)
        if digest(src) != digest(target):
            raise SystemExit("Source changed while copying")
        files[name] = digest(target)
    return files


def verify_build_context(dst, files):
    """Explicit local-only check. BuildKit receives empty fixtures and the ignore rules."""
    context = subprocess.check_output(["docker", "context", "show"], text=True).strip()
    host = subprocess.check_output(["docker", "context", "inspect", "--format",
                                    "{{.Endpoints.docker.Host}}", context], text=True).strip()
    if context not in {"desktop-linux", "default"} or not host.startswith("unix://"):
        raise SystemExit("A local Docker socket and built-in builder are required")
    required = {name for name in files if name.startswith(("backend/app/", "frontend/", "plugins/"))}
    required.update({"backend/requirements.txt", "backend/constraints.txt", "sync/sync.sh", "sync/filter-rules.txt"})
    excluded = {
        "data/worklog.db", "worklog/priv.md", "backend/data/worklog.db", "backend/data/foo.json",
        "backend/app/data/example.json", "plugins/a/data/local.json", "plugins/a/secret.key",
        "secrets/key.pem", "plugins/a/__pycache__/xx.pyc", "frontend/.env", "frontend/.env.example",
        "frontend/x.db-wal", "backend/app/old.dwrbackup", "plugins/private/example.js",
        "live-hot-mock/foo.py", "tests/test.py", "docs/foo.md", ".git/config", "sync/local.env",
        "sync/.secret", "backend/app/.hidden.py", "plugins/a/.git/ignore.js", "plugins/a/example.sqlite",
        "frontend/debug.log", "plugins/a/worklog/fake.json", "plugins/a/secrets/key.json",
        "frontend/config.tmp", "plugins/x/backend/data/a.py", "plugins/x/backend/.git/a.py",
        "plugins/x/frontend/.hidden.js", "plugins/x/frontend/live-hot-test/a.js",
        "frontend/js/worklog/name.js", "backend/app/secrets/example.py", "backend/app/private/example.py",
        "plugins/x/backend/__pycache__/a.py", "backend/app/.hidden/sub/test.py", "frontend/js/.hidden/one.js",
    }
    if not required.issubset(files) or required & excluded:
        raise SystemExit("Missing or conflicting build inputs")
    src, out = dst / "synthetic", dst / "export"
    for name in required | excluded:
        path = src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    shutil.copyfile(dst / ".dockerignore", src / ".dockerignore")
    (src / "Dockerfile").write_text("FROM scratch\nCOPY . /\n")
    subprocess.run(["docker", "--context", context, "buildx", "build", "--builder", context,
                    "--pull=false", "--network=none", "--output", f"type=local,dest={out}", "."],
                   cwd=src, check=True)
    found = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()}
    if found != required:
        raise SystemExit(f"Context missing {len(required - found)}, unexpected {len(found - required)}")
    print(f"Build context OK: {len(required)} required, {len(excluded)} excluded")


SUITES = {
    "backend": ("tests",),
    "integration": ("tests",),
    "frontend": ("tests/test_frontend_smoke.py", "tests/test_sidebar_plugin_management.py"),
    "e2e": ("tests/test_import_recovery_browser.py", "tests/test_business_loops.py::test_business_browser",
            "tests/test_pdf_toolkit_browser.py::test_browser_pdf_retry"),
    "consistency": ("tests/test_consistency_and_init_trash.py", "tests/test_integrity_sync.py",
                    "tests/test_mixed_recovery.py", "tests/test_attachment_tx.py",
                    "tests/test_sqlite_connection_lifecycle.py", "tests/test_zip_import_tx_and_recovery.py",
                    "tests/test_system_backup.py", "tests/test_plugin_zip_tx.py"),
}
TEST_GATES = {*SUITES, "test", "offline", "release"}


def check_report(report):
    cases = ET.parse(report).findall(".//testcase")
    skipped = sum(case.find("skipped") is not None for case in cases)
    if not cases or skipped or any(c.find("failure") is not None or c.find("error") is not None for c in cases):
        raise SystemExit(f"Verification incomplete: {len(cases)} cases, {skipped} skipped")
    return f"{len(cases)} passed, 0 skipped, system/e2e live NOT_RUN"


def run(kind, targets):
    summary = ""
    preflight()
    if targets and (kind != "test" or any(not re.fullmatch(r"tests/test_[a-z0-9_]+\.py(?:::[a-zA-Z0-9_]+)*", t)
                                          or "system_e2e_live" in t for t in targets)):
        raise SystemExit("Only offline test paths and node IDs are allowed")
    with tempfile.TemporaryDirectory(prefix="dwr-qa-", dir="/private/tmp" if Path("/private/tmp").is_dir() else "/tmp") as tmp:
        dst = Path(tmp).resolve()
        files = copy_workspace(dst)
        for name in ("home", "tmp", "mock-data", "mock-worklog", "secrets"):
            (dst / name).mkdir(mode=0o700)
        shutil.copyfile(dst / "scripts/offline_guard.py", dst / "backend/sitecustomize.py")
        env = dict(HOME=str(dst / "home"), TMPDIR=str(dst / "tmp"),
                   PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONPATH=str(dst / "backend"),
                   TZ="Asia/Shanghai", LANG="en_US.UTF-8", WORKLOG_ENV="test", SYNC_ENABLED="false")
        key = dst / "secrets" / "isolated.key"
        if kind == "dev":
            key.write_text(secrets.token_hex(32))
            key.chmod(0o600)
        (dst / ".env").write_text(f"WORKLOG_ROOT={dst}/mock-worklog\nWORKLOG_DATA_DIR={dst}/mock-data\n"
                                 f"WORKLOG_PLUGINS_DIR={dst}/plugins\nSYNC_ENABLED=false\n"
                                 f"WORKLOG_BACKUP_KEY_FILE={key}\nWORKLOG_SECRET_KEY={secrets.token_hex(32)}\n"
                                 f"WORKLOG_ADMIN_PASSWORD={secrets.token_urlsafe(20)}\n")
        print("Isolated", dst, len(files), hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
              sys.version.split()[0], flush=True)

        def execute(*args):
            subprocess.run(args, env=env, cwd=dst, check=True)

        execute(sys.executable, "-B", "-c", """
from pathlib import Path
from app.config import Settings
import sys
assert Path(sys.modules["sitecustomize"].__file__) == Path.cwd() / "backend/sitecustomize.py"
s = Settings()
d = Path.cwd()
assert [s.root_path, s.data_path, s.db_path, s.plugins_path] == [
    d/'mock-worklog', d/'mock-data', d/'mock-data/worklog.db', d/'plugins']
assert not s.sync_enabled and not s.webdav_url and not s.llm_api_key
assert s.backup_key_file_path == d/'secrets/isolated.key' and not (d/'backend/data').exists()
assert not s.webdav_pass and s.worklog_env == "test"
print("preflight OK")
""")
        if kind == "dev":
            print("Temporary loopback only. Read WORKLOG_ADMIN_PASSWORD in the isolated .env locally.", flush=True)
            execute(sys.executable, "-B", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "0")
            return
        if kind in ("doctor", "release"):
            execute(sys.executable, "-IB", "-m", "pip", "check")
            execute("node", "--version")
        if kind == "context":
            verify_build_context(dst, files)
        if kind == "webdav":
            host = subprocess.check_output(["docker", "context", "inspect", "--format",
                                            "{{.Endpoints.docker.Host}}"], text=True).strip()
            if not host.startswith("unix://"):
                raise SystemExit("Local Docker socket required")
            execute(sys.executable, "-IB", "scripts/check_webdav.py", host)
        if kind in ("static", "release"):
            for name in files:
                if name.endswith(".py"):
                    ast.parse((dst / name).read_bytes(), filename=name, feature_version=(3, 11))
                if name.endswith(".js"):
                    subprocess.run(["node", "--input-type=module", "--check"], cwd=dst,
                                   input=(dst / name).read_bytes(), env=env, check=True)
            print("Python 3.11 grammar and JS syntax OK")
        if kind in ("compose", "release"):
            execute("docker", "compose", "--env-file", ".env", "-p", "dwr-offline", "config", "--quiet")
        if kind in ("collect", "offline", "release"):
            execute(sys.executable, "-B", *PYTEST, "tests", "--collect-only")
        if kind in TEST_GATES:
            selector = "not system and not e2e"
            if kind == "integration":
                selector += " and integration"
            if kind == "backend":
                selector += " and (api or unit)"
            report = dst / "tmp/report.xml"
            execute(sys.executable, "-B", *PYTEST, *(targets or SUITES.get(kind, ["tests"])),
                    "-m", selector, "--junitxml", str(report), "-rxXs")
            summary = check_report(report)
            print(summary)
        if any(not (dst / name).is_file() or digest(dst / name) != sha for name, sha in files.items()):
            raise SystemExit("Test copy source drift")
        current = {os.fsdecode(n) for n in git("ls-files", "-co", "--exclude-standard", "-z",
                                               "--", *SCOPE).split(b"\0") if n}
        if set(files) != current or any((ROOT / name).resolve() != ROOT / name
                                        or digest(ROOT / name) != sha for name, sha in files.items()):
            raise SystemExit("Candidate changed during verification. Re-run the affected gate.")
        print("Gate passed", kind, "source drift 0")
        return summary


def main():
    # -I excludes the script directory. Only load the adjacent engineering helper.
    sys.path.insert(0, str(ROOT / "scripts"))
    import checkpoint as ck

    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=[*sorted(TEST_GATES), "doctor", "static", "collect", "compose",
                                         "context", "webdav", "dev"])
    parser.add_argument("targets", nargs="*")
    parser.add_argument("--task", action="append", default=[])
    args = parser.parse_args()
    receipts = {}
    if args.task:
        gate = Path(__file__).open("rb")
        fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = ck.tasks()
        if len(set(args.task)) != len(args.task) or (len(args.task) > 1 and args.kind != "release"):
            parser.error("Only distinct release tasks can share one run")
        for tid in args.task:
            row = rows.get(tid)
            if not row or not ck.matches(row, args.kind, args.targets) or row[7] not in (
                    "IN_PROGRESS", "IMPLEMENTED_UNVERIFIED", "VERIFICATION_FAILED"):
                parser.error("Use the registered test scope of an active task")
            receipts[tid] = dict(task=tid, time=ck.now(), status="UNKNOWN", kind=args.kind, exit=None,
                                 group=args.task, contract=ck.contract(row), command=ck.command(row, args.task))
        for tid, receipt in receipts.items():
            ck.publish(ck.receipt(tid), json.dumps(receipt))
    try:
        if args.kind == "release" or receipts:
            ck.trace()
        if receipts:
            before = ck.snapshot(SCOPE, guard)
            environment = ck.environment()
            for receipt in receipts.values():
                receipt.update(fingerprint=before, environment=environment)
        result = run(args.kind, args.targets)
        if receipts:
            after = ck.tasks()
            ck.require(before == ck.snapshot(SCOPE, guard) and environment == ck.environment()
                       and all(ck.contract(after[tid]) == receipt["contract"] and after[tid][7] == rows[tid][7]
                               for tid, receipt in receipts.items()),
                       "Candidate, task or dependencies changed")
            for receipt in receipts.values():
                receipt.update(status="PASS", exit=0, summary=result)
    except (SystemExit, Exception) as exc:
        code = exc.returncode if isinstance(exc, subprocess.CalledProcessError) else 1
        for receipt in receipts.values():
            receipt.update(status="FAIL", exit=code or 1, summary=type(exc).__name__)
        print(f"FAIL {args.kind}: {exc}", file=sys.stderr)
        sys.exit(code or 1)
    finally:
        if receipts:
            for tid, receipt in receipts.items():
                ck.publish(ck.receipt(tid), json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
            gate.close()


if __name__ == "__main__":
    main()
