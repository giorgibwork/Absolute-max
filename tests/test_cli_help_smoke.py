"""Zero-mileage CLI audit: every registered `omega <cmd> --help` must parse and render.

Catches dead/broken subcommands without deleting anything. Commands that
require a TTY or network are expected to fail gracefully — we only assert the
argparse layer doesn't crash with rc=2 (usage error on --help means broken
registration).
"""
from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _commands() -> list[str]:
    """Top-level commands only, discovered from the real parser's --help output."""
    r = subprocess.run(
        [sys.executable, "-m", "omega_core.cli", "--help"],
        capture_output=True, text=True, timeout=30, cwd=REPO,
    )
    m = re.search(r"\{([^}]+)\}", r.stdout)
    if not m:
        raise AssertionError("could not parse top-level command list from --help")
    return sorted(c.strip() for c in m.group(1).replace("\n", " ").split(",") if c.strip())


class TestCliHelpSmoke(unittest.TestCase):
    def test_every_command_help_parses(self) -> None:
        cmds = _commands()
        self.assertGreaterEqual(len(cmds), 10, "command discovery broken — cli.py parse changed?")
        broken: list[str] = []
        for c in cmds:
            r = subprocess.run(
                [sys.executable, "-m", "omega_core.cli", c, "--help"],
                capture_output=True, text=True, timeout=30, cwd=REPO,
            )
            # rc 0 = clean help; rc 2 = argparse usage error = broken registration
            if r.returncode == 2:
                broken.append(f"{c}: {r.stderr.strip()[:120]}")
        self.assertEqual(broken, [], "broken --help: " + "; ".join(broken[:10]))

    def test_command_count_stable_enough(self) -> None:
        # guards against accidental mass deletion of the CLI surface
        self.assertTrue(10 <= len(_commands()) <= 30)


if __name__ == "__main__":
    unittest.main()
