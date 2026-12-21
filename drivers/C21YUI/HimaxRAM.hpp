// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include <stdint.h>
#include <stddef.h>

namespace C21YUI {
// Only the Skyworth 128 KiB zero-flash image. The provider authenticates the
// immutable image, checks silicon/panel identity and holds the SPI bus.
// No erase, flash program, or caller-controlled destination address.
struct HimaxRAM {
    void *ctx;
    const uint8_t *image;
    size_t length;
    bool (*identifyAndAuthorize)(void *,const uint8_t *,size_t);
    bool (*enterSafeMode)(void *);
    bool (*writeSRAM)(void *,uint32_t,const uint8_t *,size_t);
    bool (*readSRAM)(void *,uint32_t,uint8_t *,size_t);
    bool (*verifyAndStart)(void *);
    bool (*requestedOverlay)(void *,unsigned *); // 0 none, 1 or 2
    bool (*ackOverlay)(void *,unsigned);
    bool (*normalReportReady)(void *);
    void (*holdReset)(void *);
    bool (*checkConfiguration)(void *,uint32_t) = nullptr;
};

inline bool loadSkyworthRAM(const HimaxRAM &h)
{
    struct Part { uint32_t address, bytes, offset, tag; };
    constexpr Part parts[] = {
        {0x20000000,0x9fe0,0,13},
        {0x10005800,0x1200,0xa000,0}, {0x10007000,0x78,0xc000,0},
        {0x10007084,0x210,0xc0fe,0}, {0x10007300,0xb0,0xca00,0},
        {0x10007b00,0x300,0xd000,0}, {0x10006a00,0x480,0xd300,0},
        {0x10007500,0x600,0xe000,0}, {0x100073f0,0x20,0xc9e0,0},
        {0x100072f0,0x10,0xc9d0,0}, {0x20007800,0,0x18000,0x55660000},
        {0x20007800,0x27e0,0x1a800,0x55660100},
        {0x20007800,0x27e0,0x1d000,0x55660200}
    };
    if (!h.image || h.length!=0x20000 || !h.identifyAndAuthorize ||
        !h.enterSafeMode || !h.writeSRAM || !h.readSRAM || !h.verifyAndStart ||
        !h.requestedOverlay || !h.ackOverlay || !h.normalReportReady || !h.holdReset ||
        !h.identifyAndAuthorize(h.ctx,h.image,h.length)) return false;
    auto le32=[](const uint8_t *p) {
        return uint32_t(p[0]) | uint32_t(p[1])<<8 | uint32_t(p[2])<<16 | uint32_t(p[3])<<24;
    };
    for (unsigned i=0;i<13;++i) {
        const auto &s=parts[i];
        const auto *p=h.image+0x10000+16*i;
        if (le32(p)!=s.address || le32(p+4)!=s.bytes || le32(p+8)!=s.offset ||
            le32(p+12)!=s.tag) return false;
    }
    auto transfer=[&](uint32_t address,const uint8_t *src,size_t length) {
        uint8_t check[128], zeros[128]={};
        while (length) {
            const size_t n=length>sizeof(check)?sizeof(check):length;
            const auto *data=src?src:zeros;
            if (!h.writeSRAM(h.ctx,address,data,n) || !h.readSRAM(h.ctx,address,check,n))
                return false;
            for (size_t j=0;j<n;++j) if (check[j]!=data[j]) return false;
            if (src) src+=n;
            address+=uint32_t(n);
            length-=n;
        }
        return true;
    };
    auto copy=[&](unsigned index) {
        const auto &s=parts[index];
        return transfer(s.address,h.image+s.offset,s.bytes);
    };
    bool ok=h.enterSafeMode(h.ctx) && copy(0);
    // Construct the contiguous configuration region, including zero gaps.
    if (ok) ok=transfer(0x10005800,nullptr,0x2600);
    for (unsigned i=1;ok && i<=9;++i) ok=copy(i);
    unsigned overlay=0;
    if (ok && h.checkConfiguration) {
        // HX CRC32C accumulator without final complement, derived from
        // the authorized image independently of the SRAM readback.
        uint32_t crc=0xffffffffu;
        for (uint32_t addr=0x10005800;addr<0x10007e00;++addr) {
            uint8_t value=0;
            for (unsigned i=1;i<=9;++i) {
                const auto &s=parts[i];
                if (addr>=s.address && addr-s.address<s.bytes)
                    value=h.image[s.offset+(addr-s.address)];
            }
            crc^=value;
            for (unsigned bit=0;bit<8;++bit)
                crc=(crc>>1)^((crc&1)?0x82f63b78u:0u);
        }
        ok=h.checkConfiguration(h.ctx,crc);
    }
    if (ok) ok=h.verifyAndStart(h.ctx) && h.requestedOverlay(h.ctx,&overlay);
    if (ok && overlay) ok=overlay<=2 && copy(10+overlay) && h.ackOverlay(h.ctx,overlay);
    if (ok && h.normalReportReady(h.ctx)) return true;
    h.holdReset(h.ctx);
    return false;
}
} // namespace C21YUI
