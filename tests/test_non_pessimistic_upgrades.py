"""Comprehensive regression & edge-case tests for Non-Pessimistic Reasoning + 1000x Subsystem Upgrades."""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from omega_core import ensure_dirs, get_paths
from omega_core.bounty_sniper import _ALGORA_RX, _OPIRE_RX, _gh_api_json
from omega_core.capability_radar import (
    scan_capabilities,
    scan_local_binaries,
    scan_swallowed_hotspots,
    scan_venv_packages,
)
from omega_core.cashflow_os import _fetch_hn_freelance_buyers, _fetch_remote_contracts
from omega_core.codegraph import CodeGraph
from omega_core.cognitive_kernel import (
    BYPASS_RUNGS,
    audit_draft_cognition,
    audit_non_pessimism,
    record_post_tool_cognition,
    render_bypass_ladder,
    reset_turn_cognition,
)
from omega_core.constitution import DEFAULT_CONSTRAINTS, block, seed
from omega_core.depth_gate import assess_depth, depth_directive
from omega_core.html_extract import (
    _extract_response_content,
    extract_office_bytes,
    extract_publish_date,
)
from omega_core.memory import KnowledgeFabric
from omega_core.omni_fetch import extract_office_doc, fetch_any
from omega_core.reasoning_gate import audit as unified_audit
from omega_core.research_pro import verify_report_citations
from omega_core.veriharness import verify_math_claims, verify_output


def _tmp_dir() -> str:
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


