#!/usr/bin/env python3
"""Native ARM64 Android Camoufox Tier-2 headless browser engine (Juggler pipe).

Built for Termux/Android (non-root, no proot, $0 spend) using the patches from
Thr45hx/camoufox-termux-native:
  1. fix_relr.py             — normalizes libxul.so RELR tags + GLIBC_ABI_DT_RELR
  2. patch_glibc_seccomp.py  — NOPs set_robust_list + rseq stub in private glibc
  3. patch_libc_resolv.py    — redirects /etc/resolv.conf -> /sdcard/res.conf
  4. Pure-Python ELF64 DT_NEEDED closure + Debian bookworm arm64 .deb extractor

Runtime lifecycle:
  - Lazy start: camoufox-bin is NOT launched until the first Tier-2 escalation.
  - Idle auto-shutdown: hard-clamped <= 180s (default 150s) terminates and reaps
    the entire browser process group so idle CPU ~0% and RAM ~0 MB.
  - Zero Node/Playwright/npm dependencies: speaks Playwright's \\0-delimited
    Juggler JSON protocol directly over fd 3 (in) / fd 4 (out).
"""
from __future__ import annotations

import atexit
import contextlib
import gzip
import hashlib
import io
import json
import lzma
import os
import select
import shutil
import signal
import struct
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

CAMOUFOX_ROOT = Path(os.environ.get("OMEGA_CAMOUFOX_DIR") or (Path.home() / "browsers" / "camoufox"))
CAMOUFOX_RELEASE_URL = os.environ.get(
    "OMEGA_CAMOUFOX_URL",
    "https://github.com/daijro/camoucat/releases/download/v150.0.2-beta.25/camoufox-150.0.2-alpha.25-lin.arm64.zip",
)
CAMOUFOX_RELEASE_SHA256 = os.environ.get(
    "OMEGA_CAMOUFOX_SHA256",
    "b2870af8cd99721d41bd48f0cce0f949449ab75364b80ee3d389bd35953ea213",
)
THR45HX_RAW_BASE = "https://raw.githubusercontent.com/Thr45hx/camoufox-termux-native/main"
THR45HX_SCRIPTS = (
    ("fix_relr.py", f"{THR45HX_RAW_BASE}/fix_relr.py"),
    ("patch_glibc_seccomp.py", f"{THR45HX_RAW_BASE}/patch_glibc_seccomp.py"),
    ("patch_libc_resolv.py", f"{THR45HX_RAW_BASE}/patch_libc_resolv.py"),
    ("juggler_probe.py", f"{THR45HX_RAW_BASE}/tools/juggler_probe.py"),
)

DEBIAN_MIRROR = os.environ.get("OMEGA_DEBIAN_MIRROR", "https://deb.debian.org/debian")
DEBIAN_SUITES = ("bookworm", "bookworm-updates")
SEED_DEBIAN_PACKAGES = (
    "libc6",
    "libgcc-s1",
    "libstdc++6",
    "libgtk-3-0",
    "libglib2.0-0",
    "libdbus-1-3",
    "libdbus-glib-1-2",
    "libx11-6",
    "libx11-xcb1",
    "libxcb1",
    "libxcb-shm0",
    "libxcb-render0",
    "libxext6",
    "libxrender1",
    "libxfixes3",
    "libxdamage1",
    "libxcomposite1",
    "libxrandr2",
    "libxcursor1",
    "libxi6",
    "libxtst6",
    "libasound2",
    "libfontconfig1",
    "libfreetype6",
    "libpango-1.0-0",
    "libpangocairo-1.0-0",
    "libpangoft2-1.0-0",
    "libcairo2",
    "libcairo-gobject2",
    "libgdk-pixbuf-2.0-0",
    "libatk1.0-0",
    "libatk-bridge2.0-0",
    "libatspi2.0-0",
    "libepoxy0",
    "libwayland-client0",
    "libwayland-cursor0",
    "libwayland-egl1",
    "libxkbcommon0",
    "libdrm2",
    "libgbm1",
    "libnspr4",
    "libnss3",
    "zlib1g",
    "libexpat1",
    "libuuid1",
    "libharfbuzz0b",
    "libfribidi0",
    "libpixman-1-0",
    "libpng16-16",
    "libjpeg62-turbo",
    "libwebp7",
    "libthai0",
    "libdatrie1",
    "libgraphite2-3",
    "libbrotli1",
    "libbz2-1.0",
    "liblzma5",
    "libzstd1",
    "libpcre2-8-0",
    "libffi8",
    "libmount1",
    "libblkid1",
    "libselinux1",
    "libsystemd0",
    "libcap2",
    "libgcrypt20",
    "libgpg-error0",
    "liblz4-1",
    "libxau6",
    "libxdmcp6",
    "libbsd0",
    "libmd0",
    "libcups2",
    "libgssapi-krb5-2",
    "libkrb5-3",
    "libk5crypto3",
    "libcom-err2",
    "libkrb5support0",
    "libkeyutils1",
    "libavahi-common3",
    "libavahi-client3",
    "libgnutls30",
    "libp11-kit0",
    "libidn2-0",
    "libunistring2",
    "libtasn1-6",
    "libnettle8",
    "libhogweed6",
    "libgmp10",
    "libcolord2",
    "liblcms2-2",
    "libxml2",
    "libicu72",
    "libsqlite3-0",
    "libepoxy0",
    "libpci3",
    "libudev1",
    "libxt6",
    "libsm6",
    "libice6",
)

# Max idle time is strictly clamped to <= 180 seconds (3 minutes).
MAX_IDLE_TIMEOUT_S = 180.0
ESCALATE_HTTP_STATUSES = frozenset({403, 429, 503})
ESCALATE_BLOCK_REASONS = frozenset({
    "http_403",
    "http_429",
    "http_503",
    "cloudflare_challenge",
    "captcha_wall",
    "empty_or_thin_shell",
    "login_or_js_wall",
})

_UA_DOWNLOAD = "Mozilla/5.0 (Linux; Android 15) OmegaCamoufoxSetup/1.0"


def _clamp_idle_timeout(val: float | None = None) -> float:
    raw = os.environ.get("OMEGA_CAMOUFOX_IDLE_S", "150") if val is None else str(val)
    try:
        parsed = float(raw)
    except (TypeError, ValueError):
        parsed = 150.0
    return max(1.0, min(MAX_IDLE_TIMEOUT_S, parsed))


def should_escalate_to_tier2(
    status: int,
    block_reason: str = "",
    *,
    useful: bool | None = None,
) -> tuple[bool, str]:
    """Return (escalate, reason) ONLY for 403/429/503 or bot-wall/empty-JS-shell."""
    if status in ESCALATE_HTTP_STATUSES:
        return True, f"http_{status}"
    br = str(block_reason or "").strip().lower()
    if br in ESCALATE_BLOCK_REASONS:
        return True, br
    if useful is False and br.startswith(("cloudflare", "captcha", "empty_or_thin", "login_or_js")):
        return True, br
    return False, ""


def _read_rss_kb(pid: int) -> int:
    try:
        txt = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="ignore")
        for line in txt.splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1])
    except OSError:
        pass
    return 0


def _read_tree_rss_kb(root_pid: int) -> int:
    """Sum RSS of root_pid and any child processes in the same process group."""
    total = _read_rss_kb(root_pid)
    try:
        pgid = os.getpgid(root_pid)
    except OSError:
        return total
    seen = {root_pid}
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid in seen:
                continue
            try:
                if os.getpgid(pid) == pgid:
                    seen.add(pid)
                    total += _read_rss_kb(pid)
            except OSError:
                continue
    except OSError:
        pass
    return total


