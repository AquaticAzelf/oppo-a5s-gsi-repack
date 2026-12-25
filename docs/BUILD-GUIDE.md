# BUILD GUIDE — how this ROM image is produced

The system image is **fully reproducible** from public inputs. No stock OPPO
dumps are needed for the build itself — only the vendor image requires
binaries from your own device (Phase 0 backups of the flash guide).

## Inputs

| Input | Source |
|---|---|
| LineageOS 17.1 GSI base | Andy Yan's `lineage-17.1 ... arm64_avS` build (SourceForge `andyyan-gsi`) |
| BiTGApps Core (arm64, Android 10) | bitgapps.io |
| libxaac source | AOSP `platform/external/libxaac` (Apache-2.0) |
| Android NDK (r27b) | developer.android.com — builds the xHE-AAC decoder |
| WSL2 (Alpine) + e2fsprogs | image surgery: sparse → ext4 → mount → modify → fsck |
| Your device's own `vendor` backup | from the flash guide's Phase 0 (`mtk.py r vendor`) |

## Where the scripts expect things

Every script resolves the repo root automatically from its own location, so a
plain `git clone` works with no editing. If you keep the working tree somewhere
else, set `PROJECT_ROOT`:

```sh
export PROJECT_ROOT=/path/to/oppo-a5s-gsi-repack
```

Intermediate trees (`work/`, `build/`, `analysis/`, `xaac-project/`) are
created under that root and are git-ignored.

## Pipeline overview

```
GSI .img.xz ──unsparse.py──▶ raw ext4 ──resize2fs──▶ mount
   │
   ├─ scripts/stage-bitg.py      (stage BiTGApps Core into product/, curated)
   ├─ scripts/build-image.sh     (the recipe — see below)
   ├─ scripts/build-opt-system.sh (v9.0: bake the performance props)
   ├─ e2fsck -f                  (filesystem must be clean)
   └─ repack / copy              → los-custom-v9.0.img  (+ sha256)
```

## Image size and where the images live

The published system image is **1,900,544,000 bytes** (see
`release/SHA256SUMS.txt`). The `resize2fs ... 3G` line in `build-image.sh` is the
*filesystem* target, not the shipped file size; the two had never been
reconciled in the recipe. `build-image.sh` now enforces the published size with
an `EXPECTED_SYSTEM_SIZE` gate and aborts if the exported image differs. If a
future base GSI legitimately changes the size, update the gate and
`release/SHA256SUMS.txt` together, deliberately.

The large images are **not in git** (`.gitignore` excludes `*.img`, `*.7z`,
`*.gz`, `*.zip`). They are attached to the
[Releases](https://github.com/AquaticAzelf/oppo-a5s-gsi-repack/releases): v9.0
carries the system image, v7.1 still carries the unchanged vendor and boot
images. `scripts/verify-image.sh` checks the size and the live filesystem.

## What build-image.sh does, in order

1. Removes 30+ apps (curated debloat list — read the `REMOVE` block).
2. Strips `phh-su`, `xbin/su`, `etc/init/su.rc` (Magisk is the only root) and
   makes sure **no** `phh/secure` flag exists (it force-sets Enforcing).
3. Trims VNDK 26/28 + sp variants (~360 MB — this vendor uses only 27).
4. Bakes the SELinux-permissive "shotgun" rc (5 boot stages) and the zram
   service — **every added file gets an explicit SELinux label** (a missing
   label once caused unlabeled-file chaos — don't skip them).
5. Appends persist props (brightness 2047, audio effects off).
6. Installs the xHE-AAC decoder: `libstagefright_soft_xaacdec.so` + the
   **patched `libstagefright_omx.so`** — the OMX registry binary-patch
   replaces the unused FLAC-encoder slot with an `OMX.google.xaac.decoder`
   component (same-length strings, in-place, layout-safe).
7. Stages BiTGApps (GMS+Play) with permission XMLs and default-permissions.
8. Adds GlobalSign certs + the 8 vendor-glue interface libs from the stock
   system tree (ktv/soter/fingerprint/face service stubs).
9. `e2fsck -f` → export → sha256.

## The v9.0 performance props (also baked)

`scripts/build-opt-system.sh` runs **after** `build-image.sh` and edits two
files inside the mounted image:

| File | Property | Value |
|---|---|---|
| `build.prop` | `ro.surface_flinger.max_frame_buffer_acquired_buffers` | `3` |
| `build.prop` | `ro.lmk.kill_timeout_ms` | `1000` |
| `build.prop` | `debug.sf.nobootanimation` | `1` |
| `etc/prop.default` | `ro.iorapd.enable` | `false` |

The script verifies each value **inside the mounted image** before unmounting
and fails the build if any of them did not apply. It also asserts the file size
is unchanged and runs `e2fsck -fn`.

`ro.iorapd.enable=false` is deliberate — see [PERFORMANCE.md](PERFORMANCE.md)
§3.4. Enabling it crash-loops the daemon every 5 seconds on this kernel.

> A raw `grep` of the finished image **cannot** verify a property change:
> deleted ext4 blocks still hold stale copies of the old value. Read the live
> file instead — `scripts/read-ext4-file.py` does this without needing
> e2fsprogs.

## The xHE-AAC decoder build

`scripts/build-xaac-omx.sh` + `xaac-package.py`: compiles AOSP libxaac
(armv7 + NEON, NDK r27b, era-matched source), links it against the vndk-27
OMX headers, bakes `SimpleSoftOMXComponent` (missing from Oreo-era vndk), and
produces the registry-patched OMX lib. The patch is 3 same-length binary
replacements:

```
OMX.google.flac.encoder  →  OMX.google.xaac.decoder
audio_encoder.flac       →  audio_decoder.aac
flacenc                  →  xaacdec
```

## The vendor image

`scripts/build-vendor.sh` takes **your own** stock vendor backup (never ours —
get it from your Phase 0 backup) and adds, purely additively:

- 6× 64-bit linker stubs (`ktv`, `cryptoeng`, `fingerprintpay`, `face`,
  `soter`, `fingerprintservice`) into `/vendor/lib64`
- 2× 32-bit stubs (`face`, `faceservice`) into `/vendor/lib`
- `etc/media_codecs_google_audio.xml` with the xAAC decoder entry
- everything labeled `u:object_r:vendor_file:s0`, then `e2fsck -f`

The release's `vendor-custom.img` was produced exactly this way.

## Boot image

The release boot image is the stock boot **patched by the Magisk app**
(v30.7). No kernel changes, no ramdisk changes — Magisk only. To reproduce:
patch your own stock boot with any Magisk 30.x app ("Select and Patch a
File"). `scripts/boot-repack.py` exists for advanced boot surgery and is
byte-identical roundtrip-tested against this device's boot format.
