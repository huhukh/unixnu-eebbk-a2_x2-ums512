#pragma once
#include "C21YUI.hpp"

namespace C21YUI {
// The provider must pin two distinct non-secure linear mappings for the entire
// lifetime of the display. DMA addresses come from the provider, never from DTS.
struct Scanout {
    Buffer cpu;
    uint64_t dma;
};
struct DisplayOwner {
    void *context;
    Scanout page[2];
    unsigned front;
    bool (*syncForDevice)(void *, const Scanout &, size_t);
    // Submit for the requested sequence and wait for the actual latch.
    // An indeterminate result requires reacquiring display ownership.
    bool (*latch)(void *, uint32_t address, uint32_t pitchPixels, Format, uint64_t);
    bool (*readSPI)(void *, const uint8_t *, size_t, uint8_t *, size_t);
    bool (*deliver)(void *, const TouchFrame *);
    bool acquired, fault;
};
bool configureSkyworth(State &, DisplayOwner &, uint32_t sourceWidth, uint32_t sourceHeight);
} // namespace C21YUI
