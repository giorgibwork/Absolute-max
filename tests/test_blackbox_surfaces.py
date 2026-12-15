"""Clean-shell real-binary black-box tests (Layer 3).

Every check runs a *fresh* ``bash -lc`` subprocess (explicit ``timeout=``)
against the real installed binaries — no in-process shortcuts — so PATH
shadowing, broken entrypoints, and plugin load failures surface exactly
as a user opening a new shell would see them:

- ``which opencode`` must not be a raw symlink to
  ``~/.opencode/bin/opencode`` (the raw glibc ELF cannot exec directly on
  Android; the ``$PREFIX/bin`` wrapper runs it via the bundled loader),
  and ``opencode --version`` must exit 0.
- ``omega v21 ironclad`` must exit 0 with ``"ok": true``.
- ``python3 ~/tools/opencode_doctor.py`` must exit 0 with ``"ok": true``.
- ``node`` must syntax-check and dynamically import all three OpenCode
  plugins, and omega-persist must live-refresh its state file (mtime)
  when its prompt hook fires under an isolated HOME.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGINS_DIR = Path.home() / ".config" / "opencode" / "plugins"
_PLUGIN_NAMES = ("omega-enforce.js", "omega-auto-intent.js", "omega-persist.js")


def _bash_lc(cmd: str, *, timeout: int = 30, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-lc", cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(REPO),
        env=env,
    )


def _json_from_stdout(stdout: str) -> dict:
    start = stdout.find("{")
    end = stdout.rfind("}")
    if start < 0 or end <= start:
        raise AssertionError(f"no JSON object in stdout: {stdout[:400]!r}")
    parsed = json.loads(stdout[start:end + 1])
    if not isinstance(parsed, dict):
        raise AssertionError(f"expected JSON object, got {type(parsed).__name__}")
    return parsed


class OpencodeBinarySurfaceTests(unittest.TestCase):
    def test_which_opencode_not_raw_symlink_and_version_ok(self) -> None:
        res = _bash_lc("command -v opencode", timeout=30)
        self.assertEqual(res.returncode, 0, f"command -v opencode failed: {res.stderr[:300]}")
        resolved = res.stdout.strip().splitlines()[-1].strip()
        self.assertTrue(resolved, "empty `command -v opencode` output")
        raw_target = (Path.home() / ".opencode" / "bin" / "opencode").resolve()
        found = Path(resolved)
        if found.is_symlink():
            self.assertNotEqual(
                found.resolve(), raw_target,
                f"opencode is a raw symlink to the glibc ELF ({resolved} -> {raw_target}); "
                "use the $PREFIX/bin loader wrapper instead",
            )
        ver = _bash_lc("opencode --version", timeout=30)
        self.assertEqual(ver.returncode, 0, f"opencode --version rc={ver.returncode}: {(ver.stderr or ver.stdout)[:300]}")
        self.assertIn("opencode", (ver.stdout or "").lower())


class IroncladAndDoctorSurfacesTests(unittest.TestCase):
    def test_omega_v21_ironclad_ok(self) -> None:
        # Ironclad runs wiring audit + liveness (node) + bug-sweep (ruff);
        # budget is explicit and bounded well above its ~5s target.
        res = _bash_lc("omega v21 ironclad", timeout=60)
        self.assertEqual(
            res.returncode, 0,
            f"omega v21 ironclad rc={res.returncode}: {(res.stderr or res.stdout)[:600]}",
        )
        payload = _json_from_stdout(res.stdout or "")
        self.assertTrue(payload.get("ok"), f"ironclad not ok: {json.dumps(payload, default=str)[:800]}")

    def test_opencode_doctor_ok(self) -> None:
        res = _bash_lc("python3 ~/tools/opencode_doctor.py", timeout=30)
        self.assertEqual(
            res.returncode, 0,
            f"opencode_doctor rc={res.returncode}: {(res.stderr or res.stdout)[:400]}",
        )
        payload = _json_from_stdout(res.stdout or "")
        self.assertTrue(payload.get("ok"), f"doctor not ok: {json.dumps(payload, default=str)[:600]}")


class NodePluginSurfacesTests(unittest.TestCase):
    def test_all_plugins_syntax_check_and_import(self) -> None:
        self.assertTrue(shutil.which("node"), "node binary missing from PATH")
        for name in _PLUGIN_NAMES:
            plugin = PLUGINS_DIR / name
            self.assertTrue(plugin.is_file(), f"plugin missing: {plugin}")
            checked = subprocess.run(
                ["node", "--check", str(plugin)],
                capture_output=True, text=True, timeout=30, cwd=str(REPO),
            )
            self.assertEqual(
                checked.returncode, 0,
                f"node --check {name} failed: {(checked.stderr or '')[:400]}",
            )
            imported = subprocess.run(
                ["node", "-e", f"import({json.dumps(plugin.as_uri())}).then(()=>console.log('import_ok')).catch(e=>{{console.error(String(e));process.exit(1)}})"],
                capture_output=True, text=True, timeout=30, cwd=str(REPO),
            )
            self.assertEqual(
                imported.returncode, 0,
                f"dynamic import {name} failed: {(imported.stderr or imported.stdout)[:400]}",
            )
            self.assertIn("import_ok", imported.stdout or "")

    def test_persist_plugin_live_mtime_refresh(self) -> None:
        tmp_base = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
        shadow_home = Path(tempfile.mkdtemp(prefix="omega_plugin_home_", dir=str(tmp_base)))
        self.addCleanup(lambda: shutil.rmtree(shadow_home, ignore_errors=True))
        (shadow_home / ".antigem" / "state").mkdir(parents=True, exist_ok=True)
        harness = shadow_home / "persist_probe.mjs"
        plugin_uri = (PLUGINS_DIR / "omega-persist.js").as_uri()
        harness.write_text(
            f"import plugin from {json.dumps(plugin_uri)};\n"
            "const hooks = {};\n"
            "const ctx = { session: { hook: async (name, fn) => {{ hooks[name] = fn; }}, synthetic: async () => {{}} }};\n"
            "await plugin.setup(ctx);\n"
            "if (typeof hooks.prompt !== 'function') {{ console.error('no prompt hook'); process.exit(2); }}\n"
            f"await hooks.prompt({{ prompt: {{ text: '/persist fix the tests' }}, sessionID: 'probe', directory: {json.dumps(str(REPO))} }});\n"
            "console.log('prompt_hook_ok');\n",
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["HOME"] = str(shadow_home)
        started = time.time()
        res = subprocess.run(
            ["node", str(harness)],
            capture_output=True, text=True, timeout=30, cwd=str(REPO), env=env,
        )
        self.assertEqual(
            res.returncode, 0,
            f"persist prompt-hook probe rc={res.returncode}: {(res.stderr or res.stdout)[:500]}",
        )
        self.assertIn("prompt_hook_ok", res.stdout or "")
        state_path = shadow_home / ".antigem" / "state" / "opencode_persist.json"
        self.assertTrue(state_path.is_file(), f"persist state file not written under isolated HOME: {state_path}")
        self.assertGreaterEqual(
            state_path.stat().st_mtime, started - 1,
            "persist state mtime did not refresh live during the probe window",
        )
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertTrue(state.get("active"), f"persist state not armed: {state}")
        self.assertTrue(state.get("verify_cmd"), f"persist verify_cmd empty on repo with tests/: {state}")


if __name__ == "__main__":
    unittest.main()
