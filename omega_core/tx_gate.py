"""OMEGA Execution-Contract Gate (Code Ownership, Non-Consensus Ingestion, Hard Constraint Filter, Receipts).

Replaces prose-policing hook bloat with 4 deterministic, $0.00 stdlib primitives:
1. Transactional Code Ownership: py_compile check on dirty .py files + recoverable
   quarantine patch (and opt-in auto-revert via OMEGA_AUTO_REVERT_BROKEN=1) so broken
   unverified edits never silently sit on main.
2. Structural Non-Consensus Filter: drops generic SEO/blog domains and stale >3yr items
   at data-ingestion time and enforces >=2 orthogonal source lanes.
3. Hard Deterministic Constraint Filter: fail-closed enforcement of explicit numeric,
   time-window (e.g. max_hours_to_close <= 2), principal-floor, workspace-path, and
   forbidden-term bounds BEFORE any action or spend.
4. Benchmark-Delta & Radical Subtraction Receipt: machine-checked before/after metrics.
"""
from __future__ import annotations

import datetime
import json
import os
import py_compile
import re
import subprocess
import time
import urllib.parse
from typing import Any

SEO_BLOG_DOMAINS = frozenset({
    "medium.com",
    "towardsdatascience.com",
    "geeksforgeeks.org",
    "w3schools.com",
    "makeuseof.com",
    "howtogeek.com",
    "lifewire.com",
    "techradar.com",
    "tomsguide.com",
    "zapier.com",
    "hubspot.com",
    "forbes.com",
})

_PRIMARY_CODE_DOMAINS = ("github.com", "gitlab.com", "android.googlesource.com", "kernel.org", "chromium.googlesource.com", "docs.python.org")
_CN_RU_DOMAINS = ("v2ex.com", "juejin.cn", "zhihu.com", "habr.com", "csdn.net", "gitee.com", "cnblogs.com")
_PAPER_DOMAINS = ("arxiv.org", "huggingface.co", "openreview.net", "aclanthology.org", "dl.acm.org")
_YEAR_RX = re.compile(r"\b(20\d{2})\b")


