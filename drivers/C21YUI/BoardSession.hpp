// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#if defined(KERNEL)
#include "C21YUIService.hpp"
#include "HimaxRAM.hpp"
#include "G52ScanoutVM.hpp"
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOInterruptEventSource.h>
#include <IOKit/IOTimerEventSource.h>
#include "PanelPlatform.hpp"
class IOSurface;

namespace C21YUI {
// The compositor owns the IOSurface ABI. It must wait for producer completion,
// perform CPU cache synchronization and retain a read lease until unlock.
struct SurfaceLease {
    IOMemoryDescriptor *memory;
    size_t offset, pitch;
    uint32_t width,height,pixelFormat,planes;
    bool linear,protectedContent,opaque;
    void *token;
    // Non-null only for a completed, coherent render into the retained
    // inactive page. No alias mapping or externally supplied DMA address.
    IOMemoryMap *scanoutPage = nullptr;
    // Original compositor extent, before the Skyworth aspect-fit pass.
    uint32_t sourceWidth = 0, sourceHeight = 0;
};
struct Compositor {
    void *context;
    // Subscribe under the same gate. No callback before subscribe returns.
    bool (*subscribe)(void *,void *,bool (*)(void *,IOSurface *,uint64_t));
    void (*unsubscribe)(void *,void *);
    bool (*lock)(void *,IOSurface *,SurfaceLease *);
    void (*unlock)(void *,IOSurface *,const SurfaceLease *);
    // Alternative to subscribe. The external adapter binds its own verified
    // swap interface to these live services. No private C++ layout assumed.
    bool (*subscribe20F66)(void *,IOService &,IOService &,void *,
                           bool (*)(void *,IOSurface *,uint64_t)) = nullptr;
};

struct PanelWiring {
    IOMemoryMap *gpio;
    IOMemoryMap *dsi; // optional, already configured by prepareLink
    void *context;
    uintptr_t (*lock)(void *);
    void (*unlock)(void *,uintptr_t);
    bool (*biasWrite)(void *,uint8_t,uint8_t);
};

struct ClockMaps {
    IOMemoryMap *apAhb, *apClk, *pmu;
};
struct Resources {
    IOService *owner;
    IOWorkLoop *loop;
    Handoff video;
    Compositor compositor;
    // null for a previously initialized panel with live layer 0.
    const C21YDisplay::Platform *coldPanel;
    // Claim powers clocks, sets pinmux, pins DMA and masks the touch line.
    bool (*claim)(void *);
    // Stop DMA before freeing any page. Restore borrowed resources.
    void (*release)(void *);
    IOService *touchController;
    int interruptIndex;
    const HimaxRAM *firmware;
    bool (*confirmRunningHimax)(void *);
    const PanelWiring *wiring;
    bool pollTouch;
    bool pollUpdateDone;
    bool directFrames; // owner supplies a synchronized SurfaceLease
    bool useHimaxSPIBoot;
    const ClockMaps *clocks; // exclusive cold path
    IOService *expectedFramebuffer = nullptr;
    bool nativeDSI; // only for the stock Skyworth video timing and UMS512 clocks
};

// Called under the provider's work-loop gate, including stop. Provider retains
// all callbacks and resources until stop returns. No interrupt-context SPI.
class BoardSession {
    Resources r_{};
    C21YUIService *ui_=nullptr;
    IOService *hid_=nullptr;
    IOService *surfaceRoot_=nullptr,*framebuffer_=nullptr;
    bool bindCompositor();
    bool compositorOnline() const;
    void unbindCompositor();
    IOInterruptEventSource *irq_=nullptr;
    IOTimerEventSource *touchTimer_=nullptr;
    bool subscribed_=false,claimed_=false,panel_=false,added_=false,active_=false,loaded_=false;
    struct ClockState {
        Region ahb,clk,pmu,host;
        uint32_t core,dpi;
        bool owned,programmed;
    } clockState_{};
    bool enableClocks();
    void disableClocks();
    bool configurePHY();
    Region poll_{},gpio_{};
    uint64_t ticket_=0;
    bool waiting_=false;
    C21YDisplay::Platform panelOps_{};
    bool installDpuPoll();
    bool wirePanel();
    bool startInput();
    bool copyFrame(const SurfaceLease &,uint64_t);
    static bool enqueueReport(void *,uint64_t,const uint8_t *,size_t);
public:
    BoardSession()=default;
    BoardSession(const BoardSession &)=delete;
    BoardSession &operator=(const BoardSession &)=delete;
    bool start(const Resources &);
    bool presentSurface(IOSurface *,uint64_t sequence);
    // Kernel owner only. Producer holds the surface and CPU read fence until return.
    bool submitFrame(IOService &owner,IOSurface *,const SurfaceLease &,uint64_t);
    // Bring-up only: paint a four-bar pattern into the inactive scanout page
    // and latch it through the direct path. Runs in the session gate.
    bool showSolid(uint32_t color,uint64_t sequence);
    IOMemoryMap *backPage(uint64_t seq) const {
        return ui_ && !ui_->isInactive() && r_.loop->inGate() && compositorOnline() ?
               ui_->backPage(seq) : nullptr;
    }
    bool prepareG52Page(G52ScanoutVM &vm,IOMemoryMap &map,uint64_t seq) {
        if (&map!=backPage(seq)) return false;
        const unsigned slot=(&map==r_.video.page[0])?0:1;
        if (&map!=r_.video.page[slot]) return false;
        return vm.prepare(ui_->gpuInfo(),map,r_.video.dma[slot],r_.video.pitchBytes);
    }
    bool describeActiveGPU(IOMemoryMap &map) {
        return ui_ && r_.loop->inGate() && ui_->recordActiveGPU(map);
    }
    void stop();
};
}
#endif
