// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#if defined(KERNEL)
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOService.h>
#include "Hardware.hpp"

namespace C21YUI {
// Kernel-private handoff. The display owner holds clock, exclusive register,
// DMA and IRQ leases. No physical address is accepted from user space.
struct Handoff {
    IOMemoryMap *dpu, *spi, *page[2];
    uint64_t dma[2];
    uint32_t sourceWidth, sourceHeight, pitchBytes, spiSourceHz;
    Format output;
    void *owner;
    bool (*arm)(void *,uint64_t,uint64_t *);
    bool (*wait)(void *,uint64_t,unsigned);
    bool (*flush)(void *,const Scanout &,size_t);
    bool (*enqueueReport)(void *,uint64_t,const uint8_t *,size_t);
    void *inputOwner;
    void *updateOwner;
};

class Bridge {
    Board board_{};
    IOMemoryMap *maps_[4] = {};
    bool online_ = false;
public:
    Bridge() = default;
    Bridge(const Bridge &) = delete;
    Bridge &operator=(const Bridge &) = delete;
    // All operations are synchronous and serialized by the owner.
    // Close after disabling input IRQ, before releasing the provider.
    bool open(const Handoff &);
    bool swap(IOMemoryMap &surface, size_t offset, size_t pitch, Format, uint64_t sequence, bool direct);
    IOMemoryMap *backPage(uint64_t sequence) const;
    bool input(uint64_t time);
    bool inputAvailable() const { return online_ && maps_[1] && !board_.display.fault && !board_.spi.fault; }
    bool reportDescriptor(void *out, size_t capacity, size_t &length) const;
    bool feature(uint8_t reportID, uint8_t *out, size_t length) const;
    bool close(uint64_t time);
    void revoke();
};
} // namespace C21YUI
#endif
