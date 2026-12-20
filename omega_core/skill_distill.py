"""OMEGA Skill Distillation: Post-Session Experience-to-Skill Compactor ($0).

Closes the compounding self-improvement loop across Ralph Loop + Outer Loop +
runtime error traces (inspired by OpenViking / CounterMem / Adaptive Auto-Harness):
  - Scans real finished runs from ~/.antigem/omega/outer_loop/candidates/,
    ~/.antigem/omega/ralph/, and ~/.antigem/state/errors.jsonl.
  - Distills verified wins (WINNING_PATTERN) and caught regressions / stuck loops
    (ANTI_PATTERN) into compact, deduplicated 1-line rules.
  - Enforces a hard anti-bloat cap (max_rules=40) to prevent instruction bloat.
  - Exposes get_prompt_rules() so omega outer-loop automatically avoids past
    failure modes on future iterations, and syncs a clean Obsidian index note.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import time
from pathlib import Path
from typing import Any

from omega_core import fast_json

HOME = Path.home()
OMEGA_DIR = HOME / ".antigem" / "omega"
OUTER_CANDIDATES_DIR = OMEGA_DIR / "outer_loop" / "candidates"
RALPH_DIR = OMEGA_DIR / "ralph"
ERRORS_JSONL = HOME / ".antigem" / "state" / "errors.jsonl"
SKILLS_DB_PATH = OMEGA_DIR / "distilled_skills.json"
OBSIDIAN_INDEX_PATH = Path("/sdcard/Documents/OmegaVault/Distilled-Skills-Index.md")
DEFAULT_MAX_RULES = 40


def _sig(kind: str, trigger: str) -> str:
    norm = re.sub(r"\s+", " ", f"{kind}:{trigger}".strip().lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


def _load_db(db_path: Path = SKILLS_DB_PATH) -> dict[str, Any]:
    if db_path.exists():
        try:
            data = fast_json.loads(db_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("rules"), dict):
                return data
        except Exception:
            pass
    return {"version": 1, "updated_at": 0.0, "total_distill_runs": 0, "rules": {}}


def _save_db(db: dict[str, Any], db_path: Path = SKILLS_DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(fast_json.dumps(db, indent=2), encoding="utf-8")
    os.replace(tmp, db_path)


def _upsert_rule(
    db: dict[str, Any],
    *,
    kind: str,
    source: str,
    trigger: str,
    rule: str,
    now: float,
) -> bool:
    sid = _sig(kind, trigger)
    rules: dict[str, Any] = db["rules"]
    existing = rules.get(sid)
    if existing:
        existing["evidence_count"] = int(existing.get("evidence_count", 1)) + 1
        existing["last_seen"] = round(now, 2)
        if source not in existing.get("sources", []):
            existing.setdefault("sources", []).append(source)
            existing["sources"] = existing["sources"][-8:]
        return False
    rules[sid] = {
        "id": sid,
        "kind": kind,
        "trigger": trigger[:140],
        "rule": rule[:260],
        "evidence_count": 1,
        "first_seen": round(now, 2),
        "last_seen": round(now, 2),
        "sources": [source],
    }
    return True


def _prune_rules(db: dict[str, Any], max_rules: int = DEFAULT_MAX_RULES) -> int:
    rules: dict[str, Any] = db["rules"]
    if len(rules) <= max_rules:
        return 0
    ranked = sorted(
        rules.items(),
        key=lambda kv: (int(kv[1].get("evidence_count", 1)), float(kv[1].get("last_seen", 0.0))),
        reverse=True,
    )
    keep = dict(ranked[:max_rules])
    removed = len(rules) - len(keep)
    db["rules"] = keep
    return removed


def _extract_from_outer_loop(candidates_dir: Path) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    if not candidates_dir.exists():
        return found
    for run_dir in sorted(candidates_dir.iterdir(), key=lambda p: p.name):
        if not run_dir.is_dir() or not re.fullmatch(r"run_\d+", run_dir.name):
            continue
        mf_p = run_dir / "manifest.json"
        sc_p = run_dir / "score.json"
        if not mf_p.exists() or not sc_p.exists():
            continue
        try:
            mf = fast_json.loads(mf_p.read_text(encoding="utf-8"))
            sc = fast_json.loads(sc_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        decision = str(mf.get("decision") or "")
        reason = str(mf.get("reason") or "")
        files = mf.get("safety", {}).get("touched_files") or mf.get("target_files") or []
        f_label = ",".join(files[:3]) if files else "repo"

        if decision == "REJECTED":
            weak = ",".join(sc.get("weaknesses") or [reason])
            found.append({
                "kind": "ANTI_PATTERN",
                "source": f"outer_loop:{run_dir.name}",
                "trigger": f"{f_label}::{reason}",
                "rule": f"Avoid edits on {f_label} that trigger {reason} ({weak}); verify ruff and held-out tests before proposing.",
            })
        elif decision == "ACCEPTED":
            hyp = str(mf.get("hypothesis") or "verified improvement")[:120]
            found.append({
                "kind": "WINNING_PATTERN",
                "source": f"outer_loop:{run_dir.name}",
                "trigger": f"{f_label}::{hyp}",
                "rule": f"Verified win on {f_label} (fitness={sc.get('fitness')}): {hyp}.",
            })
    return found


def _extract_from_ralph(ralph_dir: Path) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    if not ralph_dir.exists():
        return found
    for jdir in sorted(ralph_dir.iterdir(), key=lambda p: p.name):
        sp = jdir / "state.json"
        if not jdir.is_dir() or not sp.exists():
            continue
        try:
            st = fast_json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            continue
        status = str(st.get("status") or "")
        reason = str(st.get("reason") or "")
        jid = str(st.get("job_id") or jdir.name)
        if status in ("STUCK_LOOP", "CIRCUIT_OPEN"):
            found.append({
                "kind": "ANTI_PATTERN",
                "source": f"ralph:{jid}",
                "trigger": f"ralph:{jid}:{status}",
                "rule": f"Job {jid} halted with {status} ({reason}); change strategy or add a pre-check before retrying.",
            })
        elif status == "COMPLETED":
            found.append({
                "kind": "WINNING_PATTERN",
                "source": f"ralph:{jid}",
                "trigger": f"ralph:{jid}:COMPLETED",
                "rule": f"Job {jid} completed cleanly in {st.get('iter')} iters ({reason}).",
            })
    return found


def _extract_from_errors(errors_path: Path) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    if not errors_path.exists():
        return found
    tag_counts: dict[str, int] = {}
    for ln in errors_path.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]:
        if not ln.strip():
            continue
        try:
            obj = fast_json.loads(ln)
            tag = str(obj.get("tag") or obj.get("where") or "runtime_error")
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
        except Exception:
            continue
    for tag, cnt in sorted(tag_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]:
        if cnt >= 2:
            found.append({
                "kind": "ANTI_PATTERN",
                "source": "errors_jsonl",
                "trigger": f"error_tag:{tag}",
                "rule": f"Recurring runtime error tag '{tag}' ({cnt}x recent); add explicit guard or fallback.",
            })
    return found


def _write_obsidian_index(db: dict[str, Any], out_path: Path = OBSIDIAN_INDEX_PATH) -> bool:
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        rules = sorted(
            db["rules"].values(),
            key=lambda r: (int(r.get("evidence_count", 1)), float(r.get("last_seen", 0.0))),
            reverse=True,
        )
        lines = [
            "# OMEGA Distilled Skills Index",
            "",
            f"Auto-distilled rules: **{len(rules)}** (hard cap {DEFAULT_MAX_RULES} to prevent bloat).",
            "",
        ]
        for r in rules:
            lines.append(
                f"- **[{r['kind']}]** (x{r['evidence_count']}) `{r['trigger']}` — {r['rule']}"
            )
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False


def distill_experience(
    *,
    candidates_dir: Path = OUTER_CANDIDATES_DIR,
    ralph_dir: Path = RALPH_DIR,
    errors_path: Path = ERRORS_JSONL,
    db_path: Path = SKILLS_DB_PATH,
    obsidian_path: Path | None = OBSIDIAN_INDEX_PATH,
    max_rules: int = DEFAULT_MAX_RULES,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Distill finished outer-loop, ralph-loop, and error traces into compact rules."""
    now = time.time()
    db = _load_db(db_path)

    extracted = (
        _extract_from_outer_loop(candidates_dir)
        + _extract_from_ralph(ralph_dir)
        + _extract_from_errors(errors_path)
    )

    # Track processed signal keys durably so pruned/old signals are never re-ingested
    processed: set[str] = set(db.get("processed_signals") or [])
    added = 0
    updated = 0
    for item in extracted:
        dedup_key = f"{item['kind']}|{item['trigger']}|{item['source']}"
        if dedup_key in processed:
            continue
        processed.add(dedup_key)
        is_new = _upsert_rule(
            db,
            kind=item["kind"],
            source=item["source"],
            trigger=item["trigger"],
            rule=item["rule"],
            now=now,
        )
        if is_new:
            added += 1
        else:
            updated += 1
    db["processed_signals"] = sorted(processed)[-500:]

    llm_refined = False
    if use_llm and db["rules"]:
        from omega_core.llm_pool import call_free_llm

        sample = list(db["rules"].values())[:8]
        prompt = (
            "Compress these agent execution lessons into one crisp meta-rule (<= 160 chars) "
            "that prevents repeat coding regressions. Return plain text only.\n"
            + "\n".join(f"- [{r['kind']}] {r['rule']}" for r in sample)
        )
        res = call_free_llm(prompt, max_tokens=160, timeout_s=20.0, json_mode=False)
        if res.get("ok") and res.get("text"):
            _upsert_rule(
                db,
                kind="META_RULE",
                source=f"llm:{res.get('provider', 'pool')}",
                trigger="meta_synthesis",
                rule=res["text"].strip().replace("\n", " ")[:220],
                now=now,
            )
            llm_refined = True

    pruned = _prune_rules(db, max_rules=max_rules)
    db["updated_at"] = round(now, 2)
    db["total_distill_runs"] = int(db.get("total_distill_runs", 0)) + 1
    _save_db(db, db_path)

    obsidian_synced = _write_obsidian_index(db, obsidian_path) if obsidian_path else False

    return {
        "ok": True,
        "scanned_signals": len(extracted),
        "new_rules_added": added,
        "rules_updated": updated,
        "rules_pruned": pruned,
        "total_active_rules": len(db["rules"]),
        "llm_refined": llm_refined,
        "obsidian_synced": obsidian_synced,
        "db_path": str(db_path),
    }


