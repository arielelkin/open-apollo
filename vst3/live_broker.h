// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "calibration.h"
#include <cstdio>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <poll.h>
#include <sched.h>
#include <string_view>
#include <sys/socket.h>
#include <thread>
#include <unistd.h>

namespace oa {

inline constexpr Title liveTitles[] = {
    compiledTitle,
#include "live_titles.inc"
};

// Keep the measurement out of the mix even when the desktop has music
// playing. The owner checks the command state of the Virtual send first.
// Check the returned MON and AUX buses for the two marker bursts as well.
// This detects leakage distinguishable above other audio on those buses.
struct LiveProbe : Calibration {
    static_assert(maxLag % quantum == 0 && frames % quantum == 0);
    static constexpr unsigned returns[] = {2, 3, 10, 11, 12, 13};
    std::array<std::array<float, frames>, std::size(returns)> buses{};

    int32_t sample(unsigned index, const int32_t* input) {
        captured[index] = floating(input[4]);
        for (size_t i = 0; i < buses.size(); ++i)
            buses[i][index] = floating(input[returns[i]]);
        // 2048 signed 24-bit counts (-72.25 dBFS) before the effect.
        return stimulus(index) / 64;
    }

    bool leaked() const {
        for (const auto& bus : buses) {
            if (std::none_of(bus.begin(), bus.end(), [](float x) { return std::abs(x) > 1e-5f; }))
                continue;
            auto lag = match(first, bus.data());
            if (lag && lag == match(second, bus.data()))
                return true;
        }
        return false;
    }
};

// Exactly one writer per field while a lease is published. Only the PCM
// thread touches the Route. Only the broker changes bindings, after observing
// drained. A disconnected peer remains mapped until the PCM has let go.
struct LiveSlot {
    enum Phase { cold, idle, probe, captured, measured, quiet, settled, play, drain, drained, failed };
    LiveProbe calibration;
    std::atomic<char> startup{0};
    unsigned lag = 0;
    std::atomic<Phase> phase{cold};
    Channel* client = nullptr;
    const Title* title = nullptr;
    uint32_t sequence = 0;
    int edits = -1;
    void complete(Phase from, Phase to) {
        phase.compare_exchange_strong(from, to);
    }
};
static_assert(std::atomic<LiveSlot::Phase>::is_always_lock_free);

class LiveBroker {
    struct Listener {
        const Title* title = nullptr;
        int fd = -1;
        ~Listener() { if (fd >= 0) ::close(fd); }
    } listeners[std::size(liveTitles)];
    struct Peer {
        Connection link;
        const Title* title = nullptr;
        uint64_t order = 0;
        bool attempted = false;
    } peers[16];
    uint64_t next = 0;
    Peer* active = nullptr;
    LiveSlot& slot;
    const int service;
    std::atomic<bool> stopping{false};
    std::thread thread;
    enum Op : uint32_t { load = 1, activate = 2, release = 3 };
    struct Packet { uint32_t op, seq, value; };
    static_assert(sizeof(Packet) == 12);

    // Check lifetime even while the owner is authorizing an effect. A
    // pending client owns no DSP and can disappear at any time.
    Peer* pollClients() {
        Peer* first = nullptr;
        for (auto& peer : peers) {
            if (&peer == active || !peer.link.audio)
                continue;
            if (peer.link.gone()) {
                peer.link.close();
                continue;
            }
            auto& channel = *peer.link.audio;
            if (peer.attempted || !channel.demand.load())
                continue;
            if (!peer.order)
                peer.order = ++next;
            if (active || first)
                channel.admission.store(Admission::busy);
            if (!first || peer.order < first->order)
                first = &peer;
        }
        return first;
    }

    bool disconnected() const { return active->link.gone(); }

    bool serviceOpen() const {
        pollfd p{service, 0, 0};
        return !stopping.load() && poll(&p, 1, 0) == 0;
    }

