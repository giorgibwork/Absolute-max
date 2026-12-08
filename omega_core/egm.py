"""OMEGA APEX v10.5 — Elephant-Goldfish Model (EGM) Design Gate & Autonomous Self-Evolving Loop.

Implements Google's Oct 2026 Elephant-Goldfish Model (EGM):
- Elephant: Context-rich design spec drafted BEFORE coding.
- Goldfish (`omega egm`): Zero-context stateless hostile architect review via live $0 Gemini 3 REST API,
  catching unstated assumptions, Android/Termux traps, race conditions, and over-engineering BEFORE code is written.
- Autonomous Evolution Loop (`omega evolve-loop`): Runs preflight + circular-import check + replay-gate +
  fresh-context `omega critic --llm` over real `git diff`, logging P0/P1 scar tissue into MemoHarness automatically.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from omega_core.critic import (
    REST_CRITIC_CHAIN,
    _extract_json_obj,
    _load_gemini_api_key,
    critique_response,
)
from omega_core.errors import swallow as _omega_swallow

EGM_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["APPROVE", "REVISE", "REDESIGN"]},
        "risk_score": {"type": "number"},
        "ambition_score": {"type": "number"},
        "fatal_flaws": {"type": "array", "items": {"type": "string"}},
        "hidden_assumptions": {"type": "array", "items": {"type": "string"}},
        "android_traps": {"type": "array", "items": {"type": "string"}},
        "simpler_alternative": {"type": "string"},
        "required_changes": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["decision", "risk_score", "fatal_flaws", "hidden_assumptions", "required_changes", "summary"],
}


def _build_goldfish_prompt(spec_text: str, goal: str = "") -> str:
    return f"""ROLE: ZERO-CONTEXT GOLDFISH HOSTILE ARCHITECT (Google Elephant-Goldfish Model).
You have ZERO memory of the brainstorming chat that produced the spec below. Your ONLY job is to tear this design spec apart BEFORE a single line of code is written.

TARGET ENVIRONMENT: POCO F6 Pro (Android 16 / Termux aarch64, Bionic libc — NO /tmp, NO /bin/sh, NO /etc/resolv.conf, NO glibc dynamic linker, NO root/su without user permission, $0 budget).

HUNT RUTHLESSLY FOR:
1. Fatal architectural flaws, race conditions, security bypasses, or silent failure paths.
2. Unstated/hidden assumptions the Elephant took for granted.
3. Android/Termux Bionic traps (musl DNS, glibc binaries, pipe 64KB stalls, SQLite locking).
4. Radical subtraction opportunities: where a 10x simpler design beats over-engineering.
5. AMBITION & FIND-A-WAY GATE (1-10 `ambition_score`): REDESIGN any timid 10% incremental patch or premature surrender to platform walls when a 10x-100x $0 paradigm shift exists (native clang/NEON, $0 GitHub Actions Ubuntu offload, $0 Gemini multimodal, pure-stdlib engine).
6. Return ONLY valid JSON matching the schema. APPROVE only if genuinely airtight AND high-leverage.

<GOAL>
{(goal or 'Design review')[:800]}
</GOAL>

