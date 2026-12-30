// SPDX-License-Identifier: GPL-2.0-only
// In-process bridge and synthetic Virtual 1 return. No ALSA or PipeWire.
#include "desktop_session.h"
#include "insert.h"
#include <cstdlib>
#include <fcntl.h>
#include <string>
#include <thread>

using namespace oa;

static void check(bool result, int line = __builtin_LINE()) {
    if (!result) {
        std::fprintf(stderr, OA_KEY " desktop.cpp:%d failed\n", line);
        std::abort();
    }
}

// Run the actual period handoff on a deterministic clock. Keep all other
// socket tests on the system clock so a slow CI host cannot hide a reset
// of the MON deadline after a blocked LINE write.
static uint64_t fakeNow;
static int drainLine = -1;
extern "C" int __real_clock_gettime(clockid_t, timespec*);
extern "C" int __real_ppoll(pollfd*, nfds_t, const timespec*, const sigset_t*);

extern "C" int __wrap_clock_gettime(clockid_t clock, timespec* t) {
    if (!fakeNow || clock != CLOCK_MONOTONIC)
        return __real_clock_gettime(clock, t);
    *t = timespec{time_t(fakeNow / 1000000000), long(fakeNow % 1000000000)};
    return 0;
}

extern "C" int __wrap_ppoll(pollfd* fds, nfds_t n, const timespec* timeout, const sigset_t* mask) {
    if (fakeNow) {
        check(n == 2 && timeout && timeout->tv_sec == 0);
        if (fds[1].events == POLLOUT) {
            check(timeout->tv_nsec == 64000000 && drainLine >= 0);
            char page[4096];
            const auto capacity = fcntl(drainLine, F_GETPIPE_SZ);
            check(capacity > 0);
            for (int drained = 0; drained < capacity; drained += sizeof(page))
                check(read(drainLine, page, sizeof(page)) == sizeof(page));
            fakeNow += 40000000;
        } else {
            check(fds[1].events == POLLIN);
            if (drainLine >= 0) {
                check(timeout->tv_nsec == 24000000);
                return 0;
            }
            check(timeout->tv_nsec == 64000000);
            fakeNow += 35083674;
        }
    }
    return __real_ppoll(fds, n, timeout, mask);
}

static void pullBudget() {
    // At nominal alignment one capture period has already elapsed.
    // The final submission guard reserves a second one. A blocked LINE
    // and a late MON consume a single budget at the measured queue.
    constexpr uint64_t start = 1000000000, late = 35083674;
    auto window = [](unsigned lead) {
        return oa_playback_window{lead, oa_insert_pull_lead(lead), start};
    };
    auto low = window(2048), high = window(3584);
    check(remainingNs(low, start) == 32000000);
    check(remainingNs(low, start + 31999999) == 1);
    check(!remainingNs(low, start + late));
    check(!remainingNs(window(2196), start + late));
    check(remainingNs(window(2197), start + late) > 0);
    check(remainingNs(high, start + late) == 64000000 - late);
    check(!remainingNs(high, start + 64000000));
    high.queued = low.queued;  // late capture wake
    check(remainingNs(high, start + 8000000) == 24000000);
    check(!remainingNs(high, start + 32000000));
    high.queued = DESKTOP_FRAMES;
    check(!remainingNs(high, start));
    high.queued = 0;
    check(!remainingNs(high, start));
}

