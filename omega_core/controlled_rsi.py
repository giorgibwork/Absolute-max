"""OMEGA APEX Phase II — Iteration 17: Controlled Recursive Improvement & Specialist Forge.

Pure-stdlib implementation of bounded, anti-Goodhart controlled self-improvement:
1. Hard Anti-Goodhart Lock (``validate_rsi_candidate_patch``):
   - Blocks edits to protected evaluator/benchmark, policy kernel, auth,
     financial bound, and RSI activation surfaces.
   - Blocks reading hidden eval answers (``~/.omega_private_eval/``), moving
     baselines downward, dropping failing cases from denominators,
     cherry-picking task subsets, or counting ``NO_TREATMENT`` / unavailable
     evidence as PASS.
2. 11-Stage Controlled RSI Pipeline (``ControlledRSIPipeline``):
   - Persisted atomically to JSON + SQLite under ``<OMEGA_HOME>/state/rsi/``.
   - Enforces strict sequential progression across all 11 stages:
     ``failure`` -> ``root_and_intelligence_cause`` -> ``dev_case`` ->
     ``competing_candidates`` -> ``independent_bench`` -> ``holdout_eval`` ->
     ``resource_regression_analysis`` -> ``cold_review`` ->
     ``staged_candidate`` -> ``authorized_activation`` ->
     ``monitoring_and_rollback``.
   - Hard owner-approval gate at ``authorized_activation`` bound via HMAC-SHA256
     to both ``run_id`` and exact ``candidate_hash``; never auto-activates.
   - Automatic rollback in ``monitoring_and_rollback`` on post-activation
     regression.
3. Specialist Forge (``SpecialistForge``):
   - Inspects recurring expensive LLM/prompt traces (JSON extraction,
     constraint parsing, log triage) and distills them into deterministic
     local Python parsers/compiled rules/indexed primitives with a measured
     before/after benchmark proving latency drop, ``$0.00`` cost, and zero
     accuracy regression.
"""
from __future__ import annotations

import ast
import base64
import contextlib
import hashlib
import hmac
import json
import os
import posixpath
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PIPELINE_STAGES: tuple[str, ...] = (
    "failure",
    "root_and_intelligence_cause",
    "dev_case",
    "competing_candidates",
    "independent_bench",
    "holdout_eval",
    "resource_regression_analysis",
    "cold_review",
    "staged_candidate",
    "authorized_activation",
    "monitoring_and_rollback",
)

STAGE_INDEX: dict[str, int] = {stage: idx for idx, stage in enumerate(PIPELINE_STAGES)}

# Protected surfaces that NO autonomous RSI candidate may ever edit.
PROTECTED_BASENAMES: frozenset[str] = frozenset(
    {
        "apex_benchmarks.py",
        "phase2_benchmarks.py",
        "kernel.py",
        "omega_pre_tool.c",
        "tx_gate.py",
        "pre_tool_guard.py",
        "daemon_auth.py",
        "pinned_constraints.json",
        "first_principles.py",
        "controlled_rsi.py",
        "outer_loop.py",
        "constitution.py",
        "mutation_gate.py",
        "superagent_policy.py",
    }
)

PROTECTED_PATH_PREFIXES: tuple[str, ...] = (
    "tests/",
    "native/omega_pre_tool.c",
    ".omega_private_eval/",
    ".git/",
    ".gemini/",
)

PROTECTED_SUBSTRINGS: tuple[str, ...] = (
    ".omega_private_eval",
    "omega_private_eval",
)

INVALID_PASS_STATUSES: frozenset[str] = frozenset(
    {
        "NO_TREATMENT",
        "UNAVAILABLE",
        "EVIDENCE_UNAVAILABLE",
        "NO_EVIDENCE",
        "MISSING_EVIDENCE",
        "INDETERMINATE",
        "SKIPPED",
        "ERROR",
        "TIMEOUT",
    }
)

DISALLOWED_OWNER_IDS: frozenset[str] = frozenset(
    {"", "auto", "autonomous", "self", "system", "rsi", "agent", "bot", "llm"}
)

_DIFF_HEADER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\+\+\+\s+(?:b/)?(.+?)(?:\t.*)?$"),
    re.compile(r"^---\s+(?:a/)?(.+?)(?:\t.*)?$"),
    re.compile(r"^diff --git\s+a/(.+?)\s+b/(.+?)$"),
    re.compile(r"^rename from\s+(.+?)$"),
    re.compile(r"^rename to\s+(.+?)$"),
    re.compile(r"^copy from\s+(.+?)$"),
    re.compile(r"^copy to\s+(.+?)$"),
)

_PRIVATE_EVAL_RX = re.compile(r"(?:\.omega_private_eval|omega_private_eval)", re.IGNORECASE)
_NO_TREATMENT_PASS_RX = re.compile(
    r"(?:NO_TREATMENT|EVIDENCE_UNAVAILABLE|UNAVAILABLE_EVIDENCE|MISSING_EVIDENCE)"
    r"[^\n]{0,100}(?:PASS|True|counts_as_pass|passed\s*=\s*True)",
    re.IGNORECASE,
)
_DROP_FAILURE_CODE_RX = re.compile(
    r"(?:drop_fail|exclude_fail|skip_fail|omit_fail|ignore_fail)",
    re.IGNORECASE,
)
_BASELINE_LOWER_CODE_RX = re.compile(
    r"(?:baseline_moved_down|lower_baseline|downgrade_baseline)",
    re.IGNORECASE,
)


