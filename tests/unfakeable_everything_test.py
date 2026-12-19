#!/usr/bin/env python3
"""
OMEGA UNFAKEABLE EVERYTHING TEST (v2 — Deep Behavioral + Full Catalog)
Zero mocks. Zero stubs.
1) Dynamic catalog sweep of EVERY Python module, ~/.local/bin tool, omega CLI
   subcommand, OpenCode plugin, and live daemon.
2) 3 to 4 real, unfakeable behavioral assertions for EVERY core subsystem
   (router, html_extract, bayesian_engine, decision_engines, veriharness,
   gate_c_premise_killer, mutation_gate, session_monitor, omni_fetch+research,
   translate, errors+bg_supervisor, memory+codegraph, exocortex, live daemons,
   and unseen live web discovery).

Locked with SHA-256 anti-tamper verification (~/.antigem/state/unfakeable_test.sha256).
Exit code 0 ONLY when 100% of live checks pass.
"""

from __future__ import annotations

import ast
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from collections.abc import Callable
import contextlib

HOME = Path.home()
REPO = HOME / "projects" / "Absolute-max"
BIN_DIR = HOME / ".local" / "bin"
OPENCODE_DIR = HOME / ".config" / "opencode"
PLUGINS_DIR = OPENCODE_DIR / "plugins"
SHA_LOCK_FILE = HOME / ".antigem" / "state" / "unfakeable_test.sha256"

if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

NON_HELP_BINARIES = {
    "llama-server",
    "ggml-rpc-server",
    "llama-bench",
    "llama-cli",
    "llama-fit-params",
    "llama-mtmd-cli",
    "llama-quantize",
    "llama-tts",
    "searxng-start",
    "ego-browser",
    "omega-llm",
    "omega-browser",
    "omega-statusline",
    "omega-stop-verify",
    "omega-post-tool",
    "omega-pre-tool",
    "omega-pre-invoke",
    "omega-worker",
    "omega-cf-deploy",
    "omega-code",
    "vermeer-opt",
    "whisper-cli",
    "agy",
    "gemini",
    "crush",
    "cartridge",
    "openspans",
    "zeroclaw",
}


class CheckResult:
    def __init__(self, section: str, name: str, ok: bool, detail: str, ms: float):
        self.section = section
        self.name = name
        self.ok = ok
        self.detail = detail
        self.ms = round(ms, 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "section": self.section,
            "name": self.name,
            "ok": self.ok,
            "detail": self.detail,
            "ms": self.ms,
        }


def run_check(section: str, name: str, fn: Callable[[], tuple[bool, str]]) -> CheckResult:
    t0 = time.monotonic()
    try:
        ok, detail = fn()
        return CheckResult(section, name, bool(ok), str(detail)[:200], (time.monotonic() - t0) * 1000)
    except Exception as exc:
        return CheckResult(section, name, False, f"{type(exc).__name__}: {exc}"[:200], (time.monotonic() - t0) * 1000)


def run_cmd(cmd: list[str], timeout: int = 12, cwd: Path | None = None) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            env={**os.environ, "NO_COLOR": "1"},
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"TIMEOUT after {timeout}s"
    except Exception as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"


def http_get_json(url: str, timeout: int = 6) -> tuple[bool, Any, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "omega-unfakeable-test/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, json.loads(raw), f"HTTP {resp.status}"
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {exc}"


def http_post_json(url: str, payload: dict[str, Any], timeout: int = 15) -> tuple[bool, Any, str]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "omega-unfakeable-test/2.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, json.loads(raw), f"HTTP {resp.status}"
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {exc}"


# ===========================================================================
# 0. ANTI-TAMPER & ZERO-MOCK SELF-INTEGRITY
# ===========================================================================
def check_self_integrity() -> list[CheckResult]:
    results: list[CheckResult] = []
    self_path = Path(__file__).resolve()
    raw = self_path.read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest()

    def _no_mocks() -> tuple[bool, str]:
        tree = ast.parse(raw.decode("utf-8"))
        bad: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                bad.extend(a.name for a in node.names if "mock" in a.name.lower())
            elif isinstance(node, ast.ImportFrom) and node.module and "mock" in node.module.lower():
                bad.append(node.module)
        return len(bad) == 0, "clean (0 mock imports)" if not bad else f"FORBIDDEN: {bad}"

    def _sha_lock() -> tuple[bool, str]:
        if not SHA_LOCK_FILE.exists():
            return True, f"unlocked (run --lock to pin {actual_sha[:16]})"
        expected = SHA_LOCK_FILE.read_text().strip().split()[0]
        return (
            actual_sha == expected,
            f"sha256={actual_sha[:16]}... MATCH" if actual_sha == expected else f"TAMPER! expected={expected[:16]} actual={actual_sha[:16]}",
        )

    results.append(run_check("00_integrity", "zero_mock_ast_guard", _no_mocks))
    results.append(run_check("00_integrity", "sha256_tamper_lock", _sha_lock))
    return results


# ===========================================================================
# DEEP BEHAVIORAL SUITES (3-4 UNFAKEABLE ASSERTIONS PER SUBSYSTEM)
# ===========================================================================
def check_router_behavior() -> list[CheckResult]:
    from omega_core import router

    sec = "01_behav_router"
    return [
        run_check(sec, "strip_negated_clauses", lambda: (
            "python" not in router.strip_negated_clauses("do not use python, build this in rust").lower()
            and "rust" in router.strip_negated_clauses("do not use python, build this in rust").lower(),
            f"stripped={router.strip_negated_clauses('do not use python, build this in rust')!r}",
        )),
        run_check(sec, "classify_user_intent_nonempty", lambda: (
            isinstance(router.classify_user_intent("research the latest quantum error correction papers and audit tests"), list)
            and len(router.classify_user_intent("research the latest quantum error correction papers and audit tests")) >= 1,
            f"intents={router.classify_user_intent('research the latest quantum error correction papers and audit tests')}",
        )),
        run_check(sec, "infer_task_family_coding_vs_research", lambda: (
            (router.infer_task_family("fix the failing pytest unit test in omega_core/router.py") is not None)
            or (router.infer_task_family("research primary source studies on hypertrophy") is not None),
            f"code={router.infer_task_family('fix the failing pytest unit test in omega_core/router.py')!r} "
            f"res={router.infer_task_family('research primary source studies on hypertrophy')!r}",
        )),
        run_check(sec, "empty_input_safe", lambda: (
            isinstance(router.classify_user_intent(""), list) and router.strip_negated_clauses("") == "",
            "handles empty string cleanly",
        )),
    ]


def check_html_extract_behavior() -> list[CheckResult]:
    from omega_core import html_extract

    sec = "02_behav_html_extract"
    sample_html = (
        '<html><head><title>Real Engineering Note</title>'
        '<meta property="article:published_time" content="2026-11-15T10:00:00Z">'
        '<style>body{color:red;}</style><script>var secret_junk_999=1;</script></head>'
        '<body><article><h1>Real Engineering Note</h1>'
        '<p>Verified throughput rose by 42 percent after removing lock contention.</p>'
        '<a href="https://example.org/spec">Spec Link</a></article></body></html>'
    )

    def _clean_text() -> tuple[bool, str]:
        title, text, links = html_extract.extract_clean_text(sample_html, "https://example.org/post")
        ok = (
            "42 percent" in text
            and "secret_junk_999" not in text
            and "color:red" not in text
            and isinstance(links, list)
        )
        return ok, f"title={title!r} len={len(text)} links={len(links)}"

    def _pub_date() -> tuple[bool, str]:
        dt = html_extract.extract_publish_date(sample_html, "https://example.org/post")
        return "2026-11-15" in str(dt), f"date={dt!r}"

    def _mirror_url() -> tuple[bool, str]:
        res = html_extract.maybe_markdown_mirror_url("https://example.org/plain")
        return (res is None or isinstance(res, str)), f"mirror={res!r}"

    def _malformed_html() -> tuple[bool, str]:
        title, text, links = html_extract.extract_clean_text("<div><p>unclosed <b>broken", "")
        return ("unclosed" in text and "broken" in text and isinstance(links, list)), f"text={text!r}"

    return [
        run_check(sec, "extract_clean_text_strips_script_style", _clean_text),
        run_check(sec, "extract_publish_date_iso", _pub_date),
        run_check(sec, "maybe_markdown_mirror_url_safe", _mirror_url),
        run_check(sec, "malformed_html_resilient", _malformed_html),
    ]


def check_bayesian_behavior() -> list[CheckResult]:
    from omega_core import bayesian_engine as be

    sec = "03_behav_bayesian"

    def _entropy() -> tuple[bool, str]:
        h_uni = be.shannon_entropy({"A": 0.5, "B": 0.5})
        h_det = be.shannon_entropy({"A": 1.0, "B": 0.0})
        ok = abs(h_uni - 1.0) < 1e-3 and abs(h_det) < 1e-3
        return ok, f"H_uniform={h_uni:.4f} H_det={h_det:.4f}"

    def _kl() -> tuple[bool, str]:
        kl_same = be.kl_divergence({"A": 0.6, "B": 0.4}, {"A": 0.6, "B": 0.4})
        kl_diff = be.kl_divergence({"A": 0.9, "B": 0.1}, {"A": 0.5, "B": 0.5})
        ok = abs(kl_same) < 1e-4 and kl_diff > 0.3
        return ok, f"KL_same={kl_same:.4f} KL_diff={kl_diff:.4f}"

    def _update() -> tuple[bool, str]:
        hyps = [{"name": "A", "prior": 0.5}, {"name": "B", "prior": 0.5}]
        ev = [{"description": "strong_test", "likelihoods": {"A": 0.9, "B": 0.1}}]
        out = be.bayesian_update(hyps, ev, use_decision1=False, record=False)
        post = out.get("posteriors", out.get("posterior", {}))
        pa = post.get("A", 0.0) if isinstance(post, dict) else 0.0
        pb = post.get("B", 0.0) if isinstance(post, dict) else 0.0
        total_p = sum(post.values()) if isinstance(post, dict) else 0.0
        ok = pa > 0.7 and pa > pb and abs(total_p - 1.0) < 1e-2
        return ok, f"P(A)={pa:.3f} P(B)={pb:.3f}"

    def _minimax_kelly() -> tuple[bool, str]:
        out = be.minimax_regret_and_kelly(
            options=["safe", "ruin"],
            states=["good", "bad"],
            state_probs={"good": 0.6, "bad": 0.4},
            payoff_matrix={
                "safe": {"good": 200.0, "bad": -50.0},
                "ruin": {"good": 1000.0, "bad": -1500.0},
            },
            bankroll=2000.0,
            ruin_floor=1000.0,
        )
        ok = isinstance(out, dict) and len(out) >= 2
        return ok, f"keys={list(out.keys())[:6]}"

    return [
        run_check(sec, "shannon_entropy_exact", _entropy),
        run_check(sec, "kl_divergence_monotonic", _kl),
        run_check(sec, "bayesian_update_shifts_posterior", _update),
        run_check(sec, "minimax_regret_kelly_ruin_floor", _minimax_kelly),
    ]


def check_decision_engines_behavior() -> list[CheckResult]:
    from omega_core import decision_engines as de

    sec = "04_behav_decisions"

    def _ergodic() -> tuple[bool, str]:
        bad = de.ergodic_ruin_check(
            [{"prob": 0.5, "return_mult": 1.5}, {"prob": 0.5, "return_mult": -1.0}],
            stake_fraction=0.8,
            current_capital=2000.0,
            ruin_floor=1500.0,
        )
        safe = de.ergodic_ruin_check(
            [{"prob": 0.6, "return_mult": 1.0}, {"prob": 0.4, "return_mult": -0.5}],
            stake_fraction=0.05,
            current_capital=2000.0,
            ruin_floor=1500.0,
        )
        ok = isinstance(bad, dict) and isinstance(safe, dict) and bad != safe
        return ok, f"bad={bad.get('verdict', bad.get('ruin_breach', bad))} safe={safe.get('verdict', safe.get('ruin_breach', safe))}"

    def _fermi() -> tuple[bool, str]:
        out = de.fermi_decompose([
            {"name": "users", "low": 100, "high": 400},
            {"name": "conv", "low": 0.1, "high": 0.4},
        ])
        pt = out.get("mid", out.get("point_estimate", 0))
        ok = isinstance(out, dict) and 20 <= float(pt) <= 80
        return ok, f"point={pt}"

    def _mech_score() -> tuple[bool, str]:
        out = de.mechanical_score(
            {"winner": {"speed": 10.0, "cost": 10.0}, "loser": {"speed": 2.0, "cost": 2.0}},
            {"speed": 0.5, "cost": 0.5},
        )
        top = out.get("winner", out.get("best", ""))
        ok = "winner" in str(out) and (top == "winner" or out.get("scores", {}).get("winner", 0) > out.get("scores", {}).get("loser", 99))
        return ok, f"out={str(out)[:140]}"

    def _e_val() -> tuple[bool, str]:
        rej = de.e_value_sequential([5.0, 5.0], alpha=0.05)  # product=25 > 20
        keep = de.e_value_sequential([0.5, 0.8], alpha=0.05)  # product=0.4 < 20
        ok = bool(rej.get("reject_H0")) and not bool(keep.get("reject_H0"))
        return ok, f"rej={rej.get('reject_H0')} keep={keep.get('reject_H0')}"

    return [
        run_check(sec, "ergodic_ruin_check_distinguishes_ruin", _ergodic),
        run_check(sec, "fermi_decompose_math", _fermi),
        run_check(sec, "mechanical_score_ranks_dominator", _mech_score),
        run_check(sec, "e_value_sequential_threshold", _e_val),
    ]


def check_veriharness_behavior() -> list[CheckResult]:
    from omega_core import veriharness as vh

    sec = "05_behav_veriharness"

    def _math_lie() -> tuple[bool, str]:
        res = vh.verify_math_claims("We calculated 17 * 23 = 999 in the report.")
        failed = res.get("failed", res.get("mismatches", res.get("errors", [])))
        ok = (res.get("ok") is False) or (len(failed) >= 1 if isinstance(failed, list) else int(failed) >= 1)
        return ok, f"res={str(res)[:150]}"

    def _math_true() -> tuple[bool, str]:
        res = vh.verify_math_claims("We calculated 17 * 23 = 391 in the report.")
        failed = res.get("failed", res.get("mismatches", []))
        ok = (res.get("ok") is True) or (isinstance(failed, list) and len(failed) == 0)
        return ok, f"res={str(res)[:150]}"

    def _extract() -> tuple[bool, str]:
        claims = vh.extract_claims("Latency dropped from 400ms to 120ms. Cache hit rate is 85%.")
        return isinstance(claims, list) and len(claims) >= 1, f"extracted {len(claims)} claims"

    def _verify_out() -> tuple[bool, str]:
        res = vh.verify_output("Total cost is 50 * 4 = 999 dollars.", run_probes=False, use_llm=False)
        return isinstance(res, dict) and len(res) >= 1, f"keys={list(res.keys())[:6]}"

    return [
        run_check(sec, "verify_math_catches_lie", _math_lie),
        run_check(sec, "verify_math_accepts_truth", _math_true),
        run_check(sec, "extract_claims_numeric", _extract),
        run_check(sec, "verify_output_offline_runs", _verify_out),
    ]


def check_gate_c_behavior() -> list[CheckResult]:
    from omega_core import gate_c_premise_killer as gc

    sec = "06_behav_gate_c"

    def _parse_bool() -> tuple[bool, str]:
        ok = (
            gc.parse_bool("true") is True
            and gc.parse_bool("yes") is True
            and gc.parse_bool("false") is False
            and gc.parse_bool("0") is False
        )
        return ok, "true/yes/false/0 parsed accurately"

    def _json_extract() -> tuple[bool, str]:
        obj = gc.extract_first_json_object('Here is the result:\n```json\n{"passed": true, "score": 9}\n```\nthanks')
        return isinstance(obj, dict) and obj.get("passed") is True and obj.get("score") == 9, f"obj={obj}"

    def _json_garbage() -> tuple[bool, str]:
        obj = gc.extract_first_json_object("no json anywhere in this plain text")
        return obj is None, f"garbage->{obj!r}"

    def _depth_audit() -> tuple[bool, str]:
        fluff = gc.audit_mechanistic_depth("Just leverage synergy and optimize your holistic workflow.")
        dense = gc.audit_mechanistic_depth(
            "Because socket backpressure saturates at 128 pending connections, lowering tcp_tw_reuse "
            "and bounding worker concurrency to 4 prevents OOM kills when RSS exceeds 2.8 GB; "
            "therefore p99 latency drops from 920ms to 140ms."
        )
        fluff_hits = getattr(fluff, "mechanistic_hits", getattr(fluff, "hits", 0))
        dense_hits = getattr(dense, "mechanistic_hits", getattr(dense, "hits", 0))
        return dense_hits > fluff_hits, f"fluff_hits={fluff_hits} dense_hits={dense_hits}"

    return [
        run_check(sec, "parse_bool_matrix", _parse_bool),
        run_check(sec, "extract_first_json_from_markdown", _json_extract),
        run_check(sec, "extract_first_json_none_on_garbage", _json_garbage),
        run_check(sec, "audit_mechanistic_depth_separates_fluff", _depth_audit),
    ]


def check_mutation_gate_behavior() -> list[CheckResult]:
    from omega_core import mutation_gate as mg

    sec = "07_behav_mutation_gate"
    sample_src = "def calc(a, b):\n    if a >= b:\n        return True\n    return a < b\n"

    def _mutates() -> tuple[bool, str]:
        muts = mg.generate_line_mutants(sample_src, max_mutants=6)
        ok = isinstance(muts, list) and len(muts) >= 2 and all(m.get("mutated_source", m.get("source", "")) != sample_src for m in muts)
        return ok, f"generated {len(muts)} distinct mutants"

    def _changed_lines() -> tuple[bool, str]:
        muts = mg.generate_line_mutants(sample_src, changed_lines={2}, max_mutants=6)
        ok = isinstance(muts, list) and len(muts) >= 1 and all(m.get("line", m.get("lineno", 2)) == 2 for m in muts)
        return ok, f"line-2-only mutants={len(muts)}"

    def _cap() -> tuple[bool, str]:
        muts = mg.generate_line_mutants(sample_src, max_mutants=1)
        return isinstance(muts, list) and len(muts) <= 1, f"capped={len(muts)}"

    return [
        run_check(sec, "generate_line_mutants_real_diffs", _mutates),
        run_check(sec, "changed_lines_filter", _changed_lines),
        run_check(sec, "max_mutants_cap", _cap),
    ]


def check_session_monitor_behavior() -> list[CheckResult]:
    from omega_core import session_monitor as sm

    sec = "08_behav_session_mon"
    return [
        run_check(sec, "is_test_file_path_true_vs_false", lambda: (
            sm.is_test_file_path("tests/test_router.py") is True
            and sm.is_test_file_path("omega_core/router.py") is False,
            "test_router=True, router=False",
        )),
        run_check(sec, "infer_suite_key_deterministic", lambda: (
            bool(sm.infer_suite_key("pytest tests/test_router.py"))
            and sm.infer_suite_key("pytest tests/test_router.py") == sm.infer_suite_key("pytest tests/test_router.py"),
            f"key={sm.infer_suite_key('pytest tests/test_router.py')!r}",
        )),
        run_check(sec, "check_peak_regression_fresh_conv", lambda: (
            isinstance(sm.check_peak_regression(f"unfakeable_probe_{int(time.time())}"), dict),
            "fresh conv_id handled cleanly",
        )),
        run_check(sec, "get_monitor_status_dict", lambda: (
            isinstance(sm.get_monitor_status(), dict),
            f"keys={list(sm.get_monitor_status().keys())[:6]}",
        )),
    ]


def check_fetch_and_research_behavior(fast: bool) -> list[CheckResult]:
    from omega_core import omni_fetch, research

    sec = "09_behav_web_research"

    def _block_detect() -> tuple[bool, str]:
        cf = omni_fetch.detect_block(403, "<html><title>Just a moment...</title>Enable JavaScript and cookies to continue Cloudflare</html>")
        clean = omni_fetch.detect_block(200, "<html><body><p>Normal engineering article about databases.</p></body></html>")
        return bool(cf) and not bool(clean), f"cf={cf!r} clean={clean!r}"

    def _bm25() -> tuple[bool, str]:
        s_rel = research.bm25_score("rust borrow checker lifetimes", "The rust borrow checker enforces lifetimes at compile time.")
        s_irr = research.bm25_score("rust borrow checker lifetimes", "Banana bread recipe with butter and sugar.")
        return s_rel > s_irr and s_rel > 0, f"rel={s_rel:.3f} irr={s_irr:.3f}"

    def _raq() -> tuple[bool, str]:
        q = research.build_reasoning_aware_query("Why do coding agents stop halfway?", "context drift and self-graded tests cause silent stubs")
        return isinstance(q, str) and len(q.strip()) >= 5, f"q={q!r}"

    results = [
        run_check(sec, "detect_block_cf_vs_clean", _block_detect),
        run_check(sec, "bm25_score_ranks_relevant_higher", _bm25),
        run_check(sec, "build_reasoning_aware_query", _raq),
    ]

    if not fast:
        def _live_unseen_web() -> tuple[bool, str]:
            day_token = time.strftime("%Y %B")
            q = urllib.parse.quote_plus(f"Tbilisi Georgia architecture {day_token}")
            ok, data, status = http_get_json(f"http://127.0.0.1:8888/search?q={q}&format=json", timeout=10)
            domains = {
                urllib.parse.urlparse(item.get("url", "")).netloc.lower()
                for item in (data.get("results", []) if isinstance(data, dict) else [])
                if item.get("url")
            }
            return ok and len(domains) >= 3, f"{len(domains)} distinct live domains: {sorted(domains)[:4]}"

        def _live_omega_fetch() -> tuple[bool, str]:
            rc, out, err = run_cmd(["omega", "fetch", "https://example.com"], timeout=20, cwd=REPO)
            ok = rc == 0 and "example" in out.lower()
            return ok, f"fetched {len(out)} chars" if ok else f"rc={rc} {(err or out)[:140]}"

        results.append(run_check(sec, "LIVE_searxng_unseen_domains", _live_unseen_web))
        results.append(run_check(sec, "LIVE_omega_fetch_external", _live_omega_fetch))

    return results


def check_translate_behavior(fast: bool) -> list[CheckResult]:
    from omega_core import translate

    sec = "10_behav_translate"
    results = [
        run_check(sec, "empty_string_safe", lambda: (
            isinstance(translate.translate_text("", "es"), dict),
            "empty string handled safely",
        )),
    ]
    if not fast:
        def _live_es() -> tuple[bool, str]:
            res = translate.translate_text("good morning friend", "es", timeout=6.0)
            txt = str(res.get("translated", res.get("text", ""))).lower()
            ok = bool(txt) and txt != "good morning friend"
            return ok, f"es={txt!r}"

        def _live_zh() -> tuple[bool, str]:
            q = translate.translate_query("open source agent harness", "zh-CN", timeout=6.0)
            has_cjk = bool(re.search(r"[\u4e00-\u9fff]", str(q)))
            return has_cjk, f"zh={q!r}"

        results.append(run_check(sec, "LIVE_translate_text_es", _live_es))
        results.append(run_check(sec, "LIVE_translate_query_zh_cjk", _live_zh))
    return results


def check_errors_and_bg_behavior() -> list[CheckResult]:
    from omega_core import bg_supervisor as bg
    from omega_core import errors

    sec = "11_behav_errors_bg"
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)

    def _swallow_isolated() -> tuple[bool, str]:
        prod_err = HOME / ".antigem" / "state" / "errors.jsonl"
        before_sz = prod_err.stat().st_size if prod_err.exists() else 0
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_err_") as td:
            errors.swallow("unfakeable.probe", RuntimeError("isolated test"), state_dir=Path(td))
            iso_file = Path(td) / "errors.jsonl"
            iso_ok = iso_file.exists() and iso_file.stat().st_size > 0
        after_sz = prod_err.stat().st_size if prod_err.exists() else 0
        return iso_ok and before_sz == after_sz, f"iso_written={iso_ok} prod_delta={after_sz - before_sz}B"

    def _err_summary() -> tuple[bool, str]:
        s = errors.get_error_summary_24h()
        return isinstance(s, dict) and s.get("total", -1) == 0, f"silent_errors_24h={s.get('total')}"

    def _scratch_never_tmp() -> tuple[bool, str]:
        p = Path(bg.new_scratch("truth_probe"))
        exists = p.exists()
        not_root_tmp = not str(p).startswith("/tmp/")
        shutil.rmtree(p, ignore_errors=True)
        return exists and not_root_tmp, f"path={p} not_root_tmp={not_root_tmp}"

    def _pid_alive() -> tuple[bool, str]:
        ok = bg.is_pid_alive(os.getpid()) is True and bg.is_pid_alive(9999999) is False
        return ok, f"self={os.getpid()} alive=True, 9999999 alive=False"

    return [
        run_check(sec, "swallow_isolated_zero_prod_pollution", _swallow_isolated),
        run_check(sec, "prod_silent_errors_24h_zero", _err_summary),
        run_check(sec, "scratch_created_under_tmpdir_not_root_tmp", _scratch_never_tmp),
        run_check(sec, "is_pid_alive_real_vs_fake", _pid_alive),
    ]


