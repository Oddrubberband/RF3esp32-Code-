#include "nrf24.hpp"
#include "usb_radio_bench.hpp"
#include "runtime_diagnostics.hpp"

#include <array>

namespace {
constexpr std::array<uint8_t, 5> kDemoAddress = {0x52, 0x46, 0x33, 0x24, 0x01};
#ifndef RF3_NRF24_RF_SETUP
#define RF3_NRF24_RF_SETUP 0x26
#endif
#ifndef RF3_NRF24_TX_CE_PULSE_US
#define RF3_NRF24_TX_CE_PULSE_US 15
#endif
// Default to 250 kbps to trade some peak throughput for a much more forgiving
// link budget and receive timing margin during file transfer. Boards that need
// a different rate can still override this at build time with RF3_NRF24_RF_SETUP.
constexpr uint8_t kDemoRfSetup = RF3_NRF24_RF_SETUP;
constexpr uint32_t kTxCePulseUs = RF3_NRF24_TX_CE_PULSE_US;
constexpr uint32_t kColdPowerUpUs = 4500;
constexpr uint32_t kReliableTurnaroundUs = 5000;
}

Nrf24::Nrf24(Nrf24Hal& hal)
    : hal_(hal),
      static_payload_size_(32),
      packet_rf_setup_(kDemoRfSetup)
{
}

void Nrf24::selectFrontEnd(FrontEndMode mode)
{
#if RF3_AUTOMATIC_FEM
    hal_.frontEnd(mode);
#else
    (void)mode;
#endif
}

void Nrf24::abortTransmit()
{
#if RF3_USB_RADIO_BENCH
    // CE low alone does not abort an in-flight packet. Power down and allow
    // the slowest supported 32-byte frame to drain before removing the PA.
    hal_.ce(false);
    writeReg(0x00, static_cast<uint8_t>(readReg(0x00) & ~0x02u));
#endif
}

bool Nrf24::probe()
{
    // Probe by writing the radio-frequency channel register (RF_CH) and
    // verifying that the written value can be read back. If this fails, Serial
    // Peripheral Interface (SPI) wiring, power, or chip-select handling is
    // wrong.
    const uint8_t old_channel = readReg(0x05);
    const uint8_t test_value = 0x4B;

    writeReg(0x05, test_value);
    const uint8_t read_back = readReg(0x05);
    writeReg(0x05, old_channel);

    return read_back == test_value;
}

bool Nrf24::initDefaults(uint8_t channel)
{
#if RF3_USB_RADIO_BENCH
    if (channel > 83) return false;
#endif
    if (channel > 125) {
        return false;
    }

    if (cw_restore_.valid) stopContinuousCarrier();
    received_packet_ = false;
    // This demo keeps the radio setup intentionally small:
    // - no auto-ack
    // - one enabled receive (RX) pipe
    // - 5-byte addresses
    // - fixed payload width
    // - a fixed packet-mode address/payload layout and the currently selected
    //   radio-frequency (RF) setup
    // - no auto retransmit, because this demo does not use ACKs
    //
    // The individual register values are the bare minimum needed for a
    // predictable static-payload test/demo workflow.
    hal_.ce(false);

    writeReg(0x00, 0x0C);
    writeReg(0x01, 0x00);
    writeReg(0x02, 0x01);
    writeReg(0x03, 0x03);
    writeReg(0x04, 0x00);
    writeReg(0x05, channel);
    writeReg(0x06, packet_rf_setup_);
    writeRegs(0x0A, kDemoAddress.data(), kDemoAddress.size());
    writeRegs(0x10, kDemoAddress.data(), kDemoAddress.size());
    writeReg(0x11, static_payload_size_);
    writeReg(0x1C, 0x00);
    writeReg(0x1D, 0x00);

    if (readReg(0x05) != channel) {
        return false;
    }

    packet_channel_ = channel;
    clearIrq();
    flushTx();
    flushRx();

    return powerUp();
}

