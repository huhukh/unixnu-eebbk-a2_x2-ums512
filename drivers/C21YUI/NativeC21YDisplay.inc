// SPDX-License-Identifier: GPL-2.0-only
#include "NativeC21YDisplay.hpp"
#if defined(KERNEL)
#include <libkern/c++/OSData.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
OSDefineMetaClassAndStructors(NativeC21YDisplay,IOService)

static bool isC21YDisplayNode(IOService *provider)
{
    if (!provider) return false;
    auto *d=OSDynamicCast(OSData,provider->getProperty("compatible"));
    static const char tag[]="unixnu,c21y-rmx3261-display";
    if (!d || d->getLength()<sizeof(tag)) return false;
    const auto *bytes=static_cast<const char *>(d->getBytesNoCopy());
    if (!bytes) return false;
    for (size_t i=0;i<sizeof(tag);++i) if (bytes[i]!=tag[i]) return false;
    return true;
}

// Bring-up only: map a 32-bit physical range uncached in the kernel task.
// No address is accepted from user space; callers are fixed board constants
// or the active scanout address already programmed by the bootloader.
static IOMemoryMap *mapDisplayPhysical(uint64_t address,size_t length,IOOptionBits options=0)
{
    if (!address || address>0xffffffffULL || !length ||
        address>0xffffffffULL-length) return nullptr;
    IOMemoryDescriptor *memory=IOMemoryDescriptor::withPhysicalAddress(
        static_cast<IOPhysicalAddress>(address),static_cast<IOByteCount>(length),
        kIODirectionOutIn);
    if (!memory) return nullptr;
    IOMemoryMap *map=memory->createMappingInTask(kernel_task,0,
        kIOMapAnywhere|kIOMapInhibitCache|options);
    memory->release();
    if (!map || !C21YUI::kernelMapping(map,length)) {
        if (map) map->release();
        return nullptr;
    }
    return map;
}

// Allocate a fresh, privately owned contiguous 32-bit scanout page. Never
// borrow arbitrary DRAM that the boot kernel allocator may already own.
static IOMemoryMap *allocateDisplayPage(size_t length,uint64_t *physical)
{
    if (!length || !physical) return nullptr;
    auto *memory=IOBufferMemoryDescriptor::withOptions(
        kIOMemoryPhysicallyContiguous|kIODirectionInOut,
        static_cast<vm_size_t>(length),4096);
    if (!memory) return nullptr;
    const IOPhysicalAddress address=memory->getPhysicalAddress();
    if (!address || address>0xffffffffULL ||
        address+length>0xffffffffULL) {
        memory->release();
        return nullptr;
    }
    IOMemoryMap *map=memory->createMappingInTask(kernel_task,0,
        kIOMapAnywhere|kIOMapInhibitCache);
    memory->release();
    if (!map || !C21YUI::kernelMapping(map,length)) {
        if (map) map->release();
        return nullptr;
    }
    *physical=address;
    return map;
}
#if defined(C21Y_HAS_HID_DEVICE)
static IOMemoryMap *warmTouch(uint32_t &frequency)
{
    auto *gate=mapDisplayPhysical(0x71000000,4096);
    if (!gate) return nullptr;
    const auto apb=C21YUI::registers(*gate);
    const bool clockOn=(apb.read(apb.context,0)&(1u<<7))!=0;
    gate->release();
    if (!clockOn) return nullptr;

    auto *clock=mapDisplayPhysical(0x20200000,4096);
    if (!clock) return nullptr;
    const auto clk=C21YUI::registers(*clock);
    const uint32_t cfg=clk.read(clk.context,0x50);
    clock->release();
    constexpr uint32_t parents[]={26000000,128000000,153600000,192000000};
    frequency=parents[cfg&3]/(1+((cfg>>8)&7));

    auto *map=mapDisplayPhysical(0x70a00000,4096);
    if (!map) return nullptr;
    const auto io=C21YUI::registers(*map);
    // The UEFI Himax driver can leave its idle full-duplex mode selected.
    // Release only that known handoff, with DMA and interrupts disabled.
    if (io.read(io.context,8)==0x2f21 && io.read(io.context,12)==0x3000 &&
        !io.read(io.context,0x10) && !io.read(io.context,0x20) &&
        !(io.read(io.context,0x34)&0x100)) io.write(io.context,12,0);
    return map;
}
#endif

