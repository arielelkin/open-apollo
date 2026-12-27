# SPDX-License-Identifier: GPL-2.0-only
"""Publish a running Twin stereo session to the user's existing PipeWire graph."""

import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import time


NAMES = {"sink": "open_apollo_twin_mkii_mon", "source": "open_apollo_twin_mkii_line"}
TARGETS = {"sink": "oa_monitor", "source": "oa_line"}
STREAMS = {"sink": "sink_inputs", "source": "source_outputs"}
# Match the private stereo endpoints. PipeWire JACK suffixes duplicate
# descriptions with a transient node id, breaking saved Ardour patches.
LABELS = {"sink": "Apollo Twin MkII MON L/R", "source": "Apollo Twin MkII LINE 1/2"}


def tunnel(folder, kind):
    """Load in a disposable client, never in the desktop daemon."""
    address = json.dumps("unix:" + str(folder / "pulse/native"))
    props = f"""{{
        tunnel.mode = {kind}
        pulse.server.address = {address}
        target.object = {TARGETS[kind]}
        audio.format = S32 audio.rate = 48000 audio.channels = 2 audio.position = [ FL FR ]
        node.name = {NAMES[kind]} node.description = "{LABELS[kind]}" node.network = false
        stream.props = {{
            node.nick = "{LABELS[kind]}" device.icon-name = audio-card priority.session = 1
            node.dont-fallback = true node.dont-reconnect = true node.always-process = true
        }}
    }}"""
    return ["setpriv", "--pdeathsig=TERM", "--no-new-privs", "--", "pw-cli", "-m",
            "load-module", "libpipewire-module-pulse-tunnel", " ".join(props.splitlines())]


def devices(state):
    for kind in NAMES:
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

    def __init__(self, folder=None, *, pactl="pactl", env=None, log=None):
        self.folder = Path(folder) if folder is not None else None
        self.pactl = pactl
        self.env = dict(os.environ if env is None else env)
        self.log = log
        self.children = []
        self.original = {}
        self.changed = []
        self.left_muted = False
        # A normal desktop session may leave the user's choices to
        # WirePlumber after both selections have been confirmed.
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

    @staticmethod
    def streams(state, kind):
        return [s for s in state[STREAMS[kind]] if not s["corked"]]

    @classmethod
    def require_idle(cls, state):
        """Check before starting hardware, and again before changing desktop routes."""
        if any(cls.streams(state, kind) for kind in NAMES):
            raise RuntimeError("pause playback and stop recording before connecting the desktop")

    def mute_fallbacks(self, current):
        # A newly plugged device or a new port on an existing device
        # can have an independent, initially unmuted volume control.
        changed = False
        for (kind, name), node in current.items():
            if name == NAMES[kind] or node["mute"]:
                continue
            changed = True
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
        if self.children and self.mute_fallbacks(current):
            raise RuntimeError("an alternate desktop audio device was unmuted")
        for key, node in self.original.items():
            if (key not in current or identity(current[key]) != identity(node)
                    or not current[key]["mute"]):
                raise RuntimeError(f"desktop device changed: {key[1]}")
        if current.keys() - self.original.keys() - set(expected):
            raise RuntimeError("an unexpected audio device appeared")

    def check(self, starting=False):
        if not (self.folder / "ready").is_file() or any(p.poll() is not None for p in self.children):
            raise RuntimeError("lost desktop or backend audio process")
        state = self.snapshot()
        current = dict(devices(state))
        expected = list(NAMES.items())[:len(self.children)]
        self.check_fallbacks(current, expected)
        result = {}
        for kind, name in expected:
            node = current.get((kind, name))
            if node is None and starting:
                return None
            if (node is None or node["description"] != LABELS[kind]
                    or node["channel_map"] != "front-left,front-right"
                    or node["sample_specification"] != "s32le 2ch 48000Hz"
                    or self.published.setdefault(kind, identity(node)) != identity(node)):
                raise RuntimeError(f"missing or changed Apollo {kind}")
            streams = self.streams(state, kind)
            # A resumed stream may still target a muted device despite the default.
            # Count only verified alternatives, excluding monitors and unlinked streams.
            alternates = {n["index"] for (k, _), n in self.original.items() if k == kind}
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
                or (self.folder is not None and runtime.samefile(self.folder))
                or not (runtime / "pulse/native").is_socket()
                or not (runtime / "pipewire-0").is_socket()):
            raise ValueError("need a local PipeWire desktop separate from the stereo session")
        self.env.update(PIPEWIRE_REMOTE="pipewire-0", PIPEWIRE_RUNTIME_DIR=str(runtime),
                        PULSE_SERVER="unix:" + str(runtime / "pulse/native"), LC_ALL="C")
        state = self.snapshot()
        self.require_idle(state)
        original = {}
        for key, node in devices(state):
            if key in original:
                raise RuntimeError("ambiguous desktop audio device name")
            if key in NAMES.items():
                raise RuntimeError("an Apollo desktop session is already published")
            original[key] = node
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
            state = self.snapshot()
            self.require_idle(state)
            self.check_fallbacks(dict(devices(state)))
            for kind in NAMES:
                self.children.append(sp.Popen(tunnel(self.folder, kind), env=self.env,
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
            if current.get(key) != NAMES[kind] or present.get(kind, published) != published:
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

        def inspect():
            state = self.snapshot()
            for kind, key in STREAMS.items():
                # During a failed launch we cannot tell whether even a
                # paused stream briefly attached to a disappearing tunnel.
                targets = {node["index"] for node in state[kind + "s"]}
                if any(failed_launch or not s["corked"] or s.get(kind) not in targets
                       for s in state[key]):
                    active.add(kind)
            return dict(devices(state))

        try:
            nodes = inspect()
            # An orphaned stream can appear corked between unlink and
            # rerouting. Never unmute a fallback after a lost backend.
            if self.children:
                # A failed second launch may leave only the first endpoint.
                # Every endpoint we actually saw must still be intact.
                present = {kind: identity(nodes[kind, name]) for kind, name in NAMES.items()
                           if (kind, name) in nodes}
                clean = (clean and (self.folder / "ready").is_file()
                         and present == self.published
                         and (starting or len(present) == len(NAMES))
                         and all(p.poll() is None for p in self.children[:len(present)]))
                if self.mute_fallbacks(nodes):
                    clean = False
                remember = self.keep_defaults and not starting and (clean or self.detached)
                if self.published and not remember:
                    self.restore_defaults(present)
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
        deadline = time.monotonic() + 2
        while True:
            current = inspect()
            if not current.keys() & NAMES.items():
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("Apollo desktop devices still present, leaving fallbacks muted")
            time.sleep(.05)
        for i, key in enumerate(self.changed):
            if i:
                current = inspect()
            kind, name = key
            old, now = self.original[key], current.get(key)
            if (not clean or current.keys() & NAMES.items() or not now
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
