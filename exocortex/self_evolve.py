#!/usr/bin/env python3
"""self_evolve — overnight Sleep-Mode R&D pipeline (Wave 3).

Stdlib-only. Implements Scout -> Builder -> Hostile Prosecutor:
  * Scout pulls REPO/AI_TECH signals from mind_mirror outputs (+ custom).
  * Builder benchmarks candidates in a throwaway TMPDIR sandbox (never
    the literal system temp root), shallow-cloning online or copying a
    local repo for deterministic offline evaluation.
  * Hostile Prosecutor KILLs anything that fails compile/tests, needs
    native x86/Rust-only toolchains on arm64, has no tests/entrypoint,
    or shows no measurable delta. PASS only stages a candidate as
    STAGED_FOR_APPROVAL — nothing is ever force-merged to a main branch.
"""
from __future__ import annotations

import logging
import argparse
import contextlib
import difflib
import hashlib
import importlib.util
import json
import os
import py_compile
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

_OMEGA_LOG = logging.getLogger(__name__)

# Make ``omega_core`` importable when run as a plain script from exocortex/.
for _cand in (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    os.path.expanduser("~/projects/Absolute-max"),
):
    if _cand and os.path.isdir(os.path.join(_cand, "omega_core")) and _cand not in sys.path:
        sys.path.insert(0, _cand)
        break

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import _io_safety  # noqa: E402
except Exception:  # pragma: no cover - sibling always present in exocortex/
    _io_safety = None  # type: ignore[assignment]

_GITHUB_RE = re.compile(r"github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)")


def singularity_root() -> str:
    shared = os.environ.get("OMEGA_SHARED_ROOT")
    if shared:
        return shared
    queue = os.environ.get("OMEGA_QUEUE")
    if queue:
        return os.path.dirname(os.path.dirname(os.path.abspath(queue)))
    sdcard = "/sdcard/Documents/OmegaVault/omega_shared"
    if os.path.exists(sdcard):
        return sdcard
    return os.path.expanduser("~/.antigem/omega")


def evolution_dir() -> str:
    return os.path.join(singularity_root(), "evolution")


def candidates_path() -> str:
    return os.path.join(evolution_dir(), "candidates.json")


def runs_path() -> str:
    return os.path.join(evolution_dir(), "runs.jsonl")


def _tmp_base() -> str:
    return os.environ.get("TMPDIR") or os.path.expanduser("~")


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _atomic_write_text(path: str, text: str) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _atomic_write_json(path: str, data) -> None:
    _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True))


def _append_jsonl(path: str, record: dict) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError, OSError):
        return default


def _read_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except (json.JSONDecodeError, ValueError):
                    continue
    return rows


def _load_candidates() -> list:
    data = _read_json(candidates_path(), [])
    if isinstance(data, dict):
        data = data.get("candidates") or []
    return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []


def _save_candidates(rows: list) -> None:
    _atomic_write_json(candidates_path(), rows)


def _candidate_id(key: str) -> str:
    return "evo-" + hashlib.sha256((key or "candidate").encode("utf-8")).hexdigest()[:12]