static bool warmFlush(void *,const C21YUI::Scanout &,size_t)
{
    __asm__ volatile("dsb sy" ::: "memory");
    return true;
}
static bool warmClaim(void *) { return true; }
static void warmRelease(void *) {}

IOService *NativeC21YDisplay::probe(IOService *provider,SInt32 *score)
{
    return isC21YDisplayNode(provider)?IOService::probe(provider,score):nullptr;
}

bool NativeC21YDisplay::start(IOService *provider)
{
    if (!isC21YDisplayNode(provider) || gate_ || !IOService::start(provider)) return false;
    if (provider->getResources()!=kIOReturnSuccess || provider->getDeviceMemoryCount()!=1) {
        IOService::stop(provider);
        return false;
    }
    auto *range=provider->getDeviceMemoryWithIndex(0);
    if (!range || range->getPhysicalAddress()!=0x20300000 || range->getLength()!=0x1000) {
        IOService::stop(provider);
        return false;
    }
    gate_=IOWorkLoop::workLoop();
    if (!gate_) {
        IOService::stop(provider);
        return false;
    }
    dpu_=provider;
    accepting_=true;
    setProperty("C21YDisplayState","awaiting-handoff");
    setProperty("C21YBoard","RMX3261");
    registerService();
    if (startWarmBoot()) {
        setProperty("C21YFirstFrame",static_cast<uint64_t>(1),64);
        setProperty("C21YDisplayState","warm-presenting");
    } else {
        stopWarmBoot();
        setProperty("C21YDisplayState","awaiting-handoff");
    }
    return true;
}

// The bootloader normally leaves the vendor DPU scanning a logo from DRAM.
// Adopt that exact layer without touching clocks, DSI, PHY, bias or pinmux:
// page 0 is the live front buffer, page 1 is a spare buffer inside the
// reserved framebuffer region. A solid frame is then latched through the
// normal UPDATE_DONE path. If the handoff is not exact, nothing is touched.
bool NativeC21YDisplay::startWarmBoot()
{
    if (warm_ || !dpu_ || !gate_) return false;
    IOMemoryMap *dpuMap=dpu_->mapDeviceMemoryWithIndex(0,
        kIOMapAnywhere|kIOMapInhibitCache);
    if (!dpuMap) return false;
    if (!C21YUI::kernelMapping(dpuMap,4096) || dpuMap->getPhysicalAddress()!=0x20300000) {
        dpuMap->release();
        return false;
    }
    const C21YUI::Region io=C21YUI::registers(*dpuMap);
    const uint32_t ctrl=io.read(io.context,0x004);
    const uint32_t front=io.read(io.context,0x030);
    const uint32_t pitchWords=io.read(io.context,0x048);
    const uint32_t layer=io.read(io.context,0x040);
    const uint32_t secure=io.read(io.context,0x014);
    dpuMap->release();
    if ((ctrl&7u)!=1u || secure || pitchWords<C21YUI::PanelWidth ||
        pitchWords>0x7fffu) return false;
    C21YUI::Format format;
    if ((layer&0x7ffu)==0x35u) format=C21YUI::Format::BGRA8888;
    else if ((layer&0x7ffu)==0x435u) format=C21YUI::Format::RGBA8888;
    else return false;
    const uint32_t pitch=pitchWords*4u;
    const uint64_t span=static_cast<uint64_t>(pitch)*C21YUI::PanelHeight;
    // Restrict warm scanout to the A.119 splash and logo allocations.
    const uint64_t end=uint64_t(front)+span;
    if (!((front>=0x9d000000u && end<=0x9d9e4000ULL) ||
          (front>=0x9e000000u && end<=0x9e9e4000ULL))) return false;
    // The bootloader logo stays untouched in its live front buffer. The new
    // frame is rendered into a private contiguous page allocated from the
    // kernel, then latched through the normal UPDATE_DONE register path.
    uint64_t second=0;
    IOMemoryMap *page0=mapDisplayPhysical(front,static_cast<size_t>(span));
    if (!page0) return false;
    IOMemoryMap *page1=allocateDisplayPage(static_cast<size_t>(span),&second);
    if (!page1) { page0->release(); return false; }
    page_[0]=page0;
    page_[1]=page1;
    C21YUI::Resources resources{};
    resources.owner=this;
    resources.loop=gate_;
    resources.video.dpu=nullptr;
    resources.video.spi=nullptr;
    resources.video.page[0]=page0;
    resources.video.page[1]=page1;
    resources.video.dma[0]=front;
    resources.video.dma[1]=second;
    resources.video.sourceWidth=C21YUI::PanelWidth;
    resources.video.sourceHeight=C21YUI::PanelHeight;
    resources.video.pitchBytes=pitch;
    resources.video.output=format;
    resources.video.owner=this;
    resources.video.flush=warmFlush;
    resources.claim=warmClaim;
    resources.release=warmRelease;
    resources.directFrames=true;
    resources.pollUpdateDone=true;
    C21YUI::PlatformDevices devices{};
    devices.dpu={dpu_,0};
    bool started=false;
#if defined(C21Y_HAS_HID_DEVICE)
    if (auto *spi=warmTouch(resources.video.spiSourceHz)) {
        resources.video.spi=spi;
        resources.pollTouch=true;
        started=platform_.start(resources,devices,false);
        spi->release(); // Bridge retains the mapping on success
        resources.video.spi=nullptr;
        resources.pollTouch=false;
    }
#endif
    if (!started && !platform_.start(resources,devices,false)) {
        page_[0]=page_[1]=nullptr;
        page0->release();
        page1->release();
        return false;
    }
    // Solid white frame proves the spare page is scanned out. Failure leaves
    // the bootloader logo intact and restores nothing else.
    if (!platform_.showSolid(0xffffffffu,1)) {
        platform_.stop();
        page_[0]=page_[1]=nullptr;
        page0->release();
        page1->release();
        return false;
    }
    warm_=true;
    return true;
}

