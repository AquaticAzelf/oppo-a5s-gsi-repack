#!/bin/sh
# Quick on-device verification for v9.1 WIP (read-only checks).
set -eu
adb wait-for-device
echo "== version =="
adb shell getprop ro.cph1909.repack.version
adb shell getprop ro.cph1909.repack.device
adb shell getprop ro.cph1909.repack.build
echo "== boot =="
adb shell getprop sys.boot_completed
adb shell getenforce
echo "== key props =="
for p in ro.surface_flinger.max_frame_buffer_acquired_buffers ro.lmk.kill_timeout_ms debug.sf.nobootanimation ro.iorapd.enable persist.sys.phh.disable_audio_effects; do
  echo "$p=$(adb shell getprop "$p" | tr -d '\r')"
done
echo "== services =="
for s in zygote zygote64 system_server keystore surfaceflinger camerahalserver; do
  echo "$s=$(adb shell getprop init.svc.$s | tr -d '\r')"
done
echo "== memory =="
adb shell cat /proc/swaps | head -2
adb shell dumpsys meminfo | grep -E "Total RAM|Free RAM|Used RAM|ZRAM" | head -5
echo "== vm =="
for f in page-cluster watermark_scale_factor dirty_ratio dirty_background_ratio swappiness min_free_kbytes; do
  echo "$f=$(adb shell cat /proc/sys/vm/$f 2>/dev/null | tr -d '\r')"
done
echo "== io =="
adb shell "cat /sys/block/mmcblk0/queue/read_ahead_kb /sys/block/mmcblk0/queue/scheduler /sys/block/mmcblk0/queue/add_random 2>/dev/null" || true
