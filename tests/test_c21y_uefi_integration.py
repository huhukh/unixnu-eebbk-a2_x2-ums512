"""Static/host-only checks of the optional C21Y loader integration."""
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "uefi/Platforms/Unisoc/c21yPkg"


class Integration(unittest.TestCase):
    def test_loader_components_are_consistent_and_conditional(self):
        dsc = (PKG / "c21y.dsc").read_text()
        fdf = (PKG / "c21y.fdf").read_text()
        modules = (
            "UniXNUPkg/Application/UniXNU/UniXNU.inf",
            "UniXNUPkg/Driver/UniXNUDxe/UniXNUDxe.inf",
            "UniXNUPkg/Driver/UniXNURamDiskDxe/UniXNURamDiskDxe.inf",
            "DarwinBootPkg/Driver/DarwinBoot.inf",
        )
        for source in (dsc, fdf):
            blocks = re.findall(r"!if \$\(C21Y_ENABLE_XNU\) == 1\n(.*?)!endif", source, re.S)
            for module in modules:
                self.assertEqual(sum(block.count(module) for block in blocks), 1)
                self.assertEqual(source.count(module), 1)
            for forbidden in ("bbkA2Pkg/", "SprdGopDxe/", "SprdSdhciMmcHostDxe/"):
                self.assertNotIn(forbidden, source)
        self.assertIn("DEFINE C21Y_ENABLE_XNU         = 0", dsc)
        self.assertIn("SerialPortLib|MdePkg/Library/BaseSerialPortLibNull/BaseSerialPortLibNull.inf", dsc)
        self.assertIn("MdeModulePkg/Core/Dxe/DxeMain.inf", fdf)

    def test_memory_map_still_empty(self):
        source = (PKG / "Library/MemoryMapLib/MemoryMapLib.c").read_text()
        self.assertIn("*MemoryDescriptor = NULL;", source)
        self.assertIn("*MemoryDescriptorCount = 0;", source)

    def test_build_script_shell_syntax(self):
        subprocess.run(["sh", "-n", str(ROOT / "uefi/build-c21y.sh")], check=True)

    def test_integration_rejects_missing_core_checkout(self):
        with tempfile.TemporaryDirectory() as td:
            result = subprocess.run(["sh", str(ROOT / "uefi/build-c21y.sh")],
                env={"PATH": "/usr/bin:/bin", "HOME": td, "C21Y_ENABLE_XNU": "1",
                     "C21Y_ENV": td + "/unused.sh", "C21Y_FD_BASE": "0x80800000"},
                capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("C21Y_UNIXNU", result.stderr)


if __name__ == "__main__":
    unittest.main()
