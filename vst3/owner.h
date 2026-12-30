// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "route.h"
#include <cstdio>
#include <unistd.h>

namespace oa {

// The connection carries audio and knobs. It cannot change the active chain,
// start a DSP, select a physical output or issue a driver command.
struct Owner {
    int listener;
    Connection client;
    Route route;
    const bool controlled;
    uint64_t periods = 0, faults = 0, connections = 0, drains = 0;
    uint64_t presetMisses = 0;

    uint64_t pastFailures = 0;
    uint64_t pluginFailures() const {
        return pastFailures + (client.audio ?
            client.audio->pluginFailures.load(std::memory_order_acquire) : 0);
    }

    explicit Owner(unsigned lag, bool controls = false)
        : listener(listenForProcessor()), route(lag), controlled(controls) {}
    void drop() {
        // A processor observing our orderly shutdown can itself interrupt.
        // Count only failures reported before we notify it.
        pastFailures = pluginFailures();
        if (client.audio)
            client.audio->online.store(0, std::memory_order_release);
        client.close();
        route.reset();
    }
    ~Owner() {
        drop();
        if (listener >= 0)
            ::close(listener);
    }
    void updateClient() {
        if (client.audio && client.gone())
            drop();
        // A new connection can wait in the listener while the previous
        // project is closing. Never accept and reject it on a stale poll.
        if (!client.audio && client.offer(listener)) {
            ++connections;
            client.audio->controls.enabled.store(controlled);
        }
    }
    void exchange(const Samples& in, Samples& out) {
        updateClient();
        cycle(in, out);
    }
    void cycle(const Samples& in, Samples& out) {
        if (!client.audio) {
            out.fill(0);
            return;
        }
        int result = route.cycle(*client.audio, in, out);
        if (result == Route::exchanged && ++periods % 938 == 0) // about five seconds at 48 kHz
            std::fprintf(stderr, "QUEUE periods=%llu send_blocks=%u\n",
                         static_cast<unsigned long long>(periods), client.audio->send.size());
        if (result < 0)
            ++faults;
        if (result == Route::drained)
            ++drains;
        if (result == Route::presetLate)
            ++presetMisses;
    }
    void summary() const {
        std::fprintf(stderr, "DRAINS %llu\n", static_cast<unsigned long long>(drains));
        if (presetMisses)
            std::fprintf(stderr, "PRESET_MISSES %llu\n", static_cast<unsigned long long>(presetMisses));
        std::fprintf(stderr, "connections=%llu periods=%llu faults=%llu plugin_failures=%llu\n",
                     static_cast<unsigned long long>(connections),
                     static_cast<unsigned long long>(periods),
                     static_cast<unsigned long long>(faults),
                     static_cast<unsigned long long>(pluginFailures()));
    }
};
} // namespace oa
