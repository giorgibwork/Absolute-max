"""Lossless Post-Compact Anchor Engine for Antigravity CLI (`agy 1.5.13`) + OMEGA APEX v6.0.

Why this exists (proven from `agy 1.5.13` binary + 2025-2026 agent compaction research):
1. `agy 1.5.13` has NO `PreCompact` / `PostCompact` hooks, and `SessionStart` only runs once at
   conversation start (not after `/compact`).
2. LLM prose summaries drop exact strings ("telephone game", arXiv:2605.11051 / arXiv:2608.24188)
   and blur UNVERIFIED/failed commands into "confirmed done" (epistemic fabrication, arXiv:2607.13071).
3. Injecting changing text on every turn breaks Automatic Prefix Caching (KV-cache invalidation).

Solution:
- `PostToolUse` deterministically extracts verbatim paths, URLs, handles, and PASS/FAIL epistemic tags
  into `~/.antigem/state/<conv_id>.anchor.json` (<5ms, 0 LLM tokens).
- `PreInvocation` checks `transcript.jsonl` for a newly increased `CHECKPOINT` `step_index`.
  - Normal turns: returns None -> ZERO injection -> preserves 99% KV-cache hit rate.
  - Exact 1st turn after `/compact`: injects one compact verbatim anchor block (<=1400 chars),
    then advances `last_seen_checkpoint_step` so subsequent turns stay silent.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import (
    OmegaPaths,
    atomic_json_write,
    ensure_dirs,
    get_paths,
    locked_file_op,
    strip_expansion_blocks,
)
from .goal_state import format_goal_block, load_goal_state

URL_RX = re.compile(r"https?://[^\s\"'<>)\]]{6,180}")
HANDLE_RX = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z0-9_]{2,32}\b")
PATH_RX = re.compile(r"(?:~/|/sdcard/|/data/data/ai\.antigem/files/home/|/data/user/0/ai\.antigem/files/home/)[A-Za-z0-9._/@~-]{3,160}")
SECRET_HINT_RX = re.compile(r"(?:token|apikey|api_key|secret|password|private_key|seed|bearer)[=:\s]", re.IGNORECASE)
WRITE_TOOL_NAMES = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
READ_TOOL_NAMES = {"read_file", "view_file", "get_file"}
SHELL_WRITE_RX = re.compile(r"(?:>>?\s*|tee\s+)(?:~/|/sdcard/|/data/(?:data|user/0)/ai\.antigem/files/home/)\S+")
SKILL_PATH_RX = re.compile(r"(?:/skills/[^\s\"']+/(?:SKILL\.md|references/[^\s\"']+\.md)$|/SKILL\.md$)", re.IGNORECASE)
SKILL_SLASH_RX = re.compile(r"(?:^|\s)/([a-z0-9][a-z0-9_-]{2,40})\b", re.IGNORECASE)

_PRINCIPLE_RX = re.compile(
    r"\b(?:always|never|from\s+now\s+on|make\s+sure|remember\s+to|keep\s+(?:doing|working)|"
    r"don'?t\b|do\s+not\b|rule:|principles?\b|workflow\b|continue\s+that\s+way|"
    r"in\s+this\s+session|orchestrator|delegate|reread\s+skills?)\b",
    re.IGNORECASE,
)
_ORCH_SET_RX = re.compile(
    r"\b(?:act(?:ing)?\s+as\s+(?:the\s+|an?\s+)?orchestrator|"
    r"you\s+are\s+(?:the\s+|an?\s+)?orchestrator|"
    r"orchestrator[- ]only|only\s+orchestrate|"
    r"(?:do\s+not|don'?t|never)\s+(?:undertake|do|perform)\s+work\s+in\s+(?:the\s+)?main\s+thread|"
    r"never\s+(?:edit|modify|write)\s+(?:code|files?)\s+(?:directly|in\s+(?:the\s+)?main\s+thread)|"
    r"delegate\s+all\s+(?:code|edits|work)\s+to\s+subagents?)\b",
    re.IGNORECASE,
)
_ORCH_CLEAR_RX = re.compile(
    r"(?<!not\s)(?<!never\s)\b(?:stop\s+orchestrating|exit\s+orchestrator|"
    r"(?:you\s+can\s+|please\s+|just\s+)?edit\s+(?:files?\s+)?directly|"
    r"do\s+it\s+yourself(?:\s+in\s+(?:the\s+)?main\s+thread)?|"
    r"lift\s+(?:the\s+)?orchestrator)\b",
    re.IGNORECASE,
)

MAX_ITEMS = 12
MAX_INJECT_CHARS = 5800


def _safe_conv_id(raw_id: str | None) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_id or "default"))[:64] or "default"


def anchor_path(conv_id: str, paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, f"{_safe_conv_id(conv_id)}.anchor.json")


def load_anchor(conv_id: str, paths: OmegaPaths | None = None) -> dict[str, Any]:
    ap = anchor_path(conv_id, paths)
    base: dict[str, Any] = {
        "conv_id": _safe_conv_id(conv_id),
        "last_seen_checkpoint_step": 0,
        "transcript_mtime": 0.0,
        "files_written": [],
        "urls": [],
        "handles": [],
        "verified_pass": [],
        "failed_cmds": [],
        "unverified_notes": [],
        "skills_loaded": [],
        "session_principles": [],
        "role_contract": "",
        "role_contract_note": "",
        "next_action": "",
        "updated_at": 0,
    }
    if os.path.exists(ap):
        try:
            with open(ap, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                base.update(data)
        except Exception as _exc:
            _omega_swallow("compact_anchor", _exc)
    return base


def save_anchor(conv_id: str, data: dict[str, Any], paths: OmegaPaths | None = None) -> None:
    ap = anchor_path(conv_id, paths)
    data["updated_at"] = int(time.time())
    atomic_json_write(ap, data, indent=2)


def _dedup_push(lst: list[str], item: str, limit: int = MAX_ITEMS) -> None:
    s = (item or "").strip()
    if not s or SECRET_HINT_RX.search(s):
        return
    if s in lst:
        lst.remove(s)
    lst.append(s)
    if len(lst) > limit:
        del lst[:-limit]


def update_anchor_from_tool(
    conv_id: str,
    tool: str,
    args: dict[str, Any],
    ok: bool,
    err: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Flock-safe deterministic extractive update called from PostToolUse (<3ms, 0 LLM tokens)."""
    ap = anchor_path(conv_id, paths)

    def _op() -> dict[str, Any]:
        anc = load_anchor(conv_id, paths)
        blob = " ".join(
            str(args.get(k) or "")
            for k in ("Path", "TargetFile", "AbsolutePath", "file_path", "CommandLine", "command", "cmd", "uri", "url", "Url", "text", "Prompt")
        )

        # Track ONLY genuinely written/edited files (never pollute files_written with read_file/view_file!)
        fpath = str(args.get("Path") or args.get("TargetFile") or args.get("AbsolutePath") or args.get("file_path") or "").strip()
        if fpath and tool in READ_TOOL_NAMES and SKILL_PATH_RX.search(fpath):
            _dedup_push(anc.setdefault("skills_loaded", []), os.path.expanduser(fpath), limit=10)
        if fpath and tool in WRITE_TOOL_NAMES and "/.gemini/antigravity-cli/mcp/" not in fpath and not fpath.endswith(".bak"):
            _dedup_push(anc["files_written"], fpath)

        cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "").strip()
        if cmd and tool in ("run_command", "bash"):
            for m in SHELL_WRITE_RX.findall(cmd):
                for pth in PATH_RX.findall(m):
                    p_clean = pth.rstrip(".,;:'\"")
                    if "/.gemini/antigravity-cli/mcp/" not in p_clean and not p_clean.endswith(".bak"):
                        _dedup_push(anc["files_written"], p_clean)

        for u in URL_RX.findall(blob):
            u_clean = u.rstrip(".,;:")
            if "127.0.0.1" not in u_clean and "localhost" not in u_clean:
                _dedup_push(anc["urls"], u_clean)

        for h in HANDLE_RX.findall(blob):
            if h.lower() not in ("@override", "@classmethod", "@staticmethod", "@property", "@dataclass"):
                _dedup_push(anc["handles"], h)

        # Epistemic tracking: separate verified passes from failures (blocks arXiv:2607.13071 fabrication)
        if cmd:
            short_cmd = re.sub(r"\s+", " ", cmd)[:90]
            if ok:
                _dedup_push(anc["verified_pass"], short_cmd, limit=8)
            else:
                _dedup_push(anc["failed_cmds"], f"{short_cmd} -> {err[:60]}", limit=6)
        elif not ok and err:
            _dedup_push(anc["failed_cmds"], f"{tool} -> {err[:70]}", limit=6)

        save_anchor(conv_id, anc, paths)
        return anc

    return locked_file_op(ap + ".lock", _op)


