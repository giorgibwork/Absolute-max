#!/usr/bin/env python3
"""Export a secret-scrubbed .tar.gz bundle of AntiGem chats, memories, skills, and vault notes.

Keeps raw chats and personal state out of Git while giving external agents (e.g., Astra)
a clean, self-contained, redacted snapshot alongside the GitHub `Absolute-max` repo.

Usage:
  python3 ~/projects/Absolute-max/scripts/export_astra_bundle.py
  python3 ~/projects/Absolute-max/scripts/export_astra_bundle.py --out /sdcard/Download/omega_astra_bundle.tar.gz
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tarfile
import time
from typing import Any

SKIP_FILENAME_RX = re.compile(
    r"(?:\.mcp_secret|id_ed25519|id_rsa|oauth[-_]?token|\.git-credentials|cookies|keyring|\.env$|\.pem$|\.key$)",
    re.IGNORECASE,
)

REDACT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("google_oauth", re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("kv_secret", re.compile(r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\b\s*[:=]\s*['\"]?)([^\s'\",;}{]{12,})")),
)


def scrub_text(text: str) -> tuple[str, int]:
    hits = 0
    out = text
    for name, rx in REDACT_PATTERNS:
        if name == "kv_secret":
            out, n = rx.subn(r"\1[REDACTED_SECRET]", out)
        else:
            out, n = rx.subn("[REDACTED_SECRET]", out)
        hits += n
    return out, hits


def add_text_to_tar(tf: tarfile.TarFile, arcname: str, text: str, manifest: list[dict[str, Any]]) -> int:
    cleaned, hits = scrub_text(text)
    raw = cleaned.encode("utf-8", errors="replace")
    info = tarfile.TarInfo(name=arcname)
    info.size = len(raw)
    info.mtime = int(time.time())
    tf.addfile(info, io.BytesIO(raw))
    manifest.append({"arcname": arcname, "bytes": len(raw), "redactions": hits})
    return hits


def dump_sqlite_readonly(db_path: Path, tf: tarfile.TarFile, prefix: str, manifest: list[dict[str, Any]], max_rows_per_table: int = 5000) -> int:
    total_hits = 0
    if not db_path.is_file():
        return 0
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except Exception:
        return 0
    try:
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
        ]
        for tbl in tables:
            try:
                cur = conn.execute(f'SELECT * FROM "{tbl}" LIMIT ?', (max_rows_per_table,))
                cols = [d[0] for d in (cur.description or [])]
                lines = []
                for row in cur.fetchall():
                    obj = {}
                    for k, v in zip(cols, row):
                        if isinstance(v, bytes):
                            obj[k] = f"<bytes len={len(v)}>"
                        elif isinstance(v, str) and len(v) > 20_000:
                            obj[k] = v[:20_000] + f"... [+{len(v)-20_000} chars]"
                        else:
                            obj[k] = v
                    lines.append(json.dumps(obj, ensure_ascii=False))
                if lines:
                    total_hits += add_text_to_tar(
                        tf,
                        f"{prefix}/{db_path.stem}/{tbl}.jsonl",
                        "\n".join(lines) + "\n",
                        manifest,
                    )
            except Exception:
                continue
    finally:
        conn.close()
    return total_hits


def collect_dir_texts(
    base: Path,
    tf: tarfile.TarFile,
    arc_prefix: str,
    manifest: list[dict[str, Any]],
    *,
    exts: tuple[str, ...] = (".md", ".txt", ".json", ".jsonl", ".yaml", ".yml"),
    max_file_bytes: int = 2_000_000,
) -> int:
    total_hits = 0
    if not base.is_dir():
        return 0
    for fp in sorted(base.rglob("*")):
        if not fp.is_file():
            continue
        if SKIP_FILENAME_RX.search(str(fp)):
            continue
        if fp.suffix.lower() not in exts:
            continue
        try:
            if fp.stat().st_size > max_file_bytes:
                continue
            txt = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = fp.relative_to(base)
        total_hits += add_text_to_tar(tf, f"{arc_prefix}/{rel}", txt, manifest)
    return total_hits


def main(argv: list[str] | None = None) -> int:
    home = Path.home()
    default_out = Path("/sdcard/Download/omega_astra_bundle.tar.gz")
    if not default_out.parent.is_dir():
        default_out = home / "omega_astra_bundle.tar.gz"

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(default_out), help="Output .tar.gz path")
    ap.add_argument("--no-vault", action="store_true", help="Skip /sdcard/Documents/OmegaVault")
    args = ap.parse_args(argv)

    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    antigem = home / ".antigem"
    manifest: list[dict[str, Any]] = []
    redactions = 0

    with tarfile.open(out_path, "w:gz") as tf:
        # 1. Global memories, Glimmer T4 reports, pinned constraints, skills, chat/session files
        redactions += collect_dir_texts(antigem / "memory", tf, "antigem/memory", manifest)
        redactions += collect_dir_texts(antigem / "skills", tf, "antigem/skills", manifest)
        redactions += collect_dir_texts(antigem / "sessions", tf, "antigem/sessions", manifest)
        redactions += collect_dir_texts(antigem / "chats", tf, "antigem/chats", manifest)

        # 2. Read-only SQLite dumps of AntiGem chat/memory vaults (no raw DB locks or binary blobs)
        for db_cand in sorted(antigem.rglob("*.db")):
            if SKIP_FILENAME_RX.search(str(db_cand)):
                continue
            if db_cand.stat().st_size <= 150_000_000:
                redactions += dump_sqlite_readonly(db_cand, tf, "antigem/sqlite_exports", manifest)

        # 3. Obsidian OmegaVault markdown notes (optional)
        vault_dir = Path("/sdcard/Documents/OmegaVault")
        if not args.no_vault and vault_dir.is_dir():
            redactions += collect_dir_texts(vault_dir, tf, "omega_vault", manifest, exts=(".md", ".txt"))

        # 4. Write bundle manifest
        summary = {
            "created_at": round(time.time(), 1),
            "files_included": len(manifest),
            "total_redactions": redactions,
            "files": manifest,
        }
        add_text_to_tar(tf, "MANIFEST.json", json.dumps(summary, indent=2) + "\n", [])

    size_mb = round(out_path.stat().st_size / (1024 * 1024), 2)
    print(json.dumps({
        "ok": True,
        "output": str(out_path),
        "size_mb": size_mb,
        "files_included": len(manifest),
        "secrets_redacted": redactions,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
