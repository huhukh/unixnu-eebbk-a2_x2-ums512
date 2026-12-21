// SPDX-License-Identifier: GPL-2.0-only
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>

NS_ASSUME_NONNULL_BEGIN
// Producer-side iOS code. The library must contain the c21y_present kernel.
@interface C21YMetalPresenter : NSObject
- (instancetype)init NS_UNAVAILABLE;
- (nullable instancetype)initWithDevice:(id<MTLDevice>)device
                                library:(id<MTLLibrary>)library
                                  error:(NSError * _Nullable * _Nullable)error;
// Call after the producer fence. Supply distinct, unprotected, linear,
// exclusively leased surfaces. YES means completion will be invoked once.
// The owner may hand the output to scanout only on successful completion.
- (BOOL)present:(IOSurfaceRef)source
     intoPage:(IOSurfaceRef)back
     sequence:(uint64_t)sequence
   completion:(void (^)(uint64_t sequence,BOOL completed))completion;
@end
NS_ASSUME_NONNULL_END
