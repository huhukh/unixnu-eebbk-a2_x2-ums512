#include "../C21YUI/HimaxReport.hpp"

#ifdef C21Y_HIMAX_SELF_TEST
#include <cassert>
#include <cstring>
#include <cstdio>
using namespace C21YHimax;
static void checksum(uint8_t *bytes) {
    unsigned sum=0;
    for(size_t i=0;i<kReportBytes-1;++i) sum+=bytes[i];
    bytes[kReportBytes-1]=static_cast<uint8_t>(0-sum);
}
int main(){
    static_assert(kReportBytes==56,"HX83102D coordinate report size");
    uint8_t bytes[kReportBytes]={};
    Report r{};
    assert(!decode(bytes,sizeof(bytes),r));
    std::memset(bytes,0xff,40);
    bytes[0]=2; bytes[1]=207; bytes[2]=6; bytes[3]=63; bytes[40]=50;
    bytes[kCountOffset]=0xf1;
    checksum(bytes);
    assert(decode(bytes,sizeof(bytes),r)&&r.count==1&&r.contacts[0].x==719&&r.contacts[0].y==1599&&r.contacts[0].width==50);
    bytes[1]=208; checksum(bytes);
    assert(!decode(bytes,sizeof(bytes),r));
    bytes[1]=207; checksum(bytes); bytes[4]^=1;
    assert(!decode(bytes,sizeof(bytes),r));
    bytes[kCountOffset]=0xff; checksum(bytes);
    assert(decode(bytes,sizeof(bytes),r)&&!r.count&&!r.contacts[0].active);
    assert(!decode(bytes,sizeof(bytes)-1,r));
    std::puts("PASS: HX83102D normal coordinate, checksum, width, range, release and length checks");
}

#endif
