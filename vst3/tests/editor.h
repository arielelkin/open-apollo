// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "pluginterfaces/base/funknownimpl.h"
#include <cstring>
#include <xcb/xcb.h>

struct EditorHost final : U::ImplementsNonDestroyable<U::Directly<IPlugFrame, Linux::IRunLoop, IComponentHandler>> {
    Linux::ITimerHandler* timer = nullptr;
    bool rejectResize = false, rejectEdit = false;
    ParamID parameter = kNoParamId;
    double requested = 0.;
    std::string events;

    tresult PLUGIN_API resizeView(IPlugView* view, ViewRect* size) override {
        return rejectResize ? kResultFalse : view->onSize(size);
    }
    tresult PLUGIN_API registerEventHandler(Linux::IEventHandler*, Linux::FileDescriptor) override {
        return kNotImplemented;
    }
    tresult PLUGIN_API unregisterEventHandler(Linux::IEventHandler*) override { return kNotImplemented; }
    tresult PLUGIN_API registerTimer(Linux::ITimerHandler* handler, Linux::TimerInterval interval) override {
        check(!timer && handler && interval);
        timer = handler;
        return kResultOk;
    }
    tresult PLUGIN_API unregisterTimer(Linux::ITimerHandler* handler) override {
        check(timer && timer == handler);
        timer = nullptr;
        return kResultOk;
    }
    tresult PLUGIN_API beginEdit(ParamID id) override {
        events += 'B';
        parameter = id;
        return kResultOk;
    }
    tresult PLUGIN_API performEdit(ParamID id, ParamValue value) override {
        check(id == parameter);
        events += 'P';
        requested = value;
        return rejectEdit ? kResultFalse : kResultOk;
    }
    tresult PLUGIN_API endEdit(ParamID id) override {
        check(id == parameter);
        events += 'E';
        return kResultOk;
    }
    tresult PLUGIN_API restartComponent(int32) override { return kNotImplemented; }
    void expectGesture(ParamID id, int line = __builtin_LINE()) {
        check(events == "BPE" && parameter == id, line);
        events.clear();
    }
};

// Opt in only with a disposable Xvfb display. Use the built-in panel even
// on a system where the user installed artwork in a shared directory.
static void testEditor(IEditController& controller, const char* display) {
    check(display[0] == ':' && display[1] && !setenv("DISPLAY", display, 1));
    const auto* dir = std::getenv("HOME");
    const std::string fixture = std::string(dir) + "/PluginSpec_empty.json";
    auto* spec = std::fopen(fixture.c_str(), "wx");
    check(spec && std::fputs("{}", spec) >= 0 && !std::fclose(spec));
    check(!setenv("OA_PLUGIN_SPECS", dir, 1) && !setenv("OA_PLUGIN_ART", dir, 1));
    auto* x = xcb_connect(nullptr, nullptr);
    check(x && !xcb_connection_has_error(x));
    auto* screen = xcb_setup_roots_iterator(xcb_get_setup(x)).data;
    const auto parent = xcb_generate_id(x);
    xcb_create_window(x, XCB_COPY_FROM_PARENT, parent, screen->root, 0, 0, 820, 382, 0,
                      XCB_WINDOW_CLASS_INPUT_OUTPUT, screen->root_visual, 0, nullptr);
    check(!xcb_request_check(x, xcb_map_window_checked(x, parent)));

    EditorHost host;
    auto view = owned(controller.createView(ViewType::kEditor));
    FUnknownPtr<IPlugViewContentScaleSupport> scale(view);
    check(view && scale && view->setFrame(&host) == kResultOk);
    check(controller.setComponentHandler(&host) == kResultOk);
    check(scale->setContentScaleFactor(1.f) == kResultTrue);
    auto attach = [&] {
        check(view->attached(reinterpret_cast<void*>(uintptr_t(parent)), kPlatformTypeX11EmbedWindowID)
              == kResultOk && host.timer);
        auto* tree = xcb_query_tree_reply(x, xcb_query_tree(x, parent), nullptr);
        check(tree && tree->children_len == 1);
        auto child = xcb_query_tree_children(tree)[0];
        std::free(tree);
        auto atom = [&](const char* name) {
            auto* reply = xcb_intern_atom_reply(x, xcb_intern_atom(x, true, std::strlen(name), name), nullptr);
            check(reply && reply->atom);
            auto id = reply->atom;
            std::free(reply);
            return id;
        };
        atom("_XEMBED");
        auto info = atom("_XEMBED_INFO");
        auto* prop = xcb_get_property_reply(x, xcb_get_property(x, false, child, info, info, 0, 2), nullptr);
        check(prop && prop->type == info && prop->format == 32 && prop->value_len == 2 && !prop->bytes_after);
        auto* words = static_cast<uint32_t*>(xcb_get_property_value(prop));
        check(!words[0] && !words[1]);
        std::free(prop);
        return child;
    };
    auto child = attach();
    auto send = [&](int button, int px, int py, int state = 0) {
        // Button presses and motion share the same 32-byte X11 wire layout.
        xcb_button_press_event_t event{};
        event.response_type = button ? XCB_BUTTON_PRESS : XCB_MOTION_NOTIFY;
        event.detail = button;
        event.event = child;
        event.event_x = px;
        event.event_y = py;
        event.state = state;
        auto mask = button ? XCB_EVENT_MASK_BUTTON_PRESS : XCB_EVENT_MASK_POINTER_MOTION;
        check(!xcb_request_check(x, xcb_send_event_checked(x, false, child, mask,
                                                          reinterpret_cast<const char*>(&event))));
    };
    send(4, 100, 145); // Input wheel
    host.timer->onTimer();
    host.expectGesture(5);
    check(host.requested > .5 && controller.getParamNormalized(5) == host.requested);

    // Drain in one tick so the pointer query cannot mask a lost release.
    send(1, 100, 145);
    send(0, 100, 125, XCB_BUTTON_MASK_1);
    send(0, 100, 200);
    host.timer->onTimer();
    host.expectGesture(5);
    check(host.requested > .6 && controller.getParamNormalized(5) == host.requested);
    check(view->removed() == kResultOk && !host.timer);

    child = attach();
    send(1, 414, 121); // 8:1
    host.timer->onTimer();
    host.expectGesture(9);
    check(host.requested == .25 && controller.getParamNormalized(9) == .25);

    send(1, 50, 292); // Options
    host.timer->onTimer();
    host.rejectResize = true;
    check(scale->setContentScaleFactor(.75f) == kResultFalse);
    ViewRect size;
    check(view->getSize(&size) == kResultOk && size.getWidth() == 820 && size.getHeight() == 382);
    host.rejectEdit = true;
    send(1, 740, 362); // Bypass
    host.timer->onTimer();
    host.expectGesture(0);
    check(host.requested == 1. && controller.getParamNormalized(0) == 0.);
    check(view->removed() == kResultOk && !host.timer);
    check(view->setFrame(nullptr) == kResultOk && controller.setComponentHandler(nullptr) == kResultOk);
    xcb_disconnect(x);
    check(!unlink(fixture.c_str()));
}
