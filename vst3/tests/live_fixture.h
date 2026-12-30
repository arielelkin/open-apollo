// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "live_session.h"
#include "insert.h"
#include <cstdlib>
#include <string>

using namespace oa;

static void check(bool result, int line = __builtin_LINE(), const char* file = __builtin_FILE()) {
    if (!result) {
        std::fprintf(stderr, "%s:%d failed\n", file, line);
        std::abort();
    }
}

using Message = std::array<uint32_t, 3>;
static int reply(int service, Message request, unsigned result = 0) {
    const bool load = request[0] == 1 && !result;
    Message answer{request[0] | 0x80000000u, request[1], result};
    iovec data{&answer, sizeof(answer)};
    alignas(cmsghdr) char control[CMSG_SPACE(sizeof(int))]{};
    msghdr msg{};
    msg.msg_iov = &data;
    msg.msg_iovlen = 1;
    int edits[2]{-1, -1};
    if (load) {
        check(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, edits));
        msg.msg_control = control;
        msg.msg_controllen = sizeof(control);
        auto* c = CMSG_FIRSTHDR(&msg);
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof(int));
        std::memcpy(CMSG_DATA(c), edits, sizeof(int));
    }
    check(sendmsg(service, &msg, MSG_NOSIGNAL) == sizeof(answer));
    if (load)
        close(edits[0]);
    return edits[1];
}

static const Title& title(unsigned code) {
    for (const auto& t : liveTitles)
        if (t.code == code)
            return t;
    std::abort();
}
