// SPDX-License-Identifier: GPL-2.0-only
// Test-only, private session, no ALSA. A known transfer function for
// verifying latency, routing and bypass in a real VST3 host.
#include "owner.h"
#include "calibration.h"
#include "insert.h"
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <poll.h>
#include <string>
#include <sys/stat.h>
#include <thread>

using namespace oa;
using namespace std::chrono;
constexpr unsigned fixtureLag = 3019;
constexpr float gain = 0.375f;

static void check(bool result) {
    if (!result)
        std::abort();
}

static void discovery() {
    if (!getuid())
        return; // A root-owned locator is never valid.
    char runtime[] = "/tmp/oa-1176-XXXXXX";
    check(mkdtemp(runtime) && !setenv("XDG_RUNTIME_DIR", runtime, 1));
    std::string dir = std::string(runtime) + "/open-apollo";
    check(!mkdir(dir.c_str(), 0700));
    std::string path = dir + "/1176.active";
    char session[32];
    std::snprintf(session, sizeof(session), "test-%024x", unsigned(getpid()));
    check(!unsetenv("OPEN_APOLLO_1176_PEER_UID"));
    check(!setenv("OPEN_APOLLO_1176_SESSION", session, 1));
    int listener = listenForProcessor();
    check(listener >= 0);
    Connection client;
    auto handshake = [&] {
        Connection worker;
        std::thread server([&] {
            pollfd ready{listener, POLLIN, 0};
            check(poll(&ready, 1, 1000) == 1 && worker.offer(listener));
        });
        check(client.connect() && client.simulation);
        server.join();
        worker.audio->run.store(42);
        check(client.audio->run.load() == 42);
        client.close();
        check(!client.simulation);
    };

    FILE* file = std::fopen(path.c_str(), "w");
    check(file && !fchmod(fileno(file), 0600));
    check(std::fprintf(file, "%u %s", getuid(), session) > 0 && !std::fflush(file));
    handshake(); // Explicit session ignores a malformed locator.
    check(!unsetenv("OPEN_APOLLO_1176_SESSION"));
    check(!client.connect()); // Missing newline.
    check(std::fputc('\n', file) != EOF && !std::fclose(file));
    check(!chmod(path.c_str(), 0644) && !client.connect());
    check(!chmod(path.c_str(), 0600));
    handshake(); // The same server is now discovered without overrides.
    // A worker under our own UID still exists, but the locator selects a
    // different owner. A client ignoring that field would reach our listener.
    file = std::fopen(path.c_str(), "w");
    check(file && std::fprintf(file, "%u %s\n", getuid() + 1, session) > 0 && !std::fclose(file));
    check(!client.connect());
    pollfd idle{listener, POLLIN, 0};
    check(!poll(&idle, 1, 0));
    close(listener);
    check(!unlink(path.c_str()) && !rmdir(dir.c_str()) && !rmdir(runtime));
}

struct Cable {
    std::array<float, 8192> line{};
    uint64_t frame = 0;
    Samples in{}, out{};
    void read(unsigned lag) {
        for (unsigned i = 0; i < quantum; ++i)
            in[i] = gain * line[(frame + i - lag) % line.size()];
    }
    void write() {
        for (float sample : out)
            line[frame++ % line.size()] = sample;
    }
};

static void roundtrip(unsigned lag) {
    Channel client{};
    Insert plugin;
    plugin.start(&client);
    Route route(lag);
    Cable cable;
    std::array<float, delay> expected{};
    for (unsigned b = 0; b < 361; ++b) {
        for (unsigned i = 0; i < quantum; ++i) {
            unsigned f = b * quantum + i;
            float input = float(int((f * 13) % 512) - 256) / 512;
            Levels levels{0.5f, 0.75f, f % 997 > 800 ? 0.5f : 1.f, f % 4099 < 64};
            check(plugin.sample(input, levels) == expected[f % delay]);
            expected[f % delay] = levels.bypass ? input :
                input * (1 - levels.mix + levels.send * gain * levels.receive * levels.mix);
        }
        cable.read(lag);
        check(route.cycle(client, cable.in, cable.out) >= 0);
        cable.write();
    }
    check(plugin.state() == live && !client.pluginFailures.load());
    // Loss is audible silence and a latched status, never an old return.
    for (unsigned i = 0; i <= delay; ++i)
        plugin.sample(.375f, {});
    check(plugin.state() == interrupted);
    check(plugin.sample(.125f, {}) == 0.f);
    check(client.pluginFailures.load() == 1 && !client.run.load());
    plugin.stop();
    for (unsigned i = 0; i < Queue::capacity; ++i)
        check(client.reply.push({}));
    plugin.start(&client);
    check(client.reply.size() == 0);
    check(plugin.sample(.125f, {}) == 0.f && plugin.state() == filling);
    plugin.stop();
    plugin.start(nullptr);
    for (unsigned i = 0; i <= delay; ++i) {
        Levels bypass;
        bypass.bypass = true;
        check(plugin.sample(.125f, bypass) == (i == delay ? .125f : 0.f));
    }
    check(plugin.state() == disconnected);
}

