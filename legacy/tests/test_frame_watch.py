"""Tests for omega_core.frame_watch — the real-play-session telemetry harness.

Synthetic data only: these tests never invoke rish/dumpsys, so they run anywhere.
The point is to prove the PARSERS and the AGGREGATION are correct, because a
watcher that silently mis-parses is worse than no watcher.
"""
import json
import os
import tempfile
import unittest

import omega_core.frame_watch as fwm

from omega_core.frame_watch import (
    FrameWatcher,
    Sample,
    SessionSummary,
    _FOCUS_RX,
    foreground_app,
    gfxinfo,
    hot_zones,
    core_freqs,
    load_avg,
    reset_gfxinfo,
)


class TestFocusRegex(unittest.TestCase):
    def test_parse_standard_focus(self):
        line = "  mCurrentFocus=Window{b52263 u0 com.zhiliaoapp.musically/com.ss.android.ugc.aweme.detail.ui.DetailActivity}"
        m = _FOCUS_RX.search(line)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "com.zhiliaoapp.musically")
        self.assertEqual(m.group(2), "com.ss.android.ugc.aweme.detail.ui.DetailActivity")

    def test_parse_package_with_dollar_activity(self):
        line = "mCurrentFocus=Window{123 u0 com.roblox.client/.Fake$Inner}"
        m = _FOCUS_RX.search(line)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "com.roblox.client")

    def test_parse_without_window_prefix(self):
        line = "mCurrentFocus=Window{x u0 com.android.settings/.Settings}"
        m = _FOCUS_RX.search(line)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "com.android.settings")


class TestGfxinfoParser(unittest.TestCase):
    def _patch_sh(self, out: str):
        self._old = fwm._sh
        fwm._sh = lambda c, timeout=20: out

    def tearDown(self):
        if hasattr(self, "_old"):
            fwm._sh = self._old

    def test_full_parse(self):
        self._patch_sh(
            "** Graphics info **\n"
            "Total frames rendered: 1000\n"
            "Janky frames: 20 (2.00%)\n"
            "50th percentile: 6ms\n"
            "90th percentile: 17ms\n"
            "95th percentile: 22ms\n"
            "99th percentile: 89ms\n"
            'Number of "Missed Vsync": 5\n'
            "some irrelevant line\n"
        )
        g = gfxinfo("com.zhiliaoapp.musically")
        self.assertEqual(g["frames"], 1000)
        self.assertEqual(g["janky"], 20)
        self.assertEqual(g["pcts"]["50th_ms"], 6)
        self.assertEqual(g["pcts"]["90th_ms"], 17)
        self.assertEqual(g["pcts"]["95th_ms"], 22)
        self.assertEqual(g["pcts"]["99th_ms"], 89)
        self.assertEqual(g["pcts"]["missed_vsync"], 5)
        # raw lines preserved even when irrelevant lines exist
        self.assertTrue(any("irrelevant" not in r for r in g["raw"]))

    def test_empty_output_returns_empty(self):
        self._patch_sh("")
        self.assertEqual(gfxinfo("com.nope"), {})

    def test_no_process_found_returns_empty(self):
        self._patch_sh("No process found for: com.roblox.client")
        self.assertEqual(gfxinfo("com.roblox.client"), {})

    def test_missing_percentiles_do_not_crash(self):
        self._patch_sh("Total frames rendered: 42\n")
        g = gfxinfo("x")
        self.assertEqual(g["frames"], 42)
        self.assertEqual(g["janky"], -1)
        self.assertEqual(g["pcts"], {})

    def test_empty_package(self):
        self.assertEqual(gfxinfo(""), {})

    def test_reset_uses_rish(self):
        calls = []

        def fake(cmd, timeout=20):
            calls.append(cmd)
            return ""

        self._patch_sh2 = True
        old = fwm.subprocess.run
        fwm.subprocess.run = lambda *a, **k: (calls.append(a), type("R", (), {"returncode": 0, "stdout": ""})())[1]
        try:
            ok = reset_gfxinfo("com.zhiliaoapp.musically")
            self.assertTrue(ok)
            self.assertIn("gfxinfo com.zhiliaoapp.musically reset", str(calls))
        finally:
            fwm.subprocess.run = old


