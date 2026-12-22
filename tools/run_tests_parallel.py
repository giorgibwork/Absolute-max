#!/usr/bin/env python3
"""Parallel stdlib unittest runner (OMEGA v10 P2.3) — isolated OMEGA_HOME per module."""
from __future__ import annotations

import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _run_module(mod_name: str) -> tuple[str, int, float, str]:
    t0 = time.perf_counter()
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    iso = tempfile.mkdtemp(prefix=f"omega_pt_{mod_name}_", dir=base)
    for sub in ("state", "memory", "omega", "uploads"):
        os.makedirs(os.path.join(iso, sub), exist_ok=True)
    env = dict(os.environ)
    env["OMEGA_HOME"] = iso
    try:
        try:
            r = subprocess.run(
                [sys.executable, "-W", "default", "-m", "unittest", f"tests.{mod_name}", "-q"],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
                timeout=150,
            )
            out = (r.stdout + r.stderr).strip()
            return mod_name, r.returncode, (time.perf_counter() - t0) * 1000.0, out
        except subprocess.TimeoutExpired as exc:
            out = f"TIMEOUT after 150s: {(exc.stdout or '')} {(exc.stderr or '')}".strip()
            return mod_name, 124, (time.perf_counter() - t0) * 1000.0, out
    finally:
        shutil.rmtree(iso, ignore_errors=True)


def main() -> int:
    t0 = time.perf_counter()
    mods = sorted(p.stem for p in (REPO / "tests").glob("test_*.py"))
    workers = min(len(mods), 4)
    failed = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
        for mod, rc, ms, out in ex.map(_run_module, mods):
            if rc != 0:
                failed.append((mod, rc, ms, out))
    wall = time.perf_counter() - t0
    if failed:
        for mod, rc, ms, out in failed:
            print(f"FAIL {mod} (rc={rc}, {ms:.0f}ms):\n{out}\n", file=sys.stderr)
        print(f"PARALLEL TESTS FAILED: {len(mods) - len(failed)}/{len(mods)} modules OK in {wall:.2f}s")
        return 1
    print(f"PARALLEL TESTS OK: {len(mods)}/{len(mods)} modules passed in {wall:.2f}s (workers={workers})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
