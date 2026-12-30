# SPDX-License-Identifier: GPL-2.0-only
"""Data and ioctl adapter for the isolated Twin MkII DUO Virtual 1 lease."""
import fcntl
import hashlib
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


def load_bundle(directory, *, key="1176"):
    """Read the fixed files from the service's already trusted directory."""
    directory = Path(directory)
    if key == "1176":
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

    def __init__(self, fd, bundle, *, streaming=False):
        self.streaming = streaming
        self.handle = None
        self._thread = threading.current_thread()
        self.fd = fd
        self._driver = PluginDriver(fd)
        self.queries = self.inserts = self.edits = self.polls = 0
        self.bound = False
        self.key = bundle.key
        self.code, self.render_id = 0, 2054
        if self.key == "1176":
            self._calls = json.loads(checked("startup.json", bundle.startup))
            self._spec = json.loads(checked(SPEC, bundle.spec))
            self._table = load_table(bundle.table, FILES["legacy1176.bin"])
        else:
            import desktop_classics
            profile = desktop_classics.PROFILES[self.key]
            self.code, self.render_id = profile.code, profile.render_id
            self._calls = desktop_classics.startup(self.key, bundle.startup)
            self._table = desktop_classics.load_table(self.key, self._calls, bundle.table)
            recipe = self._calls[0][1]
            self.uploads = len(recipe["resources"]) - 5
            self.fills = len(recipe["private_rows"])
            # One transaction per extra module plus memspec, staging,
            # START and DESTROY. SERVICE transactions are counted below.
            self.tx = self.uploads + 4
            self.writes = desktop_classics.write_count(recipe["commands"])
        self._phase = "new"

    def _begin(self, *expected):
        if threading.current_thread() is not self._thread or self._phase not in expected:
            raise RuntimeError("incorrect Virtual 1 lease thread or phase")
        # No operation can be repeated after an uncertain result.
        previous, self._phase = self._phase, "failed"
        return previous

    def _caps(self, instances, operations):
        parser = hardware._PLUGIN_CAPS
        data = fcntl.ioctl(self.fd, hardware.UA_IOCTL_GET_PLUGIN_CAPS, bytes(parser.size))
        if parser.unpack(data) != (parser.size, 0x3A, operations, 2, 3, 0, 3, 0, instances):
            raise RuntimeError("unexpected Virtual 1 DSP ownership or transport")

    def authorize(self):
        """Check a fresh board answer. Allow the owner to inspect idle state before CREATE."""
        self._begin("new")
        version = hardware.HardwareBackend.get_version(self)
        if not version or version.get("features2") != _FEATURES:
            raise RuntimeError("unexpected Virtual 1 host capabilities")
        self._caps(0, 3)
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
        self._caps(0, 3)
        (_, recipe), *steps = self._calls
        # The kernel independently queries the board again during CREATE.
        instance = self._driver.create(**dict(recipe, resources=list(map(bytes.fromhex, recipe["resources"]))))
        self.queries += 1
        if (instance.dsp, instance.epoch) != (1, 2):
            raise RuntimeError("unexpected Virtual 1 instance identity")
        self._instance = instance
        self.handle = instance.handle
        if self.streaming:
            self._caps(1, 12)
        phase = "before START"
        for action, *args in steps:
            if action == "read":
                row, start, words = args
                actual = self.service_instance(instance, read=(row, start, len(words)))
                if actual != tuple(words):
                    # Report only the location, never private coefficients.
                    index = next((i for i, (a, b) in enumerate(zip(actual, words)) if a != b),
                                 min(len(actual), len(words)))
                    raise RuntimeError(f"Virtual 1 startup readback differs {phase} "
                                       f"at row {row} offset {start + index}")
            elif action == "start":
                self._caps(1, 268)
                self._driver.start(instance)
                self._caps(1, 12)
                phase = "after START"
            elif action == "write":
                self._caps(1, 12)
                self.service_instance(instance, writes=args[0])
            else:
                raise RuntimeError("unexpected startup operation")
        if self.code:
            self._controls = VirtualControls(self.service_instance, instance, self._table)
            if self.key == "bx20":
                self._controls.calibration(wet=False, deadline=time.monotonic() + 1)
        else:
            # The final LN edit is one complete batch followed by thirteen reads.
            seed = steps[-14][1]
            observations = [(r, s, tuple(w)) for _, r, s, w in steps[-13:]]
            self._controls = Virtual1176(self._driver, instance, self._table, self._spec,
                                         seed=seed, observations=observations)
        self._caps(1, 12)
        self._phase = "started"
        return True

    def live(self, control_socket):
        """Bind once to the running duplex transport before advertising the worker."""
        self._begin("started")
        port = ControlPort(control_socket, self._controls, code=self.code)
        self._caps(1, 12 if self.streaming else 8)
        self._controls.verify(deadline=time.monotonic() + 1)
        if self.key == "bx20":
            self._controls.calibration(wet=True, deadline=time.monotonic() + 1)
        self._caps(1, 12 if self.streaming else 8)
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
        self._caps(1, 4 if transported and not running else 12)
        self._driver.destroy(self._instance)
        self._caps(0, 3 if running or not (transported or self.code) else 0)
        self.inserts = 1
        self._phase = "destroyed"

    def invalidate(self):
        self._phase = "closed"
        self._driver.invalidate()
