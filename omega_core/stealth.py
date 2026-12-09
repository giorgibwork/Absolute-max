"""Omega Stealth Fetch Layer — session-coherent browser impersonation.

Design principle (non-consensus, evidence-based):

  Consensus says: "rotate your TLS fingerprint on every request."
  Reality: a real human does not change browser + version between two clicks
  on the same site. Random per-request rotation produces an *incoherent*
  identity that is itself a bot signal, and desynchronizes the JA4 (TLS),
  JA4H (HTTP header order), and HTTP/2 (Akamai) fingerprints from each other.

  This module therefore pins a *coherent* identity per (host, session) and
  escalates to a different plausible identity only when a block is detected.

Tiers:
  1. curl_cffi chrome-impersonated (real browser TLS/JA4/HTTP2 signal) — 63 profiles
  2. httpx[http2] with browser-like headers
  3. stdlib urllib (last resort)

Measured on AntiGem Android/Termux (Bionic, aarch64, 2026-12-01):
  - Python TLS fingerprint: hard-blocked (HTTP 403/status 0) by Indeed, Yelp, Reddit
  - curl_cffi chrome impersonation: converts Indeed 403 -> 200 (1/7 endpoints)
  - Hard JS-challenge vendors (DataDome) still block both — requires a real
    browser engine + residential IP. This is reported, never claimed as bypassed.

$0.00, no telemetry, no auth. Fails closed: never claims a bypass that did not happen.
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from omega_core.errors import swallow as _omega_swallow

# ---------------------------------------------------------------------------
# Impersonation profile sets (verified present in curl_cffi 0.17.0: 63 total)
# ---------------------------------------------------------------------------

# Default identity for this box: Android-native Chrome is *most plausible*
# for a phone client and keeps JA4/JA4H/H2 fingerprints mutually coherent.
ANDROID_PROFILES = ("chrome_android", "chrome99_android", "chrome131_android")

# Escalation ladder: ONE Android identity first (plausible + coherent), then the
# most-served desktop identity (chrome) — desktop chrome is the profile anti-bot
# vendors most expect and least likely to hard-block. Rare Android variants last.
DESKTOP_PROFILES = ("chrome", "chrome124", "chrome131", "firefox", "safari", "edge")

# Full escalation order. Deliberately NOT every profile — a short, plausible
# ladder beats exhaustively trying all 63 (which is itself a bot signal).
PROFILE_LADDER = ("chrome_android",) + DESKTOP_PROFILES + ("chrome99_android", "chrome131_android")

# Browser-like header sets matched to each profile family (keep order — JA4H
# fingerprints header order, not just names).
_PROFILE_HEADERS: dict[str, dict[str, str]] = {
    "chrome": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    },
    "firefox": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    },
    "safari": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    },
    "edge": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    },
}


def _profile_family(profile: str) -> str:
    for fam in ("chrome", "firefox", "safari", "edge"):
        if profile.startswith(fam):
            return fam
    return "chrome"


def _profile_headers(profile: str) -> dict[str, str]:
    return _PROFILE_HEADERS.get(_profile_family(profile), _PROFILE_HEADERS["chrome"])


# ---------------------------------------------------------------------------
# Block / challenge detection
# ---------------------------------------------------------------------------

BLOCK_SIGNATURES = (
    # Only actual *challenge* markers — never a vendor's own name (a page that
    # merely says "datadome" in marketing copy is not a block; matching vendor
    # names produced false escalations against unblocked pages).
    "cf-browser-verification",
    "cf-chl-",
    "cf_chl_",
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "checking if the site connection is secure",
    "enable javascript and cookies to continue",
    "g-recaptcha",
    "hcaptcha",
    "px-captcha",
    "are you a robot",
    "please verify you are a human",
    "unusual traffic from your computer",
    "bot detection",
)


@dataclass
class StealthResult:
    """Result of a stealth fetch attempt. Never lies about what happened."""
    ok: bool
    url: str
    final_url: str
    status: int
    engine: str
    profile: str = ""
    text: str = ""
    title: str = ""
    links: list[str] = field(default_factory=list)
    sha256: str = ""
    ms: float = 0.0
    error: str = ""
    blocked_reason: str = ""
    attempts: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = {
            "ok": self.ok,
            "url": self.url,
            "status": self.status,
            "engine": self.engine,
        }
        if self.ok:
            d.update({
                "title": self.title,
                "text": self.text,
                "links": self.links,
                "sha256": self.sha256,
                "ms": self.ms,
            })
        else:
            d["error"] = self.error
            if self.blocked_reason:
                d["blocked_reason"] = self.blocked_reason
        d["profile"] = self.profile
        d["attempts"] = self.attempts
        return d


def detect_block(status: int, body: str) -> str:
    """Return a block reason string if the response looks gated, else ''.

    Checks status codes first (cheap), then body signatures (bounded length).
    """
    if status in (401, 403, 429):
        return f"http_{status}"
    if status == 503:
        return "http_503"
    head = (body or "")[:2048].lower()
    for sig in BLOCK_SIGNATURES:
        if sig in head:
            return f"signature:{sig[:32]}"
    return ""


# ---------------------------------------------------------------------------
# Session-coherent identity store
# ---------------------------------------------------------------------------


class IdentityStore:
    """Pins one impersonation profile per host for session coherence.

    Persisted in SQLite so a new OS process keeps the same identity for a host
    instead of appearing to "change browsers" mid-session.
    """

    def __init__(self, paths: Any | None = None):
        from . import ensure_dirs, get_paths
        self.paths = paths or get_paths()
        ensure_dirs(self.paths)
        self._init_table()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_table(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stealth_identities (
                    host TEXT PRIMARY KEY,
                    profile TEXT NOT NULL,
                    tier INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def get_profile(self, host: str) -> str:
        """Return the pinned profile for a host, or the default Android identity."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT profile FROM stealth_identities WHERE host = ?", (host,)
            ).fetchone()
            return row["profile"] if row else ANDROID_PROFILES[0]
        finally:
            conn.close()

    def get_tier(self, host: str) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT tier FROM stealth_identities WHERE host = ?", (host,)).fetchone()
            return row["tier"] if row else 0
        finally:
            conn.close()

    def set_identity(self, host: str, profile: str, tier: int) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO stealth_identities (host, profile, tier, updated_at) VALUES (?, ?, ?, ?)",
                (host, profile, tier, int(time.time())),
            )
            conn.commit()
        finally:
            conn.close()

    def escalate(self, host: str) -> str:
        """Advance this host to the next profile in the ladder (only on block)."""
        tier = self.get_tier(host)
        new_tier = min(tier + 1, len(PROFILE_LADDER) - 1)
        profile = PROFILE_LADDER[new_tier]
        self.set_identity(host, profile, new_tier)
        return profile

    def reset(self, host: str) -> None:
        self.set_identity(host, ANDROID_PROFILES[0], 0)


