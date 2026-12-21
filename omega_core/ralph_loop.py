"""OMEGA Ralph Loop: Unattended Multi-Hour Autonomous Runner ($0 stdlib).

Implements crash-safe, anti-spin, multi-hour unattended iteration on top of
omega-bg:
  - Durable per-iteration checkpointing (~/.antigem/omega/ralph/<job_id>/state.json
    and append-only history.jsonl) so killed/interrupted runs resume cleanly.
  - Anti-spin stuck-loop detection: fingerprints (exit_code + normalized output
    tail) and halts immediately when identical state repeats `max_same_state`
    times in a row.
  - Consecutive failure circuit breaker + exponential backoff for transient blips.
  - Completion detection via done-file, stdout regex, or clean exit code.
  - Optional `--bg` launch via omega-bg so long jobs run unattended in background.
"""
from __future__ import annotations

import argparse
import hashlib
from contextlib import suppress
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from omega_core import fast_json
from omega_core.session_monitor import LivelockMonitor

HOME = Path.home()
RALPH_DIR = HOME / ".antigem" / "omega" / "ralph"


def _job_dir(job_id: str, root: Path = RALPH_DIR) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", job_id).strip("_") or "default"
    return root / safe_id


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(fast_json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _fingerprint(rc: int, output_text: str) -> str:
    tail_lines = [ln.strip() for ln in output_text.splitlines()[-40:] if ln.strip()]
    normalized = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}\S*\b", "<TS>", "\n".join(tail_lines))
    normalized = re.sub(r"\b\d+\.\d+s\b", "<DUR>", normalized)
    raw = f"rc={rc}\n{normalized}".encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()[:16]


