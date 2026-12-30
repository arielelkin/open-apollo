// SPDX-License-Identifier: GPL-2.0-only
#include "../channel.h"
#include "base/source/fstreamer.h"
#include "pluginterfaces/gui/iplugview.h"
#include "pluginterfaces/gui/iplugviewcontentscalesupport.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivstprefetchablesupport.h"
#include "public.sdk/source/common/memorystream.h"
#include "public.sdk/source/vst/hosting/module.h"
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

static void check(bool ok, int line = __builtin_LINE()) {
    if (!ok) {
        std::fprintf(stderr, "processor.cpp:%d failed\n", line);
        std::abort();
    }
}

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

int main(int argc, char** argv) {
    check(argc == 2);
    std::string error;
    auto module = VST3::Hosting::Module::create(argv[1], error);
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
        dimensions(820, 346);
        check(scale->setContentScaleFactor(2.f) == kResultTrue);
        dimensions(1640, 692);
        check(scale->setContentScaleFactor(0.f) != kResultTrue);
        dimensions(1640, 692);
        check(scale->setContentScaleFactor(4.f) == kResultTrue);
        dimensions(2460, 1038);
        check(scale->setContentScaleFactor(1.25f) == kResultTrue);
        dimensions(1025, 433);
        check(scale->setContentScaleFactor(1.f) == kResultTrue);
        dimensions(820, 346);
    }
#endif
    FUnknownPtr<IAudioProcessor> processor(component);
    FUnknownPtr<IPrefetchableSupport> prefetch(component);
    PrefetchableSupport preference = kIsYetPrefetchable;
    check(prefetch && prefetch->getPrefetchableSupport(preference) == kResultOk);
    check(preference == kIsNeverPrefetchable);
    for (unsigned i = 0; i < initial.size(); ++i)
        check(controller->getParamNormalized(ids[i]) == initial[i]);
    verify(*component, *controller, initial);

    // Offline guarantees no owner connection. Only the delayed dry path contributes.
    constexpr int frames = 256;
    ProcessSetup setup{kOffline, kSample32, frames, 48000.};
    check(processor && processor->setupProcessing(setup) == kResultOk);
    HostProcessData data;
    check(data.prepare(*component, frames, kSample32));
    data.processMode = kOffline;
    data.numSamples = frames;
    std::fill_n(data.inputs[0].channelBuffers32[0], frames, 1.f);
    auto process = [&](IParameterChanges* changes = nullptr) {
        data.inputParameterChanges = changes;
        check(processor->process(data) == kResultOk);
    };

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

    const auto latency = processor->getLatencySamples();
    check(latency >= 4 * frames && latency % frames == 0);
    for (unsigned i = 4; i < latency / frames; ++i)
        process();
    for (float dry : {.75f, 1.f, .75f, 1.f}) {
        process();
        for (int i = 0; i < frames; ++i)
            check(data.outputs[0].channelBuffers32[0][i] == dry);
    }
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk);

    // Prefetch can switch per callback even under real-time setup. Keep
    // this test disconnected from any local owner using an overlong name.
    check(setenv("OPEN_APOLLO_1176_SESSION", std::string(128, 'x').c_str(), 1) == 0);
    setup.processMode = kRealtime;
    check(processor->setupProcessing(setup) == kResultOk);
    check(component->setActive(true) == kResultOk);
    processor->setProcessing(true);
    ParameterChanges reports;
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
        check(status == (mode == kRealtime ? 0. : 4. / 13.));
    }
    data.outputParameterChanges = nullptr;
    processor->setProcessing(false);
    check(component->setActive(false) == kResultOk);
    // Exercise the real VST bundle against a private live endpoint. A
    // scanner can activate without loading the effect. A transport stop
    // releases the run, whereas deactivation releases the connection.
    const std::string name = "test-vst-" + std::to_string(getpid());
    check(!setenv("OPEN_APOLLO_1176_SESSION", name.c_str(), 1));
    check(!unsetenv("OPEN_APOLLO_1176_PEER_UID"));
    int listener = oa::listenLive(oa::compiledTitle, name.c_str());
    check(listener >= 0);
    oa::Connection owner;
    std::thread accept([&] {
        pollfd p{listener, POLLIN, 0};
        check(poll(&p, 1, 1000) == 1 && owner.offer(listener, &oa::compiledTitle));
    });
    check(component->setActive(true) == kResultOk);
    accept.join();
    close(listener);
    check(!owner.audio->demand.load());
    processor->setProcessing(true);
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
        if (i == 1)
            owner.audio->admission.store(oa::Admission::busy);
        process(&wet);
        if (i <= 1) {
            double status;
            int32 offset;
            auto* queue = reports.getParameterData(0);
            check(queue && queue->getParameterId() == 4 && queue->getPoint(0, offset, status) == kResultOk);
            check(status == (i ? 10. : 9.) / 13.);
        }
        check(owner.audio->demand.load() && !owner.audio->run.load() && !owner.audio->send.size());
        for (int j = 0; j < frames; ++j)
            check(data.outputs[0].channelBuffers32[0][j] == (i < latency / frames ? 0.f : .25f));
    }
    data.processMode = kOffline;
    process(&wet);
    for (int j = 0; j < frames; ++j)
        check(data.outputs[0].channelBuffers32[0][j] == 0.f);
    data.processMode = kRealtime;
    owner.audio->admission.store(oa::Admission::ready);
    process();
    check(owner.audio->run.load() && owner.audio->send.size() == 1);
    processor->setProcessing(false);
    check(!owner.audio->run.load() && !owner.gone());
    check(component->setActive(false) == kResultOk && owner.gone());
    check(controller->terminate() == kResultOk);
    check(component->terminate() == kResultOk);
}