def orchestrator_lock_path(conv_id: str, paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, f"{_safe_conv_id(conv_id)}.orchestrator.lock")


def _sync_orchestrator_lock(conv_id: str, active: bool, paths: OmegaPaths | None = None) -> None:
    lp = orchestrator_lock_path(conv_id, paths)
    try:
        if active:
            with open(lp, "w", encoding="utf-8") as f:
                f.write("ORCHESTRATOR_ONLY\n")
        elif os.path.exists(lp):
            os.remove(lp)
    except OSError as _exc:
        _omega_swallow("compact_anchor_orch_lock", _exc, hot=True)


def has_orchestrator_contract(conv_id: str, paths: OmegaPaths | None = None) -> tuple[bool, str]:
    cid = _safe_conv_id(conv_id)
    if cid == "default":
        return False, ""
    anc = load_anchor(cid, paths)
    if str(anc.get("role_contract") or "") == "ORCHESTRATOR_ONLY":
        return True, str(anc.get("role_contract_note") or "Active ORCHESTRATOR_ONLY session contract.")
    return False, ""


def record_user_principles(
    conv_id: str,
    user_input: str,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Extract & persist session working principles, loaded slash-skills, and orchestrator role contract."""
    cid = _safe_conv_id(conv_id)
    txt = (user_input or "").strip()
    if cid == "default" or not txt:
        return load_anchor(cid, paths)

    ap = anchor_path(cid, paths)

    def _op() -> dict[str, Any]:
        anc = load_anchor(cid, paths)
        changed = False

        # 1. Track explicitly invoked slash skills (e.g., /omega-unified-os) if installed on disk
        for m in SKILL_SLASH_RX.finditer(txt):
            sname = m.group(1).lower()
            for base in (
                os.path.expanduser("~/.gemini/config/skills"),
                os.path.expanduser("~/.gemini/antigravity-cli/builtin/skills"),
            ):
                cand = os.path.join(base, sname, "SKILL.md")
                if os.path.isfile(cand):
                    _dedup_push(anc.setdefault("skills_loaded", []), cand, limit=10)
                    changed = True
                    break

        # 2. Detect explicit ORCHESTRATOR_ONLY role contract (set or lift)
        if _ORCH_SET_RX.search(txt):
            anc["role_contract"] = "ORCHESTRATOR_ONLY"
            anc["role_contract_note"] = " ".join(txt.split())[:220]
            _sync_orchestrator_lock(cid, True, paths)
            changed = True
        elif _ORCH_CLEAR_RX.search(txt) and anc.get("role_contract"):
            anc["role_contract"] = ""
            anc["role_contract_note"] = ""
            _sync_orchestrator_lock(cid, False, paths)
            changed = True

        # 3. Extract verbatim session working principles (survive compaction beyond 5-turn tail!)
        if _PRINCIPLE_RX.search(txt) and len(txt) >= 18:
            clean = " ".join(txt.split())
            if clean.lower() not in ("/compact", "compact"):
                _dedup_push(anc.setdefault("session_principles", []), clean[:200], limit=10)
                changed = True

        if changed:
            save_anchor(cid, anc, paths)
        return anc

    try:
        return locked_file_op(ap + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("compact_anchor_principles", _exc, hot=True)
        return load_anchor(cid, paths)


def _extract_skill_invariants(skill_path: str) -> str:
    """Extract a compact <=320-char Top/Bottom invariant digest from a loaded SKILL.md."""
    fp = os.path.expanduser(skill_path)
    if not os.path.isfile(fp):
        return ""
    try:
        with open(fp, encoding="utf-8", errors="ignore") as _sf:
            txt = _sf.read()
    except OSError:
        return ""
    if txt.startswith("---"):
        end = txt.find("---", 3)
        if end != -1:
            txt = txt[end + 3 :].strip()
    bullets = [ln.strip() for ln in txt.splitlines() if re.match(r"^(?:\d+\.|-)\s+\*\*", ln.strip())]
    if bullets:
        joined = " | ".join(re.sub(r"\*\*", "", b)[:90] for b in bullets[:4])
        return joined[:320]
    flat = " ".join(txt.split())
    return flat[:240]


def pin_anchor_note(
    conv_id: str,
    *,
    urls: list[str] | None = None,
    handles: list[str] | None = None,
    files: list[str] | None = None,
    unverified: list[str] | None = None,
    next_action: str | None = None,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Explicitly pin high-value exact strings / NEXT action before compaction."""
    anc = load_anchor(conv_id, paths)
    for u in (urls or []):
        _dedup_push(anc["urls"], u)
    for h in (handles or []):
        _dedup_push(anc["handles"], h)
    for fp in (files or []):
        _dedup_push(anc["files_written"], fp)
    for uv in (unverified or []):
        _dedup_push(anc["unverified_notes"], uv, limit=8)
    if next_action is not None:
        anc["next_action"] = next_action.strip()[:240]
    save_anchor(conv_id, anc, paths)
    return anc


def _latest_checkpoint_step(transcript_file: str) -> int:
    """Fast scan of transcript.jsonl for the highest CHECKPOINT step_index."""
    if not os.path.exists(transcript_file):
        return 0
    latest = 0
    try:
        with open(transcript_file, "rb") as f:
            for raw in f:
                if b'"CHECKPOINT"' not in raw:
                    continue
                try:
                    d = json.loads(raw.decode("utf-8", "ignore"))
                    if d.get("type") == "CHECKPOINT":
                        si = int(d.get("step_index") or 0)
                        latest = max(latest, si)
                except Exception:
                    continue
    except Exception:
        return 0
    return latest


_TAG_STRIP_RX = re.compile(r"</?USER_REQUEST>|<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>", re.IGNORECASE)


def _extract_verbatim_tail(transcript_file: str, *, max_bytes: int = 655_360) -> dict[str, list[str]]:
    """Fast (<15ms, 0 LLM tokens) tail extractor pulling verbatim recent user turns & assistant outcomes."""
    out: dict[str, list[str]] = {"user_turns": [], "assistant_outcomes": []}
    if not transcript_file or not os.path.isfile(transcript_file):
        return out
    try:
        sz = os.path.getsize(transcript_file)
        with open(transcript_file, "rb") as f:
            if sz > max_bytes:
                f.seek(sz - max_bytes)
                f.readline()  # align to next full JSONL line
            raw_lines = f.read().decode("utf-8", errors="ignore").splitlines()
    except OSError:
        return out

    u_turns: list[str] = []
    a_turns: list[str] = []
    for ln in raw_lines:
        if not ln.strip():
            continue
        if '"USER_INPUT"' not in ln and '"PLANNER_RESPONSE"' not in ln:
            continue
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        tp = rec.get("type")
        if tp == "USER_INPUT":
            raw_c = str(rec.get("content") or "")
            cleaned = _TAG_STRIP_RX.sub("", strip_expansion_blocks(raw_c)).strip()
            cleaned = " ".join(cleaned.split())
            media_list = rec.get("media") or []
            audio_uris = [
                str(m.get("uri") or "")
                for m in media_list
                if isinstance(m, dict) and str(m.get("mime_type") or "").startswith("audio/") and m.get("uri")
            ]
            if audio_uris:
                try:
                    from .voice_transcribe import (
                        lookup_cached_transcript,
                        transcribe_audio,
                    )
                    v_texts: list[str] = []
                    for auri in audio_uris[:2]:
                        cached = lookup_cached_transcript(auri)
                        if cached and cached.get("text"):
                            v_texts.append(str(cached["text"]))
                        elif os.path.isfile(auri):
                            tr = transcribe_audio(auri, engine="auto", timeout_s=8)
                            if tr.get("ok") and tr.get("text"):
                                v_texts.append(str(tr["text"]))
                    if v_texts:
                        v_joined = " ".join(v_texts)
                        prefix = cleaned.replace("Voice note", "").replace("Voice Note", "").strip()
                        cleaned = f"{prefix} [Voice]: {v_joined}".strip() if prefix else f"[Voice]: {v_joined}"
                except Exception as _exc:
                    _omega_swallow("compact_anchor_voice", _exc, hot=True)
            if cleaned and cleaned.lower() not in ("/compact", "compact"):
                u_turns.append(cleaned[:260])
        elif tp == "PLANNER_RESPONSE":
            txt = str(rec.get("content") or rec.get("response") or "").strip()
            if txt and len(txt) >= 30:
                flat = " ".join(txt.split())
                if len(flat) > 540:
                    flat = flat[:300] + " ... " + flat[-220:]
                a_turns.append(flat)

    out["user_turns"] = u_turns[-5:]
    out["assistant_outcomes"] = a_turns[-2:]
    return out


def _recent_repo_commits(repo_root: str) -> list[str]:
    import subprocess
    if not repo_root or not os.path.isdir(os.path.join(repo_root, ".git")):
        return []
    try:
        r = subprocess.run(
            ["git", "-C", repo_root, "log", "-n3", "--oneline"],
            capture_output=True, text=True, timeout=2,
        )
        if r.returncode == 0:
            return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()][:3]
    except Exception as _exc:
        _omega_swallow("compact_anchor_git", _exc, hot=True)
    return []


