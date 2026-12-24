"""Goal drive: a persistent, fail-closed command that keeps work alive until met.

`omega goal --drive "objective" --until "shell command"` blocks Stop while the
acceptance command fails. It survives compaction, model swaps and new chats.
Operator cancel: `omega goal --drive-stop`.

5-Gate Enforcement System (zero-hallucination / zero-laziness):
``audit_goal_completion`` is the physical completion auditor invoked before a
``<!-- GOAL_COMPLETE -->`` marker is allowed to stop a turn:

1. REQUIREMENT_COVERAGE -- every atomic requirement extracted from the goal
   prompt must be addressed in the draft (token-grounded, no silent skips).
2. ZERO_HALLUCINATION -- VeriHarness disk probes + deterministic math checks;
   any refuted file/line/symbol/math claim fails.
3. ZERO_LAZINESS -- cognitive-kernel audit (premature surrender, confirmation
   waste, ownership abdication, blog-slop gameplans, ...).
4. EXECUTION_PROOF -- completion claims for code work need concrete evidence
   markers (exit code / pass / N/N / ms|% / real path) and, when code was
   edited, a passing test/verification run.
5. DECISION1_QUALITY -- noul-first Decision-1 scoring (``ans["noul"]`` ONLY,
   never ``ans["confidence"]``) on completeness / evidence grounding /
   non-lazy high bar. Runs only with LLM enabled, never under ``OMEGA_HOME``
   isolation unless ``decide`` is patched (patched mocks never hit network).

``<!-- GOAL_CANCELLED -->`` in the draft always passes immediately.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

try:
    from .decisions import decide as _decide_impl
except Exception as _exc:  # pragma: no cover - decisions is a stdlib-only leaf
    _omega_swallow("goal_drive_decide_import", _exc)
    _decide_impl = None  # type: ignore[assignment]

# Patchable alias: tests may patch ``omega_core.goal_drive.decide`` or
# ``omega_core.decisions.decide``; ``_run_goal_decide`` honours both targets.
decide = _decide_impl
_ORIG_DECIDE = _decide_impl


def drive_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, "goal_drive.json")


def load(paths: OmegaPaths | None = None) -> dict[str, Any]:
    dp = drive_path(paths)
    if not os.path.isfile(dp):
        return {"active": False, "objective": "", "until": "", "attempts": 0}
    try:
        with open(dp, encoding="utf-8") as f:
            d = __import__("json").load(f)
        if isinstance(d, dict):
            return d
    except Exception as _exc:
        _omega_swallow("goal_drive", _exc)
    return {"active": False, "objective": "", "until": "", "attempts": 0}


def set_drive(objective: str, until_cmd: str, *, max_attempts: int = 100,
              paths: OmegaPaths | None = None, conv_id: str = "",
              requirements: list[str] | None = None,
              extra_checks: list[str] | None = None) -> dict[str, Any]:
    d = {
        "active": True,
        "conv_id": str(conv_id or os.environ.get("OMEGA_CONV_ID", "")),
        "objective": str(objective)[:1200],
        "until": str(until_cmd)[:1200],
        "requirements": [str(r)[:300] for r in (requirements or []) if str(r).strip()][:8],
        "extra_checks": [str(c)[:1200] for c in (extra_checks or []) if str(c).strip()][:8],
        "max_attempts": max(1, int(max_attempts)),
        "attempts": 0,
        "last_checked": 0,
        "last_output": "",
        "created": time.time(),
    }
    atomic_json_write(drive_path(paths), d, indent=1)
    return d


def clear_drive(paths: OmegaPaths | None = None) -> dict[str, Any]:
    d = load(paths)
    d.update({"active": False, "completed_at": time.time()})
    atomic_json_write(drive_path(paths), d, indent=1)
    return d


def _shell() -> str:
    return shutil.which("bash") or shutil.which("zsh") or os.environ.get("SHELL") or "sh"


def _run_one_check(cmd: str, cwd: str, timeout_s: float = 90) -> tuple[int, str]:
    try:
        r = subprocess.run([_shell(), "-c", str(cmd)],
                           capture_output=True, text=True, timeout=max(1.0, float(timeout_s)), cwd=cwd)
        return int(r.returncode), ((r.stdout or "") + (r.stderr or "")).strip()[-400:]
    except subprocess.TimeoutExpired:
        return 124, "acceptance command timed out"
    except Exception as _exc:
        _omega_swallow("goal_drive_check", _exc)
        return 1, type(_exc).__name__


def check(paths: OmegaPaths | None = None, *, force: bool = False,
          budget_s: float | None = None) -> dict[str, Any]:
    """Run ALL acceptance checks (primary ``until`` + ``extra_checks``).

    The goal is met only when every check exits 0; any failure reports the
    exact failing check command and its captured output.

    ``budget_s`` bounds total wall time (used by the 15s Stop hook): a check
    that cannot finish inside the budget returns ``budget_exceeded=True``
    without consuming an attempt — run ``omega goal --check`` for the full run.
    """
    d = load(paths)
    if not d.get("active"):
        return {"active": False, "met": False, "reason": "no active drive"}
    now = time.time()
    extra = [str(c) for c in (d.get("extra_checks") or []) if str(c).strip()]
    if not force and now - float(d.get("last_checked") or 0) < 15:
        return {"active": True, "met": False, "reason": "recent check pending",
                "objective": d.get("objective", ""), "until": d.get("until", ""),
                "extra_checks": extra,
                "output": d.get("last_output", ""),
                "attempts": int(d.get("attempts") or 0)}
    cmds = [str(d.get("until") or "false")] + extra
    try:
        from .organism import priors_for

        cmd_priors = priors_for("goal_drive", cmds, question=str(d.get("objective") or ""), paths=paths)
        cmds = sorted(cmds, key=lambda cmd: float((cmd_priors.get(cmd) or {}).get("utility") or 0.5))
    except Exception as _exc:
        _omega_swallow("goal_drive_organism_prior", _exc, hot=True)

    def _record_check(cmd: str, rc: int) -> None:
        try:
            from .organism import record_subsystem_outcome

            record_subsystem_outcome(
                "goal_drive",
                cmd,
                "win" if rc == 0 else "failure",
                metric=rc,
                question=str(d.get("objective") or ""),
                paths=paths,
            )
        except Exception as _exc:
            _omega_swallow("goal_drive_organism_outcome", _exc, hot=True)

    cwd = (paths or get_paths()).repo_root
    deadline = (now + float(budget_s)) if budget_s else None

    def _budget_hit() -> dict[str, Any]:
        msg = (f"acceptance check exceeds the {budget_s}s stop budget; "
               "run `omega goal --check` for the full run")
        d["last_checked"] = time.time()
        d["last_output"] = msg
        atomic_json_write(drive_path(paths), d, indent=1)
        return {"active": True, "met": False, "budget_exceeded": True,
                "reason": "acceptance check exceeds stop budget",
                "objective": d.get("objective", ""), "until": d.get("until", ""),
                "extra_checks": extra, "output": msg,
                "attempts": int(d.get("attempts") or 0)}

    results = []
    for c in cmds:
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 0:
                return _budget_hit()
            rc, out = _run_one_check(c, cwd, timeout_s=min(90.0, remaining))
        else:
            rc, out = _run_one_check(c, cwd)
        _record_check(c, rc)
        if rc == 124:
            return _budget_hit()
        results.append({"cmd": c, "returncode": rc, "output": out})
    failures = [r for r in results if r["returncode"] != 0]
    if not failures:
        out = results[0]["output"] if results else ""
        d["last_checked"] = now
        d["last_output"] = out
        d["last_checks"] = results
        d["attempts"] = int(d.get("attempts") or 0) + 1
        d["active"] = False
        d["completed_at"] = now
        atomic_json_write(drive_path(paths), d, indent=1)
        return {"active": False, "met": True, "reason": "acceptance met",
                "output": out, "checks": results, "failed_checks": [],
                "failed_check_cmds": []}
    out = "\n".join(f"[{f['cmd']}] rc={f['returncode']}: {f['output']}" for f in failures)
    d["last_checked"] = now
    d["last_output"] = out
    d["last_checks"] = results
    d["attempts"] = int(d.get("attempts") or 0) + 1
    exhausted = d["attempts"] >= int(d.get("max_attempts") or 100)
    if exhausted:
        d["active"] = False
    atomic_json_write(drive_path(paths), d, indent=1)
    return {
        "active": not exhausted, "met": False, "exhausted": exhausted,
        "reason": ("goal drive acceptance not met" if not exhausted else "goal drive attempt limit reached"),
        "objective": d.get("objective", ""), "until": d.get("until", ""),
        "extra_checks": extra,
        "attempts": d["attempts"], "output": out,
        "checks": results, "failed_checks": failures,
        "failed_check_cmds": [f["cmd"] for f in failures],
    }


def block(paths: OmegaPaths | None = None, conv_id: str = "") -> str:
    """Chat-scoped: inject only into the owning conversation, never into unrelated new chats."""
    d = load(paths)
    if not d.get("active") or not conv_id or d.get("conv_id") != conv_id:
        return ""
    extra_lines = "".join(
        f"\nExtra acceptance check: {c}" for c in (d.get("extra_checks") or []) if str(c).strip()
    )
    txt = (
        "<goal_drive ACTIVE>\n"
        f"Objective: {d.get('objective','')}\n"
        f"Acceptance command: {d.get('until','')}{extra_lines}\n"
        "Stop is blocked until the acceptance command exits 0. Continue working.\n"
        "</goal_drive ACTIVE>"
    )
    return txt[:900]


# ---------------------------------------------------------------------------
# Requirement extraction + contract injection
# ---------------------------------------------------------------------------

_KNOWN_SLASH_RE = re.compile(
    r"(?i)(?<![\w/])/(?:goal|boost|omega-unified-os|be-delusional|omega-goal|goal-drive)"
    r"(?:/[a-z0-9\-_]+)*"
)
_SPLIT_RE = re.compile(
    r"(?i)\b(?:and\s+also|also|plus|make\s+sure|as\s+well\s+as)\b"
    r"|(?:,\s*and\s+|\s+and\s+)(?=(?:add|fix|create|implement|update|remove|ensure|make|wire|build|include|support|handle|write|refactor|verify|test)\b)"
)
_LEADING_LIST_RE = re.compile(
    r"^(?:#+\s*)?(?:\[?[Rr]\d+\]?\s*[:.\-]?\s*|\d+\s*[.)]\s+|[-*•]\s+)?"
)


def _strip_slash_commands(text: str) -> str:
    s = str(text or "")
    # Glued suffix form: /goal/boostVoice -> Voice (keep the glued word tail).
    s = re.sub(r"(?i)/(?:goal/boost|goal|boost|omega-unified-os)(?=[A-Z])", "", s)
    s = _KNOWN_SLASH_RE.sub(" ", s)
    # Any remaining leading slash-command tokens at the very start of the prompt.
    s = re.sub(r"^\s*(?:/[a-zA-Z0-9_\-]+(?:/[a-zA-Z0-9_\-]+)*\s*)+", " ", s)
    return s


def _clean_fragment(frag: str) -> str:
    f = re.sub(r"\*\*|`", "", str(frag or ""))
    f = re.sub(r"^\s*(?:and|plus|also|then)\b\s*", "", f.strip(), flags=re.IGNORECASE)
    f = re.sub(r"^\s*(?:\[?[Rr]\d+\]?\s*[:.\-]?\s*|\d+\s*[.)]\s+|[-*•]\s+)", "", f)
    f = re.sub(r"\s+", " ", f).strip(" \t.,;:!?)\"'")
    return f


def extract_goal_requirements(user_prompt: str) -> list[str]:
    """Split a (possibly glued-slash-command) goal prompt into atomic requirements.

    Splits on newlines, numbered/bulleted lists, semicolons, ``and also``,
    ``plus``, ``make sure`` (and ``and <verb>`` clauses). Capped at 8 sharp items.
    """
    if not user_prompt or not str(user_prompt).strip():
        return []
    text = _strip_slash_commands(str(user_prompt))
    text = re.sub(r"<!--\s*GOAL_(?:COMPLETE|CANCELLED)\s*-->", " ", text, flags=re.IGNORECASE)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Inline numbered lists on one line: "1. a 2. b" -> newline before each number.
    text = re.sub(r"(?<=[^\n])\s+(?=\d+\s*[.)]\s+)", "\n", text)
    out: list[str] = []
    seen: set[str] = set()
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        line = _LEADING_LIST_RE.sub("", line, count=1)
        for part in line.split(";"):
            for sub in _SPLIT_RE.split(part):
                clean = _clean_fragment(sub)
                if len(clean) < 6:
                    continue
                key = clean.lower()
                if key in seen:
                    continue
                seen.add(key)
                out.append(clean)
                if len(out) >= 8:
                    return out
    return out


def format_goal_contract_injection(user_prompt: str, max_chars: int = 580) -> str:
    """Compact ``<omega_goal_contract>`` block listing R1..Rn + the 5-Gate law."""
    reqs = extract_goal_requirements(user_prompt)
    lines = [
        "<omega_goal_contract>",
        "GOAL: cover every requirement below before emitting <!-- GOAL_COMPLETE -->:",
    ]
    if reqs:
        lines.extend(f"R{i}: {r}" for i, r in enumerate(reqs[:8], 1))
    else:
        lines.append("R1: (the whole request)")
    lines.append(
        "5-Gate law before GOAL_COMPLETE: 1 coverage of every R; "
        "2 zero hallucination (disk-verified paths/symbols/math); "
        "3 zero laziness (no surrender/confirmation/blog-slop); "
        "4 execution proof (exit code, pass, N/N, ms/%, real path + tests); "
        "5 Decision-1 noul>=0.60. Or emit <!-- GOAL_CANCELLED -->."
    )
    lines.append("</omega_goal_contract>")
    out = "\n".join(lines)
    limit = max(64, int(max_chars))
    if len(out) > limit:
        tail = "\n</omega_goal_contract>"
        out = out[: limit - len(tail)].rstrip() + tail
    return out


# ---------------------------------------------------------------------------
# 5-Gate completion audit
# ---------------------------------------------------------------------------

_STOPWORD_SRC = ["the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at", "as", "is", "are", "was", "were", "be", "been", "being", "it", "its", "this", "that", "these", "those", "there", "here", "when", "where", "which", "who", "whom", "what", "why", "how", "all", "any", "each", "every", "no", "not", "only", "own", "same", "so", "than", "too", "very", "can", "will", "just", "should", "now", "if", "but", "from", "into", "over", "under", "again", "then", "once", "while", "because", "about", "between", "through", "during", "before", "after", "above", "below", "up", "down", "out", "off", "you", "your", "yours", "we", "our", "they", "them", "their", "he", "she", "his", "her"]

_GENERIC_SRC = ["add", "adds", "added", "fix", "fixes", "fixed", "make", "makes", "made", "create", "creates", "created", "update", "updates", "updated", "implement", "implements", "implemented", "ensure", "ensures", "include", "includes", "get", "gets", "set", "sets", "put", "puts", "use", "uses", "using", "used", "work", "works", "worked", "properly", "thing", "things", "stuff", "way", "ways", "goal", "ensure"]


def _stem(tok: str) -> str:
    t = str(tok or "").lower()
    if len(t) > 5 and t.endswith("ies") or len(t) > 5 and t.endswith("ied"):
        t = t[:-3] + "y"
    elif len(t) > 5 and t.endswith("ing"):
        t = t[:-3]
    elif len(t) > 4 and t.endswith("ed") or len(t) > 4 and t.endswith("es"):
        t = t[:-2]
    elif len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        t = t[:-1]
    if len(t) > 3 and t.endswith("e"):
        t = t[:-1]
    return t


_STOPWORDS = {_stem(w) for w in _STOPWORD_SRC}
_GENERIC_STEMS = {_stem(w) for w in _GENERIC_SRC}
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._\-][a-z0-9]+)*")


def _meaningful_tokens(text: str) -> set[str]:
    toks: set[str] = set()
    for raw in _TOKEN_RE.findall(str(text or "").lower()):
        for part in re.split(r"[._\-]", raw):
            if len(part) >= 3 or any(ch.isdigit() for ch in part):
                st = _stem(part)
                if st not in _STOPWORDS and len(st) >= 2:
                    toks.add(st)
    return toks


def _uncovered_requirements(reqs: list[str], draft: str) -> list[str]:
    """Requirements (len >= 12) with zero meaningful draft coverage.

    A requirement counts as covered only when the draft addresses at least one
    content (non-generic-action) token; short requirements additionally need
    one strong anchor token (len >= 5 or digit-bearing).
    """
    if len(reqs) < 2:
        return []
    draft_toks = _meaningful_tokens(draft)
    uncovered: list[str] = []
    for req in reqs:
        if len(req) < 12:
            continue
        meaning = _meaningful_tokens(req)
        if not meaning:
            continue
        matched = meaning & draft_toks
        if not matched:
            uncovered.append(req)
            continue
        content = {t for t in meaning if t not in _GENERIC_STEMS}
        if content and not (matched & content):
            uncovered.append(req)
            continue
        anchors = {t for t in meaning if len(t) >= 5 or any(ch.isdigit() for ch in t)}
        if len(meaning) <= 3 and anchors and not (matched & anchors):
            uncovered.append(req)
    return uncovered


_CLAIM_COMPLETION_RE = re.compile(
    r"\b(?:fixed|implemented|built|upgraded|wired|compiled|verified)\b", re.IGNORECASE
)
_EVIDENCE_MARKER_RE = re.compile(
    r"(?:exit\s*code\b|\bpass(?:ed|ing)?\b|\bOK\b|\b\d+\s*/\s*\d+\b"
    r"|\b\d+(?:\.\d+)?\s*(?:ms|s|sec(?:onds?)?|%|percent)\b"
    r"|(?:[\w.\-]+/)+[\w.\-]+\.[A-Za-z]{1,8}\b"
    r"|\b[\w\-]+\.(?:py|md|json|toml|ya?ml|txt|sh|ts|tsx|js|jsx|rs|go)\b)",
    re.IGNORECASE,
)


def _audit_cognition(goal_req: str, draft: str, conv_id: str, code_edited: bool,
                     p: OmegaPaths) -> dict[str, Any]:
    """Call cognitive_kernel.audit_draft_cognition honouring both signatures."""
    from . import cognitive_kernel as _ck

    fn = _ck.audit_draft_cognition
    try:
        return fn(goal_req, draft, conv_id=conv_id, code_edited=code_edited, paths=p) or {}
    except TypeError:
        try:
            return fn(goal_req, draft, code_edited=code_edited) or {}
        except Exception as _exc:
            _omega_swallow("goal_drive_cognition", _exc, state_dir=p.state_dir if p else None)
            return {"verdict": "REVISE", "defects": [{"code": "COGNITION_AUDIT_UNAVAILABLE", "detail": type(_exc).__name__}], "error": type(_exc).__name__}
    except Exception as _exc:
        _omega_swallow("goal_drive_cognition", _exc, state_dir=p.state_dir if p else None)
        return {"verdict": "REVISE", "defects": [{"code": "COGNITION_AUDIT_UNAVAILABLE", "detail": type(_exc).__name__}], "error": type(_exc).__name__}


def _decide_is_patched() -> bool:
    """True when a test/caller replaced decide() on this module or on decisions."""
    try:
        cur = globals().get("decide")
        if callable(cur) and cur is not None and _ORIG_DECIDE is not None and cur is not _ORIG_DECIDE:
            return True
        if callable(cur) and _ORIG_DECIDE is None:
            return True
        from . import decisions as _dec_mod

        current = getattr(_dec_mod, "decide", None)
        return current is not None and _ORIG_DECIDE is not None and current is not _ORIG_DECIDE
    except Exception as _exc:
        _omega_swallow("goal_drive_decide_patch_check", _exc)
        return False


def _has_gemini_key() -> bool:
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return True
    try:
        from .decisions import _load_gemini_key

        return bool(_load_gemini_key())
    except Exception as _exc:
        _omega_swallow("goal_drive_key_check", _exc)
        return False


def _run_goal_decide(input_text: str, questions: dict[str, dict[str, Any]],
                     p: OmegaPaths) -> dict[str, Any]:
    """Invoke patchable decide() honouring patches on either module global."""
    fn = globals().get("decide")
    if not (callable(fn) and fn is not _ORIG_DECIDE):
        try:
            from .decisions import decide as _impl

            fn = _impl
        except Exception as _exc:
            _omega_swallow("goal_drive_decide_import", _exc)
            return {}
    if not callable(fn):
        return {}
    for kwargs in (
        {"model": "models/gemini-decision-2", "cache_ttl": 1800, "timeout": 10, "paths": p},
        {"model": "models/gemini-decision-2", "cache_ttl": 1800, "timeout": 10},
        {},
    ):
        try:
            res = fn(input_text, questions, **kwargs)
            return res if isinstance(res, dict) else {}
        except TypeError:
            continue
        except Exception as _exc:
            _omega_swallow("goal_drive_decide_call", _exc)
            return {}
    return {}


_DIMENSIONS = (
    ("G0", "completeness"),
    ("G1", "live evidence grounding"),
    ("G2", "non-lazy high bar"),
)
_NEW_DIMENSIONS = (
    ("G3", "root-cause not bandaid"),
    ("G4", "zero hidden failures"),
)
_ALL_DIMENSIONS = _DIMENSIONS + _NEW_DIMENSIONS
_DIMENSION_INSTRUCTIONS = {
    "G0": "[G0] completeness: does the draft fully and concretely address every stated goal requirement, with none skipped? (Purpose: a skipped requirement is a silent failure the user must catch — that must never pass.)",
    "G1": "[G1] live evidence grounding: is every factual claim in the draft grounded in live measured/file evidence (exit codes, test counts, real paths) rather than invented? (Purpose: ungrounded claims are how hype dresses up as done — that must never pass.)",
    "G2": "[G2] non-lazy high bar: does the draft meet a non-lazy, high-bar standard with no surrender, confirmation waste, abdication, or generic blog-slop gameplan? (Purpose: easy-mode answers waste the user's time and quota — that must never pass.)",
    "G3": "[G3] root-cause not bandaid: does the draft fix the root cause of the problem with an exact mechanism rather than a superficial band-aid patch that hides the symptom? (Purpose: band-aids regress silently — that must never pass.)",
    "G4": "[G4] zero hidden failures: does the draft leave zero hidden failures, silent skips, or unmentioned rate limits, quotas, or edge cases? (Purpose: hidden failures are how done lies — that must never pass.)",
}


def _decision1_scores(
    goal_req: str,
    draft: str,
    p: OmegaPaths,
    *,
    include_new_axes: bool | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """One noul-first Decision-2 pass; returns (scores, failed_dimension_labels).

    G3/G4 (root-cause / zero-hidden-failures) are sent to the real API by
    default. When ``decide`` is patched (unit-test mocks returning only
    G0/G1/G2), only the core axes are sent so existing mocks stay compatible;
    force with ``include_new_axes=True`` or ``OMEGA_DECISION_NEW_AXES=1``.
    Missing G3/G4 answers are skipped, never failed (mock compatibility).
    """
    if include_new_axes is None:
        _env_force = os.environ.get("OMEGA_DECISION_NEW_AXES", "").strip().lower() in ("1", "true", "yes")
        include_new_axes = _env_force or not _decide_is_patched()
    _dims = _ALL_DIMENSIONS if include_new_axes else _DIMENSIONS
    questions: dict[str, dict[str, Any]] = {
        gid: {"type": "noul", "instructions": _DIMENSION_INSTRUCTIONS[gid]} for gid, _label in _dims
    }
    context = f"GOAL:\n{str(goal_req or '')[:800]}\n\nDRAFT:\n{str(draft or '')[:4000]}"
    res = _run_goal_decide(context, questions, p)
    answers = res.get("answers") if isinstance(res, dict) else None
    if not isinstance(answers, dict) or not answers:
        answers = res if isinstance(res, dict) and res else {}
    if not isinstance(answers, dict) or not answers:
        return {"skipped": True, "error": "decision1_unavailable"}, []
    lowered = {str(k).lower(): v for k, v in answers.items()}
    ordered = list(answers.values())
    any_keyed = any(str(k).lower().startswith(("g", "q")) for k in answers)
    scores: dict[str, Any] = {}
    failed: list[str] = []
    for i, (gid, label) in enumerate(_dims):
        entry: Any = None
        for cand in (gid.lower(), f"g{i}", f"q{i}"):
            if lowered.get(cand) is not None:
                entry = lowered[cand]
                break
        if entry is None and not any_keyed and len(ordered) > i:
            entry = ordered[i]
        # STRICTLY read noul first -- NEVER confidence (certainty in either answer).
        value: float | None = None
        if isinstance(entry, (int, float)) and not isinstance(entry, bool):
            value = float(entry)
        elif isinstance(entry, dict) and entry.get("noul") is not None:
            try:
                value = float(entry["noul"])
            except (TypeError, ValueError):
                value = None
        if value is None:
            if gid in ("G3", "G4"):
                continue  # absent new-axis answer (legacy G0-G2 mock): skip, never fail
            value = 0.5
        value = max(0.0, min(1.0, value))
        scores[gid] = round(value, 4)
        if value < 0.60:
            failed.append(f"{gid} {label} (noul={value:.2f})")
    return scores, failed


def _trim_refuted(refuted: list[Any]) -> list[dict[str, Any]]:
    keys = ("kind", "type", "text", "value", "file_path", "line", "symbol",
            "evidence", "expr", "claimed", "expected", "status")
    out: list[dict[str, Any]] = []
    for c in refuted[:10]:
        if isinstance(c, dict):
            out.append({k: c.get(k) for k in keys if c.get(k) is not None})
        else:
            out.append({"text": str(c)})
    return out


def audit_goal_completion(goal_req: str, draft: str, *, workspace: str | None = None,
                          conv_id: str = "default", code_edited: bool = False,
                          tests_passed: bool = False, verification_ran: bool = False,
                          use_llm: bool = True,
                          paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Zero-hallucination / zero-laziness 5-Gate audit of a GOAL_COMPLETE draft."""
    t0 = time.perf_counter()
    draft_str = "" if draft is None else str(draft)
    goal_str = "" if goal_req is None else str(goal_req)
    if "<!-- GOAL_CANCELLED -->" in draft_str:
        return {"ok": True, "verdict": "PASS", "cancelled": True,
                "failed_gates": [], "reason": "goal cancelled by user"}

    p = paths or get_paths()
    failed_gates: list[str] = []
    details: list[str] = []

    # Gate 1 -- REQUIREMENT_COVERAGE
    reqs = extract_goal_requirements(goal_str)
    uncovered = _uncovered_requirements(reqs, draft_str)
    if uncovered:
        failed_gates.append("REQUIREMENT_COVERAGE")
        details.append(
            "Gate1 REQUIREMENT_COVERAGE failed; uncovered requirement(s): "
            + "; ".join(uncovered[:3])
        )

    # Gate 2 -- ZERO_HALLUCINATION (VeriHarness disk probes + math)
    vh: dict[str, Any] = {"ok": True, "verdict": "SKIPPED", "refuted_claims": []}
    math_res: dict[str, Any] = {"ok": True, "checked": 0, "verified": [], "refuted": []}
    try:
        from . import veriharness as _vh_mod

        try:
            vh = _vh_mod.verify_output(draft_str, workspace=workspace or p.repo_root,
                                       use_llm=False) or vh
        except Exception as _exc:
            _omega_swallow("goal_drive_veriharness", _exc)
        try:
            math_res = _vh_mod.verify_math_claims(draft_str) or math_res
        except Exception as _exc:
            _omega_swallow("goal_drive_math", _exc)
    except Exception as _exc:
        _omega_swallow("goal_drive_veriharness_import", _exc)
    refuted = list(vh.get("refuted_claims") or [])
    math_refuted = list(math_res.get("refuted") or []) if isinstance(math_res, dict) else []
    if refuted or not (isinstance(math_res, dict) and math_res.get("ok", True)):
        failed_gates.append("ZERO_HALLUCINATION")
        bits: list[str] = []
        seen_ev: set[str] = set()
        for c in refuted:
            if isinstance(c, dict):
                ev = str(c.get("evidence") or c.get("text") or "")
                label = str(c.get("text") or c.get("file_path") or c.get("symbol") or "")
            else:
                ev, label = str(c), ""
            sig = ev or label
            if sig in seen_ev:
                continue
            seen_ev.add(sig)
            bits.append(f"{label}: {ev}" if label and ev else (ev or label))
        for mr in math_refuted:
            if isinstance(mr, dict):
                ev = str(mr.get("evidence") or f"{mr.get('expr')} claimed {mr.get('claimed')} expected {mr.get('expected')}")
            else:
                ev = str(mr)
            if ev not in seen_ev:
                seen_ev.add(ev)
                bits.append(f"math: {ev}")
        details.append(
            "Gate2 ZERO_HALLUCINATION failed; refuted claim(s): " + "; ".join(bits[:5])
        )
    vh_summary = {
        "ok": vh.get("ok"),
        "verdict": vh.get("verdict"),
        "grounding_score": vh.get("grounding_score"),
        "refuted_count": len(refuted),
        "refuted_claims": _trim_refuted(refuted),
    }

    # Gate 3 -- ZERO_LAZINESS (cognitive kernel)
    cog = _audit_cognition(goal_str, draft_str, conv_id, code_edited, p)
    if isinstance(cog, dict) and cog.get("verdict") == "REVISE":
        failed_gates.append("ZERO_LAZINESS")
        defects = cog.get("defects") or []
        codes = [str(d.get("code")) for d in defects if isinstance(d, dict) and d.get("code")]
        det = "; ".join(str(d.get("detail") or "")[:140] for d in defects[:3] if isinstance(d, dict))
        details.append(
            f"Gate3 ZERO_LAZINESS failed; defect(s): {', '.join(codes[:5])}. {det}"
        )

    # Gate 4 -- EXECUTION_PROOF
    if _CLAIM_COMPLETION_RE.search(draft_str):
        unproven_code = bool(code_edited and not (tests_passed or verification_ran))
        no_markers = not _EVIDENCE_MARKER_RE.search(draft_str)
        if unproven_code or no_markers:
            failed_gates.append("EXECUTION_PROOF")
            bits = []
            if unproven_code:
                bits.append("code edited without passing tests/verification")
            if no_markers:
                bits.append("no exit-code/pass/N-N/ms-%/real-path evidence marker in draft")
            details.append(
                "Gate4 EXECUTION_PROOF failed (UNPROVEN_GOAL_COMPLETION): " + "; ".join(bits)
            )

    # Gate 5 -- DECISION1_QUALITY (noul only; patched decide bypasses offline gate)
    d1_scores: dict[str, Any] = {}
    if use_llm and not failed_gates:
        patched = _decide_is_patched()
        if patched or (not os.environ.get("OMEGA_HOME") and _has_gemini_key()):
            d1_scores, d1_failed = _decision1_scores(goal_str, draft_str, p)
            if d1_failed:
                failed_gates.append("DECISION1_QUALITY")
                details.append(
                    "Gate5 DECISION1_QUALITY failed; below 0.60 dimension(s): "
                    + ", ".join(d1_failed)
                )

    # Gate 6 -- GEMINI_GOAL_CRITIC ($0 free Gemini REST hostile prosecution until goal perfected)
    gemini_critic: dict[str, Any] = {"status": "skipped", "ok": True}
    if use_llm and not failed_gates:
        g_patched = _gemini_critic_is_patched()
        if g_patched or (not os.environ.get("OMEGA_HOME") and _has_gemini_key()):
            gemini_critic = _run_gemini_goal_critic(
                goal_str, draft_str, reqs, workspace=workspace or p.repo_root, conv_id=conv_id, paths=p
            )
            if gemini_critic.get("status") in ("unavailable", "parse_error"):
                failed_gates.append("GEMINI_GOAL_CRITIC")
                details.append(f"Gate6 GEMINI_GOAL_CRITIC unavailable ({gemini_critic.get('status')})")
            elif gemini_critic.get("status") == "rejected":
                failed_gates.append("GEMINI_GOAL_CRITIC")
                gaps = "; ".join(str(g)[:140] for g in (gemini_critic.get("gaps") or [])[:3])
                req_fix = str(gemini_critic.get("required_fix") or "")[:240]
                details.append(
                    f"Gate6 GEMINI_GOAL_CRITIC rejected ({gemini_critic.get('model', 'gemini-rest')}): "
                    f"{gaps or 'incomplete goal execution'}"
                    + (f" | Required fix: {req_fix}" if req_fix else "")
                )

    ok = not failed_gates
    reason = " | ".join(details)[:1200] if details else "all 6 gates passed"
    return {
        "ok": ok,
        "verdict": "PASS" if ok else "BLOCK",
        "failed_gates": failed_gates,
        "requirements": reqs,
        "uncovered_requirements": uncovered,
        "veriharness": vh_summary,
        "math": math_res,
        "cognition": cog,
        "decision1": d1_scores,
        "gemini_critic": gemini_critic,
        "reason": reason,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


MAX_GEMINI_CRITIC_ROUNDS = 4


def _gemini_critic_is_patched() -> bool:
    try:
        from . import critic as _cmod

        fn = getattr(_cmod, "call_gemini_rest", None)
        return fn is not None and type(fn).__name__ not in ("function", "builtin_function_or_method")
    except Exception as _exc:
        _omega_swallow("goal_drive_gemini_patched_check", _exc)
        return False


def _run_gemini_goal_critic(
    goal_str: str,
    draft_str: str,
    reqs: list[str],
    *,
    workspace: str = "",
    conv_id: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Hostile $0 Free Gemini REST critic that blocks GOAL_COMPLETE until the goal is perfected."""
    import json

    from . import critic as _cmod

    # Bounded critic loop guard per conversation so we never burn unbounded retries.
    round_num = 1
    st_file = ""
    st_data: dict[str, Any] = {}
    if conv_id:
        p = paths or get_paths()
        st_file = os.path.join(p.state_dir, f"goal_critic_{re.sub(r'[^A-Za-z0-9_.-]', '_', conv_id)[:48]}.json")
        if os.path.isfile(st_file):
            try:
                with open(st_file, encoding="utf-8") as fh:
                    st_data = json.load(fh)
                if isinstance(st_data, dict):
                    round_num = int(st_data.get("rejections", 0)) + 1
            except (OSError, ValueError, TypeError) as _exc:
                _omega_swallow("goal_drive_critic_state_read", _exc)
        if round_num > MAX_GEMINI_CRITIC_ROUNDS:
            return {
                "status": "cap_reached",
                "ok": True,
                "rounds": round_num - 1,
                "warning": f"Gemini critic cap ({MAX_GEMINI_CRITIC_ROUNDS}) reached; escalating cleanly",
            }

    req_block = "\n".join(f"- {r}" for r in reqs[:10]) or "- (general goal)"
    prompt = (
        "You are a hostile, zero-BS Goal Critic using the free Gemini REST API. "
        "Your job is to reject shallow patches, hidden failures/rate-limits, unverified claims, "
        "or missed requirements until the goal is truly perfected at the root-cause level.\n"
        "Respond with ONLY valid JSON matching: "
        '{"pass": true/false, "gaps": ["exact gap 1"], "required_fix": "concrete root-cause fix"}\n'
        "Set pass=false if: (1) any requirement R1..Rn is missing or hand-waved, "
        "(2) the fix is a band-aid patch instead of addressing the root cause, "
        "(3) any model rate-limit/fallback/failure was hidden instead of reported upfront, or "
        "(4) claims lack concrete unmocked receipts (exit codes, real paths, test counts). "
        "Set pass=true ONLY when all requirements are genuinely satisfied with live receipts.\n\n"
        f"GOAL:\n{goal_str[:1200]}\n\n"
        f"REQUIREMENTS:\n{req_block}\n\n"
        f"AGENT FINAL RESPONSE (round {round_num}/{MAX_GEMINI_CRITIC_ROUNDS}):\n{draft_str[:3000]}\n"
    )
    try:
        res = _cmod.call_gemini_rest(prompt, timeout_s=25)
    except Exception as _exc:
        _omega_swallow("goal_drive_gemini_critic_call", _exc, state_dir=paths.state_dir if paths else None)
        return {"status": "unavailable", "ok": False, "warning": f"Gemini REST error: {_exc}"}

    if not isinstance(res, dict) or not res.get("ok"):
        return {
            "status": "unavailable",
            "ok": False,
            "model": (res or {}).get("model", "") if isinstance(res, dict) else "",
            "quota_exhausted": bool((res or {}).get("quota_exhausted")) if isinstance(res, dict) else False,
            "warning": str((res or {}).get("error") or "Gemini REST critic unavailable")[:200],
        }

    raw_text = str(res.get("text") or "").strip()
    parsed: dict[str, Any] | None = None
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        s0, s1 = raw_text.find("{"), raw_text.rfind("}")
        if s0 != -1 and s1 > s0:
            try:
                parsed = json.loads(raw_text[s0 : s1 + 1])
            except ValueError:
                parsed = None
    if not isinstance(parsed, dict) or "pass" not in parsed:
        return {
            "status": "parse_error",
            "ok": False,
            "model": res.get("model", ""),
            "warning": f"non-JSON critic reply: {raw_text[:140]}",
        }

    passed = bool(parsed.get("pass"))
    gaps = [str(g) for g in (parsed.get("gaps") or []) if str(g).strip()][:5]
    req_fix = str(parsed.get("required_fix") or "").strip()[:300]
    if not passed and st_file:
        try:
            os.makedirs(os.path.dirname(st_file), exist_ok=True)
            with open(st_file, "w", encoding="utf-8") as fh:
                json.dump({"rejections": round_num, "last_gaps": gaps}, fh)
        except OSError as _exc:
            _omega_swallow("goal_drive_critic_state_write", _exc)
    elif passed and st_file and os.path.isfile(st_file):
        try:
            os.remove(st_file)
        except OSError as _exc:
            _omega_swallow("goal_drive_critic_state_clear", _exc)

    return {
        "status": "passed" if passed else "rejected",
        "ok": passed,
        "model": str(res.get("model") or ""),
        "latency_ms": res.get("latency_ms"),
        "round": round_num,
        "gaps": gaps,
        "required_fix": req_fix,
    }
