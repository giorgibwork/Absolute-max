"""Named background process supervisor and ephemeral scratch helper for AntiGem.

Replaces fragile `sleep`/poll loops with named background jobs, blocking port/log
waiters, and clean per-session scratch directories under $TMPDIR (never /tmp).
"""

from __future__ import annotations

import argparse
import json
from omega_core import fast_json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
import uuid
from pathlib import Path

_SPAWNED_PROCS: dict[int, subprocess.Popen[bytes]] = {}


def _reap_spawned() -> None:
    for pid in list(_SPAWNED_PROCS):
        proc = _SPAWNED_PROCS[pid]
        if proc.poll() is not None:
            _SPAWNED_PROCS.pop(pid, None)


def _tmp_root() -> Path:
    base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
    root = Path(base)
    root.mkdir(parents=True, exist_ok=True)
    return root


def state_dir() -> Path:
    d = _tmp_root() / "omega_bg"
    d.mkdir(parents=True, exist_ok=True)
    return d


def scratch_root() -> Path:
    d = _tmp_root() / "omega_scratch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip())
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid job name: {name!r}")
    return cleaned


def _meta_path(name: str) -> Path:
    return state_dir() / f"{_safe_name(name)}.json"


def _log_path(name: str) -> Path:
    return state_dir() / f"{_safe_name(name)}.log"


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    _reap_spawned()
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.exists():
        try:
            parts = stat_file.read_text(encoding="utf-8", errors="ignore").rsplit(")", 1)
            if len(parts) == 2 and parts[1].strip().startswith("Z"):
                return False
        except OSError:
            pass
    return True


def _load_meta(name: str) -> dict | None:
    p = _meta_path(name)
    if not p.exists():
        return None
    try:
        return fast_json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def start_job(
    name: str,
    cmd: list[str],
    *,
    cwd: str | None = None,
    replace: bool = False,
) -> dict:
    if not cmd:
        raise ValueError("Command cannot be empty")
    safe = _safe_name(name)
    existing = _load_meta(safe)
    if existing and is_pid_alive(int(existing.get("pid", 0))):
        if not replace:
            raise RuntimeError(
                f"Job '{safe}' is already running (pid={existing['pid']}). "
                "Use --replace or stop it first."
            )
        stop_job(safe)

    log_file = _log_path(safe)
    with log_file.open("wb") as fh:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd or os.getcwd(),
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    _SPAWNED_PROCS[proc.pid] = proc

    meta = {
        "name": safe,
        "pid": proc.pid,
        "cmd": cmd,
        "cwd": cwd or os.getcwd(),
        "log": str(log_file),
        "started_at": round(time.time(), 3),
    }
    _meta_path(safe).write_text(fast_json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def stop_job(name: str, *, grace_sec: float = 3.0) -> dict:
    safe = _safe_name(name)
    meta = _load_meta(safe)
    if not meta:
        return {"name": safe, "stopped": False, "reason": "not_found"}

    pid = int(meta.get("pid", 0))
    if not is_pid_alive(pid):
        _meta_path(safe).unlink(missing_ok=True)
        _reap_spawned()
        return {"name": safe, "pid": pid, "stopped": True, "was_alive": False}

    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            break
        except PermissionError:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                break

        deadline = time.monotonic() + (grace_sec if sig == signal.SIGTERM else 1.0)
        while time.monotonic() < deadline:
            if not is_pid_alive(pid):
                break
            time.sleep(0.1)
        if not is_pid_alive(pid):
            break

    _reap_spawned()
    alive = is_pid_alive(pid)
    if not alive:
        _meta_path(safe).unlink(missing_ok=True)
    return {"name": safe, "pid": pid, "stopped": not alive, "was_alive": True}


def list_jobs() -> list[dict]:
    _reap_spawned()
    jobs: list[dict] = []
    for p in sorted(state_dir().glob("*.json")):
        try:
            meta = fast_json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        pid = int(meta.get("pid", 0))
        log_p = Path(meta.get("log", ""))
        jobs.append(
            {
                "name": meta.get("name", p.stem),
                "pid": pid,
                "alive": is_pid_alive(pid),
                "log_bytes": log_p.stat().st_size if log_p.exists() else 0,
                "log": str(log_p),
                "cmd": meta.get("cmd", []),
            }
        )
    return jobs


def wait_port(port: int, *, host: str = "127.0.0.1", timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def wait_log(name: str, pattern: str, *, timeout: float = 15.0) -> tuple[bool, str]:
    safe = _safe_name(name)
    rx = re.compile(pattern)
    log_p = _log_path(safe)
    deadline = time.monotonic() + max(0.1, timeout)

    while time.monotonic() < deadline:
        if log_p.exists():
            text = log_p.read_text(encoding="utf-8", errors="replace")
            m = rx.search(text)
            if m:
                return True, m.group(0)
        meta = _load_meta(safe)
        if meta and not is_pid_alive(int(meta.get("pid", 0))):
            if log_p.exists():
                text = log_p.read_text(encoding="utf-8", errors="replace")
                m = rx.search(text)
                if m:
                    return True, m.group(0)
            return False, "process_exited_before_match"
        time.sleep(0.15)
    return False, "timeout"


def read_logs(name: str, *, tail: int = 50) -> str:
    log_p = _log_path(name)
    if not log_p.exists():
        return ""
    lines = log_p.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max(1, tail) :])


