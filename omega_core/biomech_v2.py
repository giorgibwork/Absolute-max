"""OMEGA APEX v12.5+ (Biomech v3.0) — Hybrid Neural 10-Point Pose + 2D Optical-Flow VBT Engine (`omega biomech-v2`).

Shatters the 3-zone heuristic ceiling with ZERO heavy aarch64 wheels ($0.00):
1. Stage A (Dense Local 20fps Kinematics — Pure Stdlib + Native FFmpeg):
   - 2D block-matching optical flow -> signed concentric/eccentric phase split, tempo ratio,
     per-rep MCV/PCV, velocity-loss RPE/RIR, sticking-point % of ROM, horizontal bar drift.
   - Auto-extracts 5 biomechanically critical full-resolution JPEGs:
     `start`, `bottom`, `sticking`, `peak`, `lockout`.
2. Stage B (Neural 10-Point Anatomical Pose — $0 Gemini 3 Flash Vision Multimodal):
   - Sends the 5 full-res phase JPEGs in ONE single $0 REST call to extract normalized [0..1]
     coordinates of 10 anatomical landmarks (`head`, `left_shoulder`, `right_shoulder`,
     `left_elbow`, `right_elbow`, `left_wrist`, `right_wrist`, `hip`, `knee`, `load_point`).
   - Python deterministically computes REAL Euclidean trigonometric joint angles (`math.acos`)
     for every phase (elbow flexion, shoulder elevation, torso lean) + renders the ACTUAL
     neon anatomical skeleton + degree labels directly onto `biomech_v2_chart.svg`!
   - Seamless offline fallback: if `--no-pose` or offline/quota exhausted, gracefully keeps
     pure local 3-zone optical-flow kinematics with zero errors.
3. Longitudinal PR history DB (`~/.antigem/omega/biomech_history.db`).
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

_VISION_CHAIN: tuple[str, ...] = (
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite-preview",
    "gemini-flash-latest",
)

_SKELETON_BONES: tuple[tuple[str, str], ...] = (
    ("head", "left_shoulder"),
    ("head", "right_shoulder"),
    ("left_shoulder", "right_shoulder"),
    ("left_shoulder", "left_elbow"),
    ("left_elbow", "left_wrist"),
    ("right_shoulder", "right_elbow"),
    ("right_elbow", "right_wrist"),
    ("left_shoulder", "hip"),
    ("right_shoulder", "hip"),
    ("hip", "knee"),
)


def _hist_db(paths: OmegaPaths) -> str:
    ensure_dirs(paths)
    return os.path.join(os.path.dirname(paths.evolution_db), "biomech_history.db")


def _connect_hist(paths: OmegaPaths) -> sqlite3.Connection:
    con = sqlite3.connect(_hist_db(paths), timeout=10.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.row_factory = sqlite3.Row
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS lift_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL,
            exercise TEXT NOT NULL,
            load_kg REAL NOT NULL DEFAULT 0.0,
            video_name TEXT NOT NULL,
            reps INTEGER NOT NULL,
            peak_vel REAL NOT NULL,
            mcv REAL NOT NULL,
            vel_loss_pct REAL NOT NULL,
            min_hinge_deg REAL NOT NULL,
            max_hinge_deg REAL NOT NULL,
            rom_deg REAL NOT NULL,
            drift_pct REAL NOT NULL,
            sticking_t_s REAL NOT NULL,
            summary_json TEXT NOT NULL
        );
        """
    )
    con.commit()
    return con


