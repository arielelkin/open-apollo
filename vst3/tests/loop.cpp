// SPDX-License-Identifier: GPL-2.0-only
// Test-only, private session, no ALSA. A known transfer function for
// verifying latency, routing and bypass in a real VST3 host.
#include "owner.h"
#include "calibration.h"
#include "insert.h"
#include "parameters.h"
#include "control_port.h"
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

using ControlRequest = std::array<uint32_t, 8>;
using ControlReply = std::array<uint32_t, 5>;

static void answer(int fd, const ControlRequest& expected, const ControlReply& reply) {
    ControlRequest actual{};
    check(recv(fd, &actual, sizeof(actual), MSG_DONTWAIT) == sizeof(actual));
    check(actual == expected && send(fd, &reply, sizeof(reply), MSG_NOSIGNAL) == sizeof(reply));
}

static void controls() {
    std::array<int, 2> pair{};
    check(socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair.data()) == 0);
    ControlPort port(pair[0]);
    Channel first{}, second{};
    first.run.store(1);
    second.run.store(1);
    Positions initial{28672, 8192, 16384, 21823, 0}, latest{0, 32768, 0, 32768, 4};
    auto respond = [&](const ControlRequest& expected, const ControlReply& reply) {
        answer(pair[1], expected, reply);
    };
    ControlPoint requested{2, initial};
    check(port.tick(&first, 1, 1, requested));
    for (unsigned i = 0; i < 256; ++i) {
        requested = {4 + 2 * i, latest};
        check(port.tick(&first, 1, 1, requested) && !first.controls.confirmed.load());
    }
    respond({1, 1, 2, 28672, 8192, 16384, 21823, 0}, {1, 1, 2, 1, 65536});
    check(port.tick(&first, 1, 1, requested) && first.controls.confirmed.load() == 2);
    check(first.controls.needle.load() == 65536);
    // This message was for a previous connection with the same run ID.
    respond({1, 1, 514, 0, 32768, 0, 32768, 4}, {1, 1, 514, 1, 33});
    requested = {2, initial};
    check(port.tick(&second, 2, 1, requested) && second.controls.needle.load() == noNeedle);
    respond({2, 1, 2, 28672, 8192, 16384, 21823, 0}, {2, 1, 2, 0, 1234});
    check(port.tick(&second, 2, 1, requested) && !second.controls.confirmed.load());
    respond({2, 1, 2, 28672, 8192, 16384, 21823, 0}, {2, 1, 2, 1, 4096});
    check(port.tick(&second, 2, 1, requested) && second.controls.confirmed.load() == 2);
    check(second.controls.needle.load() == 4096);
    for (int i = 0; i < 7; ++i)
        check(port.tick(&second, 2, 1, requested));
    respond({2, 1, 2, 28672, 8192, 16384, 21823, 0}, {2, 1, 2, 0, 0});
    check(port.tick(&second, 2, 1, requested) && !second.controls.confirmed.load());
    respond({2, 1, 2, 28672, 8192, 16384, 21823, 0}, {2, 1, 4, 1, 4096});
    check(!port.tick(&second, 2, 1, requested)); // Never apply a mismatched reply.
    ControlPort paused(pair[0]);
    check(paused.tick(&second, 2, 1, requested));
    for (unsigned i = 1; i < (2 * rate + quantum - 1) / quantum; ++i)
        check(paused.tick(&second, 2, 1, requested));
    check(!paused.tick(&second, 2, 1, requested));
    close(pair[0]);
    close(pair[1]);
    for (int length : {0, 4, 24}) {
        check(socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair.data()) == 0);
        ControlPort incomplete(pair[0]);
        check(incomplete.tick(&second, 2, 1, requested));
        ControlRequest req{};
        check(recv(pair[1], &req, sizeof(req), MSG_DONTWAIT) == sizeof(req));
        if (length)
            check(send(pair[1], &req, length, MSG_NOSIGNAL) == length);
        close(pair[1]);
        check(!incomplete.tick(&second, 2, 1, requested));
        close(pair[0]);
    }
}

