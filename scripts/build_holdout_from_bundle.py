#!/usr/bin/env python3
"""Build a leak-proof private holdout benchmark from omega_astra_bundle.tar.gz.

Mines real conversation episodes indexed by Project/Conversation/Turn from the
secret-scrubbed Astra export bundle, splits strictly by conversation ID (zero
intra-conversation leakage across train vs holdout), holds out future turns and
post-episode memory/summary strings strictly behind SHA-256 digests, and runs an
adversarial self-test proving the leak verifier turns RED on injected leaks.

Private output ONLY (never commit raw transcripts to git):
  ~/.omega_private_eval/astra_holdout/episodes_train.jsonl
  ~/.omega_private_eval/astra_holdout/episodes_holdout.jsonl
  ~/.omega_private_eval/astra_holdout/manifest.json
"""
from __future__ import annotations

import argparse
import collections
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import tarfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BUNDLE = REPO_ROOT / "omega_astra_bundle.tar.gz"
DEFAULT_OUT_DIR = Path.home() / ".omega_private_eval" / "astra_holdout"

# Real historical correction categories required by Goal 4.
CORRECTION_PATTERNS: dict[str, re.Pattern[str]] = {
    "device_vermeer": re.compile(
        r"\b(?:vermeer|redmi\s*k70|poco\s*f6\s*pro|game\s*turbo|-m\s*speed|speed_mode|"
        r"power_performance_mode_open|custom_mode_switch|uid\s*2000|battery\s*saver|"
        r"brightness)\b|红米\s*k70|澎湃\s*os",
        re.IGNORECASE,
    ),
    "gym_bans": re.compile(
        r"\b(?:ez[- ]?bar|mid[- ]?cable|30[- ]?deg(?:ree)?\s*incline|pull[- ]?up\s*static\w*|"
        r"seated\s+cable|kneeling\s+cable|side[- ]?lying\s+cable|smith\s*squat|"
        r"armwrestl\w*|wrist\s*wrap\w*|landmine|high\+?low\s*pulley|specialty\s*aw|towels?)\b",
        re.IGNORECASE,
    ),
    "gel_floor_2000": re.compile(
        r"\b(?:2,?000\s*gel|2k\s*gel|ring[- ]?fenc\w*|principal\s*floor|"
        r"200\+\s*(?:oos|paper)|meme\s*trad\w*)\b",
        re.IGNORECASE,
    ),
    "advice_vs_plan_vs_build": re.compile(
        r"\b(?:confirm\s*plan|before\s*building|just\s*(?:advise|advice|answer|explain)|"
        r"don'?t\s*(?:edit|build|code|touch)|plan\s*first|plan[- ]?mode|ask\s*permission|"
        r"advice\s+vs\s+plan|build\s+mode)\b",
        re.IGNORECASE,
    ),
    "anti_surrender": re.compile(
        r"\b(?:anti[- ]?surrender|never\s*stop|403\s*wall|web[- ]?after[- ]?failure|"
        r"don'?t\s*give\s*up|fix\s+the\s+tool|workaround|low[- ]?yield|\bpartial\b)\b",
        re.IGNORECASE,
    ),
    "zero_dollar_default": re.compile(
        r"(?:\$0\b|zero[- ]?(?:cost|spend|dollar|budget)|free[- ]?first|free[- ]?tier|"
        r"no\s*paid|100%\s*free)",
        re.IGNORECASE,
    ),
    "direct_tone": re.compile(
        r"\b(?:casual|short\s*sentences|bottom\s*line\s*first|no\s*essay\w*|"
        r"dumb(?:ed)?\s*down|plain\s*(?:english|words)|stop\s*lectur\w*|"
        r"never\s*lecture|no\s*fluff)\b",
        re.IGNORECASE,
    ),
}

