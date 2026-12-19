"""Fast JSON helpers backed by orjson (when installed) with pure-stdlib fallback."""
from __future__ import annotations

import json as _stdlib_json
from typing import Any

try:
    import orjson as _orjson  # type: ignore

    HAS_ORJSON = True
except Exception:
    _orjson = None  # type: ignore
    HAS_ORJSON = False


def loads(data: str | bytes | bytearray) -> Any:
    if _orjson is not None:
        return _orjson.loads(data)
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8")
    return _stdlib_json.loads(data)


def dumps(
    obj: Any,
    *,
    indent: int | None = None,
    sort_keys: bool = False,
    ensure_ascii: bool = False,
    default: Any = None,
) -> str:
    if _orjson is not None and not ensure_ascii:
        opts = 0
        if indent:
            opts |= _orjson.OPT_INDENT_2
        if sort_keys:
            opts |= _orjson.OPT_SORT_KEYS
        try:
            return _orjson.dumps(obj, option=opts, default=default).decode("utf-8")
        except TypeError:
            pass
    return _stdlib_json.dumps(
        obj,
        indent=indent,
        sort_keys=sort_keys,
        ensure_ascii=ensure_ascii,
        default=default,
    )
