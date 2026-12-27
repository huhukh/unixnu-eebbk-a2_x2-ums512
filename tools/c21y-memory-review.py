#!/usr/bin/env python3
"""Review a C21Y ADB audit without generating or authorizing a UEFI memory map."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

LIMIT = 1 << 64
HEX_BYTES = re.compile(r"^(?:[0-9a-fA-F]{2}(?:\s+|$))+$")
IOMEM = re.compile(r"^\s*([0-9a-fA-F]+)-([0-9a-fA-F]+)\s*:\s*(.*?)\s*$")
DT_TITLE = "Live device tree: memory cells and reservations"
IO_TITLE = "Linux physical memory resource map"


def sections(text):
    result = {}
    name = None
    for line in text.splitlines():
        match = re.fullmatch(r"===== (.+) =====", line.strip())
        if match:
            name = match.group(1)
            result.setdefault(name, [])
        elif name:
            result[name].append(line)
    return result


def section_with_prefix(parts, prefix):
    return next((v for k, v in parts.items() if k.startswith(prefix)), [])


def dt_properties(lines):
    props, nodes = {}, set()
    current = None
    for line in lines:
        line = line.strip()
        if line.startswith("node: reserved-memory/"):
            nodes.add(line.split(": ", 1)[1])
            current = None
            continue
        if line.endswith(":") and re.fullmatch(r"[\w#@,./+\-]+:", line):
            current = line[:-1]
            props.setdefault(current, bytearray())
        elif current and HEX_BYTES.fullmatch(line):
            props[current].extend(bytes.fromhex(line))
        elif line:
            current = None
    return {key: bytes(value) for key, value in props.items()}, nodes


def count(props, name):
    raw = props.get(name)
    if raw is None or len(raw) != 4:
        raise ValueError(f"missing or malformed {name}")
    n = int.from_bytes(raw, "big")
    if not 1 <= n <= 2:
        raise ValueError(f"unsupported {name}={n}")
    return n


def decode_reg(raw, ac, sc):
    stride = (ac + sc) * 4
    if not raw or len(raw) % stride:
        raise ValueError("missing or malformed reg tuples")
    result = []
    for pos in range(0, len(raw), stride):
        start = int.from_bytes(raw[pos:pos + ac * 4], "big")
        length = int.from_bytes(raw[pos + ac * 4:pos + stride], "big")
        if not length or start + length > LIMIT:
            raise ValueError("zero or overflowing extent")
        result.append((start, start + length))
    return result


def merge(ranges):
    result = []
    for start, end in sorted(ranges):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def subtract(ram, reserved):
    result = []
    for start, end in merge(ram):
        cursor = start
        for left, right in merge(reserved):
            if right <= cursor:
                continue
            if left >= end:
                break
            if left > cursor:
                result.append((cursor, min(left, end)))
            cursor = max(cursor, right)
            if cursor >= end:
                break
        if cursor < end:
            result.append((cursor, end))
    return result


def overlap(a, b):
    return max(a[0], b[0]) < min(a[1], b[1])


def extent(start, end):
    return {"base": hex(start), "end_exclusive": hex(end), "size": hex(end - start)}


def review(text, windows=()):
    parts = sections(text)
    props, nodes = dt_properties(section_with_prefix(parts, DT_TITLE))
    blockers = [
        "The audit cannot establish cboot entry/load address or x0/FDT handoff pointer.",
        "Firmware-owned ranges and the FDT header memreserve table are not established by these sysfs properties.",
        "The live Android map does not authorize an EDK2 FD, stack, heap or memory HOB layout.",
    ]
    ram, reservations, iomem = [], [], []
    try:
        ac, sc = count(props, "#address-cells"), count(props, "#size-cells")
        for path, raw in sorted(props.items()):
            if re.fullmatch(r"memory(?:@[^/]+)?/reg", path):
                ram.extend((base, end) for base, end in decode_reg(raw, ac, sc))
        if not ram:
            raise ValueError("no readable /memory/reg tuples")
    except ValueError as error:
        blockers.append(str(error))
        ram = []
    try:
        ac = count(props, "reserved-memory/#address-cells")
        sc = count(props, "reserved-memory/#size-cells")
        if props.get("reserved-memory/ranges", None) != b"":
            raise ValueError("missing or nonempty /reserved-memory/ranges; identity translation unproven")
        if not nodes:
            raise ValueError("no /reserved-memory child inventory")
        for node in sorted(nodes):
            reg = props.get(node + "/reg")
            if reg is None:
                blockers.append(f"Unresolved reservation: {node} (dynamic or unreadable)")
                continue
            try:
                reservations.extend((node, base, end) for base, end in decode_reg(reg, ac, sc))
            except ValueError as error:
                blockers.append(f"{node}: {error}")
    except ValueError as error:
        blockers.append(str(error))
    entries = []
    for line in section_with_prefix(parts, IO_TITLE):
        match = IOMEM.fullmatch(line)
        if match:
            first, last, label = match.groups()
            start, end = int(first, 16), int(last, 16) + 1
            if start < end <= LIMIT:
                entries.append((start, end, label))
    if entries and all(a == 0 and b == 1 for a, b, _ in entries):
        blockers.append("/proc/iomem addresses are zeroed; cannot compare runtime resources")
    else:
        iomem = merge((a, b) for a, b, label in entries if label == "System RAM")
    if not iomem:
        blockers.append("No usable /proc/iomem System RAM intervals")
    # This is a DT arithmetic result only, never a list of safe allocations.
    exclusions = [(a, b) for _, a, b in reservations]
    gaps = subtract(ram, exclusions)
    checks = []
    for name, start, size in windows:
        end = start + size
        hits = [node for node, a, b in reservations if overlap((start,end),(a,b))]
        in_ram = any(a <= start and end <= b for a,b in merge(ram))
        in_iomem = any(a <= start and end <= b for a,b in iomem)
        checks.append({
            "name": name, **extent(start,end),
            "within_declared_dt_ram": in_ram,
            "within_linux_system_ram": in_iomem,
            "known_reservation_conflicts": hits,
            "status": "KNOWN_CONFLICT" if hits or (ram and not in_ram) else "UNPROVEN_FOR_UEFI",
        })
    return {
        "uefi_boot_authorized": False,
        "dram_ranges": [extent(a,b) for a,b in merge(ram)],
        "reserved_ranges": [{"node": node, **extent(a,b)} for node,a,b in reservations],
        "linux_system_ram": [extent(a,b) for a,b in iomem],
        "dt_arithmetic_gaps_not_safe_allocations": [extent(a,b) for a,b in gaps],
        "window_checks": checks,
        "blockers": blockers,
    }


def window(value):
    try:
        name, base, size = value.split(":")
        start, length = int(base, 0), int(size, 0)
        if not name or not 0 <= start < LIMIT or not 0 < length <= LIMIT - start:
            raise ValueError
        return name, start, length
    except ValueError:
        raise argparse.ArgumentTypeError("expected NAME:BASE:SIZE with a positive 64-bit extent")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("report", type=Path)
    p.add_argument("--window", type=window, action="append", default=[],
                   help="check an externally proposed interval, never approve it")
    args = p.parse_args()
    data = args.report.read_bytes()
    text = data.decode("utf-16" if data.startswith((b"\xff\xfe",b"\xfe\xff")) else "utf-8-sig", errors="replace")
    print(json.dumps(review(text,args.window), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
