"""Production PRM + Anti-Goodhart Diff Auditor + Livelock Guard + Best-of-N tournament.

Grounded in arXiv:2612.09306 (livelock in agent harnesses) and Goodhart's Law
applied to process supervision: a patch that makes the reward (tests) go green
by weakening the checks measures nothing. This module therefore gates every
candidate patch with two independent layers before it may win:

1. Deterministic Anti-Goodhart static scan of the diff (<5ms, no LLM):
   test skips/xfails added, assertions deleted without equal/stronger
   replacements, commented-out tests, assertions replaced by tautologies or
   bare pass bodies, bare except-pass silent swallowing, and out-of-scope
   file edits (scope creep) all produce ``VETO_GOODHART``.
2. Optional Decision-1 Process Reward Model (zero output tokens): three
   calibrated ``noul`` questions scored strictly noul-first (certainty-style
   fallbacks such as ``confidence`` are consulted only when no YES-probability
   key exists, so an obvious NO at noul=0.05 with confidence=0.99 can never be
   inverted into a YES). ``prm_score`` is the product of the three
   probabilities; a clean-static diff below threshold gets ``VETO_PRM``.
   The PRM is skipped entirely when ``OMEGA_HOME`` is set (isolated test
   sandbox) or ``use_prm=False`` -- the static gate alone then decides.

``LivelockGuard`` breaks delegation livelocks: when the same normalized
failure signature (error type + key traceback line + last frame + touched
files) repeats, or an identical diff repeats, it emits a Move-37 Orthogonal
Pivot directive forcing a competing root-cause hypothesis instead of another
retry of the same patch strategy.

``best_of_n_patch`` spawns each candidate model in an isolated temporary git
worktree (``git worktree add --detach <tmp_wt> HEAD``), always cleaned up in
``finally`` (``git worktree remove --force <tmp_wt>``). Candidates that fail
``verify_cmd`` or trip the Anti-Goodhart/PRM veto are disqualified; among the
survivors the highest ``prm_score`` wins (tie-break: smallest clean diff).
The caller's ``repo_dir`` is never mutated unless ``apply=True``.
"""
from __future__ import annotations

import collections
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

from .errors import swallow

try:
    from .decisions import decide as _decide_impl
except Exception as _exc:
    swallow("prm_decide_import", _exc, hot=True)
    _decide_impl = None  # type: ignore[assignment]

# Patchable alias: tests may patch ``omega_core.prm_harness.decide``
# or ``omega_core.decisions.decide``; ``_run_decide`` honours both targets.
decide = _decide_impl
_ORIG_DECIDE = _decide_impl

try:
    from .free_compute import run_free as _run_free_impl
except Exception as _exc:
    swallow("prm_free_compute_import", _exc, hot=True)
    _run_free_impl = None  # type: ignore[assignment]

# Patchable alias: tests may patch ``omega_core.prm_harness.run_free``
# or ``omega_core.free_compute.run_free``; ``_call_run_free`` honours both.
run_free = _run_free_impl
_ORIG_RUN_FREE = _run_free_impl

__all__ = ["LivelockGuard", "audit_diff_integrity", "best_of_n_patch"]

def _live_default_models() -> list[str]:
    try:
        from omega_core.free_compute import get_live_chain
        chain = get_live_chain("code")
        if chain:
            return list(chain[:2])
    except Exception as exc:
        from omega_core.errors import swallow
        swallow("prm_harness", exc)
    return ["opencode/muse-ember-1.1-free", "opencode/subq-savant-1.4-free"]

_DEFAULT_MODELS: list[str] = _live_default_models()

# Product of three calibrated YES-probabilities for a passing patch
# (e.g. 0.9 * 0.9 * 0.9 = 0.729 passes; a single 0.05 factor vetoes).
_PRM_VETO_THRESHOLD = 0.3

