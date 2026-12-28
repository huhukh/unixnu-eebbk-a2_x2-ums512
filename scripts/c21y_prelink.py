#!/usr/bin/env python3
"""Verify the static fixups in a C21Y ARM64 prelink candidate."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
import tomllib


def check_candidate(candidate, native, original, report, roots, prelink):
    inputs = {
        "candidate_sha256": candidate,
        "native_sha256": native,
        "original_sha256": original,
    }
    for digest_key, image in inputs.items():
        if sha256(image).hexdigest() != report[digest_key]:
            raise ValueError(f"{digest_key} does not match the prelink report")

    plan = prelink.plan(native, original, roots, report["slide"])
    for field in ("components", "codeless_components", "kernel_interfaces", "pointer_counts", "extents"):
        if report[field] != plan[field]:
            raise ValueError(f"Reported {field} differs from the independently selected components")
    if not plan["bindings"] or report["bindings"] != plan["bindings"]:
        raise ValueError("Reported fixups differ from the plan derived from the original cache")

    segments = prelink.macho(candidate)["segments"]
    sites = set()
    counts = Counter()
    for binding in plan["bindings"]:
        site = binding["new_site"]
        target = binding["new_target"]
        if site in sites:
            raise ValueError(f"Duplicate candidate fixup at {site:#x}")
        sites.add(site)
        offset = prelink.backed_offset(segments, site, 8, len(candidate))
        actual, = struct.unpack_from("<Q", candidate, offset)
        if actual != target:
            raise ValueError(f"Fixup at {site:#x} contains {actual:#x}, expected {target:#x}")
        if not any(segment["va"] <= target < segment["va"] + segment["size"]
                   for segment in segments):
            raise ValueError(f"Fixup at {site:#x} points outside candidate segments")
        counts[binding["kind"]] += 1
    return counts


def verify_indirect_sites(records, expected):
    """Require exact one-to-one PC, module and operand coverage, even if totals agree."""
    seen = set()
    for item in records:
        pc = item["pc"]
        if pc in seen or expected.get(pc) != (item["module"], item["op"], item["reg"]):
            raise ValueError(f"Duplicate or inconsistent indirect transfer at {pc:#x}")
        seen.add(pc)
    if len(seen) != len(expected):
        raise ValueError("Missing indirect transfers in candidate audit")
    return len(seen)


def verify_graph_sites(graphs, records, code, emit):
    """Bind page and switch evidence to byte-identical executable segments."""
    def locate(pc):
        if type(pc) is not int or pc % 4:
            raise ValueError("Unaligned or absent instruction")
        matches = [(name, va, data) for name, va, data, literals in code
                   if va <= pc <= va + len(data) - 4
                   and not any(a < pc + 4 and pc < b for a, b in literals)]
        if len(matches) != 1:
            raise ValueError(f"Expected one code location at {pc:#x}")
        name, va, data = matches[0]
        return name, struct.unpack_from("<I", data, pc - va)[0]

    for g in graphs:
        pc = g["adrp"]
        module, insn = locate(pc)
        if (insn & 0x9f000000 != 0x90000000 or insn & 31 != g["register"]
                or g["register"] == 31 or emit.pc_relative_target(insn, pc)[0] != g["page"]):
            raise ValueError("Page graph does not match ADRP")
        if len(set(g["uses"])) != len(g["uses"]):
            raise ValueError("Duplicate page use")
        for use in g["uses"]:
            owner, w = locate(use)
            if owner != module or not (w & 0xfffffc00 in (0x885ffc00, 0xc85ffc00)
                    or w & 0xff800000 == 0x91000000
                    or w & 0x3fc00000 in (0x39000000, 0x39400000, 0x3d000000, 0x3d400000)
                    or w & 0xffc00000 in (0x3d800000, 0x3dc00000)):
                raise ValueError("Invalid page consumer")
        for edge in g["unresolved"]:
            if edge["reason"] != "outside_code" and locate(edge["pc"]) != (module, edge["instruction"]):
                raise ValueError("Stale blocked edge")
    tables = 0
    for record in records:
        if record["evidence"] != "table":
            continue
        targets = record.get("targets", ())
        if (record["op"] != "br" or not targets or len(set(targets)) != len(targets)
                or any(locate(target)[0] != record["module"] for target in targets)):
            raise ValueError("Missing, stale or invalid BR switch destination")
        tables += 1
    return len(graphs), tables


def frame_first_call(blob, address, start, literals, emit):
    """Return a local frame's first straight-line BL destination, never infer noreturn."""
    if start < 0 or start % 4 or start + 8 > len(blob):
        return None
    first, = struct.unpack_from("<I", blob, start)
    if first != 0xa9bf7bfd and first & 0xffc003ff != 0xd10003ff:
        return None
    for pos in range(start+4, min(start+96, len(blob)-3), 4):
        if any(lo < address + pos + 4 and address + start < hi for lo, hi in literals):
            return None
        w, = struct.unpack_from("<I", blob, pos)
        if w & 0xfc000000 == 0x94000000:
            return emit.pc_relative_target(w, address + pos)[0]
        if (w & 0xffc003e0 in (0xa90003e0, 0xf90003e0)
                or w & 0x9f000000 == 0x90000000
                or w & 0xffc00000 == 0x91000000
                or w & 0xffe00000 == 0x52800000):
            continue
        return None
    return None


def volatile_register_op(w):
    """Only defined arithmetic/logic forms writing W0..W17 or X0..X17."""
    if w & 31 > 17:
        return False
    if w & 0x7f800000 in (0x12800000, 0x52800000, 0x72800000):
        return bool(w >> 31 or not w & (1 << 22))
    if w & 0x1f800000 == 0x11000000:
        return (w >> 5) & 31 != 31
    if not w >> 31 and w & (1 << 15):
        return False  # invalid 32-bit shift >= 32
    if w & 0x1f000000 == 0x0a000000:
        return True  # logical shifted register
    return w & 0x1f200000 == 0x0b000000 and (w >> 22) & 3 != 3


def verify_saved_paths(records, code, emit, paired_leaves=()):
    """Verify each crossed call in executable bytes. A fall-through path is not dispatch proof."""
    by_pc = {r["pc"]: r for r in records}
    by_module = {}
    for name, va, data, literals in code:
        by_module.setdefault(name, []).append((va, data, literals))

    def word(module, pc):
        if type(pc) is not int or pc % 4:
            raise ValueError("Misaligned saved-register edge")
        for va, data, literals in by_module.get(module, ()):
            if va <= pc <= va + len(data) - 4 and not any(
                    a < pc + 4 and pc < b for a, b in literals):
                return struct.unpack_from("<I", data, pc - va)[0]
        raise ValueError("Saved-register edge outside module code")

    cache = {}
    def preserves(module, dest):
        key = module, dest
        if key in cache:
            return cache[key]
        # Prove preservation on every return path of a bounded leaf.
        # Reject cycles, indirect control flow, nested calls and writeback.
        visited = {}
        def walk(at):
            if at in visited:
                return visited[at]
            if len(visited) >= 64:
                return False
            visited[at] = False
            try:
                w = word(module, at)
            except ValueError:
                return False
            if w == 0xd65f03c0:
                result = True
            elif (w == 0xd503201f or volatile_register_op(w)
                  # ADR/ADRP only changes Rd. Address correctness is checked separately.
                  or (w & 0x1f000000 == 0x10000000 and w & 31 <= 17)
                  # CMP/CMN immediate sets flags without changing a GPR.
                  or w & 0x3f80001f == 0x3100001f
                  # Conditional select group with bit 11 clear.
                  or (w & 0x3fe00800 == 0x1a800000 and w & 31 <= 17)):
                result = walk(at + 4)
            elif (w & 0xffc00000 in (0x39400000, 0x79400000, 0xb9400000, 0xf9400000)
                  and w & 31 <= 17 and (w >> 5) & 31 != 31):
                # Unsigned-offset LDR[B/H/W/X] has no base writeback.
                result = walk(at + 4)
            elif w & 0xfc000000 == 0x14000000:
                result = walk(emit.pc_relative_target(w, at)[0])
            elif (w & 0xff000010 == 0x54000000 or
                  w & 0x7e000000 in (0x34000000, 0x36000000)):
                result = walk(at + 4) and walk(emit.pc_relative_target(w, at)[0])
            else:
                result = False
            visited[at] = result
            return result
        ok = walk(dest)
        cache[key] = ok
        return ok

    stats = Counter()
    for site in records:
        path = site.get("saved_path")
        if not path:
            if site.get("source") == "callee_saved_path":
                raise ValueError("Missing callee-saved trace")
            continue
        if site["op"] != "blr" or not path["edges"]:
            raise ValueError("Invalid saved path owner")
        module = site["module"]
        seen, dependencies = set(), []
        stats["paths"] += 1
        for pc, reg, op in path["edges"]:
            if type(reg) is not int or not 19 <= reg <= 28 or pc in seen:
                raise ValueError(f"Duplicate or invalid saved register crossing {pc:#x} {reg} {site}")
            if pc == site["pc"]:
                if op != "blr" or site.get("evidence") != "unknown":
                    raise ValueError("Circular dispatch evidence")
                stats["self_cycles"] += 1
            seen.add(pc)
            w = word(module, pc)
            if op == "bl" and w & 0xfc000000 == 0x94000000:
                target = emit.pc_relative_target(w, pc)[0]
                proven = preserves(module, target)
            elif op == "blr" and w & 0xfffffc1f == 0xd63f0000:
                link = by_pc.get(pc)
                if not link or link["op"] != "blr" or link["reg"] != (w >> 5) & 31 or link["module"] != module:
                    raise ValueError("Orphan BLR crossing")
                target = link.get("candidate_target")
                proven = False
                # Only use targets reconstructed through immutable chains in
                # both images. A fall-through target is not dispatch evidence.
                if type(target) is int and target > 0 and target % 4 == 0:
                    if link.get("evidence") == "component":
                        proven = preserves(module, target)
                    elif link.get("evidence") == "identical_leaf":
                        proven = target in paired_leaves
                if proven:
                    stats["paired_blr_preserved"] += 1
            else:
                raise ValueError("Saved path call opcode mismatch")
            stats[op] += 1
            stats["edges"] += 1
            stats["leaf_preserved" if proven else "pending"] += 1
            dependencies.append((target, proven))
        path["dependencies"] = dependencies
        if site["source"] == "callee_saved_path":
            stats["unresolved"] += 1
            stats["stop_" + path["stop"]] += 1
            ops = path["operations"]
            if len(ops) >= 2 and ops[0][0] == "load" and tuple(ops[1]) == ("load", 0):
                stats["vtable_paths"] += 1
    return dict(stats)


def verify_code_and_storage(candidate, original, report, bindings, prelink, emit):
    source = prelink.macho(original)["segments"]
    image = prelink.macho(candidate)
    info, = (seg for seg in source if seg["name"] == "__PRELINK_INFO")
    at = prelink.backed_offset(source, info["va"], info["filesize"], len(original))
    metadata = prelink.unserialize_xml(original[at:at + info["filesize"]])
    entries = {entry["CFBundleIdentifier"]: entry for entry in metadata["_PrelinkInfoDictionary"]}
    slide = report["slide"]
    count = 0
    transfers = {}
    checked_code = []
    for name in report["components"]:
        address = entries[name]["_PrelinkExecutableLoadAddr"]
        at = prelink.backed_offset(source, address, 32, len(original))
        for seg in prelink.macho(original, at)["segments"]:
            if seg["name"] != "__TEXT_EXEC" or not seg["filesize"]:
                continue
            va, size = seg["va"], seg["filesize"]
            src = prelink.backed_offset(source, va, size, len(original))
            dst = prelink.backed_offset(image["segments"], va + slide, size, len(candidate))
            old, new = original[src:src + size], candidate[dst:dst + size]
            if old != new or sha256(new).hexdigest() != report["original_executable_sha256"][name]:
                raise ValueError(f"Executable bytes changed for {name}")
            ranges = [(r["va"], r["va"] + r["size"]) for r in report["known_inline_data"]
                      if r["module"] == name]
            checked_code.append((name, va + slide, new, [(a + slide, b + slide) for a, b in ranges]))
            for offset in range(0, size - 3, 4):
                pc = va + offset
                if any(start <= pc < end for start, end in ranges):
                    continue
                insn, = struct.unpack_from("<I", old, offset)
                if insn & 0xfffffc1f in (0xd61f0000, 0xd63f0000):
                    if pc + slide in transfers:
                        raise ValueError("Overlapping component transfer addresses")
                    op = "blr" if insn & (1 << 21) else "br"
                    transfers[pc + slide] = (name, op, (insn >> 5) & 31)
                target = emit.pc_relative_target(insn, pc)
                if target is not None:
                    actual = emit.pc_relative_target(struct.unpack_from("<I", new, offset)[0], pc + slide)
                    if actual != (target[0] + slide, target[1]):
                        raise ValueError(f"PC-relative target changed for {name} at {pc:#x}")
                    count += 1
    verified_sites = verify_indirect_sites(report["c21y_indirect_sites"], transfers)
    wanted = {s["candidate_target"] for s in report["c21y_indirect_sites"]
              if s["op"] == "blr" and s.get("evidence") == "identical_leaf"}
    paired_leaves = {b["new_target"] for b in report["bindings"]
                     if b["kind"] == "kernel" and b["new_target"] in wanted
                     and same_register_leaf(original, candidate, source, image["segments"],
                                            b["target"], b["new_target"], prelink)}
    report["c21y_saved_audit"] = verify_saved_paths(report["c21y_indirect_sites"], checked_code, emit,
                                                    paired_leaves)
    print(f"Saved register crossings: {report['c21y_saved_audit']}")
    pages, tables = verify_graph_sites(report["c21y_page_paths"], report["c21y_indirect_sites"],
                                       checked_code, emit)
    print(f"Verified ADRP graph locations: {pages}, BR switch destination sets: {tables}")
    print(f"Original and candidate indirect transfers matched: {verified_sites}")
    if not count or count != report["pc_relative_encodings_preserved"]:
        raise ValueError("PC-relative instruction coverage differs from the report")
    print(f"PC-relative instruction targets verified: {count}", flush=True)
    expected = {
        "__ZTV20IOBlockStorageDevice": "vtable",
        "__ZN20IOBlockStorageDevice10gMetaClassE": "metaclass",
        "__ZN20IOBlockStorageDeviceC2EPK11OSMetaClass": "constructor",
        "__ZN20IOBlockStorageDeviceD2Ev": "destructor",
    }
    exports = prelink.exports(candidate, image)
    for name, key in expected.items():
        values = {address for address, symbols in exports.items() if name in symbols}
        if values != {int(bindings[key], 16)}:
            raise ValueError(f"Linked storage ABI symbol does not match {key}: {name}")
    print(f"Linked storage ABI symbols verified: {len(expected)}")
    return count


def constructor_slots(candidate, original, report, prelink):
    old = prelink.exports(original, prelink.macho(original))
    new = prelink.exports(candidate, prelink.macho(candidate))
    constructors = {
        "__ZN11OSMetaClassC2EPKcPKS_j",
        "__ZN11OSMetaClassC2EPKcPKS_jPP4zoneS1_19zone_create_flags_t",
    }
    return {entry["new_site"] for entry in report["bindings"]
            if entry["kind"] == "kernel" and constructors.intersection(
                old.get(entry["target"], ())).intersection(new.get(entry["new_target"], ()))}


def same_register_leaf(original, candidate, source, destination, old, new, prelink):
    """Compare entire straight-line leaf bodies; reject memory, SP and unknown operations."""
    for offset in range(0, 64, 4):
        pair = []
        for data, segments, start in ((original, source, old), (candidate, destination, new)):
            at = start + offset
            if at % 4 or not any(seg["initprot"] & 4 and not seg["initprot"] & 2
                                 and seg["va"] <= at <= seg["va"] + seg["filesize"] - 4
                                 for seg in segments):
                return False
            file_at = prelink.backed_offset(segments, at, 4, len(data))
            pair.append(struct.unpack_from("<I", data, file_at)[0])
        w, other = pair
        if w != other:
            return False
        if w == 0xd65f03c0:
            return True
        if w == 0xd503201f:
            continue
        if not volatile_register_op(w):
            return False
    return False


