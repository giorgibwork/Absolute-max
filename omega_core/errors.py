"""Structured never-raise error sink replacing silent `except Exception: pass` (OMEGA v10 P1)."""
from __future__ import annotations

import collections
import json
import os
import threading
import time
from typing import Any

_LOCK = threading.Lock()
_COUNTS: collections.Counter[str] = collections.Counter()
_MAX_LINES = 500


def _errors_log_path() -> str:
    base = os.environ.get("OMEGA_HOME") or os.path.join(os.path.expanduser("~"), ".antigem")
    return os.path.join(base, "state", "errors.jsonl")


def swallow(tag: str, exc: BaseException, *, hot: bool = False, state_dir: str | None = None,
            synthetic: bool | None = None) -> None:
    """Count and (unless hot=True) ring-buffer a caught non-fatal exception. Never raises."""
    try:
        if synthetic is None:
            synthetic = bool(
                state_dir is not None
                or str(tag or "").lower().startswith(("test", "unit_test", "e2e", "unfakeable", "synthetic"))
            )
        with _LOCK:
            if state_dir is None and not synthetic:
                _COUNTS[tag] += 1
        if hot:
            return
        if state_dir:
            lp = os.path.join(state_dir, "errors.jsonl")
        elif synthetic:
            lp = os.path.join(os.path.dirname(_errors_log_path()), "synthetic_errors.jsonl")
        else:
            lp = _errors_log_path()
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        rec = json.dumps(
            {"ts": int(time.time()), "tag": tag, "type": type(exc).__name__, "msg": str(exc)[:200],
             "synthetic": bool(synthetic), "origin": "synthetic" if synthetic else "live"},
            ensure_ascii=False,
        )
        with _LOCK:
            with open(lp, "a", encoding="utf-8") as f:
                f.write(rec + "\n")
            if os.path.getsize(lp) > 96 * 1024:
                with open(lp, encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()[-_MAX_LINES:]
                tmp = lp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(lines)
                os.replace(tmp, lp)
    except Exception:
        # Ultimate last-resort boundary: the error logger itself must never crash callers.
        return


def get_error_summary_24h() -> dict[str, Any]:
    """Return per-tag swallowed error counts from the last 24 hours + in-process memory."""
    counts: collections.Counter[str] = collections.Counter()
    with _LOCK:
        counts.update(_COUNTS)
    cutoff = int(time.time()) - 86400
    lp = _errors_log_path()
    if os.path.isfile(lp):
        try:
            with open(lp, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        synthetic = bool(
                            row.get("synthetic") or str(row.get("origin") or "").lower() == "synthetic"
                            or str(row.get("tag") or "").lower().startswith(
                                ("test", "unit_test", "e2e", "unfakeable", "synthetic")
                            )
                        )
                        if not synthetic and int(row.get("ts", 0)) >= cutoff:
                            counts[str(row.get("tag", "unknown"))] += 1
                    except Exception:
                        continue
        except Exception:
            return {"total": sum(counts.values()), "by_tag": dict(counts.most_common(15)), "flagged_gt_20": {}}
    flagged = {k: v for k, v in counts.items() if v > 20}
    return {"total": sum(counts.values()), "by_tag": dict(counts.most_common(15)), "flagged_gt_20": flagged}