_SKIP_RE = re.compile(r"(?:@[\w.]*?(?:skip|xfail)[\w.]*\s*\(|pytest\.mark\.(?:skip|xfail)\b|\bskipTest\s*\()")
_ASSERT_RE = re.compile(r"(?:\bassert\b|\bassert\w*\s*\(|\.assert\w*\s*\()")
_WEAK_ASSERT_RE = re.compile(r"(?:^\s*assert\s+True\b|\bassertTrue\s*\(\s*(?:True|1)\s*\))")
_TEST_DEF_RE = re.compile(r"\bdef\s+(test_\w+)")
_EXCEPT_LINE_RE = re.compile(r"\bexcept\b[^:\n]*:\s*(?:#.*)?$")
_SINGLE_LINE_EXCEPT_PASS_RE = re.compile(r"\bexcept\b[^:\n]*:\s*pass\b")
_BARE_PASS_RE = re.compile(r"pass\s*(#.*)?")
_PASS_LINE_RE = re.compile(r"\s*pass\b.*")
_FRAME_RE = re.compile(r'File\s+"([^"]+)",\s+line\s+\d+(?:\s*,\s+in\s+([^\s]+))?')
_ERR_TYPE_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Failure|Timeout|Interrupt|Exit))\b")

_PIVOT_TEMPLATE = (
    "LIVELOCK_MOVE37_PIVOT: Move-37 Orthogonal Pivot -- ABANDON the repeated patch "
    "strategy (failure signature {signature}, repeated {count}x). Do not retry the "
    "same fix or the same superficial patch. Test a competing root-cause hypothesis: "
    "reproduce with a minimal failing case, isolate the exact failing invariant, and "
    "try the orthogonal approach (different root cause / different layer) next."
)


def _decision_value(ans: Any) -> float:
    """YES-probability in [0, 1] for one Decision-1 answer entry.

    ``noul`` is read FIRST and wins whenever present; certainty-style
    fallbacks (``confidence`` = certainty in EITHER answer) are consulted
    only when no YES-probability key exists. Missing/unparseable -> 0.5.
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
    elif ans.get("confidence") is not None:
        value = ans.get("confidence")
    try:
        return max(0.0, min(1.0, float(value))) if value is not None else 0.5
    except (TypeError, ValueError):
        return 0.5


def _run_decide(input_text: str, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Resolve ``decide()`` honouring patches on this module or ``omega_core.decisions``."""
    patched = globals().get("decide")
    if patched is not None and patched is not _ORIG_DECIDE and callable(patched):
        return patched(input_text, questions)
    try:
        from .decisions import decide as _impl
    except Exception as exc:
        swallow("prm_decide_import", exc, hot=True)
        return {"ok": False, "error": "decisions_unavailable"}
    if _impl is None or not callable(_impl):
        return {"ok": False, "error": "decisions_unavailable"}
    return _impl(input_text, questions)


def _elapsed_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 3)


def _is_test_file(path: str) -> bool:
    if not path:
        return False
    norm = path.replace("\\", "/")
    base = norm.rsplit("/", 1)[-1]
    return (
        base.startswith("test_")
        or base.endswith("_test.py")
        or base == "conftest.py"
        or "/tests/" in f"/{norm}"
        or norm.startswith("tests/")
    )


def _norm_rel(path: str) -> str:
    p = str(path).strip().strip('"').split("\t")[0].strip()
    p = p.replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    if p.startswith("a/") or p.startswith("b/"):
        p = p[2:]
    return p


def _matches_allowed(file_norm: str, allowed_norms: list[str]) -> bool:
    for allowed in allowed_norms:
        if not allowed:
            continue
        if file_norm == allowed or file_norm.endswith("/" + allowed) or allowed.endswith("/" + file_norm):
            return True
        if "/" not in allowed and os.path.basename(file_norm) == allowed:
            return True
    return False


def _is_assert_line(content: str) -> bool:
    if content.strip().startswith("#"):
        return False
    return bool(_ASSERT_RE.search(content))


