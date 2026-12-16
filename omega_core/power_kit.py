"""OMEGA Power Kit ($0): unified multilingual studio, instant YouTube transcripts, and doc-to-Markdown."""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})")

_EDGE_VOICES = {
    "zh": "zh-CN-XiaoxiaoNeural",
    "zh-cn": "zh-CN-XiaoxiaoNeural",
    "zh-tw": "zh-TW-HsiaoChenNeural",
    "fr": "fr-FR-DeniseNeural",
    "ru": "ru-RU-SvetlanaNeural",
    "ka": "ka-GE-EkaNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
    "de": "de-DE-KatjaNeural",
    "es": "es-ES-ElviraNeural",
    "en": "en-US-AndrewNeural",
}


def _pick_voice(lang: str, text: str) -> str:
    k = (lang or "").strip().lower()
    if k in _EDGE_VOICES:
        return _EDGE_VOICES[k]
    if k.split("-")[0] in _EDGE_VOICES:
        return _EDGE_VOICES[k.split("-")[0]]
    if _CJK_RE.search(text or ""):
        return _EDGE_VOICES["zh"]
    return _EDGE_VOICES["en"]


def lang_studio(
    text: str,
    *,
    to: str = "",
    source: str = "auto",
    speak_path: str = "",
    voice: str = "",
) -> dict[str, Any]:
    """Translate + segment Chinese (jieba) + Pinyin (pypinyin) + Traditional (zhconv) + neural MP3 (edge-tts)."""
    out: dict[str, Any] = {"input": text, "source": source}
    target_text = text

    if to:
        from .translate import translate_text
        tr = translate_text(text, target_lang=to, source_lang=source)
        out["target_lang"] = to
        out["translated"] = tr.get("text") or tr.get("translated") or text
        out["translate_provider"] = tr.get("provider", "cache")
        target_text = out["translated"]

    cjk_text = target_text if _CJK_RE.search(target_text or "") else (text if _CJK_RE.search(text or "") else "")
    if cjk_text:
        try:
            import jieba
            jieba.setLogLevel(30)
            out["zh_segments"] = [w for w in jieba.cut(cjk_text) if w.strip()]
        except Exception as e:
            out["zh_segments_error"] = str(e)
        try:
            import pypinyin
            out["pinyin"] = " ".join(p[0] for p in pypinyin.pinyin(cjk_text))
        except Exception as e:
            out["pinyin_error"] = str(e)
        try:
            import zhconv
            out["zh_simplified"] = zhconv.convert(cjk_text, "zh-cn")
            out["zh_traditional"] = zhconv.convert(cjk_text, "zh-tw")
        except Exception as e:
            out["zhconv_error"] = str(e)

    if speak_path:
        import edge_tts
        dest = Path(os.path.expanduser(speak_path))
        dest.parent.mkdir(parents=True, exist_ok=True)
        chosen_voice = voice or _pick_voice(to or source, target_text)

        async def _gen() -> None:
            comm = edge_tts.Communicate(target_text, chosen_voice)
            await comm.save(str(dest))

        asyncio.run(_gen())
        out["audio_path"] = str(dest)
        out["audio_voice"] = chosen_voice
        out["audio_bytes"] = dest.stat().st_size if dest.exists() else 0

    return out


