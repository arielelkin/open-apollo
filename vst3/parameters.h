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
constexpr auto writable = [] {
    std::array<uint32_t, 4 + knobCount> ids{bypass, sendTrim, returnTrim, mix};
    for (size_t i = 0; i < knobCount; ++i)
        ids[4 + i] = drive + i;
    return ids;
}();
using Settings = std::array<double, reduction>;
constexpr Settings defaults = [] {
    Settings values{0., 1., .75, 1.};
    for (size_t i = 0; i < knobCount; ++i)
        values[drive + i] = double(initialPositions[i]) / maxima[i];
    return values;
}();
// OA, class code, format revision. LN retains its original v2 format.
constexpr int32_t version = classCode ? 0x4f410001 | (classCode << 8) : 2;

inline double normalized(uint32_t id, double value) {
    double x = std::clamp(value, 0., 1.);
    if (id == bypass)
        return x >= .5 ? 1. : 0.;
    if (id >= drive && id < drive + knobCount) {
        const auto index = id - drive;
        const double maximum = maxima[index];
        // Same bin edges as Steinberg StringListParameter::toPlain.
        if (maximum != 32768)
            return std::min(maximum, std::floor(x * (maximum + 1))) / maximum;
        return quantize(index, uint32_t(std::lround(x * maximum))) / maximum;
    }
    return x;
}

} // namespace oa
