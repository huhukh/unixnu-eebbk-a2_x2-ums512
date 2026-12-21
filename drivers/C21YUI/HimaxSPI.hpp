// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include <stdint.h>
#include <stddef.h>
namespace C21YHimax {
using SpiRead = bool (*)(void *, const uint8_t *, size_t, uint8_t *, size_t);

// Adapter must keep chip select asserted across command and receive phases.
inline bool readRegister(SpiRead transaction, void *context, uint8_t reg, uint8_t *data, size_t size)
{
    if (!transaction || !data || !size || size > 128) return false;
    const uint8_t command[] = {0xf3, reg, 0};
    return transaction(context, command, sizeof(command), data, size);
}
using SpiWrite = bool (*)(void *, const uint8_t *, size_t);

// The SPI provider must transmit both the header and payload under one CS.
// Caller-owned scratch space supports firmware chunks without a kernel stack buffer.
inline bool writeRegister(SpiWrite transaction, void *context, uint8_t reg,
                   const uint8_t *data, size_t size, uint8_t *scratch, size_t capacity)
{
    if (!transaction || !scratch || capacity < 2 || size > capacity - 2 ||
        (size && !data)) return false;
    for (size_t i = 0; i < size; ++i) scratch[i + 2] = data[i];
    scratch[0] = 0xf2;
    scratch[1] = reg;
    return transaction(context, scratch, size + 2);
}
} // namespace C21YHimax