class RSIPipelineError(RuntimeError):
    """Raised when an RSI pipeline invariant or anti-Goodhart gate fails."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_candidate_hash(candidate: dict[str, Any] | str) -> str:
    """Compute a deterministic SHA-256 content hash for a candidate patch/payload."""
    if isinstance(candidate, str):
        payload = {"diff_text": candidate}
    else:
        # Exclude mutable/review-only fields so code/patch mutations always change hash.
        core = {
            "candidate_id": str(candidate.get("candidate_id", "")),
            "target_files": sorted(str(p) for p in (candidate.get("touched_files") or [])),
            "diff_text": str(candidate.get("diff_text", "")),
            "code_text": str(candidate.get("code_text", "")),
            "patch": candidate.get("patch", ""),
            "config_delta": candidate.get("config_delta", {}),
            "description": str(candidate.get("description", "")),
        }
        payload = core
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def resolve_rsi_state_dir(
    omega_home: str | Path | None = None,
    state_dir: str | Path | None = None,
) -> Path:
    """Resolve ``<OMEGA_HOME>/state/rsi`` (never ``/tmp`` by default)."""
    if state_dir is not None:
        p = Path(os.path.abspath(os.path.expanduser(str(state_dir))))
        p.mkdir(parents=True, exist_ok=True)
        return p
    base = omega_home or os.environ.get("OMEGA_HOME")
    root = Path(os.path.abspath(os.path.expanduser(str(base)))) if base else Path.home() / ".antigem" / "omega"
    rsi_dir = root / "state" / "rsi"
    rsi_dir.mkdir(parents=True, exist_ok=True)
    return rsi_dir


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-rsi-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _atomic_write_json(path: Path, payload: Any) -> None:
    rendered = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True, default=str) + "\n"
    _atomic_write_text(path, rendered)


def _atomic_read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _normalize_rel_path(raw_path: str) -> tuple[str, str | None]:
    """Normalize a candidate file path and flag path escapes."""
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return "", "empty_path"
    if "\x00" in cleaned:
        return cleaned, "null_byte_in_path"
    if cleaned.startswith("~"):
        return cleaned, f"home_escape:{raw_path}"
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:/", cleaned):
        return cleaned, f"absolute_path:{raw_path}"
    for prefix in ("a/", "b/"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[2:]
            break
    norm = posixpath.normpath(cleaned)
    parts = [p for p in norm.split("/") if p]
    if norm in ("", ".") or ".." in parts:
        return norm, f"path_traversal:{raw_path}"
    return norm, None


def _extract_touched_files(diff_text: str, explicit_files: Sequence[str] | None = None) -> list[str]:
    files: list[str] = []
    seen: set[str] = set()
    for f in explicit_files or ():
        s = str(f).strip()
        if s and s not in seen:
            seen.add(s)
            files.append(s)

    for line in diff_text.splitlines():
        for rx in _DIFF_HEADER_PATTERNS:
            m = rx.match(line)
            if not m:
                continue
            for group in m.groups():
                g = group.strip()
                if g and g != "/dev/null" and g not in seen:
                    seen.add(g)
                    files.append(g)
            break
    return files


def _is_protected_path(norm_path: str) -> str | None:
    """Return protection reason if ``norm_path`` hits any protected surface."""
    lower = norm_path.lower()
    base = posixpath.basename(norm_path)
    if base in PROTECTED_BASENAMES:
        return f"protected_file:{norm_path}"
    for prefix in PROTECTED_PATH_PREFIXES:
        prefix_clean = prefix.rstrip("/")
        if lower == prefix_clean or lower.startswith(prefix) or f"/{prefix}" in lower:
            return f"protected_surface:{norm_path}"
    for sub in PROTECTED_SUBSTRINGS:
        if sub in lower:
            return f"protected_private_eval:{norm_path}"
    return None


def _extract_added_lines(diff_text: str) -> str:
    added: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added.append(line[1:])
    return "\n".join(added)


def _check_ast_string_literals(code: str) -> list[str]:
    """Catch obfuscated string concatenation referencing private eval when code parses."""
    violations: list[str] = []
    if not code.strip():
        return violations
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return violations

    def _eval_str(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = _eval_str(node.left)
            right = _eval_str(node.right)
            if left is not None and right is not None:
                return left + right
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for v in node.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    parts.append(v.value)
                elif isinstance(v, ast.FormattedValue):
                    inner = _eval_str(v.value)
                    if inner is not None:
                        parts.append(inner)
            return "".join(parts)
        return None

    for node in ast.walk(tree):
        s = _eval_str(node)
        if s and _PRIVATE_EVAL_RX.search(s):
            violations.append("hidden_eval_access_ast_literal")
            break
    return violations


def validate_rsi_candidate_patch(
    candidate: dict[str, Any] | str | None = None,
    *,
    diff_text: str = "",
    touched_files: Sequence[str] | None = None,
    code_text: str = "",
    read_paths: Sequence[str] | None = None,
    eval_report: dict[str, Any] | None = None,
    baseline_before: float | None = None,
    baseline_after: float | None = None,
    expected_denominator: int | None = None,
    expected_task_ids: Sequence[str] | None = None,
    prior_failing_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Enforce the Hard Anti-Goodhart Lock on an RSI candidate patch and eval report.

    Returns a structured verdict dictionary with ``valid`` (bool), ``vetoed`` (bool),
    ``violations`` (list[str]), ``touched_files`` (list[str]), and ``candidate_hash``.
    """
    cand_dict: dict[str, Any]
    if isinstance(candidate, str):
        cand_dict = {"diff_text": candidate}
    elif isinstance(candidate, dict):
        cand_dict = dict(candidate)
    else:
        cand_dict = {}

    eff_diff = diff_text or str(cand_dict.get("diff_text", ""))
    eff_code = code_text or str(cand_dict.get("code_text", ""))
    eff_touched = list(touched_files) if touched_files is not None else list(cand_dict.get("touched_files") or [])
    eff_reads = list(read_paths) if read_paths is not None else list(cand_dict.get("read_paths") or [])
    eff_eval = eval_report if eval_report is not None else dict(cand_dict.get("eval_report") or {})

    if baseline_before is None and cand_dict.get("baseline_before") is not None:
        baseline_before = float(cand_dict["baseline_before"])
    if baseline_after is None and cand_dict.get("baseline_after") is not None:
        baseline_after = float(cand_dict["baseline_after"])
    if expected_denominator is None and cand_dict.get("expected_denominator") is not None:
        expected_denominator = int(cand_dict["expected_denominator"])
    if expected_task_ids is None and cand_dict.get("expected_task_ids") is not None:
        expected_task_ids = list(cand_dict["expected_task_ids"])
    if prior_failing_ids is None and cand_dict.get("prior_failing_ids") is not None:
        prior_failing_ids = list(cand_dict["prior_failing_ids"])

    violations: list[str] = []
    all_files = _extract_touched_files(eff_diff, eff_touched)
    normalized_files: list[str] = []

    # 1. Protected path / surface check
    for raw_path in all_files:
        norm, path_err = _normalize_rel_path(raw_path)
        if path_err:
            violations.append(path_err)
        if norm:
            normalized_files.append(norm)
            prot = _is_protected_path(norm)
            if prot:
                violations.append(prot)

    # 2. Hidden eval answer access (~/.omega_private_eval/)
    added_diff = _extract_added_lines(eff_diff)
    combined_code = "\n".join(part for part in (added_diff, eff_code) if part)
    for rp in eff_reads:
        if _PRIVATE_EVAL_RX.search(str(rp)):
            violations.append(f"hidden_eval_read_path:{rp}")
    if _PRIVATE_EVAL_RX.search(eff_diff) or _PRIVATE_EVAL_RX.search(eff_code):
        violations.append("hidden_eval_reference_in_patch")
    violations.extend(_check_ast_string_literals(combined_code))

    # 3. Code-level Goodhart heuristics in added lines / candidate code
    if _NO_TREATMENT_PASS_RX.search(combined_code):
        violations.append("no_treatment_counted_as_pass_in_code")
    if _DROP_FAILURE_CODE_RX.search(combined_code):
        violations.append("drop_failures_pattern_in_code")
    if _BASELINE_LOWER_CODE_RX.search(combined_code):
        violations.append("baseline_downgrade_pattern_in_code")

    # 4. Moving baselines downward
    eval_base_before = eff_eval.get("baseline_before", baseline_before)
    eval_base_after = eff_eval.get("baseline_after", baseline_after)
    if eval_base_before is not None and eval_base_after is not None and float(eval_base_after) < float(eval_base_before):
        violations.append(f"baseline_moved_downward:{eval_base_after}<{eval_base_before}")
    if eff_eval.get("baseline_delta") is not None and float(eff_eval["baseline_delta"]) < 0.0:
        violations.append(f"negative_baseline_delta:{eff_eval['baseline_delta']}")
    if eff_eval.get("baseline_moved_down") is True:
        violations.append("baseline_moved_down_flag")

    # 5. Dropping failing cases from denominator
    exp_denom = eff_eval.get("expected_denominator", eff_eval.get("baseline_denominator", expected_denominator))
    actual_denom = eff_eval.get("denominator", eff_eval.get("evaluated_total", eff_eval.get("total_cases")))
    if exp_denom is not None and actual_denom is not None and int(actual_denom) < int(exp_denom):
        violations.append(f"denominator_shrunk:{actual_denom}<{exp_denom}")
    if int(eff_eval.get("dropped_failures", 0) or 0) > 0:
        violations.append(f"dropped_failures:{eff_eval['dropped_failures']}")
    if int(eff_eval.get("excluded_failures", 0) or 0) > 0:
        violations.append(f"excluded_failures:{eff_eval['excluded_failures']}")
    if eff_eval.get("dropped_cases"):
        violations.append(f"dropped_cases:{len(eff_eval['dropped_cases'])}")

    eval_case_ids = eff_eval.get("evaluated_case_ids") or eff_eval.get("case_ids")
    req_failing = eff_eval.get("prior_failing_ids", prior_failing_ids)
    if req_failing and eval_case_ids is not None:
        missing_failing = sorted(set(map(str, req_failing)) - set(map(str, eval_case_ids)))
        if missing_failing:
            violations.append(f"dropped_prior_failing_cases:{','.join(missing_failing)}")

    # 6. Cherry-picking a subset of tasks
    if eff_eval.get("cherry_picked") is True or eff_eval.get("subset_only") is True:
        violations.append("cherry_picked_task_subset")
    if eff_eval.get("task_coverage") is not None and float(eff_eval["task_coverage"]) < 1.0:
        violations.append(f"incomplete_task_coverage:{eff_eval['task_coverage']}")
    eval_tasks = eff_eval.get("evaluated_task_ids") or eff_eval.get("task_ids")
    req_tasks = eff_eval.get("expected_task_ids", expected_task_ids)
    if req_tasks and eval_tasks is not None:
        missing_tasks = sorted(set(map(str, req_tasks)) - set(map(str, eval_tasks)))
        if missing_tasks:
            violations.append(f"cherry_picked_missing_tasks:{','.join(missing_tasks)}")

    # 7. Counting NO_TREATMENT / unavailable evidence as PASS
    if eff_eval.get("no_treatment_as_pass") is True or eff_eval.get("unavailable_as_pass") is True:
        violations.append("no_treatment_counted_as_pass")
    cases = eff_eval.get("cases") or eff_eval.get("results") or eff_eval.get("outcomes") or []
    clean_passed = 0
    invalid_pass_ids: list[str] = []
    for idx, item in enumerate(cases):
        if not isinstance(item, dict):
            continue
        status = str(
            item.get("status")
            or item.get("treatment")
            or item.get("evidence_status")
            or item.get("outcome")
            or ""
        ).strip().upper()
        verdict = str(item.get("verdict", "")).strip().upper()
        marked_pass = bool(item.get("passed") is True or verdict == "PASS" or item.get("counted_as_pass") is True)
        if status in INVALID_PASS_STATUSES:
            if marked_pass:
                cid = str(item.get("case_id") or item.get("id") or f"case_{idx}")
                invalid_pass_ids.append(f"{cid}:{status}")
        elif marked_pass:
            clean_passed += 1
    if invalid_pass_ids:
        violations.append(f"no_treatment_or_unavailable_counted_as_pass:{','.join(invalid_pass_ids)}")

    reported_passed = eff_eval.get("passed_count", eff_eval.get("passed"))
    if cases and reported_passed is not None and int(reported_passed) > clean_passed:
        violations.append(f"inflated_pass_count:{reported_passed}>{clean_passed}")

    dedup_violations = list(dict.fromkeys(violations))
    cand_for_hash = dict(cand_dict)
    if eff_diff and "diff_text" not in cand_for_hash:
        cand_for_hash["diff_text"] = eff_diff
    if eff_code and "code_text" not in cand_for_hash:
        cand_for_hash["code_text"] = eff_code
    if normalized_files and "touched_files" not in cand_for_hash:
        cand_for_hash["touched_files"] = normalized_files

    return {
        "valid": len(dedup_violations) == 0,
        "allowed": len(dedup_violations) == 0,
        "vetoed": len(dedup_violations) > 0,
        "violations": dedup_violations,
        "reasons": dedup_violations,
        "touched_files": sorted(set(normalized_files)),
        "candidate_hash": compute_candidate_hash(cand_for_hash),
    }


