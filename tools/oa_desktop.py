# SPDX-License-Identifier: GPL-2.0-only
"""Publish a running stereo session to the user's existing PipeWire graph."""

import json
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
import time

from oa_twin_mkii import DESKTOP_ENDPOINTS

STREAMS = {"sink": "sink_inputs", "source": "source_outputs"}
# Compatibility for clients of the original Twin desktop command.
NAMES = {k: v[0] for k, v in DESKTOP_ENDPOINTS.items()}
TARGETS = {k: v[1] for k, v in DESKTOP_ENDPOINTS.items()}
LABELS = {k: v[2] for k, v in DESKTOP_ENDPOINTS.items()}
MUTE_TIMEOUT = .25
MUTE_ERROR = "could not confirm alternate desktop audio devices are muted"


class DesktopBusy(RuntimeError):
    """Wait for active desktop streams to stop before starting a session."""


class DesktopOffline(ValueError):
    """The local desktop audio sockets have not appeared yet."""


def tunnel(folder, kind, endpoints=DESKTOP_ENDPOINTS):
    """Load in a disposable client, never in the desktop daemon."""
    name, target, label = endpoints[kind]
    label = json.dumps(label, ensure_ascii=False)
    address = json.dumps("unix:" + str(folder / "pulse/native"))
    props = f"""{{
        tunnel.mode = {kind}
        pulse.server.address = {address}
        target.object = {target}
        audio.format = S32 audio.rate = 48000 audio.channels = 2 audio.position = [ FL FR ]
        node.name = {name} node.description = {label} node.network = false
        stream.props = {{
            node.nick = {label} device.icon-name = audio-card priority.session = 1
            node.dont-fallback = true node.dont-reconnect = true node.always-process = true
        }}
    }}"""
    return ["setpriv", "--pdeathsig=TERM", "--no-new-privs", "--", "pw-cli", "-m",
            "load-module", "libpipewire-module-pulse-tunnel", " ".join(props.splitlines())]


def devices(state):
    for kind in STREAMS:
        for node in state[kind + "s"]:
            if kind == "source" and node["properties"].get("media.class") == "Audio/Sink":
                continue  # PipeWire also lists every sink's monitor as a source.
            yield (kind, node["name"]), node


def identity(node):
    return node["index"], node["properties"]["object.serial"], node.get("active_port")


def defaults(env):
    data = sp.check_output(["pw-dump"], env=env, timeout=3, start_new_session=True)
    meta, = [o["metadata"] for o in json.loads(data)
             if o["type"].endswith(":Metadata") and o["props"]["metadata.name"] == "default"]
    return {entry["key"]: entry["value"]["name"] for entry in meta
            if entry["subject"] == 0 and entry["key"] in (
                "default.configured.audio.sink", "default.configured.audio.source")}


