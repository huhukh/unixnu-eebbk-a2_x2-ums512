#pragma once
#include "PanelPlatform.hpp"
// SPDX-License-Identifier: GPL-2.0-only
// Skyworth command payloads and timings are from Realme's C21Y Android R kernel source.
// Platform owns clock, PHY, GPIO and regulator operations; no hardware is mapped by this file.
#include <stdint.h>
#if defined(KERNEL)
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOService.h>
#endif

namespace C21YDpu {
struct Timing {
    uint32_t activeWidth, activeHeight;
    uint32_t hSync, hBackPorch, hFrontPorch;
    uint32_t vSync, vBackPorch, vFrontPorch;
    uint32_t pixelClockHz;
};



constexpr Timing skyworthMode{720, 1600, 4, 18, 18, 2, 36, 42, 76800000};

inline bool encodeMode(const Timing &mode, R4p0Mode &registers)
{
    if (!mode.activeWidth || mode.activeWidth > 0xffff ||
        !mode.activeHeight || mode.activeHeight > 0xffff ||
        !mode.hSync || mode.hSync > 0xff ||
        !mode.vSync || mode.vSync > 0xff ||
        mode.hBackPorch > 0xfff || mode.hFrontPorch > 0xfff ||
        mode.vBackPorch > 0xfff || mode.vFrontPorch > 0xfff ||
        mode.vSync + mode.vBackPorch < 32 || !mode.pixelClockHz) {
        return false;
    }
    registers.panelSize = (mode.activeHeight << 16) | mode.activeWidth;
    registers.dpiHorizontal = (mode.hFrontPorch << 20) | (mode.hBackPorch << 8) | mode.hSync;
    registers.dpiVertical = (mode.vFrontPorch << 20) | (mode.vBackPorch << 8) | mode.vSync;
    return true;
}
// Register access is supplied by the platform after clocks and DSI are ready.
// A palette-only layer permits scanout bring-up before allocating a DMA buffer.
struct RegisterIO {
    void *context;
    uint32_t (*read)(void *, uint32_t);
    void (*write)(void *, uint32_t, uint32_t);
};

bool startSolidScanout(const RegisterIO &io, const R4p0Mode &mode, uint32_t color)
{
    constexpr uint32_t control = 0x004;
    constexpr uint32_t secure = 0x014;
    constexpr uint32_t panelSize = 0x020;
    constexpr uint32_t blendSize = 0x024;
    constexpr uint32_t background = 0x02c;
    constexpr uint32_t layer0 = 0x030;
    constexpr uint32_t layerStride = 0x030;
    constexpr uint32_t layerControl = 0x010;
    constexpr uint32_t dpiControl = 0x1f0;
    constexpr uint32_t run = 1;
    if (!io.read || !io.write || !mode.panelSize || !mode.dpiHorizontal || !mode.dpiVertical) {
        return false;
    }
    const uint32_t status = io.read(io.context, control);
    if ((status & run) || io.read(io.context, secure)) {
        return false;
    }

    for (uint32_t layer = 0; layer < 8; ++layer) {
        io.write(io.context, layer0 + layer * layerStride + layerControl, 0);
    }
    io.write(io.context, panelSize, mode.panelSize);
    io.write(io.context, blendSize, mode.panelSize);
    io.write(io.context, background, 0);
    io.write(io.context, dpiControl, io.read(io.context, dpiControl) | (1U << 16));
    io.write(io.context, 0x1f4, mode.dpiHorizontal);
    io.write(io.context, 0x1f8, mode.dpiVertical);
    io.write(io.context, layer0 + 0x14, mode.panelSize);
    io.write(io.context, layer0 + 0x1c, 0);
    io.write(io.context, layer0 + 0x20, 0xff);
    io.write(io.context, layer0 + 0x28, color);
    io.write(io.context, layer0 + 0x2c, 0);
    io.write(io.context, layer0 + layerControl, 0x2005);
    io.write(io.context, control, status | run);
    return true;
}

} // namespace C21YDpu