bool Nrf24::validSnapshot(uint8_t status, uint8_t fifo)
{
    // STATUS bit 7 and FIFO_STATUS bits 7, 3 and 2 are reserved.
    if ((status & 0x80) || (fifo & 0x8c)) return false;
    // Both registers can be zero with data queued on pipe 0. Reject a stuck-low
    // bus using SETUP_AW, which this driver programs for five-byte addresses.
    return status != 0 || fifo != 0 || readReg(0x03) == 0x03;
}

uint8_t Nrf24::getStatus()
{
    // A no-operation (NOP) Serial Peripheral Interface (SPI) transfer returns
    // the current STATUS byte in the first response byte.
    const uint8_t tx[1] = {0xFF};
    uint8_t rx[1] = {0};

    hal_.spiTxRx(tx, rx, 1);
    return rx[0];
}

uint8_t Nrf24::readReg(uint8_t reg)
{
    // A register read is a two-byte Serial Peripheral Interface (SPI) exchange:
    // command byte first, then one
    // dummy byte that clocks back the register value.
    const uint8_t tx[2] = {static_cast<uint8_t>(reg & 0x1F), 0xFF};
    uint8_t rx[2] = {0, 0};

    hal_.spiTxRx(tx, rx, 2);
    return rx[1];
}

uint8_t Nrf24::readRfPowerLevel()
{
    // RF_SETUP bits 2:1 encode the output power level as a small 0-3 value.
    return static_cast<uint8_t>((readReg(0x06) >> 1) & 0x03);
}

int Nrf24::readAirRateKbps()
{
    const uint8_t setup = readReg(0x06);
    if (!validSnapshot(getStatus(), readReg(0x17)) || (setup & 0x90u)) return 0;
    switch (setup & 0x28u) {
        case 0x20: return 250;
        case 0: return 1000;
        case 0x08: return 2000;
        default: return 0;
    }
}

bool Nrf24::setAirRateKbps(unsigned kbps)
{
    if (kbps != 250 && kbps != 1000 && kbps != 2000) return false;
    const uint8_t bits = kbps == 250 ? 0x20 : kbps == 2000 ? 0x08 : 0;
    const uint8_t setup = (packet_rf_setup_ & ~0x28u) | bits;
    writeReg(0x06, setup);
    if (!validSnapshot(getStatus(), readReg(0x17)) ||
        (readReg(0x06) & 0xBE) != (setup & 0xBE)) return false;
    packet_rf_setup_ = setup;
    return true;
}

bool Nrf24::setRfPowerLevel(uint8_t level)
{
    if (level > 3) {
        return false;
    }

    const uint8_t setting = static_cast<uint8_t>((packet_rf_setup_ & ~0x06u) | (level << 1));
    writeReg(0x06, setting);
    const uint8_t status = getStatus();
    if (!validSnapshot(status, readReg(0x17)) || (readReg(0x06) & 0xBE) != (setting & 0xBE))
        return false;
    packet_rf_setup_ = setting;
    return true;
}

uint8_t Nrf24::readRpd()
{
    // The nRF24 Received Power Detector (RPD) latches when in RX mode and the
    // input exceeds the chip's coarse sensitivity threshold.
    return static_cast<uint8_t>(readReg(0x09) & 0x01);
}

bool Nrf24::disableAutoAck()
{
    writeReg(0x01, 0);
    writeReg(0x04, 0);
    return readReg(0x01) == 0 && readReg(0x04) == 0;
}

void Nrf24::readRegs(uint8_t reg, uint8_t* out, size_t len)
{
    if (!out || len == 0 || len > 32) {
        return;
    }

    // Multi-byte reads work like single-byte reads, but the command is followed
    // by one dummy byte per returned register byte.
    uint8_t tx[33] = {0};
    uint8_t rx[33] = {0};

    tx[0] = static_cast<uint8_t>(reg & 0x1F);
    for (size_t i = 0; i < len; ++i) {
        tx[i + 1] = 0xFF;
    }

    hal_.spiTxRx(tx, rx, len + 1);

    for (size_t i = 0; i < len; ++i) {
        out[i] = rx[i + 1];
    }
}