static void missedControl() {
    std::array<int, 2> pair{};
    check(socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair.data()) == 0);
    ControlPort port(pair[0]);
    Channel client{};
    client.controls.enabled.store(1);
    Insert plugin;
    plugin.setKnob(0, 4000);
    plugin.start(&client);
    Route route(fixtureLag);
    Samples in{}, out{};
    const auto run = client.run.load();
    const auto rev = plugin.revision();
    const ControlRequest request{1, run, rev, 4000, 0, 0, 0, 0};
    auto tick = [&] {
        return port.tick(&client, 1, route.playing(), route.target());
    };
    auto cycle = [&] {
        for (unsigned i = 0; i < quantum; ++i)
            check(plugin.sample(.125f, {}) == 0.f);
        auto result = route.cycle(client, in, out);
        check(out == Samples{} && tick());
        return result;
    };
    check(cycle() == Route::idle);
    int result = Route::idle;
    for (unsigned b = 1; b < delay / quantum && result == Route::idle; ++b) {
        answer(pair[1], request, {1, run, rev, 0, 4096});
        result = cycle();
    }
    check(result == Route::presetLate && client.controls.missedRun.load() == run);
    answer(pair[1], request, {1, run, rev, 0, 4096});
    check(cycle() == Route::idle && plugin.state() == presetMiss);
    check(!client.controls.confirmed.load() && client.controls.needle.load() == 4096);
    answer(pair[1], request, {1, run, rev, 1, noNeedle});
    for (int i = 0; i < 16; ++i)
        check(cycle() == Route::idle && plugin.state() == presetMiss);
    check(client.controls.confirmed.load() == rev && client.controls.needle.load() == noNeedle);
    check(!client.pluginFailures.load());
    pollfd idle{pair[1], POLLIN, 0};
    check(!poll(&idle, 1, 0));

    plugin.start(&client);
    const auto next = client.run.load();
    check(next && next != run);
    check(cycle() == Route::idle && plugin.state() == filling && !client.controls.confirmed.load());
    const ControlRequest nextRequest{1, next, rev, 4000, 0, 0, 0, 0};
    answer(pair[1], nextRequest, {1, next, rev, 1, 4096});
    for (int i = 0; i < 8; ++i)
        check(cycle() == Route::idle);
    check(client.controls.confirmed.load() == rev && client.controls.needle.load() == 4096);
    answer(pair[1], nextRequest, {1, next, rev, 0, 65537});
    check(!tick() && client.controls.confirmed.load() == rev && client.controls.needle.load() == 4096);
    close(pair[0]);
    close(pair[1]);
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
    // Close three timed-out attempts before the free worker can accept.
    for (int i = 0; i < 3; ++i)
        check(!client.connect());
    Connection abandoned;
    check(!abandoned.offer(listener));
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

// Five one-at-a-time edits exceed the startup deadline. Keep the
// delayed source until the owner confirms the preset. The next run
// must recheck the newest controls before any program reaches the DSP.
static void dynamicPreset(bool bypass) {
    int pair[2];
    check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair));
    ControlPort port(pair[0]);
    Channel client{};
    client.admission.store(Admission::ready);
    client.controls.enabled.store(1);
    Insert plugin;
    for (unsigned i = 0; i < 5; ++i)
        plugin.setKnob(i, i == 4 ? 1 : 1024);
    Route route(fixtureLag);
    Cable cable;
    unsigned edits = 0, restart = 0;
    bool missed = false;
    constexpr float x = .5f;
    const Levels levels{1.f, .125f, 1.f, bypass};
    for (unsigned b = 0; b < 200; ++b) {
        if (b == 40)
            plugin.setKnob(0, 2048);
        if (b == 165) {
            client.online.store(0);
            client.admission.store(Admission::fault);
        }
        plugin.follow(client, b == 0);
        if (!restart && client.run.load() == 2) {
            check(edits == 5 && missed);
            restart = b;
        }
        for (unsigned i = 0; i < quantum; ++i) {
            float expected = b < delay / quantum ? 0.f : x;
            if (restart && !bypass && b >= restart + delay / quantum) {
                const float fade = b == restart + delay / quantum ? float(i + 1) / quantum : 1.f;
                expected = b >= 165 ? 0.f : x + (x * gain * levels.receive - x) * fade;
            }
            check(plugin.sample(x, levels) == expected);
        }
        missed |= plugin.state() == settlingDSP;
        if (b >= 165)
            continue;
        cable.read(fixtureLag);
        check(route.cycle(client, cable.in, cable.out) >= 0);
        cable.write();
        if (!restart || !client.controls.confirmed.load())
            check(cable.out == Samples{});
        check(port.tick(&client, 1, route.playing(), route.target()));
        if (edits < 5 && b % 12 != 11)
            continue;
        ControlRequest req{};
        auto n = recv(pair[1], &req, sizeof(req), MSG_DONTWAIT);
        if (n < 0 && errno == EAGAIN)
            continue;
        check(n == sizeof(req) && req[1] == (restart ? 2u : 1u));
        check(req[3] == (restart ? 2048u : 1024u));
        if (!restart)
            ++edits;
        ControlReply ack{1, req[1], req[2], unsigned(edits == 5), 0};
        check(send(pair[1], &ack, sizeof(ack), 0) == sizeof(ack));
    }
    check(restart && plugin.state() == faultDSP && !client.pluginFailures.load());
    close(pair[0]);
    close(pair[1]);
}

// Ardour Dummy lost about eleven periods per 1400 blocks. Also stop
// callbacks for 64 ms between two passes, with the PCM still running.
static void idleClock(unsigned lag, bool bypass) {
    Channel client{};
    client.admission.store(Admission::ready);
    client.controls.enabled.store(1);
    Insert plugin;
    plugin.follow(client, true);
    const auto run = client.run.load();
    Route route(lag, true);
    Cable cable;
    Levels levels;
    levels.bypass = bypass;
    auto impulse = [](unsigned frame) {
        return frame == 100 * quantum + 17 || frame == 1400 * quantum + 23 ||
               frame == 2800 * quantum + 31;
    };
    unsigned frame = 0;
    for (unsigned period = 0; period < 3000; ++period) {
        const auto elapsed = period < 1411 ? period : std::max(period, 1423u) - 12;
        const auto callbacks = (elapsed + 1) * 700 / 1411;
        if (callbacks * 2 * quantum > frame) {
            if (frame == 1200 * quantum)
                plugin.setKnob(0, 4000);
            plugin.follow(client, false);
            for (unsigned i = 0; i < 2 * quantum; ++i, ++frame) {
                const float y = plugin.sample(impulse(frame) ? .5f : 0.f, levels);
                const float expected = frame >= delay && impulse(frame - delay) ?
                    .5f * (bypass ? 1.f : gain) : 0.f;
                check(y == expected);
            }
        }
        cable.read(lag);
        const auto result = route.cycle(client, cable.in, cable.out);
        check(result == Route::idle || result == Route::exchanged);
        client.controls.confirmed.store(route.target().revision);
        cable.write();
    }
    check(frame > 2801 * quantum + delay && route.target().revision == plugin.revision());
    check(run && client.run.load() == run && plugin.state() == live);
    check(!client.failed.load() && !client.pluginFailures.load());
}

