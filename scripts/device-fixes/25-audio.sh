#!/system/bin/sh
# 25-audio.sh — MTK/PHH GSI audio workaround for CPH1909
#
# Symptom: some apps (e.g. Facebook) freeze video when audio starts; others
# (e.g. Instagram) may work. Common on MTK GSI with broken AAudio MMAP path.
# Fix: force AAudio to legacy (non-MMAP) path. Low risk / reversible.
#
# Apply now:  su -c 'sh /sdcard/25-audio.sh'
# Or copy to /data/adb/post-fs-data.d/25-audio.sh (chmod 755).

LOG=/data/local/tmp/audio-fix.log
exec >>"$LOG" 2>&1
echo "=== $(date) audio-fix ==="

# 2 = AAUDIO_POLICY_NEVER (disable MMAP)
resetprop -n aaudio.mmap_policy 2 2>/dev/null || setprop aaudio.mmap_policy 2
resetprop -n aaudio.mmap_exclusive_policy 2 2>/dev/null || setprop aaudio.mmap_exclusive_policy 2

# Optional (commented): force OMX over codec2 if video+audio still stalls.
# resetprop -n debug.stagefright.ccodec 0 2>/dev/null || setprop debug.stagefright.ccodec 0

echo "aaudio.mmap_policy=$(getprop aaudio.mmap_policy)"
echo "aaudio.mmap_exclusive_policy=$(getprop aaudio.mmap_exclusive_policy)"
echo "=== done ==="