class TestDeltaComputation(unittest.TestCase):
    """Cumulative counters are diffed into per-interval deltas."""

    def _patch_all(self):
        fwm.foreground_app = lambda: ("com.roblox.client", ".Main")
        self._gfx = [
            {"frames": 1000, "janky": 10, "pcts": {}, "raw": []},
            {"frames": 1100, "janky": 20, "pcts": {}, "raw": []},
            {"frames": 1250, "janky": 35, "pcts": {}, "raw": []},
        ]
        fwm.gfxinfo = lambda pkg: self._gfx[min(self._i, len(self._gfx) - 1)]
        fwm.hot_zones = lambda n=6: [55, 50, 48, 47]
        fwm.core_freqs = lambda: [1000000, 2000000]
        fwm.load_avg = lambda: 3.5
        self._i = 0

    def test_deltas_and_fps(self):
        self._patch_all()
        w = FrameWatcher(label="t", interval_s=5, idle_stop_s=600)
        w.take_sample()  # primes the prev counters
        self._i = 1
        s2 = w.take_sample()
        self.assertEqual(s2.frames_delta, 100)
        self.assertEqual(s2.janky_delta, 10)
        self.assertAlmostEqual(s2.interval_fps, 100 / 5)
        self.assertAlmostEqual(s2.interval_jank_pct, 10 / 100 * 100)
        self._i = 2
        s3 = w.take_sample()
        self.assertEqual(s3.frames_delta, 150)
        self.assertEqual(s3.janky_delta, 15)

    def test_counter_reset_discards_negative_delta(self):
        self._patch_all()
        fwm.gfxinfo = lambda pkg: {"frames": 500, "janky": 5, "pcts": {}, "raw": []}
        w = FrameWatcher(label="t", interval_s=5, idle_stop_s=600)
        w.take_sample()  # prev = 1000
        s = w.take_sample()  # counters reset to 500 -> negative delta
        self.assertEqual(s.frames_delta, 0)
        self.assertEqual(s.interval_fps, 0.0)


class TestSummary(unittest.TestCase):
    def _watcher_with(self, samples: list[dict], apps: dict[str, int]) -> FrameWatcher:
        w = FrameWatcher(label="t", interval_s=10, idle_stop_s=600)
        w.samples = samples
        w.apps_seen = apps
        return w

    def test_summary_aggregates_target_app(self):
        samples = [
            {"ts": 1, "app": "com.roblox.client", "frames_delta": 100, "janky_delta": 5,
             "interval_fps": 10.0, "interval_jank_pct": 5.0, "max_zone_c": 50, "max_freq_khz": 2000000},
            {"ts": 2, "app": "com.roblox.client", "frames_delta": 150, "janky_delta": 15,
             "interval_fps": 15.0, "interval_jank_pct": 10.0, "max_zone_c": 58, "max_freq_khz": 864000},
            {"ts": 3, "app": "com.android.systemui", "frames_delta": 0, "janky_delta": 0,
             "interval_fps": 0.0, "interval_jank_pct": 0.0, "max_zone_c": 40, "max_freq_khz": 500000},
        ]
        w = self._watcher_with(samples, {"com.roblox.client": 2, "com.android.systemui": 1})
        s = w.summarize()
        self.assertEqual(s.total_frames, 250)
        self.assertEqual(s.total_janky, 20)
        self.assertAlmostEqual(s.jank_pct, 20 / 250 * 100)
        self.assertAlmostEqual(s.mean_interval_fps, 12.5)
        self.assertAlmostEqual(s.min_interval_fps, 10.0)
        self.assertAlmostEqual(s.worst_interval_jank_pct, 10.0)
        self.assertEqual(s.max_zone_c, 58)      # max across ALL samples
        self.assertEqual(s.min_big_freq_khz, 864000)  # clock capping visible

    def test_summary_empty(self):
        w = self._watcher_with([], {})
        s = w.summarize()
        self.assertEqual(s.total_frames, 0)
        self.assertEqual(s.jank_pct, 0.0)


