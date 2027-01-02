// SPDX-License-Identifier: GPL-2.0-only
#pragma once

#include "parameters.h"
#include <algorithm>
#include <cairo.h>
#include <cmath>
#include <cstdio>
#include <string>
#include <string_view>

namespace oa::classicface {

constexpr size_t columns = knobCount < 5 ? knobCount : 5;
constexpr size_t pages = (knobCount + columns - 1) / columns;
constexpr double pitch = 780. / columns;
constexpr double center(size_t i) { return 20 + (i % columns + .5) * pitch; }
constexpr int axis = 164, halfWidth = 64;
constexpr double pi = 3.141592653589793;
constexpr unsigned paper = 0xf1efe7, steel = 0xb5bfc4, ink = 0x101518;
constexpr bool equalizer = std::string_view(effectCategory).find("Fx|EQ|") == 0;
constexpr bool precisionStrip = classCode == 129 || classCode == 133;
constexpr bool room = std::string_view(effectCategory).find("Fx|Reverb|") == 0;
constexpr bool echo = std::string_view(effectCategory).find("Fx|Delay|") == 0;
constexpr unsigned accent = room ? 0x89dfca : equalizer ? 0x90ccff : echo ? 0xffa388 : 0xffc46e;
constexpr bool legacyStrip = classCode == 15 || classCode == 52;
constexpr int meterLeft = legacyStrip ? 439 : 409, meterRight = legacyStrip ? 589 : 638;
constexpr int meterTop = 28, meterBottom = 39;

// Match the original 88RS plate's meter_frames decoder.
constexpr std::array<uint32_t, 4> meterFrames(uint32_t packet) {
    const uint32_t bits = packet - 1;
    const std::array<uint32_t, 4> frames{bits & 31, (bits >> 5) & 31, (bits >> 10) & 31, bits >> 15};
    if (frames[0] > 27 || frames[1] > 27 || frames[2] > 27 || frames[3] > 1 || (legacyStrip && bits >= 1024))
        return {};
    return frames;
}

constexpr const char* bankName(size_t page) {
    if (precisionStrip)
        return page == 0 ? "EQ   1 / 2" : "DYNAMICS   2 / 2";
    if (std::string_view(effectCategory).find("Fx|Filter|") == 0)
        return "FILTER";
    if (std::string_view(effectCategory).find("Fx|Distortion|") == 0)
        return "DISTORTION";
    return room ? "REVERB" : echo ? "DELAY" : equalizer ? "EQ" : "DYNAMICS";
}

// The generated catalogue uses ASCII legends in VST's UTF-16 strings.
inline std::string legend(std::u16string_view label) {
    auto title = label.substr(0, label.find(u" ("));
    return {title.begin(), title.end()};
}

inline void paint(cairo_t* c, unsigned rgb) {
    cairo_set_source_rgb(c, (rgb >> 16) / 255., ((rgb >> 8) & 255) / 255., (rgb & 255) / 255.);
}

inline void gradient(cairo_t* c, double top, double bottom, unsigned light, unsigned dark) {
    auto* p = cairo_pattern_create_linear(0, top, 0, bottom);
    auto stop = [p](double offset, unsigned rgb) {
        cairo_pattern_add_color_stop_rgb(p, offset, (rgb >> 16) / 255.,
                                         ((rgb >> 8) & 255) / 255., (rgb & 255) / 255.);
    };
    stop(0, light);
    stop(1, dark);
    cairo_set_source(c, p);
    cairo_pattern_destroy(p);
}

inline void caption(cairo_t* c, double x, int baseline, const char* text,
                    double size, unsigned rgb, double limit = pitch - 10) {
    cairo_set_font_size(c, size);
    cairo_text_extents_t ext{};
    cairo_text_extents(c, text, &ext);
    if (ext.width > limit) {
        cairo_set_font_size(c, size * limit / ext.width);
        cairo_text_extents(c, text, &ext);
    }
    paint(c, rgb);
    cairo_move_to(c, std::round(x - ext.x_bearing - ext.width / 2), baseline);
    cairo_show_text(c, text);
}

inline void disc(cairo_t* c, double radius, double y = 0) {
    cairo_arc(c, 0, y, radius, 0, 2 * pi);
    cairo_fill(c);
}

inline void dial(cairo_t* c, size_t i, double value, bool active) {
    constexpr double start = .75 * pi, sweep = 1.5 * pi;
    const auto angle = start + sweep * value;
    const auto divisions = strides[i] == 64 ? 40u : maxima[i] / strides[i];
    const unsigned highlight = active ? paper : accent;
    cairo_save(c);
    cairo_translate(c, center(i), axis);
    cairo_new_path(c);
    cairo_set_line_width(c, 3);
    paint(c, 0x101417);
    cairo_arc(c, 0, 0, 53, start, start + sweep);
    cairo_stroke(c);
    paint(c, highlight);
    cairo_arc(c, 0, 0, 53, start, angle);
    cairo_stroke(c);
    for (unsigned j = 0; j <= divisions; ++j) {
        const auto a = start + sweep * j / divisions;
        const bool major = divisions < 8 || j % (divisions / 8) == 0;
        const int radius = major ? 66 : 61;
        paint(c, major ? steel : 0x859097);
        cairo_set_line_width(c, major ? 2 : 1);
        cairo_move_to(c, 58 * std::cos(a), 58 * std::sin(a));
        cairo_line_to(c, radius * std::cos(a), radius * std::sin(a));
        cairo_stroke(c);
    }

    // Recess, knurled grip, beveled cap and index.
    cairo_set_source_rgba(c, 0, 0, 0, .35);
    disc(c, 48, 4);
    paint(c, 0x080c10);
    disc(c, 47);
    gradient(c, -45, 45, 0x697279, 0x171b1e);
    disc(c, 45);
    cairo_set_line_width(c, 5);
    const double dash[] = {2 * pi * 42 / 72 / 2, 2 * pi * 42 / 72 / 2};
    cairo_set_dash(c, dash, 2, 0);
    paint(c, 0x15191c);
    cairo_arc(c, 0, 0, 42, 0, 2 * pi);
    cairo_stroke(c);
    cairo_set_dash(c, nullptr, 0, 0);
    gradient(c, -39, 39, 0xe7e9e7, 0x464c51);
    disc(c, 39);
    gradient(c, -37, 37, 0x596168, 0x23282c);
    disc(c, 37);
    cairo_rotate(c, angle);
    paint(c, ink);
    cairo_rectangle(c, 13, -4, 33, 8);
    cairo_fill(c);
    paint(c, highlight);
    cairo_rectangle(c, 14, -2.5, 32, 5);
    cairo_fill(c);
    cairo_restore(c);

    char percent[16];
    std::snprintf(percent, sizeof(percent), "%.1f%%", knobPercent(i, value));
    caption(c, center(i), 249, percent, 17, highlight);
}

// Named banks fit as direct switches up to five choices. Longer ratio banks
// put the adjacent choices above and below the current one, wrapping at ends.
constexpr int spacing(int count) { return count == 2 ? 52 : count == 4 ? 34 : count == 5 ? 27 : 30; }
constexpr int rowY(int count, int j) { return axis + (2 * j + 1 - count) * spacing(count) / 2; }

// Long banks display the previous / current / next choices and wrap.
// Fully visible banks stop at the first and last choices.
constexpr int choice(int count, int current, int delta) {
    if (count > 5)
        return (current + delta + count) % count;
    return std::clamp(current + delta, 0, count - 1);
}

// On the compact vertical list, wheel up moves to the row above. On
// artwork, wheel up increases a dial or advances along the ratio strip.
constexpr int wheelChoice(int count, int current, int direction, bool artwork) {
    return artwork ? std::clamp(current + direction, 0, count - 1)
                   : choice(count, current, -direction);
}

inline void selector(cairo_t* c, size_t i, double value) {
    const int count = int(maxima[i]) + 1;
    const int current = int(std::lround(value * maxima[i]));
    const bool scroll = count > 5;
    const int rows = scroll ? 3 : count;
    const int height = spacing(rows) - 2;
    const double x = center(i);
    paint(c, ink);
    cairo_rectangle(c, x - halfWidth - 3, rowY(rows, 0) - height / 2 - 3,
                    2 * halfWidth + 6, rows * spacing(rows) + 4);
    cairo_fill(c);
    for (int j = 0; j < rows; ++j) {
        const int index = scroll ? choice(count, current, j - 1) : j;
        const int y = rowY(rows, j);
        const bool on = index == current;
        gradient(c, y - height / 2, y + height / 2, on ? accent : 0x444c51, on ? accent : 0x292f34);
        cairo_rectangle(c, x - halfWidth, y - height / 2, 2 * halfWidth, height);
        cairo_fill(c);
        caption(c, x, y + 5, legend(knobs[i].steps[index]).c_str(), on ? 16 : 14,
                on ? ink : steel, 2 * halfWidth - 8);
    }
    if (scroll) {
        caption(c, x, axis - 55, "▲", 14, steel);
        caption(c, x, axis + 65, "▼", 14, steel);
    }
}

inline int hit(int x, int y, const double* values, float& step, size_t page = 0) {
    step = -1;
    for (size_t i = page * columns; i < std::min(knobCount, (page + 1) * columns); ++i) {
        const double dx = x - center(i);
        const int dy = y - axis;
        if (!knobs[i].steps[0]) {
            if (dx * dx + dy * dy <= 67 * 67)
                return int(i);
        } else if (std::abs(dx) <= halfWidth) {
            const int count = int(maxima[i]) + 1;
            int index;
            if (count > 5) {
                if (std::abs(dy) > 70)
                    continue;
                const int current = int(std::lround(values[i] * maxima[i]));
                const int mid = spacing(3) / 2;
                index = choice(count, current, dy < -mid ? -1 : dy >= mid ? 1 : 0);
            } else {
                const int offset = dy + count * spacing(count) / 2;
                if (offset < 0 || offset >= count * spacing(count))
                    continue;
                index = offset / spacing(count);
            }
            step = float(index) / float(maxima[i]);
            return int(i);
        }
    }
    return -1;
}

inline void draw(cairo_t* c, const double* values, int active, size_t page = 0, uint32_t packet = 0) {
    double left, top, right, bottom;
    cairo_clip_extents(c, &left, &top, &right, &bottom);
    if (bottom <= 0 || top >= 280 || right <= 0 || left >= 820)
        return;
    cairo_save(c);
    gradient(c, 0, 280, 0x384146, 0x20262b);
    cairo_rectangle(c, 0, 0, 820, 280);
    cairo_fill(c);
    cairo_select_font_face(c, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
    paint(c, ink);
    cairo_rectangle(c, 0, 0, 820, 55);
    cairo_fill(c);
    paint(c, accent);
    for (int i = 0; i < 5; ++i) {
        const int half = 15 - 5 * std::abs(i - 2);
        cairo_rectangle(c, 22 + 6 * i, 28 - half, 3, 2 * half);
    }
    cairo_fill(c);
    paint(c, paper);
    cairo_set_font_size(c, 23);
    cairo_move_to(c, 64, 36);
    cairo_show_text(c, std::string_view(OA_NAME).substr(sizeof("Open Apollo ") - 1).data());
    caption(c, 734, 24, "OPEN APOLLO", 15, accent);
    const auto bank = std::string(bankName(page)) + (compiledTitle.stereo ? "  ·  STEREO" : "  ·  MONO");
    caption(c, 734, 41, bank.c_str(), 11, steel, 162);
    if constexpr (stripMeter) {
        if (top < 43 && bottom > 12 && right > meterLeft && left < meterRight) {
            const auto frames = meterFrames(packet);
            constexpr const char* labels[] = {"COMP", "GATE", "OUTPUT"};
            constexpr unsigned colors[] = {0xffc46e, accent, 0x89dfca};
            for (size_t i = 0; i < (legacyStrip ? 2 : 3); ++i) {
                const int x = meterLeft + 1 + i * (legacyStrip ? 94 : 76);
                caption(c, x + 27, 24, labels[i], 11, steel, 54);
                paint(c, 0x334047);
                cairo_rectangle(c, x, 30, 54, 7);
                cairo_fill(c);
                paint(c, colors[i]);
                cairo_rectangle(c, x, 30, 2 * frames[i], 7);
                cairo_fill(c);
            }
            if constexpr (!legacyStrip) {
                paint(c, frames[3] ? 0xffc46e : 0x334047);
                cairo_arc(c, 632, 33.5, 3.5, 0, 2 * pi);
                cairo_fill(c);
            }
        }
    }
    if constexpr (precisionStrip || compiledTitle.precisionTimeEffect()) {
        caption(c, 410, 271, precisionStrip ? "NORMALIZED POSITIONS    ·    OPTIONS TO CHANGE PAGE"
                                            : "NORMALIZED POSITIONS",
                10, steel, 480);
    }
    for (size_t i = page * columns; i < std::min(knobCount, (page + 1) * columns); ++i) {
        // The editor invalidates one column at a time during a drag.
        if (right <= center(i) - pitch / 2 || left >= center(i) + pitch / 2 ||
            bottom <= 56 || top >= 268)
            continue;
        const bool editing = int(i) == active;
        caption(c, center(i), 85, legend(knobs[i].label).c_str(), 16, editing ? accent : paper);
        if (knobs[i].steps[0])
            selector(c, i, values[i]);
        else
            dial(c, i, values[i], editing);
    }
    cairo_restore(c);
}

} // namespace oa::classicface
