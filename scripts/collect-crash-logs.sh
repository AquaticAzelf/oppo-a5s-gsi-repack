#!/bin/sh
# Collect crash diagnostics from a connected CPH1909 (run BEFORE reboot).
set -eu
OUT="${1:-./crash-logs-$(date +%Y%m%d-%H%M%S)}"
mkdir -p "$OUT"
adb wait-for-device
adb shell getprop ro.product.model > "$OUT/model.txt" 2>&1 || true
adb shell uptime > "$OUT/uptime.txt" 2>&1 || true
adb shell dumpsys webviewupdate > "$OUT/webviewupdate.txt" 2>&1 || true
adb shell dumpsys meminfo > "$OUT/meminfo.txt" 2>&1 || true
adb shell cat /proc/pressure/memory > "$OUT/pressure-memory.txt" 2>&1 || true
adb shell dumpsys activity processes > "$OUT/activity-processes.txt" 2>&1 || true
adb shell dumpsys dropbox --print > "$OUT/dropbox.txt" 2>&1 || true
adb shell logcat -b crash -d > "$OUT/logcat-crash.txt" 2>&1 || true
adb shell logcat -d > "$OUT/logcat.txt" 2>&1 || true
adb shell df -h > "$OUT/df.txt" 2>&1 || true
adb shell getprop > "$OUT/getprop.txt" 2>&1 || true
echo "saved to $OUT"
