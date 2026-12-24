"""Unified Error & Tool-Denial Ledger (WAL-mode SQLite + live Markdown digest).

Pure-stdlib module safe under ``python3 -S`` hooks and the warm ``omegactld`` daemon.

Captures every:
- ``pre_tool_guard.py`` deny / ask / force_ask (incl. empty/malformed payloads)
- native C ``omega-pre-tool`` fail-closed denials (via ``tool_errors.pending.jsonl`` spool)
- ``post_tool_audit.py`` non-zero exits, stderr/error outputs, and failed ``omega-code`` calls
- ``omega-code`` / ``cmd_code_run`` uncaught exceptions & non-zero exits
- ``stop_verify.py`` continue/block decisions
- ``omega_core/errors.py`` swallowed exceptions

Storage:
- SQLite WAL database at ``<state_dir>/tool_errors.db`` (``~/.antigem/state/tool_errors.db``)
- Latest 100 real (``is_test = 0``) events auto-rendered to ``<state_dir>/TOOL_ERRORS.md``
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sqlite3
import sys
import threading
import time
from typing import Any

from . import OmegaPaths, get_paths, locked_file_op

__all__ = [
    "LEDGER_DB_NAME",
    "LEDGER_MD_NAME",
    "PENDING_SPOOL_NAME",
    "MAX_DIGEST_ROWS",
    "flush_pending",
    "get_error_stats",
    "is_test_event",
    "parse_exit_code",
    "pending_spool_path",
    "query_errors",
    "record_error_event",
    "record_swallow",
    "render_markdown_digest",
    "resolve_model_name",
    "scrub_secrets",
    "tool_errors_db_path",
    "tool_errors_md_path",
]

LEDGER_DB_NAME = "tool_errors.db"
LEDGER_MD_NAME = "TOOL_ERRORS.md"
PENDING_SPOOL_NAME = "tool_errors.pending.jsonl"
MAX_DIGEST_ROWS = 100

# PRAGMA user_version marker so DDL runs exactly once per DB file (zero DDL on hot path).
_SCHEMA_VERSION = 0x0E770001

_TLS = threading.local()
_RENDER_LOCK = threading.Lock()
_HOT_DEDUP_LOCK = threading.Lock()
_HOT_DEDUP_LAST: dict[tuple[str, str], float] = {}
_HOT_DEDUP_WINDOW_S = 5.0
_LAST_HOT_RENDER_TS: dict[str, float] = {}
_HOT_RENDER_MIN_INTERVAL_S = 2.0
_MODEL_CACHE: dict[tuple[str, int], str] = {}
_MODEL_CACHE_LOCK = threading.Lock()

_TEST_CONV_RX = re.compile(
    r"^(?:e2e_|txgate_|test_|replay_|sec_check|eval_|pytest_|unittest_|mock_|fixture_|synthetic_)",
    re.IGNORECASE,
)

# Cheap substring pre-check before running regex scrubbers on every call.
_SECRET_HINT_TOKENS = (
    "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "sk-", "AIza", "xox", "AKIA",
    "PRIVATE KEY", "Bearer ", "Basic ", "token", "secret", "password",
    "passwd", "api_key", "apikey", "api-key", "authorization", "cookie",
)

_SECRET_SUB_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{12,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
)

_SECRET_KV_RX = re.compile(
    r"""(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|token|secret|password|passwd|authorization|cookie)\b(["']?\s*[:=]\s*["']?)([^\s"',;}\n&]{4,})"""
)

_EXIT_CODE_RX = re.compile(
    r"(?:Command exited with code|exited with (?:status|code)|exit[_ ]code\s*[:=]|returncode\s*[:=])\s*(-?\d+)",
    re.IGNORECASE,
)
_STDERR_ERR_RX = re.compile(
    r"(?:traceback \(most recent call last\)|error:|exception:|fatal:|permission denied|command not found|"
    r"no such file or directory|syntaxerror|typeerror|valueerror|keyerror|importerror|modulenotfounderror|"
    r"attributeerror|nameerror|runtimeerror|assertionerror|segmentation fault|killed|timed out|denied)",
    re.IGNORECASE,
)
_TRANSCRIPT_MODEL_RX = re.compile(r'"model"\s*:\s*"([^"]{1,80})"')


def _resolve_state_dir(paths: OmegaPaths | None = None, state_dir: str | None = None) -> str:
    if state_dir:
        return os.path.abspath(os.path.expanduser(state_dir))
    if paths is not None:
        return paths.state_dir
    return get_paths().state_dir


def tool_errors_db_path(paths: OmegaPaths | None = None, *, state_dir: str | None = None) -> str:
    return os.path.join(_resolve_state_dir(paths, state_dir), LEDGER_DB_NAME)


def tool_errors_md_path(paths: OmegaPaths | None = None, *, state_dir: str | None = None) -> str:
    return os.path.join(_resolve_state_dir(paths, state_dir), LEDGER_MD_NAME)


def pending_spool_path(paths: OmegaPaths | None = None, *, state_dir: str | None = None) -> str:
    return os.path.join(_resolve_state_dir(paths, state_dir), PENDING_SPOOL_NAME)


def scrub_secrets(text: str, *, max_len: int = 4000) -> str:
    """Scrub tokens/keys/passwords from free text with a fast no-op check for clean strings."""
    if not text:
        return ""
    s = str(text)
    if len(s) > max_len:
        s = s[:max_len] + "...[truncated]"
    low = s.lower()
    if not any(tok.lower() in low for tok in _SECRET_HINT_TOKENS):
        return s
    for rx in _SECRET_SUB_PATTERNS:
        s = rx.sub("[REDACTED_SECRET]", s)
    s = _SECRET_KV_RX.sub(r"\1\2[REDACTED_SECRET]", s)
    return s


def _sanitize_conv_id(conv_id: str | None) -> str:
    raw = str(conv_id or "").strip()
    if not raw:
        return "default"
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "", raw)[:64]
    return cleaned or "default"


def is_test_event(conv_id: str = "", *, explicit: bool | None = None) -> bool:
    """Return True for synthetic tests/probes so TOOL_ERRORS.md stays strictly real."""
    if explicit is not None:
        return bool(explicit)
    if os.environ.get("OMEGA_IS_TEST") == "1" or os.environ.get("OMEGA_TEST") == "1":
        return True
    cid = _sanitize_conv_id(conv_id)
    if _TEST_CONV_RX.match(cid):
        return True
    if not os.environ.get("OMEGA_HOME") and ("unittest" in sys.modules or "pytest" in sys.modules):
        return True
    return False


def _now_iso(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_model_name(
    payload: dict[str, Any] | None = None,
    *,
    conv_id: str = "",
    transcript_path: str = "",
    explicit: str = "",
) -> str:
    """Resolve active model name (e.g. gemini-helium-high / neon) with cached tail read."""
    if explicit and explicit.strip():
        return explicit.strip()[:80]
    if isinstance(payload, dict):
        for key in ("model", "modelName", "model_name", "activeModel"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:80]
    for env_key in ("OMEGA_MODEL", "ANTIGEM_MODEL", "AGY_MODEL", "GEMINI_MODEL"):
        ev = os.environ.get(env_key, "").strip()
        if ev:
            return ev[:80]

    # Tail-read the active conversation's transcript.jsonl (~4KB from EOF, cached by size).
    tpath = transcript_path.strip() if transcript_path else ""
    if not tpath and isinstance(payload, dict):
        tpath = str(payload.get("transcriptPath") or "").strip()
    cid = _sanitize_conv_id(conv_id or (payload.get("conversationId") if isinstance(payload, dict) else ""))
    if not tpath and cid and cid != "default" and not _TEST_CONV_RX.match(cid):
        cand = os.path.expanduser(f"~/.gemini/antigravity-cli/brain/{cid}/.system_generated/logs/transcript.jsonl")
        if os.path.isfile(cand):
            tpath = cand
    if not tpath:
        return ""
    fp = os.path.expanduser(tpath)
    try:
        st = os.stat(fp)
    except OSError:
        return ""
    cache_key = (fp, int(st.st_size))
    with _MODEL_CACHE_LOCK:
        hit = _MODEL_CACHE.get(cache_key)
        if hit is not None:
            return hit
    found = ""
    try:
        with open(fp, "rb") as f:
            seek_pos = max(0, st.st_size - 65536)
            f.seek(seek_pos)
            chunk = f.read().decode("utf-8", errors="ignore")
        matches = _TRANSCRIPT_MODEL_RX.findall(chunk)
        if matches:
            found = matches[-1][:80]
    except OSError:
        found = ""
    with _MODEL_CACHE_LOCK:
        if len(_MODEL_CACHE) > 64:
            _MODEL_CACHE.clear()
        _MODEL_CACHE[cache_key] = found
    return found


def parse_exit_code(
    *,
    payload: dict[str, Any] | None = None,
    output: str = "",
    err: str = "",
) -> int | None:
    """Extract numeric exit code from payload fields or output/error text."""
    if isinstance(payload, dict):
        for key in ("exit_code", "exitCode", "returncode", "return_code", "status_code"):
            val = payload.get(key)
            if isinstance(val, bool):
                continue
            if isinstance(val, int):
                return val
            if isinstance(val, str) and re.fullmatch(r"-?\d+", val.strip()):
                return int(val.strip())
    for text in (err, output):
        if not text:
            continue
        m = _EXIT_CODE_RX.search(text)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
    return None


def looks_like_stderr_error(stderr_text: str) -> bool:
    """Return True if stderr text represents an actual error/failure rather than benign progress."""
    if not stderr_text or not stderr_text.strip():
        return False
    return bool(_STDERR_ERR_RX.search(stderr_text))


def _ensure_schema(conn: sqlite3.Connection) -> None:
    uv = int(conn.execute("PRAGMA user_version;").fetchone()[0])
    if uv == _SCHEMA_VERSION:
        return
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tool_errors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            ts_iso TEXT NOT NULL,
            conv_id TEXT NOT NULL DEFAULT 'default',
            model TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL,
            tool TEXT NOT NULL DEFAULT '',
            decision TEXT NOT NULL DEFAULT '',
            exit_code INTEGER,
            error_class TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            cmd_preview TEXT NOT NULL DEFAULT '',
            elapsed_ms REAL NOT NULL DEFAULT 0.0,
            is_test INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_tool_errors_real_ts
            ON tool_errors(is_test, ts DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_tool_errors_conv
            ON tool_errors(conv_id, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_tool_errors_source
            ON tool_errors(source, ts DESC);
        """
    )
    conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION};")
    conn.commit()


