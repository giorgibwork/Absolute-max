"""Google Research VeriHarness adversarial evidence verifier (arXiv:2610.00972).

Two lanes on top of deterministic, READ-ONLY workspace ground truth:

- Lane 1 -- Disagreement Resolver (``resolve_disagreements``): compares 2+
  candidate answers, finds conflicting file/line/symbol/metric claims and
  adjudicates them against the files actually on disk (plus an optional
  Decision-1 / free-compute tie-breaker for otherwise-unresolved conflicts).
- Lane 2 -- Consensus Challenger (``challenge_consensus``): attacks claims
  that merely *look* agreed/confident -- unverified numerics with no
  test/command evidence, claimed fixes without file probes, absolute
  ("100% fixed") language, and missing edge-case/failure-mode probes.

``verify_output`` orchestrates claim extraction -> workspace probes ->
Lane 1 -> Lane 2 and returns a grounded verdict.

Conventions (mirroring ``omega_core.free_compute`` / ``non_consensus_v2``):
- Decision-1 answers are read noul-first (``noul`` is the YES-probability;
  ``confidence`` is certainty in *either* answer and is only a fallback).
- ``decide`` and ``run_free`` are patchable module globals; ``_run_decide``
  honours patches on ``omega_core.veriharness.decide`` or
  ``omega_core.decisions.decide``.
- Offline/test mode: when ``OMEGA_HOME`` is set (or ``use_llm=False``) no
  network/subprocess LLM call is ever made.
- Workspace probes are strictly read-only: existence checks, line counts,
  and ``ast`` parses only. Files are never mutated and no shell command
  derived from claim text is ever executed.
"""
from __future__ import annotations

import ast
import math
import os
import re
import time
from typing import Any

from .errors import swallow as _omega_swallow

try:
    from .decisions import decide as _decide_impl
except Exception as _exc:  # pragma: no cover - decisions is a stdlib-only leaf module
    _omega_swallow("vh_decide_import", _exc)
    _decide_impl = None  # type: ignore[assignment]

# Patchable alias: tests may patch ``omega_core.veriharness.decide``
# or ``omega_core.decisions.decide``; ``_run_decide`` honours both targets
# (same pattern as omega_core.free_compute / omega_core.non_consensus_v2).
decide = _decide_impl
_ORIG_DECIDE = _decide_impl

# Patchable alias: tests may patch ``omega_core.veriharness.run_free``
# or ``omega_core.free_compute.run_free``; ``_call_run_free`` honours both,
# lazily importing the latter only when actually needed.
run_free = None
_ORIG_RUN_FREE = None

__all__ = [
    "challenge_consensus",
    "extract_claims",
    "probe_claim_in_workspace",
    "resolve_disagreements",
    "verify_output",
]

# ---------------------------------------------------------------------------
# Decision-1 plumbing (noul-first, 0 output tokens)
# ---------------------------------------------------------------------------


def _decision_value(ans: Any) -> float:
    """YES-probability in [0, 1] for one Decision-1 answer entry.

    ``noul`` is read FIRST and wins whenever present; certainty-style
    fallbacks (``confidence`` = max(p, 1-p)) are consulted only when no
    YES-probability key exists. Missing/unparseable values are neutral (0.5).
    """
    if isinstance(ans, (int, float)) and not isinstance(ans, bool):
        return max(0.0, min(1.0, float(ans)))
    if not isinstance(ans, dict):
        return 0.5
    value: Any = None
    if ans.get("noul") is not None:
        value = ans.get("noul")
    elif isinstance(ans.get("probabilities"), dict) and ans["probabilities"].get("yes") is not None:
        value = ans["probabilities"]["yes"]
    elif ans.get("score") is not None:
        value = ans.get("score")
    elif ans.get("probability") is not None:
        value = ans.get("probability")
    elif ans.get("prob") is not None:
        value = ans.get("prob")
    elif ans.get("confidence") is not None:
        value = ans.get("confidence")
    try:
        return max(0.0, min(1.0, float(value))) if value is not None else 0.5
    except (TypeError, ValueError):
        return 0.5


# Alias matching the non_consensus_v2 naming.
_decision_confidence = _decision_value