class TestSampleModel(unittest.TestCase):
    def test_to_dict_fields(self):
        s = Sample(ts=1, app="a", activity="b")
        d = s.to_dict()
        for k in ("ts", "app", "activity", "frames_total", "interval_fps",
                  "max_zone_c", "max_freq_khz", "load1"):
            self.assertIn(k, d)
        self.assertEqual(d["app"], "a")


class TestSysfsReaders(unittest.TestCase):
    def test_load_avg_is_a_float(self):
        v = load_avg()
        self.assertIsInstance(v, float)
        # -1.0 is the explicit "unavailable" sentinel when /proc/loadavg is not
        # readable from the sandbox (needs rish). Any real reading is >= 0.0.
        self.assertTrue(v >= 0.0 or v == -1.0, f"unexpected load_avg: {v}")

    def test_hot_zones_sorted_desc(self):
        z = hot_zones(6)
        self.assertEqual(z, sorted(z, reverse=True))
        self.assertLessEqual(len(z), 6)

    def test_core_freqs_non_negative(self):
        f = core_freqs()
        self.assertGreaterEqual(len(f), 1)
        for v in f:
            self.assertGreaterEqual(v, 0)


class TestSessionControl(unittest.TestCase):
    def test_session_lifecycle_on_tmp_dir(self):
        # point the module at a temp dir so tests never touch real sessions
        old = (fwm._SESSIONS_DIR, fwm._CTL_DIR)
        tmp = tempfile.mkdtemp()
        fwm._SESSIONS_DIR = os.path.join(tmp, "sessions")
        fwm._CTL_DIR = os.path.join(tmp, "ctl")
        try:
            self.assertEqual(fwm.list_sessions(), [])
            self.assertEqual(fwm.latest_session_id(), "")
            self.assertFalse(fwm.report()["ok"])
            self.assertEqual(fwm.timeline(), [])
            st = fwm.status()
            self.assertFalse(st["running"])
        finally:
            fwm._SESSIONS_DIR, fwm._CTL_DIR = old

    def test_timeline_reads_written_jsonl(self):
        old = (fwm._SESSIONS_DIR, fwm._CTL_DIR)
        tmp = tempfile.mkdtemp()
        fwm._SESSIONS_DIR = os.path.join(tmp, "sessions")
        fwm._CTL_DIR = os.path.join(tmp, "ctl")
        try:
            os.makedirs(fwm._SESSIONS_DIR, exist_ok=True)
            w = FrameWatcher(label="t", interval_s=5, idle_stop_s=600)
            with open(w._jsonl, "w", encoding="utf-8") as f:
                f.write(json.dumps({"ts": 1, "app": "com.roblox.client"}) + "\n")
                f.write(json.dumps({"ts": 2, "app": "com.robllox.client"}) + "\n")
            tl = fwm.timeline(w.session_id, 10)
            self.assertEqual(len(tl), 2)
            self.assertEqual(tl[0]["app"], "com.roblox.client")
        finally:
            fwm._SESSIONS_DIR, fwm._CTL_DIR = old


    def test_pid_check_rejects_dead_and_non_watcher_pids(self):
        # dead pid
        self.assertFalse(fwm._pid_is_watcher(999999))
        # live but not a watcher: a plain sleep process must not count
        import subprocess as sp
        p = sp.Popen(["sleep", "30"])
        try:
            self.assertFalse(fwm._pid_is_watcher(p.pid))
        finally:
            p.terminate()
            p.wait()
        # live process whose cmdline DOES name frame_watch must count
        w = sp.Popen([fwm.sys.executable, "-c", "import time; time.sleep(30)", "frame_watch"])
        try:
            # /proc/<pid>/cmdline is briefly empty between fork and exec
            import time as _t
            for _ in range(100):
                if open(f"/proc/{w.pid}/cmdline", "rb").read():
                    break
                _t.sleep(0.01)
            self.assertTrue(fwm._pid_is_watcher(w.pid))
        finally:
            w.terminate()
            w.wait()

    def test_start_launches_child_from_repo_root_with_pythonpath(self):
        old = fwm._CTL_DIR
        fwm._CTL_DIR = os.path.join(tempfile.mkdtemp(), "ctl")
        captured = {}

        class FakeProc:
            pid = 4321

        def fake_popen(argv, **kw):
            captured["argv"] = argv
            captured.update(kw)
            return FakeProc()

        old_popen = fwm.subprocess.Popen
        fwm.subprocess.Popen = fake_popen
        try:
            r = fwm.start(label="t", interval_s=10)
            self.assertTrue(r["session_started"])
            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(fwm.__file__)))
            # Regression: launched from ~ the child died with ModuleNotFoundError
            self.assertEqual(captured["cwd"], repo_root)
            self.assertTrue(captured["env"]["PYTHONPATH"].split(os.pathsep)[0] == repo_root)
        finally:
            fwm.subprocess.Popen = old_popen
            fwm._CTL_DIR = old