def _get_conn(db_path: str) -> sqlite3.Connection:
    """Return a cached thread-local WAL SQLite connection (re-opens if file was replaced/deleted)."""
    conns: dict[str, tuple[sqlite3.Connection, int | None]] = getattr(_TLS, "conns", None)
    if conns is None:
        conns = {}
        _TLS.conns = conns

    cur_ino: int | None = None
    try:
        cur_ino = os.stat(db_path).st_ino
    except OSError:
        cur_ino = None

    cached = conns.get(db_path)
    if cached is not None:
        conn, old_ino = cached
        if cur_ino is not None and old_ino == cur_ino:
            return conn
        try:
            conn.close()
        except sqlite3.Error as _cexc:
            sys.stderr.write(f"[error_ledger] close ignored: {_cexc}\n")
        conns.pop(db_path, None)

    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA mmap_size=33554432;")
    _ensure_schema(conn)
    try:
        new_ino = os.stat(db_path).st_ino
    except OSError:
        new_ino = None
    conns[db_path] = (conn, new_ino)
    return conn


def _insert_row(conn: sqlite3.Connection, row: tuple[Any, ...]) -> int:
    cur = conn.execute(
        """
        INSERT INTO tool_errors
            (ts, ts_iso, conv_id, model, source, tool, decision, exit_code,
             error_class, reason, cmd_preview, elapsed_ms, is_test)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        row,
    )
    return int(cur.lastrowid or 0)


def _drain_pending_locked(conn: sqlite3.Connection, sdir: str) -> int:
    """Drain atomic C-written spool lines from tool_errors.pending.jsonl into SQLite."""
    spool = os.path.join(sdir, PENDING_SPOOL_NAME)
    if not os.path.isfile(spool):
        return 0
    try:
        if os.path.getsize(spool) == 0:
            return 0
    except OSError:
        return 0

    def _drain() -> list[str]:
        if not os.path.isfile(spool):
            return []
        try:
            with open(spool, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            # Truncate cleanly while holding lock so concurrent O_APPEND writers don't lose a line
            # pointing at an unlinked inode.
            with open(spool, "w", encoding="utf-8"):
                pass
            return lines
        except OSError:
            return []

    lines = locked_file_op(spool + ".lock", _drain)
    if not lines:
        return 0

    inserted = 0
    conn.execute("BEGIN;")
    try:
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
                if not isinstance(rec, dict):
                    continue
            except Exception:
                continue
            ts = float(rec.get("ts") or time.time())
            cid = _sanitize_conv_id(str(rec.get("conv_id") or "default"))
            model = resolve_model_name(
                conv_id=cid,
                explicit=str(rec.get("model") or ""),
            )
            exit_val = rec.get("exit_code")
            exit_code = int(exit_val) if isinstance(exit_val, int) and not isinstance(exit_val, bool) else None
            row_is_test = 1 if is_test_event(cid, explicit=rec.get("is_test") if isinstance(rec.get("is_test"), bool) else None) else 0
            _insert_row(
                conn,
                (
                    ts,
                    str(rec.get("ts_iso") or _now_iso(ts)),
                    cid,
                    model,
                    str(rec.get("source") or "omega-pre-tool")[:48],
                    str(rec.get("tool") or "")[:64],
                    str(rec.get("decision") or "deny")[:24],
                    exit_code,
                    str(rec.get("error_class") or "NATIVE_DENY")[:64],
                    scrub_secrets(str(rec.get("reason") or ""), max_len=4000),
                    scrub_secrets(str(rec.get("cmd_preview") or ""), max_len=500),
                    round(float(rec.get("elapsed_ms") or 0.0), 2),
                    row_is_test,
                ),
            )
            inserted += 1
        conn.execute("COMMIT;")
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except sqlite3.Error as _rexc:
            sys.stderr.write(f"[error_ledger] rollback ignored: {_rexc}\n")
        raise
    return inserted


def flush_pending(
    paths: OmegaPaths | None = None,
    *,
    state_dir: str | None = None,
    render: bool = True,
) -> int:
    """Drain any spooled native C denials into tool_errors.db and optionally refresh TOOL_ERRORS.md."""
    if getattr(_TLS, "in_ledger", False):
        return 0
    _TLS.in_ledger = True
    try:
        sdir = _resolve_state_dir(paths, state_dir)
        os.makedirs(sdir, exist_ok=True)
        conn = _get_conn(os.path.join(sdir, LEDGER_DB_NAME))
        count = _drain_pending_locked(conn, sdir)
        if render and (count > 0 or not os.path.isfile(os.path.join(sdir, LEDGER_MD_NAME))):
            _render_markdown_locked(conn, sdir, limit=MAX_DIGEST_ROWS)
        return count
    except Exception:
        return 0
    finally:
        _TLS.in_ledger = False


def _md_cell(text: str, *, max_len: int = 240) -> str:
    clean = str(text or "").replace("\r", " ").replace("\n", " ↵ ").replace("|", "\\|").strip()
    if len(clean) > max_len:
        clean = clean[: max_len - 3] + "..."
    return clean


def _render_markdown_locked(conn: sqlite3.Connection, sdir: str, *, limit: int = MAX_DIGEST_ROWS) -> str:
    md_path = os.path.join(sdir, LEDGER_MD_NAME)
    db_path = os.path.join(sdir, LEDGER_DB_NAME)
    with _RENDER_LOCK:
        rows = conn.execute(
            """
            SELECT id, ts_iso, conv_id, model, source, tool, decision, exit_code,
                   error_class, reason, cmd_preview, elapsed_ms
            FROM tool_errors
            WHERE is_test = 0
            ORDER BY ts DESC, id DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        totals = conn.execute(
            "SELECT SUM(CASE WHEN is_test = 0 THEN 1 ELSE 0 END), SUM(CASE WHEN is_test = 1 THEN 1 ELSE 0 END) FROM tool_errors"
        ).fetchone()
        real_total = int((totals[0] if totals else 0) or 0)
        test_total = int((totals[1] if totals else 0) or 0)
        by_src = conn.execute(
            """
            SELECT source, COUNT(*) AS cnt
            FROM tool_errors
            WHERE is_test = 0
            GROUP BY source
            ORDER BY cnt DESC, source ASC
            """
        ).fetchall()
        now_s = _now_iso(time.time())
        lines: list[str] = [
            "# TOOL_ERRORS.md — Unified Error & Tool-Denial Ledger",
            "",
            f"- **Updated:** `{now_s}`",
            f"- **Database:** `{db_path}` (SQLite WAL)",
            f"- **Real Events Stored:** `{real_total}` (showing latest `{len(rows)}`, cap `{limit}`; `{test_total}` test event(s) hidden)",
        ]
        if by_src:
            src_summary = " · ".join(f"`{s}`: {c}" for s, c in by_src)
            lines.append(f"- **By Source:** {src_summary}")
        lines.extend(["", "| # | Time | Model | Conv | Source | Tool | Decision / Exit | Error Class | Reason | Command / Args |", "|---:|---|---|---|---|---|---|---|---|---|"])
        if not rows:
            lines.append("| — | — | — | — | — | — | — | — | No real errors recorded. | — |")
        else:
            for r in rows:
                eid, ts_iso, conv_id, model, source, tool, decision, exit_code, err_cls, reason, cmd_prev, _ms = r
                dec_exit = decision or ""
                if exit_code is not None:
                    dec_exit = f"{dec_exit} (exit {exit_code})" if dec_exit else f"exit {exit_code}"
                lines.append(
                    f"| {eid} | `{_md_cell(ts_iso, max_len=32)}` | `{_md_cell(model or '-', max_len=32)}` "
                    f"| `{_md_cell((conv_id or '-')[:12], max_len=16)}` | `{_md_cell(source, max_len=24)}` "
                    f"| `{_md_cell(tool or '-', max_len=24)}` | `{_md_cell(dec_exit or '-', max_len=24)}` "
                    f"| `{_md_cell(err_cls or '-', max_len=32)}` | {_md_cell(reason, max_len=260)} "
                    f"| `{_md_cell(cmd_prev or '-', max_len=160)}` |"
                )
        lines.append("")
        content = "\n".join(lines)
        tmp = f"{md_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, md_path)
    return md_path


def render_markdown_digest(
    paths: OmegaPaths | None = None,
    *,
    state_dir: str | None = None,
    limit: int = MAX_DIGEST_ROWS,
) -> str:
    """Force-render TOOL_ERRORS.md from the latest ``limit`` non-test rows."""
    sdir = _resolve_state_dir(paths, state_dir)
    os.makedirs(sdir, exist_ok=True)
    conn = _get_conn(os.path.join(sdir, LEDGER_DB_NAME))
    _drain_pending_locked(conn, sdir)
    return _render_markdown_locked(conn, sdir, limit=limit)


def record_error_event(
    *,
    source: str,
    tool: str = "",
    decision: str = "",
    exit_code: int | None = None,
    error_class: str = "",
    reason: str = "",
    cmd_preview: str = "",
    conv_id: str = "default",
    model: str = "",
    payload: dict[str, Any] | None = None,
    transcript_path: str = "",
    elapsed_ms: float = 0.0,
    is_test: bool | None = None,
    render: bool = True,
    paths: OmegaPaths | None = None,
    state_dir: str | None = None,
) -> int:
    """Record one event into WAL SQLite tool_errors.db and immediately refresh TOOL_ERRORS.md for real events.

    Never raises and guards against recursion when called inside error handlers.
    """
    if getattr(_TLS, "in_ledger", False):
        return 0
    _TLS.in_ledger = True
    try:
        sdir = _resolve_state_dir(paths, state_dir)
        os.makedirs(sdir, exist_ok=True)
        cid = _sanitize_conv_id(conv_id)
        ts = time.time()
        test_flag = 1 if is_test_event(cid, explicit=is_test) else 0
        resolved_model = resolve_model_name(
            payload,
            conv_id=cid,
            transcript_path=transcript_path,
            explicit=model,
        )
        ec: int | None = None
        if exit_code is not None and not isinstance(exit_code, bool):
            ec = int(exit_code)
        db_path = os.path.join(sdir, LEDGER_DB_NAME)
        conn = _get_conn(db_path)
        drained = _drain_pending_locked(conn, sdir)
        row_id = _insert_row(
            conn,
            (
                ts,
                _now_iso(ts),
                cid,
                resolved_model,
                str(source or "unknown")[:48],
                str(tool or "")[:64],
                str(decision or "")[:24],
                ec,
                str(error_class or "")[:64],
                scrub_secrets(reason, max_len=4000),
                scrub_secrets(cmd_preview, max_len=500),
                round(float(elapsed_ms or 0.0), 2),
                test_flag,
            ),
        )
        if render and (test_flag == 0 or drained > 0 or not os.path.isfile(os.path.join(sdir, LEDGER_MD_NAME))):
            _render_markdown_locked(conn, sdir, limit=MAX_DIGEST_ROWS)
        return row_id
    except Exception:
        return 0
    finally:
        _TLS.in_ledger = False


def record_swallow(
    tag: str,
    exc: BaseException,
    *,
    hot: bool = False,
    state_dir: str | None = None,
    paths: OmegaPaths | None = None,
) -> int:
    """Fast never-raise sink for omega_core.errors.swallow()."""
    if getattr(_TLS, "in_ledger", False):
        return 0
    exc_type = type(exc).__name__
    now = time.monotonic()
    if hot:
        key = (str(tag), exc_type)
        with _HOT_DEDUP_LOCK:
            last = _HOT_DEDUP_LAST.get(key, 0.0)
            if now - last < _HOT_DEDUP_WINDOW_S:
                return 0
            if len(_HOT_DEDUP_LAST) > 256:
                _HOT_DEDUP_LAST.clear()
            _HOT_DEDUP_LAST[key] = now

    sdir = _resolve_state_dir(paths, state_dir)
    should_render = True
    if hot:
        with _HOT_DEDUP_LOCK:
            last_r = _LAST_HOT_RENDER_TS.get(sdir, 0.0)
            if now - last_r < _HOT_RENDER_MIN_INTERVAL_S:
                should_render = False
            else:
                _LAST_HOT_RENDER_TS[sdir] = now

    conv_id = os.environ.get("OMEGA_CONV_ID", "default")
    return record_error_event(
        source="errors.swallow",
        tool=str(tag)[:64],
        decision="swallow_hot" if hot else "swallow",
        exit_code=None,
        error_class=exc_type,
        reason=f"[{tag}] {exc_type}: {exc}",
        cmd_preview="",
        conv_id=conv_id,
        render=should_render,
        paths=paths,
        state_dir=state_dir,
    )


def query_errors(
    *,
    limit: int = 25,
    include_test: bool = False,
    source: str = "",
    conv_id: str = "",
    paths: OmegaPaths | None = None,
    state_dir: str | None = None,
) -> list[dict[str, Any]]:
    """Return latest ledger rows as dicts (newest first)."""
    sdir = _resolve_state_dir(paths, state_dir)
    db_path = os.path.join(sdir, LEDGER_DB_NAME)
    if not os.path.isfile(db_path):
        flush_pending(paths, state_dir=state_dir, render=True)
    if not os.path.isfile(db_path):
        return []
    conn = _get_conn(db_path)
    _drain_pending_locked(conn, sdir)
    where: list[str] = []
    params: list[Any] = []
    if not include_test:
        where.append("is_test = 0")
    if source:
        where.append("source = ?")
        params.append(source)
    if conv_id:
        where.append("conv_id = ?")
        params.append(_sanitize_conv_id(conv_id))
    sql = (
        "SELECT id, ts, ts_iso, conv_id, model, source, tool, decision, exit_code, "
        "error_class, reason, cmd_preview, elapsed_ms, is_test "
        "FROM tool_errors"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ts DESC, id DESC LIMIT ?"
    params.append(max(1, int(limit)))
    rows = conn.execute(sql, params).fetchall()
    cols = (
        "id", "ts", "ts_iso", "conv_id", "model", "source", "tool", "decision",
        "exit_code", "error_class", "reason", "cmd_preview", "elapsed_ms", "is_test",
    )
    return [dict(zip(cols, r)) for r in rows]


def get_error_stats(
    paths: OmegaPaths | None = None,
    *,
    state_dir: str | None = None,
) -> dict[str, Any]:
    """Return aggregate counts for real vs test events by source, model, and error class."""
    sdir = _resolve_state_dir(paths, state_dir)
    db_path = os.path.join(sdir, LEDGER_DB_NAME)
    md_path = os.path.join(sdir, LEDGER_MD_NAME)
    if not os.path.isfile(db_path):
        return {"ok": True, "db": db_path, "md": md_path, "real_total": 0, "test_total": 0, "by_source": {}, "by_model": {}, "by_class": {}}
    conn = _get_conn(db_path)
    _drain_pending_locked(conn, sdir)
    totals = conn.execute(
        "SELECT SUM(CASE WHEN is_test = 0 THEN 1 ELSE 0 END), SUM(CASE WHEN is_test = 1 THEN 1 ELSE 0 END) FROM tool_errors"
    ).fetchone()
    by_source = dict(
        conn.execute(
            "SELECT source, COUNT(*) FROM tool_errors WHERE is_test = 0 GROUP BY source ORDER BY COUNT(*) DESC"
        ).fetchall()
    )
    by_model = dict(
        conn.execute(
            "SELECT CASE WHEN model = '' THEN 'unknown' ELSE model END, COUNT(*) FROM tool_errors WHERE is_test = 0 GROUP BY 1 ORDER BY COUNT(*) DESC"
        ).fetchall()
    )
    by_class = dict(
        conn.execute(
            "SELECT CASE WHEN error_class = '' THEN 'unknown' ELSE error_class END, COUNT(*) FROM tool_errors WHERE is_test = 0 GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 20"
        ).fetchall()
    )
    return {
        "ok": True,
        "db": db_path,
        "md": md_path,
        "real_total": int((totals[0] if totals else 0) or 0),
        "test_total": int((totals[1] if totals else 0) or 0),
        "by_source": by_source,
        "by_model": by_model,
        "by_class": by_class,
    }
