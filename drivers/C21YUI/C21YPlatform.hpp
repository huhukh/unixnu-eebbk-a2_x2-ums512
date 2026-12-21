// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#if defined(KERNEL)
#include "BoardSession.hpp"

namespace C21YUI {
// Provider-owned references. Platform maps each resource itself and drops
// the mappings in reverse order. DMA pages come from the display IOMMU owner.
struct DeviceRange {
    IOService *device;
    unsigned index;
};
struct PlatformDevices {
    DeviceRange dpu,spi,gpio,dsi,apAhb,apClk,pmu;
};

// Kernel only. start/stop run on the board provider's serialized lifecycle.
// The provider retains this object and drains incoming callbacks before stop.
// No user client, user pointer, or physical address argument is accepted.
class C21YPlatform {
    BoardSession session_{};
    Resources config_{};
    PanelWiring wiring_{};
    ClockMaps clocks_{};
    IOMemoryMap *maps_[7]{};
    unsigned mapped_=0;
    bool online_=false,receiving_=false;
    IOMemoryMap *reserved_=nullptr;
    uint64_t reservedSequence_=0;
    G52ScanoutVM gpuTarget_;
    IOService *nativeRoot_=nullptr,*nativeFB_=nullptr;
    void *sink_=nullptr;
    bool (*present_)(void *,IOSurface *,uint64_t)=nullptr;
    IOSurface *pending_=nullptr;
    const SurfaceLease *lease_=nullptr;
    bool locked_=false;
    IOMemoryMap *map(const DeviceRange &,uint64_t,size_t);
    void releaseResources();
    Compositor receiver();
    struct Incoming {
        C21YPlatform *platform;
        IOService *sender;
        OSObject *surface;
        const SurfaceLease *lease;
        uint64_t sequence;
    };
    static IOReturn deliver(OSObject *,void *,void *,void *,void *);
public:
    C21YPlatform()=default;
    C21YPlatform(const C21YPlatform &)=delete;
    C21YPlatform &operator=(const C21YPlatform &)=delete;
    // Set useReceiver for native, producer-driven 20F66 delivery. Otherwise
    // pass a complete Compositor or use Resources::directFrames.
    bool start(const Resources &,const PlatformDevices &,bool useReceiver);
    // Borrowed mapping for the trusted kernel producer. Never export kernel
    // mappings to userspace. Release via matching receive or cancelPage.
    IOMemoryMap *reservePage(IOService &sender,uint64_t sequence);
    // Legacy, identity-mapped Mali only. The GPU owner must detach its
    // address space and drain all work before cancelPage or receive.
    const G52ScanoutVM *prepareG52Target(IOService &sender,uint64_t sequence);
    bool cancelPage(IOService &sender,uint64_t sequence);
    // Caller is the kernel framebuffer producer. It holds the completed
    // surface and descriptor stable until this synchronous call returns.
    bool receive(IOService &,OSObject &,const SurfaceLease &,uint64_t);
    // Power and clock lease must cover this whole call.
    bool inspectPoweredGPU(const DeviceRange &);
    // Bring-up test pattern through the direct scanout path.
    bool showSolid(uint32_t color,uint64_t sequence);
    bool stop();
};
}
#endif
