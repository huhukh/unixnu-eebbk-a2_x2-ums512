// SPDX-License-Identifier: GPL-2.0-only
#if defined(KERNEL) && __has_include(<IOKit/hid/IOHIDDevice.h>)
#define C21Y_HAS_HID_DEVICE 1
#include <IOKit/hid/IOHIDDevice.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSData.h>

class C21YTouchDevice final : public IOHIDDevice {
    OSDeclareDefaultStructors(C21YTouchDevice)
    uint8_t descriptor_[640]{};
    size_t length_=0;
public:
    bool configureDescriptor(C21YUIService &ui) {
        auto *data=OSDynamicCast(OSData,ui.getProperty("C21YDigitizerReportDescriptor"));
        if (!data || !data->getLength() || data->getLength()>sizeof(descriptor_)) return false;
        length_=data->getLength();
        auto *p=static_cast<const uint8_t *>(data->getBytesNoCopy());
        for (size_t i=0;i<length_;++i) descriptor_[i]=p[i];
        return true;
    }
    OSString *newTransportString() const override { return OSString::withCString("SPI"); }
    OSString *newProductString() const override { return OSString::withCString("Skyworth HX83102D"); }
    IOReturn newReportDescriptor(IOMemoryDescriptor **out) const override {
        if (!out || !length_) return kIOReturnBadArgument;
        *out=IOBufferMemoryDescriptor::withBytes(descriptor_,length_,kIODirectionOut);
        return *out?kIOReturnSuccess:kIOReturnNoMemory;
    }
    using IOHIDDevice::getReport;
    IOReturn getReport(IOMemoryDescriptor *report, IOHIDReportType type,
                       IOOptionBits options) override {
        if (type!=kIOHIDReportTypeFeature || (options&255)!=2) return kIOReturnUnsupported;
        uint8_t bytes[]={2,C21YUI::Slots};
        if (!report || report->getLength()<sizeof(bytes)) return kIOReturnBadArgument;
        return report->writeBytes(0,bytes,sizeof(bytes))==sizeof(bytes)?
            kIOReturnSuccess:kIOReturnError;
    }
    bool submit(const uint8_t *data,size_t size) {
        if (!data || size!=C21YUI::InputBytes || data[0]!=1 || isInactive()) return false;
        auto *m=IOBufferMemoryDescriptor::withBytes(data,size,kIODirectionOut);
        if (!m) return false;
        const IOReturn status=handleReport(m,kIOHIDReportTypeInput,0);
        m->release();
        return status==kIOReturnSuccess;
    }
};
OSDefineMetaClassAndStructors(C21YTouchDevice, IOHIDDevice)
#endif
