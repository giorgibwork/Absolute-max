#!/usr/bin/env python3
"""artifact_sandbox — DeerFlow-style isolated artifact sub-sandbox.

Runs build steps in a throwaway scratch dir under $TMPDIR, records a full
trajectory (per-step rc, duration, changed files, hashes, stdout hash),
and finalizes to a durable trajectory JSON under
<singularity_root>/sandboxes/trajectories/<run_id>.json. Parents receive
only a compact ArtifactHandoff with verified SHA-256 artifact receipts.
diff_trajectories() finds the first divergent step and whether final
artifacts match bit-for-bit; replay_from_step() re-executes a trajectory
from a step with an optional override command (the fix).
"""
from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
import weakref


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


def _root(root: str | None = None) -> str:
    return os.path.abspath(str(root)) if root else singularity_root()


def _tmp_base() -> str:
    return os.environ.get("TMPDIR") or os.path.expanduser("~")


def trajectory_dir(root: str | None = None) -> str:
    return os.path.join(_root(root), "sandboxes", "trajectories")


def trajectory_path(run_id: str, root: str | None = None) -> str:
    rid = str(run_id)
    if not rid.endswith(".json"):
        rid += ".json"
    return os.path.join(trajectory_dir(root), os.path.basename(rid))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot(scratch: str) -> dict[str, str]:
    out: dict[str, str] = {}
    if not os.path.isdir(scratch):
        return out
    for cur, dirs, files in os.walk(scratch):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__", "node_modules"))
        for name in sorted(files):
            full = os.path.join(cur, name)
            rel = os.path.relpath(full, scratch).replace(os.sep, "/")
            try:
                out[rel] = _sha256_file(full)
            except OSError:
                continue
    return out


def _changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    keys = set(before) | set(after)
    return sorted(k for k in keys if before.get(k) != after.get(k))


def _matches(relpath: str, patterns: list[str]) -> bool:
    base = relpath.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatch(relpath, pat) or fnmatch.fnmatch(base, pat) or fnmatch.fnmatch(relpath, pat.lstrip("./"))
        for pat in patterns
    )


def _new_run_id(prefix: str = "run") -> str:
    return f"{prefix}-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"


