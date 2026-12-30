#!/usr/bin/env bash
# Collect Wi-Fi failure diagnostics (run while Wi-Fi is broken, before reboot).
# Usage: ./scripts/collect-wifi-logs.sh [output-dir]
set -euo pipefail
OUT="${1:-./wifi-logs-$(date +%Y%m%d-%H%M%S)}"
mkdir -p "$OUT"
adb wait-for-device
{
  echo "== date =="; date -u
  echo "== getprop wifi =="
  adb shell getprop | grep -iE "wifi|wlan|conn|mtk" || true
  echo "== dumpsys wifi =="
  adb shell dumpsys wifi | sed -n '1,220p' || true
  echo "== dumpsys connectivity =="
  adb shell dumpsys connectivity | sed -n '1,120p' || true
  echo "== wifi service state =="
  adb shell getprop init.svc.wpa_supplicant
  adb shell getprop init.svc.hostapd
  adb shell getprop init.svc.wificond
  adb shell getprop init.svc.vendor.wifi_hal_legacy
  echo "== ip link =="
  adb shell ip link show || true
  echo "== dmesg wlan/conn =="
  adb shell dmesg | grep -iE "wlan|wifi|conninfra|wmt|fm|bt|drv|cfg80211" | tail -200 || true
  echo "== logcat wifi =="
  adb logcat -d -b all | grep -iE "Wifi|wpa_supplicant|wificond|WifiManager|ConnectivityService|Supplicant|wlan|conninfra|mtk" | tail -300 || true
} >"$OUT/wifi-diag.txt" 2>&1
adb shell dumpsys wifi >"$OUT/dumpsys-wifi.txt" 2>&1 || true
adb logcat -d -b all >"$OUT/logcat-all.txt" 2>&1 || true
echo "Saved Wi-Fi diagnostics to $OUT"