void NativeC21YDisplay::stopWarmBoot()
{
    if (!warm_ && !page_[0] && !page_[1]) return;
    if (!platform_.stop()) return;
    for (auto *&page : page_) {
        if (page) page->release();
        page=nullptr;
    }
    warm_=false;
}

IOReturn NativeC21YDisplay::connect(IOService &sender,const C21YUI::Resources &r,
                                    const C21YUI::PlatformDevices &devices)
{
    if (!gate_) return kIOReturnNotReady;
    StartRequest req{&sender,&r,&devices};
    return gate_->runAction(activate,this,&req);
}

IOReturn NativeC21YDisplay::activate(OSObject *target,void *arg,void *,void *,void *)
{
    auto &self=*static_cast<NativeC21YDisplay *>(target);
    auto &req=*static_cast<StartRequest *>(arg);
    if (!self.accepting_ || self.isInactive() || !self.dpu_ || self.dpu_->isInactive())
        return kIOReturnOffline;
    if (self.changing_ || self.producer_) return kIOReturnBusy;
    if (req.producer->isInactive() || !req.producer->metaCast("IOMobileFramebuffer") ||
        req.devices->dpu.device || req.resources->directFrames) return kIOReturnBadArgument;
    auto resources=*req.resources;
    auto devices=*req.devices;
    devices.dpu={self.dpu_,0};
    resources.expectedFramebuffer=req.producer;
    resources.owner=&self;
    resources.loop=self.gate_;
    self.changing_=true;
    req.producer->retain();
    const bool started=self.platform_.start(resources,devices,true);
    if (started) {
        self.producer_=req.producer;
        self.setProperty("C21YDisplayState","awaiting-frame");
    } else {
        req.producer->release();
        self.setProperty("C21YDisplayState","handoff-rejected");
    }
    self.changing_=false;
    return started?kIOReturnSuccess:kIOReturnNotReady;
}

IOReturn NativeC21YDisplay::presentCompleted(IOService &sender,OSObject &surface,
                                             const C21YUI::SurfaceLease &frame,uint64_t seq)
{
    if (!gate_ || !frame.memory || frame.scanoutPage) return kIOReturnBadArgument;
    FrameRequest req{&sender,&surface,&frame,seq};
    return gate_->runAction(submit,this,&req);
}

IOReturn NativeC21YDisplay::submit(OSObject *target,void *arg,void *,void *,void *)
{
    auto &self=*static_cast<NativeC21YDisplay *>(target);
    auto &req=*static_cast<FrameRequest *>(arg);
    if (!self.accepting_ || self.changing_ || self.isInactive() ||
        req.producer!=self.producer_) return kIOReturnNotReady;
    self.changing_=true;
    const bool ok=self.platform_.receive(*req.producer,*req.surface,*req.frame,req.sequence);
    self.changing_=false;
    if (ok && !self.getProperty("C21YFirstFrame")) {
        self.setProperty("C21YFirstFrame",req.sequence,64);
        self.setProperty("C21YDisplayState","presenting");
    }
    return ok?kIOReturnSuccess:kIOReturnError;
}

