// SPDX-License-Identifier: GPL-2.0-only
#include "live_fixture.h"
#include <pthread.h>

// Concurrent processors. Distinct signed sequences and nonperiod
// delays catch a misplaced frame, swapped returns and shared queue state.
struct Track {
    Connection endpoint;
    const Title& spec;
    Insert plugin;
    unsigned lane, sequence, code, knob, previous = 0, blocks = 0, began = 0, replies = 0;
    uint32_t needle = sequence * 100;
    unsigned run = 1;
    int edits = -1;
    bool paused = false;
    unsigned toneStart = UINT32_MAX;
    unsigned bypass = UINT32_MAX;
    unsigned silence = UINT32_MAX, receivedTail = 0;
    static constexpr unsigned echoOffset = 19000;
    std::array<float, 64> tone{};

    void beginDrift() {
        toneStart = blocks * quantum;
        const double step = (lane + 3) * 6.283185307179586 / tone.size();
        for (unsigned i = 0; i < tone.size(); ++i)
            tone[i] = float((lane ? -.125 : .25) + .0625 * std::sin(i * step));
    }

    // EQs, strips and time effects have title-specific grids, including
    // short banks and discrete selectors. Padding stays zero on the wire.
    static bool gridPair(const Title& effect) {
        return effect.stereoInsert() && effect.code >= 50;
    }

    Track(unsigned lane, unsigned seq, unsigned code, unsigned knob)
        : spec(title(code)), plugin(spec), lane(lane), sequence(seq), code(code), knob(knob) {
        check(endpoint.connect(spec));
        plugin.setKnob(0, knob);
        if (gridPair(spec))
            for (unsigned i = 1; i < spec.wireCount(); ++i)
                plugin.setKnob(i, spec.preset[i]);
    }
    Message message(unsigned op) const {
        const auto wireCode = op == 1 && code == 11 ? 0x060bu : code;
        return {op, sequence, lane << 16 | wireCode};
    }
    float source(unsigned t) const {
        if (t >= toneStart)
            return tone[t % tone.size()];
        return (lane ? -.125f : .25f) + float((t * 13 + sequence) % 257) / 8192.f;
    }
    float rightInput(unsigned t) const {
        // Distinct right channel and a right-only leading attack.
        return t >= toneStart ? tone[(t + 13) % tone.size()] * -.5f :
               .25f - float((t * 29 + 7) % 521) / 8192.f;
    }
    void stereoSample(unsigned sample) {
        auto left = [&](unsigned t) {
            return (code == 11 && t < began * quantum + 3 * quantum) || t >= silence ? 0.f : source(t);
        };
        auto right = [&](unsigned t) { return t >= silence ? 0.f : rightInput(t); };
        Levels levels;
        levels.bypass = sample >= bypass;
        const auto output = plugin.sample(left(sample), right(sample), levels);
        const auto due = sample - delay;
        const bool dry = sample >= delay && due >= bypass;
        // A pending fully wet send must never double the original mix.
        const bool wet = began && sample >= began * quantum + delay;
        const float ramp = wet ? std::min(1.f, float(due - began * quantum + 1) / quantum) : 0.f;
        const float fallback = spec.stereoInsert() && sample >= delay ? 1.f - ramp : 0.f;
        const float a = dry ? 1.f : fallback + ramp / (lane ? 4 : 2);
        const float b = dry ? 1.f : fallback + ramp / 4;
        check(std::abs(output[0] - a * left(due)) < 1e-6f);
        if (sample >= delay && due >= silence && output[1] != 0.f) {
            check(output[1] == floating(1 << 20));
            check(due == silence + echoOffset);
            ++receivedTail;
        } else {
            check(std::abs(output[1] - b * right(due)) < 1e-6f);
        }
    }
    void process() {
        if (!endpoint.audio || endpoint.audio->lifetime.load() != Lifetime::attached)
            return;
        auto& channel = *endpoint.audio;
        plugin.follow(channel, !blocks);
        if (!began && channel.run.load())
            began = blocks;
        for (unsigned i = 0; i < quantum; ++i) {
            unsigned sample = blocks * quantum + i;
            if (spec.stereo) {
                stereoSample(sample);
                continue;
            }
            float expected = sample < delay ? 0.f : source(sample - delay);
            if (run > 1 && sample < began * quantum + delay)
                expected = 0.f; // No full-level substitute for missing wet audio.
            if (began && sample >= began * quantum + delay) {
                unsigned pos = sample - began * quantum - delay;
                auto wet = expected / (lane ? 4 : 2);
                const float from = run == 1 ? expected : 0.f;
                expected = pos < quantum ? from + (wet - from) * (float(pos + 1) / quantum) : wet;
            }
            const float actual = plugin.sample(source(sample), {});
            check(sample >= toneStart ? std::abs(actual - expected) < 1e-6f : actual == expected);
        }
        check(channel.pluginFailures.load() == run - 1 && channel.failed.load() != run);
        ++blocks;
    }
    void controls() {
        if (edits < 0 || paused)
            return;
        uint32_t req[4 + Positions{}.size()]{};
        auto n = recv(edits, req, sizeof(req), MSG_DONTWAIT | MSG_TRUNC);
        if (n < 0 && errno == EAGAIN)
            return;
        const auto words = 3 + bool(code) + spec.wireCount();
        check(n == ssize_t(words * sizeof(uint32_t)) && (!code || req[0] == code));
        auto* ticket = req + bool(code);
        check(ticket[0] == sequence && ticket[1] == run && ticket[2]);
        check(ticket[3] == knob || (previous && ticket[3] == previous));
        if (code == 12 && ticket[3] == 4096)
            check(ticket[4] == 2 && ticket[5] == 8192 && !ticket[6] && !ticket[7]);
        if (code >= 42 && code <= 45 && ticket[3] == 4096) {
            check(ticket[4] == 8192 && ticket[5] == (code == 44 ? 16384u : 1u));
            check(ticket[6] == (code <= 43 ? 16384u : 0u) && !ticket[7]);
        }
        if (code >= 46 && code <= 49 && ticket[3] == 8192)
            check(ticket[4] == 16384 && ticket[5] == 8192 && ticket[6] == 8192 && ticket[7] == 3);
        if (gridPair(spec)) {
            for (unsigned i = 0; i < spec.wireCount(); ++i) {
                check(ticket[3 + i] <= spec.limits[i]);
                check(ticket[3 + i] == spec.quantize(i, ticket[3 + i]));
                if (i)
                    check(ticket[3 + i] == (ticket[3] == editCell() ? alternate(i) : spec.preset[i]));
            }
        }
        previous = ticket[3];
        uint32_t ack[]{ticket[0], ticket[1], ticket[2], 1, needle};
        check(send(edits, ack, sizeof(ack), MSG_NOSIGNAL) == sizeof(ack));
        ++replies;
    }
    unsigned editCell() const {
        // Reflection Engine puts the factory Mix in the top cell.
        // Exercise a different position, distinct from the initial step.
        const auto top = spec.quantize(0, spec.limits[0]);
        return top == spec.preset[0] ? spec.quantize(0, 0) : top;
    }
    unsigned alternate(unsigned i) const {
        return spec.preset[i] * 2 >= spec.limits[i] ? 0 : spec.limits[i];
    }
    void verified() {
        check(began && plugin.state() == live && replies > 1 && previous == knob);
        check(endpoint.audio->limitation.load() == Limit::none);
        check(endpoint.audio->controls.needle.load() == needle);
        check(endpoint.audio->controls.confirmed.load() == plugin.revision());
    }
    void restartAfterGap() {
        auto& channel = *endpoint.audio;
        check(channel.failed.load() == run && channel.run.load() == run);
        plugin.follow(channel, false);
        for (unsigned i = 0; i < quantum; ++i)
            check(plugin.sample(source(blocks * quantum + i), {}) == 0.f);
        check(plugin.state() == interrupted && channel.online.load() == Channel::starved);
        check(!channel.run.load() && channel.pluginFailures.load() == run);
        plugin.setKnob(0, knob += 64);
        plugin.follow(channel, false);
        began = ++blocks;
        ++run;
        check(channel.run.load() == run);
    }
    void disconnect() {
        plugin.stop();
        endpoint.close();
    }
    void park() {
        plugin.stop();
        endpoint.audio->demand.store(0);
        endpoint.audio->lifetime.store(Lifetime::releaseRequested);
    }
    ~Track() { if (edits >= 0) close(edits); }
};

