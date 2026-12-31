// SPDX-License-Identifier: GPL-2.0-only
// The DAW owns the UI thread, undo, automation and presets. Its controller
// is the only link between this X11 child and the processor.
#include "pluginterfaces/gui/iplugviewcontentscalesupport.h"
#include "public.sdk/source/vst/vsteditcontroller.h"
#include "parameters.h"
#include "insert.h"
#include <cairo-xcb.h>
#ifdef OA_CLASSIC
#include "classic_face.h"
#endif
#if !defined(OA_CLASSIC) || defined(OA_CLASSIC_PANEL)
#include "legacy.h"
#endif
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <memory>
#include <string_view>
#include <vector>

namespace oa {
using namespace Steinberg;
using namespace Steinberg::Vst;

bool dspSuspended(EditController*);
bool setDspSuspended(EditController*, bool);

namespace {

constexpr int width = 820, footerY = 280, footerHeight = 66;
constexpr int zoomX = 174, zoomWidth = 52;
constexpr int firstFader = 242, faderSpacing = 122, faderWidth = 108;
constexpr int noEdit = -1;
constexpr int artworkButton = -2, zoomButton = -3, dspButton = -4;

// Share the same geometry for painting and hit testing. Leave the old
// page button's center inert so a familiar click cannot release the DSP.
struct Button {
    int x, w, top = 296, bottom = 330;
    constexpr bool contains(int px, int py) const {
        return px >= x && px < x + w && py >= top && py < bottom;
    }
};
constexpr Button pageArea{608, 90, 287, 310}, dspArea{608, 90, 316, 339};
static_assert(firstFader + 2 * faderSpacing + faderWidth + 4 < dspArea.x &&
              dspArea.x + dspArea.w < 706 && pageArea.bottom < dspArea.top);
constexpr int footerHit(int px, int py, bool hasPanel = false) {
    if (dspArea.contains(px, py))
        return dspButton;
    if ((!classCode || knobCount > 5 || hasPanel) && pageArea.contains(px, py))
        return artworkButton;
    if (py < 292 || py > 333)
        return noEdit;
    if (px >= zoomX && px < zoomX + zoomWidth)
        return zoomButton;
    if (px >= 706 && px < 800)
        return bypass;
    for (int i = 0; i < 3; ++i) {
        int dx = px - firstFader - i * faderSpacing;
        if (dx >= -4 && dx <= faderWidth + 4)
            return int(sendTrim) + i;
    }
    return noEdit;
}
static_assert(footerHit(653, 300, true) == artworkButton);
static_assert(footerHit(653, 327) == dspButton && footerHit(653, 313) == noEdit);
static_assert(footerHit(653, 300) == ((!classCode || knobCount > 5) ? artworkButton : noEdit));
static_assert(footerHit(598, 321) == mix && footerHit(753, 321) == bypass &&
              footerHit(200, 313) == zoomButton);

constexpr unsigned amber = 0xffc46e, label = 0xe9e9e3, gray = 0xa9b3b8;

// A trackpad can still send scroll events after the pointer has moved.
// Only dials, sliders and scrolling banks respond to the wheel. The face
// reports a nonnegative step when it hit a row of discrete choices.
constexpr bool wheelTarget(int id, float step) {
    if (isKnob(id))
        return step < 0 || maxima[knobIndex(id)] >= 5;
    return id >= int(sendTrim) && id <= int(mix);
}
static_assert(!wheelTarget(dspButton, -1) && !wheelTarget(dspButton, 0));
static_assert(wheelTarget(drive, -1) && !wheelTarget(bypass, -1));
// Both the LN Ratio and the 88RS EQ switch occupy the fifth control.
static_assert(knobCount < 5 || maxima[4] >= 5 ||
              (!wheelTarget(drive + 4, 0.75f) && !wheelTarget(drive + 4, 1)));

void color(cairo_t* c, unsigned rgb) {
    cairo_set_source_rgb(c, ((rgb >> 16) & 255) / 255., ((rgb >> 8) & 255) / 255., (rgb & 255) / 255.);
}

void box(cairo_t* c, int x, int y, double w, int h, unsigned rgb) {
    color(c, rgb);
    cairo_rectangle(c, x, y, w, h);
    cairo_fill(c);
}

void text(cairo_t* c, double x, int y, const char* s, unsigned rgb, int size = 12) {
    color(c, rgb);
    cairo_set_font_size(c, size);
    cairo_move_to(c, x, y);
    cairo_show_text(c, s);
}

void button(cairo_t* c, Button area, const char* s, bool on) {
    const auto [x, w, top, bottom] = area;
    color(c, on ? amber : 0x313a41);
    cairo_new_sub_path(c);
    cairo_arc(c, x + w - 4, top + 4, 4, -1.571, 0);
    cairo_arc(c, x + w - 4, bottom - 4, 4, 0, 1.571);
    cairo_arc(c, x + 4, bottom - 4, 4, 1.571, 3.142);
    cairo_arc(c, x + 4, top + 4, 4, 3.142, 4.713);
    cairo_fill(c);
    cairo_text_extents_t ext{};
    cairo_set_font_size(c, 11);
    cairo_text_extents(c, s, &ext);
    text(c, x + (w - ext.x_advance) * .5, (top + bottom) / 2 + 4, s, on ? 0x111518 : label, 11);
}

using Values = Settings;

// Host notifications for status, meter and sync can arrive separately.
// A retained reading is meaningful only while the return is in the mix.
struct Signal {
    Status state;
    ControlState control;
    bool bypassed, dry;

