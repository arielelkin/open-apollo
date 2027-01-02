// SPDX-License-Identifier: GPL-2.0-only
#include "insert.h"
#include "parameters.h"
#include "base/source/fstreamer.h"
#include "pluginterfaces/base/ustring.h"
#include "pluginterfaces/vst/ivstparameterchanges.h"
#include "pluginterfaces/vst/ivstprefetchablesupport.h"
#include "public.sdk/source/main/pluginfactory.h"
#include "public.sdk/source/vst/vstaudioeffect.h"
#include "public.sdk/source/vst/vsteditcontroller.h"
#include "public.sdk/source/vst/vsthelpers.h"
#include <cstring>

namespace oa {
using namespace Steinberg;
using namespace Steinberg::Vst;

#ifdef OA_CLASSIC
static const FUID effectId(0x7DF193AA, 0xD8694D4B, 0x80DFBC46, 0x27175500 | classCode);
static const FUID controllerId(0xAB3D4CAE, 0x6E834738, 0xB71C04A0, 0xB0F42200 | classCode);
#else
static const FUID effectId(0x26157F4B, 0xD6B4461A, 0x9E9B8567, 0x4AFB9B2A);
static const FUID controllerId(0x608F6773, 0x17E346A1, 0xACBC85EE, 0x504DDD89);
#endif

// Preserve the original active stream byte for byte. Only a deliberately
// released insert carries this flag. No handles or grants enter the project.
constexpr int32 releasedBit = 0x20000000;
static_assert(!(version & releasedBit));
// Hosts may omit state attributes on project recall. Honor our saved flag
// in that case, but never let a tagged preset allocate or retire a lane.
static bool savesOwnership(IBStream* stream) {
    return Helpers::isProjectState(stream) != kResultFalse;
}

static bool readSettings(IBStream* stream, Settings& state, bool& released) {
    if (!stream)
        return false;
    IBStreamer reader(stream, kLittleEndian);
    int32 v;
    if (!reader.readInt32(v))
        return false;
    // Extending a control bank must not reactivate an insert the user released.
    released = v == (version | releasedBit) || v == (originalVersion | releasedBit);
    if (released)
        v &= ~releasedBit;
    if (v != version && v != originalVersion && (classCode || v != 1))
        return false;
    state = defaults;
    if (v == 1) {
        // The original owner used the driven preset for the fixed insert.
        state[drive] = .875;
        state[outputLevel] = .25;
    }
    for (auto id : writable) {
        if ((v == 1 && id >= drive) || (v == originalVersion && id > synchronization))
            break;
        double s;
        if (!reader.readDouble(s) || !std::isfinite(s) || s < 0 || s > 1)
            return false;
        state[id] = normalized(id, s);
    }
    return true;
}

#if OA_EDITOR
IPlugView* makePanel(EditController*);
#endif

class Controls final : public EditController {
public:
    bool suspended = false;
    static FUnknown* make(void*) { return static_cast<IEditController*>(new Controls); }
#if OA_EDITOR
    IPlugView* PLUGIN_API createView(FIDString name) override {
        return name && std::strcmp(name, ViewType::kEditor) == 0 ? makePanel(this) : nullptr;
    }
#endif
    tresult PLUGIN_API initialize(FUnknown* context) override {
        auto result = EditController::initialize(context);
        if (result != kResultOk)
            return result;
        auto* button = new StringListParameter(STR16("Bypass"), bypass, nullptr,
                                ParameterInfo::kCanAutomate | ParameterInfo::kIsBypass);
        button->appendString(STR16("Off"));
        button->appendString(STR16("On"));
        parameters.addParameter(button);
        parameters.addParameter(new RangeParameter(STR16("Send"), sendTrim, STR16("dB"), -48, 0, 0));
        parameters.addParameter(new RangeParameter(STR16("Return"), returnTrim, STR16("dB"), -36, 12, 0));
        parameters.addParameter(new RangeParameter(STR16("Mix"), mix, STR16("%"), 0, 100, 100));
        auto* activity = new StringListParameter(STR16("DSP"), status, nullptr,
                                                 ParameterInfo::kIsReadOnly | ParameterInfo::kIsList);
        for (auto* name : {STR16("Disconnected"), STR16("Buffering"), STR16("Connected"),
                           STR16("Interrupted"), STR16("Realtime only"), STR16("48 kHz required"),
                           STR16("Simulation"), STR16("Use at most 2048 frames"),
                           STR16("Preset too late"), STR16("Loading DSP"),
                           STR16("DSP busy"), STR16("DSP denied"), STR16("DSP fault"),
                           STR16("Applying preset"), STR16("Releasing DSP"), STR16("DSP released")})
            activity->appendString(name);
        parameters.addParameter(activity);
#ifdef OA_CLASSIC
        for (size_t i = 0; i < knobCount; ++i) {
            const ParamID id = knobId(i);
            const auto& spec = knobs[i];
            if (spec.steps[0]) {
                auto* choices = new StringListParameter(spec.label, id, nullptr,
                                    ParameterInfo::kCanAutomate | ParameterInfo::kIsList);
                for (uint32_t j = 0; j <= maxima[i]; ++j)
                    choices->appendString(spec.steps[j]);
                choices->getInfo().defaultNormalizedValue = defaults[id];
                choices->setNormalized(defaults[id]);
                parameters.addParameter(choices);
            } else {
                // Normalized range only. Physical scales differ across titles.
                auto* knob = new RangeParameter(spec.label, id, STR16("%"),
                                                knobPercent(i, 0.), 100, knobPercent(i, defaults[id]));
                knob->setPrecision(3);
                parameters.addParameter(knob);
            }
        }
#else
        auto knob = [&](const TChar* name, ParamID id, double lo, double hi) {
            auto* p = new RangeParameter(name, id, nullptr, lo, hi, lo + (hi - lo) * defaults[id]);
            p->setPrecision(2);
            parameters.addParameter(p);
        };
        knob(STR16("Input"), drive, -48, 0);
        knob(STR16("Output"), outputLevel, -48, 0);
        knob(STR16("Attack"), attack, 1, 7);
        knob(STR16("Release"), releaseTime, 1, 7);
        auto* choices = new StringListParameter(STR16("Ratio"), ratio, nullptr,
                                ParameterInfo::kCanAutomate | ParameterInfo::kIsList);
        for (auto* name : {STR16("4:1"), STR16("8:1"), STR16("12:1"), STR16("20:1"), STR16("ALL")})
            choices->appendString(name);
        parameters.addParameter(choices);
        parameters.addParameter(STR16("Gain Reduction"), nullptr, 0, 0.,
                                ParameterInfo::kIsReadOnly, reduction);
#endif
        auto* sync = new StringListParameter(STR16("Controls"), synchronization, nullptr,
                                ParameterInfo::kIsReadOnly | ParameterInfo::kIsList);
        for (auto* name : {STR16("Unavailable"), STR16("Fixed preset"), STR16("Applying"),
                           STR16("Synced")})
            sync->appendString(name);
        parameters.addParameter(sync);
        auto* path = new StringListParameter(STR16("Output path"), pathId, nullptr,
                                ParameterInfo::kIsReadOnly | ParameterInfo::kIsList);
        for (auto* name : {STR16("Unknown"), STR16("Dry"), STR16("Dry component only"),
                           STR16("Silent"), STR16("Processed"), STR16("Blend")})
            path->appendString(name);
        parameters.addParameter(path);
        auto* limit = new StringListParameter(STR16("DSP limit"), limitId, nullptr,
                                ParameterInfo::kIsReadOnly | ParameterInfo::kIsList);
        for (auto* name : {STR16("None"), STR16("No available processing channels"),
                           STR16("DSP capacity exceeded"), STR16("Calibration failed")})
            limit->appendString(name);
        parameters.addParameter(limit);
        if constexpr (stripMeter)
            parameters.addParameter(STR16("Channel meters"), nullptr, 0, 0.,
                                    ParameterInfo::kIsReadOnly, reduction);
        return kResultOk;
    }
    tresult PLUGIN_API notify(IMessage* message) override {
        if (message && message->getMessageID() && !std::strcmp(message->getMessageID(), "inactive")) {
            for (ParamID id : std::array<ParamID, 5>{status, reduction, synchronization, pathId, limitId})
                if (!classCode || stripMeter || id != reduction)
                    setParamNormalized(id, 0.);
            return kResultOk;
        }
        return EditController::notify(message);
    }
#ifdef OA_CLASSIC
    // Generic host editors may display either plain or formatted values.
    tresult PLUGIN_API setParamNormalized(ParamID id, ParamValue x) override {
        if (!std::isfinite(x))
            return kResultFalse;
        return EditController::setParamNormalized(id, normalized(id, x));
    }
    ParamValue PLUGIN_API plainParamToNormalized(ParamID id, ParamValue plain) override {
        const auto x = EditController::plainParamToNormalized(id, plain);
        return std::isfinite(x) ? normalized(id, x) : 0.;
    }
    ParamValue PLUGIN_API normalizedParamToPlain(ParamID id, ParamValue x) override {
        return EditController::normalizedParamToPlain(id, std::isfinite(x) ? normalized(id, x) : 0.);
    }
#endif
    tresult PLUGIN_API getParamStringByValue(ParamID id, ParamValue x, String128 text) override {
        if (isKnob(id) && std::isfinite(x))
            x = normalized(id, x);
        if (!classCode && (id == drive || id == outputLevel) && x == 0. && text) {
            UString(text, 128).fromAscii("-Inf");
            return kResultOk;
        }
        return EditController::getParamStringByValue(id, x, text);
    }
    tresult PLUGIN_API getParamValueByString(ParamID id, TChar* text, ParamValue& x) override {
        if (!classCode && (id == drive || id == outputLevel) && text &&
            text[0] == '-' && text[1] == 'I' && text[2] == 'n' && text[3] == 'f' && !text[4]) {
            x = 0.;
            return kResultOk;
        }
        auto result = EditController::getParamValueByString(id, text, x);
        if (classCode && result == kResultOk && isKnob(id)) {
            if (!std::isfinite(x))
                return kResultFalse;
            x = normalized(id, x);
        }
        return result;
    }
    tresult PLUGIN_API setComponentState(IBStream* stream) override {
        Settings state;
        bool released;
        if (!readSettings(stream, state, released))
            return kResultFalse;
        if (savesOwnership(stream))
            suspended = released;
        for (auto id : writable)
            setParamNormalized(id, state[id]);
        return kResultOk;
    }
};

// Releasing an insert is a project edit, never a parameter lane that
// automation or a control surface could toggle on every audio callback.
bool dspSuspended(EditController* controller) {
    return static_cast<Controls*>(controller)->suspended;
}

bool setDspSuspended(EditController* controller, bool suspend) {
    auto* controls = static_cast<Controls*>(controller);
    if (controls->sendMessageID(suspend ? "oa.release" : "oa.resume") != kResultOk)
        return false;
    controls->suspended = suspend;
    controls->setDirty(true);
    return true;
}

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

class Processor final : public AudioEffect, public IPrefetchableSupport {
    static constexpr auto layout = compiledTitle.stereo ? SpeakerArr::kStereo : SpeakerArr::kMono;
    static constexpr int32 channels = compiledTitle.stereo ? 2 : 1;
    Connection endpoint;
    Insert insert;
    Levels levels; // Only the processing thread updates the derived gains.
    std::atomic<bool> restore{false};
    enum class Request { initial, release, resume };
    std::atomic<Request> request{Request::initial};
    std::array<std::atomic<double>, defaults.size()> settings{};
    static_assert(std::atomic<double>::is_always_lock_free);
    bool started = false;
    bool offline = false, rendering = false;
    std::array<double, 5> announced{{-1., -1., -1., -1., -1.}};

