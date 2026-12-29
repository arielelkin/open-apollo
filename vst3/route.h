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
    ControlPoint demand{};
    Block reply{};
    Block head{};
    bool buffered = false;
    bool started = false;
    bool audible = false;

    bool take(Channel& client) {
        if (buffered)
            return head.run == run;
        for (auto i = 0u; i < Queue::capacity && client.send.pop(head); ++i) {
            // A restart may race this pop. Keep the new run's first
            // block until cycle() observes the generation change.
            if (head.run == run || int32_t(head.run - run) > 0) {
                buffered = true;
                return head.run == run;
            }
        }
        return false;
    }

public:
    explicit Route(unsigned lag) : lag(lag) {}
    const ControlPoint& target() const { return demand; }
    uint32_t playing() const { return run; }
    void reset() {
        run = 0;
        sent = 0;
        buffered = started = audible = false;
        demand = {};
    }

    // A DAW can stop calling process() before deactivating the processor.
    // Latch exhaustion just like any gap. It becomes a plug-in failure at
    // the first request for more audio in that run. A corrupt queue is
    // always an owner failure, whether the DAW resumes or not.
    enum Result { badQueue = -1, idle = 0, exchanged = 1, drained = 2, presetLate = 3 };
    int cycle(Channel& client, const Samples& in, Samples& out) {
        out.fill(0.f);
        auto current = client.run.load(std::memory_order_acquire);
        if (current != run) {
            const bool keep = buffered && head.run == current;
            reset();
            run = current;
            buffered = keep;
            client.controls.confirmed.store(0);
            client.controls.needle.store(noNeedle);
            client.controls.missedRun.store(0);
        }
        if (!run || client.failed.load(std::memory_order_relaxed) == run)
            return 0;
        auto lost = [&](Result reason) {
            client.failed.store(run, std::memory_order_release);
            return reason;
        };
        if (!take(client))
            return !started || buffered ? idle : lost(drained);
        if (head.index != uint32_t(sent / quantum))
            return lost(badQueue);
        demand = head.controls;
        const auto queued = client.send.size() + 1;
        if (!started && queued < prebuffer)
            return idle;
        if (client.run.load(std::memory_order_acquire) != run)
            return idle;

        // Continue processing actual leading silence while a restored
        // preset settles. No program audio has reached the DSP yet. Keep
        // the first nonzero block intact until its own target is confirmed.
        if (!audible && client.controls.enabled.load() && head.audio != Samples{}) {
            if (!demand.revision || client.controls.confirmed.load() != demand.revision) {
                // Allow for another host callback plus two periods of
                // scheduling jitter before the fixed presentation time.
                if (queued * quantum + lag + maxHostFrames + 2 * quantum >= delay) {
                    client.controls.missedRun.store(run);
                    return lost(presetLate);
                }
                return idle;
            }
            audible = true;
        }
        started = true;
        for (auto i = 0u; i < quantum; ++i) {
            if (sent + i < lag)
                continue;
            uint64_t frame = sent + i - lag;
            reply.audio[frame % quantum] = in[i];
            if (frame % quantum == quantum - 1) {
                reply.run = run;
                reply.index = uint32_t(frame / quantum);
                if (!client.reply.push(reply))
                    return lost(badQueue);
            }
        }
        out = head.audio;
        buffered = false;
        sent += quantum;
        return exchanged;
    }
};
} // namespace oa