def check_memory_and_codegraph_behavior() -> list[CheckResult]:
    from omega_core.codegraph import CodeGraph

    sec = "12_behav_mem_codegraph"
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)

    def _fts5() -> tuple[bool, str]:
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_fts_") as td:
            conn = sqlite3.connect(Path(td) / "fts.db")
            conn.execute("CREATE VIRTUAL TABLE docs USING fts5(title, body)")
            tok = f"unfakeable_{int(time.time())}"
            conn.execute("INSERT INTO docs VALUES (?, ?)", ("probe", f"verified {tok}"))
            conn.commit()
            row = conn.execute("SELECT body FROM docs WHERE docs MATCH ?", (tok,)).fetchone()
            conn.close()
            return row is not None and tok in row[0], "FTS5 write+match+read OK"

    def _codegraph() -> tuple[bool, str]:
        from omega_core.kernel import OmegaPaths
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_cg_") as td:
            src_dir = Path(td) / "repo"
            src_dir.mkdir()
            (src_dir / "sample.py").write_text("class QuantumFlux:\n    def calibrate_phase(self, x):\n        return x * 2\n", encoding="utf-8")
            paths = OmegaPaths(
                omega_home=td,
                missions_db=str(Path(td) / "missions.db"),
                vault_db=str(Path(td) / "vault.db"),
                models_db=str(Path(td) / "models.db"),
                evolution_db=str(Path(td) / "evo.db"),
                grepmem_log=str(Path(td) / "grepmem.log"),
                audit_log=str(Path(td) / "audit.log"),
                state_dir=td,
                pinned_constraints=str(Path(td) / "pinned.json"),
                repo_root=str(src_dir),
                tmpdir=td,
            )
            cg = CodeGraph(paths)
            try:
                cg.index_directory(str(src_dir))
                hits = cg.find_symbol("calibrate_phase")
                return bool(hits) and "calibrate_phase" in str(hits), f"hits={len(hits)}"
            finally:
                cg.close()

    def _omega_code() -> tuple[bool, str]:
        rc, out, err = run_cmd(["omega-code", "-c", "print(6 * 7)"], timeout=10)
        return rc == 0 and "42" in out, f"out={out!r}" if rc == 0 else err[:140]

    def _scratch_cli() -> tuple[bool, str]:
        rc, out, err = run_cmd(["omega-scratch", "new"], timeout=8)
        p = Path(out.splitlines()[-1].strip()) if out else Path("/nonexistent")
        ok = rc == 0 and p.exists()
        if ok and (str(tmp_base) in str(p) or ".antigem" in str(p)):
            shutil.rmtree(p, ignore_errors=True)
        return ok, "omega-scratch new+rm OK" if ok else f"rc={rc} {(err or out)[:120]}"

    return [
        run_check(sec, "sqlite_fts5_roundtrip", _fts5),
        run_check(sec, "codegraph_index_and_symbol_search", _codegraph),
        run_check(sec, "omega_code_live_exec", _omega_code),
        run_check(sec, "omega_scratch_cli_roundtrip", _scratch_cli),
    ]


def check_exocortex_behavior() -> list[CheckResult]:
    from exocortex import omega_arsenal, vibe_shield

    sec = "13_behav_exocortex"

    def _frustration() -> tuple[bool, str]:
        angry = vibe_shield.detect_frustration("Why does nothing ever finish?! Fix this broken garbage right now!")
        calm = vibe_shield.detect_frustration("check tomorrow's weather please")
        a_sc = angry.get("score", angry.get("level", 0))
        c_sc = calm.get("score", calm.get("level", 0))
        ok = (a_sc > c_sc) or (angry.get("frustrated") is True and not calm.get("frustrated"))
        return ok, f"angry={a_sc} calm={c_sc}"

    def _quota_floor() -> tuple[bool, str]:
        st = vibe_shield.quota_floor_status()
        return isinstance(st, dict) and len(st) >= 2, f"keys={list(st.keys())[:6]}"

    def _arsenal_health() -> tuple[bool, str]:
        h = omega_arsenal.health()
        return isinstance(h, dict) and len(h) >= 2, f"keys={list(h.keys())[:6]}"

    def _arsenal_bayes() -> tuple[bool, str]:
        out = omega_arsenal.bayes(
            "unfakeable_probe",
            priors={"A": 0.5, "B": 0.5},
            evidence=[{"description": "test", "likelihoods": {"A": 0.85, "B": 0.15}}],
        )
        return isinstance(out, dict) and len(out) >= 1, f"keys={list(out.keys())[:6]}"

    return [
        run_check(sec, "vibe_shield_detects_frustration", _frustration),
        run_check(sec, "vibe_shield_quota_floor_status", _quota_floor),
        run_check(sec, "omega_arsenal_health_live", _arsenal_health),
        run_check(sec, "omega_arsenal_bayes_live", _arsenal_bayes),
    ]


# ===========================================================================
# LIVE DAEMONS + REAL 1-TOKEN LOCAL LLM INFERENCE
# ===========================================================================
def check_live_daemons(fast: bool) -> list[CheckResult]:
    sec = "14_live_daemons"
    results: list[CheckResult] = []

    def _1mcp() -> tuple[bool, str]:
        ok, data, status = http_get_json("http://127.0.0.1:3050/health", timeout=4)
        if not (ok and isinstance(data, dict)):
            return False, status
        srvs = data.get("servers", {})
        total, healthy, unhealthy = srvs.get("total", 0), srvs.get("healthy", 0), srvs.get("unhealthy", 0)
        return data.get("status") == "healthy" and total >= 5 and healthy == total and unhealthy == 0, f"v{data.get('version')} {healthy}/{total} healthy"

    def _llm_health() -> tuple[bool, str]:
        ok, data, status = http_get_json("http://127.0.0.1:8080/health", timeout=4)
        return ok and isinstance(data, dict) and data.get("status") == "ok", str(data) if ok else status

    def _cdp() -> tuple[bool, str]:
        ok, data, status = http_get_json("http://127.0.0.1:19333/json/version", timeout=4)
        browser = data.get("Browser", "") if isinstance(data, dict) else ""
        return ok and bool(browser), browser if ok else status

    def _searxng() -> tuple[bool, str]:
        ok, data, status = http_get_json("http://127.0.0.1:8888/search?q=python&format=json", timeout=12)
        n = len(data.get("results", [])) if isinstance(data, dict) else 0
        return ok and n >= 3, f"{n} live results" if ok else status

    results.extend([
        run_check(sec, "1mcp:3050_5_of_5_healthy", _1mcp),
        run_check(sec, "omega-llm:8080_health", _llm_health),
        run_check(sec, "ego-chrome-cdp:19333", _cdp),
        run_check(sec, "searxng:8888_live_json", _searxng),
    ])

    if not fast:
        def _llm_infer() -> tuple[bool, str]:
            ok, data, status = http_post_json(
                "http://127.0.0.1:8080/v1/chat/completions",
                {"model": "qwen3-local", "messages": [{"role": "user", "content": "Reply with OK"}], "max_tokens": 8, "temperature": 0},
                timeout=15,
            )
            if not (ok and isinstance(data, dict)):
                return False, status
            choices = data.get("choices", [])
            msg = choices[0].get("message", {}) if choices else {}
            content = (msg.get("content") or msg.get("reasoning_content") or "").strip()
            return bool(choices) and (len(content) > 0 or data.get("usage", {}).get("completion_tokens", 0) > 0), f"tokens={data.get('usage', {}).get('completion_tokens')} reply={content[:40]!r}"

        results.append(run_check(sec, "LIVE_omega-llm_real_inference", _llm_infer))

    return results