    void change(ParamID id, double value) {
        double x = normalized(id, value);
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
        else if (isKnob(id)) {
            auto k = knobIndex(id);
            insert.setKnob(k, uint32_t(std::lround(x * maxima[k])));
        }
    }
    void stop() {
        insert.stop();
        started = false;
        announced.fill(-1.);
    }
    // The audio thread owns this endpoint. Hand the queues to the broker
    // exactly once and keep them untouched until release is acknowledged,
    // including across a rapid Resume or a zero-sample control flush.
    bool suspendIfRequested(Request intent, bool canResume) {
        auto* channel = endpoint.audio;
        if (!channel)
            return false;
        const bool requested = intent == Request::release;
        // Even a Resume before the first callback of a reopened project
        // must never turn a silent printed track into full-level dry audio.
        if (intent != Request::initial)
            insert.suppressInitialDry();
        auto life = channel->lifetime.load();
        if (!requested && (life == Lifetime::attached || life == Lifetime::fixed))
            return false;
        if (life == Lifetime::attached) {
            insert.endRun();
            channel->demand.store(0);
            life = Lifetime::releaseRequested;
            channel->lifetime.store(life);
        }
        const auto admission = channel->admission.load();
        started = false;
        if (life == Lifetime::released && !requested && canResume && admission == Admission::waiting) {
            channel->lifetime.store(Lifetime::attached);
            return false;
        }
        if (life == Lifetime::fixed && admission != Admission::fixed)
            channel->demand.store(0); // Old owner. Withdraw pending work but do not claim release.
        if (life == Lifetime::fixed || admission == Admission::fault)
            insert.suspend(faultDSP);
        else if (admission == Admission::denied)
            insert.suspend(deniedDSP);
        else
            insert.suspend(life == Lifetime::released ? parkedDSP : releasingDSP);
        return true;
    }
    void report(IParameterChanges* dest) {
        if (!dest)
            return;
        auto notify = [&](int slot, ParamID id, double value) {
            if (announced[slot] == value)
                return;
            int32 index = 0;
            auto* q = dest->addParameterData(id, index);
            if (q && q->addPoint(0, value, index) == kResultOk)
                announced[slot] = value;
        };
        Status shown = endpoint.simulation && insert.state() == live ? simulation : insert.state();
        ControlState controls = unavailable;
        uint32_t needle = noNeedle;
        if (endpoint.audio && (shown == live || shown == simulation || shown == filling)) {
            auto& bank = endpoint.audio->controls;
            controls = fixedPreset;
            if (bank.enabled.load()) {
                controls = bank.confirmed.load() == insert.revision() && shown != filling ? applied : pending;
                if (shown != filling)
                    needle = bank.needle.load();
            }
        }
        notify(0, status, double(shown) / (count - 1));
        // The panel calibration reserves zero for a missing reading.
        if (!classCode || stripMeter)
            notify(1, reduction, needle <= needleScale ? double(needle) / needleScale : 0.);
        notify(2, synchronization, double(controls) / (controlStateCount - 1));
        notify(3, pathId, double(insert.path()) / double(Path::blend));
        auto limit = Limit::none;
        if (endpoint.audio && (shown == busyDSP || shown == deniedDSP || shown == faultDSP)) {
            const auto code = endpoint.audio->limitation.load(std::memory_order_acquire);
            if (code <= Limit::calibration)
                limit = code;
        }
        notify(4, limitId, double(limit) / double(Limit::calibration));
    }

public:
    Processor() {
        setControllerClass(controllerId);
        for (auto id : writable)
            change(id, defaults[id]);
    }
    static FUnknown* make(void*) { return static_cast<IAudioProcessor*>(new Processor); }
    DEFINE_INTERFACES
        DEF_INTERFACE(IPrefetchableSupport)
    END_DEFINE_INTERFACES(AudioEffect)
    REFCOUNT_METHODS(AudioEffect)
    tresult PLUGIN_API getPrefetchableSupport(PrefetchableSupport& mode) override {
        mode = kIsNeverPrefetchable;
        return kResultOk;
    }
    tresult PLUGIN_API initialize(FUnknown* context) override {
        const auto r = AudioEffect::initialize(context);
        if (r != kResultOk)
            return r;
        addAudioInput(compiledTitle.stereo ? STR16("Stereo") : STR16("Mono"), layout);
        addAudioOutput(STR16("Return"), layout);
        return kResultOk;
    }
    tresult PLUGIN_API setBusArrangements(SpeakerArrangement* in, int32 ni,
                                         SpeakerArrangement* out, int32 no) override {
        return ni == 1 && no == 1 && in && out &&
               in[0] == layout && out[0] == layout ? kResultTrue : kResultFalse;
    }
    uint32 PLUGIN_API getLatencySamples() override { return delay; }
    uint32 PLUGIN_API getTailSamples() override { return compiledTitle.hasTail() ? kInfiniteTail : delay; }

