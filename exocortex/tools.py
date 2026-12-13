#!/usr/bin/env python3
"""tools.py — the capability map of the OS. Run this FIRST in any session.

Any model, any context size: this prints every capability available on this
device, grouped by purpose, with the exact invocation line and what it's for.
Stdlib-only.

Usage:
  tools.py                 # full capability map
  tools.py search <keyword>
  tools.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Shell-level capabilities that live outside the repo (commands/services).
SHELL_TOOLS = [
    ('omega research "<query>" --mode DEEP', "gather",
     "deep multi-source research (SearXNG + EN/ZH/RU indexes), stdout output"),
    ('omega-code --task "<task>"', "build",
     "one-shot code runner in a scratch dir"),
    ("omega-bg", "ops", "background process supervisor (ports, logs, watchdog)"),
    ("whisper-cli -m <model> -f <wav>", "intake", "voice note -> text transcript"),
    ("omega", "ops", "main OMEGA CLI (25 commands: status, doctor, mem, ...)"),
]

# Module folders scanned for capabilities, with their purpose groups.
SCAN_FOLDERS = ("exocortex", "omega_core", "tools", "scripts")

# Known service endpoints (probe them to confirm alive).
SERVICES = [
    ("http://127.0.0.1:8888/search?q=test&format=json", "gather",
     "self-hosted SearXNG search (health-probe this URL)"),
]


def _module_entry(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(1500)
    except OSError:
        return None
    m = re.search(r'"""(.*?)\n', head, re.S)
    first = ""
    usage = ""
    if m:
        block = m.group(1)
        for line in block.splitlines():
            line = line.strip()
            if line and not first and not line.startswith("Usage"):
                first = line
            if line.startswith("Usage:") or usage:
                usage += line + " "
                if usage.count(";") >= 2:
                    break
    name = os.path.relpath(path, ROOT)
    return {
        "name": f"python3 {name}",
        "group": "exocortex" if name.startswith("exocortex") else "repo",
        "purpose": first or "(no description)",
        "usage": usage.strip() or f"python3 {name} --help",
    }


def omega_subcommands() -> list:
    cli = os.path.join(ROOT, "omega_core", "cli.py")
    try:
        with open(cli, encoding="utf-8", errors="replace") as f:
            src = f.read()
    except OSError:
        return []
    out, seen = [], set()
    for name in re.findall(r'add_parser\(\s*[\'"]([a-z0-9_-]+)', src):
        if name in seen:
            continue
        seen.add(name)
        out.append({"name": f"omega {name}", "group": "omega-cli",
                    "purpose": f"omega CLI subcommand '{name}' (details: omega {name} --help)",
                    "usage": f"omega {name}", "present": None})
    return out


def collect() -> list:
    entries = omega_subcommands()
    entries += [{"name": n, "group": g, "purpose": p, "usage": n,
                "present": shutil.which(n.split()[0]) is not None}
               for n, g, p in SHELL_TOOLS]
    for folder in SCAN_FOLDERS:
        d = os.path.join(ROOT, folder)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".py") and fn != "tools.py":
                e = _module_entry(os.path.join(d, fn))
                if e:
                    e["present"] = True
                    entries.append(e)
    for url, g, p in SERVICES:
        entries.append({"name": url, "group": g, "purpose": p, "usage": f"curl '{url}'",
                        "present": None})
    return entries


def print_map(entries: list) -> None:
    print(f"=== OMEGA CAPABILITY MAP ({len(entries)} entries) ===")
    print("FIRST MOVE FOR ANY TASK: python3 exocortex/tools.py search <topic>\n")
    order = ("intake", "memory", "gather", "build", "verify", "routing",
             "missions", "ops", "omega-cli", "exocortex", "repo")
    by_group = {}
    for e in entries:
        by_group.setdefault(e["group"], []).append(e)
    for g in order:
        items = by_group.pop(g, [])
        if not items:
            continue
        print(f"{g.upper()}:")
        for e in items:
            mark = "" if e.get("present") is not False else "  [NOT FOUND]"
            print(f"  {e['name']}{mark}")
            print(f"      for: {e['purpose']}")
            print(f"      use: {e['usage']}")
    for g, items in sorted(by_group.items()):
        print(f"{g.upper()}:")
        for e in items:
            print(f"  {e['name']}\n      for: {e['purpose']}\n      use: {e['usage']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", choices=("search",))
    ap.add_argument("term", nargs="?")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    entries = collect()
    if args.cmd == "search" and args.term:
        t = args.term.lower()
        entries = [e for e in entries
                   if t in e["purpose"].lower() or t in e["name"].lower()]
    if args.json:
        print(json.dumps(entries, indent=2))
        return 0
    if not entries:
        print(f"no capability matches {args.term!r}")
        return 1
    print_map(entries)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
