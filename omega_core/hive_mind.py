"""OMEGA APEX v12.0 — Cross-Chat Hive Mind & Automatic Skill/Tool Forge (`omega hive`).

Unifies learning across EVERY chat on the device (AntiGem brain transcripts + OpenCode opencode.db):
1. Incrementally scans new chat steps (cursor-tracked at ~/.antigem/state/hive_cursor.json).
2. Mines:
   - Repeated successful CLI/shell command workflows (seen >= 2x across sessions) -> auto-forges
     reusable skills into SkillForge AND surfaces `forge_candidates` for CLI promotion!
   - Repeated error/trap signatures -> records directly into MemoHarness `episodic_bank` so EVERY
     future chat sees the trap via <jit_scar_tissue>.
3. DAG leaf: imports ONLY stdlib + __init__ + errors + episodes + forge (zero circular imports).
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .episodes import episode_add, episode_recall
from .errors import swallow as _omega_swallow
from .forge import SkillForge

_CMD_NORM_RX = re.compile(r"\b[0-9a-f]{7,40}\b|\b\d{4,}\b")
_SECRET_RX = re.compile(r"(?:AIza|AQ\.|ghp_|gho_|sk-|token=|api_key=|password=)", re.IGNORECASE)


def _cursor_path(paths: OmegaPaths) -> str:
    ensure_dirs(paths)
    return os.path.join(paths.state_dir, "hive_cursor.json")


def _load_cursor(paths: OmegaPaths) -> dict[str, Any]:
    cp = _cursor_path(paths)
    if os.path.isfile(cp):
        try:
            d = json.loads(Path(cp).read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception as _exc:
            _omega_swallow("hive_cursor", _exc)
    return {"antigem_mtimes": {}, "opencode_last_seq": {}, "total_distills": 0, "forged_ids": []}


_TRIVIAL_STUBS = frozenset({
    "python3 -", "omega codemode run -", "cd ~/projects/Absolute-max && python3 -",
    "cd ~/projects/Absolute-max && omega codemode run -", "set -euo pipefail",
})


def _normalize_cmd(cmd: str) -> str:
    raw = (cmd or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()
    raw = raw.replace("\\n", "\n")
    first_lines = [ln.strip() for ln in raw.split("<<")[0].splitlines() if ln.strip() and not ln.strip().startswith("set -")]
    head = " ".join(first_lines[0].split()) if first_lines else ""
    if not head or _SECRET_RX.search(head):
        return ""
    head = _CMD_NORM_RX.sub("<ID>", head)[:96].strip()
    if head in _TRIVIAL_STUBS or len(head) < 14:
        return ""
    return head


def _scan_antigem_transcripts(cursor: dict[str, Any], max_chats: int = 20) -> tuple[list[str], list[str], int]:
    brain = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    cmds: list[str] = []
    traps: list[str] = []
    scanned = 0
    if not brain.is_dir():
        return cmds, traps, 0

    prev_mt: dict[str, float] = dict(cursor.get("antigem_mtimes") or {})
    tfiles = sorted(brain.glob("*/.system_generated/logs/transcript.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:max_chats]
    for tf in tfiles:
        cid = tf.parent.parent.parent.name
        try:
            mt = tf.stat().st_mtime
        except OSError:
            continue
        if prev_mt.get(cid) == mt:
            continue
        scanned += 1
        prev_mt[cid] = mt
        try:
            for ln in tf.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not ln.strip():
                    continue
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                for tc in (rec.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    name = str(tc.get("name") or "")
                    args = tc.get("args") or {}
                    if name == "run_command" and isinstance(args, dict):
                        nc = _normalize_cmd(str(args.get("CommandLine") or ""))
                        if nc and any(k in nc for k in ("omega ", "python3 ", "pytest", "unittest", "make ", "git ", "gh ")):
                            cmds.append(nc)
                content = str(rec.get("content") or "")
                if "Traceback (most recent call last)" in content or "OperationalError:" in content:
                    for line in content.splitlines():
                        if any(k in line for k in ("Error:", "Exception:", "FAILED")):
                            clean = line.strip()[:160]
                            if clean and not _SECRET_RX.search(clean):
                                traps.append(clean)
                                break
        except Exception as _exc:
            _omega_swallow("hive_scan_ag", _exc)
    cursor["antigem_mtimes"] = prev_mt
    return cmds, traps, scanned


def _scan_opencode_db(cursor: dict[str, Any]) -> tuple[list[str], list[str], int]:
    odb = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    cmds: list[str] = []
    traps: list[str] = []
    if not odb.is_file():
        return cmds, traps, 0
    prev_seq: dict[str, int] = dict(cursor.get("opencode_last_seq") or {})
    scanned = 0
    try:
        con = sqlite3.connect(f"file:{odb}?mode=ro", uri=True, timeout=8.0)
        con.execute("PRAGMA busy_timeout=8000")
        sids = [r[0] for r in con.execute("SELECT id FROM session_v2 ORDER BY time_updated DESC LIMIT 12").fetchall()]
        for sid in sids:
            last_s = int(prev_seq.get(sid) or 0)
            rows = con.execute(
                "SELECT m.seq, p.data FROM session_message m JOIN session_part p ON p.message_id = m.id WHERE m.session_id = ? AND m.seq > ? ORDER BY m.seq ASC LIMIT 400",
                (sid, last_s),
            ).fetchall()
            if not rows:
                continue
            scanned += 1
            max_s = last_s
            for seq, pdata in rows:
                if seq > max_s:
                    max_s = seq
                if not isinstance(pdata, str) or not pdata.startswith("{"):
                    continue
                try:
                    jp = json.loads(pdata)
                except Exception:
                    continue
                if jp.get("type") == "tool":
                    st = jp.get("state") or {}
                    inp = st.get("input") or {}
                    if isinstance(inp, dict) and inp.get("command"):
                        nc = _normalize_cmd(str(inp["command"]))
                        if nc and any(k in nc for k in ("omega ", "python3 ", "pytest", "unittest", "make ", "git ", "gh ")):
                            cmds.append(nc)
                    if st.get("status") == "error" and st.get("error"):
                        err_s = str(st["error"]).replace("\n", " ")[:160]
                        if err_s and not _SECRET_RX.search(err_s):
                            traps.append(err_s)
            prev_seq[sid] = max_s
        con.close()
    except Exception as _exc:
        _omega_swallow("hive_scan_oc", _exc)
    cursor["opencode_last_seq"] = prev_seq
    return cmds, traps, scanned


def distill_hive_mind(*, reset_cursor: bool = False, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Incrementally distill all AntiGem + OpenCode chats into SkillForge + MemoHarness."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    cursor = {"antigem_mtimes": {}, "opencode_last_seq": {}, "total_distills": 0, "forged_ids": []} if reset_cursor else _load_cursor(p)

    ag_cmds, ag_traps, ag_n = _scan_antigem_transcripts(cursor)
    oc_cmds, oc_traps, oc_n = _scan_opencode_db(cursor)

    all_cmds = ag_cmds + oc_cmds
    all_traps = ag_traps + oc_traps

    cmd_counts = collections.Counter(all_cmds)
    trap_counts = collections.Counter(all_traps)

    # Auto-forge skills for repeated workflows (seen >= 2x)
    sf = SkillForge(p)
    forged_now: list[dict[str, Any]] = []
    forge_candidates: list[dict[str, Any]] = []
    known_forged = set(cursor.get("forged_ids") or [])

    for cmd, cnt in cmd_counts.most_common(12):
        if cnt < 2:
            continue
        sid = "hive-" + hashlib.sha1(cmd.encode("utf-8")).hexdigest()[:8]
        forge_candidates.append({"skill_id": sid, "count": cnt, "workflow": cmd})
        if sid not in known_forged:
            try:
                toks = [w for w in re.findall(r"[a-zA-Z0-9_-]{3,}", cmd) if w not in ("python3", "echo", "cat")][:6]
                trig = " ".join(toks) or cmd[:40]
                sf.admit_skill(
                    skill_id=sid,
                    trigger_pattern=trig,
                    procedure=f"Auto-forged cross-chat workflow (used {cnt}x): `{cmd}`",
                    expected_outcome="Fast verified execution of repeated workflow",
                    task_family="os",
                    evidence_ref="hive://cross-chat-distill",
                )
                known_forged.add(sid)
                forged_now.append({"skill_id": sid, "count": cnt, "workflow": cmd})
            except Exception as _exc:
                _omega_swallow("hive_forge", _exc)

    # Record novel recurring traps (>= 2x) into episodic_bank
    traps_recorded = 0
    for trap, cnt in trap_counts.most_common(6):
        if cnt < 2:
            continue
        try:
            existing = episode_recall(trap[:60], limit=2, paths=p)
            already = any(trap[:35].lower() in str(e.get("lesson", "")).lower() for e in (existing.get("episodes") or []))
            if not already:
                episode_add(
                    "hive_trap",
                    f"Cross-chat recurring error ({cnt}x)",
                    "Auto-mined by OMEGA Hive Mind across AntiGem + OpenCode",
                    outcome="trap",
                    tools_used="omega-hive",
                    lesson=trap[:220],
                    paths=p,
                )
                traps_recorded += 1
        except Exception as _exc:
            _omega_swallow("hive_trap_add", _exc)

    cursor["total_distills"] = int(cursor.get("total_distills") or 0) + 1
    cursor["forged_ids"] = sorted(known_forged)[-200:]
    cursor["last_run_ts"] = int(time.time())
    cursor["last_candidates"] = forge_candidates[:12]
    try:
        atomic_json_write(_cursor_path(p), cursor)
    except Exception as _exc:
        _omega_swallow("hive_cursor_save", _exc)

    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "antigem_chats_scanned": ag_n,
        "opencode_sessions_scanned": oc_n,
        "commands_mined": len(all_cmds),
        "traps_mined": len(all_traps),
        "skills_auto_forged": len(forged_now),
        "traps_recorded_to_memory": traps_recorded,
        "forged_now": forged_now,
        "top_forge_candidates": forge_candidates[:8],
    }


def hive_status(paths: OmegaPaths | None = None) -> dict[str, Any]:
    p = paths or get_paths()
    c = _load_cursor(p)
    return {
        "ok": True,
        "total_distills": int(c.get("total_distills") or 0),
        "antigem_chats_tracked": len(c.get("antigem_mtimes") or {}),
        "opencode_sessions_tracked": len(c.get("opencode_last_seq") or {}),
        "total_auto_forged_skills": len(c.get("forged_ids") or []),
        "last_run_ts": int(c.get("last_run_ts") or 0),
        "top_forge_candidates": (c.get("last_candidates") or [])[:8],
    }
