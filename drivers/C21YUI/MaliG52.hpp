#pragma once
#include "C21YUI.hpp"

namespace C21YUI {
// Bifrost ID and feature registers. No queue submission, GPU writes or
// Metal registration. CPU presentation is independent of this inventory.
bool describeG52(const GPUProvider &p, GPUInfo &result)
{
    result = GPUInfo{};
    if (p.base != 0x60000000ULL || p.bytes != 0x100000 ||
        !p.retainActive || !p.release || !p.read32 || !p.retainActive(p.context))
        return false;
    GPUInfo info{};
    auto bitmap=[&](uint32_t reg,uint64_t &mask) {
        uint32_t lo=0,hi=0;
        if (!p.read32(p.context,reg,&lo) || !p.read32(p.context,reg+4,&hi)) return false;
        mask=(uint64_t(hi)<<32)|lo;
        return true;
    };
    const bool ok = p.read32(p.context, 0, &info.id) &&
        ((info.id >> 16) & 0xf00fu) == 0x7002u &&
        p.read32(p.context, 0x018, &info.addressSpaces) &&
        p.read32(p.context, 0x01c, &info.jobSlots) &&
        p.read32(p.context, 0x014, &info.mmu) &&
        p.read32(p.context, 0x0a0, &info.threadLimit) &&
        p.read32(p.context, 0x0a4, &info.workgroupLimit) &&
        bitmap(0x100,info.shaderMask) && bitmap(0x110,info.tilerMask) &&
        bitmap(0x120,info.l2Mask);
    p.release(p.context);
    if (!ok || !info.shaderMask || !info.addressSpaces || !info.jobSlots) return false;
    result = info;
    return true;
}
} // namespace C21YUI
