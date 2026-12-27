// SPDX-License-Identifier: GPL-2.0-only
#include "BoardSession.hpp"
#if defined(KERNEL)
#include <mach/mach_time.h>
#include "TouchDevice.inc"
#include "ColdScanout.inc"
#include "HimaxTransport.inc"
#include "ClockPHY.inc"
#include "DSIHost.inc"
#include "UMS512.inc"
#include "Compositor20F66.inc"

namespace C21YUI {
bool BoardSession::enqueueReport(void *ctx,uint64_t,const uint8_t *bytes,size_t count)
{
#if defined(C21Y_HAS_HID_DEVICE)
    auto *self=static_cast<BoardSession *>(ctx);
    auto *device=OSDynamicCast(C21YTouchDevice,self->hid_);
    return device && device->submit(bytes,count);
#else
    (void)ctx; (void)bytes; (void)count;
    return false;
#endif
}

bool BoardSession::startInput()
{
#if defined(C21Y_HAS_HID_DEVICE)
    auto *device=new C21YTouchDevice;
    if (!device) return false;
    if (!device->init() || !device->configureDescriptor(*ui_) || !device->attach(ui_)) {
        device->release();
        return false;
    }
    if (!device->start(ui_)) {
        device->detach(ui_);
        device->release();
        return false;
    }
    hid_=device;
    device->registerService();
    if (r_.pollTouch) {
        // GPIO 144 is not a GIC interrupt. Poll the event stack on the
        // display work loop until the board has a GPIO interrupt provider.
        touchTimer_=IOTimerEventSource::timerEventSource(ui_,
            [](OSObject *owner,IOTimerEventSource *timer) {
                auto *ui=OSDynamicCast(C21YUIService,owner);
                if (!ui || ui->isInactive() || !ui->inputAvailable()) return;
                ui->onTouch(mach_absolute_time());
                if (ui->inputAvailable()) timer->setTimeoutMS(16);
            });
        if (!touchTimer_) return false;
        added_=r_.loop->addEventSource(touchTimer_)==kIOReturnSuccess;
        return added_;
    }
    irq_=IOInterruptEventSource::interruptEventSource(ui_,
        [](OSObject *owner,IOInterruptEventSource *source,int) {
            auto *ui=OSDynamicCast(C21YUIService,owner);
            if (ui && !ui->isInactive() && ui->inputAvailable()) ui->onTouch(mach_absolute_time());
            if (!ui || ui->isInactive() || !ui->inputAvailable()) source->disable();
        },r_.touchController,r_.interruptIndex);
    if (!irq_) return false;
    irq_->disable();
    added_=r_.loop->addEventSource(irq_)==kIOReturnSuccess;
    return added_;
#else
    return false;
#endif
}

static bool runningSkyworthTouch(const Handoff &video)
{
    if (!kernelMapping(video.spi,4096) || video.spi->getPhysicalAddress()!=0x70a00000)
        return false;
    Spi2 spi{registers(*video.spi),video.spiSourceHz,false};
    uint8_t packet[C21YHimax::kReportBytes]={};
    C21YHimax::Report report{};
    const uint8_t command[]={0xf3,0x30,0};
    return readHimaxEvent(spi,command,sizeof(command),packet,sizeof(packet)) &&
           C21YHimax::decode(packet,sizeof(packet),report);
}

bool BoardSession::start(const Resources &r)
{
    if (claimed_ || !r.owner || !r.loop || !r.loop->inGate() || !r.video.owner ||
        !r.claim || !r.release || (r.wiring && !r.coldPanel) ||
        (r.useHimaxSPIBoot && !r.firmware) ||
        (r.clocks && (!r.wiring || !r.wiring->dsi)) || (r.nativeDSI && !r.clocks) ||
        (!r.directFrames && ((!!r.compositor.subscribe == !!r.compositor.subscribe20F66) ||
                             !r.compositor.unsubscribe ||
                             !r.compositor.lock || !r.compositor.unlock)) ||
        (r.directFrames && (r.compositor.subscribe || r.compositor.subscribe20F66 || r.compositor.unsubscribe ||
                            r.compositor.lock || r.compositor.unlock)) ||
        !r.video.dpu || !r.video.page[0] || !r.video.page[1] ||
        !r.video.flush || r.video.enqueueReport ||
        (r.pollUpdateDone ? (r.video.arm || r.video.wait) : (!r.video.arm || !r.video.wait))) return false;
    if (r.video.spi) {
#if !defined(C21Y_HAS_HID_DEVICE)
        return false;
#endif
        if ((!r.pollTouch && (!r.touchController || r.interruptIndex<0)) || !r.video.spiSourceHz ||
            (r.pollTouch ? (r.firmware || r.confirmRunningHimax) :
                           (!!r.firmware == !!r.confirmRunningHimax))) return false;
    } else if (r.firmware || r.confirmRunningHimax || r.touchController) return false;
    r_=r;
    if (!bindCompositor() || !r_.claim(r_.video.owner)) {
        unbindCompositor();
        r_=Resources{};
        return false;
    }
    claimed_=true;
    if ((r_.pollUpdateDone && !installDpuPoll()) || (r_.wiring && !wirePanel()) ||
        (r_.clocks && !enableClocks())) {
        stop();
        return false;
    }
    if (r_.coldPanel) {
        panel_=C21YDisplay::prepareSkyworthWithScanout(r_.wiring?panelOps_:*r_.coldPanel,
            [](void *ctx,const C21YDpu::R4p0Mode &mode) {
                return startColdScanout(*static_cast<Handoff *>(ctx),mode);
            },&r_.video);
        if (!panel_) { stop(); return false; }
    }
    if (r_.video.spi) {
        if (r_.firmware) loaded_=r_.useHimaxSPIBoot ?
            HimaxTransport(*r_.firmware).load(r_.video) : loadSkyworthRAM(*r_.firmware);
        const bool ready=r_.pollTouch ? runningSkyworthTouch(r_.video) :
                         (r_.firmware ? loaded_ : r_.confirmRunningHimax(r_.video.owner));
        if (!ready) {
            stop();
            return false;
        }
        r_.video.inputOwner=this;
        r_.video.enqueueReport=enqueueReport;
    }
    ui_=C21YUIService::publish(*r_.owner,r_.video);
    if (!ui_ || (r_.video.spi && !startInput())) {
        stop();
        return false;
    }
    if (r_.directFrames) return true;
    auto presentCallback=[](void *ctx,IOSurface *surface,uint64_t seq) {
            return static_cast<BoardSession *>(ctx)->presentSurface(surface,seq);
        };
    const auto &c=r_.compositor;
    subscribed_=compositorOnline() && (c.subscribe20F66 ?
        c.subscribe20F66(c.context,*surfaceRoot_,*framebuffer_,this,presentCallback) :
        c.subscribe(c.context,this,presentCallback));
    if (!subscribed_) { stop(); return false; }
    return true;
}

bool BoardSession::presentSurface(IOSurface *surface,uint64_t sequence)
{
    if (!subscribed_ || !compositorOnline() || !ui_ || !surface || !r_.loop->inGate() || ui_->isInactive()) return false;
    SurfaceLease s{};
    const auto &c=r_.compositor;
    if (!c.lock(c.context,surface,&s)) return false;
    const bool result=compositorOnline() && copyFrame(s,sequence);
    c.unlock(c.context,surface,&s);
    return result;
}

bool BoardSession::submitFrame(IOService &owner,IOSurface *surface,
                               const SurfaceLease &s,uint64_t sequence)
{
    if (!ui_ || !r_.directFrames || &owner!=r_.owner || !surface ||
        !r_.loop->inGate() || ui_->isInactive()) return false;
    return copyFrame(s,sequence);
}

bool BoardSession::showSolid(uint32_t color,uint64_t sequence)
{
    if (!ui_ || ui_->isInactive() || !r_.loop->inGate() || !r_.directFrames) return false;
    IOMemoryMap *page=ui_->backPage(sequence);
    if (!page) return false;
    volatile uint32_t *pixels=reinterpret_cast<volatile uint32_t *>(page->getVirtualAddress());
    const size_t words=size_t(r_.video.pitchBytes)*PanelHeight/4;
    for (size_t i=0;i<words;++i) pixels[i]=color;
    __asm__ volatile("dsb sy" ::: "memory");
    if (!ui_->display(*page,0,r_.video.pitchBytes,r_.video.output,sequence,true)) return false;
    if (touchTimer_ && ui_->inputAvailable()) touchTimer_->setTimeoutMS(16);
    return true;
}

bool BoardSession::copyFrame(const SurfaceLease &s,uint64_t sequence)
{
    bool ok=false;
    constexpr uint32_t bgra=0x42475241, rgba=0x52474241;
    const uint32_t sourceW=s.scanoutPage?s.sourceWidth:s.width;
    const uint32_t sourceH=s.scanoutPage?s.sourceHeight:s.height;
    if (s.memory && s.linear && s.opaque && !s.protectedContent && s.planes==1 &&
        sourceW==r_.video.sourceWidth && sourceH==r_.video.sourceHeight &&
        (s.pixelFormat==bgra || s.pixelFormat==rgba) && s.pitch>=size_t(s.width)*4 &&
        s.pitch && !(s.pitch&3) && !(s.offset&3) && s.offset<s.memory->getLength() &&
        (s.memory->getLength()-s.offset)/s.pitch>=s.height) {
        const auto format=s.pixelFormat==bgra?Format::BGRA8888:Format::RGBA8888;
        if (s.scanoutPage) {
            auto *page=s.scanoutPage;
            if ((page==r_.video.page[0] || page==r_.video.page[1]) && !s.offset &&
                s.memory==page->getMemoryDescriptor() && page->getLength()==s.memory->getLength() &&
                s.width==PanelWidth && s.height==PanelHeight && format==r_.video.output &&
                s.pitch==r_.video.pitchBytes)
                ok=ui_->display(*page,0,s.pitch,format,sequence,true);
        } else {
            auto *mapping=s.memory->createMappingInTask(kernel_task,0,kIOMapAnywhere|kIOMapReadOnly);
            if (mapping) {
                ok=ui_->display(*mapping,s.offset,s.pitch,format,sequence);
                mapping->release();
            }
        }
    }

    if (irq_ && !ui_->inputAvailable()) irq_->disable();
    if (ok && irq_ && ui_->inputAvailable() && !active_) {
        active_=true;
        irq_->enable();
    }
    return ok;
}

void BoardSession::stop()
{
    if (!claimed_) return;
    r_.directFrames=false;
    if (subscribed_) {
        subscribed_=false;
        r_.compositor.unsubscribe(r_.compositor.context,this);
    }
    unbindCompositor();
    if (touchTimer_) {
        touchTimer_->cancelTimeout();
        if (added_) r_.loop->removeEventSource(touchTimer_);
        touchTimer_->release();
        touchTimer_=nullptr;
    }
    if (irq_) {
        irq_->disable();
        if (added_) r_.loop->removeEventSource(irq_);
        irq_->release();
        irq_=nullptr;
    }
    active_=added_=false;
    if (ui_) ui_->quiesce();
    if (hid_) {
        hid_->terminate(kIOServiceSynchronous);
        hid_->release();
        hid_=nullptr;
    }
    if (ui_) {
        ui_->terminate(kIOServiceSynchronous);
        ui_->release();
        ui_=nullptr;
    }
    if (loaded_) r_.firmware->holdReset(r_.firmware->ctx);
    if (panel_) C21YDisplay::powerDown(r_.wiring?panelOps_:*r_.coldPanel);
    disableClocks();
    r_.release(r_.video.owner);
    claimed_=panel_=loaded_=waiting_=false;
    gpio_=poll_=Region{};
    panelOps_=C21YDisplay::Platform{};
    r_=Resources{};
}
} // namespace C21YUI
#endif