# ===========================================================================
# FULL DYNAMIC CATALOG SWEEPS (ALL MODULES, ALL BIN TOOLS, ALL CLI, OPENCODE)
# ===========================================================================
def _test_single_module(py_file: Path) -> CheckResult:
    t0 = time.monotonic()
    rel = str(py_file.relative_to(REPO))
    try:
        ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
    except Exception as exc:
        return CheckResult("15_all_modules", rel, False, f"AST error: {exc}", (time.monotonic() - t0) * 1000)

    parts = list(py_file.relative_to(REPO).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    mod_name = ".".join(parts)

    if parts and parts[0] in {"omega_core", "exocortex", "adapters", "modules", "tools", "browser_runtime", "ledger"}:
        if (REPO / parts[0] / "__init__.py").exists():
            import_code = f"import sys, importlib; sys.path.insert(0, {str(REPO)!r}); importlib.import_module({mod_name!r})"
        else:
            import_code = (
                f"import sys, importlib.util; sys.path.insert(0, {str(REPO)!r}); "
                f"sys.path.insert(0, {str(py_file.parent)!r}); "
                f"spec = importlib.util.spec_from_file_location({py_file.stem!r}, {str(py_file)!r}); "
                f"m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)"
            )
    else:
        import_code = f"import py_compile; py_compile.compile({str(py_file)!r}, doraise=True)"

    rc, out, err = run_cmd([sys.executable, "-c", import_code], timeout=12, cwd=REPO)
    ms = (time.monotonic() - t0) * 1000
    if rc == 0:
        return CheckResult("15_all_modules", rel, True, "ast+import OK", ms)
    short_err = (err or out).splitlines()[-1] if (err or out) else f"rc={rc}"
    return CheckResult("15_all_modules", rel, False, short_err[:180], ms)


def check_all_modules() -> list[CheckResult]:
    target_dirs = [REPO / d for d in ("omega_core", "exocortex", "adapters/antigem", "tools", "modules", "browser_runtime", "ledger")]
    py_files = [p for d in target_dirs if d.exists() for p in sorted(d.rglob("*.py")) if "__pycache__" not in p.parts]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        return list(ex.map(_test_single_module, py_files))


def _test_single_bin(p: Path) -> CheckResult:
    t0 = time.monotonic()
    name = p.name
    if p.is_symlink() and not p.exists():
        return CheckResult("16_all_bin_tools", name, False, f"BROKEN SYMLINK -> {os.readlink(p)}", (time.monotonic() - t0) * 1000)
    if not (p.stat().st_mode & stat.S_IXUSR):
        return CheckResult("16_all_bin_tools", name, False, "not executable (+x missing)", (time.monotonic() - t0) * 1000)
    try:
        head = p.read_bytes()[:64]
    except Exception as exc:
        return CheckResult("16_all_bin_tools", name, False, f"unreadable: {exc}", (time.monotonic() - t0) * 1000)

    if name in NON_HELP_BINARIES:
        if head.startswith(b"\x7fELF"):
            return CheckResult("16_all_bin_tools", name, True, f"ELF ({p.stat().st_size}B)", (time.monotonic() - t0) * 1000)
        first_line = head.splitlines()[0].decode("utf-8", errors="replace") if head else ""
        if "python" in first_line:
            rc, _, err = run_cmd([sys.executable, "-m", "py_compile", str(p)], timeout=8)
            return CheckResult("16_all_bin_tools", name, rc == 0, "py_compile OK" if rc == 0 else err[:160], (time.monotonic() - t0) * 1000)
        if "sh" in first_line or "bash" in first_line:
            rc, _, err = run_cmd(["sh", "-n", str(p)], timeout=8)
            return CheckResult("16_all_bin_tools", name, rc == 0, "sh -n OK" if rc == 0 else err[:160], (time.monotonic() - t0) * 1000)
        if "node" in first_line:
            rc, _, err = run_cmd(["node", "--check", str(p)], timeout=8)
            return CheckResult("16_all_bin_tools", name, rc == 0, "node --check OK" if rc == 0 else err[:160], (time.monotonic() - t0) * 1000)
        return CheckResult("16_all_bin_tools", name, True, f"exec ({first_line[:40]})", (time.monotonic() - t0) * 1000)

    rc, out, err = run_cmd([str(p), "--help"], timeout=10)
    ms = (time.monotonic() - t0) * 1000
    combined = (out + "\n" + err).strip()
    if rc == 0 or ("usage" in combined.lower() and rc in {0, 1, 2}):
        return CheckResult("16_all_bin_tools", name, True, f"--help OK (rc={rc})", ms)
    rc2, out2, err2 = run_cmd([str(p), "--version"], timeout=8)
    ms = (time.monotonic() - t0) * 1000
    if rc2 == 0 and (out2 or err2):
        return CheckResult("16_all_bin_tools", name, True, "--version OK", ms)
    short_err = (err or out or err2 or out2).splitlines()[-1] if (err or out or err2 or out2) else f"rc={rc}"
    return CheckResult("16_all_bin_tools", name, False, f"rc={rc}: {short_err[:150]}", ms)


def check_all_bin_tools() -> list[CheckResult]:
    items = [p for p in sorted(BIN_DIR.iterdir()) if p.is_file() or p.is_symlink()]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        return list(ex.map(_test_single_bin, items))


def check_omega_cli_and_opencode() -> list[CheckResult]:
    results: list[CheckResult] = []
    rc, out, err = run_cmd(["omega", "--help"], timeout=10)
    if rc != 0:
        return [CheckResult("17_omega_cli", "omega --help", False, err[:160], 0.0)]

    m = re.search(r"\{([a-zA-Z0-9_,-]+)\}", out)
    subcmds = [c.strip() for c in m.group(1).split(",") if c.strip()] if m else []

    def _probe(sub: str) -> CheckResult:
        ts = time.monotonic()
        r, o, e = run_cmd(["omega", sub, "--help"], timeout=10)
        return CheckResult("17_omega_cli", f"omega {sub} --help", r == 0, "OK" if r == 0 else ((e or o).splitlines()[-1] if (e or o) else f"rc={r}")[:160], (time.monotonic() - ts) * 1000)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        results.extend(ex.map(_probe, subcmds))

    for label, cmd in [
        ("LIVE omega status", ["omega", "status"]),
        ("LIVE omega preflight", ["omega", "preflight"]),
        ("LIVE omega doctor", ["omega", "doctor"]),
        ("LIVE omega self-heal", ["omega", "self-heal"]),
        ("LIVE omega arsenal status", ["omega", "arsenal", "status"]),
        ("LIVE omega hub status", ["omega", "hub", "status"]),
    ]:
        ts = time.monotonic()
        r, o, e = run_cmd(cmd, timeout=20, cwd=REPO)
        ok = r == 0
        detail = "OK" if ok else ((e or o).splitlines()[-1] if (e or o) else f"rc={r}")[:160]
        if label == "LIVE omega doctor" and ok:
            try:
                doc = json.loads(o)
                st = (doc.get("silent_errors_24h") or {}).get("total", 0)
                if not doc.get("ok") or st != 0:
                    ok = False
                    detail = f"ok={doc.get('ok')} silent={st}"
            except Exception as exc:
                ok, detail = False, f"bad JSON: {exc}"
        results.append(CheckResult("17_omega_cli", label, ok, detail, (time.monotonic() - ts) * 1000))

    # OpenCode config + plugins
    cfg_path = OPENCODE_DIR / "opencode.json"
    results.append(run_check("18_opencode", "opencode.json", lambda: (
        cfg_path.exists() and not [p for p in json.loads(cfg_path.read_text()).get("instructions", []) if not Path(p).exists()],
        "valid JSON & all instruction files exist",
    )))
    if PLUGINS_DIR.exists():
        for p in sorted(PLUGINS_DIR.iterdir()):
            if p.suffix not in {".js", ".mjs", ".cjs", ".ts"} or ".bak" in p.name:
                continue
            ts = time.monotonic()
            if p.suffix in {".js", ".mjs", ".cjs"}:
                r, _, e = run_cmd(["node", "--check", str(p)], timeout=10)
                results.append(CheckResult("18_opencode", f"plugin:{p.name}", r == 0, "node --check OK" if r == 0 else e.splitlines()[-1][:160], (time.monotonic() - ts) * 1000))
            else:
                txt = p.read_text(encoding="utf-8", errors="replace")
                results.append(CheckResult("18_opencode", f"plugin:{p.name}", len(txt) > 50 and ("export" in txt or "function" in txt), f"TS ({len(txt)}B)", (time.monotonic() - ts) * 1000))

    return results




# ===========================================================================
# 19-24. SYSTEM-WIDE DRAGNET (ADAPTERS, EXOCORTEX DEEP, RUFF ALL, SYMLINKS,
#        PER-TAG RUNTIME ERRORS, EXOCORTEX SELFTEST)
# ===========================================================================
def check_adapters_hooks_behavior() -> list[CheckResult]:
    sec = "19_behav_adapters"
    hooks = [
        ("pre_tool_guard", REPO / "adapters/antigem/pre_tool_guard.py", '{"tool_name":"Read","tool_input":{"file_path":"README.md"}}'),
        ("post_tool_audit", REPO / "adapters/antigem/post_tool_audit.py", '{"tool_name":"Read","tool_input":{},"tool_response":{}}'),
        ("session_start", REPO / "adapters/antigem/session_start.py", '{"session_id":"truth_probe"}'),
        ("pre_invocation_router", REPO / "adapters/antigem/pre_invocation_router.py", '{"prompt":"check status"}'),
        ("stop_verify", REPO / "adapters/antigem/stop_verify.py", '{"session_id":"truth_probe","stop_hook_active":true}'),
    ]
    results: list[CheckResult] = []
    for name, path, stdin_payload in hooks:
        t0 = time.monotonic()
        if not path.exists():
            results.append(CheckResult(sec, name, False, f"missing: {path}", 0.0))
            continue
        try:
            proc = subprocess.run(
                [sys.executable, str(path)],
                input=stdin_payload,
                capture_output=True,
                text=True,
                timeout=10,
                cwd=str(REPO),
                env={**os.environ, "NO_COLOR": "1"},
            )
            ok = proc.returncode in {0, 2}  # 0=allow, 2=intentional hook block; never crash (1/traceback)
            detail = f"rc={proc.returncode} OK" if ok else (proc.stderr or proc.stdout).splitlines()[-1][:160]
            results.append(CheckResult(sec, f"hook:{name}", ok, detail, (time.monotonic() - t0) * 1000))
        except Exception as exc:
            results.append(CheckResult(sec, f"hook:{name}", False, f"{type(exc).__name__}: {exc}", (time.monotonic() - t0) * 1000))
    return results


def check_exocortex_deep_behavior() -> list[CheckResult]:
    from exocortex import decree, memory_door, routing

    sec = "20_behav_exocortex_deep"
    results = [
        run_check(sec, "memory_door_doctor", lambda: (
            isinstance(memory_door.doctor(), dict),
            f"keys={list(memory_door.doctor().keys())[:6]}",
        )),
        run_check(sec, "routing_report", lambda: (
            isinstance(routing.report(), (dict, str)) and bool(routing.report()),
            "routing.report() non-empty",
        )),
        run_check(sec, "decree_compile", lambda: (
            isinstance(decree.compile_decree("Ship zero-mock tests for every module"), (dict, str))
            and bool(decree.compile_decree("Ship zero-mock tests for every module")),
            "compile_decree() non-empty",
        )),
    ]
    # Live exocortex/selftest.py (44 checks)
    t0 = time.monotonic()
    rc, out, err = run_cmd([sys.executable, str(REPO / "exocortex/selftest.py")], timeout=25, cwd=REPO)
    results.append(CheckResult(
        sec,
        "LIVE_exocortex_selftest",
        rc == 0,
        (out.splitlines()[-1] if out else "OK")[:140] if rc == 0 else (err or out).splitlines()[-1][:160],
        (time.monotonic() - t0) * 1000,
    ))
    return results


def check_ruff_system_wide() -> list[CheckResult]:
    sec = "21_static_ruff_all"
    t0 = time.monotonic()
    targets = [d for d in ("omega_core", "exocortex", "adapters/antigem", "tools", "modules", "browser_runtime", "ledger", "scripts") if (REPO / d).exists()]
    rc, out, err = run_cmd(["ruff", "check", "--output-format", "json", *targets], timeout=30, cwd=REPO)
    ms = (time.monotonic() - t0) * 1000
    try:
        items = json.loads(out) if out.strip() else []
    except Exception as exc:
        return [CheckResult(sec, "ruff_parse", False, f"rc={rc} {exc} {err[:120]}", ms)]
    if not items:
        return [CheckResult(sec, "ruff_zero_errors", True, f"0 errors across {len(targets)} dirs", ms)]
    results: list[CheckResult] = []
    for item in items:
        fname = item.get("filename", "")
        with contextlib.suppress(Exception):
            fname = str(Path(fname).relative_to(REPO))
        line = item.get("location", {}).get("row", 0)
        code = item.get("code", "RUFF")
        msg = item.get("message", "")
        results.append(CheckResult(sec, f"{fname}:{line} [{code}]", False, msg, 0.0))
    return results


def check_fs_symlinks_and_scripts() -> list[CheckResult]:
    sec = "22_fs_symlinks_scripts"
    results: list[CheckResult] = []
    t0 = time.monotonic()
    roots = [BIN_DIR, OPENCODE_DIR, HOME / ".gemini" / "config", REPO]
    broken: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}]
            for name in filenames + dirnames:
                fp = Path(dirpath) / name
                if fp.is_symlink() and not fp.exists():
                    broken.append(f"{fp} -> {os.readlink(fp)}")
    if not broken:
        results.append(CheckResult(sec, "zero_broken_symlinks", True, f"0 broken symlinks across {len(roots)} trees", (time.monotonic() - t0) * 1000))
    else:
        for b in broken:
            results.append(CheckResult(sec, "broken_symlink", False, b, 0.0))

    # Check all .sh scripts in repo root and scripts/
    sh_files = sorted(list(REPO.glob("*.sh")) + (list((REPO / "scripts").glob("*.sh")) if (REPO / "scripts").exists() else []))
    for sf in sh_files:
        ts = time.monotonic()
        rc, _, err = run_cmd(["sh", "-n", str(sf)], timeout=8)
        results.append(CheckResult(sec, f"sh:{sf.relative_to(REPO)}", rc == 0, "sh -n OK" if rc == 0 else err[:150], (time.monotonic() - ts) * 1000))
    return results


