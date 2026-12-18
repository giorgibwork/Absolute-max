#!/usr/bin/env python3
"""_io_safety — permanent root-cause I/O safety layer for Exocortex.

Stdlib-only. One safe door for every Exocortex file operation:
corrupt/wrong-type JSON never crashes callers (a deep copy of the
caller's default is returned instead), writes are atomic
(tempfile + flush/fsync + os.replace), user-controlled slugs and
child paths can never escape their base directory, and advisory
flocks degrade to a mirror lock under tempfile on Android /sdcard
FUSE filesystems (where flock raises ENOSYS/EOPNOTSUPP/EINVAL).
"""
from __future__ import annotations

import logging
import contextlib
import copy
import errno
import hashlib
import importlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading

_OMEGA_LOG = logging.getLogger(__name__)

try:
    import fcntl
except ImportError:  # non-POSIX platforms: flock is unavailable, RLock still guards
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "atomic_json_save",
    "atomic_text_save",
    "fuse_mirror_path",
    "fuse_safe_lock",
    "load_sibling_safe",
    "safe_child_path",
    "safe_json_load",
    "safe_slug",
]

_FUSE_FLOCK_ERRNOS = frozenset(
    errno_n
    for errno_n in (
        getattr(errno, "ENOSYS", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EINVAL", None),
    )
    if errno_n is not None
)

_SLUG_ALLOWED_RE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_json_load(path, default, expected_type=None):
    """Load JSON from *path*, returning a deep copy of *default* on any failure.

    Never raises for JSONDecodeError/ValueError/OSError/TypeError, a
    missing file, or a wrong-type payload. When *expected_type* is
    omitted, the type is inferred from *default* for list/dict
    defaults (the common queue/config shapes); pass an explicit
    tuple such as (list, dict) for polymorphic files.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, ValueError, OSError, TypeError):
        return copy.deepcopy(default)
    expected = expected_type
    if expected is None and isinstance(default, (list, dict)):
        expected = type(default)
    if expected is not None and not isinstance(data, expected):
        return copy.deepcopy(default)
    return data


def _atomic_write(path, write_fn) -> None:
    path_str = os.fspath(path)
    dirname = os.path.dirname(os.path.abspath(path_str))
    os.makedirs(dirname, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dirname, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            write_fn(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path_str)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def atomic_text_save(path, text) -> None:
    """Atomically write *text* to *path* (tempfile in the same dir + fsync + replace)."""
    _atomic_write(path, lambda f: f.write(str(text)))


def atomic_json_save(path, obj) -> None:
    """Atomically write *obj* as JSON to *path* (tempfile in the same dir + fsync + replace)."""

    def _write(f) -> None:
        json.dump(obj, f, indent=2, ensure_ascii=False, sort_keys=True)
        f.write("\n")

    _atomic_write(path, _write)


def safe_slug(raw, fallback="item"):
    """Return a traversal-safe slug: keep only [A-Za-z0-9._-], strip '-.' edges.

    Empty results and the traversal tokens '.', '..' fall back to
    *fallback* (itself sanitized; ultimately 'item' if that is empty).
    """
    text = _SLUG_ALLOWED_RE.sub("", "" if raw is None else str(raw)).strip("-.")
    if text in ("", ".", ".."):
        fb = _SLUG_ALLOWED_RE.sub("", "" if fallback is None else str(fallback)).strip("-.")
        return fb if fb not in ("", ".", "..") else "item"
    return text


def safe_child_path(base_dir, *parts):
    """Join *parts* under *base_dir*, raising ValueError if the result escapes it.

    The check runs on realpaths, so '..', absolute parts and symlink
    escapes are all caught. The target must be a strict descendant
    of *base_dir* (equal to base_dir itself is rejected).
    """
    base = os.path.realpath(os.fspath(base_dir))
    joined = os.path.join(base, *[os.fspath(p) for p in parts]) if parts else base
    target = os.path.realpath(joined)
    prefix = base if base.endswith(os.sep) else base + os.sep
    if not target.startswith(prefix):
        raise ValueError(f"path escapes base directory: {target!r} is not under {base!r}")
    return target


_RLOCKS: dict[str, threading.RLock] = {}
_RLOCKS_GUARD = threading.Lock()
_LOCK_THREAD_STATE = threading.local()


def _rlock_for(key: str) -> threading.RLock:
    with _RLOCKS_GUARD:
        existing = _RLOCKS.get(key)
        if existing is None:
            existing = threading.RLock()
            _RLOCKS[key] = existing
        return existing


def _held_lock_keys() -> set:
    held = getattr(_LOCK_THREAD_STATE, "held", None)
    if held is None:
        held = set()
        _LOCK_THREAD_STATE.held = held
    return held


def fuse_mirror_path(lock_path) -> str:
    """Mirror lock path under tempfile for FUSE filesystems that reject flock."""
    digest = hashlib.sha256(os.path.abspath(os.fspath(lock_path)).encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), "omega_locks", f"{digest}.lock")


@contextlib.contextmanager
def _flock_held(lock_path):
    """Hold an exclusive flock on lock_path, mirroring to tempfile on FUSE errors."""
    if fcntl is None:
        yield lock_path
        return
    with contextlib.ExitStack() as stack:
        primary = None
        try:
            primary = stack.enter_context(open(lock_path, "a+", encoding="utf-8"))
        except OSError as exc:
            if exc.errno not in _FUSE_FLOCK_ERRNOS:
                raise
        locked_file = None
        if primary is not None:
            try:
                fcntl.flock(primary.fileno(), fcntl.LOCK_EX)
                locked_file = primary
            except OSError as exc:
                if exc.errno not in _FUSE_FLOCK_ERRNOS:
                    raise
        if locked_file is not None:
            try:
                yield lock_path
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(locked_file.fileno(), fcntl.LOCK_UN)
            return
        mirror = fuse_mirror_path(lock_path)
        os.makedirs(os.path.dirname(mirror), exist_ok=True)
        mirror_file = stack.enter_context(open(mirror, "a+", encoding="utf-8"))
        mirror_locked = False
        try:
            fcntl.flock(mirror_file.fileno(), fcntl.LOCK_EX)
            mirror_locked = True
        except OSError as exc:
            if exc.errno not in _FUSE_FLOCK_ERRNOS:
                raise
            # Both filesystems reject flock (e.g. mocked ENOSYS): the
            # per-path RLock still serializes this process; run unlocked
            # rather than crash on /sdcard FUSE.
        try:
            yield mirror
        finally:
            if mirror_locked:
                with contextlib.suppress(OSError):
                    fcntl.flock(mirror_file.fileno(), fcntl.LOCK_UN)


def fuse_safe_lock(lock_path, fn):
    """Run fn() under a per-path threading.RLock plus an exclusive flock.

    On Android /sdcard FUSE, flock raises ENOSYS/EOPNOTSUPP/EINVAL;
    those errors transparently mirror the lock to
    tempfile.gettempdir()/omega_locks/<sha256[:16]>.lock. Re-entrant
    calls on the same path from the same thread run fn() directly.
    """
    lock_path_str = os.fspath(lock_path)
    key = os.path.abspath(lock_path_str)
    held = _held_lock_keys()
    if key in held:
        return fn()
    rlock = _rlock_for(key)
    with rlock:
        dirname = os.path.dirname(key)
        if dirname:
            os.makedirs(dirname, exist_ok=True)
        held.add(key)
        try:
            with _flock_held(lock_path_str):
                return fn()
        finally:
            held.discard(key)


def load_sibling_safe(base_file, mod_name):
    """Load a sibling module by name, as script or as package; None on any failure.

    Tries, in order: the plain module name, ``exocortex.<name>``, then
    (after putting the sibling directory on sys.path) the file itself
    via importlib.util.spec_from_file_location. Every ImportError or
    other Exception is caught cleanly and yields None.
    """
    name = str(mod_name or "").strip()
    if not name:
        return None
    tail = name.rsplit(".", 1)[-1] if name.startswith("exocortex.") else name
    candidates = []
    for cand in (name, f"exocortex.{tail}", tail):
        if cand and cand not in candidates:
            candidates.append(cand)
    for cand in candidates:
        try:
            return importlib.import_module(cand)
        except Exception:
            continue
    sibling_dir = ""
    if base_file:
        try:
            sibling_dir = os.path.dirname(os.path.abspath(os.fspath(base_file)))
        except (TypeError, ValueError, OSError):
            sibling_dir = ""
    if sibling_dir and sibling_dir not in sys.path:
        sys.path.insert(0, sibling_dir)
        try:
            return importlib.import_module(tail)
        except Exception as _exc:
            _OMEGA_LOG.debug("suppressed %s at _io_safety.py:274: %s", type(_exc).__name__, _exc)
    if sibling_dir:
        sibling_file = os.path.join(sibling_dir, f"{tail}.py")
        if os.path.isfile(sibling_file):
            try:
                spec = importlib.util.spec_from_file_location(tail, sibling_file)
                if spec is None or spec.loader is None:
                    return None
                module = importlib.util.module_from_spec(spec)
                sys.modules[tail] = module
                try:
                    spec.loader.exec_module(module)
                except Exception:
                    sys.modules.pop(tail, None)
                    return None
                return module
            except Exception:
                return None
    return None
