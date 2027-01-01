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
import re
import secrets
import select
import signal
import socket
import stat
import subprocess as sp
import sys
import time
import traceback

from oa_desktop import Desktop, DesktopBusy, DesktopOffline, DesktopPortsUnavailable
from oa_fx import SESSION, local_listener, same_user

PORT = 4710
VIEW = "console.sock"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def without_meter(state):
    """Meter frames can overtake a menu click without changing its target."""
    if "input_fx" not in state:
        return state
    strips = []
    def controls(slot):
        if "editor" in slot:
            editor = {k: v for k, v in slot["editor"].items() if k not in ("needle", "sample")}
            return dict(slot, editor=editor)
        return slot

    for strip in state["input_fx"]:
        strip = controls(strip)
        if "slots" in strip:
            strip = dict(strip, slots=[controls(slot) for slot in strip["slots"]])
        strips.append(strip)
    return dict(state, input_fx=strips)


class Window:
    """Bind edits to the displayed revision, and Stop to this connection."""

    def __init__(self, process):
        self.process = process
        self.revision = 0
        self.start_revision = 0
        self.menu_revision = 0
        self.fx_revision = 0
        self.last = {}
        self.buffer = b""
        self.quitting = False
        self.status_listener = None
        self.readers = set()
        self.header = None

    @contextmanager
    def reporting(self, directory):
        """One-way subscription to the same header as the foreground owner."""
        with local_listener(directory / SESSION, socket.SOCK_SEQPACKET, "Session status") as listener:
            self.status_listener = listener
            try:
                yield
            finally:
                self.status_listener = None
                while self.readers:
                    self.readers.pop().close()

    def accept_reader(self):
        if self.status_listener is None:
            return
        try:
            peer, _ = self.status_listener.accept()
        except OSError:
            return
        try:
            peer.setblocking(False)
            # A status client only receives events. Discard exited readers
            # and any who tried to write before admitting a new subscriber.
            for old in select.select(list(self.readers), [], [], 0)[0]:
                self.readers.remove(old)
                old.close()
            if same_user(peer) and len(self.readers) < 16:
                peer.sendall(self.header)
                self.readers.add(peer)
                return
        except OSError:
            pass
        peer.close()

    def report(self, header):
        self.header = header
        for peer in list(self.readers):
            try:
                peer.sendall(header)
            except OSError:
                # Never stall audio for a slow or disconnected observer.
                self.readers.remove(peer)
                peer.close()

    def show(self, phase, **fields):
        if phase == "absent" and self.last.get("detail") == "direct":
            # A preference refresh while disconnected cannot confirm a send.
            fields["detail"] = "direct"
        state = dict(phase=phase, **fields)
        if self.last == state:
            return
        self.revision += 1
        before, after = without_meter(self.last), without_meter(state)
        if before != after:
            self.menu_revision = self.revision
        # A CLI edit can move a control without replacing the insert.
        # A queued gesture based on the old position must not overwrite it.
        if before.get("input_fx") != after.get("input_fx"):
            self.fx_revision = self.revision
        if phase == "starting":
            self.start_revision = self.revision
        # Meter traffic and slot changes belong to the panel and FX feeds.
        summary = {k: v for k, v in state.items() if k != "input_fx"}
        header = (json.dumps(summary, separators=(",", ":")) + "\n").encode()
        if header != self.header:
            self.report(header)
        self.publish(state)
        self.last = state

    def frame(self, state):
        return (json.dumps(dict(id=self.revision, **state), separators=(",", ":")) + "\n").encode()

    def publish(self, state):
        self.process.stdin.write(self.frame(state))
        self.process.stdin.flush()

    def read(self, timeout=0, *, reader=None):
        if b"\n" not in self.buffer:
            if reader is None:
                reader = self.process.stdout
            if not select.select([reader], [], [], timeout)[0]:
                return None
            data = os.read(reader.fileno(), 4096)
            if not data:
                raise EOFError("Console closed")
            self.buffer += data
            require(len(self.buffer) < 8192, "unexpected Console output")
            if b"\n" not in self.buffer:
                return None
        line, _, self.buffer = self.buffer.partition(b"\n")
        return self.parse(line)

    def buffered_stop(self):
        # A meter request and Stop may have arrived in the same pipe read.
        # Discard earlier actions only for a complete Stop from this session.
        if b" stop\n" in self.buffer:
            lines = self.buffer.split(b"\n")
            for i, line in enumerate(lines[:-1]):
                if line.partition(b" ")[2] == b"stop" and self.parse(line) == "stop":
                    self.buffer = b"\n".join(lines[i + 1:])
                    return True
        return False

    def parse(self, line):
        key, _, action = line.partition(b" ")
        if key == f"desktop-{self.revision}".encode():
            return action.decode("ascii")
        # OS volume and meter frames can overtake a drag. Stop remains
        # valid for the whole connection, even across an insert change.
        menu = action.startswith(b"input-fx ") and self.last.get("phase") == "ready"
        if ((menu or action == b"stop" or action.startswith(b"input-control "))
                and self.last.get("phase") in ("starting", "ready")):
            revision = key.removeprefix(b"desktop-")
            earliest = self.menu_revision if menu else self.start_revision
            if action.startswith(b"input-control "):
                earliest = max(earliest, self.fx_revision)
            if (key.startswith(b"desktop-") and revision.isdigit() and len(revision) <= 16
                    and earliest <= int(revision) < self.revision):
                return action.decode("ascii")

    def stopping(self):
        return self.quitting or self.read() == "stop"


