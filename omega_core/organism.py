"""Closed signal, decision, execution, outcome, and routing-prior loop."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from . import OmegaPaths, ensure_dirs, get_paths


def _db_path(paths: OmegaPaths) -> str:
    return os.path.join(paths.state_dir, "organism.db")


def _connect(paths: OmegaPaths) -> sqlite3.Connection:
    ensure_dirs(paths)
    con = sqlite3.connect(_db_path(paths), timeout=10.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS organism_events (
            event_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            ts INTEGER NOT NULL,
            kind TEXT NOT NULL,
            signal_key TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS organism_state (
            signal_key TEXT PRIMARY KEY,
            wins INTEGER NOT NULL DEFAULT 0,
            failures INTEGER NOT NULL DEFAULT 0,
            last_outcome TEXT NOT NULL DEFAULT '',
            last_metric REAL NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL
        );
        """
    )
    return con


def _event_id(run_id: str, kind: str, signal_key: str) -> str:
    raw = f"{run_id}:{kind}:{signal_key}:{time.time_ns()}".encode()
    return hashlib.sha256(raw).hexdigest()[:20]


def _insert_event(con: sqlite3.Connection, run_id: str, kind: str, signal_key: str, payload: dict[str, Any]) -> str:
    event_id = _event_id(run_id, kind, signal_key)
    con.execute(
        "INSERT INTO organism_events(event_id, run_id, ts, kind, signal_key, payload) VALUES (?, ?, ?, ?, ?, ?)",
        (event_id, run_id, int(time.time()), kind, signal_key[:500], json.dumps(payload, default=str)),
    )
    return event_id


def _signal_key(play: dict[str, Any]) -> str:
    urls = play.get("evidence_urls") or []
    raw = str(play.get("url") or (urls[0] if urls else play.get("workspace_path") or play.get("title") or ""))
    return raw[:500]