def kernel_code_edges(original, candidate, bindings, prelink):
    """Check function pointer identity in the emitted Mach-O, independently of the native plan."""
    stock, built = prelink.macho(original), prelink.macho(candidate)
    old_names, new_names = prelink.exports(original, stock), prelink.exports(candidate, built)
    source, destination = stock["segments"], built["segments"]
    forward, reverse, leaves = {}, {}, set()
    stats = Counter()

    def code(segments, va):
        for seg in segments:
            if seg["initprot"] & 4 and seg["va"] <= va < seg["va"] + seg["size"]:
                if va % 4 or va + 4 > seg["va"] + seg["filesize"]:
                    raise ValueError(f"Invalid kernel code address {va:#x}")
                return True
        return False

    for binding in bindings:
        if binding["kind"] != "kernel":
            continue
        old, new = binding["target"], binding["new_target"]
        if old not in forward or forward[old] != new:
            was_code, is_code = code(source, old), code(destination, new)
            if was_code != is_code:
                raise ValueError(f"Kernel code/data binding changed at {old:#x}")
            if not was_code:
                stats["data_sites"] += 1
                continue
            matches = set(old_names.get(old, ())).intersection(new_names.get(new, ()))
            if not matches:
                raise ValueError(f"No matching emitted kernel export for {old:#x}")
            if forward.setdefault(old, new) != new or reverse.setdefault(new, old) != old:
                raise ValueError(f"Kernel code binding split or merged at {old:#x}")
            if same_register_leaf(original, candidate, source, destination, old, new, prelink):
                leaves.add(old)
        stats["code_sites"] += 1
        if old in leaves:
            stats["identical_register_leaf_sites"] += 1
    if not forward:
        raise ValueError("No kernel function bindings in C21Y image")
    stats["distinct_code_pairs"] = len(forward)
    stats["identical_register_leaf_pairs"] = len(leaves)
    return dict(stats)


def verify_br_stub(blob, index, pc, slide, incoming, literals, candidate, original,
                   destination, source, bindings, ranges, prelink, exports):
    """Prove a fixed ARM64 X16 stub destination, separately from its ABI."""
    if index < 8 or pc in incoming or pc - 4 in incoming:
        return None
    page, load, branch = struct.unpack_from("<III", blob, index - 8)
    if (page & 0x9f00001f != 0x90000010 or load & 0xffc003ff != 0xf9400210
            or branch != 0xd61f0200 or any(lo < pc + 4 and pc - 8 < hi for lo, hi in literals)):
        return None
    pages = (((page >> 5) & 0x7ffff) << 2) | ((page >> 29) & 3)
    delta = (((pages ^ 0x100000) - 0x100000) << 12) + ((load >> 10) & 4095) * 8
    slot = ((pc - 8) & ~4095) + delta
    relocated = ((pc + slide - 8) & ~4095) + delta
    b = bindings.get(relocated)
    if (not b or b["site"] != slot or slot + slide != relocated
            or not any(seg["initprot"] == 1 and seg["va"] <= relocated <= seg["va"] + seg["filesize"] - 8
                       for seg in destination)):
        return None
    for data, segments, site, target in ((original, source, slot, b["target"]),
                                         (candidate, destination, relocated, b["new_target"])):
        off = prelink.backed_offset(segments, site, 8, len(data))
        if struct.unpack_from("<Q", data, off)[0] != target:
            raise ValueError(f"Stub binding differs from bytes at {site:#x}")
        if target % 4 or not any(seg["initprot"] & 4 and seg["va"] <= target <= seg["va"] + seg["filesize"] - 4
                                 for seg in segments):
            return None
    if b["kind"] == "component":
        if (b["new_target"] == b["target"] + slide and
                any(start <= b["target"] <= start + n - 4 for _, start, n in ranges)):
            return "component"
    elif b["kind"] == "kernel":
        old, new = exports()
        if set(old.get(b["target"], ())).intersection(new.get(b["new_target"], ())):
            if same_register_leaf(original, candidate, source, destination, b["target"], b["new_target"], prelink):
                return "identical_leaf"
            return "kernel"
    return None


def unchanged_blr_chain(blob, index, address, target, incoming, literals, ranges, slide,
                        original, candidate, source, destination, bindings, prelink, emit, tail_exports=None, call_exports=None):
    """Reconstruct a local BLR edge or a tail BR through immutable slots in both images."""
    tail = tail_exports is not None
    call, = struct.unpack_from("<I", blob, index)
    reg = (call >> 5) & 31
    if reg == 31 or call & 0xfffffc1f != (0xd61f0000 if tail else 0xd63f0000):
        return False
    steps = []
    for pos in range(index - 4, max(-1, index - 68), -4):
        pc = address + pos
        if pc + 4 in incoming or any(lo <= pc < hi for lo, hi in literals):
            return False
        insn, = struct.unpack_from("<I", blob, pos)
        rd, rn = insn & 31, (insn >> 5) & 31
        if insn == 0xd503201f:
            continue
        if insn & 0x1f000000 == 0x10000000:
            if rd != reg:
                continue
            old = emit.pc_relative_target(insn, pc)[0]
            new = emit.pc_relative_target(insn, pc + slide)[0]
            if old + slide != new:
                return False
            kernel_edge = False
            for step, (load, delta) in enumerate(reversed(steps), 1):
                old += delta
                new += delta
                if not load:
                    continue
                b = bindings.get(new)
                if new % 8 or not b or b.get("site") != old:
                    return False
                if (tail or call_exports) and b.get("kind") == "kernel" and step == len(steps):
                    kernel_edge = True
                elif b.get("kind") != "component" or b["target"] + slide != b["new_target"]:
                    return False
                for data, segments, va, ptr in ((original, source, old, b["target"]),
                                                 (candidate, destination, new, b["new_target"])):
                    # A paired read must fit in its entirety, even if only one
                    # lane supplies the destination. Never trust a partial pair.
                    begin = va - 8 if load == "second" else va
                    width = 16 if load in ("first", "second") else 8
                    if not any(seg["initprot"] == 1 and seg["va"] <= begin <= seg["va"] + seg["filesize"] - width
                               for seg in segments):
                        return False
                    offset = prelink.backed_offset(segments, va, 8, len(data))
                    if struct.unpack_from("<Q", data, offset)[0] != ptr:
                        return False
                old, new = b["target"], b["new_target"]
            if (old | new) & 3 or any(lo <= old < hi for lo, hi in literals):
                return False
            if not tail and new != target:
                return False
            if not kernel_edge and (new != old + slide or not any(
                    start <= old <= start + size - 4 for _, start, size in ranges)):
                return False
            if tail or kernel_edge:
                for segments, va in ((source, old), (destination, new)):
                    if not any(seg["initprot"] & 4 and seg["va"] <= va <= seg["va"] + seg["filesize"] - 4
                               for seg in segments):
                        return False
            # Full executable equality is mandatory in verify_code_and_storage.
            length = index + 4 - pos
            off = prelink.backed_offset(source, pc, length, len(original))
            if original[off:off + length] != blob[pos:index + 4]:
                return False
            if not tail and not kernel_edge:
                return True
            if not kernel_edge:
                return "component"
            old_symbols, new_symbols = (tail_exports or call_exports)()
            if not set(old_symbols.get(old, ())).intersection(new_symbols.get(new, ())):
                return False
            if same_register_leaf(original, candidate, source, destination, old, new, prelink):
                return "identical_leaf"
            return "kernel"
        if insn & 0xffe0ffe0 == 0xaa0003e0:
            if rd == reg:
                reg = (insn >> 16) & 31
        elif insn & 0xff800000 == 0x91000000 or insn & 0xffc00000 == 0xf9400000:
            if rd == reg:
                load = insn & 0xffc00000 == 0xf9400000
                shift = 3 if load else (12 if insn & (1 << 22) else 0)
                steps.append((load, ((insn >> 10) & 4095) << shift))
                reg = rn
        elif insn & 0xffe00c00 == 0xf8400000:
            if rd == reg:
                steps.append((True, ((((insn >> 12) & 511) ^ 256) - 256)))
                reg = rn
        elif insn & 0xffc00000 == 0xa9400000:
            second = (insn >> 10) & 31
            if second == rd:
                return False
            if reg in (rd, second):
                disp = ((((insn >> 15) & 127) ^ 64) - 64) * 8
                steps.append(("first", disp) if reg == rd else ("second", disp + 8))
                reg = rn
        elif rn == 31 and insn & 0xffc00000 == 0xa8c00000:
            second = (insn >> 10) & 31
            if second == rd or reg in (rd, second):
                return False
        elif insn & 0xff000010 == 0x54000000 or insn & 0x7e000000 in (0x34000000, 0x36000000):
            # Only the sequential arm can reach this call through this block.
            # A re-entry into the suffix is rejected by the incoming-edge check.
            continue
        elif (insn & 0x3fe00c00 == 0x38000000 or (rd != reg and (
                insn & 0xffc00000 in (0xb9400000, 0x79400000, 0x39400000)
                or insn & 0x3fe00c00 == 0x38400000
                or insn & 0x3fe00800 == 0x1a800000
                or insn & 0x1f000000 in (0x0a000000, 0x0b000000, 0x11000000)))):
            continue
        elif insn & 0x3fc00000 == 0x39000000 or insn & 0x7fc00000 == 0x29000000:
            # Integer stores with no write-back cannot modify a GPR or a
            # pointer slot already required to be mapped read-only.
            continue
        elif rd == reg or insn & 0x7f800000 not in (0x12800000, 0x52800000, 0x72800000):
            return False
        if reg == 31:
            return False
    return False


def receiver_slot(blob, index, address, entries, literals, arg_reg=0):
    """Match X0 to the object feeding an indirect call in the same basic block."""
    if index < 8 or address + index in entries:
        return None
    call, = struct.unpack_from("<I", blob, index)
    if call & 0xfffffc1f not in (0xd63f0000, 0xd61f0000):
        return None
    # Use unique values, including for reloaded pointers. Separate reads from
    # the same address need not agree. W writes always destroy pointer identity.
    regs = list(range(32))
    loads, stack_reads = {}, {}
    for pos in range(max(0, index - 96), index, 4):
        pc = address + pos
        if pc in entries:
            regs = list(range(32))
            loads.clear()
            stack_reads.clear()
        w, = struct.unpack_from("<I", blob, pos)
        rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
        if any(lo <= pc < hi for lo, hi in literals):
            regs = list(range(32))
            loads.clear()
            stack_reads.clear()
            continue
        # Only correlate repeated full-width local SP reads in one
        # uninterrupted sequence. Any possible write or SP change ends it.
        if w & 0xffc003e0 == 0xf94003e0:
            regs[rd] = stack_reads.setdefault((w >> 10) & 4095, pos + 32)
            continue
        if (w & 0x3b000000 != 0x39000000 or not w & (1 << 22)) and not (
                w & 0xffe0ffe0 == 0xaa0003e0 or w == 0xd503201f):
            stack_reads.clear()
        if w & 0xff000010 == 0x54000000 or w & 0x7e000000 in (0x34000000, 0x36000000):
            continue
        if w == 0xd503201f:
            continue
        if w & 0xffe0ffe0 == 0xaa0003e0 and rm != 31:
            regs[rd] = regs[rm]
        elif w & 0xffc00000 == 0x91000000 and rn != 31 and not (w >> 10) & 4095:
            regs[rd] = regs[rn]
        elif (w & 0xffc00000 == 0xf9400000 or w & 0xffe00c00 == 0xf8400000) and rn != 31:
            offset = (((w >> 10) & 4095) * 8 if w & 0xffc00000 == 0xf9400000
                      else ((((w >> 12) & 511) ^ 256) - 256))
            loads[pos + 32] = (regs[rn], offset)
            regs[rd] = pos + 32
        elif (w & 0x1f000000 in (0x10000000, 0x11000000, 0x12000000, 0x13000000,
                                  0x0a000000, 0x0b000000, 0x1b000000)
              or w & 0x3fc00000 in (0x39400000, 0x39800000, 0x39c00000)
              or w & 0x3fe00c00 in (0x38400000, 0x38800000, 0x38c00000)
              or w & 0x3fe00800 == 0x1a800000
              or w & 0x7fe0fc00 in (0x1ac00800, 0x1ac00c00)):
            regs[rd] = pos + 32
        elif (w & 0x7fc00000 == 0x29400000
              or (rn == 31 and w & 0x7fc00000 in (0x28c00000, 0x29c00000))):
            second = (w >> 10) & 31
            if rd == second:
                return None
            # A restored register gets a new identity even if its value
            # happens to match the value before the load pair.
            regs[rd], regs[second] = pos + 32, pos + 33
        elif (w & 0x3fc00000 == 0x39000000 or w & 0x7fc00000 == 0x29000000
              or w & 0x3fe00c00 == 0x38000000 or w & 0x3f000000 == 0x3d000000):
            continue
        else:
            # A call, branch, writeback or unsupported instruction truncates
            # the usable prefix. No value from before it can satisfy the match.
            regs = list(range(32))
            loads.clear()
    target = (call >> 5) & 31
    if target == 31 or regs[target] not in loads:
        return None
    table, offset = loads[regs[target]]
    if offset < 0 or offset % 8 or loads.get(table) != (regs[arg_reg], 0):
        return None
    return offset