def _camoufox_paths(root: Path | None = None) -> dict[str, Path]:
    base = Path(root) if root is not None else CAMOUFOX_ROOT
    return {
        "root": base,
        "run_bin": base / "run-bin",
        "bin": base / "run-bin" / "camoufox-bin",
        "libxul": base / "run-bin" / "libxul.so",
        "debian_lib": base / "debian-lib",
        "ld": base / "debian-lib" / "ld-linux-aarch64.so.1",
        "libc": base / "debian-lib" / "libc.so.6",
        "scripts": base / "scripts",
        "home": base / "home",
        "tmp": base / "tmp",
        "fontconfig": base / "fontconfig" / "linux",
        "wrapper": base / "camoufox-native.sh",
        "state": base / "state",
        "pid_file": base / "state" / "camoufox.pid",
        "cache": base / "cache",
    }


def _camoufox_env(paths: dict[str, Path]) -> dict[str, str]:
    """Build clean glibc environment (dropping Bionic LD_PRELOAD)."""
    for k in ("home", "tmp", "fontconfig", "state"):
        paths[k].mkdir(parents=True, exist_ok=True)
    lib_path = f"{paths['run_bin']}:{paths['debian_lib']}"
    gl_lib = paths["root"] / "gl-lib"
    if gl_lib.is_dir():
        lib_path = f"{lib_path}:{gl_lib}"
    return {
        "HOME": str(paths["home"]),
        "TMPDIR": str(paths["tmp"]),
        "XDG_RUNTIME_DIR": str(paths["tmp"]),
        "FONTCONFIG_PATH": str(paths["fontconfig"]),
        "MOZ_DISABLE_CONTENT_SANDBOX": "1",
        "MOZ_DISABLE_GMP_SANDBOX": "1",
        "MOZ_DISABLE_RDD_SANDBOX": "1",
        "MOZ_DISABLE_SOCKET_PROCESS_SANDBOX": "1",
        "MOZ_ENABLE_WAYLAND": "0",
        "NO_AT_BRIDGE": "1",
        "LD_LIBRARY_PATH": lib_path,
        "PATH": os.environ.get("PATH") or "/data/user/0/ai.antigem/files/usr/bin",
        "LANG": "C",
        "LC_ALL": "C",
    }


def _ensure_shm_dir() -> dict[str, Any]:
    """Ensure /sdcard/shm exists for patched Debian glibc shm_open."""
    shm_path = Path("/sdcard/shm")
    try:
        shm_path.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "path": str(shm_path)}
    except OSError as exc:
        return {"ok": False, "path": str(shm_path), "error": str(exc)}


