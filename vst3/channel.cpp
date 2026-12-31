// SPDX-License-Identifier: GPL-2.0-only
#include "channel.h"
#include <cerrno>
#include <climits>
#include <cstddef>
#include <charconv>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <new>
#include <poll.h>
#include <string_view>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

namespace oa {
namespace {
constexpr int seals = F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL;
constexpr uint32_t protocol = classCode ? 0x4f414500 | classCode : 0x4f413107;
constexpr uint32_t liveStamp(const Title& title) {
    // Linked pan changes the stereo BX 20 control packet without changing
    // sizeof(Channel). Reject five/six-control peers before mapping the ring.
    const bool linkedPan = title.code == 11 && title.wireCount() == 6;
    return (linkedPan ? 0x4f414f00 : 0x4f414e00) | title.code;
}
constexpr int backlog = 16;

bool sizedAndSealed(int fd) {
    struct stat s{};
    const auto got = fcntl(fd, F_GET_SEALS);
    // Some kernels add F_SEAL_EXEC to non-executable mappings.
    return got >= 0 && (got & seals) == seals && !fstat(fd, &s) && s.st_size == sizeof(Channel);
}
// Normally both processes run as the desktop user. The supervised PCM
// worker can instead run under a dedicated, unprivileged account.
uid_t peerUid() {
    const char* text = std::getenv(OA_ENV "_PEER_UID");
    if (!text)
        return getuid();
    uid_t id = 0;
    auto end = text + std::strlen(text);
    auto parsed = std::from_chars(text, end, id);
    return parsed.ec == std::errc{} && parsed.ptr == end && id ? id : uid_t(-1);
}
// Only the desktop client consults the locator, once per connection.
// Keep the selected uid for both the socket address and SO_PEERCRED.
const char* activeSession(uid_t& uid, char (&line)[64]) {
    const char* runtime = std::getenv("XDG_RUNTIME_DIR");
    if (!runtime || !*runtime)
        return "default";
    char path[PATH_MAX];
    int n = std::snprintf(path, sizeof(path), "%s/open-apollo/" OA_KEY ".active", runtime);
    if (*runtime != '/' || n <= 0 || size_t(n) >= sizeof(path))
        return nullptr;
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
    if (fd < 0)
        return errno == ENOENT ? "default" : nullptr;
    struct stat s{};
    bool valid = !fstat(fd, &s) && S_ISREG(s.st_mode) && (s.st_mode & 07777) == 0600 &&
                 s.st_uid && s.st_uid == getuid() && s.st_size > 0 && s.st_size < off_t(sizeof(line));
    ssize_t count = valid ? read(fd, line, sizeof(line)) : -1;
    ::close(fd);
    if (count <= 0 || count != s.st_size || line[count - 1] != '\n')
        return nullptr;
    char* end = line + count - 1;
    *end = '\0';
    auto parsed = std::from_chars(line, end, uid);
    if (parsed.ec != std::errc{} || !uid || uid == uid_t(-1) || *parsed.ptr != ' ')
        return nullptr;
    const char* name = parsed.ptr + 1;
    std::string_view session(name, end - name);
    if (session.size() < 24)
        return nullptr;
    auto prefix = session.substr(0, session.size() - 24);
    auto suffix = session.substr(prefix.size());
    if ((prefix != "insert-" && prefix != "test-") ||
        suffix.find_first_not_of("0123456789abcdef") != std::string_view::npos)
        return nullptr;
    return name;
}

int endpoint(bool server, uid_t uid, const char* name, const char* key = OA_KEY) {
    // Abstract socket. A separate name permits an isolated workstation
    // session without changing a host's normal plug-in search path.
    sockaddr_un a{};
    a.sun_family = AF_UNIX;
    int n = std::snprintf(a.sun_path + 1, sizeof(a.sun_path) - 1, "oa.%s.1.%u.%s",
                          key, uid, name ? name : "default");
    if (n <= 0 || size_t(n) >= sizeof(a.sun_path) - 1)
        return -1;
    int s = ::socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (s < 0)
        return -1;
    const auto addr = reinterpret_cast<const sockaddr*>(&a);
    const auto len = socklen_t(offsetof(sockaddr_un, sun_path) + n + 1);
    if (server ? (::bind(s, addr, len) == 0 && ::listen(s, backlog) == 0) :
                 (::connect(s, addr, len) == 0))
        return s;
    ::close(s);
    return -1;
}
bool local(int s, uid_t uid) {
    ucred cred{};
    socklen_t len = sizeof(cred);
    return !getsockopt(s, SOL_SOCKET, SO_PEERCRED, &cred, &len) &&
           len == sizeof(cred) && cred.uid == uid;
}

bool transfer(int socket, int& fd, bool send, uint32_t& stamp) {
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
    return n == sizeof(stamp) && c->cmsg_len == CMSG_LEN(sizeof(fd)) &&
           !(msg.msg_flags & (MSG_CTRUNC | MSG_TRUNC));
}
Channel* map(int fd) {
    void* ptr = mmap(nullptr, sizeof(Channel), PROT_READ | PROT_WRITE,
                     MAP_SHARED | MAP_POPULATE, fd, 0);
    return ptr == MAP_FAILED ? nullptr : static_cast<Channel*>(ptr);
}
} // namespace

int listenForProcessor() {
    return endpoint(true, getuid(), std::getenv(OA_ENV "_SESSION"));
}

int listenLive(const Title& title, const char* session) {
    return endpoint(true, getuid(), session, title.key);
}

bool Connection::connect(const Title& title) {
    close();
    uid_t uid = peerUid();
    const char* name = std::getenv(OA_ENV "_SESSION");
    char line[64];
    if (!name && !std::getenv(OA_ENV "_PEER_UID")) {
        name = activeSession(uid, line);
        if (!name)
            return false;
    }
    socket = endpoint(false, uid, name, title.key);
    uint32_t stamp = 0;
    pollfd ready{socket, POLLIN, 0};
    int fd = -1;
    if (socket >= 0 && local(socket, uid) && poll(&ready, 1, 200) == 1 &&
        transfer(socket, fd, false, stamp) &&
        (stamp == liveStamp(title) || (!title.stereo && stamp == protocol)) &&
        sizedAndSealed(fd))
        audio = map(fd);
    simulation = audio && name && !std::strncmp(name, "test-", 5);
    if (fd >= 0)
        ::close(fd);
    if (!audio)
        close();
    return audio;
}

bool Connection::offer(int listener, const Title* dynamic) {
    if (audio)
        return false;
    // A project may have closed while its connection waited behind
    // the previous project. Skip stale entries before creating a ring.
    for (int i = 0; i < backlog; ++i) {
        socket = accept4(listener, nullptr, nullptr, SOCK_CLOEXEC | SOCK_NONBLOCK);
        if (socket < 0)
            return false;
        if (!gone() && local(socket, dynamic ? getuid() : peerUid()))
            break;
        close();
    }
    if (socket < 0)
        return false;
    int fd = memfd_create("open-apollo-insert", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd >= 0 && !ftruncate(fd, sizeof(Channel)) && !fcntl(fd, F_ADD_SEALS, seals)) {
        if (auto* ptr = map(fd)) {
            audio = new (ptr) Channel{};
            uint32_t stamp = dynamic ? liveStamp(*dynamic) : protocol;
            if (dynamic) {
                audio->admission.store(Admission::waiting);
                audio->lifetime.store(Lifetime::attached);
            }
            if (!transfer(socket, fd, true, stamp))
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
    simulation = false;
}
} // namespace oa
