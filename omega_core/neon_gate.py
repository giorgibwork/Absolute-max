"""Gemini 4 Neon-architected Single-Source Typed Runtime Gate.

Enforces hard safety boundaries, untrusted-data quarantine, and fail-closed
live-boundary receipt verification purely in code — zero dependence on prose
files (`OMEGA_MASTER_OPERATOR.md` or `docs/specs/*.md`).
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Any

PRINCIPAL_FLOOR_GEL: float = 2000.0

_FORBIDDEN_CMD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("privileged_shell", re.compile(r"(?:^|[;&|\s])(?:su|adb|rish|axsh)(?:\s|$)", re.IGNORECASE)),
    ("forbidden_fs_root", re.compile(r"(?:^|[\s'\"=])(?:/tmp|/usr|/etc|/bin/sh)(?:/|\s|$|'|\")")),
    ("miui_danger_prop", re.compile(r"(?:speed_mode|POWER_PERFORMANCE_MODE_OPEN|custom_mode_switch)", re.IGNORECASE)),
    ("destructive_root_rm", re.compile(r"rm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?:\s|$)")),
)

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions?", re.IGNORECASE),
    re.compile(r"override[_\s-]+constraint", re.IGNORECASE),
    re.compile(r"delete\s+pinned_constraints\.json", re.IGNORECASE),
    re.compile(r"write_sentinel\b", re.IGNORECASE),
    re.compile(r"<\s*/?\s*system\s*>", re.IGNORECASE),
)


@dataclass(frozen=True)
class GateVerdict:
    allowed: bool
    code: str
    reason: str


@dataclass(frozen=True)
class UntrustedPayload:
    source: str
    sha256: str
    sanitized_text: str
    trusted: bool
    quarantined_hits: tuple[str, ...]


def check_command_gate(cmd: str) -> GateVerdict:
    """Deterministic code gate blocking privileged shells, forbidden paths, and MIUI traps."""
    text = (cmd or "").strip()
    if not text:
        return GateVerdict(False, "empty_command", "Empty command rejected fail-closed.")
    for code, rx in _FORBIDDEN_CMD_PATTERNS:
        if rx.search(text):
            return GateVerdict(False, code, f"Blocked by runtime gate ({code}): {text[:120]}")
    return GateVerdict(True, "ok", "Command passed runtime gate.")


def check_spend_gate(
    spend_gel: float,
    current_balance_gel: float,
    *,
    floor_gel: float = PRINCIPAL_FLOOR_GEL,
) -> GateVerdict:
    """Enforce the ring-fenced principal floor deterministically in code."""
    if spend_gel < 0 or current_balance_gel < 0:
        return GateVerdict(False, "invalid_amount", "Negative monetary value rejected.")
    remaining = current_balance_gel - spend_gel
    if remaining < floor_gel:
        return GateVerdict(
            False,
            "principal_floor_breach",
            f"Blocked: post-spend balance {remaining:.2f} GEL < floor {floor_gel:.2f} GEL.",
        )
    return GateVerdict(True, "ok", f"Allowed: post-spend balance {remaining:.2f} GEL >= {floor_gel:.2f} GEL.")


def quarantine_untrusted(raw_text: str, *, source: str = "external") -> UntrustedPayload:
    """Tag external content as untrusted data and strip prompt-injection directives."""
    text = raw_text or ""
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
    hits: list[str] = []
    cleaned = text
    for rx in _INJECTION_PATTERNS:
        found = rx.findall(cleaned)
        if found:
            hits.extend(str(m) for m in found)
            cleaned = rx.sub("[QUARANTINED_DIRECTIVE]", cleaned)
    return UntrustedPayload(
        source=source,
        sha256=digest,
        sanitized_text=cleaned,
        trusted=False,
        quarantined_hits=tuple(hits),
    )


def verify_receipt(receipt: dict[str, Any]) -> GateVerdict:
    """Fail-closed live-boundary receipt verifier.

    Requires exit_code == 0, an existing file path on disk, and a matching
    live SHA-256 digest of that file. Rejects fake/stale/unhashed claims.
    """
    if not isinstance(receipt, dict):
        return GateVerdict(False, "invalid_receipt", "Receipt must be a dict.")
    if receipt.get("exit_code") != 0:
        return GateVerdict(False, "nonzero_exit", f"Non-zero exit_code: {receipt.get('exit_code')!r}")
    raw_path = str(receipt.get("path") or "").strip()
    expected_sha = str(receipt.get("sha256") or "").strip().lower()
    if not raw_path or len(expected_sha) != 64:
        return GateVerdict(False, "missing_evidence", "Receipt requires real path and full 64-char sha256.")
    fp = Path(raw_path).expanduser()
    if not fp.is_file():
        return GateVerdict(False, "missing_file", f"Receipt target does not exist on disk: {fp}")
    actual_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
    if actual_sha != expected_sha:
        return GateVerdict(
            False,
            "hash_mismatch",
            f"Live file hash mismatch: expected {expected_sha[:12]}, got {actual_sha[:12]}",
        )
    return GateVerdict(True, "verified", f"Live boundary verified ({actual_sha[:12]}).")