def _run_decide(input_text: str, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Resolve ``decide()`` honouring patches on either this module or ``omega_core.decisions``."""
    patched = globals().get("decide")
    if patched is not None and patched is not _ORIG_DECIDE and callable(patched):
        try:
            return patched(input_text, questions, model="gemini-decision-1", cache_ttl=1800, timeout=10)
        except TypeError:
            try:
                return patched(input_text, questions)
            except Exception as _exc:
                _omega_swallow("vh_decide_patched", _exc)
                return {"ok": False, "error": "decide_exception"}
        except Exception as _exc:
            _omega_swallow("vh_decide_patched", _exc)
            return {"ok": False, "error": "decide_exception"}
    try:
        from .decisions import decide as _impl
    except Exception as _exc:
        _omega_swallow("vh_decide_import", _exc)
        return {"ok": False, "error": "decisions_unavailable"}
    if _impl is None or not callable(_impl):
        return {"ok": False, "error": "decisions_unavailable"}
    try:
        return _impl(input_text, questions, model="gemini-decision-1", cache_ttl=1800, timeout=10)
    except Exception as _exc:
        _omega_swallow("vh_decide_real", _exc)
        return {"ok": False, "error": "decide_exception"}


def _decide_is_patched() -> bool:
    """True when a test (or caller) replaced decide() on either module."""
    try:
        patched = globals().get("decide")
        if patched is not None and patched is not _ORIG_DECIDE and callable(patched):
            return True
        from . import decisions as _dec_mod

        current = getattr(_dec_mod, "decide", None)
        return current is not None and _ORIG_DECIDE is not None and current is not _ORIG_DECIDE
    except Exception as _exc:
        _omega_swallow("vh_decide_patch_check", _exc)
        return False


def _run_free_is_patched() -> bool:
    """True when run_free was replaced on this module or on omega_core.free_compute."""
    try:
        if callable(globals().get("run_free")):
            return True
        orig = globals().get("_ORIG_RUN_FREE")
        if orig is None:
            return False
        from . import free_compute as _fc_mod

        current = getattr(_fc_mod, "run_free", None)
        return current is not None and current is not orig
    except Exception as _exc:
        _omega_swallow("vh_run_free_patch_check", _exc)
        return False


def _call_run_free(prompt: str, *, role: str = "fast", timeout: int = 20) -> str:
    """Call free_compute.run_free honouring patches; return cleaned text or ''."""
    global _ORIG_RUN_FREE
    fn = globals().get("run_free")
    if not callable(fn):
        try:
            from .free_compute import run_free as _fresh

            fn = _fresh
            if _ORIG_RUN_FREE is None:
                _ORIG_RUN_FREE = _fresh
        except Exception as _exc:
            _omega_swallow("vh_run_free_import", _exc)
            return ""
    try:
        try:
            res = fn(prompt, role=role, timeout=int(timeout), fallback=True)
        except TypeError:
            try:
                res = fn(prompt, role=role)
            except TypeError:
                res = fn(prompt)
    except Exception as _exc:
        _omega_swallow("vh_run_free_call", _exc)
        return ""
    text = ""
    if isinstance(res, dict):
        text = str(res.get("text") or res.get("stdout") or "")
    elif isinstance(res, str):
        text = res
    else:
        text = str(getattr(res, "text", "") or "")
    if text.strip():
        try:
            from .free_compute import _clean_opencode_output

            cleaned = _clean_opencode_output(text)
            if cleaned:
                text = cleaned
        except Exception as _exc:
            _omega_swallow("vh_run_free_clean", _exc)
    return text.strip()


def _is_offline_llm() -> bool:
    """OMEGA_HOME set == isolated test sandbox: never touch network/subprocess LLM."""
    return bool(os.environ.get("OMEGA_HOME"))


def _decide_scores_for(context: str, instructions: list[str]) -> list[float] | None:
    """Score each instruction with ONE noul Decision-1 pass; None if unavailable."""
    if not instructions:
        return None
    questions: dict[str, dict[str, Any]] = {
        f"q{i}": {"type": "noul", "instructions": ins} for i, ins in enumerate(instructions)
    }
    try:
        dec = _run_decide(context, questions) or {}
    except Exception as _exc:
        _omega_swallow("vh_decide_scores", _exc)
        return None
    answers = dec.get("answers") if isinstance(dec, dict) else None
    if not isinstance(answers, dict) or not answers:
        return None
    lowered = {str(k).lower(): v for k, v in answers.items()}
    scores: list[float] = []
    any_found = False
    for i in range(len(instructions)):
        entry = lowered.get(f"q{i}")
        if entry is None:
            scores.append(0.5)
        else:
            any_found = True
            scores.append(round(_decision_value(entry), 4))
    return scores if any_found else None


def _llm_pick_winner(
    values: list[str],
    context: str,
    *,
    role: str = "fast",
) -> dict[str, Any] | None:
    """Adjudicate between mutually exclusive claim values (Decision-1 + free_compute).

    Sequencing: when only one of decide/run_free is patched (tests), only the
    patched path runs -- the real other path (network / opencode subprocess)
    is never touched implicitly. With neither patched, Decision-1 runs first
    and free_compute is the fallback; with both patched, both run and
    Decision-1 (noul-first) wins ties.
    """
    if _is_offline_llm() or len(values) < 2:
        return None
    value_lines = "\n".join(f"[V{i}] {v}" for i, v in enumerate(values))
    full_context = f"{context}\n\nCLAIM VALUES UNDER DISPUTE:\n{value_lines}"
    instructions = [
        f"Is claim value [V{i}] ({values[i]}) the correct, workspace-grounded one "
        f"among the disputed values?"
        for i in range(len(values))
    ]
    decide_patched = _decide_is_patched()
    rf_patched = _run_free_is_patched()
    result: dict[str, Any] = {"winner_index": None, "mode": None, "scores": None, "text": ""}

    scores: list[float] | None = None
    if decide_patched or not rf_patched:
        scores = _decide_scores_for(full_context, instructions)
    if scores is not None:
        result["scores"] = scores
        result["mode"] = "decision1"
        best = max(range(len(scores)), key=lambda j: scores[j])
        runners = [s for j, s in enumerate(scores) if j != best]
        if scores[best] >= 0.6 and (not runners or scores[best] > max(runners)):
            result["winner_index"] = best
            # Decision-1 already adjudicated at 0 output tokens: never spawn
            # the (slow) free_compute path as well.
            return result
    if rf_patched or not decide_patched:
        prompt = (
            "You are an adversarial evidence adjudicator. Pick exactly one winning "
            "claim value based only on the workspace probe evidence below. "
            "Reply with the winner on its own line like 'WINNER: <value>'.\n\n"
            f"{full_context}"
        )
        text = _call_run_free(prompt, role=role)
        if text:
            if result["mode"] is None:
                result["mode"] = "free_compute"
            result["text"] = text[:600]
            if result["winner_index"] is None:
                _, _, tail = text.partition("WINNER:")
                haystack = (tail or text).lower()
                hits = [i for i, v in enumerate(values) if v.strip().lower() and v.strip().lower() in haystack]
                if len(hits) == 1:
                    result["winner_index"] = hits[0]
    if result["mode"] is None and result["winner_index"] is None:
        return None
    return result


# ---------------------------------------------------------------------------
# 1. Claim extraction
# ---------------------------------------------------------------------------

_EXT = r"(?:py|ts|tsx|js|jsx|mjs|cjs|md|json|toml|yaml|yml|txt|sh|rs|go|java|cpp|cc|c|h|rb|log|db|csv|html|css|xml|ini|cfg)"

_PATH_RE = re.compile(
    r"(?:~/[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*\." + _EXT + r"\b"
    r"|/[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*\." + _EXT + r"\b"
    r"|(?:[A-Za-z0-9_.\-]+/)+[A-Za-z0-9_.\-]+\." + _EXT + r"\b"
    r"|(?:[A-Za-z0-9_\-]+/)+[A-Za-z0-9_\-]+\.[A-Za-z][A-Za-z0-9]{0,7}\b"
    r"|\b[A-Za-z0-9_\-]+\." + _EXT + r"\b)"
)

_LINE_REF_RE = re.compile(
    r"((?:~?/)?(?:[A-Za-z0-9_.\-]+/)*[A-Za-z0-9_.\-]+\.[A-Za-z][A-Za-z0-9]*):(\d{1,7})(?:-(\d{1,7}))?"
)

_FRAMEWORK_PROPER_NOUNS = {
    "node.js", "next.js", "react.js", "vue.js", "nuxt.js", "three.js",
    "express.js", "d3.js", "chart.js", "nest.js", "svelte.js", "angular.js",
    "ember.js", "backbone.js", "alpine.js", "solid.js", "remix.js",
    "astro.js", "electron.js",
}

_HOST_LIKELY_RE = re.compile(r"^(?:[A-Za-z0-9\-]+\.)+(?:com|org|net|io|dev|ai|co|edu|gov)$")

_SYMBOL_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)`")

_FRACTION_RE = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")
_PERCENT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*%")
_COUNT_RE = re.compile(
    r"\b(\d{1,3}(?:,\d{3})+|\d+)\s+"
    r"(tests?|errors?|failures?|passes|passed|passing|files?|lines?|functions?|classes|claims?|ms|milliseconds?|seconds?|minutes?)\b",
    re.IGNORECASE,
)
_NEXT_WORD_RE = re.compile(r"\s*([A-Za-z]+)")

_ACTION_RE = re.compile(
    r"\b(fixed|fixing|removed|removing|verified|verifying|wired|wiring|implemented|implementing|"
    r"added|adding|deleted|deleting|patched|patching|updated|updating|created|creating|"
    r"refactored|refactoring|resolved|resolving|deployed|deploying)\b",
    re.IGNORECASE,
)

_KNOWN_EXT_SET = {
    "py", "ts", "tsx", "js", "jsx", "mjs", "cjs", "md", "json", "toml", "yaml", "yml",
    "txt", "sh", "rs", "go", "java", "cpp", "cc", "c", "h", "rb", "log", "db", "csv",
    "html", "css", "xml", "ini", "cfg",
}
_SYMBOL_LITERAL_BLOCKLIST = {"true", "false", "none", "null"}


def _is_sentence_terminator(text: str, i: int) -> bool:
    """True if text[i] ends a sentence. '.' only counts when followed by
    whitespace/end, so paths (foo.py), decimals (0.5) and versions (1.2.3)
    do not split sentences."""
    ch = text[i]
    if ch in ("!", "?", "\n"):
        return True
    if ch == ".":
        return i + 1 >= len(text) or text[i + 1].isspace()
    return False


def _sentence_bounds(text: str, pos: int) -> tuple[int, int]:
    start = 0
    for i in range(min(pos, len(text))):
        if _is_sentence_terminator(text, i):
            start = i + 1
    end = len(text)
    for i in range(pos, len(text)):
        if _is_sentence_terminator(text, i):
            end = i
            break
    return start, end


def _sentence_at(text: str, pos: int) -> str:
    s, e = _sentence_bounds(text, pos)
    return text[s:e].strip()


def _inside_url(text: str, start: int) -> bool:
    prefix = text[:start]
    cut = max(prefix.rfind(" "), prefix.rfind("\n"), prefix.rfind("`"), prefix.rfind("("), prefix.rfind('"'), prefix.rfind("'"))
    segment = prefix[cut + 1:]
    return "://" in segment


def _clean_path_token(token: str) -> str:
    return token.strip().strip("`\"'").rstrip(".,;:!?)]}\"")


def extract_claims(text: Any) -> list[dict[str, Any]]:
    """Extract structured, testable claims from an answer/plan/summary.

    Claim kinds: ``file_path``, ``line_ref``, ``symbol``, ``numeric``,
    ``action``. Every claim carries ``kind``/``type``, ``text``, ``value``
    and the originating ``sentence``; kind-specific fields (``file_path``,
    ``line``, ``symbol``, ``numerator``/``denominator``/``percent``/``count``/
    ``unit``, ``verb``) are populated where applicable. Symbols and actions
    are anchored to a file path mentioned in the same sentence when present.
    Results are de-duplicated and ordered by appearance in the text.
    """
    if text is None:
        return []
    text_str = "" if isinstance(text, bytes) else str(text)
    if not text_str.strip():
        return []

    # Internal items: (start, priority, dedupe_key, claim)
    items: list[tuple[int, int, tuple[Any, ...], dict[str, Any]]] = []
    seen_keys: set[tuple[Any, ...]] = set()

    def _add(start: int, priority: int, key: tuple[Any, ...], claim: dict[str, Any]) -> None:
        if key in seen_keys:
            return
        seen_keys.add(key)
        items.append((start, priority, key, claim))

    # -- line references first (their spans suppress plain file_path hits) --
    line_spans: list[tuple[int, int]] = []
    file_tokens: list[tuple[int, int, str]] = []  # (start, end, path) incl. line-ref files
    for m in _LINE_REF_RE.finditer(text_str):
        file_part, line_part, end_part = m.group(1), m.group(2), m.group(3)
        ext = file_part.rsplit(".", 1)[-1].lower() if "." in file_part else ""
        if ext not in _KNOWN_EXT_SET and "/" not in file_part:
            continue
        if _HOST_LIKELY_RE.match(file_part.rsplit(":", 1)[0].rsplit("/", 1)[-1]):
            continue
        if _inside_url(text_str, m.start()):
            continue
        line_no = int(line_part)
        line_spans.append((m.start(), m.end()))
        file_tokens.append((m.start(), m.start() + len(file_part), file_part))
        claim = {
            "kind": "line_ref",
            "type": "line_ref",
            "text": m.group(0),
            "value": m.group(0),
            "file_path": file_part,
            "line": line_no,
            "end_line": int(end_part) if end_part else None,
            "symbol": None,
            "sentence": _sentence_at(text_str, m.start()),
        }
        _add(m.start(), 0, ("line_ref", file_part, line_no, claim["end_line"]), claim)

    # -- plain file paths --
    for m in _PATH_RE.finditer(text_str):
        if any(s <= m.start() < e for s, e in line_spans):
            continue
        if _inside_url(text_str, m.start()):
            continue
        path = _clean_path_token(m.group(0))
        if not path or path.lower() in ("e.g", "i.e"):
            continue
        is_backticked = (
            m.start() > 0
            and m.end() < len(text_str)
            and text_str[m.start() - 1] == "`"
            and text_str[m.end()] == "`"
        )
        if "/" not in path and not is_backticked and path.lower() in _FRAMEWORK_PROPER_NOUNS:
            continue
        tok_end = m.end()
        if tok_end < len(text_str) and text_str[tok_end : tok_end + 2] == "](":
            close_paren = text_str.find(")", tok_end + 2)
            if close_paren != -1 and close_paren - tok_end < 400:
                tok_end = close_paren + 1
        file_tokens.append((m.start(), tok_end, path))
        claim = {
            "kind": "file_path",
            "type": "file_path",
            "text": path,
            "value": path,
            "file_path": path,
            "line": None,
            "symbol": None,
            "sentence": _sentence_at(text_str, m.start()),
        }
        _add(m.start(), 1, ("file_path", path), claim)

    def _file_in_sentence(pos: int) -> str | None:
        s, e = _sentence_bounds(text_str, pos)
        best: tuple[int, str] | None = None
        for fs, fe, fpath in file_tokens:
            if s <= fs < e:
                dist = 0 if fs <= pos <= fe else min(abs(fs - pos), abs(fe - pos))
                # Slight tie-break preference for the immediately preceding file link (`[file](url) (`sym`)`).
                eff_dist = dist * 2 + (0 if fe <= pos else 1)
                if best is None or eff_dist < best[0]:
                    best = (eff_dist, fpath)
        return best[1] if best else None

    # -- bare "line N" refs anchored by a file in the same sentence --
    for m in re.finditer(r"\bline\s+(\d{1,7})\b", text_str, re.IGNORECASE):
        if any(s <= m.start() < e for s, e in line_spans):
            continue
        fpath = _file_in_sentence(m.start())
        if not fpath:
            continue
        line_no = int(m.group(1))
        claim = {
            "kind": "line_ref",
            "type": "line_ref",
            "text": m.group(0),
            "value": f"{fpath}:{line_no}",
            "file_path": fpath,
            "line": line_no,
            "end_line": None,
            "symbol": None,
            "sentence": _sentence_at(text_str, m.start()),
        }
        _add(m.start(), 0, ("line_ref", fpath, line_no, None), claim)

    # -- backticked symbols --
    symbol_matches: list[tuple[int, int, str]] = []
    for m in _SYMBOL_RE.finditer(text_str):
        name = m.group(1)
        if "." in name and name.rsplit(".", 1)[-1].lower() in _KNOWN_EXT_SET:
            continue  # `foo.py` is a file, not a symbol
        if name.lower() in _SYMBOL_LITERAL_BLOCKLIST:
            continue
        symbol_matches.append((m.start(), m.end(), name))
        fpath = _file_in_sentence(m.start())
        claim = {
            "kind": "symbol",
            "type": "symbol",
            "text": name,
            "value": name,
            "raw": f"`{name}`",
            "symbol": name,
            "file_path": fpath,
            "line": None,
            "sentence": _sentence_at(text_str, m.start()),
        }
        _add(m.start(), 2, ("symbol", name, fpath), claim)

    # -- numeric / metric claims (fraction > percent > count, no overlap) --
    occupied: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(start < e and s < end for s, e in occupied)

    for m in _FRACTION_RE.finditer(text_str):
        if _overlaps(m.start(), m.end()):
            continue
        occupied.append((m.start(), m.end()))
        nxt = _NEXT_WORD_RE.match(text_str[m.end():])
        unit = nxt.group(1).lower() if nxt else None
        num, den = int(m.group(1)), int(m.group(2))
        claim = {
            "kind": "numeric",
            "type": "numeric",
            "text": m.group(0),
            "value": f"{num}/{den}",
            "numerator": num,
            "denominator": den,
            "percent": None,
            "count": None,
            "unit": unit,
            "file_path": None,
            "sentence": _sentence_at(text_str, m.start()),
        }
        _add(m.start(), 3, ("numeric", f"{num}/{den}", unit), claim)

    for m in _PERCENT_RE.finditer(text_str):
        if _overlaps(m.start(), m.end()):
            continue
        occupied.append((m.start(), m.end()))
        pct = float(m.group(1))
        claim = {
            "kind": "numeric",
            "type": "numeric",
            "text": m.group(0),
            "value": pct,
            "numerator": None,
            "denominator": None,
            "percent": pct,
            "count": None,
            "unit": "%",
            "file_path": None,
            "sentence": _sentence_at(text_str, m.start()),
        }
        _add(m.start(), 3, ("numeric", f"{pct}%"), claim)

    for m in _COUNT_RE.finditer(text_str):
        if _overlaps(m.start(), m.end()):
            continue
        occupied.append((m.start(), m.end()))
        count = int(m.group(1).replace(",", ""))
        unit = m.group(2).lower()
        claim = {
            "kind": "numeric",
            "type": "numeric",
            "text": m.group(0),
            "value": count,
            "numerator": None,
            "denominator": None,
            "percent": None,
            "count": count,
            "unit": unit,
            "file_path": None,
            "sentence": _sentence_at(text_str, m.start()),
        }
        _add(m.start(), 3, ("numeric", f"{count} {unit}"), claim)

    # -- action / fix claims (one per sentence) --
    by_sentence: dict[tuple[int, int], dict[str, Any]] = {}
    for m in _ACTION_RE.finditer(text_str):
        bounds = _sentence_bounds(text_str, m.start())
        entry = by_sentence.get(bounds)
        if entry is None:
            entry = {
                "start": m.start(),
                "verbs": [],
                "bounds": bounds,
            }
            by_sentence[bounds] = entry
        verb = m.group(1).lower()
        if verb not in entry["verbs"]:
            entry["verbs"].append(verb)
    for bounds, entry in by_sentence.items():
        s, e = bounds
        sentence = text_str[s:e].strip()[:300]
        fpath = None
        best_dist = None
        for fs, _fe, fp in file_tokens:
            if s <= fs < e and (best_dist is None or abs(fs - entry["start"]) < best_dist):
                best_dist = abs(fs - entry["start"])
                fpath = fp
        sym = None
        sym_pos = None
        for ss, _se, sname in symbol_matches:
            if s <= ss < e:
                # Only bind a symbol to this action if its nearest file in the sentence matches fpath
                nearest_fp = None
                nearest_d = None
                for fs, _fe, fp in file_tokens:
                    if s <= fs < e and (nearest_d is None or abs(fs - ss) < nearest_d):
                        nearest_d = abs(fs - ss)
                        nearest_fp = fp
                if fpath is None or nearest_fp is None or nearest_fp == fpath:
                    sym = sname
                    sym_pos = ss
                    break
        _ = sym_pos
        claim = {
            "kind": "action",
            "type": "action",
            "text": sentence,
            "value": entry["verbs"][0],
            "verb": entry["verbs"][0],
            "verbs": list(entry["verbs"]),
            "file_path": fpath,
            "symbol": sym,
            "line": None,
            "sentence": sentence,
        }
        _add(entry["start"], 4, ("action", bounds, entry["verbs"][0], fpath, sym), claim)

    items.sort(key=lambda it: (it[0], it[1]))
    return [claim for _start, _prio, _key, claim in items]


# ---------------------------------------------------------------------------
# 2. Deterministic read-only workspace probes
# ---------------------------------------------------------------------------


def _workspace_root(workspace: Any) -> str:
    if workspace is None:
        return os.getcwd()
    return os.path.expanduser(str(workspace))


def _resolve_in_workspace(raw_path: Any, root: str) -> tuple[str, bool]:
    """Return (resolved_path, exists). Absolute/~ paths are checked as-is first."""
    raw = str(raw_path or "")
    expanded = os.path.expanduser(raw)
    candidates: list[str] = []
    if os.path.isabs(expanded):
        candidates.append(expanded)
    else:
        candidates.append(os.path.join(root, expanded))
    if raw.startswith("~/"):
        alt = os.path.join(root, raw[2:].lstrip("/"))
        if alt not in candidates:
            candidates.append(alt)
    for cand in candidates:
        if os.path.exists(cand):
            return cand, True
    return candidates[0], False


def _read_lines(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read().splitlines()
    except Exception as _exc:
        _omega_swallow("vh_read_lines", _exc)
        return []


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    except Exception as _exc:
        _omega_swallow("vh_read_text", _exc)
        return ""


def _py_symbol_index(source: str) -> dict[str, Any] | None:
    """Structured AST symbol index: {top_level, classes, imports, params, all}. None on parse error."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    except Exception as _exc:
        _omega_swallow("vh_ast_parse", _exc)
        return None

    top_level: set[str] = set()
    classes: dict[str, set[str]] = {}
    imports: set[str] = set()
    params: set[str] = set()
    all_names: set[str] = set()

    def _collect_target_names(tgt: ast.AST, dest: set[str]) -> None:
        for sub in ast.walk(tgt):
            if isinstance(sub, ast.Name):
                dest.add(sub.id)
                all_names.add(sub.id)

    def _collect_class_members(cls_node: ast.ClassDef) -> set[str]:
        members: set[str] = set()
        for item in cls_node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                members.add(item.name)
                all_names.add(item.name)
                if isinstance(item, ast.ClassDef):
                    nested = _collect_class_members(item)
                    classes[item.name] = nested
                    members.update(nested)
            elif isinstance(item, ast.Assign):
                for tgt in item.targets:
                    _collect_target_names(tgt, members)
            elif isinstance(item, ast.AnnAssign):
                _collect_target_names(item.target, members)
        return members

    for stmt in getattr(tree, "body", []):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            top_level.add(stmt.name)
            all_names.add(stmt.name)
        elif isinstance(stmt, ast.ClassDef):
            top_level.add(stmt.name)
            all_names.add(stmt.name)
            classes[stmt.name] = _collect_class_members(stmt)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                _collect_target_names(tgt, top_level)
        elif isinstance(stmt, ast.AnnAssign):
            _collect_target_names(stmt.target, top_level)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for alias in stmt.names:
                bound = alias.asname or alias.name.split(".")[0]
                imports.add(bound)
                top_level.add(bound)
                all_names.add(bound)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            all_names.add(node.name)
            args = node.args
            for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                params.add(a.arg)
                all_names.add(a.arg)
            if args.vararg is not None:
                params.add(args.vararg.arg)
                all_names.add(args.vararg.arg)
            if args.kwarg is not None:
                params.add(args.kwarg.arg)
                all_names.add(args.kwarg.arg)
        elif isinstance(node, ast.ClassDef):
            all_names.add(node.name)
            if node.name not in classes:
                classes[node.name] = _collect_class_members(node)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                _collect_target_names(tgt, all_names)
        elif isinstance(node, ast.AnnAssign):
            _collect_target_names(node.target, all_names)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                imports.add(bound)
                all_names.add(bound)

    return {
        "top_level": top_level,
        "classes": classes,
        "imports": imports,
        "params": params,
        "all": all_names,
    }


def _py_symbols_from_source(source: str) -> set[str] | None:
    """All defined names (functions/classes/methods/assignments/imports/params). None on parse error."""
    idx = _py_symbol_index(source)
    return idx["all"] if idx is not None else None


def _scan_symbol_in_workspace(leaf: str, root: str, *, max_files: int = 300) -> tuple[str | None, int]:
    """Bounded read-only scan for a .py definition; returns (path|None, scanned)."""
    skip_dirs = {".git", "__pycache__", ".venv", "venv", "node_modules", ".tox", ".mypy_cache"}
    scanned = 0
    found: str | None = None
    try:
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith("."))
            rel = os.path.relpath(dirpath, root)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            if depth > 6:
                dirs[:] = []
                continue
            for fn in sorted(files):
                if not fn.endswith(".py"):
                    continue
                scanned += 1
                candidate = os.path.join(dirpath, fn)
                symbols = _py_symbols_from_source(_read_text(candidate))
                if symbols is not None and leaf in symbols:
                    found = candidate
                    return found, scanned
                if scanned >= max_files:
                    return found, scanned
    except Exception as _exc:
        _omega_swallow("vh_symbol_scan", _exc)
    return found, scanned


