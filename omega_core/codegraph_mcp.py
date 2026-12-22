"""Local SQLite CodeGraph MCP server over stdio (pure stdlib, $0).

Supports BOTH newline-delimited JSON-RPC 2.0 lines AND
'Content-Length: N' LSP/MCP framing on stdin/stdout, mirroring the
framing of each incoming message.
"""
from __future__ import annotations

import argparse
from contextlib import suppress
import json
import os
import sys
from typing import Any

_REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

try:
    from omega_core import get_paths
    from omega_core.codegraph import CodeGraph
except Exception:  # pragma: no cover - direct package relative fallback
    from . import get_paths  # type: ignore
    from .codegraph import CodeGraph  # type: ignore

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "omega-codegraph", "version": "1.0.0"}


def _tools_list() -> list[dict[str, Any]]:
    return [
        {
            "name": "codegraph_index",
            "description": "Index a directory into the local SQLite CodeGraph (Python + TS/JS/Kotlin/Rust).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root_dir": {"type": "string"},
                    "roots": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["root_dir"],
            },
        },
        {
            "name": "codegraph_find_symbol",
            "description": "Search symbols by name/signature (BM25 + LIKE fallback).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "default": 12},
                },
                "required": ["query"],
            },
        },
        {
            "name": "codegraph_file_outline",
            "description": "List symbols defined in a single file.",
            "inputSchema": {
                "type": "object",
                "properties": {"file_path": {"type": "string"}},
                "required": ["file_path"],
            },
        },
        {
            "name": "codegraph_trace_callers",
            "description": "Multi-hop upstream callers of a symbol.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol_name": {"type": "string"},
                    "max_hops": {"type": "integer", "default": 2},
                    "limit": {"type": "integer", "default": 25},
                },
                "required": ["symbol_name"],
            },
        },
        {
            "name": "codegraph_blast_radius",
            "description": "Transitive upstream impact if a symbol changes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol_name": {"type": "string"},
                    "max_hops": {"type": "integer", "default": 4},
                    "limit": {"type": "integer", "default": 60},
                },
                "required": ["symbol_name"],
            },
        },
        {
            "name": "codegraph_call_path",
            "description": "Shortest directed call path between two symbols.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "src_symbol": {"type": "string"},
                    "dst_symbol": {"type": "string"},
                    "max_hops": {"type": "integer", "default": 8},
                },
                "required": ["src_symbol", "dst_symbol"],
            },
        },
        {
            "name": "codegraph_read_symbol",
            "description": "Read the exact source slice for a symbol.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol_name": {"type": "string"},
                    "file_path": {"type": "string"},
                    "context_lines": {"type": "integer", "default": 0},
                },
                "required": ["symbol_name"],
            },
        },
        {
            "name": "codegraph_relations",
            "description": "Query imports/inherits/references/calls relations for a symbol.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol_name": {"type": "string"},
                    "rel_kind": {"type": "string"},
                    "direction": {"type": "string", "default": "incoming"},
                    "limit": {"type": "integer", "default": 50},
                },
                "required": ["symbol_name"],
            },
        },
        {
            "name": "codegraph_impacted_tests",
            "description": "Find test files/symbols transitively impacted by a symbol.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol_name": {"type": "string"},
                    "max_hops": {"type": "integer", "default": 4},
                    "limit": {"type": "integer", "default": 40},
                },
                "required": ["symbol_name"],
            },
        },
        {
            "name": "raw_describe_sessions",
            "description": "List raw-vault sessions aggregated by conversation.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 20},
                    "conv_id": {"type": "string"},
                },
            },
        },
        {
            "name": "raw_fts_search",
            "description": "Full-text search the lossless raw event vault.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "default": 15},
                    "conv_id": {"type": "string"},
                    "tool_name": {"type": "string"},
                },
                "required": ["query"],
            },
        },
        {
            "name": "raw_sql_query",
            "description": "Run a fail-closed read-only SELECT/WITH query on the raw vault.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sql": {"type": "string"},
                    "params": {"type": "array"},
                    "max_rows": {"type": "integer", "default": 100},
                },
                "required": ["sql"],
            },
        },
        {
            "name": "raw_read_event",
            "description": "Read one lossless raw vault event by id.",
            "inputSchema": {
                "type": "object",
                "properties": {"event_id": {"type": "integer"}},
                "required": ["event_id"],
            },
        },
    ]