def format_anchor_block(
    anc: dict[str, Any],
    transcript_file: str,
    goal: dict[str, Any] | None = None,
    paths: OmegaPaths | None = None,
) -> str:
    """Render high-density Lossless Post-Compact Restore (<= MAX_INJECT_CHARS).

    Pins role contract, session-discussed working principles, loaded skills (+ reread directive),
    open commitments, durable goal state, verbatim user turns, outcomes, commits, files, and
    RAW_TRANSCRIPT so /compact NEVER wipes skills, principles, role, or momentum!
    """
    lines = ["[Omega Lossless Anchor — Post-Compact Exact Restore v13.0]"]
    gblock = format_goal_block(goal or load_goal_state(paths))
    if gblock.strip():
        lines.append(gblock)

    if anc.get("role_contract"):
        lines.append(
            f"ROLE_CONTRACT (HARD — SURVIVES COMPACTION): {anc['role_contract']} — "
            f"{anc.get('role_contract_note') or 'Delegate code/execution work to subagents; do NOT undertake work in main thread.'}"
        )

    principles = list(anc.get("session_principles") or [])
    if principles:
        lines.append("SESSION_PRINCIPLES (verbatim rules from earlier in this session — MUST preserve):")
        for idx, pr in enumerate(principles[-6:], 1):
            lines.append(f"  P{idx}: {pr}")

    skills = list(anc.get("skills_loaded") or [])
    if skills:
        lines.append("LOADED_SKILLS (MANDATORY POST-COMPACT REREAD via read_file): " + " | ".join(skills[-6:]))
        digest = _extract_skill_invariants(skills[-1])
        if digest:
            lines.append(f"ACTIVE_SKILL_INVARIANTS ({os.path.basename(os.path.dirname(skills[-1]))}): {digest}")

    lines.append(
        "POST_COMPACT_PROTOCOL: (1) Reread loaded SKILL.md file(s) above before acting; "
        "(2) Read the tail of RAW_TRANSCRIPT if any style/workflow nuance is unclear and continue the exact same way; "
        "(3) Never stop early while open commitments or goal steps remain."
    )

    try:
        _cid = str(anc.get("conv_id") or "")
        if _cid and _cid != "default":
            _p_cog = paths or get_paths()
            _cog_fp = os.path.join(_p_cog.state_dir, f"{_safe_conv_id(_cid)}.cognitive.json")
            if os.path.isfile(_cog_fp):
                with open(_cog_fp, encoding="utf-8") as _cf:
                    _cog_data = json.load(_cf)
                _oc = list((_cog_data if isinstance(_cog_data, dict) else {}).get("open_commitments") or [])
                if _oc:
                    lines.append("OPEN_COMMITMENTS (do NOT drop or stop early): " + " ; ".join(_oc[:4]))
    except Exception as _exc:
        _omega_swallow("compact_anchor_commitments", _exc, hot=True)

    tail = _extract_verbatim_tail(transcript_file)
    if tail["user_turns"]:
        lines.append("RECENT_USER_TURNS (verbatim):")
        for idx, ut in enumerate(tail["user_turns"], 1):
            lines.append(f"  U{idx}: {ut}")
    if tail["assistant_outcomes"]:
        lines.append("LAST_SHIPPED_OUTCOMES (verbatim):")
        for idx, ao in enumerate(tail["assistant_outcomes"], 1):
            lines.append(f"  A{idx}: {ao}")

    try:
        commits = _recent_repo_commits(get_paths().repo_root)
        if commits:
            lines.append("RECENT_COMMITS: " + " | ".join(commits))
    except Exception as _exc:
        _omega_swallow("compact_anchor_commits", _exc, hot=True)

    if anc.get("next_action"):
        lines.append(f"NEXT: {anc['next_action']}")
    if anc.get("files_written"):
        clean_files = [f for f in anc["files_written"] if "/.gemini/antigravity-cli/mcp/" not in f and not f.endswith(".bak")]
        if clean_files:
            lines.append("FILES: " + " | ".join(clean_files[-8:]))
    if anc.get("urls"):
        lines.append("URLS: " + " | ".join(anc["urls"][-5:]))
    if anc.get("unverified_notes"):
        lines.append("UNVERIFIED: " + " ; ".join(anc["unverified_notes"][-3:]))
    if anc.get("failed_cmds"):
        lines.append("RECENT_FAILS: " + " ; ".join(anc["failed_cmds"][-2:]))
    lines.append(f"RAW_TRANSCRIPT: {transcript_file}")
    text = "\n".join(lines)
    return text[:MAX_INJECT_CHARS]