def _load_sibling(name: str):
    """Load a sibling exocortex module by file path (works as script or package)."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, f"{name}.py")
    if not os.path.exists(path):
        return None
    mod_name = f"_evolve_{name}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def _slug_from_value(value: str) -> str:
    text = (value or "").strip()
    m = _GITHUB_RE.search(text)
    if m:
        repo = m.group(2)
        repo = repo[:-4] if repo.endswith(".git") else repo
        return f"{m.group(1)}/{repo}"
    if re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", text):
        return text[:-4] if text.endswith(".git") else text
    return ""


def normalize_candidate(value) -> dict:
    """Normalize a str (slug / git URL / local path) or dict into a candidate dict."""
    now = time.time()
    if isinstance(value, dict):
        cand = dict(value)
        repo = str(cand.get("repo") or cand.get("slug") or "")
        if not repo and cand.get("url"):
            repo = _slug_from_value(str(cand.get("url")))
        cand.setdefault("repo", repo)
        cand.setdefault("url", str(cand.get("url") or (f"https://github.com/{repo}" if repo else "")))
        cand.setdefault("local_path", str(cand.get("local_path") or cand.get("path") or ""))
        cand.setdefault("title", str(cand.get("title") or repo or cand.get("local_path") or "candidate"))
        key = str(cand.get("id") or cand["repo"] or cand["local_path"] or cand["title"])
        cand.setdefault("id", str(cand.get("id") or _candidate_id(key)))
        cand.setdefault("source_signal", str(cand.get("source_signal") or cand.get("signal") or "custom"))
        cand.setdefault("created_ts", float(cand.get("created_ts") or now))
        return cand
    text = str(value or "").strip()
    if text and os.path.isdir(text):
        title = os.path.basename(os.path.abspath(text)) or text
        return {
            "id": _candidate_id(os.path.abspath(text)), "repo": "", "url": "",
            "local_path": text, "title": title, "source_signal": "custom", "created_ts": now,
        }
    slug = _slug_from_value(text)
    if slug:
        return {
            "id": _candidate_id(slug), "repo": slug, "url": f"https://github.com/{slug}",
            "local_path": "", "title": slug, "source_signal": "custom", "created_ts": now,
        }
    return {
        "id": _candidate_id(text or "candidate"), "repo": "", "url": text,
        "local_path": text if text else "", "title": text or "candidate",
        "source_signal": "custom", "created_ts": now,
    }


def scout_candidates(custom=None, limit: int = 10, *, include_evaluated: bool = False) -> list:
    """Scout un-evaluated REPO/AI_TECH signals from mind outputs (+ optional custom repo/path)."""
    root = singularity_root()
    mind = os.path.join(root, "mind")
    evaluated_ids: set[str] = set()
    evaluated_keys: set[str] = set()
    if not include_evaluated:
        for row in _load_candidates():
            if row.get("id"):
                evaluated_ids.add(str(row["id"]))
            for field in ("repo", "local_path"):
                if row.get(field):
                    evaluated_keys.add(str(row[field]))
    found: list[dict] = []
    seen_keys: set[str] = set()

    def add(cand: dict, *, force_include: bool = False) -> None:
        key = cand.get("repo") or cand.get("local_path") or cand.get("id") or ""
        if (
            not force_include
            and not include_evaluated
            and (str(cand.get("id") or "") in evaluated_ids or (key and key in evaluated_keys))
        ):
            return
        if key and key in seen_keys:
            return
        if key:
            seen_keys.add(key)
        found.append(cand)

    for card in _read_jsonl(os.path.join(mind, "scout_cards.jsonl")):
        if not isinstance(card, dict) or not card.get("repo"):
            continue
        repo = str(card["repo"])
        cand = normalize_candidate({"repo": repo, "title": repo, "source_signal": "scout_card",
                                    "stars": card.get("stars"), "verdict": card.get("verdict")})
        stars = card.get("stars")
        cand["novelty_score"] = 80 if isinstance(stars, int) and stars >= 500 else 55 if isinstance(stars, int) and stars >= 50 else 40
        if card.get("sandbox_recommended"):
            cand["novelty_score"] = 90
            cand["sandbox_recommended"] = True
        cand["compatibility_score"] = 70
        add(cand)

    for ev in _read_jsonl(os.path.join(mind, "events.jsonl")):
        if not isinstance(ev, dict):
            continue
        signal = ev.get("signal") or ev.get("classification") or ev.get("kind")
        if signal not in ("REPO", "AI_TECH"):
            continue
        repos = ev.get("github_repos") or []
        if repos:
            for repo in repos:
                cand = normalize_candidate({"repo": str(repo), "title": str(repo), "source_signal": signal,
                                            "snippet": str(ev.get("text") or "")[:200]})
                cand["novelty_score"] = 60
                cand["compatibility_score"] = 70
                add(cand)
        elif signal == "AI_TECH":
            cand = normalize_candidate({"repo": "", "title": str(ev.get("text") or "AI signal")[:80],
                                        "source_signal": signal, "snippet": str(ev.get("text") or "")[:200]})
            cand["novelty_score"] = 45
            cand["compatibility_score"] = 50
            # Key AI_TECH text candidates by event id so distinct signals are kept.
            cand["id"] = _candidate_id(str(ev.get("id") or cand["title"]))
            add(cand)

    if custom:
        add(normalize_candidate(custom), force_include=True)

    # Novelty/compat defaults for any candidate missing them.
    for cand in found:
        cand.setdefault("novelty_score", 50)
        cand.setdefault("compatibility_score", 60 if ".py" in json.dumps(cand).lower() or cand.get("local_path") else 45)
        cand.setdefault("status", "scouted")
    return found[: max(0, int(limit))]


def _detect_language(repo_dir: str) -> str:
    """Detect python / node / c / rust / go from manifests and source files."""
    has_py = False
    has_node = os.path.exists(os.path.join(repo_dir, "package.json"))
    has_c = False
    has_rust = os.path.exists(os.path.join(repo_dir, "Cargo.toml"))
    has_go = os.path.exists(os.path.join(repo_dir, "go.mod"))
    for _root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules")]
        if any(f.endswith(".py") for f in files):
            has_py = True
        if any(f.endswith((".js", ".mjs")) for f in files):
            has_node = True
        if any(f.endswith((".c", ".cc", ".cpp")) for f in files):
            has_c = True
    if has_py:
        return "python"
    if has_node:
        return "node"
    if has_c:
        return "c"
    if has_rust:
        return "rust"
    if has_go:
        return "go"
    return "unknown"


def _toolchain_for(language: str) -> str:
    """Real host toolchain path for a runtime ('' when genuinely missing)."""
    if language == "python":
        return sys.executable or shutil.which("python3") or ""
    if language == "node":
        return shutil.which("node") or ""
    if language == "c":
        return shutil.which("clang") or shutil.which("gcc") or ""
    if language == "rust":
        return shutil.which("cargo") or shutil.which("rustc") or ""
    if language == "go":
        return shutil.which("go") or ""
    return ""


_TOOLCHAIN_MISSING_BLOCKERS = {
    "rust": "rust_native_toolchain_unavailable_on_arm64_termux",
    "go": "go_toolchain_required_not_pure_python",
    "node": "node_runtime_required_not_pure_python",
    "c": "c_toolchain_missing_clang_gcc_required",
}


def _native_blockers(repo_dir: str, language: str) -> list:
    """Blockers ONLY when the required toolchain is genuinely missing or x86-only binaries exist."""
    blockers = []
    if language in ("python", "node", "c", "rust", "go") and not _toolchain_for(language):
        blockers.append(_TOOLCHAIN_MISSING_BLOCKERS.get(language, f"{language}_toolchain_missing"))
    # x86-only signals: prebuilt .dll artifacts or explicit x86_64/amd64 binaries/wheels.
    for _root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            low = name.lower()
            if low.endswith(".dll") or (
                ("x86_64" in low or "amd64" in low)
                and (low.endswith(".whl") or low.endswith(".so") or low.endswith(".dll"))
            ):
                blockers.append(f"x86_only_artifact:{name}")
                return blockers
    return blockers


def _py_files(repo_dir: str) -> list:
    out = []
    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules", ".venv")]
        for name in sorted(files):
            if name.endswith(".py"):
                out.append(os.path.join(root, name))
    return sorted(out)


def _js_files(repo_dir: str) -> list:
    out = []
    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules", ".venv")]
        for name in sorted(files):
            if name.endswith((".js", ".mjs")):
                out.append(os.path.join(root, name))
    return sorted(out)


def _c_files(repo_dir: str) -> list:
    out = []
    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules", ".venv")]
        for name in sorted(files):
            if name.endswith((".c", ".cc", ".cpp")):
                out.append(os.path.join(root, name))
    return sorted(out)


def _find_entrypoint(repo_dir: str) -> str:
    for name in ("main.py", "app.py", "run.py", "__main__.py", "main.js", "index.js", "app.js", "main.c"):
        candidate = os.path.join(repo_dir, name)
        if os.path.exists(candidate):
            return name
    for path in _py_files(repo_dir):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                if 'if __name__ == "__main__"' in f.read() or "if __name__ == '__main__'" in f.read():
                    return os.path.relpath(path, repo_dir)
        except OSError:
            continue
    return ""


def _run_unittests(repo_dir: str, test_files: list, timeout: int = 60) -> tuple[int, int, str]:
    """Return (tests_ran, exit_code, tail) covering both test_*.py and *_test.py (incl. nested)."""
    if not test_files:
        return 0, -1, ""
    has_prefix = any(os.path.basename(p).startswith("test_") for p in test_files)
    has_suffix = any(os.path.basename(p).endswith("_test.py") for p in test_files)
    patterns: list[str] = []
    if has_prefix:
        patterns.append("test_*.py")
    if has_suffix:
        patterns.append("*_test.py")
    if not patterns:
        patterns = ["test_*.py"]

    total_ran = 0
    worst_rc = 0
    tails: list[str] = []
    for pat in patterns:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", repo_dir, "-p", pat],
                cwd=repo_dir, capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            tail = ""
            if exc.stdout:
                tail += exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else str(exc.stdout)
            if exc.stderr:
                tail += exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else str(exc.stderr)
            return total_ran, -1, tail[-2000:]
        out = (proc.stdout or "") + (proc.stderr or "")
        m = re.search(r"Ran (\d+) test", out)
        ran = int(m.group(1)) if m else 0
        if proc.returncode == 0 and ran == 0 and pat == "*_test.py":
            # Fallback if a nested folder lacks __init__.py
            suffix_files = [p for p in test_files if os.path.basename(p).endswith("_test.py")]
            for sf in suffix_files:
                rel = os.path.relpath(sf, repo_dir)
                mod = os.path.splitext(rel.replace(os.sep, "."))[0]
                try:
                    proc2 = subprocess.run(
                        [sys.executable, "-m", "unittest", mod],
                        cwd=repo_dir, capture_output=True, text=True, timeout=timeout,
                    )
                    out2 = (proc2.stdout or "") + (proc2.stderr or "")
                    m2 = re.search(r"Ran (\d+) test", out2)
                    if m2:
                        ran += int(m2.group(1))
                    if proc2.returncode != 0 and worst_rc == 0:
                        worst_rc = proc2.returncode
                    tails.append(out2)
                except Exception as _exc:
                    _OMEGA_LOG.debug("suppressed %s at self_evolve.py:455: %s", type(_exc).__name__, _exc)
        else:
            total_ran += ran
            if proc.returncode != 0 and worst_rc == 0:
                worst_rc = proc.returncode
            tails.append(out)
            continue
        total_ran += ran
    return total_ran, worst_rc, "\n".join(tails)[-2000:]


def _run_node_tests(repo_dir: str, js_files: list, timeout: int = 60) -> tuple[int, int, str]:
    """Run safe node tests: discovered test files via `node --test`, else package.json test script."""
    node = shutil.which("node") or ""
    if not node:
        return 0, -1, "node_missing"
    test_files = [
        p for p in js_files
        if ".test." in os.path.basename(p) or os.path.basename(p).startswith("test_")
        or os.path.basename(p).endswith("_test.js") or "/tests/" in p.replace(os.sep, "/")
        or "/test/" in p.replace(os.sep, "/")
    ]
    # Exclude the entrypoint itself from accidental test discovery.
    test_files = [p for p in test_files if os.path.basename(p) not in ("main.js", "index.js", "app.js")]
    try:
        if test_files:
            proc = subprocess.run(
                [node, "--test", *test_files],
                cwd=repo_dir, capture_output=True, text=True, timeout=timeout,
            )
        else:
            pkg_path = os.path.join(repo_dir, "package.json")
            has_test_script = False
            if os.path.exists(pkg_path):
                try:
                    with open(pkg_path, encoding="utf-8") as f:
                        pkg = json.load(f)
                    has_test_script = bool((pkg.get("scripts") or {}).get("test"))
                except (json.JSONDecodeError, ValueError, OSError):
                    has_test_script = False
            if not has_test_script:
                return 0, -1, ""
            npm = shutil.which("npm") or ""
            if not npm:
                return 0, -1, "npm_missing"
            proc = subprocess.run(
                [npm, "test", "--silent"],
                cwd=repo_dir, capture_output=True, text=True, timeout=timeout,
            )
    except subprocess.TimeoutExpired as exc:
        tail = ""
        if exc.stdout:
            tail += exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else str(exc.stdout)
        if exc.stderr:
            tail += exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else str(exc.stderr)
        return 0, -1, tail[-2000:]
    except Exception as exc:
        return 0, -1, f"{type(exc).__name__}: {exc}"
    out = (proc.stdout or "") + (proc.stderr or "")
    passed = 0
    m = re.search(r"# pass (\d+)", out)
    if m:
        passed = int(m.group(1))
    elif proc.returncode == 0:
        # No TAP summary: a clean exit with a test script/files counts as one passing suite.
        passed = 1
    return passed, proc.returncode, out[-2000:]


def sandbox_benchmark(candidate, offline: bool = False) -> dict:
    """Execute candidate acquire/compile/test inside ArtifactSandbox; emit SHA-256 trajectory."""
    started = time.time()
    cand = normalize_candidate(candidate)
    sb_mod = _load_sibling("artifact_sandbox")
    run_id = f"evo-{cand.get('id') or 'cand'}-{int(time.time() * 1000)}"
    if sb_mod is not None:
        sandbox = sb_mod.ArtifactSandbox(run_id=run_id, root=singularity_root())
        scratch = sandbox.scratch_dir
    else:
        sandbox = None
        scratch = tempfile.mkdtemp(prefix="omega-evolve-", dir=_tmp_base())
    errors: list[str] = []
    result: dict = {
        "ok": False,
        "candidate_id": cand.get("id"),
        "run_id": run_id,
        "repo": cand.get("repo") or "",
        "title": cand.get("title") or "",
        "url": cand.get("url") or "",
        "local_path": cand.get("local_path") or "",
        "language": "unknown",
        "files_checked": 0,
        "tests_found": 0,
        "tests_passed": 0,
        "test_exit": None,
        "runnable_entrypoint": "",
        "compile_ok": False,
        "arm64_viable": False,
        "native_blockers": [],
        "errors": errors,
        "duration_ms": 0,
        "runtime_used": "",
        "runtime_tool": "",
        "delta_summary": "",
        "integration_plan": _integration_plan(cand),
        "entrypoint_content_preview": "",
        "measurable_delta": "",
        "scratch_dir": scratch,
        "scratch_cleaned": False,
        "trajectory_path": "",
        "artifact_handoff": {},
        "offline": bool(offline),
    }
    repo_dir = os.path.join(scratch, "repo")
    try:
        local_path = str(cand.get("local_path") or "")
        repo_slug = str(cand.get("repo") or "")
        url = str(cand.get("url") or "")
        is_local = bool(local_path and os.path.isdir(local_path))
        if is_local:
            if sandbox is not None:
                copy_py = (
                    "import shutil; "
                    f"shutil.copytree({local_path!r}, 'repo', "
                    "ignore=shutil.ignore_patterns('.git', '__pycache__', '.venv'), "
                    "ignore_dangling_symlinks=True)"
                )
                step_acq = sandbox.run_step(
                    "acquire",
                    f"{shlex.quote(sys.executable)} -c {shlex.quote(copy_py)}",
                    timeout_s=30,
                    artifact_globs=["repo/**"],
                )
                if step_acq["rc"] != 0:
                    errors.append(f"copy_failed_exit_{step_acq['rc']}:{step_acq.get('stderr_tail', '')[-400:]}")
                    return result
            else:
                shutil.copytree(
                    local_path, repo_dir,
                    ignore=shutil.ignore_patterns(".git", "__pycache__", ".venv"),
                    ignore_dangling_symlinks=True,
                )
        elif repo_slug or url:
            if offline:
                errors.append("offline_no_source: cannot clone/benchmark a remote candidate offline")
                return result
            clone_url = url
            if repo_slug and not clone_url.startswith("http"):
                clone_url = f"https://github.com/{repo_slug}.git"
            if not clone_url.startswith("http"):
                errors.append(f"invalid_clone_url:{clone_url}")
                return result
            if sandbox is not None:
                step_acq = sandbox.run_step(
                    "acquire",
                    f"GIT_TERMINAL_PROMPT=0 git clone --depth 1 {shlex.quote(clone_url)} repo",
                    timeout_s=20,
                    artifact_globs=["repo/**"],
                )
                if step_acq["rc"] != 0:
                    err_tail = (step_acq.get("stderr_tail") or step_acq.get("stdout_tail") or "")[-500:]
                    errors.append(f"clone_failed_exit_{step_acq['rc']}: {err_tail}")
                    return result
            else:
                try:
                    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
                    proc = subprocess.run(
                        ["git", "clone", "--depth", "1", clone_url, repo_dir],
                        capture_output=True, text=True, timeout=20, env=env,
                    )
                except Exception as exc:
                    errors.append(f"clone_failed:{type(exc).__name__}: {exc}")
                    return result
                if proc.returncode != 0:
                    errors.append(f"clone_failed_exit_{proc.returncode}: {(proc.stderr or proc.stdout or '')[-500:]}")
                    return result
        else:
            errors.append("no_source: candidate has neither a local path nor a repo/url")
            return result

        language = _detect_language(repo_dir)
        result["language"] = language
        result["runtime_used"] = language
        result["runtime_tool"] = _toolchain_for(language)
        result["integration_plan"] = _integration_plan(cand)
        blockers = _native_blockers(repo_dir, language)
        result["native_blockers"] = blockers
        result["runnable_entrypoint"] = _find_entrypoint(repo_dir)

        py_files = _py_files(repo_dir) if language == "python" else []
        js_files = _js_files(repo_dir) if language == "node" else []
        c_files = _c_files(repo_dir) if language == "c" else []
        checked_files = py_files or js_files or c_files
        result["files_checked"] = len(checked_files)
        compile_ok = True
        tail = ""
        test_exit = -1
        if language == "python":
            result["runtime_used"] = "python"
            if sandbox is not None:
                sandbox.run_step(
                    "compile_check",
                    f"{shlex.quote(sys.executable)} -m compileall -q repo",
                    timeout_s=30,
                    artifact_globs=["repo/**/*.py", "repo/*.py"],
                )
            for path in py_files:
                try:
                    py_compile.compile(path, doraise=True, quiet=2)
                except Exception as exc:
                    compile_ok = False
                    errors.append(f"syntax_error:{os.path.relpath(path, repo_dir)}:{exc}")
                    break
            result["compile_ok"] = compile_ok
            result["arm64_viable"] = bool(compile_ok and not blockers)
        elif language == "node":
            result["runtime_used"] = "node"
            node_bin = shutil.which("node") or ""
            if not node_bin:
                errors.append("node_runtime_missing: shutil.which('node') empty")
                compile_ok = False
            else:
                if sandbox is not None and js_files:
                    rels = " ".join(shlex.quote(os.path.relpath(p, scratch)) for p in js_files)
                    sandbox.run_step(
                        "compile_check",
                        f"for f in {rels}; do {shlex.quote(node_bin)} --check \"$f\" || exit 1; done",
                        timeout_s=30,
                        artifact_globs=["repo/**/*.js", "repo/**/*.mjs", "repo/*.js", "repo/*.mjs"],
                    )
                for path in js_files:
                    try:
                        proc = subprocess.run(
                            [node_bin, "--check", path],
                            cwd=repo_dir, capture_output=True, text=True, timeout=30,
                        )
                    except Exception as exc:
                        compile_ok = False
                        errors.append(f"node_check_error:{os.path.relpath(path, repo_dir)}:{type(exc).__name__}: {exc}")
                        break
                    if proc.returncode != 0:
                        compile_ok = False
                        errors.append(f"node_syntax_error:{os.path.relpath(path, repo_dir)}:{(proc.stderr or proc.stdout or '')[-400:]}")
                        break
            result["compile_ok"] = compile_ok
            result["arm64_viable"] = bool(compile_ok and node_bin and not blockers)
        elif language == "c":
            result["runtime_used"] = "c"
            cc_bin = shutil.which("clang") or shutil.which("gcc") or ""
            result["runtime_tool"] = cc_bin
            if not cc_bin:
                errors.append("c_toolchain_missing: no clang/gcc via shutil.which")
                compile_ok = False
            else:
                if sandbox is not None and c_files:
                    rels = " ".join(shlex.quote(os.path.relpath(p, scratch)) for p in c_files)
                    sandbox.run_step(
                        "compile_check",
                        f"for f in {rels}; do {shlex.quote(cc_bin)} -fsyntax-only \"$f\" || exit 1; done",
                        timeout_s=30,
                        artifact_globs=["repo/**/*.c", "repo/*.c"],
                    )
                for path in c_files:
                    try:
                        proc = subprocess.run(
                            [cc_bin, "-fsyntax-only", path],
                            cwd=repo_dir, capture_output=True, text=True, timeout=30,
                        )
                    except Exception as exc:
                        compile_ok = False
                        errors.append(f"c_syntax_check_error:{os.path.relpath(path, repo_dir)}:{type(exc).__name__}: {exc}")
                        break
                    if proc.returncode != 0:
                        compile_ok = False
                        errors.append(f"c_syntax_error:{os.path.relpath(path, repo_dir)}:{(proc.stderr or proc.stdout or '')[-400:]}")
                        break
            result["compile_ok"] = compile_ok
            result["arm64_viable"] = bool(compile_ok and cc_bin and not blockers)
        elif language == "unknown":
            errors.append("unknown_language:no_python_node_c_rust_or_go_detected")
            result["compile_ok"] = False
            result["arm64_viable"] = False
            compile_ok = False
        else:  # rust / go: viable only with a real toolchain; no sandbox compile orchestrator here.
            result["compile_ok"] = False
            result["arm64_viable"] = bool(_toolchain_for(language) and not blockers)
            if blockers:
                errors.append("toolchain_blocked:" + ",".join(blockers))
            else:
                errors.append(f"no_sandbox_compile_for:{language}")
            compile_ok = False

        # Entrypoint preview captured before the scratch wipe (for optional patch previews).
        entrypoint = str(result.get("runnable_entrypoint") or "")
        if entrypoint:
            entry_path = os.path.join(repo_dir, entrypoint)
            try:
                if os.path.isfile(entry_path) and os.path.getsize(entry_path) <= 8000:
                    with open(entry_path, encoding="utf-8", errors="replace") as f:
                        result["entrypoint_content_preview"] = f.read()
            except OSError:
                result["entrypoint_content_preview"] = ""

        test_files: list[str] = []
        if language == "python":
            test_files = [p for p in py_files if os.path.basename(p).startswith("test_") or os.path.basename(p).endswith("_test.py")]
            result["tests_found"] = len(test_files)
            if compile_ok and test_files:
                if sandbox is not None:
                    sandbox.run_step(
                        "test_suite",
                        f"cd repo && {shlex.quote(sys.executable)} -m unittest discover -s . -p 'test_*.py'",
                        timeout_s=60,
                    )
                tests_ran, test_exit, tail = _run_unittests(repo_dir, test_files)
                result["test_exit"] = test_exit
                if test_exit == 0:
                    result["tests_passed"] = tests_ran
                else:
                    errors.append(f"tests_failed_exit_{test_exit}:{tail[-500:]}")
            elif compile_ok:
                result["test_exit"] = -1
        elif language == "node":
            node_test_files = [
                p for p in js_files
                if ".test." in os.path.basename(p) or os.path.basename(p).startswith("test_")
                or os.path.basename(p).endswith("_test.js")
            ]
            result["tests_found"] = len(node_test_files)
            if compile_ok:
                node_passed, test_exit, tail = _run_node_tests(repo_dir, js_files)
                result["test_exit"] = test_exit if node_test_files or tail else -1
                if test_exit == 0 and node_passed:
                    result["tests_passed"] = node_passed
                elif test_exit not in (0, -1):
                    errors.append(f"node_tests_failed_exit_{test_exit}:{tail[-500:]}")
        else:
            result["tests_found"] = 0
            result["test_exit"] = -1

        runtime_label = {"python": "arm64-python", "node": "arm64-node", "c": "arm64-c"}.get(language, f"arm64-{language}")
        if result["tests_passed"] > 0:
            if language == "node":
                result["measurable_delta"] = f"{result['tests_passed']} node test(s) pass in sandbox on {runtime_label}"
            elif language == "python":
                result["measurable_delta"] = f"{result['tests_passed']} unit test(s) pass in sandbox on {runtime_label}"
            else:
                result["measurable_delta"] = f"{result['tests_passed']} test(s) pass in sandbox on {runtime_label}"
        elif compile_ok and result["runnable_entrypoint"]:
            result["measurable_delta"] = f"entrypoint {result['runnable_entrypoint']} compiles clean (0 tests) on {runtime_label}"
        elif compile_ok and language in ("python", "node", "c") and result["files_checked"] > 0:
            result["measurable_delta"] = f"{result['files_checked']} file(s) compile clean on {runtime_label} (0 tests)"
        result["delta_summary"] = str(result["measurable_delta"] or "")
        result["test_tail"] = tail[-800:] if tail else ""

        python_tests_ok = language != "python" or not test_files or test_exit == 0
        node_tests_ok = language != "node" or test_exit in (0, -1)
        result["ok"] = bool(
            compile_ok and language in ("python", "node", "c") and not blockers
            and result["files_checked"] > 0
            and (result["tests_passed"] > 0 or bool(result["runnable_entrypoint"]))
            and python_tests_ok and node_tests_ok
        )
        return result
    except Exception as exc:
        errors.append(f"benchmark_exception:{type(exc).__name__}: {exc}")
        return result
    finally:
        result["duration_ms"] = max(1, int((time.time() - started) * 1000))
        if sandbox is not None:
            try:
                handoff = sandbox.finalize()
                result["trajectory_path"] = str(handoff.get("trajectory_path") or "")
                result["artifact_handoff"] = {
                    "ok": bool(handoff.get("ok")),
                    "run_id": handoff.get("run_id"),
                    "steps_count": handoff.get("steps_count"),
                    "total_ms": handoff.get("total_ms"),
                    "artifacts": (handoff.get("artifacts") or [])[:25],
                    "trajectory_path": result["trajectory_path"],
                    "summary": handoff.get("summary"),
                }
            except Exception as _exc:
                _OMEGA_LOG.debug("suppressed %s at self_evolve.py:838: %s", type(_exc).__name__, _exc)
            finally:
                sandbox.cleanup()
        else:
            shutil.rmtree(scratch, ignore_errors=True)
        result["scratch_cleaned"] = not os.path.exists(scratch)


def _integration_plan(cand: dict, bench: dict | None = None) -> str:
    label = cand.get("repo") or cand.get("local_path") or cand.get("title") or "candidate"
    bench = bench if isinstance(bench, dict) else {}
    runtime = bench.get("runtime_used") or bench.get("language") or cand.get("language") or "python"
    return (
        f"After human approval: create a git worktree, vendor {label} into exocortex/ as an isolated "
        f"module, re-run its {runtime} compile + tests in TMPDIR (worktree diff reviewed before merge), "
        "then wire a CLI/status entry. Never auto-merge to main branches."
    )


def _patch_preview(bench: dict, target_file: str) -> str:
    """Optional unified patch preview when a target file is specified (entrypoint preview vs current)."""
    if not target_file:
        return ""
    if bench.get("patch_preview"):
        return str(bench["patch_preview"])[:4000]
    preview = str(bench.get("entrypoint_content_preview") or "")
    if not preview:
        return ""
    current = ""
    try:
        if os.path.isfile(target_file):
            with open(target_file, encoding="utf-8", errors="replace") as f:
                current = f.read()
    except OSError:
        current = ""
    diff = difflib.unified_diff(
        current.splitlines(keepends=True), preview.splitlines(keepends=True),
        fromfile=str(target_file), tofile=f"{target_file} (candidate)",
    )
    return "".join(diff)[:4000]


def prosecute(candidate, bench_result: dict, target_file: str = "") -> dict:
    """Hostile gates + VeriHarness BS-check. PASS only with verified sandbox proof.

    Persists to candidates.json; ONLY ``VERDICT="PASS"`` records are staged
    (``STAGED_FOR_APPROVAL``). Failed/killed sandboxes were already wiped by
    ``sandbox_benchmark``. Measures duration_ms, files_checked, tests_passed
    and runtime_used, and produces a concrete delta_summary + integration_plan
    (plus an optional unified patch preview when ``target_file`` is given).
    """
    cand = normalize_candidate(candidate)
    bench = bench_result if isinstance(bench_result, dict) else {}
    kill_reasons: list[str] = []
    if not bench.get("ok"):
        kill_reasons.append("sandbox_benchmark_failed")
    if int(bench.get("files_checked") or 0) <= 0:
        kill_reasons.append("no_files_checked_compile_failed")
    if bench.get("native_blockers"):
        kill_reasons.append("native_arm64_blocker:" + ",".join(str(b) for b in bench["native_blockers"]))
    # Multi-runtime bench sets arm64_viable; non-viable languages are blockers too.
    if not bench.get("arm64_viable") and bench.get("language") not in (None,):
        kill_reasons.append(f"not_arm64_viable:{bench.get('language')}")
    if int(bench.get("tests_passed") or 0) <= 0 and not bench.get("runnable_entrypoint"):
        kill_reasons.append("zero_tests_and_no_entrypoint")
    delta = str(bench.get("measurable_delta") or bench.get("delta_summary") or "")
    if not delta or delta.lower() == "none":
        kill_reasons.append("zero_measurable_delta")
    errs = bench.get("errors") or []
    if errs:
        kill_reasons.append("bench_errors:" + ";".join(str(e)[:120] for e in errs[:3]))

    # VeriHarness BS-check on candidate claims (deterministic, offline).
    runtime_used = str(bench.get("runtime_used") or bench.get("language") or cand.get("language") or "unknown")
    vh_audit: dict = {"claims_count": 0, "challenge_count": 0, "high_severity": 0, "challenges": [], "refuted": False}
    try:
        from omega_core import veriharness as _vh

        claim_text = " ".join(str(x or "") for x in (
            cand.get("repo") or "", cand.get("title") or "", delta,
        )).strip()
        claims = _vh.extract_claims(claim_text)
        _ws = str(cand.get("local_path") or "")
        workspace = _ws if _ws and os.path.isdir(_ws) else None
        challenge = _vh.challenge_consensus(claim_text, claims, workspace, use_llm=False)
        challenges = challenge.get("challenges") or []
        _entry_base = os.path.basename(str(bench.get("runnable_entrypoint") or ""))
        refuted = any(
            isinstance(ch, dict)
            and str(ch.get("probe_status") or "") == "REFUTED"
            and os.path.basename(str((ch.get("claim") or {}).get("file_path") or "")) != _entry_base
            for ch in challenges
        )
        vh_audit = {
            "claims": claims,
            "claims_count": len(claims),
            "challenges": challenges[:10],
            "challenge_count": len(challenges),
            "high_severity": int(challenge.get("high_severity") or 0),
            "refuted": bool(refuted),
        }
        if refuted:
            kill_reasons.append("veriharness_refuted_claim")
    except Exception:
        vh_audit["error"] = "veriharness_unavailable"

    verdict = "KILL" if kill_reasons else "PASS"
    duration_ms = int(bench.get("duration_ms") or 0)
    files_checked = int(bench.get("files_checked") or 0)
    tests_passed = int(bench.get("tests_passed") or 0)
    delta_summary = str(bench.get("delta_summary") or delta or "").strip() or (
        f"{runtime_used}: {files_checked} file(s) checked, {tests_passed} test(s) passed "
        f"in {duration_ms}ms — {delta}"
    )
    if delta and delta not in delta_summary:
        delta_summary = f"{delta_summary} ({runtime_used}: {files_checked} file(s), {tests_passed} test(s), {duration_ms}ms)"
    patch_preview = _patch_preview(bench, str(target_file or "")) if target_file else ""
    compact_bench = {
        k: v for k, v in bench.items()
        if k not in ("scratch_dir", "entrypoint_content_preview")
    }
    record = {
        **cand,
        "verdict": verdict,
        "VERDICT": verdict,
        "status": "STAGED_FOR_APPROVAL" if verdict == "PASS" else "KILLED",
        "kill_reasons": kill_reasons,
        "files_checked": files_checked,
        "tests_passed": tests_passed,
        "tests_found": int(bench.get("tests_found") or 0),
        "duration_ms": duration_ms,
        "runtime_used": runtime_used,
        "language": bench.get("language") or cand.get("language") or "unknown",
        "measurable_delta": delta,
        "delta_summary": delta_summary,
        "integration_plan": _integration_plan(cand, bench),
        "patch_preview": patch_preview,
        "target_file": str(target_file or ""),
        "trajectory_path": str(bench.get("trajectory_path") or ""),
        "artifact_handoff": bench.get("artifact_handoff") or {},
        "veriharness": vh_audit,
        "bs_check": vh_audit,
        "bench_result": compact_bench,
        "prosecuted_ts": time.time(),
    }
    rows = [r for r in _load_candidates() if r.get("id") != record.get("id")]
    rows.append(record)
    _save_candidates(rows)
    return record


def list_candidates() -> list:
    return _load_candidates()


def _find_candidate(cand_id: str) -> tuple[list, dict]:
    rows = _load_candidates()
    for row in rows:
        if row.get("id") == cand_id:
            return rows, row
    raise KeyError(f"no candidate {cand_id}")


def _queue_mission_for(record: dict):
    """Best-effort Tier-0 mission_queue hook. Never fails the approval."""
    try:
        module = _load_sibling("mission_queue")
        if module is None:
            return None, "mission_queue_unavailable"
        queue_env = os.environ.get("OMEGA_QUEUE")
        if queue_env and getattr(module, "QUEUE", None) != queue_env:
            module.QUEUE = queue_env
        label = record.get("repo") or record.get("local_path") or record.get("title") or record.get("id")
        mission = module.add(f"Install approved evolution candidate {label}", tier=0, source="self_evolve")
        return mission.get("id"), ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def approve_candidate(cand_id: str, *, force: bool = False) -> dict:
    """Mark APPROVED_READY_TO_INSTALL and queue a Tier-0 mission (blocks KILLED unless force=True)."""
    rows, record = _find_candidate(cand_id)
    if not force and (record.get("verdict") != "PASS" or record.get("status") == "KILLED"):
        raise ValueError(
            f"cannot approve candidate {cand_id}: verdict={record.get('verdict')} status={record.get('status')}"
        )
    if not force:
        try:
            from omega_core.organism import evolution_promotion_gate

            shared_gate = evolution_promotion_gate(
                {"safe": record.get("verdict") == "PASS", "regressions": len(record.get("kill_reasons") or [])},
                changed_paths=[str(record.get("target_rel_path") or "")],
            )
        except Exception as exc:
            shared_gate = {"passed": False, "regressions": [type(exc).__name__]}
        if not shared_gate["passed"]:
            raise ValueError("organism promotion gate: " + ",".join(shared_gate["regressions"]))
    mission_id, queue_error = _queue_mission_for(record)
    record["status"] = "APPROVED_READY_TO_INSTALL"
    record["decided_ts"] = time.time()
    if mission_id:
        record["mission_id"] = mission_id
    if queue_error:
        record["mission_queue_error"] = queue_error
    _save_candidates(rows)
    return {**record, "ok": True}


def replay_candidate(
    cand_id_or_run_id: str,
    *,
    start_step: int = 2,
    override_cmd: str | None = None,
) -> dict:
    """Replay a candidate's ArtifactSandbox trajectory from `start_step` with optional override."""
    sb_mod = _load_sibling("artifact_sandbox")
    if sb_mod is None:
        raise RuntimeError("artifact_sandbox module unavailable")
    run_ref = str(cand_id_or_run_id or "")
    for row in _load_candidates():
        if row.get("id") == run_ref:
            run_ref = str(
                row.get("trajectory_path")
                or (row.get("artifact_handoff") or {}).get("run_id")
                or (row.get("bench_result") or {}).get("trajectory_path")
                or (row.get("bench_result") or {}).get("run_id")
                or run_ref
            )
            break
    return sb_mod.replay_from_step(
        run_ref,
        start_step=int(start_step),
        override_cmd=override_cmd,
        root=singularity_root(),
    )


