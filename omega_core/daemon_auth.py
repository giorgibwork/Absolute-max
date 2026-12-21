"""Local omega-daemon authentication helpers.

The daemon writes its bearer token to a private file. Callers read it at request
time so token rotation works without restarting local CLI tools.
"""
from __future__ import annotations

import os
from pathlib import Path


def token_file_path() -> Path:
    configured = os.environ.get("OMEGA_DAEMON_TOKEN_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    home = Path(os.environ.get("HOME") or str(Path.home())).expanduser()
    return home / ".antigem" / "state" / "omega_daemon_token"


def load_token() -> str | None:
    env_token = os.environ.get("OMEGA_DAEMON_TOKEN", "").strip()
    if env_token:
        return env_token
    try:
        token = token_file_path().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def auth_headers() -> dict[str, str]:
    token = load_token()
    return {"Authorization": f"Bearer {token}"} if token else {}