void Nrf24::writeReg(uint8_t reg, uint8_t value)
{
#if RF3_USB_RADIO_BENCH
    const bool shutting_down = (reg & 0x1F) == 0 && !(value & 0x02);
    if (shutting_down) hal_.ce(false);
#endif
    if ((reg & 0x1F) == 0) rx_active_ = false;
    // The write command is just the register address with bit 5 set.
    const uint8_t tx[2] = {
        static_cast<uint8_t>(0x20 | (reg & 0x1F)),
        value
    };
    uint8_t rx[2] = {0, 0};

    hal_.spiTxRx(tx, rx, 2);
#if RF3_USB_RADIO_BENCH
    if (shutting_down) {
        hal_.delayUs(1500);
        selectFrontEnd(FrontEndMode::Off);
    }
#endif
}

void Nrf24::writeRegs(uint8_t reg, const uint8_t* data, size_t len)
{
    if (!data || len == 0 || len > 32) {
        return;
    }

    // Multi-byte writes are used for address fields or larger payload-like
    // register blocks.
    uint8_t tx[33] = {0};
    uint8_t rx[33] = {0};

    tx[0] = static_cast<uint8_t>(0x20 | (reg & 0x1F));
    for (size_t i = 0; i < len; ++i) {
        tx[i + 1] = data[i];
    }

    hal_.spiTxRx(tx, rx, len + 1);
}

void Nrf24::flushTx()
{
    // The FLUSH_TX command drops any queued transmit (TX) payloads so the next
    // send begins from a clean state.
    const uint8_t tx[1] = {0xE1};
    uint8_t rx[1] = {0};

    hal_.spiTxRx(tx, rx, 1);
}

void Nrf24::flushRx()
{
    // The FLUSH_RX command discards unread receive (RX) payloads when
    // switching modes or recovering from an error.
    const uint8_t tx[1] = {0xE2};
    uint8_t rx[1] = {0};

    hal_.spiTxRx(tx, rx, 1);
}

void Nrf24::clearIrq(bool rx_dr, bool tx_ds, bool max_rt)
{
    // STATUS IRQ bits clear on write-1, so build exactly the mask we want to acknowledge.
    uint8_t value = 0;

    if (rx_dr) {
        value |= (1 << 6);
    }
    if (tx_ds) {
        value |= (1 << 5);
    }
    if (max_rt) {
        value |= (1 << 4);
    }

    writeReg(0x07, value);
}

bool Nrf24::powerUp()
{
    // The power-up bit (PWR_UP) requires a small settling delay before the
    // radio is fully ready.
    uint8_t config = readReg(0x00);
    const bool was_powered = (config & 0x02) != 0;
    config |= (1 << 1);
    writeReg(0x00, config);
    if (!was_powered) hal_.delayUs(kColdPowerUpUs);
    return readReg(0x00) == config && validSnapshot(getStatus(), readReg(0x17));
}

bool Nrf24::powerDown()
{
    if (cw_restore_.valid) stopContinuousCarrier();
    hal_.ce(false);
    // Power-down is immediate from the driver's perspective; the chip handles
    // the lower-level transition internally.
    uint8_t config = readReg(0x00);
    config &= static_cast<uint8_t>(~(1 << 1));
    writeReg(0x00, config);
    return true;
}

bool Nrf24::startRx(bool preservePending)
{
#if RF3_USB_RADIO_BENCH
    if (cw_restore_.valid) stopContinuousCarrier();
#endif
    if (!validSnapshot(getStatus(), readReg(0x17))) {
        (void)stopRx();
        return false;
    }
    // A reliable send can arm RX before returning to the application. Repeated
    // enterRx must keep that live receiver and any early queued response intact.
    if (rx_active_) {
#if RF3_USB_RADIO_BENCH
        if ((readReg(0x00) & 0x03) != 0x03 || readReg(0x05) != packet_channel_) {
            abortTransmit();
            return false;
        }
#endif
        return true;
    }
    // Receive (RX) mode is entered by setting the primary-receive bit
    // (PRIM_RX) and then holding Chip Enable (CE) high.
    hal_.ce(false);

    uint8_t config = readReg(0x00);
    const bool was_powered = (config & 0x02) != 0;
    config |= (1 << 1);
    config |= (1 << 0);
    writeReg(0x00, config);
    if (!was_powered) hal_.delayUs(kColdPowerUpUs);
#if RF3_USB_RADIO_BENCH
    if (readReg(0x00) != config || readReg(0x05) != packet_channel_) {
        abortTransmit();
        return false;
    }
#endif

    clearIrq(!preservePending, true, true);
    if (!preservePending) flushRx();

    selectFrontEnd(FrontEndMode::Rx);
    hal_.ce(true);
    hal_.delayUs(150);
    rx_active_ = true;

    return true;
}

