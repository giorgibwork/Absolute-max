#!/usr/bin/env python3
"""persistent_tree — Pi-style append-only JSONL tree for OMEGA Persistent Mode.

Stdlib-only. The tree is one JSON object per line (append-only, flushed +
fsynced on every node). Lines that are blank or corrupt are skipped on
load so a crash mid-append never breaks later passes.

Node schema (all keys always present after append_node):
    {id, parent_id, ts, mission_id, pass_num, branch, git_sha,
     hypothesis, action, files_touched: list[str], error_norm,
     verdict, diagnosis, branch_summary}
"""
from __future__ import annotations

import json
import os
import secrets
import time

__all__ = [
    "append_node", "load_tree", "active_lineage", "branch_count",
    "build_compacted_brief", "make_branch_summary", "default_tree_path",
]

_FAILED_VERDICTS = ("FAIL", "BRANCH", "STEER")
_GREEN_VERDICTS = ("PASS", "APPROVE", "DONE")


def default_tree_path(state_path: str = None) -> str:
    """OMEGA_PERSISTENT_TREE, else persistent_tree.jsonl beside the state file."""
    env = os.environ.get("OMEGA_PERSISTENT_TREE")
    if env:
        return os.path.expanduser(env)
    sp = state_path or os.environ.get("OMEGA_PERSISTENT_STATE") or ""
    if sp:
        return os.path.join(os.path.dirname(os.path.expanduser(sp)),
                            "persistent_tree.jsonl")
    return os.path.expanduser("~/.antigem/omega/queue/persistent_tree.jsonl")


def _new_id(existing: set) -> str:
    for _ in range(64):
        cand = secrets.token_hex(4)
        if cand not in existing:
            return cand
    return secrets.token_hex(8)


def append_node(tree_path: str, node: dict) -> dict:
    """Append one node as a single JSON line (flushed + fsynced).

    Generates a short hex ``id`` when missing and sets ``ts``. Missing
    schema keys get safe defaults. Returns the stored node.
    """
    if node is None:
        node = {}
    out = dict(node)
    path = tree_path or default_tree_path()
    existing_ids = {n.get("id") for n in load_tree(path) if n.get("id")}
    if not out.get("id"):
        out["id"] = _new_id(existing_ids)
    if not out.get("ts"):
        out["ts"] = time.time()
    out.setdefault("parent_id", "")
    out.setdefault("mission_id", "")
    out.setdefault("pass_num", 0)
    out.setdefault("branch", "")
    out.setdefault("git_sha", "")
    out.setdefault("hypothesis", "")
    out.setdefault("action", "")
    files = out.get("files_touched")
    if not isinstance(files, list):
        files = [] if files is None else [str(files)]
    out["files_touched"] = [str(f) for f in files]
    out.setdefault("error_norm", "")
    out.setdefault("verdict", "")
    out.setdefault("diagnosis", "")
    out.setdefault("branch_summary", "")

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    line = json.dumps(out, ensure_ascii=False)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    return out


def load_tree(tree_path: str) -> list:
    """Load all valid nodes; blank/corrupt lines are skipped safely."""
    path = tree_path or default_tree_path()
    if not path or not os.path.isfile(path):
        return []
    nodes = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    nodes.append(obj)
    except OSError:
        return nodes
    return nodes


def active_lineage(nodes: list, leaf_id: str = None) -> list:
    """Walk parent_id from leaf back to root; return root->leaf order.

    Cycle-safe. When leaf_id is falsy the last node is treated as the
    leaf (the current end of the tree). Unknown leaf -> [].
    """
    if not nodes:
        return []
    by_id = {}
    for n in nodes:
        if isinstance(n, dict) and n.get("id"):
            by_id[n["id"]] = n
    leaf = leaf_id
    if not leaf:
        leaf = nodes[-1].get("id") if isinstance(nodes[-1], dict) else None
    if not leaf or leaf not in by_id:
        return []
    chain = []
    seen = set()
    cur = by_id[leaf]
    while cur is not None:
        cid = cur.get("id")
        if cid in seen:  # cycle guard
            break
        seen.add(cid)
        chain.append(cur)
        pid = cur.get("parent_id") or ""
        if not pid or pid not in by_id:
            break
        cur = by_id[pid]
    chain.reverse()
    return chain


def branch_count(nodes: list) -> int:
    """Distinct non-empty branch names."""
    branches = set()
    for n in nodes or []:
        if isinstance(n, dict):
            b = str(n.get("branch") or "").strip()
            if b:
                branches.add(b)
    return len(branches)