def _arg(args: dict[str, Any], *names: str) -> Any:
    for n in names:
        if n in args and args[n] is not None:
            return args[n]
    return None


def _int_arg(args: dict[str, Any], name: str, default: int) -> int:
    v = args.get(name, default)
    return int(v)


def _call_tool(name: str, args: dict[str, Any], graph: CodeGraph) -> dict[str, Any]:
    """Execute a tool; return MCP content dict (isError reflects failure)."""
    try:
        if name == "codegraph_index":
            root_dir = _arg(args, "root_dir", "root", "path", "directory")
            roots_arg = args.get("roots")
            roots_list = [str(r) for r in roots_arg] if isinstance(roots_arg, list) else []
            if roots_list:
                all_roots = ([str(root_dir)] if root_dir else []) + roots_list
                result = graph.index_directories(all_roots)
            elif root_dir:
                result = graph.index_directory(str(root_dir))
            else:
                raise ValueError("root_dir is required")
        elif name == "codegraph_find_symbol":
            query = _arg(args, "query", "name", "symbol", "symbol_name")
            if not query:
                raise ValueError("query is required")
            result = graph.find_symbol(str(query), limit=_int_arg(args, "limit", 12))
        elif name == "codegraph_file_outline":
            file_path = _arg(args, "file_path", "path", "file", "filepath")
            if not file_path:
                raise ValueError("file_path is required")
            result = graph.file_outline(str(file_path))
        elif name == "codegraph_trace_callers":
            symbol_name = _arg(args, "symbol_name", "symbol", "name")
            if not symbol_name:
                raise ValueError("symbol_name is required")
            result = graph.trace_callers(
                str(symbol_name),
                max_hops=_int_arg(args, "max_hops", 2),
                limit=_int_arg(args, "limit", 25),
            )
        elif name == "codegraph_blast_radius":
            symbol_name = _arg(args, "symbol_name", "symbol", "name")
            if not symbol_name:
                raise ValueError("symbol_name is required")
            result = graph.blast_radius(
                str(symbol_name),
                max_hops=_int_arg(args, "max_hops", 4),
                limit=_int_arg(args, "limit", 60),
            )
        elif name == "codegraph_call_path":
            src_symbol = _arg(args, "src_symbol", "src", "source", "from_symbol", "from")
            dst_symbol = _arg(args, "dst_symbol", "dst", "target", "to_symbol", "to")
            if not src_symbol or not dst_symbol:
                raise ValueError("src_symbol and dst_symbol are required")
            result = graph.call_path(
                str(src_symbol),
                str(dst_symbol),
                max_hops=_int_arg(args, "max_hops", 8),
            )
        elif name == "codegraph_read_symbol":
            symbol_name = _arg(args, "symbol_name", "symbol", "name", "query")
            if not symbol_name:
                raise ValueError("symbol_name is required")
            fp_arg = _arg(args, "file_path", "file", "path", "filepath")
            result = graph.read_symbol(
                str(symbol_name),
                file_path=str(fp_arg) if fp_arg else None,
                context_lines=_int_arg(args, "context_lines", 0),
            )
        elif name == "codegraph_relations":
            symbol_name = _arg(args, "symbol_name", "symbol", "name")
            if not symbol_name:
                raise ValueError("symbol_name is required")
            rel_kind = _arg(args, "rel_kind", "kind")
            result = graph.relations(
                str(symbol_name),
                rel_kind=str(rel_kind) if rel_kind else None,
                direction=str(_arg(args, "direction") or "incoming"),
                limit=_int_arg(args, "limit", 50),
            )
        elif name == "codegraph_impacted_tests":
            symbol_name = _arg(args, "symbol_name", "symbol", "name")
            if not symbol_name:
                raise ValueError("symbol_name is required")
            result = graph.impacted_tests(
                str(symbol_name),
                max_hops=_int_arg(args, "max_hops", 4),
                limit=_int_arg(args, "limit", 40),
            )
        elif name == "raw_describe_sessions":
            from omega_core.raw_vault import raw_describe_sessions

            result = raw_describe_sessions(
                limit=_int_arg(args, "limit", 20),
                conv_id=str(_arg(args, "conv_id") or ""),
                paths=graph.paths,
            )
        elif name == "raw_fts_search":
            query = _arg(args, "query", "q", "text")
            if not query:
                raise ValueError("query is required")
            from omega_core.raw_vault import raw_fts_search

            result = raw_fts_search(
                str(query),
                limit=_int_arg(args, "limit", 15),
                conv_id=str(_arg(args, "conv_id") or ""),
                tool_name=str(_arg(args, "tool_name") or ""),
                paths=graph.paths,
            )
        elif name == "raw_sql_query":
            sql = _arg(args, "sql", "query")
            if not sql:
                raise ValueError("sql is required")
            from omega_core.raw_vault import raw_sql_query

            params_arg = args.get("params")
            params_list = list(params_arg) if isinstance(params_arg, (list, tuple)) else None
            result = raw_sql_query(
                str(sql),
                params=params_list,
                max_rows=_int_arg(args, "max_rows", 100),
                paths=graph.paths,
            )
        elif name == "raw_read_event":
            event_id = _arg(args, "event_id", "id")
            if event_id is None:
                raise ValueError("event_id is required")
            from omega_core.raw_vault import raw_read_event

            result = raw_read_event(int(event_id), paths=graph.paths)
        else:
            return {
                "content": [{"type": "text", "text": json.dumps({"error": f"unknown_tool:{name}"})}],
                "isError": True,
            }
    except Exception as exc:
        return {
            "content": [{"type": "text", "text": json.dumps({"error": f"{type(exc).__name__}: {exc}"})}],
            "isError": True,
        }
    return {"content": [{"type": "text", "text": json.dumps(result, default=str)}], "isError": False}