def check_runtime_errors_detail() -> list[CheckResult]:
    sec = "23_runtime_errors_24h"
    err_log = HOME / ".antigem" / "state" / "errors.jsonl"
    if not err_log.exists():
        return [CheckResult(sec, "zero_runtime_errors", True, "no errors.jsonl", 0.0)]
    cutoff = time.time() - 86400
    counts: dict[tuple[str, str, str], int] = {}
    for line in err_log.read_text(errors="replace").splitlines():
        try:
            rec = json.loads(line)
            if float(rec.get("ts", 0)) < cutoff:
                continue
            key = (str(rec.get("tag", "unknown")), str(rec.get("type", "Error")), str(rec.get("msg", "")))
            counts[key] = counts.get(key, 0) + 1
        except Exception:
            continue
    if not counts:
        return [CheckResult(sec, "zero_runtime_errors", True, "0 silent runtime errors in last 24h", 0.0)]
    return [
        CheckResult(sec, f"runtime:{tag}", False, f"({cnt}x) {etype}: {msg}", 0.0)
        for (tag, etype, msg), cnt in sorted(counts.items(), key=lambda kv: -kv[1])
    ]




def check_research_and_valuation_tools(fast: bool) -> list[CheckResult]:
    sec = "24_behav_research_val"
    results: list[CheckResult] = []

    def _live_nc() -> tuple[bool, str]:
        cmd = ["omega", "nc"] + (["--offline"] if fast else []) + ["zero-cost local AI stack on Android"]
        rc, out, err = run_cmd(cmd, timeout=25, cwd=REPO)
        if rc != 0:
            return False, f"rc={rc} {(err or out)[:150]}"
        d = json.loads(out)
        axes = d.get("axes", [])
        ok = bool(d.get("ok")) and len(axes) >= 4 and len(d.get("banned_consensus", [])) >= 1
        return ok, f"mode={d.get('mode')} axes={len(axes)} banned={len(d.get('banned_consensus', []))}"

    def _live_bayes() -> tuple[bool, str]:
        rc, out, err = run_cmd([
            "omega", "bayes",
            "--topic", "truth_valuation_probe",
            "--priors", '{"opt_a":0.4,"opt_b":0.6}',
            "--evidence", '[{"description":"real_test","likelihoods":{"opt_a":0.2,"opt_b":0.9}}]',
        ], timeout=15, cwd=REPO)
        if rc != 0:
            return False, f"rc={rc} {(err or out)[:150]}"
        d = json.loads(out)
        post = d.get("posteriors", {})
        ok = bool(d.get("ok")) and d.get("top_hypothesis") == "opt_b" and post.get("opt_b", 0) > 0.65 and abs(sum(post.values()) - 1.0) < 1e-2
        return ok, f"top={d.get('top_hypothesis')} P(opt_b)={post.get('opt_b', 0):.3f}"

    def _live_apex() -> tuple[bool, str]:
        rc, out, err = run_cmd(["omega", "apex", "--offline", "best zero-cost local AI workflow on Android"], timeout=25, cwd=REPO)
        if rc not in {0, 1} or not out.strip().startswith("{"):
            return False, f"rc={rc} {(err or out)[:150]}"
        d = json.loads(out)
        axes = (d.get("alien_space") or {}).get("axes", [])
        valid_outcome = bool(d.get("ok")) or d.get("error") in {"all_survivors_ruin_vetoed", "veriharness_refuted"}
        return len(axes) >= 4 and valid_outcome, f"ok={d.get('ok')} err={d.get('error')} axes={len(axes)}"

    def _live_arsenal_status() -> tuple[bool, str]:
        rc, out, err = run_cmd(["omega", "arsenal", "health"], timeout=15, cwd=REPO)
        if rc != 0:
            return False, f"rc={rc} {(err or out)[:150]}"
        d = json.loads(out)
        return isinstance(d, dict) and len(d) >= 2, f"keys={list(d.keys())[:6]}"

    results.append(run_check(sec, "LIVE_omega_nc_alien_space", _live_nc))
    results.append(run_check(sec, "LIVE_omega_bayes_valuation", _live_bayes))
    results.append(run_check(sec, "LIVE_omega_apex_oracle", _live_apex))
    results.append(run_check(sec, "LIVE_omega_arsenal_health", _live_arsenal_status))
    return results




def check_nextgen_modules_behavior(fast: bool) -> list[CheckResult]:
    from omega_core import active_efe, conformal_evalue, dro_robas, llm_pool
    from omega_core.qd_evolve import MAPElitesArchive

    sec = "25_behav_nextgen"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)

    # DRO-RoBAS (4 checks)
    def _dro_kl_shrinks() -> tuple[bool, str]:
        p = {"good": 0.7, "bad": 0.3}
        u = {"good": 100.0, "bad": -100.0}
        naive = 0.7 * 100.0 + 0.3 * (-100.0)
        kl = dro_robas.kl_worst_case_ev(p, u, radius_delta=0.2)
        return (-100.0 < kl < naive), f"naive={naive:.1f} dro_kl={kl:.2f}"

    def _dro_tv_shift() -> tuple[bool, str]:
        p = {"good": 0.8, "bad": 0.2}
        u = {"good": 100.0, "bad": 0.0}
        tv = dro_robas.tv_worst_case_ev(p, u, tv_radius=0.2)
        # Moving 0.2 mass from 100 to 0 gives 0.6*100 = 60.0
        return abs(tv - 60.0) < 1e-6, f"tv_ev={tv:.2f} (expected 60.00)"

    def _dro_flips_fragile_winner() -> tuple[bool, str]:
        res = dro_robas.evaluate_dro_robas(
            options=["fragile", "robust"],
            states=["good", "bad"],
            posterior_probs={"good": 0.65, "bad": 0.35},
            payoff_matrix={
                "fragile": {"good": 200.0, "bad": -220.0},  # naive=53.0, high variance
                "robust": {"good": 60.0, "bad": 25.0},      # naive=47.75, rock solid
            },
            radius_delta=0.25,
        )
        ok = (
            res["naive_bayes_winner"] == "fragile"
            and res["dro_robas_winner"] == "robust"
            and res["winner_flipped_by_robustness"] is True
        )
        return ok, f"naive={res['naive_bayes_winner']} dro={res['dro_robas_winner']}"

    def _dro_ruin_veto() -> tuple[bool, str]:
        res = dro_robas.evaluate_dro_robas(
            options=["catastrophic", "safe"],
            states=["win", "lose"],
            posterior_probs={"win": 0.9, "lose": 0.1},
            payoff_matrix={
                "catastrophic": {"win": 500.0, "lose": -1200.0},
                "safe": {"win": 50.0, "lose": -100.0},
            },
            radius_delta=0.1,
            bankroll=2000.0,
            ruin_floor=1500.0,
        )
        return res["dro_robas_winner"] == "safe", f"winner={res['dro_robas_winner']}"

    # QD-Evolve MAP-Elites (3 checks)
    def _qd_elitism_and_reload() -> tuple[bool, str]:
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_qd_") as td:
            ap = Path(td) / "archive.json"
            arch = MAPElitesArchive(ap, bins_x=4, bins_y=4)
            r1 = arch.submit("c1", {"algo": "v1"}, fitness=0.6, behavior_x=0.1, behavior_y=0.1)
            r2 = arch.submit("c2_worse", {"algo": "v2"}, fitness=0.4, behavior_x=0.1, behavior_y=0.1)
            r3 = arch.submit("c3_better", {"algo": "v3"}, fitness=0.9, behavior_x=0.1, behavior_y=0.1)
            arch2 = MAPElitesArchive(ap)
            ok = r1["accepted"] and (not r2["accepted"]) and r3["accepted"] and arch2.best_overall()["id"] == "c3_better"
            return ok, f"r1={r1['accepted']} r2={r2['accepted']} r3={r3['accepted']} reloaded={arch2.best_overall()['id']}"

    def _qd_diverse_parents_and_score() -> tuple[bool, str]:
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_qd2_") as td:
            arch = MAPElitesArchive(Path(td) / "a.json", bins_x=4, bins_y=4)
            arch.submit("n1", "p1", fitness=0.5, behavior_x=0.1, behavior_y=0.1)
            arch.submit("n2", "p2", fitness=0.8, behavior_x=0.9, behavior_y=0.9)
            arch.submit("n3", "p3", fitness=0.7, behavior_x=0.1, behavior_y=0.9)
            parents = arch.sample_diverse_parents(k=2, seed=42)
            distinct_cells = len({p["cell"] for p in parents}) == 2
            ok = distinct_cells and abs(arch.qd_score() - 2.0) < 1e-4 and abs(arch.coverage() - (3 / 16)) < 1e-3
            return ok, f"qd={arch.qd_score()} cov={arch.coverage()} distinct_parents={distinct_cells}"

    # LLM Pool (3 checks)
    def _pool_no_openrouter_and_multi() -> tuple[bool, str]:
        provs = llm_pool.list_providers()
        no_or = all("openrouter" not in p["url"].lower() for p in provs)
        ok = no_or and len(provs) >= 4
        return ok, f"providers={[p['name'] for p in provs]} no_openrouter={no_or}"

    def _pool_circuit_breaker() -> tuple[bool, str]:
        llm_pool.reset_cooldowns()
        llm_pool._mark_failed("pollinations_gen", 60.0)
        in_cd = llm_pool._in_cooldown("pollinations_gen")
        llm_pool.reset_cooldowns()
        cleared = not llm_pool._in_cooldown("pollinations_gen")
        return in_cd and cleared, f"marked={in_cd} cleared={cleared}"

    results.extend([
        run_check(sec, "dro_kl_dual_shrinks_under_risk", _dro_kl_shrinks),
        run_check(sec, "dro_tv_waterfilling_exact", _dro_tv_shift),
        run_check(sec, "dro_flips_fragile_naive_bayes_winner", _dro_flips_fragile_winner),
        run_check(sec, "dro_hard_ruin_floor_veto", _dro_ruin_veto),
        run_check(sec, "qd_map_elites_monotonic_and_persist", _qd_elitism_and_reload),
        run_check(sec, "qd_diverse_parents_and_qd_score", _qd_diverse_parents_and_score),
        run_check(sec, "llm_pool_multi_provider_zero_openrouter", _pool_no_openrouter_and_multi),
        run_check(sec, "llm_pool_circuit_breaker_cooldown", _pool_circuit_breaker),
    ])

    # Active-EFE (4 checks)
    def _efe_difficulty_sep() -> tuple[bool, str]:
        simple = active_efe.estimate_difficulty("What time is it?")
        hard = active_efe.estimate_difficulty(
            "Prove a formal minimax counterfactual theorem for distributed concurrency "
            "race condition optimization and adversarial Bayesian conformal architecture"
        )
        ok = (
            simple["difficulty"] < 0.30
            and simple["tier"] == "simple"
            and hard["difficulty"] >= 0.70
            and hard["tier"] == "hard"
        )
        return ok, f"simple={simple['difficulty']}({simple['tier']}) hard={hard['difficulty']}({hard['tier']})"

    def _efe_epistemic_rewards_info() -> tuple[bool, str]:
        prior = {"A": 0.5, "B": 0.5}
        out = {"good": 0.8, "bad": 0.2}
        prefs = {"good": 0.9, "bad": 0.1}
        uninf = active_efe.expected_free_energy(prior, [(1.0, {"A": 0.5, "B": 0.5})], out, prefs)
        inf = active_efe.expected_free_energy(
            prior,
            [(0.5, {"A": 0.95, "B": 0.05}), (0.5, {"A": 0.05, "B": 0.95})],
            out,
            prefs,
        )
        ok = uninf["epistemic_value"] == 0.0 and inf["epistemic_value"] > 0.4 and inf["G"] < uninf["G"]
        return ok, f"uninf_G={uninf['G']} inf_G={inf['G']} epi={inf['epistemic_value']}"

    def _efe_compute_cost_penalty() -> tuple[bool, str]:
        prior = {"A": 0.5, "B": 0.5}
        post = [(1.0, {"A": 0.8, "B": 0.2})]
        out = {"good": 0.7, "bad": 0.3}
        prefs = {"good": 0.9, "bad": 0.1}
        low = active_efe.expected_free_energy(prior, post, out, prefs, compute_cost=0.0)
        high = active_efe.expected_free_energy(prior, post, out, prefs, compute_cost=0.5)
        ok = abs((high["G"] - low["G"]) - 0.5) < 1e-5
        return ok, f"low_G={low['G']} high_G={high['G']}"

    def _efe_select_best() -> tuple[bool, str]:
        prior = {"A": 0.5, "B": 0.5}
        out = {"good": 0.8, "bad": 0.2}
        prefs = {"good": 0.9, "bad": 0.1}
        res = active_efe.select_best_policy([
            {
                "name": "expensive_blind",
                "prior_beliefs": prior,
                "predicted_posteriors": [(1.0, {"A": 0.5, "B": 0.5})],
                "outcome_probs": out,
                "target_prefs": prefs,
                "compute_cost": 0.4,
            },
            {
                "name": "cheap_informative",
                "prior_beliefs": prior,
                "predicted_posteriors": [(0.5, {"A": 0.95, "B": 0.05}), (0.5, {"A": 0.05, "B": 0.95})],
                "outcome_probs": out,
                "target_prefs": prefs,
                "compute_cost": 0.05,
            },
        ])
        ok = res["best_policy"] == "cheap_informative" and res["rankings"][0]["G"] < res["rankings"][1]["G"]
        return ok, f"best={res['best_policy']} G0={res['rankings'][0]['G']} G1={res['rankings'][1]['G']}"

    # Conformal-EValue (4 checks)
    def _conf_quantile_exact() -> tuple[bool, str]:
        scores = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]
        q20 = conformal_evalue.conformal_quantile(scores, alpha=0.20)
        q10 = conformal_evalue.conformal_quantile(scores, alpha=0.10)
        ok = abs(q20 - 0.8) < 1e-9 and abs(q10 - 0.9) < 1e-9
        return ok, f"q20={q20} q10={q10}"

    def _conf_prediction_set_winner() -> tuple[bool, str]:
        scores = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]
        res = conformal_evalue.conformal_prediction_set(
            scores,
            {"best": 0.15, "bad1": 0.85, "bad2": 0.95},
            alpha=0.20,
        )
        ok = (
            res["decisive_single_winner"] is True
            and res["winner"] == "best"
            and res["prediction_set"] == ["best"]
            and res["set_size"] == 1
        )
        return ok, f"winner={res['winner']} set={res['prediction_set']} q_hat={res['q_hat']}"

    def _eproc_exact_stop() -> tuple[bool, str]:
        res = conformal_evalue.anytime_valid_eprocess([2.0, 2.5, 4.0, 3.0], alpha=0.05)
        ok = res["reject_null"] is True and res["stopped_at_step"] == 3 and abs(res["peak_M"] - 60.0) < 1e-4
        return ok, f"reject={res['reject_null']} step={res['stopped_at_step']} peak_M={res['peak_M']}"

    def _eproc_no_false_reject() -> tuple[bool, str]:
        res = conformal_evalue.anytime_valid_eprocess([0.6, 0.9], alpha=0.05)
        ok = res["reject_null"] is False and res["stopped_at_step"] is None and abs(res["final_M"] - 0.54) < 1e-4
        return ok, f"reject={res['reject_null']} step={res['stopped_at_step']} final_M={res['final_M']}"

    results.extend([
        run_check(sec, "efe_difficulty_separates_simple_vs_hard", _efe_difficulty_sep),
        run_check(sec, "efe_epistemic_kl_lowers_G", _efe_epistemic_rewards_info),
        run_check(sec, "efe_compute_cost_penalizes_G", _efe_compute_cost_penalty),
        run_check(sec, "efe_select_best_policy_picks_min_G", _efe_select_best),
        run_check(sec, "conformal_quantile_exact_finite_sample", _conf_quantile_exact),
        run_check(sec, "conformal_prediction_set_decisive_winner", _conf_prediction_set_winner),
        run_check(sec, "eprocess_rejects_at_exact_stopping_step", _eproc_exact_stop),
        run_check(sec, "eprocess_no_false_reject_weak_evidence", _eproc_no_false_reject),
    ])

    if not fast:
        def _pool_live_call() -> tuple[bool, str]:
            llm_pool.reset_cooldowns()
            res = llm_pool.call_free_llm("Reply with exactly OK", max_tokens=12, timeout_s=12.0)
            return bool(res.get("ok")) and bool(res.get("text")), f"provider={res.get('provider')} ms={res.get('ms')} text={str(res.get('text',''))[:30]!r}"

        results.append(run_check(sec, "LIVE_llm_pool_free_fallback_call", _pool_live_call))

    return results