def _outcome_name(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in ("win", "success", "ok", "passed", "200"):
        return "win"
    if text in ("blocked", "skip", "skipped"):
        return "blocked"
    return "failure"


_SYNTHETIC_CONV_RX = re.compile(r"^(?:e2e_|txgate_|test_|replay_|sec_check|eval_|unfakeable)")
_SYNTHETIC_TAG_RX = re.compile(r"^(?:test|unit_test|e2e|unfakeable|synthetic)(?:[._:-]|$)", re.IGNORECASE)


def is_synthetic_telemetry(record: Any) -> bool:
    if not isinstance(record, dict):
        return False
    if record.get("synthetic") is True or str(record.get("origin") or "").lower() in {"synthetic", "test"}:
        return True
    conv = str(record.get("conv") or record.get("conversationId") or record.get("conversation_id") or "")
    if _SYNTHETIC_CONV_RX.match(conv):
        return True
    tag = str(record.get("tag") or record.get("type") or "")
    return bool(_SYNTHETIC_TAG_RX.match(tag))


def _finite_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number == number and abs(number) != float("inf") else default


def record_signal(run_id: str, question: str, finding: dict[str, Any], paths: OmegaPaths) -> str:
    key = _signal_key(finding)
    evidence = finding.get("evidence") or {}
    payload = {
        "question": question,
        "title": str(finding.get("title") or "")[:240],
        "url": key,
        "asymmetry_score": _finite_float(finding.get("asymmetry_score")),
        "edge_lane": str(finding.get("edge_lane") or ""),
        "fetch_ok": bool(finding.get("fetch_ok")),
        "evidence_counts": {name: len(evidence.get(name) or []) for name in ("numbers", "mechanisms", "contradictions")},
    }
    con = _connect(paths)
    try:
        event_id = _insert_event(con, run_id, "signal", key, payload)
        con.commit()
        return event_id
    finally:
        con.close()


def record_decision(run_id: str, question: str, plays: list[dict[str, Any]], selected: dict[str, Any] | None, paths: OmegaPaths) -> str:
    key = _signal_key(selected) if selected else ""
    payload = {
        "question": question,
        "selected": key,
        "ranking": [
            {
                "signal_key": _signal_key(play),
                "compound_score": _finite_float(play.get("compound_score")),
                "historical_utility": _finite_float(play.get("historical_utility"), 0.5),
                "gate": str((play.get("_gate") or {}).get("decision") or ""),
            }
            for play in plays
        ],
    }
    con = _connect(paths)
    try:
        event_id = _insert_event(con, run_id, "decision", key, payload)
        con.commit()
        return event_id
    finally:
        con.close()


def record_execution(run_id: str, play: dict[str, Any], receipt: dict[str, Any], paths: OmegaPaths) -> str:
    key = _signal_key(play)
    payload = {
        "status": str(receipt.get("status") or ""),
        "outcome": _outcome_name(receipt.get("outcome")),
        "metric": _finite_float(receipt.get("metric")),
        "verification_url": str(receipt.get("verification_url") or ""),
    }
    con = _connect(paths)
    try:
        event_id = _insert_event(con, run_id, "execution", key, payload)
        con.commit()
        return event_id
    finally:
        con.close()


def record_outcome(
    run_id: str,
    question: str,
    play: dict[str, Any],
    outcome: Any,
    metric: Any,
    paths: OmegaPaths,
    *,
    persist_episode: bool = True,
) -> dict[str, Any]:
    key = _signal_key(play)
    outcome_name = _outcome_name(outcome)
    metric_value = _finite_float(metric)
    win = 1 if outcome_name == "win" else 0
    failure = 0 if outcome_name == "win" else 1
    con = _connect(paths)
    try:
        _insert_event(
            con,
            run_id,
            "outcome",
            key,
            {"question": question, "outcome": outcome_name, "metric": metric_value},
        )
        con.execute(
            """
            INSERT INTO organism_state(signal_key, wins, failures, last_outcome, last_metric, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(signal_key) DO UPDATE SET
                wins=wins+excluded.wins,
                failures=failures+excluded.failures,
                last_outcome=excluded.last_outcome,
                last_metric=excluded.last_metric,
                updated_at=excluded.updated_at
            """,
            (key, win, failure, outcome_name, metric_value, int(time.time())),
        )
        con.commit()
        row = con.execute("SELECT * FROM organism_state WHERE signal_key=?", (key,)).fetchone()
    finally:
        con.close()
    wins = int(row["wins"]) if row else win
    failures = int(row["failures"]) if row else failure
    utility = (wins + 1.0) / (wins + failures + 2.0)
    episode: dict[str, Any] = {"ok": True, "skipped": True} if not persist_episode else {"ok": False, "error": "not_attempted"}
    if persist_episode:
        try:
            from .episodes import episode_add

            episode = episode_add(
                domain=question[:60],
                goal=question,
                strategy=f"{play.get('title', '')} {key}".strip(),
                outcome=outcome_name,
                tools_used="edge-engine-organism",
                leverage_metric=f"{metric_value:.6f}",
                lesson=f"{outcome_name}: {play.get('title', '')} {key}".strip(),
                paths=paths,
            )
        except Exception as exc:
            episode = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:240]}
    return {
        "signal_key": key,
        "outcome": outcome_name,
        "wins": wins,
        "failures": failures,
        "utility": round(utility, 6),
        "episode": episode,
    }


def _state_utility(con: sqlite3.Connection, key: str) -> float | None:
    row = con.execute("SELECT wins, failures FROM organism_state WHERE signal_key=?", (key,)).fetchone()
    if row is None:
        return None
    wins, failures = int(row["wins"]), int(row["failures"])
    return (wins + 1.0) / (wins + failures + 2.0)


def _episode_utility(episodes: list[dict[str, Any]], key: str) -> float | None:
    matches = [
        episode
        for episode in episodes
        if key and (key in str(episode.get("strategy") or "") or key in str(episode.get("lesson") or ""))
    ]
    if not matches:
        return None
    wins = sum(1 for episode in matches if _outcome_name(episode.get("outcome")) == "win")
    failures = len(matches) - wins
    return (wins + 1.0) / (wins + failures + 2.0)


def _subsystem_key(subsystem: str, key: Any, question: str = "", scope: str = "") -> str:
    clean_subsystem = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(subsystem or "subsystem")).strip("_")[:48] or "subsystem"
    clean_key = str(key or "unknown").strip()[:400] or "unknown"
    context = hashlib.sha256(f"{question}\n{scope}".encode()).hexdigest()[:12]
    return f"{clean_subsystem}://{context}://{clean_key}"


