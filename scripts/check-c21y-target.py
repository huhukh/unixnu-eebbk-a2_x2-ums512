"""Check the actual linked deployment target against the 20F66 device profile."""
import struct
import sys
import tomllib
from pathlib import Path

profile = Path(__file__).resolve().parents[1] / "os-profiles/ios-16.5-20F66/profile.toml"
spec = tomllib.loads(profile.read_text())
if (spec["os"]["ios_version"], spec["ipsw"]["version"], spec["ipsw"]["build"]) != ("16.5", "16.5", "20F66"):
    raise SystemExit("Wrong RMX3261 kernel or IPSW target")
path, = map(Path, sys.argv[1:])
with path.open("rb") as f:
    magic, cpu, subtype, kind, count, size, _, _ = struct.unpack("<8I", f.read(32))
    if (magic, cpu, subtype) != (0xfeedfacf, 0x100000c, 0) or size > path.stat().st_size - 32:
        raise SystemExit("Expected arm64 Mach-O")
    commands = f.read(size)
offset, versions = 0, []
for _ in range(count):
    cmd, length = struct.unpack_from("<II", commands, offset)
    if length < 8 or length % 8 or offset + length > size:
        raise SystemExit("Malformed Mach-O command")
    if cmd == 0x32:
        if length < 24:
            raise SystemExit("Truncated LC_BUILD_VERSION")
        versions.append(struct.unpack_from("<II", commands, offset + 8))
    offset += length
if offset != size or versions != [(2, 0x100500)]:
    raise SystemExit(f"{path}: expected iOS 16.5, got {versions}")
print(f"PASS: {path} ARM64 deployment matches iOS 16.5 (20F66)")
