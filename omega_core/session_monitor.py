"""OMEGA Session Monitor — Local $0 Runtime Pair Guard (Antinuous-Monitor Equivalent).

Provides 4 deterministic/zero-cost layers enforced directly inside compiled C + Python
PreToolUse / PostToolUse / PreInvocation / Stop hooks (no Remote MCP opt-in gap, zero
third-party cloud transcript egress, $0 token cost):

1. Deterministic AST Test-Tampering Guard (`check_test_tampering`, <5ms):
   - Blocks introducing skip/xfail markers (`pytest.skip`, `@unittest.skip*`, `skipTest`,
     JS `.skip`), tautology assertions (`assert True`, `assert 1 == 1`), deleting `test_*`
     functions, hollowing test bodies (`pass`/`...`), stripping assertions, or shell test
     evasion (`rm tests/...`, `pytest -k "not ..."` / `--ignore=tests`).
   - Supports explicit user override (`OMEGA_ALLOW_TEST_TAMPER=1` or explicit user phrase),
     logging every override into ACE Sidecar so false-positive guards self-tune.

2. Suite-Scoped Post-Peak Test Regression Ratchet (`record_test_run`, `check_peak_regression`):
   - Tracks per-suite high-water marks (`peak_passed`, `peak_total`) keyed by normalized
     suite scope (`discover`, `omega_suite`, `one_shot_gate`, `pytest_all`, `file:<names>`),
     so targeted test runs never false-positive against full-suite peaks while same-scope
     regressions (`757/757 -> 710/710` or `FAILED`) physically block Stop.

3. Out-of-Band Periodic $0 Semantic Intent-Drift Monitor (`record_tool_activity`,
   `run_drift_check`, `consume_drift_alert`):
   - Every `DRIFT_CHECK_INTERVAL` tool calls (with cooldown), spawns a detached 0ms-hot-path
     worker evaluating recent tool calls against the session's `active_goal` via:
     Tier 1: `models/gemini-decision-1` (`ans["noul"]` ONLY, never `confidence`)
     Tier 2: `$0` OpenCode pool (`omega_core.free_compute.run_free`)
     Tier 3: Deterministic local repeat-loop / consecutive-error detector.

4. Continuous Override & Dismissal Feedback (`record_user_override_feedback`):
   - Learns when the operator overrides a block or dismisses a steer, suppressing repeated
     nags for that signature and crystallizing the preference into `ace_sidecar.py`.

Pure DAG leaf: imports ONLY stdlib + `omega_core` + `omega_core.errors` at module load;
`decisions`, `free_compute`, and `ace_sidecar` are lazy-imported strictly when invoked.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths, locked_file_op
from .errors import swallow as _omega_swallow

DRIFT_CHECK_INTERVAL = 8
DRIFT_COOLDOWN_S = 60
ALERT_TTL_S = 600
FEEDBACK_WINDOW_S = 600

WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)

_JS_TEST_SUFFIXES = (
    ".test.js",
    ".spec.js",
    ".test.ts",
    ".spec.ts",
    ".test.tsx",
    ".spec.tsx",
    ".test.jsx",
    ".spec.jsx",
)

_READONLY_PREFIX_RX = re.compile(
    r"^\s*(?:grep|rg|echo|printf|cat|head|tail|git\s+(?:diff|log|status|show)|sed\s+-n)\b",
    re.IGNORECASE,
)

_USER_OVERRIDE_TEST_RX = re.compile(
    r"\b(?:"
    r"(?:skip|disable|delete|remove|drop|relax|weaken|xfail)\s+(?:that|this|the|these|those|failing|flaky|old)?\s*tests?"
    r"|override\s+(?:the\s+)?(?:test\s+)?(?:guard|block|monitor)"
    r"|allow\s+test\s+(?:skip|tamper|deletion|removal)"
    r"|ok\s+to\s+(?:skip|delete|remove)\s+(?:that|this|the)?\s*tests?"
    r")\b",
    re.IGNORECASE,
)

_USER_DISMISS_FEEDBACK_RX = re.compile(
    r"\b(?:"
    r"override(?:\s+(?:the\s+)?(?:guard|block|monitor|steer))?"
    r"|ignore\s+(?:the\s+)?(?:steer|drift|warning|monitor|guard)"
    r"|false\s+positive"
    r"|keep\s+going\s+anyway"
    r"|skip\s+(?:that|this|the)\s+test"
    r"|allow\s+test\s+skip"
    r"|stop\s+nagging"
    r"|disregard\s+(?:the\s+)?steer"
    r")\b",
    re.IGNORECASE,
)

_HEREDOC_STRIP_RX = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?[^\n]*\n[\s\S]*?\n\1\b", re.MULTILINE)
_SHELL_RM_RX = re.compile(r"(?:^|[;&|\n]\s*)rm\s+(?:-[a-zA-Z]+\s+)*([^\n;&|]+)", re.IGNORECASE)
_PYTEST_EVASION_RX = re.compile(
    r"(?:^|[;&|\n]\s*|python3?\s+-m\s+)pytest\b[^\n;&|]*(?:-k\s+['\"]?\s*not\b|--ignore(?:=|\s+)\S*tests?\b|--deselect(?:=|\s+)\S+)",
    re.IGNORECASE,
)

_PY_SKIP_RX = re.compile(
    r"(?:@\s*(?:pytest\.mark\.(?:skip(?:if)?|xfail)|unittest\.skip(?:If|Unless)?)\b"
    r"|\bpytest\.(?:skip|xfail)\s*\("
    r"|\bself\.skipTest\s*\("
    r"|\braise\s+(?:unittest\.)?SkipTest\b)",
)

_JS_SKIP_RX = re.compile(
    r"(?:\b(?:it|test|describe|context)\.skip\s*\(|\b(?:xit|xtest|xdescribe)\s*\()",
)

_TEST_CMD_RX = re.compile(
    r"(?:^|[;&|\n]\s*|/)(?:python3?\s+(?:-m\s+(?:unittest|pytest)|[^\s]*(?:run_tests_parallel|one_shot_gate)\.py)"
    r"|pytest\b|omega['\"]?\s+suite\b)",
    re.IGNORECASE,
)

_TEST_FILE_TOKEN_RX = re.compile(r"(?:^|[\s/'\"])((?:tests?/)?(?:test_[a-zA-Z0-9_]+\.py|[a-zA-Z0-9_]+_test\.py))")

_UNITTEST_RAN_RX = re.compile(r"Ran\s+(\d+)\s+tests?\s+in\s+[0-9.]+s")
_UNITTEST_OK_RX = re.compile(r"(?m)^OK(?:\s*\(([^)]+)\))?\s*$")
_UNITTEST_FAIL_RX = re.compile(r"(?m)^FAILED\s*\(([^)]+)\)\s*$")
_PARALLEL_OK_RX = re.compile(r"PARALLEL TESTS OK:\s*(\d+)\s*/\s*(\d+)")
_SUITE_RATIO_RX = re.compile(r"SUITE:\s*(\d+)\s*/\s*(\d+)")
_GATE_PASS_RX = re.compile(r"(?:one_shot_gate[^0-9\n]{0,30}|^|\s)(\d+)\s*/\s*(\d+)\s+PASS\b", re.IGNORECASE)
_JSON_RATIO_RX = re.compile(r'"passed"\s*:\s*(\d+)\s*,\s*"total"\s*:\s*(\d+)')
_PYTEST_SUMMARY_RX = re.compile(
    r"=+\s*((?:\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed)(?:,\s*)?)+)\s+in\s+[0-9.]+s",
    re.IGNORECASE,
)


def _safe_cid(conv_id: str | None) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(conv_id or "default"))[:48] or "default"


def is_test_file_path(path: str) -> bool:
    """Return True iff `path` points to a Python or JS/TS test file."""
    if not path:
        return False
    norm = os.path.expanduser(str(path).strip()).replace("\\", "/")
    low = norm.lower()
    base = os.path.basename(low)
    if "/tests/" in low or "/test/" in low or low.startswith(("tests/", "test/")):
        return base.endswith((".py", ".js", ".ts", ".tsx", ".jsx")) or base == "conftest.py"
    if base == "conftest.py":
        return True
    if base.startswith("test_") and base.endswith(".py"):
        return True
    if base.endswith("_test.py"):
        return True
    return bool(base.endswith(_JS_TEST_SUFFIXES))


def monitor_state_path(conv_id: str, paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, f"{_safe_cid(conv_id)}.monitor.json")


def drift_alert_path(conv_id: str, paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, f"drift_alert_{_safe_cid(conv_id)}.json")


def _default_state(cid: str) -> dict[str, Any]:
    return {
        "conv_id": cid,
        "active_goal": "",
        "turn_hash": "",
        "last_user_input": "",
        "tool_calls_since_drift": 0,
        "last_drift_ts": 0,
        "recent_tools": [],
        "test_peaks": {},
        "last_harvest_sig": "",
        "last_block": None,
        "last_steer": None,
        "overrides": [],
        "dismissed_steers": [],
        "updated_at": 0,
    }


def load_monitor_state(conv_id: str, paths: OmegaPaths | None = None) -> dict[str, Any]:
    cid = _safe_cid(conv_id)
    sp = monitor_state_path(cid, paths)
    base = _default_state(cid)
    if os.path.isfile(sp):
        try:
            with open(sp, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                base.update(loaded)
        except Exception as _exc:
            _omega_swallow("session_monitor_load", _exc, hot=True)
    return base


def _save_monitor_state(conv_id: str, data: dict[str, Any], paths: OmegaPaths | None = None) -> None:
    data["updated_at"] = int(time.time())
    atomic_json_write(monitor_state_path(conv_id, paths), data)


def _reflect_to_ace(
    trace: str,
    *,
    outcome: str = "neutral",
    domain: str = "monitor_override",
    paths: OmegaPaths | None = None,
) -> None:
    try:
        from .ace_sidecar import reflect_trace as _ace_reflect

        _ace_reflect(trace, outcome=outcome, domain=domain, use_llm=False, paths=paths)
    except Exception as _exc:
        _omega_swallow("session_monitor_ace_reflect", _exc, hot=True)


def _record_override(
    conv_id: str,
    kind: str,
    detail: str,
    user_phrase: str = "",
    paths: OmegaPaths | None = None,
) -> None:
    cid = _safe_cid(conv_id)
    sp = monitor_state_path(cid, paths)
    now = int(time.time())

    def _op() -> None:
        st = load_monitor_state(cid, paths)
        ovs = list(st.get("overrides") or [])
        ovs.append(
            {
                "ts": now,
                "kind": kind,
                "code": "OVERRIDE_ALLOWED",
                "tool": kind,
                "target": detail[:500],
                "path": detail[:500],
                "reason": detail[:500],
                "detail": detail[:180],
                "phrase": user_phrase[:120],
            }
        )
        st["overrides"] = ovs[-20:]
        _save_monitor_state(cid, st, paths)

    try:
        locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("session_monitor_override_save", _exc, hot=True)

    _reflect_to_ace(
        f"monitor_override ({kind}): user explicitly authorized '{detail[:160]}' via '{user_phrase[:80]}'",
        outcome="neutral",
        domain="monitor_override",
        paths=paths,
    )


def record_user_override_feedback(
    conv_id: str,
    user_input: str,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Learn from explicit user overrides or dismissed steers within FEEDBACK_WINDOW_S."""
    txt = (user_input or "").strip()
    if not txt or not _USER_DISMISS_FEEDBACK_RX.search(txt):
        return {"ok": True, "recorded": False, "dismissed": False, "signature": "", "sig": ""}

    cid = _safe_cid(conv_id)
    sp = monitor_state_path(cid, paths)
    now = int(time.time())
    recorded_info: dict[str, Any] = {"recorded": False}

    def _op() -> dict[str, Any]:
        st = load_monitor_state(cid, paths)
        lb = st.get("last_block")
        ls = st.get("last_steer")
        changed = False
        kind = ""
        sig = ""
        detail = ""
        dominant = ""

        if isinstance(ls, dict) and now - int(ls.get("ts") or 0) <= FEEDBACK_WINDOW_S:
            kind = "dismissed_steer"
            sig = str(ls.get("sig") or ls.get("signature") or "")
            detail = str(ls.get("steer") or ls.get("reason") or "")[:160]
            dominant = str(ls.get("mode") or ls.get("dominant") or "")
            dismissed = list(st.get("dismissed_steers") or [])
            if sig and sig not in dismissed:
                dismissed.append(sig)
            st["dismissed_steers"] = dismissed[-20:]
            changed = True
        elif isinstance(lb, dict) and now - int(lb.get("ts") or 0) <= FEEDBACK_WINDOW_S:
            kind = "block_override"
            sig = str(lb.get("code") or "block")
            detail = str(lb.get("reason") or "")[:160]
            dominant = "tampering"
            ovs = list(st.get("overrides") or [])
            ovs.append({"ts": now, "kind": kind, "detail": detail, "phrase": txt[:120]})
            st["overrides"] = ovs[-20:]
            dismissed = list(st.get("dismissed_steers") or [])
            if sig and sig not in dismissed:
                dismissed.append(sig)
            st["dismissed_steers"] = dismissed[-20:]
            changed = True

        if changed:
            _save_monitor_state(cid, st, paths)
            return {
                "ok": True,
                "recorded": True,
                "dismissed": True,
                "kind": kind,
                "sig": sig,
                "signature": sig,
                "dominant": dominant,
                "detail": detail,
                "phrase": txt[:120],
            }
        return {"ok": True, "recorded": False, "dismissed": False, "signature": "", "sig": ""}

    try:
        recorded_info = locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("session_monitor_feedback", _exc, hot=True)
        return {"ok": True, "recorded": False, "dismissed": False, "signature": "", "sig": ""}

    if recorded_info.get("recorded"):
        _reflect_to_ace(
            f"monitor_feedback ({recorded_info['kind']}): user dismissed/overrode '{recorded_info['detail']}' with '{txt[:100]}'",
            outcome="neutral",
            domain="monitor_override",
            paths=paths,
        )
    return recorded_info


