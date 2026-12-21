// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#if defined(KERNEL)
#include "C21YPlatform.hpp"

// Built-in XNU personality. The board resource owner grants an exclusive
// handoff before any register access. No user-client dispatch is exposed.
class NativeC21YDisplay : public IOService {
    OSDeclareDefaultStructors(NativeC21YDisplay)
    C21YUI::C21YPlatform platform_;
    IOWorkLoop *gate_=nullptr;
    IOService *dpu_=nullptr;
    IOService *producer_=nullptr;
    bool accepting_=false,changing_=false;
    IOMemoryMap *page_[2]{};
    bool warm_=false;
    bool startWarmBoot();
    void stopWarmBoot();
    struct StartRequest {
        IOService *producer;
        const C21YUI::Resources *resources;
        const C21YUI::PlatformDevices *devices;
    };
    struct FrameRequest {
        IOService *producer;
        OSObject *surface;
        const C21YUI::SurfaceLease *frame;
        uint64_t sequence;
    };
    static IOReturn activate(OSObject *,void *,void *,void *,void *);
    static IOReturn submit(OSObject *,void *,void *,void *,void *);
    static IOReturn deactivate(OSObject *,void *,void *,void *,void *);
public:
    IOService *probe(IOService *,SInt32 *) override;
    bool start(IOService *) override;
    void stop(IOService *) override;
    void free() override;
    IOWorkLoop *getWorkLoop() const override { return gate_; }

    // The producer owns the handoff, IRQ source and pinned DMA allocations
    // through disconnect. The DPU itself is obtained from our ADT provider.
    IOReturn connect(IOService &,const C21YUI::Resources &,const C21YUI::PlatformDevices &);
    IOReturn presentCompleted(IOService &,OSObject &,const C21YUI::SurfaceLease &,uint64_t);
    // Trusted board renderer only. The callback must return with the GPU
    // idle, translation root detached, cache clean and its IOSurface held.
    using FinishedRender=bool (*)(void *,OSObject &,const C21YUI::SurfaceLease &,const C21YUI::G52ScanoutVM &,IOMemoryMap &,
                                  OSObject **,C21YUI::SurfaceLease *);
    IOReturn renderBackPage(IOService &,OSObject &,const C21YUI::SurfaceLease &,const C21YUI::DeviceRange &,uint64_t,
                            FinishedRender,void *);
    IOReturn disconnect(IOService &);
};
#endif