// A missing reply always interrupts the run. Until the first wet
// return, the listener has heard only the delayed, untrimmed source.
static void dynamicInterruption(bool wet, bool bypass) {
    Channel client{};
    client.admission.store(Admission::ready);
    Insert plugin;
    Levels levels;
    levels.bypass = bypass;
    auto source = [](unsigned frame) { return float(1 + frame % 101) / 256.f; };
    const unsigned missing = delay + (wet ? quantum : 0);
    for (unsigned f = 0; f < missing + 2 * delay; ++f) {
        if (f % quantum == 0)
            plugin.follow(client, f == 0);
        if (wet && f == delay) {
            Block first{client.run.load(), 0, {}, {}};
            first.audio.fill(.03125f);
            check(client.reply.push(first));
        }
        const float y = plugin.sample(source(f), levels);
        if (f >= missing) {
            check(y == (wet && !bypass ? 0.f : source(f - delay)));
            check(plugin.state() == interrupted);
        } else if (f < delay)
            check(y == 0.f);
        else
            check(plugin.state() == live);
    }
    check(!client.run.load() && client.pluginFailures.load() == 1);
}

// Keep the dry clock running across an exhausted send. No other fault
// qualifies, and exhausting the new run before its first reply is final.
enum class Stall { repeat, corrupt, offline, spring, monoTail, stereo, oversized, stale, legacy, burst, missing };
static void dynamicStall(Stall mode) {
    Channel client{};
    client.admission.store(Admission::ready);
    auto title = compiledTitle;
    title.spring = mode == Stall::spring;
    if (mode == Stall::monoTail)
        title.code = 37;
    title.stereo = mode == Stall::stereo;
    Insert plugin(title);
    Route route(fixtureLag, !title.spring, title.hasTail() ? rate / 4 : 0);
    Samples in{}, out{};
    unsigned frame = 0;
    auto host = [&] {
        plugin.follow(client, !frame);
        auto source = [](unsigned f) { return float(f % 251 + 1) / 512.f; };
        for (unsigned i = 0; i < quantum; ++i, ++frame) {
            const float expected = frame < delay ? 0.f : source(frame - delay);
            check(plugin.sample(source(frame), {1.f, 1.f, 1.f, true}) == expected);
        }
    };
    auto exhaust = [&](unsigned run) {
        if (mode == Stall::corrupt)
            for (unsigned i = 0; i < 8; ++i)
                check(client.send.push({run, 900 + i, {}, {}}));
        int result = Route::exchanged;
        for (unsigned i = 0; i < 64 && result == Route::exchanged; ++i)
            result = route.cycle(client, in, out);
        check(result == (mode == Stall::corrupt ? Route::badQueue : Route::drained));
        check(client.failed.load() == run);
        check((client.online.load() == Channel::starved) == (mode != Stall::corrupt));
        host();
        check(plugin.state() == interrupted && !client.run.load() && client.pluginFailures.load() == run);
    };
    for (unsigned i = 0; i < 100; ++i) {
        host();
        check(route.cycle(client, in, out) >= 0);
    }
    check(plugin.state() == live);
    if (mode == Stall::legacy) {
        client.failed.store(1); // Old worker reports no cause.
        host();
    } else if (mode == Stall::missing) {
        Block discarded{};
        check(client.reply.pop(discarded) && client.reply.size() && client.send.size());
        host();
        check(!client.failed.load() && plugin.state() == interrupted);
    } else {
        exhaust(1);
    }
    if (mode == Stall::stale)
        client.failed.store(2);
    if (mode == Stall::burst) {
        for (unsigned i = 0; i <= delay / quantum; ++i)
            host(); // Catch-up callbacks arrive before the next PCM period.
        check(plugin.state() == interrupted && client.failed.load() == 1);
    }
    if (mode == Stall::offline)
        client.online.store(0);
    if (mode == Stall::oversized)
        plugin.follow(client, false, maxHostFrames + 1);
    if (mode == Stall::repeat) {
        for (unsigned i = 0; i < 40; ++i) {
            host();
            check(client.run.load() == 2 && plugin.state() == filling);
            if (!i)
                check(!client.reply.size());
            check(route.cycle(client, in, out) >= 0);
        }
        exhaust(2);
    }
    const unsigned failures = mode == Stall::repeat || mode == Stall::burst ? 2 : 1;
    for (unsigned i = 0; i < 64; ++i) {
        host();
        check(!client.run.load() && client.pluginFailures.load() == failures);
    }
}

