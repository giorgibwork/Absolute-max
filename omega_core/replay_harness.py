"""Keyless JSONL Transcript Replay Harness (DeepSeek Harness pattern).

The same committed `.jsonl` fixture is both the replay input and the expected
normalized output, allowing deterministic offline regression testing of hooks,
policy decisions, and tool-dispatch loops with zero API calls or secrets.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from omega_core import fast_json

VOLATILE_KEYS = frozenset({"ts", "updated_at", "elapsed_s", "pid", "started_at"})


def normalize_record(obj: Any) -> Any:
    """Strip volatile timing/PID fields so replay diffs stay deterministic."""
    if isinstance(obj, dict):
        return {k: normalize_record(v) for k, v in sorted(obj.items()) if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [normalize_record(x) for x in obj]
    return obj


def record_fixture(path: str | Path, turns: list[dict[str, Any]], handler: Callable[[dict[str, Any]], Any]) -> list[dict[str, Any]]:
    """Run handler over each input turn and persist input + normalized expected output to JSONL."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    with p.open("w", encoding="utf-8") as f:
        for turn in turns:
            out = handler(turn)
            row = {"input": turn, "expected": normalize_record(out)}
            rows.append(row)
            f.write(fast_json.dumps(row, sort_keys=True) + "\n")
    return rows


def replay_fixture(path: str | Path, handler: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """Replay a recorded JSONL fixture through handler and report any normalized diffs."""
    p = Path(path)
    mismatches: list[dict[str, Any]] = []
    total = 0
    with p.open("r", encoding="utf-8") as f:
        for idx, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            total += 1
            row = fast_json.loads(line)
            actual = normalize_record(handler(row["input"]))
            expected = row["expected"]
            if actual != expected:
                mismatches.append({"line": idx, "input": row["input"], "expected": expected, "actual": actual})
    return {"ok": len(mismatches) == 0, "total": total, "mismatches": mismatches}