def _normalize_claim(claim: Any) -> dict[str, Any]:
    if isinstance(claim, dict):
        return dict(claim)
    if isinstance(claim, str):
        extracted = extract_claims(claim)
        if extracted:
            return dict(extracted[0])
        return {"kind": "raw", "type": "raw", "text": claim, "value": claim}
    return {"kind": "raw", "type": "raw", "text": str(claim), "value": str(claim)}


def _claim_kind(claim: dict[str, Any]) -> str:
    kind = str(claim.get("kind") or claim.get("type") or "").strip().lower()
    if kind:
        return kind
    if claim.get("line") is not None:
        return "line_ref"
    if claim.get("symbol"):
        return "symbol"
    if claim.get("verb"):
        return "action"
    if claim.get("percent") is not None or claim.get("numerator") is not None or claim.get("count") is not None:
        return "numeric"
    if claim.get("file_path"):
        return "file_path"
    return "raw"


def _probe_symbol(claim: dict[str, Any], root: str) -> tuple[str, str]:
    symbol = str(claim.get("symbol") or claim.get("value") or claim.get("text") or "").strip().strip("`")
    leaf = symbol.split(".")[-1] if symbol else ""
    file_path = claim.get("file_path")
    if not leaf:
        return "UNVERIFIED", "symbol claim carries no symbol name"
    if file_path:
        resolved, exists = _resolve_in_workspace(file_path, root)
        if not exists:
            return "REFUTED", f"file not found for symbol `{symbol}`: {resolved}"
        if resolved.endswith(".py"):
            source = _read_text(resolved)
            idx = _py_symbol_index(source)
            if idx is None:
                if re.search(rf"^\s*(?:def|class)\s+{re.escape(leaf)}\b", source, re.MULTILINE):
                    return "VERIFIED", f"symbol `{symbol}` defined in {resolved} (regex fallback; AST parse failed)"
                return "UNVERIFIED", f"could not parse {resolved} with ast and found no `def`/`class {leaf}`"
            if "." in symbol:
                root_sym = symbol.split(".", 1)[0]
                if root_sym in idx["classes"]:
                    if leaf in idx["classes"][root_sym]:
                        return "VERIFIED", f"symbol `{symbol}` defined on class `{root_sym}` in {resolved} (AST)"
                    return "REFUTED", f"symbol `{symbol}` not defined on class `{root_sym}` in {resolved} (AST)"
                if root_sym in idx["imports"]:
                    if re.search(rf"\b{re.escape(symbol)}\b", source):
                        return "VERIFIED", f"imported symbol `{symbol}` referenced in {resolved} (AST)"
                    return "UNVERIFIED", f"module `{root_sym}` imported in {resolved}; attribute `{leaf}` not referenced directly"
                return "REFUTED", f"owner `{root_sym}` for `{symbol}` not defined or imported in {resolved} (AST)"
            if symbol in idx["top_level"] or symbol in idx["params"] or symbol in idx["all"]:
                return "VERIFIED", f"symbol `{symbol}` defined in {resolved} (AST)"
            return "REFUTED", f"symbol `{symbol}` not defined in {resolved} (AST walk)"
        source = _read_text(resolved)
        if re.search(rf"\b{re.escape(leaf)}\b", source):
            return "VERIFIED", f"symbol `{symbol}` present verbatim in {resolved}"
        return "REFUTED", f"symbol `{symbol}` not present in {resolved}"
    found_path, scanned = _scan_symbol_in_workspace(leaf, root)
    if found_path:
        return "VERIFIED", f"symbol `{symbol}` defined in {found_path} (workspace scan)"
    return (
        "UNVERIFIED",
        f"no file_path anchored to symbol `{symbol}`; scanned {scanned} .py files under {root} without finding a definition",
    )


