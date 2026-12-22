import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from omega_core import colab_runner


class TestColabRunner(unittest.TestCase):
    def test_profiles_are_isolated(self):
        p_main = colab_runner.profile_config_path("main")
        p_lab = colab_runner.profile_config_path("lab")
        self.assertNotEqual(p_main, p_lab)
        self.assertTrue(str(p_main).endswith("profiles/main/sessions.json"))
        self.assertTrue(str(p_lab).endswith("profiles/lab/sessions.json"))

    def test_env_isolates_keyring_storage_per_profile(self):
        env_main = colab_runner._colab_env("main")
        env_lab = colab_runner._colab_env("lab")
        self.assertEqual(env_main["PYTHON_KEYRING_BACKEND"], "keyrings.alt.file.PlaintextKeyring")
        self.assertEqual(env_lab["PYTHON_KEYRING_BACKEND"], "keyrings.alt.file.PlaintextKeyring")
        self.assertNotEqual(env_main["XDG_DATA_HOME"], env_lab["XDG_DATA_HOME"])
        self.assertTrue(env_main["XDG_DATA_HOME"].endswith("profiles/main/data"))
        self.assertTrue(env_lab["XDG_DATA_HOME"].endswith("profiles/lab/data"))

    def test_managed_run_always_stops_vm_and_expands_tilde(self):
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            if "exec" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "boom")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "job.py"
            script.write_text("print('hi')\n", encoding="utf-8")
            with (
                mock.patch.object(colab_runner, "find_colab_bin", return_value="/usr/bin/colab"),
                mock.patch.object(subprocess, "run", side_effect=fake_run),
            ):
                res = colab_runner.cmd_run(
                    str(script),
                    profile="lab",
                    gpu="L4",
                    downloads=["out.txt:" + str(Path(td) / "out.txt")],
                )
        self.assertFalse(res["ok"])
        self.assertTrue(res["vm_stopped"])
        self.assertTrue(any("stop" in c for c in calls))
        self.assertTrue(any("--timeout" in c for c in calls))

    def test_ephemeral_run_uses_colab_run_with_gpu_and_timeout(self):
        seen: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            seen.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "done\n", "")

        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "fast.py"
            script.write_text("print('ok')\n", encoding="utf-8")
            with (
                mock.patch.object(colab_runner, "find_colab_bin", return_value="/usr/bin/colab"),
                mock.patch.object(subprocess, "run", side_effect=fake_run),
            ):
                res = colab_runner.cmd_run(str(script), profile="main", gpu="A100", high_mem=True, timeout_s=900)
        self.assertTrue(res["ok"])
        self.assertTrue(res["vm_stopped"])
        self.assertIn("--gpu", seen[0])
        self.assertIn("A100", seen[0])
        self.assertIn("--high-mem", seen[0])
        self.assertIn("--timeout", seen[0])


if __name__ == "__main__":
    unittest.main()
