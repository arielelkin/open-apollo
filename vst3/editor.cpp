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
#include <string>
#include <string_view>
#include <vector>

namespace oa {
using namespace Steinberg;
using namespace Steinberg::Vst;

bool dspSuspended(EditController*);
bool setDspSuspended(EditController*, bool);

namespace {

constexpr int width = 820, compactHeight = 280, footerHeight = 24;
constexpr int menuHeight = 78, faderSpacing = 132, faderWidth = 112;
constexpr int noEdit = -1;
constexpr int originalButton = -2, zoomButton = -3, dspButton = -4, optionsButton = -5, pageButton = -6;
constexpr int openApolloButton = -7;

// The face, disclosure row and optional controls occupy disjoint rectangles.
// Menu coordinates start immediately below the disclosure row.
struct Button {
    int x, w, top, bottom;
    constexpr bool contains(int px, int py) const {
        return px >= x && px < x + w && py >= top && py < bottom;
    }
};

struct Layout {
    int w = width;
    constexpr int faderY() const { return w < width ? menuHeight : 0; }
    constexpr int height() const { return menuHeight + faderY(); }
    constexpr int faderX(int i) const {
        return (w < width ? (w - 2 * faderSpacing - faderWidth) / 2 : 422) + i * faderSpacing;
    }
    static constexpr Button options() { return {10, 94, 1, 23}; }
    static constexpr Button dsp() { return {16, 148, 45, 70}; }
    static constexpr Button original() { return {186, 92, 33, 61}; }
    static constexpr Button openApollo() { return {278, 112, 33, 61}; }
    constexpr Button below(int i) const { return {faderX(i), faderWidth, faderY() + 46, faderY() + 70}; }