bool Nrf24::stopRx()
{
    // Leaving receive (RX) mode is the inverse: drop Chip Enable (CE) and
    // clear PRIM_RX.
    hal_.ce(false);

    uint8_t config = readReg(0x00);
    config &= static_cast<uint8_t>(~(1 << 0));
    writeReg(0x00, config);

    selectFrontEnd(FrontEndMode::Off);
    return true;
}

bool Nrf24::transmitOnce(const uint8_t* payload, size_t len, uint32_t timeoutUs,
                         bool allowRecovery, bool listenAfterSend)
{
    last_frame_transmitted_ = false;
    if (!payload || len == 0 || len > 32) {
        return false;
    }
#if RF3_USB_RADIO_BENCH
    if (cw_restore_.valid) stopContinuousCarrier();
#endif

    // Anchor at completed payload drain, which is at or after its last on-air
    // bit. Processing/storage time counts toward the symmetric peer turn guard.
    // This applies to ACK/control replies and the sender's next reliable frame.
    if (listenAfterSend && received_packet_) {
        const uint64_t elapsed = hal_.nowUs() - last_rx_read_us_;
        if (elapsed < kReliableTurnaroundUs)
            hal_.delayUs(static_cast<uint32_t>(kReliableTurnaroundUs - elapsed));
    }
    auto attempt_transmit = [&](bool rearm_radio, bool hold_ce_until_done) {
        if (rearm_radio) {
            RuntimeDiagnostics::global().tx_recoveries.add();

            hal_.ce(false);
            writeReg(0x00, 0x0C);
            writeReg(0x01, 0x00);
            writeReg(0x02, 0x01);
            writeReg(0x03, 0x03);
            writeReg(0x04, 0x00);
            writeReg(0x05, packet_channel_);
            writeReg(0x06, packet_rf_setup_);
            writeRegs(0x0A, kDemoAddress.data(), kDemoAddress.size());
            writeRegs(0x10, kDemoAddress.data(), kDemoAddress.size());
            writeReg(0x11, static_payload_size_);
            writeReg(0x1C, 0x00);
            writeReg(0x1D, 0x00);
            clearIrq();
            flushTx();
            flushRx();
            powerUp();
        }

        last_tx_status_ = getStatus();
        last_tx_fifo_status_ = readReg(0x17);
        last_tx_observe_ = readReg(0x08);
        last_tx_timed_out_ = false;
        last_tx_saw_irq_ = false;
        const bool auto_ack_enabled = (readReg(0x01) & 0x01) != 0;

        // Force transmit (TX) mode, queue one payload, then trigger the send
        // with either the normal short CE pulse or the longer hold-high
        // fallback used by some clone modules.
        hal_.ce(false);

        uint8_t config = readReg(0x00);
#if RF3_USB_RADIO_BENCH
        const bool was_powered = (config & 0x02) != 0;
#endif
        config |= (1 << 1);
        config &= static_cast<uint8_t>(~(1 << 0));
        writeReg(0x00, config);
#if RF3_USB_RADIO_BENCH
        if (!was_powered) hal_.delayUs(kColdPowerUpUs);
        writeReg(0x06, packet_rf_setup_);
        if (readReg(0x00) != config || readReg(0x05) != packet_channel_ ||
            (readReg(0x06) & 0xBE) != (packet_rf_setup_ & 0xBE)) {
            abortTransmit();
            return false;
        }
#endif

        clearIrq();
        flushTx();

        uint8_t tx[33] = {0};
        uint8_t rx[33] = {0};

        tx[0] = 0xA0;
        for (size_t i = 0; i < len; ++i) {
            tx[i + 1] = payload[i];
        }

        hal_.spiTxRx(tx, rx, len + 1);

        // Leave extra time between the payload write and CE assertion.
        hal_.delayUs(150);
        selectFrontEnd(FrontEndMode::Tx);
        hal_.ce(true);
        if (!hold_ce_until_done) {
            hal_.delayUs(kTxCePulseUs);
            hal_.ce(false);
        }

                const bool irq_connected = hal_.irqConnected();
        const uint64_t start = hal_.nowUs();
        uint64_t last_status_poll = start;

        while ((hal_.nowUs() - start) < timeoutUs) {
            bool should_read_status = !irq_connected;
            if (irq_connected) {
                const uint64_t now = hal_.nowUs();
                const bool irq_now = hal_.irqAsserted();
                last_tx_saw_irq_ = last_tx_saw_irq_ || irq_now;
                const uint64_t poll_interval_us = listenAfterSend ? 25 : 200;
                should_read_status = irq_now || ((now - last_status_poll) >= poll_interval_us);
            }

            if (!should_read_status) {
                hal_.delayUs(25);
                continue;
            }

            last_status_poll = hal_.nowUs();

            const uint8_t status = getStatus();
            const uint8_t fifo_status = readReg(0x17);
#if RF3_USB_RADIO_BENCH
            if (!validSnapshot(status, fifo_status) || (status & 0x30) == 0x30) {
                abortTransmit();
                flushTx();
                return false;
            }
#endif

            if (status & (1 << 5)) {
                last_frame_transmitted_ = true;
                RuntimeDiagnostics::global().tx_ds.add();
                last_tx_status_ = status;
                last_tx_fifo_status_ = fifo_status;
                last_tx_observe_ = readReg(0x08);
                last_tx_timed_out_ = false;
                hal_.ce(false);
                // Restore receive before manager bookkeeping or host logging.
                // TX_DS confirms the last on-air bit has completed.
                if (listenAfterSend) return startRx(true);
                clearIrq(false, true, false);
                selectFrontEnd(FrontEndMode::Off);
                return true;
            }

            if (status & (1 << 4)) {
                RuntimeDiagnostics::global().tx_max_rt.add();
                last_tx_status_ = status;
                last_tx_fifo_status_ = fifo_status;
                last_tx_observe_ = readReg(0x08);
                last_tx_timed_out_ = false;
                hal_.ce(false);
                abortTransmit();
                selectFrontEnd(FrontEndMode::Off);
                clearIrq(false, false, true);
                flushTx();
                return false;
            }

            // Some real modules appear to dequeue the payload without ever
            // presenting TX_DS cleanly. In no-ACK mode, an empty TX FIFO after
            // launch is a practical fallback indicator that the one-shot send
            // completed.
#if !RF3_AUTOMATIC_FEM
            if (!listenAfterSend && !auto_ack_enabled &&
                (hal_.nowUs() - start) >= 300 &&
                (fifo_status & (1 << 4)) != 0) {
                RuntimeDiagnostics::global().tx_fifo_only.add();
                last_tx_status_ = status;
                last_tx_fifo_status_ = fifo_status;
                last_tx_observe_ = readReg(0x08);
                last_tx_timed_out_ = false;
                hal_.ce(false);
                clearIrq(false, true, true);
                return true;
            }
#else
            (void)auto_ack_enabled;
#endif

            hal_.delayUs(25);
        }

        if (irq_connected) {
            last_tx_saw_irq_ = last_tx_saw_irq_ || hal_.irqAsserted();
        }
        last_tx_status_ = getStatus();
        last_tx_fifo_status_ = readReg(0x17);
        last_tx_observe_ = readReg(0x08);
        RuntimeDiagnostics::global().tx_attempt_timeouts.add();
        last_tx_timed_out_ = true;
        hal_.ce(false);
        abortTransmit();
        selectFrontEnd(FrontEndMode::Off);
        flushTx();
        return false;
    };

    // Try the datasheet-style CE pulse first. If that stalls, fall back to the
    // stronger re-prime-and-hold path that some modules prefer.
    if (attempt_transmit(false, false)) {
        return true;
    }

    // Some clone modules and long-wire bench setups need a stronger re-prime
    // after cold start or a stalled first transmit. Re-apply the known packet
    // configuration and try once more before reporting failure to the app.
    // A confirmed on-air transmission followed by RX rearm failure must not
    // silently retransmit or flush a response through clone recovery.
    return allowRecovery && !last_frame_transmitted_ && attempt_transmit(true, true);
}

