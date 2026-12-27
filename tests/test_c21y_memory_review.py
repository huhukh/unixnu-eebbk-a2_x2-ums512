import importlib.util
from pathlib import Path
import unittest

MODULE = Path(__file__).resolve().parents[1] / "tools/c21y-memory-review.py"
SPEC = importlib.util.spec_from_file_location("review", MODULE)
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)

SYNTHETIC = """===== Live device tree: memory cells and reservations (big-endian bytes) =====
#address-cells:
 00 00 00 02
#size-cells:
 00 00 00 02
memory@10000000/reg:
 00 00 00 00 10 00 00 00 00 00 00 00 01 00 00 00
reserved-memory/#address-cells:
 00 00 00 02
reserved-memory/#size-cells:
 00 00 00 02
reserved-memory/ranges:
node: reserved-memory/test@10100000
reserved-memory/test@10100000/reg:
 00 00 00 00 10 10 00 00 00 00 00 00 00 10 00 00
node: reserved-memory/dynamic
reserved-memory/dynamic/size:
 00 00 00 00 00 01 00 00
[exit=0]
===== Linux physical memory resource map =====
10000000-100fffff : System RAM
10200000-10ffffff : System RAM
[exit=0]
"""

class MemoryReview(unittest.TestCase):
    def test_decode_and_subtract(self):
        result = review.review(SYNTHETIC)
        self.assertFalse(result["uefi_boot_authorized"])
        self.assertEqual(result["dram_ranges"][0]["end_exclusive"], "0x11000000")
        self.assertEqual(result["reserved_ranges"][0]["base"], "0x10100000")
        gaps = result["dt_arithmetic_gaps_not_safe_allocations"]
        self.assertEqual([(g["base"],g["end_exclusive"]) for g in gaps],
                         [("0x10000000","0x10100000"),("0x10200000","0x11000000")])
        self.assertTrue(any("dynamic" in x for x in result["blockers"]))

    def test_window_conflicts_and_uncertainty(self):
        windows = [("inside",0x10000000,0x1000),("crosses",0x100ff000,0x2000),
                   ("outside",0x20000000,0x1000)]
        statuses = [x["status"] for x in review.review(SYNTHETIC,windows)["window_checks"]]
        self.assertEqual(statuses,["UNPROVEN_FOR_UEFI","KNOWN_CONFLICT","KNOWN_CONFLICT"])

    def test_malformed_missing_and_zeroed(self):
        result = review.review(SYNTHETIC.replace("10000000-100fffff","00000000-00000000")
                                  .replace("10200000-10ffffff","00000000-00000000"))
        self.assertFalse(result["linux_system_ram"])
        self.assertTrue(any("zeroed" in x for x in result["blockers"]))
        self.assertFalse(review.review("")["dram_ranges"])
        self.assertEqual(review.review("", [("candidate", 0x1000, 0x1000)])["window_checks"][0]["status"], "UNPROVEN_FOR_UEFI")
        with self.assertRaises(ValueError):
            review.decode_reg(bytes(7),2,2)

    def test_nonidentity_translation_blocks(self):
        result = review.review(SYNTHETIC.replace("reserved-memory/ranges:\n",
            "reserved-memory/ranges:\n 00 00 00 01\n"))
        self.assertFalse(result["reserved_ranges"])
        self.assertFalse(result["uefi_boot_authorized"])

if __name__ == "__main__":
    unittest.main()
