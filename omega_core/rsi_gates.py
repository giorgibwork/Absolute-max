"""OMEGA RSI Gates — CLS-RSI, Onus, RSI-Exam, ErrorBook, RHE Rubrics, HSA & Gödel-RSI.

Deterministic, zero-training protocol gates distilled from v5.49:
  1. Onus (`onus_jury_gate`): guilty-until-proven-better multi-vendor agreement gate.
  2. CLS-RSI Dual-Speed Admission:
     - `fast_wake_admit`: admit scoped fix only if it fixes target failure with 0 regressions on paired probes.
     - `slow_sleep_promote`: promote to always-on core only if hidden RSI-Exam holdout drops <= noise_floor.
  3. ErrorBook (`record_error_book`): two-ledger tracker (new fixes vs collateral regressions).
  4. RHE (`extract_behavioral_rubric` / `save_rubric`): failure-trace -> structured behavioral rubric.
  5. HSA (`hsa_ablation_verdict`): one-setting-at-a-time harness pruning verdict.
  6. Gödel-RSI (`editor_lift_check`): verify the editor improved on fixed targets.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from omega_core import atomic_json_write

STATE_DIR = Path.home() / ".antigem" / "omega" / "outer_loop"
ERROR_BOOK_PATH = STATE_DIR / "error_book.json"
RUBRICS_PATH = STATE_DIR / "behavioral_rubrics.json"


def onus_jury_gate(
    judge_votes: list[dict[str, Any]],
    *,
    min_agreeing_vendors: int = 2,
) -> dict[str, Any]:
    """Treat every proposed harness/code edit as GUILTY until >=2 distinct vendors agree."""
    approving_vendors: set[str] = set()
    rejecting_vendors: set[str] = set()
    for v in judge_votes:
        vendor = str(v.get("vendor") or "").strip().lower()
        if not vendor:
            continue
        if bool(v.get("approve")):
            approving_vendors.add(vendor)
        else:
            rejecting_vendors.add(vendor)
    admitted = len(approving_vendors) >= min_agreeing_vendors and len(approving_vendors) > len(rejecting_vendors)
    return {
        "admitted": admitted,
        "verdict": "PROVEN_BETTER" if admitted else "GUILTY_REJECTED",
        "approving_vendors": sorted(approving_vendors),
        "rejecting_vendors": sorted(rejecting_vendors),
        "min_agreeing_vendors": min_agreeing_vendors,
    }


def fast_wake_admit(
    baseline_probes: dict[str, bool],
    candidate_probes: dict[str, bool],
    *,
    max_collateral_regressions: int = 0,
) -> dict[str, Any]:
    """CLS-RSI Fast Wake stage: admit scoped fix only if it fixes >=1 failure with <=0 regressions."""
    new_fixes: list[str] = []
    collateral_regressions: list[str] = []
    still_failing: list[str] = []
    all_keys = sorted(set(baseline_probes.keys()) | set(candidate_probes.keys()))
    for k in all_keys:
        b = bool(baseline_probes.get(k, False))
        c = bool(candidate_probes.get(k, False))
        if not b and c:
            new_fixes.append(k)
        elif b and not c:
            collateral_regressions.append(k)
        elif not b and not c:
            still_failing.append(k)

    admitted = (len(new_fixes) >= 1) and (len(collateral_regressions) <= max_collateral_regressions)
    return {
        "stage": "fast_wake",
        "admitted": admitted,
        "new_fixes": new_fixes,
        "collateral_regressions": collateral_regressions,
        "still_failing": still_failing,
        "net_gain": len(new_fixes) - len(collateral_regressions),
    }


def slow_sleep_promote(
    hidden_holdout_baseline: float,
    hidden_holdout_candidate: float,
    *,
    noise_floor: float = 0.01,
    min_candidate_score: float = 0.0,
) -> dict[str, Any]:
    """CLS-RSI Slow Sleep + RSI-Exam hidden generalization gate for always-on core promotion."""
    delta = round(float(hidden_holdout_candidate) - float(hidden_holdout_baseline), 6)
    no_regression = delta >= -abs(float(noise_floor))
    meets_floor = float(hidden_holdout_candidate) >= float(min_candidate_score)
    promoted = no_regression and meets_floor
    return {
        "stage": "slow_sleep",
        "promoted": promoted,
        "reason": "promoted_to_core" if promoted else (
            "hidden_holdout_regression" if not no_regression else "below_min_score"
        ),
        "baseline_holdout": float(hidden_holdout_baseline),
        "candidate_holdout": float(hidden_holdout_candidate),
        "delta": delta,
        "noise_floor": float(noise_floor),
    }


def record_error_book(
    run_id: str,
    baseline_probes: dict[str, bool],
    candidate_probes: dict[str, bool],
    *,
    book_path: Path = ERROR_BOOK_PATH,
) -> dict[str, Any]:
    """Update the two-ledger ErrorBook (fixes ledger vs collateral_regressions ledger)."""
    wake = fast_wake_admit(baseline_probes, candidate_probes)
    book_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {"entries": [], "total_fixes": 0, "total_regressions": 0}
    if book_path.is_file():
        try:
            loaded = json.loads(book_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
    entry = {
        "run_id": run_id,
        "ts": int(time.time()),
        "fixes": wake["new_fixes"],
        "collateral_regressions": wake["collateral_regressions"],
        "net_gain": wake["net_gain"],
        "admitted": wake["admitted"],
    }
    entries = list(data.get("entries") or [])
    entries.append(entry)
    data["entries"] = entries[-200:]
    data["total_fixes"] = sum(len(e.get("fixes") or []) for e in data["entries"])
    data["total_regressions"] = sum(len(e.get("collateral_regressions") or []) for e in data["entries"])
    atomic_json_write(str(book_path), data)
    return entry


def extract_behavioral_rubric(
    *,
    error_class: str,
    condition: str,
    required_behavior: str,
    hard_boundary: str,
    raw_trace: str = "",
) -> dict[str, Any]:
    """RHE: distill a raw failure trajectory into a reusable behavioral rubric with provenance."""
    trace_sha = hashlib.sha256((raw_trace or f"{error_class}:{condition}").encode("utf-8")).hexdigest()[:16]
    rubric_id = f"rhe_{hashlib.sha256(f'{error_class}|{condition}|{hard_boundary}'.encode('utf-8')).hexdigest()[:12]}"
    return {
        "rubric_id": rubric_id,
        "error_class": error_class.strip(),
        "condition": condition.strip(),
        "required_behavior": required_behavior.strip(),
        "hard_boundary": hard_boundary.strip(),
        "source_trace_sha256": trace_sha,
        "created_at": int(time.time()),
    }


def save_rubric(rubric: dict[str, Any], *, rubrics_path: Path = RUBRICS_PATH) -> dict[str, Any]:
    """Persist a behavioral rubric idempotently by rubric_id."""
    rubrics_path.parent.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    if rubrics_path.is_file():
        try:
            loaded = json.loads(rubrics_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                items = loaded
        except Exception:
            pass
    rid = str(rubric.get("rubric_id") or "")
    items = [x for x in items if str(x.get("rubric_id") or "") != rid]
    items.append(rubric)
    items = items[-200:]
    atomic_json_write(str(rubrics_path), items)
    return {"ok": True, "rubric_id": rid, "total_rubrics": len(items)}


def load_rubrics(*, rubrics_path: Path = RUBRICS_PATH) -> list[dict[str, Any]]:
    if not rubrics_path.is_file():
        return []
    try:
        loaded = json.loads(rubrics_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, list) else []
    except Exception:
        return []


def hsa_ablation_verdict(
    setting_name: str,
    baseline_tsr: float,
    ablated_tsr: float,
    *,
    noise_band: float = 0.02,
) -> dict[str, Any]:
    """HSA: decide if a harness rule/setting earns its keep or is a PRUNE_CANDIDATE."""
    drop = round(float(baseline_tsr) - float(ablated_tsr), 6)
    earns_keep = drop > abs(float(noise_band))
    return {
        "setting": setting_name,
        "baseline_tsr": float(baseline_tsr),
        "ablated_tsr": float(ablated_tsr),
        "causal_drop_when_removed": drop,
        "noise_band": float(noise_band),
        "verdict": "KEEP" if earns_keep else "PRUNE_CANDIDATE",
    }


def editor_lift_check(
    fixed_target_before: dict[str, float],
    fixed_target_after: dict[str, float],
    *,
    min_mean_lift: float = 0.01,
) -> dict[str, Any]:
    """Gödel-RSI: verify that an evolved editor actually improves fixed targets more than before."""
    shared = sorted(set(fixed_target_before.keys()) & set(fixed_target_after.keys()))
    if not shared:
        return {"improved": False, "reason": "no_shared_targets", "mean_lift": 0.0, "targets": 0}
    lifts = [float(fixed_target_after[k]) - float(fixed_target_before[k]) for k in shared]
    mean_lift = round(sum(lifts) / len(lifts), 6)
    regressions = [k for k in shared if float(fixed_target_after[k]) < float(fixed_target_before[k])]
    improved = mean_lift >= float(min_mean_lift) and len(regressions) == 0
    return {
        "improved": improved,
        "mean_lift": mean_lift,
        "regressions": regressions,
        "targets": len(shared),
    }
