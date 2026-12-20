"""Audio Transcriber plugin backend: Whisper-compatible STT, SRT/VTT parser, local fallback & vault archiving."""

from __future__ import annotations

import ipaddress
import json
import re
import threading
import urllib.parse
import uuid
import wave
from pathlib import Path
from typing import Any, Literal

from fastapi import File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.sdk import PluginContext, parse_json_object
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_bytes, atomic_write_text, safe_join
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()

AUDIO_EXTENSIONS: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
}

SUBTITLE_EXTENSIONS = {".srt", ".vtt", ".lrc", ".txt"}

_SRT_TIME_RE = re.compile(
    r"(\d{1,2}:)?\d{2}:\d{2}(?:[,.]\d{1,3})?\s*-->\s*(\d{1,2}:)?\d{2}:\d{2}(?:[,.]\d{1,3})?"
)
_LRC_LINE_RE = re.compile(r"^\[(\d{1,2}:\d{2}(?:[.:]\d{1,3})?)\]\s*(.*)$")
_SPEAKER_RE = re.compile(r"^(?:\[([^\]]{1,24})\]|([A-Za-z0-9_\u4e00-\u9fa5]{1,20})[:：])\s*(.+)$")


class AiRefineRequest(BaseModel):
    job_id: str | None = None
    title: str = Field(default="音频转写纪要", max_length=200)
    transcript: str = Field(..., min_length=1)


class SaveToVaultRequest(BaseModel):
    job_id: str | None = None
    target: Literal["record", "knowledge"] = "record"
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    include_audio: bool = True
    tags: list[str] = Field(default_factory=list)


def _cfg_int(ctx: PluginContext, key: str, default: int, min_val: int = 1, max_val: int = 200) -> int:
    try:
        val = int(ctx.config.get(key, default) or default)
    except (TypeError, ValueError):
        val = default
    return max(min_val, min(max_val, val))


def _media_dir(ctx: PluginContext) -> Path:
    d = ctx.data_dir / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _history_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "history.json"


def _load_history(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _history_path(ctx)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_history(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_history_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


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


def _validate_stt_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise AppError("E-3001", "STT API 地址必须为合法的 http/https URL", status_code=400)
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost"} or host.endswith((".local", ".internal")):
        raise AppError("E-4003", "出于安全限制，禁止连接本机或内网 STT 地址", status_code=400, detail=host)
    try:
        if _is_forbidden_ip(host):
            raise AppError("E-4003", "出于安全限制，禁止连接内网或保留 IP 地址", status_code=400, detail=host)
    except ValueError:
        pass
    return url.rstrip("/")


def _parse_time_to_sec(token: str) -> float:
    cleaned = token.strip().replace(",", ".")
    parts = cleaned.split(":")
    try:
        if len(parts) == 3:
            return round(float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2]), 2)
        if len(parts) == 2:
            return round(float(parts[0]) * 60 + float(parts[1]), 2)
        return round(float(parts[0]), 2)
    except ValueError:
        return 0.0


def _split_speaker(text: str) -> tuple[str, str]:
    m = _SPEAKER_RE.match(text.strip())
    if m:
        speaker = (m.group(1) or m.group(2) or "").strip()
        body = (m.group(3) or "").strip()
        if speaker and body:
            return speaker, body
    return "", text.strip()


