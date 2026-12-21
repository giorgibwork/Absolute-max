#!/usr/bin/env python3
"""Read-only, secret-redacted ground-truth snapshot for off-device audits."""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

def _run(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True, timeout=10)
        return (r.stdout or "").strip()
    except Exception as exc:
        return f"ERR:{type(exc).__name__}"


def main() -> int:
    from omega_core.daemon_auth import auth_headers

    daemon = {"up": False}
    try:
        request = urllib.request.Request("http://127.0.0.1:4444/api/health", headers=auth_headers())
        with urllib.request.urlopen(request, timeout=2) as resp:
            daemon = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        daemon = {"up": False, "error": type(exc).__name__}

    err_p = Path.home() / ".antigem" / "state" / "errors.jsonl"
    skills_p = Path.home() / ".antigem" / "omega" / "distilled_skills.json"
    skills_count = 0
    if skills_p.is_file():
        try:
            skills_count = len((json.loads(skills_p.read_text(encoding="utf-8"))).get("rules") or {})
        except Exception:
            skills_count = -1

    snap = {
        "git_status": _run(["git", "status", "-sb"]),
        "git_head": _run(["git", "log", "-1", "--oneline"]),
        "ahead_behind": _run(["git", "rev-list", "--left-right", "--count", "HEAD...origin/main"]),
        "daemon_4444": daemon,
        "errors_jsonl_bytes": err_p.stat().st_size if err_p.is_file() else 0,
        "distilled_rules": skills_count,
        "repo_root": str(REPO),
    }
    print(json.dumps(snap, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