class Headless(Window):
    """Foreground session. An optional renderer never owns the audio."""

    def __init__(self, fd):
        super().__init__(None)
        self.fd = fd
        self.failed = False
        self.pending = None
        self.listener = self.viewer = None

    @contextmanager
    def listening(self, monitor):
        with local_listener(monitor.parent / VIEW, socket.SOCK_STREAM, "Console attachment") as listener:
            self.listener = listener
            self.greeting = monitor.name.encode("ascii") + b"\n"
            try:
                yield
            finally:
                # Keep an attached window across normal unplug and reconnect.
                self.listener = None

    def detach(self):
        if self.viewer:
            self.viewer.close()
            self.viewer = None
        self.buffer = b""

    def show_viewer(self, state, greeting=b""):
        if self.viewer:
            try:
                self.viewer.sendall(greeting + self.frame(dict(state, attached=True)))
            except OSError:
                # A stalled or closed viewer must not stall device checks.
                self.detach()

    def publish(self, state):
        self.show_viewer(state)
        if state["phase"] in ("observer", "error", "hold", "detected"):
            self.failed = self.quitting = True

    def report(self, header):
        super().report(header)
        self.pending = header
        self.flush()

    def flush(self):
        if self.pending and select.select([], [self.fd], [], 0)[1]:
            try:
                # Lifecycle and route snapshots fit in one atomic pipe write.
                if os.write(self.fd, self.pending) != len(self.pending):
                    raise OSError("incomplete session status")
            except OSError:
                self.failed = self.quitting = True
            self.pending = None

    def buffered_stop(self):
        # Only the foreground session's signals can stop this owner.
        return False

    def read(self, timeout=0):
        self.flush()
        if self.listener and not self.viewer:
            try:
                self.viewer, _ = self.listener.accept()
                self.viewer.setblocking(False)
                if same_user(self.viewer):
                    self.start_revision = self.menu_revision = self.fx_revision = self.revision
                    self.show_viewer(self.last, self.greeting)
                else:
                    self.detach()
            except OSError:
                self.detach()
        if self.viewer:
            try:
                action = super().read(timeout, reader=self.viewer)
                if action == "stop" or super().buffered_stop():
                    self.detach()
                elif (self.last.get("phase") == "absent"
                      and action in ("legacy1176", "insert-prev", "insert-next")):
                    return action
                elif action and action.startswith(("input-fx ", "input-control ")):
                    return action
            except (EOFError, OSError, UnicodeError, RuntimeError):
                self.detach()
            return
        if timeout and not self.quitting:
            time.sleep(timeout)


def attach(directory):
    """Return a live renderer stream and its private panel socket, if offered."""
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        peer.settimeout(1)
        peer.connect(str(directory / VIEW))
        if same_user(peer):
            # Don't consume any of the renderer's first JSON frame.
            with peer.makefile("rb", buffering=0) as stream:
                name = stream.readline(24)
            if re.fullmatch(rb"m-[0-9a-f]{12}\.sock\n", name):
                peer.setblocking(True)
                return peer, directory / name[:-1].decode("ascii")
    except OSError:
        pass
    peer.close()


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