def run_ralph_loop(
    job_id: str,
    cmd: list[str],
    *,
    cwd: str | Path | None = None,
    max_iters: int = 20,
    max_hours: float = 4.0,
    step_timeout_s: int = 300,
    max_same_state: int = 3,
    max_consecutive_failures: int = 5,
    backoff_s: float = 2.0,
    done_file: str | None = None,
    done_regex: str | None = None,
    stop_on_zero: bool = False,
    resume: bool = False,
    root: Path = RALPH_DIR,
    relay_on_livelock: bool = False,
    max_relay_resets: int = 2,
    relay_clean_cmd: list[str] | None = None,
) -> dict[str, Any]:
    """Run or resume a crash-safe, anti-spin Ralph Loop."""
    jdir = _job_dir(job_id, root)
    jdir.mkdir(parents=True, exist_ok=True)
    state_path = jdir / "state.json"
    history_path = jdir / "history.jsonl"
    stop_flag = jdir / "STOP"
    if stop_flag.exists():
        stop_flag.unlink(missing_ok=True)

    run_cwd = str(Path(cwd).resolve()) if cwd else os.getcwd()
    now = time.time()

    if resume and state_path.exists():
        state = fast_json.loads(state_path.read_text(encoding="utf-8"))
        cmd = list(state.get("cmd") or cmd)
        run_cwd = str(state.get("cwd") or run_cwd)
        state["status"] = "RUNNING"
        state["resumed_at"] = round(now, 2)
        state["pid"] = os.getpid()
        state.setdefault("relay_resets", 0)
    else:
        state = {
            "job_id": job_id,
            "cmd": list(cmd),
            "cwd": run_cwd,
            "status": "RUNNING",
            "reason": "",
            "pid": os.getpid(),
            "started_at": round(now, 2),
            "updated_at": round(now, 2),
            "iter": 0,
            "max_iters": int(max_iters),
            "max_hours": float(max_hours),
            "step_timeout_s": int(step_timeout_s),
            "max_same_state": int(max_same_state),
            "max_consecutive_failures": int(max_consecutive_failures),
            "backoff_s": float(backoff_s),
            "done_file": done_file,
            "done_regex": done_regex,
            "stop_on_zero": bool(stop_on_zero),
            "consecutive_failures": 0,
            "same_state_streak": 0,
            "last_fingerprint": "",
            "last_rc": None,
            "relay_resets": 0,
        }

    _atomic_write_json(state_path, state)
    livelock_mon = LivelockMonitor(working_set_tokens=0)
    deadline = float(state["started_at"]) + (float(state["max_hours"]) * 3600.0)
    compiled_re = re.compile(state["done_regex"]) if state.get("done_regex") else None

    def _try_relay_reset(step_num: int) -> bool:
        nonlocal livelock_mon
        if not relay_on_livelock:
            return False
        if int(state.get("relay_resets", 0)) >= int(max_relay_resets):
            return False
        state["relay_resets"] = int(state.get("relay_resets", 0)) + 1
        livelock_mon = LivelockMonitor()
        state["same_state_streak"] = 0
        state["last_fingerprint"] = ""
        state["consecutive_failures"] = 0
        if relay_clean_cmd:
            with suppress(Exception):
                subprocess.run(relay_clean_cmd, cwd=state["cwd"], capture_output=True, text=True, timeout=30)
        with history_path.open("a", encoding="utf-8") as hf:
            hf.write(
                fast_json.dumps(
                    {
                        "iter": step_num,
                        "event": "relay_reset",
                        "relay_resets": state["relay_resets"],
                        "ts": round(time.time(), 2),
                    }
                )
                + "\n"
            )
        _atomic_write_json(state_path, state)
        return True

    while int(state["iter"]) < int(state["max_iters"]):
        if stop_flag.exists():
            state["status"] = "STOPPED"
            state["reason"] = "stop_flag_requested"
            break
        if time.time() >= deadline:
            state["status"] = "TIME_BUDGET_REACHED"
            state["reason"] = f"exceeded_{state['max_hours']}h"
            break
        if state.get("done_file") and Path(state["done_file"]).exists():
            state["status"] = "COMPLETED"
            state["reason"] = f"done_file_present:{state['done_file']}"
            break

        step_num = int(state["iter"]) + 1
        t0 = time.monotonic()
        timed_out = False
        try:
            proc = subprocess.run(
                state["cmd"],
                cwd=state["cwd"],
                capture_output=True,
                text=True,
                timeout=int(state["step_timeout_s"]),
            )
            rc = int(proc.returncode)
            combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            rc = 124
            out_s = exc.stdout if isinstance(exc.stdout, str) else ""
            err_s = exc.stderr if isinstance(exc.stderr, str) else ""
            combined = f"{out_s}\n{err_s}\n[RALPH_STEP_TIMEOUT after {state['step_timeout_s']}s]"

        elapsed_s = round(time.monotonic() - t0, 2)
        fp = _fingerprint(rc, combined)

        if fp == state.get("last_fingerprint"):
            state["same_state_streak"] = int(state["same_state_streak"]) + 1
        else:
            state["same_state_streak"] = 1
            state["last_fingerprint"] = fp

        if rc == 0:
            state["consecutive_failures"] = 0
        else:
            state["consecutive_failures"] = int(state["consecutive_failures"]) + 1

        state["iter"] = step_num
        state["last_rc"] = rc
        state["updated_at"] = round(time.time(), 2)

        entry = {
            "iter": step_num,
            "ts": state["updated_at"],
            "rc": rc,
            "timed_out": timed_out,
            "elapsed_s": elapsed_s,
            "fingerprint": fp,
            "same_state_streak": state["same_state_streak"],
            "consecutive_failures": state["consecutive_failures"],
            "tail": combined.strip()[-500:],
        }
        with history_path.open("a", encoding="utf-8") as hf:
            hf.write(fast_json.dumps(entry) + "\n")

        # Check completion conditions first
        if state.get("done_file") and Path(state["done_file"]).exists():
            state["status"] = "COMPLETED"
            state["reason"] = f"done_file_created:{state['done_file']}"
            _atomic_write_json(state_path, state)
            break
        if compiled_re and compiled_re.search(combined):
            state["status"] = "COMPLETED"
            state["reason"] = "done_regex_matched"
            _atomic_write_json(state_path, state)
            break
        if state.get("stop_on_zero") and rc == 0:
            state["status"] = "COMPLETED"
            state["reason"] = "exit_code_zero"
            _atomic_write_json(state_path, state)
            break

        # Check anti-spin & circuit-breaker guards
        if int(state["same_state_streak"]) >= int(state["max_same_state"]):
            if _try_relay_reset(step_num):
                continue
            state["status"] = "STUCK_LOOP"
            state["reason"] = f"identical_state_x{state['same_state_streak']}:{fp}"
            _atomic_write_json(state_path, state)
            break
        if int(state["consecutive_failures"]) >= int(state["max_consecutive_failures"]):
            state["status"] = "CIRCUIT_OPEN"
            state["reason"] = f"consecutive_failures_x{state['consecutive_failures']}"
            _atomic_write_json(state_path, state)
            break
        # Self-induced livelock breaker (arXiv:2612.29384): halt before spinning
        _ll = livelock_mon.record_tool(
            "run_command",
            {"cmd": list(state.get("cmd") or []), "cwd": state.get("cwd", "")},
            combined,
            turn=step_num,
        )
        if _ll.get("livelock"):
            if _try_relay_reset(step_num):
                continue
            state["status"] = "LIVELOCK_ABORT"
            state["reason"] = f"{_ll.get('kind')}:{_ll.get('recommendation', '')}"
            _atomic_write_json(state_path, state)
            break

        _atomic_write_json(state_path, state)

        # Backoff before next iteration if failed or positive backoff configured
        delay = float(state["backoff_s"])
        if rc != 0 and delay > 0:
            sleep_s = min(60.0, delay * (2 ** min(4, int(state["consecutive_failures"]) - 1)))
            time.sleep(sleep_s)
        elif delay > 0 and step_num < int(state["max_iters"]):
            time.sleep(delay)

    if state["status"] == "RUNNING":
        state["status"] = "MAX_ITERS_REACHED"
        state["reason"] = f"completed_{state['iter']}_of_{state['max_iters']}_iters"

    state["finished_at"] = round(time.time(), 2)
    state["updated_at"] = state["finished_at"]
    _atomic_write_json(state_path, state)
    return state


