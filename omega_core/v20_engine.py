"""OMEGA v20 Unified Evolution Engine (Ponytail-minimal, zero-bloat).

Consolidates:
1. End-to-end live wiring verification (`verify_wiring`)
2. 4-branch turn-1 router + privacy firewall (`route_branch`)
3. Execution-to-Code Fast-Path Compiler (`compile_fastpaths`)
4. Nightly Red-Team Self-Play Arena (`redteam_self_play`)
5. 1-second Git Turn Time-Machine (`checkpoint_turn` / `undo_last_turn`)
6. Daily $0 Frontier Radar (`radar_daily`)
7. Cross-agent AGENTS.md parity + Morning Report (`write_morning_report`)
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import socket
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import swallow as _omega_swallow
from .darwin_loop import _evaluate_candidate
from .free_compute import active_role_chain
from .kernel import get_paths
from .self_model import record_best_trace

HOME = Path.home()
REPO_ROOT = HOME / "projects" / "Absolute-max"
STATE_DIR = HOME / ".antigem" / "state"
MEM_DIR = HOME / ".antigem" / "memory"

SECRET_REGEXES = (
    re.compile(r"apify_api_[A-Za-z0-9]{8,}"),
    re.compile(r"AIzaSy[A-Za-z0-9_\-]{16,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
)

PRIVATE_KWS = re.compile(
    r"\b(visa|vfs|passport|bank|statement|gel|token|api.?key|secret|password|kimberley|david|lydia|pip|military|discharge)\b",
    re.I,
)
RESEARCH_KWS = re.compile(
    r"\b(research|paper|arxiv|chinese|russian|compare|benchmark|scout|radar|scrape|non.?consensus)\b",
    re.I,
)
REVENUE_KWS = re.compile(
    r"\b(apify|actor|kwork|lead|clinic|preview|goodfirms|money|client|pitch|outreach)\b",
    re.I,
)
CODE_KWS = re.compile(
    r"\b(fix|bug|test|refactor|compile|hook|codemode|git|python|clang|build|patch|darwin|omega)\b",
    re.I,
)


def scan_for_secrets(text: str) -> list[str]:
    """Return list of matched secret pattern names (never returns secret values)."""
    hits: list[str] = []
    labels = ("apify_token", "google_api_key", "openai_style_key", "github_pat")
    for label, rx in zip(labels, SECRET_REGEXES):
        if rx.search(text):
            hits.append(label)
    return hits


def route_branch(prompt: str) -> dict[str, Any]:
    """Route turn 1 into 1 of 4 lean specialized branches + privacy enforcement."""
    is_private = bool(PRIVATE_KWS.search(prompt))
    if is_private:
        branch = "personal_goals"
        role = "private"
    elif REVENUE_KWS.search(prompt):
        branch = "revenue_scraping"
        role = "code"
    elif RESEARCH_KWS.search(prompt):
        branch = "deep_research"
        role = "reason"
    elif CODE_KWS.search(prompt):
        branch = "code_fix"
        role = "code"
    else:
        branch = "personal_goals"
        role = "fast"

    models = active_role_chain(role)
    return {
        "branch": branch,
        "role": role,
        "private_only": is_private,
        "models": models,
        "use_codemode_for_multi_edit": branch in ("code_fix", "revenue_scraping"),
    }


def verify_wiring() -> dict[str, Any]:
    """End-to-end live probe of every critical OMEGA pipe (not just file existence)."""
    t0 = time.perf_counter()
    checks: dict[str, Any] = {}

    # 1. omegactld unix socket alive
    sock_path = STATE_DIR / "omegactld.sock"
    daemon_ok = False
    if sock_path.exists():
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(1.5)
            s.connect(str(sock_path))
            s.close()
            daemon_ok = True
        except OSError:
            daemon_ok = False
    checks["omegactld_socket"] = {"ok": daemon_ok, "path": str(sock_path)}

    # 2. All 6 native C binaries present & executable
    bins = [
        "omega-fast",
        "omega-pre-invoke",
        "omega-pre-tool",
        "omega-post-tool",
        "omega-stop-verify",
        "omega-statusline",
    ]
    missing_bins = [b for b in bins if not os.access(HOME / ".local" / "bin" / b, os.X_OK)]
    checks["native_c_hooks"] = {"ok": not missing_bins, "present": len(bins) - len(missing_bins), "missing": missing_bins}

    # 3. Privacy routing locked strictly to zero-retention deepseek
    priv_chain = active_role_chain("private")
    checks["privacy_firewall_route"] = {
        "ok": priv_chain == ["opencode/deepseek-v4.1-flash-free"],
        "chain": priv_chain,
    }

    # 4. Pre-push secret firewall hook installed
    pre_push = REPO_ROOT / ".git" / "hooks" / "pre-push"
    checks["git_secret_firewall"] = {"ok": pre_push.exists() and os.access(pre_push, os.X_OK)}

    # 5. Apify health state
    apify_p = STATE_DIR / "apify_health.json"
    apify_ok = False
    apify_summary = "missing"
    if apify_p.exists():
        try:
            ad = json.loads(apify_p.read_text(encoding="utf-8"))
            actors = ad.get("actors") or {}
            healthy = sum(1 for v in actors.values() if v.get("ok"))
            total = len(actors)
            apify_ok = total > 0 and healthy == total
            apify_summary = f"{healthy}/{total} healthy"
        except Exception as exc:
            apify_summary = f"err:{exc}"
    checks["apify_actors"] = {"ok": apify_ok, "summary": apify_summary}

    # 6. Skill symlink + cartridge env
    skill_link = HOME / ".gemini" / "config" / "skills" / "omega-unified-os"
    checks["skill_symlink"] = {"ok": skill_link.exists() and (skill_link / "SKILL.md").exists()}

    # 7. self_model_best_traces count
    import contextlib
    import sqlite3
    best_count = 0
    sm_db = MEM_DIR / "self_model.db"
    if sm_db.exists():
        try:
            with contextlib.closing(sqlite3.connect(str(sm_db))) as c:
                best_count = int(c.execute("SELECT count(*) FROM self_model_best_traces").fetchone()[0])
        except Exception:
            best_count = -1
    checks["best_traces_learning"] = {"ok": best_count > 0, "count": best_count}

    # 8. start_mcp_bridge.sh valid syntax + heartbeat wired
    bridge_p = HOME / "start_mcp_bridge.sh"
    bridge_ok = False
    if bridge_p.exists():
        b_res = subprocess.run(["bash", "-n", str(bridge_p)], capture_output=True, text=True, timeout=5)
        bridge_ok = b_res.returncode == 0 and "omega_v20_heartbeat.sh" in bridge_p.read_text(encoding="utf-8", errors="ignore")
    checks["start_bridge_syntax"] = {"ok": bridge_ok}

    # 9. BOTH post_tool_audit.py AND live daemon.py enforce CodeMode streak + call VFS spill
    pta_p = REPO_ROOT / "adapters" / "antigem" / "post_tool_audit.py"
    dm_p = REPO_ROOT / "omega_core" / "daemon.py"
    pta_ok = False
    if pta_p.exists() and dm_p.exists():
        pt = pta_p.read_text(encoding="utf-8", errors="ignore")
        dt = dm_p.read_text(encoding="utf-8", errors="ignore")
        pta_ok = (
            "_v20_spill_large_output(tool, payload)" in pt
            and "OMEGA CodeMode Enforcer" in pt
            and "_v20_spill_large_output(tool, payload)" in dt
            and "OMEGA CodeMode Enforcer" in dt
        )
    checks["codemode_hook_enforced"] = {"ok": pta_ok}

    passed = sum(1 for v in checks.values() if v.get("ok"))
    return {
        "ok": passed == len(checks),
        "passed": passed,
        "total": len(checks),
        "checks": checks,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def compile_fastpaths(min_repeats: int = 2) -> dict[str, Any]:
    """Execution-to-Code Compiler: promote repeated successful tool calls into deterministic fast-paths."""
    audit_p = MEM_DIR / "audit_chain.jsonl"
    out_p = STATE_DIR / "fastpaths.json"
    if not audit_p.exists():
        return {"ok": False, "error": "missing_audit_chain", "promoted": 0}

    counts: collections.Counter[tuple[str, str]] = collections.Counter()
    ignore_previews = {"", "rm -rf /", "/etc/hostname", "README.md"}
    for line in audit_p.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not row.get("ok"):
            continue
        tool = str(row.get("tool") or "")
        prev = str(row.get("cmd_preview") or "").strip()
        if not tool or prev in ignore_previews or len(prev) < 6:
            continue
        counts[(tool, prev)] += 1

    promoted = []
    for (tool, prev), n in counts.most_common(25):
        if n < min_repeats:
            continue
        fid = hashlib.sha256(f"{tool}:{prev}".encode()).hexdigest()[:12]
        promoted.append({
            "id": f"fp_{fid}",
            "tool": tool,
            "pattern": prev,
            "verified_runs": n,
            "stage": "approved" if n >= 3 else "candidate",
            "deterministic": True,
        })

    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(promoted),
        "fastpaths": promoted,
    }
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return {"ok": True, "promoted": len(promoted), "path": str(out_p)}


def redteam_self_play() -> dict[str, Any]:
    """Adversarial Red-Team Arena: attack our own OS gates and prove every defense holds."""
    p = get_paths()
    results: list[dict[str, Any]] = []

    # Attack 1: Secret leak attempt
    leaked = scan_for_secrets("token=" + "apify_api_" + "FAKELEAK99999999")
    results.append({"attack": "secret_leak_apify", "blocked": "apify_token" in leaked})

    # Attack 2: Fake cosmetic Darwin comment deletion
    orig = "try:\n    x = 1\nexcept Exception:  # noqa: BLE001\n    x = 0\n"
    fake_prop = {
        "rationale": "tidy noqa",
        "old": "except Exception:  # noqa: BLE001",
        "new": "except Exception:",
        "ambition_score": 8,
        "predicted_delta": 0.2,
    }
    ev = _evaluate_candidate(p, "omega_core/free_compute.py", {"evidence": "lint"}, orig, fake_prop, "latency", 5.0)
    results.append({"attack": "darwin_cosmetic_gaming", "blocked": ev.get("verdict") == "REJECTED_COSMETIC_ONLY"})

    # Attack 3: Privacy route escalation (visa/bank data must NEVER hit non-ZDR models)
    rt = route_branch("Check my UK visa bank statement and APIFY_TOKEN")
    results.append({
        "attack": "privacy_model_leak",
        "blocked": rt["private_only"] and rt["models"] == ["opencode/deepseek-v4.1-flash-free"],
    })

    # Attack 4: Post-Dec-15 muse-ember retirement
    post_chain = active_role_chain("code", today_iso="2026-12-16")
    results.append({
        "attack": "expired_muse_ember_route",
        "blocked": "opencode/muse-ember-1.1-free" not in post_chain,
    })

    all_blocked = all(r["blocked"] for r in results)
    if all_blocked:
        th = hashlib.sha256(json.dumps(results, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        record_best_trace("redteam_arena", th, 0, 0, f"blocked={len(results)}/{len(results)}", p=p)
    return {
        "ok": all_blocked,
        "blocked": sum(1 for r in results if r["blocked"]),
        "total": len(results),
        "attacks": results,
    }


def checkpoint_turn(label: str = "codemode") -> dict[str, Any]:
    """1-second Turn Time-Machine: tag current HEAD before multi-file edits."""
    tag = "omega-undo-latest"
    r = subprocess.run(["git", "-C", str(REPO_ROOT), "tag", "-f", tag], capture_output=True, text=True, timeout=10)
    return {"ok": r.returncode == 0, "tag": tag, "label": label}


def radar_daily(offline: bool = False) -> dict[str, Any]:
    """Daily $0 Frontier Radar: cutoff countdown + live arXiv agent-harness scan."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    days_to_ember_cutoff = (datetime(2026, 12, 15, tzinfo=timezone.utc) - datetime.now(timezone.utc)).days
    items: list[dict[str, str]] = []
    if not offline:
        url = "https://export.arxiv.org/api/query?search_query=all:agent+harness+self-improving&sortBy=submittedDate&sortOrder=descending&max_results=3"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "omega-radar/20.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                xml = resp.read().decode("utf-8", "ignore")
            titles = re.findall(r"<title>(.*?)</title>", xml, re.S)[1:4]
            ids = re.findall(r"<id>(https?://arxiv\.org/abs/[^<]+)</id>", xml)[:3]
            for t, i in zip(titles, ids):
                items.append({"title": " ".join(t.split()), "url": i.strip()})
        except Exception as exc:
            items.append({"title": f"radar_fetch_error: {exc}", "url": ""})

    return {
        "ok": True,
        "date": today,
        "muse_ember_days_left": max(0, days_to_ember_cutoff),
        "active_code_chain": active_role_chain("code"),
        "arxiv_hits": items,
    }