def new_scratch(label: str | None = None) -> Path:
    tag = _safe_name(label) if label else uuid.uuid4().hex[:8]
    path = scratch_root() / f"s_{int(time.time())}_{tag}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def clean_scratch(*, max_age_hours: float = 24.0) -> list[str]:
    cutoff = time.time() - max(0.0, max_age_hours) * 3600.0
    removed: list[str] = []
    for child in sorted(scratch_root().iterdir()):
        try:
            if child.stat().st_mtime <= cutoff:
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
                removed.append(str(child))
        except OSError:
            continue
    return removed



def run_auto_bg(
    name: str,
    cmd: list[str],
    *,
    detach_after_sec: float = 5.0,
    cwd: str | None = None,
) -> dict:
    """DeepSeek Super-Agent pattern: run command in foreground up to detach_after_sec;
    if still running, seamlessly promote it to a tracked background job and return its handle."""
    if not cmd:
        raise ValueError("cmd must not be empty")
    safe = _safe_name(name)
    log_file = _log_path(safe)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    with open(log_file, "ab") as lf:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    _SPAWNED_PROCS[proc.pid] = proc
    meta = {
        "name": safe,
        "pid": proc.pid,
        "cmd": cmd,
        "cwd": cwd or os.getcwd(),
        "log_path": str(log_file),
        "started_at": time.time(),
        "detach_after_sec": detach_after_sec,
    }
    _meta_path(safe).write_text(fast_json.dumps(meta, indent=2), encoding="utf-8")
    try:
        rc = proc.wait(timeout=max(0.05, float(detach_after_sec)))
        elapsed = round(time.monotonic() - t0, 3)
        out = log_file.read_text(encoding="utf-8", errors="replace")
        return {
            "status": "completed",
            "name": safe,
            "pid": proc.pid,
            "returncode": rc,
            "elapsed_s": elapsed,
            "output": out[-4000:],
            "log_path": str(log_file),
        }
    except subprocess.TimeoutExpired:
        elapsed = round(time.monotonic() - t0, 3)
        return {
            "status": "backgrounded",
            "name": safe,
            "pid": proc.pid,
            "elapsed_s": elapsed,
            "log_path": str(log_file),
            "hint": f"Still running after {detach_after_sec}s; inspect with `omega-bg logs {safe}` or `omega-bg stop {safe}`",
        }


def watchdog_check(*, stall_sec: float = 120.0, auto_recover: bool = False) -> dict:
    """DeepSeek Super-Agent watchdog: detect dead or stalled background workers,
    write a recovery note, and optionally restart stalled jobs."""
    now = time.time()
    jobs = list_jobs()
    healthy: list[dict] = []
    stalled: list[dict] = []
    dead: list[dict] = []
    recovered: list[dict] = []
    notes_path = state_dir() / "recovery_notes.jsonl"

    for j in jobs:
        name = j.get("name", "")
        lp = Path(j.get("log_path", ""))
        mtime = lp.stat().st_mtime if lp.exists() else float(j.get("started_at", now))
        idle_s = round(max(0.0, now - mtime), 1)
        entry = {
            "name": name,
            "pid": j.get("pid"),
            "alive": bool(j.get("alive")),
            "idle_s": idle_s,
            "log_path": str(lp),
        }
        if not j.get("alive"):
            dead.append(entry)
            continue
        if idle_s >= stall_sec:
            stalled.append(entry)
            note = {
                "ts": int(now),
                "name": name,
                "pid": j.get("pid"),
                "idle_s": idle_s,
                "action": "recover" if auto_recover else "flagged_stalled",
                "cmd": j.get("cmd", []),
            }
            with open(notes_path, "a", encoding="utf-8") as nf:
                nf.write(fast_json.dumps(note) + "\n")
            if auto_recover and j.get("cmd"):
                stop_job(name, grace_sec=2.0)
                new_meta = start_job(name, list(j["cmd"]), cwd=j.get("cwd"), replace=True)
                recovered.append({"name": name, "new_pid": new_meta.get("pid"), "old_pid": j.get("pid")})
        else:
            healthy.append(entry)

    return {
        "checked": len(jobs),
        "healthy": healthy,
        "stalled": stalled,
        "dead": dead,
        "recovered": recovered,
        "notes_path": str(notes_path),
    }

