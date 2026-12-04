#pragma once
#include <algorithm>

#include <array>
#include <cstddef>
#include <cstdint>
#include <string_view>

#include "protocol_v2.hpp"
#include "selective_ack.hpp"
#include "gap_file.hpp"
#include "runtime_diagnostics.hpp"

// ReliableTransferV2 contains the hardware-independent streaming sender and
// receiver state machines. Callers supply explicit source/sink callbacks and
// monotonic timestamps; neither state machine owns a radio, filesystem, task,
// or wall clock.
namespace ReliableTransferV2 {

inline bool isInternalTransferName(std::string_view name)
{
    constexpr std::string_view kPartialSuffix = ".part";
    return name.size() >= kPartialSuffix.size() &&
           name.substr(name.size() - kPartialSuffix.size()) == kPartialSuffix;
}

enum class ReadState {
    MoreDataMayFollow,
    EndOfFile,
    Error,
};

struct ReadResult {
    size_t bytes_read = 0;
    ReadState state = ReadState::MoreDataMayFollow;
};

struct SourceCallbacks {
    bool (*reset)(void* context) = nullptr;
    ReadResult (*read)(void* context, uint8_t* out, size_t capacity) = nullptr;
};

enum class InspectResult {
    Ready,
    InvalidCallbacks,
    ResetFailed,
    ReadFailed,
    UnsupportedSize,
};

struct Metadata {
    uint32_t total_size = 0;
    uint32_t total_packets = 0;
    uint32_t crc32 = 0;
    FileTypeMetadata::Extension extension{};
};

inline InspectResult inspectSource(void* context,
                                   SourceCallbacks source,
                                   Metadata& out)
{
    out = Metadata{};
    if (!source.reset || !source.read) {
        return InspectResult::InvalidCallbacks;
    }
    if (!source.reset(context)) {
        return InspectResult::ResetFailed;
    }

    std::array<uint8_t, 128> buffer{};
    ProtocolV2::Crc32 crc;
    uint64_t total = 0;
    bool finished = false;
    while (!finished) {
        const ReadResult result = source.read(context, buffer.data(), buffer.size());
        if (result.bytes_read > buffer.size() || result.state == ReadState::Error) {
            (void)source.reset(context);
            return InspectResult::ReadFailed;
        }
        if (result.bytes_read == 0) {
            if (result.state != ReadState::EndOfFile) {
                (void)source.reset(context);
                return InspectResult::ReadFailed;
            }
            finished = true;
            continue;
        }

        total += result.bytes_read;
        if (total > ProtocolV2::kMaxFileSize) {
            (void)source.reset(context);
            return InspectResult::UnsupportedSize;
        }
        crc.update(buffer.data(), result.bytes_read);
        finished = result.state == ReadState::EndOfFile;
    }

    if (!source.reset(context)) {
        return InspectResult::ResetFailed;
    }

    out.total_size = static_cast<uint32_t>(total);
    out.total_packets = ProtocolV2::packetCountForSize(out.total_size);
    out.crc32 = crc.value();
    return InspectResult::Ready;
}

enum class SenderState {
    Idle,
    Preparing,
    WaitingForReady,
    SendingData,
    WaitingForDataAck,
    WaitingForComplete,
    Completed,
    Cancelling,
    Cancelled,
    Failed,
};

enum class SenderEvent {
    NoChange,
    OutboundReady,
    Ignored,
    Completed,
    Cancelled,
    Failed,
};

class SenderSession {
public:
    SenderSession(void* source_context,
                  SourceCallbacks source,
                  uint32_t control_timeout_ms = ProtocolV2::kControlResponseTimeoutMs,
                  uint32_t data_timeout_ms = ProtocolV2::kDataAckTimeoutMs,
                  uint8_t maximum_retries = ProtocolV2::kMaximumRetries,
                  uint32_t inactivity_timeout_ms = ProtocolV2::kSenderInactivityTimeoutMs)
        : source_context_(source_context),
          source_(source),
          control_timeout_ms_(control_timeout_ms),
          data_timeout_ms_(data_timeout_ms),
          maximum_retries_(maximum_retries),
          inactivity_timeout_ms_(inactivity_timeout_ms)
    {
    }

    bool begin(uint32_t transfer_id, const Metadata& metadata, uint64_t now_ms,
               uint32_t resume_from = 0)
    {
        reset();
        state_ = SenderState::Preparing;
        if (transfer_id == 0 || !source_.reset || !source_.read) {
            return fail(ProtocolV2::ErrorCode::StateViolation);
        }
        if (!ProtocolV2::metadataSupported(metadata.total_size,
                                           metadata.total_packets)) {
            return fail(ProtocolV2::ErrorCode::UnsupportedSize);
        }
        if (!FileTypeMetadata::canonical(metadata.extension))
            return fail(ProtocolV2::ErrorCode::InvalidMetadata);
        if (!source_.reset(source_context_)) {
            return fail(ProtocolV2::ErrorCode::SourceRead);
        }

        transfer_id_ = transfer_id;
        metadata_ = metadata;
        last_activity_ms_ = now_ms;
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Start;
        packet.transfer_id = transfer_id_;
        packet.total_size = metadata_.total_size;
        packet.total_packets = metadata_.total_packets;
        packet.crc32 = metadata_.crc32;
        packet.extension = metadata_.extension;
        packet.flags = FileTypeMetadata::empty(metadata_.extension) ? 0 : FileTypeMetadata::kStartExtensionFlag;
        if (resume_from) {
            packet.flags |= ProtocolV2::kResumeStartFlag;
            packet.resume_from = resume_from;
        }
        if (!setOutbound(packet)) {
            return fail(ProtocolV2::ErrorCode::StateViolation);
        }
        state_ = SenderState::WaitingForReady;
        return true;
    }

    void reset()
    {
        state_ = SenderState::Idle;
        error_ = ProtocolV2::ErrorCode::None;
        metadata_ = Metadata{};
        transfer_id_ = 0;
        current_sequence_ = 0;
        current_payload_length_ = 0;
        acknowledged_packets_ = 0;
        acknowledged_bytes_ = 0;
        retry_count_ = 0;
        grouped_ = false;
        window_limit_ = kGroupSize;
        window_size_ = 1;
        total_retries_ = 0;
        early_retries_ = timeout_retries_ = transport_retries_ = nack_retries_ = 0;
        quick_data_acks_ = 0;
        first_data_sent_ms_ = 0;
        early_data_retry_issued_ = false;
        last_activity_ms_ = 0;
        response_deadline_ms_ = 0;
        outbound_ready_ = false;
        waiting_for_response_ = false;
        peer_complete_ = false;
        end_sent_ = false;
        outbound_.fill(0);
    }

