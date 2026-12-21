"""Vectorless Python AST Code-Graph Indexer & Recursive-CTE Call-Graph Navigator.

Pure Python 3.14 stdlib + SQLite FTS5 ($0.00, zero embeddings, zero pip deps).
Parses repositories incrementally (SHA-256 skip unchanged files) into exact
symbols, signatures, docstrings, line ranges, and call edges so agents read
only the exact 30 lines needed instead of whole files.
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
import sqlite3
import threading
import time
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import (
    SCHEMA_BIT_CODEGRAPH,
    OmegaPaths,
    ensure_dirs,
    get_paths,
    mark_schema_bit,
    safe_fts_query,
    schema_has_bit,
    tune_sqlite,
)

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build", ".antigem"}

_NONPYTHON_EXTS = {".ts", ".tsx", ".js", ".mjs", ".kt", ".rs"}
_SUPPORTED_EXTS = {".py"} | _NONPYTHON_EXTS
_CALL_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "typeof", "instanceof",
    "new", "delete", "void", "in", "of", "await", "yield", "function", "fn",
    "fun", "class", "interface", "impl", "struct", "enum", "trait", "match",
    "union", "namespace", "type", "object", "val", "var",
}


def _parse_nonpython_source(fp: str, src: str, ext: str) -> tuple[list[tuple], list[tuple]]:
    """Fast stdlib regex symbol/call extractor for TS/JS/Kotlin/Rust sources."""
    lines = src.splitlines()
    is_js = ext in {".ts", ".tsx", ".js", ".mjs"}
    is_kotlin = ext == ".kt"
    is_rust = ext == ".rs"

    depth_before: list[int] = []
    _depth = 0
    for _ln in lines:
        depth_before.append(_depth)
        _depth += _ln.count("{") - _ln.count("}")

    raw: list[dict[str, Any]] = []
    seen_line_name: set[tuple[int, str]] = set()
    def_positions: dict[int, set[int]] = {}
    container: dict[str, Any] | None = None

    def _add(name: str, qualname: str, kind: str, lineno: int, signature: str, name_col: int) -> None:
        clean = name.strip("`")
        if not clean or (lineno, clean) in seen_line_name:
            return
        seen_line_name.add((lineno, clean))
        raw.append(
            {
                "name": clean,
                "qualname": qualname.strip("`") or clean,
                "kind": kind,
                "start": lineno,
                "signature": signature[:200],
            }
        )
        def_positions.setdefault(lineno, set()).add(name_col)

    for idx, line in enumerate(lines):
        lineno = idx + 1
        if container is not None and lineno > container["line"] and depth_before[idx] <= container["depth"]:
            container = None
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        sig = stripped
        line_container_name = container["name"] if container else ""

        if is_js:
            m = re.search(r"\b(class|interface|enum|namespace)\s+([A-Za-z_$][\w$]*)", line)
            if m:
                _add(m.group(2), m.group(2), m.group(1), lineno, sig, m.start(2))
                container = {"name": m.group(2), "line": lineno, "depth": depth_before[idx]}
                continue
            m = re.search(r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)", line)
            if m:
                kind = "method" if line_container_name else "function"
                qn = f"{line_container_name}.{m.group(1)}" if line_container_name else m.group(1)
                _add(m.group(1), qn, kind, lineno, sig, m.start(1))
                continue
            m = re.search(r"\btype\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*=", line)
            if m:
                _add(m.group(1), m.group(1), "type", lineno, sig, m.start(1))
                continue
            m = re.search(
                r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)",
                line,
            )
            if m:
                _add(m.group(1), m.group(1), "function", lineno, sig, m.start(1))
                continue
            m = re.match(
                r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|async\s+|readonly\s+|abstract\s+|override\s+|get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::[^{;]+)?\{",
                line,
            )
            if m and m.group(1) not in _CALL_KEYWORDS:
                qn = f"{line_container_name}.{m.group(1)}" if line_container_name else m.group(1)
                kind = "method" if line_container_name else "function"
                _add(m.group(1), qn, kind, lineno, sig, m.start(1))
                continue
        elif is_kotlin:
            m = re.search(
                r"\b(?:data\s+|sealed\s+|open\s+|abstract\s+|inner\s+|value\s+|annotation\s+)?(class|interface|object)\s+([A-Za-z_][\w]*)",
                line,
            )
            if not m:
                m = re.search(r"\benum\s+class\s+([A-Za-z_][\w]*)", line)
                if m:
                    _add(m.group(1), m.group(1), "enum", lineno, sig, m.start(1))
                    container = {"name": m.group(1), "line": lineno, "depth": depth_before[idx]}
                    continue
            if m:
                _add(m.group(2), m.group(2), m.group(1), lineno, sig, m.start(2))
                container = {"name": m.group(2), "line": lineno, "depth": depth_before[idx]}
                continue
            m = re.search(
                r"\bfun\s+(?:<[^>]+>\s+)?(?:([A-Za-z_][\w]*)\.)?([A-Za-z_][\w]*|`[^`]+`)\s*(?:<[^>]*>)?\s*\(",
                line,
            )
            if m:
                recv, nm = m.group(1), m.group(2).strip("`")
                prefix = recv or line_container_name
                qn = f"{prefix}.{nm}" if prefix else nm
                kind = "method" if prefix else "function"
                _add(nm, qn, kind, lineno, sig, m.start(2))
                continue
        elif is_rust:
            m = re.search(r"\bimpl\s+(?:<[^>]*>\s+)?([A-Za-z_][\w]*)(?:\s+for\s+([A-Za-z_][\w]*))?", line)
            if m:
                nm = m.group(2) or m.group(1)
                _add(nm, nm, "impl", lineno, sig, m.start(2) if m.group(2) else m.start(1))
                container = {"name": nm, "line": lineno, "depth": depth_before[idx]}
                continue
            m = re.search(r"\b(?:pub\s+)?(struct|enum|trait|union)\s+([A-Za-z_][\w]*)", line)
            if m:
                _add(m.group(2), m.group(2), m.group(1), lineno, sig, m.start(2))
                if m.group(1) == "trait":
                    container = {"name": m.group(2), "line": lineno, "depth": depth_before[idx]}
                continue
            m = re.search(r"\bfn\s+([A-Za-z_][\w]*)\s*(?:<[^>]*>)?\s*\(", line)
            if m:
                qn = f"{line_container_name}.{m.group(1)}" if line_container_name else m.group(1)
                kind = "method" if line_container_name else "function"
                _add(m.group(1), qn, kind, lineno, sig, m.start(1))
                continue

    raw.sort(key=lambda s: (s["start"], s["name"]))
    syms: list[tuple] = []
    for i, s in enumerate(raw):
        end = raw[i + 1]["start"] - 1 if i + 1 < len(raw) and raw[i + 1]["start"] > s["start"] else (len(lines) if lines else s["start"])
        if end < s["start"]:
            end = s["start"]
        s["end"] = end
        syms.append((fp, s["name"], s["qualname"], s["kind"], s["start"], end, s["signature"], ""))

    callable_syms = [s for s in raw if s["kind"] in {"function", "method"}]
    edges: list[tuple] = []
    seen_edges: set[tuple[str, str, int]] = set()
    for idx, line in enumerate(lines):
        lineno = idx + 1
        code = line.split("//", 1)[0]
        for m in re.finditer(r"([A-Za-z_$][\w$]*)\s*\(", code):
            callee = m.group(1)
            if callee in _CALL_KEYWORDS:
                continue
            if m.start(1) in def_positions.get(lineno, set()):
                continue
            caller = "<module>"
            for s in callable_syms:
                if s["start"] <= lineno <= s["end"]:
                    caller = s["qualname"]
                elif s["start"] > lineno:
                    break
            key = (caller, callee, lineno)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            edges.append((fp, caller, callee, lineno))
    return syms, edges


def _db_path(paths: OmegaPaths) -> str:
    return os.path.join(paths.omega_home, "codegraph.db")


def _connect(paths: OmegaPaths, *, read_only: bool = False, cross_thread: bool = False) -> sqlite3.Connection:
    ensure_dirs(paths)
    conn = sqlite3.connect(_db_path(paths), timeout=5.0, check_same_thread=not cross_thread)
    conn.row_factory = sqlite3.Row
    if schema_has_bit(conn, SCHEMA_BIT_CODEGRAPH):
        # Migration: add stat columns for fast pre-filter (idempotent).
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(files)").fetchall()}
            if "mtime" not in cols:
                conn.execute("ALTER TABLE files ADD COLUMN mtime REAL")
            if "size" not in cols:
                conn.execute("ALTER TABLE files ADD COLUMN size INTEGER")
            conn.commit()
        except sqlite3.Error:
            pass
        tune_sqlite(conn, read_only=read_only)
        return conn
    tune_sqlite(conn, read_only=False)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            sha256 TEXT NOT NULL,
            lines INTEGER NOT NULL,
            indexed_at INTEGER NOT NULL,
            mtime REAL,
            size INTEGER
        );

        CREATE TABLE IF NOT EXISTS symbols (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            name TEXT NOT NULL,
            qualname TEXT NOT NULL,
            kind TEXT NOT NULL,
            start_line INTEGER NOT NULL,
            end_line INTEGER NOT NULL,
            signature TEXT NOT NULL DEFAULT '',
            docstring TEXT NOT NULL DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS idx_sym_file ON symbols(file_path);
        CREATE INDEX IF NOT EXISTS idx_sym_name ON symbols(name);

        CREATE VIRTUAL TABLE IF NOT EXISTS symbols_fts USING fts5(
            name, qualname, signature, docstring, file_path,
            content='symbols', content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS sym_ai AFTER INSERT ON symbols BEGIN
            INSERT INTO symbols_fts(rowid, name, qualname, signature, docstring, file_path)
            VALUES (new.id, new.name, new.qualname, new.signature, new.docstring, new.file_path);
        END;
        CREATE TRIGGER IF NOT EXISTS sym_ad AFTER DELETE ON symbols BEGIN
            INSERT INTO symbols_fts(symbols_fts, rowid, name, qualname, signature, docstring, file_path)
            VALUES ('delete', old.id, old.name, old.qualname, old.signature, old.docstring, old.file_path);
        END;

        CREATE TABLE IF NOT EXISTS call_edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            caller_file TEXT NOT NULL,
            caller_symbol TEXT NOT NULL,
            callee_name TEXT NOT NULL,
            lineno INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_edge_callee ON call_edges(callee_name);
        CREATE INDEX IF NOT EXISTS idx_edge_caller ON call_edges(caller_symbol);
        """
    )
    mark_schema_bit(conn, SCHEMA_BIT_CODEGRAPH)
    conn.commit()
    return conn


