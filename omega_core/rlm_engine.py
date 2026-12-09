"""MIT CSAIL Recursive Language Model (RLM, arXiv:2512.24601) engine for OMEGA.

The RLM pattern: never dump a huge source into the main context. Instead

1. load arbitrarily large text / files / directories as labelled segments,
2. split them into line-aware chunks (``smart_chunk``),
3. prefilter to the few high-signal chunks (local BM25 always runs first;
   when a Gemini key is present outside an isolated ``OMEGA_HOME`` sandbox,
   one batched zero-output-token Decision-1 pass re-ranks them),
4. dispatch one parallel sub-LLM extraction per kept chunk via
   ``omega_core.free_compute.dispatch_parallel`` (real signature: role and
   timeout travel *per task dict*, never as ``dispatch_parallel`` kwargs),
5. recurse: a chunk whose extraction flags ``NEED_DRILLDOWN`` is split into
   finer sub-chunks and re-extracted at depth 2 (and beyond, up to
   ``max_depth``),
6. reduce the per-chunk extracts into one crisp structured result dict.

Offline contract (``OMEGA_HOME`` set, ``use_llm=False``, or any LLM failure):
deterministic line-numbered extracts are produced from the kept chunks, so
``rlm_analyze`` never raises and never touches the network in test mode.

Decision-1 polarity (mirrors ``omega_core.non_consensus_v2``): for
``type="noul"`` questions the YES-probability is ``ans["noul"]``. The
certainty-style value that sits next to it in a Decision-1 answer is
certainty in *either* answer (``max(p, 1-p)``: an obvious NO at p=0.02
carries ~0.98 certainty), so the re-ranking path in this module reads only
YES-probability keys -- ``noul`` first -- and never that certainty value.
"""
from __future__ import annotations

import inspect
import math
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .errors import swallow as _omega_swallow

try:
    from .decisions import decide as _decide_impl
except Exception as _exc:  # pragma: no cover - decisions is a stdlib-only leaf
    _omega_swallow("rlm_decide_import", _exc, hot=True)
    _decide_impl = None  # type: ignore[assignment]

try:
    from .free_compute import dispatch_parallel as _dispatch_impl
except Exception as _exc:  # pragma: no cover - free_compute is a leaf module
    _omega_swallow("rlm_dispatch_import", _exc, hot=True)
    _dispatch_impl = None  # type: ignore[assignment]

# Patchable aliases: tests may patch ``omega_core.rlm_engine.decide`` /
# ``omega_core.rlm_engine.dispatch_parallel``, or the same names on
# ``omega_core.decisions`` / ``omega_core.free_compute``. The resolvers below
# honour both spellings (same pattern as non_consensus_v2 / free_compute).
decide = _decide_impl
_ORIG_DECIDE = _decide_impl
dispatch_parallel = _dispatch_impl
_ORIG_DISPATCH_PARALLEL = _dispatch_impl

# Patchable lazy PDF hooks. Production resolution order in ``_extract_pdf_text``:
# ``fetch_pdf`` (spec spelling) -> ``extract_pdf`` (real omni_fetch spelling),
# first as module globals here, then as attributes of ``omega_core.omni_fetch``.
fetch_pdf = None
extract_pdf = None

__all__ = [
    "load_source",
    "prefilter_chunks",
    "rlm_analyze",
    "rlm_grep_map",
    "smart_chunk",
]

_TEXT_SUFFIXES = frozenset(
    {
        ".csv", ".css", ".go", ".h", ".html", ".ini", ".java", ".js", ".json",
        ".jsx", ".log", ".md", ".py", ".rb", ".rs", ".rst", ".sh", ".sql",
        ".text", ".toml", ".ts", ".tsx", ".txt", ".xml", ".yaml", ".yml",
        ".c", ".cpp", ".hpp",
    }
)
_SKIP_DIRS = frozenset({".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv", ".tox"})
_TOKEN_RX = re.compile(r"[^\W_][\w]*", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "by", "can", "could",
        "did", "do", "does", "for", "from", "how", "in", "into", "is", "it",
        "its", "of", "on", "or", "should", "that", "the", "then", "there",
        "this", "to", "was", "were", "what", "when", "where", "which", "who",
        "why", "will", "with", "would",
    }
)
_DECISION_THRESHOLD = 0.15
_DEFAULT_MAX_BYTES = 2_000_000


# ---------------------------------------------------------------------------
# Decision-1 plumbing (exact noul-first polarity from non_consensus_v2)
# ---------------------------------------------------------------------------
def _decision_confidence(ans: Any) -> float:
    """YES-probability in [0, 1] for one Decision-1 ``noul`` answer entry.

    ``noul`` is read FIRST and wins whenever present. Only other
    YES-probability spellings (``probabilities.yes`` / ``score`` /
    ``probability`` / ``prob``) are consulted as fallbacks; the
    certainty-in-either-answer value is deliberately never read, because
    for an obvious NO (noul=0.02) it is ~0.98 and reading it inverts the
    verdict. Missing/unparseable values are 0.0 (no signal). Signature
    matches ``omega_core.non_consensus_v2._decision_confidence``.
    """
    if isinstance(ans, (int, float)) and not isinstance(ans, bool):
        return max(0.0, min(1.0, float(ans)))
    if not isinstance(ans, dict):
        return 0.0
    value: Any = None
    if ans.get("noul") is not None:
        value = ans["noul"]
    elif isinstance(ans.get("probabilities"), dict) and ans["probabilities"].get("yes") is not None:
        value = ans["probabilities"]["yes"]
    elif ans.get("score") is not None:
        value = ans["score"]
    elif ans.get("probability") is not None:
        value = ans["probability"]
    elif ans.get("prob") is not None:
        value = ans["prob"]
    else:
        value = 0.0
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


