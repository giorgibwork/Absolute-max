# Toolchain Substitutions — Absolute-max on AntiGem/Termux (Android 16, aarch64, Bionic)

Measured 2026-12-01. All preferred doctrine tools probed; substitutions documented here.

## WORKS: uv (package manager) — static musl build

The official installer has no `aarch64-linux-android` target, and rustup panics on Android.
**Solution:** the static musl build (`uv-aarch64-unknown-linux-musl`) runs on Bionic since it's fully static:

```bash
curl -LsSf -o /tmp/uv.tar.gz https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-unknown-linux-musl.tar.gz
tar -xzf /tmp/uv.tar.gz -C /tmp
cp /tmp/uv-aarch64-unknown-linux-musl/uv ~/.local/bin/uv
cp /tmp/uv-aarch64-unknown-linux-musl/uvx ~/.local/bin/uvx
```

`uv 0.13.10 (aarch64-unknown-linux-musl)` — installed at `~/.local/bin/uv` and `~/.local/bin/uvx`.

**Caveat:** uv's musl build cannot resolve DNS on Android (Bionic), so `uv pip install` fails.
Workaround: create venv with uv, bootstrap pip with `python -m ensurepip`, install packages with pip:

```bash
uv venv .venv --python /data/user/0/ai.antigem/files/usr/bin/python3
.venv/bin/python -m ensurepip
.venv/bin/python -m pip install httpx beautifulsoup4 trafilatura lxml
```

**Verified working:** `Absolute-max/.venv` (uv-created, Python 3.14.10, pip 26.2.2). Installed: `httpx 0.29.0`, `beautifulsoup4 4.15.0`, `trafilatura 2.4.0`, `lxml 6.2.1`.

## Blocked: orjson (Scrapling dependency)

orjson requires maturin (Rust) to build — same blocker as uv.

**Substitution:** Scrapling's documented fallback stack — `httpx` + `bs4` + `trafilatura` — installed in `.venv`.

## Installed via `pkg` (replacing missing doctrine tools)

| Doctrine tool | Substitute | Status |
|---|---|---|
| `rg` (ripgrep) | `ripgrep` 16.0.0 | ✅ `pkg install ripgrep` |
| `fd` | `fd` 10.5.2 | ✅ `pkg install fd` |
| `jq` | `jq` 1.8.2 | ✅ `pkg install jq` |
| `sqlite3` CLI | `sqlite` 3.54.1-2 | ✅ `pkg install sqlite` |
| `hyperfine` | `hyperfine` 2.0.0 | ✅ `pkg install hyperfine` |
| `ruff` | `ruff` 0.17.6 | ✅ `pkg install ruff` |
| `uv` | static musl binary (works) | ✅ `uv 0.13.10` at `~/.local/bin/uv`; pip bootstrapped for installs |
| `just`/`make` | `make` (already present) | ✅ `make` at `$PREFIX/bin/make` |

## Native C binaries

`omega-fast` and `omega-statusline` built with `clang` (Termux `clang/stable 21.1.8-3`) and installed to `~/.local/bin/`.

Makefile patched so `make install` no longer clobbers the Python `omega` CLI symlink with the C `omega-fast` binary.
