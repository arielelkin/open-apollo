// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "desktop_session.h"
#include "live_broker.h"
#include <memory>

namespace oa {

// Reuse the desktop bridge, the calibrated Route and the existing
// preset/meter protocol. The broker owns all connection setup and teardown.
class LiveSession : private DesktopBridge {
    // Delay Mod L exposes Mix, Level and filters. Its two taps stay at
    // 1.0 and 1.5 s, including during calibration. Require a complete
    // processing block beyond the nominal gap before reusing a lane.
    static constexpr unsigned longTap = 3 * rate / 2 + quantum;
    const unsigned lanes;
    // Probe capture storage belongs to the session, allocated before
    // opening either PCM. Each callback uses only its lane's route state.
    std::unique_ptr<LiveSlot[]> slots;
    LiveBroker broker;
    const int service;
    bool announced = false;
    // Keep diagnostics local to the PCM owner. Report only at shutdown.
    struct Statistics {
        uint64_t clipped = 0, drained = 0, late = 0, invalid = 0;
        double peakPpm = 0, minLead = 0, lastLead = 0;
        int faultAt = -1;
    } stats[OA_MAX_VIRTUAL_LANES];
    struct Lane {
        WetReturn wet;
        unsigned frame = 0;
        std::optional<Route> route;
        ControlPort control;
        LiveSlot::Phase previous = LiveSlot::idle;
    } paths[OA_MAX_VIRTUAL_LANES];

    void exchange(unsigned lane, const int32_t* capture, int32_t* mono) {
        auto& slot = slots[lane];
        auto& [wet, frame, route, control, previous] = paths[lane];
        const auto phase = slot.phase.load();
        const bool begin = phase != previous;
        previous = phase;
        auto& report = stats[lane];
        auto fail = [&] {
            report.faultAt = phase;
            slot.complete(phase, LiveSlot::failed);
        };
        if (phase == LiveSlot::cold || phase == LiveSlot::probe || phase == LiveSlot::play) {
            // Do not wait for the broker thread to notice quiesce. Only
            // the broker consumes packets or closes these descriptors.
            pollfd fds[]{{service, 0, 0}, {phase == LiveSlot::cold ? -1 : slot.edits, 0, 0}};
            if (poll(fds, 2, 0) > 0) {
                fail();
                return;
            }
        }
        if (phase == LiveSlot::cold || phase == LiveSlot::probe) {
            if (begin) {
                frame = 0;
                wet = {};
            }
            // Every new chain gets a full maximum-lag span of zero send
            // before marker frame zero. Only the initial plain strip runs
            // behind the closed desktop gate and can check MON for leaks.
            const bool probe = phase == LiveSlot::probe;
            const bool pair = probe && slot.title->stereo;
            const unsigned lead = probe ? Calibration::maxLag : 0u;
            const unsigned span = lead + Calibration::frames;
            const unsigned side = frame / span;
            const unsigned position = frame % span;
            if (position < lead) {
                frame += quantum;
                return;
            }
            // Probe one side at a time and check leakage onto its sibling
            // and other returns. Only BX 20 has a dedicated dry probe mode.
            auto& detector = slots[lane + side].calibration;
            for (unsigned i = 0; i < quantum; ++i) {
                const auto* sample = capture + i * INPUTS;
                mono[side * quantum + i] = detector.sample(position - lead + i, sample);
            }
            frame += quantum;
            if (frame == (pair ? 2 : 1) * span)
                slot.complete(phase, LiveSlot::captured);
            return;
        }
        if (phase != LiveSlot::quiet && phase != LiveSlot::play && phase != LiveSlot::drain)
            return;
        const bool pair = slot.title->stereo;
        Samples in{}, out{}, rightIn{}, rightOut{};
        for (unsigned i = 0; i < quantum; ++i) {
            in[i] = floating(capture[i * INPUTS + 4 + lane]);
            if (pair)
                rightIn[i] = floating(capture[i * INPUTS + 5 + lane]);
        }
        if (phase == LiveSlot::play) {
            if (begin) {
                // Never advance an echo to compensate for a missing host
                // callback in the silent gap before the next tap.
                const unsigned margin = slot.title->precisionLongDelay() ? longTap : rate / 4;
                route.emplace(slot.lag, pair || !slot.title->spring,
                              slot.title->hasTail() ? margin : 0u);
                control = ControlPort(slot.edits, *slot.title);
                slot.client->controls.enabled.store(1);
                auto loading = Admission::loading;
                slot.client->admission.compare_exchange_strong(loading, Admission::ready);
            }
            const auto result = route->cycle(*slot.client, in, out,
                                             pair ? &rightIn : nullptr, pair ? &rightOut : nullptr);
            report.drained += result == Route::drained;
            report.late += result == Route::presetLate;
            report.invalid += result == Route::badQueue;
            report.peakPpm = std::max(report.peakPpm, std::abs(route->ppm()));
            if (result == Route::exchanged && (pair || !slot.title->spring)) {
                report.lastLead = route->sendBlocks();
                if (!report.minLead || report.lastLead < report.minLead)
                    report.minLead = report.lastLead;
            }
            if (slot.phase.load() != phase)
                return;
            if (!control.tick(slot.client, slot.sequence, route->playing(), route->target(),
                              broker.peerBusy(lane))) {
                fail();
                return;
            }
            for (unsigned i = 0; i < quantum; ++i) {
                mono[i] = fixed(out[i], &report.clipped);
                if (pair)
                    mono[quantum + i] = fixed(rightOut[i], &report.clipped);
            }
            return;
        }
        // On RELEASE stop submitting edits and wait for the single
        // outstanding ticket. A late reply never crosses into a new lease.
        if (begin) {
            wet = {};
            if (slot.title->precisionLongDelay()) {
                wet.window = longTap;
                // 12 s per 60 dB. Budget the pilot (-72 dBFS) or a +15 dB
                // Level drain down to -120 dBFS, including the first tap,
                // final quiet window and measured transport lag.
                wet.limit = (phase == LiveSlot::drain ? 32u : 14u) * rate;
            }
            wet.lag = phase == LiveSlot::drain ? Calibration::maxLag : slot.lag;
            wet.reset();
        }
        if (phase == LiveSlot::drain && control.outstanding()) {
            if (!control.tick(nullptr, 0, 0, {}, broker.peerBusy(lane))) {
                fail();
                return;
            }
            // A final Mix or Level edit can uncover a previously silent echo.
            if (slot.title->precisionTimeEffect())
                wet.reset();
        }
        if (!control.outstanding() || !broker.peerBusy(lane))
            wet.waiting += quantum;
        const bool settled = wet.observe(in, pair ? &rightIn : nullptr);
        if (!control.outstanding() && (slot.title->hasTail() ? settled : !wet.skip)) {
            route.reset();
            control = ControlPort();
            previous = LiveSlot::idle;
            slot.complete(phase, phase == LiveSlot::quiet ? LiveSlot::settled : LiveSlot::drained);
        } else if (wet.waiting >= wet.limit) {
            // A non-decaying return alone doesn't implicate peer commands.
            // Stop producing audio. Keep the DSP and its
            // strips leased until stopped cleanup rather than reusing it.
            if (slot.title->holdTail() && !control.outstanding())
                slot.complete(phase, LiveSlot::held);
            else
                fail();
        }
    }

public:
    LiveSession(int controlFd, int readyFd, unsigned count = 1, int inputFd = -1, bool loadStatus = false)
        : DesktopBridge(readyFd), lanes(oa_valid_virtual_lanes(count) ? count : 0),
          slots(std::make_unique<LiveSlot[]>(lanes)), broker(controlFd, slots.get(), lanes, inputFd, loadStatus),
          service(controlFd) {}
    bool start(const char* session, const char* keys) {
        // Force construction of the shared filter bank before opening PCM.
        (void)&kernels;
        return broker.start(session, keys);
    }