# Backwards-compatible alias (free_compute spells the same idea ``_decision_value``).
_decision_value = _decision_confidence


def _noul_probability(ans: Any) -> float:
    """Strict YES-probability for re-ranking: ``noul`` (or numeric) only.

    Used by ``prefilter_chunks`` so no certainty-style fallback can ever
    promote a chunk the Decision-1 model judged irrelevant (noul ~ 0).
    """
    if isinstance(ans, (int, float)) and not isinstance(ans, bool):
        return max(0.0, min(1.0, float(ans)))
    if isinstance(ans, dict) and ans.get("noul") is not None:
        try:
            return max(0.0, min(1.0, float(ans["noul"])))
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _resolve_decide():
    """Return the live ``decide()`` honouring patches on either module."""
    patched = globals().get("decide")
    if patched is not None and patched is not _ORIG_DECIDE and callable(patched):
        return patched
    try:
        from . import decisions as _decisions_mod

        impl = getattr(_decisions_mod, "decide", None)
        if callable(impl):
            return impl
    except Exception as _exc:
        _omega_swallow("rlm_decide_resolve", _exc, hot=True)
    return patched if callable(patched) else None


def _callable_params(fn: Any) -> tuple[dict[str, Any], bool]:
    """(parameters, has_var_kw) for ``fn`` -- unwrapping mock ``side_effect``.

    ``inspect.signature`` on a MagicMock reports ``(*args, **kwargs)``, which
    would pass kwargs a ``side_effect`` function cannot accept and force a
    failing first call. When a callable ``side_effect`` is present, its
    signature is the one that actually governs the call.
    """
    target = fn
    side_effect = getattr(fn, "side_effect", None)
    if callable(side_effect):
        target = side_effect
    try:
        params: dict[str, Any] = dict(inspect.signature(target).parameters)
    except (TypeError, ValueError):
        return {}, True  # uninspectable callables are treated as accepting all
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    return params, has_var_kw


def _supported_kwargs(fn: Any, wanted: dict[str, Any]) -> dict[str, Any]:
    """Filter ``wanted`` to kwargs ``fn`` accepts (all of them on ``**kw``/mocks)."""
    params, has_var_kw = _callable_params(fn)
    if has_var_kw:
        return dict(wanted)
    return {k: v for k, v in wanted.items() if k in params}


def _call_decision_1(
    input_text: str,
    questions: dict[str, dict[str, Any]],
    *,
    timeout: int = 10,
    cache_ttl: int = 1800,
    model: str = "gemini-decision-1",
) -> dict[str, Any]:
    """One batched zero-output-token Decision-1 pass via ``decisions.decide``.

    Honours patches applied to ``omega_core.rlm_engine.decide`` or
    ``omega_core.decisions.decide`` and adapts to each callable's exact
    signature (real ``decide`` accepts ``model``/``cache_ttl``/``timeout``;
    simple test doubles often accept only ``(input_text, questions)``).
    Never raises: failures return ``{"ok": False, ...}`` so callers fall
    back to local BM25.
    """
    fn = _resolve_decide()
    if fn is None:
        return {"ok": False, "error": "decisions_unavailable"}
    kwargs = _supported_kwargs(fn, {"model": model, "cache_ttl": cache_ttl, "timeout": timeout})
    try:
        res = fn(input_text, questions, **kwargs)
    except TypeError as _exc:
        _omega_swallow("rlm_decision_typeerror", _exc, hot=True)
        try:
            res = fn(input_text, questions)
        except Exception as _exc2:
            _omega_swallow("rlm_decision_call", _exc2, hot=True)
            return {"ok": False, "error": f"{type(_exc2).__name__}: {_exc2}"}
    except Exception as _exc:
        _omega_swallow("rlm_decision_call", _exc, hot=True)
        return {"ok": False, "error": f"{type(_exc).__name__}: {_exc}"}
    if isinstance(res, dict):
        return res
    return {"ok": False, "error": "decide_returned_non_dict"}


# Alias matching the spelling used across the rest of omega_core.
_run_decide = _call_decision_1


def _invoke_decision_1(input_text: str, questions: dict[str, dict[str, Any]], *, timeout: int = 10) -> Any:
    """Call the module-global ``_call_decision_1`` adapting to its exact signature.

    Goes through ``globals()`` so a test double patched onto
    ``omega_core.rlm_engine._call_decision_1`` is honoured even when it
    accepts only ``(input_text, questions)``.
    """
    fn = globals().get("_call_decision_1")
    if fn is None:
        return {"ok": False, "error": "decision_1_unavailable"}
    kwargs = _supported_kwargs(fn, {"timeout": timeout})
    try:
        return fn(input_text, questions, **kwargs)
    except TypeError as _exc:
        _omega_swallow("rlm_prefilter_decision_typeerror", _exc, hot=True)
        return fn(input_text, questions)


def _resolve_dispatch_parallel():
    """Return the live ``dispatch_parallel`` honouring patches on either module."""
    patched = globals().get("dispatch_parallel")
    if patched is not None and patched is not _ORIG_DISPATCH_PARALLEL and callable(patched):
        return patched
    try:
        from . import free_compute as _fc_mod

        impl = getattr(_fc_mod, "dispatch_parallel", None)
        if callable(impl):
            return impl
    except Exception as _exc:
        _omega_swallow("rlm_dispatch_resolve", _exc, hot=True)
    return patched if callable(patched) else None


def _has_gemini_key() -> bool:
    return bool((os.environ.get("GEMINI_API_KEY") or "").strip())


