#!/usr/bin/env python3
"""OMEGA APEX Phase II — Iteration 18: Proactive Opportunity Discovery.

Pure-stdlib bounded background scanner (`ProactiveOpportunityScanner`) and strict
interrupt gate (`should_interrupt`) scanning all 8 required signal sources:
  1. repeated_corrections   (friction.jsonl, episodic_bank, raw_vault)
  2. unfinished_missions    (MissionKernel SQLite DB, missions.db, state JSON)
  3. recurring_failures     (errors.jsonl, friction.jsonl)
  4. lost_capabilities      (baseline_audit state, binaries, local services, organism)
  5. new_free_resources     (workforce_qualifications, free_compute configs/caches)
  6. expensive_loops        (audit_chain.jsonl, friction.jsonl, raw_events)
  7. contradictions         (pinned_constraints.json, omega_vault.db memories/edges/evidence)
  8. active_project_changes (git uncommitted drift, merge conflicts, stale branches)

Interrupts the user ONLY when a finding has verified evidence AND belongs to one
of the 5 authorized interrupt categories:
  - material_verified_discovery
  - decision_needing_owner
  - meaningful_deadline
  - serious_regression
  - completed_high_value_mission

Suppresses unverified speculation, low-severity noise, duplicate alerts (deduped
by deterministic cooldown hash), and generic tips (`action="SUPPRESS"` vs `"INTERRUPT"`).
"""
from __future__ import annotations

import collections
import contextlib
import dataclasses
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from omega_core import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from omega_core.errors import swallow as _omega_swallow

SIGNAL_SOURCES: tuple[str, ...] = (
    "repeated_corrections",
    "unfinished_missions",
    "recurring_failures",
    "lost_capabilities",
    "new_free_resources",
    "expensive_loops",
    "contradictions",
    "active_project_changes",
)

AUTHORIZED_INTERRUPT_CATEGORIES: frozenset[str] = frozenset({
    "material_verified_discovery",
    "decision_needing_owner",
    "meaningful_deadline",
    "serious_regression",
    "completed_high_value_mission",
})

LOW_NOISE_SEVERITIES: frozenset[str] = frozenset({
    "low",
    "info",
    "debug",
    "trivial",
    "noise",
})

GENERIC_TIP_CATEGORIES: frozenset[str] = frozenset({
    "tip",
    "generic_tip",
    "advice",
    "suggestion",
    "best_practice",
    "style_tip",
    "reminder",
})

DEFAULT_MAX_SCAN_MS = 1500.0
DEFAULT_COOLDOWN_S = 3600.0
MAX_FILE_TAIL_BYTES = 262_144  # 256 KiB memory bound per log file
MAX_JSONL_LINES = 1500
MAX_DB_ROWS = 200
MAX_FINDINGS_PER_SOURCE = 20
MAX_TOTAL_FINDINGS = 80
MAX_COOLDOWN_ENTRIES = 512

_SYNTHETIC_CONV_RE = re.compile(r"^(?:e2e_|txgate_|test_|replay_|sec_check|eval_)")
_PLACEHOLDER_EVIDENCE = frozenset({"", "none", "n/a", "na", "unknown", "speculation", "guess", "unverified", "todo"})
_GENERIC_TIP_TITLE_RE = re.compile(
    r"^(?:tip:|pro\s*tip:|consider\s+|you\s+(?:could|might|may\s+want\s+to)\s+|remember\s+to\s+|best\s+practice:)",
    re.IGNORECASE,
)
_CORRECTION_HINT_RE = re.compile(
    r"(?:correction|mode_violation|scope_drift|principal_floor|rejected_|user_abort|stop_block|false_green|unverified)",
    re.IGNORECASE,
)
_CRITICAL_ERR_RE = re.compile(
    r"(?:crash|corrupt|parity|auth|timeout|fail|exception|traceback|fatal|breach|deadlock|oom)",
    re.IGNORECASE,
)
_SYNTHETIC_DEFAULT_LEAK_RE = re.compile(
    r"(?:Blocked by runtime gate \(privileged_shell\): su -c id|post-spend balance 1700\.00 GEL < floor 2000\.00 GEL)",
    re.IGNORECASE,
)
_UNMERGED_GIT_CODES = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})

_DEFAULT_COOLDOWN_REGISTRY: dict[str, float] = {}