def handle_jsonrpc_message(msg: dict[str, Any], graph: CodeGraph) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 message; notifications return None."""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "invalid_request: message must be an object"},
        }
    method = str(msg.get("method") or "")
    msg_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": dict(SERVER_INFO),
                "capabilities": {"tools": {}},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _tools_list()}}
    if method == "tools/call":
        tool_name = str(
            params.get("name") or params.get("tool") or params.get("tool_name") or ""
        )
        tool_args = params.get("arguments") or params.get("args") or params.get("input") or {}
        if not isinstance(tool_args, dict):
            tool_args = {}
        result = _call_tool(tool_name, tool_args, graph)
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"method_not_found:{method}"},
    }


def _read_framed_or_line(stream) -> tuple[dict[str, Any] | None, bool]:
    """Read one message; returns (msg, was_content_length_framed). None on EOF."""
    while True:
        line = stream.readline()
        if not line:
            return None, False
        if line.strip() == b"":
            continue
        if line.lower().startswith(b"content-length:"):
            headers = [line]
            while True:
                h = stream.readline()
                if not h or h in (b"\r\n", b"\n"):
                    break
                headers.append(h)
            length = None
            for h in headers:
                if h.lower().startswith(b"content-length:"):
                    try:
                        length = int(h.split(b":", 1)[1].strip())
                    except ValueError:
                        length = None
            if length is None:
                return None, True
            body = stream.read(length) if length > 0 else b""
            if not body:
                return None, True
            try:
                return json.loads(body.decode("utf-8")), True
            except Exception:
                return None, True
        try:
            return json.loads(line.decode("utf-8")), False
        except Exception:
            continue


def _write_response(stream, resp: dict[str, Any], framed: bool) -> None:
    body = json.dumps(resp).encode("utf-8")
    if framed:
        stream.write(b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body)
    else:
        stream.write(body + b"\n")
    stream.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omega-codegraph-mcp",
        description="Local SQLite CodeGraph MCP server over stdio (newline JSON-RPC and Content-Length framing).",
    )
    parser.add_argument(
        "--db-home",
        default=None,
        dest="db_home",
        help="Omega home directory for codegraph.db (default: OmegaPaths / OMEGA_HOME).",
    )
    args = parser.parse_args(argv)
    paths = get_paths(omega_home=args.db_home) if args.db_home else get_paths()
    graph = CodeGraph(paths)
    in_stream = sys.stdin.buffer
    out_stream = sys.stdout.buffer
    try:
        while True:
            msg, framed = _read_framed_or_line(in_stream)
            if msg is None:
                break
            resp = handle_jsonrpc_message(msg, graph)
            if resp is not None:
                _write_response(out_stream, resp, framed)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    finally:
        with suppress(Exception):
            graph.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
