// SPDX-License-Identifier: GPL-2.0-only
#include "control_port.h"
#include "parameters.h"
#ifdef OA_EDITOR
#include "classic_face.h"
#endif
#include "base/source/fstreamer.h"
#include "pluginterfaces/gui/iplugview.h"
#include "pluginterfaces/gui/iplugviewcontentscalesupport.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "public.sdk/source/common/memorystream.h"
#include "public.sdk/source/vst/hosting/module.h"
#include "public.sdk/source/vst/hosting/parameterchanges.h"
#include "public.sdk/source/vst/hosting/processdata.h"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits.h>
#include <poll.h>
#include <string>
#include <string_view>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <thread>
#include <unistd.h>

using namespace Steinberg;
using namespace Steinberg::Vst;
using namespace oa;

static void check(bool ok, int line = __builtin_LINE()) {
    if (!ok) {
        std::fprintf(stderr, OA_KEY " classic.cpp:%d failed\n", line);
        std::abort();
    }
}

#ifdef OA_EDITOR
static void checkPrecisionFace() {
    namespace face = oa::classicface;
    constexpr bool strip = classCode == 129 || classCode == 133;
    constexpr bool room = classCode == 132 || classCode == 136;
    check(face::pages == (strip ? 2 : 1));
    check(std::string_view(face::bankName(0)) == (strip ? "EQ   1 / 2" : room ? "REVERB" : "DELAY"));
    if (strip)
        check(std::string_view(face::bankName(1)) == "DYNAMICS   2 / 2");
    for (size_t page = 0; page < face::pages; ++page) {
        double values[knobCount]{};
        for (size_t i = 0; i < knobCount; ++i)
            values[i] = double(initialPositions[i]) / maxima[i];
        // Unpopulated columns on the dynamics page have no hit target.
        float step;
        check(face::hit(800, 10, values, step, page) == -1);
        if (page)
            check(face::hit(int(face::center(3)), face::axis, values, step, page) == -1);
        for (double scale : {.5, 1., 1.5}) {
            auto surface = [=] { return cairo_image_surface_create(CAIRO_FORMAT_ARGB32,
                                             int(820 * scale), int(280 * scale)); };
            auto* partial = surface();
            auto* full = surface();
            const auto i = page * face::columns;
            auto draw = [&](cairo_surface_t* target, bool clipped) {
                auto* c = cairo_create(target);
                cairo_scale(c, scale, scale);
                if (clipped) {
                    cairo_rectangle(c, 20, 56, std::ceil(face::pitch * scale) / scale, 212);
                    cairo_clip(c);
                }
                face::draw(c, values, -1, page);
                check(cairo_status(c) == CAIRO_STATUS_SUCCESS);
                cairo_destroy(c);
                cairo_surface_flush(target);
            };
            values[i] = double(initialPositions[i]) / maxima[i];
            draw(partial, false);
            const auto bytes = cairo_image_surface_get_stride(full) * cairo_image_surface_get_height(full);
            const auto* a = cairo_image_surface_get_data(partial);
            const auto* b = cairo_image_surface_get_data(full);
            values[i] = 0.;
            draw(full, false);
            check(std::memcmp(a, b, bytes) != 0);
            draw(partial, true);
            check(std::memcmp(a, b, bytes) == 0);
            cairo_surface_destroy(partial);
            cairo_surface_destroy(full);
        }
    }
}

