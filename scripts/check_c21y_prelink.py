"""Run the C21Y instruction and qualification regression cases with a local XnuPrelink kit."""
import struct
import sys
from types import SimpleNamespace

import c21y_prelink as audit

if not __debug__:
    raise SystemExit("Regression checks require Python assertions")
sys.path.insert(0, sys.argv[1])
import emit_prelink
original = bytes(32)
source = [dict(name="__PRELINK_INFO", va=0, filesize=4,initprot=1),dict(name="__TEXT",va=4096,size=4096,filesize=4096,initprot=5)]
code = [dict(name="__TEXT_EXEC", va=0x1000, filesize=8, size=8, initprot=5)]
entry = dict(CFBundleIdentifier="driver", _PrelinkExecutableLoadAddr=4)
report = dict(components=["driver"], slide=0, bindings=[], known_inline_data=[])
def run(words):
    candidate = struct.pack("<" + "I" * len(words), *words)
    code[0].update(filesize=len(candidate), size=len(candidate))
    prelink = SimpleNamespace(
        macho=lambda image, at=0: {"segments": code if at or image is candidate else source},
        backed_offset=lambda segments, va, size, length: va if va < 32 else 0,
        unserialize_xml=lambda data: {"_PrelinkInfoDictionary": [entry]},
    )
    return audit.audit_call_boundaries(candidate, original, report, prelink, emit_prelink)
assert run((0x90000000, 0xf9400401))["adjacent_adrp_ldr_unmapped"] == 1
assert run((0x94000000, 0xd503201f))["direct_call_into_selected_code"] == 1
try:
    run((0x94000002, 0xd503201f))
except ValueError as error:
    assert "non-executable or unbacked" in str(error)
else:
    raise AssertionError("unbacked target accepted")
