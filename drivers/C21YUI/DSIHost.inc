// SPDX-License-Identifier: GPL-2.0-only
// Spreadtrum DSI controller, RGB888 burst video. Mirrors the clock units of
// sprd_dsi_api.c and field layout of dsi_ctrl_r1p0.h in Realme's Android R tree.
#if defined(KERNEL)
namespace C21YUI {
static bool prepareSkyworthHost(const Region &host)
{
    constexpr auto m=C21YDpu::skyworthMode;
    constexpr uint32_t byteKHz=590000/8;
    constexpr uint32_t ratio=byteKHz*1000/(m.pixelClockHz/1000);
    constexpr uint32_t line=m.activeWidth+m.hSync+m.hBackPorch+m.hFrontPorch;
    constexpr uint32_t total=line*m.activeHeight+6;
    static_assert(line*ratio/1000*4>=m.activeWidth*3+6,"insufficient DSI line budget");
    if (!host.context || (regValue(host,0x78)&7)) return false;
    auto wr=[&](uint32_t off,uint32_t value){host.write(host.context,off,value);};
    auto cycles=[](uint32_t ns){return (ns*73750u+999999u)/1000000u;};
    wr(4,0);
    // Mask protocol and internal IRQs until a platform ISR is installed.
    wr(0x0c,0xffffffffu);
    wr(0x14,0xffffffffu);
    wr(0x18,1);
    wr(0x1c,0);
    wr(0xbc,0);
    wr(0xb4,3);
    wr(0xb8,1);
    wr(0x5c,(byteKHz+19999)/20000);
    wr(0xb0,cycles(8000));
    wr(0xac,(cycles(120)<<16)|cycles(500));
    wr(0xa8,(cycles(4)<<16)|cycles(15));
    wr(4,1);
    wr(4,0);
    wr(0x20,5);
    wr(0x38,0x3f02); // burst, low-power horizontal and vertical porches
    wr(0xd0,95u*line*ratio/100000);
    wr(0x2c,line*ratio/1000);
    wr(0x28,((m.hSync*ratio/1000)<<16)|(m.hBackPorch*ratio/1000));
    wr(0x30,(m.vSync<<20)|(m.vBackPorch<<10)|m.vFrontPorch);
    wr(0x34,m.activeHeight);
    wr(0x64,0x80);
    for (uint32_t div=128;div>2;--div) {
        if (total%div) continue;
        wr(0x40,div);
        wr(0x44,total/div);
        wr(0x48,total/div);
        break;
    }
    wr(0x24,m.activeWidth);
    wr(0xc0,0);
    wr(4,1);
    return (regValue(host,4)&1) && (regValue(host,0x18)&1) &&
           (regValue(host,0x24)&0xffff)==m.activeWidth &&
           (regValue(host,0x34)&0x3fff)==m.activeHeight;
}

static bool startSkyworthVideo(const Region &host,const C21YDpu::R4p0Mode &mode)
{
    if (mode.panelSize!=((PanelHeight<<16)|PanelWidth) ||
        (regValue(host,0x98)&0x78)!=0x28 || !(regValue(host,0x9c)&2) ||
        (regValue(host,0x10)&0xf80000fcu)) return false;
    // The vendor host writes 2 for video, 1 for command mode.
    host.write(host.context,0x18,2);
    host.write(host.context,4,0);
    IODelay(100);
    host.write(host.context,4,1);
    if ((regValue(host,0x18)&1) || !field(host,0x74,3,1)) return false;
    for (unsigned i=0;i<1000;++i) {
        const uint32_t state=regValue(host,0x9c);
        if ((state&0x0a)==2 && (regValue(host,4)&1)) return true;
        IODelay(10);
    }
    return false;
}
}
#endif
