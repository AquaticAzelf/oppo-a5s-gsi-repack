#!/system/bin/sh
# Ensure the MediaTek camera HAL publishes media.camera.
# Without it, apps calling the legacy Camera API (e.g. YouTube at
# startup) block forever in getService("media.camera") -> black screen.
# Fixes the class of failure at boot, then watches every 60s and
# restarts camerahalserver if it stops/dies while the phone is up.
(
  while [ "$(getprop sys.boot_completed)" != "1" ]; do
    sleep 2
  done
  sleep 5
  while true; do
    if [ "$(getprop init.svc.camerahalserver)" != "running" ]; then
      start camerahalserver
      sleep 5
    fi
    sleep 60
  done
) </dev/null >/dev/null 2>&1 &
exit 0