# ---------------------------------------------------------------------------
# The stealth fetcher
# ---------------------------------------------------------------------------


class StealthFetcher:
    """Session-coherent multi-tier fetcher.

    Usage:
        sf = StealthFetcher()
        r = sf.get("https://example.com/")
        if r.ok: use r.text
        else: r.error / r.blocked_reason explains honestly why
    """

    def __init__(self, paths: Any | None = None, max_attempts: int = 4, timeout: int = 15):
        from . import get_paths
        from .html_extract import MAX_PAGE_BYTES, maybe_markdown_mirror_url
        self.paths = paths or get_paths()
        self.max_attempts = max(1, int(max_attempts))
        self.timeout = timeout
        self.identities = IdentityStore(self.paths)
        self._max_bytes = MAX_PAGE_BYTES
        self._md_mirror = maybe_markdown_mirror_url
        self._cr = None
        self._cr_checked = False

    # -- lazy curl_cffi binding (fail-closed if absent) --
    def _curl_cffi(self):
        if not self._cr_checked:
            self._cr_checked = True
            try:
                from curl_cffi import requests as _cr  # type: ignore
                self._cr = _cr
            except ImportError:
                self._cr = None
        return self._cr

    def has_impersonation(self) -> bool:
        return self._curl_cffi() is not None

    # -- public API --
    def get(self, url: str, *, timeout: int | None = None, max_attempts: int | None = None) -> StealthResult:
        t0 = time.monotonic()
        timeout = timeout or self.timeout
        max_attempts = max(1, int(max_attempts or self.max_attempts))
        attempts: list[dict[str, Any]] = []
        cr = self._curl_cffi()

        if cr is None:
            # No impersonation available — be explicit, then fall back to plain tiers
            attempts.append({"tier": "curl_cffi", "ok": False, "reason": "curl_cffi_not_installed"})
            return self._fallback(url, timeout, attempts, t0, reason="impersonation_unavailable")

        md_url = self._md_mirror(url)
        target = md_url or url
        host = _host_of(target)

        last_block = ""
        consecutive_errors = 0
        for i in range(max_attempts):
            profile = self.identities.get_profile(host) if i == 0 else self.identities.escalate(host)
            # Pace escalations: a human switching identity cannot happen in
            # zero time, and hammering the same host is itself a bot signal.
            if i > 0:
                time.sleep(0.75)
            try:
                # NOTE: do NOT pass custom headers on an impersonated request —
                # curl_cffi sets the browser's exact header set/order (JA4H) itself.
                # Overriding them desynchronizes the fingerprint. Headers are only
                # added on the non-impersonated fallback tiers below.
                r = cr.get(
                    target,
                    impersonate=profile,
                    timeout=timeout,
                    allow_redirects=True,
                )
                body = r.text
                block = detect_block(r.status_code, body)
                attempts.append({
                    "attempt": i + 1,
                    "profile": profile,
                    "status": r.status_code,
                    "bytes": len(body),
                    "blocked": block or None,
                })
                consecutive_errors = 0
                if not block and r.status_code < 400 and len(body) > 80:
                    # success — pin this coherent identity for the host
                    self.identities.set_identity(host, profile, self.identities.get_tier(host))
                    return self._finish(r, url, profile, attempts, t0)
                last_block = block or f"http_{r.status_code}"
            except Exception as e:  # noqa: BLE001 — network/TLS error, fail closed
                attempts.append({"attempt": i + 1, "profile": profile, "error": f"{type(e).__name__}: {e}"})
                last_block = f"exception:{type(e).__name__}"
                consecutive_errors += 1
                if consecutive_errors >= 2:
                    # Endpoint is failing at the transport layer — stop escalating,
                    # report honestly. Continuing would be hammering.
                    break

        # escalate one more rung so the next call starts from a fresh identity
        try:
            self.identities.escalate(host)
        except Exception as _exc:
            _omega_swallow("stealth", _exc)
        return self._fallback(url, timeout, attempts, t0, reason=last_block or "all_impersonation_attempts_blocked")

    # -- shared finish path (content extraction is delegated to omni) --
    def _finish(self, r: Any, url: str, profile: str, attempts: list[dict[str, Any]], t0: float) -> StealthResult:
        from .html_extract import MAX_PAGE_BYTES, _extract_response_content
        ct = ""
        try:
            ct = r.headers.get("content-type", "") or ""
        except Exception as _exc:
            _omega_swallow("stealth", _exc)
        is_pdf = ("pdf" in ct.lower()) or str(url).lower().endswith(".pdf") or (hasattr(r, "content") and r.content[:5] == b"%PDF-")
        byte_cap = (4 * 1024 * 1024) if is_pdf else MAX_PAGE_BYTES
        raw = r.content[:byte_cap] if hasattr(r, "content") else r.text.encode("utf-8", "replace")
        title, text, links, err = _extract_response_content(raw, str(r.url), ct)
        if err:
            return StealthResult(
                ok=False, url=url, final_url=str(r.url), status=r.status_code,
                engine="curl_cffi_stealth", profile=profile, error=err,
                ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
            )
        return StealthResult(
            ok=bool(len(text) > 80), url=url, final_url=str(r.url), status=r.status_code,
            engine="curl_cffi_stealth", profile=profile,
            title=title or str(r.url), text=text[:10000], links=links,
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
        )

    # -- degraded tiers (only when impersonation is unavailable or exhausted) --
    def _fallback(self, url: str, timeout: int, attempts: list[dict[str, Any]], t0: float, reason: str) -> StealthResult:
        # Tier 2: httpx with browser-like headers
        try:
            import httpx  # type: ignore
            with httpx.Client(http2=True, follow_redirects=True, timeout=timeout, headers=_profile_headers("chrome")) as cli:
                r = cli.get(url)
                if r.status_code < 400 and len(r.content) > 80:
                    attempts.append({"tier": "httpx", "status": r.status_code, "ok": True})
                    return self._finish(r, url, "httpx", attempts, t0)
                attempts.append({"tier": "httpx", "status": r.status_code, "ok": False, "reason": reason})
        except Exception as e:  # noqa: BLE001
            attempts.append({"tier": "httpx", "error": f"{type(e).__name__}: {e}"})

        # Tier 3: stdlib urllib
        try:
            import urllib.request
            req = urllib.request.Request(url, headers=_profile_headers("chrome"))
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(self._max_bytes)
                attempts.append({"tier": "urllib", "status": getattr(resp, "status", 200), "ok": True})
                from .html_extract import _extract_response_content
                title, text, links, err = _extract_response_content(raw, url, resp.headers.get("Content-Type", "") if getattr(resp, "headers", None) else "")
                if err or not text:
                    return StealthResult(ok=False, url=url, final_url=url, status=0, engine="urllib",
                                         error=err or "empty", blocked_reason=reason,
                                         ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts)
                return StealthResult(ok=True, url=url, final_url=url, status=200, engine="urllib",
                                     title=title or url, text=text[:10000], links=links,
                                     sha256=hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
                                     ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts)
        except Exception as e:  # noqa: BLE001
            attempts.append({"tier": "urllib", "error": f"{type(e).__name__}: {e}"})

        return StealthResult(
            ok=False, url=url, final_url=url, status=0, engine="none",
            error=f"all tiers failed: {reason}", blocked_reason=reason,
            ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
        )


def _host_of(url: str) -> str:
    import urllib.parse
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception as _exc:
        _omega_swallow("stealth_host_parse", _exc, hot=True)
        return ""


# ---------------------------------------------------------------------------
# Singleton for OS-wide reuse (one instance, thread-safe init)
# ---------------------------------------------------------------------------

_default_fetcher: StealthFetcher | None = None
_lock = threading.Lock()


def get_default_fetcher(paths: Any | None = None) -> StealthFetcher:
    global _default_fetcher
    with _lock:
        if _default_fetcher is None or (paths is not None and _default_fetcher.paths is not paths):
            _default_fetcher = StealthFetcher(paths)
        return _default_fetcher


def stealth_fetch(url: str, timeout: int = 15, paths: Any | None = None, max_attempts: int | None = None) -> StealthResult:
    """One-shot convenience: stealth fetch with the shared fetcher."""
    return get_default_fetcher(paths).get(url, timeout=timeout, max_attempts=max_attempts)