<DESIGN_SPEC>
{spec_text[:12000]}
</DESIGN_SPEC>
"""


def run_egm_gate(spec_source: str, *, goal: str = "", timeout_s: int = 35) -> dict[str, Any]:
    """Run a zero-context Goldfish architectural review on a spec file path or raw spec text."""
    t0 = time.perf_counter()
    p = Path(os.path.expanduser(spec_source))
    if len(spec_source) < 300 and p.is_file():
        spec_text = p.read_text(encoding="utf-8", errors="ignore")
        spec_label = str(p)
    else:
        spec_text = spec_source
        spec_label = "<inline_spec>"

    if len(spec_text.strip()) < 20:
        return {"ok": False, "error": "spec_too_short", "decision": "REVISE"}

    # Deterministic pre-checks (0ms floor: catch Android traps even if API is offline)
    det_traps: list[str] = []
    if "/tmp/" in spec_text and "$TMPDIR" not in spec_text:
        det_traps.append("Spec references /tmp/ without $TMPDIR (fails on Android/Termux).")
    if "/bin/sh" in spec_text:
        det_traps.append("Spec references /bin/sh (does not exist on Android/Termux).")
    if "except Exception: pass" in spec_text or "except: pass" in spec_text:
        det_traps.append("Spec includes silent exception swallow (violates OMEGA v10 errors.swallow invariant).")

    api_key = _load_gemini_api_key()
    prompt = _build_goldfish_prompt(spec_text, goal=goal)
    llm_res: dict[str, Any] | None = None
    model_used = "deterministic_egm_floor"
    errors: list[str] = []

    if api_key:
        for base_model in REST_CRITIC_CHAIN:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{base_model}:generateContent"
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "responseJsonSchema": EGM_JSON_SCHEMA,
                    "temperature": 0.15,
                },
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    body = json.loads(resp.read().decode("utf-8", errors="replace"))
                cands = body.get("candidates") or []
                parts = (((cands[0] if cands else {}).get("content") or {}).get("parts") or [])
                txt = "".join(str(x.get("text") or "") for x in parts if isinstance(x, dict) and not x.get("thought")).strip()
                parsed = _extract_json_obj(txt)
                if isinstance(parsed, dict) and parsed.get("decision") in ("APPROVE", "REVISE", "REDESIGN"):
                    llm_res = parsed
                    model_used = base_model
                    break
                errors.append(f"{base_model}:invalid_json")
            except urllib.error.HTTPError as e:
                errors.append(f"{base_model}:http_{e.code}")
                if e.code in (401, 403):
                    break
            except Exception as e:
                errors.append(f"{base_model}:{type(e).__name__}")

    if llm_res:
        traps = list(dict.fromkeys(det_traps + list(llm_res.get("android_traps") or [])))
        decision = str(llm_res["decision"])
        if det_traps and decision == "APPROVE":
            decision = "REVISE"
        out = {
            "ok": True,
            "mode": "egm_goldfish_rest",
            "model": model_used,
            "spec": spec_label,
            "decision": decision,
            "risk_score": float(llm_res.get("risk_score", 0.5)),
            "fatal_flaws": list(llm_res.get("fatal_flaws") or []),
            "hidden_assumptions": list(llm_res.get("hidden_assumptions") or []),
            "android_traps": traps,
            "simpler_alternative": str(llm_res.get("simpler_alternative") or ""),
            "required_changes": list(llm_res.get("required_changes") or []),
            "summary": str(llm_res.get("summary") or ""),
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    else:
        out = {
            "ok": True,
            "mode": "egm_deterministic_fallback",
            "model": model_used,
            "spec": spec_label,
            "decision": "REVISE" if det_traps else "APPROVE",
            "risk_score": 0.7 if det_traps else 0.2,
            "fatal_flaws": [],
            "hidden_assumptions": [],
            "android_traps": det_traps,
            "simpler_alternative": "",
            "required_changes": det_traps,
            "summary": "Deterministic EGM floor only (LLM unavailable)." if errors else "Deterministic EGM floor passed.",
            "llm_errors": errors,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    # Auto-record fatal flaws / Android traps into MemoHarness for cross-session evolution
    if out["fatal_flaws"] or out["android_traps"]:
        try:
            from omega_core.power_tools import episode_add
            lesson = " | ".join(out["fatal_flaws"][:2] + out["android_traps"][:2])[:300]
            episode_add(
                "egm_goldfish",
                goal=(goal or f"EGM review {Path(spec_label).name}")[:140],
                strategy=f"Goldfish pre-code review ({model_used}) caught design risks before coding",
                outcome=out["decision"].lower(),
                tools_used="omega-egm",
                lesson=lesson,
            )
        except Exception as _exc:
            _omega_swallow("egm", _exc, hot=True)

    return out


def goldfish_diff_review(
    diff_text: str,
    test_output: str = "",
    *,
    use_llm: bool = True,
    timeout_s: int = 25,
) -> dict[str, Any]:
    """Zero-context Goldfish diff reviewer: sees ONLY git diff + test output before cycle promotion."""
    spec = (
        "TASK: ZERO-CONTEXT DIFF PROMOTION REVIEW.\n"
        "You see ONLY the candidate git diff and test output below. Hunt strictly for regressions, "
        "silent failures, security bypasses, Android/Termux traps, or broken edge cases.\n\n"
        f"<GIT_DIFF>\n{(diff_text or '')[:8000]}\n</GIT_DIFF>\n\n"
        f"<TEST_OUTPUT>\n{(test_output or '(none)')[:2500]}\n</TEST_OUTPUT>\n"
    )
    if not use_llm:
        from unittest.mock import patch
        with patch("omega_core.egm._load_gemini_api_key", return_value=""):
            return run_egm_gate(spec, goal="Pre-promotion Goldfish diff review", timeout_s=timeout_s)
    return run_egm_gate(spec, goal="Pre-promotion Goldfish diff review", timeout_s=timeout_s)


def run_evolve_loop(
    *,
    repo_dir: str = "",
    base_ref: str = "HEAD~1",
    request: str = "",
    use_llm: bool = True,
) -> dict[str, Any]:
    """Autonomous Self-Evolving Code Loop: diff -> preflight -> code-metrics -> replay-gate -> fresh Gemini critic."""
    t0 = time.perf_counter()
    root = os.path.expanduser(repo_dir) if repo_dir else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # 1. Gather real git diff (working tree if dirty, else base_ref..HEAD)
    st = subprocess.run(["git", "-C", root, "status", "--porcelain"], capture_output=True, text=True, timeout=10)
    dirty = bool((st.stdout or "").strip())
    diff_cmd = ["git", "-C", root, "diff", "HEAD"] if dirty else ["git", "-C", root, "diff", f"{base_ref}..HEAD"]
    df = subprocess.run(diff_cmd, capture_output=True, text=True, timeout=15)
    diff_txt = (df.stdout or "")[:9000]
    stat_cmd = ["git", "-C", root, "diff", "--stat", "HEAD"] if dirty else ["git", "-C", root, "diff", "--stat", f"{base_ref}..HEAD"]
    diff_stat = (subprocess.run(stat_cmd, capture_output=True, text=True, timeout=10).stdout or "").strip()

    # 2. Run preflight + replay-gate + circular-import check
    from omega_core.oss_arsenal import code_metrics
    from omega_core.power_tools import preflight_check
    from omega_core.self_heal import check_cold_start_parity, run_benign_replay_gate

    pf = preflight_check()
    rg = run_benign_replay_gate(include_live_audit=False, test_native_binary=True)
    cm = code_metrics(os.path.join(root, "omega_core"))
    par = check_cold_start_parity(auto_heal=False)
    cycles = (cm.get("python_graph") or {}).get("circular_imports") or []
    untracked = [l[3:] for l in (st.stdout or "").splitlines() if l.startswith("?? ")]

    # 3. Feed REAL diff + untracked new modules + parity + gate telemetry to fresh-context Gemini 3 skeptic
    audit_draft = f"""DIFF_STAT:
{diff_stat}
NEW_FILES: {untracked[:20]}

