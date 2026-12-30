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
              oversized, presetMiss, loadingDSP, busyDSP, deniedDSP, faultDSP, settlingDSP, count };

class Insert {
    struct Frame {
        float raw, dry;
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
    bool dynamic = false;
    bool hadWet = false;
    bool firstWet = false;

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
                firstWet = !hadWet;
                hadWet = true;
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
        // the smallest startup queue. Preserve the delayed dry contribution.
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
    // Called at the start of a valid realtime callback. A pending
    // activation must not consume any of the fixed wet latency budget.
    // start() keeps the delayed dry history across the admission boundary.
    void follow(Channel& channel, bool first, unsigned samples = quantum) {
        auto admission = channel.admission.load(std::memory_order_acquire);
        dynamic = admission != Admission::fixed;
        if (samples > maxHostFrames) {
            if (first)
                start(nullptr, oversized);
            else
                checkHostBlock(samples);
            return;
        }
        if (!dynamic) {
            if (first)
                start(&channel);
            return;
        }
        if (!channel.demand.load(std::memory_order_relaxed))
            channel.demand.store(1, std::memory_order_release);
        if (admission == Admission::ready && channel.online.load()) {
            // The missed target is frozen in the route. Knobs may have
            // moved since then. Start a fresh run only once that target
            // settled, and let the normal gate verify the latest settings.
            auto& controls = channel.controls;
            const auto target = channel.missedRevision.load();
            const bool settled = status == presetMiss && controls.missedRun.load() == run &&
                                 target && controls.confirmed.load() == target;
            if (first || status == loadingDSP || status == busyDSP || settled)
                start(&channel);
            return;
        }
        endRun();
        status = admission == Admission::busy ? busyDSP :
                 admission == Admission::denied ? deniedDSP :
                 admission == Admission::loading || admission == Admission::waiting ? loadingDSP : faultDSP;
    }
    Status state() const { return dynamic && status == presetMiss ? settlingDSP : status; }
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
        const float raw = dryFrame < delay ? 0.f : pending.raw;
        float y = dry + (active && frame >= delay ? pending.wet * returned.audio[i] : 0.f);
        // Keep the original dry timeline through admission and a late
        // initial preset. Once wet, a fault removes only the wet portion.
        // Never jump to an untrimmed source after losing a quiet effect.
        // This is per processor. A host may deactivate and reattach it
        // automatically, without the user choosing a louder dry signal.
        if (dynamic && !hadWet &&
            (status == loadingDSP || status == busyDSP || status == deniedDSP ||
             status == filling || status == presetMiss || status == faultDSP ||
             status == interrupted || status == oversized))
            y = raw;
        else if (dynamic && status == live && firstWet && pending.wet != 0.f)
            y = raw + (y - raw) * (float(i + 1) / quantum);
        const float mix = levels.bypass ? 0.f : levels.mix;
        pending = {x, x * (1.f - mix), levels.receive * mix};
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