def audit_call_boundaries(candidate, original, report, prelink, emit, ctor_slots=()):
    """Record statically provable call and adjacent ADRP/ADD constraints."""
    source = prelink.macho(original)["segments"]
    destination = prelink.macho(candidate)["segments"]
    info, = (segment for segment in source if segment["name"] == "__PRELINK_INFO")
    offset = prelink.backed_offset(source, info["va"], info["filesize"], len(original))
    entries = prelink.unserialize_xml(original[offset:offset + info["filesize"]])["_PrelinkInfoDictionary"]
    selected = set(report["components"])
    slide = report["slide"]
    code_ranges = []
    for entry in entries:
        name = entry["CFBundleIdentifier"]
        if name not in selected:
            continue
        header = prelink.backed_offset(source, entry["_PrelinkExecutableLoadAddr"], 32, len(original))
        for segment in prelink.macho(original, header)["segments"]:
            if segment["name"] == "__TEXT_EXEC" and segment["filesize"]:
                code_ranges.append((name, segment["va"], segment["filesize"]))

    bound_sites = {b["new_site"]: b for b in report["bindings"]}
    export_pair = []
    def stub_exports():
        if not export_pair:
            export_pair.extend(prelink.exports(data, prelink.macho(data)) for data in (original, candidate))
        return export_pair

    all_literals = [(entry["va"], entry["va"] + entry["size"]) for entry in report["known_inline_data"]]
    incoming, transfer_sources = set(), {}
    for module, va, length in code_ranges:
        off = prelink.backed_offset(destination, va + slide, length, len(candidate))
        for pos in range(0, length - 3, 4):
            insn, = struct.unpack_from("<I", candidate, off + pos)
            if (insn & 0x7c000000 == 0x14000000 or insn & 0xff000010 == 0x54000000
                    or insn & 0x7e000000 in (0x34000000, 0x36000000)):
                dest = emit.pc_relative_target(insn, va + pos)[0]
                incoming.add(dest)
                transfer_sources.setdefault(dest, set()).add(va + pos)

    fixups = {binding["new_site"]: binding["new_target"] for binding in report["bindings"]}
    counts = Counter()
    executable = [(seg["va"], seg["va"] + min(seg["size"], seg["filesize"]))
                  for seg in destination if seg["initprot"] & 4]

    def require_executable(pc, target):
        if target % 4 or not any(start <= target and target + 4 <= end
                                for start, end in executable):
            raise ValueError(f"Call at {pc:#x} targets non-executable or unbacked address {target:#x}")

    def independent_memory(word, tracked):
        """Recognize integer accesses without writeback or tracked operands."""
        if (word >> 5) & 31 == tracked or word & 31 == tracked:
            return False
        kind = word & 0x3fc00000
        if kind in (0x39000000, 0x39400000) or word & 0xffc00000 == 0xb9800000:
            return True
        if word & 0x3fe00c00 in (0x38000000, 0x38400000):
            return True
        return word & 0x7f800000 == 0x29000000 and (word >> 10) & 31 != tracked

    def independent_alu(word, tracked):
        # Logical immediates, bitfields, extracts, conditional select
        # and multiply-add write only Rd (including its W alias).
        if (word & 0xfffffc00 in (0x4f445400, 0x4e080c00) or word & 0xbfe0fc00 == 0x0ea01c00 or word & 0xfffffc00 == 0x4c008c00 or word & 0xffe00c00 == 0x3ca00800
                or word & 0xbffffc00 in (0x0e040c00, 0x0e205800)
                or word & 0xbfe0fc00 == 0x0e201c00 or word & 0xfffffc00 == 0x9e670000
                or word & 0xbf20fc00 == 0x0e208400 or word & 0xfffffc00 == 0x1e270000
                or word & 0xffe00c00 == 0xfc000000 or word & 0xbffffc00 == 0x2e303800
                or word & 0xfffffc00 == 0x1e230000):
            return True
        if word & 31 == tracked:
            return False
        if word & 0xfffffc00 == 0x1e260000:
            return True
        return (word & 0x1f800000 in (0x12000000, 0x13000000, 0x13800000)
                or word & 0x3fe00800 == 0x1a800000
                or word & 0x7fe00000 == 0x1b000000)

    def independent_vector_memory(word, tracked):
        # SIMD registers do not alias GPRs. Only cross unsigned-offset
        # or non-writeback paired operations with unrelated bases.
        return ((word >> 5) & 31 != tracked and (
            word & 0x3f000000 == 0x3d000000 or word & 0x3f800000 == 0x2d000000))

    def preserves_register(word, tracked):
        # MOVI/MVNI vector immediate, scalar FP compare and FP multiply.
        if (word & 0x9ff80c00 == 0x0f000400
                or word & 0xff20fc07 == 0x1e202000
                or word & 0xff20fc00 == 0x1e200800):
            return True
        # Integer stores without writeback leave both GPRs intact.
        if (word & 0x3fc00000 == 0x39000000 or word & 0x7fc00000 == 0x29000000
                or word & 0x3fe00c00 in (0x38000000, 0x38200800)):
            return True
        if word & 31 == tracked:
            return False
        # Divide, variable shifts, reverse, high multiply, signed loads.
        return (word & 0x7fe0fc00 in (
                    0x1ac00800, 0x1ac00c00, 0x1ac02000, 0x1ac02400, 0x1ac02800, 0x1ac02c00)
                or word & 0x7ffffc00 == 0x5ac01000
                or word & 0xffe0fc00 in (0x9b407c00, 0x9bc07c00)
                or word & 0xffe00000 in (0x9b200000, 0x9ba00000)
                or word & 0xffc00000 in (0x39800000, 0x39c00000, 0x79800000, 0x79c00000, 0xb9800000)
                or word & 0xffe0fc00 == 0x0e003c00)

    def conditional_branch(word):
        return (word & 0xff000010 == 0x54000000
                or word & 0x7e000000 in (0x34000000, 0x36000000))

    page_paths = []

    def check_page_paths(blob, address, literals, edges, reg, page, switches):
        """Follow ARM64 successors until the first page use or an independent definition."""
        initial = reg
        work = [(t, reg) for t in edges]
        seen, uses = set(), set()
        if not work or reg == 31:
            return False, uses
        rejected = {}
        exits = {}
        while work:
            pos, reg = work.pop()
            if (pos, reg) in seen:
                continue
            if len(seen) >= 1024:
                rejected[pos, reg] = "path_budget"
                break
            if (pos % 4 or pos < 0 or pos + 4 > len(blob)
                    or any(lo <= address + pos < hi for lo, hi in literals)):
                rejected[pos, reg] = "outside_code"
                continue
            seen.add((pos, reg))
            w, = struct.unpack_from("<I", blob, pos)
            rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            if w & 0xffe0ffe0 == 0xaa0003e0 and rm == reg:
                # Keep the old register live too. A use through either alias
                # cannot discharge an unproven path through the other one.
                work.append((pos + 4, reg))
                if rd != 31 and rd != reg:
                    work.append((pos + 4, rd))
                continue
            if w == 0xd65f03c0 and reg not in (0, 1, 30):
                continue
            if conditional_branch(w):
                if w & 0x7e000000 in (0x34000000, 0x36000000) and rd == reg:
                    rejected[pos, reg] = "tested_page"
                    continue
                work.extend(((emit.pc_relative_target(w, address + pos)[0] - address, reg), (pos + 4, reg)))
                continue
            if w & 0xfc000000 == 0x14000000:
                edge = emit.pc_relative_target(w, address + pos)[0] - address
                if edge == pos:
                    rejected[pos, reg] = "self_loop"
                    continue
                work.append((edge, reg))
                continue
            if w & 0xfc000000 == 0x94000000:
                # Do not infer a non-returning callee from a symbol alone.
                # Record verified panic stubs separately for control-flow review.
                dest = emit.pc_relative_target(w, address + pos)[0]
                nested = frame_first_call(blob, address, dest - address, literals, emit)
                if nested is not None:
                    dest = nested
                relative = dest - address
                if 0 <= relative <= len(blob) - 12 and verify_br_stub(
                        blob, relative + 8, dest + 8, slide, incoming, literals,
                        candidate, original, destination, source, bound_sites, code_ranges,
                        prelink, stub_exports) == "kernel":
                    hi, lo = struct.unpack_from("<II", blob, relative)
                    site = emit.pc_relative_target(hi, dest + slide)[0] + ((lo >> 10) & 4095) * 8
                    binding = bound_sites[site]
                    old_names, new_names = stub_exports()
                    symbols = set(old_names.get(binding["target"], ())).intersection(
                        new_names.get(binding["new_target"], ()))
                    if symbols.intersection({"_panic", "___stack_chk_fail"}):
                        # Both stub destinations must be executable exports with
                        # the same identity. This still does not establish noreturn.
                        names = symbols.intersection({"_panic", "___stack_chk_fail"})
                        if len(names) != 1:
                            raise ValueError("Ambiguous ADRP exit symbol")
                        for segments, va in ((source, binding["target"]), (destination, binding["new_target"])):
                            if va % 4 or not any(segment["initprot"] == 5 and segment["va"] <= va
                                    <= segment["va"] + min(segment["filesize"], segment["size"]) - 4
                                    for segment in segments):
                                raise ValueError("ADRP exit target is not executable")
                        entry_words = []
                        for data, segs, va in ((original, source, binding["target"]),
                                               (candidate, destination, binding["new_target"])):
                            off = prelink.backed_offset(segs, va, 4, len(data))
                            entry_words.append(struct.unpack_from("<I", data, off)[0])
                        exits[pos, reg] = dict(symbol=next(iter(names)), stub=dest + slide,
                                               entry_words=entry_words,
                                               site=site, original=binding["target"], target=binding["new_target"])
                        counts["adrp_panic_exit_pending"] += 1
                        rejected[pos, reg] = "panic_wrapper" if nested is not None else "panic_stub"
                        continue
            if (w & 0xfc000000 == 0x94000000 or (w & 0xfffffc1f == 0xd63f0000 and rn != reg)) and 19 <= reg <= 28:
                # Dependency only. A separate ABI veto applies to the candidate.
                counts["split_callee_saved_crossings"] += 1
                work.append((pos + 4, reg))
                continue
            if pos in switches and rn != reg:
                work.extend((t, reg) for t in switches[pos])
                continue
            if rn == reg and w & 0xfffffc00 in (0x885ffc00, 0xc85ffc00):
                width = 8 if w >> 30 == 3 else 4
                if page % width or any(not any(
                        seg["va"] <= va <= seg["va"] + seg.get("size", 0) - width for seg in segments)
                        for segments, va in ((destination, page), (source, page - slide))):
                    rejected[pos, reg] = "unmapped_atomic"
                    continue
                uses.add(pos)
                continue
            if rn == reg and (w & 0xff800000 == 0x91000000 or w & 0x3fc00000 in (0x39000000, 0x39400000, 0x3d000000, 0x3d400000)
                              or w & 0xffc00000 in (0x3d800000, 0x3dc00000)):
                if w & 0xff800000 == 0x91000000:
                    width, shift = 1, (12 if w & (1 << 22) else 0)
                else:
                    if not w & (1 << 26) and not w & (1 << 22) and rd == reg:
                        rejected[pos, reg] = "store_page_value"
                        continue
                    shift = 4 if w & (1 << 23) else w >> 30
                    width = 1 << shift
                target = page + (((w >> 10) & 4095) << shift)
                if not all(any(seg["va"] <= va <= seg["va"] + seg.get("size", 0) - width
                               for seg in segments)
                           for segments, va in ((destination, target), (source, target - slide))):
                    rejected[pos, reg] = "unmapped_operand"
                    continue
                uses.add(pos)
                continue
            # LDRB Wt, [Xn|SP], #imm9 overwrites Xt. Never discard
            # a page used as the base or accept overlapping writeback.
            if w & 0xffe00c00 == 0x38400400 and rd == reg and rn != reg:
                continue
            if w & 0xfffffc00 == 0x885ffc00 and rn != reg and rd == reg:
                continue
            if (w & 0x7fc00000 == 0x29400000 or
                    (rn == 31 and w & 0x7fc00000 in (0x28c00000, 0x29c00000))):
                second = (w >> 10) & 31
                if rn == reg or rd == second:
                    rejected[pos, reg] = "ambiguous_pair"
                elif reg not in (rd, second):
                    work.append((pos + 4, reg))
                continue
            if (w & 0x1f000000 == 0x10000000 or w & 0x7f800000 in (0x12800000, 0x52800000)
                    or (w & 0xffc00000 in (0xf9400000, 0xb9400000, 0x39400000, 0x79400000) and rn != reg)
                    or (w & 0x1f800000 in (0x11000000, 0x12000000) and rn != reg)
                    or (w & 0x1f000000 in (0x0a000000, 0x0b000000) and reg not in (rn, rm))):
                if rd != reg:
                    work.append((pos + 4, reg))
                continue
            if ((w & 0x3fe00800 == 0x1a800000 and reg not in (rd, rn, rm))
                    or (w & 0x3fe00410 == 0x3a400000 and reg not in (rn, rm))
                    or (w & 0x7fe00000 == 0x1b000000 and reg not in (rd, rn, rm, (w >> 10) & 31))
                    or (w & 0x7f800000 == 0x72800000 and rd != reg)
                    or (w & 0x3b200c00 == 0x38200800 and w & 0x00400000 and reg not in (rd, rn, rm))
                    or (w & 0xffe00c00 == 0xb8a00800 and reg not in (rd, rn, rm))
                    or (w & 0x3fe00400 in (0x38000400, 0x38400400) and reg not in (rn, rd))
                    or (w & 0xffc00000 == 0x39c00000 and reg not in (rd, rn))
                    or (w & 0xffe00c00 == 0x3cc00000 and rn != reg)
                    or (w & 0xfffffc00 in (0x0e1c3c00, 0x0e143c00, 0x0e0c3c00, 0x0e043c00) and rd != reg)
                    or (w & 0x1f800000 == 0x13000000 and reg not in (rd, rn))
                    or (w & 0xffe0fc00 == 0x9bc07c00 and reg not in (rd, rn, rm))
                    or (w & 0x7fe0fc00 in (0x1ac00800, 0x1ac02000, 0x1ac02400) and reg not in (rd, rn, rm))
                    or (w & 0xffc00000 in (0xfd400000, 0x3dc00000) and rn != reg)
                    or (w & 0xffe00400 in (0x3c800400, 0x3cc00400) and rn != reg)
                    # REV32 operates on vector lanes only, including Vn == Xn's index.
                    # Vector USHR/SHL immediate with 4S lanes, immh=01xx.
                    or (w & 0xffe0fc00 in (0x6f200400, 0x4f205400))
                    or (w & 0xbfbffc00 == 0x2e200800)
                    or (w & 0xbffffc00 == 0x0f08a400)
                    or (w & 0xffe08400 == 0x6e000000)
                    or (w & 0xfffffc00 == 0x1e260000 and rd != reg)
                    or w & 0xbfe0fc00 in (0x0ea01c00, 0x0e807800, 0x0ea08400, 0x2e201c00)
                    or (w & 0xffc00000 == 0x79800000 and reg not in (rd, rn))
                    or (w & 0xffe00c00 == 0x3c800000 and rn != reg)
                    or (w & 0xfffffc00 in (0x889ffc00, 0x885ffc00) and reg not in (rn, rd))
                    or (w & 0xffe0fc00 == 0x8800fc00 and reg not in (rn, rd, rm))
                    or (w & 0x9ff80c00 == 0x0f000400)
                    or independent_vector_memory(w, reg)
                    or w == 0xd503201f or independent_memory(w, reg)):
                work.append((pos + 4, reg))
                continue
            if w & 0xfffffc1f == 0xd61f0000:
                rejected[pos, reg] = "unproven_branch"
            elif w & 0xffe0001f == 0xd4200000:
                rejected[pos, reg] = "trap"
            else:
                rejected[pos, reg] = "unsupported"
            continue
        # A witness on one branch cannot cancel a failed sibling.
        if not uses and not rejected:
            rejected[edges[0], initial] = "no_consumer"
        page_paths.append({
            "adrp": address + edges[0] - 4 + slide, "page": page, "register": initial,
            "uses": [address + t + slide for t in sorted(uses)],
            "unresolved": [{"pc": address + t + slide, "register": alias, "reason": reason,
                            "exit": exits.get((t, alias)),
                            "instruction": struct.unpack_from("<I", blob, t)[0]
                            if 0 <= t <= len(blob) - 4 else None}
                           for (t, alias), reason in sorted(rejected.items())],
        })
        counts["page_graph_count"] += 1
        counts["page_graph_nodes"] += len(seen)
        counts["page_graph_consumers"] += len(uses)
        counts["page_graph_blocked_sites"] += bool(rejected)
        return not rejected, uses

    indirect_sites = []
    saved_paths = {}
    object_sites = []
    classes = {}
    parents = {}
    stub_cache = {}

    def is_constructor(target):
        if not ctor_slots:
            return False
        if target not in stub_cache:
            stub_cache[target] = False
            try:
                pos = prelink.backed_offset(destination, target, 12, len(candidate))
            except ValueError:
                return False
            adrp, ldr, br = struct.unpack_from("<III", candidate, pos)
            if (adrp & 0x9f00001f == 0x90000010 and ldr & 0xffc003ff == 0xf9400210
                    and br == 0xd61f0200):
                page, _ = emit.pc_relative_target(adrp, target)
                stub_cache[target] = page + ((ldr >> 10) & 4095) * 8 in ctor_slots
        return stub_cache[target]

    def record_constructor(blob, address, index, literals):
        # Only accept local address materializations, never values
        # inferred across another call or control-flow boundary.
        start = max(0, index - 16 * 4)
        for pos in range(index - 4, start - 1, -4):
            insn, = struct.unpack_from("<I", blob, pos)
            if conditional_branch(insn) or insn & 0x7c000000 == 0x14000000 or insn & 0xfe000000 == 0xd6000000:
                start = pos + 4
                break
        block = blob[start:index]
        meta, kind = trace_call(block, address + start, len(block), 0, literals, argument=True)
        string, source_kind = trace_call(block, address + start, len(block), 1, literals, argument=True)
        if kind != "computed" or source_kind != "computed":
            return
        if not any(seg["va"] <= meta < seg["va"] + seg["size"]
                   and seg["initprot"] & 2 for seg in destination):
            return
        try:
            off = prelink.backed_offset(destination, string, 128, len(candidate))
            old = prelink.backed_offset(source, string - slide, 128, len(original))
        except ValueError:
            return
        data, terminator, _ = candidate[off:off + 128].partition(b"\0")
        if not terminator or not data.isascii() or not data.replace(b"_", b"a").isalnum():
            return
        if original[old:old + len(data) + 1] != data + b"\0":
            return
        classes.setdefault(meta, set()).add(data.decode("ascii"))
        parent, how = trace_call(block, address + start, len(block), 2, literals, argument=True)
        # A constructor argument is evidence of a possible subclass only.
        if parent and parent != meta and parent % 8 == 0 and how in ("computed", "load"):
            parents.setdefault(meta, set()).add(parent)

    def joined_receiver(blob, address, index, literals, sources):
        """Return all slot offsets only if each incoming path independently proves X0."""
        todo = [(index, blob[index:index+4], ())]
        paths = []
        for _ in range(32):
            if not todo:
                return paths or None
            end, suffix, history = todo.pop()
            if end in history or len(history) >= 6 or len(suffix) > 96:
                return None
            start = end
            while start > 0 and address + start not in incoming and end - start + len(suffix) < 100:
                start -= 4
                if any(lo <= address + start < hi for lo, hi in literals):
                    return None
            seq = blob[start:end] + suffix
            slot = receiver_slot(seq, len(seq)-4, 0, (), ())
            if slot is not None:
                paths.append(dict(slot=slot, block=address+start+slide,
                                  joins=[address+i+slide for i in history]))
                continue
            edges = sources.get(start, ())
            if (start < 4 or not edges or len(edges) > 12
                    or transfer_sources.get(address + start, set()) != {address + k for k in edges}):
                return None
            for edge in edges:
                op, = struct.unpack_from("<I", blob, edge)
                if op & 0xfc000000 != 0x14000000 and not conditional_branch(op):
                    return None
                todo.append((edge, seq, history + (end,)))
            prev, = struct.unpack_from("<I", blob, start - 4)
            if (prev & 0xfc000000 != 0x14000000
                    and prev & 0xfffffc1f not in (0xd61f0000, 0xd65f0000)):
                todo.append((start - 4, blob[start-4:start] + seq, history + (end,)))
        return None

    def switch_preserves(w, reg):
        """Whitelist effects for a loop-carried table pointer or zero-extended index."""
        rd, rn = w & 31, (w >> 5) & 31
        if w & 0x7f800000 == 0x52800000:
            return rd != reg
        if conditional_branch(w) or w == 0xd503201f or w & 0x3fe00410 == 0x3a400000:
            return True
        if w & 0xfc000000 == 0x94000000 or w & 0xfffffc1f == 0xd63f0000:
            return 19 <= reg <= 28
        if w & 0x3b000000 == 0x39000000:
            return bool(w & (1 << 26)) or not w & 0xc00000 or rd != reg
        if w & 0x3a000000 == 0x28000000:
            if w & (1 << 23) and rn == reg:
                return False
            return bool(w & (1 << 26)) or not w & (1 << 22) or reg not in (rd, (w >> 10) & 31)
        if w & 0x3b200000 == 0x38000000:
            if w & (1 << 10) and rn == reg:
                return False
            return bool(w & (1 << 26)) or not w & 0xc00000 or rd != reg
        if w & 0x3b200c00 == 0x38200800:
            return bool(w & (1 << 26)) or not w & 0xc00000 or rd != reg
        if w & 0x9ff80c00 == 0x0f000400:
            return True
        return rd != reg and (w & 0x1f000000 in (0x0a000000, 0x0b000000, 0x10000000,
                0x11000000, 0x12000000, 0x13000000, 0x1b000000) or w & 0x3fe00800 == 0x1a800000)

    def reaching_table(blob, address, end, base, sources, literals):
        # Prove all entry paths initialize the same table. At a back edge the
        # dispatch itself preserves the base. A cycle alone proves nothing.
        pending, seen, values, roots = [end - 12], set(), set(), set()
        while pending:
            cur = pending.pop()
            if cur in seen:
                continue
            if cur < 4 or len(seen) >= 1024:
                return None
            seen.add(cur)
            explicit = sources.get(cur, ())
            if transfer_sources.get(address + cur, set()) != {address + i for i in explicit}:
                return None
            pending.extend(explicit)
            loc = cur - 4
            if any(lo <= address + loc < hi for lo, hi in literals):
                return None
            w, = struct.unpack_from("<I", blob, loc)
            if w & 0xfc000000 == 0x14000000 or w & 0xfffffc1f in (0xd65f0000, 0xd61f0000):
                if not explicit:
                    roots.add(cur)
                continue
            if w & 0xffc003ff == (0x91000000 | base << 5 | base):
                if loc < 4 or loc in sources or address + loc in incoming:
                    return None
                page, = struct.unpack_from("<I", blob, loc - 4)
                if (page & 0x9f00001f != 0x90000000 | base
                        or any(lo <= address + loc - 4 < hi for lo, hi in literals)):
                    return None
                values.add(emit.pc_relative_target(page, address + loc - 4)[0] + ((w >> 10) & 4095))
                continue
            if not switch_preserves(w, base):
                return None
            pending.append(loc)
        return (values.pop(), roots) if len(values) == 1 else None

    def loop_switch(blob, address, end, sources, literals):
        cmp, guard, adr, load, add, br = struct.unpack_from("<6I", blob, end - 20)
        # A materialized constant can replace Widx after the table read.
        # It must not touch the branch destination or the table base.
        late = add if add & 0xffe00000 == 0x52800000 else None
        if late is not None:
            cmp, guard, adr, load, add = struct.unpack_from("<5I", blob, end - 24)
        target, base, idx, tmp = (br >> 5) & 31, (load >> 5) & 31, (load >> 16) & 31, load & 31
        if late is not None and (late & 31) != idx:
            return None
        first, checked = end - (24 if late is not None else 20), idx
        # CMP Wn, #bound / B.HI / AND Xidx, Xn, #0xffffffff.
        # The AND creates the exact unsigned index compared by CMP, even
        # when the incoming Xn has nonzero high bits.
        masked = guard & 0xfffffc1f == (0x92407c00 | idx)
        if masked:
            if late is not None:
                return None
            first = end - 24
            checked = (guard >> 5) & 31
            cmp, guard = struct.unpack_from("<II", blob, first)
            if checked in (31, base) or cmp & 0x80000000:
                return None
        guard_pos = first + 4
        if (len({target, base, idx, tmp, 31}) != 5 or not 19 <= base <= 28
                or guard & 0xff00001f != 0x54000008 or cmp & 0x7fc003ff != (0x7100001f | checked << 5)
                or any(i in sources or address + i in incoming for i in range(guard_pos, end+4, 4))
                or any(lo < address + end + 4 and address + first < hi for lo, hi in literals)):
            return None
        half = load & 0xffe0ffe0 == (0x78607800 | base << 5)
        compact = half or load & 0xffe0ffe0 == (0x38606800 | base << 5)
        origin = end + 4 if compact else end - 12
        if late is not None and not compact:
            return None
        if compact:
            if adr & 0x9f00001f != (0x10000000 | target):
                return None
            adr_pos = end - (16 if late is not None else 12)
            origin = emit.pc_relative_target(adr, address + adr_pos)[0] - address
            if origin % 4 or not 0 <= origin < len(blob):
                return None
        if (not compact and load & 0xffe0ffe0 != 0xb8a07800 | base << 5
                or (not compact and adr != (0x10000000 | target))
                or add != ((0x8b000800 if compact else 0x8b000000) | tmp << 16 | target << 5 | target)):
            return None
        if not masked and not cmp & 0x80000000:
            for pos in range(first - 4, max(-1, first - 68), -4):
                if pos+4 in sources or address+pos+4 in incoming or any(lo <= address+pos < hi for lo,hi in literals):
                    return None
                w, = struct.unpack_from("<I", blob, pos)
                if w & 0xffc0001f in (0x39400000 | idx, 0x79400000 | idx, 0xb9400000 | idx, 0x51000000 | idx):
                    first = pos
                    break
                if not switch_preserves(w, idx):
                    return None
            else:
                return None
        reached = reaching_table(blob, address, end, base, sources, literals)
        if not reached:
            return None
        table, roots = reached
        n = ((cmp >> 10) & 4095) + 1
        size = 2*n if half else n if compact else 4*n
        if half and table % 2:
            return None
        if n > 256 or (not compact and table % 4):
            return None
        copies = []
        for data, segments, va in ((original, source, table), (candidate, destination, table+slide)):
            if not any(seg["initprot"] in (1, 5) and seg["va"] <= va <= seg["va"] + seg["filesize"] - size
                       for seg in segments):
                return None
            off = prelink.backed_offset(segments, va, size, len(data))
            copies.append(data[off:off+size])
        if copies[0] != copies[1] or len(copies[0]) != size:
            return None
        if compact:
            offsets = struct.unpack(f"<{n}H", copies[0]) if half else copies[0]
            targets = {origin + 4*i for i in offsets}
        else:
            targets = {end - 12 + i for i in struct.unpack(f"<{n}i", copies[0])}
        default = emit.pc_relative_target(guard, address+guard_pos)[0] - address
        if not roots.issubset(targets) or not all(0 <= t <= len(blob)-4 and t % 4 == 0
                and not first < t <= end and not table <= address+t < table+size
                and not any(lo <= address+t < hi for lo,hi in literals) for t in targets | {default}):
            return None
        return targets

    def branch_sources(blob, address, literals):
        sources = {}
        for pos in range(0, len(blob) - 3, 4):
            word, = struct.unpack_from("<I", blob, pos)
            if word & 0xfc000000 != 0x14000000 and not conditional_branch(word):
                continue
            if any(lo <= address + pos < hi for lo, hi in literals):
                continue
            target, _ = emit.pc_relative_target(word, address + pos)
            sources.setdefault(target - address, []).append(pos)
        # Recognize bounded relative switches with signed words, scaled bytes or halfwords.
        # Verify the range guard, index preservation, local table and all
        # destinations before adding any predecessor to the graph.
        switches = {}
        for end in range(28, len(blob) - 3, 4):
            br, = struct.unpack_from("<I", blob, end)
            if br & 0xfffffc1f != 0xd61f0000:
                continue
            loop_targets = loop_switch(blob, address, end, sources, literals)
            if loop_targets:
                switches[end] = loop_targets
                for target_offset in loop_targets:
                    sources.setdefault(target_offset, []).append(end)
                counts["loop_switches"] += 1
                continue
            page, add, adr, load, combine = struct.unpack_from("<5I", blob, end - 20)
            page_pos, guard_start = end - 20, end - 24
            if add & 0xff00001f == 0x54000008 and end >= 32:
                # The table pointer can be materialized before CMP/B.HI.
                page_pos, guard_start = end - 28, end - 16
                page, add = struct.unpack_from("<II", blob, page_pos)
                if any(i in sources or address+i in incoming for i in range(page_pos + 4, end + 4, 4)):
                    continue
                if any(lo < address + end + 4 and address + page_pos < hi for lo, hi in literals):
                    continue
            target, base, idx, tmp = (br >> 5) & 31, (load >> 5) & 31, (load >> 16) & 31, load & 31
            if page & 31 != base:
                continue
            half = load & 0xffe0ffe0 == (0x78607800 | base << 5)
            compact = half or load & 0xffe0ffe0 == (0x38606800 | base << 5)
            scale = 4 if compact else 1
            width = 2 if half else (1 if compact else 4)
            if (len({target, base, idx, tmp, 31}) != 5
                    or page & 0x9f000000 != 0x90000000
                    or add & 0xffc003ff != (0x91000000 | base << 5 | base)
                    or adr & 0x9f00001f != (0x10000000 | target)
                    or (not compact and load & 0xffe0ffe0 != (0xb8a07800 | base << 5))
                    or combine != ((0x8b000800 if compact else 0x8b000000) | tmp << 16 | target << 5 | target)):
                continue
            table = emit.pc_relative_target(page, address + page_pos)[0] + ((add >> 10) & 4095) - address
            if table % width or (not compact and table < 0):
                continue
            guard_reg, copied_w = idx, False
            # A W-register copy before the table ADRP may supply a separate
            # zero-extended index. Prove no branch can skip the copy.
            if page_pos == end - 28 and page_pos >= 4:
                mv, = struct.unpack_from("<I", blob, page_pos-4)
                cmp_word, = struct.unpack_from("<I", blob, end-20)
                src = (mv >> 16) & 31
                if (mv & 0xffe0ffff == 0x2a0003e0 | idx and src not in (31,base,idx)
                        and cmp_word & 0xffc003ff == 0x7100001f | src << 5
                        and page_pos not in sources and address + page_pos not in incoming
                        and not any(lo <= address+page_pos-4 < hi for lo,hi in literals)):
                    guard_reg, copied_w = src, True
            for pos in range(guard_start, max(7, end - 256), -4):
                op, = struct.unpack_from("<I", blob, pos)
                if op & 0xff00001f == 0x54000008:
                    byte, cmp = struct.unpack_from("<II", blob, pos - 8)
                    # CCMP Wn,#imm5,#2,EQ followed by B.HI goes to default
                    # when EQ is false (C=1, Z=0). Only the real comparison
                    # can fall through. Other fallback flags are not equivalent.
                    conditional_guard = cmp & 0xffe0ffff == (0x7a400802 | guard_reg << 5)
                    bound = ((cmp >> 16) & 31) if conditional_guard else ((cmp >> 10) & 4095)
                    zero_extended = copied_w or bool(cmp & (1 << 31))
                    if not compact and table < end+4 and pos-4 < table + (bound+1)*4:
                        break
                    if not zero_extended:
                        for loc in range(pos - 8, max(-1, pos - 72), -4):
                            if (loc + 4 in sources or address + loc + 4 in incoming
                                    or any(lo <= address + loc < hi for lo, hi in literals)):
                                break
                            regop, = struct.unpack_from("<I", blob, loc)
                            if regop & 31 == guard_reg:
                                zero_extended = (regop & 0xffc00000 in (
                                    0x39400000, 0xb9400000, 0x79400000, 0x51000000, 0x51400000, 0x11000000, 0x11400000)
                                    or regop & 0xffe0ffe0 == 0x2a0003e0
                                    or regop & 0xff200000 in (0x0b000000, 0x4b000000)
                                    or regop & 0xff800000 == 0x12000000)
                                break
                            if independent_memory(regop, guard_reg) or independent_vector_memory(regop, guard_reg):
                                continue
                            if regop & 0x1f000000 not in (0x0a000000, 0x0b000000, 0x11000000,
                                                           0x12000000, 0x13000000, 0x1b000000):
                                break
                    # An incoming branch to CMP Xidx still executes both the
                    # full-width guard and the subsequent table construction.
                    # Never bypass an earlier W extension, table base or alias.
                    entry = pos if (cmp >> 31 and guard_reg == idx and page_pos > pos
                                    and not copied_w) else pos-4
                    if (not zero_extended
                            or (not conditional_guard and cmp & 0x7fc003ff != (0x7100001f | guard_reg << 5))
                            or bound > 255 or (not compact and table + 4 * (bound + 1) > len(blob))
                            or any(address + i in incoming or i in sources for i in range(entry, end+4, 4))
                            or any(i in sources for i in range(pos + 4, end + 4, 4))
                            or any(lo < address + end + 4 and address + pos - 8 < hi for lo, hi in literals)):
                        break
                    default = emit.pc_relative_target(op, address + pos)[0] - address
                    if compact:
                        old_va, new_va = address + table, address + table + slide
                        length = (bound + 1) * width
                        if not any(seg["initprot"] == 1 and seg["va"] <= new_va
                                   and new_va + length <= seg["va"] + seg["filesize"] for seg in destination):
                            break
                        old_at = prelink.backed_offset(source, old_va, length, len(original))
                        new_at = prelink.backed_offset(destination, new_va, length, len(candidate))
                        raw = candidate[new_at:new_at + length]
                        if len(raw) != length or raw != original[old_at:old_at + length]:
                            break
                        offsets = struct.unpack(f"<{bound+1}H", raw) if half else raw
                    else:
                        offsets = struct.unpack_from(f"<{bound+1}i", blob, table)
                    # The ADR may point to any local case, not just BR+4.
                    anchor = emit.pc_relative_target(adr, address + end - 12)[0] - address
                    if anchor % 4 or not 0 <= anchor <= len(blob) - 4:
                        break
                    targets = {anchor + scale * delta for delta in offsets}
                    if page_pos == end - 28 and any(page_pos <= t <= end for t in targets | {default}):
                        break
                    if not all(0 <= t <= len(blob) - 4 and t % 4 == 0
                               and not pos - 4 <= t <= end
                               and not table <= t < table + width * (bound + 1)
                               and not any(lo <= address + t < hi for lo, hi in literals)
                               for t in targets | {default}):
                        break
                    switches[end] = targets
                    for t in targets:
                        sources.setdefault(t, []).append(end)
                    break
                if op & 0xffe0ffe0 == 0x2a0003e0 and op & 31 == guard_reg:
                    guard_reg = (op >> 16) & 31
                    if guard_reg == 31:
                        break
                    copied_w = True
                    continue
                if op & 0x7f800000 == 0x52800000 and op & 31 != guard_reg:
                    continue
                if independent_memory(op, guard_reg) or independent_vector_memory(op, guard_reg):
                    continue
                if (op & 31 == guard_reg or op & 0x1f000000 not in
                        (0x0a000000, 0x0b000000, 0x10000000, 0x11000000, 0x12000000, 0x13000000, 0x1b000000)):
                    break
        return sources, switches

    def backward_path(blob, address, index, sources, literals):
        # No sequential edge enters the instruction after B, BR or RET.
        # Follow a unique incoming edge and reject loops.
        visited = set()
        pos = index - 4
        for _ in range(2048 if sources else 128):
            if pos < 0 or pos in visited:
                return
            visited.add(pos)
            insn, = struct.unpack_from("<I", blob, pos)
            if sources and not any(lo <= address + pos < hi for lo, hi in literals) and (
                            insn & 0xfc000000 == 0x14000000
                            or insn & 0xfffffc1f in (0xd61f0000, 0xd65f0000)):
                incoming = sources.get(pos + 4, ())
                if len(incoming) == 1 and incoming[0] not in visited and incoming[0] != index:
                    pos = incoming[0] - 4
                    continue
            yield pos, insn
            pos -= 4

    def frame_delta(blob, address, index, sources, literals):
        # Traverse all known incoming edges, including fall-through. A loop
        # cannot establish a frame without a reachable, consistent setup.
        todo, seen, values = [index], set(), set()
        while todo:
            end = todo.pop()
            if end in seen:
                continue
            if end < 4 or len(seen) >= 8192:
                return None
            seen.add(end)
            todo.extend(sources.get(end, ()))
            loc = end - 4
            if any(lo <= address + loc < hi for lo, hi in literals):
                return None
            prior, = struct.unpack_from("<I", blob, loc)
            if prior & 0xfffffc1f in (0xd65f0000, 0xd61f0000) or prior & 0xfc000000 == 0x14000000:
                if not sources.get(end):
                    return None
                continue
            adjustment = 0
            if prior & 0xffc003ff == 0xd10003ff:
                if loc < 4 or loc in sources:
                    return None
                adjustment = (prior >> 10) & 4095
                prior, = struct.unpack_from("<I", blob, loc - 4)
                if prior & 0xffc003ff != 0x910003fd:
                    return None
            if prior & 0xffc003ff == 0x910003fd:
                values.add(adjustment + ((prior >> 10) & 4095))
                continue
            if (prior & 0x1f00001f == 0x1100001f and not prior & (1 << 29)
                    or prior & 0x3b8003e0 in (0x288003e0, 0x298003e0)
                    or prior & 0x3b2007e0 == 0x380007e0):
                return None
            todo.append(loc)
        return values.pop() if len(values) == 1 else None

    def trace_call(blob, address, index, register, literals, argument=False, sources=None,
                   initial=(), spill=None, budget=None, depth=0):
        """Resolve one straight-line path, stopping at unknown definitions."""
        operations = list(initial)
        if budget is None:
            budget = [512, {}]
        origin = None
        crossed_calls = 0
        crossings = []
        direct_source = None
        stack_offset = spill
        stop = "window_limit"
        stop_pc = None
        for pos, insn in backward_path(blob, address, index, sources, literals):
            if any(start <= address + pos < end for start, end in literals):
                stop = "inline_data"
                break
            rd, rn = insn & 31, (insn >> 5) & 31
            pc = address + pos + slide
            direct = insn & 0xfc000000 == 0x94000000
            indirect = insn & 0xfffffc1f == 0xd63f0000
            if argument and sources and (insn & 0xfc000000 == 0x14000000
                    or insn & 0xfffffc1f in (0xd61f0000, 0xd65f0000)):
                incoming = sources.get(pos + 4, ())
                if len(incoming) > 1:
                    if depth >= 9 or len(incoming) > budget[0]:
                        return None, "join_limit"
                    budget[0] -= len(incoming)
                    agreed = None
                    for edge in incoming:
                        cache = budget[1]
                        state = (edge, register, tuple(operations), stack_offset)
                        if state not in cache:
                            cache[state] = (None, "join_cycle")
                            cache[state] = trace_call(blob, address, edge, register, literals,
                                                      True, sources, operations, stack_offset, budget, depth + 1)
                        result = cache[state]
                        if result[0] is None or (agreed and result != agreed):
                            return None, "join_unproven"
                        agreed = result
                    return agreed
            if stack_offset is not None:
                # Trace a local SP spill as an argument hint only. Reject
                # SP changes, unsupported stores and partial overlaps.
                if direct or indirect or conditional_branch(insn):
                    continue
                if insn & 0x7c000000 == 0x14000000 or insn & 0xfe000000 == 0xd6000000:
                    return None, "stack_boundary"
                if insn & 0x1f000000 in (0x10000000, 0x0a000000, 0x0b000000) and rd != 31:
                    continue
                if insn & 0x1f800000 == 0x11000000 and rd != 31:
                    continue
                if (insn & 0x7f000000 == 0x6b000000
                        or insn & 0x7f800000 in (0x71000000, 0x31000000)
                        or insn & 0xffe00000 == 0x9ba00000
                        or (insn & 0x1f800000 == 0x12000000 and rd != 31)
                        or insn & 0x3fe00c00 == 0x38600800
                        or insn & 0x1f800000 == 0x13000000
                        or (insn & 0x3fe00400 == 0x38400400 and rn != 31)
                        or insn & 0xffc00000 in (0xfd400000, 0x3dc00000, 0xbd400000)
                        or insn & 0x9ff80c00 == 0x0f000400
                        or insn & 0x7f800000 == 0x72000000
                        or insn & 0x7fe0fc00 in (0x1ac02000, 0x1ac00800, 0x1ac02400)
                        or insn & 0xffe00c00 in (0xb8a00800, 0x78e00800)
                        or insn & 0x3fe00c00 == 0x38400000
                        or insn & 0x3fe00410 == 0x3a400000
                        or (insn & 0x3fe00400 == 0x38000400 and rn != 31)
                        or (insn & 0x3fe00c00 == 0x38200800 and rn != 31)
                        or (insn & 0xffc00000 == 0xad000000 and rn not in (29, 31))
                        or insn & 0x7f800000 in (0x12800000, 0x52800000, 0x72800000)
                        or insn & 0x3fe00800 == 0x1a800000
                        or insn & 0x7fc00000 == 0x29400000
                        or insn & 0x7fe00000 == 0x1b000000):
                    continue
                if insn & 0x3fe00c00 == 0x38000000 and rn not in (29, 31) and pos >= 4:
                    prior, = struct.unpack_from("<I", blob, pos - 4)
                    if (prior & 0xffc003ff == (0x910003e0 | rn) and sources is not None and pos not in sources
                            and not any(lo <= address + pos - 4 < hi for lo, hi in literals)):
                        start = ((prior >> 10) & 4095) + ((((insn >> 12) & 511) ^ 256) - 256)
                        width = 1 << (insn >> 30)
                        if start + width <= stack_offset or start >= stack_offset + 8:
                            continue
                        return None, "stack_alias_overlap"
                # Compare FP-relative STUR against the spill using the nearest
                # frame setup. Reject a second frame or SP adjustment.
                if insn & 0x3fe00c00 == 0x38000000 and rn == 29:
                    delta = frame_delta(blob, address, pos, sources, literals) if sources is not None else None
                    if delta is None:
                        return None, "stack_fp_unknown"
                    start = delta + ((((insn >> 12) & 511) ^ 256) - 256)
                    width = 1 << (insn >> 30)
                    if start == stack_offset and width == 8 and rd != 31:
                        register, stack_offset = rd, None
                        continue
                    if start + width > stack_offset and start < stack_offset + 8:
                        return None, "stack_fp_overlap"
                    continue
                if insn & 0xffc00000 == 0x29000000 and rn not in (29, 31):
                    continue
                if insn & 0xffc00000 == 0x3d800000 and rn == 31:
                    start = ((insn >> 10) & 4095) * 16
                    if start + 16 <= stack_offset or start >= stack_offset + 8:
                        continue
                    return None, "stack_vector_overlap"
                if insn & 0xffc00000 == 0xad000000 and rn == 31:
                    start = ((((insn >> 15) & 127) ^ 64) - 64) * 16
                    if start + 32 <= stack_offset or start >= stack_offset + 8:
                        continue
                    return None, "stack_vector_overlap"
                if insn & 0x3b000000 == 0x39000000 and not insn & (1 << 26):
                    if rn != 31 or insn & 0x00c00000:
                        continue
                    width = 1 << (insn >> 30)
                    start = ((insn >> 10) & 4095) * width
                    if start + width <= stack_offset or start >= stack_offset + 8:
                        continue
                    if width != 8 or start != stack_offset:
                        return None, "stack_overlap"
                    register = rd
                elif insn & 0xffc00000 == 0xa9000000:
                    if rn != 31:
                        continue
                    start = ((((insn >> 15) & 127) ^ 64) - 64) * 8
                    if start + 16 <= stack_offset or start >= stack_offset + 8:
                        continue
                    if stack_offset not in (start, start + 8):
                        return None, "stack_overlap"
                    register = rd if stack_offset == start else (insn >> 10) & 31
                else:
                    return None, "stack_unknown"
                if register == 31:
                    return None, "stack_zero"
                stack_offset = None
                continue
            if direct or indirect:
                # AAPCS64 x19-x28 are callee-saved. Follow them only
                # for provenance, never as proof of a loaded target.
                if 19 <= register <= 28:
                    if not argument:
                        crossings.append((pc, register, "bl" if direct else "blr"))
                    crossed_calls += 1
                    continue
                stop_pc = pc
                if register == 0:
                    stop = "direct_result_x0" if direct else "indirect_result_x0"
                    if direct:
                        direct_source, _ = emit.pc_relative_target(insn, pc)
                else:
                    stop = "call_clobber"
                break
            if rd == register and insn & 0x1f000000 == 0x10000000:
                origin, _ = emit.pc_relative_target(insn, pc)
                break
            if rd == register and insn & 0xff000000 == 0x58000000:
                immediate = (insn >> 5) & 0x7ffff
                slot = pc + ((immediate ^ 0x40000) - 0x40000) * 4
                origin = fixups.get(slot)
                if not operations and not crossed_calls:
                    return origin, "literal"
                break
            # A conditional branch leaves the registers intact on its
            # sequential edge. Other incoming edges remain unqualified.
            if conditional_branch(insn):
                continue
            if insn & 0xffc00000 == 0xa9400000 and register in (rd, (insn >> 10) & 31):
                if rd == (insn >> 10) & 31:
                    break
                immediate = (insn >> 15) & 127
                delta = ((immediate ^ 64) - 64) * 8
                operations.append(("load", delta if register == rd else delta + 8))
                register = rn
            elif argument and sources is not None and rd == register and rn == 29 and insn & 0xffe00c00 == 0xf8400000:
                delta = frame_delta(blob, address, pos, sources, literals)
                if delta is None:
                    return None, "fp_load_unknown"
                stack_offset = delta + ((((insn >> 12) & 511) ^ 256) - 256)
                continue
            elif rd == register and insn & 0xffe00c00 == 0xf8400000:
                immediate = (insn >> 12) & 511
                operations.append(("load", (immediate ^ 256) - 256))
                register = rn
            elif rd == register and insn & 0xffc00000 == 0xf9400000:
                operations.append(("load", ((insn >> 10) & 4095) * 8))
                register = rn
            elif rd == register and insn & 0xff800000 == 0x91000000:
                shift = 12 if insn & (1 << 22) else 0
                operations.append(("add", ((insn >> 10) & 4095) << shift))
                register = rn
            elif rd == register and insn & 0xffe0ffe0 == 0xaa0003e0:
                register = (insn >> 16) & 31
            elif not argument and crossed_calls and (
                    insn & 0xffe00c00 == 0x3c800000
                    or insn & 0xffc00000 in (0x3d800000, 0xfd000000)
                    or (insn & 0xfffffc00 in (0x5ac00800, 0xdac00000) and rd != register)
                    or (insn & 0xffc00000 == 0xb9800000 and rd != register)):
                continue
            # A base register used by a non-writeback load survives
            # unless it is also a destination (including W aliases).
            elif rd != register and insn & 0x3fc00000 == 0x39400000:
                continue
            elif insn & 0x7fc00000 == 0x29400000 and register not in (rd, (insn >> 10) & 31):
                continue
            elif (insn & 0x3b200c00 == 0x38200800 and rd != register
                  and insn & 0x00400000):
                continue
            elif (insn & 0x3fe00400 in (0x38000400, 0x38400400)
                  and register not in (rd, rn)):
                continue
            elif (insn == 0xd503201f or independent_memory(insn, register)
                  or independent_vector_memory(insn, register) or preserves_register(insn, register)
                  or independent_alu(insn, register) or insn & 0x3fe00410 == 0x3a400000):
                continue
            elif rd != register and (
                    insn & 0x7fe0ffe0 == 0x2a0003e0
                    or insn & 0x7f800000 in (0x12800000, 0x52800000, 0x72800000)
                    or insn & 0x1f800000 == 0x11000000
                    or insn & 0x1f000000 in (0x10000000, 0x0a000000, 0x0b000000)):
                continue
            else:
                stop_pc = pc
                if insn & 0xfffffc1f == 0xd65f0000:
                    stop = "return_boundary"
                elif insn & 0xfffffc1f == 0xd61f0000:
                    stop = "indirect_branch_boundary"
                elif insn & 0xffc003e0 == 0xa98003e0 and insn & (1 << 21):
                    # A negative pre-indexed STP on SP can start a frame.
                    # Do not infer the runtime type of a live-in parameter.
                    stop = "frame_save_x0" if register == 0 else "frame_save_other"
                elif insn & 0xfc000000 == 0x14000000:
                    stop = "branch_boundary"
                else:
                    stop = "unknown_instruction"
                break
            if register == 31:
                if argument and rn == 31 and insn & 0xffc00000 in (0xf9400000, 0xa9400000):
                    _, stack_offset = operations.pop()
                    continue
                stop_pc = pc
                stop = "stack_or_zero"
                break
        if crossings:
            call_pc = address + index + slide
            if call_pc in saved_paths:
                raise ValueError("Duplicate BLR path")
            saved_paths[call_pc] = dict(edges=crossings, base_register=register,
                stop=stop if origin is None else "static_origin", origin=origin,
                stop_pc=stop_pc, operations=operations, producer=direct_source)
        if not argument and len(operations) >= 2 and operations[0][0] == "load" and operations[1] == ("load", 0):
            x1 = x1_kind = None
            if direct_source is not None:
                x1, x1_kind = trace_call(blob, address, stop_pc - address - slide, 1, literals,
                                         argument=True, sources=sources)
            if origin is not None:
                stop = "static_origin"
                stop_pc = pc
            object_sites.append({
                "call": address + index + slide, "slot_offset": operations[0][1],
                "base_register": register, "base_operations": operations[2:],
                "origin": stop, "origin_pc": stop_pc, "address": origin,
                "crossed_calls": crossed_calls, "source_callee": direct_source, "x1_candidate": x1, "x1_source": x1_kind,
            })
            counts[f"object_origin_{stop}"] += 1
        if register == 31 or stack_offset is not None:
            return None, "stack_or_zero"
        if crossed_calls and not argument:
            # This is a fall-through witness, never a proof of the intervening
            # calls' ABI. Accept only ADR/ADRP and read-only bound pointer chains.
            if origin is None or insn & 0x1f000000 != 0x10000000:
                return None, "callee_saved_path"
            value = origin
            for op, delta in reversed(operations):
                value += delta
                if op == "load":
                    if (value % 8 or value not in fixups or not any(
                            seg["initprot"] == 1 and seg["va"] <= value <= seg["va"] + seg["filesize"] - 8
                            for seg in destination)):
                        return None, "callee_saved_path"
                    ptr = prelink.backed_offset(destination, value, 8, len(candidate))
                    if struct.unpack_from("<Q", candidate, ptr)[0] != fixups[value]:
                        raise ValueError(f"Stale read-only binding at {value:#x}")
                    value = fixups[value]
            require_executable(address + index + slide, value)
            counts["indirect_callee_saved_witnesses"] += 1
            return value, "load" if any(op == "load" for op, _ in operations) else "computed"
        if origin is None:
            loads = sum(op == "load" for op, _ in operations)
            if loads > 1:
                if len(operations) == 2 and operations[1] == ("load", 0):
                    return None, "zero_base_then_slot"
                return None, "multiple_loads"
            return None, "load" if loads else "register"
        value = origin
        for remaining, (op, delta) in enumerate(reversed(operations), 1):
            value += delta
            if op == "load":
                if argument and remaining == len(operations) and value not in fixups:
                    return value, "global_slot"
                value = fixups.get(value)
                if value is None:
                    return None, "missing_fixup"
        return value, "load" if any(op == "load" for op, _ in operations) else "computed"

    for name, address, size in code_ranges:
        offset = prelink.backed_offset(destination, address + slide, size, len(candidate))
        blob = candidate[offset:offset + size]
        literals = [(r["va"], r["va"] + r["size"]) for r in report["known_inline_data"]
                    if r["module"] == name]
        sources, switches = branch_sources(blob, address, literals)
        incoming.update(address + t for targets in switches.values() for t in targets)
        for index in range(0, size - 3, 4):
            pc = address + index
            if any(start <= pc < end for start, end in literals):
                continue
            word, = struct.unpack_from("<I", blob, index)
            if word & 0xfffffc1f == 0xd61f0000:
                transfer = dict(pc=pc + slide, module=name, op="br", reg=(word >> 5) & 31)
                indirect_sites.append(transfer)
                counts["br_total"] += 1
                if receiver_slot(blob, index, address, incoming, literals) is not None:
                    counts["br_receiver_slot"] += 1
                if index in switches:
                    transfer["evidence"] = "table"
                    transfer["targets"] = [address + slide + t for t in sorted(switches[index])]
                    counts["bounded_switch_sites"] += 1
                else:
                    kind = verify_br_stub(blob, index, pc, slide, incoming, literals, candidate, original,
                                          destination, source, bound_sites, code_ranges, prelink, stub_exports)
                    if kind is None:
                        kind = unchanged_blr_chain(blob, index, address, None, incoming, all_literals,
                                                   code_ranges, slide, original, candidate, source, destination,
                                                   bound_sites, prelink, emit, tail_exports=stub_exports)
                        if kind:
                            counts["br_tail_chain"] += 1
                    transfer["evidence"] = kind or "unknown"
                    if not kind:
                        counts["indirect_branches_pending"] += 1
                    else:
                        counts[f"br_stub_{kind}"] += 1
            if word & 0xfc000000 == 0x94000000:
                counts["direct_calls"] += 1
                target, _ = emit.pc_relative_target(word, pc + slide)
                require_executable(pc + slide, target)
                if is_constructor(target):
                    record_constructor(blob, address, index, literals)
                if any(start + slide <= target < start + slide + length
                       for _, start, length in code_ranges):
                    counts["direct_call_into_selected_code"] += 1
                else:
                    counts["direct_call_outside_known_code"] += 1
            elif word & 0xfffffc1f == 0xd63f0000:
                counts["indirect_call_requires_target_analysis"] += 1
                if (word >> 5) & 31 == 31:
                    raise ValueError(f"Invalid BLR register at {pc + slide:#x}")
                if index >= 4:
                    previous, = struct.unpack_from("<I", blob, index - 4)
                    if previous & 0xffc00000 == 0xf9400000 and previous & 31 == (word >> 5) & 31:
                        counts["indirect_call_immediately_loads_target"] += 1
                before = len(object_sites)
                target, kind = trace_call(blob, address, index, (word >> 5) & 31, literals, sources=sources)
                if len(object_sites) != before:
                    site = object_sites[-1]
                    observed = receiver_slot(blob, index, address, incoming, literals)
                    if observed is None:
                        routes = joined_receiver(blob, address, index, literals, sources)
                        offsets = sorted({path["slot"] for path in routes or ()})
                        if offsets and site["slot_offset"] in offsets:
                            site["incoming_receiver_slots"] = offsets
                            if len(offsets) == 1:
                                observed = offsets[0]
                                counts["receiver_join_agreed"] += 1
                            else:
                                counts["receiver_join_mixed"] += 1
                                site["receiver_path_dependent"] = True
                                site["receiver_routes"] = routes
                    if observed is not None and observed != site["slot_offset"]:
                        raise ValueError(f"Receiver slot disagrees with backward trace at {pc + slide:#x}")
                    site["receiver_x0_verified"] = observed is not None or site.get("receiver_path_dependent", False)
                    if not site["receiver_x0_verified"]:
                        others = [reg for reg in range(1, 8) if receiver_slot(
                            blob, index, address, incoming, literals, reg) == site["slot_offset"]]
                        if others:
                            site["other_argument_aliases"] = others
                            counts["blr_non_x0_alias"] += 1
                    counts["blr_receiver_slot" if site["receiver_x0_verified"] else "blr_receiver_unproven"] += 1
                transfer = dict(pc=pc + slide, module=name, op="blr", reg=(word >> 5) & 31,
                                evidence="unknown", source=kind, candidate_target=target)
                path = saved_paths.get(pc + slide)
                if path:
                    transfer["saved_path"] = path
                    counts["saved_paths"] += 1
                    counts["saved_edges"] += len(path["edges"])
                indirect_sites.append(transfer)
                if target is None:
                    counts[f"unresolved_blr_{kind}"] += 1
                    continue
                pair = unchanged_blr_chain(blob, index, address, target, incoming, all_literals, code_ranges,
                                           slide, original, candidate, source, destination, bound_sites, prelink,
                                           emit, call_exports=stub_exports)
                transfer["evidence"] = "component" if pair is True else (pair or "fallthrough")
                if pair is True or pair == "identical_leaf":
                    counts["indirect_unchanged_pair"] += 1
                    if pair == "identical_leaf":
                        counts["blr_identical_leaf"] += 1
                elif pair == "kernel":
                    counts["blr_kernel_abi_pending"] += 1
                if kind in ("literal", "computed"):
                    require_executable(pc + slide, target)
                    counts[f"indirect_{kind}_fallthrough_target_verified"] += 1
                    continue
                require_executable(pc + slide, target)
                if any(start + slide <= target < start + slide + length
                       for _, start, length in code_ranges):
                    counts["indirect_fallthrough_target_in_selected_code"] += 1
                else:
                    counts["indirect_fallthrough_target_outside_selected_code"] += 1
            elif word & 0x9f000000 == 0x90000000:
                counts["adrp_total"] += 1
                if index + 8 > size or any(start <= pc + 4 < end for start, end in literals):
                    counts["adrp_requires_dataflow"] += 1
                    continue
                destination_register = word & 31
                use_index = index + 4
                followed_branch = False
                split_path = False
                alternate_loads, split_edges = set(), set()
                seen_adrp = set()
                for _ in range(96):
                    if use_index in seen_adrp:
                        break
                    seen_adrp.add(use_index)
                    if use_index + 4 > size or any(
                            start <= address + use_index < end for start, end in literals):
                        break
                    next_word, = struct.unpack_from("<I", blob, use_index)
                    if conditional_branch(next_word):
                        # One arm exits without using the page. Follow only
                        # an exact skip of RET X30, never an arbitrary jump.
                        dest, _ = emit.pc_relative_target(next_word, address + use_index)
                        if (dest == address + use_index + 8 and use_index + 12 <= size
                                and destination_register not in (0, 1, 30)
                                and struct.unpack_from("<I", blob, use_index + 4)[0] == 0xd65f03c0
                                and not any(lo <= address + use_index + 4 < hi for lo, hi in literals)):
                            followed_branch = True
                            use_index += 8
                            continue
                        split_path = True
                        edge = dest - address
                        split_edges.add(edge)
                        if (0 <= edge <= size - 4 and not any(
                                lo <= dest < hi for lo, hi in literals)):
                            consumer, = struct.unpack_from("<I", blob, edge)
                            if (consumer & 0x3fc00000 == 0x39400000
                                    and (consumer >> 5) & 31 == destination_register
                                    and destination_register != 31):
                                alternate_loads.add(edge)
                    if next_word & 0xfc000000 == 0x14000000 and len(seen_adrp) < 96:
                        branch_target, _ = emit.pc_relative_target(next_word, address + use_index)
                        branch_index = branch_target - address
                        if 0 <= branch_index <= size - 4 and branch_index not in seen_adrp and branch_index != index:
                            use_index = branch_index
                            followed_branch = True
                            continue
                    # AAPCS64 return path only. This dependency cannot qualify the callee ABI.
                    if 19 <= destination_register <= 28 and (
                            next_word & 0xfc000000 == 0x94000000 or
                            (next_word & 0xfffffc1f == 0xd63f0000
                             and (next_word >> 5) & 31 != destination_register)):
                        counts["adrp_callee_saved_crossings"] += 1
                        use_index += 4
                        continue
                    # FMOV Wd,Sn, LDUR Q and LDAXR Wt have distinct register effects.
                    if (next_word & 0xffe08400 == 0x6e000000 or next_word & 0xbffffc00 == 0x0f08a400 or (next_word & 0xfffffc00 == 0x889ffc00
                            and destination_register not in (next_word & 31, (next_word >> 5) & 31))
                          or (next_word & 0xffe0fc00 == 0x8800fc00 and destination_register not in
                              (next_word & 31, (next_word >> 5) & 31, (next_word >> 16) & 31))
                          or (next_word & 0xfffffc00 == 0x1e260000 and next_word & 31 != destination_register)
                            or (next_word & 0xffe00c00 == 0x3cc00000 and (next_word >> 5) & 31 != destination_register)
                            or (next_word & 0xfffffc00 == 0x885ffc00
                                and destination_register not in (next_word & 31, (next_word >> 5) & 31))):
                        use_index += 4
                        continue
                    writes_other_register = (
                        next_word & 0x7f800000 in (0x12800000, 0x52800000, 0x72800000)
                        and next_word & 31 != destination_register
                    )
                    writes_other_address = (
                        next_word & 0x1f000000 == 0x10000000
                        and next_word & 31 != destination_register
                    )
                    if (next_word & 0x7fe0ffe0 == 0x2a0003e0
                            and (next_word >> 16) & 31 == destination_register
                            and next_word & 31 not in (destination_register, 31)):
                        split_path = True
                    copies_to_other_register = (
                        next_word & 0x7fe0ffe0 == 0x2a0003e0
                        and next_word & 31 != destination_register
                    )
                    arithmetic_on_other_register = (
                        next_word & 0x1f800000 == 0x11000000
                        and next_word & 31 != destination_register
                        and (next_word >> 5) & 31 != destination_register
                    )
                    conditional_fallthrough = conditional_branch(next_word)
                    # Shifted integer ALU operations write Rd and flags only.
                    alu_other = (
                        next_word & 0x1f000000 in (0x0a000000, 0x0b000000)
                        and destination_register not in (
                            next_word & 31, (next_word >> 5) & 31, (next_word >> 16) & 31)
                    )
                    simd_duplicate = next_word & 0xffe0fc00 == 0x4e000c00
                    # Only cross operations that neither read nor define the tracked GPR.
                    independent_select = (
                        next_word & 0x3fe00800 == 0x1a800000
                        and destination_register not in (
                            next_word & 31, (next_word >> 5) & 31, (next_word >> 16) & 31)
                    )
                    independent_logical = (
                        next_word & 0x1f800000 == 0x12000000
                        and destination_register not in (next_word & 31, (next_word >> 5) & 31)
                    )
                    independent_indexed = (
                        next_word & 0x3b200c00 == 0x38200800
                        and destination_register not in (
                            next_word & 31, (next_word >> 5) & 31, (next_word >> 16) & 31)
                    )
                    # Pre/post-index forms also update Rn. Cross them
                    # only if neither written register is tracked.
                    independent_writeback = (
                        next_word & 0x3fe00400 in (0x38000400, 0x38400400)
                        and destination_register not in (next_word & 31, (next_word >> 5) & 31)
                    )
                    vector_writeback = (
                        next_word & 0xffe00400 in (0x3c800400, 0x3cc00400)
                        and (next_word >> 5) & 31 != destination_register
                    )
                    # Conditional compare updates NZCV only.
                    flag_compare = next_word & 0x3fe00410 == 0x3a400000
                    independent_multiply = (
                        next_word & 0x7fe00000 == 0x1b000000
                        and destination_register not in (
                            next_word & 31, (next_word >> 5) & 31,
                            (next_word >> 10) & 31, (next_word >> 16) & 31)
                    )
                    bitfield_other = (next_word & 0x1f800000 in (0x13000000, 0x13800000)
                                      and destination_register not in (next_word & 31, (next_word >> 5) & 31))
                    if not (next_word == 0xd503201f or writes_other_register or alu_other or bitfield_other
                            or simd_duplicate or independent_multiply or flag_compare
                            or independent_writeback or vector_writeback
                            or independent_select or independent_logical or independent_indexed
                            or writes_other_address or copies_to_other_register
                            or arithmetic_on_other_register or conditional_fallthrough
                            or next_word & 0x9ff80c00 == 0x0f000400
                            or (preserves_register(next_word, destination_register)
                                and (next_word >> 5) & 31 != destination_register)
                            or independent_vector_memory(next_word, destination_register)
                            or independent_memory(next_word, destination_register)):
                        break
                    use_index += 4
                if use_index + 4 > size or any(
                        start <= address + use_index < end for start, end in literals):
                    counts["adrp_requires_dataflow"] += 1
                    continue
                add, = struct.unpack_from("<I", blob, use_index)
                if followed_branch:
                    scope = "local_branch"
                else:
                    scope = "adjacent" if use_index == index + 4 else "fallthrough"
                if (len(alternate_loads) == 1 and (add >> 5) & 31 != destination_register):
                    # A taken-edge witness does not close the other path.
                    use_index, = alternate_loads
                    add, = struct.unpack_from("<I", blob, use_index)
                    scope = "taken_edge"
                if destination_register == 31 or (add >> 5) & 31 != destination_register:
                    if split_path and destination_register != 31:
                        page, _ = emit.pc_relative_target(word, pc + slide)
                        complete, uses = check_page_paths(blob, address, literals, [index + 4],
                                                          destination_register, page, switches)
                        if uses:
                            counts["graph_adrp_first_use_mapped"] += 1
                            if not complete:
                                counts["adrp_alternate_edge_pending"] += 1
                            continue
                    counts["adrp_requires_dataflow"] += 1
                    continue
                page, _ = emit.pc_relative_target(word, pc + slide)
                if add & 0xff800000 == 0x91000000:
                    shift = 12 if add & (1 << 22) else 0
                    target = page + (((add >> 10) & 4095) << shift)
                    mapped = any(seg["va"] <= target < seg["va"] + seg["size"]
                                 for seg in destination)
                    operation = "add"
                else:
                    # Decode only memory forms that leave the base
                    # register unchanged during address calculation.
                    memory_kind = add & 0x3fc00000
                    scalar = memory_kind in (0x39000000, 0x39400000, 0x3d000000, 0x3d400000)
                    vector128 = memory_kind in (0x3d800000, 0x3dc00000) and add >> 30 == 0
                    if scalar or vector128 or add & 0xffc00000 == 0xb9800000:
                        width = 16 if vector128 else 1 << (add >> 30)
                        displacement = ((add >> 10) & 4095) * width
                        operation = "ldr" if memory_kind & 0x00400000 or add & 0xffc00000 == 0xb9800000 else "str"
                    elif add & 0x3fe00c00 in (0x38000000, 0x38400000):
                        width = 1 << (add >> 30)
                        immediate = (add >> 12) & 511
                        displacement = (immediate ^ 256) - 256
                        operation = "ldur" if add & 0x00400000 else "stur"
                    elif add & 0x7f800000 == 0x29000000:
                        element_width = 8 if add & (1 << 31) else 4
                        width = 2 * element_width
                        immediate = (add >> 15) & 127
                        displacement = ((immediate ^ 64) - 64) * element_width
                        operation = "ldp" if add & 0x00400000 else "stp"
                    else:
                        counts["adrp_requires_dataflow"] += 1
                        continue
                    target = page + displacement
                    mapped = any(seg["va"] <= target <= seg["va"] + seg["size"] - width
                                 for seg in destination)
                if split_path:
                    complete, uses = check_page_paths(blob, address, literals, [index + 4],
                                                      destination_register, page, switches)
                    if complete and uses:
                        counts["adrp_alternate_edge_closed"] += 1
                    else:
                        counts["adrp_alternate_edge_pending"] += 1
                region = "mapped" if mapped else "unmapped"
                key = f"{scope}_adrp_{operation}_{region}"
                counts[key] += 1
    report["c21y_class_names"] = {str(addr): next(iter(names)) for addr, names in classes.items()
                                    if len(names) == 1}
    report["c21y_parent_candidates"] = {str(k): sorted(v) for k,v in parents.items()}
    report["c21y_indirect_sites"] = indirect_sites
    report["c21y_page_paths"] = page_paths
    report["c21y_object_sites"] = object_sites
    return counts


