// SPDX-License-Identifier: GPL-2.0-only
#include "C21YUI.hpp"
#include "Skyworth.hpp"
#include "MaliG52.hpp"
#include "HimaxReport.hpp"
#include "HimaxSPI.hpp"

namespace C21YUI {
static_assert(C21YDpu::skyworthMode.activeWidth == PanelWidth &&
              C21YDpu::skyworthMode.activeHeight == PanelHeight, "panel mode mismatch");

static bool valid(const void *ptr, size_t bytes, size_t pitch,
                  uint32_t width, uint32_t height, Format format)
{
    return ptr && !(reinterpret_cast<uintptr_t>(ptr) & 3) && !(pitch & 3) &&
        width && width <= 4096 && height && height <= 4096 &&
        pitch >= size_t(width) * 4 && bytes / pitch >= height &&
        bytes <= UINTPTR_MAX - reinterpret_cast<uintptr_t>(ptr) &&
        (format == Format::BGRA8888 || format == Format::RGBA8888);
}

bool configure(State &s, const Providers &io, uint32_t width, uint32_t height)
{
    if (s.configured || !io.acquire || !io.commit || !io.release ||
        !width || !height || width > 4096 || height > 4096 ||
        (!!io.spiRead != !!io.submitContacts)) return false;
    // Logical dimensions come from the producer, never from the donor model ID.
    uint32_t w = PanelWidth, h = PanelHeight;
    if (width * PanelHeight > height * PanelWidth)
        h = height * PanelWidth / width;
    else
        w = width * PanelHeight / height;
    if (!w || !h) return false;
    s.io = io;
    s.view = View{(PanelWidth-w)/2, (PanelHeight-h)/2, w, h, width, height};
    s.configured = true;
    return true;
}

static uint32_t sample(uint32_t pos, uint32_t extent, uint32_t logical)
{
    return ((pos * 2 + 1) * logical) / (extent * 2);
}

bool present(State &s, const Surface &src, uint64_t vsync)
{
    const View &v = s.view;
    if (!s.configured || (s.displayed && vsync <= s.lastVsync) ||
        src.width != v.logicalWidth || src.height != v.logicalHeight ||
        !valid(src.pixels, src.bytes, src.pitchBytes, src.width, src.height, src.format))
        return false;
    Buffer dst{};
    if (!s.io.acquire(s.io.context, &dst)) return false;
    const uintptr_t a = reinterpret_cast<uintptr_t>(src.pixels);
    const uintptr_t b = reinterpret_cast<uintptr_t>(dst.pixels);
    if (!valid(dst.pixels, dst.bytes, dst.pitchBytes, PanelWidth, PanelHeight, dst.format) ||
        (a < b + dst.bytes && b < a + src.bytes)) {
        s.io.release(s.io.context, &dst);
        return false;
    }
    // Stable, opaque composited frame. No alpha blending or GPU ownership here.
    for (uint32_t y = 0; y < PanelHeight; ++y) {
        uint32_t *row = dst.pixels + size_t(y) * (dst.pitchBytes / 4);
        if (y < v.y || y >= v.y + v.height) {
            for (uint32_t x = 0; x < PanelWidth; ++x) row[x] = 0xff000000;
            continue;
        }
        const uint32_t *in = src.pixels + size_t(sample(y-v.y,v.height,src.height)) * (src.pitchBytes/4);
        for (uint32_t x = 0; x < v.x; ++x) row[x] = 0xff000000;
        for (uint32_t x = 0; x < v.width; ++x) {
            uint32_t color = in[sample(x,v.width,src.width)];
            if (src.format != dst.format)
                color = (color & 0x0000ff00u) | ((color & 255u) << 16) | ((color >> 16) & 255u);
            row[x+v.x] = color | 0xff000000u;
        }
        for (uint32_t x = v.x+v.width; x < PanelWidth; ++x) row[x] = 0xff000000;
    }
    if (!s.io.commit(s.io.context, &dst, vsync)) {
        s.io.release(s.io.context, &dst);
        return false;
    }
    s.lastVsync = vsync;
    s.displayed = true;
    return true;
}

static bool contacts(State &s, const C21YHimax::Report &report, uint64_t timestamp, bool cancel)
{
    const View &v = s.view;
    TouchFrame frame{};
    frame.timestamp = timestamp;
    uint16_t live = 0, ignored = 0;
    for (unsigned i = 0; i < Slots; ++i) {
        const uint16_t bit = uint16_t(1u << i);
        const auto &point = report.contacts[i];
        const bool was = (s.live & bit) != 0;
        // A finger starting outside the viewport must lift before re-entry.
        if (point.active && ((s.ignored & bit) || point.x < v.x || point.x >= v.x+v.width ||
                             point.y < v.y || point.y >= v.y+v.height)) ignored |= bit;
        if (point.active && !(ignored & bit)) {
            live |= bit;
            frame.fingers[frame.count++] = Finger{i, sample(point.x-v.x,v.width,v.logicalWidth),
                sample(point.y-v.y,v.height,v.logicalHeight), point.width, was ? Phase::Move : Phase::Begin};
        } else if (was) {
            Finger end = s.previous[i];
            end.phase = (cancel || point.active) ? Phase::Cancel : Phase::End;
            frame.fingers[frame.count++] = end;
        }
    }
    if (frame.count && (!s.io.submitContacts || !s.io.submitContacts(s.io.context, &frame))) return false;
    for (unsigned i = 0; i < frame.count; ++i)
        s.previous[frame.fingers[i].slot] = frame.fingers[i];
    s.live = live;
    s.ignored = ignored;
    s.lastTouch = timestamp;
    return true;
}

bool cancelTouches(State &s, uint64_t timestamp)
{
    if (!s.configured || timestamp < s.lastTouch) return false;
    return contacts(s, C21YHimax::Report{}, timestamp, true);
}

bool receiveHimax(State &s, uint64_t timestamp)
{
    static_assert(Slots == C21YHimax::kSlots, "Himax slot count");
    if (!s.displayed || !s.io.spiRead || timestamp <= s.lastTouch) return false;
    uint8_t packet[C21YHimax::kReportBytes] = {};
    C21YHimax::Report report{};
    if (!C21YHimax::readRegister(s.io.spiRead, s.io.context, 0x30, packet, sizeof(packet)) ||
        !C21YHimax::decode(packet, sizeof(packet), report)) {
        cancelTouches(s, timestamp);
        return false;
    }
    return contacts(s, report, timestamp, false);
}

bool detach(State &s, uint64_t timestamp)
{
    if (!s.configured || (s.live && !cancelTouches(s,timestamp))) return false;
    s = State{};
    return true;
}
} // namespace C21YUI

