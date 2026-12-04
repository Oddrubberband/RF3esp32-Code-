// Compile against each board's src/morse.cpp and include directory.
#include "morse.hpp"
#include <cassert>
#include <cstdint>
#include <string>
#include <vector>

struct Trace {
    MorseReceiver decoder;
    uint32_t now = UINT32_MAX - 400;
    std::vector<std::string> completed;
    std::vector<std::string> previews;
    void hold(bool high, unsigned duration) {
        for (unsigned t = 0; t < duration; t += 2, now += 2) {
            auto event = decoder.sample(high, now);
            if (event == MorseReceiver::Event::Message) completed.emplace_back(decoder.text());
            if (event == MorseReceiver::Event::Letter) previews.emplace_back(decoder.text());
        }
    }
    void send(const std::string& text, int jitter = 0) {
        hold(false, 100);
        for (const auto& event : Morse::encode(text, 120)) {
            jitter = -jitter;
            hold(event.key_down, static_cast<unsigned>(static_cast<int>(event.duration_ms) + jitter));
        }
        hold(false, 1600);
    }
};

int main() {
    Trace roundtrip;
    const std::string alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ 0123456789";
    roundtrip.send("SOS", 16);
    roundtrip.send(alphabet, 20);
    assert((roundtrip.completed == std::vector<std::string>{"SOS", alphabet}));
    assert(roundtrip.previews.front() == "S");
    assert(roundtrip.previews[1] == "SO");
    Trace noise;
    noise.hold(true, 230);  // already keyed when listening starts
    noise.hold(false, 500);
    noise.hold(true, 10);
    noise.hold(false, 1400);
    noise.hold(true, 2000); // continuous unkeyed carrier
    noise.hold(false, 1600);
    assert(noise.completed.empty());
    Trace glitch;
    glitch.hold(false, 100);
    glitch.hold(true, 60);
    glitch.hold(false, 8);
    glitch.hold(true, 52);
    glitch.hold(false, 1500);
    assert((glitch.completed == std::vector<std::string>{"E"}));
    Trace interrupted;
    interrupted.hold(false, 100);
    interrupted.hold(true, 120);
    interrupted.hold(false, 400);
    assert(interrupted.previews.size() == 1);
    interrupted.now += 100;
    assert(interrupted.decoder.sample(false, interrupted.now) == MorseReceiver::Event::Interrupted);
    interrupted.send("73");
    assert((interrupted.completed == std::vector<std::string>{"73"}));
    Trace bounded;
    const std::string long_text = std::string(158, 'T') + " 123";
    bounded.send(long_text);
    assert(bounded.completed.size() == 2);
    assert(bounded.completed[0] + bounded.completed[1] == long_text);
}