def paired_component_tables(candidate, original, report, prelink, emit):
    """Recover contiguous read-only component slots from paired getMetaClass leaves."""
    new = prelink.macho(candidate)
    old = prelink.macho(original)
    slide = report["slide"]
    names = {int(k): v for k, v in report.get("c21y_class_names", {}).items()}
    if not names:
        return {}
    bindings = {b["new_site"]: b for b in report["bindings"]}
    if len(bindings) != len(report["bindings"]):
        raise ValueError("Duplicate component binding")
    images = [(original, old, prelink.exports(original, old)), (candidate, new, prelink.exports(candidate, new))]

    def read(which, addr, size, code=False):
        data, image, _ = images[which]
        if addr % (4 if code else 8) or not any(
                seg["initprot"] == (5 if code else 1) and seg["va"] <= addr
                and addr + size <= seg["va"] + min(seg["filesize"], seg["size"])
                for seg in image["segments"]):
            return None
        pos = prelink.backed_offset(image["segments"], addr, size, len(data))
        return data[pos:pos+size]

    # Derive the index from both OSObject tables. Reject absent or ambiguous exports.
    indices = []
    for which, (_, _, symbols) in enumerate(images):
        bases = [a for a, syms in symbols.items() if "__ZTV8OSObject" in syms]
        if len(bases) != 1 or read(which, bases[0], 16) != bytes(16):
            return {}
        raw = read(which, bases[0]+16, 15*8)
        if not raw:
            return {}
        matches = [i for i, addr in enumerate(struct.unpack("<15Q", raw))
                   if "__ZNK8OSObject12getMetaClassEv" in symbols.get(addr, ())]
        if len(matches) != 1:
            return {}
        indices.append(matches[0])
    if indices[0] != indices[1]:
        raise ValueError("OSObject getMetaClass slot moved")

    tables = {}
    duplicate_meta = set()
    for entry in bindings.values():
        if entry["kind"] != "component":
            continue
        addr = entry["new_target"]
        body = read(1, addr, 12, True)
        if not body:
            continue
        page, add, ret = struct.unpack("<III", body)
        if page & 0x9f00001f != 0x90000000 or add & 0xffc003ff != 0x91000000 or ret != 0xd65f03c0:
            continue
        meta = emit.pc_relative_target(page, addr)[0] + ((add >> 10) & 4095)
        if meta not in names:
            continue
        prior = entry["target"]
        if prior + slide != addr or read(0, prior, 12, True) != body:
            raise ValueError("Changed getMetaClass leaf")
        if emit.pc_relative_target(page, prior)[0] + ((add >> 10) & 4095) + slide != meta:
            raise ValueError("Changed metaclass address")
        base = entry["new_site"] - 8*indices[0]
        if (read(1, base-16, 16) != bytes(16) or read(0, base-slide-16, 16) != bytes(16)):
            continue
        slots = {}
        for delta in range(0, 8192, 8):
            b = bindings.get(base+delta)
            if not b or b["module"] != entry["module"]:
                break
            if b["site"] + slide != base + delta:
                raise ValueError("Mismatched original vtable address")
            before, after = b["target"], b["new_target"]
            if not read(0, before, 4, True) or not read(1, after, 4, True):
                break
            if (read(0, b["site"], 8) != struct.pack("<Q", before)
                    or read(1, b["new_site"], 8) != struct.pack("<Q", after)):
                raise ValueError("Vtable slot differs from paired binding")
            if b["kind"] == "component":
                if before + slide != after or read(0, before, 4, True) != read(1, after, 4, True):
                    raise ValueError("Component slot destination changed")
            elif b["kind"] != "kernel" or not set(images[0][2].get(before, ())).intersection(
                    images[1][2].get(after, ())):
                break
            slots[delta] = (before, after)
        if 8*indices[0] in slots:
            if meta in tables:
                duplicate_meta.add(meta)
            tables[meta] = (base, slots)
    for meta in duplicate_meta:
        tables.pop(meta)
    return tables


