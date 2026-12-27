"""Host-only regression tests. No phone access or boot image generation."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("packer", ROOT / "tools/pack-device-bootimg.py")
packer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packer)


def fake_shim(size, text_offset=0x80000, flags=0xA):
    shim = bytearray(336)
    struct.pack_into("<QQQ", shim, 8, text_offset, len(shim) + size, flags)
    shim[56:60] = b"ARM\x64"
    return bytes(shim)


class HeaderTests(unittest.TestCase):
    def test_compile_passes_distinct_header_and_relocation_defines(self):
        with tempfile.TemporaryDirectory() as name:
            scratch = Path(name)
            seen = {}

            def toolchain(cmd, **kwargs):
                if "--target=aarch64-none-elf" in cmd:
                    seen.update(x[2:].split("=", 1) for x in cmd if x.startswith("-D") and "=" in x)
                elif "-O" in cmd:
                    fields = fake_shim(int(seen["FD_SIZE"], 0),
                                       int(seen["IMAGE_TEXT_OFFSET"], 0),
                                       int(seen["IMAGE_FLAGS"], 0))
                    Path(cmd[-1]).write_bytes(fields)
                elif "-n" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="0000000000000150 T _Payload\n")
                return subprocess.CompletedProcess(cmd, 0)

            with mock.patch.object(packer.subprocess, "run", side_effect=toolchain):
                result = packer.compile_shim(ROOT / "uefi", 0x80800000, 0x400000, True, scratch, [])
            self.assertEqual(seen["FD_BASE"], "0x80800000")
            self.assertEqual(seen["IMAGE_TEXT_OFFSET"], "0x80000")
            self.assertEqual(seen["IMAGE_FLAGS"], "0xa")
            self.assertEqual(struct.unpack_from("<QQQ", result, 8), (0x80000, 0x400150, 0xA))

    def test_detects_bad_header(self):
        with tempfile.TemporaryDirectory() as name:
            scratch = Path(name)
            (scratch / "shim.bin").write_bytes(fake_shim(0x400000, text_offset=0x80800000))
            def toolchain(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, stdout="0000000000000150 T _Payload\n")
            with mock.patch.object(packer.subprocess, "run", side_effect=toolchain):
                with self.assertRaisesRegex(SystemExit, "text_offset"):
                    packer.compile_shim(ROOT / "uefi", 0x80800000, 0x400000, True, scratch, [])

    def test_header_only_never_requires_firmware_or_creates_image(self):
        with tempfile.TemporaryDirectory() as name:
            output = Path(name) / "not-created" / "boot.img"
            buf = io.StringIO()
            with mock.patch.object(packer, "compile_shim", return_value=fake_shim(0x400000)), contextlib.redirect_stdout(buf):
                status = packer.main(["--device", str(ROOT), "--uefi", str(ROOT / "uefi"),
                                      "--fd", str(Path(name) / "missing.fd"),
                                      "--dtb", str(Path(name) / "missing.dtb"),
                                      "--header-check-only", "-o", str(output)])
            self.assertEqual(status, 0)
            report = json.loads(buf.getvalue())
            self.assertFalse(report["boot_image_created"])
            self.assertFalse(report["hardware_tested"])
            self.assertFalse(output.parent.exists())

    def test_c21y_pack_fails_before_any_image_creation(self):
        with tempfile.TemporaryDirectory() as name:
            output = Path(name) / "not-created" / "boot.img"
            with self.assertRaisesRegex(SystemExit, "packaging blocked"):
                packer.main(["--device", str(ROOT), "--uefi", str(ROOT / "uefi"), "-o", str(output)])
            self.assertFalse(output.parent.exists())

    @unittest.skipUnless(shutil.which("cc"), "C preprocessor unavailable")
    def test_actual_assembly_preprocessor_separates_fields(self):
        result = subprocess.run(
            ["cc", "-E", "-P", "-x", "assembler-with-cpp",
             "-DFD_BASE=0x80800000", "-DFD_SIZE=0x400000",
             "-DREQUIRES_KERNEL_HEADER=1", "-DIMAGE_TEXT_OFFSET=0x80000",
             "-DIMAGE_FLAGS=0xA", str(ROOT / "uefi/BootShim/BootShim.S")],
            check=True, capture_output=True, text=True).stdout
        self.assertRegex(result, r"_StackBase:\s*\.quad 0x80000")
        self.assertRegex(result, r"_FdBase:\s*\.quad 0x80800000")
        self.assertRegex(result, r"\.quad 0xA")

    @unittest.skipUnless(all(shutil.which(x) for x in ("clang", "llvm-objcopy", "llvm-nm")),
                         "AArch64 LLVM toolchain unavailable")
    def test_real_assembler_header_only(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(packer.main(["--device", str(ROOT), "--uefi", str(ROOT / "uefi"),
                                          "--header-check-only"]), 0)
        self.assertEqual(json.loads(buf.getvalue())["result"], "PASS")


if __name__ == "__main__":
    unittest.main()
