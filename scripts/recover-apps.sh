#!/bin/sh
# Non-destructive recovery helper for "apps crash then won't reopen" symptom.
# Usage:
#   scripts/recover-apps.sh                 # diagnostics + soft recovery
#   scripts/recover-apps.sh com.pkg.name    # also force-stop one app
set -eu
PKG="${1:-}"
adb wait-for-device
echo "== webview =="
adb shell dumpsys webviewupdate 2>/dev/null | grep -E "Current WebView package|Valid package|preferred" || true
echo "== memory =="
adb shell dumpsys meminfo 2>/dev/null | grep -E "Total RAM|Free RAM|Used RAM|Lost RAM|ZRAM" | head -10 || true
echo "== data =="
adb shell df -h /data 2>/dev/null | tail -1 || true
if [ -n "$PKG" ]; then
  echo "== force-stop $PKG =="
  adb shell am force-stop "$PKG" || true
fi
echo "== soft recovery =="
adb shell cmd activity kill-all 2>/dev/null || true
echo "Killed cached background processes (safe). If a specific app still won't open, update Android System WebView + Chrome, then reboot."