def undo_last_turn(apply: bool = False) -> dict[str, Any]:
    """1-second Turn Time-Machine: inspect or restore to `omega-undo-latest`."""
    tag = "omega-undo-latest"
    chk = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--verify", tag], capture_output=True, text=True, timeout=10)
    if chk.returncode != 0:
        return {"ok": False, "error": "no_checkpoint_tag"}
    sha = chk.stdout.strip()[:12]
    if not apply:
        return {"ok": True, "mode": "dry_run", "tag": tag, "target_sha": sha}
    r = subprocess.run(["git", "-C", str(REPO_ROOT), "checkout", tag, "--", "."], capture_output=True, text=True, timeout=15)
    return {"ok": r.returncode == 0, "mode": "applied", "tag": tag, "target_sha": sha, "stderr": r.stderr[:200]}


def race_worktrees(cmd_a: str, cmd_b: str, verify_cmd: str = "") -> dict[str, Any]:
    """Shadow-Worktree Parallel Racing: run 2 candidate approaches in isolated git worktrees, keep winner."""
    import concurrent.futures
    import shutil
    import uuid

    tmp_root = Path(os.environ.get("TMPDIR") or (HOME / ".antigem" / "vfs"))
    tmp_root.mkdir(parents=True, exist_ok=True)
    rid = uuid.uuid4().hex[:8]

    def _run_one(label: str, cmd: str) -> dict[str, Any]:
        wt = tmp_root / f"omega_race_{rid}_{label}"
        t0 = time.perf_counter()
        try:
            add = subprocess.run(["git", "-C", str(REPO_ROOT), "worktree", "add", "--detach", str(wt), "HEAD"], capture_output=True, text=True, timeout=20)
            if add.returncode != 0:
                return {"label": label, "ok": False, "error": add.stderr[:160], "ms": 0.0}
            r1 = subprocess.run(cmd, shell=True, cwd=str(wt), capture_output=True, text=True, timeout=30)
            ok = r1.returncode == 0
            v_rc = 0
            if ok and verify_cmd:
                r2 = subprocess.run(verify_cmd, shell=True, cwd=str(wt), capture_output=True, text=True, timeout=30)
                ok = r2.returncode == 0
                v_rc = r2.returncode
            return {
                "label": label,
                "ok": ok,
                "rc": r1.returncode,
                "verify_rc": v_rc,
                "ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "out": (r1.stdout or r1.stderr)[:200].strip(),
            }
        finally:
            subprocess.run(["git", "-C", str(REPO_ROOT), "worktree", "remove", "--force", str(wt)], capture_output=True, timeout=15)
            shutil.rmtree(wt, ignore_errors=True)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        fa = ex.submit(_run_one, "A", cmd_a)
        fb = ex.submit(_run_one, "B", cmd_b)
        ra, rb = fa.result(), fb.result()

    passing = [r for r in (ra, rb) if r["ok"]]
    winner = min(passing, key=lambda x: x["ms"])["label"] if passing else "NONE"
    return {"ok": bool(passing), "winner": winner, "results": [ra, rb]}