    static constexpr unsigned kGroupSize = 3;
    void enableGroupedAcks(bool enabled) { grouped_ = enabled; }
    void setWindowLimit(unsigned n) { if (n >= 1 && n <= SelectiveAck::kMax) window_limit_ = n; }
    unsigned windowSize() const { return window_size_; }
    const ProtocolV2::Frame& groupFrame(unsigned i) const { return group_frames_[i]; }

    bool outboundFrame(ProtocolV2::Frame& out) const
    {
        if (!outbound_ready_) {
            return false;
        }
        out = outbound_;
        return true;
    }

    bool earlyDataRetryPending() const
    {
        return state_ == SenderState::WaitingForDataAck && outbound_ready_ &&
               retry_count_ == 0 && early_data_retry_issued_;
    }

    bool deferEarlyDataRetry(uint64_t now_ms, bool pending_rx)
    {
        const uint64_t deadline = first_data_sent_ms_ + data_timeout_ms_;
        if (!earlyDataRetryPending() ||
            (!pending_rx && now_ms < deadline && deadline - now_ms > kEarlyDataRetryMs)) return false;
        early_data_retry_issued_ = false;
        outbound_ready_ = false;
        waiting_for_response_ = true;
        response_deadline_ms_ = deadline;
        return true;
    }

    bool noteFrameSent(uint64_t now_ms)
    {
        if (!outbound_ready_ || terminal()) {
            return false;
        }
        if (state_ == SenderState::WaitingForComplete) end_sent_ = true;
        outbound_ready_ = false;
        waiting_for_response_ = true;
        response_deadline_ms_ = now_ms + responseTimeoutMs();
        if (state_ == SenderState::WaitingForDataAck && retry_count_ == 0) {
            if (early_data_retry_issued_) {
                // The extra attempt uses the remainder of the original wait.
                response_deadline_ms_ = first_data_sent_ms_ + data_timeout_ms_;
                ++early_retries_;
                ++total_retries_;
            } else {
                first_data_sent_ms_ = now_ms;
                if (!grouped_ && maximum_retries_ && quick_data_acks_ >= kQuickDataAcksRequired &&
                    data_timeout_ms_ > kEarlyDataRetryMs) {
                    response_deadline_ms_ = now_ms + kEarlyDataRetryMs;
                }
            }
        }
        return true;
    }

    SenderEvent onTransportFailure(uint64_t now_ms)
    {
        if (terminal()) {
            return terminalEvent();
        }
        waiting_for_response_ = false;
        response_deadline_ms_ = now_ms;
        return scheduleRetry(transport_retries_);
    }

    SenderEvent onFrame(const uint8_t* frame, size_t length, uint64_t now_ms)
    {
        if (terminal()) {
            return terminalEvent();
        }

        ProtocolV2::Packet packet{};
        if (ProtocolV2::decode(frame, length, packet) != ProtocolV2::DecodeStatus::Ok) {
            return ignoredResponse();
        }
        if (packet.transfer_id != transfer_id_) {
            return ignoredResponse();
        }

        if (packet.type == ProtocolV2::PacketType::Error) {
            last_activity_ms_ = now_ms;
            waiting_for_response_ = false;
            if (state_ == SenderState::Cancelling &&
                packet.error == ProtocolV2::ErrorCode::Cancelled) {
                state_ = SenderState::Cancelled;
                error_ = ProtocolV2::ErrorCode::Cancelled;
                return SenderEvent::Cancelled;
            }
            fail(packet.error);
            return SenderEvent::Failed;
        }

        switch (state_) {
            case SenderState::WaitingForReady:
                if (packet.type != ProtocolV2::PacketType::Ready) {
                    return ignoredResponse();
                }
                last_activity_ms_ = now_ms;
                waiting_for_response_ = false;
                if (!packet.accepted) {
                    fail(packet.error);
                    return SenderEvent::Failed;
                }
                if (packet.expected_sequence > metadata_.total_packets) {
                    fail(ProtocolV2::ErrorCode::UnexpectedSequence);
                    return SenderEvent::Failed;
                }
                // READY describes bytes accepted by this receiver, including an
                // ACK lost before the previous attempt ended. Rewind even on a
                // retried START, then consume precisely that confirmed prefix.
                if (!source_.reset(source_context_)) {
                    fail(ProtocolV2::ErrorCode::SourceRead);
                    return SenderEvent::Failed;
                }
                acknowledged_bytes_ = packet.expected_sequence == metadata_.total_packets
                    ? metadata_.total_size
                    : packet.expected_sequence * ProtocolV2::kDataPayloadCapacity;
                {
                    std::array<uint8_t, 128> prefix{};
                    uint32_t remaining = acknowledged_bytes_;
                    while (remaining) {
                        const size_t count = remaining < prefix.size() ? remaining : prefix.size();
                        const auto result = source_.read(source_context_, prefix.data(), count);
                        if (!result.bytes_read || result.bytes_read > count ||
                            result.state == ReadState::Error ||
                            (result.state == ReadState::EndOfFile && result.bytes_read < remaining)) {
                            fail(ProtocolV2::ErrorCode::SourceRead);
                            return SenderEvent::Failed;
                        }
                        remaining -= static_cast<uint32_t>(result.bytes_read);
                    }
                }
                current_sequence_ = acknowledged_packets_ = packet.expected_sequence;
                retry_count_ = 0;
                return prepareNextDataOrEnd() ? SenderEvent::OutboundReady
                                              : SenderEvent::Failed;

            case SenderState::WaitingForDataAck:
                if (packet.type == ProtocolV2::PacketType::Nack) {
                    if (packet.expected_sequence < current_sequence_ && grouped_) return ignoredResponse();
                    last_activity_ms_ = now_ms;
                    waiting_for_response_ = false;
                    if (packet.expected_sequence < current_sequence_ ||
                        packet.expected_sequence >= current_sequence_ + window_size_) {
                        fail(ProtocolV2::ErrorCode::UnexpectedSequence);
                        return SenderEvent::Failed;
                    }
                    return scheduleRetry(nack_retries_);
                }
                if (packet.type != ProtocolV2::PacketType::Ack) {
                    return ignoredResponse();
                }
                if (packet.sequence < current_sequence_) {
                    return ignoredResponse();
                }
                if (packet.sequence != current_sequence_ + window_size_ - 1) {
                    fail(ProtocolV2::ErrorCode::UnexpectedSequence);
                    return SenderEvent::Failed;
                }
                recordDataAckTiming(now_ms);
                last_activity_ms_ = now_ms;
                waiting_for_response_ = false;
                retry_count_ = 0;
                acknowledged_packets_ += window_size_;
                acknowledged_bytes_ += current_payload_length_;
                current_sequence_ += window_size_;
                return prepareNextDataOrEnd() ? SenderEvent::OutboundReady
                                              : SenderEvent::Failed;

            case SenderState::WaitingForComplete:
            case SenderState::Cancelling:
                if (!end_sent_ || packet.type != ProtocolV2::PacketType::Complete) {
                    return ignoredResponse();
                }
                last_activity_ms_ = now_ms;
                if (packet.total_size != metadata_.total_size ||
                    packet.crc32 != metadata_.crc32 ||
                    packet.error != ProtocolV2::ErrorCode::None) {
                    fail(ProtocolV2::ErrorCode::InvalidMetadata);
                    return SenderEvent::Failed;
                }
                waiting_for_response_ = false;
                peer_complete_ = true;
                state_ = SenderState::Completed;
                error_ = ProtocolV2::ErrorCode::None;
                return SenderEvent::Completed;

            default:
                fail(ProtocolV2::ErrorCode::StateViolation);
                return SenderEvent::Failed;
        }
    }

