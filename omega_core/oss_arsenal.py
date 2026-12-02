"""OMEGA APEX v10.0 Open-Source Capability Arsenal (`omega_core/oss_arsenal.py`).

Fuses newly-installed OSS Python engines (`sympy`, `networkx`, `python-docx`, `openpyxl`)
with existing native binaries (`tokei`, `pypdf`, `trafilatura`) into zero-token local tools:
- `doc_read`: Universal document & spreadsheet reader (.pdf, .docx, .xlsx, .html, .csv, .json, .md)
- `solve_math`: Exact symbolic math, calculus, and equation solver (`sympy`)
- `code_metrics`: `tokei` LOC analytics + `networkx` PageRank & circular-import detector
- `ast_search`: True Python AST structural code search (zero regex fragility)
"""
from __future__ import annotations

import ast
import csv
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from omega_core.errors import swallow as _omega_swallow


def doc_read(file_path: str, *, max_chars: int = 24000, max_rows: int = 200) -> dict[str, Any]:
    """Read .pdf, .docx, .xlsx, .html, .csv, .json, .md, or text into clean LLM-ready output."""
    t0 = time.perf_counter()
    p = Path(os.path.expanduser(file_path)).resolve()
    if not p.is_file():
        return {"ok": False, "error": f"file_not_found:{p}"}
    ext = p.suffix.lower()
    text = ""
    meta: dict[str, Any] = {"file": str(p), "ext": ext, "bytes": p.stat().st_size}

    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(str(p))
            meta["pages"] = len(reader.pages)
            pages = [f"## Page {i}\n{(pg.extract_text() or '').strip()}" for i, pg in enumerate(reader.pages, 1)]
            text = "\n\n".join(pages)
        elif ext == ".docx":
            import docx
            d = docx.Document(str(p))
            parts = [para.text.strip() for para in d.paragraphs if para.text.strip()]
            for ti, tbl in enumerate(d.tables, 1):
                rows = [" | ".join(c.text.strip().replace("\n", " ") for c in r.cells) for r in tbl.rows[:max_rows]]
                if rows:
                    parts.append(f"### Table {ti}\n" + "\n".join(rows))
            meta["paragraphs"] = len(d.paragraphs)
            meta["tables"] = len(d.tables)
            text = "\n\n".join(parts)
        elif ext in (".xlsx", ".xlsm"):
            import openpyxl
            wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
            sheets_out = []
            for name in wb.sheetnames:
                ws = wb[name]
                rows = []
                for idx, row in enumerate(ws.iter_rows(values_only=True)):
                    if idx >= max_rows:
                        break
                    vals = ["" if v is None else str(v) for v in row]
                    if any(vals):
                        rows.append(" | ".join(vals))
                if rows:
                    sheets_out.append(f"## Sheet: {name}\n" + "\n".join(rows))
            meta["sheets"] = wb.sheetnames
            wb.close()
            text = "\n\n".join(sheets_out)
        elif ext in (".html", ".htm"):
            raw = p.read_text(encoding="utf-8", errors="ignore")
            try:
                import trafilatura
                text = trafilatura.extract(raw) or ""
            except Exception as _exc:
                _omega_swallow("oss_arsenal", _exc)
            if not text:
                from bs4 import BeautifulSoup
                text = BeautifulSoup(raw, "lxml").get_text("\n", strip=True)
        elif ext in (".csv", ".tsv"):
            delim = "\t" if ext == ".tsv" else ","
            rows = []
            with open(p, "r", encoding="utf-8", errors="ignore", newline="") as f:
                for idx, row in enumerate(csv.reader(f, delimiter=delim)):
                    if idx >= max_rows:
                        break
                    rows.append(" | ".join(row))
            meta["rows_shown"] = len(rows)
            text = "\n".join(rows)
        else:
            text = p.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", **meta}

    truncated = len(text) > max_chars
    return {
        "ok": True,
        **meta,
        "chars": len(text),
        "truncated": truncated,
        "content": text[:max_chars],
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def solve_math(
    expr: str,
    *,
    solve_for: str | None = None,
    diff_var: str | None = None,
    integrate_var: str | None = None,
) -> dict[str, Any]:
    """Exact symbolic math, calculus, and equation solver via SymPy."""
    t0 = time.perf_counter()
    try:
        import sympy as sp
        from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application

        trans = standard_transformations + (implicit_multiplication_application,)
        raw = (expr or "").strip()
        if not raw:
            return {"ok": False, "error": "empty_expression"}

        if "=" in raw and "==" not in raw:
            lhs_s, rhs_s = raw.split("=", 1)
            parsed = sp.Eq(parse_expr(lhs_s, transformations=trans), parse_expr(rhs_s, transformations=trans))
        else:
            parsed = parse_expr(raw, transformations=trans)

        out: dict[str, Any] = {"ok": True, "input": raw, "parsed": str(parsed)}
        if solve_for:
            sym = sp.Symbol(solve_for)
            sols = sp.solve(parsed, sym)
            out["operation"] = f"solve({solve_for})"
            out["exact"] = [str(s) for s in sols]
            out["numeric"] = [str(s.evalf(10)) if hasattr(s, "evalf") else str(s) for s in sols]
        elif diff_var:
            sym = sp.Symbol(diff_var)
            res = sp.diff(parsed, sym)
            out["operation"] = f"diff({diff_var})"
            out["exact"] = str(sp.simplify(res))
        elif integrate_var:
            sym = sp.Symbol(integrate_var)
            res = sp.integrate(parsed, sym)
            out["operation"] = f"integrate({integrate_var})"
            out["exact"] = str(sp.simplify(res))
        else:
            simp = sp.simplify(parsed)
            out["operation"] = "simplify"
            out["exact"] = str(simp)
            if not simp.free_symbols:
                out["numeric"] = str(simp.evalf(12))
        out["ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        return out
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "ms": round((time.perf_counter() - t0) * 1000.0, 1)}


def code_metrics(root_dir: str = ".") -> dict[str, Any]:
    """Fuse `tokei` LOC breakdown with `networkx` Python import-graph PageRank & cycle detection."""
    t0 = time.perf_counter()
    root = Path(os.path.expanduser(root_dir)).resolve()
    if not root.exists():
        return {"ok": False, "error": f"path_not_found:{root}"}

    # 1. Tokei summary (if installed)
    tokei_summary: dict[str, Any] = {}
    if shutil.which("tokei"):
        try:
            r = subprocess.run(["tokei", "--output", "json", str(root)], capture_output=True, text=True, timeout=15)
            if r.returncode == 0 and r.stdout.strip():
                raw = json.loads(r.stdout)
                for lang, info in raw.items():
                    if lang == "Total" or not isinstance(info, dict):
                        continue
                    code = int(info.get("code", 0))
                    if code > 0:
                        tokei_summary[lang] = {
                            "files": len(info.get("reports") or []),
                            "code": code,
                            "comments": int(info.get("comments", 0)),
                        }
        except Exception as _exc:
            _omega_swallow("oss_arsenal_tokei", _exc)

    # 2. NetworkX Python import graph (PageRank + circular dependencies)
    import networkx as nx

    g = nx.DiGraph()
    skip_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__", ".ruff_cache"}
    py_files: dict[str, Path] = {}
    for dp, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fn in files:
            if fn.endswith(".py"):
                fp = Path(dp) / fn
                rel = fp.relative_to(root).with_suffix("")
                mod = ".".join(rel.parts[:-1] if rel.name == "__init__" else rel.parts)
                if mod:
                    py_files[mod] = fp
                    g.add_node(mod)

    for mod, fp in py_files.items():
        try:
            tree = ast.parse(fp.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        pkg = mod.rsplit(".", 1)[0] if "." in mod else ""
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0 and pkg:
                    base_parts = pkg.split(".")[: max(0, len(pkg.split(".")) - (node.level - 1))]
                    base = ".".join(base_parts)
                    if node.module:
                        targets.append(f"{base}.{node.module}" if base else node.module)
                    else:
                        for a in node.names:
                            targets.append(f"{base}.{a.name}" if base else a.name)
                elif node.module:
                    targets.append(node.module)
            for t in targets:
                if t in py_files and t != mod:
                    g.add_edge(mod, t)

    top_central: list[dict[str, Any]] = []
    cycles: list[list[str]] = []
    if g.number_of_nodes() > 0:
        from networkx.algorithms.link_analysis.pagerank_alg import _pagerank_python
        pr = _pagerank_python(g) if g.number_of_edges() > 0 else {n: 1.0 / g.number_of_nodes() for n in g.nodes()}
        top_central = [
            {"module": m, "pagerank": round(sc, 4), "in_deg": g.in_degree(m), "out_deg": g.out_degree(m)}
            for m, sc in sorted(pr.items(), key=lambda kv: kv[1], reverse=True)[:10]
        ]
        # Cap cycle enumeration so dense graphs never stall
        for idx, cyc in enumerate(nx.simple_cycles(g)):
            cycles.append(cyc)
            if idx >= 9:
                break

    return {
        "ok": True,
        "root": str(root),
        "languages": tokei_summary,
        "python_graph": {
            "modules": g.number_of_nodes(),
            "edges": g.number_of_edges(),
            "top_central": top_central,
            "circular_imports": cycles,
        },
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def ast_search(kind: str, root_dir: str = ".", *, name_rx: str = "", limit: int = 40) -> dict[str, Any]:
    """True Python AST structural search (`func|async_func|class|try_except|subprocess|sql|call`)."""
    t0 = time.perf_counter()
    root = Path(os.path.expanduser(root_dir)).resolve()
    if not root.exists():
        return {"ok": False, "error": f"path_not_found:{root}"}
    rx = re.compile(name_rx, re.IGNORECASE) if name_rx else None
    skip_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__"}
    hits: list[dict[str, Any]] = []

    files = [root] if root.is_file() else []
    if root.is_dir():
        for dp, dirs, fns in os.walk(root):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for fn in sorted(fns):
                if fn.endswith(".py"):
                    files.append(Path(dp) / fn)

    k = (kind or "func").strip().lower()
    for fp in files:
        if len(hits) >= limit:
            break
        try:
            tree = ast.parse(fp.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        rel = str(fp.relative_to(root)) if root.is_dir() else fp.name
        for node in ast.walk(tree):
            if len(hits) >= limit:
                break
            label = None
            if k == "func" and isinstance(node, ast.FunctionDef):
                label = node.name
            elif k == "async_func" and isinstance(node, ast.AsyncFunctionDef):
                label = node.name
            elif k == "class" and isinstance(node, ast.ClassDef):
                label = node.name
            elif k == "try_except" and isinstance(node, ast.ExceptHandler):
                label = ast.unparse(node.type) if node.type else "bare_except"
            elif k in ("call", "subprocess", "sql") and isinstance(node, ast.Call):
                cname = ast.unparse(node.func)
                if k == "call":
                    label = cname
                elif k == "subprocess" and "subprocess" in cname:
                    label = cname
                elif k == "sql" and cname.endswith(".execute"):
                    label = cname
            if label is not None and (rx is None or rx.search(label)):
                hits.append({"file": rel, "line": getattr(node, "lineno", 0), "kind": k, "match": label})

    return {
        "ok": True,
        "kind": k,
        "count": len(hits),
        "hits": hits,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