#include <stddef.h>
#include <stdint.h>

namespace C21YDisplay {



// Register layout: sprd,sharkl5-gpio in the C21Y stock DTB at 0x32070000.
// The caller must map the controller, configure pinmux and share this lock
// with every user of the GPIO bank.
struct SkyworthGPIO {
    void *context;
    uint32_t (*read)(void *, uint32_t);
    void (*write)(void *, uint32_t, uint32_t);
    uintptr_t (*lock)(void *);
    void (*unlock)(void *, uintptr_t);
};

bool setSkyworthGPIO(const SkyworthGPIO &io, Signal signal, bool high)
{
    if (!io.read || !io.write || !io.lock || !io.unlock) return false;

    unsigned pin;
    switch (signal) {
    case Signal::PositiveBias: pin = 132; break;
    case Signal::NegativeBias: pin = 133; break;
    case Signal::Reset: pin = 50; break;
    default: return false;
    }

    const uint32_t bank = (pin / 16) * 0x80;
    const uint32_t mask = 1U << (pin % 16);
    const uintptr_t state = io.lock(io.context);
    const auto update = [&](uint32_t reg, bool set) {
        const uint32_t value = io.read(io.context, bank + reg);
        io.write(io.context, bank + reg, set ? value | mask : value & ~mask);
    };
    update(0x04, true);  // DMSK
    update(0x08, true);  // DIR
    update(0x28, false); // INEN
    update(0x00, high);  // DATA
    io.unlock(io.context, state);
    return true;
}



// The caller supplies a byte-data transaction to the stock panel bias device.
using BiasWrite = bool (*)(void *, uint8_t reg, uint8_t value);

bool programSM5109(BiasWrite write, void *context, unsigned millivolts)
{
    if (!write || millivolts < 4000 || millivolts > 6000 || millivolts % 100)
        return false;
    const uint8_t setting = static_cast<uint8_t>((millivolts - 4000) / 100);
    return write(context, 0x00, setting) && write(context, 0x01, setting);
}

// Stock SharkL5Pro uses separate named syscon fields. The provider must
// implement each field update as a serialized read-modify-write.
struct DphyGlobal {
    void *context;
    void (*setClockGate)(void *, bool);
    void (*setPowerDown)(void *, bool);
    void (*delayMicroseconds)(void *, unsigned);
};

bool startDphyGlobal(const DphyGlobal &io)
{
    if (!io.setClockGate || !io.setPowerDown || !io.delayMicroseconds) return false;
    io.setClockGate(io.context, true);
    io.setPowerDown(io.context, false);
    io.delayMicroseconds(io.context, 100);
    return true;
}

static const uint8_t kSkyworthInit[] = {
    0x39, 0x00, 0x00, 0x04, 0xb9, 0x83, 0x10, 0x2d,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x00,
    0x39, 0x00, 0x00, 0x1e, 0xe7, 0xff, 0x10, 0x02, 0x02, 0x3b, 0x3b, 0x11, 0x11, 0x1c, 0x28, 0x13, 0x81, 0x13, 0x80, 0x32, 0x32, 0x00, 0x00, 0x00, 0x00, 0x17, 0x10, 0x68, 0x10, 0x10, 0x1d, 0xb9, 0x23, 0xb9,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x01,
    0x39, 0x00, 0x00, 0x08, 0xe7, 0x02, 0x32, 0x01, 0x64, 0x10, 0x36, 0x11,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x02,
    0x39, 0x00, 0x00, 0x14, 0xe7, 0x01, 0x04, 0x00, 0x00, 0x01, 0x01, 0x03, 0x00, 0x02, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x00,
    0x39, 0x00, 0x00, 0x0f, 0xb4, 0x4a, 0x52, 0x4a, 0x52, 0x45, 0x44, 0x45, 0x44, 0x03, 0xff, 0x03, 0x03, 0x00, 0xff,
    0x39, 0x00, 0x00, 0x0c, 0xc0, 0x30, 0x30, 0x00, 0x00, 0x19, 0x42, 0x00, 0x08, 0x00, 0x1a, 0x1b,
    0x39, 0x00, 0x00, 0x0c, 0xb1, 0x22, 0x22, 0x31, 0x31, 0x00, 0x11, 0x07, 0x19, 0x0d, 0x0d, 0x0d,
    0x39, 0x00, 0x00, 0x0f, 0xb2, 0x00, 0x00, 0x06, 0x40, 0x00, 0x0e, 0xee, 0x34, 0x11, 0x00, 0x00, 0x01, 0x84, 0xe1,
    0x39, 0x00, 0x00, 0x02, 0xcc, 0x02,
    0x39, 0x00, 0x00, 0x27, 0xd3, 0x04, 0x04, 0x01, 0x01, 0x00, 0x0c, 0x0c, 0x13, 0x00, 0x23, 0x32, 0x08, 0x08, 0x00, 0x00, 0x32, 0x10, 0x0f, 0x00, 0x0f, 0x54, 0x15, 0xa8, 0x05, 0xa8, 0x32, 0x10, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x20,
    0x39, 0x00, 0x00, 0x2d, 0xd5, 0x18, 0x18, 0x3b, 0x3b, 0x3b, 0x3b, 0x21, 0x20, 0x3a, 0x3a, 0x19, 0x19, 0x19, 0x19, 0x19, 0x19, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x03, 0x02, 0x01, 0x00, 0x3a, 0x3a, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18,
    0x39, 0x00, 0x00, 0x2d, 0xd6, 0x18, 0x18, 0x3b, 0x3b, 0x3b, 0x3b, 0x20, 0x21, 0x19, 0x19, 0x3a, 0x3a, 0x19, 0x19, 0x19, 0x19, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00, 0x01, 0x02, 0x03, 0x3a, 0x3a, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18,
    0x39, 0x00, 0x00, 0x0d, 0xd8, 0x2a, 0xaf, 0xeb, 0xe8, 0x00, 0x00, 0x2a, 0xaf, 0xeb, 0xe8, 0x00, 0x00,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x01,
    0x39, 0x00, 0x00, 0x0d, 0xd8, 0x2b, 0xff, 0xff, 0xf8, 0x00, 0x00, 0x2b, 0xff, 0xff, 0xf8, 0x00, 0x00,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x02,
    0x39, 0x00, 0x00, 0x0d, 0xd8, 0x2b, 0xff, 0xff, 0xf8, 0x00, 0x00, 0x2b, 0xff, 0xff, 0xf8, 0x00, 0x00,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x03,
    0x39, 0x00, 0x00, 0x19, 0xd8, 0x2a, 0xfa, 0xaa, 0xb8, 0x00, 0x00, 0x2a, 0xfa, 0xaa, 0xb8, 0x00, 0x00, 0x2b, 0xff, 0xff, 0xf8, 0x00, 0x00, 0x2b, 0xff, 0xff, 0xf8, 0x00, 0x00,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x00,
    0x39, 0x00, 0x00, 0x2f, 0xe0, 0x00, 0x09, 0x18, 0x23, 0x2c, 0x54, 0x6f, 0x77, 0x7f, 0x7c, 0x95, 0x9b, 0xa0, 0xaf, 0xad, 0xb4, 0xbc, 0xce, 0xcb, 0x64, 0x6b, 0x75, 0x7f, 0x00, 0x09, 0x18, 0x23, 0x2c, 0x54, 0x6f, 0x77, 0x7f, 0x7c, 0x95, 0x9b, 0xa0, 0xaf, 0xad, 0xb4, 0xbc, 0xce, 0xcb, 0x64, 0x6b, 0x75, 0x7f,
    0x39, 0x00, 0x00, 0x14, 0xba, 0x70, 0x23, 0xa8, 0x83, 0xb2, 0xc0, 0xc0, 0x01, 0x10, 0x00, 0x00, 0x00, 0x0d, 0x3d, 0x82, 0x77, 0x04, 0x01, 0x00,
    0x39, 0x00, 0x00, 0x08, 0xbf, 0xfc, 0x00, 0x04, 0x9e, 0xf6, 0x00, 0x49,
    0x39, 0x00, 0x00, 0x06, 0xcb, 0x00, 0x13, 0x00, 0x02, 0x85,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x01,
    0x39, 0x00, 0x00, 0x02, 0xcb, 0x01,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x02,
    0x39, 0x00, 0x00, 0x09, 0xb4, 0x42, 0x00, 0x33, 0x00, 0x33, 0x88, 0xb3, 0x00,
    0x39, 0x00, 0x00, 0x04, 0xb1, 0x7f, 0x03, 0xf5,
    0x39, 0x00, 0x00, 0x02, 0xbd, 0x00,
    0x39, 0x00, 0x00, 0x05, 0xc9, 0x04, 0x07, 0x40, 0x01,
    0x39, 0x00, 0x00, 0x03, 0x51, 0x00, 0x00,
    0x39, 0x00, 0x00, 0x02, 0x53, 0x24,
    0x39, 0x00, 0x00, 0x02, 0x35, 0x00,
    0x39, 0x78, 0x00, 0x01, 0x11,
    0x39, 0x32, 0x00, 0x01, 0x29,
};

bool sendGenericSequence(const Platform &platform, const uint8_t *data, size_t size)
{
    // Validate the complete stream before transmitting any commands.
    for (size_t offset = 0; offset < size;) {
        if (size - offset < 4) return false;
        const size_t count = (static_cast<size_t>(data[offset + 2]) << 8) | data[offset + 3];
        if (!count || count > size - offset - 4) return false;
        offset += 4 + count;
    }
    for (size_t offset = 0; offset < size;) {
        const unsigned waitMs = data[offset + 1];
        const size_t count = (static_cast<size_t>(data[offset + 2]) << 8) | data[offset + 3];
        if (!platform.genericWrite(platform.context, data + offset + 4, count)) return false;
        if (waitMs) platform.delay(platform.context, waitMs);
        offset += 4 + count;
    }
    return true;
}

static void powerDown(const Platform &p)
{
    p.set(p.context, Signal::Backlight, false);
    p.stopVideoAndLink(p.context);
    p.set(p.context, Signal::Reset, false);
    p.delay(p.context, 5);
    p.set(p.context, Signal::NegativeBias, false);
    p.set(p.context, Signal::PositiveBias, false);
    p.set(p.context, Signal::Supply, false);
}

using ScanoutStart = bool (*)(void *,const C21YDpu::R4p0Mode &);
static bool enablePanel(const Platform &p, ScanoutStart scanout, void *ctx)
{
    if (!p.set(p.context, Signal::Supply, true) ||
        !p.set(p.context, Signal::PositiveBias, true)) return false;
    p.delay(p.context, 5);
    if (!p.set(p.context, Signal::NegativeBias, true)) return false;
    p.delay(p.context, 12);
    if (!p.setBiasMillivolts(p.context, 6000) ||
        !p.set(p.context, Signal::Reset, true)) return false;
    p.delay(p.context, 5);
    if (!p.set(p.context, Signal::Reset, false)) return false;
    p.delay(p.context, 5);
    if (!p.set(p.context, Signal::Reset, true)) return false;
    p.delay(p.context, 20);
    C21YDpu::R4p0Mode mode = {0, 0, 0};
    return C21YDpu::encodeMode(C21YDpu::skyworthMode, mode) &&
           sendGenericSequence(p, kSkyworthInit, sizeof(kSkyworthInit)) &&
           p.startVideo(p.context, mode) && (!scanout || scanout(ctx,mode)) &&
           p.set(p.context, Signal::Backlight, true);
}

bool prepareSkyworthWithScanout(const Platform &platform, ScanoutStart scanout, void *ctx)
{
    if (!platform.set || !platform.delay || !platform.setBiasMillivolts || !platform.prepareLink ||
        !platform.genericWrite || !platform.startVideo || !platform.stopVideoAndLink) return false;
    if (platform.prepareLink(platform.context, 4, 590000, 20000) && enablePanel(platform,scanout,ctx)) return true;
    powerDown(platform);
    return false;
}

bool prepareSkyworth(const Platform &platform)
{
    return prepareSkyworthWithScanout(platform,nullptr,nullptr);
}

// The device owner must hold both uncached mappings through the lifetime of
// the display and serialize startup with any other user of the same registers.
struct MappedSkyworth {
    volatile uint32_t *gpio;
    size_t gpioBytes;
    volatile uint32_t *dpu;
    size_t dpuBytes;
    uint32_t color;
    Platform linkAndPower;
    uintptr_t (*lockGPIO)(void *);
    void (*unlockGPIO)(void *, uintptr_t);
};

bool startMappedSkyworth(MappedSkyworth &board)
{
    const Platform &services = board.linkAndPower;
    if (!board.gpio || board.gpioBytes < 0x42c || !board.dpu ||
        board.dpuBytes < 0x200 ||
        (reinterpret_cast<uintptr_t>(board.gpio) % alignof(uint32_t)) ||
        (reinterpret_cast<uintptr_t>(board.dpu) % alignof(uint32_t)) ||
        !board.lockGPIO || !board.unlockGPIO || !services.set || !services.delay ||
        !services.setBiasMillivolts || !services.prepareLink || !services.genericWrite ||
        !services.startVideo || !services.stopVideoAndLink) return false;

    if ((board.dpu[0x04 / 4] & 1) || board.dpu[0x14 / 4]) return false;

    const Platform panel{
        &board,
        [](void *context, Signal signal, bool high) {
            auto &b = *static_cast<MappedSkyworth *>(context);
            if (signal == Signal::Supply || signal == Signal::Backlight)
                return b.linkAndPower.set(b.linkAndPower.context, signal, high);

            const SkyworthGPIO registers{
                context,
                [](void *x, uint32_t offset) {
                    return static_cast<MappedSkyworth *>(x)->gpio[offset / 4];
                },
                [](void *x, uint32_t offset, uint32_t value) {
                    static_cast<MappedSkyworth *>(x)->gpio[offset / 4] = value;
                },
                [](void *x) {
                    auto &m = *static_cast<MappedSkyworth *>(x);
                    return m.lockGPIO(m.linkAndPower.context);
                },
                [](void *x, uintptr_t token) {
                    auto &m = *static_cast<MappedSkyworth *>(x);
                    m.unlockGPIO(m.linkAndPower.context, token);
                }
            };
            return setSkyworthGPIO(registers, signal, high);
        },
        [](void *context, unsigned milliseconds) {
            const auto &p = static_cast<MappedSkyworth *>(context)->linkAndPower;
            p.delay(p.context, milliseconds);
        },
        [](void *context, unsigned millivolts) {
            const auto &p = static_cast<MappedSkyworth *>(context)->linkAndPower;
            return p.setBiasMillivolts(p.context, millivolts);
        },
        [](void *context, unsigned lanes, unsigned bitClock, unsigned escapeClock) {
            const auto &p = static_cast<MappedSkyworth *>(context)->linkAndPower;
            return p.prepareLink(p.context, lanes, bitClock, escapeClock);
        },
        [](void *context, const uint8_t *data, size_t size) {
            const auto &p = static_cast<MappedSkyworth *>(context)->linkAndPower;
            return p.genericWrite(p.context, data, size);
        },
        [](void *context, const C21YDpu::R4p0Mode &mode) {
            auto &b = *static_cast<MappedSkyworth *>(context);
            const C21YDpu::RegisterIO registers{
                context,
                [](void *x, uint32_t offset) {
                    return static_cast<MappedSkyworth *>(x)->dpu[offset / 4];
                },
                [](void *x, uint32_t offset, uint32_t value) {
                    static_cast<MappedSkyworth *>(x)->dpu[offset / 4] = value;
                }
            };
            const auto &p = b.linkAndPower;
            if ((registers.read(context, 0x04) & 1) || registers.read(context, 0x14)) return false;
            return p.startVideo(p.context, mode) &&
                   C21YDpu::startSolidScanout(registers, mode, b.color);
        },
        [](void *context) {
            const auto &p = static_cast<MappedSkyworth *>(context)->linkAndPower;
            p.stopVideoAndLink(p.context);
        }
    };
    return prepareSkyworth(panel);
}

// Owns the retained IOMemoryMaps returned by the GPIO and DPU providers.
template <typename Map>
class SkyworthMappings {
    Map *gpio_ = nullptr;
    Map *dpu_ = nullptr;