    constexpr int menuHit(int px, int py, bool hasPanel) const {
        if (dsp().contains(px, py))
            return dspButton;
        if (hasPanel && original().contains(px, py))
            return originalButton;
        if (openApollo().contains(px, py))
            return openApolloButton;
        if (below(0).contains(px, py))
            return zoomButton;
        if (knobCount > 5 && below(1).contains(px, py))
            return pageButton;
        if (below(2).contains(px, py))
            return bypass;
        if (py < faderY() + 5 || py >= faderY() + 43)
            return noEdit;
        for (int i = 0; i < 3; ++i) {
            int dx = px - faderX(i);
            if (dx >= -4 && dx <= faderWidth + 4)
                return int(sendTrim) + i;
        }
        return noEdit;
    }
};
static_assert(Layout{}.menuHit(240, 40, true) == originalButton && Layout{}.menuHit(240, 40, false) == noEdit);
static_assert(Layout{}.menuHit(278, 40, true) == openApolloButton && Layout{}.menuHit(330, 40, false) == openApolloButton);
static_assert(Layout{}.menuHit(66, 47, true) == dspButton && Layout{}.menuHit(66, 33, true) == noEdit);
static_assert(Layout{}.menuHit(598, 47, true) == (knobCount > 5 ? pageButton : noEdit));
static_assert(Layout{}.menuHit(718, 37, true) == mix && Layout{}.menuHit(753, 47, true) == bypass &&
              Layout{}.menuHit(444, 58, true) == zoomButton);
static_assert(Layout{450}.menuHit(130, 47, true) == dspButton && Layout{451}.menuHit(380, 106, true) == mix);
static_assert(Layout{450}.menuHit(380, 129, true) == bypass && Layout{451}.menuHit(280, 47, true) == openApolloButton);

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

enum class Edge { Both, Left, Right };

void button(cairo_t* c, Button area, const char* s, bool on, Edge edge = Edge::Both, bool enabled = true) {
    const auto [x, w, top, bottom] = area;
    color(c, on ? amber : 0x313a41);
    cairo_new_sub_path(c);
    cairo_arc(c, x + w - 4, top + 4, 4, -1.571, 0);
    cairo_arc(c, x + w - 4, bottom - 4, 4, 0, 1.571);
    cairo_arc(c, x + 4, bottom - 4, 4, 1.571, 3.142);
    cairo_arc(c, x + 4, top + 4, 4, 3.142, 4.713);
    if (edge != Edge::Both)
        cairo_rectangle(c, edge == Edge::Left ? x + w - 4 : x, top, 4, bottom - top);
    cairo_fill(c);
    cairo_text_extents_t ext{};
    cairo_set_font_size(c, 11);
    cairo_text_extents(c, s, &ext);
    text(c, x + (w - ext.x_advance) * .5, (top + bottom) / 2 + 4, s, on ? 0x111518 : enabled ? label : 0x8c979d, 11);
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

void menu(cairo_t* c, Layout layout, const Values& v, int current, bool art, bool hasPanel,
          size_t page, double scale, bool suspended, bool sendFailed) {
    const Signal signal(v);
    constexpr const char* states[] = {"Disconnected", "Awaiting return", "DSP connected",
        "Interrupted", "Real time only", "Use 48 kHz", "Simulation", "Block too large", "Preset too late",
        "Loading DSP", "DSP busy", "DSP denied", "DSP fault", "Applying preset",
        "Deactivating", "DSP inactive"};
    static_assert(std::size(states) == count);
    constexpr const char* sync[controlStateCount] = {"", "Fixed preset", "Applying", "Synced"};
    const auto state = signal.state;
    box(c, 0, 0, layout.w, layout.height(), 0x11161a);
    cairo_select_font_face(c, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
    const bool fault = state == interrupted || state == presetMiss || state == oversized ||
                       state == deniedDSP || state == faultDSP;
    color(c, fault ? 0xff8278 : signal.dry || state == disconnected ? gray : state == live ? 0x83dbc0 : amber);
    cairo_arc(c, 20, 15, 4., 0, 6.29);
    cairo_fill(c);
    text(c, 31, 19, states[state], label, 12);
    const char* detail;
    char path[48];
    // The preference changes before the processor can drain its return.
    // Only its status report can confirm that the slot has been released.
    if (sendFailed)
        detail = "Request not sent";
    else if (suspended && state != releasingDSP && state != parkedDSP && !fault)
        detail = "Deactivation requested";
    else if (!suspended && (state == releasingDSP || state == parkedDSP))
        detail = "Activation requested";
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
    text(c, 16, 36, detail, gray, 11);
    button(c, layout.dsp(), suspended ? "Activate" : "Deactivate", suspended && state == parkedDSP);
    text(c, layout.original().x, 22, "Appearance", label);
    button(c, layout.original(), "Original", art, Edge::Left, hasPanel);
    button(c, layout.openApollo(), "Open Apollo", !art, Edge::Right);
    cairo_save(c);
    cairo_translate(c, 0, layout.faderY());
    constexpr const char* titles[] = {"Send", "Return", "Wet Mix"};
    for (int i = 0; i < 3; ++i) {
        auto id = sendTrim + i;
        double level = v[id];
        int x = layout.faderX(i);
        char value[32];
        if (id == mix)
            std::snprintf(value, sizeof(value), "%.0f%%", level * 100.);
        else
            std::snprintf(value, sizeof(value), "%+.1f dB", 48 * level - (i == 0 ? 48 : 36));
        text(c, x, 17, titles[i], gray, 11);
        cairo_text_extents_t ext{};
        cairo_text_extents(c, value, &ext);
        text(c, x + faderWidth - ext.x_advance, 17, value, label, 11);
        const int offset = int(std::lround(level * faderWidth));
        const auto fill = int(id) == current ? label : signal.bypassed ? gray : amber;
        box(c, x, 29, faderWidth, 4, 0x3c474d);
        box(c, x, 29, offset, 4, fill);
        if (id == returnTrim) // Unity is inside this trim's range.
            box(c, x + int(defaults[id] * faderWidth), 26, 1, 10, gray);
        box(c, x + offset - 4, 23, 8, 16, 0x080c10);
        box(c, x + offset - 3, 24, 6, 14, label);
    }
    cairo_restore(c);
    char zoom[20];
    std::snprintf(zoom, sizeof(zoom), "Zoom   %.0f%%", scale * 100.);
    button(c, layout.below(0), zoom, false);
    if constexpr (knobCount > 5) {
        char name[24];
        std::snprintf(name, sizeof(name), "%u/%u  ›", unsigned(page + 1), unsigned((knobCount + 4) / 5));
        button(c, layout.below(1), art ? "Pages" : name, false);
    }
    button(c, layout.below(2), signal.bypassed ? "Bypassed" : "Bypass", signal.bypassed);
}

#if !defined(OA_CLASSIC) || defined(OA_CLASSIC_PANEL)
// The legacy renderer expects five positions even for shorter banks.
using PanelValues = std::array<float, std::max<size_t>(5, knobCount)>;
#endif

#ifdef OA_CLASSIC_PANEL
// The full-height 88RS artwork already includes the complete control bank.
constexpr bool nativeStrip = std::string_view(OA_KEY).find("neve88") == 0;
// Four physical buttons omit ALL on the SE and combined ratios on Rev A and AE.
constexpr bool seRatios = knobCount == 5 && maxima[4] == 4;
constexpr int lastRatio = seRatios ? 4 : 10;
constexpr bool ratioBank = knobCount == 5 && maxima[4] == lastRatio;
constexpr int ratioHeight = ratioBank ? 44 : 0;
constexpr Button ratioArea(int i) {
    constexpr int stride = seRatios ? 158 : 72;
    return {15 + stride * i, stride - 3, 6, 39};
}
constexpr int ratioHit(int px, int py) {
    for (int i = 0; i <= lastRatio; ++i)
        if (ratioArea(i).contains(px, py))
            return i;
    return noEdit;
}
static_assert(ratioArea(lastRatio).x + ratioArea(lastRatio).w < width);
static_assert(ratioHit(49, 22) == 0 && ratioHit(409, 22) == lastRatio / 2 && ratioHit(769, 22) == lastRatio);
static_assert(ratioHit(ratioArea(1).x - 1, 22) == noEdit && ratioHit(49, 39) == noEdit);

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

#endif

// Build the frame on an X pixmap. One clipped CopyArea publishes all changed
// rectangles together, even when Cairo splits a large image into many requests.
class Damage {
    std::unique_ptr<cairo_region_t, decltype(&cairo_region_destroy)> region{cairo_region_create(), cairo_region_destroy};

public:
    bool empty() const { return cairo_region_is_empty(region.get()); }

    void add(int x, int y, int w, int h) {
        const cairo_rectangle_int_t rect{x, y, w, h};
        cairo_region_union_rectangle(region.get(), &rect);
    }

    void clip(cairo_t* c) const {
        for (int i = 0; i < cairo_region_num_rectangles(region.get()); ++i) {
            cairo_rectangle_int_t r;
            cairo_region_get_rectangle(region.get(), i, &r);
            cairo_rectangle(c, r.x, r.y, r.width, r.height);
        }
        cairo_clip(c);
    }

    void present(xcb_connection_t* x, xcb_pixmap_t pixmap, xcb_window_t window, xcb_gcontext_t gc) {
        if (empty())
            return;
        std::vector<xcb_rectangle_t> rects(cairo_region_num_rectangles(region.get()));
        for (size_t i = 0; i < rects.size(); ++i) {
            cairo_rectangle_int_t r;
            cairo_region_get_rectangle(region.get(), i, &r);
            rects[i] = {int16_t(r.x), int16_t(r.y), uint16_t(r.width), uint16_t(r.height)};
        }
        cairo_rectangle_int_t bounds;
        cairo_region_get_extents(region.get(), &bounds);
        xcb_set_clip_rectangles(x, XCB_CLIP_ORDERING_UNSORTED, gc, 0, 0, rects.size(), rects.data());
        xcb_copy_area(x, pixmap, window, gc, bounds.x, bounds.y, bounds.x, bounds.y, bounds.width, bounds.height);
        xcb_flush(x);
        cairo_region_subtract_rectangle(region.get(), &bounds);
    }
};

class View final : public EditorView, public IPlugViewContentScaleSupport, public Linux::ITimerHandler {
    FUnknownPtr<Linux::IRunLoop> loop;
    xcb_connection_t* x = nullptr;
    xcb_window_t window = 0;
    xcb_pixmap_t pixmap = 0;
    xcb_gcontext_t gc = 0;
    uint8_t depth = 0;
    cairo_surface_t* surface = nullptr;
    Damage damage;
    Layout layout;
    int faceHeight = compactHeight;
    int height() const { return faceHeight + footerHeight + (options ? layout.height() : 0); }
#ifdef OA_CLASSIC_PANEL
    std::unique_ptr<void, decltype(&oa_classic_destroy)> face{nullptr, oa_classic_destroy};
    uint32_t panelWidth = 0, panelHeight = 0;

    PanelFit panelFit() const {
        const int h = facePixels() - int(std::lround(ratioHeight * scale()));
        if constexpr (nativeStrip)
            return {0, rect.getWidth(), h};
        auto fit = fitPanel(rect.getWidth(), panelWidth, panelHeight);
        fit.h = h;
        return fit;
    }

#elif !defined(OA_CLASSIC)
    std::unique_ptr<void, decltype(&oa_legacy_destroy)> face{nullptr, oa_legacy_destroy};
#endif
#if !defined(OA_CLASSIC) || defined(OA_CLASSIC_PANEL)
    std::vector<uint32_t> pixels, rgb;
#endif
    size_t page = 0;
    int changing = noEdit;
    int lastX = 0, lastY = 0;
    double dragValue = 0., maxZoom = 3., horizontalSpan = 0.;
    bool rebuild = true, art = false, missing = false, ticking = false;
    bool options = false;
    bool previousSuspended = false, sendFailed = false, previousFailure = false;
    int previousEdit = noEdit;
    int hover = noEdit, previousReadout = noEdit;
    Values previous{};

    double scale() const { return rect.getWidth() / double(layout.w); }
    double compactScale() const {
        return std::min(rect.getWidth() / double(width), facePixels() / double(compactHeight));
    }
    double compactLeft() const { return (rect.getWidth() - width * compactScale()) / 2; }
    double compactTop() const { return (facePixels() - compactHeight * compactScale()) / 2; }
    int facePixels() const { return int(std::lround(faceHeight * scale())); }
    int menuPixels() const { return options ? int(std::lround(layout.height() * scale())) : 0; }
    int menuTop() const { return int(std::lround((faceHeight + footerHeight) * scale())); }

    // Some hosts defer or reject resizeView. Fit the full design inside the
    // confirmed viewport until onSize succeeds. Keep the raster resolution
    // unchanged and use the same transform for painting, hits and damage.
    double fit() const {
        const int design = menuTop() + menuPixels();
        return design <= rect.getHeight() + 1 ? 1. : double(rect.getHeight()) / design;
    }
    double inset() const { return (1. - fit()) * rect.getWidth() * .5; }

    void dirty(int x, int y, int w, int h) {
        const double s = fit();
        const int left = int(std::floor(inset() + x * s)), top = int(std::floor(y * s));
        damage.add(left, top, int(std::ceil(inset() + (x + w) * s)) - left,
                   int(std::ceil((y + h) * s)) - top);
    }

    bool hasPanel() const {
#ifdef OA_CLASSIC_PANEL
        return bool(face) && !missing;
#else
        return !classCode && !missing;
#endif
    }

    void zoom(bool backwards) {
        // Keep the size button accessible even on smaller displays.
        constexpr double levels[] = {.75, 1., 1.25, 1.5, 1.75, 2., 2.5, 3.};
        const auto first = std::begin(levels), last = std::end(levels);
        // The odd-width 88RS rounds at fractional scales. Compare pixels so
        // repeated zoom clicks never get stuck on the same rounded size.
        const auto current = std::find_if(first, last, [&](double level) {
            return std::lround(level * layout.w) >= rect.getWidth();
        });
        const auto next = std::find_if(current, last, [&](double level) {
            return std::lround(level * layout.w) > rect.getWidth();
        });
        const auto target = backwards ? (current == first ? first : current - 1)
                                      : (next == last || *next > maxZoom ? first : next);
        setContentScaleFactor(float(std::min(*target, maxZoom)));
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

    // Keep an RGB24 backing image in panel coordinates. Compare while
    // unpacking RGBA so even the needle and linked switches can invalidate
    // independent tiles without hard-coding artwork-specific rectangles.
    bool preparePanel(const Values& v, int active) {
        const auto values = panelValues(v);
#ifdef OA_CLASSIC_PANEL
        const int w = panelWidth * 2, h = panelHeight * 2;
        const auto fit = panelFit();
        const int left = fit.left;
        const double sx = double(fit.w) / w, sy = double(fit.h) / h;
#else
        const int w = rect.getWidth(), h = facePixels();
        constexpr int left = 0;
        constexpr double sx = 1., sy = 1.;
#endif
        pixels.resize(w * h);
        rgb.resize(w * h);
        auto* rgba = reinterpret_cast<uint8_t*>(pixels.data());
        const auto capacity = pixels.size() * sizeof(uint32_t);
        const Signal signal(v);
#ifdef OA_CLASSIC_PANEL
        if (!oa_classic_render_values(face.get(), rgba, capacity, values.data(), values.size(), active, signal.bypassed))
            return false;
#else
        if (!oa_legacy_render_sized(face.get(), rgba, capacity, w, h, values.data(), signal.meter(v[reduction]),
                                    active, signal.bypassed))
            return false;
#endif
        constexpr int tile = 32;
        for (int y = 0; y < h; y += tile) {
            for (int x = 0; x < w; x += tile) {
                const int right = std::min(x + tile, w), bottom = std::min(y + tile, h);
                bool changed = false;
                for (int j = y; j < bottom; ++j) {
                    for (int i = j * w + x; i < j * w + right; ++i) {
                        const auto* p = rgba + 4 * i;
                        const uint32_t color = (uint32_t(p[0]) << 16) | (uint32_t(p[1]) << 8) | p[2];
                        if (rgb[i] != color) {
                            rgb[i] = color;
                            changed = true;
                        }
                    }
                }
                if (!rebuild && changed) {
                    // Include the bilinear filter's one source pixel footprint.
                    const int x0 = int(std::floor(std::max(0, x - 1) * sx));
                    const int y0 = int(std::floor(std::max(0, y - 1) * sy));
                    const int x1 = int(std::ceil(std::min(w, right + 1) * sx));
                    const int y1 = int(std::ceil(std::min(h, bottom + 1) * sy));
                    dirty(left + x0, y0, x1 - x0, y1 - y0);
                }
            }
        }
        return true;
    }

    void drawPanel(cairo_t* c, const Values& v) {
#ifdef OA_CLASSIC_PANEL
        const int w = panelWidth * 2, h = panelHeight * 2;
        const auto fit = panelFit();
        if (fit.left || fit.w != rect.getWidth() || ratioBank)
            box(c, 0, 0, rect.getWidth(), facePixels(), 0x20262b);
        if constexpr (ratioBank) {
            cairo_save(c);
            cairo_translate(c, 0, fit.h);
            cairo_scale(c, scale(), double(facePixels() - fit.h) / ratioHeight);
            cairo_select_font_face(c, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
            const int current = int(std::lround(normalized(ratio, v[ratio]) * lastRatio));
            for (int i = 0; i <= lastRatio; ++i)
                button(c, ratioArea(i), classicface::legend(knobs[4].steps[i]).c_str(), i == current);
            cairo_restore(c);
        }
        cairo_translate(c, fit.left, 0);
        cairo_rectangle(c, 0, 0, fit.w, fit.h);
        cairo_clip(c);
        cairo_scale(c, double(fit.w) / w, double(fit.h) / h);
#else
        (void)v;
        const int w = rect.getWidth(), h = facePixels();
#endif
        auto* image = cairo_image_surface_create_for_data(reinterpret_cast<uint8_t*>(rgb.data()),
                                                          CAIRO_FORMAT_RGB24, w, h, w * 4);
        cairo_set_source_surface(c, image, 0, 0);
        cairo_pattern_set_filter(cairo_get_source(c), CAIRO_FILTER_BILINEAR);
        cairo_pattern_set_extend(cairo_get_source(c), CAIRO_EXTEND_PAD);
        cairo_paint(c);
        cairo_surface_destroy(image);
    }
#endif

    bool changed(size_t i, const Values& v) const {
        const int id = int(knobId(i));
        return v[id] != previous[id] || (id == changing) != (id == previousEdit);
    }

    bool invalidateFace(const Values& v, int active) {
#if !defined(OA_CLASSIC) || defined(OA_CLASSIC_PANEL)
        if (!classCode || art) {
            bool redraw = rebuild || Signal(v).bypassed != Signal(previous).bypassed;
#ifndef OA_CLASSIC
            const float now = Signal(v).meter(v[reduction]), before = Signal(previous).meter(previous[reduction]);
            redraw |= now != before && (std::isfinite(now) || std::isfinite(before));
#endif
            for (size_t i = 0; i < knobCount; ++i) {
                if (!changed(i, v))
                    continue;
                redraw = true;
#ifdef OA_CLASSIC_PANEL
                if constexpr (ratioBank) {
                    if (i == 4) {
                        const int y = panelFit().h;
                        dirty(0, y, rect.getWidth(), facePixels() - y);
                    }
                }
#endif
            }
            if (!redraw)
                return true;
            if (preparePanel(v, active)) {
                if (art)
                    missing = false;
                return true;
            }
            missing = true;
#ifdef OA_CLASSIC_PANEL
            art = false;
            rebuild = true;
#else
            // Never replace a complete frame with a failed render.
            if (!art)
                return false;
            oa_legacy_artwork(face.get(), 0);
            art = false;
            rebuild = true;
            return preparePanel(v, active);
#endif
        }
#else
        (void)active;
#endif
#ifdef OA_CLASSIC
        if (rebuild)
            return true;
        for (size_t i = page * classicface::columns; i < std::min(knobCount, (page + 1) * classicface::columns); ++i) {
            if (!changed(i, v))
                continue;
            const auto x = classicface::center(i) - classicface::pitch / 2;
            const auto s = compactScale();
            dirty(int(compactLeft() + x * s), int(compactTop() + 56 * s),
                  int(std::ceil(classicface::pitch * s)) + 1, int(212 * s) + 1);
        }
#endif
        return true;
    }

    void drawFace(cairo_t* c, const Values& v, [[maybe_unused]] int active) {
#if !defined(OA_CLASSIC) || defined(OA_CLASSIC_PANEL)
        if (!classCode || art) {
            drawPanel(c, v);
            return;
        }
#endif
#ifdef OA_CLASSIC
        box(c, 0, 0, rect.getWidth(), facePixels(), 0x20262b);
        cairo_translate(c, compactLeft(), compactTop());
        cairo_scale(c, compactScale(), compactScale());
        classicface::draw(c, knobValues(v).data(), active, page);
#endif
    }

    void readout(cairo_t* c, int id, const Values& v) const {
        if (!isKnob(id))
            return;
        auto* parameter = controller->getParameterObject(id);
        String128 value{};
        if (!parameter || controller->getParamStringByValue(id, v[id], value) != kResultOk)
            return;
        // The catalogue's ASCII labels, choices and units match the host.
        const auto& info = parameter->getInfo();
        std::u16string title(info.title);
        title = title.substr(0, title.find(u" (")) + u"   " + value + info.units;
        text(c, 118, 16, std::string(title.begin(), title.end()).c_str(), label);
    }

    void invalidateMenu(const Values& v, bool suspended) {
        const int top = menuTop();
        if (previousSuspended != suspended || previousFailure != sendFailed ||
            v[bypass] != previous[bypass] || v[status] != previous[status] ||
            v[synchronization] != previous[synchronization]) {
            dirty(0, top, rect.getWidth(), menuPixels());
            return;
        }
        // Only the route label changes when crossing either mix endpoint.
        if ((v[mix] == 0.) != (previous[mix] == 0.) || (v[mix] == 1.) != (previous[mix] == 1.))
            dirty(0, top, int(172 * scale()), menuHeight * menuPixels() / layout.height());
        for (int i = 0; i < 3; ++i) {
            const int id = int(sendTrim) + i;
            if (v[id] == previous[id] && (id == changing) == (id == previousEdit))
                continue;
            const int y = layout.faderY() * menuPixels() / layout.height();
            dirty(int((layout.faderX(i) - 6) * scale()), top + y,
                  int(std::ceil((faderWidth + 12) * scale())) + 1, menuPixels() - y);
        }
    }

    void draw() {
        const auto v = readValues();
        const int shown = isKnob(changing) ? changing : hover;
        const bool suspended = dspSuspended(controller);
        if (previousSuspended != suspended)
            sendFailed = false;
        if (!rebuild && damage.empty() && previous == v && previousSuspended == suspended &&
            previousEdit == changing && previousReadout == shown &&
            previousFailure == sendFailed)
            return;
        const int active = isKnob(changing) ? int(knobIndex(changing)) : noEdit;
        if (!invalidateFace(v, active))
            return;
        const int footer = facePixels(), menuY = menuTop();
        if (rebuild)
            damage.add(0, 0, rect.getWidth(), rect.getHeight());
        else if (options)
            invalidateMenu(v, suspended);

        if (shown != previousReadout || (isKnob(shown) && previous[shown] != v[shown]))
            dirty(0, footer, rect.getWidth(), menuY - footer);
        if (!damage.empty()) {
            auto* c = cairo_create(surface);
            damage.clip(c);
            if (rebuild || fit() != 1.)
                box(c, 0, 0, rect.getWidth(), rect.getHeight(), 0x11161a);
            cairo_translate(c, inset(), 0);
            cairo_scale(c, fit(), fit());
            double left, y, right, bottom;
            cairo_clip_extents(c, &left, &y, &right, &bottom);
            if (y < footer) {
                cairo_save(c);
                cairo_rectangle(c, 0, 0, rect.getWidth(), footer);
                cairo_clip(c);
                drawFace(c, v, active);
                cairo_restore(c);
            }
            if (y < menuY && bottom > footer) {
                cairo_save(c);
                cairo_translate(c, 0, footer);
                cairo_scale(c, scale(), double(menuY - footer) / footerHeight);
                box(c, 0, 0, layout.w, footerHeight, 0x11161a);
                cairo_select_font_face(c, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
                button(c, layout.options(), options ? "Options  ▴" : "Options  ▾", options);
                readout(c, shown, v);
                cairo_restore(c);
            }
            if (options && bottom > menuY) {
                cairo_translate(c, 0, menuY);
                cairo_scale(c, scale(), double(menuPixels()) / layout.height());
                menu(c, layout, v, changing, art, hasPanel(), page, scale(), suspended, sendFailed);
            }
            cairo_destroy(c);
            cairo_surface_flush(surface);
            damage.present(x, pixmap, window, gc);
        }
        previous = v;
        previousEdit = changing;
        previousReadout = shown;
        previousSuspended = suspended;
        previousFailure = sendFailed;
        rebuild = false;
    }

    void end() {
        if (changing != noEdit) {
            auto id = changing;
            changing = noEdit;
            controller->endEdit(id);
        }
    }

    void update(double value) {
        value = normalized(changing, value);
        if (controller->getParamNormalized(changing) == value)
            return;
        if (controller->setParamNormalized(changing, value) == kResultOk)
            controller->performEdit(changing, value);
    }

    static std::array<double, knobCount> knobValues(const Values& v) {
        std::array<double, knobCount> values{};
        for (size_t i = 0; i < knobCount; ++i)
            values[i] = v[knobId(i)];
        return values;
    }

    int hit(int xPixel, int yPixel, float& step) {
        horizontalSpan = 0.;
        xPixel = int(std::floor((xPixel - inset()) / fit()));
        yPixel = int(std::floor(yPixel / fit()));
        if (xPixel < 0 || xPixel >= rect.getWidth() || yPixel < 0)
            return noEdit;
        const int px = int(xPixel / scale());
        if (yPixel >= menuTop()) {
            if (!options || yPixel >= menuTop() + menuPixels())
                return noEdit;
            return layout.menuHit(px, (yPixel - menuTop()) * layout.height() / menuPixels(), hasPanel());
        }
        if (yPixel >= facePixels()) {
            const int py = (yPixel - facePixels()) * footerHeight / (menuTop() - facePixels());
            return layout.options().contains(px, py) ? optionsButton : noEdit;
        }
#ifdef OA_CLASSIC_PANEL
        const auto v = readValues();
        if (art) {
            const auto fit = panelFit();
            if constexpr (ratioBank) {
                const int y = int(std::floor(double(yPixel - fit.h) * ratioHeight / (facePixels() - fit.h)));
                if (const int i = ratioHit(px, y); i != noEdit) {
                    step = float(i) / lastRatio;
                    return knobId(4);
                }
            }
            if (!fit.contains(xPixel, yPixel))
                return noEdit;
            const auto values = panelValues(v);
            const float panelX = float(xPixel - fit.left) * panelWidth / fit.w;
            const float panelY = float(yPixel) * panelHeight / fit.h;
            const auto index = oa_classic_hit_values(face.get(), panelX, panelY, values.data(), values.size(), &step);
            horizontalSpan = oa_classic_horizontal_span(face.get(), panelX, panelY) * fit.w / (scale() * panelWidth);
            if (index == -2)
                return bypass;
            if (index < 0 || size_t(index) >= knobCount)
                return noEdit;
            if (step < 0 && maxima[index] == 1)
                step = v[knobId(index)] < 0.5 ? 1.f : 0.f;
            return int(knobId(index));
        }
        auto index = classicface::hit(int((xPixel - compactLeft()) / compactScale()),
                                      int((yPixel - compactTop()) / compactScale()), knobValues(v).data(), step, page);
#elif defined(OA_CLASSIC)
        auto index = classicface::hit(px, yPixel * faceHeight / facePixels(), knobValues(readValues()).data(), step, page);
#else
        auto index = oa_legacy_hit(face.get(), px, yPixel * faceHeight / facePixels(), &step);
        if (index == -2)
            return bypass;
#endif
        return index < 0 || size_t(index) >= knobCount ? noEdit : int(knobId(index));
    }

    void press(const xcb_button_press_event_t& e) {
        if (e.detail != 1 && e.detail != 4 && e.detail != 5)
            return;
        // A momentum packet must not end a held drag or its automation.
        if (e.detail != 1 && (e.state & XCB_BUTTON_MASK_1))
            return;
        // A host can hide its parent without detaching this view, losing
        // the matching release. Never carry the old gesture into a new one.
        end();
        bool wheel = e.detail != 1;
        float step = -1;
        int id = hit(e.event_x, e.event_y, step);
        if (id == noEdit || (wheel && !wheelTarget(id, step)))
            return;
        if (id == optionsButton) {
            hover = noEdit;
            options = !options;
            rebuild = true;
            // If a taller window would push the drawer below the display,
            // keep the current host rectangle. fit() scales the entire editor
            // and its hit regions together, just as on a refused resize.
            if (!options || rect.getWidth() <= std::lround(maxZoom * layout.w))
                setContentScaleFactor(float(scale()));
            return;
        }
        if (id == dspButton) {
            sendFailed = !setDspSuspended(controller, !dspSuspended(controller));
            return;
        }
        if (id == zoomButton) {
            zoom(e.state & XCB_MOD_MASK_SHIFT);
            return;
        }
#ifdef OA_CLASSIC
        if (id == pageButton) {
            const bool backwards = e.state & XCB_MOD_MASK_SHIFT;
            constexpr auto pages = classicface::pages;
            page = art ? (backwards ? pages - 1 : 0)
                       : (page + (backwards ? pages - 1 : 1)) % pages;
            art = false;
            rebuild = true;
            return;
        }
#endif
        if (id == originalButton || id == openApolloButton) {
            const bool enable = id == originalButton;
            if (enable == art)
                return;
#ifdef OA_CLASSIC
            art = enable;
#else
            art = oa_legacy_artwork(face.get(), enable) != 0;
            missing = enable && !art;
#endif
            hover = noEdit;
            rebuild = true;
            return;
        }
        hover = isKnob(id) ? id : noEdit;
        // The LN host may supply an intermediate automation value. Start a
        // gesture from the same cell the panel displays and the DSP uses.
        const double current = normalized(id, controller->getParamNormalized(id));
        // Native OFF and GR buttons select explicit states. Generic power
        // switches and the menu button toggle the same VST3 bypass parameter.
        if (id == bypass && step == current)
            return;
        // Notification only. Some hosts don't implement gesture bracketing.
        controller->beginEdit(id);
        changing = id;
        lastX = e.event_x;
        lastY = e.event_y;
        dragValue = current;
        if (id == bypass)
            update(step >= 0 ? step : 1. - current);
        else if (!wheel && (e.state & XCB_MOD_MASK_CONTROL))
            update(defaults[id]);
        else if (wheel) {
            const double amount = (e.state & XCB_MOD_MASK_SHIFT) ? .002 : .02;
            const int direction = e.detail == 4 ? 1 : -1;
#ifdef OA_CLASSIC
            if (id >= int(drive) && knobs[knobIndex(id)].steps[0]) {
                const int last = maxima[knobIndex(id)];
                const int index = int(std::lround(current * last));
                update(double(classicface::wheelChoice(last + 1, index, direction, art)) / last);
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
        if (changing == noEdit) {
            float step = -1;
            const int id = hit(e.event_x, e.event_y, step);
            hover = isKnob(id) ? id : noEdit;
            return;
        }
        double dx = (e.event_x - lastX) / (scale() * fit());
        double dy = (lastY - e.event_y) * double(faceHeight) / (facePixels() * fit());
        lastX = e.event_x;
        lastY = e.event_y;
        // Match rack's linear knob gesture and plugin-ui's 200 point span.
        double delta = changing < int(drive) ? dx / faderWidth :
                       horizontalSpan > 0. ? dx / horizontalSpan : (dy + .25 * dx) / 200.;
        if (e.state & XCB_MOD_MASK_SHIFT)
            delta *= .1;
        dragValue = std::clamp(dragValue + delta, 0., 1.);
        update(dragValue);
    }

    bool allocatePixmap(int w, int h) {
        const auto next = xcb_generate_id(x);
        auto request = xcb_create_pixmap_checked(x, depth, next, window, w, h);
        if (auto* error = xcb_request_check(x, request)) {
            std::free(error);
            return false;
        }
        if (surface) {
            cairo_xcb_surface_set_drawable(surface, next, w, h);
            xcb_free_pixmap(x, pixmap);
        }
        pixmap = next;
        return true;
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
        window = pixmap = gc = 0;
        hover = noEdit;
    }

public:
    explicit View(EditController* c) : EditorView(c) {
#ifdef OA_CLASSIC_PANEL
        // Hosts query getSize before attachment. Keep this layout until the
        // view dies, including any detach/reattach cycle on the same view.
        face.reset(oa_classic_create(OA_KEY, &panelWidth, &panelHeight));
        if (face) {
            art = true;
            if constexpr (nativeStrip) {
                layout.w = int(panelWidth);
                faceHeight = int(panelHeight);
            } else
                faceHeight = fitPanel(width, panelWidth, panelHeight).h + ratioHeight;
        }
#endif
        rect = ViewRect(0, 0, layout.w, height());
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
        ViewRect wanted(0, 0, int(std::lround(layout.w * factor)), int(std::lround(height() * factor)));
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
        // A host can confirm a resize after the user toggled Options again.
        // Accept either design. fit() handles a drawer in the short viewport.
        // Both dimensions round independently at fractional host scales.
        auto matches = [&](int designHeight) {
            const auto aspect = double(designHeight) / layout.w;
            return std::abs(h - w * aspect) <= (1. + aspect) / 2;
        };
        const int closed = faceHeight + footerHeight;
        if (w < (layout.w + 1) / 2 || w > layout.w * 3 || (!matches(closed) && !matches(closed + layout.height())))
            return kInvalidArgument;
        if (w != rect.getWidth() || h != rect.getHeight()) {
            end();
            if (surface) {
                if (!allocatePixmap(w, h))
                    return kResultFalse;
                const uint32_t dimensions[] = {uint32_t(w), uint32_t(h)};
                xcb_configure_window(x, window, XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, dimensions);
                xcb_flush(x);
            }
            rebuild = true;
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
                        depth = d.data->depth;
                        maxZoom = std::min(.95 * s.data->width_in_pixels / layout.w,
                                           .8 * s.data->height_in_pixels / (faceHeight + footerHeight + layout.height()));
                    }
        std::free(attrs);
        if (!visual)
            return failed();
#ifndef OA_CLASSIC
        // A host can detach and reattach this same view. Keep the user's
        // appearance choice for its lifetime, just like catalog panels.
        if (!face) {
            face.reset(oa_legacy_create());
            if (!face)
                return failed();
            art = oa_legacy_artwork(face.get(), 1) != 0;
            missing = !art;
        }
#endif
        window = xcb_generate_id(x);
        const uint32_t mask = XCB_EVENT_MASK_EXPOSURE | XCB_EVENT_MASK_BUTTON_PRESS |
                              XCB_EVENT_MASK_BUTTON_RELEASE | XCB_EVENT_MASK_POINTER_MOTION | XCB_EVENT_MASK_LEAVE_WINDOW |
                              XCB_EVENT_MASK_STRUCTURE_NOTIFY | XCB_EVENT_MASK_VISIBILITY_CHANGE;
        auto create = xcb_create_window_checked(x, XCB_COPY_FROM_PARENT, window, parentId,
            0, 0, rect.getWidth(), rect.getHeight(), 0, XCB_WINDOW_CLASS_INPUT_OUTPUT, visual->visual_id,
            XCB_CW_EVENT_MASK, &mask);
        if (auto* error = xcb_request_check(x, create)) {
            std::free(error);
            return failed();
        }
        if (!allocatePixmap(rect.getWidth(), rect.getHeight()))
            return failed();
        gc = xcb_generate_id(x);
        const uint32_t exposures = 0;
        xcb_create_gc(x, gc, window, XCB_GC_GRAPHICS_EXPOSURES, &exposures);
        surface = cairo_xcb_surface_create(x, pixmap, visual, rect.getWidth(), rect.getHeight());
        if (cairo_surface_status(surface) != CAIRO_STATUS_SUCCESS ||
            loop->registerTimer(this, 24) != kResultOk)
            return failed();
        ticking = true;
        xcb_map_window(x, window);
        rebuild = true;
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
            case XCB_EXPOSE: {
                const auto* area = reinterpret_cast<xcb_expose_event_t*>(e);
                damage.add(area->x, area->y, area->width, area->height);
                break;
            }
            case XCB_LEAVE_NOTIFY: hover = noEdit; break;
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