def _extract_rules_heuristic_md(text: str, source: str) -> list[dict[str, str]]:
    """Offline fallback: extract explicit rules, gotchas, and fixes from a markdown chat export."""
    found: list[dict[str, str]] = []
    pat = re.compile(
        r"\b(never|always|must|workaround|gotcha|bug|fixed|avoid|do not|don't)\b",
        re.IGNORECASE,
    )
    for raw in text.splitlines():
        line = re.sub(r"^[#>*\-\d.\s]+", "", raw).strip()
        if len(line) < 28 or len(line) > 240 or "```" in line or line.startswith("http"):
            continue
        if pat.search(line):
            low = line.lower()
            kind = "ANTI_PATTERN" if any(k in low for k in ("never", "avoid", "bug", "don't", "do not", "failed")) else "WORKFLOW_RULE"
            trig = re.sub(r"[^a-z0-9]+", "_", low)[:48].strip("_") or "chat_rule"
            found.append({
                "kind": kind,
                "source": source,
                "trigger": f"md:{trig}",
                "rule": line[:240],
            })
            if len(found) >= 8:
                break
    return found


def distill_markdown_file(
    md_path: str | Path,
    *,
    db_path: Path = SKILLS_DB_PATH,
    obsidian_path: Path | None = OBSIDIAN_INDEX_PATH,
    max_rules: int = DEFAULT_MAX_RULES,
    use_llm: bool = True,
    model: str = "helium",
) -> dict[str, Any]:
    """Distill reusable wins, gotchas, and workflow rules from a full Markdown chat/doc file."""
    fp = Path(md_path).expanduser().resolve()
    if not fp.exists():
        return {"ok": False, "error": f"file_not_found:{fp}"}
    raw_text = fp.read_text(encoding="utf-8", errors="replace")
    if not raw_text.strip():
        return {"ok": False, "error": "empty_file"}

    now = time.time()
    db = _load_db(db_path)
    src_tag = f"md:{fp.name}:{hashlib.sha256(raw_text.encode('utf-8')).hexdigest()[:8]}"

    # Chunk large transcripts into <= 8000-char slices (cap at 6 slices so even huge chats stay fast)
    chunk_size = 8000
    chunks = [raw_text[i : i + chunk_size] for i in range(0, min(len(raw_text), chunk_size * 6), chunk_size)]
    extracted: list[dict[str, str]] = []
    llm_used = False

    model_used = ""
    if use_llm:
        from omega_core.harness import call_provider
        from omega_core.llm_pool import call_free_llm

        model_map = {
            "helium": "agy/gemini-helium-high",
            "hydrogen": "agy/gemini-4-hydrogen-high",
        }
        preferred = model_map.get(model.lower(), model)
        cascade = [preferred] + [
            m for m in ("agy/gemini-helium-high", "agy/gemini-4-hydrogen-high") if m != preferred
        ]

        def _ask_distill(p_text: str) -> tuple[str, str]:
            for spec in cascade:
                res = call_provider(
                    spec,
                    [{"role": "user", "content": p_text}],
                    max_tokens=2048,
                    timeout_s=35.0,
                )
                if res.get("ok") and res.get("text"):
                    return str(res["text"]), spec
            res = call_free_llm(p_text, max_tokens=2048, timeout_s=25.0, json_mode=True)
            if res.get("ok") and res.get("text"):
                return str(res["text"]), str(res.get("model") or res.get("provider") or "llm_pool")
            return "", ""

        for idx, ch in enumerate(chunks, 1):
            prompt = (
                "Extract ONLY high-signal, reusable engineering rules, verified fixes, "
                "or gotchas from this chat transcript chunk. Ignore chitchat, greetings, "
                "and one-off status updates. Return STRICT JSON: "
                '{"rules": [{"kind": "WINNING_PATTERN"|"ANTI_PATTERN"|"WORKFLOW_RULE", '
                '"trigger": "short_snake_key", "rule": "1-sentence actionable rule"}]}. '
                "Return at most 4 rules for this chunk.\n\n"
                f"Chunk {idx}/{len(chunks)}:\n{ch}"
            )
            raw_txt, used_m = _ask_distill(prompt)
            if not raw_txt:
                continue
            model_used = used_m
            try:
                txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt.strip(), flags=re.IGNORECASE)
                start = txt.find("{")
                end = txt.rfind("}")
                parsed = fast_json.loads(txt[start : end + 1] if start != -1 and end > start else txt)
                for item in (parsed.get("rules") or [])[:4]:
                    rule_txt = str(item.get("rule") or "").strip()
                    trig = str(item.get("trigger") or "chat_lesson").strip()
                    kind = str(item.get("kind") or "WORKFLOW_RULE").upper()
                    if kind not in ("WINNING_PATTERN", "ANTI_PATTERN", "WORKFLOW_RULE"):
                        kind = "WORKFLOW_RULE"
                    if len(rule_txt) >= 15:
                        extracted.append({
                            "kind": kind,
                            "source": f"{src_tag}:c{idx}",
                            "trigger": trig[:120],
                            "rule": rule_txt[:260],
                        })
                        llm_used = True
            except Exception:
                continue

    if not extracted:
        extracted = _extract_rules_heuristic_md(raw_text, src_tag)

    processed: set[str] = set(db.get("processed_signals") or [])
    added = 0
    updated = 0
    for item in extracted:
        dedup_key = f"{item['kind']}|{item['trigger']}|{item['source']}"
        if dedup_key in processed:
            continue
        processed.add(dedup_key)
        is_new = _upsert_rule(
            db,
            kind=item["kind"],
            source=item["source"],
            trigger=item["trigger"],
            rule=item["rule"],
            now=now,
        )
        if is_new:
            added += 1
        else:
            updated += 1

    db["processed_signals"] = sorted(processed)[-500:]
    pruned = _prune_rules(db, max_rules=max_rules)
    db["updated_at"] = round(now, 2)
    db["total_distill_runs"] = int(db.get("total_distill_runs", 0)) + 1
    _save_db(db, db_path)
    obsidian_synced = _write_obsidian_index(db, obsidian_path) if obsidian_path else False

    return {
        "ok": True,
        "file": str(fp),
        "chunks_scanned": len(chunks),
        "llm_used": llm_used,
        "model_used": model_used,
        "new_rules_added": added,
        "rules_updated": updated,
        "rules_pruned": pruned,
        "total_active_rules": len(db["rules"]),
        "obsidian_synced": obsidian_synced,
    }


