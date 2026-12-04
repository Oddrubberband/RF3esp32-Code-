#include "devboard_power.hpp"
#include <cassert>
#include <iostream>
#include <vector>
using namespace DevboardPower;

struct FakeIo final : Io {
    bool saved = false, read_ok = true, store_ok = true, output_ok = true;
    bool noisy = false, saturated = false;
    int uv = 2266709;
    unsigned reads = 0;
    std::vector<int> events;
    bool loadCutoff(bool& latched) override { events.push_back(1); latched = saved; return read_ok; }
    bool storeCutoff(bool value) override {
        events.push_back(value ? 2 : 3);
        if (store_ok) saved = value;
        return store_ok;
    }
    bool output(int gpio, bool high) override {
        assert(gpio == 15); events.push_back(high ? 4 : 5); return output_ok;
    }
    bool beginAdc(int gpio) override { assert(gpio == 34); return true; }
    Reading readAdc() override { ++reads; return {3000,(uv+500)/1000,true,saturated,noisy,uv}; }
};

static void interval(Controller& c, uint64_t start, unsigned epoch = 0) {
    for (unsigned i = 0; i <= 100; ++i) c.poll(start + i*10, false, epoch);
}

int main() {
    using namespace BatteryMonitor;
    // First and last segments, original measured knots, and the reported GUI anchor.
    for (const auto point : kSenseCalibration)
        assert(packUvForSenseUv(point.sense_uv) == point.pack_mv*1000LL + 2217000);
    assert((packUvForSenseUv(2266709)+500)/1000 == 23000);
    // Reconstruct the screenshot intervals from their rounded R34 pack
    // readings, using the original segment and rounded ADC millivolts. Each synthetic
    // microvolt input is consistent with both logged displayed fields.
    const int replay_uv[] = {2266934,2267159,2266372,2266510};
    FakeIo replay_io; Controller replay(replay_io); assert(replay.initialize());
    for (unsigned i=0;i<4;++i) {
        replay_io.uv=replay_uv[i]; interval(replay,i*11000);
    }
    const auto screenshot=replay.report(34000);
    assert(screenshot.sense.millivolts == 2267);
    assert(screenshot.battery.interval_mv == 22998 && screenshot.battery.pack_mv == 23000);
    assert(packUvForSenseUv(0) == 0);
    int64_t prev = 0;
    for (int uv = 0; uv <= 3300000; uv += 10) {
        auto v = packUvForSenseUv(uv); assert(v >= prev); prev = v;
    }
    FakeIo io;
    Controller c(io);
    assert(c.initialize() && c.powerGood() && io.events == std::vector<int>({1,4}));
    for (unsigned i = 0; i < 4; ++i) interval(c,i*11000);
    auto r = c.report(34000);
    assert(io.reads == 80 && r.battery.interval_mv == 23000 && r.battery.pack_mv == 23000);
    assert(r.sense.millivolts == 2267 && r.battery.estimated_mv == 23000);
    assert(!c.tripDue());
    io.uv = 1964000; // 18.000 + 2.217 = 20.217 V
    interval(c,44000);
    assert(c.confirmingLow() && !c.tripDue());
    io.noisy = true; c.poll(45010,false,0);
    assert(!c.confirmingLow() && !c.tripDue());
    io.noisy = false;
    c.poll(55010,false,0); c.poll(55060,false,1); // Discard a TX-overlapped window.
    assert(!c.tripDue());
    for (unsigned i = 0; i < 5; ++i) {
        interval(c,65060+i*1010,3);
        assert(c.tripDue() == (i==4));
    }
    c.requestCutoff();
    io.store_ok = false;
    c.applyCutoff(71000);
    assert(!c.powerGood() && c.latched() && !io.saved && !c.resetCutoff(71001));
    io.store_ok = true; c.applyCutoff(72000); assert(io.saved);
    Controller reboot(io); io.events.clear();
    assert(reboot.initialize() && !reboot.powerGood() && reboot.latched());
    assert(io.events == std::vector<int>({1,5}) && !reboot.resetCutoff(50));
    io.uv=1964000; interval(reboot,0); assert(!reboot.resetCutoff(1001));
    io.uv=2266709; interval(reboot,11000);
    assert(!reboot.resetCutoff(22001)); // Expired reading.
    io.saturated=true; reboot.poll(22010,false,0); assert(!reboot.resetCutoff(22011));
    io.saturated=false; interval(reboot,32010);
    io.store_ok=false; assert(!reboot.resetCutoff(33011) && !reboot.powerGood() && io.saved);
    io.store_ok=true; assert(reboot.resetCutoff(33012) && reboot.powerGood() && !io.saved);
    // These inputs straddle the comparisons by one ADC microvolt. The GUI
    // rounds both values at each boundary to the same whole pack millivolt.
    for (int uv : {1983763,1983764}) {
        FakeIo edge; edge.uv=uv; Controller check(edge); assert(check.initialize());
        for (unsigned i=0;i<5;++i) interval(check,i*1010);
        assert(check.tripDue() == (uv == 1983763));
    }
    for (int uv : {2049303,2049304}) {
        FakeIo edge; edge.saved=true; edge.uv=uv;
        Controller check(edge); assert(check.initialize() && !check.powerGood());
        interval(check,0);
        assert(check.resetCutoff(1000) == (uv == 2049304));
    }
    FakeIo bad; bad.read_ok=false; Controller fail(bad);
    assert(!fail.initialize() && bad.events == std::vector<int>({1,5}));
    std::cout << "Calibration knots, anchor, 330001 monotonic samples, rolling display, noisy/TX confirmation, persistence, reset and failed I/O passed.\n";
}
