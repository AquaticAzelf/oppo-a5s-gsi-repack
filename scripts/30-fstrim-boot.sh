#!/system/bin/sh
# One-shot fstrim after boot (eMMC maintenance). Safe to run; Android may also schedule fstrim.
while [ "$(getprop sys.boot_completed)" != "1" ]; do sleep 5; done
sleep 30
fstrim -v /data >/dev/null 2>&1
fstrim -v /cache >/dev/null 2>&1
exit 0
