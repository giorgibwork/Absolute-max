"""OMEGA Anti-Rot Engine: Stdout Compressor, Disposable Subagent Workers, & Lossless STATE.md Checkpoints.

Pure Python 3 stdlib, $0.00, Android/Termux-safe (uses $TMPDIR, never /tmp).
Gives local agy & OpenCode sessions the same 3 anti-rot barriers that keep cloud sessions sharp:
1. `run_compressed`: Caps noisy terminal stdout to <=30 high-signal lines while saving full raw logs.
2. `run_worker` / `run_parallel_workers`: Spawns clean-slate headless `agy -p` subagents so heavy
   file reading or multi-angle research never pollutes the main chat context.
3. `write_state_checkpoint`: Auto-generates a compact, lossless STATE.md snapshot once a session
   crosses a transcript byte threshold (default 150 KB).
"""
from __future__ import annotations

import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_ERR_RX = re.compile(
    r"(?:Traceback|Error:|Exception:|FAIL:|FAILED|AssertionError|SyntaxError|ModuleNotFoundError|PermissionError)",
    re.IGNORECASE,
)


def _tmp_log_dir() -> Path:
    base = os.environ.get("TMPDIR") or os.path.expanduser("~/.antigem/tmp")
    d = Path(base) / "omega_logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def compress_output(
    text: str,
    returncode: int,
    *,
    max_lines: int = 28,
    log_path: str = "",
) -> str:
    """Compress raw command output into high-signal lines without losing error traces."""
    lines = text.splitlines()
    total = len(lines)
    if total <= max_lines:
        return text.strip()

    if returncode != 0:
        err_lines = [line for line in lines if _ERR_RX.search(line)]
        tail = lines[-16:]
        picked: list[str] = []
        seen: set[str] = set()
        for line in (err_lines[:10] + tail):
            if line not in seen:
                seen.add(line)
                picked.append(line)
        header = f"[exit={returncode} | {total} lines -> {len(picked)} error/tail lines | full log: {log_path}]"
        return "\n".join([header, *picked[:max_lines]])

    head_n = max(6, max_lines // 3)
    tail_n = max(8, max_lines - head_n - 1)
    omitted = total - head_n - tail_n
    marker = f"... [{omitted} lines compressed -> full log: {log_path}] ..."
    return "\n".join([*lines[:head_n], marker, *lines[-tail_n:]])


def run_compressed(
    cmd: list[str] | str,
    *,
    cwd: str | None = None,
    timeout: int = 120,
    max_lines: int = 28,
) -> dict[str, Any]:
    """Run a command, save full raw output to $TMPDIR/omega_logs/, and return compressed output."""
    t0 = time.perf_counter()
    use_shell = isinstance(cmd, str)
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        shell=use_shell,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    raw = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    log_file = _tmp_log_dir() / f"cmd_{int(time.time() * 1000)}.log"
    log_file.write_text(raw, encoding="utf-8", errors="replace")

    compressed = compress_output(raw, proc.returncode, max_lines=max_lines, log_path=str(log_file))
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "ms": ms,
        "raw_lines": len(raw.splitlines()),
        "compressed_lines": len(compressed.splitlines()),
        "log_path": str(log_file),
        "output": compressed,
    }


def run_worker(
    prompt: str,
    *,
    cwd: str | None = None,
    agy_bin: str | None = None,
    timeout: int = 90,
    max_chars: int = 2400,
) -> dict[str, Any]:
    """Spawn a clean-slate headless `agy -p` worker with all verbose hooks disabled."""
    t0 = time.perf_counter()
    exe = agy_bin or os.path.expanduser("~/.local/bin/agy")
    if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
        exe = "agy"

    env = os.environ.copy()
    env["OMEGA_VERBOSE_SESSION"] = "0"
    env["OMEGA_VERBOSE_ROUTER"] = "0"
    env["OMEGA_PROSE_STOP_HOOK"] = "0"

    framed = (
        "You are a clean-slate worker subagent. Investigate directly and return ONLY a dense, "
        "verified summary (max 20 lines, exact file paths/numbers, zero fluff).\n\nTASK:\n"
        + prompt.strip()
    )
    try:
        proc = subprocess.run(
            [exe, "-p", framed],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if len(out) > max_chars:
            out = out[:max_chars] + "\n...[truncated by omega-worker]..."
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "output": out,
        }
    except Exception as exc:
        return {
            "ok": False,
            "returncode": 127,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "output": f"worker_error: {type(exc).__name__}: {exc}",
        }


