#!/usr/bin/env python3
"""Warm Resident Unix-Domain Socket Daemon (`omegactld`, OMEGA APEX v9.5).

Eliminates Python's ~25-100ms cold-start tax on Android by keeping all OMEGA modules,
compiled regexes, and SQLite PRAGMA-tuned paths hot in RAM (~18 MB RSS), serving the
compiled ARM64 C `omega-fast` client over a strictly user-owned (`0600`) Unix-domain
socket in ~2-5ms end-to-end!

Features:
- Single-instance flock lock + PID file (`~/.antigem/state/omegactld.pid`).
- Automatic source-code hot-reload: monitors newest mtime across `omega_core/` &
  `adapters/antigem/`; if any `.py` file changes, exits cleanly after current request
  so the next `omega-fast` call auto-respawns with fresh code (ZERO stale daemon bugs!).
- Strict `OMEGA_HOME` isolation per request (safe for sandboxes & unit tests).
- Thread-pool concurrency (`max_workers=6`) + 4-byte big-endian length-prefixed framing.
"""
from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any

_REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
from omega_core import fast_json
from omega_core import (
    R2_WORKSPACE,
    VERSION,
    OmegaPaths,
    get_paths,
)
from omega_core.errors import swallow as _omega_swallow
import contextlib

MAX_FRAME = 4 * 1024 * 1024