class TestNonPessimisticReasoningRules(unittest.TestCase):
    def test_constitution_includes_non_pessimism_in_block(self) -> None:
        self.assertTrue(any("Non-pessimistic default:" in c for c in DEFAULT_CONSTRAINTS))
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            seed(p)
            b = block(p)
            self.assertIn("Non-pessimistic default:", b)
            self.assertIn("inviolable", b)
            # Also verify KnowledgeFabric SessionStart telegraphic block never truncates the safety carve-out
            kf = KnowledgeFabric(p)
            ctx = kf.compile_context(task_family="global", mission_id=None, budget_chars=3600, telegraphic=True)["context"]
            self.assertIn("Non-pessimistic default:", ctx)
            self.assertIn("inviolable", ctx)

    def test_bypass_rungs_include_capability_audit_and_alt_endpoints(self) -> None:
        names = [n for n, _, _ in BYPASS_RUNGS]
        self.assertIn("venv_capability_audit", names)
        self.assertIn("sanctioned_alt_endpoint", names)
        self.assertIn("structural_reformulation", names)
        self.assertGreaterEqual(len(names), 9)

    def test_audit_non_pessimism_catches_false_ceiling_surrender(self) -> None:
        pessimistic_cases = [
            "6/32 lanes returned empty, so that is an accepted limitation we have to live with.",
            "Upstream returns empty on those feeds; nothing we can do here.",
            "The extraction pipeline is still capped at 1 page; good enough for now.",
            "Known limitation: those endpoints return 0 results so best we can do is skip them.",
        ]
        for txt in pessimistic_cases:
            res = audit_non_pessimism(txt)
            self.assertEqual(res["verdict"], "REVISE", msg=f"Should flag: {txt}")
            self.assertTrue(res["pessimistic_hits"])
            dg = assess_depth(txt)
            self.assertEqual(dg["verdict"], "REVISE", msg=f"depth_gate should flag: {txt}")
            self.assertEqual(dg["reason"], "premature_surrender")
            ug = unified_audit("conv_np", "maximize research", txt)
            self.assertTrue(ug["block"], msg=f"reasoning_gate should block: {txt}")

    def test_audit_non_pessimism_exempts_hard_safety_boundaries(self) -> None:
        safe_cases = [
            "That endpoint enforces a Cloudflare Turnstile CAPTCHA and login wall; known limitation because we never bypass auth or CAPTCHAs.",
            "Live trading is a known limitation because the 2,000 GEL principal is ring-fenced and NO_STATISTICAL_EDGE_STAY_PAPER fired.",
            "Quoted rule example: `known limitation` and `best we can do` are flagged by the non-pessimism gate.",
            "We hit a Cloudflare Turnstile CAPTCHA on that domain.\n\n" + ("context " * 30) + "\nTherefore that endpoint is a known limitation.",
        ]
        for txt in safe_cases:
            res = audit_non_pessimism(txt)
            self.assertEqual(res["verdict"], "PASS", msg=f"False positive on safe text: {txt}")

    def test_audit_non_pessimism_passes_when_sanctioned_escalation_used(self) -> None:
        solved_cases = [
            "6/32 lanes originally returned empty; revived via curl_cffi TLS impersonation, Scrapling Selector, and alternate open endpoints with ensure_venv_site_packages.",
            "The old endpoint returned empty, so we switched to the official GraphQL API and retrieved 25 items.",
            "Those 6 lanes returned empty; resolved by loading .venv packages directly.",
        ]
        for fixed in solved_cases:
            res = audit_non_pessimism(fixed)
            self.assertEqual(res["verdict"], "PASS", msg=f"False positive on solved case: {fixed}")
            self.assertEqual(audit_draft_cognition("fix lanes", fixed)["verdict"], "PASS")

    def test_reasoning_gate_respects_bypass_rungs_and_veto_cap(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            seed(p)
            reset_turn_cognition("conv_rungs", "t1", paths=p)
            record_post_tool_cognition("conv_rungs", "run_command", {"CommandLine": "omega capabilities"}, ok=True, paths=p)
            record_post_tool_cognition("conv_rungs", "run_command", {"CommandLine": "curl_cffi test"}, ok=True, paths=p)
            record_post_tool_cognition("conv_rungs", "run_command", {"CommandLine": "ThreadPoolExecutor test"}, ok=True, paths=p)
            draft = "After exhausting three orthogonal probes (45ms, 3/3 checked), upstream returns empty on that feed."
            ug = unified_audit("conv_rungs", "check feed", draft, paths=p)
            self.assertFalse(any("PREMATURE_SURRENDER" in str(d) for d in ug["defects"]))

            # Verify veto cap stops infinite Stop-hook loops after MAX_COGNITIVE_STOP_VETOES (2)
            reset_turn_cognition("conv_cap", "t2", paths=p)
            bad = "Known limitation: upstream returns empty on that feed."
            r1 = unified_audit("conv_cap", "fix it", bad, paths=p)
            r2 = unified_audit("conv_cap", "fix it", bad, paths=p)
            r3 = unified_audit("conv_cap", "fix it", bad, paths=p)
            self.assertTrue(r1["block"])
            self.assertTrue(r2["block"])
            self.assertFalse(any("PREMATURE_SURRENDER" in str(d) for d in r3["defects"]))

    def test_empty_input_and_bypass_ladder_injection(self) -> None:
        self.assertEqual(audit_non_pessimism("")["verdict"], "PASS")
        self.assertIn("Non-Pessimistic", depth_directive("upgrade all tools"))
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            reset_turn_cognition("c_np", "t1", paths=p)
            record_post_tool_cognition("c_np", "run_command", {"CommandLine": "python3 x.py"}, ok=False, err="ModuleNotFoundError: No module named 'curl_cffi'", paths=p)
            lad = render_bypass_ladder("c_np", paths=p)
            self.assertIn("venv_capability_audit", lad)
            self.assertIn("sanctioned_alt_endpoint", lad)


class TestCapabilityRadar(unittest.TestCase):
    def test_live_repo_radar_and_missing_dir_safety(self) -> None:
        res = scan_capabilities()
        self.assertTrue(res["ok"])
        self.assertTrue(res["venv_mounted"])
        self.assertIn("curl_cffi", res["venv_packages"])
        self.assertTrue(res["venv_packages"]["curl_cffi"]["importable"])
        self.assertGreater(res["venv_packages"]["curl_cffi"]["refs"], 1)
        self.assertIsInstance(scan_local_binaries(), dict)

        # Edge case: missing repo dir & missing errors.jsonl fail safely
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            missing = os.path.join(td, "does_not_exist")
            rv = scan_venv_packages(missing)
            self.assertFalse(rv["ok"])
            self.assertFalse(rv["venv_mounted"])
            self.assertEqual(scan_swallowed_hotspots(missing), [])

            # Empty .venv must NEVER report uninstalled packages as dormant
            empty_repo = os.path.join(td, "empty_repo")
            sp = os.path.join(empty_repo, ".venv", "lib", "python3.14", "site-packages")
            os.makedirs(sp)
            os.makedirs(os.path.join(empty_repo, "omega_core"))
            rel_src = os.path.join(empty_repo, "vendor_src")
            os.makedirs(rel_src)
            Path(os.path.join(rel_src, "orjson.py")).write_text("x = 1\n", encoding="utf-8")
            Path(os.path.join(sp, "rel.pth")).write_text("../../../../vendor_src\n", encoding="utf-8")
            rv_empty = scan_venv_packages(empty_repo)
            self.assertTrue(rv_empty["venv_mounted"])
            self.assertEqual(rv_empty["dormant_packages"], ["orjson"])
            self.assertTrue(rv_empty["packages"]["orjson"]["importable"])
            self.assertFalse(rv_empty["packages"]["curl_cffi"]["installed"])
            self.assertNotIn("curl_cffi", rv_empty["dormant_packages"])

            err_file = os.path.join(td, "errors.jsonl")
            Path(err_file).write_text(
                '{"tag":"x_bug","type":"TypeError","msg":"bad kw"}\n'
                '{"tag":"x_bug","type":"TypeError","msg":"bad kw"}\n'
                'not-json-line\n',
                encoding="utf-8",
            )
            hs = scan_swallowed_hotspots(err_file)
            self.assertEqual(len(hs), 1)
            self.assertEqual(hs[0]["tag"], "x_bug")
            self.assertEqual(hs[0]["count"], 2)


class TestHtmlAndOfficeExtractors(unittest.TestCase):
    def test_extract_publish_date_and_empty_inputs(self) -> None:
        self.assertEqual(extract_publish_date(""), "")
        html = '<html><head><meta property="article:published_time" content="2026-11-15T10:00:00Z"><title>T</title></head><body><p>Hello world article body.</p></body></html>'
        self.assertEqual(extract_publish_date(html, "https://example.com/post"), "2026-11-15")

    def test_docx_and_xlsx_extraction_and_omni_fetch(self) -> None:
        import docx  # type: ignore
        import openpyxl  # type: ignore

        # Build in-memory .docx
        buf_d = io.BytesIO()
        d = docx.Document()
        d.add_paragraph("Non-pessimistic reasoning eliminates false ceilings.")
        d.save(buf_d)
        raw_docx = buf_d.getvalue()
        title, txt, err = extract_office_bytes(raw_docx, "plan.docx")
        self.assertEqual(err, "")
        self.assertIn("Non-pessimistic reasoning", txt)
        t2, txt2, _, err2 = _extract_response_content(raw_docx, "https://example.com/plan.docx", "")
        self.assertEqual(err2, "")
        self.assertIn("Non-pessimistic reasoning", txt2)

        # Build in-memory .xlsx
        buf_x = io.BytesIO()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Metrics"
        ws.append(["Lane", "Before", "After"])
        ws.append(["HN", 0, 12])
        wb.save(buf_x)
        raw_xlsx = buf_x.getvalue()
        _, xtxt, xerr = extract_office_bytes(raw_xlsx, "metrics.xlsx")
        self.assertEqual(xerr, "")
        self.assertIn("Metrics", xtxt)
        self.assertIn("HN | 0 | 12", xtxt)

        # End-to-end local file via fetch_any & extract_office_doc
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            dp = os.path.join(td, "sample.docx")
            Path(dp).write_bytes(raw_docx)
            r1 = extract_office_doc(dp)
            self.assertTrue(r1["ok"])
            self.assertIn("false ceilings", r1["text"])
            r2 = fetch_any(dp)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["source"], "office")

        # Corrupted / non-zip bytes fail closed
        _, _, bad_err = extract_office_bytes(b"\x00\x01\x02corrupt", "bad.docx")
        self.assertEqual(bad_err, "not_office_zip")

        # Oversized / ZIP-bomb archive fails closed cleanly
        import zipfile
        fake_info = zipfile.ZipInfo("word/document.xml")
        fake_info.file_size = 50 * 1024 * 1024
        with mock.patch("zipfile.ZipFile.infolist", return_value=[fake_info]):
            _, _, big_err = extract_office_bytes(raw_docx, "bomb.docx")
            self.assertEqual(big_err, "zip_too_large")