def dispatch_alternatives(report, tables, exports):
    """Search reachable subclass overrides without assuming all subclasses are known."""
    names = {int(k): v for k, v in report.get("c21y_class_names", {}).items()}
    symbols = {}
    for addr, group in exports.items():
        for symbol in group:
            if symbol.startswith("__ZN") and symbol.endswith("10gMetaClassE"):
                symbols.setdefault(symbol[4:-len("10gMetaClassE")], set()).add(addr)
    children = {}
    for k, parents in report.get("c21y_parent_candidates", {}).items():
        if len(parents) == 1 and int(k) in names:
            children.setdefault(parents[0], set()).add(int(k))
    counts = Counter()
    seen = set()
    for site in report["c21y_object_sites"]:
        hint = site.get("component_dispatch_hint")
        if hint:
            root = hint["metaclass"]
            expected = hint["target"]
        elif site.get("saved_export_pair"):
            roots = symbols.get(site["nominal_type"], set())
            root = next(iter(roots)) if len(roots) == 1 else None
            expected = site["nominal_target"]
        else:
            continue
        if site["call"] in seen:
            raise ValueError("Duplicate dispatch candidate")
        seen.add(site["call"])
        counts["reviewed"] += 1
        todo = [root] if root is not None else []
        visited, alternatives = set(), []
        missing = 0
        while todo:
            node = todo.pop()
            if node in visited:
                raise ValueError("Cyclic metaclass ancestry")
            visited.add(node)
            todo.extend(children.get(node, ()))
            if node == root:
                continue
            slot = tables.get(node, (None, {}))[1].get(site["slot_offset"])
            if not slot:
                missing += 1
            elif slot[1] != expected:
                alternatives.append(dict(class_name=names[node], meta=node, original=slot[0], target=slot[1]))
        if alternatives:
            reason = "possible_override"
        elif root is None:
            reason = "missing_metaclass"
        elif missing:
            reason = "missing_subclass_slot"
        elif len(visited) > 1:
            reason = "known_slots_agree"
        else:
            reason = "no_descendant_evidence"
        site["dispatch_review"] = dict(reason=reason, root=root, expected=expected,
                                       descendants=max(0,len(visited)-1), missing=missing,
                                       overrides=sorted(alternatives, key=lambda item:item["meta"]))
        counts[reason] += 1
    return dict(counts)


