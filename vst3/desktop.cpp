// SPDX-License-Identifier: GPL-2.0-only
#ifdef OA_LIVE
#include "live_session.h"
#define OA_SESSION "OPEN_APOLLO_LIVE_SESSION"
#else
#include "desktop_session.h"
#define OA_SESSION OA_ENV "_SESSION"
#endif
#include "virtual_pcm.h"
#include <charconv>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <fcntl.h>
#include <sys/stat.h>

namespace {
int number(const char* text) {
    auto end = text + std::strlen(text);
    int value;
    auto parsed = std::from_chars(text, end, value);
    return parsed.ec == std::errc{} && parsed.ptr == end ? value : -1;
}

bool packet(int fd) {
    int type;
    socklen_t len = sizeof(type);
    return getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &len) == 0 && type == SOCK_SEQPACKET &&
           !getsockopt(fd, SOL_SOCKET, SO_DOMAIN, &type, &len) && type == AF_UNIX;
}

bool desktop(int card, unsigned& lanes) {
    lanes = 1;
    namespace fs = std::filesystem;
    const auto* session = std::getenv(OA_SESSION);
#ifdef OA_LIVE
    const auto* uid = std::getenv("OPEN_APOLLO_LIVE_PEER_UID");
#else
    const auto* uid = std::getenv(OA_ENV "_PEER_UID");
#endif
    if (!session || std::strncmp(session, "insert-", 7) || std::strlen(session) != 31 ||
        std::strspn(session + 7, "0123456789abcdef") != 24 ||
        !getuid() || getuid() != geteuid() || (uid && uid_t(number(uid)) != getuid()) ||
        !std::getenv("ALSA_CONFIG_PATH") || card < 0)
        return false;
    auto module = fs::path("/sys/module/ua_apollo");
    auto link = fs::path("/sys/class/sound") / ("card" + std::to_string(card)) / "device/driver/module";
    std::error_code ec;
    std::string flag;
#ifdef OA_LIVE
    if (auto* configured = std::getenv("OA_LIVE_LANES")) {
        if (std::strcmp(configured, "4") == 0)
            lanes = 4;
        else if (std::strcmp(configured, "2") == 0)
            lanes = 2;
        else if (std::strcmp(configured, "1") != 0)
            return false;
    }
    if (!std::getline(std::ifstream(module / "parameters/input_strips_virtual"), flag) ||
        flag != std::to_string((1u << lanes) - 1) ||
        !std::getline(std::ifstream(module / "parameters/mkii_live_insert"), flag) || flag != "Y")
        return false;
#endif
    return fs::equivalent(link, module, ec) &&
           std::getline(std::ifstream(module / "parameters/mkii_desktop_insert"), flag) && flag == "Y";
}
} // namespace

int main(int argc, char** argv) {
#ifdef OA_LIVE
    // Offline installer query. No session, sockets or hardware are needed.
    if (argc == 2 && std::strcmp(argv[1], "--list-titles") == 0) {
        for (const auto& title : oa::liveTitles)
            std::puts(title.key);
        return 0;
    }
#endif
    if (argc != 4)
        return 2;
    int card = number(argv[1]), control = number(argv[2]), ready = number(argv[3]);
    struct stat s{};
    unsigned lanes;
    if (control < 3 || ready < 3 || control == ready || !packet(control) || !packet(ready) ||
        !packet(STDIN_FILENO) || fstat(STDOUT_FILENO, &s) || !S_ISFIFO(s.st_mode) ||
        !desktop(card, lanes) || fcntl(STDOUT_FILENO, F_SETFL, O_NONBLOCK) < 0) {
        std::fprintf(stderr, "Requires a managed Twin desktop insert session\n");
        return 2;
    }
    std::signal(SIGPIPE, SIG_IGN);
#ifdef OA_LIVE
    int input = -1;
    if (const char* fd = std::getenv("OA_INPUT_FX_FD")) {
        input = number(fd);
        if (input < 3 || input == control || input == ready || !packet(input))
            return 2;
    }
    // Older services reject an extended LOAD before reading the class.
    const bool loadStatus = lanes == 4 &&
        access("/usr/lib/open-apollo/twin-service/desktop-load-status-v2", F_OK) == 0;
    oa::LiveSession session(control, ready, lanes, input, loadStatus);
    if (!session.start(std::getenv(OA_SESSION), std::getenv("OA_LIVE_KEYS")))
        return 2;
#else
    oa::DesktopSession session(control, ready);
#endif
    int code = oa_desktop_virtual_lanes(card, &session, [](void* ctx, const int32_t* in,
                                                        int32_t* mono, int32_t* monitor,
                                                        const oa_playback_window* window) {
        return static_cast<decltype(session)*>(ctx)->period(in, mono, monitor, *window);
    }, lanes);
    session.finish(code);
    return code ? 1 : 0;
}