// Two gaps on one live lease. The second run misses its preset deadline.
// Keep partial dry mix sample-aligned throughout, including both fades.
static void dynamicRearm() {
    Channel client{};
    client.admission.store(Admission::ready);
    client.controls.enabled.store(1);
    Insert plugin;
    Route route(fixtureLag, true);
    Cable cable;
    unsigned frame = 0;
    auto host = [&](unsigned run, unsigned block) {
        plugin.follow(client, !frame);
        auto source = [](unsigned f) { return float(f % 251 + 1) / 512.f; };
        for (unsigned i = 0; i < quantum; ++i, ++frame) {
            const float raw = frame < delay ? 0.f : source(frame - delay);
            const float dry = raw * .5f;
            const float from = run == 1 ? raw : dry;
            const float wet = dry + raw * gain * .5f;
            const float ramp = !run || block < delay / quantum ? 0.f :
                               block == delay / quantum ? float(i + 1) / quantum : 1.f;
            const float y = plugin.sample(source(frame), {1.f, 1.f, .5f, false});
            check(std::abs(y - (from + (wet - from) * ramp)) < 1e-6f);
        }
    };
    auto period = [&] {
        cable.read(fixtureLag);
        int result = route.cycle(client, cable.in, cable.out);
        cable.write();
        return result;
    };
    for (unsigned run : {1u, 3u, 4u}) {
        for (unsigned b = 0; b < 100; ++b) {
            host(run, b);
            check(client.run.load() == run && period() >= 0);
            check(client.online.load() == Channel::connected);
            if (!b) {
                check(!client.controls.confirmed.load());
                client.controls.confirmed.store(plugin.revision());
            }
        }
        check(plugin.state() == live);
        if (run == 4)
            break;
        for (unsigned i = 0; i < 64; ++i)
            period();
        check(client.online.load() == Channel::starved);
        host(0, 0);
        check(plugin.state() == interrupted && !client.run.load());
        check(period() == Route::idle && client.online.load() == Channel::starved);
        if (run == 1) {
            plugin.setKnob(0, 1024);
            for (unsigned i = 0; i < 80; ++i) {
                host(0, 0);
                check(client.run.load() == 2 && period() >= 0 && cable.out == Samples{});
            }
            check(client.controls.missedRun.load() == 2 && plugin.state() == settlingDSP);
            client.controls.confirmed.store(plugin.revision() - 1);
            host(0, 0);
            check(client.run.load() == 2 && plugin.state() == settlingDSP);
            client.controls.confirmed.store(plugin.revision());
        }
    }
    check(client.pluginFailures.load() == 2);
}

// Reject an oversized callback without changing the level that was
// already audible. A later transport restart must not replay an
// unattenuated block just because the first wet reply is fading in.
static void dynamicBudget() {
    Channel client{};
    client.admission.store(Admission::ready);
    Insert plugin;
    constexpr float loud = .75f;
    const Levels levels{1.f, .0625f, 1.f, false};
    plugin.follow(client, true, maxHostFrames + 1);
    check(plugin.state() == oversized && !client.demand.load());
    for (unsigned f = 0; f < delay + quantum; ++f)
        check(plugin.sample(loud, levels) == (f < delay ? 0.f : loud));
    plugin.follow(client, true);
    plugin.follow(client, false, maxHostFrames + 1);
    check(plugin.state() == oversized && !client.run.load());
    check(plugin.sample(loud, levels) == loud);

    for (unsigned run = 0; run < 2; ++run) {
        plugin.endRun();
        plugin.follow(client, true);
        for (unsigned i = 0; i < delay; ++i)
            check(plugin.sample(loud, levels) == (run ? 0.f : loud));
        Block first{client.run.load(), 0, {}, {}};
        first.audio.fill(loud);
        check(client.reply.push(first));
        for (unsigned i = 0; i < quantum; ++i) {
            const auto heard = plugin.sample(loud, levels);
            if (run || i == quantum - 1)
                check(heard == loud * levels.receive);
        }
        plugin.follow(client, false, maxHostFrames + 1);
        check(plugin.state() == oversized && !client.run.load());
        check(plugin.sample(loud, levels) == 0.f);
    }

    // Both setProcessing(false) and setActive(false) call stop(). On
    // reactivation the same processor can receive a new queued channel.
    Channel queued{};
    queued.admission.store(Admission::busy);
    plugin.stop();
    plugin.follow(queued, true);
    check(plugin.state() == busyDSP);
    for (unsigned f = 0; f < delay + quantum; ++f)
        check(plugin.sample(loud, levels) == 0.f);
    queued.admission.store(Admission::ready);
    plugin.follow(queued, false);
    for (unsigned f = 0; f < delay; ++f)
        check(plugin.sample(loud, levels) == 0.f);
    Block first{queued.run.load(), 0, {}, {}};
    first.audio.fill(loud);
    check(queued.reply.push(first));
    check(plugin.sample(loud, levels) == loud * levels.receive);
}

// In the JACK replay Ardour advanced twelve fewer blocks in one interval,
// then two fewer later. Absorb those scheduling gaps using the lag already
// measured for this lane. Every nonzero sample must stay at the same offset.
static void graphEdit(unsigned lag) {
    Channel client{};
    client.admission.store(Admission::ready);
    Insert plugin;
    plugin.follow(client, true);
    Route route(lag, true);
    Cable cable;
    auto signal = [](unsigned f) { return .25f + float(f % 5059) / 16384.f; };
    unsigned frame = 0;
    for (unsigned p = 0; p < 1200; ++p) {
        if (!(p % 2) && (p < 120 || p >= 132) && p != 416) {
            plugin.follow(client, false);
            for (unsigned i = 0; i < 2 * quantum; ++i, ++frame) {
                const float y = plugin.sample(signal(frame), {});
                if (frame < delay)
                    check(y == 0.f);
                else if (frame >= delay + quantum)
                    check(y == signal(frame - delay) * gain);
            }
        }
        cable.read(lag);
        auto result = route.cycle(client, cable.in, cable.out);
        check(result == Route::idle || result == Route::exchanged);
        cable.write();
    }
    check(plugin.state() == live && !client.pluginFailures.load() && !client.failed.load());
}

