"""Regression tests locking all OMEGA APEX v11.0 structural & performance invariants.

Covers:
1. `<antigem-expansion>` stripping across router, thinking_allocator, and depth_gate.
2. 33-thread concurrent SQLite read/write stress test on research._get_index_precision & corpus writes (0 lock errors).
3. thinking_allocator Tier-1 override on slash commands (/plan, /be-delusional, /goal, /boost) & planning verbs.
4. benchmark_harness._extract_function on markdown-fenced Stack/Queue/LRUCache + secret-stripped subprocess env.
5. Zero circular imports across omega_core/ (strict DAG invariant) + backwards-compatible re-exports.
6. Atomic ring-buffer rotation caps for grepmem.jsonl (160 KB / 500 lines) and friction.jsonl (64 KB / 200 lines).
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from omega_core import (
    append_grepmem_fast,
    get_paths,
    ensure_dirs,
    strip_expansion_blocks,
)
from omega_core.benchmark_harness import _extract_function, _run_generated
from omega_core.depth_gate import depth_directive
from omega_core.oss_arsenal import code_metrics
from omega_core.router import route_invocation
from omega_core.self_heal import MAX_FRICTION_BYTES, friction_log_path, record_friction
from omega_core.thinking_allocator import allocate_thinking


class TestOmegaV11Invariants(unittest.TestCase):
    def test_01_strip_expansion_blocks_prevents_router_and_depth_poisoning(self) -> None:
        poisoned = (
            '<antigem-expansion command="">\n'
            '## Agent memory\n'
            'Polymarket whale scanner, Shizuku rish axsh, POCO F6 Pro, armwrestling\n'
            + ("filler memory line\n" * 120)
            + '</antigem-expansion>'
            'hey thanks'
        )
        self.assertEqual(strip_expansion_blocks(poisoned), "hey thanks")

        # Thinking allocator must see "hey thanks" (trivial), NOT 2500 chars of memory boilerplate!
        alloc = allocate_thinking(poisoned)
        self.assertEqual(alloc["tier"], "trivial", f"Expected trivial after stripping expansion, got {alloc}")

        # Depth directive must never leak <antigem-expansion> into Topic:
        dd = depth_directive(poisoned)
        self.assertNotIn("antigem-expansion", dd)
        self.assertIn("hey thanks", dd)

        # Router must not falsely trigger QUANT/EXPERT from boilerplate inside <antigem-expansion>
        with tempfile.TemporaryDirectory(dir=(os.environ.get("TMPDIR") or tempfile.gettempdir())) as td:
            p = get_paths(td)
            ensure_dirs(p)
            out = route_invocation({"conversationId": "conv_exp_test", "lastUserInput": poisoned}, paths=p)
            injected = json.dumps(out)
            self.assertNotIn("Omega->QUANT", injected)
            self.assertNotIn("Omega->EXPERT", injected)
            self.assertNotIn("antigem-expansion", injected)

    def test_02_thinking_allocator_tier1_override_for_slash_and_plan_prompts(self) -> None:
        deep_prompts = [
            "hey plan out everything that needs fixing /plan /be-delusional",
            "alright fix everything /goal /be-delusional",
            "/plan optimize our router",
            "hey audit the daemon",
            "redesign memory graph /boost",
        ]
        for prompt in deep_prompts:
            alloc = allocate_thinking(prompt)
            self.assertIn(
                alloc["tier"],
                ("deep", "max"),
                f"Prompt {prompt!r} misclassified as {alloc}",
            )
            self.assertNotIn("trivial_signal", alloc["signals"])

        # True trivial prompts stay trivial
        for triv in ("hey", "thanks", "ok cool"):
            self.assertEqual(allocate_thinking(triv)["tier"], "trivial")

    def test_03_research_sqlite_33_thread_concurrent_no_locks(self) -> None:
        from omega_core import research as rmod

        with tempfile.TemporaryDirectory(dir=(os.environ.get("TMPDIR") or tempfile.gettempdir())) as td:
            p = get_paths(td)
            ensure_dirs(p)
            # Create evolution.db with index_precision table
            con = sqlite3.connect(p.evolution_db)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("CREATE TABLE index_precision (source TEXT PRIMARY KEY, precision REAL)")
            con.execute("INSERT INTO index_precision VALUES ('habr_ru', 0.92), ('juejin_cn', 0.89)")
            con.commit()
            con.close()

            orig_get_paths = rmod.get_paths
            orig_cache = rmod._INDEX_PREC_CACHE
            try:
                rmod.get_paths = lambda: p
                rmod._INDEX_PREC_CACHE = None

                # 33 concurrent threads hammering _get_index_precision simultaneously
                with concurrent.futures.ThreadPoolExecutor(max_workers=33) as ex:
                    futs = [ex.submit(rmod._get_index_precision, "habr_ru(ru)") for _ in range(66)]
                    vals = [f.result(timeout=5) for f in futs]
                self.assertTrue(all(abs(v - 0.92) < 1e-6 for v in vals))

                # Concurrent corpus writes serialized through _CORPUS_WRITE_LOCK + _sqlite_exec_retry
                cdb = os.path.join(os.path.dirname(p.vault_db), "omega_corpus.db")
                wcon = sqlite3.connect(cdb, timeout=10.0, check_same_thread=False)
                wcon.execute("PRAGMA journal_mode=WAL")
                wcon.execute("PRAGMA busy_timeout=10000")
                wcon.execute("CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE NOT NULL)")
                wcon.commit()

                def _insert(i: int) -> None:
                    with rmod._CORPUS_WRITE_LOCK:
                        rmod._sqlite_exec_retry(wcon, "INSERT OR IGNORE INTO docs(url) VALUES (?)", (f"https://example.test/{i}",))
                        wcon.commit()

                with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
                    list(ex.map(_insert, range(64)))
                cnt = wcon.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
                wcon.close()
                self.assertEqual(cnt, 64)
            finally:
                rmod.get_paths = orig_get_paths
                rmod._INDEX_PREC_CACHE = orig_cache

    def test_04_benchmark_harness_fenced_class_extraction_and_env_isolation(self) -> None:
        samples = [
            (
                "Stack",
                "Here is your implementation:\n\n```python\nclass Stack:\n    def __init__(self):\n        self._d = []\n    def push(self, x):\n        self._d.append(x)\n    def pop(self):\n        return self._d.pop()\n    def peek(self):\n        return self._d[-1]\n    def is_empty(self):\n        return not self._d\n```\nHope that helps!",
                "def test():\n    s = Stack()\n    assert s.is_empty()\n    s.push(1); s.push(2)\n    assert s.peek() == 2\n    assert s.pop() == 2\n",
            ),
            (
                "Queue",
                "Sure!\n```py\nfrom collections import deque\n\nclass Queue:\n    def __init__(self):\n        self._q = deque()\n    def enqueue(self, x):\n        self._q.append(x)\n    def dequeue(self):\n        return self._q.popleft()\n    def is_empty(self):\n        return not self._q\n```\n",
                "def test():\n    q = Queue()\n    q.enqueue('a'); q.enqueue('b')\n    assert q.dequeue() == 'a'\n",
            ),
            (
                "LRUCache",
                "Explanation first.\n```python\nfrom collections import OrderedDict\n\nclass LRUCache:\n    def __init__(self, cap):\n        self.cap = cap\n        self.od = OrderedDict()\n    def get(self, k):\n        if k not in self.od: return -1\n        self.od.move_to_end(k)\n        return self.od[k]\n    def put(self, k, v):\n        self.od[k] = v\n        self.od.move_to_end(k)\n        if len(self.od) > self.cap: self.od.popitem(last=False)\n```\n",
                "def test():\n    c = LRUCache(2)\n    c.put(1, 10); c.put(2, 20); assert c.get(1) == 10\n    c.put(3, 30); assert c.get(2) == -1\n",
            ),
        ]
        for entry, fenced_code, test_code in samples:
            src = _extract_function(fenced_code, entry)
            self.assertIsNotNone(src, f"Failed to extract fenced {entry}")
            res = _run_generated(src or "", test_code, entry)
            self.assertTrue(res["passed"], f"{entry} failed: {res}")

        # Verify parent secret env vars are completely stripped in _run_generated()
        os.environ["GEMINI_API_KEY"] = "SECRET_TEST_LEAK_GUARD"
        os.environ["GH_TOKEN"] = "GH_SECRET_LEAK_GUARD"
        try:
            leak_check = _run_generated(
                "import os\ndef check_env():\n    return os.environ.get('GEMINI_API_KEY'), os.environ.get('GH_TOKEN')\n",
                "def test():\n    a, b = check_env()\n    assert a is None and b is None, f'LEAKED: {a!r}, {b!r}'\n",
                "check_env",
            )
            self.assertTrue(leak_check["passed"], f"Secret leaked into sandbox subprocess: {leak_check}")
        finally:
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GH_TOKEN", None)

    def test_05_zero_circular_imports_and_backcompat_exports(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        metrics = code_metrics(str(repo_root / "omega_core"))
        self.assertTrue(metrics["ok"])
        cycles = metrics["python_graph"]["circular_imports"]
        self.assertEqual(cycles, [], f"Circular imports regressed: {cycles}")

        # Backwards-compatible re-exports remain intact
        from omega_core.omni import MAX_PAGE_BYTES, _extract_response_content, maybe_markdown_mirror_url, query_local_corpus
        from omega_core.power_tools import episode_add, episode_recall, semantic_rerank

        self.assertGreater(MAX_PAGE_BYTES, 0)
        self.assertTrue(callable(_extract_response_content))
        self.assertTrue(callable(maybe_markdown_mirror_url))
        self.assertTrue(callable(query_local_corpus))
        self.assertTrue(callable(episode_add))
        self.assertTrue(callable(episode_recall))
        self.assertTrue(callable(semantic_rerank))

    def test_06_ring_buffer_log_rotation_grepmem_and_friction(self) -> None:
        with tempfile.TemporaryDirectory(dir=(os.environ.get("TMPDIR") or tempfile.gettempdir())) as td:
            p = get_paths(td)
            ensure_dirs(p)

            # Pre-seed grepmem.jsonl > 160 KB with 700 lines, then append 1 record -> rotates to 500 lines
            big_line = json.dumps({"ts": 1, "event": "SEED", "pad": "x" * 260}) + "\n"
            Path(p.grepmem_log).write_text(big_line * 700, encoding="utf-8")
            self.assertGreater(os.path.getsize(p.grepmem_log), 160_000)
            append_grepmem_fast(p, "FINAL", {"ok": True})
            gm_lines = Path(p.grepmem_log).read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(gm_lines), 500)
            self.assertIn("FINAL", gm_lines[-1])

            # Pre-seed friction.jsonl > 64 KB with 350 lines, then record 1 event -> rotates to 200 lines
            fpath = friction_log_path(p)
            Path(fpath).write_text(big_line * 350, encoding="utf-8")
            self.assertGreater(os.path.getsize(fpath), MAX_FRICTION_BYTES)
            record_friction("test", conv_id="conv_rot", tool="run_command", decision="allow", paths=p)
            fr_lines = Path(fpath).read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(fr_lines), 200)
            self.assertIn("conv_rot", fr_lines[-1])


    def test_07_zero_amnesia_tools_on_turn1_kv_silent_turn2_and_post_compact_restore(self) -> None:
        from omega_core.tool_manifest import get_live_tool_manifest

        with tempfile.TemporaryDirectory(dir=(os.environ.get("TMPDIR") or tempfile.gettempdir())) as td:
            p = get_paths(td)
            ensure_dirs(p)
            manifest = get_live_tool_manifest(p, force=True)
            self.assertIn("<omega_tools", manifest)
            self.assertIn("vault", manifest)
            self.assertIn("frame-watch", manifest)
            self.assertIn("tools", manifest)
            self.assertTrue(os.path.isfile(os.path.join(p.state_dir, "live_tools_manifest.txt")))

            # Turn 1: injects <omega_tools>
            out1 = route_invocation({"conversationId": "conv_zero_amnesia", "lastUserInput": "check status"}, paths=p)
            s1 = json.dumps(out1)
            self.assertIn("<omega_tools", s1)

            # Turn 2 (normal turn, no compaction): <omega_tools> NOT re-injected (KV-cache preserved)
            out2 = route_invocation({"conversationId": "conv_zero_amnesia", "lastUserInput": "what next"}, paths=p)
            s2 = json.dumps(out2)
            self.assertNotIn("<omega_tools", s2)

            # Simulate compaction by resetting state as if compacted_now triggered
            st_path = os.path.join(p.state_dir, "conv_zero_amnesia_router.json")
            st = json.loads(Path(st_path).read_text(encoding="utf-8"))
            self.assertTrue(st.get("tools_injected"))
            self.assertGreater(len(st.get("injected_hashes") or []), 0)

            # Create a fake transcript with a CHECKPOINT step and verify maybe_post_compact + router re-injects tools & clears hashes!
            brain = Path(td) / "brain"
            tfile = brain / "conv_zero_amnesia" / ".system_generated" / "logs" / "transcript.jsonl"
            tfile.parent.mkdir(parents=True, exist_ok=True)
            tfile.write_text(
                json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "hi"}) + "\n"
                + json.dumps({"step_index": 12, "type": "CHECKPOINT", "content": "compacted"}) + "\n",
                encoding="utf-8",
            )
            from omega_core import router as rmod
            orig_pcm = rmod.maybe_post_compact_message
            try:
                from omega_core.compact_anchor import maybe_post_compact_message as real_pcm
                rmod.maybe_post_compact_message = lambda cid, paths=None: real_pcm(cid, paths=paths, brain_root=str(brain))
                out3 = route_invocation({"conversationId": "conv_zero_amnesia", "lastUserInput": "continue after compact"}, paths=p)
                s3 = json.dumps(out3)
                self.assertIn("[Omega Lossless Anchor", s3)
                self.assertIn("<omega_tools", s3, "Post-compact turn MUST re-inject <omega_tools>!")
                self.assertIn("[Omega->USER_PROFILE]", s3, "Post-compact turn MUST re-inject USER_PROFILE (injected_hashes cleared)!")
            finally:
                rmod.maybe_post_compact_message = orig_pcm


if __name__ == "__main__":
    unittest.main()
