"""Record non-secret engineering progress. Never invoke a model or inspect runtime data."""
import argparse
from datetime import datetime
import fcntl
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "docs/TASK_CHECKPOINT.md"
STATES = ("COMPLETED", "IMPLEMENTED_UNVERIFIED", "IN_PROGRESS", "PENDING", "BLOCKED", "UNKNOWN")
RELEASE_FILES = {"Makefile", ".gitignore", ".dockerignore", "backend/Dockerfile",
                 "docker/sync.Dockerfile", "backend/requirements.txt", "pyproject.toml",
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
        if name == "docs/TASK_CHECKPOINT.md" or not (manual or re.fullmatch(r"[a-zA-Z0-9_./-]+", name)):
            continue
        if (name not in tree and name not in RELEASE_FILES
                and not name.startswith(("scripts/", "backend/app/", ".agents/", "frontend/",
                                         "tests/", "sync/", "docs/02-architecture/PHASE2_1_B_"))):
            continue
        path = ROOT / name
        if Path(name).is_absolute() or {"data", "worklog", "private", "secrets", ".."}.intersection(Path(name).parts):
            continue
        if (path.suffix not in (".md", ".py", ".js", ".html", ".css", ".sh", ".yml", ".yaml")
                and name not in RELEASE_FILES and not re.fullmatch(r"plugins/[^/]+/plugin\.json", name)):
            continue
        if not path.is_file() or path.resolve() != path or name not in tree:
            yield name
            continue
        data = path.read_bytes()
        digest = hashlib.new("sha256" if len(tree[name]) == 64 else "sha1",
                             f"blob {len(data)}\0".encode() + data).hexdigest()
        if digest != tree[name]:
            yield name


def record(task, status, event, next_step):
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{1,40}", task) or status not in STATES:
        raise ValueError("invalid task/status")
    for field in (event, next_step):
        if (len(field) > 600 or "\n" in field or re.search(
                r"(?i)(://|/Users/|Bearer\s|sk-[a-z0-9_-]{12}|(?:key|pass\w*|secret|token)\s*[:=])", field)):
            raise ValueError("Use short redacted engineering facts only")
    with Path(__file__).open("rb") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        existing = DEST.read_text() if DEST.exists() else ""
        marker = "## 操作流水（上海时间）"
        if existing and marker not in existing:
            raise ValueError("checkpoint format changed, reconcile before saving")
        entries = existing.partition(marker)[2].strip().splitlines()
        now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        ref = "codex/phase21b-local"
        point = git("rev-parse", ref)
        pending = "、".join(pending_paths(point)) or "未发现候选路径"
        rows = (ROOT / "docs/PRODUCT_BACKLOG.md").read_text().splitlines()
        goal = next((r.split("|")[2].strip() for r in rows if r.startswith(f"| {task} |")), "")
        if not goal:
            raise ValueError("Register the redacted user goal in PRODUCT_BACKLOG first")
        header = f"""# 任务检查点 · {task} · {status}

最后更新 {now}。当前阶段及目标见下方最后一条流水和[需求池](PRODUCT_BACKLOG.md)中 {task} 行。

- 用户原始需求摘要：{goal}。
- 授权：按 [AGENTS.md](../AGENTS.md) 实施、隔离测试、审查、文档及本地提交。禁止未授权生产变更、真实数据操作、外传、收费、Push、破坏性 Git 及重大决策变更。异地延期。
- Git：{git('branch', '--show-current')} HEAD {git('rev-parse','HEAD')}。最近本地恢复点 {ref} {point}。基线 52715da。索引独立，工程恢复点不含生产数据。
- 变更文件：本轮已归档路径用 git diff --name-only 52715da {point}，未归档文件需逐字节对照该树并查 git status -uall（含 main 未跟踪项）。详见流水。
- 未归档工程文件（筛选快照，不含检查点自身）为 {pending}。以 Git 全量清单核实其他文件及模式变化。
- 已完成及测试：见流水和[项目状态](PROJECT_STATUS.md)。待办与未完成测试以最近结果及[矩阵](02-architecture/PHASE2_1_B_COMPREHENSIVE_ACCEPTANCE_MATRIX.md)为准。只有开始记录的操作均视为 UNKNOWN，复验前不得登记通过。
- 决策：沿用[决策索引](DECISIONS.md)。生产只读取证，隔离副本运行测试。阻塞：{"见最后一条及下一步" if status == "BLOCKED" else "本步骤无已确认阻塞"}。生产操作需单独授权，异地资源待定。
- 下一步：{next_step}

{marker}

"""
        entries.append(f"- {now} · {task} · {status} · {event}")
        publish(DEST, header + "\n".join(entries) + "\n")
        print(task, status, now, point[:10])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("task")
    parser.add_argument("status", choices=STATES)
    parser.add_argument("event")
    parser.add_argument("next_step")
    record(**vars(parser.parse_args()))