// Schedule the DAW independently of the hardware. Accelerate the clock
// mismatch so both correction directions fit in a short regression.
// With matched rates, lose 14 periods to a graph edit during training,
// then require enough lead for a second edit without any catch-up.
static void independentClocks(int ppm, unsigned burst, unsigned lag = 3793) {
    // At maximum lag an 8-period edit can leave just the head block.
    // Preserve exact time, surface the thin queue, and never read ahead.
    const bool thin = lag == Calibration::maxLag;
    Channel client{};
    client.admission.store(Admission::ready);
    Insert plugin;
    Route route(lag, true);
    Cable cable;
    std::array<float, 240> signal{};
    for (unsigned i = 0; i < signal.size(); ++i)
        signal[i] = float(.25 * std::sin(i * 6.283185307179586 * 91 / signal.size()));
    unsigned host = 0;
    double minimum = Queue::capacity;
    for (unsigned p = 0; p < (thin ? 5500u : 20000u); ++p) {
        unsigned elapsed = p;
        if (thin) {
            elapsed -= std::min(p, 127u) - std::min(p, 119u);
        } else if (ppm == 0) {
            elapsed -= std::min(p, 133u) - std::min(p, 119u);
            elapsed -= std::min(p, 18003u) - std::min(p, 17999u);
        } else if (ppm < 0) {
            // A second kind of graph edit occurs while the converter
            // is already reading across adjacent blocks.
            if (p == 18000)
                check(route.ppm() < 0.);
            elapsed -= std::min(p, 18001u) - std::min(p, 17999u);
        }
        const auto ticks = uint64_t(elapsed) * quantum * (1000000 + ppm);
        const auto callbacks = 1 + ticks / (1000000ull * burst);
        while (host < callbacks * burst) {
            plugin.follow(client, !host, burst);
            for (unsigned j = 0; j < burst; ++j, ++host) {
                Levels levels;
                levels.bypass = host % 49157 < 1024;
                const auto actual = plugin.sample(signal[host % signal.size()], levels);
                if (host < delay) {
                    check(actual == 0);
                    continue;
                }
                const auto index = host - delay;
                const auto x = signal[index % signal.size()];
                if (index % 49157 < 1024)
                    check(actual == x);
                else if (thin)
                    check(actual == gain * x);
                else
                    check(std::abs(actual - gain * x) < 1.e-6f);
            }
        }
        cable.read(lag);
        const auto result = route.cycle(client, cable.in, cable.out);
        check(result == Route::idle || result == Route::exchanged);
        cable.write();
        if (result == Route::exchanged)
            minimum = std::min(minimum, route.sendBlocks());
        if (!ppm && p == 17999)
            check(route.lead() > 5.);
    }
    check(plugin.state() == live && !client.pluginFailures.load() && !client.failed.load());
    if (thin)
        check(minimum == 1. && route.ppm() == 0.);
    else
        check(ppm > 0 ? route.ppm() > 0 : route.ppm() < 0);
}

enum class Gap { fixed, shortSilence, program, tail };

static void unsafeGap(Gap gap) {
    Channel client{};
    Insert plugin;
    plugin.start(&client);
    Route route(fixtureLag, gap != Gap::fixed);
    Samples in{}, out{};
    const unsigned blocks = gap == Gap::shortSilence ? 60 : 160;
    for (unsigned b = 0; b < blocks; ++b) {
        for (unsigned i = 0; i < quantum; ++i)
            plugin.sample(gap == Gap::program && b >= 120 ? .5f : 0.f, {});
        check(route.cycle(client, in, out) >= 0);
    }
    // A single least-significant bit on the return breaks verified silence.
    if (gap == Gap::tail)
        in[17] = 1.f / 8388608.f;
    // Expend only the blocks that are actually left. Lose the run on
    // the very next absent block even if it is expected to contain zeros.
    unsigned queued = client.send.size();
    check(queued > 0 && queued < delay / quantum);
    for (unsigned i = 0; i < queued; ++i) {
        check(route.cycle(client, in, out) == Route::exchanged);
        in.fill(0.f);
    }
    check(route.cycle(client, in, out) == Route::drained);
    check(client.failed.load() == client.run.load());
    check(plugin.sample(.25f, {}) == 0.f && plugin.state() == interrupted);
    check(client.pluginFailures.load() == 1 && !client.run.load());
}