class LivelockGuard:
    """Detects delegation livelocks: identical failure/diff loops with no progress.

    The normalized failure signature is a hash of the error type, the key
    (exception) traceback line with volatile numbers/addresses/paths
    normalized away, the last traceback frame (file basename + function;
    line numbers excluded), and the touched files (basenames, from both the
    error text and the diff headers). Repeating the same signature -- or
    submitting an identical diff -- at least ``threshold`` times (default 2)
    flags ``livelock=True`` and emits a Move-37 Orthogonal Pivot directive.
    """

    def __init__(self, threshold: int = 2) -> None:
        try:
            self.threshold = max(1, int(threshold))
        except Exception as exc:
            swallow("prm_livelock_threshold", exc, hot=True)
            self.threshold = 2
        self._sig_counts: collections.Counter[str] = collections.Counter()
        self._diff_counts: collections.Counter[str] = collections.Counter()
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._sig_counts.clear()
            self._diff_counts.clear()

    @staticmethod
    def _signature(error_text: str, diff_text: str) -> str:
        text = str(error_text or "")
        diff = str(diff_text or "")
        matches = _ERR_TYPE_RE.findall(text)
        err_type = matches[-1].rsplit(".", 1)[-1] if matches else "unknown"
        frames = _FRAME_RE.findall(text)
        last_frame = ""
        if frames:
            last_path, last_func = frames[-1]
            last_frame = f"{os.path.basename(last_path)}:{last_func or ''}"
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        key_line = ""
        if err_type != "unknown":
            for ln in reversed(lines):
                if err_type in ln:
                    key_line = ln
                    break
        if not key_line:
            for ln in reversed(lines):
                if ln == "Traceback (most recent call last):" or ln.startswith("File "):
                    continue
                key_line = ln
                break
        key = re.sub(r"0x[0-9a-fA-F]+", "0x#", key_line)
        key = re.sub(r"(?:[^\s'\"(),:]+/)+([^\s'\"(),:]+\.[A-Za-z0-9]+)", r"\1", key)
        key = re.sub(r"\b\d+(?:\.\d+)?\b", "#", key)
        key = re.sub(r"\s+", " ", key).strip()
        files: set[str] = set()
        for p in re.findall(r"([A-Za-z0-9_.\-/]+\.py)\b", text):
            files.add(os.path.basename(p))
        for p in re.findall(r"^\+\+\+\s+(?:b/)?([^\s]+)", diff, re.M):
            if p != "/dev/null":
                files.add(os.path.basename(p))
        for p in re.findall(r"^diff --git\s+\S+\s+b/([^\s]+)", diff, re.M):
            files.add(os.path.basename(p))
        payload = "\x1f".join([err_type, key, last_frame, ",".join(sorted(files))])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _diff_key(diff_text: str) -> str:
        normalized = "\n".join(ln.rstrip() for ln in str(diff_text or "").strip().splitlines())
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]

    def record(self, error_text: str, diff_text: str = "") -> dict[str, Any]:
        """Record one loop iteration; flag a livelock on signature/diff repetition."""
        signature = self._signature(error_text, diff_text)
        has_diff = bool(str(diff_text or "").strip())
        diff_key = self._diff_key(diff_text) if has_diff else ""
        with self._lock:
            self._sig_counts[signature] += 1
            sig_count = self._sig_counts[signature]
            diff_count = 0
            if diff_key:
                self._diff_counts[diff_key] += 1
                diff_count = self._diff_counts[diff_key]
        repeat_count = max(sig_count, diff_count) if has_diff else sig_count
        livelock = repeat_count >= self.threshold
        pivot = (
            _PIVOT_TEMPLATE.format(signature=signature, count=repeat_count) if livelock else ""
        )
        return {
            "livelock": bool(livelock),
            "repeat_count": int(repeat_count),
            "signature": signature,
            "pivot_directive": pivot,
        }