class InterruptDecision(dict):
    """JSON-serializable interrupt gate decision supporting dict and attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def to_dict(self) -> dict[str, Any]:
        return dict(self)


@dataclasses.dataclass
class Finding:
    """Structured finding emitted by a signal source scanner."""

    source: str
    category: str
    title: str
    summary: str
    severity: str = "medium"
    verified: bool = False
    evidence: tuple[str, ...] = ()
    confidence: float = 0.8
    is_speculative: bool = False
    is_generic_tip: bool = False
    dedupe_key: str = ""
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)
    finding_id: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.evidence, list):
            self.evidence = tuple(str(x) for x in self.evidence if str(x).strip())
        elif not isinstance(self.evidence, tuple):
            self.evidence = (str(self.evidence),) if str(self.evidence).strip() else ()
        if not self.dedupe_key:
            basis = f"{self.source}|{self.category}|{self.title.strip().lower()}"
            self.dedupe_key = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
        if not self.finding_id:
            ev0 = self.evidence[0] if self.evidence else ""
            raw = f"{self.source}|{self.category}|{self.dedupe_key}|{ev0[:80]}"
            self.finding_id = f"F-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "source": self.source,
            "category": self.category,
            "title": self.title,
            "summary": self.summary,
            "severity": self.severity,
            "verified": bool(self.verified),
            "evidence": list(self.evidence),
            "confidence": round(float(self.confidence), 3),
            "is_speculative": bool(self.is_speculative),
            "is_generic_tip": bool(self.is_generic_tip),
            "dedupe_key": self.dedupe_key,
            "metadata": dict(self.metadata),
        }


def _normalize_finding(finding: Finding | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(finding, Finding):
        return finding.to_dict()
    if not isinstance(finding, Mapping):
        raise TypeError(f"Expected Finding or Mapping, got {type(finding).__name__}")
    raw_ev = finding.get("evidence") or ()
    if isinstance(raw_ev, str):
        ev_list = [raw_ev.strip()] if raw_ev.strip() else []
    elif isinstance(raw_ev, Sequence):
        ev_list = [str(x).strip() for x in raw_ev if str(x).strip()]
    else:
        ev_list = []

    source = str(finding.get("source") or "unknown").strip()
    category = str(finding.get("category") or "unknown").strip()
    title = str(finding.get("title") or "").strip()
    summary = str(finding.get("summary") or "").strip()
    severity = str(finding.get("severity") or "medium").strip().lower()
    verified = bool(finding.get("verified", False))
    confidence = float(finding.get("confidence", 0.8 if verified else 0.2))
    is_speculative = bool(finding.get("is_speculative", False))
    is_generic_tip = bool(finding.get("is_generic_tip", False))
    dedupe_key = str(finding.get("dedupe_key") or "").strip()
    if not dedupe_key:
        basis = f"{source}|{category}|{title.lower()}"
        dedupe_key = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    finding_id = str(finding.get("finding_id") or "").strip()
    if not finding_id:
        finding_id = f"F-{hashlib.sha256(f'{source}|{category}|{dedupe_key}'.encode()).hexdigest()[:12]}"

    return {
        "finding_id": finding_id,
        "source": source,
        "category": category,
        "title": title,
        "summary": summary,
        "severity": severity,
        "verified": verified,
        "evidence": ev_list,
        "confidence": round(confidence, 3),
        "is_speculative": is_speculative,
        "is_generic_tip": is_generic_tip,
        "dedupe_key": dedupe_key,
        "metadata": dict(finding.get("metadata") or {}),
    }


def _compute_cooldown_hash(norm: Mapping[str, Any]) -> str:
    payload = "|".join([
        str(norm.get("category") or "").strip().lower(),
        str(norm.get("source") or "").strip().lower(),
        str(norm.get("dedupe_key") or "").strip().lower(),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _has_real_evidence(evidence: Sequence[str]) -> bool:
    for item in evidence:
        cleaned = str(item or "").strip().lower()
        if cleaned and cleaned not in _PLACEHOLDER_EVIDENCE and len(cleaned) >= 4:
            return True
    return False


def should_interrupt(
    finding: Finding | Mapping[str, Any],
    *,
    cooldown_registry: dict[str, float] | None = None,
    cooldown_s: float = DEFAULT_COOLDOWN_S,
    now: float | None = None,
    record_cooldown: bool = True,
) -> InterruptDecision:
    """Strict interrupt gate returning action='INTERRUPT' or action='SUPPRESS'.

    Interrupts ONLY when:
      1. Finding is NOT a generic tip.
      2. Finding has verified=True, is_speculative=False, and >=1 concrete evidence item.
      3. Severity is not low-severity noise and confidence >= 0.5.
      4. Category is in the exact 5 authorized interrupt categories.
      5. Alert has not already fired within `cooldown_s` (cooldown hash dedupe).
    """
    norm = _normalize_finding(finding)
    ts_now = float(time.time() if now is None else now)
    cooldown_hash = _compute_cooldown_hash(norm)
    category = norm["category"]
    source = norm["source"]
    severity = norm["severity"]
    evidence = norm["evidence"]
    registry = _DEFAULT_COOLDOWN_REGISTRY if cooldown_registry is None else cooldown_registry

    def _suppress(reason: str) -> InterruptDecision:
        return InterruptDecision(
            action="SUPPRESS",
            interrupt=False,
            reason=reason,
            category=category,
            source=source,
            severity=severity,
            cooldown_hash=cooldown_hash,
            evidence_count=len(evidence),
            finding_id=norm["finding_id"],
        )

    # 1. Generic tips are always suppressed
    if norm["is_generic_tip"] or category.lower() in GENERIC_TIP_CATEGORIES:
        return _suppress("generic_tip_suppressed")
    if _GENERIC_TIP_TITLE_RE.match(norm["title"]) and not _has_real_evidence(evidence):
        return _suppress("generic_tip_suppressed")

    # 2. Unverified speculation is always suppressed
    if norm["is_speculative"] or not norm["verified"]:
        return _suppress("unverified_or_speculative")
    if not _has_real_evidence(evidence):
        return _suppress("missing_verified_evidence")

    # 3. Low-severity noise / weak confidence suppressed
    if severity in LOW_NOISE_SEVERITIES:
        return _suppress("low_severity_noise")
    if norm["confidence"] < 0.5:
        return _suppress("low_confidence_noise")

    # 4. Strict 5-category authorization check
    if category not in AUTHORIZED_INTERRUPT_CATEGORIES:
        return _suppress(f"unauthorized_category:{category}")

    # 5. Cooldown hash deduplication
    last_ts = registry.get(cooldown_hash)
    if last_ts is not None and (ts_now - float(last_ts)) < max(0.0, float(cooldown_s)):
        return _suppress("duplicate_alert_cooldown")

    if record_cooldown:
        registry[cooldown_hash] = ts_now
        if len(registry) > MAX_COOLDOWN_ENTRIES:
            oldest = sorted(registry.items(), key=lambda kv: kv[1])[: len(registry) - MAX_COOLDOWN_ENTRIES]
            for k, _ in oldest:
                registry.pop(k, None)

    return InterruptDecision(
        action="INTERRUPT",
        interrupt=True,
        reason="verified_authorized_interrupt",
        category=category,
        source=source,
        severity=severity,
        cooldown_hash=cooldown_hash,
        evidence_count=len(evidence),
        finding_id=norm["finding_id"],
    )


def _read_tail_lines(
    path: Path,
    *,
    max_bytes: int = MAX_FILE_TAIL_BYTES,
    max_lines: int = MAX_JSONL_LINES,
) -> list[str]:
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        if size <= 0:
            return []
        with path.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                raw = f.read(max_bytes)
                # Drop potentially truncated first line
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = f.read(max_bytes)
        lines = raw.decode("utf-8", errors="replace").splitlines()
        return lines[-max_lines:]
    except OSError as exc:
        _omega_swallow("proactive_tail_read", exc, hot=True)
        return []


def _read_jsonl_tail(
    path: Path,
    *,
    max_bytes: int = MAX_FILE_TAIL_BYTES,
    max_lines: int = MAX_JSONL_LINES,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in _read_tail_lines(path, max_bytes=max_bytes, max_lines=max_lines):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _read_json_bounded(path: Path, *, max_bytes: int = MAX_FILE_TAIL_BYTES) -> Any:
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > max_bytes:
            return None
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, TypeError) as exc:
        _omega_swallow("proactive_json_read", exc, hot=True)
        return None


def _connect_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    try:
        if db_path.stat().st_size == 0:
            return None
        uri = f"file:{db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=250;")
        return conn
    except sqlite3.Error as exc:
        _omega_swallow("proactive_sqlite_ro", exc, hot=True)
        return None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (table_name,),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    try:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
    except sqlite3.Error:
        return set()


def _parse_deadline_ts(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        return val if val > 0 else None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = float(text)
        return val if val > 0 else None
    except ValueError:
        pass
    try:
        iso = text.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.UTC)
        return dt.timestamp()
    except ValueError:
        return None


class ProactiveOpportunityScanner:
    """Bounded background scanner across all 8 OMEGA APEX signal sources."""

    def __init__(
        self,
        *,
        paths: OmegaPaths | None = None,
        omega_home: str | Path | None = None,
        repo_root: str | Path | None = None,
        max_scan_ms: float = DEFAULT_MAX_SCAN_MS,
        cooldown_s: float = DEFAULT_COOLDOWN_S,
        persist_cooldowns: bool = False,
        max_findings_per_source: int = MAX_FINDINGS_PER_SOURCE,
        max_total_findings: int = MAX_TOTAL_FINDINGS,
    ) -> None:
        if paths is not None:
            self.paths = paths
        elif omega_home is not None:
            self.paths = get_paths(omega_home=str(omega_home))
        else:
            self.paths = get_paths()

        self.repo_root = Path(repo_root).resolve() if repo_root is not None else Path(self.paths.repo_root).resolve()
        self.max_scan_ms = max(0.0, float(max_scan_ms))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self.persist_cooldowns = bool(persist_cooldowns)
        self.max_findings_per_source = max(1, int(max_findings_per_source))
        self.max_total_findings = max(1, int(max_total_findings))
        self._cooldown_path = Path(self.paths.state_dir) / "proactive_cooldowns.json"
        self._cooldowns: dict[str, float] = {}
        if self.persist_cooldowns:
            self._load_cooldowns()

    def _load_cooldowns(self) -> None:
        data = _read_json_bounded(self._cooldown_path, max_bytes=65_536)
        if not isinstance(data, dict):
            return
        now = time.time()
        loaded: dict[str, float] = {}
        for k, v in data.items():
            if isinstance(v, (int, float)) and (now - float(v)) < self.cooldown_s:
                loaded[str(k)] = float(v)
        self._cooldowns = loaded

    def _save_cooldowns(self) -> None:
        if not self.persist_cooldowns:
            return
        try:
            ensure_dirs(self.paths)
            now = time.time()
            pruned = {
                k: v
                for k, v in self._cooldowns.items()
                if (now - float(v)) < self.cooldown_s
            }
            atomic_json_write(str(self._cooldown_path), pruned)
        except OSError as exc:
            _omega_swallow("proactive_save_cooldowns", exc, hot=True)

    def should_interrupt(
        self,
        finding: Finding | Mapping[str, Any],
        *,
        now: float | None = None,
        record_cooldown: bool = True,
    ) -> InterruptDecision:
        dec = should_interrupt(
            finding,
            cooldown_registry=self._cooldowns,
            cooldown_s=self.cooldown_s,
            now=now,
            record_cooldown=record_cooldown,
        )
        if dec["action"] == "INTERRUPT" and record_cooldown and self.persist_cooldowns:
            self._save_cooldowns()
        return dec

    def _remaining_ms(self, deadline: float) -> float:
        return (deadline - time.perf_counter()) * 1000.0

    # ── Source 1: repeated_corrections ───────────────────────────────────────
    def _scan_repeated_corrections(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []
        state_dir = Path(self.paths.state_dir)

        # 1a. friction.jsonl repeated blocks/corrections
        friction_path = state_dir / "friction.jsonl"
        if friction_path.is_file() and self._remaining_ms(deadline) > 5.0:
            rows = _read_jsonl_tail(friction_path)
            clusters: collections.Counter[tuple[str, str, str]] = collections.Counter()
            leak_clusters: collections.Counter[tuple[str, str, str]] = collections.Counter()
            for r in rows:
                conv = str(r.get("conv") or "")
                if _SYNTHETIC_CONV_RE.match(conv):
                    continue
                kind = str(r.get("kind") or "")
                aclass = str(r.get("action_class") or "")
                reason = str(r.get("reason") or "")
                cmd_prev = str(r.get("cmd_preview") or "")
                if not (kind in ("hook_block", "stop_block", "correction", "user_correction") or _CORRECTION_HINT_RE.search(reason)):
                    continue
                sig = (kind, aclass, reason[:80])
                if conv == "default" and not cmd_prev and _SYNTHETIC_DEFAULT_LEAK_RE.search(reason):
                    leak_clusters[sig] += 1
                else:
                    clusters[sig] += 1

            for (kind, aclass, reason_s), cnt in clusters.most_common(6):
                if cnt >= 3:
                    findings.append(
                        Finding(
                            source="repeated_corrections",
                            category="serious_regression",
                            title=f"Repeated {kind} correction/block ({cnt}x): {aclass or reason_s[:48]}",
                            summary=f"Observed {cnt} repeated {kind} events matching '{reason_s}' in friction.jsonl.",
                            severity="high" if cnt >= 4 else "medium",
                            verified=True,
                            evidence=(
                                f"file={friction_path}",
                                f"count={cnt}",
                                f"signature={kind}:{aclass}:{reason_s}",
                            ),
                            confidence=0.9,
                            dedupe_key=f"friction_corr:{kind}:{aclass}:{reason_s[:40]}",
                            metadata={"count": cnt, "kind": kind, "action_class": aclass},
                        )
                    )
            for (kind, aclass, reason_s), cnt in leak_clusters.most_common(3):
                if cnt >= 3:
                    findings.append(
                        Finding(
                            source="repeated_corrections",
                            category="repeated_corrections",
                            title=f"Synthetic policy-gate test trace in live friction ({cnt}x): {aclass}",
                            summary=f"Observed {cnt} default-conv test-probe blocks in {friction_path.name}; informational only.",
                            severity="low",
                            verified=True,
                            evidence=(f"file={friction_path}", f"count={cnt}", f"action_class={aclass}"),
                            confidence=0.75,
                            dedupe_key=f"friction_leak:{aclass}",
                            metadata={"count": cnt, "synthetic_leak": True},
                        )
                    )

        # 1b. evolution.db episodic_bank repeated failures/corrections
        evo_db = Path(self.paths.evolution_db)
        if self._remaining_ms(deadline) > 5.0 and evo_db.is_file():
            conn = _connect_ro(evo_db)
            if conn is not None:
                try:
                    if _table_exists(conn, "episodic_bank"):
                        rows = conn.execute(
                            "SELECT domain, outcome, goal, lesson FROM episodic_bank "
                            "WHERE lower(outcome) IN ('fail','failure','loss','corrected','regression') "
                            "ORDER BY ts DESC LIMIT ?",
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        ep_counts: collections.Counter[str] = collections.Counter()
                        ep_sample: dict[str, str] = {}
                        for row in rows:
                            dom = str(row["domain"] or "general")
                            ep_counts[dom] += 1
                            if dom not in ep_sample:
                                ep_sample[dom] = str(row["lesson"] or row["goal"] or "")[:90]
                        for dom, cnt in ep_counts.most_common(4):
                            if cnt >= 3:
                                findings.append(
                                    Finding(
                                        source="repeated_corrections",
                                        category="serious_regression",
                                        title=f"Repeated episodic failures in '{dom}' ({cnt}x)",
                                        summary=f"Episodic bank logged {cnt} failure/correction episodes in domain '{dom}'.",
                                        severity="high" if cnt >= 5 else "medium",
                                        verified=True,
                                        evidence=(
                                            f"db={evo_db}",
                                            f"domain={dom}",
                                            f"count={cnt}",
                                            f"sample={ep_sample[dom]}",
                                        ),
                                        confidence=0.85,
                                        dedupe_key=f"episodic_corr:{dom}",
                                        metadata={"count": cnt, "domain": dom},
                                    )
                                )
                except sqlite3.Error as exc:
                    _omega_swallow("proactive_episodic", exc, hot=True)
                finally:
                    conn.close()

        # 1c. raw_vault.db repeated correction / error events
        raw_db = Path(self.paths.omega_home) / "raw_vault.db"
        if self._remaining_ms(deadline) > 5.0 and raw_db.is_file():
            conn = _connect_ro(raw_db)
            if conn is not None:
                try:
                    if _table_exists(conn, "raw_events"):
                        rows = conn.execute(
                            "SELECT event_type, tool_name, err_text FROM raw_events "
                            "WHERE ok = 0 OR lower(event_type) LIKE '%correction%' "
                            "ORDER BY ts DESC LIMIT ?",
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        rv_counts: collections.Counter[tuple[str, str]] = collections.Counter()
                        for row in rows:
                            tname = str(row["tool_name"] or row["event_type"] or "unknown")
                            err_s = str(row["err_text"] or row["event_type"] or "")[:70]
                            if err_s:
                                rv_counts[(tname, err_s)] += 1
                        for (tname, err_s), cnt in rv_counts.most_common(4):
                            if cnt >= 4:
                                findings.append(
                                    Finding(
                                        source="repeated_corrections",
                                        category="serious_regression",
                                        title=f"Repeated raw_vault failure on {tname} ({cnt}x)",
                                        summary=f"Raw vault captured {cnt} matching failures on {tname}: {err_s}",
                                        severity="high",
                                        verified=True,
                                        evidence=(f"db={raw_db}", f"tool={tname}", f"count={cnt}", f"err={err_s}"),
                                        confidence=0.88,
                                        dedupe_key=f"raw_corr:{tname}:{err_s[:36]}",
                                        metadata={"count": cnt, "tool": tname},
                                    )
                                )
                except sqlite3.Error as exc:
                    _omega_swallow("proactive_raw_vault", exc, hot=True)
                finally:
                    conn.close()

        return findings[: self.max_findings_per_source]

    # ── Source 2: unfinished_missions ────────────────────────────────────────
    def _scan_unfinished_missions(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []
        now = time.time()
        state_dir = Path(self.paths.state_dir)

        # 2a. Iteration 13 MissionKernel DB (mission_kernel.db)
        mk_db = state_dir / "mission_kernel.db"
        if mk_db.is_file() and self._remaining_ms(deadline) > 5.0:
            conn = _connect_ro(mk_db)
            if conn is not None:
                try:
                    if _table_exists(conn, "missions"):
                        cols = _table_columns(conn, "missions")
                        rows = conn.execute(
                            "SELECT * FROM missions ORDER BY updated_at DESC LIMIT ?",
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        pending_approvals: dict[str, str] = {}
                        if _table_exists(conn, "approvals"):
                            arows = conn.execute(
                                "SELECT mission_id, summary FROM approvals WHERE status = 'PENDING' LIMIT ?",
                                (MAX_DB_ROWS,),
                            ).fetchall()
                            for ar in arows:
                                pending_approvals[str(ar["mission_id"])] = str(ar["summary"] or "approval_required")

                        for row in rows:
                            if self._remaining_ms(deadline) <= 2.0:
                                break
                            rdict = dict(row)
                            mid = str(rdict.get("mission_id") or "")
                            state = str(rdict.get("state") or "")
                            obj = str(rdict.get("objective") or "")[:120]
                            prio = int(rdict.get("priority") or 5)
                            tier = int(rdict.get("tier") or 0) if "tier" in cols else 0
                            eff_init = int(rdict.get("effect_initiated") or 0) if "effect_initiated" in cols else 0
                            lease_exp = float(rdict.get("lease_expires_at") or 0.0) if "lease_expires_at" in cols else 0.0
                            exec_fin = int(rdict.get("execution_finished") or 0) if "execution_finished" in cols else 0
                            obj_sat = int(rdict.get("objective_satisfied") or 0) if "objective_satisfied" in cols else 0
                            ev_ver = int(rdict.get("evidence_verified") or 0) if "evidence_verified" in cols else 0
                            updated_at = float(rdict.get("updated_at") or 0.0)

                            if state == "RECONCILING" or (eff_init == 1 and lease_exp > 0 and lease_exp < now and state == "ACTIVE"):
                                findings.append(
                                    Finding(
                                        source="unfinished_missions",
                                        category="decision_needing_owner",
                                        title=f"Mission {mid} requires effect reconciliation ({state})",
                                        summary=f"Consequential effect initiated on {mid} ('{obj}') requires reconciliation before retry.",
                                        severity="critical",
                                        verified=True,
                                        evidence=(
                                            f"db={mk_db}",
                                            f"mission_id={mid}",
                                            f"state={state}",
                                            f"effect_initiated={eff_init}",
                                        ),
                                        confidence=0.98,
                                        dedupe_key=f"mk_reconcile:{mid}",
                                        metadata={"mission_id": mid, "state": state},
                                    )
                                )
                            elif state == "WAITING_APPROVAL":
                                appr_note = pending_approvals.get(mid, "owner approval pending")
                                findings.append(
                                    Finding(
                                        source="unfinished_missions",
                                        category="decision_needing_owner",
                                        title=f"Mission {mid} awaiting owner approval",
                                        summary=f"Mission '{obj}' is paused in WAITING_APPROVAL: {appr_note[:100]}",
                                        severity="high",
                                        verified=True,
                                        evidence=(
                                            f"db={mk_db}",
                                            f"mission_id={mid}",
                                            "state=WAITING_APPROVAL",
                                            f"approval={appr_note[:80]}",
                                        ),
                                        confidence=0.95,
                                        dedupe_key=f"mk_approval:{mid}",
                                        metadata={"mission_id": mid, "state": state},
                                    )
                                )

                            dl_ts = _parse_deadline_ts(rdict.get("deadline")) if "deadline" in cols else None
                            if dl_ts is not None and state not in ("COMPLETED", "CANCELLED", "FAILED"):
                                hrs_left = (dl_ts - now) / 3600.0
                                if hrs_left <= 24.0:
                                    status_tag = "OVERDUE" if hrs_left < 0 else f"{hrs_left:.1f}h_left"
                                    findings.append(
                                        Finding(
                                            source="unfinished_missions",
                                            category="meaningful_deadline",
                                            title=f"Mission {mid} deadline {status_tag}",
                                            summary=f"Mission '{obj}' (state={state}) has deadline {rdict.get('deadline')} ({status_tag}).",
                                            severity="critical" if hrs_left <= 2.0 else "high",
                                            verified=True,
                                            evidence=(
                                                f"db={mk_db}",
                                                f"mission_id={mid}",
                                                f"deadline={rdict.get('deadline')}",
                                                f"state={state}",
                                            ),
                                            confidence=0.95,
                                            dedupe_key=f"mk_deadline:{mid}:{rdict.get('deadline')}",
                                            metadata={"mission_id": mid, "hours_left": round(hrs_left, 2)},
                                        )
                                    )

                            if (
                                (state == "VERIFIED" or (state == "COMPLETED" and (now - updated_at) <= 86400))
                                and exec_fin == 1
                                and obj_sat == 1
                                and ev_ver == 1
                                and (prio >= 7 or tier >= 1 or state == "VERIFIED")
                            ):
                                findings.append(
                                    Finding(
                                        source="unfinished_missions",
                                        category="completed_high_value_mission",
                                        title=f"High-value mission {mid} verified ({state})",
                                        summary=f"Mission '{obj}' passed execution, objective satisfaction, and evidence verification.",
                                        severity="medium",
                                        verified=True,
                                        evidence=(
                                            f"db={mk_db}",
                                            f"mission_id={mid}",
                                            f"state={state}",
                                            "flags=execution_finished+objective_satisfied+evidence_verified",
                                        ),
                                        confidence=0.92,
                                        dedupe_key=f"mk_done:{mid}:{state}",
                                        metadata={"mission_id": mid, "state": state, "priority": prio},
                                    )
                                )
                            elif state in ("ACTIVE", "BLOCKED") and updated_at > 0 and (now - updated_at) > 86400:
                                findings.append(
                                    Finding(
                                        source="unfinished_missions",
                                        category="unfinished_missions",
                                        title=f"Stale unfinished mission {mid} ({state})",
                                        summary=f"Mission '{obj}' untouched for {(now - updated_at) / 3600.0:.1f}h.",
                                        severity="low",
                                        verified=True,
                                        evidence=(f"db={mk_db}", f"mission_id={mid}", f"state={state}"),
                                        confidence=0.8,
                                        dedupe_key=f"mk_stale:{mid}",
                                    )
                                )
                except sqlite3.Error as exc:
                    _omega_swallow("proactive_mission_kernel", exc, hot=True)
                finally:
                    conn.close()

        # 2b. Legacy missions.db (mission.py schema)
        legacy_db = Path(self.paths.missions_db)
        if legacy_db.is_file() and legacy_db != mk_db and self._remaining_ms(deadline) > 5.0:
            conn = _connect_ro(legacy_db)
            if conn is not None:
                try:
                    if _table_exists(conn, "missions"):
                        rows = conn.execute(
                            "SELECT mission_id, objective, state, priority, updated_at FROM missions "
                            "WHERE state IN ('WAITING_APPROVAL', 'BLOCKED', 'ACTIVE') "
                            "ORDER BY updated_at DESC LIMIT ?",
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        for row in rows:
                            mid = str(row["mission_id"])
                            st = str(row["state"])
                            obj = str(row["objective"] or "")[:100]
                            if st == "WAITING_APPROVAL":
                                findings.append(
                                    Finding(
                                        source="unfinished_missions",
                                        category="decision_needing_owner",
                                        title=f"Legacy mission {mid} awaiting approval",
                                        summary=f"Mission '{obj}' is in WAITING_APPROVAL.",
                                        severity="high",
                                        verified=True,
                                        evidence=(f"db={legacy_db}", f"mission_id={mid}", "state=WAITING_APPROVAL"),
                                        confidence=0.9,
                                        dedupe_key=f"legacy_appr:{mid}",
                                    )
                                )
                            elif (now - float(row["updated_at"] or 0)) > 86400:
                                findings.append(
                                    Finding(
                                        source="unfinished_missions",
                                        category="unfinished_missions",
                                        title=f"Unfinished legacy mission {mid} ({st})",
                                        summary=f"Mission '{obj}' remains in {st}.",
                                        severity="low",
                                        verified=True,
                                        evidence=(f"db={legacy_db}", f"mission_id={mid}", f"state={st}"),
                                        confidence=0.75,
                                        dedupe_key=f"legacy_stale:{mid}",
                                    )
                                )
                except sqlite3.Error as exc:
                    _omega_swallow("proactive_legacy_missions", exc, hot=True)
                finally:
                    conn.close()

        # 2c. State JSON queue fallback (mission_queue.json / exocortex_queue.json / missions.json)
        for qname in ("mission_queue.json", "exocortex_queue.json", "missions.json"):
            if self._remaining_ms(deadline) <= 3.0:
                break
            for parent in (state_dir, Path(self.paths.omega_home)):
                qpath = parent / qname
                data = _read_json_bounded(qpath)
                if not data:
                    continue
                items = data.get("missions", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for item in items[:50]:
                    if not isinstance(item, dict):
                        continue
                    st = str(item.get("status") or item.get("state") or "").lower()
                    mid = str(item.get("mission_id") or item.get("id") or "unknown")
                    if st in ("escalated", "waiting_approval"):
                        findings.append(
                            Finding(
                                source="unfinished_missions",
                                category="decision_needing_owner",
                                title=f"Queued mission {mid} requires owner decision ({st})",
                                summary=str(item.get("objective") or item.get("title") or st)[:120],
                                severity="high",
                                verified=True,
                                evidence=(f"file={qpath}", f"mission_id={mid}", f"status={st}"),
                                confidence=0.88,
                                dedupe_key=f"json_q:{mid}:{st}",
                            )
                        )
                    elif st in ("queued", "in_progress"):
                        findings.append(
                            Finding(
                                source="unfinished_missions",
                                category="unfinished_missions",
                                title=f"Queued mission {mid} ({st})",
                                summary=str(item.get("objective") or item.get("title") or st)[:120],
                                severity="low",
                                verified=True,
                                evidence=(f"file={qpath}", f"mission_id={mid}", f"status={st}"),
                                confidence=0.75,
                                dedupe_key=f"json_q_open:{mid}",
                            )
                        )

        return findings[: self.max_findings_per_source]

    # ── Source 3: recurring_failures ─────────────────────────────────────────
    def _scan_recurring_failures(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []
        state_dir = Path(self.paths.state_dir)
        sig_counts: collections.Counter[tuple[str, str]] = collections.Counter()
        sig_samples: dict[tuple[str, str], dict[str, Any]] = {}

        # 3a. errors.jsonl
        err_path = state_dir / "errors.jsonl"
        if err_path.is_file() and self._remaining_ms(deadline) > 5.0:
            for r in _read_jsonl_tail(err_path):
                conv = str(r.get("conv") or "")
                if _SYNTHETIC_CONV_RE.match(conv):
                    continue
                tag = str(r.get("tag") or r.get("kind") or "error")
                msg = str(r.get("msg") or r.get("reason") or r.get("type") or "")[:80]
                sig = (str(err_path), f"{tag}:{msg}")
                sig_counts[sig] += 1
                if sig not in sig_samples:
                    sig_samples[sig] = {"tag": tag, "msg": msg, "last_ts": r.get("ts")}

        # 3b. friction.jsonl tool errors / timeouts
        friction_path = state_dir / "friction.jsonl"
        if friction_path.is_file() and self._remaining_ms(deadline) > 5.0:
            for r in _read_jsonl_tail(friction_path):
                conv = str(r.get("conv") or "")
                if _SYNTHETIC_CONV_RE.match(conv):
                    continue
                kind = str(r.get("kind") or "")
                if kind not in ("tool_error", "tool_timeout", "daemon_error", "error"):
                    continue
                tool = str(r.get("tool") or "general")
                reason = str(r.get("reason") or "")[:80]
                sig = (str(friction_path), f"{kind}:{tool}:{reason}")
                sig_counts[sig] += 1
                if sig not in sig_samples:
                    sig_samples[sig] = {"tag": f"{kind}:{tool}", "msg": reason, "last_ts": r.get("ts")}

        for (src_file, sig_txt), cnt in sig_counts.most_common(8):
            meta = sig_samples[(src_file, sig_txt)]
            is_crit = bool(_CRITICAL_ERR_RE.search(sig_txt))
            if cnt >= 5 or (cnt >= 3 and is_crit):
                findings.append(
                    Finding(
                        source="recurring_failures",
                        category="serious_regression",
                        title=f"Recurring failure ({cnt}x): {meta['tag']}",
                        summary=f"{cnt} occurrences of '{sig_txt[:100]}' recorded in {Path(src_file).name}.",
                        severity="critical" if cnt >= 10 else "high",
                        verified=True,
                        evidence=(f"file={src_file}", f"signature={sig_txt}", f"count={cnt}"),
                        confidence=0.93,
                        dedupe_key=f"rec_fail:{sig_txt[:64]}",
                        metadata={"count": cnt, "tag": meta["tag"]},
                    )
                )
            elif cnt >= 2:
                findings.append(
                    Finding(
                        source="recurring_failures",
                        category="recurring_failures",
                        title=f"Low-count failure ({cnt}x): {meta['tag']}",
                        summary=f"Minor repeat ({cnt}x) of '{sig_txt[:90]}'.",
                        severity="low",
                        verified=True,
                        evidence=(f"file={src_file}", f"signature={sig_txt}", f"count={cnt}"),
                        confidence=0.75,
                        dedupe_key=f"rec_fail_low:{sig_txt[:64]}",
                        metadata={"count": cnt},
                    )
                )

        return findings[: self.max_findings_per_source]

    # ── Source 4: lost_capabilities ──────────────────────────────────────────
    def _scan_lost_capabilities(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []
        state_dir = Path(self.paths.state_dir)

        # 4a. Core toolchain binaries (must exist)
        for core_bin in ("python3", "git"):
            if shutil.which(core_bin) is None:
                findings.append(
                    Finding(
                        source="lost_capabilities",
                        category="serious_regression",
                        title=f"Core binary missing from PATH: {core_bin}",
                        summary=f"Required binary '{core_bin}' was not found via shutil.which().",
                        severity="critical",
                        verified=True,
                        evidence=(f"shutil.which({core_bin})=None", f"PATH={os.environ.get('PATH', '')[:120]}"),
                        confidence=0.99,
                        dedupe_key=f"missing_core_bin:{core_bin}",
                    )
                )

        # 4b. Compare against baseline_audit.json or live_tools_manifest.txt if present
        ba_path = state_dir / "baseline_audit.json"
        ba_data = _read_json_bounded(ba_path)
        if isinstance(ba_data, dict):
            for fg in (ba_data.get("false_greens") or [])[:5]:
                findings.append(
                    Finding(
                        source="lost_capabilities",
                        category="serious_regression",
                        title=f"Baseline audit false-green/capability failure: {str(fg)[:60]}",
                        summary=f"Cached baseline_audit.json reported false_green: {fg}",
                        severity="high",
                        verified=True,
                        evidence=(f"file={ba_path}", f"false_green={fg}"),
                        confidence=0.92,
                        dedupe_key=f"ba_fg:{str(fg)[:48]}",
                    )
                )

        manifest_path = state_dir / "live_tools_manifest.txt"
        if manifest_path.is_file() and self._remaining_ms(deadline) > 5.0:
            lines = _read_tail_lines(manifest_path, max_bytes=16_384, max_lines=60)
            for ln in lines:
                stripped = ln.strip()
                if not stripped or stripped.startswith("<"):
                    continue
                if stripped.startswith("FREE ($0):"):
                    continue
                # Explicit capability marker e.g. "bin:ruff" or "binary=ruff" if manifest uses it
                m_bin = re.match(r"^(?:bin|binary)[:=]\s*([a-zA-Z0-9_.-]+)", stripped)
                if m_bin:
                    bname = m_bin.group(1)
                    if shutil.which(bname) is None:
                        findings.append(
                            Finding(
                                source="lost_capabilities",
                                category="serious_regression",
                                title=f"Previously manifested binary missing: {bname}",
                                summary=f"Binary '{bname}' listed in live_tools_manifest.txt is no longer on PATH.",
                                severity="high",
                                verified=True,
                                evidence=(f"file={manifest_path}", f"shutil.which({bname})=None"),
                                confidence=0.92,
                                dedupe_key=f"lost_bin:{bname}",
                            )
                        )

        # 4c. workforce_qualifications.json degraded / unavailable previously-qualified routes
        wq_path = state_dir / "workforce_qualifications.json"
        wq_data = _read_json_bounded(wq_path)
        if isinstance(wq_data, dict):
            routes = wq_data.get("routes") if isinstance(wq_data.get("routes"), dict) else wq_data
            if isinstance(routes, dict):
                for rname, rinfo in routes.items():
                    if not isinstance(rinfo, dict):
                        continue
                    was_q = bool(rinfo.get("previously_qualified") or rinfo.get("expected_available"))
                    now_avail = rinfo.get("available", True)
                    now_qual = rinfo.get("qualified", True)
                    if was_q and (not now_avail or not now_qual):
                        findings.append(
                            Finding(
                                source="lost_capabilities",
                                category="serious_regression",
                                title=f"Lost workforce route capability: {rname}",
                                summary=f"Previously qualified route '{rname}' is now available={now_avail}, qualified={now_qual}.",
                                severity="high",
                                verified=True,
                                evidence=(
                                    f"file={wq_path}",
                                    f"route={rname}",
                                    f"available={now_avail}",
                                    f"qualified={now_qual}",
                                ),
                                confidence=0.92,
                                dedupe_key=f"lost_route:{rname}",
                            )
                        )

        # 4d. organism.db subsystem failure streak
        org_db = state_dir / "organism.db"
        if org_db.is_file() and self._remaining_ms(deadline) > 5.0:
            conn = _connect_ro(org_db)
            if conn is not None:
                try:
                    if _table_exists(conn, "subsystem_outcomes"):
                        rows = conn.execute(
                            "SELECT subsystem, outcome, COUNT(*) AS cnt FROM subsystem_outcomes "
                            "GROUP BY subsystem, outcome LIMIT ?",
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        totals: collections.Counter[str] = collections.Counter()
                        fails: collections.Counter[str] = collections.Counter()
                        for r in rows:
                            sub = str(r["subsystem"])
                            c = int(r["cnt"])
                            totals[sub] += c
                            if str(r["outcome"]).lower() in ("fail", "failure", "error"):
                                fails[sub] += c
                        for sub, fcnt in fails.items():
                            tot = totals[sub]
                            if fcnt >= 5 and tot > 0 and (fcnt / tot) >= 0.6:
                                findings.append(
                                    Finding(
                                        source="lost_capabilities",
                                        category="serious_regression",
                                        title=f"Subsystem '{sub}' degraded ({fcnt}/{tot} failures)",
                                        summary=f"Organism telemetry shows {fcnt}/{tot} failure outcomes for '{sub}'.",
                                        severity="high",
                                        verified=True,
                                        evidence=(f"db={org_db}", f"subsystem={sub}", f"failures={fcnt}/{tot}"),
                                        confidence=0.88,
                                        dedupe_key=f"org_degraded:{sub}",
                                    )
                                )
                except sqlite3.Error as exc:
                    _omega_swallow("proactive_organism", exc, hot=True)
                finally:
                    conn.close()

        # 4e. Non-blocking local service check (only inspects ports actually listening)
        if self._remaining_ms(deadline) > 120.0:
            for port in (8888, 3050, 8080):
                if self._remaining_ms(deadline) <= 40.0:
                    break
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                        sock.settimeout(0.05)
                        if sock.connect_ex(("127.0.0.1", port)) == 0:
                            sock.sendall(b"GET /health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
                            raw_resp = sock.recv(1024).decode("utf-8", errors="replace")
                            if "503" in raw_resp.splitlines()[0] if raw_resp else False:
                                findings.append(
                                    Finding(
                                        source="lost_capabilities",
                                        category="lost_capabilities",
                                        title=f"Local service :{port} reporting 503 degraded",
                                        summary=f"Port 127.0.0.1:{port} /health returned HTTP 503.",
                                        severity="low",
                                        verified=True,
                                        evidence=(f"tcp://127.0.0.1:{port}/health", "http_status=503"),
                                        confidence=0.9,
                                        dedupe_key=f"svc_503:{port}",
                                    )
                                )
                except OSError:
                    continue

        return findings[: self.max_findings_per_source]

    # ── Source 5: new_free_resources ─────────────────────────────────────────
    def _scan_new_free_resources(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []
        state_dir = Path(self.paths.state_dir)

        known_path = state_dir / "known_free_resources.json"
        known_raw = _read_json_bounded(known_path)
        has_baseline = isinstance(known_raw, (list, dict))
        known_set: set[str] = set()
        if isinstance(known_raw, list):
            known_set = {str(x).strip() for x in known_raw if str(x).strip()}
        elif isinstance(known_raw, dict):
            known_set = {str(x).strip() for x in (known_raw.get("models") or known_raw.get("routes") or []) if str(x).strip()}

        # 5a. Check workforce_qualifications.json for newly qualified $0 routes
        wq_path = state_dir / "workforce_qualifications.json"
        wq_data = _read_json_bounded(wq_path)
        if isinstance(wq_data, dict) and self._remaining_ms(deadline) > 3.0:
            routes = wq_data.get("routes") if isinstance(wq_data.get("routes"), dict) else wq_data
            if isinstance(routes, dict):
                for rname, rinfo in routes.items():
                    if not isinstance(rinfo, dict):
                        continue
                    avail = bool(rinfo.get("available"))
                    qual = bool(rinfo.get("qualified"))
                    cost = float(rinfo.get("cost_usd", 0.0) or 0.0)
                    newly_flag = bool(rinfo.get("newly_discovered") or rinfo.get("unused"))
                    if avail and qual and cost == 0.0 and ((has_baseline and rname not in known_set) or newly_flag):
                        findings.append(
                            Finding(
                                source="new_free_resources",
                                category="material_verified_discovery",
                                title=f"New qualified $0 workforce route available: {rname}",
                                summary=f"Verified $0 route '{rname}' passed qualification and is ready for dispatch.",
                                severity="medium",
                                verified=True,
                                evidence=(
                                    f"file={wq_path}",
                                    f"route={rname}",
                                    "available=True",
                                    "qualified=True",
                                    "cost_usd=0.0",
                                ),
                                confidence=0.92,
                                dedupe_key=f"new_free_route:{rname}",
                                metadata={"route": rname, "score": rinfo.get("score")},
                            )
                        )

        # 5b. Check free_models_cache.json / free_compute.json for verified new free models
        for fname in ("free_models_cache.json", "free_compute.json"):
            if self._remaining_ms(deadline) <= 3.0:
                break
            fpath = state_dir / fname
            if not fpath.is_file():
                fpath = Path(self.paths.omega_home) / fname
            cdata = _read_json_bounded(fpath)
            if not isinstance(cdata, dict):
                continue
            models = cdata.get("free_models") or cdata.get("models") or []
            if isinstance(models, list):
                for m in models[:50]:
                    if isinstance(m, dict):
                        mid = str(m.get("id") or m.get("model") or "").strip()
                        verified_live = bool(m.get("verified", False))
                    else:
                        mid = str(m).strip()
                        verified_live = False
                    if not mid:
                        continue
                    if (has_baseline and mid not in known_set) and verified_live:
                        findings.append(
                            Finding(
                                source="new_free_resources",
                                category="material_verified_discovery",
                                title=f"New verified $0 model discovered: {mid}",
                                summary=f"Free model '{mid}' found in {fpath.name} with verified status.",
                                severity="medium",
                                verified=True,
                                evidence=(f"file={fpath}", f"model={mid}", "verified=True"),
                                confidence=0.9,
                                dedupe_key=f"new_free_model:{mid}",
                            )
                        )

        # 5c. Inventory check against omega_core.free_compute (informational only)
        if not findings and self._remaining_ms(deadline) > 3.0:
            try:
                from omega_core import free_compute as _fc

                pool = tuple(getattr(_fc, "OPENCODE_FREE_POOL", ()))
                if pool:
                    findings.append(
                        Finding(
                            source="new_free_resources",
                            category="new_free_resources",
                            title=f"Configured $0 free compute pool ({len(pool)} models)",
                            summary=f"Active free_compute roster contains {len(pool)} configured $0 models.",
                            severity="info",
                            verified=True,
                            evidence=(f"pool_count={len(pool)}", f"primary={pool[0]}"),
                            confidence=0.95,
                            dedupe_key="free_pool_inventory",
                        )
                    )
            except Exception as exc:
                _omega_swallow("proactive_free_compute", exc, hot=True)

        return findings[: self.max_findings_per_source]

    # ── Source 6: expensive_loops ────────────────────────────────────────────
    def _scan_expensive_loops(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []
        state_dir = Path(self.paths.state_dir)

        # 6a. Repeated identical calls in audit_chain.jsonl
        audit_path = Path(self.paths.audit_log)
        if audit_path.is_file() and self._remaining_ms(deadline) > 5.0:
            rows = _read_jsonl_tail(audit_path)
            streak = 1
            prev_sig: tuple[str, str] | None = None
            max_streaks: dict[tuple[str, str], int] = {}
            call_counts: collections.Counter[tuple[str, str]] = collections.Counter()
            for r in rows:
                tool = str(r.get("tool") or "")
                chash = str(r.get("cmd_hash") or r.get("cmd_preview") or "")[:64]
                if not tool or not chash:
                    prev_sig = None
                    streak = 1
                    continue
                sig = (tool, chash)
                call_counts[sig] += 1
                if sig == prev_sig:
                    streak += 1
                    if streak > max_streaks.get(sig, 0):
                        max_streaks[sig] = streak
                else:
                    prev_sig = sig
                    streak = 1

            for sig, st_len in sorted(max_streaks.items(), key=lambda kv: kv[1], reverse=True)[:4]:
                tool, chash = sig
                if st_len >= 5:
                    findings.append(
                        Finding(
                            source="expensive_loops",
                            category="serious_regression",
                            title=f"Redundant consecutive loop on {tool} ({st_len}x)",
                            summary=f"audit_chain.jsonl shows {st_len} consecutive identical calls to '{tool}' ({chash}).",
                            severity="high",
                            verified=True,
                            evidence=(f"file={audit_path}", f"tool={tool}", f"cmd_hash={chash}", f"streak={st_len}"),
                            confidence=0.92,
                            dedupe_key=f"loop_streak:{tool}:{chash}",
                            metadata={"streak": st_len, "total": call_counts[sig]},
                        )
                    )

        # 6b. High-latency repeated events in friction.jsonl
        friction_path = state_dir / "friction.jsonl"
        if friction_path.is_file() and self._remaining_ms(deadline) > 5.0:
            slow_counts: collections.Counter[str] = collections.Counter()
            slow_ms: collections.Counter[str] = collections.Counter()
            for r in _read_jsonl_tail(friction_path):
                conv = str(r.get("conv") or "")
                if _SYNTHETIC_CONV_RE.match(conv):
                    continue
                ems = float(r.get("elapsed_ms") or 0.0)
                if ems >= 2500.0:
                    key = f"{r.get('tool') or r.get('kind') or 'op'}"
                    slow_counts[key] += 1
                    slow_ms[key] += int(ems)
            for key, cnt in slow_counts.most_common(4):
                total_ms = slow_ms[key]
                if cnt >= 3 and total_ms >= 10_000:
                    findings.append(
                        Finding(
                            source="expensive_loops",
                            category="serious_regression",
                            title=f"High-latency loop on {key} ({cnt}x, {total_ms}ms total)",
                            summary=f"{cnt} slow invocations (>=2500ms) on '{key}' consumed {total_ms}ms.",
                            severity="high",
                            verified=True,
                            evidence=(f"file={friction_path}", f"tool={key}", f"count={cnt}", f"total_ms={total_ms}"),
                            confidence=0.9,
                            dedupe_key=f"slow_loop:{key}",
                            metadata={"count": cnt, "total_ms": total_ms},
                        )
                    )

        return findings[: self.max_findings_per_source]

    # ── Source 7: contradictions ─────────────────────────────────────────────
    def _scan_contradictions(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []

        # 7a. pinned_constraints.json internal contradiction checks
        pins_path = Path(self.paths.pinned_constraints)
        pins_data = _read_json_bounded(pins_path)
        pins: list[str] = []
        if isinstance(pins_data, list):
            pins = [str(x).strip() for x in pins_data if str(x).strip()]

        if pins and self._remaining_ms(deadline) > 4.0:
            # Check conflicting GEL principal floor numbers
            gel_vals: dict[int, str] = {}
            for p in pins:
                m = re.search(r"(\d[\d,]*)\s*(?:k\s*)?gel\s+principal|\bprincipal[^\n]{0,25}?(\d[\d,]*)\s*gel", p, re.I)
                if m:
                    raw_num = (m.group(1) or m.group(2) or "").replace(",", "")
                    if raw_num.isdigit():
                        val = int(raw_num)
                        if "k" in m.group(0).lower() and val < 100:
                            val *= 1000
                        gel_vals[val] = p[:90]
            if len(gel_vals) > 1:
                findings.append(
                    Finding(
                        source="contradictions",
                        category="decision_needing_owner",
                        title=f"Conflicting GEL principal floor constraints: {sorted(gel_vals.keys())}",
                        summary=f"pinned_constraints.json contains conflicting GEL principal values: {sorted(gel_vals.keys())}.",
                        severity="critical",
                        verified=True,
                        evidence=tuple([f"file={pins_path}"] + [f"{k}_GEL: {v}" for k, v in sorted(gel_vals.items())]),
                        confidence=0.95,
                        dedupe_key=f"pin_gel_conflict:{sorted(gel_vals.keys())}",
                    )
                )

            # Check opposing mode / policy directives (e.g. $0 free-only vs allow paid spend)
            has_zero_spend = any(re.search(r"\b(?:\$0|zero[- ]spend|free[- ]only)\b", p, re.I) for p in pins)
            has_paid_allow = any(re.search(r"\b(?:allow\s+paid|paid\s+api\s+approved|spend\s+unlimited)\b", p, re.I) for p in pins)
            if has_zero_spend and has_paid_allow:
                findings.append(
                    Finding(
                        source="contradictions",
                        category="decision_needing_owner",
                        title="Conflicting spend constraints in pinned_constraints.json",
                        summary="Found both zero-spend/free-only and paid-spend-allowed constraints.",
                        severity="high",
                        verified=True,
                        evidence=(f"file={pins_path}", "zero_spend=True", "paid_allow=True"),
                        confidence=0.92,
                        dedupe_key="pin_spend_conflict",
                    )
                )

        # 7b. omega_vault.db active contradicts edges & conflicting verified evidence
        vault_db = Path(self.paths.vault_db)
        if vault_db.is_file() and self._remaining_ms(deadline) > 5.0:
            conn = _connect_ro(vault_db)
            if conn is not None:
                try:
                    if _table_exists(conn, "memory_edges") and _table_exists(conn, "memories"):
                        rows = conn.execute(
                            """
                            SELECT e.src_key, e.dst_key, m1.text AS src_text, m2.text AS dst_text
                            FROM memory_edges e
                            JOIN memories m1 ON m1.key = e.src_key
                            JOIN memories m2 ON m2.key = e.dst_key
                            WHERE e.rel = 'contradicts'
                              AND m1.status = 'active'
                              AND m2.status = 'active'
                            LIMIT ?
                            """,
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        for r in rows[:5]:
                            sk = str(r["src_key"])
                            dk = str(r["dst_key"])
                            findings.append(
                                Finding(
                                    source="contradictions",
                                    category="decision_needing_owner",
                                    title=f"Active memory contradiction: {sk} vs {dk}",
                                    summary=(
                                        f"Active memories '{sk}' and '{dk}' are linked by a 'contradicts' edge "
                                        "without either being superseded/revoked."
                                    ),
                                    severity="high",
                                    verified=True,
                                    evidence=(
                                        f"db={vault_db}",
                                        f"edge={sk}-contradicts->{dk}",
                                        f"src={str(r['src_text'])[:70]}",
                                        f"dst={str(r['dst_text'])[:70]}",
                                    ),
                                    confidence=0.95,
                                    dedupe_key=f"mem_contradicts:{':'.join(sorted((sk, dk)))}",
                                )
                            )

                    if _table_exists(conn, "evidence"):
                        ev_rows = conn.execute(
                            """
                            SELECT claim_id,
                                   GROUP_CONCAT(DISTINCT support_type) AS types,
                                   COUNT(*) AS cnt
                            FROM evidence
                            WHERE claim_id != '' AND verification_status = 'verified'
                            GROUP BY claim_id
                            HAVING types LIKE '%supports%' AND types LIKE '%refutes%'
                            LIMIT ?
                            """,
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        for r in ev_rows[:5]:
                            cid = str(r["claim_id"])
                            findings.append(
                                Finding(
                                    source="contradictions",
                                    category="decision_needing_owner",
                                    title=f"Conflicting verified evidence on claim {cid}",
                                    summary=f"Evidence table has both verified 'supports' and 'refutes' entries for claim '{cid}'.",
                                    severity="high",
                                    verified=True,
                                    evidence=(f"db={vault_db}", f"claim_id={cid}", f"types={r['types']}"),
                                    confidence=0.93,
                                    dedupe_key=f"ev_conflict:{cid}",
                                )
                            )

                    # Active memories contradicting pinned constraints (e.g. /tmp or ez-bar or 2000 GEL breach)
                    if pins and _table_exists(conn, "memories"):
                        mem_rows = conn.execute(
                            "SELECT key, text FROM memories WHERE status = 'active' ORDER BY updated_at DESC LIMIT ?",
                            (MAX_DB_ROWS,),
                        ).fetchall()
                        ban_ez = any("no ez-bar" in p.lower() or "never suggest ez-bars" in p.lower() for p in pins)
                        ban_2k = any("2,000 gel" in p.lower() or "2000 gel" in p.lower() for p in pins)
                        for r in mem_rows:
                            mkey = str(r["key"])
                            mtxt = str(r["text"])
                            low = mtxt.lower()
                            if ban_ez and re.search(r"\buse\s+ez-?bar\b", low):
                                findings.append(
                                    Finding(
                                        source="contradictions",
                                        category="decision_needing_owner",
                                        title=f"Active memory '{mkey}' contradicts banned gym setup",
                                        summary=f"Memory '{mkey}' recommends EZ-bar despite pinned constraint.",
                                        severity="high",
                                        verified=True,
                                        evidence=(f"db={vault_db}", f"memory_key={mkey}", f"pin_file={pins_path}"),
                                        confidence=0.9,
                                        dedupe_key=f"mem_pin_ez:{mkey}",
                                    )
                                )
                            if ban_2k and re.search(r"\brisk\s+(?:the\s+)?2,?000\s*gel\b", low):
                                findings.append(
                                    Finding(
                                        source="contradictions",
                                        category="decision_needing_owner",
                                        title=f"Active memory '{mkey}' conflicts with 2,000 GEL floor",
                                        summary=f"Memory '{mkey}' conflicts with ring-fenced 2,000 GEL constraint.",
                                        severity="critical",
                                        verified=True,
                                        evidence=(f"db={vault_db}", f"memory_key={mkey}", f"pin_file={pins_path}"),
                                        confidence=0.95,
                                        dedupe_key=f"mem_pin_2k:{mkey}",
                                    )
                                )
                except sqlite3.Error as exc:
                    _omega_swallow("proactive_vault_contradictions", exc, hot=True)
                finally:
                    conn.close()

        return findings[: self.max_findings_per_source]

    # ── Source 8: active_project_changes ─────────────────────────────────────
    def _scan_active_project_changes(self, deadline: float) -> list[Finding]:
        findings: list[Finding] = []
        if not (self.repo_root / ".git").exists():
            return findings

        rem_s = self._remaining_ms(deadline) / 1000.0
        if rem_s <= 0.02:
            return findings

        git_timeout = max(0.05, min(0.35, rem_s * 0.45))

        # 8a. git status --porcelain (uncommitted drift & merge conflicts)
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.repo_root), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=git_timeout,
            )
            if proc.returncode == 0 and proc.stdout:
                lines = [ln for ln in proc.stdout.splitlines()[:200] if ln.strip()]
                conflicts = [ln for ln in lines if ln[:2] in _UNMERGED_GIT_CODES]
                if conflicts:
                    findings.append(
                        Finding(
                            source="active_project_changes",
                            category="decision_needing_owner",
                            title=f"Unresolved git merge conflicts ({len(conflicts)} files)",
                            summary=f"Repository has {len(conflicts)} unmerged files requiring resolution.",
                            severity="high",
                            verified=True,
                            evidence=(
                                f"repo={self.repo_root}",
                                f"conflict_count={len(conflicts)}",
                                f"first={conflicts[0][:80]}",
                            ),
                            confidence=0.98,
                            dedupe_key=f"git_conflict:{len(conflicts)}:{conflicts[0][:40]}",
                        )
                    )
                if lines:
                    findings.append(
                        Finding(
                            source="active_project_changes",
                            category="active_project_changes",
                            title=f"Uncommitted repository drift ({len(lines)} paths)",
                            summary=f"{len(lines)} uncommitted/untracked entries in {self.repo_root.name}.",
                            severity="low",
                            verified=True,
                            evidence=(f"repo={self.repo_root}", f"dirty_count={len(lines)}"),
                            confidence=0.95,
                            dedupe_key="git_dirty_tree",
                            metadata={"dirty_count": len(lines)},
                        )
                    )
        except (OSError, subprocess.SubprocessError) as exc:
            _omega_swallow("proactive_git_status", exc, hot=True)

        # 8b. Stale local branches (>14 days old, non-HEAD)
        rem_s = self._remaining_ms(deadline) / 1000.0
        if rem_s > 0.04:
            try:
                proc_b = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(self.repo_root),
                        "for-each-ref",
                        "--format=%(refname:short)\t%(committerdate:unix)\t%(HEAD)",
                        "refs/heads",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=max(0.04, min(0.25, rem_s * 0.5)),
                )
                if proc_b.returncode == 0 and proc_b.stdout:
                    now = time.time()
                    stale_branches: list[str] = []
                    for ln in proc_b.stdout.splitlines()[:80]:
                        parts = ln.split("\t")
                        if len(parts) < 3:
                            continue
                        bname, ts_s, head_mark = parts[0], parts[1], parts[2].strip()
                        if head_mark == "*" or bname in ("main", "master"):
                            continue
                        if ts_s.isdigit() and (now - int(ts_s)) > 14 * 86400:
                            stale_branches.append(bname)
                    if stale_branches:
                        findings.append(
                            Finding(
                                source="active_project_changes",
                                category="active_project_changes",
                                title=f"Stale git branches ({len(stale_branches)})",
                                summary=f"Non-HEAD branches >14d old: {', '.join(stale_branches[:5])}.",
                                severity="low",
                                verified=True,
                                evidence=(f"repo={self.repo_root}", f"branches={','.join(stale_branches[:5])}"),
                                confidence=0.9,
                                dedupe_key=f"git_stale_branches:{','.join(sorted(stale_branches[:5]))}",
                            )
                        )
            except (OSError, subprocess.SubprocessError) as exc:
                _omega_swallow("proactive_git_branches", exc, hot=True)

        return findings[: self.max_findings_per_source]

    def scan(
        self,
        *,
        sources: Sequence[str] | None = None,
        apply_gate: bool = True,
    ) -> dict[str, Any]:
        """Run bounded scan over requested (default all 8) signal sources."""
        t0 = time.perf_counter()
        deadline = t0 + (self.max_scan_ms / 1000.0)

        target_sources = tuple(sources) if sources is not None else SIGNAL_SOURCES
        dispatch = {
            "repeated_corrections": self._scan_repeated_corrections,
            "unfinished_missions": self._scan_unfinished_missions,
            "recurring_failures": self._scan_recurring_failures,
            "lost_capabilities": self._scan_lost_capabilities,
            "new_free_resources": self._scan_new_free_resources,
            "expensive_loops": self._scan_expensive_loops,
            "contradictions": self._scan_contradictions,
            "active_project_changes": self._scan_active_project_changes,
        }

        sources_scanned: list[str] = []
        sources_skipped: list[str] = []
        source_stats: dict[str, dict[str, Any]] = {}
        all_findings: list[dict[str, Any]] = []
        interrupts: list[dict[str, Any]] = []
        suppressed: list[dict[str, Any]] = []
        budget_exhausted = False

        for src in target_sources:
            if src not in dispatch:
                sources_skipped.append(src)
                source_stats[src] = {"ok": False, "error": "unknown_source", "count": 0, "ms": 0.0}
                continue

            if self.max_scan_ms <= 0.0 or self._remaining_ms(deadline) <= 1.0 or len(all_findings) >= self.max_total_findings:
                budget_exhausted = True
                sources_skipped.append(src)
                source_stats[src] = {"ok": True, "skipped": "budget_or_cap", "count": 0, "ms": 0.0}
                continue

            st0 = time.perf_counter()
            src_findings: list[Finding] = []
            err_msg = ""
            try:
                src_findings = dispatch[src](deadline)
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {str(exc)[:120]}"
                _omega_swallow(f"proactive_scan_{src}", exc)

            src_ms = round((time.perf_counter() - st0) * 1000.0, 2)
            sources_scanned.append(src)

            room = max(0, self.max_total_findings - len(all_findings))
            clipped = src_findings[: min(self.max_findings_per_source, room)]
            source_stats[src] = {
                "ok": not err_msg,
                "count": len(clipped),
                "ms": src_ms,
            }
            if err_msg:
                source_stats[src]["error"] = err_msg

            for f_obj in clipped:
                f_dict = f_obj.to_dict()
                if apply_gate:
                    dec = self.should_interrupt(f_obj)
                    f_dict["gate"] = dec.to_dict()
                    if dec["action"] == "INTERRUPT":
                        interrupts.append(f_dict)
                    else:
                        suppressed.append(f_dict)
                all_findings.append(f_dict)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": True,
            "elapsed_ms": elapsed_ms,
            "max_scan_ms": self.max_scan_ms,
            "within_budget": elapsed_ms <= max(self.max_scan_ms, 0.0),
            "budget_exhausted": budget_exhausted,
            "sources_scanned": sources_scanned,
            "sources_skipped": sources_skipped,
            "source_stats": source_stats,
            "findings_total": len(all_findings),
            "interrupt_count": len(interrupts),
            "suppressed_count": len(suppressed),
            "interrupts": interrupts,
            "suppressed": suppressed,
            "findings": all_findings,
            "repo_root": str(self.repo_root),
            "omega_home": self.paths.omega_home,
        }


def _create_selftest_fixture_root() -> Path:
    parent = os.environ.get("TMPDIR") or get_paths().tmpdir
    os.makedirs(parent, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="omega_proactive_selftest_", dir=parent))


def run_proactive_scanner_selftest() -> dict[str, Any]:
    """Run deterministic offline + live self-test proving Iteration 18 invariants."""
    t0 = time.perf_counter()
    checks: dict[str, Any] = {}
    failures: list[str] = []

    # 1. Strict Interrupt Gate unit proofs (INTERRUPT vs SUPPRESS + cooldown dedupe)
    gate_cd: dict[str, float] = {}
    f_reg = Finding(
        source="recurring_failures",
        category="serious_regression",
        title="Native parity check failed on write_file",
        summary="3 consecutive parity failures detected.",
        severity="high",
        verified=True,
        evidence=("file=errors.jsonl", "count=3"),
        dedupe_key="selftest_reg_1",
    )
    f_owner = Finding(
        source="unfinished_missions",
        category="decision_needing_owner",
        title="Mission M-42 awaiting approval",
        summary="Requires owner signoff before execution.",
        severity="high",
        verified=True,
        evidence=("db=mission_kernel.db", "mission_id=M-42", "state=WAITING_APPROVAL"),
        dedupe_key="selftest_owner_1",
    )
    f_deadline = Finding(
        source="unfinished_missions",
        category="meaningful_deadline",
        title="Mission M-43 due in 3h",
        summary="Deadline approaching.",
        severity="high",
        verified=True,
        evidence=("mission_id=M-43", "hours_left=3.0"),
        dedupe_key="selftest_dl_1",
    )
    f_discovery = Finding(
        source="new_free_resources",
        category="material_verified_discovery",
        title="New $0 route qualified",
        summary="Passed 10-axis gate.",
        severity="medium",
        verified=True,
        evidence=("route=opencode/new-free", "cost_usd=0.0"),
        dedupe_key="selftest_disc_1",
    )
    f_done = Finding(
        source="unfinished_missions",
        category="completed_high_value_mission",
        title="High-value mission M-99 verified",
        summary="All checks passed.",
        severity="medium",
        verified=True,
        evidence=("mission_id=M-99", "state=VERIFIED"),
        dedupe_key="selftest_done_1",
    )

    f_spec = Finding(
        source="new_free_resources",
        category="serious_regression",
        title="Maybe latency increased",
        summary="Unverified hunch.",
        severity="high",
        verified=False,
        is_speculative=True,
        evidence=(),
    )
    f_noise = Finding(
        source="active_project_changes",
        category="serious_regression",
        title="Minor whitespace diff",
        summary="Low severity noise.",
        severity="low",
        verified=True,
        evidence=("file=README.md",),
    )
    f_tip = Finding(
        source="new_free_resources",
        category="material_verified_discovery",
        title="Tip: keep commits small",
        summary="Generic advice.",
        severity="medium",
        verified=True,
        is_generic_tip=True,
        evidence=("advice=true",),
    )
    f_unauth = Finding(
        source="active_project_changes",
        category="routine_status",
        title="Routine status update",
        summary="Non-authorized category.",
        severity="high",
        verified=True,
        evidence=("status=ok",),
    )

    d_reg_1 = should_interrupt(f_reg, cooldown_registry=gate_cd, now=1000.0)
    d_reg_dup = should_interrupt(f_reg, cooldown_registry=gate_cd, now=1100.0)
    d_reg_after_cd = should_interrupt(f_reg, cooldown_registry=gate_cd, now=5000.0)
    d_owner = should_interrupt(f_owner, cooldown_registry=gate_cd, now=1000.0)
    d_dl = should_interrupt(f_deadline, cooldown_registry=gate_cd, now=1000.0)
    d_disc = should_interrupt(f_discovery, cooldown_registry=gate_cd, now=1000.0)
    d_done = should_interrupt(f_done, cooldown_registry=gate_cd, now=1000.0)
    d_spec = should_interrupt(f_spec, cooldown_registry=gate_cd, now=1000.0)
    d_noise = should_interrupt(f_noise, cooldown_registry=gate_cd, now=1000.0)
    d_tip = should_interrupt(f_tip, cooldown_registry=gate_cd, now=1000.0)
    d_unauth = should_interrupt(f_unauth, cooldown_registry=gate_cd, now=1000.0)

    gate_results = {
        "serious_regression": d_reg_1["action"],
        "duplicate_within_cooldown": d_reg_dup["action"],
        "after_cooldown_expiry": d_reg_after_cd["action"],
        "decision_needing_owner": d_owner["action"],
        "meaningful_deadline": d_dl["action"],
        "material_verified_discovery": d_disc["action"],
        "completed_high_value_mission": d_done["action"],
        "unverified_speculation": d_spec["action"],
        "low_severity_noise": d_noise["action"],
        "generic_tip": d_tip["action"],
        "unauthorized_category": d_unauth["action"],
    }
    expected_gate = {
        "serious_regression": "INTERRUPT",
        "duplicate_within_cooldown": "SUPPRESS",
        "after_cooldown_expiry": "INTERRUPT",
        "decision_needing_owner": "INTERRUPT",
        "meaningful_deadline": "INTERRUPT",
        "material_verified_discovery": "INTERRUPT",
        "completed_high_value_mission": "INTERRUPT",
        "unverified_speculation": "SUPPRESS",
        "low_severity_noise": "SUPPRESS",
        "generic_tip": "SUPPRESS",
        "unauthorized_category": "SUPPRESS",
    }
    for k, exp in expected_gate.items():
        if gate_results[k] != exp:
            failures.append(f"gate_mismatch:{k}:got={gate_results[k]}:expected={exp}")
    checks["interrupt_gate"] = {"ok": all(gate_results[k] == v for k, v in expected_gate.items()), "results": gate_results}

    # 2. Isolated 8-source sandbox test
    sandbox = _create_selftest_fixture_root()
    try:
        iso_home = sandbox / "omega_home"
        iso_repo = sandbox / "repo"
        iso_paths = get_paths(omega_home=str(iso_home))
        ensure_dirs(iso_paths)
        state_dir = Path(iso_paths.state_dir)

        # Populate repeated_corrections + expensive_loops in friction.jsonl
        friction_rows = [
            {"ts": int(time.time()), "conv": "chat_1", "kind": "hook_block", "action_class": "MODE_VIOLATION", "reason": "built_when_asked_plan", "elapsed_ms": 10.0, "cmd_preview": "write_file"},
            {"ts": int(time.time()), "conv": "chat_1", "kind": "hook_block", "action_class": "MODE_VIOLATION", "reason": "built_when_asked_plan", "elapsed_ms": 10.0, "cmd_preview": "write_file"},
            {"ts": int(time.time()), "conv": "chat_1", "kind": "hook_block", "action_class": "MODE_VIOLATION", "reason": "built_when_asked_plan", "elapsed_ms": 10.0, "cmd_preview": "write_file"},
            {"ts": int(time.time()), "conv": "chat_1", "kind": "hook_slow", "tool": "research", "elapsed_ms": 4200.0, "reason": "slow_fetch"},
            {"ts": int(time.time()), "conv": "chat_1", "kind": "hook_slow", "tool": "research", "elapsed_ms": 4100.0, "reason": "slow_fetch"},
            {"ts": int(time.time()), "conv": "chat_1", "kind": "hook_slow", "tool": "research", "elapsed_ms": 4300.0, "reason": "slow_fetch"},
        ]
        (state_dir / "friction.jsonl").write_text("\n".join(json.dumps(x) for x in friction_rows) + "\n", encoding="utf-8")

        # Populate recurring_failures in errors.jsonl
        err_rows = [
            {"ts": int(time.time()), "tag": "parity_fail", "type": "RuntimeError", "msg": "native C parity mismatch"}
            for _ in range(5)
        ]
        (state_dir / "errors.jsonl").write_text("\n".join(json.dumps(x) for x in err_rows) + "\n", encoding="utf-8")

        # Populate audit_chain.jsonl for expensive_loops
        audit_rows = [
            {"ts": int(time.time()), "conv": "chat_1", "tool": "omni_fetch", "cmd_hash": "abc123loop", "ok": True}
            for _ in range(6)
        ]
        Path(iso_paths.audit_log).write_text("\n".join(json.dumps(x) for x in audit_rows) + "\n", encoding="utf-8")

        # Populate MissionKernel DB (unfinished_missions: WAITING_APPROVAL + deadline + VERIFIED)
        from omega_core.mission_kernel import MissionKernel

        mk = MissionKernel(iso_paths)
        m1 = mk.create_mission(
            original_request="Deploy fix",
            objective="Deploy verified patch",
            priority=8,
            deadline=datetime.datetime.fromtimestamp(time.time() + 7200, tz=datetime.UTC).isoformat(),
        )
        mk.transition_state(m1["mission_id"], "ACTIVE")
        mk.transition_state(m1["mission_id"], "WAITING_APPROVAL")

        m2 = mk.create_mission(original_request="High value mission", objective="Complete phase 2 audit", priority=9, tier=2)
        mk.transition_state(m2["mission_id"], "ACTIVE")
        mk.set_status_flags(m2["mission_id"], execution_finished=True, objective_satisfied=True, evidence_verified=True)
        mk.transition_state(m2["mission_id"], "VERIFIED")

        # Populate lost_capabilities & new_free_resources
        (state_dir / "known_free_resources.json").write_text(json.dumps(["opencode/old-free"]), encoding="utf-8")
        (state_dir / "workforce_qualifications.json").write_text(
            json.dumps({
                "routes": {
                    "opencode/brand-new-free": {"available": True, "qualified": True, "cost_usd": 0.0, "score": 0.94},
                    "local/broken-route": {"previously_qualified": True, "available": False, "qualified": False, "cost_usd": 0.0},
                }
            }),
            encoding="utf-8",
        )

        # Populate contradictions in pinned_constraints + omega_vault.db
        Path(iso_paths.pinned_constraints).write_text(
            json.dumps(["Never risk the ring-fenced 2,000 GEL principal.", "NO EZ-bar ever."]),
            encoding="utf-8",
        )
        vconn = sqlite3.connect(iso_paths.vault_db)
        vconn.executescript(
            """
            CREATE TABLE memories (key TEXT PRIMARY KEY, tags TEXT, text TEXT, authority TEXT, status TEXT, superseded_by TEXT, updated_at INTEGER, task_family TEXT, capability_ring INTEGER, origin_uri TEXT);
            CREATE TABLE memory_edges (src_key TEXT, rel TEXT, dst_key TEXT, weight REAL, created_at INTEGER, PRIMARY KEY (src_key, rel, dst_key));
            INSERT INTO memories VALUES ('pref_a', '', 'Prefer plan only', 'user_explicit', 'active', '', 1, 'global', 2, 'local://test');
            INSERT INTO memories VALUES ('pref_b', '', 'Always auto build', 'user_explicit', 'active', '', 1, 'global', 2, 'local://test');
            INSERT INTO memory_edges VALUES ('pref_a', 'contradicts', 'pref_b', 1.0, 1);
            """
        )
        vconn.commit()
        vconn.close()

        # Populate active_project_changes in tiny git repo
        iso_repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=str(iso_repo), check=True, timeout=5)
        (iso_repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.txt"], cwd=str(iso_repo), check=True, timeout=5)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "init"],
            cwd=str(iso_repo),
            check=True,
            timeout=5,
        )
        (iso_repo / "tracked.txt").write_text("modified drift\n", encoding="utf-8")

        scanner = ProactiveOpportunityScanner(paths=iso_paths, repo_root=iso_repo, max_scan_ms=1500.0)
        iso_report = scanner.scan()
        iso_srcs = set(iso_report["sources_scanned"])
        missing_srcs = [s for s in SIGNAL_SOURCES if s not in iso_srcs]
        if missing_srcs:
            failures.append(f"isolated_missing_sources:{missing_srcs}")
        if not iso_report["within_budget"]:
            failures.append(f"isolated_over_budget:{iso_report['elapsed_ms']}>{iso_report['max_scan_ms']}")
        if iso_report["interrupt_count"] < 5:
            failures.append(f"isolated_too_few_interrupts:{iso_report['interrupt_count']}")
        if iso_report["suppressed_count"] < 1:
            failures.append("isolated_expected_suppressed_drift_finding")

        # Duplicate scan on same scanner must suppress all previously interrupted alerts (zero spam!)
        iso_report_dup = scanner.scan()
        if iso_report_dup["interrupt_count"] != 0:
            failures.append(f"duplicate_scan_spammed_interrupts:{iso_report_dup['interrupt_count']}")

        checks["isolated_8source_scan"] = {
            "ok": not missing_srcs and iso_report["within_budget"] and iso_report["interrupt_count"] >= 5 and iso_report_dup["interrupt_count"] == 0,
            "elapsed_ms": iso_report["elapsed_ms"],
            "sources_scanned": len(iso_report["sources_scanned"]),
            "findings_total": iso_report["findings_total"],
            "interrupt_count": iso_report["interrupt_count"],
            "suppressed_count": iso_report["suppressed_count"],
            "duplicate_scan_interrupt_count": iso_report_dup["interrupt_count"],
        }

        # 3. Budget exhaustion check (0ms budget skips cleanly without blowing runtime)
        zero_scanner = ProactiveOpportunityScanner(paths=iso_paths, repo_root=iso_repo, max_scan_ms=0.0)
        zero_report = zero_scanner.scan()
        if not zero_report["budget_exhausted"] or len(zero_report["sources_skipped"]) != len(SIGNAL_SOURCES):
            failures.append("zero_budget_did_not_skip_all_sources")
        checks["budget_enforcement"] = {
            "ok": zero_report["budget_exhausted"] and len(zero_report["sources_skipped"]) == len(SIGNAL_SOURCES),
            "elapsed_ms": zero_report["elapsed_ms"],
            "sources_skipped": len(zero_report["sources_skipped"]),
        }
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(sandbox, ignore_errors=True)

    # 4. Live scan against current repo + OMEGA_HOME (strictly read-only, zero mutations)
    live_scanner = ProactiveOpportunityScanner(max_scan_ms=1500.0, persist_cooldowns=False)
    live_report = live_scanner.scan()
    if not live_report["ok"] or not live_report["within_budget"]:
        failures.append(f"live_scan_failed_or_over_budget:{live_report['elapsed_ms']}")
    if len(live_report["sources_scanned"]) != len(SIGNAL_SOURCES):
        failures.append(f"live_scan_missing_sources:{live_report['sources_skipped']}")
    checks["live_scan"] = {
        "ok": live_report["ok"] and live_report["within_budget"] and len(live_report["sources_scanned"]) == len(SIGNAL_SOURCES),
        "elapsed_ms": live_report["elapsed_ms"],
        "max_scan_ms": live_report["max_scan_ms"],
        "within_budget": live_report["within_budget"],
        "sources_scanned": live_report["sources_scanned"],
        "findings_total": live_report["findings_total"],
        "interrupt_count": live_report["interrupt_count"],
        "suppressed_count": live_report["suppressed_count"],
        "repo_root": live_report["repo_root"],
        "omega_home": live_report["omega_home"],
    }

    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": len(failures) == 0,
        "elapsed_ms": total_ms,
        "failures": failures,
        "checks": checks,
    }


def main() -> int:
    proof = run_proactive_scanner_selftest()
    print(json.dumps(proof, indent=2, ensure_ascii=False))
    return 0 if proof.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