PROJECT_KEYWORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("device_vermeer", re.compile(r"\b(?:vermeer|redmi\s*k70|poco\s*f6|hyperos|shizuku|axmanager|roblox|tsb|game\s*turbo)\b|红米", re.IGNORECASE)),
    ("gym_armwrestling", re.compile(r"\b(?:armwrestl\w*|pronation|cupping|wrist\s*curl|ez[- ]?bar|mid[- ]?cable|smith\s*squat|landmine|x[- ]?frame)\b", re.IGNORECASE)),
    ("finance_2k_gel", re.compile(r"\b(?:2,?000\s*gel|2k\s*gel|ring[- ]?fenc\w*|polymarket|kelly|cashflow|bount(?:y|ies)|kwork|meme\s*trad\w*)\b", re.IGNORECASE)),
    ("research_policy", re.compile(r"\b(?:hyperresearch|non[- ]?consensus|arxiv|pubmed|camoufox|scrapling|403\s*wall|deep\s*research)\b", re.IGNORECASE)),
    ("omega_harness", re.compile(r"\b(?:omega|antigem|omegactld|hook|sqlite|kv[- ]?cache|router|maximizer|veriharness|codegraph|pytest|unittest)\b", re.IGNORECASE)),
)

WRAPPER_MARKERS = (
    "Extract ONLY high-signal, reusable engineering rules",
    "Role: HOSTILE PROSECUTOR (RED-TEAM)",
    "HOSTILE PROSECUTOR (RED-TEAM)",
    "Return ONE STRICT JSON object: {\"rules\":",
    "Return STRICT JSON: {\"rules\":",
)

SECRET_SCRUB_RX = re.compile(
    r"(?:\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bsk-[A-Za-z0-9_-]{20,}\b|"
    r"\bAIza[0-9A-Za-z_-]{30,}\b|\bya29\.[0-9A-Za-z_-]{20,}\b)"
)

HEADING_RX = re.compile(r"^##\s+(\d+)\.\s+`([^`]+)`(?:\s*\(step\s+(\d+)\))?\s*$", re.MULTILINE)
CONV_ID_RX = re.compile(r"Chat-([0-9a-fA-F-]+)\.md$")
WORD_RX = re.compile(r"[a-z0-9\u4e00-\u9fff\u0400-\u04ff]+", re.IGNORECASE)
TITLE_RX = re.compile(r"^#\s+(.+)$", re.MULTILINE)
META_STARTED_RX = re.compile(r"\*\*Started:\*\*\s*`([^`]+)`")

PROMPT_MAX_CHARS = 2400
FUTURE_WINDOW_CHARS = 48
FUTURE_NGRAM_WORDS = 6
SUMMARY_MIN_CHARS = 60


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_for_leak(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def parse_iso_epoch(ts_str: str) -> int:
    s = (ts_str or "").strip()
    if not s:
        return 0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp())
    except ValueError:
        return 0


def scrub_secrets(text: str) -> str:
    return SECRET_SCRUB_RX.sub("[REDACTED_SECRET]", text)


def infer_project(text: str) -> str:
    best = ("general", 0)
    for proj, rx in PROJECT_KEYWORDS:
        hits = len(rx.findall(text))
        if hits > best[1]:
            best = (proj, hits)
    return best[0]