def patch_libxul_elfhack_double_relr(libxul_path: Path) -> dict[str, Any]:
    """Skip Mozilla elfhack RELR self-relocator in DT_INIT after fix_relr.py.

    On Camoufox 150.0.2-beta.25 + Debian glibc 2.36, normalizing 0x0800002{3,4,5}
    causes glibc to apply DT_RELR AND relocate d_ptr inside .dynamic, so running
    DT_INIT's elfhack loop adds the load base a second time (SIGSEGV).
    """
    data = libxul_path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return {"ok": False, "error": "not_elf64_le"}
    e_phoff = struct.unpack_from("<Q", data, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    loads = []
    dyn_off = dyn_sz = 0
    for i in range(e_phnum):
        pt, _pf, po, pv, _pp, pfs, _pms, _pa = struct.unpack_from("<IIQQQQQQ", data, e_phoff + i * e_phentsize)
        if pt == 1:
            loads.append((po, pv, pfs))
        elif pt == 2:
            dyn_off, dyn_sz = po, pfs
    dt_init_va = None
    if dyn_off:
        for pos in range(dyn_off, dyn_off + dyn_sz, 16):
            tag, val = struct.unpack_from("<qQ", data, pos)
            if tag == 0:
                break
            if tag == 12:  # DT_INIT
                dt_init_va = val
                break
    if dt_init_va is None:
        return {"ok": True, "changed": False, "reason": "no_dt_init"}
    init_off = None
    for loff, lva, lfsz in loads:
        if lva <= dt_init_va < lva + lfsz:
            init_off = loff + (dt_init_va - lva)
            break
    if init_off is None:
        return {"ok": False, "error": "dt_init_unmapped"}
    # Signature check: DT_INIT + 0x54 is `and x10, x10, #0xfffffffff7ffffff` (0x9264f94a)
    sig = struct.unpack_from("<I", data, init_off + 0x54)[0]
    if sig != 0x9264F94A:
        return {"ok": True, "changed": False, "reason": f"no_elfhack_sig:{sig:#x}"}
    patch_pos = init_off + 0x24
    cur = struct.unpack_from("<I", data, patch_pos)[0]
    # Branch from DT_INIT+0x24 to register-restore epilogue at DT_INIT+0x1f8 (tail-calls original init).
    branch_insn = 0x14000000 | (((0x1F8 - 0x24) // 4) & 0x03FFFFFF)
    if cur == branch_insn:
        return {"ok": True, "changed": False, "reason": "already_patched"}
    if cur != 0xF943AD0A:
        return {"ok": False, "error": f"unexpected_insn_at_dt_init_24:{cur:#x}"}
    with libxul_path.open("r+b") as f:
        f.seek(patch_pos)
        f.write(struct.pack("<I", branch_insn))
    return {"ok": True, "changed": True, "file_offset": hex(patch_pos), "insn": hex(branch_insn)}


def patch_libc_dev_shm(libc_path: Path) -> dict[str, Any]:
    """Redirect glibc shm_open prefix /dev/shm/ -> /sdcard/shm/ (16B in-place)."""
    old = b"/dev/shm/\x00\x00\x00\x00\x00\x00\x00"
    new = b"/sdcard/shm/\x00\x00\x00\x00"
    raw = bytearray(libc_path.read_bytes())
    if new in raw and old not in raw:
        return {"ok": True, "changed": False, "reason": "already_patched"}
    idx = raw.find(old)
    if idx < 0:
        return {"ok": False, "error": "dev_shm_slot_not_found"}
    bak = libc_path.with_suffix(".6.pre_shm")
    if not bak.is_file():
        shutil.copy2(libc_path, bak)
    raw[idx : idx + 16] = new
    libc_path.write_bytes(bytes(raw))
    return {"ok": True, "changed": True, "offset": hex(idx)}


def _ensure_resolv_conf() -> dict[str, Any]:
    """Ensure /sdcard/res.conf exists for patched Debian glibc DNS resolution."""
    res_path = Path("/sdcard/res.conf")
    if res_path.is_file() and res_path.stat().st_size > 0:
        return {"ok": True, "path": str(res_path), "created": False}
    try:
        res_path.write_text(
            "nameserver 1.1.1.1\nnameserver 8.8.8.8\nnameserver 8.8.4.4\n",
            encoding="utf-8",
        )
        return {"ok": True, "path": str(res_path), "created": True}
    except OSError as exc:
        return {"ok": False, "path": str(res_path), "error": str(exc)}


def _ensure_fontconfig(paths: dict[str, Path]) -> None:
    fc_dir = paths["fontconfig"]
    fc_dir.mkdir(parents=True, exist_ok=True)
    fc_file = fc_dir / "fonts.conf"
    if fc_file.is_file() and fc_file.stat().st_size > 0:
        return
    cache_dir = paths["home"] / ".cache" / "fontconfig"
    cache_dir.mkdir(parents=True, exist_ok=True)
    fc_file.write_text(
        f"""<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <dir>/system/fonts</dir>
  <dir>/product/fonts</dir>
  <cachedir>{cache_dir}</cachedir>
  <alias>
    <family>sans-serif</family>
    <prefer><family>Roboto</family><family>Noto Sans CJK SC</family></prefer>
  </alias>
  <alias>
    <family>serif</family>
    <prefer><family>Noto Serif</family><family>Noto Serif CJK SC</family></prefer>
  </alias>
  <alias>
    <family>monospace</family>
    <prefer><family>Droid Sans Mono</family></prefer>
  </alias>
</fontconfig>
""",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Pure-Python ELF64 inspection + PT_INTERP patching
# ---------------------------------------------------------------------------

def elf_read_info(path: Path) -> dict[str, Any]:
    """Parse ELF64 PT_INTERP and DT_NEEDED list in pure Python."""
    data = path.read_bytes()
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return {"is_elf64": False, "interp": None, "needed": []}
    e_phoff = struct.unpack_from("<Q", data, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    interp = None
    interp_loc = None
    loads: list[tuple[int, int, int, int, int]] = []  # (offset, vaddr, filesz, memsz, flags)
    dyn_off = 0
    dyn_sz = 0
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, p_flags, p_offset, p_vaddr, _p_paddr, p_filesz, p_memsz, _p_align = struct.unpack_from(
            "<IIQQQQQQ", data, off
        )
        if p_type == 1:  # PT_LOAD
            loads.append((p_offset, p_vaddr, p_filesz, p_memsz, p_flags))
        elif p_type == 3:  # PT_INTERP
            raw = data[p_offset : p_offset + p_filesz]
            interp = raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            interp_loc = (off, p_offset, p_filesz)
        elif p_type == 2:  # PT_DYNAMIC
            dyn_off, dyn_sz = p_offset, p_filesz

    def _vaddr_to_off(va: int) -> int | None:
        for loff, lvaddr, lfsz, _lmsz, _lf in loads:
            if lvaddr <= va < lvaddr + lfsz:
                return loff + (va - lvaddr)
        return None

    needed: list[str] = []
    if dyn_off and dyn_sz:
        strtab_va = None
        needed_offs: list[int] = []
        for pos in range(dyn_off, dyn_off + dyn_sz, 16):
            if pos + 16 > len(data):
                break
            d_tag, d_val = struct.unpack_from("<qQ", data, pos)
            if d_tag == 0:
                break
            if d_tag == 1:  # DT_NEEDED
                needed_offs.append(d_val)
            elif d_tag == 5:  # DT_STRTAB
                strtab_va = d_val
        if strtab_va is not None:
            strtab_off = _vaddr_to_off(strtab_va)
            if strtab_off is not None:
                for noff in needed_offs:
                    s = strtab_off + noff
                    end = data.find(b"\x00", s)
                    if 0 <= s < len(data) and end > s:
                        needed.append(data[s:end].decode("utf-8", errors="replace"))
    return {
        "is_elf64": True,
        "interp": interp,
        "interp_loc": interp_loc,
        "needed": needed,
    }


def patch_elf_interp(binary_path: Path, new_interp: str) -> dict[str, Any]:
    """Patch ELF64 PT_INTERP to point to new_interp without breaking segment layout.

    Strategy:
      1. If current PT_INTERP already matches -> no-op.
      2. If new_interp fits in the existing PT_INTERP slot -> overwrite in place.
      3. Else try zero-filled padding at the end of a read-only PT_LOAD segment
         (extending p_filesz/p_memsz within the existing page).
      4. Else repurpose a PT_NOTE header into a new page-aligned R PT_LOAD at EOF
         containing new_interp, and point PT_INTERP at that vaddr.
    """
    nb = new_interp.encode("utf-8") + b"\x00"
    data = bytearray(binary_path.read_bytes())
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return {"ok": False, "error": "not_elf64_le"}

    e_phoff = struct.unpack_from("<Q", data, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    interp_idx = -1
    interp_off = 0
    interp_sz = 0
    loads: list[tuple[int, int, int, int, int, int]] = []  # (idx, off, vaddr, filesz, memsz, flags)
    note_idx = -1
    max_vaddr_end = 0
    for i in range(e_phnum):
        ph = e_phoff + i * e_phentsize
        p_type, p_flags, p_offset, p_vaddr, _p_paddr, p_filesz, p_memsz, p_align = struct.unpack_from(
            "<IIQQQQQQ", data, ph
        )
        if p_type == 3:
            interp_idx = i
            interp_off, interp_sz = p_offset, p_filesz
        elif p_type == 1:
            loads.append((i, p_offset, p_vaddr, p_filesz, p_memsz, p_flags))
            end_va = p_vaddr + max(p_filesz, p_memsz)
            if end_va > max_vaddr_end:
                max_vaddr_end = end_va
        elif p_type == 4 and note_idx == -1:
            note_idx = i

    if interp_idx < 0:
        return {"ok": False, "error": "no_pt_interp"}

    cur = bytes(data[interp_off : interp_off + interp_sz]).split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    if cur == new_interp:
        return {"ok": True, "changed": False, "interp": cur, "strategy": "already_set"}

    def _update_interp_ph(new_off: int, new_va: int, new_sz: int) -> None:
        ph = e_phoff + interp_idx * e_phentsize
        struct.pack_into("<IIQQQQQQ", data, ph, 3, 4, new_off, new_va, new_va, new_sz, new_sz, 1)

    if len(nb) <= interp_sz:
        data[interp_off : interp_off + len(nb)] = nb
        data[interp_off + len(nb) : interp_off + interp_sz] = b"\x00" * (interp_sz - len(nb))
        ph = e_phoff + interp_idx * e_phentsize
        _pt, pf, po, pv, pp, _pfs, _pms, pa = struct.unpack_from("<IIQQQQQQ", data, ph)
        struct.pack_into("<IIQQQQQQ", data, ph, _pt, pf, po, pv, pp, len(nb), len(nb), pa)
        binary_path.write_bytes(bytes(data))
        return {"ok": True, "changed": True, "interp": new_interp, "strategy": "in_place"}

    # Check if any PT_LOAD has enough zero-filled slack before the next segment offset.
    loads_by_off = sorted(loads, key=lambda x: x[1])
    for idx_pos, (lidx, loff, lvaddr, lfsz, lmsz, lflags) in enumerate(loads_by_off):
        if lmsz > lfsz:
            continue  # BSS gap, unsafe to extend filesz into zero-initialized data
        next_off = loads_by_off[idx_pos + 1][1] if idx_pos + 1 < len(loads_by_off) else len(data)
        avail = next_off - (loff + lfsz)
        if avail >= len(nb):
            candidate = data[loff + lfsz : loff + lfsz + len(nb)]
            if all(b == 0 for b in candidate):
                new_off = loff + lfsz
                new_va = lvaddr + lfsz
                data[new_off : new_off + len(nb)] = nb
                lph = e_phoff + lidx * e_phentsize
                struct.pack_into(
                    "<IIQQQQQQ", data, lph, 1, lflags, loff, lvaddr, lvaddr, lfsz + len(nb), lmsz + len(nb),
                    struct.unpack_from("<Q", data, lph + 48)[0],
                )
                _update_interp_ph(new_off, new_va, len(nb))
                binary_path.write_bytes(bytes(data))
                return {"ok": True, "changed": True, "interp": new_interp, "strategy": "pt_load_slack"}

    # Repurpose PT_NOTE into a new page-aligned read-only PT_LOAD appended at EOF.
    if note_idx >= 0:
        page = 0x10000  # 64KB safe alignment for arm64 (4K/16K/64K kernels)
        file_end = len(data)
        pad = (page - (file_end % page)) % page
        new_off = file_end + pad
        new_va = ((max_vaddr_end + page - 1) // page) * page
        data.extend(b"\x00" * pad)
        data.extend(nb)
        # Round segment up to page boundary for cleanliness.
        seg_sz = len(nb)
        nph = e_phoff + note_idx * e_phentsize
        struct.pack_into("<IIQQQQQQ", data, nph, 1, 4, new_off, new_va, new_va, seg_sz, seg_sz, page)
        _update_interp_ph(new_off, new_va, seg_sz)
        binary_path.write_bytes(bytes(data))
        return {"ok": True, "changed": True, "interp": new_interp, "strategy": "pt_note_to_load"}

    return {"ok": False, "error": "no_space_for_interp"}


# ---------------------------------------------------------------------------
# Pure-Python .deb extraction + Debian bookworm arm64 resolver
# ---------------------------------------------------------------------------

def _download_file(url: str, dest: Path, *, timeout: int = 120) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": _UA_DOWNLOAD})
    total = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as out:  # noqa: S310
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            total += len(chunk)
    tmp.replace(dest)
    return total


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_deb_libs(deb_bytes: bytes, dest_dir: Path) -> list[str]:
    """Extract shared libraries + symlinks from a .deb archive in pure Python."""
    if not deb_bytes.startswith(b"!<arch>\n"):
        raise ValueError("invalid .deb ar magic")
    pos = 8
    data_tar_name = ""
    data_tar_bytes = b""
    while pos + 60 <= len(deb_bytes):
        hdr = deb_bytes[pos : pos + 60]
        pos += 60
        name = hdr[:16].decode("ascii", errors="ignore").strip().rstrip("/")
        size_s = hdr[48:58].decode("ascii", errors="ignore").strip()
        if not size_s.isdigit():
            break
        size = int(size_s)
        payload = deb_bytes[pos : pos + size]
        pos += size + (size % 2)
        if name.startswith("data.tar"):
            data_tar_name = name
            data_tar_bytes = payload
            break
    if not data_tar_bytes:
        raise ValueError("no data.tar.* found in .deb")

    if data_tar_name.endswith(".xz"):
        raw_tar = lzma.decompress(data_tar_bytes)
    elif data_tar_name.endswith(".gz"):
        raw_tar = gzip.decompress(data_tar_bytes)
    elif data_tar_name.endswith(".zst"):
        try:
            from compression import zstd  # type: ignore[attr-defined]

            raw_tar = zstd.decompress(data_tar_bytes)
        except Exception:
            proc = subprocess.run(
                ["zstd", "-dc"],
                input=data_tar_bytes,
                capture_output=True,
                timeout=30,
                check=True,
            )
            raw_tar = proc.stdout
    else:
        raw_tar = data_tar_bytes

    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    lib_prefixes = (
        "lib/aarch64-linux-gnu/",
        "usr/lib/aarch64-linux-gnu/",
        "lib/",
    )
    with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:") as tf:
        for member in tf.getmembers():
            nm = member.name.lstrip("./")
            rel = None
            for pref in lib_prefixes:
                if nm.startswith(pref):
                    cand = nm[len(pref):]
                    if "/" not in cand and cand:
                        rel = cand
                        break
            if not rel:
                continue
            # Keep only shared libraries and ld-linux loader.
            if ".so" not in rel:
                continue
            target_path = dest_dir / rel
            if member.issym():
                link_target = os.path.basename(member.linkname)
                if not link_target or link_target == rel:
                    continue
                if target_path.exists() and not target_path.is_symlink():
                    continue
                if target_path.is_symlink():
                    target_path.unlink()
                target_path.symlink_to(link_target)
                extracted.append(rel)
            elif member.islnk():
                src_name = os.path.basename(member.linkname)
                src_p = dest_dir / src_name
                if src_p.exists() and src_p.resolve() != target_path.resolve():
                    shutil.copy2(src_p, target_path)
                    extracted.append(rel)
            elif member.isfile():
                fobj = tf.extractfile(member)
                if fobj is None:
                    continue
                if target_path.is_symlink():
                    target_path.unlink()
                target_path.write_bytes(fobj.read())
                mode = 0o755 if (rel.startswith("ld-linux") or (member.mode & 0o111)) else 0o644
                target_path.chmod(mode)
                extracted.append(rel)
    return extracted


def _load_debian_packages(cache_dir: Path) -> dict[str, str]:
    """Return {package_name: relative_deb_url} for Debian bookworm arm64."""
    pkg_map: dict[str, str] = {}
    for suite in DEBIAN_SUITES:
        gz_path = cache_dir / f"Packages_{suite}_arm64.gz"
        if not gz_path.is_file() or gz_path.stat().st_size < 1000:
            url = f"{DEBIAN_MIRROR}/dists/{suite}/main/binary-arm64/Packages.gz"
            with contextlib.suppress(Exception):
                _download_file(url, gz_path, timeout=90)
        if not gz_path.is_file():
            continue
        raw = gzip.decompress(gz_path.read_bytes()).decode("utf-8", errors="replace")
        cur_pkg = ""
        cur_file = ""
        for line in raw.splitlines():
            if not line.strip():
                if cur_pkg and cur_file:
                    pkg_map[cur_pkg] = cur_file
                cur_pkg = ""
                cur_file = ""
            elif line.startswith("Package: "):
                cur_pkg = line[9:].strip()
            elif line.startswith("Filename: "):
                cur_file = line[10:].strip()
        if cur_pkg and cur_file:
            pkg_map[cur_pkg] = cur_file
    return pkg_map


def _load_debian_contents(cache_dir: Path) -> dict[str, str]:
    """Map shared library basename -> Debian package name from Contents-arm64.gz."""
    c_path = cache_dir / "Contents_bookworm_arm64.gz"
    if not c_path.is_file() or c_path.stat().st_size < 1000:
        url = f"{DEBIAN_MIRROR}/dists/bookworm/main/Contents-arm64.gz"
        with contextlib.suppress(Exception):
            _download_file(url, c_path, timeout=120)
    so_to_pkg: dict[str, str] = {}
    if not c_path.is_file():
        return so_to_pkg
    raw = gzip.decompress(c_path.read_bytes()).decode("utf-8", errors="replace")
    for line in raw.splitlines():
        if ".so" not in line:
            continue
        parts = line.rsplit(None, 1)
        if len(parts) != 2:
            continue
        fpath, pkgs = parts
        if not fpath.startswith(("lib/aarch64-linux-gnu/", "usr/lib/aarch64-linux-gnu/", "lib/")):
            continue
        base = os.path.basename(fpath)
        if base in so_to_pkg or "/" not in fpath:
            continue
        first_pkg = pkgs.split(",", 1)[0].rsplit("/", 1)[-1].strip()
        if first_pkg:
            so_to_pkg[base] = first_pkg
    return so_to_pkg


def _find_missing_dt_needed(run_bin_dir: Path, debian_lib_dir: Path) -> list[str]:
    """Scan camoufox-bin + .so files in run-bin and debian-lib for missing DT_NEEDED libs."""
    present: set[str] = set()
    scan_files: list[Path] = []
    for d in (run_bin_dir, debian_lib_dir):
        if not d.is_dir():
            continue
        for entry in d.iterdir():
            if entry.is_file() or entry.is_symlink():
                present.add(entry.name)
                if entry.name == "camoufox-bin" or ".so" in entry.name:
                    scan_files.append(entry)
    missing: set[str] = set()
    for fp in scan_files:
        if not fp.is_file():
            continue
        with contextlib.suppress(Exception):
            info = elf_read_info(fp)
            for req in info.get("needed") or ():
                if req not in present:
                    missing.add(req)
    # Ignore optional/GPU/system-only libs that break nothing headless.
    return sorted(missing)


def _fetch_helper_scripts(paths: dict[str, Path]) -> list[str]:
    paths["scripts"].mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    for name, url in THR45HX_SCRIPTS:
        dst = paths["scripts"] / name
        if not dst.is_file() or dst.stat().st_size < 200:
            _download_file(url, dst, timeout=45)
        saved.append(str(dst))
    return saved


def _write_wrapper_script(paths: dict[str, Path]) -> Path:
    prefix = os.environ.get("PREFIX") or "/data/user/0/ai.antigem/files/usr"
    bash_bin = shutil.which("bash") or f"{prefix}/bin/bash"
    script = f"""#!{bash_bin}
set -euo pipefail
CF="{paths['root']}"
RUN="$CF/run-bin"
LIB="$CF/debian-lib"
BIN="$RUN/camoufox-bin"
export HOME="${{CAMOUFOX_PROFILE:-$CF/home}}"
export TMPDIR="${{TMPDIR:-$CF/tmp}}"
export XDG_RUNTIME_DIR="${{XDG_RUNTIME_DIR:-$CF/tmp}}"
export FONTCONFIG_PATH="$CF/fontconfig/linux"
export MOZ_DISABLE_CONTENT_SANDBOX=1
export MOZ_DISABLE_GMP_SANDBOX=1
export MOZ_ENABLE_WAYLAND=0
mkdir -p "$HOME" "$TMPDIR" "$XDG_RUNTIME_DIR"
if [ ! -s /sdcard/res.conf ]; then
  printf "nameserver 1.1.1.1\\nnameserver 8.8.8.8\\nnameserver 8.8.4.4\\n" > /sdcard/res.conf 2>/dev/null || true
fi
cd "$RUN"
exec env -u LD_PRELOAD -u LD_PRELOAD_64 -u LD_PRELOAD_32 \\
  LD_LIBRARY_PATH="$RUN:$LIB" \\
  "$BIN" "$@"
"""
    paths["wrapper"].write_text(script, encoding="utf-8")
    paths["wrapper"].chmod(0o755)
    return paths["wrapper"]


def run_camoufox_version(root: Path | None = None, timeout_s: int = 20) -> dict[str, Any]:
    paths = _camoufox_paths(root)
    if not paths["bin"].is_file():
        return {"ok": False, "error": f"missing_binary:{paths['bin']}"}
    env = _camoufox_env(paths)
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [str(paths["bin"]), "--version"],
            cwd=str(paths["run_bin"]),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        return {
            "ok": proc.returncode == 0 and bool(out),
            "rc": proc.returncode,
            "version": out,
            "stderr": err[:400],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def setup_camoufox(root: Path | None = None, *, force_download: bool = False) -> dict[str, Any]:
    """Idempotent non-root native ARM64 Camoufox setup inside ~/browsers/camoufox."""
    paths = _camoufox_paths(root)
    for k in ("root", "run_bin", "debian_lib", "scripts", "home", "tmp", "fontconfig", "state", "cache"):
        paths[k].mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"ok": False, "root": str(paths["root"])}

    # 1. Fetch unmodified helper scripts from Thr45hx/camoufox-termux-native.
    report["scripts"] = _fetch_helper_scripts(paths)

    # 2. Download & extract Camoufox linux-arm64 zip.
    if force_download or not paths["bin"].is_file() or not paths["libxul"].is_file():
        zip_path = paths["cache"] / "camoufox-lin-arm64.zip"
        if force_download or not zip_path.is_file() or _sha256_file(zip_path) != CAMOUFOX_RELEASE_SHA256:
            sz = _download_file(CAMOUFOX_RELEASE_URL, zip_path, timeout=900)
            report["downloaded_bytes"] = sz
        digest = _sha256_file(zip_path)
        if CAMOUFOX_RELEASE_SHA256 and digest != CAMOUFOX_RELEASE_SHA256:
            return {**report, "error": f"sha256_mismatch: got {digest}, expected {CAMOUFOX_RELEASE_SHA256}"}
        report["zip_sha256"] = digest
        if paths["run_bin"].exists():
            shutil.rmtree(paths["run_bin"])
        paths["run_bin"].mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(paths["run_bin"])
            # Restore executable bits lost by Python zipfile.
            for info in zf.infolist():
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    target = paths["run_bin"] / info.filename
                    if target.is_file():
                        with contextlib.suppress(OSError):
                            target.chmod(mode)
        # Flatten nested single folder if zip wrapped files in camoufox/.
        if not paths["bin"].is_file():
            children = list(paths["run_bin"].iterdir())
            if len(children) == 1 and children[0].is_dir():
                nested = children[0]
                for item in list(nested.iterdir()):
                    shutil.move(str(item), str(paths["run_bin"] / item.name))
                nested.rmdir()
        for exe_name in ("camoufox-bin", "camoufox", "pingsender", "vaapitest", "glxtest", "updater"):
            ep = paths["run_bin"] / exe_name
            if ep.is_file():
                ep.chmod(0o755)
        # Remove zip after verified extraction to reclaim ~652 MB.
        with contextlib.suppress(OSError):
            zip_path.unlink()

    # 3. Assemble private Debian bookworm arm64 lib tree + automatic DT_NEEDED closure.
    pkg_map = _load_debian_packages(paths["cache"])
    if not pkg_map:
        return {**report, "error": "failed_to_load_debian_packages_index"}
    installed_pkgs: list[str] = []
    seen_pkgs: set[str] = set()
    deb_marker = paths["state"] / "installed_debs.json"
    if deb_marker.is_file():
        with contextlib.suppress(Exception):
            seen_pkgs = set(json.loads(deb_marker.read_text(encoding="utf-8")))

    def _install_pkg(pkg_name: str) -> bool:
        if pkg_name in seen_pkgs:
            return False
        rel = pkg_map.get(pkg_name)
        if not rel:
            return False
        deb_url = f"{DEBIAN_MIRROR}/{rel}"
        req = urllib.request.Request(deb_url, headers={"User-Agent": _UA_DOWNLOAD})
        with urllib.request.urlopen(req, timeout=90) as resp:  # noqa: S310
            deb_bytes = resp.read()
        _extract_deb_libs(deb_bytes, paths["debian_lib"])
        seen_pkgs.add(pkg_name)
        installed_pkgs.append(pkg_name)
        return True

    # Repair any broken or self-loop symlinks (e.g., ld-linux-aarch64.so.1) by reinstalling libc6.
    ld_broken = paths["ld"].is_symlink() and not paths["ld"].exists()
    if ld_broken or not paths["ld"].is_file():
        with contextlib.suppress(OSError):
            if paths["ld"].is_symlink() or paths["ld"].exists():
                paths["ld"].unlink()
        seen_pkgs.discard("libc6")
    for entry in list(paths["debian_lib"].iterdir()):
        if entry.is_symlink():
            tgt = os.readlink(entry)
            if os.path.basename(tgt) == entry.name or not entry.exists():
                with contextlib.suppress(OSError):
                    entry.unlink()

    for pkg in SEED_DEBIAN_PACKAGES:
        if not paths["ld"].is_file() or pkg not in seen_pkgs:
            with contextlib.suppress(Exception):
                _install_pkg(pkg)

    # Automatic DT_NEEDED closure using Debian Contents-arm64.gz.
    missing = _find_missing_dt_needed(paths["run_bin"], paths["debian_lib"])
    so_map: dict[str, str] = {}
    for _round in range(6):
        if not missing:
            break
        if not so_map:
            so_map = _load_debian_contents(paths["cache"])
        added = 0
        for lib in missing:
            pkg = so_map.get(lib)
            if pkg and pkg not in seen_pkgs:
                try:
                    if _install_pkg(pkg):
                        added += 1
                except Exception:
                    continue
        if added == 0:
            break
        missing = _find_missing_dt_needed(paths["run_bin"], paths["debian_lib"])

    deb_marker.write_text(json.dumps(sorted(seen_pkgs), indent=2), encoding="utf-8")
    report["debian_pkgs_added"] = len(installed_pkgs)
    report["debian_pkgs_total"] = len(seen_pkgs)
    report["missing_dt_needed"] = missing

    # 4. Patch libxul.so RELR tags (fix_relr.py — skip if already patched).
    relr_marker = paths["state"] / "fix_relr.done"
    if relr_marker.is_file():
        report["fix_relr"] = {"rc": 0, "out": "already_patched"}
    else:
        p_relr = subprocess.run(
            ["python3", str(paths["scripts"] / "fix_relr.py"), str(paths["libxul"])],
            capture_output=True,
            text=True,
            timeout=60,
        )
        out_relr = (p_relr.stdout + p_relr.stderr).strip()[:400]
        if p_relr.returncode == 0:
            relr_marker.write_text(out_relr, encoding="utf-8")
        report["fix_relr"] = {"rc": p_relr.returncode, "out": out_relr}

    # 5. Patch Debian glibc seccomp traps (patch_glibc_seccomp.py).
    p_sec = subprocess.run(
        ["python3", str(paths["scripts"] / "patch_glibc_seccomp.py"), str(paths["debian_lib"])],
        capture_output=True,
        text=True,
        timeout=60,
    )
    report["patch_seccomp"] = {"rc": p_sec.returncode, "out": (p_sec.stdout + p_sec.stderr).strip()[:400]}

    # 6. Patch Debian libc DNS path -> /sdcard/res.conf (patch_libc_resolv.py).
    p_dns = subprocess.run(
        ["python3", str(paths["scripts"] / "patch_libc_resolv.py"), str(paths["libc"])],
        capture_output=True,
        text=True,
        timeout=60,
    )
    report["patch_resolv"] = {"rc": p_dns.returncode, "out": (p_dns.stdout + p_dns.stderr).strip()[:400]}
    report["elfhack_double_relr"] = patch_libxul_elfhack_double_relr(paths["libxul"])
    report["patch_dev_shm"] = patch_libc_dev_shm(paths["libc"])
    report["shm_dir"] = _ensure_shm_dir()
    report["resolv_conf"] = _ensure_resolv_conf()

    # 7. Patch ELF PT_INTERP on camoufox-bin so /proc/self/exe stays camoufox-bin.
    interp_target = str(paths["ld"])
    interp_patches: dict[str, Any] = {}
    for exe_name in ("camoufox-bin", "plugin-container", "glxtest", "vaapitest", "pingsender"):
        ep = paths["run_bin"] / exe_name
        if ep.is_file():
            interp_patches[exe_name] = patch_elf_interp(ep, interp_target)
    report["interp_patches"] = interp_patches

    # 8. Fontconfig + wrapper script.
    _ensure_fontconfig(paths)
    report["wrapper"] = str(_write_wrapper_script(paths))

    # 9. Verify --version.
    ver = run_camoufox_version(paths["root"])
    report["version_check"] = ver
    report["ok"] = (
        bool(ver.get("ok"))
        and int(report.get("patch_seccomp", {}).get("rc", 1)) == 0
        and int(report.get("patch_resolv", {}).get("rc", 1)) == 0
    )
    return report


# ---------------------------------------------------------------------------
# Lazy-start + idle auto-shutdown Juggler pipe manager
# ---------------------------------------------------------------------------

class CamoufoxTier2Manager:
    """Thread-safe lazy Camoufox manager with hard idle auto-shutdown <= 180s."""

    def __init__(
        self,
        root: Path | None = None,
        idle_timeout_s: float | None = None,
    ) -> None:
        self._paths = _camoufox_paths(root)
        self._idle_timeout_s = _clamp_idle_timeout(idle_timeout_s)
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._cmd_w: int | None = None
        self._resp_r: int | None = None
        self._buf = b""
        self._next_id = 1
        self._browser_context_id: str | None = None
        self._last_used = 0.0
        self._requests = 0
        self._starts = 0
        self._shutdowns = 0
        self._last_error = ""
        self._watchdog: threading.Thread | None = None
        self._stop_evt = threading.Event()
        atexit.register(self.stop)

    @property
    def idle_timeout_s(self) -> float:
        return self._idle_timeout_s

    def set_idle_timeout(self, seconds: float) -> float:
        with self._lock:
            self._idle_timeout_s = _clamp_idle_timeout(seconds)
            return self._idle_timeout_s

    def is_installed(self) -> bool:
        return self._paths["bin"].is_file() and self._paths["ld"].is_file() and self._paths["libxul"].is_file()

    def _is_alive_locked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def is_running(self) -> bool:
        with self._lock:
            return self._is_alive_locked()

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._is_alive_locked()
            pid = int(self._proc.pid) if (alive and self._proc is not None) else None
            rss_kb = _read_tree_rss_kb(pid) if pid else 0
            idle_s = round(max(0.0, time.monotonic() - self._last_used), 2) if (alive and self._last_used > 0) else 0.0
            return {
                "installed": self.is_installed(),
                "running": alive,
                "pid": pid,
                "rss_kb": rss_kb,
                "idle_s": idle_s,
                "idle_timeout_s": self._idle_timeout_s,
                "requests": self._requests,
                "starts": self._starts,
                "shutdowns": self._shutdowns,
                "last_error": self._last_error,
                "binary_path": str(self._paths["bin"]),
            }

    def _start_watchdog_locked(self) -> None:
        if self._watchdog is not None and self._watchdog.is_alive():
            return
        self._stop_evt.clear()
        self._watchdog = threading.Thread(target=self._watchdog_loop, name="camoufox-idle-reaper", daemon=True)
        self._watchdog.start()

    def _watchdog_loop(self) -> None:
        while not self._stop_evt.is_set():
            poll_s = min(5.0, max(0.5, self._idle_timeout_s / 4.0))
            time.sleep(poll_s)
            should_stop = False
            with self._lock:
                if self._is_alive_locked() and self._last_used > 0:
                    if (time.monotonic() - self._last_used) >= self._idle_timeout_s:
                        should_stop = True
                elif not self._is_alive_locked():
                    return
            if should_stop:
                self.stop(reason="idle_timeout")
                return

    def _close_fds_locked(self) -> None:
        for attr in ("_cmd_w", "_resp_r"):
            fd = getattr(self, attr)
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
                setattr(self, attr, None)
        self._buf = b""
        self._browser_context_id = None

    def stop(self, reason: str = "manual") -> dict[str, Any]:
        with self._lock:
            self._stop_evt.set()
            proc = self._proc
            pid = int(proc.pid) if proc is not None else None
            was_running = proc is not None and proc.poll() is None
            self._close_fds_locked()
            self._proc = None
            if proc is not None:
                if pid is not None and was_running:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        os.killpg(pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        with contextlib.suppress(ProcessLookupError, OSError):
                            os.killpg(pid, signal.SIGKILL)
                        with contextlib.suppress(Exception):
                            proc.wait(timeout=2.0)
                    self._shutdowns += 1
                else:
                    with contextlib.suppress(Exception):
                        proc.wait(timeout=0.5)
            with contextlib.suppress(OSError):
                if self._paths["pid_file"].is_file():
                    self._paths["pid_file"].unlink()
            return {"ok": True, "stopped": was_running, "pid": pid, "reason": reason}

    def _send_locked(self, method: str, params: dict[str, Any] | None = None) -> int:
        if self._cmd_w is None:
            raise RuntimeError("juggler_pipe_closed")
        msg_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        raw = (json.dumps(payload) + "\0").encode("utf-8")
        view = memoryview(raw)
        sent = 0
        while sent < len(view):
            n = os.write(self._cmd_w, view[sent:])
            if n <= 0:
                raise RuntimeError("juggler_write_failed")
            sent += n
        return msg_id

    def _iter_msgs_locked(self, deadline: float) -> list[dict[str, Any]]:
        if self._resp_r is None:
            return []
        out: list[dict[str, Any]] = []
        while b"\0" in self._buf:
            raw_msg, self._buf = self._buf.split(b"\0", 1)
            if raw_msg.strip():
                with contextlib.suppress(Exception):
                    out.append(json.loads(raw_msg.decode("utf-8", errors="replace")))
        if out:
            return out
        rem = max(0.05, deadline - time.monotonic())
        rlist, _, _ = select.select([self._resp_r], [], [], min(rem, 0.5))
        if self._resp_r in rlist:
            chunk = os.read(self._resp_r, 65536)
            if not chunk:
                raise RuntimeError("juggler_eof")
            self._buf += chunk
            while b"\0" in self._buf:
                raw_msg, self._buf = self._buf.split(b"\0", 1)
                if raw_msg.strip():
                    with contextlib.suppress(Exception):
                        out.append(json.loads(raw_msg.decode("utf-8", errors="replace")))
        return out

    def _call_locked(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float = 20.0,
        session_id: str | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if self._cmd_w is None:
            raise RuntimeError("juggler_pipe_closed")
        msg_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        if session_id:
            payload["sessionId"] = session_id
        raw = (json.dumps(payload) + "\0").encode("utf-8")
        view = memoryview(raw)
        sent = 0
        while sent < len(view):
            n = os.write(self._cmd_w, view[sent:])
            if n <= 0:
                raise RuntimeError("juggler_write_failed")
            sent += n

        events: list[dict[str, Any]] = []
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            for msg in self._iter_msgs_locked(deadline):
                if msg.get("id") == msg_id:
                    if "error" in msg:
                        raise RuntimeError(f"juggler_error:{method}:{msg['error']}")
                    return msg.get("result") or {}, events
                events.append(msg)
        raise TimeoutError(f"juggler_timeout:{method}")

    def _ensure_started_locked(self) -> None:
        if self._is_alive_locked():
            return
        if not self.is_installed():
            raise RuntimeError("camoufox_not_installed")
        _ensure_resolv_conf()
        _ensure_shm_dir()
        _ensure_fontconfig(self._paths)
        env = _camoufox_env(self._paths)
        extra_args: list[str] = []
        # Avoid colliding with a live resident daemon (e.g. scrapling_daemon :4445)
        # holding the default $CF/home profile lock.
        default_lock_live = False
        prof_root = self._paths["home"] / ".camoufox"
        if prof_root.is_dir():
            for lock_p in prof_root.rglob("lock"):
                if lock_p.is_symlink():
                    try:
                        tgt = os.readlink(lock_p)
                        pid_str = tgt.rsplit("+", 1)[-1]
                        if pid_str.isdigit():
                            os.kill(int(pid_str), 0)
                            default_lock_live = True
                            break
                    except OSError:
                        pass
        if default_lock_live:
            iso_home = self._paths["tmp"] / f"prof_{os.getpid()}"
            iso_home.mkdir(parents=True, exist_ok=True)
            env["HOME"] = str(iso_home)
            extra_args = ["-profile", str(iso_home)]
        cmd_r, cmd_w = os.pipe()
        resp_r, resp_w = os.pipe()
        stderr_path = self._paths["state"] / "camoufox_stderr.log"
        self._paths["state"].mkdir(parents=True, exist_ok=True)
        stderr_f = stderr_path.open("wb")

        # Duplicate read/write ends to stable high fds first so dup2 onto 3/4
        # never clobbers the other pipe end if the OS happened to assign fd 3 or 4.
        def _child_setup() -> None:
            os.setsid()
            tmp_in = os.dup(cmd_r)
            tmp_out = os.dup(resp_w)
            os.dup2(tmp_in, 3)
            os.dup2(tmp_out, 4)
            if tmp_in not in (3, 4):
                os.close(tmp_in)
            if tmp_out not in (3, 4):
                os.close(tmp_out)
            os.set_inheritable(3, True)
            os.set_inheritable(4, True)

        try:
            proc = subprocess.Popen(
                [str(self._paths["bin"]), "--headless", "--no-remote", *extra_args, "--juggler-pipe", "about:blank"],
                cwd=str(self._paths["run_bin"]),
                env=env,
                pass_fds=(3, 4),
                close_fds=True,
                preexec_fn=_child_setup,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr_f,
            )
        except Exception:
            stderr_f.close()
            for fd in (cmd_r, cmd_w, resp_r, resp_w):
                with contextlib.suppress(OSError):
                    os.close(fd)
            raise
        stderr_f.close()
        os.close(cmd_r)
        os.close(resp_w)
        self._proc = proc
        self._cmd_w = cmd_w
        self._resp_r = resp_r
        self._buf = b""
        self._next_id = 1
        self._last_used = time.monotonic()
        self._starts += 1
        with contextlib.suppress(OSError):
            self._paths["pid_file"].write_text(str(proc.pid), encoding="utf-8")

        # Handshake: Browser.enable (fresh isolated browserContext created per fetch).
        try:
            self._call_locked("Browser.enable", {"attachToDefaultContext": True}, timeout_s=25.0)
        except Exception as exc:
            err_tail = ""
            with contextlib.suppress(OSError):
                err_tail = stderr_path.read_text(encoding="utf-8", errors="replace").strip()[-320:]
            detail = f"handshake:{type(exc).__name__}:{exc}" + (f"|stderr={err_tail}" if err_tail else "")
            self._last_error = detail
            self._close_fds_locked()
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                proc.wait(timeout=2.0)
            self._proc = None
            raise RuntimeError(detail) from exc
        self._start_watchdog_locked()

    def _drain_events_locked(self, wait_s: float = 0.4) -> list[dict[str, Any]]:
        evs: list[dict[str, Any]] = []
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            try:
                batch = self._iter_msgs_locked(deadline)
            except Exception:
                break
            if not batch:
                break
            evs.extend(batch)
        return evs

    def fetch(self, url: str, *, timeout_s: int = 25, max_bytes: int = 524288, wait_js_s: float = 1.5) -> dict[str, Any]:
        """Render URL in headless Camoufox (Juggler pipe) and return rendered HTML + metadata."""
        t0 = time.perf_counter()
        if not url.startswith(("http://", "https://", "data:")):
            return {"ok": False, "status": 0, "text": "", "engine": "camoufox_juggler", "error": "invalid_url"}
        if not self.is_installed():
            return {"ok": False, "status": 0, "text": "", "engine": "camoufox_juggler", "error": "camoufox_not_installed"}

        with self._lock:
            self._requests += 1
            self._last_used = time.monotonic()
            ctx_id: str | None = None
            target_id: str | None = None
            session_id: str | None = None
            frame_id: str | None = None
            exec_ctx: str | None = None
            try:
                self._ensure_started_locked()
                # Create a clean isolated browserContext per fetch (zero cookie/challenge bleed).
                ctx_res, _ = self._call_locked("Browser.createBrowserContext", {}, timeout_s=15.0)
                ctx_id = ctx_res.get("browserContextId")
                created, create_ev = self._call_locked(
                    "Browser.newPage",
                    {"browserContextId": ctx_id} if ctx_id else {},
                    timeout_s=15.0,
                )
                target_id = created.get("targetId")

                def _consume_events(events: list[dict[str, Any]]) -> bool:
                    nonlocal session_id, frame_id, exec_ctx
                    saw_load = False
                    for ev in events:
                        meth = ev.get("method")
                        params = ev.get("params") or {}
                        if meth == "Browser.attachedToTarget":
                            tinfo = params.get("targetInfo") or {}
                            if target_id and tinfo.get("targetId") == target_id:
                                session_id = params.get("sessionId")
                        elif session_id and ev.get("sessionId") == session_id:
                            if meth == "Page.frameAttached" and not params.get("parentFrameId"):
                                frame_id = params.get("frameId") or frame_id
                            elif meth == "Runtime.executionContextCreated":
                                aux = params.get("auxData") or {}
                                if aux.get("name", "") == "" and (not frame_id or aux.get("frameId") == frame_id):
                                    exec_ctx = params.get("executionContextId") or exec_ctx
                            elif (
                                meth == "Page.eventFired"
                                and params.get("name") == "load"
                                and (not frame_id or params.get("frameId") == frame_id)
                            ):
                                saw_load = True
                    return saw_load

                _consume_events(create_ev)
                setup_deadline = time.monotonic() + 8.0
                while (not session_id or not frame_id) and time.monotonic() < setup_deadline:
                    _consume_events(self._drain_events_locked(0.25))
                if not session_id:
                    raise RuntimeError("juggler_no_session_id")
                if not frame_id:
                    _, en_ev = self._call_locked("Page.enable", {}, timeout_s=10.0, session_id=session_id)
                    _consume_events(en_ev)
                    _consume_events(self._drain_events_locked(0.5))
                if not frame_id:
                    raise RuntimeError("juggler_no_frame_id")

                nav_res, nav_ev = self._call_locked(
                    "Page.navigate",
                    {"url": url, "frameId": frame_id},
                    timeout_s=max(10.0, float(timeout_s)),
                    session_id=session_id,
                )
                loaded = _consume_events(nav_ev)
                load_deadline = time.monotonic() + max(4.0, float(timeout_s) - 3.0)
                while not loaded and time.monotonic() < load_deadline:
                    if _consume_events(self._iter_msgs_locked(load_deadline)):
                        loaded = True
                        break
                if wait_js_s > 0:
                    time.sleep(min(wait_js_s, 4.0))
                _consume_events(self._drain_events_locked(0.25))
                if not exec_ctx:
                    raise RuntimeError("juggler_no_execution_context")

                expr = (
                    "JSON.stringify({"
                    "url: String(location.href || ''),"
                    "title: String(document.title || ''),"
                    "textLen: String((document.body && document.body.innerText) || '').trim().length,"
                    "html: String(document.documentElement ? document.documentElement.outerHTML : '')"
                    "})"
                )
                eval_res, _ = self._call_locked(
                    "Runtime.evaluate",
                    {"executionContextId": exec_ctx, "expression": expr, "returnByValue": True},
                    timeout_s=12.0,
                    session_id=session_id,
                )
                # Juggler nests the RemoteObject at result.result.value.
                val = ((eval_res.get("result") or {}).get("value")) if isinstance(eval_res, dict) else None
                parsed = json.loads(val) if isinstance(val, str) and val.startswith("{") else {}
                html = str(parsed.get("html") or "")[:max_bytes]
                final_url = str(parsed.get("url") or url)
                title = str(parsed.get("title") or "")
                text_len = int(parsed.get("textLen") or 0)
                self._last_used = time.monotonic()
                self._last_error = ""
                return {
                    "ok": bool(html and len(html) > 20),
                    "status": 200 if html else 0,
                    "final_url": final_url,
                    "title": title,
                    "text": html,
                    "visible_text_len": text_len,
                    "engine": "camoufox_juggler",
                    "loaded_event": loaded,
                    "nav_frame": nav_res.get("navigationId") if isinstance(nav_res, dict) else frame_id,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                self.stop(reason=f"error:{type(exc).__name__}")
                return {
                    "ok": False,
                    "status": 0,
                    "text": "",
                    "engine": "camoufox_juggler",
                    "error": self._last_error,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
            finally:
                if ctx_id and self._is_alive_locked():
                    with contextlib.suppress(Exception):
                        self._call_locked("Browser.removeBrowserContext", {"browserContextId": ctx_id}, timeout_s=5.0)
                self._last_used = time.monotonic()


_MANAGER: CamoufoxTier2Manager | None = None
_MANAGER_LOCK = threading.Lock()


def get_camoufox_manager() -> CamoufoxTier2Manager:
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = CamoufoxTier2Manager()
        return _MANAGER


def fetch_page(url: str, *, timeout_s: int = 25, max_bytes: int = 524288, wait_js_s: float = 1.5) -> dict[str, Any]:
    """Convenience entry point used by scrapling_daemon.py and CLI."""
    return get_camoufox_manager().fetch(url, timeout_s=timeout_s, max_bytes=max_bytes, wait_js_s=wait_js_s)


def is_installed() -> bool:
    return get_camoufox_manager().is_installed()


def status() -> dict[str, Any]:
    return get_camoufox_manager().status()


def stop(reason: str = "manual") -> dict[str, Any]:
    return get_camoufox_manager().stop(reason=reason)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Native ARM64 Android Camoufox Tier-2 controller")
    sub = ap.add_subparsers(dest="action", required=True)
    p_setup = sub.add_parser("setup", help="Install & patch Camoufox arm64 + private Debian bookworm glibc")
    p_setup.add_argument("--force", action="store_true")
    sub.add_parser("status", help="Show Camoufox install & live process status")
    sub.add_parser("stop", help="Stop idle/running Camoufox process")
    sub.add_parser("version", help="Run camoufox-bin --version")
    p_fetch = sub.add_parser("fetch", help="Render a URL headlessly via Camoufox Juggler")
    p_fetch.add_argument("url")
    p_fetch.add_argument("--timeout", type=int, default=25)
    p_fetch.add_argument("--wait-js", type=float, default=1.5)
    p_fetch.add_argument("--max-chars", type=int, default=1200)
    ns = ap.parse_args(argv)

    if ns.action == "setup":
        res = setup_camoufox(force_download=bool(ns.force))
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if ns.action == "status":
        print(json.dumps(status(), indent=2, ensure_ascii=False))
        return 0
    if ns.action == "stop":
        print(json.dumps(stop("cli"), indent=2, ensure_ascii=False))
        return 0
    if ns.action == "version":
        res = run_camoufox_version()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if ns.action == "fetch":
        res = fetch_page(ns.url, timeout_s=ns.timeout, wait_js_s=ns.wait_js)
        preview = dict(res)
        if isinstance(preview.get("text"), str) and len(preview["text"]) > ns.max_chars:
            preview["text_preview"] = preview["text"][: ns.max_chars]
            preview["html_len"] = len(preview["text"])
            del preview["text"]
        print(json.dumps(preview, indent=2, ensure_ascii=False))
        stop("cli_oneshot")
        return 0 if res.get("ok") else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
