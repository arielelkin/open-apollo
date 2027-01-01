// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "calibration.h"
#include "virtual_pcm.h"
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
// Look for both marker bursts on MON, AUX and the other Virtual returns.
// This detects leakage distinguishable above other audio on those buses.
struct LiveProbe : Calibration {
    static_assert(maxLag % quantum == 0 && frames % quantum == 0);
    static constexpr unsigned returns[] = {2, 3, 10, 11, 12, 13};
    std::array<std::array<float, frames>, std::size(returns) + OA_MAX_VIRTUAL_LANES - 1> buses{};
    unsigned lane = 0, lanes = 1;

    int32_t sample(unsigned index, const int32_t* input) {
        captured[index] = floating(input[4 + lane]);
        for (size_t i = 0; i < std::size(returns); ++i)
            buses[i][index] = floating(input[returns[i]]);
        size_t bus = std::size(returns);
        for (unsigned peer = 0; peer < lanes; ++peer)
            if (peer != lane)
                buses[bus++][index] = floating(input[4 + peer]);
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
    enum Phase { cold, idle, probe, captured, measured, quiet, settled, play, drain, drained, held, failed };
    LiveProbe calibration;
    unsigned lag = 0;
    std::atomic<Phase> phase{idle};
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
        // Only a confirmed capacity refusal can wait for a RELEASE. Never
        // infer permission to retry from the client's writable mapping.
        bool awaitingRelease = false;
        Admission nextAdmission = Admission::waiting;

        bool leaving() const {
            return link.audio->lifetime.load() != Lifetime::attached || link.gone();
        }

        // Only for nonowners. Both endpoints have stopped using these
        // queues, including the PCM drain and its final outstanding edit.
        void acknowledge() {
            auto& channel = *link.audio;
            if (channel.demand.load() || channel.run.load()) {
                nextAdmission = Admission::fault;
                channel.admission.store(Admission::fault);
                return;
            }
            order = 0;
            channel.send.read.store(channel.send.written.load());
            channel.reply.read.store(channel.reply.written.load());
            channel.failed.store(0);
            channel.pluginFailures.store(0);
            channel.missedRevision.store(0);
            channel.controls.enabled.store(0);
            channel.controls.confirmed.store(0);
            channel.controls.needle.store(noNeedle);
            channel.controls.missedRun.store(0);
            if (nextAdmission == Admission::waiting) {
                channel.limitation.store(Limit::none);
                channel.online.store(Channel::connected);
            }
            channel.admission.store(nextAdmission);
            channel.lifetime.store(Lifetime::released);
        }
    } peers[16];
    uint64_t next = 0;
    std::array<Peer*, OA_MAX_VIRTUAL_LANES> owners{};
    LiveSlot* slots;
    const unsigned lanes;
    uint32_t sequence = 0;
    std::atomic<unsigned> servicing{0};
    std::atomic<char> startup{0};
    const int service;
    const bool loadStatus;
    static constexpr uint32_t reportCapacity = 1u << 30;
    std::atomic<bool> stopping{false};
    std::thread thread;
    enum Op : uint32_t { load = 1, activate = 2, release = 3, inputLoad = 4, inputRelease = 5,
                         inputSet = 6, inputMeter = 7, inputCheck = 8 };
    static constexpr uint32_t confirmed = 0x10000000;
    struct Packet { uint32_t op, seq, value; };
    static_assert(sizeof(Packet) == 12);

    // Physical strips share the owner's generations and budget, but never
    // a Virtual channel, PCM pilot, or processor connection.
    struct Input {
        uint32_t codes, generation, count;
        unsigned code(unsigned position) const { return (codes >> (7 * position)) & 127; }
    } inputs[2]{};
    pollfd console;
    uint32_t inputTicket = 0;
    // Mono Precision time effects require the entire budget. Admission
    // starts on an empty Virtual 1 and remains exclusive through RELEASE.
    unsigned capacity(const Title& title) const {
        if (!title.stereo && title.precisionTimeEffect())
            return lanes;
        return title.stereo ? 2 : 1;
    }