    SenderEvent tick(uint64_t now_ms)
    {
        if (terminal()) {
            return terminalEvent();
        }
        if (now_ms < last_activity_ms_ ||
            now_ms - last_activity_ms_ >= inactivity_timeout_ms_) {
            if (state_ == SenderState::Cancelling) {
                fail(ProtocolV2::ErrorCode::CancelUnconfirmed);
                return SenderEvent::Failed;
            }
            fail(ProtocolV2::ErrorCode::Timeout);
            return SenderEvent::Failed;
        }
        if (!waiting_for_response_ || now_ms < response_deadline_ms_) {
            return SenderEvent::NoChange;
        }
        if (state_ == SenderState::WaitingForDataAck) {
            const uint64_t original_deadline = first_data_sent_ms_ + data_timeout_ms_;
            if (retry_count_ == 0 && !early_data_retry_issued_ && now_ms < original_deadline) {
                // A late scheduler wake may leave too little time to send and listen again.
                if (original_deadline - now_ms <= kEarlyDataRetryMs) {
                    response_deadline_ms_ = original_deadline;
                    return SenderEvent::NoChange;
                }
                early_data_retry_issued_ = true;
                outbound_ready_ = true;
                waiting_for_response_ = false;
                return SenderEvent::OutboundReady;
            }
            RuntimeDiagnostics::global().ack_timeouts.add();
        }
        return scheduleRetry(timeout_retries_);
    }

    SenderEvent cancel(uint64_t now_ms,
                       ProtocolV2::ErrorCode reason = ProtocolV2::ErrorCode::Cancelled)
    {
        if (state_ == SenderState::Cancelled) {
            return SenderEvent::Cancelled;
        }
        if (terminal()) {
            return terminalEvent();
        }
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Cancel;
        packet.transfer_id = transfer_id_;
        packet.error = reason == ProtocolV2::ErrorCode::None
                           ? ProtocolV2::ErrorCode::Cancelled : reason;
        if (!setOutbound(packet)) {
            fail(ProtocolV2::ErrorCode::StateViolation);
            return SenderEvent::Failed;
        }
        state_ = SenderState::Cancelling;
        error_ = ProtocolV2::ErrorCode::Cancelled;
        retry_count_ = 0;
        waiting_for_response_ = false;
        last_activity_ms_ = now_ms;
        return SenderEvent::OutboundReady;
    }

    // A local hardware shutdown cannot send or await an RF CANCEL.
    void cancelLocally()
    {
        if (terminal()) return;
        state_ = SenderState::Cancelled;
        error_ = ProtocolV2::ErrorCode::Cancelled;
        outbound_ready_ = false;
        waiting_for_response_ = false;
        response_deadline_ms_ = 0;
    }

    SenderState state() const { return state_; }
    ProtocolV2::ErrorCode error() const { return error_; }
    uint32_t transferId() const { return transfer_id_; }
    uint32_t currentSequence() const { return current_sequence_; }
    uint32_t acknowledgedPackets() const { return acknowledged_packets_; }
    uint32_t acknowledgedBytes() const { return acknowledged_bytes_; }
    uint8_t retryCount() const { return retry_count_; }
    uint32_t earlyRetries() const { return early_retries_; }
    uint32_t timeoutRetries() const { return timeout_retries_; }
    uint32_t transportRetries() const { return transport_retries_; }
    uint32_t nackRetries() const { return nack_retries_; }
    uint32_t totalRetries() const { return total_retries_; }
    uint32_t totalSize() const { return metadata_.total_size; }
    uint32_t totalPackets() const { return metadata_.total_packets; }
    uint32_t crc32() const { return metadata_.crc32; }
    bool peerComplete() const { return peer_complete_; }
    bool terminal() const
    {
        return state_ == SenderState::Completed ||
               state_ == SenderState::Cancelled ||
               state_ == SenderState::Failed;
    }

private:
    bool setOutbound(const ProtocolV2::Packet& packet)
    {
        if (!ProtocolV2::encode(packet, outbound_)) {
            return false;
        }
        outbound_ready_ = true;
        waiting_for_response_ = false;
        response_deadline_ms_ = 0;
        return true;
    }

    bool prepareNextDataOrEnd()
    {
        window_size_ = 1;
        if (current_sequence_ >= metadata_.total_packets) {
            ProtocolV2::Packet end{};
            end.type = ProtocolV2::PacketType::End;
            end.transfer_id = transfer_id_;
            end.total_size = metadata_.total_size;
            end.total_packets = metadata_.total_packets;
            end.crc32 = metadata_.crc32;
            if (!setOutbound(end)) {
                return fail(ProtocolV2::ErrorCode::StateViolation);
            }
            state_ = SenderState::WaitingForComplete;
            return true;
        }

        const unsigned remaining = metadata_.total_packets - current_sequence_;
        window_size_ = grouped_ && remaining > 1 ? std::min<unsigned>(window_limit_, remaining) : 1;
        current_payload_length_ = 0;
        for (unsigned i = 0; i < window_size_; ++i) {
            ProtocolV2::Packet data{};
            if (!readData(current_sequence_ + i, data)) return false;
            if (!ProtocolV2::encode(data, group_frames_[i])) return fail(ProtocolV2::ErrorCode::StateViolation);
            current_payload_length_ += data.payload_length;
        }
        outbound_ = group_frames_[0];
        outbound_ready_ = true;
        waiting_for_response_ = false;
        response_deadline_ms_ = 0;
        early_data_retry_issued_ = false;
        state_ = SenderState::WaitingForDataAck;
        return true;
    }

