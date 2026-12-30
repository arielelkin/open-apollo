// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "calibration.h"
#include "control_port.h"
#include "owner.h"
#include "pcm.h"
#include "virtual_pcm.h"
#include <optional>
#include <poll.h>

namespace oa {

// Leave one full hardware period for submission. LINE and MON both
// spend the same remaining queue. Never restart this clock for MON.
inline uint64_t remainingNs(const oa_playback_window& w, uint64_t now) {
    if (!w.measured_ns || now < w.measured_ns || w.queued <= DESKTOP_FRAMES)
        return 0;
    const auto budget = (w.queued - DESKTOP_FRAMES) * 1000000000ULL / RATE;
    const auto elapsed = now - w.measured_ns;
    return elapsed < budget ? budget - elapsed : 0;
}

// The desktop bridge speaks stereo only. The mono insert is clocked
// directly by this same pair of ALSA handles, including during startup.
class DesktopBridge {
protected:
    static_assert(quantum == DESKTOP_FRAMES && rate == RATE && Calibration::frames % quantum == 0);
    int ready;
    uint64_t completed = 0;
    explicit DesktopBridge(int readyFd) : ready(readyFd) {}

    // At 48 kHz, require two complete 250 ms predelay spans below
    // -120 dBFS peak on the *digital* Virtual 1 lane. A late reflection
    // restarts the window. Never declare a tail over merely by age.
    struct WetReturn {
        static constexpr unsigned window = rate / 2, limit = 10 * rate;
        static constexpr float threshold = 8.f / 8388608.f;
        unsigned lag = 0, skip = 0, quiet = 0, waiting = 0;
        uint64_t source = 0;
        bool restored = false;
        float lastPeak = 0;

        void reset() {
            skip = lag;
            quiet = 0;
        }
        bool observe(const Samples& in, const Samples* right = nullptr) {
            float peak = 0;
            for (float x : in)
                peak = std::max(peak, std::abs(x));
            if (right)
                for (float x : *right)
                    peak = std::max(peak, std::abs(x));
            if (peak > threshold) {
                lastPeak = peak;
                quiet = 0;
            } else if (!skip && quiet < window) {
                quiet += quantum;
            }
            skip -= std::min(skip, quantum);
            return quiet >= window;
        }
    };

    int stop() const {
        char command;
        auto n = recv(ready, &command, 1, MSG_DONTWAIT | MSG_TRUNC);
        if (n < 0 && errno == EAGAIN)
            return 0;
        return n == 1 && command == 'S' ? 1 : -ECANCELED;
    }

    // One pull outstanding. MON may need to wait a full graph quantum.
    // The PCM loop rechecks actual hardware lead before each submission.
    int waitFor(int fd, short events, const oa_playback_window& window) const {
        pollfd fds[]{{ready, POLLIN, 0}, {fd, events, 0}};
        const timespec timeout{0, long(remainingNs(window, oa_monotonic_ns()))};
        int n = ppoll(fds, 2, &timeout, nullptr);
        if (!n) {
            std::fprintf(stderr, "Desktop %s timed out period=%llu lead=%u queued=%u elapsed_ns=%llu\n",
                         events == POLLIN ? "MON" : "LINE", static_cast<unsigned long long>(completed),
                         window.lead, window.queued,
                         static_cast<unsigned long long>(oa_monotonic_ns() - window.measured_ns));
        }
        if (n <= 0)
            return n ? -errno : -ETIMEDOUT;
        if (fds[0].revents)
            return stop();
        return fds[1].revents == events ? 0 : -EPIPE;
    }

    int stereo(const int32_t* capture, int32_t* monitor, const oa_playback_window& window) const {
        int32_t line[quantum * 2];
        for (unsigned i = 0; i < quantum; ++i) {
            line[2 * i] = capture[i * INPUTS];
            line[2 * i + 1] = capture[i * INPUTS + 1];
        }
        // One atomic nonblocking pipe write. Never lose part of a period.
        auto n = write(STDOUT_FILENO, line, sizeof(line));
        if (n < 0 && errno == EAGAIN) {
            if (int status = waitFor(STDOUT_FILENO, POLLOUT, window))
                return status;
            n = write(STDOUT_FILENO, line, sizeof(line));
        }
        const oa_insert_start pull{completed, window.lead};
        const auto size = completed ? sizeof(completed) : sizeof(pull);
        if (n != sizeof(line) ||
            send(STDIN_FILENO, &pull, size, MSG_DONTWAIT | MSG_NOSIGNAL) != ssize_t(size))
            return -EPIPE;
        if (int status = waitFor(STDIN_FILENO, POLLIN, window))
            return status;
        constexpr auto bytes = quantum * OUTPUTS * sizeof(*monitor);
        return recv(STDIN_FILENO, monitor, bytes, MSG_DONTWAIT | MSG_TRUNC) == bytes ? 0 : -EPROTO;
    }

    int bridge(const int32_t* capture, int32_t* monitor, const oa_playback_window& window) {
        if (int status = stop())
            return status;
        return stereo(capture, monitor, window);
    }
};

class DesktopSession : private DesktopBridge {
    int controlFd;
    ControlPort control;
    Calibration calibration;
    std::optional<Owner> owner;
    uint64_t failures = 0;

