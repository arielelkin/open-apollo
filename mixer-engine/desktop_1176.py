# SPDX-License-Identifier: GPL-2.0-only
"""Data and ioctl adapter for the isolated Twin MkII DUO insert lease."""
import errno
import fcntl
import hashlib
from importlib import import_module
import json
from dataclasses import dataclass
from pathlib import Path
import threading
import time

import hardware
from legacy_1176 import Virtual1176, VirtualControls
from legacy_1176_table import load_table
from plugin_driver import PluginDriver
import plugin_license
from vst3_1176 import ControlPort


# Only the three effect modules. The service separately checks the five
# original strip modules, also named in the digest-bound CREATE request.
MODULES = (
    "413e94f4c81dd7a52bb25bb6a3446e1157c26efffdcafe813f8359a863ee12d2",
    "9f6c7d7f5628aae490494c8ca60896dbc8f1eb911418150bc1c2237413f5e6a6",
    "ed3228beb03982495f11d75069bce767a17e710a4e5e9319e09899eb584f22d9",
)
SPEC = "PluginSpec_ua_1176ln_legacy.json"
FILES = {
    "startup.json": "7e3e8a56e550a246aa677bfb392bb68bf33bbf2a67a064f21080932d1092648a",
    "legacy1176.bin": "ed485d5759c62967822f0fd0791d1f80a32ab4d5a40faa7c38b4ba0131f5583e",
    SPEC: "a9c305662208111daf06326323f9722b13896b5a8b0465bfc923dd2977132871",
    **{digest + ".bill": digest for digest in MODULES},
}


def checked(name, data):
    if hashlib.sha256(data).hexdigest() != FILES[name]:
        raise ValueError(f"unsupported 1176LN Legacy data: {name}")
    return data


@dataclass(frozen=True)
class Bundle:
    startup: bytes
    table: bytes
    spec: bytes
    modules: dict
    key: str = "1176"


# Import only the paired adapters explicitly installed with the service.
PAIRED_MODULES = {"bx20st": "bx20_stereo", "eqpst": "eqp_stereo"}


def paired_profile(key):
    return import_module(PAIRED_MODULES[key])


def load_bundle(directory, *, key="1176", pair=None):
    """Read the fixed files from the service's already trusted directory."""
    directory = Path(directory)
    if key in PAIRED_MODULES:
        pins = paired_profile(key).files(pair, _regular(directory / "startup.json"))
    elif pair is not None:
        raise ValueError("unexpected mono pair")
    elif key == "1176":
        pins = FILES
    else:
        import desktop_classics
        pins = desktop_classics.files(key, _regular(directory / "startup.json"))
    if {p.name for p in directory.iterdir()} != set(pins):
        raise ValueError("unexpected insert data directory")
    data = {}
    for name, pin in pins.items():
        data[name] = _regular(directory / name)
        if hashlib.sha256(data[name]).hexdigest() != pin:
            raise ValueError(f"unsupported insert data: {name}")
    if key != "1176":
        return Bundle(data["startup.json"], data["controls.bin"], b"",
                      {name[:-5]: raw for name, raw in data.items() if name.endswith(".bill")}, key)
    return Bundle(data["startup.json"], data["legacy1176.bin"], data[SPEC],
                  {digest: data[digest + ".bill"] for digest in MODULES})