    static bool valid(Map *map, uint64_t physical, size_t minimum)
    {
        return map && map->getPhysicalAddress() == physical && map->getLength() >= minimum &&
               map->getVirtualAddress() && map->getVirtualAddress() % alignof(uint32_t) == 0;
    }

public:
    SkyworthMappings() = default;
    SkyworthMappings(const SkyworthMappings &) = delete;
    SkyworthMappings &operator=(const SkyworthMappings &) = delete;

    ~SkyworthMappings()
    {
        if (dpu_) dpu_->release();
        if (gpio_) gpio_->release();
    }

    template <typename Provider>
    bool attach(Provider &gpio, Provider &dpu, unsigned gpioIndex, unsigned dpuIndex,
                uint32_t options)
    {
        if (gpio_ || dpu_) return false;
        if (gpio.getResources() != 0 || dpu.getResources() != 0) return false;
        Map *gpioMap = gpio.mapDeviceMemoryWithIndex(gpioIndex, options);
        if (!valid(gpioMap, 0x32070000, 0x42c)) {
            if (gpioMap) gpioMap->release();
            return false;
        }
        Map *dpuMap = dpu.mapDeviceMemoryWithIndex(dpuIndex, options);
        if (!valid(dpuMap, 0x20300000, 0x200)) {
            if (dpuMap) dpuMap->release();
            gpioMap->release();
            return false;
        }
        gpio_ = gpioMap;
        dpu_ = dpuMap;
        return true;
    }

