"""Enforced Cognitive Protocol: physically forces LLMs through Wave-2 frontier engines.

Instead of asking a model nicely in a system prompt (which models routinely ignore),
this module enforces hard code-level gates across four stages:
  1. ReDNA goal-free, failure-free divergence (goal string physically withheld!)
     + Divergence Momentum filtering + Epistemic Verbalization retry on slop.
     Automatically fails over across distinct models if the primary returns 503/timeout.
  2. WorldEvolver prior-mismatch injection + constrained mechanism narrowing.
  3. Multi-model debate across distinct backends (direct HTTP for Gemini, local llama,
     llm7, and Kilo Gateway; opencode CLI fallback only when required) +
     Model Specializer 4-reason non-LLM Hard-Veto Auditor (arXiv:2612.25603) +
     Minority Sentinel non-LLM audit.
  4. Near-Miss Hack / schema gate + outcome-grounded reliability recording.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from omega_core import belief_calibrator as bc
from omega_core import decisions as dec
from omega_core import minority_sentinel as ms
from omega_core import redna_diverge as rd
from omega_core import tool_chain_router as tr
from omega_core import world_evolver as we

_JSON_DEC = json.JSONDecoder()
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_OPENCODE_LOCK = threading.Lock()

KILO_GATEWAY_URL = "https://api.kilo.ai/api/gateway/chat/completions"

DEFAULT_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-helium",
    "opencode/deepseek-v4.1-flash-free",
    "kilo/openrouter/free",
)

_LEAKAGE_PATTERNS = (
    re.compile(r"\btrain(?:ing)?\s+on\s+(?:the\s+)?test\b", re.I),
    re.compile(r"\beval(?:uate|uating)?\s+on\s+(?:the\s+)?train(?:ing)?\b", re.I),
    re.compile(r"\bno\s+hold[- ]?out\b", re.I),
    re.compile(r"\bpeek(?:ing)?\s+at\s+(?:the\s+)?test\b", re.I),
    re.compile(r"\bduplicate(?:s|d)?\s+across\s+splits?\b", re.I),
)
_BASELINE_TERMS = ("baseline", "untuned", "prior", "current", "existing", "before", "compare", "vs", "versus", "fallback", "risk", "momentum=")
_NUM_CLAIM_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|ms|s|x|pts|points|gb|mb|kb)\b", re.I)


def _load_env_key(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    ep = Path.home() / ".omega_env"
    if ep.is_file():
        for ln in ep.read_text(encoding="utf-8", errors="ignore").splitlines():
            if f"{name}=" in ln and not ln.lstrip().startswith("#"):
                return ln.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _resolve_opencode_bin() -> str:
    """Resolve the runnable opencode launcher (avoid raw glibc ELF on Android)."""
    candidates = [
        os.environ.get("OPENCODE_BIN", "").strip(),
        str(Path(os.environ.get("PREFIX", "/data/data/ai.antigem/files/usr")) / "bin" / "opencode"),
        "/data/data/ai.antigem/files/usr/bin/opencode",
        shutil.which("opencode") or "",
        str(Path.home() / ".opencode" / "bin" / "opencode"),
    ]
    raw_elf = str(Path.home() / ".opencode" / "bin" / "opencode")
    for c in candidates:
        if c and c != raw_elf and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return "opencode"


def _extract_json(text: str) -> dict[str, Any] | list[Any] | None:
    s = (text or "").strip()
    if not s:
        return None
    for opener in ("{", "["):
        pos = s.find(opener)
        while pos != -1:
            try:
                obj, _ = _JSON_DEC.raw_decode(s, pos)
                if isinstance(obj, (dict, list)):
                    return obj
            except json.JSONDecodeError:
                pass
            pos = s.find(opener, pos + 1)
    return None


def audit_specializer_gates(
    answer: str,
    rationale: str,
    falsification_test: str,
    *,
    allowed_context: str = "",
    forbidden_terms: list[str] | None = None,
) -> dict[str, Any]:
    """Non-LLM 4-reason Hard-Veto Auditor inspired by Google Research Model Specializer (arXiv:2612.25603).

    Veto reasons:
      - unsupported_claims: missing falsification test or fabricated ungrounded numeric claims
      - data_leakage: train-on-test / eval-on-train / missing-holdout patterns
      - baseline_omission: no baseline, comparison, prior, or risk anchor present
      - prompt_contradiction: violates explicit forbidden_terms or outputs blind ABORT
    """
    full = f"{answer}\n{rationale}\n{falsification_test}".strip()
    low = full.lower()
    ctx_low = (allowed_context or "").lower()
    vetoes: list[str] = []
    details: dict[str, Any] = {}

    # 1. Prompt contradiction (hard stop)
    hits_forbid = [t for t in (forbidden_terms or []) if t.strip() and t.strip().lower() in low]
    if answer.strip().upper() == "ABORT":
        hits_forbid.append("BLIND_ABORT")
    if hits_forbid:
        vetoes.append("prompt_contradiction")
        details["prompt_contradiction"] = hits_forbid

    # 2. Data leakage
    leak_hits = [p.pattern for p in _LEAKAGE_PATTERNS if p.search(full)]
    if leak_hits:
        vetoes.append("data_leakage")
        details["data_leakage"] = leak_hits

    # 3. Baseline omission
    if not any(term in low for term in _BASELINE_TERMS):
        vetoes.append("baseline_omission")
        details["baseline_omission"] = "missing baseline/comparison/risk anchor"

    # 4. Unsupported claims (must include a runnable/falsifiable check; flag ungrounded exact stats when excessive)
    unsup: list[str] = []
    if len((falsification_test or "").strip()) < 10:
        unsup.append("missing_falsification_test")
    # Check specific decimal % / ms claims not present in context (allow small counts like 2s, 1-command)
    claimed_nums = _NUM_CLAIM_RE.findall(rationale or "")
    ungrounded = [n for n in claimed_nums if "." in n and n.lower() not in ctx_low]
    if len(ungrounded) >= 4:
        unsup.append(f"excess_ungrounded_metrics:{ungrounded[:4]}")
    if unsup:
        vetoes.append("unsupported_claims")
        details["unsupported_claims"] = unsup

    return {
        "passed": len(vetoes) == 0,
        "vetoed": len(vetoes) > 0,
        "veto_reasons": vetoes,
        "details": details,
    }


def _call_kilo_direct(model_id: str, prompt: str, *, max_tokens: int, timeout_s: float) -> dict[str, Any]:
    """Direct OpenAI-compatible HTTP call to Kilo Gateway (no CLI-to-CLI spawning)."""
    t0 = time.monotonic()
    headers = {"Content-Type": "application/json", "User-Agent": "omega-enforced-think/2.0"}
    api_key = _load_env_key("KILO_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = json.dumps({
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.3,
    }).encode()
    req = urllib.request.Request(KILO_GATEWAY_URL, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        txt = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return {"ok": bool(txt), "model": f"kilo/{model_id}", "transport": "kilo_direct_http", "text": txt, "ms": round((time.monotonic() - t0) * 1000, 1), "error": "" if txt else "empty"}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:140]
        return {"ok": False, "model": f"kilo/{model_id}", "transport": "kilo_direct_http", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"HTTP {exc.code}: {err_body}"}
    except Exception as exc:
        return {"ok": False, "model": f"kilo/{model_id}", "transport": "kilo_direct_http", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}


def call_model(model_spec: str, prompt: str, *, max_tokens: int = 384, timeout_s: float = 20.0) -> dict[str, Any]:
    """Call one concrete model preferring direct HTTP over CLI-to-CLI spawning."""
    t0 = time.monotonic()
    spec = (model_spec or "").strip()
    try:
        if spec in {"gemini-helium", "gemini-3.5-flash-lite", "gemini-4-neon"}:
            key = _load_env_key("GEMINI_API_KEY")
            if not key:
                return {"ok": False, "model": spec, "transport": "gemini_rest", "text": "", "ms": 0.0, "error": "missing_gemini_key"}
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{spec}:generateContent"
            cfg: dict[str, Any] = {"maxOutputTokens": max(256, int(max_tokens)), "temperature": 0.3}
            if spec == "gemini-helium":
                cfg["maxOutputTokens"] = max(1024, int(max_tokens))
            body = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg}).encode()
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
            return {"ok": bool(text), "model": spec, "transport": "gemini_rest", "text": text, "ms": round((time.monotonic() - t0) * 1000, 1), "error": "" if text else "empty"}

        if spec == "local_omega_llm":
            payload = {
                "model": "qwen3-local",
                "messages": [{"role": "user", "content": f"/no_think\n{prompt}"}],
                "max_tokens": max_tokens,
                "temperature": 0.3,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            req = urllib.request.Request(
                "http://127.0.0.1:8080/v1/chat/completions",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            txt = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            return {"ok": bool(txt), "model": spec, "transport": "local_http", "text": txt, "ms": round((time.monotonic() - t0) * 1000, 1), "error": "" if txt else "empty"}

        if spec == "llm7_io":
            payload = {
                "model": "default",
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "temperature": 0.3,
            }
            req = urllib.request.Request(
                "https://api.llm7.io/v1/chat/completions",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "omega-enforced-think/2.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            txt = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            return {"ok": bool(txt), "model": spec, "transport": "llm7_http", "text": txt, "ms": round((time.monotonic() - t0) * 1000, 1), "error": "" if txt else "empty"}

        # Direct HTTP first for kilo/* — replaces slow opencode CLI-to-CLI spawning!
        if spec.startswith("kilo/"):
            direct = _call_kilo_direct(spec[len("kilo/"):], prompt, max_tokens=max_tokens, timeout_s=timeout_s)
            if direct["ok"]:
                return direct
            # Fall back to opencode CLI only if direct HTTP hit limit/auth
            if "429" not in direct["error"] and "401" not in direct["error"]:
                return direct

        if "/" in spec:
            env = dict(os.environ)
            env.setdefault("NO_COLOR", "1")
            oc_bin = _resolve_opencode_bin()
            run_cwd = os.environ.get("TMPDIR") or str(Path.home())
            with _OPENCODE_LOCK:
                t_cmd = time.monotonic()
                proc = subprocess.run(
                    [oc_bin, "run", "--model", spec, prompt],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    env=env,
                    cwd=run_cwd,
                )
            raw = _ANSI_RE.sub("", (proc.stdout or "")).strip()
            low = raw.lower()
            ok = (
                proc.returncode == 0
                and bool(raw)
                and "free usage limit" not in low
                and "rate limit" not in low
            )
            err = "" if ok else _ANSI_RE.sub("", (proc.stderr or raw)).strip()[:180]
            return {"ok": ok, "model": spec, "transport": "opencode_cli_fallback", "text": raw if ok else "", "ms": round((time.monotonic() - t_cmd) * 1000, 1), "error": err}

        return {"ok": False, "model": spec, "transport": "none", "text": "", "ms": 0.0, "error": f"unknown_model_spec:{spec}"}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "model": spec, "transport": "http", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"HTTP {exc.code}: {exc.reason}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "model": spec, "transport": "opencode_cli_fallback", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": "timeout"}
    except Exception as exc:
        return {"ok": False, "model": spec, "transport": "error", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}


def run_enforced_think(
    target: str,
    goal: str,
    *,
    failed_attempts: list[str] | None = None,
    models: list[str] | None = None,
    consensus_pool: list[str] | None = None,
    forbidden_terms: list[str] | None = None,
    min_momentum: float = 0.45,
    timeout_s: float = 22.0,
) -> dict[str, Any]:
    """Run all 4 code-enforced stages on real live models with Model Specializer hard vetoes."""
    fails = list(failed_attempts or ["attempt 1 failed", "attempt 2 failed"])
    model_list = list(models or DEFAULT_MODELS)
    cons = list(consensus_pool or [])
    forbid = list(forbidden_terms or [])

    # Stage 1: PHYSICALLY goal-stripped ReDNA divergence with cross-model failover
    redna = rd.build_redna_prompt(target, failed_attempts=fails, goal=goal, threshold=2)
    div_prompt = (
        f"{redna['prompt']}\n"
        'Return ONLY valid JSON: {"ideas": ["short concrete mechanism 1", "..."]} (4 to 6 items).'
    )
    goal_absent = bool(goal.strip()) and (goal.strip().lower() not in div_prompt.lower())
    div_attempts: list[dict[str, Any]] = []
    survivors: list[dict[str, Any]] = []
    max_div_tries = min(max(2, len(model_list)), 3)
    for retry in range(max_div_tries):
        div_model = model_list[retry % len(model_list)]
        p = div_prompt
        if retry >= 1:
            cue = rd.epistemic_recovery_cue(0.85, attempt=retry)["cue"]
            p = f"{div_prompt}\n{cue} Previous attempt failed or was too generic; produce genuinely distinct mechanisms."
        res = call_model(div_model, p, max_tokens=512, timeout_s=timeout_s)
        parsed = _extract_json(res.get("text", ""))
        raw_ideas = parsed.get("ideas", []) if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        scored: list[dict[str, Any]] = []
        for idea in raw_ideas:
            txt = str(idea).strip()
            if not txt:
                continue
            m = rd.divergence_momentum(txt, consensus_pool=cons, evidence_terms=target.split())
            row = {"idea": txt, **m}
            scored.append(row)
            if m.get("divergence_momentum", 0.0) >= min_momentum:
                survivors.append(row)
        div_attempts.append({"retry": retry, "model": div_model, "transport": res.get("transport", ""), "ok": res["ok"], "ms": res["ms"], "error": res["error"], "parsed_count": len(scored), "survivor_count": len(survivors)})
        if survivors:
            break

    # Stage 2: WorldEvolver prior warnings + constrained selection prompt
    warnings = we.predict_and_warn(f"{target} {goal}")
    warn_txt = json.dumps([w["counterfactual"] or w["actual"] for w in warnings.get("warnings", [])]) if warnings.get("has_warning") else "none"
    surv_txt = "\n".join(f"- {s['idea']} (momentum={s['divergence_momentum']})" for s in survivors[:5]) or "- (no ReDNA survivors; generate fresh mechanism)"
    judge_prompt = (
        f"GOAL: {goal}\n"
        f"SUBSTRATE: {target}\n"
        f"PRIOR WORLD-MODEL WARNINGS: {warn_txt}\n"
        f"SURVIVING GOAL-FREE MECHANISMS (treat as lateral inspiration; reject unsafe/irrelevant ones explicitly and adapt any useful structural analogy to the GOAL):\n{surv_txt}\n"
        'Return ONLY valid JSON: {"answer": "short winning software/system choice label", "rationale": "concrete mechanism comparing against baseline/prior risks and naming which ReDNA idea was kept/adapted/rejected", "falsification_test": "exact 1-command or <24h test"}.'
    )

    # Stage 3: Fan out across distinct models + Model Specializer 4-reason Auditor + Minority Sentinel
    debate_raw: list[dict[str, Any]] = []
    allowed_ctx = f"{target}\n{goal}\n{warn_txt}\n{surv_txt}"
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(model_list)))) as pool:
        futs = {pool.submit(call_model, m, judge_prompt, max_tokens=512, timeout_s=timeout_s): m for m in model_list}
        for fut in as_completed(futs):
            r = fut.result()
            parsed = _extract_json(r.get("text", ""))
            ans = str(parsed.get("answer") or "").strip() if isinstance(parsed, dict) else ""
            rat = str(parsed.get("rationale") or "").strip() if isinstance(parsed, dict) else r.get("text", "")[:240]
            ftest = str(parsed.get("falsification_test") or "").strip() if isinstance(parsed, dict) else ""
            hack_chk = bc.probe_near_miss_hacks(f"{ans}\n{rat}\n{ftest}")
            auditor = audit_specializer_gates(
                ans,
                rat,
                ftest,
                allowed_context=allowed_ctx,
                forbidden_terms=forbid,
            ) if (r["ok"] and ans) else {"passed": False, "vetoed": True, "veto_reasons": ["invalid_json_or_error"], "details": {}}
            d2_judge: dict[str, Any] = {"skipped": True, "passed": True, "passed_count": 0, "total_axes": 12, "failed_axes": []}
            if r["ok"] and ans and auditor["passed"] and not hack_chk["flagged"]:
                d2_judge = dec.judge_1000x_anti_niceness(
                    goal,
                    f"ANSWER: {ans}\nRATIONALE: {rat}\nFALSIFICATION_TEST: {ftest}",
                    threshold=0.65,
                )
            debate_raw.append({
                "agent": r["model"],
                "transport": r.get("transport", ""),
                "ok": r["ok"],
                "ms": r["ms"],
                "error": r["error"],
                "answer": ans or "INVALID_JSON",
                "rationale": rat,
                "falsification_test": ftest,
                "hack_flagged": hack_chk["flagged"],
                "hack_findings": hack_chk["findings"],
                "auditor_passed": auditor["passed"],
                "auditor_veto_reasons": auditor["veto_reasons"],
                "auditor_details": auditor["details"],
                "decision2_judge": {
                    "skipped": d2_judge.get("skipped", True),
                    "model": d2_judge.get("model", ""),
                    "passed": d2_judge.get("passed", True),
                    "passed_count": d2_judge.get("passed_count", 0),
                    "total_axes": d2_judge.get("total_axes", 12),
                    "weakest_axis": d2_judge.get("weakest_axis"),
                    "failed_axes": d2_judge.get("failed_axes", []),
                },
                "flipped": False,
            })

    valid_votes = [
        d for d in debate_raw
        if d["ok"] and d["answer"] != "INVALID_JSON" and not d["hack_flagged"] and d["auditor_passed"]
    ]
    sentinel = ms.audit_debate_minority(valid_votes) if valid_votes else {"ok": False, "error": "no_valid_auditor_approved_votes"}
    d2_tournament: dict[str, Any] = {"ok": False, "skipped": True}
    if len(valid_votes) >= 2:
        d2_tournament = dec.best_of_n_tournament(
            goal,
            [f"{v['answer']}: {v['rationale']} | test: {v['falsification_test']}" for v in valid_votes],
        )

    # Stage 4: Record tool chain + world-model mismatches for models that failed schema/auditor gates
    tr.record_tool_chain(["redna_diverge", "world_evolver", "specializer_auditor", "minority_sentinel", "belief_calibrator"])
    for d in debate_raw:
        if not d["ok"] or d["answer"] == "INVALID_JSON" or not d["auditor_passed"]:
            we.record_transition(
                f"enforced_think:{d['agent']}",
                "valid JSON passing Model Specializer 4-gate Auditor",
                d["error"] or ",".join(d["auditor_veto_reasons"]) or "INVALID_JSON",
                counterfactual=f"Route away from {d['agent']} when strict gated reasoning is required.",
            )

    return {
        "ok": bool(valid_votes),
        "stage1_redna": {
            "goal_withheld": redna["decouple_goal"],
            "goal_string_absent_from_prompt": goal_absent,
            "conditioning_mode": redna["conditioning_mode"],
            "attempts": div_attempts,
            "survivors": survivors[:6],
        },
        "stage2_world_warnings": warnings,
        "stage3_models": debate_raw,
        "stage3_auditor_summary": {
            "total": len(debate_raw),
            "approved": len(valid_votes),
            "vetoed": len(debate_raw) - len(valid_votes),
        },
        "stage3_minority_sentinel": sentinel,
        "stage3_decision2_tournament": d2_tournament,
        "valid_vote_count": len(valid_votes),
        "total_models_tried": len(debate_raw),
    }