static void checkFace() {
    namespace face = oa::classicface;
    double values[knobCount]{};
    if constexpr (stripMeter) {
        using Frames = std::array<uint32_t, 4>;
        constexpr uint32_t dynamics = 27 + (9 << 5);
        constexpr uint32_t outputAndLamp = (18 << 10) + (1 << 15);
        constexpr uint32_t packet = 1 + dynamics + (face::legacyStrip ? 0 : outputAndLamp);
        check(face::meterFrames(packet) == Frames{27, 9, face::legacyStrip ? 0u : 18u, !face::legacyStrip});
        check(face::meterFrames(1 + dynamics + outputAndLamp) ==
              (face::legacyStrip ? Frames{} : Frames{27, 9, 18, 1}));
        for (auto invalid : {0u, noNeedle, 1u + 28, 1u + (28 << 5), 1u + (28 << 10), needleScale + 1})
            check(face::meterFrames(invalid) == Frames{});

        // A meter-only repaint must clear precisely the lit parts of the header.
        auto* full = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, 820, 280);
        auto* partial = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, 820, 280);
        auto draw = [&](cairo_surface_t* target, uint32_t reading, bool clipped) {
            auto* c = cairo_create(target);
            if (clipped) {
                cairo_rectangle(c, face::meterLeft, face::meterTop,
                                face::meterRight - face::meterLeft, face::meterBottom - face::meterTop);
                cairo_clip(c);
            }
            face::draw(c, values, -1, 0, reading);
            check(cairo_status(c) == CAIRO_STATUS_SUCCESS);
            cairo_destroy(c);
            cairo_surface_flush(target);
        };
        draw(full, 0, false);
        draw(partial, packet, false);
        const auto bytes = cairo_image_surface_get_stride(full) * cairo_image_surface_get_height(full);
        const auto* a = cairo_image_surface_get_data(full);
        const auto* b = cairo_image_surface_get_data(partial);
        check(std::memcmp(a, b, bytes) != 0);
        draw(partial, 0, true);
        check(std::memcmp(a, b, bytes) == 0);
        cairo_surface_destroy(partial);
        cairo_surface_destroy(full);
    }
    for (size_t i = 0; i < knobCount; ++i) {
        auto click = [&](int y) {
            float step = -1;
            check(face::hit(int(face::center(i)), y, values, step, i / face::columns) == int(i));
            return step;
        };
        if (!knobs[i].steps[0]) {
            check(click(face::axis) == -1);
            continue;
        }
        const int count = int(maxima[i]) + 1;
        for (int j = 0; j < count; ++j) {
            check(face::wheelChoice(count, j, 1, true) == std::min(j + 1, count - 1));
            check(face::wheelChoice(count, j, -1, true) == std::max(j - 1, 0));
            if (count > 5) {
                check(face::wheelChoice(count, j, 1, false) == (j + count - 1) % count);
                check(face::wheelChoice(count, j, -1, false) == (j + 1) % count);
                values[i] = double(j) / maxima[i];
                check(click(face::rowY(3, 0)) == float((j + count - 1) % count) / maxima[i]);
                check(click(face::rowY(3, 1)) == float(j) / maxima[i]);
                check(click(face::rowY(3, 2)) == float((j + 1) % count) / maxima[i]);
            } else {
                check(click(face::rowY(count, j)) == float(j) / maxima[i]);
                check(face::choice(count, j, -1) == std::max(j - 1, 0));
                check(face::choice(count, j, 1) == std::min(j + 1, count - 1));
            }
        }
    }
}
#endif

static unsigned spacing(unsigned i) {
    return strides[i];
}

