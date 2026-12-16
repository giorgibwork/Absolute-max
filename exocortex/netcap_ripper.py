#!/usr/bin/env python3
"""netcap_ripper — turn captured traffic into scrapers + Apify actors (Wave 2).

Stdlib-only. HARD INVARIANT: secret header values (Authorization, Cookie,
X-Api-Key, ...) are redacted to ${ENV_VAR} placeholders in analysis output
and are NEVER written into generated scraper/actor code.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _io_safety  # noqa: E402

STATIC_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".css", ".js",
    ".woff", ".woff2", ".ttf", ".mp4", ".m3u8", ".ts",
}
TRACKER_HOSTS = {
    "google-analytics", "doubleclick", "facebook.com/tr", "amplitude",
    "mixpanel", "sentry.io", "datadog", "crashlytics", "firebase",
    "appsflyer", "adjust.com", "segment.io",
}
SECRET_HEADERS = {
    "authorization", "cookie", "x-api-key", "x-auth-token", "x-csrf-token",
    "proxy-authorization", "set-cookie", "x-access-token", "x-session-token",
    "x-secret", "x-password",
}

_SECRET_HEADER_SUFFIXES = ("token", "secret", "apikey", "password", "passwd", "authorization", "cookie")
_SECRET_HEADERS_NORM = frozenset(s.lower().replace("_", "").replace("-", "") for s in SECRET_HEADERS)


def _is_secret_header_key(key) -> bool:
    norm = str(key or "").lower().replace("_", "").replace("-", "")
    return norm in _SECRET_HEADERS_NORM or norm.endswith(_SECRET_HEADER_SUFFIXES)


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


def ripper_dir() -> str:
    return os.path.join(singularity_root(), "ripper")


def blueprints_path() -> str:
    return os.path.join(ripper_dir(), "blueprints.json")


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _atomic_write_text(path: str, text: str) -> None:
    _io_safety.atomic_text_save(path, text)


def _atomic_write_json(path: str, data) -> None:
    _io_safety.atomic_json_save(path, data)


def _read_json(path: str, default, expected_type=None):
    return _io_safety.safe_json_load(path, default, expected_type)


def _load_blueprints() -> list:
    data = _read_json(blueprints_path(), [], expected_type=(list, dict))
    if isinstance(data, dict):
        data = data.get("blueprints") or []
    return [b for b in data if isinstance(b, dict)] if isinstance(data, list) else []


def _save_blueprints(rows: list) -> None:
    _atomic_write_json(blueprints_path(), rows)


def env_var_for_header(header: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", header or "").strip("_").upper()


def redact_headers(headers: dict) -> tuple[dict, list]:
    """Return (redacted_headers, env_var_names). Secret values become ${ENV_VAR}."""
    redacted: dict[str, str] = {}
    env_vars: list[str] = []
    if not isinstance(headers, dict):
        return redacted, env_vars
    for name, value in headers.items():
        key = str(name)
        norm = key.lower().replace("_", "").replace("-", "")
        if norm in _SECRET_HEADERS_NORM or norm.endswith(_SECRET_HEADER_SUFFIXES):
            env_name = env_var_for_header(key)
            redacted[key] = "${" + env_name + "}"
            if env_name not in env_vars:
                env_vars.append(env_name)
        else:
            redacted[key] = str(value)
    return redacted, env_vars


def _flow_url(flow: dict) -> str:
    url = str(flow.get("url") or flow.get("request_url") or "").strip()
    if url:
        return url
    host = str(flow.get("host") or flow.get("domain") or "").strip()
    path = str(flow.get("path") or flow.get("request_path") or "/").strip() or "/"
    if not host:
        return ""
    if "://" in host:
        base = host.rstrip("/")
        return base + (path if path.startswith("/") else "/" + path)
    return "https://" + host + (path if path.startswith("/") else "/" + path)


def _flow_status(flow: dict) -> int | None:
    raw = flow.get("status", flow.get("status_code", flow.get("code")))
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _flow_body(flow: dict):
    for key in ("response_body", "body_preview", "body", "response", "response_text"):
        if flow.get(key) is not None:
            return flow.get(key)
    return ""


def _parse_body(body):
    """Return (parsed_or_None, is_json). Accepts str or already-parsed bodies."""
    if isinstance(body, (dict, list)):
        return body, True
    if body is None:
        return None, False
    text = str(body).strip()
    if not text:
        return None, False
    if text[0] in "[{":
        try:
            return json.loads(text), True
        except (json.JSONDecodeError, ValueError):
            return None, False
    return None, False


def _inspect_payload(parsed):
    """Return (item_count, top_keys, sample_keys)."""
    if isinstance(parsed, list):
        sample_keys = sorted(parsed[0].keys()) if parsed and isinstance(parsed[0], dict) else []
        return len(parsed), [], sample_keys
    if isinstance(parsed, dict):
        top_keys = sorted(parsed.keys())
        best_count = 0
        best_keys: list = []
        for value in parsed.values():
            if isinstance(value, list) and len(value) > best_count:
                best_count = len(value)
                best_keys = sorted(value[0].keys()) if value and isinstance(value[0], dict) else []
            elif isinstance(value, dict):
                for sub in value.values():
                    if isinstance(sub, list) and len(sub) > best_count:
                        best_count = len(sub)
                        best_keys = sorted(sub[0].keys()) if sub and isinstance(sub[0], dict) else []
        return best_count, top_keys, best_keys
    return 0, [], []


def _payload_score(item_count: int, top_keys: list, is_json: bool, is_graphql: bool, method: str) -> int:
    score = 0
    if is_json:
        score += 40
    if is_graphql:
        score += 10 if is_json else 40  # GraphQL bonus, avoiding double-count with JSON
    if item_count >= 100:
        score += 25
    elif item_count >= 20:
        score += 18
    elif item_count >= 5:
        score += 10
    elif item_count >= 1:
        score += 5
    if top_keys:
        score += 5
    if method == "GET":
        score += 5
    return max(0, min(100, score))


SECRET_BODY_KEYS = {
    "password", "passwd", "token", "access_token", "refresh_token", "secret",
    "api_key", "apikey", "api-key", "session", "cookie", "authorization",
    "client_secret", "auth_token", "session_token", "session_id", "csrf_token",
    "secret_key", "private_key", "access_key",
}
_SECRET_BODY_SUFFIXES = ("token", "secret", "apikey", "password", "passwd")
_SECRET_BODY_KEYS_NORM = frozenset(s.lower().replace("_", "").replace("-", "") for s in SECRET_BODY_KEYS)


def _is_secret_body_key(key) -> bool:
    norm = str(key or "").lower().replace("_", "").replace("-", "")
    return norm in _SECRET_BODY_KEYS_NORM or norm.endswith(_SECRET_BODY_SUFFIXES)
CURSOR_KEYS = ("nextCursor", "endCursor", "hasNextPage", "next_page", "next", "offset", "cursor")
PAGINATION_KEYS = CURSOR_KEYS


def _env_var_for_key(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", str(key or "")).strip("_").upper()


def redact_body(obj):
    """Recursively redact sensitive JSON keys to ${ENV_VAR} placeholders. Zero raw secrets leak.

    Keys are normalized with lower().replace('_','').replace('-','')
    so camelCase forms (accessToken, apiKey, refreshToken, ...) match
    the snake_case secret list exactly like AccessToken does.
    """
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            norm = str(key).lower().replace("_", "").replace("-", "")
            if norm in _SECRET_BODY_KEYS_NORM or norm.endswith(_SECRET_BODY_SUFFIXES):
                out[key] = "${" + _env_var_for_key(str(key)) + "}"
            else:
                out[key] = redact_body(value)
        return out
    if isinstance(obj, list):
        return [redact_body(item) for item in obj]
    return obj


# Public aliases (same recursive redaction).
redact_request_body = redact_body
redact_json_body = redact_body
redact_json = redact_body


def _body_env_vars(obj) -> list:
    names: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            norm = str(key).lower().replace("_", "").replace("-", "")
            if norm in _SECRET_BODY_KEYS_NORM or norm.endswith(_SECRET_BODY_SUFFIXES):
                env_name = _env_var_for_key(str(key))
                if env_name not in names:
                    names.append(env_name)
            else:
                for extra in _body_env_vars(value):
                    if extra not in names:
                        names.append(extra)
    elif isinstance(obj, list):
        for item in obj:
            for extra in _body_env_vars(item):
                if extra not in names:
                    names.append(extra)
    return names


def _collect_secret_values(obj, out: set | None = None) -> set:
    """Collect raw string values stored under secret body keys (recursively)."""
    if out is None:
        out = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            if _is_secret_body_key(key) and isinstance(value, str) and value:
                out.add(value)
            _collect_secret_values(value, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_secret_values(item, out)
    return out


def _collect_raw_secret_values(flows: list) -> set:
    """Every raw secret value seen in captured headers/bodies, for the leak scan."""
    secrets: set = set()
    for flow in flows if isinstance(flows, list) else []:
        if not isinstance(flow, dict):
            continue
        for header_key in ("request_headers", "headers", "request_header"):
            headers = flow.get(header_key)
            if isinstance(headers, dict):
                for name, value in headers.items():
                    if _is_secret_header_key(name) and isinstance(value, str) and value:
                        secrets.add(value)
        for body_key in ("request_body", "req_body", "requestBody", "reqBody", "body",
                         "response_body", "body_preview", "response", "response_text"):
            parsed, _is_json = _parse_body(flow.get(body_key))
            if parsed is not None:
                _collect_secret_values(parsed, secrets)
    return secrets


def _assert_no_raw_secrets(generated: str, raw_secrets: set) -> None:
    """Raise RuntimeError if any collected raw secret appears in generated source."""
    for secret in raw_secrets:
        token = str(secret).strip()
        candidates = [token]
        if token.lower().startswith("bearer "):
            candidates.append(token[7:].strip())
        for candidate in candidates:
            if len(candidate) >= 4 and candidate in generated:
                raise RuntimeError("raw secret leaked into generated code")


def _flow_request_body(flow: dict):
    """Raw request body from request_body / req_body / body (POST/PUT/PATCH only for bare body)."""
    if not isinstance(flow, dict):
        return None
    for key in ("request_body", "req_body", "requestBody", "reqBody"):
        if flow.get(key) is not None:
            return flow.get(key)
    method = str(flow.get("method") or "GET").upper()
    if method in ("POST", "PUT", "PATCH") and flow.get("body") is not None:
        return flow.get("body")
    return None


def _is_graphql_payload(parsed) -> bool:
    """True for GraphQL JSON: {"operationName":..., "query":..., "variables":...}."""
    if not isinstance(parsed, dict):
        return False
    if "query" in parsed and ("operationName" in parsed or "variables" in parsed or "operation_name" in parsed):
        return True
    return "query" in parsed and "variables" in parsed


def _json_type(value) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "null"


def _discover_item_list(parsed) -> dict:
    """Recursively find the deepest/richest item-list path + cursor/pagination keys."""
    best = {"path": "$", "items": [], "count": -1, "depth": -1}
    pagination: dict = {}

    def walk(node, path):
        nonlocal best
        if isinstance(node, dict):
            for key in CURSOR_KEYS:
                if key in node and key not in pagination:
                    value = node[key]
                    if value is None or isinstance(value, (str, int, float, bool)):
                        pagination[key] = value
            for key, value in node.items():
                walk(value, f"{path}.{key}" if path not in ("", "$") else str(key))
        elif isinstance(node, list):
            depth = 0 if path in ("", "$") else path.count(".") + 1
            if len(node) > best["count"] or (len(node) == best["count"] and depth > best["depth"]):
                best = {"path": path or "$", "items": node, "count": len(node), "depth": depth}
            for item in node[:1]:
                walk(item, f"{path}[]")

    if parsed is not None:
        walk(parsed, "$")
    items = best["items"]
    path = best["path"]
    if best["count"] < 0:
        items = [parsed] if isinstance(parsed, dict) else []
        path = "$"
    return {
        "path": path,
        "list_path": path,
        "item_path": path,
        "items": items,
        "count": len(items),
        "pagination": pagination,
        "cursor": pagination,
        "cursors": pagination,
        "next_cursor": pagination.get("nextCursor") or pagination.get("endCursor") or pagination.get("next") or pagination.get("cursor"),
    }


discover_item_list = _discover_item_list
find_item_list_path = _discover_item_list
discover_pagination = _discover_item_list


def _infer_schema(items: list, list_path: str = "$") -> dict:
    """Inferred field names + JSON types from sample items."""
    types: dict[str, str] = {}
    for item in items or []:
        if isinstance(item, dict):
            for key in sorted(item.keys()):
                if key not in types:
                    types[key] = _json_type(item[key])
    fields = [{"name": k, "type": types[k]} for k in types]
    return {
        "list_path": list_path,
        "item_path": list_path,
        "fields": fields,
        "field_names": [f["name"] for f in fields],
        "sample_item_count": len(items or []),
    }


infer_schema = _infer_schema


def analyze_flows(flows: list[dict]) -> list[dict]:
    """Filter static/tracker/error traffic, rank JSON/GraphQL endpoints, redact secrets."""
    candidates: list[dict] = []
    seen: dict[str, dict] = {}
    for flow in flows or []:
        if not isinstance(flow, dict):
            continue
        url = _flow_url(flow)
        if not url:
            continue
        parsed_url = urllib.parse.urlparse(url)
        host = (parsed_url.netloc or "").lower()
        path = parsed_url.path or ""
        low_url = url.lower()
        _, ext = os.path.splitext(path)
        if ext.lower() in STATIC_EXTS:
            continue
        if any(tracker in low_url or tracker in host for tracker in TRACKER_HOSTS):
            continue
        status = _flow_status(flow)
        if status is not None and not (200 <= status < 300):
            continue

        content_type = str(flow.get("content_type") or flow.get("mime") or flow.get("response_content_type") or "").lower()
        body = _flow_body(flow)
        parsed_body, body_is_json = _parse_body(body)
        # Request body (request_body / req_body / body): GraphQL or REST JSON, recursively redacted.
        raw_req_body = _flow_request_body(flow)
        parsed_req_body, req_is_json = _parse_body(raw_req_body)
        redacted_req_body = redact_body(parsed_req_body) if parsed_req_body is not None else None
        is_graphql = "graphql" in path.lower() or "graphql" in low_url or _is_graphql_payload(parsed_req_body)
        is_json = bool(body_is_json or req_is_json or "json" in content_type)
        if not is_json and not is_graphql:
            continue  # tiny / non-JSON payloads are not API candidates

        item_count, top_keys, sample_keys = _inspect_payload(parsed_body)
        discovery = _discover_item_list(parsed_body)
        if discovery["count"]:
            item_count = int(discovery["count"])
            first_item = discovery["items"][0] if discovery["items"] else None
            if isinstance(first_item, dict):
                sample_keys = sorted(first_item.keys())
        method = str(flow.get("method") or "GET").upper()
        score = _payload_score(item_count, top_keys, is_json, is_graphql, method)

        merged_headers: dict = {}
        for header_key in ("request_headers", "headers", "request_header"):
            headers = flow.get(header_key)
            if isinstance(headers, dict):
                merged_headers.update(headers)
        redacted, env_vars = redact_headers(merged_headers)
        for env_name in _body_env_vars(parsed_req_body):
            if env_name not in env_vars:
                env_vars.append(env_name)

        candidate = {
            "method": method,
            "url": url,
            "endpoint": url,
            "host": host,
            "path": path,
            "status": status if status is not None else 200,
            "content_type": content_type,
            "is_json": is_json,
            "is_graphql": is_graphql,
            "score": score,
            "item_count": item_count,
            "top_keys": top_keys,
            "sample_keys": sample_keys,
            "redacted_headers": redacted,
            "headers": redacted,
            "env_vars": env_vars,
            "app": str(flow.get("app") or flow.get("package") or ""),
            "request_body": redacted_req_body,
            "request_payload": redacted_req_body,
            "redacted_request_body": redacted_req_body,
            "graphql_operation": (parsed_req_body.get("operationName") if isinstance(parsed_req_body, dict) else None),
            "list_path": discovery["list_path"],
            "item_path": discovery["item_path"],
            "pagination": discovery["pagination"],
            "cursor": discovery["cursor"],
            "next_cursor": discovery["next_cursor"],
            "response_sample": redact_body(parsed_body),
            "schema": _infer_schema(discovery["items"], discovery["list_path"]),
        }
        key = f"{method} {url}"
        prev = seen.get(key)
        if prev is None or score > int(prev.get("score") or 0):
            seen[key] = candidate

    candidates = sorted(seen.values(), key=lambda c: int(c.get("score") or 0), reverse=True)
    return candidates


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug[:48].strip("-") or "api")


def _slug_for(candidate: dict, provided: str) -> str:
    if provided:
        # safe_slug strips '/', '..', etc.: slug='..' becomes the 'api'
        # fallback, '../escape' becomes 'escape' — never a traversal.
        return _io_safety.safe_slug(provided, fallback="api")
    host_label = str(candidate.get("host") or "api").split(".")[0]
    path_words = "-".join(w for w in re.split(r"[^a-z0-9]+", str(candidate.get("path") or "").lower()) if w)
    return _slugify(f"{host_label}-{path_words}")


def _headers_python_block(redacted_headers: dict) -> str:
    lines = []
    for name, value in (redacted_headers or {}).items():
        text = str(value)
        m = re.fullmatch(r"\$\{([A-Za-z0-9_]+)\}", text)
        if m:
            lines.append(f"    {name!r}: os.environ.get({m.group(1)!r}, ''),")
        else:
            lines.append(f"    {name!r}: {text!r},")
    if not lines:
        lines.append("    'User-Agent': 'netcap-ripper-scraper/1.0',")
    return "\n".join(lines)


def _scraper_source(candidate: dict) -> str:
    url = str(candidate.get("url") or "")
    method = str(candidate.get("method") or "GET").upper()
    headers_block = _headers_python_block(candidate.get("redacted_headers") or {})
    payload = candidate.get("request_body")
    is_graphql = bool(candidate.get("is_graphql"))
    template = '''"""Standalone scraper generated by netcap_ripper.