    unsigned capacity(const Input& strip) const {
        // Diagnostic Rev E, Channel and Precision inserts (103..112)
        // are single effects but require the entire session.
        return strip.codes >= 103 && strip.codes <= 112 ? lanes : strip.count;
    }

    unsigned usedCapacity() const {
        unsigned count = 0;
        for (auto* peer : owners)
            if (peer)
                count += capacity(*peer->title);
        for (auto& strip : inputs)
            count += capacity(strip);
        return count;
    }

    bool occupied() const {
        return std::any_of(owners.begin(), owners.end(), [](const Peer* p) { return p; });
    }

    // Only the first channel owns the connection, tickets and lifetime.
    // Keep an aligned pair together and pack mono work into half-used pairs
    // first. Never move a processor that's already playing.
    struct Placement { unsigned lane; Limit reason; };
    Placement placement(const Peer& peer) const {
        const auto& title = *peer.title;
        // A physical strip can exhaust DSP capacity even when an aligned
        // Virtual pair is available. Check the channel layout separately.
        auto available = [&](unsigned lane) -> Placement {
            if (peer.awaitingRelease || usedCapacity() + capacity(title) > lanes)
                return {lanes, Limit::capacity};
            return {lane, Limit::none};
        };
        unsigned empty = lanes;
        bool closingMate = false;
        for (unsigned i = 0; i < lanes; ++i) {
            if (owners[i]) {
                // A mono replacement can reuse this pair as soon as its
                // tail is quiet. Do not split the last free stereo pair.
                if (!title.stereo && lanes == 4 && owners[i ^ 1] &&
                    slots[i ^ 1].phase.load() == LiveSlot::play) {
                    const auto phase = slots[i].phase.load();
                    closingMate |= phase == LiveSlot::drain || phase == LiveSlot::drained;
                }
                continue;
            }
            if (title.stereo) {
                if (!(i & 1) && i + 1 < lanes && !owners[i + 1])
                    return available(i);
            } else if (lanes > 1 && owners[i ^ 1]) {
                if (!owners[i ^ 1]->title->stereo)
                    return available(i);
            } else if (empty == lanes) {
                empty = i;
            }
        }
        if (empty == lanes)
            return {lanes, Limit::channels};
        return available(closingMate ? lanes : empty);
    }

    void resourcesReturned() {
        for (auto& peer : peers)
            peer.awaitingRelease = false;
    }

    // Check lifetime even while the owner is authorizing an effect. A
    // pending client owns no DSP and can disappear at any time.
    Peer* pollClients() {
        Peer* first = nullptr;
        for (auto& peer : peers) {
            if (!peer.link.audio || std::find(owners.begin(), owners.end(), &peer) != owners.end())
                continue;
            if (peer.link.gone()) {
                peer.link.close();
                continue;
            }
            auto& channel = *peer.link.audio;
            const auto lifetime = channel.lifetime.load();
            if (lifetime == Lifetime::releaseRequested)
                peer.acknowledge();
            if (lifetime != Lifetime::attached || peer.nextAdmission != Admission::waiting ||
                channel.demand.load() != 1)
                continue;
            if (!peer.order)
                peer.order = ++next;
            const auto [lane, reason] = placement(peer);
            if (lane == lanes || occupied() || servicing.load() || first) {
                channel.limitation.store(reason);
                channel.admission.store(Admission::busy);
            }
            // A waiting stereo bus cannot block a mono track that fits.
            if (lane < lanes && (!first || peer.order < first->order))
                first = &peer;
        }
        return first;
    }

    bool healthy() const {
        for (unsigned i = 0; i < lanes; ++i)
            if (slots[i].phase.load() == LiveSlot::failed)
                return false;
        return true;
    }

    bool serviceOpen() const {
        pollfd p{service, 0, 0};
        return !stopping.load() && poll(&p, 1, 0) == 0;
    }