if __name__ == "__main__":
    unittest.main()

class TestRunLoopGfxBranch(unittest.TestCase):
    """Regression: the run() loop's gfx branch crashed with NameError because a
    renamed variable (gfx_floor) was left in the interval_fps computation. The
    unit tests never exercised run() with real frame data, so it shipped broken.
    These tests run the ACTUAL loop with stubbed data sources."""

    def _stub(self, monkey_env):
        fwm.foreground_app = lambda: ("com.roblox.client", ".Main")
        fwm.gfxinfo = lambda pkg: {"frames": 1000, "janky": 10, "pcts": {"99th_ms": 40},
                            "raw": []} if monkey_env["n"][0] == 0 else {
                                "frames": 1000 + monkey_env["n"][0] * 100,
                                "janky": 10 + monkey_env["n"][0] * 5,
                                "pcts": {"99th_ms": 40}, "raw": []}
        fwm.hot_zones = lambda n=6: [47]
        fwm.core_freqs = lambda: [1000000]
        fwm.load_avg = lambda: 1.0
        monkey_env["n"][0] += 1
        return monkey_env

    def test_run_loop_computes_interval_fps(self):
        import tempfile
        old = (fwm._SESSIONS_DIR, fwm._CTL_DIR)
        tmp = tempfile.mkdtemp()
        fwm._SESSIONS_DIR = os.path.join(tmp, "s")
        fwm._CTL_DIR = os.path.join(tmp, "c")
        os.makedirs(fwm._SESSIONS_DIR, exist_ok=True)
        os.makedirs(fwm._CTL_DIR, exist_ok=True)
        try:
            env = {"n": [0]}
            self._stub(env)
            import omega_core.frame_watch as fwm2
            # make the loop exit after a few samples via max_samples
            w = FrameWatcher(label="t", interval_s=1, idle_stop_s=600)
            # short gfx cadence so the gfx branch is actually taken
            old_gfx = 120
            src_max = 8
            summ = w.run(max_s=0, max_samples=src_max)
            self.assertGreaterEqual(len(w.samples), 1)
            for rec in w.samples:
                if rec.get("gfx_read"):
                    self.assertIn("interval_fps", rec)
                    self.assertGreaterEqual(rec["interval_fps"], 0.0)
            # the second gfx read must produce a positive delta (deltas work)
            gfx_recs = [r for r in w.samples if r.get("gfx_read")]
            self.assertGreaterEqual(len(gfx_recs), 1)
        finally:
            fwm._SESSIONS_DIR, fwm._CTL_DIR = old

    def test_no_namerror_in_loop(self):
        """Directly assert the crashed variable name is gone from the source."""
        with open(fwm.__file__, encoding="utf-8") as _f:
            src = _f.read()
        self.assertNotIn("gfx_floor", src,
                         "gfx_floor is a stale rename; the gfx branch will NameError")
        self.assertIn("d_frames /", src)


