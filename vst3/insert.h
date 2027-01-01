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
              oversized, presetMiss, loadingDSP, busyDSP, deniedDSP, faultDSP, settlingDSP,
              releasingDSP, parkedDSP, count };

// Neither the current knobs nor the signal amplitude tell us whether
// a waiting or interrupted insert is passing audio after its dry delay.
enum class Path { unknown, dry, dryPart, silent, processed, blend };

class Insert {
    struct Frame {
        float raw, dry;
        float wet;
    };
    std::array<std::array<Frame, 2>, delay> history{};
    std::array<bool, delay> blended{};
    Path output = Path::unknown;
    Block sending{}, returned{};
    ControlPoint current{1, {}};
    // The host can suspend the DSP clock mid-stream. Keep the dry
    // path's sample index independent of each hardware run.
    uint64_t frame = 0, dryFrame = 0;
    uint32_t run = 0;
    Channel* link = nullptr;
    Status status = disconnected;
    const bool stereoInsert, resumeMono;
    Channel* drained = nullptr;
    bool recovering = false;
    bool dynamic = false;
    bool hadWet = false;
    bool allowInitialDry = true;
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
                firstWet = !hadWet || (recovering && frame == delay);
                hadWet = true;
                return;
            }
            break;
        }
        // Never slip a block, reuse old audio or substitute dry material.
        fail();
    }

public:
    explicit Insert(const Title& title = compiledTitle)
        : stereoInsert(title.stereoInsert()), resumeMono(!title.stereo && !title.hasTail()) {}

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
        recovering = false;
        drained = nullptr;
        if (link)
            link->run.store(0, std::memory_order_release);
        link = nullptr;
        status = disconnected;
        output = Path::unknown;
        frame = 0;
    }
    void stop() {
        endRun();
        dryFrame = 0;
    }
    // A printed track can still be bypassed. Preserve the dry delay, and
    // never substitute a pending insert's initial dry feed for a muted return.
    void suppressInitialDry() { allowInitialDry = false; }
    void suspend(Status reason) {
        endRun();
        hadWet = false;
        dynamic = false;
        status = reason;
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
        // Consume a single restart on the next callback. start() preserves
        // dry timing and discards queued replies from the interrupted run.
        const bool resume = drained == &channel && !channel.run.load() &&
                            channel.failed.load() == run && channel.online.load() == Channel::starved;
        drained = nullptr;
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
            if (first || status == loadingDSP || status == busyDSP || settled || resume) {
                const bool fade = resume || (settled && recovering);
                start(&channel);
                recovering = fade;
            }
            return;
        }
        endRun();
        status = admission == Admission::busy ? busyDSP :
                 admission == Admission::denied ? deniedDSP :
                 admission == Admission::loading || admission == Admission::waiting ? loadingDSP : faultDSP;
    }
    Status state() const { return dynamic && status == presetMiss ? settlingDSP : status; }
    Path path() const { return output; }
    float sample(float x, const Levels& levels) {
        return process<1>({x}, levels)[0];
    }
    std::array<float, 2> sample(float left, float right, const Levels& levels) {
        return process<2>({left, right}, levels);
    }

private:
    template<size_t N>
    std::array<float, N> process(std::array<float, N> samples, const Levels& levels) {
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
            } else if (lost || !link->online.load(std::memory_order_acquire)) {
                // Only an established wet run can arm another recovery.
                // A missing reply, bad queue or effect tail stays latched.
                if (lost && dynamic && resumeMono && status == live && link->online.load() == Channel::starved)
                    drained = link;
                fail();
            } else if (frame >= delay)
                receive();
        }
        auto& pending = history[dryFrame % delay];
        const bool active = link && status != presetMiss;
        const float mix = levels.bypass ? 0.f : levels.mix;
        // A newly requested insert passes delayed dry until its first
        // return. Never replace a lost, possibly attenuated return with
        // full-level audio. A stereo FX send already has dry upstream.
        const bool passRaw = (N == 1 || stereoInsert) && dynamic && allowInitialDry && !hadWet &&
            (status == loadingDSP || status == busyDSP || status == deniedDSP ||
             status == filling || status == presetMiss || status == faultDSP ||
             status == interrupted || status == oversized);
        auto& mixed = blended[dryFrame % delay];
        if (dryFrame < delay)
            output = Path::silent;
        else if (passRaw || pending[0].wet == 0.f)
            output = Path::dry;
        else if (active && frame >= delay)
            output = mixed ? Path::blend : Path::processed;
        else
            output = mixed ? Path::dryPart : Path::silent;
        mixed = mix > 0.f && mix < 1.f;
        for (size_t side = 0; side < N; ++side) {
            auto& past = pending[side];
            const float x = std::isfinite(samples[side]) ? samples[side] : 0.f;
            const float dry = dryFrame < delay ? 0.f : past.dry;
            const float raw = dryFrame < delay ? 0.f : past.raw;
            float y = dry;
            if (active) {
                (side ? sending.right : sending.audio)[i] = std::clamp(x * levels.send, -1.f, 1.f);
                if (frame >= delay)
                    y += past.wet * (side ? returned.right : returned.audio)[i];
            }
            if (passRaw)
                y = raw;
            else if (dynamic && status == live && firstWet && past.wet != 0.f) {
                // After a release or starvation fade only the restored contribution.
                const float from = allowInitialDry && !recovering && (N == 1 || stereoInsert) ? raw : dry;
                y = from + (y - from) * (float(i + 1) / quantum);
            }
            past = {x, x * (1.f - mix), levels.receive * mix};
            samples[side] = std::isfinite(y) ? y : 0.f;
        }
        if (active && i == quantum - 1) {
            sending.run = run;
            sending.index = uint32_t(frame / quantum);
            if (!link->send.push(sending))
                fail();
        }
        ++frame;
        ++dryFrame;
        return samples;
    }
};
} // namespace oa
