"""Live OMEGA Capability Registry: probe the real machine, never guess from memory.

Pure stdlib + ``omega_core`` leaves. Parses CLI subcommands from ``cli.py``,
MCP servers from the live Gemini/OpenCode config files, and probes local
daemons (each bounded to 0.25 s) so ``omega capabilities --json`` always
reports ground truth instead of a stale hardcoded list.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import OmegaPaths
from .errors import swallow as _omega_swallow

_SUBPARSER_RX = re.compile(r'(?<![A-Za-z0-9_])sub\.add_parser\(\s*["\']([a-z0-9_-]+)["\']')

_MCP_CONFIG_PATHS = (
    Path.home() / ".gemini" / "config" / "mcp_config.json",
    Path.home() / ".gemini" / "antigravity" / "mcp_config.json",
    Path.home() / ".config" / "opencode" / "opencode.json",
)

_HOOK_NAMES = ("omega-fast", "omega-pre-tool", "omega-post-tool", "omega-pre-invoke", "omega-stop-verify", "omega-statusline", "omega-hooks", "omega-scan")

_FREE_CODERS = (
    "opencode/muse-ember-1.1-free",
    "opencode/deepseek-v4.1-flash-free",
    "opencode/subq-savant-1.4-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/mimo-v2.6-flash-free",
)

_KEY_PACKAGES = ("curl_cffi", "scrapling", "httpx", "orjson", "numpy", "sympy", "duckdb")

_PROBE_TIMEOUT_S = 0.25


def _parse_cli_subcommands(cli_py: Path) -> list[str]:
    """Live union of add_parser names, _PASSTHROUGH_DISPATCH keys, and _POWER_KIT_CMDS."""
    names: set[str] = set()
    try:
        txt = cli_py.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return sorted(names)
    names.update(_SUBPARSER_RX.findall(txt))
    block = re.search(r"_PASSTHROUGH_DISPATCH\s*=\s*\{(.*?)\n\}", txt, re.DOTALL)
    if block:
        names.update(re.findall(r'["\']([a-z0-9_-]+)["\']\s*:', block.group(1)))
    for const in ("_POWER_KIT_CMDS", "_EXTRA_CMDS"):
        m = re.search(rf"{const}\s*=\s*frozenset\(\{{(.*?)\}}", txt, re.DOTALL)
        if m:
            names.update(re.findall(r'["\']([a-z0-9_-]+)["\']', m.group(1)))
    if '"capabilities"' in txt or "'capabilities'" in txt:
        names.add("capabilities")
    return sorted(names)


def _entry_command(entry: Any) -> str:
    if isinstance(entry, dict):
        cmd = entry.get("command")
        if isinstance(cmd, (list, tuple)):
            return " ".join(str(part) for part in cmd)
        if cmd:
            return str(cmd)
        return str(entry.get("url") or entry.get("serverUrl") or "")
    return str(entry or "")


def _codegraph_tool_names() -> list[str]:
    """Live omega-codegraph tool names from TOOL_SPECS when present, else _tools_list()."""
    try:
        from . import codegraph_mcp as _cg  # noqa: PLC2701 - live probe of the real module
    except Exception:
        return []
    specs = getattr(_cg, "TOOL_SPECS", None)
    if specs is None:
        try:
            specs = _cg._tools_list()  # noqa: SLF001 - the module's own live tool list
        except Exception:
            return []
    names: list[str] = []
    for item in specs or []:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict) and item.get("name"):
            names.append(str(item["name"]))
    return names


def _parse_mcp_servers() -> dict[str, dict[str, Any]]:
    servers: dict[str, dict[str, Any]] = {}
    for cfg_path in _MCP_CONFIG_PATHS:
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key in ("mcpServers", "mcp"):
            entries = data.get(key)
            if not isinstance(entries, dict):
                continue
            for name, entry in entries.items():
                record = servers.setdefault(str(name), {"command": "", "sources": [], "tools": []})
                command = _entry_command(entry)
                if command and not record["command"]:
                    record["command"] = command
                src = str(cfg_path)
                if src not in record["sources"]:
                    record["sources"].append(src)
    codegraph_py = Path(__file__).resolve().with_name("codegraph_mcp.py")
    if codegraph_py.is_file():
        record = servers.setdefault(
            "omega-codegraph",
            {"command": "python3 -m omega_core.cli codegraph-mcp", "sources": [], "tools": []},
        )
        if not record["sources"]:
            record["sources"].append("builtin_repo")
        record["tools"] = _codegraph_tool_names()
    return servers


def _tcp_probe(port: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    up = False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(_PROBE_TIMEOUT_S)
    try:
        sock.connect(("127.0.0.1", port))
        up = True
    except OSError:
        up = False
    finally:
        sock.close()
    return {"up": up, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


def _daemon_health_probe() -> dict[str, Any]:
    headers: dict[str, str] = {"Accept": "application/json"}
    try:
        from .daemon_auth import auth_headers

        headers.update(auth_headers())
    except Exception as exc:
        _omega_swallow("capability_registry_daemon_auth", exc, hot=True)
    req = urllib.request.Request("http://127.0.0.1:4444/api/health", headers=headers)
    t0 = time.perf_counter()
    status_code: int | None = None
    try:
        with urllib.request.urlopen(req, timeout=_PROBE_TIMEOUT_S) as resp:  # noqa: S310 - fixed loopback probe
            status_code = int(resp.status)
            resp.read(256)
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
    except (urllib.error.URLError, OSError, ValueError):
        status_code = None
    return {"up": status_code is not None, "status_code": status_code, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


def _unix_probe(sock_path: Path) -> dict[str, Any]:
    exists = sock_path.exists()
    if not exists:
        return {"up": False, "exists": False, "path": str(sock_path), "latency_ms": 0.0}
    t0 = time.perf_counter()
    up = False
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(_PROBE_TIMEOUT_S)
    try:
        sock.connect(str(sock_path))
        up = True
    except OSError:
        up = False
    finally:
        sock.close()
    return {"up": up, "exists": True, "path": str(sock_path), "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


def _probe_daemons(probe_live: bool) -> dict[str, Any]:
    sock_path = Path.home() / ".antigem" / "state" / "omegactld.sock"
    if not probe_live:
        return {
            "omega_daemon_4444": {"up": False, "probed": False, "status_code": None},
            "omega_llm_8080": {"up": False, "probed": False},
            "searxng_8888": {"up": False, "probed": False},
            "scrapling_4445": {"up": False, "probed": False},
            "omegactld": {"up": False, "probed": False, "exists": sock_path.exists(), "path": str(sock_path)},
        }
    return {
        "omega_daemon_4444": _daemon_health_probe(),
        "omega_llm_8080": _tcp_probe(8080),
        "searxng_8888": _tcp_probe(8888),
        "scrapling_4445": _tcp_probe(4445),
        "omegactld": _unix_probe(sock_path),
    }


def _collect_hooks() -> dict[str, dict[str, Any]]:
    local_bin = Path.home() / ".local" / "bin"
    hooks: dict[str, dict[str, Any]] = {}
    for name in _HOOK_NAMES:
        path = local_bin / name
        hooks[name] = {"path": str(path), "executable": bool(path.is_file() and os.access(path, os.X_OK))}
    return hooks


def _collect_databases() -> dict[str, dict[str, Any]]:
    home_db_dir = Path.home() / ".antigem"
    databases: dict[str, dict[str, Any]] = {}
    if not home_db_dir.is_dir():
        return databases
    for fp in sorted(home_db_dir.rglob("*.db")):
        try:
            size_kb = round(fp.stat().st_size / 1024.0, 1)
        except OSError:
            continue
        databases[fp.name] = {"path": str(fp), "size_kb": size_kb}
    return databases


def _collect_packages() -> dict[str, bool]:
    packages: dict[str, bool] = {}
    for name in _KEY_PACKAGES:
        try:
            packages[name] = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError, ModuleNotFoundError, AttributeError):
            packages[name] = False
    return packages


def build_capability_registry(*, probe_live: bool = True, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Assemble the live capability registry from the real filesystem and daemons."""
    if paths is not None:
        cli_py = Path(paths.repo_root) / "omega_core" / "cli.py"
        if not cli_py.is_file():
            cli_py = Path(__file__).resolve().with_name("cli.py")
    else:
        cli_py = Path(__file__).resolve().with_name("cli.py")
    return {
        "ok": True,
        "cli_subcommands": _parse_cli_subcommands(cli_py),
        "mcp_servers": _parse_mcp_servers(),
        "daemons": _probe_daemons(probe_live),
        "free_coders": list(_FREE_CODERS),
        "opencode_installed": bool(shutil.which("opencode")),
        "hooks": _collect_hooks(),
        "databases": _collect_databases(),
        "python_packages": _collect_packages(),
    }
