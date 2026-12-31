# SPDX-License-Identifier: GPL-2.0-only
"""Publish a running stereo session to the user's existing PipeWire graph."""

import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess as sp
import sys
import time

from oa_twin_mkii import DESKTOP_ENDPOINTS

# A checkout and the desktop install keep this with the mixer. The
# standalone CLI zipapp carries the same module at its archive root.
if Path(__file__).is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mixer-engine"))
from pipewire_dump import graph_objects, label_stereo_ports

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


class DesktopPortsUnavailable(RuntimeError):
    """A desktop tunnel exited or failed to expose the requested ports."""


def tunnel(folder, kind, endpoints=DESKTOP_ENDPOINTS, *, internal=None, client="pw-cli"):
    """Load in a disposable client, never in the desktop daemon."""
    name, target, label = endpoints[kind]
    stream = ""
    if internal:
        # A local monitor tap for MON, a feed into the virtual LINE source.
        # Never let policy choose another endpoint for either private stream.
        name = label = internal
        direction = "Input" if kind == "sink" else "Output"
        stream = (f"media.class = Stream/{direction}/Audio/Internal node.autoconnect = false "
                  "state.restore-props = false state.restore-target = false")
    label = json.dumps(label, ensure_ascii=False)
    address = json.dumps("unix:" + str(folder / "pulse/native"))
    props = f"""{{
        tunnel.mode = {kind}
        pulse.server.address = {address}
        target.object = {target}
        audio.format = S32 audio.rate = 48000 audio.channels = 2 audio.position = [ FL FR ]
        node.name = {name} node.description = {label} node.network = false
        stream.props = {{
            {stream}
            node.nick = {label} device.icon-name = audio-card priority.session = 1
            node.dont-fallback = true node.dont-reconnect = true node.always-process = true
        }}
    }}"""
    return ["setpriv", "--pdeathsig=TERM", "--no-new-privs", "--", client, "-m",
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
    data = sp.check_output(["pw-dump"], env=env, timeout=3, start_new_session=True, text=True)
    meta, = [o["metadata"] for o in graph_objects(data)
             if o["type"].endswith(":Metadata") and o["props"]["metadata.name"] == "default"]
    return {entry["key"]: entry["value"]["name"] for entry in meta
            if entry["subject"] == 0 and entry["key"] in (
                "default.configured.audio.sink", "default.configured.audio.source")}


class Desktop:
    """Publish normal desktop devices, or guard alternate routes in the attended test."""

    def __init__(self, folder=None, *, endpoints=DESKTOP_ENDPOINTS, pactl="pactl", env=None, log=None,
                 normal=False, pipewire_prefix=None, native=None):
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
        self.client, self.client_env = "pw-cli", {}
        if pipewire_prefix is not None:
            # Console can supply a complete companion runtime. Keep older
            # server-only prefixes on the system client and module as a pair.
            from panel_audio import graph_environment
            server, env = graph_environment(pipewire_prefix, {})
            client = server.with_name("pw-cli")
            module = Path(env["PIPEWIRE_MODULE_DIR"]) / "libpipewire-module-pulse-tunnel.so"
            if client.is_file() and os.access(client, os.X_OK) and module.is_file():
                self.client, self.client_env = client, env
        self.normal = normal
        self.native = native
        self._activation_pending = False
        self._serials = {}
        self.adapters = {}
        self.links = set()
        if normal:
            for key in ("PIPEWIRE_AUTOCONNECT", "PIPEWIRE_NODE", "PIPEWIRE_PROPS"):
                self.env.pop(key, None)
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
        writes = self.mute_fallbacks(entries) if guard and self.children and not self.normal else set()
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
        """Stop the desktop feed on a fault, retaining the bench mute guard."""
        if self.normal:
            # Cut both feeds without changing a retained device's mute.
            self.stop_feeds()
            return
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
        if not self.normal and (starting or not self.allow_fallback_changes):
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
                    or (self.normal and self.adapter_path(kind, node["properties"]) != self.adapters[kind])
                    or self.published.setdefault(kind, identity(node)) != identity(node)):
                raise RuntimeError(f"missing or changed Apollo {kind}")
        return state, current, writes

    def check(self, starting=False):
        expected = list(self.names.items())
        if not self.normal:
            expected = expected[:len(self.children)]
        if self.links and not starting:
            # pw-cli can outlive a failed module. Check the real links too.
            self.require_links()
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
        """Check the local desktop before starting the hardware or streams."""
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
        if self.normal:
            for kind, name in self.names.items():
                existing = original.get((kind, name))
                if existing:
                    self.adapter_path(kind, existing["properties"])
            return original
        self.require_idle(state)
        if original.keys() & self.names.items():
            raise RuntimeError("an Apollo desktop session is already published")
        return original

    def pipewire(self, *args):
        return sp.check_output(args, env=self.env, text=True, timeout=3,
                               stdin=sp.DEVNULL, start_new_session=True)

    @staticmethod
    def adapter_path(kind, props):
        path = props.get("object.path", "")
        if (not re.fullmatch(f"open-apollo-{kind}-[a-f0-9]{{24}}", path)
                or props.get("factory.name") != "support.null-audio-sink"
                or props.get("object.linger") != "true"
                or props.get("monitor.channel-volumes") != "true"):
            raise RuntimeError(f"unrecognized Apollo desktop {kind}")
        return path

    def publish_adapter(self, kind, name):
        # A disappearing endpoint would let policy move live recordings
        # to another microphone. Keep the public ports in the desktop server,
        # independent of the private graph, the hardware and the Console.
        existing = self.original.get((kind, name))
        if existing:
            self.adapters[kind] = self.adapter_path(kind, existing["properties"])
            return
        path = self.adapters[kind] = f"open-apollo-{kind}-" + secrets.token_hex(12)
        label = json.dumps(self.endpoints[kind][2], ensure_ascii=False)
        media = "Audio/Sink" if kind == "sink" else "Audio/Source/Virtual"
        props = f"""{{
            factory.name = support.null-audio-sink media.class = {media}
            object.linger = true object.path = {path} node.virtual = true
            node.name = {name} node.description = {label} node.nick = {label}
            device.icon-name = audio-card priority.session = 1
            monitor.passthrough = true monitor.channel-volumes = true
            audio.format = S32 audio.rate = 48000 audio.channels = 2 audio.position = [ FL FR ]
        }}"""
        self.pipewire("pw-cli", "create-node", "adapter", " ".join(props.splitlines()))

    def wait_ports(self, ports, deadline):
        while True:
            current = self.pipewire("pw-link", "-io").splitlines()
            for kind, child in zip(self.names, self.children):
                status = child.poll()
                if status is not None:
                    raise DesktopPortsUnavailable(f"Apollo desktop {kind} tunnel exited ({status})")
            if not (self.folder / "ready").is_file():
                raise RuntimeError("lost backend audio process")
            if ports.issubset(current):
                return
            if time.monotonic() >= deadline:
                missing = ", ".join(sorted(ports.difference(current)))
                raise DesktopPortsUnavailable(f"missing Apollo desktop ports: {missing}")
            time.sleep(.05)

    def link_adapter(self, kind, name, internal, deadline):
        if kind == "sink":
            output, target = name + ":monitor_", internal + ":input_"
        else:
            output, target = internal + ":output_", name + ":input_"
        pairs = [(output + side, target + side) for side in ("FL", "FR")]
        self.wait_ports({port for pair in pairs for port in pair}, deadline)
        for source, dest in pairs:
            self.pipewire("pw-link", source, dest)
        self.links.update(pairs)

    def _check_native_nodes(self, graph, props):
        """Only public adapters may have arbitrary desktop clients."""
        native = {f"{row[1]}_{self.bridge_pid}" for row in self.endpoints.values()}
        public = {self.names[kind]: path for kind, path in self.adapters.items()}
        seen = {}
        for obj in graph:
            if not obj["type"].endswith(":Node"):
                continue
            node = props[obj["id"]]
            name = node.get("node.name")
            if name in native:
                client = props.get(node.get("client.id"), {})
                if client.get("pipewire.sec.pid") != self.bridge_pid:
                    raise RuntimeError("unexpected desktop bridge owner")
            elif name in public:
                if node.get("object.path") != public[name]:
                    raise RuntimeError("unexpected desktop adapter")
            else:
                continue
            if name in seen or "object.serial" not in node:
                raise RuntimeError("ambiguous desktop endpoint")
            seen[name] = node["object.serial"]
        if seen.keys() != native | public.keys() or (self._serials and seen != self._serials):
            raise RuntimeError("missing or replaced desktop endpoint")
        self._serials = seen
        return native

    def desktop_links(self):
        graph = graph_objects(self.pipewire("pw-dump"))
        # A short-lived unrelated client can vanish during the dump.
        props = {o["id"]: (o.get("info") or {}).get("props") or {} for o in graph}
        native = self._check_native_nodes(graph, props) if self.native is not None else set()

        def endpoint(link, side):
            node = props.get(link.get(side + "-node-id"), {}).get("node.name")
            port = props.get(link.get(side + "-port-id"), {}).get("port.name")
            return f"{node}:{port}"

        seen = set()
        for obj in graph:
            if obj["type"].endswith(":Link") and obj.get("info"):
                pair = endpoint(obj["info"], "output"), endpoint(obj["info"], "input")
                if native and any(port.partition(":")[0] in native for port in pair):
                    if pair not in self.links or pair in seen:
                        raise RuntimeError("unexpected desktop bridge link")
                    seen.add(pair)
                    if obj["info"].get("state") != "active":
                        continue
                yield pair

    def require_links(self, deadline=None):
        if self.native is not None and len(self.links) != 4:
            raise RuntimeError("incomplete desktop stereo pair")
        # A newly created link can still be negotiating. Once published
        # all four must be active in the same graph snapshot.
        while not self.links.issubset(set(self.desktop_links())):
            if deadline is None or time.monotonic() >= deadline:
                raise RuntimeError("lost desktop audio link")
            time.sleep(.05)

    def retire_adapters(self):
        # Keep even paused and native/JACK clients attached to silence until
        # the next session. Never destroy by numeric ID (the server reuses it).
        for kind, path in self.adapters.items():
            graph = graph_objects(self.pipewire("pw-dump"))
            links = [o.get("info") for o in graph if o["type"].endswith(":Link")]
            if not all(links):
                return  # Keep silence if we cannot establish who is connected.
            linked = {link[side + "-node-id"] for link in links for side in ("input", "output")}
            for obj in graph:
                if obj["type"].endswith(":Node") and obj["id"] not in linked:
                    props = (obj.get("info") or {}).get("props") or {}
                    if props.get("object.path") == path and props.get("node.name") == self.names[kind]:
                        self.pipewire("pw-cli", "destroy", path)

    def wait_published(self, deadline):
        while not self.check(starting=True):
            if time.monotonic() >= deadline:
                raise RuntimeError("PipeWire desktop endpoint did not appear")
            time.sleep(.1)

    def __enter__(self):
        if self.folder is None:
            raise ValueError("publication requires a stereo session")
        # A check done before driver load cannot authorize a later graph.
        self.original = self.preflight()
        try:
            if not self.normal:
                self.previous = defaults(self.env)
                for (kind, name), node in self.original.items():
                    if not node["mute"]:
                        # The server may apply the mute before pactl times out.
                        self.changed.append((kind, name))
                        self.pact(f"set-{kind}-mute", node["index"], 1)
                state, current, _ = self._graph()
                self.require_idle(state)
                self.check_fallbacks(current)
            internals = {}
            ports = set()
            if self.native is not None:
                suffix = (self.folder / "ready").read_text()
                if not self.normal or not re.fullmatch(r"[1-9][0-9]+", suffix):
                    raise RuntimeError("invalid desktop bridge")
                self.bridge_pid = int(suffix)
            for kind, name in self.names.items():
                if self.native is not None:
                    internal = self.endpoints[kind][1] + "_" + suffix
                else:
                    internal = name + "_bridge_" + secrets.token_hex(6) if self.normal else None
                    args = tunnel(self.folder, kind, self.endpoints, internal=internal, client=self.client)
                    self.children.append(sp.Popen(args, env=self.env | self.client_env,
                                                  stdin=sp.DEVNULL, stdout=sp.DEVNULL,
                                                  stderr=self.log, start_new_session=True))
                # The legacy Pulse tunnel negotiates one side at a time.
                # Native streams publish these ports before activation.
                deadline = time.monotonic() + 8
                if self.normal:
                    internals[kind] = internal
                    prefix = ":input_" if kind == "sink" else ":output_"
                    ports.update(internal + prefix + side for side in ("FL", "FR"))
                    self.wait_ports(ports, deadline)
                else:
                    self.wait_published(deadline)
            if self.normal:
                # A saved default can attract running streams immediately.
                # Wait for both private feeds before exposing any new ports.
                deadline = time.monotonic() + 8
                for kind, name in self.names.items():
                    self.publish_adapter(kind, name)
                self.wait_published(deadline)
                for kind, name in self.names.items():
                    self.link_adapter(kind, name, internals[kind], deadline)
                if self.native is not None:
                    self.require_links(deadline)
                else:
                    self.check()
            label_stereo_ports(self.env, self.names, published=self.published)
            return self
        except BaseException:
            self.close(starting=True)
            raise

    def activate(self):
        """Only enable data after both routing and initial hardware checks."""
        self.require_links()
        self.native.settimeout(3)
        try:
            self.native.sendall(b"A")
            self._activation_pending = True
            ack = self.native.recv(2)
            self._activation_pending = False
        except OSError as exc:
            raise RuntimeError("lost desktop bridge during activation") from exc
        if ack != b"A":
            raise RuntimeError("desktop bridge did not acknowledge activation")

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
        if self.normal:
            self.stop_feeds()
            if self.native is None:
                self.retire_adapters()
            return
        # Even if the server vanished, signal both clients. Never unload
        # modules by number in a restarted or unrelated desktop daemon.
        active = set()
        clean = clean and not self.detached
        failed_launch = starting and bool(self.children)
        failure = None
        removing = pending = False
        player = relinked = None
        restored = set()

        def handoff(inputs, nodes):
            # Policy can report PA_INVALID_INDEX between removing our sink
            # and relinking its paused player. Follow only one known player.
            nonlocal player, relinked
            stream = inputs[0] if len(inputs) == 1 and inputs[0]["corked"] else {}
            serial = stream.get("properties", {}).get("object.serial")
            token = (stream["index"], serial) if serial and "index" in stream else None
            target = stream.get("sink")
            if not removing:
                if "sink" in self.published and target == self.published["sink"][0]:
                    player = token
                return False
            if player is None:
                return False
            removed = ("sink", self.names["sink"]) not in nodes
            if relinked is None and token == player and removed and target == 4294967295:
                return True
            if pending:
                relinked = next((k for k, old in self.original.items()
                                 if k[0] == "sink" and old["index"] == target), None)
                if relinked is None or time.monotonic() >= deadline:
                    active.add("sink")
                    return False
            if relinked is not None:
                # The source may linger, or another device may be restored
                # first. Verify the same player and route on every snapshot.
                node = nodes.get(relinked)
                if (token != player or not removed or not node or node["index"] != target
                        or identity(node) != identity(self.original[relinked])
                        or (not node["mute"] and relinked not in restored)):
                    active.add("sink")
            elif token != player or target != self.published["sink"][0]:
                player = None
            return False

        def inspect(*, guard=False):
            nonlocal pending
            state, nodes, writes = self._graph(guard=guard)
            if (guard or relinked is not None) and clean and not starting and "sink" not in active:
                pending = handoff(state["sink_inputs"], nodes)
            for kind, key in STREAMS.items():
                if kind == "sink" and pending and guard and clean:
                    continue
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
            self.stop_feeds()
        # Exiting pw-cli closes its socket. Desktop graph removal is
        # asynchronous, so wait for the removal before restoring mutes.
        try:
            removing = True
            deadline = time.monotonic() + 2
            while True:
                current = guarded(deadline)
                if not current.keys() & self.names.items():
                    if not pending or not clean:
                        break
                    if time.monotonic() >= deadline:
                        active.add("sink")
                        break
                elif time.monotonic() >= deadline:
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
                restored.add(key)

    def stop_feeds(self):
        if self.native is not None and self.native.fileno() >= 0:
            with self.native:
                self.native.settimeout(3)
                try:
                    self.native.shutdown(socket.SHUT_WR)
                    # A timed-out activation can leave its reply queued.
                    # That single reply cannot stand in for the final EOF.
                    reply = self.native.recv(2)
                    if self._activation_pending and reply == b"A":
                        reply = self.native.recv(2)
                    if reply:
                        raise RuntimeError("invalid desktop shutdown")
                except (ConnectionResetError, BrokenPipeError):
                    # The backend already exited. The owner still verifies
                    # PCM closure or confirms a physical removal.
                    pass
        for child in self.children:
            child.terminate()
        for child in self.children:
            try:
                child.wait(3)
            except sp.TimeoutExpired:
                child.kill()
                child.wait(2)
                print("Apollo desktop tunnel did not stop on SIGTERM", file=sys.stderr)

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