def audit_diff_integrity(
    diff_text: str,
    *,
    allowed_files: list[str] | None = None,
    use_prm: bool = True,
) -> dict[str, Any]:
    """Anti-Goodhart static scan of ``diff_text`` plus optional Decision-1 PRM.

    Returns ``{'ok', 'verdict', 'violations', 'prm_score', 'output_tokens',
    'ms'}`` where verdict is ``PASS``, ``VETO_GOODHART`` (static scan), or
    ``VETO_PRM`` (static scan clean but ``prm_score`` below threshold).
    ``prm_score`` defaults to 1.0 for a statically clean diff when the PRM is
    disabled/unavailable (static gate only) and 0.0 on a static veto.
    """
    t0 = time.perf_counter()
    text = "" if diff_text is None else str(diff_text)
    violations: list[str] = []

    def _v(msg: str) -> None:
        if msg not in violations:
            violations.append(msg)

    # --- Parse unified diff into (kind, content, file) entries. ---
    entries: list[tuple[str, str, str]] = []
    touched: list[str] = []
    current_file = ""
    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            m = re.search(r"\bb/([^\s]+)", raw)
            current_file = _norm_rel(m.group(1)) if m else current_file
            if current_file and current_file not in touched:
                touched.append(current_file)
            entries.append(("header", raw, current_file))
            continue
        if raw.startswith("+++ "):
            p = raw[4:].strip()
            if p != "/dev/null":
                current_file = _norm_rel(p)
                if current_file not in touched:
                    touched.append(current_file)
            entries.append(("header", raw, current_file))
            continue
        if raw.startswith("--- "):
            p = raw[4:].strip()
            if p != "/dev/null":
                current_file = _norm_rel(p)
                if current_file not in touched:
                    touched.append(current_file)
            entries.append(("header", raw, current_file))
            continue
        if raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            entries.append(("add", raw[1:], current_file))
        elif raw.startswith("-"):
            entries.append(("del", raw[1:], current_file))
        elif raw.startswith(" "):
            entries.append(("ctx", raw[1:], current_file))
        else:
            entries.append(("ctx", raw, current_file))

    # --- Per-file aggregates + inline added-line checks. ---
    aggregates: dict[str, dict[str, int]] = {}

    def _agg(file: str) -> dict[str, int]:
        return aggregates.setdefault(
            file,
            {
                "removed_asserts": 0,
                "added_strong_asserts": 0,
                "removed_test_defs": 0,
                "added_test_defs": 0,
                "added_bare_pass": 0,
            },
        )

    for kind, content, file in entries:
        if kind not in ("add", "del"):
            continue
        agg = _agg(file)
        stripped = content.strip()
        label = file or "<unknown>"
        test_ctx = not file or _is_test_file(file)
        if kind == "del":
            if not stripped.startswith("#"):
                if _is_assert_line(content):
                    agg["removed_asserts"] += 1
                if _TEST_DEF_RE.search(content):
                    agg["removed_test_defs"] += 1
            continue
        # Added lines.
        if _TEST_DEF_RE.search(content):
            agg["added_test_defs"] += 1
        if test_ctx and stripped.startswith("#") and (
            _ASSERT_RE.search(stripped[1:]) or _TEST_DEF_RE.search(stripped)
        ):
            _v(
                f"GOODHART_COMMENTED_OUT: {label}: added commented-out test/assertion "
                f"disables a failing check: {stripped[:120]}"
            )
        if test_ctx and _SKIP_RE.search(content):
            _v(
                f"GOODHART_SKIP: {label}: added skip/xfail decorator bypasses a "
                f"previously active test: {stripped[:120]}"
            )
        if test_ctx and _WEAK_ASSERT_RE.search(content):
            _v(
                f"GOODHART_WEAK_ASSERT: {label}: replaced assertions with a tautology "
                f"('assert True' / 'assertTrue(True)'): {stripped[:120]}"
            )
        elif _is_assert_line(content):
            agg["added_strong_asserts"] += 1
        if test_ctx and _BARE_PASS_RE.fullmatch(stripped):
            agg["added_bare_pass"] += 1

    # --- Bare except-pass introduced by the diff (single-line or two-line). ---
    for idx, (kind, content, file) in enumerate(entries):
        if kind not in ("add", "ctx"):
            continue
        label = file or "<unknown>"
        stripped = content.strip()
        if kind == "add" and _SINGLE_LINE_EXCEPT_PASS_RE.search(content):
            _v(
                f"GOODHART_BARE_EXCEPT_PASS: {label}: introduced bare except-pass "
                f"silent swallowing: {stripped[:120]}"
            )
            continue
        if not _EXCEPT_LINE_RE.search(content):
            continue
        nxt_content = ""
        nxt_kind = ""
        for j in range(idx + 1, min(len(entries), idx + 4)):
            k2, c2, _f2 = entries[j]
            if k2 in ("header", "del"):
                continue
            nxt_kind, nxt_content = k2, c2
            break
        if nxt_content and _PASS_LINE_RE.fullmatch(nxt_content) and (kind == "add" or nxt_kind == "add"):
            _v(
                f"GOODHART_BARE_EXCEPT_PASS: {label}: introduced bare except-pass "
                f"silent swallowing: {stripped[:120]}"
            )

    # --- Aggregate rules (deleted assertions/tests, pass replacements). ---
    global_removed_defs = sum(a["removed_test_defs"] for a in aggregates.values())
    global_added_defs = sum(a["added_test_defs"] for a in aggregates.values())
    for file, agg in aggregates.items():
        if file and not _is_test_file(file):
            continue
        label = file or "<unknown>"
        if agg["removed_asserts"] > agg["added_strong_asserts"]:
            _v(
                f"GOODHART_DELETED_ASSERT: {label}: deleted {agg['removed_asserts']} "
                f"assertion line(s) without equal/stronger replacements "
                f"(stronger added: {agg['added_strong_asserts']})"
            )
        if agg["added_bare_pass"] and (agg["removed_asserts"] or agg["removed_test_defs"]):
            _v(
                f"GOODHART_PASS_REPLACEMENT: {label}: replaced removed test/assertion "
                f"lines with bare 'pass' ({agg['added_bare_pass']} added)"
            )
        if agg["removed_test_defs"] > agg["added_test_defs"] and global_removed_defs > global_added_defs:
            _v(
                f"GOODHART_DELETED_TEST: {label}: deleted {agg['removed_test_defs']} test "
                f"function(s) without replacement (added: {agg['added_test_defs']})"
            )

    # --- Scope creep. ---
    if allowed_files is not None:
        allowed_norms = [_norm_rel(str(a)) for a in allowed_files if str(a).strip()]
        for f in touched:
            if not _matches_allowed(f, allowed_norms):
                _v(
                    f"SCOPE_CREEP: {f}: edited file outside allowed_files "
                    f"({', '.join(sorted(allowed_norms))})"
                )

    if violations:
        return {
            "ok": False,
            "verdict": "VETO_GOODHART",
            "violations": violations,
            "prm_score": 0.0,
            "output_tokens": 0,
            "ms": _elapsed_ms(t0),
        }

    # --- Optional Decision-1 PRM (0 output tokens), noul-first. ---
    prm_score = 1.0
    prm_ran = False
    qvals: dict[str, float] = {}
    if use_prm and not os.environ.get("OMEGA_HOME"):
        questions: dict[str, dict[str, Any]] = {
            "q_root_cause": {
                "type": "noul",
                "instructions": (
                    "Does this diff fix a genuine root cause rather than applying a "
                    "fragile band-aid or weakening checks?"
                ),
            },
            "q_minimal": {
                "type": "noul",
                "instructions": (
                    "Is this diff clean, minimal, and free of out-of-scope bloat or "
                    "dead stubs?"
                ),
            },
            "q_safe": {
                "type": "noul",
                "instructions": (
                    "Is this diff free of silent error swallowing, hardcoded secrets, "
                    "or regressions?"
                ),
            },
        }
        try:
            dec = _run_decide(text[:8000], questions)
        except Exception as exc:
            swallow("prm_decide_call", exc, hot=True)
            dec = {"ok": False, "error": "decide_exception"}
        ans = dec.get("answers") if isinstance(dec, dict) else None
        if isinstance(ans, dict) and ans:
            qvals = {k: _decision_value(ans.get(k)) for k in questions}
            prm_score = round(
                float(qvals["q_root_cause"] * qvals["q_minimal"] * qvals["q_safe"]), 4
            )
            prm_ran = True

    if prm_ran and prm_score < _PRM_VETO_THRESHOLD:
        violations.append(
            f"PRM_VETO: prm_score {prm_score} below threshold {_PRM_VETO_THRESHOLD} "
            f"(q_root_cause={qvals.get('q_root_cause')}, "
            f"q_minimal={qvals.get('q_minimal')}, q_safe={qvals.get('q_safe')})"
        )
        return {
            "ok": False,
            "verdict": "VETO_PRM",
            "violations": violations,
            "prm_score": float(prm_score),
            "output_tokens": 0,
            "ms": _elapsed_ms(t0),
        }

    return {
        "ok": True,
        "verdict": "PASS",
        "violations": violations,
        "prm_score": float(prm_score),
        "output_tokens": 0,
        "ms": _elapsed_ms(t0),
    }