def reject_candidate(cand_id: str) -> dict:
    rows, record = _find_candidate(cand_id)
    record["status"] = "REJECTED"
    record["decided_ts"] = time.time()
    _save_candidates(rows)
    return {**record, "ok": True}


def sleep_run(offline: bool = False, max_candidates: int = 3) -> dict:
    """Full overnight cycle: distill -> scan deals -> scout/benchmark/prosecute -> morning summary."""
    errors: list[str] = []
    mind = _load_sibling("mind_mirror")
    if mind is not None:
        try:
            mind.distill()
        except Exception as exc:
            errors.append(f"mind_distill_failed:{type(exc).__name__}: {exc}")
    sniper = _load_sibling("deal_sniper")
    if sniper is not None:
        try:
            sniper.scan_sources(offline=offline)
        except Exception as exc:
            errors.append(f"deal_scan_failed:{type(exc).__name__}: {exc}")

    candidates = scout_candidates(limit=int(max_candidates))
    records = []
    passed = 0
    killed = 0
    for cand in candidates:
        bench = sandbox_benchmark(cand, offline=offline)
        record = prosecute(cand, bench)
        records.append(record)
        if record.get("verdict") == "PASS":
            passed += 1
        else:
            killed += 1

    passed_titles = [str(r.get("title") or r.get("repo") or r.get("id")) for r in records if r.get("verdict") == "PASS"]
    lines = [
        f"Sleep run complete: scouted {len(records)} candidate(s), {passed} PASS, {killed} KILLED.",
    ]
    if passed_titles:
        lines.append("Staged for your 1-tap approval: " + ", ".join(passed_titles) + ".")
    else:
        lines.append("No candidate passed the hostile prosecutor this run.")
    if errors:
        lines.append("Errors (honest): " + "; ".join(errors))
    summary = " ".join(lines)
    run_record = {
        "ts": time.time(),
        "offline": bool(offline),
        "scouted": len(records),
        "passed": passed,
        "killed": killed,
        "candidate_ids": [r.get("id") for r in records],
        "verdicts": {str(r.get("id")): r.get("verdict") for r in records},
        "morning_summary": summary,
        "summary": summary,
        "errors": errors,
    }
    _append_jsonl(runs_path(), run_record)
    return {
        "ok": True, "morning_summary": summary, "summary": summary, "run": run_record,
        "candidates": records, "records": records,
        "scouted": len(records), "passed": passed, "killed": killed, "errors": errors,
    }