bool Nrf24::readOnePacket(uint8_t* out, size_t capacity, size_t& outLen)
{
    outLen = 0;

    if (!out || capacity < static_payload_size_) {
        return false;
    }

    // RX_DR can remain set after the last payload has been drained.
    const uint8_t status = getStatus();
    const uint8_t fifo_status = readReg(0x17);
    if (!validSnapshot(status, fifo_status) || (fifo_status & 0x01)) {
        return false;
    }

    uint8_t tx[33] = {0};
    uint8_t rx[33] = {0};

    tx[0] = 0x61;
    for (size_t i = 0; i < static_payload_size_; ++i) {
        tx[i + 1] = 0xFF;
    }

    hal_.spiTxRx(tx, rx, static_payload_size_ + 1);
    if (rx[0] & 0x80) return false;

    for (size_t i = 0; i < static_payload_size_; ++i) {
        out[i] = rx[i + 1];
    }

    outLen = static_payload_size_;
    clearIrq(true, false, false);
    received_packet_ = true;
    last_rx_read_us_ = hal_.nowUs();
    return true;
}

bool Nrf24::startContinuousCarrier(uint8_t channel, uint8_t rfPowerBits)
{
#if RF3_USB_RADIO_BENCH
    if (channel > 83) return false;
#endif
    if (channel > 125) {
        return false;
    }

    if (cw_mode_ != CwMode::None) {
        stopContinuousCarrier();
    }

    // Save the live radio configuration so stopContinuousCarrier() can restore
    // the normal packet settings after the bench-test carrier stops.
    cw_restore_.valid = true;
    cw_restore_.config = readReg(0x00);
    cw_restore_.en_aa = readReg(0x01);
    cw_restore_.setup_retr = readReg(0x04);
    cw_restore_.rf_ch = readReg(0x05);
    cw_restore_.rf_setup = readReg(0x06);
    readRegs(0x10, cw_restore_.tx_addr, sizeof(cw_restore_.tx_addr));

    const uint8_t rf_setup_base = static_cast<uint8_t>(cw_restore_.rf_setup & 0x29);
    uint8_t config = cw_restore_.config;
    const bool was_powered = (config & (1 << 1)) != 0;
    config |= (1 << 1);
    config &= static_cast<uint8_t>(~(1 << 0));

    hal_.ce(false);
    writeReg(0x00, config);
    writeReg(0x05, channel);
    writeReg(0x06, static_cast<uint8_t>(rf_setup_base | 0x90 | (rfPowerBits & 0x06)));

    clearIrq();
    flushTx();

    if (!was_powered) {
        hal_.delayUs(kColdPowerUpUs);
    }

#if RF3_USB_RADIO_BENCH
    const uint8_t expected_setup = static_cast<uint8_t>(rf_setup_base | 0x90 | (rfPowerBits & 0x06));
    if (readReg(0x00) != config || readReg(0x05) != channel ||
        (readReg(0x06) & 0xBE) != (expected_setup & 0xBE)) {
        stopContinuousCarrier();
        return false;
    }
    cw_mode_ = CwMode::ContWave;
    selectFrontEnd(FrontEndMode::Tx);
    hal_.ce(true);
    hal_.delayUs(150);
    return true;
#else
    // Genuine nRF24L01+ parts support CONT_WAVE. If the bit does not stick,
    // fall back to the older payload-reuse sequence so CW still produces RF
    // output on older radios and some clone modules.
    if ((readReg(0x06) & 0x80) != 0) {
        cw_mode_ = CwMode::ContWave;
        hal_.ce(true);
        hal_.delayUs(150);
        return true;
    }

    constexpr std::array<uint8_t, 5> kCarrierAddress = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
    constexpr std::array<uint8_t, 32> kCarrierPayload = {
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
    };

    config &= static_cast<uint8_t>(~0x0C);
    writeReg(0x00, config);
    writeReg(0x01, 0x00);
    writeReg(0x04, 0x00);
    writeReg(0x05, channel);
    writeReg(0x06, static_cast<uint8_t>(rf_setup_base | 0x10 | (rfPowerBits & 0x06)));
    writeRegs(0x10, kCarrierAddress.data(), kCarrierAddress.size());

    uint8_t tx[33] = {0};
    uint8_t rx[33] = {0};
    tx[0] = 0xA0;
    for (size_t i = 0; i < kCarrierPayload.size(); ++i) {
        tx[i + 1] = kCarrierPayload[i];
    }

    clearIrq();
    flushTx();
    hal_.spiTxRx(tx, rx, sizeof(tx));

    hal_.ce(true);
    hal_.delayUs(15);
    hal_.ce(false);

    const uint64_t start = hal_.nowUs();
    while ((hal_.nowUs() - start) < 2000) {
        const uint8_t status = getStatus();
        if (!validSnapshot(status, readReg(0x17)) || (status & 0x30) == 0x30) {
            stopContinuousCarrier();
            return false;
        }
        if (status & (1 << 5)) {
            clearIrq(false, true, true);

            const uint8_t reuse_tx_payload[1] = {0xE3};
            uint8_t reuse_rx[1] = {0};

            hal_.ce(true);
            hal_.spiTxRx(reuse_tx_payload, reuse_rx, 1);
            cw_mode_ = CwMode::PayloadReuse;
            return true;
        }

        if (status & (1 << 4)) {
            clearIrq(false, false, true);
            flushTx();
            stopContinuousCarrier();
            return false;
        }
    }

    flushTx();
    stopContinuousCarrier();
    return false;
#endif
}