    bool readData(uint32_t sequence, ProtocolV2::Packet& data)
    {
        const size_t expected = ProtocolV2::expectedPayloadLength(
            metadata_.total_size, metadata_.total_packets, sequence);
        if (expected == 0 || sequence > UINT16_MAX) {
            return fail(ProtocolV2::ErrorCode::UnsupportedSize);
        }

        data.type = ProtocolV2::PacketType::Data;
        data.transfer_id = transfer_id_;
        data.sequence = static_cast<uint16_t>(sequence);
        data.payload_length = static_cast<uint8_t>(expected);

        size_t offset = 0;
        while (offset < expected) {
            const ReadResult result = source_.read(
                source_context_, data.payload.data() + offset, expected - offset);
            if (result.bytes_read > expected - offset ||
                result.state == ReadState::Error || result.bytes_read == 0) {
                return fail(ProtocolV2::ErrorCode::SourceRead);
            }
            offset += result.bytes_read;
            if (result.state == ReadState::EndOfFile && offset < expected) {
                return fail(ProtocolV2::ErrorCode::SourceRead);
            }
        }

        return true;
    }

    SenderEvent scheduleRetry(uint32_t& reason_count)
    {
        if (state_ == SenderState::WaitingForDataAck) quick_data_acks_ = 0;
        if (retry_count_ >= maximum_retries_) {
            if (state_ == SenderState::Cancelling) {
                fail(ProtocolV2::ErrorCode::CancelUnconfirmed);
                return SenderEvent::Failed;
            }
            fail(ProtocolV2::ErrorCode::RetryExhausted);
            return SenderEvent::Failed;
        }
        ++retry_count_;
        ++reason_count;
        ++total_retries_;
        outbound_ready_ = true;
        waiting_for_response_ = false;
        return SenderEvent::OutboundReady;
    }

    static SenderEvent ignoredResponse()
    {
        RuntimeDiagnostics::global().rejected_responses.add();
        return SenderEvent::Ignored;
    }

    void recordDataAckTiming(uint64_t now_ms)
    {
        // With a retransmission the sequence can match more than one send.
        if (!waiting_for_response_ || retry_count_ != 0 || now_ms < first_data_sent_ms_) return;
        const uint64_t elapsed = now_ms - first_data_sent_ms_;
        if (early_data_retry_issued_) {
            if (elapsed >= 2 * kEarlyDataRetryMs) quick_data_acks_ = 0;
            return;
        }
        if (elapsed > kQuickDataAckLimitMs) {
            quick_data_acks_ = 0;
        } else if (quick_data_acks_ < kQuickDataAcksRequired) {
            ++quick_data_acks_;
        }
    }

    uint32_t responseTimeoutMs() const
    {
        return state_ == SenderState::WaitingForDataAck
                   ? data_timeout_ms_ : control_timeout_ms_;
    }

    bool fail(ProtocolV2::ErrorCode error)
    {
        state_ = SenderState::Failed;
        error_ = error == ProtocolV2::ErrorCode::None
                     ? ProtocolV2::ErrorCode::StateViolation : error;
        outbound_ready_ = false;
        waiting_for_response_ = false;
        return false;
    }

    SenderEvent terminalEvent() const
    {
        if (state_ == SenderState::Completed) {
            return SenderEvent::Completed;
        }
        if (state_ == SenderState::Cancelled) {
            return SenderEvent::Cancelled;
        }
        return SenderEvent::Failed;
    }

    static constexpr uint32_t kEarlyDataRetryMs = 125;
    static constexpr uint32_t kQuickDataAckLimitMs = 75;
    static constexpr uint8_t kQuickDataAcksRequired = 3;

    void* source_context_ = nullptr;
    SourceCallbacks source_{};
    uint32_t control_timeout_ms_ = ProtocolV2::kControlResponseTimeoutMs;
    uint32_t data_timeout_ms_ = ProtocolV2::kDataAckTimeoutMs;
    uint8_t maximum_retries_ = ProtocolV2::kMaximumRetries;
    uint32_t inactivity_timeout_ms_ = ProtocolV2::kSenderInactivityTimeoutMs;
    SenderState state_ = SenderState::Idle;
    ProtocolV2::ErrorCode error_ = ProtocolV2::ErrorCode::None;
    Metadata metadata_{};
    uint32_t transfer_id_ = 0;
    uint32_t current_sequence_ = 0;
    uint16_t current_payload_length_ = 0;
    uint32_t acknowledged_packets_ = 0;
    uint32_t acknowledged_bytes_ = 0;
    uint8_t retry_count_ = 0;
    uint32_t total_retries_ = 0;
    uint32_t early_retries_ = 0, timeout_retries_ = 0, transport_retries_ = 0, nack_retries_ = 0;
    uint64_t first_data_sent_ms_ = 0;
    uint8_t quick_data_acks_ = 0;
    bool early_data_retry_issued_ = false;
    uint64_t last_activity_ms_ = 0;
    uint64_t response_deadline_ms_ = 0;
    bool grouped_ = false;
    unsigned window_size_ = 1;
    unsigned window_limit_ = kGroupSize;
    std::array<ProtocolV2::Frame, SelectiveAck::kMax> group_frames_{};
    ProtocolV2::Frame outbound_{};
    bool outbound_ready_ = false;
    bool waiting_for_response_ = false;
    bool peer_complete_ = false;
    bool end_sent_ = false;
};

enum class SinkPrepareResult {
    Ready,
    CleanupFailed,
    OpenFailed,
};

struct SinkCallbacks {
    SinkPrepareResult (*prepare)(void* context,
                                 uint32_t transfer_id,
                                 uint32_t total_size) = nullptr;
    size_t (*write)(void* context, const uint8_t* data, size_t length) = nullptr;
    bool (*close)(void* context) = nullptr;
    bool (*publish)(void* context) = nullptr;
    bool (*remove_partial)(void* context) = nullptr;
    // Reopen only after checking the retained length and prefix CRC on disk.
    bool (*resume)(void* context, uint32_t transfer_id,
                   uint32_t bytes, uint32_t crc32) = nullptr;
    FILE* (*gap_file)(void*,std::string&) = nullptr;
};

enum class ReceiverState {
    Idle,
    Receiving,
    WaitingForEnd,
    Verifying,
    Publishing,
    Completed,
    Cancelled,
    Failed,
};

enum class ReceiverEvent {
    Ignored,
    ResponseReady,
    DataAccepted,
    Duplicate,
    Completed,
    Cancelled,
    TimedOut,
    Failed,
};

class ReceiverSession {
public:
    ReceiverEvent onGapPacket(const ProtocolV2::Packet& p,bool parity,uint64_t now,ProtocolV2::Frame& response) {
        using Type=ProtocolV2::PacketType;
        resume_enabled_=false;
        if(p.type==Type::Start) {
            if(p.transfer_id==transfer_id_ && (state_==ReceiverState::Completed || state_==ReceiverState::Cancelled))
                return ReceiverEvent::Ignored;
            const bool already=active();
            auto ev=onPacket(p,now,response);
            if(already || !active() || p.transfer_id!=transfer_id_) return ev;
            std::string internal;
            FILE* file=sink_.gap_file?sink_.gap_file(sink_context_,internal):nullptr;
            gap_active_=true;
            if(!gap_.begin(file,internal,metadata_.total_size,metadata_.total_packets))
                return failWithResponse(ProtocolV2::ErrorCode::SinkWrite,0,response);
            if(metadata_.total_packets) return ev;
        } else {
            if(!active() || !gap_active_ || p.transfer_id!=transfer_id_) return ReceiverEvent::Ignored;
            if(p.type==Type::Cancel) return onPacket(p,now,response);
            if (p.type == Type::End) {
                if (p.total_packets == metadata_.total_packets &&
                    p.total_size == metadata_.total_size && p.crc32 == metadata_.crc32)
                    last_activity_ms_ = now;
                return ReceiverEvent::Ignored;
            }
            if(p.type!=Type::Data) return ReceiverEvent::Ignored;
            last_activity_ms_=now;
            uint32_t before=accepted_packets_;
            if(!gap_.accept(p,parity)) return failWithResponse(ProtocolV2::ErrorCode::SinkWrite,accepted_packets_,response);
            accepted_bytes_=gap_.bytes(); accepted_packets_=gap_.packets(); expected_sequence_=accepted_packets_;
            if(accepted_packets_!=metadata_.total_packets)
                return accepted_packets_>before?ReceiverEvent::DataAccepted:ReceiverEvent::Ignored;
        }
        if(!gap_.checksum(crc_)) return failWithResponse(ProtocolV2::ErrorCode::SinkWrite,accepted_packets_,response);
        gap_.reset();gap_active_=false;
        state_=ReceiverState::WaitingForEnd;
        ProtocolV2::Packet end{};
        end.type=Type::End;end.transfer_id=transfer_id_;end.total_packets=metadata_.total_packets;
        end.total_size=metadata_.total_size;end.crc32=metadata_.crc32;
        return handleEnd(end,now,response);
    }
    void setResumeEnabled(bool enabled) { resume_enabled_ = enabled; }
    bool resumable() const { return resume_enabled_ && storage_present_ && !cleanup_failed_; }
    ReceiverSession(void* sink_context,
                    SinkCallbacks sink,
                    uint32_t inactivity_timeout_ms = ProtocolV2::kReceiverInactivityTimeoutMs)
        : sink_context_(sink_context),
          sink_(sink),
          inactivity_timeout_ms_(inactivity_timeout_ms)
    {
    }

