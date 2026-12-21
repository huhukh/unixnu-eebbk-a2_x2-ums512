// SPDX-License-Identifier: GPL-2.0-only
#include "XnuBridge.hpp"
#if defined(KERNEL)
#include <IOKit/IOLib.h>
#include <kern/task.h>


namespace C21YUI {
static bool kernelMapping(IOMemoryMap *map, size_t atLeast)
{
    return map && map->getAddressTask() == kernel_task &&
           map->getVirtualAddress() && !(map->getVirtualAddress() & 3u) &&
           map->getLength() >= atLeast;
}

static Region registers(IOMemoryMap &map)
{
    Region io{};
    io.context = reinterpret_cast<void *>(map.getVirtualAddress());
    io.physical = map.getPhysicalAddress();
    io.length = map.getLength();
    io.read = [](void *base, uint32_t offset) -> uint32_t {
        const uint32_t value = static_cast<volatile uint32_t *>(base)[offset/4];
        __asm__ volatile("dmb osh" ::: "memory");
        return value;
    };
    io.write = [](void *base,uint32_t offset,uint32_t value) {
        __asm__ volatile("dmb osh" ::: "memory");
        static_cast<volatile uint32_t *>(base)[offset/4] = value;
        __asm__ volatile("dmb osh" ::: "memory");
    };
    io.fifoRead = [](void *base) -> uint8_t {
        const uint8_t value = *static_cast<volatile uint8_t *>(base);
        __asm__ volatile("dmb osh" ::: "memory");
        return value;
    };
    io.fifoWrite = [](void *base,uint8_t byte) {
        __asm__ volatile("dmb osh" ::: "memory");
        *static_cast<volatile uint8_t *>(base) = byte;
    };
    io.delayUS = [](unsigned us) { IODelay(us); };
    return io;
}

bool Bridge::open(const Handoff &h)
{
    if (online_ || !kernelMapping(h.dpu,4096) || h.dpu->getPhysicalAddress()!=0x20300000 ||
        h.pitchBytes < PanelWidth*4 || h.pitchBytes > 0x7fff*4u || (h.pitchBytes & 3u) ||
        !h.owner || !h.arm || !h.wait || !h.flush || (!!h.spi != !!h.enqueueReport)) return false;
    if (h.spi && (!kernelMapping(h.spi,4096) || h.spi->getPhysicalAddress()!=0x70a00000 ||
                  !h.spiSourceHz)) return false;
    const size_t span = size_t(h.pitchBytes)*PanelHeight;
    for (unsigned i=0; i<2; ++i) {
        if (!kernelMapping(h.page[i],span) || !h.dma[i] || h.dma[i]>0xffffffffULL ||
            h.page[i]==h.dpu || h.page[i]==h.spi) return false;
    }
    board_ = Board{};
    auto &d = board_.display;
    auto &io = board_.dpu.io;
    io = registers(*h.dpu);
    // Stop here if the bootloader did not hand off the exact active layer.
    if (io.read(io.context,0x014) || (io.read(io.context,0x004)&7u)!=1u) return false;
    const uint32_t active = io.read(io.context,0x030);
    if (active != h.dma[0] && active != h.dma[1]) return false;
    d.front = active == h.dma[0] ? 0 : 1;
    for (unsigned i=0;i<2;++i) {
        d.page[i].dma = h.dma[i];
        d.page[i].cpu = Buffer{reinterpret_cast<uint32_t *>(h.page[i]->getVirtualAddress()),
                               span,h.pitchBytes,h.output};
    }
    board_.dpu.irq = h.updateOwner ? h.updateOwner : h.owner;
    board_.dpu.arm = h.arm;
    board_.dpu.wait = h.wait;
    board_.cache = h.owner;
    board_.flush = h.flush;
    if (h.spi) {
        board_.spi.io = registers(*h.spi);
        board_.spi.sourceHz = h.spiSourceHz;
        board_.hid.context = h.inputOwner ? h.inputOwner : h.owner;
        board_.hid.enqueueReport = h.enqueueReport;
    }
    if (!attachBoard(board_,h.sourceWidth,h.sourceHeight,h.spi!=nullptr)) return false;
    maps_[0]=h.dpu; maps_[1]=h.spi; maps_[2]=h.page[0]; maps_[3]=h.page[1];
    for (auto *map : maps_) if (map) map->retain();
    online_=true;
    return true;
}

IOMemoryMap *Bridge::backPage(uint64_t seq) const
{
    const auto &d=board_.display;
    if (!online_ || d.acquired || d.fault || d.front>1 || !board_.ui.configured ||
        (board_.ui.displayed && seq<=board_.ui.lastVsync)) return nullptr;
    const auto &front=d.page[d.front];
    if (!ownsLayer(board_.dpu.io,uint32_t(front.dma),front.cpu.pitchBytes/4,front.cpu.format))
        return nullptr;
    return maps_[2+1-d.front];
}

bool Bridge::swap(IOMemoryMap &map, size_t offset, size_t pitch, Format format, uint64_t seq, bool direct)
{
    if (!online_ || board_.display.fault || !kernelMapping(&map,1) ||
        (offset & 3u) || offset >= map.getLength()) return false;
    auto &d = board_.display;
    if (d.front>1 || !ownsLayer(board_.dpu.io,d.page[d.front].dma,
                                d.page[d.front].cpu.pitchBytes/4,d.page[d.front].cpu.format)) {
        board_.display.fault=true;
        cancelTouches(board_.ui,board_.ui.lastTouch);
        return false;
    }
    // Direct scanout is only legal for the exact retained back mapping.
    // The board pins both pages until DMA stops. The producer has already
    // waited for its fence and transferred cache ownership to the DPU.
    if (direct) {
        if (&map!=maps_[2+(1-d.front)]) return false;
        auto &s=board_.ui;
        const auto &next=d.page[1-d.front];
        if (offset || d.acquired || !s.configured || (s.displayed && seq<=s.lastVsync) ||
            format!=next.cpu.format || pitch!=next.cpu.pitchBytes) return false;
        if (!d.syncForDevice(d.context,next,size_t(next.cpu.pitchBytes)*PanelHeight)) {
            d.fault=true;
            cancelTouches(s,s.lastTouch);
            return false;
        }
        if (!d.latch(d.context,uint32_t(next.dma),uint32_t(pitch/4),format,seq)) {
            d.fault=true;
            cancelTouches(s,s.lastTouch);
            return false;
        }
        d.front=1-d.front;
        s.displayed=true;
        s.lastVsync=seq;
        return true;
    }
    for (auto *current : maps_)
        if (current && current->getMemoryDescriptor()==map.getMemoryDescriptor()) return false;
    const auto &v=board_.ui.view;
    if (pitch < size_t(v.logicalWidth)*4 ||
        (map.getLength()-offset)/pitch < v.logicalHeight) return false;
    map.retain();
    const Surface frame{reinterpret_cast<const uint32_t *>(map.getVirtualAddress()+offset),
                        pitch*v.logicalHeight,pitch,v.logicalWidth,v.logicalHeight,format};
    const bool ok=present(board_.ui,frame,seq);
    map.release();
    if (board_.display.fault) cancelTouches(board_.ui,board_.ui.lastTouch);
    return ok;
}

bool Bridge::input(uint64_t time)
{
    return online_ && maps_[1] && !board_.display.fault && receiveHimax(board_.ui,time);
}

bool Bridge::reportDescriptor(void *out, size_t capacity, size_t &length) const
{
    length=online_ && maps_[1] ? board_.hid.descriptorBytes : 0;
    if (!length || !out || capacity<length) return false;
    for (size_t i=0;i<length;++i) static_cast<uint8_t *>(out)[i]=board_.hid.descriptor[i];
    return true;
}

bool Bridge::feature(uint8_t reportID,uint8_t *out,size_t length) const
{
    if (!online_ || !maps_[1] || reportID!=2 || !out || length!=2) return false;
    out[0]=2;
    out[1]=Slots;
    return true;
}

bool Bridge::close(uint64_t time)
{
    if (!online_) return true;
    if (!detach(board_.ui,time)) return false;
    revoke();
    return true;
}

void Bridge::revoke()
{
    online_=false;
    for (auto *&map : maps_) {
        if (map) map->release();
        map=nullptr;
    }
    board_=Board{};
}
} // namespace C21YUI
#endif
