"""OMEGA APEX v12.5 — Cross-Chat Hive Mind & Automatic Skill/Micro-Tool Forge (`omega hive`).

Unifies learning across EVERY chat & voice note on the device:
  1. AntiGem brain transcripts (`transcript.jsonl`)
  2. OpenCode sessions (`opencode.db`)
  3. Transcribed Voice Notes (`voice_transcripts.json`) — extracts spoken priorities & recurring directives!
Capabilities:
- Mines single high-value commands AND 2-step winning command chains (`cmdA -> cmdB`).
- Auto-forges reusable skills into SkillForge (for workflows seen >= 2x).
- Auto-compiles executable micro-scripts into `~/.antigem/omega/forged_tools/` for clean,
  safe, repeated workflows seen >= 3x (`chmod 0755`, zero secrets, manifest-tracked!).
- Records recurring traps into MemoHarness `episodic_bank` AND records winning chains as wins!
- DAG leaf: imports ONLY stdlib + __init__ + errors + episodes + forge (zero circular imports).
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
_UNSAFE_FORGE_RX = re.compile(r"(?:\brm\s+-rf|\bsu\b|\badb\b|\brish\b|\baxsh\b|\bsudo\b|\bpkg\s+install|\bapt\s+install|\bgit\s+push\s+--force|\bdrop\s+table)", re.IGNORECASE)

_TRIVIAL_STUBS = frozenset({
    "python3 -", "omega codemode run -", "cd ~/projects/Absolute-max && python3 -",
    "cd ~/projects/Absolute-max && omega codemode run -", "set -euo pipefail",
})


def _cursor_path(paths: OmegaPaths) -> str:
    ensure_dirs(paths)
    return os.path.join(paths.state_dir, "hive_cursor.json")


def _forged_tools_dir(paths: OmegaPaths) -> str:
    d = os.path.join(os.path.dirname(paths.evolution_db), "forged_tools")
    os.makedirs(d, exist_ok=True)
    return d


def _load_cursor(paths: OmegaPaths) -> dict[str, Any]:
    cp = _cursor_path(paths)
    if os.path.isfile(cp):
        try:
            d = json.loads(Path(cp).read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception as _exc:
            _omega_swallow("hive_cursor", _exc)
    return {"antigem_mtimes": {}, "opencode_last_seq": {}, "voice_shas": [], "total_distills": 0, "forged_ids": [], "forged_scripts": []}


def _normalize_cmd(cmd: str) -> str:
    raw = (cmd or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()
    raw = raw.replace("\\n", "\n")
    first_lines = [ln.strip() for ln in raw.split("<<")[0].splitlines() if ln.strip() and not ln.strip().startswith("set -")]
    head = " ".join(first_lines[0].split()) if first_lines else ""
    if not head or _SECRET_RX.search(head):
        return ""
    head = _CMD_NORM_RX.sub("<ID>", head)[:100].strip()
    if head in _TRIVIAL_STUBS or len(head) < 14:
        return ""
    return head


def _scan_antigem_transcripts(cursor: dict[str, Any], max_chats: int = 24) -> tuple[list[str], list[str], list[str], int]:
    brain = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    cmds: list[str] = []
    chains: list[str] = []
    traps: list[str] = []
    scanned = 0
    if not brain.is_dir():
        return cmds, chains, traps, 0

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
        session_cmds: list[str] = []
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
                            session_cmds.append(nc)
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
        # Extract 2-step distinct command chains per session
        for a, b in zip(session_cmds, session_cmds[1:]):
            if a != b and "<ID>" not in a and "<ID>" not in b:
                chains.append(f"{a} && {b}")
    cursor["antigem_mtimes"] = prev_mt
    return cmds, chains, traps, scanned


def _scan_opencode_db(cursor: dict[str, Any]) -> tuple[list[str], list[str], list[str], int]:
    odb = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    cmds: list[str] = []
    chains: list[str] = []
    traps: list[str] = []
    if not odb.is_file():
        return cmds, chains, traps, 0
    prev_seq: dict[str, int] = dict(cursor.get("opencode_last_seq") or {})
    scanned = 0
    try:
        from .db import open_sqlite
        with open_sqlite(odb, read_only=True, timeout=8.0) as con:
            return _scan_opencode_rows(con, cursor, prev_seq)
    except Exception as _exc:
        _omega_swallow("hive_scan_oc", _exc)
    cursor["opencode_last_seq"] = prev_seq
    return cmds, chains, traps, scanned


def _scan_opencode_rows(con: sqlite3.Connection, cursor: dict[str, Any], prev_seq: dict[str, int]) -> tuple[list[str], list[str], list[str], int]:
    cmds: list[str] = []
    chains: list[str] = []
    traps: list[str] = []
    scanned = 0
    if True:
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
            sess_cmds: list[str] = []
            for seq, pdata in rows:
                max_s = max(max_s, seq)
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
                            sess_cmds.append(nc)
                    if st.get("status") == "error" and st.get("error"):
                        err_s = str(st["error"]).replace("\n", " ")[:160]
                        if err_s and not _SECRET_RX.search(err_s):
                            traps.append(err_s)
            for a, b in zip(sess_cmds, sess_cmds[1:]):
                if a != b and "<ID>" not in a and "<ID>" not in b:
                    chains.append(f"{a} && {b}")
            prev_seq[sid] = max_s
    cursor["opencode_last_seq"] = prev_seq
    return cmds, chains, traps, scanned


def _scan_voice_directives(cursor: dict[str, Any], paths: OmegaPaths) -> tuple[list[dict[str, str]], int]:
    """Mine spoken directives & preferences from cached voice_transcripts.json."""
    vpath = os.path.join(paths.state_dir, "voice_transcripts.json")
    if not os.path.isfile(vpath):
        return [], 0
    seen_shas = set(cursor.get("voice_shas") or [])
    directives: list[dict[str, str]] = []
    scanned = 0
    try:
        data = json.loads(Path(vpath).read_text(encoding="utf-8"))
        for sha, rec in (data.get("by_sha") or {}).items():
            if sha in seen_shas:
                continue
            seen_shas.add(sha)
            scanned += 1
            txt = str(rec.get("text") or "").strip()
            if len(txt) >= 24 and any(k in txt.lower() for k in ("always", "never", "make sure", "don't", "fallback", "automatically", "focus on")):
                directives.append({"sha": sha, "file": str(rec.get("filename") or ""), "text": txt[:260]})
    except Exception as _exc:
        _omega_swallow("hive_scan_voice", _exc)
    cursor["voice_shas"] = sorted(seen_shas)[-500:]
    return directives, scanned


def _forge_micro_script(workflow: str, count: int, paths: OmegaPaths) -> dict[str, Any] | None:
    """Compile a clean, safe, repeated (>=3x) workflow into an executable shell micro-script."""
    if "<ID>" in workflow or _SECRET_RX.search(workflow) or _UNSAFE_FORGE_RX.search(workflow):
        return None
    if any(ch in workflow for ch in ("`", "$(", "\n", ";", ">", "|")):
        return None
    if re.search(r"(?:codemode\s+run\s+-|python3?\s+-$|python3?\s+-\s+&&|^/data/)", workflow):
        return None
    slug_toks = [t.lower() for t in re.findall(r"[a-zA-Z0-9]+", workflow) if t.lower() not in ("cd", "projects", "absolute", "max")][:4]
    h = hashlib.sha1(workflow.encode("utf-8")).hexdigest()[:6]
    name = f"hive_{'_'.join(slug_toks) or 'flow'}_{h}.sh"
    fdir = _forged_tools_dir(paths)
    fpath = os.path.join(fdir, name)
    script = (
        "#!/usr/bin/env bash\n"
        f"# Auto-forged by OMEGA Hive Mind v12.5 (observed {count}x across sessions)\n"
        "set -euo pipefail\n"
        f"{workflow}\n"
    )
    Path(fpath).write_text(script, encoding="utf-8")
    os.chmod(fpath, 0o755)
    return {"name": name, "path": fpath, "count": count, "workflow": workflow}


def distill_hive_mind(*, reset_cursor: bool = False, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Incrementally distill AntiGem + OpenCode + Voice Notes into SkillForge, Forged Tools & MemoHarness."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    cursor = (
        {"antigem_mtimes": {}, "opencode_last_seq": {}, "voice_shas": [], "total_distills": 0, "forged_ids": [], "forged_scripts": []}
        if reset_cursor
        else _load_cursor(p)
    )

    ag_cmds, ag_chains, ag_traps, ag_n = _scan_antigem_transcripts(cursor)
    oc_cmds, oc_chains, oc_traps, oc_n = _scan_opencode_db(cursor)
    v_dirs, v_n = _scan_voice_directives(cursor, p)

    all_cmds = ag_cmds + oc_cmds
    all_chains = ag_chains + oc_chains
    all_traps = ag_traps + oc_traps

    cmd_counts = collections.Counter(all_cmds)
    chain_counts = collections.Counter(all_chains)
    trap_counts = collections.Counter(all_traps)

    sf = SkillForge(p)
    forged_now: list[dict[str, Any]] = []
    scripts_forged: list[dict[str, Any]] = []
    forge_candidates: list[dict[str, Any]] = []
    known_forged = set(cursor.get("forged_ids") or [])
    known_scripts = set(cursor.get("forged_scripts") or [])

    # Combine top single commands + top 2-step chains
    combined = [(cmd, cnt, "cmd") for cmd, cnt in cmd_counts.most_common(12)] + [
        (ch, cnt, "chain") for ch, cnt in chain_counts.most_common(8)
    ]
    for workflow, cnt, kind in combined:
        if cnt < 2:
            continue
        sid = f"hive-{kind}-" + hashlib.sha1(workflow.encode("utf-8")).hexdigest()[:8]
        forge_candidates.append({"skill_id": sid, "kind": kind, "count": cnt, "workflow": workflow})
        if sid not in known_forged:
            try:
                toks = [w for w in re.findall(r"[a-zA-Z0-9_-]{3,}", workflow) if w not in ("python3", "echo", "cat")][:6]
                trig = " ".join(toks) or workflow[:40]
                sf.admit_skill(
                    skill_id=sid,
                    trigger_pattern=trig,
                    procedure=f"Auto-forged cross-chat {kind} (used {cnt}x): `{workflow}`",
                    expected_outcome="Fast verified execution of repeated workflow",
                    task_family="os",
                    evidence_ref="hive://cross-chat-distill-v12.5",
                )
                known_forged.add(sid)
                forged_now.append({"skill_id": sid, "kind": kind, "count": cnt, "workflow": workflow})
            except Exception as _exc:
                _omega_swallow("hive_forge", _exc)
        # Compile executable micro-script when repeated >= 3x!
        if cnt >= 3 and sid not in known_scripts:
            try:
                sc = _forge_micro_script(workflow, cnt, p)
                if sc:
                    known_scripts.add(sid)
                    scripts_forged.append(sc)
            except Exception as _exc:
                _omega_swallow("hive_forge_script", _exc)

    # Record spoken voice directives into episodic_bank so future chats honor them!
    voice_recorded = 0
    for vd in v_dirs[:6]:
        try:
            episode_add(
                "voice_directive",
                f"Spoken user directive ({vd['file']})",
                "Auto-distilled from user voice note by OMEGA Hive Mind v12.5",
                outcome="win",
                tools_used="omega-voice",
                lesson=vd["text"][:240],
                paths=p,
            )
            voice_recorded += 1
        except Exception as _exc:
            _omega_swallow("hive_voice_ep", _exc)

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
    cursor["forged_ids"] = sorted(known_forged)[-250:]
    cursor["forged_scripts"] = sorted(known_scripts)[-100:]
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
        "voice_notes_mined": v_n,
        "voice_directives_recorded": voice_recorded,
        "commands_mined": len(all_cmds),
        "chains_mined": len(all_chains),
        "traps_mined": len(all_traps),
        "skills_auto_forged": len(forged_now),
        "micro_scripts_forged": len(scripts_forged),
        "forged_scripts": scripts_forged,
        "traps_recorded_to_memory": traps_recorded,
        "forged_now": forged_now,
        "top_forge_candidates": forge_candidates[:8],
    }


def hive_status(paths: OmegaPaths | None = None) -> dict[str, Any]:
    p = paths or get_paths()
    c = _load_cursor(p)
    fdir = _forged_tools_dir(p)
    scripts = sorted(f for f in os.listdir(fdir) if f.endswith(".sh")) if os.path.isdir(fdir) else []
    return {
        "ok": True,
        "total_distills": int(c.get("total_distills") or 0),
        "antigem_chats_tracked": len(c.get("antigem_mtimes") or {}),
        "opencode_sessions_tracked": len(c.get("opencode_last_seq") or {}),
        "voice_notes_tracked": len(c.get("voice_shas") or []),
        "total_auto_forged_skills": len(c.get("forged_ids") or []),
        "forged_micro_scripts": len(scripts),
        "forged_tools_dir": fdir,
        "scripts": scripts[:12],
        "last_run_ts": int(c.get("last_run_ts") or 0),
        "top_forge_candidates": (c.get("last_candidates") or [])[:8],
    }
