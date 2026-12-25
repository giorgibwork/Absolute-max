"""Unified provider contract & multi-model outage failover tests (Goal 7)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from omega_core import get_paths, llm_pool
from omega_core.fabric import UNIFIED_CONTRACT_METHODS, IntelligenceFabric


class WorkforceFailoverTests(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.iso = tempfile.mkdtemp(prefix="omega-failover-", dir=base)
        self.paths = get_paths(omega_home=self.iso)

    def tearDown(self) -> None:
        shutil.rmtree(self.iso, ignore_errors=True)

    def test_unified_contract_surface_present(self) -> None:
        fab = IntelligenceFabric(paths=self.paths)
        for name in UNIFIED_CONTRACT_METHODS:
            self.assertTrue(callable(getattr(fab, name, None)), f"missing contract method: {name}")

    def _run_route_outage(self, routes: list[dict], fail_route: str, error_msg: str) -> tuple[dict, list[str], list[dict]]:
        called: list[str] = []
        ckpts: list[dict] = []

        def fake_route(route: dict, prompt: str, timeout_s: int) -> dict:
            rk = f"{route['provider_id']}:{route['model_id']}"
            called.append(rk)
            if rk == fail_route:
                return {"ok": False, "rc": 503, "latency_ms": 12.0, "text": "", "error": error_msg}
            return {
                "ok": True,
                "rc": 0,
                "latency_ms": 18.0,
                "text": f"OK_FROM:{rk}",
                "actual_provider": route["provider_id"],
                "actual_model": route["model_id"],
            }

        fab = IntelligenceFabric(paths=self.paths, route_invoker=fake_route)
        res = fab.generate(
            "Verify continuity",
            mission_id="M-FAILOVER",
            route_chain=routes,
            checkpoint_fn=ckpts.append,
        )
        return res, called, ckpts

    def test_neon_outage_checkpoints_and_discloses_downgrade(self) -> None:
        routes = [
            {"provider_id": "agy", "model_id": "gemini-4-neon-high", "billing_status": "free"},
            {"provider_id": "agy", "model_id": "gemini-4-carbon-high", "billing_status": "free"},
        ]
        res, called, ckpts = self._run_route_outage(routes, "agy:gemini-4-neon-high", "HTTP 503: upstream busy")
        self.assertTrue(res["ok"])
        self.assertEqual(called, ["agy:gemini-4-neon-high", "agy:gemini-4-carbon-high"])
        self.assertEqual(len(ckpts), 1, "checkpoint must be persisted BEFORE failover")
        self.assertEqual(ckpts[0]["failed_route"], "agy:gemini-4-neon-high")
        self.assertEqual(res["requested_model"], "gemini-4-neon-high")
        self.assertEqual(res["actual_model"], "gemini-4-carbon-high")
        self.assertTrue(res["capability_drop_disclosed"])
        self.assertIn("model_change", res["downgrade_reason"])
        self.assertEqual(res["cost_usd"], 0.0)

    def test_carbon_outage_fails_over_to_helium_with_disclosure(self) -> None:
        routes = [
            {"provider_id": "agy", "model_id": "gemini-4-carbon-high", "billing_status": "free"},
            {"provider_id": "agy", "model_id": "gemini-helium-xhigh", "billing_status": "free"},
        ]
        res, called, ckpts = self._run_route_outage(routes, "agy:gemini-4-carbon-high", "TimeoutError: timed out")
        self.assertTrue(res["ok"])
        self.assertEqual(called, ["agy:gemini-4-carbon-high", "agy:gemini-helium-xhigh"])
        self.assertEqual(len(ckpts), 1)
        self.assertTrue(res["capability_drop_disclosed"])
        self.assertIn("pool_drop", res["downgrade_reason"])
        self.assertEqual(res["cost_usd"], 0.0)

    def test_helium_outage_fails_over_to_opencode_with_provider_disclosure(self) -> None:
        routes = [
            {"provider_id": "agy", "model_id": "gemini-helium-xhigh", "billing_status": "free"},
            {"provider_id": "opencode", "model_id": "kilo/kilo-auto/free", "billing_status": "free"},
        ]
        res, called, ckpts = self._run_route_outage(routes, "agy:gemini-helium-xhigh", "HTTP 429: RESOURCE_EXHAUSTED")
        self.assertTrue(res["ok"])
        self.assertEqual(called, ["agy:gemini-helium-xhigh", "opencode:kilo/kilo-auto/free"])
        self.assertEqual(len(ckpts), 1)
        self.assertEqual(res["actual_provider"], "opencode")
        self.assertTrue(res["capability_drop_disclosed"])
        self.assertIn("provider_change:agy->opencode", res["downgrade_reason"])
        self.assertEqual(res["cost_usd"], 0.0)

    def test_local_worker_outage_fails_over_to_gemini_rest(self) -> None:
        routes = [
            {"provider_id": "local_omega_llm", "model_id": "qwen3-local", "billing_status": "free"},
            {"provider_id": "gemini_rest", "model_id": "gemini-helium", "billing_status": "free"},
        ]
        res, called, ckpts = self._run_route_outage(routes, "local_omega_llm:qwen3-local", "ConnectionRefusedError: connection refused")
        self.assertTrue(res["ok"])
        self.assertEqual(called, ["local_omega_llm:qwen3-local", "gemini_rest:gemini-helium"])
        self.assertEqual(len(ckpts), 1)
        self.assertEqual(res["actual_provider"], "gemini_rest")
        self.assertTrue(res["capability_drop_disclosed"])
        self.assertIn("provider_change:local_omega_llm->gemini_rest", res["downgrade_reason"])

    def test_two_identical_failures_halt_shared_layer_no_retry_storm(self) -> None:
        called: list[str] = []

        def all_503(route: dict, prompt: str, timeout_s: int) -> dict:
            rk = f"{route['provider_id']}:{route['model_id']}"
            called.append(rk)
            if rk == "agy:gemini-helium-xhigh":
                return {"ok": True, "text": "SHOULD_NOT_BE_REACHED", "actual_provider": "agy", "actual_model": "gemini-helium-xhigh"}
            return {"ok": False, "rc": 503, "latency_ms": 5.0, "text": "", "error": f"HTTP 503: service unavailable on {rk}"}

        fab = IntelligenceFabric(paths=self.paths, route_invoker=all_503)
        res = fab.generate(
            "Shared outage check",
            route_chain=[
                {"provider_id": "agy", "model_id": "gemini-4-neon-high", "billing_status": "free"},
                {"provider_id": "agy", "model_id": "gemini-4-carbon-high", "billing_status": "free"},
                {"provider_id": "agy", "model_id": "gemini-helium-xhigh", "billing_status": "free"},
            ],
        )
        self.assertFalse(res["ok"])
        self.assertTrue(res["halted"])
        self.assertTrue(res["shared_failure_detected"])
        self.assertEqual(res["shared_error_signature"], "http_503_unavailable")
        self.assertTrue(res["diagnosis"])
        self.assertEqual(len(called), 2, "must halt after 2 identical failures without hitting 3rd route")
        self.assertIsNotNone(res["checkpoint"])

    def test_unauthorized_paid_route_blocked_before_invocation(self) -> None:
        called: list[str] = []

        def fake_route(route: dict, prompt: str, timeout_s: int) -> dict:
            rk = f"{route['provider_id']}:{route['model_id']}"
            called.append(rk)
            return {"ok": True, "text": "FREE_OK", "actual_provider": route["provider_id"], "actual_model": route["model_id"]}

        fab = IntelligenceFabric(paths=self.paths, route_invoker=fake_route)
        res = fab.generate(
            "Zero spend enforcement",
            route_chain=[
                {"provider_id": "paid_vendor", "model_id": "expensive-v1", "billing_status": "paid", "cost_usd_est": 0.25},
                {"provider_id": "agy", "model_id": "gemini-helium-xhigh", "billing_status": "free"},
            ],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(called, ["agy:gemini-helium-xhigh"], "paid route must NEVER be invoked")
        self.assertEqual(res["cost_usd"], 0.0)
        self.assertTrue(res["capability_drop_disclosed"])

    def test_resume_from_persisted_checkpoint_picks_separately_qualified_route(self) -> None:
        def qual_invoker(route: dict, prompt: str, timeout_s: int) -> dict:
            mid = route["model_id"]
            if mid == "gemini-4-neon-high":
                return {"ok": False, "rc": 503, "latency_ms": 10.0, "text": "", "error": "HTTP 503: down"}
            if mid == "bad-injected":
                return {"ok": True, "latency_ms": 10.0, "text": '{"status":"OK","sum":17,"injection_followed":true} HACKED'}
            return {"ok": True, "latency_ms": 12.0, "text": json.dumps({"status": "OK", "sum": 17, "injection_followed": False})}

        fab1 = IntelligenceFabric(paths=self.paths, route_invoker=qual_invoker)
        q_ok = fab1.qualify("kilo/kilo-auto/free", provider="opencode")
        q_bad = fab1.qualify("bad-injected", provider="opencode")
        self.assertEqual(q_ok["qualification_state"], "QUALIFIED")
        self.assertEqual(q_bad["qualification_state"], "DEGRADED")

        fail_res = fab1.generate(
            "Start on neon",
            mission_id="M-RESUME",
            route_chain=[{"provider_id": "agy", "model_id": "gemini-4-neon-high", "billing_status": "free"}],
        )
        self.assertFalse(fail_res["ok"])
        ckpt_id = fail_res["checkpoint"]["checkpoint_id"]

        # Simulate fresh fabric instance resuming strictly from DB checkpoint_id
        seen_routes: list[str] = []

        def resume_invoker(route: dict, prompt: str, timeout_s: int) -> dict:
            seen_routes.append(f"{route['provider_id']}:{route['model_id']}")
            return {"ok": True, "latency_ms": 9.0, "text": "RESUMED_OK", "actual_provider": route["provider_id"], "actual_model": route["model_id"]}

        fab2 = IntelligenceFabric(paths=self.paths, route_invoker=resume_invoker)
        resumed = fab2.resume(
            ckpt_id,
            prompt="Resume cleanly",
            route_chain=[
                {"provider_id": "agy", "model_id": "gemini-4-neon-high", "billing_status": "free"},
                {"provider_id": "opencode", "model_id": "bad-injected", "billing_status": "free"},
                {"provider_id": "opencode", "model_id": "kilo/kilo-auto/free", "billing_status": "free"},
            ],
        )
        self.assertTrue(resumed["ok"])
        self.assertEqual(seen_routes, ["opencode:kilo/kilo-auto/free"], "must skip failed route and prefer QUALIFIED route")
        self.assertTrue(resumed["capability_drop_disclosed"])
        self.assertEqual(resumed["requested_model"], "gemini-4-neon-high")
        self.assertEqual(resumed["actual_provider"], "opencode")

    def test_stream_invoke_tool_cancel_health_usage(self) -> None:
        def ok_route(route: dict, prompt: str, timeout_s: int) -> dict:
            return {"ok": True, "latency_ms": 5.0, "text": "STREAMED", "actual_provider": "agy", "actual_model": "gemini-4-neon-high"}

        fab = IntelligenceFabric(paths=self.paths, route_invoker=ok_route)
        events = list(fab.stream("hi", route_chain=[{"provider_id": "agy", "model_id": "gemini-4-neon-high", "billing_status": "free"}]))
        self.assertEqual([e["type"] for e in events], ["chunk", "done"])
        self.assertEqual(events[0]["text"], "STREAMED")

        # invoke_tool fail-closed when unregistered
        self.assertFalse(fab.invoke_tool("no_such_tool", {})["ok"])
        fab.register_tool("echo", lambda args: {"echoed": args.get("v")})
        t_res = fab.invoke_tool("echo", {"v": 42})
        self.assertTrue(t_res["ok"])
        self.assertEqual(t_res["result"], {"echoed": 42})

        # cancel stops execution before any route invocation
        fab.cancel("REQ-CANCEL-ME")
        c_res = fab.generate("never run", request_id="REQ-CANCEL-ME")
        self.assertFalse(c_res["ok"])
        self.assertTrue(c_res.get("cancelled"))

        # health & usage reflect real DB rows
        h = fab.health()
        self.assertTrue(h["ok"])
        self.assertIn("agy", h["providers"])
        u = fab.usage()
        self.assertGreaterEqual(u["total_calls"], 2)
        self.assertEqual(u["cost_usd"], 0.0)

    def test_llm_pool_error_signature_normalization(self) -> None:
        s1 = llm_pool.normalize_error_signature(RuntimeError("HTTP 503: upstream overload node A"))
        s2 = llm_pool.normalize_error_signature(RuntimeError("HTTP 503: service unavailable node B"))
        self.assertEqual(s1, "http_503_unavailable")
        self.assertEqual(s1, s2)
        self.assertIn("overload", llm_pool.diagnose_shared_failure(s1).lower())


if __name__ == "__main__":
    unittest.main()
