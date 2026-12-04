#include "morse.hpp"

#include <array>
#include <cctype>
#include <string_view>

namespace {
constexpr std::array<std::string_view, 26> kLetterCodes = {
    ".-",   "-...", "-.-.", "-..",  ".",    "..-.", "--.",  "....", "..",
    ".---", "-.-",  ".-..", "--",   "-.",   "---",  ".--.", "--.-", ".-.",
    "...",  "-",    "..-",  "...-", ".--",  "-..-", "-.--", "--..",
};

constexpr std::array<std::string_view, 10> kDigitCodes = {
    "-----", ".----", "..---", "...--", "....-",
    ".....", "-....", "--...", "---..", "----.",
};

std::string_view symbolFor(char c)
{
    // Lookup uses compact indexed tables for letters and digits.
    const unsigned char upper = static_cast<unsigned char>(std::toupper(static_cast<unsigned char>(c)));
    if (upper >= 'A' && upper <= 'Z') {
        return kLetterCodes[upper - 'A'];
    }

    if (upper >= '0' && upper <= '9') {
        return kDigitCodes[upper - '0'];
    }

    return "";
}

template<typename Emit>
void forEachSymbol(std::string_view text, Emit emit)
{
    bool started = false;
    bool word_gap = false;
    for (char c : text) {
        if (c == ' ') {
            word_gap = started;
            continue;
        }
        const auto symbol = symbolFor(c);
        if (symbol.empty()) continue;
        emit(symbol, started ? (word_gap ? 7 : 3) : 0);
        started = true;
        word_gap = false;
    }
}
}  // namespace

std::vector<KeyEvent> Morse::encode(const std::string& text, uint32_t dot_ms)
{
    std::vector<KeyEvent> events;
    if (dot_ms == 0) return events;
    forEachSymbol(text, [&](std::string_view symbol, unsigned gap) {
        if (gap) events.push_back({false, dot_ms * gap});
        for (size_t i = 0; i < symbol.size(); ++i) {
            if (i) events.push_back({false, dot_ms});
            events.push_back({true, symbol[i] == '-' ? 3 * dot_ms : dot_ms});
        }
    });
    return events;
}

std::string Morse::render(const std::string& text)
{
    std::string out;
    forEachSymbol(text, [&](std::string_view symbol, unsigned gap) {
        if (gap) out += gap == 7 ? " / " : " ";
        out += symbol;
    });
    return out;
}

MorseReceiver::Event MorseReceiver::reset()
{
    const bool partial = length_ != 0 && !delivered_;
    initialized_ = false;
    armed_ = delivered_ = word_gap_ = false;
    mark_count_ = length_ = 0;
    text_[0] = '\0';
    return partial ? Event::Interrupted : Event::None;
}

MorseReceiver::Event MorseReceiver::sample(bool high, uint32_t now)
{
    // The sender uses 120 ms units. Discard a discontinuous observation
    // instead of inferring the carrier state while the radio lock was busy.
    if (!initialized_ || now - last_poll_ > 60) {
        const Event event = reset();
        initialized_ = true;
        raw_ = stable_ = high;
        raw_since_ = stable_since_ = last_poll_ = now;
        return event;
    }
    last_poll_ = now;
    if (raw_ != high) {
        raw_ = high;
        raw_since_ = now;
    }
    if (stable_ != raw_ && now - raw_since_ >= 14) {
        const uint32_t duration = raw_since_ - stable_since_;
        stable_since_ = raw_since_;
        stable_ = raw_;
        if (!stable_ && armed_) {
            const bool dot = duration >= 65 && duration <= 195;
            const bool dash = duration >= 245 && duration <= 490;
            if ((!dot && !dash) || mark_count_ >= 5) return reset();
            marks_[mark_count_++] = dot ? '.' : '-';
        }
    }
    if (stable_ || raw_) return Event::None;
    const uint32_t silence = now - stable_since_;
    if (silence >= 30) armed_ = true;
    if (mark_count_ && silence >= 235) {
        const std::string_view code(marks_, mark_count_);
        char decoded = '?';
        for (unsigned i = 0; i < kLetterCodes.size(); ++i)
            if (kLetterCodes[i] == code) decoded = static_cast<char>('A' + i);
        for (unsigned i = 0; i < kDigitCodes.size(); ++i)
            if (kDigitCodes[i] == code) decoded = static_cast<char>('0' + i);
        if (delivered_) { length_ = 0; delivered_ = false; }
        if (word_gap_ && length_) text_[length_++] = ' ';
        word_gap_ = false;
        text_[length_++] = decoded;
        text_[length_] = '\0';
        mark_count_ = 0;
        // Leave room for both a word separator and the next decoded letter.
        delivered_ = length_ >= sizeof(text_) - 2;
        return delivered_ ? Event::Message : Event::Letter;
    }
    if (length_ && !delivered_) {
        if (silence >= 600) word_gap_ = true;
        if (silence >= 1320) {
            word_gap_ = false;
            delivered_ = true;
            return Event::Message;
        }
    }
    return Event::None;
}
