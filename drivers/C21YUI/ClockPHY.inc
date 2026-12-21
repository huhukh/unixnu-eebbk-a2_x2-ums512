// SPDX-License-Identifier: GPL-2.0-only
// UMS512 SharkL5Pro only. PLL and timing formulas adapted from Spreadtrum
// megacores_sharkl5.c (Copyright 2018 Spreadtrum Communications Inc.).
#if defined(KERNEL)
namespace C21YUI {
static uint32_t regValue(const Region &r,uint32_t off) {
    return r.read(r.context,off);
}
static bool field(const Region &r,uint32_t off,uint32_t mask,uint32_t v) {
    r.write(r.context,off,(regValue(r,off)&~mask)|(v&mask));
    return (regValue(r,off)&mask)==(v&mask);
}

// The board's exclusive cold-display lease must cover these shared syscon
// fields, TWPLL parents and the display domain until release. Never reset
// a running DPU or a retained DSI host.
bool BoardSession::enableClocks() {
    const auto &c=*r_.clocks;
    if (!kernelMapping(c.apAhb,0x3000) || c.apAhb->getPhysicalAddress()!=0x20100000 ||
        !kernelMapping(c.apClk,0xa4) || c.apClk->getPhysicalAddress()!=0x20200000 ||
        !kernelMapping(c.pmu,0x360) || c.pmu->getPhysicalAddress()!=0x327e0000 ||
        !kernelMapping(r_.video.dpu,4096) || r_.video.dpu->getPhysicalAddress()!=0x20300000 ||
        !kernelMapping(r_.wiring->dsi,4096) || r_.wiring->dsi->getPhysicalAddress()!=0x20400000)
        return false;
    auto &x=clockState_;
    x.ahb=registers(*c.apAhb);
    x.clk=registers(*c.apClk);
    x.pmu=registers(*c.pmu);
    x.host=registers(*r_.wiring->dsi);
    if ((regValue(x.ahb,0)&3) || (regValue(x.ahb,4)&3) ||
        (regValue(x.ahb,0x40)&3) || !(regValue(x.pmu,0x35c)&8)) return false;
    x.core=regValue(x.clk,0x9c);
    x.dpi=regValue(x.clk,0xa0);
    x.owned=true;
    // Core TWPLL-384M. DPI TWPLL-153M6 divided by two.
    if (!field(x.clk,0x9c,7,4) || !field(x.clk,0xa0,0xf07,0x102)) return false;
    x.ahb.write(x.ahb.context,0x1000,3);
    if ((regValue(x.ahb,0)&3)!=3) return false;
    const auto dpu=registers(*r_.video.dpu);
    if ((regValue(dpu,4)&7) || regValue(dpu,0x14) || (regValue(x.host,0x78)&7))
        return false;
    const auto version=regValue(x.host,0);
    if (version!=0x100 && version!=0x200 && version!=0x300) return false;
    if (!field(x.ahb,4,3,3)) return false;
    IODelay(10);
    if (!field(x.ahb,4,3,0) || !field(x.ahb,0x40,3,3) ||
        !field(x.pmu,0x35c,8,0)) return false;
    IODelay(100);
    return true;
}

void BoardSession::disableClocks() {
    auto &x=clockState_;
    if (!x.owned) return;
    if (x.programmed) field(x.host,0x78,7,0);
    field(x.pmu,0x35c,8,8);
    field(x.ahb,0x40,3,0);
    field(x.ahb,4,3,0);
    x.ahb.write(x.ahb.context,0x2000,3);
    field(x.clk,0xa0,0xf07,x.dpi);
    field(x.clk,0x9c,7,x.core);
    x=ClockState{};
}

bool BoardSession::configurePHY() {
    auto &x=clockState_;
    if (!x.owned || x.programmed) return false;
    auto &h=x.host;
    x.programmed=true;
    if (!field(h,0x78,7,0)) return false;
    auto pulse=[&](uint32_t v){ h.write(h.context,0xf0,v); };
    pulse(0); pulse(1); pulse(0);
    auto program=[&](unsigned reg,unsigned value){
        h.write(h.context,0xf4,0x10000|reg);
        pulse(2); pulse(0);
        h.write(h.context,0xf4,0);
        h.write(h.context,0xf4,value&255);
        pulse(2); pulse(0);
    };
    // 26 MHz reference, 2360 MHz VCO, divide by 4. No hopping or SSC.
    constexpr unsigned frac=unsigned((((2360ULL*100000000/26)%100000000)<<20)/100000000);
    program(3,3); program(4,0xc8); program(7,0); program(8,0xf);
    program(9,frac>>12); program(10,frac>>4); program(11,4|((frac&15)<<4));
    program(12,0); program(13,0); program(14,0x10); program(15,1);
    program(6,2360/26); program(0x25,5);
    constexpr unsigned ui=100000/590,bc=ui*8,half=ui*4;
    auto up=[](unsigned a,unsigned b){return (a+b-1)/b;};
    auto timing=[&](unsigned index,unsigned clock,unsigned data) {
        program(0x31+index,clock); program(0x90+index,clock);
        if (index==4) return;
        for (unsigned lane=0;lane<4;++lane) {
            program(0x41+index+16*lane,data); program(0xa0+index+16*lane,data);
        }
    };
    const unsigned request=up(20000,bc)-2,exitTime=up(20000,bc)-2;
    constexpr unsigned clkPrep=6650,dataPrep=6250+5*ui;
    timing(0,request,request);
    timing(1,up(clkPrep,half)-1,up(dataPrep,half)-1);
    timing(2,up(60000+clkPrep-525*bc/100,bc)-2,
             up(29000+20*ui+dataPrep-525*bc/100,bc)-2);
    timing(3,up(12000-2*ui,half),up((6000+4*ui)*3/2-2*ui,half)-2);
    timing(5,exitTime,exitTime);
    timing(4,up(12000+104*ui,bc)-2,0);
    if (!field(h,0x78,1,1) || !field(h,0x78,2,2) || !field(h,0xa0,255,0x1c) ||
        !field(h,0x78,4,4) || !field(h,0xa4,3,3)) return false;
    for (unsigned i=0;i<5000;++i) {
        if ((regValue(h,0x9c)&0xfa)==0xfa) return true;
        IODelay(10);
    }
    return false;
}
}
#endif
