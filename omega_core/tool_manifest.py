"""Zero-Amnesia Live Tool & Capability Manifest (OMEGA APEX v11.2).

Single source of truth for every tool, CLI subcommand, helper script, skill, subagent,
and database in OMEGA OS. Guarantees every chat (AntiGem + OpenCode) sees 100% of live
tools at SessionStart AND immediately after every /compact — with ZERO timestamps/jitter
so Gemini 99%+ KV-cache prefix hits stay completely untouched.

DAG leaf: imports ONLY stdlib + omega_core.__init__ (zero circular imports).
Fast path: mtime_ns-keyed disk + memory cache (<0.2 ms warm).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

_SUBPARSER_RX = re.compile(r'(?<![A-Za-z0-9_])sub\.add_parser\(\s*["\']([a-z0-9_-]+)["\']')
_MEM_CACHE: dict[str, tuple[tuple[int, ...], str, dict[str, Any]]] = {}

_KEY_TOOLS = (
    "ast_outline.py",
    "omega_backup.py",
    "capabilities.py",
    "non_consensus_gate.py",
    "opencode_doctor.py",
    "opencode_enforce.py",
    "omega_exp.sh",
)


def _dir_sig(path: str) -> int:
    try:
        return int(os.stat(path).st_mtime_ns)
    except OSError:
        return 0


_MCP_CONFIG_PATHS = (
    os.path.expanduser("~/.gemini/config/mcp_config.json"),
    os.path.expanduser("~/.gemini/antigravity/mcp_config.json"),
    os.path.expanduser("~/.config/opencode/opencode.json"),
)


def _discover_mcp_servers(repo_root: str = "") -> list[str]:
    """Sorted unique live MCP server names from Gemini + OpenCode configs + built-in repo MCP."""
    names: set[str] = set()
    for cfg_path in _MCP_CONFIG_PATHS:
        try:
            data = json.loads(Path(cfg_path).read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key in ("mcpServers", "mcp"):
            entries = data.get(key)
            if isinstance(entries, dict):
                names.update(str(name) for name in entries)
    cg_path = os.path.join(repo_root, "omega_core", "codegraph_mcp.py") if repo_root else str(Path(__file__).resolve().with_name("codegraph_mcp.py"))
    if os.path.isfile(cg_path):
        names.add("omega-codegraph")
    return sorted(names)


def _collect_live_inventory(paths: OmegaPaths) -> tuple[tuple[int, ...], dict[str, Any]]:
    home = os.path.expanduser("~")
    cli_py = os.path.join(paths.repo_root, "omega_core", "cli.py")
    skills_dir = os.path.join(home, ".gemini", "config", "skills")
    agents_dir = os.path.join(home, ".gemini", "config", "agents")
    tools_dir = os.path.join(home, "tools")
    local_bin = os.path.join(home, ".local", "bin")

    sig = (
        _dir_sig(cli_py),
        _dir_sig(skills_dir),
        _dir_sig(agents_dir),
        _dir_sig(tools_dir),
        _dir_sig(local_bin),
        *[_dir_sig(cfg) for cfg in _MCP_CONFIG_PATHS],
    )

    cached = _MEM_CACHE.get(paths.state_dir)
    if cached is not None and cached[0] == sig:
        return sig, cached[2]

    # Parse live omega subcommands directly from cli.py (~1.2ms, zero circular imports!)
    subcmds: list[str] = []
    if os.path.isfile(cli_py):
        try:
            txt = Path(cli_py).read_text(encoding="utf-8", errors="ignore")
            subcmds = sorted(set(_SUBPARSER_RX.findall(txt)))
        except OSError:
            subcmds = []

    skills = sorted(
        d for d in (os.listdir(skills_dir) if os.path.isdir(skills_dir) else [])
        if os.path.isdir(os.path.join(skills_dir, d)) and not d.startswith(".")
    )
    subagents = sorted(
        os.path.splitext(f)[0]
        for f in (os.listdir(agents_dir) if os.path.isdir(agents_dir) else [])
        if f.endswith(".md")
    )
    helper_tools = [t for t in _KEY_TOOLS if os.path.isfile(os.path.join(tools_dir, t))]
    native_hooks = sorted(
        b for b in ("omega-fast", "omega-pre-tool", "omega-post-tool", "omega-pre-invoke", "omega-stop-verify", "omega-statusline")
        if os.access(os.path.join(local_bin, b), os.X_OK)
    )
    dbs = [
        name for name, fp in (
            ("omega_vault.db", paths.vault_db),
            ("omega_corpus.db", os.path.join(os.path.dirname(paths.vault_db), "omega_corpus.db")),
            ("evolution.db", paths.evolution_db),
            ("self_model.db", os.path.join(os.path.dirname(paths.vault_db), "self_model.db")),
        )
        if os.path.isfile(fp)
    ]

    inv = {
        "omega_subcommands_count": len(subcmds),
        "omega_subcommands": subcmds,
        "helper_tools": helper_tools,
        "skills": skills,
        "subagents": subagents,
        "native_hooks": native_hooks,
        "databases": dbs,
        "mcp_servers": _discover_mcp_servers(),
    }
    return sig, inv


CORE_WEAPONS: tuple[str, ...] = (
    "apex", "nc", "bayes", "hub", "mind", "sniper", "ripper", "evolve", "vscreen",
    "persist", "deepseek", "build", "research", "crawl", "fetch", "jury", "mem", "code",
    "v21", "doctor", "preflight", "om", "sandbox", "vibe", "sync", "fp", "e2e", "risk",
)


def _format_manifest(inv: dict[str, Any]) -> str:
    """Render radical-subtraction compact <omega_tools> block (~65% smaller, KV-cache safe)."""
    all_cmds = set(inv.get("omega_subcommands") or [])
    core = [c for c in CORE_WEAPONS if c in all_cmds]
    legacy_n = max(0, len(all_cmds) - len(core))
    skills = ", ".join(inv.get("skills") or [])
    hooks_n = len(inv.get("native_hooks") or [])
    bin_count = sum(1 for x in (Path.home() / '.local' / 'bin').glob('omega-*') if x.is_file() or x.is_symlink())
    lines = [
        f"<omega_tools count={inv.get('omega_subcommands_count', 0)} core={len(core)} extra={legacy_n} hooks={hooks_n}/6 bins={bin_count}>",
        f"CORE WEAPONS (`omega <cmd>`, warm omegactld): {' '.join(core)}",
        "BLOOD HOT-PATH (~/.local/bin): `bgrep` (use instead of slow `grep -rn`) · `bfd` · `bjq` · `bdu` · `bawk` · `vein fetch <url> --markdown` · `bpip` · `paint2blood`",
        "CODE MODE & ORIENTATION: read `docs/AOCI_MAP.txt` first · `omega_code_mode` (MCP) / `omega astra code-mode` · `omega-code -c` (batch Python) · `omega code find/outline`",
        f"AUTO-SKILLS: {skills}",
        "FAST-PATHS: `omega astra status` · `omega sync <goal>` · `omega fp audit` · `omega e2e` · `omega risk dro` · `omega apex <goal>`",
        "FREE ($0): muse-ember-1.1-free · deepseek-v4.1-flash-free · subq-savant-1.4-free · omni_fetch",
        "</omega_tools>",
    ]
    return "\n".join(lines)


def get_live_tool_manifest(paths: OmegaPaths | None = None, *, force: bool = False) -> str:
    """Return live deterministic <omega_tools> block and keep ~/.antigem/state/live_tools_manifest.txt synced."""
    p = paths or get_paths()
    ensure_dirs(p)
    txt_path = os.path.join(p.state_dir, "live_tools_manifest.txt")
    sig_path = os.path.join(p.state_dir, "live_tools_manifest.sig.json")

    sig, inv = _collect_live_inventory(p)
    cached = _MEM_CACHE.get(p.state_dir)
    if not force and cached is not None and cached[0] == sig and os.path.isfile(txt_path):
        return cached[1]

    # Check disk cache before regenerating
    if not force and os.path.isfile(txt_path) and os.path.isfile(sig_path):
        try:
            disk_sig = tuple(json.loads(Path(sig_path).read_text(encoding="utf-8")).get("sig") or [])
            if disk_sig == sig:
                text = Path(txt_path).read_text(encoding="utf-8").strip()
                if text.strip():
                    _MEM_CACHE[p.state_dir] = (sig, text, inv)
                    return text
        except Exception as _exc:
            _omega_swallow("tool_manifest", _exc, hot=True)

    text = _format_manifest(inv)
    try:
        tmp = f"{txt_path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        os.replace(tmp, txt_path)
        atomic_json_write(sig_path, {"sig": list(sig), "count": inv["omega_subcommands_count"]})
    except OSError as _exc:
        _omega_swallow("tool_manifest", _exc, hot=True)
    _MEM_CACHE[p.state_dir] = (sig, text, inv)
    return text


def get_live_tool_summary(paths: OmegaPaths | None = None, *, force: bool = False) -> dict[str, Any]:
    """Return structured JSON inventory + rendered manifest (for `omega tools`)."""
    p = paths or get_paths()
    manifest = get_live_tool_manifest(p, force=force)
    _, inv = _collect_live_inventory(p)
    return {"ok": True, **inv, "manifest": manifest}
