"""Live unmocked tests for omega_core.bg_supervisor (omega-bg & omega-scratch)."""

from __future__ import annotations

import os
import socket
import sys
import unittest
from pathlib import Path

from omega_core import bg_supervisor


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestBgSupervisorLive(unittest.TestCase):
    def setUp(self) -> None:
        self._jobs: list[str] = []

    def tearDown(self) -> None:
        for name in self._jobs:
            bg_supervisor.stop_job(name)

    def test_start_wait_port_wait_log_list_and_stop(self) -> None:
        port = _free_port()
        name = f"test_http_{port}"
        self._jobs.append(name)

        code = (
            "import http.server, socketserver; "
            f"httpd = socketserver.TCPServer(('127.0.0.1', {port}), http.server.BaseHTTPRequestHandler); "
            "print('READY_LISTENING', flush=True); "
            "httpd.serve_forever()"
        )
        meta = bg_supervisor.start_job(name, [sys.executable, "-c", code])
        self.assertGreater(meta["pid"], 0)

        self.assertTrue(bg_supervisor.wait_port(port, timeout=5.0))
        ok, detail = bg_supervisor.wait_log(name, r"READY_LISTENING", timeout=5.0)
        self.assertTrue(ok)
        self.assertEqual(detail, "READY_LISTENING")

        with self.assertRaises(RuntimeError):
            bg_supervisor.start_job(name, [sys.executable, "-c", "pass"])

        jobs = {j["name"]: j for j in bg_supervisor.list_jobs()}
        self.assertIn(name, jobs)
        self.assertTrue(jobs[name]["alive"])

        res = bg_supervisor.stop_job(name)
        self.assertTrue(res["stopped"])
        self.assertFalse(bg_supervisor.is_pid_alive(meta["pid"]))

    def test_wait_log_detects_early_process_exit(self) -> None:
        name = f"test_crash_{os.getpid()}"
        self._jobs.append(name)
        bg_supervisor.start_job(name, [sys.executable, "-c", "print('boom', flush=True)"])
        ok, detail = bg_supervisor.wait_log(name, r"NEVER_APPEARS", timeout=5.0)
        self.assertFalse(ok)
        self.assertEqual(detail, "process_exited_before_match")

    def test_invalid_name_rejected(self) -> None:
        with self.assertRaises(ValueError):
            bg_supervisor.start_job("..", [sys.executable, "-c", "pass"])

    def test_scratch_new_and_clean(self) -> None:
        d = bg_supervisor.new_scratch("unit_test")
        self.assertTrue(d.is_dir())
        self.assertFalse(str(d).startswith("/tmp/"))
        removed = bg_supervisor.clean_scratch(max_age_hours=0.0)
        self.assertIn(str(d), removed)
        self.assertFalse(Path(d).exists())


if __name__ == "__main__":
    unittest.main()