def probe_claim_in_workspace(claim: Any, workspace: Any = None) -> dict[str, Any]:
    """Deterministic ground-truth check of one claim against files on disk.

    READ-ONLY: existence, line-count and AST checks only.
    Returns ``{claim, status: VERIFIED|REFUTED|UNVERIFIED, evidence}``
    (plus convenience ``kind``/``value`` fields).
    """
    norm = _normalize_claim(claim)
    kind = _claim_kind(norm)
    root = _workspace_root(workspace)
    status = "UNVERIFIED"
    evidence = "no deterministic workspace probe available for this claim kind"

    if kind == "file_path":
        raw_path = norm.get("file_path") or norm.get("value") or norm.get("text")
        if not raw_path:
            status, evidence = "UNVERIFIED", "file_path claim carries no path"
        else:
            resolved, exists = _resolve_in_workspace(raw_path, root)
            if exists:
                status, evidence = "VERIFIED", f"file exists: {resolved}"
            else:
                status, evidence = "REFUTED", f"file not found: {resolved} (workspace={root})"

    elif kind == "line_ref":
        raw_path = norm.get("file_path") or norm.get("value") or norm.get("text")
        line_val = norm.get("line")
        end_val = norm.get("end_line")
        if line_val is None and isinstance(raw_path, str):
            m = re.search(r":(\d{1,7})(?:-(\d{1,7}))?\s*$", raw_path)
            if m:
                line_val = int(m.group(1))
                if m.group(2) is not None:
                    end_val = int(m.group(2))
                raw_path = raw_path[: m.start()]
        try:
            line_no = int(line_val) if line_val is not None else None
        except (TypeError, ValueError):
            line_no = None
        try:
            end_no = int(end_val) if end_val is not None else None
        except (TypeError, ValueError):
            end_no = None
        if not raw_path or line_no is None:
            status, evidence = "UNVERIFIED", "line_ref claim lacks file_path or line number"
        else:
            resolved, exists = _resolve_in_workspace(raw_path, root)
            if not exists:
                status, evidence = "REFUTED", f"file not found for line ref {raw_path}:{line_no}: {resolved}"
            else:
                total = len(_read_lines(resolved))
                if end_no is not None:
                    if 1 <= line_no <= end_no <= total:
                        status, evidence = "VERIFIED", f"{resolved} has {total} lines; lines {line_no}-{end_no} are in range"
                    else:
                        status, evidence = "REFUTED", f"line range {line_no}-{end_no} out of range for {resolved} ({total} lines)"
                elif 1 <= line_no <= total:
                    status, evidence = "VERIFIED", f"{resolved} has {total} lines; line {line_no} is in range"
                else:
                    status, evidence = "REFUTED", f"line {line_no} out of range for {resolved} ({total} lines)"

    elif kind == "symbol":
        status, evidence = _probe_symbol(norm, root)

    elif kind == "numeric":
        status, evidence = (
            "UNVERIFIED",
            "numeric/metric claim has no deterministic workspace ground truth "
            "(read-only probes never execute tests); requires quoted test/command evidence",
        )

    elif kind == "action":
        file_path = norm.get("file_path")
        symbol = norm.get("symbol")
        if file_path and symbol:
            sub = dict(norm)
            sub["kind"] = "symbol"
            status, evidence = _probe_symbol(sub, root)
            evidence = f"action claim probe via anchored symbol: {evidence}"
        elif file_path:
            resolved, exists = _resolve_in_workspace(file_path, root)
            if exists:
                status, evidence = "VERIFIED", f"associated file exists: {resolved} (existence verified; action semantics need Lane-2 evidence)"
            else:
                status, evidence = "REFUTED", f"associated file not found for action claim: {resolved}"
        elif symbol:
            sub = dict(norm)
            sub["kind"] = "symbol"
            status, evidence = _probe_symbol(sub, root)
            evidence = f"action claim probe via symbol: {evidence}"
        else:
            status, evidence = "UNVERIFIED", "action claim has no associated file/symbol to probe"

    else:
        text_val = str(norm.get("text") or norm.get("value") or "")
        if text_val and ("/" in text_val or text_val.endswith(tuple(f".{e}" for e in _KNOWN_EXT_SET))):
            resolved, exists = _resolve_in_workspace(text_val, root)
            if exists:
                status, evidence = "VERIFIED", f"file exists: {resolved}"
            else:
                status, evidence = "REFUTED", f"file not found: {resolved} (workspace={root})"
        else:
            status, evidence = "UNVERIFIED", "unrecognized claim kind; no deterministic probe available"

    return {
        "claim": norm,
        "status": status,
        "evidence": evidence,
        "kind": kind,
        "value": norm.get("value", norm.get("text")),
        "file_path": norm.get("file_path"),
        "symbol": norm.get("symbol"),
        "line": norm.get("line"),
    }