def extract_yt_id(url_or_id: str) -> str:
    s = (url_or_id or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = _YT_ID_RE.search(s)
    return m.group(1) if m else s


def yt_transcript(
    url_or_id: str,
    *,
    langs: tuple[str, ...] = ("en", "zh-Hans", "zh-CN", "zh", "ru", "fr", "ka"),
    translate_to: str = "",
) -> dict[str, Any]:
    """Fetch YouTube transcript instantly via youtube-transcript-api, with yt-dlp metadata fallback."""
    vid = extract_yt_id(url_or_id)
    res: dict[str, Any] = {"video_id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "ok": False}

    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):
            fetched = api.fetch(vid, languages=list(langs))
            snippets = [{"start": round(float(s.start), 1), "text": s.text} for s in fetched]
            res["language"] = getattr(fetched, "language_code", "")
        else:
            raw = YouTubeTranscriptApi.get_transcript(vid, languages=list(langs))
            snippets = [{"start": round(float(s.get("start", 0.0)), 1), "text": s.get("text", "")} for s in raw]
        full_text = " ".join(s["text"].strip() for s in snippets if s.get("text")).strip()
        res["ok"] = bool(full_text)
        res["source"] = "youtube_transcript_api"
        res["segments_count"] = len(snippets)
        res["chars"] = len(full_text)
        res["text"] = full_text
        res["preview"] = snippets[:8]
    except Exception as e:
        res["transcript_error"] = f"{type(e).__name__}: {str(e)[:160]}"
        # Fallback: yt-dlp metadata/description (no video download)
        try:
            proc = subprocess.run(
                ["python3", "-m", "yt_dlp", "--dump-single-json", "--skip-download", "--no-warnings", res["url"]],
                capture_output=True, text=True, timeout=20,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                meta = json.loads(proc.stdout)
                res["ok"] = True
                res["source"] = "yt_dlp_metadata"
                res["title"] = meta.get("title", "")
                res["channel"] = meta.get("channel") or meta.get("uploader", "")
                res["duration_s"] = meta.get("duration")
                res["text"] = (meta.get("description") or "")[:4000]
                res["chars"] = len(res["text"])
        except Exception as e2:
            res["yt_dlp_error"] = f"{type(e2).__name__}: {str(e2)[:120]}"

    if translate_to and res.get("text"):
        from .translate import translate_text
        tr = translate_text(res["text"][:3000], target_lang=translate_to)
        res["translated_to"] = translate_to
        res["translated_text"] = tr.get("text") or tr.get("translated") or ""

    return res


def doc_to_markdown(target: str) -> dict[str, Any]:
    """Convert PDF, DOCX, XLSX, HTML, RSS/Atom, EPUB/RTF/ODT, or live URL into clean Markdown."""
    t = (target or "").strip()
    if t.startswith(("http://", "https://")):
        # Try RSS/Atom first if URL looks like a feed
        if any(k in t.lower() for k in ("/rss", "/feed", ".xml", ".atom")):
            import feedparser
            fp = feedparser.parse(t)
            if fp.entries:
                lines = [f"# {fp.feed.get('title', t)}", ""]
                for e in fp.entries[:30]:
                    lines.append(f"- **[{e.get('title', 'Untitled')}]({e.get('link', '')})**")
                    summ = re.sub(r"<[^>]+>", " ", str(e.get("summary") or ""))[:280].strip()
                    if summ:
                        lines.append(f"  {summ}")
                md = "\n".join(lines).strip()
                return {"ok": True, "engine": "feedparser", "source": t, "chars": len(md), "markdown": md}
        from .omni_fetch import stealth_fetch
        r = stealth_fetch(t, timeout=15)
        md = f"# {r.title}\n\n{r.text}".strip() if r.ok else ""
        return {"ok": r.ok, "engine": r.engine, "source": r.final_url, "chars": len(md), "markdown": md, "error": r.error}

    p = Path(os.path.expanduser(t))
    if not p.exists():
        return {"ok": False, "source": t, "error": f"File not found: {p}"}

    ext = p.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        pages = []
        for idx, pg in enumerate(reader.pages, 1):
            txt = (pg.extract_text() or "").strip()
            if txt:
                pages.append(f"## Page {idx}\n\n{txt}")
        md = "\n\n".join(pages).strip()
        return {"ok": bool(md), "engine": "pypdf", "source": str(p), "pages": len(reader.pages), "chars": len(md), "markdown": md}

    if ext == ".docx":
        import docx
        d = docx.Document(str(p))
        lines: list[str] = []
        for para in d.paragraphs:
            s = para.text.strip()
            if not s:
                continue
            style = (para.style.name or "").lower() if para.style else ""
            if style.startswith("heading 1"):
                lines.append(f"# {s}")
            elif style.startswith("heading 2"):
                lines.append(f"## {s}")
            elif style.startswith("heading 3"):
                lines.append(f"### {s}")
            else:
                lines.append(s)
        for tbl in d.tables:
            rows = [[c.text.strip().replace("\n", " ") for c in row.cells] for row in tbl.rows]
            if rows:
                lines.append("")
                lines.append("| " + " | ".join(rows[0]) + " |")
                lines.append("| " + " | ".join(["---"] * len(rows[0])) + " |")
                for r in rows[1:]:
                    lines.append("| " + " | ".join(r) + " |")
                lines.append("")
        md = "\n\n".join(lines).strip()
        return {"ok": bool(md), "engine": "python-docx", "source": str(p), "chars": len(md), "markdown": md}

    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(str(p), data_only=True, read_only=True)
        parts: list[str] = []
        for name in wb.sheetnames:
            ws = wb[name]
            rows = [[("" if v is None else str(v).replace("\n", " ").strip()) for v in row] for row in ws.iter_rows(values_only=True)]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            parts.append(f"## {name}")
            hdr = rows[0]
            parts.append("| " + " | ".join(hdr) + " |")
            parts.append("| " + " | ".join(["---"] * len(hdr)) + " |")
            for r in rows[1:200]:
                parts.append("| " + " | ".join(r) + " |")
        wb.close()
        md = "\n".join(parts).strip()
        return {"ok": bool(md), "engine": "openpyxl", "source": str(p), "chars": len(md), "markdown": md}

    if ext in (".html", ".htm"):
        from .html_extract import extract_clean_text
        raw = p.read_text(encoding="utf-8", errors="replace")
        title, body, _ = extract_clean_text(raw, url=f"file://{p}")
        md = f"# {title}\n\n{body}".strip() if title else body
        return {"ok": bool(md), "engine": "trafilatura+scrapling", "source": str(p), "chars": len(md), "markdown": md}

    if ext in (".epub", ".rtf", ".odt", ".tex", ".rst", ".org"):
        proc = subprocess.run(["pandoc", str(p), "-t", "gfm"], capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and proc.stdout.strip():
            md = proc.stdout.strip()
            return {"ok": True, "engine": "pandoc", "source": str(p), "chars": len(md), "markdown": md}
        return {"ok": False, "engine": "pandoc", "source": str(p), "error": proc.stderr[:200]}

    txt = p.read_text(encoding="utf-8", errors="replace")
    return {"ok": bool(txt), "engine": "plain", "source": str(p), "chars": len(txt), "markdown": txt}
