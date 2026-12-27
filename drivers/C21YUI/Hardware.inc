// SPDX-License-Identifier: GPL-2.0-only
// Single translation unit for the device-owned build-arm-driver recipe.
#include "Hardware.hpp"

namespace C21YUI {
static bool ready(const Region &r, uint64_t base)
{
    return r.physical == base && r.length >= 0x1000 && r.read && r.write;
}

// Adopt exactly one active, full-screen, uncompressed RGB layer. Never
// reconfigure clocks, take a secure plane, or replace an unknown front buffer.
static bool ownsLayer(const Region &r, uint32_t expectedFront, uint32_t pitch, Format format)
{
    auto rd = [&](uint32_t reg) { return r.read(r.context,reg); };
    const uint32_t size = (PanelHeight << 16) | PanelWidth;
    const uint32_t ctrl = rd(0x004);
    // Memory BGRA maps to little-endian DRM ARGB8888. R/B swap for RGBA.
    const uint32_t layer = 0x35u | (format == Format::RGBA8888 ? 1u << 10 : 0u);
    if ((ctrl & 7u) != 1u || rd(0x014) || rd(0x020) != size || rd(0x024) != size ||
        rd(0x030) != expectedFront || rd(0x040) != layer || rd(0x044) != size ||
        rd(0x048) != pitch || rd(0x04c) || rd(0x050) != 255 || rd(0x05c) ||
        (rd(0x1b4) & 1u)) return false;
    for (unsigned i=1; i<8; ++i)
        if (rd(0x040 + i*0x30) & 1u) return false;
    return true;
}

bool latchDpu(Dpu &d, uint32_t expectedFront, uint32_t address,
              uint32_t pitch, Format format, uint64_t vsync)
{
    const Region &r = d.io;
    if (!ready(r,0x20300000) || !d.arm || !d.wait || !expectedFront || !address ||
        expectedFront == address || ((address | expectedFront) & 15u) ||
        pitch < PanelWidth || pitch > 0x7fff ||
        (format != Format::BGRA8888 && format != Format::RGBA8888)) return false;
    if (!ownsLayer(r,expectedFront,pitch,format)) return false;
    const uint32_t ctrl = r.read(r.context,0x004);
    uint64_t ticket = 0;
    if (!d.arm(d.irq,vsync,&ticket)) return false;
    r.write(r.context,0x030,address);
    r.write(r.context,0x004,ctrl | 4u);
    return d.wait(d.irq,ticket,50000) && r.read(r.context,0x030) == address &&
           !(r.read(r.context,0x004) & 4u) && !r.read(r.context,0x014);
}

static bool pollSpi(const Region &r, uint32_t offset, bool high)
{
    for (unsigned i=0; i<2000; ++i) {
        if (bool(r.read(r.context,offset) & 0x100u) == high) return true;
        r.delayUS(1);
    }
    return false;
}

// SC9860 SPI2, shared by the boot transport and normal event reader.
// Private to this unit. The two clients never run concurrently.
static bool himaxSpiExchange(Spi2 &spi, const uint8_t *cmd, size_t n, uint8_t *rx, size_t bytes)
{
    const Region &r = spi.io;
    if (spi.fault || !ready(r,0x70a00000) || !r.fifoRead || !r.fifoWrite ||
        !r.delayUS || !spi.sourceHz || !cmd || n<2 || n>134 || bytes>128 ||
        (bytes && (!rx || n!=3 || cmd[0]!=0xf3 || cmd[2])) ||
        (!bytes && cmd[0]!=0xf2)) return false;
    auto rd = [&](uint32_t reg) { return r.read(r.context,reg); };
    auto wr = [&](uint32_t reg,uint32_t v) { r.write(r.context,reg,v); };
    const uint32_t cs = rd(8), mode = rd(12);
    if ((cs & 0xf00) != 0xf00 || (mode & 0x3000) || (rd(0x10) & 0x40) ||
        rd(0x20) || (rd(0x34) & 0x100) || (rd(0x4c) & 0x38)) return false;
    const uint32_t divider = rd(4), gap = rd(0x1c);
    const uint32_t lenHi = rd(0x54), lenLo = rd(0x58);
    // 8 bits, CPOL=1, CPHA=1. CS0 spans command and all receive clocks.
    const uint32_t ctl = (cs & ~0x7fu) | 0x2000u | (8u<<2) | 1u;
    wr(4,(spi.sourceHz-1u)/19200000u);
    wr(0x1c,1);
    wr(8,ctl);
    wr(0x48,1); wr(0x48,0);
    wr(12, mode | 0x3000u);
    wr(8,ctl & ~0x100u);
    size_t sent = 0;
    while (sent < n+bytes) {
        const size_t count = n+bytes-sent > 32 ? 32 : n+bytes-sent;
        wr(0x24,0x300);
        wr(0x54,lenHi & ~15u); wr(0x58,uint32_t(count));
        for (size_t i=0; i<count; ++i)
            r.fifoWrite(r.context,sent+i<n ? cmd[sent+i] : 0);
        if (!pollSpi(r,0x28,true) || !pollSpi(r,0x34,false)) {
            spi.fault = true;
            break;
        }
        for (size_t i=0; i<count; ++i) {
            const uint8_t b = r.fifoRead(r.context);
            if (sent+i>=n) rx[sent+i-n] = b;
        }
        sent += count;
    }
    wr(8,ctl); wr(12,mode); wr(0x24,0x300);
    if (spi.fault) {
        // Quarantine the controller until its owner resets it. Do not change
        // the clock divider while the shifter may still be busy.
        return false;
    }
    wr(0x54,lenHi); wr(0x58,lenLo); wr(0x1c,gap); wr(4,divider); wr(8,cs);
    return true;
}

bool readHimaxEvent(Spi2 &spi,const uint8_t *cmd,size_t n,uint8_t *rx,size_t bytes)
{
    if (!cmd || n!=3 || cmd[0]!=0xf3 || cmd[1]!=0x30 || cmd[2] ||
        !rx || bytes!=C21YHimax::kReportBytes) return false;
    // HX83102D event stack requires AHB burst off across the read.
    const uint8_t disable[] = {0xf2,0x11,0};
    const uint8_t enable[] = {0xf2,0x11,1};
    if (!himaxSpiExchange(spi,disable,sizeof(disable),nullptr,0)) return false;
    const bool received=himaxSpiExchange(spi,cmd,n,rx,bytes);
    const bool restored=himaxSpiExchange(spi,enable,sizeof(enable),nullptr,0);
    return received && restored;
}

bool attachBoard(Board &b, uint32_t width, uint32_t height, bool enableTouch)
{
    DisplayOwner &d = b.display;
    if (b.ui.configured || d.fault || d.acquired || !b.flush ||
        !ready(b.dpu.io,0x20300000) || !b.dpu.arm || !b.dpu.wait ||
        d.page[0].cpu.pitchBytes != d.page[1].cpu.pitchBytes ||
        d.page[0].cpu.format != d.page[1].cpu.format) return false;
    if (enableTouch && (b.spi.fault || !ready(b.spi.io,0x70a00000) ||
        !b.spi.sourceHz || !b.spi.io.fifoRead || !b.spi.io.fifoWrite || !b.spi.io.delayUS ||
        !b.hid.enqueueReport || !describeDigitizer(b.hid,width,height))) return false;
    d.context = &b;
    d.syncForDevice = [](void *ctx,const Scanout &p,size_t size) {
        auto &board = *static_cast<Board *>(ctx);
        return board.flush(board.cache,p,size);
    };
    d.latch = [](void *ctx,uint32_t addr,uint32_t pitch,Format fmt,uint64_t seq) {
        auto &board = *static_cast<Board *>(ctx);
        const auto &display = board.display;
        return latchDpu(board.dpu,uint32_t(display.page[display.front].dma),addr,pitch,fmt,seq);
    };
    d.readSPI = nullptr;
    d.deliver = nullptr;
    if (enableTouch) {
        d.readSPI = [](void *ctx,const uint8_t *cmd,size_t n,uint8_t *data,size_t size) {
            return readHimaxEvent(static_cast<Board *>(ctx)->spi,cmd,n,data,size);
        };
        d.deliver = [](void *ctx,const TouchFrame *frame) {
            return emitDigitizer(static_cast<Board *>(ctx)->hid,*frame);
        };
    }
    return configureSkyworth(b.ui,d,width,height);
}
} // namespace C21YUI
