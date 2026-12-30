// SPDX-License-Identifier: GPL-2.0-only
// Real broker, sockets, fd transfers and processor queues. Synthetic PCM and
// supervisor. The monitor packet and dry capture must survive every period.
#include "live_session.h"
#include "insert.h"
#include <cstdlib>
#include <string>

using namespace oa;

static void check(bool result, int line = __builtin_LINE()) {
    if (!result) {
        std::fprintf(stderr, "live.cpp:%d failed\n", line);
        std::abort();
    }
}

using Message = std::array<uint32_t, 3>;
static int reply(int service, Message request, unsigned result = 0) {
    const bool load = request[0] == 1 && !result;
    Message answer{request[0] | 0x80000000u, request[1], result};
    iovec data{&answer, sizeof(answer)};
    alignas(cmsghdr) char control[CMSG_SPACE(sizeof(int))]{};
    msghdr msg{};
    msg.msg_iov = &data;
    msg.msg_iovlen = 1;
    int edits[2]{-1, -1};
    if (load) {
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, edits));
        msg.msg_control = control;
        msg.msg_controllen = sizeof(control);
        auto* c = CMSG_FIRSTHDR(&msg);
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof(int));
        std::memcpy(CMSG_DATA(c), edits, sizeof(int));
    }
    check(sendmsg(service, &msg, MSG_NOSIGNAL) == sizeof(answer));
    if (load)
        close(edits[0]);
    return edits[1];
}

static const Title& title(unsigned code) {
    for (const auto& t : liveTitles)
        if (t.code == code)
            return t;
    std::abort();
}

