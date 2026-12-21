// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#if defined(KERNEL)
#include <IOKit/IOBufferMemoryDescriptor.h>
#include "C21YUI.hpp"
namespace C21YUI {
// Private construction of a legacy ARM_MALI_LPAE translation tree. This
// object never installs the root, accesses GPU registers or submits work.
// Only for a pinned, contiguous, identity-mapped, nonsecure back page.
// A separate tree is required per target. No permissions on the front page.
class G52ScanoutVM {
    IOBufferMemoryDescriptor *tables_=nullptr;
    IOMemoryDescriptor *target_=nullptr;
    uint64_t root_=0;
public:
    G52ScanoutVM()=default;
    G52ScanoutVM(const G52ScanoutVM &)=delete;
    G52ScanoutVM &operator=(const G52ScanoutVM &)=delete;
    ~G52ScanoutVM() { release(); }
    static constexpr uint64_t gpuAddress=0x04000000;
    static constexpr uint64_t memoryAttributes=0x888d88;
    uint64_t translationBase() const { return root_ ? root_|7ULL : 0; }
    bool prepare(const GPUInfo &,IOMemoryMap &,uint64_t dma,uint32_t pitch);
    void release();
};
}
#endif
