// SPDX-License-Identifier: GPL-2.0-only
// In-process bridge and synthetic Virtual 1 return. No ALSA or PipeWire.
#include "desktop_session.h"
#include "insert.h"
#include <cstdlib>
#include <string>
#include <thread>

using namespace oa;

static void check(bool result) {
    if (!result)
        std::abort();
}

int main() {
    // Private abstract address, even when run inside a desktop environment.
    auto name = "test-desktop-" + std::to_string(getpid());
    check(!setenv("OPEN_APOLLO_1176_SESSION", name.c_str(), 1));
    check(!unsetenv("OPEN_APOLLO_1176_PEER_UID"));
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
    DesktopSession session(control[0], ready[0]);
    uint64_t period = 0;
    int32_t cable[lag]{};
    bool program = false;
    auto step = [&](DesktopSession& s, int expected = 0) {
        for (unsigned i = 0; i < quantum; ++i) {
            unsigned frame = period * quantum + i;
            captured[i * INPUTS] = frame;
            captured[i * INPUTS + 1] = -int(frame);
            captured[i * INPUTS + 4] = cable[frame % lag];
            captured[i * INPUTS + 8] = 123456;
        }
        check(send(monitor[1], packet, sizeof(packet), 0) == sizeof(packet));
        std::fill_n(mono, quantum, 0);
        check(s.period(captured, mono, output, 3321) == expected);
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
        check(send(ready[1], "S", 1, 0) == 1 && early.period(captured, mono, output, 3321) == 1);
        period = 0;
        DesktopSession leak(control[0], ready[0]);
        captured[2] = INT32_MAX;
        step(leak, -ERANGE);
        captured[2] = 0;
        period = 0;
    }
    char reply;
    while (period * quantum < ref.frames)
        step(session);
    check(recv(ready[1], &reply, 1, MSG_DONTWAIT) < 0 && errno == EAGAIN);
    step(session);
    check(recv(ready[1], &reply, 1, MSG_DONTWAIT) == 1 && reply == 'R');
    packet[0] = INT32_MIN;
    packet[1] = INT32_MAX;
    captured[2] = INT32_MAX; // MON no longer needs to be silent.
    Connection processor;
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
        uint32_t req[8];
        auto n = recv(control[1], req, sizeof(req), MSG_DONTWAIT | MSG_TRUNC);
        if (n >= 0) {
            check(n == sizeof(req));
            uint32_t ack[]{req[0], req[1], req[2], 1, 0};
            check(send(control[1], ack, sizeof(ack), 0) == sizeof(ack));
        }
    }
    plugin.stop();
    program = false;
    // Closing a project retires only that endpoint, even if an old
    // meter reply is still in flight. The next project can reuse run 1.
    processor.close();
    step(session);
    connectHost();
    check(processor.audio->online.load() && !processor.audio->failed.load());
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
    check(send(ready[1], "S", 1, 0) == 1 && session.period(captured, mono, output, 3321) == 1);
    session.finish(0);
}