    // One command in flight. All socket waits are on this thread. Keep
    // polling for demand and cancellation independently of DSP response time.
    bool wait(Peer** first = nullptr) {
        if (stopping.load() || slot.phase.load() == LiveSlot::failed)
            return false;
        auto* candidate = pollClients();
        if (first)
            *first = candidate;
        // Use one wait for all installed titles. An idle Console needn't
        // attempt accept on every socket a few hundred times per second.
        pollfd fds[1 + std::size(listeners)]{{service, POLLIN, 0}};
        size_t count = 1;
        if (std::any_of(std::begin(peers), std::end(peers), [](const Peer& p) { return !p.link.audio; })) {
            for (auto& listener : listeners) {
                if (listener.fd < 0)
                    break;
                fds[count++] = {listener.fd, POLLIN, 0};
            }
        }
        const int result = poll(fds, count, first ? (candidate ? 0 : 20) : 2);
        if (stopping.load() || (result < 0 && errno != EINTR) ||
            (fds[0].revents & (POLLERR | POLLHUP | POLLNVAL)))
            return false;
        for (size_t i = 1; i < count; ++i) {
            if (!(fds[i].revents & POLLIN))
                continue;
            auto& listener = listeners[i - 1];
            for (auto& peer : peers) {
                if (peer.link.audio)
                    continue;
                if (peer.link.offer(listener.fd, listener.title)) {
                    peer.title = listener.title;
                    peer.order = 0;
                    peer.attempted = false;
                }
                break;
            }
        }
        return true;
    }

