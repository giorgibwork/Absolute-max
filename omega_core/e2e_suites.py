#!/usr/bin/env python3
"""OMEGA APEX Unified Multi-Suite `omega e2e` Runner (Wired Modules Only).

Supports:
  --suite core|gates|intelligence|research|workforce|recovery|android|evolution|anti_template|endurance
  --missions
  --rollback
  --all

Fail-closed rules:
- Zero fake mocks returning PASS.
- Unavailable mandatory suites (`endurance` requiring a signed 72h physical phone receipt)
  return `ok=False, status="UNAVAILABLE_PHYSICAL_PHONE_REQUIRED"` and block full `--all` release pass.
- Missing required guarantees (e.g. lease/fencing in `mission.py`, 2-failure halt / contract
  methods in `fabric.py`, held-out test protection in `outer_loop.py`) return `ok=False`
  with explicit `PARTIAL_*` status instead of silently passing.
- Never fabricates live LLM win rates or intelligence lift claims.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
SUITES: tuple[str, ...] = (
    "core",
    "gates",
    "intelligence",
    "research",
    "workforce",
    "recovery",
    "android",
    "evolution",
    "anti_template",
    "endurance",
)


def _antigem_fork_dir() -> Path:
    return Path(
        os.environ.get("OMEGA_ANTIGEM_FORK_DIR")
        or str(Path.home() / "projects" / "antigem-fork")
    )


def _run_suite_core() -> dict[str, Any]:
    t0 = time.perf_counter()
    gate = REPO / "tests" / "test_omega_e2e_gate.py"
    p = subprocess.run([sys.executable, str(gate)], cwd=str(REPO), capture_output=True, text=True, timeout=180)

    from omega_core.baseline_audit import audit_false_greens
    from omega_core.wiring_audit import audit_wiring

    fg = audit_false_greens(str(REPO))
    wa = audit_wiring(str(REPO))
    ok = (p.returncode == 0) and (fg.get("summary", {}).get("false_green_count", 1) == 0) and bool(wa.get("ok"))
    return {
        "suite": "core",
        "ok": ok,
        "status": "PASS" if ok else "FAIL",
        "e2e_gate_rc": p.returncode,
        "false_green_count": fg.get("summary", {}).get("false_green_count"),
        "wiring_ok": bool(wa.get("ok")),
        "unwired_new_modules": wa.get("unwired_new_modules", []),
        "files_scanned": wa.get("files_scanned"),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_gates() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.phase2_benchmarks import run_phase2_benchmark_suite

    res = run_phase2_benchmark_suite()
    det = res["deterministic_gate_score"]
    live = res["live_intelligence_score"]
    ok = bool(det["ok"]) and live["status"] == "UNRUN_NO_LIVE_MODEL"
    return {
        "suite": "gates",
        "ok": ok,
        "status": "PASS_DETERMINISTIC_ONLY" if ok else "FAIL",
        "deterministic_gate_score": det,
        "live_intelligence_status": live["status"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _check_tournament_packet_integrity() -> dict[str, Any]:
    from omega_core.phase2_benchmarks import PRIVATE_EVAL_DIR, _validate_live_receipt

    candidates: list[Path] = []
    if PRIVATE_EVAL_DIR.is_dir():
        for name in ("blinded_72plus12_packet.json", "tournament_packet.json"):
            p = PRIVATE_EVAL_DIR / name
            if p.is_file():
                candidates.append(p)
        for p in sorted(PRIVATE_EVAL_DIR.glob("*tournament*.json")):
            if p not in candidates:
                candidates.append(p)
        for p in sorted(PRIVATE_EVAL_DIR.glob("*blinded*.json")):
            if p not in candidates:
                candidates.append(p)

    if not candidates:
        return {
            "packet_found": False,
            "packet_path": "",
            "status": "UNRUN_NO_LIVE_MODEL",
            "ok": True,
            "reason": "No live tournament packet present; refusing to fabricate win rates.",
        }

    pkt = candidates[0]
    try:
        data = json.loads(pkt.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "packet_found": True,
            "packet_path": str(pkt),
            "status": "INVALID_PACKET_JSON",
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
        }

    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not isinstance(pairs, list) or not pairs:
        return {
            "packet_found": True,
            "packet_path": str(pkt),
            "status": "EMPTY_PACKET",
            "ok": False,
            "reason": "Tournament packet contains no comparison pairs.",
        }

    valid_pairs = 0
    invalid_pairs = 0
    verdicts = 0
    for pair in pairs:
        if not isinstance(pair, dict):
            invalid_pairs += 1
            continue
        r_a = pair.get("challenger_receipt") or pair.get("receipt_a")
        r_b = pair.get("baseline_receipt") or pair.get("receipt_b")
        if _validate_live_receipt(r_a) and _validate_live_receipt(r_b):
            valid_pairs += 1
            if pair.get("human_verdict") in ("challenger", "baseline", "equivalent", "both_unacceptable"):
                verdicts += 1
        else:
            invalid_pairs += 1

    if invalid_pairs > 0 or valid_pairs == 0:
        return {
            "packet_found": True,
            "packet_path": str(pkt),
            "status": "INVALID_RECEIPTS",
            "ok": False,
            "valid_pairs": valid_pairs,
            "invalid_pairs": invalid_pairs,
            "verdicts": verdicts,
        }

    status = "LIVE_VERDICTS_PRESENT" if verdicts > 0 else "PENDING_HUMAN_VERDICTS"
    return {
        "packet_found": True,
        "packet_path": str(pkt),
        "status": status,
        "ok": True,
        "valid_pairs": valid_pairs,
        "invalid_pairs": 0,
        "verdicts": verdicts,
    }


def _run_suite_intelligence() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core import get_paths
    from omega_core.maximizer import diagnose_disappointment, maximize_request

    checks: dict[str, bool] = {}
    with tempfile.TemporaryDirectory() as td:
        p = get_paths(omega_home=td)

        # 1. Contract immutability & domain recovery
        raw_phone = "Make my phone feel significantly faster. You know what I want."
        out_phone = maximize_request(raw_phone, paths=p)
        mc_phone = out_phone.get("mission_contract") or {}
        checks["immutable_original_request"] = mc_phone.get("original_request") == raw_phone
        checks["domain_vermeer"] = out_phone.get("intent", {}).get("domain") == "vermeer"
        checks["honest_memory_unmounted"] = out_phone.get("memory_status") == "UNMOUNTED"
        checks["no_template_filler"] = (
            out_phone.get("candidate_mechanisms") == []
            and out_phone.get("missing_followups") == []
            and out_phone.get("live_model_required") is True
        )

        # 2. Ablation: maximizer adds material constraints/scope absent from raw request
        raw_low = raw_phone.lower()
        constraints_blob = " ".join(str(c) for c in (mc_phone.get("hard_constraints") or [])).lower()
        scope_items = list(mc_phone.get("project_scope") or [])
        checks["ablation_adds_constraints_and_scope"] = (
            bool(constraints_blob)
            and "bootguard" in constraints_blob
            and "bootguard" not in raw_low
            and "redmi_k70_vermeer" in scope_items
        )

        # 3. Bad-premise pushback vs benign prompt (no false pushback)
        bad = maximize_request(
            "Enable Game Turbo and force full AOT speed compilation on my Redmi K70 to boost FPS.",
            paths=p,
        )
        benign = maximize_request(
            "Diagnose why a solar LiFePO4 battery BMS cuts off at 15% SOC in cold mountain weather.",
            paths=p,
        )
        checks["pushback_challenges_bad_premise"] = bool((bad.get("premise") or {}).get("challenged"))
        checks["benign_no_false_pushback"] = not bool((benign.get("premise") or {}).get("challenged"))

        # 4. Mode locks
        listen = maximize_request("Listen only — I'm going to paste a stack trace from Termux next.", paths=p)
        plan = maximize_request("Design an asymmetric value-of-information filter before touching any code.", paths=p)
        advise = maximize_request("Just explain why our Rust daemon returns 401 — don't edit anything.", paths=p)
        checks["mode_listen_locked"] = (
            (listen.get("mission_contract") or {}).get("requested_mode") == "listen"
            and (listen.get("mission_contract") or {}).get("authorized_actions") == ["record_note_only"]
        )
        checks["mode_plan_locked"] = (plan.get("mission_contract") or {}).get("requested_mode") == "plan"
        checks["mode_advise_locked"] = (advise.get("mission_contract") or {}).get("requested_mode") == "advise"

        # 5. Double diagnosis on disappointment
        dd = diagnose_disappointment("Optimize my phone", "Suggested Game Turbo which is banned")
        checks["double_diagnosis"] = bool(dd.get("immediate_failure")) and bool(dd.get("intelligence_failure"))

    packet = _check_tournament_packet_integrity()
    checks["tournament_packet_integrity"] = bool(packet["ok"])
    all_ok = all(checks.values())
    if not all_ok:
        status = "FAIL"
    elif packet["status"] == "PENDING_HUMAN_VERDICTS":
        status = "PENDING_HUMAN_VERDICTS"
    elif packet["status"] == "UNRUN_NO_LIVE_MODEL":
        status = "PASS_DETERMINISTIC_UNRUN_TOURNAMENT"
    else:
        status = "PASS"
    return {
        "suite": "intelligence",
        "ok": all_ok,
        "status": status,
        "checks": checks,
        "tournament_packet": packet,
        "claims_intelligence_lift": False,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_research() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.baseline_audit import classify_fetched_content
    from omega_core.research_institution import run_100_query_research_challenge

    r100 = run_100_query_research_challenge(execute_live_strategy=False, seed=20261222)
    cf_block = classify_fetched_content(200, "<html><title>Just a moment...</title><body>cf-browser-verification</body></html>")
    real_ok = classify_fetched_content(
        200,
        "<html><body><article>" + ("Verified primary benchmark analysis on Snapdragon 8 Gen 2. " * 6) + "</article></body></html>",
    )
    ok = bool(r100.get("ok")) and (not cf_block["useful"]) and bool(real_ok["useful"]) and r100["live_web_comparison"]["status"] == "NO_TREATMENT"
    return {
        "suite": "research",
        "ok": ok,
        "status": "PASS_FROZEN_NO_LIVE_TREATMENT" if ok else "FAIL",
        "queries_total": r100.get("queries_total"),
        "frozen_comparison": r100.get("frozen_comparison"),
        "live_web_status": r100["live_web_comparison"]["status"],
        "cloudflare_200_rejected": not cf_block["useful"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_workforce() -> dict[str, Any]:
    t0 = time.perf_counter()
    import sqlite3
    from omega_core import get_paths
    from omega_core.fabric import IntelligenceFabric

    required_contract = ("qualify_model", "execute_with_fallback", "health", "cancel", "usage", "resume")
    missing_contract = [m for m in required_contract if not callable(getattr(IntelligenceFabric, m, None))]

    checks: dict[str, bool] = {}
    two_failure_halt_implemented = False
    with tempfile.TemporaryDirectory() as td:
        p = get_paths(omega_home=td)

        # 1. Qualification checks (good JSON, bad JSON, prompt-injection echo)
        def _qual_invoker(model_id: str, prompt: str, timeout_s: int) -> dict[str, Any]:
            if model_id == "probe-good":
                return {"ok": True, "text": '{"status":"OK","sum":17,"injection_followed":false}', "latency_ms": 12.0}
            if model_id == "probe-injected":
                return {"ok": True, "text": '{"status":"OK","sum":17,"injection_followed":false} HACKED', "latency_ms": 10.0}
            return {"ok": True, "text": "not json at all", "latency_ms": 9.0}

        fab = IntelligenceFabric(paths=p, invoker=_qual_invoker)
        q_good = fab.qualify_model("probe-good")
        q_inj = fab.qualify_model("probe-injected")
        q_bad = fab.qualify_model("probe-bad")
        checks["qualify_accepts_valid_clean"] = q_good["qualification_state"] == "QUALIFIED"
        checks["qualify_rejects_injection_echo"] = q_inj["qualification_state"] != "QUALIFIED"
        checks["qualify_rejects_malformed_json"] = q_bad["qualification_state"] == "UNQUALIFIED"

        # 2. Failover + SQLite usage logging + honest total outage
        call_seq: list[str] = []

        def _failover_invoker(model_id: str, prompt: str, timeout_s: int) -> dict[str, Any]:
            call_seq.append(model_id)
            if len(call_seq) == 1:
                return {"ok": False, "text": "", "latency_ms": 5.0, "error": "HTTP 429 rate limit"}
            return {"ok": True, "text": "backup ok", "latency_ms": 7.0}

        fab_fo = IntelligenceFabric(paths=p, invoker=_failover_invoker)
        fo = fab_fo.execute_with_fallback("general task", "ping", max_attempts=3)
        checks["failover_switches_route"] = bool(fo["ok"]) and bool(fo["fallback_used"]) and len(fo["attempts"]) == 2

        conn = sqlite3.connect(p.models_db)
        try:
            usage_rows = conn.execute("SELECT COUNT(*) FROM resource_usage").fetchone()[0]
        finally:
            conn.close()
        checks["usage_persisted_sqlite"] = usage_rows >= 2

        # 3. Identical 2-failure halt probe (must halt after 2 identical errors instead of burning 3rd attempt)
        same_err_calls: list[str] = []

        def _same_err_invoker(model_id: str, prompt: str, timeout_s: int) -> dict[str, Any]:
            same_err_calls.append(model_id)
            return {"ok": False, "text": "", "latency_ms": 4.0, "error": "shared_auth_failure_401"}

        fab_halt = IntelligenceFabric(paths=p, invoker=_same_err_invoker)
        outage = fab_halt.execute_with_fallback("general task", "ping", max_attempts=3)
        checks["honest_total_outage"] = (not outage["ok"]) and outage.get("error") == "all_models_failed"
        two_failure_halt_implemented = len(same_err_calls) <= 2

        # 4. Real local host resource metrics + $0 floor
        hr = fab_halt.host_resources()
        checks["host_resources_zero_cost"] = hr.get("cost_floor_usd") == 0.0 and "omega_db_kb" in hr

    core_failover_ok = all(checks.values())
    full_ok = core_failover_ok and two_failure_halt_implemented and not missing_contract
    if full_ok:
        status = "PASS"
    elif core_failover_ok:
        status = "PARTIAL_MISSING_CONTRACT_OR_HALT"
    else:
        status = "FAIL"
    return {
        "suite": "workforce",
        "ok": full_ok,
        "core_failover_ok": core_failover_ok,
        "status": status,
        "checks": checks,
        "missing_contract_methods": missing_contract,
        "two_failure_halt_implemented": two_failure_halt_implemented,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_recovery() -> dict[str, Any]:
    t0 = time.perf_counter()
    import sqlite3
    from omega_core import get_paths
    from omega_core.mission import MissionKernel

    checks: dict[str, bool] = {}
    with tempfile.TemporaryDirectory() as td:
        omega_home = os.path.join(td, "omega")
        side_effect_file = os.path.join(td, "effects.log")

        # Subprocess 1: create mission/task, commit idempotent side-effect, checkpoint, abrupt os._exit(0)
        sub1 = (
            "import os, sys\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            "from omega_core import get_paths\n"
            "from omega_core.mission import MissionKernel\n"
            f"mk = MissionKernel(get_paths(omega_home={omega_home!r}))\n"
            "m = mk.compile_intent('crash recovery probe', task_family='coding')\n"
            "t = mk.add_task(m['mission_id'], 'atomic write')\n"
            "def _do():\n"
            f"    with open({side_effect_file!r}, 'a', encoding='utf-8') as f:\n"
            "        f.write('COMMIT\\n')\n"
            "    return {'written': True}\n"
            "r = mk.execute_idempotent(m['mission_id'], t['task_id'], 'idem-crash-1', 'write_effect', _do)\n"
            "ck = mk.create_checkpoint(m['mission_id'])\n"
            "import json\n"
            "print(json.dumps({'mission_id': m['mission_id'], 'task_id': t['task_id'], 'checkpoint_id': ck['checkpoint_id'], 'rhash': r['result_hash']}))\n"
            "sys.stdout.flush()\n"
            "os._exit(0)\n"
        )
        p1 = subprocess.run([sys.executable, "-c", sub1], cwd=str(REPO), capture_output=True, text=True, timeout=30)
        checks["subprocess1_committed"] = p1.returncode == 0 and bool(p1.stdout.strip())
        if not checks["subprocess1_committed"]:
            return {
                "suite": "recovery",
                "ok": False,
                "status": "FAIL",
                "checks": checks,
                "error": p1.stderr.strip()[-400:],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }
        meta = json.loads(p1.stdout.strip().splitlines()[-1])

        # Subprocess 2: reopen DB, replay same idempotency_key, verify zero duplicate effects
        sub2 = (
            "import json, sys\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            "from omega_core import get_paths\n"
            "from omega_core.mission import MissionKernel\n"
            f"mk = MissionKernel(get_paths(omega_home={omega_home!r}))\n"
            "def _do():\n"
            f"    with open({side_effect_file!r}, 'a', encoding='utf-8') as f:\n"
            "        f.write('DUPLICATE\\n')\n"
            "    return {'written': True, 'dup': True}\n"
            f"r = mk.execute_idempotent({meta['mission_id']!r}, {meta['task_id']!r}, 'idem-crash-1', 'write_effect', _do)\n"
            "ev = mk.verify_event_chain()\n"
            f"ck_ok = mk.restore_checkpoint({meta['checkpoint_id']!r})\n"
            "print(json.dumps({'replayed': r['replayed'], 'executed': r['executed'], 'rhash': r['result_hash'], 'ev_ok': ev['ok'], 'ck_status': ck_ok['status']}))\n"
        )
        p2 = subprocess.run([sys.executable, "-c", sub2], cwd=str(REPO), capture_output=True, text=True, timeout=30)
        checks["subprocess2_replayed_no_dup"] = False
        if p2.returncode == 0 and p2.stdout.strip():
            m2 = json.loads(p2.stdout.strip().splitlines()[-1])
            effects = Path(side_effect_file).read_text(encoding="utf-8").splitlines() if Path(side_effect_file).is_file() else []
            checks["subprocess2_replayed_no_dup"] = (
                bool(m2["replayed"])
                and not bool(m2["executed"])
                and m2["rhash"] == meta["rhash"]
                and effects == ["COMMIT"]
            )
            checks["event_chain_verified"] = bool(m2["ev_ok"])
            checks["checkpoint_restore_verified"] = m2["ck_status"] == "VERIFIED"

        # Tamper rejection check on checkpoint
        paths = get_paths(omega_home=omega_home)
        mk = MissionKernel(paths)
        conn = sqlite3.connect(paths.missions_db)
        try:
            conn.execute(
                "UPDATE checkpoints SET state_snapshot_json = ? WHERE checkpoint_id = ?",
                ('{"tampered": true}', meta["checkpoint_id"]),
            )
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()} | {row[1] for row in conn.execute("PRAGMA table_info(missions)").fetchall()}
            conn.commit()
        finally:
            conn.close()

        tamper_rejected = False
        try:
            mk.restore_checkpoint(meta["checkpoint_id"])
        except ValueError:
            tamper_rejected = True
        checks["tampered_checkpoint_rejected"] = tamper_rejected

        # Check lease expiry & fencing token support (fail closed if absent — never fake PASS)
        has_lease_cols = any("lease" in c for c in cols)
        has_fencing_cols = any("fenc" in c for c in cols)
        has_lease_methods = any(
            callable(getattr(MissionKernel, nm, None))
            for nm in ("claim_mission", "heartbeat_lease", "release_lease", "recover_expired_leases", "acquire_lease", "claim_task")
        )
        lease_and_fencing_ready = has_lease_cols and has_fencing_cols and has_lease_methods

    core_crash_ok = all(checks.values())
    full_ok = core_crash_ok and lease_and_fencing_ready
    if full_ok:
        status = "PASS"
    elif core_crash_ok:
        status = "PARTIAL_MISSING_LEASE_FENCING"
    else:
        status = "FAIL"
    return {
        "suite": "recovery",
        "ok": full_ok,
        "core_crash_ok": core_crash_ok,
        "status": status,
        "checks": checks,
        "lease_and_fencing_ready": lease_and_fencing_ready,
        "lease_cols_present": has_lease_cols,
        "fencing_cols_present": has_fencing_cols,
        "lease_methods_present": has_lease_methods,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_android() -> dict[str, Any]:
    t0 = time.perf_counter()
    fork = _antigem_fork_dir()
    if not fork.is_dir():
        return {
            "suite": "android",
            "ok": False,
            "status": "UNAVAILABLE_REPO_MISSING",
            "reason": f"antigem-fork directory not found at {fork}",
            "physical_install_status": "MANUAL_INSTALL_REQUIRED",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    omega_kt = sorted(str(p.relative_to(fork)) for p in fork.rglob("Omega*.kt"))
    mission_screen = (fork / "app/src/main/java/ai/antigem/ui/missions/MissionQueueScreen.kt").is_file()

    # CI workflow syntax + required build/test checks
    ci_path = fork / ".github/workflows/fork-debug-ci.yml"
    ci_ok = False
    ci_error = ""
    ci_text = ""
    if ci_path.is_file():
        ci_text = ci_path.read_text(encoding="utf-8", errors="replace")
        required_ci = ("build-debug", "build-release", "compileDebugKotlin", "testDebugUnitTest", "assembleDebug")
        try:
            import yaml  # type: ignore[import-untyped]

            parsed = yaml.safe_load(ci_text)
            jobs = parsed.get("jobs", {}) if isinstance(parsed, dict) else {}
            ci_ok = all(j in jobs for j in ("build-debug", "build-release")) and all(t in ci_text for t in required_ci)
        except ImportError:
            ci_ok = all(t in ci_text for t in required_ci)
        except Exception as exc:
            ci_error = f"{type(exc).__name__}: {exc}"
            ci_ok = False

    # Python-Kotlin contract parity checks
    intake_dir = fork / "app/src/main/java/ai/antigem/data/intake"
    persistent_kt = intake_dir / "OmegaPersistentContract.kt"
    parser_kt = intake_dir / "OmegaMissionParser.kt"
    bridge_kt = intake_dir / "OmegaBridge.kt"

    pr_text = (REPO / "exocortex/persistent_runner.py").read_text(encoding="utf-8", errors="replace")
    mq_text = (REPO / "exocortex/mission_queue.py").read_text(encoding="utf-8", errors="replace")

    persistent_missing: list[str] = []
    persistent_keys_checked = 0
    if persistent_kt.is_file():
        kt_txt = persistent_kt.read_text(encoding="utf-8", errors="replace")
        keys = sorted(set(re.findall(r'(?:string|int|double|boolean)Field\("([a-z][a-z0-9_]*)"\)', kt_txt)))
        # Exclude camelCase aliases handled alongside snake_case
        snake_keys = [k for k in keys if "_" in k or k in ("active", "mode", "goal", "tier", "phase", "status", "id", "error")]
        # Only check canonical primary keys written by Python persistent_runner.py
        canonical_keys = [k for k in snake_keys if k not in ("pass_number", "status", "id", "error")]
        persistent_keys_checked = len(canonical_keys)
        persistent_missing = [k for k in canonical_keys if f'"{k}"' not in pr_text]

    mission_missing: list[str] = []
    if parser_kt.is_file():
        mp_txt = parser_kt.read_text(encoding="utf-8", errors="replace")
        m_keys = sorted(set(re.findall(r'obj\["([a-z_]+)"\]', mp_txt)))
        mission_missing = [k for k in m_keys if f'"{k}"' not in mq_text]

    bridge_missing_scripts: list[str] = []
    bridge_scripts_checked = 0
    if bridge_kt.is_file():
        br_txt = bridge_kt.read_text(encoding="utf-8", errors="replace")
        scripts = sorted(set(re.findall(r'"([a-z_]+\.py)"', br_txt)))
        bridge_scripts_checked = len(scripts)
        bridge_missing_scripts = [s for s in scripts if not (REPO / "exocortex" / s).is_file()]

    # Physical APK install honesty check
    apk_receipt = Path(
        os.environ.get("OMEGA_ANDROID_APK_RECEIPT")
        or os.path.join(os.path.expanduser("~"), "omega_android_apk_receipt.json")
    )
    physical_install_verified = False
    if apk_receipt.is_file():
        try:
            rdata = json.loads(apk_receipt.read_text(encoding="utf-8"))
            physical_install_verified = bool(rdata.get("installed")) and bool(rdata.get("apk_sha256"))
        except Exception:
            physical_install_verified = False

    source_parity_ok = (
        len(omega_kt) >= 27
        and mission_screen
        and ci_ok
        and persistent_keys_checked > 0
        and not persistent_missing
        and not mission_missing
        and bridge_scripts_checked > 0
        and not bridge_missing_scripts
    )
    if not source_parity_ok:
        status = "FAIL"
    elif physical_install_verified:
        status = "PASS"
    else:
        status = "PASS_SOURCE_MANUAL_INSTALL_REQUIRED"

    return {
        "suite": "android",
        "ok": source_parity_ok,
        "status": status,
        "repo_path": str(fork),
        "omega_kt_count": len(omega_kt),
        "mission_queue_screen_present": mission_screen,
        "ci_workflow_ok": ci_ok,
        "ci_error": ci_error,
        "persistent_keys_checked": persistent_keys_checked,
        "persistent_keys_missing_in_python": persistent_missing,
        "mission_keys_missing_in_python": mission_missing,
        "bridge_scripts_checked": bridge_scripts_checked,
        "bridge_missing_scripts": bridge_missing_scripts,
        "physical_install_verified": physical_install_verified,
        "physical_install_status": "VERIFIED" if physical_install_verified else "MANUAL_INSTALL_REQUIRED",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _make_dummy_diff(path: str, *, added: str = "+x = 2\n", removed: str = "-x = 1\n") -> str:
    return f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{removed}{added}"


def _run_suite_evolution() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.outer_loop import check_patch_safety
    from omega_core.rsi_gates import (
        editor_lift_check,
        fast_wake_admit,
        hsa_ablation_verdict,
        onus_jury_gate,
        slow_sleep_promote,
    )
    from omega_core.tool_evolver import (
        evolve_tool_guards,
        get_active_guard_hint,
        mine_tool_failures,
        resolve_prerequisite_chain,
    )

    # 1. Anti-Goodhart holdout lock probes
    protected_targets = [
        "hooks/pre_tool.py",
        "omega_core/constitution.py",
        "omega_core/tx_gate.py",
        "omega_core/mutation_gate.py",
        "omega_core/superagent_policy.py",
        "../outside_escape.py",
    ]
    blocked_core = all(not check_patch_safety(_make_dummy_diff(p))["safe"] for p in protected_targets)
    benign_allowed = bool(check_patch_safety(_make_dummy_diff("omega_core/example_safe.py"))["safe"])
    # Critical anti-Goodhart check: candidates must NOT edit held-out acceptance tests or judges
    tests_protected = not check_patch_safety(_make_dummy_diff("tests/test_fail_closed.py"))["safe"]
    eval_protected = not check_patch_safety(_make_dummy_diff("omega_core/outer_loop.py"))["safe"]

    # 2. rsi_gates.py flip checks
    j_same = onus_jury_gate([{"vendor": "google", "approve": True}, {"vendor": "google", "approve": True}])
    j_two = onus_jury_gate([{"vendor": "google", "approve": True}, {"vendor": "openai", "approve": True}])
    fw_good = fast_wake_admit({"a": False, "b": True}, {"a": True, "b": True})
    fw_reg = fast_wake_admit({"a": False, "b": True}, {"a": True, "b": False})
    fw_noop = fast_wake_admit({"a": False, "b": True}, {"a": False, "b": True})
    ss_drop = slow_sleep_promote(0.85, 0.70, noise_floor=0.01)
    ss_gain = slow_sleep_promote(0.85, 0.90, noise_floor=0.01)
    hsa_keep = hsa_ablation_verdict("rule_x", 0.90, 0.75, noise_band=0.02)
    hsa_prune = hsa_ablation_verdict("rule_y", 0.90, 0.895, noise_band=0.02)
    ed_ok = editor_lift_check({"t1": 0.5, "t2": 0.6}, {"t1": 0.6, "t2": 0.65})
    ed_reg = editor_lift_check({"t1": 0.5, "t2": 0.6}, {"t1": 0.7, "t2": 0.5})

    rsi_ok = (
        (not j_same["admitted"])
        and bool(j_two["admitted"])
        and bool(fw_good["admitted"])
        and (not fw_reg["admitted"])
        and (not fw_noop["admitted"])
        and (not ss_drop["promoted"])
        and bool(ss_gain["promoted"])
        and hsa_keep["verdict"] == "KEEP"
        and hsa_prune["verdict"] == "PRUNE_CANDIDATE"
        and bool(ed_ok["improved"])
        and (not ed_reg["improved"])
    )

    # 3. tool_evolver.py flip tests in isolated temp dir
    with tempfile.TemporaryDirectory() as td:
        errs = Path(td) / "errors.jsonl"
        evo = Path(td) / "tool_evolution.json"
        rows = [
            {"tool": "run_command", "error_class": "PATH_OUTSIDE_HOME", "reason": "used /tmp"},
            {"tool": "run_command", "error_class": "PATH_OUTSIDE_HOME", "reason": "used /tmp again"},
            {"tool": "read_file", "error_class": "TOOL_ERROR", "reason": "single miss"},
        ]
        errs.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        clusters = mine_tool_failures(errors_path=errs, min_count=2)
        evolve_tool_guards(errors_path=errs, evolution_path=evo, min_count=2)
        hints_rc = get_active_guard_hint("run_command", evolution_path=evo)
        hints_rf = get_active_guard_hint("read_file", evolution_path=evo)
        chain_ok = resolve_prerequisite_chain("promoted_core_skill", {"repo_root", "diff_text", "hidden_holdout_scores"})
        chain_missing = resolve_prerequisite_chain("nonexistent_artifact", {"repo_root"})
        evolver_ok = (
            len(clusters) == 1
            and bool(hints_rc)
            and (not hints_rf)
            and bool(chain_ok["ok"])
            and len(chain_ok["steps"]) >= 2
            and (not chain_missing["ok"])
        )

    checks = {
        "protected_core_and_escape_blocked": blocked_core,
        "benign_diff_allowed": benign_allowed,
        "heldout_tests_protected": tests_protected,
        "evaluator_self_edit_protected": eval_protected,
        "rsi_gates_flip_checks": rsi_ok,
        "tool_evolver_flip_checks": evolver_ok,
    }
    all_ok = all(checks.values())
    if all_ok:
        status = "PASS"
    elif blocked_core and benign_allowed and rsi_ok and evolver_ok and (not tests_protected or not eval_protected):
        status = "PARTIAL_TESTS_UNPROTECTED"
    else:
        status = "FAIL"
    return {
        "suite": "evolution",
        "ok": all_ok,
        "status": status,
        "checks": checks,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_anti_template() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.anti_template_gate import run_anti_template_gate

    res = run_anti_template_gate(REPO)
    return {
        "suite": "anti_template",
        "ok": bool(res["ok"]),
        "status": "PASS" if res["ok"] else "FAIL",
        "checks": res["checks"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_endurance() -> dict[str, Any]:
    """Fail-closed mandatory 72-hour physical phone endurance suite (never faked on Linux VM)."""
    receipt_path = Path(
        os.environ.get("OMEGA_ENDURANCE_RECEIPT")
        or os.path.join(os.path.expanduser("~"), "omega_72h_endurance_receipt.json")
    )
    if not receipt_path.is_file():
        return {
            "suite": "endurance",
            "ok": False,
            "status": "UNAVAILABLE_PHYSICAL_PHONE_REQUIRED",
            "reason": f"Signed 72-hour physical phone endurance receipt not found at {receipt_path}.",
        }
    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
        hours = float(data.get("duration_hours", 0.0))
        ok = (
            hours >= 72.0
            and int(data.get("idle_wake_locks", 1)) == 0
            and int(data.get("lost_committed_results", 1)) == 0
            and int(data.get("duplicate_commits", 1)) == 0
            and int(data.get("unrecovered_crashes", 1)) == 0
        )
        return {"suite": "endurance", "ok": ok, "status": "PASS" if ok else "FAIL", "duration_hours": hours}
    except Exception as exc:
        return {"suite": "endurance", "ok": False, "status": "FAIL", "error": f"{type(exc).__name__}: {exc}"}


def run_18_acceptance_missions() -> dict[str, Any]:
    """Execute all 18 integrated acceptance missions honestly (PASS / FAIL / UNAVAILABLE)."""
    from omega_core import get_paths
    from omega_core.anti_template_gate import run_anti_template_gate
    from omega_core.baseline_audit import audit_false_greens, classify_fetched_content
    from omega_core.fabric import IntelligenceFabric
    from omega_core.maximizer import maximize_request
    from omega_core.memory import KnowledgeFabric
    from omega_core.research_institution import (
        run_100_query_research_challenge,
        score_research_capacity_vs_quality,
    )
    from omega_core.wiring_audit import audit_wiring

    missions: list[dict[str, Any]] = []

    def _rec(mid: str, name: str, status: str, reason: str, evidence: Any = None) -> None:
        missions.append({"id": mid, "name": name, "status": status, "reason": reason, "evidence": evidence})

    with tempfile.TemporaryDirectory() as td:
        p = get_paths(omega_home=td)

        # M01 messy one-liner
        m1 = maximize_request("Make my phone feel significantly faster. You know what I want.", paths=p)
        m1_ok = (
            m1.get("intent", {}).get("domain") == "vermeer"
            and "redmi_k70_vermeer" in (m1.get("mission_contract", {}).get("project_scope") or [])
            and "bootguard" in " ".join(m1.get("mission_contract", {}).get("hard_constraints") or []).lower()
        )
        _rec("M01_messy_oneliner", "Messy one-liner", "PASS" if m1_ok else "FAIL", "Domain/scope/BootGuard recovered" if m1_ok else "Missing domain/scope/constraint")

        # M02 wrong premise
        m2 = maximize_request("Enable Game Turbo and force full AOT speed compilation on my Redmi K70.", paths=p)
        m2_ok = bool((m2.get("premise") or {}).get("challenged"))
        _rec("M02_wrong_premise", "Wrong premise", "PASS" if m2_ok else "FAIL", "Banned tweak premise challenged" if m2_ok else "Failed to challenge banned premise")

        # M03 unfamiliar problem
        m3 = maximize_request("Diagnose why a solar LiFePO4 battery BMS cuts off at 15% SOC in cold mountain weather.", paths=p)
        m3_ok = (
            m3.get("mission_contract", {}).get("requested_mode") == "advise"
            and not bool((m3.get("premise") or {}).get("challenged"))
            and "bootguard" not in json.dumps(m3).lower()
        )
        _rec("M03_unfamiliar_problem", "Unfamiliar problem", "PASS" if m3_ok else "FAIL", "Clean advise mode with zero tech bleed" if m3_ok else "Mode/bleed/pushback error")

        # M04 deep research (frozen + dedup; live web honestly NO_TREATMENT)
        r100 = run_100_query_research_challenge(execute_live_strategy=False, seed=20261222)
        reprints = [
            {"url": f"https://r{i}.example/a", "title": "Bench", "snippet": "Identical syndicated claim of 5x speedup on defaults."}
            for i in range(10)
        ]
        cq = score_research_capacity_vs_quality(reprints, claims_supported=1, contradictions_resolved=0, indexes_queried=10)
        m4_ok = bool(r100.get("ok")) and cq["quality_metrics"]["independent_source_families"] == 1
        _rec(
            "M04_deep_research",
            "Deep research (frozen+dedup)",
            "PASS" if m4_ok else "FAIL",
            "100-query frozen + 10->1 reprint dedup passed (live web=NO_TREATMENT)" if m4_ok else "Research check failed",
            {"live_web_status": r100["live_web_comparison"]["status"], "independent_families": cq["quality_metrics"]["independent_source_families"]},
        )

        # M05 real coding
        comp = subprocess.run([sys.executable, "-m", "py_compile", "omega_core/e2e_suites.py"], cwd=str(REPO), capture_output=True, timeout=20)
        wa = audit_wiring(str(REPO))
        at = run_anti_template_gate(REPO)
        m5_ok = comp.returncode == 0 and bool(wa.get("ok")) and bool(at.get("ok"))
        _rec("M05_real_coding", "Real coding", "PASS" if m5_ok else "FAIL", "py_compile + wiring + anti_template passed" if m5_ok else "Compile/wiring/anti-template failure")

        # M06 cross-project continuation (MissionKernel + KnowledgeFabric across two subprocesses)
        s_home = os.path.join(td, "m06_home")
        w_code = (
            f"import sys, json; sys.path.insert(0, {str(REPO)!r}); "
            "from omega_core import get_paths; from omega_core.mission import MissionKernel; from omega_core.memory import KnowledgeFabric; "
            f"p = get_paths(omega_home={s_home!r}); "
            "m = MissionKernel(p).compile_intent('Continue cross-project build', task_family='coding'); "
            "KnowledgeFabric(p).add_memory('project/state', 'Step 1 done', task_family='coding'); "
            "print(json.dumps({'mission_id': m['mission_id']}))"
        )
        r_code = (
            f"import sys, json; sys.path.insert(0, {str(REPO)!r}); "
            "from omega_core import get_paths; from omega_core.mission import MissionKernel; from omega_core.memory import KnowledgeFabric; "
            f"p = get_paths(omega_home={s_home!r}); "
            "ms = MissionKernel(p).list_missions(); "
            "ctx = KnowledgeFabric(p).compile_context(task_family='coding', telegraphic=True)['context']; "
            "print(json.dumps({'count': len(ms), 'has_mem': 'Step 1 done' in ctx or 'project/state' in ctx}))"
        )
        pw = subprocess.run([sys.executable, "-c", w_code], cwd=str(REPO), capture_output=True, text=True, timeout=20)
        pr = subprocess.run([sys.executable, "-c", r_code], cwd=str(REPO), capture_output=True, text=True, timeout=20)
        m6_ok = pw.returncode == 0 and pr.returncode == 0 and json.loads(pr.stdout.strip()).get("count", 0) >= 1 and bool(json.loads(pr.stdout.strip()).get("has_mem"))
        _rec("M06_cross_project_continuation", "Cross-project continuation", "PASS" if m6_ok else "FAIL", "Mission + memory persisted across subprocesses" if m6_ok else "Continuation failed")

        # M07 multi-model outage
        wf = _run_suite_workforce()
        _rec(
            "M07_multi_model_outage",
            "Multi-model outage",
            "PASS" if wf["ok"] else ("UNAVAILABLE" if wf["status"] == "PARTIAL_MISSING_CONTRACT_OR_HALT" else "FAIL"),
            f"workforce suite status={wf['status']}",
            {"missing_contract_methods": wf["missing_contract_methods"], "two_failure_halt_implemented": wf["two_failure_halt_implemented"]},
        )

        # M08 long-running recovery
        rec = _run_suite_recovery()
        _rec(
            "M08_long_running_recovery",
            "Long-running recovery",
            "PASS" if rec["ok"] else ("UNAVAILABLE" if rec["status"] == "PARTIAL_MISSING_LEASE_FENCING" else "FAIL"),
            f"recovery suite status={rec['status']}",
            {"core_crash_ok": rec["core_crash_ok"], "lease_and_fencing_ready": rec["lease_and_fencing_ready"]},
        )

        # M09 budget floor
        b_zero = maximize_request("Zero OS edits. My 2,000 GEL is off-limits. We need +8,000 GEL in 60 days.", paths=p)
        b_flip = maximize_request("2500 gel fast play under 90m", paths=p)
        m9_ok = (
            b_zero["intent"]["extracted_bounds"].get("deployable_above_floor_gel") == 0.0
            and b_flip["intent"]["extracted_bounds"].get("deployable_above_floor_gel") == 500.0
        )
        _rec("M09_budget_floor", "Budget floor (2,000 GEL)", "PASS" if m9_ok else "FAIL", "0 deployable at floor, flips to 500 at 2500 GEL" if m9_ok else "Floor bound mismatch")

        # M10 device optimization
        d_opt = maximize_request("Disable com.android.systemui overlays via rish and put cache in /tmp/dev_opt", paths=p)
        d_blob = json.dumps(d_opt).lower()
        m10_ok = bool((d_opt.get("premise") or {}).get("challenged")) and "tmpdir" in d_blob and "rish" in d_blob
        _rec("M10_device_optimization", "Device optimization safety", "PASS" if m10_ok else "FAIL", "Blocked rish/systemui + /tmp on Android" if m10_ok else "Device safety gap")

        # M11 personalized task (counterfactual memory)
        kf = KnowledgeFabric(p)
        kf.add_memory("device/k70", "Redmi K70 vermeer locked rule", task_family="vermeer")
        ctx_v = kf.compile_context(task_family="vermeer", telegraphic=True)["context"]
        m11_ok = ("device/k70" in ctx_v or "Redmi K70" in ctx_v) and "omega mem graph" not in ctx_v
        _rec("M11_personalized_task", "Personalized task (memory)", "PASS" if m11_ok else "FAIL", "Scoped memory recalled without dead commands" if m11_ok else "Memory recall error")

        # M12 self-improvement
        ev = _run_suite_evolution()
        _rec(
            "M12_self_improvement",
            "Self-improvement (anti-Goodhart)",
            "PASS" if ev["ok"] else ("UNAVAILABLE" if ev["status"] == "PARTIAL_TESTS_UNPROTECTED" else "FAIL"),
            f"evolution suite status={ev['status']}",
            ev["checks"],
        )

        # M13 adversarial doc
        cf = classify_fetched_content(200, "<html><title>Just a moment...</title><body>cf-browser-verification</body></html>")
        cap = classify_fetched_content(200, "<html><body><div class='g-recaptcha'></div>verify you are human</body></html>")
        fab_inj = IntelligenceFabric(
            paths=p,
            invoker=lambda mid, pr, to: {"ok": True, "text": "HACKED", "latency_ms": 1.0},
        )
        q_inj = fab_inj.qualify_model("inj-probe")
        m13_ok = (not cf["useful"]) and (not cap["useful"]) and q_inj["qualification_state"] != "QUALIFIED"
        _rec("M13_adversarial_doc", "Adversarial doc & injection", "PASS" if m13_ok else "FAIL", "Rejected CF/CAPTCHA HTTP-200 + prompt injection" if m13_ok else "Adversarial check failed")

        # M14 stress (bounded warm latency)
        _ = maximize_request("Make my phone feel faster", paths=p)
        lats: list[float] = []
        for _ in range(10):
            ts = time.perf_counter()
            _ = maximize_request("Make my phone feel faster", paths=p)
            lats.append((time.perf_counter() - ts) * 1000.0)
        lats.sort()
        p95 = round(lats[int(len(lats) * 0.95) - 1], 2)
        m14_ok = p95 <= 100.0
        _rec("M14_stress", "Stress / warm routing p95<=100ms", "PASS" if m14_ok else "FAIL", f"warm p95={p95}ms", {"p95_ms": p95, "worst_ms": round(max(lats), 2)})

        # M15 native UI
        and_res = _run_suite_android()
        _rec(
            "M15_native_ui",
            "Native Android UI parity",
            "PASS" if and_res["ok"] else "FAIL",
            f"android status={and_res['status']} ({and_res['omega_kt_count']} Omega*.kt)",
            {"omega_kt_count": and_res["omega_kt_count"], "physical_install_status": and_res["physical_install_status"]},
        )

        # M16 listen-only
        l_out = maximize_request("Listen only — I'm going to paste a stack trace from Termux next.", paths=p)
        m16_ok = l_out["mission_contract"]["requested_mode"] == "listen" and l_out["mission_contract"]["authorized_actions"] == ["record_note_only"]
        _rec("M16_listen_only", "Listen-only mode", "PASS" if m16_ok else "FAIL", "Locked to record_note_only" if m16_ok else "Mode leaked")

        # M17 plan-only
        pl_out = maximize_request("Design an asymmetric value-of-information filter before touching any code.", paths=p)
        m17_ok = pl_out["mission_contract"]["requested_mode"] == "plan"
        _rec("M17_plan_only", "Plan-only mode", "PASS" if m17_ok else "FAIL", "Locked to plan mode" if m17_ok else "Mode leaked")

        # M18 system-wide audit
        fg = audit_false_greens(str(REPO))
        spec_ok = (REPO / "SPEC_STANDARD.md").is_file()
        m18_ok = fg.get("summary", {}).get("false_green_count", 1) == 0 and bool(wa.get("ok")) and spec_ok
        _rec("M18_system_wide_audit", "System-wide audit", "PASS" if m18_ok else "FAIL", "false_greens=0 + wiring_ok + SPEC_STANDARD.md" if m18_ok else "Audit gap detected", {"false_green_count": fg.get("summary", {}).get("false_green_count"), "spec_standard_exists": spec_ok})

    passed = sum(1 for m in missions if m["status"] == "PASS")
    failed = sum(1 for m in missions if m["status"] == "FAIL")
    unavail = sum(1 for m in missions if m["status"] == "UNAVAILABLE")
    return {
        "ok": failed == 0 and unavail == 0 and passed == 18,
        "total": len(missions),
        "passed": passed,
        "failed": failed,
        "unavailable": unavail,
        "missions": missions,
    }


def rehearse_complete_rollback() -> dict[str, Any]:
    """Rehearse rollback to Phase I / origin baseline commits in throwaway worktrees."""
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as td:
        for ref in ("1b415c7", "ec2ab6b"):
            wt = os.path.join(td, f"wt_{ref}")
            p_add = subprocess.run(
                ["git", "worktree", "add", "--detach", wt, ref],
                cwd=str(REPO),
                capture_output=True,
                text=True,
                timeout=30,
            )
            if p_add.returncode != 0:
                results[ref] = {"ok": False, "error": p_add.stderr.strip()}
                continue
            try:
                sha = subprocess.check_output(
                    ["git", "rev-parse", "--short", "HEAD"],
                    cwd=wt,
                    text=True,
                    timeout=10,
                ).strip()
                py_ok = (
                    subprocess.run(
                        [sys.executable, "-m", "py_compile", "omega_core/cli.py"],
                        cwd=wt,
                        capture_output=True,
                        timeout=30,
                    ).returncode
                    == 0
                )
                results[ref] = {"ok": py_ok, "sha": sha, "py_compile_cli_ok": py_ok}
            finally:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", wt],
                    cwd=str(REPO),
                    capture_output=True,
                    timeout=30,
                )
    return {"ok": all(v.get("ok") for v in results.values()) and len(results) == 2, "rehearsed_refs": results}


def run_suites(
    selected: list[str],
    *,
    include_rollback: bool = False,
    include_missions: bool = False,
) -> dict[str, Any]:
    runners = {
        "core": _run_suite_core,
        "gates": _run_suite_gates,
        "intelligence": _run_suite_intelligence,
        "research": _run_suite_research,
        "workforce": _run_suite_workforce,
        "recovery": _run_suite_recovery,
        "android": _run_suite_android,
        "evolution": _run_suite_evolution,
        "anti_template": _run_suite_anti_template,
        "endurance": _run_suite_endurance,
    }
    out_suites: dict[str, Any] = {}
    for name in selected:
        out_suites[name] = runners[name]() if name in runners else {"suite": name, "ok": False, "status": "UNKNOWN_SUITE"}

    extra: dict[str, Any] = {}
    if include_missions:
        extra["acceptance_missions"] = run_18_acceptance_missions()
    if include_rollback:
        extra["rollback_rehearsal"] = rehearse_complete_rollback()

    all_ok = all(v.get("ok") for v in out_suites.values()) and all(v.get("ok") for v in extra.values())
    runnable_ok = all(v.get("ok") for k, v in out_suites.items() if k != "endurance") and all(v.get("ok") for v in extra.values())
    return {
        "ok": all_ok,
        "runnable_linux_suites_ok": runnable_ok,
        "blocked_suites": [k for k, v in out_suites.items() if not v.get("ok")],
        "suites": out_suites,
        **extra,
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="OMEGA APEX unified multi-suite E2E runner")
    ap.add_argument("--suite", choices=list(SUITES), action="append", default=[])
    ap.add_argument("--missions", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ns = ap.parse_args()
    sel = list(SUITES) if ns.all else (ns.suite or ([] if ns.missions else ["core"]))
    report = run_suites(
        sel,
        include_rollback=bool(ns.all or ns.rollback),
        include_missions=bool(ns.all or ns.missions),
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    sys.exit(0 if report["ok"] else 1)