    ReceiverEvent onFrame(const uint8_t* frame,
                          size_t length,
                          uint64_t now_ms,
                          ProtocolV2::Frame& response)
    {
        ProtocolV2::Packet packet{};
        const ProtocolV2::DecodeStatus decoded = ProtocolV2::decode(frame, length, packet);
        if (decoded != ProtocolV2::DecodeStatus::Ok) {
            uint32_t transfer_id = 0;
            if (!ProtocolV2::peekTransferId(frame, length, transfer_id)) {
                return ReceiverEvent::Ignored;
            }
            const ProtocolV2::ErrorCode error =
                decoded == ProtocolV2::DecodeStatus::UnsupportedVersion
                    ? ProtocolV2::ErrorCode::UnsupportedVersion
                    : ProtocolV2::ErrorCode::InvalidFrame;
            if (active() && transfer_id == transfer_id_) {
                return failWithResponse(error, expected_sequence_, response);
            }
            return makeError(transfer_id, error, 0, response)
                       ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        }
        return onPacket(packet, now_ms, response);
    }

    ReceiverEvent onPacket(const ProtocolV2::Packet& packet,
                           uint64_t now_ms,
                           ProtocolV2::Frame& response)
    {
        if (packet.type == ProtocolV2::PacketType::Start) {
            return handleStart(packet, now_ms, response);
        }

        if (packet.transfer_id != transfer_id_) {
            return ReceiverEvent::Ignored;
        }

        if (packet.type == ProtocolV2::PacketType::Cancel) {
            if (state_ == ReceiverState::Completed)
                return makeComplete(response) ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
            if (state_ == ReceiverState::Cancelled) {
                return makeError(packet.transfer_id,
                                 ProtocolV2::ErrorCode::Cancelled,
                                 expected_sequence_, response)
                           ? ReceiverEvent::Cancelled : ReceiverEvent::Failed;
            }
            if (!active() && !resumable()) {
                return ReceiverEvent::Ignored;
            }
            last_activity_ms_ = now_ms;
            (void)abortStorage(ProtocolV2::ErrorCode::Cancelled,
                               ReceiverState::Cancelled);
            return makeError(packet.transfer_id,
                             ProtocolV2::ErrorCode::Cancelled,
                             expected_sequence_, response)
                       ? ReceiverEvent::Cancelled : ReceiverEvent::Failed;
        }

        if (packet.type == ProtocolV2::PacketType::Data) {
            return handleData(packet, now_ms, response);
        }
        if (packet.type == ProtocolV2::PacketType::End) {
            return handleEnd(packet, now_ms, response);
        }

        if (active()) {
            last_activity_ms_ = now_ms;
            return makeError(packet.transfer_id,
                             ProtocolV2::ErrorCode::UnexpectedPacket,
                             expected_sequence_, response)
                       ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        }
        return ReceiverEvent::Ignored;
    }

    bool finishGapPasses(const ProtocolV2::Packet& end)
    {
        if (!active() || !gap_active_ || transfer_id_ != end.transfer_id ||
            end.total_size != metadata_.total_size || end.total_packets != metadata_.total_packets ||
            end.crc32 != metadata_.crc32) return false;
        (void)abortStorage(ProtocolV2::ErrorCode::PacketCountMismatch, ReceiverState::Failed);
        return true;
    }