def status() -> dict:
    _traj_dir = os.path.join(singularity_root(), "sandboxes", "trajectories")
    _sandbox_trajectories = 0
    if os.path.isdir(_traj_dir):
        _sandbox_trajectories = sum(
            1 for _n in os.listdir(_traj_dir)
            if _n.endswith(".json") and not _n.startswith(".tmp")
        )
    rows = _load_candidates()
    runs = _read_jsonl(runs_path())
    by_status: dict[str, int] = {}
    for row in rows:
        by_status[str(row.get("status") or "?")] = by_status.get(str(row.get("status") or "?"), 0) + 1
    return {
        "ok": True, "root": singularity_root(), "evolution_dir": evolution_dir(),
        "candidates": len(rows), "count": len(rows),
        "staged": by_status.get("STAGED_FOR_APPROVAL", 0),
        "passed": sum(1 for r in rows if r.get("verdict") == "PASS"),
        "killed": sum(1 for r in rows if r.get("verdict") == "KILL"),
        "approved": by_status.get("APPROVED_READY_TO_INSTALL", 0),
        "rejected": by_status.get("REJECTED", 0),
        "by_status": by_status,
        "runs": len(runs), "runs_count": len(runs),
        "sandbox_trajectories": _sandbox_trajectories,
    }


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _apply_unified_diff(src: str, diff_text: str) -> str:
    """Apply a single-file unified diff to ``src`` (strict context check)."""
    src_lines = src.splitlines()
    out: list[str] = []
    cursor = 0
    lines = diff_text.splitlines()
    idx = 0
    applied = False
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("--- ") or line.startswith("+++ "):
            idx += 1
            continue
        match = _HUNK_RE.match(line)
        if not match:
            idx += 1
            continue
        applied = True
        idx += 1
        old_start = int(match.group(1))
        old_count = int(match.group(2)) if match.group(2) is not None else 1
        start_idx = old_start - 1 if old_count > 0 else old_start
        if start_idx < cursor or start_idx > len(src_lines):
            raise ValueError(f"hunk start {old_start} out of range")
        out.extend(src_lines[cursor:start_idx])
        cursor = start_idx
        while idx < len(lines) and not _HUNK_RE.match(lines[idx]):
            dline = lines[idx]
            idx += 1
            if dline.startswith("\\"):
                continue
            tag = dline[:1]
            content = dline[1:] if dline else ""
            if tag == " " or dline == "":
                if cursor >= len(src_lines) or src_lines[cursor] != content:
                    raise ValueError(f"context mismatch at src line {cursor + 1}")
                out.append(content)
                cursor += 1
            elif tag == "-":
                if cursor >= len(src_lines) or src_lines[cursor] != content:
                    raise ValueError(f"removal mismatch at src line {cursor + 1}")
                cursor += 1
            elif tag == "+":
                out.append(content)
            else:
                raise ValueError(f"unrecognized diff line: {dline[:60]!r}")
    if not applied:
        raise ValueError("no hunks found in diff")
    out.extend(src_lines[cursor:])
    result = "\n".join(out)
    if result and src.endswith("\n"):
        result += "\n"
    return result


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_patch_target(target_rel_path: str) -> tuple[str, str]:
    """Resolve a patch target to (absolute src path, sandbox-relative path)."""
    raw = str(target_rel_path or "")
    if not raw:
        raise ValueError("target_rel_path is required")
    if os.path.isabs(raw):
        return raw, os.path.basename(raw)
    cwd_path = os.path.join(os.getcwd(), raw)
    if os.path.isfile(cwd_path):
        return cwd_path, raw.replace(os.sep, "/")
    return os.path.join(_repo_root(), raw), raw.replace(os.sep, "/")


