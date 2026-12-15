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
import re
import time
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
_NONE_LINE_RE = re.compile(r"(?m)^[A-Za-z_][A-Za-z0-9_]*\s*(?::[^=\n]+)?=\s*None\s*$")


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


def _revived_names(tree: ast.AST) -> set[str]:
    """Names bound to anything other than literal ``None`` anywhere in the file.

    Covers module-level rebinding, lazy-loader globals (``_MOD = import...``
    inside a helper), function-local ``from x import name`` revival, and
    parameters shadowing the stub.
    """
    revived: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and not _is_none_const(node.value):
            for tgt in node.targets:
                revived.update(_target_names(tgt))
        elif isinstance(node, ast.AnnAssign) and node.value is not None and not _is_none_const(node.value):
            revived.update(_target_names(node.target))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                revived.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    revived.add(alias.asname or alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                revived.add(arg.arg)
            if args.vararg is not None:
                revived.add(args.vararg.arg)
            if args.kwarg is not None:
                revived.add(args.kwarg.arg)
    return revived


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
    revived = _revived_names(tree)
    dead = {name: line for name, line in stubs.items() if name not in revived}
    if not dead:
        return []
    hits: list[dict[str, Any]] = []
    parents = _parent_map(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        name = node.func.id
        if name not in dead:
            continue
        if _call_is_guarded(node, name, tree):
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
    # Silent-swallow returns paired with a dead-stub call in the same function.
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if _handler_body_swallows(node) or not _handler_returns_empty(node):
            continue
        fn = _enclosing_function(node, parents)
        if fn is None:
            continue
        for name in dead:
            if _function_calls_name(fn, name):
                hits.append({
                    "file": path.name,
                    "path": str(path),
                    "line": int(getattr(node, "lineno", 0)),
                    "symbol": name,
                    "stub_line": dead[name],
                    "kind": "silent_swallow",
                    "severity": "error",
                    "message": (
                        f"except block at line {getattr(node, 'lineno', 0)} silently returns empty "
                        f"while calling None-stubbed {name} (stub at line {dead[name]})"
                    ),
                })
                break
    return hits


def scan_dead_null_calls(repo_root: str) -> list[dict]:
    """Find unguarded calls to never-revived ``Name = None`` module stubs.

    Scans ``omega_core/*.py`` and ``exocortex/*.py`` under ``repo_root``.
    Returns error hits only; ``[]`` means clean.
    """
    root = Path(repo_root)
    hits: list[dict[str, Any]] = []
    for sub in ("omega_core", "exocortex"):
        directory = root / sub
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.py")):
            hits.extend(_scan_file(path))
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
]


def _resolve(root: Path, rel: str) -> Path:
    if rel.startswith("~/"):
        return Path.home() / rel[2:]
    return root / rel


def _file_has_token(path: Path, tokens: list[str]) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False
    return any(tok.lower() in text for tok in tokens)


def audit_producer_consumer_contracts(repo_root: str) -> list[dict]:
    """Verify each critical artifact's producer exists and has a live caller.

    Returns broken contracts only; ``[]`` means every artifact is wired.
    """
    root = Path(repo_root)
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
        if not _file_has_token(producer_path, list(contract["producer_tokens"])):
            broken.append({
                "artifact": artifact,
                "producer": producer_rel,
                "reason": "producer_token_missing",
                "detail": f"producer {producer_rel} no longer references {artifact}",
            })
            continue
        caller_ok = False
        caller_detail = ""
        for caller_rel, tokens in contract["callers"]:
            caller_path = _resolve(root, str(caller_rel))
            if caller_path.is_file() and _file_has_token(caller_path, list(tokens)):
                caller_ok = True
                break
            caller_detail = f"caller {caller_rel} missing or does not reference {artifact}"
        if not caller_ok:
            broken.append({
                "artifact": artifact,
                "producer": producer_rel,
                "reason": "caller_missing",
                "detail": caller_detail,
            })
    return broken


def audit_wiring(repo_root: str | None = None) -> dict:
    """Run both Layer-2 checks; ``ok`` only when both are clean."""
    t0 = time.perf_counter()
    root = Path(repo_root) if repo_root else REPO_ROOT
    dead = scan_dead_null_calls(str(root))
    broken = audit_producer_consumer_contracts(str(root))
    files_scanned = 0
    for sub in ("omega_core", "exocortex"):
        directory = root / sub
        if directory.is_dir():
            files_scanned += len(list(directory.glob("*.py")))
    errors = [h for h in dead if h.get("severity") == "error"]
    return {
        "ok": len(errors) == 0 and len(broken) == 0,
        "files_scanned": files_scanned,
        "dead_null_calls": dead,
        "broken_contracts": broken,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