def _parse_subtitle_or_text(raw_text: str, format_hint: str = "") -> list[dict[str, Any]]:
    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    hint = (format_hint or "").lower().lstrip(".")

    # LRC format
    if hint == "lrc" or any(_LRC_LINE_RE.match(ln.strip()) for ln in text.splitlines()[:10]):
        segs: list[dict[str, Any]] = []
        for ln in text.splitlines():
            m = _LRC_LINE_RE.match(ln.strip())
            if not m:
                continue
            start_s = _parse_time_to_sec(m.group(1))
            body = m.group(2).strip()
            if not body:
                continue
            speaker, clean_body = _split_speaker(body)
            segs.append({"start": start_s, "end": start_s, "speaker": speaker, "text": clean_body})
        if segs:
            return segs

    # SRT / VTT format
    lines = text.splitlines()
    if hint in {"srt", "vtt"} or text.upper().startswith("WEBVTT") or any("-->" in ln for ln in lines[:20]):
        segs = []
        blocks = re.split(r"\n\s*\n", text)
        for blk in blocks:
            blk_lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            if not blk_lines:
                continue
            if blk_lines[0].upper().startswith("WEBVTT"):
                blk_lines = blk_lines[1:]
            if not blk_lines:
                continue
            time_idx = -1
            for i, ln in enumerate(blk_lines):
                if "-->" in ln and _SRT_TIME_RE.search(ln):
                    time_idx = i
                    break
            if time_idx == -1:
                continue
            time_line = blk_lines[time_idx]
            arrow_parts = time_line.split("-->")
            start_s = _parse_time_to_sec(arrow_parts[0].strip().split(" ")[0])
            end_s = _parse_time_to_sec(arrow_parts[1].strip().split(" ")[0])
            body_raw = " ".join(blk_lines[time_idx + 1 :]).strip()
            body_raw = re.sub(r"<[^>]+>", "", body_raw).strip()
            if not body_raw:
                continue
            speaker, clean_body = _split_speaker(body_raw)
            segs.append({"start": start_s, "end": end_s, "speaker": speaker, "text": clean_body})
        if segs:
            return segs

    # Plain transcript lines
    segs = []
    for idx, ln in enumerate(lines):
        stripped = ln.strip()
        if not stripped:
            continue
        speaker, clean_body = _split_speaker(stripped)
        segs.append({"start": float(idx * 5), "end": float((idx + 1) * 5), "speaker": speaker, "text": clean_body})
    return segs


