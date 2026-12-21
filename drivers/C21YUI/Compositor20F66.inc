// SPDX-License-Identifier: GPL-2.0-only
#if defined(KERNEL)
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSDictionary.h>
namespace C21YUI {
// Resolve actual published services, never classes from strings in a cache.
// Nonblocking: waiting here would hold the board work-loop gate.
static IOService *uniquePublishedService(const char *name)
{
    auto *match=IOService::serviceMatching(name);
    if (!match) return nullptr;
    auto *iterator=IOService::getMatchingServices(match);
    match->release();
    if (!iterator) return nullptr;
    IOService *selected=nullptr;
    while (auto *entry=iterator->getNextObject()) {
        auto *service=OSDynamicCast(IOService,entry);
        if (!service || service->isInactive()) continue;
        if (selected) {
            selected->release();
            selected=nullptr;
            break;
        }
        service->retain();
        selected=service;
    }
    if (selected && (!iterator->isValid() || selected->isInactive())) {
        selected->release();
        selected=nullptr;
    }
    iterator->release();
    return selected;
}

bool BoardSession::bindCompositor()
{
    if (!r_.compositor.subscribe20F66) return true;
    surfaceRoot_=uniquePublishedService("IOSurfaceRoot");
    if (!surfaceRoot_) return false;
    framebuffer_=uniquePublishedService("IOMobileFramebuffer");
    return compositorOnline() &&
           (!r_.expectedFramebuffer || framebuffer_==r_.expectedFramebuffer);
}

bool BoardSession::compositorOnline() const
{
    return !r_.compositor.subscribe20F66 ||
           (surfaceRoot_ && framebuffer_ && !surfaceRoot_->isInactive() &&
            !framebuffer_->isInactive());
}

void BoardSession::unbindCompositor()
{
    if (framebuffer_) framebuffer_->release();
    if (surfaceRoot_) surfaceRoot_->release();
    framebuffer_=surfaceRoot_=nullptr;
}
}
#endif
