// SPDX-License-Identifier: GPL-2.0-only
#include "channel.h"
#include <cstddef>
#include <charconv>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <new>
#include <poll.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

namespace oa {
namespace {
constexpr int seals = F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL;
constexpr uint32_t protocol = 0x4f413102;
// Normally both processes run as the desktop user. The supervised PCM
// worker can instead run under a dedicated, unprivileged account.
uid_t peerUid() {
    const char* text = std::getenv("OPEN_APOLLO_1176_PEER_UID");
    if (!text)
        return getuid();
    uid_t id = 0;
    auto end = text + std::strlen(text);
    auto parsed = std::from_chars(text, end, id);
    return parsed.ec == std::errc{} && parsed.ptr == end && id ? id : uid_t(-1);
}
int endpoint(bool server) {
    // Abstract socket. A separate name permits an isolated workstation
    // session without changing a host's normal plug-in search path.
    const char* name = std::getenv("OPEN_APOLLO_1176_SESSION");
    sockaddr_un a{};
    a.sun_family = AF_UNIX;
    int n = std::snprintf(a.sun_path + 1, sizeof(a.sun_path) - 1, "oa.1176.1.%u.%s",
                          server ? getuid() : peerUid(), name ? name : "default");
    if (n <= 0 || size_t(n) >= sizeof(a.sun_path) - 1)
        return -1;
    int s = ::socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (s < 0)
        return -1;
    const auto addr = reinterpret_cast<const sockaddr*>(&a);
    const auto len = socklen_t(offsetof(sockaddr_un, sun_path) + n + 1);
    if (server ? (::bind(s, addr, len) == 0 && ::listen(s, 1) == 0) :
                 (::connect(s, addr, len) == 0))
        return s;
    ::close(s);
    return -1;
}
bool local(int s) {
    ucred cred{};
    socklen_t len = sizeof(cred);
    return !getsockopt(s, SOL_SOCKET, SO_PEERCRED, &cred, &len) &&
           len == sizeof(cred) && cred.uid == peerUid();
}

bool transfer(int socket, int& fd, bool send) {
    uint32_t stamp = send ? protocol : 0;
    iovec data{&stamp, sizeof(stamp)};
    alignas(cmsghdr) char control[CMSG_SPACE(sizeof(int))]{};
    msghdr msg{};
    msg.msg_iov = &data;
    msg.msg_iovlen = 1;
    msg.msg_control = control;
    msg.msg_controllen = sizeof(control);
    if (send) {
        auto* c = CMSG_FIRSTHDR(&msg);
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof(fd));
        std::memcpy(CMSG_DATA(c), &fd, sizeof(fd));
        return sendmsg(socket, &msg, MSG_NOSIGNAL) == sizeof(stamp);
    }
    const auto n = recvmsg(socket, &msg, MSG_CMSG_CLOEXEC);
    if (n < 0)
        return false;
    auto* c = CMSG_FIRSTHDR(&msg);
    if (!c || c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS)
        return false;
    for (size_t i = 0; i + sizeof(fd) <= c->cmsg_len - CMSG_LEN(0); i += sizeof(fd)) {
        int received;
        std::memcpy(&received, CMSG_DATA(c) + i, sizeof(received));
        if (i == 0)
            fd = received;
        else
            ::close(received);
    }
    return n == sizeof(stamp) && stamp == protocol && c->cmsg_len == CMSG_LEN(sizeof(fd)) &&
           !(msg.msg_flags & (MSG_CTRUNC | MSG_TRUNC));
}
Channel* map(int fd) {
    void* ptr = mmap(nullptr, sizeof(Channel), PROT_READ | PROT_WRITE,
                     MAP_SHARED | MAP_POPULATE, fd, 0);
    return ptr == MAP_FAILED ? nullptr : static_cast<Channel*>(ptr);
}
} // namespace

int listenForProcessor() { return endpoint(true); }

bool Connection::connect() {
    close();
    socket = endpoint(false);
    pollfd ready{socket, POLLIN, 0};
    int fd = -1;
    struct stat s{};
    if (socket >= 0 && local(socket) && poll(&ready, 1, 200) == 1 &&
        transfer(socket, fd, false) && !fstat(fd, &s) &&
        s.st_size == sizeof(Channel) && fcntl(fd, F_GET_SEALS) == seals)
        audio = map(fd);
    if (fd >= 0)
        ::close(fd);
    if (!audio)
        close();
    return audio;
}

bool Connection::offer(int listener) {
    int peer = accept4(listener, nullptr, nullptr, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (peer < 0)
        return false;
    if (audio || !local(peer)) {
        ::close(peer);
        return false;
    }
    socket = peer;
    int fd = memfd_create("open-apollo-insert", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd >= 0 && !ftruncate(fd, sizeof(Channel)) && !fcntl(fd, F_ADD_SEALS, seals)) {
        if (auto* ptr = map(fd)) {
            audio = new (ptr) Channel{};
            if (!transfer(socket, fd, true))
                close();
        }
    }
    if (fd >= 0)
        ::close(fd);
    if (!audio)
        close();
    return audio;
}

bool Connection::gone() const {
    pollfd p{socket, POLLIN, 0};
    return socket < 0 || poll(&p, 1, 0) > 0;
}

void Connection::close() {
    if (audio)
        munmap(audio, sizeof(Channel));
    if (socket >= 0)
        ::close(socket);
    audio = nullptr;
    socket = -1;
}
} // namespace oa
