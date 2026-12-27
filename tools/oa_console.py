# SPDX-License-Identifier: GPL-2.0-only
"""Manage the existing Console window and the user's ordinary PipeWire routes.

The backend owns discovery, the audio session, and all device operations.
Only the UI protocol and stereo desktop controls are shared here.
"""

import argparse
from contextlib import contextmanager, ExitStack, suppress
import fcntl
import json
import os
from pathlib import Path
import secrets
import select
import signal
import stat
import subprocess as sp
import time
import traceback

from oa_desktop import Desktop, DesktopBusy, DesktopOffline

PORT = 4710


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


class Window:
    """Only accept actions for the revision that is still on screen."""

    def __init__(self, process):
        self.process = process
        self.revision = 0
        self.last = {}
        self.buffer = b""
        self.quitting = False

    def show(self, phase, **fields):
        state = dict(phase=phase, **fields)
        if self.last == state:
            return
        self.revision += 1
        self.process.stdin.write((json.dumps(dict(id=self.revision, **state)) + "\n").encode())
        self.process.stdin.flush()
        self.last = state

    def read(self, timeout=0):
        if b"\n" not in self.buffer:
            if not select.select([self.process.stdout], [], [], timeout)[0]:
                return None
            data = os.read(self.process.stdout.fileno(), 4096)
            if not data:
                raise EOFError("Console closed")
            self.buffer += data
            require(len(self.buffer) < 8192, "unexpected Console output")
            if b"\n" not in self.buffer:
                return None
        line, _, self.buffer = self.buffer.partition(b"\n")
        key, _, action = line.partition(b" ")
        if key == f"desktop-{self.revision}".encode():
            return action.decode("ascii")

    def stopping(self):
        return self.quitting or self.read() == "stop"


def route_detail(state):
    for kind in ("sink", "source"):
        if state[kind]["elsewhere"]:
            return "other_" + kind
    if state["sink"]["volume"].count(0) == 1:
        return "sink_partial"
    source = state["source"]
    if not source["selected"]:
        return "source_unassigned"
    if source["muted"]:
        return "source_muted"
    if not any(source["volume"]):
        return "source_zero"
    if source["volume"].count(0) == 1:
        return "source_partial"
    return None


def safe_routes(device):
    """Mute a boosted output, leaving both level and eventual unmute to the user."""
    state = device.check()
    sink = state["sink"]
    if max(sink["volume"]) > 65536 and not sink["muted"]:
        device.pact("set-sink-mute", device.published["sink"][0], 1)
        state = device.check()
        require(state["sink"]["muted"], "could not mute amplified desktop output")
    return state


def ready(window, device, rate, action=None):
    """Each check verifies the published name, object serial, port and index."""
    state = safe_routes(device)
    sink = state["sink"]
    if (sink["selected"] and max(sink["volume"]) <= 65536
            and action in ("mute", "unmute", "up", "down")):
        index = device.published["sink"][0]
        if action in ("mute", "unmute"):
            device.pact("set-sink-mute", index, int(action == "mute"))
        else:
            step = 3277 if action == "up" else -3277
            device.pact("set-sink-volume", index, *[min(65536, max(0, v + step)) for v in sink["volume"]])
        state = safe_routes(device)
        sink = state["sink"]
    source = state["source"]
    high = max(sink["volume"]) > 65536
    # The mixer remains usable with either OS default unassigned. Hide
    # desktop output controls when they would not affect the selected device.
    window.show("ready", rate=rate, detail="sink_above" if high else route_detail(state), muted=sink["muted"],
                volume=round(100 * max(sink["volume"]) / 65536) if sink["selected"] and not high else None,
                output_selected=sink["selected"], input_selected=source["selected"], input_muted=source["muted"],
                input_volume=[round(100 * v / 65536) for v in source["volume"]])


def interact(window, device, audio):
    """An ordinary stop needs a separate power confirmation at the current revision."""
    with audio.controls():
        ready(window, device, audio.rate)
        checked = time.monotonic()
        while True:
            action = window.read(.08)
            audio.check()
            if window.quitting or action == "stop":
                break
            if action is not None or time.monotonic() - checked >= 1:
                ready(window, device, audio.rate, action)
                checked = time.monotonic()
    # The tunnels remain published until the speakers are off. Keep
    # guarding alternate devices throughout the confirmation wait.
    checked = None
    while True:
        if checked is None or time.monotonic() - checked >= 1:
            safe_routes(device)
            checked = time.monotonic()
        issue = audio.shutdown_issue()
        window.show("finish", parked=issue is None, detail=issue)
        action = window.read(.1)
        current = audio.shutdown_issue()
        if action == "off" and issue is None and current is None:
            return


def interrupted(window, device, audio):
    """Silence the published route. No exception counts as speaker confirmation."""
    while True:
        with suppress(OSError, sp.SubprocessError, RuntimeError, ValueError, KeyError):
            device.silence()
        if audio.removed():
            device.detached = True
            return
        window.show("interrupt")
        if window.read(.5) == "off":
            return


