#pragma once
#include <stdint.h>
#include <stddef.h>

namespace C21YUI {
constexpr uint32_t PanelWidth = 720, PanelHeight = 1600;
constexpr unsigned Slots = 10;
enum class Format { BGRA8888, RGBA8888 };
struct Surface {
    const uint32_t *pixels;
    size_t bytes, pitchBytes;
    uint32_t width, height;
    Format format;
};
// Only an acquired, CPU-writable non-secure back buffer may be supplied.
// The owner flushes caches and schedules the actual swap on commit.
struct Buffer {
    uint32_t *pixels;
    size_t bytes, pitchBytes;
    Format format;
};
struct View { uint32_t x, y, width, height, logicalWidth, logicalHeight; };
enum class Phase { Begin, Move, End, Cancel };
struct Finger { uint32_t slot, x, y, width; Phase phase; };
struct TouchFrame { uint64_t timestamp; unsigned count; Finger fingers[Slots]; };
struct Providers {
    void *context;
    bool (*acquire)(void *, Buffer *);
    // On failure the buffer remains acquired and must be released.
    bool (*commit)(void *, const Buffer *, uint64_t vsync);
    void (*release)(void *, const Buffer *);
    // SPI2, CS0, mode 3. The provider owns clocks, IRQ, firmware and CS.
    bool (*spiRead)(void *, const uint8_t *, size_t, uint8_t *, size_t);
    // Synchronous copy. Failure means that none of this report was delivered.
    bool (*submitContacts)(void *, const TouchFrame *);
};
struct State {
    Providers io;
    View view;
    uint64_t lastVsync, lastTouch;
    uint16_t live, ignored;
    Finger previous[Slots];
    bool configured, displayed;
};
// Serialize calls on the board work loop. The owner must zero-initialize State.
bool configure(State &, const Providers &, uint32_t width, uint32_t height);
bool present(State &, const Surface &, uint64_t vsync);
bool receiveHimax(State &, uint64_t timestamp);
bool cancelTouches(State &, uint64_t timestamp);
bool detach(State &, uint64_t timestamp);

struct GPUInfo {
    uint32_t id, addressSpaces, jobSlots;
    uint64_t shaderMask;
    uint32_t mmu,threadLimit,workgroupLimit;
    uint64_t tilerMask,l2Mask;
};
struct GPUProvider {
    void *context;
    uint64_t base, bytes;
    // Retains an already powered, mapped device. Never powers it on implicitly.
    bool (*retainActive)(void *);
    void (*release)(void *);
    bool (*read32)(void *, uint32_t, uint32_t *);
};
bool describeG52(const GPUProvider &, GPUInfo &);
} // namespace C21YUI