int main() {
    auto name = "test-live-" + std::to_string(getpid());
    check(!setenv(OA_ENV "_SESSION", name.c_str(), 1));
    check(!unsetenv(OA_ENV "_PEER_UID"));
    int service[2], ready[2], monitor[2], line[2];
    for (auto pair : {service, ready, monitor})
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair));
    check(!pipe(line));
    check(dup2(monitor[0], STDIN_FILENO) == STDIN_FILENO);
    check(dup2(line[1], STDOUT_FILENO) == STDOUT_FILENO);
    int32_t capture[quantum * INPUTS]{}, mono[quantum], packet[quantum * OUTPUTS]{};
    int32_t output[quantum * OUTPUTS], dry[quantum * 2];
    unsigned period = 0, lag = 3827;
    int32_t cable[Calibration::maxLag]{};
    bool muted = false;
    unsigned leakBus = 0;
    auto step = [&](LiveSession& session) {
        for (unsigned i = 0; i < quantum; ++i) {
            unsigned frame = period * quantum + i;
            capture[i * INPUTS] = frame;
            capture[i * INPUTS + 1] = -int(frame);
            capture[i * INPUTS + 4] = muted ? 0 : cable[frame % lag];
            if (leakBus)
                capture[i * INPUTS + leakBus] = -capture[i * INPUTS + 4];
        }
        check(send(monitor[1], packet, sizeof(packet), 0) == sizeof(packet));
        std::fill_n(mono, quantum, INT32_MAX);
        check(!session.period(capture, mono, output, 3321));
        oa_insert_start pull{};
        check(recv(monitor[1], &pull, sizeof(pull), MSG_TRUNC) == (period ? 8 : 16));
        check(pull.completed == period && pull.lead == (period ? 0u : 3321u));
        check(read(line[0], dry, sizeof(dry)) == sizeof(dry));
        for (unsigned i = 0; i < quantum; ++i) {
            check(dry[2 * i] == capture[i * INPUTS] && dry[2 * i + 1] == capture[i * INPUTS + 1]);
            cable[(period * quantum + i) % lag] = mono[i] / 2;
        }
        check(std::equal(std::begin(packet), std::end(packet), output));
        ++period;
    };
    auto silent = [&] { return std::all_of(std::begin(mono), std::end(mono), [](int x) { return !x; }); };
    auto cold = [&](LiveSession& session, char expected) {
        period = 0;
        check(session.start(name.c_str(), "1176,gray,bx20"));
        char result = 0;
        while (recv(ready[1], &result, 1, MSG_DONTWAIT) < 0) {
            check(errno == EAGAIN && period < 192);
            step(session);
            usleep(1000);
        }
        check(result == expected);
    };
    {
        int leak[2];
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, leak));
        {
            LiveSession failed(leak[0], ready[0]);
            capture[2] = INT32_MAX;
            cold(failed, 'D');
            char byte;
            check(recv(leak[1], &byte, 1, MSG_DONTWAIT) == 0);
            Connection client;
            check(!client.connect());
            step(failed);
            check(silent());
            capture[2] = 0;
        }
        close(leak[0]);
        close(leak[1]);
    }
    {
        LiveSession unsupported(service[0], ready[0]);
        check(!unsupported.start(name.c_str(), "reve"));
    }
    // Even a well-formed LOAD response with an edit socket is unusable
    // when it refers to a different generation. Also simulate a route
    // changing on LOAD, after a clean cold measurement. No ACTIVATE.
    for (unsigned bus : {0u, 3u, 10u}) {
        int stale[2];
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, stale));
        {
            LiveSession wrong(stale[0], ready[0]);
            cold(wrong, 'R');
            Connection host;
            check(host.connect());
            Insert insert;
            insert.follow(*host.audio, true);
            pollfd p{stale[1], POLLIN, 0};
            check(poll(&p, 1, 1000) == 1);
            Message request{};
            check(recv(stale[1], &request, sizeof(request), MSG_TRUNC) == sizeof(request));
            check(request == Message{1, 1, 0});
            leakBus = bus;
            int edits = reply(stale[1], {1, bus ? 1u : 2u, 0});
            bool pilot = false;
            for (int n = 0; host.audio->admission.load() != Admission::fault; ++n) {
                check(n < 1500);
                step(wrong);
                pilot |= !silent();
                for (auto sample : mono)
                    check(std::abs(sample) <= Calibration::amplitude / 64);
                usleep(200);
            }
            check(pilot == bool(bus));
            if (bus) {
                leakBus = 0;
                for (unsigned i = 0; i < quantum; ++i)
                    capture[i * INPUTS + bus] = 0;
            }
            check(recv(stale[1], &request, sizeof(request), 0) == 0);
            close(edits);
        }
        close(stale[0]);
        close(stale[1]);
    }
    LiveSession session(service[0], ready[0]);
    cold(session, 'R');
    packet[0] = INT32_MAX;
    packet[1] = INT32_MIN;
    capture[2] = INT32_MAX;

    auto until = [&](auto done) {
        for (unsigned i = 0; !done(); ++i) {
            check(i < 2000);
            step(session);
            usleep(200);
        }
    };
    auto command = [&](Message expected) {
        Message got{};
        until([&] {
            auto n = recv(service[1], &got, sizeof(got), MSG_DONTWAIT | MSG_TRUNC);
            if (n < 0 && errno == EAGAIN)
                return false;
            check(n == sizeof(got) && got == expected);
            return true;
        });
    };
    auto noCommand = [&] {
        Message msg{};
        check(recv(service[1], &msg, sizeof(msg), MSG_DONTWAIT) < 0 && errno == EAGAIN);
    };
    Connection first, next, abandoned;
    check(first.connect());
    for (int i = 0; i < 10; ++i) {
        step(session);
        check(silent());
        usleep(500);
    }
    noCommand(); // Activation alone (e.g. a scanner) is not a request.
    Insert processor;
    processor.follow(*first.audio, true);
    command({1, 1, 0});
    // Outlast the complete ring and PDC, with no pending program on V1.
    for (unsigned f = 0; f < (Queue::capacity + 4) * quantum; ++f) {
        check(processor.sample(.25f, {}) == (f < delay ? 0.f : .25f));
        if (f % quantum == quantum - 1) {
            step(session);
            check(silent());
        }
    }
    check(!first.audio->send.size() && !first.audio->run.load());
    int edits = reply(service[1], {1, 1, 0});
    for (unsigned i = 0; i < Calibration::maxLag + Calibration::first; i += quantum) {
        step(session);
        check(silent());
    }
    command({2, 1, 0});
    reply(service[1], {2, 1, 0});
    until([&] { return first.audio->admission.load() == Admission::ready; });
    check(next.connect(title(2)) && abandoned.connect());
    Insert queued, canceled;
    queued.follow(*next.audio, true);
    canceled.follow(*abandoned.audio, true);
    until([&] { return next.audio->admission.load() == Admission::busy; });
    queued.follow(*next.audio, false);
    check(queued.state() == busyDSP);
    abandoned.close();
    noCommand();
    auto play = [&](Connection& peer, Insert& plugin, unsigned seq, unsigned code, float x, float old) {
        plugin.follow(*peer.audio, false);
        for (unsigned f = 0; f < 2 * delay; f += quantum) {
            for (unsigned i = 0; i < quantum; ++i) {
                const float ramp = f == delay ? float(i + 1) / quantum : 1.f;
                check(plugin.sample(x, {}) == (f < delay ? old : x - ramp * x / 2));
            }
            step(session);
            uint32_t req[9]{};
            auto n = recv(edits, req, sizeof(req), MSG_DONTWAIT | MSG_TRUNC);
            if (n >= 0) {
                check(n == (code ? 36 : 32) && (!code || req[0] == code));
                auto* ticket = req + bool(code);
                check(ticket[0] == seq && ticket[1] && ticket[2]);
                uint32_t ack[]{ticket[0], ticket[1], ticket[2], 1, 0};
                check(send(edits, ack, sizeof(ack), 0) == sizeof(ack));
            }
        }
        check(plugin.state() == live);
        plugin.stop();
    };
    play(first, processor, 1, 0, .25f, .25f);
    for (unsigned i = 0; i < 40; ++i) {
        step(session);
        usleep(200);
    }
    noCommand(); // setProcessing(false) retains the same lease.
    first.close();
    command({3, 1, 0});
    check(silent());
    reply(service[1], {3, 1, 0});
    close(edits);
    command({1, 2, 2});
    lag = 4193; // Different title and a new non-period-aligned lag.
    edits = reply(service[1], {1, 2, 2});
    command({2, 2, 2});
    reply(service[1], {2, 2, 2});
    until([&] { return next.audio->admission.load() == Admission::ready; });
    play(next, queued, 2, 2, -.125f, 0.f);
    // A project closes with a control ticket in flight. Do not send
    // RELEASE, even after the audio drain, until that reply arrives.
    queued.follow(*next.audio, true);
    for (unsigned i = 0; i < quantum; ++i)
        queued.sample(0.f, {});
    step(session);
    uint32_t req[9]{};
    check(recv(edits, req, sizeof(req), MSG_DONTWAIT) == sizeof(req));
    check(req[0] == 2 && req[1] == 2 && req[2] == 2);
    queued.stop();
    next.close();
    for (unsigned i = 0; i < 50; ++i) {
        step(session);
        check(silent());
        usleep(200);
    }
    noCommand();
    uint32_t late[]{req[1], req[2], req[3], 1, 0};
    check(send(edits, late, sizeof(late), 0) == sizeof(late));
    command({3, 2, 2});
    reply(service[1], {3, 2, 2});
    close(edits);

    // Cancel while LOAD is pending. Never send ACTIVATE or a probe.
    check(first.connect());
    processor.follow(*first.audio, true);
    command({1, 3, 0});
    first.close();
    edits = reply(service[1], {1, 3, 0});
    command({3, 3, 0});
    reply(service[1], {3, 3, 0});
    close(edits);

    // A refused title and a missed probe each affect only that request.
    check(first.connect());
    processor.follow(*first.audio, true);
    command({1, 4, 0});
    reply(service[1], {1, 4, 0}, 1);
    until([&] { return first.audio->admission.load() == Admission::denied; });
    first.close();
    check(first.connect());
    processor.follow(*first.audio, true);
    command({1, 5, 0});
    muted = true;
    edits = reply(service[1], {1, 5, 0});
    command({3, 5, 0});
    reply(service[1], {3, 5, 0});
    until([&] { return first.audio->admission.load() == Admission::fault; });
    close(edits);
    first.close();
    muted = false;

    check(first.connect(title(9)));
    processor.follow(*first.audio, true);
    command({1, 6, 9});
    edits = reply(service[1], {1, 6, 9});
    command({2, 6, 9});
    check(send(edits, "W", 1, 0) == 1);
    auto start = period;
    char byte;
    until([&] { return recv(edits, &byte, 1, MSG_DONTWAIT) == 1; });
    check(byte == 'Q' && (period - start) * quantum >= lag + rate / 2);
    reply(service[1], {2, 6, 9});
    until([&] { return first.audio->admission.load() == Admission::ready; });
    close(service[1]); // Supervisor quiesce permanently isolates the slot.
    close(edits);
    until([&] { return first.audio->admission.load() == Admission::fault; });
    processor.follow(*first.audio, false);
    check(processor.state() == faultDSP);
    for (unsigned i = 0; i < 50; ++i) {
        step(session);
        check(silent());
    }
}
