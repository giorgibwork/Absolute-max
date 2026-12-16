# Omega Core Audit Report — Cognitive Kernel, Critic, Power Tools, Obsidian, CLI, v21 Brain

**Audit Scope:** 6 files in `/data/user/0/ai.antigem/files/home/projects/Absolute-max/omega_core/`
- cognitive_kernel.py
- critic.py
- power_tools.py
- obsidian.py
- cli.py
- v21_brain.py

**Audit Criteria:** Unclosed file handles / ResourceWarnings, literal /tmp paths, missing timeouts, bare except, broken CLI subcommands, cross-module wiring mismatches.

---

## Bugs Found

### Bug 1: `power_tools.py:573` — Bare `open()` without context manager (ResourceWarning)
- **Severity:** P2
- **Root cause:** `open(pyvenv_cfg, encoding="utf-8", errors="ignore").read()` opens a file without `with`, so the file handle may not be properly closed if an exception occurs or during garbage collection.
- **Exact code:** `if os.path.isfile(pyvenv_cfg) and "include-system-site-packages = true" in open(pyvenv_cfg, encoding="utf-8", errors="ignore").read().lower():`
- **Fix:** Wrap in `with` statement:
  ```python
  with open(pyvenv_cfg, encoding="utf-8", errors="ignore") as _f:
      "include-system-site-packages = true" in _f.read().lower()
  ```

### Bug 2: `power_tools.py:678` — Bare `open()` without context manager (ResourceWarning)
- **Severity:** P2
- **Root cause:** `open(bk_fail, encoding="utf-8").read()` opens a file without `with`, risking ResourceWarning on garbage collection.
- **Exact code:** `bk_err = json.loads(open(bk_fail, encoding="utf-8").read())`
- **Fix:** Wrap in `with` statement:
  ```python
  with open(bk_fail, encoding="utf-8") as _f:
      bk_err = json.loads(_f.read())
  ```

### Bug 3: `power_tools.py:688` — Bare `open()` without context manager (ResourceWarning)
- **Severity:** P2
- **Root cause:** `open(oe, encoding="utf-8", errors="ignore").read()` opens a file without `with`.
- **Exact code:** `omega_env_has = "AGY_CLI_AUTO_COMPACT_OVERRIDE" in open(oe, encoding="utf-8", errors="ignore").read()`
- **Fix:** Wrap in `with` statement:
  ```python
  with open(oe, encoding="utf-8", errors="ignore") as _f:
      omega_env_has = "AGY_CLI_AUTO_COMPACT_OVERRIDE" in _f.read()
  ```

### Bug 4: `power_tools.py:698` — Bare `open()` without context manager (ResourceWarning)
- **Severity:** P2
- **Root cause:** `open(os.path.join(HOME, ".omega_env"), encoding="utf-8", errors="ignore").read()` opens a file without `with`.
- **Exact code:** `oe_txt = open(os.path.join(HOME, ".omega_env"), encoding="utf-8", errors="ignore").read()`
- **Fix:** Wrap in `with` statement:
  ```python
  with open(os.path.join(HOME, ".omega_env"), encoding="utf-8", errors="ignore") as _f:
      oe_txt = _f.read()
  ```

### Bug 5: `cli.py:605` — Passthrough dispatch condition bypasses argparse help for `build -h`
- **Severity:** P1
- **Root cause:** The condition `or raw[0] == "build"` in the passthrough dispatch check causes `omega build -h` to enter the passthrough dispatch instead of falling through to argparse, which properly handles `-h`/`--help`. This means `omega build -h` does not show help.
- **Exact code:** `if raw and raw[0] in _PASSTHROUGH_DISPATCH and (len(raw) == 1 or raw[1] not in ("-h", "--help") or raw[0] == "build"):`
- **Fix:** Remove `or raw[0] == "build"` from the condition:
  ```python
  if raw and raw[0] in _PASSTHROUGH_DISPATCH and (len(raw) == 1 or raw[1] not in ("-h", "--help")):
  ```
  This allows `omega build -h` to fall through to `parser = build_parser()` where argparse handles `--help` natively. The `omega build` (no args) case still works because `len(raw) == 1` is True.

---

## Files Checked — Pattern Summary

| Pattern | cognitive_kernel.py | critic.py | power_tools.py | obsidian.py | cli.py | v21_brain.py |
|---|---|---|---|---|---|---|
| Bare `open()` without `with` | ✅ None found | ✅ None found | ❌ 4 occurrences (P2) | ✅ None found | ✅ None found | ✅ None found |
| Literal `/tmp` paths | ✅ None found | ✅ None found | ✅ None found | ✅ None found | ✅ None found | ✅ None found |
| Missing timeouts (subprocess/urlopen) | ✅ None found | ✅ All have timeouts | ✅ All have timeouts | ✅ None found | ✅ All have timeouts | ✅ All have timeouts |
| Bare `except:` | ✅ None found | ✅ None found | ✅ None found | ✅ None found | ✅ None found | ✅ None found |
| Broken CLI subcommands | ✅ N/A | ✅ N/A | ✅ N/A | ✅ N/A | ❌ 1 issue (P1) | ✅ N/A |
| Cross-module wiring mismatches | ✅ None found | ✅ None found | ✅ None found | ✅ None found | ✅ None found | ✅ None found |

---

## Verdict

**VERDICT=FAIL** — 5 bugs found across 2 files:
- 4 P2 ResourceWarning risks from bare `open()` calls in `power_tools.py` (lines 573, 678, 688, 698)
- 1 P1 usability bug in `cli.py:605` where `omega build -h` bypasses argparse help

All bugs are fixable with minimal, targeted changes. No bugs were found in `cognitive_kernel.py`, `critic.py`, `obsidian.py`, or `v21_brain.py` regarding the specified patterns.