def _load_gemini_key() -> str:
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        v = (os.environ.get(var) or "").strip()
        if v:
            return v
    env_file = os.path.expanduser("~/.omega_env")
    if os.path.isfile(env_file):
        try:
            with open(env_file, "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    s = ln.strip()
                    if s.startswith("export "):
                        s = s[7:].strip()
                    if s.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=")):
                        val = s.split("=", 1)[1].split("#", 1)[0].strip().strip("'\"")
                        if val:
                            return val
        except OSError:
            pass
    return ""


def _angle_deg(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    """Compute interior joint angle ABC in degrees (0-180)."""
    v1x, v1y = a[0] - b[0], a[1] - b[1]
    v2x, v2y = c[0] - b[0], c[1] - b[1]
    n1 = math.hypot(v1x, v1y)
    n2 = math.hypot(v2x, v2y)
    if n1 < 1e-6 or n2 < 1e-6:
        return 180.0
    cos_t = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
    return math.degrees(math.acos(cos_t))


def compute_pose_angles(landmarks: dict[str, list[float]]) -> dict[str, float]:
    """Deterministically compute real anatomical joint angles (deg) from normalized [x, y, conf] landmarks."""
    def _pt(name: str) -> tuple[float, float] | None:
        v = landmarks.get(name)
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            conf = float(v[2]) if len(v) >= 3 else 1.0
            if conf >= 0.25:
                return (float(v[0]), float(v[1]))
        return None

    out: dict[str, float] = {}
    ls, le, lw = _pt("left_shoulder"), _pt("left_elbow"), _pt("left_wrist")
    rs, re_, rw = _pt("right_shoulder"), _pt("right_elbow"), _pt("right_wrist")
    hip, knee = _pt("hip"), _pt("knee")

    if ls and le and lw:
        out["left_elbow_deg"] = round(_angle_deg(ls, le, lw), 1)
    if rs and re_ and rw:
        out["right_elbow_deg"] = round(_angle_deg(rs, re_, rw), 1)
    if ls and hip and le:
        out["left_shoulder_deg"] = round(_angle_deg(hip, ls, le), 1)
    if rs and hip and re_:
        out["right_shoulder_deg"] = round(_angle_deg(hip, rs, re_), 1)
    sh = ls or rs
    if sh and hip:
        # Torso lean from vertical (0 deg = upright, 90 deg = horizontal)
        dx, dy = sh[0] - hip[0], hip[1] - sh[1]
        out["torso_lean_deg"] = round(abs(math.degrees(math.atan2(dx, max(abs(dy), 1e-5)))), 1)
    if hip and knee and sh:
        out["hip_hinge_deg"] = round(_angle_deg(sh, hip, knee), 1)
    return out


def extract_neural_pose_keyframes(
    phase_frames: list[tuple[str, float, str]],
    exercise: str,
    *,
    timeout_s: int = 30,
) -> dict[str, Any]:
    """Stage B: $0 Gemini 3 Flash Vision 10-point anatomical landmark extractor across key lift phases."""
    t0 = time.perf_counter()
    api_key = _load_gemini_key()
    if not api_key:
        return {"ok": False, "reason": "no_gemini_api_key"}

    parts: list[dict[str, Any]] = []
    valid_phases: list[tuple[str, float]] = []
    for label, ts_s, jpath in phase_frames:
        if jpath and os.path.isfile(jpath):
            raw = Path(jpath).read_bytes()
            if 500 < len(raw) < 3_500_000:
                parts.append({"text": f"FRAME {label} (t={ts_s:.2f}s):"})
                parts.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(raw).decode("ascii")}})
                valid_phases.append((label, ts_s))
    if not valid_phases:
        return {"ok": False, "reason": "no_valid_keyframes"}

    prompt = (
        f"You are a sports biomechanics computer-vision landmark detector analyzing exercise='{exercise}'.\n"
        f"For each of the {len(valid_phases)} labeled frames above ({', '.join(x[0] for x in valid_phases)}), "
        "return exact normalized image coordinates [x, y, confidence] in [0.0, 1.0] (origin top-left) for:\n"
        "head, left_shoulder, right_shoulder, left_elbow, right_elbow, left_wrist, right_wrist, hip, knee, load_point.\n"
        "Set confidence=0.0 if a landmark is not visible or no human subject is present.\n"
        "Return STRICT JSON ONLY:\n"
        '{"human_detected": bool, "phases": [{"phase": str, "landmarks": {"head": [x,y,c], ...}}], '
        '"biomech_notes": {"wrist_or_grip": str, "shoulder_or_torso": str, "sticking_cause": str}}'
    )
    parts.append({"text": prompt})
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
    }
    raw_body = json.dumps(payload).encode("utf-8")
    errors: list[str] = []
    for model in _VISION_CHAIN:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url, data=raw_body, headers={"Content-Type": "application/json", "x-goog-api-key": api_key}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            cands = body.get("candidates") or []
            cparts = (((cands[0] if cands else {}).get("content") or {}).get("parts") or [])
            txt = "".join(str(p.get("text") or "") for p in cparts if isinstance(p, dict) and not p.get("thought")).strip()
            m = re.search(r"\{[\s\S]*\}", txt)
            if not m:
                errors.append(f"{model}:no_json")
                continue
            parsed = json.loads(m.group(0))
            phases_out: list[dict[str, Any]] = []
            for ph in (parsed.get("phases") or []):
                if not isinstance(ph, dict):
                    continue
                lms = ph.get("landmarks") or {}
                angles = compute_pose_angles(lms)
                phases_out.append({"phase": str(ph.get("phase") or ""), "landmarks": lms, "angles_deg": angles})
            return {
                "ok": True,
                "engine": "gemini_vision_10pt_pose",
                "model": model,
                "ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "human_detected": bool(parsed.get("human_detected", False)),
                "phases": phases_out,
                "biomech_notes": parsed.get("biomech_notes") or {},
            }
        except urllib.error.HTTPError as e:
            errors.append(f"{model}:http_{e.code}")
            if e.code in (401, 403):
                break
        except Exception as e:
            errors.append(f"{model}:{type(e).__name__}")
    return {"ok": False, "reason": ";".join(errors) or "vision_pose_failed"}