def classify_saved_objects(report, tables):
    """Keep nominal targets distinct from the BLR targets used for ABI qualification."""
    calls = {t["pc"]: t for t in report["c21y_indirect_sites"]
             if t.get("source") == "callee_saved_path"}
    stats = Counter()
    owners = {}
    names = report.get("c21y_class_names", {})
    for meta, (_, slots) in tables.items():
        for _, target in slots.values():
            owners.setdefault(target, set()).add(meta)
    seen = set()
    for site in report["c21y_object_sites"]:
        pc = site["call"]
        for key in ("component_dispatch_hint", "saved_export_pair", "dispatch_review"):
            site.pop(key, None)
        if pc not in calls:
            continue
        path = calls[pc]["saved_path"]
        ops = path["operations"]
        delta = site["slot_offset"]
        if (pc in seen or len(ops) < 2 or tuple(ops[0]) != ("load", delta)
                or tuple(ops[1]) != ("load", 0) or site["base_register"] != path["base_register"]
                or site["crossed_calls"] != len(path["edges"])):
            raise ValueError("Inconsistent saved vtable path")
        seen.add(pc)
        stats["sites"] += 1
        if not site.get("receiver_x0_verified") or site.get("receiver_path_dependent"):
            stats["ambiguous_receiver"] += 1
            continue
        if site["base_operations"]:
            stats["derived_object"] += 1
            continue
        if site.get("stock_target") and site.get("nominal_target") and set(
                site.get("target_symbols", ())).intersection(site.get("stock_target_symbols", ())):
            site["saved_export_pair"] = True
            stats["exported_pairs"] += 1
            continue
        meta = site.get("x1_candidate")
        if site.get("cast_class") and meta in tables and names.get(str(meta)) == site["cast_class"]:
            reason = "cast"
        elif path["base_register"] == 0 and path["stop"] in (
                "frame_save_x0", "return_boundary", "branch_boundary", "indirect_branch_boundary"):
            # Check the actual paired method entry. A RET or branch alone
            # is not evidence of a method boundary or a unique receiver.
            start = path["stop_pc"] + (0 if path["stop"] == "frame_save_x0" else 4)
            matches = owners.get(start, set())
            if len(matches) != 1:
                stats["no_unique_frame_owner"] += 1
                continue
            meta, = matches
            reason = "frame" if path["stop"] == "frame_save_x0" else "entry"
        else:
            stats["no_table"] += 1
            continue
        base, slots = tables[meta]
        if delta not in slots:
            stats["outside_verified_prefix"] += 1
            continue
        prior, target = slots[delta]
        site["component_dispatch_hint"] = dict(origin=reason, class_name=names[str(meta)],
                metaclass=meta, address_point=base, slot=base+delta, original_target=prior, target=target)
        stats[reason + "_pairs"] += 1
    if (stats["sites"] != report["c21y_saved_audit"].get("vtable_paths", 0)
            or sum(count for kind, count in stats.items() if kind != "sites") != stats["sites"]):
        raise ValueError("Incomplete callee-saved vtable inventory")
    stats["tables"] = len(tables)
    return dict(stats)




