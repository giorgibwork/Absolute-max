"""OMEGA Colab Burst Runner (`omega colab`).

Wraps Google's official `google-colab-cli` with:
- Isolated multi-account profiles (`main` and `lab`, or any named profile) via `--config` + per-profile `XDG_DATA_HOME` keyring storage.
- Guaranteed VM teardown (`try...finally` `colab stop`) so idle GPUs never burn Compute Units.
- Forwarded `--timeout` to `colab run`/`exec` and `.expanduser()` on upload/download paths.
- Optional artifact download + compact receipt saved into AntiGem memory & OmegaVault.
- Live GPU entitlement probe (`omega colab probe`) to verify T4/L4/A100 allocation before big runs.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

HOME = Path.home()
COLAB_PROFILES_DIR = HOME / ".config" / "colab-cli" / "profiles"
GLOBAL_MEM_DIR = HOME / ".antigem" / "memory" / "global"
VAULT_DIR = Path("/sdcard/Documents/OmegaVault")
VALID_GPUS = ("none", "T4", "L4", "A100")


def _clean_profile(profile: str) -> str:
    return "".join(c for c in (profile or "main").lower() if c.isalnum() or c in "-_") or "main"


def profile_config_path(profile: str) -> Path:
    clean = _clean_profile(profile)
    p = COLAB_PROFILES_DIR / clean / "sessions.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def profile_data_dir(profile: str) -> Path:
    clean = _clean_profile(profile)
    d = COLAB_PROFILES_DIR / clean / "data"
    d.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(d, 0o700)
    return d


def find_colab_bin() -> str | None:
    for candidate in (
        shutil.which("colab"),
        str(HOME / ".local" / "bin" / "colab"),
        "/data/user/0/ai.antigem/files/usr/bin/colab",
    ):
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _colab_env(profile: str | None = None) -> dict[str, str]:
    """Ensure Android bionic libs load and isolate keyring storage per profile."""
    env = os.environ.copy()
    usr_lib = "/data/user/0/ai.antigem/files/usr/lib"
    if Path(usr_lib).is_dir():
        cur_ld = env.get("LD_LIBRARY_PATH", "")
        if usr_lib not in cur_ld.split(":"):
            env["LD_LIBRARY_PATH"] = f"{usr_lib}:{cur_ld}" if cur_ld else usr_lib
        libpy = f"{usr_lib}/libpython3.14.so"
        if Path(libpy).is_file():
            cur_pre = env.get("LD_PRELOAD", "")
            if libpy not in cur_pre.split(":"):
                env["LD_PRELOAD"] = f"{libpy}:{cur_pre}" if cur_pre else libpy
    env["PYTHON_KEYRING_BACKEND"] = "keyrings.alt.file.PlaintextKeyring"
    if profile:
        env["XDG_DATA_HOME"] = str(profile_data_dir(profile))
    return env


def _run_colab(
    colab_bin: str,
    profile: str,
    sub_args: list[str],
    *,
    timeout_s: int = 300,
    capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    cfg = str(profile_config_path(profile))
    cmd = [colab_bin, "--config", cfg, *sub_args]
    return subprocess.run(
        cmd,
        text=True,
        capture_output=capture,
        timeout=timeout_s,
        env=_colab_env(profile),
    )


def _save_receipt(name: str, body: str, *, mirror_vault: bool = True) -> dict[str, str]:
    slug = "".join(c if c.isalnum() or c in "-_" else "-" for c in name.lower()).strip("-") or "job"
    GLOBAL_MEM_DIR.mkdir(parents=True, exist_ok=True)
    mem_path = GLOBAL_MEM_DIR / f"colab-{slug}.md"
    mem_path.write_text(body, encoding="utf-8")
    out = {"memory_path": str(mem_path)}
    if mirror_vault and VAULT_DIR.exists():
        vpath = VAULT_DIR / f"Colab-{slug}.md"
        vpath.write_text(body, encoding="utf-8")
        out["vault_path"] = str(vpath)
    return out


def cmd_login(profile: str) -> dict[str, Any]:
    cbin = find_colab_bin()
    if not cbin:
        return {"ok": False, "error": "colab_cli_not_installed"}
    cfg = profile_config_path(profile)
    data_dir = profile_data_dir(profile)
    print(f"[omega colab] Signing in profile '{profile}' (config={cfg}, keyring={data_dir})", flush=True)
    res = subprocess.run([cbin, "--config", str(cfg), "usage"], env=_colab_env(profile), timeout=180)
    return {"ok": res.returncode == 0, "profile": profile, "config": str(cfg), "exit_code": res.returncode}


def cmd_status(profile: str) -> dict[str, Any]:
    cbin = find_colab_bin()
    if not cbin:
        return {
            "ok": False,
            "error": "colab_cli_not_installed",
            "install_hint": "pip install --no-cache-dir google-colab-cli",
        }
    profiles = ["main", "lab"] if profile == "all" else [profile]
    ver = subprocess.run([cbin, "version"], text=True, capture_output=True, timeout=15, env=_colab_env())
    out: dict[str, Any] = {
        "ok": True,
        "colab_bin": cbin,
        "version": (ver.stdout or ver.stderr).strip(),
        "profiles": {},
    }
    for prof in profiles:
        cfg = profile_config_path(prof)
        usage = subprocess.run(
            [cbin, "--config", str(cfg), "usage"],
            text=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=25,
            env=_colab_env(prof),
        )
        u_txt = (usage.stdout or usage.stderr).strip()
        needs_login = "authorization code" in u_txt.lower() or "enter the" in u_txt.lower() or "oauth" in u_txt.lower()
        if needs_login:
            out["profiles"][prof] = {
                "config": str(cfg),
                "logged_in": False,
                "next": f"omega colab login --profile {prof}",
            }
        else:
            sess = subprocess.run(
                [cbin, "--config", str(cfg), "sessions"],
                text=True,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=25,
                env=_colab_env(prof),
            )
            out["profiles"][prof] = {
                "config": str(cfg),
                "logged_in": usage.returncode == 0,
                "usage": u_txt,
                "sessions": (sess.stdout or sess.stderr).strip(),
            }
    return out


def cmd_stop(profile: str, session_name: str | None = None) -> dict[str, Any]:
    cbin = find_colab_bin()
    if not cbin:
        return {"ok": False, "error": "colab_cli_not_installed"}
    args = ["stop"]
    if session_name:
        args.extend(["-s", session_name])
    res = _run_colab(cbin, profile, args, timeout_s=45)
    usage = _run_colab(cbin, profile, ["usage"], timeout_s=25)
    return {
        "ok": res.returncode == 0,
        "profile": profile,
        "session": session_name or "default",
        "stop_output": (res.stdout or res.stderr).strip(),
        "usage": (usage.stdout or usage.stderr).strip(),
    }


def cmd_run(
    script_path: str,
    *,
    profile: str = "main",
    gpu: str = "T4",
    high_mem: bool = False,
    packages: list[str] | None = None,
    uploads: list[str] | None = None,
    downloads: list[str] | None = None,
    save_vault: str | None = None,
    timeout_s: int = 1800,
) -> dict[str, Any]:
    cbin = find_colab_bin()
    if not cbin:
        return {
            "ok": False,
            "error": "colab_cli_not_installed",
            "install_hint": "pip install --no-cache-dir google-colab-cli",
        }
    fp = Path(script_path).expanduser().resolve()
    if not fp.is_file():
        return {"ok": False, "error": f"script_not_found:{fp}"}
    if gpu not in VALID_GPUS:
        return {"ok": False, "error": f"invalid_gpu:{gpu}", "valid": list(VALID_GPUS)}

    t0 = time.time()
    need_session = bool(packages or uploads or downloads)
    session_name = f"omega-{int(t0)}"
    stopped = False
    exec_out = ""
    exec_err = ""
    exec_rc = -1
    downloaded_files: list[dict[str, str]] = []

    if not need_session:
        run_args = ["run", "--timeout", str(timeout_s)]
        if gpu != "none":
            run_args.extend(["--gpu", gpu])
        if high_mem:
            run_args.append("--high-mem")
        run_args.append(str(fp))
        res = _run_colab(cbin, profile, run_args, timeout_s=timeout_s)
        exec_rc = res.returncode
        exec_out = res.stdout or ""
        exec_err = res.stderr or ""
        stopped = True
    else:
        new_args = ["new", "-s", session_name]
        if gpu != "none":
            new_args.extend(["--gpu", gpu])
        if high_mem:
            new_args.append("--high-mem")
        try:
            prov = _run_colab(cbin, profile, new_args, timeout_s=180)
            if prov.returncode != 0:
                return {
                    "ok": False,
                    "stage": "provision",
                    "profile": profile,
                    "gpu": gpu,
                    "stderr": (prov.stderr or prov.stdout).strip(),
                }
            if packages:
                inst = _run_colab(cbin, profile, ["install", "-s", session_name, *packages], timeout_s=300)
                if inst.returncode != 0:
                    exec_err += f"\n[install failed] {inst.stderr or inst.stdout}"
            for spec in uploads or []:
                local_p, remote_p = spec.split(":", 1) if ":" in spec else (spec, Path(spec).name)
                local_resolved = str(Path(local_p).expanduser())
                _run_colab(cbin, profile, ["upload", "-s", session_name, local_resolved, remote_p], timeout_s=180)
            ex = _run_colab(
                cbin, profile, ["exec", "-s", session_name, "--timeout", str(timeout_s), "-f", str(fp)], timeout_s=timeout_s
            )
            exec_rc = ex.returncode
            exec_out = ex.stdout or ""
            exec_err = (exec_err + "\n" + (ex.stderr or "")).strip()
            for spec in downloads or []:
                remote_p, local_p = spec.split(":", 1) if ":" in spec else (spec, str(Path.cwd() / Path(spec).name))
                local_resolved = str(Path(local_p).expanduser())
                Path(local_resolved).parent.mkdir(parents=True, exist_ok=True)
                dl = _run_colab(cbin, profile, ["download", "-s", session_name, remote_p, local_resolved], timeout_s=180)
                downloaded_files.append({"remote": remote_p, "local": local_resolved, "ok": str(dl.returncode == 0)})
        finally:
            st = _run_colab(cbin, profile, ["stop", "-s", session_name], timeout_s=60)
            stopped = st.returncode == 0

    elapsed = round(time.time() - t0, 2)
    result: dict[str, Any] = {
        "ok": exec_rc == 0,
        "profile": profile,
        "gpu": gpu,
        "high_mem": high_mem,
        "script": str(fp),
        "exit_code": exec_rc,
        "elapsed_s": elapsed,
        "vm_stopped": stopped,
        "downloads": downloaded_files,
        "stdout_tail": exec_out[-2000:],
        "stderr_tail": exec_err[-1000:],
    }
    if save_vault:
        receipt_md = (
            f"# Colab Burst Receipt: {save_vault}\n\n"
            f"- Profile: `{profile}` | GPU: `{gpu}` | High-Mem: `{high_mem}`\n"
            f"- Script: `{fp}` | Exit: `{exec_rc}` | Elapsed: `{elapsed}s` | VM Stopped: `{stopped}`\n\n"
            f"## Output (tail)\n```text\n{exec_out[-3500:]}\n```\n"
        )
        if exec_err:
            receipt_md += f"\n## Stderr (tail)\n```text\n{exec_err[-1500:]}\n```\n"
        result["saved"] = _save_receipt(save_vault, receipt_md, mirror_vault=True)
    return result


def cmd_probe(profile: str = "main", gpus: list[str] | None = None) -> dict[str, Any]:
    cbin = find_colab_bin()
    if not cbin:
        return {"ok": False, "error": "colab_cli_not_installed"}
    tiers = gpus or ["T4", "L4", "A100"]
    probe_script = HOME / ".cache" / "omega_colab_probe.py"
    probe_script.parent.mkdir(parents=True, exist_ok=True)
    probe_script.write_text(
        "import subprocess\n"
        "r = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total', '--format=csv,noheader'], "
        "text=True, capture_output=True)\n"
        "print(r.stdout.strip() or r.stderr.strip())\n",
        encoding="utf-8",
    )
    report: dict[str, Any] = {"ok": True, "profile": profile, "tiers": {}}
    for tier in tiers:
        r = cmd_run(str(probe_script), profile=profile, gpu=tier, timeout_s=120)
        report["tiers"][tier] = {
            "ok": r.get("ok", False),
            "gpu_info": (r.get("stdout_tail") or "").strip(),
            "error": (r.get("stderr_tail") or r.get("error") or "").strip()[:240],
            "elapsed_s": r.get("elapsed_s"),
        }
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="omega colab", description="OMEGA Colab burst GPU runner (auto-teardown)")
    sub = ap.add_subparsers(dest="action", required=True)

    p_lg = sub.add_parser("login", help="Interactive Google OAuth sign-in for a Colab profile")
    p_lg.add_argument("--profile", default="main")

    p_st = sub.add_parser("status", help="Show colab CLI version, balance, and active sessions")
    p_st.add_argument("--profile", default="all")

    p_run = sub.add_parser("run", help="Run a local Python script on Colab GPU with guaranteed teardown")
    p_run.add_argument("script")
    p_run.add_argument("--profile", default="main")
    p_run.add_argument("--gpu", default="T4", choices=list(VALID_GPUS))
    p_run.add_argument("--high-mem", action="store_true")
    p_run.add_argument("--pkg", action="append", default=[])
    p_run.add_argument("--upload", action="append", default=[])
    p_run.add_argument("--download", action="append", default=[])
    p_run.add_argument("--save-vault", default=None)
    p_run.add_argument("--timeout", type=int, default=1800)

    p_pr = sub.add_parser("probe", help="Test which GPU tiers allocate on an account")
    p_pr.add_argument("--profile", default="main")
    p_pr.add_argument("--gpu", action="append", dest="gpus")

    p_sp = sub.add_parser("stop", help="Stop an active Colab session and print remaining balance")
    p_sp.add_argument("--profile", default="main")
    p_sp.add_argument("-s", "--session", default=None)

    args = ap.parse_args(argv)
    if args.action == "login":
        res = cmd_login(args.profile)
    elif args.action == "status":
        res = cmd_status(args.profile)
    elif args.action == "run":
        res = cmd_run(
            args.script,
            profile=args.profile,
            gpu=args.gpu,
            high_mem=args.high_mem,
            packages=args.pkg,
            uploads=args.upload,
            downloads=args.download,
            save_vault=args.save_vault,
            timeout_s=args.timeout,
        )
    elif args.action == "probe":
        res = cmd_probe(profile=args.profile, gpus=args.gpus)
    elif args.action == "stop":
        res = cmd_stop(args.profile, session_name=args.session)
    else:
        res = {"ok": False, "error": f"unknown_action:{args.action}"}

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
