// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "channel.h"
#include <algorithm>
#include <cmath>

namespace oa {

// Measure the complete time from a sent sample to the corresponding
// captured sample on this pair of PCM handles. Both run continuously
// after calibration. Each new pair has its own PREPARE alignment.
struct Calibration {
    static constexpr unsigned first = 4096, second = 12288;
    static constexpr unsigned frames = 24576;
    static constexpr unsigned minLag = 1536, maxLag = 6144;
    static constexpr int amplitude = 1 << 25; // -36.1 dBFS
    std::array<int, 255> marker{};
    std::array<float, frames> captured{};

    Calibration() {
        uint32_t seed = 0x618df147;
        for (auto& sample : marker) {
            seed ^= seed << 13;
            seed ^= seed >> 17;
            seed ^= seed << 5;
            sample = seed & 1 ? 1 : -1;
        }
    }

    int32_t stimulus(unsigned i) const {
        if (i - first < marker.size())
            return marker[i - first] * amplitude;
        if (i - second < marker.size())
            return -marker[i - second] * amplitude;
        return 0;
    }

    struct Reading {
        unsigned lag;
        double projection, correlation;
    };

    // The latency reference must retain its polarity. On other buses
    // either polarity would indicate an unwanted copy of the marker.
    unsigned match(unsigned start, const float* trace = nullptr, Reading* reading = nullptr) const {
        const auto* samples = trace ? trace : captured.data();
        unsigned best = 0;
        double peak = 0, signedPeak = 0, power = 0;
        for (unsigned lag = minLag; lag <= maxLag; ++lag) {
            double dot = 0;
            const auto* signal = samples + start + lag;
            for (unsigned j = 0; j < marker.size(); ++j)
                dot += marker[j] * signal[j];
            if (start == second)
                dot = -dot;
            const double score = trace ? std::abs(dot) : dot;
            if (score > peak) {
                best = lag;
                peak = score;
                signedPeak = dot;
            }
        }
        for (unsigned j = 0; j < marker.size(); ++j) {
            double sample = samples[start + best + j];
            power += sample * sample;
        }
        if (reading)
            *reading = {best, signedPeak / marker.size(),
                        power > 0 ? signedPeak / std::sqrt(marker.size() * power) : 0};
        // Reject silence and unrelated peaks. A nonlinear return need
        // not match the probe's level.
        return peak > marker.size() * 1e-5 &&
               peak * peak > 0.64 * marker.size() * power ? best : 0;
    }
    unsigned measure() const {
        auto a = match(first);
        return a && a == match(second) ? a : 0;
    }

    // Inspect either polarity after refusal so a reversed return shows
    // its actual delay and a negative correlation, not a sidelobe.
    Reading readout(unsigned start) const {
        Reading result;
        match(start, captured.data(), &result);
        return result;
    }

    float capturePeak() const {
        float peak = 0;
        for (auto sample : captured)
            peak = std::max(peak, std::abs(sample));
        return peak;
    }
};

inline int32_t fixed(float x, uint64_t* clipped = nullptr) {
    if (!std::isfinite(x))
        return 0;
    // Signed 24-bit samples in the high bits of each S32_LE word.
    const float sample = std::clamp(x, -1.f, 8388607.f / 8388608.f);
    if (clipped && x != sample)
        ++*clipped;
    return int32_t(sample * 8388608.f) * 256;
}
inline float floating(int32_t x) {
    return float(x) / 2147483648.f;
}

} // namespace oa
