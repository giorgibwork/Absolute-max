"""AST dead-symbol & producer-consumer wiring gate (Layer 2).

Plain English: this module proves two things mechanically, in ~1s, without
running the code under audit.

1. No module-level ``Name = None`` stub is called as ``Name(...)`` anywhere
   in the same file without being revived (reassigned / imported) somewhere
   in that file or guarded by ``if Name is not None:`` / ``callable(Name)``.
   A synthetic ``Foo = None; Foo()`` is a hard error. The real repo's lazy
   patchable aliases (``run_free = None`` later rebound by import) pass
   because the revival is visible in the AST.
2. Every critical runtime artifact still has a live producer symbol/file on
   disk *and* a non-test caller referencing it. A deleted producer or a
   caller that stopped referencing it breaks the contract even if the
   artifact file itself still exists from an old run.

Silent ``except Exception: return []/""/None`` blocks are only reported
(as errors) when the enclosing function calls a never-revived ``None``
stub, because the historical failure mode was: stub call raises
``TypeError: 'NoneType' object is not callable``, the handler swallowed it
and returned an empty value, and nobody ever noticed the feature was dead.
Generic silent returns elsewhere are the repo's established swallow style
and are not this gate's business.

No ``subprocess``/network/SQLite use: pure ``ast`` + file reads.
"""
from __future__ import annotations

import ast
import io
import re
import time
import tokenize
from pathlib import Path
from typing import Any

__all__ = [
    "audit_producer_consumer_contracts",
    "audit_wiring",
    "scan_dead_null_calls",
]

REPO_ROOT = Path(__file__).resolve().parent.parent

_SWALLOW_HINTS = ("swallow", "log", "warn", "error", "print")

# Cheap pre-filter: only files with a module-level `Name = None` line are
# AST-parsed at all (7 of ~84 files on this repo), keeping the scan ~200ms.
_NONE_LINE_RE = re.compile(r"(?m)^[A-Za-z_][A-Za-z0-9_]*\s*(?::[^=\n]+)?=\s*None\s*(?:#.*)?$")


def _is_none_const(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _target_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        out: list[str] = []
        for elt in target.elts:
            out.extend(_target_names(elt))
        return out
    return []


def _module_none_stubs(tree: ast.AST) -> dict[str, int]:
    """Module-level ``Name = None`` assignments: name -> first line."""
    stubs: dict[str, int] = {}
    for node in getattr(tree, "body", []):
        value: ast.AST | None = None
        targets: list[ast.AST] = []
        if isinstance(node, ast.Assign):
            value, targets = node.value, list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            value, targets = node.value, [node.target]
        if not _is_none_const(value):
            continue
        for tgt in targets:
            for name in _target_names(tgt):
                stubs.setdefault(name, int(getattr(node, "lineno", 0)))
    return stubs


def _module_revived_names(tree: ast.AST) -> set[str]:
    """Names revived at module scope or via explicit ``global`` rebinding."""
    revived: set[str] = set()

    def _walk_module_stmts(stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.Assign) and not _is_none_const(stmt.value):
                for tgt in stmt.targets:
                    revived.update(_target_names(tgt))
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None and not _is_none_const(stmt.value):
                revived.update(_target_names(stmt.target))
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    revived.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name != "*":
                        revived.add(alias.asname or alias.name)
            elif isinstance(stmt, (ast.If, ast.Try, ast.With, ast.AsyncWith)):
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(stmt, attr, None)
                    if isinstance(sub, list):
                        _walk_module_stmts(sub)
                for h in getattr(stmt, "handlers", []) or []:
                    _walk_module_stmts(getattr(h, "body", []))

    _walk_module_stmts(list(getattr(tree, "body", [])))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            globals_in_fn: set[str] = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Global):
                    globals_in_fn.update(sub.names)
            if not globals_in_fn:
                continue
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assign) and not _is_none_const(sub.value):
                    for tgt in sub.targets:
                        for nm in _target_names(tgt):
                            if nm in globals_in_fn:
                                revived.add(nm)
                elif isinstance(sub, ast.AnnAssign) and sub.value is not None and not _is_none_const(sub.value):
                    for nm in _target_names(sub.target):
                        if nm in globals_in_fn:
                            revived.add(nm)
    return revived


