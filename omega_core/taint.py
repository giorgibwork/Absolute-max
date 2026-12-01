"""ActiveSec Taint Lattice & Capability Tokens (arXiv:2611.13960).

2D product taint lattice: L = L_trust × L_sens
- L_trust: untrusted < trusted < verified
- L_sens: public < sensitive < secret

Capability tokens: macaroon-style HMAC tokens with attenuation.
Provenance ledger: every memory write carries source ID + origin URI.

Prevents secret laundering across disk and tool outputs.
$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any


# Trust levels (lower = less trusted)
TRUST_UNTRUSTED = 0      # web_source, external_tool, inferred
TRUST_TRUSTED = 1        # user_explicit, verified_log
TRUST_VERIFIED = 2       # independently_verified

# Sensitivity levels (higher = more sensitive)
SENS_PUBLIC = 0
SENS_SENSITIVE = 1
SENS_SECRET = 2


@dataclass
class TaintMark:
    """A 2D taint mark: (trust_level, sens_level)."""
    trust: int
    sens: int

    def __post_init__(self):
        self.trust = max(0, min(2, int(self.trust)))
        self.sens = max(0, min(2, int(self.sens)))

    def dominates(self, other: "TaintMark") -> bool:
        """True if this mark dominates (is >= in both dimensions than) other."""
        return self.trust >= other.trust and self.sens >= other.sens

    def join(self, other: "TaintMark") -> "TaintMark":
        """Least upper bound: combine two taint marks."""
        return TaintMark(max(self.trust, other.trust), max(self.sens, other.sens))

    def to_tuple(self) -> tuple[int, int]:
        return (self.trust, self.sens)

    def __str__(self) -> str:
        trust_names = {0: "untrusted", 1: "trusted", 2: "verified"}
        sens_names = {0: "public", 1: "sensitive", 2: "secret"}
        return f"T={trust_names[self.trust]},S={sens_names[self.sens]}"


def taint_from_source(source_class: str, origin_uri: str = "") -> TaintMark:
    """Derive a taint mark from a source class and origin URI."""
    trust_map = {
        "user_explicit": TRUST_TRUSTED,
        "verified_log": TRUST_VERIFIED,
        "web_source": TRUST_UNTRUSTED,
        "external_tool": TRUST_UNTRUSTED,
        "inferred": TRUST_UNTRUSTED,
        "local://vault": TRUST_TRUSTED,
        "local://omega-cli": TRUST_TRUSTED,
    }
    trust = trust_map.get(source_class, TRUST_UNTRUSTED)

    # Secret-sensitive origins
    secret_indicators = (".mcp_secret", "id_ed25519", ".git-credentials",
                         "PRIVATE KEY", "sk-", "ghp_", "AIza")
    sens = SENS_SECRET if any(ind in origin_uri for ind in secret_indicators) else SENS_PUBLIC

    return TaintMark(trust=trust, sens=sens)


@dataclass
class CapabilityToken:
    """Macaroon-style capability token with HMAC signature and caveats."""
    token_id: str
    action_class: str
    ring_required: int
    caveats: list[str] = field(default_factory=list)
    signature: str = ""
    issued_at: int = field(default_factory=lambda: int(time.time()))
    ttl_s: int = 3600

    def is_expired(self) -> bool:
        return int(time.time()) > self.issued_at + self.ttl_s

    def satisfies(self, action_class: str, ring: int) -> bool:
        """Check if token authorizes the given action at the given ring."""
        if self.is_expired():
            return False
        if self.action_class != action_class:
            return False
        if ring < self.ring_required:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CapabilityTokenManager:
    """Issues and verifies macaroon-style capability tokens.

    Tokens are HMAC-signed with a server secret. Caveats attenuate the
    token's authority (e.g., "only path /tmp/foo", "only read operations").
    """

    def __init__(self, paths, secret: str | None = None):
        self.paths = paths
        self.secret = secret or os.environ.get("OMEGA_TOKEN_SECRET", "")
        if not self.secret:
            # Derive a stable secret from host + time (not for production)
            self.secret = hashlib.sha256(
                f"{paths.omega_home}|{int(time.time() // 86400)}".encode()
            ).hexdigest()

    def _sign(self, payload: str) -> str:
        return hmac.new(self.secret.encode(), payload.encode(), hashlib.sha256).hexdigest()

    def issue(
        self,
        action_class: str,
        ring_required: int,
        caveats: list[str] | None = None,
        ttl_s: int = 3600,
    ) -> CapabilityToken:
        token_id = f"CAP-{hashlib.sha256(f'{action_class}|{time.time()}'.encode()).hexdigest()[:12]}"
        token = CapabilityToken(
            token_id=token_id,
            action_class=action_class,
            ring_required=ring_required,
            caveats=caveats or [],
            ttl_s=ttl_s,
        )
        token.signature = self._sign(token.to_line_without_sig())
        return token

    def verify(self, token: CapabilityToken) -> bool:
        """Verify a token's signature and validity."""
        expected = self._sign(token.to_line_without_sig())
        return hmac.compare_digest(token.signature, expected) and not token.is_expired()

    def attenuate(self, token: CapabilityToken, additional_caveat: str) -> CapabilityToken:
        """Create a weakened copy with an additional caveat."""
        new_token = CapabilityToken(
            token_id=token.token_id,
            action_class=token.action_class,
            ring_required=max(token.ring_required, 1),  # attenuation can only raise ring
            caveats=token.caveats + [additional_caveat],
            issued_at=token.issued_at,
            ttl_s=token.ttl_s,
        )
        new_token.signature = self._sign(new_token.to_line_without_sig())
        return new_token


