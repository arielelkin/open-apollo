// SPDX-License-Identifier: GPL-2.0-only
#include "insert.h"
#include "base/source/fstreamer.h"
#include "pluginterfaces/vst/ivstparameterchanges.h"
#include "public.sdk/source/main/pluginfactory.h"
#include "public.sdk/source/vst/vstaudioeffect.h"
#include "public.sdk/source/vst/vsteditcontroller.h"

namespace oa {
using namespace Steinberg;
using namespace Steinberg::Vst;

static const FUID effectId(0x26157F4B, 0xD6B4461A, 0x9E9B8567, 0x4AFB9B2A);
static const FUID controllerId(0x608F6773, 0x17E346A1, 0xACBC85EE, 0x504DDD89);

// Persist normalized controls only. DSP handles and authorization belong
// to the external owner and never become part of a project.
enum : ParamID { bypass, sendTrim, returnTrim, mix, status };
using Settings = std::array<double, status>;
constexpr Settings defaults = {0., 1., 0.75, 1.};
constexpr int32 version = 1;
static bool readSettings(IBStream* stream, Settings& state) {
    if (!stream)
        return false;
    IBStreamer reader(stream, kLittleEndian);
    int32 v;
    if (!reader.readInt32(v) || v != version)
        return false;
    for (auto& s : state)
        if (!reader.readDouble(s) || !std::isfinite(s) || s < 0 || s > 1)
            return false;
    return true;
}

class Controls final : public EditController {
public:
    static FUnknown* make(void*) { return static_cast<IEditController*>(new Controls); }
    tresult PLUGIN_API initialize(FUnknown* context) override {
        auto result = EditController::initialize(context);
        if (result != kResultOk)
            return result;
        parameters.addParameter(STR16("Bypass"), nullptr, 1, 0.,
                                ParameterInfo::kCanAutomate | ParameterInfo::kIsBypass, bypass);
        parameters.addParameter(new RangeParameter(STR16("Send"), sendTrim, STR16("dB"), -48, 0, 0));
        parameters.addParameter(new RangeParameter(STR16("Return"), returnTrim, STR16("dB"), -36, 12, 0));
        parameters.addParameter(new RangeParameter(STR16("Mix"), mix, STR16("%"), 0, 100, 100));
        auto* activity = new StringListParameter(STR16("DSP"), status, nullptr,
                                                 ParameterInfo::kIsReadOnly | ParameterInfo::kIsList);
        for (auto* name : {STR16("Disconnected"), STR16("Buffering"), STR16("Connected"),
                           STR16("Interrupted"), STR16("Realtime only"), STR16("48 kHz required"),
                           STR16("Simulation")})
            activity->appendString(name);
        parameters.addParameter(activity);
        return kResultOk;
    }
    tresult PLUGIN_API setComponentState(IBStream* stream) override {
        Settings state;
        if (!readSettings(stream, state))
            return kResultFalse;
        for (ParamID id = 0; id < state.size(); ++id)
            setParamNormalized(id, state[id]);
        return kResultOk;
    }
};

struct Events {
    IParamValueQueue* queue = nullptr;
    int32 index = 0, offset = 0;
    double value = 0;
    void advance() {
        while (index < queue->getPointCount()) {
            if (queue->getPoint(index++, offset, value) == kResultOk && std::isfinite(value))
                return;
        }
        queue = nullptr;
    }
};

class Processor final : public AudioEffect {
    Connection endpoint;
    Insert insert;
    Levels levels; // Only the processing thread updates the derived gains.
    std::atomic<bool> restore{false};
    std::array<std::atomic<double>, status> settings{};
    static_assert(std::atomic<double>::is_always_lock_free);
    bool started = false;
    Status announced = count;

    void change(ParamID id, double normalized) {
        double x = std::clamp(normalized, 0., 1.);
        settings[id].store(x, std::memory_order_relaxed);
        setLevel(id, x);
    }
    void setLevel(ParamID id, double x) {
        if (id == bypass)
            levels.bypass = x >= 0.5;
        else if (id == mix)
            levels.mix = float(x);
        else if (id == returnTrim)
            levels.receive = float(std::pow(10., (48 * x - 36) / 20));
        else if (id == sendTrim)
            levels.send = float(std::pow(10., (48 * x - 48) / 20));
    }
    void stop() {
        insert.stop();
        started = false;
        announced = count;
    }

public:
    Processor() {
        setControllerClass(controllerId);
        for (ParamID id = 0; id < defaults.size(); ++id)
            change(id, defaults[id]);
    }
    static FUnknown* make(void*) { return static_cast<IAudioProcessor*>(new Processor); }
    tresult PLUGIN_API initialize(FUnknown* context) override {
        const auto r = AudioEffect::initialize(context);
        if (r != kResultOk)
            return r;
        addAudioInput(STR16("Mono"), SpeakerArr::kMono);
        addAudioOutput(STR16("Return"), SpeakerArr::kMono);
        return kResultOk;
    }
    tresult PLUGIN_API setBusArrangements(SpeakerArrangement* in, int32 ni,
                                         SpeakerArrangement* out, int32 no) override {
        return ni == 1 && no == 1 && in && out &&
               in[0] == SpeakerArr::kMono && out[0] == SpeakerArr::kMono ? kResultTrue : kResultFalse;
    }
    uint32 PLUGIN_API getLatencySamples() override { return delay; }
    uint32 PLUGIN_API getTailSamples() override { return delay; }

