// SPDX-License-Identifier: GPL-2.0-only
#include "Hardware.hpp"

namespace C21YUI {
// Parallel touchscreen report. Report ID 1: count followed by ten fixed
// records (tip/range, contact ID, X and Y). Feature ID 2: contact maximum.
bool describeDigitizer(Digitizer &h, uint32_t width, uint32_t height)
{
    h.descriptorBytes = 0;
    if (width < 2 || height < 2 || width > 4096 || height > 4096) return false;
    h.maxX = uint16_t(width - 1);
    h.maxY = uint16_t(height - 1);
    auto append = [&](const uint8_t *bytes,size_t count) {
        if (count > sizeof(h.descriptor) - h.descriptorBytes) return false;
        for (size_t i=0;i<count;++i) h.descriptor[h.descriptorBytes++] = bytes[i];
        return true;
    };
    const uint8_t header[] = {
        0x05,0x0d,0x09,0x04,0xa1,1,0x85,1,
        0x09,0x54,0x15,0,0x25,Slots,0x75,8,0x95,1,0x81,2
    };
    const uint8_t finger[] = {
        0x05,0x0d,0x09,0x22,0xa1,2,
        0x09,0x42,0x09,0x32,0x25,1,0x75,1,0x95,2,0x81,2,
        0x95,6,0x81,3,
        0x09,0x51,0x25,Slots-1,0x75,8,0x95,1,0x81,2,
        0x05,1,0x75,16,
        0x09,0x30,0x26,uint8_t(h.maxX),uint8_t(h.maxX>>8),0x81,2,
        0x09,0x31,0x26,uint8_t(h.maxY),uint8_t(h.maxY>>8),0x81,2,
        0xc0
    };
    const uint8_t tail[] = {
        0x05,0x0d,0x85,2,0x09,0x55,0x25,Slots,0x75,8,0x95,1,0xb1,2,0xc0
    };
    static_assert(sizeof(header)+Slots*sizeof(finger)+sizeof(tail)<=sizeof(h.descriptor),
                  "digitizer descriptor storage");
    if (!append(header,sizeof(header))) return false;
    for (unsigned i=0;i<Slots;++i)
        if (!append(finger,sizeof(finger))) return false;
    return append(tail,sizeof(tail));
}

bool emitDigitizer(Digitizer &h, const TouchFrame &frame)
{
    if (!h.enqueueReport || !h.descriptorBytes || frame.count > Slots) return false;
    uint8_t bytes[InputBytes] = {1,uint8_t(frame.count)};
    unsigned seen = 0;
    for (unsigned i=0;i<frame.count;++i) {
        const Finger &f = frame.fingers[i];
        if (f.slot >= Slots || (seen & (1u<<f.slot)) || f.x>h.maxX || f.y>h.maxY)
            return false;
        seen |= 1u<<f.slot;
        uint8_t *p = bytes + 2 + ContactBytes*i;
        p[0] = (f.phase == Phase::Move || f.phase == Phase::Begin) ? 3 : 0;
        p[1] = uint8_t(f.slot);
        p[2] = uint8_t(f.x); p[3] = uint8_t(f.x>>8);
        p[4] = uint8_t(f.y); p[5] = uint8_t(f.y>>8);
    }
    return h.enqueueReport(h.context,frame.timestamp,bytes,sizeof(bytes));
}
} // namespace C21YUI
