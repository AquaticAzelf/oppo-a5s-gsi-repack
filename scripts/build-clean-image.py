#!/usr/bin/env python3
"""Clean, hyper-optimized offline LineageOS 17.1 builder for OPPO A5s / CPH1909.

Uses only unprivileged e2fsprogs (debugfs, resize2fs, e2fsck) so it runs on a
host without loop-mount privileges. The upstream Andy Yan LineageOS 17.1 GSI
is the base; verified v8.0 artifacts and CPH1909-specific fixes are folded in.
Nothing is flashed by this script.
"""
import hashlib
import io
import os
import pathlib
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
IMAGE_SIZE = 1900544000
FS_SIZE_BLOCKS = IMAGE_SIZE // 4096  # 464000 blocks = 1900544000 bytes
DEFAULT_BASE_XZ = pathlib.Path(
    os.environ.get("BASE_GSI_XZ", "/run/media/azelf/963C8DAE3C8D8A47/Users/Azelf/Downloads/lineage-17.1-20210808-UNOFFICIAL-treble_arm64_avS.img.xz")
)
FALLBACK_BASE_XZ = ROOT / "inputs/lineage-17.1-20210808-UNOFFICIAL-treble_arm64_avS.img.xz"
V8_REF = pathlib.Path(os.environ.get("V8_REF_IMAGE", "/tmp/opencode/los-custom-v8.0.img"))
ARTIFACTS = ROOT / "inputs/v8-artifacts"
DEVICE_FIXES = ROOT / "scripts/device-fixes"
WORK = ROOT / "build-work"
OUTPUT = WORK / "los-custom-v9.0.img"
STAGE = WORK / "staging"

LABEL_SYSTEM_FILE = "u:object_r:system_file:s0"

# ---------------------------------------------------------------------------
# debugfs primitives
# ---------------------------------------------------------------------------

def run_debugfs(img, commands, write=False, capture=False):
    """Run a batch of debugfs commands against img."""
    with tempfile.NamedTemporaryFile("w", prefix="cleanbuild-dfs-", delete=False) as f:
        f.write("\n".join(str(c) for c in commands) + "\n")
        batch = f.name
    try:
        args = ["debugfs"] + (["-w"] if write else []) + ["-f", batch, str(img)]
        r = subprocess.run(args, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"debugfs failed ({r.returncode}): {r.stderr.strip()[:400]}\n{r.stdout.strip()[-400:]}")
        return r.stdout
    finally:
        os.unlink(batch)


def apply_debugfs_batch(img, commands):
    return run_debugfs(img, commands, write=True)


def check_size(img):
    problems = []
    if not os.path.isfile(img):
        return [f"missing image: {img}"]
    size = os.path.getsize(img)
    if size != IMAGE_SIZE:
        problems.append(f"size {size} != expected {IMAGE_SIZE}")
    return problems


def _quoted(path):
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def exists(img, path):
    """True if path resolves in the ext4 image (uses debugfs stat)."""
    out = run_debugfs(img, [f"stat {_quoted('/' + path.lstrip('/'))}"])
    return "File not found by ext2_lookup" not in out and "Inode:" in out


def stage_payload(index, data):
    """Write a payload to a unique staging file (debugfs write aliases the source inode)."""
    local = STAGE / f"payload-{index:04d}.bin"
    local.write_bytes(data)
    return local


def list_files(img):
    """Return all regular-file paths (without leading /) in the ext4 image."""
    files = []
    for d in [""] + list_dirs(img):
        chunk = run_debugfs(img, ["ls -l " + _quoted("/" + d)])
        for ln in chunk.splitlines():
            m = re.match(r"^\s*(\d+)\s+([0-7]+)\s+\(\d+\)\s+\d+\s+\d+\s+(\d+)\s+(\d{1,2}-\w{3}-\d{4}\s+\d{2}:\d{2})\s+(\S+)$", ln)
            if not m:
                continue
            if (int(m.group(2), 8) & 0o170000) == 0o040000:
                continue
            name = m.group(5).strip()
            if name in (".", ".."):
                continue
            files.append((d + "/" + name).lstrip("/"))
    return sorted(set(files))


def list_dirs(img):
    """Return all directory paths (without leading /) recursively."""
    out = []
    pending = ["/"]
    seen = set()
    while pending:
        d = pending.pop()
        if d in seen:
            continue
        seen.add(d)
        chunk = run_debugfs(img, ["ls -p " + _quoted(d)])
        for ln in chunk.splitlines():
            m = re.match(r"^\s*/\d+/([0-7]+)/\d+/\d+/([^/]+)/", ln.strip())
            if not m:
                continue
            if int(m.group(1), 8) & 0o170000 != 0o040000:
                continue
            name = m.group(2)
            if name in (".", "..") or (d == "/" and name == "lost+found"):
                continue
            sub = d.rstrip("/") + "/" + name
            out.append(sub.lstrip("/"))
            pending.append(sub)
    return sorted(out)


def stat_is_dir(mode):
    return (mode & 0o170000) == 0o040000