static void drain(bool moreAudio) {
    Channel client{};
    Insert plugin;
    plugin.start(&client);
    Route route(fixtureLag);
    Cable cable;
    for (unsigned b = 0; b < 80; ++b) {
        for (unsigned i = 0; i < quantum; ++i)
            plugin.sample(.5f, {});
        cable.read(fixtureLag);
        check(route.cycle(client, cable.in, cable.out) >= 0);
        cable.write();
    }
    check(plugin.state() == live);
    while (client.send.size())
        check(route.cycle(client, cable.in, cable.out) == Route::exchanged);
    check(route.cycle(client, cable.in, cable.out) == Route::drained);
    check(client.failed.load() == client.run.load() && !client.pluginFailures.load());
    auto replies = client.reply.size();
    for (unsigned i = 0; i < 1000; ++i)
        check(route.cycle(client, cable.in, cable.out) == Route::idle &&
              cable.out == Samples{} && client.reply.size() == replies);
    if (moreAudio) {
        check(plugin.sample(.125f, {}) == 0.f && plugin.state() == interrupted);
        check(client.pluginFailures.load() == 1 && !client.run.load());
    } else {
        plugin.stop();
        plugin.start(&client);
        check(client.run.load() != client.failed.load() && !client.pluginFailures.load());
        check(plugin.sample(0.f, {}) == 0.f && plugin.state() == filling);
    }
    for (bool full : {false, true}) {
        Channel bad{};
        bad.run.store(1);
        if (full)
            for (unsigned i = 0; i < Queue::capacity; ++i)
                check(bad.reply.push({}));
        for (unsigned i = 0; i < 12; ++i)
            check(bad.send.push({1, full ? i : i + 1, {}, {}}));
        Route r(0);
        check(r.cycle(bad, cable.in, cable.out) == Route::badQueue && bad.failed.load() == 1);
    }
}

static void restart() {
    Channel c{};
    Route route(fixtureLag);
    Samples in{}, out{};
    c.controls.enabled.store(1);
    c.run.store(1);
    Block block{2, 0, {}, {37, {1, 2, 3, 4, 1}}};
    block.audio.fill(.25f);
    check(c.send.push(block));
    check(route.cycle(c, in, out) == Route::idle); // First block raced the old run.
    c.run.store(2);
    for (unsigned i = 1; i < 16; ++i)
        check(c.send.push({2, i, {}, {38, {1, 2, 3, 4, 2}}}));
    for (int i = 0; i < 6; ++i) {
        check(route.cycle(c, in, out) == Route::idle && out == Samples{});
        check(route.target().revision == 37);
        c.controls.confirmed.store(36); // An old ack cannot release audio.
    }
    c.controls.confirmed.store(37);
    check(route.cycle(c, in, out) == Route::exchanged && out == block.audio);
    check(route.cycle(c, in, out) == Route::exchanged && route.target().revision == 38);
    check(route.target().positions[4] == 2);
    Insert plugin;
    plugin.start(&c);
    plugin.checkHostBlock(2048);
    check(plugin.state() == filling);
    plugin.checkHostBlock(2049);
    check(plugin.state() == oversized && !c.run.load());
    check(normalized(ratio, .15) == 0. && normalized(ratio, .39) == .25);
    check(normalized(ratio, .6) == .75 && normalized(ratio, 1.) == 1.);
    for (auto id : {drive, outputLevel, attack, releaseTime}) {
        check(normalized(id, defaults[id]) == defaults[id]);
        for (unsigned raw = 0; raw <= 32768; ++raw) {
            double value = normalized(id, raw / 32768.);
            auto grid = ((raw + 32) / 64) * 64;
            check(value * 32768 == (id == releaseTime && grid == 21824 ? 21823 : grid));
            check(normalized(id, value) == value);
        }
    }
}

static void restore(unsigned lag, unsigned audibleAt, unsigned ackAt, bool misses,
                    unsigned burst = quantum, bool adaptive = false) {
    Channel client{};
    client.controls.enabled.store(1);
    Insert plugin;
    plugin.setKnob(0, 4000);
    plugin.start(&client);
    Route route(lag, adaptive);
    Cable cable;
    bool late = false;
    unsigned host = 0;
    const unsigned start = audibleAt * quantum + 17;
    for (unsigned b = 0; b < 160; ++b) {
        if (b == ackAt)
            client.controls.confirmed.store(plugin.revision());
        while (host < (b + 1) * quantum) {
            plugin.checkHostBlock(burst);
            for (unsigned i = 0; i < burst; ++i, ++host) {
                const auto dry = host >= start ? .25f : 0.f;
                const auto expected = !misses && host >= start + delay ? gain * .25f : 0.f;
                check(plugin.sample(dry, {}) == expected);
            }
        }
        cable.read(lag);
        auto result = route.cycle(client, cable.in, cable.out);
        if (result == Route::presetLate)
            late = true;
        check(result >= 0);
        if (b < ackAt || misses)
            check(cable.out == Samples{});
        cable.write();
    }
    check(late == misses && plugin.state() == (misses ? presetMiss : live));
    check(client.pluginFailures.load() == 0);
    if (misses) {
        plugin.start(&client);
        check(client.run.load() != client.failed.load());
        // The rejected run produced no audio. The next one confirms the
        // already-applied preset as soon as the owner sees the new ticket.
        for (unsigned b = 0; b < 96; ++b) {
            for (unsigned i = 0; i < quantum; ++i)
                check(plugin.sample(.125f, {}) == (b < delay / quantum ? 0.f : .125f * gain));
            cable.read(lag);
            check(route.cycle(client, cable.in, cable.out) >= 0);
            client.controls.confirmed.store(plugin.revision());
            cable.write();
        }
        check(plugin.state() == live && !client.pluginFailures.load());
    } else {
        plugin.checkHostBlock(maxHostFrames + 1);
        check(plugin.state() == oversized && client.pluginFailures.load() == 1);
    }
}

