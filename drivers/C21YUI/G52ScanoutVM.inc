// SPDX-License-Identifier: GPL-2.0-only
#include "G52ScanoutVM.hpp"
#if defined(KERNEL)
namespace C21YUI {
void G52ScanoutVM::release()
{
    root_=0;
    if (tables_) {
        tables_->complete(kIODirectionOut);
        tables_->release();
        tables_=nullptr;
    }
    if (target_) {
        target_->complete(kIODirectionInOut);
        target_->release();
        target_=nullptr;
    }
}

bool G52ScanoutVM::prepare(const GPUInfo &gpu,IOMemoryMap &page,uint64_t dma,uint32_t pitch)
{
    constexpr uint64_t granule=4096;
    const unsigned va=gpu.mmu&255u,pa=(gpu.mmu>>8)&255u;
    if (tables_ || target_ || ((gpu.id>>16)&0xf00f)!=0x7002 ||
        !gpu.shaderMask || !gpu.addressSpaces || !gpu.jobSlots ||
        va<32 || va>48 || pa<32 || pa>40 ||
        pitch<PanelWidth*4 || pitch>4096 || (pitch&3)) return false;
    const uint64_t bytes=uint64_t(pitch)*PanelHeight;
    const uint64_t limit=1ULL<<pa;
    auto *mem=page.getMemoryDescriptor();
    if (!mem || !dma || ((bytes|dma)&(granule-1)) || dma>limit-bytes ||
        page.getLength()!=bytes || mem->getLength()!=bytes ||
        !kernelMapping(&page,bytes) || page.getPhysicalAddress()!=dma ||
        mem->prepare(kIODirectionInOut)!=kIOReturnSuccess) return false;
    target_=mem;
    mem->retain();
    auto fail=[&](){release();return false;};
    IOByteCount span=0;
    if (mem->getPhysicalSegment(0,&span,kIOMemoryMapperNone)!=dma || span<bytes)
        return fail();
    const uint64_t pages=bytes/granule;
    const uint64_t leafTables=(pages+511)/512;
    const uint64_t storage=(3+leafTables)*granule;
    auto *storageMD=IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task,
        kIODirectionOut|kIOMemoryPhysicallyContiguous|kIOMemoryMapperNone,
        storage,(limit-1)&~(granule-1));
    if (!storageMD) return fail();
    if (storageMD->prepare(kIODirectionOut)!=kIOReturnSuccess) {
        storageMD->release();
        return fail();
    }
    tables_=storageMD;
    auto *entries=static_cast<uint64_t *>(tables_->getBytesNoCopy());
    const uint64_t phys=tables_->getPhysicalSegment(0,&span,kIOMemoryMapperNone);
    if (!entries || !phys || (phys&(granule-1)) || span<storage || phys>limit-storage ||
        (phys<dma+bytes && dma<phys+storage)) return fail();
    for (size_t i=0;i<storage/8;++i) entries[i]=0;
    // Four levels, 9 bits per index. 64 MiB is 2 MiB aligned and the
    // entire render target stays under a single 1 GiB region.
    entries[0]=(phys+granule)|3;
    entries[512]=(phys+2*granule)|3;
    for (size_t i=0;i<leafTables;++i)
        entries[1024+(gpuAddress>>21)+i]=(phys+(3+i)*granule)|3;
    // Legacy Mali leaf type 1. RW, no execute, outer shareable.
    constexpr uint64_t flags=(3ULL<<53)|(2ULL<<8)|(3ULL<<6)|1;
    for (size_t i=0;i<pages;++i) entries[1536+i]=(dma+i*granule)|flags;
    if (tables_->performOperation(kIOMemoryIncoherentIOFlush,0,storage)!=kIOReturnSuccess)
        return fail();
    __asm__ volatile("dsb oshst" ::: "memory");
    root_=phys;
    return true;
}
}
#endif
