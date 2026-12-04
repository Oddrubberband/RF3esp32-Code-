#pragma once

#include <cstdint>
#include <string>
#include <vector>

// KeyEvent models one contiguous key-up or key-down span for Morse timing.
struct KeyEvent {
    bool key_down = false;      // True while the transmitter should be keyed.
    uint32_t duration_ms = 0;   // Duration of that state.
};

// Morse turns American Standard Code for Information Interchange (ASCII) text
// into timed key-up/key-down events.
//
// The output is useful for any feature that wants to turn a text string into a
// sequence of transmit bursts with standard Morse spacing rules.
class Morse {
public:
    // Encode text using the supplied dot length in milliseconds.
    static std::vector<KeyEvent> encode(const std::string& text, uint32_t dot_ms);
    // Render text as dot/dash Morse symbols for console display.
    static std::string render(const std::string& text);

};

class MorseReceiver {
public:
    enum class Event { None, Letter, Message, Interrupted };
    // Feed successive RPD readings while RX is continuous. Times are milliseconds.
    Event sample(bool high, uint32_t now);
    Event reset();
    const char* text() const { return text_; }

private:
    bool initialized_ = false;
    bool raw_ = false;
    bool stable_ = false;
    bool armed_ = false;
    bool delivered_ = false;
    bool word_gap_ = false;
    uint32_t last_poll_ = 0;
    uint32_t raw_since_ = 0;
    uint32_t stable_since_ = 0;
    char marks_[6]{};
    unsigned mark_count_ = 0;
    char text_[161]{};
    unsigned length_ = 0;
};