def _fn_local_bindings(fn: ast.AST | None) -> set[str]:
    """Names bound locally (parameter, assignment, import) inside ``fn``."""
    if fn is None or not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return set()
    bound: set[str] = set()
    globals_in_fn: set[str] = set()
    args = fn.args
    for arg in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
        bound.add(arg.arg)
    if args.vararg is not None:
        bound.add(args.vararg.arg)
    if args.kwarg is not None:
        bound.add(args.kwarg.arg)
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Global):
            globals_in_fn.update(sub.names)
        elif isinstance(sub, ast.Assign) and not _is_none_const(sub.value):
            for tgt in sub.targets:
                bound.update(_target_names(tgt))
        elif isinstance(sub, ast.AnnAssign) and sub.value is not None and not _is_none_const(sub.value):
            bound.update(_target_names(sub.target))
        elif isinstance(sub, ast.Import):
            for alias in sub.names:
                bound.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(sub, ast.ImportFrom):
            for alias in sub.names:
                if alias.name != "*":
                    bound.add(alias.asname or alias.name)
        elif isinstance(sub, (ast.For, ast.AsyncFor)):
            bound.update(_target_names(sub.target))
    return bound - globals_in_fn


def _test_guards_name(test: ast.AST, name: str) -> bool:
    """True when an ``if`` test proves ``name`` is not None / is callable."""
    for node in ast.walk(test):
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            operands = [node.left, *node.comparators]
            has_name = any(isinstance(o, ast.Name) and o.id == name for o in operands)
            has_none = any(_is_none_const(o) for o in operands)
            if has_name and has_none and isinstance(node.ops[0], ast.IsNot):
                return True
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "callable":
            if node.args and isinstance(node.args[0], ast.Name) and node.args[0].id == name:
                return True
        elif isinstance(node, ast.Name) and node.id == name and isinstance(getattr(node, "_ctx", None), ast.Load):
            # Bare truthiness guard in a BoolOp, e.g. `if name and name():`.
            pass
    return False