def get_ralph_status(job_id: str | None = None, *, root: Path = RALPH_DIR) -> dict[str, Any]:
    if not root.exists():
        return {"jobs": []}
    if job_id:
        sp = _job_dir(job_id, root) / "state.json"
        if not sp.exists():
            return {"ok": False, "error": f"job_not_found:{job_id}"}
        return fast_json.loads(sp.read_text(encoding="utf-8"))
    jobs: list[dict[str, Any]] = []
    for d in sorted(root.iterdir(), key=lambda p: p.name):
        sp = d / "state.json"
        if d.is_dir() and sp.exists():
            st = fast_json.loads(sp.read_text(encoding="utf-8"))
            jobs.append({
                "job_id": st.get("job_id", d.name),
                "status": st.get("status"),
                "iter": st.get("iter"),
                "max_iters": st.get("max_iters"),
                "last_rc": st.get("last_rc"),
                "reason": st.get("reason"),
                "updated_at": st.get("updated_at"),
            })
    return {"jobs": jobs}


def request_stop(job_id: str, *, root: Path = RALPH_DIR) -> dict[str, Any]:
    jdir = _job_dir(job_id, root)
    if not jdir.exists():
        return {"ok": False, "error": f"job_not_found:{job_id}"}
    (jdir / "STOP").write_text(f"stop_requested_at={time.time()}\n", encoding="utf-8")
    return {"ok": True, "job_id": job_id, "stop_flag": str(jdir / "STOP")}