def record_subsystem_outcomes(
    subsystem: str,
    outcomes: list[dict[str, Any]],
    *,
    question: str = "",
    scope: str = "",
    paths: OmegaPaths | None = None,
    synthetic: bool = False,
) -> list[dict[str, Any]]:
    p = paths or get_paths()
    con = _connect(p)
    results: list[dict[str, Any]] = []
    try:
        for item in outcomes:
            if not isinstance(item, dict):
                continue
            key = _subsystem_key(subsystem, item.get("key"), question, scope)
            outcome_name = _outcome_name(item.get("outcome"))
            metric_value = _finite_float(item.get("metric"))
            is_synthetic = bool(synthetic or item.get("synthetic") or is_synthetic_telemetry(item))
            run_id = f"{subsystem}-{time.time_ns()}-{len(results)}"
            _insert_event(
                con,
                run_id,
                "outcome",
                key,
                {"question": question, "scope": scope, "outcome": outcome_name, "metric": metric_value,
                 "subsystem": subsystem, "synthetic": is_synthetic},
            )
            if is_synthetic:
                results.append({"signal_key": key, "outcome": outcome_name, "synthetic": True, "skipped": True})
                continue
            win = 1 if outcome_name == "win" else 0
            failure = 0 if outcome_name == "win" else 1
            con.execute(
                """
                INSERT INTO organism_state(signal_key, wins, failures, last_outcome, last_metric, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_key) DO UPDATE SET
                    wins=wins+excluded.wins,
                    failures=failures+excluded.failures,
                    last_outcome=excluded.last_outcome,
                    last_metric=excluded.last_metric,
                    updated_at=excluded.updated_at
                """,
                (key, win, failure, outcome_name, metric_value, int(time.time())),
            )
            row = con.execute("SELECT wins, failures FROM organism_state WHERE signal_key=?", (key,)).fetchone()
            wins = int(row["wins"]) if row else win
            failures = int(row["failures"]) if row else failure
            results.append({
                "signal_key": key,
                "outcome": outcome_name,
                "wins": wins,
                "failures": failures,
                "utility": round((wins + 1.0) / (wins + failures + 2.0), 6),
            })
        con.commit()
    finally:
        con.close()
    return results


def record_subsystem_outcome(
    subsystem: str,
    key: Any,
    outcome: Any,
    *,
    metric: Any = 0.0,
    question: str = "",
    scope: str = "",
    paths: OmegaPaths | None = None,
    title: str = "",
    persist_episode: bool = False,
    synthetic: bool = False,
) -> dict[str, Any]:
    p = paths or get_paths()
    namespaced = _subsystem_key(subsystem, key, question, scope)
    if persist_episode and not synthetic:
        play = {"title": title or str(key), "evidence_urls": [namespaced]}
        return record_outcome(
            f"{subsystem}-{time.time_ns()}",
            question or str(subsystem),
            play,
            outcome,
            metric,
            p,
            persist_episode=True,
        )
    results = record_subsystem_outcomes(
        subsystem,
        [{"key": key, "outcome": outcome, "metric": metric}],
        question=question,
        scope=scope,
        paths=p,
        synthetic=synthetic,
    )
    return results[0] if results else {"ok": False, "error": "outcome_not_recorded"}


def priors_for(
    subsystem: str,
    keys: list[Any],
    *,
    question: str = "",
    scope: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, dict[str, Any]]:
    p = paths or get_paths()
    raw_keys = list(dict.fromkeys(str(key) for key in keys if str(key)))
    namespaced = {key: _subsystem_key(subsystem, key, question, scope) for key in raw_keys}
    result: dict[str, dict[str, Any]] = {
        key: {"signal_key": namespaced[key], "utility": 0.5, "source": "default"}
        for key in raw_keys
    }
    if not raw_keys:
        return result
    con = _connect(p)
    try:
        placeholders = ",".join("?" for _ in namespaced.values())
        rows = con.execute(
            f"SELECT signal_key, wins, failures, last_outcome FROM organism_state WHERE signal_key IN ({placeholders})",
            tuple(namespaced.values()),
        ).fetchall()
    finally:
        con.close()
    by_namespaced = {namespaced[key]: key for key in raw_keys}
    missing: list[str] = []
    for row in rows:
        raw = by_namespaced.get(row["signal_key"])
        if raw is None:
            continue
        wins, failures = int(row["wins"]), int(row["failures"])
        result[raw] = {
            "signal_key": row["signal_key"],
            "utility": round((wins + 1.0) / (wins + failures + 2.0), 6),
            "source": "state",
            "wins": wins,
            "failures": failures,
            "last_outcome": row["last_outcome"],
        }
    missing = [key for key in raw_keys if result[key]["source"] == "default" and question]
    if missing:
        try:
            from .episodes import episode_recall

            episodes = episode_recall(question, limit=50, paths=p).get("episodes") or []
        except Exception:
            episodes = []
        for key in missing:
            utility = _episode_utility(episodes, namespaced[key])
            if utility is not None:
                result[key] = {
                    "signal_key": namespaced[key],
                    "utility": round(utility, 6),
                    "source": "episodes",
                }
    return result