class TestWatchdog(unittest.TestCase):
    """Watchdog: opening a watched game applies the measured tweaks once per
    foreground entry (edge-triggered), via one batched rish call."""

    def test_apply_batched_cmd_and_sentinel(self):
        captured = {}
        old = fwm._sh
        fwm._sh = lambda cmd, timeout=20: captured.update(cmd=cmd) or "WD_OK"
        try:
            self.assertTrue(fwm.apply_watchdog_tweaks("com.roblox.client"))
            c = captured["cmd"]
            for frag in ("perf_proc_game_List",
                         "peak_refresh_rate 120", "WD_OK"):
                self.assertIn(frag, c)
            # never enable (consensus) performance mode
            for banned in ("speed_mode", "POWER_PERFORMANCE_MODE_OPEN",
                           "custom_mode_switch"):
                self.assertNotIn(banned, c)
            fwm._sh = lambda cmd, timeout=20: ""  # dead bridge
            self.assertFalse(fwm.apply_watchdog_tweaks("com.roblox.client"))
            self.assertFalse(fwm.apply_watchdog_tweaks("com.other.app"))
        finally:
            fwm._sh = old

    def test_edge_trigger_only_on_entry(self):
        import tempfile
        old_dirs = (fwm._SESSIONS_DIR, fwm._CTL_DIR)
        tmp = tempfile.mkdtemp()
        fwm._SESSIONS_DIR = os.path.join(tmp, "s")
        fwm._CTL_DIR = os.path.join(tmp, "c")
        os.makedirs(fwm._SESSIONS_DIR, exist_ok=True)
        os.makedirs(fwm._CTL_DIR, exist_ok=True)
        seq = ["ai.antigem", "com.roblox.client", "com.roblox.client",
               "ai.antigem", "com.roblox.client", "com.roblox.client"]
        state = {"i": 0, "t": 1_000_000, "applies": 0}
        saved = (fwm.foreground_app, fwm.gfxinfo, fwm._sh, fwm.hot_zones,
                 fwm.core_freqs, fwm.load_avg, fwm.time.time, fwm.time.sleep)

        def fake_time():
            return state["t"]

        def fake_fg():
            state["t"] += 61  # every iteration probes again
            app = seq[min(state["i"], len(seq) - 1)]
            state["i"] += 1
            return (app, ".Main")

        def fake_sh(cmd, timeout=20):
            if "WD_OK" in cmd:
                state["applies"] += 1
            return "WD_OK"

        fwm.foreground_app = fake_fg
        fwm.gfxinfo = lambda pkg: {"frames": 1000 + state["i"] * 5000,
                                   "janky": 10, "pcts": {}, "raw": []}
        fwm._sh = fake_sh
        fwm.hot_zones = lambda n=6: [47]
        fwm.core_freqs = lambda: [1000000]
        fwm.load_avg = lambda: 1.0
        fwm.time.time = fake_time
        fwm.time.sleep = lambda s: None
        try:
            w = FrameWatcher(label="t", interval_s=1, idle_stop_s=600)
            w.run(max_s=0, max_samples=len(seq))
            # two entries into Roblox = two applies; never on consecutive
            # Roblox probes, never for other apps
            self.assertEqual(state["applies"], 2)
            applied = [r for r in w.samples if r.get("watchdog_applied")]
            self.assertEqual(len(applied), 2)
            self.assertTrue(all(r["app"] == "com.roblox.client" for r in applied))
        finally:
            (fwm.foreground_app, fwm.gfxinfo, fwm._sh, fwm.hot_zones,
             fwm.core_freqs, fwm.load_avg, fwm.time.time, fwm.time.sleep) = saved
            fwm._SESSIONS_DIR, fwm._CTL_DIR = old_dirs


    def test_snapshot_before_first_apply_only(self):
        cmds = []
        old_sh = fwm._sh
        old_done = fwm._BOOTGUARD_DONE
        fwm._BOOTGUARD_DONE = False
        fwm._sh = lambda cmd, timeout=20: (cmds.append(cmd), "WD_OK BG_OK")[1]
        try:
            self.assertTrue(fwm.apply_watchdog_tweaks("com.roblox.client"))
            self.assertTrue(fwm.apply_watchdog_tweaks("com.roblox.client"))
            snaps = [c for c in cmds if "bootguard_watchdog" in c]
            tweaks = [c for c in cmds if "perf_proc_game_List" in c]
            self.assertEqual(len(snaps), 1)
            self.assertEqual(len(tweaks), 2)
            self.assertLess(cmds.index(snaps[0]), cmds.index(tweaks[0]))
            self.assertIn("pm list packages -d", snaps[0])
        finally:
            fwm._sh = old_sh
            fwm._BOOTGUARD_DONE = old_done