def _truncate_middle(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars < 20:
        return text[:max_chars]
    head_len = int(max_chars * 0.6)
    tail_len = max_chars - head_len - 3
    return text[:head_len] + "..." + text[-tail_len:]


def build_compacted_brief(nodes: list, leaf_id: str = None,
                          max_chars: int = 2400) -> str:
    """Pi-style cumulative compaction over the active lineage.

    Never forgets (within the char budget): deduplicated union of
    files_touched across the lineage, every failed hypothesis
    (FAIL/BRANCH/STEER with error_norm + diagnosis), branch summaries,
    and the last green git_sha — so pass 20 still sees pass 1's file
    list and every dead end already tried.
    """
    lineage = active_lineage(nodes, leaf_id) if nodes else []
    if not lineage:
        return ""

    files = []
    seen_files = set()
    for n in lineage:
        for f in n.get("files_touched") or []:
            f = str(f)
            if f and f not in seen_files:
                seen_files.add(f)
                files.append(f)

    failed_lines = []
    for n in lineage:
        verdict_u = str(n.get("verdict") or "").upper()
        is_failed = verdict_u in _FAILED_VERDICTS or (n.get("verify_ok") is False and verdict_u not in _GREEN_VERDICTS)
        if is_failed:
            err = str(n.get("error_norm") or "").strip()
            diag = str(n.get("diagnosis") or "").strip()
            hyp = str(n.get("hypothesis") or "").strip()
            bits = [b for b in (err, diag, hyp) if b]
            if bits:
                failed_lines.append(
                    "- [{} pass={} branch={}] {}".format(
                        str(n.get("verdict") or "FAIL"), n.get("pass_num", ""),
                        n.get("branch") or "", " :: ".join(bits)[:300]))
        for fh in n.get("failed_hypotheses") or []:
            if isinstance(fh, dict):
                f_bits = [str(fh.get(k) or "").strip() for k in ("error_norm", "diagnosis", "hypothesis") if fh.get(k)]
                if f_bits:
                    failed_lines.append("- [FAIL] " + " :: ".join(f_bits)[:300])
            elif fh:
                failed_lines.append("- [FAIL] " + str(fh)[:300])

    summaries = []
    seen_summaries = set()
    for n in lineage:
        s = str(n.get("branch_summary") or "").strip()
        if s and s not in seen_summaries:
            seen_summaries.add(s)
            summaries.append(s)

    last_green_sha = ""
    for n in reversed(lineage):
        is_green = str(n.get("verdict") or "").upper() in _GREEN_VERDICTS or n.get("verify_ok") is True
        if is_green and str(n.get("git_sha") or "").strip():
            last_green_sha = str(n["git_sha"]).strip()
            break

    last_diag = ""
    for n in reversed(lineage):
        if str(n.get("diagnosis") or "").strip():
            last_diag = str(n["diagnosis"]).strip()
            break

    leaf = lineage[-1].get("id", "")
    lines = [
        "[compacted tree brief leaf={} nodes={}]".format(leaf, len(lineage)),
        "files_touched: " + (", ".join(files) if files else "(none)"),
        "last_green_sha: " + (last_green_sha or "none"),
    ]
    if summaries:
        lines.append("branch_summaries:")
        for s in summaries:
            lines.append("- " + s[:400])
    if failed_lines:
        lines.append("failed_hypotheses:")
        lines.extend(failed_lines)
    if last_diag:
        lines.append("last_diagnosis: " + last_diag[:300])

    text = "\n".join(lines)
    return _truncate_middle(text, int(max_chars))


def make_branch_summary(abandoned_nodes: list, reason: str) -> str:
    """Concise structured summary of an abandoned branch.

    Captures what was tried, how it failed, and which files it touched
    so the new branch never repeats the dead end.
    """
    reason = str(reason or "").strip()
    nodes = [n for n in (abandoned_nodes or []) if isinstance(n, dict)]
    head = "branch abandoned"
    if reason:
        head += " ({})".format(reason[:200])
    if not nodes:
        return head + ": no nodes recorded."

    tried = []
    files = []
    seen_files = set()
    for n in nodes:
        hyp = str(n.get("hypothesis") or "").strip()
        err = str(n.get("error_norm") or "").strip()
        diag = str(n.get("diagnosis") or "").strip()
        verdict = str(n.get("verdict") or "?")
        desc = " :: ".join(b for b in (hyp, err, diag) if b)
        tried.append("[{} pass={}] {}".format(
            verdict, n.get("pass_num", ""), desc[:220] or "(no detail)"))
        for f in n.get("files_touched") or []:
            f = str(f)
            if f and f not in seen_files:
                seen_files.add(f)
                files.append(f)

    parts = [head + "."]
    parts.append("tried: " + "; ".join(tried))
    if files:
        parts.append("files_touched: " + ", ".join(files[:20]))
    parts.append("do not repeat this hypothesis.")
    return _truncate_middle(" ".join(parts), 900)