def ready(window, device, rate, insert=None):
    """Each check verifies the published name, object serial, port and index."""
    state = device.check()
    sink = state["sink"]
    source = state["source"]
    output = [round(100 * v / 65536) for v in sink["volume"]]
    if isinstance(insert, bool):
        insert = {"legacy1176": insert}
    window.show("ready", rate=rate, detail=route_detail(state), muted=sink["muted"],
                **(insert if isinstance(insert, dict) else {}),
                volume=max(output) if sink["selected"] else None,
                output_selected=sink["selected"], input_selected=source["selected"], input_muted=source["muted"],
                output_volume=output, input_volume=[round(100 * v / 65536) for v in source["volume"]])


def interact(window, device, audio):
    """Drain pending control edits before withdrawing the desktop routes."""
    with audio.controls() as endpoint:
        try:
            status = getattr(audio, "daw_status", None)
            ready(window, device, audio.rate, status)
            checked = time.monotonic()
            while True:
                action = window.read(.08)
                audio.check()
                if window.quitting or action == "stop":
                    return
                window.accept_reader()
                if isinstance(status, dict) and "input_fx" in status:
                    # Stop takes priority over each step of an insert change.
                    if window.buffered_stop():
                        return
                    audio.advance_input()
                    # Reject edits invalidated by a new panel sample or receipt.
                    if action:
                        current = audio.daw_status
                        if current.get("active") and without_meter(current) == without_meter(status):
                            audio.input_action(action)
                    if endpoint is not None:
                        endpoint.poll(audio.daw_status.get("active"))
                    updated = audio.daw_status
                    if updated != status:
                        window.show(**{**window.last, **updated})
                        status = updated
                if time.monotonic() - checked >= 1:
                    status = getattr(audio, "daw_status", None)
                    ready(window, device, audio.rate, status)
                    checked = time.monotonic()
        except (BrokenPipeError, EOFError):
            # A closed GUI is an ordinary request to stop. Audio and driver
            # checks still have to complete before the worker can remove it.
            window.quitting = True


def run_session(window, device, audio):
    """Release the desktop routes before closing the bridge or its PCM devices."""
    with device:
        try:
            device.check()
            audio.check_links()
            if device.native is not None:
                device.activate()
            device.keep_defaults = True
            interact(window, device, audio)
            with suppress(BrokenPipeError):
                window.show("stopping")
            audio.clear_sends()
        except Exception:
            # A failed device or lost receipt cannot authorize a hardware
            # command. The worker distinguishes a confirmed unplug.
            with suppress(OSError, sp.SubprocessError, RuntimeError, ValueError, KeyError):
                device.silence()
            if audio.removed(wait=True):
                device.detached = True
            raise