def main_bg(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omega-bg", description="Named background process supervisor")
    sub = parser.add_subparsers(dest="action", required=True)

    p_start = sub.add_parser("start", help="Start a named background job")
    p_start.add_argument("name")
    p_start.add_argument("--cwd", default=None)
    p_start.add_argument("--replace", action="store_true")
    p_start.add_argument("cmd", nargs=argparse.REMAINDER)

    p_wp = sub.add_parser("wait-port", help="Wait for TCP port to accept connections")
    p_wp.add_argument("port", type=int)
    p_wp.add_argument("--host", default="127.0.0.1")
    p_wp.add_argument("--timeout", type=float, default=15.0)

    p_wl = sub.add_parser("wait-log", help="Wait for regex match in a job's log")
    p_wl.add_argument("name")
    p_wl.add_argument("pattern")
    p_wl.add_argument("--timeout", type=float, default=15.0)

    sub.add_parser("list", help="List tracked background jobs")

    p_logs = sub.add_parser("logs", help="Tail logs for a job")
    p_logs.add_argument("name")
    p_logs.add_argument("--tail", type=int, default=50)

    p_stop = sub.add_parser("stop", help="Stop a named background job")
    p_stop.add_argument("name")

    p_run = sub.add_parser("run", help="Run foreground up to --detach seconds, then auto-background")
    p_run.add_argument("name")
    p_run.add_argument("--detach", type=float, default=5.0)
    p_run.add_argument("--cwd", default=None)
    p_run.add_argument("cmd", nargs=argparse.REMAINDER)

    p_wd = sub.add_parser("watchdog", help="Check tracked jobs for dead/stalled workers")
    p_wd.add_argument("--stall", type=float, default=120.0)
    p_wd.add_argument("--recover", action="store_true")

    args = parser.parse_args(argv)

    if args.action == "start":
        cmd = list(args.cmd)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        meta = start_job(args.name, cmd, cwd=args.cwd, replace=args.replace)
        print(fast_json.dumps(meta))
        return 0
    if args.action == "wait-port":
        ok = wait_port(args.port, host=args.host, timeout=args.timeout)
        print(fast_json.dumps({"host": args.host, "port": args.port, "ready": ok}))
        return 0 if ok else 1
    if args.action == "wait-log":
        ok, detail = wait_log(args.name, args.pattern, timeout=args.timeout)
        print(fast_json.dumps({"name": args.name, "matched": ok, "detail": detail}))
        return 0 if ok else 1
    if args.action == "list":
        print(fast_json.dumps(list_jobs(), indent=2))
        return 0
    if args.action == "logs":
        print(read_logs(args.name, tail=args.tail))
        return 0
    if args.action == "stop":
        res = stop_job(args.name)
        print(fast_json.dumps(res))
        return 0 if res.get("stopped") else 1
    if args.action == "run":
        cmd = list(args.cmd)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        res = run_auto_bg(args.name, cmd, detach_after_sec=args.detach, cwd=args.cwd)
        print(fast_json.dumps(res))
        return 0 if res.get("status") == "backgrounded" else int(res.get("returncode", 0))
    if args.action == "watchdog":
        res = watchdog_check(stall_sec=args.stall, auto_recover=args.recover)
        print(fast_json.dumps(res, indent=2))
        return 0
    return 2


def main_scratch(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omega-scratch", description="Ephemeral $TMPDIR scratch manager")
    sub = parser.add_subparsers(dest="action", required=True)

    p_new = sub.add_parser("new", help="Create a fresh session scratch directory")
    p_new.add_argument("label", nargs="?", default=None)

    p_clean = sub.add_parser("clean", help="Remove stale scratch directories")
    p_clean.add_argument("--hours", type=float, default=24.0)

    sub.add_parser("root", help="Print scratch root directory")

    args = parser.parse_args(argv)
    if args.action == "new":
        print(str(new_scratch(args.label)))
        return 0
    if args.action == "clean":
        removed = clean_scratch(max_age_hours=args.hours)
        print(fast_json.dumps({"removed": removed, "count": len(removed)}))
        return 0
    if args.action == "root":
        print(str(scratch_root()))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main_bg())