void Nrf24::stopContinuousCarrier()
{
    // Leave continuous-wave (CW) mode by dropping Chip Enable (CE), clearing
    // any queued payload reuse, and restoring the packet-oriented demo setup.
    hal_.ce(false);
#if RF3_USB_RADIO_BENCH
    abortTransmit();
#endif
    clearIrq();
    flushTx();

    if (!cw_restore_.valid) {
        writeReg(0x06, packet_rf_setup_);
        cw_mode_ = CwMode::None;
        return;
    }

    writeReg(0x00, cw_restore_.config);
    writeReg(0x01, cw_restore_.en_aa);
    writeReg(0x04, cw_restore_.setup_retr);
    writeReg(0x05, cw_restore_.rf_ch);
    writeReg(0x06, cw_restore_.rf_setup);
    writeRegs(0x10, cw_restore_.tx_addr, sizeof(cw_restore_.tx_addr));
#if RF3_USB_RADIO_BENCH
    // abortTransmit powered the radio down. Restoring a saved PWR_UP bit
    // starts a new crystal startup even though the following caller reads 1.
    if (cw_restore_.config & 0x02) hal_.delayUs(kColdPowerUpUs);
#endif

    cw_restore_ = CwRestoreState{};
    cw_mode_ = CwMode::None;
}

void Nrf24::setStaticPayloadSize(uint8_t size)
{
    // Tests may shrink or expand the fixed payload width. The main firmware
    // keeps this at 32 bytes to maximize payload bytes per packet.
    static_payload_size_ = size;
}

uint8_t Nrf24::staticPayloadSize() const
{
    return static_payload_size_;
}

bool Nrf24::irqConnected() const
{
    return hal_.irqConnected();
}

bool Nrf24::irqAsserted() const
{
    return hal_.irqAsserted();
}

uint8_t Nrf24::lastTxStatus() const
{
    return last_tx_status_;
}

uint8_t Nrf24::lastTxFifoStatus() const
{
    return last_tx_fifo_status_;
}

uint8_t Nrf24::lastTxObserve() const
{
    return last_tx_observe_;
}

bool Nrf24::lastTxTimedOut() const
{
    return last_tx_timed_out_;
}

bool Nrf24::lastTxSawIrq() const
{
    return last_tx_saw_irq_;
}
