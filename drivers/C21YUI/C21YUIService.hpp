// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "XnuBridge.hpp"
#if defined(KERNEL)
// The device owner explicitly attaches this service. No generic platform
// match, userspace external method, or vendor GPU personality is installed.
class C21YUIService : public IOService {
    OSDeclareDefaultStructors(C21YUIService)
    C21YUI::Bridge bridge_;
    bool accepting_ = false;
    C21YUI::GPUInfo gpu_{};
    uint64_t inputTime_ = 0;
    C21YUI::Handoff resources_{};
public:
    // Returns an owned reference. The provider must retain its leases,
    // serialize operations, and quiesce this child before termination.
    static C21YUIService *publish(IOService &owner, const C21YUI::Handoff &resources);
    bool start(IOService *provider) override;
    void stop(IOService *provider) override;
    bool quiesce();
    bool display(IOMemoryMap &surface, size_t offset, size_t stride,
                 C21YUI::Format format, uint64_t sequence, bool direct=false);
    IOMemoryMap *backPage(uint64_t seq) const { return accepting_?bridge_.backPage(seq):nullptr; }
    bool onTouch(uint64_t time);
    bool inputAvailable() const { return accepting_ && bridge_.inputAvailable(); }
    bool getDigitizerFeature(uint8_t id, uint8_t *report, size_t size) const;
    const C21YUI::GPUInfo &gpuInfo() const { return gpu_; }
    bool recordActiveGPU(IOMemoryMap &registers);
};
#endif
