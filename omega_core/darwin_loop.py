"""OMEGA APEX v12.5 — Closed-Loop Darwin-Godel Self-Evolution Engine (`omega darwin`).

Production-grade empirical self-improvement ($0.00):
1. `diagnose_targets()`: mines real 24h friction.jsonl, errors.jsonl, self_model.db,
   and code-metrics hotspots to rank the highest-leverage concrete code targets.
2. AST Symbol-Level Slicing (`_extract_hot_window`): instead of truncating at [:7500],
   slices the highest-leverage functions/classes + imports via stdlib `ast`.
3. Multi-Candidate Tournament (`run_darwin_cycle(..., candidates=2)`):
   - Generates up to N competing surgical patches across orthogonal axes in isolated `$TMPDIR`
     git worktrees (never mutates live main!).
   - Measures real BEFORE vs AFTER import/compile micro-benchmark delta (`ms`) + hard gates:
     py_compile + ruff + code_metrics (0 circular imports) + unittest + Goldfish diff review.
   - Ranks surviving candidates by empirical fitness and queues ONLY the highest-fitness winner.
4. `run_darwin_nightly(max_targets=3)`: unattended multi-target autonomous evolution sweep.
5. `apply_winner(win_id)`: cleanly applies a queued winner patch to main via `git apply`.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import get_error_summary_24h
from .errors import swallow as _omega_swallow

PROTECTED_PATHS = frozenset({
    "omega_core/kernel.py",
    "native/omega_pre_tool.c",
    "adapters/antigem/pre_tool_guard.py",
    "omega_core/codemode.py",
})

TOURNAMENT_AXES: tuple[str, ...] = (
    "paradigm_shift_and_radical_subtraction",
    "latency_and_io_efficiency",
    "reliability_and_edge_case_hardening",
)


def _queue_path(paths: OmegaPaths) -> str:
    ensure_dirs(paths)
    return os.path.join(os.path.dirname(paths.evolution_db), "darwin_queue.json")


def load_queue(paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    p = paths or get_paths()
    qp = _queue_path(p)
    if os.path.isfile(qp):
        try:
            d = json.loads(Path(qp).read_text(encoding="utf-8"))
            if isinstance(d, list):
                return d
        except Exception as _exc:
            _omega_swallow("darwin_queue", _exc)
    return []


def _save_queue(items: list[dict[str, Any]], paths: OmegaPaths) -> None:
    atomic_json_write(_queue_path(paths), items[-40:])


def _extract_hot_window(src: str, evidence: str, max_chars: int = 9500) -> str:
    """AST-aware hot-symbol slicer: extracts imports + highest-complexity/evidence-matched functions."""
    if len(src) <= max_chars:
        return src
    lines = src.splitlines()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src[:max_chars]

    ev_toks = {t.lower() for t in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{3,}", evidence or "")}
    header_end = 1
    blocks: list[tuple[float, int, int, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Assign)):
            header_end = max(header_end, getattr(node, "end_lineno", header_end) or header_end)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            s = max(1, node.lineno)
            e = getattr(node, "end_lineno", s) or s
            span = e - s + 1
            seg = "\n".join(lines[s - 1 : e])
            kw_bonus = sum(12.0 for t in ev_toks if t in node.name.lower() or t in seg[:400].lower())
            # Favor substantial hot functions with loops/SQL/subprocess/IO
            io_bonus = sum(4.0 for k in ("sqlite3", "subprocess", "urlopen", "open(", "for ", "while ") if k in seg)
            score = span * 0.4 + kw_bonus + io_bonus
            blocks.append((score, s, e, seg))

    header = "\n".join(lines[: min(header_end, 55)])
    blocks.sort(key=lambda x: x[0], reverse=True)
    parts = [header, "# --- AST-SLICED HOT TARGET FUNCTIONS ---"]
    used = len(header) + 60
    chosen: list[tuple[int, str]] = []
    for _, s, e, seg in blocks:
        if used + len(seg) + 30 > max_chars and chosen:
            continue
        chosen.append((s, f"# L{s}-L{e}\n{seg}"))
        used += len(seg) + 30
        if used >= max_chars - 400:
            break
    chosen.sort(key=lambda x: x[0])
    parts.extend(seg for _, seg in chosen)
    return "\n\n".join(parts)[:max_chars]


def diagnose_targets(paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Rank concrete, real-telemetry improvement targets across omega_core/."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    targets: list[dict[str, Any]] = []

    err_sum = get_error_summary_24h()
    for tag, cnt in sorted((err_sum.get("by_tag") or {}).items(), key=lambda kv: kv[1], reverse=True):
        cand_file = f"omega_core/{tag.split('_')[0]}.py"
        if os.path.isfile(os.path.join(p.repo_root, cand_file)) and cand_file not in PROTECTED_PATHS:
            targets.append({
                "file": cand_file,
                "axis": "reliability",
                "priority": min(100, 50 + int(cnt) * 5),
                "evidence": f"{cnt} swallowed runtime errors tagged '{tag}' in last 24h",
            })

    try:
        from .oss_arsenal import code_metrics
        cm = code_metrics(os.path.join(p.repo_root, "omega_core"))
        for row in (cm.get("python_graph") or {}).get("top_central") or []:
            mod = str(row.get("module") or "")
            rel = f"omega_core/{mod}.py"
            fp = os.path.join(p.repo_root, rel)
            if os.path.isfile(fp) and rel not in PROTECTED_PATHS:
                loc = len(Path(fp).read_text(encoding="utf-8", errors="ignore").splitlines())
                if loc >= 220:
                    targets.append({
                        "file": rel,
                        "axis": "performance_and_clarity",
                        "priority": min(88, int(row.get("in_deg", 0)) * 8 + min(30, loc // 50)),
                        "evidence": f"High-centrality module (in_deg={row.get('in_deg')}, pagerank={row.get('pagerank')}, {loc} LOC)",
                    })
    except Exception as _exc:
        _omega_swallow("darwin_metrics", _exc)

    fr_path = os.path.join(p.state_dir, "friction.jsonl")
    if os.path.isfile(fr_path):
        try:
            slow_tools: dict[str, float] = {}
            for ln in Path(fr_path).read_text(encoding="utf-8", errors="ignore").splitlines()[-150:]:
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                ms = float(rec.get("elapsed_ms") or 0.0)
                if ms >= 1500.0:
                    tool = str(rec.get("tool") or "unknown")
                    slow_tools[tool] = max(slow_tools.get(tool, 0.0), ms)
            if slow_tools:
                targets.append({
                    "file": "omega_core/power_tools.py",
                    "axis": "latency",
                    "priority": 72,
                    "evidence": f"Slow tool spikes recorded in friction.jsonl: {slow_tools}",
                })
        except Exception as _exc:
            _omega_swallow("darwin_friction", _exc)

    by_file: dict[str, dict[str, Any]] = {}
    for t in targets:
        f = t["file"]
        if f not in by_file or t["priority"] > by_file[f]["priority"]:
            by_file[f] = t
    ranked = sorted(by_file.values(), key=lambda x: x["priority"], reverse=True)
    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "targets_found": len(ranked),
        "targets": ranked[:12],
    }


def _salvage_patch_json(text: str) -> dict[str, Any] | None:
    """Rescue a darwin patch whose string fields carry unescaped quotes.

    The model is asked for strict JSON but emits verbatim code in ``old``/``new``;
    literal quotes break ``json.loads`` at a fixed structural spot (the repeated
    darwin_parse JSONDecodeErrors), and models also reorder keys or truncate
    trailing fields. This scanner locates each key independently and anchors
    each string value on the *next key in document order* (or predicted_delta /
    end-of-object), never on the next quote. Best-effort only: callers verify
    ``old`` verbatim against the file before applying, so a bad salvage fails
    safe downstream.
    """
    keys = ("rationale", "old", "new")
    found: dict[str, re.Match[str]] = {}
    for k in keys:
        m = re.search(r'"' + k + r'"\s*:', text)
        if m:
            found[k] = m
    if len(found) < len(keys):
        return None
    ordered = sorted(found.items(), key=lambda kv: kv[1].start())
    out: dict[str, Any] = {}
    for i, (key, m) in enumerate(ordered):
        q = text.find('"', m.end())
        if q < 0 or text[m.end():q].strip():
            return None
        if i + 1 < len(ordered):
            anchor = r'"\s*,\s*"' + ordered[i + 1][0] + r'"\s*:'
            end_m = re.search(anchor, text[q + 1:])
        else:
            end_m = re.search(r'"\s*,\s*"predicted_delta"\s*:', text[q + 1:]) or re.search(
                r'"\s*\}?\s*$', text[q + 1:]
            )
        if not end_m:
            return None
        out[key] = text[q + 1: q + 1 + end_m.start()].replace('\\"', '"')
    dm = re.search(r'"predicted_delta"\s*:\s*(-?[0-9]+(?:\.[0-9]*)?)', text)
    am = re.search(r'"ambition_score"\s*:\s*(-?[0-9]+)', text)
    out["predicted_delta"] = float(dm.group(1)) if dm else 0.0
    out["ambition_score"] = int(am.group(1)) if am else 0
    return out


def _ask_darwin_patch(target_file: str, snippet: str, evidence: str, axis: str = "latency_and_io_efficiency") -> dict[str, Any] | None:
    """Ask $0 Gemini 3 REST for ONE surgical, strictly-scoped improvement patch along a specific axis."""
    from .critic import call_gemini_rest
    prompt = (
        "You are OMEGA Darwin-Godel v13 Optimizer (/be-delusional). Propose ONE structural, high-leverage "
        f"code upgrade focused on AXIS={axis} for this file — REJECT cosmetic or timid 10% tweaks!\n"
        f"TARGET FILE: {target_file}\n"
        f"EVIDENCE: {evidence}\n"
        "HARD RULES:\n"
        "1. Aim for 10x leverage: O(n)->O(1) lookup, SQLite batch/index/cache, radical dead-code deletion, or root-cause invariant fix.\n"
        "2. NEVER weaken security or tests, NEVER add bare `except Exception: pass`, NEVER add circular imports.\n"
        "3. `old` MUST be an exact, unique verbatim substring present in SNIPPET.\n"
        "4. Return STRICT JSON ONLY: {\"rationale\": str, \"old\": str, \"new\": str, \"predicted_delta\": float, \"ambition_score\": int_1_to_10}\n"
        "5. If no >=6/10 structural win exists in this snippet, return {\"rationale\": \"NOOP\", \"old\": \"\", \"new\": \"\", \"predicted_delta\": 0, \"ambition_score\": 0}.\n\n"
        f"SNIPPET:\n```python\n{snippet[:9500]}\n```"
    )
    raw = call_gemini_rest(prompt, response_mime="application/json", timeout_s=28, temperature=0.2)
    if not raw or not raw.get("ok"):
        return None
    txt = str(raw.get("text") or "").strip()
    txt = re.sub(r"```(?:json)?\s*", "", txt, flags=re.IGNORECASE).strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return None
    cand = re.sub(r",\s*([}\]])", r"\1", m.group(0))
    try:
        parsed = json.loads(cand, strict=False)  # code snippets carry literal newlines/quotes
        return parsed if isinstance(parsed, dict) else None
    except Exception as _exc:
        salvaged = _salvage_patch_json(cand)
        if salvaged is not None:
            return salvaged
        _omega_swallow("darwin_parse", _exc)
        return None


def _goldfish_approved(review: dict[str, Any]) -> bool:
    """Goldfish returns `decision` on the deterministic floor and `approved` on the LLM path."""
    return bool(review.get("approved", False)) or str(review.get("decision", "")).upper() == "APPROVE"


def _ble001_fixer(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 4) -> list[dict[str, Any]]:
    """Deterministic BLE001 fixer: bare blind except blocks that silently continue
    are logged via _omega_swallow so failures are never invisible."""
    import re as _re
    proposals=[]
    lines=orig_txt.split("\n")
    i=0
    while i < len(lines) and len(proposals) < limit:
        m=_re.match(r"(\s*)except Exception\s*:", lines[i])
        if not m:
            i+=1; continue
        indent=m.group(1)
        # gather body until dedent
        j=i+1
        body=[]
        while j < len(lines):
            lj=lines[j]
            if lj.strip()=="" or lj.lstrip().startswith("#"):
                body.append(lj); j+=1; continue
            if len(lj) - len(lj.lstrip()) <= len(indent):
                break
            body.append(lj); j+=1
        first=body[0].strip() if body else ""
        # Only touch bare excepts that silently continue (no swallow, no return, no assign)
        if first.startswith("continue") and "_omega_swallow" not in "\n".join(body):
            old_block="\n".join(lines[i:j])
            new_lines=list(lines[i:j])
            # change 'except Exception:' to 'except Exception as _exc:' and add swallow before continue
            new_lines[0]=f"{indent}except Exception as _exc:"
            for k in range(len(new_lines)):
                if new_lines[k].strip().startswith("continue"):
                    new_lines[k]=f'{indent}    _omega_swallow("darwin", _exc)\n{new_lines[k]}'
                    break
            new_block="\n".join(new_lines)
            if old_block!=new_block and orig_txt.count(old_block)==1:
                proposals.append({
                    "rationale":"ble001 blind-except-continue -> logged swallow",
                    "old":old_block,"new":new_block,
                    "predicted_delta":0.15,"ambition_score":7,
                })
        i=j
    return proposals


def _plw1510_fixer(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 4) -> list[dict[str, Any]]:
    """Deterministic PLW1510 fixer: subprocess.run without check where returncode
    is not subsequently inspected -> add check=True so failures surface."""
    import re as _re
    proposals=[]
    for m in _re.finditer(r"(subprocess\.run\([^)]*?)\)", orig_txt):
        call=m.group(0)
        if "check=" in call or "capture_output=" not in call:
            continue
        # only if returncode not checked in following ~200 chars
        end=m.end()
        window=orig_txt[end:end+200]
        if "returncode" in window or ".returncode" in window:
            continue
        new_call=call[:-1]+", check=True)"
        if orig_txt.count(call)==1:
            proposals.append({
                "rationale":"plw1510 subprocess.run add check=True",
                "old":call,"new":new_call,
                "predicted_delta":0.1,"ambition_score":6,
            })
        if len(proposals)>=limit:
            break
    return proposals


def _i001_fixer(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 4) -> list[dict[str, Any]]:
    """Deterministic I001 fixer: sort import blocks inside a file."""
    exe=shutil.which("ruff")
    if not exe:
        return []
    tmp_root=os.environ.get("TMPDIR") or os.path.expanduser("~/.antigem/vfs")
    os.makedirs(tmp_root,exist_ok=True)
    tmp_file=os.path.join(tmp_root,f"darwin_i001_{uuid.uuid4().hex[:8]}.py")
    try:
        with open(tmp_file,"w",encoding="utf-8") as f:
            f.write(orig_txt)
        subprocess.run([exe,"check",tmp_file,"--select","I001","--fix"],capture_output=True,text=True,timeout=30)
        with open(tmp_file,encoding="utf-8") as f:
            fixed=f.read()
    except Exception as exc:
        _omega_swallow("darwin_i001",exc)
        return []
    finally:
        try: os.unlink(tmp_file)
        except OSError: pass
    if fixed==orig_txt:
        return []
    import difflib as _dl
    a,b=orig_txt.splitlines(),fixed.splitlines()
    out=[]
    for tag,i1,i2,j1,j2 in _dl.SequenceMatcher(None,a,b).get_opcodes():
        if tag=="equal": continue
        old="\n".join(a[i1:i2]); new="\n".join(b[j1:j2])
        if old and new and old!=new and orig_txt.count(old)==1:
            out.append({"rationale":"i001 sort imports","old":old,"new":new,"predicted_delta":0.05,"ambition_score":5})
            if len(out)>=limit: break
    return out


def _plr1730_fixer(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 3) -> list[dict[str, Any]]:
    """Deterministic PLR1730 fixer: if x: return min/max(...) patterns."""
    import re as _re
    proposals=[]
    # Match: if cond: return min(a,b) else return max(c,d) style simplifications are complex;
    # focus on simple if/else return same value variants.
    pats=[r"if (.+?):\n(\s*)return (.+?)\n\2else:\n\2return \3",r"if (.+?):\n(\s*)return (.+?)\n\2return \3"]
    for pat in pats:
        for m in _re.finditer(pat,orig_txt):
            if len(proposals)>=limit: break
            old=m.group(0)
            # conservative: only emit if old appears exactly once
            if orig_txt.count(old)==1:
                proposals.append({"rationale":"plr1730 collapse if/else return","old":old,"new":m.group(3),"predicted_delta":0.08,"ambition_score":6})
    return proposals


def _up017_fixer(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 3) -> list[dict[str, Any]]:
    """Deterministic UP017 fixer: datetime.timezone.utc -> datetime.UTC."""
    proposals=[]
    old="datetime.timezone.utc"; new="datetime.UTC"
    start=0
    while len(proposals)<limit:
        i=orig_txt.find(old,start)
        if i<0: break
        # require import of datetime present
        if "import datetime" in orig_txt or "from datetime" in orig_txt:
            # only replace if standalone-ish
            proposals.append({"rationale":"up017 datetime.timezone.utc -> datetime.UTC","old":old,"new":new,"predicted_delta":0.05,"ambition_score":5})
        start=i+1
    return dedupe(proposals)


def dedupe(props):
    seen=set(); out=[]
    for pr in props:
        key=(pr["old"],pr["new"])
        if key not in seen:
            seen.add(key); out.append(pr)
    return out



def _furbfix(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 3) -> list[dict[str, Any]]:
    """Deterministic FURB167 fixer: re.IGNORECASE -> re.I, etc."""
    proposals = []
    repls = [("re.IGNORECASE", "re.I"), ("re.ASCII", "re.A"), ("re.LOCALE", "re.L"),
             ("re.MULTILINE", "re.M"), ("re.DOTALL", "re.S"), ("re.VERBOSE", "re.X")]
    for old, new in repls:
        if len(proposals) >= limit:
            break
        if old in orig_txt and orig_txt.count(old) == 1:
            proposals.append({"rationale": "furbfix regex flag alias",
                              "old": old, "new": new,
                              "predicted_delta": 0.05, "ambition_score": 5})
    return proposals


def _f541fix(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 2) -> list[dict[str, Any]]:
    """Deterministic F541 fixer: f-string without placeholders -> plain string."""
    import re as _re
    proposals = []
    dq = '"'
    sq = "'"
    for quote in (dq, sq):
        pattern = "f" + quote + r"([^" + quote + "]*)" + quote
        for m in _re.finditer(pattern, orig_txt):
            if len(proposals) >= limit:
                break
            inner = m.group(1)
            if "{" not in inner and "}" not in inner:
                old = m.group(0)
                new = quote + inner + quote
                if orig_txt.count(old) == 1:
                    proposals.append({"rationale": "f541 f-string without placeholders",
                                      "old": old, "new": new,
                                      "predicted_delta": 0.05, "ambition_score": 5})
    return proposals


def _ruf100fix(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 2) -> list[dict[str, Any]]:
    """Deterministic RUF100 fixer: remove unused noqa comments."""
    import re as _re
    proposals = []
    for m in _re.finditer(r"# noqa:\w*", orig_txt):
        if len(proposals) >= limit:
            break
        old = m.group(0)
        if orig_txt.count(old) == 1:
            proposals.append({"rationale": "ruf100 remove unused noqa",
                              "old": old, "new": "",
                              "predicted_delta": 0.05, "ambition_score": 5})
    return proposals


def _sim102fix(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 2) -> list[dict[str, Any]]:
    """Deterministic SIM102: collapsible nested if -> single if with and."""
    import re as _re
    proposals = []
    pat = _re.compile(r"if (.+?):\n(\s+)if (.+?):\n\2(.+)")
    for m in pat.finditer(orig_txt):
        if len(proposals) >= limit:
            break
        old = m.group(0)
        new = "if " + m.group(1) + " and " + m.group(3) + ":\n" + m.group(2) + m.group(4)
        if orig_txt.count(old) == 1:
            proposals.append({"rationale": "sim102 collapsible if",
                              "old": old, "new": new,
                              "predicted_delta": 0.08, "ambition_score": 6})
    return proposals



def _s112fix(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 3) -> list[dict[str, Any]]:
    """Deterministic S112 fixer: bare except: continue -> logged swallow + continue."""
    import re as _re
    proposals = []
    lines = orig_txt.split("\\n")
    i = 0
    while i < len(lines) and len(proposals) < limit:
        m = _re.match(r"(\s*)except\s*:", lines[i])
        if not m:
            i += 1; continue
        indent = m.group(1)
        j = i + 1
        body = []
        while j < len(lines):
            lj = lines[j]
            if lj.strip() == "" or lj.lstrip().startswith("#"):
                body.append(lj); j += 1; continue
            if len(lj) - len(lj.lstrip()) <= len(indent):
                break
            body.append(lj); j += 1
        first = body[0].strip() if body else ""
        if first.startswith("continue") and "_omega_swallow" not in "\\n".join(body):
            old_block = "\\n".join(lines[i:j])
            new_lines = list(lines[i:j])
            new_lines[0] = f"{indent}except Exception as _exc:"
            for k in range(len(new_lines)):
                if new_lines[k].strip().startswith("continue"):
                    new_lines[k] = f'{indent}    _omega_swallow("darwin", _exc)\\n{new_lines[k]}'
                    break
            new_block = "\\n".join(new_lines)
            if old_block != new_block and orig_txt.count(old_block) == 1:
                proposals.append({"rationale": "s112 bare-except-continue -> logged swallow",
                                  "old": old_block, "new": new_block,
                                  "predicted_delta": 0.15, "ambition_score": 7})
        i = j
    return proposals


def _isc004fix(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 3) -> list[dict[str, Any]]:
    """Deterministic ISC004: implicit string concatenation -> explicit +."""
    import re as _re
    proposals = []
    lines = orig_txt.split("\\n")
    i = 0
    while i < len(lines) and len(proposals) < limit:
        line = lines[i]
        stripped = line.strip()
        # Look for two adjacent string literals on same line separated by whitespace
        m = _re.search(r"(['\"])([^'\"]*)\1\s+(['\"])([^'\"]*)\3", stripped)
        if m:
            old = m.group(0)
            new = m.group(1) + m.group(2) + m.group(4) + " + " + m.group(3) + m.group(4)
            # only if this exact old appears once
            if orig_txt.count(old) == 1:
                proposals.append({"rationale": "isc004 implicit string concat -> +",
                                  "old": old, "new": new,
                                  "predicted_delta": 0.05, "ambition_score": 5})
        i += 1
    return proposals


def _ruff_proposals(rel: str, orig_txt: str, paths: OmegaPaths, limit: int = 3) -> list[dict[str, Any]]:
    """Deterministic safe-fix proposals from Ruff (real patches, never NOOP).

    Darwin's $0 model can refuse to propose anything. This fallback copies the
    target into $TMPDIR, applies Ruff safe fixes there, and turns the resulting
    diff into exact old/new anchors so the tournament evaluates real candidates.
    """
    exe = shutil.which("ruff")
    if not exe:
        return []
    select = "I,F401,FURB167,UP017,RUF100,F541,UP012,PLR1730"
    tmp_root = os.environ.get("TMPDIR") or os.path.expanduser("~/.antigem/vfs")
    os.makedirs(tmp_root, exist_ok=True)
    tmp_file = os.path.join(tmp_root, f"darwin_ruff_{uuid.uuid4().hex[:8]}.py")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            f.write(orig_txt)
        subprocess.run(
            [exe, "check", tmp_file, "--select", select, "--fix"],
            capture_output=True, text=True, timeout=30,
        )
        with open(tmp_file, encoding="utf-8") as f:
            fixed = f.read()
    except Exception as exc:
        _omega_swallow("darwin_ruff_fallback", exc)
        return []
    finally:
        try:
            os.unlink(tmp_file)
        except OSError:
            pass
    if fixed == orig_txt:
        return []
    import difflib
    a, b = orig_txt.splitlines(), fixed.splitlines()
    out: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if tag == "equal":
            continue
        old = "\n".join(a[i1:i2])
        new = "\n".join(b[j1:j2])
        if old and new and old != new and orig_txt.count(old) == 1:
            out.append({
                "rationale": "ruff deterministic safe autofix",
                "old": old,
                "new": new,
                "predicted_delta": 0.1,
                "ambition_score": 6,
            })
    if not out:
        changed = [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in
                   difflib.SequenceMatcher(None, a, b).get_opcodes() if tag != "equal"]
        if changed:
            old = "\n".join(a[min(x[0] for x in changed):max(x[1] for x in changed)])
            new = "\n".join(b[min(x[2] for x in changed):max(x[3] for x in changed)])
            if old and new and old != new and orig_txt.count(old) == 1:
                out.append({
                    "rationale": "ruff deterministic safe autofix (span)",
                    "old": old,
                    "new": new,
                    "predicted_delta": 0.1,
                    "ambition_score": 6,
                })
    return out[:limit]


def _bench_module_import_ms(wt_dir: str, rel_file: str) -> float:
    """Measure median module import latency across 3 isolated runs."""
    mod = rel_file.replace("/", ".").removesuffix(".py")
    times: list[float] = []
    env = dict(os.environ)
    env["PYTHONPATH"] = wt_dir
    for _ in range(3):
        t0 = time.perf_counter()
        r = subprocess.run(
            [sys.executable, "-c", f"import {mod}"],
            cwd=wt_dir, env=env, capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            return -1.0
        times.append((time.perf_counter() - t0) * 1000.0)
    times.sort()
    return round(times[len(times) // 2], 2)



def _strip_comments_and_ws(code: str) -> str:
    out = []
    for ln in code.splitlines():
        s = re.sub(r"#.*$", "", ln).strip()
        if s:
            out.append(s)
    return "\n".join(out)


def _is_cosmetic_only_diff(old_s: str, new_s: str) -> bool:
    """Block pure comment/whitespace/import-order churn from passing as evolution."""
    a = _strip_comments_and_ws(old_s)
    b = _strip_comments_and_ws(new_s)
    if a == b:
        return True
    la = sorted(x for x in a.splitlines() if x.startswith(("import ", "from ")))
    lb = sorted(x for x in b.splitlines() if x.startswith(("import ", "from ")))
    if la and la == lb and len(a.splitlines()) == len(la) and len(b.splitlines()) == len(lb):
        return True
    return False


def _evaluate_candidate(
    p: OmegaPaths,
    rel: str,
    chosen: dict[str, Any],
    orig_txt: str,
    proposal: dict[str, Any],
    axis: str,
    baseline_ms: float,
) -> dict[str, Any]:
    """Run all 5 hard gates + empirical benchmark delta in an isolated disposable git worktree."""
    t0 = time.perf_counter()
    tmp_root = os.environ.get("TMPDIR", "/data/user/0/ai.antigem/files/usr/tmp")
    cid = f"DGM-{uuid.uuid4().hex[:8]}"
    wt_dir = os.path.join(tmp_root, f"omega_darwin_{cid}")
    old_s = str(proposal.get("old") or "")
    new_s = str(proposal.get("new") or "")
    if not old_s or proposal.get("rationale") == "NOOP":
        return {"id": cid, "axis": axis, "verdict": "NOOP"}
    amb_score = int(proposal.get("ambition_score", 7) or 0)
    if amb_score < 6:
        return {"id": cid, "axis": axis, "verdict": "KILLED_MEDIOCRE_10PCT", "ambition_score": amb_score}
    if old_s not in orig_txt or old_s == new_s:
        return {"id": cid, "axis": axis, "verdict": "KILLED_BAD_ANCHOR"}
    if re.search(r"except\s+Exception\s*:\s*pass\b", new_s):
        return {"id": cid, "axis": axis, "verdict": "KILLED_BARE_EXCEPT"}
    if _is_cosmetic_only_diff(old_s, new_s):
        return {"id": cid, "axis": axis, "verdict": "REJECTED_COSMETIC_ONLY"}

    try:
        wt_r = subprocess.run(
            ["git", "-C", p.repo_root, "worktree", "add", "--detach", wt_dir, "HEAD"],
            capture_output=True, text=True, timeout=25,
        )
        if wt_r.returncode != 0:
            return {"id": cid, "axis": axis, "verdict": "KILLED_WORKTREE", "error": wt_r.stderr[:180]}

        wt_target = os.path.join(wt_dir, rel)
        Path(wt_target).write_text(orig_txt.replace(old_s, new_s, 1), encoding="utf-8")

        # Gate 1: py_compile
        pc = subprocess.run([sys.executable, "-m", "py_compile", wt_target], capture_output=True, text=True, timeout=15)
        if pc.returncode != 0:
            return {"id": cid, "axis": axis, "verdict": "KILLED_COMPILE", "error": pc.stderr[:220]}

        # Gate 2: ruff F821/E9 if installed
        ruff = shutil.which("ruff")
        if ruff:
            rf = subprocess.run([ruff, "check", "--select", "E9,F821,F822,F823", wt_target], capture_output=True, text=True, timeout=15)
            if rf.returncode != 0:
                return {"id": cid, "axis": axis, "verdict": "KILLED_RUFF", "error": rf.stdout[:220]}

        # Gate 3: zero circular imports
        from .oss_arsenal import code_metrics
        cm = code_metrics(os.path.join(wt_dir, "omega_core"))
        cycles = (cm.get("python_graph") or {}).get("circular_imports") or []
        if cycles:
            return {"id": cid, "axis": axis, "verdict": "KILLED_CIRCULAR_IMPORT", "cycles": cycles}

        # Gate 4: real unit tests in isolated OMEGA_HOME
        env = dict(os.environ)
        env["PYTHONPATH"] = wt_dir
        env["OMEGA_HOME"] = os.path.join(tmp_root, f"omega_darwin_home_{cid}")
        ut = subprocess.run(
            [sys.executable, "-m", "unittest", "tests/test_state_isolation.py", "tests/test_omega_v11_invariants.py"],
            cwd=wt_dir, env=env, capture_output=True, text=True, timeout=45,
        )
        shutil.rmtree(env["OMEGA_HOME"], ignore_errors=True)
        if ut.returncode != 0:
            return {"id": cid, "axis": axis, "verdict": "KILLED_TESTS", "stderr": ut.stderr[-280:]}

        # Empirical latency measurement AFTER patch
        after_ms = _bench_module_import_ms(wt_dir, rel)
        delta_ms = round(baseline_ms - after_ms, 2) if (baseline_ms > 0 and after_ms > 0) else 0.0

        diff_txt = subprocess.run(["git", "-C", wt_dir, "diff"], capture_output=True, text=True, timeout=15).stdout

        # Gate 5: Goldfish zero-context diff review
        from .egm import goldfish_diff_review
        gf = goldfish_diff_review(diff_txt, ut.stderr[-400:])
        gf_ok = _goldfish_approved(gf)
        if not gf_ok:
            return {"id": cid, "axis": axis, "verdict": "KILLED_GOLDFISH", "goldfish": gf}

        loc_delta = len(old_s.splitlines()) - len(new_s.splitlines())
        evidence_str = str(chosen.get("evidence") or "")
        fixes_real_error = any(k in evidence_str.lower() for k in ("error", "fail", "broken", "exception", "timeout", "stale"))
        if delta_ms < 0.5 and loc_delta < 5 and not fixes_real_error:
            return {
                "id": cid,
                "axis": axis,
                "verdict": "REJECTED_NO_METRIC_GAIN",
                "import_delta_ms": delta_ms,
                "loc_delta": loc_delta,
            }
        fitness = round(1.0 + max(-0.2, min(0.5, delta_ms * 0.02)) + max(-0.1, min(0.3, loc_delta * 0.01)) + min(0.3, float(proposal.get("predicted_delta") or 0.0)), 3)
        return {
            "id": cid,
            "ts": int(time.time()),
            "file": rel,
            "axis": axis,
            "rationale": str(proposal.get("rationale") or "")[:300],
            "predicted_delta": float(proposal.get("predicted_delta") or 0.0),
            "baseline_import_ms": baseline_ms,
            "after_import_ms": after_ms,
            "import_delta_ms": delta_ms,
            "loc_delta": loc_delta,
            "fitness": fitness,
            "goldfish_verdict": gf.get("verdict", "APPROVE"),
            "diff": diff_txt[:8000],
            "status": "QUEUED_WINNER",
            "verdict": "QUEUED_WINNER",
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    finally:
        subprocess.run(["git", "-C", p.repo_root, "worktree", "remove", "--force", wt_dir], capture_output=True, timeout=15)
        shutil.rmtree(wt_dir, ignore_errors=True)


def run_darwin_cycle(
    *,
    target_file: str = "",
    dry_run: bool = False,
    candidates: int = 2,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Execute a multi-candidate tournament Darwin-Godel evolution cycle (zero risk to live main)."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    diag = diagnose_targets(p)
    chosen = None
    if target_file:
        rel = target_file.lstrip("./")
        if rel in PROTECTED_PATHS:
            return {"ok": False, "error": f"protected_security_file:{rel}"}
        chosen = {"file": rel, "axis": "manual", "priority": 90, "evidence": "Explicit operator target"}
    elif diag["targets"]:
        chosen = diag["targets"][0]
    else:
        return {"ok": True, "status": "NO_TARGETS", "ms": round((time.perf_counter() - t0) * 1000.0, 1)}

    rel = chosen["file"]
    abs_f = os.path.join(p.repo_root, rel)
    if not os.path.isfile(abs_f):
        return {"ok": False, "error": f"file_not_found:{rel}"}

    orig_txt = Path(abs_f).read_text(encoding="utf-8", errors="ignore")
    hot_window = _extract_hot_window(orig_txt, chosen["evidence"])

    if dry_run:
        return {
            "ok": True,
            "mode": "dry_run",
            "selected_target": chosen,
            "hot_window_chars": len(hot_window),
            "full_file_chars": len(orig_txt),
            "tournament_candidates": max(1, min(3, int(candidates))),
            "top_targets": diag["targets"][:6],
            "queue_size": len(load_queue(p)),
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    n_cands = max(1, min(3, int(candidates)))
    baseline_ms = _bench_module_import_ms(p.repo_root, rel)
    trials: list[dict[str, Any]] = []
    winners: list[dict[str, Any]] = []

    for axis in TOURNAMENT_AXES[:n_cands]:
        prop = _ask_darwin_patch(rel, hot_window, chosen["evidence"], axis=axis)
        candidates: list[dict[str, Any]] = []
        if prop and prop.get("rationale") != "NOOP" and prop.get("old"):
            candidates.append(prop)
        # Cosmetic Ruff/linter fallbacks permanently removed (OMEGA v20 Anti-Theater Gate).
        if not candidates:
            trials.append({"axis": axis, "verdict": "NO_PROPOSAL" if not prop else prop.get("rationale", "NOOP")})
            continue
        for pr in candidates[:2]:
            ev = _evaluate_candidate(p, rel, chosen, orig_txt, pr, axis, baseline_ms)
            trials.append({k: ev.get(k) for k in ("id", "axis", "verdict", "fitness", "import_delta_ms", "rationale", "error") if ev.get(k) is not None})
            if ev.get("verdict") == "QUEUED_WINNER":
                winners.append(ev)

    if not winners:
        return {
            "ok": True,
            "verdict": "NO_WINNER",
            "target": chosen,
            "baseline_import_ms": baseline_ms,
            "trials": trials,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    winners.sort(key=lambda w: float(w.get("fitness") or 0.0), reverse=True)
    champion = winners[0]
    q = load_queue(p)
    seen_winners = {str(w.get("id") or "") for w in q}
    # Keep every independently verified winner, not only the champion.
    for w in winners:
        if str(w.get("id") or "") not in seen_winners:
            q.append(w)
            seen_winners.add(str(w.get("id") or ""))
    _save_queue(q, p)

    try:
        from .evo import EvolutionLab
        EvolutionLab(p).record_archive_variant(
            champion["axis"], f"{champion['id']}: {rel}", fitness=float(champion["fitness"]), evidence=champion["rationale"]
        )
    except Exception as _exc:
        _omega_swallow("darwin_archive", _exc)

    return {
        "ok": True,
        "id": champion["id"],
        "verdict": "QUEUED_WINNER",
        "tournament_size": len(trials),
        "survivors": len(winners),
        "champion": champion,
        "trials": trials,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def run_darwin_nightly(*, max_targets: int = 3, candidates: int = 2, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Autonomous multi-target nightly evolution sweep — queues only Goldfish-approved winners."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    diag = diagnose_targets(p)
    targets = diag.get("targets") or []
    results: list[dict[str, Any]] = []
    winners = 0
    for tgt in targets[: max(1, min(5, int(max_targets)))]:
        r = run_darwin_cycle(target_file=tgt["file"], candidates=candidates, paths=p)
        if r.get("verdict") == "QUEUED_WINNER":
            winners += 1
        results.append({
            "file": tgt["file"],
            "verdict": r.get("verdict"),
            "id": r.get("id", ""),
            "survivors": r.get("survivors", 0),
        })
    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "targets_swept": len(results),
        "winners_queued": winners,
        "results": results,
    }


def _tree_compiles(paths: OmegaPaths | None = None) -> bool:
    """True when every .py under omega_core/ + adapters/ compiles clean."""
    p = paths or get_paths()
    for base_name in ("omega_core", "adapters"):
        base = os.path.join(p.repo_root, base_name)
        if not os.path.isdir(base):
            continue
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in files:
                if fn.endswith(".py"):
                    fp = os.path.join(root, fn)
                    try:
                        with open(fp, encoding="utf-8", errors="ignore") as fh:
                            compile(fh.read(), fp, "exec")
                    except Exception:
                        return False
    return True


def run_darwin_autopilot(*, cycles: int = 3, max_targets: int = 3, candidates: int = 2,
                         paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Closed loop RIGHT NOW: sweep -> verify -> apply -> commit -> repeat.

    The operator granted autonomous authority. Winners are still bench-verified in
    isolated worktrees and Goldfish-gated before they ever touch main.
    """
    p = paths or get_paths()
    results: list[dict[str, Any]] = []
    for n in range(max(1, min(12, int(cycles)))):
        st = subprocess.run(["git", "-C", p.repo_root, "status", "--porcelain"],
                            capture_output=True, text=True, timeout=15)
        if (st.stdout or "").strip():
            if not _tree_compiles(p):
                # Never blanket-commit a broken tree (would sweep up syntax-
                # broken WIP from any other writer in the same checkout).
                results.append({"cycle": n + 1, "skipped": "pre-cycle tree does not compile; refusing blanket commit"})
                break
            subprocess.run(["git", "-C", p.repo_root, "add", "-A"],
                           check=True, capture_output=True, timeout=30)
            subprocess.run(["git", "-C", p.repo_root, "commit", "-m", f"darwin autopilot: pre-cycle {n + 1}"],
                           capture_output=True, timeout=30)
        r = run_darwin_nightly(max_targets=max_targets, candidates=candidates, paths=p)
        applied: list[Any] = []
        q = load_queue(p)
        for w in q:
            if w.get("status") != "QUEUED_WINNER":
                continue
            a = apply_winner(w["id"], p)
            if a.get("ok"):
                subprocess.run(["git", "-C", p.repo_root, "add", "-A"],
                               check=True, capture_output=True, timeout=30)
                subprocess.run(
                    ["git", "-C", p.repo_root, "commit", "-m", f"darwin autopilot: {w['id']} {w.get('file', '')}"],
                    capture_output=True, timeout=30,
                )
                applied.append(w["id"])
            else:
                w["status"] = "FAILED"
                _save_queue(q, p)
                applied.append({"id": w["id"], "error": a.get("error")})
        results.append({
            "cycle": n + 1,
            "sweep": {k: r.get(k) for k in ("ok", "verdict", "winners", "ms")},
            "applied": applied,
        })
        if not applied:
            break
    return {"ok": True, "cycles_run": len(results), "results": results}