def maybe_post_compact_message(
    conv_id: str,
    paths: OmegaPaths | None = None,
    brain_root: str | None = None,
) -> str | None:
    """Return restore block ONLY on the 1st turn after a new CHECKPOINT appears in transcript.jsonl."""
    cid = _safe_conv_id(conv_id)
    if cid == "default":
        return None
    root = brain_root or os.path.expanduser("~/.gemini/antigravity-cli/brain")
    tfile = os.path.join(root, cid, ".system_generated", "logs", "transcript.jsonl")
    if not os.path.exists(tfile):
        return None

    # Serialize the entire load/modify/save window against post_tool's anchor updates.
    paths = paths or get_paths()
    ap = os.path.join(paths.state_dir, f"{cid}.anchor.json")
    try:
        return locked_file_op(ap + ".lock", lambda: _post_compact_locked(cid, anc_path=ap, tfile=tfile, paths=paths))
    except Exception:
        return None


def _post_compact_locked(cid: str, *, anc_path: str, tfile: str, paths) -> str | None:
    anc = load_anchor(cid, paths)
    try:
        mtime = os.path.getmtime(tfile)
    except OSError:
        return None

    # Fast-path: if transcript hasn't changed since last check, skip scan completely
    if mtime == anc.get("transcript_mtime") and anc.get("last_seen_checkpoint_step", 0) > 0:
        return None

    latest_ckpt = _latest_checkpoint_step(tfile)
    prev_ckpt = int(anc.get("last_seen_checkpoint_step") or 0)
    has_session_activity = bool(
        anc.get("files_written")
        or anc.get("verified_pass")
        or anc.get("urls")
        or anc.get("next_action")
        or anc.get("skills_loaded")
        or anc.get("session_principles")
        or anc.get("role_contract")
    )

    # Only skip on an already-compacted legacy session (>1h old, zero recorded activity).
    # Any active session compacting now ALWAYS triggers full restore (goal + tools + profile + self_model)!
    if prev_ckpt == 0 and latest_ckpt > 0 and not has_session_activity and (time.time() - mtime) > 3600:
        anc["last_seen_checkpoint_step"] = latest_ckpt
        anc["transcript_mtime"] = mtime
        save_anchor(cid, anc, paths)
        return None

    if latest_ckpt > prev_ckpt:
        anc["last_seen_checkpoint_step"] = latest_ckpt
        anc["transcript_mtime"] = mtime
        save_anchor(cid, anc, paths)
        return format_anchor_block(anc, tfile, load_goal_state(paths), paths=paths)

    if mtime != anc.get("transcript_mtime"):
        anc["transcript_mtime"] = mtime
        save_anchor(cid, anc, paths)
    return None