PREFLIGHT: ok={pf.get('ok')} errors={pf.get('compile_errors')} ruff={pf.get('ruff_runtime_errors')}
REPLAY_GATE: ok={rg.get('ok')} fp={len(rg.get('false_positives', []))} fn={len(rg.get('false_negatives', []))}
CROSS_CHAT_PARITY: ok={par.get('ok')} issues={par.get('issues')}
CIRCULAR_IMPORTS: {len(cycles)} ({cycles[:3]})

ACTUAL_DIFF:
{diff_txt}"""
    user_req = request or f"Audit real code changes ({diff_stat.splitlines()[-1] if diff_stat else 'no diff'}) for P0/P1 bugs, regressions, Android traps, and missing tests."
    critic_res = critique_response(
        user_req,
        audit_draft,
        tool_events=[f"preflight={pf.get('ok')}", f"replay_gate={rg.get('ok')}", f"cycles={len(cycles)}"],
        failed_tools=(["preflight"] if not pf.get("ok") else []) + (["replay_gate"] if not rg.get("ok") else []),
        verification_ran=True,
        code_edited=bool(diff_txt),
        tests_passed=bool(pf.get("ok") and rg.get("ok")),
        use_llm=use_llm,
    )

    overall_ok = bool(pf.get("ok") and rg.get("ok") and critic_res.get("verdict") == "PASS")
    return {
        "ok": overall_ok,
        "scope": "working_tree" if dirty else f"{base_ref}..HEAD",
        "diff_stat": diff_stat,
        "gates": {
            "preflight_ok": pf.get("ok"),
            "replay_gate_ok": rg.get("ok"),
            "circular_imports_count": len(cycles),
        },
        "critic": {
            "verdict": critic_res.get("verdict"),
            "mode": critic_res.get("mode"),
            "model": critic_res.get("critic_model"),
            "score": critic_res.get("score"),
            "missed_requirements": critic_res.get("missed_requirements"),
            "unverified_claims": critic_res.get("unverified_claims"),
            "defects": critic_res.get("defects"),
            "critique": critic_res.get("critique"),
        },
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