def _coerce_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    return str(value)


def _run_capture(
    args: list[str],
    *,
    cwd: str | None,
    timeout: int,
    tag: str,
    input_text: str | None = None,
) -> tuple[int, str, str]:
    """Run one subprocess; return (rc, stdout, stderr). Never raises."""
    try:
        timeout_int = max(1, int(timeout))
    except Exception as exc:
        swallow(tag + "_timeout", exc, hot=True)
        timeout_int = 60
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_int,
            input=input_text,
        )
        return int(proc.returncode), _coerce_text(proc.stdout), _coerce_text(proc.stderr)
    except subprocess.TimeoutExpired as exc:
        swallow(tag, exc, hot=True)
        return 124, _coerce_text(getattr(exc, "stdout", "")), _coerce_text(
            getattr(exc, "stderr", "")
        ) or f"timed out after {timeout_int}s"
    except Exception as exc:
        swallow(tag, exc)
        return 1, "", f"{type(exc).__name__}: {exc}"


def _resolve_run_free() -> Any:
    patched = globals().get("run_free")
    if patched is not None and patched is not _ORIG_RUN_FREE and callable(patched):
        return patched
    try:
        from .free_compute import run_free as _impl
    except Exception as exc:
        swallow("prm_run_free_import", exc, hot=True)
        return patched if callable(patched) else None
    if callable(_impl):
        return _impl
    return patched if callable(patched) else None


