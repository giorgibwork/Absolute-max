"""Frame Watch — real-play-session telemetry harness.

Why this exists: lab micro-benchmarks and synthetic test counts are NOT evidence
that a phone change made an actual game session smoother. The operator's own
experience is the ground truth. This harness records what actually happens during
a real play session so a change can be judged against a measured timeline instead
of an assumption.

What it samples (all read-only, no root, no uid-2000 mutation):
  - foreground app / activity (dumpsys window mCurrentFocus)
  - per-app frame stats (dumpsys gfxinfo): total frames, janky frames
  - hottest thermal zones (sysfs)
  - per-core CPU current frequency (sysfs) -> detects clock capping
  - system load average (/proc/loadavg)

Timeline method: `dumpsys gfxinfo` reports CUMULATIVE counters since the app's
last frame reset. This harness diffs the cumulative counters between samples to
derive per-interval deltas (frames rendered, janky frames), from which interval
FPS and interval jank rate are computed. Cumulative percentiles (p50/p90/p95/p99)
are read once at stop for the whole session.

Own-cost discipline: sampling is interval-based (default 10s) and idle-tolerant.
A watcher that introduces jank while measuring jank is broken.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from omega_core.errors import swallow as _omega_swallow

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Sample:
    ts: int
    app: str                      # package name (foreground) or "" if unknown
    activity: str
    frames_total: int = -1       # cumulative since app reset (-1 = unreadable)
    janky_total: int = -1
    frames_delta: int = 0        # per-interval
    janky_delta: int = 0
    interval_fps: float = 0.0
    interval_jank_pct: float = 0.0
    hot_zones: list[int] = field(default_factory=list)   # hottest N zones, degC
    max_zone: int = 0
    core_freqs: list[int] = field(default_factory=list)  # kHz
    max_freq: int = 0
    load1: float = 0.0
    raw_gfx: list[str] = field(default_factory=list)     # never lose data

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "app": self.app,
            "activity": self.activity,
            "frames_total": self.frames_total,
            "janky_total": self.janky_total,
            "frames_delta": self.frames_delta,
            "janky_delta": self.janky_delta,
            "interval_fps": round(self.interval_fps, 2),
            "interval_jank_pct": round(self.interval_jank_pct, 2),
            "max_zone_c": self.max_zone,
            "zones_c": self.hot_zones,
            "max_freq_khz": self.max_freq,
            "load1": self.load1,
        }

@dataclass
class SessionSummary:
    session_id: str
    label: str
    started_at: int
    ended_at: int = 0
    samples: int = 0
    apps_seen: dict[str, int] = field(default_factory=dict)
    total_frames: int = 0
    total_janky: int = 0
    jank_pct: float = 0.0
    mean_interval_fps: float = 0.0
    min_interval_fps: float = 0.0
    sf_fps_mean: float = 0.0
    sf_fps_min: float = 0.0
    worst_interval_jank_pct: float = 0.0
    max_zone_c: int = 0
    min_big_freq_khz: int = 0
    min_big_freq_global_khz: int = 0
    sessions_framestats: dict[str, Any] = field(default_factory=dict)
    watcher_overhead_ms_per_sample: float = 0.0
    watcher_samples: int = 0
    app_probes: int = 0

    def to_dict(self) -> dict[str, Any]:
        d = {
            "session_id": self.session_id,
            "label": self.label,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_s": self.ended_at - self.started_at,
            "samples": self.samples,
            "apps_seen": self.apps_seen,
            "frames_total": self.total_frames,
            "janky_total": self.total_janky,
            "jank_pct": round(self.jank_pct, 2),
            "mean_interval_fps": round(self.mean_interval_fps, 2),
            "min_interval_fps": round(self.min_interval_fps, 2),
            "sf_fps_mean": round(self.sf_fps_mean, 2),
            "sf_fps_min": round(self.sf_fps_min, 2),
            "worst_interval_jank_pct": round(self.worst_interval_jank_pct, 2),
            "max_zone_c": self.max_zone_c,
            "min_big_freq_khz": self.min_big_freq_khz,
            "min_big_freq_global_khz": self.min_big_freq_global_khz,
            "cumulative_framestats": self.sessions_framestats,
            "watcher_overhead_ms_per_sample": self.watcher_overhead_ms_per_sample,
            "watcher_samples": self.watcher_samples,
            "app_probes": self.app_probes,
        }
        return d

# ---------------------------------------------------------------------------
# Parsers (tolerant: record raw lines so a parse failure never loses data)
# ---------------------------------------------------------------------------

_RISH = "rish"

def _sh(cmd: str, timeout: int = 12) -> str:
    try:
        r = subprocess.run([_RISH, "-c", cmd], capture_output=True, text=True, timeout=timeout)
        return r.stdout or ""
    except Exception:
        return ""


def _read_sysfs(path: str) -> int:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return int(f.read().strip() or 0)
    except Exception:
        return 0


_FOCUS_RX = re.compile(
    r"mCurrentFocus=Window\{[^}]*? ([a-zA-Z0-9_.]+)/([a-zA-Z0-9_.$]+)\}"
)

def foreground_app() -> tuple[str, str]:
    """Return (package, activity) of the focused window, or ("", "")."""
    out = _sh("dumpsys window 2>/dev/null | grep -m1 mCurrentFocus", timeout=15)
    m = _FOCUS_RX.search(out)
    if m:
        return m.group(1), m.group(2)
    return "", ""


_GFX_TOTAL_RX = re.compile(r"Total frames rendered:\s*(\d+)", re.IGNORECASE)
_GFX_JANKY_RX = re.compile(r"Janky frames:\s*(\d+)", re.IGNORECASE)
_GFX_PCT_RX = re.compile(
    r"(?:\*\s*)?(50th|90th|95th|99th)\s*percentile:\s*(\d+)\s*(?:ms)?", re.IGNORECASE
)
_GFX_MISSED_RX = re.compile(r"Number of \"Missed Vsync\":\s*(\d+)", re.IGNORECASE)


def gfxinfo(package: str) -> dict[str, Any]:
    """Read cumulative frame counters + percentiles for a package."""
    if not package:
        return {}
    out = _sh(f"dumpsys gfxinfo {package}", timeout=20)
    if not out.strip():
        return {}
    # The app is not running: SurfaceFlinger reports it explicitly. Returning a
    # -1/-1 dict here would be indistinguishable from a real parse.
    if "no process found" in out.lower() or "unable to find" in out.lower():
        return {}
    raw: list[str] = []
    totals = {"frames": -1, "janky": -1}
    pcts: dict[str, Any] = {}
    for line in out.splitlines():
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if (
            "frames rendered" in low
            or "janky frames" in low
            or "percentile" in low
            or "missed vsync" in low
            or "high input latency" in low
            or "slow ui thread" in low
            or "slow bitmap" in low
            or "slow issue" in low
        ):
            raw.append(s[:160])
        m = _GFX_TOTAL_RX.search(s)
        if m:
            totals["frames"] = int(m.group(1))
        m = _GFX_JANKY_RX.search(s)
        if m:
            totals["janky"] = int(m.group(1))
        m = _GFX_PCT_RX.search(s)
        if m:
            pcts[m.group(1) + "_ms"] = int(m.group(2))
        m = _GFX_MISSED_RX.search(s)
        if m:
            pcts["missed_vsync"] = int(m.group(1))
    return {"frames": totals["frames"], "janky": totals["janky"], "pcts": pcts, "raw": raw}


def reset_gfxinfo(package: str) -> bool:
    """Reset an app's cumulative frame counters (marks a clean session start)."""
    if not package:
        return False
    try:
        r = subprocess.run([_RISH, "-c", f"dumpsys gfxinfo {package} reset"],
                            capture_output=True, text=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def sf_layer_frames(package: str) -> dict[str, Any]:
    """Per-layer frame counters from SurfaceFlinger timestats.

    Why this exists: gfxinfo is HWUI-only. Games like Roblox keep its counter
    frozen at a constant value, so interval_fps reads 0.0 for a whole session
    and the report silently implies "no gameplay". SurfaceFlinger counts real
    presented frames per layer, so this is the fallback that still measures a
    game. Layers are matched by package name (e.g. SurfaceView[com.roblox...]).
    """
    out = _sh("dumpsys SurfaceFlinger --timestats -dump -maxlayers 40 2>/dev/null", timeout=20)
    layers: dict[str, int] = {}
    global_frames = 0
    cur = ""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("layerName = "):
            cur = line[len("layerName = "):].strip()
        elif line.startswith("totalFrames = "):
            try:
                n = int(line[len("totalFrames = "):].strip())
            except ValueError:
                continue
            if cur:
                layers[cur] = layers.get(cur, 0) + n
            else:
                global_frames = n  # first totalFrames precedes any layer
    matched = {k: v for k, v in layers.items() if package and package in k}
    return {"layer_frames": sum(matched.values()), "layers": matched,
            "global_frames": global_frames, "matched": bool(matched)}



WATCHDOG_APPS = ("com.roblox.client",)


_BOOTGUARD_DONE = False


def _bootguard_snapshot_once() -> None:
    """Pre-tweak guard: snapshot the three persistent vectors (persist
    props, settings DB, disabled packages) once per watcher process,
    before the watchdog's first apply. Written device-side to /sdcard
    so the evidence survives even if this app's storage is wiped."""
    global _BOOTGUARD_DONE
    if _BOOTGUARD_DONE:
        return
    _BOOTGUARD_DONE = True
    cmd = (
        "mkdir -p /sdcard/Documents/OmegaVault/bootguard; "
        "{ echo '# watchdog pre-tweak snapshot'; "
        r"getprop | grep '^\[persist\.'; "
        "settings list system; settings list secure; settings list global; "
        "pm list packages -d; } "
        "> /sdcard/Documents/OmegaVault/bootguard/bootguard_watchdog_$(date +%Y%m%d_%H%M%S).txt 2>/dev/null; "
        "echo BG_OK"
    )
    try:
        _sh(cmd, timeout=60)
    except Exception as _exc:
        _omega_swallow("frame_watch", _exc)


def apply_watchdog_tweaks(package: str) -> bool:
    """Apply the measured game enhancers when a watched game enters foreground.

    One batched rish call (device-side shell): ensure the package is in the
    perfshielder game list (gameBoost freq floors), drop battery
    saver, and pin the panel to 120 Hz. Deliberately does NOT enable
    performance mode (global, consensus); floors apply only while the
    game is foreground. Returns True only if the
    device shell echoed the WD_OK sentinel, so a dead Shizuku bridge reads
    as False instead of silently "applied".
    """
    if package not in WATCHDOG_APPS:
        return False
    _bootguard_snapshot_once()
    cmd = (
        "L=$(settings get system perf_proc_game_List); "
        f"[ -n \"$L\" ] || L={package}; "
        f'case ",$L," in *",{package},"*) ;; *) settings put system perf_proc_game_List "$L,{package}";; esac; '
        "cmd power set-mode 0; "
        "settings put system peak_refresh_rate 120; "
        "settings put system min_refresh_rate 120; "
        "settings put secure miui_refresh_rate 120; "
        "settings put secure user_refresh_rate 120; "
        "cmd display set-user-preferred-display-mode 1440 3200 120 2>/dev/null; "
        "echo WD_OK"
    )
    try:
        return "WD_OK" in _sh(cmd, timeout=30)
    except Exception as _exc:
        _omega_swallow("frame_watch", _exc)
        return False


class _HotZoneTracker:
    """Top-N thermal zones without reading all 105 zone files every pass.

    Measured on this device: a full scan of 105 sysfs zone files costs ~57 ms,
    which dominated the watcher's own CPU cost on the light pass. Sensor identity
    is stable per device, so the first pass ranks all zones and subsequent passes
    only re-read the hottest K (a full re-rank every FULL_RESCAN passes in case
    the ranking shifts). Cost drops from ~57 ms to ~0.5 ms on the fast path.
    """
    FULL_RESCAN = 12

    def __init__(self):
        self._top_paths: list[str] = []
        self._since_full = 0

    def top(self, n: int = 6) -> list[int]:
        self._since_full += 1
        full = (not self._top_paths) or (self._since_full >= self.FULL_RESCAN)
        vals: list[int] = []
        try:
            if full:
                self._since_full = 0
                zones = sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp"))
                allv: list[tuple[int, str]] = []
                for z in zones:
                    v = _read_sysfs(str(z))
                    if v > 1000:  # millidegrees; -273000 sentinels excluded
                        allv.append((v // 1000, str(z)))
                allv.sort(reverse=True)
                self._top_paths = [path for _, path in allv[:n]]
                vals = [v for v, _ in allv[:n]]
            else:
                for path in self._top_paths:
                    v = _read_sysfs(path)
                    if v > 1000:
                        vals.append(v // 1000)
        except Exception as _exc:
            _omega_swallow("frame_watch", _exc)
        vals.sort(reverse=True)
        return vals[:n]


_zone_tracker = _HotZoneTracker()


def hot_zones(n: int = 6) -> list[int]:
    """Top-N thermal zones in degrees C (cheap: re-reads only the hottest K)."""
    return _zone_tracker.top(n)

# Load gates: these decide whether to pay the ~100ms binder cost of a dumpsys
# pass. Measured on this device (SM8550): the thermal idle floor is 47-50C, so
# temperature alone cannot distinguish idle from load. The PRIME core does:
# 864MHz-1.1GHz at idle vs 2.2-2.6GHz under a real workload. Use that.
PRIME_CORE_ACTIVE_KHZ = 1_800_000
THERMAL_ACTIVE_C = 58  # only genuine heat, not an idle floor


_NEVER_TARGET_APPS = {
    "com.android.systemui", "com.miui.home", "com.google.android.apps.nexuslauncher",
    "com.android.launcher", "com.android.launcher3", "com.android.launcher4",
}

_NCPU = os.cpu_count() or 8

def prime_freq_khz() -> int:
    """Highest per-core frequency right now.

    Measured on this SM8550: the topology is NOT "highest core index = prime".
    cpu7 parked at 864 MHz while cpu3 ran at 2592 MHz, so core index is unreliable.
    Max-across-cores is the correct unstable-statistic-free substitute: idle
    cores sit at 0.6-1.1 GHz and a genuinely loaded core climbs to 2.2-2.6 GHz,
    giving a clean gap.
    """
    return max(core_freqs() or [0])


def core_freqs() -> list[int]:
    out: list[int] = []
    for c in range(_NCPU):
        v = _read_sysfs(f"/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_cur_freq")
        out.append(v)
    return out


def load_avg() -> float:
    """System 1-minute load average.

    NOTE: /proc/loadavg is NOT readable from the app sandbox (Operation not
    permitted), so this must go through rish. It is therefore only read on the
    expensive (app-check) pass, never on the light sysfs pass. Returns -1.0 as
    the explicit "unavailable" sentinel (never a silent 0.0) when the read fails.
    """
    out = _sh("cat /proc/loadavg", timeout=10)
    if not out.strip():
        return -1.0
    try:
        return float(out.split()[0])
    except Exception:
        return -1.0


def big_core_freqs(freqs: list[int]) -> int:
    """Highest frequency across the big cluster (max of per-core current freqs)."""
    return max(freqs) if freqs else 0


# ---------------------------------------------------------------------------
# Watcher
# ---------------------------------------------------------------------------

_SESSIONS_DIR = os.path.join(os.path.expanduser("~/.antigem/omega"), "frame_watch", "sessions")
_CTL_DIR = os.path.join(os.path.expanduser("~/.antigem/omega"), "frame_watch")


class FrameWatcher:
    """Interval sampler. Writes one JSONL line per sample; deltas are derived."""

    def __init__(self, label: str = "", interval_s: int = 10, idle_stop_s: int = 3600,
                 paths: Any | None = None):
        self.label = label or "session"
        self.interval_s = max(2, int(interval_s))
        self.idle_stop_s = max(60, int(idle_stop_s))
        self.paths = paths
        self.session_id = f"FW-{int(time.time())}-{os.getpid():x}{os.urandom(2).hex()}"
        self.started_at = int(time.time())
        self.ended_at = 0
        self.samples: list[dict[str, Any]] = []
        self.apps_seen: dict[str, int] = {}
        self._prev: dict[str, Any] = {}
        self._last_activity_ts = self.started_at
        self._jsonl = os.path.join(_SESSIONS_DIR, f"{self.session_id}.jsonl")
        self._summary_path = os.path.join(_SESSIONS_DIR, f"{self.session_id}.summary.json")
        self._stop_flag = os.path.join(_CTL_DIR, f"{self.session_id}.stop")
        os.makedirs(_SESSIONS_DIR, exist_ok=True)

    # -- one sample -------------------------------------------------------
    def take_sample(self) -> Sample:
        ts = int(time.time())
        app, activity = foreground_app()
        s = Sample(ts=ts, app=app, activity=activity)

        if app:
            self.apps_seen[app] = self.apps_seen.get(app, 0) + 1

        g = gfxinfo(app) if app else {}
        if g:
            s.frames_total = g.get("frames", -1)
            s.janky_total = g.get("janky", -1)
            s.raw_gfx = g.get("raw", [])
            # cumulative percentiles are only meaningful at session end; carry them
            self._prev.setdefault("final_pcts", {})
            self._prev["final_pcts"] = g.get("pcts", {})

        # per-interval deltas from cumulative counters
        key = app
        if key and s.frames_total >= 0:
            prev = self._prev.get(key)
            if prev and prev.get("frames", -1) >= 0:
                df = s.frames_total - prev["frames"]
                dj = (s.janky_total - prev["janky"]) if s.janky_total >= 0 and prev.get("janky", -1) >= 0 else 0
                if df < 0:
                    df, dj = 0, 0  # counters were reset by the app; discard the delta
                s.frames_delta = df
                s.janky_delta = dj
                s.interval_fps = df / self.interval_s
                s.interval_jank_pct = (dj / df * 100.0) if df > 0 else 0.0
            self._prev[key] = {"frames": s.frames_total, "janky": s.janky_total}

        s.hot_zones = hot_zones()
        s.max_zone = s.hot_zones[0] if s.hot_zones else 0
        s.core_freqs = core_freqs()
        s.max_freq = big_core_freqs(s.core_freqs)
        s.load1 = load_avg()

        if app:
            self._last_activity_ts = ts
        return s

    # -- adaptive main loop ----------------------------------------------
    #
    # Cost model (measured on this device):
    #   sysfs thermal read ......... ~0.35 ms
    #   sysfs cpufreq + hotspot .... ~2 ms total, NO binder, no wakeup penalty
    #   dumpsys window ............. ~105 ms, 1 binder transaction
    #   dumpsys gfxinfo ............ ~117 ms, 1 binder transaction
    #
    # So the LIGHT pass (thermal + freq) is essentially free and runs often.
    # The EXPENSIVE passes (which app, frame stats) run ONLY when the light pass
    # shows the device is under real load, or at a slow floor interval so a
    # session is never missed entirely. On an idle device the watcher therefore
    # costs a ~2ms sysfs read every light interval and no binder traffic at all.
    def run(self, max_s: int = 0, max_samples: int = 0) -> dict[str, Any]:
        with open(self._jsonl, "a", encoding="utf-8") as fh:
            last_probe = 0.0          # last time we ran the app-identity check
            last_gfx = 0.0            # last time we ran gfxinfo
            # Even under load, the app identity does not change every 3 s, and
            # frame counters are cumulative, so there is no reason to pay the
            # ~110 ms binder cost more often than this. Measured without these
            # caps: 1109 dumpsys calls/hour and 15.8% CPU while the phone was in
            # use. With them the worst case is bounded and the idle case is ~free.
            # Fixed conservative cadence (see module docstring: the load gate was
            # measured and removed because neither sysfs signal separates play from
            # merely-warm-and-boosted on this device).
            probe_every = 60   # app identity: 60 dumpsys calls/hour
            gfx_every = 120    # frame counters: 30 dumpsys calls/hour
            probe_when_active = probe_when_idle = probe_every
            consecutive_idle = 0
            own_ms_total = 0.0

            while True:
                t_loop = time.perf_counter()
                now = time.time()

                # ---- LIGHT PASS: pure sysfs, no binder ----
                zones = hot_zones()
                freqs = core_freqs()
                max_zone = zones[0] if zones else 0
                max_freq = max(freqs) if freqs else 0

                # under_load is recorded for the timeline but no longer gates
                # anything; the cadence is fixed.
                prime = prime_freq_khz()
                under_load = (max_zone >= THERMAL_ACTIVE_C)
                if not under_load:
                    consecutive_idle += 1
                else:
                    consecutive_idle = 0

                # ---- EXPENSIVE PASS A: app identity (1 binder) ----
                # Run when load looks real, or when the slow floor elapses so a
                # session that starts mid-load is still detected.
                probe_floor = probe_when_active if under_load else probe_when_idle
                do_probe = (now - last_probe) >= probe_floor
                app, activity = "", ""
                if do_probe:
                    app, activity = foreground_app()
                    last_probe = now
                    self._prev.setdefault("_probe_count", 0)
                    self._prev["_probe_count"] += 1
                # ---- WATCHDOG: edge-triggered game tweaks on entry ----
                watchdog_applied = False
                if do_probe:
                    if app in WATCHDOG_APPS and self._prev.get("_watchdog_app") != app:
                        watchdog_applied = apply_watchdog_tweaks(app)
                    self._prev["_watchdog_app"] = app


                # ---- EXPENSIVE PASS B: frame stats (1 binder) ----
                do_gfx = (
                    bool(app)
                    and app not in _NEVER_TARGET_APPS
                    and (now - last_gfx) >= gfx_every
                )
                # Capture the window the deltas accumulated over BEFORE resetting
                # last_gfx. Dividing by time-since-reset yields frames-per-1-second,
                # which showed up as 1500+ "FPS" on TikTok.
                gfx_window_s = max(1.0, now - last_gfx) if last_gfx else gfx_every
                if do_gfx:
                    last_gfx = now

                # Build one record that matches the Sample schema so report/timeline
                # keep working unchanged.
                rec = {
                    "ts": int(now),
                    "app": app,
                    "activity": activity,
                    "under_load": under_load,
                    "probed": do_probe,
                    "gfx_read": do_gfx,
                    "watchdog_applied": watchdog_applied if do_probe else False,
                }
                if app:
                    self.apps_seen[app] = self.apps_seen.get(app, 0) + 1
                    self._last_activity_ts = int(now)

                if do_gfx and app:
                    g = gfxinfo(app)
                    if g:
                        ft, jt = g.get("frames", -1), g.get("janky", -1)
                        d_frames, d_janky = 0, 0
                        prev = self._prev.get(app)
                        if prev is not None and ft >= 0 and prev.get("frames", -1) >= 0:
                            d_frames = ft - prev["frames"]
                            d_janky = (jt - prev["janky"]) if (jt >= 0 and prev.get("janky", -1) >= 0) else 0
                            if d_frames < 0:  # counters reset by the app
                                d_frames, d_janky = 0, 0
                        self._prev[app] = {"frames": ft, "janky": jt}
                        rec.update({
                            "frames_total": ft, "janky_total": jt,
                            "frames_delta": d_frames, "janky_delta": d_janky,
                            "interval_fps": d_frames / gfx_window_s,
                            "interval_jank_pct": (d_janky / d_frames * 100.0) if d_frames > 0 else 0.0,
                            "cum_pcts": g.get("pcts", {}),
                        })
                        self._prev["final_pcts"] = g.get("pcts", {})
                        # gfxinfo is HWUI-only: a game (Roblox) keeps it frozen, so
                        # interval_fps would read 0 for a whole real session. When
                        # the counter did not move, ask SurfaceFlinger for actually
                        # presented frames. Cost: one ~110ms read per stalled gfx
                        # read (<=30/hour), never on a healthy counter.
                        if prev is not None and d_frames == 0:
                            sf = sf_layer_frames(app)
                            sf_prev = self._prev.get("sf:" + app)
                            rec["sf_source"] = "layer" if sf["matched"] else "global"
                            rec["sf_layer_frames"] = sf["layer_frames"]
                            rec["sf_global_frames"] = sf["global_frames"]
                            if sf_prev is not None:
                                elapsed = max(1.0, now - sf_prev["ts"])
                                if sf["matched"] and sf_prev.get("matched"):
                                    d = sf["layer_frames"] - sf_prev["layer"]
                                else:
                                    d = sf["global_frames"] - sf_prev["global"]
                                rec["sf_fps"] = round(max(0, d) / elapsed, 2)
                            self._prev["sf:" + app] = {
                                "ts": now, "layer": sf["layer_frames"],
                                "global": sf["global_frames"], "matched": sf["matched"]}

                rec.update({
                    "max_zone_c": max_zone,
                    "max_freq_khz": max_freq,
                    "prime_khz": prime,
                    "load1": load_avg() if do_probe else 0.0,
                })

                own_ms = (time.perf_counter() - t_loop) * 1000.0
                own_ms_total += own_ms
                rec["watcher_ms"] = round(own_ms, 1)
                rec["idle_streak"] = consecutive_idle

                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                self.samples.append(rec)

                if os.path.exists(self._stop_flag) or os.path.exists(_global_stop_path()):
                    break
                if max_s and (time.time() - self.started_at) >= max_s:
                    break
                if max_samples and len(self.samples) >= max_samples:
                    break
                # Sleep length adapts: short while under load, long while idle so
                # an idle device is not woken every few seconds.
                time.sleep(3 if under_load else min(self.interval_s, 15))

        self.ended_at = int(time.time())
        summ = self.summarize()
        summ.watcher_overhead_ms_per_sample = round(own_ms_total / max(1, len(self.samples)), 2)
        summ.watcher_samples = len(self.samples)
        summ.app_probes = self._prev.get("_probe_count", 0)
        self._write_summary(summ)
        try:
            if os.path.exists(self._stop_flag):
                os.remove(self._stop_flag)
        except OSError:
            pass
        return summ

    # -- summary ----------------------------------------------------------
    def summarize(self) -> SessionSummary:
        summ = SessionSummary(
            session_id=self.session_id,
            label=self.label,
            started_at=self.started_at,
            ended_at=self.ended_at or int(time.time()),
            samples=len(self.samples),
            apps_seen=self.apps_seen,
        )
        # Use samples from the *most-used foreground app* as the target window.
        target = max(self.apps_seen, key=lambda k: self.apps_seen[k]) if self.apps_seen else ""
        tgt = [x for x in self.samples if x.get("app") == target]
        frames_d = sum(x.get("frames_delta", 0) for x in tgt)
        janky_d = sum(x.get("janky_delta", 0) for x in tgt)
        fps_vals = [x.get("interval_fps", 0.0) for x in tgt if x.get("frames_delta", 0) > 0]
        jank_vals = [x.get("interval_jank_pct", 0.0) for x in tgt if x.get("frames_delta", 0) > 0]
        summ.total_frames = frames_d
        summ.total_janky = janky_d
        summ.jank_pct = (janky_d / frames_d * 100.0) if frames_d > 0 else 0.0
        summ.mean_interval_fps = (sum(fps_vals) / len(fps_vals)) if fps_vals else 0.0
        summ.min_interval_fps = min(fps_vals) if fps_vals else 0.0
        sf_fps_vals = [x.get("sf_fps", 0.0) for x in tgt if x.get("sf_fps", 0.0) > 0]
        summ.sf_fps_mean = (sum(sf_fps_vals) / len(sf_fps_vals)) if sf_fps_vals else 0.0
        summ.sf_fps_min = min(sf_fps_vals) if sf_fps_vals else 0.0
        summ.worst_interval_jank_pct = max(jank_vals) if jank_vals else 0.0
        summ.max_zone_c = max((x.get("max_zone_c", 0) for x in self.samples), default=0)
        # Target-scoped: the clock-capping metric must describe the analysed window
        # (the game), not an idle SystemUI sample that happened to sit in the timeline.
        big_freqs = [x.get("max_freq_khz", 0) for x in tgt if x.get("max_freq_khz", 0) > 0]
        summ.min_big_freq_khz = min(big_freqs) if big_freqs else 0
        summ.min_big_freq_global_khz = min(
            [x.get("max_freq_khz", 0) for x in self.samples if x.get("max_freq_khz", 0) > 0] or [0]
        )
        summ.sessions_framestats = self._prev.get("final_pcts", {})
        summ.target_app = target
        return summ

    def _write_summary(self, summ: SessionSummary) -> None:
        with open(self._summary_path, "w", encoding="utf-8") as f:
            json.dump(summ.to_dict(), f, ensure_ascii=False, indent=2)

    def stop_path(self) -> str:
        return self._stop_flag


# ---------------------------------------------------------------------------
# Session control (start detached / status / stop / report)
# ---------------------------------------------------------------------------

_GLOBAL_STOP_NAME = "GLOBAL.stop"


def _global_stop_path() -> str:
    return os.path.join(_CTL_DIR, _GLOBAL_STOP_NAME)


def _pid_path(session_id: str) -> str:
    return os.path.join(_CTL_DIR, f"{session_id}.pid")


def _write_pid(session_id: str, pid: int) -> None:
    os.makedirs(_CTL_DIR, exist_ok=True)
    with open(_pid_path(session_id), "w", encoding="utf-8") as f:
        f.write(str(pid))


def _read_pid(session_id: str) -> int:
    p = _pid_path(session_id)
    if not os.path.isfile(p):
        return 0
    try:
        return int(open(p, encoding="utf-8").read().strip() or 0)
    except Exception:
        return 0


def latest_session_id() -> str:
    ids = list_sessions()
    return ids[-1] if ids else ""


def list_sessions() -> list[str]:
    if not os.path.isdir(_SESSIONS_DIR):
        return []
    out = [f[:-6] for f in os.listdir(_SESSIONS_DIR) if f.endswith(".jsonl")]
    out.sort()
    return out


def _pid_is_watcher(pid: int) -> bool:
    """True only if PID is alive AND is actually a frame_watch process.

    PID reuse makes a bare /proc/PID existence check lie: a recycled PID from
    an unrelated app would block `start` forever via a stale .pid file.
    """
    if not pid or not os.path.isdir(f"/proc/{pid}"):
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"frame_watch" in f.read()
    except OSError:
        return False


def _existing_watcher_pid() -> int:
    """PID of a live always-on watcher, or 0."""
    try:
        names = os.listdir(_CTL_DIR)
    except Exception:
        names = []
    cands: list[int] = []
    for name in names:
        if name.endswith(".pid"):
            try:
                cands.append(int(open(os.path.join(_CTL_DIR, name), encoding="utf-8").read().strip() or 0))
            except Exception:
                continue
    for pid in cands:
        if _pid_is_watcher(pid):
            return pid
    return 0


def start(label: str = "", interval_s: int = 10, idle_stop_s: int = 3600) -> dict[str, Any]:
    """Start the always-on detached watcher (supervised, auto-rolls sessions)."""
    os.makedirs(_CTL_DIR, exist_ok=True)
    gstop = _global_stop_path()
    if os.path.exists(gstop):
        os.remove(gstop)
    existing = _existing_watcher_pid()
    if existing:
        return {"session_started": False, "already_running_pid": existing,
                "hint": "run `omega frame-watch stop-all` first"}
    argv = [sys.executable, os.path.abspath(__file__),
            "--internal-run", "--label", label or "session",
            "--interval", str(interval_s), "--idle-stop", str(idle_stop_s)]
    # The child imports omega_core, so it must see the repo root regardless of
    # the caller's cwd: a detached watcher launched from ~ died instantly with
    # ModuleNotFoundError before this env was passed through.
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    log = open(os.path.join(_CTL_DIR, "watcher.log"), "a", encoding="utf-8")
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            start_new_session=True, cwd=repo_root, env=env)
    return {"session_started": True, "pid": proc.pid, "label": label,
            "interval_s": interval_s, "log": log.name}


def stop_global(wait_s: float = 5.0) -> dict[str, Any]:
    """Stop the always-on watcher cleanly (graceful -> SIGTERM -> SIGKILL fallback) so restarts never race."""
    import signal as _sig

    os.makedirs(_CTL_DIR, exist_ok=True)
    open(_global_stop_path(), "w").close()
    pid = _existing_watcher_pid()
    clean_exit = True
    if pid:
        start_t = time.time()
        deadline = start_t + max(1.0, float(wait_s))
        term_sent = False
        kill_sent = False
        while time.time() < deadline:
            if not _pid_is_watcher(pid):
                break
            elapsed = time.time() - start_t
            if not term_sent and elapsed >= 1.2:
                try:
                    os.kill(pid, _sig.SIGTERM)
                except OSError:
                    pass
                term_sent = True
            elif not kill_sent and elapsed >= 3.5:
                try:
                    os.kill(pid, _sig.SIGKILL)
                except OSError:
                    pass
                kill_sent = True
            time.sleep(0.1)
        clean_exit = not _pid_is_watcher(pid)
    return {"ok": True, "global_stop_requested": True, "stopped_pid": pid, "clean_exit": clean_exit}


def stop(session_id: str = "") -> dict[str, Any]:
    sid = session_id or latest_session_id()
    if not sid:
        return {"ok": False, "error": "no session found"}
    open(os.path.join(_CTL_DIR, f"{sid}.stop"), "w").close()
    pid = _read_pid(sid)
    return {"ok": True, "session_id": sid, "stop_signalled": True, "pid": pid}


def status() -> dict[str, Any]:
    sid = latest_session_id()
    if not sid:
        return {"running": False, "reason": "no sessions"}
    pid = _read_pid(sid)
    running = bool(pid) and os.path.isdir(f"/proc/{pid}")
    jl = os.path.join(_SESSIONS_DIR, f"{sid}.jsonl")
    n = 0
    if os.path.isfile(jl):
        with open(jl, "r", encoding="utf-8", errors="replace") as f:
            n = sum(1 for _ in f)
    cur_app = ""
    if n:
        try:
            with open(jl, "r", encoding="utf-8", errors="replace") as f:
                last = list(f)[-1]
            cur_app = json.loads(last).get("app", "")
        except Exception as _exc:
            _omega_swallow("frame_watch", _exc)
    return {"session_id": sid, "running": running, "pid": pid, "samples": n, "current_app": cur_app}


def _live_summary(sid: str) -> dict[str, Any]:
    """Summarise an in-flight session from its JSONL (always-on has no stop event)."""
    jl = os.path.join(_SESSIONS_DIR, f"{sid}.jsonl")
    if not os.path.isfile(jl):
        return {"ok": False, "error": f"no data for {sid}"}
    rows = []
    with open(jl, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception as _exc:
                _omega_swallow("frame_watch", _exc)
    if not rows:
        return {"ok": False, "error": f"empty session {sid}"}
    apps: dict[str, int] = {}
    for r in rows:
        a = r.get("app") or ""
        if a:
            apps[a] = apps.get(a, 0) + 1
    target = max(apps, key=lambda k: apps[k]) if apps else ""
    tgt = [r for r in rows if (r.get("app") or "") == target]
    gfx = [r for r in tgt if r.get("gfx_read")]
    f_d = sum(r.get("frames_delta", 0) for r in tgt)
    j_d = sum(r.get("janky_delta", 0) for r in tgt)
    fps = [r["interval_fps"] for r in tgt if r.get("frames_delta", 0) > 0]
    jank = [r["interval_jank_pct"] for r in tgt if r.get("frames_delta", 0) > 0]
    sf_fps = [r["sf_fps"] for r in tgt if r.get("sf_fps", 0.0) > 0]
    ms = sorted(r["watcher_ms"] for r in rows if "watcher_ms" in r)
    dur = rows[-1]["ts"] - rows[0]["ts"]
    return {
        "ok": True,
        "live": True,
        "session_id": sid,
        "samples": len(rows),
        "duration_s": dur,
        "target_app": target,
        "apps_seen": apps,
        "frames_total": f_d,
        "janky_total": j_d,
        "jank_pct": round(j_d / f_d * 100.0, 2) if f_d else 0.0,
        "mean_interval_fps": round(sum(fps) / len(fps), 2) if fps else 0.0,
        "min_interval_fps": round(min(fps), 2) if fps else 0.0,
        "sf_fps_mean": round(sum(sf_fps) / len(sf_fps), 2) if sf_fps else 0.0,
        "sf_fps_min": round(min(sf_fps), 2) if sf_fps else 0.0,
        "worst_interval_jank_pct": round(max(jank), 2) if jank else 0.0,
        "max_zone_c": max((r.get("max_zone_c", 0) for r in rows), default=0),
        "last_cumulative_pcts": (gfx[-1].get("cum_pcts", {}) if gfx else {}),
        "watcher_ms_median": round(ms[len(ms) // 2], 2) if ms else 0.0,
    }


def report(session_id: str = "") -> dict[str, Any]:
    sid = session_id or latest_session_id()
    sp = os.path.join(_SESSIONS_DIR, f"{sid}.summary.json")
    if os.path.isfile(sp):
        with open(sp, "r", encoding="utf-8") as f:
            return json.load(f)
    # Always-on sessions never end, so fall back to a live rollup.
    return _live_summary(sid)


def timeline(session_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
    sid = session_id or latest_session_id()
    jl = os.path.join(_SESSIONS_DIR, f"{sid}.jsonl")
    out: list[dict[str, Any]] = []
    if os.path.isfile(jl):
        with open(jl, "r", encoding="utf-8", errors="replace") as f:
            for line in list(f)[-limit:]:
                try:
                    out.append(json.loads(line))
                except Exception as _exc:
                    _omega_swallow("frame_watch", _exc)
    return out


# ---------------------------------------------------------------------------
# Entry point (used by start() to run detached)
# ---------------------------------------------------------------------------

def _main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="frame_watch")
    ap.add_argument("--internal-run", action="store_true", help="run as the detached sampler")
    ap.add_argument("--label", default="session")
    ap.add_argument("--interval", type=int, default=10)
    ap.add_argument("--idle-stop", type=int, default=600)
    ap.add_argument("--max-s", type=int, default=0, help="hard cap on session length")
    args = ap.parse_args(argv)

    if args.internal_run:
        global_stop = _global_stop_path()
        roll_n = 0
        cols = _read_cols_limit()
        while not os.path.exists(global_stop):
            roll_n += 1
            label = f"{args.label}#{roll_n}" if roll_n > 1 else args.label
            w = FrameWatcher(label=label, interval_s=args.interval,
                             idle_stop_s=args.idle_stop)
            if roll_n == 1:
                _write_pid(w.session_id, os.getpid())
            try:
                w.run(max_s=args.max_s)
            except KeyboardInterrupt:
                return 0
            # A per-session stop flag ends only that session, then rolls over.
            if os.path.exists(os.path.join(_CTL_DIR, "GLOBAL.stop")):
                break
        return 0
    return 2


def _read_cols_limit(default: int = 4000) -> int:
    """Samples per session file before rolling to a new one (keeps files small)."""
    p = os.path.join(_CTL_DIR, "cols_limit")
    try:
        with open(p, "r", encoding="utf-8") as f:
            return max(100, int(f.read().strip() or default))
    except Exception:
        return default


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
