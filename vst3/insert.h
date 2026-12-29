// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "channel.h"
#include <algorithm>
#include <cmath>

namespace oa {

// No compressor in the plug-in. Trim the signal on the way to and from
// the licensed effect, keeping the recorded track and its timing intact.
struct Levels {
    float send = 1.f;
    float receive = 1.f;
    float mix = 1.f;
    bool bypass = false;
};

enum Status { disconnected, filling, live, interrupted, realtimeOnly, need48k, simulation, count };

class Insert {
    struct Frame {
        float dry;
        float wet;
    };
    std::array<Frame, delay> history{};
    Block sending{}, returned{};
    uint64_t frame = 0;
    uint32_t run = 0;
    Channel* link = nullptr;
    Status status = disconnected;

    void fail() {
        status = interrupted;
        link->pluginFailures.fetch_add(1, std::memory_order_release);
        link->run.store(0, std::memory_order_release);
        link = nullptr;
    }
    void receive() {
        for (unsigned i = 0; i < Queue::capacity && link->reply.pop(returned); ++i) {
            if (returned.run != run)
                continue;
            if (returned.index == uint32_t((frame - delay) / quantum)) {
                status = live;
                return;
            }
            break;
        }
        // Never slip a block, reuse old audio or substitute dry material.
        fail();
    }

public:
    void stop() {
        if (link)
            link->run.store(0, std::memory_order_release);
        link = nullptr;
        status = disconnected;
        frame = 0;
    }
    void start(Channel* channel, Status unavailable = disconnected) {
        stop();
        status = unavailable;
        if (!channel || !channel->online.load(std::memory_order_acquire))
            return;
        link = channel;
        // Repeated runs shorter than the latency never call receive().
        // Free old replies before allowing the owner to send new ones.
        for (unsigned n = 0; n < Queue::capacity; ++n)
            if (!link->reply.pop(returned))
                break;
        if (++run == 0)
            ++run;
        link->run.store(run, std::memory_order_release);
        status = filling;
    }
    Status state() const { return status; }
    float sample(float x, const Levels& levels) {
        if (!std::isfinite(x))
            x = 0;
        const auto i = frame % quantum;
        if (link && !i) {
            if (!link->online.load(std::memory_order_acquire) ||
                link->failed.load(std::memory_order_acquire) == run)
                fail();
            else if (frame >= delay)
                receive();
        }
        auto& pending = history[frame % delay];
        const float y = frame < delay ? 0.f :
            pending.dry + (link ? pending.wet * returned.audio[i] : 0.f);
        const float mix = levels.bypass ? 0.f : levels.mix;
        pending = {x * (1.f - mix), levels.receive * mix};
        if (link) {
            sending.audio[i] = std::clamp(x * levels.send, -1.f, 1.f);
            if (i == quantum - 1) {
                sending.run = run;
                sending.index = uint32_t(frame / quantum);
                if (!link->send.push(sending))
                    fail();
            }
        }
        ++frame;
        return std::isfinite(y) ? y : 0.f;
    }
};
} // namespace oa
