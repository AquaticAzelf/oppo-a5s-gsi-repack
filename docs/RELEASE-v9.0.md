# v9.0 verification / handoff (system-only)

## What this is
- Built from verified Andy Yan LineageOS 17.1 (Android 10) PHH GSI base (`lineage-17.1-20210808-UNOFFICIAL-treble_arm64_avS.img.xz`, SHA256 verified before build).
- Repacked offline with `scripts/build-clean-image.py` + `debugfs/e2fsck/resize2fs` (no source rebuild of APKs/framework).
- v8.0 feature parity kept (no v8 files removed). v9 adds/bakes CPH1909 fixes and removes safe bloat.

## Built artifact
- File: `build-work/los-custom-v9.0.img`
- Size: `1900544000` bytes (exact)
- SHA256: `c0fdd1c07c2c8877a58a165b05cf5fe7ca0b28f81cf45dcf140c7af028df67c9`

## Offline verification (passed)
- `python3 -m unittest discover -s tests` => 39 tests OK
- `e2fsck -fn` => clean (rc 0)
- `verify_image_integrity()` => no bad ZIP CRC, no bad DEX checksum (APK/JAR/standalone), no broken ELF section headers
- No duplicate prop keys in `build.prop` / `etc/prop.default`
- v8-only missing files: none
- Forbidden/broken artifacts absent (`phh-su`, Camera2 AOSP, bad 32-bit zygote libs issue fixed by design)

## What v9 includes (baked in system image)
- CPH1909 fixes: permissive mode service, zram init, factoryHAL stop, cameraHAL watchdog, perf-tune (deadline/VM/stune/CFS + 0.5 animations).
- CPH1909 props: SF triple-buffer prop, LMK tuning, brightness/audio/iorapd/traced/logd/dex2oat tuning.
- GMS/v8 artifacts and OPPO/MTK compatibility kept; VNDK 26/28 removed; foreign treble overlays removed (OPPO/MTK/generic kept).

## Flash handoff (SAFE, keeps /data)
Use **system only**. Do NOT flash vendor/boot unless you intend to. Do NOT wipe/format Data.

### Option A (TWRP, preferred when BROM is flaky)
1. Copy `los-custom-v9.0.img` to phone/SD/OTG.
2. TWRP: **Install → Install Image → select `los-custom-v9.0.img` → Partition: System** → swipe.
3. TWRP: **Wipe → Advanced Wipe → tick Dalvik/ART Cache + Cache ONLY** (do NOT tick Data, do NOT Format Data).
4. Reboot System. First boot may take several minutes.

### Option B (mtkclient BROM, one partition per session)
1. Verify SHA256.
2. Phone fully off. Enter BROM (CPH1909: hold **Vol Up + Vol Down**, plug USB; black screen = BROM. If needed try Vol Down only).
3. `python mtk.py w system /path/to/los-custom-v9.0.img` (or `scripts/flash-one.sh`).
4. Then do TWRP cache+dalvik wipe only, reboot.

## DO NOT
- Do NOT flash `preloader`, `boot1/2`, `nvram`, `nvdata`, `seccfg`, `lk/lk2`, `md1img`, `tee1/tee2`.
- Do NOT Format Data / Factory Reset for a normal system update.
- Do NOT tick Data in Advanced Wipe.
