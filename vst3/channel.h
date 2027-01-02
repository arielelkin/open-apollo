// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "control.h"
#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>

namespace oa {

// Linux, same host. The owner maps ALSA exclusively. A connected DAW only
// receives a pair of audio queues and normalized controls, never a device fd.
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
    Samples right{}; // audio is left. Publish both sides with one queue index.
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
// Live sessions have a separate protocol stamp. Only the processor sets
// demand. The worker publishes admission after the physical route is ready.
enum class Admission : uint32_t { fixed, waiting, busy, loading, ready, denied, fault };
static_assert(std::atomic<Admission>::is_always_lock_free);
// Zero in fixed mappings and the padding of older workers. A processor stops its
// run and clears demand before handing the queues to the broker. It may
// reattach only after the broker has returned them in the released state.
enum class Lifetime : uint32_t { fixed, attached, releaseRequested, released };
static_assert(std::atomic<Lifetime>::is_always_lock_free);
// Optional owner diagnosis in the zero padding of earlier mappings.
enum class Limit : uint32_t { none, channels, capacity, calibration };
static_assert(std::atomic<Limit>::is_always_lock_free);
struct Channel {
    // Each processing restart begins a new run. Hosts can keep processing
    // when transport stops. Neither side rewinds the other side's queue.
    std::atomic<uint32_t> run{0};
    std::atomic<uint32_t> failed{0};
    std::atomic<uint32_t> pluginFailures{0};
    // Older workers publish only 0/1. Older plug-ins treat any nonzero
    // value as connected. Only the PCM owner marks a starved live run.
    static constexpr uint32_t connected = 1, starved = 2;
    std::atomic<uint32_t> online{connected};
    ControlBank controls;
    std::atomic<Admission> admission{Admission::fixed};
    std::atomic<uint32_t> demand{0};
    std::atomic<uint32_t> missedRevision{0};
    std::atomic<Lifetime> lifetime{Lifetime::fixed};
    std::atomic<Limit> limitation{Limit::none};
    Queue send;
    Queue reply;
};
static_assert(offsetof(Channel, send) == 64);
static_assert(sizeof(Channel) == 64 + 2 * sizeof(Queue));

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
    bool connect(const Title& title = compiledTitle);
#ifdef OA_TEST_PEER
    bool offer(int listener, const Title* dynamic = nullptr);
    bool gone() const;
#endif
};

#ifdef OA_TEST_PEER
int listenLive(const Title& title, const char* session);
#endif

} // namespace oa