Browserless: curl_cffi Session(impersonate="chrome131") when installed,
urllib fallback otherwise. Replays exact METHOD, headers and GraphQL/JSON
payload with a cursor/page pagination loop. Secrets come from environment
variables (never hard-coded): ${ENV_VAR} placeholders resolve at runtime.
Self-test: python3 scraper.py --self-test <sample_response_json>
"""
import argparse
import copy
import json
import os
import sys
import urllib.parse
import urllib.request

ENDPOINT = __ENDPOINT__
METHOD = __METHOD__
PAYLOAD = __PAYLOAD__
IS_GRAPHQL = __IS_GRAPHQL__
HEADERS = {
__HEADERS_BLOCK__
}
CURSOR_KEYS = ("nextCursor", "endCursor", "hasNextPage", "next_page", "next", "offset", "cursor")


def _resolve_env(obj):
    if isinstance(obj, str) and obj.startswith("${") and obj.endswith("}"):
        return os.environ.get(obj[2:-1], "")
    if isinstance(obj, dict):
        return {k: _resolve_env(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_env(v) for v in obj]
    return obj


def _fetch(url, payload=None, params=None):
    headers = dict(HEADERS)
    body_payload = _resolve_env(copy.deepcopy(payload)) if payload is not None else None
    try:
        from curl_cffi import requests as cffi_requests

        session = cffi_requests.Session(impersonate="chrome131")
        if METHOD in ("GET", "HEAD"):
            resp = session.request(METHOD, url, headers=headers, params=params, timeout=15)
        else:
            resp = session.request(METHOD, url, headers=headers, json=body_payload, timeout=15)
        return resp.text
    except Exception:
        full = url
        if params:
            qs = urllib.parse.urlencode(params)
            full = url + ("&" if "?" in url else "?") + qs
        data = None
        if METHOD not in ("GET", "HEAD") and body_payload is not None:
            data = json.dumps(body_payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(full, headers=headers, method=METHOD, data=data)
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read().decode("utf-8", errors="replace")


def _discover(payload):
    """Deepest/richest item list + pagination cursors, recursively."""
    best = {"path": "$", "items": [], "count": -1, "depth": -1}
    pagination = {}

    def walk(node, path):
        nonlocal best
        if isinstance(node, dict):
            for key in CURSOR_KEYS:
                if key in node and key not in pagination:
                    value = node[key]
                    if value is None or isinstance(value, (str, int, float, bool)):
                        pagination[key] = value
            for key, value in node.items():
                walk(value, path + "." + str(key) if path not in ("", "$") else str(key))
        elif isinstance(node, list):
            depth = 0 if path in ("", "$") else path.count(".") + 1
            if len(node) > best["count"] or (len(node) == best["count"] and depth > best["depth"]):
                best = {"path": path or "$", "items": node, "count": len(node), "depth": depth}
            for item in node[:1]:
                walk(item, path + "[]")

    if payload is not None:
        walk(payload, "$")
    items = best["items"]
    if best["count"] < 0 and isinstance(payload, dict):
        items = [payload]
    return items, best["path"], pagination


def extract_items(payload):
    items, _path, pagination = _discover(payload)
    nxt = None
    for key in ("nextCursor", "endCursor", "next", "cursor"):
        if pagination.get(key):
            nxt = pagination[key]
            break
    return items, nxt


def _apply_cursor(payload, cursor, page):
    payload = copy.deepcopy(payload)
    if cursor is not None:
        if isinstance(payload, dict) and isinstance(payload.get("variables"), dict):
            variables = payload["variables"]
            for key in CURSOR_KEYS:
                if key in variables:
                    variables[key] = cursor
                    return payload
            variables["cursor"] = cursor
            return payload
        if isinstance(payload, dict):
            for key in CURSOR_KEYS:
                if key in payload:
                    payload[key] = cursor
                    return payload
            payload["cursor"] = cursor
            return payload
    if isinstance(payload, dict) and isinstance(payload.get("variables"), dict) and "page" in payload["variables"]:
        payload["variables"]["page"] = page
    elif isinstance(payload, dict) and "page" in payload:
        payload["page"] = page
    return payload


def _has_pagination_template(payload):
    if not isinstance(payload, dict):
        return False
    scopes = [payload]
    if isinstance(payload.get("variables"), dict):
        scopes.append(payload["variables"])
    return any(any(key in scope for key in CURSOR_KEYS) or "page" in scope for scope in scopes)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generated API scraper")
    ap.add_argument("--url", default=ENDPOINT)
    ap.add_argument("--out", default="output.jsonl")
    ap.add_argument("--max-pages", type=int, default=5)
    ap.add_argument("--self-test", dest="self_test", default="")
    args = ap.parse_args(argv)
    if args.self_test:
        try:
            with open(args.self_test, encoding="utf-8") as f:
                sample = json.load(f)
        except (OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc), "extracted_items": 0}))
            return 1
        items, path, pagination = _discover(sample)
        print(json.dumps({"extracted_items": len(items), "items": len(items), "written": len(items), "list_path": path, "pagination": pagination}))
        return 0 if len(items) >= 1 else 1
    url, page, written, cursor = args.url, 1, 0, None
    payload_template = copy.deepcopy(PAYLOAD)
    with open(args.out, "w", encoding="utf-8") as out:
        while page <= args.max_pages:
            params = {"page": page} if (METHOD == "GET" and page > 1) else None
            current_payload = _apply_cursor(payload_template, cursor, page) if METHOD not in ("GET", "HEAD") else payload_template
            text = _fetch(url, payload=current_payload, params=params)
            payload = json.loads(text) if text and text.strip() else {}
            items, _path, pagination = _discover(payload)
            for item in items:
                out.write(json.dumps(item, ensure_ascii=False) + "\\n")
                written += 1
            if pagination.get("hasNextPage") is False:
                break
            nxt = None
            for key in ("nextCursor", "endCursor", "next", "cursor"):
                if pagination.get(key) and pagination[key] != cursor:
                    nxt = pagination[key]
                    break
            if nxt:
                cursor = nxt
                page += 1
                continue
            if _has_pagination_template(payload_template):
                page += 1
                continue
            break
    print(json.dumps({"url": args.url, "written": written, "extracted_items": written, "out": args.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
    rendered = (
        template
        .replace("__ENDPOINT__", repr(url))
        .replace("__METHOD__", repr(method))
        .replace("__PAYLOAD__", repr(payload))
        .replace("__IS_GRAPHQL__", repr(is_graphql))
        .replace("__HEADERS_BLOCK__", headers_block)
    )
    return rendered


def _actor_main_source(candidate: dict, slug: str) -> str:
    url = str(candidate.get("url") or "")
    method = str(candidate.get("method") or "GET").upper()
    headers_block = _headers_python_block(candidate.get("redacted_headers") or {})
    payload = candidate.get("request_body")
    template = '''"""Apify Pay-Per-Event actor generated by netcap_ripper.