    int response(Op op) {
        Packet reply{};
        iovec data{&reply, sizeof(reply)};
        alignas(cmsghdr) char control[CMSG_SPACE(sizeof(int))]{};
        msghdr msg{};
        msg.msg_iov = &data;
        msg.msg_iovlen = 1;
        msg.msg_control = control;
        msg.msg_controllen = sizeof(control);
        auto n = recvmsg(service, &msg, MSG_DONTWAIT | MSG_TRUNC | MSG_CMSG_CLOEXEC);
        if (n < 0 && (errno == EAGAIN || errno == EINTR))
            return -1;
        if (n < 0)
            return 2;
        int fd = -1;
        bool valid = n == sizeof(reply) && !(msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC)) &&
                     reply.op == (op | 0x80000000u) && reply.seq == slot.sequence;
        for (auto* c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
            if (c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS) {
                valid = false;
                continue;
            }
            for (size_t i = 0; i + sizeof(fd) <= c->cmsg_len - CMSG_LEN(0); i += sizeof(fd)) {
                int received;
                std::memcpy(&received, CMSG_DATA(c) + i, sizeof(received));
                if (fd < 0)
                    fd = received;
                else {
                    ::close(received);
                    valid = false;
                }
            }
        }
        if (fd >= 0) {
            int type = 0, domain = 0;
            socklen_t len = sizeof(type);
            if (!valid || op != load || reply.value ||
                getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &len) || type != SOCK_SEQPACKET ||
                getsockopt(fd, SOL_SOCKET, SO_DOMAIN, &domain, &len) || domain != AF_UNIX) {
                ::close(fd);
                return 2;
            }
            slot.edits = fd;
            return 0;
        }
        if (!valid || (op == load && reply.value != 1) || (op != load && reply.value))
            return 2;
        return int(reply.value);
    }

    int transact(Op op) {
        using namespace std::chrono;
        const Packet request{op, slot.sequence, slot.title->code};
        if (!serviceOpen() || send(service, &request, sizeof(request), MSG_NOSIGNAL | MSG_DONTWAIT) != sizeof(request))
            return 2;
        auto deadline = steady_clock::now() + seconds(30);
        bool wet = op == activate && slot.title->spring;
        while (wait() && steady_clock::now() < deadline) {
            if (wet && slot.phase.load() == LiveSlot::measured) {
                char command;
                auto n = recv(slot.edits, &command, 1, MSG_DONTWAIT | MSG_TRUNC);
                if (n == 1 && command == 'W')
                    slot.phase.store(LiveSlot::quiet);
                else if (n >= 0 || (errno != EAGAIN && errno != EINTR))
                    return 2;
            }
            if (wet && slot.phase.load() == LiveSlot::settled) {
                if (send(slot.edits, "Q", 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1)
                    return 2;
                wet = false;
            }
            int result = response(op);
            if (result >= 0)
                return wet ? 2 : result;
        }
        return 2;
    }

    bool measure() {
        slot.lag = slot.calibration.measure();
        std::fprintf(stderr, "live seq=%u class=%u lag=%u frames\n", slot.sequence,
                     slot.title ? slot.title->code : 0, slot.lag);
        return slot.lag != 0;
    }

    bool isolated() const {
        if (!slot.calibration.leaked())
            return true;
        std::fprintf(stderr, "live seq=%u marker on MON or AUX return, insert disabled\n", slot.sequence);
        return false;
    }

    bool lease() {
        if (disconnected())
            return true;
        active->attempted = true;
        auto& channel = *active->link.audio;
        channel.admission.store(Admission::loading);
        slot.client = &channel;
        slot.title = active->title;
        if (++slot.sequence == 0)
            return false;
        int result = transact(load);
        if (result == 1) {
            channel.admission.store(Admission::denied);
            return true;
        }
        if (result)
            return false;
        slot.lag = 0;
        if (!disconnected()) {
            slot.phase.store(LiveSlot::probe);
            while (slot.phase.load() == LiveSlot::probe && !disconnected())
                if (!wait())
                    return false;
            if (slot.phase.load() == LiveSlot::captured && !isolated())
                return false;
            if (slot.phase.load() == LiveSlot::captured && !disconnected() && measure() && !disconnected()) {
                slot.phase.store(LiveSlot::measured);
                if (transact(activate))
                    return false;
                if (!disconnected()) {
                    slot.phase.store(LiveSlot::play);
                    while (!disconnected())
                        if (!wait())
                            return false;
                }
            }
        }
        // No ACTIVATE on failed calibration or cancellation. A successful
        // LOAD still needs a fenced RELEASE, including canceled probes.
        channel.online.store(0);
        auto phase = slot.phase.load();
        do {
            if (phase == LiveSlot::failed)
                return false;
        } while (!slot.phase.compare_exchange_weak(phase, LiveSlot::drain));
        while (slot.phase.load() != LiveSlot::drained)
            if (!wait())
                return false;
        if (transact(release))
            return false;
        ::close(slot.edits);
        slot.edits = -1;
        slot.phase.store(LiveSlot::idle);
        // The only surviving client on this path had an unmeasurable
        // return. Keep it dry without treating that as a license denial.
        channel.admission.store(Admission::fault);
        return true;
    }

    void serve() {
        // Never run correlation, allocation or lifecycle RPCs at the
        // realtime priority of a launching audio worker.
        sched_param normal{};
        if (sched_setscheduler(0, SCHED_OTHER, &normal) < 0)
            slot.phase.store(LiveSlot::failed);
        while (slot.phase.load() == LiveSlot::cold && wait()) {}
        if (slot.phase.load() == LiveSlot::captured && isolated() && measure() && serviceOpen()) {
            slot.phase.store(LiveSlot::idle);
            slot.startup.store('R');
        }
        while (slot.phase.load() == LiveSlot::idle && wait(&active)) {
            if (!active)
                continue;
            if (!lease())
                break;
            active = nullptr;
        }
        // An ambiguous operation or owner shutdown permanently closes the
        // insert path for this PCM lifetime. Stereo keeps its own clock.
        slot.phase.store(LiveSlot::failed);
        for (auto& p : peers) {
            if (p.link.audio) {
                p.link.audio->admission.store(Admission::fault);
                p.link.audio->online.store(0);
            }
        }
        if (slot.edits >= 0)
            shutdown(slot.edits, SHUT_RDWR);
        shutdown(service, SHUT_RDWR);
        for (auto& listener : listeners) {
            if (listener.fd >= 0)
                ::close(listener.fd);
            listener.fd = -1;
        }
        slot.startup.store('D');
    }

public:
    LiveBroker(int service, LiveSlot& slot) : slot(slot), service(service) {}
    bool start(const char* session, const char* keys) {
        if (!session || !keys || !*keys)
            return false;
        std::string_view list(keys);
        size_t used = 0;
        for (;;) {
            auto pos = list.find(',');
            auto key = list.substr(0, pos);
            const Title* chosen = nullptr;
            for (const auto& spec : liveTitles)
                if (key == spec.key)
                    chosen = &spec;
            if (!chosen || used == std::size(listeners))
                return false;
            auto& entry = listeners[used++];
            entry.title = chosen;
            entry.fd = listenLive(*chosen, session);
            if (entry.fd < 0)
                return false;
            if (pos == list.npos)
                break;
            list.remove_prefix(pos + 1);
        }
        thread = std::thread(&LiveBroker::serve, this);
        return true;
    }
    ~LiveBroker() {
        stopping.store(true);
        if (thread.joinable())
            thread.join();
        if (slot.edits >= 0)
            ::close(slot.edits);
    }
};
} // namespace oa
