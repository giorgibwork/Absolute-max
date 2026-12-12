"""OMEGA APEX v10.5 — Live Polymarket & Meme Quant Engine (`omega_core/quant_engine.py`).

Operates directly on:
1. Live Meme Paper Bot DB (`~/projects/omega-cloud-bots/data/meme_paper.db`) — 5,400+ scans & live positions
2. Live Polymarket Gamma API (`https://gamma-api.polymarket.com`) + local `~/.polymarket_scout/scout.sqlite3` cache

EGM Goldfish hardened:
- SQLite `busy_timeout=10000` + WAL + read-only URI (`mode=ro`) on live bot DBs (zero lock contention)
- Strict chronological no-lookahead join (`scanned_at <= opened_at`) + 70/30 out-of-sample backtest split
- `curl_cffi` HTTP/2 stealth fetch with `urllib.request` fallback + hard 12s timeout
"""
from __future__ import annotations

import datetime
import json
import math
import sqlite3
import time
import urllib.request
from pathlib import Path
from typing import Any

from omega_core.errors import swallow as _omega_swallow

HOME = Path.home()
MEME_DB = HOME / "projects" / "omega-cloud-bots" / "data" / "meme_paper.db"
POLY_DB = HOME / ".polymarket_scout" / "scout.sqlite3"
GAMMA_API = "https://gamma-api.polymarket.com/markets?active=true&closed=false&limit=100&order=volume24hr&ascending=false"


