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

enum Status { disconnected, filling, live, interrupted, realtimeOnly, need48k, simulation,
              oversized, presetMiss, count };

class Insert {
    struct Frame {
        float dry;
        float wet;
    };
    std::array<Frame, delay> history{};
    Block sending{}, returned{};
    ControlPoint current{1, {}};
    // The host can suspend the DSP clock mid-stream. Keep the dry
    // path's sample index independent of each hardware run.
    uint64_t frame = 0, dryFrame = 0;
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
    void setKnob(unsigned k, uint32_t value) {
        if (current.positions[k] == value)
            return;
        current.positions[k] = value;
        if (++current.revision == 0)
            ++current.revision;
    }
    uint32_t revision() const { return current.revision; }
    void checkHostBlock(unsigned frames) {
        // Eight 256-frame periods leave four periods of jitter margin in
        // the 12-block startup queue. Preserve the delayed dry contribution.
        if (frames > maxHostFrames && link) {
            if (status == live)
                link->pluginFailures.fetch_add(1, std::memory_order_release);
            link->run.store(0, std::memory_order_release);
            link = nullptr;
            status = oversized;
        }
    }
    void endRun() {
        if (link)
            link->run.store(0, std::memory_order_release);
        link = nullptr;
        status = disconnected;
        frame = 0;
    }
    void stop() {
        endRun();
        dryFrame = 0;
    }
    void start(Channel* channel, Status unavailable = disconnected) {
        endRun();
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
        if (link && !i && status != presetMiss) {
            sending.controls = current;
            // The owner publishes the cause before failed. Observe that
            // flag first to distinguish a late preset from a PCM fault.
            const bool lost = link->failed.load(std::memory_order_acquire) == run;
            if (lost && link->controls.missedRun.load() == run) {
                // Keep the connection alive so the pending preset can
                // settle. Refuse all wet audio until the next start.
                status = presetMiss;
            } else if (lost || !link->online.load(std::memory_order_acquire))
                fail();
            else if (frame >= delay)
                receive();
        }
        auto& pending = history[dryFrame % delay];
        const bool active = link && status != presetMiss;
        const float dry = dryFrame < delay ? 0.f : pending.dry;
        const float y = dry + (active && frame >= delay ? pending.wet * returned.audio[i] : 0.f);
        const float mix = levels.bypass ? 0.f : levels.mix;
        pending = {x * (1.f - mix), levels.receive * mix};
        if (active) {
            sending.audio[i] = std::clamp(x * levels.send, -1.f, 1.f);
            if (i == quantum - 1) {
                sending.run = run;
                sending.index = uint32_t(frame / quantum);
                if (!link->send.push(sending))
                    fail();
            }
        }
        ++frame;
        ++dryFrame;
        return std::isfinite(y) ? y : 0.f;
    }
};
} // namespace oa