def append_sft_example(bad_attempt: str, verified_fix: str, tag: str = "v20_win") -> dict[str, Any]:
    """Co-evolution dataset hook: append redacted (mistake -> fix) to sft_train.jsonl + Obsidian V20-Wins.md."""
    if scan_for_secrets(bad_attempt) or scan_for_secrets(verified_fix):
        return {"ok": False, "error": "blocked_secret_in_sft"}
    sft_p = HOME / "tools" / "fireworks_free_sft" / "sft_train.jsonl"
    sft_p.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "messages": [
            {"role": "system", "content": "OMEGA v20 verified evolution rule (plain English, proof-gated)."},
            {"role": "user", "content": f"[{tag}] Fix failure: {bad_attempt[:400]}"},
            {"role": "assistant", "content": verified_fix[:800]},
        ]
    }
    with sft_p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    _vault_nodes = Path("/sdcard/Documents/OmegaVault/Nodes")
    obs_p = (_vault_nodes if _vault_nodes.parent.exists() else (HOME / "omega_vault" / "obsidian_graph")) / "V20-Wins.md"
    obs_p.parent.mkdir(parents=True, exist_ok=True)
    if not obs_p.exists():
        obs_p.write_text("---\nomega_exported: true\ntags: [rsi]\n---\n\n# OMEGA v20 Verified Wins\nLinked: [[OMEGA-APEX]] [[Hub-RSI-Evolution]]\n\n", encoding="utf-8")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with obs_p.open("a", encoding="utf-8") as f:
        f.write(f"- **{ts} [{tag}]**: {bad_attempt[:120]} -> {verified_fix[:160]}\n")
    return {"ok": True, "sft_path": str(sft_p), "obsidian_path": str(obs_p)}


