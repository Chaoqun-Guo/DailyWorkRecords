"""Git Activity Sync plugin: fetch remote commits or parse git log, synthesize worklog, and save."""

from __future__ import annotations

import email.utils
import ipaddress
import re
import socket
import urllib.parse
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.record import RecordCreate
from app.utils.time_utils import get_tz, now_dt, parse_date, today_str

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ONELINE_RE = re.compile(r"^([0-9a-fA-F]{6,40})\s+(?:\[(\d{4}-\d{2}-\d{2})\]\s+)?(.+)$")
STD_COMMIT_RE = re.compile(r"^commit\s+([0-9a-fA-F]{6,40})(?:\s+\(.*\))?$")
CONVENTIONAL_RE = re.compile(r"^([a-zA-Z]+)(?:\([^)]+\))?!?:\s*(.+)$")
FETCH_TIMEOUT = 15.0
MAX_REDIRECTS = 3

CATEGORY_META = {
    "feat": "✨ 新功能与特性",
    "fix": "🐛 问题修复",
    "refactor": "♻️ 重构与优化",
    "docs": "📝 文档更新",
    "other": "🔧 其他开发提交",
}


class FetchRemoteRequest(BaseModel):
    repo: str = ""
    since_date: str | None = None
    until_date: str | None = None
    provider: str | None = None
    api_base: str | None = None


class ParseLogRequest(BaseModel):
    raw_log: str = Field(..., min_length=1)
    repo_name: str = ""


class CommitItem(BaseModel):
    sha: str = ""
    short_sha: str = ""
    date: str = ""
    author: str = ""
    message: str = ""
    category: str = ""


class SynthesizeRequest(BaseModel):
    repo_name: str = ""
    date: str | None = None
    commits: list[CommitItem] = Field(default_factory=list)
    use_ai: bool = True