static void reviseAtFirstAudio(unsigned lag) {
    Channel client{};
    client.controls.enabled.store(1);
    Insert plugin;
    plugin.setKnob(0, 4000);
    const auto silentRevision = plugin.revision();
    plugin.start(&client);
    Route route(lag);
    Cable cable;
    constexpr unsigned audibleAt = 32, releaseAt = audibleAt + 13, offset = 17;
    constexpr unsigned firstSample = audibleAt * quantum + offset;
    bool held = false;
    for (unsigned b = 0; b < 96; ++b) {
        if (b == 16) {
            check(route.target().revision == silentRevision);
            client.controls.confirmed.store(silentRevision);
        }
        if (b == audibleAt)
            plugin.setKnob(0, 8000);
        if (b == releaseAt) {
            check(held);
            client.controls.confirmed.store(plugin.revision());
        }
        for (unsigned i = 0; i < quantum; ++i) {
            const auto frame = b * quantum + i;
            check(plugin.sample(frame >= firstSample ? .25f : 0.f, {}) ==
                  (frame >= firstSample + delay ? .25f * gain : 0.f));
        }
        cable.read(lag);
        auto result = route.cycle(client, cable.in, cable.out);
        check(result == Route::idle || result == Route::exchanged);
        if (b < releaseAt) {
            check(cable.out == Samples{});
            if (route.target().revision != silentRevision) {
                check(route.target().revision == plugin.revision() && result == Route::idle);
                held = true;
            }
        } else if (b == releaseAt) {
            check(result == Route::exchanged);
            for (unsigned i = 0; i < quantum; ++i)
                check(cable.out[i] == (i >= offset ? .25f : 0.f));
        }
        cable.write();
    }
    check(plugin.state() == live && !client.pluginFailures.load());
}