int main(int argc, char** argv) {
    if (argc == 1) {
        discovery();
        for (unsigned lag : {256, 2048, 2059, 3019, 4095, 6143, 6144})
            roundtrip(lag);
        for (auto lag : {Calibration::minLag, 2049u, fixtureLag, Calibration::maxLag}) {
            Calibration cal;
            check(!cal.measure());
            for (unsigned i = lag; i < cal.frames; ++i)
                cal.captured[i] = gain * floating(cal.stimulus(i - lag));
            check(cal.measure() == lag);
            cal.captured.fill(0.f);
            for (unsigned i = lag; i < cal.frames; ++i)
                cal.captured[i] = floating(cal.stimulus(i - lag - (i >= cal.second + lag)));
            check(!cal.measure());
        }
        // Strict pilot detection rejects inversion and a split peak.
        Calibration cal;
        for (float weight : {-1.f, .5f}) {
            for (unsigned i = fixtureLag; i < cal.frames; ++i) {
                unsigned t = i - fixtureLag;
                cal.captured[i] = weight * floating(cal.stimulus(t));
                if (weight > 0)
                    cal.captured[i] += weight * floating(cal.stimulus(t - 1));
            }
            check(!cal.measure());
        }
        static_assert(Calibration::maxLag == 6144);
        for (auto lag : {Calibration::minLag - 1, Calibration::maxLag + 1, 8192u}) {
            Calibration cal;
            for (unsigned i = lag; i < cal.frames; ++i)
                cal.captured[i] = gain * floating(cal.stimulus(i - lag));
            check(!cal.measure());
        }
        check(fixed(1) == 2147483392 && fixed(-1) == INT32_MIN);
        check(fixed(NAN) == 0 && fixed(INFINITY) == 0);
        std::puts("PASS sample positions, gain, mix, bypass, loss, stop and restart");
        return 0;
    }
    const char* name = std::getenv("OPEN_APOLLO_1176_SESSION");
    if (argc != 3 || std::strcmp(argv[1], "--serve") || !name ||
        std::strncmp(name, "test-", 5) != 0)
        return 2;
    int seconds = std::atoi(argv[2]);
    check(seconds > 0 && seconds < 600);
    Owner owner(fixtureLag);
    check(owner.listener >= 0);
    Cable cable;
    std::fprintf(stderr, "TEST READY\n");
    auto start = steady_clock::now();
    uint32_t previous = 0;
    uint64_t faults = 0, peers = 0;
    for (int i = 0; i < int(rate) * seconds; i += quantum) {
        cable.read(fixtureLag);
        owner.exchange(cable.in, cable.out);
        auto* c = owner.client.audio;
        const auto run = c ? c->run.load() : 0;
        if (previous != run || faults != owner.faults || peers != owner.connections) {
            std::fprintf(stderr, "%d peer=%d run=%u faults=%llu in=%u out=%u performed=%llu\n",
                         i, int(c != nullptr), run, static_cast<unsigned long long>(owner.faults),
                         c ? c->send.written.load() : 0, c ? c->reply.written.load() : 0,
                         static_cast<unsigned long long>(owner.periods));
            previous = run;
            faults = owner.faults;
            peers = owner.connections;
        }
        cable.write();
        std::this_thread::sleep_until(start + nanoseconds(cable.frame * 1000000000ull / rate));
    }
    owner.summary();
    return owner.periods && !owner.faults && !owner.pluginFailures() ? 0 : 1;
}
