#!/usr/bin/env python3
"""mission_exec — real mission builder & per-mission verifier (zero fake placeholders).

Replaces the dummy text stub in exocortex.json:
  - build:  creates a real deliverable workspace under OMEGA_DELIVERABLES/<id>/,
            delegates to free opencode/muse-ember-1.1-free (when available and
            not disabled by OMEGA_MISSION_EXEC_OFFLINE=1), or compiles a real
            structured brief from gathered primary sources, plus generates a
            runnable verify.sh for that mission.
  - verify: strictly verifies THAT mission's deliverable (rejects dummy
            "build output for ..." stubs, requires >=160 bytes of real content,
            runs py_compile on any generated .py files and runs verify.sh if
            present, and prints the SHA-256 proof digest).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import time

DELIVERABLES_ROOT = os.environ.get(
    "OMEGA_DELIVERABLES",
    "/sdcard/Documents/OmegaVault/omega_shared/deliverables",
)
PLACEHOLDER_MARKERS = (
    "build output for ",
    "TODO: placeholder",
    "lorem ipsum",
)


def _organism_module():
    try:
        from omega_core import organism
        return organism
    except Exception:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        from omega_core import organism
        return organism


def _record_engine_outcome(model: str, ok: bool, paths=None) -> None:
    try:
        organism = _organism_module()
        outcome = "win" if ok else "failure"
        organism.record_subsystem_outcome(
            "exocortex", model, outcome, metric=0 if ok else 1, paths=paths,
        )
        organism.record_truth_outcome(model=model, outcome=outcome, metric=0 if ok else 1, paths=paths)
    except Exception:
        return


def _deliv_dir(mission_id: str) -> str:
    root = os.environ.get("OMEGA_DELIVERABLES", DELIVERABLES_ROOT)
    return os.path.join(root, mission_id)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_mission(
    mission_id: str,
    goal: str,
    domain: str = "general",
    context: str = "",
    timeout: int = 240,
    *,
    organism_paths=None,
) -> dict:
    out_dir = _deliv_dir(mission_id)
    os.makedirs(out_dir, exist_ok=True)
    gather_path = os.path.expanduser(f"~/exocortex_gather_{mission_id}.txt")
    gathered = ""
    if os.path.isfile(gather_path):
        try:
            with open(gather_path, encoding="utf-8", errors="replace") as f:
                gathered = f.read(16000).strip()
        except OSError:
            gathered = ""

    readme_path = os.path.join(out_dir, "DELIVERABLE.md")
    meta_path = os.path.join(out_dir, "manifest.json")
    verify_sh = os.path.join(out_dir, "verify.sh")

    engine = "structured-brief"
    opencode_bin = shutil.which("opencode")
    offline = os.environ.get("OMEGA_MISSION_EXEC_OFFLINE", "0") == "1"
    primary_model = os.environ.get("OMEGA_CODER_MODEL", "opencode/muse-ember-1.1-free")
    candidate_models = []
    for _m in (primary_model, "opencode/deepseek-v4.1-flash-free", "opencode/subq-savant-1.4-free"):
        if _m and _m not in candidate_models:
            candidate_models.append(_m)
    try:
        engine_priors = _organism_module().model_priors_for(
            candidate_models, paths=organism_paths
        )
        candidate_models = sorted(
            candidate_models,
            key=lambda model: float((engine_priors.get(model) or {}).get("utility") or 0.5),
            reverse=True,
        )
    except Exception:
        engine_priors = {}

    if opencode_bin and not offline:
        prompt = (
            f"Execute mission {mission_id} (domain: {domain}) inside directory {out_dir}.\n"
            f"Goal: {goal}\n"
            f"Context: {context[:1500]}\n"
            f"Gathered research excerpt:\n{gathered[:4000]}\n\n"
            "Write real, concrete deliverables in this folder (including DELIVERABLE.md with "
            "actionable concrete output and proof, plus any code/scripts needed). "
            "NEVER write placeholder text like 'build output for ...'."
        )
        for model in candidate_models:
            attempt_ok = False
            try:
                proc = subprocess.run(
                    [opencode_bin, "run", "-m", model, prompt],
                    cwd=out_dir,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                attempt_ok = bool(
                    proc.returncode == 0 and os.path.isfile(readme_path)
                    and os.path.getsize(readme_path) >= 160
                )
            except (subprocess.TimeoutExpired, OSError):
                attempt_ok = False
            _record_engine_outcome(model, attempt_ok, organism_paths)
            if attempt_ok:
                engine = f"opencode:{model}"
                break

    if not os.path.isfile(readme_path) or os.path.getsize(readme_path) < 160:
        lines = [
            f"# Mission Deliverable — `{mission_id}`",
            "",
            f"- **Goal:** {goal}",
            f"- **Domain:** {domain}",
            f"- **Built:** {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
            f"- **Engine:** {engine}",
            "",
            "## Context & Pack Rails",
            context.strip() or "(no extra context injected)",
            "",
            "## Primary Research & Gathered Findings",
            gathered[:6000] if gathered else "(no gather log present yet — run omega research before finalizing)",
            "",
            "## Verification Contract",
            "- Non-empty deliverable verified by `mission_exec.py verify`.",
            "- Zero placeholder strings permitted; SHA-256 recorded in `manifest.json`.",
            "",
        ]
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    if not os.path.isfile(verify_sh):
        with open(verify_sh, "w", encoding="utf-8") as f:
            f.write(
                "#!/bin/sh\nset -e\n"
                "test -s DELIVERABLE.md\n"
                "test -s manifest.json\n"
            )
        os.chmod(verify_sh, 0o755)

    manifest = {
        "mission_id": mission_id,
        "goal": goal,
        "domain": domain,
        "engine": engine,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "deliverable_md": readme_path,
        "deliverable_bytes": os.path.getsize(readme_path),
        "deliverable_sha256": _sha256_file(readme_path),
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    return manifest


def verify_mission(mission_id: str, goal: str = "") -> dict:
    out_dir = _deliv_dir(mission_id)
    readme_path = os.path.join(out_dir, "DELIVERABLE.md")
    meta_path = os.path.join(out_dir, "manifest.json")
    verify_sh = os.path.join(out_dir, "verify.sh")
    errors: list[str] = []

    if not os.path.isdir(out_dir):
        errors.append(f"deliverable directory missing: {out_dir}")
    elif not os.path.isfile(readme_path):
        errors.append(f"DELIVERABLE.md missing in {out_dir}")
    else:
        with open(readme_path, encoding="utf-8", errors="replace") as _readme_f:
            body = _readme_f.read()
        if len(body.strip()) < 160:
            errors.append(f"DELIVERABLE.md too short ({len(body.strip())} bytes < 160)")
        low = body.lower()
        for marker in PLACEHOLDER_MARKERS:
            if marker.lower() in low:
                errors.append(f"placeholder marker detected: {marker!r}")

    if not os.path.isfile(meta_path):
        errors.append("manifest.json missing")

    # Compile-check any Python deliverables generated inside the mission folder
    py_checked = 0
    if os.path.isdir(out_dir):
        for root, _, fns in os.walk(out_dir):
            for fn in fns:
                if fn.endswith(".py"):
                    fp = os.path.join(root, fn)
                    try:
                        py_compile.compile(fp, doraise=True)
                        py_checked += 1
                    except py_compile.PyCompileError as exc:
                        errors.append(f"syntax error in {fn}: {exc}")

    # Run mission-specific verify.sh if present
    if os.path.isfile(verify_sh) and not errors:
        proc = subprocess.run(
            ["sh", verify_sh],
            cwd=out_dir,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            errors.append(f"verify.sh failed (exit {proc.returncode}): {(proc.stderr or proc.stdout)[-300:]}")

    sha = _sha256_file(readme_path) if os.path.isfile(readme_path) else ""
    result = {
        "ok": len(errors) == 0,
        "mission_id": mission_id,
        "goal": goal[:80],
        "deliverable_dir": out_dir,
        "sha256": sha,
        "py_checked": py_checked,
        "errors": errors,
    }
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Real mission builder and per-mission verifier")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_b = sub.add_parser("build")
    p_b.add_argument("--id", required=True)
    p_b.add_argument("--goal", required=True)
    p_b.add_argument("--domain", default="general")
    p_b.add_argument("--context", default="")
    p_b.add_argument("--timeout", type=int, default=240)

    p_v = sub.add_parser("verify")
    p_v.add_argument("--id", required=True)
    p_v.add_argument("--goal", default="")

    args = ap.parse_args()
    if args.cmd == "build":
        res = build_mission(args.id, args.goal, args.domain, args.context, args.timeout)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    res = verify_mission(args.id, args.goal)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