def _offline_mode() -> bool:
    """True in isolated test/sandbox homes: never hit the real network."""
    return bool(os.environ.get("OMEGA_HOME"))


# ---------------------------------------------------------------------------
# 1. Source loading
# ---------------------------------------------------------------------------
def _pdf_text_from_result(res: Any) -> str:
    if res is None:
        return ""
    if isinstance(res, str):
        return res
    if isinstance(res, dict):
        for key in ("text", "content", "extract"):
            val = res.get(key)
            if isinstance(val, str) and val:
                return val
        return ""
    if isinstance(res, (list, tuple)):
        for item in res:
            if isinstance(item, str) and item:
                return item
        return ""
    return str(res)


def _resolve_pdf_fn() -> Any:
    """Lazy PDF extractor: ``fetch_pdf`` spelling first, then ``extract_pdf``."""
    for name in ("fetch_pdf", "extract_pdf"):
        patched = globals().get(name)
        if callable(patched):
            return patched
    try:
        from . import omni_fetch as _omni

        for name in ("fetch_pdf", "extract_pdf"):
            fn = getattr(_omni, name, None)
            if callable(fn):
                return fn
    except Exception as _exc:
        _omega_swallow("rlm_pdf_import", _exc, hot=True)
    return None


def _extract_pdf_text(path: Path) -> str:
    fn = _resolve_pdf_fn()
    if fn is None:
        _omega_swallow("rlm_pdf_unavailable", RuntimeError(f"no pdf extractor for {path}"), hot=True)
        return ""
    try:
        res = fn(str(path))
    except Exception as _exc:
        _omega_swallow("rlm_pdf_extract", _exc, hot=True)
        return ""
    return _pdf_text_from_result(res)


def _read_text_file(path: Path, budget: int) -> str:
    """Read at most ``budget`` chars of text ('' when budget exhausted)."""
    if budget <= 0:
        return ""
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read(budget)
    except OSError as _exc:
        _omega_swallow("rlm_read_file", _exc, hot=True)
        return ""


def _load_file(p: Path, budget: int, *, label: str | None = None) -> list[tuple[str, str]]:
    name = label or p.name
    if p.suffix.lower() == ".pdf":
        text = _extract_pdf_text(p)[:budget] if budget > 0 else ""
        return [(name, text)] if text else []
    return [(name, _read_text_file(p, budget))]


def _looks_like_missing_path(s: str) -> bool:
    """True when a non-existent string reads as a path, not raw text."""
    if not s or "\n" in s or len(s) > 240:
        return False
    if " " in s and not s.strip().startswith(("/", "~", ".")):
        return False
    suffix = Path(s).suffix.lower()
    if suffix in _TEXT_SUFFIXES or suffix == ".pdf":
        return " " not in s and "\t" not in s
    return ("/" in s or "\\" in s) and " " not in s and len(s.split()) == 1 and "." in Path(s).name


def load_source(
    source: Any,
    *,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    max_files: int = 512,
) -> list[tuple[str, str]]:
    """Load ``source`` as ``[(label, text), ...]`` segments, <= ``max_bytes`` total.

    - raw string / bytes: one ``("doc", text)`` segment
    - text file (.txt/.md/.log/.py/.json/.csv/...): read as UTF-8 (ignore errors)
    - ``.pdf`` file: lazy ``omega_core.omni_fetch`` extraction
      (``fetch_pdf`` if present, else the real ``extract_pdf``)
    - directory: sorted recursive walk collecting text files (plus PDFs),
      skipping VCS/venv/cache dirs and symlinks, stopping at the byte budget
    - list/tuple: concatenated recursion (items may be paths, raw strings,
      or ``(label, text)`` segment pairs -- the form ``rlm_grep_map`` uses)
    """
    try:
        budget = int(max_bytes)
    except (TypeError, ValueError):
        budget = _DEFAULT_MAX_BYTES
    budget = max(0, budget)
    if source is None:
        return []
    if isinstance(source, bytes):
        text = source.decode("utf-8", errors="ignore")
        return [("doc", text[:budget])] if budget else []
    if isinstance(source, (list, tuple)):
        out: list[tuple[str, str]] = []
        remaining = budget
        for item in source:
            if remaining <= 0:
                break
            if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str):
                text = str(item[1])[:remaining]
                out.append((str(item[0]), text))
                remaining -= len(text)
                continue
            if isinstance(item, dict) and "text" in item:
                text = str(item.get("text") or "")[:remaining]
                out.append((str(item.get("label") or "doc"), text))
                remaining -= len(text)
                continue
            for label, text in load_source(item, max_bytes=remaining, max_files=max_files):
                out.append((label, text))
                remaining -= len(text)
                if remaining <= 0:
                    break
        return out

    text_source: str | None = None
    if isinstance(source, Path):
        text_source = str(source)
    elif isinstance(source, str):
        text_source = source
    if text_source is None:
        text_source = str(source)

    if isinstance(source, str) and not text_source.strip():
        return [("doc", "")]  # Path("") would otherwise resolve to "." (cwd)

    expanded = os.path.expanduser(text_source.strip()) if isinstance(source, (str, Path)) else text_source
    try:
        p = Path(expanded)
        exists = p.exists()
    except (OSError, ValueError) as _exc:
        _omega_swallow("rlm_load_path_check", _exc, hot=True)
        exists = False
        p = Path(text_source)

    if exists and p.is_dir():
        out_dir: list[tuple[str, str]] = []
        remaining_dir = budget
        file_count = 0
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(
                d for d in dirs
                if d not in _SKIP_DIRS and not d.startswith(".")
                and not os.path.islink(os.path.join(root, d))
            )
            for fname in sorted(files):
                if remaining_dir <= 0 or file_count >= max(0, int(max_files)):
                    return out_dir
                fpath = Path(root) / fname
                suffix = fpath.suffix.lower()
                if suffix != ".pdf" and suffix not in _TEXT_SUFFIXES:
                    continue
                if fpath.is_symlink():
                    continue
                try:
                    rel = fpath.relative_to(p).as_posix()
                except ValueError:
                    rel = fname
                segs = _load_file(fpath, remaining_dir, label=rel)
                file_count += 1
                for label, txt in segs:
                    out_dir.append((label, txt))
                    remaining_dir -= len(txt)
        return out_dir

    if exists and p.is_file():
        return _load_file(p, budget)

    if _looks_like_missing_path(text_source):
        return []
    # Raw text (the common case when the string is not a real path).
    return [("doc", text_source[:budget])] if budget else []


