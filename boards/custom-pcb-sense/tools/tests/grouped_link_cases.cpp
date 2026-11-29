// Couples the production sender and receive dispatcher through memory queues.
void checkTransfer(size_t length, int droppedSequence, bool dropAck, bool grouped, bool match) {
    DemoConsoleApp tx, rx;
    tx.manager_.send_success = rx.manager_.send_success = true;
    rx.grouped_ack_ = match ? grouped : !grouped;
    const auto bytes = content(length);
    const std::string name = "group-input.bin";
    { std::ofstream f(buildFilePath(name), std::ios::binary);
      if (length) f.write(reinterpret_cast<const char*>(bytes.data()), length); }
    bool dropped = false;
    unsigned ackCount = 0;
    rx.manager_.wire = [&](const ProtocolV2::Frame& frame) {
        if (frame[4] == static_cast<unsigned>(ProtocolV2::PacketType::Ack)) {
            ++ackCount;
            if (!dropped && dropAck) { dropped = true; return; }
        }
        tx.manager_.inbox.push_back(frame);
    };
    tx.manager_.wire = [&](const ProtocolV2::Frame& frame) {
        if (!dropped && frame[4] == static_cast<unsigned>(ProtocolV2::PacketType::Data) &&
            static_cast<int>(ProtocolV2::loadLe16(frame.data()+9)) == droppedSequence) {
            dropped = true; return;
        }
        rx.manager_.value.state = RadioState::RxListening;
        rx.processRxPayload(frame.data(),frame.size());
    };
    ProtocolTransferReport report;
    prepareTransferReport(report, FileInfo{name,length}, tx.manager_.status(), nextTransferId());
    const bool ok = sendDataFile(tx.manager_, tx.transfer_service_, buildFilePath(name).c_str(),
                                 nullptr, &report, nullptr, nullptr, grouped);
    assert(ok == match);
    assert(report.peer_complete == match);
    if (!match) { assert(!rx.receiver_.complete()); return; }
    const unsigned packets = ProtocolV2::packetCountForSize(length);
    assert(rx.receiver_.complete() && readFile(rx.incoming_file_.final_name) == bytes);
    assert(report.bytes_transferred == length && report.direct_acked == static_cast<int>(packets));
    assert(report.direct_sent == static_cast<int>(packets) && report.last_data_seq == static_cast<int>(packets)-1);
    assert(report.retry_count == report.early + report.timeout + report.transport + report.nack);
    if (dropAck || droppedSequence >= 0) assert(dropped && report.retry_count > 0);
    else assert(ackCount == (grouped ? (packets+2)/3 : packets));
}
int main(int argc, char** argv) {
    assert(argc==2); file_root=argv[1]; std::filesystem::create_directories(file_root);
    for (size_t length : {0u,1u,20u,21u,40u,60u,61u,513u,14535u})
        for (bool grouped : {false,true}) checkTransfer(length,-1,false,grouped,true);
    for(int missed=0; missed<7; ++missed) checkTransfer(127,missed,false,true,true);
    checkTransfer(127,-1,true,true,true);
    checkTransfer(127,-1,false,true,false);
    checkTransfer(127,-1,false,false,false);
    std::puts("28 file-transfer simulation scenarios passed on this profile");
}