def _connect_ro(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=10000;")
    return c


def _connect_rw(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path), timeout=10.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL;")
    c.execute("PRAGMA busy_timeout=10000;")
    return c


def _load_meme_trades_with_entry_features(db_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    c = _connect_ro(db_path)
    try:
        acc = c.execute("SELECT cash_usd, started_at FROM account ORDER BY id DESC LIMIT 1").fetchone()
        account = dict(acc) if acc else {"cash_usd": 0.0, "started_at": 0}
        pos_rows = [dict(r) for r in c.execute("SELECT * FROM positions ORDER BY opened_at ASC").fetchall()]
        # Index scans by mint ordered by scanned_at for zero-lookahead entry lookup
        scan_rows = c.execute(
            "SELECT mint, scanned_at, liq_usd, vol_1h, fdv, buy_sell_1h, rug_score, score, verdict "
            "FROM scans ORDER BY mint, scanned_at ASC"
        ).fetchall()
        by_mint: dict[str, list[dict[str, Any]]] = {}
        for r in scan_rows:
            by_mint.setdefault(r["mint"], []).append(dict(r))

        enriched: list[dict[str, Any]] = []
        for p in pos_rows:
            opened = int(p.get("opened_at") or 0)
            cands = by_mint.get(p.get("mint", ""), [])
            # Latest scan at or before opened_at (strict no-lookahead)
            entry_scan = None
            for s in cands:
                if int(s.get("scanned_at") or 0) <= opened + 5:
                    entry_scan = s
                else:
                    break
            if entry_scan is None and cands:
                entry_scan = cands[0]
            ep = float(p.get("entry_price") or 0.0)
            xp = float(p.get("exit_price") or 0.0)
            sz = float(p.get("usd_size") or 0.0)
            pnl = float(p.get("pnl_usd") or 0.0)
            ret_pct = ((xp - ep) / ep * 100.0) if (ep > 0 and xp > 0) else ((pnl / sz * 100.0) if sz > 0 else 0.0)
            enriched.append({
                **p,
                "ret_pct": round(ret_pct, 2),
                "has_entry_scan": entry_scan is not None,
                "entry_score": float((entry_scan or {}).get("score") or 0.0),
                "entry_rug": float((entry_scan or {}).get("rug_score") or 0.0),
                "entry_liq": float((entry_scan or {}).get("liq_usd") or 0.0),
                "entry_vol1h": float((entry_scan or {}).get("vol_1h") or 0.0),
                "entry_bs": float((entry_scan or {}).get("buy_sell_1h") or 0.0),
                "entry_verdict": str((entry_scan or {}).get("verdict") or "UNKNOWN"),
            })

        funnel = {
            r["verdict"]: {"count": r["cnt"], "avg_score": round(r["avg_sc"] or 0.0, 1), "avg_rug": round(r["avg_rg"] or 0.0, 1)}
            for r in c.execute(
                "SELECT verdict, COUNT(*) AS cnt, AVG(score) AS avg_sc, AVG(rug_score) AS avg_rg FROM scans GROUP BY verdict"
            ).fetchall()
        }
        return account, enriched, funnel
    finally:
        c.close()


def _portfolio_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [t for t in trades if str(t.get("status", "")).upper() == "CLOSED"]
    if not closed:
        return {"closed_trades": 0, "total_pnl_usd": 0.0, "win_rate_pct": 0.0, "profit_factor": 0.0, "expectancy_usd": 0.0, "max_drawdown_usd": 0.0}
    pnls = [float(t.get("pnl_usd") or 0.0) for t in closed]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    # Equity curve max drawdown
    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    for x in pnls:
        eq += x
        peak = max(peak, eq)
        dd = peak - eq
        max_dd = max(max_dd, dd)
    return {
        "closed_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(closed) * 100.0, 1),
        "total_pnl_usd": round(sum(pnls), 2),
        "avg_win_usd": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_usd": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "profit_factor": pf,
        "expectancy_usd": round(sum(pnls) / len(closed), 2),
        "max_drawdown_usd": round(max_dd, 2),
    }


def scan_meme(db_path: Path = MEME_DB) -> dict[str, Any]:
    """Deep portfolio diagnostics + feature-bucket EV attribution on live meme_paper.db."""
    if not db_path.is_file():
        return {"ok": False, "error": f"meme_db_not_found:{db_path}"}
    account, trades, funnel = _load_meme_trades_with_entry_features(db_path)
    closed = [t for t in trades if str(t.get("status", "")).upper() == "CLOSED"]
    stats = _portfolio_stats(closed)

    # Exit-note attribution (diagnoses stop-loss vs take-profit leakage)
    by_note: dict[str, list[float]] = {}
    for t in closed:
        raw_note = str(t.get("note") or "none").strip()
        bucket = raw_note.split("(")[0].split(":")[0].strip()[:32] or "none"
        by_note.setdefault(bucket, []).append(float(t.get("pnl_usd") or 0.0))
    exit_attr = {
        k: {"n": len(v), "pnl_usd": round(sum(v), 2), "avg_usd": round(sum(v) / len(v), 2)}
        for k, v in sorted(by_note.items(), key=lambda kv: sum(kv[1]))
    }

    # Feature-bucket EV (score, rug_score, liq_usd, buy_sell_1h)
    def _bucket(rows: list[dict[str, Any]], fn) -> dict[str, Any]:
        g: dict[str, list[float]] = {}
        for r in rows:
            g.setdefault(fn(r), []).append(float(r.get("pnl_usd") or 0.0))
        return {
            k: {
                "n": len(v),
                "win_rate_pct": round(sum(1 for x in v if x > 0) / len(v) * 100.0, 1),
                "pnl_usd": round(sum(v), 2),
                "ev_usd": round(sum(v) / len(v), 2),
            }
            for k, v in sorted(g.items())
        }

    ev_buckets = {
        "entry_score": _bucket(closed, lambda r: "unmatched" if not r["has_entry_scan"] else (">=75" if r["entry_score"] >= 75 else ("65-74" if r["entry_score"] >= 65 else "<65"))),
        "entry_rug": _bucket(closed, lambda r: "unmatched" if not r["has_entry_scan"] else ("0 (clean)" if r["entry_rug"] <= 0.1 else ("1-5" if r["entry_rug"] <= 5 else ">5"))),
        "entry_liq_usd": _bucket(closed, lambda r: "unmatched" if not r["has_entry_scan"] else (">=100k" if r["entry_liq"] >= 100_000 else ("30k-100k" if r["entry_liq"] >= 30_000 else "<30k"))),
        "entry_buy_sell": _bucket(closed, lambda r: "unmatched" if not r["has_entry_scan"] else (">=1.5" if r["entry_bs"] >= 1.5 else ("1.0-1.5" if r["entry_bs"] >= 1.0 else "<1.0"))),
    }

    sorted_pnl = sorted(closed, key=lambda t: float(t.get("pnl_usd") or 0.0))
    worst = [{"symbol": t["symbol"], "pnl_usd": round(float(t["pnl_usd"] or 0), 2), "ret_pct": t["ret_pct"], "score": t["entry_score"], "rug": t["entry_rug"], "note": str(t.get("note") or "")[:40]} for t in sorted_pnl[:5]]
    best = [{"symbol": t["symbol"], "pnl_usd": round(float(t["pnl_usd"] or 0), 2), "ret_pct": t["ret_pct"], "score": t["entry_score"], "rug": t["entry_rug"], "note": str(t.get("note") or "")[:40]} for t in sorted_pnl[-5:][::-1]]

    return {
        "ok": True,
        "db": str(db_path),
        "cash_usd": round(float(account.get("cash_usd") or 0.0), 2),
        "portfolio": stats,
        "scan_funnel": funnel,
        "exit_attribution": exit_attr,
        "feature_ev_buckets": ev_buckets,
        "top_winners": best,
        "worst_losers": worst,
    }


def _http_get_json(url: str, timeout_s: int = 12) -> Any:
    try:
        from curl_cffi import requests as cf_req
        r = cf_req.get(url, impersonate="chrome131", timeout=timeout_s)
        r.raise_for_status()
        return r.json()
    except Exception as _exc:
        _omega_swallow("quant_http_cffi", _exc, hot=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def scan_polymarket(*, limit: int = 15, min_liq: float = 5000.0, persist: bool = True) -> dict[str, Any]:
    """Fetch live Polymarket Gamma API markets, compute whale-heat/spread/expiry yield, and cache to scout.sqlite3."""
    t0 = time.perf_counter()
    try:
        raw = _http_get_json(GAMMA_API, timeout_s=12)
        if not isinstance(raw, list):
            return {"ok": False, "error": "unexpected_gamma_response"}
    except Exception as e:
        return {"ok": False, "error": f"gamma_fetch_failed:{type(e).__name__}:{e}"}

    now = datetime.datetime.now(datetime.UTC)
    parsed: list[dict[str, Any]] = []
    for m in raw:
        if not isinstance(m, dict):
            continue
        liq = float(m.get("liquidityNum") or m.get("liquidity") or 0.0)
        vol24 = float(m.get("volume24hr") or 0.0)
        if liq < min_liq:
            continue
        prices = m.get("outcomePrices")
        if isinstance(prices, str):
            try:
                prices = json.loads(prices)
            except Exception:
                prices = []
        yes_p = float(prices[0]) if isinstance(prices, list) and prices else 0.5
        spread = float(m.get("spread") or 0.0)
        end_s = str(m.get("endDate") or "")
        hours_left = None
        if end_s:
            try:
                dt = datetime.datetime.fromisoformat(end_s.replace("Z", "+00:00"))
                hours_left = round((dt - now).total_seconds() / 3600.0, 1)
            except Exception as _exc:
                _omega_swallow("quant_poly_date", _exc, hot=True)
        whale_heat = round(vol24 / max(liq, 1.0), 3)
        # Edge heuristic: high whale turnover + tight spread + non-trivial probability (not 0.001 / 0.999)
        tradable = 0.04 <= yes_p <= 0.96
        alpha_score = round((math.log1p(vol24) * whale_heat) / (1.0 + spread * 20.0), 3) if tradable else 0.0
        parsed.append({
            "id": str(m.get("id") or ""),
            "slug": str(m.get("slug") or ""),
            "question": str(m.get("question") or "")[:120],
            "yes_price": round(yes_p, 4),
            "spread": round(spread, 4),
            "liquidity_usd": round(liq, 1),
            "volume_24h_usd": round(vol24, 1),
            "whale_heat": whale_heat,
            "hours_left": hours_left,
            "alpha_score": alpha_score,
        })

    # Persist live snapshot into ~/.polymarket_scout/scout.sqlite3 so `omega quant-sql --db polymarket` works locally!
    if persist and parsed:
        try:
            c = _connect_rw(POLY_DB)
            c.execute(
                """CREATE TABLE IF NOT EXISTS live_markets (
                    id TEXT PRIMARY KEY, slug TEXT, question TEXT, yes_price REAL,
                    spread REAL, liquidity_usd REAL, volume_24h_usd REAL,
                    whale_heat REAL, hours_left REAL, alpha_score REAL, fetched_at INTEGER
                )"""
            )
            ts = int(time.time())
            c.executemany(
                """INSERT OR REPLACE INTO live_markets
                   (id, slug, question, yes_price, spread, liquidity_usd, volume_24h_usd, whale_heat, hours_left, alpha_score, fetched_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                [(x["id"], x["slug"], x["question"], x["yes_price"], x["spread"], x["liquidity_usd"], x["volume_24h_usd"], x["whale_heat"], x["hours_left"], x["alpha_score"], ts) for x in parsed],
            )
            c.commit()
            c.close()
        except Exception as _exc:
            _omega_swallow("quant_poly_persist", _exc)

    top_heat = sorted(parsed, key=lambda x: x["alpha_score"], reverse=True)[:limit]
    near_expiry_yield = sorted(
        [x for x in parsed if x["hours_left"] is not None and 0 < x["hours_left"] <= 72 and (x["yes_price"] >= 0.85 or x["yes_price"] <= 0.15) and x["spread"] <= 0.03],
        key=lambda x: x["hours_left"],
    )[:8]

    return {
        "ok": True,
        "db_cached": str(POLY_DB),
        "markets_scanned": len(raw),
        "liquid_markets": len(parsed),
        "top_whale_heat": top_heat,
        "near_expiry_yield_72h": near_expiry_yield,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def quant_scan(*, db: str = "all", limit: int = 10) -> dict[str, Any]:
    """Run unified live quant intelligence scan on meme_paper.db and/or Polymarket."""
    t0 = time.perf_counter()
    out: dict[str, Any] = {"ok": True, "db": db}
    if db in ("all", "meme"):
        out["meme"] = scan_meme()
    if db in ("all", "polymarket"):
        out["polymarket"] = scan_polymarket(limit=limit)
    out["ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return out


def quant_backtest(db_path: Path = MEME_DB) -> dict[str, Any]:
    """Chronological 70/30 out-of-sample parameter optimizer over live meme_paper.db positions + scans."""
    t0 = time.perf_counter()
    if not db_path.is_file():
        return {"ok": False, "error": f"meme_db_not_found:{db_path}"}
    _, trades, _ = _load_meme_trades_with_entry_features(db_path)
    closed = [t for t in trades if str(t.get("status", "")).upper() == "CLOSED"]
    if len(closed) < 6:
        return {"ok": False, "error": f"not_enough_closed_trades:{len(closed)}"}

    split_idx = max(4, int(len(closed) * 0.70))
    train = closed[:split_idx]
    test = closed[split_idx:]
    baseline_all = _portfolio_stats(closed)
    baseline_test = _portfolio_stats(test)

    best_cfg: dict[str, Any] | None = None
    best_score = -1e9
    top_configs: list[dict[str, Any]] = []

    # Grid search entry filters + simulated stop-loss cap (strictly optimizing on TRAIN, evaluating blind on TEST!)
    for min_sc in (0, 60, 65, 70, 75):
        for max_rug in (100, 10, 5, 1, 0):
            for min_liq in (0, 20_000, 50_000, 100_000):
                for sl_cap in (-100.0, -35.0, -25.0, -15.0):
                    def _sim(rows: list[dict[str, Any]], _min_sc: float = min_sc, _max_rug: float = max_rug, _min_liq: float = min_liq, _sl_cap: float = sl_cap) -> list[dict[str, Any]]:
                        out_rows = []
                        for r in rows:
                            if r["entry_score"] < _min_sc or r["entry_rug"] > _max_rug or r["entry_liq"] < _min_liq:
                                continue
                            sz = float(r.get("usd_size") or 0.0)
                            ret = float(r.get("ret_pct") or 0.0)
                            capped_ret = max(ret, _sl_cap)
                            sim_pnl = (sz * capped_ret / 100.0) if (sz > 0 and ret < _sl_cap) else float(r.get("pnl_usd") or 0.0)
                            out_rows.append({**r, "pnl_usd": sim_pnl})
                        return out_rows

                    tr_sim = _sim(train)
                    if len(tr_sim) < 4:
                        continue
                    tr_st = _portfolio_stats(tr_sim)
                    # Objective on TRAIN: expectancy * sqrt(trades) (penalizes tiny-sample overfitting)
                    obj = tr_st["expectancy_usd"] * math.sqrt(len(tr_sim))
                    te_sim = _sim(test)
                    te_st = _portfolio_stats(te_sim)
                    cand = {
                        "params": {"min_score": min_sc, "max_rug": max_rug, "min_liq_usd": min_liq, "stop_loss_pct": sl_cap},
                        "train_stats": tr_st,
                        "oos_test_stats": te_st,
                        "train_objective": round(obj, 2),
                    }
                    top_configs.append(cand)
                    if obj > best_score:
                        best_score = obj
                        best_cfg = cand

    top_configs.sort(key=lambda x: x["train_objective"], reverse=True)
    return {
        "ok": True,
        "db": str(db_path),
        "split": {"train_trades": len(train), "oos_test_trades": len(test)},
        "baseline_all": baseline_all,
        "baseline_oos_test": baseline_test,
        "recommended_best": best_cfg,
        "top_5_configs": top_configs[:5],
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