class ArtifactSandbox:
    """Isolated scratch sandbox with staged files + step trajectory."""

    def __init__(
        self,
        run_id: str | None = None,
        stage_files: list[str] | None = None,
        base_cwd: str | None = None,
        root: str | None = None,
    ) -> None:
        self.run_id = str(run_id) if run_id else _new_run_id()
        self.root = _root(root)
        self.base_cwd = os.path.abspath(str(base_cwd)) if base_cwd else os.getcwd()
        self.scratch_dir = tempfile.mkdtemp(
            prefix=f"omega-sandbox-{self.run_id}-", dir=_tmp_base()
        )
        self.steps: list[dict] = []
        self.staged_files: list[str] = []
        self._baseline_text: dict[str, str] = {}
        for src in list(stage_files or []):
            self._stage_one(str(src))
        self.baseline_hashes = _snapshot(self.scratch_dir)
        self._started_ts = time.time()
        self._finalized: dict | None = None
        self._finalizer = weakref.finalize(self, shutil.rmtree, self.scratch_dir, True)

    def _stage_one(self, src: str) -> None:
        src_path = src if os.path.isabs(src) else os.path.join(self.base_cwd, src)
        if not os.path.isfile(src_path):
            return
        try:
            rel = os.path.relpath(src_path, self.base_cwd).replace(os.sep, "/")
        except ValueError:
            rel = os.path.basename(src_path)
        if not rel or rel == "." or rel.startswith("..") or os.path.isabs(rel):
            rel = os.path.basename(src_path)
        dest = os.path.join(self.scratch_dir, rel)
        os.makedirs(os.path.dirname(dest) or self.scratch_dir, exist_ok=True)
        shutil.copyfile(src_path, dest)
        self.staged_files.append(rel)
        try:
            with open(src_path, "rb") as f:
                data = f.read(65537)
            if len(data) <= 65536:
                self._baseline_text[rel] = data.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            pass

    def restore_baseline_files(self, files: dict[str, str]) -> None:
        """Write baseline text files into scratch (used by replay)."""
        for rel, text in (files or {}).items():
            dest = os.path.join(self.scratch_dir, rel)
            os.makedirs(os.path.dirname(dest) or self.scratch_dir, exist_ok=True)
            with open(dest, "w", encoding="utf-8") as f:
                f.write(str(text))
            self._baseline_text[rel] = str(text)
            if rel not in self.staged_files:
                self.staged_files.append(rel)
        self.baseline_hashes = _snapshot(self.scratch_dir)

    def run_step(
        self,
        name: str,
        cmd: str,
        *,
        timeout_s: int = 90,
        artifact_globs: list[str] | None = None,
    ) -> dict:
        before = _snapshot(self.scratch_dir)
        started = time.perf_counter()
        rc = 1
        stdout = ""
        stderr = ""
        try:
            proc = subprocess.run(
                ["bash", "-c", str(cmd)],
                cwd=self.scratch_dir,
                capture_output=True,
                text=True,
                timeout=int(timeout_s),
            )
            rc = int(proc.returncode)
            stdout = proc.stdout or ""
            stderr = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            rc = 124
            out = exc.stdout or ""
            err = exc.stderr or ""
            stdout = out.decode("utf-8", "ignore") if isinstance(out, bytes) else str(out)
            stderr = err.decode("utf-8", "ignore") if isinstance(err, bytes) else str(err)
            if not stderr:
                stderr = f"step timed out after {timeout_s}s"
        except OSError as exc:
            rc = 127
            stderr = f"{type(exc).__name__}: {exc}"
        duration_ms = int(round((time.perf_counter() - started) * 1000))
        after = _snapshot(self.scratch_dir)
        record = {
            "step_idx": len(self.steps) + 1,
            "index": len(self.steps),
            "name": str(name),
            "cmd": str(cmd),
            "rc": rc,
            "returncode": rc,
            "duration_ms": duration_ms,
            "changed_files": _changed(before, after),
            "file_hashes": after,
            "artifact_globs": list(artifact_globs or []),
            "stdout_sha256": _sha256_bytes(stdout.encode("utf-8", "ignore")),
            "stdout_tail": stdout[-2000:],
            "stderr_tail": stderr[-2000:],
        }
        self.steps.append(record)
        return record

    def _select_artifacts(self, final_hashes: dict[str, str]) -> list[str]:
        patterns: list[str] = []
        for step in self.steps:
            for pat in step.get("artifact_globs") or []:
                if pat not in patterns:
                    patterns.append(pat)
        if patterns:
            return sorted(r for r in final_hashes if _matches(r, patterns))
        return sorted(
            r for r, h in final_hashes.items() if self.baseline_hashes.get(r) != h
        )

    def _export_artifacts(self, export_dir: str, artifacts: list[dict]) -> list[str]:
        if not os.path.isdir(self.scratch_dir):
            raise RuntimeError(
                f"cannot export artifacts to {export_dir!r}: sandbox scratch_dir already cleaned"
            )
        exported: list[str] = []
        os.makedirs(str(export_dir), exist_ok=True)
        for art in artifacts:
            rel = str(art.get("relpath") or "")
            if not rel:
                continue
            src = os.path.join(self.scratch_dir, rel)
            dest = os.path.join(str(export_dir), rel)
            os.makedirs(os.path.dirname(dest) or str(export_dir), exist_ok=True)
            if os.path.isfile(src):
                shutil.copyfile(src, dest)
                exported.append(rel)
        return exported

    def finalize(self, export_dir: str | None = None, *, keep_scratch: bool = False) -> dict:
        if self._finalized is not None:
            if export_dir:
                exported = self._export_artifacts(str(export_dir), self._finalized.get("artifacts") or [])
                self._finalized["exported"] = exported
                if not keep_scratch:
                    self.cleanup()
                    self._finalized["scratch_cleaned"] = not os.path.exists(self.scratch_dir)
            return dict(self._finalized)
        final_hashes = _snapshot(self.scratch_dir)
        artifacts: list[dict] = []
        for rel in self._select_artifacts(final_hashes):
            full = os.path.join(self.scratch_dir, rel)
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            artifacts.append({"relpath": rel, "bytes": int(size), "sha256": final_hashes[rel]})
        total_ms = int(sum(int(s.get("duration_ms") or 0) for s in self.steps))
        ok = bool(self.steps) and all(int(s.get("rc", 1)) == 0 for s in self.steps)
        summary = (
            f"{self.run_id}: {len(self.steps)} step(s), ok={ok}, "
            f"{total_ms}ms, {len(artifacts)} artifact(s)"
        )
        tdir = trajectory_dir(self.root)
        os.makedirs(tdir, exist_ok=True)
        tpath = trajectory_path(self.run_id, self.root)
        trajectory = {
            "ok": ok,
            "run_id": self.run_id,
            "root": self.root,
            "scratch_dir": self.scratch_dir,
            "started_ts": self._started_ts,
            "finished_ts": time.time(),
            "steps": self.steps,
            "steps_count": len(self.steps),
            "total_ms": total_ms,
            "baseline_hashes": self.baseline_hashes,
            "final_hashes": final_hashes,
            "staged_files": list(self.staged_files),
            "baseline_files": dict(self._baseline_text),
            "artifacts": artifacts,
            "summary": summary,
            "trajectory_path": tpath,
        }
        fd, tmp = tempfile.mkstemp(dir=tdir, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(trajectory, indent=2, ensure_ascii=False, sort_keys=True))
            os.replace(tmp, tpath)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        exported: list[str] = []
        if export_dir:
            exported = self._export_artifacts(str(export_dir), artifacts)
        scratch_cleaned = False
        if not keep_scratch:
            self.cleanup()
            scratch_cleaned = not os.path.exists(self.scratch_dir)
        handoff = {
            "ok": ok,
            "run_id": self.run_id,
            "steps_count": len(self.steps),
            "total_ms": total_ms,
            "artifacts": artifacts,
            "trajectory_path": tpath,
            "summary": summary,
            "scratch_dir": self.scratch_dir,
            "scratch_cleaned": scratch_cleaned,
            "exported": exported,
            "steps": self.steps,
        }
        self._finalized = handoff
        return dict(handoff)

    def cleanup(self) -> None:
        finalizer = getattr(self, "_finalizer", None)
        if finalizer is not None and finalizer.alive:
            finalizer()
        else:
            shutil.rmtree(self.scratch_dir, ignore_errors=True)

    def __enter__(self) -> ArtifactSandbox:
        return self

    def __exit__(self, *exc) -> None:
        self.cleanup()


