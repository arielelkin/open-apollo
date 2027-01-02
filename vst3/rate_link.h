// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "calibration.h"
#include "channel.h"
#include <algorithm>
#include <array>
#include <cmath>

namespace oa {

// One bank of windowed sinc filters shared by both lanes. Integer positions
// copy directly. Adjacent rows interpolate linearly between fractional phases.
struct Interpolator {
    static constexpr unsigned half = 48, taps = 2 * half, phases = 2048;
    alignas(64) float bank[phases + 1][taps]{};

    Interpolator() {
        constexpr double pi = 3.14159265358979323846;
        for (unsigned j = 0; j <= phases; ++j) {
            double total = 0.;
            for (unsigned i = 0; i < taps; ++i) {
                const double x = i + 1. - half - double(j) / phases;
                const double a = pi * x / half;
                const double window = .3232153788877343 + .4714921439576260 * std::cos(a) +
                                      .1755341299601972 * std::cos(2 * a) +
                                      .0284969901061499 * std::cos(3 * a) +
                                      .0012613570882927 * std::cos(4 * a);
                const double value = window * (x ? std::sin(pi * x) / (pi * x) : 1.);
                total += value;
                bank[j][i] = float(value);
            }
            for (auto& coefficient : bank[j])
                coefficient = float(coefficient / total);
        }
    }
    float read(const float* center, double frac) const {
        if (frac == 0.)
            return *center;
        const double phase = frac * phases;
        const unsigned row = unsigned(phase);
        const float u = float(phase - row);
        const auto* src = center - (half - 1);
        const auto* a = bank[row];
        const auto* b = bank[row + 1];
        float sums[8]{};
        for (unsigned i = 0; i < taps; i += 8)
            for (unsigned k = 0; k < 8; ++k)
                sums[k] += src[i + k] * (a[i + k] + u * (b[i + k] - a[i + k]));
        return ((sums[0] + sums[1]) + (sums[2] + sums[3])) + ((sums[4] + sums[5]) + (sums[6] + sums[7]));
    }
};
inline const Interpolator kernels;

// The DAW and Apollo can run from different 48 kHz clocks. Map each
// hardware period to its fractional span of DAW audio on send, then
// invert that same mapping on return after the measured DSP delay.
// Holding established digital silence freezes both sides together.
class RateLink {
    struct Span {
        uint64_t base;
        double begin, step, end;
    };
    static constexpr unsigned q = quantum, history = 4 * q, slots = 32;
    static_assert(slots * q > Calibration::maxLag + 2 * q);
    static_assert(Interpolator::half < q);
    std::array<Span, slots> map{};
    struct Plane {
        std::array<float, history * 2> captured{};
        std::array<float, 4 * q> source{};
    } left, right;
    uint64_t base = 0;    // head block start, in host samples
    uint64_t inverse = 0; // span containing next return sample
    uint64_t next = 0;    // next host reply frame
    double offset = 0.;   // host frames into head at current hardware period
    double ratio = 1.;
    static constexpr unsigned burst = maxHostFrames / q;
    static constexpr unsigned settle = 4096;
    static_assert(burst * q == maxHostFrames && settle % burst == 0);
    double fill = 0., minimum = Queue::capacity, mean = 0., low = 0., high = 0.;
    unsigned observed = 0, thin = 0, samples = 0;
    bool tracking = false;

    void observe(unsigned lag) {
        const double target = reserve(lag);
        if (!observed)
            mean = target;
        // A 64-frame callback can be replaced by 2,048 frames at any
        // moment. Use minima over one maximum callback to ignore the
        // sawtooth whose amplitude depends on callback size.
        minimum = std::min(minimum, fill);
        if (++samples == burst) {
            mean += (minimum - mean) * (burst / 512.);
            samples = 0;
            minimum = Queue::capacity;
        }
        if (!tracking) {
            // A one-block lead has no FIR lookahead. Keep copying exact
            // frames until there is enough headroom to change the rate.
            if (fill < 2.)
                thin = 2 * burst;
            else if (thin)
                --thin;
            if (observed < settle) {
                if (++observed == settle) {
                    const double cap = (delay - lag) / q - burst - 3;
                    // A graph rebuild during startup can leave almost
                    // no lead. Avoid learning this as the normal range.
                    low = std::clamp(mean - 1.5, std::max(2.75, target - burst - 1.5), target - 1.);
                    high = std::clamp(mean + 1.5, target + 1., cap);
                }
                return;
            }
            if (thin || (mean >= low && mean <= high))
                return;
            tracking = true;
        }
        // Proportional correction, 100 ppm per period of queue error.
        // Smooth both the measurement and the ratio with a 2.7 s pole.
        const double desired = 1. + std::clamp((mean - target) * .0001, -.0005, .0005);
        ratio += (desired - ratio) / 512.;
    }

public:
    // Where possible, retain two extra periods for FIR lookahead and
    // graph edits. Reserve a whole host burst and four periods for return.
    static unsigned reserve(unsigned lag) {
        if (lag < Calibration::minLag || lag > Calibration::maxLag)
            return 0;
        const auto room = (delay - lag) / q;
        return std::min(room / 2 + 2, room - burst - 4);
    }
    void reset() {
        base = inverse = next = 0;
        offset = 0.;
        ratio = 1.;
        fill = mean = 0.;
        minimum = Queue::capacity;
        observed = thin = samples = 0;
        tracking = false;
        std::fill_n(left.source.begin(), q, 0.f);
        std::fill_n(right.source.begin(), q, 0.f);
        // No span or return data survives through the minimum measured lag.
    }
    uint32_t index() const { return uint32_t(base / q); }
    double ppm() const { return (ratio - 1.) * 1e6; }
    double lead() const { return mean; }
    double buffered() const { return fill; }
    bool aligned() const { return offset == 0. && ratio == 1.; }
    unsigned lookahead() const {
        return aligned() ? 0u : (unsigned(offset + (q - 1) * ratio) + Interpolator::half) / q;
    }