    // Services and their context must remain valid until scanout is stopped.
    // The owner must stop scanout before releasing either mapping.
    bool start(const Platform &services, uintptr_t (*lock)(void *),
               void (*unlock)(void *, uintptr_t), uint32_t color)
    {
        if (!gpio_ || !dpu_) return false;
        MappedSkyworth board{
            reinterpret_cast<volatile uint32_t *>(gpio_->getVirtualAddress()),
            static_cast<size_t>(gpio_->getLength()),
            reinterpret_cast<volatile uint32_t *>(dpu_->getVirtualAddress()),
            static_cast<size_t>(dpu_->getLength()), color, services, lock, unlock
        };
        return startMappedSkyworth(board);
    }
};

#if defined(KERNEL)
bool startSkyworthFromProviders(SkyworthMappings<IOMemoryMap> &maps, IOService &gpio,
                                IOService &dpu, unsigned gpioIndex, unsigned dpuIndex,
                                const Platform &services, uintptr_t (*lock)(void *),
                                void (*unlock)(void *, uintptr_t), uint32_t color)
{
    if (!maps.attach(gpio, dpu, gpioIndex, dpuIndex, kIOMapAnywhere | kIOMapInhibitCache))
        return false;
    return maps.start(services, lock, unlock, color);
}
#endif

} // namespace C21YDisplay