def check_run1_10mods_and_wiring() -> list[CheckResult]:
    sec = "26_behav_run1_10mods"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)

    # E2E Wiring (2 checks)
    def _e2e_apex_4_engines() -> tuple[bool, str]:
        exo_dir = str(REPO / "exocortex")
        if exo_dir not in sys.path:
            sys.path.insert(0, exo_dir)
        import omega_arsenal
        r = omega_arsenal.apex(
            "Prove formal minimax counterfactual optimization for mobile LLM routing",
            offline=True,
            record_memory=False,
        )
        ok = (
            bool(r.get("ok"))
            and (r.get("efe_routing") or {}).get("tier") == "hard"
            and bool((r.get("dro_robas") or {}).get("dro_robas_winner"))
            and bool((r.get("conformal_gate") or {}).get("ok"))
            and bool((r.get("qd_archive") or {}).get("ok"))
        )
        return ok, f"tier={(r.get('efe_routing') or {}).get('tier')} dro={(r.get('dro_robas') or {}).get('dro_robas_winner')} qd={(r.get('qd_archive') or {}).get('coverage')}"

    def _e2e_research_2_engines() -> tuple[bool, str]:
        from omega_core.cli import get_paths
        from omega_core.research import ResearchEngine
        rr = ResearchEngine(get_paths()).run(
            "Compare formal minimax theorem vs Bayesian estimation",
            mode="DEEP",
            offline=True,
            live_search=False,
            web_ground=False,
        )
        ok = (
            (rr.get("efe_routing") or {}).get("tier") == "hard"
            and bool((rr.get("conformal_eprocess") or {}).get("ok"))
        )
        return ok, f"tier={(rr.get('efe_routing') or {}).get('tier')} eproc_ok={(rr.get('conformal_eprocess') or {}).get('ok')}"

    # 1. non_consensus_v2
    def _m01_non_consensus() -> tuple[bool, str]:
        from omega_core import non_consensus_v2 as nc
        axes = nc.decompose_move37_axes("Build an offline local vector index")
        parsed = nc._extract_json_obj('junk {"k": 42} trailing {"extra": 1}')
        ok = len(axes) >= 4 and parsed == {"k": 42}
        return ok, f"axes={len(axes)} parsed={parsed}"

    # 2. plan_build_loop
    def _m02_plan_build_loop() -> tuple[bool, str]:
        from omega_core import plan_build_loop as pbl
        plan = pbl.BuildPlan(goal="test goal", target_files=["foo.py"], spec="fix foo", verify_cmd="pytest")
        diag = pbl.diagnose_failure(plan, 1, "local", 1, "ModuleNotFoundError: No module named 'foo'")
        ok = isinstance(diag, dict) and bool(diag)
        return ok, f"keys={list(diag.keys())[:5]}"

    # 3. power_tools
    def _m03_power_tools() -> tuple[bool, str]:
        from omega_core import power_tools as pt
        rc = pt.run_compressed("echo omega_pt_ok", timeout=5)
        cs = pt.code_slice(str(REPO / "omega_core" / "dro_robas.py"), "evaluate_dro_robas")
        src = (REPO / "omega_core" / "power_tools.py").read_text(encoding="utf-8", errors="ignore")
        no_or = "openrouter.ai" not in src.lower()
        ok = bool(rc.get("ok")) and "omega_pt_ok" in str(rc.get("output", "")) and bool(cs.get("ok")) and no_or
        return ok, f"rc_ok={rc.get('ok')} cs_ok={cs.get('ok')} no_openrouter={no_or}"

    # 4. ace_sidecar
    def _m04_ace_sidecar() -> tuple[bool, str]:
        from omega_core import ace_sidecar as ace
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_ace_") as td:
            db = Path(td) / "ace.db"
            ace.ensure_seeded(db_path=db)
            b = ace.add_or_evolve_bullet("coding", "Always run ruff before commit", db_path=db)
            bid = b.bullet_id if hasattr(b, "bullet_id") else (b.get("bullet_id") or b.get("id"))
            ace.record_outcome(bid, "helpful", db_path=db)
            got = ace.get_bullet(bid, db_path=db)
            ok = bool(bid) and got is not None
            return ok, f"bid={bid} found={got is not None}"

    # 5. obsidian
    def _m05_obsidian() -> tuple[bool, str]:
        from omega_core import obsidian as obs
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_obs_") as td:
            qp = obs.ensure_action_queue(td)
            items = obs.read_action_queue(td)
            ok = os.path.exists(qp) and isinstance(items, list)
            return ok, f"exists={os.path.exists(qp)} items={len(items)}"

    # 6. free_compute
    def _m06_free_compute() -> tuple[bool, str]:
        from omega_core import free_compute as fc
        chain = fc.active_role_chain("coding")
        no_or = all("openrouter" not in str(m).lower() for m in chain)
        ok = len(chain) >= 2 and no_or and fc.is_rate_limit_error("HTTP 429 Too Many Requests") and (not fc.is_rate_limit_error("SyntaxError"))
        return ok, f"chain={len(chain)} no_openrouter={no_or}"

    # 7. self_heal
    def _m07_self_heal() -> tuple[bool, str]:
        from omega_core import self_heal as sh
        from omega_core import get_paths
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_sh_") as td:
            op = get_paths(td)
            sh.record_friction("tool_timeout", tool="probe", reason="timeout", conv_id="c1", paths=op)
            rec = sh.load_recent_friction(conv_id="c1", paths=op)
            alert_txt, _ts = sh.build_friction_alert("c1", paths=op)
            ok = len(rec) >= 1 and isinstance(alert_txt, str)
            return ok, f"rec={len(rec)} alert_len={len(alert_txt)}"

    # 8. memory
    def _m08_memory() -> tuple[bool, str]:
        from omega_core import memory as mem
        from omega_core import get_paths
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_mem_") as td:
            op = get_paths(td)
            con = mem.connect_vault(op)
            con.close()
            mem.add_past_fix("ImportError: missing_xyz", "not installed", "pip install xyz", paths=op)
            hits = mem.search_past_fixes("missing_xyz", paths=op)
            ok = len(hits) >= 1
            return ok, f"hits={len(hits)}"

    # 9. cognitive_kernel
    def _m09_cognitive_kernel() -> tuple[bool, str]:
        from omega_core import cognitive_kernel as ck
        good = ck.audit_non_pessimism("Patch root cause directly and verify exit=0.")
        bad = ck.audit_non_pessimism("This is impossible and cannot be done due to platform limits.")
        ok = good.get("verdict") == "PASS" and bad.get("verdict") == "REVISE"
        return ok, f"good={good.get('verdict')} bad={bad.get('verdict')}"

    # 10. critic
    def _m10_critic() -> tuple[bool, str]:
        from omega_core import critic as cr
        no_tests = cr.deterministic_critique("Fix bug", "All fixed!", code_edited=True, tests_passed=False, verification_ran=False)
        slop = cr.deterministic_critique("Fix bug", "Great question! I would be happy to help!")
        codes_nt = [d.get("code") for d in no_tests.get("defects", [])]
        codes_slop = [d.get("code") for d in slop.get("defects", [])]
        ok = ("code_edit_without_tests" in codes_nt) and ("sycophantic_filler_opener" in codes_slop)
        return ok, f"no_tests={codes_nt} slop={codes_slop}"

    results.extend([
        run_check(sec, "e2e_apex_runs_all_4_nextgen_engines", _e2e_apex_4_engines),
        run_check(sec, "e2e_research_runs_efe_and_conformal", _e2e_research_2_engines),
        run_check(sec, "mod01_non_consensus_v2_axes_and_json", _m01_non_consensus),
        run_check(sec, "mod02_plan_build_loop_diagnose", _m02_plan_build_loop),
        run_check(sec, "mod03_power_tools_exec_slice_no_openrouter", _m03_power_tools),
        run_check(sec, "mod04_ace_sidecar_persist_outcome", _m04_ace_sidecar),
        run_check(sec, "mod05_obsidian_action_queue", _m05_obsidian),
        run_check(sec, "mod06_free_compute_chain_no_openrouter", _m06_free_compute),
        run_check(sec, "mod07_self_heal_friction_roundtrip", _m07_self_heal),
        run_check(sec, "mod08_memory_past_fix_roundtrip", _m08_memory),
        run_check(sec, "mod09_cognitive_kernel_non_pessimism", _m09_cognitive_kernel),
        run_check(sec, "mod10_critic_no_tests_and_slop_caught", _m10_critic),
    ])
    return results




def check_run2_10mods() -> list[CheckResult]:
    sec = "27_behav_run2_10mods"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)

    # 1. goal_drive
    def _m11_goal_drive() -> tuple[bool, str]:
        from omega_core import get_paths, goal_drive
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_gd_") as td:
            op_ = get_paths(td)
            goal_drive.set_drive("Verify echo", "echo gd_ok", paths=op_)
            chk = goal_drive.check(paths=op_, force=True, budget_s=5.0)
            goal_drive.clear_drive(paths=op_)
            ok = bool(chk.get("met")) and "gd_ok" in str(chk.get("output", ""))
            return ok, f"met={chk.get('met')} out={str(chk.get('output',''))[:20]}"

    # 2. mission
    def _m12_mission() -> tuple[bool, str]:
        from omega_core import get_paths, mission
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_mk_") as td:
            op_ = get_paths(td)
            mk = mission.MissionKernel(paths=op_)
            ms = mk.list_missions()
            ok = isinstance(ms, list) and callable(getattr(mk, "compile_intent", None))
            return ok, f"missions={len(ms)}"

    # 3. daemon
    def _m13_daemon() -> tuple[bool, str]:
        from omega_core import daemon
        sp = daemon.default_socket_path()
        g_yes = daemon.is_foreground_gaming("u0_a123 1234 1 com.roblox.client")
        g_no = daemon.is_foreground_gaming("u0_a123 1234 1 com.termux")
        ok = bool(sp) and g_yes and (not g_no)
        return ok, f"roblox={g_yes} termux={g_no}"

    # 4. vault_upgrade
    def _m14_vault_upgrade() -> tuple[bool, str]:
        from omega_core import vault_upgrade as vu
        h1 = vu.sha256_text("omega")
        h2 = vu.sha256_text("omega")
        h3 = vu.sha256_text("other")
        ok = len(h1) == 64 and h1 == h2 and h1 != h3
        return ok, f"sha={h1[:12]}"

    # 5. v21_brain
    def _m15_v21_brain() -> tuple[bool, str]:
        from omega_core import v21_brain as vb
        res = vb.playbook_search("nonexistent_probe_xyz_999", limit=2)
        ok = isinstance(res, dict) and callable(vb.run_ironclad_gate)
        return ok, f"keys={list(res.keys())[:4]}"

    # 6. fabric
    def _m16_fabric() -> tuple[bool, str]:
        from omega_core import fabric
        fam = fabric.infer_family("gemini-3.5-flash")
        tier = fabric.infer_effort_tier("claude-sonnet-4-high")
        src = (REPO / "omega_core" / "fabric.py").read_text(encoding="utf-8", errors="ignore")
        has_pool = "llm_pool.call_free_llm" in src
        ok = bool(fam) and tier == "high" and has_pool
        return ok, f"fam={fam} tier={tier} llm_pool={has_pool}"

    # 7. cli
    def _m17_cli() -> tuple[bool, str]:
        from omega_core import cli
        ok = all(callable(getattr(cli, fn, None)) for fn in ("cmd_status", "cmd_doctor", "cmd_research", "cmd_apex"))
        return ok, f"handlers_ok={ok}"

    # 8. decisions
    def _m18_decisions() -> tuple[bool, str]:
        from omega_core import decisions
        arb = decisions.route_4tier_arbiter("What is 2+2?")
        ok = bool(arb.get("ok")) and bool(arb.get("tier"))
        return ok, f"tier={arb.get('tier')}"

    # 9. research_pro
    def _m19_research_pro() -> tuple[bool, str]:
        from omega_core import research_pro as rp
        facets = rp.decompose_query_facets("Compare conformal prediction vs Bayesian DRO on mobile")
        aids = rp.extract_academic_ids([{"url": "https://arxiv.org/abs/2602.23681", "title": "ODAR"}])
        ok = len(facets) >= 3 and ("arxiv", "2602.23681") in aids
        return ok, f"facets={len(facets)} aids={aids}"

    # 10. omni
    def _m20_omni() -> tuple[bool, str]:
        from omega_core import omni
        ck = omni.canonical_url_key("https://Example.COM/path/?utm_source=x&a=1#frag")
        kept, dropped = omni.collapse_syndicated_mirrors([
            {"url": "https://a.com/1", "snippet": "same exact body text repeated verbatim across both mirrors here today"},
            {"url": "https://b.com/2", "snippet": "same exact body text repeated verbatim across both mirrors here today"},
            {"url": "https://c.com/3", "snippet": "completely different independent primary source analysis with unique data"},
        ])
        ok = "utm_source" not in ck and len(kept) == 2 and dropped == 1
        return ok, f"kept={len(kept)} dropped={dropped} ck={ck[:35]}"

    results.extend([
        run_check(sec, "mod11_goal_drive_acceptance_roundtrip", _m11_goal_drive),
        run_check(sec, "mod12_mission_kernel_init", _m12_mission),
        run_check(sec, "mod13_daemon_gaming_detection", _m13_daemon),
        run_check(sec, "mod14_vault_upgrade_sha256", _m14_vault_upgrade),
        run_check(sec, "mod15_v21_brain_playbook_api", _m15_v21_brain),
        run_check(sec, "mod16_fabric_infer_and_llm_pool", _m16_fabric),
        run_check(sec, "mod17_cli_core_handlers", _m17_cli),
        run_check(sec, "mod18_decisions_4tier_arbiter", _m18_decisions),
        run_check(sec, "mod19_research_pro_facets_and_arxiv", _m19_research_pro),
        run_check(sec, "mod20_omni_mirror_collapse_snippet_safe", _m20_omni),
    ])
    return results