def _estimate_rpe_rir(vel_loss_pct: float, reps: int) -> dict[str, Any]:
    if reps < 2:
        return {"est_rpe": None, "est_rir": None, "zone": "SINGLE_REP_OR_PEAK"}
    vl = max(0.0, float(vel_loss_pct))
    if vl < 10.0:
        return {"est_rpe": 6.5, "est_rir": "3-4+", "zone": "SPEED_STRENGTH"}
    if vl < 20.0:
        return {"est_rpe": 7.5, "est_rir": "2-3", "zone": "STRENGTH_POWER"}
    if vl < 30.0:
        return {"est_rpe": 8.5, "est_rir": "1-2", "zone": "HYPERTROPHY_STRENGTH"}
    if vl < 40.0:
        return {"est_rpe": 9.5, "est_rir": "0-1", "zone": "NEAR_FAILURE"}
    return {"est_rpe": 10.0, "est_rir": "0", "zone": "MAX_FATIGUE_FAILURE"}


def _block_match_dy_dx(prev_f: bytes, cur_f: bytes, w: int, h: int, cx_px: int, cy_px: int) -> tuple[float, float]:
    half = 6
    x0 = max(4, min(w - 5 - half, cx_px - half))
    y0 = max(4, min(h - 5 - half, cy_px - half))
    best_sad = 1 << 30
    best_dx, best_dy = 0, 0
    for dy in range(-4, 5, 2):
        for dx in range(-4, 5, 2):
            sad = 0
            for py in range(0, 12, 3):
                p_off = (y0 + py) * w + x0
                c_off = (y0 + py + dy) * w + (x0 + dx)
                for px in range(0, 12, 3):
                    sad += abs(prev_f[p_off + px] - cur_f[c_off + px])
            if sad < best_sad:
                best_sad = sad
                best_dx, best_dy = dx, dy
    return best_dx / float(w), best_dy / float(h)


