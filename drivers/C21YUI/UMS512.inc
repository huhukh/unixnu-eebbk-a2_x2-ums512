// SPDX-License-Identifier: GPL-2.0-only
#if defined(KERNEL)
#include <kern/clock.h>
namespace C21YUI {
// For a board with exclusive ownership of UPDATE_DONE. Never mix this
// polled path with an interrupt handler consuming the same W1C bit.
bool BoardSession::installDpuPoll()
{
    auto &v=r_.video;
    if (!kernelMapping(v.dpu,4096) || v.dpu->getPhysicalAddress()!=0x20300000) return false;
    poll_=registers(*v.dpu);
    v.updateOwner=this;
    v.arm=[](void *ctx,uint64_t,uint64_t *ticket) {
        auto &b=*static_cast<BoardSession *>(ctx);
        auto &io=b.poll_;
        if (!ticket || b.waiting_ || (io.read(io.context,0x1e0)&0x10) ||
            (io.read(io.context,4)&4)) return false;
        io.write(io.context,0x1e4,0x10);
        if (io.read(io.context,0x1ec)&0x10) return false;
        *ticket=++b.ticket_;
        b.waiting_=true;
        return true;
    };
    v.wait=[](void *ctx,uint64_t ticket,unsigned timeout) {
        auto &b=*static_cast<BoardSession *>(ctx);
        auto &io=b.poll_;
        if (!b.waiting_ || ticket!=b.ticket_) return false;
        b.waiting_=false;
        uint64_t deadline=0;
        clock_interval_to_deadline(timeout,1000,&deadline);
        do {
            if (io.read(io.context,0x1ec)&0x10) {
                io.write(io.context,0x1e4,0x10);
                return !(io.read(io.context,0x1ec)&0x10);
            }
            IOSleep(1);
        } while (mach_absolute_time()<deadline);
        return false;
    };
    return true;
}

// Spreadtrum DSI controller, virtual channel zero, generic writes only.
// The owner selects command mode, LP clock and PHY before the packet stream.
static bool sendPanelPacket(IOMemoryMap &map,const uint8_t *bytes,size_t n)
{
    if (!bytes || !n || n>256) return false;
    const auto io=registers(map);
    const auto version=io.read(io.context,0);
    if (version!=0x100 && version!=0x200 && version!=0x300) return false;
    auto wait=[&](uint32_t mask,uint32_t expected) {
        for (unsigned i=0;i<2000;++i) {
            if ((io.read(io.context,0x98)&mask)==expected) return true;
            IODelay(5);
        }
        return false;
    };
    if (!wait(0x78,0x28)) return false;
    uint32_t header=0;
    if (n<=2) {
        header=(n==1?0x13u:0x23u) | (uint32_t(bytes[0])<<8);
        if (n==2) header|=uint32_t(bytes[1])<<16;
    } else {
        header=0x29u | (uint32_t(n)<<8);
        for (size_t i=0;i<n;i+=4) {
            uint32_t payload=0;
            for (size_t j=0;j<4 && i+j<n;++j) payload|=uint32_t(bytes[i+j])<<(8*j);
            if (!wait(0x10,0)) return false;
            io.write(io.context,0x70,payload);
        }
    }
    if (!wait(0x60,0x20)) return false;
    io.write(io.context,0x6c,header);
    return wait(0x78,0x28);
}

// GPIO bank lock is shared with the platform GPIO controller. No ownership
// of neighboring pins is assumed. Pinmux and rails must precede this call.
bool BoardSession::wirePanel()
{
    const auto &w=*r_.wiring;
    const auto &p=*r_.coldPanel;
    if (!kernelMapping(w.gpio,0x4ac) || w.gpio->getPhysicalAddress()!=0x32070000 ||
        !w.lock || !w.unlock || !w.biasWrite || !p.set ||
        (!r_.nativeDSI && (!p.prepareLink || !p.startVideo)) ||
        (!w.dsi && !p.genericWrite) || !p.stopVideoAndLink) return false;
    if (w.dsi && (!kernelMapping(w.dsi,4096) || w.dsi->getPhysicalAddress()!=0x20400000))
        return false;
    gpio_=registers(*w.gpio);
    panelOps_.context=this;
    panelOps_.set=[](void *ctx,C21YDisplay::Signal signal,bool high) {
        auto &b=*static_cast<BoardSession *>(ctx);
        const auto &ops=*b.r_.coldPanel;
        if (signal==C21YDisplay::Signal::Supply || signal==C21YDisplay::Signal::Backlight)
            return ops.set(ops.context,signal,high);
        C21YDisplay::SkyworthGPIO g{
            ctx,
            [](void *c,uint32_t off) {
                auto &io=static_cast<BoardSession *>(c)->gpio_;
                return io.read(io.context,off);
            },
            [](void *c,uint32_t off,uint32_t value) {
                auto &io=static_cast<BoardSession *>(c)->gpio_;
                io.write(io.context,off,value);
            },
            [](void *c) {
                const auto &w=*static_cast<BoardSession *>(c)->r_.wiring;
                return w.lock(w.context);
            },
            [](void *c,uintptr_t token) {
                const auto &w=*static_cast<BoardSession *>(c)->r_.wiring;
                w.unlock(w.context,token);
            }
        };
        return C21YDisplay::setSkyworthGPIO(g,signal,high);
    };
    panelOps_.delay=[](void *,unsigned ms){IOSleep(ms);};
    panelOps_.setBiasMillivolts=[](void *c,unsigned mv) {
        const auto &w=*static_cast<BoardSession *>(c)->r_.wiring;
        return C21YDisplay::programSM5109(w.biasWrite,w.context,mv);
    };
    panelOps_.prepareLink=[](void *c,unsigned lanes,unsigned bit,unsigned esc) {
        auto &b=*static_cast<BoardSession *>(c);
        const auto &o=*b.r_.coldPanel;
        if (lanes!=4 || bit!=590000 || esc!=20000) return false;
        if (b.r_.nativeDSI) {
            const auto &h=b.clockState_.host;
            return b.clockState_.owned && prepareSkyworthHost(h) && b.configurePHY() &&
                   field(h,0x68,0x010f7f00u,0x010f7f00u);
        }
        if (!o.prepareLink(o.context,lanes,bit,esc)) return false;
        return !b.r_.clocks || b.configurePHY();
    };
    panelOps_.genericWrite=[](void *c,const uint8_t *data,size_t n) {
        const auto &o=*static_cast<BoardSession *>(c)->r_.coldPanel;
        auto *map=static_cast<BoardSession *>(c)->r_.wiring->dsi;
        return map?sendPanelPacket(*map,data,n):o.genericWrite(o.context,data,n);
    };
    panelOps_.startVideo=[](void *c,const C21YDpu::R4p0Mode &mode) {
        const auto &o=*static_cast<BoardSession *>(c)->r_.coldPanel;
        auto &b=*static_cast<BoardSession *>(c);
        if (b.r_.nativeDSI) return startSkyworthVideo(b.clockState_.host,mode);
        return o.startVideo(o.context,mode);
    };
    panelOps_.stopVideoAndLink=[](void *c) {
        const auto &o=*static_cast<BoardSession *>(c)->r_.coldPanel;
        o.stopVideoAndLink(o.context); // owner stops DPU DMA before host shutdown
        auto &b=*static_cast<BoardSession *>(c);
        if (b.r_.nativeDSI && b.clockState_.owned) {
            const auto &h=b.clockState_.host;
            field(h,0x74,3,0);
            h.write(h.context,4,0);
        }
    };
    return true;
}
}
#endif