Charges: apify-actor-start (synthetic) + result-item per record.
Browserless fetch via curl_cffi Session(impersonate="chrome131") with
urllib fallback; replays METHOD/headers/GraphQL-JSON payload.
Secret headers/body values come from environment variables only.
"""
import copy
import json
import os
import urllib.request

ENDPOINT = __ENDPOINT__
METHOD = __METHOD__
PAYLOAD = __PAYLOAD__
SLUG = __SLUG__
HEADERS = {
__HEADERS_BLOCK__
}


def _resolve_env(obj):
    if isinstance(obj, str) and obj.startswith("${") and obj.endswith("}"):
        return os.environ.get(obj[2:-1], "")
    if isinstance(obj, dict):
        return {k: _resolve_env(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_env(v) for v in obj]
    return obj


def _discover(payload):
    best = {"path": "$", "items": [], "count": -1}

    def walk(node, path):
        nonlocal best
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, path + "." + str(key) if path not in ("", "$") else str(key))
        elif isinstance(node, list):
            if len(node) > best["count"]:
                best = {"path": path or "$", "items": node, "count": len(node)}
            for item in node[:1]:
                walk(item, path + "[]")

    if payload is not None:
        walk(payload, "$")
    items = best["items"]
    if best["count"] < 0 and isinstance(payload, dict):
        items = [payload]
    return items


def fetch_items(url):
    headers = dict(HEADERS)
    body_payload = _resolve_env(copy.deepcopy(PAYLOAD)) if PAYLOAD is not None else None
    text = ""
    try:
        from curl_cffi import requests as cffi_requests

        session = cffi_requests.Session(impersonate="chrome131")
        if METHOD in ("GET", "HEAD"):
            resp = session.request(METHOD, url, headers=headers, timeout=15)
        else:
            resp = session.request(METHOD, url, headers=headers, json=body_payload, timeout=15)
        text = resp.text
    except Exception:
        data = None
        if METHOD not in ("GET", "HEAD") and body_payload is not None:
            data = json.dumps(body_payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, headers=headers, method=METHOD, data=data)
        with urllib.request.urlopen(req, timeout=15) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    payload = json.loads(text) if text and text.strip() else {}
    return _discover(payload)


def main():
    try:
        from apify import Actor
    except Exception:
        Actor = None
    items = fetch_items(ENDPOINT)
    if Actor is not None:
        async def run():
            async with Actor:
                await Actor.push_data({"event": "apify-actor-start", "slug": SLUG})
                for item in items:
                    await Actor.push_data(item)

        import asyncio

        asyncio.run(run())
    else:
        print(json.dumps({"event": "apify-actor-start", "slug": SLUG, "items": len(items)}))
        for item in items:
            print(json.dumps({"event": "result-item", "item": item}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''
    return (
        template
        .replace("__ENDPOINT__", repr(url))
        .replace("__METHOD__", repr(method))
        .replace("__PAYLOAD__", repr(payload))
        .replace("__SLUG__", repr(slug))
        .replace("__HEADERS_BLOCK__", headers_block)
    )


def _load_flows_file(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    stripped = text.strip()
    if not stripped:
        return []
    try:
        data = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        rows = []
        for line in stripped.splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("flows", "data", "items"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return []


def generate_artifacts(flows_path: str, slug: str = "") -> dict:
    """Analyze a flows file, generate a verified scraper + Apify actor, index the blueprint."""
    flows = _load_flows_file(flows_path)
    candidates = analyze_flows(flows)
    if not candidates:
        return {"ok": False, "error": "no_candidates", "candidates": [], "count": 0}
    top = candidates[0]
    final_slug = _io_safety.safe_slug(_slug_for(top, slug), fallback="api")
    base_dir = _io_safety.safe_child_path(ripper_dir(), final_slug)
    actor_dir = _io_safety.safe_child_path(base_dir, "apify_actor")
    _ensure_dir(base_dir)
    _ensure_dir(actor_dir)

    scraper_src = _scraper_source(top)
    compile(scraper_src, "scraper.py", "exec")  # syntax verification before writing
    actor_src = _actor_main_source(top, final_slug)
    compile(actor_src, "main.py", "exec")
    # HARD INVARIANT scan BEFORE writing/returning: no collected raw
    # secret value (headers or bodies, any key casing) may appear in
    # the generated scraper/actor source.
    raw_secrets = _collect_raw_secret_values(flows)
    _assert_no_raw_secrets(scraper_src + actor_src, raw_secrets)

    scraper_path = os.path.join(base_dir, "scraper.py")
    _atomic_write_text(scraper_path, scraper_src)

    title = f"{final_slug} ripper"
    # Verified Apify PPE monetization defaults (additive: every legacy key
    # above/below is preserved so existing consumers stay green).
    actor_json = {
        "name": final_slug,
        "title": title,
        "description": f"Browserless scraper for {top.get('host') or 'api'} generated by netcap_ripper.",
        "version": "0.1.0",
        "pricingModel": "PAY_PER_EVENT",
        "agenticPaymentsEnabled": True,
        "minMemoryMbytes": 512,
        "maxMemoryMbytes": 1024,
        "buildTags": ["python"],
        "environmentVariables": {name: "" for name in (top.get("env_vars") or [])},
        "payPerEvent": {
            "enabled": True,
            "events": {
                "apify-actor-start": {"eventTitle": "Actor start", "eventDescription": "Synthetic start event for this actor.", "unitPriceUsd": 0.00005, "eventPriceUsd": 0.00005, "priceUsd": 0.00005},
                "result-item": {"eventTitle": "Result item", "eventDescription": "One scraped result record.", "unitPriceUsd": 0.001, "eventPriceUsd": 0.001, "priceUsd": 0.001},
            },
        },
    }
    pay_per_event = {
        "pricingModel": "PAY_PER_EVENT",
        "agenticPaymentsEnabled": True,
        "minMemoryMbytes": 512,
        "maxMemoryMbytes": 1024,
        "actorChargeEvents": {
            "apify-actor-start": {"eventTitle": "Actor start", "eventDescription": "Synthetic start event for this actor.", "unitPriceUsd": 0.00005, "eventPriceUsd": 0.00005, "priceUsd": 0.00005},
            "result-item": {"eventTitle": "Result item", "eventDescription": "One scraped result record.", "unitPriceUsd": 0.001, "eventPriceUsd": 0.001, "priceUsd": 0.001},
        },
        "events": {
            "apify-actor-start": {"unitPriceUsd": 0.00005, "priceUsd": 0.00005},
            "result-item": {"unitPriceUsd": 0.001, "priceUsd": 0.001},
        },
    }
    dockerfile = (
        "FROM python:3.12-slim\n"
        "WORKDIR /app\n"
        "COPY . ./\n"
        'CMD ["python3", "main.py"]\n'
    )
    _atomic_write_json(os.path.join(actor_dir, "actor.json"), actor_json)
    _atomic_write_json(os.path.join(actor_dir, ".actor", "actor.json"), actor_json)
    _atomic_write_text(os.path.join(actor_dir, "main.py"), actor_src)
    _atomic_write_json(os.path.join(actor_dir, "pay_per_event.json"), pay_per_event)
    _atomic_write_json(os.path.join(actor_dir, "ppe_config.json"), pay_per_event)
    _atomic_write_text(os.path.join(actor_dir, "Dockerfile"), dockerfile)

    # <slug>/schema.json: inferred fields/types + deepest list path + pagination.
    discovery = _discover_item_list(top.get("response_sample"))
    schema_doc = {
        **_infer_schema(discovery["items"], discovery["list_path"]),
        "slug": final_slug,
        "endpoint": top.get("url"),
        "method": top.get("method"),
        "pagination": discovery["pagination"],
        "cursor": discovery["cursor"],
        "next_cursor": discovery["next_cursor"],
        "sample_item": redact_body(discovery["items"][0]) if discovery["items"] else None,
    }
    schema_path = os.path.join(base_dir, "schema.json")
    _atomic_write_json(schema_path, schema_doc)

    # Self-verifying dry-run: execute generated scraper --self-test on the captured sample.
    verified = False
    self_test_items = 0
    self_test_exit = -1
    self_test_error = ""
    tmp_base = os.environ.get("TMPDIR") or os.path.expanduser("~")
    scratch = tempfile.mkdtemp(prefix="netcap-selftest-", dir=tmp_base)
    try:
        sample_path = os.path.join(scratch, "sample_response.json")
        with open(sample_path, "w", encoding="utf-8") as f:
            json.dump(top.get("response_sample"), f, ensure_ascii=False)
        proc = subprocess.run(
            [sys.executable, scraper_path, "--self-test", sample_path],
            capture_output=True, text=True, timeout=30, cwd=scratch,
            env={**os.environ, "TMPDIR": tmp_base},
        )
        self_test_exit = int(proc.returncode)
        out_lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        extracted = 0
        if out_lines:
            try:
                parsed_out = json.loads(out_lines[-1])
                extracted = int(parsed_out.get("extracted_items") or parsed_out.get("written") or 0)
            except (json.JSONDecodeError, ValueError, TypeError):
                extracted = 0
        self_test_items = extracted
        verified = bool(self_test_exit == 0 and extracted >= 1)
        if not verified:
            self_test_error = f"exit={self_test_exit} extracted={extracted}: {(proc.stderr or proc.stdout or '')[-500:]}"
    except Exception as exc:
        self_test_error = f"{type(exc).__name__}: {exc}"[:500]
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    blueprint = {
        "slug": final_slug,
        "title": title,
        "endpoint": top.get("url"),
        "url": top.get("url"),
        "method": top.get("method"),
        "host": top.get("host"),
        "path": top.get("path"),
        "score": top.get("score"),
        "item_count": top.get("item_count"),
        "env_vars": top.get("env_vars") or [],
        "dir": base_dir,
        "scraper_path": scraper_path,
        "actor_dir": actor_dir,
        "schema_path": schema_path,
        "list_path": discovery["list_path"],
        "item_path": discovery["item_path"],
        "pagination": discovery["pagination"],
        "verified": verified,
        "pricingModel": "PAY_PER_EVENT",
        "pricing_model": "PAY_PER_EVENT",
        "agenticPaymentsEnabled": True,
        "agentic_payments_enabled": True,
        "minMemoryMbytes": 512,
        "maxMemoryMbytes": 1024,
        "self_test_items": self_test_items,
        "self_test_exit": self_test_exit,
        **({"self_test_error": self_test_error} if self_test_error else {}),
        "generated_ts": time.time(),
    }

    # HARD INVARIANT self-check (before returning): no raw secret value
    # may appear in generated code, under any header/body key casing.
    generated = scraper_src + actor_src
    _assert_no_raw_secrets(generated, raw_secrets)
    for header_name, raw_placeholder in (top.get("redacted_headers") or {}).items():
        if str(raw_placeholder).startswith("${") and len(str(raw_placeholder)) > 3:
            continue
        if _is_secret_header_key(header_name) and str(raw_placeholder) in generated and "${" not in str(raw_placeholder):
            raise RuntimeError(f"secret header leaked into generated code: {header_name}")

    blueprints = [b for b in _load_blueprints() if b.get("slug") != final_slug]
    blueprints.append(blueprint)
    _save_blueprints(blueprints)

    return {
        "ok": True, "slug": final_slug, "blueprint": blueprint, "candidates": candidates,
        "top": top, "dir": base_dir, "scraper_path": scraper_path, "actor_dir": actor_dir,
        "actor_json": actor_json, "pay_per_event": pay_per_event,
        "pricingModel": "PAY_PER_EVENT", "pricing_model": "PAY_PER_EVENT",
        "agenticPaymentsEnabled": True, "agentic_payments_enabled": True,
        "minMemoryMbytes": 512, "maxMemoryMbytes": 1024,
        "schema_path": schema_path, "verified": verified, "self_test_items": self_test_items,
        "count": len(candidates),
    }


def list_blueprints() -> list:
    return _load_blueprints()


def status() -> dict:
    blueprints = _load_blueprints()
    return {
        "ok": True, "root": singularity_root(), "ripper_dir": ripper_dir(),
        "blueprints": len(blueprints), "count": len(blueprints),
        "slugs": [b.get("slug") for b in blueprints],
        "items": blueprints,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="netcap_ripper — flows to scrapers/actors")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_an = sub.add_parser("analyze")
    p_an.add_argument("flows_path")
    p_gen = sub.add_parser("generate")
    p_gen.add_argument("flows_path")
    p_gen.add_argument("--slug", default="")
    sub.add_parser("list")
    sub.add_parser("status")
    args = ap.parse_args()

    if args.cmd == "analyze":
        candidates = analyze_flows(_load_flows_file(args.flows_path))
        result = {"ok": True, "candidates": candidates, "count": len(candidates)}
    elif args.cmd == "generate":
        result = generate_artifacts(args.flows_path, slug=args.slug)
    elif args.cmd == "list":
        rows = list_blueprints()
        result = {"ok": True, "blueprints": rows, "count": len(rows)}
    else:
        result = status()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