def _load_stop_mod():
    global _stop_mod
    if "_stop_mod" not in globals():
        stop_path = os.path.join(_REPO, "adapters", "antigem", "stop_verify.py")
        spec = importlib.util.spec_from_file_location("omega_stop_verify", stop_path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules["omega_stop_verify"] = module
        spec.loader.exec_module(module)
        globals()["_stop_mod"] = module
    return globals()["_stop_mod"]


def _load_pre_tool_mod():
    global _pre_tool_mod
    if "_pre_tool_mod" not in globals():
        pre_path = os.path.join(_REPO, "adapters", "antigem", "pre_tool_guard.py")
        spec = importlib.util.spec_from_file_location("omega_pre_tool_guard", pre_path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules["omega_pre_tool_guard"] = module
        spec.loader.exec_module(module)
        globals()["_pre_tool_mod"] = module
    return globals()["_pre_tool_mod"]


def _load_post_tool_mod():
    global _post_tool_mod
    if "_post_tool_mod" not in globals():
        post_path = os.path.join(_REPO, "adapters", "antigem", "post_tool_audit.py")
        spec = importlib.util.spec_from_file_location("omega_post_tool_audit", post_path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules["omega_post_tool_audit"] = module
        spec.loader.exec_module(module)
        globals()["_post_tool_mod"] = module
    return globals()["_post_tool_mod"]


# PostToolUse compiled regexes (identical to adapters/antigem/post_tool_audit.py)
_WEB_RX = re.compile(
    r"\b(?:web_gather\.py|deep_crawl\.py|search_web|read_url_content|omega\s+(?:crawl|research|feed|expert\b[^\n]*--acquire)|curl|browser_)",
    re.IGNORECASE,
)
_LOCAL_ONLY_RX = re.compile(r"--(?:query-only|offline|fast)\b", re.IGNORECASE)
_TEST_EXEC_RX = re.compile(r"(?:^|[;&|]\s*|/)(?:python3?\s+-m\s+(?:unittest|pytest)|pytest\b|omega['\"]?\s+(?:suite|preflight)\b)", re.IGNORECASE)
_NON_TEST_PREFIX_RX = re.compile(r"^\s*(?:echo|printf|grep|rg|cat|head|tail|sed|awk)\b", re.IGNORECASE)
_WRITE_TOOL_NAMES = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
_CODE_EXTS = (".py", ".sh", ".js", ".ts", ".c", ".h")
_MAX_AUDIT_LINES = 500


def default_socket_path() -> str:
    return os.environ.get("OMEGA_SOCK") or os.path.expanduser("~/.antigem/state/omegactld.sock")


def default_pid_path() -> str:
    return os.path.expanduser("~/.antigem/state/omegactld.pid")


def _source_fingerprint() -> dict[str, tuple[int, int]]:
    """Per-file (mtime_ns, size) fingerprint: detects restores with preserved/older mtime."""
    out: dict[str, tuple[int, int]] = {}
    for sub in ("omega_core", os.path.join("adapters", "antigem")):
        d = os.path.join(_REPO, sub)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if fn.endswith(".py"):
                fp = os.path.join(d, fn)
                try:
                    st = os.stat(fp)
                    out[fp] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
    return out


def _last_audit_hash(audit_path: str) -> str:
    if not os.path.exists(audit_path):
        return "0" * 64
    try:
        with open(audit_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 4096))
            for ln in reversed(f.read().decode("utf-8", "replace").splitlines()):
                if ln.strip():
                    return fast_json.loads(ln).get("hash", "0" * 64)
    except Exception as _exc:
        _omega_swallow("daemon", _exc, hot=True)
    return "0" * 64


def _v20_spill_large_output(tool_name: str, payload: dict[str, Any]) -> None:
    """V20_VFS_SPILL: Save >4KB tool outputs to ~/.antigem/vfs so live chat stays cache-clean."""
    try:
        out = str(payload.get("output") or payload.get("tool_output") or payload.get("stdout") or "")
        if len(out) <= 4096:
            return
        vfs = Path.home() / ".antigem" / "vfs"
        vfs.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256(out.encode("utf-8", errors="ignore")).hexdigest()[:12]
        (vfs / f"spill_{tool_name}_{h}.txt").write_text(out, encoding="utf-8", errors="ignore")
    except Exception as _exc:
        _omega_swallow("daemon_vfs_spill", _exc, hot=True)


def _handle_post_tool(payload: dict[str, Any], paths: OmegaPaths) -> dict[str, Any]:
    return _load_post_tool_mod().process_post_tool_payload(payload, paths=paths)

def handle_hook(event: str, raw_stdin: str, paths: OmegaPaths, caller_ring_raw: str | None) -> tuple[int, str]:
    if event == "pre_tool":
        return _load_pre_tool_mod().evaluate_pre_tool_raw(raw_stdin, caller_ring_raw=caller_ring_raw, paths=paths)

    try:
        payload = fast_json.loads(raw_stdin) if raw_stdin.strip() else {}
    except Exception:
        payload = {}

    if event == "session_start":
        from omega_core.memory import KnowledgeFabric

        cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
        kf = KnowledgeFabric(paths)
        compiled = kf.compile_context(task_family="global", mission_id=None, caller_ring=R2_WORKSPACE, budget_chars=4000, telegraphic=True, conv_id=cid)
        ctx = compiled["context"].strip()
        if not ctx:
            return 0, "{}\n"
        return 0, fast_json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": ctx}}]}, ensure_ascii=False) + "\n"

    if event == "pre_invocation":
        from omega_core.router import route_invocation

        out = route_invocation(payload, paths=paths)
        return 0, fast_json.dumps(out, ensure_ascii=False) + "\n"

    if event == "post_tool":
        out = _handle_post_tool(payload, paths)
        return 0, fast_json.dumps(out, ensure_ascii=False) + "\n"

    if event == "stop":
        out = _load_stop_mod().evaluate_stop(payload, paths=paths)
        return 0, fast_json.dumps(out, ensure_ascii=False) + "\n"

    return 1, fast_json.dumps({"error": f"unknown_hook:{event}"}) + "\n"


def handle_cli(argv: list[str], paths: OmegaPaths, cwd: str | None = None) -> tuple[int, str]:
    """Execute CLI subcommands in-process via omega_core.cli (single source of truth)."""
    import contextlib
    import io
    from omega_core.cli import main as _cli_main

    if not argv:
        return 1, "omega requires a subcommand\n"
    buf = io.StringIO()
    old_cwd = os.getcwd()
    try:
        if cwd and os.path.isdir(cwd):
            os.chdir(cwd)
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            _cli_main(argv)
        return 0, buf.getvalue()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        return code, buf.getvalue()
    except Exception as exc:
        return 1, f"{buf.getvalue()}omega daemon error: {type(exc).__name__}: {exc}\n"
    finally:
        if cwd and os.path.isdir(old_cwd):
            os.chdir(old_cwd)

def _recv_exact(conn: socket.socket, n: int) -> bytes | None:
    chunks = bytearray()
    while len(chunks) < n:
        part = conn.recv(n - len(chunks))
        if not part:
            return None
        chunks.extend(part)
    return bytes(chunks)


def serve(sock_path: str | None = None) -> None:
    sp = sock_path or default_socket_path()
    if os.path.dirname(sp):
        os.makedirs(os.path.dirname(sp), exist_ok=True)
    pid_path = (sp + ".pid") if sock_path else default_pid_path()
    if os.path.dirname(pid_path):
        os.makedirs(os.path.dirname(pid_path), exist_ok=True)
    lock_fd = open(pid_path + ".lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fd.close()
        return

    with open(pid_path, "w", encoding="utf-8") as pf:
        pf.write(str(os.getpid()))

    if os.path.exists(sp):
        # Never unlink a live daemon's socket (e.g. pid lock was deleted externally).
        stale = True
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.3)
            probe.connect(sp)
            stale = False
        except OSError:
            pass
        finally:
            probe.close()
        if stale:
            with contextlib.suppress(OSError):
                os.unlink(sp)

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sp)
    os.chmod(sp, 0o600)
    srv.listen(32)
    srv.settimeout(1.5)

    boot_fp = _source_fingerprint()
    stop_event = threading.Event()
    slots = threading.Semaphore(6)

    def _watchdog_loop() -> None:
        """DeepSeek Super-Agent periodic watchdog (obeys off/observe/auto policy)."""
        from omega_core.bg_supervisor import watchdog_check
        from omega_core.superagent_policy import evaluate_trigger

        while not stop_event.wait(60.0):
            try:
                dec = evaluate_trigger("watchdog_recover", source="inferred", summary="periodic_bg_check")
                if dec.get("decision") == "deny":
                    continue
                auto_rec = dec.get("decision") == "execute"
                watchdog_check(stall_sec=180.0, auto_recover=auto_rec)
            except Exception as _exc:
                _omega_swallow("daemon_watchdog", _exc, hot=True)

    threading.Thread(target=_watchdog_loop, daemon=True, name="omega-watchdog").start()
  # bounds queued fds so EMFILE cannot kill the daemon

    def _sig_handler(*_a):
        stop_event.set()
        try:
            srv.close()  # unblock accept() immediately instead of waiting up to 1.5s
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)

    signal.signal(signal.SIGTERM, _sig_handler)
    signal.signal(signal.SIGINT, _sig_handler)

    def _reply(conn: socket.socket, rc: int, out: str) -> None:
        try:
            body = f"{rc}\n{out}".encode()
            conn.sendall(struct.pack("!I", len(body)) + body)
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)

    def _serve_client(conn: socket.socket) -> None:
        try:
            conn.settimeout(4.0)
            hdr = _recv_exact(conn, 4)
            if not hdr:
                return
            (length,) = struct.unpack("!I", hdr)
            if length == 0 or length > MAX_FRAME:
                _reply(conn, 1, fast_json.dumps({"error": "bad_frame_length"}) + "\n")
                return
            raw = _recv_exact(conn, length)
            if not raw:
                return
            req = fast_json.loads(raw.decode("utf-8", errors="replace"))
            op = str(req.get("op") or "")
            paths = get_paths(omega_home=req.get("omega_home") or None)
            if op == "hook":
                rc, out = handle_hook(str(req.get("event") or ""), str(req.get("stdin") or ""), paths, req.get("caller_ring"))
            elif op == "cli":
                cwd = str(req.get("cwd") or "") or None
                rc, out = handle_cli(list(req.get("argv") or []), paths, cwd=cwd)
            elif op == "ping":
                rc, out = 0, fast_json.dumps({"ok": True, "pid": os.getpid(), "version": VERSION}) + "\n"
            else:
                rc, out = 1, fast_json.dumps({"error": f"unknown_op:{op}"}) + "\n"
            _reply(conn, rc, out)
        except Exception as e:
            # Always send a framed error: silent zero-byte replies force the C client
            # into a 4s stall + cold fallback + spurious daemon spawn.
            _reply(conn, 1, fast_json.dumps({"error": f"{type(e).__name__}: {e}"}) + "\n")
        finally:
            try:
                conn.close()
            except Exception as _exc:
                _omega_swallow("daemon", _exc, hot=True)
            slots.release()

    import concurrent.futures

    hook_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="omega-hook")
    cli_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="omega-cli")
    _lat_lock = threading.Lock()
    _op_latencies: dict[str, list[float]] = {}

    def _dispatch_conn(c: socket.socket) -> None:
        t0 = time.perf_counter()
        try:
            c.settimeout(1.5)
            hdr = _recv_exact(c, 4)
            if not hdr:
                slots.release()
                c.close()
                return
            (length,) = struct.unpack(">I", hdr)
            if length == 0 or length > 4 * 1024 * 1024:
                _reply(c, 1, fast_json.dumps({"error": "invalid_request_size"}) + "\n")
                slots.release()
                c.close()
                return
            raw = _recv_exact(c, length)
            if not raw:
                slots.release()
                c.close()
                return
            req = fast_json.loads(raw.decode("utf-8", errors="replace"))
            op = str(req.get("op", ""))
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)
            try:
                _reply(c, 1, fast_json.dumps({"error": f"{type(_exc).__name__}: {_exc}"}) + "\n")
                c.close()
            except Exception as _exc2:
                _omega_swallow("daemon", _exc2, hot=True)
            slots.release()
            return

        def _run_req() -> None:
            try:
                oh = req.get("omega_home") or None
                paths = get_paths(oh)
                if op == "hook":
                    rc, out = handle_hook(str(req.get("event") or ""), str(req.get("stdin") or ""), paths, req.get("caller_ring"))
                elif op == "cli":
                    argv = req.get("argv") or []
                    if argv == ["status"]:
                        rc, out = handle_cli(argv, paths, cwd=req.get("cwd") or None)
                        try:
                            d = fast_json.loads(out)
                            with _lat_lock:
                                d["daemon_op_p50_ms"] = {
                                    k: round(sorted(v)[len(v) // 2], 2) for k, v in _op_latencies.items() if v
                                }
                            out = fast_json.dumps(d, indent=2, ensure_ascii=False) + "\n"
                        except Exception as _exc:
                            _omega_swallow("daemon", _exc, hot=True)
                    else:
                        rc, out = handle_cli(argv, paths, cwd=req.get("cwd") or None)
                elif op == "ping":
                    rc, out = 0, fast_json.dumps({"ok": True, "pid": os.getpid(), "version": VERSION}) + "\n"
                else:
                    rc, out = 1, fast_json.dumps({"error": f"unknown_op:{op}"}) + "\n"
                _reply(c, rc, out)
                dt = (time.perf_counter() - t0) * 1000.0
                key = f"{op}:{req.get('event') or (req.get('argv') or [''])[0]}"
                with _lat_lock:
                    buf = _op_latencies.setdefault(key, [])
                    buf.append(dt)
                    if len(buf) > 64:
                        del buf[:-64]
            except Exception as _exc:
                _omega_swallow("daemon", _exc, hot=True)
                try:
                    _reply(c, 1, fast_json.dumps({"error": f"{type(_exc).__name__}: {_exc}"}) + "\n")
                except Exception as _exc2:
                    _omega_swallow("daemon", _exc2, hot=True)
            finally:
                try:
                    c.close()
                except Exception as _exc:
                    _omega_swallow("daemon", _exc, hot=True)
                slots.release()

        target_pool = hook_pool if op in ("hook", "ping") else cli_pool
        target_pool.submit(_run_req)

    last_mtime_check = time.monotonic()
    try:
        while not stop_event.is_set():
            # Traffic-independent hot-reload check: run at top of loop so a steady
            # request stream cannot starve it (socket.timeout never fires under load).
            now = time.monotonic()
            if now - last_mtime_check >= 2.0:
                last_mtime_check = now
                if _source_fingerprint() != boot_fp:
                    # Clean hot-reload exit so next omega-fast auto-spawns updated code!
                    break
            if not slots.acquire(timeout=0.5):
                continue
            try:
                c, _ = srv.accept()
                _dispatch_conn(c)
            except TimeoutError:
                slots.release()
                continue
            except OSError:
                slots.release()
                if stop_event.is_set():
                    break
                # EMFILE/ENFILE: shed load, do NOT kill the daemon permanently.
                continue
    finally:
        # Close + unlink before waiting so clients never see a dead accept loop.
        try:
            srv.close()
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)
        if os.path.exists(sp):
            with contextlib.suppress(OSError):
                os.unlink(sp)
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            lock_fd.close()
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)
        hook_pool.shutdown(wait=True, cancel_futures=False)
        cli_pool.shutdown(wait=True, cancel_futures=False)