int main(int argc, char** argv) {
    const std::string_view mode = argc == 2 ? argv[1] : "";
    const bool dryHold = mode == "dry-tail" || mode == "cancel-tail";
    const bool queuedInput = mode == "input-queue" || mode == "input-stop";
    const bool monoTail = mode == "mono-tail";
    const Title* busTitle = nullptr;
    const Title* precision = nullptr;
    for (const auto& spec : liveTitles) {
        if (spec.stereoInsert() && mode == spec.key)
            busTitle = &spec;
        if (!spec.stereo && spec.precisionTimeEffect() && mode == spec.key)
            precision = &spec;
    }
    const bool inputs = precision || monoTail || mode == "input" || mode == "input-fault" || queuedInput;
    const bool paired = busTitle || mode == "input";
    const unsigned pairCode = busTitle ? busTitle->code : 12;
    const bool grid = busTitle && Track::gridPair(*busTitle);
    const unsigned firstCell = grid ? busTitle->quantize(0, busTitle->steps[0]) : 1024;
    const auto pairKeys = std::string("1176,gray,") + (busTitle ? busTitle->key : "eqpst");
    const auto precisionKeys = std::string("1176,gray,") + (precision ? precision->key : "");
    const bool stereo = paired || dryHold || mode == "tail" || mode == "stereo";
    check(argc == 1 || (argc == 2 && (stereo || mode == "four" || inputs)));
    const unsigned lanes = argc == 2 ? 4 : 2;
    auto name = "test-dual-" + std::to_string(getpid());
    check(!setenv(OA_ENV "_SESSION", name.c_str(), 1));
    check(!unsetenv(OA_ENV "_PEER_UID"));
    if (mode == "stereo") {
        const auto& current = title(11);
        auto legacy = current;
        legacy.limits[5] = 0;
        check(current.wireCount() == 6 && legacy.wireCount() == 5);
        int listener = listenLive(current, name.c_str());
        check(listener >= 0);
        auto reject = [&](const Title& worker, const Title& plugin) {
            Connection owner, client;
            std::thread server([&] {
                pollfd ready{listener, POLLIN, 0};
                check(poll(&ready, 1, 1000) == 1 && owner.offer(listener, &worker));
            });
            check(!client.connect(plugin));
            server.join();
            check(!client.audio && client.socket == -1 && owner.gone());
            check(!owner.audio->demand.load() && !owner.audio->run.load());
        };
        reject(legacy, current);
        reject(current, legacy);
        close(listener);
    }
    int service[2], ready[2], monitor[2], line[2];
    for (auto pair : {service, ready, monitor})
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair));
    check(!pipe(line));
    check(dup2(monitor[0], STDIN_FILENO) == STDIN_FILENO);
    check(dup2(line[1], STDOUT_FILENO) == STDOUT_FILENO);
    int32_t capture[quantum * INPUTS]{}, sendLane[4 * quantum]{}, packet[quantum * OUTPUTS]{};
    int32_t output[quantum * OUTPUTS], dry[quantum * 2];
    unsigned lag[]{3793, 4139, 3703, 4837};
    if (stereo) {
        lag[1] = lag[0];
        lag[2] = lag[3];
    }
    int32_t cable[4][Calibration::maxLag]{};
    unsigned period = 0;
    Track* tracks[4]{};
    bool crossed = false;
    bool probing = true;
    bool liveLeak = false;
    unsigned reflection = UINT32_MAX, echoLane = 0;
    unsigned silentLane = 4, echoFrame = UINT32_MAX;
    bool armEcho = false, stuckRight = false;
    unsigned pilots = 0;
    auto step = [&](LiveSession& session, bool threaded = false) {
        if (!threaded)
            for (auto* t : tracks)
                if (t)
                    t->process();
        for (unsigned i = 0; i < quantum; ++i) {
            unsigned frame = period * quantum + i;
            auto* p = capture + i * INPUTS;
            p[0] = frame;
            p[1] = -int(frame);
            for (unsigned l = 0; l < lanes; ++l)
                p[4 + l] = l == silentLane ? 0 : cable[l][frame % lag[l]];
            if (crossed)
                p[4] = -p[3 + lanes];
            if (liveLeak)
                p[5] = p[4];
            if (period == reflection && !i)
                p[4 + echoLane] = 1 << 20;
            if (frame == echoFrame || (stuckRight && !i))
                p[4 + echoLane] = 1 << 20;
        }
        check(send(monitor[1], packet, sizeof(packet), 0) == sizeof(packet));
        std::fill_n(sendLane, lanes * quantum, INT32_MAX);
        check(session.period(capture, sendLane, output, {3321, 3065, oa_monotonic_ns()}) == 0);
        oa_insert_start pull{};
        check(recv(monitor[1], &pull, sizeof(pull), MSG_TRUNC) == (period ? 8 : 16));
        check(pull.completed == period && pull.lead == (period ? 0u : 3321u));
        check(read(line[0], dry, sizeof(dry)) == sizeof(dry));
        for (unsigned i = 0; i < quantum; ++i) {
            check(dry[2 * i] == capture[i * INPUTS] && dry[2 * i + 1] == capture[i * INPUTS + 1]);
            auto frame = period * quantum + i;
            for (unsigned l = 0; l < lanes; ++l) {
                int32_t value = sendLane[l * quantum + i];
                if (inputs && !probing && !tracks[l] && !(l == 3 && tracks[2]))
                    check(!value); // Physical operations never inject a pilot.
                if (armEcho && l == echoLane && !value) {
                    echoFrame = frame + lag[l] + Track::echoOffset;
                    armEcho = false;
                }
                cable[l][frame % lag[l]] = value / (l ? 4 : 2);
                if (probing && value) {
                    check(pilots / 510 == l);
                    ++pilots;
                }
            }
        }
        check(std::equal(std::begin(packet), std::end(packet), output));
        for (auto* t : tracks)
            if (t)
                t->controls();
        ++period;
        if (!threaded)
            usleep(200);
    };
    auto start = [&](LiveSession& session, char expected) {
        period = pilots = 0;
        check(session.start(name.c_str(), monoTail ? "1176,cs1,realverb,gray" :
                            precision ? precisionKeys.c_str() : paired ? pairKeys.c_str() :
                            stereo ? "1176,gray,bx20st" : "1176,gray"));
        char result = 0;
        while (recv(ready[1], &result, 1, MSG_DONTWAIT) < 0) {
            check(errno == EAGAIN && period < 1500);
            step(session);
        }
        check(result == expected && pilots == lanes * 510);
    };
    {
        LiveSession invalid(service[0], ready[0], 3);
        check(!invalid.start(name.c_str(), "1176"));
        LiveSession unsupported(service[0], ready[0], 2);
        check(!unsupported.start(name.c_str(), busTitle ? busTitle->key : paired ? "eqpst" : "bx20"));
    }
    int bad[2];
    check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, bad));
    {
        LiveSession leak(bad[0], ready[0], lanes);
        // Only cross the last pilot. V1 must first calibrate normally.
        crossed = false;
        check(leak.start(name.c_str(), "1176"));
        char result = 0;
        while (recv(ready[1], &result, 1, MSG_DONTWAIT) < 0) {
            check(errno == EAGAIN && period < 1500);
            crossed = period >= (lanes - 1) * Calibration::frames / quantum;
            step(leak);
        }
        check(result == 'D' && pilots == lanes * 510);
        crossed = false;
    }
    close(bad[0]);
    close(bad[1]);

    int console[2]{-1, -1};
    if (inputs) {
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, console));
        LiveSession unsupported(service[0], ready[0], 2, console[0]);
        check(!unsupported.start(name.c_str(), "1176"));
    }
    const bool loadStatus = mode == "input";
    LiveSession session(service[0], ready[0], lanes, console[0], loadStatus);
    start(session, 'R');
    probing = false;
    packet[0] = INT32_MAX;
    packet[1] = INT32_MIN;
    capture[2] = INT32_MAX;
    auto run = [&](unsigned count) {
        for (unsigned i = 0; i < count; ++i)
            step(session);
    };
    auto command = [&](Message expected, int fd = -1) {
        if (loadStatus && (expected[0] == 1 || expected[0] == 4))
            expected[2] |= 1u << 30;
        Message got{};
        for (unsigned n = 0;; ++n) {
            auto bytes = recv(fd < 0 ? service[1] : fd, &got, sizeof(got), MSG_DONTWAIT | MSG_TRUNC);
            if (bytes >= 0) {
                check(bytes == sizeof(got) && got == expected);
                return;
            }
            check(errno == EAGAIN && n < 2000);
            step(session);
        }
    };
    auto tail = [&](Track& t, unsigned offset) {
        echoLane = t.lane + t.spec.stereo;
        if (t.spec.precisionLongDelay()) {
            // Seven echoes at 1.5 s plus block rounding.
            // The final quiet interval passes the 12 s decay mark.
            constexpr auto interval = (3 * rate / 2 + quantum - 1) / quantum + 1;
            for (unsigned i = 0; i < 7; ++i) {
                reflection = period + interval - 1;
                run(interval);
            }
            return interval;
        }
        reflection = period + offset;
        return rate / (2 * quantum);
    };
    auto activate = [&](Track& t) {
        t.edits = reply(service[1], t.message(1));
        t.paused = title(t.code).hasTail();
        command(t.message(2));
        if (t.paused) {
            // A reflection on only the right must restart the common window.
            check(send(t.edits, "W", 1, MSG_NOSIGNAL) == 1);
            const auto window = tail(t, 74);
            char ack = 0;
            while (recv(t.edits, &ack, 1, MSG_DONTWAIT | MSG_TRUNC) < 0) {
                check(errno == EAGAIN && period < reflection + 1000);
                step(session);
            }
            check(ack == 'Q' && period > reflection + window);
            t.paused = false;
        }
        reply(service[1], t.message(2));
        for (unsigned i = 0; !t.began; ++i) {
            check(i < 1000);
            step(session);
        }
        run(100);
        t.verified();
    };
    auto release = [&](Track& t, bool park = false) {
        if (park)
            t.park();
        else
            t.disconnect();
        const auto window = t.spec.hasTail() ? tail(t, 64) : 0u;
        command(t.message(3));
        if (window)
            check(period > reflection + window);
        tracks[t.lane] = nullptr;
        close(t.edits);
        t.edits = -1;
        if (park)
            check(t.endpoint.audio->lifetime.load() == Lifetime::releaseRequested);
        reply(service[1], t.message(3));
        if (park) {
            for (unsigned n = 0; t.endpoint.audio->lifetime.load() != Lifetime::released; ++n) {
                check(n < 1000);
                step(session);
            }
            check(t.endpoint.audio->admission.load() == Admission::waiting);
        }
    };

    // Race each DAW callback against the PCM period, bounding the
    // scheduler skew to one quantum. Miss callbacks on just one lane.
    auto concurrent = [&](Track& stalled, unsigned gap, unsigned periods) {
        pthread_barrier_t clock;
        check(!pthread_barrier_init(&clock, nullptr, 1 + lanes));
        auto produce = [&](Track* t) {
            for (unsigned i = 0; i < periods; ++i) {
                pthread_barrier_wait(&clock);
                if (t && (t != &stalled || i >= gap))
                    t->process();
                pthread_barrier_wait(&clock);
            }
        };
        std::array<std::thread, OA_MAX_VIRTUAL_LANES> workers;
        for (unsigned i = 0; i < lanes; ++i)
            workers[i] = std::thread(produce, tracks[i]);
        for (unsigned i = 0; i < periods; ++i) {
            pthread_barrier_wait(&clock);
            step(session, true);
            pthread_barrier_wait(&clock);
        }
        for (unsigned i = 0; i < lanes; ++i)
            workers[i].join();
        check(!pthread_barrier_destroy(&clock));
    };
    if (mode == "input-fault") {
        Message request{4, 1, 13};
        check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
        command(request);
        // The first processor must see the busy owner even with no
        // Virtual lane assigned yet.
        Track first(0, 2, 0, 1024);
        tracks[0] = &first;
        run(100);
        check(first.plugin.state() == busyDSP);
        check(first.endpoint.audio->limitation.load() == Limit::none);
        first.disconnect();
        tracks[0] = nullptr;
        reply(service[1], request, 2);
        command({0x80000004, 1, 2}, console[1]);
        run(50); // No retry or release. Stereo monitor and capture continue.
        check(recv(service[1], &request, sizeof(request), MSG_DONTWAIT) == 0);
        check(std::all_of(std::begin(sendLane), std::end(sendLane), [](int x) { return !x; }));
        return 0;
    }
    Track left(0, 1, 0, 1024);
    tracks[0] = &left;
    command(left.message(1));
    if (queuedInput) {
        // A request queued behind a DAW LOAD must wait through ACTIVATE.
        Message request{4, 1, 13};
        check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
        run(100);
        if (mode == "input-stop") {
            check(send(ready[1], "S", 1, MSG_NOSIGNAL) == 1);
            check(session.period(capture, sendLane, output, {3321, 3065, oa_monotonic_ns()}) == 1);
            // Stop cancels queued work before ALSA teardown or destruction.
            pollfd closed{console[1], POLLIN, 0};
            check(poll(&closed, 1, 500) == 1);
            check(recv(console[1], &request, sizeof(request), MSG_DONTWAIT) == 0);
            check(recv(service[1], &request, sizeof(request), MSG_DONTWAIT) == 0);
            return 0;
        }
        activate(left);
        command({4, 2, 13});
        reply(service[1], {4, 2, 13}, 1);
        command({0x80000004, 1, 1}, console[1]);

        // A withdrawn command must not take effect when the owner frees up.
        Track right(1, 3, 0, 2048);
        tracks[1] = &right;
        command(right.message(1));
        ++request[1];
        check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
        check(!shutdown(console[1], SHUT_WR));
        activate(right);
        check(recv(console[1], &request, sizeof(request), MSG_DONTWAIT) == 0);
        left.verified();
        release(right);
        release(left);
        return 0;
    }
    activate(left);
    if (monoTail) {
        Track delay(1, 2, 28, 8192);
        tracks[1] = &delay;
        command(delay.message(1));
        activate(delay);
        release(delay);
        Track reverb(1, 3, 37, 8192);
        tracks[1] = &reverb;
        command(reverb.message(1));
        activate(reverb);
        reverb.disconnect();
        tracks[1] = nullptr;
        echoLane = 1;
        stuckRight = true;
        run(150);
        // One playing original and one draining reverb leave two free
        // units. Console must get its answer while the reverb is ringing.
        const auto start = period;
        Message request{8, 1, (1u << 31) | (14 << 14) | (14 << 7) | 14};
        check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
        command({0x80000008u, 1, 3}, console[1]);
        // A fitting physical request must reach the serialized service too.
        for (auto op : {4u, 5u}) {
            request = {op, op - 2, 14};
            check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
            command({op, 4, 14});
            reply(service[1], {op, 4, 14});
            command({op | 0x80000000u, op - 2, 0}, console[1]);
        }
        check(period < start + 500);
        left.verified();

        // Replacing a mono on a busy pair must preserve the other pair
        // for a stereo bus rather than stranding two separate free lanes.
        Track next(1, 5, 2, 2048);
        tracks[1] = &next;
        run(50);
        check(next.plugin.state() == busyDSP);
        stuckRight = false;
        command(reverb.message(3));
        check(period > start + rate / (2 * quantum));
        reply(service[1], reverb.message(3));
        command(next.message(1));
        activate(next);
        left.verified();
        release(next);

        // A canceled LOAD hasn't reached ACTIVATE yet. The same drain
        // fence protects its owner, while unrelated traffic can proceed.
        Track canceled(1, 6, 28, 8192);
        tracks[1] = &canceled;
        command(canceled.message(1));
        canceled.edits = reply(service[1], canceled.message(1));
        canceled.paused = true;
        run(10);
        canceled.disconnect();
        tracks[1] = nullptr;
        stuckRight = true;
        run(120);
        request = {4, 4, 14};
        check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
        command({4, 7, 14});
        reply(service[1], {4, 7, 14});
        command({0x80000004u, 4, 0}, console[1]);
        stuckRight = false;
        command(canceled.message(3));
        reply(service[1], canceled.message(3));
        request = {5, 5, 14};
        check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
        command({5, 7, 14});
        reply(service[1], {5, 7, 14});
        command({0x80000005u, 5, 0}, console[1]);
        left.verified();
        release(left);
        return 0;
    }
    if (inputs) {
        unsigned ticket = 0;
        auto input = [&](unsigned op, unsigned value, unsigned generation, unsigned result) {
            Message request{op, ++ticket, value};
            check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
            if (generation) {
                request[1] = generation;
                command(request);
                if (generation == 2) {
                    // Even input 1 must pause V1's edit deadline.
                    left.paused = true;
                    run(420);
                    left.paused = false;
                }
                reply(service[1], request, result);
            }
            command({op | 0x80000000u, ticket, result}, console[1]);
        };
        constexpr unsigned rec = 13, mon2 = 1u << 16 | 14;
        if (precision) {
            Track effect(0, 3, precision->code, 8192);
            tracks[1] = &effect; // Process the waiting client while V1 is occupied.
            run(100);
            check(effect.plugin.state() == busyDSP);
            check(effect.endpoint.audio->limitation.load() == Limit::capacity);
            left.verified();

            // The waiting client owns no capacity. A physical chain can
            // still fit, and must keep the effect queued after V1 retires.
            constexpr unsigned pair = 0x80000000u | rec | (17u << 7);
            input(4, pair, 2, 0);
            release(left);
            tracks[1] = nullptr;
            tracks[0] = &effect;
            run(100);
            check(effect.plugin.state() == busyDSP);
            input(5, pair, 2, 0);
            command(effect.message(1));
            activate(effect);

            input(8, pair, 0, 3);
            input(4, pair, 0, 3);
            Track next(0, 4, 2, 2048);
            tracks[1] = &next;
            run(100);
            check(next.plugin.state() == busyDSP);
            effect.verified();
            release(effect);
            tracks[1] = nullptr;
            tracks[0] = &next;
            command(next.message(1));
            activate(next);
            release(next);
            return 0;
        }
        input(4, 12, 0, 1);
        input(4, 2u << 16 | rec, 0, 1);
        constexpr unsigned chain = 0x80000000u | rec | (17u << 7) | (rec << 14);
        constexpr unsigned grayLnEqp = 0x80000000u | 65u | (rec << 7) | (69u << 14);
        input(8, grayLnEqp, 0, 0);
        input(8, 0x80000000u | 66u | (68u << 7), 0, 1); // Gray and Maag exceed CREATE
        input(8, 0x80000000u | 66u | (69u << 7), 0, 1); // different tap modes
        input(8, 0x80000000u | 88u | (70u << 7), 0, 0);
        for (unsigned code = 89; code <= 102; ++code)
            input(8, code, 0, 0);
        for (unsigned code = 103; code <= 112; ++code) {
            input(8, code, 0, 3); // V1 is playing
            input(4, code, 0, 3);
            input(8, 0x80000000u | code | ((code & 1 ? 13u : 14u) << 7), 0, 1);
            input(8, 0x80000000u | (code << 7) | (code & 1 ? 13u : 14u), 0, 1);
        }
        input(8, 113u, 0, 1);
        input(8, 0x80000000u | 95u | (89u << 7), 0, 1); // bx_subsynth fits only by itself
        input(8, 0x80000000u | 101u | (101u << 7) | (101u << 14) | (93u << 21), 0, 1); // 209 samples
        input(8, 0x80000000u | 102u | (102u << 7) | (102u << 14) | (94u << 21), 0, 3); // MON fits, lane busy
        input(8, chain, 0, 0);
        input(8, chain | rec << 21, 0, 3);
        input(4, chain | 0x20000000u, 0, 1);
        input(4, chain | 18u << 21, 0, 1); // mixed taps
        input(4, 0x80000000u | 19u | 19u << 7, 0, 1); // too large for CREATE
        input(4, rec, 2, 1);
        input(4, chain, 3, 0);
        input(8, grayLnEqp, 3, 3);  // service pool check preserves the live strip
        input(8, rec, 3, 1);         // profile unavailable
        input(8, chain, 3, 0);
        input(8, mon2, 0, 3);
        input(4, mon2, 0, 3);
        input(6, 1u << 27 | 17u << 20 | 1u << 29 | 1024, 3, 0x10000400);
        input(7, 2u << 27 | rec << 20, 3, 0x10008000);
        input(7, 1u << 27 | 17u << 20, 3, 0x10000045);
        input(7, 1u << 27 | rec << 20, 0, 1);
        input(7, 3u << 27 | rec << 20, 0, 1);
        input(5, rec, 0, 1);
        input(5, chain, 3, 0);
        input(4, rec, 4, 0);
        input(4, 14, 0, 1);
        input(4, mon2, 5, 0);
        constexpr unsigned ack = 0x10000000;
        input(6, rec << 20 | 6144, 4, ack | 6144);
        input(7, 14u << 20 | 1u << 19, 5, ack | 65536);
        input(6, rec << 20 | 4u << 16 | 5, 0, 1); // invalid ratio
        input(6, rec << 20 | 1u << 19, 0, 1); // wrong strip
        input(7, rec << 20 | 1, 0, 1);
        left.verified();
        // A stereo processor needs two capacity units even though the
        // physical strips left V3 and V4 entirely untouched.
        Track bus(2, 6, 12, 1024);
        tracks[2] = &bus;
        run(100);
        check(bus.plugin.state() == busyDSP);
        check(bus.endpoint.audio->limitation.load() == Limit::capacity);
        input(5, rec, 4, 1);
        input(5, 14, 0, 1);
        input(4, rec, 0, 1);
        check(bus.plugin.state() == busyDSP);
        input(5, rec, 4, 0);
        command(bus.message(1));
        activate(bus);
        input(4, rec, 0, 3);
        input(5, mon2, 5, 0);
        input(4, 17, 7, 0);
        input(6, 17u << 20 | 4u << 16 | 1, 7, ack | 1);
        input(7, 17u << 20, 7, 1); // No optional meter grant.
        input(7, 17u << 20, 7, ack); // No reading.
        input(7, 17u << 20 | 1, 0, 1);
        input(7, 17u << 20 | 1u << 16, 0, 1);
        input(5, 17, 7, 0);
        input(4, 20, 8, 0);
        input(6, 17u << 20 | 16384, 0, 1); // stale edition after replacement
        input(6, 20u << 20 | 24576, 8, ack | 24576);
        input(7, 17u << 20, 0, 1);
        input(7, 20u << 20, 8, ack | 0x9425);
        input(5, 20, 8, 0);

        release(bus);
        release(left);
        input(4, mon2, 9, 0);
        input(8, 103, 0, 3); // Only this strip can be credited on replacement.
        input(4, 103, 0, 3);
        input(8, 1u << 16 | 103, 9, 0);
        input(5, mon2, 9, 0);
        input(8, 103, 0, 0);
        input(4, 103, 10, 0);
        input(8, chain, 10, 0); // Credit all four units of the diagnostic.
        input(8, mon2, 0, 3);
        input(4, mon2, 0, 3);
        input(6, 1u << 27, 0, 1); // No second control position.
        Track next(0, 11, 0, 1024);
        tracks[0] = &next;
        run(100);
        check(next.plugin.state() == busyDSP);
        input(5, 103, 10, 0);
        command(next.message(1));
        activate(next);
        Track pair(2, 12, 12, 1024);
        tracks[2] = &pair;
        command(pair.message(1));
        activate(pair);

        // V2 is free but this title does not fit the remaining memory.
        // Neither the client's writable diagnosis nor a refused RELEASE
        // can authorize another LOAD. A confirmed release permits one try.
        Track queued(1, 17, 2, 1024);
        tracks[1] = &queued;
        auto refuse = [&](unsigned seq) {
            Message load{1, seq, 1u << 16 | 2};
            command(load);
            reply(service[1], load, 3);
            run(100);
            check(queued.plugin.state() == busyDSP && !queued.began);
            check(queued.plugin.path() == Path::dry);
            check(queued.endpoint.audio->limitation.load() == Limit::capacity);
        };
        refuse(13);
        queued.endpoint.audio->limitation.store(Limit::none);
        input(4, rec, 14, 0);
        input(5, rec, 14, 1);
        run(100);
        input(5, rec, 14, 0);
        refuse(15);

        // Lose Console during a successful LOAD. No implicit RELEASE
        // and no new DAW admission until the stereo pair retires.
        Message request{4, ++ticket, rec};
        check(send(console[1], &request, sizeof(request), MSG_NOSIGNAL) == sizeof(request));
        command({4, 16, rec});
        close(console[1]);
        reply(service[1], {4, 16, rec});
        run(100);
        check(queued.plugin.state() == busyDSP);
        pair.verified();
        next.verified();
        release(pair);
        command(queued.message(1));
        activate(queued);
        next.verified();
        release(queued);
        release(next);
        run(50);
        check(recv(service[1], &request, sizeof(request), MSG_DONTWAIT) < 0 && errno == EAGAIN);
        return 0;
    }
    Track right(1, 2, stereo ? 2 : 0, 2048);
    tracks[1] = &right;
    command(right.message(1));
    // The owner can be busy on the second placement for more than
    // the usual edit timeout. Audio and PDC must continue unchanged.
    left.paused = true;
    run(420);
    left.paused = false;
    left.verified();
    activate(right);
    left.verified();
    left.plugin.setKnob(0, left.knob = 3072);
    run(40);
    left.verified();
    right.verified();
    if (stereo) {
        if (dryHold) {
            // Ten seconds of signal after cancellation or unequal dry
            // measurement. The stereo handle must remain reserved without
            // blocking a replacement in the neighboring pair.
            lag[3] = lag[2] + 1;
            Track held(2, 3, 11, 1);
            tracks[2] = &held;
            command(held.message(1));
            held.edits = reply(service[1], held.message(1));
            held.paused = true;
            if (mode == "cancel-tail") {
                run(20);
                held.disconnect();
                tracks[2] = nullptr;
            } else {
                run(260);
            }
            echoLane = 3;
            stuckRight = true;
            run(2100);
            char packet;
            check(recv(held.edits, &packet, 1, MSG_DONTWAIT) == 0);
            check(recv(service[1], &packet, 1, MSG_DONTWAIT) < 0 && errno == EAGAIN);
            if (tracks[2])
                check(held.plugin.state() == faultDSP);
            stuckRight = false;
            release(right);
            Track replacement(1, 4, 0, 2048);
            tracks[1] = &replacement;
            command(replacement.message(1));
            activate(replacement);
            left.verified();
            release(replacement);
            release(left);
            return 0;
        }
        if (mode == "tail") {
            // Prove failure containment for both a non-settling activation
            // and a non-settling drain. Keep both peer tickets advancing.
            Track bus(2, 3, 11, 1);
            tracks[2] = &bus;
            command(bus.message(1));
            activate(bus);
            echoLane = 3;
            bus.park();
            tracks[2] = nullptr;
            stuckRight = true;
            run(2100);
            char ack;
            check(recv(bus.edits, &ack, 1, MSG_DONTWAIT) == 0);
            check(bus.endpoint.audio->lifetime.load() == Lifetime::releaseRequested);
            check(bus.endpoint.audio->admission.load() == Admission::fault);
            stuckRight = false;
            left.verified();
            right.verified();
            release(left);
            release(right);

            Track blocked(0, 4, 11, 1);
            tracks[0] = &blocked;
            command(blocked.message(1));
            blocked.edits = reply(service[1], blocked.message(1));
            blocked.paused = true;
            command(blocked.message(2));
            echoLane = 1;
            stuckRight = true;
            check(send(blocked.edits, "W", 1, MSG_NOSIGNAL) == 1);
            run(2100);
            check(recv(blocked.edits, &ack, 1, MSG_DONTWAIT) == 1 && ack == 'T');
            reply(service[1], blocked.message(2), 3);
            run(40);
            check(blocked.plugin.state() == faultDSP);
            check(recv(blocked.edits, &ack, 1, MSG_DONTWAIT) == 0);
            // Neither pair can be reassigned, even if the tail goes quiet.
            stuckRight = false;
            Track queued(0, 5, 2, 7040);
            for (unsigned i = 0; i < 180; ++i) {
                queued.process();
                step(session);
            }
            check(queued.plugin.state() == busyDSP);
            check(recv(service[1], &ack, 1, MSG_DONTWAIT) < 0 && errno == EAGAIN);
            return 0;
        }
        for (unsigned seq : {3, 4}) {
            // A one-frame error and a missing right channel must both
            // retire the pair before ACTIVATE. Neither affects the monos.
            lag[3] = lag[2] + (seq == 3);
            silentLane = seq == 4 ? 3 : 4;
            Track rejected(2, seq, paired ? pairCode : 11, paired ? firstCell : 1);
            tracks[2] = &rejected;
            command(rejected.message(1));
            rejected.edits = reply(service[1], rejected.message(1));
            command(rejected.message(3));
            reply(service[1], rejected.message(3));
            tracks[2] = nullptr;
            run(40);
            check(rejected.endpoint.audio->admission.load() == Admission::fault);
            check(rejected.endpoint.audio->limitation.load() == Limit::calibration);
            check(!rejected.began && !rejected.replies);
            left.verified();
            right.verified();
        }
        silentLane = 4;
        if (paired) {
            Track master(2, 5, pairCode, firstCell);
            tracks[2] = &master;
            command(master.message(1));
            activate(master);
            if (pairCode == 52 || pairCode == 53) {
                master.needle = 0;
                run(20);
                check(master.endpoint.audio->controls.needle.load() == noNeedle);
                master.needle = 1 + 7 + (9 << 5) + (pairCode == 53 ? (16 << 10) + (1 << 15) : 0);
                run(20);
                master.verified();
            }
            // A 4096 FET input maps to the exact factory value on two
            // Collection variants. Send a distinct representable edit.
            const bool fet = pairCode >= 46 && pairCode <= 49;
            master.knob = grid ? master.editCell() : fet ? 8192 : 4096;
            if (grid)
                check(master.knob != firstCell && master.knob != master.spec.preset[0]);
            master.plugin.setKnob(0, master.knob);
            if (fet) {
                master.plugin.setKnob(1, 16384);
                master.plugin.setKnob(2, 8192);
                master.plugin.setKnob(3, 8192);
                master.plugin.setKnob(4, 3);
            } else if (grid) {
                for (unsigned i = 1; i < master.spec.wireCount(); ++i)
                    master.plugin.setKnob(i, master.alternate(i));
            } else if (pairCode != 12) {
                master.plugin.setKnob(1, 8192);
                master.plugin.setKnob(2, pairCode == 44 ? 16384 : 1);
                if (master.spec.limits[3])
                    master.plugin.setKnob(3, 16384);
            } else {
                master.plugin.setKnob(1, 2);
                master.plugin.setKnob(2, 8192);
            }
            run(120);
            master.verified();
            master.bypass = master.blocks * quantum;
            run(delay / quantum + 2);
            release(master);
            left.verified();
            right.verified();
            release(left);
            release(right);
            return 0;
        }
        Track bus(2, 5, 11, 1);
        tracks[2] = &bus;
        command(bus.message(1));
        activate(bus);
        bus.plugin.setKnob(3, 16384);
        left.plugin.setKnob(0, left.knob = 4096);
        right.plugin.setKnob(0, right.knob = 2048);
        run(120);
        bus.verified();
        left.verified();
        right.verified();
        // A sparse right-only return must arrive on its original frame,
        // even with a short callback gap between dry and wet signals.
        bus.silence = bus.blocks * quantum;
        echoLane = 3;
        armEcho = true;
        run(90);
        concurrent(bus, 4, 16);
        for (unsigned n = 0; n < 4; ++n)
            bus.process();
        run(110);
        check(bus.receivedTail == 1);
        release(bus, true);
        left.verified();
        right.verified();
        release(left);
        release(right);

        // A fresh bus can reuse the first pair without a PCM restart.
        Track first(0, 6, 11, 1);
        tracks[0] = &first;
        command(first.message(1));
        activate(first);
        first.beginDrift();
        const auto read = first.endpoint.audio->send.read.load();
        constexpr unsigned periods = 18000;
        for (unsigned i = 1; i <= periods; ++i) {
            first.process();
            if (i % 2500 == 0)
                first.process();
            step(session, true);
        }
        check(first.endpoint.audio->send.read.load() - read > periods);
        first.bypass = first.blocks * quantum;
        run(120);
        first.verified();
        release(first);
        run(50);
        check(std::all_of(std::begin(sendLane), std::end(sendLane), [](int x) { return !x; }));
        return 0;
    }
    if (lanes == 4) {
        Track third(2, 3, 2, 4096), fourth(3, 4, 0, 5120);
        for (auto* t : {&third, &fourth}) {
            tracks[t->lane] = t;
            command(t->message(1));
            activate(*t);
        }
        for (auto* t : tracks)
            t->plugin.setKnob(0, t->knob += 64);
        run(120);
        for (auto* t : tracks)
            t->verified();

        // True concurrent callbacks with one processor suspended. Its
        // peers must retain their PDC, ticket streams and run number.
        concurrent(fourth, 4, 80);
        concurrent(fourth, 48, 48);
        for (auto* t : {&left, &right, &third}) {
            t->verified();
            check(t->endpoint.audio->run.load() == 1);
        }
        fourth.restartAfterGap();
        concurrent(fourth, 0, 100);
        for (auto* t : tracks)
            t->verified();

        // The fifth client stays delayed dry. Free a middle lane while
        // the others keep processing, then reuse it with a different title.
        Track queued(1, 5, 2, 7040);
        for (unsigned i = 0; i < 100; ++i) {
            queued.process();
            step(session);
        }
        check(queued.plugin.state() == busyDSP);
        check(queued.endpoint.audio->limitation.load() == Limit::channels);
        release(right);
        tracks[1] = &queued;
        command(queued.message(1));
        activate(queued);
        release(left);
        release(queued);
        run(120);
        third.verified();
        fourth.verified();
        release(third);
        release(fourth);
        run(50);
        check(std::all_of(std::begin(sendLane), std::end(sendLane), [](int x) { return !x; }));
        return 0;
    }
    for (auto* stalled : {&left, &right}) {
        Track& peer = *tracks[1 - stalled->lane];
        const auto peerRun = peer.endpoint.audio->run.load();
        const auto replies = peer.replies;
        concurrent(*stalled, 4, 80); // Buffered gap, same run and exact PDC.
        stalled->verified();
        concurrent(*stalled, 48, 48); // Longer than either send reserve.
        peer.verified();
        stalled->restartAfterGap();
        concurrent(*stalled, 0, 100);
        stalled->verified();
        peer.verified();
        check(peer.endpoint.audio->run.load() == peerRun && peer.replies > replies);
    }
    // Independent DAW clocks are a stress case. Supply one extra block
    // on V1 and omit one on V2 every 2500 periods (+/-400 ppm). A smooth
    // tone keeps the expected delayed sample valid across interpolation.
    const auto read1 = left.endpoint.audio->send.read.load();
    const auto read2 = right.endpoint.audio->send.read.load();
    left.beginDrift();
    right.beginDrift();
    constexpr unsigned periods = 18000;
    for (unsigned i = 1; i <= periods; ++i) {
        for (auto* t : {&left, &right}) {
            if (i % 1000 == 1) {
                t->verified();
                t->plugin.setKnob(0, t->knob = 64 * (32 + 48 * t->lane + i / 1000));
            }
            // Stagger the two owner replies by up to three PCM periods.
            t->paused = i % 4 != t->lane;
            const unsigned due = i % 2500 ? 1 : (t->lane ? 0 : 2);
            for (unsigned n = 0; n < due; ++n)
                t->process();
        }
        step(session, true);
    }
    // Prove both corrections engaged before replacing V1 with Gray.
    check(left.endpoint.audio->send.read.load() - read1 > periods);
    check(right.endpoint.audio->send.read.load() - read2 < periods);
    left.paused = right.paused = false;
    left.verified();
    const auto survivor = right.endpoint.audio->run.load();
    release(left);
    right.verified();
    Track denied(0, 3, 2, 4096);
    tracks[0] = &denied;
    command(denied.message(1));
    reply(service[1], denied.message(1), 1);
    run(100);
    check(denied.plugin.state() == deniedDSP);
    check(denied.endpoint.audio->limitation.load() == Limit::none);
    denied.disconnect();
    right.verified();
    Track gray(0, 4, 2, 8192);
    tracks[0] = &gray;
    command(gray.message(1));
    activate(gray);
    check(right.endpoint.audio->run.load() == survivor);
    right.plugin.setKnob(0, right.knob = 1024);
    run(60);
    right.verified();
    gray.verified();
    release(right);
    run(100);
    gray.verified();
    release(gray);
    run(50);
    check(std::all_of(std::begin(sendLane), std::end(sendLane), [](int x) { return !x; }));

    // A cross-route introduced by placement is a session fault. No
    // ACTIVATE or RELEASE may follow an ambiguous isolation failure.
    Track fault(0, 5, 0, 512);
    tracks[0] = &fault;
    command(fault.message(1));
    liveLeak = true;
    fault.paused = true;
    fault.edits = reply(service[1], fault.message(1));
    for (unsigned i = 0; fault.plugin.state() != faultDSP; ++i) {
        check(i < 1000);
        step(session);
    }
    run(50);
    Message unwanted{};
    check(recv(service[1], &unwanted, sizeof(unwanted), MSG_DONTWAIT) == 0);
    check(std::all_of(std::begin(sendLane), std::end(sendLane), [](int x) { return !x; }));
}