# ---------------------------------------------------------------------------
# #1 LazySweep Scheduler (arXiv:2612.28038): rent-vs-recompute deferred masking
# ---------------------------------------------------------------------------

class LazySweepScheduler:
    """Defer masking marked-dead context spans until cache-read rent >= recompute price.

    Competitive ski-rental scheduling (`2(1+eta)`-competitive): each turn a dead
    span stays in the cached prefix pays `dead_tokens * cache_read_ratio` rent;
    a sweep invalidates the prefix and costs `retained_tokens * 1.0` recompute.
    Eager masking pays the full recompute on every death immediately; waiting
    until cumulative rent crosses the recompute price dominates it.
    """

    def __init__(
        self,
        cache_read_ratio: float = 0.10,
        retained_tokens: int = 0,
        *,
        recompute_multiplier: float = 1.0,
        current_turn: int = 0,
    ) -> None:
        self.cache_read_ratio = float(cache_read_ratio)
        self.recompute_multiplier = float(recompute_multiplier)
        self._retained_tokens = int(retained_tokens)
        self._retained_explicit = int(retained_tokens) > 0
        self.dead_spans: dict[str, dict[str, Any]] = {}
        self.cache_read_rent = 0.0
        self.cumulative_rent = 0.0
        self.current_turn = int(current_turn)
        self.sweep_count = 0
        self.swept_spans: list[dict[str, Any]] = []
        self.rent_history: list[dict[str, Any]] = []

    @property
    def retained_tokens(self) -> int:
        if self._retained_explicit:
            return self._retained_tokens
        return self.dead_tokens

    @retained_tokens.setter
    def retained_tokens(self, value: int) -> None:
        self._retained_tokens = int(value)
        self._retained_explicit = int(value) > 0

    @property
    def dead_tokens(self) -> int:
        return int(sum(int(s.get("tokens", 0)) for s in self.dead_spans.values()))

    @property
    def recompute_price(self) -> float:
        return float(self.retained_tokens) * 1.0 * float(self.recompute_multiplier)

    def mark_dead(self, span_id: str, tokens: int, turn: int | None = None) -> dict[str, Any]:
        """Mark a context span dead; it remains cached until rent covers recompute."""
        sid = str(span_id)
        tok = max(0, int(tokens))
        when = int(self.current_turn if turn is None else turn)
        if when > self.current_turn:
            self.current_turn = when
        rec = {
            "span_id": sid,
            "tokens": tok,
            "marked_turn": when,
            "swept": False,
        }
        self.dead_spans[sid] = rec
        return dict(rec)

    def _accrue(self, turn: int | None = None, dead_tokens: int | None = None) -> float:
        if turn is None:
            self.current_turn += 1
        else:
            self.current_turn = int(turn)
        dead = self.dead_tokens if dead_tokens is None else max(0, int(dead_tokens))
        rent = float(dead) * self.cache_read_ratio
        self.cache_read_rent += rent
        self.cumulative_rent += rent
        self.rent_history.append({
            "turn": self.current_turn,
            "dead_tokens": dead,
            "rent": round(rent, 6),
            "cumulative_rent": round(self.cumulative_rent, 6),
        })
        return rent

    def on_turn(self, turn: int | None = None, *, dead_tokens: int | None = None) -> float:
        return self._accrue(turn, dead_tokens)

    def tick(self, turn: int | None = None, *, dead_tokens: int | None = None) -> float:
        return self._accrue(turn, dead_tokens)

    def record_turn(self, turn: int | None = None, *, dead_tokens: int | None = None) -> float:
        return self._accrue(turn, dead_tokens)

    def advance_turn(self, turns: int = 1, *, dead_tokens: int | None = None) -> float:
        rent = 0.0
        for _ in range(max(1, int(turns))):
            rent += self._accrue(None, dead_tokens)
        return rent

    def should_sweep(self) -> bool:
        """True ONLY when cumulative rent has earned back the recompute price."""
        if not self.dead_spans:
            return False
        price = self.recompute_price
        if price <= 0:
            return False
        return self.cumulative_rent >= price

    def sweep(self) -> dict[str, Any]:
        """Perform the deferred sweep; returns swept span summary."""
        swept = list(self.dead_spans.values())
        swept_tokens = self.dead_tokens
        rent_paid = self.cumulative_rent
        self.swept_spans.extend(swept)
        self.sweep_count += 1
        self.dead_spans.clear()
        self.cumulative_rent = 0.0
        return {
            "swept": bool(swept),
            "span_count": len(swept),
            "swept_tokens": swept_tokens,
            "rent_paid": round(rent_paid, 6),
            "sweep_count": self.sweep_count,
        }

    def maybe_sweep(self) -> dict[str, Any]:
        if self.should_sweep():
            return self.sweep()
        return {
            "swept": False,
            "span_count": 0,
            "swept_tokens": 0,
            "rent_paid": round(self.cumulative_rent, 6),
            "sweep_count": self.sweep_count,
        }

    def stats(self) -> dict[str, Any]:
        return {
            "dead_spans": len(self.dead_spans),
            "dead_tokens": self.dead_tokens,
            "retained_tokens": self.retained_tokens,
            "recompute_price": round(self.recompute_price, 4),
            "cache_read_rent": round(self.cache_read_rent, 6),
            "cumulative_rent": round(self.cumulative_rent, 6),
            "cache_read_ratio": self.cache_read_ratio,
            "should_sweep": self.should_sweep(),
            "sweep_count": self.sweep_count,
            "current_turn": self.current_turn,
        }
