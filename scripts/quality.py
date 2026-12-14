"""Repeatable offline gates. No live test execution, deployment or real configuration."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCOPE = ("backend/app", "frontend", "plugins", "sync", "scripts", "tests",
         ".dockerignore", "backend/Dockerfile", "backend/requirements.txt", "docker/sync.Dockerfile",
         "pyproject.toml", "docker-compose.yml", ".env.example")
FORBIDDEN = {"worklog", "data", "secrets", ".env", ".git", ".venv", "__pycache__"}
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
    required.update({"backend/requirements.txt", "sync/sync.sh", "sync/filter-rules.txt"})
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


def run(kind, targets):
    preflight()
    if targets and (kind != "test" or any(not re.fullmatch(r"tests/test_[a-z0-9_]+\.py(?:::[a-zA-Z0-9_]+)*", t)
                                          or "system_e2e_live" in t for t in targets)):
        raise SystemExit("Only offline test paths and node IDs are allowed")
    with tempfile.TemporaryDirectory(prefix="dwr-qa-", dir="/private/tmp" if Path("/private/tmp").is_dir() else "/tmp") as tmp:
        dst = Path(tmp).resolve()
        files = copy_workspace(dst)
        for name in ("home", "tmp", "mock-data", "mock-worklog", "secrets"):
            (dst / name).mkdir(mode=0o700)
        env = dict(HOME=str(dst / "home"), TMPDIR=str(dst / "tmp"),
                   PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONPATH=str(dst / "backend"),
                   TZ="Asia/Shanghai", LANG="en_US.UTF-8", WORKLOG_ENV="test", SYNC_ENABLED="false")
        (dst / ".env").write_text(f"WORKLOG_ROOT={dst}/mock-worklog\nWORKLOG_DATA_DIR={dst}/mock-data\n"
                                 f"WORKLOG_PLUGINS_DIR={dst}/plugins\nSYNC_ENABLED=false\n")
        print("Isolated", dst, len(files), hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
              sys.version.split()[0], flush=True)

        def execute(*args):
            subprocess.run(args, env=env, cwd=dst, check=True)

        execute(sys.executable, "-B", "-c", """
from pathlib import Path
from app.config import Settings
s = Settings()
d = Path.cwd()
assert [s.root_path, s.data_path, s.db_path, s.plugins_path] == [
    d/'mock-worklog', d/'mock-data', d/'mock-data/worklog.db', d/'plugins']
assert not s.sync_enabled and not s.webdav_url and not s.llm_api_key
assert not s.backup_key_file_path.exists() and not (d/'backend/data').exists()
print("preflight OK")
""")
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
            execute("docker", "compose", "config", "--quiet")
        if kind in ("collect", "offline", "release"):
            execute(sys.executable, "-B", *PYTEST, "tests", "--collect-only")
        if kind in ("test", "offline", "release"):
            execute(sys.executable, "-B", *PYTEST, *(targets or ["tests"]), "-m", "not system and not e2e")
        if any(not (dst / name).is_file() or digest(dst / name) != sha for name, sha in files.items()):
            raise SystemExit("Test copy source drift")
        current = {os.fsdecode(n) for n in git("ls-files", "-co", "--exclude-standard", "-z",
                                               "--", *SCOPE).split(b"\0") if n}
        if set(files) != current or any((ROOT / name).resolve() != ROOT / name
                                        or digest(ROOT / name) != sha for name, sha in files.items()):
            raise SystemExit("Candidate changed during verification. Re-run the affected gate.")
        print("Gate passed", kind, "source drift 0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=["doctor", "static", "test", "collect", "offline", "compose",
                                         "release", "context", "webdav"])
    parser.add_argument("targets", nargs="*")
    args = parser.parse_args()
    try:
        run(args.kind, args.targets)
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode or 1)