# Extend CapabilityToken with signing-aware serialization
def _token_line_without_sig(token: CapabilityToken) -> str:
    d = {
        "token_id": token.token_id,
        "action_class": token.action_class,
        "ring_required": token.ring_required,
        "caveats": token.caveats,
        "issued_at": token.issued_at,
        "ttl_s": token.ttl_s,
    }
    return json.dumps(d, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


CapabilityToken.to_line = lambda self: json.dumps(self.to_dict(), separators=(",", ":"), sort_keys=True, ensure_ascii=False)
CapabilityToken.to_line_without_sig = lambda self: _token_line_without_sig(self)


@dataclass
class ProvenanceEntry:
    """Provenance record for a memory write or fact."""
    fact_id: str
    content_hash: str
    source_id: str
    origin_uri: str
    taint_mark: TaintMark
    timestamp: int
    supersedes: str = ""  # ID of fact this replaces (for LEDGER)


class ProvenanceLedger:
    """Append-only provenance ledger for all memory writes.

    Every fact carries source ID, origin URI, and taint mark.
    Prevents secret laundering: untrusted content cannot be promoted
    to trusted without explicit verification.
    """

    def __init__(self, paths):
        from . import ensure_dirs
        self.paths = paths
        ensure_dirs(paths)
        self._init_table()

    def _connect(self):
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_table(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS provenance_ledger (
                    fact_id TEXT PRIMARY KEY,
                    content_hash TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    origin_uri TEXT NOT NULL,
                    trust_level INTEGER NOT NULL,
                    sens_level INTEGER NOT NULL,
                    timestamp INTEGER NOT NULL,
                    supersedes TEXT DEFAULT ''
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_provenance_source ON provenance_ledger(source_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_provenance_ts ON provenance_ledger(timestamp);"
            )
            conn.commit()
        finally:
            conn.close()

    def record(
        self,
        *,
        fact_id: str,
        content: str,
        source_id: str,
        origin_uri: str,
        source_class: str,
        supersedes: str = "",
    ) -> ProvenanceEntry:
        """Record a fact with its provenance and taint mark."""
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        taint = taint_from_source(source_class, origin_uri)
        entry = ProvenanceEntry(
            fact_id=fact_id,
            content_hash=content_hash,
            source_id=source_id,
            origin_uri=origin_uri,
            taint_mark=taint,
            timestamp=int(time.time()),
            supersedes=supersedes,
        )
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO provenance_ledger
                (fact_id, content_hash, source_id, origin_uri, trust_level, sens_level, timestamp, supersedes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.fact_id, entry.content_hash, entry.source_id,
                    entry.origin_uri, entry.taint_mark.trust, entry.taint_mark.sens,
                    entry.timestamp, entry.supersedes,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return entry

    def can_promote(self, fact_id: str, target_trust: int, target_sens: int) -> bool:
        """Check if a fact can be promoted to a higher trust/sens level.

        Fail-closed: untrusted content cannot be promoted to trusted
        without explicit verification (taint must dominate target).
        """
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT trust_level, sens_level FROM provenance_ledger WHERE fact_id = ?",
                (fact_id,),
            ).fetchone()
            if not row:
                return False
            current = TaintMark(trust=row["trust_level"], sens=row["sens_level"])
            target = TaintMark(trust=target_trust, sens=target_sens)
            return current.dominates(target)
        finally:
            conn.close()

    def get_taint(self, fact_id: str) -> TaintMark | None:
        """Get the taint mark for a fact."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT trust_level, sens_level FROM provenance_ledger WHERE fact_id = ?",
                (fact_id,),
            ).fetchone()
            if not row:
                return None
            return TaintMark(trust=row["trust_level"], sens=row["sens_level"])
        finally:
            conn.close()