# ---------------------------------------------------------------------------
# 2. Line-aware chunking
# ---------------------------------------------------------------------------
def smart_chunk(
    text: str,
    chunk_chars: int = 8000,
    overlap: int = 400,
    label: str = "doc",
    *,
    start_id: int = 0,
    first_line: int = 1,
) -> list[dict[str, Any]]:
    """Split ``text`` into line-aware chunks with 1-based line ranges.

    Returns dicts ``{id, label, start_line, end_line, text, chars}``. Lines
    are packed greedily up to ``chunk_chars``; the next chunk re-includes
    trailing lines totalling <= ``overlap`` chars (when that still makes
    progress). A single line longer than ``chunk_chars`` is hard-split into
    ``chunk_chars``-sized pieces stepped by ``chunk_chars - overlap``.
    """
    try:
        limit = int(chunk_chars)
    except (TypeError, ValueError):
        limit = 8000
    if limit <= 0:
        limit = 8000
    try:
        ov = int(overlap)
    except (TypeError, ValueError):
        ov = 0
    ov = max(0, min(ov, limit - 1)) if limit > 1 else 0

    body = "" if text is None else str(text)
    lines = body.splitlines()
    if not lines:
        return []

    chunks: list[dict[str, Any]] = []
    next_id = int(start_id)
    base = int(first_line)

    def _emit(s_idx: int, e_idx: int, chunk_text: str) -> None:
        nonlocal next_id
        chunks.append(
            {
                "id": next_id,
                "label": label,
                "start_line": base + s_idx,
                "end_line": base + e_idx,
                "text": chunk_text,
                "chars": len(chunk_text),
            }
        )
        next_id += 1

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if len(line) > limit:
            step = max(1, limit - ov)
            pos = 0
            while pos < len(line):
                _emit(idx, idx, line[pos : pos + limit])
                if pos + limit >= len(line):
                    break  # this piece reached EOL; a stepped tail would be a sliver
                pos += step
            idx += 1
            continue
        start = idx
        cur: list[str] = []
        cur_len = 0
        while idx < len(lines):
            ln = lines[idx]
            if len(ln) > limit:
                break
            add = len(ln) if not cur else len(ln) + 1
            if cur and cur_len + add > limit:
                break
            cur.append(ln)
            cur_len += add
            idx += 1
        if not cur:  # next line is over-long; outer loop hard-splits it
            continue
        _emit(start, idx - 1, "\n".join(cur))
        if ov > 0 and idx < len(lines):
            ov_len = 0
            ov_count = 0
            for ln in reversed(cur):
                ln_len = len(ln) + (1 if ov_count else 0)
                if ov_len + ln_len > ov:
                    break
                ov_len += ln_len
                ov_count += 1
            if ov_count == 0 and len(cur) > 1:
                ov_count = 1  # guarantee a line-overlap between consecutive chunks
            candidate = idx - ov_count
            if candidate > start:
                idx = candidate
    return chunks


# ---------------------------------------------------------------------------
# 3. BM25 prefilter + optional Decision-1 rerank
# ---------------------------------------------------------------------------
def _tokenize(text: str) -> list[str]:
    if not text:
        return []
    return _TOKEN_RX.findall(str(text).lower())


def _bm25_scores(chunks: list[dict[str, Any]], question: str) -> list[float]:
    """Okapi BM25 (k1=1.5, b=0.75) of every chunk against ``question``."""
    n = len(chunks)
    if n == 0:
        return []
    docs = [_tokenize(str(c.get("text") or "")) for c in chunks]
    avgdl = (sum(len(d) for d in docs) / n) if n else 0.0
    if avgdl <= 0:
        avgdl = 1.0
    df: Counter[str] = Counter()
    for doc in docs:
        for tok in set(doc):
            df[tok] += 1
    query_terms = [t for t in _tokenize(question or "") if t not in _STOPWORDS]
    if not query_terms:
        return [0.0] * n
    qcounts = Counter(query_terms)
    k1, b = 1.5, 0.75
    scores: list[float] = []
    for doc in docs:
        dl = len(doc) or 1
        tf = Counter(doc)
        total = 0.0
        for term, qc in qcounts.items():
            if term not in tf:
                continue
            dft = df.get(term, 0)
            idf = math.log(1.0 + (n - dft + 0.5) / (dft + 0.5))
            f = tf[term]
            denom = f + k1 * (1.0 - b + b * (dl / avgdl))
            total += idf * (f * (k1 + 1.0) / denom) * (1.0 + 0.1 * (qc - 1))
        scores.append(round(total, 6))
    return scores


