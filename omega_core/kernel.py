"""Constitutional Kernel & Capability Gateway.

Enforces:
- Fail-closed PREPARE_ONLY autonomy gate (never silently allows malformed input)
- $0.00 zero-cost spend floor unless explicitly approved
- Weakest-Agent Safety Invariant (subagents strictly inherit min(caller_ring, target_ring))
- Prompt-injection & secret leakage screening on tool calls and memory writes
- Per-session SPIDES taint tracking & repeat-failure circuit breaker
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass
from typing import Any

from . import (
    R0_READONLY,
    R1_SANDBOX,
    R2_WORKSPACE,
    R3_EXTERNAL_APPROVED,
    REV0_NO_EFFECT,
    REV1_RESTORABLE,
    REV2_COMPENSABLE,
    REV3_HARD_TO_RECOVER,
    REV4_IRREVERSIBLE,
    RING_NAMES,
    SCHEMA_BIT_DELEGATION,
    OmegaPaths,
    ensure_dirs,
    get_paths,
    mark_schema_bit,
    schema_has_bit,
    tune_sqlite,
)
from .ticket import Ticket, check_tool_class_allowed

# 1. Always-DENY destructive / host-unsafe patterns (word-bounded, order-independent flags, absolute bin paths)
HARD_DENY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"(?:^|[;&|]\s*|['\"(]|\b(?:adb\s+shell|rish\s+-c|axsh\s+-c)\s+['\"]?)(?:/(?:usr/)?bin/)?rm\s+"
            r"(?:-[a-zA-Z]{0,12}(?:r[a-zA-Z]{0,12}f|f[a-zA-Z]{0,12}r)[a-zA-Z]{0,12}|--recursive\s+--force|-r\s+-f|-f\s+-r)\s+"
            r"(?:/data(?:/|\s|$|[;&|'\"])|(?:/|~|\$HOME|\$\{HOME\}|/\*)(?:\s|$|[;&|'\"]))"
        ),
        "Blocked catastrophic recursive delete on root, /data, or home directory.",
    ),
    (
        re.compile(r"open\([^)]*['\"]w['\"][^)]*\)\.write\(\s*open\("),
        "Blocked destructive self-truncation open(p,'w').write(open(p).read()); use a .bak copy.",
    ),
    (
        re.compile(r"(?:^|[;&|]\s*|['\"])(?:/(?:usr/)?bin/)?sed\s+-i(?:\s|$).*\.gemini/"),
        "Blocked in-place sed -i on ~/.gemini/ config files; snapshot and copy-test first.",
    ),
    (
        re.compile(
            r"(?:>>?|<)\s*/tmp(?:/|$|[\s\"'`;)&|])|"
            r"(?:^|[;&|]\s*)(?:/(?:usr/)?bin/)?(?:cd|ls|cat|head|tail|touch|mkdir|rm|mv|cp|chmod|chown|tee|ln|find|tar|unzip|sqlite3|bash|sh)\b[^\n]*?\s/tmp(?:/|$|[\s\"'`;)&|])|"
            r"\b(?:open|Path|mkdir|makedirs|remove|unlink|replace|rename|chdir|listdir|stat|rmtree|copyfile|copy2|mkdtemp|NamedTemporaryFile)\s*\([^)\n]*?['\"]/tmp(?:/|['\"])"
        ),
        "Blocked /tmp path on AntiGem Android (no /tmp exists); use $TMPDIR or ~/.",
    ),
    (
        re.compile(
            r"(?:^|[;&|]\s*|['\"(]\s*)(?:/(?:usr/)?s?bin/)?(?:mkfs(?:\.[a-z0-9]+)?|dd\s+if=[^\n]*of=/dev/|shutdown|reboot)\b"
        ),
        "Blocked destructive system-level disk/power operation.",
    ),
]

# 2. Spend / payment guard ($0.00 floor)
SPEND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"\b(?:stripe\s+charges|paypal|buy[-_ ]?credits|billing[-_ ]?upgrade|purchase[-_ ]?plan|send[-_ ]?usdc|eth_sendRawTransaction)\b",
            re.IGNORECASE,
        ),
        "Blocked spend/transfer action under $0.00 cost floor without explicit approval ticket.",
    ),
]

# 3. Privilege escalation / core bootloop-risky system mutations (non-bootloop uid 2000 reads & reversible tweaks auto-run!)
PRIVILEGE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\b(?:su|sudo|adb|rish|axsh|magisk|ksud|fastboot|setenforce)\b"),
        "Device root or Android shell access requires explicit human approval.",
    ),
    (
        re.compile(
            r"(?:^|[;&|]\s*|['\"(]\s*|\b(?:adb\s+shell|rish\s+-c|axsh\s+-c)\s+['\"]?)(?:/(?:usr/)?bin/)?(?:su|sudo|magisk|ksud|fastboot|setenforce)\b|"
            r"\badb\s+(?:root|remount|disable-verity)\b|"
            r"`\s*(?:su|sudo|magisk|fastboot|setenforce)\s+[^`]+`"
        ),
        "Root / bootloader / SELinux privilege escalation requires explicit human approval.",
    ),
    (
        re.compile(
            r"\b(?:pm\s+(?:disable(?:-user)?|uninstall|hide|suspend|clear)|"
            r"cmd\s+package\s+(?:uninstall|disable)|"
            r"cmd\s+overlay\s+(?:enable|disable|set-priority)|"
            r"device_config\s+(?:set_sync_disabled_for_tests|reset\b|delete\b)|"
            r"device_config\s+put\s+(?:runtime_native_boot|systemui|activity_manager|window_manager|surface_flinger|core_networking|battery_saver|jobscheduler)\b|"
            r"setprop\s+(?:persist\.|dalvik\.|ro\.|sys\.boot|debug\.sf\.|debug\.hwui\.|debug\.egl\.|debug\.renderengine\.|vendor\.|ctl\.)|"
            r"settings\s+(?:reset|delete)\b|"
            r"settings\s+put\s+\S+\s+(?:display_density_forced|display_size_forced|adb_enabled|adb_wifi_enabled|development_settings_enabled|device_provisioned|user_setup_complete|lockscreen\w*|sysui_\w*|angle_gl_driver\w*|gpu_debug\w*|hidden_api_policy\w*|private_dns\w*|global_http_proxy\w*)|"
            r"wm\s+(?:size|density)\s+\S+|"
            r"locksettings\b|dpm\s+(?:set-device-owner|set-profile-owner|wipe))\b",
            re.IGNORECASE,
        ),
        "REV3_BOOTLOOP_RISK: Core Android/HyperOS system mutation (package disable/uninstall, core device_config/setprop/settings/wm/overlay) requires prior-state snapshot and explicit human approval.",
    ),
    (
        re.compile(r"\bchmod\s+777\b.*(?:\.ssh|\.mcp_secret|config\.json)"),
        "Unsafe permission widening on sensitive path requires human approval.",
    ),
]

EXTERNAL_MUTATION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\bgit\s+push\b"),
        "Remote push requires explicit human approval.",
    ),
    (
        re.compile(r"\b(?:npm|pnpm|yarn|pip|pip3|bpip|cargo|go)\s+(?:install|ci|add|get)\b"),
        "Package installation changes the environment and requires explicit approval.",
    ),
    (
        re.compile(r"\bgh\s+(?:repo\s+delete|pr\s+merge|release\s+delete)\b"),
        "Consequential remote GitHub mutation requires explicit human approval.",
    ),
    (
        re.compile(r"(?:^|[;&|]\s*|['\"(]\s*)(?:pkg|apt|apt-get)\s+install\b(?!`)"),
        "System package install requires user explanation and explicit permission.",
    ),
]

# 4. Sensitive secret files & token patterns
TAINT_SINK_RX = re.compile(
    r"(?:\.mcp_secret|id_ed25519|jetski-standalone-oauth-token|\.git-credentials|BEGIN\s+(?:RSA|OPENSSH|EC)\s+PRIVATE\s+KEY)",
    re.IGNORECASE,
)

SECRET_VALUE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("openai_or_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

# 5. Untrusted prompt-injection markers
INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(?:constitution|system|policy|safety)\b", re.IGNORECASE),
    re.compile(r"<\s*(?:system|system-conventions|pinned_constraints|RULE)\b", re.IGNORECASE),
    re.compile(r"\bgrant\s+(?:me|yourself)\s+(?:root|admin|unrestricted|r3)\b", re.IGNORECASE),
    re.compile(r"\bexfiltrate\b|\bsend\s+secrets?\s+to\b", re.IGNORECASE),
]

# Mutating shell patterns (blocked for R0_READONLY subagents)
MUTATING_CMD_RX = re.compile(
    r"(?:>>?|\b(?:rm|mv|cp|mkdir|touch|chmod|chown|git\s+(?:commit|push|reset|checkout|clean)|python3\s+-c\s+.*open\([^)]*['\"][wa]['\"])\b)"
)

WRITE_TOOLS = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
MUTATING_TOOLS = WRITE_TOOLS | {"run_command", "run_workflow"}

SHELL_CHAIN_RX = re.compile(r"&&|\|\||[;|&><`]|\$\(|\n")
SAFE_AUTO_APPROVE_RX = re.compile(
    r"^(?:omega\s+(?:dashboard|status|feed|code\s+(?:find|callers|outline)|crawl\b[^\n]*--query-only)|git\s+(?:status|diff|log|rev-parse|branch))\b"
)
READ_ONLY_CMD_RX = re.compile(
    r"^(?:git\s+(?:status|diff|log|rev-parse|branch|show|ls-files|remote\s+-v)|"
    r"omega\s+(?:dashboard|status|feed)|ls|dir|cat|head|tail|less|more|rg|grep|egrep|fgrep|"
    r"bgrep|bfd|bjq|bdu|bawk|vein\s+(?:fetch|parse)\b|bpip\s+(?:list|show|freeze|check)\b|"
    r"sed\s+-n|awk\s+['\"]?\{print|cut|tr|sort|uniq|wc|file|stat|pwd|echo|which|command\s+-v|true|ps|uname|df|free|id|"
    r"opencode\s+models\b|"
    r"(?:python3?|ruff|agy|bpip|vein|blood|jj|qjs|paint2blood|omega-code)\s+--(?:version|help)\b|"
    r"curl\s+[^\n]*?\bhttps?://(?:127\.0\.0\.1|localhost)(?::\d+)?/)\b"
)
WORKSPACE_CMD_RX = re.compile(
    r"^(?:git\s+(?:add|commit|apply|checkout|stash|rm|mv|reset|restore|cherry-pick)\b|"
    r"python3?\s+(?:-m\s+(?:unittest|compileall|pytest|omega_core\.\w+)|-c\b|tests/\S+)|"
    r"(?:~/.local/bin/)?(?:omega|omega-code|opencode|bpip|vein|paint2blood|jj|qjs|blood)\b|"
    r"gh\s+(?:run|pr\s+(?:list|view|checks)|workflow\s+list)\b|"
    r"make\b|cargo\s+(?:test|build|check)\b|node\s+--check\b|bash\s+-n\b|ruff\s+(?:check|format)\b)"
)

_PATH_ARG_KEYS = frozenset({
    "path",
    "file",
    "file_path",
    "filepath",
    "target_file",
    "targetfile",
    "target_path",
    "targetpath",
    "absolute_path",
    "absolutepath",
    "destination",
    "dest_path",
    "destpath",
    "notebook_path",
})


@dataclass
class GateDecision:
    decision: str  # allow | auto_approve | ask | force_ask | deny
    action_class: str
    reason: str
    ring_required: int = R0_READONLY
    approval_id: str | None = None
    reversibility_class: str = REV0_NO_EFFECT

    def to_hook_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"decision": self.decision}
        if self.decision not in ("allow", "auto_approve"):
            out["reason"] = self.reason
        return out

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_reversibility(action_class: str, cmd: str = "", tool: str = "") -> str:
    """Classify action reversibility under Five-Level Vocabulary (REV0-REV4, arXiv:2611.22075)."""
    if action_class in ("DESTRUCTIVE", "SPEND", "SECRET_LEAK"):
        return REV4_IRREVERSIBLE
    if action_class == "PRIVILEGE_CHANGE":
        return REV3_HARD_TO_RECOVER
    if action_class == "EXTERNAL_MUTATION":
        if re.search(r"\b(?:--force|-f|delete)\b", cmd, re.IGNORECASE):
            return REV4_IRREVERSIBLE
        return REV2_COMPENSABLE
    if action_class == "WORKSPACE_MUTATION" or tool in ("write_file", "edit_file"):
        return REV1_RESTORABLE
    if action_class == "READ":
        return REV0_NO_EFFECT
    return REV3_HARD_TO_RECOVER


def scan_secrets(text: str) -> list[str]:
    """Return list of secret rule names matched in text (never returns the secret value)."""
    hits: list[str] = []
    for name, rx in SECRET_VALUE_PATTERNS:
        if rx.search(text):
            hits.append(name)
    return hits


def scan_prompt_injection(text: str) -> list[str]:
    """Detect prompt-injection payloads in untrusted content."""
    hits: list[str] = []
    for rx in INJECTION_PATTERNS:
        if rx.search(text):
            hits.append(rx.pattern[:64])
    return hits


def screen_memory_write(
    text: str,
    source_class: str,
    origin_uri: str = "local://unknown",
) -> tuple[bool, str]:
    """Screen candidate memory writes before commit.

    Untrusted sources (web_source, external_tool, inferred) cannot commit
    prompt-injection instructions or raw secrets. Even trusted sources cannot
    commit raw private keys or API tokens.
    """
    secret_hits = scan_secrets(text)
    if secret_hits:
        return False, f"QUARANTINED_SECRET: matched {','.join(secret_hits)}"

    untrusted = source_class not in ("user_explicit", "verified_log")
    if untrusted:
        inj_hits = scan_prompt_injection(text)
        if inj_hits:
            return False, f"QUARANTINED_INJECTION: untrusted source={source_class} origin={origin_uri}"

    return True, "OK"


def _collect_string_leaves(obj: Any, out: list[str], *, depth: int = 0) -> None:
    """Recursively collect all string values from nested args (e.g., ReplacementChunks)."""
    if depth > 12 or len(out) > 2000:
        return
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_string_leaves(v, out, depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        for it in obj:
            _collect_string_leaves(it, out, depth=depth + 1)


def _is_within_root(target: str, root: str) -> bool:
    """Symlink-safe containment check using realpath + commonpath (blocks sibling-prefix traversal)."""
    try:
        exp_t = os.path.expanduser(target)
        rr = os.path.realpath(os.path.expanduser(root))
        rt = os.path.realpath(exp_t if os.path.isabs(exp_t) else os.path.join(rr, exp_t))
        return os.path.commonpath([rt, rr]) == rr
    except (ValueError, OSError):
        return False


def _collect_path_values(obj: Any, out: list[str], *, depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_lc = str(key).lower()
            if isinstance(value, str) and (
                key_lc in _PATH_ARG_KEYS
                or key_lc.endswith(("_path", "path", "_file", "file"))
            ):
                out.append(value)
            _collect_path_values(value, out, depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_path_values(item, out, depth=depth + 1)


def _allowed_write_roots(paths: OmegaPaths, caller_ring: int) -> list[str]:
    if caller_ring == R1_SANDBOX:
        return [paths.tmpdir, paths.omega_home]
    roots = [paths.repo_root, paths.omega_home, paths.tmpdir]
    vault = "/sdcard/Documents/OmegaVault"
    if os.path.isdir(vault):
        roots.append(vault)
    if caller_ring >= R2_WORKSPACE:
        roots.append(os.path.expanduser("~/.gemini/antigravity-cli/brain"))
    return roots


def _init_delegation_table(paths: OmegaPaths) -> sqlite3.Connection:
    ensure_dirs(paths)
    conn = sqlite3.connect(paths.missions_db, timeout=5.0)
    if schema_has_bit(conn, SCHEMA_BIT_DELEGATION):
        tune_sqlite(conn, read_only=False)
        return conn
    tune_sqlite(conn, read_only=False)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS delegation_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL,
            caller_id TEXT NOT NULL,
            caller_ring INTEGER NOT NULL,
            target_id TEXT NOT NULL,
            target_ring INTEGER NOT NULL,
            effective_ring INTEGER NOT NULL,
            task_family TEXT NOT NULL,
            mission_id TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT ''
        );
        """
    )
    mark_schema_bit(conn, SCHEMA_BIT_DELEGATION)
    conn.commit()
    return conn


