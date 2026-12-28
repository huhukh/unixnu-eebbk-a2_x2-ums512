"""Replay the mixed 20F66 receiver paths. A table match does not prove a runtime class."""
import argparse
import csv
import hashlib
import json
import mmap
from pathlib import Path
import struct
import sys

from c21y_prelink import receiver_slot, frame_first_call


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def analyze(image, report, kit, output, original=None):
    sys.path.insert(0, str(kit))
    import native_prelink as native
    import emit_prelink as emit

    require(hashlib.sha256(image).hexdigest() == report['candidate_sha256']
            == report['c21y_validation']['candidate_sha256'], 'Stale candidate')
    parsed = native.macho(image)
    segments = parsed['segments']
    if original is not None:
        require(hashlib.sha256(original).hexdigest() == report["original_sha256"], "Wrong stock cache")
        old_segments = native.macho(original)["segments"]
        old_symbols = native.exports(original, native.macho(original))
        slide = report["slide"]

    def paired_code(addr, length):
        code = read(addr, length, 5)
        if original is not None:
            pos = native.backed_offset(old_segments, addr-slide, length, len(original))
            require(original[pos:pos+length] == code, 'Instruction bytes changed')
        return code
    exports = native.exports(image, parsed)
    bindings = {b['new_site']: b for b in report['bindings']}
    require(len(bindings) == len(report['bindings']), 'Duplicate fixup')

    def read(addr, size, prot):
        require(any(s['initprot'] == prot and s['va'] <= addr and
                    addr+size <= s['va']+min(s['size'], s['filesize']) for s in segments),
                f'Unexpected segment at {addr:#x}')
        i = native.backed_offset(segments, addr, size, len(image))
        return image[i:i+size]

    def ptr(addr):
        return struct.unpack('<Q', read(addr, 8, 1))[0]

    def symbol(name):
        addr, = [a for a, names in exports.items() if name in names]
        return addr

    def media_table():
        # Derive the metaclass getter index from this exact linked kernel.
        obj = symbol('__ZTV8OSObject')+16
        getter = symbol('__ZNK8OSObject12getMetaClassEv')
        index, = [i for i in range(15) if ptr(obj+i*8) == getter]
        tables = set()
        for b in bindings.values():
            if b['module'] != 'com.apple.iokit.IOStorageFamily' or b['kind'] != 'component':
                continue
            addr = b['new_target']
            if not any(s['initprot'] == 5 and s['va'] <= addr <= s['va']+s['filesize']-12 for s in segments):
                continue
            page, add, ret = struct.unpack('<III', read(addr, 12, 5))
            if (page & 0x9f00001f != 0x90000000 or add & 0xffc003ff != 0x91000000
                    or ret != 0xd65f03c0):
                continue
            meta = emit.pc_relative_target(page, addr)[0] + ((add >> 10) & 4095)
            if report['c21y_class_names'].get(str(meta)) != 'IOMedia':
                continue
            base = b['new_site']-8*index
            if read(base-16, 16, 1) == bytes(16) and ptr(b['new_site']) == addr:
                tables.add(base)
        base, = tables
        return base

    def replay(site, route):
        # Reconstruct only recorded incoming edges, not the intervening dead bytes.
        pc, start = site['call'], route['block']
        seq = bytearray()
        require(0 < pc-start <= 4096 and not (pc-start)%4, 'Invalid block range')
        visited = set()
        at = start
        while at < pc:
            visited.add(at)
            ins = read(at, 4, 5)
            word, = struct.unpack('<I', ins)
            if word & 0xfc000000 == 0x14000000:
                # Some edges enter a shared MOV immediately before BLR.
                target = emit.pc_relative_target(word, at)[0]
                require(at < target <= pc, 'Branch leaves the receiver path')
                at = target
                continue
            require(word & 0xfffffc1f not in (0xd61f0000,0xd65f0000), 'Unexpected early exit')
            seq.extend(ins)
            at += 4
        require(set(route['joins']) <= visited | {pc}, 'Unreached join')
        seq.extend(read(pc, 4, 5))
        require(receiver_slot(seq, len(seq)-4, 0, (), ()) == route['slot'], 'Receiver mismatch')

    def exit_rows():
        for graph in report["c21y_page_paths"]:
            if not graph["unresolved"]:
                continue
            pc = graph["adrp"]
            word, = struct.unpack("<I", paired_code(pc, 4))
            require(word & 0x9f000000 == 0x90000000 and word & 31 == graph["register"]
                    and emit.pc_relative_target(word, pc)[0] == graph["page"], "ADRP mismatch")
            for edge in graph["unresolved"]:
                site = edge["pc"]
                op, = struct.unpack("<I", paired_code(site, 4))
                require(op == edge["instruction"], "Changed exit instruction")
                kind = edge["reason"]
                if kind == "trap":
                    require(op & 0xffe0001f == 0xd4200000, "Trap mismatch")
                    yield [hex(pc), hex(graph["page"]), hex(site), kind, "", "", "BRK " + hex((op>>5)&65535)]
                    continue
                require(kind in ("panic_stub", "panic_wrapper") and op >> 26 == 0x25, "Unexpected exit")
                dst = emit.pc_relative_target(op, site)[0]
                if kind == "panic_wrapper":
                    dst = frame_first_call(paired_code(dst, 96), dst, 0, (), emit)
                endpoint = edge["exit"]
                require(dst == endpoint["stub"], "Changed stub")
                page, load, jump = struct.unpack("<III", paired_code(dst, 12))
                require(page & 0x9f00001f == 0x90000010 and load & 0xffc003ff == 0xf9400210
                        and jump == 0xd61f0200, "Invalid ARM64 stub")
                slot = emit.pc_relative_target(page, dst)[0]+((load>>10)&4095)*8
                require(slot == endpoint["site"], "Stub slot mismatch")
                target = ptr(slot)
                if original is not None:
                    old_slot = emit.pc_relative_target(page, dst-slide)[0]+((load>>10)&4095)*8
                    require(old_slot + slide == slot, "ADRP stub slot did not move by slide")
                    off = native.backed_offset(old_segments,old_slot,8,len(original))
                    old_target, = struct.unpack_from("<Q",original,off)
                    require(old_target == endpoint["original"] and
                            endpoint["symbol"] in old_symbols.get(old_target,()), "Stock exit mismatch")
                require(target == endpoint["target"] and endpoint["symbol"] in exports.get(target, ()),
                        "Exit symbol mismatch")
                read(target,4,5)
                yield [hex(pc),hex(graph["page"]),hex(site),kind,hex(slot),hex(target),endpoint["symbol"]]

    exits = list(exit_rows())
    require(len({row[0] for row in exits}) == report["c21y_validation"]["adrp_graph_blocked"],
            "ADRP coverage mismatch")
    media = media_table()
    outputs = []
    for site in report['c21y_object_sites']:
        nominal = site.get('nominal_type')
        if not nominal:
            continue
        mixed = site.get('receiver_path_dependent')
        if not mixed and not (nominal == '9IODTNVRAM' and site.get('slot_offset') == 184):
            continue
        routes = site['receiver_routes'] if mixed else [dict(slot=site['slot_offset'],block=site['origin_pc'],joins=[])]
        if mixed:
            require(sorted({r['slot'] for r in routes}) == site['incoming_receiver_slots'], 'Incomplete route set')
        for route in routes:
            replay(site, route)
            slot = route['slot']
            require(slot >= 0 and slot % 8 == 0, 'Invalid virtual slot')
            evidence = 'nominal cast'
            klass = nominal
            if slot != site['slot_offset']:
                # Hypotheses only. Do not apply the nominal cast on a different branch.
                klass = {('8OSNumber',120):'9OSBoolean',
                         ('24IOBufferMemoryDescriptor',176):'18IOMemoryDescriptor',
                         **{('8OSNumber',s):'7IOMedia' for s in (1456,1472,1488)}}[nominal,slot]
                evidence = 'candidate only'
            base = media if klass == '7IOMedia' else symbol('__ZTV'+klass)+16
            require(read(base-16,16,1) == bytes(16), 'Invalid vtable header')
            target = ptr(base+slot)
            read(target,4,5)
            if klass == '7IOMedia':
                for delta in range(0,slot+8,8):
                    bind = bindings[base+delta]
                    require(bind['module']=='com.apple.iokit.IOStorageFamily' and
                            bind['new_target']==ptr(base+delta), 'Incomplete media table')
                require(bind['kind']=='component' and bind['target']+report['slide']==target, 'Unpaired media slot')
            if klass == nominal:
                require(target == site['nominal_target'], 'Changed nominal target')
            names = exports.get(target, [])
            if klass == '9IODTNVRAM':
                expected = '__ZN9IODTNVRAM11setPropertyEPK8OSSymbolP8OSObject'
                require(expected in names and slot == 184, 'Unexpected NVRAM dispatch')
                evidence = ('paired wrapper' if all(site.get('nvram_internal_targets',[None]))
                            else 'paired symbol' if site.get('stock_target_symbols')
                            else 'candidate symbol present, stock symbol missing')
            outputs.append([hex(site['call']),hex(route['block']),slot,klass,hex(target),
                            ' '.join(names),evidence])
    require(len(outputs)==10 and len({row[0] for row in outputs})==5, 'Unexpected 20F66 route coverage')
    with output.open('w', newline='',encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['call','block','slot_bytes','candidate_type','candidate_target','symbols','evidence'])
        writer.writerows(outputs)
    with output.with_name(output.stem+'-adrp.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['adrp','page','exit_pc','kind','slot','target','endpoint'])
        writer.writerows(exits)
    print('Replayed 9 mixed receiver paths and 1 NVRAM call.',len(exits),'ADRP exits. Global ABI status unchanged.')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('kernel','report','kit','output'):
        p.add_argument(name,type=Path)
    p.add_argument('--original', type=Path)
    args = p.parse_args()
    with args.kernel.open('rb') as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as image:
        original = args.original.read_bytes() if args.original else None
        analyze(image, json.loads(args.report.read_bytes()),args.kit,args.output,original)
