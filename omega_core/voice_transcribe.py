"""OMEGA APEX v12.5 — Hybrid Voice-Note Auto-Transcription Engine (`omega voice`).

Zero-amnesia voice transcription with automatic seamless offline fallback ($0.00):
1. Primary engine: $0 Gemini 3 Flash REST inline audio (`audio/mp4` / `ogg` / `wav`),
   handling wind, street noise, slang, technical terms, and multilingual speech.
2. Automatic fallback: on HTTP 429/quota exhaustion, missing key, or offline/network error,
   transparently falls back to native ARM64 NEON `whisper-cli` (`~/.local/bin/whisper-cli`)
   + quantized multilingual `ggml-base-q5_1.bin` (`~/.antigem/models/ggml-base-q5_1.bin`)
   using `ffmpeg` 16kHz mono WAV conversion in `$TMPDIR`.
3. Persistent cache: `~/.antigem/state/voice_transcripts.json` keyed by file sha256 + basename
   so every voice note is transcribed ONCE and recalled in <1ms across `/compact`, `omega recall`,
   `omega hive`, and `omega palantir`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths, locked_file_op
from .errors import swallow as _omega_swallow

WHISPER_BIN_DEFAULT = os.path.expanduser("~/.local/bin/whisper-cli")
WHISPER_MODEL_DEFAULT = os.path.expanduser("~/.antigem/models/ggml-base-q5_1.bin")
MAX_INLINE_BYTES = 14 * 1024 * 1024

_MIME_MAP = {
    ".mp4": "audio/mp4",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
}


def _cache_path(paths: OmegaPaths) -> str:
    ensure_dirs(paths)
    return os.path.join(paths.state_dir, "voice_transcripts.json")


def _load_cache(paths: OmegaPaths) -> dict[str, Any]:
    cp = _cache_path(paths)
    if os.path.isfile(cp):
        try:
            d = json.loads(Path(cp).read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("by_sha", {})
                d.setdefault("by_name", {})
                return d
        except Exception as _exc:
            _omega_swallow("voice_cache_load", _exc, hot=True)
    return {"by_sha": {}, "by_name": {}}


def _save_cache(data: dict[str, Any], paths: OmegaPaths) -> None:
    cp = _cache_path(paths)
    if len(data.get("by_sha", {})) > 2000:
        items = sorted(data["by_sha"].items(), key=lambda kv: int(kv[1].get("ts") or 0))[-1500:]
        data["by_sha"] = dict(items)
        data["by_name"] = {v.get("filename", ""): k for k, v in data["by_sha"].items() if v.get("filename")}
    atomic_json_write(cp, data)


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:32]


def lookup_cached_transcript(audio_path: str, paths: OmegaPaths | None = None) -> dict[str, Any] | None:
    """Zero-latency (<1ms) cache lookup by basename or sha256 — safe for PreInvocation hooks."""
    p = paths or get_paths()
    cache = _load_cache(p)
    fn = os.path.basename(audio_path or "")
    if fn and fn in cache.get("by_name", {}):
        sha = cache["by_name"][fn]
        rec = cache["by_sha"].get(sha)
        if isinstance(rec, dict) and rec.get("text"):
            return rec
    if audio_path and os.path.isfile(audio_path):
        try:
            sha = _file_sha256(audio_path)
            rec = cache["by_sha"].get(sha)
            if isinstance(rec, dict) and rec.get("text"):
                return rec
        except OSError:
            pass
    return None


_GEMINI_VOICE_CHAIN: tuple[str, ...] = (
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite-preview",
    "gemini-flash-latest",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
)


def _load_gemini_key() -> str:
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        v = (os.environ.get(var) or "").strip()
        if v:
            return v
    for env_file in (os.path.expanduser("~/.omega_env"), os.path.expanduser("~/.gemini/config/.env")):
        if not os.path.isfile(env_file):
            continue

            try:
                with open(env_file, "r", encoding="utf-8", errors="ignore") as f:
                    for ln in f:
                        s = ln.strip()
                        if s.startswith("export "):
                            s = s[7:].strip()
                        if s.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=")):
                            val = s.split("=", 1)[1].split("#", 1)[0].strip().strip("'\"")
                            if val:
                                return val
            except OSError:
                pass
    return ""


def _transcribe_gemini(audio_path: str, *, timeout_s: int = 25) -> dict[str, Any]:
    """Primary $0 Gemini 3 Flash REST inline audio transcription (pure stdlib DAG leaf)."""
    import urllib.error
    import urllib.request

    api_key = _load_gemini_key()
    if not api_key:
        return {"ok": False, "engine": "gemini_flash", "error": "no_gemini_api_key", "quota_exhausted": False}
    sz = os.path.getsize(audio_path)
    if sz <= 0 or sz > MAX_INLINE_BYTES:
        return {"ok": False, "engine": "gemini_flash", "error": f"audio_size_invalid:{sz}", "quota_exhausted": False}
    ext = os.path.splitext(audio_path)[1].lower()
    mime = _MIME_MAP.get(ext, "audio/mp4")
    with open(audio_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")

    prompt = (
        "Transcribe ONLY the exact words spoken by the human speaker in plain text. "
        "Do NOT invent commands, filenames, or words over background noise; write [inaudible] if unclear. "
        "Output ONLY the verbatim transcript with no timestamps or commentary."
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"inlineData": {"mimeType": mime, "data": b64}}, {"text": prompt}]}],
        "generationConfig": {"temperature": 0.0},
    }
    raw_body = json.dumps(payload).encode("utf-8")
    t0 = time.perf_counter()
    errors: list[str] = []
    quota_hit = False
    for model in _GEMINI_VOICE_CHAIN:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=raw_body,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            cands = body.get("candidates") or []
            cparts = (((cands[0] if cands else {}).get("content") or {}).get("parts") or [])
            txt = " ".join("".join(str(p.get("text") or "") for p in cparts if isinstance(p, dict) and not p.get("thought")).split())
            if txt:
                return {"ok": True, "engine": "gemini_flash", "model": model, "text": txt, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}
            errors.append(f"{model}:empty")
        except urllib.error.HTTPError as e:
            errors.append(f"{model}:http_{e.code}")
            if e.code == 429:
                quota_hit = True
            if e.code in (401, 403):
                break
        except Exception as e:
            errors.append(f"{model}:{type(e).__name__}")
    return {"ok": False, "engine": "gemini_flash", "error": ";".join(errors) or "gemini_failed", "quota_exhausted": quota_hit}


def _transcribe_whisper(
    audio_path: str,
    *,
    whisper_bin: str = WHISPER_BIN_DEFAULT,
    model_path: str = WHISPER_MODEL_DEFAULT,
    timeout_s: int = 45,
) -> dict[str, Any]:
    """Offline ARM64 NEON whisper.cpp fallback ($0.00, zero network)."""
    t0 = time.perf_counter()
    wbin = whisper_bin if os.access(whisper_bin, os.X_OK) else (shutil.which("whisper-cli") or "")
    if not wbin or not os.access(wbin, os.X_OK):
        return {"ok": False, "engine": "whisper_cpp", "error": "whisper_cli_missing"}
    if not os.path.isfile(model_path):
        return {"ok": False, "engine": "whisper_cpp", "error": f"whisper_model_missing:{model_path}"}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {"ok": False, "engine": "whisper_cpp", "error": "ffmpeg_missing"}

    tmp_root = os.environ.get("TMPDIR", "/data/user/0/ai.antigem/files/usr/tmp")
    os.makedirs(tmp_root, exist_ok=True)
    wav = os.path.join(tmp_root, f"omega_voice_{os.getpid()}_{int(time.time() * 1000)}.wav")
    try:
        ff = subprocess.run(
            [ffmpeg, "-v", "quiet", "-y", "-i", audio_path, "-af", "highpass=f=120,dynaudnorm=f=150:g=15", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav],
            capture_output=True, text=True, timeout=20,
        )
        if ff.returncode != 0 or not os.path.isfile(wav):
            return {"ok": False, "engine": "whisper_cpp", "error": f"ffmpeg_failed:{ff.returncode}"}
        wr = subprocess.run(
            [wbin, "-m", model_path, "-f", wav, "-t", "4", "-nt", "-np", "-l", "auto"],
            capture_output=True, text=True, timeout=timeout_s,
        )
        if wr.returncode != 0:
            return {"ok": False, "engine": "whisper_cpp", "error": f"whisper_rc_{wr.returncode}:{wr.stderr[:120]}"}
        lines = [ln.strip() for ln in (wr.stdout or "").splitlines() if ln.strip()]
        txt = " ".join(lines)
        txt = re.sub(r"\[(?:BLANK_AUDIO|MUSIC|NOISE|INAUDIBLE)\]", "", txt, flags=re.IGNORECASE).strip()
        txt = " ".join(txt.split())
        if not txt:
            return {"ok": False, "engine": "whisper_cpp", "error": "whisper_empty_output"}
        return {
            "ok": True,
            "engine": "whisper_cpp",
            "model": os.path.basename(model_path),
            "text": txt,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    except Exception as _exc:
        _omega_swallow("voice_whisper", _exc)
        return {"ok": False, "engine": "whisper_cpp", "error": f"{type(_exc).__name__}:{_exc}"}
    finally:
        try:
            if os.path.exists(wav):
                os.unlink(wav)
        except OSError:
            pass


def _index_voice_into_vault(rec: dict[str, Any], paths: OmegaPaths) -> None:
    """Index transcribed voice note into omega_vault.db chats_fts so omega recall & chat-recall hit it."""
    if not os.path.isfile(paths.vault_db) or not rec.get("text"):
        return
    try:
        con = sqlite3.connect(paths.vault_db, timeout=5.0)
        con.execute("PRAGMA busy_timeout=5000")
        cols = [r[1] for r in con.execute("PRAGMA table_info(chats_fts)").fetchall()]
        if {"conv_id", "title", "heading", "body"}.issubset(set(cols)):
            cid = rec.get("conv_id") or "voice"
            heading = f"voice:{rec.get('filename', '')}"
            exists = con.execute("SELECT 1 FROM chats_fts WHERE heading = ? LIMIT 1", (heading,)).fetchone()
            if not exists:
                con.execute(
                    "INSERT INTO chats_fts(conv_id, title, heading, body) VALUES (?, ?, ?, ?)",
                    (cid, f"Voice Note ({rec.get('engine', 'voice')})", heading, rec["text"][:3000]),
                )
                con.commit()
        con.close()
    except Exception as _exc:
        _omega_swallow("voice_vault_idx", _exc, hot=True)


def transcribe_audio(
    audio_path: str,
    *,
    engine: str = "auto",
    force: bool = False,
    conv_id: str = "",
    timeout_s: int = 25,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Transcribe an audio file using Gemini 3 Flash primary with automatic offline Whisper fallback."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    ap = os.path.abspath(os.path.expanduser(audio_path))
    if not os.path.isfile(ap):
        return {"ok": False, "error": f"audio_not_found:{ap}"}

    sha = _file_sha256(ap)
    fn = os.path.basename(ap)
    if not force:
        cache = _load_cache(p)
        hit = cache.get("by_sha", {}).get(sha)
        if isinstance(hit, dict) and hit.get("text"):
            return {**hit, "ok": True, "cached": True, "ms": round((time.perf_counter() - t0) * 1000.0, 2)}

    fallback_reason = ""
    if engine == "whisper":
        res = _transcribe_whisper(ap, timeout_s=max(timeout_s, 30))
    elif engine == "gemini":
        res = _transcribe_gemini(ap, timeout_s=timeout_s)
    else:
        res = _transcribe_gemini(ap, timeout_s=timeout_s)
        if not res.get("ok"):
            fallback_reason = str(res.get("error") or "gemini_unavailable")
            res = _transcribe_whisper(ap, timeout_s=max(timeout_s, 35))

    if not res.get("ok"):
        return {
            "ok": False,
            "path": ap,
            "engine": res.get("engine", engine),
            "fallback_reason": fallback_reason,
            "error": res.get("error", "transcription_failed"),
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    if not conv_id:
        m = re.search(r"/brain/([a-f0-9-]{8,64})/\.user_uploaded/", ap)
        if m:
            conv_id = m.group(1)

    rec = {
        "sha256": sha,
        "filename": fn,
        "path": ap,
        "conv_id": conv_id,
        "engine": res["engine"],
        "model": res.get("model", ""),
        "fallback_reason": fallback_reason,
        "text": res["text"],
        "ts": int(time.time()),
    }

    cp = _cache_path(p)

    def _store() -> None:
        c = _load_cache(p)
        c["by_sha"][sha] = rec
        c["by_name"][fn] = sha
        _save_cache(c, p)

    try:
        locked_file_op(cp + ".lock", _store)
    except Exception as _exc:
        _omega_swallow("voice_cache_save", _exc)

    _index_voice_into_vault(rec, p)
    return {**rec, "ok": True, "cached": False, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}


def sync_brain_voice_notes(
    *,
    conv_id: str = "",
    max_files: int = 12,
    engine: str = "auto",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Transcribe any uncached .user_uploaded audio voice notes across AntiGem conversations."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    brain = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    if not brain.is_dir():
        return {"ok": True, "transcribed": 0, "already_cached": 0, "failed": 0, "ms": 0.0}

    pattern = f"{conv_id}/.user_uploaded/media_*.mp4" if conv_id else "*/.user_uploaded/media_*.mp4"
    files = sorted(brain.glob(pattern), key=lambda fp: fp.stat().st_mtime, reverse=True)

    transcribed = 0
    already_cached = 0
    failed = 0
    results: list[dict[str, Any]] = []
    cache = _load_cache(p)
    known_names = set((cache.get("by_name") or {}).keys())

    todo: list[Path] = []
    for fp in files:
        if fp.name in known_names:
            already_cached += 1
        elif len(todo) < max_files:
            todo.append(fp)

    for fp in todo:
        r = transcribe_audio(str(fp), engine=engine, conv_id=fp.parent.parent.name, paths=p)
        if r.get("ok"):
            transcribed += 1
            results.append({"file": fp.name, "engine": r.get("engine"), "preview": str(r.get("text", ""))[:120]})
        else:
            failed += 1
            results.append({"file": fp.name, "error": r.get("error")})

    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "transcribed": transcribed,
        "already_cached": already_cached,
        "failed": failed,
        "whisper_ready": os.access(WHISPER_BIN_DEFAULT, os.X_OK) and os.path.isfile(WHISPER_MODEL_DEFAULT),
        "results": results,
    }


def search_voice_transcripts(query: str, *, limit: int = 6, paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    """Fast (<2ms) keyword + phrase search over cached voice-note transcripts."""
    p = paths or get_paths()
    toks = [t.lower() for t in re.findall(r"[a-zA-Z0-9_\u4e00-\u9fff\u0400-\u04ff]{2,}", query or "")]
    if not toks:
        return []
    cache = _load_cache(p)
    scored: list[tuple[float, dict[str, Any]]] = []
    for rec in (cache.get("by_sha") or {}).values():
        txt = str(rec.get("text") or "")
        low = txt.lower()
        hits = sum(1 for t in toks if t in low)
        if hits > 0:
            score = hits / float(len(toks))
            if query.lower().strip() in low:
                score += 0.5
            scored.append((score, rec))
    scored.sort(key=lambda x: (x[0], int(x[1].get("ts") or 0)), reverse=True)
    out: list[dict[str, Any]] = []
    for sc, rec in scored[: max(1, int(limit))]:
        out.append({
            "source": "voice",
            "title": f"[Voice {rec.get('engine', 'auto')}] {rec.get('filename', '')}",
            "conv_id": rec.get("conv_id", ""),
            "snippet": str(rec.get("text") or "")[:240],
            "score": round(sc, 3),
        })
    return out


def voice_status(paths: OmegaPaths | None = None) -> dict[str, Any]:
    p = paths or get_paths()
    cache = _load_cache(p)
    recs = list((cache.get("by_sha") or {}).values())
    by_eng: dict[str, int] = {}
    for r in recs:
        e = str(r.get("engine") or "unknown")
        by_eng[e] = by_eng.get(e, 0) + 1
    return {
        "ok": True,
        "cached_transcripts": len(recs),
        "by_engine": by_eng,
        "whisper_cli": WHISPER_BIN_DEFAULT if os.access(WHISPER_BIN_DEFAULT, os.X_OK) else "",
        "whisper_model": WHISPER_MODEL_DEFAULT if os.path.isfile(WHISPER_MODEL_DEFAULT) else "",
        "whisper_ready": os.access(WHISPER_BIN_DEFAULT, os.X_OK) and os.path.isfile(WHISPER_MODEL_DEFAULT),
        "cache_path": _cache_path(p),
    }
