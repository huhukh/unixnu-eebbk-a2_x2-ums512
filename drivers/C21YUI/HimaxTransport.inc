// SPDX-License-Identifier: GPL-2.0-only
#if defined(KERNEL)
#include "HimaxRAM.hpp"
namespace C21YUI {
// HX83102D only. No general-purpose register interface is published.
class HimaxTransport {
    Spi2 spi_{};
    const HimaxRAM &policy_;
    bool byte(uint8_t reg,uint8_t value) {
        const uint8_t tx[]={0xf2,reg,value};
        return himaxSpiExchange(spi_,tx,sizeof(tx),nullptr,0);
    }
    bool access(uint32_t addr,const uint8_t *src,uint8_t *dst,size_t n) {
        if (!n || n>128 || (n&3) || (addr&3) || (!!src==!!dst)) return false;
        if (!byte(0x13,0x31) || !byte(0x0d,n>4?0x11:0x10)) return false;
        uint8_t tx[134]={0xf2,0,uint8_t(addr),uint8_t(addr>>8),uint8_t(addr>>16),uint8_t(addr>>24)};
        if (src) for (size_t i=0;i<n;++i) tx[6+i]=src[i];
        bool ok=himaxSpiExchange(spi_,tx,src?6+n:6,nullptr,0);
        if (ok && dst) {
            const uint8_t read[]={0xf3,8,0};
            ok=byte(0x0c,0) && himaxSpiExchange(spi_,read,sizeof(read),dst,n);
        }
        if (n>4 && !byte(0x0d,0x10)) return false;
        return ok;
    }
    static bool ram(uint32_t addr,size_t n) {
        return n && n<=128 && ((addr>=0x20000000 && addr<=0x20009fe0-n) ||
                               (addr>=0x10005800 && addr<=0x10007e00-n));
    }
    bool word(uint32_t address,uint8_t low) {
        const uint8_t data[]={low,0,0,0};
        return access(address,data,nullptr,4);
    }
    bool write32(uint32_t reg,uint32_t x) {
        const uint8_t data[]={uint8_t(x),uint8_t(x>>8),uint8_t(x>>16),uint8_t(x>>24)};
        return access(reg,data,nullptr,4);
    }
    bool read32(uint32_t reg,uint32_t &value) {
        uint8_t p[4];
        if (!access(reg,nullptr,p,4)) return false;
        value=uint32_t(p[0]) | uint32_t(p[1])<<8 | uint32_t(p[2])<<16 | uint32_t(p[3])<<24;
        return true;
    }
    bool crcOK(uint32_t start,uint32_t size,uint32_t expected=0) {
        if (!write32(0x80050020,start) || !write32(0x80050028,0x990000u|(size/4)))
            return false;
        for (unsigned i=0;i<100;++i) {
            uint32_t value;
            if (!read32(0x80050000,value)) return false;
            if (!(value&1)) return read32(0x80050018,value) && value==expected;
            IOSleep(1);
        }
        return false;
    }
    bool echo(uint32_t reg,uint32_t request,uint32_t response,uint32_t mask) {
        for (unsigned i=0;i<10;++i) {
            uint32_t value;
            if (!write32(reg,request)) return false;
            IOSleep(1);
            if (!read32(reg,value)) return false;
            if ((value&mask)==response) return true;
        }
        return false;
    }
    bool startNormal() {
        // Boot-time border overlay replaces the tail of the base program.
        // Verify the base first, then the overlay, before releasing reset.
        if (!crcOK(0x20007800,0x27e0) ||
            !echo(0x10007ffc,0x66,0x66,0xffffffffu) ||
            !echo(0x10007f00,0x9aa9,0x9aa9,0xffffffffu) ||
            !word(0x800204f4,0) || !word(0x10007f04,0) ||
            !word(0x100072c0,0) || !word(0x9000005c,0)) return false;
        IOSleep(10);
        if (!word(0x90000018,0x55)) return false;
        IOSleep(20);
        return echo(0x90000048,0xec,0x1ec,0xffff);
    }
    bool readyForInput() {
        for (unsigned i=0;i<30;++i) {
            uint32_t done,state;
            if (!read32(0x100072c0,done)) return false;
            if (done==0x72c0 && read32(0x900000a8,state) && (state&255)==5)
                return byte(0x0d,0x10);
            IOSleep(10);
        }
        return false;
    }
    bool safeMode() {
        uint8_t id[4],status[4];
        if (!access(0x900000d0,nullptr,id,4) || id[3]!=0x83 || id[2]!=0x10 ||
            id[1]!=0x2d || !word(0x9000005c,0xa5)) return false;
        for (unsigned i=0;i<10;++i) {
            IOSleep(10);
            if (!access(0x900000a8,nullptr,status,4)) return false;
            if (status[0]!=5) break;
            if (!access(0x9000005c,nullptr,status,4)) return false;
            if (status[0]==0x87) break;
            if (i==9) return false;
        }
        if (!byte(0x31,0x27) || !byte(0x32,0x95) ||
            !access(0x900000a8,nullptr,status,4) || status[0]!=0x0c ||
            !word(0x80020020,0)) return false;
        IOSleep(1);
        if (!word(0x80020094,0)) return false;
        IOSleep(1);
        return word(0x80020094,1);
    }
public:
    explicit HimaxTransport(const HimaxRAM &policy):policy_(policy) {}
    bool load(const Handoff &video) {
        const auto &p=policy_;
        if (!kernelMapping(video.spi,4096) || video.spi->getPhysicalAddress()!=0x70a00000 ||
            !video.spiSourceHz || !p.identifyAndAuthorize || !p.holdReset)
            return false;
        spi_.io=registers(*video.spi);
        spi_.sourceHz=video.spiSourceHz;
        HimaxRAM h=p;
        h.ctx=this;
        h.identifyAndAuthorize=[](void *c,const uint8_t *image,size_t n){
            const auto &q=static_cast<HimaxTransport *>(c)->policy_;
            return q.identifyAndAuthorize(q.ctx,image,n);
        };
        h.enterSafeMode=[](void *c){return static_cast<HimaxTransport *>(c)->safeMode();};
        h.writeSRAM=[](void *c,uint32_t a,const uint8_t *b,size_t n){
            return ram(a,n) && static_cast<HimaxTransport *>(c)->access(a,b,nullptr,n);
        };
        h.readSRAM=[](void *c,uint32_t a,uint8_t *b,size_t n){
            return ram(a,n) && static_cast<HimaxTransport *>(c)->access(a,nullptr,b,n);
        };
        h.checkConfiguration=[](void *c,uint32_t crc){
            return static_cast<HimaxTransport *>(c)->crcOK(0x10005800,0x2600,crc);
        };
        h.verifyAndStart=[](void *c){
            return static_cast<HimaxTransport *>(c)->crcOK(0x20000000,0x9fe0);
        };
        h.requestedOverlay=[](void *,unsigned *out){ *out=2; return true; };
        h.ackOverlay=[](void *c,unsigned index){
            return index==2 && static_cast<HimaxTransport *>(c)->startNormal();
        };
        h.normalReportReady=[](void *c){
            return static_cast<HimaxTransport *>(c)->readyForInput();
        };
        h.holdReset=[](void *c){
            const auto &q=static_cast<HimaxTransport *>(c)->policy_;
            q.holdReset(q.ctx);
        };
        return loadSkyworthRAM(h);
    }
};
}
#endif