    // Queue is single-reader. Snapshot only complete, unread blocks.
    // The writer cannot recycle any of these until we publish read.
    const Block& peek(const Queue& send, unsigned n) const {
        return send.blocks[(send.read.load(std::memory_order_relaxed) + n - 1) % Queue::capacity];
    }

    // Compose a single output period using up to three source blocks.
    // The head stays buffered when advancing by less than its remainder.
    unsigned render(const Block& head, Queue& send, Samples& out, uint64_t hardware, unsigned queued,
                    unsigned lag, Samples* rightOut = nullptr) {
        fill = double(queued) - offset / q;
        const double end = offset + q * ratio;
        const unsigned consumed = unsigned(end) / q;
        map[(hardware / q) % slots] = {base, offset, ratio, end};
        // Both sides use one phase, source position and read cursor. Don't
        // release the shared lookahead block until both have consumed it.
        auto plane = [&](Plane& state, Samples Block::*field, Samples& dest) {
            auto& source = state.source;
            const auto& input = head.*field;
            if (aligned()) {
                dest = input;
                std::copy(input.begin(), input.end(), source.begin());
                return;
            }
            std::copy(input.begin(), input.end(), source.begin() + q);
            const auto future = lookahead();
            for (unsigned n = 1; n <= future; ++n) {
                const auto& samples = peek(send, n).*field;
                std::copy(samples.begin(), samples.end(), source.begin() + (n + 1) * q);
            }
            for (unsigned i = 0; i < q; ++i) {
                const double pos = offset + i * ratio;
                const auto j = unsigned(pos);
                dest[i] = kernels.read(source.data() + q + j, pos - j);
            }
            if (consumed)
                std::copy_n(source.begin() + consumed * q, q, source.begin());
        };
        plane(left, &Block::audio, out);
        if (rightOut)
            plane(right, &Block::right, *rightOut);
        if (consumed == 2) {
            // peek already checked the run and index.
            auto n = send.read.load(std::memory_order_relaxed);
            send.read.store(n + 1, std::memory_order_release);
        }
        base += consumed * q;
        offset = end - consumed * q;
        observe(lag);
        return consumed;
    }

    bool capture(Queue& reply, Block& block, uint32_t run, uint64_t hardware, unsigned lag,
                 const Samples& in, const Samples* rightIn = nullptr) {
        // Mirrored storage permits contiguous FIR windows across wrap.
        auto record = [&](Plane& plane, const Samples& input) {
            auto* dst = plane.captured.data() + hardware % history;
            std::copy(input.begin(), input.end(), dst);
            std::copy(input.begin(), input.end(), dst + history);
        };
        record(left, in);
        if (rightIn)
            record(right, *rightIn);
        const uint64_t limit = hardware + q;
        if (limit <= lag)
            return true;
        // A rate change can release one extra half-window in this period.
        for (unsigned count = 0; count < q + 2 * Interpolator::half + 8; ++count) {
            if (inverse > hardware / q || hardware / q - inverse >= slots)
                return false;
            const auto& span = map[inverse % slots];
            if (next < span.base)
                return false;
            if (double(next - span.base) >= span.end) {
                ++inverse;
                continue;
            }
            if (double(next - span.base) < span.begin)
                return false;
            const double t = (double(next - span.base) - span.begin) / span.step + lag;
            const auto whole = uint64_t(t);
            const auto center = inverse * q + whole;
            const auto frac = t - double(whole);
            if (center + (frac ? Interpolator::half : 0u) >= limit)
                return true;
            if (center < Interpolator::half || limit - center + Interpolator::half >= history)
                return false;
            unsigned i = unsigned(center % history);
            if (i < Interpolator::half)
                i += history;
            block.audio[next % q] = kernels.read(left.captured.data() + i, frac);
            if (rightIn)
                block.right[next % q] = kernels.read(right.captured.data() + i, frac);
            if (++next % q == 0) {
                block.run = run;
                block.index = uint32_t(next / q - 1);
                if (!reply.push(block))
                    return false;
            }
        }
        return false;
    }
};
} // namespace oa
