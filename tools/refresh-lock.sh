#!/data/user/0/ai.antigem/files/usr/bin/bash
# OMEGA refresh-lock — force 120Hz on POCO F6 Pro (vermeer) / HyperOS and defeat
# the Joyose + PowerKeeper refresh-rate caps. Verified working 2026-12-01.
#
# Root cause found by measurement: the panel already supported 120Hz
# (mDefaultModeId=2) and user preference was 120 (user_refresh_rate=120,
# peak_refresh_rate=120), but `secure miui_refresh_rate` was 60 — the MIUI/Joyose
# dynamic-refresh-rate cap. That single key held the active mode at 1 (60Hz).
#
# Constraints measured on this device:
#   - uid-2000 shell has NO `cmd display` mode command (only brightness/notifications)
#   - ro.surface_flinger.use_content_detection_for_refresh_rate=true, so SF picks the
#     rate from content; it adopts the new ceiling within ~5-10s.
#   - Everything below is a `settings put` — reversible, no root, no uid-2000 mutation.
#
# Usage:
#   bash refresh-lock.sh apply     # set the 120Hz ceiling and verify
#   bash refresh-lock.sh verify    # read-only check of the active mode
#   bash refresh-lock.sh restore   # revert to the dynamic (60 cap) behaviour
set -u

RISH="${RISH:-rish}"

_rs() { timeout 25 "$RISH" -c "$1" 2>/dev/null; }

cmd="${1:-apply}"

case "$cmd" in
  apply)
    echo "[1/3] clearing the Joyose cap (secure miui_refresh_rate 60 -> 120)"
    _rs "settings put secure miui_refresh_rate 120"
    echo "[2/3] pinning peak + min so PowerKeeper/battery-saver cannot cap it"
    _rs "settings put system peak_refresh_rate 120"
    _rs "settings put system min_refresh_rate 120"
    _rs "settings put secure is_smart_fps 0"          # MIUI smart-FPS off
    _rs "settings put system thermal_limit_refresh_rate 0"
    echo "[3/3] waiting for SurfaceFlinger to adopt the new ceiling (content detection)"
    for _ in 1 2 3 4 5 6; do
      sleep 3
      mode=$(_rs "dumpsys display | grep -m1 mActiveModeId" | grep -oE '[0-9]+$')
      if [ "${mode:-0}" = "2" ]; then echo "OK: mActiveModeId=2 (120Hz) adopted"; exit 0; fi
    done
    echo "WARN: mode still ${mode:-unknown} after 18s — SF may need active content; re-run verify"
    exit 1
    ;;

  verify)
    mode=$(_rs "dumpsys display | grep -m1 mActiveModeId" | grep -oE '[0-9]+$')
    render=$(_rs "dumpsys display | grep -m1 'render:'" | grep -oE 'render: *\([^)]*\)')
    cap=$(_rs "settings get secure miui_refresh_rate")
    peak=$(_rs "settings get system peak_refresh_rate")
    echo "mActiveModeId = ${mode:-unknown}   (2 = 120Hz, 1 = 60Hz)"
    echo "render spec    = ${render:-unknown}"
    echo "miui_refresh_rate = ${cap:-unknown} (Joyose/MIUI cap; 60 = capped)"
    echo "peak_refresh_rate = ${peak:-unknown}"
    if [ "${mode:-0}" = "2" ] && [ "${cap:-60}" = "120" ]; then
      echo "RESULT: 120Hz locked"; exit 0
    fi
    echo "RESULT: NOT locked at 120Hz"; exit 1
    ;;

  restore)
    # Back to HyperOS dynamic behaviour: MIUI picks the rate from content again.
    _rs "settings put secure miui_refresh_rate 60"
    _rs "settings put system min_refresh_rate 60"
    _rs "settings put system peak_refresh_rate 120"
    echo "restored: miui_refresh_rate=60, min=60, peak=120 (dynamic)"
    ;;

  *)
    echo "usage: bash refresh-lock.sh {apply|verify|restore}"; exit 2 ;;
esac