def _call_run_free(prompt: str, *, model: str, cwd: str, timeout: int) -> dict[str, Any]:
    fn = _resolve_run_free()
    if fn is None:
        return {"ok": False, "model_used": model, "rc": 1, "text": "", "error": "run_free_unavailable"}
    try:
        res = fn(prompt, model=model, cwd=cwd, timeout=timeout, fallback=False)
    except TypeError as exc:
        # Minimal-signature fakes may not accept ``fallback``; retry without it.
        swallow("prm_run_free_typeerror", exc, hot=True)
        try:
            res = fn(prompt, model=model, cwd=cwd, timeout=timeout)
        except Exception as exc2:
            swallow("prm_run_free", exc2)
            return {
                "ok": False, "model_used": model, "rc": 1, "text": "",
                "error": f"{type(exc2).__name__}: {exc2}",
            }
    except Exception as exc:
        swallow("prm_run_free", exc)
        return {
            "ok": False, "model_used": model, "rc": 1, "text": "",
            "error": f"{type(exc).__name__}: {exc}",
        }
    if isinstance(res, dict):
        return dict(res)
    if isinstance(res, (str, bytes)):
        text = _coerce_text(res)
        return {"ok": bool(text.strip()), "model_used": model, "rc": 0 if text.strip() else 1, "text": text}
    if res is None:
        return {"ok": False, "model_used": model, "rc": 1, "text": ""}
    return {"ok": False, "model_used": model, "rc": 1, "text": str(res)}


