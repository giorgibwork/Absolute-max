"""OMEGA APEX v10.5 — Video Biomechanics & Rep-Velocity Analyzer (`omega_core/biomechanics.py`).

Built for armwrestling & weightlifting form analysis on POCO F6 Pro (Android 16 / Termux aarch64):
- Streams raw downscaled grayscale frames from native `ffmpeg` (`stderr=DEVNULL` — zero 64KB pipe deadlock,
  <30KB RAM streaming — zero Android OOM risk, zero 500MB OpenCV bloat).
- Tracks per-frame motion velocity curve and motion-weighted 2D centroid `(cx, cy)` (bar/hand trajectory).
- Auto-segments reps, computes concentric/eccentric timing, peak velocity, sticking-point timestamp,
  velocity loss % (fatigue / RPE proxy from Rep 1 -> Last Rep), and horizontal drift / path efficiency.
- Renders a crisp dark-mode SVG chart (`biomech_chart.svg`), full-resolution peak & sticking-point JPEGs,
  and a 0.35x slow-motion biomechanics review clip (`biomech_slowmo.mp4`) in persistent `~/omega_biomech/`.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from omega_core.errors import swallow as _omega_swallow


def _probe_video(src: str, ffprobe: str) -> dict[str, Any]:
    r = subprocess.run(
        [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", src],
        capture_output=True,
        text=True,
        timeout=15,
    )
    j = json.loads(r.stdout or "{}")
    dur = float((j.get("format") or {}).get("duration") or 0.0)
    vs = next((s for s in (j.get("streams") or []) if s.get("codec_type") == "video"), {})
    w = int(vs.get("width") or 0)
    h = int(vs.get("height") or 0)
    fps_s = str(vs.get("avg_frame_rate") or vs.get("r_frame_rate") or "30/1")
    try:
        num, den = fps_s.split("/")
        fps = float(num) / max(float(den), 1.0)
    except Exception:
        fps = 30.0
    return {"duration_s": round(dur, 3), "width": w, "height": h, "fps": round(fps, 2)}


def _smooth(vals: list[float], win: int = 3) -> list[float]:
    if len(vals) < win:
        return list(vals)
    half = win // 2
    out = []
    for i in range(len(vals)):
        lo = max(0, i - half)
        hi = min(len(vals), i + half + 1)
        out.append(sum(vals[lo:hi]) / (hi - lo))
    return out


def _render_svg_chart(
    times: list[float],
    vel: list[float],
    path_xy: list[tuple[float, float]],
    reps: list[dict[str, Any]],
    out_svg: Path,
    title: str,
) -> None:
    W, H = 960, 420
    # Left panel: Velocity vs Time (x: 50..600, y: 45..365)
    # Right panel: 2D Motion Path (x: 650..920, y: 45..365)
    max_t = max(times[-1], 0.1) if times else 1.0
    max_v = max(max(vel) if vel else 1.0, 0.01)

    pts_v = []
    for t, v in zip(times, vel):
        px = 55.0 + (t / max_t) * 535.0
        py = 365.0 - (v / max_v) * 305.0
        pts_v.append(f"{px:.1f},{py:.1f}")

    pts_p = []
    for cx, cy in path_xy:
        px = 660.0 + cx * 260.0
        py = 55.0 + cy * 305.0
        pts_p.append(f"{px:.1f},{py:.1f}")

    markers = []
    for r in reps:
        pk_x = 55.0 + (r["peak_t"] / max_t) * 535.0
        pk_y = 365.0 - (r["peak_vel"] / max_v) * 305.0
        markers.append(f'<circle cx="{pk_x:.1f}" cy="{pk_y:.1f}" r="5" fill="#22c55e"/>')
        markers.append(f'<text x="{pk_x:.1f}" y="{max(35.0, pk_y - 10):.1f}" fill="#86efac" font-size="11" text-anchor="middle">R{r["rep"]}</text>')
        if r.get("sticking_t") is not None:
            st_x = 55.0 + (r["sticking_t"] / max_t) * 535.0
            st_y = 365.0 - (r["sticking_vel"] / max_v) * 305.0
            markers.append(f'<circle cx="{st_x:.1f}" cy="{st_y:.1f}" r="4.5" fill="#ef4444"/>')

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
  <rect width="{W}" height="{H}" fill="#0f172a"/>
  <text x="20" y="26" fill="#e2e8f0" font-family="sans-serif" font-size="15" font-weight="bold">OMEGA Biomechanics: {title[:60]}</text>
  <rect x="50" y="45" width="545" height="325" fill="#1e293b" rx="6"/>
  <text x="60" y="65" fill="#94a3b8" font-family="sans-serif" font-size="12">Velocity Curve (green=rep peak, red=sticking point)</text>
  <polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="{' '.join(pts_v)}"/>
  {''.join(markers)}
  <text x="320" y="396" fill="#94a3b8" font-family="sans-serif" font-size="11" text-anchor="middle">Time (0s -> {max_t:.2f}s)</text>
  <rect x="650" y="45" width="285" height="325" fill="#1e293b" rx="6"/>
  <text x="662" y="65" fill="#94a3b8" font-family="sans-serif" font-size="12">2D Motion Path (Bar / Hand)</text>
  <polyline fill="none" stroke="#f59e0b" stroke-width="2" points="{' '.join(pts_p)}"/>
  <text x="792" y="396" fill="#94a3b8" font-family="sans-serif" font-size="11" text-anchor="middle">Normalized Frame Trajectory</text>
</svg>
"""
    out_svg.write_text(svg, encoding="utf-8")