def run_parallel_workers(
    prompts: list[str],
    *,
    cwd: str | None = None,
    agy_bin: str | None = None,
    timeout: int = 90,
    max_workers: int = 3,
) -> list[dict[str, Any]]:
    """Run independent orthogonal angles concurrently in isolated clean-slate workers."""
    cap = max(1, min(max_workers, len(prompts)))
    results: list[dict[str, Any]] = [{} for _ in prompts]
    with concurrent.futures.ThreadPoolExecutor(max_workers=cap) as ex:
        fut_map = {
            ex.submit(run_worker, p, cwd=cwd, agy_bin=agy_bin, timeout=timeout): idx
            for idx, p in enumerate(prompts)
        }
        for fut in concurrent.futures.as_completed(fut_map):
            idx = fut_map[fut]
            results[idx] = fut.result()
    return results


def _git_out(repo_root: str, args: list[str]) -> str:
    try:
        p = subprocess.run(
            ["git", "-C", repo_root, *args],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception:
        return ""


def write_state_checkpoint(
    repo_root: str,
    *,
    objective: str = "",
    transcript_path: str = "",
    threshold_bytes: int = 150_000,
    force: bool = False,
) -> dict[str, Any]:
    """Write a compact lossless STATE.md checkpoint if forced or transcript exceeds threshold."""
    t_bytes = os.path.getsize(transcript_path) if (transcript_path and os.path.isfile(transcript_path)) else 0
    if not force and t_bytes < threshold_bytes:
        return {"written": False, "transcript_bytes": t_bytes, "threshold_bytes": threshold_bytes}

    branch = _git_out(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"]) or "unknown"
    head = _git_out(repo_root, ["log", "-n", "3", "--oneline"]) or "(no commits)"
    diff_stat = _git_out(repo_root, ["diff", "--stat"]) or "(clean working tree)"
    status_short = _git_out(repo_root, ["status", "-sb"]) or ""

    state_md = Path(repo_root) / "STATE.md"
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    content = (
        f"# Active Session Checkpoint ({ts})\n\n"
        f"- **Branch:** `{branch}`\n"
        f"- **Transcript size:** `{t_bytes}` bytes\n"
        + (f"- **Objective:** {objective.strip()}\n" if objective.strip() else "")
        + f"\n## Recent Commits\n```\n{head}\n```\n"
        + f"\n## Working Tree\n```\n{status_short}\n{diff_stat}\n```\n"
        + "\n## Resume Prompt\n"
        + "Read `STATE.md` and `git diff --stat`, then continue directly from the working tree state.\n"
    )
    state_md.write_text(content, encoding="utf-8")
    return {"written": True, "path": str(state_md), "transcript_bytes": t_bytes}


def _cli() -> int:
    if len(sys.argv) < 2:
        print("Usage: antirot.py [run <cmd...> | worker <prompt> | parallel <p1> <p2>... | state [repo] [objective]]")
        return 2
    mode = sys.argv[1]
    if mode == "run":
        if len(sys.argv) < 3:
            return 2
        res = run_compressed(sys.argv[2:])
        print(res["output"])
        return int(res["returncode"])
    if mode == "worker":
        res = run_worker(" ".join(sys.argv[2:]))
        print(res["output"])
        return int(res["returncode"])
    if mode == "parallel":
        outs = run_parallel_workers(sys.argv[2:])
        for i, r in enumerate(outs, 1):
            print(f"=== ANGLE {i} (ok={r.get('ok')}, {r.get('ms')}ms) ===\n{r.get('output','')}\n")
        return 0 if all(r.get("ok") for r in outs) else 1
    if mode == "state":
        if "--help" in sys.argv:
            print("Usage: omega-state [repo] [objective]")
            return 0
        repo = sys.argv[2] if len(sys.argv) >= 3 else os.getcwd()
        obj = " ".join(sys.argv[3:]) if len(sys.argv) >= 4 else ""
        res = write_state_checkpoint(repo, objective=obj, force=True)
        print(f"STATE.md written: {res.get('path')}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