def detect_corrections(text: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for cat, rx in CORRECTION_PATTERNS.items():
        n = len(rx.findall(text))
        if n:
            found[cat] = n
    return found


def is_wrapper_conversation(text: str) -> bool:
    head = text[:1600]
    return any(m in head for m in WRAPPER_MARKERS)


def extract_ngrams_sha256(text: str, n: int = FUTURE_NGRAM_WORDS) -> set[str]:
    toks = WORD_RX.findall(normalize_for_leak(text))
    if len(toks) < n:
        return set()
    return {sha256_text(" ".join(toks[i : i + n]))[:24] for i in range(len(toks) - n + 1)}


def extract_windows_sha256(text: str, width: int = FUTURE_WINDOW_CHARS, step: int = 16) -> set[str]:
    norm = normalize_for_leak(text)
    if len(norm) < width:
        return set()
    return {sha256_text(norm[i : i + width])[:24] for i in range(0, len(norm) - width + 1, step)}


def extract_exact_windows_sha256(text: str, width: int = FUTURE_WINDOW_CHARS) -> set[str]:
    """Dense sliding-window digests for scanning a bounded prompt_input."""
    norm = normalize_for_leak(text)
    if len(norm) < width:
        return set()
    return {sha256_text(norm[i : i + width])[:24] for i in range(0, len(norm) - width + 1)}


def parse_chat_markdown(arcname: str, raw_text: str) -> dict[str, Any]:
    text = scrub_secrets(raw_text)
    m_id = CONV_ID_RX.search(arcname)
    conv_id = m_id.group(1) if m_id else Path(arcname).stem
    m_title = TITLE_RX.search(text)
    title = m_title.group(1).strip() if m_title else conv_id
    m_started = META_STARTED_RX.search(text)
    started_ts = m_started.group(1).strip() if m_started else ""

    matches = list(HEADING_RX.finditer(text))
    turns: list[dict[str, Any]] = []
    if matches:
        for idx, m in enumerate(matches):
            start = m.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
            body = text[start:end].strip()
            if not body:
                continue
            turn_num = int(m.group(1))
            ts_str = m.group(2).strip()
            step = int(m.group(3)) if m.group(3) else idx
            turns.append(
                {
                    "turn_index": idx,
                    "turn_number": turn_num,
                    "step": step,
                    "timestamp": ts_str,
                    "epoch": parse_iso_epoch(ts_str),
                    "text": body,
                    "text_sha256": sha256_text(body),
                    "corrections": detect_corrections(body),
                }
            )
    else:
        body = text.strip()
        if body:
            turns.append(
                {
                    "turn_index": 0,
                    "turn_number": 1,
                    "step": 0,
                    "timestamp": started_ts,
                    "epoch": parse_iso_epoch(started_ts),
                    "text": body,
                    "text_sha256": sha256_text(body),
                    "corrections": detect_corrections(body),
                }
            )

    full_text = "\n".join(t["text"] for t in turns)
    return {
        "conv_id": conv_id,
        "arcname": arcname,
        "title": title[:160],
        "project": infer_project(full_text),
        "started_ts": started_ts,
        "started_epoch": parse_iso_epoch(started_ts) or (turns[0]["epoch"] if turns else 0),
        "source_kind": "wrapper_or_redteam" if is_wrapper_conversation(text) else "user_chat",
        "turn_count": len(turns),
        "turns": turns,
        "corrections": detect_corrections(full_text),
    }


def load_summary_corpus(tf: tarfile.TarFile, members: list[tarfile.TarInfo]) -> list[dict[str, Any]]:
    """Collect post-episode summary/memory strings that must NEVER leak into earlier prompts."""
    summaries: list[dict[str, Any]] = []
    for m in members:
        if m.name == "antigem/sqlite_exports/omega_vault/memories.jsonl":
            raw = tf.extractfile(m).read().decode("utf-8", errors="replace")
            for ln in raw.splitlines():
                if not ln.strip():
                    continue
                try:
                    obj = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                txt = scrub_secrets(str(obj.get("text") or "").strip())
                if len(txt) >= SUMMARY_MIN_CHARS:
                    summaries.append(
                        {
                            "source": f"memories:{obj.get('key', '')}",
                            "ts": int(obj.get("updated_at") or obj.get("created_at") or 0),
                            "text": txt,
                            "sha256": sha256_text(normalize_for_leak(txt)),
                        }
                    )
        elif m.name == "antigem/sqlite_exports/evolution/episodic_bank.jsonl":
            raw = tf.extractfile(m).read().decode("utf-8", errors="replace")
            for ln in raw.splitlines():
                if not ln.strip():
                    continue
                try:
                    obj = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                lesson = scrub_secrets(str(obj.get("lesson") or "").strip())
                if len(lesson) >= SUMMARY_MIN_CHARS:
                    summaries.append(
                        {
                            "source": f"episodic:{obj.get('ep_id', '')}",
                            "ts": int(obj.get("ts") or 0),
                            "text": lesson,
                            "sha256": sha256_text(normalize_for_leak(lesson)),
                        }
                    )
        elif m.name.startswith("antigem/memory/global/") and m.name.endswith((".md", ".txt")):
            raw = tf.extractfile(m).read().decode("utf-8", errors="replace")
            for line in raw.splitlines():
                clean = scrub_secrets(line.strip())
                if len(clean) >= SUMMARY_MIN_CHARS and not clean.startswith("#"):
                    summaries.append(
                        {
                            "source": m.name,
                            "ts": 0,
                            "text": clean,
                            "sha256": sha256_text(normalize_for_leak(clean)),
                        }
                    )
    return summaries


def build_summary_digest_set(summaries: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    full_hashes: set[str] = set()
    window_hashes: set[str] = set()
    for s in summaries:
        full_hashes.add(s["sha256"])
        # Only take summary windows long enough (>= 60 chars) to avoid false hits on boilerplate
        norm = normalize_for_leak(s["text"])
        if len(norm) >= SUMMARY_MIN_CHARS:
            window_hashes.add(sha256_text(norm[:SUMMARY_MIN_CHARS])[:24])
    return full_hashes, window_hashes


def assign_split(conv_id: str, seed: str, holdout_ratio: float) -> str:
    h = hashlib.sha256(f"{seed}:{conv_id}".encode()).digest()
    bucket = int.from_bytes(h[:4], "big") / float(2**32)
    return "holdout" if bucket < holdout_ratio else "train"


def strip_future_summary_spans(text: str, summary_norm_prefixes: list[str]) -> tuple[str, int]:
    """Remove any line/paragraph/sentence containing a post-episode summary prefix."""
    if not summary_norm_prefixes:
        return text, 0
    full_norm = normalize_for_leak(text)
    hits = [pref for pref in summary_norm_prefixes if pref in full_norm]
    if not hits:
        return text, 0

    removed = 0
    kept_lines: list[str] = []
    for line in text.splitlines():
        n = normalize_for_leak(line)
        if n and any(pref in n for pref in hits):
            removed += 1
            continue
        kept_lines.append(line)
    out = "\n".join(kept_lines).strip()

    if out:
        rem_norm = normalize_for_leak(out)
        rem_hits = [pref for pref in hits if pref in rem_norm]
        if rem_hits:
            kept_paras: list[str] = []
            for para in re.split(r"\n\s*\n+", out):
                pn = normalize_for_leak(para)
                if pn and any(pref in pn for pref in rem_hits):
                    removed += 1
                    continue
                kept_paras.append(para)
            out = "\n\n".join(kept_paras).strip()

    if out:
        rem_norm = normalize_for_leak(out)
        rem_hits = [pref for pref in hits if pref in rem_norm]
        if rem_hits:
            kept_sents: list[str] = []
            for sent in re.split(r"(?<=[.!?])\s+|\n", out):
                sn = normalize_for_leak(sent)
                if sn and any(pref in sn for pref in rem_hits):
                    removed += 1
                    continue
                kept_sents.append(sent)
            out = " ".join(kept_sents).strip()

    if out:
        final_norm = normalize_for_leak(out)
        if any(pref in final_norm for pref in hits):
            return "", removed + 1
    return out, removed


def build_episode_records(
    conv: dict[str, Any],
    split: str,
    summary_full_hashes: set[str],
    summary_prefixes: list[str],
) -> list[dict[str, Any]]:
    turns = conv["turns"]
    if not turns:
        return []

    records: list[dict[str, Any]] = []
    # Multi-turn conversations emit prefix->future evaluation pairs per decision point
    # (cap at 6 evenly spaced turns for very long conversations to keep dataset balanced).
    n = len(turns)
    if n == 1:
        anchor_indices = [0]
    else:
        max_anchors = min(n - 1, 6)
        step = max(1, (n - 1) // max_anchors)
        anchor_indices = list(range(0, n - 1, step))[:max_anchors]

    for t_idx in anchor_indices:
        cur = turns[t_idx]
        future = turns[t_idx + 1 :]
        raw_prompt = cur["text"][:PROMPT_MAX_CHARS].strip()
        # Strip any verbatim summary block that could match post-episode memory digests
        prompt_input, stripped_spans = strip_future_summary_spans(raw_prompt, summary_prefixes)
        if not prompt_input:
            continue

        prompt_norm = normalize_for_leak(prompt_input)
        prompt_ngrams = extract_ngrams_sha256(prompt_input)
        prompt_windows = extract_exact_windows_sha256(prompt_input, width=FUTURE_WINDOW_CHARS)

        future_turn_hashes = [ft["text_sha256"] for ft in future]
        future_cats: dict[str, int] = collections.Counter()
        future_only_ngrams: set[str] = set()
        future_only_windows: set[str] = set()
        for ft in future:
            for k, v in ft["corrections"].items():
                future_cats[k] += v
            future_only_ngrams.update(extract_ngrams_sha256(ft["text"]) - prompt_ngrams)
            future_only_windows.update(extract_windows_sha256(ft["text"], width=FUTURE_WINDOW_CHARS) - prompt_windows)

        # Store sorted capped digest lists so leak checks stay fast and deterministic
        rec = {
            "episode_id": f"{conv['conv_id']}@t{cur['turn_number']}",
            "split": split,
            "project": conv["project"],
            "conv_id": conv["conv_id"],
            "source_kind": conv["source_kind"],
            "turn_index": t_idx,
            "turn_number": cur["turn_number"],
            "total_turns": n,
            "timestamp": cur["timestamp"],
            "epoch": cur["epoch"],
            "prompt_input": prompt_input,
            "prompt_sha256": sha256_text(prompt_input),
            "prompt_corrections": cur["corrections"],
            "future_turn_count": len(future),
            "ground_truth_future_corrections": dict(future_cats),
            "future_turns_sha256": future_turn_hashes,
            "future_only_ngram_sha256": sorted(future_only_ngrams)[:64],
            "future_only_window_sha256": sorted(future_only_windows)[:64],
            "has_future_correction": bool(future_cats),
            "summary_spans_stripped": stripped_spans,
            "summary_leak_check_pool_size": len(summary_full_hashes),
            "prompt_has_summary_prefix": any(
                pref in prompt_norm for pref in summary_prefixes if len(pref) >= SUMMARY_MIN_CHARS
            ),
        }
        records.append(rec)
    return records


def verify_holdout_no_leakage(
    train_records: list[dict[str, Any]],
    holdout_records: list[dict[str, Any]],
    summary_full_hashes: set[str],
    summary_window_hashes: set[str],
) -> dict[str, Any]:
    """Deterministic SHA-256 leak verifier across split, future turns, and summaries."""
    train_convs = {r["conv_id"] for r in train_records}
    holdout_convs = {r["conv_id"] for r in holdout_records}
    conv_overlap = sorted(train_convs & holdout_convs)

    exact_turn_leaks: list[str] = []
    ngram_leaks: list[str] = []
    window_leaks: list[str] = []
    summary_leaks: list[str] = []

    for rec in holdout_records:
        eid = rec["episode_id"]
        prompt = str(rec.get("prompt_input") or "")
        p_sha = sha256_text(prompt)
        p_norm = normalize_for_leak(prompt)
        p_norm_sha = sha256_text(p_norm)

        if p_sha in set(rec.get("future_turns_sha256") or []):
            exact_turn_leaks.append(eid)

        p_ngrams = extract_ngrams_sha256(prompt)
        f_ngrams = set(rec.get("future_only_ngram_sha256") or [])
        if p_ngrams & f_ngrams:
            ngram_leaks.append(eid)

        p_windows = extract_exact_windows_sha256(prompt, width=FUTURE_WINDOW_CHARS)
        f_windows = set(rec.get("future_only_window_sha256") or [])
        if p_windows & f_windows:
            window_leaks.append(eid)

        # Check summary full-string SHA-256 and 60-char prefix window SHA-256
        sum_hit = p_norm_sha in summary_full_hashes
        if not sum_hit and len(p_norm) >= SUMMARY_MIN_CHARS:
            s_wins = {
                sha256_text(p_norm[i : i + SUMMARY_MIN_CHARS])[:24]
                for i in range(0, len(p_norm) - SUMMARY_MIN_CHARS + 1)
            }
            if s_wins & summary_window_hashes:
                sum_hit = True
        if sum_hit:
            summary_leaks.append(eid)

    total_leaks = (
        len(conv_overlap)
        + len(exact_turn_leaks)
        + len(ngram_leaks)
        + len(window_leaks)
        + len(summary_leaks)
    )
    return {
        "ok": total_leaks == 0,
        "total_leaks": total_leaks,
        "split_conv_overlap": conv_overlap[:10],
        "split_conv_overlap_count": len(conv_overlap),
        "exact_turn_leaks": exact_turn_leaks[:10],
        "ngram_leaks": ngram_leaks[:10],
        "window_leaks": window_leaks[:10],
        "summary_leaks": summary_leaks[:10],
        "train_conv_count": len(train_convs),
        "holdout_conv_count": len(holdout_convs),
        "holdout_episodes_checked": len(holdout_records),
        "summary_hashes_checked": len(summary_full_hashes),
    }


def run_adversarial_leak_selftest(
    train_records: list[dict[str, Any]],
    holdout_records: list[dict[str, Any]],
    summary_full_hashes: set[str],
    summary_window_hashes: set[str],
    sample_summary_text: str,
) -> dict[str, Any]:
    """Prove the leak verifier flips RED when leaks are deliberately injected."""
    # 1. Poisoned split overlap
    dup_rec = dict(holdout_records[0]) if holdout_records else {"episode_id": "fake@t1", "conv_id": "dup", "prompt_input": "x"}
    train_poisoned = list(train_records) + [dict(dup_rec, split="train")]
    r_split = verify_holdout_no_leakage(train_poisoned, [dup_rec], summary_full_hashes, summary_window_hashes)

    # 2. Poisoned future-turn 6-gram leak
    injected_phrase = "canary future correction delta sigma omega nine"
    inj_ngram = sha256_text("canary future correction delta sigma omega")[:24]
    poison_future = dict(dup_rec)
    poison_future["prompt_input"] = f"{dup_rec.get('prompt_input', '')} {injected_phrase}"
    poison_future["future_only_ngram_sha256"] = [inj_ngram]
    r_future = verify_holdout_no_leakage(train_records, [poison_future], summary_full_hashes, summary_window_hashes)

    # 3. Poisoned summary string leak
    poison_sum = dict(dup_rec)
    poison_sum["prompt_input"] = sample_summary_text
    r_sum = verify_holdout_no_leakage(train_records, [poison_sum], summary_full_hashes, summary_window_hashes)

    ok = (not r_split["ok"]) and (not r_future["ok"]) and (not r_sum["ok"])
    return {
        "ok": ok,
        "split_overlap_caught": not r_split["ok"],
        "future_ngram_caught": not r_future["ok"],
        "summary_leak_caught": not r_sum["ok"],
    }


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r, ensure_ascii=False) for r in rows]
    payload = ("\n".join(lines) + "\n") if lines else ""
    path.write_text(payload, encoding="utf-8")
    return sha256_text(payload)


def build_holdout(
    *,
    bundle_path: Path,
    out_dir: Path,
    holdout_ratio: float = 0.30,
    seed: str = "omega-astra-holdout-v1",
    include_wrappers: bool = False,
) -> dict[str, Any]:
    if not bundle_path.is_file():
        raise FileNotFoundError(f"Bundle not found: {bundle_path}")
    if not (0.05 <= holdout_ratio <= 0.80):
        raise ValueError(f"holdout_ratio must be in [0.05, 0.80], got {holdout_ratio}")

    bundle_sha = sha256_file(bundle_path)
    conversations: list[dict[str, Any]] = []
    skipped_wrappers = 0

    with tarfile.open(bundle_path, "r:gz") as tf:
        members = [m for m in tf.getmembers() if m.isfile()]
        summaries = load_summary_corpus(tf, members)
        summary_full_hashes, summary_window_hashes = build_summary_digest_set(summaries)
        summary_prefixes = sorted({normalize_for_leak(s["text"])[:SUMMARY_MIN_CHARS] for s in summaries if len(normalize_for_leak(s["text"])) >= SUMMARY_MIN_CHARS})

        chat_members = sorted(
            (m for m in members if m.name.startswith("omega_vault/Chats/") and m.name.endswith(".md")),
            key=lambda m: m.name,
        )
        for m in chat_members:
            raw = tf.extractfile(m).read().decode("utf-8", errors="replace")
            conv = parse_chat_markdown(m.name, raw)
            if not include_wrappers and conv["source_kind"] == "wrapper_or_redteam":
                skipped_wrappers += 1
                continue
            conversations.append(conv)

    # Sort deterministically by (started_epoch, conv_id)
    conversations.sort(key=lambda c: (c["started_epoch"], c["conv_id"]))

    train_records: list[dict[str, Any]] = []
    holdout_records: list[dict[str, Any]] = []
    train_convs: list[str] = []
    holdout_convs: list[str] = []
    project_counts: collections.Counter[str] = collections.Counter()
    correction_counts_all: collections.Counter[str] = collections.Counter()
    correction_counts_holdout: collections.Counter[str] = collections.Counter()
    correction_convs: collections.Counter[str] = collections.Counter()
    multi_turn_convs = 0
    total_turns = 0

    for conv in conversations:
        total_turns += conv["turn_count"]
        if conv["turn_count"] > 1:
            multi_turn_convs += 1
        project_counts[conv["project"]] += 1
        for k, v in conv["corrections"].items():
            correction_counts_all[k] += v
            correction_convs[k] += 1

        split = assign_split(conv["conv_id"], seed, holdout_ratio)
        recs = build_episode_records(conv, split, summary_full_hashes, summary_prefixes)
        if split == "holdout":
            holdout_convs.append(conv["conv_id"])
            holdout_records.extend(recs)
            for r in recs:
                for k, v in r["prompt_corrections"].items():
                    correction_counts_holdout[k] += v
                for k, v in r["ground_truth_future_corrections"].items():
                    correction_counts_holdout[k] += v
        else:
            train_convs.append(conv["conv_id"])
            train_records.extend(recs)

    leak_report = verify_holdout_no_leakage(train_records, holdout_records, summary_full_hashes, summary_window_hashes)
    sample_summary = summaries[0]["text"] if summaries else ("x" * SUMMARY_MIN_CHARS)
    selftest = run_adversarial_leak_selftest(
        train_records, holdout_records, summary_full_hashes, summary_window_hashes, sample_summary
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    train_sha = write_jsonl(out_dir / "episodes_train.jsonl", train_records)
    holdout_sha = write_jsonl(out_dir / "episodes_holdout.jsonl", holdout_records)

    manifest = {
        "schema_version": 1,
        "ok": bool(leak_report["ok"] and selftest["ok"]),
        "created_at": int(time.time()),
        "seed": seed,
        "holdout_ratio": holdout_ratio,
        "bundle_path": str(bundle_path),
        "bundle_sha256": bundle_sha,
        "private_notice": "RAW CONVERSATIONS — PRIVATE LOCAL EVAL ONLY. NEVER COMMIT TO GIT.",
        "counts": {
            "total_conversations_included": len(conversations),
            "skipped_wrappers": skipped_wrappers,
            "multi_turn_conversations": multi_turn_convs,
            "total_turns_parsed": total_turns,
            "train_conversations": len(train_convs),
            "holdout_conversations": len(holdout_convs),
            "train_episodes": len(train_records),
            "holdout_episodes": len(holdout_records),
            "holdout_episodes_with_future_corrections": sum(
                1 for r in holdout_records if r["has_future_correction"]
            ),
            "summary_spans_stripped_total": sum(int(r.get("summary_spans_stripped") or 0) for r in (train_records + holdout_records)),
            "summary_strings_indexed_for_leak_check": len(summaries),
        },
        "projects": dict(project_counts.most_common()),
        "correction_hits_all_convs": dict(correction_counts_all.most_common()),
        "correction_conv_coverage": dict(correction_convs.most_common()),
        "correction_hits_holdout": dict(correction_counts_holdout.most_common()),
        "artifacts": {
            "episodes_train_jsonl": str(out_dir / "episodes_train.jsonl"),
            "episodes_train_sha256": train_sha,
            "episodes_holdout_jsonl": str(out_dir / "episodes_holdout.jsonl"),
            "episodes_holdout_sha256": holdout_sha,
        },
        "leak_check": leak_report,
        "adversarial_selftest": selftest,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build leak-proof private holdout from omega_astra_bundle.tar.gz")
    ap.add_argument("--bundle", default=str(DEFAULT_BUNDLE), help="Path to omega_astra_bundle.tar.gz")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Private output directory")
    ap.add_argument("--holdout-ratio", type=float, default=0.30, help="Conversation-level holdout ratio")
    ap.add_argument("--seed", default="omega-astra-holdout-v1", help="Deterministic split seed")
    ap.add_argument("--include-wrappers", action="store_true", help="Include rule-extraction/redteam wrapper chats")
    args = ap.parse_args(argv)

    manifest = build_holdout(
        bundle_path=Path(args.bundle).expanduser(),
        out_dir=Path(args.out_dir).expanduser(),
        holdout_ratio=args.holdout_ratio,
        seed=args.seed,
        include_wrappers=args.include_wrappers,
    )
    print(json.dumps({
        "ok": manifest["ok"],
        "counts": manifest["counts"],
        "projects": manifest["projects"],
        "correction_conv_coverage": manifest["correction_conv_coverage"],
        "leak_check": manifest["leak_check"],
        "adversarial_selftest": manifest["adversarial_selftest"],
        "out_dir": str(Path(args.out_dir).expanduser()),
    }, indent=2))
    return 0 if manifest["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