int main() {
    pullBudget();
    // Private abstract address, even when run inside a desktop environment.
    auto name = "test-desktop-" + std::to_string(getpid());
    check(!setenv(OA_ENV "_SESSION", name.c_str(), 1));
    check(!unsetenv(OA_ENV "_PEER_UID"));
    int control[2], ready[2], monitor[2], line[2];
    for (auto pair : {control, ready, monitor})
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair));
    check(!pipe(line));
    check(dup2(monitor[0], STDIN_FILENO) == STDIN_FILENO);
    check(dup2(line[1], STDOUT_FILENO) == STDOUT_FILENO);

    check(!oa_insert_pull_lead(2047) && !oa_insert_pull_lead(3585));
    check(oa_insert_pull_lead(2048) == 1792 && oa_insert_pull_lead(3584) == 3328);
    constexpr unsigned lag = 3827;
    Calibration ref;
    int32_t captured[quantum * INPUTS]{}, mono[quantum]{}, packet[quantum * OUTPUTS]{};
    int32_t output[quantum * OUTPUTS], dry[quantum * 2];
    // With only the guard left, never wait for a missing packet or
    // manufacture another period. An already available short packet
    // is still a protocol error. Neither path advances the timeline.
    for (bool shortPacket : {false, true}) {
        DesktopSession late(control[0], ready[0]);
        if (shortPacket)
            check(send(monitor[1], packet, 1, 0) == 1);
        check(late.period(captured, mono, output, {3321, quantum, oa_monotonic_ns()})
              == (shortPacket ? -EPROTO : -ETIMEDOUT));
        oa_insert_start start{};
        check(recv(monitor[1], &start, sizeof(start), MSG_TRUNC) == sizeof(start));
        check(!start.completed && start.lead == 3321);
        check(read(line[0], dry, sizeof(dry)) == sizeof(dry));
    }
    for (bool blocked : {false, true}) {
        DesktopSession playback(control[0], ready[0]);
        int flags = fcntl(STDOUT_FILENO, F_GETFL);
        size_t filled = 0;
        if (blocked) {
            drainLine = line[0];
            check(fcntl(STDOUT_FILENO, F_SETFL, flags | O_NONBLOCK) == 0);
            char page[4096]{};
            while (write(STDOUT_FILENO, page, sizeof(page)) == sizeof(page))
                filled += sizeof(page);
            check(errno == EAGAIN && filled >= sizeof(page));
            check(filled == size_t(fcntl(drainLine, F_GETPIPE_SZ)));
        } else {
            check(send(monitor[1], packet, sizeof(packet), 0) == sizeof(packet));
        }
        fakeNow = 5000000000;
        int result = playback.period(captured, mono, output, {3584, 3328, fakeNow});
        check(result == (blocked ? -ETIMEDOUT : 0));
        check(fakeNow == 5000000000 + (blocked ? 40000000 : 35083674));
        fakeNow = 0;
        drainLine = -1;
        check(fcntl(STDOUT_FILENO, F_SETFL, flags) == 0);
        oa_insert_start start{};
        check(recv(monitor[1], &start, sizeof(start), MSG_TRUNC) == sizeof(start));
        check(!start.completed && start.lead == 3584);
        check(read(line[0], dry, sizeof(dry)) == sizeof(dry));
    }
    DesktopSession session(control[0], ready[0]);
    uint64_t period = 0;
    int32_t cable[lag]{};
    int32_t tail = 0;
    bool program = false;
    auto step = [&](DesktopSession& s, int expected = 0) {
        for (unsigned i = 0; i < quantum; ++i) {
            unsigned frame = period * quantum + i;
            captured[i * INPUTS] = frame;
            captured[i * INPUTS + 1] = -int(frame);
            captured[i * INPUTS + 4] = tail ? tail : cable[frame % lag];
            captured[i * INPUTS + 8] = 123456;
        }
        check(send(monitor[1], packet, sizeof(packet), 0) == sizeof(packet));
        std::fill_n(mono, quantum, 0);
        check(s.period(captured, mono, output, {3321, 3065, oa_monotonic_ns()}) == expected);
        oa_insert_start pull{};
        auto size = recv(monitor[1], &pull, sizeof(pull), MSG_TRUNC);
        check(size == (period ? 8 : 16) && pull.completed == period);
        check(pull.lead == (period ? 0u : 3321u));
        if (!period)
            check(oa_insert_pull_lead(pull.lead) + 512 + 128 == 3705);
        check(read(line[0], dry, sizeof(dry)) == sizeof(dry));
        for (unsigned i = 0; i < quantum; ++i) {
            check(dry[2 * i] == captured[i * INPUTS] && dry[2 * i + 1] == captured[i * INPUTS + 1]);
            auto frame = period * quantum + i;
            if (!program)
                check(mono[i] == ref.stimulus(frame));
            cable[frame % lag] = mono[i] / 2;
        }
        check(std::equal(std::begin(packet), std::end(packet), output));
        ++period;
    };
    {
        DesktopSession early(control[0], ready[0]);
        step(early);
        check(send(ready[1], "S", 1, 0) == 1 && early.period(captured, mono, output, {3321, 3065, oa_monotonic_ns()}) == 1);
        period = 0;
        DesktopSession leak(control[0], ready[0]);
        captured[2] = INT32_MAX;
        step(leak, -ERANGE);
        captured[2] = 0;
        period = 0;
    }
    char reply;
    auto calibrate = [&](DesktopSession& s) {
        period = 0;
        tail = 0;
        while (period * quantum < ref.frames)
            step(s);
        check(recv(ready[1], &reply, 1, MSG_DONTWAIT) < 0 && errno == EAGAIN);
        step(s);
        check(recv(ready[1], &reply, 1, MSG_DONTWAIT) == 1 && reply == 'R');
    };
    if constexpr (reverb) {
        for (int length : {2, 1}) {
            int other[2];
            check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, other));
            DesktopSession refused(other[0], ready[0]);
            calibrate(refused);
            check(send(other[1], "WW", length, 0) == length);
            step(refused);
            if (length == 1) {
                tail = 9 * 256; // One 24-bit count over the peak limit.
                for (unsigned f = 0; f < rate * 10; f += quantum) {
                    check(recv(other[1], &reply, 1, MSG_DONTWAIT) < 0 && errno == EAGAIN);
                    step(refused);
                }
            }
            check(!recv(other[1], &reply, 1, MSG_DONTWAIT));
            step(refused); // Stereo survives both failures.
            close(other[0]);
            close(other[1]);
        }
    }
    calibrate(session);
    packet[0] = INT32_MIN;
    packet[1] = INT32_MAX;
    captured[2] = INT32_MAX; // MON no longer needs to be silent.
    Connection processor;
    if constexpr (reverb) {
        auto noAck = [&] {
            check(recv(control[1], &reply, 1, MSG_DONTWAIT) < 0 && errno == EAGAIN);
        };
        for (unsigned i = 0; i < rate; i += quantum)
            step(session);
        check(!processor.connect()); // No listener while still dry.
        noAck();
        check(send(control[1], "W", 1, 0) == 1);
        step(session);
        constexpr unsigned span = (rate / 2 + quantum - 1) / quantum;
        for (unsigned i = 1; i < (lag + quantum - 1) / quantum + span; ++i)
            step(session);
        noAck();
        tail = -9 * 256;
        step(session); // Late negative excursion restarts the full window.
        tail = 8 * 256;
        for (unsigned i = 1; i < span; ++i)
            step(session);
        noAck();
        step(session);
        check(recv(control[1], &reply, 1, MSG_DONTWAIT) == 1 && reply == 'Q');
        tail = 0;
    }
    auto connectHost = [&] {
        std::atomic<bool> connected{false};
        std::thread client([&] {
            check(processor.connect());
            connected.store(true);
        });
        while (!connected.load()) {
            step(session);
            usleep(1000);
        }
        client.join();
    };
    connectHost();
    auto answer = [&] {
        uint32_t req[8 + bool(classCode)];
        auto n = recv(control[1], req, sizeof(req), MSG_DONTWAIT | MSG_TRUNC);
        if (n >= 0) {
            check(n == sizeof(req) && (!classCode || req[0] == classCode));
            auto* ticket = req + bool(classCode);
            uint32_t ack[]{ticket[0], ticket[1], ticket[2], 1, 0};
            check(send(control[1], ack, sizeof(ack), 0) == sizeof(ack));
        }
    };
    // A synthetic half-gain return must reach the host precisely at PDC,
    // with an unmodified monitor packet and independent dry capture.
    program = true;
    Insert plugin;
    plugin.start(processor.audio);
    for (unsigned frame = 0; frame < 2 * delay; frame += quantum) {
        for (unsigned i = 0; i < quantum; ++i) {
            float x = float(frame + i + 1) / 32768;
            float y = frame < delay ? 0.f : float(frame + i + 1 - delay) / 65536;
            check(plugin.sample(x, {}) == y);
        }
        step(session);
        answer();
    }
    plugin.stop();
    program = false;
    if constexpr (reverb) {
        // A graph restart keeps the socket. Its long tail must reach
        // the real-time bounce even after several seconds of silence.
        tail = 1 << 29;
        plugin.start(processor.audio);
        for (unsigned frame = 0; frame < 5 * rate; frame += quantum) {
            for (unsigned i = 0; i < quantum; ++i)
                check(plugin.sample(0.f, {}) == (frame < delay ? 0.f : .25f));
            step(session);
            answer();
        }
        plugin.stop();
    }
    // Closing a project retires only that endpoint, even if an old
    // meter reply is still in flight. The next project can reuse run 1.
    processor.close();
    step(session);
    connectHost();
    check(processor.audio->online.load() && !processor.audio->failed.load());
    if constexpr (reverb) {
        Insert reopened;
        reopened.start(processor.audio);
        // Immediate sound during the old tail cannot be shifted or mixed.
        for (unsigned frame = 0; frame < 2 * delay; frame += quantum) {
            for (unsigned i = 0; i < quantum; ++i)
                check(reopened.sample(.25f, {}) == 0.f);
            step(session);
        }
        check(reopened.state() == presetMiss && !processor.audio->pluginFailures.load());
        reopened.stop();
        reopened.start(processor.audio);
        // A fresh run with leading silence keeps the normal delay. The
        // old tail continues for a second, then the return goes quiet.
        constexpr unsigned first = 400 * quantum;
        for (unsigned frame = 0; frame < first + 2 * delay; frame += quantum) {
            if (frame >= rate)
                tail = 0;
            program = frame >= first;
            for (unsigned i = 0; i < quantum; ++i)
                check(reopened.sample(program ? .25f : 0.f, {}) ==
                      (frame < first + delay ? 0.f : .125f));
            step(session);
            answer();
        }
        check(reopened.state() == live && !processor.audio->pluginFailures.load());
        reopened.stop();
        program = false;
        processor.close();
        for (unsigned frame = 0; frame < rate; frame += quantum)
            step(session);
        connectHost();
    }
    // A bad index interrupts just this run. A broken control socket
    // disables the insert altogether. Both leave MON and LINE working.
    processor.audio->run.store(1);
    Block bad{1, 7, {}, {}};
    check(processor.audio->send.push(bad));
    step(session);
    check(processor.audio->failed.load() == 1);
    close(control[1]);
    processor.audio->run.store(2);
    Block next{2, 0, {}, {1, {}}};
    check(processor.audio->send.push(next));
    step(session);
    check(!processor.audio->online.load());
    step(session);
    check(send(ready[1], "S", 1, 0) == 1 && session.period(captured, mono, output, {3321, 3065, oa_monotonic_ns()}) == 1);
    session.finish(0);
}