print("PASS: unmapped ADRP/LDR and direct-call executable range checks")
assert run((0x90000000, 0xb9400401))["adjacent_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0x79000401))["adjacent_adrp_str_mapped"] == 1
report["bindings"] = [{"new_site": 0x1008, "new_target": 0x1000}]
assert run((0x58000040, 0xd63f0000))["indirect_literal_fallthrough_target_verified"] == 1
assert run((0x58000041, 0xd63f0000))["indirect_literal_fallthrough_target_verified"] == 0
print("PASS: scaled 16/32-bit operands and literal call register matching")

assert run((0x90000000, 0xfd400001))["adjacent_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0x3dc00001))["adjacent_adrp_ldr_unmapped"] == 1
assert run((0x90000000, 0x7dc00001))["adrp_requires_dataflow"] == 1
print("PASS: SIMD width, segment boundary and reserved encoding")

report["bindings"] = [{"new_site": 0x1010, "new_target": 0x1000}]
assert run((0x90000000, 0x91004001, 0xf9400022, 0xd63f0040))["indirect_fallthrough_target_in_selected_code"] == 1
assert run((0x90000000, 0x91004001, 0xf9400022, 0xd63f0000))["indirect_fallthrough_target_in_selected_code"] == 0
assert run((0x90000000, 0x52800001, 0xb9400002))["fallthrough_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0x52800000, 0xb9400002))["adrp_requires_dataflow"] == 1
print("PASS: ADD/LDR/BLR target chain and ADRP register clobber")
assert run((0x90000000, 0xb9800401))["adjacent_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0xf85ff001))["adjacent_adrp_ldur_unmapped"] == 1
assert run((0x90000000, 0x29400801))["adjacent_adrp_ldp_mapped"] == 1
assert run((0x90000000, 0xa9400801))["adjacent_adrp_ldp_unmapped"] == 1
assert run((0x90000000, 0x91400401))["adjacent_adrp_add_unmapped"] == 1
print("PASS: sign-extending load, signed offset, paired widths and shifted ADD")
assert run((0x90000000, 0xb4000041, 0xb9400002, 0xd503201f))["fallthrough_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0x91004001, 0xf9400022, 0xaa0203e3, 0x52800004, 0xd63f0060))["indirect_fallthrough_target_in_selected_code"] == 1
assert run((0x90000000, 0x91004001, 0xf9400022, 0x2a0203e3, 0x52800004, 0xd63f0060))["indirect_fallthrough_target_in_selected_code"] == 0
assert run((0x90000000, 0x91004001, 0xf9400022, 0xaa0203e3, 0x52800003, 0xd63f0060))["indirect_fallthrough_target_in_selected_code"] == 0
print("PASS: conditional fall-through, MOV alias, narrowing and register clobber")
assert run((0x90000000, 0xf9400041, 0xf9400002))["fallthrough_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0xf9400040, 0xf9400002))["adrp_requires_dataflow"] == 1
assert run((0x90000000, 0xa9400041, 0xf9400002))["adrp_requires_dataflow"] == 1
assert run((0x90000000, 0x91004001, 0xf9400022, 0xf9400083, 0xd63f0040))["indirect_fallthrough_target_in_selected_code"] == 1
assert run((0x90000000, 0x91004001, 0xf9400022, 0xf9400082, 0xd63f0040))["indirect_fallthrough_target_in_selected_code"] == 0
print("PASS: unrelated memory operations, pair clobber and overwritten call target")
assert run((0x10000000, 0xd63f0000))["indirect_computed_fallthrough_target_verified"] == 1
assert run((0x90000000, 0x91000002, 0xd63f0040))["indirect_computed_fallthrough_target_verified"] == 1
assert run((0x90000000, 0x91000022, 0xd63f0040))["indirect_computed_fallthrough_target_verified"] == 0
assert run((0x90000000, 0x14000002, 0x52800000, 0xf9400002))["local_branch_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0x94000002, 0x52800000, 0xf9400002))["adrp_requires_dataflow"] == 1
print("PASS: computed call target and local branch propagation")
report["bindings"] = [{"new_site": 0x1020, "new_target": 0x1040}, {"new_site": 0x1048, "new_target": 0x1000}]
assert run((0x90000000, 0xf9401001, 0xf9400422, 0xd63f0040))["indirect_fallthrough_target_in_selected_code"] == 1
report["bindings"].pop()
assert run((0x90000000, 0xf9401001, 0xf9400422, 0xd63f0040))["unresolved_blr_missing_fixup"] == 1
assert run((0xf9401001, 0xf9400422, 0xd63f0040))["unresolved_blr_multiple_loads"] == 1
print("PASS: chained fixups, missing second fixup and unknown object base")
report["bindings"] = [{"new_site": 0x1020, "new_target": 0x1040}, {"new_site": 0x1048, "new_target": 0x1000}]
assert run((0x90000000, 0xf9401001, 0xb4000041, 0xf9400422, 0xd63f0040))["indirect_fallthrough_target_in_selected_code"] == 1
assert run((0x90000000, 0xf9401001, 0xa9400823, 0xd63f0040))["indirect_fallthrough_target_in_selected_code"] == 1
assert run((0xf9400001, 0xf9400422, 0xd63f0040))["unresolved_blr_zero_base_then_slot"] == 1
assert run((0x90000000, 0xf9401001, 0x94000001, 0xf9400422, 0xd63f0040))["unresolved_blr_load"] == 1
print("PASS: conditional and paired loads, unknown table base, call barrier")
run((0x94000001, 0xf9400001, 0xf9400422, 0xd63f0040))
site, = report["c21y_object_sites"]
assert site["source_callee"] == 0x1004 and site["slot_offset"] == 8 and site["origin"] == "direct_result_x0"
run((0xd63f0100, 0xaa0003f3, 0x94000001, 0xf9400261, 0xf9400422, 0xd63f0040))
site, = report["c21y_object_sites"]
assert site["crossed_calls"] == 1 and site["origin"] == "indirect_result_x0"
assert site["source_callee"] is None
print("PASS: direct and indirect X0 provenance and callee-saved paths")
assert run((0x90000000, 0xd3407c42, 0xd63f0000))["indirect_computed_fallthrough_target_verified"] == 1
assert run((0x90000000, 0xd3407c40, 0xd63f0000))["indirect_computed_fallthrough_target_verified"] == 0
print("PASS: bitfield register preservation and clobber")

run((0x90000001, 0x14000002, 0xd65f03c0, 0x94000001, 0xf9400001, 0xf9400422, 0xd63f0040))
site, = report["c21y_object_sites"]
assert site["x1_candidate"] == 0x1000
run((0x90000001, 0xb4000063, 0x14000002, 0xd65f03c0, 0x94000001, 0xf9400001, 0xf9400422, 0xd63f0040))
site, = report["c21y_object_sites"]
# Both edges carry the same X1. Now overwrite X1 on one edge only.
assert site["x1_candidate"] == 0x1000
run((0x90000001, 0xb4000083, 0xb0000001, 0x14000002, 0xd65f03c0, 0x94000001, 0xf9400001, 0xf9400422, 0xd63f0040))
site, = report["c21y_object_sites"]
assert site["x1_candidate"] is None and site["x1_source"]=="join_unproven"
assert run((0x90000000, 0x4f00e400, 0xf9400002))["fallthrough_adrp_ldr_mapped"] == 1
assert run((0x90000000, 0x9acb0d20, 0xf9400002))["adrp_requires_dataflow"] == 1
print("PASS: single predecessor, conflicting branches, vector immediate and division clobber")


for ins,expected in [
 ((0x90000002,0xf9000be2,0xf9400be1),4096),
 ((0x90000002,0xf9000be2,0xb90013e3,0xf9400be1),None),
 ((0x90000002,0xf9000be2,0xd10043ff,0xf9400be1),None),
 ((0x90000002,0xa9010be3,0xa94107e3),4096)]:
 run(ins+(0x94000001,0xf9400001,0xf9400422,0xd63f0040))
 site,=report["c21y_object_sites"]
 assert site["x1_candidate"]==expected,(ins,site)
print("PASS: stack reload, partial overwrite, SP update, paired spill")
assert run((0x90000013,0x94000001,0xf9400262))['fallthrough_adrp_ldr_mapped']==1
assert run((0x90000009,0x94000001,0xf9400122))['adrp_requires_dataflow']==1
assert run((0x90000013,0xd63f0260,0xf9400262))['adrp_requires_dataflow']==1
assert run((0x90000013,0xd63f0100,0xf9400262))['fallthrough_adrp_ldr_mapped']==1
print("PASS: BL/BLR preserved register, volatile register and BLR operand")
assert run((0xf9400262,0xd65f03c0,0x90000013,0x17fffffd))['local_branch_adrp_ldr_mapped']==1
assert run((0x90000013,0x14000001,0x17ffffff))['adrp_requires_dataflow']==1
print('PASS: backward ADRP use and cycle rejection')
from collections import Counter
def q(r,a,slots,verified,count):
    r=dict(r)
    r.setdefault('c21y_indirect_sites',[
        dict(pc=0x2000,op="blr",candidate_target=0x1000,evidence="component" if a['indirect_unchanged_pair'] else "fallthrough")
    ]+[dict(op="br",evidence=k) for k in ("unknown","kernel")
       if a["indirect_branches_pending" if k=="unknown" else "br_stub_kernel"]])
    return audit.qualify_prelink(r,a,slots,verified,count)
r=dict(candidate_sha256="fixture",pc_relative_encodings_preserved=4,bindings=[1],loadable=False,abi_qualified=False,instruction_relocation_complete=False)
a=Counter(adrp_total=1,adjacent_adrp_add_mapped=1,direct_calls=1,direct_call_into_selected_code=1,indirect_call_requires_target_analysis=1,indirect_computed_fallthrough_target_verified=1,indirect_unchanged_pair=1)
slots=dict(matching_slot_with_receiver=1,matching_slot_symbol=1,nominal_type=1,safe_metacast=1)
assert q(r,a,slots,4,1)['loadable']
r.update(loadable=True,abi_qualified=True,instruction_relocation_complete=True)
for k in ['adrp_alternate_edge_pending','indirect_branches_pending','indirect_unchanged_pair']:
 b=a.copy()
 b[k]=1-b[k]
 b['br_total']=b['indirect_branches_pending']
 assert not q(r,b,slots,4,1)['loadable']
assert not q(r,a,dict(slots,cast_argument_unresolved=1),4,1)['loadable']
for k in ['adrp_total','direct_calls','indirect_call_requires_target_analysis']:
 b=a.copy()
 b[k]+=1
 try: q(r,b,slots,4,1)
 except ValueError: pass
 else: raise AssertionError(k)
assert run((0x90000003,0xb5000041,0xd65f03c0,0x91000063))['local_branch_adrp_add_mapped']==1
assert run((0x90000003,0xb5000041,0xd503201f,0x91000063))['adrp_alternate_edge_closed']==1
print("PASS: positive and negative qualification, stale flags, coverage gaps and return arm")
for alias,expected in [(0x910043e8,None),(0x910083e8,4096)]:
 run((0x90000002,0xf9000be2,alias,0xf800011f,0xf9400be1,0x94000001,0xf9400001,0xf9400422,0xd63f0040))
 site,=report["c21y_object_sites"]
 assert site["x1_candidate"]==expected,site
for fp,expected in [(0x910043fd,None),(0x910083fd,4096)]:
 run((fp,0x90000002,0xf9000be2,0xf80003bf,0xf9400be1,0x94000001,0xf9400001,0xf9400422,0xd63f0040))
 site,=report["c21y_object_sites"]
 assert site["x1_candidate"]==expected,site
print("PASS: SP alias and frame overlap")
assert run((0x90000013,0x94000001,0x91000268,0xd63f0100))['indirect_callee_saved_witnesses']==1
assert run((0x90000013,0x94000001,0xf9400268,0xd63f0100))['indirect_callee_saved_witnesses']==0
switch=(0x39400908,0x7100051f,0x54000108,0x9000000b,0x9100b16b,0x10000009,0xb8a8796a,0x8b0a0129,0xd61f0120,0xd65f03c0,0xd65f03c0,16,20)
assert run(switch)['bounded_switch_sites']==1
assert run(switch[:-1]+(21,))['indirect_branches_pending']==1
assert run(switch[:-1]+(84,))['indirect_branches_pending']==1
assert run((0xd503201f,)+switch[1:])['indirect_branches_pending']==1
print("PASS: bounded switch, invalid index guard, alignment, bounds and callee-saved fallthrough")
edge=run((0x90000013,0xb5000041,0xd65f03c0,0xf9400260))
assert edge['local_branch_adrp_ldr_mapped']==1
edge=run((0x90000013,0xb5000061,0xd65f03c0,0xd503201f,0xf9400260))
assert edge['taken_edge_adrp_ldr_mapped']==1 and edge['adrp_alternate_edge_closed']==1
print("PASS: taken-edge witness with proven return")

def stub(prot=1, incoming=(), target=0x3010, kind="component", sym="foo", ptr=None, instr=0xf9400210):
    seg=lambda addr,flags:dict(va=addr,filesize=0x80,initprot=flags)
    image=struct.pack("<III",0x90000010,instr,0xd61f0200)
    stubkit=SimpleNamespace(backed_offset=lambda *args:0)
    return audit.verify_br_stub(image,8,0x1008,0x2000,incoming,[],
        struct.pack("<Q",ptr if ptr is not None else target),struct.pack("<Q",0x1010),
        [seg(0x3000,prot),seg(0x3010,5)],[seg(0x1010,5)],
        {0x3000:dict(site=0x1000,target=0x1010,new_target=target,kind=kind)},[("sample",0x1010,8)],
        stubkit,lambda:({0x1010:['foo']},{target:[sym]}))
assert stub()=="component"
assert stub(kind='kernel')=='kernel'
assert stub(kind='kernel',sym='bar') is None
assert stub(prot=3) is None and stub(incoming={0x1004}) is None
assert stub(target=0x3014) is None and stub(target=0x3011) is None
assert stub(instr=0xf9400211) is None
try:stub(ptr=1)
except ValueError:pass
else:raise AssertionError("stale pointer")
b=a.copy()
b.update(br_total=1,br_stub_kernel=1)
assert not q(r,b,slots,4,1)['abi_qualified']
b['br_total']=2
try:q(r,b,slots,4,1)
except ValueError:pass
else:raise AssertionError('missing BR')
print("PASS: stub target, alias, execution, slot bytes, branch counts, ABI veto")
def compact_case(old=b'\x00\x01', current=b'\x00\x01',prot=1,wide=False,reorder=False,invalid=False,anchor=0x10000089,entry_op=0x39400908,guard_op=0x7100051f):
    ops=(entry_op,guard_op,0x54000108,0xb000000b,0x9100016b,anchor,0x3868696a,0x8b0a0929,0xd61f0120,0xd65f03c0,0xd65f03c0)
    if wide:
        ops=(0xd503201f,0xf100051f,0x54000108,0xb000000b,0x9100016b,0x10000089,0x7868796a,0x8b0a0929,0xd61f0120,0xd65f03c0,0xd65f03c0)
        if reorder:
            ops=ops[:1]+ops[3:5]+(ops[1],0x540000c8)+ops[5:]
        if invalid:
            ops=ops[:1]+(0x7100051f,)+ops[2:]
    raw=struct.pack("<11I",*ops)
    data=raw+current
    code[0].update(filesize=len(raw),size=len(raw))
    table=dict(name="__DATA_CONST",va=0x2000,filesize=len(current),size=len(current),initprot=prot)
    mock=SimpleNamespace(macho=lambda image,at=0:{"segments":code+[table] if at or image is data else source+[table]},
        backed_offset=lambda segments,va,size,length:len(raw) if va==0x2000 else (va if va<32 else 0),
        unserialize_xml=lambda data:{"_PrelinkInfoDictionary":[entry]})
    return audit.audit_call_boundaries(data,bytes(len(raw))+old,report,mock,emit_prelink)
assert compact_case()['bounded_switch_sites']==1
assert compact_case(old=b'\x00\x00')['indirect_branches_pending']==1
assert compact_case(prot=3)['indirect_branches_pending']==1
assert compact_case(old=b'\xff\xff',current=b'\xff\xff')['indirect_branches_pending']==1
print('PASS: compact switch, immutable data, byte identity and target bounds')

for ending,kind in [(0x52800003,"closed"),(0x14000000,"pending"),(0xd63f0100,"pending"),(0xf9400063,"closed"),(0xf97ffc63,"pending"),(0xd65f03c0,"closed")]:
    branch=run((0x90000003,0xb5000041,0x91000063,ending))
    assert branch['adrp_alternate_edge_'+kind]==1,(ending,branch)
def leaf(x,y=None,prot=5):
    data=lambda words:struct.pack("<%dI"%len(words),*words)
    seg=[dict(va=0,initprot=prot,filesize=len(x)*4)]
    return audit.same_register_leaf(data(x),data(y or x),seg,seg,0,0,SimpleNamespace(backed_offset=lambda seg,va,n,total:va))
ret=0xd65f03c0
assert leaf([ret]) and leaf([0x52800000,ret])
assert not leaf([0x52800000,ret],[0x52800020,ret])
for w in (0xd538d080,0xf9400400,0x94000000,0xd63f0100,0xd2800013,0x910003e0):
    assert not leaf([w,ret]),hex(w)
assert not leaf([ret],prot=7) and not leaf([0xd503201f])
print("PASS: matching and differing leaf functions, SP and memory rejection, alternate exits and loops")
copy_guard=(0xd503201f,0x7100053f,0x54000128,0x2a0903e8,0x9000000b,0x9100c16b,0x10000009,0xb8a8796a,0x8b0a0129,0xd61f0120,0xd65f03c0,0xd65f03c0,16,20)
assert run(copy_guard)['bounded_switch_sites']==1
assert run(copy_guard[:3]+(0xaa0903e8,)+copy_guard[4:])['indirect_branches_pending']==1
assert run(copy_guard[:3]+(0x2a1003e8,)+copy_guard[4:])['indirect_branches_pending']==1
print('PASS: copied W index, wrong source register and X alias')
def paired(ops, changed=False, incoming=(), literal=(), ptr=0x1010, prot=1, kind="component",target=0x3010):
    code=struct.pack('<%dI'%len(ops),*ops)
    old=bytearray(code.ljust(32,b'\0')+struct.pack('<Q',ptr))
    new=code.ljust(32,b'\0')+struct.pack('<Q',target)
    if changed: old[1]^=4
    kit=SimpleNamespace(backed_offset=lambda seg,va,n,total:va&4095)
    segments=lambda va:[dict(va=va+32,filesize=8,initprot=prot)]
    bindings={0x3020:dict(site=0x1020,kind=kind,target=0x1010,new_target=target)}
    return audit.unchanged_blr_chain(code,len(code)-4,0x1000,target,incoming,literal,[('m',0x1000,32)],
        0x2000,old,new,segments(0x1000),segments(0x3000),bindings,kit,emit_prelink)
chain=(0x90000008,0x91008108,0xf9400108,0xaa1303e0,0xd63f0100)
assert paired(chain) and paired((0x90000010,0x91004210,0xd63f0200))
assert not paired(chain,ptr=0x1018)
assert not paired(chain,changed=True) and not paired(chain,incoming={0x1004})
assert not paired(chain,prot=3) and not paired(chain,kind="kernel")
assert not paired(chain,literal=[(0x1010,0x1014)])
assert not paired(chain[:-2]+(0xaa1303e8,0xd63f0100))
assert not paired(chain[:-2]+(0x94000000,0xd63f0100))
assert run((0x90000008,0x14000002,0xd65f03c0,0xd63f0100))['indirect_computed_fallthrough_target_verified']==1
assert run((0x90000008,0xb4000063,0x14000002,0xd65f03c0,0xd63f0100))['indirect_computed_fallthrough_target_verified']==0
print("PASS: dual-image BLR reconstruction, aliases, alternate entries and stale bindings")
assert paired((0x90000008,0x9100a108,0xf90047e8,0xf85f8108,0xd63f0100))
assert not paired((0x90000008,0x9100a108,0xf8008508,0xf85f8108,0xd63f0100))
print('PASS: signed LDUR offset and store writeback rejection')


for vector,expected in [(0x3dc00060,"closed"),(0x3dc00460,"pending")]:
    result=run((0x90000003,0xb5000041,0x91000063,vector))
    assert result["adrp_alternate_edge_"+expected]==1,result
for branch,expected in [(0xd63f0100,"closed"),(0xd63f0260,"pending")]:
    result=run((0x90000013,0xb5000041,0x91000273,branch,0xf9400260))
    assert result["adrp_alternate_edge_"+expected]==1,result
b=a.copy()
b['split_callee_saved_crossings']=1
b['indirect_unchanged_pair']=0
assert not q(r,b,slots,4,1)['register_dataflow_qualified']
b['indirect_unchanged_pair']=1
assert q(r,b,slots,4,1)['register_dataflow_qualified']
print("PASS: alternate vector width, BLR operand alias and ABI-dependent flow veto")

half=bytes([0,0,1,0])
assert compact_case(half,half,wide=True)['bounded_switch_sites']==1
assert compact_case(half,half,wide=True,reorder=True)['bounded_switch_sites']==1
assert compact_case(half,half,wide=True,invalid=True)['indirect_branches_pending']==1
assert compact_case(half,half[:-1],wide=True)['indirect_branches_pending']==1
assert compact_case(half,half,prot=3,wide=True)['indirect_branches_pending']==1
assert compact_case(half,bytes([0,0,1,1]),wide=True)['indirect_branches_pending']==1
print("PASS: unsigned halfword switches, hoisted page, X guard and high byte mismatch")
def receiver(words,edges=()):
 return audit.receiver_slot(struct.pack("<%dI"%len(words),*words),len(words)*4-4,0,edges,[])
assert receiver((0xf9400008,0xf9401508,0xd63f0100))==40
assert receiver((0xf9400008,0xf9401508,0x2a0103e0,0xd63f0100)) is None
assert receiver((0xf9400268,0xf9401508,0xaa1303e0,0xa8c17bfd,0xd61f0100))==40
assert receiver((0xf9400268,0xf9401508,0xaa1403e0,0xd63f0100)) is None
assert receiver((0xf9400268,0xf9401508,0xaa1303e0,0xa8c17be0,0xd61f0100)) is None
assert receiver((0xf9400008,0xf9401508,0xd63f0100),[8]) is None
assert receiver((0xf9400008,0x94000001,0xf9401508,0xd63f0100)) is None
assert receiver((0xf9400008,0xf9401508,0xf9400000,0xd63f0100)) is None
for other,ok in [(0xf9401508,1),(0xf9401908,0),(0xaa0003e8,0)]:
 counts=run((0xb4000083,0xf9400008,other,0x14000003,0xf9400008,0xf9401508,0xd63f0100))
 assert counts["receiver_join_agreed"]==ok,counts
assert not q(r,a,dict(slots,slot_receiver_unproven=1),4,1)['abi_qualified']
print("PASS: receiver identity, W alias, restore, mixed slots and ABI veto")
mix=run((0xb4000083,0xf9400008,0xf9401908,0x14000003,0xf9400008,0xf9401508,0xd63f0100))
assert mix['receiver_join_mixed']==1 and mix['receiver_join_agreed']==0
assert report['c21y_object_sites'][0]['incoming_receiver_slots']==[40,48]
assert not q(r,a,dict(slots,slot_type_path_pending=1),4,1)['abi_qualified']
prefix=(0xf9403be8,0xf9400108,0xf942c908)
tail=(0xf9403be0,0xd63f0100)
assert receiver(prefix+tail)==1424
assert receiver(prefix+(0xb90073e1,)+tail) is None
assert receiver(prefix+(0x910043ff,)+tail) is None
assert receiver(prefix+tail,[12]) is None
assert run((0x90000003,0xb5000041,0x91000063,0x885ffc69))['adrp_alternate_edge_closed']==1
assert run((0x90000003,0xb5000041,0x91000063,0x885ffc49))['adrp_alternate_edge_pending']==1
print('PASS: mixed X0 dispatch, reload, overwrite, SP adjustment and acquire load bounds')
def tailpair(tail=True,rd=0xa8c17bfd,kind='component',prot=1,stale=False,symbol='foo',leaf=True,entry=()):
 words=(0x90000008,0x91008108,0xf9400101,rd,0xd61f0020 if tail else 0xd63f0020)
 text=struct.pack('<5I',*words)
 oldptr=0x1030
 newptr=0x3030 if kind=='component' else 0x3040
 old=text.ljust(32,b'\0')+struct.pack('<Q',oldptr)
 new=text.ljust(32,b'\0')+struct.pack('<Q',newptr+4*stale)
 old=old.ljust(48,b'\0')+struct.pack('<I',0xd65f03c0)
 new=new.ljust(newptr-0x3000,b'\0')+struct.pack('<I',0xd65f03c0 if leaf else 0xd503201f)
 kit=SimpleNamespace(backed_offset=lambda seg,va,n,total:va&4095)
 seg=lambda base,ptr:[dict(va=base+32,filesize=8,initprot=prot),dict(va=ptr,filesize=4,initprot=5)]
 bd={0x3020:dict(site=0x1020,kind=kind,target=oldptr,new_target=newptr)}
 exports=lambda:({oldptr:['foo']},{newptr:[symbol]})
 return audit.unchanged_blr_chain(text,16,0x1000,None if tail else newptr,entry,[],[('m',oldptr,4)],0x2000,old,new,seg(0x1000,oldptr),seg(0x3000,newptr),bd,kit,emit_prelink,tail_exports=exports if tail else None,call_exports=None if tail else exports)
assert tailpair()=='component' and tailpair(False) is True
assert not tailpair(rd=0xa8c17be1) and not tailpair(entry={0x100c})
assert not tailpair(prot=3) and not tailpair(stale=True)
for tail in (False,True):
 assert tailpair(tail,kind='kernel')=='identical_leaf'
 assert tailpair(tail,kind='kernel',leaf=False)=='kernel'
 assert not tailpair(tail,kind='kernel',symbol='bar')
print('PASS: tail epilogue reload, BR and BLR leaf comparison, stale bytes, alias, and slot permissions')

def pair_load(second=False, width=16, corrupt=False):
    op = 0xa9400508 if second else 0xa9402101
    # Use offset +32 for the pair by encoding imm7=4.
    raw=struct.pack("<3I",0x90000008,op | (4<<15),0xd63f0020)
    def make(ptr):
        return raw.ljust(32,b'\0')+struct.pack("<QQ",*((0,ptr) if second else (ptr,0)))
    seg=lambda base:[dict(va=base+32,filesize=width,initprot=1)]
    slot=40 if second else 32
    entries={0x3000+slot:dict(site=0x1000+slot,kind="component",target=0x1000,new_target=0x3000)}
    kit=SimpleNamespace(backed_offset=lambda seg,va,n,total:va&4095)
    return audit.unchanged_blr_chain(raw,8,0x1000,0x3000,[],[],[('m',0x1000,12)],0x2000,
        make(0x1000),make(0x3004 if corrupt else 0x3000),seg(0x1000),seg(0x3000),entries,kit,emit_prelink)
for second in (False,True):
    assert pair_load(second)
    assert not pair_load(second,width=8)
    assert not pair_load(second,corrupt=True)

def identity(pairs, name="foo"):
    data=struct.pack("<II",0xd65f03c0,0xd65f03c0)
    symbols={0:["foo"],4:["foo"],16:["data"]}
    kit=SimpleNamespace(macho=lambda d:dict(segments=[dict(va=0,size=8,filesize=8,initprot=5)]),
        exports=lambda d,img:symbols if d is data else {0:[name],4:[name],16:["data"]},
        backed_offset=lambda seg,va,n,total:va)
    return audit.kernel_code_edges(data,bytearray(data),
        [dict(kind="kernel",target=x,new_target=y) for x,y in pairs],kit)
assert identity([(0,4),(0,4),(16,16)])["identical_register_leaf_sites"]==2
for pairs,name in [([(0,0),(4,0)],"foo"), ([(0,0),(0,4)],"foo"), ([(0,16)],"foo"),
                   ([(0,0)],"bar"), ([(1,0)],"foo"), ([(16,16)],"foo")]:
    try: identity(pairs,name)
    except ValueError: pass
    else: raise AssertionError((pairs,name))
print("PASS: full LDP span, lane identity, kernel exports, alias collisions, and code/data binding")

for rev in (0x6e600863, 0x2e200863, 0x6e6008a5,0x6f2c04c7,0x4f2c54c6):
    branch=run((0x90000003,0xb5000041,0xf9400064,rev,0xf9400064))
    graph,=report["c21y_page_paths"]
    assert graph["uses"]==[0x1008,0x1010] and not graph["unresolved"]
branch=run((0x90000003,0xb5000041,0xf9400064,0x38401563,0xd61f0060))
graph,=report["c21y_page_paths"]
assert graph["uses"]==[0x1008] and not graph["unresolved"]
for bad in (0x38401463,0x38401464,0x38001563,0x6ea00863,0x6f2c84c7,0xa9055fe3,0xd61f0060):
    branch=run((0x90000003,0xb5000041,0xf9400064,bad,0xf9400064))
    graph,=report["c21y_page_paths"]
    assert graph["unresolved"] and branch["page_graph_blocked_sites"]==1
print("PASS: SIMD REV32/USHR/SHL preserve page GPR, reserved size, spill and BR stay blocked")
# One successor blocks before the other supplies a valid page consumer.
branch=run((0x90000003,0xb5000061,0xd61f0100,0xd503201f,0xd503201f,0xf9400064))
graph,=report["c21y_page_paths"]
assert graph["uses"]==[0x1014] and graph["unresolved"][0]["reason"]=="unproven_branch"
assert branch["page_graph_blocked_sites"]==branch["adrp_alternate_edge_pending"]==1
branch=run((0x90000003,0xb5000041,0xf9400064,0xf97ffc63))
graph,=report["c21y_page_paths"]
assert graph["uses"]==[0x1008] and graph["unresolved"][0]["reason"]=="unmapped_operand"
b=a.copy()
b.update(page_graph_count=1,page_graph_consumers=1,page_graph_blocked_sites=1)
check=q(dict(r,c21y_page_paths=[graph]),b,slots,4,1)
assert check["adrp_graph_unmapped"]==1 and not check["loadable"]
try: q(dict(r,c21y_page_paths=[]),b,slots,4,1)
except ValueError: pass
else: raise AssertionError("disappearing graph evidence")
branch=run((0x90000003,0xb5000041,0xf9400064,0xa8c10fe1))
assert branch["adrp_alternate_edge_closed"]==1
print("PASS: disjoint ADRP arm evidence, unmapped sibling veto, missing report and LDP kill")

def loop_case(middle=0xd503201f,back=0x17fffff9,stock=b'\x00\x01',entry=0xb0000013):
    # x19 is established before the loop and preserved on the back edge.
    ops=(entry,0x91000273,middle,0xf100051f,0x540000c8,0x10000089,
         0x38686a6a,0x8b0a0929,0xd61f0120,back,0xd65f03c0)
    raw=struct.pack("<11I",*ops)
    data=raw+b'\x00\x01'
    code[0].update(filesize=len(raw),size=len(raw))
    table=dict(name="__DATA_CONST",va=0x2000,filesize=2,size=2,initprot=1)
    mock=SimpleNamespace(macho=lambda image,at=0:{"segments":code+[table] if at or image is data else source+[table]},
        backed_offset=lambda segments,va,size,length:len(raw) if va==0x2000 else (va if va<32 else 0),
        unserialize_xml=lambda data:{"_PrelinkInfoDictionary":[entry_record]})
    return audit.audit_call_boundaries(data,bytes(len(raw))+stock,report,mock,emit_prelink)
def late_case(late=0x528000a8,adr=0x100000a9,sub=0x51008908,back=0x17fffff8,stock=b'\x00\x01',entry=0xb0000013):
    # x19 is established before the loop and preserved on the back edge.
    ops=(entry,0x91000273,sub,0x7100051f,0x540000e8,adr,
         0x38686a6a,0x8b0a0929,late,0xd61f0120,back,0xd65f03c0)
    raw=struct.pack("<12I",*ops)
    data=raw+b'\x00\x01'
    code[0].update(filesize=len(raw),size=len(raw))
    table=dict(name="__DATA_CONST",va=0x2000,filesize=2,size=2,initprot=1)
    mock=SimpleNamespace(macho=lambda image,at=0:{"segments":code+[table] if at or image is data else source+[table]},
        backed_offset=lambda segments,va,size,length:len(raw) if va==0x2000 else (va if va<32 else 0),
        unserialize_xml=lambda data:{"_PrelinkInfoDictionary":[entry_record]})
    return audit.audit_call_boundaries(data,bytes(len(raw))+stock,report,mock,emit_prelink)
def masked_case(mask=0x92407ee8,cmp=0x710006ff,back=0x17fffff9,stock=b'\x00\x01',entry=0xb0000013):
    # x19 is established before the loop and preserved on the back edge.
    ops=(entry,0x91000273,cmp,0x540000e8,mask,0x10000089,
         0x38686a6a,0x8b0a0929,0xd61f0120,back,0xd65f03c0)
    raw=struct.pack("<11I",*ops)
    data=raw+b'\x00\x01'
    code[0].update(filesize=len(raw),size=len(raw))
    table=dict(name="__DATA_CONST",va=0x2000,filesize=2,size=2,initprot=1)
    mock=SimpleNamespace(macho=lambda image,at=0:{"segments":code+[table] if at or image is data else source+[table]},
        backed_offset=lambda segments,va,size,length:len(raw) if va==0x2000 else (va if va<32 else 0),
        unserialize_xml=lambda data:{"_PrelinkInfoDictionary":[entry_record]})
    return audit.audit_call_boundaries(data,bytes(len(raw))+stock,report,mock,emit_prelink)
entry_record=entry
assert loop_case()["loop_switches"]==1
assert loop_case(middle=0xaa0003f3)["indirect_branches_pending"]==1
assert loop_case(back=0x17fffffd)["indirect_branches_pending"]==1
assert loop_case(stock=b'\x00\x00')["indirect_branches_pending"]==1
assert loop_case(entry=0xd503201f)["indirect_branches_pending"]==1
branch=run((0x90000003,0xb5000041,0xf9400064,0xaa0303e8,0xf9400101,0xd61f0120))
graph,=report['c21y_page_paths']
assert 0x1010 in graph["uses"]
assert any(v["register"]==3 for v in graph["unresolved"])
assert branch["adrp_alternate_edge_pending"]==1
print("PASS: loop table identity, back-edge guard, alias witnesses and pending sibling")

sites=[dict(pc=4,module="driver",op="br",reg=1),dict(pc=8,module="driver",op="blr",reg=2)]
expected={4:("driver","br",1),8:("driver","blr",2)}
assert audit.verify_indirect_sites(sites,expected)==2
for invalid in [sites[:1],sites[:1]*2,[sites[0],dict(sites[1],reg=1)],[sites[0],dict(sites[1],op="br")]]:
    try: audit.verify_indirect_sites(invalid,expected)
    except ValueError: pass
    else: raise AssertionError("stale transfer passed")
try: q(dict(r,c21y_indirect_sites=[dict(pc=0x2000,op="blr",evidence="fallthrough")]),a,slots,4,1)
except ValueError: pass
else: raise AssertionError("stale ABI classification passed")
print("PASS: complete paired transfer inventory and per-site evidence veto")


assert not q(r,a,dict(slots,matching_slot_with_receiver=0),4,1)["abi_qualified"]
b=a.copy()
b.update(blr_receiver_unproven=1)
assert not q(dict(r,c21y_object_sites=[dict(call=0x2000,receiver_x0_verified=False)]),b,slots,4,1)["loadable"]
good=dict(pc=0x2000,op="blr",evidence="component",candidate_target=0x1000)
for record in [dict(good,evidence="identical_leaf"),dict(good,evidence="kernel"),
               *(dict(good,candidate_target=v) for v in (None,0,-4,0x1001,1<<64))]:
    try: q(dict(r,c21y_indirect_sites=[record]),a,slots,4,1)
    except ValueError: pass
    else: raise AssertionError(record)
b=a.copy()
b.update(br_total=1,br_stub_component=1)
for kind in ("unexpected","identical_leaf"):
    try: q(dict(r,c21y_indirect_sites=[good,dict(op="br",evidence=kind)]),b,slots,4,1)
    except ValueError: pass
    else: raise AssertionError(kind)
print("PASS: exact BR/BLR classification, target alignment and receiver veto")

receiver=dict(call=0x2000,slot_offset=8,receiver_x0_verified=True,incoming_receiver_slots=[8])
b=a.copy()
b.update(blr_receiver_slot=1,receiver_join_agreed=1)
assert q(dict(r,c21y_object_sites=[receiver]),b,slots,4,1)["abi_qualified"]
for bad in (dict(receiver,call=0x2100),dict(receiver,receiver_x0_verified=False),
            dict(receiver,slot_offset=0),dict(receiver,incoming_receiver_slots=[8,16]),
            dict(receiver,receiver_path_dependent=True)):
    try: q(dict(r,c21y_object_sites=[bad]),b,slots,4,1)
    except ValueError: pass
    else: raise AssertionError(bad)
b["receiver_join_agreed"],b["receiver_join_mixed"]=0,1
mixed=dict(receiver,incoming_receiver_slots=[8,16],receiver_path_dependent=True)
assert not q(dict(r,c21y_object_sites=[mixed]),b,slots,4,1)["abi_qualified"]
print("PASS: BLR receiver identity, incoming slots, mixed paths and stale receiver evidence")

assert masked_case()["loop_switches"]==1
for args in [dict(mask=0x92407ec8),dict(mask=0x924078e8),dict(cmp=0xf10006ff),
             dict(back=0x17fffffc),dict(stock=b'\x00\x00'),dict(entry=0xd503201f)]:
    assert masked_case(**args)["indirect_branches_pending"]==1,args
print("PASS: guarded W index, precise 32-bit mask, bypass, table mismatch and missing base")

assert late_case()["loop_switches"]==1
for args in [dict(late=0x528000a9),dict(late=0x528000b3),dict(sub=0xd1008908),
             dict(adr=0x10000089),dict(back=0x17fffffc),dict(stock=b'\x00\x00')]:
    assert late_case(**args)["indirect_branches_pending"]==1,args
print("PASS: delayed W index overwrite, ADR target range, base clobber and bypass")

raw=struct.pack("<4I",0x90000003,0xf9400064,0xd61f0100,0xd503201f)
checked=[("test",0x1000,raw,[(0x100c,0x1010)])]
g=dict(adrp=0x1000,register=3,page=0x1000,uses=[0x1004],
       unresolved=[dict(pc=0x1008,reason="unproven_branch",instruction=0xd61f0100)])
table_record=dict(op="br",module="test",evidence="table",targets=[0x1000,0x1004])
assert audit.verify_graph_sites([g],[table_record],checked,emit_prelink)==(1,1)
for bad in (dict(g,page=0x2000),dict(g,register=2),dict(g,uses=[0x1008]),dict(g,uses=[0x1004]*2),
            dict(g,uses=[0x100c]),dict(g,unresolved=[dict(g["unresolved"][0],instruction=0)])):
    try: audit.verify_graph_sites([bad],[],checked,emit_prelink)
    except ValueError: pass
    else: raise AssertionError(bad)
for targets in ([],[0x1000]*2,[0x1002],[0x100c],[0x1010]):
    try: audit.verify_graph_sites([],[dict(table_record,targets=targets)],checked,emit_prelink)
    except ValueError: pass
    else: raise AssertionError(targets)
print("PASS: ADRP opcode, register, page, consumer, rejected edge and switch code boundaries")

def saved_case(body=0x52800000, edge=(0x1000,19,"bl"), literals=()):
    raw=struct.pack("<4I",0x94000002,0xd63f0100,body,0xd65f03c0)
    record=dict(module="test",pc=0x1004,op="blr",source="callee_saved_path",
                saved_path=dict(edges=[edge],stop="return_boundary",operations=[("load",8),("load",0)]))
    return audit.verify_saved_paths([record],[("test",0x1000,raw,literals)],emit_prelink)
assert saved_case()["leaf_preserved"]==1
assert saved_case(0x52800013)["pending"]==1
assert saved_case(0xd63f0100)["pending"]==1
assert saved_case(literals=[(0x1008,0x100c)])["pending"]==1
for bad in [(0x1000,18,"bl"),(0x1000,19,"blr"),(0x1004,19,"blr"),(0x1001,20,"bl")]:
    try: saved_case(edge=bad)
    except ValueError: pass
    else: raise AssertionError(bad)
run((0xaa0003f3,0x94000001,0xf9400268,0xf9400508,0xd63f0100))
assert report["c21y_indirect_sites"][-1]["saved_path"]["edges"]==[(0x1004,19,"bl")]
print("PASS: X19 crossing identity, W19 clobber, nested transfer, invalid register and literal veto")

assert compact_case(bytes(2),bytes(2),anchor=0x100000a9,entry_op=0x51400528)["bounded_switch_sites"]==1
for anchor in (0x100000a9,0x10000069,0x30000089,0x10000088,0x90000089):
    assert compact_case(anchor=anchor)["indirect_branches_pending"]==1,hex(anchor)
run((0xa9bf7bfd,0xaa0003f3,0x94000001,0xf9400268,0xf9400508,0xd63f0100))
assert report["c21y_indirect_sites"][-1]["saved_path"]["stop"]=="frame_save_x0"
cycle=dict(pc=0x1000,module="test",reg=8,source="callee_saved_path",op="blr",evidence="unknown",
           saved_path=dict(edges=[(0x1000,19,"blr")],stop="window_limit",operations=[]))
cycle_code=[("test",0x1000,struct.pack("<I",0xd63f0100),[])]
result=audit.verify_saved_paths([cycle],cycle_code,emit_prelink)
assert result["self_cycles"]==result["pending"]==1
try: audit.verify_saved_paths([dict(cycle,evidence="component")],cycle_code,emit_prelink)
except ValueError: pass
else: raise AssertionError("circular ABI witness")
print("PASS: relocated compact ADR anchor, shifted index, saved live-in and circular BLR rejection")

wrapper=struct.pack("<4I",0xa9bf7bfd,0x910003fd,0x90000000,0x94000001)
assert audit.frame_first_call(wrapper,0x1000,0,[],emit_prelink)==0x1010
assert audit.frame_first_call(wrapper,0x1000,0,[(0x1004,0x1008)],emit_prelink) is None
for bad in (0x14000002,0xd63f0100,0xd65f03c0,0xd4200000):
    assert audit.frame_first_call(wrapper[:4]+struct.pack("<I",bad)+wrapper[8:],0x1000,0,[],emit_prelink) is None
print("PASS: frame call trace rejects alternate transfers, traps and inline data")

sv=dict(call=4,slot_offset=40,base_register=0,crossed_calls=1,receiver_x0_verified=True,base_operations=[],x1_candidate=16,cast_class="Test")
path=dict(operations=[("load",40),("load",0)],base_register=0,edges=[(8,19,"bl")],stop="direct_result_x0")
transfer=dict(pc=4,source="callee_saved_path",saved_path=path,candidate_target=None)
def classify(site,table={16:(4096,{40:(80,88)})}):
    return audit.classify_saved_objects(dict(c21y_indirect_sites=[transfer],c21y_object_sites=[site],
        c21y_class_names={"16":"Test"},c21y_saved_audit=dict(vtable_paths=1)),table)
assert classify(sv.copy())["cast_pairs"]==1 and transfer["candidate_target"] is None
assert classify(dict(sv,receiver_path_dependent=True))["ambiguous_receiver"]==1
assert classify(dict(sv,cast_class="Other"))["no_table"]==1
assert classify(sv.copy(),{16:(4096,{})})["outside_verified_prefix"]==1
try: classify(dict(sv,slot_offset=48))
except ValueError: pass
else: raise AssertionError("wrong slot accepted")
print("PASS: paired vtable hints, receiver ambiguity, class identity, prefix and stale slot veto")

assert compact_case(guard_op=0x7a410902)["bounded_switch_sites"]==1
for bad in (0x7a410900,0x7a410906,0x7a410922,0x7a410102):
    assert compact_case(guard_op=bad)["indirect_branches_pending"]==1,hex(bad)
assert compact_case(guard_op=0x7a410902,entry_op=0xd503201f)["indirect_branches_pending"]==1
print("PASS: CCMP requires forced default on false condition and a zero-extended index")

# Minimal paired tables with independently addressed old and new method bodies.
def fixture_table(bad=False, stale=False, writable=False):
    images=[]
    rows=[]
    for offset in (0,0x4000):
        raw=bytearray(0x3000)
        struct.pack_into("<Q",raw,16+56,0x2000+offset)
        for i in range(8):
            address=0x2100+offset+16*i
            struct.pack_into("<Q",raw,0x100+8*i,address)
            if not offset:
                rows.append(dict(kind="component",target=address,new_target=address+0x4000,
                    site=0x100+8*i,new_site=0x4100+8*i,module="m"))
        struct.pack_into("<III",raw,0x2170,0x90000000,0x91080000,0xd65f03c0)
        if offset and bad: raw[0x100]=1
        if offset and stale: raw[0x2174]=1
        images.append(bytes(raw))
    old,new=images
    mock=SimpleNamespace(macho=lambda d:dict(segments=[
        dict(va=0 if d is old else 0x4000,size=4096,filesize=4096,initprot=3 if writable else 1),
        dict(va=0x2000 if d is old else 0x6000,size=4096,filesize=4096,initprot=5)]),
        exports=lambda d,m:{m["segments"][0]["va"]:["__ZTV8OSObject"],
                            m["segments"][1]["va"]:["__ZNK8OSObject12getMetaClassEv"]},
        backed_offset=lambda segments,va,size,length:va-segments[0]["va"])
    return audit.paired_component_tables(new,old,dict(slide=0x4000,bindings=rows,
            c21y_class_names={"25088":"Fixture"}),mock,emit_prelink)
assert fixture_table()[0x6200][1][56]==(0x2170,0x6170)
assert not fixture_table(writable=True) and not fixture_table(stale=True)
try: fixture_table(bad=True)
except ValueError: pass
else: raise AssertionError("corrupted paired slot accepted")
print("PASS: paired component tables, relocated getter, corrupt slot and writable table rejection")

def dispatch_test(parents,slots):
    site=dict(call=4,slot_offset=8,component_dispatch_hint=dict(metaclass=16,target=4096))
    data=dict(c21y_class_names={"16":"Parent","24":"Child","32":"Other"},
              c21y_object_sites=[site],c21y_parent_candidates=parents)
    result=audit.dispatch_alternatives(data,{24:(0,slots)}, {})
    assert "candidate_target" not in site
    return result
assert dispatch_test({"24":[16]},{8:(40,4096)})["known_slots_agree"]==1
assert dispatch_test({"24":[16]},{8:(40,4100)})["possible_override"]==1
assert dispatch_test({"24":[16]}, {})["missing_subclass_slot"]==1
assert dispatch_test({"24":[16,32]}, {})["no_descendant_evidence"]==1
try: dispatch_test({"24":[16],"16":[24]}, {})
except ValueError: pass
else: raise AssertionError("cycle accepted")
print("PASS: candidate review detects overrides, cycles, missing slots and ambiguous parent")

def half_loop_case(middle=0xd503201f,back=0x17fffff9,stock=b'\x00\x00\x01\x00',entry=0xb0000013):
    # x19 is established before the loop and preserved on the back edge.
    ops=(entry,0x91000273,middle,0xf100051f,0x540000c8,0x10000089,
         0x78687a6a,0x8b0a0929,0xd61f0120,back,0xd65f03c0)
    raw=struct.pack("<11I",*ops)
    data=raw+b'\x00\x00\x01\x00'
    code[0].update(filesize=len(raw),size=len(raw))
    table=dict(name="__DATA_CONST",va=0x2000,filesize=4,size=4,initprot=1)
    mock=SimpleNamespace(macho=lambda image,at=0:{"segments":code+[table] if at or image is data else source+[table]},
        backed_offset=lambda segments,va,size,length:len(raw) if va==0x2000 else (va if va<32 else 0),
        unserialize_xml=lambda data:{"_PrelinkInfoDictionary":[entry_record]})
    return audit.audit_call_boundaries(data,bytes(len(raw))+stock,report,mock,emit_prelink)

assert half_loop_case()["loop_switches"]==1
assert half_loop_case(stock=bytes([0,0,1,1]))["indirect_branches_pending"]==1
assert half_loop_case(back=0x17fffffd)["indirect_branches_pending"]==1
try: q(dict(r,c21y_dispatch_review=dict(reviewed=1)),a,slots,4,1)
except ValueError: pass
else: raise AssertionError("omitted receiver review accepted")
print("PASS: paired loop halfwords, high-byte mismatch, bypass and missing receiver review")

relocated_switch=switch[:5]+(0x10000029,)+switch[6:-2]+(12,16)
assert run(relocated_switch)["bounded_switch_sites"]==1
assert run(relocated_switch[:-1]+(2000,))["indirect_branches_pending"]==1
# Branching to a full-width compare is safe. Branches bypassing it are not.
for jump in (0x14000001,0x14000002,0x14000003):
    outcome=run((jump,0xf100051f)+switch[2:])
    assert outcome["bounded_switch_sites"]==int(jump==0x14000001),outcome
assert run((0x14000001,0x7100051f)+switch[2:])["indirect_branches_pending"]==1
print("PASS: signed table anchors, full-width guard entry and bypass rejection")

def branching_saved(words):
    raw = struct.pack("<%dI" % (2+len(words)), 0x94000002, 0xd63f0100, *words)
    rec = dict(module="test", pc=0x1004, op="blr", source="callee_saved_path",
               saved_path=dict(edges=[(0x1000,19,"bl")], stop="return_boundary", operations=[]))
    return audit.verify_saved_paths([rec], [("test",0x1000,raw,[])], emit_prelink).get("leaf_preserved",0)

for branch in (0xb4000040,0x54000040,0x36000040):
    assert branching_saved([branch,ret,0xf9400001,ret])
    assert not branching_saved([branch,ret,0xf9400013,ret])
    assert not branching_saved([branch,0x94000001,ret])
assert not branching_saved([0x14000000])
assert not branching_saved([0x14000010])
assert not branching_saved([0xf8408c00,ret])
assert leaf([0x8b010000,0xca010000,ret])
assert not leaf([0x0b018000,ret])
assert not leaf([0x8bc10000,ret])
assert not leaf([0xf9400000,ret])
print("PASS: all leaf paths, register writes, writeback, cycles and reserved shifts")
assert branching_saved([0xb0ff9c28,0x91346d08,0xb0ff9c49,0x910bf529,0x7100001f,0x9a880128,ret])
for op in (0xb0ff9c33, 0x9a880133, 0x9a880928, 0x5100001f, 0x9a880132):
    assert not branching_saved([op,ret])
assert not leaf([0xb0ff9c28,ret])
print("PASS: saved register proof for address selection kept separate from relocation")

def saved_indirect(kind, body, leaves=()):
    raw = struct.pack("<4I", 0xd63f0100, 0xd63f0100, body, ret)
    link = dict(module="test", pc=0x1000, op="blr", reg=8, evidence=kind,
                source="computed", candidate_target=0x1008)
    rec = dict(module="test", pc=0x1004, op="blr", source="callee_saved_path",
               saved_path=dict(edges=[(0x1000,19,"blr")], stop="return_boundary", operations=[]))
    return audit.verify_saved_paths([link,rec], [("test",0x1000,raw,[])], emit_prelink,leaves)

assert saved_indirect("component",ret)["paired_blr_preserved"] == 1
assert saved_indirect("component",0x52800013)["pending"] == 1
assert saved_indirect("fallthrough",ret)["pending"] == 1
assert saved_indirect("identical_leaf",ret)["pending"] == 1
assert saved_indirect("identical_leaf",ret,{0x1008})["paired_blr_preserved"] == 1
print("PASS: indirect register crossings require immutable target evidence")