# ---------------------------------------------------------------------------
# 3. Lane 1 -- Disagreement Resolver
# ---------------------------------------------------------------------------


def _candidate_text(candidate: Any) -> str:
    if isinstance(candidate, dict):
        for key in ("text", "answer", "output", "content"):
            if candidate.get(key) is not None:
                return str(candidate[key])
        return ""
    if candidate is None:
        return ""
    return str(candidate)


def _candidate_claims(candidate: Any) -> list[dict[str, Any]]:
    if isinstance(candidate, dict) and isinstance(candidate.get("claims"), list):
        return [_normalize_claim(c) for c in candidate["claims"]]
    return extract_claims(_candidate_text(candidate))


def _group_and_value(claim: dict[str, Any]) -> tuple[tuple[Any, ...], tuple[Any, ...], str] | None:
    kind = _claim_kind(claim)
    if kind == "file_path":
        path = str(claim.get("file_path") or claim.get("value") or "")
        if not path:
            return None
        return ("file_path", os.path.basename(path).lower()), ("file_path", path), path
    if kind == "line_ref":
        path = str(claim.get("file_path") or "")
        if not path and isinstance(claim.get("value"), str) and ":" in claim["value"]:
            path = claim["value"].rsplit(":", 1)[0]
        line_no = claim.get("line")
        if not path or line_no is None:
            return None
        return ("line_ref", os.path.basename(path).lower()), ("line_ref", path, int(line_no)), f"{path}:{line_no}"
    if kind == "symbol":
        symbol = str(claim.get("symbol") or claim.get("value") or "")
        if not symbol:
            return None
        leaf = symbol.split(".")[-1].lower()
        return ("symbol", leaf), ("symbol", symbol, claim.get("file_path")), symbol
    if kind == "numeric":
        numer, denom = claim.get("numerator"), claim.get("denominator")
        pct, count, unit = claim.get("percent"), claim.get("count"), claim.get("unit")
        display = str(claim.get("text") or claim.get("value") or "")
        if numer is not None and denom is not None:
            return ("numeric_fraction", unit), ("fraction", int(numer), int(denom)), display
        if pct is not None:
            return ("numeric_percent", unit), ("percent", float(pct)), display
        if count is not None:
            return ("numeric_count", unit), ("count", int(count), unit), display
        return None
    return None