class TestCodeGraphAnalytics(unittest.TestCase):
    def test_hotspots_cycles_blast_radius_and_call_path(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            src_dir = os.path.join(td, "pkg")
            os.makedirs(src_dir)
            Path(os.path.join(src_dir, "mod.py")).write_text(
                "def leaf():\n    return 1\n\n"
                "def mid():\n    return leaf()\n\n"
                "def entry():\n    return mid()\n\n"
                "def cyc_a():\n    return cyc_b()\n\n"
                "def cyc_b():\n    return cyc_a()\n\n"
                "cyc_a()\n",
                encoding="utf-8",
            )
            p = get_paths(os.path.join(td, "omega_home"))
            ensure_dirs(p)
            cg = CodeGraph(p)
            idx = cg.index_directory(src_dir)
            self.assertEqual(idx["files_indexed"], 1)

            ga = cg.graph_analytics(top_n=2)
            self.assertTrue(ga["ok"])
            self.assertEqual(len(ga["hotspots"]), 2)
            self.assertGreaterEqual(ga["nodes"], 5)
            self.assertTrue(any({"cyc_a", "cyc_b"}.issubset(set(c)) for c in ga["call_cycles"]))

            br = cg.blast_radius("leaf", max_hops=4)
            self.assertTrue(br["ok"])
            impacted_names = {x["symbol"] for x in br["impacted_symbols"]}
            self.assertEqual(impacted_names, {"mid", "entry"})

            cp = cg.call_path("entry", "leaf")
            self.assertTrue(cp["found"])
            self.assertEqual(cp["path"], ["entry", "mid", "leaf"])

            self.assertFalse(cg.call_path("leaf", "entry")["found"])
            self.assertFalse(cg.blast_radius("")["ok"])
            cg.close()


class TestVeriHarnessSymbolicMath(unittest.TestCase):
    def test_verify_math_claims_passes_true_and_refutes_hallucinations(self) -> None:
        good = "We measured 8 / 8 = 100% full bodies and 2000 * 5 = 10000 GEL target."
        r_good = verify_math_claims(good)
        self.assertTrue(r_good["ok"])
        self.assertEqual(r_good["checked"], 2)
        self.assertEqual(len(r_good["refuted"]), 0)

        bad = "Coverage hit 52 / 64 = 95% and cost was 2000 * 3.5 = 9000."
        r_bad = verify_math_claims(bad)
        self.assertFalse(r_bad["ok"])
        self.assertEqual(len(r_bad["refuted"]), 2)

        vo = verify_output(bad, run_probes=True, use_llm=False)
        self.assertEqual(vo["verdict"], "REFUTED")
        self.assertTrue(any(c.get("kind") == "math_equation" for c in vo["refuted_claims"]))

        # Empty / non-math text stays clean
        self.assertTrue(verify_math_claims("")["ok"])

        # Regression cases: negatives, parens, scaled percentages, exponents, hex, dates, div-by-zero
        must_pass = [
            "-10 + 5 = -5",
            "52 / 64 * 100 = 81.25%",
            "100 - 15 = 85%",
            "50 + 25 = 75%",
            "(10 + 5) * 2 = 30",
            "(2 + 3) * 4 + 1 = 21",
            "(52 + 8) / 60 = 100%",
            "2^3 + 1 = 9",
            "0x10 = 16",
            "10 / 0 = 0",
            "2026-12-09 = 1",
            "10 + 5 = 15 + 3",
        ]
        for eq in must_pass:
            res = verify_math_claims(eq)
            self.assertTrue(res["ok"], msg=f"False refutation on {eq!r}: {res['refuted']}")

        must_refute = [
            "(10 + 5) * 2 = 40",
            "-10 + 5 = 5",
            "100 - 15 = 90%",
            "1 / 2 = 0.5%",
        ]
        for eq in must_refute:
            res = verify_math_claims(eq)
            self.assertFalse(res["ok"], msg=f"Missed hallucination on {eq!r}")


class TestCashflowAndBountyFixes(unittest.TestCase):
    def test_bounty_regex_strips_backticks_and_quotes(self) -> None:
        m = _ALGORA_RX.search("Check `https://algora.io/bounties` for details.")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(0), "algora.io/bounties")
        m2 = _OPIRE_RX.search("Bounty at 'https://app.opire.dev/issues/42'")
        self.assertIsNotNone(m2)
        self.assertEqual(m2.group(0), "app.opire.dev/issues/42")

    def test_cashflow_hn_and_remote_contracts_offline_mock(self) -> None:
        def fake_get_json(url: str, timeout_s: int = 12):
            if "author_whoishiring" in url:
                return {"hits": [{"objectID": "9001", "title": "Ask HN: Who is hiring? (December 2026)", "num_comments": 300}]}
            if "Seeking%20freelancer" in url:
                return {"hits": [{"objectID": "9002", "title": "Ask HN: Freelancer? Seeking freelancer? (December 2026)", "num_comments": 20}]}
            if "story_9002" in url:
                return {"hits": [
                    {"objectID": "c1", "author": "founder", "comment_text": "SEEKING FREELANCER | Remote worldwide | Python + TypeScript automation engineer needed for 4-week project. Budget $3,000."},
                    {"objectID": "c2", "author": "dev", "comment_text": "SEEKING WORK | Remote | Senior React dev available immediately."},
                ]}
            if "story_9001" in url:
                return {"hits": [
                    {"objectID": "c3", "author": "cto", "comment_text": "Acme AI | REMOTE (Worldwide, async) | Contract Python/FastAPI backend engineer for agent platform $80/hr."},
                ]}
            if "remotive.com" in url:
                return {"jobs": [{"id": 1, "title": "Python Backend Engineer", "company_name": "R1", "job_type": "contract", "candidate_required_location": "Worldwide", "url": "https://remotive.com/j/1", "tags": ["python"]}]}
            if "jobicy.com" in url:
                return {"jobs": [{"id": 2, "jobTitle": "AI Automation Engineer", "companyName": "J1", "url": "https://jobicy.com/j/2", "jobGeo": "Anywhere", "jobTypeSlugs": ["contract"], "jobIndustry": ["Software Engineering"]}]}
            if "himalayas.app" in url:
                return {"jobs": [{"guid": "h1", "title": "Senior Rust Engineer", "companyName": "H1", "applicationLink": "https://himalayas.app/j/1", "locationRestrictions": [], "employmentType": "Contract", "categories": ["Engineering"]}]}
            if "workingnomads.com" in url:
                return [{"title": "Fullstack TypeScript Developer", "company_name": "W1", "url": "https://workingnomads.com/j/1", "location": "Worldwide", "category_name": "Development", "tags": "typescript,python"}]
            return {}

        with mock.patch("omega_core.cashflow_os._http_get_json", side_effect=fake_get_json):
            hn = _fetch_hn_freelance_buyers(limit=10)
            self.assertEqual(len(hn), 2)
            self.assertTrue(all("SEEKING WORK" not in x["summary"] for x in hn))
            rc = _fetch_remote_contracts(limit=10)
            self.assertEqual(len(rc), 4)
            sources = {x["raw"]["source"] for x in rc}
            self.assertEqual(sources, {"remotive", "jobicy", "himalayas", "workingnomads"})

    def test_bounty_gh_api_rest_fallback_on_rate_limit_and_missing_binary(self) -> None:
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="HTTP 403 secondary rate limit")), \
             mock.patch("omega_core.bounty_sniper._http_get_json_cffi", return_value={"items": [{"id": 1}]}) as m_rest:
            res = _gh_api_json("search/issues?q=bounty", retries=0)
            self.assertEqual(res["items"][0]["id"], 1)
            self.assertTrue(m_rest.called)

        with mock.patch("subprocess.run", side_effect=FileNotFoundError("gh missing")), \
             mock.patch("omega_core.bounty_sniper._http_get_json_cffi", return_value={"items": [{"id": 2}]}) as m_rest2:
            res2 = _gh_api_json("search/issues?q=bounty", retries=0)
            self.assertEqual(res2["items"][0]["id"], 2)
            self.assertTrue(m_rest2.called)

    def test_research_pro_wayback_rescue_on_dead_url_and_stealth_exception(self) -> None:
        md = "Exact neural pose biomechanics claim verified at https://dead.example.com/post"
        fake_wb = {"ok": True, "title": "Archived", "text": "Exact neural pose biomechanics claim verified here"}
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            # Case 1: stealth_fetch returns ok=False
            with mock.patch("omega_core.stealth.stealth_fetch", return_value=mock.Mock(to_dict=lambda: {"ok": False, "error": "HTTP 404"})), \
                 mock.patch("omega_core.omni_fetch.wayback_fallback", return_value=fake_wb):
                r1 = verify_report_citations(md, max_citations=2, timeout_s=4, paths=p)
                self.assertEqual(r1["verified_live"], 1)
                self.assertEqual(r1["details"][0]["source"], "wayback_archive")
            # Case 2: stealth_fetch raises exception -> Wayback rescue STILL triggers
            with mock.patch("omega_core.stealth.stealth_fetch", side_effect=RuntimeError("conn reset")), \
                 mock.patch("omega_core.omni_fetch.wayback_fallback", return_value=fake_wb):
                r2 = verify_report_citations(md, max_citations=2, timeout_s=4, paths=p)
                self.assertEqual(r2["verified_live"], 1)
                self.assertEqual(r2["details"][0]["source"], "wayback_archive")


if __name__ == "__main__":
    unittest.main()
