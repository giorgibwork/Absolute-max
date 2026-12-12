"""Zero-hang daemon-thread fan-out helpers for OMEGA v21 ($0, pure stdlib).

Python's concurrent.futures.ThreadPoolExecutor creates non-daemon threads that
block interpreter exit even after shutdown(wait=False). All bounded network/IO
fan-out in OMEGA uses daemon=True threads so slow external APIs can never stall
CLI exit or OpenCode hooks.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Any
from collections.abc import Callable, Sequence


def run_bounded(fn: Callable[[], Any], *, timeout_sec: float) -> Any:
    """Run a single callable on a daemon thread with a hard wall-clock timeout."""
    out_q: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            out_q.put((True, fn()))
        except Exception as exc:
            out_q.put((False, exc))

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    try:
        ok, payload = out_q.get(timeout=max(0.05, float(timeout_sec)))
    except queue.Empty:
        raise TimeoutError(f"daemon_run_bounded_exceeded_{timeout_sec}s") from None
    if ok:
        return payload
    raise payload


def fanout_bounded(
    jobs: Sequence[tuple[str, Callable[[], Any]]],
    *,
    timeout_sec: float,
    on_error: Callable[[str, Exception], None] | None = None,
) -> tuple[list[tuple[str, Any]], list[str]]:
    """Run named zero-arg callables in parallel on daemon threads up to timeout_sec.

    Returns (completed_results[(name, value)], timed_out_or_failed_names).
    """
    if not jobs:
        return [], []
    out_q: queue.Queue[tuple[str, bool, Any]] = queue.Queue()
    pending = {name for name, _ in jobs}

    def _worker(_name: str, _fn: Callable[[], Any]) -> None:
        try:
            out_q.put((_name, True, _fn()))
        except Exception as exc:
            if on_error is not None:
                try:
                    on_error(_name, exc)
                except Exception:
                    pass
            out_q.put((_name, False, exc))

    for name, fn in jobs:
        threading.Thread(target=_worker, args=(name, fn), daemon=True).start()

    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    completed: list[tuple[str, Any]] = []
    failed: list[str] = []
    remaining = len(jobs)

    while remaining > 0:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        try:
            name, ok, val = out_q.get(timeout=min(0.25, rem))
            remaining -= 1
            pending.discard(name)
            if ok:
                completed.append((name, val))
            else:
                failed.append(name)
        except queue.Empty:
            continue

    failed.extend(sorted(pending))
    return completed, failed