def resolve_disagreements(
    candidates: Any,
    workspace: Any = None,
    *,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Lane 1: find conflicting claims across 2+ candidates and adjudicate them.

    Conflicts are grouped by target (file basename, file+line, symbol leaf,
    metric unit). Each distinct value is probed against the workspace; a
    uniquely VERIFIED value wins by ground truth. Remaining ties go to the
    Decision-1/free-compute tie-breaker when ``use_llm`` and not offline.
    Returns ``{ok, resolutions, conflicts, disagreements, count,
    resolved_count, unresolved_count, ms}`` (aliases for the same list).
    """
    t0 = time.perf_counter()
    cand_list = list(candidates or [])
    texts = [_candidate_text(c) for c in cand_list]
    per_candidate = [_candidate_claims(c) for c in cand_list]

    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for idx, claims in enumerate(per_candidate):
        for claim in claims:
            grouped = _group_and_value(claim)
            if grouped is None:
                continue
            group_key, value_key, display = grouped
            grp = groups.setdefault(
                group_key,
                {"key": list(group_key), "kind": str(group_key[0]), "by_value": {}},
            )
            bucket = grp["by_value"].get(value_key)
            if bucket is None:
                bucket = {"value": display, "value_key": list(value_key), "claims": [], "candidate_indices": set()}
                grp["by_value"][value_key] = bucket
            bucket["claims"].append(claim)
            bucket["candidate_indices"].add(idx)

    resolutions: list[dict[str, Any]] = []
    llm_budget = 4
    for group_key in sorted(groups.keys(), key=lambda k: str(k)):
        grp = groups[group_key]
        buckets = list(grp["by_value"].values())
        if len(buckets) < 2:
            continue
        union_idx: set[int] = set()
        for b in buckets:
            union_idx |= set(b["candidate_indices"])
        if len(union_idx) < 2:
            continue

        probes: list[dict[str, Any]] = []
        for b in buckets:
            probes.append(probe_claim_in_workspace(b["claims"][0], workspace))

        verified_idx = [j for j, p in enumerate(probes) if p["status"] == "VERIFIED"]
        winner_idx: int | None = None
        status = "UNRESOLVED"
        resolution = "UNRESOLVED"
        evidence = ""
        mode: str | None = None

        if len(verified_idx) == 1:
            winner_idx = verified_idx[0]
            status = "RESOLVED"
            resolution = "workspace_ground_truth"
            evidence = f"only value verified against workspace: {probes[winner_idx]['evidence']}"
        elif use_llm and not _is_offline_llm() and llm_budget > 0:
            llm_budget -= 1
            probe_lines = "\n".join(
                f"[V{j}] {buckets[j]['value']} -> probe={probes[j]['status']}: {probes[j]['evidence'][:200]}"
                for j in range(len(buckets))
            )
            context = (
                "Workspace probe results for disputed claim values:\n" + probe_lines
            )
            picked = _llm_pick_winner([str(b["value"]) for b in buckets], context, role="fast")
            if picked is not None:
                mode = str(picked.get("mode") or "")
                if picked.get("winner_index") is not None:
                    winner_idx = int(picked["winner_index"])
                    status = "RESOLVED"
                    resolution = "llm_tiebreak_decision1" if mode == "decision1" else "llm_tiebreak_free_compute"
                    scores = picked.get("scores")
                    evidence = (
                        f"tie-breaker ({mode}) picked value index {winner_idx}"
                        + (f" with noul scores {scores}" if scores else "")
                    )
                else:
                    evidence = f"tie-breaker ({mode}) could not separate values"
            else:
                evidence = "no workspace winner and no LLM tie-breaker available"
        else:
            evidence = (
                "multiple values verified (existence alone cannot separate them)"
                if len(verified_idx) > 1
                else "no value verified against workspace"
            )

        resolutions.append(
            {
                "key": grp["key"],
                "kind": grp["kind"],
                "values": [b["value"] for b in buckets],
                "candidate_indices": [sorted(b["candidate_indices"]) for b in buckets],
                "claims": [b["claims"][0] for b in buckets],
                "probes": probes,
                "status": status,
                "resolution": resolution,
                "winner": buckets[winner_idx]["value"] if winner_idx is not None else None,
                "winner_index": winner_idx,
                "winner_candidates": sorted(buckets[winner_idx]["candidate_indices"]) if winner_idx is not None else [],
                "evidence": evidence,
                "mode": mode,
            }
        )

    resolved_count = sum(1 for r in resolutions if r["status"] == "RESOLVED")
    return {
        "ok": True,
        "resolutions": resolutions,
        "conflicts": resolutions,
        "disagreements": resolutions,
        "count": len(resolutions),
        "resolved_count": resolved_count,
        "unresolved_count": len(resolutions) - resolved_count,
        "candidate_count": len(cand_list),
        "texts": texts,
        "ms": round((time.perf_counter() - t0) * 1000, 2),
    }


# ---------------------------------------------------------------------------
# 4. Lane 2 -- Consensus Challenger
# ---------------------------------------------------------------------------

_STRONG_EVIDENCE_RE = re.compile(
    r"(pytest|unittest)\b|ruff\s+check|python3?\s+-m\s|exit\s*code|rc\s*=\s*0|returncode|"
    r"test\s+output|command\s*:|ran\s+`|output\s*:",
    re.IGNORECASE,
)
_FAKE_EVIDENCE_RE = re.compile(
    r"\b(?:todo|fixme|pending|planned|will\s+run|haven'?t\s+run|not\s+(?:yet\s+)?run|skip(?:ped)?|later|mock(?:ed)?|fake)\b",
    re.IGNORECASE,
)
_ABSOLUTE_RE = re.compile(
    r"(?:\b100\s*%(?!\w)|\b(?:guaranteed|always|never\s+fails?|completely\s+fixed|fully\s+fixed|all\s+tests?\s+pass|perfect)\b)",
    re.IGNORECASE,
)
_EDGE_RE = re.compile(
    r"\b(edge[\s\-]?case|regression|falsif\w*|would\s+fail|failure\s+mode|would\s+be\s+wrong)\b",
    re.IGNORECASE,
)
_CRITIC_NEGATIVE_RE = re.compile(
    r"\b(unverified|unbacked|no\s+evidence|missing\s+evidence|refut\w*|hallucin\w*|unsupported)\b",
    re.IGNORECASE,
)


def _split_sentences_with_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    start = 0
    for i in range(len(text)):
        if _is_sentence_terminator(text, i):
            seg = text[start:i].strip()
            if seg:
                spans.append((start, i, seg))
            start = i + 1
    if start < len(text):
        seg = text[start:].strip()
        if seg:
            spans.append((start, len(text), seg))
    return spans


def _sentence_has_real_evidence(sentence: str) -> bool:
    return bool(_STRONG_EVIDENCE_RE.search(sentence) and not _FAKE_EVIDENCE_RE.search(sentence))


def _claim_has_local_evidence(
    text_str: str,
    sentences: list[tuple[int, int, str]],
    ev_flags: list[bool],
    claim_sentence: str,
) -> bool:
    if not any(ev_flags):
        return False
    target = claim_sentence.strip().lower()
    if target:
        for idx, (_s, _e, seg) in enumerate(sentences):
            if target in seg.lower() or seg.lower() in target:
                for adj in (idx - 1, idx, idx + 1):
                    if 0 <= adj < len(sentences) and ev_flags[adj]:
                        lo = min(sentences[idx][0], sentences[adj][0])
                        hi = max(sentences[idx][1], sentences[adj][1])
                        if "\n\n" not in text_str[lo:hi] and (hi - lo) <= 450:
                            return True
                return False
    return len(text_str) <= 450 and any(ev_flags)


def challenge_consensus(
    text: Any,
    claims: Any = None,
    workspace: Any = None,
    *,
    use_llm: bool = True,
    _run_probes: bool = True,
) -> dict[str, Any]:
    """Lane 2: attack agreed/confident claims that lack grounding.

    Deterministic challenges (always): numeric claims without quoted
    test/command evidence, action/fix claims without evidence, absolute
    overconfidence language, missing edge-case probes, and any file/line/
    symbol claim REFUTED by a workspace probe.

    LLM layer (``use_llm`` and not ``OMEGA_HOME``): one noul-first
    Decision-1 pass scores grounding of numeric/action claims (score < 0.5
    adds a challenge; Decision-1 can only add challenges, never remove
    deterministic ones), with a ``run_free(role='critic')`` fallback whose
    explicitly negative verdicts also become challenges.

    Returns ``{ok, challenges, count, high_severity, decision_scores,
    llm_probe_text, mode, ms}``.
    """
    t0 = time.perf_counter()
    text_str = "" if text is None else str(text)
    claim_list = extract_claims(text_str) if claims is None else [_normalize_claim(c) for c in claims or []]

    sentences = _split_sentences_with_spans(text_str)
    ev_flags = [_sentence_has_real_evidence(seg) for _, _, seg in sentences]
    has_evidence = any(ev_flags)
    challenges: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def _add(
        challenge_type: str,
        severity: str,
        claim: dict[str, Any] | None,
        reason: str,
        evidence: str = "",
        probe_status: str | None = None,
        falsification_probe: str = "",
    ) -> None:
        claim_id = ""
        if claim is not None:
            claim_id = str(claim.get("text") or claim.get("value") or claim.get("symbol") or "")
        key = (challenge_type, claim_id or reason[:80])
        if key in seen:
            return
        seen.add(key)
        challenges.append(
            {
                "claim": claim,
                "challenge_type": challenge_type,
                "type": challenge_type,
                "severity": severity,
                "reason": reason,
                "evidence": evidence,
                "probe_status": probe_status,
                "falsification_probe": falsification_probe,
            }
        )

    for claim in claim_list:
        kind = _claim_kind(claim)
        probe: dict[str, Any] | None = None
        if _run_probes and kind in ("file_path", "line_ref", "symbol", "action"):
            probe = probe_claim_in_workspace(claim, workspace)

        if kind == "numeric":
            if not _claim_has_local_evidence(text_str, sentences, ev_flags, str(claim.get("sentence") or "")):
                raw = str(claim.get("text") or claim.get("value") or "")
                absolute = bool(_ABSOLUTE_RE.search(raw)) or raw in ("100%", "100/100", "0 errors")
                _add(
                    "unbacked_numeric",
                    "high" if absolute else "medium",
                    claim,
                    f"numeric claim '{raw}' has no quoted test/command evidence (no pytest/unittest/ruff/exit-code output in text)",
                    evidence="numeric claims are UNVERIFIED by read-only workspace probes",
                    probe_status="UNVERIFIED",
                    falsification_probe=f"Re-run the covering tests (e.g. python3 -m unittest discover -s tests -v) and capture exact output matching '{raw}'",
                )
        elif kind in ("file_path", "line_ref", "symbol"):
            if probe is not None and probe["status"] == "REFUTED":
                label = {"file_path": "refuted_file", "line_ref": "refuted_line_ref", "symbol": "refuted_symbol"}[kind]
                _add(
                    label,
                    "high",
                    claim,
                    f"claim refuted by workspace ground truth: {probe['evidence']}",
                    evidence=str(probe["evidence"]),
                    probe_status="REFUTED",
                    falsification_probe=f"Create/fix the referenced target or correct the claim; re-probe {claim.get('file_path') or claim.get('text')}",
                )
            elif probe is not None and probe["status"] == "UNVERIFIED" and kind == "symbol":
                _add(
                    "unverified_symbol",
                    "low",
                    claim,
                    f"symbol claim could not be anchored to a definition: {probe['evidence']}",
                    evidence=str(probe["evidence"]),
                    probe_status="UNVERIFIED",
                    falsification_probe=f"Name the defining file for `{claim.get('symbol')}` so an AST probe can verify it",
                )
        elif kind == "action":
            if probe is not None and probe["status"] == "REFUTED":
                _add(
                    "refuted_action",
                    "high",
                    claim,
                    f"claimed action is refuted by workspace ground truth: {probe['evidence']}",
                    evidence=str(probe["evidence"]),
                    probe_status="REFUTED",
                    falsification_probe=f"Apply the claimed fix to {claim.get('file_path') or 'the referenced file'} and re-probe",
                )
            elif not _claim_has_local_evidence(text_str, sentences, ev_flags, str(claim.get("sentence") or "")):
                _add(
                    "unverified_action",
                    "medium",
                    claim,
                    f"action claim '{claim.get('verb')}' lacks quoted test/command evidence proving the fix (file existence alone is not proof)",
                    evidence=str(probe["evidence"]) if probe else "",
                    probe_status=str(probe["status"]) if probe else None,
                    falsification_probe="Quote the exact verification command and exit code (e.g. ran `python3 -m unittest ...`, exit code 0)",
                )

    # Absolute overconfidence sentences (file_path/symbol/action claims never mask absolutes).
    for m in _ABSOLUTE_RE.finditer(text_str):
        sentence = _sentence_at(text_str, m.start())
        _add(
            "absolute_overconfidence",
            "high" if "100" in m.group(0) else "medium",
            {"kind": "absolute", "type": "absolute", "text": sentence, "value": m.group(0), "sentence": sentence},
            f"absolute/confident language '{m.group(0)}' without proportional evidence",
            evidence=sentence,
            falsification_probe="Replace absolutes with measured bounds and quote the covering test output",
        )

    # Missing failure-mode / edge-case consideration when fixes are claimed.
    if any(_claim_kind(c) == "action" for c in claim_list) and not _EDGE_RE.search(text_str):
        _add(
            "missing_edge_case_probe",
            "medium",
            next(c for c in claim_list if _claim_kind(c) == "action"),
            "fix claimed with no edge-case, regression, or falsifier consideration (majority blind spot)",
            evidence="no edge-case/regression/falsification language in text",
            falsification_probe="Name one edge case that would break the fix and run a regression test for it",
        )

    # ---- LLM layer: Decision-1 grounding scores + critic free_compute ----
    decision_scores: dict[str, float] = {}
    llm_probe_text = ""
    mode_parts = ["deterministic"]
    if use_llm and not _is_offline_llm():
        targets = [c for c in claim_list if _claim_kind(c) in ("numeric", "action")][:6]
        if not targets:
            targets = claim_list[:6]
        if targets:
            context = (
                "TEXT UNDER CHALLENGE:\n" + text_str[:2000]
                + "\n\nCLAIMS:\n"
                + "\n".join(
                    f"[C{i}] ({_claim_kind(c)}) {c.get('text') or c.get('value')}" for i, c in enumerate(targets)
                )
            )
            instructions = [
                f"Is claim [C{i}] ({targets[i].get('text') or targets[i].get('value')}) adequately grounded in "
                f"concrete evidence (workspace probe, quoted test/command output) rather than a bare assertion?"
                for i in range(len(targets))
            ]
            decide_patched = _decide_is_patched()
            rf_patched = _run_free_is_patched()
            scores: list[float] | None = None
            if decide_patched or not rf_patched:
                scores = _decide_scores_for(context, instructions)
            if scores is not None:
                mode_parts.append("decision1")
                for c, score in zip(targets, scores):
                    decision_scores[str(c.get("text") or c.get("value") or "")] = score
                    if score < 0.5:
                        _add(
                            "decision1_low_grounding",
                            "medium",
                            c,
                            f"Decision-1 (noul-first) grounding score {score:.2f} < 0.50 for this claim",
                            evidence=f"noul={score:.4f} (confidence-style fields ignored when noul present)",
                            probe_status=None,
                            falsification_probe="Attach the covering test/command output for this claim",
                        )
            if (rf_patched or not decide_patched) and (scores is None or (decide_patched and rf_patched)):
                prompt = (
                    "You are a hostile adversarial critic (VeriHarness Lane 2). "
                    "For each claim below, state whether it is unverified/unbacked and "
                    "give one concrete falsification probe (exact command or file check). "
                    "Be specific; no praise.\n\n" + context
                )
                llm_text = _call_run_free(prompt, role="critic")
                if llm_text:
                    mode_parts.append("free_compute_critic")
                    llm_probe_text = llm_text[:800]
                    if _CRITIC_NEGATIVE_RE.search(llm_text):
                        _add(
                            "llm_critic_probe",
                            "medium",
                            targets[0],
                            f"adversarial critic flagged ungrounded claims: {llm_text[:300]}",
                            evidence=llm_text[:400],
                            falsification_probe=llm_text[:400],
                        )

    return {
        "ok": True,
        "challenges": challenges,
        "count": len(challenges),
        "high_severity": sum(1 for c in challenges if c["severity"] == "high"),
        "claim_count": len(claim_list),
        "has_evidence": has_evidence,
        "decision_scores": decision_scores,
        "llm_probe_text": llm_probe_text,
        "mode": "+".join(mode_parts),
        "ms": round((time.perf_counter() - t0) * 1000, 2),
    }


# ---------------------------------------------------------------------------
# 4b. Symbolic Math Claim Verification (sympy-powered, zero eval())
# ---------------------------------------------------------------------------

_MATH_ATOM = (
    r"(?:-?[0-9][0-9,]*(?:\.[0-9]+)?|"
    r"\(\s*-?[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*[+\-*/×]\s*-?[0-9][0-9,]*(?:\.[0-9]+)?)+\s*\))"
)
_MATH_EQ_RX = re.compile(
    r"(?<![A-Za-z0-9_./^%)*+\-])"
    rf"({_MATH_ATOM}(?:\s*(?:[+\-*/×]|\s+[xX]\s+)\s*{_MATH_ATOM})+)"
    r"\s*(?:=|≈)\s*"
    r"(-?[0-9][0-9,]*(?:\.[0-9]+)?)(%?)"
    r"(?![A-Za-z0-9_/^eE*+\-]|\.\d)",
)
_ISO_DATE_EXPR_RX = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RHS_CONT_RX = re.compile(r"^\s*[+\-*/×^]\s*[0-9(]")


def _is_top_level_division(cleaned: str) -> bool:
    """Return True iff the parsed arithmetic AST root is a division (ratio -> percent)."""
    try:
        node = ast.parse(cleaned, mode="eval").body
        return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
    except (SyntaxError, ValueError):
        return False


def _eval_numeric_expr_safe(expr_str: str) -> float | None:
    """Safely evaluate a pure arithmetic expression using sympy (or AST fallback), never eval()."""
    cleaned = re.sub(r"\s+[xX]\s+", " * ", expr_str.replace(",", "").replace("×", "*")).strip()
    if not cleaned or not re.fullmatch(r"[0-9.+\-*/()\s]+", cleaned):
        return None
    try:
        from sympy import Float, Integer, Rational  # type: ignore
        from sympy.parsing.sympy_parser import parse_expr  # type: ignore

        val = parse_expr(
            cleaned,
            local_dict={},
            global_dict={"__builtins__": {}, "Integer": Integer, "Float": Float, "Rational": Rational},
            evaluate=True,
        )
        if getattr(val, "is_finite", True) is False or getattr(val, "is_real", True) is False:
            return None
        fval = float(val.evalf())
        return fval if math.isfinite(fval) else None
    except ZeroDivisionError:
        return None
    except Exception as _exc:
        _omega_swallow("veriharness_sympy", _exc, hot=True)
    # Pure AST arithmetic fallback (never eval!)
    try:
        node = ast.parse(cleaned, mode="eval").body

        def _walk(n: ast.AST) -> float:
            if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
                return float(n.value)
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.UAdd, ast.USub)):
                v = _walk(n.operand)
                return v if isinstance(n.op, ast.UAdd) else -v
            if isinstance(n, ast.BinOp):
                a, b = _walk(n.left), _walk(n.right)
                if isinstance(n.op, ast.Add):
                    return a + b
                if isinstance(n.op, ast.Sub):
                    return a - b
                if isinstance(n.op, ast.Mult):
                    return a * b
                if isinstance(n.op, ast.Div):
                    if b == 0:
                        raise ZeroDivisionError("div_by_zero")
                    return a / b
            raise ValueError("unsupported_ast")

        fval = _walk(node)
        return fval if math.isfinite(fval) else None
    except ZeroDivisionError:
        return None
    except Exception as _exc:
        _omega_swallow("veriharness_math_ast", _exc, hot=True)
        return None


def verify_math_claims(text: Any, *, rel_tol: float = 0.025) -> dict[str, Any]:
    """Deterministically verify explicit arithmetic/percentage equations in text via sympy.

    Catches LLM math hallucinations (e.g. '52 / 64 = 90%', '2000 * 3.5 = 8000') in <30ms.
    """
    t0 = time.perf_counter()
    s = "" if text is None else str(text)
    verified: list[dict[str, Any]] = []
    refuted: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in _MATH_EQ_RX.finditer(s):
        raw_expr = m.group(1).strip()
        raw_rhs = m.group(2).strip()
        is_pct = bool(m.group(3))
        if _ISO_DATE_EXPR_RX.match(raw_expr):
            continue
        # Skip chained/compound RHS like '10 + 5 = 15 + 3' or partial slices preceded by operators
        if _RHS_CONT_RX.match(s[m.end() : m.end() + 20]):
            continue
        prev_slice = s[max(0, m.start() - 12) : m.start()].rstrip()
        if prev_slice and prev_slice[-1] in "^*/+()":
            continue
        sig = f"{raw_expr}={raw_rhs}{'%' if is_pct else ''}"
        if sig in seen:
            continue
        seen.add(sig)
        # Skip ratios inside version strings / dates / URLs
        if _inside_url(s, m.start()):
            continue
        cleaned_expr = re.sub(r"\s+[xX]\s+", " * ", raw_expr.replace(",", "").replace("×", "*")).strip()
        lhs = _eval_numeric_expr_safe(raw_expr)
        if lhs is None:
            continue
        try:
            rhs = float(raw_rhs.replace(",", ""))
        except ValueError:
            continue
        # Pure top-level division ratio (e.g. '52 / 64 = 81.25%') scales by 100 for '%';
        # already-scaled ('52 / 64 * 100 = 81.25%') or additive ('100 - 15 = 85%') stays direct.
        expected = (lhs * 100.0) if (is_pct and _is_top_level_division(cleaned_expr)) else lhs
        scale = max(1.0, abs(expected), abs(rhs))
        diff = abs(expected - rhs)
        ok = diff <= max(0.05, rel_tol * scale)
        entry = {
            "kind": "math_equation",
            "expr": raw_expr,
            "claimed": rhs,
            "is_percent": is_pct,
            "expected": round(expected, 4),
            "status": "VERIFIED" if ok else "REFUTED",
            "evidence": f"{raw_expr} = {round(expected, 4)}{'%' if is_pct else ''} (claimed {rhs}{'%' if is_pct else ''})",
        }
        if ok:
            verified.append(entry)
        else:
            refuted.append(entry)
    return {
        "ok": len(refuted) == 0,
        "checked": len(verified) + len(refuted),
        "verified": verified,
        "refuted": refuted,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


# ---------------------------------------------------------------------------
# 5. Orchestration
# ---------------------------------------------------------------------------


def verify_output(
    text: Any,
    *,
    workspace: Any = None,
    candidates: Any = None,
    run_probes: bool = True,
    use_llm: bool = True,
    model: str = "",
    source: str = "",
    paths: Any = None,
    synthetic: bool = False,
    record_verified: bool = True,
) -> dict[str, Any]:
    """Full VeriHarness pipeline: extract -> probe -> math -> Lane1 -> Lane2.

    Returns ``{ok, verdict, grounding_score, verified_claims, refuted_claims,
    unverified_claims, disagreement_resolutions, consensus_challenges,
    math_verification, elapsed_ms}`` (plus ``claims``/``probes``/``ms``). Verdict semantics:
    ``REFUTED`` if any probe or math equation refutes a claim; else ``CHALLENGED`` if Lane 2
    raised challenges, any claim stayed UNVERIFIED, or a disagreement stayed
    unresolved; else ``VERIFIED``. ``ok`` is True only for ``VERIFIED``.
    """
    t0 = time.perf_counter()
    text_str = "" if text is None else str(text)
    claims = extract_claims(text_str)

    probes: list[dict[str, Any]] = []
    for claim in claims:
        if run_probes:
            probes.append(probe_claim_in_workspace(claim, workspace))
        else:
            probes.append(
                {
                    "claim": claim,
                    "status": "UNVERIFIED",
                    "evidence": "probes disabled (run_probes=False)",
                    "kind": _claim_kind(claim),
                    "value": claim.get("value", claim.get("text")),
                    "file_path": claim.get("file_path"),
                    "symbol": claim.get("symbol"),
                    "line": claim.get("line"),
                }
            )

    def _merged(probe: dict[str, Any]) -> dict[str, Any]:
        entry = dict(probe["claim"])
        entry["claim"] = probe["claim"]
        entry["status"] = probe["status"]
        entry["evidence"] = probe["evidence"]
        return entry

    verified_claims = [_merged(p) for p in probes if p["status"] == "VERIFIED"]
    refuted_claims = [_merged(p) for p in probes if p["status"] == "REFUTED"]
    unverified_claims = [_merged(p) for p in probes if p["status"] == "UNVERIFIED"]

    math_verification = verify_math_claims(text_str) if run_probes else {"ok": True, "checked": 0, "verified": [], "refuted": [], "ms": 0.0}
    for mr in math_verification.get("refuted") or []:
        refuted_claims.append(mr)

    disagreement_resolutions: list[dict[str, Any]] = []
    if candidates:
        disagreement_resolutions = resolve_disagreements(
            candidates, workspace, use_llm=use_llm
        )["resolutions"]

    challenge_result = challenge_consensus(
        text_str, claims, workspace, use_llm=use_llm, _run_probes=run_probes
    )
    consensus_challenges = challenge_result["challenges"]

    total_checked = len(claims) + len(math_verification.get("refuted") or [])
    grounding_score = round(len(verified_claims) / total_checked, 4) if total_checked else 1.0

    unresolved_disagreements = [r for r in disagreement_resolutions if r.get("status") != "RESOLVED"]
    if refuted_claims:
        verdict = "REFUTED"
    elif consensus_challenges or unverified_claims or unresolved_disagreements:
        verdict = "CHALLENGED"
    else:
        verdict = "VERIFIED"

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    result = {
        "ok": verdict == "VERIFIED",
        "verdict": verdict,
        "grounding_score": grounding_score,
        "verified_claims": verified_claims,
        "refuted_claims": refuted_claims,
        "unverified_claims": unverified_claims,
        "disagreement_resolutions": disagreement_resolutions,
        "consensus_challenges": consensus_challenges,
        "high_severity": challenge_result.get("high_severity", 0),
        "has_evidence": challenge_result.get("has_evidence", False),
        "math_verification": math_verification,
        "claims": claims,
        "probes": probes,
        "elapsed_ms": elapsed_ms,
        "ms": elapsed_ms,
    }
    if (refuted_claims or (verdict == "VERIFIED" and record_verified)) and (model or source):
        try:
            from .organism import record_truth_outcome

            outcome = "failure" if refuted_claims else "win"
            result["organism_truth_records"] = record_truth_outcome(
                model=model, source=source, outcome=outcome,
                metric=len(refuted_claims) if refuted_claims else 1,
                paths=paths, synthetic=synthetic,
            )
        except Exception as exc:
            result["organism_truth_error"] = f"{type(exc).__name__}: {exc}"[:240]
    return result
