// SPDX-License-Identifier: GPL-2.0-only
#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>

namespace oa {

// Mono controls in wire order, in the original control's normalized units.
// The DAW can request positions only. It never sees a lease or DSP words.
using Positions = std::array<uint32_t, 5>;
#ifdef OA_CLASSIC
#include "classic.h"
#else
#define OA_KEY "1176"
#define OA_ENV "OPEN_APOLLO_1176"
#define OA_NAME "Open Apollo 1176LN"
constexpr uint32_t classCode = 0;
constexpr bool reverb = false;
constexpr size_t knobCount = 5;
constexpr Positions maxima{32768, 32768, 32768, 32768, 4};
constexpr Positions initialPositions{16384, 20480, 16384, 21823, 0};
#endif

// Match the owner's lookup. BX20 Bass and Treble share a 33 by 33
// table. Other controls use 513 cells. Each continuous control reserves
// the nearest cell for its exact factory value, including LN Release.
constexpr uint32_t quantize(size_t index, uint32_t raw) {
    if (maxima[index] != 32768)
        return raw;
    const unsigned stride = reverb && (index == 1 || index == 2) ? 1024 : 64;
    const auto cell = (raw + stride / 2) / stride;
    const auto preset = initialPositions[index];
    return cell == (preset + stride / 2) / stride ? preset : cell * stride;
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
