// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "calibration.h"
#include "control_port.h"
#include "owner.h"
#include "pcm.h"
#include <optional>
#include <poll.h>

namespace oa {

// The desktop bridge speaks stereo only. The mono insert is clocked
// directly by this same pair of ALSA handles, including during startup.
class DesktopSession {
    static_assert(quantum == DESKTOP_FRAMES && rate == RATE && Calibration::frames % quantum == 0);
    int ready;
    ControlPort control;
    Calibration calibration;
    std::optional<Owner> owner;
    uint64_t completed = 0;
    uint64_t failures = 0;

    int stop() const {
        char command;
        auto n = recv(ready, &command, 1, MSG_DONTWAIT | MSG_TRUNC);
        if (n < 0 && errno == EAGAIN)
            return 0;
        return n == 1 && command == 'S' ? 1 : -ECANCELED;
    }

    // One pull outstanding. MON may need to wait a full graph quantum.
    // The PCM loop rechecks actual hardware lead before each submission.
    int waitFor(int fd, short events) const {
        pollfd fds[]{{ready, POLLIN, 0}, {fd, events, 0}};
        int n = poll(fds, 2, 1000 * PLAYBACK_LEAD / RATE);
        if (n <= 0)
            return n ? -errno : -ETIMEDOUT;
        if (fds[0].revents)
            return stop();
        return fds[1].revents == events ? 0 : -EPIPE;
    }

    int stereo(const int32_t* capture, int32_t* monitor, unsigned lead) const {
        int32_t line[quantum * 2];
        for (unsigned i = 0; i < quantum; ++i) {
            line[2 * i] = capture[i * INPUTS];
            line[2 * i + 1] = capture[i * INPUTS + 1];
        }
        // One atomic nonblocking pipe write. Never lose part of a period.
        auto n = write(STDOUT_FILENO, line, sizeof(line));
        if (n < 0 && errno == EAGAIN) {
            if (int status = waitFor(STDOUT_FILENO, POLLOUT))
                return status;
            n = write(STDOUT_FILENO, line, sizeof(line));
        }
        const oa_insert_start pull{completed, lead};
        const auto size = completed ? sizeof(completed) : sizeof(pull);
        if (n != sizeof(line) ||
            send(STDIN_FILENO, &pull, size, MSG_DONTWAIT | MSG_NOSIGNAL) != ssize_t(size))
            return -EPIPE;
        if (int status = waitFor(STDIN_FILENO, POLLIN))
            return status;
        constexpr auto bytes = quantum * OUTPUTS * sizeof(*monitor);
        return recv(STDIN_FILENO, monitor, bytes, MSG_DONTWAIT | MSG_TRUNC) == bytes ? 0 : -EPROTO;
    }

    void exchange(const int32_t* capture, int32_t* send) {
        Samples in{}, out{};
        for (unsigned i = 0; i < quantum; ++i)
            in[i] = floating(capture[i * INPUTS + 4]);
        auto& o = *owner;
        auto faults = o.faults;
        auto misses = o.presetMisses;
        o.exchange(in, out);
        if (faults != o.faults || failures != o.pluginFailures() || misses != o.presetMisses) {
            failures = o.pluginFailures();
            std::fprintf(stderr, OA_KEY " insert interrupted (queue faults=%llu processor failures=%llu "
                                 "late presets=%llu), stereo continues\n",
                         static_cast<unsigned long long>(o.faults),
                         static_cast<unsigned long long>(failures),
                         static_cast<unsigned long long>(o.presetMisses));
        }
        if (!control.tick(o.client.audio, uint32_t(o.connections), o.route.playing(), o.route.target())) {
            std::fprintf(stderr, OA_KEY " control connection failed, disabling insert in PCM worker\n");
            control.disconnect();
            o.drop();
            o.summary();
            owner.reset();
            return;
        }
        for (unsigned i = 0; i < quantum; ++i)
            send[i] = fixed(out[i]);
    }

public:
    DesktopSession(int controlFd, int readyFd) : ready(readyFd), control(controlFd) {}

    int period(const int32_t* capture, int32_t* mono, int32_t* monitor, unsigned lead) {
        if (int status = stop())
            return status;
        if (int status = stereo(capture, monitor, lead))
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
                std::fprintf(stderr, OA_KEY " desktop lag=%u frames lead=%u\n", lag, lead);
                if (!lag)
                    return -ENODATA;
                owner.emplace(lag, true);
                if (owner->listener < 0)
                    return -EADDRINUSE;
                if (send(ready, "R", 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1)
                    return -EPIPE;
            }
            if (owner)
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