def local_text_names(data, image, targets):
    """Look up defined local functions without adding them to the export table."""
    tables = [at for cmd, at, size in image["commands"] if cmd == 2 and size == 24]
    if len(tables) != 1:
        return {}
    sym, count, strings, size = struct.unpack_from("<4I", data, tables[0]+8)
    if sym + 16*count > len(data) or strings + size > len(data):
        raise ValueError("Invalid local symbol table bounds")
    sections = [(seg, sec) for seg in image["segments"] for sec in seg["sections"]]
    names = {}
    for i in range(count):
        off, kind, idx, _, va = struct.unpack_from("<IBBHQ", data, sym+16*i)
        if va not in targets or kind not in (0x0e, 0x1e) or not 1 <= idx <= len(sections):
            continue
        seg, sec = sections[idx-1]
        if (seg["initprot"] != 5 or sec["name"] != "__text" or
                not sec["va"] <= va <= sec["va"] + sec["size"] - 4):
            continue
        end = data.find(b"\0", strings+off, strings+size)
        if not 0 < off < size or end < 0:
            continue
        name = data[strings+off:end].decode()
        if name.startswith("__ZN"):
            names.setdefault(va, []).append(name)
    return names


def nvram_wrapper(data, segments, address, symbols, prelink, emit):
    """Recognize a complete arm64 bool wrapper around setPropertyInternal."""
    def executable(va, size):
        return va % 4 == 0 and any(seg["initprot"] == 5 and seg["va"] <= va and
            va + size <= seg["va"] + min(seg["size"],seg["filesize"]) for seg in segments)
    if not executable(address, 28):
        return None
    off = prelink.backed_offset(segments, address, 28, len(data))
    ops = struct.unpack_from("<7I", data, off)
    if (ops[:2] != (0xa9bf7bfd,0x910003fd) or ops[2] >> 26 != 0x25 or
            ops[3:] != (0x7100001f,0x1a9f17e0,0xa8c17bfd,0xd65f03c0)):
        return None
    target = emit.pc_relative_target(ops[2], address+8)[0]
    required = "__ZN9IODTNVRAM19setPropertyInternalEPK8OSSymbolP8OSObject"
    if executable(target,4) and required in symbols.get(target, ()):
        return target
    return None


def inspect_object_slots(candidate, original, report, prelink, emit):
    """Record nominal dispatch candidates without assuming an exact runtime type."""
    from bisect import bisect_right

    image = prelink.macho(candidate)
    segments = image["segments"]
    exports = prelink.exports(candidate, image)
    by_name = {name: addr for addr, names in exports.items() for name in names}
    stock = prelink.macho(original)
    stock_exports = prelink.exports(original, stock)
    stock_tables = {}
    stock_meta = {}
    for address, names in stock_exports.items():
        for symbol in names:
            if symbol.endswith("9metaClassE"):
                stock_meta.setdefault(symbol, set()).add(address)
            if symbol.startswith("__ZTV"):
                stock_tables.setdefault(symbol, set()).add(address)
    stock_boundaries = sorted(stock_exports)
    boundaries = sorted(exports)
    fixups = {item["new_site"]: item["new_target"] for item in report["bindings"]}
    factories = {
        "__ZN8OSNumber10withNumberEyj": "8OSNumber",
        "__ZN12OSDictionary12withCapacityEj": "12OSDictionary",
        "__ZN7OSArray12withCapacityEj": "7OSArray",
        "__ZN20OSCollectionIterator14withCollectionEPK12OSCollection": "20OSCollectionIterator",
        "__ZN8OSSymbol11withCStringEPKc": "8OSSymbol",
        "__ZN8OSString11withCStringEPKc": "8OSString",
        "__ZN6OSData9withBytesEPKvj": "6OSData",
        "__ZN6OSData15withBytesNoCopyEPvj": "6OSData",
        "__ZN5OSSet12withCapacityEj": "5OSSet",
        "__ZN24IOBufferMemoryDescriptor12withCapacityEmjb": "24IOBufferMemoryDescriptor",
        "__ZN24IOBufferMemoryDescriptor11withOptionsEjmm": "24IOBufferMemoryDescriptor",
        "__ZN18IOMemoryDescriptor16withAddressRangeEyyjP4task": "18IOMemoryDescriptor",
        "__ZN12OSSerializer9forTargetEPvPFbS0_S0_P11OSSerializeES0_": "12OSSerializer",
    }
    compared_slots = set()
    cast = "__ZN15OSMetaClassBase12safeMetaCastEPKS_PK11OSMetaClass"
    counts = Counter()

    def read(va, fmt):
        try:
            off = prelink.backed_offset(segments, va, struct.calcsize(fmt), len(candidate))
        except ValueError:
            return None
        return struct.unpack_from(fmt, candidate, off)

    def executable(va):
        return va % 4 == 0 and any(
            seg["initprot"] & 4 and seg["va"] <= va
            and va + 4 <= seg["va"] + min(seg["size"], seg["filesize"]) for seg in segments)

    def resolve_stub(va):
        words = read(va, "<III")
        if words:
            page_word, load, branch = words
            if (page_word & 0x9f00001f == 0x90000010
                    and load & 0xffc003ff == 0xf9400210 and branch == 0xd61f0200):
                page, _ = emit.pc_relative_target(page_word, va)
                return fixups.get(page + ((load >> 10) & 4095) * 8)
        return va

    for site in report["c21y_object_sites"]:
        if site["source_callee"] is None:
            continue
        callee = resolve_stub(site["source_callee"])
        if callee is None or not executable(callee):
            continue
        names = exports.get(callee, [])
        if len(names) != 1:
            continue
        site["source_symbol"] = name = names[0]
        counts["named_producer"] += 1
        if site["base_operations"]:
            continue
        if name == cast:
            counts["safe_metacast"] += 1
            meta = site.get("x1_global_slot", site.get("x1_candidate"))
            if meta is None:
                counts["cast_argument_unresolved"] += 1
                continue
            symbols = exports.get(meta, [])
            if site.get("x1_source") == "global_slot":
                site["x1_global_slot"] = meta
                site["x1_candidate"] = None
                counts["cast_global_slot"] += 1
                if len(symbols) != 1 or not symbols[0].startswith("__ZN") or not symbols[0].endswith("9metaClassE"):
                    counts["cast_global_unrecognized"] += 1
                    continue
                field = symbols[0]
                expected = field[:-len("9metaClassE")] + "10gMetaClassE"
                originals = stock_meta.get(field, set())
                pointer = read(meta, "<Q")
                if not pointer or len(originals) != 1:
                    counts["cast_global_unavailable"] += 1
                    continue
                original_field, = originals
                off = prelink.backed_offset(stock["segments"], original_field, 8, len(original))
                original_pointer, = struct.unpack_from("<Q", original, off)
                symbols = exports.get(pointer[0], [])
                if expected not in symbols or expected not in stock_exports.get(original_pointer, []):
                    counts["cast_global_mismatch"] += 1
                    continue
                site["x1_candidate"] = pointer[0]
                site["stock_metaclass"] = original_pointer
                site["metaclass_symbol"] = expected
                counts["cast_global_matched"] += 1
            if not symbols:
                class_name = report.get("c21y_class_names", {}).get(str(meta))
                if class_name:
                    site["cast_class"] = class_name
                    counts["cast_constructor_name"] += 1
                else:
                    counts["cast_argument_without_symbol"] += 1
                continue
            if len(symbols) == 1 and symbols[0].startswith("__ZN") and symbols[0].endswith("10gMetaClassE"):
                nominal = symbols[0][4:-len("10gMetaClassE")]
            else:
                continue
        else:
            nominal = factories.get(name)
        if not nominal:
            continue
        site["nominal_type"] = nominal
        counts["nominal_type"] += 1
        table = by_name.get("__ZTV" + nominal)
        delta = site["slot_offset"]
        if table is None or delta < 0 or delta % 8 or read(table, "<QQ") != (0, 0):
            continue
        slot = table + 16 + delta
        end = bisect_right(boundaries, table)
        if end == len(boundaries) or slot + 8 > boundaries[end]:
            continue
        pointer = read(slot, "<Q")
        if not pointer or not executable(pointer[0]):
            continue
        site["nominal_slot"] = slot
        site["nominal_target"] = pointer[0]
        site["target_symbols"] = exports.get(pointer[0], [])
        counts["executable_nominal_slot"] += 1
        originals = stock_tables.get("__ZTV" + nominal, set())
        if len(originals) != 1:
            counts["stock_table_unresolved"] += 1
            continue
        original_table, = originals
        original_slot = original_table + 16 + delta
        limit = bisect_right(stock_boundaries, original_table)
        if limit == len(stock_boundaries) or original_slot + 8 > stock_boundaries[limit]:
            counts["stock_slot_outside_bound"] += 1
            continue
        off = prelink.backed_offset(stock["segments"], original_table, 24 + delta, len(original))
        if struct.unpack_from("<QQ", original, off) != (0, 0):
            counts["stock_header_unrecognized"] += 1
            continue
        stock_target, = struct.unpack_from("<Q", original, off + 16 + delta)
        site["stock_slot"] = original_slot
        site["stock_target"] = stock_target
        stock_names = stock_exports.get(stock_target, [])
        if not stock_names and nominal == "9IODTNVRAM":
            local = local_text_names(original, stock, {stock_target}).get(stock_target, [])
            if len(set(local)) == 1 and set(local).intersection(site["target_symbols"]):
                stock_names = local
                site["stock_symbol_source"] = "local_text"
                counts["local_text_matches"] += 1
        site["stock_target_symbols"] = stock_names
        if (not stock_names and nominal == "9IODTNVRAM" and delta == 184
                and "__ZN9IODTNVRAM11setPropertyEPK8OSSymbolP8OSObject" in site["target_symbols"]):
            old = nvram_wrapper(original, stock["segments"], stock_target, stock_exports, prelink, emit)
            new = nvram_wrapper(candidate, image["segments"], pointer[0], exports, prelink, emit)
            site["nvram_internal_targets"] = [old, new]
            print("IODTNVRAM paired setProperty wrappers:", bool(old and new))
            # An unnamed stock method remains unnamed. Keep its independent
            # code evidence separate from the exported-symbol count.
            if old and new:
                counts["paired_nvram_wrapper"] += 1
        if not stock_names or not site["target_symbols"]:
            counts["symbol_unavailable"] += 1
            continue
        if not set(stock_names).intersection(site["target_symbols"]):
            counts["slot_symbol_mismatch"] += 1
            continue
        if stock_target % 4 or not any(
                seg["initprot"] & 4 and seg["va"] <= stock_target
                and stock_target + 4 <= seg["va"] + min(seg["size"], seg["filesize"])
                for seg in stock["segments"]):
            counts["stock_target_invalid"] += 1
            continue
        if site.get("crossed_calls") and site.get("receiver_x0_verified") and not site.get("receiver_path_dependent"):
            counts["saved_nominal_pairs"] += 1
            if same_register_leaf(original, candidate, stock["segments"], image["segments"],
                                  stock_target, pointer[0], prelink):
                counts["saved_nominal_identical_leaf"] += 1
        compared_slots.add((original_slot, slot))
        counts["matching_slot_symbol"] += 1
        if site.get("receiver_path_dependent"):
            counts["slot_type_path_pending"] += 1
        elif site.get("receiver_x0_verified"):
            counts["matching_slot_with_receiver"] += 1
        else:
            counts["slot_receiver_unproven"] += 1
    tables = paired_component_tables(candidate, original, report, prelink, emit)
    report["saved_vtable_inventory"] = classify_saved_objects(report, tables)
    review = dispatch_alternatives(report, tables, exports)
    inventory = report["saved_vtable_inventory"]
    if review.get("reviewed", 0) != sum(inventory.get(k, 0) for k in (
            "cast_pairs", "exported_pairs", "frame_pairs", "entry_pairs")):
        raise ValueError("Missing dispatch review")
    # Compare all known destinations. This checks a narrow callee property,
    # not the actual dynamic receiver, so it cannot promote BLR evidence.
    leaf_cache = {}
    saved_calls = {t["pc"]:t for t in report["c21y_indirect_sites"] if t.get("source") == "callee_saved_path"}
    for obj in report["c21y_object_sites"]:
        decision = obj.get("dispatch_review")
        if not decision:
            continue
        call = saved_calls[obj["call"]]
        if call["evidence"] != "unknown" or call.get("candidate_target") is not None:
            raise ValueError("Unresolved receiver promoted to an exact target")
        hint = obj.get("component_dispatch_hint")
        before = hint["original_target"] if hint else obj["stock_target"]
        pairs = {(before,decision["expected"])}
        pairs.update((item["original"],item["target"]) for item in decision["overrides"])
        for pair in pairs:
            if pair not in leaf_cache:
                leaf_cache[pair] = same_register_leaf(original,candidate,stock["segments"],segments,
                                                       pair[0],pair[1],prelink)
        decision["all_known_identical_leaf"] = all(leaf_cache[p] for p in pairs)
        decision["unproven_crossings"] = sum(not ok for _, ok in call["saved_path"]["dependencies"])
        if decision["all_known_identical_leaf"]:
            review["all_known_identical_leaf"] = review.get("all_known_identical_leaf",0) + 1
        if decision["unproven_crossings"]:
            review["pending_crossings_sites"] = review.get("pending_crossings_sites",0) + 1
    report["c21y_dispatch_review"] = review
    print(f"Dispatch review: {review}")
    print(f"Saved vtable inventory: {report['saved_vtable_inventory']}")
    counts["unique_matched_slots"] = len(compared_slots)
    return dict(counts)