    int period(const int32_t* capture, int32_t* mono, int32_t* monitor, const oa_playback_window& window) {
        if (int status = bridge(capture, monitor, window)) {
            broker.requestStop();
            return status;
        }
        std::fill_n(mono, lanes * quantum, 0);
        ++completed;
        if (!announced) {
            for (unsigned lane = 0; lane < lanes; ++lane) {
                auto& slot = slots[lane];
                if (slot.phase.load() != LiveSlot::cold)
                    continue;
                for (unsigned i = 0; i < quantum; ++i) {
                    const auto* sample = capture + i * INPUTS;
                    if (monitor[i * OUTPUTS] || monitor[i * OUTPUTS + 1] ||
                        std::abs(floating(sample[2])) > .001f || std::abs(floating(sample[3])) > .001f) {
                        stats[lane].faultAt = LiveSlot::cold;
                        slot.phase.store(LiveSlot::failed);
                        break;
                    }
                }
            }
            char result = broker.readiness();
            if (result) {
                if (send(ready, &result, 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1) {
                    broker.requestStop();
                    return -EPIPE;
                }
                announced = true;
            }
        }
        for (unsigned i = 0; i < lanes && !broker.failed(); ++i)
            exchange(i, capture, mono + quantum * i);
        if (broker.failed())
            std::fill_n(mono, lanes * quantum, 0);
        return 0;
    }
    void finish(int code) {
        broker.requestStop();
        std::fprintf(stderr, "live desktop stop=%d periods=%llu\n", code,
                     static_cast<unsigned long long>(completed));
        for (unsigned i = 0; i < lanes; ++i) {
            const auto& s = stats[i];
            std::fprintf(stderr, "live lane=%u peak_ppm=%.2f min_blocks=%.2f last_blocks=%.2f "
                                 "fault_phase=%d clipped=%llu drained=%llu late=%llu invalid=%llu\n",
                         i + 1, s.peakPpm, s.minLead, s.lastLead, s.faultAt,
                         static_cast<unsigned long long>(s.clipped),
                         static_cast<unsigned long long>(s.drained), static_cast<unsigned long long>(s.late),
                         static_cast<unsigned long long>(s.invalid));
        }
    }
};
} // namespace oa