class SaveRecordRequest(BaseModel):
    repo_name: str = ""
    date: str | None = None
    title: str = ""
    content: str = ""
    project_id: str | None = None
    tags: list[str] = Field(default_factory=lambda: ["Git动态", "开发进度"])


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_http_url(raw_url: str) -> str:
    """Validate Git API base URL and confirm DNS resolves only to public IPs."""
    url = (raw_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AppError("E-3001", "Git API 基础地址必须是合法的 http/https URL", status_code=400)

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname == "localhost" or hostname.endswith((".local", ".internal")):
        raise AppError("E-4003", "出于安全限制，禁止访问内网或本机 Git 服务地址", status_code=400, detail=hostname)

    try:
        if _is_forbidden_ip(hostname):
            raise AppError("E-4003", "出于安全限制，禁止访问内网或保留 IP", status_code=400, detail=hostname)
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError("E-5001", f"无法解析 Git 平台域名: {hostname}", status_code=400) from exc

    if not infos:
        raise AppError("E-5001", f"Git 平台域名无可用解析地址: {hostname}", status_code=400)

    for info in infos:
        ip_str = info[4][0]
        if _is_forbidden_ip(ip_str):
            raise AppError("E-4003", "出于安全限制，目标域名解析为内网或保留 IP", status_code=400, detail=ip_str)

    return url


def _resolve_date(raw_date: str | None, tz: str) -> str:
    if raw_date is None or not raw_date.strip():
        return today_str(tz)
    cleaned = raw_date.strip()
    if not DATE_RE.match(cleaned):
        raise AppError("E-3001", "日期格式无效，请使用 YYYY-MM-DD", status_code=400)
    try:
        parse_date(cleaned)
    except ValueError as exc:
        raise AppError("E-3001", "日期不存在，请检查年月日", status_code=400) from exc
    return cleaned


def _classify_commit(message: str) -> str:
    first_line = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    m = CONVENTIONAL_RE.match(first_line)
    if m:
        prefix = m.group(1).lower()
        if prefix == "feat":
            return "feat"
        if prefix in ("fix", "bugfix", "hotfix"):
            return "fix"
        if prefix in ("refactor", "perf", "style"):
            return "refactor"
        if prefix == "docs":
            return "docs"
        return "other"
    lower = first_line.lower()
    if lower.startswith(("add ", "feat", "新增", "实现", "支持")):
        return "feat"
    if lower.startswith(("fix", "bug", "修复", "解决")):
        return "fix"
    if lower.startswith(("refactor", "opt", "重构", "优化")):
        return "refactor"
    if lower.startswith(("doc", "readme", "文档")):
        return "docs"
    return "other"


def _parse_any_date_to_ymd(raw_ts: str, tz_name: str, fallback: str) -> str:
    val = (raw_ts or "").strip()
    if not val:
        return fallback
    if DATE_RE.match(val[:10]):
        try:
            parse_date(val[:10])
            # Check full ISO timestamp for timezone conversion
            if "T" in val:
                iso_val = val.replace("Z", "+00:00")
                dt = datetime.fromisoformat(iso_val)
                if dt.tzinfo is not None:
                    return dt.astimezone(get_tz(tz_name)).date().isoformat()
                return dt.date().isoformat()
            return val[:10]
        except ValueError:
            pass
    try:
        dt = email.utils.parsedate_to_datetime(val)
        if dt.tzinfo is not None:
            return dt.astimezone(get_tz(tz_name)).date().isoformat()
        return dt.date().isoformat()
    except Exception:
        pass
    m = re.search(r"(\d{4}-\d{2}-\d{2})", val)
    if m:
        return m.group(1)
    return fallback


def _group_commits_by_date(commits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for c in commits:
        buckets.setdefault(c["date"], []).append(c)
    groups = [{"date": d, "commits": buckets[d]} for d in sorted(buckets.keys(), reverse=True)]
    return groups


def _validate_repo_slug(raw_repo: str) -> str:
    repo = (raw_repo or "").strip().strip("/")
    if not repo or "/" not in repo or ".." in repo or any(ch.isspace() for ch in repo):
        raise AppError("E-3001", "请输入合法的仓库标识（格式如 owner/repo）", status_code=400)
    parts = [p for p in repo.split("/") if p]
    if len(parts) < 2:
        raise AppError("E-3001", "仓库路径必须包含命名空间与仓库名（如 owner/repo）", status_code=400)
    return "/".join(parts)


def _fetch_remote_commits(
    ctx: PluginContext,
    provider: str,
    api_base: str,
    repo: str,
    token: str,
    since_date: str,
    until_date: str,
    tz_name: str,
) -> list[dict[str, Any]]:
    base = validate_public_http_url(api_base)
    since_iso = f"{since_date}T00:00:00Z"
    until_iso = f"{until_date}T23:59:59Z"

    headers: dict[str, str] = {"User-Agent": "WorklogGitActivitySync/1.0"}
    params: dict[str, Any] = {"since": since_iso, "until": until_iso}

    if provider == "github":
        parts = repo.split("/")
        owner, name = parts[0], "/".join(parts[1:])
        url = f"{base}/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}/commits"
        headers["Accept"] = "application/vnd.github+json"
        params["per_page"] = 50
        if token:
            headers["Authorization"] = f"Bearer {token}"
    elif provider == "gitea":
        parts = repo.split("/")
        owner, name = parts[0], "/".join(parts[1:])
        url = f"{base}/api/v1/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}/commits"
        headers["Accept"] = "application/json"
        params["limit"] = 50
        if token:
            headers["Authorization"] = f"token {token}"
    elif provider == "gitlab":
        encoded_proj = urllib.parse.quote(repo, safe="")
        url = f"{base}/api/v4/projects/{encoded_proj}/repository/commits"
        headers["Accept"] = "application/json"
        params["per_page"] = 50
        if token:
            headers["PRIVATE-TOKEN"] = token
    else:
        raise AppError("E-3001", f"不支持的 Git 平台类型: {provider}", status_code=400)

    current_url = validate_public_http_url(url)
    current_params: dict[str, Any] | None = params

    with ctx.http.client(timeout=FETCH_TIMEOUT) as client:
        resp: httpx.Response | None = None
        for _hop in range(MAX_REDIRECTS + 1):
            try:
                resp = client.get(current_url, params=current_params, headers=headers)
            except httpx.HTTPError as exc:
                raise AppError(
                    "E-5001",
                    f"请求远程 Git 平台失败: {type(exc).__name__}",
                    status_code=502,
                ) from exc

            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if not loc:
                    raise AppError("E-5001", "Git API 重定向目标为空", status_code=502)
                target = validate_public_http_url(urllib.parse.urljoin(current_url, loc))
                if token and urllib.parse.urlsplit(target)[:2] != urllib.parse.urlsplit(current_url)[:2]:
                    raise AppError("E-4003", "禁止携带令牌跨源跳转", status_code=403)
                current_url = target
                current_params = None
                continue
            break

    if resp is None:
        raise AppError("E-5001", "Git API 重定向次数过多", status_code=502)

    if resp.status_code == 401:
        raise AppError("E-4002", "Git 平台鉴权失败 (401)，请检查 PAT 访问令牌", status_code=401)
    if resp.status_code == 403:
        raise AppError("E-4002", "Git 平台拒绝访问 (403)，请确认令牌权限或仓库访问权限", status_code=403)
    if resp.status_code == 404:
        raise AppError("E-2001", f"未找到远程仓库或分支: {repo}", status_code=404)
    if resp.status_code >= 400:
        raise AppError("E-5001", f"Git 平台返回错误 (HTTP {resp.status_code})", status_code=502)

    try:
        payload = resp.json()
    except Exception as exc:
        raise AppError("E-5001", "Git 平台返回的响应不是有效的 JSON", status_code=502) from exc

    if not isinstance(payload, list):
        raise AppError("E-5001", "Git 平台返回的提交列表格式异常", status_code=502)

    fallback_date = until_date
    commits: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        if provider == "gitlab":
            sha = str(item.get("id") or item.get("short_id") or "")
            raw_msg = str(item.get("message") or item.get("title") or "").strip()
            author = str(item.get("author_name") or "unknown").strip()
            raw_ts = str(item.get("committed_date") or item.get("created_at") or "")
        else:
            sha = str(item.get("sha") or "")
            commit_obj = item.get("commit") if isinstance(item.get("commit"), dict) else {}
            raw_msg = str(commit_obj.get("message") or item.get("message") or "").strip()
            author_obj = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
            author = str(author_obj.get("name") or item.get("author_name") or "unknown").strip()
            raw_ts = str(author_obj.get("date") or item.get("created") or "")

        subject = raw_msg.splitlines()[0].strip() if raw_msg else "(无提交说明)"
        commit_date = _parse_any_date_to_ymd(raw_ts, tz_name, fallback_date)
        commits.append(
            {
                "sha": sha,
                "short_sha": sha[:7],
                "date": commit_date,
                "timestamp": raw_ts,
                "author": author,
                "message": subject,
                "category": _classify_commit(subject),
            }
        )
    return commits


def parse_git_log_text(raw_log: str, tz_name: str) -> list[dict[str, Any]]:
    """Pure Python git log parser supporting --oneline, pipe format, and standard multiline git log."""
    lines = raw_log.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    default_date = today_str(tz_name)
    commits: list[dict[str, Any]] = []

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # 1) Standard multi-line `commit <hash>` block
        std_m = STD_COMMIT_RE.match(stripped)
        if std_m:
            sha = std_m.group(1)
            author = ""
            commit_date = default_date
            msg_lines: list[str] = []
            i += 1
            in_body = False
            while i < len(lines):
                cur = lines[i]
                cur_strip = cur.strip()
                if STD_COMMIT_RE.match(cur_strip):
                    break
                if in_body and cur_strip and not cur.startswith((" ", "\t")):
                    if "|" in cur_strip or ONELINE_RE.match(cur_strip):
                        break
                if not in_body and cur.startswith("Author:"):
                    raw_author = cur.split(":", 1)[1].strip()
                    author = re.sub(r"\s*<[^>]+>\s*$", "", raw_author).strip() or raw_author
                elif not in_body and cur.startswith("Date:"):
                    raw_date = cur.split(":", 1)[1].strip()
                    commit_date = _parse_any_date_to_ymd(raw_date, tz_name, default_date)
                elif not in_body and cur_strip == "":
                    in_body = True
                elif in_body and cur_strip:
                    msg_lines.append(cur_strip)
                elif not in_body and (cur.startswith("Merge:") or cur.startswith("AuthorDate:") or cur.startswith("Commit:")):
                    pass
                i += 1
            subject = msg_lines[0] if msg_lines else "(无提交说明)"
            commits.append(
                {
                    "sha": sha,
                    "short_sha": sha[:7],
                    "date": commit_date,
                    "author": author or "local",
                    "message": subject,
                    "category": _classify_commit(subject),
                }
            )
            continue

        # 2) Pipe format: sha|YYYY-MM-DD|author|message
        if "|" in stripped:
            parts = stripped.split("|", 3)
            if len(parts) >= 3 and re.fullmatch(r"[0-9a-fA-F]{6,40}", parts[0].strip()):
                sha = parts[0].strip()
                commit_date = _parse_any_date_to_ymd(parts[1].strip(), tz_name, default_date)
                if len(parts) == 4:
                    author = parts[2].strip() or "local"
                    subject = parts[3].strip() or "(无提交说明)"
                else:
                    author = "local"
                    subject = parts[2].strip() or "(无提交说明)"
                commits.append(
                    {
                        "sha": sha,
                        "short_sha": sha[:7],
                        "date": commit_date,
                        "author": author,
                        "message": subject,
                        "category": _classify_commit(subject),
                    }
                )
                i += 1
                continue

        # 3) Oneline format: abc1234 [YYYY-MM-DD] message
        one_m = ONELINE_RE.match(stripped)
        if one_m:
            sha = one_m.group(1)
            opt_date = one_m.group(2) or default_date
            subject = one_m.group(3).strip()
            commits.append(
                {
                    "sha": sha,
                    "short_sha": sha[:7],
                    "date": opt_date,
                    "author": "local",
                    "message": subject,
                    "category": _classify_commit(subject),
                }
            )

        i += 1

    return commits


def _build_local_markdown(
    target_date: str,
    repo_name: str,
    commits: list[dict[str, Any]],
) -> tuple[str, dict[str, int]]:
    grouped: dict[str, list[dict[str, Any]]] = {k: [] for k in CATEGORY_META}
    for c in commits:
        cat = c.get("category") or _classify_commit(c.get("message", ""))
        if cat not in grouped:
            cat = "other"
        grouped[cat].append(c)

    counts = {k: len(v) for k, v in grouped.items()}
    repo_label = f"（{repo_name}）" if repo_name else ""
    lines: list[str] = [
        f"# {target_date} 开发进展记录{repo_label}",
        "",
        f"> 共汇总 {len(commits)} 次 Git 提交：新功能 {counts['feat']} · 修复 {counts['fix']} · 重构 {counts['refactor']} · 文档 {counts['docs']} · 其他 {counts['other']}",
        "",
    ]

    for key, heading in CATEGORY_META.items():
        items = grouped[key]
        if not items:
            continue
        lines.append(f"## {heading}")
        for c in items:
            sha = c.get("short_sha") or (c.get("sha") or "")[:7]
            sha_part = f"`{sha}` " if sha else ""
            author_part = f"（{c['author']}）" if c.get("author") else ""
            lines.append(f"- {sha_part}{c['message']}{author_part}")
        lines.append("")

    return "\n".join(lines).strip() + "\n", counts


def register(ctx: PluginContext) -> None:
    """Mount git-activity-sync endpoints under /api/v1/plugins/git-activity-sync."""
    router = ctx.create_router()

    @router.get("/status")
    def get_status() -> dict[str, Any]:
        token = str(ctx.config.get("api_token", "") or "").strip()
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "provider": str(ctx.config.get("provider", "github") or "github"),
                "api_base": str(ctx.config.get("api_base", "https://api.github.com") or "https://api.github.com"),
                "default_repo": str(ctx.config.get("default_repo", "") or ""),
                "token_configured": bool(token),
                "llm_configured": ctx.llm.is_configured(),
            },
        }

    @router.post("/fetch-remote")
    def fetch_remote(body: FetchRemoteRequest) -> dict[str, Any]:
        provider = (body.provider or str(ctx.config.get("provider", "github"))).strip().lower()
        api_base = (body.api_base or str(ctx.config.get("api_base", "https://api.github.com"))).strip()
        repo = _validate_repo_slug(body.repo or str(ctx.config.get("default_repo", "")))
        token = str(ctx.config.get("api_token", "") or "").strip()

        until_date = _resolve_date(body.until_date, ctx.settings.tz)
        if body.since_date and body.since_date.strip():
            since_date = _resolve_date(body.since_date, ctx.settings.tz)
        else:
            since_date = (parse_date(until_date) - timedelta(days=6)).isoformat()

        if since_date > until_date:
            raise AppError("E-3001", "开始日期不能晚于结束日期", status_code=400)

        commits = _fetch_remote_commits(ctx,
            provider=provider,
            api_base=api_base,
            repo=repo,
            token=token,
            since_date=since_date,
            until_date=until_date,
            tz_name=ctx.settings.tz,
        )
        groups = _group_commits_by_date(commits)
        return {
            "code": 0,
            "message": f"已拉取 {len(commits)} 条提交记录",
            "data": {
                "repo": repo,
                "provider": provider,
                "since_date": since_date,
                "until_date": until_date,
                "total": len(commits),
                "commits": commits,
                "groups": groups,
            },
        }

    @router.post("/parse-log")
    def parse_log(body: ParseLogRequest) -> dict[str, Any]:
        commits = parse_git_log_text(body.raw_log, ctx.settings.tz)
        if not commits:
            raise AppError(
                "E-3001",
                "未能从输入日志中识别出有效 Git 提交，请使用 git log / --oneline / 管道格式",
                status_code=400,
            )
        groups = _group_commits_by_date(commits)
        return {
            "code": 0,
            "message": f"成功解析 {len(commits)} 条提交记录",
            "data": {
                "repo_name": body.repo_name.strip(),
                "total": len(commits),
                "commits": commits,
                "groups": groups,
            },
        }

    @router.post("/synthesize")
    def synthesize_progress(body: SynthesizeRequest) -> dict[str, Any]:
        if not body.commits:
            raise AppError("E-3001", "请至少选择一条 Git 提交记录后再提炼", status_code=400)

        target_date = _resolve_date(body.date, ctx.settings.tz)
        repo_name = body.repo_name.strip()
        commit_dicts = []
        for c in body.commits:
            msg = c.message.strip()
            if not msg:
                continue
            commit_dicts.append(
                {
                    "sha": c.sha.strip(),
                    "short_sha": (c.short_sha or c.sha)[:7],
                    "date": c.date or target_date,
                    "author": c.author.strip(),
                    "message": msg,
                    "category": c.category or _classify_commit(msg),
                }
            )
        if not commit_dicts:
            raise AppError("E-3001", "提交列表缺少有效的提交说明", status_code=400)

        fallback_md, categories = _build_local_markdown(target_date, repo_name, commit_dicts)

        if not body.use_ai:
            return {
                "code": 0,
                "message": "ok",
                "data": {
                    "date": target_date,
                    "repo_name": repo_name,
                    "markdown": fallback_md,
                    "ai_used": False,
                    "ai_message": "已按本地提交分类规则生成工作草稿",
                    "categories": categories,
                },
            }

        if not ctx.llm.is_configured():
            return {
                "code": 0,
                "message": "ok",
                "data": {
                    "date": target_date,
                    "repo_name": repo_name,
                    "markdown": fallback_md,
                    "ai_used": False,
                    "ai_message": "未配置 LLM_API_KEY，已自动降级为本地分类归档草稿",
                    "categories": categories,
                },
            }

        commit_lines = [
            f"- [{c['category']}] ({c['short_sha'] or 'commit'}) {c['message']}"
            + (f" — {c['author']}" if c.get("author") else "")
            for c in commit_dicts
        ]
        repo_hint = f"仓库：{repo_name}\n" if repo_name else ""
        prompt = (
            f"请将以下 {target_date} 的 Git 提交记录提炼为一份清晰、精炼的个人工作日志（Markdown 格式）。\n"
            "要求：\n"
            "1. 严格依据给定提交信息归纳技术产出，不要编造未出现的模块或结论。\n"
            "2. 按功能开发、问题修复、架构优化/文档等合并同类项，突出核心交付。\n"
            "3. 保留关键短提交号或模块名以便追溯。\n\n"
            f"{repo_hint}提交明细：\n" + "\n".join(commit_lines)
        )
        try:
            gas_max_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
        except (TypeError, ValueError):
            gas_max_tok = 0
        res = ctx.llm.chat(
            [
                {"role": "system", "content": "你是严谨的研发工程复盘助手，善于将 Git commits 提炼为高质量工作日志。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.25,
            timeout=30.0,
            max_tokens=(gas_max_tok if gas_max_tok > 0 else None),
        )
        if res["available"] and res["content"]:
            return {
                "code": 0,
                "message": "ok",
                "data": {
                    "date": target_date,
                    "repo_name": repo_name,
                    "markdown": res["content"].strip() + "\n",
                    "ai_used": True,
                    "ai_message": "已由 LLM 提炼生成研发工作进度草稿",
                    "categories": categories,
                },
            }

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "date": target_date,
                "repo_name": repo_name,
                "markdown": fallback_md,
                "ai_used": False,
                "ai_message": res.get("message") or "LLM 服务不可用，已降级为本地归档草稿",
                "categories": categories,
            },
        }

    @router.post("/save")
    def save_worklog(body: SaveRecordRequest) -> dict[str, Any]:
        target_date = _resolve_date(body.date, ctx.settings.tz)
        content = body.content.strip()
        if not content:
            raise AppError("E-3001", "工作记录正文不能为空", status_code=400)

        repo_label = f" - {body.repo_name.strip()}" if body.repo_name.strip() else ""
        final_title = body.title.strip() or f"{target_date} Git 开发进展{repo_label}"
        clean_tags = [t.strip().lstrip("#") for t in body.tags if t.strip()]
        if not clean_tags:
            clean_tags = ["Git动态", "开发进度"]

        created = ctx.records.create_record(
            RecordCreate(
                type="log",
                title=final_title,
                content=content + "\n",
                record_date=target_date,
                project_id=body.project_id or None,
                tags=clean_tags,
                source="manual",
            )
        )
        return {
            "code": 0,
            "message": "已保存为工作记录",
            "data": {**created, "href": f"#/notes/{created['id']}"},
        }

    ctx.include_router(router)
