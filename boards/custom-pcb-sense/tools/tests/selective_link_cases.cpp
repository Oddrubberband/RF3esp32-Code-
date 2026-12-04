#include <map>
#include <set>

enum class Fault { Clean, OneData, MultiData, FirstWindow, OneQuery, OneBitmap,
                   DataAndBitmap, Duplicate, Noise, Unanswered, Corrupt, WrongMode,
                   SlowWide, Trouble };

static void run(size_t length, int mode, Fault fault) {
    using Frame = ProtocolV2::Frame;
    static const std::string root = file_root;
    static unsigned case_id = 0;
    file_root = root+"/case"+std::to_string(++case_id);
    std::filesystem::create_directories(file_root);
    DemoConsoleApp tx, rx;
    tx.manager_.send_success = rx.manager_.send_success = true;
    rx.manager_.value.state = RadioState::Standby;
    const int rxMode = fault == Fault::WrongMode ? 3 : mode;
    assert(rx.commandPacketSetting("ACKGROUP", {"ACKGROUP", std::to_string(rxMode)}, CommandOrigin::Local));
    const auto input = content(length);
    const std::string filename = "fixture.bin";
    {
        std::ofstream stream(buildFilePath(filename), std::ios::binary);
        stream.write(reinterpret_cast<const char*>(input.data()), input.size());
    }
    const unsigned packets = ProtocolV2::packetCountForSize(length);
    std::vector<unsigned> attempts(packets, 0);
    std::vector<unsigned> widths;
    unsigned queries=0, bitmaps=0, frames=0;
    unsigned troubles=0, inflection=0;
    Frame oldBitmap{};
    bool oldValid=false;
    bool awaitGuard=false;
    uint64_t lastReplyMs=0;
    auto deliver = [&](const Frame &f) {
        rx.manager_.value.state = RadioState::RxListening;
        rx.processRxPayload(f.data(), f.size());
    };
    auto dropOnce = [&](unsigned seq) {
        switch (fault) {
        case Fault::OneData: case Fault::DataAndBitmap: return seq == 5;
        case Fault::MultiData: return seq == 0 || seq == 6 || seq == 23 || seq == 24;
        case Fault::FirstWindow: return seq < 24;
        default: return false;
        }
    };
    rx.manager_.wire = [&](const Frame &f) {
        ++runtime_test_clock_ms;
        if (f[2] == 'B') {
            ++bitmaps;
            if (fault == Fault::Trouble && f[11] == 24 && troubles < 2) {
                ++troubles;
                inflection = queries;
                return;
            }
            if (fault == Fault::Unanswered ||
                ((fault == Fault::OneBitmap || fault == Fault::DataAndBitmap) && bitmaps == 1)) return;
            if (fault == Fault::Noise) {
                Frame bad = f;
                bad[5] ^= 0x80;
                tx.manager_.inbox.push_back(bad);
                if (oldValid && f[9] != oldBitmap[9]) tx.manager_.inbox.push_back(oldBitmap);
                oldValid = true; oldBitmap = f;
            }
        }
        if (f[2]=='B' || f[4]==unsigned(ProtocolV2::PacketType::Ready)) {
            lastReplyMs=runtime_test_clock_ms;
            awaitGuard=true;
        }
        tx.manager_.inbox.push_back(f);
    };
    tx.manager_.wire = [&](const Frame &wire) {
        assert(++frames < 200000);
        ++runtime_test_clock_ms;
        auto f = wire;
        if (f[2] == 'Q') {
            runtime_test_clock_ms += 5;
            if (fault == Fault::SlowWide && f[11] >= 6) runtime_test_clock_ms += 50;
            ++queries; widths.push_back(f[11]);
            if (fault == Fault::OneQuery && queries == 1) return;
        }
        if (f[2] == 'd') {
            if (awaitGuard) {
                assert(runtime_test_clock_ms-lastReplyMs >= 5);
                awaitGuard=false;
            }
            const unsigned seq = ProtocolV2::loadLe16(f.data()+9);
            assert(seq < packets);
            if (++attempts[seq] == 1 && dropOnce(seq)) return;
            if (fault == Fault::Corrupt && seq == 5) f[12] ^= 0x40;
            if (fault == Fault::Duplicate) deliver(f);
        }
        deliver(f);
    };
    ProtocolTransferReport report;
    prepareTransferReport(report, FileInfo{filename,length}, tx.manager_.status(), nextTransferId());
    const bool success = sendDataFile(tx.manager_, tx.transfer_service_, buildFilePath(filename).c_str(),
                                      nullptr, &report, nullptr, nullptr, false, mode);
    const bool expected = fault != Fault::Unanswered && fault != Fault::Corrupt && fault != Fault::WrongMode;
    if (success != expected || report.peer_complete != expected)
        std::cerr << "case size=" << length << " mode=" << mode << " fault=" << int(fault)
                  << " success=" << success << " retries=" << report.retry_count << " err=" << int(report.error)
                  << " RX=" << rx.receiver_.expectedSequence() << " RXerr=" << int(rx.receiver_.error())
                  << " queries=" << queries << " bitmaps=" << bitmaps << std::endl;
    assert(success == expected && report.peer_complete == expected);
    if (!expected) {
        assert(!rx.receiver_.complete() && rx.saved_rx_file_count_ == 0);
        if (fault == Fault::Unanswered) {
            assert(queries > 1 && queries <= 20 && attempts[0] == 1);
        }
        if (fault == Fault::WrongMode) assert(queries == 0);
        return;
    }
    assert(rx.receiver_.complete() && rx.saved_rx_file_count_ == 1);
    assert(readFile(rx.incoming_file_.final_name) == input && report.bytes_transferred == length);
    assert(report.total_bytes == length);
    for (unsigned i = 0; i < packets; ++i) assert(attempts[i] == 1 + unsigned(dropOnce(i)));
    for (unsigned width : widths) assert(width >= 1 && width <= (mode ? unsigned(mode) : 24u));
    if (length) assert(!widths.empty() && bitmaps);
    if (fault == Fault::OneBitmap || fault == Fault::OneQuery) {
        assert(report.retry_count && widths.size() >= 2 && widths[0] == widths[1]);
    }
    if (!mode && length >= 100000 && fault == Fault::Clean) {
        assert(widths.front() == 3);
        std::set<unsigned> seen(widths.begin(), widths.end());
        for (unsigned k : {3u, 6u, 12u, 24u}) assert(seen.count(k));
    }
    if (fault == Fault::SlowWide) {
        assert(std::find(widths.begin(), widths.end(), 6) != widths.end());
        auto first6 = std::find(widths.begin(), widths.end(), 6);
        assert(std::find(first6, widths.end(), 3) != widths.end());
        assert(std::find(widths.begin(), widths.end(), 12) == widths.end());
    }
    if (fault == Fault::Trouble) {
        assert(troubles == 2);
        auto after = widths.begin() + inflection;
        auto smaller = std::find(after, widths.end(), 12);
        assert(smaller != widths.end() && std::find(smaller,widths.end(),24) != widths.end());
    }
}

int main(int argc, char** argv) {
    assert(argc == 2);
    file_root = argv[1]; std::filesystem::create_directories(file_root);
    unsigned cases = 0;
    for (int mode : {6, 12, 24, 0}) {
        for (size_t size : {0u, 1u, 20u, 21u, 239u, 240u, 241u, 255u, 256u,
                            479u, 480u, 481u, 963u, 100000u}) {
            run(size, mode, Fault::Clean); ++cases;
        }
    }
    for (Fault f : {Fault::OneData, Fault::MultiData, Fault::FirstWindow, Fault::OneQuery,
                    Fault::OneBitmap, Fault::DataAndBitmap, Fault::Duplicate, Fault::Noise,
                    Fault::Unanswered, Fault::Corrupt, Fault::WrongMode}) {
        run(1023, 24, f); ++cases;
    }
    // Last DATA sequence 65535 and 65536 total accepted packets must not wrap.
    run(ProtocolV2::kMaxFileSize, 24, Fault::Clean); ++cases;
    run(100000, 0, Fault::SlowWide); ++cases;
    run(100000, 0, Fault::Trouble); ++cases;
    std::cout << cases << " reviewer end-to-end scenarios passed" << std::endl;
}
