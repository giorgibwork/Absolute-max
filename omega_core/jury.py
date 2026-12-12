"""Asymmetric Jury Engine with automatic OpenCode free-tier failover.

Runs parallel Gemini Builder + Hostile Prosecutor + Evidence Judge when `agy` has quota.
When `agy` hits daily quota (`RESOURCE_EXHAUSTED`) or auth failure, automatically fails over
to live `opencode run --model kilo/kilo-auto/free` ($0), and only falls back to a deterministic
evidence digest if both live backends are unavailable.
"""
from __future__ import annotations

import concurrent.futures
import os
import re
import shutil
import subprocess
import tempfile
import time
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
            cwd=os.path.expanduser("~/projects/Absolute-max"),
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


class AsymmetricJury:
    def __init__(self, paths: OmegaPaths | None = None, fabric: IntelligenceFabric | None = None):
        self.paths = paths or get_paths()
        self.fabric = fabric or IntelligenceFabric(self.paths)
        self.tools_dir = os.path.expanduser("~/tools")

    def deliberate(
        self,
        question: str,
        *,
        positive_evidence: str,
        hostile_evidence: str,
        builder_model: str = "gemini-4-neon-xhigh",
        prosecutor_model: str = "gemini-4-carbon-high",
        judge_model: str = "gemini-4-hydrogen-xhigh",
        timeout_s: int = 45,
        export_obsidian: bool = False,
        vault_dir: str = DEFAULT_VAULT_DIR,
        allow_opencode_failover: bool = True,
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
            judge_used = judge_model
        else:
            j_res = self.fabric.invoker(judge_model, j_prompt, timeout_s)
            if not j_res.get("ok") and not _is_fatal_quota_or_auth(j_res):
                j_res = self.fabric.invoker("gemini-pro-orchestrator-neon", j_prompt, timeout_s)
                judge_used = "gemini-pro-orchestrator-neon"
            else:
                judge_used = judge_model

        final_md = (j_res.get("text") or "").strip()
        _errs = [e for e in (b_res.get("error"), p_res.get("error"), j_res.get("error")) if e]
        llm_ok = bool(j_res.get("ok") and p_res.get("ok") and b_res.get("ok") and final_md)
        mode = "llm_3model_jury"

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
        return {
            "ok": bool(llm_ok or bool(final_md)),
            "mode": mode,
            "error": _errs[0] if _errs and not llm_ok else "",
            "builder_model": builder_used,
            "prosecutor_model": prosecutor_used,
            "judge_model": judge_used,
            "non_consensus_gate_passed": gate_passed,
            "dossier_path": dossier_path,
            "total_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "report": final_md,
        }
