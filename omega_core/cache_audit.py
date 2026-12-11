"""Live Implicit KV-Cache Singularity Auditor (`omega cache-audit`, OMEGA APEX v9.5).

Parses real Antigravity `transcript.jsonl` token telemetry (`input_tokens`, `cache_read_tokens`,
`output_tokens`, `model`) to measure exact Gemini 4 Neon implicit KV-cache performance
($0.15/1M cached vs $3.00/1M uncached = 95% savings) and pinpoint every step that dipped
below the 97-99% target threshold.
"""
from __future__ import annotations

import glob
import json
import os
from typing import Any

# Official Gemini 4 Neon standard API pricing reference ($/1M tokens) for savings quantification
NEON_UNCACHED_PER_1M = 3.00
NEON_CACHED_PER_1M = 0.15


def _default_brain_root() -> str:
    return os.path.expanduser("~/.gemini/antigravity-cli/brain")


def _to_int(v: Any) -> int:
    """Tolerant token counter: numeric strings OK, junk/None -> 0, never raises."""
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _has_token_telemetry(path: str) -> bool:
    """True only if the transcript carries at least one PLANNER_RESPONSE with input or cached tokens."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                if not ln.strip():
                    continue
                try:
                    obj = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if str(obj.get("type") or "") != "PLANNER_RESPONSE":
                    continue
                if _to_int(obj.get("input_tokens")) or _to_int(obj.get("cache_read_tokens")):
                    return True
    except OSError:
        return False
    return False


def find_latest_transcript(brain_root: str | None = None, *, require_telemetry: bool = True) -> str | None:
    """Return the most recent transcript that carries real token telemetry.

    A fresh, unstarted session has an empty transcript with zero PLANNER_RESPONSE steps;
    grading it as NEEDS_OPTIMIZATION is a lie (0/0). Skip those by default; pass
    require_telemetry=False to get the raw latest (legacy behavior).
    """
    root = brain_root or _default_brain_root()
    # Recursive: brain/<id>/epoch/.system_generated/logs/transcript.jsonl and deeper.
    candidates = glob.glob(
        os.path.join(root, "**", ".system_generated", "logs", "transcript.jsonl"),
        recursive=True,
    )
    if not candidates:
        return None
    # A candidate may vanish/become a broken symlink between glob and stat.
    candidates.sort(key=lambda p: (os.path.getmtime(p) if os.path.isfile(p) else 0), reverse=True)
    if not require_telemetry:
        return candidates[0]
    for p in candidates:
        if _has_token_telemetry(p):
            return p
    # Nothing substantive exists; say so honestly rather than grading an empty file.
    return None


def audit_transcript(transcript_path: str, *, threshold_pct: float = 97.0) -> dict[str, Any]:
    """Audit per-turn & steady-state KV-cache hit ratio + identify every cache-dip culprit."""
    tp = os.path.expanduser(transcript_path)
    if not os.path.isfile(tp):
        return {"ok": False, "error": f"transcript_not_found:{tp}"}

    steps: list[dict[str, Any]] = []
    with open(tp, "r", encoding="utf-8", errors="replace") as f:
        for ln in f:
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                steps.append(obj)

    total_uncached = 0
    total_cached = 0
    steady_uncached = 0
    steady_cached = 0
    stable_uncached = 0
    stable_cached = 0
    peak_pct = 0.0
    turns = 0
    steady_turns = 0
    stable_turns = 0
    dips: list[dict[str, Any]] = []
    compactions = 0
    sys_injections = 0
    model_switches = 0
    prefix_mutations = 0

    prev_type = ""
    prev_model = ""
    just_compacted = False
    for st in steps:
        stype = str(st.get("type") or "")
        if stype == "CHECKPOINT":
            compactions += 1
            just_compacted = True
            prev_type = stype
            continue
        if stype == "SYSTEM_MESSAGE":
            sys_injections += 1
            prev_type = stype
            continue
        if stype != "PLANNER_RESPONSE":
            prev_type = stype
            continue

        inp = max(0, _to_int(st.get("input_tokens")))
        cr = max(0, _to_int(st.get("cache_read_tokens")))
        if inp == 0 and cr == 0:
            prev_type = stype
            continue

        turns += 1
        cur_model = str(st.get("model") or "")
        switched_model = bool(prev_model and cur_model and cur_model != prev_model)
        if switched_model:
            model_switches += 1

        # Antigravity transcript records uncached delta in input_tokens & cached prefix in cache_read_tokens
        denom = inp + cr
        pct = round((cr / denom * 100.0), 2) if denom > 0 else 0.0
        peak_pct = max(peak_pct, pct)

        total_uncached += inp
        total_cached += cr

        is_cold = (turns == 1) or just_compacted
        is_prefix_mutation = (not is_cold) and (not switched_model) and (cr == 0) and (inp >= 12000)
        if is_prefix_mutation:
            prefix_mutations += 1
        if not is_cold:
            steady_turns += 1
            steady_uncached += inp
            steady_cached += cr
            if not switched_model and not is_prefix_mutation:
                stable_turns += 1
                stable_uncached += inp
                stable_cached += cr

        if pct < threshold_pct:
            if turns == 1:
                cause = "COLD_SESSION_START"
            elif just_compacted:
                cause = "POST_COMPACT_PREFIX_RESET"
            elif switched_model:
                cause = f"MODEL_SWITCH ({prev_model} -> {cur_model}: resets KV cache)"
            elif is_prefix_mutation:
                cause = f"SYSTEM_PREFIX_MUTATION ({inp} uncached: skill/rule edited mid-chat)"
            elif inp >= 12000:
                cause = f"LARGE_NEW_CONTEXT ({inp} uncached tokens — prefer omega code slices)"
            elif prev_type == "SYSTEM_MESSAGE":
                cause = "SYSTEM_MESSAGE_INJECTION"
            else:
                cause = "NORMAL_TOOL_OUTPUT_DELTA"
            dips.append({
                "step_index": st.get("step_index"),
                "model": cur_model,
                "uncached_tokens": inp,
                "cache_read_tokens": cr,
                "cache_hit_pct": pct,
                "cause": cause,
            })
        if cur_model:
            prev_model = cur_model
        just_compacted = False
        prev_type = stype

    overall_denom = total_uncached + total_cached
    steady_denom = steady_uncached + steady_cached
    stable_denom = stable_uncached + stable_cached
    overall_pct = round((total_cached / overall_denom * 100.0), 2) if overall_denom > 0 else 0.0
    steady_pct = round((steady_cached / steady_denom * 100.0), 2) if steady_denom > 0 else 0.0
    stable_pct = round((stable_cached / stable_denom * 100.0), 2) if stable_denom > 0 else steady_pct
    if steady_turns == 0:
        # Single-turn or cold-only transcripts: grade on overall, not a spurious 0.0.
        steady_pct = overall_pct
        stable_pct = overall_pct

    # Dollar-equivalent savings under Gemini 4 Neon implicit caching ($3.00 vs $0.15 / 1M)
    cost_without_cache = (overall_denom / 1_000_000.0) * NEON_UNCACHED_PER_1M
    cost_with_cache = (total_uncached / 1_000_000.0) * NEON_UNCACHED_PER_1M + (total_cached / 1_000_000.0) * NEON_CACHED_PER_1M
    saved_usd = max(0.0, cost_without_cache - cost_with_cache)

    grade = "SINGULARITY_99" if steady_pct >= 98.5 else ("ELITE_98" if steady_pct >= 97.5 else ("GOOD_95" if steady_pct >= 95.0 else "NEEDS_OPTIMIZATION"))
    fixes: list[str] = []
    if model_switches > 0:
        fixes.append(f"Avoid mid-chat model/effort switches ({model_switches} detected; each wipes KV cache to 0%).")
    if prefix_mutations > 0:
        fixes.append(f"Batch ~/.gemini/config/ skill/rule edits at session end ({prefix_mutations} mid-chat prefix resets detected).")
    if not fixes and steady_pct < 99.0:
        fixes.append("Keep tool outputs compact (<30 lines) and batch parallel tool calls to lock >=99% steady cache hits.")

    return {
        "ok": True,
        "transcript": tp,
        "grade": grade,
        "planner_turns": turns,
        "steady_turns": steady_turns,
        "compactions": compactions,
        "system_injections": sys_injections,
        "model_switches": model_switches,
        "prefix_mutations": prefix_mutations,
        "total_uncached_tokens": total_uncached,
        "total_cache_read_tokens": total_cached,
        "overall_cache_hit_pct": overall_pct,
        "steady_state_cache_hit_pct": steady_pct,
        "stable_prefix_cache_hit_pct": stable_pct,
        "peak_cache_hit_pct": round(peak_pct, 2),
        "threshold_pct": threshold_pct,
        "dips_below_threshold": len(dips),
        "top_dips": sorted(dips, key=lambda d: d["cache_hit_pct"])[:8],
        "actionable_fixes": fixes,
        "neon_equiv_cost_without_cache_usd": round(cost_without_cache, 2),
        "neon_equiv_cost_with_cache_usd": round(cost_with_cache, 2),
        "neon_equiv_cache_savings_usd": round(saved_usd, 2),
    }
