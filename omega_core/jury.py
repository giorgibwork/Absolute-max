"""Asymmetric Jury Engine with automatic OpenCode free-tier failover.

Runs parallel Gemini Builder + Hostile Prosecutor + Evidence Judge when `agy` has quota.
When `agy` hits daily quota (`RESOURCE_EXHAUSTED`) or auth failure, automatically fails over
to live `opencode run --model kilo/kilo-auto/free` ($0), and only falls back to a deterministic
evidence digest if both live backends are unavailable.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any

from . import OmegaPaths, get_paths
from .fabric import IntelligenceFabric
from .obsidian import DEFAULT_VAULT_DIR, ObsidianSync

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _invoke_opencode_free(prompt: str, timeout_s: int = 45, model: str = "kilo/kilo-auto/free") -> dict[str, Any]:
    """Run a single live $0 OpenCode call when `agy` quota is exhausted."""
    exe = shutil.which("opencode")
    if not exe:
        return {"ok": False, "text": "", "error": "opencode_not_found"}
    try:
        proc = subprocess.run(
            [exe, "run", "--model", model, prompt],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=os.environ.get("OMEGA_REPO") or os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )
        raw = _ANSI_RE.sub("", (proc.stdout or "")).strip()
        lines = [ln for ln in raw.splitlines() if not ln.strip().startswith("> build")]
        text = "\n".join(lines).strip()
        if proc.returncode == 0 and text:
            return {"ok": True, "text": text, "error": ""}
        err = _ANSI_RE.sub("", (proc.stderr or raw or f"exit_{proc.returncode}")).strip()[:200]
        return {"ok": False, "text": "", "error": f"opencode_failed: {err}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "text": "", "error": f"opencode_timeout_{timeout_s}s"}
    except Exception as exc:
        return {"ok": False, "text": "", "error": f"opencode_error: {exc}"}


def _load_gemini_rest_key() -> str:
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    if k:
        return k
    env_p = os.path.expanduser("~/.omega_env")
    if os.path.isfile(env_p):
        try:
            with open(env_p, encoding="utf-8", errors="ignore") as _f:
                txt = _f.read()
            m = re.search(r"^(?:export\s+)?GEMINI_API_KEY=([^\s#]+)", txt, re.M)
            if m:
                return m.group(1).strip().strip('"').strip(chr(39))
        except OSError:
            return ""
    return ""


def _invoke_gemini_rest_fast(prompt: str, timeout_s: int = 12) -> dict[str, Any]:
    """Fast direct Gemini REST call ($0 key) — bypasses slow agy/opencode on quota/auth failure."""
    key = _load_gemini_rest_key()
    if not key:
        return {"ok": False, "text": "", "error": "gemini_rest_no_key", "model": ""}
    last_err = ""
    for model in ("gemini-3.5-flash-lite", "gemini-helium"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = json.dumps({"contents": [{"parts": [{"text": str(prompt or "")}]}]}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=max(2, int(timeout_s))) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
            text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
            if text:
                return {"ok": True, "text": text, "error": "", "model": model}
            last_err = "gemini_rest_empty"
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="ignore")[:200] if hasattr(exc, "read") else str(exc)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("jury_rest_http_read", _exc, hot=True)
                detail = str(exc)[:200]
            finally:
                try:
                    exc.close()
                except Exception as _exc:
                    from omega_core.errors import swallow as _sw
                    _sw("jury_rest_http_close", _exc, hot=True)
            last_err = f"gemini_rest_http_{getattr(exc, 'code', 'err')}: {detail}"
        except Exception as exc:
            last_err = f"gemini_rest_error: {type(exc).__name__}: {exc}"
    return {"ok": False, "text": "", "error": last_err or "gemini_rest_failed", "model": ""}


class AsymmetricJury:
    def __init__(self, paths: OmegaPaths | None = None, fabric: IntelligenceFabric | None = None):
        self.paths = paths or get_paths()
        self.fabric = fabric or IntelligenceFabric(self.paths)
        self.tools_dir = os.path.expanduser("~/tools")
        self._rest_invoker = _invoke_gemini_rest_fast

    def deliberate(
        self,
        question: str,
        *,
        positive_evidence: str,
        hostile_evidence: str,
        builder_model: str = "gemini-4-neon-high",
        prosecutor_model: str = "gemini-4-carbon-high",
        judge_model: str = "gemini-helium-xhigh",
        timeout_s: int = 45,
        export_obsidian: bool = False,
        vault_dir: str = DEFAULT_VAULT_DIR,
        allow_opencode_failover: bool = True,
        strict_require_llm: bool = False,
    ) -> dict[str, Any]:
        """Run asymmetric deliberation grounded strictly in retrieved evidence."""
        t0 = time.monotonic()
        today = time.strftime("%Y-%m-%d")

        b_prompt = (
            f"Today is {today}. Role: PRIMARY BUILDER.\n"
            f"Question: {question}\n\n"
            f"PRIMARY & CHINESE/GITHUB EVIDENCE:\n{positive_evidence[:6000]}\n\n"
            "Synthesize the highest-leverage, non-obvious mechanisms strictly backed by the evidence above. "
            "Include inline URLs/locators. Max 8 sharp bullets. Do NOT invent unsupported stats."
        )
        p_prompt = (
            f"Today is {today}. Role: HOSTILE PROSECUTOR (RED-TEAM).\n"
            f"Question: {question}\n\n"
            f"FAILURE, ISSUE & CRITIQUE EVIDENCE:\n{(hostile_evidence or positive_evidence)[:6000]}\n\n"
            "Expose every hidden trap, rate limit, regression, maintenance decay, or contradiction shown in the evidence. "
            "Cite exact URLs/locators. Max 8 sharp bullets. Zero generic filler."
        )

        def _is_fatal_quota_or_auth(r: dict[str, Any]) -> bool:
            err = str(r.get("error") or "").lower()
            return any(k in err for k in ("resource_exhausted", "quota reached", "agy_cli_auth_required", "401"))

        def _run_builder() -> tuple[str, dict[str, Any]]:
            res = self.fabric.invoker(builder_model, b_prompt, timeout_s)
            if not res.get("ok") and not _is_fatal_quota_or_auth(res):
                return "gemini-4-neon-high", self.fabric.invoker("gemini-4-neon-high", b_prompt, timeout_s)
            return builder_model, res

        def _run_prosecutor() -> tuple[str, dict[str, Any]]:
            res = self.fabric.invoker(prosecutor_model, p_prompt, timeout_s)
            if not res.get("ok") and not _is_fatal_quota_or_auth(res):
                return "gemini-4-carbon-medium", self.fabric.invoker("gemini-4-carbon-medium", p_prompt, timeout_s)
            return prosecutor_model, res

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            fb = ex.submit(_run_builder)
            fp = ex.submit(_run_prosecutor)
            builder_used, b_res = fb.result()
            prosecutor_used, p_res = fp.result()
            if isinstance(b_res, dict) and b_res.get("actual_model"):
                builder_used = str(b_res["actual_model"])
            if isinstance(p_res, dict) and p_res.get("actual_model"):
                prosecutor_used = str(p_res["actual_model"])

        j_prompt = (
            f"Today is {today}. Role: INDEPENDENT EVIDENCE JUDGE.\n"
            f"Question: {question}\n\n"
            f"=== BUILDER ({builder_used}) ===\n{b_res.get('text', '')[:3500]}\n\n"
            f"=== HOSTILE PROSECUTOR ({prosecutor_used}) ===\n{p_res.get('text', '')[:3500]}\n\n"
            "Reconcile strictly on evidence. Compress obvious mainstream advice to 1 line; expand ONLY verified "
            "[ALPHA / NON-CONSENSUS] insights with exact URLs/locators. Preserve unresolved contradictions.\n"
            "Output plain-English vertical bullets starting with `NEXT:` and these EXACT headings:\n"
            "## Evidence\n## Contrarian / Non-Consensus Point\n## Falsification Check\n## UNVERIFIED\n"
        )
        if _is_fatal_quota_or_auth(b_res) and _is_fatal_quota_or_auth(p_res):
            j_res = {"ok": False, "text": "", "error": b_res.get("error") or p_res.get("error")}
            judge_used = str(j_res.get("actual_model") or judge_model) if isinstance(j_res, dict) else judge_model
        else:
            j_res = self.fabric.invoker(judge_model, j_prompt, timeout_s)
            if not j_res.get("ok") and not _is_fatal_quota_or_auth(j_res):
                j_res = self.fabric.invoker("gemini-pro-orchestrator-neon", j_prompt, timeout_s)
                judge_used = "gemini-pro-orchestrator-neon"
            else:
                judge_used = str(j_res.get("actual_model") or judge_model) if isinstance(j_res, dict) else judge_model

        _rest_used = False
        if _is_fatal_quota_or_auth(b_res) or _is_fatal_quota_or_auth(p_res) or _is_fatal_quota_or_auth(j_res):
            def _rest_call(_prompt: str) -> dict[str, Any]:
                try:
                    _r = self._rest_invoker(_prompt, timeout_s=12)
                    return _r if isinstance(_r, dict) else {"ok": False, "text": "", "error": "gemini_rest_bad_result"}
                except Exception as _exc:
                    from omega_core.errors import swallow as _sw
                    _sw("jury_rest_invoker", _exc, hot=True)
                    return {"ok": False, "text": "", "error": f"gemini_rest_invoker_error: {_exc}"}

            _rb = _rest_call(b_prompt)
            if _rb.get("ok") and str(_rb.get("text") or "").strip():
                b_res = _rb
                builder_used = str(_rb.get("model") or "gemini-3.5-flash-lite")
            _rp = _rest_call(p_prompt)
            if _rp.get("ok") and str(_rp.get("text") or "").strip():
                p_res = _rp
                prosecutor_used = str(_rp.get("model") or "gemini-3.5-flash-lite")
            _rj_prompt = (
                f"Today is {today}. Role: INDEPENDENT EVIDENCE JUDGE.\n"
                f"Question: {question}\n\n"
                f"=== BUILDER ({builder_used}) ===\n{str(b_res.get('text', ''))[:3500]}\n\n"
                f"=== HOSTILE PROSECUTOR ({prosecutor_used}) ===\n{str(p_res.get('text', ''))[:3500]}\n\n"
                "Reconcile strictly on evidence. Compress obvious mainstream advice to 1 line; expand ONLY verified "
                "[ALPHA / NON-CONSENSUS] insights with exact URLs/locators. Preserve unresolved contradictions.\n"
                "Output plain-English vertical bullets starting with `NEXT:` and these EXACT headings:\n"
                "## Evidence\n## Contrarian / Non-Consensus Point\n## Falsification Check\n## UNVERIFIED\n"
            )
            _rj = _rest_call(_rj_prompt)
            if _rj.get("ok") and str(_rj.get("text") or "").strip():
                j_res = _rj
                judge_used = str(_rj.get("model") or "gemini-3.5-flash-lite")
                _rest_used = True

        final_md = (j_res.get("text") or "").strip()
        _errs = [e for e in (b_res.get("error"), p_res.get("error"), j_res.get("error")) if e]
        llm_ok = bool(j_res.get("ok") and p_res.get("ok") and b_res.get("ok") and final_md)
        mode = "gemini_rest_fast_jury" if _rest_used and llm_ok else "llm_3model_jury"

        if not llm_ok and allow_opencode_failover and (positive_evidence or hostile_evidence):
            oc_prompt = (
                f"Today is {today}. Act as both Primary Builder and Hostile Red-Team Judge.\n"
                f"Question: {question}\n\n"
                f"POSITIVE EVIDENCE:\n{positive_evidence[:4500]}\n\n"
                f"HOSTILE / FAILURE EVIDENCE:\n{(hostile_evidence or positive_evidence)[:3500]}\n\n"
                "Reconcile strictly on the evidence above (no invented stats). Start line 1 with `NEXT:` "
                "and use EXACT headings: `## Evidence`, `## Contrarian / Non-Consensus Point`, "
                "`## Falsification Check`, `## UNVERIFIED`. Max 10 concise bullets total."
            )
            oc_res = _invoke_opencode_free(oc_prompt, timeout_s=max(30, timeout_s))
            if oc_res.get("ok") and oc_res.get("text"):
                final_md = oc_res["text"]
                llm_ok = True
                mode = "opencode_free_failover"
                builder_used = prosecutor_used = judge_used = "kilo/kilo-auto/free"
            elif oc_res.get("error"):
                _errs.append(oc_res["error"])

        # Final live $0 multi-provider failover (llm_pool with 2-error shared-layer halt).
        _capability_drop = bool(_rest_used or mode == "opencode_free_failover" or any(isinstance(r, dict) and r.get("capability_drop_disclosed") for r in (b_res, p_res, j_res)))
        if not llm_ok and allow_opencode_failover and (positive_evidence or hostile_evidence):
            try:
                from .llm_pool import call_free_llm

                lp_res = call_free_llm(
                    f"Today is {today}. Question: {question}\n\n"
                    f"POSITIVE EVIDENCE:\n{positive_evidence[:3800]}\n\n"
                    f"HOSTILE EVIDENCE:\n{(hostile_evidence or positive_evidence)[:2800]}\n\n"
                    "Start line 1 with `NEXT:` and use headings: `## Evidence`, "
                    "`## Contrarian / Non-Consensus Point`, `## Falsification Check`, `## UNVERIFIED`.",
                    max_tokens=900,
                    timeout_s=min(20.0, float(timeout_s)),
                )
                if lp_res.get("ok") and str(lp_res.get("text") or "").strip():
                    final_md = str(lp_res["text"]).strip()
                    llm_ok = True
                    mode = "llm_pool_free_failover"
                    _capability_drop = True
                    used_m = f"{lp_res.get('provider')}:{lp_res.get('model')}"
                    builder_used = prosecutor_used = judge_used = used_m
                elif lp_res.get("shared_failure_detected"):
                    _errs.append(f"llm_pool_shared_failure:{lp_res.get('shared_error_signature')}")
            except Exception as _exc:
                from .errors import swallow as _sw

                _sw("jury_llm_pool_failover", _exc, hot=True)

        gate_passed = None
        gate_py = os.path.join(self.tools_dir, "non_consensus_gate.py")
        if final_md and os.path.exists(gate_py):
            fd, tmp_md = tempfile.mkstemp(prefix="omega_jury_", suffix=".md", dir=self.paths.tmpdir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(final_md + "\n")
                gr = subprocess.run(["python3", gate_py, tmp_md, "--strict"], capture_output=True, text=True, timeout=10)
                gate_passed = gr.returncode == 0
            except subprocess.TimeoutExpired:
                gate_passed = False
            finally:
                if os.path.exists(tmp_md):
                    os.remove(tmp_md)

        dossier_path = ""
        if export_obsidian and final_md:
            obs = ObsidianSync(vault_dir=vault_dir, paths=self.paths)
            dossier_path = obs.export_dossier(
                question[:80],
                final_md,
                tags=["jury", "non-consensus"],
                links=[f"Model-{builder_used}", f"Model-{prosecutor_used}", f"Model-{judge_used}"],
            )

        if not llm_ok and (positive_evidence or hostile_evidence):
            pos_lines = [f"- {ln.strip()}" for ln in (positive_evidence or "").splitlines() if ln.strip()][:8] or ["- No primary evidence passages extracted."]
            hos_lines = [f"- {ln.strip()}" for ln in (hostile_evidence or "").splitlines() if ln.strip()][:4] or ["- No hostile/contrarian passages extracted."]
            reason = _errs[0] if _errs else "auth required"
            parts = [
                f"NEXT: Deterministic evidence digest for '{question}' (live LLMs unavailable: {reason}).",
                "",
                "## Evidence",
                *pos_lines,
                "",
                "## Contrarian / Non-Consensus Point",
                *hos_lines,
                "",
                "## UNVERIFIED",
                "- Both `agy` and `opencode` live synthesis were unavailable; inspect raw evidence above.",
            ]
            final_md = "\n".join(parts)
            mode = "deterministic_evidence_fallback"
        overall_ok = bool(llm_ok)
        return {
            "ok": overall_ok,
            "llm_verified": bool(llm_ok),
            "degraded_fallback": bool(not llm_ok),
            "fallback_report_available": bool(final_md),
            "verdict_status": "LLM_VERIFIED" if llm_ok else "UNAVAILABLE_FALLBACK",
            "mode": mode,
            "capability_drop_disclosed": _capability_drop,
            "error": _errs[0] if _errs and not llm_ok else "",
            "builder_model": builder_used,
            "prosecutor_model": prosecutor_used,
            "judge_model": judge_used,
            "non_consensus_gate_passed": gate_passed,
            "dossier_path": dossier_path,
            "total_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "report": final_md,
        }