def _format_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _segments_to_transcript(segments: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for seg in segments:
        speaker = str(seg.get("speaker") or "").strip()
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        ts = _format_ts(float(seg.get("start") or 0.0))
        prefix = f"[{ts}] " if seg.get("start") is not None else ""
        if speaker:
            lines.append(f"{prefix}**{speaker}**: {txt}")
        else:
            lines.append(f"{prefix}{txt}")
    return "\n".join(lines)


def _inspect_wav_bytes(data: bytes) -> dict[str, Any]:
    try:
        import io

        with wave.open(io.BytesIO(data), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 1
            channels = wf.getnchannels()
            duration = round(frames / float(rate), 2)
            return {"duration_seconds": duration, "sample_rate": rate, "channels": channels}
    except Exception:
        return {"duration_seconds": 0.0, "sample_rate": 0, "channels": 0}


def _local_refine(title: str, transcript: str) -> dict[str, Any]:
    lines = [re.sub(r"^\[\d{2}:\d{2}(?::\d{2})?\]\s*", "", ln).strip() for ln in transcript.splitlines() if ln.strip()]
    decisions: list[str] = []
    actions: list[str] = []
    for ln in lines:
        plain = re.sub(r"\*\*([^*]+)\*\*\s*[:：]?\s*", r"\1: ", ln)
        if any(k in plain for k in ("决定", "确认", "结论", "达成一致", "拍板", "同意")):
            decisions.append(plain)
        if any(k in plain.upper() for k in ("TODO", "需要", "跟进", "补充", "完成", "安排", "下周", "负责人", "@")):
            actions.append(plain)

    summary = "；".join(re.sub(r"\*\*([^*]+)\*\*\s*[:：]?\s*", "", x) for x in lines[:3])[:260]
    if not summary:
        summary = f"《{title}》音频转写草稿（可结合录音继续校对完善）。"

    md_parts = [f"## 🎙️ {title}", "", "### 核心摘要", summary, ""]
    if decisions:
        md_parts.append("### 关键决策")
        md_parts.extend(f"- {d}" for d in decisions[:10])
        md_parts.append("")
    if actions:
        md_parts.append("### 待办与行动项")
        md_parts.extend(f"- [ ] {a}" for a in actions[:15])
        md_parts.append("")
    md_parts.append("### 转写逐字稿")
    md_parts.append(transcript.strip())
    return {
        "used_ai": False,
        "summary": summary,
        "decisions": decisions[:10],
        "action_items": actions[:15],
        "tags": ["音频转写"],
        "refined_markdown": "\n".join(md_parts),
    }


def _llm_or_local_refine(ctx: PluginContext, title: str, transcript: str) -> dict[str, Any]:
    local_res = _local_refine(title, transcript)
    if not transcript.strip():
        return local_res
    if not ctx.llm.is_configured():
        return local_res

    prompt = (
        "请将以下会议或口述录音逐字稿整理为结构化中文纪要，返回严格 JSON 对象（不要多余说明）：\n"
        '{"summary":"100字内核心摘要","decisions":["关键决策"],"action_items":["行动项（含负责人如有）"],'
        '"tags":["标签1","标签2"],"cleaned_transcript":"顺滑纠错后的分段逐字稿"}\n\n'
        f"标题：{title}\n逐字稿：\n{transcript[:12000]}"
    )
    try:
        resp = ctx.llm.chat([{"role": "user", "content": prompt}], temperature=0.2)
        if not resp.get("ok") or not resp.get("content"):
            return local_res
        parsed = parse_json_object(resp["content"])
        if not parsed:
            return local_res
        summary = str(parsed.get("summary") or local_res["summary"]).strip()
        decisions = [str(x).strip() for x in (parsed.get("decisions") or []) if str(x).strip()]
        actions = [str(x).strip() for x in (parsed.get("action_items") or []) if str(x).strip()]
        tags = [str(x).strip() for x in (parsed.get("tags") or ["音频转写"]) if str(x).strip()][:5]
        cleaned = str(parsed.get("cleaned_transcript") or transcript).strip()
        md_parts = [f"## 🎙️ {title}", "", "### 核心摘要", summary, ""]
        if decisions:
            md_parts.append("### 关键决策")
            md_parts.extend(f"- {d}" for d in decisions)
            md_parts.append("")
        if actions:
            md_parts.append("### 待办与行动项")
            md_parts.extend(f"- [ ] {a}" for a in actions)
            md_parts.append("")
        md_parts.append("### 整理逐字稿")
        md_parts.append(cleaned)
        return {
            "used_ai": True,
            "summary": summary,
            "decisions": decisions,
            "action_items": actions,
            "tags": tags,
            "refined_markdown": "\n".join(md_parts),
        }
    except Exception:
        return local_res


def _call_whisper_api(
    ctx: PluginContext,
    url_base: str,
    api_key: str,
    model: str,
    filename: str,
    mime: str,
    audio_bytes: bytes,
    language: str,
) -> dict[str, Any]:
    endpoint = url_base if url_base.endswith("/audio/transcriptions") else f"{url_base}/audio/transcriptions"
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    form_data: dict[str, str] = {"model": model or "whisper-1", "response_format": "verbose_json"}
    if language and language != "auto":
        form_data["language"] = language

    resp = ctx.http.post(
        endpoint,
        headers=headers,
        data=form_data,
        files={"file": (filename, audio_bytes, mime)},
        timeout=60.0,
    )
    if not 200 <= resp.status_code < 300:
        raise AppError("E-5002", f"语音识别接口返回错误 ({resp.status_code})", status_code=502, detail=resp.text[:300])

    try:
        payload = resp.json()
    except Exception:
        text = resp.text.strip()
        return {"text": text, "language": language, "duration": 0.0, "segments": []}

    raw_segs = payload.get("segments") or []
    segments: list[dict[str, Any]] = []
    for s in raw_segs:
        if not isinstance(s, dict):
            continue
        txt = str(s.get("text") or "").strip()
        if not txt:
            continue
        speaker, clean_txt = _split_speaker(txt)
        segments.append(
            {
                "start": float(s.get("start") or 0.0),
                "end": float(s.get("end") or 0.0),
                "speaker": speaker,
                "text": clean_txt,
            }
        )
    text = str(payload.get("text") or "").strip()
    if not text and segments:
        text = _segments_to_transcript(segments)
    return {
        "text": text,
        "language": str(payload.get("language") or language),
        "duration": float(payload.get("duration") or 0.0),
        "segments": segments,
    }


def _append_history(ctx: PluginContext, item: dict[str, Any]) -> None:
    max_hist = _cfg_int(ctx, "max_history", 30, 5, 100)
    with _LOCK:
        items = [x for x in _load_history(ctx) if x.get("job_id") != item["job_id"]]
        items.insert(0, item)
        removed = items[max_hist:]
        items = items[:max_hist]
        media_dir = _media_dir(ctx)
        for old in removed:
            mf = old.get("media_filename")
            if mf:
                try:
                    p = safe_join(media_dir, str(mf))
                    if p.is_file():
                        p.unlink()
                except Exception:
                    pass
        _save_history(ctx, items)


class AudioHistoryPatch(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)


class AudioHistoryBatchRequest(BaseModel):
    action: Literal["delete"] = "delete"
    job_ids: list[str] = Field(..., min_length=1)


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/history")
    def get_history(q: str = "", mode: str = ""):
        items = _load_history(ctx)
        qk = q.strip().lower()
        mk = mode.strip().lower()
        if mk:
            items = [x for x in items if str(x.get("mode") or x.get("source_mode") or "").lower() == mk]
        if qk:
            items = [
                x
                for x in items
                if qk in str(x.get("title") or "").lower()
                or qk in str(x.get("filename") or "").lower()
                or qk in str(x.get("transcript") or "").lower()
            ]
        return ok_response({"items": items, "total": len(items), "default_target": ctx.config.get("default_target", "record")})

    @router.patch("/history/{job_id}")
    def patch_history_item(job_id: str, body: AudioHistoryPatch):
        clean_title = body.title.strip()
        if not clean_title:
            raise AppError("E-3001", "标题不能为空", status_code=400)
        with _LOCK:
            items = _load_history(ctx)
            target = next((x for x in items if x.get("job_id") == job_id), None)
            if not target:
                raise AppError("E-2001", "转写历史记录不存在", status_code=404)
            target["title"] = clean_title
            _save_history(ctx, items)
            return ok_response(target)

    @router.post("/history/batch")
    def batch_history(body: AudioHistoryBatchRequest):
        id_set = {str(x).strip() for x in body.job_ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一条转写记录", status_code=400)
        deleted = 0
        with _LOCK:
            items = _load_history(ctx)
            media_dir = _media_dir(ctx)
            remaining = []
            for x in items:
                if x.get("job_id") in id_set:
                    deleted += 1
                    mf = x.get("media_filename")
                    if mf:
                        try:
                            p = safe_join(media_dir, str(mf))
                            if p.is_file():
                                p.unlink()
                        except Exception:
                            pass
                else:
                    remaining.append(x)
            if deleted > 0:
                _save_history(ctx, remaining)
        return ok_response({"deleted": deleted})

    @router.delete("/history/{job_id}")
    def delete_history_item(job_id: str):
        with _LOCK:
            items = _load_history(ctx)
            target = next((x for x in items if x.get("job_id") == job_id), None)
            if not target:
                raise AppError("E-2001", "转写历史记录不存在", status_code=404)
            remaining = [x for x in items if x.get("job_id") != job_id]
            mf = target.get("media_filename")
            if mf:
                p = safe_join(_media_dir(ctx), str(mf))
                if p.is_file():
                    p.unlink()
            _save_history(ctx, remaining)
        return ok_response({"deleted": job_id})

    @router.delete("/history")
    def clear_history():
        with _LOCK:
            items = _load_history(ctx)
            media_dir = _media_dir(ctx)
            for x in items:
                mf = x.get("media_filename")
                if mf:
                    try:
                        p = safe_join(media_dir, str(mf))
                        if p.is_file():
                            p.unlink()
                    except Exception:
                        pass
            _save_history(ctx, [])
        return ok_response({"cleared": len(items)})

    @router.get("/media/{job_id}")
    def get_media(job_id: str):
        items = _load_history(ctx)
        item = next((x for x in items if x.get("job_id") == job_id), None)
        if not item or not item.get("media_filename"):
            raise AppError("E-2001", "关联音频文件不存在", status_code=404)
        file_path = safe_join(_media_dir(ctx), str(item["media_filename"]))
        if not file_path.is_file():
            raise AppError("E-2001", "音频文件已在磁盘缺失", status_code=404)
        ext = file_path.suffix.lower()
        mime = AUDIO_EXTENSIONS.get(ext, "application/octet-stream")
        return FileResponse(path=str(file_path), media_type=mime, filename=item.get("filename") or file_path.name)

    @router.post("/transcribe")
    async def transcribe_audio(
        file: UploadFile = File(...),
        title: str = Form(default=""),
        language: str = Form(default="zh"),
        auto_refine: str = Form(default="true"),
        browser_transcript: str = Form(default=""),
    ):
        raw_name = Path(file.filename or "recording.wav").name
        ext = Path(raw_name).suffix.lower()
        if ext not in AUDIO_EXTENSIONS:
            raise AppError("E-4001", f"不支持的音频格式: {ext or '未知'}", status_code=400)
        data = await file.read()
        max_bytes = _cfg_int(ctx, "max_file_mb", 50, 1, 200) * 1024 * 1024
        if not data:
            raise AppError("E-3001", "上传音频文件不能为空", status_code=400)
        if len(data) > max_bytes:
            raise AppError("E-4002", f"音频体积超出上限 ({len(data)} bytes)", status_code=413)

        stt_url_raw = str(ctx.config.get("stt_api_url") or "").strip()
        stt_key = str(ctx.config.get("stt_api_key") or "").strip()
        stt_model = str(ctx.config.get("stt_model") or "whisper-1").strip()
        validated_stt_url = _validate_stt_url(stt_url_raw) if stt_url_raw else ""

        job_id = str(uuid.uuid4())[:12]
        media_filename = f"{job_id}{ext}"
        media_path = safe_join(_media_dir(ctx), media_filename)
        atomic_write_bytes(media_path, data)

        wav_info = _inspect_wav_bytes(data) if ext == ".wav" else {"duration_seconds": 0.0, "sample_rate": 0, "channels": 0}
        segments: list[dict[str, Any]] = []
        transcript = ""
        source_mode = "audio_metadata_only"
        duration_sec = float(wav_info["duration_seconds"] or 0.0)

        if validated_stt_url:
            whisper_res = _call_whisper_api(ctx,
                validated_stt_url,
                stt_key,
                stt_model,
                raw_name,
                AUDIO_EXTENSIONS[ext],
                data,
                language,
            )
            segments = whisper_res["segments"]
            transcript = _segments_to_transcript(segments) if segments else whisper_res["text"]
            duration_sec = float(whisper_res["duration"] or duration_sec)
            source_mode = "whisper_api"
        elif browser_transcript.strip():
            segments = _parse_subtitle_or_text(browser_transcript, "txt")
            transcript = _segments_to_transcript(segments) if segments else browser_transcript.strip()
            source_mode = "browser_speech"
        else:
            transcript = (
                f"音频文件：{raw_name}（{len(data) / 1024:.1f} KB"
                + (f"，时长 {duration_sec:.2f} 秒，采样率 {wav_info['sample_rate']} Hz" if duration_sec > 0 else "")
                + "）。当前未配置外部 Whisper STT 接口，可点击播放对照音频手动补充纪要，或粘贴 SRT/VTT 字幕解析。"
            )

        clean_title = title.strip() or Path(raw_name).stem or "录音转写"
        do_refine = str(auto_refine).lower() in {"true", "1", "yes", "on"}
        refined = _llm_or_local_refine(ctx, clean_title, transcript) if do_refine else _local_refine(clean_title, transcript)

        item = {
            "job_id": job_id,
            "mode": "audio",
            "title": clean_title,
            "filename": raw_name,
            "media_filename": media_filename,
            "size_bytes": len(data),
            "duration_seconds": duration_sec,
            "sample_rate": wav_info["sample_rate"],
            "channels": wav_info["channels"],
            "language": language,
            "source_mode": source_mode,
            "segments": segments,
            "transcript": transcript,
            "refined_markdown": refined["refined_markdown"],
            "summary": refined["summary"],
            "decisions": refined["decisions"],
            "action_items": refined["action_items"],
            "used_ai": refined["used_ai"],
            "created_at": now_iso(ctx.settings.tz),
        }
        _append_history(ctx, item)
        return ok_response(item)

    @router.post("/parse-transcript")
    async def parse_transcript(
        file: UploadFile | None = File(default=None),
        title: str = Form(default="字幕与逐字稿整理"),
        raw_text: str = Form(default=""),
        format_hint: str = Form(default="auto"),
        auto_refine: str = Form(default="true"),
    ):
        text_body = raw_text or ""
        src_name = "pasted_transcript.txt"
        hint = format_hint
        if file is not None:
            src_name = Path(file.filename or "subtitle.srt").name
            ext = Path(src_name).suffix.lower()
            if ext not in SUBTITLE_EXTENSIONS:
                raise AppError("E-4001", f"仅支持 .srt / .vtt / .lrc / .txt 字幕或文本文件 (收到: {ext})", status_code=400)
            raw_bytes = await file.read()
            max_bytes = _cfg_int(ctx, "max_file_mb", 50, 1, 200) * 1024 * 1024
            if len(raw_bytes) > max_bytes:
                raise AppError("E-4002", "字幕文件过大", status_code=413)
            try:
                text_body = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                text_body = raw_bytes.decode("gb18030", errors="replace")
            if hint == "auto":
                hint = ext.lstrip(".")

        if not text_body.strip():
            raise AppError("E-3001", "字幕或逐字稿文本不能为空", status_code=400)

        segments = _parse_subtitle_or_text(text_body, hint)
        transcript = _segments_to_transcript(segments) if segments else text_body.strip()
        duration_sec = round(max((float(s.get("end") or 0.0) for s in segments), default=0.0), 2)
        clean_title = title.strip() or Path(src_name).stem or "字幕转写整理"
        do_refine = str(auto_refine).lower() in {"true", "1", "yes", "on"}
        refined = _llm_or_local_refine(ctx, clean_title, transcript) if do_refine else _local_refine(clean_title, transcript)

        job_id = str(uuid.uuid4())[:12]
        item = {
            "job_id": job_id,
            "mode": "subtitle",
            "title": clean_title,
            "filename": src_name,
            "media_filename": None,
            "size_bytes": len(text_body.encode("utf-8")),
            "duration_seconds": duration_sec,
            "sample_rate": 0,
            "channels": 0,
            "language": "zh",
            "source_mode": "subtitle_parse",
            "segments": segments,
            "transcript": transcript,
            "refined_markdown": refined["refined_markdown"],
            "summary": refined["summary"],
            "decisions": refined["decisions"],
            "action_items": refined["action_items"],
            "used_ai": refined["used_ai"],
            "created_at": now_iso(ctx.settings.tz),
        }
        _append_history(ctx, item)
        return ok_response(item)

    @router.post("/ai-refine")
    def ai_refine(body: AiRefineRequest):
        refined = _llm_or_local_refine(ctx, body.title.strip() or "音频转写纪要", body.transcript)
        if body.job_id:
            with _LOCK:
                items = _load_history(ctx)
                for x in items:
                    if x.get("job_id") == body.job_id:
                        x["refined_markdown"] = refined["refined_markdown"]
                        x["summary"] = refined["summary"]
                        x["decisions"] = refined["decisions"]
                        x["action_items"] = refined["action_items"]
                        x["used_ai"] = refined["used_ai"]
                        break
                _save_history(ctx, items)
        return ok_response(refined)

    @router.post("/save-to-vault")
    def save_to_vault(body: SaveToVaultRequest):
        tags = [t.strip() for t in body.tags if str(t).strip()] or ["音频转写"]
        content = body.content.strip()
        attachment_id: str | None = None
        attachment_url: str | None = None

        job_item = None
        if body.job_id:
            job_item = next((x for x in _load_history(ctx) if x.get("job_id") == body.job_id), None)

        # Attach sanitized UTF-8 transcript .txt file via core attachment service
        transcript_text = (job_item.get("transcript") if job_item else "") or content
        safe_stem = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fa5-]+", "_", body.title.strip())[:40] or "transcript"
        uploaded = ctx.attachments.upload(
            filename=f"{safe_stem}.txt",
            content_type="text/plain",
            data=transcript_text.encode("utf-8"),
        )
        attachment_id = uploaded["id"]
        attachment_url = uploaded["url"]

        if body.include_audio and job_item and job_item.get("media_filename"):
            media_link = f"/api/v1/plugins/audio-transcriber/media/{job_item['job_id']}"
            content = f"{content}\n\n---\n- 🎧 原始录音回放：[{job_item.get('filename') or 'audio'}]({media_link})\n- 📄 原始逐字稿附件：[下载 TXT]({attachment_url})"
        else:
            content = f"{content}\n\n---\n- 📄 逐字稿附件：[下载 TXT]({attachment_url})"

        if body.target == "knowledge":
            created = ctx.knowledge.create_article(
                KnowledgeCreate(
                    type="article",
                    title=body.title.strip(),
                    content=content,
                    tags=tags,
                )
            )
            return ok_response(
                {
                    "entity_type": "knowledge",
                    "entity_id": created["id"],
                    "title": created["title"],
                    "attachment_id": attachment_id,
                    "attachment_url": attachment_url,
                }
            )

        created = ctx.records.create_record(
            RecordCreate(
                type="meeting",
                title=body.title.strip(),
                content=content,
                tags=tags,
                status="active",
                source="manual",
                attachments=[attachment_id] if attachment_id else [],
            )
        )
        return ok_response(
            {
                "entity_type": "record",
                "entity_id": created["id"],
                "title": created["title"],
                "attachment_id": attachment_id,
                "attachment_url": attachment_url,
            }
        )

    ctx.include_router(router)