    tresult PLUGIN_API setActive(TBool active) override {
        stop();
        endpoint.close();
        if (!active && getPeer())
            sendMessageID("inactive");
        if (active && processSetup.sampleRate == rate && processSetup.processMode != kOffline)
            endpoint.connect();
        return AudioEffect::setActive(active);
    }
    tresult PLUGIN_API setProcessing(TBool processing) override {
        stop();
        return AudioEffect::setProcessing(processing);
    }
    tresult PLUGIN_API notify(IMessage* message) override {
        const auto id = message ? message->getMessageID() : nullptr;
        if (id && (!std::strcmp(id, "oa.release") || !std::strcmp(id, "oa.resume"))) {
            request.store(!std::strcmp(id, "oa.release") ? Request::release : Request::resume);
            return kResultOk;
        }
        return AudioEffect::notify(message);
    }
    tresult PLUGIN_API setState(IBStream* stream) override {
        Settings state;
        bool released;
        if (!readSettings(stream, state, released))
            return kResultFalse;
        const bool project = savesOwnership(stream);
        if (project && released)
            request.store(Request::release);
        for (auto id : writable)
            settings[id].store(state[id], std::memory_order_relaxed);
        restore.store(true, std::memory_order_release);
        if (project && !released && request.load() == Request::release)
            request.store(Request::resume);
        return kResultOk;
    }
    tresult PLUGIN_API getState(IBStream* stream) override {
        if (!stream)
            return kResultFalse;
        IBStreamer writer(stream, kLittleEndian);
        const bool released = request.load() == Request::release && savesOwnership(stream);
        if (!writer.writeInt32(released ? version | releasedBit : version))
            return kResultFalse;
        for (auto id : writable)
            if (!writer.writeDouble(settings[id].load(std::memory_order_relaxed)))
                return kResultFalse;
        return kResultOk;
    }

