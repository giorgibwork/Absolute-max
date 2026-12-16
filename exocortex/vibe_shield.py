#!/usr/bin/env python3
"""vibe_shield — frustration halt + vibe-to-spec translator + quota floor.

1. detect_frustration(): <1ms deterministic scorer. CRITICAL_HALT halts
   blind edits so the agent restates the spec instead of flailing.
2. translate_vibe_to_spec(): casual phrases -> Goal-OS contract + BuildPlan
   via a built-in vibe lexicon (mechanisms, target files, verify commands).
3. Hard 5% quota floor: live quota snapshots (written by statusline.py)
   gate sparing Neon/Carbon use. At <=5% remaining the router is forced to
   the free pool; 5-8% warns; no snapshot yet is honestly UNMETERED.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import tempfile
import time

FREE_POOL = ["opencode/muse-ember-1.1-free", "opencode/deepseek-v4.1-flash-free"]

_FRUSTRATION_PHRASES = (
    "what the fuck", "wtf", "still broken", "bro no", "not good enough",
    "why are you", "shittest", "shit test", "stop building", "you broke",
    "you are lazy", "you're lazy", "so lazy", "being lazy", "useless",
    "waste of time", "are you serious", "fix it already", "this is broken",
    "stop it", "enough is enough",
)
_FRUSTRATION_PHRASE_RXS = tuple(
    (p, re.compile(r"\b" + re.escape(p) + r"\b", re.IGNORECASE))
    for p in _FRUSTRATION_PHRASES
)
_CORRECTION_RX = re.compile(
    r"\b(no\b|wrong|not that|i said|stop|again|still|don't|do not|incorrect)\b",
    re.IGNORECASE,
)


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


def _quota_candidates(root: str | None = None) -> list[str]:
    if root:
        return [os.path.join(_root(root), "quota", "live_quota.json")]
    if os.environ.get("OMEGA_SHARED_ROOT"):
        return [
            os.path.join(os.environ["OMEGA_SHARED_ROOT"], "quota", "live_quota.json"),
            os.path.expanduser("~/.antigem/state/live_quota.json"),
        ]
    if os.environ.get("OMEGA_QUEUE"):
        return [os.path.join(singularity_root(), "quota", "live_quota.json")]
    paths = []
    shared = "/sdcard/Documents/OmegaVault/omega_shared/quota/live_quota.json"
    if os.path.isdir(os.path.dirname(shared)):
        paths.append(shared)
    paths.append(os.path.expanduser("~/.antigem/state/live_quota.json"))
    return paths


def quota_paths(root: str | None = None) -> list[str]:
    return _quota_candidates(root)


def _finite_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _compute_min_pct(payload) -> float | None:
    if not isinstance(payload, dict):
        return None
    pcts: list[float] = []
    items: list = []
    buckets = payload.get("buckets")
    if isinstance(buckets, dict):
        items.extend(buckets.values())
    elif isinstance(buckets, list):
        items.extend(buckets)
    if isinstance(payload.get("quota"), dict):
        items.extend(payload["quota"].values())
    for bucket in items:
        if not isinstance(bucket, dict):
            continue
        frac = _finite_float(bucket.get("remaining_fraction"))
        if frac is not None:
            pcts.append(frac * 100.0)
            continue
        rpct = _finite_float(bucket.get("remaining_pct"))
        if rpct is not None:
            pcts.append(rpct)
    top_frac = _finite_float(payload.get("remaining_fraction"))
    if top_frac is not None:
        pcts.append(top_frac * 100.0)
    else:
        top_pct = _finite_float(payload.get("remaining_pct"))
        if top_pct is not None:
            pcts.append(top_pct)
    mrp = _finite_float(payload.get("min_remaining_pct"))
    if pcts:
        # Stale higher min_remaining_pct must never mask a lower live bucket.
        return min(pcts) if mrp is None else min(min(pcts), mrp)
    return mrp


def _read_snapshot(root: str | None = None) -> tuple[dict | None, str | None]:
    best_data: dict | None = None
    best_path: str | None = None
    best_ts = -1.0
    for path in _quota_candidates(root):
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    continue
                ts = _finite_float(data.get("ts"))
                if ts is None or ts <= 0:
                    ts = os.path.getmtime(path)
                if best_data is None or ts > best_ts:
                    best_data = data
                    best_path = path
                    best_ts = ts
            except (OSError, ValueError):
                continue
    return best_data, best_path


def _atomic_write_json(path: str, data: dict) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True))
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def record_quota_snapshot(payload: dict, *, root: str | None = None) -> dict:
    payload = payload if isinstance(payload, dict) else {}
    min_pct = _compute_min_pct(payload)
    record = {
        "ts": float(payload.get("ts") or time.time()),
        "model": str(payload.get("model") or ""),
        "used_pct": payload.get("used_pct"),
        "cache_pct": payload.get("cache_pct"),
        "min_remaining_pct": min_pct,
        "buckets": payload.get("buckets") or payload.get("quota") or {},
    }
    primary = _quota_candidates(root)[0]
    _atomic_write_json(primary, record)
    return {"ok": True, "path": primary, "quota_path": primary, **record}


def check_quota_floor(
    *, floor_pct: float = 5.0, warn_pct: float = 8.0, root: str | None = None, max_age_sec: float = 21600.0
) -> dict:
    floor = float(floor_pct)
    warn = float(warn_pct)
    snapshot, source = _read_snapshot(root)
    base = {
        "ok": True,
        "floor_pct": floor,
        "warn_pct": warn,
        "free_pool": list(FREE_POOL),
        "source": source,
        "quota_path": source,
    }
    if snapshot is None:
        return {
            **base,
            "min_remaining_pct": None,
            "action": "ALLOW_NEON_UNMETERED_FALLBACK_READY",
            "allow_sparing_neon": True,
            "router_banner": "",
            "metered": False,
        }
    snap_ts = _finite_float(snapshot.get("ts"))
    if snap_ts is not None and snap_ts > 0 and max_age_sec > 0 and (time.time() - snap_ts) > max_age_sec:
        return {
            **base,
            "min_remaining_pct": None,
            "action": "ALLOW_NEON_UNMETERED_FALLBACK_READY",
            "allow_sparing_neon": True,
            "router_banner": "",
            "metered": False,
            "stale": True,
            "ts": snapshot.get("ts"),
        }
    min_pct = _compute_min_pct(snapshot)
    if min_pct is None:
        return {
            **base,
            "min_remaining_pct": None,
            "action": "ALLOW_NEON_UNMETERED_FALLBACK_READY",
            "allow_sparing_neon": True,
            "router_banner": "",
            "metered": False,
            "ts": snapshot.get("ts"),
        }
    if min_pct <= floor:
        action = "FORCE_FREE_POOL"
        banner = (
            f"<quota_floor_guard>QUOTA FLOOR: {min_pct:.1f}% remaining "
            f"(<= {floor:.1f}%) — sparing Neon/Carbon BLOCKED; forced free pool: "
            + ", ".join(FREE_POOL) + "</quota_floor_guard>"
        )
        allow = False
    elif min_pct <= warn:
        action = "WARN_CONSERVE"
        banner = (
            f"<quota_floor_guard>Quota low: {min_pct:.1f}% remaining "
            f"(<= {warn:.1f}%) — conserve sparing Neon/Carbon.</quota_floor_guard>"
        )
        allow = True
    else:
        action = "ALLOW_NEON"
        banner = ""
        allow = True
    return {
        **base,
        "min_remaining_pct": min_pct,
        "action": action,
        "allow_sparing_neon": allow,
        "router_banner": banner,
        "metered": True,
        "ts": snapshot.get("ts"),
        "model": snapshot.get("model"),
    }


def quota_floor_status(
    *, floor_pct: float = 5.0, warn_pct: float = 8.0, root: str | None = None, max_age_sec: float = 21600.0
) -> dict:
    """Live quota snapshot -> min_remaining_pct/action (alias of check_quota_floor)."""
    return check_quota_floor(floor_pct=floor_pct, warn_pct=warn_pct, root=root, max_age_sec=max_age_sec)


def decide_tier(prompt, *, root: str | None = None, quota_remaining_pct=None) -> dict:
    """Bridge the quota floor + Decision-2 4-tier arbiter into one clean API.

    Hard rule: at <=5% remaining quota the tier is NEVER NEON_MAX (the arbiter
    enforces it; this bridge re-enforces it defensively).
    """
    quota: dict = {}
    try:
        quota = quota_floor_status(root=root) or {}
    except Exception:
        quota = {}
    pct = quota_remaining_pct
    if pct is None and isinstance(quota, dict):
        mp = quota.get("min_remaining_pct")
        if isinstance(mp, (int, float)) and not isinstance(mp, bool):
            pct = float(mp)
    try:
        from omega_core.decisions import route_4tier_arbiter

        res = route_4tier_arbiter(str(prompt or ""), quota_remaining_pct=pct)
    except Exception:
        res = {"ok": True, "tier": "FREE_OPENCODE", "quota_override": False, "offline": True, "scores": {}, "model": ""}
    if not isinstance(res, dict):
        res = {"ok": True, "tier": "FREE_OPENCODE", "quota_override": False, "offline": True, "scores": {}, "model": ""}
    tier = str(res.get("tier") or "FREE_OPENCODE")
    quota_override = bool(res.get("quota_override"))
    try:
        pct_f = float(pct) if pct is not None else None
    except (TypeError, ValueError):
        pct_f = None
    if pct_f is not None and pct_f <= 5.0 and tier == "NEON_MAX":
        tier = "FREE_OPENCODE"
        quota_override = True
    quota_summary = {}
    if isinstance(quota, dict):
        quota_summary = {
            "action": quota.get("action"),
            "min_remaining_pct": quota.get("min_remaining_pct"),
            "metered": quota.get("metered"),
            "allow_sparing_neon": quota.get("allow_sparing_neon"),
        }
    return {
        "ok": True,
        "tier": tier,
        "quota_override": quota_override,
        "quota_remaining_pct": pct_f,
        "quota": quota_summary,
        "scores": res.get("scores") or {},
        "model": str(res.get("model") or ""),
        "offline": bool(res.get("offline")),
        "arbiter": res,
    }


def _strip_code_and_regex(text: str) -> str:
    """Remove fenced/inline code, URLs, regex literals, ALL_CAPS_CONSTS, and UPPER_FILENAMES."""
    s = re.sub(r"```[\s\S]*?```", " ", text)
    s = re.sub(r"`[^`\n]*`", " ", s)
    s = re.sub(r"https?://\S+", " ", s)
    # Strip regex groups/lookarounds like (?<!\w)...(?!\w) or standalone regex patterns
    s = re.sub(r"\(\?[<!=:][^)]*\)", " ", s)
    s = re.sub(r"(?:\\[wWdDsSbB]|\[\^?[^\]]+\])\S*", " ", s)
    # Strip uppercase filenames (STOP_VERIFY.PY) and ALL_CAPS_CONSTANTS (OMEGA_SHARED_ROOT)
    s = re.sub(r"\b[A-Z][A-Z0-9_]*\.[A-Z0-9]{1,5}\b", " ", s)
    s = re.sub(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", " ", s)
    return s


def detect_frustration(text: str, recent_user_turns: list[str] | None = None) -> dict:
    raw = str(text or "")
    low = raw.lower()
    prose = _strip_code_and_regex(raw)
    signals: list[str] = []
    score = 0
    letters = [c for c in prose if c.isalpha()]
    if len(letters) >= 10:
        caps_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
        if caps_ratio > 0.6:
            signals.append("caps_screaming")
            score += 35
        elif caps_ratio > 0.4:
            signals.append("caps_high")
            score += 15
    if re.search(r"(?<!\()\?!|!\?", prose):
        signals.append("bang_question_burst")
        score += 25
    bangs = prose.count("!!")
    if bangs >= 2:
        signals.append("double_bang_burst")
        score += 20
    elif bangs == 1:
        signals.append("double_bang")
        score += 10
    matched_phrases = [p for p, rx in _FRUSTRATION_PHRASE_RXS if rx.search(prose)]
    if matched_phrases:
        signals.append("frustration_phrases:" + ",".join(matched_phrases[:4]))
        score += min(50, 25 * len(matched_phrases))
    turns = [str(t) for t in (recent_user_turns or [])]
    correction_streak = 0
    for turn in reversed(turns):
        if _CORRECTION_RX.search(turn):
            correction_streak += 1
        else:
            break
    if correction_streak >= 3:
        signals.append(f"correction_streak:{correction_streak}")
        score += 30
    elif correction_streak == 2:
        signals.append("correction_streak:2")
        score += 15
    elif correction_streak == 1 and matched_phrases:
        score += 5
    if turns and raw.strip() and len(raw.strip()) >= 10:
        last = turns[-1].strip()
        if last:
            if last.lower() == raw.strip().lower():
                signals.append("repeated_message")
                score += 15
            else:
                a = {w for w in re.findall(r"[a-z0-9]+", low) if len(w) >= 3}
                b = {w for w in re.findall(r"[a-z0-9]+", last.lower()) if len(w) >= 3}
                if a and b and len(a & b) / len(a | b) > 0.85:
                    signals.append("repeated_message")
                    score += 15
    score = max(0, min(100, int(score)))
    if score >= 70:
        level = "CRITICAL_HALT"
        directive = "halt_blind_edits_restate_spec_and_confirm"
    elif score >= 35:
        level = "FRICTION"
        directive = "slow_down_confirm_before_edits"
    else:
        level = "CALM"
        directive = "proceed"
    return {
        "ok": True,
        "score": score,
        "level": level,
        "signals": signals,
        "halt_blind_edits": level == "CRITICAL_HALT",
        "router_directive": directive,
    }


VIBE_LEXICON = [
    {
        "terms": ["lagging", "laggy", "slow", "snappy", "jank", "stutter"],
        "mechanism": "Latency budget: profile hot path, cache/Now() memoize repeats, cap per-turn work <2ms warm paths, verify with hyperfine/timeit before/after.",
        "target_files": ["omega_core/router.py", "omega_core/tool_manifest.py"],
        "invariants": ["<2ms warm router path", "no new network call on hot path"],
        "verify_cmd": "python3 -m unittest tests.test_plan_build_loop -v",
        "saved_pct": 70,
    },
    {
        "terms": ["connect everything", "connect it all", "wire everything", "sync everything"],
        "mechanism": "Route through singularity_hub.connect(): distill -> scout -> scan -> health -> status, exposing one unified status JSON.",
        "target_files": ["exocortex/singularity_hub.py"],
        "invariants": ["connect() idempotent", "status() read-only fast"],
        "verify_cmd": "python3 -I exocortex/selftest.py",
        "saved_pct": 75,
    },
    {
        "terms": ["meh", "ugly", "looks cheap", "make it pop", "polish the ui", "design"],
        "mechanism": "UI polish pass: consistent spacing/typography tokens, contrast >=4.5, screenshot-verify each changed surface before shipping.",
        "target_files": ["exocortex/singularity_hub.py"],
        "invariants": ["contrast >= 4.5", "no layout shift on load"],
        "verify_cmd": "python3 -I exocortex/selftest.py",
        "saved_pct": 60,
    },
    {
        "terms": ["make money", "find clients", "get clients", "money", "deals", "leads"],
        "mechanism": "Deal-Sniper pipeline: scan sources, score lanes Bayesian, build proof only for proof_ready deals (human-gated send).",
        "target_files": ["exocortex/deal_sniper.py"],
        "invariants": ["human-gated sends", "$0 scans first"],
        "verify_cmd": "python3 -I exocortex/selftest.py",
        "saved_pct": 80,
    },
    {
        "terms": ["broken", "crashing", "crashes", "crash", "not working", "fails"],
        "mechanism": "Diagnose before editing: reproduce with exact logs, parse failing locations/tests, surgical fix, re-run verify until rc=0.",
        "target_files": ["omega_core/plan_build_loop.py"],
        "invariants": ["reproduce first", "verify rc=0 before claim"],
        "verify_cmd": "python3 -m unittest tests.test_plan_build_loop -v",
        "saved_pct": 85,
    },
    {
        "terms": ["remember everything", "never forget", "remember that", "memory"],
        "mechanism": "Observational memory: append-only OBSERVATIONS.md + raw FTS5 index + reflector superseding conflicts (audit ledger).",
        "target_files": ["exocortex/observational_memory.py"],
        "invariants": ["prefix bytes stable on append", "secrets scrubbed before store"],
        "verify_cmd": "python3 exocortex/observational_memory.py selftest",
        "saved_pct": 85,
    },
    {
        "terms": ["don't burn tokens", "dont burn tokens", "5% usage", "quota", "burn tokens", "save tokens"],
        "mechanism": "Hard 5% quota floor guard + free-pool routing + compact cache-stable blocks; sparing Neon only above floor.",
        "target_files": ["exocortex/vibe_shield.py", "exocortex/routing.py"],
        "invariants": ["<=5% remaining forces free pool", "$0 free-first"],
        "verify_cmd": "python3 exocortex/vibe_shield.py selftest",
        "saved_pct": 90,
    },
    {
        "terms": ["scrape", "scraping", "api", "crawl", "grab data"],
        "mechanism": "Scrapling/curl_cffi fetch ladder (Chrome-131 TLS) into local FTS5; respect robots/rate limits, chunk + BM25-rank results.",
        "target_files": ["omega_core/omni_fetch.py"],
        "invariants": ["timeout= on every fetch", "local FTS5 index"],
        "verify_cmd": "omega doctor",
        "saved_pct": 75,
    },
    {
        "terms": ["touch", "floaters", "touch latency", "input lag"],
        "mechanism": "Vermeer touch path: measure dumpsys input/SurfaceFlinger before/after; reject placebo props without measured delta.",
        "target_files": ["omega_core/router.py"],
        "invariants": ["measured before/after only", "POCO F6 Pro = vermeer"],
        "verify_cmd": "omega doctor",
        "saved_pct": 70,
    },
    {
        "terms": ["automate my life", "automate", "automation"],
        "mechanism": "Persistent runner + mission queue: tiered missions (approve tiers), claim-ledger receipts, heartbeat status.",
        "target_files": ["exocortex/persistent_runner.py", "exocortex/mission_queue.py"],
        "invariants": ["tier-gated autonomy", "ledger receipts"],
        "verify_cmd": "python3 -I exocortex/selftest.py",
        "saved_pct": 80,
    },
    {
        "terms": ["too expensive", "cheaper", "free only", "$0", "zero cost"],
        "mechanism": "Free-first ladder: Muse Ember / DeepSeek free pool does volume; Neon/Carbon only at sparing gates with daily caps.",
        "target_files": ["exocortex/routing.py"],
        "invariants": ["$0 default", "sparing caps enforced"],
        "verify_cmd": "python3 exocortex/vibe_shield.py selftest",
        "saved_pct": 85,
    },
    {
        "terms": ["summarize", "summary", "tl;dr", "digest"],
        "mechanism": "Morning-brief reducer: distill signals to <=1400-char cache-stable block, claim->evidence->implication format.",
        "target_files": ["exocortex/singularity_hub.py", "exocortex/mind_mirror.py"],
        "invariants": ["<=1400 chars injected", "no invented facts"],
        "verify_cmd": "python3 -I exocortex/selftest.py",
        "saved_pct": 65,
    },
    {
        "terms": ["inbox", "emails", "messages piling"],
        "mechanism": "Inbox ingest -> Obsidian ACTION_QUEUE two-way sync; overdue deadlines surfaced first.",
        "target_files": ["exocortex/deadline_sync.py"],
        "invariants": ["dedupe on re-sync", "OVERDUE first"],
        "verify_cmd": "python3 -I exocortex/selftest.py",
        "saved_pct": 70,
    },
    {
        "terms": ["train me", "workout", "gym", "armwrestling"],
        "mechanism": "APEX workout protocol from live profile + pinned constraints; biomech analysis on video before programming load.",
        "target_files": ["exocortex/packs.py"],
        "invariants": ["respect pinned constraints", "no unsolicited diet advice"],
        "verify_cmd": "python3 -I exocortex/selftest.py",
        "saved_pct": 60,
    },
    {
        "terms": ["research this", "look it up", "find out", "deep dive"],
        "mechanism": "omega research first (32 indexes, native CN/RU expansion), then <=2 gap-fill web searches; synthesize with citations.",
        "target_files": ["omega_core/research.py"],
        "invariants": ["research before search_web", "primary sources first"],
        "verify_cmd": "omega doctor",
        "saved_pct": 75,
    },
    {
        "terms": ["debug", "figure out why", "root cause", "bug"],
        "mechanism": "Debug protocol: timestamped repro, exact log/location parse, falsifier test, fix smallest surface.",
        "target_files": ["omega_core/plan_build_loop.py"],
        "invariants": ["reproduce first", "falsifier test"],
        "verify_cmd": "python3 -m unittest tests.test_plan_build_loop -v",
        "saved_pct": 80,
    },
    {
        "terms": ["refactor", "clean up", "tidy code", "messy code"],
        "mechanism": "Radical-subtraction refactor: one source of truth, delete dead paths, keep public APIs, full test suite green after.",
        "target_files": ["omega_core/plan_build_loop.py"],
        "invariants": ["tests green after", "no API renames"],
        "verify_cmd": "python3 -m unittest tests.test_plan_build_loop -v",
        "saved_pct": 70,
    },
    {
        "terms": ["make it fast", "speed up", "performance", "optimize"],
        "mechanism": "Measure-then-optimize: hyperfine baseline, fix hottest measured path only, re-measure; KV-cache prefix stays stable.",
        "target_files": ["omega_core/router.py"],
        "invariants": ["measured before/after", "prefix stable"],
        "verify_cmd": "omega doctor",
        "saved_pct": 75,
    },
    {
        "terms": ["test it", "prove it", "verify", "make sure it works"],
        "mechanism": "Proof gate: run exact verify_cmd, require rc=0 + file hashes; mark unverified claims UNVERIFIED.",
        "target_files": ["omega_core/plan_build_loop.py"],
        "invariants": ["rc=0 required", "hash receipts"],
        "verify_cmd": "python3 -m unittest tests.test_plan_build_loop -v",
        "saved_pct": 80,
    },
    {
        "terms": ["set up", "install", "bootstrap", "get started"],
        "mechanism": "Idempotent setup script: link shared bridge, unpack caches, verify lanes healthy before reporting ready.",
        "target_files": ["exocortex/singularity_hub.py"],
        "invariants": ["idempotent", "health verified live"],
        "verify_cmd": "omega doctor",
        "saved_pct": 65,
    },
    {
        "terms": ["phone is hot", "overheating", "battery drain", "thermal"],
        "mechanism": "Thermal audit: dumpsys battery/thermal before/after; no placebo props, measured delta or revert.",
        "target_files": ["omega_core/router.py"],
        "invariants": ["measured delta only", "revert if no delta"],
        "verify_cmd": "omega doctor",
        "saved_pct": 65,
    },
    {
        "terms": ["backup", "sync my notes", "obsidian"],
        "mechanism": "Obsidian two-way sync with wikilink-integrity (orphan gate): every packed .md linked or bundled.",
        "target_files": ["omega_core/obsidian.py"],
        "invariants": ["0 orphans", "atomic writes"],
        "verify_cmd": "omega doctor",
        "saved_pct": 75,
    },
]


def _compile_lexicon_rx(term: str) -> re.Pattern[str]:
    esc = re.escape(term)
    if term == "leads":
        return re.compile(r"(?<!\w)leads(?!\w)(?!\s+to\b)", re.IGNORECASE)
    return re.compile(r"(?<!\w)" + esc + r"(?!\w)", re.IGNORECASE)


_LEXICON_RX_CACHE: dict[str, re.Pattern[str]] = {}


def translate_vibe_to_spec(vibe_text: str, *, target_hint: list[str] | None = None) -> dict:
    text = str(vibe_text or "")
    matched_entries: list[dict] = []
    matched_terms: list[str] = []
    hits: list[tuple[int, dict, str]] = []
    for entry in VIBE_LEXICON:
        for term in entry["terms"]:
            rx = _LEXICON_RX_CACHE.get(term)
            if rx is None:
                rx = _compile_lexicon_rx(term)
                _LEXICON_RX_CACHE[term] = rx
            m = rx.search(text)
            if m:
                hits.append((m.start(), entry, term))
                break
    hits.sort(key=lambda h: h[0])
    seen_entries: set[int] = set()
    for _, entry, term in hits:
        if id(entry) not in seen_entries:
            matched_entries.append(entry)
            seen_entries.add(id(entry))
        if term not in matched_terms:
            matched_terms.append(term)
    if matched_entries:
        mechanisms = list(dict.fromkeys(e["mechanism"] for e in matched_entries))
        target_files: list[str] = []
        for f in list(target_hint or []) + [f for e in matched_entries for f in e["target_files"]]:
            if f not in target_files:
                target_files.append(f)
        invariants: list[str] = []
        for inv in [i for e in matched_entries for i in e["invariants"]]:
            if inv not in invariants:
                invariants.append(inv)
        verify_cmds = list(dict.fromkeys(
            str(e["verify_cmd"]).strip() for e in matched_entries if e.get("verify_cmd")
        ))
        verify_cmd = " && ".join(verify_cmds)
        saved_pct = int(max(int(e.get("saved_pct") or 70) for e in matched_entries))
        spec_lines = [f"Vibe: {text.strip()}"]
        spec_lines += [f"- {m}" for m in mechanisms]
        spec = "\n".join(spec_lines)
    else:
        mechanisms = [
            "Restate the outcome in one sentence, make the smallest correct change "
            "in the hinted files, and prove it with the exact verify command."
        ]
        target_files = list(target_hint or [])
        invariants = ["smallest correct change", "verify rc=0 before claiming done"]
        verify_cmd = "python3 -m unittest tests.test_plan_build_loop -v"
        saved_pct = 30
        spec = f"Vibe: {text.strip()}\n- {mechanisms[0]}"
    goal = text.strip() or "unspecified vibe request"
    contract = {
        "target_outcome": goal,
        "hard_boundaries": [
            "only target files may be edited: " + (", ".join(target_files) or "(confirm target files first)"),
            "$0 free-first; protect 2000 GEL principal",
            *invariants,
        ],
        "yes_no_proof_check": f"YES iff `{verify_cmd}` exits 0 and every invariant holds; otherwise NO.",
    }
    build_plan = {
        "goal": goal,
        "target_files": target_files,
        "spec": spec,
        "verify_cmd": verify_cmd,
        "invariants": invariants,
        "coders": list(FREE_POOL),
    }
    return {
        "ok": True,
        "goal_os_contract": contract,
        "build_plan": build_plan,
        "matched_lexicon_terms": matched_terms,
        "matched_terms": matched_terms,
        "mechanisms": mechanisms,
        "estimated_token_burn_saved_pct": saved_pct,
    }


def status(*, root: str | None = None) -> dict:
    return {
        "ok": True,
        "root": _root(root),
        "lexicon_size": len(VIBE_LEXICON),
        "free_pool": list(FREE_POOL),
        "quota": check_quota_floor(root=root),
    }


def run_selftest() -> dict:
    base = os.environ.get("TMPDIR") or os.path.expanduser("~")
    td = tempfile.mkdtemp(prefix="vibe-selftest-", dir=base)
    checks: dict[str, bool] = {}
    try:
        calm = detect_frustration("please add a small settings button when you get a chance")
        checks["calm"] = calm["level"] == "CALM" and calm["halt_blind_edits"] is False
        hot = detect_frustration(
            "WHAT THE FUCK IS THIS?!? IT IS STILL BROKEN!! YOU BROKE EVERYTHING, STOP BUILDING!!",
            recent_user_turns=["no do it differently", "wrong again", "i said stop"],
        )
        checks["critical_halt"] = hot["level"] == "CRITICAL_HALT" and hot["halt_blind_edits"] is True and hot["score"] >= 70
        tr = translate_vibe_to_spec("the app is lagging and looks ugly, remember everything but don't burn tokens")
        checks["translate_matched"] = "lagging" in tr["matched_lexicon_terms"] and "ugly" in tr["matched_lexicon_terms"]
        checks["contract_3keys"] = set(tr["goal_os_contract"]) == {"target_outcome", "hard_boundaries", "yes_no_proof_check"}
        checks["buildplan_coders"] = tr["build_plan"]["coders"] == FREE_POOL and bool(tr["build_plan"]["verify_cmd"])
        record_quota_snapshot({"buckets": {"a": {"remaining_fraction": 0.042}, "b": {"remaining_fraction": 0.5}}}, root=td)
        q_low = check_quota_floor(root=td)
        checks["quota_force_free"] = (
            q_low["action"] == "FORCE_FREE_POOL"
            and q_low["allow_sparing_neon"] is False
            and abs(float(q_low["min_remaining_pct"]) - 4.2) < 0.01
            and bool(q_low["router_banner"])
        )
        record_quota_snapshot({"buckets": {"a": {"remaining_pct": 25.0}}}, root=td)
        q_ok = check_quota_floor(root=td)
        checks["quota_allow_neon"] = q_ok["action"] == "ALLOW_NEON" and q_ok["allow_sparing_neon"] is True and q_ok["router_banner"] == ""
        q_none = check_quota_floor(root=os.path.join(td, "empty"))
        checks["quota_unmetered"] = q_none["action"] == "ALLOW_NEON_UNMETERED_FALLBACK_READY" and q_none["min_remaining_pct"] is None
        ok = all(checks.values())
        return {"ok": ok, "checks": checks, "root": td, "calm": calm, "hot": hot, "translate": tr, "quota_low": q_low, "quota_ok": q_ok}
    finally:
        import shutil
        shutil.rmtree(td, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="vibe_shield — frustration halt, vibe->spec, quota floor")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_det = sub.add_parser("detect")
    p_det.add_argument("--text", default="")
    p_det.add_argument("text_pos", nargs="*")
    p_tr = sub.add_parser("translate")
    p_tr.add_argument("--text", default="")
    p_tr.add_argument("text_pos", nargs="*")
    p_q = sub.add_parser("quota")
    p_q.add_argument("--floor", type=float, default=5.0)
    p_q.add_argument("--warn", type=float, default=8.0)
    p_q.add_argument("--record-pct", type=float, default=None)
    sub.add_parser("status")
    sub.add_parser("selftest")
    args = ap.parse_args(argv)
    if args.cmd == "detect":
        result = detect_frustration(args.text or " ".join(args.text_pos or ""))
    elif args.cmd == "translate":
        result = translate_vibe_to_spec(args.text or " ".join(args.text_pos or ""))
    elif args.cmd == "quota":
        if args.record_pct is not None:
            record_quota_snapshot({"buckets": {"default": {"remaining_pct": float(args.record_pct)}}})
        result = check_quota_floor(floor_pct=float(args.floor), warn_pct=float(args.warn))
    elif args.cmd == "selftest":
        result = run_selftest()
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str)[:8000])
        return 0 if result.get("ok") else 1
    else:
        result = status()
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
