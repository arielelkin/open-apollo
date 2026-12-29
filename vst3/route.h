// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "channel.h"
#include <algorithm>
#include <cmath>

namespace oa {

// One call per ALSA period. The PCM helper never drops or synthesizes
// frames on an active run. Give both independently scheduled clients
// headroom, then use the measured offset down to the individual sample.
class Route {
    static constexpr unsigned prebuffer = 12;
    const unsigned lag;
    uint32_t run = 0;
    uint64_t sent = 0;
    Block reply{};
    Block head{};
    bool buffered = false;
    bool started = false;

    bool take(Channel& client) {
        if (buffered)
            return true;
        for (auto i = 0u; i < Queue::capacity && client.send.pop(head); ++i) {
            if (head.run == run) {
                buffered = true;
                return true;
            }
        }
        return false;
    }

public:
    explicit Route(unsigned lag) : lag(lag) {}
    void reset() {
        run = 0;
        sent = 0;
        buffered = started = false;
    }

    // Negative result means the current run lost synchronization. Its
    // audio is discarded until an explicit transport restart.
    int cycle(Channel& client, const Samples& in, Samples& out) {
        out.fill(0.f);
        auto current = client.run.load(std::memory_order_acquire);
        if (current != run) {
            reset();
            run = current;
        }
        if (!run || client.failed.load(std::memory_order_relaxed) == run)
            return 0;
        if (!started) {
            if (!take(client) || client.send.size() + 1 < prebuffer)
                return 0;
            started = true;
        }
        auto lost = [&] {
            client.failed.store(run, std::memory_order_release);
            return -1;
        };
        if (!take(client) || head.index != uint32_t(sent / quantum))
            return lost();

        for (auto i = 0u; i < quantum; ++i) {
            if (sent + i < lag)
                continue;
            uint64_t frame = sent + i - lag;
            reply.audio[frame % quantum] = in[i];
            if (frame % quantum == quantum - 1) {
                reply.run = run;
                reply.index = uint32_t(frame / quantum);
                if (!client.reply.push(reply))
                    return lost();
            }
        }
        out = head.audio;
        buffered = false;
        sent += quantum;
        return 1;
    }
};
} // namespace oa
