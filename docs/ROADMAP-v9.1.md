# v9.1 roadmap (draft)

Evidence-based candidates for OPPO A5s / CPH1909 (MT6765, 3GB, eMMC, PowerVR GE8320, Android 10 PHH GSI). No change is "done" until measured on device.

## Status
- v9.0 flashed and booted stable; `/data` preserved.
- Known report during 1-week test: apps may crash then fail to reopen until reboot (needs on-device logs before reboot).

## Priority 1 — diagnose crash/reopen issue
Collect before reboot when symptom happens:
```sh
adb shell dumpsys webviewupdate
adb shell dumpsys meminfo | head -40
adb shell cat /proc/pressure/memory 2>/dev/null
adb shell dumpsys activity processes | grep -E "bad|crash|anr|oom" | head -60
adb shell logcat -b crash -d > crash.txt
adb shell dumpsys dropbox --print | grep -E "data_app_crash|app_anr|system_server|TOMBSTONE|webview" | tail -80
adb shell df -h /data
```
Likely causes (ranked): AMS bad-process after repeated crash, WebView provider crash/mismatch affecting dependent apps, 3GB memory pressure/lmkd thrash, storage exhaustion, binder/system_server instability.

### Session finding (2026-12-27, v9.0 on device)
- Symptom observed: Mihon + SystemUI:ui + Nova Launcher all crashed with native `SIGSEGV` in `libart` (`ClassLinker::DoResolveString` / `LoadMethod` / code info), including `SEGV_ACCERR execute-only (no-read) memory access error; likely due to data in .text`.
- Trigger context: happened after display density/size was reset (forced app relaunch/redraw); user reported Mihon was crashing before the res change too. Not a Mihon-only bug.
- Temp recovery (no `/data` wipe): clear affected app `code_cache`, `pm compile --reset <pkg>`, then soft-restart runtime (`adb root; adb shell stop; adb shell start`) or reboot. Full Dalvik/ART cache wipe from recovery is the stronger clean fix.
- Repo follow-up: keep recovery scripts; keep dex2oat limits for 3GB; if it repeats, capture logs before reboot and inspect for oat/ART mapping corruption vs memory pressure.

## Priority 2 — low-risk runtime tuning (A/B, reversible)
Already aligned in repo scripts (perf-tune / baked perf-tune): page-cluster=0, watermark_scale_factor=125, min_free_kbytes=16384, dirty 10/5, swappiness=100, mmcblk deadline/read_ahead=128/nr_requests=128/iostats=0/rq_affinity=1/add_random=0, stune top-app boost 5, CFS latency.
Candidate A/Bs (one at a time):
- `read_ahead_kb=256` vs `128` (measure cold launch/jank).
- keep `vfs_cache_pressure=150` only if no extra eMMC rereads/jank.
- confirm `/proc/pressure/memory` exists before any PSI/lmkd prop tuning.

## Priority 3 — v9.1 image changes (only if proven)
- keep image size gate 1,900,544,000 bytes (or version bump gate/docs/hashes together).
- add boot-time fstrim oneshot (baked + device-fixes script).
- keep bootanimation disabled; removing `bootanimation.zip` requires parity-rule decision (file exists in v8).
- do not remove v8-parity files without explicit decision/test update.

## Do not do
iorapd enable, phh-secure, Vulkan/renderer forcing, fake 120Hz, aggressive min_free_kbytes, PPM/GED/GPU OC, random prop packs, RAM cleaners, drop_caches loops, dexopt everything to speed.

## v9.1 WIP build (local, not released)
- Built: `build-work/los-custom-v9.0.img` (name unchanged until version bump decision)
- Size: 1900544000 bytes
- Last verified SHA256: e6f776f58e21807c50f3a811e697fb22315807c9feef21310a4a7ec48cb6f3f0 (before audio-prop follow-up; rebuild to refresh hash)
- Changes vs v9.0: baked perf-tune adds `add_random=0` and boot_completed-gated animation scaling; adds one-shot `fstrim-boot` service/script; device-fixes 20-perf synced; explicit v8 allow-drop removes unused `media/bootanimation.zip`, foreign treble overlays (keeps OPPO/MTK/generic), and dead `priv-app/Tag` (NFC stack removed); adds `ro.cph1909.repack.version=v9.1-wip`, `ro.cph1909.repack.device=CPH1909`, `ro.cph1909.repack.build=2026-12-26`; adds AAudio MMAP-disable props (`aaudio.mmap_policy=2`, `aaudio.mmap_exclusive_policy=2`) as a low-risk fix for MTK/GSI audio-start video freeze reports (Facebook video freezes when audio on; Instagram reported OK).
- Tests: `python3 -m unittest discover -s tests` => 40 tests, OK (1 skipped: v8 ref image not present) before this follow-up.
- Note: local rebuild hash may vary across runs if upstream tooling is non-deterministic; size/e2fsck/integrity/tests are the gates.

## Crash-log capture
Use `scripts/collect-crash-logs.sh` before reboot when the "app crashes then won't reopen" symptom appears.
