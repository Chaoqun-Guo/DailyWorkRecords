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
    parser.add_argument("kind", choices=["doctor", "static", "test", "collect", "offline", "compose", "release"])
    parser.add_argument("targets", nargs="*")
    args = parser.parse_args()
    try:
        run(args.kind, args.targets)
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode or 1)