# Back-compat / spec alias.
Sandbox = ArtifactSandbox


class VirtualWriteOverlay:
    """ToolVisor (arXiv:2612.17637) virtual write overlay over a real root dir.

    Writes land ONLY in a session-private in-memory overlay plus an append
    log under ``$TMPDIR``; ``root_dir`` is never mutated until an explicit
    :meth:`commit`. ``delete_virtual`` records a tombstone. Traversal
    outside ``root_dir`` (absolute paths, ``..`` escapes) is rejected.
    """

    def __init__(self, root_dir: str) -> None:
        self.root_dir = os.path.abspath(str(root_dir))
        self._overlay: dict[str, str] = {}
        self._tombstones: set[str] = set()
        self._baseline: dict[str, str | None] = {}
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.scratch_dir = tempfile.mkdtemp(prefix="omega_virtual_overlay_", dir=base)
        self.log_path = os.path.join(self.scratch_dir, "overlay_log.jsonl")
        with open(self.log_path, "a", encoding="utf-8"):
            pass

    # -- guards / logging -------------------------------------------------
    def _safe_rel(self, rel_path: str) -> str:
        raw = str(rel_path).strip().replace("\\", "/")
        if not raw or raw.startswith("/") or re_match_absolute(raw):
            raise ValueError(f"virtual_path_must_be_relative:{rel_path!r}")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            raise ValueError(f"virtual_path_traversal:{rel_path!r}")
        rel = "/".join(parts)
        joined = os.path.abspath(os.path.join(self.root_dir, rel))
        if os.path.commonpath([self.root_dir, joined]) != self.root_dir:
            raise ValueError(f"virtual_path_escape:{rel_path!r}")
        return rel

    def _real_path(self, rel: str) -> str:
        return os.path.join(self.root_dir, *rel.split("/"))

    def _capture_baseline(self, rel: str) -> None:
        if rel in self._baseline:
            return
        real = self._real_path(rel)
        if os.path.isfile(real):
            try:
                self._baseline[rel] = _sha256_file(real)
            except OSError:
                self._baseline[rel] = None
        else:
            self._baseline[rel] = None

    def _log(self, op: str, rel: str, content: str | None = None) -> None:
        rec = {
            "op": op,
            "rel_path": rel,
            "sha256": _sha256_bytes(content.encode("utf-8")) if content is not None else None,
        }
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError:
            pass

    # -- virtual mutations (never touch root_dir) -------------------------
    def write_virtual(self, rel_path: str, content: str | bytes) -> dict:
        rel = self._safe_rel(rel_path)
        text = content.decode("utf-8", errors="replace") if isinstance(content, (bytes, bytearray)) else str(content)
        self._capture_baseline(rel)
        self._overlay[rel] = text
        self._tombstones.discard(rel)
        self._log("write", rel, text)
        return {"ok": True, "rel_path": rel, "sha256": _sha256_bytes(text.encode("utf-8")), "virtual": True}

    def delete_virtual(self, rel_path: str) -> dict:
        rel = self._safe_rel(rel_path)
        self._capture_baseline(rel)
        self._overlay.pop(rel, None)
        self._tombstones.add(rel)
        self._log("delete", rel)
        return {"ok": True, "rel_path": rel, "tombstone": True}

    # -- merged reads ------------------------------------------------------
    def read_merged(self, rel_path: str) -> str | None:
        rel = self._safe_rel(rel_path)
        if rel in self._tombstones:
            return None
        if rel in self._overlay:
            return self._overlay[rel]
        real = self._real_path(rel)
        if os.path.isfile(real):
            with open(real, encoding="utf-8", errors="replace") as f:
                return f.read()
        return None

    # -- diff / commit / rollback ------------------------------------------
    def diff_virtual(self) -> dict:
        created: dict[str, str] = {}
        modified: dict[str, str] = {}
        deleted: dict[str, str | None] = {}
        for rel, text in sorted(self._overlay.items()):
            digest = _sha256_bytes(text.encode("utf-8"))
            before = self._baseline.get(rel)
            if before is None and rel not in self._baseline:
                real = self._real_path(rel)
                before = _sha256_file(real) if os.path.isfile(real) else None
            if before is None:
                created[rel] = digest
            elif before != digest:
                modified[rel] = digest
        for rel in sorted(self._tombstones):
            deleted[rel] = self._baseline.get(rel)
        return {
            "ok": True,
            "created": created,
            "modified": modified,
            "deleted": deleted,
            "counts": {"created": len(created), "modified": len(modified), "deleted": len(deleted)},
        }

    def commit(self) -> dict:
        diff = self.diff_virtual()
        # Pre-validate every target inside root before mutating anything.
        targets: list[tuple[str, str]] = []
        for rel in list(diff["created"]) + list(diff["modified"]):
            self._safe_rel(rel)
            targets.append((rel, self._overlay[rel]))
        for rel in diff["deleted"]:
            self._safe_rel(rel)
        committed: list[str] = []
        for rel, text in targets:
            real = self._real_path(rel)
            parent = os.path.dirname(real)
            os.makedirs(parent, exist_ok=True)
            tmp = os.path.join(parent, f".virtual_commit_{uuid.uuid4().hex[:8]}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, real)
            committed.append(rel)
        deleted_applied: list[str] = []
        for rel in sorted(diff["deleted"]):
            real = self._real_path(rel)
            try:
                os.unlink(real)
                deleted_applied.append(rel)
            except FileNotFoundError:
                deleted_applied.append(rel)
        self._overlay.clear()
        self._tombstones.clear()
        self._baseline.clear()
        self._log("commit", "", None)
        return {
            "ok": True, "committed": committed, "deleted": deleted_applied,
            "counts": {"committed": len(committed), "deleted": len(deleted_applied)},
            "diff": diff,
        }

    def rollback(self) -> dict:
        discarded = sorted(set(self._overlay) | set(self._tombstones))
        untouched = True
        for rel, before in self._baseline.items():
            real = self._real_path(rel)
            now = None
            if os.path.isfile(real):
                try:
                    now = _sha256_file(real)
                except OSError:
                    now = None
            if now != before:
                untouched = False
        self._overlay.clear()
        self._tombstones.clear()
        self._baseline.clear()
        self._log("rollback", "", None)
        return {"ok": True, "rolled_back": discarded, "discarded_count": len(discarded), "root_untouched": untouched}

    def cleanup(self) -> None:
        with contextlib.suppress(OSError):
            shutil.rmtree(self.scratch_dir, ignore_errors=True)

    def close(self) -> None:
        self.cleanup()

    def __enter__(self) -> VirtualWriteOverlay:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()


def re_match_absolute(raw: str) -> bool:
    return bool(raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha()))


