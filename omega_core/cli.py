"""OMEGA APEX Sovereign CLI — lean daily command router."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import sys
from typing import Any

_REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import VERSION, get_paths


def _jprint(obj: Any) -> None:
    from omega_core import fast_json
    print(fast_json.dumps(obj, indent=2, default=str))


def cmd_status(args) -> None:
    from omega_core.daemon import daemon_status
    from omega_core.fabric import IntelligenceFabric

    paths = get_paths()
    fab = IntelligenceFabric(paths)
    core_dir = pathlib.Path(__file__).resolve().parent
    py_files = list(core_dir.glob("*.py"))
    active_loc = sum(len(p.read_text(encoding="utf-8", errors="ignore").splitlines()) for p in py_files)
    rules_p = core_dir.parent / "OMEGA_CORE_RULES.md"
    d_stat = daemon_status()
    _jprint(
        {
            "version": VERSION,
            "daemon": "omegactld_warm" if d_stat.get("running") else "stopped",
            "daemon_pid": d_stat.get("pid"),
            "omega_home": paths.omega_home,
            "active_modules": len(py_files),
            "active_loc": active_loc,
            "backends": {
                "agy_installed": bool(shutil.which("agy")),
                "opencode_installed": bool(shutil.which("opencode")),
                "opencode_failover_model": "kilo/kilo-auto/free",
            },
            "rules": {
                "path": str(rules_p),
                "chars": len(rules_p.read_text(encoding="utf-8")) if rules_p.exists() else 0,
            },
            "host_resources": fab.host_resources(),
        }
    )


def cmd_preflight(args) -> None:
    from omega_core.power_tools import preflight_check
    _jprint(preflight_check(args.target))


def cmd_doctor(args) -> None:
    from omega_core.power_tools import omega_doctor
    _jprint(omega_doctor(auto_heal=not args.no_heal))


def cmd_research(args) -> None:
    if getattr(args, "edge", False):
        from omega_core.edge_engine import run_edge_engine

        _jprint(run_edge_engine(" ".join(args.query), discovery_budget_s=8.0))
        return
    from omega_core.research import ResearchEngine
    eng = ResearchEngine(get_paths())
    res = eng.run(" ".join(args.query), mode=args.mode)
    if args.json:
        _jprint(res)
    else:
        print(res.get("brief") or json.dumps(res, indent=2, ensure_ascii=False, default=str))


def cmd_edge(args) -> None:
    if args.scoreboard:
        from omega_core.intelligence_scoreboard import run_intelligence_scoreboard

        _jprint(run_intelligence_scoreboard())
        return
    from omega_core.edge_engine import run_edge_engine

    if not args.query:
        raise ValueError(" Provide a query or use --scoreboard")
    constraints = json.loads(args.constraints) if args.constraints else {}
    if not isinstance(constraints, dict):
        raise ValueError("--constraints must be a JSON object")
    if args.closed_loop:
        from omega_core.organism import closed_loop_run

        _jprint(closed_loop_run(
            " ".join(args.query),
            constraints=constraints,
            discovery_budget_s=args.budget,
            fetch_timeout=args.fetch_timeout,
        ))
        return
    _jprint(run_edge_engine(
        " ".join(args.query),
        constraints=constraints,
        max_sources=args.max_sources,
        discovery_budget_s=args.budget,
        fetch_timeout=args.fetch_timeout,
    ))


def cmd_crawl(args) -> None:
    from omega_core.omni import bulk_crawl
    _jprint(bulk_crawl(args.url, max_pages=args.max_pages, max_depth=args.depth))


def cmd_fetch(args) -> None:
    from omega_core.omni_fetch import stealth_fetch
    _jprint(stealth_fetch(args.url, timeout=args.timeout, paths=get_paths()).to_dict())


def cmd_jury(args) -> None:
    from omega_core.jury import AsymmetricJury
    jury = AsymmetricJury(get_paths())
    res = jury.deliberate(
        " ".join(args.question),
        positive_evidence=args.evidence or "",
        hostile_evidence=args.hostile or "",
        timeout_s=args.timeout,
    )
    _jprint(res)


def cmd_mem(args) -> None:
    """Memory vault CLI — wired to the live KnowledgeFabric API (v10 rebuild).

    The Dec-2026 rewrite removed the legacy add/search/revoke/grep/render_context
    surface; this maps 1:1 to add_memory/search_memory/revoke_memory/grep_history/
    compile_context so `omega mem` works again (was 5/5 AttributeError before).
    """
    from omega_core.memory import KnowledgeFabric
    kf = KnowledgeFabric(get_paths())
    act = args.mem_cmd
    if act == "add":
        _jprint(kf.add_memory(args.key, " ".join(args.text), task_family=args.category, authority=args.authority))
    elif act == "search":
        _jprint({"ok": True, "hits": kf.search_memory(" ".join(args.query), limit=args.limit)})
    elif act == "revoke":
        r = kf.revoke_memory(args.id, superseded_by=args.reason)
        _jprint({"ok": r.get("rows", 0) > 0, "status": r.get("status"), "key": r.get("key")})
    elif act == "grep":
        # Literal substring scan over memory text (the live grep_history only audits the
        # grepmem log, not stored memory text — a `grep` subcommand must grep the vault).
        from omega_core.memory import connect_vault
        pat = " ".join(args.query)
        like = "%" + pat.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        conn = connect_vault(get_paths())
        try:
            rows = conn.execute(
                "SELECT key, task_family, authority, status, substr(text,1,240) AS snip "
                "FROM memories WHERE text LIKE ? ESCAPE '\\' ORDER BY updated_at DESC LIMIT ?",
                (like, max(1, min(200, args.limit))),
            ).fetchall()
        finally:
            conn.close()
        _jprint({"ok": True, "hits": [dict(r) for r in rows]})
    elif act == "context":
        tf = " ".join(args.query) or "general"
        _jprint({"task_family": tf, "context": kf.compile_context(task_family=tf).get("context", "")})


def cmd_obsidian(args) -> None:
    from omega_core.obsidian import ObsidianSync
    obs = ObsidianSync(paths=get_paths())
    if args.obs_cmd == "sync":
        _jprint(obs.sync_all())
    elif args.obs_cmd == "ingest":
        _jprint(obs.ingest_user_notes())


def cmd_code(args) -> None:
    from omega_core.codegraph import CodeGraph
    cg = CodeGraph(get_paths())
    act = args.code_cmd
    if act == "index":
        _jprint(cg.index_repo(args.target or os.getcwd()))
    elif act == "find":
        _jprint({"ok": True, "hits": cg.find_symbol(args.symbol)})
    elif act == "callers":
        _jprint({"ok": True, "callers": cg.find_callers(args.symbol)})
    elif act == "outline":
        _jprint({"ok": True, "outline": cg.file_outline(args.symbol)})


def cmd_daemon(args) -> None:
    from omega_core.daemon import daemon_status, stop_daemon
    act = args.daemon_cmd
    if act == "status":
        _jprint(daemon_status())
    elif act == "stop":
        _jprint(stop_daemon())


def cmd_cache_audit(args) -> None:
    from omega_core.cache_audit import audit_transcript, find_latest_transcript
    path = args.path or find_latest_transcript()
    _jprint(audit_transcript(path) if path else {"ok": False, "error": "no_transcript_found"})


def cmd_self_heal(args) -> None:
    if getattr(args, "bootstrap", False):
        from omega_core.self_heal import bootstrap_cold_start

        _jprint(bootstrap_cold_start())
        return
    from omega_core.self_heal import check_cold_start_parity

    _jprint(check_cold_start_parity())


def cmd_v21(args) -> None:
    act = args.action
    arg = args.arg or ""
    if act == "oneshot":
        from omega_core import v21_brain as v21b
        res = v21b.run_oneshot_max(arg or "maximize", skip_research=bool(args.dry_run))
    elif act == "auto-intent":
        from omega_core.auto_intent import run_auto_intent
        res = run_auto_intent(arg or "", live_network=not bool(args.dry_run))
    elif act == "bug-sweep":
        from omega_core.bug_sweep import run_bug_sweep
        res = run_bug_sweep()
    elif act == "vault-scan":
        from omega_core.bug_sweep import _find_omega_scan
        import subprocess as _sp
        _sb = _find_omega_scan(pathlib.Path(os.environ.get("OMEGA_REPO") or pathlib.Path(__file__).resolve().parent.parent))
        _vdir = arg or "/sdcard/Documents/OmegaVault"
        if _sb:
            _pr = _sp.run([_sb, "vault-scan", _vdir], capture_output=True, text=True, timeout=30)
            if _pr.returncode == 0 and _pr.stdout.strip():
                res = json.loads(_pr.stdout)
                res.setdefault("ok", True)
            else:
                res = {"ok": False, "error": _pr.stderr[:200]}
        else:
            res = {"ok": False, "error": "omega-scan binary not installed"}
    elif act == "html-batch":
        from omega_core.html_extract import extract_clean_text_batch
        _pages = json.loads(pathlib.Path(arg).read_text(encoding="utf-8")) if (arg and pathlib.Path(arg).is_file()) else []
        res = extract_clean_text_batch(_pages)
        res.setdefault("ok", True)
    elif act == "wiring-audit":
        from omega_core.wiring_audit import audit_wiring
        res = audit_wiring()
    elif act == "mutate":
        from omega_core.mutation_gate import run_mutation_gate
        try:
            payload = json.loads(arg) if arg.strip().startswith("{") else {}
            if not isinstance(payload, dict):
                raise TypeError("mutate payload must be a JSON object")
            target = str(payload.get("target_file") or payload.get("target") or ("" if payload else arg))
            test_cmd = str(
                payload.get("test_cmd") or payload.get("verify_cmd")
                or "python3 -m unittest discover -s tests -q"
            )
            if not target:
                res = {"ok": False, "action": act, "error": "mutate requires target_file (arg or JSON payload)"}
            else:
                _changed = payload.get("changed_lines")
                res = run_mutation_gate(
                    target,
                    test_cmd,
                    changed_lines=set(_changed) if isinstance(_changed, list) else None,
                    max_mutants=int(payload.get("max_mutants", 4)),
                    timeout_s=int(payload.get("timeout_s", 45)),
                    cwd=str(payload["cwd"]) if payload.get("cwd") else None,
                )
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            res = {"ok": False, "action": act, "error": f"{type(exc).__name__}: {exc}"}
    elif act == "ironclad":
        from omega_core import v21_brain as v21b
        res = v21b.run_ironclad_gate()
    elif act == "dsh-check":
        from omega_core.dsh_contracts import run_dsh_check
        res = run_dsh_check(action=(arg or None))
    elif act == "dsh-grep":
        from omega_core.dsh_engines import grep_history
        res = grep_history(arg or ".")
    elif act == "measure-record":
        from omega_core.verification_engines import run_witnessed_proof
        res = run_witnessed_proof(arg or "python3 -m unittest discover -s tests -p 'test_omega_v21_apex.py'")
    elif act == "measure-check":
        from omega_core.verification_engines import verify_measure_then_claim
        res = verify_measure_then_claim()
    elif act == "oracle-grade":
        from omega_core.verification_engines import audit_test_oracles
        res = audit_test_oracles()
    elif act == "pbt-self-check":
        from omega_core.verification_engines import run_builtin_pbt_self_check
        res = run_builtin_pbt_self_check()
    elif act == "live-smoke":
        from omega_core.verification_engines import run_live_consumer_smoke
        res = run_live_consumer_smoke(include_network=not bool(args.dry_run))
    elif act == "research-eval":
        from omega_core.research_eval import run_research_eval
        res = run_research_eval(mode="APEX")
    elif act == "xy-eval":
        from omega_core.xy_eval import run_xy_eval
        max_c = int(arg) if arg.isdigit() else 5
        res = run_xy_eval(max_cases=max_c)
    elif act == "gate-c-patches":
        from omega_core import v21_brain as v21b
        from omega_core.gate_c_premise_killer import propose_rubric_patches
        res = {"ok": True, "patches": propose_rubric_patches(v21b.STATE_DIR / "self_evolve.jsonl")}
    elif act in ("eig", "sprt", "extremize", "conformal", "causal-dag", "ergodic-check", "mechanical-score", "fermi"):
        from omega_core import decision_engines as de
        try:
            payload = json.loads(arg) if arg else {}
            if not isinstance(payload, dict):
                raise TypeError("JSON payload must be an object")
            if act == "eig":
                res = de.eig_select_next_test(payload.get("priors", {}), payload.get("tests", []))
            elif act == "sprt":
                res = de.sprt_evaluate(payload.get("llrs", []), alpha=payload.get("alpha", 0.05), beta=payload.get("beta", 0.10))
            elif act == "extremize":
                res = de.extremize_forecasts(payload.get("probs", []), alpha=payload.get("alpha", 1.73), overlap=payload.get("overlap", 0.0))
            elif act == "conformal":
                res = de.conformal_shortlist(payload.get("scores", {}), q_hat=payload.get("q_hat", 0.35))
            elif act == "causal-dag":
                res = de.causal_dag_check(payload.get("edges", []), payload.get("treatment", ""), payload.get("outcome", ""))
            elif act == "ergodic-check":
                res = de.ergodic_ruin_check(
                    payload.get("outcomes", []),
                    stake_fraction=payload.get("stake_fraction", 0.1),
                    current_capital=payload.get("current_capital", 2500.0),
                    ruin_floor=payload.get("ruin_floor", 2000.0),
                )
            elif act == "mechanical-score":
                res = de.mechanical_score(payload.get("options", {}), payload.get("weights", {}))
            else:
                res = de.fermi_decompose(payload.get("factors", []))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            res = {"ok": False, "action": act, "error": f"{type(exc).__name__}: {exc}"}
    else:
        res = {"ok": False, "error": f"unknown_v21_action:{act}"}
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)




def _load_arsenal():
    """Import exocortex/omega_arsenal.py (exocortex is a plain dir, not a package)."""
    exocortex_dir = os.path.join(_REPO, "exocortex")
    if exocortex_dir not in sys.path:
        sys.path.insert(0, exocortex_dir)
    import omega_arsenal

    return omega_arsenal


def cmd_causal(args) -> None:
    from omega_core.causal_rv import audit_causal_dag, robustness_value

    try:
        if getattr(args, "edges", None) and getattr(args, "treatment", None) and getattr(args, "outcome", None):
            edges = json.loads(args.edges)
            adj = [x.strip() for x in (args.adjust or "").split(",") if x.strip()]
            res = audit_causal_dag(edges, args.treatment, args.outcome, adj)
        elif getattr(args, "t_stat", None) is not None and getattr(args, "dof", None) is not None:
            res = robustness_value(args.t_stat, args.dof, q=float(args.q))
        else:
            res = {"ok": False, "error": "Provide (--t-stat and --dof) or (--edges, --treatment, --outcome)"}
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        res = {"ok": False, "error": f"invalid_input: {exc}"}
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_game(args) -> None:
    from omega_core.stackelberg_cfr import solve_cfr_plus, solve_stackelberg

    mode = (getattr(args, "mode", "stackelberg") or "stackelberg").lower()
    try:
        if mode == "cfr":
            payoffs = json.loads(args.p1_payoffs)
            res = solve_cfr_plus(payoffs, iterations=int(args.iters))
        else:
            res = solve_stackelberg(
                json.loads(args.leader),
                json.loads(args.follower),
                json.loads(args.p1_payoffs),
                json.loads(args.p2_payoffs),
            )
    except (json.JSONDecodeError, TypeError, ValueError, IndexError) as exc:
        res = {"ok": False, "error": f"invalid_input: {exc}"}
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_frontier2(args) -> None:
    try:
        payload = json.loads(args.payload) if getattr(args, "payload", None) else {}
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        op = args.op
        if op == "redna":
            from omega_core.redna_diverge import build_redna_prompt
            res = build_redna_prompt(
                str(payload.get("target") or ""),
                failed_attempts=payload.get("failed_attempts") or (),
                goal=str(payload.get("goal") or ""),
                threshold=int(payload.get("threshold", 2)),
            )
        elif op == "momentum":
            from omega_core.redna_diverge import divergence_momentum
            res = divergence_momentum(
                str(payload.get("candidate") or ""),
                consensus_pool=payload.get("consensus_pool") or (),
                evidence_terms=payload.get("evidence_terms") or (),
            )
        elif op == "minority":
            from omega_core.minority_sentinel import audit_debate_minority
            res = audit_debate_minority(payload.get("responses") or ())
        elif op == "dissent":
            from omega_core.minority_sentinel import should_stop_debate
            res = should_stop_debate(
                payload.get("prev") or (),
                payload.get("curr") or (),
                min_info_gain=float(payload.get("min_info_gain", 0.08)),
                round_num=int(payload.get("round_num", 1)),
                max_rounds=int(payload.get("max_rounds", 4)),
            )
        elif op == "split_control":
            from omega_core.minority_sentinel import split_control_action
            res = split_control_action(
                float(payload.get("agreement_rate", 0.5)),
                float(payload.get("error_prob", 0.3)),
                int(payload.get("evidence_count", 1)),
                reversible=bool(payload.get("reversible", True)),
            )
        elif op == "world_record":
            from omega_core.world_evolver import record_transition
            res = record_transition(
                str(payload.get("action") or ""),
                str(payload.get("predicted") or ""),
                str(payload.get("actual") or ""),
                counterfactual=str(payload.get("counterfactual") or ""),
            )
        elif op == "world_warn":
            from omega_core.world_evolver import predict_and_warn
            res = predict_and_warn(str(payload.get("action") or ""))
        elif op == "belief_cap":
            from omega_core.belief_calibrator import capped_belief_update
            res = capped_belief_update(
                float(payload.get("prior", 0.5)),
                float(payload.get("lr", 1.0)),
                source_reliability=float(payload.get("reliability", 0.6)),
                max_log_odds_shift=float(payload.get("max_shift", 1.5)),
            )
        elif op == "goodhart":
            from omega_core.belief_calibrator import goodhart_gap
            res = goodhart_gap(
                float(payload.get("observed", 0.0)),
                float(payload.get("hidden", 0.0)),
                max_gap=float(payload.get("max_gap", 0.15)),
            )
        elif op == "probe_hacks":
            from omega_core.belief_calibrator import probe_near_miss_hacks
            res = probe_near_miss_hacks(str(payload.get("text") or ""))
        elif op == "varentropy":
            from omega_core.tool_chain_router import varentropy_route
            res = varentropy_route(payload.get("probs") or ())
        elif op == "islands":
            from omega_core.tool_chain_router import islands_select
            res = islands_select(
                payload.get("population") or (),
                n_islands=int(payload.get("n_islands", 3)),
                per_island=int(payload.get("per_island", 2)),
            )
        else:
            res = {"ok": False, "error": f"unknown_op: {op}"}
    except (json.JSONDecodeError, TypeError, ValueError, KeyError) as exc:
        res = {"ok": False, "error": f"invalid_input: {exc}"}
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_ui(args) -> None:
    from omega_core.harness_ui import serve_ui

    serve_ui(host="127.0.0.1", port=int(args.port))


def cmd_run(args) -> None:
    from omega_core.harness import list_providers, run_harness

    if getattr(args, "providers", False):
        _jprint({"ok": True, "providers": list_providers()})
        return
    if not args.goal:
        _jprint({"ok": False, "error": "goal required unless --providers is set"})
        sys.exit(2)
    tools = json.loads(args.tools) if getattr(args, "tools", None) else None
    forbid = [f.strip() for f in (getattr(args, "forbid", "") or "").split(";") if f.strip()] or None
    res = run_harness(
        args.goal,
        model=args.model,
        thread_id=args.thread,
        tool_calls=tools,
        permission_mode=args.perm,
        interaction_mode=args.mode,
        forbidden_terms=forbid,
        enable_decision2_judge=not getattr(args, "no_judge", False),
        timeout_s=float(args.timeout),
    )
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_think(args) -> None:
    from omega_core.enforced_think import run_enforced_think

    models = [m.strip() for m in (args.models or "").split(",") if m.strip()] or None
    fails = [f.strip() for f in (args.failures or "").split(";") if f.strip()] or None
    res = run_enforced_think(
        args.target,
        args.goal,
        failed_attempts=fails,
        models=models,
        forbidden_terms=[f.strip() for f in (getattr(args, "forbid", "") or "").split(";") if f.strip()] or None,
        timeout_s=float(args.timeout),
    )
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_nc(args) -> None:
    arsenal = _load_arsenal()
    if getattr(args, "feral", False):
        res = arsenal.feral(" ".join(args.goal), offline=bool(args.offline))
    else:
        res = arsenal.alien(" ".join(args.goal), offline=bool(args.offline))
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_apex(args) -> None:
    arsenal = _load_arsenal()
    goal = (getattr(args, "goal_opt", "") or "").strip() or " ".join(getattr(args, "goal_pos", []) or [])
    res = arsenal.apex(goal, offline=bool(args.offline), feral_mode=bool(getattr(args, "feral", False)))
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_bayes(args) -> None:
    arsenal = _load_arsenal()
    res = arsenal.bayes(args.topic, priors=args.priors, evidence=args.evidence, options=args.options)
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)


def cmd_arsenal(args) -> None:
    arsenal = _load_arsenal()
    sys.exit(int(arsenal.main(list(args.rest or []))))


def _run_exocortex_script(script_name: str, argv: list[str], default_subcmd: str = "status") -> None:
    """Dispatch directly to exocortex/<script_name> with clean sys.argv forwarding."""
    import subprocess
    script_path = os.path.join(_REPO, "exocortex", script_name)
    cmd_args = list(argv or [])
    if cmd_args and cmd_args[0] == "--":
        cmd_args = cmd_args[1:]
    if not cmd_args and default_subcmd:
        cmd_args = [default_subcmd]
    proc = subprocess.run([sys.executable, script_path, *cmd_args], timeout=600)
    sys.exit(proc.returncode)


def cmd_hub(args) -> None:
    _run_exocortex_script("singularity_hub.py", args.rest, "status")


def cmd_mind(args) -> None:
    _run_exocortex_script("mind_mirror.py", args.rest, "status")


def cmd_sniper(args) -> None:
    _run_exocortex_script("deal_sniper.py", args.rest, "status")


def cmd_ripper(args) -> None:
    _run_exocortex_script("netcap_ripper.py", args.rest, "status")


def cmd_evolve(args) -> None:
    _run_exocortex_script("self_evolve.py", args.rest, "status")


def cmd_vscreen(args) -> None:
    _run_exocortex_script("vscreen_missions.py", args.rest, "status")


def cmd_persist(args) -> None:
    rest = [a for a in (args.rest or [])]
    if rest and rest[0] == "--":
        rest = rest[1:]
    # `omega persist oc-start|oc-status|oc-stop|oc-done` drives OpenCode Persistent Mode
    # (omega-persist.js idle hook); everything else is the Phase-1 runner.
    if rest and rest[0].startswith("oc-"):
        _run_exocortex_script("oc_persist.py", [rest[0][3:], *rest[1:]], "status")
        return
    _run_exocortex_script("persistent_runner.py", rest, "status")


def cmd_om(args) -> None:
    _run_exocortex_script("observational_memory.py", args.rest, "status")


def cmd_sandbox(args) -> None:
    _run_exocortex_script("artifact_sandbox.py", args.rest, "status")


def cmd_vibe(args) -> None:
    _run_exocortex_script("vibe_shield.py", args.rest, "status")


def cmd_build(args) -> None:
    from omega_core.plan_build_loop import main as build_main
    rest = list(getattr(args, "rest", None) or [])
    if rest and rest[0] == "--":
        rest = rest[1:]
    rc = int(build_main(rest))
    if rc != 0:
        sys.exit(rc)




def cmd_fp(args) -> None:
    import json

    from omega_core.first_principles import (
        audit_first_principles,
        check_candidate,
        compile_pinned_constraints,
    )

    action = args.fp_action
    if action == "sync":
        print(json.dumps(compile_pinned_constraints(), indent=2, ensure_ascii=False))
        return
    if action == "audit":
        goal = " ".join(args.text).strip()
        if not goal:
            raise SystemExit("omega fp audit requires a goal text")
        res = audit_first_principles(goal, assumptions=args.assume or [], proposed_solution=args.solution or "")
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res["ok"]:
            raise SystemExit(1)
        return
    if action == "check":
        raw = " ".join(args.text).strip()
        if not raw:
            raise SystemExit("omega fp check requires a JSON candidate object")
        cand = json.loads(raw)
        res = check_candidate(cand, max_hours_to_close=args.max_hours, max_stake=args.max_stake)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res["ok"]:
            raise SystemExit(1)




def cmd_risk(args) -> None:
    import json

    from omega_core.conformal_evalue import anytime_valid_eprocess, conformal_prediction_set
    from omega_core.dro_robas import evaluate_dro_robas

    raw = " ".join(args.payload).strip()
    data = json.loads(raw) if raw else {}
    if args.risk_action == "conformal":
        res = conformal_prediction_set(
            data["cal_scores"],
            data["candidates"],
            alpha=float(data.get("alpha", 0.10)),
        )
    elif args.risk_action == "eprocess":
        res = anytime_valid_eprocess(
            data["e_values"],
            alpha=float(data.get("alpha", 0.05)),
            max_risk_budget=data.get("max_risk_budget"),
        )
    else:
        res = evaluate_dro_robas(
            data["options"],
            data["states"],
            data["posterior_probs"],
            data["payoff_matrix"],
            radius_delta=float(data.get("radius_delta", 0.15)),
            bankroll=float(data.get("bankroll", 0.0)),
            ruin_floor=float(data.get("ruin_floor", 0.0)),
        )
    print(json.dumps(res, indent=2, ensure_ascii=False))




def cmd_sync(args) -> None:
    import json

    from omega_core.goal_state import sync_goal

    goal = " ".join(args.goal).strip()
    if not goal:
        raise SystemExit("omega sync requires a goal")
    res = sync_goal(
        goal,
        max_hours_to_close=args.max_hours,
        max_stake=args.max_stake,
        assumptions=args.assume or [],
        check_daemon=not args.no_daemon,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if not res["ok"]:
        raise SystemExit(1)


def cmd_e2e(args) -> None:
    import subprocess
    import sys
    from pathlib import Path

    if (
        getattr(args, "all", False)
        or getattr(args, "suite", None)
        or getattr(args, "missions", False)
        or getattr(args, "rollback", False)
    ):
        from omega_core.e2e_suites import SUITES, run_suites

        sel = (
            list(SUITES)
            if getattr(args, "all", False)
            else (list(args.suite or []) or ([] if getattr(args, "missions", False) else ["core"]))
        )
        rep = run_suites(
            sel,
            include_rollback=bool(getattr(args, "all", False) or getattr(args, "rollback", False)),
            include_missions=bool(getattr(args, "all", False) or getattr(args, "missions", False)),
        )
        _jprint(rep)
        sys.exit(0 if rep.get("ok") else 1)

    gate = Path(__file__).resolve().parent.parent / "tests" / "test_omega_e2e_gate.py"
    proc = subprocess.run([sys.executable, str(gate)], cwd=str(gate.parent.parent), timeout=180)
    sys.exit(proc.returncode)


def cmd_anti_template_gate(args) -> None:
    from omega_core.anti_template_gate import run_anti_template_gate

    rep = run_anti_template_gate()
    _jprint(rep)
    sys.exit(0 if rep.get("ok") else 1)


def cmd_audit_baseline(args) -> None:
    from omega_core.baseline_audit import audit_false_greens

    rep = audit_false_greens()
    _jprint(rep)
    sys.exit(0 if rep.get("summary", {}).get("false_green_count", 1) == 0 else 1)


def cmd_phase2_bench(args) -> None:
    from omega_core.phase2_benchmarks import run_phase2_benchmark_suite

    rep = run_phase2_benchmark_suite()
    _jprint(rep)
    sys.exit(0 if rep.get("ok") else 1)


def cmd_local_services(args) -> None:
    from omega_core import local_services

    local_services.main()


def cmd_deepseek(args) -> None:
    from omega_core.free_compute import DEEPSEEK_V41_1214, run_deepseek_1214
    prompt = " ".join(args.prompt or []).strip()
    if not prompt:
        _jprint({"ok": True, "model": DEEPSEEK_V41_1214, "version": "DeepSeek-V4.1-Flash-1214"})
        return
    res = run_deepseek_1214(prompt, timeout_s=int(args.timeout))
    _jprint(res)
    if not res.get("ok"):
        sys.exit(1)




def cmd_lang(args) -> None:
    from omega_core.power_kit import lang_studio
    res = lang_studio(args.text, to=args.to, source=args.source, speak_path=args.speak, voice=args.voice)
    _jprint(res)


def cmd_yt(args) -> None:
    from omega_core.power_kit import yt_transcript
    langs = tuple(x.strip() for x in args.langs.split(",") if x.strip())
    res = yt_transcript(args.url, langs=langs, translate_to=args.to)
    if args.json:
        _jprint(res)
    else:
        print(res.get("translated_text") or res.get("text") or json.dumps(res, indent=2, ensure_ascii=False))


def cmd_doc2md(args) -> None:
    from omega_core.power_kit import doc_to_markdown
    res = doc_to_markdown(args.target)
    if args.output and res.get("markdown"):
        pathlib.Path(os.path.expanduser(args.output)).write_text(res["markdown"], encoding="utf-8")
        res["saved_to"] = args.output
    if args.json or args.output:
        _jprint({k: v for k, v in res.items() if k != "markdown"} | {"preview": (res.get("markdown") or "")[:240]})
    else:
        print(res.get("markdown") or json.dumps(res, indent=2, ensure_ascii=False))


def cmd_translate(args) -> None:
    from omega_core.translate import translate_text

    langs = [x.strip() for x in (args.to or "zh-CN").split(",") if x.strip()]
    out = {}
    for lang in langs:
        out[lang] = translate_text(args.text, target_lang=lang, source_lang=args.source)
    print(json.dumps({"ok": any(v.get("ok") for v in out.values()), "query": args.text, "translations": out}, indent=2, ensure_ascii=False))

def cmd_vault_recall(args) -> None:
    """omega vault recall <query> — single-index FTS5 recall with provenance."""
    from omega_core.vault_upgrade import vault_recall
    res = vault_recall(
        get_paths().vault_db,
        " ".join(args.query),
        limit=args.limit,
        kind=args.kind,
    )
    _jprint(res)


def cmd_vault_stats(args) -> None:
    """omega vault stats — schema/index stats + integrity_check."""
    import sqlite3
    from omega_core.vault_upgrade import ensure_vault_schema, vault_stats
    paths = get_paths()
    conn = sqlite3.connect(paths.vault_db, timeout=5.0)
    try:
        ensure_vault_schema(conn, repo_root=paths.repo_root, index_docs=True)
        _jprint(vault_stats(conn))
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="omega", description="OMEGA APEX Sovereign Personal OS")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("status", help="Live phone OS health status")
    ps.set_defaults(func=cmd_status)

    pp = sub.add_parser("preflight", help="Syntax & import preflight check")
    pp.add_argument("target", nargs="?", default=None)
    pp.set_defaults(func=cmd_preflight)

    pd = sub.add_parser("doctor", help="System health & Obsidian/vault check")
    pd.add_argument("--no-heal", action="store_true")
    pd.set_defaults(func=cmd_doctor)

    pr = sub.add_parser("research", help="Deep primary-source web + academic research")
    pr.add_argument("query", nargs="+")
    pr.add_argument("--mode", default="APEX", choices=["APEX", "DEEP", "MASSIVE", "MAX", "STANDARD", "FAST", "QUICK"], help="Unified single max mode: APEX (500p/300s, all lanes + HyperResearch + 2-hop citations + jury; legacy flags auto-promote to APEX)")
    pr.add_argument("--json", action="store_true")
    pr.add_argument("--edge", action="store_true", help="Use the end-to-end Edge Engine instead of the legacy research summary")
    pr.set_defaults(func=cmd_research)

    pedge = sub.add_parser("edge", help="Discover, score, and gate executable non-consensus plays")
    pedge.add_argument("query", nargs="*")
    pedge.add_argument("--scoreboard", action="store_true", help="Run the unmocked before/after Intelligence Scoreboard")
    pedge.add_argument("--closed-loop", action="store_true", help="Run discovery through execution, memory, and the next routing prior")
    pedge.add_argument("--constraints", default="", help="JSON object for tx_gate deterministic constraints")
    pedge.add_argument("--max-sources", type=int, default=12)
    pedge.add_argument("--budget", type=float, default=8.0)
    pedge.add_argument("--fetch-timeout", type=int, default=6)
    pedge.set_defaults(func=cmd_edge)

    pf = sub.add_parser("fetch", help="Unified stealth web fetch")
    pf.add_argument("url")
    pf.add_argument("--timeout", type=int, default=12)
    pf.set_defaults(func=cmd_fetch)

    pm = sub.add_parser("mem", help="Local SQLite memory vault")
    msub = pm.add_subparsers(dest="mem_cmd", required=True)
    pma = msub.add_parser("add")
    pma.add_argument("key")
    pma.add_argument("text", nargs="+")
    pma.add_argument("--category", default="general")
    pma.add_argument("--authority", default="user_explicit")
    pma.set_defaults(func=cmd_mem)
    pms = msub.add_parser("search")
    pms.add_argument("query", nargs="+")
    pms.add_argument("--limit", type=int, default=8)
    pms.set_defaults(func=cmd_mem)
    pmr = msub.add_parser("revoke")
    pmr.add_argument("id")
    pmr.add_argument("--reason", default="user_revoked")
    pmr.set_defaults(func=cmd_mem)
    pmg = msub.add_parser("grep")
    pmg.add_argument("query", nargs="+")
    pmg.add_argument("--limit", type=int, default=8)
    pmg.set_defaults(func=cmd_mem)
    pmc = msub.add_parser("context")
    pmc.add_argument("query", nargs="+")
    pmc.add_argument("--limit", type=int, default=6)
    pmc.set_defaults(func=cmd_mem)
    pmvr = msub.add_parser("vault-recall", help="Recall from the single vault_docs FTS5 index (provenance + sha256)")
    pmvr.add_argument("query", nargs="+")
    pmvr.add_argument("--limit", "-n", type=int, default=5)
    pmvr.add_argument("--kind", default=None)
    pmvr.set_defaults(func=cmd_vault_recall)
    pmvs = msub.add_parser("vault-stats", help="Print vault schema/index stats and integrity")
    pmvs.set_defaults(func=cmd_vault_stats)

    pda = sub.add_parser("daemon", help="Warm background daemon control")
    dsub = pda.add_subparsers(dest="daemon_cmd", required=True)
    dsub.add_parser("status").set_defaults(func=cmd_daemon)
    dsub.add_parser("stop").set_defaults(func=cmd_daemon)

    pca = sub.add_parser("cache-audit", help="Audit transcript cache efficiency")
    pca.add_argument("path", nargs="?", default=None)
    pca.set_defaults(func=cmd_cache_audit)

    psh = sub.add_parser("self-heal", help="Verify cold-start parity or bootstrap cold host")
    psh.add_argument("--bootstrap", action="store_true", help="Idempotently hydrate memory/hooks/MOSS baseline on cold host")
    psh.set_defaults(func=cmd_self_heal)

    pv = sub.add_parser("v21", help="Verification, research-eval, xy-eval & decision engines")
    pv.add_argument("action")
    pv.add_argument("arg", nargs="?", default="")
    pv.add_argument("--dry-run", action="store_true")
    pv.set_defaults(func=cmd_v21)

    pnc = sub.add_parser("nc", help="Alien Space / Move-37 non-consensus discovery (omega_arsenal alien)")
    pnc.add_argument("goal", nargs="+")
    pnc.add_argument("--offline", action="store_true")
    pnc.add_argument("--feral", action="store_true", help="Alien Space v3 feral swarm + Cold Guillotine (omega_arsenal feral)")
    pnc.set_defaults(func=cmd_nc)

    pb = sub.add_parser("bayes", help="Bayesian belief update (+ minimax/Kelly) via omega_arsenal")
    pb.add_argument("--topic", required=True)
    pb.add_argument("--priors", default=None)
    pb.add_argument("--evidence", default=None)
    pb.add_argument("--options", default=None)
    pb.set_defaults(func=cmd_bayes)

    papx = sub.add_parser("apex", help="Chained Apex Oracle: Alien Space -> Bayesian/EIG/ruin-floor -> VeriHarness")
    papx.add_argument("goal_pos", nargs="*")
    papx.add_argument("--goal", dest="goal_opt", default="")
    papx.add_argument("--offline", action="store_true")
    papx.add_argument("--feral", action="store_true", help="Merge Alien Space v3 feral swarm + Cold Guillotine into apex")
    papx.set_defaults(func=cmd_apex)

    pa = sub.add_parser("arsenal", help="Unified arsenal door: health/apex/alien/bayes/decide/verify/status")
    pa.add_argument("rest", nargs=argparse.REMAINDER)
    pa.set_defaults(func=cmd_arsenal)

    phub = sub.add_parser("hub", help="Singularity OS Hub: connect/status/morning-brief")
    phub.add_argument("rest", nargs=argparse.REMAINDER)
    phub.set_defaults(func=cmd_hub)

    pmind = sub.add_parser("mind", help="Scroll-Vision & Clipboard Mind Mirror: status/context/distill/scout/xray")
    pmind.add_argument("rest", nargs=argparse.REMAINDER)
    pmind.set_defaults(func=cmd_mind)

    psnip = sub.add_parser("sniper", help="7-Lane Bayesian Deal-Sniper & Live Proof Factory: scan/list/build-proof")
    psnip.add_argument("rest", nargs=argparse.REMAINDER)
    psnip.set_defaults(func=cmd_sniper)

    prip = sub.add_parser("ripper", help="Netcap POST/GraphQL -> Chrome-131 Scraper & Apify Actor Ripper")
    prip.add_argument("rest", nargs=argparse.REMAINDER)
    prip.set_defaults(func=cmd_ripper)

    pevo = sub.add_parser("evolve", help="Multi-runtime Arm64 Sleep R&D Sandbox & Hostile Prosecutor")
    pevo.add_argument("rest", nargs=argparse.REMAINDER)
    pevo.set_defaults(func=cmd_evolve)

    pvsc = sub.add_parser("vscreen", help="Ghost Second-Phone VScreen Scout queue & receipts")
    pvsc.add_argument("rest", nargs=argparse.REMAINDER)
    pvsc.set_defaults(func=cmd_vscreen)

    pper = sub.add_parser("persist", help="Astra + Pi Harness Persistent Mode v2 runner")
    pper.add_argument("rest", nargs=argparse.REMAINDER)
    pper.set_defaults(func=cmd_persist)

    pom = sub.add_parser("om", help="Observational Memory: observe/reflect/sync/query/block/status/selftest")
    pom.add_argument("rest", nargs=argparse.REMAINDER)
    pom.set_defaults(func=cmd_om)

    psbx = sub.add_parser("sandbox", help="Isolated artifact sandbox: run/diff/replay/list/status/selftest")
    psbx.add_argument("rest", nargs=argparse.REMAINDER)
    psbx.set_defaults(func=cmd_sandbox)

    # Quota floor is folded into `omega vibe quota [--floor 5.0]` (no top-level quota).
    pvibe = sub.add_parser("vibe", help="Frustration detector + vibe-to-spec translator + quota floor")
    pvibe.add_argument("rest", nargs=argparse.REMAINDER)
    pvibe.set_defaults(func=cmd_vibe)

    pbuild = sub.add_parser("build", help="Mechanical plan -> coder pool -> verify -> rebuild loop (selftest/--goal/--plan-json)")
    pbuild.add_argument("rest", nargs=argparse.REMAINDER)
    pbuild.set_defaults(func=cmd_build)

    pfp = sub.add_parser("fp", help="First-principles audit, pinned-constraint compiler, and fail-closed candidate gate")
    pfp.add_argument("fp_action", choices=["sync", "audit", "check"])
    pfp.add_argument("text", nargs="*")
    pfp.add_argument("--assume", action="append", default=[])
    pfp.add_argument("--solution", default="")
    pfp.add_argument("--max-hours", type=float, default=None)
    pfp.add_argument("--max-stake", type=float, default=None)
    pfp.set_defaults(func=cmd_fp)


    prisk = sub.add_parser("risk", help="Conformal prediction sets, anytime-valid e-process stopping, and DRO worst-case EV")
    prisk.add_argument("risk_action", choices=["conformal", "eprocess", "dro"])
    prisk.add_argument("payload", nargs="*")
    prisk.set_defaults(func=cmd_risk)


    psync = sub.add_parser("sync", help="Synchronize all OMEGA modules (rules, first-principles, daemon, goal_state) around one goal")
    psync.add_argument("goal", nargs="+")
    psync.add_argument("--max-hours", type=float, default=None)
    psync.add_argument("--max-stake", type=float, default=None)
    psync.add_argument("--assume", action="append", default=[])
    psync.add_argument("--no-daemon", action="store_true")
    psync.set_defaults(func=cmd_sync)

    from omega_core.e2e_suites import SUITES

    pe2e = sub.add_parser(
        "e2e",
        help=f"Run ruthless live E2E functional gate and multi-suite verification (--suite {'|'.join(SUITES)} | --missions | --all)",
    )
    pe2e.add_argument(
        "--suite",
        action="append",
        choices=list(SUITES),
        default=[],
        help="Run specific verification suite(s)",
    )
    pe2e.add_argument("--missions", action="store_true", help="Run all 18 integrated acceptance missions")
    pe2e.add_argument(
        "--all",
        action="store_true",
        help="Run all 10 suites + 18 acceptance missions + rollback rehearsal (unavailable mandatory suites block release pass)",
    )
    pe2e.add_argument("--rollback", action="store_true", help="Include throwaway-worktree complete rollback rehearsal")
    pe2e.set_defaults(func=cmd_e2e)

    return p


def _build_power_kit_parser() -> argparse.ArgumentParser:
    pk = argparse.ArgumentParser(prog="omega", description="OMEGA Power Kit commands")
    sub = pk.add_subparsers(dest="cmd", required=True)

    patg = sub.add_parser("anti-template-gate", help="Run permanent anti-template-gaming & anti-bloat gate")
    patg.set_defaults(func=cmd_anti_template_gate)

    pab = sub.add_parser("audit-baseline", help="Run false-green & external-binary baseline audit")
    pab.set_defaults(func=cmd_audit_baseline)

    pp2b = sub.add_parser("phase2-bench", help="Run strictly split deterministic gates vs live LLM intelligence benchmark")
    pp2b.set_defaults(func=cmd_phase2_bench)

    pls = sub.add_parser("local-services", help="Serve honest pure-stdlib local fallback endpoints (:8888, :3050, :8080)")
    pls.set_defaults(func=cmd_local_services)

    ptr = sub.add_parser("translate", help="$0 cached real-time multilingual translator")
    ptr.add_argument("text")
    ptr.add_argument("--to", default="zh-CN", help="Comma-separated target languages (e.g. zh-CN,ru,fr,ja)")
    ptr.add_argument("--source", default="auto")
    ptr.set_defaults(func=cmd_translate)

    plang = sub.add_parser("lang", help="$0 multilingual studio: translate + jieba + pypinyin + zhconv + edge-tts MP3")
    plang.add_argument("text")
    plang.add_argument("--to", default="", help="Target language (e.g. zh-CN, fr, ru, ka, en)")
    plang.add_argument("--source", default="auto")
    plang.add_argument("--speak", default="", help="Optional output MP3 path for neural TTS pronunciation")
    plang.add_argument("--voice", default="", help="Optional Edge TTS voice override")
    plang.set_defaults(func=cmd_lang)

    pyt = sub.add_parser("yt", help="$0 instant YouTube transcript + metadata extractor")
    pyt.add_argument("url")
    pyt.add_argument("--langs", default="en,zh-Hans,zh-CN,zh,ru,fr,ka")
    pyt.add_argument("--to", default="", help="Optional translate transcript to language")
    pyt.add_argument("--json", action="store_true")
    pyt.set_defaults(func=cmd_yt)

    pd2m = sub.add_parser("doc2md", help="$0 universal PDF/DOCX/XLSX/HTML/EPUB/RSS/URL -> Markdown converter")
    pd2m.add_argument("target")
    pd2m.add_argument("-o", "--output", default="")
    pd2m.add_argument("--json", action="store_true")
    pd2m.set_defaults(func=cmd_doc2md)

    pcam = sub.add_parser("camoufox", help="Native ARM64 Camoufox Tier-2 headless browser (setup/status/version/fetch/stop)")
    pcam.add_argument("action", choices=["setup", "status", "version", "fetch", "stop"])
    pcam.add_argument("url", nargs="?", default="")
    pcam.add_argument("--force", action="store_true")
    pcam.add_argument("--timeout", type=int, default=25)
    pcam.add_argument("--wait-js", type=float, default=1.5)
    pcam.add_argument("--max-chars", type=int, default=1200)
    pcam.set_defaults(func=cmd_camoufox)

    pastra = sub.add_parser("astra", help="Astra 100x engines (status/aoci/evolve/egca/rehydrate/slow-sleep/scan-edge/edge-sync/edge-query/pdp-status/jj-status/qjs-eval/fx-status/fx-thread/fx-profile/fx-user/bpip/vein-fetch/code-mode/code-mode-api)")
    pastra.add_argument("action", choices=["status", "aoci", "evolve", "egca", "rehydrate", "slow-sleep", "scan-edge", "edge-sync", "edge-query", "pdp-status", "jj-status", "qjs-eval", "fx-status", "fx-thread", "fx-profile", "fx-user", "bpip", "vein-fetch", "code-mode", "code-mode-api"])
    pastra.add_argument("arg1", nargs="?", default="")
    pastra.add_argument("arg2", nargs="?", default="")
    pastra.set_defaults(func=cmd_astra)

    pcrit = sub.add_parser("critic", help="$0 fresh-context skeptical critic (Tier-0 + Gemini REST)")
    pcrit.add_argument("--request", default="")
    pcrit.add_argument("--draft", default="")
    pcrit.add_argument("--transcript", default="")
    pcrit.add_argument("--llm", action="store_true")
    pcrit.set_defaults(func=cmd_critic)

    pc = sub.add_parser("crawl", help="Local FTS5 site crawl via unified deep harvest")
    pc.add_argument("url")
    pc.add_argument("--max-pages", type=int, default=30)
    pc.add_argument("--depth", type=int, default=2)
    pc.set_defaults(func=cmd_crawl)


    pj = sub.add_parser("jury", help="Asymmetric jury with automatic OpenCode free failover")
    pj.add_argument("question", nargs="+")
    pj.add_argument("--evidence", default="")
    pj.add_argument("--hostile", default="")
    pj.add_argument("--timeout", type=int, default=45)
    pj.set_defaults(func=cmd_jury)


    po = sub.add_parser("obsidian", help="Obsidian vault sync & inbox ingest")
    osub = po.add_subparsers(dest="obs_cmd", required=True)
    osub.add_parser("sync").set_defaults(func=cmd_obsidian)
    osub.add_parser("ingest").set_defaults(func=cmd_obsidian)


    pcode = sub.add_parser("code", help="Local CodeGraph AST index & lookup")
    csub = pcode.add_subparsers(dest="code_cmd", required=True)
    pci = csub.add_parser("index")
    pci.add_argument("target", nargs="?", default=None)
    pci.set_defaults(func=cmd_code)
    for cname in ("find", "callers", "outline"):
        px = csub.add_parser(cname)
        px.add_argument("symbol")
        px.set_defaults(func=cmd_code)


    pui = sub.add_parser("ui", help="Start mobile-first OMEGA Harness Web UI on http://127.0.0.1:4444")
    pui.add_argument("--port", type=int, default=4444)
    pui.set_defaults(func=cmd_ui)


    prun = sub.add_parser("run", help="Unified OMEGA Harness (SQLite threads, mid-thread model switch, direct HTTP, PTC tools, 4-gate Auditor + Decision-2)")
    prun.add_argument("goal", nargs="?", default="", help="Goal to execute")
    prun.add_argument("--model", default="gemini-3.5-flash-lite", help="Model spec (gemini-3.5-flash-lite, gemini-helium, local_omega_llm, openrouter/*, kilo/*, nvidia/*)")
    prun.add_argument("--thread", default=None, help="Existing thread_id to resume or switch models mid-thread")
    prun.add_argument("--tools", default=None, help='JSON list of PTC tool calls, e.g. [{"tool":"read","args":{"path":"omega_core/harness.py"}}]')
    prun.add_argument("--perm", choices=["read", "plan", "full"], default="read")
    prun.add_argument("--mode", choices=["normal", "plan"], default="normal")
    prun.add_argument("--forbid", default="", help="Semicolon-separated hard-veto forbidden terms")
    prun.add_argument("--no-judge", action="store_true", help="Skip Gemini Decision 2 12-axis judge")
    prun.add_argument("--providers", action="store_true", help="List direct-HTTP providers and live readiness")
    prun.add_argument("--timeout", type=float, default=22.0)
    prun.set_defaults(func=cmd_run)


    pth = sub.add_parser("think", help="Enforced 4-stage ReDNA -> WorldEvolver -> Minority Sentinel -> Goodhart loop on real models")
    pth.add_argument("target", help="Object / substrate (goal is physically withheld in Stage 1)")
    pth.add_argument("--goal", required=True, help="Actual goal (only revealed in Stage 2 narrowing)")
    pth.add_argument("--models", default="gemini-3.5-flash-lite,gemini-helium,opencode/deepseek-v4.1-flash-free,kilo/openrouter/free", help="Comma-separated model specs")
    pth.add_argument("--failures", default="retry 1 failed;retry 2 failed", help="Semicolon-separated prior failed attempts")
    pth.add_argument("--forbid", default="", help="Semicolon-separated hard-veto forbidden terms")
    pth.add_argument("--timeout", type=float, default=22.0)
    pth.set_defaults(func=cmd_think)


    pf2 = sub.add_parser("frontier2", help="Wave-2 frontier engines: ReDNA, Minority Sentinel, WorldEvolver, Belief/Goodhart, ODAR/CodeEvolve")
    pf2.add_argument("op", choices=["redna", "momentum", "minority", "dissent", "split_control", "world_record", "world_warn", "belief_cap", "goodhart", "probe_hacks", "varentropy", "islands"])
    pf2.add_argument("--payload", default="{}", help="JSON object payload")
    pf2.set_defaults(func=cmd_frontier2)


    pcaus = sub.add_parser("causal", help="Cinelli-Hazlett RV_q & Pearl DAG collider audit (causal_rv)")
    pcaus.add_argument("--t-stat", type=float, default=None)
    pcaus.add_argument("--dof", type=int, default=None)
    pcaus.add_argument("--q", type=float, default=1.0)
    pcaus.add_argument("--edges", default=None, help="JSON list of [src, dst] DAG edges")
    pcaus.add_argument("--treatment", default=None)
    pcaus.add_argument("--outcome", default=None)
    pcaus.add_argument("--adjust", default="", help="Comma-separated adjustment set")
    pcaus.set_defaults(func=cmd_causal)


    pgame = sub.add_parser("game", help="Stackelberg commitment or CFR+ minimax solver (stackelberg_cfr)")
    pgame.add_argument("--mode", choices=["stackelberg", "cfr"], default="stackelberg")
    pgame.add_argument("--leader", default='["L1","L2"]')
    pgame.add_argument("--follower", default='["F1","F2"]')
    pgame.add_argument("--p1-payoffs", required=True, help="JSON 2D payoff matrix for leader / player 1")
    pgame.add_argument("--p2-payoffs", default="[[0,0],[0,0]]", help="JSON 2D payoff matrix for follower")
    pgame.add_argument("--iters", type=int, default=200)
    pgame.set_defaults(func=cmd_game)


    phe = sub.add_parser("harness-eval", help="Locked-judge harness eval: manifest SHA-256 + replay (+ --ablate/--mutate/--cold-audit)")
    phe.add_argument("--ablate", action="store_true", help="Compare Bare vs OMEGA-active token injection")
    phe.add_argument("--mutate", action="store_true", help="Run real sandbox mutation flip-tests")
    phe.add_argument("--cold-audit", action="store_true", help="Run cold external $0 judge audit")
    phe.set_defaults(func=cmd_harness_eval)

    pds = sub.add_parser("deepseek", help="Zero-cost DeepSeek-V4.1-Flash-1214 (opencode/deepseek-v4.1-flash-free)")
    pds.add_argument("prompt", nargs="*")
    pds.add_argument("--timeout", type=int, default=120)
    pds.set_defaults(func=cmd_deepseek)

    pcm = sub.add_parser("codegraph-mcp", help="Local SQLite CodeGraph MCP server over stdio (JSON-RPC)")
    pcm.add_argument("--db-home", default=None, dest="db_home", help="Omega home directory for codegraph.db")
    pcm.set_defaults(func=cmd_codegraph_mcp)

    praw = sub.add_parser("raw", help="Lossless raw event vault: sessions/search/sql/read/dojo")
    praw.add_argument("action", nargs="?", default="sessions", choices=["sessions", "search", "sql", "read", "dojo"])
    praw.add_argument("--query", default="")
    praw.add_argument("--sql", default="")
    praw.add_argument("--id", type=int, default=0)
    praw.add_argument("--conv", default="")
    praw.add_argument("--limit", type=int, default=15)
    praw.set_defaults(func=cmd_raw)

    pcap = sub.add_parser("capabilities", help="Live OMEGA capability registry (CLI/MCP/daemons/hooks/DBs/packages)")
    pcap.add_argument("--json", action="store_true", help="Emit the registry as JSON (default output)")
    pcap.add_argument("--no-probe", action="store_true", help="Skip live daemon probes (fast, offline-safe)")
    pcap.add_argument("--ledger", action="store_true", help="Include 4-level causal capability ledger (Existence/Integration/Causality/Excellence)")
    pcap.set_defaults(func=cmd_capabilities)

    pmax = sub.add_parser("maximize", help="Universal 7-Level Recursive Maximization Engine & locked Benchmarks A-E")
    pmax.add_argument("request", nargs="*", help="Raw 1-sentence request to maximize")
    pmax.add_argument("--persist", action="store_true", help="Persist upgraded mission contract in MissionKernel SQLite")
    pmax.add_argument("--handoff", default="", help="Optional path to write hash-verified v2 phase handoff JSON")
    pmax.add_argument("--bench", action="store_true", help="Run locked Benchmarks A-E with causal ablation")
    pmax.set_defaults(func=cmd_maximize)

    pdr = sub.add_parser("doc-retrieve", help="Structure-aware hierarchical TOC/TitleTrie document section retriever")
    pdr.add_argument("source", help="Path to structured Markdown/Python/spec file")
    pdr.add_argument("query", nargs="+", help="Question or target section query")
    pdr.add_argument("--top-k", type=int, default=3)
    pdr.set_defaults(func=cmd_doc_retrieve)

    pmis = sub.add_parser("mission", help="Authoritative MissionKernel SQLite mission controller")
    pmis.add_argument("action", nargs="?", default="list", choices=["list", "create", "show"])
    pmis.add_argument("text", nargs="*", help="Request text (for create) or mission_id (for show)")
    pmis.add_argument("--family", default="general")
    pmis.set_defaults(func=cmd_mission)

    pho = sub.add_parser("handoff", help="Hash-verified v2 phase handoff manifest controller")
    pho.add_argument("action", choices=["read", "write", "pivot"])
    pho.add_argument("path", help="Path to handoff JSON file")
    pho.add_argument("--goal", default="")
    pho.add_argument("--phase", default="p1")
    pho.add_argument("--next-check", default="omega e2e")
    pho.add_argument("--pending-json", default="[]")
    pho.set_defaults(func=cmd_handoff)

    return pk


def cmd_critic(args) -> None:
    from omega_core.critic import critique_response
    draft = args.draft
    req = args.request
    if args.transcript and os.path.isfile(os.path.expanduser(args.transcript)):
        lines = pathlib.Path(os.path.expanduser(args.transcript)).read_text(errors="replace").splitlines()[-30:]
        if not draft:
            draft = "\n".join(lines[-5:])[:4000]
        if not req:
            req = "\n".join(lines[:5])[:1200]
    res = critique_response(req or "audit", draft or "(empty)", use_llm=bool(args.llm))
    _jprint(res)





def cmd_code_run(args) -> None:
    """Fast warm-daemon Code Mode one-shot runner (`omega code-run -c <code>`)."""
    import traceback as _tb
    from omega_core.bg_supervisor import new_scratch

    rest = list(getattr(args, "rest", []) or [])
    os.environ.setdefault("OMEGA_SCRATCH", str(new_scratch("code")))
    if len(rest) >= 2 and rest[0] == "-c":
        code = rest[1]
        old_argv = sys.argv
        sys.argv = ["omega-code", *rest[2:]]
        try:
            exec(compile(code, "<omega-code>", "exec"), {"__name__": "__main__"})
        except SystemExit as _se:
            _ec = _se.code if isinstance(_se.code, int) else (0 if _se.code is None else 1)
            if _ec != 0:
                try:
                    from omega_core.error_ledger import record_error_event

                    record_error_event(
                        source="omega-code",
                        tool="omega-code",
                        decision="error",
                        exit_code=_ec,
                        error_class="SystemExit",
                        reason=f"omega-code exited with code {_ec}" + (f": {_se.code}" if not isinstance(_se.code, int) else ""),
                        cmd_preview=code[:500],
                        conv_id=os.environ.get("OMEGA_CONV_ID", "default"),
                    )
                except Exception as _lexc:
                    sys.stderr.write(f"[omega-code] ledger write skipped: {_lexc}\n")
            raise
        except Exception as _exc:
            try:
                from omega_core.error_ledger import record_error_event

                record_error_event(
                    source="omega-code",
                    tool="omega-code",
                    decision="error",
                    exit_code=1,
                    error_class=type(_exc).__name__,
                    reason=_tb.format_exc()[-2500:] or f"{type(_exc).__name__}: {_exc}",
                    cmd_preview=code[:500],
                    conv_id=os.environ.get("OMEGA_CONV_ID", "default"),
                )
            except Exception as _lexc:
                sys.stderr.write(f"[omega-code] ledger write skipped: {_lexc}\n")
            raise
        finally:
            sys.argv = old_argv
    else:
        raise SystemExit(2)


def cmd_errors(args) -> None:
    """Inspect, flush, or re-render the unified Error & Tool-Denial Ledger."""
    from omega_core.error_ledger import (
        flush_pending,
        get_error_stats,
        query_errors,
        render_markdown_digest,
        tool_errors_md_path,
    )

    rest = list(getattr(args, "rest", []) or [])
    ep = argparse.ArgumentParser(prog="omega errors", description="Unified Error & Tool-Denial Ledger")
    ep.add_argument("action", nargs="?", default="tail", choices=("tail", "stats", "flush", "render"))
    ep.add_argument("limit", nargs="?", type=int, default=25)
    ep.add_argument("--all", action="store_true", help="Include synthetic test events (is_test=1)")
    ep.add_argument("--source", default="", help="Filter by source (e.g. pre_tool_guard, post_tool_audit, stop_verify)")
    ep.add_argument("--conv", default="", help="Filter by conversation ID")
    ep.add_argument("--flush", action="store_true", help="Drain native C spool into tool_errors.db")
    ep.add_argument("--render", action="store_true", help="Force re-render TOOL_ERRORS.md")
    ep.add_argument("--stats", action="store_true", help="Show aggregate stats")
    ep.add_argument("--json", action="store_true", help="Print JSON output")
    parsed = ep.parse_args(rest)

    if parsed.flush or parsed.action == "flush":
        drained = flush_pending(render=True)
        _jprint({"ok": True, "drained": drained, "md": tool_errors_md_path()})
        return
    if parsed.render or parsed.action == "render":
        md = render_markdown_digest()
        _jprint({"ok": True, "md": md})
        return
    if parsed.stats or parsed.action == "stats":
        _jprint(get_error_stats())
        return
    rows = query_errors(
        limit=max(1, int(parsed.limit)),
        include_test=bool(parsed.all),
        source=parsed.source,
        conv_id=parsed.conv,
    )
    if parsed.json:
        _jprint({"ok": True, "count": len(rows), "events": rows})
        return
    if not rows:
        print("No matching error events.")
        return
    for r in rows:
        ec = f" exit={r['exit_code']}" if r.get("exit_code") is not None else ""
        print(
            f"#{r['id']} {r['ts_iso']} [{r['source']}] {r['tool']} "
            f"{r['decision']}{ec} {r['error_class']} model={r['model'] or '-'} "
            f"conv={(r['conv_id'] or '-')[:12]} | {r['reason'][:160]}"
        )


def cmd_goal(args) -> None:
    from omega_core import goal_drive

    rest = list(getattr(args, "rest", []) or [])
    gp = argparse.ArgumentParser(prog="omega goal", description="Goal-drive acceptance contract gate")
    gp.add_argument("--drive", default="", help="Arm goal drive with objective text")
    gp.add_argument("--until", default="", help="Shell acceptance check command that must exit 0")
    gp.add_argument("--conv", default="", help="Optional conversation ID")
    gp.add_argument("--max-attempts", type=int, default=8, help="Maximum check attempts")
    gp.add_argument("--extra", action="append", default=[], help="Additional acceptance check command")
    gp.add_argument("--check", action="store_true", help="Run active acceptance check now (force)")
    gp.add_argument("--drive-stop", action="store_true", help="Disarm/cancel active goal drive")
    gp.add_argument("--status", action="store_true", help="Show current goal drive state")
    parsed = gp.parse_args(rest)

    if parsed.drive_stop:
        _jprint(goal_drive.clear_drive())
        return
    if parsed.drive:
        if not parsed.until:
            _jprint({"ok": False, "error": "--until <shell command> is required with --drive"})
            raise SystemExit(2)
        _jprint(goal_drive.set_drive(
            parsed.drive,
            parsed.until,
            max_attempts=parsed.max_attempts,
            conv_id=parsed.conv,
            extra_checks=parsed.extra,
        ))
        return
    if parsed.check:
        res = goal_drive.check(force=True)
        _jprint(res)
        if res.get("active") and not res.get("met"):
            raise SystemExit(1)
        return
    _jprint(goal_drive.load())


def cmd_distill(args) -> None:
    from omega_core.skill_distill import main_distill

    rc = main_distill(list(getattr(args, "rest", []) or []))
    if rc:
        sys.exit(rc)


def cmd_ralph(args) -> None:
    from omega_core.ralph_loop import main_ralph

    rc = main_ralph(list(getattr(args, "rest", []) or []))
    if rc:
        sys.exit(rc)


def cmd_outer_loop(args) -> None:
    from omega_core.outer_loop import main_outer_loop

    rc = main_outer_loop(list(getattr(args, "rest", []) or []))
    if rc:
        sys.exit(rc)


def cmd_bg(args) -> None:
    from omega_core.bg_supervisor import main_bg

    rc = main_bg(list(getattr(args, "rest", []) or []))
    if rc:
        raise SystemExit(rc)

def cmd_policy(args) -> None:
    from omega_core.superagent_policy import (
        evaluate_trigger,
        load_policy,
        read_observe_log,
        set_rule_mode,
    )

    rest = list(getattr(args, "rest", []) or [])
    if rest and rest[0] in ("-h", "--help"):
        print("usage: omega policy [status | set <rule> off|observe|auto | log [N] | eval <rule> [inferred|explicit]]")
        return
    action = rest[0] if rest else "status"
    if action == "status":
        _jprint(load_policy())
    elif action == "set" and len(rest) >= 3:
        _jprint(set_rule_mode(rest[1], rest[2]))
    elif action == "log":
        tail = int(rest[1]) if len(rest) >= 2 and rest[1].isdigit() else 20
        _jprint({"entries": read_observe_log(tail=tail)})
    elif action == "eval" and len(rest) >= 2:
        src_mode = rest[2] if len(rest) >= 3 else "inferred"
        _jprint(evaluate_trigger(rest[1], source=src_mode))
    else:
        _jprint({"usage": "omega policy [status | set <rule> off|observe|auto | log [N] | eval <rule> [inferred|explicit]]"})

_PASSTHROUGH_DISPATCH = {
    "arsenal": cmd_arsenal,
    "hub": cmd_hub,
    "mind": cmd_mind,
    "sniper": cmd_sniper,
    "ripper": cmd_ripper,
    "evolve": cmd_evolve,
    "vscreen": cmd_vscreen,
    "persist": cmd_persist,
    "build": cmd_build,
    "om": cmd_om,
    "sandbox": cmd_sandbox,
    "vibe": cmd_vibe,
    "policy": cmd_policy,
    "bg": cmd_bg,
    "code-run": cmd_code_run,
    "errors": cmd_errors,
    "outer-loop": cmd_outer_loop,
    "ralph": cmd_ralph,
    "distill": cmd_distill,
    "goal": cmd_goal,
}


_EXTRA_CMDS = frozenset({
    "crawl", "jury", "obsidian", "code", "ui", "run", "think",
    "frontier2", "causal", "game", "deepseek",
})

def cmd_codegraph_mcp(args) -> None:
    """Run the local CodeGraph MCP stdio server until EOF."""
    from omega_core.codegraph_mcp import main as codegraph_mcp_main

    mcp_argv: list[str] = []
    db_home = getattr(args, "db_home", None)
    if db_home:
        mcp_argv.extend(["--db-home", str(db_home)])
    raise SystemExit(codegraph_mcp_main(mcp_argv))


def cmd_raw(args) -> None:
    """Lossless raw event vault CLI dispatch (sessions/search/sql/read/dojo)."""
    from omega_core.raw_vault import (
        dojo_weakness_report,
        raw_describe_sessions,
        raw_fts_search,
        raw_read_event,
        raw_sql_query,
    )

    action = str(getattr(args, "action", "sessions") or "sessions")
    limit = int(getattr(args, "limit", 15) or 15)
    conv = str(getattr(args, "conv", "") or "")
    if action == "search":
        _jprint(raw_fts_search(str(getattr(args, "query", "") or ""), limit=limit, conv_id=conv))
    elif action == "sql":
        _jprint(raw_sql_query(str(getattr(args, "sql", "") or "")))
    elif action == "read":
        _jprint(raw_read_event(int(getattr(args, "id", 0) or 0)))
    elif action == "dojo":
        _jprint({"ok": True, "rankings": dojo_weakness_report(limit=limit)})
    else:
        _jprint(raw_describe_sessions(limit=limit, conv_id=conv))


def cmd_capabilities(args) -> None:
    """Live capability registry: real CLI/MCP/daemon/hook/DB probe, never stale memory."""
    from omega_core.capability_registry import build_capability_registry

    _jprint(
        build_capability_registry(
            probe_live=not bool(getattr(args, "no_probe", False)),
            audit_ledger=bool(getattr(args, "ledger", False)),
        )
    )


def cmd_maximize(args) -> None:
    """Run Universal 7-Level Maximization Engine or locked Benchmarks A-E."""
    if getattr(args, "bench", False):
        from omega_core.apex_benchmarks import run_full_apex_benchmarks

        out = run_full_apex_benchmarks(include_ablation=True)
        _jprint(out)
        if not out.get("ok"):
            raise SystemExit(1)
        return
    req = " ".join(getattr(args, "request", []) or []).strip()
    if not req:
        _jprint({"ok": False, "error": "Provide a request sentence or pass --bench"})
        raise SystemExit(2)
    from omega_core.maximizer import maximize_request

    handoff_p = (getattr(args, "handoff", "") or "").strip() or None
    out = maximize_request(
        req,
        persist_mission=bool(getattr(args, "persist", False)),
        handoff_path=handoff_p,
        paths=get_paths(),
    )
    _jprint(out)
    if not out.get("ok"):
        raise SystemExit(1)


def cmd_doc_retrieve(args) -> None:
    """Structure-aware TOC/TitleTrie retrieval over structured Markdown/Python/spec files."""
    from omega_core.research import retrieve_structured_document

    query = " ".join(getattr(args, "query", []) or []).strip()
    out = retrieve_structured_document(
        str(args.source),
        query,
        top_k=max(1, int(getattr(args, "top_k", 3) or 3)),
    )
    _jprint(out)


def cmd_mission(args) -> None:
    """Direct MissionKernel SQLite mission controller."""
    from omega_core.mission import MissionKernel

    mk = MissionKernel(get_paths())
    act = str(getattr(args, "action", "list") or "list")
    text = " ".join(getattr(args, "text", []) or []).strip()
    if act == "create":
        if not text:
            _jprint({"ok": False, "error": "mission create requires request text"})
            raise SystemExit(2)
        _jprint({"ok": True, "mission": mk.compile_intent(text, task_family=str(getattr(args, "family", "general") or "general"))})
    elif act == "show":
        if not text:
            _jprint({"ok": False, "error": "mission show requires mission_id"})
            raise SystemExit(2)
        _jprint({"ok": True, "mission": mk.get_mission(text)})
    else:
        _jprint({"ok": True, "missions": mk.list_missions(limit=20)})


def cmd_handoff(args) -> None:
    """Direct hash-verified v2 phase handoff manifest controller."""
    from omega_core import constitution
    from omega_core.handoff import apply_mid_task_pivot, read_phase_handoff, write_phase_handoff

    act = str(args.action)
    target = str(args.path)
    if act == "read":
        _jprint({"ok": True, "handoff": read_phase_handoff(target)})
        return
    pending = json.loads(str(getattr(args, "pending_json", "[]") or "[]"))
    if act == "pivot":
        _jprint({"ok": True, "handoff": apply_mid_task_pivot(target, updated_pending=pending, new_phase=getattr(args, "phase", None) or None)})
        return
    goal = str(getattr(args, "goal", "") or "").strip()
    if not goal:
        _jprint({"ok": False, "error": "handoff write requires --goal"})
        raise SystemExit(2)
    _jprint({
        "ok": True,
        "handoff": write_phase_handoff(
            target,
            goal=goal,
            phase=str(getattr(args, "phase", "p1") or "p1"),
            owned_files=[],
            completed=[],
            pending=pending,
            constraints_digest=constitution.digest(get_paths()),
            next_check=str(getattr(args, "next_check", "omega e2e") or "omega e2e"),
        ),
    })


def cmd_harness_eval(args) -> None:
    """Locked-judge harness eval (manifest SHA-256 + replay + ablation/mutation/cold)."""
    from omega_core.harness_eval import run_harness_eval

    out = run_harness_eval(
        ablate=bool(getattr(args, "ablate", False)),
        mutate=bool(getattr(args, "mutate", False)),
        cold_audit=bool(getattr(args, "cold_audit", False)),
    )
    _jprint(out)
    if not out.get("ok"):
        raise SystemExit(1)


def cmd_camoufox(args) -> None:
    """Native ARM64 Camoufox Tier-2 browser controller."""
    from omega_core import camoufox_tier2

    act = str(args.action)
    if act == "setup":
        res = camoufox_tier2.setup_camoufox(force_download=bool(getattr(args, "force", False)))
        _jprint(res)
        if not res.get("ok"):
            raise SystemExit(1)
        return
    if act == "status":
        _jprint(camoufox_tier2.status())
        return
    if act == "stop":
        _jprint(camoufox_tier2.stop("cli"))
        return
    if act == "version":
        res = camoufox_tier2.run_camoufox_version()
        _jprint(res)
        if not res.get("ok"):
            raise SystemExit(1)
        return
    if act == "fetch":
        url = str(getattr(args, "url", "") or "").strip()
        if not url:
            _jprint({"ok": False, "error": "camoufox fetch requires a URL"})
            raise SystemExit(2)
        res = camoufox_tier2.fetch_page(
            url,
            timeout_s=int(getattr(args, "timeout", 25) or 25),
            wait_js_s=float(getattr(args, "wait_js", 1.5) or 1.5),
        )
        max_c = int(getattr(args, "max_chars", 1200) or 1200)
        preview = dict(res)
        if isinstance(preview.get("text"), str) and len(preview["text"]) > max_c:
            preview["html_len"] = len(preview["text"])
            preview["text_preview"] = preview["text"][:max_c]
            del preview["text"]
        _jprint(preview)
        camoufox_tier2.stop("cli_oneshot")
        if not res.get("ok"):
            raise SystemExit(1)


def cmd_astra(args: argparse.Namespace) -> None:
    from omega_core.daemon import handle_astra

    p = get_paths()
    act = str(getattr(args, "action", "status") or "status").replace("-", "_")
    req: dict[str, Any] = {"action": act}
    if act == "egca":
        req["goal"] = str(getattr(args, "arg1", "") or "")
        req["available"] = [x.strip() for x in str(getattr(args, "arg2", "") or "").split(",") if x.strip()]
    elif act == "rehydrate":
        req["bookmark_id"] = str(getattr(args, "arg1", "") or "")
    elif act == "scan_edge":
        req["query"] = str(getattr(args, "arg1", "") or "")
    elif act == "edge_query":
        req["query"] = str(getattr(args, "arg1", "") or "")
        _k_raw = str(getattr(args, "arg2", "") or "")
        if _k_raw.isdigit():
            req["top_k"] = int(_k_raw)
    elif act == "qjs_eval":
        req["expr"] = str(getattr(args, "arg1", "") or "console.log(42)")
    elif act in ("fx_status", "fx_thread", "fx_profile", "fx_user"):
        req["target"] = str(getattr(args, "arg1", "") or "")
        if act == "fx_profile":
            _l_raw = str(getattr(args, "arg2", "") or "")
            if _l_raw.isdigit():
                req["limit"] = int(_l_raw)
    elif act == "bpip":
        req["subcmd"] = str(getattr(args, "arg1", "") or "list")
        req["extra"] = str(getattr(args, "arg2", "") or "")
    elif act == "vein_fetch":
        req["url"] = str(getattr(args, "arg1", "") or "")
        req["selector"] = str(getattr(args, "arg2", "") or "")
    elif act == "code_mode":
        req["code"] = str(getattr(args, "arg1", "") or "")
        req["engine"] = str(getattr(args, "arg2", "") or "auto")
    rc, out = handle_astra(req, p)
    sys.stdout.write(out)
    if rc != 0:
        raise SystemExit(rc)


_POWER_KIT_CMDS = frozenset({
    "translate", "lang", "yt", "doc2md", "critic", "harness-eval",
    "codegraph-mcp", "raw", "capabilities", "maximize", "doc-retrieve",
    "mission", "handoff", "camoufox", "astra",
    "anti-template-gate", "audit-baseline", "phase2-bench", "local-services",
}) | _EXTRA_CMDS


def main(argv: list[str] | None = None) -> None:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in _POWER_KIT_CMDS:
        pk_args = _build_power_kit_parser().parse_args(raw)
        pk_args.func(pk_args)
        return
    if len(raw) >= 2 and raw[0] == "kit" and raw[1] in _POWER_KIT_CMDS:
        pk_args = _build_power_kit_parser().parse_args(raw[1:])
        pk_args.func(pk_args)
        return
    if raw and raw[0] in _PASSTHROUGH_DISPATCH and (
        raw[0] in ("build", "distill", "goal", "ralph", "outer-loop", "bg", "policy")
        or len(raw) == 1
        or raw[1] not in ("-h", "--help")
    ):
        ns = argparse.Namespace(cmd=raw[0], rest=raw[1:])
        _PASSTHROUGH_DISPATCH[raw[0]](ns)
        return
    parser = build_parser()
    args = parser.parse_args(raw)
    args.func(args)


if __name__ == "__main__":
    main()