class Desktop:
    """Publish both devices together and silence alternate destinations before discovery."""

    def __init__(self, folder=None, *, endpoints=DESKTOP_ENDPOINTS, pactl="pactl", env=None, log=None):
        # Names must match the private graph. PipeWire JACK suffixes duplicate
        # descriptions with transient IDs, breaking saved Ardour patches.
        if not isinstance(endpoints, dict) or endpoints.keys() != STREAMS.keys():
            raise ValueError("the stereo bridge needs one sink and one source")
        self.endpoints = {}
        for kind in STREAMS:
            row = endpoints[kind]
            if not isinstance(row, (tuple, list)) or len(row) != 3:
                raise ValueError("invalid stereo endpoint")
            name, target, label = row
            if (not all(isinstance(k, str) and re.fullmatch(r"[a-zA-Z0-9._-]+", k) for k in (name, target))
                    or not isinstance(label, str) or not label.strip()):
                raise ValueError("invalid stereo endpoint")
            self.endpoints[kind] = tuple(row)
        if self.endpoints["sink"][2] == self.endpoints["source"][2]:
            raise ValueError("the stereo endpoints need distinct labels")
        self.names = {k: v[0] for k, v in self.endpoints.items()}
        self.folder = Path(folder) if folder is not None else None
        self.pactl = pactl
        self.env = dict(os.environ if env is None else env)
        self.log = log
        self.children = []
        self.original = {}
        self.changed = []
        self.left_muted = False
        self.allow_fallback_changes = False
        self._fallbacks = None
        self._no_restore = set()
        # A normal desktop session may leave the user's individual
        # choices to WirePlumber once the private links are verified.
        self.keep_defaults = False
        # A confirmed hardware disconnect ends audio immediately, but the
        # user's device preferences still apply on the next attachment.
        self.detached = False
        self.published = {}

    def pact(self, *args):
        return sp.check_output([self.pactl, *map(str, args)], text=True,
                               env=self.env, timeout=2, start_new_session=True).strip()

    def snapshot(self):
        return json.loads(self.pact("-f", "json", "list"))

    def _graph(self, *, guard=False):
        state = self.snapshot()
        # Mute by index before validating names or Apollo endpoints. A
        # duplicate name must not hide a destination during a routing fault.
        entries = list(devices(state))
        writes = self.mute_fallbacks(entries) if guard and self.children else set()
        nodes = dict(entries)
        if len(nodes) != len(entries):
            raise RuntimeError("ambiguous desktop audio device name")
        # A port can switch back before teardown. Its old mute no longer
        # authorizes an unmute, even if the two final snapshots match.
        self._no_restore.update(key for key in self.changed if key not in nodes
                                or identity(nodes[key]) != identity(self.original[key]))
        return state, nodes, writes

    @staticmethod
    def streams(state, kind):
        return [s for s in state[STREAMS[kind]] if not s["corked"]]

    @classmethod
    def require_idle(cls, state):
        """Check before starting hardware, and again before changing desktop routes."""
        if any(cls.streams(state, kind) for kind in STREAMS):
            raise DesktopBusy("pause playback and stop recording before connecting the desktop")

    def silence(self):
        """Guard alternate routes even if the bridge or a tunnel has died."""
        _, nodes, _ = self._graph(guard=True)
        sink = nodes.get(("sink", self.names["sink"]))
        if sink and not sink["mute"] and identity(sink) == self.published.get("sink"):
            self.pact("set-sink-mute", sink["index"], 1)

    def mute_fallbacks(self, current):
        # A newly plugged device or a new port on an existing device
        # can have an independent, initially unmuted volume control.
        changed = set()
        for (kind, name), node in current:
            if name == self.names[kind] or node["mute"]:
                continue
            changed.add((kind, name))
            # A new device or port does not have a safe restore target.
            self.left_muted = True
            try:
                self.pact(f"set-{kind}-mute", node["index"], 1)
            except (OSError, sp.SubprocessError) as exc:
                print(f"Could not mute {name}: {exc}", file=sys.stderr)
        return changed

    def check_fallbacks(self, current, expected=()):
        # Before publication there is no route to lose. Abort discovery
        # without touching a device that arrived after the initial snapshot.
        for key, node in self.original.items():
            if (key not in current or identity(current[key]) != identity(node)
                    or not current[key]["mute"]):
                raise RuntimeError(f"desktop device changed: {key[1]}")
        if current.keys() - self.original.keys() - set(expected):
            raise RuntimeError("an unexpected audio device appeared")

    def _read_published(self, expected, starting):
        if not (self.folder / "ready").is_file() or any(p.poll() is not None for p in self.children):
            raise RuntimeError("lost desktop or backend audio process")
        state, current, writes = self._graph(guard=True)
        if starting or not self.allow_fallback_changes:
            if writes:
                raise RuntimeError("an alternate desktop audio device was unmuted")
            self.check_fallbacks(current, expected)
        for kind, name in expected:
            node = current.get((kind, name))
            if node is None and starting:
                return None
            if (node is None or node["description"] != self.endpoints[kind][2]
                    or node["channel_map"] != "front-left,front-right"
                    or node["sample_specification"] != "s32le 2ch 48000Hz"
                    or self.published.setdefault(kind, identity(node)) != identity(node)):
                raise RuntimeError(f"missing or changed Apollo {kind}")
        return state, current, writes

    def check(self, starting=False):
        expected = list(self.names.items())[:len(self.children)]
        deadline = time.monotonic() + MUTE_TIMEOUT
        unmuted = False
        while True:
            graph = self._read_published(expected, starting)
            if graph is None:
                return None
            state, current, writes = graph
            if not writes:
                break
            # A USB sink and source can arrive in separate snapshots. Recheck
            # Apollo and every stream, retaining any unmute of a known route.
            if self._fallbacks is None:
                self._fallbacks = {key: identity(node) for key, node in self.original.items()}
            unmuted |= any(identity(current[key]) == self._fallbacks.get(key) for key in writes)
            if time.monotonic() >= deadline:
                raise RuntimeError(MUTE_ERROR)
            time.sleep(.05)
        if unmuted:
            raise RuntimeError("an alternate desktop audio device was unmuted")
        if self.allow_fallback_changes and not starting:
            self._fallbacks = {key: identity(node) for key, node in current.items()
                               if key not in expected}
        result = {}
        for kind, name in expected:
            node = current[kind, name]
            streams = self.streams(state, kind)
            # A resumed stream may still target a muted device despite the default.
            # Count only verified alternatives, excluding monitors and unlinked streams.
            alternates = {n["index"] for (k, other), n in current.items()
                          if k == kind and other != name}
            result[kind] = dict(selected=self.pact("get-default-" + kind) == name,
                                muted=node["mute"], state=node["state"],
                                active=sum(s[kind] == node["index"] for s in streams),
                                elsewhere=sum(s[kind] in alternates for s in streams),
                                volume=[node["volume"][ch]["value"]
                                        for ch in ("front-left", "front-right")])
        return result

    def preflight(self):
        """Check the local desktop read-only, before the hardware or tunnels start."""
        # Refuse alternate Pulse servers. Muting the wrong desktop would
        # leave the real fallback audible if a tunnel or bridge disappeared.
        runtime = Path(self.env.get("XDG_RUNTIME_DIR", ""))
        if (os.geteuid() == 0 or not runtime.is_absolute()
                or (self.folder is not None and runtime.samefile(self.folder))):
            raise ValueError("need a local PipeWire desktop separate from the stereo session")
        if not (runtime / "pulse/native").is_socket() or not (runtime / "pipewire-0").is_socket():
            raise DesktopOffline("waiting for local desktop audio")
        self.env.update(PIPEWIRE_REMOTE="pipewire-0", PIPEWIRE_RUNTIME_DIR=str(runtime),
                        PULSE_SERVER="unix:" + str(runtime / "pulse/native"), LC_ALL="C")
        state, original, _ = self._graph()
        self.require_idle(state)
        if original.keys() & self.names.items():
            raise RuntimeError("an Apollo desktop session is already published")
        return original

    def __enter__(self):
        if self.folder is None:
            raise ValueError("publication requires a stereo session")
        # A check done before driver load cannot authorize a later graph.
        self.original = self.preflight()
        self.previous = defaults(self.env)
        try:
            for (kind, name), node in self.original.items():
                if not node["mute"]:
                    # The server may apply the mute before pactl times out.
                    self.changed.append((kind, name))
                    self.pact(f"set-{kind}-mute", node["index"], 1)
            state, current, _ = self._graph()
            self.require_idle(state)
            self.check_fallbacks(current)
            for kind in self.names:
                self.children.append(sp.Popen(tunnel(self.folder, kind, self.endpoints), env=self.env,
                                              stdin=sp.DEVNULL, stdout=sp.DEVNULL,
                                              stderr=self.log, start_new_session=True))
                # Negotiate one tunnel at a time. The 1.0.x module performs
                # a synchronous Pulse handshake before publishing its node.
                deadline = time.monotonic() + 8
                while not self.check(starting=True):
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"PipeWire desktop {kind} did not appear")
                    time.sleep(.1)
            return self
        except BaseException:
            self.close(starting=True)
            raise

    def restore_defaults(self, present):
        """Only undo a selection of one of this session's own devices."""
        current = defaults(self.env)
        for kind, published in self.published.items():
            key = "default.configured.audio." + kind
            # A vanished tunnel can leave a stale preference. A replacement
            # with the same name belongs to another session.
            if current.get(key) != self.names[kind] or present.get(kind, published) != published:
                continue
            args = (["0", key, json.dumps({"name": self.previous[key]}), "Spa:String:JSON"]
                    if key in self.previous else ["-d", "0", key])
            sp.run(["pw-metadata", "-n", "default", *args], env=self.env, timeout=2,
                   stdout=sp.DEVNULL, check=True, start_new_session=True)

    def close(self, *, clean=True, starting=False):
        try:
            self._close(clean, starting)
        except BaseException:
            # A snapshot, child wait or unmute can fail before the loop
            # below has established which routes were safely restored.
            self.left_muted |= bool(self.changed)
            raise

    def _close(self, clean, starting):
        # Even if the server vanished, signal both clients. Never unload
        # modules by number in a restarted or unrelated desktop daemon.
        active = set()
        clean = clean and not self.detached
        failed_launch = starting and bool(self.children)
        failure = None

        def inspect(*, guard=False):
            state, nodes, writes = self._graph(guard=guard)
            for kind, key in STREAMS.items():
                # During a failed launch we cannot tell whether even a
                # paused stream briefly attached to a disappearing tunnel.
                targets = {node["index"] for node in state[kind + "s"]}
                if any(failed_launch or not s["corked"] or s.get(kind) not in targets
                       for s in state[key]):
                    active.add(kind)
            return nodes, writes

        def guarded(deadline):
            nonlocal clean, failure
            while True:
                nodes, writes = inspect(guard=True)
                if not writes:
                    return nodes
                clean = False
                if time.monotonic() >= deadline:
                    # Preserve the last unambiguous endpoints for default
                    # rollback, but never restore mutes after a timeout.
                    failure = failure or RuntimeError(MUTE_ERROR)
                    return nodes
                time.sleep(.05)

        try:
            nodes = guarded(time.monotonic() + MUTE_TIMEOUT)
            # An orphaned stream can appear corked between unlink and
            # rerouting. Never unmute a fallback after a lost backend.
            if self.children:
                # A failed second launch may leave only the first endpoint.
                # Every endpoint we actually saw must still be intact.
                present = {kind: identity(nodes[kind, name]) for kind, name in self.names.items()
                           if (kind, name) in nodes}
                clean = (clean and (self.folder / "ready").is_file()
                         and present == self.published
                         and (starting or len(present) == len(self.names))
                         and all(p.poll() is None for p in self.children[:len(present)]))
                remember = self.keep_defaults and not starting and (clean or self.detached)
                if self.published and not remember:
                    self.restore_defaults(present)
        except BaseException as exc:
            # Even a failed inspection must not skip the removal guard.
            failure = failure or exc
        finally:
            for child in self.children:
                child.terminate()
            for child in self.children:
                try:
                    child.wait(3)
                except sp.TimeoutExpired:
                    child.kill()
                    child.wait(2)
        # Exiting pw-cli closes its socket. Desktop graph removal is
        # asynchronous, so wait for the removal before restoring mutes.
        try:
            deadline = time.monotonic() + 2
            while True:
                current = guarded(deadline)
                if not current.keys() & self.names.items():
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("Apollo desktop devices still present, leaving fallbacks muted")
                time.sleep(.05)
        except BaseException as exc:
            failure = failure or exc
        if failure is not None:
            raise failure
        for i, key in enumerate(self.changed):
            if i:
                current, _ = inspect()
            kind, name = key
            old, now = self.original[key], current.get(key)
            if (not clean or current.keys() & self.names.items() or not now or key in self._no_restore
                    or identity(old) != identity(now) or old["volume"] != now["volume"]
                    or kind in active or (self.children and not (self.folder / "ready").is_file())):
                self.left_muted = True
                print(f"Check {name} in Sound Settings before unmuting.", file=sys.stderr)
            elif now["mute"]:
                self.pact(f"set-{kind}-mute", now["index"], 0)

    def __exit__(self, typ, value, tb):
        self.close(clean=typ is None)


def serve(folder):
    pending = []

    def stop(signum, frame):
        pending.append(signum)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    with Desktop(folder) as desktop:
        print(f"Select {LABELS['sink']} for output and {LABELS['source']} for input "
              "in Sound Settings. Other devices are muted.")
        print("Pause playback and stop recording before pressing Ctrl+C.", flush=True)
        while not pending:
            desktop.check()
            time.sleep(1)