    WetReturn wet;
    void disable(const char* reason) {
        std::fprintf(stderr, OA_KEY " %s, disabling insert in PCM worker\n", reason);
        control.disconnect();
        if (owner) {
            owner->drop();
            owner->summary();
            owner.reset();
        }
        wet.lag = 0;
    }

    bool waitingForTail(bool quiet) {
        wet.waiting += quantum;
        if (quiet) {
            if (wet.waiting > quantum)
                std::fprintf(stderr, OA_KEY " wet settled after %u frames (quiet=%u)\n",
                             wet.waiting, wet.quiet);
            wet.waiting = 0;
            return false;
        }
        if (wet.waiting >= WetReturn::limit) {
            std::fprintf(stderr, OA_KEY " last wet peak above limit=%.9g quiet=%u frames\n",
                         wet.lastPeak, wet.quiet);
            disable("wet return did not settle");
        }
        return true;
    }

    void startWet(const Samples& in) {
        // R confirms dry lag only. W comes from the supervisor after
        // both wet edits. Ignore all earlier (possibly dry) silence.
        if (!wet.restored) {
            char command;
            auto n = recv(controlFd, &command, 1, MSG_DONTWAIT | MSG_TRUNC);
            if (n < 0 && (errno == EAGAIN || errno == EINTR))
                return;
            if (n != 1 || command != 'W') {
                disable("invalid wet confirmation");
                return;
            }
            wet.restored = true;
            wet.reset();
            return;
        }
        if (waitingForTail(wet.observe(in)))
            return;
        owner.emplace(wet.lag, true);
        if (owner->listener < 0 || send(controlFd, "Q", 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1)
            disable("wet startup failed");
    }

    void exchange(const int32_t* capture, int32_t* send) {
        Samples in{}, out{};
        for (unsigned i = 0; i < quantum; ++i)
            in[i] = floating(capture[i * INPUTS + 4]);
        if (!owner)
            return startWet(in);
        owner->updateClient();
        bool gated = false;
        if constexpr (reverb) {
            const bool quiet = wet.observe(in);
            // A new project can reuse run 1. Conversely, graph restarts
            // within a single connection must preserve real spring tails.
            if (owner->client.audio && owner->connections != wet.source) {
                in.fill(0);
                gated = waitingForTail(quiet);
                if (!owner)
                    return;
                // Keep clocking leading silence, withholding confirmation
                // so Route holds first sound to its usual preset deadline.
                if (gated)
                    owner->client.audio->controls.confirmed.store(0);
            }
        }
        auto& o = *owner;
        auto faults = o.faults;
        auto misses = o.presetMisses;
        o.cycle(in, out);
        if (faults != o.faults || failures != o.pluginFailures() || misses != o.presetMisses) {
            failures = o.pluginFailures();
            std::fprintf(stderr, OA_KEY " insert interrupted (queue faults=%llu processor failures=%llu "
                                 "late presets=%llu), stereo continues\n",
                         static_cast<unsigned long long>(o.faults),
                         static_cast<unsigned long long>(failures),
                         static_cast<unsigned long long>(o.presetMisses));
        }
        if (!control.tick(gated ? nullptr : o.client.audio, uint32_t(o.connections),
                          o.route.playing(), o.route.target())) {
            disable("control connection failed");
            return;
        }
        if constexpr (reverb) {
            if (out != Samples{}) {
                wet.source = o.connections;
                wet.reset();
            }
        }
        for (unsigned i = 0; i < quantum; ++i)
            send[i] = fixed(out[i]);
    }

public:
    DesktopSession(int controlFd, int readyFd) : DesktopBridge(readyFd), controlFd(controlFd), control(controlFd) {}

    int period(const int32_t* capture, int32_t* mono, int32_t* monitor, const oa_playback_window& window) {
        if (int status = bridge(capture, monitor, window))
            return status;
        auto frame = completed++ * quantum;
        if (frame < Calibration::frames) {
            // Gate stays closed until calibration succeeds. Keep servicing
            // both desktop streams so the supervisor can verify progress.
            for (unsigned i = 0; i < quantum; ++i) {
                const auto* sample = capture + i * INPUTS;
                if (monitor[i * OUTPUTS] || monitor[i * OUTPUTS + 1] ||
                    std::abs(floating(sample[2])) > .001f || std::abs(floating(sample[3])) > .001f)
                    return -ERANGE;
                calibration.captured[frame + i] = floating(sample[4]);
                mono[i] = calibration.stimulus(unsigned(frame + i));
            }
        } else {
            if (frame == Calibration::frames) {
                unsigned lag = calibration.measure();
                std::fprintf(stderr, OA_KEY " desktop lag=%u frames lead=%u\n", lag, window.lead);
                if (!lag)
                    return -ENODATA;
                if constexpr (reverb) {
                    wet.lag = lag;
                } else {
                    owner.emplace(lag, true);
                    if (owner->listener < 0)
                        return -EADDRINUSE;
                }
                if (send(ready, "R", 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1)
                    return -EPIPE;
            }
            if (owner || (reverb && wet.lag))
                exchange(capture, mono);
        }
        return 0;
    }

    void finish(int code) {
        if (owner) {
            owner->drop();
            owner->summary();
        }
        std::fprintf(stderr, OA_KEY " desktop stop=%d periods=%llu\n", code,
                     static_cast<unsigned long long>(completed));
    }
};
} // namespace oa