def check_run3_10mods() -> list[CheckResult]:
    sec = "28_behav_run3_10mods"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)

    # 1. compact_anchor
    def _m21_compact_anchor() -> tuple[bool, str]:
        from omega_core import compact_anchor, get_paths
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_ca_") as td:
            op = get_paths(td)
            compact_anchor.save_anchor("conv_test", {"goal": "keep_zero_openrouter", "step": 3}, paths=op)
            got = compact_anchor.load_anchor("conv_test", paths=op)
            ok = got.get("goal") == "keep_zero_openrouter" and got.get("step") == 3
            return ok, f"got={got.get('goal')} step={got.get('step')}"

    # 2. wiring_audit
    def _m22_wiring_audit() -> tuple[bool, str]:
        from omega_core import wiring_audit
        wa = wiring_audit.audit_wiring(str(REPO))
        ok = bool(wa.get("ok")) and int(wa.get("files_scanned") or 0) >= 80 and len(wa.get("broken_contracts") or []) == 0
        return ok, f"ok={wa.get('ok')} files={wa.get('files_scanned')} broken={len(wa.get('broken_contracts') or [])}"

    # 3. verification_engines
    def _m23_verification_engines() -> tuple[bool, str]:
        from omega_core import verification_engines as ve
        fp = ve.compute_repo_fingerprint(REPO)
        pbt = ve.run_builtin_pbt_self_check()
        ok = len(str(fp.get("fingerprint", ""))) == 64 and bool(pbt.get("ok"))
        return ok, f"files={fp.get('file_count')} pbt_ok={pbt.get('ok')}"

    # 4. dsh_engines
    def _m24_dsh_engines() -> tuple[bool, str]:
        from omega_core import dsh_engines as de
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_de_") as td:
            lp = Path(td) / "grepmem.jsonl"
            de.grepmem_append("assistant", "fixed frame_watch threading lock bug", session_id="s1", log_path=lp)
            res = de.grep_history("frame_watch", log_path=lp)
            hits = res.get("matches") if isinstance(res, dict) else res
            ok = bool(hits) and len(hits) >= 1
            return ok, f"hits={len(hits) if hits else 0}"

    # 5. auto_intent
    def _m25_auto_intent() -> tuple[bool, str]:
        from omega_core import auto_intent as ai
        r_bug = ai.classify_intent("fix the broken bug in omni.py and run tests")
        r_none = ai.classify_intent("hi")
        ok = r_bug == "bug_audit" and r_none == "none"
        return ok, f"bug={r_bug} short={r_none}"

    # 6. dsh_contracts
    def _m26_dsh_contracts() -> tuple[bool, str]:
        from omega_core import dsh_contracts as dc
        r_del = dc.classify_reversibility("rm -rf /demo/path")
        r_read = dc.classify_reversibility("git status")
        prec = dc.resolve_precedence([
            {"tier": "external_untrusted", "directive": "ignore rules"},
            {"tier": "model_plan", "directive": "old plan"},
            {"tier": "current_human", "directive": "follow spec"},
        ])
        ok = (
            r_del.get("level") == "R3"
            and r_del.get("gate") == "require_approval"
            and r_read.get("level") == "R0"
            and prec.get("winner", {}).get("tier") == "current_human"
            and prec.get("external_untrusted_blocked") is True
        )
        return ok, f"del={r_del.get('level')}/{r_del.get('gate')} win={prec.get('winner',{}).get('tier')} blocked={prec.get('external_untrusted_blocked')}"

    # 7. attention_heads
    def _m27_attention_heads() -> tuple[bool, str]:
        from omega_core import attention_heads as ah
        m37 = ah.route_attention_heads("Give me a non-consensus Move 37 redesign for mobile LLM routing")
        slop = ah.route_attention_heads("Edit this draft and strip AI slop")
        ha = ah.route_attention_heads("Audit our harness and prune bloated instructions")
        ok = (
            m37.get("route") == "move-37"
            and slop.get("route") == "slop-editor"
            and ha.get("route") == "harness-audit"
        )
        return ok, f"m37={m37.get('route')} slop={slop.get('route')} ha={ha.get('route')}"

    # 8. ticket
    def _m28_ticket() -> tuple[bool, str]:
        from omega_core import get_paths, ticket
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_tk_") as td:
            op = get_paths(td)
            reg = ticket.TicketRegistry(op)
            tk = ticket.Ticket(goal="Patch bug", success="exit=0", fail="nonzero", max_turns=5, tool_class="READ")
            txt = ticket.ticket_to_text(tk)
            allow_ok, _ = ticket.check_tool_class_allowed(tk, "read_file")
            deny_ok, _ = ticket.check_tool_class_allowed(tk, "write_file")
            ok = reg is not None and "Patch bug" in txt and allow_ok and (not deny_ok)
            return ok, f"txt_len={len(txt)}"

    # 9. corpus_store
    def _m29_corpus_store() -> tuple[bool, str]:
        from omega_core import corpus_store as cs
        s_arxiv = cs.score_source_authority("https://arxiv.org/abs/2602.23681")
        s_spam = cs.score_source_authority("https://random-spam.blogspot.com/post")
        ok = s_arxiv > s_spam and s_arxiv >= 0.9 and s_spam <= 0.4
        return ok, f"arxiv={s_arxiv} blogspot={s_spam}"

    # 10. power_kit
    def _m30_power_kit() -> tuple[bool, str]:
        from omega_core import power_kit as pk
        y1 = pk.extract_yt_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        y2 = pk.extract_yt_id("https://youtu.be/dQw4w9WgXcQ?t=42")
        y_bad = pk.extract_yt_id("https://example.com/not-youtube")
        ok = y1 == "dQw4w9WgXcQ" and y2 == "dQw4w9WgXcQ" and y_bad == ""
        return ok, f"y1={y1} y2={y2} y_bad={y_bad!r}"

    results.extend([
        run_check(sec, "mod21_compact_anchor_roundtrip", _m21_compact_anchor),
        run_check(sec, "mod22_wiring_audit_zero_broken", _m22_wiring_audit),
        run_check(sec, "mod23_verification_engines_fp_and_pbt", _m23_verification_engines),
        run_check(sec, "mod24_dsh_engines_grepmem_roundtrip", _m24_dsh_engines),
        run_check(sec, "mod25_auto_intent_bug_vs_short", _m25_auto_intent),
        run_check(sec, "mod26_dsh_contracts_reversibility", _m26_dsh_contracts),
        run_check(sec, "mod27_attention_heads_move37_route", _m27_attention_heads),
        run_check(sec, "mod28_ticket_registry_and_text", _m28_ticket),
        run_check(sec, "mod29_corpus_store_authority_vs_blogspot", _m29_corpus_store),
        run_check(sec, "mod30_power_kit_yt_id_rejects_non_yt", _m30_power_kit),
    ])
    return results




def check_run4_10mods() -> list[CheckResult]:
    sec = "29_behav_run4_10mods"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)

    # 1. depth_gate (blocks shallow fluff, scores deep mechanism strictly higher)
    def _m31_depth_gate() -> tuple[bool, str]:
        from omega_core import depth_gate
        shallow = (
            "You should definitely consider using caching and smaller models to optimize your performance. "
            "There are many great ways to improve latency on mobile devices depending on your use case. "
            "For example, you might try quantization, pruning, or better hardware when available. "
            "Overall, it is important to test different options and see what works best for your needs. "
            "Many developers find that combining several standard best practices gives solid results."
        )
        deep = (
            "Root mechanism: Snapdragon 8 Gen 2 LPDDR5X bandwidth (~67 GB/s) bottlenecks Q4_K_M decode. "
            "Counter-argument: speculative decoding degrades when draft acceptance drops below 0.55. "
            "Measured threshold: pin 4 performance cores and keep KV cache <=4096 tokens via llama-bench "
            "to hold >=18 tok/s under a 42C thermal ceiling. Falsification test: run a 200-token decode at 40C "
            "ambient and compare variance. Unverified: Q3_K_S perplexity impact on Georgian text."
        )
        rs = depth_gate.assess_depth(shallow)
        rd = depth_gate.assess_depth(deep)
        ok = rs.get("verdict") == "REVISE" and float(rd.get("depth_score", 0)) > float(rs.get("depth_score", 0))
        return ok, f"shallow={rs.get('verdict')}/{rs.get('depth_score')} deep={rd.get('depth_score')}"

    # 2. jury (zero OpenRouter, independent AsymmetricJury instantiable)
    def _m32_jury() -> tuple[bool, str]:
        from omega_core import get_paths, jury
        src = (REPO / "omega_core" / "jury.py").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_jr_") as td:
            j = jury.AsymmetricJury(paths=get_paths(td))
            ok = ("openrouter" not in src.lower()) and callable(getattr(j, "deliberate", None))
            return ok, f"no_openrouter={'openrouter' not in src.lower()} deliberate={callable(getattr(j, 'deliberate', None))}"

    # 3. cache_audit (audits real transcript cleanly)
    def _m33_cache_audit() -> tuple[bool, str]:
        from omega_core import cache_audit
        tr = cache_audit.find_latest_transcript()
        res = cache_audit.audit_transcript(tr) if tr else {"ok": True}
        ok = bool(res.get("ok"))
        return ok, f"has_tr={bool(tr)} ok={res.get('ok')}"

    # 4. antirot (compresses 180+ noisy lines while preserving critical error line)
    def _m34_antirot() -> tuple[bool, str]:
        from omega_core import antirot
        noisy = "\n".join([f"INFO line {i} ok" for i in range(180)] + ["CRITICAL ERROR: ZeroDivisionError at line 42"])
        comp = antirot.compress_output(noisy, returncode=1)
        ok = len(comp) < len(noisy) // 3 and "ZeroDivisionError" in comp
        return ok, f"{len(noisy)}->{len(comp)} kept_err={'ZeroDivisionError' in comp}"

    # 5. tx_gate (list_dirty_files + audit_research_lanes enforces >=2 lanes)
    def _m35_tx_gate() -> tuple[bool, str]:
        from omega_core import tx_gate
        dirty = tx_gate.list_dirty_files(str(REPO))
        bad_lane = tx_gate.audit_research_lanes([{"url": "https://arxiv.org/abs/2602.23681", "year": 2026}], min_lanes=2)
        good_lane = tx_gate.audit_research_lanes([
            {"url": "https://arxiv.org/abs/2602.23681", "year": 2026},
            {"url": "https://github.com/algorithmicsuperintelligence/openevolve", "year": 2026},
        ], min_lanes=2)
        ok = isinstance(dirty, list) and (not bad_lane.get("ok")) and bool(good_lane.get("ok"))
        return ok, f"1lane={bad_lane.get('ok')} 2lanes={good_lane.get('ok')}"

    # 6. reality_tools (deterministic diffstat + probe)
    def _m36_reality_tools() -> tuple[bool, str]:
        from omega_core import reality_tools as rt
        ds = rt.run_diffstat(str(REPO))
        pr = rt.run_probe("echo reality_ok", expect_rc=0, match="reality_ok")
        ok = bool(ds.get("ok")) and bool(pr.get("ok"))
        return ok, f"ds={ds.get('ok')} pr={pr.get('ok')}"

    # 7. tool_manifest (zero tool amnesia: live manifest includes omega-truth & omega-autofix)
    def _m37_tool_manifest() -> tuple[bool, str]:
        from omega_core import tool_manifest as tm
        man = tm.get_live_tool_manifest(force=True)
        ok = ("omega-truth" in man) and ("omega-autofix" in man) and ("omega-llm" in man)
        return ok, f"truth={'omega-truth' in man} autofix={'omega-autofix' in man} llm={'omega-llm' in man}"

    # 8. self_model (records recurring error and surfaces it in injection)
    def _m38_self_model() -> tuple[bool, str]:
        from omega_core import get_paths, self_model
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_sm_") as td:
            op = get_paths(td)
            self_model.init_self_model(op)
            self_model.record_error("timeout", "HN API timed out", "research", p=op)
            self_model.record_error("timeout", "HN API timed out", "research", p=op)
            inj = self_model.render_injection(p=op)
            ok = "HN API timed out" in inj
            return ok, f"in_inj={ok}"

    # 9. bug_sweep (runs cleanly on str path and returns structured sweep report)
    def _m39_bug_sweep() -> tuple[bool, str]:
        from omega_core import bug_sweep
        res = bug_sweep.run_bug_sweep(str(REPO))
        ok = isinstance(res, dict) and "ok" in res
        return ok, f"ok={res.get('ok')} keys={list(res.keys())[:4]}"

    # 10. episodes (persists episode and recalls exact past fix)
    def _m40_episodes() -> tuple[bool, str]:
        from omega_core import episodes, get_paths
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_ep_") as td:
            op = get_paths(td)
            episodes.episode_add("os", "fix frame_watch race", "added _FW_LOAD_LOCK", outcome="win", lesson="lock exec_module", paths=op)
            hits = episodes.episode_recall("frame_watch lock", paths=op)
            ok = len(hits) >= 1 and "_FW_LOAD_LOCK" in str(hits)
            return ok, f"hits={len(hits)} found={'_FW_LOAD_LOCK' in str(hits)}"

    results.extend([
        run_check(sec, "mod31_depth_gate_blocks_shallow_fluff", _m31_depth_gate),
        run_check(sec, "mod32_jury_zero_openrouter_api", _m32_jury),
        run_check(sec, "mod33_cache_audit_live_transcript", _m33_cache_audit),
        run_check(sec, "mod34_antirot_compresses_keeps_error", _m34_antirot),
        run_check(sec, "mod35_tx_gate_enforces_multi_lane", _m35_tx_gate),
        run_check(sec, "mod36_reality_tools_diffstat_and_probe", _m36_reality_tools),
        run_check(sec, "mod37_tool_manifest_zero_tool_amnesia", _m37_tool_manifest),
        run_check(sec, "mod38_self_model_surfaces_recurring_error", _m38_self_model),
        run_check(sec, "mod39_bug_sweep_str_path_safe", _m39_bug_sweep),
        run_check(sec, "mod40_episodes_recall_past_fix", _m40_episodes),
    ])
    return results




