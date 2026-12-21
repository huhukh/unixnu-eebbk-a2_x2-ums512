// SPDX-License-Identifier: GPL-2.0-only
#include <metal_stdlib>
using namespace metal;

// Same pixel-center sampling and letterbox math as C21YUI::present.
// Texture views handle BGRA vs RGBA. The incoming composited frame is opaque.
kernel void c21y_present(texture2d<float, access::read> src [[texture(0)]],
                         texture2d<float, access::write> dst [[texture(1)]],
                         constant uint4 &view [[buffer(0)]],
                         uint2 p [[thread_position_in_grid]])
{
    if (p.x>=dst.get_width() || p.y>=dst.get_height()) return;
    float4 color=float4(0,0,0,1);
    if (all(p>=view.xy) && all(p<view.xy+view.zw)) {
        uint2 extent=uint2(src.get_width(),src.get_height());
        uint2 q=((p-view.xy)*2u+1u)*extent/(view.zw*2u);
        color=float4(src.read(q).rgb,1.0f);
    }
    dst.write(color,p);
}
