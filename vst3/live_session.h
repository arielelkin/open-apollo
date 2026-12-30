// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "desktop_session.h"
#include "live_broker.h"

namespace oa {

// Reuse the desktop bridge, the calibrated mono Route and the existing
// preset/meter protocol. The broker owns all connection setup and teardown.
class LiveSession : private DesktopBridge {
    LiveSlot slot;
    LiveBroker broker;
    const int service;
    bool announced = false;
    WetReturn wet;
    unsigned frame = 0;
    std::optional<Route> route;
    ControlPort control;
    LiveSlot::Phase previous = LiveSlot::idle;

    void exchange(const int32_t* capture, int32_t* mono) {
        const auto phase = slot.phase.load();
        const bool begin = phase != previous;
        previous = phase;
        if (phase == LiveSlot::cold || phase == LiveSlot::probe || phase == LiveSlot::play) {
            // Do not wait for the broker thread to notice quiesce. Only
            // the broker consumes packets or closes these descriptors.
            pollfd fds[]{{service, 0, 0}, {phase == LiveSlot::cold ? -1 : slot.edits, 0, 0}};
            if (poll(fds, 2, 0) > 0) {
                slot.complete(phase, LiveSlot::failed);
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
            if (phase == LiveSlot::probe && frame < Calibration::maxLag) {
                frame += quantum;
                return;
            }
            unsigned offset = frame - (phase == LiveSlot::probe ? Calibration::maxLag : 0u);
            for (unsigned i = 0; i < quantum; ++i) {
                const auto* sample = capture + i * INPUTS;
                mono[i] = slot.calibration.sample(offset + i, sample);
            }
            frame += quantum;
            if (offset + quantum == Calibration::frames)
                slot.complete(phase, LiveSlot::captured);
            return;
        }
        if (phase != LiveSlot::quiet && phase != LiveSlot::play && phase != LiveSlot::drain)
            return;
        Samples in{}, out{};
        for (unsigned i = 0; i < quantum; ++i)
            in[i] = floating(capture[i * INPUTS + 4]);
        if (phase == LiveSlot::play) {
            if (begin) {
                route.emplace(slot.lag, !slot.title->spring);
                control = ControlPort(slot.edits, *slot.title);
                slot.client->controls.enabled.store(1);
                auto loading = Admission::loading;
                slot.client->admission.compare_exchange_strong(loading, Admission::ready);
            }
            route->cycle(*slot.client, in, out);
            if (slot.phase.load() != phase)
                return;
            if (!control.tick(slot.client, slot.sequence, route->playing(), route->target())) {
                slot.complete(phase, LiveSlot::failed);
                return;
            }
            for (unsigned i = 0; i < quantum; ++i)
                mono[i] = fixed(out[i]);
            return;
        }
        // On RELEASE stop submitting edits and wait for the single
        // outstanding ticket. A late reply never crosses into a new lease.
        if (begin) {
            wet = {};
            wet.lag = phase == LiveSlot::drain ? Calibration::maxLag : slot.lag;
            wet.reset();
        }
        if (phase == LiveSlot::drain && control.outstanding() &&
            !control.tick(nullptr, 0, 0, {})) {
            slot.complete(phase, LiveSlot::failed);
            return;
        }
        wet.waiting += quantum;
        const bool settled = wet.observe(in);
        if (!control.outstanding() && (slot.title->spring ? settled : !wet.skip)) {
            route.reset();
            control = ControlPort();
            previous = LiveSlot::idle;
            slot.complete(phase, phase == LiveSlot::quiet ? LiveSlot::settled : LiveSlot::drained);
        } else if (wet.waiting >= WetReturn::limit) {
            slot.complete(phase, LiveSlot::failed);
        }
    }

public:
    LiveSession(int controlFd, int readyFd) : DesktopBridge(readyFd), broker(controlFd, slot), service(controlFd) {}
    bool start(const char* session, const char* keys) { return broker.start(session, keys); }

    int period(const int32_t* capture, int32_t* mono, int32_t* monitor, unsigned lead) {
        if (int status = bridge(capture, monitor, lead))
            return status;
        std::fill_n(mono, quantum, 0);
        ++completed;
        if (!announced) {
            if (slot.phase.load() == LiveSlot::cold) {
                for (unsigned i = 0; i < quantum; ++i) {
                    const auto* sample = capture + i * INPUTS;
                    if (monitor[i * OUTPUTS] || monitor[i * OUTPUTS + 1] ||
                        std::abs(floating(sample[2])) > .001f || std::abs(floating(sample[3])) > .001f) {
                        slot.phase.store(LiveSlot::failed);
                        break;
                    }
                }
            }
            char result = slot.startup.load();
            if (result) {
                if (send(ready, &result, 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1)
                    return -EPIPE;
                announced = true;
            }
        }
        exchange(capture, mono);
        return 0;
    }
    void finish(int code) {
        std::fprintf(stderr, "live desktop stop=%d periods=%llu\n", code,
                     static_cast<unsigned long long>(completed));
    }
};
} // namespace oa