def main_ralph(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omega ralph", description="Unattended Multi-Hour Ralph Loop Runner")
    sub = parser.add_subparsers(dest="action")

    p_start = sub.add_parser("start", help="Start a new Ralph Loop job")
    p_start.add_argument("job_id", help="Unique job name")
    p_start.add_argument("--max-iters", type=int, default=20)
    p_start.add_argument("--max-hours", type=float, default=4.0)
    p_start.add_argument("--step-timeout", type=int, default=300)
    p_start.add_argument("--max-same-state", type=int, default=3)
    p_start.add_argument("--max-failures", type=int, default=5)
    p_start.add_argument("--backoff", type=float, default=2.0)
    p_start.add_argument("--done-file", default=None)
    p_start.add_argument("--done-regex", default=None)
    p_start.add_argument("--stop-on-zero", action="store_true")
    p_start.add_argument("--bg", action="store_true", help="Launch detached via omega-bg")
    p_start.add_argument("cmd", nargs="*", help="Command after --")

    p_res = sub.add_parser("resume", help="Resume a previous Ralph Loop job from checkpoint")
    p_res.add_argument("job_id", help="Job name to resume")
    p_res.add_argument("--bg", action="store_true", help="Resume detached via omega-bg")

    p_st = sub.add_parser("status", help="Show status of one or all Ralph Loop jobs")
    p_st.add_argument("job_id", nargs="?", default=None)

    p_stop = sub.add_parser("stop", help="Request graceful stop for a Ralph Loop job")
    p_stop.add_argument("job_id", help="Job name to stop")

    raw_argv = list(argv or ["status"])
    explicit_cmd: list[str] = []
    if "--" in raw_argv:
        sep = raw_argv.index("--")
        explicit_cmd = raw_argv[sep + 1 :]
        raw_argv = raw_argv[:sep]
    args = parser.parse_args(raw_argv)

    if args.action == "start":
        cmd = explicit_cmd if explicit_cmd else list(args.cmd)
        if not cmd:
            print(fast_json.dumps({"ok": False, "error": "missing_command_after_--"}))
            return 2
        if args.bg:
            from omega_core.bg_supervisor import start_job

            inner = [
                sys.executable, "-m", "omega_core.cli", "ralph", "start", args.job_id,
                "--max-iters", str(args.max_iters),
                "--max-hours", str(args.max_hours),
                "--step-timeout", str(args.step_timeout),
                "--max-same-state", str(args.max_same_state),
                "--max-failures", str(args.max_failures),
                "--backoff", str(args.backoff),
            ]
            if args.done_file:
                inner.extend(["--done-file", args.done_file])
            if args.done_regex:
                inner.extend(["--done-regex", args.done_regex])
            if args.stop_on_zero:
                inner.append("--stop-on-zero")
            inner.append("--")
            inner.extend(cmd)
            out = start_job(f"ralph_{args.job_id}", inner, replace=True)
            print(fast_json.dumps(out, indent=2))
            return 0
        out = run_ralph_loop(
            args.job_id,
            cmd,
            max_iters=args.max_iters,
            max_hours=args.max_hours,
            step_timeout_s=args.step_timeout,
            max_same_state=args.max_same_state,
            max_consecutive_failures=args.max_failures,
            backoff_s=args.backoff,
            done_file=args.done_file,
            done_regex=args.done_regex,
            stop_on_zero=args.stop_on_zero,
        )
        print(fast_json.dumps(out, indent=2))
        return 0

    if args.action == "resume":
        if args.bg:
            from omega_core.bg_supervisor import start_job

            inner = [sys.executable, "-m", "omega_core.cli", "ralph", "resume", args.job_id]
            out = start_job(f"ralph_{args.job_id}", inner, replace=True)
            print(fast_json.dumps(out, indent=2))
            return 0
        out = run_ralph_loop(args.job_id, [], resume=True)
        print(fast_json.dumps(out, indent=2))
        return 0

    if args.action == "stop":
        print(fast_json.dumps(request_stop(args.job_id), indent=2))
        return 0

    print(fast_json.dumps(get_ralph_status(getattr(args, "job_id", None)), indent=2))
    return 0