def load_trajectory(run: dict | str, *, root: str | None = None) -> dict:
    if isinstance(run, dict):
        return run
    text = str(run or "")
    candidates = [text]
    if not text.endswith(".json"):
        candidates.append(text + ".json")
    candidates.append(trajectory_path(text, root))
    if os.path.isfile(text) and text.endswith(".json"):
        candidates.insert(0, text)
    for cand in candidates:
        if cand and os.path.isfile(cand):
            with open(cand, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {"steps": []}
    raise FileNotFoundError(f"trajectory not found: {text}")


def _total_ms(traj: dict) -> int:
    if traj.get("total_ms") is not None:
        return int(traj.get("total_ms") or 0)
    return int(sum(int(s.get("duration_ms") or 0) for s in (traj.get("steps") or [])))


def _final_hashes(traj: dict) -> dict[str, str]:
    if isinstance(traj.get("final_hashes"), dict) and traj["final_hashes"]:
        return dict(traj["final_hashes"])
    steps = traj.get("steps") or []
    if steps and isinstance(steps[-1].get("file_hashes"), dict):
        return dict(steps[-1]["file_hashes"])
    return {}


def _artifact_map(traj: dict) -> dict[str, str]:
    arts = traj.get("artifacts")
    if isinstance(arts, list) and arts:
        out = {}
        for a in arts:
            if isinstance(a, dict) and a.get("relpath"):
                out[str(a["relpath"])] = str(a.get("sha256") or "")
        if out:
            return out
    return _final_hashes(traj)


def _step_rc(step: dict) -> int | None:
    rc = step.get("rc")
    if rc is None:
        rc = step.get("returncode")
    return None if rc is None else int(rc)


def _step_key(step: dict) -> tuple:
    rc = _step_rc(step)
    return (
        str(step.get("cmd") or ""),
        -1 if rc is None else rc,
        str(step.get("stdout_sha256") or ""),
        json.dumps(step.get("file_hashes") or {}, sort_keys=True),
    )


def diff_trajectories(run_a: dict | str, run_b: dict | str, *, root: str | None = None) -> dict:
    a = load_trajectory(run_a, root=root)
    b = load_trajectory(run_b, root=root)
    a_steps = list(a.get("steps") or [])
    b_steps = list(b.get("steps") or [])
    first_divergent: int | None = None
    first_index = None
    for i in range(max(len(a_steps), len(b_steps))):
        if i >= len(a_steps) or i >= len(b_steps):
            first_divergent, first_index = i + 1, i
            break
        if _step_key(a_steps[i]) != _step_key(b_steps[i]):
            first_divergent, first_index = i + 1, i
            break
    rc_deltas = []
    for i in range(max(len(a_steps), len(b_steps))):
        a_rc = _step_rc(a_steps[i]) if i < len(a_steps) else None
        b_rc = _step_rc(b_steps[i]) if i < len(b_steps) else None
        if a_rc != b_rc:
            rc_deltas.append({"step": i + 1, "index": i, "a_rc": a_rc, "b_rc": b_rc})
    a_final = _final_hashes(a)
    b_final = _final_hashes(b)
    hash_deltas = []
    for rel in sorted(set(a_final) | set(b_final)):
        if a_final.get(rel) != b_final.get(rel):
            hash_deltas.append({
                "path": rel, "relpath": rel,
                "a_sha256": a_final.get(rel, ""), "b_sha256": b_final.get(rel, ""),
            })
    a_arts = _artifact_map(a)
    b_arts = _artifact_map(b)
    bit_exact = bool(a_arts == b_arts) and bool(a_arts or b_arts or (a_final and a_final == b_final))
    a_ms = _total_ms(a)
    b_ms = _total_ms(b)
    speedup = round(a_ms / max(0.1, float(b_ms)), 6) if (a_ms or b_ms) else 1.0
    changed_paths = [d["path"] for d in hash_deltas]
    if first_divergent is None:
        fix_summary = "no divergence: trajectories are step-identical"
    elif rc_deltas:
        parts = [f"step {d['step']} rc {d['a_rc']}->{d['b_rc']}" for d in rc_deltas]
        fix_summary = "first divergence at step " + str(first_divergent) + "; rc transitions: " + ", ".join(parts)
        if changed_paths:
            fix_summary += "; differing artifacts: " + ", ".join(changed_paths[:6])
    else:
        fix_summary = f"first divergence at step {first_divergent} (outputs/hashes differ, rc same)"
        if changed_paths:
            fix_summary += "; differing artifacts: " + ", ".join(changed_paths[:6])
    if bit_exact and rc_deltas:
        fix_summary += "; final artifacts bit-exact"
    return {
        "ok": True,
        "run_a": a.get("run_id") or str(run_a),
        "run_b": b.get("run_id") or str(run_b),
        "first_divergent_step": first_divergent,
        "first_divergent_index": first_index,
        "rc_deltas": rc_deltas,
        "hash_deltas": hash_deltas,
        "bit_exact_outputs": bool(bit_exact),
        "bit_exact": bool(bit_exact),
        "speedup_ratio": speedup,
        "a_total_ms": a_ms,
        "b_total_ms": b_ms,
        "failure_to_fix_summary": fix_summary,
        "summary": fix_summary,
    }


def replay_from_step(
    run_id: str,
    *,
    start_step: int = 1,
    override_cmd: str | None = None,
    root: str | None = None,
) -> dict:
    original = load_trajectory(run_id, root=root)
    steps = list(original.get("steps") or [])
    if not steps:
        raise ValueError(f"cannot replay trajectory {original.get('run_id') or run_id!r}: no recorded steps")
    resolved_root = _root(root or original.get("root"))
    sandbox = ArtifactSandbox(
        run_id=_new_run_id(prefix=f"{original.get('run_id') or 'run'}-replay"),
        root=resolved_root,
    )
    try:
        baseline_files = original.get("baseline_files")
        if isinstance(baseline_files, dict) and baseline_files:
            sandbox.restore_baseline_files(
                {str(k): str(v) for k, v in baseline_files.items()}
            )
        start = max(1, int(start_step))
        for idx, step in enumerate(steps, start=1):
            # Re-run steps < start so start_step > 1 sees prior step filesystem state
            # and step indices align 1:1 with the original trajectory in diff_trajectories().
            if idx < start:
                cmd = str(step.get("cmd") or "")
                step_name = str(step.get("name") or f"step{idx}")
            else:
                cmd = str(override_cmd) if (idx == start and override_cmd) else str(step.get("cmd") or "")
                step_name = str(step.get("name") or f"step{idx}") + "-replay"
            sandbox.run_step(
                step_name,
                cmd,
                artifact_globs=list(step.get("artifact_globs") or []) or None,
            )
        handoff = sandbox.finalize()
        replay_traj = load_trajectory(handoff["trajectory_path"], root=resolved_root)
        diff = diff_trajectories(original, replay_traj, root=resolved_root)
        return {
            "ok": bool(handoff.get("ok")),
            "run_id": sandbox.run_id,
            "original_run_id": original.get("run_id") or str(run_id),
            "start_step": start,
            "replay_handoff": handoff,
            "handoff": handoff,
            "diff": diff,
            "trajectory_path": handoff.get("trajectory_path"),
        }
    finally:
        sandbox.cleanup()


def list_trajectories(*, root: str | None = None) -> list[dict]:
    tdir = trajectory_dir(root)
    out: list[dict] = []
    if os.path.isdir(tdir):
        for name in sorted(os.listdir(tdir)):
            if name.endswith(".json") and not name.startswith(".tmp"):
                path = os.path.join(tdir, name)
                rid = name[:-5]
                out.append({"run_id": rid, "trajectory_path": path,
                            "bytes": os.path.getsize(path)})
    return out


def status(*, root: str | None = None) -> dict:
    runs = list_trajectories(root=root)
    return {
        "ok": True, "root": _root(root), "trajectory_dir": trajectory_dir(root),
        "sandbox_trajectories": len(runs), "count": len(runs),
        "trajectories": runs[:20],
    }


def _selftest_seed(root: str) -> tuple[str, str]:
    seed_dir = os.path.join(root, "seed-src")
    os.makedirs(seed_dir, exist_ok=True)
    buggy = os.path.join(seed_dir, "seed_buggy.txt")
    good = os.path.join(seed_dir, "seed_good.txt")
    with open(buggy, "w", encoding="utf-8") as f:
        f.write("VALUE = 1\n")
    with open(good, "w", encoding="utf-8") as f:
        f.write("VALUE = 42\n")
    return buggy, good


def run_selftest() -> dict:
    base = os.environ.get("TMPDIR") or os.path.expanduser("~")
    td = tempfile.mkdtemp(prefix="sandbox-selftest-", dir=base)
    checks: dict[str, bool] = {}
    try:
        buggy, good = _selftest_seed(td)
        verify = 'python3 -c "from app import VALUE; assert VALUE == 42"'
        a = ArtifactSandbox(stage_files=[buggy], base_cwd=os.path.dirname(buggy), root=td)
        a.run_step("stage-app", "cp seed_buggy.txt app.py", artifact_globs=["app.py"])
        a.run_step("verify", verify)
        ha = a.finalize()
        b = ArtifactSandbox(stage_files=[good], base_cwd=os.path.dirname(good), root=td)
        b.run_step("stage-app", "cp seed_good.txt app.py", artifact_globs=["app.py"])
        b.run_step("verify", verify)
        hb = b.finalize()
        checks["a_fails"] = ha["ok"] is False
        checks["b_passes"] = hb["ok"] is True
        checks["a_receipts"] = len(ha["artifacts"]) == 1 and len(ha["artifacts"][0]["sha256"]) == 64
        checks["scratch_cleaned"] = ha["scratch_cleaned"] is True and not os.path.exists(a.scratch_dir)
        checks["trajectory_saved"] = os.path.isfile(ha["trajectory_path"])
        diff = diff_trajectories(ha["run_id"], hb["run_id"], root=td)
        checks["first_divergent_step_1"] = diff["first_divergent_step"] == 1
        checks["not_bit_exact_ab"] = diff["bit_exact_outputs"] is False
        checks["rc_delta_present"] = any(d["a_rc"] == 1 and d["b_rc"] == 0 for d in diff["rc_deltas"])
        replay = replay_from_step(ha["run_id"], start_step=1,
                                  override_cmd="printf 'VALUE = 42\\n' > app.py", root=td)
        checks["replay_ok"] = replay["replay_handoff"]["ok"] is True
        diff_replay_b = diff_trajectories(replay["run_id"], hb["run_id"], root=td)
        checks["replay_bit_exact_vs_b"] = diff_replay_b["bit_exact_outputs"] is True
        ok = all(checks.values())
        return {"ok": ok, "checks": checks, "root": td,
                "a": {k: ha[k] for k in ("ok", "run_id", "artifacts", "trajectory_path")},
                "b_ok": hb["ok"], "diff": diff, "replay_bit_exact": diff_replay_b["bit_exact_outputs"]}
    finally:
        shutil.rmtree(td, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="artifact_sandbox — isolated steps + replay/diff")
    sub = ap.add_subparsers(dest="subcmd", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--cmd", required=True)
    p_run.add_argument("--name", default="step1")
    p_run.add_argument("--export-dir", default=None)
    p_diff = sub.add_parser("diff")
    p_diff.add_argument("run_a")
    p_diff.add_argument("run_b")
    p_rep = sub.add_parser("replay")
    p_rep.add_argument("run_id")
    p_rep.add_argument("--start-step", type=int, default=1)
    p_rep.add_argument("--override-cmd", default=None)
    sub.add_parser("list")
    sub.add_parser("status")
    sub.add_parser("selftest")
    args = ap.parse_args(argv)
    if args.subcmd == "run":
        sandbox = ArtifactSandbox()
        try:
            sandbox.run_step(args.name, args.cmd)
            result = sandbox.finalize(export_dir=args.export_dir)
        finally:
            sandbox.cleanup()
        print(json.dumps({k: result[k] for k in ("ok", "run_id", "steps_count", "total_ms", "artifacts", "trajectory_path", "summary")}, indent=2, ensure_ascii=False))
        return 0 if result.get("ok") else 1
    if args.subcmd == "diff":
        result = diff_trajectories(args.run_a, args.run_b)
    elif args.subcmd == "replay":
        result = replay_from_step(args.run_id, start_step=args.start_step, override_cmd=args.override_cmd)
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str)[:8000])
        return 0 if result.get("ok") else 1
    elif args.subcmd == "list":
        result = {"ok": True, "trajectories": list_trajectories()}
    elif args.subcmd == "selftest":
        result = run_selftest()
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str)[:8000])
        return 0 if result.get("ok") else 1
    else:
        result = status()
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