def run_session(window, device, audio):
    """Release the desktop routes before closing the bridge or its PCM devices."""
    with device:
        try:
            # Validate the private links before permitting edits. GNOME
            # defaults are independent user choices, including neither.
            safe_routes(device)
            audio.check_links()
            device.keep_defaults = True
            interact(window, device, audio)
        except Exception:
            interrupted(window, device, audio)
            raise
        window.show("stopping")
        audio.clear_sends()


@contextmanager
def inhibit_sleep():
    # logind releases the inhibitor when the last descriptor closes.
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    _, fds = bus.call_with_unix_fd_list_sync(
        "org.freedesktop.login1", "/org/freedesktop/login1",
        "org.freedesktop.login1.Manager", "Inhibit",
        GLib.Variant("(ssss)", ("sleep:idle", "Open Apollo Console", "Audio active", "block")),
        GLib.VariantType.new("(h)"), Gio.DBusCallFlags.NONE, 3000, None, None,
    )
    require(fds.get_length() == 1, "sleep inhibitor unavailable")
    try:
        yield
    finally:
        del fds


def runtime_directory():
    path = Path(os.environ.get("XDG_RUNTIME_DIR", "")) / "open-apollo"
    require(path.is_absolute() and os.geteuid() != 0, "use a desktop account")
    path.mkdir(mode=0o700, exist_ok=True)
    st = path.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
            and stat.S_IMODE(st.st_mode) == 0o700, "need a private runtime directory")
    return path


def connect(window, backend, runtime, options):
    """Return True only for a transient wait before any driver request."""
    with (runtime / "desktop.lock").open("a") as owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            window.show("observer")
            return
        if backend.in_use():
            window.show("hold")
            return True
        if not backend.available():
            window.show("error", detail="service")
            return True
        if backend.used(runtime):
            window.show("detected", detail="power")
            return
        device = Desktop(endpoints=backend.endpoints, pactl=options.pactl)
        device.allow_fallback_changes = True
        try:
            device.preflight()
        except DesktopBusy:
            window.show("error", detail="busy")
            return True
        except DesktopOffline:
            window.show("error")
            return True
        window.show("starting", rate=backend.rate)
        busy = False
        with inhibit_sleep():
            if not window.stopping():
                with backend.open(runtime, options.pipewire_prefix, PORT, window.stopping, options.monitor) as audio:
                    if audio is not None:
                        device.folder = audio.folder
                        try:
                            run_session(window, device, audio)
                        except DesktopBusy:
                            # A stream started during probe. No route was
                            # published. Use the same checked close as a
                            # cancelled start, without another load.
                            if device.children:
                                raise
                            busy = True
                            with suppress(BrokenPipeError):
                                window.show("stopping")
        if backend.detached:
            window.show("absent")
        elif busy:
            window.show("detected", detail="power")
        else:
            window.show("closed", detail="muted" if device.left_muted else None)


def watch(window, discover, runtime, options):
    """One attempt per physical appearance. A second window never takes over."""
    previous = None
    while not window.quitting:
        backend = discover()
        if backend is None:
            if previous is None or not previous.present():
                previous = None
                window.show("absent")
        elif previous is None or previous.identity != backend.identity:
            previous = backend
            try:
                if connect(window, backend, runtime, options):
                    previous = None
                    window.read(2)
                    continue
            except (BrokenPipeError, EOFError):
                return
            except Exception:
                traceback.print_exc()
                window.show("hold" if backend.in_use() else "error")
            if backend.detached:
                previous = None
        elif window.last.get("phase") == "observer" and not backend.in_use():
            window.show("closed")
        window.read(.5)


def main(argv=None):
    p = argparse.ArgumentParser(description="Open Apollo Console on a supported local desktop backend")
    p.add_argument("--console", type=Path, default=Path("uaconsole"))
    p.add_argument("--pipewire-prefix", type=Path, help="asynchronous private graph runtime")
    p.add_argument("--pactl", default="pactl")
    p.add_argument("--check", action="store_true", help="check desktop tools without starting audio")
    options = p.parse_args(argv)
    from oa_console_twin import discover

    if options.check:
        from oa_console_twin import check_runtime, check_tools
        try:
            from gi.repository import Gio, GLib  # also needed for the sleep inhibitor
            check_tools()
            check_runtime(options.pipewire_prefix or Path("/usr"))
            sp.run([options.pactl, "--format=json", "--version"], check=True, timeout=5,
                   stdin=sp.DEVNULL, stdout=sp.DEVNULL)
        except (ImportError, OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            p.exit(1, f"Desktop audio dependency check failed. {error}\n")
        print("Desktop audio tools available. No device or service was opened.")
        return
    runtime = runtime_directory()
    options.monitor = runtime / f"m-{secrets.token_hex(6)}.sock"
    args = [options.console, "--panel", "--desktop-session", "--engine", f"127.0.0.1:{PORT}",
            "--monitor-socket", options.monitor]
    with sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0) as gui, ExitStack() as cleanup:
        window = Window(gui)

        def stop(*_):
            window.quitting = True

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            cleanup.callback(signal.signal, sig, signal.signal(sig, stop))
        try:
            watch(window, discover, runtime, options)
        except (BrokenPipeError, EOFError):
            pass
        finally:
            if gui.poll() is None:
                gui.terminate()


if __name__ == "__main__":
    main()
