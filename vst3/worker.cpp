// SPDX-License-Identifier: GPL-2.0-only
// Unprivileged PCM half of one already-authorized Virtual 1 insert.
// The device owner controls the lease, the setting and the stop order.
#include "calibration.h"
#include "control_port.h"
#include "owner.h"
#include "virtual_pcm.h"

#include <cerrno>
#include <charconv>
#include <csignal>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <optional>
#include <string>
#include <vector>
#include <poll.h>

namespace {
using namespace oa;
namespace fs = std::filesystem;
constexpr unsigned channels = 16, lane = 4;
constexpr unsigned testBegin = 32768, segment = 24000;
constexpr unsigned probeFrames = testBegin + 3 * segment + 10176;
static_assert(!(probeFrames % quantum));

bool isolated(const std::string& card) {
    if (card.empty() || card.size() > 3 || card.find_first_not_of("0123456789") != std::string::npos)
        return false;
    auto module = fs::path("/sys/module/ua_apollo");
    auto link = fs::path("/sys/class/sound") / ("card" + card) / "device/driver/module";
    std::error_code ec;
    if (!fs::equivalent(link, module, ec))
        return false;
    auto parameter = [&](const char* name, const char* expected) {
        std::string text;
        return std::getline(std::ifstream(module / "parameters" / name), text) && text == expected;
    };
    return parameter("mkii_insert_virtual", "Y") && parameter("mkii_insert_record", "Y") &&
           parameter("mkii_insert_render_id", "2054") && parameter("input_strips_mask", "0");
}

struct Session {
    bool serve;
    Calibration cal;
    std::optional<Owner> owner;
    ControlPort controls;
    uint64_t frame = 0;
    std::vector<int32_t> recording;
    std::array<int32_t, 48> sine{};
    float monitorPeak = 0;

    Session(bool running, int fd) : serve(running), controls(fd),
        recording((serve ? Calibration::frames : probeFrames) * channels) {
        // The probe runs only on an explicitly isolated channel.
        for (unsigned i = 0; i < sine.size(); ++i)
            sine[i] = fixed(float(std::sin(i * 6.283185307179586 / 48) / 8));
        std::fprintf(stderr, "START\n");
    }
    int period(const int32_t* capture, int32_t* send) {
        if (!frame)
            std::fprintf(stderr, "DUPLEX\n");
        pollfd pipe{STDIN_FILENO, POLLIN, 0};
        int event = poll(&pipe, 1, 0);
        if (event < 0)
            return -errno;
        if (event) {
            char command = 0;
            if (read(STDIN_FILENO, &command, 1) != 1 || command != 'S' || !owner)
                return -ECANCELED;
            return 1;
        }
        if (frame == Calibration::frames) {
            const unsigned lag = cal.measure();
            std::fprintf(stderr, "LAG %u\n", lag);
            if (!lag)
                return -ENODATA;
            if (serve) {
                owner.emplace(lag, controls.enabled());
                if (owner->listener < 0)
                    return -EADDRINUSE;
                std::fprintf(stderr, "READY\n");
            }
        }
        Samples in{}, out{};
        if (frame * channels < recording.size())
            std::copy_n(capture, quantum * channels, recording.data() + frame * channels);
        for (unsigned i = 0; i < quantum; ++i) {
            const auto* sample = capture + i * channels;
            in[i] = floating(sample[lane]);
            for (unsigned side : {2, 3})
                monitorPeak = std::max(monitorPeak, std::abs(floating(sample[side])));
            if (frame < Calibration::frames) {
                cal.captured[frame + i] = in[i];
                send[i] = cal.stimulus(unsigned(frame + i));
            } else if (!serve && frame + i >= testBegin) {
                const auto n = frame + i - testBegin;
                if (n < 3 * segment) {
                    const unsigned divide[] = {32, 4, 1};
                    send[i] = sine[n % 48] / int(divide[n / segment]) / 256 * 256;
                }
            }
        }
        if (monitorPeak > .001f)
            return -ERANGE;
        if (owner) {
            owner->exchange(in, out);
            if (owner->faults || owner->pluginFailures())
                return -EPIPE;
            if (!controls.tick(owner->client.audio, uint32_t(owner->connections),
                               owner->route.playing(), owner->route.target()))
                return -EPROTO;
            for (unsigned i = 0; i < quantum; ++i)
                send[i] = fixed(out[i]);
        }
        frame += quantum;
        return !serve && frame == probeFrames ? 1 : 0;
    }
};
} // namespace

int main(int argc, char** argv) {
    int fd = -1;
    if (argc == 4 && !std::strcmp(argv[1], "--serve")) {
        auto* end = argv[3] + std::strlen(argv[3]);
        auto result = std::from_chars(argv[3], end, fd);
        int type = 0;
        socklen_t len = sizeof(type);
        if (result.ec != std::errc{} || result.ptr != end || fd < 3 ||
            getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &len) || type != SOCK_SEQPACKET)
            return 2;
    }
    if ((argc != 3 && fd < 3) || (std::strcmp(argv[1], "--probe") && std::strcmp(argv[1], "--serve")) ||
        getuid() != geteuid() || !getuid() || !isolated(argv[2])) {
        std::fprintf(stderr, "Requires the isolated Virtual 1 profile and --probe|--serve CARD_NUMBER\n");
        return 2;
    }
    std::signal(SIGPIPE, SIG_IGN);
    Session session(std::strcmp(argv[1], "--serve") == 0, fd);
    const auto device = std::string("hw:") + argv[2] + ",0";
    int code = oa_virtual_run(device.c_str(), &session, [](void* p, const int32_t* in, int32_t* send) {
        return static_cast<Session*>(p)->period(in, send);
    });
    if (session.owner) {
        session.owner->drop();
        session.owner->summary();
        if (!code && session.owner->pluginFailures())
            code = -EPIPE;
    }
    // Preserve the short diagnostic even if calibration failed. Never save
    // material that the DAW sent after the marker sequence.
    const auto words = std::min<size_t>(session.frame * channels, session.recording.size());
    if (std::fwrite(session.recording.data(), sizeof(int32_t), words, stdout) != words ||
        std::fflush(stdout))
        return 1;
    std::fprintf(stderr, "STOP %d frames=%llu monitor_peak=%.9g\n", code,
                 static_cast<unsigned long long>(session.frame), session.monitorPeak);
    return code ? 1 : 0;
}