def _answer_for_chunk(answers: dict[str, Any], i: int, chunk_id: Any) -> Any:
    """Flexible Decision-1 answer lookup for chunk ``i`` (lowercased keys)."""
    if not isinstance(answers, dict) or not answers:
        return None
    lowered = {str(k).lower(): v for k, v in answers.items()}
    keys = [
        f"c{i}_relevant", f"c{i}_high_signal", f"c{i}_signal", f"c{i}_useful",
        f"c{i}", f"chunk{i}_relevant", f"chunk_{i}_relevant", f"chunk{i}",
        f"q{i}_relevant", f"r{i}_relevant", f"response{i}_relevant",
    ]
    if chunk_id is not None:
        keys += [str(chunk_id), f"chunk{chunk_id}_relevant", f"c{chunk_id}_relevant"]
    for key in keys:
        if key in lowered:
            return lowered[key]
    for key in sorted(lowered):
        if key.startswith(f"c{i}_") or key.startswith(f"chunk{i}_"):
            return lowered[key]
    return None


def prefilter_chunks(
    chunks: list[dict[str, Any]] | None,
    question: str,
    *,
    top_k: int = 6,
    use_decision1: bool = True,
) -> list[dict[str, Any]]:
    """Rank ``chunks`` for ``question``; local BM25 first, Decision-1 second.

    BM25 always runs and is copied onto each returned chunk as ``score``
    (plus ``bm25_score``). When ``use_decision1`` and there are >2 chunks
    and a Gemini key is present and ``OMEGA_HOME`` is unset (never in
    offline/test mode), ONE batched Decision-1 pass over indexed ``[C{i}]``
    snippets re-ranks by strict ``noul`` probability and filters to the
    top-``top_k`` high-signal chunks. Any Decision-1 failure falls back to
    the BM25 order -- this function never raises.
    """
    chunk_list = list(chunks or [])
    if not chunk_list:
        return []
    try:
        keep = max(1, int(top_k))
    except (TypeError, ValueError):
        keep = 6

    bm25 = _bm25_scores(chunk_list, question or "")
    ranked: list[dict[str, Any]] = []
    for pos, chunk in enumerate(chunk_list):
        copy = dict(chunk)
        copy["bm25_score"] = bm25[pos]
        copy["score"] = bm25[pos]
        ranked.append(copy)
    ranked.sort(key=lambda c: (-float(c.get("bm25_score") or 0.0), int(c.get("id") or 0) if str(c.get("id", "")).lstrip("-").isdigit() else 0))

    if not (use_decision1 and len(chunk_list) > 2 and _has_gemini_key() and not _offline_mode()):
        return ranked[:keep]

    # Batched Decision-1 rerank over the BM25-ordered candidate pool.
    pool = ranked[: max(keep * 2, keep)]
    lines = [f"QUESTION: {question or ''}"]
    questions: dict[str, dict[str, Any]] = {}
    for i, chunk in enumerate(pool):
        snippet = re.sub(r"\s+", " ", str(chunk.get("text") or ""))[:700]
        lines.append(
            f"[C{i}] ({chunk.get('label', 'doc')} lines "
            f"{chunk.get('start_line', '?')}-{chunk.get('end_line', '?')}): {snippet}"
        )
        questions[f"c{i}_relevant"] = {
            "type": "noul",
            "instructions": (
                f"Does chunk [C{i}] contain high-signal evidence that directly "
                f"answers QUESTION, rather than unrelated filler?"
            ),
        }
    try:
        res = _invoke_decision_1("\n".join(lines), questions, timeout=10)
    except Exception as _exc:  # _call_decision_1 never raises; belt-and-braces
        _omega_swallow("rlm_prefilter_decision", _exc, hot=True)
        return ranked[:keep]

    answers: Any = None
    if isinstance(res, dict):
        if isinstance(res.get("answers"), dict):
            answers = res["answers"]
        elif res.get("ok") is not False and any(k in res for k in questions):
            answers = res
    if not isinstance(answers, dict) or not answers:
        return ranked[:keep]

    found_any = False
    for i, chunk in enumerate(pool):
        entry = _answer_for_chunk(answers, i, chunk.get("id"))
        if entry is None:
            continue
        found_any = True
        prob = _noul_probability(entry)  # strict noul-first; certainty never read
        chunk["decision_prob"] = round(prob, 6)
        chunk["score"] = round(prob, 6)
    if not found_any:
        return ranked[:keep]

    pool.sort(
        key=lambda c: (
            -float(c.get("decision_prob") or 0.0),
            -float(c.get("bm25_score") or 0.0),
        )
    )
    high = [c for c in pool[:keep] if float(c.get("decision_prob") or 0.0) >= _DECISION_THRESHOLD]
    if high:
        return high[:keep]
    if any(float(c.get("decision_prob") or 0.0) > 0 for c in pool[:keep]):
        # Some signal but none above threshold: keep the best-ranked only
        # if it beats the threshold-free fallback expectation of relevance;
        # otherwise fall back to BM25 so we never return an empty shortlist.
        return pool[:keep]
    return ranked[:keep]


# ---------------------------------------------------------------------------
# 4. Parallel sub-LLM extraction, drilldown recursion, offline fallback
# ---------------------------------------------------------------------------
def _dispatch_tasks(tasks: list[dict[str, Any]], *, role: str, timeout_s: int) -> list[Any] | None:
    """Call the resolved ``dispatch_parallel`` adapting to its exact signature.

    The real ``omega_core.free_compute.dispatch_parallel`` accepts only
    ``(tasks, max_workers=...)`` -- role/timeout travel inside each task
    dict. Spec-shaped test doubles may accept ``role=``/``timeout=`` kwargs;
    pass those only when the callable's signature accepts them.
    """
    fn = _resolve_dispatch_parallel()
    if fn is None or not tasks:
        return None
    wanted: dict[str, Any] = {}
    params, has_var_kw = _callable_params(fn)
    if has_var_kw or "role" in params:
        wanted["role"] = role
    if has_var_kw or "timeout" in params:
        wanted["timeout"] = timeout_s
    elif "timeout_s" in params:
        wanted["timeout_s"] = timeout_s
    try:
        raw = fn(tasks, **wanted) if wanted else fn(tasks)
    except TypeError as _exc:
        _omega_swallow("rlm_dispatch_typeerror", _exc, hot=True)
        try:
            raw = fn(tasks)
        except Exception as _exc2:
            _omega_swallow("rlm_dispatch_call", _exc2, hot=True)
            return None
    except Exception as _exc:
        _omega_swallow("rlm_dispatch_call", _exc, hot=True)
        return None
    return _normalize_dispatch_results(raw, tasks)