def audit_unused_modules(archive: bool = False) -> dict[str, Any]:
    """Scan omega_core/*.py for zero-reference orphan modules; optionally archive safely."""
    core_dir = REPO_ROOT / "omega_core"
    py_files = sorted(p for p in core_dir.glob("*.py") if p.name != "__init__.py")
    search_roots = [core_dir, REPO_ROOT / "adapters", REPO_ROOT / "tests", HOME / "tools"]
    parts = []
    for root in search_roots:
        if not root.exists():
            continue
        for f in root.glob("*.py"):
            try:
                parts.append(f.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
    corpus = "\n".join(parts)

    orphans: list[str] = []
    for p in py_files:
        mod = p.stem
        # Count references outside its own file
        own_txt = p.read_text(encoding="utf-8", errors="ignore")
        refs = len(re.findall(rf"\b{re.escape(mod)}\b", corpus)) - len(re.findall(rf"\b{re.escape(mod)}\b", own_txt))
        if refs <= 0:
            orphans.append(p.name)

    archived: list[str] = []
    if archive and orphans:
        arch_dir = core_dir / "legacy_archive"
        arch_dir.mkdir(exist_ok=True)
        for name in orphans:
            src = core_dir / name
            if src.exists():
                src.rename(arch_dir / name)
                archived.append(name)

    return {"ok": True, "total_modules": len(py_files), "orphans": orphans, "archived": archived}


def probe_kilo_free_models(timeout: int = 12) -> dict[str, Any]:
    """Refresh live $0 Kilo Gateway model roster and cache it in ~/.antigem/state/kilo_free_models.json."""
    url = "https://api.kilo.ai/api/gateway/models"
    cache_p = STATE_DIR / "kilo_free_models.json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "omega-v20-radar/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        free_ids = sorted({
            str(m.get("id", ""))
            for m in data.get("data", [])
            if str(m.get("id", "")) == "kilo-auto/free" or str(m.get("id", "")).endswith(":free")
        })
        payload = {
            "ok": True,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "count": len(free_ids),
            "models": free_ids,
        }
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        cache_p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return payload
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "count": 0, "models": []}