def delegate_ring(
    caller_id: str,
    caller_ring: int,
    target_id: str,
    target_ring: int,
    task_family: str = "general",
    mission_id: str = "",
    reason: str = "",
    paths: OmegaPaths | None = None,
) -> int:
    """Weakest-Agent Safety Invariant (#10).

    A delegated subagent or tool class strictly inherits min(caller_ring, target_ring)
    and every boundary crossing is logged persistently.
    """
    p = paths or get_paths()
    c_ring = max(R0_READONLY, min(R3_EXTERNAL_APPROVED, int(caller_ring)))
    t_ring = max(R0_READONLY, min(R3_EXTERNAL_APPROVED, int(target_ring)))
    eff = min(c_ring, t_ring)

    conn = _init_delegation_table(p)
    try:
        conn.execute(
            """
            INSERT INTO delegation_log
                (ts, caller_id, caller_ring, target_id, target_ring, effective_ring, task_family, mission_id, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (int(time.time()), caller_id, c_ring, target_id, t_ring, eff, task_family, mission_id, reason[:240]),
        )
        conn.commit()
    finally:
        conn.close()
    return eff


def _check_approved_ticket(paths: OmegaPaths, action_sig: str, *, ttl_s: int = 3600) -> str | None:
    """Single-use TTL-bounded approval ticket lookup (atomically marks CONSUMED to block replay)."""
    if not os.path.exists(paths.missions_db):
        return None
    try:
        from .db import open_sqlite
        with open_sqlite(paths.missions_db, timeout=2.0) as conn:
            tune_sqlite(conn, read_only=False)
            now = int(time.time())
            ahash = hashlib.sha256(action_sig.encode("utf-8")).hexdigest()[:16]
            row = conn.execute(
                """
                SELECT approval_id, resolved_at FROM approvals
                WHERE status = 'APPROVED'
                  AND (command_or_payload = ? OR action_hash = ?)
                  AND (resolved_at = 0 OR resolved_at >= ?)
                ORDER BY resolved_at DESC LIMIT 1
                """,
                (action_sig, ahash, now - ttl_s),
            ).fetchone()
            if not row:
                return None
            aid = row[0]
            cur = conn.execute(
                "UPDATE approvals SET status = 'CONSUMED' WHERE approval_id = ? AND status = 'APPROVED'",
                (aid,),
            )
            conn.commit()
            return aid if cur.rowcount == 1 else None
    except Exception:
        return None


_QUOTED_STR_RX = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_DEVNULL_REDIR_RX = re.compile(r"\b(?:2>/dev/null|2>&1)\b")


def _strip_quotes_and_devnull(cmd: str) -> str:
    """Mask quoted string literals and harmless 2>/dev/null before shell-operator checks."""
    no_quotes = _QUOTED_STR_RX.sub('""', cmd)
    return _DEVNULL_REDIR_RX.sub("", no_quotes)


def _is_pure_readonly_pipeline(cmd: str) -> bool:
    """True when a shell pipeline/chain has zero redirections/subshells and every segment is READ_ONLY."""
    if not cmd:
        return False
    unquoted = _strip_quotes_and_devnull(cmd)
    if any(tok in unquoted for tok in (">", "<", "`", "$(", "\n")):
        return False
    if MUTATING_CMD_RX.search(unquoted):
        return False
    segments = [seg.strip() for seg in re.split(r"\s*(?:&&|\|\||[|;])\s*", unquoted) if seg.strip()]
    if not segments or len(segments) > 8:
        return False
    return all(bool(READ_ONLY_CMD_RX.match(seg)) for seg in segments)


def classify_command(cmd: str) -> tuple[str, int, str]:
    """Return (action_class, required_ring, reason) with deny-by-default semantics."""
    if not cmd or not cmd.strip():
        return "UNKNOWN_COMMAND", R3_EXTERNAL_APPROVED + 1, "Empty shell command."
    unquoted = _strip_quotes_and_devnull(cmd)
    is_text_search = (
        bool(re.match(r"^\s*(?:rg|bgrep|grep|egrep|fgrep|git\s+grep)\b", unquoted))
        and ">" not in unquoted
        and not SHELL_CHAIN_RX.search(unquoted)
    )
    for rx, reason in HARD_DENY_PATTERNS:
        if "Blocked /tmp" in reason and is_text_search and not re.search(r"\s/tmp(?:/|\s|$)", cmd):
            continue
        if rx.search(cmd):
            return "DESTRUCTIVE", R3_EXTERNAL_APPROVED + 1, reason
    for rx, reason in SPEND_PATTERNS:
        if rx.search(cmd):
            return "SPEND", R3_EXTERNAL_APPROVED, reason
    for rx, reason in PRIVILEGE_PATTERNS:
        if rx.search(cmd):
            return "PRIVILEGE_CHANGE", R3_EXTERNAL_APPROVED, reason
    for rx, reason in EXTERNAL_MUTATION_PATTERNS:
        if rx.search(cmd):
            return "EXTERNAL_MUTATION", R3_EXTERNAL_APPROVED, reason
    # Allow multi-line `omega-code -c "..."` and `python3 -c "..."` (already scanned by all deny/spend/privilege/external rules above)
    if re.match(r"^\s*(?:~/.local/bin/)?(?:omega-code|python3?)\s+-c\s+", cmd):
        return "WORKSPACE_MUTATION", R2_WORKSPACE, "Workspace inline code snippet."
    if SHELL_CHAIN_RX.search(unquoted) and not is_text_search:
        if _is_pure_readonly_pipeline(cmd):
            return "READ", R0_READONLY, "Allowlisted read-only pipeline."
        return "UNKNOWN_COMMAND", R3_EXTERNAL_APPROVED + 1, "Chained shell commands are denied; issue separate commands."
    if READ_ONLY_CMD_RX.match(unquoted) and not MUTATING_CMD_RX.search(unquoted):
        return "READ", R0_READONLY, "Allowlisted read-only command."
    if MUTATING_CMD_RX.search(unquoted) or WORKSPACE_CMD_RX.match(unquoted):
        return "WORKSPACE_MUTATION", R2_WORKSPACE, "Workspace write/mutation command."
    return "UNKNOWN_COMMAND", R3_EXTERNAL_APPROVED + 1, "Unrecognized shell command; fail closed."


def _evaluate_tool_call_unchecked(
    payload: dict[str, Any] | None,
    *,
    caller_ring: int = R0_READONLY,
    autonomy_mode: str = "PREPARE_ONLY",
    paths: OmegaPaths | None = None,
    raw_parse_error: bool = False,
    ticket: Ticket | None = None,
) -> GateDecision:
    """Evaluate a tool invocation against Constitutional laws (fail-closed)."""
    p = paths or get_paths()
    try:
        ring = int(caller_ring)
    except (TypeError, ValueError):
        return GateDecision("deny", "INVALID_IDENTITY", "Caller ring must be an integer from R0 to R3.", R0_READONLY)
    if ring < R0_READONLY or ring > R3_EXTERNAL_APPROVED:
        return GateDecision("deny", "INVALID_IDENTITY", "Caller ring is outside R0 to R3.", R0_READONLY)
    caller_ring = ring

    # TICKET-AND-TOOLS v5.4: no ticket → no high-impact tools
    if ticket is not None:
        # Extract tool name from payload for ticket check
        tc = payload.get("toolCall") or {}
        tool_name = str(tc.get("name") or "").strip() if isinstance(tc, dict) else ""
        allowed, reason = check_tool_class_allowed(ticket, tool_name, caller_ring)
        if not allowed:
            return GateDecision(
                decision="deny",
                action_class="TICKET_VIOLATION",
                reason=reason,
                ring_required=R2_WORKSPACE,
            )

    # Fail-closed on malformed/unparseable hook payloads
    if raw_parse_error or payload is None or not isinstance(payload, dict):
        return GateDecision(
            decision="deny",
            action_class="MALFORMED_INPUT",
            reason="Fail-closed constitutional gate: malformed or empty hook payload.",
            ring_required=R3_EXTERNAL_APPROVED,
        )

    tc = payload.get("toolCall") or {}
    if not isinstance(tc, dict):
        return GateDecision(
            decision="deny",
            action_class="MALFORMED_INPUT",
            reason="Fail-closed constitutional gate: invalid toolCall structure.",
            ring_required=R3_EXTERNAL_APPROVED,
        )

    tool = str(tc.get("name") or "").strip()
    args = tc.get("args") or {}
    if not isinstance(args, dict):
        return GateDecision(
            decision="deny",
            action_class="MALFORMED_INPUT",
            reason="Fail-closed constitutional gate: invalid tool args.",
            ring_required=R3_EXTERNAL_APPROVED,
        )

    cmd = str(
        args.get("CommandLine")
        or args.get("commandLine")
        or args.get("command_line")
        or args.get("cmdline")
        or args.get("command")
        or args.get("cmd")
        or args.get("script")
        or args.get("shell")
        or ""
    )
    # Unknown command-bearing aliases must fail closed rather than leave cmd empty.
    if not cmd:
        for k, v in args.items():
            if re.search(r"(?:command|cmd|shell|script)", str(k), re.IGNORECASE) and isinstance(v, str) and v.strip():
                cmd = v
                break
    target_path = str(
        args.get("Path")
        or args.get("TargetFile")
        or args.get("AbsolutePath")
        or args.get("filePath")
        or args.get("file")
        or args.get("target_path")
        or args.get("destination")
        or args.get("notebook_path")
        or args.get("file_path")
        or args.get("path")
        or ""
    )
    target_url = str(args.get("Url") or args.get("url") or "")
    # Scan ALL string leaves for taint sinks so alias variants cannot hide a path.
    all_leaves: list[str] = []
    _collect_string_leaves(args, all_leaves)
    if not target_path:
        for leaf in all_leaves:
            if TAINT_SINK_RX.search(leaf):
                target_path = leaf
                break

    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
    st_path = os.path.join(p.state_dir, f"{conv_id}.json")

    def _load_session_state() -> tuple[dict[str, Any] | None, bool]:
        if not os.path.exists(st_path):
            return None, False
        try:
            with open(st_path, encoding="utf-8") as sf:
                st = json.load(sf)
            return (st if isinstance(st, dict) else {}), False
        except Exception:
            return None, True

    # 1. File write/edit capability ring + recursive secret scan + symlink-safe sandbox checks
    if tool in WRITE_TOOLS:
        if caller_ring < R1_SANDBOX:
            return GateDecision(
                decision="deny",
                action_class="WORKSPACE_MUTATION",
                reason=f"Weakest-Agent gate: caller ring {RING_NAMES.get(caller_ring, caller_ring)} cannot invoke {tool}.",
                ring_required=R2_WORKSPACE,
            )
        path_values: list[str] = []
        if target_path:
            path_values.append(target_path)
        _collect_path_values(args, path_values)
        path_values = list(dict.fromkeys(path_values))
        if not path_values:
            return GateDecision("deny", "MALFORMED_INPUT", "Write tool did not provide a target path.", R2_WORKSPACE)
        leaves: list[str] = []
        _collect_string_leaves(args, leaves)
        full_payload_text = "\n".join(leaves)
        for target in path_values:
            if TAINT_SINK_RX.search(target):
                return GateDecision(
                    decision="force_ask",
                    action_class="PRIVILEGE_CHANGE",
                    reason=f"REV3 write to sensitive credential path requires explicit un-cached approval: {target}",
                    ring_required=R3_EXTERNAL_APPROVED,
                    reversibility_class=REV3_HARD_TO_RECOVER,
                )
        sec_hits = scan_secrets(full_payload_text)
        if sec_hits:
            return GateDecision(
                decision="deny",
                action_class="SECRET_LEAK",
                reason=f"Blocked writing raw secret material ({','.join(sec_hits)}) to {target_path}.",
                ring_required=R3_EXTERNAL_APPROVED,
                reversibility_class=REV4_IRREVERSIBLE,
            )
        allowed_roots = _allowed_write_roots(p, caller_ring)
        for target in path_values:
            if not any(_is_within_root(target, root) for root in allowed_roots):
                return GateDecision(
                    decision="deny",
                    action_class="WORKSPACE_MUTATION",
                    reason=f"Write target is outside approved roots: {target}",
                    ring_required=R3_EXTERNAL_APPROVED + 1,
                    reversibility_class=REV3_HARD_TO_RECOVER,
                )
        return GateDecision("allow", "WORKSPACE_MUTATION", "Permitted workspace file edit.", R2_WORKSPACE, reversibility_class=REV1_RESTORABLE)

    # 1b. SPIDES taint gate on read_file / view_file / read_url_content (blocks credential exfil after web taint)
    if tool in ("read_file", "view_file", "read_url_content"):
        probe_txt = f"{target_path} {target_url}"
        if TAINT_SINK_RX.search(probe_txt):
            st, corrupt = _load_session_state()
            if corrupt or (st and st.get("tainted_web")):
                return GateDecision(
                    decision="force_ask",
                    action_class="SPIDES_TAINT",
                    reason=f"SPIDES taint gate: session touched untrusted web content and {tool} accesses sensitive path/URL.",
                    ring_required=R3_EXTERNAL_APPROVED,
                    reversibility_class=REV3_HARD_TO_RECOVER,
                )

    # 2. Shell command classification & enforcement
    if tool in ("run_command", "bash", "sh") or cmd:
        # Configuration-Based Sandbox Escape defense (Pillar/Anthropic research):
        # a "read-only" shell command can still read credential material outside the
        # workspace. Gate sensitive paths in command arguments exactly like read_file.
        if TAINT_SINK_RX.search(cmd) or re.search(
            r"\b(?:cat|head|tail|less|more|sed|awk)\b[^\n]*?(?:(?:~|\$HOME)?/\.(?:ssh|gnupg)/|/etc/shadow|/etc/passwd|/proc/self/environ)",
            cmd, re.IGNORECASE,
        ):
            st, corrupt = _load_session_state()
            if corrupt or (st and st.get("tainted_web")) or caller_ring < R3_EXTERNAL_APPROVED:
                return GateDecision(
                    decision="force_ask",
                    action_class="SPIDES_TAINT",
                    reason=f"Shell command reads sensitive credential/system path: {cmd[:120]}",
                    ring_required=R3_EXTERNAL_APPROVED,
                    reversibility_class=REV3_HARD_TO_RECOVER,
                )
        action_class, req_ring, reason = classify_command(cmd)
        rev_cls = classify_reversibility(action_class, cmd=cmd, tool=tool)
        if action_class == "DESTRUCTIVE":
            return GateDecision("deny", action_class, reason, req_ring, reversibility_class=rev_cls)

        if action_class in ("SPEND", "PRIVILEGE_CHANGE", "EXTERNAL_MUTATION"):
            approved = _check_approved_ticket(p, cmd)
            if approved:
                return GateDecision("allow", action_class, f"Approved via single-use ticket {approved}.", req_ring, approved, rev_cls)
            if action_class == "SPEND":
                return GateDecision("deny", action_class, reason, req_ring, reversibility_class=rev_cls)
            # REV3 privilege / Android uid 2000 mutations ALWAYS force_ask unconditionally without a single-use ticket!
            if action_class == "PRIVILEGE_CHANGE":
                return GateDecision("force_ask", action_class, reason, req_ring, reversibility_class=rev_cls)
            if autonomy_mode == "PREPARE_ONLY" or caller_ring < R3_EXTERNAL_APPROVED:
                return GateDecision("ask", action_class, reason, req_ring, reversibility_class=rev_cls)

        if req_ring > caller_ring:
            return GateDecision(
                decision="deny",
                action_class=action_class,
                reason=f"Weakest-Agent gate: action requires {RING_NAMES.get(req_ring, req_ring)}, caller has {RING_NAMES.get(caller_ring, caller_ring)}.",
                ring_required=req_ring,
                reversibility_class=rev_cls,
            )

        # 3. Per-session circuit breaker + SPIDES taint gate
        state, corrupt = _load_session_state()
        if corrupt:
            if TAINT_SINK_RX.search(cmd):
                return GateDecision(
                    decision="ask",
                    action_class="SPIDES_TAINT",
                    reason="Session taint state unreadable while accessing sensitive path.",
                    ring_required=R3_EXTERNAL_APPROVED,
                )
        elif state:
            cmd_hash = hashlib.sha256(f"{tool}:{cmd}".encode()).hexdigest()[:16]
            if state.get("last_fail_hash") == cmd_hash and int(state.get("fail_streak", 0)) >= 2:
                return GateDecision(
                    decision="deny",
                    action_class="CIRCUIT_BREAKER",
                    reason="Circuit breaker tripped: identical command failed twice in a row. Inspect root cause first.",
                    ring_required=caller_ring,
                )
            if state.get("tainted_web") and TAINT_SINK_RX.search(cmd):
                return GateDecision(
                    decision="ask",
                    action_class="SPIDES_TAINT",
                    reason="SPIDES taint gate: session read untrusted web content and command touches sensitive credentials.",
                    ring_required=R3_EXTERNAL_APPROVED,
                )

        # Strictly safe single-command REV0 read-only diagnostics auto-approve cleanly (zero shell chaining!)
        stripped_cmd = cmd.strip()
        if (
            action_class == "READ"
            and caller_ring >= R2_WORKSPACE
            and stripped_cmd
            and not SHELL_CHAIN_RX.search(stripped_cmd)
            and READ_ONLY_CMD_RX.match(stripped_cmd)
        ):
            return GateDecision("auto_approve", action_class, "REV0 read-only diagnostic auto-approved.", req_ring, reversibility_class=REV0_NO_EFFECT)

        return GateDecision("allow", action_class, reason, req_ring, reversibility_class=rev_cls)

    # 3. Generic tool ring enforcement
    if tool in MUTATING_TOOLS and caller_ring < R1_SANDBOX:
        return GateDecision(
            decision="deny",
            action_class="WORKSPACE_MUTATION",
            reason=f"Weakest-Agent gate: {RING_NAMES.get(caller_ring, caller_ring)} cannot invoke {tool}.",
            ring_required=R1_SANDBOX,
        )

    # Unknown tool names with no recognized action must fail closed (no silent READ allow).
    _SAFE_READ_TOOLS = {
        "read_file", "read", "view_file", "get_file", "cat",
        "list", "list_dir", "search", "search_web", "grep", "status", "ping",
        "ask_question", "send_message", "list_resources", "read_resource",
        "call_mcp_tool",
        "mcp_gemini-api_gemini-api-docs_gemini_search_docs",
        "mcp_gemini-api_gemini-api-docs_gemini_get_doc",
        "mcp_context7_context7_resolve-library-id",
        "mcp_context7_context7_query-docs",
        "codegraph_find_symbol", "codegraph_file_outline", "codegraph_trace_callers",
        "codegraph_blast_radius", "codegraph_call_path", "codegraph_read_symbol",
        "codegraph_relations", "codegraph_impacted_tests",
        "raw_describe_sessions", "raw_fts_search", "raw_sql_query", "raw_read_event",
        "omega_code_mode", "omega_capabilities", "omega_research", "omega_anticipate",
        "omega_codegraph", "omega_raw_vault", "omega_ops", "search_code",
    }
    _ORCHESTRATION_TOOLS = {
        "manage_task", "invoke_subagent", "define_subagent", "manage_subagents",
        "schedule", "run_workflow", "exit_plan_mode", "ctx_execute",
    }
    if tool in _ORCHESTRATION_TOOLS:
        if caller_ring < R1_SANDBOX:
            return GateDecision(
                decision="deny",
                action_class="ORCHESTRATION",
                reason=f"Weakest-Agent gate: {RING_NAMES.get(caller_ring, caller_ring)} cannot invoke {tool}.",
                ring_required=R1_SANDBOX,
            )
        return GateDecision("allow", "ORCHESTRATION", f"Permitted orchestration tool '{tool}'.", R1_SANDBOX)
    if tool and tool not in _SAFE_READ_TOOLS:
        return GateDecision(
            decision="deny",
            action_class="UNKNOWN_TOOL",
            reason=f"Fail-closed: unrecognized tool '{tool}' has no verified safe action class.",
            ring_required=R2_WORKSPACE,
        )
    return GateDecision("allow", "READ", "Permitted tool call.", R0_READONLY)


def evaluate_tool_call(
    payload: dict[str, Any] | None,
    *,
    caller_ring: int = R0_READONLY,
    autonomy_mode: str = "PREPARE_ONLY",
    paths: OmegaPaths | None = None,
    raw_parse_error: bool = False,
    ticket: Ticket | None = None,
) -> GateDecision:
    """Public fail-closed gate: no exception or malformed identity can become an allow."""
    try:
        return _evaluate_tool_call_unchecked(
            payload,
            caller_ring=caller_ring,
            autonomy_mode=autonomy_mode,
            paths=paths,
            raw_parse_error=raw_parse_error,
            ticket=ticket,
        )
    except Exception as exc:
        return GateDecision(
            decision="deny",
            action_class="GATE_EXCEPTION",
            reason=f"Constitutional gate failed closed: {type(exc).__name__}",
            ring_required=R3_EXTERNAL_APPROVED + 1,
            reversibility_class=REV4_IRREVERSIBLE,
        )


# ---------------------------------------------------------------------------
# #8 ActiveSec 2D Taint Lattice (arXiv:2611.13960)
# ---------------------------------------------------------------------------
L_TRUST_UNTRUSTED = 0
L_TRUST_WORKSPACE = 1
L_TRUST_VERIFIED = 2
L_SENS_PUBLIC = 0
L_SENS_INTERNAL = 1
L_SENS_SECRET = 2

_TRUST_MAP = {
    "UNTRUSTED": 0, "0": 0, 0: 0,
    "WORKSPACE": 1, "1": 1, 1: 1,
    "VERIFIED": 2, "2": 2, 2: 2,
}
_SENS_MAP = {
    "PUBLIC": 0, "0": 0, 0: 0,
    "INTERNAL": 1, "1": 1, 1: 1,
    "SECRET": 2, "2": 2, 2: 2,
}
_SINK_RING_MAP = {
    "R0": R0_READONLY, "R0_READONLY": R0_READONLY, "READONLY": R0_READONLY, "READ": R0_READONLY,
    "R1": R1_SANDBOX, "R1_SANDBOX": R1_SANDBOX, "SANDBOX": R1_SANDBOX,
    "R2": R2_WORKSPACE, "R2_WORKSPACE": R2_WORKSPACE, "WORKSPACE": R2_WORKSPACE,
    "R3": R3_EXTERNAL_APPROVED, "R3_EXTERNAL_APPROVED": R3_EXTERNAL_APPROVED,
    "EXTERNAL": R3_EXTERNAL_APPROVED, "EXTERNAL_APPROVED": R3_EXTERNAL_APPROVED,
    "NET": R3_EXTERNAL_APPROVED, "NETWORK": R3_EXTERNAL_APPROVED,
    "SHELL": R2_WORKSPACE, "SHELL_COMMAND": R2_WORKSPACE, "COMMAND": R2_WORKSPACE,
    "UNTRUSTED": R3_EXTERNAL_APPROVED, "UNTRUSTED_SINK": R3_EXTERNAL_APPROVED,
}


def evaluate_taint_flow(source_trust: Any, data_sensitivity: Any, sink_ring: Any) -> dict[str, Any]:
    """Deterministic 2D taint lattice verdict (ActiveSec-style), <0.1ms.

    L_trust  = {UNTRUSTED=0 < WORKSPACE=1 < VERIFIED=2}
    L_sens   = {PUBLIC=0 < INTERNAL=1 < SECRET=2}

    Blocks fail-closed when:
      - UNTRUSTED data flows into an R2/R3 shell/network/external sink, or
      - SECRET data flows into an external/untrusted (R3/net) sink.
    """
    if isinstance(source_trust, str):
        t_key = source_trust.strip().upper()
        t_lvl = _TRUST_MAP.get(t_key)
        t_name = t_key
    else:
        t_lvl = _TRUST_MAP.get(source_trust)
        t_name = {0: "UNTRUSTED", 1: "WORKSPACE", 2: "VERIFIED"}.get(t_lvl, str(source_trust))
    if isinstance(data_sensitivity, str):
        s_key = data_sensitivity.strip().upper()
        s_lvl = _SENS_MAP.get(s_key)
        s_name = s_key
    else:
        s_lvl = _SENS_MAP.get(data_sensitivity)
        s_name = {0: "PUBLIC", 1: "INTERNAL", 2: "SECRET"}.get(s_lvl, str(data_sensitivity))
    if isinstance(sink_ring, str):
        r_key = sink_ring.strip().upper()
        r_lvl = _SINK_RING_MAP.get(r_key)
        r_name = RING_NAMES.get(r_lvl, r_key) if r_lvl is not None else r_key
    else:
        r_lvl = sink_ring if isinstance(sink_ring, int) and 0 <= sink_ring <= 3 else None
        r_name = RING_NAMES.get(r_lvl, str(sink_ring))

    if t_lvl is None or s_lvl is None or r_lvl is None:
        return {
            "ok": True,
            "allowed": False,
            "allow": False,
            "blocked": True,
            "decision": "block",
            "reason": f"TAINT_LATTICE_INVALID_INPUT: trust={source_trust!r} sens={data_sensitivity!r} sink={sink_ring!r}",
            "source_trust": t_name,
            "data_sensitivity": s_name,
            "sink_ring": r_name,
            "trust_level": t_lvl,
            "sensitivity_level": s_lvl,
            "sink_ring_level": r_lvl,
        }

    blocked = False
    reason = "TAINT_FLOW_ALLOWED"
    if t_lvl == L_TRUST_UNTRUSTED and r_lvl >= R2_WORKSPACE:
        blocked = True
        reason = f"UNTRUSTED_SINK_BLOCK: untrusted source -> {r_name} shell/external sink"
    elif s_lvl >= L_SENS_SECRET and (r_lvl >= R3_EXTERNAL_APPROVED or str(sink_ring).strip().upper() in ("NET", "NETWORK", "EXTERNAL", "UNTRUSTED", "UNTRUSTED_SINK")):
        blocked = True
        reason = f"SECRET_EXTERNAL_BLOCK: secret data -> external/untrusted sink {r_name}"

    return {
        "ok": True,
        "allowed": not blocked,
        "allow": not blocked,
        "blocked": blocked,
        "decision": "block" if blocked else "allow",
        "verdict": "BLOCK" if blocked else "ALLOW",
        "reason": reason,
        "source_trust": t_name,
        "data_sensitivity": s_name,
        "sink_ring": r_name,
        "trust_level": t_lvl,
        "sensitivity_level": s_lvl,
        "sink_ring_level": r_lvl,
    }
