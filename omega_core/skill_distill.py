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
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from omega_core import fast_json
from omega_core.errors import swallow as _omega_swallow

HOME = Path.home()
OMEGA_DIR = HOME / ".antigem" / "omega"
OUTER_CANDIDATES_DIR = OMEGA_DIR / "outer_loop" / "candidates"
RALPH_DIR = OMEGA_DIR / "ralph"
ERRORS_JSONL = HOME / ".antigem" / "state" / "errors.jsonl"
SKILLS_DB_PATH = OMEGA_DIR / "distilled_skills.json"
OBSIDIAN_INDEX_PATH = Path("/sdcard/Documents/OmegaVault/Distilled-Skills-Index.md")
DEFAULT_MAX_RULES = 40
VALID_RULE_KINDS = (
    "THINKING_MODEL",
    "REASONING_PRINCIPLE",
    "ARCHITECTURE_PRINCIPLE",
    "WINNING_PATTERN",
    "ANTI_PATTERN",
    "WORKFLOW_RULE",
)


def _sig(kind: str, trigger: str) -> str:
    norm = re.sub(r"\s+", " ", f"{kind}:{trigger}".strip().lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


def _load_db(db_path: Path = SKILLS_DB_PATH) -> dict[str, Any]:
    if db_path.exists():
        try:
            data = fast_json.loads(db_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("rules"), dict):
                return data
        except Exception as _exc:
            _omega_swallow("skill_distill_load_db", _exc, hot=True)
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
            "Hub: [[OMEGA-APEX]] · [[Today]]",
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



def _parse_rules_json(raw_txt: str) -> list[dict[str, Any]]:
    """Extract rule dicts from one or more JSON objects in LLM output (handles multi-JSON/fenced replies)."""
    cleaned = re.sub(r"```(?:json)?", "", raw_txt or "", flags=re.IGNORECASE).strip()
    dec = json.JSONDecoder()
    items: list[dict[str, Any]] = []
    pos = 0
    n = len(cleaned)
    while pos < n:
        idx = cleaned.find("{", pos)
        if idx == -1:
            break
        try:
            obj, end = dec.raw_decode(cleaned, idx)
            pos = end
        except Exception:
            pos = idx + 1
            continue
        if isinstance(obj, dict) and isinstance(obj.get("rules"), list):
            for it in obj["rules"]:
                if isinstance(it, dict):
                    items.append(it)
    return items


def _sample_markdown_chunks(raw_text: str, *, chunk_size: int = 10000, max_chunks: int = 10) -> list[str]:
    """Slice a markdown file into evenly spaced chunks spanning the full file (always including start and end)."""
    total = len(raw_text)
    if total <= chunk_size:
        return [raw_text]
    if total <= chunk_size * max_chunks:
        return [raw_text[i : i + chunk_size] for i in range(0, total, chunk_size)]
    count = max(2, int(max_chunks))
    max_start = total - chunk_size
    starts = [int(round(i * max_start / (count - 1))) for i in range(count)]
    # deduplicate preserving order
    seen: set[int] = set()
    chunks: list[str] = []
    for st in starts:
        if st not in seen:
            seen.add(st)
            chunks.append(raw_text[st : st + chunk_size])
    return chunks


def distill_markdown_file(
    md_path: str | Path,
    *,
    db_path: Path = SKILLS_DB_PATH,
    obsidian_path: Path | None = OBSIDIAN_INDEX_PATH,
    max_rules: int = DEFAULT_MAX_RULES,
    use_llm: bool = True,
    model: str = "helium",
    max_chunks: int = 10,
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

    chunks = _sample_markdown_chunks(raw_text, chunk_size=10000, max_chunks=max_chunks)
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
                    timeout_s=45.0,
                )
                if res.get("ok") and res.get("text"):
                    return str(res["text"]), spec
            res = call_free_llm(p_text, max_tokens=2048, timeout_s=30.0, json_mode=True)
            if res.get("ok") and res.get("text"):
                return str(res["text"]), str(res.get("model") or res.get("provider") or "llm_pool")
            return "", ""

        def _process_chunk(args_pair: tuple[int, str]) -> tuple[int, str, list[dict[str, str]]]:
            idx, ch = args_pair
            prompt = (
                "Extract ONLY high-signal, reusable lessons from this transcript chunk. "
                "PRIORITIZE broad thinking ways, reasoning frameworks, decision principles, "
                "and system-design philosophies over tiny one-off code tweaks — include a tactical "
                "fix only if it prevents a major recurring failure. Ignore chitchat, greetings, "
                "secrets/tokens, and one-off status updates. Return ONE STRICT JSON object: "
                '{"rules": [{"kind": "THINKING_MODEL"|"REASONING_PRINCIPLE"|"ARCHITECTURE_PRINCIPLE"|'
                '"WINNING_PATTERN"|"ANTI_PATTERN"|"WORKFLOW_RULE", '
                '"trigger": "short_snake_key", "rule": "1-sentence actionable principle or rule"}]}. '
                "Return at most 3 rules for this chunk.\n\n"
                f"Chunk {idx}/{len(chunks)}:\n{ch}"
            )
            raw_txt, used_m = _ask_distill(prompt)
            if not raw_txt:
                return idx, used_m, []
            parsed_items = _parse_rules_json(raw_txt)
            chunk_rules: list[dict[str, str]] = []
            for item in parsed_items[:3]:
                rule_txt = str(item.get("rule") or "").strip()
                trig = str(item.get("trigger") or "chat_lesson").strip()
                kind = str(item.get("kind") or "WORKFLOW_RULE").upper()
                if kind not in VALID_RULE_KINDS:
                    kind = "WORKFLOW_RULE"
                if len(rule_txt) >= 15:
                    chunk_rules.append({
                        "kind": kind,
                        "source": f"{src_tag}:c{idx}",
                        "trigger": trig[:120],
                        "rule": rule_txt[:260],
                    })
            return idx, used_m, chunk_rules

        with ThreadPoolExecutor(max_workers=2) as pool:
            for _idx, used_m, chunk_rules in pool.map(_process_chunk, list(enumerate(chunks, 1))):
                if used_m:
                    model_used = used_m
                if chunk_rules:
                    extracted.extend(chunk_rules)
                    llm_used = True

        # Stage 2: Cross-chunk broad synthesis pass for overarching thinking ways & reasoning models
        if extracted:
            digest = "\n".join(
                f"- [{it['kind']}] {it['trigger']}: {it['rule']}" for it in extracted[:30]
            )
            synth_prompt = (
                "Look across ALL of these extracted lessons from the full document and zoom out. "
                "Synthesize the 4 BIGGEST, broadest overarching thinking ways, reasoning frameworks, "
                "decision principles, or architecture philosophies that govern how the user thinks "
                "and builds. Skip narrow tool flags or one-off bug fixes. Return ONE STRICT JSON object: "
                '{"rules": [{"kind": "THINKING_MODEL"|"REASONING_PRINCIPLE"|"ARCHITECTURE_PRINCIPLE", '
                '"trigger": "short_snake_key", "rule": "1-2 sentence broad principle"}]}.\n\n'
                f"Extracted lessons:\n{digest}"
            )
            synth_txt, synth_m = _ask_distill(synth_prompt)
            if synth_m:
                model_used = synth_m
            if synth_txt:
                broad_items = _parse_rules_json(synth_txt)
                broad_rules: list[dict[str, str]] = []
                for item in broad_items[:5]:
                    rule_txt = str(item.get("rule") or "").strip()
                    trig = str(item.get("trigger") or "broad_principle").strip()
                    kind = str(item.get("kind") or "THINKING_MODEL").upper()
                    if kind not in VALID_RULE_KINDS:
                        kind = "THINKING_MODEL"
                    if len(rule_txt) >= 15:
                        broad_rules.append({
                            "kind": kind,
                            "source": f"{src_tag}:synthesis",
                            "trigger": trig[:120],
                            "rule": rule_txt[:260],
                        })
                # Place synthesized broad principles first so they are prioritized
                if broad_rules:
                    extracted = broad_rules + extracted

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


def _compact_transcript_chapters(raw_text: str, *, max_chapter_chars: int = 60000) -> list[tuple[str, str]]:
    """Strip noisy code/base64 dumps while keeping 100% of turns, grouped into argv-safe chapters."""
    turns = list(re.finditer(r"^## Turn (\d+)\s*[—-]\s*(.+)$", raw_text, re.MULTILINE))
    if not turns:
        # Fallback for non-turn markdown docs
        ch_list: list[tuple[str, str]] = []
        for idx, start in enumerate(range(0, len(raw_text), max_chapter_chars), 1):
            ch_list.append((f"Part {idx}", raw_text[start : start + max_chapter_chars]))
        return ch_list

    def _compact_turn(body: str) -> str:
        def _repl_code(m: re.Match[str]) -> str:
            blk = m.group(0)
            return blk if len(blk) <= 320 else "\n[code/log omitted]\n"

        s = re.sub(r"```[\s\S]*?```", _repl_code, body)
        s = re.sub(r"[A-Za-z0-9+/=_-]{120,}", "[blob]", s)
        s = re.sub(r"http://googleusercontent\.com/action_card_content/\S+", "[action_card]", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
        if len(s) > 1600:
            s = s[:1000] + "\n...\n" + s[-500:]
        return s.strip()

    chapters: list[tuple[str, str]] = []
    cur: list[str] = []
    cur_len = 0
    first_t = ""
    last_t = ""
    for i, m in enumerate(turns):
        tnum = m.group(1)
        tdate = m.group(2).strip().split()[0]
        start = m.end()
        end = turns[i + 1].start() if i + 1 < len(turns) else len(raw_text)
        entry = f"## Turn {tnum} ({tdate})\n{_compact_turn(raw_text[start:end])}"
        if cur and cur_len + len(entry) > max_chapter_chars:
            chapters.append((f"Turns {first_t}-{last_t}", "\n\n".join(cur)))
            cur = [entry]
            cur_len = len(entry)
            first_t = tnum
            last_t = tnum
        else:
            if not cur:
                first_t = tnum
            cur.append(entry)
            cur_len += len(entry)
            last_t = tnum
    if cur:
        chapters.append((f"Turns {first_t}-{last_t}", "\n\n".join(cur)))
    return chapters


def distill_markdown_deep(
    md_path: str | Path,
    *,
    model: str = "helium",
    max_workers: int = 3,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Full-coverage 3-stage Tree Map-Reduce deep distillation using Helium/Hydrogen (no weak fallback)."""
    from omega_core.harness import call_provider

    fp = Path(md_path).expanduser().resolve()
    if not fp.exists():
        return {"ok": False, "error": f"file_not_found:{fp}"}
    raw_text = fp.read_text(encoding="utf-8", errors="replace")
    if not raw_text.strip():
        return {"ok": False, "error": "empty_file"}

    slug = re.sub(r"[^a-z0-9]+", "-", fp.stem.lower()).strip("-")[:48] or "chat"
    work_dir = OMEGA_DIR / "deep_distill" / slug
    work_dir.mkdir(parents=True, exist_ok=True)

    chapters = _compact_transcript_chapters(raw_text, max_chapter_chars=58000)
    model_map = {
        "helium": "agy/gemini-helium-high",
        "hydrogen": "agy/gemini-4-hydrogen-high",
        "neon": "agy/gemini-4-neon-high",
    }
    preferred = model_map.get(model.lower(), model)
    cascade = [preferred] + [
        m for m in ("agy/gemini-helium-high", "agy/gemini-4-hydrogen-high") if m != preferred
    ]

    def _ask_deep(p_text: str, timeout_s: float = 110.0, max_tokens: int = 6144) -> tuple[str, str]:
        for spec in cascade:
            res = call_provider(
                spec,
                [{"role": "user", "content": p_text}],
                max_tokens=max_tokens,
                timeout_s=timeout_s,
            )
            if res.get("ok") and res.get("text"):
                return str(res["text"]).strip(), spec
        return "", ""

    def _map_chapter(pair: tuple[int, tuple[str, str]]) -> tuple[int, str, str, str]:
        idx, (label, ch_text) = pair
        prompt = (
            f"Deep forensic extraction — Chapter {idx}/{len(chapters)} ({label}). "
            "BAN generic advice or software slogans (e.g. 'use tests', 'check logs', 'separate concerns'). "
            "Extract ONLY concrete, non-obvious, high-resolution insights unique to this exact conversation "
            "(strictly zero secrets, API keys, tokens, or private URLs). Cite exact Turn numbers where possible:\n"
            "1. **Specific Cognitive & Reasoning Moves:** Exact mental models, premise-attacks, decision algorithms, "
            "or ways the user spotted subtle flaws/lies that the AI missed.\n"
            "2. **Named Mechanisms & Architectural Breakthroughs:** Exact designs, math/game-theory/Bayesian engines, "
            "memory/cache tricks, or cross-domain patterns invented or adopted here.\n"
            "3. **Sharp Turning Points & Contradictions:** Where the user reversed an earlier belief, caught the AI "
            "faking competence, or changed direction — and the exact trigger.\n"
            "4. **Non-Obvious Failure Signatures:** Exact root causes of sneaky bugs or wasted effort (not generic tips).\n\n"
            f"--- CHAPTER {idx}/{len(chapters)} ({label}) ---\n{ch_text}"
        )
        txt, used_m = _ask_deep(prompt, timeout_s=95.0, max_tokens=4096)
        return idx, label, used_m, txt

    chapter_notes: list[tuple[int, str, str]] = []
    models_seen: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as pool:
        for idx, label, used_m, txt in pool.map(_map_chapter, list(enumerate(chapters, 1))):
            if used_m and used_m not in models_seen:
                models_seen.append(used_m)
            if txt:
                chapter_notes.append((idx, label, txt))

    if not chapter_notes:
        return {"ok": False, "error": "all_chapters_failed", "chapters_total": len(chapters)}

    # Save raw chapter notes so they are never lost
    (work_dir / "chapters.md").write_text(
        "\n\n".join(f"## Chapter {i} ({lbl})\n{txt}" for i, lbl, txt in chapter_notes) + "\n",
        encoding="utf-8",
    )

    # Stage 2: Mid-Reduce into 4 Era syntheses (keeps each prompt <= ~22k chars so Helium never times out)
    era_size = max(1, (len(chapter_notes) + 3) // 4)
    era_groups = [chapter_notes[i : i + era_size] for i in range(0, len(chapter_notes), era_size)]

    def _reduce_era(pair: tuple[int, list[tuple[int, str, str]]]) -> tuple[int, str, str, str]:
        e_idx, grp = pair
        lbl = f"Era {e_idx}/{len(era_groups)} ({grp[0][1]} -> {grp[-1][1]})"
        body = "\n\n".join(f"### Ch {i} ({ch_lbl})\n{t[:4200]}" for i, ch_lbl, t in grp)
        prompt = (
            f"You are synthesizing {lbl} from forensic chapter notes. "
            "PASS THE GENERICITY KILL-TEST: if a bullet could apply to any random developer's project, DELETE IT. "
            "Keep ONLY deep, specific, non-obvious thinking patterns, named cognitive/reasoning mechanisms, "
            "exact turning points (with Turn numbers), psychological/taste laws, and sharp contradictions/blind spots. "
            "Zero secrets/tokens. Write dense, high-signal Markdown (~800-1200 words).\n\n"
            f"{body}"
        )
        txt, used_m = _ask_deep(prompt, timeout_s=110.0, max_tokens=4096)
        return e_idx, lbl, used_m, txt

    era_notes: list[tuple[int, str, str]] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for e_idx, lbl, used_m, txt in pool.map(_reduce_era, list(enumerate(era_groups, 1))):
            if used_m and used_m not in models_seen:
                models_seen.append(used_m)
            if txt:
                era_notes.append((e_idx, lbl, txt))

    (work_dir / "eras.md").write_text(
        "\n\n".join(f"## {lbl}\n{txt}" for _, lbl, txt in era_notes) + "\n",
        encoding="utf-8",
    )

    # Stage 3: Master Reduce on Helium (4 concise Eras -> deep, un-flattened Master Distillation)
    era_combined = "\n\n".join(f"### {lbl}\n{txt}" for _, lbl, txt in era_notes)
    reduce_prompt = (
        f"You are producing the FINAL DEEP MASTER DISTILLATION of all {len(chapter_notes)}/{len(chapters)} "
        f"chapters of '{fp.name}' from these {len(era_notes)} era syntheses. "
        "STRICT GENERICITY KILL-TEST: Ban shallow textbook slogans ('use tests', 'check logs', 'separate planning "
        "from execution'). Every single point must be concrete, deeply analytical, and specific to THIS operator's "
        "actual mind, reasoning style, systems, and evolution — citing specific Turn numbers, named frameworks, "
        "and real turning points. Strictly zero secrets, tokens, or API keys. Write a thorough, deep document "
        "(~1800-2800 words) with these exact sections:\n"
        "## 1. Deep Cognitive Operating System (How This Specific Mind Thinks, Attacks Premises & Spots Lies)\n"
        "## 2. Reasoning & Decision Engines (Specific Frameworks, Math/Game-Theory/Epistemic Protocols Used)\n"
        "## 3. Architectural Laws Earned the Hard Way (Concrete Patterns, Trade-offs & Why Naive Versions Failed)\n"
        "## 4. Operator Taste, Psychological Triggers & Non-Negotiables (What Causes Instant Rejection vs Deep Conviction)\n"
        "## 5. True Evolution Arc Across All 4 Eras (How Beliefs Reversed, What Died, What Compounded)\n"
        "## 6. Sneaky Failure Modes & AI Manipulation Traps Caught Live (Exact Ways AI Fooled or Slowed Down the Operator)\n"
        "## 7. Unresolved Tensions, Blind Spots & Highest-Leverage Next Moves (Brutally Honest Pattern Analysis)\n\n"
        f"{era_combined}"
    )
    master_md, reduce_m = _ask_deep(reduce_prompt, timeout_s=240.0, max_tokens=8192)
    if reduce_m and reduce_m not in models_seen:
        models_seen.append(reduce_m)
    if not master_md:
        master_md = era_combined

    target_dir = out_dir or (HOME / ".antigem" / "memory" / "global")
    target_dir.mkdir(parents=True, exist_ok=True)
    out_file = target_dir / f"helium-deep-distillation-{slug}.md"
    header = (
        "---\n"
        f"description: Deep 3-stage Helium distillation of {fp.name} ({len(chapter_notes)}/{len(chapters)} chapters, {len(era_notes)} eras)\n"
        "mode: passive\n"
        "scope: global\n"
        f"updated: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n"
        f"agent: {reduce_m or preferred}\n"
        "---\n\n"
    )
    out_file.write_text(header + master_md + "\n", encoding="utf-8")

    obs_copy = Path("/sdcard/Documents/OmegaVault") / f"Helium-Deep-Distillation-{slug}.md"
    obs_ok = False
    try:
        obs_copy.parent.mkdir(parents=True, exist_ok=True)
        obs_copy.write_text(master_md + "\n", encoding="utf-8")
        obs_ok = True
    except Exception:
        obs_ok = False

    return {
        "ok": True,
        "file": str(fp),
        "chapters_total": len(chapters),
        "chapters_distilled": len(chapter_notes),
        "eras_synthesized": len(era_notes),
        "models_used": models_seen,
        "reduce_model": reduce_m,
        "output_path": str(out_file),
        "output_chars": len(master_md),
        "work_dir": str(work_dir),
        "obsidian_copy": str(obs_copy) if obs_ok else "",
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
    p_file.add_argument("--max-chunks", type=int, default=10, help="Evenly spaced chunks across file (default 10)")

    p_deep = sub.add_parser("deep", help="Full-coverage Map-Reduce deep distillation of a huge .md chat")
    p_deep.add_argument("path", help="Path to .md file")
    p_deep.add_argument("--model", default="helium", help="Preferred model: helium (default) or hydrogen")
    p_deep.add_argument("--workers", type=int, default=3, help="Parallel chapter workers (default 3)")

    p_list = sub.add_parser("list", help="List active distilled skills/rules")
    p_list.add_argument("--limit", type=int, default=15)

    args = parser.parse_args(argv or ["run"])
    if args.action == "deep":
        out = distill_markdown_deep(args.path, model=args.model, max_workers=args.workers)
        print(fast_json.dumps(out, indent=2))
        return 0
    if args.action == "file":
        out = distill_markdown_file(args.path, max_rules=args.max_rules, use_llm=not args.no_llm, model=args.model, max_chunks=args.max_chunks)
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


def flag_prune_candidates(prune_ids: Any, *, db_path: Path | None = None) -> dict[str, Any]:
    """Mark distilled rules as prune candidates (``prune_flagged: true``) in distilled_skills.json."""
    path = Path(db_path) if db_path else SKILLS_DB_PATH
    db = _load_db(path)
    ids = [str(x) for x in (prune_ids if isinstance(prune_ids, (list, tuple, set, frozenset)) else [prune_ids]) if str(x).strip()]
    rules = db.get("rules") if isinstance(db.get("rules"), dict) else {}
    flagged: list[str] = []
    missing: list[str] = []
    for rid in ids:
        matched = False
        if rid in rules and isinstance(rules[rid], dict):
            rules[rid]["prune_flagged"] = True
            flagged.append(rid)
            matched = True
        else:
            for sig, rule in rules.items():
                if not isinstance(rule, dict):
                    continue
                if str(rule.get("id") or "") == rid or str(rule.get("sig") or "") == rid or str(sig) == rid:
                    rule["prune_flagged"] = True
                    flagged.append(str(sig))
                    matched = True
                    break
        if not matched:
            missing.append(rid)
    if flagged:
        db["rules"] = rules
        db["updated_at"] = time.time()
        _save_db(db, path)
    return {
        "ok": True,
        "flagged": flagged,
        "flagged_count": len(flagged),
        "missing": missing,
        "db_path": str(path),
    }


def _parse_distill_verified_args(record: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    experience = kwargs.get("experience")
    if isinstance(experience, dict):
        return dict(experience)
    if isinstance(record, dict) and any(k in record for k in ("failing_check", "passing_check", "evaluators", "status")):
        rec = dict(record)
        rec["evaluators"] = [str(e) for e in (rec.get("evaluators") or []) if str(e).strip()]
        if kwargs.get("evaluator_id") and str(kwargs["evaluator_id"]) not in rec["evaluators"]:
            rec["evaluators"].append(str(kwargs["evaluator_id"]))
        for extra in (kwargs.get("evaluators") or []):
            if str(extra) not in rec["evaluators"]:
                rec["evaluators"].append(str(extra))
        return rec
    if kwargs.get("failing_check") is not None or kwargs.get("passing_check") is not None:
        ev = str(kwargs.get("evaluator_id") or "")
        evs = [ev] if ev else [str(e) for e in (kwargs.get("evaluators") or [])]
        return {
            "failing_check": kwargs.get("failing_check"),
            "edit_summary": str(kwargs.get("edit_summary") or ""),
            "passing_check": kwargs.get("passing_check"),
            "evaluators": evs,
            "_single_evaluator": ev,
        }
    if isinstance(record, dict):
        rest = list(args)
        edit_summary = str(rest[0]) if len(rest) > 0 else str(kwargs.get("edit_summary") or "")
        passing = rest[1] if len(rest) > 1 and isinstance(rest[1], dict) else (
            kwargs.get("passing_check") if isinstance(kwargs.get("passing_check"), dict) else {}
        )
        evaluator = str(rest[2]) if len(rest) > 2 else str(kwargs.get("evaluator_id") or "")
        evs = [evaluator] if evaluator else [str(e) for e in (kwargs.get("evaluators") or [])]
        return {
            "failing_check": record,
            "edit_summary": edit_summary,
            "passing_check": passing,
            "evaluators": evs,
            "_single_evaluator": evaluator,
        }
    return {}


def distill_verified_experience(
    record: Any = None,
    *args: Any,
    db_path: Path | None = None,
    trigger: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Promote a verified experience into a shared skill ONLY with >=2 distinct evaluators."""
    path = Path(db_path) if db_path else SKILLS_DB_PATH
    rec = _parse_distill_verified_args(record, args, kwargs)
    failing = rec.get("failing_check") if isinstance(rec.get("failing_check"), dict) else None
    passing = rec.get("passing_check") if isinstance(rec.get("passing_check"), dict) else None
    single_eval = str(rec.get("_single_evaluator") or "")
    if failing is not None and passing is not None and single_eval:
        try:
            from omega_core.world_evolver import record_verified_experience as _rec_ve

            ve_store = kwargs.get("store_path") or (path.parent / "verified_experience.json")
            ve = _rec_ve(
                failing,
                str(rec.get("edit_summary") or ""),
                passing,
                single_eval,
                store_path=ve_store,
            )
        except Exception as exc:
            _omega_swallow("skill_distill_verified_record", exc, hot=True)
            ve = {"accepted": False, "error": "VERIFIED_RECORD_ERROR"}
        if not ve.get("accepted"):
            return {
                "ok": True,
                "promoted": False,
                "status": "REJECTED",
                "error": ve.get("error", ""),
                "evaluators": [],
                "evaluator_count": 0,
            }
        rec = dict(ve.get("record") or rec)
        failing = rec.get("failing_check") if isinstance(rec.get("failing_check"), dict) else failing
        passing = rec.get("passing_check") if isinstance(rec.get("passing_check"), dict) else passing

    if failing is not None and passing is not None:
        try:
            f_raw = failing.get("rc")
            p_raw = passing.get("rc")
            f_rc = 0 if f_raw is None else int(f_raw)
            p_rc = 1 if p_raw is None else int(p_raw)
        except (TypeError, ValueError):
            f_rc, p_rc = 0, 1
        if f_rc == 0 or p_rc != 0 or str(failing.get("cmd", "")) != str(passing.get("cmd", "")):
            return {
                "ok": True,
                "promoted": False,
                "status": "REJECTED",
                "evaluators": [],
                "evaluator_count": 0,
            }

    evaluators = rec.get("evaluators")
    if not isinstance(evaluators, (list, tuple, set)):
        evaluators = rec.get("evaluator_ids") if isinstance(rec.get("evaluator_ids"), (list, tuple, set)) else []
    evs = [str(e) for e in evaluators if str(e).strip()]
    for extra in (kwargs.get("evaluators") or []):
        if str(extra) not in evs:
            evs.append(str(extra))
    distinct = sorted(set(evs))
    if len(distinct) < 2:
        return {
            "ok": True,
            "promoted": False,
            "status": "CANDIDATE",
            "evaluators": evs,
            "evaluator_count": len(distinct),
            "reason": "needs_at_least_2_distinct_evaluators",
        }

    edit_summary = str(rec.get("edit_summary") or kwargs.get("edit_summary") or "").strip()
    failing_cmd = str((failing or {}).get("cmd") or kwargs.get("cmd") or trigger or "verified_experience")
    trig = trigger or f"verified:{failing_cmd[:120]}:{edit_summary[:120]}"
    sig = _sig("WINNING_PATTERN", trig)
    db = _load_db(path)
    db["rules"][sig] = {
        "id": sig,
        "sig": sig,
        "kind": "WINNING_PATTERN",
        "trigger": trig,
        "rule": f"Verified transition [{edit_summary[:180]}] passed check `{failing_cmd[:180]}` under {len(distinct)} distinct evaluators: {', '.join(distinct[:4])}.",
        "status": "SHARED_SKILL",
        "evaluators": distinct,
        "evidence_count": int((db["rules"].get(sig) or {}).get("evidence_count", 0)) + 1,
        "last_seen": time.time(),
        "source": "verified_experience",
    }
    db["updated_at"] = time.time()
    _save_db(db, path)
    return {
        "ok": True,
        "promoted": True,
        "status": "SHARED_SKILL",
        "sig": sig,
        "evaluators": distinct,
        "evaluator_count": len(distinct),
        "db_path": str(path),
    }