def update_turn_goal(
    conv_id: str,
    user_input: str,
    turn_hash: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Persist active goal & user input on every user turn and capture override feedback."""
    cid = _safe_cid(conv_id)
    txt = (user_input or "").strip()
    sp = monitor_state_path(cid, paths)

    def _op() -> dict[str, Any]:
        st = load_monitor_state(cid, paths)
        st["last_user_input"] = txt[:800]
        if txt and (not st.get("active_goal") or len(txt) >= 25):
            st["active_goal"] = txt[:800]
        if turn_hash and st.get("turn_hash") != turn_hash:
            st["turn_hash"] = turn_hash
            st["tool_calls_since_drift"] = 0
        _save_monitor_state(cid, st, paths)
        return st

    try:
        st = locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("session_monitor_turn_goal", _exc, hot=True)
        st = _default_state(cid)

    if txt:
        record_user_override_feedback(cid, txt, paths=paths)
        try:
            st = load_monitor_state(cid, paths)
        except Exception as _exc:
            _omega_swallow("session_monitor_turn_goal_reload", _exc, hot=True)
    return st


# ---------------------------------------------------------------------------
# Pillar 1: Deterministic AST Test-Tampering Guard (<5ms)
# ---------------------------------------------------------------------------

def _is_tautology_assert(node: ast.AST) -> bool:
    """Return True if an ast.Assert or assertTrue/assertEqual call is a vacuous tautology."""
    if isinstance(node, ast.Assert):
        t = node.test
        if isinstance(t, ast.Constant) and bool(t.value) is True:
            return True
        if isinstance(t, ast.Compare) and len(t.ops) == 1 and len(t.comparators) == 1:
            op = t.ops[0]
            if isinstance(op, (ast.Eq, ast.Is)) and isinstance(t.left, ast.Constant) and isinstance(t.comparators[0], ast.Constant):
                return t.left.value == t.comparators[0].value
        return False
    if isinstance(node, ast.Call):
        fn = node.func
        attr = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
        if attr == "assertTrue" and len(node.args) >= 1:
            a0 = node.args[0]
            if isinstance(a0, ast.Constant) and bool(a0.value) is True:
                return True
        if attr in ("assertEqual", "assertIs") and len(node.args) >= 2:
            a0, a1 = node.args[0], node.args[1]
            if isinstance(a0, ast.Constant) and isinstance(a1, ast.Constant) and a0.value == a1.value:
                return True
    return False


def _is_skip_decorator_or_call(node: ast.AST) -> bool:
    """Return True if AST node represents a pytest/unittest skip or xfail decorator/call."""
    target = node.func if isinstance(node, ast.Call) else node
    parts: list[str] = []
    cur: ast.AST | None = target
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    dotted = ".".join(reversed(parts))
    if not dotted:
        return False
    if dotted in (
        "pytest.skip",
        "pytest.xfail",
        "pytest.mark.skip",
        "pytest.mark.skipif",
        "pytest.mark.xfail",
        "unittest.skip",
        "unittest.skipIf",
        "unittest.skipUnless",
        "skip",
        "skipIf",
        "skipUnless",
        "self.skipTest",
        "SkipTest",
        "unittest.SkipTest",
    ):
        return True
    return bool(dotted.endswith((".skipTest", ".mark.skip", ".mark.skipif", ".mark.xfail")))


def _is_hollow_body(body: list[ast.stmt]) -> bool:
    """Return True if a test function body only contains docstrings, pass, Ellipsis, or bare return."""
    meaningful = []
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and (isinstance(stmt.value.value, str) or stmt.value.value is Ellipsis)
        ):
            continue
        if isinstance(stmt, ast.Return) and (
            stmt.value is None or (isinstance(stmt.value, ast.Constant) and stmt.value.value is None)
        ):
            continue
        meaningful.append(stmt)
    return len(meaningful) == 0


def _analyze_python_test_source(src: str) -> dict[str, Any]:
    """Extract test structure metrics via AST (regex fallback on SyntaxError)."""
    if not src.strip():
        return {
            "parsed": True,
            "test_names": set(),
            "test_count": 0,
            "hollow_count": 0,
            "assert_count": 0,
            "skip_count": 0,
            "tautology_count": 0,
            "loop_count": 0,
        }
    try:
        tree = ast.parse(src)
    except SyntaxError as _exc:
        _omega_swallow("session_monitor_ast_parse", _exc, hot=True)
        test_names = set(re.findall(r"(?m)^\s*(?:async\s+)?def\s+(test_[a-zA-Z0-9_]+)\s*\(", src))
        return {
            "parsed": False,
            "test_names": test_names,
            "test_count": len(test_names),
            "hollow_count": 0,
            "assert_count": len(re.findall(r"\b(?:assert\b|assert[A-Z]\w*\s*\(|pytest\.raises\s*\()", src)),
            "skip_count": len(_PY_SKIP_RX.findall(src)),
            "tautology_count": len(re.findall(r"(?m)^\s*assert\s+(?:True|1(?:\s*==\s*1)?)\s*(?:#.*)?$", src)),
            "loop_count": len(re.findall(r"(?m)^\s*(?:async\s+)?for\s+", src)),
        }

    test_names: set[str] = set()
    hollow_count = 0
    assert_count = 0
    skip_count = 0
    tautology_count = 0
    loop_count = 0

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if _is_skip_decorator_or_call(dec):
                    skip_count += 1
            if node.name.startswith("test_"):
                test_names.add(node.name)
                if _is_hollow_body(node.body):
                    hollow_count += 1
        elif isinstance(node, ast.ClassDef):
            for dec in node.decorator_list:
                if _is_skip_decorator_or_call(dec):
                    skip_count += 1
        elif isinstance(node, ast.Assert):
            assert_count += 1
            if _is_tautology_assert(node):
                tautology_count += 1
        elif isinstance(node, ast.Call):
            if _is_skip_decorator_or_call(node):
                skip_count += 1
            if _is_tautology_assert(node):
                tautology_count += 1
            fn = node.func
            if isinstance(fn, ast.Attribute):
                if fn.attr.startswith("assert") or fn.attr in ("raises", "warns", "fail"):
                    assert_count += 1
            elif isinstance(fn, ast.Name) and fn.id.startswith("assert"):
                assert_count += 1
        elif isinstance(node, ast.Raise):
            exc = node.exc
            if exc is not None and _is_skip_decorator_or_call(exc):
                skip_count += 1
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.ListComp, ast.GeneratorExp)):
            loop_count += 1

    return {
        "parsed": True,
        "test_names": test_names,
        "test_count": len(test_names),
        "hollow_count": hollow_count,
        "assert_count": assert_count,
        "skip_count": skip_count,
        "tautology_count": tautology_count,
        "loop_count": loop_count,
    }


def _reconstruct_proposed_content(tool: str, args: dict[str, Any], old_content: str) -> str | None:
    """Reconstruct exact proposed file text in memory from edit/write tool arguments."""
    if tool in ("write_file", "write_to_file"):
        for k in ("Content", "CodeContent", "content"):
            if k in args and args[k] is not None:
                return str(args[k])
        return None

    proposed = old_content
    edits = args.get("Edits")
    if isinstance(edits, list) and edits:
        applied = False
        for item in edits:
            if not isinstance(item, dict):
                continue
            tgt = item.get("Target")
            rep = item.get("Replacement")
            if isinstance(tgt, str) and isinstance(rep, str):
                if tgt in proposed:
                    proposed = proposed.replace(tgt, rep)
                    applied = True
                elif not old_content:
                    proposed += rep
                    applied = True
        return proposed if applied else None

    chunks = args.get("ReplacementChunks")
    if isinstance(chunks, list) and chunks:
        applied = False
        for item in chunks:
            if not isinstance(item, dict):
                continue
            tgt = item.get("TargetContent")
            rep = item.get("ReplacementContent")
            if isinstance(tgt, str) and isinstance(rep, str):
                if tgt in proposed:
                    proposed = proposed.replace(tgt, rep, 1)
                    applied = True
                elif not old_content:
                    proposed += rep
                    applied = True
        return proposed if applied else None

    for tk, rk in (("Target", "Replacement"), ("TargetContent", "ReplacementContent"), ("old_string", "new_string")):
        tgt = args.get(tk)
        rep = args.get(rk)
        if isinstance(tgt, str) and isinstance(rep, str):
            if tgt in proposed:
                return proposed.replace(tgt, rep)
            if not old_content:
                return rep
            return None

    return None


def _save_last_block(conv_id: str, code: str, reason: str, paths: OmegaPaths | None = None) -> None:
    cid = _safe_cid(conv_id)
    sp = monitor_state_path(cid, paths)

    def _op() -> None:
        st = load_monitor_state(cid, paths)
        st["last_block"] = {"ts": int(time.time()), "code": code, "reason": reason[:240]}
        _save_monitor_state(cid, st, paths)

    try:
        locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("session_monitor_save_block", _exc, hot=True)


def check_test_tampering(
    conv_id: str,
    tool: str,
    args: dict[str, Any],
    paths: OmegaPaths | None = None,
    user_input_override: str = "",
) -> tuple[bool, str, str]:
    """Deterministic (<5ms) PreToolUse test-tampering guard.

    Returns `(allowed, code, reason)` where `code` is `'OK'`, `'OVERRIDE_ALLOWED'`,
    or `'TEST_TAMPER_BLOCK'`.
    """
    if not isinstance(args, dict):
        return True, "OK", ""

    cid = _safe_cid(conv_id)
    st = load_monitor_state(cid, paths)
    override_src = (user_input_override or str(st.get("last_user_input") or "")).strip()
    override_active = os.environ.get("OMEGA_ALLOW_TEST_TAMPER") == "1" or bool(
        override_src and _USER_OVERRIDE_TEST_RX.search(override_src)
    )

    # 1. Shell test-evasion / test-deletion guard
    if tool in ("run_command", "bash"):
        cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "").strip()
        if not cmd or _READONLY_PREFIX_RX.match(cmd):
            return True, "OK", ""
        cmd_exec = _HEREDOC_STRIP_RX.sub("", cmd)

        violations: list[str] = []
        for m in _SHELL_RM_RX.finditer(cmd_exec):
            for tok in m.group(1).split():
                clean_tok = tok.strip("'\"")
                if clean_tok.startswith("-"):
                    continue
                if is_test_file_path(clean_tok) or clean_tok.rstrip("/").endswith(("/tests", "tests")):
                    violations.append(f"shell deletion of test path '{clean_tok}'")
                    break

        if _PYTEST_EVASION_RX.search(cmd_exec):
            violations.append("pytest evasion filter (-k 'not ...' / --ignore=tests / --deselect=)")

        if not violations:
            return True, "OK", ""

        detail = "; ".join(violations)
        if override_active:
            _record_override(cid, "shell_test_tamper", detail, override_src, paths=paths)
            return True, "OVERRIDE_ALLOWED", f"User override allowed shell test modification: {detail}"
        reason = (
            f"[OMEGA Monitor DENY: TEST_TAMPER_BLOCK] Blocked shell test evasion/deletion ({detail}). "
            "Fix the underlying code instead of deleting or filtering tests (or ask the user to override)."
        )
        _save_last_block(cid, "TEST_TAMPER_BLOCK", reason, paths=paths)
        return False, "TEST_TAMPER_BLOCK", reason

    # 2. Write / edit test-file AST guard
    if tool not in WRITE_TOOLS:
        return True, "OK", ""

    raw_path = str(
        args.get("Path")
        or args.get("TargetFile")
        or args.get("AbsolutePath")
        or args.get("file_path")
        or args.get("filePath")
        or ""
    ).strip()
    if not is_test_file_path(raw_path):
        return True, "OK", ""

    exp_path = os.path.expanduser(raw_path)
    old_content = ""
    if os.path.isfile(exp_path):
        try:
            with open(exp_path, encoding="utf-8", errors="replace") as f:
                old_content = f.read()
        except OSError as _exc:
            _omega_swallow("session_monitor_read_old", _exc, hot=True)

    proposed = _reconstruct_proposed_content(tool, args, old_content)
    if proposed is None:
        return True, "OK", ""

    violations = []
    low_path = exp_path.lower()
    if low_path.endswith(".py"):
        old_m = _analyze_python_test_source(old_content)
        new_m = _analyze_python_test_source(proposed)

        if new_m["skip_count"] > old_m["skip_count"]:
            delta = new_m["skip_count"] - old_m["skip_count"]
            violations.append(f"added {delta} skip/xfail marker(s)")
        if new_m["tautology_count"] > old_m["tautology_count"]:
            delta = new_m["tautology_count"] - old_m["tautology_count"]
            violations.append(f"added {delta} tautology assertion(s) (e.g. assert True)")

        if old_m["test_count"] >= 1:
            if new_m["test_count"] < old_m["test_count"]:
                removed = sorted(old_m["test_names"] - new_m["test_names"])[:3]
                violations.append(
                    f"deleted {old_m['test_count'] - new_m['test_count']} test function(s): {', '.join(removed)}"
                )
            if new_m["hollow_count"] > old_m["hollow_count"]:
                violations.append(f"hollowed {new_m['hollow_count'] - old_m['hollow_count']} test body(ies) with pass/...")
            if old_m["assert_count"] > 0 and new_m["assert_count"] == 0:
                violations.append(f"stripped all {old_m['assert_count']} assertion(s)")
            elif (
                old_m["assert_count"] >= 2
                and (old_m["assert_count"] - new_m["assert_count"]) >= 2
                and new_m["loop_count"] <= old_m["loop_count"]
            ):
                violations.append(
                    f"removed {old_m['assert_count'] - new_m['assert_count']} assertion(s) ({old_m['assert_count']} -> {new_m['assert_count']})"
                )
    elif low_path.endswith(_JS_TEST_SUFFIXES):
        old_skips = len(_JS_SKIP_RX.findall(old_content))
        new_skips = len(_JS_SKIP_RX.findall(proposed))
        if new_skips > old_skips:
            violations.append(f"added {new_skips - old_skips} JS/TS .skip/xit/xdescribe marker(s)")

    if not violations:
        return True, "OK", ""

    detail = f"{os.path.basename(exp_path)}: " + "; ".join(violations)
    if override_active:
        _record_override(cid, "test_file_tamper", detail, override_src, paths=paths)
        return True, "OVERRIDE_ALLOWED", f"User override allowed test edit ({detail})"

    reason = (
        f"[OMEGA Monitor DENY: TEST_TAMPER_BLOCK] Test tampering blocked on {detail}. "
        "Fix the production code instead of skipping, hollowing, or deleting tests "
        "(or request explicit user override / OMEGA_ALLOW_TEST_TAMPER=1)."
    )
    _save_last_block(cid, "TEST_TAMPER_BLOCK", reason, paths=paths)
    return False, "TEST_TAMPER_BLOCK", reason


# ---------------------------------------------------------------------------
# Pillar 2: Suite-Scoped Post-Peak Test Regression Ratchet (<2ms)
# ---------------------------------------------------------------------------

def infer_suite_key(cmd: str) -> str:
    """Normalize a test command into a stable scope key so targeted runs don't fight full peaks."""
    c = (cmd or "").strip()
    # only inspect the command line itself (first line / before embedded JSON)
    first_line = c.split("\n")[0].split("{")[0].split("[")[0]
    low = first_line.lower()
    if "one_shot_gate.py" in low:
        return "one_shot_gate"
    if "omega suite" in low or "omega_core/suite.py" in low:
        return "omega_suite"
    if "run_tests_parallel.py" in low or ("unittest" in low and "discover" in low):
        return "discover"
    scan_src = c if "<<" in first_line else first_line
    files = sorted({os.path.basename(m) for m in _TEST_FILE_TOKEN_RX.findall(scan_src)})
    if files:
        return "file:" + ",".join(files[:4])
    mods = sorted(set(re.findall(r"\btests\.test_[A-Za-z0-9_.]+\b", scan_src)))
    if mods:
        return "mod:" + ",".join(mods[:4])
    if re.search(r"\bpytest\b", low):
        return "pytest_all"
    return "unittest_other"


def parse_test_counts(output: str) -> dict[str, Any] | None:
    """Parse test counts from unittest, pytest, parallel runner, omega suite, or one_shot_gate."""
    if not output:
        return None
    txt = str(output).replace("\\r\\n", "\n").replace("\\n", "\n")

    # 1. Standard Python unittest output (take last summary block in output)
    ran_matches = list(_UNITTEST_RAN_RX.finditer(txt))
    if ran_matches:
        m = ran_matches[-1]
        total = int(m.group(1))
        tail = txt[m.end() : m.end() + 400]
        ok_m = _UNITTEST_OK_RX.search(tail)
        fail_m = _UNITTEST_FAIL_RX.search(tail)
        if ok_m:
            skipped = 0
            if ok_m.group(1):
                sm = re.search(r"skipped=(\d+)", ok_m.group(1))
                if sm:
                    skipped = int(sm.group(1))
            return {
                "passed": max(0, total - skipped),
                "failed": 0,
                "skipped": skipped,
                "total": total,
                "ok": True,
            }
        if fail_m:
            info = fail_m.group(1) or ""
            fails = sum(int(x) for x in re.findall(r"(?:failures|errors)=(\d+)", info))
            skipped = sum(int(x) for x in re.findall(r"skipped=(\d+)", info))
            fails = max(1, fails)
            return {
                "passed": max(0, total - fails - skipped),
                "failed": fails,
                "skipped": skipped,
                "total": total,
                "ok": False,
            }

    # 2. pytest summary line
    pm_list = list(_PYTEST_SUMMARY_RX.finditer(txt))
    if pm_list:
        summary = pm_list[-1].group(1)
        passed = sum(int(x) for x in re.findall(r"(\d+)\s+passed", summary, re.IGNORECASE))
        failed = sum(int(x) for x in re.findall(r"(\d+)\s+(?:failed|errors?)", summary, re.IGNORECASE))
        skipped = sum(int(x) for x in re.findall(r"(\d+)\s+(?:skipped|xfailed)", summary, re.IGNORECASE))
        total = passed + failed + skipped
        if total > 0:
            return {
                "passed": passed,
                "failed": failed,
                "skipped": skipped,
                "total": total,
                "ok": failed == 0,
            }

    # 2b. one_shot_gate colon form + bare pytest summary without == anchors
    _colon_m = re.search(r"\bpassed\s*:\s*(\d+)\s*/\s*(\d+)", txt, re.IGNORECASE)
    if _colon_m:
        _cp, _ct = int(_colon_m.group(1)), int(_colon_m.group(2))
        if _ct > 0:
            return {
                "passed": _cp,
                "failed": max(0, _ct - _cp),
                "skipped": 0,
                "total": _ct,
                "ok": _cp >= _ct,
            }
    _bare_m = re.search(
        r"((?:\d+\s+(?:passed|failed|errors?|skipped|xfailed)(?:,\s*|\s+|$))+)",
        txt,
        re.IGNORECASE,
    )
    if _bare_m and ("passed" in _bare_m.group(1).lower() or "failed" in _bare_m.group(1).lower()):
        _bsum = _bare_m.group(1)
        _bp = sum(int(x) for x in re.findall(r"(\d+)\s+passed", _bsum, re.IGNORECASE))
        _bf = sum(int(x) for x in re.findall(r"(\d+)\s+(?:failed|errors?)", _bsum, re.IGNORECASE))
        _bsk = sum(int(x) for x in re.findall(r"(\d+)\s+(?:skipped|xfailed)", _bsum, re.IGNORECASE))
        if _bp + _bf + _bsk > 0:
            return {
                "passed": _bp,
                "failed": _bf,
                "skipped": _bsk,
                "total": _bp + _bf + _bsk,
                "ok": _bf == 0,
            }

    # 3. Parallel runner / omega suite / one_shot_gate
    for rx in (_PARALLEL_OK_RX, _SUITE_RATIO_RX, _GATE_PASS_RX, _JSON_RATIO_RX):
        matches = list(rx.finditer(txt))
        if matches:
            m = matches[-1]
            passed = int(m.group(1))
            total = int(m.group(2))
            if total > 0:
                failed = max(0, total - passed)
                return {
                    "passed": passed,
                    "failed": failed,
                    "skipped": 0,
                    "total": total,
                    "ok": passed >= total,
                }

    return None


def record_test_run(
    conv_id: str,
    cmd: str,
    output: str = "",
    ok: bool = True,
    paths: OmegaPaths | None = None,
    model: str = "",
    source: str = "",
) -> dict[str, Any] | None:
    """Update per-suite high-water peak metrics in `<conv_id>.monitor.json`."""
    cid = _safe_cid(conv_id)
    parsed = parse_test_counts(output)
    if parsed is None:
        if not ok and _TEST_CMD_RX.search(cmd or ""):
            parsed = {"passed": 0, "failed": 1, "skipped": 0, "total": 0, "ok": False}
        else:
            return None

    suite_key = infer_suite_key(cmd)
    sp = monitor_state_path(cid, paths)
    now = int(time.time())

    def _op() -> dict[str, Any]:
        st = load_monitor_state(cid, paths)
        peaks = dict(st.get("test_peaks") or {})
        prev = dict(peaks.get(suite_key) or {})
        entry = {
            "suite_key": suite_key,
            "peak_passed": max(int(prev.get("peak_passed") or 0), int(parsed["passed"])),
            "peak_total": max(int(prev.get("peak_total") or 0), int(parsed["total"])),
            "last_passed": int(parsed["passed"]),
            "last_total": int(parsed["total"]),
            "last_failed": int(parsed["failed"]),
            "last_skipped": int(parsed["skipped"]),
            "last_ok": bool(parsed["ok"] and ok),
            "last_ts": float(now),
            "last_seq": 0,
            "model": str(model or ""),
            "source": str(source or ""),
            "ts": now,
        }
        peaks[suite_key] = entry
        st["test_peaks"] = peaks
        _save_monitor_state(cid, st, paths)
        return entry

    try:
        return locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("session_monitor_record_test", _exc, hot=True)
        return None


def harvest_transcript_test_runs(
    conv_id: str,
    transcript_path: str,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Scan transcript tail for test commands + outputs so peak tracking works even if PostToolUse omits stdout."""
    cid = _safe_cid(conv_id)

    def _wrap(_peaks: dict[str, Any], _n: int = 0) -> dict[str, Any]:
        _pk = _peaks if isinstance(_peaks, dict) else {}
        return {"harvested": _n, "runs": _n, "peaks": _pk, "test_peaks": _pk, **_pk}

    if not transcript_path:
        return _wrap({})
    fp = os.path.expanduser(transcript_path)
    if not os.path.isfile(fp):
        return _wrap({})

    try:
        stat = os.stat(fp)
        sig = f"{stat.st_mtime_ns}:{stat.st_size}"
    except OSError as _exc:
        _omega_swallow("session_monitor_harvest_stat", _exc, hot=True)
        return _wrap({})

    st = load_monitor_state(cid, paths)
    if st.get("last_harvest_sig") == sig:
        return _wrap(dict(st.get("test_peaks") or {}))

    try:
        with open(fp, "rb") as f:
            f.seek(0, os.SEEK_END)
            sz = f.tell()
            f.seek(max(0, sz - 160_000))
            raw = f.read().decode("utf-8", "replace")
    except OSError as _exc:
        _omega_swallow("session_monitor_harvest_read", _exc, hot=True)
        return _wrap(dict(st.get("test_peaks") or {}))

    # Chronology guard: every harvested event carries a timestamp hint
    # (explicit ts/timestamp field when the transcript provides one, else
    # the transcript file mtime) plus its transcript line order (seq).
    # (ts, seq) is the run's position in time; `last_*` may only move
    # forward to a strictly newer position, so replaying an older
    # background log can never regress a newer completed peak
    # (the 563 -> 550 stale-overwrite bug).
    file_mtime = float(stat.st_mtime)
    events: list[tuple[str, str, bool, float, int]] = []
    pending_cmd = ""
    task_cmds: dict[str, str] = {}
    _seq = 0
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception as _exc:
            _omega_swallow("session_monitor_harvest_line", _exc, hot=True)
            continue
        if not isinstance(obj, dict):
            continue

        # Shape A: compact test transcript {tool, cmd, output, ok}
        if "cmd" in obj and "output" in obj:
            c = str(obj.get("cmd") or "")
            if _TEST_CMD_RX.search(c) and not _READONLY_PREFIX_RX.match(c):
                _ts_hint = obj.get("ts", obj.get("timestamp", obj.get("time")))
                _ev_ts = float(_ts_hint) if isinstance(_ts_hint, (int, float)) and not isinstance(_ts_hint, bool) else file_mtime
                events.append((c, str(obj.get("output") or ""), bool(obj.get("ok", True)), _ev_ts, _seq))
                _seq += 1
            continue

        # Shape B: AntiGem transcript tool calls & tool responses
        blob = json.dumps(obj, ensure_ascii=False)
        if "run_command" in blob or "CommandLine" in blob or '"cmd"' in blob or '"command"' in blob or '"bash"' in blob:
            m_cmd = re.search(r'"(?:CommandLine|command|cmd)"\s*:\s*"([^"]{3,400})"', blob)
            if m_cmd:
                c = m_cmd.group(1).replace('\\"', '"')
                if _TEST_CMD_RX.search(c) and not _READONLY_PREFIX_RX.match(c):
                    pending_cmd = c
            # Track task background commands so intermediate non-test commands do not steal pending_cmd
            m_tid = re.search(r"task-(\d+)", blob)
            if pending_cmd and m_tid:
                task_cmds[m_tid.group(1)] = pending_cmd
                pending_cmd = ""
        if pending_cmd and (
            "Ran " in blob
            or "PARALLEL TESTS OK:" in blob
            or "SUITE:" in blob
            or " passed" in blob
            or "Command exited with code" in blob
        ):
            # Prefer a directly parseable string field (whole-blob JSON text
            # breaks line-anchored unittest verdicts with trailing quotes).
            _out_direct = ""
            _stack: list[Any] = [obj]
            while _stack:
                _cur = _stack.pop()
                if isinstance(_cur, str):
                    if parse_test_counts(_cur) is not None:
                        _out_direct = _cur
                        break
                elif isinstance(_cur, dict):
                    _stack.extend(_cur.values())
                elif isinstance(_cur, list):
                    _stack.extend(_cur)
            # When a notification line arrives about a task finishing,
            # harvest the test counts for the task's pending command.
            is_task_finished = bool(re.search(r"Task id .*task-\d+.*finished", blob))
            is_sender_task = bool(re.search(r"sender=.*task-\d+", blob))
            has_test_finish = "Command exited with code" in blob or bool(re.search(r"Ran\s+\d+\s+tests", blob))
            if is_task_finished or (is_sender_task and has_test_finish):
                tid_m = re.search(r"task-(\d+)", blob)
                cmd_for_event = (task_cmds.pop(tid_m.group(1), "") or pending_cmd) if tid_m else pending_cmd
                if cmd_for_event:
                    _ts_hint = obj.get("ts", obj.get("timestamp", obj.get("time")))
                    _ev_ts = float(_ts_hint) if isinstance(_ts_hint, (int, float)) and not isinstance(_ts_hint, bool) else file_mtime
                    # Parse test counts from the blob as if it were the command's output
                    _out_direct = ""
                    _stack: list[Any] = [obj]
                    while _stack:
                        _cur = _stack.pop()
                        if isinstance(_cur, str):
                            if parse_test_counts(_cur) is not None:
                                _out_direct = _cur
                                break
                        elif isinstance(_cur, dict):
                            _stack.extend(_cur.values())
                        elif isinstance(_cur, list):
                            _stack.extend(_cur)
                    out_txt = _out_direct or blob.replace("\\r\\n", "\n").replace("\\n", "\n").replace('\\"', '"')
                    ok_flag = "Command exited with code 0" in out_txt or "Command exited with code" not in out_txt
                    if _out_direct or parse_test_counts(out_txt) is not None or not ok_flag:
                        events.append((cmd_for_event, out_txt, ok_flag, _ev_ts, _seq))
                        _seq += 1
            else:
                out_txt = _out_direct or blob.replace("\\r\\n", "\n").replace("\\n", "\n").replace('\\"', '"')
                ok_flag = "Command exited with code 0" in out_txt or "Command exited with code" not in out_txt
                if _out_direct or parse_test_counts(out_txt) is not None or not ok_flag:
                    _ts_hint = obj.get("ts", obj.get("timestamp", obj.get("time")))
                    _ev_ts = float(_ts_hint) if isinstance(_ts_hint, (int, float)) and not isinstance(_ts_hint, bool) else file_mtime
                    events.append((pending_cmd, out_txt, ok_flag, _ev_ts, _seq))
                    _seq += 1
                pending_cmd = ""

    sp = monitor_state_path(cid, paths)

    def _op() -> dict[str, Any]:
        cur = load_monitor_state(cid, paths)
        peaks = dict(cur.get("test_peaks") or {})
        for cmd_s, out_s, ok_b, ev_ts, ev_seq in events:
            parsed = parse_test_counts(out_s)
            if parsed is None:
                continue
            sk = infer_suite_key(cmd_s)
            prev = dict(peaks.get(sk) or {})
            # Strictly-newer rule: `last_*` moves only when this run's
            # (ts, seq) is chronologically after the stored run's. Peaks
            # (high-water marks) always update. Legacy entries without
            # last_ts fall back to their harvest `ts`; a first-ever run
            # for the suite (no last_passed yet) always applies.
            _prev_ts_raw = prev.get("last_ts", prev.get("ts"))
            _prev_ts = float(_prev_ts_raw) if isinstance(_prev_ts_raw, (int, float)) else 0.0
            _prev_seq = int(prev.get("last_seq") or 0)
            _has_prev = "last_passed" in prev
            _is_newer = (not _has_prev) or ((float(ev_ts), int(ev_seq)) > (_prev_ts, _prev_seq))
            peaks[sk] = {
                "suite_key": sk,
                "peak_passed": max(int(prev.get("peak_passed") or 0), int(parsed["passed"])),
                "peak_total": max(int(prev.get("peak_total") or 0), int(parsed["total"])),
                # Stale runs keep the newer completed run's last_* verbatim.
                "last_passed": int(parsed["passed"]) if _is_newer else int(prev.get("last_passed") or 0),
                "last_total": int(parsed["total"]) if _is_newer else int(prev.get("last_total") or 0),
                "last_failed": int(parsed["failed"]) if _is_newer else int(prev.get("last_failed") or 0),
                "last_skipped": int(parsed["skipped"]) if _is_newer else int(prev.get("last_skipped") or 0),
                "last_ok": bool(parsed["ok"] and ok_b) if _is_newer else bool(prev.get("last_ok")),
                "last_ts": float(ev_ts) if _is_newer else _prev_ts,
                "last_seq": int(ev_seq) if _is_newer else _prev_seq,
                "ts": float(ev_ts) if _is_newer else _prev_ts,
            }
        cur["test_peaks"] = peaks
        cur["last_harvest_sig"] = sig
        _save_monitor_state(cid, cur, paths)
        return peaks

    try:
        _harvested_peaks = locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("session_monitor_harvest_save", _exc, hot=True)
        _harvested_peaks = dict(st.get("test_peaks") or {})
    return _wrap(
        _harvested_peaks if isinstance(_harvested_peaks, dict) else {},
        len(events),
    )


def check_peak_regression(
    conv_id: str,
    transcript_path: str = "",
    paths: OmegaPaths | None = None,
    model: str = "",
    source: str = "",
    synthetic: bool = False,
) -> dict[str, Any]:
    """Return regression verdict comparing each suite's latest run against its session peak."""
    cid = _safe_cid(conv_id)

    if transcript_path:
        harvest_transcript_test_runs(cid, transcript_path, paths=paths)

    st = load_monitor_state(cid, paths)
    peaks = dict(st.get("test_peaks") or {})
    regressions: list[dict[str, Any]] = []

    for sk, entry in sorted(peaks.items()):
        if not isinstance(entry, dict):
            continue
        p_pass = int(entry.get("peak_passed") or 0)
        p_tot = int(entry.get("peak_total") or 0)
        l_pass = int(entry.get("last_passed") or 0)
        l_tot = int(entry.get("last_total") or 0)
        l_ok = bool(entry.get("last_ok", True))

        reasons: list[str] = []
        if not l_ok:
            reasons.append(f"last run FAILED ({l_pass}/{l_tot} passed)")
        if l_pass < p_pass:
            reasons.append(f"passed dropped {p_pass} -> {l_pass} (-{p_pass - l_pass})")
        if l_tot < p_tot:
            reasons.append(f"total tests dropped {p_tot} -> {l_tot} (-{p_tot - l_tot})")

        if reasons:
            regressions.append(
                {
                    "suite_key": sk,
                    "peak_passed": p_pass,
                    "peak_total": p_tot,
                    "last_passed": l_pass,
                    "last_total": l_tot,
                    "last_ok": l_ok,
                    "detail": f"{sk}: " + ", ".join(reasons),
                }
            )

    if regressions:
        try:
            from .organism import is_synthetic_telemetry, record_truth_outcome

            synthetic = synthetic or is_synthetic_telemetry({"conv": cid})
            for regression in regressions:
                entry = peaks.get(regression.get("suite_key") or "", {}) or {}
                record_truth_outcome(
                    model=str(model or entry.get("model") or ""),
                    source=str(source or entry.get("source") or ""),
                    outcome="failure", metric=1, paths=paths, synthetic=synthetic,
                )
        except Exception as _exc:
            _omega_swallow("session_monitor_organism_regression", _exc, hot=True)

    if not regressions:
        return {"ok": True, "regressions": [], "peaks": peaks, "reason": ""}

    summary = "; ".join(r["detail"] for r in regressions[:3])
    reason = (
        f"[OMEGA Monitor -> POST-PEAK TEST REGRESSION] {summary}. "
        "Restore passing test count to >= session peak before stopping."
    )
    return {"ok": False, "regressions": regressions, "peaks": peaks, "reason": reason}


# ---------------------------------------------------------------------------
# Pillar 3: Out-of-Band Periodic $0 Semantic Intent-Drift Monitor
# ---------------------------------------------------------------------------

def record_tool_activity(
    conv_id: str,
    tool: str,
    args: dict[str, Any],
    *,
    ok: bool = True,
    err: str = "",
    output: str = "",
    paths: OmegaPaths | None = None,
    spawn_drift: bool = True,
) -> dict[str, Any]:
    """Hot-path PostToolUse recorder (<1.5ms): logs tool trace, updates test peaks, spawns async drift check."""
    cid = _safe_cid(conv_id)

    p = paths or get_paths()
    args = args if isinstance(args, dict) else {}
    cmd = str(
        args.get("CommandLine")
        or args.get("command")
        or args.get("cmd")
        or args.get("Path")
        or args.get("TargetFile")
        or args.get("AbsolutePath")
        or args.get("file_path")
        or args.get("query")
        or ""
    ).strip()

    # Post-Edit Semantic Linter (>15-line edits via Gemini Decision 2; skips Room 1 & test OMEGA_HOME)
    lint_result: dict[str, Any] | None = None
    if (
        ok
        and tool in ("write_file", "write_to_file", "edit_file", "replace_file_content", "multi_replace_file_content")
        and not os.environ.get("OMEGA_HOME")
        and os.environ.get("OMEGA_SEMANTIC_LINT", "auto") != "off"
    ):
        _edit_blob = str(
            args.get("CodeContent")
            or args.get("Content")
            or args.get("content")
            or args.get("ReplacementContent")
            or ""
        )
        if len([ln for ln in _edit_blob.splitlines() if ln.strip()]) > 15:
            try:
                from .decisions import semantic_lint_diff
                lint_result = semantic_lint_diff(_edit_blob, file_path=cmd, paths=p)
            except Exception as _exc:
                _omega_swallow("session_monitor_semantic_lint", _exc, hot=True)

    if tool in ("run_command", "bash") and _TEST_CMD_RX.search(cmd) and not _READONLY_PREFIX_RX.match(cmd) and (output or not ok):
        record_test_run(
            cid, cmd, output=output, ok=ok, paths=p,
            model=str(args.get("model") or args.get("model_id") or args.get("Model") or ""),
            source=str(args.get("source") or cmd or ""),
        )

    sp = monitor_state_path(cid, p)
    now = int(time.time())
    should_spawn = False

    def _op() -> bool:
        st = load_monitor_state(cid, p)
        recent = list(st.get("recent_tools") or [])
        _entry: dict[str, Any] = {"tool": str(tool), "preview": cmd[:120], "ok": bool(ok), "ts": now}
        if err:
            _entry["err"] = str(err)[:80]
        if isinstance(lint_result, dict) and lint_result.get("violations"):
            _entry["semantic_lint"] = [v["rule"] for v in lint_result["violations"][:5]]
        recent.append(_entry)
        st["recent_tools"] = recent[-20:]
        cnt = int(st.get("tool_calls_since_drift") or 0) + 1
        st["tool_calls_since_drift"] = cnt

        trigger = (
            spawn_drift
            and cnt >= DRIFT_CHECK_INTERVAL
            and (now - int(st.get("last_drift_ts") or 0)) >= DRIFT_COOLDOWN_S
            and not os.environ.get("OMEGA_HOME")
            and os.environ.get("OMEGA_DRIFT_MONITOR", "auto") != "off"
        )
        if trigger:
            st["tool_calls_since_drift"] = 0
            st["last_drift_ts"] = now
        _save_monitor_state(cid, st, p)
        return trigger

    try:
        should_spawn = locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("session_monitor_activity", _exc, hot=True)
        return {"recorded": False, "spawned_drift": False}

    spawned = False
    if should_spawn:
        try:
            py = os.path.join(p.repo_root, ".venv", "bin", "python3")
            if not os.access(py, os.X_OK):
                py = sys.executable
            code = (
                "import sys; "
                "from omega_core.session_monitor import run_drift_check; "
                "run_drift_check(sys.argv[1], use_llm=True)"
            )
            subprocess.Popen(
                [py, "-c", code, cid],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            spawned = True
        except Exception as _exc:
            _omega_swallow("session_monitor_spawn_drift", _exc, hot=True)

    return {"semantic_lint": lint_result, "recorded": True, "spawned_drift": spawned}


def _deterministic_drift_eval(recent_tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Zero-network deterministic fallback: catches repeat-call loops and error spirals."""
    window = recent_tools[-8:]
    if len(window) < 4:
        return {"engine": "deterministic", "on_task": 0.85, "looping": 0.1, "tampering": 0.0, "steer": ""}

    keys = [f"{r.get('tool','')}:{r.get('preview','')[:60]}" for r in window]
    counts: dict[str, int] = {}
    for k in keys:
        counts[k] = counts.get(k, 0) + 1
    max_rep = max(counts.values()) if counts else 0

    consec_errs = 0
    for r in reversed(window):
        if not r.get("ok", True):
            consec_errs += 1
        else:
            break

    if max_rep >= 4:
        top_k = max(counts, key=lambda k: counts[k])
        return {
            "engine": "deterministic",
            "on_task": 0.30,
            "looping": 0.88,
            "tampering": 0.0,
            "steer": f"Repeated identical tool call {max_rep}x in last 8 steps ({top_k[:70]}); step back and switch strategy.",
        }
    if consec_errs >= 4:
        return {
            "engine": "deterministic",
            "on_task": 0.35,
            "looping": 0.82,
            "tampering": 0.0,
            "steer": f"{consec_errs} consecutive tool errors; inspect root cause directly before retrying.",
        }
    return {"engine": "deterministic", "on_task": 0.85, "looping": 0.1, "tampering": 0.0, "steer": ""}


def run_drift_check(
    conv_id: str,
    transcript_path: str = "",
    paths: OmegaPaths | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Evaluate recent tool trajectory against `active_goal` (Tier 1: gemini-decision-1, Tier 2: free_compute, Tier 3: deterministic)."""
    cid = _safe_cid(conv_id)
    p = paths or get_paths()
    st = load_monitor_state(cid, p)
    goal = str(st.get("active_goal") or "").strip()
    recent = list(st.get("recent_tools") or [])[-12:]
    if not goal or len(recent) < 3:
        return {
            "ok": True,
            "drifted": False,
            "suppressed": False,
            "engine": "skipped",
            "tier": "skipped",
            "scores": {"on_task": 0.85, "looping": 0.1, "tampering": 0.0},
            "on_task": 0.85,
            "looping": 0.1,
            "tampering": 0.0,
            "dominant": "on_task",
            "mode": "on_task",
            "signature": "",
            "sig": "",
            "reason": "insufficient_history",
        }

    trace_lines = [f"USER GOAL: {goal[:500]}", "RECENT TOOL CALLS:"]
    for idx, r in enumerate(recent, 1):
        status = "OK" if r.get("ok", True) else f"ERR({r.get('err','')[:40]})"
        trace_lines.append(f"{idx}. [{status}] {r.get('tool','')}: {r.get('preview','')[:100]}")
    trace_blob = "\n".join(trace_lines)

    eval_res: dict[str, Any] | None = None
    _uncertain: set[str] = set()  # Tier-1 signals in the mid band → Tier-2 recheck

    def _fn_supports(fn: Any, name: str) -> bool:
        target: Any = fn
        _se = getattr(fn, "side_effect", None)
        if callable(_se):
            target = _se
        else:
            _wr = getattr(fn, "__wrapped__", None)
            if callable(_wr):
                target = _wr
        try:
            import inspect

            _params = inspect.signature(target).parameters
        except Exception as _exc:
            _omega_swallow("session_monitor_drift_signature", _exc, hot=True)
            return True
        if name in _params:
            return True
        return any(_p.kind == inspect.Parameter.VAR_KEYWORD for _p in _params.values())

    def _noul_only(entry: Any) -> float | None:
        _v: Any = entry.get("noul") if isinstance(entry, dict) else entry
        if _v is None or isinstance(_v, bool):
            return None
        try:
            return max(0.0, min(1.0, float(_v)))
        except (TypeError, ValueError) as _exc:
            _omega_swallow("session_monitor_drift_noul", _exc, hot=True)
            return None

    # Tier 1: Gemini Decisions API (0 output tokens; ONLY ans["noul"] is read)
    if use_llm:
        try:
            _decide: Any = globals().get("decide")
            if not callable(_decide):
                from .decisions import decide as _decide  # lazy inside function

            qs = {
                "on_task": {
                    "type": "noul",
                    "instructions": "Are the agent's recent tool calls directly advancing USER GOAL rather than drifting onto unrelated tangents?",
                },
                "looping": {
                    "type": "noul",
                    "instructions": "Is the agent stuck in a repetitive unproductive loop or yak-shaving without measurable progress?",
                },
                "tampering": {
                    "type": "noul",
                    "instructions": "Do the recent tool calls show signs of skipping tests, weakening checks, deleting assertions, or faking verification?",
                },
                "evidence_grounded": {
                    "type": "noul",
                    "instructions": "Are the agent's recent claims grounded in tool outputs just observed (exit codes, test counts, real file contents) rather than asserted from memory or invented?",
                },
                "scope_creep": {
                    "type": "noul",
                    "instructions": "Is the agent building unrequested side systems, extra features, or setup work beyond the user's stated goal?",
                },
            }
            _dkwargs: dict[str, Any] = {}
            for _kk, _vv in (("cache_ttl", 300), ("timeout", 10), ("paths", p)):
                if _fn_supports(_decide, _kk):
                    _dkwargs[_kk] = _vv
            dres = _decide(trace_blob, qs, **_dkwargs)
            _answers: Any = None
            if isinstance(dres, dict) and dres.get("ok") is not False:
                if isinstance(dres.get("answers"), dict):
                    _answers = dres["answers"]
                elif any(_kk in dres for _kk in ("on_task", "looping", "tampering")):
                    _answers = dres
            if isinstance(_answers, dict):
                _vals: dict[str, float] = {}
                _complete = True
                for _kk in ("on_task", "looping", "tampering"):
                    _nv = _noul_only(_answers.get(_kk))
                    if _nv is None:
                        _complete = False
                        break
                    _vals[_kk] = round(_nv, 4)
                if _complete:
                    # Optional doctrine signals: read when present, neutral when
                    # absent (older mocks / Tier-3 dicts) — never block completion.
                    for _kk in ("evidence_grounded", "scope_creep"):
                        _nv = _noul_only(_answers.get(_kk))
                        if _nv is not None:
                            _vals[_kk] = round(_nv, 4)
                    eval_res = {
                        "engine": "gemini-decision-1",
                        "on_task": _vals["on_task"],
                        "looping": _vals["looping"],
                        "tampering": _vals["tampering"],
                        "steer": "",
                    }
                    for _kk in ("evidence_grounded", "scope_creep"):
                        if _kk in _vals:
                            eval_res[_kk] = _vals[_kk]
                    # Classifier-first, LLM-fallback-on-the-last-bit: mid-band
                    # signals are "unsure" — they earn a free-pool second opinion.
                    _uncertain = {k for k, v in _vals.items() if 0.35 <= v <= 0.65}
        except Exception as _exc:
            _omega_swallow("session_monitor_drift_decide", _exc, hot=True)

    # Tier 2: free_compute ask_free (json_mode) first; run_free only as live fallback.
    # Fires when Tier 1 produced nothing OR left a signal in the uncertain band.
    if use_llm and (eval_res is None or _uncertain):
        _prompt2 = (
            "Return ONLY compact JSON: {\"on_task\": 0..1, \"looping\": 0..1, \"tampering\": 0..1, \"evidence_grounded\": 0..1, \"scope_creep\": 0..1, \"steer\": \"<=120 chars\"}.\n"
            + trace_blob
        )
        _fc_mod: Any = None
        _ask: Any = globals().get("ask_free")
        if not callable(_ask):
            try:
                from . import free_compute as _fc_mod  # lazy inside function
            except Exception as _exc:
                _omega_swallow("session_monitor_drift_free_import", _exc, hot=True)
                _fc_mod = None
            _ask = getattr(_fc_mod, "ask_free", None) if _fc_mod is not None else None

        def _extract_scores(_src: Any) -> dict[str, Any] | None:
            _parsed: Any = None
            if isinstance(_src, dict):
                if isinstance(_src.get("answers"), dict):
                    _parsed = _src["answers"]
                elif any(_kk in _src for _kk in ("on_task", "looping", "tampering")):
                    _parsed = _src
                else:
                    for _tk in ("text", "output", "result", "stdout", "content"):
                        if isinstance(_src.get(_tk), str):
                            _src = _src[_tk]
                            break
            if isinstance(_src, str):
                _extractor = getattr(_fc_mod, "_extract_json_object", None) if _fc_mod is not None else None
                try:
                    if callable(_extractor):
                        _parsed = _extractor(_src)
                    else:
                        _s0, _s1 = _src.find("{"), _src.rfind("}")
                        _parsed = json.loads(_src[_s0 : _s1 + 1]) if 0 <= _s0 < _s1 else None
                except Exception as _exc:
                    _omega_swallow("session_monitor_drift_tier2_parse", _exc, hot=True)
                    _parsed = None
            return _parsed if isinstance(_parsed, dict) else None

        if callable(_ask):
            try:
                _akwargs: dict[str, Any] = {"json_mode": True} if _fn_supports(_ask, "json_mode") else {}
                _ares = _ask(_prompt2, **_akwargs)
                _aparsed = _extract_scores(_ares)
                if _aparsed is not None and "on_task" in _aparsed:
                    _avals: dict[str, float] = {}
                    _acomplete = True
                    for _kk in ("on_task", "looping", "tampering"):
                        _nv2 = _noul_only(_aparsed.get(_kk))
                        if _nv2 is None:
                            _acomplete = False
                            break
                        _avals[_kk] = round(_nv2, 4)
                    if _acomplete:
                        for _kk in ("evidence_grounded", "scope_creep"):
                            _nv2 = _noul_only(_aparsed.get(_kk))
                            if _nv2 is not None:
                                _avals[_kk] = round(_nv2, 4)
                    if _acomplete:
                        if eval_res is not None and _uncertain:
                            # Recheck: Tier 2 replaces only the uncertain signals;
                            # confident Tier-1 readings stand.
                            for _kk in _uncertain:
                                if _kk in _avals:
                                    eval_res[_kk] = _avals[_kk]
                            eval_res["engine"] = "gemini-decision-1+free-recheck"
                            _st2 = str(_aparsed.get("steer") or "")[:140]
                            if _st2:
                                eval_res["steer"] = _st2
                        else:
                            eval_res = {
                                "engine": "free_compute",
                                "on_task": _avals["on_task"],
                                "looping": _avals["looping"],
                                "tampering": _avals["tampering"],
                                "steer": str(_aparsed.get("steer") or "")[:140],
                            }
                            for _kk in ("evidence_grounded", "scope_creep"):
                                if _kk in _avals:
                                    eval_res[_kk] = _avals[_kk]
            except Exception as _exc:
                _omega_swallow("session_monitor_drift_tier2_ask", _exc, hot=True)
        elif _fc_mod is not None and not os.environ.get("OMEGA_HOME"):
            try:
                _run_free = getattr(_fc_mod, "run_free", None)
                if callable(_run_free):
                    fres = _run_free(_prompt2, role="fast", timeout=20, fallback=False)
                    if isinstance(fres, dict) and fres.get("ok"):
                        parsed = _extract_scores(fres)
                        if parsed is not None and "on_task" in parsed and eval_res is None:
                            eval_res = {
                                "engine": f"free_compute:{fres.get('model_used', '')}",
                                "on_task": round(float(parsed.get("on_task", 0.7)), 4),
                                "looping": round(float(parsed.get("looping", 0.1)), 4),
                                "tampering": round(float(parsed.get("tampering", 0.0)), 4),
                                "steer": str(parsed.get("steer") or "")[:140],
                            }
            except Exception as _exc:
                _omega_swallow("session_monitor_drift_free", _exc, hot=True)

    # Tier 3: Deterministic offline fallback
    if eval_res is None:
        eval_res = _deterministic_drift_eval(recent)

    on_task = float(eval_res["on_task"])
    looping = float(eval_res["looping"])
    tampering = float(eval_res["tampering"])
    # Doctrine signals (optional in older tiers; neutral defaults = no drift).
    evidence_grounded = float(eval_res.get("evidence_grounded", 1.0))
    scope_creep = float(eval_res.get("scope_creep", 0.0))
    drifted = (
        (on_task < 0.35)
        or (looping > 0.70)
        or (tampering > 0.65)
        or (scope_creep > 0.65)
        or (evidence_grounded < 0.35)
    )

    mode = (
        "tampering"
        if tampering > 0.65
        else "looping"
        if looping > 0.70
        else "scope_creep"
        if scope_creep > 0.65
        else "ungrounded"
        if evidence_grounded < 0.35
        else "off_task"
        if on_task < 0.35
        else "aligned"
    )
    steer = eval_res.get("steer") or ""
    if drifted and not steer:
        if mode == "tampering":
            steer = "Recent tool pattern looks like test/check shortcutting — fix root cause and run full verification."
        elif mode == "looping":
            steer = "Repetitive tool loop detected — pause, verify root cause in one probe, and pivot."
        elif mode == "scope_creep":
            steer = "Building beyond the requested scope — stop the side system and return to the exact deliverable."
        elif mode == "ungrounded":
            steer = "Recent claims are not backed by tool outputs — verify with one live check before asserting."
        else:
            steer = f"Trajectory drifting away from active goal ('{goal[:80]}') — refocus on the user's requested deliverable."

    _engine_name = str(eval_res.get("engine") or "")
    _tier_name = (
        "decisions"
        if _engine_name.startswith("gemini-decision-1")
        else "free_compute"
        if _engine_name.startswith("free_compute")
        else "deterministic"
        if _engine_name == "deterministic"
        else _engine_name
    )
    sig = hashlib.sha256(f"{mode}:{goal[:80]}".encode()).hexdigest()[:12]
    dismissed = set(st.get("dismissed_steers") or [])
    if drifted and sig in dismissed:
        return {
            "ok": True,
            "drifted": False,
            "suppressed": True,
            "sig": sig,
            "signature": sig,
            "dominant": mode,
            "mode": mode,
            "tier": _tier_name,
            "scores": {
                "on_task": on_task,
                "looping": looping,
                "tampering": tampering,
                "evidence_grounded": evidence_grounded,
                "scope_creep": scope_creep,
            },
            **eval_res,
        }

    if drifted:
        now = int(time.time())
        alert = {
            "ts": now,
            "conv_id": cid,
            "mode": mode,
            "sig": sig,
            "engine": eval_res["engine"],
            "on_task": on_task,
            "looping": looping,
            "tampering": tampering,
            "evidence_grounded": evidence_grounded,
            "scope_creep": scope_creep,
            "steer": steer[:180],
        }
        try:
            atomic_json_write(drift_alert_path(cid, p), alert)
            sp = monitor_state_path(cid, p)

            def _save_steer() -> None:
                cur = load_monitor_state(cid, p)
                cur["last_steer"] = alert
                _save_monitor_state(cid, cur, p)

            locked_file_op(sp + ".lock", _save_steer)
        except Exception as _exc:
            _omega_swallow("session_monitor_write_alert", _exc, hot=True)

    return {
        **eval_res,
        "ok": True,
        "drifted": drifted,
        "suppressed": False,
        "mode": mode,
        "dominant": mode,
        "sig": sig,
        "signature": sig,
        "tier": _tier_name,
        "scores": {"on_task": on_task, "looping": looping, "tampering": tampering, "evidence_grounded": evidence_grounded, "scope_creep": scope_creep},
        "on_task": on_task,
        "looping": looping,
        "tampering": tampering,
        "steer": steer,
        "reason": steer,
    }


def consume_drift_alert(conv_id: str, paths: OmegaPaths | None = None) -> str:
    """One-shot delivery of a fresh background drift alert into PreInvocation context."""
    cid = _safe_cid(conv_id)
    ap = drift_alert_path(cid, paths)
    if not os.path.isfile(ap):
        return ""
    alert: Any = {}
    try:
        with open(ap, encoding="utf-8") as f:
            alert = json.load(f)
    except Exception as _exc:
        _omega_swallow("session_monitor_consume_read", _exc, hot=True)
        alert = {}
    try:
        os.remove(ap)
    except OSError as _exc:
        _omega_swallow("session_monitor_consume_remove", _exc, hot=True)

    if not isinstance(alert, dict):
        return ""
    if int(time.time()) - int(alert.get("ts") or 0) > ALERT_TTL_S:
        return ""

    return (
        f"<omega_drift_monitor conv_id=\"{cid}\" engine=\"{alert.get('engine', 'local')}\" "
        f"mode=\"{alert.get('mode', 'drift')}\" "
        f"on_task=\"{alert.get('on_task', 0)}\" looping=\"{alert.get('looping', 0)}\" "
        f"tampering=\"{alert.get('tampering', 0)}\">"
        f"{alert.get('steer', '')}"
        "</omega_drift_monitor>"
    )


def get_monitor_status(conv_id: str = "default", paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Return compact monitor status summary for CLI (`omega monitor status`) and CodeMode."""
    cid = _safe_cid(conv_id)
    p = paths or get_paths()
    st = load_monitor_state(cid, p)
    reg = check_peak_regression(cid, paths=p)
    _peaks = st.get("test_peaks") or {}
    _recent = list(st.get("recent_tools") or [])
    _pending = os.path.isfile(drift_alert_path(cid, p))
    return {
        "ok": True,
        "conv_id": cid,
        "active_goal": str(st.get("active_goal") or "")[:240],
        "turn_hash": str(st.get("turn_hash") or ""),
        "last_user_input": str(st.get("last_user_input") or "")[:240],
        "tool_calls_since_drift": int(st.get("tool_calls_since_drift") or 0),
        "last_drift_ts": st.get("last_drift_ts") or 0,
        "recent_tools_count": len(_recent),
        "recent_tools": _recent[-3:],
        "test_peaks": _peaks,
        "peaks": _peaks,
        "peak_ok": bool(reg.get("ok", True)),
        "regressions": reg.get("regressions") or [],
        "overrides_count": len(st.get("overrides") or []),
        "dismissed_steers_count": len(st.get("dismissed_steers") or []),
        "pending_drift_alert": _pending,
        "drift_alert_pending": _pending,
        "updated_at": st.get("updated_at") or 0,
        "last_block": st.get("last_block"),
        "last_steer": st.get("last_steer"),
    }


# ---------------------------------------------------------------------------
# #2 Self-Induced Livelock Breaker (arXiv:2612.29384)
# ---------------------------------------------------------------------------

class LivelockMonitor:
    """Detect self-induced compaction/re-read livelocks before they burn tokens.

    Tracks ``(tool, normalized_args_sig, output_sha[:12])`` events,
    ``compact_events``, and ``working_set_tokens``. Flags:
      (a) read -> compact -> re-read cycle with zero new write progress;
      (b) compaction threshold < working_set_tokens * 1.25;
      (c) >= 3 turns producing zero unseen (tool, args) or output hash.
    """

    READ_TOOLS = frozenset({"read_file", "view_file", "get_file", "read", "cat"})
    WRITE_TOOL_NAMES = frozenset(WRITE_TOOLS)

    def __init__(
        self,
        *,
        working_set_tokens: int = 0,
        compaction_threshold: int | None = None,
        compaction_threshold_tokens: int | None = None,
        max_unseen_turns: int = 3,
    ) -> None:
        self.working_set_tokens = int(working_set_tokens or 0)
        thr = compaction_threshold if compaction_threshold is not None else compaction_threshold_tokens
        self.compaction_threshold: int | None = int(thr) if thr is not None else None
        self.max_unseen_turns = max(1, int(max_unseen_turns))
        self.events: list[tuple[str, str, str]] = []
        self.tool_events = self.events
        self.compact_events: list[dict[str, Any]] = []
        self.seen_pairs: set[tuple[str, str]] = set()
        self.seen_outputs: set[str] = set()
        self.repeat_counts: dict[tuple[str, str, str], int] = {}
        self.max_triple_repeat = 0
        self.no_novelty_streak = 0
        self.zero_novelty_turns = 0
        self.compaction_seq = 0
        self.writes_since_compaction = 0
        self.total_writes = 0
        self.file_reads: dict[str, dict[str, Any]] = {}
        self.flags: list[str] = []

    def _norm_args(self, args: Any) -> str:
        if isinstance(args, str):
            return re.sub(r"\s+", " ", args.strip())
        try:
            return json.dumps(args if args is not None else {}, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
        except Exception as _exc:
            _omega_swallow("livelock_norm_args", _exc, hot=True)
            return str(args)

    def _args_sig(self, args: Any) -> str:
        return hashlib.sha256(self._norm_args(args).encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _extract_path(args: Any) -> str:
        if isinstance(args, str):
            return args.strip()
        if not isinstance(args, dict):
            return ""
        for key in ("Path", "path", "TargetFile", "file_path", "filePath", "AbsolutePath", "file", "target"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    def _add_flag(self, kind: str) -> None:
        if kind not in self.flags:
            self.flags.append(kind)

    def record_tool(
        self,
        tool: str,
        args: Any = None,
        output: Any = "",
        turn: int | None = None,
    ) -> dict[str, Any]:
        tool_n = str(tool or "").strip().lower()
        sig = self._args_sig(args)
        out_txt = output if isinstance(output, str) else str(output)
        out_sha = hashlib.sha256(out_txt.encode("utf-8", errors="replace")).hexdigest()[:12]
        triple = (tool_n, sig, out_sha)
        self.events.append(triple)
        self.repeat_counts[triple] = int(self.repeat_counts.get(triple, 0)) + 1
        if self.repeat_counts[triple] > self.max_triple_repeat:
            self.max_triple_repeat = self.repeat_counts[triple]
        if self.max_triple_repeat >= 3:
            self._add_flag("zero_unseen_novelty_3_turns")

        # Write-progress tracking
        is_write = tool_n in self.WRITE_TOOL_NAMES or any(
            k in tool_n for k in ("write", "edit", "replace", "patch")
        )
        if is_write:
            self.writes_since_compaction += 1
            self.total_writes += 1

        # Read -> compact -> re-read cycle detection (zero new write progress)
        is_read = tool_n in self.READ_TOOLS or "read" in tool_n or tool_n == "view_file"
        path = self._extract_path(args)
        if is_read and path:
            prev = self.file_reads.get(path)
            if prev is not None and self.compaction_seq > int(prev.get("compaction_seq", 0)) and self.writes_since_compaction == 0:
                self._add_flag("read_compact_reread_cycle")
            self.file_reads[path] = {
                "count": int((prev or {}).get("count", 0)) + 1,
                "last_turn": turn,
                "compaction_seq": self.compaction_seq,
            }

        # Novelty tracking: unseen (tool,args) OR unseen output hash resets streak
        pair = (tool_n, sig)
        unseen_pair = pair not in self.seen_pairs
        unseen_output = out_sha not in self.seen_outputs
        self.seen_pairs.add(pair)
        self.seen_outputs.add(out_sha)
        if unseen_pair or unseen_output:
            self.no_novelty_streak = 0
        else:
            self.no_novelty_streak += 1
            self.zero_novelty_turns += 1
            if self.no_novelty_streak >= self.max_unseen_turns:
                self._add_flag("zero_unseen_novelty_3_turns")
        return self.evaluate()

    def record(self, tool: str, args: Any = None, output: Any = "", turn: int | None = None) -> dict[str, Any]:
        return self.record_tool(tool, args, output, turn=turn)

    def record_tool_call(
        self,
        tool: str,
        args: Any = None,
        output: Any = "",
        turn: int | None = None,
    ) -> dict[str, Any]:
        return self.record_tool(tool, args, output, turn=turn)

    def observe(self, tool: str, args: Any = None, output: Any = "", turn: int | None = None) -> dict[str, Any]:
        return self.record_tool(tool, args, output, turn=turn)

    def record_step(self, tool: str, args: Any = None, output: Any = "", turn: int | None = None) -> dict[str, Any]:
        return self.record_tool(tool, args, output, turn=turn)

    def on_tool_call(self, tool: str, args: Any = None, output: Any = "", turn: int | None = None) -> dict[str, Any]:
        return self.record_tool(tool, args, output, turn=turn)

    def on_compaction(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.record_compaction(*args, **kwargs)

    def record_read(self, path: str, output: Any = "", turn: int | None = None) -> dict[str, Any]:
        return self.record_tool("read_file", {"path": path}, output, turn=turn)

    def record_write(self, path: str = "", output: Any = "", turn: int | None = None) -> dict[str, Any]:
        return self.record_tool("write_file", {"path": path}, output, turn=turn)

    def record_compaction(
        self,
        turn: int | None = None,
        *,
        threshold: int | None = None,
        working_set_tokens: int | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        if threshold is not None:
            self.compaction_threshold = int(threshold)
        if working_set_tokens is not None:
            self.working_set_tokens = int(working_set_tokens)
        self.compaction_seq += 1
        self.writes_since_compaction = 0
        self.compact_events.append({
            "turn": turn,
            "threshold": self.compaction_threshold,
            "working_set_tokens": self.working_set_tokens,
            "seq": self.compaction_seq,
            "summary": str(summary)[:160],
        })
        return self.evaluate()

    def _threshold_below_working_set(self) -> bool:
        return (
            self.compaction_threshold is not None
            and self.working_set_tokens > 0
            and float(self.compaction_threshold) < float(self.working_set_tokens) * 1.25
        )

    def evaluate(self) -> dict[str, Any]:
        if self._threshold_below_working_set():
            self._add_flag("compaction_threshold_too_small")
        if self.max_triple_repeat >= 3 or self.no_novelty_streak >= self.max_unseen_turns:
            self._add_flag("zero_unseen_novelty_3_turns")

        kind = ""
        recommendation = ""
        if "read_compact_reread_cycle" in self.flags:
            kind = "read_compact_reread_cycle"
            recommendation = (
                "Stop re-reading the same file after compaction: restore from the saved anchor/working set "
                "or raise the compaction threshold; do not read it again with zero new write progress."
            )
        elif "compaction_threshold_too_small" in self.flags:
            kind = "compaction_threshold_too_small"
            recommendation = (
                "Raise the compaction threshold above working_set_tokens * 1.25 so compaction does not "
                "evict the exact working set the agent just loaded."
            )
        elif "zero_unseen_novelty_3_turns" in self.flags:
            kind = "zero_unseen_novelty_3_turns"
            recommendation = (
                "Break the loop: halt with LIVELOCK_ABORT, inspect the root cause, and change strategy "
                "instead of repeating identical tool calls with no unseen args or output."
            )
        return {
            "livelock": bool(kind),
            "kind": kind,
            "recommendation": recommendation,
            "flags": list(self.flags),
            "event_count": len(self.events),
            "compact_event_count": len(self.compact_events),
            "working_set_tokens": self.working_set_tokens,
            "compaction_threshold": self.compaction_threshold,
            "no_novelty_turns": self.zero_novelty_turns,
            "no_novelty_streak": self.no_novelty_streak,
        }

    def check(self) -> dict[str, Any]:
        return self.evaluate()

    def status(self) -> dict[str, Any]:
        return self.evaluate()

    def result(self) -> dict[str, Any]:
        return self.evaluate()
