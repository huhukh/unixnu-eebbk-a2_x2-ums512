// SPDX-License-Identifier: GPL-2.0-only
#import "C21YMetalPresenter.h"
#import <simd/simd.h>

static id<MTLTexture> wrapSurface(id<MTLDevice> device,IOSurfaceRef surface,MTLTextureUsage usage)
{
    size_t width=IOSurfaceGetWidth(surface),height=IOSurfaceGetHeight(surface);
    size_t pitch=IOSurfaceGetBytesPerRow(surface);
    if (!width || !height || width>4096 || height>4096 ||
        IOSurfaceGetPlaneCount(surface)!=0 || IOSurfaceGetBytesPerElement(surface)!=4 ||
        pitch<width*4 || pitch%4 || IOSurfaceGetAllocSize(surface)/pitch<height) return nil;
    MTLPixelFormat format;
    switch (IOSurfaceGetPixelFormat(surface)) {
        case 0x42475241: format=MTLPixelFormatBGRA8Unorm; break;
        case 0x52474241: format=MTLPixelFormatRGBA8Unorm; break;
        default: return nil;
    }
    MTLTextureDescriptor *desc=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format
                                      width:width height:height mipmapped:NO];
    desc.storageMode=MTLStorageModeShared;
    desc.usage=usage;
    return [device newTextureWithDescriptor:desc iosurface:surface plane:0];
}

@implementation C21YMetalPresenter {
    id<MTLCommandQueue> _queue;
    id<MTLComputePipelineState> _pipeline;
    BOOL _busy;
    BOOL _started;
    uint64_t _last;
}

- (instancetype)initWithDevice:(id<MTLDevice>)device library:(id<MTLLibrary>)library
                         error:(NSError **)error
{
    self=[super init];
    if (!self || !device || !library || library.device!=device ||
        ![device.name localizedCaseInsensitiveContainsString:@"Mali-G52"]) return nil;
    id<MTLFunction> fn=[library newFunctionWithName:@"c21y_present"];
    if (!fn) return nil;
    _pipeline=[device newComputePipelineStateWithFunction:fn error:error];
    if (!_pipeline || _pipeline.maxTotalThreadsPerThreadgroup<64) return nil;
    _queue=[device newCommandQueue];
    return _queue?self:nil;
}

- (BOOL)present:(IOSurfaceRef)source intoPage:(IOSurfaceRef)back
       sequence:(uint64_t)sequence completion:(void (^)(uint64_t,BOOL))completion
{
    if (!source || !back || !completion || IOSurfaceGetID(source)==IOSurfaceGetID(back) ||
        IOSurfaceGetWidth(back)!=720 || IOSurfaceGetHeight(back)!=1600) return NO;
    id<MTLTexture> input=wrapSurface(_queue.device,source,MTLTextureUsageShaderRead);
    id<MTLTexture> output=wrapSurface(_queue.device,back,MTLTextureUsageShaderWrite);
    if (!input || !output) return NO;
    uint32_t w=720,h=1600;
    if (input.width*h>input.height*w) h=(uint32_t)(input.height*w/input.width);
    else w=(uint32_t)(input.width*h/input.height);
    if (!w || !h) return NO;
    vector_uint4 view={(720-w)/2,(1600-h)/2,w,h};
    @synchronized(self) {
        if (_busy || (_started && sequence<=_last)) return NO;
        _busy=YES;
    }
    id<MTLCommandBuffer> cb=[_queue commandBuffer];
    id<MTLComputeCommandEncoder> encoder=[cb computeCommandEncoder];
    if (!encoder) {
        @synchronized(self) { _busy=NO; }
        return NO;
    }
    [encoder setComputePipelineState:_pipeline];
    [encoder setTexture:input atIndex:0];
    [encoder setTexture:output atIndex:1];
    [encoder setBytes:&view length:sizeof(view) atIndex:0];
    [encoder dispatchThreadgroups:MTLSizeMake(90,200,1) threadsPerThreadgroup:MTLSizeMake(8,8,1)];
    [encoder endEncoding];
    CFRetain(source);
    CFRetain(back);
    [cb addCompletedHandler:^(id<MTLCommandBuffer> result) {
        BOOL ok=result.status==MTLCommandBufferStatusCompleted && !result.error;
        @synchronized(self) {
            if (ok) { self->_started=YES; self->_last=sequence; }
        }
        completion(sequence,ok);
        CFRelease(back);
        CFRelease(source);
        @synchronized(self) { self->_busy=NO; }
    }];
    [cb commit];
    return YES;
}
@end
