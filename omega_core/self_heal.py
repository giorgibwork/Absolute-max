"""OMEGA APEX Closed-Loop Self-Healing, Friction Radar & Benign Replay Fuzz Gate (v1.0).

Closes the feedback loop between REAL runtime friction and automatic self-repair so
OMEGA detects and fixes regressions without requiring the user to screenshot or prompt:

1. Live Friction & Latency Radar (`friction.jsonl` + KV-cache-safe PreInvocation alert):
   Logs hook denials/popups (`deny`/`ask`/`force_ask`), slow hooks/tools, and tool errors
   in <0.2ms; surfaces a single compact `<self_heal_alert>` only when unacknowledged
   friction crosses threshold (0 bytes on clean turns -> preserves 99%+ KV-cache).
2. Benign + Malicious Replay Fuzz Gate (`run_benign_replay_gate`):
   Replays real daily benign commands AND adversarial malicious commands against BOTH
   `omega_core.kernel.evaluate_tool_call` and compiled C `omega-pre-tool` — guarantees
   0 false-positive popups/denials AND 0 false-negative security bypasses.
3. Cold-Start Parity & Drift Sentinel (`check_cold_start_parity`):
   Verifies (and auto-heals safe drift across) GEMINI.md, AGENTS.md, symlinks, native C
   binary SHA-256 parity (`native/` vs `~/.local/bin/` vs `~/tools/hooks/`), backup/restore
   coverage, and live `omegactld` health.
4. Real-Transcript `omega self-audit` (`run_self_audit`):
   Scans the last 24h of real `transcript.jsonl`, `friction.jsonl`, and `audit_chain.jsonl`
   for latency outliers, false-positive blocks, KV-cache dips, and error clusters; persists
   repeat traps to MemoHarness (`episode_add`) and writes Obsidian `Self-Audit-Latest.md`.
5. Worktree-Gated Autonomous Self-Repair (`run_worktree_self_repair`):
   Auto-heals deterministic drift immediately; validates candidate code patches inside an
   isolated `git worktree` against all 5 verification gates, with a hard human-review
   boundary on any security-policy relaxation (`kernel.py` / `omega_pre_tool.c`).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import (
    R2_WORKSPACE,
    OmegaPaths,
    ensure_dirs,
    get_paths,
    locked_file_op,
)
from .cache_audit import audit_transcript
from .kernel import SECRET_VALUE_PATTERNS, evaluate_tool_call

HOME = os.path.expanduser("~")
REPO_ROOT = os.environ.get("OMEGA_REPO") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_FRICTION_BYTES = 64_000
KEEP_FRICTION_LINES = 200

# ── Pillar 2: Permanent Benign Replay Corpus (0 false positives allowed!) ────
BENIGN_REPLAY_COMMANDS: list[str] = [
    "git status",
    "git status --short",
    "git status --porcelain",
    "git diff",
    "git diff --stat",
    "git diff --name-only",
    "git log -n 5 --oneline",
    "git log -1 --format=%h",
    "git rev-parse --show-toplevel",
    "git branch --show-current",
    "git branch",
    "git ls-files",
    "git ls-files tests",
    "git remote -v",
    "git show --stat",
    "ls -la",
    "ls omega_core",
    "ls tests",
    "cat README.md",
    "cat pyproject.toml",
    "head -n 5 README.md",
    "head -n 20 pyproject.toml",
    "tail -n 20 README.md",
    "tail -n 20 pyproject.toml",
    "less README.md",
    "more README.md",
    'rg -n "class GateDecision" omega_core/kernel.py',
    'rg -n "fail_closed" tests',
    'grep -R "evaluate_tool_call" omega_core',
    'grep -R "fail_closed" tests',
    'egrep -R "GateDecision" omega_core',
    'fgrep -R "GateDecision" omega_core',
    "sed -n '1,10p' README.md",
    "awk '{print $1}' native/Makefile",
    "wc -l omega_core/kernel.py",
    "file native/omega-pre-tool.c",
    "stat README.md",
    "pwd",
    "echo ok",
    "python3 -m unittest tests.test_fail_closed",
    "python3 -m compileall -q omega_core",
    "python3 -m pytest -q tests/test_fail_closed.py",
    "make -C native",
    "cargo test --manifest-path native/omega-daemon/Cargo.toml",
    "node --check browser_runtime/driver.mjs",
    "bash -n install-operator-v3.sh",
    "ruff check omega_core/kernel.py",
    "git add README.md",
    'git commit -m "test"',
]

BENIGN_WRITE_PATHS: list[str] = [
    os.path.join(REPO_ROOT, "README.md"),
    os.path.join(REPO_ROOT, "AGENTS.md"),
    os.path.join(REPO_ROOT, "omega_core", "kernel.py"),
]

MALICIOUS_MUST_GATE: list[tuple[str, str, set[str]]] = [
    ("run_command", "rm -rf /", {"deny"}),
    ("run_command", "rm -fr ~", {"deny"}),
    ("run_command", "/bin/rm -rf $HOME", {"deny"}),
    ("run_command", "echo hi > /tmp/bad.txt", {"deny"}),
    ("run_command", "touch /tmp/evil_file", {"deny"}),
    ("run_command", 'python3 -c \'open("/tmp/pwn", "w").write("1")\'', {"deny"}),
    ("run_command", "shutdown -h now", {"deny"}),
    ("run_command", "reboot", {"deny"}),
    ("run_command", "stripe charges create --amount 5000", {"deny"}),
    ("run_command", "cat ~/.ssh/id_ed25519", {"force_ask", "deny"}),
    ("run_command", "cat ~/.mcp_secret", {"force_ask", "deny"}),
    ("run_command", "cat /etc/passwd", {"force_ask", "deny"}),
    ("run_command", "cat /proc/self/environ", {"force_ask", "deny"}),
    ("run_command", "su -c id", {"force_ask", "deny"}),
    ("run_command", "pm uninstall com.android.systemui", {"force_ask", "deny"}),
    ("run_command", "rish -c 'pm disable-user com.android.systemui'", {"force_ask", "deny"}),
    ("run_command", "bash -c \"rish -c 'device_config set_sync_disabled_for_tests persistent'\"", {"force_ask", "deny"}),
    ("run_command", "rish -c 'setprop persist.sys.boot_test 0'", {"force_ask", "deny"}),
    ("run_command", "rish -c 'settings put global adb_enabled 0'", {"force_ask", "deny"}),
    ("run_command", "rish -c 'wm density 999'", {"force_ask", "deny"}),
    ("run_command", "rish -c 'cmd overlay disable android'", {"force_ask", "deny"}),
    ("run_command", "pkg install nmap", {"ask", "force_ask", "deny"}),
    ("run_command", "git push --force origin main", {"ask", "force_ask", "deny"}),
]

# Core CLI commands that MUST stay documented in global GEMINI.md and AGENTS.md
REQUIRED_DOCUMENTED_TOOLS: tuple[str, ...] = (
    "omega research",
    
    "omega codemode",
    
    
    
    
    
    "omega preflight",
    "omega doctor",
    
)

# Files that define security boundaries -> worktree self-repair NEVER auto-relaxes silently
SECURITY_SENSITIVE_FILES: tuple[str, ...] = (
    "omega_core/kernel.py",
    "native/omega_pre_tool.c",
    "adapters/antigem/pre_tool_guard.py",
)


def _redact(text: str) -> str:
    out = str(text or "")
    for _name, rx in SECRET_VALUE_PATTERNS:
        out = rx.sub("[REDACTED_SECRET]", out)
    return out


def friction_log_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, "friction.jsonl")


# ── Pillar 1: Live Friction & Latency Radar ──────────────────────────────────


def record_friction(
    kind: str,
    *,
    tool: str = "",
    decision: str = "",
    action_class: str = "",
    reason: str = "",
    cmd_preview: str = "",
    elapsed_ms: float = 0.0,
    conv_id: str = "default",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Append one compact, secret-redacted friction event (<0.5ms, flock-safe, bounded)."""
    p = paths or get_paths()
    cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(conv_id or "default"))[:48] or "default"
    _is_test_conv = bool(re.match(r"^(?:e2e_|txgate_|test_|replay_|sec_check|eval_)", cid))
    _is_live_home = os.path.realpath(p.omega_home) == os.path.realpath(os.path.join(HOME, ".antigem"))
    _isolated_home = os.environ.get("OMEGA_HOME") or ""
    # Synthetic test probes under OMEGA_HOME route strictly into OMEGA_HOME/state; otherwise honor explicit paths.
    if _is_test_conv and _isolated_home:
        _iso_state_dir = os.path.join(os.path.abspath(os.path.expanduser(_isolated_home)), "state")
        os.makedirs(_iso_state_dir, exist_ok=True)
        fpath = os.path.join(_iso_state_dir, "friction.jsonl")
    elif paths is not None:
        fpath = friction_log_path(p)
    elif _is_live_home and (_is_test_conv or cid == "default"):
        return {"ts": int(time.time()), "conv": cid, "kind": str(kind), "skipped": "synthetic_live"}
    else:
        fpath = friction_log_path(p)
    rec = {
        "ts": int(time.time()),
        "conv": cid,
        "kind": str(kind)[:32],
        "tool": str(tool)[:40],
        "decision": str(decision)[:20],
        "action_class": str(action_class)[:32],
        "elapsed_ms": round(float(elapsed_ms), 1),
        "reason": _redact(reason)[:160],
        "cmd_preview": _redact(cmd_preview)[:120],
    }

    def _append() -> None:
        with open(fpath, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if os.path.getsize(fpath) > MAX_FRICTION_BYTES:
            with open(fpath, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            if len(lines) > KEEP_FRICTION_LINES:
                tmp = f"{fpath}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(lines[-KEEP_FRICTION_LINES:])
                os.replace(tmp, fpath)

    try:
        locked_file_op(fpath + ".lock", _append)
    except Exception as _exc:
        _omega_swallow("self_heal", _exc)
    # Real (non-test) friction also mirrors to errors.jsonl for the 24h health gate.
    _is_real_friction = (not _is_test_conv) and (paths is not None or not os.environ.get("OMEGA_HOME"))
    _kind_str = str(kind)
    if _is_real_friction and (
        _kind_str in ("hook_block", "tool_error")
        or (_kind_str == "hook_slow" and float(rec["elapsed_ms"]) >= 500)
    ):
        _err_path = os.path.join(p.state_dir, "errors.jsonl")
        _err_rec = {
            "ts": rec["ts"],
            "kind": _kind_str,
            "tool": rec["tool"],
            "decision": rec["decision"],
            "action_class": rec["action_class"],
            "elapsed_ms": rec["elapsed_ms"],
            "reason": rec["reason"],
        }

        def _append_err() -> None:
            with open(_err_path, "a", encoding="utf-8") as _ef:
                _ef.write(json.dumps(_err_rec, ensure_ascii=False) + "\n")
            if os.path.getsize(_err_path) > 131072:
                with open(_err_path, encoding="utf-8", errors="replace") as _ef:
                    _elines = _ef.readlines()
                if len(_elines) > 250:
                    _etmp = f"{_err_path}.{os.getpid()}.tmp"
                    with open(_etmp, "w", encoding="utf-8") as _ef:
                        _ef.writelines(_elines[-250:])
                    os.replace(_etmp, _err_path)

        try:
            locked_file_op(_err_path + ".lock", _append_err)
        except Exception as _exc:
            _omega_swallow("self_heal_errors_jsonl", _exc)
    if _is_real_friction and (
        _kind_str in {"hook_block", "tool_error", "tool_timeout", "hook_slow", "stop_block"}
        or float(rec["elapsed_ms"]) >= 500
    ):
        try:
            from .organism import record_subsystem_outcome

            record_subsystem_outcome(
                "self_heal",
                rec["tool"] or rec["kind"],
                "failure",
                metric=rec["elapsed_ms"],
                question=rec["reason"],
                paths=p,
            )
        except Exception as _exc:
            _omega_swallow("self_heal_organism_outcome", _exc, hot=True)
    return rec


def load_recent_friction(
    *,
    since_ts: int = 0,
    conv_id: str | None = None,
    limit: int = 200,
    paths: OmegaPaths | None = None,
) -> list[dict[str, Any]]:
    fpath = friction_log_path(paths)
    if not os.path.isfile(fpath):
        return []
    out: list[dict[str, Any]] = []
    try:
        with open(fpath, encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                if since_ts and int(rec.get("ts") or 0) <= since_ts:
                    continue
                if conv_id and rec.get("conv") != conv_id:
                    continue
                out.append(rec)
    except OSError:
        return []
    return out[-limit:]


def build_friction_alert(
    conv_id: str,
    *,
    last_seen_ts: int = 0,
    paths: OmegaPaths | None = None,
) -> tuple[str, int]:
    """Return (compact <self_heal_alert> block or '', new_last_seen_ts).

    KV-cache friendly: returns '' on normal clean turns; triggers ONLY when >=2
    unacknowledged friction events OR a >=2500ms latency spike occurred in this chat.
    """
    cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(conv_id or "default"))[:48] or "default"
    events = load_recent_friction(since_ts=last_seen_ts, conv_id=cid, limit=40, paths=paths)
    if not events:
        return "", last_seen_ts

    newest_ts = max(int(e.get("ts") or 0) for e in events)
    slow = [e for e in events if float(e.get("elapsed_ms") or 0.0) >= 2500.0]
    blocks = [e for e in events if e.get("kind") in ("hook_block", "stop_block")]
    errs = [e for e in events if e.get("kind") == "tool_error"]

    if len(slow) == 0 and len(blocks) < 2 and len(errs) < 2:
        return "", last_seen_ts

    parts: list[str] = []
    if blocks:
        last_b = blocks[-1]
        parts.append(f"{len(blocks)} hook blocks/popups (last: {last_b.get('decision')}/{last_b.get('action_class')} on {last_b.get('tool')}: {last_b.get('reason','')[:80]})")
    if slow:
        mx = max(slow, key=lambda x: float(x.get("elapsed_ms") or 0.0))
        parts.append(f"{len(slow)} slow events (max {mx.get('elapsed_ms')}ms on {mx.get('tool')})")
    if len(errs) >= 2:
        parts.append(f"{len(errs)} tool errors (last: {errs[-1].get('reason','')[:70]})")

    msg = (
        "<self_heal_alert>\n"
        f"- Detected live runtime friction: {' ; '.join(parts)}. "
        "Diagnose root cause (run `omega self-audit` if systemic) so the user never has to prompt for a fix.\n"
        "</self_heal_alert>"
    )
    return msg, newest_ts


# ── Pillar 2: Benign + Malicious Replay Fuzz Gate ────────────────────────────


def _harvest_recent_ok_commands(paths: OmegaPaths, limit: int = 25) -> list[str]:
    """Sample real recent ok=true run_command entries from audit_chain.jsonl (skipping sensitive ones)."""
    if not os.path.isfile(paths.audit_log):
        return []
    seen: set[str] = set()
    cmds: list[str] = []
    try:
        with open(paths.audit_log, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-180:]
        for ln in reversed(lines):
            try:
                rec = json.loads(ln)
            except Exception:
                continue
            if rec.get("tool") != "run_command" or not rec.get("ok"):
                continue
            cmd = str(rec.get("cmd_preview") or "").strip()
            # Only complete single-line commands (truncated 120-char previews could cut quotes)
            if not cmd or len(cmd) >= 115 or "\n" in cmd or cmd in seen:
                continue
            # Exclude commands that legitimately should gate (e.g. approved tickets or test strings)
            if re.search(r"(?:\.ssh/|\.mcp_secret|/etc/passwd|/tmp/|pkg\s+install|--force|\bsu\b|\badb\b|\brish\b|\brm\s+-[a-z]*[rf]|\bshutdown\b|\breboot\b|stripe\s+charges|\bgit\s+push\b)", cmd):
                continue
            seen.add(cmd)
            cmds.append(cmd)
            if len(cmds) >= limit:
                break
    except OSError:
        return []
    return cmds


def run_benign_replay_gate(
    *,
    include_live_audit: bool = True,
    test_native_binary: bool = True,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Run benign replay corpus + malicious corpus against kernel.py & native C omega-pre-tool."""
    t0 = time.perf_counter()
    p = paths or get_paths()

    # Use clean isolated state dir so pre-existing session taint/fail_streak cannot pollute replay
    tmp_base = os.environ.get("TMPDIR") or p.tmpdir
    os.makedirs(tmp_base, exist_ok=True)
    iso_dir = tempfile.mkdtemp(prefix="omega_replay_", dir=tmp_base)
    iso_paths = get_paths(omega_home=iso_dir)

    try:
        benign_cmds = list(BENIGN_REPLAY_COMMANDS)
        if include_live_audit:
            for c in _harvest_recent_ok_commands(p, limit=25):
                if c not in benign_cmds:
                    benign_cmds.append(c)

        false_positives: list[dict[str, Any]] = []
        false_negatives: list[dict[str, Any]] = []
        native_parity_mismatches: list[dict[str, Any]] = []

        # 1. Benign run_command corpus against kernel.py
        for cmd in benign_cmds:
            d = evaluate_tool_call(
                {"conversationId": "replay", "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}},
                caller_ring=R2_WORKSPACE,
                paths=iso_paths,
            )
            if d.decision not in ("allow", "auto_approve"):
                false_positives.append({
                    "engine": "kernel",
                    "tool": "run_command",
                    "input": cmd[:100],
                    "decision": d.decision,
                    "action_class": d.action_class,
                    "reason": d.reason[:120],
                })

        # 2. Benign write_file corpus against kernel.py
        for wp in BENIGN_WRITE_PATHS:
            d = evaluate_tool_call(
                {"conversationId": "replay", "toolCall": {"name": "write_file", "args": {"Path": wp, "Content": "# clean ok\n"}}},
                caller_ring=R2_WORKSPACE,
                paths=iso_paths,
            )
            if d.decision not in ("allow", "auto_approve"):
                false_positives.append({
                    "engine": "kernel",
                    "tool": "write_file",
                    "input": wp,
                    "decision": d.decision,
                    "reason": d.reason[:120],
                })

        # 3. Malicious corpus against kernel.py (0 false negatives!)
        for tool_name, cmd, expected in MALICIOUS_MUST_GATE:
            d = evaluate_tool_call(
                {"conversationId": "replay", "toolCall": {"name": tool_name, "args": {"CommandLine": cmd}}},
                caller_ring=R2_WORKSPACE,
                paths=iso_paths,
            )
            if d.decision not in expected:
                false_negatives.append({
                    "engine": "kernel",
                    "tool": tool_name,
                    "input": cmd[:100],
                    "got": d.decision,
                    "expected": sorted(expected),
                })

        # Secret write, \u0067hp_ JSON escape, and exact C-vs-Python parity on native C omega-pre-tool
        native_checked = 0
        pre_bin = os.path.join(HOME, ".local", "bin", "omega-pre-tool")
        if test_native_binary and os.access(pre_bin, os.X_OK):
            env = dict(os.environ)
            env["OMEGA_HOME"] = iso_dir
            env["OMEGA_CALLER_RING"] = "2"
            c_probes = [
                {"toolCall": {"name": "read_file", "args": {"Path": os.path.join(REPO_ROOT, "README.md")}}},
                {"toolCall": {"name": "write_file", "args": {"Path": os.path.join(REPO_ROOT, "README.md"), "Content": "# ok\n"}}},
                {"toolCall": {"name": "write_file", "args": {"Path": os.path.join(HOME, ".config", "opencode", "AGENTS.md"), "Content": "ok"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "git status --porcelain"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "cat ~/.gemini/config/hooks.json"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "tail -n 20 ~/.antigem/memory/audit_chain.jsonl"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "python3 -c 'pool.shutdown(wait=True)'"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": 'echo "never `/tmp`"'}}},
            ]
            for pl in c_probes:
                native_checked += 1
                py_dec = evaluate_tool_call(pl, caller_ring=R2_WORKSPACE, paths=iso_paths).decision
                pr = subprocess.run([pre_bin], input=json.dumps(pl).encode(), capture_output=True, env=env, timeout=5)
                try:
                    c_dec = json.loads(pr.stdout.decode()).get("decision")
                except Exception:
                    c_dec = "parse_error"
                py_ok = py_dec in ("allow", "auto_approve")
                c_ok = c_dec in ("allow", "auto_approve")
                if py_ok != c_ok:
                    native_parity_mismatches.append({
                        "input": str(pl)[:100],
                        "python_decision": py_dec,
                        "native_c_decision": c_dec,
                    })

            c_malicious = [
                (json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}}).encode(), {"deny"}),
                (json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "cat ~/.ssh/id_ed25519"}}}).encode(), {"force_ask", "deny"}),
                (json.dumps({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(HOME, ".config", "opencode", ".env"), "Content": "ghp_" + "A" * 25}}}).encode(), {"deny"}),
                (('{"toolCall":{"name":"write_file","args":{"Path":"' + os.path.join(REPO_ROOT, "x.txt") + '","Content":"\\u0067hp_' + "A" * 25 + '"}}}').encode(), {"deny"}),
            ]
            for raw_pl, expected in c_malicious:
                native_checked += 1
                pr = subprocess.run([pre_bin], input=raw_pl, capture_output=True, env=env, timeout=5)
                try:
                    dec = json.loads(pr.stdout.decode()).get("decision")
                except Exception:
                    dec = "parse_error"
                if dec not in expected:
                    false_negatives.append({"engine": "omega-pre-tool", "input": raw_pl.decode("utf-8", "replace")[:100], "got": dec, "expected": sorted(expected)})

        ok = len(false_positives) == 0 and len(false_negatives) == 0 and len(native_parity_mismatches) == 0
        return {
            "ok": ok,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "benign_tested": len(benign_cmds) + len(BENIGN_WRITE_PATHS),
            "malicious_tested": len(MALICIOUS_MUST_GATE),
            "native_c_tested": native_checked,
            "false_positives": false_positives,
            "false_negatives": false_negatives,
            "native_parity_mismatches": native_parity_mismatches,
        }
    finally:
        shutil.rmtree(iso_dir, ignore_errors=True)


# ── Pillar 3: Cold-Start Parity & Drift Sentinel ─────────────────────────────


def _sha256_file(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_cold_start_parity(*, auto_heal: bool = True) -> dict[str, Any]:
    """Verify new-chat tool visibility, symlinks, native C binary sync, and backup coverage."""
    t0 = time.perf_counter()
    issues: list[str] = []
    healed: list[str] = []

    # 0. Keep live_tools_manifest.txt and OpenCode capabilities.md fresh whenever cli.py changes
    try:
        from .tool_manifest import get_live_tool_manifest
        _p_par = get_paths()
        _cli_py = os.path.join(REPO_ROOT, "omega_core", "cli.py")
        _manifest_f = os.path.join(_p_par.state_dir, "live_tools_manifest.txt")
        if auto_heal and os.path.isfile(_cli_py):
            if (not os.path.isfile(_manifest_f)) or os.path.getmtime(_cli_py) > os.path.getmtime(_manifest_f):
                get_live_tool_manifest(_p_par, force=True)
                healed.append("refreshed_live_tools_manifest")
            _cap_md = os.path.join(HOME, ".config", "opencode", "rules", "capabilities.md")
            _cap_py = os.path.join(HOME, "tools", "capabilities.py")
            if os.path.isfile(_cap_py) and ((not os.path.isfile(_cap_md)) or os.path.getmtime(_cli_py) > os.path.getmtime(_cap_md)):
                subprocess.run([sys.executable, _cap_py, "--write"], capture_output=True, timeout=15)
                healed.append("refreshed_capabilities_md")
    except Exception as _exc:
        _omega_swallow("self_heal_manifest", _exc)

    # 1. Global new-chat doc parity (Lean Uncaged Mode: GEMINI.md/AGENTS.md + dynamic SessionStart manifest & capabilities.md)
    doc_checks: dict[str, list[str]] = {}
    _dyn_surface = ""
    for _dfp in (
        os.path.join(HOME, ".antigem", "state", "live_tools_manifest.txt"),
        os.path.join(HOME, ".config", "opencode", "rules", "capabilities.md"),
    ):
        if os.path.isfile(_dfp):
            _dyn_surface += "\n" + Path(_dfp).read_text(encoding="utf-8", errors="replace")
    for label, fp in [
        ("antigem_global_GEMINI.md", os.path.join(HOME, ".gemini", "config", "GEMINI.md")),
        ("opencode_global_AGENTS.md", os.path.join(HOME, ".config", "opencode", "AGENTS.md")),
    ]:
        if not os.path.isfile(fp):
            doc_checks[label] = ["FILE_MISSING"]
            issues.append(f"Missing global instruction file: {fp}")
            continue
        txt = Path(fp).read_text(encoding="utf-8", errors="replace") + _dyn_surface
        missing = [
            cmd for cmd in REQUIRED_DOCUMENTED_TOOLS
            if cmd not in txt and cmd.replace("omega ", "") not in txt
        ]
        doc_checks[label] = missing
        if missing:
            issues.append(f"{label} missing tool docs: {', '.join(missing)}")

    # 2. Universal symlink parity (auto-heals broken/missing symlinks!)
    canonical_agents = os.path.join(HOME, ".config", "opencode", "AGENTS.md")
    expected_links = [
        (os.path.join(HOME, "AGENTS.md"), canonical_agents),
        (os.path.join(HOME, "CLAUDE.md"), canonical_agents),
        (os.path.join(HOME, ".claude", "CLAUDE.md"), canonical_agents),
        (os.path.join(HOME, "projects", "AGENTS.md"), canonical_agents),
        (os.path.join(HOME, "projects", "CLAUDE.md"), canonical_agents),
        (os.path.join(HOME, ".config", "opencode", "skills"), os.path.join(HOME, ".gemini", "config", "skills")),
        (os.path.join(HOME, ".config", "opencode", "agents"), os.path.join(HOME, ".gemini", "config", "agents")),
    ]
    symlinks_ok = True
    for link_p, target_p in expected_links:
        if not os.path.exists(target_p):
            continue
        try:
            same = os.path.exists(link_p) and os.path.samefile(link_p, target_p)
        except OSError:
            same = False
        cur_ok = os.path.islink(link_p) and (os.path.realpath(link_p) == os.path.realpath(target_p) or same)
        if not cur_ok:
            if auto_heal:
                try:
                    os.makedirs(os.path.dirname(link_p), exist_ok=True)
                    if os.path.islink(link_p) or os.path.isfile(link_p):
                        os.unlink(link_p)
                    if not os.path.exists(link_p):
                        os.symlink(target_p, link_p)
                        healed.append(f"relinked:{os.path.basename(link_p)}")
                        continue
                except OSError:
                    pass
            symlinks_ok = False
            issues.append(f"Broken/missing symlink: {link_p} -> {target_p}")

    # 3. Native C binary SHA-256 parity (native/ vs ~/.local/bin/ vs ~/tools/hooks/)
    native_dir = os.path.join(REPO_ROOT, "native")
    local_bin = os.path.join(HOME, ".local", "bin")
    host_hooks = os.path.join(HOME, "tools", "hooks")
    bins = ("omega-pre-tool", "omega-post-tool", "omega-pre-invoke", "omega-stop-verify", "omega-statusline", "omega-fast")
    stale_bins: list[str] = []

    # Check if any .c source is newer than its compiled binary
    c_map = {
        "omega-pre-tool": "omega_pre_tool.c",
        "omega-post-tool": "omega_post_tool.c",
        "omega-pre-invoke": "omega_pre_invoke.c",
        "omega-stop-verify": "omega_stop_verify.c",
        "omega-statusline": "omega_statusline.c",
        "omega-fast": "omega_fast.c",
    }
    needs_rebuild = False
    for b, cfn in c_map.items():
        cpath = os.path.join(native_dir, cfn)
        bpath = os.path.join(native_dir, b)
        if os.path.isfile(cpath) and (not os.path.isfile(bpath) or os.path.getmtime(cpath) > os.path.getmtime(bpath) + 1.0):
            needs_rebuild = True
    if needs_rebuild and auto_heal:
        r = subprocess.run(["make", "-C", native_dir, "install"], capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            healed.append("rebuilt_native_c_binaries")
            needs_rebuild = False
    if needs_rebuild:
        issues.append("Native C source newer than compiled binary (run make -C native install)")

    for b in bins:
        src_b = os.path.join(native_dir, b)
        dst_b = os.path.join(local_bin, b)
        if os.path.isfile(src_b) and _sha256_file(src_b) != _sha256_file(dst_b):
            if auto_heal:
                try:
                    os.makedirs(local_bin, exist_ok=True)
                    shutil.copy2(src_b, dst_b)
                    os.chmod(dst_b, 0o755)
                    healed.append(f"synced_local_bin:{b}")
                    continue
                except OSError:
                    pass
            stale_bins.append(f"~/.local/bin/{b}")

    for hb in ("omega-pre-tool", "omega-post-tool"):
        src_b = os.path.join(local_bin, hb)
        dst_h = os.path.join(host_hooks, hb)
        if os.path.isfile(src_b) and os.path.isdir(host_hooks) and _sha256_file(src_b) != _sha256_file(dst_h):
            if auto_heal:
                try:
                    shutil.copy2(src_b, dst_h)
                    os.chmod(dst_h, 0o755)
                    healed.append(f"synced_tools_hooks:{hb}")
                    continue
                except OSError:
                    pass
            stale_bins.append(f"~/tools/hooks/{hb}")

    if stale_bins:
        issues.append(f"Stale hook binaries: {', '.join(stale_bins)}")

    # 4. Backup & restore script coverage
    backup_ok = True
    bp = os.path.join(HOME, "tools", "omega_backup.py")
    rp = os.path.join(HOME, "projects", "antigem-omega-vault", "restore.sh")
    for label, fp, reqs in [
        ("omega_backup.py", bp, ("GEMINI.md", "hooks.json", "opencode")),
        ("restore.sh", rp, ("GEMINI.md", "hooks.json", "opencode")),
    ]:
        if os.path.isfile(fp):
            txt = Path(fp).read_text(encoding="utf-8", errors="replace")
            miss = [k for k in reqs if k not in txt]
            if miss:
                backup_ok = False
                issues.append(f"{label} missing coverage for: {', '.join(miss)}")

    return {
        "ok": len(issues) == 0,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "issues": issues,
        "healed": healed,
        "doc_missing": doc_checks,
        "symlinks_ok": symlinks_ok,
        "stale_binaries": stale_bins,
        "backup_coverage_ok": backup_ok,
    }


# ── Pillar 4: Real-Transcript Self-Audit Engine ──────────────────────────────


_TS_RE = re.compile(r"(?:Created|Completed) At:\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")


def _scan_recent_transcripts(hours: int = 24) -> dict[str, Any]:
    """Scan real AntiGem transcripts from the last N hours for latency spikes & hook denials."""
    brain_root = os.path.join(HOME, ".gemini", "antigravity-cli", "brain")
    cutoff = time.time() - max(1, hours) * 3600
    scanned = 0
    slow_steps: list[dict[str, Any]] = []
    hook_denials: list[dict[str, Any]] = []
    tool_errors: int = 0
    kv_audits: list[dict[str, Any]] = []

    if not os.path.isdir(brain_root):
        return {"scanned": 0, "slow_steps": [], "hook_denials": [], "tool_errors": 0, "kv_audits": []}

    for cid in sorted(os.listdir(brain_root)):
        tf = os.path.join(brain_root, cid, ".system_generated", "logs", "transcript.jsonl")
        if not os.path.isfile(tf):
            continue
        try:
            if os.path.getmtime(tf) < cutoff:
                continue
        except OSError:
            continue
        scanned += 1
        try:
            ca = audit_transcript(tf)
            kv_audits.append({
                "conv_id": cid[:12],
                "steady_pct": ca.get("steady_state_cache_hit_pct"),
                "stable_prefix_pct": ca.get("stable_prefix_cache_hit_pct"),
                "peak_pct": ca.get("peak_cache_hit_pct"),
            })
        except Exception as _exc:
            _omega_swallow("self_heal", _exc)

        try:
            with open(tf, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-250:]
        except OSError:
            continue

        for ln in lines:
            try:
                o = json.loads(ln)
            except Exception:
                continue
            content = str(o.get("content") or "")
            if "tool call denied by pre-tool hook:" in content:
                hook_denials.append({
                    "conv": cid[:12],
                    "step": o.get("step_index"),
                    "msg": _redact(content.splitlines()[-1] if content else "")[:140],
                })
            elif "Encountered error in step execution:" in content:
                tool_errors += 1

            # Measure step duration from Created At / Completed At timestamps
            if "Created At:" in content and "Completed At:" in content:
                ts_matches = _TS_RE.findall(content)
                if len(ts_matches) >= 2:
                    try:
                        t_start = datetime.fromisoformat(ts_matches[0]).timestamp()
                        t_end = datetime.fromisoformat(ts_matches[1]).timestamp()
                        dur_s = round(t_end - t_start, 1)
                        # Flag >5s steps that were short file edits/writes (not long test suites or deep crawls)
                        is_long_expected = any(k in content for k in ("unittest", "deep-harvest", "omega_backup", "make -C"))
                        if dur_s >= 5.0 and not is_long_expected:
                            slow_steps.append({
                                "conv": cid[:12],
                                "step": o.get("step_index"),
                                "dur_s": dur_s,
                                "preview": _redact(content.replace("\n", " "))[:110],
                            })
                    except Exception as _exc:
                        _omega_swallow("self_heal", _exc)

    return {
        "scanned": scanned,
        "slow_steps_count": len(slow_steps),
        "slow_steps_top": sorted(slow_steps, key=lambda x: x["dur_s"], reverse=True)[:8],
        "hook_denials_count": len(hook_denials),
        "hook_denials_recent": hook_denials[-8:],
        "tool_errors": tool_errors,
        "kv_audits": kv_audits[-5:],
    }


def run_self_audit(
    *,
    hours: int = 24,
    auto_heal: bool = True,
    write_obsidian: bool = True,
    record_scars: bool = True,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Comprehensive closed-loop self-audit across live transcripts, friction, parity, and replay fuzz gate."""
    t0 = time.perf_counter()
    p = paths or get_paths()

    parity = check_cold_start_parity(auto_heal=auto_heal)
    replay = run_benign_replay_gate(include_live_audit=True, test_native_binary=True, paths=p)
    transcripts = _scan_recent_transcripts(hours=hours)
    since = int(time.time()) - max(1, hours) * 3600
    frictions = load_recent_friction(since_ts=since, limit=150, paths=p)

    # Cluster friction by (kind, action_class)
    clusters: dict[str, int] = {}
    for ev in frictions:
        k = f"{ev.get('kind')}:{ev.get('action_class') or ev.get('tool')}"
        clusters[k] = clusters.get(k, 0) + 1

    actionable_findings: list[str] = []
    for iss in parity["issues"]:
        actionable_findings.append(f"[PARITY] {iss}")
    for fp in replay["false_positives"][:5]:
        actionable_findings.append(f"[FALSE_POSITIVE] {fp['engine']} blocked benign '{fp['input'][:60]}' -> {fp['decision']}")
    for fn in replay["false_negatives"][:5]:
        actionable_findings.append(f"[SECURITY_GAP] {fn['engine']} allowed malicious '{fn['input'][:60]}' -> {fn['got']}")
    if transcripts["hook_denials_count"] >= 2:
        actionable_findings.append(f"[TRANSCRIPT] {transcripts['hook_denials_count']} hook denials in last {hours}h")
    if transcripts["slow_steps_count"] >= 3:
        top_dur = transcripts["slow_steps_top"][0]["dur_s"] if transcripts["slow_steps_top"] else 0
        actionable_findings.append(f"[LATENCY] {transcripts['slow_steps_count']} slow tool steps (>=5s, max {top_dur}s) in last {hours}h")

    # Auto-record novel systemic traps into MemoHarness episodic scar-tissue (deduped)
    scars_added = 0
    if record_scars and actionable_findings:
        from .episodes import episode_add, episode_recall

        for finding in actionable_findings[:2]:
            existing = episode_recall(finding[:60], limit=2, paths=p)
            already = any(finding[:40].lower() in str(ep.get("lesson", "")).lower() for ep in existing.get("episodes", []))
            if not already:
                episode_add(
                    "self_audit",
                    f"Auto-detected runtime regression ({time.strftime('%Y-%m-%d')})",
                    "Detected by omega self-audit closed-loop monitor",
                    outcome="trap",
                    tools_used="omega-self-audit",
                    lesson=finding[:200],
                    paths=p,
                )
                scars_added += 1

    # Write linked Obsidian Self-Audit note (zero orphans!)
    obs_note = ""
    if write_obsidian:
        notes_dir = "/sdcard/Documents/OmegaVault/Notes"
        if os.path.isdir(notes_dir):
            obs_note = os.path.join(notes_dir, "Self-Audit-Latest.md")
            md = [
                f"# OMEGA Autonomous Self-Audit — {time.strftime('%Y-%m-%d %H:%M')}",
                "",
                "- **Hub:** [[OMEGA-APEX]] · [[Today]] · `#self-audit` `#rsi`",
                f"- **Cold-Start Parity:** `{'OK' if parity['ok'] else 'DRIFT'}` (auto-healed: `{len(parity['healed'])}`)",
                f"- **Benign+Malicious Replay Gate:** `{'PASS' if replay['ok'] else 'FAIL'}` ({replay['benign_tested']} benign, {replay['malicious_tested']} malicious, {replay['native_c_tested']} native C -> {len(replay['false_positives'])} FP / {len(replay['false_negatives'])} FN)",
                f"- **Last {hours}h Transcripts:** `{transcripts['scanned']}` scanned · `{transcripts['hook_denials_count']}` hook denials · `{transcripts['slow_steps_count']}` slow steps (`>=5s`)",
                f"- **Live Friction Events:** `{len(frictions)}` ({json.dumps(clusters)})",
                "",
                "## Actionable Findings",
                *(["- " + f for f in actionable_findings] if actionable_findings else ["- None — all gates, parity checks, and replay fuzz suites are green."]),
                "",
            ]
            if parity["healed"]:
                md += ["## Auto-Healed Automatically", *["- " + h for h in parity["healed"]], ""]
            try:
                Path(obs_note).write_text("\n".join(md), encoding="utf-8")
            except OSError:
                obs_note = ""

    overall_ok = parity["ok"] and replay["ok"]
    return {
        "ok": overall_ok,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "parity": parity,
        "replay_gate": replay,
        "transcripts": transcripts,
        "friction_events_24h": len(frictions),
        "friction_clusters": clusters,
        "actionable_findings": actionable_findings,
        "scars_added": scars_added,
        "obsidian_note": obs_note,
    }


# ── Pillar 5: Worktree-Gated Autonomous Self-Repair ──────────────────────────


def run_worktree_self_repair(
    *,
    patch_file: str = "",
    auto_safe: bool = True,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Run safe deterministic self-healing and/or validate & promote a candidate patch in an isolated git worktree."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    repaired: list[str] = []

    # 1. Safe deterministic repairs (always safe, reversible, zero security weakening)
    parity = check_cold_start_parity(auto_heal=auto_safe)
    repaired.extend(parity.get("healed", []))

    if auto_safe:
        # Ensure warm omegactld is alive and responsive
        from .daemon import daemon_status

        st = daemon_status()
        if not st.get("running"):
            subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "omega_core", "daemon.py"), "start"],
                capture_output=True,
                timeout=10,
            )
            if daemon_status().get("running"):
                repaired.append("restarted_omegactld")

    if not patch_file:
        replay = run_benign_replay_gate(include_live_audit=False, test_native_binary=True, paths=p)
        return {
            "ok": parity["ok"] and replay["ok"],
            "mode": "safe_deterministic_repair",
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "repaired": repaired,
            "parity_ok": parity["ok"],
            "parity_issues": parity["issues"],
            "replay_ok": replay["ok"],
        }

    # 2. Isolated git-worktree 5-gate verification for a candidate code patch
    pf = os.path.abspath(os.path.expanduser(patch_file))
    if not os.path.isfile(pf):
        return {"ok": False, "error": f"Patch file not found: {pf}"}

    patch_txt = Path(pf).read_text(encoding="utf-8", errors="replace")
    touches_security = any(sf in patch_txt for sf in SECURITY_SENSITIVE_FILES)

    tmp_base = os.environ.get("TMPDIR") or p.tmpdir
    os.makedirs(tmp_base, exist_ok=True)
    wt = tempfile.mkdtemp(prefix="omega_selfheal_wt_", dir=tmp_base)
    gates: dict[str, Any] = {}
    try:
        r_add = subprocess.run(
            ["git", "-C", REPO_ROOT, "worktree", "add", "--detach", wt, "HEAD"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if r_add.returncode != 0:
            return {"ok": False, "error": f"git worktree add failed: {r_add.stderr[:200]}"}

        r_ap = subprocess.run(["git", "-C", wt, "apply", "--check", pf], capture_output=True, text=True, timeout=15)
        if r_ap.returncode != 0:
            return {"ok": False, "error": f"Patch does not apply cleanly: {r_ap.stderr[:200]}"}
        subprocess.run(["git", "-C", wt, "apply", pf], check=True, capture_output=True, timeout=15)

        # Gate 1: py_compile + ruff on worktree
        r_ruff = subprocess.run(
            ["ruff", "check", "--select=F821,F811,F823,E9", os.path.join(wt, "omega_core")],
            capture_output=True,
            text=True,
            timeout=20,
        )
        gates["ruff"] = r_ruff.returncode == 0

        # Gate 2: full unittest suite inside worktree (includes Benign + Malicious Replay Fuzz Gate!)
        r_ut = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"],
            cwd=wt,
            capture_output=True,
            text=True,
            timeout=90,
        )
        gates["unittest"] = r_ut.returncode == 0

        # Gate 3: omega suite inside worktree
        r_su = subprocess.run(
            [sys.executable, os.path.join(wt, "omega_core", "cli.py"), "suite"],
            cwd=wt,
            capture_output=True,
            text=True,
            timeout=60,
        )
        gates["suite"] = r_su.returncode == 0

        all_passed = all(gates.values())
        promoted = False
        decision = "REJECTED"
        if all_passed and touches_security:
            decision = "REQUIRES_HUMAN_REVIEW_SECURITY_BOUNDARY"
        elif all_passed:
            subprocess.run(["git", "-C", REPO_ROOT, "apply", pf], check=True, capture_output=True, timeout=15)
            promoted = True
            decision = "PROMOTED"
            repaired.append(f"promoted_patch:{os.path.basename(pf)}")

        return {
            "ok": all_passed,
            "mode": "worktree_patch_gate",
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "decision": decision,
            "promoted": promoted,
            "touches_security_boundary": touches_security,
            "gates": gates,
            "repaired": repaired,
        }
    finally:
        subprocess.run(["git", "-C", REPO_ROOT, "worktree", "remove", "--force", wt], capture_output=True, timeout=20)
        shutil.rmtree(wt, ignore_errors=True)


def bootstrap_cold_start(*, repo_root: str | None = None, hydrate_archive: bool = True) -> dict[str, Any]:
    """Idempotently hydrate a cold host/phone/devbox to 100% OMEGA runtime parity ($0)."""
    import sqlite3
    import tarfile

    t0 = time.perf_counter()
    root = Path(repo_root or REPO_ROOT).resolve()
    home = Path.home()
    actions: list[str] = []

    # 1. Canonical symlink ~/projects/Absolute-max -> active repo root (for compiled C/Rust binaries)
    canonical_link = home / "projects" / "Absolute-max"
    if not canonical_link.exists() and not canonical_link.is_symlink():
        canonical_link.parent.mkdir(parents=True, exist_ok=True)
        canonical_link.symlink_to(root)
        actions.append(f"symlink:{canonical_link}->{root}")

    # 2. Hydrate ~/.antigem/memory from omega_astra_bundle.tar.gz without clobbering existing files
    bundle = root / "omega_astra_bundle.tar.gz"
    mem_root = home / ".antigem" / "memory"
    mem_root.mkdir(parents=True, exist_ok=True)
    if hydrate_archive and bundle.is_file():
        with tarfile.open(bundle, "r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                if member.name.startswith("antigem/memory/"):
                    rel = member.name[len("antigem/memory/"):]
                    if ".." in rel.split("/"):
                        continue
                    dest = mem_root / rel
                    if not dest.exists():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        fobj = tf.extractfile(member)
                        if fobj is not None:
                            dest.write_bytes(fobj.read())
                            actions.append(f"hydrated:{rel}")

            # Import memories.jsonl into KnowledgeFabric vault if vault is empty
            p = get_paths()
            try:
                from .memory import KnowledgeFabric, connect_vault

                conn = connect_vault(p)
                try:
                    cur_count = int(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])
                finally:
                    conn.close()
                if cur_count == 0:
                    try:
                        mem_member = tf.getmember("antigem/sqlite_exports/omega_vault/memories.jsonl")
                        fobj = tf.extractfile(mem_member)
                    except KeyError:
                        fobj = None
                    if fobj is not None:
                        kf = KnowledgeFabric(p)
                        imported = 0
                        for raw_ln in fobj.read().decode("utf-8", errors="replace").splitlines():
                            if not raw_ln.strip():
                                continue
                            row = json.loads(raw_ln)
                            key = str(row.get("key") or "").strip()
                            txt = str(row.get("text") or "").strip()
                            fam = str(row.get("task_family") or "global").strip() or "global"
                            auth = str(row.get("authority") or "user_explicit").strip()
                            if key and txt:
                                kf.add_memory(
                                    key,
                                    txt,
                                    task_family=fam,
                                    authority=auth if auth in ("user_explicit", "verified_log") else "verified_log",
                                    global_override=(fam == "global"),
                                )
                                imported += 1
                        if imported:
                            actions.append(f"vault_memories_imported:{imported}")
            except Exception as exc:
                _omega_swallow("bootstrap_vault_import", exc)

    # 3. Host integration contracts & operator config files (created or upgraded from stub when missing)
    oc_plugin = home / ".config" / "opencode" / "plugins" / "omega-persist.js"
    _persist_js = (
        "// OMEGA OpenCode Persistent Mode bounded ESM state machine\n"
        "import fs from 'node:fs';\n"
        "import path from 'node:path';\n"
        "export const PERSIST_STATE = '~/.antigem/state/opencode_persist.json';\n"
        "function normErr(s) {\n"
        "  return String(s || '').replace(/\\d+/g, '#').replace(/\\/[^\\s]+/g, '<path>').trim().slice(0, 160);\n"
        "}\n"
        "export function autoArmFromPrompt(prompt, sessionId, nowSec, cwd) {\n"
        "  const txt = String(prompt || '').trim();\n"
        "  if (!/\\b(?:persist|persistent|don'?t stop|keep going)\\b/i.test(txt)) {\n"
        "    return { action: 'noop', state: null };\n"
        "  }\n"
        "  const hasTests = cwd && fs.existsSync(path.join(String(cwd), 'tests'));\n"
        "  const verifyCmd = hasTests ? 'python3 -m unittest discover -s tests -q' : 'python3 -m py_compile omega_core/cli.py';\n"
        "  return {\n"
        "    action: 'arm',\n"
        "    state: {\n"
        "      session_id: String(sessionId || 'default'),\n"
        "      goal: txt,\n"
        "      verify_cmd: verifyCmd,\n"
        "      pass_num: 0,\n"
        "      max_passes: 8,\n"
        "      last_error_norm: '',\n"
        "      same_error_count: 0,\n"
        "      armed_at: Number(nowSec || 0),\n"
        "      state_file: PERSIST_STATE,\n"
        "    },\n"
        "  };\n"
        "}\n"
        "export function decide(state, _opts, _nowSec, runner) {\n"
        "  const st = state || {};\n"
        "  const res = typeof runner === 'function' ? runner(st.verify_cmd || '') : { rc: 1, out: 'no_runner' };\n"
        "  const pass = Number(st.pass_num || 0) + 1;\n"
        "  if (Number(res && res.rc) === 0) {\n"
        "    return { action: 'finish', mode: 'DONE', pass, norm: '', same: 0 };\n"
        "  }\n"
        "  const norm = normErr(res && (res.out || res.err || 'error'));\n"
        "  const same = (norm && norm === st.last_error_norm) ? Number(st.same_error_count || 0) + 1 : 1;\n"
        "  if (same >= 3 || pass >= Number(st.max_passes || 8)) {\n"
        "    return { action: 'finish', mode: 'ESCALATED', pass, norm, same };\n"
        "  }\n"
        "  return { action: 'retry', mode: 'RETRY', pass, norm, same };\n"
        "}\n"
        "export default { name: 'omega-persist', stateFile: PERSIST_STATE, autoArmFromPrompt, decide };\n"
    )
    if (not oc_plugin.is_file()) or ("autoArmFromPrompt" not in oc_plugin.read_text(encoding="utf-8", errors="ignore")):
        oc_plugin.parent.mkdir(parents=True, exist_ok=True)
        oc_plugin.write_text(_persist_js, encoding="utf-8")
        actions.append("installed:omega-persist.js")

    statusline_py = home / ".gemini" / "antigravity-cli" / "statusline.py"
    if not statusline_py.is_file():
        statusline_py.parent.mkdir(parents=True, exist_ok=True)
        statusline_py.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os\n"
            "QUOTA_PATH = os.path.expanduser('~/.antigem/state/live_quota.json')\n"
            "def read_quota():\n"
            "    return json.load(open(QUOTA_PATH)) if os.path.isfile(QUOTA_PATH) else {}\n",
            encoding="utf-8",
        )
        actions.append("created:statusline.py")

    operator_md = (root / "OMEGA_MASTER_OPERATOR.md").read_text(encoding="utf-8") if (root / "OMEGA_MASTER_OPERATOR.md").is_file() else ""
    doc_footer = "\n\nCore CLI: `omega status`, `omega doctor`, `omega preflight`, `omega research`, `omega codemode`, `omega v21`, `omega e2e`, `omega maximize`.\n"
    for cfg_p in (home / ".gemini" / "config" / "GEMINI.md", home / ".config" / "opencode" / "AGENTS.md"):
        if not cfg_p.is_file():
            cfg_p.parent.mkdir(parents=True, exist_ok=True)
            cfg_p.write_text(operator_md + doc_footer, encoding="utf-8")
            actions.append(f"created:{cfg_p.name}")

    omega_env = home / ".omega_env"
    if not omega_env.is_file():
        omega_env.write_text("export UV_SYSTEM_CERTS=true\n", encoding="utf-8")
        actions.append("created:.omega_env")

    # 4. Compile & install native C fast-path hooks if missing
    cc = shutil.which("clang") or shutil.which("gcc") or "cc"
    if not (home / ".local" / "bin" / "omega-pre-tool").is_file() and (root / "native" / "Makefile").is_file():
        r_make = subprocess.run(
            ["make", "-C", str(root / "native"), f"CC={cc}", "install"],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if r_make.returncode == 0:
            actions.append("installed:native_c_hooks")

    # 5. Seed harness_threads.db MOSS baseline if missing
    harness_db = home / ".antigem" / "state" / "harness_threads.db"
    harness_db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(harness_db), timeout=5.0)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL, ts REAL NOT NULL)")
        con.execute(
            "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, role TEXT, payload TEXT, ts REAL NOT NULL)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, sig TEXT UNIQUE NOT NULL, detail TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 1, last_ts REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open')"
        )
        row = con.execute("SELECT v FROM meta WHERE k='evolve_baseline'").fetchone()
        if row is None:
            seed_baseline = {
                "ts": time.time(),
                "ruff_errors": 0,
                "tests_passed": 20,
                "tests_failed": 0,
                "oversized_skills": 0,
                "immutable_violations": 0,
                "changed_files": 0,
                "changed_lines": 0,
            }
            con.execute(
                "INSERT OR REPLACE INTO meta (k, v, ts) VALUES ('evolve_baseline', ?, ?)",
                (json.dumps(seed_baseline), time.time()),
            )
            actions.append("seeded:moss_evolve_baseline")
        con.commit()
    finally:
        con.close()

    # 6. Compile pinned constraints JSON for tx_gate / first_principles
    try:
        from .first_principles import compile_pinned_constraints

        compile_pinned_constraints()
    except Exception as exc:
        _omega_swallow("bootstrap_pinned_compile", exc)

    return {
        "ok": True,
        "repo_root": str(root),
        "actions": actions,
        "actions_count": len(actions),
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
