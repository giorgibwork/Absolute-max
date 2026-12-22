#!/usr/bin/env python3
"""Reusable Colab T4/L4 burst worker for Muse Glimmer 1.5 30B Uncensored GGUF.

Reads `/content/prompt.json` (`system`, `user`, `max_tokens`, `reasoning_budget`, `temperature`).
Writes plain text `/content/result.txt` (avoids colab download Jupytext JSON wrapping on .md).
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


def sh(cmd: str, *, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(cmd, shell=True, text=True, capture_output=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"cmd failed ({r.returncode}): {cmd}\n{r.stderr[-1200:]}")
    return r.stdout.strip()


def detect_gpu() -> tuple[str, int]:
    raw = sh("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits")
    first = raw.splitlines()[0].strip()
    name, mem_str = [p.strip() for p in first.split(",", 1)]
    return name, int(float(mem_str))


def ensure_llama_bin() -> str:
    subprocess.run(
        "command -v unzstd >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq zstd)",
        shell=True,
    )
    llama_bin = Path.home() / ".llama-app" / "llama"
    if not llama_bin.is_file():
        sh("curl -LsSf https://llama.app/install.sh | sh")
    if not llama_bin.is_file():
        llama_bin = Path.home() / ".local" / "bin" / "llama"
    if not llama_bin.is_file():
        raise RuntimeError("llama binary not found after install.sh")
    return str(llama_bin)


def download_model(repo: str, filename: str, dest_dir: Path, env: dict[str, str]) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / filename
    if target.is_file() and target.stat().st_size > 1_000_000_000:
        return target
    t_dl = time.time()
    url = f"https://huggingface.co/{repo}/resolve/main/{filename}"
    dl_script = (
        "from huggingface_hub import hf_hub_download; "
        f"print(hf_hub_download(repo_id={repo!r}, filename={filename!r}, local_dir={str(dest_dir)!r}))"
    )
    proc = subprocess.Popen(
        ["python3", "-c", dl_script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
    )
    while proc.poll() is None:
        time.sleep(10)
        sz = target.stat().st_size if target.is_file() else 0
        print(f"[download] {round(time.time() - t_dl, 0)}s elapsed, {round(sz / 1e9, 2)} GB", flush=True)
    _, err = proc.communicate()
    if proc.returncode != 0 or not target.is_file():
        sh(f"curl -L --fail -o {target} {url}", env=env)
    return target


def main() -> None:
    t0 = time.time()
    job = json.loads(Path("/content/prompt.json").read_text(encoding="utf-8"))
    system_prompt = job["system"]
    user_prompt = job["user"]
    max_tokens = int(job.get("max_tokens", 6144))
    reasoning_budget = int(job.get("reasoning_budget", 1536))
    temperature = float(job.get("temperature", 0.3))

    gpu_name, vram_mib = detect_gpu()
    quant = "Q4_K_M" if vram_mib >= 22000 else "IQ3_S"
    ctx = "65536" if vram_mib >= 22000 else "32768"
    repo = "aimlapi/Muse-Glimmer-1.5-30B-Uncensored-GGUF"
    filename = f"Muse-Glimmer-1.5-30B-Uncensored-{quant}.gguf"
    print(f"[gpu] {gpu_name} ({vram_mib} MiB) quant={quant} ctx={ctx} max={max_tokens} rbudget={reasoning_budget}", flush=True)

    env = os.environ.copy()
    env["HF_XET_HIGH_PERFORMANCE"] = "1"
    llama_bin = ensure_llama_bin()
    model_path = download_model(repo, filename, Path("/content/models"), env)

    cmd = [
        llama_bin, "serve", "-m", str(model_path),
        "-ngl", "99", "-c", ctx, "-ctk", "q4_0", "-ctv", "q4_0", "-fa", "on",
        "--reasoning-budget", str(reasoning_budget),
        "--host", "127.0.0.1", "--port", "8000",
    ]
    log_path = Path("/tmp/llama_glimmer_task.log")
    log_f = log_path.open("w", encoding="utf-8")
    srv = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT, text=True, env=env)
    stop_hb = threading.Event()
    threading.Thread(target=lambda: [print(f"[alive] +{round(time.time()-t0,0)}s", flush=True) for _ in iter(lambda: not stop_hb.wait(15), False)], daemon=True).start()
    try:
        t_wait = time.time()
        while time.time() - t_wait < 240:
            if srv.poll() is not None:
                log_f.flush()
                raise RuntimeError(f"llama serve exited ({srv.returncode}):\n{log_path.read_text()[-1500:]}")
            try:
                with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=2) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(2)

        with urllib.request.urlopen("http://127.0.0.1:8000/v1/models", timeout=10) as mresp:
            mdata = json.loads(mresp.read().decode("utf-8"))
        model_id = (mdata.get("data") or [{"id": filename}])[0]["id"]

        payload = {
            "model": model_id,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        req = urllib.request.Request(
            "http://127.0.0.1:8000/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        t_gen = time.time()
        content_parts, reasoning_parts = [], []
        timings = {}
        chunks = 0
        with urllib.request.urlopen(req, timeout=180) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    ev = json.loads(body)
                except Exception:
                    continue
                if isinstance(ev.get("timings"), dict):
                    timings = ev["timings"]
                choices = ev.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    if delta.get("content"):
                        content_parts.append(delta["content"])
                    if delta.get("reasoning_content"):
                        reasoning_parts.append(delta["reasoning_content"])
                chunks += 1
                if chunks % 200 == 0:
                    print(f"[stream] chunks={chunks} content_chars={sum(len(x) for x in content_parts)} reason_chars={sum(len(x) for x in reasoning_parts)}", flush=True)
        gen_s = round(time.time() - t_gen, 2)
        content = "".join(content_parts).strip()
        reasoning = "".join(reasoning_parts).strip()
        final_text = content if len(content) >= 500 else (reasoning + ("\n\n---\n\n" + content if content else ""))
        tok_s = round(float(timings.get("predicted_per_second") or (chunks / max(gen_s, 1e-6))), 2)
        prompt_tok_s = round(float(timings.get("prompt_per_second") or 0), 2)
        vram_peak = sh("nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader")

        header = (
            f"# Muse Glimmer 1.5 30B Uncensored Output\n\n"
            f"- GPU: `{gpu_name}` (`{vram_peak}`) | Quant: `{quant}` | Context: `{ctx}`\n"
            f"- Prompt: `{prompt_tok_s} tok/s` | Decode: `{tok_s} tok/s` | Gen: `{gen_s}s` | Total: `{round(time.time() - t0, 1)}s`\n\n"
        )
        Path("/content/result.txt").write_text(header + final_text + "\n", encoding="utf-8")
        print(f"[done] gen={gen_s}s decode={tok_s}tok/s vram={vram_peak} chars={len(final_text)}", flush=True)
    finally:
        stop_hb.set()
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except Exception:
            srv.kill()
        log_f.close()


if __name__ == "__main__":
    main()
