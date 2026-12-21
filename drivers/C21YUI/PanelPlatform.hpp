// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include <stddef.h>
#include <stdint.h>
namespace C21YDpu {
struct R4p0Mode {
    uint32_t panelSize, dpiHorizontal, dpiVertical;
};
}
namespace C21YDisplay {
enum class Signal { Supply, PositiveBias, NegativeBias, Reset, Backlight };
struct Platform {
    void *context;
    bool (*set)(void *, Signal, bool);
    void (*delay)(void *, unsigned);
    bool (*setBiasMillivolts)(void *, unsigned);
    bool (*prepareLink)(void *, unsigned lanes, unsigned bitClockKbps, unsigned escapeClockKHz);
    bool (*genericWrite)(void *, const uint8_t *, size_t);
    bool (*startVideo)(void *, const C21YDpu::R4p0Mode &);
    void (*stopVideoAndLink)(void *);
};
}