def get_prompt_rules(*, limit: int = 6, db_path: Path = SKILLS_DB_PATH) -> list[str]:
    """Return top compact distilled rules for injection into outer-loop prompts."""
    db = _load_db(db_path)
    ranked = sorted(
        db["rules"].values(),
        key=lambda r: (int(r.get("evidence_count", 1)), float(r.get("last_seen", 0.0))),
        reverse=True,
    )[:limit]
    return [f"[{r['kind']}] {r['rule']}" for r in ranked]


def main_distill(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omega distill", description="Post-Session Experience-to-Skill Distillation")
    sub = parser.add_subparsers(dest="action")

    p_run = sub.add_parser("run", help="Distill recent outer-loop, ralph, and error traces into compact rules")
    p_run.add_argument("--llm", action="store_true", help="Also synthesize a meta-rule via $0 llm_pool")
    p_run.add_argument("--max-rules", type=int, default=DEFAULT_MAX_RULES)

    p_file = sub.add_parser("file", help="Distill reusable rules from a full Markdown chat or doc file")
    p_file.add_argument("path", help="Path to .md file")
    p_file.add_argument("--model", default="helium", help="Preferred model: helium (default) or hydrogen")
    p_file.add_argument("--no-llm", action="store_true", help="Use fast offline heuristic extraction only")
    p_file.add_argument("--max-rules", type=int, default=DEFAULT_MAX_RULES)

    p_list = sub.add_parser("list", help="List active distilled skills/rules")
    p_list.add_argument("--limit", type=int, default=15)

    args = parser.parse_args(argv or ["run"])
    if args.action == "file":
        out = distill_markdown_file(args.path, max_rules=args.max_rules, use_llm=not args.no_llm, model=args.model)
        print(fast_json.dumps(out, indent=2))
        return 0
    if args.action == "list":
        db = _load_db()
        ranked = sorted(
            db["rules"].values(),
            key=lambda r: (int(r.get("evidence_count", 1)), float(r.get("last_seen", 0.0))),
            reverse=True,
        )[: args.limit]
        print(fast_json.dumps({"total_rules": len(db["rules"]), "rules": ranked}, indent=2))
        return 0

    out = distill_experience(max_rules=getattr(args, "max_rules", DEFAULT_MAX_RULES), use_llm=getattr(args, "llm", False))
    print(fast_json.dumps(out, indent=2))
    return 0
