// SPDX-License-Identifier: GPL-2.0-only
#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>

namespace oa {

// Mono Legacy ordinals, in the original control's normalized units.
// The DAW can request positions only. It never sees a lease or DSP words.
using Positions = std::array<uint32_t, 5>;
constexpr Positions maxima{32768, 32768, 32768, 32768, 4};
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