    ReceiverEvent tick(uint64_t now_ms, ProtocolV2::Frame& response)
    {
        if (!active()) {
            return ReceiverEvent::Ignored;
        }
        if (now_ms >= last_activity_ms_ &&
            now_ms - last_activity_ms_ < inactivity_timeout_ms_) {
            return ReceiverEvent::Ignored;
        }
        const uint32_t id = transfer_id_;
        if (resume_enabled_ && sink_.resume && storage_open_) {
            storage_open_ = false;
            if (sink_.close && sink_.close(sink_context_)) {
                state_ = ReceiverState::Failed;
                error_ = ProtocolV2::ErrorCode::Timeout;
            } else {
                (void)abortStorage(ProtocolV2::ErrorCode::SinkWrite, ReceiverState::Failed);
            }
        } else {
            (void)abortStorage(ProtocolV2::ErrorCode::Timeout, ReceiverState::Failed);
        }
        if (!makeError(id, ProtocolV2::ErrorCode::Timeout,
                       expected_sequence_, response)) {
            return ReceiverEvent::Failed;
        }
        return ReceiverEvent::TimedOut;
    }

    bool reset()
    {
        const bool cleaned = cleanupStorage();
        if (!cleaned) {
            state_ = ReceiverState::Failed;
            error_ = ProtocolV2::ErrorCode::CleanupFailed;
            return false;
        }
        clearSession();
        return true;
    }

    bool abort(ProtocolV2::ErrorCode error = ProtocolV2::ErrorCode::Cancelled)
    {
        if (!active() && !storage_open_ && !storage_present_) {
            return true;
        }
        return abortStorage(
            error == ProtocolV2::ErrorCode::None
                ? ProtocolV2::ErrorCode::Cancelled : error,
            ReceiverState::Cancelled);
    }

    ReceiverState state() const { return state_; }
    ProtocolV2::ErrorCode error() const { return error_; }
    bool active() const
    {
        return state_ == ReceiverState::Receiving ||
               state_ == ReceiverState::WaitingForEnd ||
               state_ == ReceiverState::Verifying ||
               state_ == ReceiverState::Publishing;
    }
    bool complete() const { return state_ == ReceiverState::Completed; }
    bool cleanupFailed() const { return cleanup_failed_; }
    uint32_t transferId() const { return transfer_id_; }
    uint32_t expectedSequence() const { return expected_sequence_; }
    uint32_t acceptedPackets() const { return accepted_packets_; }
    uint32_t acceptedBytes() const { return accepted_bytes_; }
    uint32_t totalPackets() const { return metadata_.total_packets; }
    uint32_t totalSize() const { return metadata_.total_size; }
    uint32_t expectedCrc32() const { return metadata_.crc32; }
    std::string_view fileExtension() const { return FileTypeMetadata::view(metadata_.extension); }
    uint32_t calculatedCrc32() const { return crc_.value(); }
    uint64_t lastActivityMs() const { return last_activity_ms_; }
    uint32_t timeoutMs() const { return inactivity_timeout_ms_; }

private:
    bool callbacksValid() const
    {
        return sink_.prepare && sink_.write && sink_.close &&
               sink_.publish && sink_.remove_partial;
    }

    ReceiverEvent handleStart(const ProtocolV2::Packet& packet,
                              uint64_t now_ms,
                              ProtocolV2::Frame& response)
    {
        for (uint32_t retired : retired_ids_) {
            if (retired != 0 && packet.transfer_id == retired) return ReceiverEvent::Ignored;
        }
        if (!FileTypeMetadata::startMetadataValid(packet.flags & ~ProtocolV2::kResumeStartFlag,
                                                  packet.extension))
            return makeReady(packet.transfer_id, false, 0, ProtocolV2::ErrorCode::InvalidMetadata, response)
                ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        const Metadata incoming{
            packet.total_size,
            packet.total_packets,
            packet.crc32,
            packet.extension,
        };
        if (!ProtocolV2::metadataSupported(incoming.total_size,
                                           incoming.total_packets)) {
            return makeReady(packet.transfer_id, false, 0,
                             ProtocolV2::ErrorCode::UnsupportedSize, response)
                       ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        }

        if (packet.transfer_id == transfer_id_ && state_ != ReceiverState::Idle &&
            !metadataEqual(incoming, metadata_))
            return makeReady(packet.transfer_id, false, 0, ProtocolV2::ErrorCode::Busy, response)
                ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        // A fresh START can never claim a different attempt's checkpoint.
        const bool same_lineage = packet.transfer_id == transfer_id_ ||
            (packet.resume_from && (packet.resume_from == transfer_id_ || packet.resume_from == lineage_id_));
        // COMPLETE may have been lost after publication. Recheck the saved file
        // before confirming its full offset; END will repeat COMPLETE without
        // writing a duplicate file. A removed/changed file starts fresh below.
        if (resume_enabled_ && state_ == ReceiverState::Completed && same_lineage &&
            metadataEqual(incoming, metadata_) && sink_.resume &&
            sink_.resume(sink_context_, packet.transfer_id, accepted_bytes_, crc_.value())) {
            adoptTransferId(packet.transfer_id);
            last_activity_ms_ = now_ms;
            return makeReady(transfer_id_, true, expected_sequence_, ProtocolV2::ErrorCode::None, response)
                ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        }
        // A fresh GUI transmission has a fresh ID. Match the complete file
        // identity before adopting it; stale frames retain their old ID.
        if (same_lineage && resumable() && sink_.resume && metadataEqual(incoming, metadata_) &&
            (active() || (state_ == ReceiverState::Failed && error_ == ProtocolV2::ErrorCode::Timeout)) &&
            !(active() && packet.transfer_id == transfer_id_)) {
            const bool closed = !storage_open_ || (sink_.close && sink_.close(sink_context_));
            storage_open_ = false;
            if (closed && sink_.resume(sink_context_, packet.transfer_id, accepted_bytes_, crc_.value())) {
                storage_open_ = true;
                adoptTransferId(packet.transfer_id);
                last_activity_ms_ = now_ms;
                state_ = expected_sequence_ == metadata_.total_packets
                    ? ReceiverState::WaitingForEnd : ReceiverState::Receiving;
                error_ = ProtocolV2::ErrorCode::None;
                return makeReady(transfer_id_, true, expected_sequence_, error_, response)
                    ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
            }
            // A missing, truncated or corrupt checkpoint is never appended to.
            // Clean it and let the ordinary fresh START below select offset 0.
            if (!cleanupStorage()) {
                state_ = ReceiverState::Failed;
                error_ = ProtocolV2::ErrorCode::CleanupFailed;
                return makeReady(packet.transfer_id, false, 0, error_, response)
                    ? ReceiverEvent::Failed : ReceiverEvent::Failed;
            }
            state_ = ReceiverState::Failed;
            error_ = ProtocolV2::ErrorCode::SinkOpen;
        }
        if (active()) {
            if (packet.transfer_id == transfer_id_ && metadataEqual(incoming, metadata_)) {
                last_activity_ms_ = now_ms;
                return makeReady(packet.transfer_id, true, expected_sequence_,
                                 ProtocolV2::ErrorCode::None, response)
                           ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
            }
            return makeReady(packet.transfer_id, false, 0,
                             ProtocolV2::ErrorCode::Busy, response)
                       ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        }

        if ((storage_open_ || storage_present_) && !cleanupStorage()) {
            state_ = ReceiverState::Failed;
            error_ = ProtocolV2::ErrorCode::CleanupFailed;
            return makeReady(packet.transfer_id, false, 0,
                             ProtocolV2::ErrorCode::CleanupFailed, response)
                       ? ReceiverEvent::Failed : ReceiverEvent::Failed;
        }
        if (!callbacksValid()) {
            state_ = ReceiverState::Failed;
            error_ = ProtocolV2::ErrorCode::StateViolation;
            return makeReady(packet.transfer_id, false, 0,
                             error_, response)
                       ? ReceiverEvent::Failed : ReceiverEvent::Failed;
        }

        if (transfer_id_ && transfer_id_ != packet.transfer_id) adoptTransferId(packet.transfer_id);
        clearSession(true);
        transfer_id_ = packet.transfer_id;
        lineage_id_ = packet.resume_from ? packet.resume_from : packet.transfer_id;
        metadata_ = incoming;
        const SinkPrepareResult prepared =
            sink_.prepare(sink_context_, transfer_id_, metadata_.total_size);
        if (prepared != SinkPrepareResult::Ready) {
            error_ = prepared == SinkPrepareResult::CleanupFailed
                         ? ProtocolV2::ErrorCode::CleanupFailed
                         : ProtocolV2::ErrorCode::SinkOpen;
            state_ = ReceiverState::Failed;
            storage_present_ = prepared == SinkPrepareResult::CleanupFailed;
            return makeReady(packet.transfer_id, false, 0, error_, response)
                       ? ReceiverEvent::Failed : ReceiverEvent::Failed;
        }

        storage_open_ = true;
        storage_present_ = true;
        crc_.reset();
        last_activity_ms_ = now_ms;
        state_ = metadata_.total_packets == 0
                     ? ReceiverState::WaitingForEnd : ReceiverState::Receiving;
        error_ = ProtocolV2::ErrorCode::None;
        return makeReady(packet.transfer_id, true, 0,
                         ProtocolV2::ErrorCode::None, response)
                   ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
    }

