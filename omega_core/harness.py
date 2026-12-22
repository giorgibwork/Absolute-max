"""OMEGA Unified Harness: single-workspace Python runtime (B+C fused).

Combines:
  - T3 Code: SQLite WAL thread store with mid-thread model switching & permission/mode split
  - DeepSeek Harness: 4-layer split (Scaffold / Runtime / Tools / Governance) + batched PTC
  - Pi / Pikachu: minimal tool core, lazy loading, one owner per concern
  - Model Specializer + Gemini Decision 2: deterministic 4-gate veto + 12-axis calibrated judge

Zero CLI-to-CLI spawning: all providers run over direct stdlib HTTP in-process,
so any model can natively delegate to any other model inside the same thread.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from omega_core import decisions as dec
from omega_core import enforced_think as et

_STATE_DIR = Path.home() / ".antigem" / "state"
DEFAULT_DB_PATH = _STATE_DIR / "harness_threads.db"

_FORBIDDEN_SHELL_RE = re.compile(r"(?:^|[;&|\s])(?:su|sudo|adb|rish|axsh|pkg|apt|apt-get)\b")

# Generic OpenAI-compatible provider registry (direct HTTP, zero CLI wrappers)
OPENAI_COMPAT_PROVIDERS: dict[str, dict[str, Any]] = {
    "local_omega_llm": {
        "url": "http://127.0.0.1:8080/v1/chat/completions",
        "key_env": "",
        "default_model": "qwen3-local",
        "local": True,
    },
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "key_env": "OPENROUTER_API_KEY",
        "default_model": "openrouter/free",
    },
    "kilo": {
        "url": "https://api.kilo.ai/api/gateway/chat/completions",
        "key_env": "KILO_API_KEY",
        "default_model": "openrouter/free",
        "optional_key": True,
    },
    "nvidia": {
        "url": "https://integrate.api.nvidia.com/v1/chat/completions",
        "key_env": "NVIDIA_API_KEY",
        "default_model": "meta/llama-3.3-70b-instruct",
    },
    "llm7_io": {
        "url": "https://api.llm7.io/v1/chat/completions",
        "key_env": "",
        "default_model": "default",
    },
}

GEMINI_REST_MODELS = frozenset({"gemini-3.5-flash-lite", "gemini-helium", "gemini-4-neon"})


def _load_key(name: str) -> str:
    if not name:
        return ""
    return et._load_env_key(name)


def list_providers() -> dict[str, Any]:
    """Return live provider readiness without exposing secret values."""
    agy_bin = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
    agy_ready = bool(agy_bin and Path(agy_bin).is_file())
    out: dict[str, Any] = {
        "agy_native": {
            "ready": agy_ready,
            "binary": agy_bin if agy_ready else None,
            "transport": "native_agy_print_json",
            "note": "Unmodified native agy binary (ToS-compliant; no reverse-proxy OAuth shim)",
        },
        "gemini_rest": {
            "ready": bool(_load_key("GEMINI_API_KEY")),
            "models": sorted(GEMINI_REST_MODELS),
            "decision_model": dec.DEFAULT_DECISION_MODEL,
        }
    }
    for name, cfg in OPENAI_COMPAT_PROVIDERS.items():
        key_env = cfg.get("key_env", "")
        has_key = bool(_load_key(key_env)) if key_env else True
        out[name] = {
            "url": cfg["url"],
            "key_env": key_env or None,
            "ready": has_key or bool(cfg.get("optional_key")),
            "key_set": has_key if key_env else None,
            "default_model": cfg["default_model"],
        }
    return out


def call_provider(
    model_spec: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 512,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Unified direct-HTTP call across Gemini REST and all OpenAI-compatible gateways."""
    t0 = time.monotonic()
    spec = (model_spec or "gemini-3.5-flash-lite").strip()

    # 0. Native unmodified agy binary (ToS-compliant; never reverse-proxy or spoof OAuth; never xhigh on Neon)
    if spec == "agy" or spec.startswith("agy/"):
        agy_bin = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
        if not agy_bin or not Path(agy_bin).is_file():
            return {"ok": False, "model": spec, "transport": "agy_native", "text": "", "ms": 0.0, "error": "agy_not_installed"}
        sub_model = spec.split("/", 1)[1].strip() if "/" in spec else ""
        # Flatten messages into a single prompt for --print
        prompt_str = "\n\n".join(f"[{m.get('role','user').upper()}] {m.get('content','')}" for m in messages)
        cmd = [
            agy_bin,
            "--output-format", "json",
            "--disable-slash-commands",
            "--effort", "high",
            "--print-timeout", f"{max(5, int(timeout_s))}s",
        ]
        if sub_model:
            cmd.extend(["--model", sub_model])
        cmd.append(f"--print={prompt_str}")
        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout_s + 5.0)
            raw_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            parsed = et._extract_json(proc.stdout or "")
            if isinstance(parsed, dict) and parsed.get("status") == "ERROR":
                return {"ok": False, "model": spec, "transport": "agy_native", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": str(parsed.get("error") or "agy_error")[:180]}
            resp_txt = str(parsed.get("response") or "").strip() if isinstance(parsed, dict) else (proc.stdout or "").strip()
            ok = proc.returncode == 0 and bool(resp_txt)
            err = "" if ok else raw_out.strip()[-180:]
            return {"ok": ok, "model": spec, "transport": "agy_native", "text": resp_txt if ok else "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": err}
        except subprocess.TimeoutExpired:
            return {"ok": False, "model": spec, "transport": "agy_native", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": "timeout"}
        except Exception as exc:
            return {"ok": False, "model": spec, "transport": "agy_native", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    # 1. Direct Gemini REST
    if spec in GEMINI_REST_MODELS:
        key = _load_key("GEMINI_API_KEY")
        if not key:
            return {"ok": False, "model": spec, "transport": "gemini_rest", "text": "", "ms": 0.0, "error": "missing_GEMINI_API_KEY"}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{spec}:generateContent"
        contents = []
        sys_parts = []
        for m in messages:
            role = m.get("role", "user")
            txt = str(m.get("content", ""))
            if role == "system":
                sys_parts.append({"text": txt})
            else:
                contents.append({"role": "model" if role == "assistant" else "user", "parts": [{"text": txt}]})
        cfg: dict[str, Any] = {"maxOutputTokens": max(1024 if spec == "gemini-helium" else 256, int(max_tokens)), "temperature": 0.25}
        payload: dict[str, Any] = {"contents": contents, "generationConfig": cfg}
        if sys_parts:
            payload["systemInstruction"] = {"parts": sys_parts}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
            return {"ok": bool(text), "model": spec, "transport": "gemini_rest", "text": text, "ms": round((time.monotonic() - t0) * 1000, 1), "error": "" if text else "empty"}
        except urllib.error.HTTPError as exc:
            err = exc.read().decode("utf-8", errors="replace")[:160]
            return {"ok": False, "model": spec, "transport": "gemini_rest", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"HTTP {exc.code}: {err}"}
        except Exception as exc:
            return {"ok": False, "model": spec, "transport": "gemini_rest", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    # 2. Direct OpenAI-compatible HTTP (local_omega_llm, openrouter/*, kilo/*, nvidia/*, llm7_io)
    if spec in OPENAI_COMPAT_PROVIDERS:
        prov_name = spec
        model_id = OPENAI_COMPAT_PROVIDERS[spec]["default_model"]
    elif "/" in spec and spec.split("/", 1)[0] in OPENAI_COMPAT_PROVIDERS:
        prov_name, model_id = spec.split("/", 1)
    else:
        return {"ok": False, "model": spec, "transport": "none", "text": "", "ms": 0.0, "error": f"unknown_provider:{spec}"}

    cfg = OPENAI_COMPAT_PROVIDERS[prov_name]
    key_env = cfg.get("key_env", "")
    api_key = _load_key(key_env)
    if key_env and not api_key and not cfg.get("optional_key"):
        return {"ok": False, "model": spec, "transport": f"{prov_name}_http", "text": "", "ms": 0.0, "error": f"missing_{key_env}"}

    headers = {"Content-Type": "application/json", "User-Agent": "omega-harness/1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    send_msgs = list(messages)
    body_obj: dict[str, Any] = {
        "model": model_id,
        "messages": send_msgs,
        "max_tokens": int(max_tokens),
        "temperature": 0.25,
    }
    if prov_name == "local_omega_llm":
        body_obj["chat_template_kwargs"] = {"enable_thinking": False}
        if send_msgs and send_msgs[-1].get("role") == "user":
            send_msgs[-1] = {"role": "user", "content": f"/no_think\n{send_msgs[-1]['content']}"}

    req = urllib.request.Request(cfg["url"], data=json.dumps(body_obj).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        txt = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return {"ok": bool(txt), "model": spec, "transport": f"{prov_name}_http", "text": txt, "ms": round((time.monotonic() - t0) * 1000, 1), "error": "" if txt else "empty"}
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", errors="replace")[:160]
        return {"ok": False, "model": spec, "transport": f"{prov_name}_http", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"HTTP {exc.code}: {err}"}
    except Exception as exc:
        return {"ok": False, "model": spec, "transport": f"{prov_name}_http", "text": "", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}


class ThreadStore:
    """SQLite WAL append-only session store supporting mid-thread model switching."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as con:
            con.execute(
                """CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    model TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    ts REAL NOT NULL
                )"""
            )
            con.execute("CREATE INDEX IF NOT EXISTS idx_events_thread ON events(thread_id, id)")

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=5.0)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    def append(self, thread_id: str, role: str, model: str, payload: Any) -> int:
        raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        with self._conn() as con:
            cur = con.execute(
                "INSERT INTO events(thread_id, role, model, payload, ts) VALUES (?, ?, ?, ?, ?)",
                (thread_id, role, model, raw, time.time()),
            )
            con.commit()
            return int(cur.lastrowid or 0)

    def history(self, thread_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as con:
            rows = con.execute(
                "SELECT id, role, model, payload, ts FROM events WHERE thread_id = ? ORDER BY id DESC LIMIT ?",
                (thread_id, max(1, int(limit))),
            ).fetchall()
        rows.reverse()
        return [{"id": r[0], "role": r[1], "model": r[2], "payload": r[3], "ts": r[4]} for r in rows]


def _resolve_workspace_path(path: str, workspace: Path) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = workspace / p
    return p.resolve()


def exec_tool(
    name: str,
    args: dict[str, Any],
    *,
    workspace: Path,
    permission_mode: str = "read",
    store: ThreadStore | None = None,
    thread_id: str = "",
) -> dict[str, Any]:
    """Execute one core harness tool with Android guards & post-edit semantic lint."""
    t0 = time.monotonic()
    kind = (name or "").strip().lower()

    if kind == "read":
        p = _resolve_workspace_path(str(args.get("path") or ""), workspace)
        if not p.is_file():
            return {"ok": False, "tool": "read", "error": f"not_found:{p}"}
        max_b = max(256, min(32768, int(args.get("max_bytes", 12000))))
        txt = p.read_text(encoding="utf-8", errors="replace")
        return {
            "ok": True,
            "tool": "read",
            "path": str(p),
            "lines": len(txt.splitlines()),
            "bytes": len(txt.encode("utf-8")),
            "content": txt[:max_b],
            "truncated": len(txt) > max_b,
            "ms": round((time.monotonic() - t0) * 1000, 1),
        }

    if kind == "write":
        if permission_mode != "full":
            return {"ok": False, "tool": "write", "error": f"blocked_by_permission_mode:{permission_mode}"}
        p = _resolve_workspace_path(str(args.get("path") or ""), workspace)
        new_txt = str(args.get("content") or "")
        old_txt = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        diff = "".join(difflib.unified_diff(old_txt.splitlines(True), new_txt.splitlines(True), fromfile=f"a/{p.name}", tofile=f"b/{p.name}"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(new_txt, encoding="utf-8")
        lint = dec.semantic_lint_diff(diff, file_path=str(p)) if diff else {"ok": True, "skipped": True, "violations": []}
        return {"ok": True, "tool": "write", "path": str(p), "bytes": len(new_txt.encode("utf-8")), "semantic_lint": lint, "ms": round((time.monotonic() - t0) * 1000, 1)}

    if kind == "bash":
        if permission_mode == "plan":
            return {"ok": False, "tool": "bash", "error": "blocked_by_permission_mode:plan"}
        cmd = str(args.get("cmd") or "").strip()
        if not cmd:
            return {"ok": False, "tool": "bash", "error": "empty_cmd"}
        if _FORBIDDEN_SHELL_RE.search(cmd) or "/tmp/" in cmd:
            return {"ok": False, "tool": "bash", "error": "blocked_by_android_shell_guard"}
        timeout_s = max(2.0, min(45.0, float(args.get("timeout_s", 15.0))))
        try:
            proc = subprocess.run(cmd, shell=True, cwd=str(workspace), capture_output=True, text=True, timeout=timeout_s, stdin=subprocess.DEVNULL)
            return {
                "ok": proc.returncode == 0,
                "tool": "bash",
                "rc": proc.returncode,
                "stdout": (proc.stdout or "")[:8000],
                "stderr": (proc.stderr or "")[:2000],
                "ms": round((time.monotonic() - t0) * 1000, 1),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "tool": "bash", "error": f"timeout_{timeout_s}s", "ms": round((time.monotonic() - t0) * 1000, 1)}

    if kind == "decide":
        res = dec.decide(str(args.get("text") or ""), dict(args.get("questions") or {}))
        return {"ok": bool(res.get("ok")), "tool": "decide", "result": res, "ms": round((time.monotonic() - t0) * 1000, 1)}

    if kind == "delegate":
        target_model = str(args.get("model") or "gemini-3.5-flash-lite")
        prompt = str(args.get("prompt") or "")
        r = call_provider(target_model, [{"role": "user", "content": prompt}], max_tokens=int(args.get("max_tokens", 384)), timeout_s=float(args.get("timeout_s", 20.0)))
        if store and thread_id:
            store.append(thread_id, "delegate", target_model, {"ok": r["ok"], "ms": r["ms"], "text": r["text"][:1000], "error": r["error"]})
        return {"ok": r["ok"], "tool": "delegate", **r}

    return {"ok": False, "tool": kind, "error": f"unknown_tool:{kind}"}


def run_ptc_batch(
    tool_calls: list[dict[str, Any]],
    *,
    workspace: Path,
    permission_mode: str = "read",
    store: ThreadStore | None = None,
    thread_id: str = "",
) -> list[dict[str, Any]]:
    """Run independent tool calls in parallel in a single step (DeepSeek PTC style)."""
    if not tool_calls:
        return []
    results: list[dict[str, Any] | None] = [None] * len(tool_calls)
    with ThreadPoolExecutor(max_workers=min(4, len(tool_calls))) as pool:
        futs = {
            pool.submit(
                exec_tool,
                str(tc.get("tool") or ""),
                dict(tc.get("args") or {}),
                workspace=workspace,
                permission_mode=permission_mode,
                store=store,
                thread_id=thread_id,
            ): idx
            for idx, tc in enumerate(tool_calls)
        }
        for fut in as_completed(futs):
            results[futs[fut]] = fut.result()
    return [r for r in results if r is not None]


def route_model(model: str, goal: str, *, paths: Any = None) -> dict[str, Any]:
    candidates = [model] + [
        candidate
        for candidate in ("local_omega_llm", "openrouter/free", "gemini-3.5-flash-lite")
        if candidate != model
    ]
    try:
        from .organism import model_priors_for

        priors = model_priors_for(candidates, question=goal, paths=paths)
    except Exception as exc:
        return {
            "model": model,
            "requested_model": model,
            "routed": False,
            "prior": {},
            "error": f"{type(exc).__name__}: {exc}"[:240],
        }
    ranked = sorted(
        candidates,
        key=lambda candidate: float((priors.get(candidate) or {}).get("utility") or 0.5),
        reverse=True,
    )
    selected = ranked[0]
    return {
        "model": selected,
        "requested_model": model,
        "routed": selected != model,
        "prior": priors.get(model) or {},
        "candidates": [{"model": candidate, **priors.get(candidate, {})} for candidate in ranked],
    }


def run_harness(
    goal: str,
    *,
    model: str = "gemini-3.5-flash-lite",
    thread_id: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    permission_mode: str = "read",
    interaction_mode: str = "normal",
    forbidden_terms: list[str] | None = None,
    enable_decision2_judge: bool = True,
    workspace: Path | str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
    timeout_s: float = 22.0,
    organism_paths: Any = None,
    truth_check: bool = True,
) -> dict[str, Any]:
    """Run one gated turn on a persistent SQLite thread (switch models freely mid-thread)."""
    t0 = time.monotonic()
    organism_route = route_model(model, goal, paths=organism_paths)
    model = str(organism_route.get("model") or model)
    ws = Path(workspace).resolve() if workspace else (Path.home() / "projects" / "Absolute-max").resolve()
    tid = (thread_id or f"thr-{uuid.uuid4().hex[:8]}").strip()
    store = ThreadStore(db_path)

    # 1. Execute any pre-declared PTC tool batch in parallel BEFORE calling the LLM
    tool_results = run_ptc_batch(tool_calls or [], workspace=ws, permission_mode=permission_mode, store=store, thread_id=tid)
    if tool_results:
        store.append(tid, "tool", "ptc_batch", tool_results)

    # 2. Load recent thread context so mid-thread model swaps inherit full history
    prior = store.history(tid, limit=8)
    store.append(tid, "user", model, goal)

    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": (
                f"OMEGA Unified Harness ({interaction_mode} mode, permission={permission_mode}). "
                "Be direct, grounded in verified tool outputs only, compare against baseline/risks, "
                'and return ONLY valid JSON: {"answer": "...", "rationale": "...", "falsification_test": "..."}.'
            ),
        }
    ]
    for ev in prior:
        if ev["role"] in {"user", "assistant"}:
            messages.append({"role": ev["role"], "content": ev["payload"][:1800]})
        elif ev["role"] in {"tool", "delegate"}:
            messages.append({"role": "user", "content": f"[{ev['role'].upper()} FROM {ev['model']}]: {ev['payload'][:2200]}"})

    user_msg = f"GOAL: {goal}"
    if tool_results:
        user_msg += f"\nVERIFIED_TOOL_FACTS: {json.dumps(tool_results, ensure_ascii=False)[:3500]}"
    messages.append({"role": "user", "content": user_msg})

    # 3. Direct HTTP model call (zero CLI spawning)
    res = call_provider(model, messages, max_tokens=512, timeout_s=timeout_s)
    parsed = et._extract_json(res.get("text", ""))
    ans = str(parsed.get("answer") or "").strip() if isinstance(parsed, dict) else ""
    rat = str(parsed.get("rationale") or "").strip() if isinstance(parsed, dict) else res.get("text", "")[:240]
    ftest = str(parsed.get("falsification_test") or "").strip() if isinstance(parsed, dict) else ""

    store.append(tid, "assistant", model, res.get("text", "") or res.get("error", ""))

    # 4. External Hard Governance (outside the model's control)
    ctx_blob = json.dumps(tool_results, ensure_ascii=False)
    auditor = (
        et.audit_specializer_gates(ans, rat, ftest, allowed_context=ctx_blob, forbidden_terms=forbidden_terms)
        if (res["ok"] and ans)
        else {"passed": False, "vetoed": True, "veto_reasons": ["invalid_json_or_error"], "details": {}}
    )
    d2_judge: dict[str, Any] = {"skipped": True, "passed": True, "passed_count": 0, "total_axes": 12}
    if enable_decision2_judge and res["ok"] and ans and auditor["passed"]:
        d2_judge = dec.judge_1000x_anti_niceness(goal, f"ANSWER: {ans}\nRATIONALE: {rat}\nFALSIFICATION_TEST: {ftest}", threshold=0.65)

    store.append(tid, "audit", "specializer+decision2", {"auditor": auditor, "d2_passed": d2_judge.get("passed_count", 0)})

    result = {
        "ok": bool(res["ok"] and ans and auditor["passed"]),
        "thread_id": tid,
        "model": model,
        "transport": res.get("transport", ""),
        "permission_mode": permission_mode,
        "interaction_mode": interaction_mode,
        "wall_ms": round((time.monotonic() - t0) * 1000, 1),
        "model_ms": res.get("ms", 0.0),
        "error": res.get("error", ""),
        "answer": ans or "INVALID_JSON",
        "rationale": rat,
        "falsification_test": ftest,
        "tool_results": tool_results,
        "auditor": auditor,
        "decision2_judge": {
            "skipped": d2_judge.get("skipped", True),
            "model": d2_judge.get("model", ""),
            "passed": d2_judge.get("passed", True),
            "passed_count": d2_judge.get("passed_count", 0),
            "total_axes": d2_judge.get("total_axes", 12),
            "weakest_axis": d2_judge.get("weakest_axis"),
        },
        "thread_events": len(store.history(tid, limit=50)),
        "organism_route": organism_route,
    }
    if truth_check:
        try:
            from . import veriharness as _vh

            truth = _vh.verify_output(
                f"ANSWER: {ans}\nRATIONALE: {rat}\nFALSIFICATION_TEST: {ftest}",
                workspace=ws, run_probes=True, use_llm=False,
                paths=organism_paths, record_verified=False,
            )
            result["truth_check"] = {
                "ok": bool(truth.get("ok")), "verdict": str(truth.get("verdict") or ""),
                "refuted_claims": len(truth.get("refuted_claims") or []),
            }
        except Exception as exc:
            result["truth_check"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:240]}
    try:
        from .organism import record_subsystem_outcome, record_truth_outcome

        truth_refuted = bool((result.get("truth_check") or {}).get("refuted_claims"))
        outcome = "win" if result["ok"] and not truth_refuted else "failure"
        record_subsystem_outcome(
            "harness",
            model,
            outcome,
            metric=result["wall_ms"],
            question=goal,
            paths=organism_paths,
        )
        record_truth_outcome(
            model=model, outcome=outcome, metric=result["wall_ms"],
            paths=organism_paths,
        )
    except Exception as exc:
        result["organism_outcome_error"] = f"{type(exc).__name__}: {exc}"[:240]
    return result
