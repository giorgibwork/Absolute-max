"""Thread-local persistent HTTP keep-alive session pool (curl_cffi chrome131).

Reuses TCP + TLS connections across repeated API and LLM calls instead of paying
a fresh handshake on every request. Returns None cleanly if curl_cffi is absent.
"""
from __future__ import annotations

import threading
from typing import Any

from .errors import swallow as _omega_swallow

_TLS = threading.local()
_CURL_BROKEN = False


def get_session() -> Any | None:
    """Return a thread-local warm curl_cffi.requests.Session, or None if unavailable."""
    global _CURL_BROKEN
    if _CURL_BROKEN:
        return None
    sess = getattr(_TLS, "curl_session", None)
    if sess is not None:
        return sess
    try:
        from curl_cffi import requests as _cr  # type: ignore

        sess = _cr.Session(impersonate="chrome131")
        _TLS.curl_session = sess
        return sess
    except ImportError as _exc:
        _CURL_BROKEN = True
        _omega_swallow("http_pool_session", _exc, hot=True)
        return None
    except Exception as _exc:
        _omega_swallow("http_pool_session", _exc, hot=True)
        return None