static void prefetchBetweenRuns() {
    Channel client{};
    Insert plugin;
    Route route(fixtureLag);
    Cable cable;
    const Levels half{1.f, 1.f, .5f, false};
    constexpr unsigned pause = 17;
    for (float x : {.25f, .5f}) {
        if (x == .5f) {
            plugin.start(nullptr, realtimeOnly);
            for (unsigned i = 0; i < pause; ++i)
                check(plugin.sample(.75f, half) == .125f);
        }
        plugin.start(&client);
        for (unsigned b = 0; b < delay / quantum + 3; ++b) {
            for (unsigned i = 0; i < quantum; ++i) {
                const auto f = b * quantum + i;
                // Only queued dry samples survive the mode change. In
                // particular, never replay the previous run's wet block.
                const float carry = x == .25f ? 0.f : f < delay - pause ? .125f : .375f;
                check(plugin.sample(x, half) == (f < delay ? carry : x * (.5f + .5f * gain)));
            }
            cable.read(fixtureLag);
            check(route.cycle(client, cable.in, cable.out) >= 0);
            cable.write();
        }
        check(plugin.state() == live && !client.pluginFailures.load());
    }
}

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
        restart();
        controls();
        missedControl();
        dynamicPreset(false);
        dynamicPreset(true);
        for (bool wet : {false, true})
            for (bool bypass : {false, true})
                dynamicInterruption(wet, bypass);
        prefetchBetweenRuns();
        drain(false);
        drain(true);
        for (auto gap : {Gap::fixed, Gap::shortSilence, Gap::program, Gap::tail})
            unsafeGap(gap);
        graphEdit(3793);
        graphEdit(4139);
        independentClocks(-300, 512);
        independentClocks(300, maxHostFrames);
        independentClocks(0, 512);
        independentClocks(0, maxHostFrames, Calibration::maxLag);
        restore(Calibration::maxLag, 0, 8, false, maxHostFrames, true);
        restore(Calibration::maxLag, 0, 24, true, maxHostFrames, true);
        for (auto mode : {Stall::repeat, Stall::corrupt, Stall::offline, Stall::spring, Stall::monoTail,
                          Stall::stereo, Stall::oversized, Stall::stale, Stall::legacy, Stall::burst, Stall::missing})
            dynamicStall(mode);
        dynamicRearm();
        dynamicBudget();
        for (unsigned lag : {fixtureLag, Calibration::maxLag}) {
            idleClock(lag, false);
            idleClock(lag, true);
            reviseAtFirstAudio(lag);
            restore(lag, 0, 8, false);
            for (auto burst : {64u, 256u, 512u, 997u, 1024u, 2048u}) {
                restore(lag, 48, 47, false, burst);  // 251 ms restore during silence.
                restore(lag, 0, 47, true, burst);    // Immediate audio cannot use a partial preset.
            }
            restore(lag, 48, 60, false);  // Hold a nonzero first block near the deadline.
            restore(lag, 48, 110, true);  // No release of audio with the wrong preset.
            restore(lag, 0, 90, true);
        }
        for (unsigned lag : {256, 2048, 2059, 3019, 4095, 6143, 6144})
            roundtrip(lag);
        for (auto lag : {Calibration::minLag, 2049u, fixtureLag, Calibration::maxLag}) {
            Calibration cal;
            check(!cal.measure());
            for (unsigned i = lag; i < cal.frames; ++i)
                cal.captured[i] = gain * floating(cal.stimulus(i - lag));
            check(cal.measure() == lag);
            const auto peak = cal.readout(cal.second);
            check(peak.lag == lag && peak.projection == gain * floating(cal.amplitude) && peak.correlation == 1);
            cal.captured.fill(0.f);
            for (unsigned i = lag; i < cal.frames; ++i)
                cal.captured[i] = floating(cal.stimulus(i - lag - (i >= cal.second + lag)));
            check(!cal.measure());
            if (lag < cal.maxLag)
                check(cal.readout(cal.first).lag == lag && cal.readout(cal.second).lag == lag + 1);
        }
        Calibration cal;
        const auto silent = cal.readout(cal.first);
        check(!silent.lag && !silent.projection && !silent.correlation && !cal.capturePeak());
        for (unsigned i = fixtureLag; i < cal.frames; ++i)
            cal.captured[i] = floating(cal.stimulus(i - fixtureLag)) / 2048;
        check(!cal.measure());
        const auto weak = cal.readout(cal.first);
        check(weak.lag == fixtureLag && weak.projection == floating(cal.amplitude) / 2048 && weak.correlation == 1);
        // Strict pilot detection rejects inversion and a split peak.
        for (float weight : {-1.f, .5f}) {
            for (unsigned i = fixtureLag; i < cal.frames; ++i) {
                unsigned t = i - fixtureLag;
                cal.captured[i] = weight * floating(cal.stimulus(t));
                if (weight > 0)
                    cal.captured[i] += weight * floating(cal.stimulus(t - 1));
            }
            check(!cal.measure());
            for (auto start : {cal.first, cal.second}) {
                const auto peak = cal.readout(start);
                if (weight < 0)
                    check(peak.lag == fixtureLag && peak.projection == -floating(cal.amplitude) && peak.correlation == -1);
                else
                    check(peak.projection > 1e-5 && peak.correlation > 0 && peak.correlation < .8);
            }
        }
        static_assert(Calibration::maxLag == 6144);
        for (auto lag : {Calibration::minLag - 1, Calibration::maxLag + 1, 8192u, 10000u}) {
            Calibration cal;
            for (unsigned i = lag; i < cal.frames; ++i)
                cal.captured[i] = gain * floating(cal.stimulus(i - lag));
            check(!cal.measure());
            if (lag == 8192)
                check(!cal.readout(cal.first).lag && !cal.readout(cal.second).lag && cal.capturePeak() > 0);
            if (lag == 10000) {
                // The first marker is late enough to look like an inverted second marker.
                const auto late = cal.readout(cal.second);
                check(!cal.readout(cal.first).lag && late.lag == lag - (cal.second - cal.first));
                check(late.correlation == -1);
            }
        }
        check(fixed(1) == 2147483392 && fixed(-1) == INT32_MIN);
        uint64_t clipped = 0;
        check(fixed(1.05f, &clipped) == 2147483392 && fixed(-1.05f, &clipped) == INT32_MIN);
        check(fixed(-1.f, &clipped) == INT32_MIN && fixed(0, &clipped) == 0 && clipped == 2);
        check(fixed(NAN) == 0 && fixed(INFINITY) == 0);
        std::puts("PASS sample positions, gain, mix, bypass, loss, restart and control handoff");
        return 0;
    }
    const char* name = std::getenv("OPEN_APOLLO_1176_SESSION");
    if ((argc != 3 && argc != 4) || std::strcmp(argv[1], "--serve") || !name ||
        std::strncmp(name, "test-", 5) != 0)
        return 2;
    int seconds = std::atoi(argv[2]);
    check(seconds > 0 && seconds < 600);
    Owner owner(fixtureLag, true);
    ControlPort supervisor(argc == 4 ? std::atoi(argv[3]) : -1);
    check(owner.listener >= 0);
    Cable cable;
    std::fprintf(stderr, "TEST READY\n");
    auto start = steady_clock::now();
    uint32_t previous = 0;
    uint64_t faults = 0, peers = 0;
    float trim = 1.f;
    for (int i = 0; i < int(rate) * seconds; i += quantum) {
        cable.read(fixtureLag);
        owner.exchange(cable.in, cable.out);
        auto* c = owner.client.audio;
        const auto run = c ? c->run.load() : 0;
        if (argc == 4) {
            check(supervisor.tick(c, uint32_t(owner.connections), owner.route.playing(), owner.route.target()));
            // With a test supervisor, move a linear fader on confirmed
            // Output changes. This tests automation, never compression.
            const auto& target = owner.route.target();
            if (run && target.revision && c->controls.confirmed.load() == target.revision)
                trim = std::pow(10.f, 3.f * (float(target.positions[1]) / maxima[1] - .625f));
            for (float& sample : cable.out)
                sample *= trim;
        } else if (run) {
            // Fixture-only echo. This reports parameter transfer, not audio
            // processing. No hardware and no synthetic gain-reduction meter.
            auto v = owner.route.target().positions;
            auto rev = owner.route.target().revision;
            if (rev && rev != c->controls.confirmed.load()) {
                std::fprintf(stderr, "CONTROL %llu %u %u %u %u %u %u %u\n",
                             static_cast<unsigned long long>(owner.connections), run, rev,
                             v[0], v[1], v[2], v[3], v[4]);
                c->controls.confirmed.store(rev);
            }
        }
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
    return owner.periods && !owner.faults && !owner.presetMisses && !owner.pluginFailures() ? 0 : 1;
}