def _regular(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError("expected a regular insert file")
    return path.read_bytes()


_FEATURES = (hardware.UA_FEAT2_PLUGIN_HOST | hardware.UA_FEAT2_PLUGIN_CHAIN |
             hardware.UA_FEAT2_PLUGIN_START_STAGED | hardware.UA_FEAT2_PLUGIN_VIRTUAL_INPUTS)


class Host:
    """One borrowed raw descriptor, one lease thread, one effect generation.

    The caller controls module staging, physical isolation, stream lifetime
    and device health checks. False from authorize/start means a clean
    refusal. Exceptions end the session. Invalidate before closing the fd.
    """

    def __init__(self, fd, bundle, *, streaming=False, lane=0, peers=None, capacity=1):
        if (capacity not in (1, 2, 4) or lane not in range(capacity)
                or (capacity > 1) != (peers is not None) or (peers is not None and not streaming)):
            raise ValueError("invalid desktop lane")
        self.capacity = capacity
        self.lane = lane
        self.peers = peers
        self.streaming = streaming
        self.handle = None
        self.quota = False
        self.canceled = False
        self._thread = threading.current_thread()
        self.fd = fd
        self._driver = PluginDriver(fd)
        self.queries = self.inserts = self.edits = self.polls = 0
        self.bound = False
        self.key = bundle.key
        self.paired = self.key in PAIRED_MODULES
        self.code, self.render_id = 0, 2054
        if self.key == "1176":
            self._calls = json.loads(checked("startup.json", bundle.startup))
            self._spec = json.loads(checked(SPEC, bundle.spec))
            self._table = load_table(bundle.table, FILES["legacy1176.bin"])
        else:
            import desktop_classics
            if self.paired:
                if capacity != 4 or lane not in (0, 2):
                    raise ValueError("paired insert requires aligned four-lane transport")
                catalog, index = paired_profile(self.key), lane // 2
            else:
                catalog, index = desktop_classics, self.key
            profile = catalog.PROFILES[index]
            self._calls = catalog.startup(index, bundle.startup)
            self._table = catalog.load_table(index, self._calls, bundle.table)
            self.code, self.render_id = profile.code, profile.render_id
            recipe = self._calls[0][1]
            self.uploads = len(recipe["resources"]) - 5
            self.fills = len(recipe["private_rows"])
            # One transaction per extra module plus memspec, staging,
            # START and DESTROY. SERVICE transactions are counted below.
            self.tx = self.uploads + 4
            self.writes = desktop_classics.write_count(recipe["commands"])
        if peers is not None:
            recipe = self._calls[0][1]
            route = [24 + lane, 25 + lane] if self.paired else [24, 32]
            if (self.key == "bx20" or recipe["input_pair"] != route
                    or set(recipe["resources"][5:]) != set(bundle.modules)
                    or len(recipe["resources"]) != len(bundle.modules) + 5):
                raise ValueError("unexpected multi-lane recipe")
        self._phase = "new"

    def _begin(self, *expected):
        if threading.current_thread() is not self._thread or self._phase not in expected:
            raise RuntimeError(f"incorrect Virtual {self.lane + 1} lease thread or phase")
        # No operation can be repeated after an uncertain result.
        previous, self._phase = self._phase, "failed"
        return previous

    def _caps(self, instances, operations):
        parser = hardware._PLUGIN_CAPS
        data = fcntl.ioctl(self.fd, hardware.UA_IOCTL_GET_PLUGIN_CAPS, bytes(parser.size))
        if parser.unpack(data) != (parser.size, 0x3A, operations, 2, 3, 0, 3, 0, instances):
            raise RuntimeError(f"unexpected Virtual {self.lane + 1} DSP ownership or transport")

    def _occupancy(self, present, *, staged=None, stopped=False):
        # The owner serializes all calls. A surviving generation can change
        # while this one is bound, so count peers at each transition.
        peers = self.peers() if self.peers is not None else (0, 0)
        count, occupied = peers
        if present:
            count += 1
            occupied += 2 if self.paired else 1
        if staged is not None:
            operations = staged
        elif stopped:
            operations = 4 if count else 0
        elif not count:
            operations = 3
        else:
            operations = 15 if occupied < self.capacity else 12
        self._caps(count, operations)
        return peers

    def authorize(self):
        """Check a fresh board answer. Allow the owner to inspect idle state before CREATE."""
        self._begin("new")
        version = hardware.HardwareBackend.get_version(self)
        if not version or version.get("features2") != _FEATURES:
            raise RuntimeError(f"unexpected Virtual {self.lane + 1} host capabilities")
        self._occupancy(False)
        _, epoch, words = hardware.board_query(self.fd)
        if epoch != 2 or len(words) != plugin_license.BOARD_WORDS:
            raise RuntimeError("unexpected board response")
        self.queries = 1
        allowed = plugin_license.decide(words, self.render_id)[0] == plugin_license.AUTHORIZED
        self._phase = "authorized" if allowed else "unavailable"
        return allowed

    def service_instance(self, instance, **kwargs):
        """One confirmed transaction. A failed operation never becomes a receipt."""
        reply = self._driver.service(instance, **kwargs)
        if self.code:
            self.tx += 1
            if "writes" in kwargs:
                from desktop_classics import write_count
                self.writes += write_count(kwargs["writes"])
        return reply

    def start(self):
        """Require a fixed transport state through all staged observations."""
        if self._phase == "new" and not self.authorize():
            return False
        self._begin("authorized")
        self._occupancy(False)
        (_, recipe), *steps = self._calls
        # Override only SYNCH, after validating the original pinned transcript.
        if self.lane and not self.paired:
            recipe = dict(recipe, input_pair=(24 + self.lane, 32))
        # The kernel independently queries the board again during CREATE.
        try:
            instance = self._driver.create(**dict(recipe, resources=list(map(bytes.fromhex, recipe["resources"]))))
        except OSError as error:
            # Only the four-lane driver gives this pre-upload, post-grant
            # rollback receipt. Never reuse this generation's PluginDriver.
            if self.capacity != 4 or error.errno != errno.EDQUOT:
                raise
            self._occupancy(False)
            self.queries += 1
            self.quota = True
            self._phase = "unavailable"
            return False
        self.queries += 1
        if (instance.dsp, instance.epoch) != (1, 2):
            raise RuntimeError(f"unexpected Virtual {self.lane + 1} instance identity")
        self._instance = instance
        self.handle = instance.handle
        if self.streaming:
            self._occupancy(True, staged=12)
        phase = "before START"
        for action, *args in steps:
            if action == "read":
                row, start, words = args
                actual = self.service_instance(instance, read=(row, start, len(words)))
                if actual != tuple(words):
                    # Report only the location, never private coefficients.
                    index = next((i for i, (a, b) in enumerate(zip(actual, words)) if a != b),
                                 min(len(actual), len(words)))
                    raise RuntimeError(f"Virtual {self.lane + 1} startup readback differs {phase} "
                                       f"at row {row} offset {start + index}")
            elif action == "start":
                peers = self._occupancy(True, staged=268)
                try:
                    self._driver.start(instance)
                except OSError as error:
                    if (error.errno != errno.EBUSY or self.key != "bx20st"
                            or not self.streaming or self.capacity != 4):
                        raise
                    # START is advertised only for the single confirmed,
                    # unrouted stage. Retire that exact owner-held instance.
                    if self._occupancy(True, staged=268) != peers:
                        raise RuntimeError("changed peers before staged retirement")
                    self._driver.destroy(instance)
                    if self._occupancy(False) != peers:
                        raise RuntimeError("changed peers after staged retirement")
                    self.tx -= 1  # No START. The owner accounts for shared releases.
                    self.inserts = 1
                    self.canceled = True
                    self._phase = "destroyed"
                    return False
                self._occupancy(True)
                phase = "after START"
            elif action == "write":
                self._occupancy(True)
                self.service_instance(instance, writes=args[0])
            else:
                raise RuntimeError("unexpected startup operation")
        if self.code:
            self._controls = VirtualControls(self.service_instance, instance, self._table)
            if self.key in ("bx20", "bx20st"):
                self._controls.calibration(wet=False, deadline=time.monotonic() + 1)
        else:
            # The final LN edit is one complete batch followed by thirteen reads.
            seed = steps[-14][1]
            observations = [(r, s, tuple(w)) for _, r, s, w in steps[-13:]]
            self._controls = Virtual1176(self._driver, instance, self._table, self._spec,
                                         seed=seed, observations=observations)
        self._occupancy(True)
        self._phase = "started"
        return True

    def live(self, control_socket):
        """Bind once to the running duplex transport before advertising the worker."""
        self._begin("started")
        port = ControlPort(control_socket, self._controls, code=self.code)
        self._occupancy(True, staged=None if self.streaming else 8)
        self._controls.verify(deadline=time.monotonic() + 1)
        if self.key in ("bx20", "bx20st"):
            self._controls.calibration(wet=True, deadline=time.monotonic() + 1)
        self._occupancy(True, staged=None if self.streaming else 8)
        self.bound = True
        self._port = port
        self._phase = "live"

    def service(self):
        self._begin("live")
        result = self._port.service()
        _, edited, _, sample = result
        self.edits += int(edited is not None)
        self.polls += int(sample is not None)
        self._phase = "live"
        return result

    def destroy(self, *, transported=True, running=False):
        """Release a silenced live lane or retire after both streams are closed."""
        phase = self._begin("started", "live")
        if (running and not self.streaming) or ((phase == "live" or self.streaming) and not transported):
            raise RuntimeError("lost desktop transport generation")
        self._occupancy(True, stopped=transported and not running)
        self._driver.destroy(self._instance)
        self._occupancy(False, stopped=not running and bool(transported or self.code))
        self.inserts = 1
        self._phase = "destroyed"

    def invalidate(self):
        self._phase = "closed"
        self._driver.invalidate()
