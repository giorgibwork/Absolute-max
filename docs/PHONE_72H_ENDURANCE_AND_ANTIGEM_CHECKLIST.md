# Physical Phone Hands-On Checklist (Staged — Requires Owner Execution on Redmi K70 / POCO F6 Pro `vermeer`)

This VM does not have a live USB/wireless connection to your physical Redmi K70 / POCO F6 Pro (`vermeer`, Android 16 / HyperOS) and will never push to remote or install APKs without your approval. Everything runnable on Linux was verified locally; run these staged steps on your phone when ready.

## 1. Pre-Flight Safety Gate (Mandatory Before Any Phone Tweak)
- [ ] Run BootGuard snapshot first (capture `persist.*` props, `settings list global/system/secure`, disabled package list) and verify SHA-256 receipt in `$TMPDIR` or `~` (NEVER `/tmp`).
- [ ] Confirm **hard bans remain untouched**: NO Game Turbo, NO MIUI `speed_mode` / `POWER_PERFORMANCE_MODE_OPEN`, NO ART `compile -m speed`, NO `su`/`adb root`/`rish` SystemUI or `wm density` edits.

## 2. Reconcile Separate Phone Checkout (Iteration 7 External Blocker)
Your separate phone checkout (reported in `OMEGA_APEX_PHASE2_PLAN.md §2` with `22/27` `omega e2e` and uncommitted SIGKILL-resumable experiment changes) is not pushed to `origin`.
- [ ] On the phone checkout, save a tarball backup first:
  ```bash
  git status -sb && git diff > ~/phone_checkout_backup.patch
  ```
- [ ] Fetch this branch once you review and approve pushing `phase2/apex-autonomous`, then reconcile by behavior (comparing `omega_core/experiment_lab.py` and `adapters/antigem/` hooks — never overwriting by timestamp).

## 3. Native AntiGem APK Debug/CI Integration (Iteration 15)
Staged Kotlin files ready in `adapters/antigem_android/`:
- `OmegaCommandCenterContract.kt` (`package ai.antigem.data.intake`)
- `OmegaCommandCenterScreen.kt` (`package ai.antigem.ui.missions`)
- [ ] Copy both files into your local `giorgibwork/antigem` checkout under `app/src/main/java/ai/antigem/data/intake/` and `app/src/main/java/ai/antigem/ui/missions/`.
- [ ] Run JVM unit tests + debug build (never release-install without your explicit approval):
  ```bash
  ./gradlew testDebugUnitTest assembleDebug
  ```
- [ ] Verify visually on device: all 7 tabs render (`Conversation`, `Active mission`, `Evidence inspector`, `Experiment comparison`, `Workforce`, `Evolution lab`, `Personal memory`), disconnecting daemon shows `DISCONNECTED_OR_MISSING` banner (never `HEALTHY_IDLE`), and changing a mission contract disables stale approval buttons.

## 4. 72-Hour Physical Phone Endurance Trial (Iteration 19)
Run ONLY after approving debug APK install and starting OMEGA resident services on Termux/AntiGem:
- [ ] Start baseline telemetry capture (hour 0, 12, 24, 36, 48, 60, 72):
  - Battery drain %/hr (`dumpsys battery`)
  - Thermal zone peak temp (`cat /sys/class/thermal/thermal_zone*/temp` or `dumpsys thermalservice`)
  - RSS memory of `omega-daemon` + Python workers (`ps -o pid,rss,comm`)
  - Wake lock check (`dumpsys power | grep -i wake` — target: **0 idle wake locks**)
  - Mission kernel stalls, duplicate commits, crashes, manual interventions (target: **0 lost committed results, 0 duplicates**)
- [ ] Inject 1 real `kill -9` on an active experiment worker during hour 24 and verify `experiment_lab.resume()` + `MissionKernel.recover_after_crash()` recover cleanly with 0 duplicates.
- [ ] Save signed endurance receipt to `~/omega_72h_endurance_receipt.json` to satisfy `omega e2e --suite endurance`.

## 5. Blinded Human Preference Grading (Iteration 8.3)
- [ ] Open `/home/antigravity/.omega_private_eval/blinded_72plus12_packet.json` (72 primary + 12 randomized repeat pairs, stripped of model IDs).
- [ ] Fill `human_verdict` (`left` | `right` | `equivalent` | `both_unacceptable`) and `reason_tags` for all 84 pairs.
- [ ] Score honestly via `omega_core.phase2_benchmarks.score_blinded_72plus12_verdicts(...)` (release target: `>=65%` decisive preference, Wilson 95% CI lower bound `>50%`, `>=60` decisive pairs).
