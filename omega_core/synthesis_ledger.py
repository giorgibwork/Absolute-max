"""Running synthesis ledger for the model running inside OMEGA OS.

Context grows, but synthesis must COMPOUND: every turn should start from the
accumulated model of the conversation (implications already established), not
re-derive from scratch. This ledger:

  1. mines implication / mechanism / evidence sentences from finished turns,
  2. keeps a deduped, capped running list per conversation,
  3. is injected by the router at the start of the next turn.

Zero-token, deterministic, KV-safe (appended after the cached prefix).
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths, locked_file_op
from .errors import swallow as _sw

MAX_FINDINGS_PER_CONV = 24
MAX_FINDING_CHARS = 220

# Sentence splitter (non-consuming) + finding-word detector.
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
_FINDING_WORD = re.compile(
    r"\b(?:implies?|therefore|root[- ]cause|because|means\s+that|so\s+the|"
    r"leverage|pattern\s+is|consequence|proves?|reveals?|bottleneck|"
    r"fixed|verified|measured)\b",
    re.IGNORECASE,
)
_NUMBER_RX = re.compile(r"\d")


def _ledger_path(p: OmegaPaths) -> str:
    return os.path.join(p.state_dir, "synthesis_ledger.json")


def _load(p: OmegaPaths) -> dict[str, list[dict[str, Any]]]:
    path = _ledger_path(p)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())[:120]


def extract_findings(text: str, limit: int = 4) -> list[str]:
    """Extract the highest-signal implication/mechanism sentences from a turn."""
    out: list[str] = []
    seen: set[str] = set()
    for sent in _SENT_SPLIT.split(text or ""):
        sent = re.sub(r"^(?:[-*•>\s]+|\d+[.)]\s+)+", "", (sent or "").strip())
        sent = re.sub(r"\*\*([^*]+)\*\*", r"\1", sent)
        sent = re.sub(r"\s+", " ", sent).strip()
        if len(sent) < 30 or len(sent) > MAX_FINDING_CHARS or not _FINDING_WORD.search(sent):
            continue
        key = _norm(sent)
        if key in seen:
            continue
        seen.add(key)
        out.append(sent[:MAX_FINDING_CHARS])
        if len(out) >= limit:
            break
    return out


def add_findings(
    conv_id: str,
    findings: list[str],
    *,
    source: str = "",
    p: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Append findings to the conversation's running synthesis (deduped, capped)."""
    pp = p or get_paths()
    ensure_dirs(pp)
    added = 0

    def _op() -> None:
        nonlocal added
        data = _load(pp)
        entries = data.setdefault(conv_id, [])
        existing = {_norm(e.get("text", "")) for e in entries}
        for f in findings:
            k = _norm(f)
            if not k or k in existing:
                continue
            entries.append({"text": f[:MAX_FINDING_CHARS], "ts": int(time.time()), "source": source[:40]})
            existing.add(k)
            added += 1
        data[conv_id] = entries[-MAX_FINDINGS_PER_CONV:]
        atomic_json_write(_ledger_path(pp), data)

    try:
        locked_file_op(_ledger_path(pp) + ".lock", _op)
    except Exception as _exc:
        _sw("synthesis_ledger", _exc, hot=True)
    return {"ok": True, "added": added, "conv_id": conv_id}


def mine_text(conv_id: str, text: str, *, source: str = "", limit: int = 4, p: OmegaPaths | None = None) -> dict[str, Any]:
    """Extract + store findings from a finished turn."""
    return add_findings(conv_id, extract_findings(text, limit=limit), source=source, p=p)


def render_running(conv_id: str, limit: int = 4, p: OmegaPaths | None = None) -> str:
    """Compact running synthesis for injection at the start of the next turn."""
    pp = p or get_paths()
    entries = _load(pp).get(conv_id) or []
    if not entries:
        return ""
    recent = entries[-limit:]
    lines = ["<running_synthesis>Established so far (do not re-derive):"]
    for e in recent:
        lines.append("  - " + str(e.get("text", ""))[:MAX_FINDING_CHARS])
    lines.append("</running_synthesis>")
    return "\n".join(lines)


def clear(conv_id: str, p: OmegaPaths | None = None) -> dict[str, Any]:
    pp = p or get_paths()

    def _op() -> None:
        data = _load(pp)
        data.pop(conv_id, None)
        atomic_json_write(_ledger_path(pp), data)

    locked_file_op(_ledger_path(pp) + ".lock", _op)
    return {"ok": True, "cleared": conv_id}


def stats(p: OmegaPaths | None = None) -> dict[str, Any]:
    pp = p or get_paths()
    data = _load(pp)
    return {
        "ok": True,
        "conversations": len(data),
        "total_findings": sum(len(v) for v in data.values()),
        "per_conv": {k: len(v) for k, v in list(data.items())[:10]},
    }