def _git(repo_root: str, args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"


def list_dirty_files(repo_root: str) -> list[str]:
    """Return repo-relative paths of modified or untracked files."""
    rc, out, _ = _git(repo_root, ["status", "--porcelain"])
    if rc != 0:
        return []
    files: list[str] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        path = path.strip('"')
        if path:
            files.append(path)
    return files


def py_compile_dirty(repo_root: str, files: list[str] | None = None) -> dict[str, Any]:
    """Deterministically syntax-check all modified/specified .py files (<10ms typical)."""
    t0 = time.perf_counter()
    targets = files if files is not None else list_dirty_files(repo_root)
    py_targets = [f for f in targets if f.endswith(".py")]
    errors: list[dict[str, str]] = []
    checked: list[str] = []

    for rel in py_targets:
        full = rel if os.path.isabs(rel) else os.path.join(repo_root, rel)
        if not os.path.isfile(full):
            continue
        checked.append(rel)
        try:
            py_compile.compile(full, doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append({"file": rel, "error": str(exc.msg)})
        except Exception as exc:
            errors.append({"file": rel, "error": f"{type(exc).__name__}: {exc}"})

    return {
        "ok": len(errors) == 0,
        "checked": checked,
        "errors": errors,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def quarantine_dirty_edits(
    repo_root: str,
    state_dir: str,
    conv_id: str,
    reason: str,
    *,
    restore: bool | None = None,
) -> dict[str, Any]:
    """Snapshot dirty git diff into state_dir/quarantine/ so broken edits never vanish or silently ship.

    If `restore` is True (or OMEGA_AUTO_REVERT_BROKEN=1 when restore is None), reverts tracked dirty
    files after writing the recoverable .patch file.
    """
    qdir = os.path.join(state_dir, "quarantine")
    os.makedirs(qdir, exist_ok=True)
    ts = int(time.time())
    safe_cid = re.sub(r"[^a-zA-Z0-9_-]", "", conv_id or "default")[:32] or "default"

    dirty = list_dirty_files(repo_root)
    rc_diff, diff_txt, _ = _git(repo_root, ["diff", "HEAD"])
    patch_path = os.path.join(qdir, f"{ts}_{safe_cid}.patch")
    receipt_path = os.path.join(qdir, f"{ts}_{safe_cid}.json")

    if rc_diff == 0 and diff_txt:
        with open(patch_path, "w", encoding="utf-8") as f:
            f.write(diff_txt)
    else:
        patch_path = ""

    should_restore = (
        restore
        if restore is not None
        else os.environ.get("OMEGA_AUTO_REVERT_BROKEN", "0") == "1"
    )
    reverted = False
    if should_restore and patch_path:
        rc_co, _, _ = _git(repo_root, ["checkout", "--", "."])
        reverted = rc_co == 0

    receipt = {
        "ts": ts,
        "conv_id": safe_cid,
        "reason": reason[:300],
        "dirty_files": dirty[:50],
        "patch_path": patch_path,
        "reverted": reverted,
    }
    with open(receipt_path, "w", encoding="utf-8") as f:
        json.dump(receipt, f, indent=2)
    receipt["receipt_path"] = receipt_path
    return receipt


def _classify_lane(url: str, title: str = "") -> str:
    host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    low_title = (title or "").lower()
    if any(host == d or host.endswith("." + d) for d in _PRIMARY_CODE_DOMAINS):
        if "/issues" in url or "/pull" in url or "bug" in low_title or "regression" in low_title:
            return "hostile_issues"
        return "primary_code"
    if any(host == d or host.endswith("." + d) for d in _CN_RU_DOMAINS):
        return "cn_ru_alt"
    if any(host == d or host.endswith("." + d) for d in _PAPER_DOMAINS):
        return "papers_specs"
    if "issue" in low_title or "postmortem" in low_title or "benchmark" in low_title:
        return "hostile_issues"
    return "other"


def audit_research_lanes(
    items: list[dict[str, Any]],
    *,
    min_lanes: int = 2,
    max_age_years: int = 3,
    current_year: int | None = None,
    preserve_primary: bool = False,
) -> dict[str, Any]:
    """Enforce non-consensus at data-ingestion time: drop SEO/blog & stale items, require >=min_lanes."""
    yr_now = current_year or datetime.datetime.now(datetime.UTC).year
    survivors: list[dict[str, Any]] = []
    dropped_seo = 0
    dropped_stale = 0
    lanes: set[str] = set()

    for item in items:
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or item.get("text") or "").strip()
        host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")

        if any(host == d or host.endswith("." + d) for d in SEO_BLOG_DOMAINS):
            dropped_seo += 1
            continue

        lane = _classify_lane(url, title)
        primary_lane = lane in {"primary_code", "papers_specs", "cn_ru_alt", "hostile_issues"} or str(item.get("edge_lane") or "") in {
            "github_primary",
            "papers_primary",
            "cn_ru_practitioner",
            "niche_feed",
        }
        years = [int(y) for y in _YEAR_RX.findall(f"{url} {title} {snippet}")]
        if years and max(years) < (yr_now - max_age_years) and not (preserve_primary and primary_lane):
            dropped_stale += 1
            continue

        lanes.add(lane)
        survivors.append({**item, "lane": lane})

    real_lanes = sorted(lane for lane in lanes if lane != "other")
    ok = len(real_lanes) >= min_lanes and len(survivors) >= min_lanes
    return {
        "ok": ok,
        "status": "OK" if ok else "INSUFFICIENT_SIGNAL",
        "lanes": real_lanes,
        "survivor_count": len(survivors),
        "dropped_seo": dropped_seo,
        "dropped_stale": dropped_stale,
        "survivors": survivors,
    }


def _parse_iso_utc(raw: Any) -> datetime.datetime | None:
    if isinstance(raw, datetime.datetime):
        return raw.astimezone(datetime.UTC) if raw.tzinfo else raw.replace(tzinfo=datetime.UTC)
    if not isinstance(raw, str) or not raw.strip():
        return None
    txt = raw.strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(txt)
        return dt.astimezone(datetime.UTC) if dt.tzinfo else dt.replace(tzinfo=datetime.UTC)
    except ValueError:
        return None


def _as_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
        return num if num == num else None  # reject NaN
    except (TypeError, ValueError):
        return None


def enforce_action_constraints(
    candidate: dict[str, Any],
    constraints: dict[str, Any],
    *,
    now_utc: datetime.datetime | None = None,
) -> dict[str, Any]:
    """Fail-closed deterministic pre-execution constraint gate.

    Enforces explicit numeric, time-window, principal-floor, workspace-path, and
    forbidden-term bounds BEFORE any action, order, or spend executes.
    """
    now = _parse_iso_utc(now_utc) or datetime.datetime.now(datetime.UTC)
    violations: list[dict[str, Any]] = []
    computed: dict[str, Any] = {}

    # 1. Required fields (fail-closed)
    for field in constraints.get("required_fields") or []:
        val = candidate.get(field)
        if val is None or (isinstance(val, str) and not val.strip()):
            violations.append({
                "code": "MISSING_REQUIRED_FIELD",
                "detail": f"required field {field!r} is missing or empty",
            })

    # 2. Time-to-close window (kills Polymarket 2-year market when <=2h specified)
    max_h = _as_float(constraints.get("max_hours_to_close"))
    min_h = _as_float(constraints.get("min_hours_to_close"))
    if max_h is not None or min_h is not None:
        hours_to_close = _as_float(candidate.get("hours_to_close"))
        if hours_to_close is None:
            for key in ("close_time", "expires_at", "end_date", "end_date_iso"):
                dt = _parse_iso_utc(candidate.get(key))
                if dt is not None:
                    hours_to_close = (dt - now).total_seconds() / 3600.0
                    break
        if hours_to_close is None:
            violations.append({
                "code": "MISSING_OR_UNPARSEABLE_EXPIRY",
                "detail": "time-window constraint active but candidate has no parseable hours_to_close/close_time",
            })
        else:
            computed["hours_to_close"] = round(hours_to_close, 4)
            if hours_to_close < 0:
                violations.append({
                    "code": "ALREADY_EXPIRED",
                    "detail": f"candidate already closed ({hours_to_close:.2f}h ago)",
                })
            if max_h is not None and hours_to_close > max_h:
                violations.append({
                    "code": "EXPIRY_EXCEEDS_MAX_HOURS",
                    "detail": f"hours_to_close={hours_to_close:.2f}h exceeds max_hours_to_close={max_h:.2f}h",
                })
            if min_h is not None and hours_to_close < min_h:
                violations.append({
                    "code": "EXPIRY_BELOW_MIN_HOURS",
                    "detail": f"hours_to_close={hours_to_close:.2f}h below min_hours_to_close={min_h:.2f}h",
                })

    # 3. Stake ceiling & principal floor (fail-closed)
    max_stake = _as_float(constraints.get("max_stake"))
    principal_floor = _as_float(constraints.get("principal_floor"))
    stake = _as_float(candidate.get("stake") if "stake" in candidate else candidate.get("cost_usd"))
    if max_stake is not None:
        if stake is None:
            violations.append({
                "code": "MISSING_STAKE",
                "detail": "max_stake constraint active but candidate stake/cost_usd is missing",
            })
        elif stake < 0 or stake > max_stake:
            violations.append({
                "code": "STAKE_EXCEEDS_MAX",
                "detail": f"stake={stake} violates 0 <= stake <= {max_stake}",
            })

    if principal_floor is not None:
        capital = _as_float(candidate.get("remaining_capital") if "remaining_capital" in candidate else candidate.get("capital"))
        if capital is None or stake is None:
            violations.append({
                "code": "MISSING_CAPITAL_OR_STAKE",
                "detail": "principal_floor active but capital or stake is missing",
            })
        else:
            post_capital = round(capital - stake, 4)
            computed["post_capital"] = post_capital
            if post_capital < principal_floor:
                violations.append({
                    "code": "PRINCIPAL_FLOOR_BREACH",
                    "detail": f"post_capital={post_capital} breaches principal_floor={principal_floor}",
                })

    # 4. Workspace path scope guard
    allowed_prefixes = constraints.get("allowed_workspace_prefixes") or []
    if allowed_prefixes:
        raw_path = str(candidate.get("workspace_path") or candidate.get("path") or "").strip()
        if not raw_path:
            violations.append({
                "code": "MISSING_WORKSPACE_PATH",
                "detail": "allowed_workspace_prefixes active but candidate path is missing",
            })
        else:
            resolved = os.path.realpath(os.path.expanduser(raw_path))
            norm_prefixes = [os.path.realpath(os.path.expanduser(p)) for p in allowed_prefixes]
            if not any(resolved == pref or resolved.startswith(pref + os.sep) for pref in norm_prefixes):
                violations.append({
                    "code": "WORKSPACE_OUT_OF_BOUNDS",
                    "detail": f"path {resolved!r} is outside allowed prefixes {norm_prefixes!r}",
                })

    # 5. Forbidden terms (banned equipment / banned action patterns)
    forbidden = [str(t).strip().lower() for t in (constraints.get("forbidden_terms") or []) if str(t).strip()]
    if forbidden:
        blob = " ".join(
            str(candidate.get(k) or "")
            for k in ("title", "description", "text", "market", "command", "summary")
        ).lower()
        matched = [term for term in forbidden if term in blob]
        if matched:
            violations.append({
                "code": "FORBIDDEN_TERM_MATCH",
                "detail": f"matched forbidden terms: {matched}",
            })

    ok = len(violations) == 0
    return {
        "ok": ok,
        "decision": "ALLOW" if ok else "BLOCK",
        "violations": violations,
        "computed": computed,
    }


def filter_candidates_deterministic(
    candidates: list[dict[str, Any]],
    constraints: dict[str, Any],
    *,
    now_utc: datetime.datetime | None = None,
) -> dict[str, Any]:
    """Deterministically partition candidate actions into allowed vs. blocked."""
    allowed: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for item in candidates:
        verdict = enforce_action_constraints(item, constraints, now_utc=now_utc)
        if verdict["ok"]:
            allowed.append({**item, "_gate": verdict})
        else:
            blocked.append({**item, "_gate": verdict})
    return {
        "ok": len(allowed) > 0,
        "allowed_count": len(allowed),
        "blocked_count": len(blocked),
        "allowed": allowed,
        "blocked": blocked,
    }


def benchmark_receipt(
    metric: str,
    baseline: float,
    after: float,
    *,
    lower_is_better: bool = True,
    net_loc: int = 0,
    tests_passed: bool = False,
) -> dict[str, Any]:
    """Emit a machine-checked Before/After + Radical Subtraction receipt."""
    ratio = 0.0 if baseline <= 0 or after <= 0 else round(baseline / after if lower_is_better else after / baseline, 3)
    improved = (after < baseline) if lower_is_better else (after > baseline)
    radical_subtraction = net_loc < 0 and tests_passed and (improved or abs(after - baseline) <= baseline * 0.02)
    return {
        "metric": metric,
        "baseline": baseline,
        "after": after,
        "delta_x": ratio,
        "improved": improved,
        "net_loc": net_loc,
        "tests_passed": tests_passed,
        "radical_subtraction_win": radical_subtraction,
        "accepted": bool(tests_passed and (improved or radical_subtraction)),
    }
