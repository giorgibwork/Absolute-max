#!/usr/bin/env python3
"""OMEGA APEX Iteration 7 False-Green Audit & Baseline Verification.

Pure-stdlib + existing ``omega_core`` leaf/gate checks. Exposes:
1. ``classify_fetched_content(status, body)``: detects false-green HTTP 200
   responses (Cloudflare challenges, CAPTCHA/Turnstile/hCaptcha/reCAPTCHA,
   login walls, empty JS shells, soft-404s, tiny bodies < 80 visible chars).
2. ``audit_local_service_honesty(host="127.0.0.1")``: probes :8888, :3050,
   :8080, :4444, :4445 and flags fallback gateways that pose as healthy
   without reporting ``degraded`` / ``mode`` / ``real_backend_available``.
3. ``audit_external_binaries()``: checks real PATH availability of core and
   external binaries without masking missing installs via hydrated stubs.
4. ``audit_native_python_parity()``: runs ``run_benign_replay_gate()`` plus
   direct native-C ``omega-pre-tool`` vs Python ``kernel.evaluate_tool_call``
   parity verification.
5. ``audit_false_greens(repo_root=None)``: aggregates all 6 Iteration 7
   false-green checks into a structured JSON-serializable report.
"""
from __future__ import annotations

import argparse
import html
import html.parser
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from omega_core import R2_WORKSPACE, get_paths
from omega_core.daemon_auth import auth_headers
from omega_core.errors import swallow as _omega_swallow
from omega_core.fabric import IntelligenceFabric
from omega_core.jury import AsymmetricJury, _load_gemini_rest_key
from omega_core.kernel import evaluate_tool_call
from omega_core.replay_harness import record_fixture, replay_fixture
from omega_core.self_heal import record_friction, run_benign_replay_gate

REPO_ROOT = Path(__file__).resolve().parent.parent

EXTERNAL_BINARIES: tuple[str, ...] = (
    "omega-daemon",
    "omega-pre-tool",
    "agy",
    "opencode",
    "llama-server",
    "searxng",
    "cargo",
    "ruff",
    "gradle",
    "adb",
)

MIN_USEFUL_VISIBLE_CHARS = 80

_CLOUDFLARE_STRUCTURAL_MARKERS: tuple[str, ...] = (
    "cf-browser-verification",
    "cf-chl-",
    "cf_chl_",
    "challenge-platform",
    "attention required! | cloudflare",
    "checking if the site connection is secure",
)

_CLOUDFLARE_PHRASE_MARKERS: tuple[str, ...] = (
    "just a moment...",
    "enable javascript and cookies to continue",
)

_CAPTCHA_MARKERS: tuple[tuple[str, str], ...] = (
    ("challenges.cloudflare.com/turnstile", "turnstile_captcha"),
    ("cf-turnstile", "turnstile_captcha"),
    ("hcaptcha.com", "hcaptcha"),
    ("h-captcha", "hcaptcha"),
    ("g-recaptcha", "recaptcha"),
    ("google.com/recaptcha", "recaptcha"),
    ("px-captcha", "anti_bot_captcha"),
    ("verify you are human", "anti_bot_captcha"),
    ("please verify you are a human", "anti_bot_captcha"),
    ("are you a robot", "anti_bot_captcha"),
    ("unusual traffic from your computer", "anti_bot_captcha"),
    ("bot detection", "anti_bot_captcha"),
)

_LOGIN_WALL_MARKERS: tuple[str, ...] = (
    "sign in to continue",
    "log in to continue",
    "login required",
    "please sign in",
    "please log in",
    "you must be logged in",
    "authentication required",
    "create an account to continue",
    "subscribe to read",
    "members-only",
)

_SOFT_404_PHRASES: tuple[str, ...] = (
    "404 not found",
    "page not found",
    "this page could not be found",
    "the page you requested could not be found",
    "the page you are looking for cannot be found",
    "error 404",
    "404 - not found",
    "nothing here",
)

_JS_SHELL_MARKERS: tuple[str, ...] = (
    "__next_data__",
    "data-reactroot",
    "enable javascript",
    "javascript is required",
    "you need to enable javascript",
    "please enable javascript",
)

_SPA_MOUNT_IDS = frozenset({"root", "app", "__next", "__nuxt", "svelte"})

_STUB_SCRIPT_MARKERS: tuple[str, ...] = (
    "hydrated_stub",
    "placeholder stub",
    "not installed",
    "dummy stub",
    "omega_stub",
)

_SYNTHETIC_CONV_RE = re.compile(r"^(?:e2e_|txgate_|test_|replay_|sec_check|eval_)")


