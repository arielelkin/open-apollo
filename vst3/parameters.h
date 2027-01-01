// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "control.h"
#include <algorithm>
#include <cmath>
#include <string_view>

namespace oa {

// Keep the first five host IDs and the order of the four original saved
// values. Volatile connection, control and meter reports aren't settings.
enum ParameterId : uint32_t {
    bypass, sendTrim, returnTrim, mix, status,
    drive, outputLevel, attack, releaseTime, ratio, reduction, synchronization
};
enum ControlState { unavailable, fixedPreset, pending, applied, controlStateCount };
// Appended controller outputs. Never serialized in a preset or added to
// writable. Existing host parameter IDs and indices must remain stable.
constexpr uint32_t pathId = 0x1000, limitId = 0x1001;
constexpr bool stripMeter = std::string_view(OA_KEY).find("neve88") == 0;
// IDs 10 and 11 are reserved for the meter and synchronization in old sessions.
constexpr uint32_t knobId(size_t index) { return drive + index + (index >= 5 ? 2 : 0); }
constexpr uint32_t knobIndex(uint32_t id) { return id - drive - (id > synchronization ? 2 : 0); }
constexpr bool isKnob(uint32_t id) {
    return id >= drive && id != reduction && id != synchronization && knobIndex(id) < knobCount;
}
constexpr auto writable = [] {
    std::array<uint32_t, 4 + knobCount> ids{bypass, sendTrim, returnTrim, mix};
    for (size_t i = 0; i < knobCount; ++i)
        ids[4 + i] = knobId(i);
    return ids;
}();
using Settings = std::array<double, knobId(knobCount > 5 ? knobCount : 5)>;
constexpr Settings defaults = [] {
    Settings values{0., 1., .75, 1.};
    for (size_t i = 0; i < knobCount; ++i)
        values[knobId(i)] = double(initialPositions[i]) / maxima[i];
    return values;
}();
// OA, class code, format revision. LN retains its original v2 format.
constexpr int32_t originalVersion = classCode ? 0x4f410001 | (classCode << 8) : 2;
constexpr int32_t version = originalVersion + (knobCount > 5);

inline double normalized(uint32_t id, double value) {
    double x = std::clamp(value, 0., 1.);
    if (id == bypass)
        return x >= .5 ? 1. : 0.;
    if (isKnob(id)) {
        const auto index = knobIndex(id);
        const double maximum = maxima[index];
        // Same bin edges as Steinberg StringListParameter::toPlain.
        if (!continuousControl(maxima[index]))
            return std::min(maximum, std::floor(x * (maximum + 1))) / maximum;
        return quantize(index, uint32_t(std::lround(x * maximum))) / maximum;
    }
    return x;
}

} // namespace oa