def _format_args(args: ast.arguments) -> str:
    names = [a.arg for a in args.posonlyargs] + [a.arg for a in args.args]
    if args.vararg:
        names.append(f"*{args.vararg.arg}")
    names += [a.arg for a in args.kwonlyargs]
    if args.kwarg:
        names.append(f"**{args.kwarg.arg}")
    return f"({', '.join(names)})"


def _extract_callee(node: ast.Call) -> str:
    fn = node.func
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute):
        return fn.attr
    return ""


class CodeGraph:
    def __init__(self, paths: OmegaPaths | None = None):
        self.paths = paths or get_paths()
        self._ro_conn: sqlite3.Connection | None = None  # cached read-only connection
        self._ro_lock = threading.Lock()  # serialize cross-thread access to cached connection

    def _read_conn(self) -> sqlite3.Connection:
        """Reuse one read-only connection (avoids ~0.7ms of PRAGMA/schema setup per query)."""
        with self._ro_lock:
            if self._ro_conn is None:
                self._ro_conn = _connect(self.paths, read_only=True, cross_thread=True)
                try:
                    self._ro_conn.execute("PRAGMA query_only=ON")
                except Exception as _exc:
                    _omega_swallow("codegraph", _exc, hot=True)
            return self._ro_conn

    def _invalidate_ro(self) -> None:
        if self._ro_conn is not None:
            try:
                self._ro_conn.close()
            except Exception as _exc:
                _omega_swallow("codegraph", _exc, hot=True)
            self._ro_conn = None

    def close(self) -> None:
        self._invalidate_ro()

    def __del__(self) -> None:
        self._invalidate_ro()

    def index_directory(self, root_dir: str) -> dict[str, Any]:
        """Incrementally index .py/.ts/.tsx/.js/.mjs/.kt/.rs files under root_dir (SHA-256 skip)."""
        t0 = time.monotonic()
        abs_root = os.path.abspath(os.path.expanduser(root_dir))
        self._invalidate_ro()  # clear stale read snapshot before writing
        conn = _connect(self.paths)
        indexed = 0
        skipped = 0
        errors = 0
        symbols_added = 0
        edges_added = 0
        now = int(time.time())

        try:
            existing = {r["path"]: (r["sha256"], r["mtime"], r["size"]) for r in conn.execute("SELECT path, sha256, mtime, size FROM files").fetchall()}
            seen_on_disk: set[str] = set()
            for root, dirs, files in os.walk(abs_root):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                for fn in sorted(files):
                    ext = os.path.splitext(fn)[1].lower()
                    if ext not in _SUPPORTED_EXTS or ".bak" in fn:
                        continue
                    fp = os.path.join(root, fn)
                    seen_on_disk.add(fp)
                    try:
                        st = os.stat(fp)
                    except OSError:
                        errors += 1
                        continue
                    prev = existing.get(fp)
                    # Stat pre-filter: skip read+hash when mtime+size unchanged.
                    if prev is not None and prev[1] is not None and prev[2] is not None and prev[1] == st.st_mtime and prev[2] == st.st_size:
                        skipped += 1
                        continue
                    try:
                        # Hash RAW bytes (errors="replace" collapses byte sequences 0xff/0xfe
                        # to the same U+FFFD, hiding content changes). Decode separately for AST.
                        with open(fp, "rb") as f:
                            raw = f.read()
                    except OSError:
                        errors += 1
                        continue
                    sha = hashlib.sha256(raw).hexdigest()
                    if prev is not None and prev[0] == sha:
                        # Content identical despite stat change: refresh stat, skip re-parse.
                        conn.execute("UPDATE files SET mtime=?, size=? WHERE path=?", (st.st_mtime, st.st_size, fp))
                        skipped += 1
                        continue
                    src = raw.decode("utf-8", errors="replace")
                    # Drop stale rows BEFORE parse so a SyntaxError cannot leave ghost symbols.
                    conn.execute("DELETE FROM symbols WHERE file_path = ?", (fp,))
                    conn.execute("DELETE FROM call_edges WHERE caller_file = ?", (fp,))
                    conn.execute("DELETE FROM files WHERE path = ?", (fp,))
                    if ext == ".py":
                        try:
                            tree = ast.parse(src, filename=fp)
                        except SyntaxError:
                            errors += 1
                            continue
                        syms, edges = self._parse_tree(fp, tree)
                    else:
                        syms, edges = _parse_nonpython_source(fp, src, ext)
                    conn.executemany(
                        """
                        INSERT INTO symbols (file_path, name, qualname, kind, start_line, end_line, signature, docstring)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        syms,
                    )
                    conn.executemany(
                        "INSERT INTO call_edges (caller_file, caller_symbol, callee_name, lineno) VALUES (?, ?, ?, ?)",
                        edges,
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO files (path, sha256, lines, indexed_at, mtime, size) VALUES (?, ?, ?, ?, ?, ?)",
                        (fp, sha, len(src.splitlines()), now, st.st_mtime, st.st_size),
                    )
                    indexed += 1
                    symbols_added += len(syms)
                    edges_added += len(edges)
            # Prune deleted/renamed files under abs_root so stale ghost symbols never linger
            prefix = abs_root.rstrip(os.sep) + os.sep
            pruned_files = 0
            for old_path in list(existing.keys()):
                if (old_path.startswith(prefix) or old_path == abs_root) and old_path not in seen_on_disk:
                    conn.execute("DELETE FROM symbols WHERE file_path = ?", (old_path,))
                    conn.execute("DELETE FROM call_edges WHERE caller_file = ?", (old_path,))
                    conn.execute("DELETE FROM files WHERE path = ?", (old_path,))
                    pruned_files += 1
            conn.commit()
            tot_syms = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            tot_edges = conn.execute("SELECT COUNT(*) FROM call_edges").fetchone()[0]
        finally:
            conn.close()

        return {
            "root": abs_root,
            "files_indexed": indexed,
            "files_unchanged_skipped": skipped,
            "files_pruned": pruned_files,
            "errors": errors,
            "symbols_added": symbols_added,
            "edges_added": edges_added,
            "total_symbols": tot_syms,
            "total_edges": tot_edges,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }

    def _parse_tree(self, fp: str, tree: ast.AST) -> tuple[list[tuple], list[tuple]]:
        syms: list[tuple] = []
        edges: list[tuple] = []

        def visit_body(body: list[ast.stmt], prefix: str = "") -> None:
            for node in body:
                if isinstance(node, ast.ClassDef):
                    qn = f"{prefix}.{node.name}" if prefix else node.name
                    doc = (ast.get_docstring(node) or "")[:240]
                    syms.append((fp, node.name, qn, "class", node.lineno, getattr(node, "end_lineno", node.lineno), f"class {node.name}", doc))
                    visit_body(node.body, qn)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qn = f"{prefix}.{node.name}" if prefix else node.name
                    sig = f"{'async ' if isinstance(node, ast.AsyncFunctionDef) else ''}def {node.name}{_format_args(node.args)}"
                    doc = (ast.get_docstring(node) or "")[:240]
                    syms.append((fp, node.name, qn, "method" if prefix else "function", node.lineno, getattr(node, "end_lineno", node.lineno), sig, doc))
                    # Record calls belonging to this function, and recurse into nested defs
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            visit_body([sub], qn)
                        else:
                            for desc in ast.walk(sub):
                                if isinstance(desc, ast.Call):
                                    callee = _extract_callee(desc)
                                    if callee:
                                        edges.append((fp, qn, callee, getattr(desc, "lineno", node.lineno)))
                else:
                    # Module-level calls (e.g. top-level scripts / entrypoints)
                    if not prefix:
                        for desc in ast.walk(node):
                            if isinstance(desc, ast.Call):
                                callee = _extract_callee(desc)
                                if callee:
                                    edges.append((fp, "<module>", callee, getattr(desc, "lineno", getattr(node, "lineno", 1))))

        visit_body(getattr(tree, "body", []))
        return syms, edges

    def find_symbol(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """BM25 symbol search returning exact file:start-end line slices."""
        q = query.strip()
        if not q:
            return []
        fts_q = safe_fts_query(q, mode="OR", max_terms=5) or q
        conn = self._read_conn()
        with self._ro_lock:
          try:
            try:
                rows = conn.execute(
                    """
                    SELECT s.file_path, s.name, s.qualname, s.kind, s.start_line, s.end_line, s.signature, s.docstring
                    FROM symbols_fts f
                    JOIN symbols s ON s.id = f.rowid
                    WHERE symbols_fts MATCH ?
                    ORDER BY bm25(symbols_fts), s.name ASC
                    LIMIT ?
                    """,
                    (fts_q, max(1, min(100, int(limit)))),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if not rows:
                esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                like = f"%{esc}%"
                rows = conn.execute(
                    """
                    SELECT file_path, name, qualname, kind, start_line, end_line, signature, docstring
                    FROM symbols
                    WHERE name LIKE ? ESCAPE '\\' OR qualname LIKE ? ESCAPE '\\' OR signature LIKE ? ESCAPE '\\' OR docstring LIKE ? ESCAPE '\\' 
                    ORDER BY name ASC LIMIT ?
                    """,
                    (like, like, like, like, max(1, min(100, int(limit)))),
                ).fetchall()
            return [dict(r) for r in rows]
          finally:
            pass  # cached read-only connection stays open

    def trace_callers(self, symbol_name: str, max_hops: int = 2, limit: int = 25) -> list[dict[str, Any]]:
        """Multi-hop SQLite Recursive CTE upstream caller graph for impact analysis."""
        conn = self._read_conn()
        with self._ro_lock:
          rows = conn.execute(
                """
                WITH RECURSIVE callers(caller_file, caller_symbol, callee_name, lineno, hop) AS (
                    SELECT caller_file, caller_symbol, callee_name, lineno, 1
                    FROM call_edges
                    WHERE callee_name IN (?, ?)
                    UNION
                    SELECT e.caller_file, e.caller_symbol, e.callee_name, e.lineno, c.hop + 1
                    FROM call_edges e
                    JOIN callers c ON (
                        e.callee_name = c.caller_symbol
                        OR (instr(c.caller_symbol, '.') > 0 AND e.callee_name = substr(c.caller_symbol, instr(c.caller_symbol, '.') + 1))
                    )
                    WHERE c.hop < ?
                )
                SELECT DISTINCT caller_file, caller_symbol, callee_name, lineno, hop
                FROM callers
                ORDER BY hop ASC, caller_file ASC, lineno ASC
                LIMIT ?
                """,
                (symbol_name.strip(), symbol_name.strip().rsplit(".", 1)[-1], max(1, min(4, int(max_hops))), max(1, min(100, int(limit)))),
            ).fetchall()
        return [dict(r) for r in rows]

    def file_outline(self, file_path: str) -> list[dict[str, Any]]:
        ap = os.path.abspath(os.path.expanduser(file_path))
        conn = self._read_conn()
        with self._ro_lock:
            rows = conn.execute(
                "SELECT qualname, kind, start_line, end_line, signature FROM symbols WHERE file_path = ? ORDER BY start_line ASC",
                (ap,),
            ).fetchall()
        return [dict(r) for r in rows]

    def _load_call_adj(self) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, str]]:
        """Build forward/reverse symbol call adjacency maps and symbol->file index (<15ms)."""
        conn = self._read_conn()
        with self._ro_lock:
            sym_rows = conn.execute("SELECT name, qualname, file_path FROM symbols").fetchall()
            edge_rows = conn.execute("SELECT caller_file, caller_symbol, callee_name FROM call_edges").fetchall()
        defined: dict[str, str] = {}
        short_to_full: dict[str, str] = {}
        for r in sym_rows:
            qn = str(r["qualname"])
            nm = str(r["name"])
            fp = str(r["file_path"])
            defined[qn] = fp
            short_to_full.setdefault(nm, qn)
        fwd: dict[str, set[str]] = {}
        rev: dict[str, set[str]] = {}
        for r in edge_rows:
            caller = str(r["caller_symbol"])
            raw_callee = str(r["callee_name"])
            callee = raw_callee if raw_callee in defined else short_to_full.get(raw_callee, "")
            if not callee or callee == caller:
                continue
            fwd.setdefault(caller, set()).add(callee)
            rev.setdefault(callee, set()).add(caller)
        return fwd, rev, defined

    def graph_analytics(self, *, top_n: int = 12) -> dict[str, Any]:
        """Compute architectural hotspots (PageRank + in-degree) and Tarjan SCC call cycles (<20ms)."""
        t0 = time.monotonic()
        fwd, rev, defined = self._load_call_adj()
        nodes = sorted(set(defined.keys()) | set(fwd.keys()) | set(rev.keys()))
        n = len(nodes)
        if n == 0:
            return {"ok": True, "nodes": 0, "edges": 0, "hotspots": [], "call_cycles": [], "elapsed_ms": 0.0}

        # Power-iteration PageRank (zero 600ms networkx cold-import cost)
        alpha = 0.85
        pr = {u: 1.0 / n for u in nodes}
        for _ in range(35):
            nxt = {u: (1.0 - alpha) / n for u in nodes}
            dangling = sum(pr[u] for u in nodes if not fwd.get(u))
            for u in nodes:
                outs = fwd.get(u)
                if outs:
                    share = alpha * pr[u] / len(outs)
                    for v in outs:
                        if v in nxt:
                            nxt[v] += share
            if dangling:
                add = alpha * dangling / n
                for u in nodes:
                    nxt[u] += add
            pr = nxt

        defined_nodes = [u for u in nodes if u in defined]
        hotspots = [
            {
                "symbol": u,
                "file": defined.get(u, ""),
                "pagerank": round(pr[u], 6),
                "in_degree": len(rev.get(u, ())),
                "out_degree": len(fwd.get(u, ())),
            }
            for u in sorted(defined_nodes, key=lambda x: (pr[x], len(rev.get(x, ()))), reverse=True)[: max(1, int(top_n))]
        ]

        # Iterative Tarjan SCC to detect genuine recursive/mutual call cycles
        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        cycles: list[list[str]] = []

        for start in nodes:
            if start in indices:
                continue
            call_st: list[tuple[str, list[str], int]] = [(start, sorted(fwd.get(start, ())), 0)]
            indices[start] = lowlink[start] = index_counter
            index_counter += 1
            stack.append(start)
            on_stack.add(start)
            while call_st:
                v, nbrs, idx = call_st[-1]
                if idx < len(nbrs):
                    call_st[-1] = (v, nbrs, idx + 1)
                    w = nbrs[idx]
                    if w not in indices:
                        indices[w] = lowlink[w] = index_counter
                        index_counter += 1
                        stack.append(w)
                        on_stack.add(w)
                        call_st.append((w, sorted(fwd.get(w, ())), 0))
                    elif w in on_stack:
                        lowlink[v] = min(lowlink[v], indices[w])
                else:
                    call_st.pop()
                    if call_st:
                        parent = call_st[-1][0]
                        lowlink[parent] = min(lowlink[parent], lowlink[v])
                    if lowlink[v] == indices[v]:
                        comp: list[str] = []
                        while True:
                            w = stack.pop()
                            on_stack.remove(w)
                            comp.append(w)
                            if w == v:
                                break
                        if len(comp) >= 2:
                            cycles.append(sorted(comp)[:12])

        return {
            "ok": True,
            "nodes": n,
            "edges": sum(len(v) for v in fwd.values()),
            "hotspots": hotspots,
            "call_cycles": cycles[:15],
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }

    def blast_radius(self, symbol_name: str, *, max_hops: int = 4, limit: int = 60) -> dict[str, Any]:
        """Transitive upstream impact analysis: every symbol & file affected if `symbol_name` changes."""
        from collections import deque

        target = (symbol_name or "").strip()
        if not target:
            return {"ok": False, "error": "empty_symbol", "impacted_symbols": [], "impacted_files": []}
        _, rev, defined = self._load_call_adj()
        seeds = [s for s in set(defined.keys()) | set(rev.keys()) if s == target or s.rsplit(".", 1)[-1] == target]
        if not seeds:
            return {"ok": True, "symbol": target, "impacted_symbols": [], "impacted_files": [], "hop_counts": {}}
        visited: dict[str, int] = {s: 0 for s in seeds}
        q: deque[tuple[str, int]] = deque((s, 0) for s in seeds)
        hops_cap = max(1, min(8, int(max_hops)))
        while q:
            cur, d = q.popleft()
            if d >= hops_cap:
                continue
            for caller in sorted(rev.get(cur, ())):
                if caller not in visited:
                    visited[caller] = d + 1
                    q.append((caller, d + 1))
        impacted = [
            {"symbol": s, "hop": h, "file": defined.get(s, "")}
            for s, h in sorted(visited.items(), key=lambda kv: (kv[1], kv[0]))
            if h > 0
        ][: max(1, int(limit))]
        files = sorted({x["file"] for x in impacted if x["file"]})
        hop_counts: dict[str, int] = {}
        for x in impacted:
            k = str(x["hop"])
            hop_counts[k] = hop_counts.get(k, 0) + 1
        return {
            "ok": True,
            "symbol": target,
            "impacted_count": len(impacted),
            "impacted_files_count": len(files),
            "hop_counts": hop_counts,
            "impacted_symbols": impacted,
            "impacted_files": files,
        }

    def call_path(self, src_symbol: str, dst_symbol: str, *, max_hops: int = 8) -> dict[str, Any]:
        """Shortest directed call path from `src_symbol` to `dst_symbol` via BFS."""
        from collections import deque

        src = (src_symbol or "").strip()
        dst = (dst_symbol or "").strip()
        if not src or not dst:
            return {"ok": False, "found": False, "path": [], "error": "empty_symbol"}
        fwd, _, defined = self._load_call_adj()
        all_nodes = set(defined.keys()) | set(fwd.keys())
        starts = [s for s in all_nodes if s == src or s.rsplit(".", 1)[-1] == src]
        goals = {s for s in all_nodes if s == dst or s.rsplit(".", 1)[-1] == dst}
        if not starts or not goals:
            return {"ok": True, "found": False, "path": []}
        q: deque[list[str]] = deque([s] for s in starts)
        seen: set[str] = set(starts)
        cap = max(1, min(12, int(max_hops)))
        while q:
            path = q.popleft()
            cur = path[-1]
            if cur in goals and len(path) >= 1:
                return {"ok": True, "found": True, "hops": len(path) - 1, "path": path}
            if len(path) - 1 >= cap:
                continue
            for nxt in sorted(fwd.get(cur, ())):
                if nxt not in seen:
                    seen.add(nxt)
                    q.append(path + [nxt])
        return {"ok": True, "found": False, "path": []}