def analyze_biomechanics(
    video_path: str,
    *,
    sample_fps: int = 20,
    out_dir: str = "",
    render_slowmo: bool = True,
) -> dict[str, Any]:
    """Run streaming FFmpeg motion/trajectory/rep-velocity biomechanics analysis on a training clip."""
    t0 = time.perf_counter()
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return {"ok": False, "error": "ffmpeg_or_ffprobe_missing"}

    src = os.path.abspath(os.path.expanduser(video_path))
    if not os.path.isfile(src):
        return {"ok": False, "error": f"video_not_found:{src}"}

    meta = _probe_video(src, ffprobe)
    if meta["width"] <= 0 or meta["height"] <= 0:
        return {"ok": False, "error": "invalid_video_stream", "meta": meta}

    # Persistent output dir under ~/omega_biomech/ (safe from Android $TMPDIR aggressive purges!)
    stem = re.sub(r"[^a-zA-Z0-9_-]", "_", Path(src).stem)[:40] or "clip"
    odir = Path(os.path.expanduser(out_dir)) if out_dir else (Path.home() / "omega_biomech" / stem)
    odir.mkdir(parents=True, exist_ok=True)

    # Compute exact even scaled dimensions (160px wide -> ~14KB per grayscale frame)
    sw = 160
    sh = max(2, int(round(meta["height"] * (sw / float(meta["width"]))) // 2 * 2))
    frame_bytes = sw * sh
    eff_fps = max(5, min(int(sample_fps), 30))

    # Stream raw grayscale frames (stderr=DEVNULL prevents 64KB Linux pipe deadlock!)
    cmd = [
        ffmpeg, "-loglevel", "error", "-nostats",
        "-i", src,
        "-vf", f"fps={eff_fps},scale={sw}:{sh},format=gray",
        "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    times: list[float] = []
    raw_energy: list[float] = []
    centroids_x: list[float] = []
    centroids_y: list[float] = []
    prev: bytes | None = None
    frame_idx = 0
    max_frames = eff_fps * 180  # Hard 3-minute safety cap

    try:
        assert proc.stdout is not None
        while frame_idx < max_frames:
            chunk = proc.stdout.read(frame_bytes)
            if len(chunk) < frame_bytes:
                break
            if prev is not None:
                # Stride by 2 pixels horizontally & vertically for 4x speed (~2ms/frame pure Python)
                total_diff = 0
                sum_x = 0.0
                sum_y = 0.0
                w_sum = 0.0
                for y in range(0, sh, 2):
                    row_off = y * sw
                    for x in range(0, sw, 2):
                        d = abs(chunk[row_off + x] - prev[row_off + x])
                        total_diff += d
                        if d >= 18:  # Threshold isolates true moving subject (bar/arm) over sensor noise
                            sum_x += x * d
                            sum_y += y * d
                            w_sum += d
                n_samples = (sw // 2) * (sh // 2)
                energy = total_diff / max(n_samples, 1)
                t_sec = frame_idx / float(eff_fps)
                times.append(round(t_sec, 3))
                raw_energy.append(energy)
                if w_sum > 0:
                    centroids_x.append(sum_x / (w_sum * sw))
                    centroids_y.append(sum_y / (w_sum * sh))
                elif centroids_x:
                    centroids_x.append(centroids_x[-1])
                    centroids_y.append(centroids_y[-1])
                else:
                    centroids_x.append(0.5)
                    centroids_y.append(0.5)
            prev = chunk
            frame_idx += 1
    finally:
        if proc.stdout:
            proc.stdout.close()
        try:
            proc.wait(timeout=10)
        except Exception as _exc:
            proc.kill()
            _omega_swallow("biomech_ffmpeg_wait", _exc)

    if len(raw_energy) < 4:
        return {"ok": False, "error": "too_few_frames", "frames_read": frame_idx, "meta": meta}

    # Combine spatial centroid speed (when motion is clear) + normalized frame energy
    cx_s = _smooth(centroids_x, 3)
    cy_s = _smooth(centroids_y, 3)
    vel_raw = []
    for i in range(len(raw_energy)):
        if i == 0:
            c_spd = 0.0
        else:
            c_spd = math.hypot(cx_s[i] - cx_s[i - 1], cy_s[i] - cy_s[i - 1]) * eff_fps * 100.0
        # Blended velocity index (% frame/s + pixel flux)
        vel_raw.append(round(c_spd * 0.65 + raw_energy[i] * 0.85, 3))
    vel = _smooth(vel_raw, 5)

    # Automatic rep / impulse segmentation via prominence peak detection
    v_max = max(vel)
    v_mean = sum(vel) / len(vel)
    thresh = max(v_mean * 1.05, v_max * 0.35)
    min_sep = max(3, int(eff_fps * 0.45))  # >= 0.45s between distinct peaks

    peaks: list[int] = []
    for i in range(1, len(vel) - 1):
        if vel[i] >= thresh and vel[i] >= vel[i - 1] and vel[i] >= vel[i + 1]:
            if not peaks or (i - peaks[-1]) >= min_sep:
                peaks.append(i)
            elif vel[i] > vel[peaks[-1]]:
                peaks[-1] = i

    reps: list[dict[str, Any]] = []
    for idx, pk in enumerate(peaks):
        lo = max(0, pk - int(eff_fps * 1.2)) if idx == 0 else (peaks[idx - 1] + pk) // 2
        hi = min(len(vel) - 1, pk + int(eff_fps * 1.2)) if idx == len(peaks) - 1 else (pk + peaks[idx + 1]) // 2
        # Sticking point: local velocity dip inside the active rep window before or just after peak
        seg = list(range(lo, hi + 1))
        active = [i for i in seg if vel[i] >= v_max * 0.12]
        st_idx = min(active, key=lambda i: vel[i]) if len(active) >= 3 else lo
        xs_rep = cx_s[lo : hi + 1]
        ys_rep = cy_s[lo : hi + 1]
        h_drift = round((max(xs_rep) - min(xs_rep)) * 100.0, 2) if xs_rep else 0.0
        v_rom = round((max(ys_rep) - min(ys_rep)) * 100.0, 2) if ys_rep else 0.0
        dy = (ys_rep[-1] - ys_rep[0]) if len(ys_rep) >= 2 else 0.0
        dx = (xs_rep[-1] - xs_rep[0]) if len(xs_rep) >= 2 else 0.0
        if abs(dy) >= abs(dx):
            phase = "concentric_up" if dy < 0 else "eccentric_down"
        else:
            phase = "lateral_left" if dx < 0 else "lateral_right"
        reps.append({
            "rep": idx + 1,
            "phase": phase,
            "start_t": times[lo],
            "peak_t": times[pk],
            "end_t": times[hi],
            "duration_s": round(max(0.05, times[hi] - times[lo]), 2),
            "peak_vel": round(vel[pk], 2),
            "sticking_t": times[st_idx],
            "sticking_vel": round(vel[st_idx], 2),
            "horizontal_drift_pct": h_drift,
            "vertical_rom_pct": v_rom,
        })

    # Velocity loss % across comparable concentric impulses (or full reps >= 40% max ROM)
    full_reps = [r for r in reps if r["phase"] == "concentric_up" and r["vertical_rom_pct"] >= 20.0] or reps
    vel_loss_pct = 0.0
    if len(full_reps) >= 2 and full_reps[0].get("peak_vel", 0.0) > 0.0:
        v_first = float(full_reps[0]["peak_vel"])
        v_last = float(full_reps[-1]["peak_vel"])
        if v_first > 0.0:
            vel_loss_pct = round((1.0 - v_last / v_first) * 100.0, 1)

    # Path efficiency (100 - average horizontal wobble penalty)
    avg_drift = round(sum(r["horizontal_drift_pct"] for r in reps) / max(len(reps), 1), 2) if reps else 0.0
    path_eff = round(max(0.0, 100.0 - avg_drift * 1.5), 1)

    # Render SVG chart + full-resolution peak & sticking-point keyframes + optional slow-mo clip
    svg_path = odir / "biomech_chart.svg"
    _render_svg_chart(times, vel, list(zip(cx_s, cy_s)), reps, svg_path, Path(src).name)

    artifacts: dict[str, str] = {"chart_svg": str(svg_path)}
    global_pk_t = reps[0]["peak_t"] if reps else times[vel.index(v_max)]
    global_st_t = reps[-1]["sticking_t"] if reps else times[len(times) // 2]

    for name, ts_sec in (("peak_frame", global_pk_t), ("sticking_frame", global_st_t)):
        jpg = odir / f"{name}.jpg"
        try:
            subprocess.run(
                [ffmpeg, "-loglevel", "error", "-y", "-ss", f"{ts_sec:.3f}", "-i", src, "-frames:v", "1", "-q:v", "2", str(jpg)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
            )
            if jpg.is_file() and jpg.stat().st_size > 0:
                artifacts[name] = str(jpg)
        except Exception as _exc:
            _omega_swallow("biomech_keyframe", _exc)

    if render_slowmo:
        clip_start = max(0.0, global_pk_t - 0.8)
        clip_dur = min(3.0, max(1.2, meta["duration_s"] - clip_start))
        mp4 = odir / "biomech_slowmo.mp4"
        try:
            subprocess.run(
                [
                    ffmpeg, "-loglevel", "error", "-y",
                    "-ss", f"{clip_start:.2f}", "-t", f"{clip_dur:.2f}",
                    "-i", src,
                    "-vf", "setpts=2.8*PTS",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                    str(mp4),
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
            )
            if mp4.is_file() and mp4.stat().st_size > 0:
                artifacts["slowmo_mp4"] = str(mp4)
        except Exception as _exc:
            _omega_swallow("biomech_slowmo", _exc)

    return {
        "ok": True,
        "video": src,
        "meta": meta,
        "frames_analyzed": len(raw_energy),
        "sample_fps": eff_fps,
        "reps_detected": len(reps),
        "velocity_loss_pct": vel_loss_pct,
        "avg_horizontal_drift_pct": avg_drift,
        "path_efficiency_score": path_eff,
        "reps": reps,
        "artifacts": artifacts,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