IOReturn NativeC21YDisplay::renderBackPage(IOService &sender,OSObject &source,const C21YUI::SurfaceLease &inputFrame,const C21YUI::DeviceRange &gpu,
                                             uint64_t sequence,FinishedRender render,void *ctx)
{
    if (!gate_ || !render || !gpu.device || sender.isInactive() || !source.metaCast("IOSurface") || !inputFrame.memory || inputFrame.protectedContent || !inputFrame.linear || !inputFrame.opaque || inputFrame.planes!=1 || !inputFrame.width || !inputFrame.height || inputFrame.width>4096 || inputFrame.height>4096 || inputFrame.pitch<size_t(inputFrame.width)*4 || inputFrame.offset>=inputFrame.memory->getLength() || (inputFrame.memory->getLength()-inputFrame.offset)/inputFrame.pitch<inputFrame.height) return kIOReturnBadArgument;
    struct Request {
        NativeC21YDisplay *self;
        IOService *producer;
        const C21YUI::DeviceRange *gpu;
        uint64_t sequence;
        OSObject *source;
        const C21YUI::SurfaceLease *inputFrame;
        FinishedRender render;
        void *ctx;
    } input{this,&sender,&gpu,sequence,&source,&inputFrame,render,ctx};
    return gate_->runAction([](OSObject *,void *arg,void *,void *,void *) -> IOReturn {
        auto &r=*static_cast<Request *>(arg);
        auto &self=*r.self;
        if (!self.accepting_ || self.changing_ || self.isInactive() ||
            self.producer_!=r.producer || r.producer->isInactive()) return kIOReturnNotReady;
        self.changing_=true;
        auto &p=self.platform_;
        bool ok=false;
        auto *page=p.reservePage(*r.producer,r.sequence);
        if (page) {
            if (p.inspectPoweredGPU(*r.gpu)) {
                const auto *vm=p.prepareG52Target(*r.producer,r.sequence);
                OSObject *surface=nullptr;
                C21YUI::SurfaceLease frame{};
                if (vm && page->getMemoryDescriptor()!=r.inputFrame->memory && r.render(r.ctx,*r.source,*r.inputFrame,*vm,*page,&surface,&frame) && surface &&
                    frame.memory==page->getMemoryDescriptor()) {
                    frame.sourceWidth=r.inputFrame->width;
                    frame.sourceHeight=r.inputFrame->height;
                    frame.scanoutPage=page;
                    ok=p.receive(*r.producer,*surface,frame,r.sequence);
                }
            }
            if (!ok) p.cancelPage(*r.producer,r.sequence);
        }
        self.changing_=false;
        if (ok && !self.getProperty("C21YFirstFrame")) {
            self.setProperty("C21YFirstFrame",r.sequence,64);
            self.setProperty("C21YDisplayState","presenting");
        }
        return ok?kIOReturnSuccess:kIOReturnError;
    },this,&input);
}

IOReturn NativeC21YDisplay::disconnect(IOService &sender)
{
    return gate_?gate_->runAction(deactivate,this,&sender):kIOReturnNotReady;
}

IOReturn NativeC21YDisplay::deactivate(OSObject *target,void *sender,void *,void *,void *)
{
    auto &self=*static_cast<NativeC21YDisplay *>(target);
    if (sender && sender!=self.producer_) return kIOReturnNotPermitted;
    if (self.changing_) return kIOReturnBusy;
    if (!sender) self.accepting_=false;
    if (self.producer_) {
        self.changing_=true;
        const bool released=self.platform_.stop();
        self.changing_=false;
        if (!released) return kIOReturnBusy;
        self.producer_->release();
        self.producer_=nullptr;
    }
    self.removeProperty("C21YFirstFrame");
    self.setProperty("C21YDisplayState",sender?"awaiting-handoff":"offline");
    return kIOReturnSuccess;
}

void NativeC21YDisplay::stop(IOService *provider)
{
    if (gate_) {
        gate_->runAction(deactivate,this,static_cast<void *>(nullptr));
        stopWarmBoot();
    }
    dpu_=nullptr;
    IOService::stop(provider);
}

void NativeC21YDisplay::free()
{
    if (gate_) { gate_->release(); gate_=nullptr; }
    IOService::free();
}
#endif