    tresult PLUGIN_API process(ProcessData& data) override {
        // A recalled Resume must see the settings published with it.
        const auto intent = request.load();
        if (restore.exchange(false, std::memory_order_acquire))
            for (auto id : writable)
                setLevel(id, settings[id].load(std::memory_order_relaxed));
        std::array<Events, defaults.size()> changes{};
        auto* params = data.inputParameterChanges;
        for (int32 i = 0; params && i < params->getParameterCount(); ++i) {
            auto* queue = params->getParameterData(i);
            if (queue && (queue->getParameterId() < status || isKnob(queue->getParameterId()))) {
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
        // A host can enter prefetch between callbacks without another
        // setupProcessing call. Only a real-time clock can feed the DSP.
        const bool offlineNow = data.processMode != kRealtime || processSetup.processMode == kOffline;
        const bool renderNow = data.processMode == kOffline || processSetup.processMode == kOffline;
        if (offlineNow != offline || renderNow != rendering) {
            // Offline export starts a separate timeline. Do not print
            // pending realtime samples or replay an offline tail on exit.
            if (renderNow || rendering)
                insert.stop();
            else
                insert.endRun();
            rendering = renderNow;
            started = false;
            offline = offlineNow;
        }
        if (data.numSamples == 0 || !data.numInputs || !data.numOutputs) {
            apply(INT32_MAX);
            if (suspendIfRequested(intent, false))
                report(data.outputParameterChanges);
            return kResultOk;
        }
        if (data.symbolicSampleSize != kSample32 || data.numSamples < 0 ||
            data.numInputs != 1 || data.numOutputs != 1 || !data.inputs || !data.outputs ||
            data.inputs[0].numChannels != channels || data.outputs[0].numChannels != channels ||
            !data.inputs[0].channelBuffers32 || !data.outputs[0].channelBuffers32)
            return kResultFalse;
        auto** input = data.inputs[0].channelBuffers32;
        auto** output = data.outputs[0].channelBuffers32;
        for (int32 side = 0; side < channels; ++side)
            if (!input[side] || !output[side])
                return kResultFalse;
        const bool realtime = !offline && processSetup.sampleRate == rate;
        const bool suspendedNow = suspendIfRequested(intent, realtime && unsigned(data.numSamples) <= maxHostFrames);
        if (!suspendedNow && endpoint.audio && realtime) {
            insert.follow(*endpoint.audio, !started, unsigned(data.numSamples));
            // An unsupported first callback has not requested a lease.
            // A previously active run still latches its interruption.
            started = started || unsigned(data.numSamples) <= maxHostFrames;
        } else if (!suspendedNow && !started) {
            if (processSetup.sampleRate != rate)
                insert.start(nullptr, need48k);
            else if (offline)
                insert.start(nullptr, realtimeOnly);
            else
                insert.start(nullptr);
            started = true;
        }
        const auto quiet = data.inputs[0].silenceFlags;
        uint64 silent = (1u << channels) - 1;
        for (int32 i = 0; i < data.numSamples; ++i) {
            apply(i);
            const float left = quiet & 1 ? 0.f : input[0][i];
            if constexpr (compiledTitle.stereo) {
                const float right = quiet & 2 ? 0.f : input[1][i];
                const auto pair = insert.sample(left, right, levels);
                output[0][i] = pair[0];
                output[1][i] = pair[1];
            } else {
                output[0][i] = insert.sample(left, levels);
            }
            for (int32 side = 0; side < channels; ++side)
                if (output[side][i] != 0.f)
                    silent &= ~(1u << side);
        }
        // Ardour 8.4 sends its cycle-end point at numSamples and can
        // suppress the duplicate at offset zero on the following call.
        // Carry it forward without changing the last sample of this block.
        apply(data.numSamples);
        data.outputs[0].silenceFlags = silent;
        report(data.outputParameterChanges);
        return kResultOk;
    }
};
} // namespace oa

BEGIN_FACTORY_DEF("Open Apollo", "https://github.com/rolotrealanis98/open-apollo", "")
DEF_CLASS2(INLINE_UID_FROM_FUID(oa::effectId), Steinberg::PClassInfo::kManyInstances,
           kVstAudioEffectClass, OA_NAME, 0, oa::effectCategory,
           "0.4.0", kVstVersionString, oa::Processor::make)
DEF_CLASS2(INLINE_UID_FROM_FUID(oa::controllerId), Steinberg::PClassInfo::kManyInstances,
           kVstComponentControllerClass, OA_NAME " Controller", 0, "",
           "0.4.0", kVstVersionString, oa::Controls::make)
END_FACTORY
