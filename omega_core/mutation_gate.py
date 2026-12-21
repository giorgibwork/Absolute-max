"""Diff-scoped mutation testing + state-machine liveness proof (Layer 4).

Plain English: a test suite that still passes when production code is
deliberately broken proves nothing. This module generates small, targeted
mutants (flip an env default, flip a boolean return, flip a boundary
comparison, force ``is_anchor = False``) on changed lines, applies each one
inside an isolated symlink-farm worktree under ``$TMPDIR`` — the real repo
file is never written — and re-runs the caller's test command there.

A mutant is KILLED when the test command exits non-zero (the suite noticed
the breakage) and SURVIVED when it still exits 0 (the suite is blind; that
is a finding, not a pass).

The worktree is a symlink farm mirroring the repo root: the mutated file is
the only real copy; everything else is a symlink back to the live repo, so
relative imports and test discovery keep working while ``cwd`` + the first
``PYTHONPATH`` entry both point at the farm, guaranteeing the mutated
module wins import resolution over the live file.

Liveness: both state machines must reach DONE and must reach their bounded
terminal ESCALATED/NEEDS_ARCHITECT_REVIEW state:

* ``omega_core.plan_build_loop`` — in-memory 2-round fail->fix reaches DONE;
* ``omega-persist.js`` — ``autoArmFromPrompt`` on a repo with ``tests/``
  yields a non-empty ``verify_cmd``, ``decide()`` on rc=0 reaches DONE, and
  three identical errors trip the circuit breaker to ESCALATED.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tokenize
from pathlib import Path
from typing import Any

try:
    from .errors import swallow as _swallow
except Exception:  # pragma: no cover - errors module is a leaf, always present
    def _swallow(*_a: Any, **_k: Any) -> None:
        return None


__all__ = [
    "check_state_machine_liveness",
    "generate_line_mutants",
    "lock_spec_hashes",
    "run_mutation_gate",
    "verify_spec_hashes",
]

REPO_ROOT = Path(__file__).resolve().parent.parent
PERSIST_PLUGIN = Path.home() / ".config" / "opencode" / "plugins" / "omega-persist.js"

_ENV_DEFAULT_RE = re.compile(r"(os\.environ\.get\([^)]*?)([\"'])([01])([\"'])(\s*\))")
_COMPARE_FLIP_RE = re.compile(r"(!=|==)(\s*)([\"'])([01])([\"'])")
_BOUNDARY_RE = re.compile(r"(<=|>=|<|>)")
_BOUNDARY_FLIP = {"<=": ">", ">=": "<", ">": "<=", "<": ">="}
_BOOL_RE = re.compile(r"\b(True|False)\b")
_BOOL_FLIP = {"True": "False", "False": "True"}
_ANCHOR_ASSIGN_RE = re.compile(r"(is_anchor\s*=\s*)(True|False)\b")
_ANCHOR_BARE_RE = re.compile(r"(is_anchor\s*=)(\s*)(\S.*)?$")


def _flip_env_default(line: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    def _sub_default(m: re.Match[str]) -> str:
        flipped = "0" if m.group(3) == "1" else "1"
        out.append(("env_default_flip", f"{m.group(2)}{m.group(3)}{m.group(4)}"))
        return f"{m.group(1)}{m.group(2)}{flipped}{m.group(4)}{m.group(5)}"

    new = _ENV_DEFAULT_RE.sub(_sub_default, line)
    if new != line:
        out.append(("env_default_flip", new))
        return [out[-1]]
    # Comparison form: `!= "0"` / `== "1"` on an env-derived value.
    def _sub_cmp(m: re.Match[str]) -> str:
        flipped = "0" if m.group(4) == "1" else "1"
        return f"{m.group(1)}{m.group(2)}{m.group(3)}{flipped}{m.group(5)}"

    new2 = _COMPARE_FLIP_RE.sub(_sub_cmp, line)
    if new2 != line:
        return [("compare_flip", new2)]
    return []


_STRING_TOK_TYPES = {
    getattr(tokenize, name)
    for name in ("STRING", "COMMENT", "FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END")
    if hasattr(tokenize, name)
}


def _tokenize_line_map(source: str) -> dict[int, list[tokenize.TokenInfo]]:
    by_line: dict[int, list[tokenize.TokenInfo]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.start[0] == tok.end[0]:
                by_line.setdefault(tok.start[0], []).append(tok)
    except (SyntaxError, ValueError, tokenize.TokenError):
        pass
    return by_line


def _single_line_tokens(line: str) -> list[tuple[int, str, int, int]]:
    stripped = line.lstrip()
    offset = len(line) - len(stripped)
    out: list[tuple[int, str, int, int]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(stripped).readline):
            if tok.type in (tokenize.ENDMARKER, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT):
                continue
            if tok.start[0] == tok.end[0] == 1:
                out.append((tok.type, tok.string, tok.start[1] + offset, tok.end[1] + offset))
    except (SyntaxError, ValueError, tokenize.TokenError):
        pass
    return out


def _line_mutations(
    line: str,
    *,
    line_tokens: list[tokenize.TokenInfo] | None = None,
) -> list[tuple[str, str]]:
    """All (kind, mutated_line) candidates for one source line, token-aware."""
    if line_tokens is not None:
        toks = [
            (t.type, t.string, t.start[1], t.end[1])
            for t in line_tokens
            if t.type not in (tokenize.ENDMARKER, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
        ]
    else:
        toks = _single_line_tokens(line)

    protected_spans = [
        (s, e) for ttype, _tstr, s, e in toks if ttype in _STRING_TOK_TYPES
    ]

    def _in_protected(col: int) -> bool:
        return any(s <= col < e for s, e in protected_spans)

    results: list[tuple[str, str]] = []
    env_hits = _flip_env_default(line)
    results.extend(env_hits)

    anchor = _ANCHOR_ASSIGN_RE.search(line)
    if anchor is not None and not _in_protected(anchor.start(1)):
        flipped = _BOOL_FLIP[anchor.group(2)]
        results.append(("is_anchor_flip", line[: anchor.start(2)] + flipped + line[anchor.end(2):]))
    elif re.search(r"\bis_anchor\s*=", line):
        m = _ANCHOR_BARE_RE.search(line)
        if m is not None and not _in_protected(m.start()):
            results.append(("is_anchor_flip", line[: m.start()] + "is_anchor = False # mutant"))

    code_toks = [t for t in toks if t[0] not in _STRING_TOK_TYPES]
    has_bool_ctx = any(
        (tt == tokenize.NAME and ts == "return")
        for tt, ts, _s, _e in code_toks
    ) or bool(re.search(r"\b(active|allow_sparing_neon)\s*=", line))
    if has_bool_ctx and anchor is None:
        paren_depth = 0
        for i, (tt, ts, s, e) in enumerate(code_toks):
            if ts in ("(", "[", "{"):
                paren_depth += 1
            elif ts in (")", "]", "}"):
                paren_depth = max(0, paren_depth - 1)
            elif tt == tokenize.NAME and ts in _BOOL_FLIP:
                is_kwarg = (
                    paren_depth > 0
                    and i >= 2
                    and code_toks[i - 1][1] == "="
                    and code_toks[i - 2][0] == tokenize.NAME
                )
                if not is_kwarg:
                    results.append(("bool_flip", line[:s] + _BOOL_FLIP[ts] + line[e:]))
                    break

    # Token-gated boundary flip (OP tokens only; never inside regex strings/comments/arrows).
    for tt, ts, s, e in code_toks:
        if tt == tokenize.OP and ts in _BOUNDARY_FLIP:
            results.append(("boundary_flip", line[:s] + _BOUNDARY_FLIP[ts] + line[e:]))
            break

    # Token-gated empty-string guard flip: `== ""` <-> `!= ""`
    for i in range(len(toks) - 1):
        tt, ts, s, e = toks[i]
        nt, ns, _ns, _ne = toks[i + 1]
        if tt == tokenize.OP and ts in ("==", "!=") and nt == tokenize.STRING and ns in ('""', "''"):
            flipped_op = "!=" if ts == "==" else "=="
            results.append(("noop_guard_flip", line[:s] + flipped_op + line[e:]))
            break

    # Token-gated membership flip: `in` <-> `not in` (excluding `for ... in`)
    has_for = any(tt == tokenize.NAME and ts == "for" for tt, ts, _s, _e in code_toks)
    if not has_for:
        for i, (tt, ts, s, e) in enumerate(code_toks):
            if tt == tokenize.NAME and ts == "in":
                if i > 0 and code_toks[i - 1][0] == tokenize.NAME and code_toks[i - 1][1] == "not":
                    ns = code_toks[i - 1][2]
                    results.append(("membership_flip", line[:ns] + "in" + line[e:]))
                else:
                    results.append(("membership_flip", line[:s] + "not in" + line[e:]))
                break

    # De-duplicate identical mutated lines, preserve order.
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for kind, mutated in results:
        if mutated != line and mutated not in seen:
            seen.add(mutated)
            unique.append((kind, mutated))
    return unique


def _docstring_and_comment_lines(source: str, lines: list[str]) -> set[int]:
    """Line numbers that are docstrings or whole-line comments (never mutate).

    Docstrings are ``ast.Expr`` nodes whose value is ``ast.Constant(str)``
    (module/function/class docstrings and bare string statements); their
    full ``lineno..end_lineno`` span is skipped so text like ``<conv_id>``
    inside a docstring can never spawn a noise mutant. Whole-line comments
    are found via ``tokenize`` COMMENT tokens; trailing comments on code
    lines do not skip the code line itself.
    """
    skip: set[int] = set()
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                start = int(getattr(node, "lineno", 0) or 0)
                end = int(getattr(node, "end_lineno", start) or start)
                for lineno in range(start, end + 1):
                    skip.add(lineno)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                lineno = int(tok.start[0])
                if 1 <= lineno <= len(lines) and lines[lineno - 1].lstrip().startswith("#"):
                    skip.add(lineno)
    except (SyntaxError, ValueError, tokenize.TokenError):
        pass
    return skip


def _multiline_anchor_spans(source: str, lines: list[str]) -> dict[int, tuple[int, str]]:
    """Map multiline ``is_anchor = (...)`` start line -> (end_lineno, indent).

    Located via the ``ast.Assign`` node (``lineno..end_lineno``) so the
    whole parenthesised span can be replaced by one valid line instead of
    orphaning the continuation lines.
    """
    spans: dict[int, tuple[int, str]] = {}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return spans
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "is_anchor" for t in node.targets):
            continue
        start = int(node.lineno)
        end = int(getattr(node, "end_lineno", start) or start)
        if end <= start or not (1 <= start <= len(lines)):
            continue
        first = lines[start - 1]
        indent = first[: len(first) - len(first.lstrip())]
        spans[start] = (end, indent)
    return spans


def generate_line_mutants(
    source: str,
    changed_lines: set[int] | None = None,
    max_mutants: int = 8,
) -> list[dict]:
    """Generate targeted mutants on ``changed_lines`` (or all candidate lines).

    Each mutant: ``{id, line_no, kind, before, after, mutated_source}``.
    ``before``/``after`` are the full original/mutated line text (for a
    multiline anchor span, the full span and its one-line replacement).
    Docstring/comment lines are never mutated, and every candidate mutant
    must pass ``compile(mutated_source, "<mutant>", "exec")`` or it is
    discarded, so only compilable mutants are ever returned.
    """
    text = str(source)
    lines = text.splitlines()
    wanted = set(changed_lines) if changed_lines is not None else None
    skip_lines = _docstring_and_comment_lines(text, lines)
    tok_map = _tokenize_line_map(text)
    anchor_spans = _multiline_anchor_spans(text, lines)
    anchor_interior = {
        lineno
        for start, (end, _indent) in anchor_spans.items()
        for lineno in range(start + 1, end + 1)
    }
    suffix = "\n" if text.endswith("\n") else ""
    cap = max(0, int(max_mutants))
    mutants: list[dict] = []
    for idx, line in enumerate(lines, start=1):
        if len(mutants) >= cap:
            break
        if wanted is not None and idx not in wanted:
            continue
        if idx in skip_lines or idx in anchor_interior:
            continue
        if idx in anchor_spans:
            end, indent = anchor_spans[idx]
            before = "\n".join(lines[idx - 1:end])
            after = f"{indent}is_anchor = False  # mutant"
            mutated_source = "\n".join(lines[: idx - 1] + [after] + lines[end:]) + suffix
            try:
                compile(mutated_source, "<mutant>", "exec")
            except (SyntaxError, IndentationError):
                continue
            mutants.append({
                "id": f"mut_{len(mutants) + 1:03d}",
                "line_no": idx,
                "kind": "is_anchor_flip",
                "before": before,
                "after": after,
                "mutated_source": mutated_source,
            })
            continue
        for kind, mutated_line in _line_mutations(line, line_tokens=tok_map.get(idx)):
            if len(mutants) >= cap:
                break
            mutated_lines = list(lines)
            mutated_lines[idx - 1] = mutated_line
            mutated_source = "\n".join(mutated_lines) + suffix
            try:
                compile(mutated_source, "<mutant>", "exec")
            except (SyntaxError, IndentationError):
                continue
            mutants.append({
                "id": f"mut_{len(mutants) + 1:03d}",
                "line_no": idx,
                "kind": kind,
                "before": line,
                "after": mutated_line,
                "mutated_source": mutated_source,
            })
    return mutants


_SYMLINK_DIRS = {
    ".git", ".venv", "venv", "node_modules", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", "legacy", "docs",
}


def _farm(src_dir: Path, dst_dir: Path, rel_parts: list[str], mutated_source: str | None) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    head = rel_parts[0] if rel_parts else None
    try:
        entries = sorted(src_dir.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        _swallow("mutation_gate_farm_list", exc, hot=True)
        return
    for entry in entries:
        if entry.name == "__pycache__":
            continue
        dst = dst_dir / entry.name
        try:
            if head is not None and entry.name == head and len(rel_parts) == 1 and entry.is_file():
                if mutated_source is not None:
                    dst.write_text(mutated_source, encoding="utf-8")
                else:
                    shutil.copy2(entry, dst)
            elif head is not None and entry.name == head and len(rel_parts) > 1 and entry.is_dir():
                _farm(entry, dst, rel_parts[1:], mutated_source)
            elif entry.is_dir():
                if entry.name in _SYMLINK_DIRS or entry.name.startswith("."):
                    dst.symlink_to(entry, target_is_directory=True)
                else:
                    _farm(entry, dst, [], None)
            elif entry.suffix == ".py":
                shutil.copy2(entry, dst)
            else:
                dst.symlink_to(entry, target_is_directory=False)
        except OSError as exc:
            _swallow("mutation_gate_farm_link", exc, hot=True)


def _infer_root(target: Path, cwd: str | None) -> tuple[Path, list[str]]:
    if cwd:
        root = Path(cwd).expanduser().resolve()
        try:
            rel = target.resolve().relative_to(root)
            return root, list(rel.parts)
        except ValueError:
            pass
    resolved = target.resolve()
    for ancestor in [resolved.parent, *resolved.parents]:
        if (ancestor / "omega_core").is_dir() or (ancestor / "pyproject.toml").is_file():
            try:
                return ancestor, list(resolved.relative_to(ancestor).parts)
            except ValueError:
                break
    return resolved.parent, [resolved.name]


def run_mutation_gate(
    target_file: str,
    test_cmd: str,
    *,
    changed_lines: set[int] | None = None,
    max_mutants: int = 4,
    timeout_s: int = 45,
    cwd: str | None = None,
) -> dict:
    """Apply each mutant in an isolated ``$TMPDIR`` farm and re-run ``test_cmd``.

    The real ``target_file`` on disk is never modified. KILLED = test command
    exits non-zero under the mutant; SURVIVED = still exits 0. A syntax
    error in test stderr marks the mutant INVALID (never KILLED), because a
    broken mutant proves nothing about the suite.
    """
    t0 = time.perf_counter()
    tmp_base = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    target = Path(target_file).expanduser()
    if not target.is_absolute():
        target = (Path(cwd).expanduser() if cwd else Path.cwd()) / target
    try:
        original_source = target.read_text(encoding="utf-8")
    except OSError as exc:
        _swallow("mutation_gate_read_target", exc, hot=True)
        return {
            "ok": False, "killed": 0, "survived": 0, "total": 0, "kill_rate_pct": 0.0,
            "survivors": [], "error": f"{type(exc).__name__}: {exc}",
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    mutants = generate_line_mutants(original_source, changed_lines, max_mutants)
    root, rel_parts = _infer_root(target, cwd)

    def _run_in_farm(farm_id: str, mut_src: str | None) -> tuple[int, str]:
        scratch = tmp_base / f"omega_mut_{farm_id}_{os.getpid()}"
        rc = 127
        stderr_text = ""
        try:
            if scratch.exists():
                shutil.rmtree(scratch, ignore_errors=True)
            _farm(root, scratch, rel_parts if mut_src is not None else [], mut_src)
            repo_root = Path(__file__).resolve().parent.parent
            old_pp = os.environ.get("PYTHONPATH", "")
            base_pp = f"{scratch}:{root}"
            pythonpath = base_pp if root.resolve() != repo_root else base_pp + (f":{old_pp}" if old_pp else "")
            farm_home = scratch / ".omega_mut_home"
            farm_home.mkdir(parents=True, exist_ok=True)
            env = {
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": pythonpath,
                "OMEGA_HOME": str(farm_home),
            }
            try:
                proc = subprocess.run(
                    str(test_cmd), shell=True, cwd=str(scratch), env=env,
                    capture_output=True, text=True, timeout=int(timeout_s),
                )
                rc = int(proc.returncode)
                stderr_text = proc.stderr or ""
            except subprocess.TimeoutExpired as exc:
                rc = 124
                raw_stderr = exc.stderr
                stderr_text = (
                    raw_stderr.decode("utf-8", "ignore")
                    if isinstance(raw_stderr, (bytes, bytearray))
                    else str(raw_stderr or "")
                )
                _swallow("mutation_gate_test_timeout", exc, hot=True)
            except OSError as exc:
                rc = 127
                _swallow("mutation_gate_test_spawn", exc, hot=True)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        return rc, stderr_text

    base_rc, base_err = _run_in_farm("baseline", None)
    if base_rc != 0:
        return {
            "ok": False, "killed": 0, "invalid": 0, "survived": 0, "total": 0,
            "kill_rate_pct": 0.0, "baseline_rc": base_rc,
            "error": f"baseline_failed_rc_{base_rc}: {base_err[:300]}",
            "survivors": [], "mutants": [],
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    killed = 0
    invalid = 0
    survivors: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for mutant in mutants:
        rc, stderr_text = _run_in_farm(str(mutant["id"]), str(mutant["mutated_source"]))
        if "SyntaxError:" in stderr_text or "IndentationError:" in stderr_text:
            verdict = "INVALID"
        else:
            verdict = "KILLED" if (rc or 0) != 0 else "SURVIVED"
        summary = {
            "id": mutant["id"], "line_no": mutant["line_no"], "kind": mutant["kind"],
            "before": mutant["before"], "after": mutant["after"],
            "rc": rc, "verdict": verdict,
        }
        summaries.append(summary)
        if verdict == "KILLED":
            killed += 1
        elif verdict == "INVALID":
            invalid += 1
            survivors.append(summary)
        else:
            survivors.append(summary)
    total = len(mutants)
    survived = total - killed
    return {
        "ok": survived == 0 and total > 0,
        "killed": killed,
        "invalid": invalid,
        "survived": survived,
        "total": total,
        "kill_rate_pct": round(100.0 * killed / total, 1) if total else 0.0,
        "survivors": survivors,
        "mutants": summaries,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _check_plan_build_loop_liveness() -> dict[str, Any]:
    """START -> DONE reachable in 2 rounds; bounded -> NEEDS_ARCHITECT_REVIEW."""
    from omega_core.plan_build_loop import BuildPlan, execute_plan_build_loop

    details: dict[str, Any] = {"done_reachable": False, "escalated_reachable": False, "bounded": False}
    try:
        with tempfile.TemporaryDirectory(prefix="omega_liveness_done_") as td:
            base = Path(td)
            calls: list[str] = []

            def coder_fn(spec_text: str, model: str) -> dict[str, Any]:
                calls.append(model)
                (base / "demo.py").write_text(
                    f"VALUE = {1 if len(calls) == 1 else 42}\n", encoding="utf-8"
                )
                return {"ok": True, "model": model}

            def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:
                text = (base / "demo.py").read_text(encoding="utf-8")
                return (0, "ok") if "VALUE = 42" in text else (1, "AssertionError")

            plan = BuildPlan(
                goal="liveness done", target_files=["demo.py"],
                spec="VALUE = 42", verify_cmd="verify-demo",
            )
            done = execute_plan_build_loop(
                plan, cwd=td, max_rounds=2, coder_fn=coder_fn, verify_fn=verify_fn,
            )
            details["done_status"] = done.get("status")
            details["done_rounds"] = done.get("rounds")
            details["done_reachable"] = bool(done.get("ok") and done.get("status") == "DONE")
    except Exception as exc:
        _swallow("mutation_liveness_done", exc, hot=True)
        details["done_error"] = f"{type(exc).__name__}: {exc}"
    try:
        with tempfile.TemporaryDirectory(prefix="omega_liveness_esc_") as td:
            base = Path(td)

            def coder_bad(spec_text: str, model: str) -> dict[str, Any]:
                (base / "demo.py").write_text("VALUE = 1\n", encoding="utf-8")
                return {"ok": True, "model": model}

            def verify_bad(cmd: str, timeout: int) -> tuple[int, str]:
                return 1, "AssertionError: still wrong"

            plan = BuildPlan(
                goal="liveness escalated", target_files=["demo.py"],
                spec="VALUE = 42", verify_cmd="verify-demo",
            )
            esc = execute_plan_build_loop(
                plan, cwd=td, max_rounds=2, coder_fn=coder_bad, verify_fn=verify_bad,
            )
            details["escalated_status"] = esc.get("status")
            details["escalated_rounds"] = esc.get("rounds")
            details["escalated_reachable"] = esc.get("status") == "NEEDS_ARCHITECT_REVIEW"
            details["bounded"] = int(esc.get("rounds") or 0) == 2
    except Exception as exc:
        _swallow("mutation_liveness_escalated", exc, hot=True)
        details["escalated_error"] = f"{type(exc).__name__}: {exc}"
    details["ok"] = bool(details["done_reachable"] and details["escalated_reachable"] and details["bounded"])
    return details


def _check_persist_js_liveness(repo_root: Path) -> dict[str, Any]:
    """node harness: autoArm -> verify_cmd, decide rc=0 -> DONE, 3x error -> ESCALATED."""
    details: dict[str, Any] = {"done_reachable": False, "escalated_reachable": False, "bounded": False}
    plugin = PERSIST_PLUGIN
    if not plugin.is_file():
        details["error"] = f"persist plugin missing: {plugin}"
        details["ok"] = False
        return details
    tmp_base = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    harness = tmp_base / f"omega_persist_harness_{os.getpid()}.mjs"
    harness_src = (
        f"import {{ autoArmFromPrompt, decide }} from {json.dumps(plugin.as_uri())};\n"
        "const cwd = process.argv[2];\n"
        "const arm = autoArmFromPrompt('/persist fix the failing tests', 'sess1', 1000, cwd);\n"
        "const st0 = (arm && arm.state) ? arm.state : {};\n"
        "const doneRes = decide({ ...st0 }, {}, 1001, () => ({ rc: 0, out: 'ok' }));\n"
        "let st = { ...st0 };\n"
        "let esc = null;\n"
        "for (let i = 0; i < 5; i++) {\n"
        "  const d = decide(st, {}, 1002 + i, () => ({ rc: 1, out: 'AssertionError boom 42 /some/path/x' }));\n"
        "  if (d.action === 'finish') { esc = d; break; }\n"
        "  st.pass_num = d.pass; st.last_error_norm = d.norm; st.same_error_count = d.same;\n"
        "}\n"
        "console.log(JSON.stringify({ action: arm && arm.action, verify_cmd: st0.verify_cmd || '', "
        "done_mode: doneRes && doneRes.mode, esc_mode: esc && esc.mode, esc_same: esc && esc.same }));\n"
    )
    try:
        harness.write_text(harness_src, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(harness), str(repo_root)],
            capture_output=True, text=True, timeout=30, cwd=str(repo_root),
        )
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip().startswith("{")]
        payload: dict[str, Any] = {}
        if lines:
            try:
                payload = json.loads(lines[-1])
            except json.JSONDecodeError as exc:
                _swallow("mutation_liveness_js_parse", exc, hot=True)
                payload = {}
        details["action"] = payload.get("action")
        details["verify_cmd"] = payload.get("verify_cmd")
        details["done_mode"] = payload.get("done_mode")
        details["esc_mode"] = payload.get("esc_mode")
        details["esc_same"] = payload.get("esc_same")
        details["rc"] = int(proc.returncode)
        details["done_reachable"] = payload.get("done_mode") == "DONE"
        details["escalated_reachable"] = payload.get("esc_mode") == "ESCALATED"
        details["bounded"] = bool(payload.get("esc_same")) and int(payload.get("esc_same") or 0) <= 3
        details["verify_cmd_nonempty"] = bool(payload.get("verify_cmd"))
    except Exception as exc:
        _swallow("mutation_liveness_js", exc, hot=True)
        details["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            harness.unlink(missing_ok=True)
        except OSError as exc:
            _swallow("mutation_liveness_js_cleanup", exc, hot=True)
    details["ok"] = bool(
        details["done_reachable"] and details["escalated_reachable"]
        and details["bounded"] and details.get("verify_cmd_nonempty")
    )
    return details


def check_state_machine_liveness() -> dict:
    """Verify START->DONE reachability and bounded ESCALATED termination for both machines."""
    t0 = time.perf_counter()
    plan_check = _check_plan_build_loop_liveness()
    js_check = _check_persist_js_liveness(REPO_ROOT)
    return {
        "ok": bool(plan_check.get("ok") and js_check.get("ok")),
        "machines": {
            "plan_build_loop": plan_check,
            "omega_persist_js": js_check,
        },
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


# ---------------------------------------------------------------------------
# #8 CuVerFlo Immutable Spec Lock (arXiv:2612.29125)
# ---------------------------------------------------------------------------
_SPEC_MISSING_SENTINEL = "MISSING"


def lock_spec_hashes(paths: Any) -> dict[str, Any]:
    """Compute SHA-256 hashes of locked test/spec files (anti-reward-hacking lock)."""
    if isinstance(paths, (str, os.PathLike)):
        items = [paths]
    else:
        items = list(paths or [])
    locked: dict[str, str] = {}
    for raw in items:
        p = Path(os.path.expanduser(str(raw))).resolve()
        key = str(p)
        if p.is_file():
            h = hashlib.sha256()
            with p.open("rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            locked[key] = h.hexdigest()
        else:
            locked[key] = _SPEC_MISSING_SENTINEL
    return locked


def verify_spec_hashes(lock_map: dict[str, Any]) -> dict[str, Any]:
    """Verify locked test/spec files were not tampered with before trusting a pass."""
    hashes = lock_map.get("hashes") if isinstance(lock_map, dict) and isinstance(lock_map.get("hashes"), dict) else lock_map
    if not isinstance(hashes, dict):
        return {
            "ok": False,
            "verified": False,
            "error": "INVALID_LOCK_MAP",
            "checked": 0,
            "total": 0,
            "tampered": [],
            "missing": [],
            "changed": [],
        }
    tampered: list[str] = []
    missing: list[str] = []
    changed: list[dict[str, Any]] = []
    for raw_path, expected in hashes.items():
        p = Path(os.path.expanduser(str(raw_path))).resolve()
        if not p.is_file():
            missing.append(str(p))
            tampered.append(str(p))
            continue
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        actual = h.hexdigest()
        if str(expected) != actual:
            tampered.append(str(p))
            changed.append({"path": str(p), "expected": str(expected), "actual": actual})
    total = len(hashes)
    ok = bool(total > 0 and not tampered)
    return {
        "ok": ok,
        "verified": ok,
        "checked": total - len(missing),
        "total": total,
        "tampered": tampered,
        "changed": changed,
        "missing": missing,
    }
