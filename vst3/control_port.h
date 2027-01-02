// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "channel.h"
#include <cerrno>
#include <string_view>
#include <sys/socket.h>

namespace oa {

// Private SOCK_SEQPACKET socket inherited from the device owner, never
// passed to a plug-in. All fields are native-endian, on the same host.
// One outstanding request at most, including across DAW reconnects.
class ControlPort {
    int fd;
    const Title* title;
    bool neve;
    struct Ticket {
        uint32_t connection, run, revision;
        bool operator==(const Ticket& other) const {
            return connection == other.connection && run == other.run && revision == other.revision;
        }
    };
    struct Request {
        // Confirm the selected title with the supervisor before any edit.
        // Several product variants share a render ID and control layout.
        uint32_t code;
        Ticket ticket;
        Positions targets;
    };
    struct Reply {
        Ticket ticket;
        uint32_t synced, needle;
    };
    static_assert(sizeof(Request) == 16 + sizeof(Positions) && sizeof(Reply) == 20);
    Ticket sent{};
    bool waiting = false;
    unsigned meterPeriods = 0, pendingPeriods = 0;

public:
    explicit ControlPort(int socket = -1, const Title& spec = compiledTitle)
        : fd(socket), title(&spec), neve(spec.key && std::string_view(spec.key).find("neve88") == 0) {}
    bool outstanding() const { return waiting; }
    bool enabled() const { return fd >= 0; }
    void disconnect() {
        if (enabled())
            shutdown(fd, SHUT_RDWR);
    }
    // Called by the PCM helper, never from the VST process callback.
    // The supervisor applies at most one edit per request. While busy,
    // new host targets replace previous ones as the audio is delivered.
    bool tick(Channel* client, uint32_t connection, uint32_t playing, const ControlPoint& demand,
              bool serviceBusy = false) {
        if (fd < 0)
            return true;
        auto run = client ? client->run.load() : 0;
        if (run != playing || (run && client->failed.load() == run &&
                               client->controls.missedRun.load() != run))
            run = 0;
        if (waiting) {
            Reply reply{};
            auto n = recv(fd, &reply, sizeof(reply), MSG_DONTWAIT | MSG_TRUNC);
            // Each SERVICE call is bounded to one second. A control
            // owner which has stopped responding must not leave a
            // working-looking meter or accept further requests.
            if (n < 0 && (errno == EAGAIN || errno == EINTR))
                return serviceBusy || ++pendingPeriods * quantum < 2 * rate;
            if (n != ssize_t(sizeof(reply)) || !(sent == reply.ticket) || reply.synced > 1 ||
                (reply.needle != noNeedle && reply.needle > needleScale))
                return false;
            waiting = false;
            if (run && run == sent.run && connection == sent.connection) {
                // 88RS uses the existing meter word for a packed frame.
                // Zero means unavailable there, but is a real 1176 value.
                client->controls.needle.store(neve && !reply.needle ? noNeedle : reply.needle);
                client->controls.confirmed.store(reply.synced ? sent.revision : 0);
            }
        }
        if (!run)
            return true;
        Request req{};
        req.code = title->code;
        auto& controls = client->controls;
        auto rev = demand.revision;
        req.targets = demand.positions;
        if (!rev)
            return true;
        // A late preset can finish its one outstanding target, but cannot
        // release this run's audio or keep polling a hidden meter.
        if (controls.missedRun.load() == run && controls.confirmed.load() == rev)
            return true;
        req.ticket = {connection, run, rev};
        // A stationary control bank needs only the ~24 Hz GR poll.
        if (sent == req.ticket && controls.confirmed.load() == rev && ++meterPeriods < 8)
            return true;
        for (std::size_t i = 0; i < title->limits.size(); ++i)
            if (req.targets[i] > title->limits[i] || (req.code && title->quantize(i, req.targets[i]) != req.targets[i]))
                return false;
        // The original 1176 wire format omits the class prefix.
        const auto skip = req.code ? 0u : sizeof(req.code);
        const auto length = offsetof(Request, targets) + title->wireCount() * sizeof(uint32_t) - skip;
        auto n = send(fd, reinterpret_cast<const char*>(&req) + skip, length, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (n < 0 && (errno == EAGAIN || errno == EINTR))
            return true;
        if (n != ssize_t(length))
            return false;
        pendingPeriods = 0;
        waiting = true;
        sent = req.ticket;
        meterPeriods = 0;
        return true;
    }
};

} // namespace oa