def _run_ps(args: list[str]) -> str:
    """Best-effort ps invocation with a hard timeout; returns stdout text or ''."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=3)
        return r.stdout or ""
    except Exception as _exc:
        _omega_swallow("daemon_ps", _exc, hot=True)
        return ""


def is_foreground_gaming(ps_text: str | None = None) -> bool:
    """Return True when a foreground game package (Roblox) is in the process table."""
    if ps_text is None:
        text = _run_ps(["ps", "-A", "-o", "ARGS"])
        if "com.roblox.client" not in text:
            text = _run_ps(["ps", "-eo", "args"])
        return "com.roblox.client" in text
    return "com.roblox.client" in str(ps_text)


def _parse_ps_rows(ps_text: str) -> list[tuple[int, int, str]]:
    rows: list[tuple[int, int, str]] = []
    for line in (ps_text or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            rss = int(parts[1])
        except ValueError:
            continue
        rows.append((pid, rss, parts[2]))
    return rows


def reap_runtime_bloat(
    *,
    dry_run: bool = False,
    ps_output: str | None = None,
    max_zygotes: int = 1,
) -> dict[str, Any]:
    """SIGTERM excess Chromium zygotes and duplicate dbus-daemon sessions.

    Injected ``ps_output`` or ``dry_run=True`` performs a pure audit: no signals
    are sent. Own PID and parent PID are always protected.
    """
    text = ps_output if ps_output is not None else _run_ps(["ps", "-eo", "pid,rss,args"])
    rows = _parse_ps_rows(text)
    protected = {os.getpid(), os.getppid()}
    try:
        max_keep = max(0, int(max_zygotes))
    except (TypeError, ValueError):
        max_keep = 1

    zygotes = [
        (pid, rss) for pid, rss, args in rows
        if "--type=zygote" in args.lower()
        and ("chrom" in args.lower())
        and pid not in protected
    ]
    zygotes.sort(key=lambda pr: pr[0], reverse=True)
    target_zygotes = zygotes[max_keep:]

    dbus = [
        (pid, rss) for pid, rss, args in rows
        if "dbus-daemon" in args.lower()
        and ("--session" in args or "--fork" in args)
        and pid not in protected
    ]
    dbus.sort(key=lambda pr: pr[0])
    target_dbus = dbus[1:]

    targets = target_zygotes + target_dbus
    reaped: list[int] = []
    freed_kb = 0
    live_signal = (not dry_run) and (ps_output is None)
    for pid, rss in targets:
        freed_kb += max(0, int(rss))
        if live_signal:
            try:
                os.kill(pid, signal.SIGTERM)
                reaped.append(pid)
            except ProcessLookupError:
                pass
            except OSError as _exc:
                _omega_swallow("daemon_reap", _exc, hot=True)
        else:
            reaped.append(pid)

    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "reaped_pids": reaped,
        "freed_rss_mb": round(freed_kb / 1024.0, 2),
        "gaming_active": is_foreground_gaming(text),
    }

def daemon_status() -> dict[str, Any]:
    sp = default_socket_path()
    pid_path = default_pid_path()
    pid = 0
    if os.path.isfile(pid_path):
        try:
            with open(pid_path, encoding="utf-8") as pf:
                pid = int(pf.read().strip())
        except Exception:
            pid = 0
    alive = False
    if os.path.exists(sp):
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            c.settimeout(1.0)
            c.connect(sp)
            payload = b'{"op":"ping"}'
            c.sendall(struct.pack("!I", len(payload)) + payload)
            hdr = _recv_exact(c, 4)
            if hdr:
                (n,) = struct.unpack("!I", hdr)
                resp = _recv_exact(c, n)
                if resp and (b'"ok":true' in resp or b'"ok": true' in resp):
                    alive = True
        except Exception:
            alive = False
        finally:
            c.close()
    return {"running": alive, "pid": pid if alive else 0, "socket": sp}


def stop_daemon() -> dict[str, Any]:
    st = daemon_status()
    if st["running"] and st["pid"] > 0:
        with contextlib.suppress(OSError):
            os.kill(st["pid"], signal.SIGTERM)
        # Poll until the socket is actually gone (fast now that SIGTERM closes srv).
        for _ in range(40):
            time.sleep(0.05)
            st = daemon_status()
            if not st["running"]:
                break
    return st


def _daemon_child_env() -> dict[str, str]:
    """Scrub per-request OMEGA_* context so an autostarted daemon cannot inherit caller isolation."""
    env = dict(os.environ)
    for k in ("OMEGA_HOME", "OMEGA_CALLER_RING", "OMEGA_NO_DAEMON"):
        env.pop(k, None)
    return env


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "serve":
        serve()
    elif action == "stop":
        print(fast_json.dumps(stop_daemon(), indent=2))
    elif action == "status":
        print(fast_json.dumps(daemon_status(), indent=2))
    elif action == "start":
        import subprocess
        st = daemon_status()
        if not st["running"]:
            subprocess.Popen(
                ["python3", "-S", os.path.realpath(__file__), "serve"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=_daemon_child_env(),
            )
            for _ in range(30):
                time.sleep(0.05)
                st = daemon_status()
                if st["running"]:
                    break
        print(fast_json.dumps(st, indent=2))
    elif action == "reap":
        dry = "--dry-run" in sys.argv[2:]
        print(fast_json.dumps(reap_runtime_bloat(dry_run=dry), indent=2))
    elif action == "restart":
        stop_daemon()
        import subprocess
        subprocess.Popen(
            ["python3", "-S", os.path.realpath(__file__), "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=_daemon_child_env(),
        )
        st = {"running": False}
        for _ in range(30):
            time.sleep(0.05)
            st = daemon_status()
            if st["running"]:
                break
        print(fast_json.dumps(st, indent=2))


if __name__ == "__main__":
    main()
