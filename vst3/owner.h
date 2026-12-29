// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "route.h"
#include <cstdio>
#include <unistd.h>

namespace oa {

// The connection carries audio only. It cannot change the active chain,
// start a DSP, select a physical output or issue a driver command.
struct Owner {
    int listener;
    Connection client;
    Route route;
    uint64_t periods = 0, faults = 0, connections = 0;

    uint64_t pastFailures = 0;
    uint64_t pluginFailures() const {
        return pastFailures + (client.audio ?
            client.audio->pluginFailures.load(std::memory_order_acquire) : 0);
    }

    explicit Owner(unsigned lag) : listener(listenForProcessor()), route(lag) {}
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
    void exchange(const Samples& in, Samples& out) {
        if (client.audio && client.gone())
            drop();
        if (client.offer(listener))
            ++connections;
        if (!client.audio) {
            out.fill(0);
            return;
        }
        int result = route.cycle(*client.audio, in, out);
        if (result > 0 && ++periods % 938 == 0) // about five seconds at 48 kHz
            std::fprintf(stderr, "QUEUE periods=%llu send_blocks=%u\n",
                         static_cast<unsigned long long>(periods), client.audio->send.size());
        if (result < 0)
            ++faults;
    }
    void summary() const {
        std::fprintf(stderr, "connections=%llu periods=%llu faults=%llu plugin_failures=%llu\n",
                     static_cast<unsigned long long>(connections),
                     static_cast<unsigned long long>(periods),
                     static_cast<unsigned long long>(faults),
                     static_cast<unsigned long long>(pluginFailures()));
    }
};
} // namespace oa
