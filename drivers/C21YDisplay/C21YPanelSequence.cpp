// SPDX-License-Identifier: GPL-2.0-only
#include "../C21YUI/Skyworth.hpp"
#include "../C21YUI/HimaxSPI.hpp"

#ifdef C21Y_SEQUENCE_SELF_TEST
#include <cassert>
#include <cstdio>

struct Spy {
    unsigned packets = 0;
    unsigned lastPacket = 0;
    bool fail = false;
    bool video = false;
    bool down = false;
    bool supply = false;
};
int main()
{
    using namespace C21YDisplay;
    unsigned biasWrites = 0;
    const auto biasWrite = [](void *x, uint8_t reg, uint8_t val) {
        auto &writes = *static_cast<unsigned *>(x);
        assert(val == 0x14 && reg == writes);
        ++writes;
        return true;
    };
    assert(!programSM5109(biasWrite, &biasWrites, 3900) && biasWrites == 0);
    assert(programSM5109(biasWrite, &biasWrites, 6000) && biasWrites == 2);
    unsigned phase = 0;
    const DphyGlobal phy{
        &phase,
        [](void *x, bool enabled) { assert(enabled && (*static_cast<unsigned *>(x))++ == 0); },
        [](void *x, bool down) { assert(!down && (*static_cast<unsigned *>(x))++ == 1); },
        [](void *x, unsigned us) { assert(us == 100 && (*static_cast<unsigned *>(x))++ == 2); }
    };
    assert(startDphyGlobal(phy) && phase == 3);
    std::puts("PASS: Skyworth SM5109 bias writes and SharkL5Pro PHY power sequence");
    Spy spy{};
    Platform p{
        &spy,
        [](void *x, Signal signal, bool level) {
            auto &s = *static_cast<Spy *>(x);
            if (signal == Signal::Supply) s.supply = level;
            if (signal == Signal::Backlight && level) assert(s.video);
            return true;
        },
        [](void *, unsigned) {},
        [](void *, unsigned millivolts) { return millivolts == 6000; },
        [](void *, unsigned a, unsigned b, unsigned c) { return a == 4 && b == 590000 && c == 20000; },
        [](void *x, const uint8_t *v, size_t n) {
            auto &s = *static_cast<Spy *>(x);
            assert(n);
            ++s.packets;
            s.lastPacket = v[0];
            return !s.fail;
        },
        [](void *x, const C21YDpu::R4p0Mode &mode) {
            auto &s = *static_cast<Spy *>(x);
            assert(s.lastPacket == 0x29);
            assert(mode.panelSize == 0x064002d0 && mode.dpiHorizontal == 0x01201204 && mode.dpiVertical == 0x02a02402);
            s.video = true;
            return true;
        },
        [](void *x) { static_cast<Spy *>(x)->down = true; }
    };
    assert(prepareSkyworth(p) && spy.packets == 40 && spy.video && spy.supply);
    const uint8_t bad[] = {0x39, 0, 0, 2, 0x11};
    assert(!sendGenericSequence(p, bad, sizeof(bad)) && spy.packets == 40);
    spy = Spy{};
    spy.fail = true;
    assert(!prepareSkyworth(p) && spy.down && !spy.supply && !spy.video && spy.packets == 1);
    uint8_t report[56]{};
    assert(C21YHimax::readRegister([](void *, const uint8_t *cmd, size_t length, uint8_t *, size_t rx) {
        return length == 3 && cmd[0] == 0xf3 && cmd[1] == 0x30 && cmd[2] == 0 && rx == 56;
    }, nullptr, 0x30, report, sizeof(report)));
    struct MockGPIO {
        uint32_t registers[0x800 / 4]{};
        bool locked = false;
    } gpio;
    SkyworthGPIO pins{
        &gpio,
        [](void *x, uint32_t offset) {
            auto &g = *static_cast<MockGPIO *>(x);
            assert(g.locked && offset < 0x800 && offset % 4 == 0);
            return g.registers[offset / 4];
        },
        [](void *x, uint32_t offset, uint32_t value) {
            auto &g = *static_cast<MockGPIO *>(x);
            assert(g.locked && offset < 0x800 && offset % 4 == 0);
            g.registers[offset / 4] = value;
        },
        [](void *x) -> uintptr_t {
            auto &g = *static_cast<MockGPIO *>(x);
            assert(!g.locked);
            g.locked = true;
            return 42;
        },
        [](void *x, uintptr_t state) {
            auto &g = *static_cast<MockGPIO *>(x);
            assert(g.locked && state == 42);
            g.locked = false;
        }
    };
    gpio.registers[0x428 / 4] = 0xff;
    assert(setSkyworthGPIO(pins, Signal::PositiveBias, true));
    assert(setSkyworthGPIO(pins, Signal::NegativeBias, true));
    assert(setSkyworthGPIO(pins, Signal::PositiveBias, false));
    assert(setSkyworthGPIO(pins, Signal::Reset, true));
    assert(!setSkyworthGPIO(pins, Signal::Supply, true));
    assert(gpio.registers[0x400 / 4] == 0x20 && gpio.registers[0x404 / 4] == 0x30);
    assert(gpio.registers[0x408 / 4] == 0x30 && gpio.registers[0x428 / 4] == 0xcf);
    assert(gpio.registers[0x180 / 4] == 0x04 && !gpio.locked);
    uint8_t frame[4];
    const uint8_t payload[] = {0x12, 0x34};
    const auto transmit = [](void *, const uint8_t *bytes, size_t size) {
        return size == 4 && bytes[0] == 0xf2 && bytes[1] == 0x31 &&
               bytes[2] == 0x12 && bytes[3] == 0x34;
    };
    assert(C21YHimax::writeRegister(transmit, nullptr, 0x31, payload, sizeof(payload), frame, sizeof(frame)));
    assert(!C21YHimax::writeRegister(transmit, nullptr, 0x31, payload, sizeof(payload), frame, sizeof(frame) - 1));
    std::puts("PASS: Skyworth GPIO bank mapping and Himax SPI write framing");
    struct MockDpu {
        uint32_t registers[0x200 / 4] = {};
        unsigned writes = 0;
        uint32_t finalRegister = 0;
    } dpu;
    C21YDpu::RegisterIO mmio{
        &dpu,
        [](void *x, uint32_t off) { return static_cast<MockDpu *>(x)->registers[off / 4]; },
        [](void *x, uint32_t off, uint32_t value) {
            auto &m = *static_cast<MockDpu *>(x);
            assert(off < 0x200 && off % 4 == 0);
            m.registers[off / 4] = value;
            m.finalRegister = off;
            ++m.writes;
        }
    };
    C21YDpu::R4p0Mode mode = {0, 0, 0};
    assert(C21YDpu::encodeMode(C21YDpu::skyworthMode, mode));
    dpu.registers[0x14 / 4] = 1;
    assert(!C21YDpu::startSolidScanout(mmio, mode, 0xff224466) && !dpu.writes);
    dpu.registers[0x14 / 4] = 0;
    assert(C21YDpu::startSolidScanout(mmio, mode, 0xff224466));
    assert(dpu.registers[0x58 / 4] == 0xff224466);
    assert(dpu.registers[0x40 / 4] == 0x2005 && dpu.registers[0x20 / 4] == mode.panelSize);
    assert(dpu.finalRegister == 4 && (dpu.registers[1] & 1));
    const unsigned writes = dpu.writes;
    assert(!C21YDpu::startSolidScanout(mmio, mode, 0) && dpu.writes == writes);
    spy = Spy{};
    uint32_t mappedDpu[0x200 / 4]{};
    MappedSkyworth mapped{
        gpio.registers, sizeof(gpio.registers), mappedDpu, 0x1fc, 0xff112233, p,
        [](void *) -> uintptr_t { return 9; },
        [](void *, uintptr_t token) { assert(token == 9); }
    };
    assert(!startMappedSkyworth(mapped) && !spy.supply && !spy.packets);
    mapped.dpuBytes = sizeof(mappedDpu);
    mappedDpu[0x14 / 4] = 1;
    assert(!startMappedSkyworth(mapped) && !spy.supply && !spy.packets);
    mappedDpu[0x14 / 4] = 0;
    assert(startMappedSkyworth(mapped) && spy.supply && spy.packets == 40);
    assert((gpio.registers[0x400 / 4] & 0x30) == 0x30);
    assert(mappedDpu[1] == 1 && mappedDpu[0x58 / 4] == 0xff112233);
    struct FakeMap {
        uint64_t physical;
        uint32_t *address;
        size_t length;
        unsigned releases;
        uint64_t getPhysicalAddress() const { return physical; }
        uintptr_t getVirtualAddress() const { return reinterpret_cast<uintptr_t>(address); }
        size_t getLength() const { return length; }
        void release() { ++releases; }
    } gpioMap{0x32070000, gpio.registers, sizeof(gpio.registers), 0},
      dpuMap{0x20400000, mappedDpu, sizeof(mappedDpu), 0};
    struct FakeProvider {
        FakeMap *map;
        int getResources() const { return 0; }
        FakeMap *mapDeviceMemoryWithIndex(unsigned index, uint32_t options)
        {
            assert(index == 0 && options == 42);
            return map;
        }
    } gpioProvider{&gpioMap}, dpuProvider{&dpuMap};
    {
        SkyworthMappings<FakeMap> maps;
        assert(!maps.attach(gpioProvider, dpuProvider, 0, 0, 42));
        assert(gpioMap.releases == 1 && dpuMap.releases == 1);
        dpuMap.physical = 0x20300000;
        assert(maps.attach(gpioProvider, dpuProvider, 0, 0, 42));
        assert(!maps.attach(gpioProvider, dpuProvider, 0, 0, 42));
        mappedDpu[1] = 0;
        spy = Spy{};
        assert(maps.start(p, mapped.lockGPIO, mapped.unlockGPIO, 0xff556677));
        assert(mappedDpu[0x58 / 4] == 0xff556677);
    }
    assert(gpioMap.releases == 2 && dpuMap.releases == 2);
    std::puts("PASS: Skyworth provider mapping ownership and physical-address validation");
    std::puts("PASS: Skyworth panel sequence drives GPIO and DPU register windows");
    std::puts("PASS: DPU r4p0 palette scanout and active/secure controller guards");
    std::puts("PASS: Skyworth command ordering and rollback, Himax SPI read framing");
}
#endif