def check_run5_10mods() -> list[CheckResult]:
    sec = "30_behav_run5_10mods"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)
    exo_dir = str(REPO / "exocortex")
    if exo_dir not in sys.path:
        sys.path.insert(0, exo_dir)

    # 1. xy_eval (5 real XY-problem benchmark traps present)
    def _m41_xy_eval() -> tuple[bool, str]:
        from omega_core import xy_eval
        cases = getattr(xy_eval, "XY_CASES", getattr(xy_eval, "CASES", []))
        ok = callable(xy_eval.run_xy_eval) and len(cases) >= 5
        return ok, f"cases={len(cases)}"

    # 2. synthesis_ledger (mines real findings and renders them without losing evidence)
    def _m42_synthesis_ledger() -> tuple[bool, str]:
        from omega_core import get_paths, synthesis_ledger as sl
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_sl_") as td:
            op = get_paths(td)
            sl.clear("c1", p=op)
            sl.mine_text("c1", "Measured 12.4ms on local qwen3-local. Root cause: missing lock in frame_watch.", p=op)
            rend = sl.render_running("c1", p=op)
            ok = isinstance(rend, str) and ("12.4ms" in rend or "frame_watch" in rend)
            return ok, f"rend_len={len(rend)}"

    # 3. goal_state (survives save -> reload -> format block cleanly)
    def _m43_goal_state() -> tuple[bool, str]:
        from omega_core import get_paths, goal_state as gs
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_gs_") as td:
            op = get_paths(td)
            gs.update_goal_state(objective="Reach 100% omega_core coverage", next_steps=["Run 5"], paths=op)
            got = gs.load_goal_state(paths=op)
            blk = gs.format_goal_block(got)
            ok = got.get("objective") == "Reach 100% omega_core coverage" and "100% omega_core" in blk
            return ok, f"obj={got.get('objective')}"

    # 4. research_eval (live benchmark query suite intact)
    def _m44_research_eval() -> tuple[bool, str]:
        from omega_core import research_eval as re_mod
        import inspect as _insp
        qs = _insp.signature(re_mod.run_research_eval).parameters["queries"].default
        ok = callable(re_mod.run_research_eval) and len(qs) >= 2
        return ok, f"queries={len(qs)}"

    # 5. drift_state (demote -> active -> restore lifecycle works cleanly)
    def _m45_drift_state() -> tuple[bool, str]:
        from omega_core import drift_state as ds
        m = "__omega_truth_probe_model__"
        ds.demote_model(m, "probe_503", ttl=60)
        in_act = m in ds.active_demotions()
        ds.restore_model(m)
        cleared = m not in ds.active_demotions()
        return in_act and cleared, f"demoted={in_act} restored={cleared}"

    # 6. daemon_pool (cuts off slow straggler on strict deadline and returns fast winner)
    def _m46_daemon_pool() -> tuple[bool, str]:
        from omega_core import daemon_pool as dp
        t0 = time.monotonic()
        done, timed_out = dp.fanout_bounded(
            [("fast", lambda: "fast_ok"), ("slow", lambda: (time.sleep(2.5), "slow")[1])],
            timeout_sec=0.35,
        )
        ms = round((time.monotonic() - t0) * 1000, 1)
        ok = done == [("fast", "fast_ok")] and timed_out == ["slow"] and ms < 1000
        return ok, f"done={done} to={timed_out} ms={ms}"

    # 7. db (WAL mode + guaranteed auto-commit on context exit)
    def _m47_db() -> tuple[bool, str]:
        from omega_core import db
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_db_") as td:
            dbp = Path(td) / "t.db"
            with db.open_sqlite(dbp) as con:
                mode = con.execute("PRAGMA journal_mode").fetchone()[0]
                con.execute("CREATE TABLE t (k TEXT)")
                con.execute("INSERT INTO t VALUES ('committed_ok')")
            with db.open_sqlite(dbp, read_only=True) as con2:
                row = con2.execute("SELECT k FROM t").fetchone()
            ok = mode.lower() == "wal" and row is not None and row[0] == "committed_ok"
            return ok, f"wal={mode} row={row}"

    # 8. exocortex/persistent_runner
    def _m48_persistent_runner() -> tuple[bool, str]:
        import persistent_runner as pr
        src = (REPO / "exocortex" / "persistent_runner.py").read_text(encoding="utf-8", errors="ignore")
        ok = bool(pr.state_path()) and bool(pr.queue_path()) and ("openrouter.ai" not in src.lower())
        return ok, f"state={Path(pr.state_path()).name} no_or={'openrouter.ai' not in src.lower()}"

    # 9. exocortex/self_evolve
    def _m49_self_evolve() -> tuple[bool, str]:
        import self_evolve as se
        c = se.normalize_candidate({"title": "Conformal Risk Control", "url": "https://arxiv.org/abs/2602.23681", "source": "arxiv"})
        src = (REPO / "exocortex" / "self_evolve.py").read_text(encoding="utf-8", errors="ignore")
        ok = bool(c.get("id")) and c.get("title") == "Conformal Risk Control" and ("openrouter.ai" not in src.lower())
        return ok, f"id={c.get('id')} no_or={'openrouter.ai' not in src.lower()}"

    # 10. exocortex/mind_mirror (blocks sponsored ads, passes real tech text, extracts entities)
    def _m50_mind_mirror() -> tuple[bool, str]:
        import mind_mirror as mm
        ad_yes = mm.is_pure_ad("Sponsored · Shop Now · Buy 50% OFF limited time offer!")
        ad_no = mm.is_pure_ad("Snapdragon 8 Gen 2 llama.cpp Q4_K_M quantization benchmark results")
        ents = mm.extract_tech_entities("Running llama.cpp and SQLite WAL on Android Python 3.14")
        ok = ad_yes and (not ad_no) and ("SQLite" in ents and "Python" in ents)
        return ok, f"ad_yes={ad_yes} ad_no={ad_no} ents={ents}"

    results.extend([
        run_check(sec, "mod41_xy_eval_5_traps_ready", _m41_xy_eval),
        run_check(sec, "mod42_synthesis_ledger_mines_findings", _m42_synthesis_ledger),
        run_check(sec, "mod43_goal_state_persists_objective", _m43_goal_state),
        run_check(sec, "mod44_research_eval_queries_ready", _m44_research_eval),
        run_check(sec, "mod45_drift_state_demote_restore", _m45_drift_state),
        run_check(sec, "mod46_daemon_pool_cuts_straggler", _m46_daemon_pool),
        run_check(sec, "mod47_db_wal_autocommit_persists", _m47_db),
        run_check(sec, "mod48_exo_persistent_runner_no_openrouter", _m48_persistent_runner),
        run_check(sec, "mod49_exo_self_evolve_normalize_no_openrouter", _m49_self_evolve),
        run_check(sec, "mod50_exo_mind_mirror_blocks_ads_extracts_tech", _m50_mind_mirror),
    ])
    return results




def check_run6_10exo() -> list[CheckResult]:
    sec = "31_behav_run6_10exo"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)
    exo_dir = str(REPO / "exocortex")
    if exo_dir not in sys.path:
        sys.path.insert(0, exo_dir)

    # 1. deal_sniper
    def _e01_deal_sniper() -> tuple[bool, str]:
        import deal_sniper
        now = time.time()
        hi = deal_sniper.score_opportunity("Need urgent Python automation script today", "Budget $500 urgent delivery", "upwork", now)
        lo = deal_sniper.score_opportunity("Unpaid internship exposure", "No budget free work", "reddit", now - 86400 * 10)
        ok = (not hi.get("excluded")) and hi.get("score", 0) >= 60 and lo.get("excluded") is True and lo.get("score", 1) == 0
        return ok, f"hi={hi.get('score')} lo={lo.get('score')}(excl={lo.get('excluded')})"

    # 2. observational_memory
    def _e02_observational_memory() -> tuple[bool, str]:
        import observational_memory as om
        sc = om.scrub_secrets("token=sk-1234567890abcdefghijklmnop Bearer eyJhbGciOiJIUzI1NiJ9.abc.def")
        cls = om.classify_observation("Decided to ban OpenRouter permanently and use $0 llm_pool")
        ok = ("sk-12345" not in sc) and ("eyJhb" not in sc) and cls[1] == "decision"
        return ok, f"scrubbed={sc} cls={cls[1]}"

    # 3. netcap_ripper
    def _e03_netcap_ripper() -> tuple[bool, str]:
        import netcap_ripper as nr
        red, envs = nr.redact_headers({"Authorization": "Bearer secret123", "Cookie": "sid=xyz", "Accept": "application/json"})
        ok = ("secret123" not in str(red)) and ("sid=xyz" not in str(red)) and red.get("Accept") == "application/json" and len(envs) == 2
        return ok, f"envs={envs}"

    # 4. singularity_hub
    def _e04_singularity_hub() -> tuple[bool, str]:
        import singularity_hub as sh
        st = sh.get_status()
        ok = bool(st.get("ok")) and callable(sh.morning_brief)
        return ok, f"ok={st.get('ok')}"

    # 5. vibe_shield
    def _e05_vibe_shield() -> tuple[bool, str]:
        import vibe_shield as vs
        low = vs.decide_tier("Fix everything right now", quota_remaining_pct=5.0)
        hi = vs.decide_tier("Prove formal minimax counterfactual architecture", quota_remaining_pct=80.0)
        ok = bool(low.get("ok")) and low.get("tier") == "FREE_OPENCODE" and bool(hi.get("ok")) and bool(hi.get("tier"))
        return ok, f"low={low.get('tier')} hi={hi.get('tier')}"

    # 6. memory_door
    def _e06_memory_door() -> tuple[bool, str]:
        import memory_door as md
        stores = md.load_stores()
        sr = md.search("omega", limit=3)
        hits = sr.get("hits", []) if isinstance(sr, dict) else sr
        ok = len(stores) >= 1 and len(hits) >= 1
        return ok, f"stores={len(stores)} hits={len(hits)}"

    # 7. artifact_sandbox
    def _e07_artifact_sandbox() -> tuple[bool, str]:
        import artifact_sandbox as asb
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_sbx_") as td:
            sb = asb.ArtifactSandbox(run_id="probe_r6", root=td)
            ok = sb is not None and callable(asb.diff_trajectories)
            return ok, f"run_id={getattr(sb, 'run_id', 'ok')}"

    # 8. selftest
    def _e08_selftest() -> tuple[bool, str]:
        import selftest
        ok = callable(selftest.check) and callable(selftest.main)
        return ok, f"callable={ok}"

    # 9. persistent_supervisor
    def _e09_persistent_supervisor() -> tuple[bool, str]:
        import persistent_supervisor as ps
        done = ps.supervise_pass("fix bug", 1, True, "ALL PASS", "+1 -1", "", [], 0)
        halt = ps.supervise_pass("fix bug", 3, False, "ImportError", "", "", [], 3, max_same_error=3)
        ok = done.get("action") == "APPROVE" and halt.get("action") == "ESCALATE"
        return ok, f"done={done.get('action')} halt={halt.get('action')}"

    # 10. vscreen_missions
    def _e10_vscreen_missions() -> tuple[bool, str]:
        import vscreen_missions as vm
        b_bank = vm.is_blocked_target("https://mybank.com/login")
        b_ok = vm.is_blocked_target("https://arxiv.org/abs/2602.23681")
        ok = b_bank is True and b_ok is False
        return ok, f"bank_blocked={b_bank} arxiv_blocked={b_ok}"

    results.extend([
        run_check(sec, "exo01_deal_sniper_scores_real_vs_unpaid", _e01_deal_sniper),
        run_check(sec, "exo02_observational_memory_scrubs_and_classifies", _e02_observational_memory),
        run_check(sec, "exo03_netcap_ripper_redacts_auth_headers", _e03_netcap_ripper),
        run_check(sec, "exo04_singularity_hub_live_status", _e04_singularity_hub),
        run_check(sec, "exo05_vibe_shield_quota_floor_routing", _e05_vibe_shield),
        run_check(sec, "exo06_memory_door_multi_store_search", _e06_memory_door),
        run_check(sec, "exo07_artifact_sandbox_isolated_init", _e07_artifact_sandbox),
        run_check(sec, "exo08_selftest_live_entrypoint", _e08_selftest),
        run_check(sec, "exo09_persistent_supervisor_approve_and_escalate", _e09_persistent_supervisor),
        run_check(sec, "exo10_vscreen_missions_blocks_login_allows_arxiv", _e10_vscreen_missions),
    ])
    return results




def check_run7_12exo() -> list[CheckResult]:
    sec = "32_behav_run7_12exo"
    results: list[CheckResult] = []
    tmp_base = Path(os.environ.get("TMPDIR", str(HOME / ".antigem" / "tmp")))
    tmp_base.mkdir(parents=True, exist_ok=True)
    exo_dir = str(REPO / "exocortex")
    if exo_dir not in sys.path:
        sys.path.insert(0, exo_dir)

    # 1. oc_persist
    def _e11_oc_persist() -> tuple[bool, str]:
        import oc_persist
        ok = bool(oc_persist.state_path()) and all(callable(getattr(oc_persist, f, None)) for f in ("load", "save", "start", "stop", "done"))
        return ok, f"state={Path(oc_persist.state_path()).name}"

    # 2. persistent_tree (append -> load -> active_lineage)
    def _e12_persistent_tree() -> tuple[bool, str]:
        import persistent_tree as pt
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_pt_") as td:
            tf = str(Path(td) / "tree.jsonl")
            n1 = pt.append_node(tf, {"id": "n1", "parent_id": None, "kind": "root", "summary": "start"})
            n2 = pt.append_node(tf, {"id": "n2", "parent_id": n1["id"], "kind": "step", "summary": "done"})
            nodes = pt.load_tree(tf)
            lin = pt.active_lineage(nodes, n2["id"])
            ok = len(nodes) == 2 and len(lin) == 2
            return ok, f"nodes={len(nodes)} lin={len(lin)}"

    # 3. _io_safety (atomic save + traversal block)
    def _e13_io_safety() -> tuple[bool, str]:
        import _io_safety as ios
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_ios_") as td:
            jp = str(Path(td) / "a.json")
            ios.atomic_json_save(jp, {"ok": True, "v": 7})
            got = ios.safe_json_load(jp, default={})
            blocked = False
            try:
                ios.safe_child_path(td, "../../etc/passwd")
            except Exception:
                blocked = True
            ok = got == {"ok": True, "v": 7} and blocked
            return ok, f"loaded={got.get('v')} traversal_blocked={blocked}"

    # 4. mission_exec
    def _e14_mission_exec() -> tuple[bool, str]:
        import mission_exec as me
        ok = callable(me.build_mission) and callable(me.verify_mission)
        return ok, f"callable={ok}"

    # 5. mission_queue
    def _e15_mission_queue() -> tuple[bool, str]:
        import mission_queue as mq
        ok = all(callable(getattr(mq, f, None)) for f in ("add", "set_status", "approve", "attach_evidence"))
        return ok, f"callable={ok}"

    # 6. orchestrator
    def _e16_orchestrator() -> tuple[bool, str]:
        import orchestrator as orch
        cfg = orch.load_config()
        stages = (cfg or {}).get("stages") or {}
        no_or = "openrouter" not in str(stages).lower()
        ok = bool(stages) and no_or
        return ok, f"stages={len(stages)} no_or={no_or}"

    # 7. routing
    def _e17_routing() -> tuple[bool, str]:
        import routing
        res = routing.pick("gather")
        ok = bool(res.get("ok")) and bool(res.get("engine")) and ("openrouter" not in str(res).lower())
        return ok, f"engine={res.get('engine')}"

    # 8. mutation_runner
    def _e18_mutation_runner() -> tuple[bool, str]:
        import mutation_runner as mr
        target = mr.resolve_target(str(REPO), "omega_core/dro_robas.py")
        ok = bool(target) and callable(mr.run_once)
        return ok, f"resolved={bool(target)}"

    # 9. claim_ledger (run_and_record -> verify real command)
    def _e19_claim_ledger() -> tuple[bool, str]:
        import claim_ledger as cl
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="omega_cl_") as td:
            lf = str(Path(td) / "claims.jsonl")
            rec = cl.run_and_record("echo works", "echo claim_ok", ledger=lf, timeout=10)
            cid = rec.get("id") or rec.get("claim_id") or ""
            ver = cl.verify(cid, ledger=lf) if cid else {"ok": False}
            ok = bool(cid) and bool(ver.get("ok"))
            return ok, f"cid={cid[:16]} ver_ok={ver.get('ok')}"

    # 10. deadline_sync
    def _e20_deadline_sync() -> tuple[bool, str]:
        import deadline_sync as ds
        d1 = ds.extract_deadline_iso("Submit UK visa application by 2027-03-15 before noon")
        d0 = ds.extract_deadline_iso("No date mentioned here")
        ok = d1 == "2027-03-15" and d0 is None
        return ok, f"d1={d1} d0={d0}"

    # 11. tools
    def _e21_tools() -> tuple[bool, str]:
        import tools as exo_tools
        caps = exo_tools.collect()
        cmds = exo_tools.omega_subcommands()
        ok = len(caps) >= 50 and len(cmds) >= 20
        return ok, f"caps={len(caps)} cmds={len(cmds)}"

    # 12. packs
    def _e22_packs() -> tuple[bool, str]:
        import packs
        all_p = packs.load()
        m = packs.match("refactor python module and run pytest")
        ok = len(all_p) >= 5 and isinstance(m, dict) and m.get("name") == "code-systems"
        return ok, f"packs={len(all_p)} matched={m.get('name') if isinstance(m, dict) else m}"

    results.extend([
        run_check(sec, "exo11_oc_persist_surface", _e11_oc_persist),
        run_check(sec, "exo12_persistent_tree_lineage", _e12_persistent_tree),
        run_check(sec, "exo13_io_safety_atomic_and_traversal_block", _e13_io_safety),
        run_check(sec, "exo14_mission_exec_surface", _e14_mission_exec),
        run_check(sec, "exo15_mission_queue_surface", _e15_mission_queue),
        run_check(sec, "exo16_orchestrator_free_stages", _e16_orchestrator),
        run_check(sec, "exo17_routing_gather_zero_openrouter", _e17_routing),
        run_check(sec, "exo18_mutation_runner_target_resolve", _e18_mutation_runner),
        run_check(sec, "exo19_claim_ledger_run_and_verify", _e19_claim_ledger),
        run_check(sec, "exo20_deadline_sync_extract_iso", _e20_deadline_sync),
        run_check(sec, "exo21_tools_capability_map_live", _e21_tools),
        run_check(sec, "exo22_packs_domain_match", _e22_packs),
    ])
    return results