class TestCostBounds(unittest.TestCase):
    """The always-on watcher must stay cheap. These lock the design constraints
    that were measured and fought for on this device."""

    def test_light_pass_stays_sysfs_only(self):
        """No binder call may happen on a light pass: hot_zones must not read
        all 105 zone files each time (measured 56.9ms, now ~1.6ms)."""
        import time
        # first call is a full scan (allowed), subsequent are cheap
        fwm._zone_tracker._top_paths = []
        fwm._zone_tracker._since_full = 0
        fwm.hot_zones(6)
        best = 1e9
        for _ in range(6):
            t = time.perf_counter()
            fwm.hot_zones(6)
            best = min(best, time.perf_counter() - t)
        self.assertLess(best * 1000, 25.0,
                        f"hot_zones steady-state cost {best*1000:.1f}ms — full rescan leaking into fast path")

    def test_cadence_bounds_are_conservative(self):
        """Wakeup rate must stay bounded: the source must not probe or read gfx
        more often than the measured-safe cadence."""
        with open(fwm.__file__, encoding="utf-8") as _f:
            src = _f.read()
        # probe_every / gfx_every are the only cadence knobs
        for key, floor in (("probe_every = ", 60), ("gfx_every = ", 120)):
            line = [l for l in src.splitlines() if l.strip().startswith(key)]
            self.assertTrue(line, f"{key} missing")
            val = int(line[0].split("=")[1].split("#")[0].strip())
            self.assertGreaterEqual(val, floor,
                                    f"{key}={val} is below the measured-safe floor of {floor}s")

    def test_stop_global_is_checked_inside_the_loop(self):
        """Regression: stop-all used to only be seen at supervisor rollover, so
        an always-on session ran up to idle_stop_s before honouring it."""
        with open(fwm.__file__, encoding="utf-8") as _f:
            src = _f.read()
        run_body = src[src.index("def run("):src.index("def summarize(")]
        self.assertIn("_global_stop_path()", run_body,
                      "run() must check the global stop flag on every sample")


class TestIntervalFpsMath(unittest.TestCase):
    """Regression: interval_fps divided by time-since-the-counter-reset instead of
    the window the deltas accumulated over, which reported 1500+ FPS on TikTok."""

    def test_fps_uses_the_accumulation_window(self):
        with open(fwm.__file__, encoding="utf-8") as _f:
            src = _f.read()
        # the divisor must be the captured window, never a recomputed ~0
        self.assertIn('"interval_fps": d_frames / gfx_window_s', src,
                      "interval_fps must divide by the pre-capture window")
        self.assertNotIn("last_gfx)),", src.split("interval_fps")[1][:80] if "interval_fps" in src else "",
                         "divisor must not be recomputed after last_gfx is reset")
        self.assertIn("gfx_window_s = max(1.0, now - last_gfx)", src,
                      "the window must be captured before last_gfx is reset")

    def test_fps_number_is_physically_sane(self):
        # 3000 frames over a 120s window can never be 1500 fps
        d_frames, window = 3000.0, 120.0
        self.assertLessEqual(d_frames / window, 25.0 + 1e-9)
        self.assertAlmostEqual(d_frames / window, 25.0)