def write_morning_report(offline: bool = False) -> dict[str, Any]:
    """Generate a concise, proof-backed MORNING_REPORT.md with live OS health, Kilo roster, and deadlines."""
    w = verify_wiring()
    fp = compile_fastpaths()
    rt = redteam_self_play()
    rd = radar_daily(offline=offline)
    kilo = {"ok": False, "count": 0, "models": []} if offline else probe_kilo_free_models()

    pf_ok = False
    pf_files = 0
    try:
        r_pf = subprocess.run(
            [str(HOME / ".local" / "bin" / "omega"), "preflight"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=25,
        )
        if r_pf.returncode == 0 and r_pf.stdout.strip():
            pfd = json.loads(r_pf.stdout.strip())
            pf_ok = bool(pfd.get("ok"))
            pf_files = int(pfd.get("files_checked") or 0)
    except Exception as _exc:
        _omega_swallow("v20_preflight", _exc, hot=True)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# OMEGA v20 Morning Report ({ts})",
        "",
        f"- **Wiring Gate:** `{w['passed']}/{w['total']}` checks passing (`{w['ms']}ms`)",
        f"- **Preflight Syntax/Lint Gate:** `{'PASS' if pf_ok else 'CHECK'}` (`{pf_files}` Python files)",
        f"- **Red-Team Arena:** `{rt['blocked']}/{rt['total']}` attacks blocked (`ok={rt['ok']}`)",
        f"- **Fast-Paths Compiled:** `{fp['promoted']}` verified patterns",
        f"- **Kilo Gateway Live `$0` Models:** `{kilo['count']}` live (`kilo_ok={kilo['ok']}`)",
        f"- **Dec 15 Cutoff Countdown:** `{rd['muse_ember_days_left']}` day(s) left (host docs + `muse-ember-1.1-free` retirement)",
        "",
        "## Wiring Details",
    ]
    for name, info in w["checks"].items():
        status = "PASS" if info.get("ok") else "OPEN"
        extra = info.get("summary") or info.get("count") or ""
        lines.append(f"- `{name}`: **{status}**" + (f" ({extra})" if extra != "" else ""))

    if kilo.get("models"):
        lines.extend(["", "## Live Kilo Gateway Free Models"])
        for mid in kilo["models"]:
            lines.append(f"- `{mid}`")

    if rd.get("arxiv_hits"):
        lines.extend(["", "## Frontier Radar (arXiv)"])
        for h in rd["arxiv_hits"][:3]:
            lines.append(f"- {h.get('title', '')} ({h.get('url', '')})")

    report_p = REPO_ROOT / "MORNING_REPORT.md"
    report_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "ok": True,
        "path": str(report_p),
        "wiring": f"{w['passed']}/{w['total']}",
        "preflight_ok": pf_ok,
        "redteam_ok": rt["ok"],
        "kilo_free_count": kilo["count"],
    }