def _normalize_dispatch_results(raw: Any, tasks: list[dict[str, Any]]) -> list[Any]:
    """Align dispatch output to ``tasks`` order (by echoed id, else position)."""
    results: list[Any] = []
    if isinstance(raw, list):
        results = raw
    elif isinstance(raw, dict):
        for key in ("results", "tasks", "outputs"):
            if isinstance(raw.get(key), list):
                results = raw[key]
                break
        else:
            results = [raw] if raw else []
    elif raw is not None:
        results = [raw]
    if not results:
        return [None] * len(tasks)
    task_ids = [t.get("id") for t in tasks]
    by_id: dict[Any, Any] = {}
    for res in results:
        if isinstance(res, dict) and "id" in res:
            by_id[res.get("id")] = res
    if by_id and any(tid in by_id for tid in task_ids):
        return [by_id.get(tid, results[i] if i < len(results) else None) for i, tid in enumerate(task_ids)]
    return [results[i] if i < len(results) else None for i in range(len(tasks))]


def _result_text(res: Any) -> tuple[bool, str]:
    """(ok, text) for one normalised sub-LLM result of unknown exact shape."""
    if res is None:
        return False, ""
    if isinstance(res, str):
        return bool(res.strip()), res.strip()
    if isinstance(res, dict):
        for key in ("text", "extract", "answer", "output", "result", "content", "stdout"):
            val = res.get(key)
            if isinstance(val, str) and val.strip():
                return True, val.strip()
        return False, ""
    text = str(getattr(res, "text", "") or "").strip()
    return bool(text), text


def _extraction_prompt(chunk: dict[str, Any], question: str, *, depth: int, parent_id: Any = None) -> str:
    lines = [
        f"QUESTION: {question}",
        f"DEPTH: {depth}",
        f"CHUNK_ID: {chunk.get('id')} LABEL: {chunk.get('label')} "
        f"LINES: {chunk.get('start_line')}-{chunk.get('end_line')}",
    ]
    if parent_id is not None:
        lines.append(f"PARENT_CHUNK_ID: {parent_id}")
    lines += [
        "Extract only the evidence in the chunk below that helps answer QUESTION.",
        "Be concise and quote exact facts/numbers/names. Cite line numbers from the chunk.",
        "If this chunk is relevant but too dense/truncated to extract reliably, "
        "begin your reply with NEED_DRILLDOWN and then say what finer detail is needed.",
        "If the chunk is irrelevant, reply with exactly: IRRELEVANT",
        "--- CHUNK TEXT START ---",
        str(chunk.get("text") or ""),
        "--- CHUNK TEXT END ---",
    ]
    return "\n".join(lines)


def _llm_extract(
    chunks: list[dict[str, Any]],
    question: str,
    *,
    role: str,
    timeout_s: int,
    depth: int,
    parent_id: Any = None,
) -> list[tuple[bool, str]]:
    """One parallel extraction pass over ``chunks``; aligned (ok, text) list."""
    if not chunks:
        return []
    tasks = [
        {
            "id": chunk.get("id"),
            "prompt": _extraction_prompt(chunk, question, depth=depth, parent_id=parent_id),
            "role": role,
            "timeout": timeout_s,
        }
        for chunk in chunks
    ]
    aligned = _dispatch_tasks(tasks, role=role, timeout_s=timeout_s)
    if aligned is None:
        return [(False, "")] * len(chunks)
    out: list[tuple[bool, str]] = []
    for res in aligned:
        ok, text = _result_text(res)
        if isinstance(res, dict) and res.get("ok") is False and not text:
            ok = False
        out.append((ok, text))
    return out


def _clean_extract(text: str) -> str:
    """Drop a leading NEED_DRILLDOWN flag token; keep the rest of the evidence."""
    cleaned = (text or "").strip()
    cleaned = re.sub(r"(?im)^\s*NEED_DRILLDOWN\s*:?\s*", "", cleaned, count=1).strip()
    return cleaned


def _offline_extract(chunk: dict[str, Any], question: str, *, max_lines: int = 8) -> tuple[list[int], str]:
    """Deterministic high-signal extract: best lines, line-numbered, in order."""
    lines = str(chunk.get("text") or "").splitlines()
    if not lines:
        return [int(chunk.get("start_line") or 1), int(chunk.get("end_line") or 1)], ""
    qterms = {t for t in _tokenize(question or "") if t not in _STOPWORDS}
    scored: list[tuple[int, int, int]] = []  # (distinct matches, total matches, idx)
    for idx, line in enumerate(lines):
        toks = _tokenize(line)
        if not toks:
            continue
        hits = [t for t in toks if t in qterms]
        if hits:
            scored.append((len(set(hits)), len(hits), idx))
    if scored:
        picked = sorted(scored, key=lambda s: (-s[0], -s[1], s[2]))[:max_lines]
        picked_idx = sorted(s[2] for s in picked)
    else:
        nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
        picked_idx = nonempty[:max_lines] if nonempty else list(range(min(max_lines, len(lines))))
    start_line = int(chunk.get("start_line") or 1)
    extract = "\n".join(f"L{start_line + i}: {lines[i]}" for i in picked_idx)
    line_range = [start_line + picked_idx[0], start_line + picked_idx[-1]] if picked_idx else [
        start_line,
        int(chunk.get("end_line") or start_line),
    ]
    return line_range, extract


