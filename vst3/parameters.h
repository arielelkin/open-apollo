// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "control.h"
#include <algorithm>
#include <cmath>

namespace oa {

// Keep the first five host IDs and the order of the four original saved
// values. Volatile connection, control and meter reports aren't settings.
enum ParameterId : uint32_t {
    bypass, sendTrim, returnTrim, mix, status,
    drive, outputLevel, attack, releaseTime, ratio, reduction, synchronization
};
enum ControlState { unavailable, fixedPreset, pending, applied, controlStateCount };
constexpr uint32_t writable[] = {bypass, sendTrim, returnTrim, mix,
                                 drive, outputLevel, attack, releaseTime, ratio};
using Settings = std::array<double, reduction>;
// New instances and the editor's reset gesture match Console's factory preset.
constexpr Settings defaults = {0., 1., .75, 1., 0., .5, .625, .5, 21823. / 32768., 0.};
constexpr int32_t version = 2;

inline double normalized(uint32_t id, double value) {
    double x = std::clamp(value, 0., 1.);
    if (id == bypass)
        return x >= .5 ? 1. : 0.;
    // Same bin edges as Steinberg StringListParameter::toPlain.
    if (id == ratio)
        return std::min(4., std::floor(x * 5.)) / 4.;
    if (id >= drive && id < ratio) {
        const auto maximum = maxima[id - drive];
        // Match legacy_1176_table.quantize, including the factory Release
        // cell. Display, recall and revision acknowledgements must describe
        // the position the hardware actually receives.
        const auto raw = uint32_t(std::lround(x * maximum));
        const auto cell = (raw + 32) / 64;
        if (id == releaseTime && cell == 341)
            return defaults[releaseTime];
        return double(cell * 64) / maximum;
    }
    return x;
}

} // namespace oa