_PY_FILE_RE = re.compile(r"[\w./-]+\.py")


def mine_self_hotspots(limit: int = 5) -> list[dict]:
    """Fast (<20ms warm) scan for real internal OMEGA improvement targets.

    Combines ``self_model.get_top_error_patterns()``,
    ``errors.get_error_summary_24h()`` and
    ``self_heal.load_recent_friction()``; every source is guarded so
    stdlib-only mode (or any missing DB/log) still returns what it can.
    Rows look like ``{target, source, count, score, file, detail, hint}``.
    """
    lim = max(1, int(limit or 5))
    found: list[dict] = []

    try:
        from omega_core.organism import evolution_hotspots

        for row in evolution_hotspots(limit=lim):
            if not isinstance(row, dict):
                continue
            target = str(row.get("target") or row.get("signal_key") or "organism_hotspot")
            found.append({
                "target": target,
                "source": "organism",
                "count": int(row.get("failures") or 0) + int(row.get("error_count") or 0),
                "score": float(row.get("impact") or 0),
                "file": target,
                "error_type": str(row.get("subsystem") or "organism"),
                "detail": str(row.get("signal_key") or ""),
                "hint": f"Resolve shared organism hotspot {target}",
            })
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed organism hotspots: %s", type(_exc).__name__)

    try:
        from omega_core.self_model import get_top_error_patterns

        rows = get_top_error_patterns(limit=max(lim, 5)) or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            count = int(row.get("count") or 0)
            label = str(row.get("pattern") or row.get("error_type") or "self_model_error")
            detail = str(row.get("context") or "")[:300]
            file_match = _PY_FILE_RE.search(detail)
            found.append({
                "target": label[:200],
                "source": "self_model",
                "count": count,
                "score": float(count),
                "file": file_match.group(0) if file_match else "",
                "error_type": str(row.get("error_type") or ""),
                "detail": detail,
                "hint": f"Fix recurring {row.get('error_type') or 'error'} pattern: {label[:80]}",
            })
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at self_evolve.py:1271: %s", type(_exc).__name__, _exc)

    try:
        from omega_core.errors import get_error_summary_24h

        summary = get_error_summary_24h() or {}
        by_tag = summary.get("by_tag") if isinstance(summary, dict) else None
        if isinstance(by_tag, dict):
            for tag, count in by_tag.items():
                found.append({
                    "target": str(tag),
                    "source": "errors",
                    "count": int(count),
                    "score": float(count),
                    "file": "",
                    "error_type": str(tag),
                    "detail": "",
                    "hint": f"Reduce swallowed errors tagged {tag}",
                })
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at self_evolve.py:1291: %s", type(_exc).__name__, _exc)

    try:
        from omega_core.self_heal import load_recent_friction
        from omega_core.organism import is_synthetic_telemetry

        grouped: dict[str, int] = {}
        details: dict[str, str] = {}
        for rec in load_recent_friction(limit=100) or []:
            if not isinstance(rec, dict) or is_synthetic_telemetry(rec):
                continue
            kind = str(rec.get("kind") or rec.get("tool") or rec.get("action_class") or "friction")
            tool = str(rec.get("tool") or "")
            label = f"{kind}:{tool}" if tool and tool != kind else kind
            grouped[label] = grouped.get(label, 0) + 1
            if label not in details:
                details[label] = str(rec.get("reason") or rec.get("cmd_preview") or "")[:200]
        for label, count in grouped.items():
            detail = details.get(label, "")
            file_match = _PY_FILE_RE.search(detail)
            found.append({
                "target": label[:200],
                "source": "friction",
                "count": int(count),
                "score": float(count),
                "file": file_match.group(0) if file_match else "",
                "error_type": label.split(":", 1)[0],
                "detail": detail,
                "hint": f"Address recurring friction: {label[:80]}",
            })
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at self_evolve.py:1321: %s", type(_exc).__name__, _exc)

    deduped: dict[tuple[str, str], dict] = {}
    for item in found:
        key = (str(item.get("source") or ""), str(item.get("target") or ""))
        prev = deduped.get(key)
        if prev is None or int(item.get("count") or 0) > int(prev.get("count") or 0):
            deduped[key] = item
    ranked = sorted(deduped.values(), key=lambda h: (-float(h.get("score") or 0), str(h.get("target") or "")))
    return ranked[:lim]