    explicit Signal(const Values& v)
        : state(Status(std::lround(v[status] * (count - 1)))),
          control(ControlState(std::lround(v[synchronization] * (controlStateCount - 1)))),
          bypassed(v[bypass] >= .5), dry(bypassed || v[mix] == 0.) {}

    bool receiving() const { return state == live || state == simulation; }
    float meter(double value) const {
        return receiving() && !dry && (control == pending || control == applied) && value > 0.
            ? float(value) : NAN;
    }
};

void footer(cairo_t* c, const Values& v, const Signal& signal, int current, bool art, bool missing,
            double scale, bool suspended, bool sendFailed) {
    constexpr const char* states[] = {"Disconnected", "Awaiting return", "DSP connected",
        "Interrupted", "Real time only", "Use 48 kHz", "Simulation", "Block too large", "Preset too late",
        "Loading DSP", "DSP busy", "DSP denied", "DSP fault", "Applying preset",
        "Releasing DSP", "DSP released"};
    static_assert(std::size(states) == count);
    constexpr const char* sync[controlStateCount] = {"", "Fixed preset", "Applying", "Synced"};
    const auto state = signal.state;
    box(c, 0, footerY, width, footerHeight, 0x11161a);
    cairo_select_font_face(c, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
    const bool fault = state == interrupted || state == presetMiss || state == oversized ||
                       state == deniedDSP || state == faultDSP;
    color(c, fault ? 0xff8278 : signal.dry || state == disconnected ? gray : state == live ? 0x83dbc0 : amber);
    cairo_arc(c, 25, 305, 4., 0, 6.29);
    cairo_fill(c);
    text(c, 37, 310, states[state], label, 13);
    const char* detail;
    char path[48];
    // The preference changes before the processor can drain its return.
    // Only its status report can confirm that the slot has been released.
    if (sendFailed)
        detail = "Request not sent";
    else if (suspended && state != releasingDSP && state != parkedDSP && !fault)
        detail = "Release requested";
    else if (!suspended && (state == releasingDSP || state == parkedDSP))
        detail = "Resume requested";
    else if (signal.receiving()) {
        const char* route = signal.bypassed ? "Bypass" : signal.dry ? "Dry" : v[mix] == 1. ? "Wet" : "Blend";
        const char* controls = sync[signal.control];
        std::snprintf(path, sizeof(path), "%s%s%s", route, *controls ? " · " : "", controls);
        detail = path;
    } else if (signal.dry)
        detail = signal.bypassed ? "Bypass · Dry" : "Dry only";
    else if (state == busyDSP)
        detail = "Waiting for a slot";
    else if (state == loadingDSP || state == settlingDSP)
        detail = "Wet signal pending";
    else if (state == filling)
        detail = "Buffering";
    else
        detail = v[mix] == 1. ? "Bypass for dry audio" : "Wet unavailable";
    text(c, 37, 328, detail, gray, 11);
    constexpr const char* titles[] = {"SEND", "RETURN", "WET MIX"};
    for (int i = 0; i < 3; ++i) {
        auto id = sendTrim + i;
        double level = v[id];
        int x = firstFader + i * faderSpacing;
        char value[32];
        if (id == mix)
            std::snprintf(value, sizeof(value), "%.0f%%", level * 100.);
        else
            std::snprintf(value, sizeof(value), "%+.1f dB", 48 * level - (i == 0 ? 48 : 36));
        text(c, x, 308, titles[i], gray, 11);
        cairo_text_extents_t ext{};
        cairo_text_extents(c, value, &ext);
        text(c, x + faderWidth - ext.x_advance, 308, value, label, 11);
        const int offset = int(std::lround(level * faderWidth));
        const auto fill = int(id) == current ? label : signal.bypassed ? gray : amber;
        box(c, x, 319, faderWidth, 4, 0x3c474d);
        box(c, x, 319, offset, 4, fill);
        if (id == returnTrim) // Unity is inside this trim's range.
            box(c, x + int(defaults[id] * faderWidth), 316, 1, 10, gray);
        box(c, x + offset - 4, 313, 8, 16, 0x080c10);
        box(c, x + offset - 3, 314, 6, 14, label);
    }
    char zoom[12];
    std::snprintf(zoom, sizeof(zoom), "%.0f%%", scale * 100.);
    button(c, {zoomX, zoomWidth}, zoom, false);
    if constexpr (!classCode)
        button(c, pageArea, missing ? "NO ART" : "UA PANEL", art);
    button(c, dspArea, suspended ? "Resume DSP" : "Release DSP", suspended && state == parkedDSP);
    button(c, {706, 94}, signal.bypassed ? "BYPASSED" : "BYPASS", signal.bypassed);
}

#if !defined(OA_CLASSIC) || defined(OA_CLASSIC_PANEL)
// The legacy renderer expects five positions even for shorter banks.
using PanelValues = std::array<float, std::max<size_t>(5, knobCount)>;
#endif

#ifdef OA_CLASSIC_PANEL
// Neve supplies its own EQ readout strip. Other faces use our value row.
constexpr bool stripPanel = std::string_view(OA_KEY).find("neve88") == 0;
// Four physical buttons omit ALL on the SE and combined ratios on Rev A and AE.
constexpr bool seRatios = knobCount == 5 && maxima[4] == 4;
constexpr int lastRatio = seRatios ? 4 : 10;
constexpr bool ratioBank = knobCount == 5 && maxima[4] == lastRatio;
constexpr Button ratioArea(int i) {
    constexpr int stride = seRatios ? 158 : 72;
    return {15 + stride * i, stride - 3, 222, 255};
}
constexpr int ratioHit(int px, int py) {
    for (int i = 0; i <= lastRatio; ++i)
        if (ratioArea(i).contains(px, py))
            return i;
    return noEdit;
}
static_assert(ratioArea(lastRatio).x + ratioArea(lastRatio).w < width);
static_assert(ratioHit(49, 239) == 0 && ratioHit(409, 239) == lastRatio / 2 && ratioHit(769, 239) == lastRatio);
static_assert(ratioHit(ratioArea(1).x - 1, 239) == noEdit && ratioHit(49, 255) == noEdit);

// Fit portrait preamps into the same usable height as a full channel strip.
// Draw and hit-test the exact same pixel rectangle even at fractional host zoom.
struct PanelFit {
    int left, w, h;
    bool contains(int x, int y) const { return x >= left && x < left + w && y >= 0 && y < h; }
};

PanelFit fitPanel(int available, int w, int h) {
    const auto scale = std::min(double(available) / w, (700. * available / width) / h);
    const int pixels = int(std::lround(w * scale));
    return {(available - pixels) / 2, pixels, int(std::lround(h * scale))};
}

constexpr size_t readoutRows = knobCount > 10 ? 2 : 1;
constexpr int readoutHeight = int(readoutRows) * 52;

void readouts(cairo_t* c, double scale, const PanelValues& values, int active, int height) {
    cairo_save(c);
    cairo_scale(c, scale, scale);
    box(c, 0, 0, width, height, 0x20262b);
    cairo_select_font_face(c, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
    constexpr size_t columns = (knobCount + readoutRows - 1) / readoutRows;
    for (size_t i = 0; i < knobCount; ++i) {
        const auto row = i / columns;
        const double pitch = (width - 40.) / std::min(columns, knobCount - row * columns);
        const auto x = 20 + (i % columns + .5) * pitch;
        const int y = ratioBank ? 178 : height - readoutHeight + int(row) * 52 + 19;
        classicface::caption(c, x, y, classicface::legend(knobs[i].label).c_str(), 12, gray, pitch - 8);
        char percent[16];
        std::snprintf(percent, sizeof(percent), "%.1f%%", knobPercent(i, values[i]));
        const int index = int(std::lround(values[i] * maxima[i]));
        const auto value = knobs[i].steps[0] ? classicface::legend(knobs[i].steps[index]) : std::string(percent);
        classicface::caption(c, x, y + 20, value.c_str(), 15, int(i) == active ? amber : label, pitch - 8);
    }
    if constexpr (ratioBank) {
        const int current = int(std::lround(values[4] * maxima[4]));
        for (int i = 0; i <= lastRatio; ++i)
            button(c, ratioArea(i), classicface::legend(knobs[4].steps[i]).c_str(), i == current);
    }
    cairo_restore(c);
}
#endif

class View final : public EditorView, public IPlugViewContentScaleSupport, public Linux::ITimerHandler {
    FUnknownPtr<Linux::IRunLoop> loop;
    xcb_connection_t* x = nullptr;
    xcb_window_t window = 0;
    cairo_surface_t* surface = nullptr;
    int faceHeight = footerY;
    int height() const { return faceHeight + footerHeight; }
#ifdef OA_CLASSIC_PANEL
    std::unique_ptr<void, decltype(&oa_classic_destroy)> face{nullptr, oa_classic_destroy};
    uint32_t panelWidth = 0, panelHeight = 0;
    std::vector<uint32_t> pixels;

    PanelFit panelFit() const { return fitPanel(rect.getWidth(), panelWidth, panelHeight); }

#elif !defined(OA_CLASSIC)
    void* face = nullptr;
    std::vector<uint32_t> pixels = std::vector<uint32_t>(width * faceHeight);
#endif
#ifdef OA_CLASSIC
    size_t page = 0;
#endif
    int changing = noEdit;
    int lastX = 0, lastY = 0;
    double dragValue = 0., maxZoom = 3.;
    bool dirty = true, art = false, missing = false, ticking = false;
    bool previousSuspended = false, sendFailed = false;
    Values previous{};

    double scale() const { return rect.getWidth() / double(width); }
    int facePixels() const { return int(std::lround(faceHeight * scale())); }
    double footerScale() const { return (rect.getHeight() - facePixels()) / double(footerHeight); }

    void zoom(bool backwards) {
        // Keep the size button accessible even on smaller displays.
        constexpr double levels[] = {.75, 1., 1.25, 1.5, 1.75, 2., 2.5, 3.};
        const auto first = std::begin(levels), last = std::end(levels);
        const auto next = std::upper_bound(first, last, scale());
        const auto current = std::lower_bound(first, last, scale());
        const auto target = backwards ? (current == first ? first : current - 1)
                                      : (next == last || *next > maxZoom ? first : next);
        setContentScaleFactor(float(*target));
    }

    Values readValues() const {
        Values v{};
        auto read = [&](ParamID id) {
            double value = controller->getParamNormalized(id);
            v[id] = std::isfinite(value) ? std::clamp(value, 0., 1.) : 0.;
        };
        for (auto id : writable)
            read(id);
        read(status);
        read(synchronization);
        if constexpr (!classCode)
            read(reduction);
        return v;
    }

#if !defined(OA_CLASSIC) || defined(OA_CLASSIC_PANEL)
    static PanelValues panelValues(const Values& v) {
        PanelValues values{};
        for (size_t i = 0; i < knobCount; ++i)
            values[i] = float(normalized(knobId(i), v[knobId(i)]));
        return values;
    }

    bool drawPanel(cairo_t* c, const Values& v, int active) {
        const auto knobs = panelValues(v);
        auto* rgba = reinterpret_cast<uint8_t*>(pixels.data());
        const auto capacity = pixels.size() * sizeof(uint32_t);
#ifdef OA_CLASSIC_PANEL
        const int w = panelWidth * 2, h = panelHeight * 2;
        const auto fit = panelFit();
        if (!oa_classic_render_values(face.get(), rgba, capacity, knobs.data(), knobs.size(), active))
            return false;
        if constexpr (!stripPanel)
            readouts(c, scale(), knobs, active, faceHeight);
#else
        const int w = rect.getWidth(), h = facePixels();
        if (!oa_legacy_render_sized(face, rgba, capacity, w, h, knobs.data(), Signal(v).meter(v[reduction]), active))
            return false;
#endif
        // The shared renderer is opaque RGBA. Cairo RGB24 is native 0x00RRGGBB.
        for (std::size_t i = 0; i < pixels.size(); ++i) {
            auto* p = rgba + 4 * i;
            pixels[i] = (uint32_t(p[0]) << 16) | (uint32_t(p[1]) << 8) | p[2];
        }
        auto* image = cairo_image_surface_create_for_data(rgba, CAIRO_FORMAT_RGB24, w, h, w * 4);
#ifdef OA_CLASSIC_PANEL
        cairo_translate(c, fit.left, 0);
        cairo_scale(c, double(fit.w) / w, double(fit.h) / h);
#endif
        cairo_set_source_surface(c, image, 0, 0);
        cairo_paint(c);
        cairo_surface_destroy(image);
        return true;
    }
#endif

    bool drawFace(cairo_t* c, const Values& v, int active) {
#ifdef OA_CLASSIC
#ifdef OA_CLASSIC_PANEL
        if (art && !page) {
            if (drawPanel(c, v, active))
                return true;
            art = false;
        }
#endif
        cairo_scale(c, scale(), scale());
        box(c, 0, 0, width, faceHeight, 0x20262b);
        cairo_translate(c, 0, (faceHeight - footerY) / 2);
        classicface::draw(c, knobValues(v).data(), active, page);
        return true;
#else
        return drawPanel(c, v, active);
#endif
    }

    void draw() {
        const auto v = readValues();
        const bool suspended = dspSuspended(controller);
        if (previousSuspended != suspended)
            sendFailed = false;
        if (!dirty && previous == v && previousSuspended == suspended)
            return;
        const Signal signal(v);
        const int active = changing >= int(drive) ? int(knobIndex(changing)) : noEdit;
        auto* c = cairo_create(surface);
        cairo_save(c);
        if (!drawFace(c, v, active)) {
            cairo_destroy(c);
            return;
        }
        cairo_restore(c);
        cairo_translate(c, 0, facePixels());
        cairo_scale(c, scale(), footerScale());
        cairo_translate(c, 0, -footerY);
        footer(c, v, signal, changing, art, missing, scale(), suspended, sendFailed);
#ifdef OA_CLASSIC
#ifdef OA_CLASSIC_PANEL
        if (face && (classicface::pages == 1 || (art && !stripPanel)))
            button(c, pageArea, "UA PANEL", art);
        else
#endif
        if constexpr (classicface::pages > 1) {
            char name[24];
            std::snprintf(name, sizeof(name), "%u / %u  ›", unsigned(page + 1), unsigned(classicface::pages));
            button(c, pageArea, name, page != 0);
        }
#endif
        cairo_destroy(c);
        cairo_surface_flush(surface);
        xcb_flush(x);
        previous = v;
        previousSuspended = suspended;
        dirty = false;
    }

    void end() {
        if (changing != noEdit) {
            auto id = changing;
            changing = noEdit;
            dirty = true;
            controller->endEdit(id);
        }
    }

    void update(double value) {
        value = normalized(changing, value);
        if (controller->getParamNormalized(changing) == value)
            return;
        if (controller->setParamNormalized(changing, value) == kResultOk) {
            controller->performEdit(changing, value);
            dirty = true;
        }
    }

    static std::array<double, knobCount> knobValues(const Values& v) {
        std::array<double, knobCount> values{};
        for (size_t i = 0; i < knobCount; ++i)
            values[i] = v[knobId(i)];
        return values;
    }

    int hit(int xPixel, int yPixel, float& step) {
        const int px = int(xPixel / scale());
        if (yPixel < facePixels()) {
            const int py = yPixel * faceHeight / facePixels();
#ifdef OA_CLASSIC_PANEL
            const auto v = readValues();
            if (art && !page) {
                if constexpr (ratioBank) {
                    if (const int i = ratioHit(px, py); i != noEdit) {
                        step = float(i) / lastRatio;
                        return knobId(4);
                    }
                }
                const auto fit = panelFit();
                if (!fit.contains(xPixel, yPixel))
                    return noEdit;
                const auto values = panelValues(v);
                const auto index = oa_classic_hit_values(face.get(),
                    float(xPixel - fit.left) * panelWidth / fit.w, float(yPixel) * panelHeight / fit.h,
                    values.data(), values.size(), &step);
                if (index < 0 || size_t(index) >= knobCount)
                    return noEdit;
                if (step < 0 && maxima[index] == 1)
                    step = v[knobId(index)] < 0.5 ? 1.f : 0.f;
                return int(knobId(index));
            }
            auto index = classicface::hit(px, py - (faceHeight - footerY) / 2, knobValues(v).data(), step, page);
#elif defined(OA_CLASSIC)
            auto index = classicface::hit(px, py, knobValues(readValues()).data(), step, page);
#else
            auto index = oa_legacy_hit(face, px, py, &step);
#endif
            return index < 0 ? noEdit : int(knobId(index));
        }
        const int py = footerY + int((yPixel - facePixels()) / footerScale());
#ifdef OA_CLASSIC_PANEL
        return footerHit(px, py, bool(face));
#else
        return footerHit(px, py);
#endif
    }

    void press(const xcb_button_press_event_t& e) {
        if (e.detail != 1 && e.detail != 4 && e.detail != 5)
            return;
        // A host can hide its parent without detaching this view, losing
        // the matching release. Never carry the old gesture into a new one.
        end();
        bool wheel = e.detail != 1;
        float step = -1;
        int id = hit(e.event_x, e.event_y, step);
        if (id == noEdit || (wheel && !wheelTarget(id, step)))
            return;
        if (id == dspButton) {
            sendFailed = !setDspSuspended(controller, !dspSuspended(controller));
            dirty = true;
            return;
        }
        if (id == zoomButton) {
            zoom(e.state & XCB_MOD_MASK_SHIFT);
            return;
        }
#ifdef OA_CLASSIC
        if (id == artworkButton) {
            const bool backwards = e.state & XCB_MOD_MASK_SHIFT;
            size_t extra = 0;
#ifdef OA_CLASSIC_PANEL
            // The compact Neve face already has all the controls of page 1.
            // Full panels instead have one extra page before the built-in bank.
            extra = face && !stripPanel;
#endif
            const auto count = classicface::pages + extra;
            const auto current = extra && art ? 0 : page + extra;
            const auto next = (current + (backwards ? count - 1 : 1)) % count;
            if (extra)
                art = !next;
            page = next ? next - extra : 0;
            dirty = true;
            return;
        }
#else
        if (id == artworkButton) {
            bool enable = !art;
            art = oa_legacy_artwork(face, enable) != 0;
            missing = enable && !art;
            dirty = true;
            return;
        }
#endif
        // Notification only. Some hosts don't implement gesture bracketing.
        controller->beginEdit(id);
        changing = id;
        lastX = e.event_x;
        lastY = e.event_y;
        dirty = true;
        // The LN host may supply an intermediate automation value. Start a
        // gesture from the same cell the panel displays and the DSP uses.
        const double current = normalized(id, controller->getParamNormalized(id));
        dragValue = current;
        if (id == bypass)
            update(current >= .5 ? 0. : 1.);
        else if (!wheel && (e.state & XCB_MOD_MASK_CONTROL))
            update(defaults[id]);
        else if (wheel) {
            const double amount = (e.state & XCB_MOD_MASK_SHIFT) ? .002 : .02;
            const int direction = e.detail == 4 ? 1 : -1;
#ifdef OA_CLASSIC
            if (id >= int(drive) && knobs[knobIndex(id)].steps[0]) {
                // Wheel up selects the row above the current one.
                const int last = maxima[knobIndex(id)];
                const int index = int(std::lround(current * last));
                update(double(classicface::choice(last + 1, index, -direction)) / last);
            } else
#endif
            if (id >= int(drive)) {
                // Step from the cell center even when its factory value is off-grid.
                // update() maps the destination cell back to the exact preset.
                const auto k = knobIndex(id);
                const double cells = double(maxima[k]) / strides[k];
                const double jump = std::max(1., std::round(amount * cells));
                update((std::round(current * cells) + direction * jump) / cells);
            } else
                update(current + direction * amount);
        } else if (step >= 0.)
            update(step);
        else
            return; // Hold one DAW gesture over the entire drag.
        end();
    }

    void move(const xcb_motion_notify_event_t& e) {
        if (changing == noEdit)
            return;
        double dx = (e.event_x - lastX) / scale();
        double dy = (lastY - e.event_y) * double(faceHeight) / facePixels();
        lastX = e.event_x;
        lastY = e.event_y;
        // Match rack's linear knob gesture and plugin-ui's 200 point span.
        double delta = changing >= int(drive) ? (dy + .25 * dx) / 200. : dx / double(faderWidth);
        if (e.state & XCB_MOD_MASK_SHIFT)
            delta *= .1;
        dragValue = std::clamp(dragValue + delta, 0., 1.);
        update(dragValue);
    }

    void cleanup() {
        if (ticking) {
            ticking = false;
            loop->unregisterTimer(this);
        }
        loop = nullptr;
        end();
        if (surface) {
            // Cairo caches XCB devices by connection address. Each editor
            // owns its connection, so retire the device before disconnect.
            auto* device = cairo_device_reference(cairo_surface_get_device(surface));
            cairo_surface_finish(surface);
            cairo_surface_destroy(surface);
            if (device) {
                cairo_device_finish(device);
                cairo_device_destroy(device);
            }
        }
        surface = nullptr;
        if (x)
            xcb_disconnect(x);
        x = nullptr;
        window = 0;
#ifndef OA_CLASSIC
        oa_legacy_destroy(face);
        face = nullptr;
        art = missing = false;
#endif
    }

public:
    explicit View(EditController* c) : EditorView(c) {
#ifdef OA_CLASSIC_PANEL
        // Hosts query getSize before attachment. Keep this layout until the
        // view dies, including any detach/reattach cycle on the same view.
        face.reset(oa_classic_create(OA_KEY, &panelWidth, &panelHeight));
        if (face) {
            art = true;
            if constexpr (stripPanel)
                faceHeight = int(panelHeight);
            else
                faceHeight = std::max(footerY, fitPanel(width, panelWidth, panelHeight).h + readoutHeight);
            pixels.resize(panelWidth * panelHeight * 4);
        }
#endif
        rect = ViewRect(0, 0, width, height());
    }
    ~View() override { cleanup(); }
    DEFINE_INTERFACES
        DEF_INTERFACE(Linux::ITimerHandler)
        DEF_INTERFACE(IPlugViewContentScaleSupport)
    END_DEFINE_INTERFACES(EditorView)
    REFCOUNT_METHODS(EditorView)

    tresult PLUGIN_API setContentScaleFactor(ScaleFactor factor) override {
        if (!std::isfinite(factor) || factor <= 0.f)
            return kInvalidArgument;
        factor = std::clamp(factor, .5f, 3.f);
        ViewRect wanted(0, 0, int(std::lround(width * factor)), int(std::lround(height() * factor)));
        if (wanted.getWidth() == rect.getWidth() && wanted.getHeight() == rect.getHeight())
            return kResultTrue;
        // Hosts can set the initial scale even before setFrame. Once there is a
        // frame, only commit the new dimensions in the host's onSize callback.
        return plugFrame ? plugFrame->resizeView(this, &wanted) : onSize(&wanted);
    }

    tresult PLUGIN_API onSize(ViewRect* size) override {
        if (!size)
            return kInvalidArgument;
        const auto w = int64_t(size->right) - size->left;
        const auto h = int64_t(size->bottom) - size->top;
        if (w < width / 2 || w > width * 3 || std::abs(h - w * double(height()) / width) > 1.)
            return kInvalidArgument;
        if (w != rect.getWidth() || h != rect.getHeight()) {
            end();
#ifndef OA_CLASSIC
            pixels.resize(w * std::lround(faceHeight * double(w) / width));
#endif
            if (surface) {
                const uint32_t dimensions[] = {uint32_t(w), uint32_t(h)};
                xcb_configure_window(x, window, XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, dimensions);
                cairo_xcb_surface_set_size(surface, w, h);
                xcb_flush(x);
            }
            dirty = true;
        }
        return EditorView::onSize(size);
    }

    tresult PLUGIN_API isPlatformTypeSupported(FIDString type) override {
        return type && !std::strcmp(type, kPlatformTypeX11EmbedWindowID) ? kResultTrue : kResultFalse;
    }
    tresult PLUGIN_API attached(void* parent, FIDString type) override {
        if (x || !parent || isPlatformTypeSupported(type) != kResultTrue)
            return kResultFalse;
        loop = FUnknownPtr<Linux::IRunLoop>(plugFrame);
        if (!loop)
            loop = FUnknownPtr<Linux::IRunLoop>(controller->getHostContext());
        if (!loop)
            return kResultFalse;
        auto failed = [&] { cleanup(); return kResultFalse; };
        x = xcb_connect(nullptr, nullptr);
        if (!x || xcb_connection_has_error(x))
            return failed();
        auto parentId = xcb_window_t(reinterpret_cast<uintptr_t>(parent));
        auto cookie = xcb_get_window_attributes(x, parentId);
        auto* attrs = xcb_get_window_attributes_reply(x, cookie, nullptr);
        if (!attrs)
            return failed();
        xcb_visualtype_t* visual = nullptr;
        for (auto s = xcb_setup_roots_iterator(xcb_get_setup(x)); s.rem; xcb_screen_next(&s))
            for (auto d = xcb_screen_allowed_depths_iterator(s.data); d.rem; xcb_depth_next(&d))
                for (auto v = xcb_depth_visuals_iterator(d.data); v.rem; xcb_visualtype_next(&v))
                    if (v.data->visual_id == attrs->visual) {
                        visual = v.data;
                        maxZoom = std::min(.95 * s.data->width_in_pixels / width,
                                           .8 * s.data->height_in_pixels / height());
                    }
        std::free(attrs);
        if (!visual)
            return failed();
#ifndef OA_CLASSIC
        if (!(face = oa_legacy_create()))
            return failed();
        art = oa_legacy_artwork(face, 1) != 0;
#endif
        window = xcb_generate_id(x);
        const uint32_t mask = XCB_EVENT_MASK_EXPOSURE | XCB_EVENT_MASK_BUTTON_PRESS |
                              XCB_EVENT_MASK_BUTTON_RELEASE | XCB_EVENT_MASK_BUTTON_1_MOTION |
                              XCB_EVENT_MASK_STRUCTURE_NOTIFY | XCB_EVENT_MASK_VISIBILITY_CHANGE;
        auto create = xcb_create_window_checked(x, XCB_COPY_FROM_PARENT, window, parentId,
            0, 0, rect.getWidth(), rect.getHeight(), 0, XCB_WINDOW_CLASS_INPUT_OUTPUT, visual->visual_id,
            XCB_CW_EVENT_MASK, &mask);
        if (auto* error = xcb_request_check(x, create)) {
            std::free(error);
            return failed();
        }
        surface = cairo_xcb_surface_create(x, window, visual, rect.getWidth(), rect.getHeight());
        if (cairo_surface_status(surface) != CAIRO_STATUS_SUCCESS ||
            loop->registerTimer(this, 24) != kResultOk)
            return failed();
        ticking = true;
        xcb_map_window(x, window);
        dirty = true;
        draw();
        return EditorView::attached(parent, type);
    }

    tresult PLUGIN_API removed() override {
        cleanup();
        return EditorView::removed();
    }

    void PLUGIN_API onTimer() override {
        if (!ticking || !x)
            return;
        for (unsigned count = 0; count < 256; ++count) {
            auto* e = xcb_poll_for_event(x);
            if (!e)
                break;
            switch (e->response_type & 0x7f) {
            case XCB_EXPOSE: dirty = true; break;
            case XCB_UNMAP_NOTIFY: end(); break;
            case XCB_VISIBILITY_NOTIFY:
                if (reinterpret_cast<xcb_visibility_notify_event_t*>(e)->state == XCB_VISIBILITY_FULLY_OBSCURED)
                    end();
                break;
            case XCB_BUTTON_PRESS: press(*reinterpret_cast<xcb_button_press_event_t*>(e)); break;
            case XCB_BUTTON_RELEASE:
                if (reinterpret_cast<xcb_button_release_event_t*>(e)->detail == 1)
                    end();
                break;
            case XCB_MOTION_NOTIFY: move(*reinterpret_cast<xcb_motion_notify_event_t*>(e)); break;
            }
            std::free(e);
        }
        if (changing != noEdit) {
            // Ancestor unmaps do not always deliver UnmapNotify on the
            // child. A lost implicit grab must still finish host automation.
            auto* pointer = xcb_query_pointer_reply(x, xcb_query_pointer(x, window), nullptr);
            if (!pointer || !(pointer->mask & XCB_BUTTON_MASK_1))
                end();
            std::free(pointer);
        }
        draw();
    }
};
} // namespace

IPlugView* makePanel(EditController* controller) {
    return new View(controller);
}
} // namespace oa