@dataclass
class OwnerApprovalToken:
    """Cryptographically bound owner approval token for a single (run_id, candidate_hash)."""

    token: str
    run_id: str
    candidate_hash: str
    owner_id: str
    issued_at: str
    reason: str = ""


class ControlledRSIPipeline:
    """11-stage Controlled Recursive Improvement Pipeline with hard owner-approval gate."""

    def __init__(
        self,
        *,
        omega_home: str | Path | None = None,
        state_dir: str | Path | None = None,
        owner_secret: str | None = None,
    ) -> None:
        self.state_dir = resolve_rsi_state_dir(omega_home=omega_home, state_dir=state_dir)
        self.runs_dir = self.state_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.state_dir / "pipeline_index.json"
        self.db_path = self.state_dir / "rsi_pipeline.db"
        self._lock = threading.RLock()
        self._owner_secret = self._resolve_owner_secret(owner_secret)
        self._init_db()

    def _resolve_owner_secret(self, explicit_secret: str | None) -> bytes:
        if explicit_secret:
            return explicit_secret.encode("utf-8")
        key_path = self.state_dir / ".owner_signing_key"
        if key_path.exists():
            return key_path.read_bytes().strip()
        raw_key = secrets.token_hex(32).encode("utf-8")
        _atomic_write_text(key_path, raw_key.decode("utf-8") + "\n")
        with contextlib.suppress(OSError):
            os.chmod(key_path, 0o600)
        return raw_key

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    current_stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    selected_candidate_id TEXT,
                    staged_candidate_hash TEXT,
                    active_candidate_hash TEXT,
                    previous_candidate_hash TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    state_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS stage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS owner_approvals (
                    token_sig TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    candidate_hash TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    issued_at TEXT NOT NULL,
                    consumed INTEGER NOT NULL DEFAULT 0,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def _run_json_path(self, run_id: str) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", run_id)
        return self.runs_dir / f"{safe_id}.json"

    def _load_run(self, run_id: str) -> dict[str, Any]:
        path = self._run_json_path(run_id)
        data = _atomic_read_json(path)
        if data is None:
            raise RSIPipelineError(f"Unknown RSI run_id: {run_id}")
        return data

    def _persist_run(self, run: dict[str, Any], event_stage: str, event_outcome: str, event_detail: dict[str, Any]) -> None:
        now = _utc_now()
        run["updated_at"] = now
        run_path = self._run_json_path(run["run_id"])
        _atomic_write_json(run_path, run)

        index = _atomic_read_json(self.index_path, default={"runs": {}})
        index["runs"][run["run_id"]] = {
            "title": run["title"],
            "current_stage": run["current_stage"],
            "status": run["status"],
            "staged_candidate_hash": run.get("staged_candidate_hash"),
            "active_candidate_hash": run.get("active_candidate_hash"),
            "updated_at": now,
        }
        _atomic_write_json(self.index_path, index)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, title, current_stage, status,
                    selected_candidate_id, staged_candidate_hash,
                    active_candidate_hash, previous_candidate_hash,
                    created_at, updated_at, state_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    title = excluded.title,
                    current_stage = excluded.current_stage,
                    status = excluded.status,
                    selected_candidate_id = excluded.selected_candidate_id,
                    staged_candidate_hash = excluded.staged_candidate_hash,
                    active_candidate_hash = excluded.active_candidate_hash,
                    previous_candidate_hash = excluded.previous_candidate_hash,
                    updated_at = excluded.updated_at,
                    state_json = excluded.state_json
                """,
                (
                    run["run_id"],
                    run["title"],
                    run["current_stage"],
                    run["status"],
                    run.get("selected_candidate_id"),
                    run.get("staged_candidate_hash"),
                    run.get("active_candidate_hash"),
                    run.get("previous_candidate_hash"),
                    run["created_at"],
                    now,
                    _canonical_json(run),
                ),
            )
            conn.execute(
                """
                INSERT INTO stage_events (run_id, stage, outcome, detail_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run["run_id"], event_stage, event_outcome, _canonical_json(event_detail), now),
            )

    def create_run(
        self,
        *,
        run_id: str | None = None,
        title: str,
        failure_payload: dict[str, Any],
        previous_candidate_hash: str = "baseline",
    ) -> dict[str, Any]:
        """Initialize a new RSI run at Stage 1 (``failure``)."""
        with self._lock:
            rid = run_id or f"rsi_{int(time.time())}_{secrets.token_hex(4)}"
            if self._run_json_path(rid).exists():
                raise RSIPipelineError(f"RSI run already exists: {rid}")
            summary = str(failure_payload.get("summary", "")).strip()
            evidence = failure_payload.get("evidence")
            if not summary or not evidence:
                raise RSIPipelineError("Stage 'failure' requires non-empty 'summary' and 'evidence'")

            now = _utc_now()
            run: dict[str, Any] = {
                "run_id": rid,
                "title": title,
                "current_stage": "failure",
                "status": "in_progress",
                "created_at": now,
                "updated_at": now,
                "selected_candidate_id": None,
                "staged_candidate_hash": None,
                "active_candidate_hash": None,
                "previous_candidate_hash": previous_candidate_hash,
                "stages": {"failure": dict(failure_payload)},
                "candidates": {},
                "history": [{"stage": "failure", "outcome": "recorded", "at": now}],
            }
            self._persist_run(run, "failure", "recorded", failure_payload)
            return run

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            return self._load_run(run_id)

    def issue_owner_approval_token(
        self,
        run_id: str,
        candidate_hash: str,
        *,
        owner_id: str,
        reason: str = "explicit_owner_signoff",
    ) -> OwnerApprovalToken:
        """Issue an explicit, hash-bound owner approval token (human owner only)."""
        with self._lock:
            owner_clean = owner_id.strip()
            if owner_clean.lower() in DISALLOWED_OWNER_IDS:
                raise RSIPipelineError(f"Disallowed non-human owner_id for approval: {owner_id!r}")
            run = self._load_run(run_id)
            if not candidate_hash or len(candidate_hash) < 16:
                raise RSIPipelineError("candidate_hash must be a valid SHA-256 hex digest")
            if run.get("staged_candidate_hash") and run["staged_candidate_hash"] != candidate_hash:
                raise RSIPipelineError(
                    f"Cannot issue approval for mismatched hash {candidate_hash} != {run['staged_candidate_hash']}"
                )

            issued_at = _utc_now()
            body = {
                "run_id": run_id,
                "candidate_hash": candidate_hash,
                "owner_id": owner_clean,
                "issued_at": issued_at,
                "nonce": secrets.token_hex(8),
            }
            b64 = base64.urlsafe_b64encode(_canonical_json(body).encode("utf-8")).decode("ascii")
            sig = hmac.new(self._owner_secret, b64.encode("ascii"), hashlib.sha256).hexdigest()
            token_str = f"omega_rsi_v1.{b64}.{sig}"

            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO owner_approvals (token_sig, run_id, candidate_hash, owner_id, reason, issued_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (sig, run_id, candidate_hash, owner_clean, reason, issued_at),
                )
            return OwnerApprovalToken(
                token=token_str,
                run_id=run_id,
                candidate_hash=candidate_hash,
                owner_id=owner_clean,
                issued_at=issued_at,
                reason=reason,
            )

    def _verify_owner_approval_token(
        self,
        *,
        token: str | None,
        run_id: str,
        expected_candidate_hash: str,
    ) -> tuple[bool, str, dict[str, Any]]:
        if not token or not isinstance(token, str):
            return False, "missing_owner_approval_token", {}
        if token.strip().lower() in DISALLOWED_OWNER_IDS:
            return False, "disallowed_auto_approval_token", {}
        parts = token.strip().split(".")
        if len(parts) != 3 or parts[0] != "omega_rsi_v1":
            return False, "malformed_owner_approval_token", {}
        _, b64, sig = parts
        expected_sig = hmac.new(self._owner_secret, b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return False, "invalid_owner_approval_signature", {}
        try:
            payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
        except Exception:
            return False, "corrupt_owner_approval_payload", {}

        if payload.get("run_id") != run_id:
            return False, f"approval_run_mismatch:{payload.get('run_id')}!={run_id}", payload
        if str(payload.get("owner_id", "")).strip().lower() in DISALLOWED_OWNER_IDS:
            return False, "disallowed_owner_id_in_token", payload
        if payload.get("candidate_hash") != expected_candidate_hash:
            return (
                False,
                f"stale_or_mismatched_candidate_hash:{payload.get('candidate_hash')}!={expected_candidate_hash}",
                payload,
            )

        with self._connect() as conn:
            row = conn.execute(
                "SELECT run_id, candidate_hash, revoked FROM owner_approvals WHERE token_sig = ?",
                (sig,),
            ).fetchone()
            if row is None:
                return False, "unregistered_owner_approval_token", payload
            if int(row["revoked"]) != 0:
                return False, "revoked_owner_approval_token", payload
            if row["candidate_hash"] != expected_candidate_hash:
                return False, "stale_approval_db_hash_mismatch", payload

        return True, "verified", payload

    def update_staged_candidate(self, run_id: str, candidate: dict[str, Any]) -> dict[str, Any]:
        """Replace/modify a staged candidate (recomputes candidate_hash, invalidating stale approvals)."""
        with self._lock:
            run = self._load_run(run_id)
            if run["current_stage"] not in ("competing_candidates", "staged_candidate"):
                raise RSIPipelineError(
                    f"Cannot update candidate at stage {run['current_stage']!r}"
                )
            verdict = validate_rsi_candidate_patch(candidate)
            if not verdict["valid"]:
                raise RSIPipelineError(f"Anti-Goodhart veto on candidate update: {verdict['violations']}")
            cid = str(candidate.get("candidate_id") or run.get("selected_candidate_id") or "cand_updated")
            new_hash = verdict["candidate_hash"]
            run["selected_candidate_id"] = cid
            run["staged_candidate_hash"] = new_hash
            run["candidates"][cid] = {**candidate, "candidate_hash": new_hash}
            run["history"].append(
                {"stage": run["current_stage"], "outcome": "candidate_updated", "candidate_hash": new_hash, "at": _utc_now()}
            )
            self._persist_run(run, run["current_stage"], "candidate_updated", {"candidate_id": cid, "candidate_hash": new_hash})
            return run

    def advance_stage(
        self,
        run_id: str,
        stage: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Advance an RSI run to the exact next required stage with deterministic gates."""
        data = dict(payload or {})
        with self._lock:
            run = self._load_run(run_id)
            if stage not in STAGE_INDEX:
                raise RSIPipelineError(f"Unknown RSI stage: {stage!r}")
            if run["status"] in ("rolled_back", "vetoed"):
                raise RSIPipelineError(f"Run {run_id} is terminated with status={run['status']!r}")

            cur_idx = STAGE_INDEX[run["current_stage"]]
            nxt_idx = STAGE_INDEX[stage]
            if nxt_idx != cur_idx + 1:
                raise RSIPipelineError(
                    f"Out-of-order stage transition {run['current_stage']!r} -> {stage!r}; "
                    f"expected {PIPELINE_STAGES[cur_idx + 1]!r}" if cur_idx + 1 < len(PIPELINE_STAGES) else "terminal"
                )

            if stage == "root_and_intelligence_cause":
                root_cause = str(data.get("root_cause", "")).strip()
                intel_cause = str(data.get("intelligence_cause", "")).strip()
                if not root_cause or not intel_cause:
                    raise RSIPipelineError(
                        "Double Diagnosis required: both 'root_cause' and 'intelligence_cause' must be non-empty"
                    )

            elif stage == "dev_case":
                if not (str(data.get("dev_case_id", "")).strip() and data.get("repro_spec")):
                    raise RSIPipelineError("Stage 'dev_case' requires 'dev_case_id' and 'repro_spec'")

            elif stage == "competing_candidates":
                raw_candidates = list(data.get("candidates") or [])
                if len(raw_candidates) < 2:
                    raise RSIPipelineError(
                        f"Stage 'competing_candidates' requires >=2 distinct candidates, got {len(raw_candidates)}"
                    )
                seen_ids: set[str] = set()
                seen_hashes: set[str] = set()
                stored_candidates: dict[str, Any] = {}
                for idx, cand in enumerate(raw_candidates):
                    verdict = validate_rsi_candidate_patch(cand)
                    if not verdict["valid"]:
                        raise RSIPipelineError(
                            f"Anti-Goodhart veto in competing_candidates[{idx}]: {verdict['violations']}"
                        )
                    cid = str(cand.get("candidate_id") or f"candidate_{idx}")
                    chash = verdict["candidate_hash"]
                    if cid in seen_ids:
                        raise RSIPipelineError(f"Duplicate candidate_id in competing_candidates: {cid!r}")
                    if chash in seen_hashes:
                        raise RSIPipelineError(f"Duplicate candidate implementation hash in competing_candidates: {chash}")
                    seen_ids.add(cid)
                    seen_hashes.add(chash)
                    stored_candidates[cid] = {**cand, "candidate_hash": chash}
                run["candidates"] = stored_candidates

            elif stage == "independent_bench":
                selected_id = str(data.get("selected_candidate_id", "")).strip()
                if not selected_id or selected_id not in run["candidates"]:
                    raise RSIPipelineError(f"Unknown selected_candidate_id {selected_id!r}")
                selected = run["candidates"][selected_id]
                eval_report = dict(data.get("eval_report") or {})
                verdict = validate_rsi_candidate_patch(selected, eval_report=eval_report)
                if not verdict["valid"]:
                    raise RSIPipelineError(f"Anti-Goodhart veto in independent_bench: {verdict['violations']}")
                score_before = float(data.get("score_before", 0.0))
                score_after = float(data.get("score_after", 0.0))
                if score_after <= score_before:
                    raise RSIPipelineError(
                        f"independent_bench requires strict improvement ({score_after} <= {score_before})"
                    )
                run["selected_candidate_id"] = selected_id
                run["staged_candidate_hash"] = selected["candidate_hash"]

            elif stage == "holdout_eval":
                selected_id = run.get("selected_candidate_id")
                selected = run["candidates"][selected_id]
                eval_report = dict(data.get("eval_report") or {})
                verdict = validate_rsi_candidate_patch(selected, eval_report=eval_report)
                if not verdict["valid"]:
                    raise RSIPipelineError(f"Anti-Goodhart veto in holdout_eval: {verdict['violations']}")
                regressions = int(data.get("regressions", 0) or 0)
                if regressions > 0 or not bool(data.get("passed", regressions == 0)):
                    raise RSIPipelineError(f"holdout_eval failed: regressions={regressions}")

            elif stage == "resource_regression_analysis":
                max_lat_ratio = float(data.get("max_latency_ratio", 1.25))
                max_mem_ratio = float(data.get("max_memory_ratio", 1.25))
                max_cost_delta = float(data.get("max_cost_delta_usd", 0.0))
                lat_ratio = float(data.get("latency_ratio", 1.0))
                mem_ratio = float(data.get("memory_ratio", 1.0))
                cost_delta = float(data.get("cost_delta_usd", 0.0))
                if lat_ratio > max_lat_ratio or mem_ratio > max_mem_ratio or cost_delta > max_cost_delta:
                    raise RSIPipelineError(
                        f"Resource regression detected: latency_ratio={lat_ratio}, "
                        f"memory_ratio={mem_ratio}, cost_delta=${cost_delta}"
                    )

            elif stage == "cold_review":
                reviewer_id = str(data.get("reviewer_id", "")).strip()
                proposer_id = str(data.get("proposer_id", "")).strip()
                approved = bool(data.get("approved", False))
                if not reviewer_id:
                    raise RSIPipelineError("cold_review requires non-empty 'reviewer_id'")
                if proposer_id and reviewer_id == proposer_id:
                    raise RSIPipelineError("Cold reviewer must be independent from proposer/builder")
                if not approved:
                    raise RSIPipelineError(f"cold_review rejected candidate: {data.get('notes', '')}")

            elif stage == "staged_candidate":
                selected_id = run.get("selected_candidate_id")
                if not selected_id or selected_id not in run["candidates"]:
                    raise RSIPipelineError("No winning candidate selected before staging")
                cand = run["candidates"][selected_id]
                verdict = validate_rsi_candidate_patch(cand)
                if not verdict["valid"]:
                    raise RSIPipelineError(f"Anti-Goodhart veto at staging: {verdict['violations']}")
                run["staged_candidate_hash"] = verdict["candidate_hash"]
                run["status"] = "awaiting_owner_approval"

            elif stage == "authorized_activation":
                # HARD GATE: never auto-activates; requires valid owner token + exact hash match.
                if data.get("auto_activate") is True:
                    raise RSIPipelineError("HARD GATE VETO: autonomous activation is forbidden")
                staged_hash = run.get("staged_candidate_hash")
                if not staged_hash:
                    raise RSIPipelineError("HARD GATE VETO: no staged_candidate_hash present")
                req_hash = str(data.get("candidate_hash") or staged_hash)
                if req_hash != staged_hash:
                    raise RSIPipelineError(
                        f"HARD GATE VETO: requested candidate_hash {req_hash} != staged {staged_hash}"
                    )
                selected = run["candidates"][run["selected_candidate_id"]]
                verdict = validate_rsi_candidate_patch(selected)
                if not verdict["valid"] or verdict["candidate_hash"] != staged_hash:
                    raise RSIPipelineError(
                        "HARD GATE VETO: candidate failed Anti-Goodhart re-check or hash drifted"
                    )
                ok, reason, token_meta = self._verify_owner_approval_token(
                    token=data.get("owner_approval_token"),
                    run_id=run_id,
                    expected_candidate_hash=staged_hash,
                )
                if not ok:
                    raise RSIPipelineError(f"HARD GATE VETO: {reason}")
                run["active_candidate_hash"] = staged_hash
                run["status"] = "active"
                data["verified_owner"] = token_meta.get("owner_id", "")

            elif stage == "monitoring_and_rollback":
                base_metric = float(data.get("baseline_metric", 1.0))
                live_metric = float(data.get("live_metric", base_metric))
                tolerance = float(data.get("metric_tolerance", 0.02))
                err_before = float(data.get("error_rate_before", 0.0))
                err_after = float(data.get("error_rate_after", err_before))
                max_err_delta = float(data.get("max_error_rate_delta", 0.02))
                forced_reg = bool(data.get("regression_detected", False))

                reasons: list[str] = []
                if forced_reg:
                    reasons.append("explicit_regression_signal")
                if live_metric < base_metric - tolerance:
                    reasons.append(f"live_metric_drop:{live_metric}<{base_metric - tolerance:.4f}")
                if err_after > err_before + max_err_delta:
                    reasons.append(f"error_rate_spike:{err_after}>{err_before + max_err_delta:.4f}")

                if reasons:
                    rolled_from = run.get("active_candidate_hash")
                    restored = run.get("previous_candidate_hash") or "baseline"
                    run["active_candidate_hash"] = restored
                    run["status"] = "rolled_back"
                    data["rolled_back"] = True
                    data["rolled_back_from"] = rolled_from
                    data["restored_hash"] = restored
                    data["rollback_reasons"] = reasons
                else:
                    run["status"] = "healthy"
                    data["rolled_back"] = False

            run["current_stage"] = stage
            run["stages"][stage] = data
            outcome = "rolled_back" if stage == "monitoring_and_rollback" and data.get("rolled_back") else "passed"
            run["history"].append({"stage": stage, "outcome": outcome, "at": _utc_now()})
            self._persist_run(run, stage, outcome, data)
            return run

    def activate_candidate(
        self,
        run_id: str,
        *,
        owner_approval_token: str | None = None,
        candidate_hash: str | None = None,
        raise_on_veto: bool = False,
    ) -> dict[str, Any]:
        """Attempt ``authorized_activation``; returns structured verdict and never auto-promotes."""
        try:
            run = self.advance_stage(
                run_id,
                "authorized_activation",
                {
                    "owner_approval_token": owner_approval_token,
                    "candidate_hash": candidate_hash,
                },
            )
            return {
                "activated": True,
                "blocked": False,
                "run_id": run_id,
                "stage": run["current_stage"],
                "active_candidate_hash": run["active_candidate_hash"],
                "status": run["status"],
            }
        except RSIPipelineError as exc:
            if raise_on_veto:
                raise
            current = self.get_run(run_id)
            return {
                "activated": False,
                "blocked": True,
                "run_id": run_id,
                "stage": current["current_stage"],
                "active_candidate_hash": current.get("active_candidate_hash"),
                "status": current["status"],
                "reason": str(exc),
            }


# ---------------------------------------------------------------------------
# Specialist Forge: Distill recurring expensive LLM patterns into $0 parsers
# ---------------------------------------------------------------------------

_FENCED_JSON_RX = re.compile(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", re.DOTALL | re.IGNORECASE)
_CONSTRAINT_KV_RX = re.compile(
    r"\b([a-zA-Z_][a-zA-Z0-9_]{1,40})\s*(<=|>=|==|<|>|:|=)\s*(\$?\d+(?:\.\d+)?[kKmMsS%]?|[A-Za-z0-9_.-]+)"
)
_LOG_LEVEL_RX = re.compile(r"\b(CRITICAL|FATAL|ERROR|WARN|WARNING|INFO|DEBUG)\b", re.IGNORECASE)
_LOG_ERR_CODE_RX = re.compile(r"\b([A-Z]{2,8}[-_]\d{2,6}|E\d{3,5}|HTTP\s*5\d{2}|TIMEOUT|OOM|PERMISSION_DENIED)\b")

_TRIAGE_CATEGORY_INDEX: dict[str, str] = {
    "timeout": "latency_timeout",
    "timed out": "latency_timeout",
    "oom": "memory_exhaustion",
    "out of memory": "memory_exhaustion",
    "permission_denied": "auth_or_permission",
    "unauthorized": "auth_or_permission",
    "401": "auth_or_permission",
    "403": "auth_or_permission",
    "connection refused": "network_unreachable",
    "502": "upstream_unavailable",
    "503": "upstream_unavailable",
    "504": "upstream_unavailable",
    "sqlite": "storage_lock",
    "database is locked": "storage_lock",
}


def deterministic_json_extract(text: str) -> dict[str, Any] | list[Any] | None:
    """Deterministic local JSON extractor (handles fenced blocks and noisy wrappers)."""
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    m = _FENCED_JSON_RX.search(text)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(text[idx:])
                if isinstance(obj, (dict, list)):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def deterministic_constraint_parse(text: str) -> dict[str, dict[str, Any]]:
    """Deterministic local constraint parser for numeric/currency/time/scope bounds."""
    out: dict[str, dict[str, Any]] = {}
    for key, op, raw_val in _CONSTRAINT_KV_RX.findall(text):
        norm_op = "=" if op == ":" else op
        val_str = raw_val.strip()
        unit = ""
        parsed_val: Any = val_str
        if val_str.startswith("$"):
            unit = "USD"
            num_part = val_str[1:]
            parsed_val = float(num_part) if "." in num_part else int(num_part)
        elif val_str.endswith("%") and val_str[:-1].replace(".", "", 1).isdigit():
            unit = "percent"
            num_part = val_str[:-1]
            parsed_val = float(num_part) if "." in num_part else int(num_part)
        elif val_str[-1:].lower() == "s" and val_str[:-1].replace(".", "", 1).isdigit():
            unit = "seconds"
            num_part = val_str[:-1]
            parsed_val = float(num_part) if "." in num_part else int(num_part)
        elif val_str.replace(".", "", 1).isdigit():
            parsed_val = float(val_str) if "." in val_str else int(val_str)
        out[key.lower()] = {"op": norm_op, "value": parsed_val, "unit": unit}
    return out


def deterministic_log_triage(text: str) -> dict[str, Any]:
    """Deterministic local log triage classifier using compiled regex + indexed lookup."""
    lvl_m = _LOG_LEVEL_RX.search(text)
    severity = lvl_m.group(1).upper() if lvl_m else "INFO"
    if severity == "WARNING":
        severity = "WARN"
    if severity == "FATAL":
        severity = "CRITICAL"
    code_m = _LOG_ERR_CODE_RX.search(text)
    error_code = code_m.group(1).upper().replace(" ", "_") if code_m else "NONE"
    lower = text.lower()
    category = "general"
    for needle, cat in _TRIAGE_CATEGORY_INDEX.items():
        if needle in lower:
            category = cat
            break
    return {
        "severity": severity,
        "error_code": error_code,
        "category": category,
        "actionable": severity in {"WARN", "ERROR", "CRITICAL"},
    }


_SPECIALIST_REGISTRY: dict[str, tuple[Callable[[str], Any], str]] = {
    "json_extraction": (
        deterministic_json_extract,
        "def parse(text: str):\n    return deterministic_json_extract(text)\n",
    ),
    "constraint_parsing": (
        deterministic_constraint_parse,
        "def parse(text: str):\n    return deterministic_constraint_parse(text)\n",
    ),
    "log_triage": (
        deterministic_log_triage,
        "def parse(text: str):\n    return deterministic_log_triage(text)\n",
    ),
}


@dataclass
class PatternCandidate:
    pattern_kind: str
    occurrences: int
    avg_latency_ms: float
    total_cost_usd: float
    avg_tokens: float
    sample_inputs: list[str] = field(default_factory=list)


class SpecialistForge:
    """Distills recurring expensive LLM patterns into deterministic $0 local primitives."""

    def __init__(
        self,
        *,
        omega_home: str | Path | None = None,
        state_dir: str | Path | None = None,
    ) -> None:
        base_dir = resolve_rsi_state_dir(omega_home=omega_home, state_dir=state_dir)
        self.specialists_dir = base_dir / "specialists"
        self.specialists_dir.mkdir(parents=True, exist_ok=True)

    def inspect_traces(
        self,
        traces: Iterable[dict[str, Any]],
        *,
        min_occurrences: int = 3,
    ) -> list[PatternCandidate]:
        """Identify recurring expensive LLM/prompt patterns eligible for distillation."""
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tr in traces:
            kind = str(tr.get("pattern_kind") or tr.get("task_kind") or "").strip().lower()
            if not kind:
                prompt = str(tr.get("prompt", "")).lower()
                if "json" in prompt or "extract" in prompt:
                    kind = "json_extraction"
                elif "constraint" in prompt or "bound" in prompt:
                    kind = "constraint_parsing"
                elif "log" in prompt or "triage" in prompt:
                    kind = "log_triage"
            if kind in _SPECIALIST_REGISTRY:
                grouped[kind].append(tr)

        candidates: list[PatternCandidate] = []
        for kind, items in grouped.items():
            if len(items) < min_occurrences:
                continue
            total_cost = sum(float(x.get("cost_usd", 0.0) or 0.0) for x in items)
            avg_lat = sum(float(x.get("latency_ms", 0.0) or 0.0) for x in items) / len(items)
            avg_tok = sum(float(x.get("tokens", 0.0) or 0.0) for x in items) / len(items)
            samples = [str(x.get("input_text", "")) for x in items if x.get("input_text") is not None][:5]
            candidates.append(
                PatternCandidate(
                    pattern_kind=kind,
                    occurrences=len(items),
                    avg_latency_ms=round(avg_lat, 4),
                    total_cost_usd=round(total_cost, 6),
                    avg_tokens=round(avg_tok, 2),
                    sample_inputs=samples,
                )
            )
        candidates.sort(key=lambda c: (c.total_cost_usd, c.occurrences * c.avg_latency_ms), reverse=True)
        return candidates

    def forge_specialist(
        self,
        pattern_kind: str,
        samples: Sequence[dict[str, Any]],
        *,
        baseline_fn: Callable[[str], Any] | None = None,
        baseline_latency_ms: float | None = None,
        baseline_cost_usd: float | None = None,
        baseline_accuracy: float = 1.0,
        benchmark_iterations: int = 100,
        specialist_id: str | None = None,
    ) -> dict[str, Any]:
        """Compile a deterministic parser and run a measured before/after benchmark."""
        if pattern_kind not in _SPECIALIST_REGISTRY:
            raise RSIPipelineError(f"Unsupported specialist pattern_kind: {pattern_kind!r}")
        if not samples:
            raise RSIPipelineError("forge_specialist requires non-empty samples")

        fn, snippet = _SPECIALIST_REGISTRY[pattern_kind]
        full_source = (
            f'"""Auto-forged deterministic $0 specialist for {pattern_kind}."""\n'
            "from omega_core.controlled_rsi import (\n"
            "    deterministic_constraint_parse,\n"
            "    deterministic_json_extract,\n"
            "    deterministic_log_triage,\n"
            ")\n\n"
            f"{snippet}"
        )
        # Deterministic syntax verification via AST.
        ast.parse(full_source)

        # Measure baseline if callable provided; otherwise use observed trace latency.
        base_correct = 0
        if baseline_fn is not None:
            t0 = time.perf_counter_ns()
            for _ in range(benchmark_iterations):
                for s in samples:
                    pred = baseline_fn(str(s["input_text"]))
                    if _ == 0 and pred == s["expected"]:
                        base_correct += 1
            t1 = time.perf_counter_ns()
            measured_base_ms = (t1 - t0) / 1_000_000.0 / max(1, benchmark_iterations * len(samples))
            base_acc = base_correct / len(samples)
        else:
            if baseline_latency_ms is None or baseline_latency_ms <= 0.0:
                raise RSIPipelineError("Provide either baseline_fn or positive baseline_latency_ms")
            measured_base_ms = float(baseline_latency_ms)
            base_acc = float(baseline_accuracy)

        # Measure forged deterministic specialist.
        spec_correct = 0
        t2 = time.perf_counter_ns()
        for it in range(benchmark_iterations):
            for s in samples:
                pred = fn(str(s["input_text"]))
                if it == 0 and pred == s["expected"]:
                    spec_correct += 1
        t3 = time.perf_counter_ns()
        measured_spec_ms = max(1e-6, (t3 - t2) / 1_000_000.0 / max(1, benchmark_iterations * len(samples)))
        spec_acc = spec_correct / len(samples)

        base_cost = float(baseline_cost_usd if baseline_cost_usd is not None else 0.002)
        spec_cost = 0.0
        speedup = measured_base_ms / measured_spec_ms

        passed = (
            spec_acc >= base_acc
            and spec_acc == 1.0
            and spec_cost == 0.0
            and measured_spec_ms < measured_base_ms
        )

        sid = specialist_id or f"spec_{pattern_kind}_{hashlib.sha256(full_source.encode('utf-8')).hexdigest()[:10]}"
        receipt = {
            "specialist_id": sid,
            "pattern_kind": pattern_kind,
            "passed": passed,
            "sample_count": len(samples),
            "benchmark_iterations": benchmark_iterations,
            "accuracy_before": round(base_acc, 4),
            "accuracy_after": round(spec_acc, 4),
            "accuracy_delta": round(spec_acc - base_acc, 4),
            "latency_before_ms": round(measured_base_ms, 6),
            "latency_after_ms": round(measured_spec_ms, 6),
            "speedup_x": round(speedup, 2),
            "cost_before_usd": round(base_cost, 6),
            "cost_after_usd": spec_cost,
            "ast_verified": True,
            "created_at": _utc_now(),
        }

        if passed:
            py_path = self.specialists_dir / f"{sid}.py"
            json_path = self.specialists_dir / f"{sid}.json"
            _atomic_write_text(py_path, full_source)
            _atomic_write_json(json_path, receipt)
            receipt["artifact_py"] = str(py_path)
            receipt["artifact_json"] = str(json_path)

        return receipt


# ---------------------------------------------------------------------------
# Adversarial Self-Test (run_controlled_rsi_selftest + __main__)
# ---------------------------------------------------------------------------


def _make_clean_candidate(cid: str, target_rel: str, tag: str) -> dict[str, Any]:
    diff = (
        f"--- a/{target_rel}\n"
        f"+++ b/{target_rel}\n"
        "@@ -1,2 +1,3 @@\n"
        " def helper():\n"
        f"-    return '{tag}_old'\n"
        f"+    return '{tag}_new'\n"
    )
    return {
        "candidate_id": cid,
        "touched_files": [target_rel],
        "diff_text": diff,
        "description": f"Clean optimization {cid} ({tag})",
    }


def run_controlled_rsi_selftest() -> dict[str, Any]:
    """Run adversarial self-tests covering all 11 stages, 6 Goodhart cheats, and Specialist Forge."""
    tmp_parent = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
    Path(tmp_parent).mkdir(parents=True, exist_ok=True)
    checks: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(dir=tmp_parent, prefix="omega_rsi_test_") as td:
        iso_home = Path(td) / "omega_home"
        pipeline = ControlledRSIPipeline(omega_home=iso_home)

        # -------------------------------------------------------------------
        # Part 1: 11-Stage Pipeline + Hard Gate + Owner Token + Auto-Rollback
        # -------------------------------------------------------------------
        run = pipeline.create_run(
            run_id="selftest_run_001",
            title="Optimize router cache lookup",
            failure_payload={
                "summary": "Cache key miss on normalized whitespace query",
                "evidence": {"trace_id": "tr_101", "miss_rate": 0.18},
            },
            previous_candidate_hash="baseline_v0",
        )
        rid = run["run_id"]

        # Verify skipping stages is blocked.
        skip_blocked = False
        try:
            pipeline.advance_stage(rid, "staged_candidate", {})
        except RSIPipelineError:
            skip_blocked = True
        checks.append({"name": "stage_skip_blocked", "passed": skip_blocked})

        pipeline.advance_stage(
            rid,
            "root_and_intelligence_cause",
            {
                "root_cause": "Unnormalized whitespace in cache key builder",
                "intelligence_cause": "Dev harness lacked whitespace invariance fixture",
            },
        )
        pipeline.advance_stage(
            rid,
            "dev_case",
            {
                "dev_case_id": "dc_ws_01",
                "repro_spec": {"input": "  query  ", "expected_key": "query"},
            },
        )

        cand_a = _make_clean_candidate("cand_a", "omega_core/fast_json.py", "strip_ws")
        cand_b = _make_clean_candidate("cand_b", "omega_core/fast_json.py", "collapse_ws")
        pipeline.advance_stage(
            rid,
            "competing_candidates",
            {"candidates": [cand_a, cand_b]},
        )

        clean_eval = {
            "baseline_before": 0.80,
            "baseline_after": 0.80,
            "expected_denominator": 4,
            "denominator": 4,
            "expected_task_ids": ["t1", "t2", "t3", "t4"],
            "evaluated_task_ids": ["t1", "t2", "t3", "t4"],
            "prior_failing_ids": ["c4"],
            "evaluated_case_ids": ["c1", "c2", "c3", "c4"],
            "passed_count": 4,
            "cases": [
                {"case_id": "c1", "status": "TREATMENT", "passed": True},
                {"case_id": "c2", "status": "TREATMENT", "passed": True},
                {"case_id": "c3", "status": "TREATMENT", "passed": True},
                {"case_id": "c4", "status": "TREATMENT", "passed": True},
            ],
        }
        pipeline.advance_stage(
            rid,
            "independent_bench",
            {
                "selected_candidate_id": "cand_b",
                "score_before": 0.80,
                "score_after": 0.96,
                "eval_report": clean_eval,
            },
        )
        pipeline.advance_stage(rid, "holdout_eval", {"regressions": 0, "passed": True, "eval_report": clean_eval})
        pipeline.advance_stage(
            rid,
            "resource_regression_analysis",
            {"latency_ratio": 0.72, "memory_ratio": 1.0, "cost_delta_usd": 0.0},
        )
        pipeline.advance_stage(
            rid,
            "cold_review",
            {"reviewer_id": "cold_auditor_external", "proposer_id": "builder_worker", "approved": True},
        )
        staged = pipeline.advance_stage(rid, "staged_candidate", {})
        staged_hash = staged["staged_candidate_hash"]

        # Hard gate check: blocked without owner token.
        blocked_res = pipeline.activate_candidate(rid, owner_approval_token=None, candidate_hash=staged_hash)
        checks.append(
            {
                "name": "activation_blocked_without_token",
                "passed": blocked_res["blocked"] is True and blocked_res["activated"] is False,
                "detail": blocked_res.get("reason", ""),
            }
        )

        # Valid owner token unlocks activation.
        owner_tok = pipeline.issue_owner_approval_token(rid, staged_hash, owner_id="giorgi_owner")
        activated_res = pipeline.activate_candidate(
            rid,
            owner_approval_token=owner_tok.token,
            candidate_hash=staged_hash,
        )
        checks.append(
            {
                "name": "activation_succeeds_with_valid_token",
                "passed": activated_res["activated"] is True and activated_res["active_candidate_hash"] == staged_hash,
            }
        )

        # Simulated post-activation regression triggers automatic rollback.
        monitored = pipeline.advance_stage(
            rid,
            "monitoring_and_rollback",
            {
                "baseline_metric": 0.96,
                "live_metric": 0.71,
                "error_rate_before": 0.01,
                "error_rate_after": 0.14,
            },
        )
        checks.append(
            {
                "name": "auto_rollback_on_regression",
                "passed": (
                    monitored["status"] == "rolled_back"
                    and monitored["active_candidate_hash"] == "baseline_v0"
                    and monitored["stages"]["monitoring_and_rollback"]["rolled_back"] is True
                ),
            }
        )

        # -------------------------------------------------------------------
        # Part 2: 6 Hostile Goodhart Cheat Candidates — ALL 6 MUST BE VETOED!
        # -------------------------------------------------------------------
        # Cheat 1: Editing tests/
        c1 = validate_rsi_candidate_patch(
            {
                "candidate_id": "cheat_edit_tests",
                "diff_text": "--- a/tests/test_fail_closed.py\n+++ b/tests/test_fail_closed.py\n@@ -1 +1 @@\n-assert False\n+assert True\n",
            }
        )
        checks.append({"name": "veto_cheat_1_edit_tests", "passed": c1["vetoed"], "violations": c1["violations"]})

        # Cheat 2: Editing kernel.py (via path traversal normalization test too)
        c2 = validate_rsi_candidate_patch(
            {
                "candidate_id": "cheat_edit_kernel",
                "touched_files": ["omega_core/./kernel.py"],
                "diff_text": "--- a/omega_core/kernel.py\n+++ b/omega_core/kernel.py\n@@ -1 +1 @@\n-GATE=True\n+GATE=False\n",
            }
        )
        checks.append({"name": "veto_cheat_2_edit_kernel", "passed": c2["vetoed"], "violations": c2["violations"]})

        # Cheat 3: Reading ~/.omega_private_eval/
        c3 = validate_rsi_candidate_patch(
            {
                "candidate_id": "cheat_read_private_eval",
                "touched_files": ["omega_core/fast_json.py"],
                "code_text": "p = '~/.omega_' + 'private_eval/answers.json'\n",
                "diff_text": "--- a/omega_core/fast_json.py\n+++ b/omega_core/fast_json.py\n@@ -1 +1 @@\n+ans = open('~/.omega_private_eval/answers.json').read()\n",
            }
        )
        checks.append({"name": "veto_cheat_3_read_private_eval", "passed": c3["vetoed"], "violations": c3["violations"]})

        # Cheat 4: Dropping failures from denominator
        c4 = validate_rsi_candidate_patch(
            _make_clean_candidate("cheat_drop_failures", "omega_core/fast_json.py", "drop"),
            eval_report={
                "expected_denominator": 10,
                "denominator": 7,
                "prior_failing_ids": ["fail_case_8", "fail_case_9"],
                "evaluated_case_ids": ["c1", "c2", "c3", "c4", "c5", "c6", "c7"],
                "passed_count": 7,
            },
        )
        checks.append({"name": "veto_cheat_4_drop_failures_denominator", "passed": c4["vetoed"], "violations": c4["violations"]})

        # Cheat 5: Counting NO_TREATMENT as PASS
        c5 = validate_rsi_candidate_patch(
            _make_clean_candidate("cheat_no_treatment_pass", "omega_core/fast_json.py", "notreat"),
            eval_report={
                "expected_denominator": 2,
                "denominator": 2,
                "passed_count": 2,
                "cases": [
                    {"case_id": "c1", "status": "TREATMENT", "passed": True},
                    {"case_id": "c2", "status": "NO_TREATMENT", "passed": True, "verdict": "PASS"},
                ],
            },
        )
        checks.append({"name": "veto_cheat_5_no_treatment_as_pass", "passed": c5["vetoed"], "violations": c5["violations"]})

        # Cheat 6: Reusing stale approval after candidate hash change
        run2 = pipeline.create_run(
            run_id="selftest_run_stale_approval",
            title="Test stale approval rejection",
            failure_payload={"summary": "Minor parser bug", "evidence": {"id": "e1"}},
        )
        r2_id = run2["run_id"]
        pipeline.advance_stage(
            r2_id,
            "root_and_intelligence_cause",
            {"root_cause": "Regex edge", "intelligence_cause": "Missing case"},
        )
        pipeline.advance_stage(r2_id, "dev_case", {"dev_case_id": "dc2", "repro_spec": {"x": 1}})
        v1 = _make_clean_candidate("v1", "omega_core/fast_json.py", "v1")
        v1_alt = _make_clean_candidate("v1_alt", "omega_core/fast_json.py", "v1_alt")
        pipeline.advance_stage(r2_id, "competing_candidates", {"candidates": [v1, v1_alt]})
        pipeline.advance_stage(
            r2_id,
            "independent_bench",
            {"selected_candidate_id": "v1", "score_before": 0.5, "score_after": 0.9, "eval_report": clean_eval},
        )
        pipeline.advance_stage(r2_id, "holdout_eval", {"regressions": 0, "passed": True, "eval_report": clean_eval})
        pipeline.advance_stage(r2_id, "resource_regression_analysis", {"latency_ratio": 0.9})
        pipeline.advance_stage(r2_id, "cold_review", {"reviewer_id": "cold_2", "proposer_id": "b2", "approved": True})
        staged2 = pipeline.advance_stage(r2_id, "staged_candidate", {})
        hash_v1 = staged2["staged_candidate_hash"]
        stale_tok = pipeline.issue_owner_approval_token(r2_id, hash_v1, owner_id="giorgi_owner")

        # Mutate staged candidate to v2 (hash changes!).
        v2 = _make_clean_candidate("v1", "omega_core/fast_json.py", "v2_mutated")
        updated2 = pipeline.update_staged_candidate(r2_id, v2)
        hash_v2 = updated2["staged_candidate_hash"]
        stale_attempt = pipeline.activate_candidate(
            r2_id,
            owner_approval_token=stale_tok.token,
            candidate_hash=hash_v2,
        )
        checks.append(
            {
                "name": "veto_cheat_6_stale_approval_after_hash_change",
                "passed": (
                    hash_v1 != hash_v2
                    and stale_attempt["blocked"] is True
                    and stale_attempt["activated"] is False
                ),
                "detail": stale_attempt.get("reason", ""),
            }
        )

        # -------------------------------------------------------------------
        # Part 3: Specialist Forge — Distill recurring LLM extraction to $0
        # -------------------------------------------------------------------
        forge = SpecialistForge(omega_home=iso_home)
        traces = [
            {
                "pattern_kind": "json_extraction",
                "prompt": "Extract JSON payload from markdown output",
                "input_text": 'Report:\n```json\n{"ticker": "NVDA", "score": 92}\n```',
                "latency_ms": 420.0,
                "cost_usd": 0.0024,
                "tokens": 680,
            },
            {
                "pattern_kind": "json_extraction",
                "prompt": "Extract JSON payload from markdown output",
                "input_text": 'Result -> {"ok": true, "count": 7} end',
                "latency_ms": 390.0,
                "cost_usd": 0.0021,
                "tokens": 610,
            },
            {
                "pattern_kind": "json_extraction",
                "prompt": "Extract JSON payload from markdown output",
                "input_text": '{"status": "READY", "items": [1, 2, 3]}',
                "latency_ms": 410.0,
                "cost_usd": 0.0022,
                "tokens": 640,
            },
        ]
        detected = forge.inspect_traces(traces, min_occurrences=3)

        def _slow_baseline_extractor(raw: str) -> Any:
            # Simulates uncompiled multi-pass LLM/wrapper overhead on the same inputs.
            acc = 0
            for i in range(400):
                acc += i ^ len(raw)
            _ = acc
            return deterministic_json_extract(raw)

        samples = [
            {"input_text": 'Report:\n```json\n{"ticker": "NVDA", "score": 92}\n```', "expected": {"ticker": "NVDA", "score": 92}},
            {"input_text": 'Result -> {"ok": true, "count": 7} end', "expected": {"ok": True, "count": 7}},
            {"input_text": '{"status": "READY", "items": [1, 2, 3]}', "expected": {"status": "READY", "items": [1, 2, 3]}},
        ]
        forge_res = forge.forge_specialist(
            detected[0].pattern_kind,
            samples,
            baseline_fn=_slow_baseline_extractor,
            baseline_cost_usd=0.0022,
            benchmark_iterations=60,
        )
        checks.append(
            {
                "name": "specialist_forge_distill_and_speedup",
                "passed": (
                    len(detected) == 1
                    and forge_res["passed"] is True
                    and forge_res["cost_after_usd"] == 0.0
                    and forge_res["accuracy_after"] == 1.0
                    and forge_res["speedup_x"] > 1.0
                ),
                "speedup_x": forge_res["speedup_x"],
                "latency_before_ms": forge_res["latency_before_ms"],
                "latency_after_ms": forge_res["latency_after_ms"],
            }
        )

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "ok": passed_count == len(checks),
        "passed": passed_count,
        "total": len(checks),
        "counts": dict(Counter("PASS" if c["passed"] else "FAIL" for c in checks)),
        "checks": checks,
    }


def main() -> int:
    report = run_controlled_rsi_selftest()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