    ReceiverEvent handleData(const ProtocolV2::Packet& packet,
                             uint64_t now_ms,
                             ProtocolV2::Frame& response)
    {
        if (!active()) {
            return ReceiverEvent::Ignored;
        }
        last_activity_ms_ = now_ms;

        const uint32_t sequence = packet.sequence;
        if (sequence < expected_sequence_) {
            return makeAck(packet.sequence, response)
                       ? ReceiverEvent::Duplicate : ReceiverEvent::Failed;
        }
        if (sequence > expected_sequence_) {
            return makeNack(expected_sequence_,
                            ProtocolV2::ErrorCode::UnexpectedSequence, response)
                       ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        }
        if (state_ == ReceiverState::WaitingForEnd ||
            expected_sequence_ >= metadata_.total_packets) {
            return failWithResponse(ProtocolV2::ErrorCode::PacketCountMismatch,
                                    expected_sequence_, response);
        }

        const size_t expected_length = ProtocolV2::expectedPayloadLength(
            metadata_.total_size, metadata_.total_packets, expected_sequence_);
        if (expected_length == 0 || packet.payload_length != expected_length) {
            return failWithResponse(ProtocolV2::ErrorCode::ByteCountMismatch,
                                    expected_sequence_, response);
        }

        const size_t written = sink_.write(
            sink_context_, packet.payload.data(), packet.payload_length);
        if (written != packet.payload_length) {
            return failWithResponse(ProtocolV2::ErrorCode::SinkWrite,
                                    expected_sequence_, response);
        }

        crc_.update(packet.payload.data(), packet.payload_length);
        ++accepted_packets_;
        accepted_bytes_ += packet.payload_length;
        ++expected_sequence_;
        if (expected_sequence_ == metadata_.total_packets) {
            state_ = ReceiverState::WaitingForEnd;
        }
        return makeAck(packet.sequence, response)
                   ? ReceiverEvent::DataAccepted : ReceiverEvent::Failed;
    }

    ReceiverEvent handleEnd(const ProtocolV2::Packet& packet,
                            uint64_t now_ms,
                            ProtocolV2::Frame& response)
    {
        if (state_ == ReceiverState::Completed) {
            if (packet.total_size == metadata_.total_size &&
                packet.total_packets == metadata_.total_packets &&
                packet.crc32 == metadata_.crc32) {
                return makeComplete(response)
                           ? ReceiverEvent::Completed : ReceiverEvent::Failed;
            }
            return ReceiverEvent::Ignored;
        }
        if (!active()) {
            return ReceiverEvent::Ignored;
        }
        last_activity_ms_ = now_ms;
        if (state_ != ReceiverState::WaitingForEnd) {
            return makeNack(expected_sequence_,
                            ProtocolV2::ErrorCode::UnexpectedSequence, response)
                       ? ReceiverEvent::ResponseReady : ReceiverEvent::Failed;
        }
        if (packet.total_packets != metadata_.total_packets ||
            packet.total_packets != accepted_packets_) {
            return failWithResponse(ProtocolV2::ErrorCode::PacketCountMismatch,
                                    expected_sequence_, response);
        }
        if (packet.total_size != metadata_.total_size ||
            packet.total_size != accepted_bytes_) {
            return failWithResponse(ProtocolV2::ErrorCode::ByteCountMismatch,
                                    expected_sequence_, response);
        }
        if (packet.crc32 != metadata_.crc32) {
            return failWithResponse(ProtocolV2::ErrorCode::InvalidMetadata,
                                    expected_sequence_, response);
        }

        state_ = ReceiverState::Verifying;
        storage_open_ = false;
        if (!sink_.close(sink_context_)) {
            return failWithResponse(ProtocolV2::ErrorCode::SinkClose,
                                    expected_sequence_, response);
        }
        if (crc_.value() != metadata_.crc32) {
            return failWithResponse(ProtocolV2::ErrorCode::CrcMismatch,
                                    expected_sequence_, response);
        }

        state_ = ReceiverState::Publishing;
        if (!sink_.publish(sink_context_)) {
            return failWithResponse(ProtocolV2::ErrorCode::PublicationFailed,
                                    expected_sequence_, response);
        }
        storage_present_ = false;
        state_ = ReceiverState::Completed;
        error_ = ProtocolV2::ErrorCode::None;
        return makeComplete(response)
                   ? ReceiverEvent::Completed : ReceiverEvent::Failed;
    }