def read_file(img, path):
    """Return exact bytes of a regular file inside the ext4 image."""
    with tempfile.NamedTemporaryFile(prefix="cleanbuild-read-", delete=False) as f:
        local = f.name
    try:
        run_debugfs(img, [f"dump {_quoted('/' + path.lstrip('/'))} {_quoted(local)}"])
        with open(local, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(local):
            os.unlink(local)


def get_label(img, path):
    out = run_debugfs(img, [f"ea_get {_quoted('/' + path.lstrip('/'))} security.selinux"])
    m = re.search(r'security\.selinux\s*\(\d+\)\s*=\s*"([^"]+)"', out)
    return m.group(1) if m else ""


def stat_file(img, path):
    """Return (uid, gid, mode) for a file/dir in the image."""
    out = run_debugfs(img, [f"stat {_quoted('/' + path.lstrip('/'))}"])
    u = re.search(r"User:\s+(\d+)", out)
    g = re.search(r"Group:\s+(\d+)", out)
    m = re.search(r"Mode:\s+0o?([0-7]+)", out)
    return (int(u.group(1)), int(g.group(1)), int(m.group(1), 8)) if (u and g and m) else None


# ---------------------------------------------------------------------------
# integrity checks (ZIP/DEX/ELF)
# ---------------------------------------------------------------------------

def _zip_ok(data):
    if not data.startswith(b"PK\x03\x04"):
        return False
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        return zf.testzip() is None
    except Exception:
        return False


def _dex_ok(data):
    if not data.startswith(b"dex\n"):
        return False
    if len(data) < 40:
        return False
    stored = struct.unpack_from("<I", data, 8)[0]
    return stored == zlib.adler32(data[12:])


def _elf_ok(data):
    if len(data) < 52 or not data.startswith(b"\x7fELF"):
        return False
    cls = data[4]
    if cls == 1:  # ELF32
        e_shoff, = struct.unpack_from("<I", data, 32)
        e_shentsize, e_shnum = struct.unpack_from("<HH", data, 46)
    elif cls == 2:  # ELF64
        if len(data) < 64:
            return False
        e_shoff, = struct.unpack_from("<Q", data, 40)
        e_shentsize, e_shnum = struct.unpack_from("<HH", data, 58)
    else:
        return False
    if e_shnum == 0 and e_shoff == 0:
        return True
    if e_shentsize < (40 if cls == 1 else 64):
        return False
    return 0 < e_shoff <= len(data) - e_shentsize * max(e_shnum, 1)


def verify_image_integrity(img):
    """Return a list of integrity problems (empty means clean)."""
    problems = []
    try:
        names = list_files(img)
    except Exception as e:
        return [f"cannot list files: {e}"]
    for name in names:
        if name.endswith((".jar", ".apk", ".zip")):
            data = read_file(img, name)
            if not _zip_ok(data):
                problems.append(f"BAD ZIP CRC: {name}")
            elif name.endswith(".jar") or name.endswith(".apk") or name.endswith(".zip"):
                try:
                    zf = zipfile.ZipFile(io.BytesIO(data))
                    for member in zf.namelist():
                        if re.search(r"classes\d*\.dex$", member):
                            if not _dex_ok(zf.read(member)):
                                problems.append(f"BAD DEX CHECKSUM: {name}!{member}")
                except zipfile.BadZipFile:
                    problems.append(f"BAD ZIP ENTRY: {name}")
        elif name.endswith(".dex"):
            data = read_file(img, name)
            if not _dex_ok(data):
                problems.append(f"BAD DEX CHECKSUM: {name}")
        elif name.endswith(".so") or "/lib" in name:
            data = read_file(img, name)
            if data.startswith(b"\x7fELF") and not _elf_ok(data):
                problems.append(f"BAD ELF: {name}")
    return problems


# ---------------------------------------------------------------------------
# build pipeline
# ---------------------------------------------------------------------------

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def unsparse(src, dst):
    """Convert Android sparse image to raw ext4 (or copy if already raw)."""
    with open(src, "rb") as f:
        magic = f.read(4)
    if magic == b"\x3a\xff\x26\xed":
        subprocess.run([sys.executable, str(ROOT / "scripts/unsparse.py"), src, dst], check=True)
    else:
        shutil.copyfile(src, dst)


def set_props(text, props):
    """Idempotently set key=value properties; preserves surrounding comments."""
    key_re = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*=\s*(.*)$")
    lines = text.splitlines()
    seen = set()
    out = []
    for line in lines:
        m = key_re.match(line)
        if m:
            key = m.group(1)
            if key in props:
                if key not in seen:
                    out.append(f"{key}={props[key]}")
                    seen.add(key)
                continue
        out.append(line)
    for key, value in props.items():
        if key not in seen:
            out.append(f"{key}={value}")
    # Collapse any duplicate keys inherited from the base image, keeping the
    # last value for keys we are not overriding.
    last_for_key = {}
    for i, line in enumerate(out):
        m = key_re.match(line)
        if m:
            last_for_key[m.group(1)] = i
    final = []
    for i, line in enumerate(out):
        m = key_re.match(line)
        if m and last_for_key.get(m.group(1)) != i:
            continue
        final.append(line)
    return "\n".join(final).rstrip() + "\n"


def rc_service(name, script, cls="late_start"):
    return f"""service {name} /system/bin/{script}
    class {cls}
    user root
    oneshot
"""


def build(base_xz=None, output=None, aggressive=True):
    base_xz = pathlib.Path(base_xz or (DEFAULT_BASE_XZ if DEFAULT_BASE_XZ.is_file() else FALLBACK_BASE_XZ))
    output = pathlib.Path(output or OUTPUT)
    if not base_xz.is_file():
        raise FileNotFoundError(f"upstream base GSI not found: {base_xz}")
    WORK.mkdir(parents=True, exist_ok=True)
    STAGE.mkdir(parents=True, exist_ok=True)
    raw = WORK / "base-gsi-raw.img"
    build_img = WORK / "los-custom-v9.0.img"

    print(f"[1/7] decompress base: {base_xz.name} (verified inputs)", flush=True)
    verify_inputs(base_xz)
    subprocess.run(["xz", "-dc", str(base_xz), "-o", str(STAGE / "base-gsi.img.xz.out")] if False else
                   ["sh", "-c", f"xz -dc {shlex_quote(str(base_xz))} > {shlex_quote(str(STAGE / 'base-gsi.img'))}"], check=True)
    base_raw = STAGE / "base-gsi.img"
    unsparse(base_raw, raw)
    os.remove(base_raw)

    print("[2/7] debloat on 3G filesystem, then shrink to exact published size", flush=True)
    subprocess.run(["resize2fs", "-f", str(raw), "786432"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # 3G headroom is required: the upstream GSI has extents past block 464000,
    # so resize2fs cannot shrink to 464000 until those files are removed.

    # Snapshot the base file list and labels for dependency-checked trimming.
    print("[3/7] dependency-checked debloat and hyper-optimization", flush=True)
    existing = set(list_files(raw))

    # All removals from the v8.0 recipe (owner-approved app removals + phh-su + VNDK trim).
    remove_exact = [
        "app/EasterEgg", "app/BasicDreams", "app/LiveWallpapersPicker", "app/Terminal",
        "app/Traceur", "app/NfcNci", "app/SecureElement", "app/PrintSpooler",
        "app/BuiltInPrintService", "app/PrintRecommendationService", "app/Profiles",
        "app/Backgrounds", "app/treble-overlay-nokia-pnx-8.1-x7-systemui",
        "app/treble-overlay-oneplus-op6t-systemui", "app/treble-overlay-xiaomi-mimix3-systemui",
        "app/treble-overlay-xiaomi-redminote6pro-systemui", "app/treble-overlay-telephony-caf-ims",
        "app/treble-overlay-telephony-slsi-ims", "priv-app/AudioFX", "priv-app/Updater",
        "priv-app/LineageSetupWizard", "product/app/Email", "product/app/Exchange2",
        "product/app/Jelly", "product/app/Recorder", "product/app/PhotoTable",
        "product/priv-app/Gallery2", "product/priv-app/Camera2", "product/priv-app/Contacts",
        "product/etc/permissions/com.android.contacts.xml", "xbin/su",
        "bin/phh-su", "etc/init/su.rc", "fonts/NotoSerifCJK-Regular.ttc",
        "bin/gdbserver", "bin/gdbserver64", "bin/strace", "bin/tcpdump", "bin/simpleperf",
        "priv-app/Tag",
    ]
    remove_dirs = [
        "lib/vndk-26", "lib/vndk-28", "lib/vndk-sp-26", "lib/vndk-sp-28",
        "lib64/vndk-26", "lib64/vndk-28", "lib64/vndk-sp-26", "lib64/vndk-sp-28",
    ]
    # Intentional v8 deltas (explicitly audited). Keep this list tiny.
    # bootanimation.zip: safe because debug.sf.nobootanimation=1 is baked and
    # v9 disables bootanim service behavior; removing payload only frees space
    # inside the fixed-size image.
    # priv-app/Tag: NFC stack (NfcNci/SecureElement) removed in v8; Tag is dead.
    v8_parity_allow_drop = {
        "media/bootanimation.zip",
        "priv-app/Tag",
    }
    keep_overlays = {
        "treble-overlay-NightMode.apk", "treble-overlay-devinputjack.apk",
        "treble-overlay-gestures.apk", "treble-overlay-mtk-ims.apk",
        "treble-overlay-misc-aod-systemui.apk", "treble-overlay-misc-aod.apk",
        "treble-overlay-misc-dt2w.apk", "treble-overlay-misc-minimal-brightness.apk",
        "treble-overlay-oppo-peqm00-systemui.apk", "treble-overlay-oppo-peqm00.apk",
        "treble-overlay-tethering.apk", "treble-overlay-webview.apk",
        "treble-overlay-wifi5g.apk",
    }

    def allow_v8_drop(path):
        if path in v8_parity_allow_drop:
            return True
        name = os.path.basename(path)
        return path.startswith("product/overlay/treble-overlay-") and path.endswith(".apk") and name not in keep_overlays

    if aggressive:
        # CPH1909-specific trims proven safe by the working v8.0 image:
        # foreign-vendor RRO overlays, VNDK 26/28 linker configs, ASan/UBSan
        # runtime libs, hyphenation data, editor configs, and convenience CLI
        # tools never used by Android boot or GMS. Never remove LineageOS
        # theme/nav/font overlays or OPPO/MTK/generic overlays.
        remove_exact += [
            "etc/ld.config.26.txt", "etc/ld.config.28.txt",
            "lib/libclang_rt.asan-arm-android.so",
            "lib64/libclang_rt.asan-aarch64-android.so",
            "lib/libclang_rt.ubsan_standalone-aarch64-android.so",
            "lib64/libclang_rt.ubsan_standalone-aarch64-android.so",
            "lib/libclang_rt.ubsan_standalone-arm-android.so",
            "lib/lib7z.so", "xbin/7z", "xbin/rsync", "xbin/nano", "xbin/unrar",
            "xbin/htop", "xbin/zip", "xbin/pigz", "xbin/wget",
            "usr/hyphen-data", "etc/nano", "etc/terminfo", "etc/textclassifier",
            "media/bootanimation.zip",
        ]
        # Only remove device-specific treble-overlay APKs for other vendors.

        overlay_files = {f for f in existing if f.startswith("product/overlay/treble-overlay-")
                         and f.endswith(".apk")}
        remove_exact += [f for f in overlay_files
                         if os.path.basename(f) not in keep_overlays]
        # phh device keymaps/conf files for other vendors; keep OPPO + generic.
        phh_files = {f for f in existing if f.startswith("phh/") and os.path.basename(f) not in
                     ("oppo-touchpanel.kl", "empty")}
        remove_exact += sorted(phh_files)

    # The known-good v8.0 image is the feature-parity baseline: never remove a
    # path that shipped in v8.0, even when an aggressive rule mentions it,
    # except explicitly audited allow-drops.
    if V8_REF.is_file():
        v8_files = set(list_files(str(V8_REF)))
        remove_exact = [p for p in remove_exact if allow_v8_drop(p) or
                        (p not in v8_files and not any(f.startswith(p + "/") for f in v8_files))]

    # Resolve directory targets to their contained files; debugfs rmdir is
    # unreliable on populated trees, so delete files deepest-first and then
    # prune empty directories with rmdir (never kill_file, which orphans inodes).
    all_dirs = set(list_dirs(raw))
    to_delete = set()
    for p in remove_exact:
        if p in existing:
            to_delete.add(p)
        elif p in all_dirs:
            to_delete.update(f for f in existing if f.startswith(p + "/"))
    for d in remove_dirs:
        to_delete.update(f for f in existing if f.startswith(d + "/"))

    # Dependency check: never delete a .so/.jar/.apk that another retained file
    # mentions by basename. VNDK 26/28 and their ld.config files are removed as
    # a coherent group (v8.0 boots without them), so exclude their configs from
    # the retained corpus to avoid self-protection.
    corpus_exclude = {
        "etc/ld.config.26.txt", "etc/ld.config.28.txt",
    }
    retained = existing - to_delete - corpus_exclude
    blob_corpus = []
    for f in retained:
        if f.endswith((".rc", ".xml", ".prop", ".json", ".sh", ".txt", ".conf", ".plist")) or "/" not in f:
            try:
                blob_corpus.append(read_file(raw, f).decode("latin-1", "ignore"))
            except Exception:
                pass
    corpus = "\n".join(blob_corpus)
    safe_delete = []
    explicit_delete = (set(remove_dirs) | corpus_exclude |
                       {"lib/libclang_rt.asan-arm-android.so",
                        "lib64/libclang_rt.asan-aarch64-android.so"})
    for p in sorted(to_delete):
        base = os.path.basename(p)
        if any(p == d or p.startswith(d + "/") for d in explicit_delete):
            safe_delete.append(p)
            continue
        if base.endswith((".so", ".jar", ".apk")) and len(base) > 6 and base in corpus:
            print(f"  SKIP delete (referenced): {p}")
            continue
        safe_delete.append(p)
    cmds = [f"rm {_quoted('/' + p)}" for p in sorted(safe_delete, key=lambda x: (-x.count("/"), x))]
    for i in range(0, len(cmds), 250):
        apply_debugfs_batch(raw, cmds[i:i+250])
    # Remove now-empty directory trees (deepest first).
    doomed_dirs = set(remove_exact) & all_dirs
    for d in remove_dirs:
        doomed_dirs.update(x for x in all_dirs if x == d or x.startswith(d + "/"))
    for p in remove_exact:
        if p in all_dirs:
            doomed_dirs.update(x for x in all_dirs if x.startswith(p + "/"))
    for d in sorted(doomed_dirs, key=lambda x: (-x.count("/"), x)):
        apply_debugfs_batch(raw, [f"rmdir {_quoted('/' + d)}"])
    print(f"  removed {len(safe_delete)} files", flush=True)

    print("[4/7] fold in verified v8.0 artifacts + CPH1909 fixes", flush=True)
    # Artifacts map: "<artifact filename>" -> ("<image path>", "<SELinux label>", <mode>)
    artifacts = [
        ("app__GoogleExtShared__GoogleExtShared.apk", "app/GoogleExtShared/GoogleExtShared.apk", "u:object_r:system_file:s0", 0o644),
        ("product__app__GoogleCalendarSyncAdapter__GoogleCalendarSyncAdapter.apk", "product/app/GoogleCalendarSyncAdapter/GoogleCalendarSyncAdapter.apk", "u:object_r:system_file:s0", 0o644),
        ("product__app__GoogleContactsSyncAdapter__GoogleContactsSyncAdapter.apk", "product/app/GoogleContactsSyncAdapter/GoogleContactsSyncAdapter.apk", "u:object_r:system_file:s0", 0o644),
        ("product__priv-app__ConfigUpdater__ConfigUpdater.apk", "product/priv-app/ConfigUpdater/ConfigUpdater.apk", "u:object_r:system_file:s0", 0o644),
        ("product__priv-app__GoogleExtServices__GoogleExtServices.apk", "product/priv-app/GoogleExtServices/GoogleExtServices.apk", "u:object_r:system_file:s0", 0o644),
        ("product__priv-app__GoogleRestore__GoogleRestore.apk", "product/priv-app/GoogleRestore/GoogleRestore.apk", "u:object_r:system_file:s0", 0o644),
        ("product__priv-app__GoogleServicesFramework__GoogleServicesFramework.apk", "product/priv-app/GoogleServicesFramework/GoogleServicesFramework.apk", "u:object_r:system_file:s0", 0o644),
        ("product__priv-app__Phonesky__Phonesky.apk", "product/priv-app/Phonesky/Phonesky.apk", "u:object_r:system_file:s0", 0o644),
        ("product__priv-app__PrebuiltGmsCore__PrebuiltGmsCore.apk", "product/priv-app/PrebuiltGmsCore/PrebuiltGmsCore.apk", "u:object_r:system_file:s0", 0o644),
        ("product__priv-app__SetupWizardPrebuilt__SetupWizardPrebuilt.apk", "product/priv-app/SetupWizardPrebuilt/SetupWizardPrebuilt.apk", "u:object_r:system_file:s0", 0o644),
        ("product__framework__com.google.android.dialer.support.jar", "product/framework/com.google.android.dialer.support.jar", "u:object_r:system_file:s0", 0o644),
        ("product__framework__com.google.android.maps.jar", "product/framework/com.google.android.maps.jar", "u:object_r:system_file:s0", 0o644),
        ("etc__security__cacerts__1b0f7e5c.0", "etc/security/cacerts/1b0f7e5c.0", "u:object_r:system_security_cacerts_file:s0", 0o644),
        ("etc__security__cacerts__8bec8a00.0", "etc/security/cacerts/8bec8a00.0", "u:object_r:system_security_cacerts_file:s0", 0o644),
        ("etc__security__fsverity__play_store_fsi_cert.der", "etc/security/fsverity/play_store_fsi_cert.der", "u:object_r:system_file:s0", 0o644),
        ("etc__security__fsverity__gms_fsverity_cert.der", "etc/security/fsverity/gms_fsverity_cert.der", "u:object_r:system_file:s0", 0o644),
        ("lib__vndk-27__libstagefright_omx.so", "lib/vndk-27/libstagefright_omx.so", "u:object_r:system_lib_file:s0", 0o644),
        ("lib__vndk-27__libstagefright_soft_xaacdec.so", "lib/vndk-27/libstagefright_soft_xaacdec.so", "u:object_r:system_lib_file:s0", 0o644),
    ]
    # All XML/permission/sysconfig artifacts -> mirror their path from filename.
    for art in sorted(ARTIFACTS.glob("*.xml")):
        dest = art.name.replace("__", "/")
        artifacts.append((art.name, dest, "u:object_r:system_file:s0", 0o644))
    # OPPO vendor-glue interface libs.
    for art in sorted(ARTIFACTS.glob("lib64__*.so")) + sorted(ARTIFACTS.glob("lib__*.so")):
        if "vndk-27" in art.name:
            continue
        dest = art.name.replace("__", "/")
        artifacts.append((art.name, dest, "u:object_r:system_lib_file:s0", 0o644))

    live = set(list_files(raw))
    write_cmds = []
    dirs = set()
    payload_index = 1000
    for art, dest, label, mode in artifacts:
        src = ARTIFACTS / art
        if not src.is_file():
            raise FileNotFoundError(f"missing verified artifact: {src}")
        d = os.path.dirname(dest)
        if d:
            parts = d.split("/")
            for i in range(1, len(parts) + 1):
                dirs.add("/" + "/".join(parts[:i]))
        local = stage_payload(payload_index, src.read_bytes())
        payload_index += 1
        target = _quoted("/" + dest)
        if dest in live:
            write_cmds.append(f"rm {target}")
        write_cmds.append(f"write {_quoted(str(local))} {target}")
        write_cmds.append(f"sif {target} uid 0")
        write_cmds.append(f"sif {target} gid 0")
        write_cmds.append(f"sif {target} mode 0100{mode:o}")
        write_cmds.append(f"ea_set {target} security.selinux {_quoted(label)}")
        live.add(dest)

    extra_files = {
        "etc/init/98-permissive.rc": (
            rc_service("permissive", "permissive.sh").encode(), 0o644),
        "bin/permissive.sh": (
            b"#!/system/bin/sh\n"
            b"# On this stock boot ramdisk /system/etc/init 'on' triggers do not fire;\n"
            b"# service blocks do. setenforce must not be blocked by SELinux policy.\n"
            b"setenforce 0\n", 0o755),
        "bin/zram-init.sh": (
            b"#!/system/bin/sh\n"
            b"# zram swap setup (1536M lz4) - KB recipe\n"
            b"[ -e /sys/block/zram0/disksize ] || exit 0\n"
            b"cat /proc/swaps | grep -q zram0 && exit 0\n"
            b"echo 1 > /sys/block/zram0/reset\n"
            b"echo lz4 > /sys/block/zram0/comp_algorithm\n"
            b"echo 1536M > /sys/block/zram0/disksize\n"
            b"mkswap /dev/block/zram0\n"
            b"swapon /dev/block/zram0\n", 0o755),
        "etc/init/zram.rc": (rc_service("zram-init", "zram-init.sh").encode(), 0o644),
        "etc/init/99-factoryhal-stop.rc": (rc_service("factoryhal-stop", "factoryhal-stop.sh", "main").encode(), 0o644),
        "bin/factoryhal-stop.sh": (
            b"#!/system/bin/sh\n"
            b"# interfaces.factoryInterface@1.0-service SIGSEGV-crashloops on CPH1909.\n"
            b"# Wait until the vendor HAL has had a chance to start, then stop it.\n"
            b"while [ \"$(getprop sys.boot_completed)\" != \"1\" ]; do\n"
            b"    sleep 2\n"
            b"done\n"
            b"stop interfaces.factoryInterface@1.0-service\n", 0o755),
        "etc/init/99-camerahal-watchdog.rc": (rc_service("camerahal-watchdog", "camerahal-watchdog.sh", "late_start").encode(), 0o644),
        "bin/camerahal-watchdog.sh": (
            b"#!/system/bin/sh\n"
            b"# Ensure camerahalserver publishes media.camera (legacy Camera API\n"
            b"# getService hang fixes black YouTube screen). Low-overhead 5-minute\n"
            b"# check; only starts when the init service is known and not running.\n"
            b"(\n"
            b"  while [ \"$(getprop sys.boot_completed)\" != \"1\" ]; do\n"
            b"    sleep 2\n"
            b"  done\n"
            b"  sleep 5\n"
            b"  while true; do\n"
            b"    svc=\"$(getprop init.svc.camerahalserver)\"\n"
            b"    [ -z \"$svc\" ] || [ \"$svc\" = \"running\" ] || start camerahalserver\n"
            b"    sleep 300\n"
            b"  done\n"
            b") </dev/null >/dev/null 2>&1 &\n"
            b"exit 0\n", 0o755),
        "etc/init/99-perf-tune.rc": (rc_service("perf-tune", "perf-tune.sh", "late_start").encode(), 0o644),
        "etc/init/99-fstrim-boot.rc": (rc_service("fstrim-boot", "fstrim-boot.sh", "late_start").encode(), 0o644),
        "bin/fstrim-boot.sh": (
            b"#!/system/bin/sh\n"
            b"# One-shot fstrim after boot (eMMC maintenance). Safe to run; Android may also schedule fstrim.\n"
            b"while [ \"$(getprop sys.boot_completed)\" != \"1\" ]; do sleep 5; done\n"
            b"sleep 30\n"
            b"fstrim -v /data >/dev/null 2>&1\n"
            b"fstrim -v /cache >/dev/null 2>&1\n"
            b"exit 0\n", 0o755),        "bin/perf-tune.sh": (
            b"#!/system/bin/sh\n"
            b"# Tier-A runtime tuning baked into /system (no /data script needed).\n"
            b"w() { [ -e \"$1\" ] && echo \"$2\" > \"$1\" 2>/dev/null; }\n"
            b"for dev in mmcblk0 mmcblk1; do\n"
            b"    q=\"/sys/block/$dev/queue\"\n"
            b"    [ -d \"$q\" ] || continue\n"
            b"    case \"$(cat \"$q/scheduler\" 2>/dev/null)\" in\n"
            b"        *deadline*) w \"$q/scheduler\" deadline ;;\n"
            b"    esac\n"
            b"    w \"$q/read_ahead_kb\" 128\n"
            b"    w \"$q/nr_requests\" 128\n"
            b"    w \"$q/iostats\" 0\n"
            b"    w \"$q/add_random\" 0\n"
            b"    w \"$q/rq_affinity\" 1\n"
            b"    w \"$q/rotational\" 0\n"
            b"done\n"
            b"w /proc/sys/vm/dirty_ratio 10\n"
            b"w /proc/sys/vm/dirty_background_ratio 5\n"
            b"w /proc/sys/vm/dirty_expire_centisecs 1000\n"
            b"w /proc/sys/vm/dirty_writeback_centisecs 200\n"
            b"w /proc/sys/vm/swappiness 100\n"
            b"w /proc/sys/vm/page-cluster 0\n"
            b"w /proc/sys/vm/watermark_scale_factor 125\n"
            b"w /proc/sys/vm/min_free_kbytes 16384\n"
            b"w /proc/sys/vm/vfs_cache_pressure 150\n"
            b"w /proc/sys/vm/stat_interval 20\n"
            b"w /dev/stune/top-app/schedtune.boost 5\n"
            b"w /dev/stune/top-app/schedtune.prefer_idle 1\n"
            b"w /dev/stune/foreground/schedtune.boost 0\n"
            b"w /dev/stune/background/schedtune.boost 0\n"
            b"w /proc/sys/kernel/sched_tunable_scaling 0\n"
            b"w /proc/sys/kernel/sched_latency_ns 10000000\n"
            b"w /proc/sys/kernel/sched_min_granularity_ns 1500000\n"
            b"w /proc/sys/kernel/sched_wakeup_granularity_ns 1000000\n"
            b"w /proc/sys/kernel/sched_child_runs_first 1\n"
            b"# Apply animation scales after settings provider is ready.\n"
            b"while [ \"$(getprop sys.boot_completed)\" != \"1\" ]; do sleep 2; done\n"
            b"settings put global window_animation_scale 0.5 >/dev/null 2>&1\n"
            b"settings put global transition_animation_scale 0.5 >/dev/null 2>&1\n"
            b"settings put global animator_duration_scale 0.5 >/dev/null 2>&1\n", 0o755),
    }
    for dest, (data, mode) in extra_files.items():
        d = os.path.dirname(dest)
        parts = d.split("/")
        for i in range(1, len(parts) + 1):
            dirs.add("/" + "/".join(parts[:i]))
        local = stage_payload(payload_index, data)
        payload_index += 1
        target = _quoted("/" + dest)
        if dest in live:
            write_cmds.append(f"rm {target}")
        write_cmds.append(f"write {_quoted(str(local))} {target}")
        write_cmds.append(f"sif {target} uid 0")
        write_cmds.append(f"sif {target} gid 0")
        write_cmds.append(f"sif {target} mode 0100{mode:o}")
        write_cmds.append(f"ea_set {target} security.selinux {_quoted(LABEL_SYSTEM_FILE)}")
        live.add(dest)

    existing_dirs = set(list_dirs(raw))
    mkdir_cmds = []
    for d in sorted(dirs):
        if d.lstrip("/") in existing_dirs:
            continue
        mkdir_cmds.append(f"mkdir {_quoted(d)}")
        mkdir_cmds.append(f"sif {_quoted(d)} uid 0")
        mkdir_cmds.append(f"sif {_quoted(d)} gid 0")
        mkdir_cmds.append(f"sif {_quoted(d)} mode 040755")
        if d == "/etc/security/cacerts":
            label = "u:object_r:system_security_cacerts_file:s0"
        elif "/lib" in d:
            label = "u:object_r:system_lib_file:s0"
        else:
            label = LABEL_SYSTEM_FILE
        mkdir_cmds.append(f"ea_set {_quoted(d)} security.selinux {_quoted(label)}")
    if mkdir_cmds:
        apply_debugfs_batch(raw, mkdir_cmds)
    # debugfs write refuses to overwrite an existing file; rm first. Keep each
    # file's rm/write/metadata commands in ONE batch so the inode mode is set
    # while the write's inode is still current.
    # Rebuild exact batch windows at "rm " boundaries: each file's batch is
    # [rm?] + write + sif*4 + ea_set, never split across a batch boundary.
    batches = []
    cur = []
    for cmd in write_cmds:
        if cmd.startswith("rm "):
            if cur:
                batches.append(cur)
            cur = [cmd]
        else:
            cur.append(cmd)
            if cmd.startswith("ea_set "):
                batches.append(cur)
                cur = []
    if cur:
        batches.append(cur)
    for batch in batches:
        apply_debugfs_batch(raw, batch)
    print(f"  added {len(artifacts) + len(extra_files)} files", flush=True)

    print("[5/7] bake CPH1909 properties", flush=True)
    bp = set_props(read_file(raw, "build.prop").decode("utf-8", "replace"), {
        "ro.surface_flinger.max_frame_buffer_acquired_buffers": "3",
        "ro.lmk.kill_heaviest_task": "true",
        "ro.lmk.kill_timeout_ms": "1000",
        "debug.sf.nobootanimation": "1",
        "persist.sys.qcom-brightness": "2047",
        "persist.sys.phh.disable_audio_effects": "1",
        "persist.traced.enable": "0",
        "persist.traced_perf.enable": "0",
        "ro.logd.size": "256K",
        "ro.logd.size.stats": "64K",
        "dalvik.vm.dex2oat-threads": "2",
        "dalvik.vm.boot-dex2oat-threads": "2",
        # MTK/GSI audio HAL: disable AAudio MMAP to avoid audio-start stalls
        # (e.g. Facebook video freezes when audio turns on; Insta may use a
        # different path). Low risk: falls back to legacy audio path.
        "aaudio.mmap_policy": "2",
        "aaudio.mmap_exclusive_policy": "2",
        "ro.cph1909.repack.version": "v9.1-wip",
        "ro.cph1909.repack.device": "CPH1909",
        "ro.cph1909.repack.build": "2026-12-26",
    })
    pd = set_props(read_file(raw, "etc/prop.default").decode("utf-8", "replace"), {
        "ro.iorapd.enable": "false",
        "dalvik.vm.dex2oat-Xmx": "384m",
    })
    prop_cmds = []
    for idx, (dest, data) in enumerate((("build.prop", bp.encode()), ("etc/prop.default", pd.encode())), start=payload_index):
        target = _quoted("/" + dest)
        if exists(raw, dest):
            prop_cmds.append(f"rm {target}")
        local = stage_payload(idx, data)
        prop_cmds.append(f"write {_quoted(str(local))} {target}")
        prop_cmds.append(f"sif {target} uid 0")
        prop_cmds.append(f"sif {target} gid 0")
        prop_cmds.append(f"sif {target} mode 0100644" if dest == "build.prop"
                         else f"sif {target} mode 0100600")
        prop_cmds.append(f"ea_set {target} security.selinux {_quoted(LABEL_SYSTEM_FILE)}")
    batches = []
    cur = []
    for cmd in prop_cmds:
        if cmd.startswith("rm "):
            if cur:
                batches.append(cur)
            cur = [cmd]
        else:
            cur.append(cmd)
            if cmd.startswith("ea_set "):
                batches.append(cur)
                cur = []
    if cur:
        batches.append(cur)
    for batch in batches:
        apply_debugfs_batch(raw, batch)

    print("[6/7] shrink to exact published size, fsck / integrity", flush=True)
    r0 = subprocess.run(["e2fsck", "-fy", str(raw)], capture_output=True, text=True)
    if r0.returncode != 0:
        raise RuntimeError(f"pre-shrink e2fsck failed ({r0.returncode}): {r0.stdout[-600:]}")
    r_resize = subprocess.run(["resize2fs", "-f", str(raw), str(FS_SIZE_BLOCKS)], capture_output=True, text=True)
    if r_resize.returncode != 0:
        raise RuntimeError(f"resize2fs failed: {r_resize.stderr[-600:]}")
    assert os.path.getsize(raw) == IMAGE_SIZE, os.path.getsize(raw)
    r = subprocess.run(["e2fsck", "-fy", str(raw)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"e2fsck failed ({r.returncode}): {r.stdout[-600:]}")
    problems = verify_image_integrity(raw)
    if problems:
        raise RuntimeError("integrity problems:\n" + "\n".join(problems[:20]))

    shutil.move(str(raw), str(output))
    digest = sha256(output)
    (output.parent / (output.name + ".sha256")).write_text(digest + f"  {output.name}\n")
    print(f"[7/7] BUILD OK: {output} ({os.path.getsize(output)} bytes, sha256 {digest})", flush=True)
    return output


BASE_GSI_SHA256 = "636a5d7aed365d909abb00f02aff3fc4c547d98cd338e1781118756b08b550ac"
INPUT_MANIFEST = ROOT / "inputs/SHA256SUMS"
ARTIFACT_MANIFEST = ARTIFACTS / "ARTIFACT_SHA256.txt"


def verify_inputs(base_xz):
    """Fail before any mutation if the base XZ, artifacts or fix scripts drift."""
    problems = []
    if sha256(base_xz) != BASE_GSI_SHA256:
        problems.append(f"wrong base GSI XZ: {base_xz}")
    if INPUT_MANIFEST.is_file():
        for raw in INPUT_MANIFEST.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            expected, rel = line.split(None, 1)
            rel = rel.strip().lstrip("*")
            path = (ROOT / rel) if not os.path.isabs(rel) else pathlib.Path(rel)
            if rel.endswith("lineage-17.1-20210808-UNOFFICIAL-treble_arm64_avS.img.xz"):
                path = pathlib.Path(base_xz)
            if not path.is_file():
                problems.append(f"missing input: {rel}")
            elif sha256(path) != expected:
                problems.append(f"hash mismatch: {rel}")
    if not ARTIFACT_MANIFEST.is_file():
        problems.append(f"missing artifact manifest: {ARTIFACT_MANIFEST}")
    else:
        for raw in ARTIFACT_MANIFEST.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            expected, name = line.split(None, 1)
            name = name.strip().lstrip("*").replace("__", "/")
            p = ARTIFACTS / name
            if not p.is_file():
                # Manifest entries are artifact filenames with "__" separators;
                # names containing "/" are already image paths.
                p = ARTIFACTS / name.replace("/", "__")
            if not p.is_file() or sha256(p) != expected:
                problems.append(f"v8 artifact mismatch/missing: {name}")
    if problems:
        raise RuntimeError("input verification failed:\n" + "\n".join(problems))


def shlex_quote(s):
    return shlex.quote(str(s))


if __name__ == "__main__":
    build()