#include "SkyworthBuffers.hpp"
namespace C21YUI {
static bool acquirePage(void *ptr, Buffer *out)
{
    auto &d = *static_cast<DisplayOwner *>(ptr);
    if (d.acquired || d.fault || d.front > 1) return false;
    *out = d.page[1-d.front].cpu;
    d.acquired = true;
    return true;
}
static void releasePage(void *ptr, const Buffer *)
{
    static_cast<DisplayOwner *>(ptr)->acquired = false;
}
static bool commitPage(void *ptr, const Buffer *buffer, uint64_t seq)
{
    auto &d = *static_cast<DisplayOwner *>(ptr);
    if (!d.acquired || d.fault || d.front > 1) return false;
    const Scanout &next = d.page[1-d.front];
    if (buffer->pixels != next.cpu.pixels ||
        !d.syncForDevice(d.context, next, next.cpu.pitchBytes * PanelHeight)) return false;
    if (!d.latch(d.context, uint32_t(next.dma), uint32_t(next.cpu.pitchBytes / 4),
                 next.cpu.format, seq)) {
        d.fault = true;
        return false;
    }
    d.front = 1-d.front;
    d.acquired = false;
    return true;
}
bool configureSkyworth(State &s, DisplayOwner &d, uint32_t width, uint32_t height)
{
    if (d.fault || d.acquired || d.front > 1 || !d.syncForDevice || !d.latch ||
        (!!d.readSPI != !!d.deliver)) return false;
    for (const auto &page : d.page) {
        const Buffer &buf = page.cpu;
        if (!valid(buf.pixels,buf.bytes,buf.pitchBytes,PanelWidth,PanelHeight,buf.format) ||
            !page.dma || (page.dma & 15u) || page.dma > 0xffffffffULL ||
            buf.pitchBytes / 4 > 0x7fffu ||
            buf.bytes > 0x100000000ULL - page.dma) return false;
    }
    const auto &a = d.page[0];
    const auto &b = d.page[1];
    const auto av = reinterpret_cast<uintptr_t>(a.cpu.pixels);
    const auto bv = reinterpret_cast<uintptr_t>(b.cpu.pixels);
    if ((a.dma < b.dma + b.cpu.bytes && b.dma < a.dma + a.cpu.bytes) ||
        (av < bv + b.cpu.bytes && bv < av + a.cpu.bytes)) return false;
    Providers ops{&d, acquirePage, commitPage, releasePage, nullptr, nullptr};
    if (d.readSPI) {
        ops.spiRead = [](void *ctx, const uint8_t *cmd, size_t n, uint8_t *rx, size_t bytes) {
            auto &owner = *static_cast<DisplayOwner *>(ctx);
            return owner.readSPI(owner.context,cmd,n,rx,bytes);
        };
        ops.submitContacts = [](void *ctx, const TouchFrame *frame) {
            auto &owner = *static_cast<DisplayOwner *>(ctx);
            return owner.deliver(owner.context,frame);
        };
    }
    return configure(s,ops,width,height);
}
} // namespace C21YUI
#include "Digitizer.inc"
#include "Hardware.inc"
#include "XnuBridge.inc"
#include "C21YUIService.inc"
#include "G52ScanoutVM.inc"
#include "BoardSession.inc"
#include "C21YPlatform.inc"
#include "NativeC21YDisplay.inc"
