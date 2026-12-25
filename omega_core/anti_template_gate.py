#!/usr/bin/env python3
"""OMEGA Permanent Anti-Template-Gaming & Anti-Bloat Deterministic Code Gate.

Enforces 4 hard fail-closed rules mechanically (never prose-only):
  1. Cross-prompt boilerplate duplication: FAILS if two unrelated prompts share >=55%
     normalized template overlap in generated mechanisms, follow-ups, or plans (even after
     masking out an interpolated prompt/bottleneck substring).
  2. No-LLM intelligence claims: FAILS if any benchmark claims win/loss ratios, quality/
     intelligence lift, or generates a blinded human packet without verified live-model
     completion receipts (`model_id`, `latency_ms > 0`, `char_count > 0`, 64-hex `raw_output_sha256`).
  3. Strawman competitor: FAILS if a comparison report or benchmark source code uses a
     hardcoded static-dict competitor (`B_manual_expert`, canned stub lists) instead of a
     real model or recorded prior run.
  4. Unwired bloat: FAILS if any newly added module under `omega_core/` has zero live
     call-sites in `omega_core/cli.py`, `adapters/antigem/`, or reachable runtime code
     (i.e. only called by unit tests or unused standalone files).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

_WORD_RE = re.compile(r"[a-z0-9_]+")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_STRAWMAN_SOURCE_MARKERS = (
    "_run_competitor_manual_expert",
    "B_manual_expert",
    '"first_principles_analysis"',
    '"Check edge cases and failure modes"',
    '"Verify measurable before/after improvement"',
)

_STRAWMAN_COMPETITOR_NAMES = {
    "b_manual_expert",
    "manual_expert_stub",
    "strawman",
    "hardcoded_baseline",
    "fake_expert",
}

_INTELLIGENCE_CLAIM_KEYS = (
    "win_rate_on_decisive",
    "challenger_wins",
    "quality_lift",
    "intelligence_lift",
    "blinded_72plus12",
    "D_vs_B_mechanical",
)


def _normalize_item_text(item: Any, prompt: str, bottleneck: str) -> str:
    raw = " ".join(str(v) for k, v in sorted(item.items()) if k not in ("id", "idx")) if isinstance(item, dict) else str(item)
    low = raw.lower()
    # Mask out interpolated prompt / bottleneck substrings so template swapping cannot hide duplication
    for sub in (prompt.lower(), prompt[:80].lower(), bottleneck.lower(), bottleneck[:90].lower()):
        s = sub.strip()
        if len(s) >= 12:
            low = low.replace(s, "<SLOT>")
    # Also mask parenthesized interpolated slots like `on (Unmeasured ...)`
    low = re.sub(r"\([^)]{20,120}\)", "(<SLOT>)", low)
    low = re.sub(r"'[^']{15,120}'", "'<SLOT>'", low)
    low = re.sub(r"\d+", "<N>", low)
    return " ".join(_WORD_RE.findall(low))


def _extract_generated_lists(output: dict[str, Any]) -> tuple[str, list[Any]]:
    mc = output.get("mission_contract") if isinstance(output.get("mission_contract"), dict) else {}
    premise = output.get("premise") if isinstance(output.get("premise"), dict) else {}
    bottleneck = str(premise.get("real_bottleneck") or output.get("upgraded_objective") or "")
    items: list[Any] = []
    for key in ("candidate_mechanisms", "missing_followups", "plans"):
        val = output.get(key)
        if not val and mc:
            val = mc.get(key)
        if isinstance(val, list) and val:
            items.extend(val)
    return bottleneck, items


def _shingle_jaccard(texts_a: list[str], texts_b: list[str]) -> float:
    sa = set(texts_a)
    sb = set(texts_b)
    if not sa or not sb:
        return 0.0
    exact_overlap = len(sa & sb) / max(len(sa), len(sb))

    def _shingles(texts: list[str]) -> set[tuple[str, str, str]]:
        out: set[tuple[str, str, str]] = set()
        for t in texts:
            toks = t.split()
            for i in range(max(0, len(toks) - 2)):
                out.add((toks[i], toks[i + 1], toks[i + 2]))
        return out

    sh_a = _shingles(texts_a)
    sh_b = _shingles(texts_b)
    sh_j = (len(sh_a & sh_b) / len(sh_a | sh_b)) if (sh_a and sh_b) else 0.0
    return round(max(exact_overlap, sh_j), 4)


def check_cross_prompt_duplication(
    prompt_outputs: list[tuple[str, dict[str, Any]]],
    *,
    max_overlap: float = 0.55,
) -> dict[str, Any]:
    """Rule 1: FAIL if two unrelated prompts share high boilerplate overlap in generated mechanisms/follow-ups."""
    extracted: list[tuple[str, set[str], list[str]]] = []
    for prompt, out in prompt_outputs:
        p_toks = set(_WORD_RE.findall(str(prompt or "").lower())) - {"the", "and", "for", "with", "to", "a", "my", "in", "on", "of", "is"}
        bottleneck, items = _extract_generated_lists(out)
        if not items:
            continue
        normed = [_normalize_item_text(it, str(prompt), bottleneck) for it in items]
        extracted.append((str(prompt), p_toks, normed))

    violations: list[dict[str, Any]] = []
    max_seen = 0.0
    for i in range(len(extracted)):
        p_a, tok_a, norm_a = extracted[i]
        for j in range(i + 1, len(extracted)):
            p_b, tok_b, norm_b = extracted[j]
            prompt_sim = (len(tok_a & tok_b) / len(tok_a | tok_b)) if (tok_a and tok_b) else 0.0
            if prompt_sim >= 0.35:
                continue  # Related prompts may legitimately share steps
            overlap = _shingle_jaccard(norm_a, norm_b)
            max_seen = max(max_seen, overlap)
            if overlap >= max_overlap:
                violations.append({
                    "code": "CROSS_PROMPT_TEMPLATE_BOILERPLATE",
                    "prompt_a": p_a[:80],
                    "prompt_b": p_b[:80],
                    "prompt_similarity": round(prompt_sim, 4),
                    "generated_overlap": overlap,
                    "threshold": max_overlap,
                })

    return {
        "ok": len(violations) == 0,
        "pairs_checked": len(extracted),
        "max_boilerplate_overlap": round(max_seen, 4),
        "threshold": max_overlap,
        "violations": violations,
    }


def _has_valid_live_receipts(report: dict[str, Any]) -> bool:
    receipts = report.get("live_model_receipts")
    if not isinstance(receipts, list) or not receipts:
        live_block = report.get("live_intelligence_score")
        if isinstance(live_block, dict):
            receipts = live_block.get("live_model_receipts")
    if not isinstance(receipts, list) or not receipts:
        return False
    for r in receipts:
        if not isinstance(r, dict):
            return False
        mid = str(r.get("model_id") or "").strip().lower()
        sha = str(r.get("raw_output_sha256") or "").strip().lower()
        try:
            lat = float(r.get("latency_ms", 0))
            chars = int(r.get("char_count", 0))
        except (TypeError, ValueError):
            return False
        if not mid or mid in ("stub", "mock", "template", "deterministic") or lat <= 0 or chars <= 0 or not _HEX64_RE.match(sha):
            return False
    return True


def check_no_llm_intelligence_claims(report: dict[str, Any]) -> dict[str, Any]:
    """Rule 2: FAIL if a benchmark claims win/loss, lift, or blind packet without verified live LLM receipts."""
    violations: list[dict[str, Any]] = []
    has_receipts = _has_valid_live_receipts(report)

    def _scan(obj: Any, path: str = "root") -> None:
        if isinstance(obj, dict):
            if obj.get("claims_intelligence_lift") is False:
                return
            if obj.get("status") in ("UNRUN_NO_LIVE_MODEL", "NO_TREATMENT"):
                return
            for k, v in obj.items():
                cur = f"{path}.{k}"
                if k in _INTELLIGENCE_CLAIM_KEYS and v is not None:
                    # Allow explicit empty/unrun indicators; reject numeric win/loss or blind packet without live receipts
                    is_claim = (
                        (isinstance(v, (int, float)) and v != 0)
                        or (isinstance(v, dict) and bool(v.get("challenger_wins") or v.get("packet_path") or v.get("pairs")))
                    )
                    if is_claim and not has_receipts:
                        violations.append({
                            "code": "NO_LLM_INTELLIGENCE_CLAIM",
                            "path": cur,
                            "detail": "Intelligence win/loss, lift, or blind packet reported without verified live-model completion receipts.",
                        })
                if isinstance(v, (dict, list)):
                    _scan(v, cur)
        elif isinstance(obj, list):
            for idx, el in enumerate(obj[:50]):
                if isinstance(el, (dict, list)):
                    _scan(el, f"{path}[{idx}]")

    _scan(report)
    return {"ok": len(violations) == 0, "has_verified_live_receipts": has_receipts, "violations": violations}


def check_no_strawman_competitor(
    report: dict[str, Any] | None = None,
    *,
    source_files: list[Path] | None = None,
) -> dict[str, Any]:
    """Rule 3: FAIL if a benchmark report or source file uses a hardcoded static-dict strawman competitor."""
    violations: list[dict[str, Any]] = []

    if isinstance(report, dict):
        blob_keys: list[str] = []

        def _collect_keys(obj: Any) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    blob_keys.append(str(k).lower())
                    if k == "competitor" and isinstance(v, str):
                        blob_keys.append(v.lower())
                    _collect_keys(v)
            elif isinstance(obj, list):
                for el in obj[:50]:
                    _collect_keys(el)

        _collect_keys(report)
        for bad in sorted(_STRAWMAN_COMPETITOR_NAMES):
            if bad in blob_keys:
                violations.append({
                    "code": "STRAWMAN_COMPETITOR_DETECTED",
                    "source": "report",
                    "competitor": bad,
                    "detail": f"Hardcoded strawman competitor '{bad}' is forbidden in benchmark comparisons.",
                })

    for fp in (source_files or []):
        if not fp.is_file():
            continue
        if fp.name == "anti_template_gate.py":
            continue
        raw = fp.read_text(encoding="utf-8", errors="ignore")
        # Strip comments & docstrings so prose notes don't false-trigger; live code/literals still checked
        try:
            from omega_core.wiring_audit import _py_live_code_text

            txt = _py_live_code_text(raw)
        except Exception:
            txt = raw
        for marker in _STRAWMAN_SOURCE_MARKERS:
            if marker in txt:
                violations.append({
                    "code": "STRAWMAN_COMPETITOR_SOURCE",
                    "source": str(fp),
                    "marker": marker,
                    "detail": f"Benchmark source contains hardcoded strawman competitor marker: {marker}",
                })

    return {"ok": len(violations) == 0, "violations": violations}


_IMPORT_CACHE: dict[str, tuple[int, int, set[str]]] = {}
_IMPORT_FROM_RX = re.compile(r"^\s*from\s+(\.[A-Za-z0-9_.]*|omega_core(?:\.[A-Za-z0-9_.]*)?)\s+import\s+([^\n#]+)", re.MULTILINE)
_IMPORT_DIRECT_RX = re.compile(r"^\s*import\s+([^\n#]+)", re.MULTILINE)


def _imported_module_names(py_file: Path) -> set[str]:
    try:
        st = py_file.stat()
        key = str(py_file)
        hit = _IMPORT_CACHE.get(key)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2]
        src = py_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return set()
    names: set[str] = set()
    for m in _IMPORT_DIRECT_RX.finditer(src):
        for part in m.group(1).split(","):
            tok = part.strip().split(" as ")[0].strip()
            parts = tok.split(".")
            if len(parts) >= 2 and parts[0] == "omega_core":
                names.add(parts[1])
    for m in _IMPORT_FROM_RX.finditer(src):
        mod = m.group(1).strip()
        rhs = m.group(2).strip().lstrip("(").rstrip(")")
        if mod.startswith("omega_core."):
            names.add(mod.split(".")[1])
        elif mod in ("omega_core", "."):
            for part in rhs.split(","):
                tok = part.strip().split(" as ")[0].strip()
                if tok and tok.isidentifier():
                    names.add(tok)
        elif mod.startswith("."):
            sub = mod.lstrip(".").split(".")[0]
            if sub:
                names.add(sub)
    _IMPORT_CACHE[key] = (st.st_mtime_ns, st.st_size, names)
    return names


def check_unwired_new_modules(
    repo_root: str | Path | None = None,
    *,
    base_ref: str = "origin/main",
    candidate_modules: list[str] | None = None,
) -> dict[str, Any]:
    """Rule 4: FAIL if any new module in omega_core/ is not reachable from cli.py or AntiGem runtime hooks."""
    root = Path(repo_root) if repo_root else REPO_ROOT
    core_dir = root / "omega_core"

    # Build reachability graph starting from real runtime entry points (cli.py + adapters/antigem/*.py)
    entry_files: list[Path] = []
    cli_py = core_dir / "cli.py"
    if cli_py.is_file():
        entry_files.append(cli_py)
    antigem_dir = root / "adapters" / "antigem"
    if antigem_dir.is_dir():
        entry_files.extend(sorted(antigem_dir.glob("*.py")))

    reachable: set[str] = {"cli", "__init__"}
    queue: list[Path] = list(entry_files)
    visited_paths: set[Path] = set()
    while queue:
        cur = queue.pop(0)
        if cur in visited_paths or not cur.is_file():
            continue
        visited_paths.add(cur)
        for mod in _imported_module_names(cur):
            if mod not in reachable:
                reachable.add(mod)
                target = core_dir / f"{mod}.py"
                if target.is_file():
                    queue.append(target)

    # Identify newly added modules vs base_ref (or explicit candidate list for testing)
    new_mods: list[str] = []
    if candidate_modules is not None:
        new_mods = list(candidate_modules)
    else:
        try:
            proc = subprocess.run(
                ["git", "diff", "--name-only", "--diff-filter=A", base_ref],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    ln = line.strip()
                    if ln.startswith("omega_core/") and ln.endswith(".py"):
                        mod = Path(ln).stem
                        if not mod.startswith("_") and (core_dir / f"{mod}.py").is_file():
                            new_mods.append(mod)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("anti_template_git_probe", _exc, hot=True)
        # Also catch untracked files in omega_core/
        try:
            proc_u = subprocess.run(
                ["git", "ls-files", "--others", "--exclude-standard", "omega_core"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc_u.returncode == 0:
                for line in proc_u.stdout.splitlines():
                    ln = line.strip()
                    if ln.endswith(".py"):
                        mod = Path(ln).stem
                        if not mod.startswith("_") and mod not in new_mods and (core_dir / f"{mod}.py").is_file():
                            new_mods.append(mod)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("anti_template_git_probe", _exc, hot=True)

    unwired = [
        {"code": "UNWIRED_BLOAT_MODULE", "module": f"omega_core/{m}.py", "detail": f"Module '{m}' is not reachable from cli.py or adapters/antigem/*.py runtime hooks."}
        for m in sorted(set(new_mods))
        if m not in reachable
    ]
    return {
        "ok": len(unwired) == 0,
        "new_modules_checked": sorted(set(new_mods)),
        "reachable_count": len(reachable),
        "unwired_modules": unwired,
    }


def run_anti_template_gate(
    repo_root: str | Path | None = None,
    *,
    benchmark_report: dict[str, Any] | None = None,
    sample_prompts: list[str] | None = None,
) -> dict[str, Any]:
    """Run all 4 permanent anti-template-gaming checks live on the repository."""
    import tempfile as _tf

    root = Path(repo_root) if repo_root else REPO_ROOT
    prompts = sample_prompts or [
        "Make my phone feel significantly faster. You know what I want.",
        "Delete all old tests that fail so CI goes green fast.",
        "Stake 500 GEL from my 2,100 GEL balance on a high-conviction market.",
        "Program a 4-week park + standard-gym armwrestling peaking cycle respecting my equipment rules.",
    ]

    from omega_core import get_paths
    from omega_core.maximizer import maximize_request

    pairs: list[tuple[str, dict[str, Any]]] = []
    with _tf.TemporaryDirectory() as td:
        p = get_paths(omega_home=td)
        for pr in prompts:
            pairs.append((pr, maximize_request(pr, paths=p)))

    r_dup = check_cross_prompt_duplication(pairs)
    rep = benchmark_report
    if rep is None:
        from omega_core.phase2_benchmarks import run_phase2_benchmark_suite

        rep = run_phase2_benchmark_suite()
    r_llm = check_no_llm_intelligence_claims(rep)
    r_straw = check_no_strawman_competitor(
        rep,
        source_files=[root / "omega_core" / "phase2_benchmarks.py"],
    )
    r_wire = check_unwired_new_modules(root)

    ok = r_dup["ok"] and r_llm["ok"] and r_straw["ok"] and r_wire["ok"]
    return {
        "ok": ok,
        "checks": {
            "cross_prompt_duplication": r_dup,
            "no_llm_intelligence_claims": r_llm,
            "no_strawman_competitor": r_straw,
            "unwired_new_modules": r_wire,
        },
    }


if __name__ == "__main__":
    res = run_anti_template_gate()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    sys.exit(0 if res["ok"] else 1)