@contextmanager
def inhibit_sleep():
    # logind releases the inhibitor when the last descriptor closes.
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    _, fds = bus.call_with_unix_fd_list_sync(
        "org.freedesktop.login1", "/org/freedesktop/login1",
        "org.freedesktop.login1.Manager", "Inhibit",
        GLib.Variant("(ssss)", ("sleep", "Open Apollo Console", "Audio active", "block")),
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
    with (runtime / "desktop.lock").open("a") as owner, ExitStack() as views:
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
        device = Desktop(endpoints=backend.endpoints, pactl=options.pactl, normal=True,
                         pipewire_prefix=options.pipewire_prefix)
        try:
            device.preflight()
        except DesktopBusy:
            window.show("error", detail="busy")
            return True
        except DesktopOffline:
            window.show("error")
            return True
        window.show("starting", rate=backend.rate)
        cancelled = False
        with inhibit_sleep(), ExitStack() as cleanup:
            if not window.stopping():
                with backend.open(runtime, options.pipewire_prefix, PORT, window.stopping, options.monitor) as audio:
                    if audio is not None:
                        views.enter_context(window.reporting(runtime))
                        if isinstance(window, Headless):
                            views.enter_context(window.listening(options.monitor))
                        device.folder = audio.folder
                        device.native = getattr(audio, "native", None)
                        if device.native is not None:
                            # The bridge keeps both streams on silence until
                            # its PCM workers exit. Retire only unused routes.
                            cleanup.callback(device.retire_adapters)
                        try:
                            run_session(window, device, audio)
                        except (DesktopBusy, DesktopPortsUnavailable) as error:
                            # Desktop.__enter__ has reaped its children. Only
                            # before publication can a failed handshake use the
                            # backend's ordinary, fully checked shutdown.
                            if device.adapters:
                                raise
                            if isinstance(error, DesktopPortsUnavailable):
                                traceback.print_exc()
                                audio.check(starting=True)
                            elif device.children:
                                raise
                            cancelled = True
                            with suppress(BrokenPipeError):
                                window.show("stopping")
        if backend.detached:
            if getattr(backend, "monitor_uncertain", False) is True:
                window.show("absent", detail="direct")
            else:
                window.show("absent")
        elif getattr(backend, "phantom_fault", False) is True:
            # A clean process exit is not a receipt for an in-flight CLI edit.
            window.show("error", phantom_uncertain=True)
        elif cancelled:
            window.show("detected", detail="power")
        else:
            window.show("closed", detail="muted" if device.left_muted else None)


def watch(window, discover, runtime, options):
    """One attempt per physical appearance. A second window never takes over."""
    previous = None
    setting = getattr(options, "choose_insert", None)
    while not window.quitting:
        backend = discover()
        if backend is None:
            if previous is None or not previous.present():
                previous = None
                if setting:
                    setting(window)
                    continue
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
                phase = "hold" if backend.in_use() else "error"
                fields = {}
                if getattr(backend, "monitor_uncertain", False) is True:
                    fields["detail"] = "direct"
                if getattr(backend, "phantom_uncertain", False) is True:
                    fields["phantom_uncertain"] = True
                window.show(phase, **fields)
            if backend.detached:
                previous = None
        elif window.last.get("phase") == "observer" and not backend.in_use():
            window.show("closed")
        window.read(.5)


def main(argv=None):
    os.environ.pop("OA_INPUT_FX_FD", None)
    p = argparse.ArgumentParser(description="Open Apollo Console on a supported local desktop backend")
    p.add_argument("--console", type=Path, default=Path("uaconsole"))
    p.add_argument("--pipewire-prefix", type=Path, help="PipeWire runtime for the audio bridge")
    p.add_argument("--pactl", default="pactl")
    p.add_argument("--check", action="store_true", help="check desktop tools without starting audio")
    p.add_argument("--headless", action="store_true", help="run in the foreground without a window")
    p.add_argument("--daw", metavar="PROFILE", help="read or save a DAW preference without starting audio")
    options = p.parse_args(argv)
    from oa_console_twin import choose_insert, discover
    options.choose_insert = choose_insert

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
    if options.daw is not None:
        from oa_console_twin import daw_preference
        try:
            result = daw_preference(options.daw)
        except (OSError, RuntimeError, ValueError) as error:
            print(json.dumps(dict(result="unavailable", message=str(error))))
            p.exit(1)
        print(json.dumps(result))
        return
    runtime = runtime_directory()
    options.monitor = runtime / f"m-{secrets.token_hex(6)}.sock"
    args = [options.console, "--panel", "--desktop-session", "--engine", f"127.0.0.1:{PORT}",
            "--monitor-socket"]
    with ExitStack() as cleanup:
        if options.headless:
            # Keep child logs and cleanup messages out of the JSON stream.
            events = os.dup(sys.stdout.fileno())
            cleanup.callback(os.close, events)
            cleanup.callback(os.dup2, events, sys.stdout.fileno())
            os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
            window = Headless(events)
            cleanup.callback(window.detach)
        else:
            attachment = attach(runtime)
            if attachment:
                peer, monitor = attachment
                with peer:
                    # Hand the existing renderer protocol straight to Console.
                    os.dup2(peer.fileno(), 0)
                    os.dup2(peer.fileno(), 1)
                    os.execvp(str(options.console), [*args, monitor])
            gui = cleanup.enter_context(sp.Popen([*args, options.monitor], stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0))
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
            if not options.headless and gui.poll() is None:
                gui.terminate()
        if options.headless and window.failed:
            p.exit(1)


if __name__ == "__main__":
    main()
