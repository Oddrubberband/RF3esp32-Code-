#pragma once

#include "protocol_v2.hpp"
#include <array>
#include <algorithm>

namespace SelectiveAck {
constexpr unsigned kMax = 24;
inline bool enabled(unsigned mode) { return mode == 0 || mode == 6 || mode == 12 || mode == 24; }
inline char control(unsigned mode) { return mode == 0 ? 'A' : mode == 6 ? '6' : mode == 12 ? 'C' : 'X'; }
inline uint32_t mask(unsigned count) { return (uint32_t{1} << count) - 1; }

struct Receipt {
    uint32_t id;
    uint16_t base;
    uint8_t count;
    uint32_t bits;

    ProtocolV2::Frame encode(char marker) const {
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Ack;
        packet.transfer_id = id;
        packet.sequence = base;
        ProtocolV2::Frame wire{};
        ProtocolV2::encode(packet, wire);
        wire[2] = marker;
        wire[11] = count;
        wire[12] = static_cast<uint8_t>(bits);
        wire[13] = static_cast<uint8_t>(bits >> 8);
        wire[14] = static_cast<uint8_t>(bits >> 16);
        return wire;
    }

    static bool decode(const uint8_t* data, size_t size, char marker, Receipt& out) {
        if (size != ProtocolV2::kFrameSize || data[2] != marker) return false;
        Receipt r{ProtocolV2::loadLe32(data+5), ProtocolV2::loadLe16(data+9), data[11],
                  uint32_t(data[12]) | (uint32_t(data[13]) << 8) | (uint32_t(data[14]) << 16)};
        if (!r.id || !r.count || r.count > kMax || uint32_t(r.base)+r.count > 65536 ||
            (r.bits & ~mask(r.count)) || (marker == 'Q' && r.bits)) return false;
        auto canonical = r.encode(marker);
        if (!std::equal(canonical.begin(), canonical.end(), data)) return false;
        out = r;
        return true;
    }
};

// Probe only after several clean windows and compare delivered bytes per unit time,
// including time spent repairing the trial. Each transfer starts independently.
class Controller {
public:
    explicit Controller(unsigned mode) : adaptive_(mode == 0), size_(adaptive_ ? 3 : mode) {}
    unsigned size() const { return size_; }
    void complete(unsigned packets, unsigned bytes, uint64_t elapsed, unsigned retries) {
        if (!adaptive_ || packets != size_) return;
        bytes_ += bytes;
        elapsed_ += std::max<uint64_t>(1, elapsed);
        ++windows_;
        troubled_ += retries != 0;
        if (troubled_ >= 2 || retries >= 2) { change(smaller()); return; }
        if (windows_ < (trial_ ? 4u : 8u)) return;
        double rate = static_cast<double>(bytes_) / elapsed_;
        if (trial_ && rate <= previous_rate_) { change(smaller()); return; }
        if (!troubled_ && size_ < kMax) {
            previous_rate_ = rate;
            change(size_ == 1 ? 3 : size_*2);
            trial_ = true;
        } else {
            change(size_);
        }
    }
private:
    unsigned smaller() const { return size_ <= 3 ? 1 : size_/2; }
    void change(unsigned next) {
        size_ = next;
        windows_ = troubled_ = bytes_ = 0;
        elapsed_ = 0;
        trial_ = false;
    }
    bool adaptive_, trial_ = false;
    unsigned size_, windows_ = 0, troubled_ = 0, bytes_ = 0;
    uint64_t elapsed_ = 0;
    double previous_rate_ = 0;
};

// Retain one window until its complete ordered prefix has passed the ordinary
// receiver and storage checks. A repeated poll for committed bytes needs no DATA.
struct Cache {
    uint32_t id = 0, base = 0, bits = 0;
    std::array<ProtocolV2::Frame, kMax> frames{};
    void clear() { id = bits = 0; }
    void align(uint32_t next_id, uint32_t next_base) {
        if (id != next_id || base != next_base) { id = next_id; base = next_base; bits = 0; }
    }
};
} // namespace SelectiveAck