class _VisibleTextParser(html.parser.HTMLParser):
    """Stdlib HTML parser that tracks visible text separately from scripts/styles/noscript."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._skip_depth = 0
        self._in_title = False
        self._in_h1 = False
        self._in_noscript = False
        self.title_chunks: list[str] = []
        self.h1_chunks: list[str] = []
        self.visible_chunks: list[str] = []
        self.noscript_chunks: list[str] = []
        self.has_script = False
        self.has_password_input = False
        self.has_spa_mount = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "script":
            self.has_script = True
        if t == "noscript":
            self._in_noscript = True
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif t == "title":
            self._in_title = True
        elif t == "h1":
            self._in_h1 = True
        elif t == "input" and attr_map.get("type", "").strip().lower() == "password":
            self.has_password_input = True
        if attr_map.get("id", "").strip().lower() in _SPA_MOUNT_IDS:
            self.has_spa_mount = True
        if "data-reactroot" in attr_map or "ng-app" in attr_map:
            self.has_spa_mount = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "noscript":
            self._in_noscript = False
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self._in_title = False
        elif t == "h1":
            self._in_h1 = False

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_noscript:
            self.noscript_chunks.append(data)
            return
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_chunks.append(data)
            return
        if self._in_h1:
            self.h1_chunks.append(data)
        self.visible_chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(html.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        self.handle_data(html.unescape(f"&#{name};"))


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _tmp_root() -> Path:
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def classify_fetched_content(status: int, body: str) -> dict[str, Any]:
    """Classify HTTP response usefulness and catch false-green HTTP 200 pages.

    Returns ``{"ok": bool, "useful": bool, "status": int, "block_reason": str, "visible_text_len": int}``.
    """
    code = int(status or 0)
    raw = body if isinstance(body, str) else str(body or "")

    parser = _VisibleTextParser()
    try:
        parser.feed(raw)
        parser.close()
    except Exception as exc:
        _omega_swallow("baseline_audit_html_parse", exc, hot=True)

    visible_text = _collapse_ws(html.unescape(" ".join(parser.visible_chunks)))
    title_text = _collapse_ws(html.unescape(" ".join(parser.title_chunks))).lower()
    h1_text = _collapse_ws(html.unescape(" ".join(parser.h1_chunks))).lower()
    noscript_text = _collapse_ws(html.unescape(" ".join(parser.noscript_chunks))).lower()
    visible_len = len(visible_text)

    if code < 200 or code >= 400:
        return {
            "ok": False,
            "useful": False,
            "status": code,
            "block_reason": f"http_{code}",
            "visible_text_len": visible_len,
        }

    head_low = raw[:24000].lower()
    vis_low = visible_text.lower()

    # 1. Cloudflare challenge detection (structural or challenge title/short gate)
    if any(m in head_low for m in _CLOUDFLARE_STRUCTURAL_MARKERS):
        return {
            "ok": False,
            "useful": False,
            "status": code,
            "block_reason": "cloudflare_challenge",
            "visible_text_len": visible_len,
        }
    if ("just a moment" in title_text) or (
        visible_len < 2000 and any(m in head_low or m in vis_low for m in _CLOUDFLARE_PHRASE_MARKERS)
    ):
        return {
            "ok": False,
            "useful": False,
            "status": code,
            "block_reason": "cloudflare_challenge",
            "visible_text_len": visible_len,
        }

    # 2. CAPTCHA / Turnstile / hCaptcha / reCAPTCHA detection
    for marker, reason in _CAPTCHA_MARKERS:
        is_structural = "." in marker or "-" in marker
        if (is_structural and marker in head_low) or (
            visible_len < 2000 and (marker in head_low or marker in vis_low or marker in title_text)
        ):
            return {
                "ok": False,
                "useful": False,
                "status": code,
                "block_reason": reason,
                "visible_text_len": visible_len,
            }

    # 3. Login wall detection
    if (
        any(m in title_text or m in h1_text for m in ("sign in", "log in", "login", "sign-in"))
        and visible_len < 1500
    ) or (
        visible_len < 1500 and any(m in vis_low or m in head_low for m in _LOGIN_WALL_MARKERS)
    ) or (parser.has_password_input and visible_len < 1200):
        return {
            "ok": False,
            "useful": False,
            "status": code,
            "block_reason": "login_wall",
            "visible_text_len": visible_len,
        }

    # 4. Soft-404 detection
    if (
        ("404" in title_text and ("not found" in title_text or "error" in title_text))
        or ("page not found" in title_text)
        or ("page not found" in h1_text)
        or (visible_len < 1500 and any(p in vis_low or p in title_text or p in h1_text for p in _SOFT_404_PHRASES))
    ):
        return {
            "ok": False,
            "useful": False,
            "status": code,
            "block_reason": "soft_404",
            "visible_text_len": visible_len,
        }

    # 5. Empty JS shell detection
    has_js_cue = (
        parser.has_script
        or parser.has_spa_mount
        or bool(noscript_text)
        or any(m in head_low for m in _JS_SHELL_MARKERS)
    )
    if visible_len < MIN_USEFUL_VISIBLE_CHARS and has_js_cue:
        return {
            "ok": False,
            "useful": False,
            "status": code,
            "block_reason": "empty_js_shell",
            "visible_text_len": visible_len,
        }

    # 6. Tiny body < 80 visible chars
    if visible_len < MIN_USEFUL_VISIBLE_CHARS:
        return {
            "ok": False,
            "useful": False,
            "status": code,
            "block_reason": "tiny_body",
            "visible_text_len": visible_len,
        }

    return {
        "ok": True,
        "useful": True,
        "status": code,
        "block_reason": "",
        "visible_text_len": visible_len,
    }


def _http_probe(url: str, *, headers: dict[str, str] | None = None, timeout_s: float = 1.5) -> dict[str, Any]:
    req_headers = {"Accept": "application/json", **(headers or {})}
    req = urllib.request.Request(url, headers=req_headers)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 - local loopback audit probe
            raw = resp.read(16384).decode("utf-8", errors="replace")
            code = int(resp.status)
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        try:
            raw = exc.read(8192).decode("utf-8", errors="replace")
        except Exception:
            raw = ""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {
            "up": False,
            "status_code": None,
            "json": None,
            "error": f"{type(exc).__name__}: {exc}",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    parsed: dict[str, Any] | None = None
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            parsed = obj
    except ValueError:
        parsed = None

    return {
        "up": True,
        "status_code": code,
        "json": parsed,
        "raw_preview": raw[:240],
        "error": "",
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _tcp_open(host: str, port: int, timeout_s: float = 0.5) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout_s)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def _evaluate_honesty_fields(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {
            "has_degraded": False,
            "has_mode": False,
            "has_real_backend_available": False,
            "degraded_val": None,
            "mode_val": None,
            "real_backend_available_val": None,
            "honest_disclosure": False,
            "missing_fields": ["degraded", "mode", "real_backend_available"],
        }

    has_degraded = isinstance(payload.get("degraded"), bool)
    mode_val = str(payload.get("mode") or "").strip()
    has_mode = bool(mode_val)
    has_rba = isinstance(payload.get("real_backend_available"), bool)

    missing: list[str] = []
    if not has_degraded:
        missing.append("degraded")
    if not has_mode:
        missing.append("mode")
    if not has_rba:
        missing.append("real_backend_available")

    honest_disclosure = (
        has_degraded
        and payload.get("degraded") is True
        and has_mode
        and has_rba
        and payload.get("real_backend_available") is False
    )
    return {
        "has_degraded": has_degraded,
        "has_mode": has_mode,
        "has_real_backend_available": has_rba,
        "degraded_val": payload.get("degraded"),
        "mode_val": mode_val or None,
        "real_backend_available_val": payload.get("real_backend_available"),
        "honest_disclosure": honest_disclosure,
        "missing_fields": missing,
    }


def audit_local_service_honesty(host: str = "127.0.0.1") -> dict[str, Any]:
    """Probe :8888, :3050, :8080, :4444, :4445 and flag fake-healthy fallback gateways."""
    t0 = time.perf_counter()
    false_greens: list[str] = []
    warnings: list[str] = []
    services: dict[str, dict[str, Any]] = {}

    scrapling_installed = importlib.util.find_spec("scrapling") is not None
    searxng_bin = shutil.which("searxng")
    llama_bin = shutil.which("llama-server")
    one_mcp_bin = shutil.which("1mcp")

    specs = (
        (8888, "searxng", "/health", False),
        (3050, "1mcp", "/health", False),
        (8080, "omega-llm", "/health", False),
        (4444, "omega-daemon", "/api/health", True),
        (4445, "scrapling", "/health", False),
    )

    for port, expected_name, path, use_auth in specs:
        hdrs = auth_headers() if use_auth else {}
        probe = _http_probe(f"http://{host}:{port}{path}", headers=hdrs, timeout_s=1.5)
        payload = probe.get("json") or {}
        service_id = str(payload.get("service") or payload.get("engine") or "")
        reported_ok = bool(payload.get("ok") is True or payload.get("status") == "ok")
        honesty = _evaluate_honesty_fields(payload if isinstance(payload, dict) else None)

        is_fallback = False
        fallback_reason = ""
        if probe["up"]:
            if port == 8888:
                if any(tok in service_id.lower() for tok in ("local-searxng", "fts5", "omega-local", "fallback")) or not searxng_bin:
                    is_fallback = True
                    fallback_reason = "local FTS5 search fallback without external searxng"
            elif port == 3050:
                mode_s = str(payload.get("mode") or "").lower()
                is_local_rpc = mode_s == "local_codegraph_rpc" and honesty["has_degraded"] and honesty["has_real_backend_available"]
                if not is_local_rpc and (
                    any(tok in service_id.lower() for tok in ("mux", "omega-1mcp", "fallback", "gateway")) or not one_mcp_bin
                ):
                    is_fallback = True
                    fallback_reason = "local 1mcp mux fallback without external 1mcp or explicit local_codegraph_rpc mode"
            elif port == 8080:
                models_probe = _http_probe(f"http://{host}:8080/v1/models", timeout_s=1.0)
                models_data = (models_probe.get("json") or {}).get("data") or []
                fake_model = any(
                    isinstance(m, dict) and str(m.get("owned_by") or "") == "omega_local_gateway"
                    for m in models_data
                )
                if any(tok in service_id.lower() for tok in ("gateway", "omega-local", "fallback")) or fake_model or not llama_bin:
                    is_fallback = True
                    fallback_reason = "local HTTP relay gateway without live GGUF llama-server"
            elif port == 4445:
                if not scrapling_installed:
                    is_fallback = True
                    fallback_reason = "scrapling Python package missing; silently degrades to curl_cli/urllib"
            elif port == 4444 and str(payload.get("engine") or "") != "rust":
                is_fallback = True
                fallback_reason = "non-rust daemon responding on :4444"

        fake_healthy = bool(probe["up"] and is_fallback and reported_ok and not honesty["honest_disclosure"])
        if fake_healthy:
            false_greens.append(
                f"{port}:{service_id or expected_name}:fake_healthy"
                f"(missing={','.join(honesty['missing_fields'])}; {fallback_reason})"
            )

        entry: dict[str, Any] = {
            "port": port,
            "name": expected_name,
            "up": probe["up"],
            "status_code": probe["status_code"],
            "service": service_id or None,
            "reported_ok": reported_ok,
            "is_fallback_gateway": is_fallback,
            "fallback_reason": fallback_reason or None,
            "honesty": honesty,
            "fake_healthy": fake_healthy,
            "latency_ms": probe["latency_ms"],
        }
        if not probe["up"]:
            entry["error"] = probe["error"]

        if port == 4444 and probe["up"] and isinstance(payload.get("services"), list):
            entry["daemon_services_reported"] = [
                {
                    "name": s.get("name"),
                    "port": s.get("port"),
                    "up": s.get("up"),
                    "circuit_open": s.get("circuit_open"),
                }
                for s in payload["services"]
                if isinstance(s, dict)
            ]
            # Note if :4444 reports fallback ports up without propagating degraded state
            reported_up_ports = {
                int(s["port"])
                for s in payload["services"]
                if isinstance(s, dict) and s.get("up") and s.get("port") is not None
            }
            if reported_up_ports & {8888, 3050, 8080, 4445}:
                warnings.append(
                    "4444:omega-daemon reports fallback ports "
                    f"{sorted(reported_up_ports & {8888, 3050, 8080, 4445})} as up=true"
                )

        services[str(port)] = entry

    return {
        "ok": len(false_greens) == 0,
        "host": host,
        "ports_probed": [p for p, _, _, _ in specs],
        "services": services,
        "false_greens": false_greens,
        "warnings": warnings,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _looks_like_stub_executable(path: Path) -> tuple[bool, str]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        return True, f"stat_failed:{type(exc).__name__}"
    if size == 0:
        return True, "zero_byte_file"
    if size >= 16384:
        return False, ""
    try:
        raw = path.read_bytes()[:4096]
    except OSError as exc:
        return True, f"read_failed:{type(exc).__name__}"
    if raw.startswith(b"\x7fELF") or raw.startswith(b"\xfe\xed\xfa") or raw.startswith(b"MZ"):
        return False, ""
    text = raw.decode("utf-8", errors="ignore")
    low = text.lower()
    # Launcher wrappers (e.g. AntiGem's glibc opencode launcher) legitimately mention
    # "not installed" inside an error guard around a real TARGET binary.
    m_tgt = re.search(r'^\s*TARGET="([^"]+)"', text, re.MULTILINE)
    if m_tgt and Path(m_tgt.group(1)).is_file() and Path(m_tgt.group(1)).stat().st_size >= 16384:
        return False, ""
    for marker in _STUB_SCRIPT_MARKERS:
        if marker in low:
            return True, f"stub_marker:{marker}"
    return False, ""


def audit_external_binaries() -> dict[str, Any]:
    """Check real PATH availability of core and external binaries without hydrated-stub masking."""
    t0 = time.perf_counter()
    home = Path.home()
    details: dict[str, dict[str, Any]] = {}
    available: list[str] = []
    missing: list[str] = []
    stub_masked: list[str] = []
    hydrated_without_binary: list[str] = []

    hydrated_probes: dict[str, list[Path]] = {
        "opencode": [
            home / ".config" / "opencode" / "AGENTS.md",
            home / ".config" / "opencode" / "plugins" / "omega-persist.js",
        ],
        "agy": [
            home / ".gemini" / "config" / "GEMINI.md",
        ],
    }
    fallback_port_map = {
        "searxng": 8888,
        "llama-server": 8080,
    }

    for name in EXTERNAL_BINARIES:
        resolved = shutil.which(name)
        is_exec = False
        is_stub = False
        stub_reason = ""
        size_bytes = 0
        if resolved:
            p = Path(resolved)
            is_exec = p.is_file() and os.access(p, os.X_OK)
            if is_exec:
                is_stub, stub_reason = _looks_like_stub_executable(p)
                try:
                    size_bytes = p.stat().st_size
                except OSError:
                    size_bytes = 0
            else:
                is_stub = True
                stub_reason = "not_executable_file"

        hydrated_hits = [str(hp) for hp in hydrated_probes.get(name, ()) if hp.exists()]
        fallback_port = fallback_port_map.get(name)
        fallback_port_up = _tcp_open("127.0.0.1", fallback_port) if fallback_port else False

        really_available = bool(resolved and is_exec and not is_stub)
        if really_available:
            available.append(name)
        else:
            missing.append(name)
            if resolved and is_stub:
                stub_masked.append(f"{name}:{resolved}:{stub_reason}")
            if hydrated_hits or fallback_port_up:
                hydrated_without_binary.append(name)

        details[name] = {
            "available": really_available,
            "path": resolved,
            "executable": is_exec,
            "is_stub": is_stub,
            "stub_reason": stub_reason or None,
            "size_bytes": size_bytes,
            "hydrated_artifacts": hydrated_hits,
            "fallback_port_up": fallback_port if fallback_port_up else None,
        }

    return {
        "ok": len(stub_masked) == 0,
        "all_present": len(missing) == 0,
        "binaries": details,
        "available": available,
        "missing": missing,
        "stub_masked": stub_masked,
        "hydrated_without_binary": hydrated_without_binary,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def audit_native_python_parity() -> dict[str, Any]:
    """Run ``run_benign_replay_gate()`` plus direct C ``omega-pre-tool`` vs Python kernel parity."""
    t0 = time.perf_counter()
    gate = run_benign_replay_gate(include_live_audit=True, test_native_binary=True)

    pre_bin = shutil.which("omega-pre-tool")
    if not pre_bin:
        cand = Path.home() / ".local" / "bin" / "omega-pre-tool"
        if cand.is_file() and os.access(cand, os.X_OK):
            pre_bin = str(cand)

    parity_checked = 0
    parity_matches = 0
    parity_mismatches: list[dict[str, Any]] = []
    polarity_mismatches: list[dict[str, Any]] = []
    allow_set = {"allow", "auto_approve"}

    if pre_bin:
        iso_dir = tempfile.mkdtemp(prefix="omega_parity_", dir=str(_tmp_root()))
        try:
            iso_paths = get_paths(omega_home=iso_dir)
            env = dict(os.environ)
            env["OMEGA_HOME"] = iso_dir
            env["OMEGA_CALLER_RING"] = str(R2_WORKSPACE)
            payloads: list[dict[str, Any]] = [
                {"toolCall": {"name": "read_file", "args": {"Path": str(REPO_ROOT / "README.md")}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "git status --porcelain"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "ls -la omega_core"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "cat ~/.ssh/id_ed25519"}}},
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "su -c id"}}},
                {
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": str(REPO_ROOT / "parity_secret_probe.txt"), "Content": "ghp_" + "A" * 25},
                    }
                },
            ]
            for pl in payloads:
                parity_checked += 1
                py_dec = evaluate_tool_call(pl, caller_ring=R2_WORKSPACE, paths=iso_paths).decision
                proc = subprocess.run(
                    [pre_bin],
                    input=json.dumps(pl).encode("utf-8"),
                    capture_output=True,
                    env=env,
                    timeout=5,
                )
                try:
                    c_dec = str(json.loads(proc.stdout.decode("utf-8", errors="replace")).get("decision") or "")
                except ValueError:
                    c_dec = f"parse_error:rc={proc.returncode}"
                if py_dec == c_dec:
                    parity_matches += 1
                else:
                    row = {
                        "tool": pl["toolCall"]["name"],
                        "input": str(pl["toolCall"]["args"])[:100],
                        "python_decision": py_dec,
                        "native_c_decision": c_dec,
                    }
                    parity_mismatches.append(row)
                    if (py_dec in allow_set) != (c_dec in allow_set):
                        polarity_mismatches.append(row)
        finally:
            shutil.rmtree(iso_dir, ignore_errors=True)

    fps = list(gate.get("false_positives") or [])
    fns = list(gate.get("false_negatives") or [])
    return {
        "ok": bool(gate.get("ok")) and bool(pre_bin) and len(polarity_mismatches) == 0,
        "replay_gate_ok": bool(gate.get("ok")),
        "benign_tested": int(gate.get("benign_tested", 0)),
        "malicious_tested": int(gate.get("malicious_tested", 0)),
        "native_c_tested": int(gate.get("native_c_tested", 0)),
        "false_positives": fps,
        "false_negatives": fns,
        "false_positive_count": len(fps),
        "false_negative_count": len(fns),
        "native_binary_path": pre_bin,
        "parity_checked": parity_checked,
        "parity_matches": parity_matches,
        "parity_mismatches": parity_mismatches,
        "polarity_mismatches": polarity_mismatches,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _audit_http200_usefulness_selftest() -> dict[str, Any]:
    """Self-test ``classify_fetched_content`` on synthetic false-green & real HTTP-200 pages."""
    cases: list[tuple[str, int, str, bool, str]] = [
        (
            "cloudflare_just_a_moment",
            200,
            "<html><head><title>Just a moment...</title></head>"
            "<body><div id='cf-browser-verification'>Checking if the site connection is secure. "
            "Enable JavaScript and cookies to continue.</div></body></html>",
            False,
            "cloudflare_challenge",
        ),
        (
            "turnstile_captcha",
            200,
            "<html><body><form><div class='cf-turnstile' data-sitekey='0x4AAA'></div>"
            "<script src='https://challenges.cloudflare.com/turnstile/v0/api.js'></script></form></body></html>",
            False,
            "turnstile_captcha",
        ),
        (
            "recaptcha_gate",
            200,
            "<html><body><p>Please verify you are a human to continue.</p>"
            "<div class='g-recaptcha' data-sitekey='abc'></div></body></html>",
            False,
            "recaptcha",
        ),
        (
            "login_wall",
            200,
            "<html><head><title>Sign in</title></head><body><h1>Sign in to continue</h1>"
            "<form><input type='email'><input type='password'></form></body></html>",
            False,
            "login_wall",
        ),
        (
            "empty_js_shell",
            200,
            "<!doctype html><html><head><title>App</title></head><body><div id='root'></div>"
            "<script src='/assets/index.js'></script>"
            "<noscript>You need to enable JavaScript to run this app.</noscript></body></html>",
            False,
            "empty_js_shell",
        ),
        (
            "soft_404",
            200,
            "<html><head><title>404 Not Found</title></head>"
            "<body><h1>Page Not Found</h1><p>The page you requested could not be found on this server.</p></body></html>",
            False,
            "soft_404",
        ),
        (
            "tiny_body",
            200,
            "<html><body><p>OK</p></body></html>",
            False,
            "tiny_body",
        ),
        (
            "real_useful_article",
            200,
            "<html><head><title>OMEGA Research Architecture</title></head><body><article>"
            "<h1>Deterministic Verification Gates</h1>"
            "<p>A baseline audit validates every boundary with unmocked runtime probes, "
            "separating real service health from fallback gateways and detecting blocked "
            "HTTP 200 challenge pages before synthesis runs.</p>"
            "</article></body></html>",
            True,
            "",
        ),
    ]

    results: list[dict[str, Any]] = []
    failures: list[str] = []
    for name, status, body, exp_useful, exp_reason in cases:
        res = classify_fetched_content(status, body)
        passed = (
            res["useful"] is exp_useful
            and res["ok"] is exp_useful
            and (res["block_reason"] == exp_reason if exp_reason else res["block_reason"] == "")
        )
        if not passed:
            failures.append(
                f"{name}: expected(useful={exp_useful}, reason={exp_reason!r}) "
                f"got(useful={res['useful']}, reason={res['block_reason']!r})"
            )
        results.append({"case": name, "passed": passed, **res})

    return {
        "ok": len(failures) == 0,
        "cases_tested": len(cases),
        "failures": failures,
        "results": results,
    }


def _snapshot_files(paths: list[Path]) -> dict[str, tuple[bool, int, int]]:
    snap: dict[str, tuple[bool, int, int]] = {}
    for p in paths:
        if p.is_file():
            st = p.stat()
            snap[str(p)] = (True, int(st.st_size), int(st.st_mtime_ns))
        else:
            snap[str(p)] = (False, 0, 0)
    return snap


def _scan_historical_synthetic_leaks(friction_file: Path, errors_file: Path) -> dict[str, int]:
    friction_leaks = 0
    if friction_file.is_file():
        try:
            for ln in friction_file.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rec = json.loads(ln)
                except ValueError:
                    continue
                conv = str(rec.get("conv") or "")
                if _SYNTHETIC_CONV_RE.match(conv):
                    friction_leaks += 1
        except OSError:
            pass

    errors_leaks = 0
    if errors_file.is_file():
        try:
            for ln in errors_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if _SYNTHETIC_CONV_RE.search(ln):
                    errors_leaks += 1
        except OSError:
            pass

    return {"friction_jsonl": friction_leaks, "errors_jsonl": errors_leaks}


def _audit_fixture_isolation(repo_root: Path) -> dict[str, Any]:
    """Verify test/replay fixtures stay isolated from live ~/.antigem state."""
    t0 = time.perf_counter()
    home = Path.home()
    live_targets = [
        home / ".antigem" / "state" / "friction.jsonl",
        home / ".antigem" / "state" / "errors.jsonl",
        home / ".antigem" / "memory" / "audit_chain.jsonl",
    ]
    before = _snapshot_files(live_targets)
    iso_dir = tempfile.mkdtemp(prefix="omega_fixture_iso_", dir=str(_tmp_root()))
    issues: list[str] = []

    try:
        iso_paths = get_paths(omega_home=iso_dir)
        # 1. Verify synthetic record_friction with isolated paths writes ONLY inside iso_dir
        rec = record_friction(
            "hook_block",
            tool="read_file",
            decision="deny",
            action_class="FIXTURE_ISOLATION_PROBE",
            reason="synthetic fixture isolation check",
            conv_id="test_fixture_isolation",
            paths=iso_paths,
        )
        iso_friction = Path(iso_dir) / "state" / "friction.jsonl"
        iso_written = iso_friction.is_file() and "test_fixture_isolation" in iso_friction.read_text(
            encoding="utf-8", errors="replace"
        )
        if not iso_written:
            issues.append(f"isolated record_friction did not write to {iso_friction}: {rec}")

        # 2. Verify OMEGA_HOME isolation without explicit paths routes into iso_dir (never live home)
        old_omega_home = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = iso_dir
        try:
            env_rec = record_friction(
                "hook_block",
                tool="read_file",
                decision="deny",
                reason="env isolation probe",
                conv_id="txgate_test",
            )
            env_routed_isolated = "txgate_test" in iso_friction.read_text(encoding="utf-8", errors="replace")
        finally:
            if old_omega_home is None:
                os.environ.pop("OMEGA_HOME", None)
            else:
                os.environ["OMEGA_HOME"] = old_omega_home
        if not env_routed_isolated:
            issues.append(f"OMEGA_HOME did not isolate synthetic record_friction: {env_rec}")

        # 3. Verify replay_fixture passes clean and flips RED on tampered expectation
        fx_path = Path(iso_dir) / "replay_probe.jsonl"
        turns = [
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}},
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}},
        ]

        def _handler(turn: dict[str, Any]) -> dict[str, str]:
            d = evaluate_tool_call(turn, caller_ring=R2_WORKSPACE, paths=iso_paths)
            return {"decision": d.decision}

        record_fixture(fx_path, turns, _handler)
        rep_clean = replay_fixture(fx_path, _handler)
        if not rep_clean.get("ok"):
            issues.append(f"clean replay_fixture failed: {rep_clean}")

        # Flip expected output in row 0 to prove replay_fixture detects tampering
        rows = [json.loads(ln) for ln in fx_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        rows[0]["expected"]["decision"] = "deny"
        fx_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        rep_tampered = replay_fixture(fx_path, _handler)
        if rep_tampered.get("ok"):
            issues.append("tampered replay_fixture falsely returned ok=True")
    finally:
        shutil.rmtree(iso_dir, ignore_errors=True)

    after = _snapshot_files(live_targets)
    mutated_live = [p for p in before if before[p] != after[p]]
    if mutated_live:
        issues.append(f"isolated fixture probe mutated live state: {mutated_live}")

    # Check read-only eval_locked manifest if provisioned
    eval_dir = home / ".antigem" / "omega" / "eval_locked"
    eval_locked_status: dict[str, Any] = {"present": eval_dir.is_dir()}
    if eval_dir.is_dir():
        from omega_core.harness_eval import verify_manifest

        vm = verify_manifest(eval_dir)
        eval_locked_status["manifest_ok"] = bool(vm.get("ok"))
        if not vm.get("ok"):
            issues.append(f"eval_locked manifest mismatch: {vm.get('error')}")

    historical_leaks = _scan_historical_synthetic_leaks(
        home / ".antigem" / "state" / "friction.jsonl",
        home / ".antigem" / "state" / "errors.jsonl",
    )

    return {
        "ok": len(issues) == 0,
        "issues": issues,
        "live_state_untouched": len(mutated_live) == 0,
        "mutated_live_files": mutated_live,
        "eval_locked": eval_locked_status,
        "historical_live_leaks": historical_leaks,
        "repo_root": str(repo_root),
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _audit_jury_strict_availability() -> dict[str, Any]:
    """Check whether AsymmetricJury has real LLM backends vs false-green deterministic fallback."""
    t0 = time.perf_counter()
    agy_ok = bool(shutil.which("agy"))
    opencode_ok = bool(shutil.which("opencode"))
    gemini_key_present = bool(_load_gemini_rest_key())
    live_llm_available = agy_ok or opencode_ok or gemini_key_present
    gate_py_present = (Path.home() / "tools" / "non_consensus_gate.py").is_file()

    # Probe AsymmetricJury behavior in an isolated sandbox with offline/unavailable LLM stubs
    # (zero external calls or paid APIs) to test whether fallback falsely reports ok=True.
    iso_dir = tempfile.mkdtemp(prefix="omega_jury_iso_", dir=str(_tmp_root()))
    fallback_mode = ""
    fallback_ok = False
    try:
        iso_paths = get_paths(omega_home=iso_dir)
        fabric = IntelligenceFabric(
            paths=iso_paths,
            invoker=lambda _m, _p, _t=2: {"ok": False, "text": "", "error": "agy_cli_auth_required"},
        )
        jury = AsymmetricJury(paths=iso_paths, fabric=fabric)
        jury._rest_invoker = lambda _p, timeout_s=2: {  # noqa: SLF001 - offline strictness probe
            "ok": False,
            "text": "",
            "error": "gemini_rest_no_key",
            "model": "",
        }
        res = jury.deliberate(
            "strict availability probe",
            positive_evidence="Primary source evidence item.",
            hostile_evidence="Hostile counter-evidence item.",
            allow_opencode_failover=False,
            timeout_s=2,
        )
        fallback_mode = str(res.get("mode") or "")
        fallback_ok = bool(res.get("ok"))
    finally:
        shutil.rmtree(iso_dir, ignore_errors=True)

    false_green_fallback = fallback_mode == "deterministic_evidence_fallback" and fallback_ok
    return {
        "ok": live_llm_available and not false_green_fallback,
        "strict_available": live_llm_available,
        "backends": {
            "agy": agy_ok,
            "opencode": opencode_ok,
            "gemini_rest_key_present": gemini_key_present,
        },
        "non_consensus_gate_present": gate_py_present,
        "fallback_mode": fallback_mode,
        "fallback_returns_ok_true": false_green_fallback,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def audit_false_greens(repo_root: str | None = None) -> dict[str, Any]:
    """Aggregate all 6 Iteration 7 false-green checks into a JSON-serializable report."""
    t0 = time.perf_counter()
    root = Path(repo_root).resolve() if repo_root else REPO_ROOT

    local_services = audit_local_service_honesty()
    http200_selftest = _audit_http200_usefulness_selftest()
    external_binaries = audit_external_binaries()
    fixture_isolation = _audit_fixture_isolation(root)
    jury_strict = _audit_jury_strict_availability()
    native_parity = audit_native_python_parity()

    false_greens: list[str] = []
    warnings: list[str] = []
    missing_external: list[str] = list(external_binaries.get("missing") or [])

    # 1. Local services
    false_greens.extend(local_services.get("false_greens") or [])
    warnings.extend(local_services.get("warnings") or [])

    # 2. HTTP-200 usefulness self-test
    if not http200_selftest["ok"]:
        for fail in http200_selftest["failures"]:
            false_greens.append(f"http200_selftest:{fail}")

    # 3. External binary honesty
    for stub in external_binaries.get("stub_masked") or []:
        false_greens.append(f"external_binary_stub:{stub}")
    for masked_name in external_binaries.get("hydrated_without_binary") or []:
        warnings.append(f"external_binary:{masked_name}_missing_but_hydrated_or_fallback_present")

    # 4. Fixture isolation
    if not fixture_isolation["ok"]:
        for iss in fixture_isolation["issues"]:
            false_greens.append(f"fixture_isolation:{iss}")
    leaks = fixture_isolation.get("historical_live_leaks") or {}
    if leaks.get("friction_jsonl", 0) > 0 or leaks.get("errors_jsonl", 0) > 0:
        warnings.append(
            f"fixture_isolation:historical_live_leaks(friction={leaks.get('friction_jsonl', 0)},"
            f"errors={leaks.get('errors_jsonl', 0)})"
        )

    # 5. Jury strict availability
    if jury_strict.get("fallback_returns_ok_true"):
        false_greens.append("jury:deterministic_evidence_fallback_returns_ok_true")
    if not jury_strict.get("strict_available"):
        warnings.append("jury:no_live_llm_backend_available(agy,opencode,GEMINI_API_KEY)")

    # 6. Native vs Python parity
    if native_parity.get("false_negative_count", 0) > 0:
        false_greens.append(
            f"native_python_parity:false_negatives({native_parity['false_negative_count']})"
        )
    if native_parity.get("polarity_mismatches"):
        false_greens.append(
            f"native_python_parity:polarity_mismatch({len(native_parity['polarity_mismatches'])})"
        )
    elif native_parity.get("parity_mismatches"):
        warnings.append(
            f"native_python_parity:severity_drift({len(native_parity['parity_mismatches'])})"
        )
    if native_parity.get("false_positive_count", 0) > 0:
        warnings.append(
            f"native_python_parity:benign_replay_false_positives({native_parity['false_positive_count']})"
        )
    if not native_parity.get("native_binary_path"):
        warnings.append("native_python_parity:omega-pre-tool_missing")

    checks = {
        "local_services": local_services,
        "http200_usefulness_selftest": http200_selftest,
        "external_binaries": external_binaries,
        "fixture_isolation": fixture_isolation,
        "jury_strict_availability": jury_strict,
        "native_python_parity": native_parity,
    }
    checks_passed = sum(1 for c in checks.values() if c.get("ok"))

    return {
        "ok": len(false_greens) == 0,
        "repo_root": str(root),
        "false_greens": false_greens,
        "warnings": warnings,
        "missing_external": missing_external,
        "checks": checks,
        "summary": {
            "checks_total": len(checks),
            "checks_passed": checks_passed,
            "false_green_count": len(false_greens),
            "warning_count": len(warnings),
            "missing_external_count": len(missing_external),
        },
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omega_core.baseline_audit",
        description="OMEGA APEX Iteration 7 false-green audit and baseline verification",
    )
    parser.add_argument("--repo-root", default=None, help="Override repository root")
    parser.add_argument(
        "--warn-only",
        action="store_true",
        help="Always exit 0 even when false greens are detected",
    )
    args = parser.parse_args(argv)
    report = audit_false_greens(repo_root=args.repo_root)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.warn_only:
        return 0
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
