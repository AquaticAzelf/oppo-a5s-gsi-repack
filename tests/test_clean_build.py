"""Regression tests for the clean offline LineageOS 17.1 image builder.

Run with: python -m unittest discover -s tests -v
"""
import hashlib
import io
import os
import pathlib
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD = ROOT / "scripts/build-clean-image.py"
V8_REF = pathlib.Path(os.environ.get("V8_REF_IMAGE", "/tmp/opencode/los-custom-v8.0.img"))
V9_IMG = ROOT / "build-work/los-custom-v9.0.img"


def load_builder():
    ns = {"__name__": "build_clean_image", "__file__": str(BUILD)}
    exec(compile(BUILD.read_text(encoding="utf-8"), str(BUILD), "exec"), ns)
    return ns


def make_tiny_image(files):
    """Create a small ext4 image with {path: bytes} entries; returns path."""
    tmp = tempfile.mkdtemp(prefix="cleanbuild-test-")
    img = os.path.join(tmp, "tiny.img")
    subprocess.run(["truncate", "-s", "32M", img], check=True)
    subprocess.run(["mkfs.ext4", "-q", "-F", img], check=True)
    batch = []
    dirs = set()
    for path, data in files.items():
        parts = path.strip("/").split("/")
        for i in range(1, len(parts)):
            dirs.add("/" + "/".join(parts[:i]))
        local = os.path.join(tmp, "payload.bin")
        with open(local, "wb") as f:
            f.write(data)
        batch.append(f"mkdir {d}" for d in sorted(dirs))
        batch.append(f"write {local} /{path}")
    flat = []
    for item in batch:
        if isinstance(item, str):
            flat.append(item)
        else:
            flat.extend(item)
    batchfile = os.path.join(tmp, "batch")
    with open(batchfile, "w") as f:
        f.write("\n".join(flat) + "\n")
    subprocess.run(["debugfs", "-w", "-f", batchfile, img], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return img


class CleanBuildInterfaceTests(unittest.TestCase):
    def test_published_size_gate_is_1900544000(self):
        b = load_builder()
        self.assertEqual(b["IMAGE_SIZE"], 1900544000)

    def test_read_file_returns_exact_bytes(self):
        b = load_builder()
        img = make_tiny_image({"etc/init/99-test.rc": b"hello world\n"})
        self.assertEqual(b["read_file"](img, "etc/init/99-test.rc"), b"hello world\n")

    def test_list_files_and_dirs_recurse(self):
        b = load_builder()
        img = make_tiny_image({"a/b/c/deep.txt": b"d", "top.txt": b"t"})
        self.assertIn("a/b/c/deep.txt", b["list_files"](img))
        self.assertIn("top.txt", b["list_files"](img))
        for d in ("a", "a/b", "a/b/c"):
            self.assertIn(d, b["list_dirs"](img))

    def test_set_props_collapses_duplicates(self):
        b = load_builder()
        out = b["set_props"]("ro.foo=1\nro.foo=2\nro.keep=yes\n", {"ro.foo": "9"})
        self.assertEqual(out.count("ro.foo="), 1)
        self.assertIn("ro.foo=9", out)
        self.assertIn("ro.keep=yes", out)

    def test_input_manifest_covers_all_v8_artifacts(self):
        b = load_builder()
        listed = {}
        for raw in b["ARTIFACT_MANIFEST"].read_text().splitlines():
            if not raw.strip():
                continue
            digest, name = raw.split(None, 1)
            listed[name.strip().lstrip("*").replace("/", "__")] = digest
        artifacts = {p.name for p in b["ARTIFACTS"].iterdir()
                     if p.is_file() and p.name != "ARTIFACT_SHA256.txt"}
        self.assertEqual(sorted(listed), sorted(artifacts))

    def test_verify_inputs_rejects_wrong_base(self):
        b = load_builder()
        with tempfile.TemporaryDirectory() as td:
            bad = pathlib.Path(td) / "bad.img.xz"
            bad.write_bytes(b"not the base")
            with self.assertRaises(RuntimeError):
                b["verify_inputs"](bad)



    def test_builder_perf_tune_contains_safe_tunables(self):
        src = (pathlib.Path(__file__).resolve().parents[1] / "scripts" / "build-clean-image.py").read_text()
        for needle in (
            '/proc/sys/vm/page-cluster', '/proc/sys/vm/watermark_scale_factor', '/proc/sys/vm/min_free_kbytes',
            '/proc/sys/vm/dirty_ratio', '/proc/sys/vm/dirty_background_ratio', 'add_random',
            'read_ahead_kb', 'rq_affinity', 'iostats', 'fstrim-boot.sh',
            'sys.boot_completed', 'schedtune.boost',
        ):
            self.assertIn(needle, src)
        fix = (pathlib.Path(__file__).resolve().parents[1] / "scripts" / "device-fixes" / "20-perf.sh").read_text()
        for needle in ('add_random', 'vfs_cache_pressure', 'stat_interval', 'window_animation_scale'):
            self.assertIn(needle, fix)

class IntegrityTests(unittest.TestCase):
    def test_verified_v8_image_has_no_integrity_problems(self):
        if not V8_REF.is_file():
            self.skipTest("v8 reference image not present")
        b = load_builder()
        self.assertEqual(b["verify_image_integrity"](str(V8_REF)), [])

    def test_corrupt_zip_is_detected(self):
        b = load_builder()
        good = b"PK\x03\x04" + b"x" * 64
        img = make_tiny_image({"framework/broken.jar": good})
        problems = b["verify_image_integrity"](img)
        self.assertTrue(any("broken.jar" in p for p in problems), problems)

    def test_corrupt_elf_is_detected(self):
        b = load_builder()
        # Valid ELF32 magic/class, deliberately out-of-range section header offset.
        hdr = bytearray(b"\x7fELF\x01\x01\x01" + b"\x00" * 9 + b"\x00" * 40)
        struct.pack_into("<HHIIIIIIHHHHHH", hdr, 16, 3, 40, 1, 0, 52, 0, 0x999999, 0, 52, 40, 3, 40, 0, 0)
        img = make_tiny_image({"lib/libbroken.so": bytes(hdr) + b"\x00" * 128})
        problems = b["verify_image_integrity"](img)
        self.assertTrue(any("libbroken.so" in p for p in problems), problems)

    def test_elf64_out_of_range_shoff_is_detected(self):
        b = load_builder()
        hdr = bytearray(b"\x7fELF\x02\x01\x01" + b"\x00" * 9 + b"\x00" * 48)
        struct.pack_into("<HHIQQQIHHHHHH", hdr, 16, 3, 62, 1, 0, 0, 0x999999, 0, 64, 0, 0, 64, 3, 0)
        img = make_tiny_image({"lib64/libbad64.so": bytes(hdr) + b"\x00" * 128})
        problems = b["verify_image_integrity"](img)
        self.assertTrue(any("libbad64.so" in p for p in problems), problems)

    @staticmethod
    def _dex(bad_checksum=False):
        dex = bytearray(b"dex\n039\x00" + b"\x00" * 24 + b"payload")
        struct.pack_into("<I", dex, 32, len(dex))
        csum = zlib.adler32(bytes(dex[12:])) ^ (0xFFFFFFFF if bad_checksum else 0)
        struct.pack_into("<I", dex, 8, csum & 0xFFFFFFFF)
        return bytes(dex)

    def test_apk_inner_dex_checksum_is_verified(self):
        b = load_builder()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("classes.dex", self._dex(bad_checksum=True))
        img = make_tiny_image({"product/app/Bad/Bad.apk": buf.getvalue()})
        problems = b["verify_image_integrity"](img)
        self.assertTrue(any("BAD DEX" in p and "Bad.apk" in p for p in problems), problems)

    def test_standalone_dex_checksum_is_verified(self):
        b = load_builder()
        img = make_tiny_image({"framework/bad.dex": self._dex(bad_checksum=True)})
        problems = b["verify_image_integrity"](img)
        self.assertTrue(any("bad.dex" in p for p in problems), problems)


class BuiltImageTests(unittest.TestCase):
    def setUp(self):
        if not V9_IMG.is_file():
            self.skipTest("v9 image not present")

    def test_size_gate_on_built_image(self):
        b = load_builder()
        self.assertEqual(b["check_size"](str(V9_IMG)), [])

    def test_built_image_is_e2fsck_clean(self):
        r = subprocess.run(["e2fsck", "-fn", str(V9_IMG)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout[-1200:])

    def test_required_v8_properties_are_present(self):
        b = load_builder()
        bp = b["read_file"](str(V9_IMG), "build.prop").decode("utf-8", "replace")
        pd = b["read_file"](str(V9_IMG), "etc/prop.default").decode("utf-8", "replace")
        for line in (
            "ro.surface_flinger.max_frame_buffer_acquired_buffers=3",
            "ro.lmk.kill_heaviest_task=true",
            "ro.lmk.kill_timeout_ms=1000",
            "debug.sf.nobootanimation=1",
            "persist.sys.phh.disable_audio_effects=1",
            "dalvik.vm.dex2oat-threads=2",
            "aaudio.mmap_policy=2",
            "aaudio.mmap_exclusive_policy=2",
            "ro.cph1909.repack.version=v9.1-wip",
            "ro.cph1909.repack.device=CPH1909",
            "ro.cph1909.repack.build=2026-12-26",
        ):
            self.assertIn(line, bp)
        self.assertIn("ro.iorapd.enable=false", pd)
        self.assertIn("dalvik.vm.dex2oat-Xmx=384m", pd)

    def test_no_duplicate_property_keys(self):
        b = load_builder()
        for name in ("build.prop", "etc/prop.default"):
            text = b["read_file"](str(V9_IMG), name).decode("utf-8", "replace")
            keys = [l.split("=", 1)[0].strip() for l in text.splitlines()
                    if "=" in l and not l.lstrip().startswith("#")]
            dupes = sorted({k for k in keys if keys.count(k) > 1})
            self.assertEqual(dupes, [], f"{name}: {dupes}")

    def test_extra_fix_services_are_baked(self):
        b = load_builder()
        names = b["list_files"](str(V9_IMG))
        for p in ("etc/init/98-permissive.rc", "bin/permissive.sh",
                  "etc/init/99-factoryhal-stop.rc", "bin/factoryhal-stop.sh",
                  "etc/init/99-camerahal-watchdog.rc", "bin/camerahal-watchdog.sh",
                  "etc/init/99-perf-tune.rc", "bin/perf-tune.sh",
                  "etc/init/99-fstrim-boot.rc", "bin/fstrim-boot.sh"):
            self.assertIn(p, names)
        rc = b["read_file"](str(V9_IMG), "etc/init/99-factoryhal-stop.rc").decode()
        self.assertIn("class main", rc)
        self.assertNotIn("post_fs_data", rc)
        perf = b["read_file"](str(V9_IMG), "bin/perf-tune.sh").decode()
        for needle in ("/proc/sys/vm/page-cluster", "/proc/sys/vm/watermark_scale_factor", "/proc/sys/vm/dirty_ratio",
                       "read_ahead_kb", "add_random", "rq_affinity", "schedtune.boost",
                       "window_animation_scale"):
            self.assertIn(needle, perf)

    def test_v8_feature_parity_and_vndk_trim(self):
        b = load_builder()
        names = set(b["list_files"](str(V9_IMG)))
        allow_drop = {
            # boot animation payload is unused: debug.sf.nobootanimation=1 is baked.
            "media/bootanimation.zip",
            # NFC stack removed (NfcNci/SecureElement); Tag is dead on CPH1909.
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
        def allowed(path):
            name = path.rsplit("/", 1)[-1]
            return path in allow_drop or (path.startswith("product/overlay/treble-overlay-") and path.endswith(".apk") and name not in keep_overlays)
        if V8_REF.is_file():
            v8 = set(b["list_files"](str(V8_REF)))
            missing = {p for p in (v8 - names) if not allowed(p)}
            self.assertEqual(missing, set(), "v8-only files missing from v9")
        self.assertNotIn("media/bootanimation.zip", names)
        self.assertFalse(any(p == "priv-app/Tag" or p.startswith("priv-app/Tag/") for p in names), "Tag should be removed")
        leftover_foreign = [p for p in names if p.startswith("product/overlay/treble-overlay-") and p.rsplit("/",1)[-1] not in keep_overlays]
        self.assertEqual(leftover_foreign, [], leftover_foreign)
        for prefix in ("lib/vndk-26/", "lib/vndk-28/", "lib/vndk-sp-26/", "lib/vndk-sp-28/",
                       "lib64/vndk-26/", "lib64/vndk-28/", "lib64/vndk-sp-26/", "lib64/vndk-sp-28/"):
            self.assertEqual([p for p in names if p.startswith(prefix)], [], prefix)
        self.assertIn("lib/vndk-27/libstagefright_soft_xaacdec.so", names)

    def test_phh_su_and_forbidden_apps_are_absent(self):
        b = load_builder()
        names = set(b["list_files"](str(V9_IMG)))
        for gone in ("bin/phh-su", "etc/init/su.rc", "xbin/su",
                     "product/priv-app/Camera2/Camera2.apk",
                     "product/etc/permissions/com.android.contacts.xml",
                     "fonts/NotoSerifCJK-Regular.ttc",
                     "bin/gdbserver", "bin/gdbserver64", "bin/strace",
                     "bin/tcpdump", "bin/simpleperf",
                     "etc/ld.config.26.txt", "etc/ld.config.28.txt"):
            self.assertNotIn(gone, names)

    def test_added_files_are_regular_with_expected_modes_and_labels(self):
        b = load_builder()
        expected = {
            "build.prop": (0o644, "u:object_r:system_file:s0"),
            "etc/prop.default": (0o600, "u:object_r:system_file:s0"),
            "etc/init/98-permissive.rc": (0o644, "u:object_r:system_file:s0"),
            "bin/permissive.sh": (0o755, "u:object_r:system_file:s0"),
            "bin/zram-init.sh": (0o755, "u:object_r:system_file:s0"),
            "etc/init/99-factoryhal-stop.rc": (0o644, "u:object_r:system_file:s0"),
            "bin/factoryhal-stop.sh": (0o755, "u:object_r:system_file:s0"),
            "etc/init/99-camerahal-watchdog.rc": (0o644, "u:object_r:system_file:s0"),
            "bin/camerahal-watchdog.sh": (0o755, "u:object_r:system_file:s0"),
            "etc/security/cacerts/1b0f7e5c.0": (0o644, "u:object_r:system_security_cacerts_file:s0"),
            "etc/security/cacerts/8bec8a00.0": (0o644, "u:object_r:system_security_cacerts_file:s0"),
            "lib/vndk-27/libstagefright_omx.so": (0o644, "u:object_r:system_lib_file:s0"),
            "lib/vndk-27/libstagefright_soft_xaacdec.so": (0o644, "u:object_r:system_lib_file:s0"),
            "lib/android.frameworks.faceservice@1.0.so": (0o644, "u:object_r:system_lib_file:s0"),
            "lib64/vendor.oppo.hardware.biometrics.face@1.0.so": (0o644, "u:object_r:system_lib_file:s0"),
        }
        for path, (mode, label) in expected.items():
            st = b["stat_file"](str(V9_IMG), path)
            self.assertIsNotNone(st, path)
            self.assertEqual((st[0], st[1]), (0, 0), path)
            self.assertEqual(st[2] & 0o177777, mode, path)
            self.assertEqual(b["get_label"](str(V9_IMG), path), label, path)

    def test_added_directories_are_labeled(self):
        b = load_builder()
        for d in ("app/GoogleExtShared", "product/priv-app/Phonesky",
                  "product/priv-app/PrebuiltGmsCore", "etc/security/fsverity"):
            self.assertEqual(b["get_label"](str(V9_IMG), d), "u:object_r:system_file:s0", d)


if __name__ == "__main__":
    unittest.main()
