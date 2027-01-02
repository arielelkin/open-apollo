// SPDX-License-Identifier: GPL-2.0-only
#include "../channel.h"
#include "base/source/fstreamer.h"
#include "pluginterfaces/gui/iplugview.h"
#include "pluginterfaces/gui/iplugviewcontentscalesupport.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivstprefetchablesupport.h"
#include "pluginterfaces/vst/vstpresetkeys.h"
#include "public.sdk/source/common/memorystream.h"
#include "public.sdk/source/vst/hosting/module.h"
#include "public.sdk/source/vst/hosting/hostclasses.h"
#include "public.sdk/source/vst/hosting/parameterchanges.h"
#include "public.sdk/source/vst/hosting/processdata.h"
#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <poll.h>
#include <thread>
#include <unistd.h>

using namespace Steinberg;
using namespace Steinberg::Vst;

static void check(bool ok, int line = __builtin_LINE(), const char* file = __builtin_FILE()) {
    if (!ok) {
        std::fprintf(stderr, "%s:%d failed\n", file, line);
        std::abort();
    }
}

#ifdef OA_EDITOR
#include "editor.h"
#endif

constexpr ParamID outputPath = 0x1000, dspLimit = 0x1001;

static void expectReport(ParameterChanges& reports, ParamID id, double expected, int line = __builtin_LINE()) {
    for (int32 i = 0; i < reports.getParameterCount(); ++i) {
        auto* queue = reports.getParameterData(i);
        if (queue->getParameterId() != id)
            continue;
        int32 offset;
        double value;
        check(queue->getPointCount() == 1 && queue->getPoint(0, offset, value) == kResultOk &&
              offset == 0 && value == expected, line);
        return;
    }
    check(false, line);
}

struct TaggedState final : MemoryStream, IStreamAttributes {
    IPtr<IAttributeList> attributes = HostAttributeList::make();
    explicit TaggedState(const TChar* type) {
        check(attributes->setString(PresetAttributes::kStateType, type) == kResultOk);
    }
    tresult PLUGIN_API queryInterface(const TUID id, void** obj) override {
        QUERY_INTERFACE(id, obj, IStreamAttributes::iid, IStreamAttributes)
        return MemoryStream::queryInterface(id, obj);
    }
    uint32 PLUGIN_API addRef() override { return MemoryStream::addRef(); }
    uint32 PLUGIN_API release() override { return MemoryStream::release(); }
    IAttributeList* PLUGIN_API getAttributes() override { return attributes; }
    tresult PLUGIN_API getFileName(String128) override { return kNotImplemented; }
};

// Pin the public IDs and stream order independently of the implementation.
constexpr ParamID ids[] = {0, 1, 2, 3, 5, 6, 7, 8, 9};
using Values = std::array<double, 9>;
constexpr Values initial{0., 1., .75, 1., .5, .625, .5, 21823. / 32768., 0.};
constexpr Values migrated{0., .5, .625, .25, .875, .25, .5, 21823. / 32768., 0.};
constexpr Values automated{1., .125, .375, .5, .75, .875, .25, .625, .75};