    // One command in flight. All socket waits are on this thread. Keep
    // polling for demand and cancellation independently of DSP response time.
    bool wait(Peer** first = nullptr) {
        if (stopping.load() || !healthy())
            return false;
        // A disappearing survivor stops feeding the DSP immediately,
        // even while its peer is waiting on a serialized LOAD.
        for (unsigned i = 0; i < lanes; ++i) {
            if (owners[i] && slots[i].phase.load() == LiveSlot::play && owners[i]->leaving()) {
                slots[i].client->online.store(0);
                slots[i].complete(LiveSlot::play, LiveSlot::drain);
            }
        }
        auto* candidate = pollClients();
        if (first)
            *first = candidate;
        // Use one wait for all installed titles. An idle Console needn't
        // attempt accept on every socket a few hundred times per second.
        pollfd fds[2 + std::size(listeners)]{{service, POLLIN, 0}};
        size_t count = 1;
        if (std::any_of(std::begin(peers), std::end(peers), [](const Peer& p) { return !p.link.audio; })) {
            for (auto& listener : listeners) {
                if (listener.fd < 0)
                    break;
                fds[count++] = {listener.fd, POLLIN, 0};
            }
        }
        const bool idle = first && !occupied();
        // Poll Console only between operations, never inside a transaction.
        const bool available = first && console.fd >= 0;
        if (available)
            fds[count] = console;
        const int result = poll(fds, count + available, idle ? (candidate ? 0 : 20) : 2);
        console.revents = available && result > 0 ? fds[count].revents : 0;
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
                    peer.awaitingRelease = false;
                    peer.nextAdmission = Admission::waiting;
                }
                break;
            }
        }
        return true;
    }

    int response(const Packet& request, LiveSlot* slot) {
        const auto op = request.op;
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
                     reply.op == (op | 0x80000000u) && reply.seq == request.seq;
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
            if (!valid || !slot || op != load || reply.value ||
                getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &len) || type != SOCK_SEQPACKET ||
                getsockopt(fd, SOL_SOCKET, SO_DOMAIN, &domain, &len) || domain != AF_UNIX) {
                ::close(fd);
                return 2;
            }
            slot->edits = fd;
            return 0;
        }
        if (!slot && (op == inputSet || op == inputMeter)) {
            const auto maximum = op == inputMeter ? 65536u : 32768u;
            return valid && (reply.value == 1 || (reply.value >= confirmed &&
                             reply.value <= confirmed + maximum)) ? int(reply.value) : 2;
        }
        if (valid && reply.value == 3 && (op == inputCheck ||
            ((op == inputLoad || op == load) && (request.value & reportCapacity))))
            return 3;
        if (!slot)
            return valid && reply.value <= 1 ? int(reply.value) : 2;
        if (valid && op == activate && slot->phase.load() == LiveSlot::held)
            return reply.value == 3 ? 0 : 2;
        if (!valid || (op == load && reply.value != 1) || (op != load && reply.value))
            return 2;
        return int(reply.value);
    }

    int transact(const Packet& request, LiveSlot* slot = nullptr) {
        using namespace std::chrono;
        // Only this thread runs a lifecycle operation. Pause the peer's
        // edit deadline while the shared service is occupied, never the
        // PCM clock, and retain the independent 30-second RPC deadline.
        struct Guard {
            std::atomic<unsigned>& current;
            ~Guard() { current.store(0); }
        } guard{servicing};
        servicing.store(slot ? slot->calibration.lane + 1 : lanes + 1);
        if (!healthy() || !serviceOpen() || send(service, &request, sizeof(request), MSG_NOSIGNAL | MSG_DONTWAIT) != sizeof(request))
            return 2;
        auto deadline = steady_clock::now() + seconds(30);
        bool wet = slot && request.op == activate && slot->title->hasTail();
        while (wait() && steady_clock::now() < deadline) {
            if (wet && slot->phase.load() == LiveSlot::measured) {
                char command;
                auto n = recv(slot->edits, &command, 1, MSG_DONTWAIT | MSG_TRUNC);
                if (n == 1 && command == 'W')
                    slot->phase.store(LiveSlot::quiet);
                else if (n >= 0 || (errno != EAGAIN && errno != EINTR))
                    return 2;
            }
            const auto phase = wet ? slot->phase.load() : LiveSlot::idle;
            if (wet && (phase == LiveSlot::settled || phase == LiveSlot::held)) {
                const char receipt = phase == LiveSlot::settled ? 'Q' : 'T';
                if (send(slot->edits, &receipt, 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1)
                    return 2;
                wet = false;
            }
            int result = response(request, slot);
            if (result >= 0)
                return wet ? 2 : result;
        }
        return 2;
    }

    int transact(LiveSlot& slot, Op op) {
        auto code = slot.title->code;
        // The helper and service must agree on linked pan before staging.
        // Only LOAD carries the control count in the high byte of class 11.
        if (op == load && code == 11 && slot.title->stereo)
            code |= static_cast<uint32_t>(slot.title->wireCount()) << 8;
        if (op == load && loadStatus)
            code |= reportCapacity;
        return transact({op, slot.sequence, (slot.calibration.lane << 16) | code}, &slot);
    }

    int changeInput(const Packet& command) {
        if (command.op == inputSet || command.op == inputMeter) {
            // A dense position selects an effect on the confirmed handle.
            // Never accept a generation from the UI.
            const auto& strip = inputs[(command.value >> 19) & 1];
            const unsigned position = (command.value >> 27) & 3;
            const auto code = (command.value >> 20) & 127;
            const auto knob = ((command.value >> 29) << 3) | ((command.value >> 16) & 7);
            const auto value = command.value & 0xffff;
            const bool ln = code == 13 || code == 14;
            const bool neve = code >= 17 && code <= 20;
            if (position >= strip.count || strip.code(position) != code ||
                (ln && knob > 4) || value > (knob == 4 && code <= 20 ? (ln ? 4u : 1u) : 32768u) ||
                (command.op == inputMeter && ((!ln && !neve) || knob || value)))
                return 1;
            return transact({command.op, strip.generation, command.value});
        }
        const bool chain = command.value >> 31;
        const unsigned index = (chain ? command.value >> 28 : command.value >> 16) & 1;
        const auto codes = command.value & (chain ? 0x0fffffffu : 0x7fu);
        if (!codes || (chain ? ((command.value & 0x60000000u) || codes < 128)
                             : (command.value & ~0x1007fu) != 0))
            return 1;
        const bool record = codes & 1;
        unsigned count = 0, words = record ? 79 : 83, latency = 0;
        for (auto rest = codes; rest; rest >>= 7) {
            unsigned code = rest & 127;
            // REC/MON pairs 65..112 follow the physical service catalog.
            struct Cost { unsigned words, latency; };
            constexpr Cost classics[] = {
                {448, 56}, {523, 0}, {114, 31}, {448, 56}, {448, 56}, {258, 0}, {114, 0},
                {448, 55}, {448, 55}, {136, 31}, {168, 31}, {546, 55}, {104, 0}, {158, 22},
                {194, 44}, {887, 0}, {483, 55}, {164, 0}, {236, 55}, {450, 55},
                {189, 0}, {111, 0}, {111, 0}, {422, 0},
            };
            if (chain && code >= 103)
                return 1;
            if ((code ^ codes) & 1)
                return 1;
            if (code >= 65 && code < 65 + 2 * std::size(classics)) {
                const auto cost = classics[(code - 65) / 2];
                words += cost.words;
                latency += cost.latency;
            } else if (code == 13 || code == 14 || (code >= 17 && code <= 20)) {
                words += code <= 14 ? 217 : code <= 18 ? 253 : 639;
                latency += code >= 19 ? 55 : 0;
            } else {
                return 1;
            }
            ++count;
        }
        if (words + count - 1 > 1016 || (record && latency > 200))
            return 1;
        auto& strip = inputs[index];
        Input requested{codes, 0, count};
        // Preflight may credit this input's previous generation only.
        // Recheck the live budget on LOAD after any intervening DAW work.
        if (command.op == inputCheck) {
            if (usedCapacity() - capacity(strip) + capacity(requested) > lanes)
                return 3;
            // Only the service can inspect the pinned modules. Ask before
            // releasing a working strip, using its confirmed generation.
            return strip.generation ? transact({inputCheck, strip.generation, command.value}) : 0;
        }
        const bool adding = command.op == inputLoad;
        if (adding ? strip.generation != 0 : strip.codes != codes)
            return 1;
        if (adding && usedCapacity() + capacity(requested) > lanes)
            return 3;
        // A service refusal still consumes a LOAD generation. RELEASE
        // always addresses the confirmed generation, even on a retry.
        if (adding && ++sequence == 0)
            return 2;
        requested.generation = adding ? sequence : strip.generation;
        const auto status = adding && loadStatus ? reportCapacity : 0u;
        int result = transact({command.op, requested.generation, command.value | status});
        if (!result) {
            strip = adding ? requested : Input{};
            if (!adding)
                resourcesReturned();
        }
        return result;
    }

    bool consoleRequest() {
        // Losing the UI never authorizes a hardware release. The owner
        // retains all confirmed strips through normal stopped cleanup.
        auto disconnect = [&] {
            shutdown(console.fd, SHUT_RDWR);
            console.fd = -1;
        };
        Packet command{};
        iovec data{&command, sizeof(command)};
        msghdr msg{};
        msg.msg_iov = &data;
        msg.msg_iovlen = 1;
        auto n = console.revents == POLLIN ? recvmsg(console.fd, &msg, MSG_DONTWAIT | MSG_TRUNC) : 0;
        if (n < 0 && (errno == EAGAIN || errno == EINTR))
            return true;
        // A queued packet can outlive its sender, including a half-close.
        // Recheck after dequeue, before allocating a hardware generation.
        pollfd peer{console.fd, POLLRDHUP, 0};
        if (n != sizeof(command) || (msg.msg_flags & (MSG_CTRUNC | MSG_TRUNC)) ||
            (command.op < inputLoad || command.op > inputCheck) ||
            !command.seq || command.seq != inputTicket + 1 || poll(&peer, 1, 0) != 0) {
            disconnect();
            return true;
        }
        inputTicket = command.seq;
        const auto result = changeInput(command);
        const Packet reply{command.op | 0x80000000u, inputTicket, uint32_t(result)};
        if (send(console.fd, &reply, sizeof(reply), MSG_NOSIGNAL | MSG_DONTWAIT) != sizeof(reply))
            disconnect();
        return result != 2;
    }

    bool measure(LiveSlot& slot) {
        slot.lag = slot.calibration.measure();
        std::fprintf(stderr, "live seq=%u class=%u lag=%u frames lane=%u\n", slot.sequence,
                     slot.title ? slot.title->code : 0, slot.lag, slot.calibration.lane + 1);
        if (slot.title && slot.title->stereo) {
            const auto other = slots[slot.calibration.lane + 1].calibration.measure();
            std::fprintf(stderr, "live seq=%u stereo right lag=%u frames\n", slot.sequence, other);
            if (slot.lag != other)
                return false;
        }
        return slot.lag != 0;
    }

    bool isolated(const LiveSlot& slot) const {
        if (!slot.calibration.leaked() && (!slot.title || !slot.title->stereo ||
            !slots[slot.calibration.lane + 1].calibration.leaked()))
            return true;
        std::fprintf(stderr, "live seq=%u marker on MON, AUX or peer return, insert disabled\n", slot.sequence);
        return false;
    }

    bool lease(unsigned lane, Peer& active) {
        auto& slot = slots[lane];
        auto& channel = *active.link.audio;
        if (active.leaving() || channel.demand.load() != 1)
            return true;
        channel.limitation.store(Limit::none);
        channel.admission.store(Admission::loading);
        slot.client = &channel;
        slot.title = active.title;
        if (++sequence == 0)
            return false;
        slot.sequence = sequence;
        owners[lane] = &active;
        int result = transact(slot, load);
        if (result == 3) {
            // No handle was allocated. Keep the queue position and wait
            // for a confirmed physical or Virtual RELEASE, never a timer.
            owners[lane] = nullptr;
            active.awaitingRelease = true;
            channel.limitation.store(Limit::capacity);
            channel.admission.store(Admission::busy);
            return true;
        }
        if (result == 1) {
            owners[lane] = nullptr;
            active.nextAdmission = Admission::denied;
            channel.admission.store(Admission::denied);
            return true;
        }
        if (result)
            return false;
        slot.lag = 0;
        if (!active.leaving()) {
            slot.phase.store(LiveSlot::probe);
            while (slot.phase.load() == LiveSlot::probe && !active.leaving())
                if (!wait())
                    return false;
            bool calibrated = false;
            if (slot.phase.load() == LiveSlot::captured) {
                if (!isolated(slot))
                    return false;
                if (!active.leaving()) {
                    calibrated = measure(slot);
                    if (!calibrated) {
                        // Publish the diagnosis now. The lane stays charged
                        // to this peer until drain and checked RELEASE.
                        active.nextAdmission = Admission::fault;
                        channel.limitation.store(Limit::calibration);
                        channel.admission.store(Admission::fault);
                    }
                }
            }
            if (calibrated && !active.leaving()) {
                slot.phase.store(LiveSlot::measured);
                if (transact(slot, activate))
                    return false;
                if (slot.phase.load() == LiveSlot::held)
                    return hold(lane);
                if (!active.leaving()) {
                    slot.phase.store(LiveSlot::play);
                    return true;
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
        // The PCM side signals drained or held. Keep this owner charged
        // while run() serves unrelated requests, as on a normal close.
        return true;
    }

    // Sample the DAW's own missed-return counter while this lease is
    // still mapped. The PCM consumer alone cannot observe a late reply.
    void report(unsigned lane) const {
        const auto& slot = slots[lane];
        std::fprintf(stderr, "live seq=%u lane=%u phase=%d plugin_failures=%u\n",
                     slot.sequence, lane + 1, int(slot.phase.load()), slot.client->pluginFailures.load());
    }

    bool retire(unsigned lane) {
        auto& slot = slots[lane];
        if (transact(slot, release))
            return false;
        ::close(slot.edits);
        slot.edits = -1;
        report(lane);
        slot.phase.store(LiveSlot::idle);
        // A parked peer keeps its mapping. Hand it back only after the
        // checked RELEASE has freed the lane and its last edit socket.
        auto& peer = *owners[lane];
        owners[lane] = nullptr;
        resourcesReturned();
        if (slot.client->lifetime.load() == Lifetime::releaseRequested) {
            peer.acknowledge();
        } else {
            peer.nextAdmission = Admission::fault;
            slot.client->admission.store(Admission::fault);
        }
        return true;
    }

    bool hold(unsigned lane) {
        // No release or reassignment without quiet on every affected channel.
        // The PCM side has stopped using the socket and the client.
        auto& slot = slots[lane];
        if (slot.edits < 0 || !slot.title->holdTail())
            return false;
        slot.client->online.store(0);
        slot.client->admission.store(Admission::fault);
        ::close(slot.edits);
        slot.edits = -1;
        std::fprintf(stderr, "live seq=%u lane=%u effect tail still active, held until stop\n",
                     slot.sequence, lane + 1);
        return true;
    }

    void run() {
        sched_param normal{};
        if (sched_setscheduler(0, SCHED_OTHER, &normal) < 0)
            return;
        // Never overlap cold pilots, so the other return can catch a
        // crossed route even if both lanes have exactly the same delay.
        for (unsigned i = 0; i < lanes; ++i) {
            auto& slot = slots[i];
            while (slot.phase.load() == LiveSlot::cold)
                if (!wait())
                    return;
            if (slot.phase.load() != LiveSlot::captured || !isolated(slot) ||
                !measure(slot) || !serviceOpen())
                return;
            slot.phase.store(LiveSlot::idle);
            if (i + 1 < lanes)
                slots[i + 1].phase.store(LiveSlot::cold);
        }
        startup.store('R');
        Peer* candidate = nullptr;
        while (wait(&candidate)) {
            for (unsigned i = 0; i < lanes; ++i) {
                auto phase = slots[i].phase.load();
                // A return can ring for seconds. Do not block unrelated
                // Console commands or leases while it settles. Only the PCM
                // thread may declare the slot quiet enough to release.
                if (phase == LiveSlot::drained) {
                    if (!retire(i))
                        return;
                    candidate = nullptr; // poll again after servicing the RPC
                } else if (phase == LiveSlot::held && slots[i].edits >= 0 && !hold(i)) {
                    return;
                }
            }
            if (console.revents) {
                if (!consoleRequest())
                    return;
                candidate = pollClients();
            }
            if (!candidate)
                continue;
            const auto lane = placement(*candidate).lane;
            if (lane < lanes && !lease(lane, *candidate))
                return;
        }
    }

    void serve() {
        run();
        // An ambiguous operation or owner shutdown permanently closes the
        // insert path for this PCM lifetime. Stereo keeps its own clock.
        for (unsigned i = 0; i < lanes; ++i) {
            if (owners[i])
                report(i);
            slots[i].phase.store(LiveSlot::failed);
            if (slots[i].edits >= 0)
                shutdown(slots[i].edits, SHUT_RDWR);
        }
        for (auto& p : peers) {
            if (p.link.audio) {
                if (p.nextAdmission != Admission::fault)
                    p.link.audio->limitation.store(Limit::none);
                p.link.audio->admission.store(Admission::fault);
                p.link.audio->online.store(0);
            }
        }
        shutdown(service, SHUT_RDWR);
        if (console.fd >= 0)
            shutdown(console.fd, SHUT_RDWR);
        for (auto& listener : listeners) {
            if (listener.fd >= 0)
                ::close(listener.fd);
            listener.fd = -1;
        }
        startup.store('D');
    }

public:
    LiveBroker(int service, LiveSlot* slots, unsigned lanes, int input = -1, bool loadStatus = false)
        : slots(slots), lanes(lanes), service(service), loadStatus(loadStatus && lanes == 4),
          console{input, POLLIN, 0} {}
    char readiness() const { return startup.load(); }
    bool peerBusy(unsigned lane) const {
        const auto command = servicing.load();
        return command && command != lane + 1;
    }
    bool failed() const { return !healthy(); }
    bool start(const char* session, const char* keys) {
        if (!oa_valid_virtual_lanes(lanes) || (console.fd >= 0 && lanes != 4) || !session || !keys || !*keys)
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
            if (!chosen || (chosen->stereo ? lanes != 4 : lanes > 1 && chosen->spring) ||
                ((chosen->code == 8 || (chosen->code >= 129 && chosen->code <= 136)) && lanes != 4) ||
                used == std::size(listeners))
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
        for (unsigned i = 0; i < lanes; ++i) {
            slots[i].calibration.lane = i;
            slots[i].calibration.lanes = lanes;
        }
        slots[0].phase.store(LiveSlot::cold);
        thread = std::thread(&LiveBroker::serve, this);
        return true;
    }
    void requestStop() { stopping.store(true); }
    ~LiveBroker() {
        requestStop();
        if (thread.joinable())
            thread.join();
        for (unsigned i = 0; i < lanes; ++i)
            if (slots[i].edits >= 0)
                ::close(slots[i].edits);
    }
};
} // namespace oa