def qualify_prelink(report, audit, slots, verified_encodings, static_fixups):
    """Finalize this candidate after recomputing coverage from its verified bytes."""
    tracked = sum(audit[key] for key in (
        "indirect_literal_fallthrough_target_verified",
        "indirect_computed_fallthrough_target_verified",
        "indirect_fallthrough_target_in_selected_code",
        "indirect_fallthrough_target_outside_selected_code",
    ))
    calls = audit["indirect_call_requires_target_analysis"]
    unresolved = {key: count for key, count in audit.items() if key.startswith("unresolved_blr_")}
    if tracked + sum(unresolved.values()) != calls:
        raise ValueError("Missing or duplicate indirect call coverage")
    unmapped = sum(value for key, value in audit.items() if key.endswith("_unmapped"))
    pending = audit["adrp_requires_dataflow"]
    covered = sum(n for k, n in audit.items()
                  if "_adrp_" in k and k.endswith(("_mapped", "_unmapped")))
    if covered + pending != audit["adrp_total"]:
        raise ValueError("ADRP coverage inconsistent")
    if audit["direct_calls"] != (audit["direct_call_into_selected_code"]
                                  + audit["direct_call_outside_known_code"]):
        raise ValueError("Direct call coverage inconsistent")
    if not (verified_encodings == report["pc_relative_encodings_preserved"] > 0
            and static_fixups == len(report["bindings"]) > 0 and audit["adrp_total"] > 0
            and audit["direct_calls"] > 0 and calls > 0):
        raise ValueError("Missing mandatory C21Y input coverage")
    if audit["br_total"] != sum(audit[k] for k in (
            "bounded_switch_sites", "br_stub_component", "br_stub_kernel", "br_stub_identical_leaf", "indirect_branches_pending")):
        raise ValueError("Indirect branch coverage inconsistent")
    graphs = report.get("c21y_page_paths", [])
    exit_counts = Counter()
    exit_pairs = Counter()
    for graph in graphs:
        for edge in graph["unresolved"]:
            if edge["reason"] in ("panic_stub", "panic_wrapper"):
                if edge["instruction"] & 0xfc000000 != 0x94000000 or not edge.get("exit"):
                    raise ValueError("Missing ADRP panic call evidence")
                old_entry, new_entry = edge["exit"]["entry_words"]
                exit_pairs["same_entry" if old_entry == new_entry else "different_entry"] += 1
                exit_counts[edge["exit"]["symbol"]] += 1
            if edge["reason"] == "trap":
                if edge["instruction"] & 0xffe0001f != 0xd4200000:
                    raise ValueError("ADRP trap opcode mismatch")
                exit_counts[f'brk_{(edge["instruction"] >> 5) & 65535:#x}'] += 1
    if exit_counts["_panic"] + exit_counts["___stack_chk_fail"] != audit["adrp_panic_exit_pending"]:
        raise ValueError("Incomplete panic exit inventory")
    graph_unmapped = sum(e["reason"] in ("unmapped_operand", "unmapped_atomic")
                         for g in graphs for e in g["unresolved"])
    if (len({g["adrp"] for g in graphs}) != len(graphs)
            or len(graphs) != audit["page_graph_count"]
            or any(not g["uses"] and not g["unresolved"] for g in graphs)
            or sum(len(g["uses"]) for g in graphs) != audit["page_graph_consumers"]
            or sum(bool(g["unresolved"]) for g in graphs) != audit["page_graph_blocked_sites"]):
        raise ValueError("ADRP graph evidence differs from coverage")
    # Split paths and indirect jumps are not settled by a mapped first use.
    flow = (pending == unmapped == graph_unmapped == audit["adrp_alternate_edge_pending"] == audit["page_graph_blocked_sites"] == 0
            and audit["indirect_branches_pending"] == 0)
    relocation = flow and covered == audit["adrp_total"]
    unresolved_slots = {key: slots[key] for key in (
        "cast_argument_unresolved", "cast_global_unrecognized", "cast_global_unavailable",
        "cast_global_mismatch", "cast_argument_without_symbol", "stock_table_unresolved",
        "stock_slot_outside_bound", "stock_header_unrecognized", "symbol_unavailable",
        "slot_symbol_mismatch", "stock_target_invalid", "slot_receiver_unproven",
        "slot_type_path_pending") if slots.get(key)}
    receivers = audit["blr_receiver_slot"] + audit["blr_receiver_unproven"]
    if receivers != len(report.get("c21y_object_sites", [])) or receivers > calls:
        raise ValueError("Incomplete BLR receiver accounting")
    review = report.get("c21y_dispatch_review", {})
    inventory = report.get("saved_vtable_inventory", {})
    if (review.get("reviewed", 0) != sum(review.get(k,0) for k in (
            "possible_override","missing_metaclass","missing_subclass_slot",
            "known_slots_agree","no_descendant_evidence"))
            or inventory.get("sites", 0) != report.get("c21y_saved_audit", {}).get("vtable_paths", 0)):
        raise ValueError("Missing runtime dispatch evidence")
    saved = report.get("c21y_saved_audit", {})
    if (saved.get("paths", 0) != audit["saved_paths"] or saved.get("edges", 0) != audit["saved_edges"]
            or saved.get("unresolved", 0) != audit["unresolved_blr_callee_saved_path"]
            or saved.get("pending", 0) + saved.get("leaf_preserved", 0) != audit["saved_edges"]):
        raise ValueError("Saved path coverage mismatch")
    pairs = audit["indirect_unchanged_pair"]
    records = report.get("c21y_indirect_sites", ())
    call_pcs = {s["pc"] for s in records if s["op"] == "blr"}
    seen_receivers = set()
    receiver_counts = Counter()
    for receiver in report.get("c21y_object_sites", ()):
        pc = receiver.get("call")
        if pc not in call_pcs or pc in seen_receivers:
            raise ValueError("Duplicate or orphan receiver")
        seen_receivers.add(pc)
        ok = receiver.get("receiver_x0_verified")
        if type(ok) is not bool:
            raise ValueError("Missing receiver proof status")
        receiver_counts["blr_receiver_slot" if ok else "blr_receiver_unproven"] += 1
        incoming_slots = receiver.get("incoming_receiver_slots", ())
        if incoming_slots:
            if (not ok or receiver.get("slot_offset") not in incoming_slots
                    or len(set(incoming_slots)) != len(incoming_slots)):
                raise ValueError("Inconsistent receiver slot evidence")
            receiver_counts["receiver_join_mixed" if len(incoming_slots) > 1
                            else "receiver_join_agreed"] += 1
        if receiver.get("receiver_path_dependent", False) != (len(incoming_slots) > 1):
            raise ValueError("Inconsistent receiver path dependence")
    if any(receiver_counts[key] != audit[key] for key in (
            "blr_receiver_slot", "blr_receiver_unproven", "receiver_join_mixed", "receiver_join_agreed")):
        raise ValueError("Receiver evidence differs from audit")
    classified = Counter((s["op"], s["evidence"]) for s in records)
    expected = Counter({
        ("br", "unknown"): audit["indirect_branches_pending"],
        ("br", "kernel"): audit["br_stub_kernel"],
        ("br", "table"): audit["bounded_switch_sites"],
        ("br", "component"): audit["br_stub_component"],
        ("br", "identical_leaf"): audit["br_stub_identical_leaf"],
        ("blr", "unknown"): calls - tracked,
        ("blr", "kernel"): audit["blr_kernel_abi_pending"],
        ("blr", "identical_leaf"): audit["blr_identical_leaf"],
        ("blr", "component"): pairs - audit["blr_identical_leaf"],
        ("blr", "fallthrough"): tracked - pairs - audit["blr_kernel_abi_pending"],
    })
    if (len(records) != calls + audit["br_total"]
            or any(n < 0 for n in expected.values())
            or classified != +expected
            or any(s["op"] == "blr" and (
                (s["evidence"] == "unknown" and s.get("candidate_target") is not None)
                or (s["evidence"] != "unknown" and (
                    type(s.get("candidate_target")) is not int
                    or not 0 < s["candidate_target"] < 1 << 64
                    or s["candidate_target"] % 4))) for s in records)):
        raise ValueError("Indirect target evidence disagrees with qualification totals")
    if not 0 <= pairs <= tracked <= calls:
        raise ValueError("Inconsistent indirect ABI evidence")
    # Original caller and callee code must both survive at the same relative
    # address. A vtable symbol or an executable target alone cannot prove ABI.
    abi = (pairs == tracked == calls and not unresolved_slots and not saved.get("pending", 0)
           and audit["direct_call_outside_known_code"] == audit["indirect_branches_pending"] == 0
           and audit["br_stub_kernel"] == 0  # Matching exports alone do not prove kernel ABI.
           and audit["blr_receiver_unproven"] == audit["receiver_join_mixed"] == 0
           and slots.get("matching_slot_with_receiver", 0) == slots.get("matching_slot_symbol", 0)
           == slots.get("nominal_type", 0) > 0
           and slots.get("safe_metacast", 0) > 0)
    call_crossings = audit["adrp_callee_saved_crossings"] + audit["split_callee_saved_crossings"]
    if (call_crossings or saved.get("pending", 0)) and not abi:
        flow = relocation = False
    return {
        "candidate_sha256": report["candidate_sha256"],
        "adrp_exit_pairs": dict(exit_pairs), "adrp_exit_counts": dict(exit_counts), "adrp_graph_unmapped": graph_unmapped,
        "adrp_graph_sites": len(graphs), "adrp_graph_blocked": audit["page_graph_blocked_sites"],
        "adrp_graph_consumers": audit["page_graph_consumers"],
        "adrp_graph_reasons": dict(Counter(edge["reason"] for g in graphs for edge in g["unresolved"])),
        "dispatch_review": report.get("c21y_dispatch_review", {}),
        "saved_vtable_inventory": report.get("saved_vtable_inventory", {}),
        "adrp_call_crossings": call_crossings, "saved_registers": saved,
        "register_dataflow_qualified": flow,
        "adrp_split_paths_closed": audit["adrp_alternate_edge_closed"],
        "adrp_panic_exit_pending": audit["adrp_panic_exit_pending"],
        "adrp_split_paths_pending": audit["adrp_alternate_edge_pending"],
        "indirect_branches_pending": audit["indirect_branches_pending"],
        "br_identical_leaf_targets": audit["br_stub_identical_leaf"],
        "blr_kernel_abi_pending": audit["blr_kernel_abi_pending"],
        "blr_identical_leaf": audit["blr_identical_leaf"],
        "loop_switches": audit["loop_switches"],
        "br_tail_chain": audit["br_tail_chain"],
        "br_component_targets": audit["br_stub_component"],
        "br_kernel_targets_abi_pending": audit["br_stub_kernel"],
        "br_receiver_slot": audit["br_receiver_slot"],
        "blr_non_x0_alias": audit["blr_non_x0_alias"],
        "receiver_join_mixed": audit["receiver_join_mixed"],
        "receiver_join_agreed": audit["receiver_join_agreed"],
        "blr_receiver_slot": audit["blr_receiver_slot"],
        "blr_receiver_unproven": audit["blr_receiver_unproven"],
        "direct_abi_pending": audit["direct_call_outside_known_code"],
        "unchanged_blr_pairs": pairs,
        "indirect_abi_pending": calls - pairs, "slot_blockers": unresolved_slots,
        "adrp_pending": pending, "unmapped": unmapped,
        "indirect_calls": calls, "fallthrough_targets": tracked,
        "without_fallthrough_target": calls - tracked,
        "unresolved_by_source": unresolved,
        "object_sources": {k: v for k, v in audit.items() if k.startswith("object_origin_")},
        "instruction_relocation_complete": relocation,
        "abi_qualified": abi,
        "loadable": relocation and abi,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("candidate", "native", "original", "board", "kit", "bindings"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.kit.resolve()))
    import emit_prelink
    import native_prelink

    spec = tomllib.loads(args.board.read_text(encoding="utf-8"))["kernel"]["prelink"]
    report = json.loads(args.candidate.with_suffix(".json").read_text(encoding="utf-8"))
    original = args.original.read_bytes()
    if sha256(original).hexdigest() != spec["kernelcache_sha256"]:
        raise ValueError("Original kernelcache does not match the C21Y pin")
    if report["slide"] != int(spec["slide"], 0) or report.get("page_size", 4096) != 4096:
        raise ValueError("Candidate does not match the configured C21Y slide and page size")
    candidate = args.candidate.read_bytes()
    counts = check_candidate(
        candidate, args.native.read_bytes(), original,
        report, spec["roots"], native_prelink,
    )
    print(f"Static pointer fixups verified: {sum(counts.values())} ({dict(counts)})")
    linkage = kernel_code_edges(original, candidate, report["bindings"], native_prelink)
    if linkage["code_sites"] + linkage.get("data_sites", 0) != counts["kernel"]:
        raise ValueError("Kernel code/data coverage differs from the binding plan")
    print(f"Kernel binding identity: {linkage}", flush=True)
    ctors = constructor_slots(candidate, original, report, native_prelink)
    audit = audit_call_boundaries(candidate, original, report, native_prelink, emit_prelink, ctors)
    print(f"Call and register audit: {dict(audit)}", flush=True)
    bindings = json.loads(args.bindings.read_text(encoding="utf-8"))
    verified = verify_code_and_storage(candidate, original, report, bindings, native_prelink, emit_prelink)
    slots = inspect_object_slots(candidate, original, report, native_prelink, emit_prelink)
    print(f"Nominal object dispatch: {slots}", flush=True)
    qualification = qualify_prelink(report, audit, slots, verified, sum(counts.values()))
    qualification["nominal_dispatch"] = slots
    qualification["kernel_binding_identity"] = linkage
    report["register_dataflow_qualified"] = qualification["register_dataflow_qualified"]
    report["c21y_validation"] = qualification
    for key in ("instruction_relocation_complete", "abi_qualified", "loadable"):
        report[key] = qualification[key]
    report_path = args.candidate.with_suffix(".json")
    pending = report_path.with_suffix(".json.partial")
    pending.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    pending.replace(report_path)
    print(f"C21Y qualification: {qualification}", flush=True)
    blockers = [key for key in ("instruction_relocation_complete", "abi_qualified", "loadable")
                if qualification.get(key) is not True]
    if blockers:
        print("::warning title=Release qualification incomplete::Static pointer verification "
              "passed; release qualification is missing: " + ", ".join(blockers))
    else:
        print("Release qualification complete: instruction relocation, ABI and loadable flags set")


if __name__ == "__main__":
    main()
