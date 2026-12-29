// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "control.h"
#include <array>
#include <atomic>
#include <cstdint>

namespace oa {

// Linux, same host. The owner maps ALSA exclusively. A connected DAW only
// receives a pair of mono audio queues and normalized controls, never a device fd.
constexpr unsigned rate = 48000;
constexpr unsigned quantum = 256;
constexpr unsigned maxHostFrames = 8 * quantum;
constexpr unsigned delay = 48 * quantum;
using Samples = std::array<float, quantum>;

struct Block {
    uint32_t run;
    uint32_t index;
    Samples audio;
    ControlPoint controls;
};

struct Queue {
    static constexpr unsigned capacity = 128;
    alignas(64) std::atomic<uint32_t> read{0};
    alignas(64) std::atomic<uint32_t> written{0};
    Block blocks[capacity];

    // Called only by the reader.
    uint32_t size() const {
        return written.load(std::memory_order_acquire) - read.load(std::memory_order_relaxed);
    }
    bool pop(Block& block) {
        const auto n = read.load(std::memory_order_relaxed);
        if (!size())
            return false;
        block = blocks[n % capacity];
        read.store(n + 1, std::memory_order_release);
        return true;
    }
    bool push(const Block& block) {
        const auto n = written.load(std::memory_order_relaxed);
        if (n - read.load(std::memory_order_acquire) >= capacity)
            return false;
        blocks[n % capacity] = block;
        written.store(n + 1, std::memory_order_release);
        return true;
    }
};

static_assert(std::atomic<uint32_t>::is_always_lock_free);
struct Channel {
    // Each processing restart begins a new run. Hosts can keep processing
    // when transport stops. Neither side rewinds the other side's queue.
    std::atomic<uint32_t> run{0};
    std::atomic<uint32_t> failed{0};
    std::atomic<uint32_t> pluginFailures{0};
    std::atomic<uint32_t> online{1};
    ControlBank controls;
    Queue send;
    Queue reply;
};

// The socket stays open as a lifetime notification. All fd work happens
// outside the DAW's process() and setProcessing() callbacks.
struct Connection {
    Channel* audio = nullptr;
    int socket = -1;
    bool simulation = false;
    Connection() = default;
    Connection(const Connection&) = delete;
    Connection& operator=(const Connection&) = delete;
    ~Connection() { close(); }
    void close();
    bool connect();
    bool offer(int listener);
    bool gone() const;
};

int listenForProcessor();

} // namespace oa
