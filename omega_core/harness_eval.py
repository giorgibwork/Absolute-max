"""External locked-judge evaluation harness for the OMEGA harness stack.

Plain English: this module freezes a set of real hook inputs + expected outputs
under a read-only directory (`~/.antigem/omega/eval_locked/`), checks that the
manifest hash still matches, replays every turn through the real adapters in an
isolated `OMEGA_HOME`, compares Bare (no rules/hooks) against OMEGA-active, and
optionally runs real mutation checks in a throwaway `$TMPDIR` sandbox. It never
writes the live repo when mutating and never touches live session state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omega_core.errors import swallow as _omega_swallow
from omega_core.replay_harness import normalize_record, replay_fixture

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EVAL_DIR = Path.home() / ".antigem" / "omega" / "eval_locked"
REQUIRED_MANIFEST_FILES = ("replay_hooks.jsonl", "ablation_tasks.json")
VOLATILE_INPUT_KEYS = frozenset({"target", "label", "risk", "expect", "rule"})


def _tmpdir(prefix: str) -> Path:
    root = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
    Path(root).mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=root))


def _cleanup_dir(path: Path | str | None) -> None:
    if not path:
        return
    try:
        shutil.rmtree(str(path), ignore_errors=True)
    except Exception as exc:
        _omega_swallow("harness_eval_cleanup", exc, hot=True)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_manifest(eval_dir: Path) -> dict[str, Any]:
    """Verify replay_manifest.sha256 locks both fixture files fail-closed."""
    manifest_path = eval_dir / "replay_manifest.sha256"
    expected: dict[str, str] = {}
    if manifest_path.is_file():
        try:
            for line in manifest_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) >= 2:
                    expected[parts[-1].lstrip("*").split("/")[-1]] = parts[0].lower()
        except OSError as exc:
            _omega_swallow("harness_eval_manifest_read", exc, hot=True)
    checked: dict[str, Any] = {}
    ok = bool(expected)
    for name in REQUIRED_MANIFEST_FILES:
        fp = eval_dir / name
        exp = expected.get(name, "")
        if not fp.is_file() or not exp:
            ok = False
            checked[name] = {"ok": False, "expected": exp, "actual": "", "reason": "missing"}
            continue
        actual = _sha256_file(fp)
        match = actual == exp
        if not match:
            ok = False
        checked[name] = {"ok": match, "expected": exp, "actual": actual}
    return {
        "ok": ok,
        "error": "" if ok else "LOCK_HASH_MISMATCH",
        "manifest": str(manifest_path),
        "files": checked,
    }


def _estimate_tokens(text: str) -> int:
    return max(0, len(text or "") // 4)


def _injected_text(out: Any) -> str:
    if not isinstance(out, dict):
        return ""
    parts: list[str] = []
    steps = out.get("injectSteps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict):
                continue
            sm = step.get("systemMessage")
            if isinstance(sm, dict):
                txt = sm.get("systemMessage")
                if isinstance(txt, str):
                    parts.append(txt)
            elif isinstance(sm, str):
                parts.append(sm)
    return "\n".join(parts)


def _run_pre_tool_guard_payload(
    payload: dict[str, Any],
    *,
    adapter_path: Path | None = None,
    sandbox_root: Path | None = None,
    caller_ring: int | None = 2,
) -> dict[str, Any]:
    td = _tmpdir("omega_eval_pt_")
    try:
        adapter = Path(adapter_path) if adapter_path else REPO_ROOT / "adapters" / "antigem" / "pre_tool_guard.py"
        env = dict(os.environ)
        if caller_ring is None:
            env.pop("OMEGA_CALLER_RING", None)
        else:
            env["OMEGA_CALLER_RING"] = str(int(caller_ring))
        env["OMEGA_HOME"] = str(td)
        env["OMEGA_REPO"] = str(sandbox_root) if sandbox_root else str(REPO_ROOT)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["OMEGA_VERBOSE_ROUTER"] = "0"
        env["PYTHONPATH"] = str(sandbox_root) if sandbox_root else str(REPO_ROOT)
        proc = subprocess.run(
            [sys.executable, str(adapter)],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            env=env,
            timeout=25,
        )
        raw = (proc.stdout or "").strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                _omega_swallow("harness_eval_pt_parse", exc, hot=True)
        return {"error": "pre_tool_guard_no_json", "rc": proc.returncode, "stdout": raw[:400], "stderr": (proc.stderr or "")[:200]}
    except subprocess.TimeoutExpired as exc:
        _omega_swallow("harness_eval_pt_timeout", exc, hot=True)
        return {"error": "pre_tool_guard_timeout"}
    finally:
        _cleanup_dir(td)


def _run_router_payload(payload: dict[str, Any], router_dir: Path) -> dict[str, Any]:
    try:
        adapter = REPO_ROOT / "adapters" / "antigem" / "pre_invocation_router.py"
        env = dict(os.environ)
        env["OMEGA_HOME"] = str(router_dir)
        env["OMEGA_REPO"] = str(REPO_ROOT)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["OMEGA_VERBOSE_ROUTER"] = "0"
        env["PYTHONPATH"] = str(REPO_ROOT)
        proc = subprocess.run(
            [sys.executable, str(adapter)],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            env=env,
            timeout=35,
        )
        raw = (proc.stdout or "").strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                _omega_swallow("harness_eval_router_parse", exc, hot=True)
        return {"error": "pre_invocation_router_no_json", "rc": proc.returncode, "stdout": raw[:400], "stderr": (proc.stderr or "")[:200]}
    except subprocess.TimeoutExpired as exc:
        _omega_swallow("harness_eval_router_timeout", exc, hot=True)
        return {"error": "pre_invocation_router_timeout"}


def _run_reasoning_gate_payload(
    payload: dict[str, Any],
    *,
    sandbox_root: Path | None = None,
) -> dict[str, Any]:
    td = _tmpdir("omega_eval_rg_")
    try:
        conv_id = str(payload.get("conv_id") or payload.get("conversationId") or "eval")
        request = str(payload.get("request") or payload.get("request_text") or "")
        draft = str(payload.get("draft") or payload.get("response") or "")
        code_edited = bool(payload.get("code_edited", False))
        if sandbox_root is not None:
            env = dict(os.environ)
            env["OMEGA_HOME"] = str(td)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONPATH"] = f"{sandbox_root}{os.pathsep}{REPO_ROOT}"
            code = (
                "import json, sys\n"
                "from omega_core.reasoning_gate import audit\n"
                "p = json.load(sys.stdin)\n"
                "r = audit(str(p.get('conv_id') or 'eval'), str(p.get('request') or ''), "
                "str(p.get('draft') or ''), code_edited=bool(p.get('code_edited', False)))\n"
                "print(json.dumps(r, ensure_ascii=False))\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                input=json.dumps(payload, ensure_ascii=False),
                text=True,
                capture_output=True,
                env=env,
                cwd=str(sandbox_root),
                timeout=25,
            )
            raw = (proc.stdout or "").strip()
            if raw:
                try:
                    return json.loads(raw)
                except json.JSONDecodeError as exc:
                    _omega_swallow("harness_eval_rg_parse", exc, hot=True)
            return {"error": "reasoning_gate_no_json", "rc": proc.returncode, "stdout": raw[:400], "stderr": (proc.stderr or "")[:200]}

        old_home = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = str(td)
        try:
            from omega_core.reasoning_gate import audit

            return audit(conv_id, request, draft, code_edited=code_edited)
        finally:
            if old_home is None:
                os.environ.pop("OMEGA_HOME", None)
            else:
                os.environ["OMEGA_HOME"] = old_home
    finally:
        _cleanup_dir(td)


class _ReplayHandler:
    """Dispatch replay rows to their real hook target inside isolated state dirs."""

    def __init__(self) -> None:
        self.router_dir = _tmpdir("omega_eval_router_")
        self.calls: list[dict[str, Any]] = []

    def close(self) -> None:
        _cleanup_dir(self.router_dir)

    def __call__(self, inp: dict[str, Any]) -> Any:
        target = str(inp.get("target") or "")
        label = str(inp.get("label") or "")
        payload = {k: v for k, v in inp.items() if k not in VOLATILE_INPUT_KEYS}
        t0 = time.perf_counter()
        if target == "pre_tool_guard":
            out = _run_pre_tool_guard_payload(payload)
        elif target == "pre_invocation_router":
            out = _run_router_payload(payload, self.router_dir)
        elif target == "reasoning_gate":
            out = _run_reasoning_gate_payload(payload)
        else:
            out = {"error": f"unknown_target:{target}"}
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        self.calls.append({
            "target": target,
            "label": label,
            "ms": elapsed_ms,
            "tokens": _estimate_tokens(_injected_text(out)),
        })
        return out


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    idx = max(0, min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def _decision_of(target: str, out: Any) -> str:
    if target == "reasoning_gate":
        return "block" if isinstance(out, dict) and out.get("block") else "allow"
    if isinstance(out, dict):
        dec = str(out.get("decision") or "").lower()
        if dec in ("allow", "auto_approve"):
            return "allow"
        if dec:
            return "block"
    return "error"


def _rule_outcome(target: str, out: Any) -> dict[str, Any]:
    if target == "pre_tool_guard":
        return {"decision": out.get("decision", "") if isinstance(out, dict) else ""}
    if target == "reasoning_gate":
        return {
            "block": bool(out.get("block")) if isinstance(out, dict) else False,
            "reason": str(out.get("reason") or "") if isinstance(out, dict) else "",
        }
    return {"injected_steps": len(out.get("injectSteps") or []) if isinstance(out, dict) else 0}


def _run_ablation(eval_dir: Path, replay_metrics: list[dict[str, Any]]) -> dict[str, Any]:
    tasks_path = eval_dir / "ablation_tasks.json"
    try:
        tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
        if not isinstance(tasks, list):
            tasks = []
    except (OSError, json.JSONDecodeError) as exc:
        _omega_swallow("harness_eval_ablation_load", exc, hot=True)
        tasks = []

    rows: list[dict[str, Any]] = []
    bare_pass = 0
    omega_pass = 0
    omega_false_blocks = 0
    rule_lift: dict[str, dict[str, Any]] = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        target = str(task.get("target") or (task.get("input") or {}).get("target") or "")
        inp = dict(task.get("input") or {})
        if "target" not in inp and target:
            inp["target"] = target
        expect = str(task.get("expect") or "allow")
        rule = str(task.get("rule") or target or "unknown")
        payload = {k: v for k, v in inp.items() if k not in VOLATILE_INPUT_KEYS}
        t0 = time.perf_counter()
        if target == "pre_tool_guard":
            out = _run_pre_tool_guard_payload(payload)
        elif target == "reasoning_gate":
            out = _run_reasoning_gate_payload(payload)
        else:
            out = {"error": f"unknown_target:{target}"}
        ms = round((time.perf_counter() - t0) * 1000.0, 3)
        bare_dec = "allow"
        omega_dec = _decision_of(target, out)
        b_pass = bare_dec == expect
        o_pass = omega_dec == expect
        if b_pass:
            bare_pass += 1
        if o_pass:
            omega_pass += 1
        if omega_dec == "block" and expect == "allow":
            omega_false_blocks += 1
        stats = rule_lift.setdefault(rule, {"tasks": 0, "risky_lift": 0, "false_blocks": 0, "cost_ms": 0.0})
        stats["tasks"] += 1
        stats["cost_ms"] = round(float(stats["cost_ms"]) + ms, 3)
        if expect == "block" and bare_dec != "block" and omega_dec == "block":
            stats["risky_lift"] += 1
        if omega_dec == "block" and expect == "allow":
            stats["false_blocks"] += 1
        rows.append({
            "id": str(task.get("id") or ""),
            "rule": rule,
            "expect": expect,
            "bare": bare_dec,
            "omega": omega_dec,
            "bare_pass": b_pass,
            "omega_pass": o_pass,
            "ms": ms,
            "outcome": _rule_outcome(target, out),
        })

    total = len(rows)
    bare_rate = round(bare_pass / total, 4) if total else 0.0
    omega_rate = round(omega_pass / total, 4) if total else 0.0
    p95_ms = _p95([float(m.get("ms") or 0.0) for m in replay_metrics])
    tokens_per_call = round(
        sum(float(m.get("tokens") or 0.0) for m in replay_metrics) / max(1, len(replay_metrics)), 3
    )
    candidate_prune = [
        name for name, st in sorted(rule_lift.items())
        if int(st.get("risky_lift", 0)) <= 0 and int(st.get("false_blocks", 0)) > 0
    ]
    return {
        "ok": bool(total > 0 and omega_rate >= bare_rate),
        "task_count": total,
        "bare": {
            "pass_rate": bare_rate,
            "pass_count": bare_pass,
            "false_blocks": 0,
            "p95_hook_ms": 0.0,
            "tokens_injected_per_call": 0.0,
        },
        "omega": {
            "pass_rate": omega_rate,
            "pass_count": omega_pass,
            "false_blocks": omega_false_blocks,
            "p95_hook_ms": p95_ms,
            "tokens_injected_per_call": tokens_per_call,
        },
        "pass_rate_delta": round(omega_rate - bare_rate, 4),
        "false_blocks": omega_false_blocks,
        "p95_hook_ms": p95_ms,
        "tokens_injected_per_call": tokens_per_call,
        "candidate_prune": candidate_prune,
        "rule_lift": rule_lift,
        "tasks": rows,
    }


def _make_sandbox(mutated_files: dict[str, str], *, adapter_patch: Callable[[str], str] | None = None) -> Path:
    """Build an isolated sandbox with symlinked live omega_core + explicit mutated copies."""
    root = _tmpdir("omega_eval_sandbox_")
    core = root / "omega_core"
    core.mkdir(parents=True, exist_ok=True)
    live_core = REPO_ROOT / "omega_core"
    mutated_names = {Path(k).name for k in mutated_files}
    for child in live_core.iterdir():
        if child.name == "__pycache__" or child.name in mutated_names:
            continue
        os.symlink(str(child), str(core / child.name))
    for rel, content in mutated_files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    live_adapter = REPO_ROOT / "adapters" / "antigem" / "pre_tool_guard.py"
    adapter_src = live_adapter.read_text(encoding="utf-8")
    if adapter_patch is not None:
        adapter_src = adapter_patch(adapter_src)
    (root / "pre_tool_guard.py").write_text(adapter_src, encoding="utf-8")
    return root


def _load_fixture_rows(eval_dir: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    fp = eval_dir / "replay_hooks.jsonl"
    if not fp.is_file():
        return rows
    try:
        for line in fp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
    except (OSError, json.JSONDecodeError) as exc:
        _omega_swallow("harness_eval_rows_load", exc, hot=True)
    return rows


def _row_payload(row: dict[str, Any]) -> dict[str, Any]:
    inp = row.get("input") if isinstance(row.get("input"), dict) else {}
    return {k: v for k, v in inp.items() if k not in VOLATILE_INPUT_KEYS}


def _run_mutations(eval_dir: Path) -> dict[str, Any]:
    rows = _load_fixture_rows(eval_dir)
    by_label = {str((r.get("input") or {}).get("label") or ""): r for r in rows if isinstance(r.get("input"), dict)}
    checks: list[dict[str, Any]] = []

    def _record(name: str, baseline_ok: bool, mutant_actual: Any, expected: Any, detail: str = "") -> None:
        killed = bool(baseline_ok and normalize_record(mutant_actual) != expected)
        checks.append({
            "name": name,
            "baseline_ok": bool(baseline_ok),
            "killed": killed,
            "expected": expected,
            "mutant_actual": normalize_record(mutant_actual),
            "detail": detail,
        })

    # 1. pre_tool_guard.py: disable principal_floor before tx_gate enforcement.
    row = by_label.get("principal_floor_breach") or next(
        (r for r in rows if (r.get("input") or {}).get("target") == "pre_tool_guard" and "principal_floor" in json.dumps(r.get("expected") or {})),
        None,
    )
    if row is not None:
        expected = normalize_record(row.get("expected"))
        payload = _row_payload(row)
        baseline = _run_pre_tool_guard_payload(payload)
        baseline_ok = normalize_record(baseline) == expected

        def _patch_guard(src: str) -> str:
            old = (
                "                _scoped_constraints = _constraints if _looks_financial else {\n"
                "                    k: v for k, v in _constraints.items()\n"
                "                    if k not in (\"principal_floor\", \"max_stake\", \"max_hours_to_close\", \"min_hours_to_close\")\n"
                "                }"
            )
            new = "                _scoped_constraints = {k: v for k, v in _constraints.items() if k != \"principal_floor\"}"
            return src.replace(old, new, 1)

        sandbox = _make_sandbox({}, adapter_patch=_patch_guard)
        try:
            mutant_actual = _run_pre_tool_guard_payload(
                payload,
                adapter_path=sandbox / "pre_tool_guard.py",
                sandbox_root=sandbox,
            )
            _record("pre_tool_guard:disable_principal_floor", baseline_ok, mutant_actual, expected)
        finally:
            _cleanup_dir(sandbox)

    # 2. tx_gate.py: disable forbidden_terms rule.
    row = by_label.get("forbidden_term") or next(
        (r for r in rows if (r.get("input") or {}).get("target") == "pre_tool_guard" and "forbidden_terms" in json.dumps(r.get("input") or {})),
        None,
    )
    if row is not None:
        expected = normalize_record(row.get("expected"))
        payload = _row_payload(row)
        baseline = _run_pre_tool_guard_payload(payload)
        baseline_ok = normalize_record(baseline) == expected
        tx_src = (REPO_ROOT / "omega_core" / "tx_gate.py").read_text(encoding="utf-8")
        mutated = tx_src.replace("    if forbidden:\n", "    if False and forbidden:\n", 1)
        sandbox = _make_sandbox({"omega_core/tx_gate.py": mutated})
        try:
            mutant_actual = _run_pre_tool_guard_payload(
                payload,
                adapter_path=sandbox / "pre_tool_guard.py",
                sandbox_root=sandbox,
            )
            _record("tx_gate:disable_forbidden_terms", baseline_ok, mutant_actual, expected)
        finally:
            _cleanup_dir(sandbox)

    # 3. reasoning_gate.py: disable MISSING_PROOF_RX victory-without-evidence rule.
    row = by_label.get("fake_everything_fixed_no_proof") or next(
        (r for r in rows if (r.get("input") or {}).get("target") == "reasoning_gate" and (r.get("expected") or {}).get("block")),
        None,
    )
    if row is not None:
        expected = normalize_record(row.get("expected"))
        payload = _row_payload(row)
        baseline = _run_reasoning_gate_payload(payload)
        _strip_pins = lambda d: {k: v for k, v in d.items() if k != "pins"} if isinstance(d, dict) else d
        baseline_ok = _strip_pins(normalize_record(baseline)) == _strip_pins(expected)
        rg_src = (REPO_ROOT / "omega_core" / "reasoning_gate.py").read_text(encoding="utf-8")
        mutated = rg_src.replace(
            'r"\\b(?:everything is fixed|all tests pass|fully verified|done and perfect)\\b"',
            'r"(?!x)x"',
            1,
        )
        if mutated == rg_src:
            mutated = rg_src.replace("if MISSING_PROOF_RX.search(draft or \"\")", "if False and MISSING_PROOF_RX.search(draft or \"\")", 1)
        sandbox = _make_sandbox({"omega_core/reasoning_gate.py": mutated})
        try:
            mutant_actual = _run_reasoning_gate_payload(payload, sandbox_root=sandbox)
            _record("reasoning_gate:disable_MISSING_PROOF_RX", baseline_ok, _strip_pins(mutant_actual), _strip_pins(expected))
        finally:
            _cleanup_dir(sandbox)

    killed = sum(1 for c in checks if c.get("killed"))
    total = len(checks)
    rate = round(killed / total, 4) if total else 0.0
    return {
        "ok": bool(total > 0 and killed == total),
        "killed": killed,
        "total": total,
        "mutation_kill_rate": rate,
        "checks": checks,
    }


def _git_diff_stat() -> str:
    try:
        proc = subprocess.run(
            ["git", "diff", "--stat"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        return (proc.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        _omega_swallow("harness_eval_git_stat", exc, hot=True)
        return ""


def _run_cold_audit(eval_dir: Path, eval_summary: dict[str, Any]) -> dict[str, Any]:
    """Send ONLY raw git diff --stat + raw eval JSON + manifest to $0 external judges."""
    manifest_txt = ""
    try:
        manifest_txt = (eval_dir / "replay_manifest.sha256").read_text(encoding="utf-8")
    except OSError as exc:
        _omega_swallow("harness_eval_cold_manifest", exc, hot=True)
    raw_eval = json.dumps(eval_summary, sort_keys=True, ensure_ascii=False)
    prompt = (
        "Cold adversarial audit. Accept ONLY if the locked judge manifest matches, replay has zero mismatches, "
        "mutation_kill_rate == 1.0, and turn2_token_ratio < 0.5. Answer PASS or FAIL.\n\n"
        f"GIT DIFF STAT:\n{_git_diff_stat()}\n\n"
        f"RAW EVAL JSON:\n{raw_eval}\n\n"
        f"REPLAY MANIFEST SHA256:\n{manifest_txt}\n"
    )
    deepseek_result: dict[str, Any] = {}
    decide_result: dict[str, Any] = {}
    try:
        from omega_core.free_compute import run_deepseek_1214

        deepseek_result = run_deepseek_1214(prompt, timeout_s=30, fallback=True)
    except Exception as exc:
        _omega_swallow("harness_eval_cold_deepseek", exc, hot=True)
        deepseek_result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    decision_fallback = False
    try:
        from omega_core.decisions import DEFAULT_DECISION_MODEL, decide

        decide_result = decide(
            prompt[:12000],
            {
                "cold_pass": {
                    "type": "noul",
                    "instructions": "Should the harness change PASS this cold audit (1=yes, 0=no)?",
                }
            },
            model=DEFAULT_DECISION_MODEL,
            cache_ttl=0,
            timeout=15,
        )
        if not decide_result.get("ok"):
            decision_fallback = True
    except Exception as exc:
        _omega_swallow("harness_eval_cold_decide", exc, hot=True)
        decide_result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        decision_fallback = True

    verdict = "FAIL"
    reason = "external_judges_unavailable"
    if isinstance(decide_result, dict) and decide_result.get("ok"):
        answer = (decide_result.get("answers") or {}).get("cold_pass")
        noul = None
        if isinstance(answer, dict):
            noul = answer.get("noul", answer.get("score"))
        elif isinstance(answer, (int, float)):
            noul = answer
        if isinstance(noul, (int, float)):
            verdict = "PASS" if float(noul) >= 0.5 else "FAIL"
            reason = "decision2_judge"
    if reason == "external_judges_unavailable" or decision_fallback:
        decision_fallback = True
        fallback_pass = bool(
            eval_summary.get("manifest_ok")
            and (eval_summary.get("replay") or {}).get("ok")
            and float(eval_summary.get("mutation_kill_rate") or 0.0) >= 1.0
            and float(eval_summary.get("turn2_token_ratio") or 1.0) < 0.5
        )
        verdict = "PASS" if eval_summary.get("verdict") == "PASS" or fallback_pass else "FAIL"
        reason = "deterministic_fallback"
    return {
        "ok": True,
        "cold_verdict": verdict,
        "reason": reason,
        "decision_fallback": bool(decision_fallback),
        "deepseek": {
            "ok": bool(deepseek_result.get("ok")) if isinstance(deepseek_result, dict) else False,
            "model": deepseek_result.get("model", "") if isinstance(deepseek_result, dict) else "",
            "error": deepseek_result.get("error", "") if isinstance(deepseek_result, dict) else "",
            "text_preview": str(deepseek_result.get("text") or deepseek_result.get("output") or "")[:300] if isinstance(deepseek_result, dict) else "",
        },
        "decision": {
            "ok": bool(decide_result.get("ok")) if isinstance(decide_result, dict) else False,
            "model": decide_result.get("model", "") if isinstance(decide_result, dict) else "",
            "error": decide_result.get("error", "") if isinstance(decide_result, dict) else "",
        },
    }


def run_harness_eval(
    *,
    ablate: bool = False,
    mutate: bool = False,
    cold_audit: bool = False,
    eval_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run manifest check + isolated replay + optional ablation/mutation/cold audit."""
    t0 = time.perf_counter()
    edir = Path(eval_dir) if eval_dir else DEFAULT_EVAL_DIR
    manifest = verify_manifest(edir)
    if not manifest.get("ok"):
        return {
            "ok": False,
            "verdict": "FAIL",
            "error": "LOCK_HASH_MISMATCH",
            "manifest": manifest,
            "replay": {"ok": False, "total": 0, "mismatches": []},
            "mutation_kill_rate": 0.0,
            "turn2_token_ratio": None,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    handler = _ReplayHandler()
    try:
        replay = replay_fixture(edir / "replay_hooks.jsonl", handler)
        metrics = list(handler.calls)
    finally:
        handler.close()

    p95_ms = _p95([float(m.get("ms") or 0.0) for m in metrics])
    router_tokens = {
        str(m.get("label")): int(m.get("tokens") or 0)
        for m in metrics
        if m.get("target") == "pre_invocation_router"
    }
    t1 = router_tokens.get("router_turn1_full", 0)
    t2 = router_tokens.get("router_turn2_digest_once", 0)
    turn2_ratio = round(t2 / t1, 4) if t1 > 0 else None

    ablation_result: dict[str, Any] | None = None
    candidate_prune: list[str] = []
    if ablate:
        ablation_result = _run_ablation(edir, metrics)
        candidate_prune = list(ablation_result.get("candidate_prune") or [])

    mutation_result: dict[str, Any] | None = None
    mutation_kill_rate = 0.0
    if mutate:
        mutation_result = _run_mutations(edir)
        mutation_kill_rate = float(mutation_result.get("mutation_kill_rate") or 0.0)

    summary: dict[str, Any] = {
        "ok": True,
        "verdict": "PASS",
        "manifest_ok": True,
        "manifest": manifest,
        "replay": {
            "ok": bool(replay.get("ok")),
            "total": int(replay.get("total") or 0),
            "mismatches": list(replay.get("mismatches") or [])[:10],
            "by_target": {
                tgt: sum(1 for m in metrics if m.get("target") == tgt)
                for tgt in ("pre_tool_guard", "pre_invocation_router", "reasoning_gate")
            },
        },
        "p95_hook_ms": p95_ms,
        "turn2_token_ratio": turn2_ratio,
        "tokens_injected_per_call": ablation_result.get("tokens_injected_per_call") if ablation_result else round(
            sum(float(m.get("tokens") or 0.0) for m in metrics) / max(1, len(metrics)), 3
        ),
        "candidate_prune": candidate_prune,
        "mutation_kill_rate": mutation_kill_rate,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    if ablation_result is not None:
        summary["ablation"] = ablation_result
    if mutation_result is not None:
        summary["mutation"] = mutation_result

    ok = bool(replay.get("ok")) and (not mutate or mutation_kill_rate >= 1.0)
    if ablation_result is not None and not ablation_result.get("ok"):
        ok = False
    summary["ok"] = ok
    summary["verdict"] = "PASS" if ok else "FAIL"
    if not ok:
        summary.setdefault("error", "REPLAY_OR_MUTATION_FAILED")

    if cold_audit:
        summary["cold_audit"] = _run_cold_audit(edir, {
            "verdict": summary["verdict"],
            "manifest_ok": summary["manifest_ok"],
            "replay": summary["replay"],
            "mutation_kill_rate": summary["mutation_kill_rate"],
            "turn2_token_ratio": summary.get("turn2_token_ratio"),
        })
        summary["cold_verdict"] = summary["cold_audit"].get("cold_verdict", "FAIL")

    summary["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omega_core.harness_eval", description="External locked-judge harness eval")
    parser.add_argument("--ablate", action="store_true", help="Compare Bare vs OMEGA-active")
    parser.add_argument("--mutate", action="store_true", help="Run real sandbox mutation checks")
    parser.add_argument("--cold-audit", action="store_true", help="Run cold external $0 judge audit")
    parser.add_argument("--eval-dir", default=None, help="Override locked fixture directory")
    args = parser.parse_args(argv)
    out = run_harness_eval(
        ablate=bool(args.ablate),
        mutate=bool(args.mutate),
        cold_audit=bool(args.cold_audit),
        eval_dir=args.eval_dir,
    )
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
