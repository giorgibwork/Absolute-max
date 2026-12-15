#!/usr/bin/env python3
"""persistent_supervisor — Supervisor-Worker + Git Worktree controller.

Stdlib-only. Two pieces:

  * WorktreeSandbox — real `git worktree` create/diff/sha/cleanup under
    $TMPDIR/omega_wt_<branch>, always with timeouts, never touching the
    caller's main working tree except through git's own bookkeeping.
  * supervise_pass — structured JSON decision
    {"action", "diagnosis", "next_spec", "branch_reason"}.
    An independent Supervisor LLM command (model_cmd argument, or
    OMEGA_SUPERVISOR_CMD env when OMEGA_MISSION_EXEC_OFFLINE != "1") is
    honoured when present; the built-in deterministic heuristic is
    always available as the instant offline fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import contextlib

__all__ = ["WorktreeSandbox", "supervise_pass"]

_ALLOWED_ACTIONS = ("APPROVE", "STEER", "BRANCH", "SLEEP", "ESCALATE")


def _run_git(args, cwd=None, timeout=30):
    try:
        proc = subprocess.run(
            ["git"] + list(args), cwd=cwd, capture_output=True, text=True,
            timeout=max(1, int(timeout)))
        return proc.returncode, (proc.stdout or ""), (proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"


def _sanitize_branch(branch: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(branch or "branch")).strip("_") or "branch"


class WorktreeSandbox:
    """Git-worktree isolation helpers (classmethods: callable via the
    class or via an instance, e.g. WorktreeSandbox().create(...))."""

    @classmethod
    def _worktree_path(cls, branch_name: str, repo_dir: str = None) -> str:
        tmp = os.environ.get("TMPDIR") or tempfile.gettempdir()
        safe_branch = _sanitize_branch(branch_name)
        if repo_dir:
            real_repo = os.path.realpath(os.path.expanduser(str(repo_dir)))
            repo_hash = hashlib.sha256(real_repo.encode("utf-8")).hexdigest()[:8]
            return os.path.join(tmp, f"omega_wt_{repo_hash}_{safe_branch}")
        return os.path.join(tmp, "omega_wt_" + safe_branch)

    @classmethod
    def create(cls, repo_dir, branch_name, base_ref="HEAD") -> str:
        """`git worktree add -b <branch> <path> <base_ref>` under $TMPDIR.

        Returns the worktree path. Raises RuntimeError on git failure.
        A pre-existing branch is reused (second attempt without -b).
        """
        repo_dir = os.path.expanduser(str(repo_dir))
        path = cls._worktree_path(branch_name, repo_dir=repo_dir)
        if os.path.exists(path):
            with contextlib.suppress(Exception):
                _run_git(["-C", repo_dir, "worktree", "remove", "--force", path],
                         timeout=30)
            if os.path.exists(path):
                shutil.rmtree(path, ignore_errors=True)
        _run_git(["-C", repo_dir, "worktree", "prune"], timeout=30)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        rc, out, err = _run_git(
            ["-C", repo_dir, "worktree", "add", "-b", str(branch_name), path,
             str(base_ref or "HEAD")], timeout=60)
        if rc != 0:
            combined = (out + err)
            if "already exists" in combined:
                rc, out, err = _run_git(
                    ["-C", repo_dir, "worktree", "add", path, str(branch_name)],
                    timeout=60)
            if rc != 0:
                raise RuntimeError(
                    f"git worktree add failed: {(out + err)[-500:].strip()}")
        return path

    @classmethod
    def diff_summary(cls, worktree_path):
        """Return (files_touched, git_diff_stat_and_patch_tail)."""
        wp = os.path.expanduser(str(worktree_path))
        files = []
        seen = set()

        def _add(name):
            name = str(name).strip().strip('"')
            if name and name not in seen:
                seen.add(name)
                files.append(name)

        # Untracked + modified names from porcelain status.
        _rc, out, _err = _run_git(["-C", wp, "status", "--porcelain"], timeout=30)
        for line in out.splitlines():
            if len(line) < 4:
                continue
            rest = line[3:].strip()
            if " -> " in rest:
                rest = rest.rsplit(" -> ", 1)[-1].strip()
            _add(rest)
        # Tracked diff names (covers committed-tree diff vs HEAD).
        for args in (["-C", wp, "diff", "--name-only", "HEAD"],
                     ["-C", wp, "diff", "--name-only"]):
            rc, out2, _e = _run_git(args, timeout=30)
            if rc == 0:
                for line in out2.splitlines():
                    _add(line)
                if out2.strip():
                    break

        rc, stat, _e = _run_git(["-C", wp, "diff", "--stat", "HEAD"], timeout=30)
        if rc != 0:
            rc, stat, _e = _run_git(["-C", wp, "diff", "--stat"], timeout=30)
        rc2, patch, _e2 = _run_git(["-C", wp, "diff", "HEAD"], timeout=30)
        if rc2 != 0:
            rc2, patch, _e2 = _run_git(["-C", wp, "diff"], timeout=30)
        stat_s = stat.strip()
        patch_s = patch or ""
        if stat_s and patch_s:
            stat_head = stat_s[:1200]
            avail = max(400, 4000 - len(stat_head) - 1)
            text = stat_head + "\n" + patch_s[-avail:]
        else:
            text = (stat_s or patch_s)[-4000:]
        return files, text.strip()

    @classmethod
    def head_sha(cls, worktree_path) -> str:
        if not worktree_path:
            return ""
        rc, out, _err = _run_git(
            ["-C", os.path.expanduser(str(worktree_path)), "rev-parse", "HEAD"],
            timeout=15)
        return out.strip() if rc == 0 else ""

    @classmethod
    def cleanup(cls, repo_dir, worktree_path) -> None:
        """Remove only this worktree; never touches the main tree."""
        if not worktree_path:
            return
        wp = os.path.expanduser(str(worktree_path))
        if repo_dir:
            _run_git(["-C", os.path.expanduser(str(repo_dir)), "worktree",
                      "remove", "--force", wp], timeout=30)
            _run_git(["-C", os.path.expanduser(str(repo_dir)), "worktree",
                      "prune"], timeout=30)
        if os.path.exists(wp):
            shutil.rmtree(wp, ignore_errors=True)


def _steer_messages(steers) -> list:
    msgs = []
    for s in steers or []:
        text = s.get("message") or s.get("goal") or s.get("text") or "" if isinstance(s, dict) else s
        text = str(text or "").strip()
        if text:
            msgs.append(text)
    return msgs


def _tail_line(text: str) -> str:
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    return lines[-1][:300] if lines else ""


def _heuristic(goal, pass_num, verify_ok, verify_tail, diff_text,
               tree_brief, steers, same_error_count, max_same_error):
    msgs = _steer_messages(steers)
    steer_text = "; ".join(msgs)
    tail_line = _tail_line(verify_tail) or _tail_line(diff_text)
    try:
        same = int(same_error_count or 0)
    except (TypeError, ValueError):
        same = 0
    try:
        cap = max(1, int(max_same_error))
    except (TypeError, ValueError):
        cap = 3

    # Circuit breaker wins for a failing pass that hit the cap; a green
    # verify overrides a stale counter.
    if not verify_ok and same >= cap:
        return {
            "action": "ESCALATE",
            "diagnosis": f"circuit-breaker: same error {same}x (circuit breaker "
                         f"at {cap}x)",
            "next_spec": "escalate to human; do not retry the same hypothesis",
            "branch_reason": f"repeated identical error {same}x: {tail_line}",
        }
    if verify_ok and not msgs:
        return {"action": "APPROVE",
                "diagnosis": "verifier green + clean diff",
                "next_spec": "", "branch_reason": ""}
    if verify_ok and msgs:
        return {
            "action": "STEER",
            "diagnosis": "verifier green but human steer pending: " + steer_text[:200],
            "next_spec": "Apply steer: " + steer_text,
            "branch_reason": "",
        }
    if same >= 2:
        nxt = ("Abandon this hypothesis and try a fresh approach. "
               "Do not repeat: " + (tail_line or "the failing step") + ".")
        if tree_brief:
            nxt += " Tree brief: " + str(tree_brief)[:600]
        if steer_text:
            nxt += " Steer: " + steer_text
        return {
            "action": "BRANCH",
            "diagnosis": f"same error {same}x on same hypothesis; branching to a "
                         "fresh hypothesis instead of repeating the dead "
                         "end",
            "next_spec": nxt,
            "branch_reason": "same error repeated {}x: {}".format(
                same, tail_line or "verification failed"),
        }
    diag = ("verification failed: " + tail_line) if tail_line else "verification failed"
    nxt = "Fix: " + (tail_line or "the failing verification step") + "."
    if steer_text:
        nxt += " Steer: " + steer_text + "."
    if tree_brief:
        nxt += " Tree brief: " + str(tree_brief)[:400]
    return {"action": "STEER", "diagnosis": diag,
            "next_spec": nxt, "branch_reason": ""}


def _parse_model_decision(stdout: str):
    text = str(stdout or "")
    decoder = json.JSONDecoder()
    best = None
    idx = 0
    while idx < len(text):
        pos = text.find("{", idx)
        if pos < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
        except ValueError:
            idx = pos + 1
            continue
        if isinstance(obj, dict):
            action = str(obj.get("action") or "").strip().upper()
            if action in _ALLOWED_ACTIONS:
                best = {
                    "action": action,
                    "diagnosis": str(obj.get("diagnosis") or "")[:1000],
                    "next_spec": str(obj.get("next_spec") or "")[:2000],
                    "branch_reason": str(obj.get("branch_reason") or "")[:1000],
                }
        idx = max(pos + 1, end)
    return best


def _run_model_cmd(cmd, context: dict):
    """Run the independent supervisor command; None on any failure."""
    try:
        timeout = int(os.environ.get("OMEGA_SUPERVISOR_TIMEOUT", "60"))
    except ValueError:
        timeout = 60
    dl = context.get("deadline_ts")
    if dl is not None and dl != "":
        try:
            remaining = float(dl) - time.time()
            if remaining <= 0:
                return None
            timeout = min(timeout, max(1, int(remaining)))
        except (TypeError, ValueError):
            pass
    env = dict(os.environ)
    env.update({
        "OMEGA_SUPERVISOR_GOAL": str(context.get("goal", "")),
        "OMEGA_SUPERVISOR_PASS_NUM": str(context.get("pass_num", "")),
        "OMEGA_SUPERVISOR_VERIFY_OK": "1" if context.get("verify_ok") else "0",
        "OMEGA_SUPERVISOR_VERIFY_TAIL": str(context.get("verify_tail", ""))[:2000],
        "OMEGA_SUPERVISOR_TREE_BRIEF": str(context.get("tree_brief", ""))[:2400],
        "OMEGA_SUPERVISOR_STEERS": "; ".join(
            _steer_messages(context.get("steers"))),
        "OMEGA_SUPERVISOR_DIFF": str(context.get("diff_text", ""))[:2000],
    })
    prompt = json.dumps(context, ensure_ascii=False, default=str)
    try:
        if isinstance(cmd, (list, tuple)):
            proc = subprocess.run(list(cmd), capture_output=True, text=True,
                                  timeout=max(1, timeout), env=env, input=prompt)
        else:
            proc = subprocess.run(str(cmd), shell=True, capture_output=True,
                                  text=True, timeout=max(1, timeout), env=env,
                                  input=prompt)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return _parse_model_decision(proc.stdout)


def supervise_pass(goal, pass_num, verify_ok, verify_tail, diff_text,
                   tree_brief, steers, same_error_count,
                   max_same_error=3, model_cmd=None, **_kw) -> dict:
    """Structured supervisor decision for one pass.

    Returns {"action", "diagnosis", "next_spec", "branch_reason"} with
    action in APPROVE|STEER|BRANCH|SLEEP|ESCALATE. A provided model_cmd
    (or OMEGA_SUPERVISOR_CMD when not offline) is tried first and its
    action validated; the deterministic heuristic is the fallback.
    """
    # Tolerate alias kwargs from alternate callers.
    if model_cmd is None:
        model_cmd = _kw.get("supervisor_cmd") or _kw.get("cmd")
    context = {
        "goal": goal, "pass_num": pass_num, "verify_ok": bool(verify_ok),
        "verify_tail": verify_tail, "diff_text": diff_text,
        "tree_brief": tree_brief, "steers": list(steers or []),
        "same_error_count": same_error_count,
        "max_same_error": max_same_error,
        "deadline_ts": _kw.get("deadline_ts"),
    }
    cmd = model_cmd
    if cmd is None and os.environ.get("OMEGA_MISSION_EXEC_OFFLINE") != "1":
        cmd = os.environ.get("OMEGA_SUPERVISOR_CMD") or None
    if cmd:
        decision = _run_model_cmd(cmd, context)
        if decision is not None:
            return decision
    return _heuristic(goal, pass_num, verify_ok, verify_tail, diff_text,
                      tree_brief, steers, same_error_count, max_same_error)
