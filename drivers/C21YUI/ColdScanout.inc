// SPDX-License-Identifier: GPL-2.0-only
#if defined(KERNEL)
namespace C21YUI {
// Called by Platform::startVideo after the DSI host has entered video mode.
// Exclusive lease only. Never replace a running, secure or writeback layer.
bool startColdScanout(const Handoff &h,const C21YDpu::R4p0Mode &mode)
{
    C21YDpu::R4p0Mode expected{};
    if (!C21YDpu::encodeMode(C21YDpu::skyworthMode,expected) ||
        mode.panelSize!=expected.panelSize || mode.dpiHorizontal!=expected.dpiHorizontal ||
        mode.dpiVertical!=expected.dpiVertical || !h.owner || !h.flush ||
        !kernelMapping(h.dpu,4096) || h.dpu->getPhysicalAddress()!=0x20300000 ||
        (h.output!=Format::BGRA8888 && h.output!=Format::RGBA8888) ||
        h.pitchBytes<PanelWidth*4 || h.pitchBytes>0x7fff*4 || (h.pitchBytes&3)) return false;
    const size_t span=size_t(h.pitchBytes)*PanelHeight;
    for (unsigned i=0;i<2;++i)
        if (!kernelMapping(h.page[i],span) || h.page[i]==h.dpu || h.page[i]==h.spi ||
            !h.dma[i] || (h.dma[i]&15) || h.dma[i]>0x100000000ULL-span) return false;
    if ((h.dma[0]<h.dma[1]+span && h.dma[1]<h.dma[0]+span) ||
        h.page[0]->getMemoryDescriptor()==h.page[1]->getMemoryDescriptor()) return false;
    auto io=registers(*h.dpu);
    auto rd=[&](uint32_t offset){return io.read(io.context,offset);};
    auto wr=[&](uint32_t offset,uint32_t value){io.write(io.context,offset,value);};
    const uint32_t ctrl=rd(4);
    if ((ctrl&7) || rd(0x014) || (rd(0x1b4)&1)) return false;
    for (unsigned i=0;i<8;++i) if (rd(0x040+i*0x30)&1) return false;
    auto *pixels=reinterpret_cast<uint32_t *>(h.page[0]->getVirtualAddress());
    const Scanout first{{pixels,span,h.pitchBytes,h.output},h.dma[0]};
    for (size_t i=0;i<span/4;++i) pixels[i]=0xff000000u;
    if (!h.flush(h.owner,first,span)) return false;
    wr(0x020,mode.panelSize);
    wr(0x024,mode.panelSize);
    wr(0x02c,0);
    wr(0x1f0,rd(0x1f0)|(1u<<16));
    wr(0x1f4,mode.dpiHorizontal);
    wr(0x1f8,mode.dpiVertical);
    wr(0x030,uint32_t(h.dma[0]));
    wr(0x044,mode.panelSize);
    wr(0x048,h.pitchBytes/4);
    wr(0x04c,0);
    wr(0x050,255);
    wr(0x05c,0);
    wr(0x040,h.output==Format::RGBA8888?0x435u:0x35u);
    wr(0x004,ctrl|1);
    return ownsLayer(io,uint32_t(h.dma[0]),h.pitchBytes/4,h.output);
}
}
#endif