def _render_v2_svg(
    times: list[float],
    vel: list[float],
    con_vel: list[float],
    angles: list[float],
    path_xy: list[tuple[float, float]],
    stick_t: float,
    peak_t: float,
    out_svg: Path,
    title: str,
    skeleton_phase: dict[str, Any] | None = None,
) -> None:
    W, H = 980, 460
    max_v = max(max(vel) if vel else 1.0, max(con_vel) if con_vel else 1.0, 1e-6)
    max_t = max(times) if times else 1.0
    max_t = max(max_t, 1e-6)

    v_pts = [f"{50 + (t / max_t) * 560:.1f},{195 - (v / max_v) * 145:.1f}" for t, v in zip(times, vel)]
    cv_pts = [f"{50 + (t / max_t) * 560:.1f},{195 - (max(0.0, v) / max_v) * 145:.1f}" for t, v in zip(times, con_vel)]
    a_pts = [f"{50 + (t / max_t) * 560:.1f},{410 - (max(0.0, min(180.0, ang)) / 180.0) * 145:.1f}" for t, ang in zip(times, angles)]
    p_pts = [f"{670 + cx * 260:.1f},{75 + cy * 320:.1f}" for cx, cy in path_xy]

    stick_x = 50 + (stick_t / max_t) * 560
    peak_x = 50 + (peak_t / max_t) * 560

    skel_svg_parts: list[str] = []
    if skeleton_phase and isinstance(skeleton_phase.get("landmarks"), dict):
        lms = skeleton_phase["landmarks"]
        def _xy(k: str) -> tuple[float, float] | None:
            v = lms.get(k)
            if isinstance(v, (list, tuple)) and len(v) >= 2:
                conf = float(v[2]) if len(v) >= 3 else 1.0
                if conf >= 0.25:
                    return (670.0 + float(v[0]) * 260.0, 75.0 + float(v[1]) * 320.0)
            return None
        for a, b in _SKELETON_BONES:
            pa, pb = _xy(a), _xy(b)
            if pa and pb:
                skel_svg_parts.append(f'  <line x1="{pa[0]:.1f}" y1="{pa[1]:.1f}" x2="{pb[0]:.1f}" y2="{pb[1]:.1f}" stroke="#f472b6" stroke-width="2.4" opacity="0.9"/>')
        for k in lms:
            pt = _xy(k)
            if pt:
                skel_svg_parts.append(f'  <circle cx="{pt[0]:.1f}" cy="{pt[1]:.1f}" r="3.6" fill="#fde047"/>')
        angs = skeleton_phase.get("angles_deg") or {}
        if angs:
            atxt = " | ".join(f"{k.replace('_deg','')}:{v}deg" for k, v in list(angs.items())[:3])
            skel_svg_parts.append(f'  <text x="660" y="408" fill="#fde047" font-family="monospace" font-size="10">{atxt}</text>')

    skel_blob = "\n".join(skel_svg_parts)
    panel3_hdr = "2D BAR PATH + NEURAL 10-PT SKELETON" if skel_svg_parts else "2D BAR / WRIST PATH (optical flow)"

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
  <rect width="100%" height="100%" fill="#0b1020"/>
  <text x="24" y="28" fill="#e2e8f0" font-family="monospace" font-size="14" font-weight="bold">{title}</text>
  <rect x="48" y="44" width="566" height="156" fill="#111827" stroke="#334155"/>
  <text x="56" y="60" fill="#38bdf8" font-family="monospace" font-size="11">TOTAL VEL (cyan) &amp; CONCENTRIC UPWARD FLOW (amber) | peak={peak_t:.2f}s stick={stick_t:.2f}s</text>
  <line x1="{peak_x:.1f}" y1="46" x2="{peak_x:.1f}" y2="198" stroke="#22c55e" stroke-dasharray="4,3" stroke-width="1.3"/>
  <line x1="{stick_x:.1f}" y1="46" x2="{stick_x:.1f}" y2="198" stroke="#f43f5e" stroke-dasharray="4,3" stroke-width="1.5"/>
  <polyline fill="none" stroke="#38bdf8" stroke-width="1.8" points="{' '.join(v_pts)}"/>
  <polyline fill="none" stroke="#f59e0b" stroke-width="2.0" points="{' '.join(cv_pts)}"/>
  <rect x="48" y="254" width="566" height="162" fill="#111827" stroke="#334155"/>
  <text x="56" y="270" fill="#a78bfa" font-family="monospace" font-size="11">ESTIMATED 3-ZONE JOINT HINGE ANGLE (0-180 deg)</text>
  <polyline fill="none" stroke="#a78bfa" stroke-width="2" points="{' '.join(a_pts)}"/>
  <rect x="650" y="44" width="306" height="372" fill="#111827" stroke="#334155"/>
  <text x="660" y="60" fill="#34d399" font-family="monospace" font-size="11">{panel3_hdr}</text>
  <polyline fill="none" stroke="#34d399" stroke-width="2.2" points="{' '.join(p_pts)}"/>
{skel_blob}
</svg>"""
    out_svg.write_text(svg, encoding="utf-8")


def _extract_fullres_frame(ffmpeg: str, src: str, ts_s: float, out_jpg: Path) -> str:
    try:
        r = subprocess.run(
            [ffmpeg, "-v", "quiet", "-y", "-ss", f"{max(0.0, ts_s):.3f}", "-i", src, "-frames:v", "1", "-q:v", "2", str(out_jpg)],
            capture_output=True, timeout=15,
        )
        if r.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 500:
            return str(out_jpg)
    except Exception as _exc:
        _omega_swallow("biomech_frame_jpg", _exc)
    return ""


def _render_slowmo_clip(ffmpeg: str, src: str, center_s: float, out_mp4: Path, speed: float = 0.35) -> str:
    try:
        start = max(0.0, center_s - 1.2)
        pts_mult = round(1.0 / max(0.15, min(0.8, speed)), 2)
        r = subprocess.run(
            [
                ffmpeg, "-v", "quiet", "-y", "-ss", f"{start:.2f}", "-t", "2.6", "-i", src,
                "-vf", f"setpts={pts_mult}*PTS", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", str(out_mp4),
            ],
            capture_output=True, timeout=30,
        )
        if r.returncode == 0 and out_mp4.is_file() and out_mp4.stat().st_size > 2000:
            return str(out_mp4)
    except Exception as _exc:
        _omega_swallow("biomech_slowmo", _exc)
    return ""


def analyze_biomech_v2(
    video_path: str,
    *,
    exercise: str = "general",
    load_kg: float = 0.0,
    sample_fps: int = 20,
    height_cm: float = 0.0,
    slowmo: bool = False,
    use_neural_pose: bool = True,
    out_dir: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Run hybrid Neural 10-Point Vision Pose + 2D Optical-Flow VBT Kinematics + PR comparison."""
    t0 = time.perf_counter()
    src = os.path.abspath(os.path.expanduser(video_path))
    if not os.path.isfile(src):
        return {"ok": False, "error": f"video_not_found:{src}"}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {"ok": False, "error": "ffmpeg_missing"}

    W, H = 96, 72
    fps = max(8, min(30, int(sample_fps)))
    frame_bytes = W * H
    cmd = [
        ffmpeg, "-v", "quiet", "-i", src,
        "-vf", f"fps={fps},scale={W}:{H},format=gray",
        "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert proc.stdout is not None

    prev_raw: bytes | None = None
    times: list[float] = []
    vels: list[float] = []
    con_vels: list[float] = []
    ecc_vels: list[float] = []
    angles: list[float] = []
    bar_xy: list[tuple[float, float]] = []
    b1, b2 = H // 3, (2 * H) // 3
    inv_w, inv_h = 1.0 / float(W), 1.0 / float(H)
    scale_m_per_norm = (height_cm / 100.0) if height_cm > 50.0 else 0.0

    idx = 0
    try:
        while True:
            raw = proc.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            if prev_raw is not None:
                total_m = 0
                gx_s = 0.0
                gy_s = 0.0
                z_m = [0, 0, 0]
                z_x = [0.0, 0.0, 0.0]
                z_y = [0.0, 0.0, 0.0]
                for y in range(0, H, 2):
                    zi = 0 if y < b1 else (1 if y < b2 else 2)
                    row_off = y * W
                    yn = y * inv_h
                    for x in range(0, W, 2):
                        d = abs(raw[row_off + x] - prev_raw[row_off + x])
                        if d > 8:
                            xn = x * inv_w
                            total_m += d
                            gx_s += d * xn
                            gy_s += d * yn
                            z_m[zi] += d
                            z_x[zi] += d * xn
                            z_y[zi] += d * yn
                t_s = idx / float(fps)
                times.append(round(t_s, 3))
                mag = total_m / float((W // 2) * (H // 2))
                vels.append(mag)

                z_pts: list[tuple[float, float]] = []
                default_y = (0.17, 0.50, 0.83)
                for zi in range(3):
                    if z_m[zi] > 40:
                        z_pts.append((z_x[zi] / z_m[zi], z_y[zi] / z_m[zi]))
                    else:
                        z_pts.append((bar_xy[-1][0] if bar_xy else 0.5, default_y[zi]))

                if total_m > 60:
                    gx, gy = gx_s / total_m, gy_s / total_m
                else:
                    gx, gy = bar_xy[-1] if bar_xy else (0.5, 0.5)

                _, fdy = _block_match_dy_dx(prev_raw, raw, W, H, int(gx * W), int(gy * H))
                c_dy = (gy - bar_xy[-1][1]) if bar_xy else 0.0
                signed_dy = (fdy * 0.65 + c_dy * 0.35) * float(fps)
                con_vels.append(max(0.0, -signed_dy) if mag > 0.25 else 0.0)
                ecc_vels.append(max(0.0, signed_dy) if mag > 0.25 else 0.0)

                bar_xy.append((round(gx, 4), round(gy, 4)))
                angles.append(round(_angle_deg(z_pts[0], z_pts[1], z_pts[2]), 1))
            prev_raw = raw
            idx += 1
    finally:
        proc.stdout.close()
        proc.wait(timeout=10)

    if len(vels) < 5:
        return {"ok": False, "error": "video_too_short_or_static", "frames": idx}

    def _box3(arr: list[float]) -> list[float]:
        n = len(arr)
        return [sum(arr[max(0, i - 1) : min(n, i + 2)]) / float(min(n, i + 2) - max(0, i - 1)) for i in range(n)]

    v_sm = _box3(vels)
    cv_sm = _box3(con_vels)
    ev_sm = _box3(ecc_vels)

    sv = sorted(v_sm)
    p90 = sv[min(len(sv) - 1, int(len(sv) * 0.90))]
    thr = max(0.3, p90 * 0.35)
    reps: list[dict[str, Any]] = []
    in_rep = False
    r_start = 0
    min_rep_frames = max(3, int(fps * 0.25))

    def _emit_rep(s_i: int, e_i: int) -> None:
        seg = v_sm[s_i:e_i]
        cseg = cv_sm[s_i:e_i]
        eseg = ev_sm[s_i:e_i]
        ang_seg = angles[s_i:e_i]
        con_frames = sum(1 for c, e in zip(cseg, eseg) if c >= e and c > 0.02)
        ecc_frames = sum(1 for c, e in zip(cseg, eseg) if e > c and e > 0.02)
        con_s = round(con_frames / float(fps), 2)
        ecc_s = round(ecc_frames / float(fps), 2)
        mcv_rep = sum(c for c in cseg if c > 0.01) / max(1, sum(1 for c in cseg if c > 0.01))
        if mcv_rep < 1e-4:
            mcv_rep = sum(seg) / len(seg)
        rep_row: dict[str, Any] = {
            "rep": len(reps) + 1,
            "start_s": times[s_i],
            "end_s": times[min(len(times) - 1, e_i)],
            "dur_s": round(times[min(len(times) - 1, e_i)] - times[s_i], 2),
            "concentric_s": con_s,
            "eccentric_s": ecc_s,
            "tempo_ecc_con_ratio": round(ecc_s / max(con_s, 0.05), 2) if con_s > 0 else 0.0,
            "peak_vel": round(max(seg), 3),
            "mean_concentric_vel": round(mcv_rep, 3),
            "min_angle_deg": min(ang_seg),
            "max_angle_deg": max(ang_seg),
        }
        if scale_m_per_norm > 0:
            rep_row["mcv_m_s"] = round(mcv_rep * scale_m_per_norm, 3)
        reps.append(rep_row)

    for i, v in enumerate(v_sm):
        if v >= thr and not in_rep:
            in_rep = True
            r_start = i
        elif v < thr * 0.65 and in_rep:
            if (i - r_start) >= min_rep_frames:
                _emit_rep(r_start, i)
            in_rep = False
    if in_rep and (len(v_sm) - r_start) >= min_rep_frames:
        _emit_rep(r_start, len(v_sm))

    peak_idx = v_sm.index(max(v_sm))
    peak_t = times[peak_idx]
    peak_vel = round(v_sm[peak_idx], 3)
    mcv = round(sum(r["mean_concentric_vel"] for r in reps) / len(reps), 3) if reps else round(sum(v_sm) / max(len(v_sm), 1), 3)
    vel_loss = 0.0
    if len(reps) >= 2 and reps[0]["peak_vel"] > 1e-6:
        vel_loss = round(max(0.0, (reps[0]["peak_vel"] - reps[-1]["peak_vel"]) / reps[0]["peak_vel"] * 100.0), 1)
    rpe_info = _estimate_rpe_rir(vel_loss, len(reps))

    xs = [pt[0] for pt in bar_xy]
    ys = [pt[1] for pt in bar_xy]
    drift_pct = round((max(xs) - min(xs)) * 100.0, 1) if xs else 0.0
    min_ang = round(min(angles), 1)
    max_ang = round(max(angles), 1)
    rom_deg = round(max_ang - min_ang, 1)

    if len(v_sm) >= 8:
        q1, q3 = len(v_sm) // 4, (3 * len(v_sm)) // 4
        mid_seg = v_sm[q1:q3]
        stick_idx = q1 + mid_seg.index(min(mid_seg))
        stick_t = times[stick_idx]
    else:
        stick_idx = 0
        stick_t = times[0]
    y_min, y_max = min(ys), max(ys)
    stick_rom_pct = round(((y_max - ys[stick_idx]) / max(y_max - y_min, 1e-4)) * 100.0, 1)

    # Identify 5 biomechanically critical keyframes (start, bottom, sticking, peak, lockout)
    bottom_idx = ys.index(max(ys))
    lockout_idx = ys.index(min(ys))
    stem = Path(src).stem
    odir = Path(os.path.expanduser(out_dir)) if out_dir else (Path.home() / "omega_biomech" / f"{stem}_v3_{int(time.time())}")
    odir.mkdir(parents=True, exist_ok=True)

    start_jpg = _extract_fullres_frame(ffmpeg, src, times[0], odir / "start_frame.jpg")
    bottom_jpg = _extract_fullres_frame(ffmpeg, src, times[bottom_idx], odir / "bottom_frame.jpg")
    stick_jpg = _extract_fullres_frame(ffmpeg, src, stick_t, odir / "sticking_frame.jpg")
    peak_jpg = _extract_fullres_frame(ffmpeg, src, peak_t, odir / "peak_frame.jpg")
    lockout_jpg = _extract_fullres_frame(ffmpeg, src, times[lockout_idx], odir / "lockout_frame.jpg")
    slowmo_mp4 = _render_slowmo_clip(ffmpeg, src, stick_t, odir / "sticking_slowmo_035x.mp4") if slowmo else ""

    # Stage B: Neural 10-Point Vision Pose across the 5 critical phases (seamless offline fallback!)
    neural_pose: dict[str, Any] = {"ok": False, "skipped": not use_neural_pose}
    skel_phase_for_svg: dict[str, Any] | None = None
    skel_json_path = ""
    if use_neural_pose:
        neural_pose = extract_neural_pose_keyframes(
            [
                ("start", times[0], start_jpg),
                ("bottom", times[bottom_idx], bottom_jpg),
                ("sticking", stick_t, stick_jpg),
                ("peak", peak_t, peak_jpg),
                ("lockout", times[lockout_idx], lockout_jpg),
            ],
            exercise=exercise,
        )
        if neural_pose.get("ok") and neural_pose.get("phases"):
            skel_json_path = str(odir / "skeleton_keypoints.json")
            atomic_json_write(skel_json_path, neural_pose)
            # Overlay sticking or peak skeleton onto SVG
            skel_phase_for_svg = next(
                (ph for ph in neural_pose["phases"] if ph.get("phase") in ("sticking", "peak") and ph.get("landmarks")),
                neural_pose["phases"][0],
            )

    svg_path = odir / "biomech_v2_chart.svg"
    _render_v2_svg(
        times, v_sm, cv_sm, angles, bar_xy, stick_t, peak_t, svg_path,
        f"OMEGA Biomech v3.0 — {exercise} ({load_kg}kg) | {len(reps)} reps | VL {vel_loss}% | RPE {rpe_info.get('est_rpe') or '-'}",
        skeleton_phase=skel_phase_for_svg,
    )

    p = paths or get_paths()
    pr_comp: dict[str, Any] = {"history_sessions": 0}
    try:
        con = _connect_hist(p)
        prev_rows = con.execute(
            "SELECT load_kg, peak_vel, mcv, drift_pct, rom_deg FROM lift_sessions WHERE exercise = ? ORDER BY ts DESC LIMIT 10",
            (exercise.strip().lower(),),
        ).fetchall()
        if prev_rows:
            best_mcv = max(float(r["mcv"]) for r in prev_rows)
            best_load = max(float(r["load_kg"]) for r in prev_rows)
            avg_drift = sum(float(r["drift_pct"]) for r in prev_rows) / len(prev_rows)
            pr_comp = {
                "history_sessions": len(prev_rows),
                "prev_best_mcv": round(best_mcv, 3),
                "mcv_vs_pr_pct": round(((mcv - best_mcv) / max(best_mcv, 1e-6)) * 100.0, 1),
                "prev_best_load_kg": best_load,
                "drift_vs_avg_pct": round(drift_pct - avg_drift, 1),
            }
        con.execute(
            """
            INSERT INTO lift_sessions
            (ts, exercise, load_kg, video_name, reps, peak_vel, mcv, vel_loss_pct, min_hinge_deg, max_hinge_deg, rom_deg, drift_pct, sticking_t_s, summary_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                int(time.time()), exercise.strip().lower(), float(load_kg), os.path.basename(src),
                len(reps), peak_vel, mcv, vel_loss, min_ang, max_ang, rom_deg, drift_pct, stick_t,
                json.dumps({"reps": reps[:20], "rpe": rpe_info, "stick_rom_pct": stick_rom_pct, "neural_pose_ok": bool(neural_pose.get("ok"))}),
            ),
        )
        con.commit()
        con.close()
    except Exception as _exc:
        _omega_swallow("biomech_v2_hist", _exc)

    engine_tag = "biomech_v3_neural_pose_plus_optical_flow" if neural_pose.get("ok") else "biomech_v25_optical_flow_3zone"
    res: dict[str, Any] = {
        "ok": True,
        "engine": engine_tag,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "video": src,
        "exercise": exercise,
        "load_kg": load_kg,
        "frames_analyzed": len(vels),
        "reps_detected": len(reps),
        "peak_vel": peak_vel,
        "mean_concentric_vel": mcv,
        "velocity_loss_pct": vel_loss,
        "vbt_rpe_rir": rpe_info,
        "joint_hinge_deg": {"min": min_ang, "max": max_ang, "rom": rom_deg},
        "neural_pose": neural_pose,
        "bar_path_drift_pct": drift_pct,
        "sticking_point_s": stick_t,
        "sticking_point_rom_pct": stick_rom_pct,
        "pr_comparison": pr_comp,
        "artifacts": {
            "chart_svg": str(svg_path),
            "start_frame_jpg": start_jpg,
            "bottom_frame_jpg": bottom_jpg,
            "sticking_frame_jpg": stick_jpg,
            "peak_frame_jpg": peak_jpg,
            "lockout_frame_jpg": lockout_jpg,
            "skeleton_keypoints_json": skel_json_path,
            "slowmo_mp4": slowmo_mp4,
        },
        "chart_svg": str(svg_path),
        "reps": reps[:20],
    }
    if scale_m_per_norm > 0:
        res["calibrated_mcv_m_s"] = round(mcv * scale_m_per_norm, 3)
    return res


def biomech_history(*, exercise: str = "", limit: int = 10, paths: OmegaPaths | None = None) -> dict[str, Any]:
    p = paths or get_paths()
    con = _connect_hist(p)
    try:
        if exercise.strip():
            rows = con.execute(
                "SELECT id, ts, exercise, load_kg, video_name, reps, peak_vel, mcv, vel_loss_pct, rom_deg, drift_pct FROM lift_sessions WHERE exercise = ? ORDER BY ts DESC LIMIT ?",
                (exercise.strip().lower(), max(1, int(limit))),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, ts, exercise, load_kg, video_name, reps, peak_vel, mcv, vel_loss_pct, rom_deg, drift_pct FROM lift_sessions ORDER BY ts DESC LIMIT ?",
                (max(1, int(limit))),
            ).fetchall()
        return {"ok": True, "count": len(rows), "sessions": [dict(r) for r in rows]}
    finally:
        con.close()