def _is_none_test(test: ast.AST, name: str) -> bool:
    """True for ``name is None`` / ``not name`` style early-exit tests."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return isinstance(test.operand, ast.Name) and test.operand.id == name
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        operands = [test.left, *test.comparators]
        has_name = any(isinstance(o, ast.Name) and o.id == name for o in operands)
        has_none = any(_is_none_const(o) for o in operands)
        return has_name and has_none and isinstance(test.ops[0], (ast.Is, ast.Eq))
    return False


def _body_terminates(body: list[ast.stmt]) -> bool:
    return any(isinstance(stmt, (ast.Return, ast.Raise, ast.Continue, ast.Break)) for stmt in body)


def _parent_map(tree: ast.AST) -> dict[int, ast.AST]:
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    return parents


def _ancestors(node: ast.AST, parents: dict[int, ast.AST]) -> list[ast.AST]:
    out: list[ast.AST] = []
    cur = parents.get(id(node))
    while cur is not None:
        out.append(cur)
        cur = parents.get(id(cur))
    return out


def _call_is_guarded(call: ast.Call, name: str, tree: ast.AST) -> bool:
    parents = _parent_map(tree)
    for anc in _ancestors(call, parents):
        if isinstance(anc, ast.If) and _test_guards_name(anc.test, name) and _contains(anc.body, call):
            return True
        if isinstance(anc, ast.IfExp) and _test_guards_name(anc.test, name) and _contains([anc.body], call):
            return True
    # Early-exit guard earlier in the same function:
    # `if name is None: return ...` then a later `name(...)`.
    call_line = int(getattr(call, "lineno", 0))
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        in_same_fn = any(a is node for a in _ancestors(call, parents))
        for sub in ast.walk(node):
            if (
                in_same_fn
                and isinstance(sub, ast.If)
                and int(getattr(sub, "lineno", 0)) < call_line
                and _is_none_test(sub.test, name)
                and _body_terminates(sub.body)
            ):
                return True
    return False


def _contains(stmts: Any, target: ast.AST) -> bool:
    for stmt in stmts or []:
        for node in ast.walk(stmt):
            if node is target:
                return True
    return False


def _handler_body_swallows(handler: ast.ExceptHandler) -> bool:
    for node in ast.walk(handler):
        if isinstance(node, ast.Call):
            func = node.func
            fname = ""
            if isinstance(func, ast.Name):
                fname = func.id.lower()
            elif isinstance(func, ast.Attribute):
                fname = func.attr.lower()
            if any(hint in fname for hint in _SWALLOW_HINTS):
                return True
    return False


def _handler_returns_empty(handler: ast.ExceptHandler) -> bool:
    for stmt in handler.body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Return):
                val = node.value
                if val is None or _is_none_const(val):
                    return True
                if isinstance(val, ast.Constant) and val.value in ("",):
                    return True
                if isinstance(val, ast.Dict) and not val.keys:
                    return True
                if isinstance(val, (ast.List, ast.Tuple, ast.Set)) and not val.elts:
                    return True
    return False


def _enclosing_function(node: ast.AST, parents: dict[int, ast.AST]) -> ast.AST | None:
    for anc in _ancestors(node, parents):
        if isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return anc
    return None


def _function_calls_name(fn: ast.AST, name: str) -> bool:
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
        for node in ast.walk(fn)
    )


def _scan_file(path: Path) -> list[dict[str, Any]]:
    try:
        src = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    if not _NONE_LINE_RE.search(src):
        return []
    try:
        tree = ast.parse(src, filename=str(path))
    except SyntaxError:
        return []
    stubs = _module_none_stubs(tree)
    if not stubs:
        return []
    revived = _module_revived_names(tree)
    dead = {name: line for name, line in stubs.items() if name not in revived}
    if not dead:
        return []
    hits: list[dict[str, Any]] = []
    parents = _parent_map(tree)
    local_cache: dict[int, set[str]] = {}

    def _is_dead_unguarded_call(call_node: ast.Call, sym: str) -> bool:
        if sym not in dead:
            return False
        fn = _enclosing_function(call_node, parents)
        if fn is not None:
            fid = id(fn)
            if fid not in local_cache:
                local_cache[fid] = _fn_local_bindings(fn)
            if sym in local_cache[fid]:
                return False
        return not _call_is_guarded(call_node, sym, tree)

    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        name = node.func.id
        if not _is_dead_unguarded_call(node, name):
            continue
        hits.append({
            "file": path.name,
            "path": str(path),
            "line": int(getattr(node, "lineno", 0)),
            "symbol": name,
            "stub_line": dead[name],
            "kind": "dead_null_call",
            "severity": "error",
            "message": f"{name} assigned None at line {dead[name]} is called unguarded at line {getattr(node, 'lineno', 0)}",
        })
    # Silent-swallow returns paired with an unguarded dead-stub call inside the try block.
    for try_node in ast.walk(tree):
        if not isinstance(try_node, ast.Try):
            continue
        bad_handlers = [
            h for h in try_node.handlers
            if not _handler_body_swallows(h) and _handler_returns_empty(h)
        ]
        if not bad_handlers:
            continue
        try_calls: list[str] = []
        for sub_stmt in list(try_node.body) + list(try_node.orelse):
            for sub in ast.walk(sub_stmt):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                    sym = sub.func.id
                    if _is_dead_unguarded_call(sub, sym) and sym not in try_calls:
                        try_calls.append(sym)
        if not try_calls:
            continue
        for handler in bad_handlers:
            sym = try_calls[0]
            hits.append({
                "file": path.name,
                "path": str(path),
                "line": int(getattr(handler, "lineno", 0)),
                "symbol": sym,
                "stub_line": dead[sym],
                "kind": "silent_swallow",
                "severity": "error",
                "message": (
                    f"except block at line {getattr(handler, 'lineno', 0)} silently returns empty "
                    f"while calling None-stubbed {sym} (stub at line {dead[sym]})"
                ),
            })
    return hits


def _iter_scanned_py_files(root: Path) -> list[Path]:
    paths: list[Path] = []
    for sub in ("omega_core", "exocortex"):
        directory = root / sub
        if directory.is_dir():
            paths.extend(sorted(directory.glob("*.py")))
    adapters_dir = root / "adapters"
    if adapters_dir.is_dir():
        paths.extend(sorted(adapters_dir.rglob("*.py")))
    return paths


_WIRING_CACHE_PATH = Path.home() / ".antigem" / "state" / "wiring_scan_cache.json"


def _load_wiring_cache() -> dict[str, list[Any]]:
    import json

    try:
        if _WIRING_CACHE_PATH.is_file():
            data = json.loads(_WIRING_CACHE_PATH.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_wiring_cache(cache: dict[str, list[Any]]) -> None:
    import json
    import os

    try:
        _WIRING_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _WIRING_CACHE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
        os.replace(str(tmp), str(_WIRING_CACHE_PATH))
    except Exception:
        pass


def scan_dead_null_calls(repo_root: str) -> list[dict]:
    """Find unguarded calls to never-revived ``Name = None`` module stubs.

    Scans ``omega_core/*.py``, ``exocortex/*.py``, and ``adapters/**/*.py``.
    Returns error hits only; ``[]`` means clean.
    """
    root = Path(repo_root)
    cache = _load_wiring_cache()
    dirty = False
    hits: list[dict[str, Any]] = []
    for path in _iter_scanned_py_files(root):
        try:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
        ckey = str(path)
        entry = cache.get(ckey)
        if isinstance(entry, list) and len(entry) == 3 and entry[0] == sig[0] and entry[1] == sig[1]:
            fhits = entry[2]
        else:
            fhits = _scan_file(path)
            cache[ckey] = [sig[0], sig[1], fhits]
            dirty = True
        if fhits:
            hits.extend(fhits)
    if dirty:
        _save_wiring_cache(cache)
    hits.sort(key=lambda h: (h.get("path", ""), int(h.get("line", 0)), h.get("kind", "")))
    return hits


# artifact -> (producer relpath, producer tokens, [(caller, caller tokens), ...])
# Caller paths starting with "~/" resolve against the live home directory,
# because two producers are wired from outside the repo (OpenCode plugin,
# Antigravity statusline). Tokens are case-insensitive substrings.
_CONTRACTS: list[dict[str, Any]] = [
    {
        "artifact": "OBSERVATIONS.md",
        "producer": "exocortex/observational_memory.py",
        "producer_tokens": ["OBSERVATIONS.md", "observational_memory"],
        "callers": [
            ("exocortex/singularity_hub.py", ["observational_memory", "OBSERVATIONS"]),
            ("omega_core/plan_build_loop.py", ["observational_memory", "OBSERVATIONS"]),
        ],
    },
    {
        "artifact": "opencode_persist.json",
        "producer": "exocortex/oc_persist.py",
        "producer_tokens": ["opencode_persist.json", "opencode_persist"],
        "callers": [
            ("~/.config/opencode/plugins/omega-persist.js", ["opencode_persist.json"]),
        ],
    },
    {
        "artifact": "sandboxes/trajectories",
        "producer": "exocortex/artifact_sandbox.py",
        "producer_tokens": ["trajector", "trajectory_dir", "sandboxes"],
        "callers": [
            ("omega_core/plan_build_loop.py", ["trajector", "trajectory"]),
        ],
    },
    {
        "artifact": "MIND_MODEL.md",
        "producer": "exocortex/mind_mirror.py",
        "producer_tokens": ["MIND_MODEL.md", "mind_model_path"],
        "callers": [
            ("exocortex/singularity_hub.py", ["MIND_MODEL.md"]),
        ],
    },
    {
        "artifact": "live_quota.json",
        "producer": "exocortex/vibe_shield.py",
        "producer_tokens": ["live_quota.json", "live_quota"],
        "callers": [
            ("~/.gemini/antigravity-cli/statusline.py", ["live_quota.json"]),
        ],
    },
    {
        "artifact": "veriharness.verify_output",
        "producer": "omega_core/veriharness.py",
        "producer_tokens": ["verify_output"],
        "callers": [
            ("adapters/antigem/stop_verify.py", ["veriharness", "verify_output"]),
            ("omega_core/goal_drive.py", ["veriharness", "verify_output"]),
        ],
    },
    {
        "artifact": "tx_gate.audit_research_lanes",
        "producer": "omega_core/tx_gate.py",
        "producer_tokens": ["audit_research_lanes"],
        "callers": [
            ("omega_core/research.py", ["audit_research_lanes"]),
        ],
    },
    {
        "artifact": "tx_gate.enforce_action_constraints",
        "producer": "omega_core/tx_gate.py",
        "producer_tokens": ["enforce_action_constraints"],
        "callers": [
            ("adapters/antigem/pre_tool_guard.py", ["enforce_action_constraints"]),
        ],
    },
    {
        "artifact": "conformal_evalue.conformal_prediction_set",
        "producer": "omega_core/conformal_evalue.py",
        "producer_tokens": ["conformal_prediction_set", "anytime_valid_eprocess"],
        "callers": [
            ("omega_core/cli.py", ["conformal_prediction_set", "anytime_valid_eprocess"]),
        ],
    },
    {
        "artifact": "dro_robas.evaluate_dro_robas",
        "producer": "omega_core/dro_robas.py",
        "producer_tokens": ["evaluate_dro_robas"],
        "callers": [
            ("omega_core/cli.py", ["evaluate_dro_robas"]),
        ],
    },
    {
        "artifact": "goal_state.sync_goal",
        "producer": "omega_core/goal_state.py",
        "producer_tokens": ["sync_goal"],
        "callers": [
            ("omega_core/cli.py", ["sync_goal"]),
            ("adapters/antigem/pre_invocation_router.py", ["sync_goal"]),
        ],
    },
    {
        "artifact": "first_principles.compile_pinned_constraints",
        "producer": "omega_core/first_principles.py",
        "producer_tokens": ["compile_pinned_constraints", "audit_first_principles", "check_candidate"],
        "callers": [
            ("omega_core/cli.py", ["compile_pinned_constraints", "audit_first_principles", "check_candidate"]),
        ],
    },
    {
        "artifact": "maximizer.maximize_request",
        "producer": "omega_core/maximizer.py",
        "producer_tokens": ["maximize_request", "compile_adaptive_prompt"],
        "callers": [
            ("omega_core/router.py", ["maximize_request"]),
            ("omega_core/cli.py", ["maximize_request"]),
        ],
    },
    {
        "artifact": "research_institution.deduplicate_evidence_lineage",
        "producer": "omega_core/research_institution.py",
        "producer_tokens": ["deduplicate_evidence_lineage", "plan_research_problem"],
        "callers": [
            ("omega_core/edge_engine.py", ["deduplicate_evidence_lineage", "plan_research_problem"]),
            ("omega_core/research.py", ["deduplicate_evidence_lineage", "plan_research_problem"]),
        ],
    },
    {
        "artifact": "research_institution.StructureAwareRetriever",
        "producer": "omega_core/research_institution.py",
        "producer_tokens": ["StructureAwareRetriever", "TitleTrie"],
        "callers": [
            ("omega_core/research.py", ["StructureAwareRetriever"]),
            ("omega_core/cli.py", ["retrieve_structured_document", "StructureAwareRetriever"]),
        ],
    },
    {
        "artifact": "apex_benchmarks.run_full_apex_benchmarks",
        "producer": "omega_core/apex_benchmarks.py",
        "producer_tokens": ["run_full_apex_benchmarks", "run_benchmark_a", "run_benchmark_b"],
        "callers": [
            ("omega_core/outer_loop.py", ["run_full_apex_benchmarks"]),
            ("omega_core/cli.py", ["run_full_apex_benchmarks"]),
        ],
    },
    {
        "artifact": "anti_template_gate.run_anti_template_gate",
        "producer": "omega_core/anti_template_gate.py",
        "producer_tokens": ["run_anti_template_gate", "check_cross_prompt_duplication", "check_unwired_new_modules"],
        "callers": [
            ("omega_core/cli.py", ["run_anti_template_gate"]),
            ("omega_core/wiring_audit.py", ["check_unwired_new_modules"]),
        ],
    },
    {
        "artifact": "baseline_audit.audit_false_greens",
        "producer": "omega_core/baseline_audit.py",
        "producer_tokens": ["audit_false_greens", "classify_fetched_content"],
        "callers": [
            ("omega_core/cli.py", ["audit_false_greens"]),
            ("omega_core/e2e_suites.py", ["audit_false_greens"]),
        ],
    },
    {
        "artifact": "phase2_benchmarks.run_phase2_benchmark_suite",
        "producer": "omega_core/phase2_benchmarks.py",
        "producer_tokens": ["run_phase2_benchmark_suite", "run_deterministic_gate_score", "run_live_intelligence_score"],
        "callers": [
            ("omega_core/cli.py", ["run_phase2_benchmark_suite"]),
            ("omega_core/e2e_suites.py", ["run_phase2_benchmark_suite"]),
        ],
    },
    {
        "artifact": "local_services.serve_missing_ports",
        "producer": "omega_core/local_services.py",
        "producer_tokens": ["serve_missing_ports", "main"],
        "callers": [
            ("omega_core/cli.py", ["local_services"]),
        ],
    },
]


def _resolve(root: Path, rel: str) -> Path:
    if rel.startswith("~/"):
        return Path.home() / rel[2:]
    return root / rel


def _py_live_code_text(src: str) -> str:
    """Return live Python code/string tokens with comments and docstrings stripped."""
    doc_spans: set[tuple[int, int]] = set()
    try:
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                doc_spans.add((int(node.value.lineno), int(node.value.col_offset)))
    except (SyntaxError, ValueError):
        pass
    parts: list[str] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                continue
            if tok.type == tokenize.STRING and tok.start in doc_spans:
                continue
            if tok.string.strip():
                parts.append(tok.string)
        return " ".join(parts)
    except (SyntaxError, ValueError, tokenize.TokenError):
        return src


def _file_has_token(
    path: Path,
    tokens: list[str],
    cache: dict[str, list[Any]] | None = None,
    dirty_flag: list[bool] | None = None,
) -> bool:
    if cache is not None:
        try:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return False
        ckey = f"tok::{path}::{'|'.join(sorted(t.lower() for t in tokens))}"
        entry = cache.get(ckey)
        if isinstance(entry, list) and len(entry) == 3 and entry[0] == sig[0] and entry[1] == sig[1]:
            return bool(entry[2])
        try:
            raw = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return False
        text = (_py_live_code_text(raw) if path.suffix == ".py" else raw).lower()
        hit = any(tok.lower() in text for tok in tokens)
        cache[ckey] = [sig[0], sig[1], hit]
        if dirty_flag is not None:
            dirty_flag[0] = True
        return hit
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    text = (_py_live_code_text(raw) if path.suffix == ".py" else raw).lower()
    return any(tok.lower() in text for tok in tokens)


def audit_producer_consumer_contracts(repo_root: str) -> list[dict]:
    """Verify each critical artifact's producer exists and has a live caller.

    Returns broken contracts only; ``[]`` means every artifact is wired.
    """
    root = Path(repo_root)
    cache = _load_wiring_cache()
    dirty_flag = [False]
    broken: list[dict[str, Any]] = []
    for contract in _CONTRACTS:
        artifact = str(contract["artifact"])
        producer_rel = str(contract["producer"])
        producer_path = _resolve(root, producer_rel)
        if not producer_path.is_file():
            broken.append({
                "artifact": artifact,
                "producer": producer_rel,
                "reason": "producer_missing",
                "detail": f"producer file not found: {producer_path}",
            })
            continue
        if not _file_has_token(producer_path, list(contract["producer_tokens"]), cache, dirty_flag):
            broken.append({
                "artifact": artifact,
                "producer": producer_rel,
                "reason": "producer_token_missing",
                "detail": f"producer {producer_rel} no longer references {artifact}",
            })
            continue
        missing_callers: list[str] = []
        for caller_rel, tokens in contract["callers"]:
            caller_path = _resolve(root, str(caller_rel))
            if not (caller_path.is_file() and _file_has_token(caller_path, list(tokens), cache, dirty_flag)):
                missing_callers.append(f"caller {caller_rel} missing or does not reference {artifact}")
        if missing_callers:
            broken.append({
                "artifact": artifact,
                "producer": producer_rel,
                "reason": "caller_missing",
                "detail": "; ".join(missing_callers),
            })
    if dirty_flag[0]:
        _save_wiring_cache(cache)
    return broken


def audit_wiring(repo_root: str | None = None) -> dict:
    """Run Layer-2 checks including unwired-new-module bloat detection; ``ok`` only when all are clean."""
    t0 = time.perf_counter()
    root = Path(repo_root) if repo_root else REPO_ROOT
    dead = scan_dead_null_calls(str(root))
    broken = audit_producer_consumer_contracts(str(root))
    from omega_core.anti_template_gate import check_unwired_new_modules

    unwired_rep = check_unwired_new_modules(root)
    unwired = list(unwired_rep.get("unwired_modules") or [])
    files_scanned = len(_iter_scanned_py_files(root))
    errors = [h for h in dead if h.get("severity") == "error"]
    return {
        "ok": len(errors) == 0 and len(broken) == 0 and len(unwired) == 0,
        "files_scanned": files_scanned,
        "dead_null_calls": dead,
        "broken_contracts": broken,
        "unwired_new_modules": unwired,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
