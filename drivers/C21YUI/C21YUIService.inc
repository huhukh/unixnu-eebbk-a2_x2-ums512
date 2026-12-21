// SPDX-License-Identifier: GPL-2.0-only
#include "C21YUIService.hpp"
#if defined(KERNEL)
OSDefineMetaClassAndStructors(C21YUIService, IOService)

C21YUIService *C21YUIService::publish(IOService &owner, const C21YUI::Handoff &resources)
{
    auto *child = new C21YUIService;
    if (!child) return nullptr;
    if (!child->init() || !child->attach(&owner)) {
        child->release();
        return nullptr;
    }
    child->resources_ = resources;
    if (!child->start(&owner)) {
        child->detach(&owner);
        child->release();
        return nullptr;
    }
    child->registerService();
    return child;
}

bool C21YUIService::start(IOService *provider)
{
    if (!provider || accepting_ || !IOService::start(provider)) return false;
    if (!bridge_.open(resources_)) {
        IOService::stop(provider);
        return false;
    }
    setProperty("C21YPanel", "Skyworth-HX83102D");
    setProperty("C21YRenderer", "CPU");
    setProperty("C21YPanelWidth", C21YUI::PanelWidth, 32);
    setProperty("C21YPanelHeight", C21YUI::PanelHeight, 32);
    setProperty("C21YSourceWidth", resources_.sourceWidth, 32);
    setProperty("C21YSourceHeight", resources_.sourceHeight, 32);
    if (resources_.spi) {
        uint8_t desc[640];
        size_t length = 0;
        if (!bridge_.reportDescriptor(desc,sizeof(desc),length) ||
            !setProperty("C21YDigitizerReportDescriptor",desc,static_cast<unsigned>(length))) {
            bridge_.close(0);
            IOService::stop(provider);
            return false;
        }
    }
    resources_ = C21YUI::Handoff{};
    accepting_ = true;
    return true;
}

bool C21YUIService::quiesce()
{
    accepting_ = false;
    return bridge_.close(inputTime_);
}

void C21YUIService::stop(IOService *provider)
{
    if (!quiesce()) {
        // If the HID consumer has already terminated, cancellation can no
        // longer be delivered. Do not leak the retained memory mappings.
        bridge_.revoke();
    }
    IOService::stop(provider);
}

bool C21YUIService::display(IOMemoryMap &m, size_t offset, size_t stride,
                            C21YUI::Format format, uint64_t sequence, bool direct)
{
    return accepting_ && bridge_.swap(m,offset,stride,format,sequence,direct);
}

bool C21YUIService::onTouch(uint64_t time)
{
    if (!accepting_ || time <= inputTime_) return false;
    inputTime_ = time;
    return bridge_.input(time);
}

bool C21YUIService::getDigitizerFeature(uint8_t id,uint8_t *report,size_t size) const
{
    return accepting_ && bridge_.feature(id,report,size);
}

// The provider holds a powered GPU lease for the entire synchronous call.
// Only the ID and read-only capability registers are accessible here.
bool C21YUIService::recordActiveGPU(IOMemoryMap &map)
{
    gpu_=C21YUI::GPUInfo{};
    if (!accepting_ || !C21YUI::kernelMapping(&map,0x100000) ||
        map.getPhysicalAddress()!=0x60000000 || map.getLength()!=0x100000) return false;
    C21YUI::GPUProvider gpu{};
    gpu.context = &map;
    gpu.base = map.getPhysicalAddress();
    gpu.bytes = map.getLength();
    gpu.retainActive = [](void *p) {
        static_cast<IOMemoryMap *>(p)->retain();
        return true;
    };
    gpu.release = [](void *p) { static_cast<IOMemoryMap *>(p)->release(); };
    gpu.read32 = [](void *p,uint32_t offset,uint32_t *value) {
        if (!value || (offset!=0 && offset!=0x18 && offset!=0x1c &&
                       offset!=0x14 && offset!=0xa0 && offset!=0xa4 &&
                       offset!=0x100 && offset!=0x104 && offset!=0x110 &&
                       offset!=0x114 && offset!=0x120 && offset!=0x124)) return false;
        const auto regs = C21YUI::registers(*static_cast<IOMemoryMap *>(p));
        *value = regs.read(regs.context,offset);
        return true;
    };
    C21YUI::GPUInfo info{};
    if (!C21YUI::describeG52(gpu,info)) return false;
    gpu_=info;
    setProperty("C21YMMUFeatures",info.mmu,32);
    setProperty("C21YThreadLimit",info.threadLimit,32);
    setProperty("C21YWorkgroupLimit",info.workgroupLimit,32);
    setProperty("C21YTilerMask",info.tilerMask,64);
    setProperty("C21YL2Mask",info.l2Mask,64);
    setProperty("C21YGpuId",info.id,32);
    setProperty("C21YAddressSpaces",info.addressSpaces,32);
    setProperty("C21YJobSlots",info.jobSlots,32);
    setProperty("C21YShaderMask",info.shaderMask,64);
    return true;
}
#endif
