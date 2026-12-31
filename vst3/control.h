// SPDX-License-Identifier: GPL-2.0-only
#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>

namespace oa {

// Shared controls in wire order, in the original control's normalized units.
// The DAW can request positions only. It never sees a lease or DSP words.
using Positions = std::array<uint32_t, 64>;
#ifdef OA_CLASSIC
#include "classic.h"
#else
#define OA_KEY "1176"
#define OA_ENV "OPEN_APOLLO_1176"
#define OA_NAME "Open Apollo 1176LN"
constexpr uint32_t classCode = 0;
constexpr char effectCategory[] = "Fx|Dynamics|Mono";
constexpr bool reverb = false;
constexpr bool stereoBus = false;
constexpr size_t knobCount = 5;
constexpr Positions strides{64, 64, 64, 64, 1};
constexpr Positions maxima{32768, 32768, 32768, 32768, 4};
constexpr Positions initialPositions{16384, 20480, 16384, 21823, 0};
#endif

// bx_subsynth and Ampeg use 10000 normalized units. Smaller maxima are named choices.
constexpr bool continuousControl(uint32_t maximum) {
    return maximum == 32768 || maximum == 10000;
}

struct Title {
    const char* key;
    uint32_t code;
    bool spring;
    Positions limits, steps, preset;
    bool stereo = false;

    // Short classes keep the five original wire positions including zero padding.
    constexpr size_t wireCount() const {
        size_t n = 5;
        while (n < limits.size() && limits[n])
            ++n;
        return n;
    }

    // Precision Delay Mod, Delay Mod L and Reflection Engine share the
    // quiet-return path with CS-1 and RealVerb-Pro. Only BX 20 can use
    // the spring-specific probe edits and mono-to-stereo routing.
    constexpr bool precisionTimeEffect() const {
        return (code >= 130 && code <= 132) || (code >= 134 && code <= 136);
    }
    constexpr bool precisionLongDelay() const { return code == 131 || code == 135; }
    constexpr bool hasTail() const {
        return spring || code == 28 || code == 37 || code == 57 || code == 58 || precisionTimeEffect();
    }
    constexpr bool holdTail() const { return hasTail() && (stereo || !spring); }

    constexpr bool stereoInsert() const { return stereo && !spring; }

    // Reserve the nearest cell for the exact factory value.
    constexpr uint32_t quantize(size_t index, uint32_t raw) const {
        if (!continuousControl(limits[index]))
            return raw;
        const auto stride = steps[index];
        const auto cell = (raw + stride / 2) / stride;
        const auto factory = preset[index];
        return cell == (factory + stride / 2) / stride ? factory : cell * stride;
    }
};
constexpr Title compiledTitle{OA_KEY, classCode, reverb, maxima, strides, initialPositions, stereoBus};
constexpr uint32_t quantize(size_t index, uint32_t raw) {
    return compiledTitle.quantize(index, raw);
}

constexpr uint32_t noNeedle = UINT32_MAX;
constexpr uint32_t needleScale = 65536;

// Each position travels in its audio block, sharing the existing SPSC
// handoff and timing. The reply never contains a device address.
struct ControlPoint {
    uint32_t revision = 0;
    Positions positions{};
};

struct ControlBank {
    std::atomic<uint32_t> enabled{0};
    std::atomic<uint32_t> confirmed{0};
    std::atomic<uint32_t> needle{noNeedle};
    std::atomic<uint32_t> missedRun{0};
};

} // namespace oa