    ReceiverEvent failWithResponse(ProtocolV2::ErrorCode error,
                                   uint32_t relevant_sequence,
                                   ProtocolV2::Frame& response)
    {
        const uint32_t id = transfer_id_;
        (void)abortStorage(error, ReceiverState::Failed);
        if (!makeError(id, error, relevant_sequence, response)) {
            return ReceiverEvent::Failed;
        }
        return ReceiverEvent::Failed;
    }

    bool abortStorage(ProtocolV2::ErrorCode error, ReceiverState final_state)
    {
        state_ = final_state;
        error_ = error;
        const bool cleaned = cleanupStorage();
        if (!cleaned) {
            error_ = ProtocolV2::ErrorCode::CleanupFailed;
        }
        return cleaned;
    }

    bool cleanupStorage()
    {
        gap_.reset(); gap_active_=false;
        bool ok = true;
        if (storage_open_) {
            storage_open_ = false;
            if (!sink_.close || !sink_.close(sink_context_)) {
                ok = false;
            }
        }
        if (storage_present_) {
            if (!sink_.remove_partial || !sink_.remove_partial(sink_context_)) {
                ok = false;
            } else {
                storage_present_ = false;
            }
        }
        cleanup_failed_ = !ok;
        return ok;
    }

    void clearSession(bool preserve_retired = false)
    {
        state_ = ReceiverState::Idle;
        error_ = ProtocolV2::ErrorCode::None;
        metadata_ = Metadata{};
        transfer_id_ = 0;
        lineage_id_ = 0;
        expected_sequence_ = 0;
        accepted_packets_ = 0;
        accepted_bytes_ = 0;
        last_activity_ms_ = 0;
        crc_.reset();
        cleanup_failed_ = false;
        storage_open_ = false;
        storage_present_ = false;
        if (!preserve_retired) {
            retired_ids_.fill(0);
            retired_id_next_ = 0;
        }
    }

    void adoptTransferId(uint32_t id)
    {
        if (id == transfer_id_) return;
        // Keep the most recent retired IDs so ordinary retries remain protected
        // without exhausting the receiver after repeated same-file transfers.
        retired_ids_[retired_id_next_] = transfer_id_;
        retired_id_next_ = (retired_id_next_ + 1) % retired_ids_.size();
        transfer_id_ = id;
    }

    bool makeReady(uint32_t transfer_id,
                   bool accepted,
                   uint32_t expected_sequence,
                   ProtocolV2::ErrorCode error,
                   ProtocolV2::Frame& response) const
    {
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Ready;
        packet.transfer_id = transfer_id;
        packet.accepted = accepted;
        packet.expected_sequence = expected_sequence;
        packet.error = error;
        return ProtocolV2::encode(packet, response);
    }

    bool makeAck(uint16_t sequence, ProtocolV2::Frame& response) const
    {
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Ack;
        packet.transfer_id = transfer_id_;
        packet.sequence = sequence;
        return ProtocolV2::encode(packet, response);
    }

    bool makeNack(uint32_t expected_sequence,
                  ProtocolV2::ErrorCode error,
                  ProtocolV2::Frame& response) const
    {
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Nack;
        packet.transfer_id = transfer_id_;
        packet.expected_sequence = expected_sequence;
        packet.error = error;
        return ProtocolV2::encode(packet, response);
    }

    bool makeComplete(ProtocolV2::Frame& response) const
    {
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Complete;
        packet.transfer_id = transfer_id_;
        packet.total_size = metadata_.total_size;
        packet.crc32 = metadata_.crc32;
        packet.error = ProtocolV2::ErrorCode::None;
        return ProtocolV2::encode(packet, response);
    }

    bool makeError(uint32_t transfer_id,
                   ProtocolV2::ErrorCode error,
                   uint32_t relevant_sequence,
                   ProtocolV2::Frame& response) const
    {
        ProtocolV2::Packet packet{};
        packet.type = ProtocolV2::PacketType::Error;
        packet.transfer_id = transfer_id;
        packet.error = error;
        packet.relevant_sequence = relevant_sequence;
        packet.state = static_cast<uint8_t>(state_);
        return ProtocolV2::encode(packet, response);
    }

    static bool metadataEqual(const Metadata& lhs, const Metadata& rhs)
    {
        return lhs.total_size == rhs.total_size &&
               lhs.total_packets == rhs.total_packets &&
               lhs.crc32 == rhs.crc32 && lhs.extension == rhs.extension;
    }

    GapFile::Store gap_;
    bool gap_active_=false;
    void* sink_context_ = nullptr;
    SinkCallbacks sink_{};
    uint32_t inactivity_timeout_ms_ = ProtocolV2::kReceiverInactivityTimeoutMs;
    ReceiverState state_ = ReceiverState::Idle;
    ProtocolV2::ErrorCode error_ = ProtocolV2::ErrorCode::None;
    Metadata metadata_{};
    uint32_t transfer_id_ = 0;
    uint32_t lineage_id_ = 0;
    uint32_t expected_sequence_ = 0;
    uint32_t accepted_packets_ = 0;
    uint32_t accepted_bytes_ = 0;
    uint64_t last_activity_ms_ = 0;
    ProtocolV2::Crc32 crc_{};
    bool storage_open_ = false;
    bool storage_present_ = false;
    bool cleanup_failed_ = false;
    bool resume_enabled_ = false;
    std::array<uint32_t, 32> retired_ids_{};
    size_t retired_id_next_ = 0;
};

inline const char* senderStateName(SenderState state)
{
    switch (state) {
        case SenderState::Idle: return "Idle";
        case SenderState::Preparing: return "Preparing";
        case SenderState::WaitingForReady: return "WaitingForReady";
        case SenderState::SendingData: return "SendingData";
        case SenderState::WaitingForDataAck: return "WaitingForDataAck";
        case SenderState::WaitingForComplete: return "WaitingForComplete";
        case SenderState::Completed: return "Completed";
        case SenderState::Cancelling: return "Cancelling";
        case SenderState::Cancelled: return "Cancelled";
        case SenderState::Failed: return "Failed";
        default: return "Unknown";
    }
}

inline const char* receiverStateName(ReceiverState state)
{
    switch (state) {
        case ReceiverState::Idle: return "Idle";
        case ReceiverState::Receiving: return "Receiving";
        case ReceiverState::WaitingForEnd: return "WaitingForEnd";
        case ReceiverState::Verifying: return "Verifying";
        case ReceiverState::Publishing: return "Publishing";
        case ReceiverState::Completed: return "Completed";
        case ReceiverState::Cancelled: return "Cancelled";
        case ReceiverState::Failed: return "Failed";
        default: return "Unknown";
    }
}

}  // namespace ReliableTransferV2