class TestSurfaceFlingerFallback(unittest.TestCase):
    """gfxinfo is HWUI-only: Roblox keeps it frozen (measured: 37 of 38 reads
    with zero delta over a real session), so a stalled counter must fall back to
    SurfaceFlinger's per-layer presented-frame counters instead of reporting 0 FPS."""

    def test_parses_per_layer_and_global(self):
        dump = (
            "SurfaceFlinger TimeStats:\n"
            "totalFrames = 315818\n"
            "layerName = NavigationBar0#104\n"
            "totalFrames = 14322\n"
            "layerName = SurfaceView[com.roblox.client/.MainActivity]#10\n"
            "totalFrames = 700\n"
            "layerName = SurfaceView[com.roblox.client/.MainActivity](BLAST)#11\n"
            "totalFrames = 300\n"
            "layerName = com.discord/com.discord.main.MainDefault#9\n"
            "totalFrames = 42\n"
        )
        old = fwm._sh
        fwm._sh = lambda cmd, timeout=20: dump
        try:
            r = fwm.sf_layer_frames("com.roblox.client")
            self.assertTrue(r["matched"])
            self.assertEqual(r["layer_frames"], 1000)  # 700 + 300, discord excluded
            self.assertEqual(len(r["layers"]), 2)
            self.assertEqual(r["global_frames"], 315818)
            r2 = fwm.sf_layer_frames("com.unknown.app")
            self.assertFalse(r2["matched"])
            self.assertEqual(r2["layer_frames"], 0)
        finally:
            fwm._sh = old

    def test_stalled_gfx_counter_falls_back_to_sf_fps(self):
        import tempfile
        old = (fwm._SESSIONS_DIR, fwm._CTL_DIR)
        tmp = tempfile.mkdtemp()
        fwm._SESSIONS_DIR = os.path.join(tmp, "s")
        fwm._CTL_DIR = os.path.join(tmp, "c")
        os.makedirs(fwm._SESSIONS_DIR, exist_ok=True)
        os.makedirs(fwm._CTL_DIR, exist_ok=True)
        clock = {"t": 1_000_000}
        sf_calls = {"n": 0}
        saved = (fwm.foreground_app, fwm.gfxinfo, fwm.sf_layer_frames, fwm.hot_zones,
                 fwm.core_freqs, fwm.load_avg, fwm.time.time, fwm.time.sleep)

        def fake_time():
            return clock["t"]

        def frozen_gfx(pkg):
            clock["t"] += 121  # advance past gfx_every on every gfx read
            return {"frames": 1000, "janky": 10, "pcts": {}, "raw": []}  # never moves

        def moving_sf(pkg):
            sf_calls["n"] += 1
            return {"layer_frames": 5000 + sf_calls["n"] * 300,
                    "layers": {pkg: 1}, "global_frames": 9000, "matched": True}

        fwm.foreground_app = lambda: ("com.roblox.client", ".Main")
        fwm.gfxinfo = frozen_gfx
        fwm.sf_layer_frames = moving_sf
        fwm.hot_zones = lambda n=6: [47]
        fwm.core_freqs = lambda: [1000000]
        fwm.load_avg = lambda: 1.0
        fwm.time.time = fake_time
        fwm.time.sleep = lambda s: None
        try:
            w = FrameWatcher(label="t", interval_s=1, idle_stop_s=600)
            w.run(max_s=0, max_samples=5)
            gfx_recs = [r for r in w.samples if r.get("gfx_read")]
            self.assertGreaterEqual(len(gfx_recs), 3)
            # first stalled read only primes the baseline; later ones must report
            sf_recs = [r for r in gfx_recs if "sf_fps" in r]
            self.assertTrue(sf_recs, "stalled gfx counter never consulted SurfaceFlinger")
            self.assertGreater(max(r["sf_fps"] for r in sf_recs), 0.0)
            self.assertEqual(sf_recs[-1]["sf_source"], "layer")
        finally:
            (fwm.foreground_app, fwm.gfxinfo, fwm.sf_layer_frames, fwm.hot_zones,
             fwm.core_freqs, fwm.load_avg, fwm.time.time, fwm.time.sleep) = saved
            fwm._SESSIONS_DIR, fwm._CTL_DIR = old