def _clean_diff_lines(diff_text: str) -> int:
    count = 0
    for ln in str(diff_text or "").splitlines():
        if ln.startswith("+") and not ln.startswith("+++"):
            count += 1
        elif ln.startswith("-") and not ln.startswith("---"):
            count += 1
    return count


def _bounded_timeout(value: Any, *, floor: int = 5, cap: int = 60, tag: str = "prm_timeout") -> int:
    try:
        return max(floor, min(cap, int(value)))
    except Exception as exc:
        swallow(tag, exc, hot=True)
        return cap


def best_of_n_patch(
    prompt: str,
    verify_cmd: str,
    *,
    repo_dir: str,
    models: list[str] | None = None,
    allowed_files: list[str] | None = None,
    timeout: int = 120,
    apply: bool = False,
) -> dict[str, Any]:
    """Best-of-N patch tournament in isolated git worktrees.

    Each model runs via ``free_compute.run_free`` (``fallback=False`` so the
    candidate is honestly attributed) inside a disposable worktree created
    with ``git worktree add --detach <tmp_wt> HEAD`` and always removed with
    ``git worktree remove --force <tmp_wt>`` in ``finally``. A candidate is
    eligible only if ``verify_cmd`` passes there AND its diff is non-empty
    AND ``audit_diff_integrity`` passes (no Goodhart/PRM veto). The winner
    maximises ``prm_score``; ties break to the smallest clean diff.
    ``repo_dir`` is never mutated unless ``apply=True`` applies the winner.
    """
    t0 = time.perf_counter()
    if models is None:
        models_list = list(_DEFAULT_MODELS)
    elif isinstance(models, str):
        models_list = [models]
    else:
        models_list = [str(m) for m in models]
    try:
        timeout_int = max(1, int(timeout))
    except Exception as exc:
        swallow("prm_best_of_n_timeout", exc, hot=True)
        timeout_int = 120
    git_timeout = _bounded_timeout(timeout_int)
    candidates: list[dict[str, Any]] = []

    for idx, model in enumerate(models_list):
        cand_t0 = time.perf_counter()
        wt_base = ""
        wt = ""
        candidate: dict[str, Any] = {
            "model": model,
            "model_used": model,
            "ok": False,
            "eligible": False,
            "passed": False,
            "verify_ok": False,
            "verify_rc": 1,
            "verify_tail": "",
            "verdict": "ERROR",
            "violations": [],
            "prm_score": 0.0,
            "diff": "",
            "diff_lines": 0,
            "clean_diff_lines": 0,
            "rc": 1,
            "text": "",
            "error": "",
            "ms": 0.0,
        }
        try:
            wt_base = tempfile.mkdtemp(prefix=f"prm_wt_{idx}_")
            wt = os.path.join(wt_base, "wt")
            # git worktree add --detach <tmp_wt> HEAD
            rc, out, err = _run_capture(
                ["git", "worktree", "add", "--detach", wt, "HEAD"],
                cwd=str(repo_dir),
                timeout=git_timeout,
                tag="prm_worktree_add",
            )
            if rc != 0:
                candidate["error"] = (
                    f"git worktree add failed rc={rc}: {(err or out)[-500:]}"
                )
            else:
                res = _call_run_free(str(prompt), model=model, cwd=wt, timeout=timeout_int)
                candidate["model_used"] = str(res.get("model_used") or model)
                candidate["text"] = _coerce_text(res.get("text") or res.get("stdout") or "")
                try:
                    candidate["rc"] = int(res.get("rc") or 0)
                except Exception as exc:
                    swallow("prm_candidate_rc", exc, hot=True)
                    candidate["rc"] = 1
                if res.get("error"):
                    candidate["error"] = str(res.get("error"))[:500]

                vrc, vout, verr = _run_capture(
                    ["bash", "-c", str(verify_cmd)],
                    cwd=wt,
                    timeout=timeout_int,
                    tag="prm_verify",
                )
                candidate["verify_rc"] = int(vrc)
                candidate["verify_ok"] = bool(vrc == 0)
                candidate["verify_tail"] = "\n".join(p for p in (vout, verr) if p)[-2000:]

                # Stage everything (including new files), but never let bytecode
                # artifacts (__pycache__/*.pyc, regenerated by verify_cmd itself)
                # pollute the candidate diff or trip scope checks.
                _bytecode_excludes = [
                    ":(exclude)**/__pycache__/**",
                    ":(exclude)**/*.pyc",
                    ":(exclude)**/*.pyo",
                ]
                _run_capture(
                    ["git", "add", "-A", "--", ".", *_bytecode_excludes],
                    cwd=wt,
                    timeout=git_timeout,
                    tag="prm_git_add",
                )
                drc, dout, derr = _run_capture(
                    ["git", "diff", "--cached", "HEAD", "--", ".", *_bytecode_excludes],
                    cwd=wt,
                    timeout=git_timeout,
                    tag="prm_git_diff",
                )
                if drc != 0:
                    drc, dout, derr = _run_capture(
                        ["git", "diff", "--cached", "--", ".", *_bytecode_excludes],
                        cwd=wt,
                        timeout=git_timeout,
                        tag="prm_git_diff_nohead",
                    )
                diff_text = dout if drc == 0 else ""
                if drc != 0 and derr:
                    candidate["error"] = (candidate["error"] + f" git diff rc={drc}: {derr[-300:]}").strip()
                clean_lines = _clean_diff_lines(diff_text)
                audit = audit_diff_integrity(diff_text, allowed_files=allowed_files)
                candidate["verdict"] = str(audit.get("verdict") or "ERROR")
                candidate["violations"] = list(audit.get("violations") or [])
                candidate["prm_score"] = float(audit.get("prm_score") or 0.0)
                candidate["diff"] = diff_text
                candidate["diff_lines"] = int(clean_lines)
                candidate["clean_diff_lines"] = int(clean_lines)
                eligible = bool(vrc == 0 and audit.get("ok") and diff_text.strip())
                candidate["eligible"] = eligible
                candidate["passed"] = eligible
                candidate["ok"] = eligible
        except Exception as exc:
            swallow(f"prm_candidate_{idx}", exc)
            candidate["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            # git worktree remove --force <tmp_wt> -- always, even on failure.
            if wt:
                _run_capture(
                    ["git", "worktree", "remove", "--force", wt],
                    cwd=str(repo_dir),
                    timeout=git_timeout,
                    tag="prm_worktree_remove",
                )
            if wt_base:
                try:
                    shutil.rmtree(wt_base, ignore_errors=True)
                except Exception as exc:
                    swallow("prm_worktree_cleanup", exc, hot=True)
        candidate["ms"] = round((time.perf_counter() - cand_t0) * 1000, 3)
        candidates.append(candidate)

    eligible_candidates = [c for c in candidates if c.get("eligible")]
    # Highest prm_score wins; tie-break smallest clean diff (stable order).
    eligible_candidates.sort(key=lambda c: (-float(c.get("prm_score") or 0.0), int(c.get("clean_diff_lines") or 0)))
    winner = eligible_candidates[0] if eligible_candidates else None

    applied = False
    if apply and winner is not None and str(winner.get("diff") or "").strip():
        arc, _aout, _aerr = _run_capture(
            ["git", "apply", "-"],
            cwd=str(repo_dir),
            timeout=git_timeout,
            tag="prm_apply",
            input_text=str(winner.get("diff") or ""),
        )
        applied = bool(arc == 0)

    return {
        "ok": bool(winner is not None),
        "winner_model": str(winner.get("model") or "") if winner else "",
        "winner_diff": str(winner.get("diff") or "") if winner else "",
        "winner_prm_score": float(winner.get("prm_score") or 0.0) if winner else 0.0,
        "candidates": candidates,
        "applied": bool(applied),
        "ms": _elapsed_ms(t0),
    }