    tresult PLUGIN_API setActive(TBool active) override {
        stop();
        endpoint.close();
        if (active && processSetup.sampleRate == rate && processSetup.processMode != kOffline)
            endpoint.connect();
        return AudioEffect::setActive(active);
    }
    tresult PLUGIN_API setProcessing(TBool processing) override {
        stop();
        return AudioEffect::setProcessing(processing);
    }
    tresult PLUGIN_API setState(IBStream* stream) override {
        Settings state;
        if (!readSettings(stream, state))
            return kResultFalse;
        for (ParamID id = 0; id < state.size(); ++id)
            settings[id].store(state[id], std::memory_order_relaxed);
        restore.store(true, std::memory_order_release);
        return kResultOk;
    }
    tresult PLUGIN_API getState(IBStream* stream) override {
        if (!stream)
            return kResultFalse;
        IBStreamer writer(stream, kLittleEndian);
        if (!writer.writeInt32(version))
            return kResultFalse;
        for (auto& s : settings)
            if (!writer.writeDouble(s.load(std::memory_order_relaxed)))
                return kResultFalse;
        return kResultOk;
    }

    tresult PLUGIN_API process(ProcessData& data) override {
        if (restore.exchange(false, std::memory_order_acquire))
            for (ParamID id = 0; id < settings.size(); ++id)
                setLevel(id, settings[id].load(std::memory_order_relaxed));
        std::array<Events, status> changes{};
        auto* params = data.inputParameterChanges;
        for (int32 i = 0; params && i < params->getParameterCount(); ++i) {
            auto* queue = params->getParameterData(i);
            if (queue && queue->getParameterId() < status) {
                auto& e = changes[queue->getParameterId()];
                e.queue = queue;
                e.advance();
            }
        }
        auto apply = [&](int32 t) {
            for (ParamID id = 0; id < changes.size(); ++id) {
                auto& e = changes[id];
                while (e.queue && e.offset <= t) {
                    change(id, e.value);
                    e.advance();
                }
            }
        };
        if (data.numSamples == 0 || !data.numInputs || !data.numOutputs) {
            apply(INT32_MAX);
            return kResultOk;
        }
        if (data.symbolicSampleSize != kSample32 || data.numSamples < 0 ||
            data.numInputs != 1 || data.numOutputs != 1 || !data.inputs || !data.outputs ||
            data.inputs[0].numChannels != 1 || data.outputs[0].numChannels != 1 ||
            !data.inputs[0].channelBuffers32 || !data.outputs[0].channelBuffers32 ||
            !data.inputs[0].channelBuffers32[0] || !data.outputs[0].channelBuffers32[0])
            return kResultFalse;
        if (!started) {
            if (processSetup.sampleRate != rate)
                insert.start(nullptr, need48k);
            else if (data.processMode == kOffline || processSetup.processMode == kOffline)
                insert.start(nullptr, realtimeOnly);
            else
                insert.start(endpoint.audio);
            started = true;
        }
        auto* input = data.inputs[0].channelBuffers32[0];
        auto* output = data.outputs[0].channelBuffers32[0];
        const bool quiet = data.inputs[0].silenceFlags & 1;
        bool silent = true;
        for (int32 i = 0; i < data.numSamples; ++i) {
            apply(i);
            output[i] = insert.sample(quiet ? 0.f : input[i], levels);
            silent &= output[i] == 0.f;
        }
        data.outputs[0].silenceFlags = silent ? 1 : 0;
        Status shown = endpoint.simulation && insert.state() == live ? simulation : insert.state();
        if (auto* dest = data.outputParameterChanges; dest && announced != shown) {
            int32 index = 0;
            const ParamID id = status;
            if (auto* queue = dest->addParameterData(id, index)) {
                auto value = double(shown) / (count - 1);
                if (queue->addPoint(0, value, index) == kResultOk)
                    announced = shown;
            }
        }
        return kResultOk;
    }
};
} // namespace oa

BEGIN_FACTORY_DEF("Open Apollo", "https://github.com/rolotrealanis98/open-apollo", "")
DEF_CLASS2(INLINE_UID_FROM_FUID(oa::effectId), Steinberg::PClassInfo::kManyInstances,
           kVstAudioEffectClass, "Open Apollo 1176LN", 0, "Fx|Dynamics|Mono",
           "0.2.0", kVstVersionString, oa::Processor::make)
DEF_CLASS2(INLINE_UID_FROM_FUID(oa::controllerId), Steinberg::PClassInfo::kManyInstances,
           kVstComponentControllerClass, "Open Apollo 1176LN Controller", 0, "",
           "0.2.0", kVstVersionString, oa::Controls::make)
END_FACTORY