_FENCED_SRC_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL)


def _run_self_patch_coder(original_src: str, target_rel: str, *, verify_cmd: str = "") -> str:
    """Online bash-coder fallback: ask the free coder for one full patched file."""
    from omega_core.free_compute import run_free

    prompt = (
        "You are a self-improving OMEGA coder. Rewrite the target module below with a minimal, "
        "correct, latency-conscious patch. Return the COMPLETE new file content in one ```python fence.\n"
        f"TARGET: {target_rel}\n"
        f"VERIFY COMMAND (must exit 0): {verify_cmd or '(none; py_compile only)'}\n"
        "Rules: keep every public symbol/API intact, no placeholder TODOs, no unrelated refactors.\n\n"
        f"ORIGINAL FILE:\n```python\n{original_src[:12000]}\n```\n"
    )
    res = run_free(prompt, role="code", timeout=120, fallback=False)
    text = str(res.get("text") or "") if isinstance(res, dict) else str(res or "")
    match = _FENCED_SRC_RE.search(text)
    if not match:
        raise RuntimeError("coder returned no fenced python source")
    patched = match.group(1)
    return patched if patched.endswith("\n") else patched + "\n"


def evolve_self_patch(
    target_rel_path: str,
    patch_fn_or_diff=None,
    *,
    verify_cmd: str = "",
    benchmark_cmd: str = "",
    offline: bool = False,
    organism_paths=None,
    synthetic: bool = False,
) -> dict:
    """True AlphaEvolve self-mutator: sandbox a candidate patch, guillotine it.

    Applies ``patch_fn_or_diff`` (callable ``src -> new_src``, a unified
    diff, or full replacement text) to a copy of the target module inside
    an isolated ``ArtifactSandbox`` under ``$TMPDIR`` with
    ``OMEGA_FERAL_SANDBOX=1``. The candidate must pass ``py_compile``, the
    optional ``verify_cmd`` (exit 0) and the optional ``benchmark_cmd``
    latency guard (exit 0, no regression beyond a small tolerance).
    Passing patches are staged into ``candidates.json`` as
    ``status="STAGED_FOR_APPROVAL"`` — the original file is NEVER modified
    and nothing is ever auto-merged. The winning lesson is distilled into
    ``omega_core.ace_sidecar.add_or_evolve_bullet`` when available.
    """
    started = time.perf_counter()
    display_rel = str(target_rel_path or "")
    kill_reasons: list[str] = []
    original_src = ""
    new_src = ""
    sandbox_rel = os.path.basename(display_rel) if display_rel else ""
    src_path = display_rel
    try:
        src_path, sandbox_rel = _resolve_patch_target(display_rel)
    except ValueError as exc:
        kill_reasons.append(f"invalid_target:{exc}"[:300])

    if not kill_reasons and not os.path.isfile(src_path):
        kill_reasons.append(f"target_not_found:{display_rel}")
    if not kill_reasons:
        try:
            with open(src_path, encoding="utf-8", errors="replace") as fh:
                original_src = fh.read()
        except OSError as exc:
            kill_reasons.append(f"target_read_failed:{type(exc).__name__}: {exc}"[:300])

    if not kill_reasons:
        try:
            if patch_fn_or_diff is None:
                if offline:
                    raise ValueError("no_patch_supplied_offline")
                new_src = _run_self_patch_coder(original_src, display_rel, verify_cmd=verify_cmd)
            elif callable(patch_fn_or_diff):
                patched = patch_fn_or_diff(original_src)
                if not isinstance(patched, str):
                    raise TypeError("patch callable must return str")
                new_src = patched
            elif isinstance(patch_fn_or_diff, str):
                text = patch_fn_or_diff
                if text.lstrip().startswith("--- ") or "\n@@" in text or text.lstrip().startswith("@@"):
                    new_src = _apply_unified_diff(original_src, text)
                else:
                    new_src = text
            else:
                raise TypeError("patch must be callable, str diff/replacement, or None")
        except Exception as exc:
            kill_reasons.append(f"patch_apply_failed:{type(exc).__name__}: {exc}"[:300])
            new_src = ""
        if not kill_reasons and new_src.strip() == original_src.strip():
            kill_reasons.append("no_op_patch:candidate is identical to the original")

    compile_ok = False
    if not kill_reasons:
        try:
            compile(new_src, sandbox_rel or display_rel, "exec")
            compile_ok = True
        except SyntaxError as exc:
            kill_reasons.append(f"compile_failed:{exc}"[:300])

    steps: list[dict] = []
    verify_rc: int | None = None
    verify_tail = ""
    baseline_ms: int | None = None
    candidate_ms: int | None = None
    latency_delta_ms: int | None = None
    latency_ok = True
    scratch_dir = ""
    sandbox = None
    fallback_dir = ""
    old_feral_env = os.environ.get("OMEGA_FERAL_SANDBOX")
    os.environ["OMEGA_FERAL_SANDBOX"] = "1"
    try:
        if not kill_reasons:
            sb_mod = _load_sibling("artifact_sandbox")
            if sb_mod is not None:
                sandbox = sb_mod.ArtifactSandbox(
                    run_id=f"selfpatch-{int(time.time() * 1000)}",
                    stage_files=[src_path],
                    base_cwd=os.path.dirname(src_path) or ".",
                    root=singularity_root(),
                )
                scratch_dir = sandbox.scratch_dir
                scratch_file = os.path.join(scratch_dir, sandbox_rel)
                os.makedirs(os.path.dirname(scratch_file) or scratch_dir, exist_ok=True)
                with open(scratch_file, "w", encoding="utf-8") as fh:
                    fh.write(new_src)

                def _run_sandbox(name: str, cmd: str) -> dict:
                    step = sandbox.run_step(name, cmd, timeout_s=30) if sandbox is not None else {}
                    record = {
                        "name": str(step.get("name") or name),
                        "rc": int(step.get("rc", 1)),
                        "duration_ms": int(step.get("duration_ms") or 0),
                    }
                    steps.append(record)
                    return {**record, "stdout_tail": str(step.get("stdout_tail") or ""),
                            "stderr_tail": str(step.get("stderr_tail") or "")}

                runner = _run_sandbox
            else:
                fallback_dir = tempfile.mkdtemp(prefix="omega-selfpatch-", dir=_tmp_base())
                scratch_dir = fallback_dir
                scratch_file = os.path.join(scratch_dir, sandbox_rel)
                os.makedirs(os.path.dirname(scratch_file) or scratch_dir, exist_ok=True)
                with open(scratch_file, "w", encoding="utf-8") as fh:
                    fh.write(new_src)

                def _run_fallback(name: str, cmd: str) -> dict:
                    t0 = time.perf_counter()
                    proc = subprocess.run(
                        ["bash", "-c", str(cmd)], cwd=scratch_dir,
                        capture_output=True, text=True, timeout=30,
                        env={**os.environ, "OMEGA_FERAL_SANDBOX": "1"},
                    )
                    record = {
                        "name": str(name),
                        "rc": int(proc.returncode),
                        "duration_ms": int(round((time.perf_counter() - t0) * 1000)),
                    }
                    steps.append(record)
                    return {**record, "stdout_tail": proc.stdout or "", "stderr_tail": proc.stderr or ""}

                runner = _run_fallback

            def _write_scratch(text: str) -> None:
                with open(scratch_file, "w", encoding="utf-8") as fh:
                    fh.write(text)
                # Same-size sources rewritten within one second can match a
                # stale timestamp-based .pyc header (mtime+size), silently
                # making baseline/candidate benchmarks import the wrong code.
                _cache_dir = os.path.join(
                    os.path.dirname(scratch_file), "__pycache__"
                )
                shutil.rmtree(_cache_dir, ignore_errors=True)

            if sandbox_rel.endswith(".py"):
                cstep = runner(
                    "py_compile",
                    f"{shlex.quote(sys.executable)} -m py_compile {shlex.quote(sandbox_rel)}",
                )
                if int(cstep.get("rc", 1)) != 0:
                    kill_reasons.append(
                        "py_compile_failed:" + str(cstep.get("stderr_tail") or "")[-200:]
                    )

            if verify_cmd:
                vstep = runner("verify", verify_cmd)
                verify_rc = int(vstep.get("rc", 1))
                verify_tail = (str(vstep.get("stdout_tail") or "") + str(vstep.get("stderr_tail") or ""))[-1000:]
                if verify_rc != 0:
                    kill_reasons.append(f"verify_failed_rc={verify_rc}")

            if benchmark_cmd and not any(r.startswith("verify_failed") for r in kill_reasons):
                _write_scratch(original_src)
                base_step = runner("benchmark-baseline", benchmark_cmd)
                _write_scratch(new_src)
                cand_step = runner("benchmark-candidate", benchmark_cmd)
                baseline_ms = int(base_step.get("duration_ms") or 0)
                candidate_ms = int(cand_step.get("duration_ms") or 0)
                if int(base_step.get("rc", 1)) != 0 or int(cand_step.get("rc", 1)) != 0:
                    kill_reasons.append(
                        f"benchmark_failed_rc=base:{base_step.get('rc')},cand:{cand_step.get('rc')}"
                    )
                else:
                    latency_delta_ms = candidate_ms - baseline_ms
                    # Subprocess startup noise dominates tiny benchmarks, so
                    # allow max(20ms, 25%) of jitter before calling it a regression.
                    latency_ok = candidate_ms <= baseline_ms + max(20.0, 0.25 * baseline_ms)
                    if not latency_ok:
                        kill_reasons.append(
                            f"latency_regressed:baseline={baseline_ms}ms candidate={candidate_ms}ms"
                        )
    except Exception as exc:
        kill_reasons.append(f"sandbox_failed:{type(exc).__name__}: {exc}"[:300])
    finally:
        if sandbox is not None:
            with contextlib.suppress(Exception):
                sandbox.cleanup()
        elif fallback_dir:
            shutil.rmtree(fallback_dir, ignore_errors=True)
        if old_feral_env is None:
            os.environ.pop("OMEGA_FERAL_SANDBOX", None)
        else:
            os.environ["OMEGA_FERAL_SANDBOX"] = old_feral_env

    try:
        from omega_core.organism import evolution_promotion_gate

        shared_gate = evolution_promotion_gate(
            {"safe": not kill_reasons, "regressions": len(kill_reasons)},
            changed_paths=[display_rel] if display_rel else [],
        )
        if not shared_gate["passed"] and not kill_reasons:
            kill_reasons.append("organism_gate:" + ",".join(shared_gate["regressions"]))
    except Exception as exc:
        shared_gate = {"passed": False, "regressions": [f"organism_gate_unavailable:{type(exc).__name__}"]}
        kill_reasons.append(shared_gate["regressions"][0])
    verdict = "KILL" if kill_reasons else "PASS"
    original_sha = hashlib.sha256(original_src.encode("utf-8")).hexdigest() if original_src else ""
    new_sha = hashlib.sha256(new_src.encode("utf-8")).hexdigest() if new_src else ""
    cand_id = _candidate_id(
        f"selfpatch:{display_rel}:{original_sha}:{new_sha}:{int(time.time() * 1000)}"
    )
    patch_preview = ""
    if original_src and new_src and original_src != new_src:
        patch_preview = "".join(difflib.unified_diff(
            original_src.splitlines(keepends=True), new_src.splitlines(keepends=True),
            fromfile=display_rel, tofile=f"{display_rel} (candidate)",
        ))[:4000]

    ace_result = None
    if verdict == "PASS":
        try:
            from omega_core.ace_sidecar import add_or_evolve_bullet

            ace_resp = add_or_evolve_bullet(
                "self_evolve",
                f"Self-patch {display_rel}: verified patch sha={new_sha[:12]} "
                f"verify_rc={verify_rc} latency_delta_ms={latency_delta_ms}",
                anti_pattern="Never auto-merge self-patches; stage for human approval only",
                triggers=f"self-patch {display_rel}",
                source_trace=cand_id,
            )
            ace_data = getattr(ace_resp, "_data", None)
            ace_result = dict(ace_data) if isinstance(ace_data, dict) else str(ace_resp)[:300]
        except Exception as exc:
            ace_result = {"error": f"{type(exc).__name__}: {exc}"[:200]}

    base_cand = normalize_candidate({
        "title": display_rel or "self-patch",
        "local_path": src_path,
        "source_signal": "self_mutator",
    })
    record = {
        **base_cand,
        "id": cand_id,
        "verdict": verdict,
        "VERDICT": verdict,
        "status": "STAGED_FOR_APPROVAL" if verdict == "PASS" else "KILLED",
        "ok": verdict == "PASS",
        "staged": verdict == "PASS",
        "auto_merged": False,
        "target_rel_path": display_rel,
        "target_path": src_path,
        "sandbox_relpath": sandbox_rel,
        "sandbox_scratch_dir": scratch_dir,
        "original_sha256": original_sha,
        "patch_sha256": new_sha,
        "patch_preview": patch_preview,
        "compile_ok": bool(compile_ok),
        "verify_cmd": verify_cmd,
        "verify_rc": verify_rc,
        "verify_output_tail": verify_tail[-500:],
        "benchmark_cmd": benchmark_cmd,
        "baseline_ms": baseline_ms,
        "benchmark_ms": candidate_ms,
        "candidate_ms": candidate_ms,
        "latency_delta_ms": latency_delta_ms,
        "latency_ok": bool(latency_ok),
        "kill_reasons": kill_reasons,
        "steps": steps,
        "offline": bool(offline),
        "ace_bullet": ace_result,
        "measurable_delta": (
            f"self-patch {display_rel} sha={new_sha[:12]} verify_rc={verify_rc} "
            f"latency_delta_ms={latency_delta_ms}"
        ),
        "duration_ms": int(round((time.perf_counter() - started) * 1000)),
        "created_ts": time.time(),
    }
    try:
        from omega_core.organism import record_evolution_outcome

        record["organism_gate"] = shared_gate
        record["organism_outcome"] = record_evolution_outcome(
            "self_evolve", display_rel or src_path, "win" if verdict == "PASS" else "failure",
            metric=verify_rc if verify_rc is not None else 1,
            question=display_rel, paths=organism_paths, synthetic=synthetic,
        )
    except Exception as exc:
        record["organism_outcome"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    rows = [r for r in _load_candidates() if r.get("id") != cand_id]
    rows.append(record)
    _save_candidates(rows)
    return record


def _telemetry_remediation(intent: str, error_type: str, count: int) -> tuple[str, str]:
    low = str(error_type or "").lower()
    if "timeout" in low or "timed out" in low:
        action = (
            "bound every blocking call on this path with an explicit timeout, "
            "retry once with backoff, and fail closed with a typed error instead of hanging"
        )
    elif "filenotfound" in low.replace("_", "") or "no such file" in low:
        action = (
            "create parent directories before writing, treat a missing input as an "
            "explicit empty case, and never let a bare FileNotFoundError escape"
        )
    elif "json" in low or "valueerror" in low.replace("_", "") or "validation" in low:
        action = (
            "validate the payload schema at the boundary, quarantine malformed rows, "
            "and continue with the well-formed remainder instead of aborting the batch"
        )
    elif "typeerror" in low.replace("_", ""):
        action = (
            "guard the call site with inspect.signature / isinstance checks and adapt "
            "to the callee's real signature instead of assuming an argument shape"
        )
    elif "keyerror" in low.replace("_", ""):
        action = (
            "replace direct indexing with .get() plus an explicit default and log the "
            "missing key once, so one absent field cannot sink the whole intent"
        )
    elif "permission" in low or "not permitted" in low:
        action = (
            "check writability/existence up front, degrade to the mirror/tmp location, "
            "and surface a typed permission error rather than a traceback"
        )
    elif "connection" in low or "network" in low or "temporarily" in low or "tempor" in low:
        action = (
            "retry transient network failures with bounded backoff and serve the last "
            "known-good cached result while the lane is down"
        )
    else:
        action = (
            "isolate the failing step behind a narrow try/except, record a typed "
            "error, and keep the remaining pipeline steps running fail-closed"
        )
    root_cause = (
        f"{error_type} recurs in intent '{intent}' ({count} occurrence(s)): the "
        f"intent path lacks a deterministic guard for this failure class"
    )
    remediation = f"Deterministic remediation for {intent}/{error_type} x{count}: {action}."
    return root_cause, remediation


def _write_distilled_rules(path: str, rules: list) -> list:
    """Merge *rules* into the JSONL file at *path* keyed by (intent, error_type)."""
    existing = _read_jsonl(path) if os.path.exists(path) else []
    merged: dict[tuple[str, str], dict] = {}
    order: list[tuple[str, str]] = []
    for row in existing:
        if not isinstance(row, dict):
            continue
        key = (str(row.get("intent") or ""), str(row.get("error_type") or ""))
        if key not in merged:
            order.append(key)
        merged[key] = row
    for rule in rules:
        key = (str(rule.get("intent") or ""), str(rule.get("error_type") or ""))
        if key not in merged:
            order.append(key)
        merged[key] = rule
    rows = [merged[key] for key in order]
    text = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    if _io_safety is not None:
        _io_safety.atomic_text_save(path, text)
    else:
        _atomic_write_text(path, text)
    return rows


def evolve_from_os_telemetry(error_log_path: str | None = None, *, distilled_out_path: str | None = None) -> dict:
    """Cluster OS errors by (intent, error_type) and distill staged rules.

    Writes one deterministic remediation rule per cluster (with a
    red_queen_adversarial_test specification) to the distilled rules
    JSONL, stages a STAGED_FOR_APPROVAL candidate per cluster, and
    best-effort compounds each rule into memory_door. The distilled file
    defaults to evolution/distilled_rules.jsonl and is additionally
    mirrored to ~/.antigem/state/self_evolve.jsonl only when reading the
    default error log outside any isolated (shared-root/home) run.
    """
    source_path = (
        os.path.expanduser(str(error_log_path))
        if error_log_path is not None
        else os.path.expanduser("~/.antigem/state/auto_intent_errors.jsonl")
    )
    distilled_path = (
        os.path.expanduser(str(distilled_out_path))
        if distilled_out_path is not None
        else os.path.join(evolution_dir(), "distilled_rules.jsonl")
    )
    rows_in = _read_jsonl(source_path) if os.path.exists(source_path) else []
    clusters: dict[tuple[str, str], dict] = {}
    from omega_core.organism import is_synthetic_telemetry

    for row in rows_in:
        if not isinstance(row, dict) or is_synthetic_telemetry(row):
            continue
        intent = str(row.get("intent") or row.get("goal") or row.get("task") or row.get("source") or "unknown")
        error_type = str(row.get("error_type") or row.get("type") or "")
        if not error_type:
            raw_err = str(row.get("error") or row.get("exception") or row.get("message") or "")
            head = raw_err.split(":")[0].strip()
            error_type = head if head and " " not in head and len(head) <= 80 else "UnknownError"
        key = (intent, error_type)
        cluster = clusters.setdefault(key, {"intent": intent, "error_type": error_type, "count": 0, "samples": []})
        cluster["count"] += 1
        sample = str(row.get("error") or row.get("message") or row.get("detail") or "")[:300]
        if sample and sample not in cluster["samples"] and len(cluster["samples"]) < 3:
            cluster["samples"].append(sample)
    now = time.time()
    rules: list[dict] = []
    staged_records: list[dict] = []
    staged_ids: list[str] = []
    for key in sorted(clusters.keys()):
        intent, error_type = key
        cluster = clusters[key]
        count = int(cluster["count"])
        root_cause, remediation = _telemetry_remediation(intent, error_type, count)
        adversarial = {
            "name": f"red_queen::{intent}::{error_type}",
            "spec": (
                f"Adversarial replay for intent '{intent}' with {error_type}: feed "
                f"malformed, duplicated and missing-field rows; expect fail-closed "
                f"handling with no escaping exception, this cluster distilled, and "
                f"exactly one STAGED_FOR_APPROVAL candidate."
            ),
            "expect": "no exception escapes evolve_from_os_telemetry; rule present; candidate STAGED_FOR_APPROVAL",
            "intent": intent,
            "error_type": error_type,
            "occurrences": count,
        }
        rule = {
            "intent": intent,
            "error_type": error_type,
            "error_count": count,
            "count": count,
            "root_cause": root_cause,
            "remediation": remediation,
            "red_queen_adversarial_test": adversarial,
            "sample_errors": list(cluster["samples"]),
            "ts": now,
            "created_ts": now,
        }
        rules.append(rule)
        cand_id = _candidate_id(f"telemetry:{intent}:{error_type}")
        base = normalize_candidate({
            "id": cand_id,
            "title": f"Telemetry distilled: {intent} / {error_type}",
            "repo": "",
            "local_path": "",
            "source_signal": "os_telemetry",
        })
        record = {
            **base,
            "id": cand_id,
            "verdict": "PASS",
            "VERDICT": "PASS",
            "status": "STAGED_FOR_APPROVAL",
            "ok": True,
            "staged": True,
            "auto_merged": False,
            "kind": "telemetry_distilled",
            "source_signal": "os_telemetry",
            "intent": intent,
            "error_type": error_type,
            "error_count": count,
            "count": count,
            "root_cause": root_cause,
            "remediation": remediation,
            "red_queen_adversarial_test": adversarial,
            "distilled_rule": rule,
            "created_ts": now,
        }
        staged_records.append(record)
        staged_ids.append(cand_id)
    _write_distilled_rules(distilled_path, rules)
    if (
        error_log_path is None
        and not os.environ.get("OMEGA_SHARED_ROOT")
        and not os.environ.get("OMEGA_HOME")
    ):
        with contextlib.suppress(Exception):
            _write_distilled_rules(os.path.expanduser("~/.antigem/state/self_evolve.jsonl"), rules)
    existing_candidates = _load_candidates()
    staged_id_set = set(staged_ids)
    rows_out = [c for c in existing_candidates if str(c.get("id") or "") not in staged_id_set]
    rows_out.extend(staged_records)
    _save_candidates(rows_out)
    # Best-effort compounding into the unified memory door.
    try:
        md = sys.modules.get("memory_door") or sys.modules.get("exocortex.memory_door")
        if md is None and _io_safety is not None:
            md = _io_safety.load_sibling_safe(__file__, "memory_door")
        if md is None:
            md = _load_sibling("memory_door")
        compound = getattr(md, "compound_ingest", None) if md is not None else None
        if callable(compound):
            for rule in rules:
                summary = (
                    f"{rule['intent']}/{rule['error_type']} x{rule['count']}: "
                    f"{rule['remediation']}"
                )
                try:
                    compound(
                        "self_evolve_distilled", summary,
                        source="self_evolve",
                        metadata={
                            "intent": rule["intent"],
                            "error_type": rule["error_type"],
                            "count": rule["count"],
                        },
                    )
                except TypeError:
                    with contextlib.suppress(Exception):
                        compound("self_evolve_distilled", summary)
                except Exception as _exc:
                    _OMEGA_LOG.debug("suppressed %s at self_evolve.py:1858: %s", type(_exc).__name__, _exc)
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at self_evolve.py:1860: %s", type(_exc).__name__, _exc)
    return {"ok": True, "clusters": len(clusters), "rules_distilled": len(rules), "staged_ids": staged_ids}


def main() -> int:
    ap = argparse.ArgumentParser(description="self_evolve — Scout/Builder/Prosecutor pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("sleep-run")
    p_run.add_argument("--offline", action="store_true")
    p_run.add_argument("--max-candidates", type=int, default=3)

    p_bench = sub.add_parser("benchmark")
    p_bench.add_argument("candidate")
    p_bench.add_argument("--offline", action="store_true")

    sub.add_parser("list")
    p_app = sub.add_parser("approve")
    p_app.add_argument("candidate_id", nargs="?", default="")
    p_app.add_argument("--id", "--candidate-id", dest="cand_id_opt", default="")
    p_rej = sub.add_parser("reject")
    p_rej.add_argument("candidate_id", nargs="?", default="")
    p_rej.add_argument("--id", "--candidate-id", dest="cand_id_opt", default="")
    sub.add_parser("status")
    p_hot = sub.add_parser("self-hotspots")
    p_hot.add_argument("--limit", type=int, default=5)
    p_tel = sub.add_parser("telemetry")
    p_tel.add_argument("error_log_pos", nargs="?", default="")
    p_tel.add_argument("--error-log", dest="error_log_opt", default="")
    p_tel.add_argument("--error-log-path", dest="error_log_opt2", default="")
    p_tel.add_argument("--distilled-out", dest="distilled_opt", default="")
    p_tel.add_argument("--distilled-out-path", dest="distilled_opt2", default="")
    args = ap.parse_args()

    try:
        if args.cmd == "self-hotspots":
            hotspots = mine_self_hotspots(limit=int(args.limit))
            result = {"ok": True, "hotspots": hotspots, "count": len(hotspots)}
        elif args.cmd == "sleep-run":
            result = sleep_run(offline=args.offline, max_candidates=args.max_candidates)
        elif args.cmd == "benchmark":
            result = sandbox_benchmark(args.candidate, offline=args.offline)
        elif args.cmd == "list":
            rows = list_candidates()
            result = {"ok": True, "candidates": rows, "count": len(rows)}
        elif args.cmd == "approve":
            result = approve_candidate(args.cand_id_opt or args.candidate_id)
        elif args.cmd == "reject":
            result = reject_candidate(args.cand_id_opt or args.candidate_id)
        elif args.cmd == "telemetry":
            _err = (
                getattr(args, "error_log_opt", "")
                or getattr(args, "error_log_opt2", "")
                or getattr(args, "error_log_pos", "")
                or None
            )
            _dist = (
                getattr(args, "distilled_opt", "")
                or getattr(args, "distilled_opt2", "")
                or None
            )
            result = evolve_from_os_telemetry(_err, distilled_out_path=_dist)
        else:
            result = status()
    except KeyError as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
