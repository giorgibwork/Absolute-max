#!/usr/bin/env python3
"""End-to-end daemon RPC latency benchmark (raw framed socket + omega-fast CLI).

Run: python3 bench_rpc.py
Reports median ms for raw ping RPC and native client fast-CLI/hook paths.
"""
from __future__ import annotations

import os
import statistics
import socket
import struct
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, ROOT)

from omega_core.daemon import default_socket_path

OF = os.path.expanduser("~/.local/bin/omega")


def raw_ping() -> float:
    sp = default_socket_path()
    if not os.path.exists(sp):
        return -1.0
    t = time.perf_counter()
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(2.0)
    c.connect(sp)
    payload = b'{"op":"ping"}'
    c.sendall(struct.pack("!I", len(payload)) + payload)
    hdr = c.recv(4)
    (n,) = struct.unpack("!I", hdr)
    c.recv(n)
    c.close()
    return (time.perf_counter() - t) * 1000


def cli_call(*args: str, stdin: str | None = None) -> float:
    t = time.perf_counter()
    subprocess.run([OF, *args], input=stdin, capture_output=True, text=True, timeout=10)
    return (time.perf_counter() - t) * 1000


def med(fn, n: int = 40) -> float:
    for _ in range(3):
        fn()
    xs = [fn() for _ in range(n)]
    return statistics.median(xs)


def main() -> None:
    print(f"raw ping RPC:        {med(raw_ping):.3f} ms")
    print(f"omega-fast status:   {med(lambda: cli_call('status')):.3f} ms")
    print(f"omega-fast dashboard:{med(lambda: cli_call('dashboard')):.3f} ms")
    print(f"omega-fast hook pre: {med(lambda: cli_call('hook', 'pre_tool', stdin='{}')):.3f} ms")
    print(f"omega-fast code find:{med(lambda: cli_call('code', 'find', 'get_paths')):.3f} ms")


if __name__ == "__main__":
    main()
