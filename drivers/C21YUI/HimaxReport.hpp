#pragma once
#include <stddef.h>
#include <stdint.h>

namespace C21YHimax {
constexpr size_t kSlots = 10;
constexpr size_t kCoordinateBytes = 4 * kSlots;
constexpr size_t kCountOffset = kCoordinateBytes + ((kSlots + 3) / 4) * 4;
constexpr size_t kReportBytes = kCountOffset + 4;

struct Contact {
    uint16_t x, y;
    uint8_t width;
    bool active;
};

struct Report {
    Contact contacts[kSlots] = {};
    uint8_t count = 0;
};

// HX83102D normal coordinates only. SPI, diagnostic reports and HID are handled by callers.
inline bool decode(const uint8_t *bytes, size_t length, Report &out)
{
    if (!bytes || length != kReportBytes) {
        return false;
    }
    unsigned sum = 0;
    bool nonzero = false;
    for (size_t i = 0; i < length; ++i) {
        sum += bytes[i];
        nonzero |= bytes[i] != 0;
    }
    const unsigned selector = bytes[kCountOffset] >> 4;
    if (!nonzero || (sum & 0xff) || (selector != 0 && selector != 0xf)) {
        return false;
    }
    Report result{};
    const uint8_t declared = bytes[kCountOffset] == 0xff ? 0 : bytes[kCountOffset] & 0xf;
    if (declared > kSlots) {
        return false;
    }
    if (declared != 0) {
        for (size_t slot = 0; slot < kSlots; ++slot) {
            const size_t index = slot * 4;
            const auto x = static_cast<uint16_t>((bytes[index] << 8) | bytes[index + 1]);
            const auto y = static_cast<uint16_t>((bytes[index + 2] << 8) | bytes[index + 3]);
            if (x <= 719 && y <= 1599) {
                result.contacts[slot] = {x, y, bytes[kCoordinateBytes + slot], true};
                ++result.count;
            }
        }
    }
    if (result.count != declared) {
        return false;
    }
    out = result;
    return true;
}
} // namespace C21YHimax