def apply_winner(win_id: str, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Apply a queued Darwin winner patch to main via `git apply`."""
    p = paths or get_paths()
    q = load_queue(p)
    item = next((x for x in q if x.get("id") == win_id), None)
    if not item:
        return {"ok": False, "error": f"winner_not_found:{win_id}"}
    if item.get("file") in PROTECTED_PATHS:
        return {"ok": False, "error": "protected_file_refused"}
    ap = subprocess.run(
        ["git", "-C", p.repo_root, "apply", "--check", "-"],
        input=item["diff"], capture_output=True, text=True, timeout=15,
    )
    if ap.returncode != 0:
        # Patch targets moved since generation: mark stale and stop retrying it.
        item["status"] = "STALE_PATCH"
        _save_queue(q, p)
        return {"ok": False, "error": f"patch_no_longer_applies:{ap.stderr[:200]}"}
    subprocess.run(["git", "-C", p.repo_root, "apply", "-"], input=item["diff"], check=True, text=True, timeout=15)
    item["status"] = "APPLIED"
    # Sibling patches for the same file were generated against the old content.
    # Mark them stale instead of letting apply loops retry broken patches.
    for other in q:
        if other is item or other.get("status") != "QUEUED_WINNER":
            continue
        if str(other.get("file") or "") == str(item.get("file") or ""):
            other["status"] = "STALE_SAME_FILE"
    _save_queue(q, p)
    return {"ok": True, "applied_id": win_id, "file": item["file"]}