static void verify(IComponent& component, IEditController& controller, const Values& expected) {
    MemoryStream stream;
    check(component.getState(&stream) == kResultOk && stream.getSize() == 4 + 9 * 8);
    MemoryStream view(stream.getData(), stream.getSize());
    IBStreamer reader(&view, kLittleEndian);
    int32 version;
    check(reader.readInt32(version) && version == 2);
    for (double value : expected) {
        double got;
        check(reader.readDouble(got) && got == value);
    }
    check(stream.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
    check(controller.setComponentState(&stream) == kResultOk);
    for (unsigned i = 0; i < expected.size(); ++i)
        check(controller.getParamNormalized(ids[i]) == expected[i]);
}

static void activate(IComponent& component, oa::Connection& owner, int listener) {
    std::thread accept([&] {
        pollfd p{listener, POLLIN, 0};
        check(poll(&p, 1, 1000) == 1 && owner.offer(listener, &oa::compiledTitle));
    });
    check(component.setActive(true) == kResultOk);
    accept.join();
    check(!owner.audio->demand.load());
}

// Run the real bundle twice on one mono stream. The private endpoints
// halve and square samples so swapping the inserts changes the result.
// Neither operation models the hardware compressor.
static void serial(const VST3::Hosting::PluginFactory& factory, const VST3::UID& effect, int listener) {
    constexpr int frames = oa::quantum;
    ProcessSetup setup{kRealtime, kSample32, frames, 48000.};
    MemoryStream saved[2];
    for (unsigned first : {0u, 1u}) {
        IPtr<IComponent> components[2];
        FUnknownPtr<IAudioProcessor> processors[2];
        oa::Connection owners[2];
        int latency = 0;
        for (unsigned n : {0u, 1u}) {
            auto& component = components[n];
            component = factory.createInstance<IComponent>(effect);
            check(component && component->initialize(nullptr) == kResultOk);
            if (first) {
                check(saved[n].seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
                check(component->setState(&saved[n]) == kResultOk);
            }
            processors[n] = component;
            check(processors[n] && processors[n]->setupProcessing(setup) == kResultOk);
            check(processors[n]->getLatencySamples() == oa::delay);
            latency += processors[n]->getLatencySamples();
            activate(*component, owners[n], listener);
            owners[n].audio->admission.store(oa::Admission::ready);
            processors[n]->setProcessing(true);
        }
        HostProcessData data;
        check(data.prepare(*components[0], frames, kSample32));
        data.processMode = kRealtime;
        data.numSamples = frames;
        auto* input = data.inputs[0].channelBuffers32[0];
        auto* output = data.outputs[0].channelBuffers32[0];
        // Move each bypass point with its source sample through the
        // preceding latency. Exercise all four combinations mid-block.
        constexpr int offset = 17, start = frames + offset;
        // Both wet, square alone, half alone, both bypassed.
        const float expected[] = {first ? .03125f : .015625f, .0625f, .125f, .25f};
        for (int t = 0; t < latency + 6 * frames; t += frames) {
            for (int i = 0; i < frames; ++i)
                input[i] = t + i >= start && t + i < start + 4 * frames ? .25f : 0.f;
            data.inputs[0].silenceFlags = 0;
            for (unsigned n : {first, 1 - first}) {
                ParameterChanges edits;
                auto set = [&](ParamID id, int offset, double value) {
                    int32 index;
                    auto* q = edits.addParameterData(id, index);
                    check(q && q->addPoint(offset, value, index) == kResultOk);
                };
                if (!first && !t)
                    set(5, 0, n ? .75 : .25);
                const int source = t - (n == first ? 0 : int(oa::delay));
                if (source >= frames && source <= 5 * frames) {
                    const unsigned bypassMask = source / frames - 1;
                    set(0, offset, (bypassMask >> n) & 1);
                }
                data.inputParameterChanges = &edits;
                ParameterChanges reports;
                data.outputParameterChanges = &reports;
                check(processors[n]->process(data) == kResultOk);
                data.outputParameterChanges = nullptr;
                // The path follows delayed bypass points, even while the
                // live connection and control settings stay unchanged.
                if (t == int(oa::delay))
                    expectReport(reports, outputPath, 4. / 5.); // processed
                if (source == int(oa::delay) + (n ? 3 : 2) * frames)
                    expectReport(reports, outputPath, 1. / 5.); // dry
                if (source == int(oa::delay) + (n ? 5 : 3) * frames)
                    expectReport(reports, outputPath, 4. / 5.);
                if (!first && !t)
                    check(components[n]->getState(&saved[n]) == kResultOk);
                auto& channel = *owners[n].audio;
                oa::Block block{};
                check(channel.send.pop(block) && block.index == unsigned(t / frames));
                check(block.controls.positions[0] == (n ? 24576u : 8192u));
                for (auto& x : block.audio)
                    x = n ? x * x : x * .5f;
                check(channel.reply.push(block));
                std::copy_n(output, frames, input);
                data.inputs[0].silenceFlags = data.outputs[0].silenceFlags;
            }
            for (int i = 0; i < frames; ++i) {
                const int pos = t + i - latency - start;
                check(output[i] == (pos >= 0 && pos < 4 * frames ? expected[pos / frames] : 0.f));
            }
        }
        // An offline pass with automation must leave both queues alone.
        ParameterChanges offline;
        int32 index;
        auto* drive = offline.addParameterData(5, index);
        check(drive && drive->addPoint(0, .5, index) == kResultOk);
        data.inputParameterChanges = &offline;
        data.processMode = kOffline;
        data.inputs[0].silenceFlags = 0;
        std::fill_n(input, frames, .5f);
        for (unsigned n : {first, 1 - first}) {
            auto& channel = *owners[n].audio;
            check(channel.run.load() && !channel.pluginFailures.load());
            const auto sent = channel.send.written.load();
            const auto received = channel.reply.read.load();
            for (int t = 0; t <= latency; t += frames) {
                check(processors[n]->process(data) == kResultOk);
                check(data.outputs[0].silenceFlags == 1);
                check(std::all_of(output, output + frames, [](float x) { return x == 0.f; }));
            }
            check(!channel.run.load() && channel.send.written.load() == sent);
            check(channel.reply.read.load() == received);
            processors[n]->setProcessing(false);
            check(components[n]->setActive(false) == kResultOk && owners[n].gone());
            if (n == first)
                check(!owners[1 - first].gone());
            check(components[n]->terminate() == kResultOk);
        }
    }
}

static int run(const char* path, const std::string& name, int listener) {
    std::string error;
    auto module = VST3::Hosting::Module::create(path, error);
    if (!module) {
        std::fprintf(stderr, "%s\n", error.c_str());
        return 1;
    }
    const auto& factory = module->getFactory();
    const VST3::UID effect(0x26157F4B, 0xD6B4461A, 0x9E9B8567, 0x4AFB9B2A);
    auto component = factory.createInstance<IComponent>(effect);
    check(component && component->initialize(nullptr) == kResultOk);
    TUID cid;
    check(component->getControllerClassId(cid) == kResultOk);
    check(VST3::UID(cid) == VST3::UID(0x608F6773, 0x17E346A1, 0xACBC85EE, 0x504DDD89));
    auto controller = factory.createInstance<IEditController>(cid);
    check(controller && controller->initialize(nullptr) == kResultOk);
#ifdef OA_EDITOR
    // A host may set its DPI before attaching an X11 window or supplying a frame.
    {
        auto view = owned(controller->createView(ViewType::kEditor));
        FUnknownPtr<IPlugViewContentScaleSupport> scale(view);
        check(view && scale);
        auto dimensions = [&](int width, int height) {
            ViewRect size;
            check(view->getSize(&size) == kResultOk && size.getWidth() == width && size.getHeight() == height);
        };
        dimensions(820, 304);
        check(scale->setContentScaleFactor(2.f) == kResultTrue);
        dimensions(1640, 608);
        check(scale->setContentScaleFactor(0.f) != kResultTrue);
        dimensions(1640, 608);
        check(scale->setContentScaleFactor(4.f) == kResultTrue);
        dimensions(2460, 912);
        check(scale->setContentScaleFactor(1.25f) == kResultTrue);
        dimensions(1025, 380);
        check(scale->setContentScaleFactor(1.f) == kResultTrue);
        dimensions(820, 304);
    }
#endif
    FUnknownPtr<IAudioProcessor> processor(component);
    FUnknownPtr<IPrefetchableSupport> prefetch(component);
    PrefetchableSupport preference = kIsYetPrefetchable;
    check(prefetch && prefetch->getPrefetchableSupport(preference) == kResultOk);
    check(preference == kIsNeverPrefetchable);
    for (unsigned i = 0; i < initial.size(); ++i)
        check(controller->getParamNormalized(ids[i]) == initial[i]);
#ifdef OA_EDITOR
    if (const char* display = std::getenv("OA_EDITOR_TEST_DISPLAY"))
        testEditor(*controller, display);
#endif
    verify(*component, *controller, initial);
    for (int32 i : {12, 13}) {
        ParameterInfo info{};
        check(controller->getParameterInfo(i, info) == kResultOk);
        check(info.id == (i == 12 ? outputPath : dspLimit));
        check((info.flags & ParameterInfo::kIsReadOnly) && !(info.flags & ParameterInfo::kCanAutomate));
        check(info.stepCount == (i == 12 ? 5 : 3) && info.defaultNormalizedValue == 0.);
    }

    // The test starts with discovery disabled. A disconnected insert at
    // factory Mix must not return dry audio or advertise a processed path.
    constexpr int frames = 256;
    ProcessSetup setup{kRealtime, kSample32, frames, 48000.};
    check(processor && processor->setupProcessing(setup) == kResultOk);
    HostProcessData data;
    check(data.prepare(*component, frames, kSample32));
    data.processMode = kRealtime;
    data.numSamples = frames;
    std::fill_n(data.inputs[0].channelBuffers32[0], frames, 1.f);
    auto process = [&](IParameterChanges* changes = nullptr) {
        data.inputParameterChanges = changes;
        check(processor->process(data) == kResultOk);
    };

    const auto latency = processor->getLatencySamples();
    check(latency == 12288);
    check(component->setActive(true) == kResultOk);
    processor->setProcessing(true);
    ParameterChanges disconnected;
    data.outputParameterChanges = &disconnected;
    for (unsigned i = 0; i <= latency / frames; ++i) {
        process();
        for (int j = 0; j < frames; ++j)
            check(data.outputs[0].channelBuffers32[0][j] == 0.f);
    }
    expectReport(disconnected, 4, 0.); // disconnected
    expectReport(disconnected, outputPath, 3. / 5.); // silent
    data.outputParameterChanges = nullptr;
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk);

    // Offline, only the delayed dry contribution passes.
    setup.processMode = data.processMode = kOffline;
    check(processor->setupProcessing(setup) == kResultOk);
    MemoryStream legacy;
    IBStreamer writer(&legacy, kLittleEndian);
    check(writer.writeInt32(1));
    for (int i = 0; i < 4; ++i)
        check(writer.writeDouble(migrated[i]));
    auto recall = [&](MemoryStream& state, const Values& expected) {
        check(state.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
        check(component->setState(&state) == kResultOk);
        verify(*component, *controller, expected);
    };
    recall(legacy, migrated);
    check(component->setActive(true) == kResultOk);
    processor->setProcessing(true); // SDK AudioEffect returns kNotImplemented.

    // Ardour 8.4 can omit the duplicate point at zero in the next block.
    ParameterChanges changes;
    for (unsigned i = 0; i < automated.size(); ++i) {
        int32 index;
        auto* queue = changes.addParameterData(ids[i], index);
        check(queue && queue->addPoint(frames, automated[i], index) == kResultOk);
    }
    process(&changes);
    process();
    MemoryStream saved;
    check(component->getState(&saved) == kResultOk);
    verify(*component, *controller, automated);
    recall(legacy, migrated);
    MemoryStream truncated(saved.getData(), saved.getSize() - 1);
    check(component->setState(&truncated) == kResultFalse);
    verify(*component, *controller, migrated);
    process();
    recall(saved, automated);
    process();

    for (unsigned i = 4; i < latency / frames; ++i)
        process();
    for (float dry : {.75f, 1.f, .75f, 1.f}) {
        process();
        for (int i = 0; i < frames; ++i)
            check(data.outputs[0].channelBuffers32[0][i] == dry);
    }
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk);

    // Prefetch can switch per callback even under real-time setup.
    setup.processMode = kRealtime;
    check(processor->setupProcessing(setup) == kResultOk);
    check(component->setActive(true) == kResultOk);
    processor->setProcessing(true);
    ParameterChanges reports;
    auto expectStatus = [&](int expected) { expectReport(reports, 4, double(expected) / 15.); };
    data.outputParameterChanges = &reports;
    unsigned played = 0;
    for (auto mode : {kPrefetch, kRealtime, kPrefetch}) {
        data.processMode = mode;
        reports.clearQueue();
        for (unsigned i = 0; i <= latency / frames; ++i) {
            // A processing-mode switch can occur mid-stream. No gap,
            // skipped samples or dry history from before deactivation.
            for (int j = 0; j < frames; ++j)
                data.inputs[0].channelBuffers32[0][j] = float(played + j + 1) / 65536.f;
            process();
            for (int j = 0; j < frames; ++j, ++played) {
                const float expected = played < latency ? 0.f : float(played - latency + 1) / 65536.f;
                check(data.outputs[0].channelBuffers32[0][j] == expected);
            }
        }
        int32 offset = -1;
        double status = -1;
        auto* queue = reports.getParameterData(0);
        check(queue && queue->getParameterId() == 4 && queue->getPoint(0, offset, status) == kResultOk);
        check(status == (mode == kRealtime ? 0. : 4. / 15.));
    }
    data.outputParameterChanges = nullptr;
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk);
    // Exercise the real VST bundle against a private live endpoint. A
    // scanner can activate without loading the effect. A transport stop
    // releases the run, whereas deactivation releases the connection.
    check(!setenv("OPEN_APOLLO_1176_SESSION", name.c_str(), 1));
    oa::Connection owner;
    activate(*component, owner, listener);
    processor->setProcessing(true);
    data.processMode = kOffline;
    process();
    check(!owner.audio->demand.load() && !owner.audio->run.load());
    data.processMode = kRealtime;
    data.outputParameterChanges = &reports;
    {
        constexpr int large = oa::maxHostFrames + 1;
        HostProcessData oversized;
        check(oversized.prepare(*component, large, kSample32));
        oversized.processMode = kRealtime;
        oversized.numSamples = large;
        std::fill_n(oversized.inputs[0].channelBuffers32[0], large, 0.f);
        check(processor->process(oversized) == kResultOk && !owner.audio->demand.load());
    }
    std::fill_n(data.inputs[0].channelBuffers32[0], frames, .25f);
    ParameterChanges wet;
    for (unsigned id : {0u, 3u}) {
        int32 index;
        auto* queue = wet.addParameterData(id, index);
        check(queue && queue->addPoint(0, id ? 1. : 0., index) == kResultOk);
    }
    for (unsigned i = 0; i <= latency / frames; ++i) {
        reports.clearQueue();
        if (i == 1) {
            owner.audio->limitation.store(oa::Limit::channels);
            owner.audio->admission.store(oa::Admission::busy);
        }
        if (i == 2)
            owner.audio->limitation.store(oa::Limit::capacity);
        process(&wet);
        if (i <= 1)
            expectStatus(i ? 10 : 9);
        if (i <= 2)
            expectReport(reports, dspLimit, double(i) / 3.);
        if (i == 0)
            expectReport(reports, outputPath, 3. / 5.); // silent
        // The oversized silent callback also advanced the delay line.
        // The path changes once its first (zero) dry sample emerges.
        // The first nonzero audio is still checked below at full latency.
        if (i == (latency - (oa::maxHostFrames + 1)) / frames)
            expectReport(reports, outputPath, 1. / 5.);
        check(owner.audio->demand.load() && !owner.audio->run.load() && !owner.audio->send.size());
        for (int j = 0; j < frames; ++j)
            check(data.outputs[0].channelBuffers32[0][j] == (i < latency / frames ? 0.f : .25f));
    }
    data.processMode = kOffline;
    reports.clearQueue();
    process(&wet);
    expectReport(reports, dspLimit, 0.);
    for (int j = 0; j < frames; ++j)
        check(data.outputs[0].channelBuffers32[0][j] == 0.f);
    data.processMode = kRealtime;
    owner.audio->admission.store(oa::Admission::ready);
    process();
    check(owner.audio->run.load() && owner.audio->send.size() == 1);
    // Release is an explicit project edit. A host control flush can retire
    // a stopped track but must never allocate or resume a DSP route.
    FUnknownPtr<IConnectionPoint> peer(component);
    auto request = [&](const char* command) {
        HostMessage message;
        message.setMessageID(command);
        check(peer && peer->notify(&message) == kResultOk);
    };
    auto getVersion = [&] {
        MemoryStream project;
        check(component->getState(&project) == kResultOk && project.getSize() == saved.getSize());
        check(project.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
        IBStreamer reader(&project, kLittleEndian);
        int32 version;
        check(reader.readInt32(version));
        return version;
    };
    auto& link = *owner.audio;
    const auto oldRun = link.run.load();
    request("oa.release");
    check(link.run.load() == oldRun && link.lifetime.load() == oa::Lifetime::attached);
    check(getVersion() == 0x20000002);
    MemoryStream parked;
    check(component->getState(&parked) == kResultOk);
    reports.clearQueue();
    data.numSamples = 0;
    process();
    expectStatus(14);
    check(!link.run.load() && !link.demand.load() && link.lifetime.load() == oa::Lifetime::releaseRequested);
    request("oa.resume");
    check(getVersion() == 2);
    data.numSamples = frames;
    process();
    check(link.send.size() == 1 && !link.run.load() && !link.demand.load());
    // Simulate the broker's checked reply. An offline bounce is not a request.
    link.send.read.store(link.send.written.load());
    link.admission.store(oa::Admission::waiting);
    link.lifetime.store(oa::Lifetime::released);
    data.processMode = kOffline;
    reports.clearQueue();
    process();
    expectStatus(15);
    check(link.lifetime.load() == oa::Lifetime::released && !link.demand.load());
    data.processMode = kRealtime;
    data.numSamples = 0;
    process();
    check(link.lifetime.load() == oa::Lifetime::released && !link.demand.load());
    data.numSamples = frames;
    process();
    check(link.lifetime.load() == oa::Lifetime::attached && link.demand.load());
    link.admission.store(oa::Admission::ready);
    process();
    check(link.run.load() && link.run.load() != oldRun && link.send.size() == 1);
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk && owner.gone());

    // A project reopened while the live insert is released must not
    // compete with the track that took its place. Explicit bypass still
    // plays its dry material at the original compensated latency.
    check(parked.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
    check(component->setState(&parked) == kResultOk && getVersion() == 0x20000002);
    check(parked.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
    check(controller->setComponentState(&parked) == kResultOk);
    // A project preserves the allocation choice. A preset only swaps controls.
    TaggedState project(u"Project"), preset(u"Default");
    check(component->getState(&project) == kResultOk);
    check(component->getState(&preset) == kResultOk);
    auto versionOf = [](TaggedState& stream) {
        check(stream.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
        IBStreamer reader(&stream, kLittleEndian);
        int32 v;
        check(reader.readInt32(v));
        return v;
    };
    check(versionOf(project) == 0x20000002 && versionOf(preset) == 2);
    auto loadTagged = [&](TaggedState& stream, int32 expected) {
        check(stream.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
        check(component->setState(&stream) == kResultOk && getVersion() == expected);
        check(stream.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
        check(controller->setComponentState(&stream) == kResultOk);
    };
    loadTagged(preset, 0x20000002);
    request("oa.resume");
    check(project.attributes->setString(PresetAttributes::kStateType, u"TrackPreset") == kResultOk);
    loadTagged(project, 2);
    check(project.attributes->setString(PresetAttributes::kStateType, u"Project") == kResultOk);
    loadTagged(project, 0x20000002);
    MemoryStream partial(saved.getData(), saved.getSize() - 1);
    check(component->setState(&partial) == kResultFalse && getVersion() == 0x20000002);
    owner.close();
    activate(*component, owner, listener);
    processor->setProcessing(true);
    process();
    check(owner.audio->lifetime.load() == oa::Lifetime::releaseRequested && !owner.audio->demand.load());
    owner.audio->lifetime.store(oa::Lifetime::released);
    ParameterChanges dry;
    int32 point = 0;
    auto* bypass = dry.addParameterData(0, point);
    check(bypass && bypass->addPoint(0, 1., point) == kResultOk);
    for (unsigned n = 0; n <= latency / frames; ++n) {
        process(n ? nullptr : &dry);
        check(!owner.audio->send.size() && !owner.audio->demand.load());
        for (int j = 0; j < frames; ++j)
            check(data.outputs[0].channelBuffers32[0][j] == (n == latency / frames ? .25f : 0.f));
    }
    // A fault stays latched even if the user requests DSP again.
    owner.audio->limitation.store(oa::Limit::calibration);
    owner.audio->admission.store(oa::Admission::fault);
    request("oa.resume");
    reports.clearQueue();
    process();
    expectStatus(12);
    expectReport(reports, dspLimit, 1.);
    check(!owner.audio->run.load() && !owner.audio->demand.load());
    processor->setProcessing(false);
    check(!owner.audio->run.load() && !owner.gone());
    check(component->setActive(false) == kResultOk && owner.gone());
    // Reopen a muted print in a fresh instance. Resume before the first
    // audio callback cannot expose the raw source at unity while DSP is
    // busy, denied or loading. Only the requested dry portion may pass.
    {
        auto reopened = factory.createInstance<IComponent>(effect);
        check(reopened && reopened->initialize(nullptr) == kResultOk);
        check(parked.seek(0, IBStream::kIBSeekSet, nullptr) == kResultOk);
        check(reopened->setState(&parked) == kResultOk);
        FUnknownPtr<IAudioProcessor> audio(reopened);
        check(audio && audio->setupProcessing(setup) == kResultOk);
        owner.close();
        activate(*reopened, owner, listener);
        audio->setProcessing(true);
        FUnknownPtr<IConnectionPoint> connection(reopened);
        HostMessage message;
        message.setMessageID("oa.resume");
        check(connection && connection->notify(&message) == kResultOk);
        ParameterChanges half;
        auto* mix = half.addParameterData(3, point);
        check(mix && mix->addPoint(0, .5, point) == kResultOk);
        data.outputParameterChanges = nullptr;
        for (unsigned n = 0; n < latency / frames + 3; ++n) {
            data.inputParameterChanges = n == 1 ? &half : n == 2 ? &dry : nullptr;
            if (n == 1)
                owner.audio->admission.store(oa::Admission::busy);
            if (n == latency / frames + 1)
                owner.audio->admission.store(oa::Admission::denied);
            check(audio->process(data) == kResultOk);
            check(owner.audio->demand.load() && !owner.audio->send.size());
            const float expected = n <= latency / frames ? 0.f :
                                   n == latency / frames + 1 ? .125f : .25f;
            for (int j = 0; j < frames; ++j)
                check(data.outputs[0].channelBuffers32[0][j] == expected);
        }
        // A pre-release broker has no acknowledgement protocol.
        owner.audio->admission.store(oa::Admission::busy);
        owner.audio->lifetime.store(oa::Lifetime::fixed);
        message.setMessageID("oa.release");
        check(connection->notify(&message) == kResultOk);
        reports.clearQueue();
        data.outputParameterChanges = &reports;
        check(audio->process(data) == kResultOk);
        expectStatus(12);
        check(owner.audio->lifetime.load() == oa::Lifetime::fixed && !owner.audio->demand.load());
        audio->setProcessing(false);
        check(reopened->setActive(false) == kResultOk && owner.gone());
        check(reopened->terminate() == kResultOk);
    }
    serial(factory, effect, listener);
    check(controller->terminate() == kResultOk);
    check(component->terminate() == kResultOk);
    return 0;
}

int main(int argc, char** argv) {
    check(argc == 2);
    // Ignore inherited locators and session overrides before loading the bundle.
    // An overlong name cannot address any abstract socket during dry tests.
    char directory[] = "/tmp/oa-processor-XXXXXX";
    check(mkdtemp(directory));
    check(!setenv("HOME", directory, 1));
    check(!setenv("XDG_RUNTIME_DIR", directory, 1));
    check(!setenv("OPEN_APOLLO_1176_SESSION", std::string(128, 'x').c_str(), 1));
    check(!unsetenv("OPEN_APOLLO_1176_PEER_UID"));

    // Reserve the only usable address before publishing it to the processor.
    // A collision fails the test. Hold the listener until after module unload.
    const std::string name = "test-vst-" + std::string(directory);
    int listener = oa::listenLive(oa::compiledTitle, name.c_str());
    check(listener >= 0);
    int result = run(argv[1], name, listener);
    close(listener);
    check(!rmdir(directory));
    return result;
}