int main(int argc, char** argv) {
    check(argc == 4);
    check(!access((std::string(argv[1]) + "/Contents/Resources/VST3-SDK-LICENSE.txt").c_str(), R_OK));
    std::string error;
    auto module = VST3::Hosting::Module::create(argv[1], error);
    check(bool(module));
    const auto& factory = module->getFactory();
    const VST3::UID effect(0x7DF193AA, 0xD8694D4B, 0x80DFBC46, 0x27175500 | classCode);
    const VST3::UID controllerClass(0xAB3D4CAE, 0x6E834738, 0xB71C04A0, 0xB0F42200 | classCode);
    constexpr bool paired = classCode == 12 || (classCode >= 42 && classCode <= 64) ||
                            classCode == 128 || (classCode >= 133 && classCode <= 136);
    constexpr std::string_view key{OA_KEY};
    constexpr bool precision = classCode >= 129 && classCode <= 136;
    constexpr bool stereo = paired || key == "bx20st";
    static_assert(compiledTitle.stereoInsert() == paired);
    static_assert(compiledTitle.stereo == stereo);
    constexpr bool legacy = key == "neve88legacy" || classCode == 52;
    constexpr bool neve = key == "neve88" || classCode == 53;
    {
        const auto info = factory.classInfos();
        const auto found = std::find_if(info.begin(), info.end(),
                                        [&](const auto& entry) { return entry.ID() == effect; });
        check(found != info.end());
        check(found->name() == OA_NAME);
        check(found->subCategoriesString() == effectCategory);
        if (std::string_view(OA_KEY) == "ampeg" || std::string_view(OA_KEY) == "ampegst") {
            check(found->name() == (stereo ? "Open Apollo Ampeg SVTVR Classic Stereo" : "Open Apollo Ampeg SVTVR Classic"));
            check(found->subCategoriesString() == (stereo ? "Fx|Distortion|Stereo" : "Fx|Distortion|Mono"));
            check(knobCount == 10 && compiledTitle.wireCount() == 10);
            check(std::u16string_view(knobs[knobCount - 1].label) == u"Amp Bypass");
            check(strides == Positions{500, 500, 1, 1, 1, 1, 500, 1000, 1000, 1});
            check(initialPositions == Positions{5000, 9500, 0, 0, 0, 1, 5000, 5000, 5000, 0});
        }
        if (precision) {
            if (key == "pchannel" || key == "pchannelst") {
                check(knobCount == 8 && compiledTitle.wireCount() == 8);
                check(strides == Positions{1024, 1024, 1024, 1024, 1024, 1024, 1024, 1024});
                check(initialPositions == Positions{16384, 16384, 16384, 16384, 16384, 16384, 0, 16384});
            } else {
                check(knobCount == 4 && compiledTitle.wireCount() == 5);
                check(strides == Positions{8192, 8192, 2048, 2048});
                const bool room = key == "preflect" || key == "preflectst";
                const bool longer = key == "pdelayl" || key == "pdelaylst";
                check(initialPositions == Positions{room ? 30310u : longer ? 26461u : 22713u,
                                                    16384, room ? 17858u : 6704u, 26465});
                check(quantize(0, 32768) == (room ? 30310u : 32768u));
                check(std::u16string_view(knobs[0].label) == u"DSP Mix (5 positions)");
            }
        }
        // Independently pin the browser name and category, including all
        // paired processors. Session identity uses the numeric class code.
        struct Listing {
            unsigned code;
            const char* name;
            const char* category;
        };
        constexpr Listing expected[] = {
            {10, "Pultec EQP-1A Legacy", "EQ"},
            {11, "AKG BX 20", "Reverb"},
            {12, "Pultec EQP-1A Legacy", "EQ"},
            {15, "Neve 88RS Legacy", "EQ"},
            {16, "Neve 88RS", "EQ"},
            {42, "Teletronix LA-2A Gray", "Dynamics"},
            {43, "Teletronix LA-2A Silver", "Dynamics"},
            {44, "Teletronix LA-2", "Dynamics"},
            {45, "Teletronix LA-2A Legacy", "Dynamics"},
            {46, "1176SE Legacy", "Dynamics"},
            {47, "1176 Rev A", "Dynamics"},
            {48, "1176AE", "Dynamics"},
            {49, "1176LN Legacy", "Dynamics"},
            {50, "Oxford Inflator", "Dynamics"},
            {51, "Oxford Envolution", "Dynamics"},
            {52, "Neve 88RS Legacy", "EQ"},
            {53, "Neve 88RS", "EQ"},
            {54, "Maag EQ4", "EQ"},
            {55, "Pultec-Pro Legacy", "EQ"},
            {56, "Helios Type 69 Legacy", "EQ"},
            {57, "RealVerb-Pro", "Reverb"},
            {58, "CS-1", "Delay"},
            {59, "Raw", "Distortion"},
            {60, "bx_subsynth", "Filter"},
            {61, "610-B", "EQ"},
            {62, "Moog Multimode Filter", "Filter"},
            {63, "Moog Multimode Filter SE", "Filter"},
            {64, "Moog Multimode Filter XL", "Filter"},
            {128, "Ampeg SVTVR Classic", "Distortion"},
            {129, "Precision Channel Strip", "EQ"},
            {130, "Precision Delay Mod", "Delay"},
            {131, "Precision Delay Mod L", "Delay"},
            {132, "Precision Reflection Engine", "Reverb"},
            {133, "Precision Channel Strip", "EQ"},
            {134, "Precision Delay Mod", "Delay"},
            {135, "Precision Delay Mod L", "Delay"},
            {136, "Precision Reflection Engine", "Reverb"},
        };
        auto listing = std::find_if(std::begin(expected), std::end(expected),
                                    [](const Listing& item) { return item.code == classCode; });
        if (stereo || precision || std::string_view(OA_KEY) == "eqp" || legacy || neve) {
            check(listing != std::end(expected));
            check(found->name() == std::string("Open Apollo ") + listing->name + (stereo ? " Stereo" : ""));
            check(found->subCategoriesString() == std::string("Fx|") + listing->category +
                                                (stereo ? "|Stereo" : "|Mono"));
        }
    }
    auto component = factory.createInstance<IComponent>(effect);
    check(component && component->initialize(nullptr) == kResultOk);
    TUID cid;
    check(component->getControllerClassId(cid) == kResultOk);
    check(VST3::UID(cid) == controllerClass);
    auto controller = factory.createInstance<IEditController>(cid);
    check(controller && controller->initialize(nullptr) == kResultOk);
#ifdef OA_EDITOR
    {
        checkFace();
        if (precision)
            checkPrecisionFace();
        auto view = owned(controller->createView(ViewType::kEditor));
        check(view && view->isPlatformTypeSupported(kPlatformTypeX11EmbedWindowID) == kResultTrue);
        ViewRect size;
        check(view->getSize(&size) == kResultOk);
        const auto width = size.getWidth(), height = size.getHeight();
        constexpr int footer = 24;
        const int face = height - footer;
        // A missing installation always selects the complete built-in bank.
        // All styles share the disclosure row. FETs need the combined ratios row.
        struct Plate { std::string_view key; int height; };
        constexpr Plate plates[] = {
            {"gray", 227}, {"silver", 227}, {"la2", 227}, {"la2a", 227},
            {"ln", 148 + 44}, {"1176se", 148 + 44}, {"reva", 151 + 44}, {"ae", 151 + 44},
            {"eqp", 228}, {"maag", 205}, {"helios", 166}, {"pultecpro", 392},
            {"raw", 694}, {"ampeg", 400}, {"ua610b", 700}, {"moog", 308},
            {"moogse", 308}, {"subsynth", 663}, {"cs1", 246}, {"moogxl", 452},
            {"inflator", 679}, {"envolution", 612}, {"realverb", 700},
        };
        const bool builtin = width == 820 && face == 280;
        int original = legacy ? 545 : neve ? 700 : 0;
        for (const auto& plate : plates)
            if (key == plate.key || key == std::string(plate.key) + "st")
                original = plate.height;
        const int panelWidth = legacy ? 450 : neve ? 451 : 820;
        check(builtin || (original && width == panelWidth && face == original));
        // Default CI works with any subset of local imports. A controlled
        // run must fail if even one requested adapter silently falls back.
        if (const char* style = std::getenv("OA_TEST_APPEARANCE")) {
            const std::string_view expected(style);
            check(expected == "original" || expected == "open-apollo");
            check(builtin == (!original || expected == "open-apollo"));
        }
        FUnknownPtr<IPlugViewContentScaleSupport> scale(view);
        check(bool(scale));
        for (const float factor : {.5f, 1.25f, 1.37f, 2.f, 3.f, 1.f}) {
            check(scale->setContentScaleFactor(factor) == kResultTrue);
            check(view->getSize(&size) == kResultOk && size.getWidth() == std::lround(float(width) * factor) &&
                  size.getHeight() == std::lround(float(height) * factor));
            // Late callback for an expanded drawer after it was closed.
            // Accept both design heights, never an arbitrary aspect ratio.
            const auto drawer = width < 820 ? 156 : 78;
            ViewRect expanded(0, 0, size.getWidth(), int32(std::lround(float(height + drawer) * factor)));
            check(view->onSize(&expanded) == kResultOk);
            ViewRect actual;
            check(view->getSize(&actual) == kResultOk && actual.getHeight() == expanded.getHeight());
            ViewRect invalid(0, 0, size.getWidth(), size.getHeight() + 8);
            check(view->onSize(&invalid) == kInvalidArgument);
            check(view->getSize(&actual) == kResultOk && actual.getHeight() == expanded.getHeight());
            check(view->onSize(&size) == kResultOk);
        }
    }
#else
    check(!controller->createView(ViewType::kEditor));
#endif
    constexpr int32 originalCount = knobCount + 6;
    check(controller->getParameterCount() == originalCount + 2 + stripMeter);
    for (int32 i = 0; i < controller->getParameterCount(); ++i) {
        ParameterInfo info{};
        check(controller->getParameterInfo(i, info) == kResultOk);
        if (i >= originalCount) {
            const ParamID reports[] = {pathId, limitId, reduction};
            check(info.id == reports[i - originalCount]);
            check((info.flags & ParameterInfo::kIsReadOnly) && !(info.flags & ParameterInfo::kCanAutomate));
            continue;
        }
        check(info.id == (i == originalCount - 1 ? 11u : uint32(i < 10 ? i : i + 2)));
        if (info.id < 5 || info.id == 11)
            continue;
        const auto k = knobIndex(info.id);
        check((info.flags & ParameterInfo::kCanAutomate) != 0);
        check(std::u16string_view(info.title) == knobs[k].label);
        check(info.stepCount == (knobs[k].steps[0] ? int32(maxima[k]) : 0));
        check(info.defaultNormalizedValue == double(initialPositions[k]) / maxima[k]);
        check(controller->getParamNormalized(info.id) == info.defaultNormalizedValue);
        if (!info.stepCount) {
            check(controller->setParamNormalized(info.id, 701. / double(maxima[k])) == kResultOk);
            const auto stride = spacing(k);
            const double snapped = quantize(k, 701) / double(maxima[k]);
            if (spacing(k) > 64) {
                const auto ascii = " (" + std::to_string(1 + maxima[k] / stride) + " positions)";
                const std::u16string suffix(ascii.begin(), ascii.end());
                check(std::u16string_view(info.title).find(suffix) != std::u16string_view::npos);
            }
            check(controller->getParamNormalized(info.id) == snapped);
            check(controller->normalizedParamToPlain(info.id, 701. / double(maxima[k])) ==
                  ((legacy || neve) && k < 4 ? 200 * snapped - 100 : 100 * snapped));
            check(controller->setParamNormalized(info.id, info.defaultNormalizedValue) == kResultOk);
        }
        for (int j = 0; info.stepCount && j <= info.stepCount; ++j) {
            String128 label{};
            check(controller->getParamStringByValue(info.id, double(j) / info.stepCount, label) == kResultOk);
            check(std::u16string(label) == knobs[k].steps[j]);
            // Host automation can land between choices. Verify the value fed
            // to both the face and the wheel uses the controller's VST bin.
            const double offGrid = (j + .95) / (info.stepCount + 1);
            check(controller->setParamNormalized(info.id, offGrid) == kResultOk);
            const double snapped = controller->getParamNormalized(info.id);
            check(snapped == double(j) / info.stepCount);
#ifdef OA_EDITOR
            namespace face = oa::classicface;
            double values[knobCount]{};
            values[k] = snapped;
            const int count = info.stepCount + 1;
            const int row = count > 5 ? face::rowY(3, 1) : face::rowY(count, j);
            float selected = -1;
            check(face::hit(int(face::center(k)), row, values, selected, k / face::columns) == int(k));
            check(selected == float(snapped));
#endif
        }
        if (info.stepCount)
            check(controller->setParamNormalized(info.id, info.defaultNormalizedValue) == kResultOk);
    }

    // Check both sides of every continuous boundary and the exceptional
    // factory cells independently of the processor's normalized conversion.
    for (unsigned i = 0; i < knobCount; ++i) {
        if (knobs[i].steps[0])
            continue;
        const unsigned step = spacing(i);
        for (unsigned raw = 0; raw <= maxima[i]; ++raw) {
            unsigned bin = raw / step + (2 * (raw % step) >= step);
            unsigned expected = bin * step;
            if (initialPositions[i] + step / 2 >= expected && initialPositions[i] < expected + (step + 1) / 2)
                expected = initialPositions[i];
            check(quantize(i, raw) == expected);
            const auto param = knobId(i);
            const auto snapped = double(expected) / maxima[i];
            const double plain = (legacy || neve) && i < 4 ? 200. * raw / maxima[i] - 100. : 100. * raw / maxima[i];
            check(controller->plainParamToNormalized(param, plain) == snapped);
            if (raw % step == 0 || raw % step == step / 2) {
                String128 text{}, intended{};
                ParamValue parsed = -1.;
                check(controller->getParamStringByValue(param, double(raw) / maxima[i], text) == kResultOk);
                check(controller->getParamStringByValue(param, snapped, intended) == kResultOk);
                check(std::u16string_view(text) == std::u16string_view(intended));
                check(controller->getParamValueByString(param, text, parsed) == kResultOk);
                check(parsed == snapped); // Including exact, nonuniform factory cells.
            }
        }
    }

    MemoryStream initial;
    check(component->getState(&initial) == kResultOk);
    check(initial.getSize() == 4 + 8 * (4 + knobCount));
    FUnknownPtr<IAudioProcessor> processor(component);
    check(processor && processor->getLatencySamples() == delay);
    constexpr bool tail = reverb || key == "cs1" || key == "cs1st" ||
                          key == "realverb" || key == "realverbst" ||
                          key == "pdelay" || key == "pdelayst" || key == "pdelayl" ||
                          key == "pdelaylst" || key == "preflect" || key == "preflectst";
    check(processor->getTailSamples() == (tail ? kInfiniteTail : delay));
    SpeakerArrangement layout = stereo ? SpeakerArr::kStereo : SpeakerArr::kMono;
    SpeakerArrangement wrongLayout = stereo ? SpeakerArr::kMono : SpeakerArr::kStereo;
    check(processor->setBusArrangements(&layout, 1, &layout, 1) == kResultTrue);
    check(processor->setBusArrangements(&wrongLayout, 1, &layout, 1) == kResultFalse);
    check(processor->setBusArrangements(&layout, 1, &wrongLayout, 1) == kResultFalse);
    ProcessSetup setup{kRealtime, kSample32, quantum, rate};
    check(processor->setupProcessing(setup) == kResultOk);
    HostProcessData data;
    check(data.prepare(*component, quantum, kSample32));
    data.numSamples = quantum;
    data.processMode = kRealtime;
    check(data.inputs[0].numChannels == (stereo ? 2 : 1));
    check(data.outputs[0].numChannels == (stereo ? 2 : 1));
    std::fill_n(data.inputs[0].channelBuffers32[0], quantum, .5f);
    if (stereo)
        std::fill_n(data.inputs[0].channelBuffers32[1], quantum, -.25f);
    ParameterChanges reports;
    data.outputParameterChanges = &reports;
    auto process = [&](IParameterChanges* edits = nullptr) {
        reports.clearQueue();
        data.inputParameterChanges = edits;
        check(processor->process(data) == kResultOk);
        for (int i = 0; i < reports.getParameterCount(); ++i)
            check(stripMeter || reports.getParameterData(i)->getParameterId() != reduction);
    };

    // Isolate both ends, including from the real desktop locator and the LN.
    char name[32];
    std::snprintf(name, sizeof(name), "test-%024x", unsigned(getpid()));
    check(!setenv(OA_ENV "_SESSION", name, 1));
    check(!unsetenv(OA_ENV "_PEER_UID"));
    check(!setenv("OPEN_APOLLO_1176_PEER_UID", "invalid", 1));
    int listener = listenForProcessor();
    sockaddr_un address{};
    socklen_t size = sizeof(address);
    check(listener >= 0 && !getsockname(listener, reinterpret_cast<sockaddr*>(&address), &size));
    check(std::string(address.sun_path + 1) == "oa." OA_KEY ".1." + std::to_string(getuid()) + "." + name);
    // A different VST3 must reject this preset and never reach our owner
    // even if both use the same test session and peer UID.
    {
        auto other = VST3::Hosting::Module::create(argv[2], error);
        check(bool(other));
        const auto& peer = other->getFactory();
        check(!peer.createInstance<IComponent>(effect));
        auto wrong = peer.createInstance<IComponent>(peer.classInfos().front().ID());
        check(wrong && wrong->initialize(nullptr) == kResultOk);
        MemoryStream view(initial.getData(), initial.getSize());
        check(wrong->setState(&view) == kResultFalse);
        FUnknownPtr<IAudioProcessor> audio(wrong);
        check(audio && audio->setupProcessing(setup) == kResultOk);
        const auto prefix = std::string("OPEN_APOLLO_") + argv[3];
        check(!setenv((prefix + "_SESSION").c_str(), name, 1));
        check(!unsetenv((prefix + "_PEER_UID").c_str()));
        check(wrong->setActive(true) == kResultOk);
        pollfd fd{listener, POLLIN, 0};
        check(!poll(&fd, 1, 0));
        check(wrong->setActive(false) == kResultOk);
        check(wrong->terminate() == kResultOk);
    }
    if (stereo) {
        // A fixed mono owner must never serve the stereo processor, even
        // with a matching key, shared memory size and class code.
        Connection fixed, client;
        std::thread accept([&] {
            pollfd fd{listener, POLLIN, 0};
            check(poll(&fd, 1, 2000) == 1 && fixed.offer(listener));
        });
        check(!client.connect());
        accept.join();
    }
    // Exercise normal DAW discovery, with no environment overrides.
    // The locator intentionally never accepts a root-owned file.
    char runtime[] = "runtime-XXXXXX";
    if (getuid()) {
        char absolute[PATH_MAX];
        check(mkdtemp(runtime) && realpath(runtime, absolute) && !setenv("XDG_RUNTIME_DIR", absolute, 1));
        std::string dir = std::string(runtime) + "/open-apollo";
        check(!mkdir(dir.c_str(), 0700));
        auto* file = std::fopen((dir + "/" OA_KEY ".active").c_str(), "w");
        check(file && !fchmod(fileno(file), 0600));
        check(std::fprintf(file, "%u %s\n", getuid(), name) > 0 && !std::fclose(file));
        check(!unsetenv(OA_ENV "_SESSION"));
    }
    Connection owner;
    std::thread accept([&] {
        pollfd fd{listener, POLLIN, 0};
        check(poll(&fd, 1, 2000) == 1 && owner.offer(listener, stereo ? &compiledTitle : nullptr));
    });
    check(component->setActive(true) == kResultOk);
    accept.join();
    if (getuid()) {
        std::string dir = std::string(runtime) + "/open-apollo";
        check(!unlink((dir + "/" OA_KEY ".active").c_str()) && !rmdir(dir.c_str()) && !rmdir(runtime));
        check(!setenv(OA_ENV "_SESSION", name, 1));
    }
    processor->setProcessing(true);
    if (stereo) {
        check(owner.audio->admission.load() == Admission::waiting);
        auto*& right = data.inputs[0].channelBuffers32[1];
        auto* savedRight = right;
        right = nullptr;
        check(processor->process(data) == kResultFalse && !owner.audio->demand.load());
        right = savedRight;
        for (unsigned i = 0; i <= delay; i += quantum) {
            process();
            const bool dry = paired && i == delay;
            check(data.outputs[0].silenceFlags == (dry ? 0u : 3u));
            for (int side : {0, 1})
                for (unsigned j = 0; j < quantum; ++j)
                    check(data.outputs[0].channelBuffers32[side][j] == (dry ? (side ? -.25f : .5f) : 0.f));
        }
        check(owner.audio->demand.load() && !owner.audio->send.size());
        if (paired) {
            // Offline mode can begin before the first admission. Even a
            // pending insert must not turn a dry preview into a wet print.
            data.processMode = kOffline;
            for (unsigned i = 0; i <= delay; i += quantum) {
                process();
                check(data.outputs[0].silenceFlags == 3u);
            }
            data.processMode = kRealtime;
            check(!owner.audio->send.size());
        }
        owner.audio->admission.store(Admission::ready);
    }
    int pair[2];
    check(!socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair));
    ControlPort control(pair[0]);
    Block block;
    auto sent = [&](Positions expected) {
        check(owner.audio->send.pop(block));
        check(block.controls.positions == expected);
        for (unsigned i = 0; i < quantum; ++i) {
            check(block.audio[i] == .5f);
            check(block.right[i] == (stereo ? -.25f : 0.f));
        }
        auto tick = [&] { return control.tick(owner.audio, 1, block.run, block.controls); };
        check(tick());
        std::array<uint32_t, 4 + compiledTitle.wireCount()> req{};
        check(recv(pair[1], &req, sizeof(req), MSG_DONTWAIT | MSG_TRUNC) == sizeof(req));
        check(req[0] == classCode && req[1] == 1 && req[2] == block.run && req[3] == block.controls.revision);
        check(std::equal(req.begin() + 4, req.end(), expected.begin()));
        uint32_t reply[]{1, block.run, req[3], 1, noNeedle};
        check(send(pair[1], reply, sizeof(reply), MSG_NOSIGNAL) == sizeof(reply));
        check(tick() && owner.audio->controls.confirmed.load() == req[3]);
    };

    // Ardour's end-of-cycle point applies to the next hardware block.
    Positions changed{};
    ParameterChanges edits;
    for (unsigned i = 0; i < knobCount; ++i) {
        int32 index;
        auto* queue = edits.addParameterData(knobId(i), index);
        double requested;
        if (!knobs[i].steps[0]) {
            // A request just below the first nonzero cell must snap up.
            const auto raw = spacing(i) - std::min(3u, spacing(i) / 2);
            changed[i] = quantize(i, raw);
            requested = double(raw) / maxima[i];
        } else {
            // Test a point inside a discrete bin whose value differs from the factory setting.
            changed[i] = maxima[i] == initialPositions[i] ? maxima[i] - 1 : maxima[i];
            requested = (changed[i] + .25) / (maxima[i] + 1);
        }
        check(queue && queue->addPoint(quantum, requested, index) == kResultOk);
    }
    process(&edits);
    sent(initialPositions);
    process();
    sent(changed);
    MemoryStream saved;
    check(component->getState(&saved) == kResultOk);
    auto restore = [&](MemoryStream& state, bool valid) {
        MemoryStream a(state.getData(), state.getSize()), b(state.getData(), state.getSize());
        check((component->setState(&a) == kResultOk) == valid);
        check((controller->setComponentState(&b) == kResultOk) == valid);
    };
    if (key == "bx20st") {
        check(knobCount == 6 && compiledTitle.wireCount() == 6 && knobId(5) == 12);
        check(maxima[5] == 1 && initialPositions[5] == 0 && strides[5] == 1);
        check(std::u16string_view(knobs[5].steps[0]) == u"Center");
        check(std::u16string_view(knobs[5].steps[1]) == u"Wide");
        // Project state before linked pan had only the first five knobs.
        for (auto flag : {0, 0x20000000}) {
            MemoryStream old;
            IBStreamer preset(&old, kLittleEndian);
            check(preset.writeInt32(originalVersion | flag));
            for (auto id : writable) {
                if (id > synchronization)
                    break;
                check(preset.writeDouble(id == ratio ? 1. : defaults[id]));
            }
            restore(old, true);
            check(controller->getParamNormalized(ratio) == 1.);
            check(controller->getParamNormalized(knobId(5)) == 0.);
            MemoryStream upgraded;
            check(component->getState(&upgraded) == kResultOk);
            check(upgraded.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
            IBStreamer reader(&upgraded, kLittleEndian);
            int32 tag = 0;
            check(reader.readInt32(tag) && tag == (version | flag));
            check(upgraded.getSize() == initial.getSize());
        }
    }
    if (legacy || neve) {
        MemoryStream old;
        IBStreamer oldPreset(&old, kLittleEndian);
        check(oldPreset.writeInt32(originalVersion));
        for (auto id : writable) {
            if (id > synchronization)
                break;
            check(oldPreset.writeDouble(id == ratio ? 1. : defaults[id]));
        }
        restore(old, true);
        check(controller->getParamNormalized(ratio) == 1.);
        for (size_t i = 5; i < knobCount; ++i)
            check(controller->getParamNormalized(knobId(i)) == defaults[knobId(i)]);
    }
    restore(initial, true);
    process();
    sent(initialPositions);
    restore(saved, true);
    // Even an otherwise compatible state with a different tag is rejected.
    IBStreamer writer(&initial, kLittleEndian);
    check(initial.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
    check(writer.writeInt32(0x4f410001 | ((classCode == 1 ? 2 : 1) << 8)));
    restore(initial, false);
    MemoryStream truncated(saved.getData(), saved.getSize() - 1);
    restore(truncated, false);
    process();
    sent(changed);
    for (unsigned i = 0; i < knobCount; ++i)
        check(controller->getParamNormalized(knobId(i)) == double(changed[i]) / maxima[i]);
    if (stereo) {
        processor->setProcessing(false);
        processor->setProcessing(true);
        // In-place processing. Alternate silent inputs and return the
        // opposite side to exercise independent silence flags and tails.
        auto** output = data.outputs[0].channelBuffers32;
        auto** input = data.inputs[0].channelBuffers32;
        data.outputs[0].channelBuffers32 = input;
        const unsigned latency = delay / quantum;
        // A retained strip packet must clear during fill and on loss,
        // and be reported as a normalized VST3 value while live.
        constexpr uint32_t packet = 1 + 4 + (12 << 5) + (legacy ? 0 : (21 << 10));
        if (stripMeter) {
            owner.audio->controls.enabled.store(1);
            owner.audio->controls.needle.store(packet);
        }
        auto expectMeter = [&](uint32_t expected) {
            for (int32 i = 0; i < reports.getParameterCount(); ++i) {
                auto* queue = reports.getParameterData(i);
                if (queue->getParameterId() != reduction)
                    continue;
                int32 offset;
                double value;
                check(queue->getPoint(0, offset, value) == kResultOk && offset == 0);
                check(value == double(expected) / needleScale);
                return;
            }
            check(false);
        };
        for (unsigned n = 0; n < latency + 3; ++n) {
            data.inputs[0].silenceFlags = n == 0 ? 1 : n == 1 ? 2 : 3;
            std::fill_n(input[0], quantum, .5f);
            std::fill_n(input[1], quantum, -.25f);
            process();
            if (stripMeter && (n == 0 || n == latency))
                expectMeter(n ? packet : 0);
            check(owner.audio->send.pop(block) && block.index == n);
            check(data.outputs[0].silenceFlags == (n == latency ? (paired ? 0u : 2u) : n == latency + 1 ? 1u : 3u));
            for (unsigned i = 0; i < quantum; ++i) {
                check(block.audio[i] == (n == 1 ? .5f : 0.f));
                check(block.right[i] == (n == 0 ? -.25f : 0.f));
                check(input[0][i] == (n == latency ? -.25f * (i + 1) / quantum : 0.f));
                const float dry = paired && n == latency ? -.25f * (1.f - float(i + 1) / quantum) : 0.f;
                check(input[1][i] == (n == latency + 1 ? .5f : dry));
            }
            std::swap(block.audio, block.right);
            check(owner.audio->reply.push(block));
        }
        data.outputs[0].channelBuffers32 = output;
        data.inputs[0].silenceFlags = 0;
        std::fill_n(input[0], quantum, .5f);
        std::fill_n(input[1], quantum, -.25f);
        // An established full-wet insert cannot silently jump to the
        // untrimmed source after a lost lease. Bypass stays available.
        owner.audio->admission.store(Admission::fault);
        for (unsigned n = 0; n <= latency; ++n) {
            process();
            if (stripMeter && n == 0)
                expectMeter(0);
            check(data.outputs[0].silenceFlags == 3u);
            for (unsigned i = 0; i < quantum; ++i) {
                check(output[0][i] == 0.f);
                check(output[1][i] == 0.f);
            }
        }
    }
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk);
    owner.close();
    close(pair[0]);
    close(pair[1]);

    // An invalid peer excludes a live listener. Explicit bypass still aligns.
    check(!setenv(OA_ENV "_PEER_UID", "invalid", 1));
    check(component->setActive(true) == kResultOk);
    pollfd fd{listener, POLLIN, 0};
    check(!poll(&fd, 1, 0));
    close(listener);
    processor->setProcessing(true);
    ParameterChanges bypass;
    int32 index;
    if (paired) {
        // Full Mix stays silent when the processor cannot reach the DSP.
        for (auto mode : {kRealtime, kOffline}) {
            data.processMode = mode;
            for (unsigned i = 0; i <= delay; i += quantum) {
                process();
                check(data.outputs[0].silenceFlags == 3u);
                for (unsigned j = 0; j < quantum; ++j) {
                    check(data.outputs[0].channelBuffers32[0][j] == 0.f);
                    check(data.outputs[0].channelBuffers32[1][j] == 0.f);
                }
            }
        }
        data.processMode = kRealtime;
        processor->setProcessing(false);
        processor->setProcessing(true);
    }
    check(bypass.addParameterData(0, index)->addPoint(0, 1., index) == kResultOk);
    for (unsigned i = 0; i <= delay; i += quantum) {
        process(i ? nullptr : &bypass);
        check(data.outputs[0].silenceFlags == (i == delay ? 0u : stereo ? 3u : 1u));
        for (unsigned j = 0; j < quantum; ++j) {
            check(data.outputs[0].channelBuffers32[0][j] == (i == delay ? .5f : 0.f));
            if (stereo)
                check(data.outputs[0].channelBuffers32[1][j] == (i == delay ? -.25f : 0.f));
        }
    }
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk);
    check(controller->terminate() == kResultOk);
    check(component->terminate() == kResultOk);
}