def _finding_from_llm(chunk: dict[str, Any], text: str, *, sub_id: Any = None) -> dict[str, Any]:
    finding: dict[str, Any] = {
        "chunk_id": chunk.get("id"),
        "label": chunk.get("label"),
        "lines": [int(chunk.get("start_line") or 1), int(chunk.get("end_line") or 1)],
        "score": round(float(chunk.get("score") or 0.0), 6),
        "extract": _clean_extract(text),
    }
    if sub_id is not None:
        finding["sub_id"] = sub_id
    return finding


def _finding_from_offline(chunk: dict[str, Any], question: str) -> dict[str, Any]:
    line_range, extract = _offline_extract(chunk, question)
    return {
        "chunk_id": chunk.get("id"),
        "label": chunk.get("label"),
        "lines": line_range,
        "score": round(float(chunk.get("score") or 0.0), 6),
        "extract": extract,
    }


def _synthesize_answer(findings: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for f in findings:
        extract = str(f.get("extract") or "").strip()
        if not extract:
            continue
        s, e = (f.get("lines") or [None, None])[:2]
        parts.append(f"[{f.get('label')} lines {s}-{e} chunk {f.get('chunk_id')}] {extract[:1500]}")
    return "\n\n".join(parts)


def _analyze_chunks(
    chunks: list[dict[str, Any]],
    question: str,
    *,
    total_chars: int,
    role: str = "fast",
    use_llm: bool = True,
    timeout_s: int = 30,
    max_depth: int = 2,
) -> tuple[str, int, list[dict[str, Any]], str]:
    """Shared core for ``rlm_analyze``: LLM recursion or offline extraction.

    Returns ``(mode, depth_used, findings, answer)``.
    """
    try:
        depth_cap = max(1, int(max_depth))
    except (TypeError, ValueError):
        depth_cap = 2
    try:
        tmo = max(1, int(timeout_s))
    except (TypeError, ValueError):
        tmo = 30

    if use_llm and not _offline_mode() and chunks:
        # Entry: {"chunk": dict, "text": str, "order": tuple, "parent_id": Any}
        first = _llm_extract(chunks, question, role=role, timeout_s=tmo, depth=1)
        entries: list[dict[str, Any]] = []
        for pos, (chunk, (ok, text)) in enumerate(zip(chunks, first)):
            if ok and text and text.strip().upper() != "IRRELEVANT":
                entries.append({"chunk": chunk, "text": text, "order": (pos, 0), "parent_id": None})
        if entries:
            depth_used = 1
            depth = 1
            while depth < depth_cap:
                flagged = [en for en in entries if "NEED_DRILLDOWN" in str(en["text"]).upper()]
                if not flagged:
                    break
                depth += 1
                depth_used = depth
                replaced: set[int] = set()
                children: list[dict[str, Any]] = []
                for entry in flagged:
                    parent_chunk: dict[str, Any] = entry["chunk"]
                    parent_text = str(parent_chunk.get("text") or "")
                    sub_chars = max(400, (int(parent_chunk.get("chars") or len(parent_text)) // 4) or 400)
                    subs = smart_chunk(
                        parent_text,
                        chunk_chars=sub_chars,
                        overlap=min(200, sub_chars // 4),
                        label=str(parent_chunk.get("label") or "doc"),
                    )
                    if not subs:
                        continue
                    # Keep only the most question-relevant sub-chunks (local BM25).
                    subs = prefilter_chunks(subs, question, top_k=min(3, len(subs)), use_decision1=False)
                    sub_results = _llm_extract(
                        subs,
                        question,
                        role=role,
                        timeout_s=tmo,
                        depth=depth,
                        parent_id=parent_chunk.get("id"),
                    )
                    made: list[dict[str, Any]] = []
                    for spos, (sub, (ok, text)) in enumerate(zip(subs, sub_results)):
                        if not (ok and text and text.strip().upper() != "IRRELEVANT"):
                            continue
                        adjusted = dict(sub)
                        adjusted["start_line"] = int(sub.get("start_line") or 1) + int(parent_chunk.get("start_line") or 1) - 1
                        adjusted["end_line"] = int(sub.get("end_line") or 1) + int(parent_chunk.get("start_line") or 1) - 1
                        adjusted["score"] = parent_chunk.get("score", sub.get("score", 0.0))
                        made.append(
                            {
                                "chunk": adjusted,
                                "text": text,
                                "order": (entry["order"][0], spos + 1),
                                "parent_id": parent_chunk.get("id"),
                            }
                        )
                    if made:
                        replaced.add(id(entry))
                        children.extend(made)
                if not replaced:
                    break
                entries = [en for en in entries if id(en) not in replaced] + children
            entries.sort(key=lambda en: (en["order"], int(en["chunk"].get("start_line") or 0)))
            findings: list[dict[str, Any]] = []
            for en in entries:
                f = _finding_from_llm(
                    en["chunk"],
                    en["text"],
                    sub_id=en["chunk"].get("id") if en.get("parent_id") is not None else None,
                )
                if en.get("parent_id") is not None:
                    f["chunk_id"] = en["parent_id"]
                if f["extract"] or en["text"]:
                    findings.append(f)
            if findings:
                return "llm_rlm", depth_used, findings, _synthesize_answer(findings)

    # OFFLINE fallback: deterministic, never raises, never hits the network.
    findings_off = [_finding_from_offline(c, question) for c in chunks]
    findings_off = [f for f in findings_off if str(f.get("extract") or "").strip()]
    return "offline_extract", (1 if chunks else 0), findings_off, _synthesize_answer(findings_off)


def rlm_analyze(
    source: Any,
    question: str,
    *,
    chunk_chars: int = 8000,
    overlap: int = 400,
    top_k: int = 6,
    max_depth: int = 2,
    role: str = "fast",
    use_llm: bool = True,
    timeout_s: int = 30,
    max_bytes: int = _DEFAULT_MAX_BYTES,
) -> dict[str, Any]:
    """Recursively analyse a large source without dumping it into context.

    Loads ``source`` (raw text / file / directory / segment list), chunks it
    line-aware, prefilters to ``top_k`` high-signal chunks, then (when
    ``use_llm`` and not in an ``OMEGA_HOME`` sandbox) runs parallel sub-LLM
    extraction per chunk with NEED_DRILLDOWN depth-2 recursion. Offline it
    produces deterministic line-numbered extracts instead.

    Returns ``{ok, question, total_chars, total_chunks, kept_chunks,
    depth_used, mode ('llm_rlm'|'offline_extract'), findings, answer,
    elapsed_ms}`` where each finding is ``{chunk_id, label, lines, score,
    extract}``.
    """
    t0 = time.perf_counter()
    q = "" if question is None else str(question)
    segments = load_source(source, max_bytes=max_bytes)
    total_chars = sum(len(text) for _label, text in segments)

    chunks: list[dict[str, Any]] = []
    for label, text in segments:
        chunks.extend(
            smart_chunk(text, chunk_chars=chunk_chars, overlap=overlap, label=label, start_id=len(chunks))
        )
    total_chunks = len(chunks)
    kept = prefilter_chunks(chunks, q, top_k=top_k) if chunks else []

    mode, depth_used, findings, answer = _analyze_chunks(
        kept,
        q,
        total_chars=total_chars,
        role=role,
        use_llm=use_llm,
        timeout_s=timeout_s,
        max_depth=max_depth,
    )
    return {
        "ok": bool(findings) if total_chunks else False,
        "question": q,
        "total_chars": total_chars,
        "total_chunks": total_chunks,
        "kept_chunks": len(kept),
        "depth_used": depth_used,
        "mode": mode,
        "findings": findings,
        "answer": answer,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


# ---------------------------------------------------------------------------
# 5. Regex-windowed analysis over massive files/logs
# ---------------------------------------------------------------------------
def rlm_grep_map(
    paths: Any,
    pattern: str,
    question: str,
    *,
    context_lines: int = 5,
    use_llm: bool = False,
    chunk_chars: int = 8000,
    overlap: int = 400,
    top_k: int = 6,
    max_depth: int = 2,
    role: str = "fast",
    timeout_s: int = 30,
) -> dict[str, Any]:
    """Regex-filter ``paths`` first, then ``rlm_analyze`` the matched windows.

    Only ``context_lines`` lines around each regex match are kept (overlapping
    windows merged), so multi-GB logs are never loaded wholesale into the
    analysis. Window lines are prefixed with their original file line number
    (``L42: ...``) so extracts stay traceable to the source file. Returns the
    ``rlm_analyze`` result plus ``pattern``, ``match_count``, ``window_count``
    and ``matches`` (``{label, line, text}``, capped at 1000 entries).
    """
    t0 = time.perf_counter()
    pat = "" if pattern is None else str(pattern)
    q = "" if question is None else str(question)
    try:
        ctx = max(0, int(context_lines))
    except (TypeError, ValueError):
        ctx = 5

    regex: Any = None
    if pat:
        try:
            regex = re.compile(pat)
        except re.error as _exc:
            _omega_swallow("rlm_grep_bad_regex", _exc, hot=True)
            regex = re.compile(re.escape(pat))

    path_list = list(paths) if isinstance(paths, (list, tuple)) else [paths]
    segments: list[tuple[str, str]] = []
    matches: list[dict[str, Any]] = []

    if regex is not None:
        for one_path in path_list:
            for label, text in load_source(one_path):
                lines = text.splitlines()
                hit_idx = [i for i, ln in enumerate(lines) if regex.search(ln)]
                if not hit_idx:
                    continue
                for i in hit_idx:
                    matches.append({"label": label, "line": i + 1, "text": lines[i]})
                    if len(matches) >= 1000:
                        break
                windows: list[tuple[int, int]] = []
                for i in hit_idx:
                    w_start = max(0, i - ctx)
                    w_end = min(len(lines) - 1, i + ctx)
                    if windows and w_start <= windows[-1][1]:
                        windows[-1] = (windows[-1][0], max(windows[-1][1], w_end))
                    else:
                        windows.append((w_start, w_end))
                for w_start, w_end in windows:
                    window_text = "\n".join(f"L{ln_no}: {lines[ln_no - 1]}" for ln_no in range(w_start + 1, w_end + 2))
                    segments.append((label, window_text))
                if len(matches) >= 1000:
                    break

    result = rlm_analyze(
        segments,
        q,
        chunk_chars=chunk_chars,
        overlap=overlap,
        top_k=top_k,
        max_depth=max_depth,
        role=role,
        use_llm=use_llm,
        timeout_s=timeout_s,
    )
    if not isinstance(result, dict):  # defensive: a patched rlm_analyze double
        result = {"ok": False, "findings": [], "answer": ""}
    merged = dict(result)
    merged["pattern"] = pat
    merged["match_count"] = len(matches)
    merged["window_count"] = len(segments)
    merged["matches"] = matches
    merged["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    if not matches:
        merged["ok"] = False
    return merged
