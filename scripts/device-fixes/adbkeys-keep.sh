#!/system/bin/sh
# Re-authorize the PC adb key after boot (ADB auth breaks with Zygisk on this ROM)
KEY="QAAAANHTu0fPmnRXw1w4ESZNCwH8tEse+V1sxemOryD9KepClM6H4CZD2DWkKb+n7SVY4SNaaDTZu+Ra+/lCVUWijkFYRspf8Ze1bzgqz4TUZ4naA8xV8DyWp0gUp7bDP+lOiF77ynmV8icSLZD89RKJQjkaO8VrbOQV4xyOzWXHNvMKqa+mGgkThLb9SK28HvqpX2nXZstvcgBBhN+jVAJVVLebjufE3PLCT7JnCKlXldTPmjjHH9A8d2ENWRG5ufKXDHK+qfbWUFDxMj83H6sUQAFeTKpLsMSatoU9XyS4ltlqHLPPaqEJhrzrxr5yQo1bs7FT4vAhsALudeNfthi4SXLyPxnys9GFW6pF2cAEgfZPquxp1gBoVpMWsksSOUNjqh6dHFx3vDH74MLK6N84I0qSocX24VtJpUAYaFiOHLfe4deY7U3q14+tiAz805+NG9BtATiFjLoL3Ull9958n3XocTQB4EhlxX0KyTU7JZl1PHdTfWJXjdqJ99ha12w4K8h/O43ELXWVsadwJ3ipj/IKzFRVLtefPdDSVi5jDLlBCgm6d5zo7XjGVxxag3P0qN7ovOfYFCPxj+txFjCYaocTYONlen80CdXjaPpGAgdAXZVRMQmGewBL32iqgx/4JeyU/a6ZXYfy5wvN7AhFb5n4eE+aKFfLmmcxxxbNOJ8kV+KLnAEAAQA= Azelf@PC"
F=/data/misc/adb/adb_keys
if ! grep -qF "$KEY" "$F" 2>/dev/null; then
  echo "$KEY" >> "$F"
  chmod 644 "$F"
  setprop ctl.restart adbd
fi