def subsystem_prior(
    subsystem: str,
    key: Any,
    *,
    question: str = "",
    scope: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    raw = str(key)
    return priors_for(subsystem, [raw], question=question, scope=scope, paths=paths).get(
        raw,
        {"signal_key": _subsystem_key(subsystem, raw, question, scope), "utility": 0.5, "source": "default"},
    )


def _merge_prior_maps(primary: dict[str, dict[str, Any]], *fallbacks: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    merged = {key: dict(value) for key, value in primary.items()}
    for fallback in fallbacks:
        for key, value in fallback.items():
            if key in merged and merged[key].get("source") == "default" and value.get("source") != "default":
                merged[key] = dict(value)
    return merged


def model_priors_for(
    keys: list[Any],
    *,
    question: str = "",
    scope: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, dict[str, Any]]:
    raw_keys = list(dict.fromkeys(str(key) for key in keys if str(key)))
    canonical = priors_for("model", raw_keys, paths=paths)
    harness = priors_for("harness", raw_keys, question=question, scope=scope, paths=paths)
    exocortex = priors_for("exocortex", raw_keys, paths=paths)
    return _merge_prior_maps(canonical, harness, exocortex)


def source_priors_for(
    keys: list[Any],
    *,
    question: str = "",
    scope: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, dict[str, Any]]:
    raw_keys = list(dict.fromkeys(str(key) for key in keys if str(key)))
    canonical = priors_for("source", raw_keys, paths=paths)
    research = priors_for("research", raw_keys, question=question, scope=scope, paths=paths)
    mind_mirror = priors_for("mind_mirror", raw_keys, paths=paths)
    return _merge_prior_maps(canonical, research, mind_mirror)


def record_truth_outcome(
    model: str = "",
    source: str = "",
    outcome: Any = "failure",
    *,
    metric: Any = 0.0,
    paths: OmegaPaths | None = None,
    synthetic: bool = False,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if str(model or "").strip():
        records.append(record_subsystem_outcome(
            "model", str(model).strip(), outcome, metric=metric, paths=paths, synthetic=synthetic,
        ))
    if str(source or "").strip():
        records.append(record_subsystem_outcome(
            "source", str(source).strip(), outcome, metric=metric, paths=paths, synthetic=synthetic,
        ))
    return records


def evolution_hotspots(*, paths: OmegaPaths | None = None, limit: int = 10) -> list[dict[str, Any]]:
    return failure_hotspots(paths=paths, limit=limit)


def record_evolution_outcome(
    engine: str,
    target: str,
    outcome: Any,
    *,
    metric: Any = 0.0,
    question: str = "",
    scope: str = "",
    paths: OmegaPaths | None = None,
    synthetic: bool = False,
) -> dict[str, Any]:
    key = f"{str(engine or 'unknown').strip()}|{str(target or 'unknown').strip()}"
    return record_subsystem_outcome(
        "evolution", key, outcome, metric=metric, question=question, scope=scope,
        paths=paths, synthetic=synthetic,
    )


def evolution_promotion_gate(
    candidate: dict[str, Any],
    *,
    changed_paths: list[str] | None = None,
    protected_prefixes: tuple[str, ...] = (),
    max_changed_files: int | None = None,
    max_changed_lines: int | None = None,
) -> dict[str, Any]:
    candidate = candidate if isinstance(candidate, dict) else {}
    regressions: list[str] = []
    for field in ("tests_failed", "ruff_errors", "immutable_violations", "oversized_skills", "regressions", "regression_count"):
        try:
            value = int(candidate.get(field) or 0)
        except (TypeError, ValueError):
            value = 1
        if value > 0:
            regressions.append(f"{field}:{value}")
    if candidate.get("safe") is False:
        regressions.append("safe:false")
    if candidate.get("held_out_ok") is False:
        regressions.append("held_out_ok:false")
    paths = list(changed_paths or [])
    for raw in paths:
        norm = str(raw).replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if any(norm == prefix or norm.startswith(prefix) for prefix in protected_prefixes):
            regressions.append(f"protected_path:{norm}")
    if max_changed_files is not None and len(paths) > int(max_changed_files):
        regressions.append(f"changed_files:{len(paths)}>{int(max_changed_files)}")
    if max_changed_lines is not None:
        try:
            lines = int(candidate.get("changed_lines") or 0)
        except (TypeError, ValueError):
            lines = int(max_changed_lines) + 1
        if lines > int(max_changed_lines):
            regressions.append(f"changed_lines:{lines}>{int(max_changed_lines)}")
    return {"passed": not regressions, "regressions": regressions}


def _hotspot_target(key: str) -> str:
    low = key.lower()
    if "fetch_tier" in low or "omni_fetch" in low:
        return "omega_core/omni_fetch.py"
    if "discovery_lane" in low or "non_consensus" in low:
        return "omega_core/non_consensus_v2.py"
    if "evolution" in low and "|" in key:
        return _hotspot_target(key.split("|", 1)[-1])
    if "plan_build" in low or "coder" in low or "build" in low:
        return "omega_core/plan_build_loop.py"
    if "harness" in low or "provider" in low or "model" in low:
        return "omega_core/harness.py"
    if "goal" in low or "acceptance" in low:
        return "omega_core/goal_drive.py"
    if "research" in low or "fetch" in low or "source" in low:
        return "omega_core/research.py"
    if "exocortex" in low or "mission" in low or "orchestrat" in low:
        return "exocortex/orchestrator.py"
    if "moss" in low or "evolve" in low:
        return "scripts/moss_evolve.py"
    return "omega_core/self_heal.py"


def failure_hotspots(
    *,
    paths: OmegaPaths | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    p = paths or get_paths()
    con = _connect(p)
    try:
        rows = con.execute(
            "SELECT * FROM organism_state WHERE failures > 0 ORDER BY failures DESC, updated_at DESC"
        ).fetchall()
    finally:
        con.close()
    entries: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row["signal_key"])
        wins, failures = int(row["wins"]), int(row["failures"])
        entries[key] = {
            "signal_key": key,
            "subsystem": key.split("://", 1)[0],
            "target": _hotspot_target(key),
            "wins": wins,
            "failures": failures,
            "error_count": 0,
            "utility": round((wins + 1.0) / (wins + failures + 2.0), 6),
            "last_outcome": row["last_outcome"],
        }
    error_counts: dict[str, int] = {}
    for filename in ("errors.jsonl", "friction.jsonl"):
        path = os.path.join(p.state_dir, filename)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(record, dict) or is_synthetic_telemetry(record):
                        continue
                    kind = str(record.get("kind") or record.get("type") or "error")
                    tool = str(record.get("tool") or record.get("action_class") or "")
                    label = f"{kind}:{tool}" if tool else kind
                    error_counts[label] = error_counts.get(label, 0) + 1
        except OSError:
            continue
    for label, count in error_counts.items():
        matched = False
        for key in entries:
            raw = key.split("://", 1)[-1].lower()
            if label.lower() in key.lower() or raw in label.lower():
                entries[key]["error_count"] += count
                matched = True
        if not matched:
            key = f"error://{label}"
            entries[key] = {
                "signal_key": key,
                "subsystem": "error_log",
                "target": _hotspot_target(label),
                "wins": 0,
                "failures": 0,
                "error_count": count,
                "utility": 0.5,
                "last_outcome": "error",
            }
    hotspots = []
    for entry in entries.values():
        entry["impact"] = round(
            entry["failures"] * 2.0 + entry["error_count"] * 3.0 + (1.0 - entry["utility"]) * 10.0,
            3,
        )
        hotspots.append(entry)
    hotspots.sort(key=lambda item: (item["impact"], item["failures"], item["error_count"]), reverse=True)
    return hotspots[: max(1, int(limit))]


def _routing_snapshot(paths: OmegaPaths) -> list[dict[str, Any]]:
    con = _connect(paths)
    try:
        rows = con.execute("SELECT * FROM organism_state ORDER BY updated_at DESC").fetchall()
        return [
            {
                "signal_key": row["signal_key"],
                "wins": int(row["wins"]),
                "failures": int(row["failures"]),
                "utility": round((int(row["wins"]) + 1.0) / (int(row["wins"]) + int(row["failures"]) + 2.0), 6),
                "last_outcome": row["last_outcome"],
            }
            for row in rows
        ]
    finally:
        con.close()


def routing_directive(question: str, paths: OmegaPaths) -> str:
    try:
        snapshot = _routing_snapshot(paths)
    except Exception as exc:
        return f'<omega_organism_routing status="unavailable">{html.escape(type(exc).__name__)}</omega_organism_routing>'
    if not snapshot:
        return ""
    tokens = {token for token in re.findall(r"[\w+-]+", question.lower()) if len(token) >= 3}
    matches = [row for row in snapshot if any(token in row["signal_key"].lower() for token in tokens)]
    evidence_rows = [
        row for row in snapshot
        if not ("://" in row["signal_key"] and not row["signal_key"].startswith(("http://", "https://")))
    ]
    candidates = matches or evidence_rows or snapshot[:3]
    best = max(candidates, key=lambda row: float(row.get("utility") or 0.0))
    key = html.escape(str(best["signal_key"]), quote=True)
    outcome = html.escape(str(best.get("last_outcome") or ""), quote=True)
    utility = float(best.get("utility") or 0.0)
    return f'<omega_organism_routing signal="{key}" utility="{utility:.6f}" outcome="{outcome}">Use the verified routing prior for the next decision.</omega_organism_routing>'


def _truth_receipt(play: dict[str, Any]) -> dict[str, Any]:
    text = " ".join(str(play.get(key) or "") for key in ("title", "description", "summary", "text"))
    if not re.search(r"\d+\s*\=\s*\d+|throughput|gain\s*:", text, re.IGNORECASE):
        return {"ok": True, "skipped": True}
    try:
        from .veriharness import verify_math_claims

        result = verify_math_claims(text)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:240]}
    failed = result.get("failed") or result.get("mismatches") or result.get("errors") or []
    ok = result.get("ok") is not False and not failed
    return {"ok": bool(ok), "result": result}


def verify_play(play: dict[str, Any], paths: OmegaPaths) -> dict[str, Any]:
    from .edge_engine import fetch_with_stealth_escalation

    urls = play.get("evidence_urls") or []
    url = str(play.get("verification_url") or (urls[0] if urls else ""))
    if not url:
        return {"ok": False, "status": "missing_verification_url", "outcome": "failure", "metric": 0.0}
    fetched = fetch_with_stealth_escalation(url, timeout=2, paths=paths)
    ok = bool(fetched.get("ok"))
    return {
        "ok": ok,
        "status": fetched.get("status") or 0,
        "engine": str(fetched.get("engine") or ""),
        "verification_url": url,
        "outcome": "win" if ok else "failure",
        "metric": 1.0 if ok else 0.0,
    }


def _normalize_receipt(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        receipt = dict(raw)
    elif isinstance(raw, bool):
        receipt = {"ok": raw}
    else:
        receipt = {"ok": bool(raw)}
    receipt["ok"] = bool(receipt.get("ok"))
    receipt.setdefault("outcome", "win" if receipt["ok"] else "failure")
    receipt.setdefault("metric", 1.0 if receipt["ok"] else 0.0)
    return receipt


def closed_loop_run(
    question: str,
    *,
    constraints: dict[str, Any] | None = None,
    paths: OmegaPaths | None = None,
    discovery: list[dict[str, Any]] | None = None,
    discovery_budget_s: float = 8.0,
    fetch_timeout: int = 6,
    executor: Callable[[dict[str, Any]], Any] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    from .edge_engine import run_edge_engine
    from .episodes import episode_recall
    from .tx_gate import filter_candidates_deterministic

    p = paths or get_paths()
    run_id = run_id or f"run-{time.time_ns()}"
    try:
        _connect(p).close()
    except Exception as exc:
        return {"ok": False, "error": f"organism_state_unavailable:{type(exc).__name__}: {exc}"[:300], "run_id": run_id}
    edge = run_edge_engine(
        question,
        constraints=constraints or {},
        paths=p,
        discovery=discovery,
        discovery_budget_s=discovery_budget_s,
        fetch_timeout=fetch_timeout,
    )
    for finding in edge.get("findings") or []:
        record_signal(run_id, question, finding, p)
    try:
        recalled = episode_recall(question, limit=50, paths=p)
        episodes = recalled.get("episodes") or []
        memory_error = ""
    except Exception as exc:
        episodes = []
        memory_error = f"{type(exc).__name__}: {exc}"[:240]
    con = _connect(p)
    try:
        ranked: list[dict[str, Any]] = []
        for play in edge.get("plays") or []:
            key = _signal_key(play)
            episode_utility = _episode_utility(episodes, key)
            state_utility = _state_utility(con, key)
            if episode_utility is not None:
                utility, source = episode_utility, "episodes"
            elif state_utility is not None:
                utility, source = state_utility, "state"
            else:
                utility, source = 0.5, "default"
            base = _finite_float(play.get("asymmetry_score"))
            ranked.append({
                **play,
                "signal_key": key,
                "historical_utility": round(utility, 6),
                "history_source": source,
                "compound_score": round(base * utility, 6),
            })
    finally:
        con.close()
    ranked.sort(key=lambda play: float(play.get("compound_score") or 0.0), reverse=True)
    filtered = filter_candidates_deterministic(ranked, constraints or {})
    safe_allowed: list[dict[str, Any]] = []
    safe_blocked = list(filtered["blocked"])
    for play in filtered["allowed"]:
        truth = _truth_receipt(play)
        play["truth_receipt"] = truth
        if truth["ok"]:
            safe_allowed.append(play)
        else:
            play["execution_ready"] = False
            play["_gate"] = {
                "ok": False,
                "decision": "BLOCK",
                "violations": [{"code": "MATH_VERIFICATION_FAILED", "detail": "veriharness rejected the play"}],
                "computed": {},
            }
            safe_blocked.append(play)
    selected = next((play for play in safe_allowed if play.get("execution_ready")), None)
    record_decision(run_id, question, safe_allowed + safe_blocked, selected, p)
    if selected is None:
        receipt = {"ok": False, "status": "no_ready_play", "outcome": "blocked", "metric": 0.0}
        memory_result: dict[str, Any] = {"ok": False, "error": "no_execution"}
    else:
        try:
            raw_receipt = verify_play(selected, p) if executor is None else executor(selected)
            receipt = _normalize_receipt(raw_receipt)
        except Exception as exc:
            receipt = {
                "ok": False,
                "status": f"executor_error:{type(exc).__name__}",
                "outcome": "failure",
                "metric": 0.0,
                "error": str(exc)[:240],
            }
        receipt["outcome"] = _outcome_name(receipt.get("outcome"))
        receipt["metric"] = _finite_float(receipt.get("metric"), 1.0 if receipt["ok"] else 0.0)
        record_execution(run_id, selected, receipt, p)
        try:
            memory_result = record_outcome(run_id, question, selected, receipt["outcome"], receipt["metric"], p)
        except Exception as exc:
            receipt["ok"] = False
            receipt["outcome"] = "failure"
            memory_result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:240]}
    return {
        "ok": bool(selected is not None and receipt.get("ok") and receipt.get("outcome") == "win"),
        "run_id": run_id,
        "question": question,
        "ranked_plays": safe_allowed,
        "blocked": safe_blocked,
        "selected_play": selected,
        "execution": receipt,
        "memory": {
            "episodes_recalled": len(episodes),
            "memory_error": memory_error,
            "outcome": memory_result,
        },
        "routing": _routing_snapshot(p),
        "edge_metrics": {
            "findings": len(edge.get("findings") or []),
            "ready_count": edge.get("ready_count"),
            "noise_dropped": edge.get("noise_dropped"),
        },
    }
