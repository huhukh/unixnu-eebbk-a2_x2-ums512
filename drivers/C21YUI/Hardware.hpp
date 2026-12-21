// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "SkyworthBuffers.hpp"

namespace C21YUI {
// Supplied only after the power, clock and pin owners grant exclusive access.
// read/write are ordered device accesses, not cacheable RAM accesses.
struct Region {
    void *context;
    uint64_t physical, length;
    uint32_t (*read)(void *, uint32_t);
    void (*write)(void *, uint32_t, uint32_t);
    uint8_t (*fifoRead)(void *);
    void (*fifoWrite)(void *, uint8_t);
    void (*delayUS)(unsigned);
};
struct Spi2 {
    Region io;
    uint32_t sourceHz;
    bool fault;
};
bool readHimaxEvent(Spi2 &, const uint8_t *, size_t, uint8_t *, size_t);
struct Dpu {
    Region io;
    void *irq;
    // Arm clears stale UPDATE_DONE and returns a fresh interrupt ticket.
    bool (*arm)(void *, uint64_t seq, uint64_t *ticket);
    bool (*wait)(void *, uint64_t ticket, unsigned timeoutUS);
};
bool latchDpu(Dpu &, uint32_t expectedFront, uint32_t address,
              uint32_t pitchPixels, Format format, uint64_t vsync);

constexpr unsigned ContactBytes = 6;
constexpr unsigned InputBytes = 2 + Slots * ContactBytes;
struct Digitizer {
    uint8_t descriptor[640];
    size_t descriptorBytes;
    uint16_t maxX, maxY;
    void *context;
    // Enqueue a single, complete, timestamped HID input report synchronously.
    bool (*enqueueReport)(void *, uint64_t, const uint8_t *, size_t);
};
bool describeDigitizer(Digitizer &, uint32_t width, uint32_t height);
bool emitDigitizer(Digitizer &, const TouchFrame &);

struct Board {
    State ui;
    DisplayOwner display;
    Dpu dpu;
    Spi2 spi;
    Digitizer hid;
    void *cache;
    bool (*flush)(void *, const Scanout &, size_t);
};
// Board owns the mappings and both pinned buffers until shutdown succeeds.
bool attachBoard(Board &, uint32_t width, uint32_t height, bool enableTouch);
} // namespace C21YUI
