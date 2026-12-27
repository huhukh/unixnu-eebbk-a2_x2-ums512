// SPDX-License-Identifier: GPL-2.0-only
#include "C21YPlatform.hpp"
#if defined(KERNEL)
namespace C21YUI {
IOMemoryMap *C21YPlatform::map(const DeviceRange &r,uint64_t base,size_t minimum)
{
    if (!r.device || r.device->isInactive() || mapped_>=7 ||
        r.index>=r.device->getDeviceMemoryCount()) return nullptr;
    auto *m=r.device->mapDeviceMemoryWithIndex(r.index,kIOMapAnywhere|kIOMapInhibitCache);
    if (!kernelMapping(m,minimum) || m->getPhysicalAddress()!=base) {
        if (m) m->release();
        return nullptr;
    }
    maps_[mapped_++]=m;
    return m;
}

void C21YPlatform::releaseResources()
{
    while (mapped_) {
        auto *m=maps_[--mapped_];
        maps_[mapped_]=nullptr;
        m->release();
    }
    if (config_.loop) config_.loop->release();
    if (config_.owner) config_.owner->release();
    clocks_=ClockMaps{};
    wiring_=PanelWiring{};
    config_=Resources{};
}

Compositor C21YPlatform::receiver()
{
    Compositor c{};
    c.context=this;
    c.subscribe20F66=[](void *ctx,IOService &root,IOService &fb,void *sink,
                         bool (*callback)(void *,IOSurface *,uint64_t)) {
        auto &p=*static_cast<C21YPlatform *>(ctx);
        if (p.sink_ || !sink || !callback || root.isInactive() || fb.isInactive()) return false;
        // BoardSession owns both references until unsubscribe.
        p.nativeRoot_=&root;
        p.nativeFB_=&fb;
        p.sink_=sink;
        p.present_=callback;
        return true;
    };
    c.unsubscribe=[](void *ctx,void *sink) {
        auto &p=*static_cast<C21YPlatform *>(ctx);
        if (p.sink_!=sink) return;
        p.sink_=nullptr;
        p.present_=nullptr;
        p.nativeRoot_=p.nativeFB_=nullptr;
    };
    c.lock=[](void *ctx,IOSurface *surface,SurfaceLease *out) {
        auto &p=*static_cast<C21YPlatform *>(ctx);
        if (!out || !p.receiving_ || p.locked_ || !p.lease_ || surface!=p.pending_)
            return false;
        *out=*p.lease_;
        p.locked_=true;
        return true;
    };
    c.unlock=[](void *ctx,IOSurface *surface,const SurfaceLease *held) {
        auto &p=*static_cast<C21YPlatform *>(ctx);
        if (p.pending_==surface && held && p.lease_ && held->memory==p.lease_->memory)
            p.locked_=false;
    };
    return c;
}

bool C21YPlatform::start(const Resources &r,const PlatformDevices &devices,bool useReceiver)
{
    if (config_.owner || !r.owner || r.owner->isInactive() || !r.video.page[0] ||
        !r.video.page[1] || r.video.dpu || !devices.dpu.device ||
        (r.pollTouch ? (!r.video.spi || !r.directFrames || r.touchController ||
                        devices.spi.device || r.firmware) : !!r.video.spi) ||
        (!!devices.spi.device!=!!r.touchController) || (r.clocks && !r.wiring) ||
        (useReceiver && (r.directFrames || r.compositor.subscribe || r.compositor.subscribe20F66 ||
                         r.compositor.unsubscribe || r.compositor.lock || r.compositor.unlock)))
        return false;
    auto *loop=r.loop?r.loop:r.owner->getWorkLoop();
    if (!loop) return false;
    config_=r;
    config_.owner->retain();
    config_.loop=loop;
    loop->retain();
    auto fail=[&](){releaseResources();return false;};
    config_.video.dpu=map(devices.dpu,0x20300000,4096);
    if (!config_.video.dpu) return fail();
    if (devices.spi.device) {
        config_.video.spi=map(devices.spi,0x70a00000,4096);
        if (!config_.video.spi) return fail();
    }
    if (r.wiring) {
        wiring_=*r.wiring;
        wiring_.gpio=map(devices.gpio,0x32070000,0x4ac);
        wiring_.dsi=map(devices.dsi,0x20400000,4096);
        if (!wiring_.gpio || !wiring_.dsi) return fail();
        config_.wiring=&wiring_;
    }
    if (r.clocks) {
        clocks_.apAhb=map(devices.apAhb,0x20100000,0x3000);
        clocks_.apClk=map(devices.apClk,0x20200000,0xa4);
        clocks_.pmu=map(devices.pmu,0x327e0000,0x360);
        if (!clocks_.apAhb || !clocks_.apClk || !clocks_.pmu) return fail();
        config_.clocks=&clocks_;
    }
    if (useReceiver) config_.compositor=receiver();
    const IOReturn result=loop->runAction([](OSObject *,void *arg,void *,void *,void *) -> IOReturn {
        auto &p=*static_cast<C21YPlatform *>(arg);
        p.online_=p.session_.start(p.config_);
        return p.online_?kIOReturnSuccess:kIOReturnNotReady;
    },config_.owner,this);
    if (result!=kIOReturnSuccess) return fail();
    return true;
}

IOMemoryMap *C21YPlatform::reservePage(IOService &sender,uint64_t sequence)
{
    if (!config_.loop) return nullptr;
    struct Request { C21YPlatform *platform; IOService *sender; uint64_t seq; IOMemoryMap *page; };
    Request r{this,&sender,sequence,nullptr};
    const auto status=config_.loop->runAction([](OSObject *,void *arg,void *,void *,void *) -> IOReturn {
        auto &req=*static_cast<Request *>(arg);
        auto &p=*req.platform;
        if (!p.online_ || p.receiving_ || p.reserved_ || req.sender->isInactive() ||
            req.sender!=(p.config_.directFrames?p.config_.owner:p.nativeFB_))
            return kIOReturnNotReady;
        req.page=p.session_.backPage(req.seq);
        if (!req.page) return kIOReturnNotReady;
        p.reserved_=req.page;
        p.reservedSequence_=req.seq;
        return kIOReturnSuccess;
    },config_.owner,&r);
    return status==kIOReturnSuccess?r.page:nullptr;
}

const G52ScanoutVM *C21YPlatform::prepareG52Target(IOService &sender,uint64_t sequence)
{
    if (!config_.loop) return nullptr;
    auto status=config_.loop->runAction([](OSObject *,void *arg,void *from,void *seq,void *) -> IOReturn {
        auto &p=*static_cast<C21YPlatform *>(arg);
        if (!p.online_ || p.receiving_ || !p.reserved_ ||
            p.reservedSequence_!=*static_cast<uint64_t *>(seq) ||
            from!=(p.config_.directFrames?p.config_.owner:p.nativeFB_)) return kIOReturnNotReady;
        return p.session_.prepareG52Page(p.gpuTarget_,*p.reserved_,p.reservedSequence_) ?
               kIOReturnSuccess:kIOReturnUnsupported;
    },config_.owner,this,&sender,&sequence);
    return status==kIOReturnSuccess?&gpuTarget_:nullptr;
}

bool C21YPlatform::cancelPage(IOService &sender,uint64_t sequence)
{
    if (!config_.loop) return false;
    return config_.loop->runAction([](OSObject *,void *arg,void *from,void *seq,void *) -> IOReturn {
        auto &p=*static_cast<C21YPlatform *>(arg);
        if (p.receiving_ || !p.reserved_ || p.reservedSequence_!=*static_cast<uint64_t *>(seq) ||
            from!=(p.config_.directFrames?p.config_.owner:p.nativeFB_)) return kIOReturnNotReady;
        p.gpuTarget_.release();
        p.reserved_=nullptr;
        return kIOReturnSuccess;
    },config_.owner,this,&sender,&sequence)==kIOReturnSuccess;
}

IOReturn C21YPlatform::deliver(OSObject *owner,void *arg,void *,void *,void *)
{
    const auto &f=*static_cast<Incoming *>(arg);
    auto &p=*f.platform;
    if (!p.online_ || p.receiving_ || owner!=p.config_.owner || !p.config_.loop->inGate())
        return kIOReturnNotReady;
    if (p.reserved_!=f.lease->scanoutPage ||
        (p.reserved_ && p.reservedSequence_!=f.sequence)) return kIOReturnNotReady;
    bool accepted=false;
    auto *opaque=reinterpret_cast<IOSurface *>(f.surface);
    p.receiving_=true;
    if (p.config_.directFrames && f.sender==p.config_.owner) {
        accepted=p.session_.submitFrame(*f.sender,opaque,*f.lease,f.sequence);
    } else if (p.present_ && p.sink_ && p.nativeRoot_ && !p.nativeRoot_->isInactive() &&
               f.sender==p.nativeFB_ && !f.sender->isInactive()) {
        p.pending_=opaque;
        p.lease_=f.lease;
        accepted=p.present_(p.sink_,opaque,f.sequence) && !p.locked_;
        p.locked_=false;
        p.pending_=nullptr;
        p.lease_=nullptr;
    }
    if (accepted) {
        p.gpuTarget_.release();
        p.reserved_=nullptr;
    }
    p.receiving_=false;
    return accepted?kIOReturnSuccess:kIOReturnError;
}

bool C21YPlatform::receive(IOService &sender,OSObject &surface,const SurfaceLease &lease,
                           uint64_t sequence)
{
    if (!config_.loop || !lease.memory || sender.isInactive() ||
        !surface.metaCast("IOSurface") || lease.protectedContent || !lease.linear ||
        !lease.opaque || lease.planes!=1) return false;
    const SurfaceLease held=lease;
    Incoming incoming{this,&sender,&surface,&held,sequence};
    sender.retain();
    surface.retain();
    held.memory->retain();
    const IOReturn result=config_.loop->runAction(deliver,config_.owner,&incoming);
    held.memory->release();
    surface.release();
    sender.release();
    return result==kIOReturnSuccess;
}

bool C21YPlatform::inspectPoweredGPU(const DeviceRange &r)
{
    if (!config_.loop || !r.device || r.device->isInactive() ||
        r.index>=r.device->getDeviceMemoryCount()) return false;
    auto *m=r.device->mapDeviceMemoryWithIndex(r.index,kIOMapAnywhere|kIOMapInhibitCache);
    if (!m) return false;
    const auto rc=config_.loop->runAction([](OSObject *,void *self,void *map,void *,void *) -> IOReturn {
        auto &p=*static_cast<C21YPlatform *>(self);
        return p.online_ && p.session_.describeActiveGPU(*static_cast<IOMemoryMap *>(map)) ?
               kIOReturnSuccess:kIOReturnNotReady;
    },config_.owner,this,m);
    m->release();
    return rc==kIOReturnSuccess;
}

bool C21YPlatform::showSolid(uint32_t color,uint64_t sequence)
{
    if (!config_.loop) return false;
    struct Request { C21YPlatform *platform; uint32_t color; uint64_t sequence; };
    Request req{this,color,sequence};
    return config_.loop->runAction([](OSObject *,void *arg,void *,void *,void *) -> IOReturn {
        auto &r=*static_cast<Request *>(arg);
        auto &p=*r.platform;
        if (!p.online_ || p.receiving_ || !p.config_.directFrames ||
            !p.session_.showSolid(r.color,r.sequence)) return kIOReturnNotReady;
        return kIOReturnSuccess;
    },config_.owner,&req)==kIOReturnSuccess;
}

bool C21YPlatform::stop()
{
    if (!config_.loop) return true;
    const auto result=config_.loop->runAction([](OSObject *,void *self,void *,void *,void *) -> IOReturn {
        auto &p=*static_cast<C21YPlatform *>(self);
        if (p.receiving_ || p.reserved_) return kIOReturnBusy;
        p.online_=false;
        p.session_.stop();
        return kIOReturnSuccess;
    },config_.owner,this);
    if (result!=kIOReturnSuccess) return false;
    releaseResources();
    return true;
}
}
#endif