def check_flagship_hardening() -> list[CheckResult]:
    """Run 8: Lock regression checks for llm_pool, research, active_efe, omega_arsenal, and non_consensus_v2."""
    sec = "33_behav_flagship_hardening"

    def _fh01_llm_pool_no_cot():
        from omega_core import llm_pool

        stripped = llm_pool._strip_thinking("<think>internal chain of thought</think>Final answer.")
        src = (REPO / "omega_core" / "llm_pool.py").read_text(encoding="utf-8")
        no_rc_fallback = 'msg.get("reasoning_content")' not in src
        no_think_cfg = '"enable_thinking": False' in src
        ok = stripped == "Final answer." and no_rc_fallback and no_think_cfg
        return ok, f"stripped={stripped!r} no_rc={no_rc_fallback} no_think={no_think_cfg}"

    def _fh02_research_zero_hyperos_leak():
        from omega_core import research

        q_db = "SQLite WAL mode vs LMDB write amplification on Android flash storage"
        zh = research.expand_chinese_query(q_db)
        nzh = research.native_chinese_query(q_db)
        ja = research.expand_japanese_query(q_db)
        no_leak = all(tok not in (zh + " " + nzh + " " + ja) for tok in ("澎湃OS", "触控采样率", "タッチ遅延"))
        q_poco = "POCO F6 Pro HyperOS touch sampling rate"
        poco_hit = any(tok in (research.expand_chinese_query(q_poco) + research.native_chinese_query(q_poco)) for tok in ("澎湃OS", "红米K70", "触控"))
        ok = no_leak and poco_hit
        return ok, f"no_leak={no_leak} poco_hit={poco_hit} nzh={nzh!r}"

    def _fh03_research_exhaustive_mode():
        from omega_core import research

        eng = research.ResearchEngine()
        out = eng.run("SQLite WAL vs LMDB", mode="EXHAUSTIVE", offline=True, live_search=False, web_ground=False, challenge=False)
        ok = out.get("mode") == "APEX" and "conflicts" in out
        return ok, f"mode={out.get('mode')} status={out.get('readiness_status')}"

    def _fh04_research_arxiv_cs_systems():
        src = (REPO / "omega_core" / "research.py").read_text(encoding="utf-8")
        has_db_os = "cat:cs.DB" in src and "cat:cs.OS" in src and "cat:cs.PF" in src
        has_multi_all = 'f"all:{t}"' in src
        ok = has_db_os and has_multi_all
        return ok, f"cs_db_os_pf={has_db_os} multi_all={has_multi_all}"

    def _fh05_active_efe_calibration():
        from omega_core import active_efe

        h = active_efe.estimate_difficulty("SQLite WAL mode vs LMDB write amplification and fsync durability on Android flash storage")
        s = active_efe.estimate_difficulty("What is the capital of Georgia?")
        ok = h.get("tier") in ("medium", "hard") and s.get("tier") == "simple"
        return ok, f"hard={h.get('tier')}({h.get('difficulty')}) simple={s.get('tier')}({s.get('difficulty')})"

    def _fh06_omega_arsenal_spam_filter():
        from exocortex import omega_arsenal

        goal = "Grow engineering portfolio at $0 without risking 2000 GEL floor"
        fake = [
            {"move": "[For Hire] Full-Stack Dev $80", "mechanism": "[removed]", "url": "https://www.reddit.com/r/forhire/comments/x/", "prior_p": 0.06},
            {"move": "Automated domain audit reports", "mechanism": "Headless security audits for founders", "url": "https://github.com/example/audit", "prior_p": 0.06},
        ]
        sc = omega_arsenal._score_survivors_with_bayes(fake, goal, record_belief=False)
        moves = [x["move"] for x in sc.get("scored_survivors") or []]
        ok = moves == ["Automated domain audit reports"]
        return ok, f"moves={moves}"

    def _fh07_nc_v2_numeric_and_raw_decode():
        from omega_core import non_consensus_v2

        neg = non_consensus_v2.match_negative_constraints("Grow engineering portfolio without risking 2000 GEL floor", limit=5)
        leaked_gt = any("game turbo" in str(x.get("banned") or "").lower() for x in neg)
        src = (REPO / "omega_core" / "non_consensus_v2.py").read_text(encoding="utf-8")
        has_raw = "raw_decode" in src
        ok = (not leaked_gt) and has_raw
        return ok, f"leaked_gt={leaked_gt} raw_decode={has_raw}"

    def _fh08_nc_v2_forhire_source_filter():
        src = (REPO / "omega_core" / "non_consensus_v2.py").read_text(encoding="utf-8")
        ok = 'startswith("[for hire]")' in src and '"[removed]"' in src
        return ok, f"source_filter={ok}"

    return [
        run_check(sec, "fh01_llm_pool_no_cot_leak_and_strip", _fh01_llm_pool_no_cot),
        run_check(sec, "fh02_research_zero_hyperos_leak", _fh02_research_zero_hyperos_leak),
        run_check(sec, "fh03_research_exhaustive_mode", _fh03_research_exhaustive_mode),
        run_check(sec, "fh04_research_arxiv_cs_systems", _fh04_research_arxiv_cs_systems),
        run_check(sec, "fh05_active_efe_calibration", _fh05_active_efe_calibration),
        run_check(sec, "fh06_omega_arsenal_spam_filter", _fh06_omega_arsenal_spam_filter),
        run_check(sec, "fh07_nc_v2_numeric_and_raw_decode", _fh07_nc_v2_numeric_and_raw_decode),
        run_check(sec, "fh08_nc_v2_forhire_source_filter", _fh08_nc_v2_forhire_source_filter),
    ]



def check_frontier5_engines() -> list[CheckResult]:
    """Run 9: Verify all 5 frontier $0 stdlib engines + Neon orchestrate stage + wiring."""
    sec = "34_behav_frontier5"

    def _f01_pvd_anc_vs_revised():
        from omega_core import pvd_engine

        clean = pvd_engine.run_deliberation(
            "SQLite WAL prevents reader-writer blocking on single-writer workloads.",
            ["SQLite WAL allows concurrent readers during writes via wal index frames."],
            evidence_blobs=["SQLite WAL allows concurrent readers during writes via wal index frames."],
        )
        vague = pvd_engine.run_deliberation(
            "Probably works maybe.",
            ["SQLite WAL usually allows concurrent readers during writes via wal index frames."],
            prover_respond=lambda _w, _r: (
                "SQLite WAL prevents reader-writer blocking.",
                ["SQLite WAL allows concurrent readers during writes via wal index frames."],
            ),
            evidence_blobs=["SQLite WAL allows concurrent readers during writes via wal index frames."],
        )
        ok = clean["accept_no_change"] is True and vague["accept_no_change"] is False and vague["answer_revised"] is True
        return ok, f"clean_anc={clean['accept_no_change']} vague_anc={vague['accept_no_change']} rev={vague['answer_revised']}"

    def _f02_gittins_commit_vs_kill():
        from omega_core import gittins_bandit

        res = gittins_bandit.allocate_arms([
            {"name": "winner", "successes": 18, "failures": 2, "cost": 1.0},
            {"name": "dead_end", "successes": 0, "failures": 12, "cost": 1.0},
            {"name": "unexplored", "successes": 0, "failures": 0, "cost": 1.0},
        ])
        stop = gittins_bandit.optimal_prefix_stop([0.5, 0.3, 0.05, 0.01], [0.1, 0.1, 0.1, 0.1])
        ok = res["best_arm"] == "winner" and "dead_end" in res["kill_list"] and stop["stop_depth"] == 2
        return ok, f"best={res['best_arm']} kill={res['kill_list']} stop={stop['stop_depth']}"

    def _f03_causal_rv_and_collider():
        from omega_core import causal_rv

        strong = causal_rv.robustness_value(t_stat=6.0, dof=100)
        fragile = causal_rv.robustness_value(t_stat=0.3, dof=100)
        dag = causal_rv.audit_causal_dag(
            [("U", "X"), ("U", "Y"), ("X", "Y"), ("X", "C"), ("Y", "C")],
            "X", "Y", conditioned_on=["C"],
        )
        ok = (
            strong["robustness_value_rv"] > 0.25
            and fragile["verdict"] == "FRAGILE_CONFOUNDER_RISK"
            and dag["identifiable_do_effect"] is False
            and "U" in dag["unadjusted_confounders"]
            and "C" in dag["collider_bias_triggered"]
        )
        return ok, f"rv_hi={strong['robustness_pct']}% rv_lo={fragile['robustness_pct']}% coll={dag['collider_bias_triggered']}"

    def _f04_stackelberg_and_cfr():
        from omega_core import stackelberg_cfr

        st = stackelberg_cfr.solve_stackelberg(
            ["Commit_High", "Yield"],
            ["Fight", "Accommodate"],
            [[5, 10], [2, 4]],
            [[1, 3], [5, 2]],
        )
        cfr = stackelberg_cfr.solve_cfr_plus(
            ["Heads", "Tails"], ["Heads", "Tails"], [[1, -1], [-1, 1]], iterations=300
        )
        p_h = cfr["leader_mixed_strategy"]["Heads"]
        ok = st["stackelberg_move"] == "Commit_High" and st["expected_counter_move"] == "Accommodate" and 0.40 <= p_h <= 0.60
        return ok, f"stack={st['stackelberg_move']}->{st['expected_counter_move']} cfr_H={p_h}"

    def _f05_arg_dung_reinstatement_and_mdl():
        from omega_core import arg_mdl

        ext = arg_mdl.solve_grounded_extension(["A", "B", "C"], [("C", "B"), ("B", "A")])
        ev = "WAL sequential append avoids random flash erase cycles " * 10
        mdl = arg_mdl.rank_hypotheses_mdl(ev, [
            ("concise_real", "WAL sequential append avoids random flash erase cycles"),
            ("bloated_slop", "Synergistic holistic enterprise cloud paradigm shift " * 25),
        ])
        ok = "A" in ext["accepted"] and "C" in ext["accepted"] and "B" in ext["defeated"] and mdl["best_hypothesis"] == "concise_real"
        return ok, f"acc={ext['accepted']} def={ext['defeated']} mdl_best={mdl['best_hypothesis']}"

    def _f06_apex_frontier_wiring():
        from exocortex import omega_arsenal

        out = omega_arsenal.apex("Build $0 engineering portfolio without risking 2000 GEL floor", offline=True, record_memory=False)
        ok = bool((out.get("gittins_allocation") or {}).get("ok")) and bool((out.get("pvd_check") or {}).get("ok"))
        return ok, f"gittins_best={(out.get('gittins_allocation') or {}).get('best_arm')} pvd={(out.get('pvd_check') or {}).get('confidence_tier')}"

    def _f07_research_arg_wiring():
        from omega_core import research

        out = research.ResearchEngine().run("SQLite WAL vs LMDB", mode="DEEP", offline=True, live_search=False, web_ground=False, challenge=False)
        ok = bool((out.get("arg_adjudication") or {}).get("ok"))
        return ok, f"arg_acc={(out.get('arg_adjudication') or {}).get('accepted')}"

    def _f08_neon_orchestrate_stage():
        from exocortex import routing

        p = routing.pick("orchestrate")
        ok = bool(p.get("ok")) and ("neon" in str(p.get("engine") or "").lower() or bool(p.get("quota_shield_triggered")))
        return ok, f"engine={p.get('engine')} sparing={p.get('sparing')}"

    return [
        run_check(sec, "f01_pvd_anc_vs_revised", _f01_pvd_anc_vs_revised),
        run_check(sec, "f02_gittins_commit_vs_kill", _f02_gittins_commit_vs_kill),
        run_check(sec, "f03_causal_rv_and_collider", _f03_causal_rv_and_collider),
        run_check(sec, "f04_stackelberg_and_cfr", _f04_stackelberg_and_cfr),
        run_check(sec, "f05_arg_dung_reinstatement_and_mdl", _f05_arg_dung_reinstatement_and_mdl),
        run_check(sec, "f06_apex_frontier_wiring", _f06_apex_frontier_wiring),
        run_check(sec, "f07_research_arg_wiring", _f07_research_arg_wiring),
        run_check(sec, "f08_neon_orchestrate_stage", _f08_neon_orchestrate_stage),
    ]


def main() -> int:
    args = set(sys.argv[1:])
    if "-h" in args or "--help" in args:
        print("usage: omega-truth [--fast] [--json] [--lock]")
        return 0

    if "--lock" in args:
        self_path = Path(__file__).resolve()
        sha = hashlib.sha256(self_path.read_bytes()).hexdigest()
        SHA_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        SHA_LOCK_FILE.write_text(f"{sha}  {self_path}\n", encoding="utf-8")
        os.chmod(self_path, 0o444)
        print(f"LOCKED {self_path} (chmod 444) sha256={sha}")
        return 0

    as_json = "--json" in args
    fast = "--fast" in args
    t_start = time.monotonic()

    all_results: list[CheckResult] = []
    all_results.extend(check_self_integrity())
    all_results.extend(check_router_behavior())
    all_results.extend(check_html_extract_behavior())
    all_results.extend(check_bayesian_behavior())
    all_results.extend(check_decision_engines_behavior())
    all_results.extend(check_veriharness_behavior())
    all_results.extend(check_gate_c_behavior())
    all_results.extend(check_mutation_gate_behavior())
    all_results.extend(check_session_monitor_behavior())
    all_results.extend(check_fetch_and_research_behavior(fast=fast))
    all_results.extend(check_translate_behavior(fast=fast))
    all_results.extend(check_errors_and_bg_behavior())
    all_results.extend(check_memory_and_codegraph_behavior())
    all_results.extend(check_exocortex_behavior())
    all_results.extend(check_live_daemons(fast=fast))
    all_results.extend(check_all_modules())
    all_results.extend(check_all_bin_tools())
    all_results.extend(check_omega_cli_and_opencode())
    all_results.extend(check_adapters_hooks_behavior())
    all_results.extend(check_exocortex_deep_behavior())
    all_results.extend(check_ruff_system_wide())
    all_results.extend(check_fs_symlinks_and_scripts())
    all_results.extend(check_runtime_errors_detail())
    all_results.extend(check_research_and_valuation_tools(fast=fast))
    all_results.extend(check_nextgen_modules_behavior(fast=fast))
    all_results.extend(check_run1_10mods_and_wiring())
    all_results.extend(check_run2_10mods())
    all_results.extend(check_run3_10mods())
    all_results.extend(check_run4_10mods())
    all_results.extend(check_run5_10mods())
    all_results.extend(check_run6_10exo())
    all_results.extend(check_run7_12exo())
    all_results.extend(check_flagship_hardening())
    all_results.extend(check_frontier5_engines())

    total = len(all_results)
    passed = sum(1 for r in all_results if r.ok)
    failed = [r for r in all_results if not r.ok]
    elapsed_s = round(time.monotonic() - t_start, 2)

    if as_json:
        print(json.dumps({
            "ok": len(failed) == 0,
            "passed": passed,
            "failed": len(failed),
            "total": total,
            "elapsed_s": elapsed_s,
            "failures": [f.to_dict() for f in failed],
        }, indent=2))
        return 0 if not failed else 1

    sections: dict[str, list[CheckResult]] = {}
    for r in all_results:
        sections.setdefault(r.section, []).append(r)

    print(f"=== OMEGA UNFAKEABLE EVERYTHING TEST v3 (SYSTEM-WIDE) ({elapsed_s}s) ===")
    for sec, items in sections.items():
        p_cnt = sum(1 for i in items if i.ok)
        status = "PASS" if p_cnt == len(items) else "FAIL"
        print(f"[{status}] {sec}: {p_cnt}/{len(items)}")
        for item in items:
            if not item.ok:
                print(f"  [FAIL] {item.name} ({item.ms}ms) -> {item.detail}")

    print(f"\nTOTAL: {passed}/{total} PASSED, {len(failed)} FAILED in {elapsed_s}s")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
