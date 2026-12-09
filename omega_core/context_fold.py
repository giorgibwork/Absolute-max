"""Active Context Folding + Observation Masking engine (2026).

Combines two deterministic, zero-LLM-token techniques for long agent
trajectories:

* **Observation masking** — :func:`mask_observation` keeps error /
  traceback lines, PASS/FAIL and exit-code lines, ``file:line``
  locators, URLs and numeric metrics verbatim while collapsing the
  repetitive middle of a noisy log into a single
  ``[... masked N lines, full trace at <path> ...]`` anchor.
* **Context folding** — :func:`fold_trajectory` compresses a whole
  trajectory into a structured Fold Card (<= 1600 chars) and persists
  the full raw trace plus the card in a SQLite WAL store, so folded
  branches survive ``/compact`` in a fraction of the active-context
  budget and can be unfolded verbatim on demand by ``fold_id`` via
  :func:`unfold_trajectory`.

Ratio convention (used consistently everywhere in this module):
``ratio`` / ``compression_ratio`` = folded-or-masked size divided by
raw size, so ``0.1`` means the active context is 10x smaller.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from typing import Any

from omega_core.errors import swallow

from . import OmegaPaths, get_paths

__all__ = [
    "fold_db_path",
    "fold_trajectory",
    "list_folds",
    "mask_observation",
    "render_folded_context",
    "unfold_trajectory",
]

# ---------------------------------------------------------------------------
# Anchor extraction patterns
# ---------------------------------------------------------------------------

_URL_RX = re.compile(r"https?://[^\s\"'<>)\]}]+")
_FILE_URL_RX = re.compile(r"file://[^\s\"'<>)\]}]+")
# file.py:123(:45) and file.py", line 123 locator forms.
_LOCATOR_RX = re.compile(
    r"(?:[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*\.[A-Za-z0-9]{1,10}"
    r"(?:\"?,\s*line\s+\d+(?::\d+)?|:\d+(?::\d+)?))"
)
_ABS_LOCATOR_RX = re.compile(r"(?:/[A-Za-z0-9_.\-]+)+:\d+(?::\d+)?")
_METRIC_RX = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:ms|µs|μs|us|ns|seconds?|sec|MB|GB|KB|TB|tokens?|bytes?|%|s)(?![A-Za-z])",
    re.IGNORECASE,
)
_COUNT_METRIC_RX = re.compile(
    r"\b\d+\s+(?:passed|failed|errors?|tests?|lines?|chars?|items?|hits?|warnings?|skipped)\b",
    re.IGNORECASE,
)
_EXIT_RX = re.compile(
    r"\b(?:exit(?:[_ ]code)?|return[_ ]?code|rc)\s*[:=]?\s*-?\d+\b|\bexit\s*\(\s*-?\d+\s*\)",
    re.IGNORECASE,
)
_PASS_RX = re.compile(r"\bPASS(?:ED)?\b", re.IGNORECASE)
_FAIL_RX = re.compile(r"\bFAIL(?:ED|URE)?\b", re.IGNORECASE)
_PASSFAIL_RX = re.compile(r"\b(?:PASS|FAIL)(?:ED)?\b|\bpass(?:ed)?\b|\bfail(?:ed|ure)?\b", re.IGNORECASE)
_ERROR_RX = re.compile(
    r"traceback|exception|error|err\b|failed|failure|fatal|panic|segfault|"
    r"core dumped|denied|timed out|timeout|assertionerror|syntaxerror|"
    r"valueerror|typeerror|runtimeerror|oserror|keyerror|indexerror",
    re.IGNORECASE,
)

_TOKEN_PATTERNS = (
    _FILE_URL_RX,
    _URL_RX,
    _ABS_LOCATOR_RX,
    _LOCATOR_RX,
    _EXIT_RX,
    _COUNT_METRIC_RX,
    _METRIC_RX,
)
_TOKEN_TRAILING = ".,;:\"')]\\}>"

_CARD_MAX_CHARS = 1600


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _coerce_int(value: Any, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except Exception as exc:
        swallow("context_fold_int", exc)
        return default


def _clip_end(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3] + "..."


def _clip_middle(text: str, limit: int) -> str:
    """Clip an over-long line keeping both ends (head + tail carry anchors)."""
    if len(text) <= limit:
        return text
    if limit <= 10:
        return text[:limit]
    suffix_len = (limit - 3) // 2
    prefix_len = limit - 3 - suffix_len
    return text[:prefix_len] + "..." + text[-suffix_len:]


def _clean_token(token: str) -> str:
    return token.strip().rstrip(_TOKEN_TRAILING)


def _extract_anchor_tokens(text: str) -> list[str]:
    """All anchor tokens (URLs, file:line, exit codes, metrics) in text order."""
    if not text:
        return []
    matches: list[tuple[int, int, str]] = []
    for pattern in _TOKEN_PATTERNS:
        for match in pattern.finditer(text):
            token = _clean_token(match.group(0))
            if token:
                matches.append((match.start(), match.end(), token))
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    out: list[str] = []
    seen: set[str] = set()
    max_end = -1
    for start, end, token in matches:
        if start < max_end:
            continue  # inside an already-kept longer token span
        max_end = max(max_end, end)
        if token not in seen:
            seen.add(token)
            out.append(token)
    return out


def _line_tier(line: str) -> int:
    """3=critical (error/traceback/PASS/FAIL/exit/file:line), 2=URL, 1=metric, 0=spam."""
    stripped = line.strip()
    if not stripped:
        return 0
    if (
        stripped.startswith(("Traceback (most recent call last)", 'File "', "File '"))
        or _ERROR_RX.search(line)
        or _PASSFAIL_RX.search(line)
        or _EXIT_RX.search(line)
        or _LOCATOR_RX.search(line)
        or _ABS_LOCATOR_RX.search(line)
    ):
        return 3
    if _URL_RX.search(line) or _FILE_URL_RX.search(line):
        return 2
    if _METRIC_RX.search(line) or _COUNT_METRIC_RX.search(line):
        return 1
    return 0


def _is_dead_end_line(line: str) -> bool:
    if _PASS_RX.search(line) and not _ERROR_RX.search(line) and not _FAIL_RX.search(line):
        return False
    return bool(
        _ERROR_RX.search(line)
        or _FAIL_RX.search(line)
        or line.strip().startswith("Traceback (most recent call last)")
    )


def _preserved_anchors(raw: str, lines: list[str], tokens: list[str]) -> list[str]:
    """Anchor tokens plus verbatim critical lines, deduped in first-seen order."""
    out: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        cleaned = value.strip()
        if cleaned and cleaned not in seen and len(out) < 256:
            seen.add(cleaned)
            out.append(cleaned)

    for token in tokens:
        _add(token)
    for line in lines:
        if _line_tier(line) == 3:
            _add(line.strip())
    return out


def _save_full(raw: str, save_full_dir: str) -> str | None:
    if not raw or not save_full_dir:
        return None
    try:
        os.makedirs(save_full_dir, exist_ok=True)
        digest = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]
        path = os.path.join(str(save_full_dir), f"masked-{digest}.log")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(raw)
        return path
    except Exception as exc:
        swallow("context_fold_mask_save", exc)
        return None


def _mask_marker(masked_lines: int, display_path: str) -> str:
    return f"[... masked {masked_lines} lines, full trace at {display_path} ...]"


# ---------------------------------------------------------------------------
# Observation masking
# ---------------------------------------------------------------------------


def mask_observation(
    raw_text: str,
    *,
    max_lines: int = 24,
    max_chars: int = 1800,
    save_full_dir: str | None = None,
) -> dict[str, Any]:
    """Deterministically mask a verbose observation.

    Error/traceback lines, PASS/FAIL/exit-code lines, ``file:line``
    locators, URLs and numeric metrics are always preserved (in tier
    priority: critical > URL > metric > head/tail context) while the
    repetitive remainder collapses into a single
    ``[... masked N lines, full trace at <path> ...]`` anchor.  When
    ``save_full_dir`` is given the full raw text is written there and
    the marker (and ``saved_path``) reference that file.

    Returns ``{'masked_text', 'raw_chars', 'masked_chars', 'ratio',
    'saved_path', 'preserved_anchors'}`` where ``ratio`` is
    ``masked_chars / raw_chars`` (``1.0`` for empty input).
    """
    raw = raw_text if isinstance(raw_text, str) else str(raw_text or "")
    raw_chars = len(raw)
    max_lines = max(1, _coerce_int(max_lines, 24))
    max_chars = max(1, _coerce_int(max_chars, 1800))
    lines = raw.splitlines()
    tokens = _extract_anchor_tokens(raw)
    preserved = _preserved_anchors(raw, lines, tokens)
    saved_path = _save_full(raw, save_full_dir) if save_full_dir else None

    if len(lines) <= max_lines and raw_chars <= max_chars:
        return {
            "masked_text": raw,
            "raw_chars": raw_chars,
            "masked_chars": raw_chars,
            "ratio": 1.0,
            "saved_path": saved_path,
            "preserved_anchors": preserved,
        }

    display_path = saved_path or "unsaved"
    total_lines = len(lines)
    tiers = [_line_tier(line) for line in lines]
    rendered = [_clip_middle(line, 320) for line in lines]

    # Candidate lines in preservation-priority order, exact duplicates
    # only once (their text is already present), head/tail last.
    candidates: list[int] = []
    seen_text: set[str] = set()

    def _add_candidate(index: int) -> None:
        if index < 0 or index >= total_lines:
            return
        key = rendered[index].strip()
        if not key or key in seen_text:
            return
        seen_text.add(key)
        candidates.append(index)

    for wanted_tier in (3, 2, 1):
        for index, tier in enumerate(tiers):
            if tier == wanted_tier:
                _add_candidate(index)
    for index in (0, 1, total_lines - 2, total_lines - 1):
        _add_candidate(index)

    selected: list[int] = []
    selected_chars = 0
    for index in candidates:
        new_count = len(selected) + 1
        masked_after = total_lines - new_count
        lines_after = new_count + (1 if masked_after > 0 else 0)
        chars_after = selected_chars + len(rendered[index])
        if masked_after > 0:
            chars_after += len(_mask_marker(masked_after, display_path))
        if lines_after > 1:
            chars_after += lines_after - 1  # newlines
        fits = lines_after <= max_lines and chars_after <= max_chars
        # The first critical line is kept even if it alone busts a tiny
        # budget: losing every anchor is worse than exceeding max_chars.
        if fits or (tiers[index] == 3 and not selected):
            selected.append(index)
            selected_chars += len(rendered[index])

    selected_sorted = sorted(selected)
    masked_total = total_lines - len(selected_sorted)

    def _build_body() -> list[str]:
        body: list[str] = []
        marker = _mask_marker(masked_total, display_path)
        inserted = False
        previous = -1
        for index in selected_sorted:
            if index - previous - 1 > 0 and not inserted:
                body.append(marker)
                inserted = True
            body.append(rendered[index])
            previous = index
        if masked_total > 0 and not inserted:
            body.append(marker)
        return body

    body = _build_body()

    # Compact appendix for anchor tokens (URLs/metrics) whose whole
    # lines were collapsed: tokens survive even when lines do not fit.
    body_chars = len("\n".join(body))
    present_text = "\n".join(body)
    missing_tokens = [token for token in tokens if token not in present_text]
    if missing_tokens and len(body) + 1 <= max_lines:
        appendix = "anchors: "
        chosen = 0
        for token in missing_tokens:
            piece = token if chosen == 0 else f" | {token}"
            if body_chars + 1 + len(appendix) + len(piece) <= max_chars:
                appendix += piece
                chosen += 1
        if chosen:
            body.append(appendix)

    masked_text = "\n".join(body)
    masked_chars = len(masked_text)
    return {
        "masked_text": masked_text,
        "raw_chars": raw_chars,
        "masked_chars": masked_chars,
        "ratio": round(masked_chars / raw_chars, 6) if raw_chars else 1.0,
        "saved_path": saved_path,
        "preserved_anchors": preserved,
    }


# ---------------------------------------------------------------------------
# SQLite WAL fold store
# ---------------------------------------------------------------------------


def fold_db_path(paths: OmegaPaths | None = None) -> str:
    """Path of the persistent fold store (``<state_dir>/context_folds.db``)."""
    p = paths or get_paths()
    os.makedirs(p.state_dir, exist_ok=True)
    return os.path.join(p.state_dir, 'context_folds.db')


def _connect(paths: OmegaPaths | None = None) -> sqlite3.Connection:
    p = paths or get_paths()
    db_path = os.path.join(p.state_dir, 'context_folds.db')
    os.makedirs(p.state_dir, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=5.0)
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA synchronous=NORMAL;")
        con.execute("PRAGMA busy_timeout=5000;")
        con.execute(
            "CREATE TABLE IF NOT EXISTS folds ("
            "fold_id TEXT PRIMARY KEY, conv_id TEXT, label TEXT, card_json TEXT, "
            "raw_text TEXT, raw_chars INT, folded_chars INT, compression_ratio REAL, "
            "created_at REAL)"
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_folds_conv_fold ON folds(conv_id, fold_id)")
        con.commit()
    except Exception as exc:
        swallow("context_fold_connect", exc)
        try:
            con.close()
        except Exception as close_exc:
            swallow("context_fold_connect_close", close_exc)
        raise
    return con


def _parse_card(card_json: Any) -> dict[str, Any]:
    if isinstance(card_json, dict):
        return dict(card_json)
    if not card_json:
        return {}
    try:
        data = json.loads(str(card_json))
    except Exception as exc:
        swallow("context_fold_card_parse", exc)
        return {}
    return data if isinstance(data, dict) else {"value": data}


def _query_folds(
    paths: OmegaPaths | None,
    conv_id: str | None,
    *,
    limit: int | None,
    order_by_fold_id: bool,
) -> list[dict[str, Any]]:
    con = _connect(paths)
    try:
        order_sql = "fold_id ASC" if order_by_fold_id else "created_at ASC, fold_id ASC"
        sql = (
            "SELECT fold_id, conv_id, label, card_json, raw_chars, folded_chars, "
            "compression_ratio, created_at FROM folds"
        )
        params: list[Any] = []
        if conv_id is not None:
            sql += " WHERE conv_id = ?"
            params.append(conv_id)
        sql += f" ORDER BY {order_sql}"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))
        rows = con.execute(sql, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Fold cards
# ---------------------------------------------------------------------------


def _clean_list(values: Any, *, max_items: int, max_chars: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        cleaned = _clip_end(str(value).strip(), max_chars)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


def _auto_facts(raw: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        cleaned = _clip_end(value.strip(), 300)
        if cleaned and cleaned not in seen and len(out) < 6:
            seen.add(cleaned)
            out.append(cleaned)

    for line in raw.splitlines():
        if _line_tier(line) > 0:
            _add(line)
    if len(out) < 6:
        for line in raw.splitlines():
            _add(line)
    return out


def _auto_dead_ends(raw: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for line in raw.splitlines():
        cleaned = _clip_end(line.strip(), 300)
        if cleaned and cleaned not in seen and _is_dead_end_line(line):
            seen.add(cleaned)
            out.append(cleaned)
        if len(out) >= 6:
            break
    return out


def _render_card_markdown(card: dict[str, Any]) -> str:
    lines: list[str] = [f'<fold id="{card["fold_id"]}">']
    lines.append(f"fold_id: {card['fold_id']}")
    lines.append(f"label: {card['label']}")
    lines.append("key_facts:")
    if card["key_facts"]:
        lines.extend(f"- {fact}" for fact in card["key_facts"])
    else:
        lines.append("- (none)")
    lines.append("anchors:")
    if card["anchors"]:
        lines.extend(f"- {anchor}" for anchor in card["anchors"])
    else:
        lines.append("- (none)")
    lines.append("dead_ends_ruled_out:")
    if card["dead_ends_ruled_out"]:
        lines.extend(f"- {item}" for item in card["dead_ends_ruled_out"])
    else:
        lines.append("- (none)")
    lines.append(f"falsifier: {card['falsifier'] or '(none recorded)'}")
    lines.append(f"compression_ratio: {float(card['compression_ratio']):.6f}")
    lines.append(f"unfold_handle: {card['fold_id']}")
    lines.append(f"unfold: unfold_trajectory('{card['fold_id']}')")
    lines.append("</fold>")
    return "\n".join(lines)


def _drop_one_card_item(card: dict[str, Any]) -> bool:
    """Drop the last item of the currently longest card section."""
    sections = [card["key_facts"], card["anchors"], card["dead_ends_ruled_out"]]
    best_index = -1
    best_size = -1
    for index, section in enumerate(sections):
        if not section:
            continue
        size = sum(len(str(item)) for item in section)
        if size >= best_size:
            best_size = size
            best_index = index
    if best_index < 0:
        return False
    sections[best_index].pop()
    return True


def fold_trajectory(
    label: str,
    raw_trace: str,
    *,
    facts: list[str] | None = None,
    anchors: list[str] | None = None,
    dead_ends: list[str] | None = None,
    falsifier: str = "",
    conv_id: str = "default",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Fold a raw trajectory into a <=1600-char Fold Card and persist it.

    Anchors (``file:line`` / ``file://`` / URL / metric) and error
    dead-ends are auto-extracted from ``raw_trace`` when the matching
    argument is ``None``; passing an explicit list (even ``[]``)
    overrides extraction.  The full raw trace and card JSON are stored
    in the SQLite WAL ``context_folds.db`` so the trajectory can be
    unfolded verbatim later by ``fold_id``.

    Returns ``{'ok', 'fold_id', 'card_markdown', 'card', 'raw_chars',
    'folded_chars', 'compression_ratio'}`` on success.
    """
    raw = raw_trace if isinstance(raw_trace, str) else str(raw_trace or "")
    raw_chars = len(raw)
    label_db = str(label)
    conv = str(conv_id) if conv_id else "default"
    fold_id = f"fold-{uuid.uuid4().hex[:12]}"

    key_facts = (
        _auto_facts(raw) if facts is None else _clean_list(facts, max_items=12, max_chars=300)
    )
    card_anchors = (
        _clean_list(_extract_anchor_tokens(raw)[:12], max_items=24, max_chars=200)
        if anchors is None
        else _clean_list(anchors, max_items=24, max_chars=200)
    )
    card_dead_ends = (
        _auto_dead_ends(raw) if dead_ends is None else _clean_list(dead_ends, max_items=12, max_chars=300)
    )

    card: dict[str, Any] = {
        "fold_id": fold_id,
        "conv_id": conv,
        "label": _clip_end(" ".join(label_db.split()), 200),
        "key_facts": key_facts,
        "anchors": card_anchors,
        "dead_ends_ruled_out": card_dead_ends,
        "falsifier": _clip_end(str(falsifier or "").strip(), 400),
        "compression_ratio": 0.0,
        "unfold_handle": fold_id,
    }

    # Fixed-point loop: trim sections until the card fits, then settle
    # compression_ratio so it exactly matches the final markdown size.
    card_markdown = _render_card_markdown(card)
    for _ in range(200):
        card_markdown = _render_card_markdown(card)
        if len(card_markdown) > _CARD_MAX_CHARS:
            if _drop_one_card_item(card):
                continue
            if len(str(card["falsifier"])) > 10:
                card["falsifier"] = _clip_end(str(card["falsifier"]), len(str(card["falsifier"])) // 2)
                continue
            if len(str(card["label"])) > 10:
                card["label"] = _clip_end(str(card["label"]), len(str(card["label"])) // 2)
                continue
            break
        actual_ratio = round(len(card_markdown) / raw_chars, 6) if raw_chars else 1.0
        if actual_ratio == card["compression_ratio"]:
            break
        card["compression_ratio"] = actual_ratio
    card_markdown = _render_card_markdown(card)
    folded_chars = len(card_markdown)
    compression_ratio = round(folded_chars / raw_chars, 6) if raw_chars else 1.0
    card["compression_ratio"] = compression_ratio
    card["raw_chars"] = raw_chars
    card["folded_chars"] = folded_chars
    card["dead_ends"] = list(card["dead_ends_ruled_out"])
    card["unfold_command"] = f"unfold_trajectory('{fold_id}')"

    created_at = time.time()
    con: sqlite3.Connection | None = None
    try:
        con = _connect(paths)
        cursor = con.execute(
            "INSERT INTO folds (fold_id, conv_id, label, card_json, raw_text, raw_chars, "
            "folded_chars, compression_ratio, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fold_id,
                conv,
                label_db,
                json.dumps(card, ensure_ascii=False, sort_keys=True),
                raw,
                raw_chars,
                folded_chars,
                compression_ratio,
                created_at,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"fold insert rowcount={cursor.rowcount}, expected 1")
        con.commit()
    except Exception as exc:
        swallow("context_fold_insert", exc)
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "fold_id": fold_id,
            "card_markdown": card_markdown,
            "card": card,
            "raw_chars": raw_chars,
            "folded_chars": folded_chars,
            "compression_ratio": compression_ratio,
        }
    finally:
        if con is not None:
            con.close()

    return {
        "ok": True,
        "fold_id": fold_id,
        "card_markdown": card_markdown,
        "card": card,
        "raw_chars": raw_chars,
        "folded_chars": folded_chars,
        "compression_ratio": compression_ratio,
    }


# ---------------------------------------------------------------------------
# Unfold / list / render
# ---------------------------------------------------------------------------


def unfold_trajectory(
    fold_id: str,
    *,
    start: int = 0,
    limit: int = 4000,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Return an exact slice of the original raw trace for ``fold_id``."""
    fid = str(fold_id or "")
    start_at = max(0, _coerce_int(start, 0))
    limit_at = max(0, _coerce_int(limit, 4000))
    missing: dict[str, Any] = {
        "ok": False,
        "fold_id": fid,
        "text": "",
        "raw_text": "",
        "slice": "",
        "content": "",
        "start": start_at,
        "limit": limit_at,
        "returned_chars": 0,
        "raw_chars": 0,
        "total_chars": 0,
        "next_start": start_at,
        "has_more": False,
        "card": {},
    }
    con: sqlite3.Connection | None = None
    try:
        con = _connect(paths)
        row = con.execute(
            "SELECT fold_id, conv_id, label, card_json, raw_text, raw_chars, "
            "compression_ratio, created_at FROM folds WHERE fold_id = ?",
            (fid,),
        ).fetchone()
    except Exception as exc:
        swallow("context_fold_unfold", exc)
        missing["error"] = f"{type(exc).__name__}: {exc}"
        return missing
    finally:
        if con is not None:
            con.close()

    if row is None:
        missing["error"] = "fold_not_found"
        return missing

    raw = row["raw_text"] if isinstance(row["raw_text"], str) else str(row["raw_text"] or "")
    text_slice = raw[start_at : start_at + limit_at] if limit_at else ""
    next_start = start_at + len(text_slice)
    ratio_value = row["compression_ratio"]
    return {
        "ok": True,
        "fold_id": row["fold_id"],
        "conv_id": row["conv_id"],
        "label": row["label"],
        "text": text_slice,
        "raw_text": text_slice,
        "slice": text_slice,
        "content": text_slice,
        "start": start_at,
        "limit": limit_at,
        "returned_chars": len(text_slice),
        "raw_chars": len(raw),
        "total_chars": len(raw),
        "next_start": next_start,
        "has_more": next_start < len(raw),
        "compression_ratio": float(ratio_value) if ratio_value is not None else 1.0,
        "created_at": float(row["created_at"]) if row["created_at"] is not None else 0.0,
        "card": _parse_card(row["card_json"]),
    }


def _row_to_fold_summary(row: dict[str, Any]) -> dict[str, Any]:
    card = _parse_card(row.get("card_json"))
    ratio_value = row.get("compression_ratio")
    return {
        "fold_id": row.get("fold_id"),
        "conv_id": row.get("conv_id"),
        "label": row.get("label"),
        "card": card,
        "card_json": row.get("card_json"),
        "raw_chars": row.get("raw_chars"),
        "folded_chars": row.get("folded_chars"),
        "compression_ratio": float(ratio_value) if ratio_value is not None else 1.0,
        "ratio": float(ratio_value) if ratio_value is not None else 1.0,
        "created_at": float(row["created_at"]) if row.get("created_at") is not None else 0.0,
    }


def list_folds(
    conv_id: str | None = None,
    *,
    limit: int = 20,
    paths: OmegaPaths | None = None,
) -> list[dict[str, Any]]:
    """List active folds (optionally for one conversation) with stats."""
    limit_at = _coerce_int(limit, 20)
    try:
        rows = _query_folds(paths, conv_id, limit=limit_at, order_by_fold_id=False)
    except Exception as exc:
        swallow("context_fold_list", exc)
        return []
    return [_row_to_fold_summary(row) for row in rows]


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    if value:
        return [str(value)]
    return []


def _render_fold_summary(row: dict[str, Any], card: dict[str, Any]) -> str:
    fold_id = str(row.get("fold_id") or card.get("fold_id") or "")
    label = str(row.get("label") or card.get("label") or "")
    label = _clip_end(" ".join(label.split()), 80)
    ratio_value = row.get("compression_ratio")
    ratio = float(ratio_value) if ratio_value is not None else float(card.get("compression_ratio") or 1.0)
    parts: list[str] = [f"- {fold_id}"]
    if label:
        parts.append(f"label={label}")
    parts.append(f"ratio={ratio:.4f}")
    facts = _as_str_list(card.get("key_facts"))
    if facts:
        joined = "; ".join(_clip_end(fact.strip(), 140) for fact in facts[:6])
        parts.append(f"facts={_clip_end(joined, 500)}")
    anchors = _as_str_list(card.get("anchors"))
    if anchors:
        joined = " | ".join(_clip_end(anchor.strip(), 100) for anchor in anchors[:12])
        parts.append(f"anchors={_clip_end(joined, 400)}")
    dead_ends = _as_str_list(card.get("dead_ends_ruled_out") or card.get("dead_ends"))
    if dead_ends:
        joined = "; ".join(_clip_end(item.strip(), 140) for item in dead_ends[:6])
        parts.append(f"dead_ends={_clip_end(joined, 400)}")
    falsifier = _clip_end(str(card.get("falsifier") or "").strip(), 200)
    if falsifier:
        parts.append(f"falsifier={falsifier}")
    parts.append(f"unfold={fold_id}")
    return " ".join(parts)


def render_folded_context(
    conv_id: str,
    *,
    budget_chars: int = 2400,
    paths: OmegaPaths | None = None,
) -> str:
    """Render a compact ``<context_folds>`` block for ``conv_id``.

    Folds are emitted in deterministic ``fold_id`` order and the
    result never exceeds ``budget_chars``.
    """
    budget = max(0, _coerce_int(budget_chars, 2400))
    header = "<context_folds>"
    footer = "</context_folds>"
    if budget <= len(header) + len(footer):
        return (header + footer)[:budget]

    try:
        rows = _query_folds(paths, str(conv_id), limit=None, order_by_fold_id=True)
    except Exception as exc:
        swallow("context_fold_render", exc)
        rows = []

    body_lines: list[str] = []
    used = len(header) + len(footer) + 1  # header + newline before footer
    for row in rows:
        summary = _render_fold_summary(row, _parse_card(row.get("card_json")))
        cost = len(summary) + 1  # newline joining the body lines
        if used + cost <= budget:
            body_lines.append(summary)
            used += cost
            continue
        remaining = budget - used
        if remaining > 48:
            body_lines.append(_clip_end(summary, remaining - 1))
            used = budget
            break
        # Too little room for this fold: a shorter later fold may fit.

    if not body_lines:
        empty_line = _clip_end(f"(no folds for conv_id={conv_id})", max(0, budget - len(header) - len(footer) - 2))
        body_lines.append(empty_line)

    result = "\n".join([header, *body_lines, footer])
    if len(result) > budget:
        result = result[:budget]
    return result
