# SPDX-License-Identifier: GPL-2.0-only
"""Data and ioctl adapter for the isolated Twin MkII DUO insert lease."""
import errno
import fcntl
import hashlib
from importlib import import_module
import json
from dataclasses import dataclass
from pathlib import Path
import struct
import sys
import threading
import time

import hardware
from legacy_1176 import InputWriteDeclined, NeveControls, Virtual1176, VirtualControls
from legacy_1176_table import load_table
from plugin_driver import PluginDriver
import plugin_license
from vst3_1176 import ControlPort


_REVE_ROWS = {"reve": 6, "reve-rec": 10, "reve-mon": 10}


def _reve_block_status(words):
    """Report only a plausible frame count and whether its reciprocal matched."""
    frames, reciprocal = words[-2:]
    if not 1 <= frames <= 4096:
        return "frames=unknown reciprocal=unknown"
    expected, = struct.unpack("<I", struct.pack("<f", 1.0 / frames))
    return f"frames={frames} reciprocal={'match' if reciprocal == expected else 'mismatch'}"


# Only the three effect modules. The service separately checks the five
# original strip modules, also named in the digest-bound CREATE request.
MODULES = (
    "413e94f4c81dd7a52bb25bb6a3446e1157c26efffdcafe813f8359a863ee12d2",
    "9f6c7d7f5628aae490494c8ca60896dbc8f1eb911418150bc1c2237413f5e6a6",
    "ed3228beb03982495f11d75069bce767a17e710a4e5e9319e09899eb584f22d9",
)
INPUT_CODES = {"1176-rec": 13, "1176-mon": 14, "neve88legacy-rec": 17,
               "neve88legacy-mon": 18, "neve88-rec": 19, "neve88-mon": 20,
               "gray-rec": 65, "gray-mon": 66,
               "maag-rec": 67, "maag-mon": 68,
               "eqp-rec": 69, "eqp-mon": 70,
               "silver-rec": 71, "silver-mon": 72,
               "la2-rec": 73, "la2-mon": 74,
               "la2a-rec": 75, "la2a-mon": 76,
               "1176se-rec": 77, "1176se-mon": 78,
               "reve-rec": 103, "reve-mon": 104,
               "reva-rec": 79, "reva-mon": 80,
               "ae-rec": 81, "ae-mon": 82,
               "helios-rec": 83, "helios-mon": 84,
               "pultecpro-rec": 85, "pultecpro-mon": 86,
               "ua610b-rec": 87, "ua610b-mon": 88,
               "inflator-rec": 89, "inflator-mon": 90,
               "envolution-rec": 91, "envolution-mon": 92,
               "raw-rec": 93, "raw-mon": 94,
               "subsynth-rec": 95, "subsynth-mon": 96,
               "moogxl-rec": 97, "moogxl-mon": 98,
               "moogse-rec": 99, "moogse-mon": 100,
               "moog-rec": 101, "moog-mon": 102,
               "pchannel-rec": 105, "pchannel-mon": 106,
               "pdelay-rec": 107, "pdelay-mon": 108,
               "pdelayl-rec": 109, "pdelayl-mon": 110,
               "preflect-rec": 111, "preflect-mon": 112}
INPUT_STARTUPS = {
    "pchannel-rec": "2d483da7d14b5ef4bd64e5b05f3abdffce2df6bdbcd5b2909d16ca91846569cb",
    "pchannel-mon": "7fc02139da908e0fe222e266753463489ce91b3b586c5e45039969c714c29aae",
    "pdelay-rec": "d868a0d7f9db41ec2af733929ca6e4b0884ec1bf2f26307bf19ac88ad0ce680f",
    "pdelay-mon": "8c70824ea505779639b4349247cd814a33fa73bec1b47036f27d16231eb4a143",
    "pdelayl-rec": "23c675eed8fa56768341ca048b3b65e40717ad36cab8a284cb284dfc2587aefc",
    "pdelayl-mon": "295b090b4bdaf103512517e361b80a36140e08b5277265e9e6043b80c1c63dd3",
    "preflect-rec": "fcf40fa60a5bf14c34547cd0c86d7b2355b8fde489f1fc963772737215d1f39d",
    "preflect-mon": "0cb9c2be86bb2683fd0b3d2d3f57208895ebac7f812a677aecec96fa40d8e138",
    "gray-rec": "7d3e376fb6571025b8677f8a3bf7a1b76f6e5dc00eb63e78ae9c07f7f67628c1",
    "gray-mon": "8676886eae3cc4a2a080f5aa7d9ac163d843ef296ba1689e69e2c7c7e7978d21",
    "maag-rec": "e811ef0a49117f79d1e4ecb2ae4f398af2b3af1b1990868e41f075ec2aa203ab",
    "maag-mon": "4e28b6db3bdc235ea824184e62e0625a3c5a50835f97ee0c62d27ef194113592",
    "eqp-rec": "81c7a6be344c64c57805d2be12e8dc317a2d9ffa94ee46aaf291e65d206bc412",
    "eqp-mon": "736ad8444458c16960876c3159e5c6adb26fdeade718e419087164783eb1af94",
    "silver-rec": "8782e8b3f8523e76363092f009dafa88cbc477345e6d36f34326514fd65bf6bd",
    "silver-mon": "bf23a9c86f9a0bb7a48d8275b5cbb259036a2268fe8b55b169b38ce3da7844b8",
    "la2-rec": "6da7019be3848387b70a386eed8bb74c2abef26e4370db3e95aa74a6f91ff289",
    "la2-mon": "0104f650b62d4ec9ad55b75d8fd125f6b8e0a4c63f8c12a341ff093befbac503",
    "la2a-rec": "da428c3c3700373bb89b388c12d9d0548f02df423d97c7740251286d6ae2236f",
    "la2a-mon": "5e84e48f4a71988104bb6976e9f42e7a605fdf64dd4092f5cd77d68f1c6a5c02",
    "1176se-rec": "0075e5e49782a65198698689075b8f168dba0af0260f202530911658138a155b",
    "1176se-mon": "cdc617c0aaa8ac8891709644e969f52b51c8a41ad56e4bc2e07117fae218795b",
    "reve-rec": "92442ade4357403f77a7ca54ca87e8bc465ddd27822dcd1d9f56361e96e09a2f",
    "reve-mon": "553c973cb75351c70bac50b2a826a4f9c713653f0e963ed9c352f2f6d45479a9",
    "reva-rec": "3b8ce8ee40c42473c6a62fefc2d4f0ab67a26acf36db84e78bf299a85f51925b",
    "reva-mon": "4c533ebbba106a04a018e851ad9492d949d98e9c48ee57b37b60e7bf8b4518fe",
    "ae-rec": "6df054977fe8380f2465452b7e13573f57d870db20ff6a419db5969bbfaac9d3",
    "ae-mon": "35ebac8056fe63cc7439bc6b71e9df151c7fe106ada17e153093d4b908d63c74",
    "helios-rec": "7a3d10ad72e41534019d59187491441958877606e7af67571d56e826273779fd",
    "helios-mon": "665a15e224d8cbe1fcc497d570d92d56be1aee6936331ac4a14ea0dca1d3a3f9",
    "pultecpro-rec": "5dd6da588e536e330b1ccf5956258b13a8adc3198a40ab3acde9cc84c4035949",
    "pultecpro-mon": "b3c66a222312e0e89ee1075bb3823d723b1fbc09d8aad477408b4ed847ea907a",
    "ua610b-rec": "a8d87ef4c91c5c3fb3540ef4972ee57a282e3e6dcd6328a435bd6309cab6b607",
    "ua610b-mon": "000526aef015f6b72a6a655a431872400afd599c5adf7281882bf7dd71ede1b0",
    "neve88legacy-rec": "bd91a4b3abb2e1ca21ab9d7328941db41e634c2d5959fbb0ec433cea2538f776",
    "neve88legacy-mon": "c676a355e32a0ef3a55087d40203a0edd927c27b88c187b68b679ec847a5ac6b",
    "neve88-rec": "a939c1b26f30d04fbce775684b4f68319ac4764b18d6124c928f72ab78fe97a1",
    "neve88-mon": "71f019bd513d66fd62b2681df1b23c037f1cf22e36352ca3558db3907ba2ace6",
    "1176-rec": "58bf1794d9a64bc7e6536c1184008f40fde0fd6427b8a2a63093444b913fcefd",
    "1176-mon": "e26d1483036d9e7c48aacf01717284b3d54686bd952c3f9e02f50de065d7afc5",
    "inflator-rec": "f7f5cca1aea3574480422cf4b357d74b9a2bb03acf8fbae8bf1b96a21c0b23c2",
    "inflator-mon": "73181973cdc830fd4096f3c8bc6385c9756c19889168bfed14f6e30397795274",
    "envolution-rec": "44c67630baa6586d7ca4f68f4c5ce6bc8dd3131570924c49c0cb5717ae1d82e4",
    "envolution-mon": "28bb94b1d0fe2f19bccfeaf3d8d186a5e87cf589d2d4caf5bf988e877cfda327",
    "raw-rec": "68ff4cc8c9869211f99f7637e3cfd2b2df0884c87f906fa479005fbe94a2b381",
    "raw-mon": "30f584c864948b845b0675b9f69d679fa7203815d4ad6be291b22e2c47036749",
    "subsynth-rec": "37963c6fdeb3d62f040941082f56a02ceb11f2caa77a89ae1860f93f2376ca5d",
    "subsynth-mon": "d314135ddca2e37bf1b1089dab6e1a1434f806802b111ca41ca848d871a9cf3e",
    "moogxl-rec": "db176c14494028daf5bfd5a85cb93b565a4eefa46a444519d585d5c4fd92f74d",
    "moogxl-mon": "71a01f6eaccd7f14b1aee19d5625c0d1bedfe90f53cc115bca9fe3e6811f3339",
    "moogse-rec": "86ffb324a59c7a6ec6c727d218ecbe508ad12ef529738177973cb94139e7ae52",
    "moogse-mon": "833c23f1685a7494d7df11c149db1733177446cf1f828b8a049a7e8d4ffc3ea5",
    "moog-rec": "08176502d75487e1a989b7776973d0492d2329310a99564f24cc330371f802a6",
    "moog-mon": "5ed5b527e8cc57de995ed98087dbaeca5b66839b92dc90fa1d25bec5de7b9c46",
}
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
PAIRED_MODULES = {
    **dict.fromkeys(("pchannelst", "pdelayst", "pdelaylst", "preflectst"), "grid_stereo"),
    "bx20st": "bx20_stereo", "eqpst": "eqp_stereo",
    **dict.fromkeys(("grayst", "silverst", "la2st", "la2ast"), "gray_stereo"),
    **dict.fromkeys(("1176sest", "revast", "aest"), "fet_stereo"),
    "lnst": "ln_stereo",
    "inflatorst": "grid_stereo",
    "envolutionst": "grid_stereo",
    "neve88legst": "neve_stereo",
    "neve88st": "neve_stereo",
    "maagst": "grid_stereo",
    "pultecprost": "grid_stereo",
    "heliosst": "grid_stereo",
    "realverbst": "grid_stereo",
    "cs1st": "grid_stereo",
    "rawst": "grid_stereo",
    "subsynthst": "grid_stereo",
    "ua610bst": "grid_stereo",
    "moogst": "grid_stereo",
    "moogsest": "grid_stereo",
    "moogxlst": "grid_stereo",
    "ampegst": "grid_stereo",
}


def paired_profile(key):
    module = import_module(PAIRED_MODULES[key])
    return module if key in ("bx20st", "eqpst") else module.for_key(key)


def input_files(key, data):
    """Only the physical startup and its additional modules belong in this directory."""
    if key not in INPUT_CODES or hashlib.sha256(data).hexdigest() != INPUT_STARTUPS[key]:
        raise ValueError("unsupported physical input startup")
    resources = json.loads(data)[0][1]["resources"][5:]
    if key.startswith("1176-") and tuple(resources) != tuple(MODULES):
        raise ValueError("unexpected physical 1176 modules")
    return {"startup.json": INPUT_STARTUPS[key], **{sha + ".bill": sha for sha in resources}}


def load_bundle(directory, *, key="1176", pair=None):
    """Read the fixed files from the service's already trusted directory."""
    directory = Path(directory)
    if pair is not None and key not in PAIRED_MODULES:
        raise ValueError("unexpected mono pair")
    # Only the BX 20 stereo transcript contains the full cold tank transfer.
    # Retain this buffer so the catalog check and the bundle use the same bytes.
    startup = _regular(directory / "startup.json", limit=6_518_081 if key == "bx20st" else 2_000_000)
    if key in PAIRED_MODULES:
        pins = paired_profile(key).files(pair, startup)
    elif key in INPUT_CODES:
        pins = input_files(key, startup)
    elif key == "1176":
        pins = FILES
    else:
        import desktop_classics
        pins = desktop_classics.files(key, startup)
    if {p.name for p in directory.iterdir()} != set(pins):
        raise ValueError("unexpected insert data directory")
    data = {}
    for name, pin in pins.items():
        data[name] = startup if name == "startup.json" else _regular(directory / name)
        if hashlib.sha256(data[name]).hexdigest() != pin:
            raise ValueError(f"unsupported insert data: {name}")
    if key in INPUT_CODES:
        return Bundle(data["startup.json"], b"", b"",
                      {name[:-5]: raw for name, raw in data.items() if name.endswith(".bill")}, key)
    if key != "1176":
        return Bundle(data["startup.json"], data["controls.bin"], b"",
                      {name[:-5]: raw for name, raw in data.items() if name.endswith(".bill")}, key)
    return Bundle(data["startup.json"], data["legacy1176.bin"], data[SPEC],
                  {digest: data[digest + ".bill"] for digest in MODULES})


def _regular(path, *, limit=2_000_000):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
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

    def __init__(self, fd, bundle, *, streaming=False, lane=0, peers=None, capacity=1, input_bank=None,
                 additional=(), neve_meters=None):
        if (capacity not in (1, 2, 4) or lane not in range(capacity)
                or (capacity > 1) != (peers is not None) or (peers is not None and not streaming)):
            raise ValueError("invalid desktop lane")
        self.capacity = capacity
        self.lane = lane
        self.peers = peers
        self.streaming = streaming
        self.handle = None
        self.quota = False
        self.conflict = False
        self.canceled = False
        self._thread = threading.current_thread()
        self._neve_meters = neve_meters or {}
        self.fd = fd
        self._driver = PluginDriver(fd)
        self.queries = self.inserts = self.edits = self.polls = 0
        self.bound = False
        self.key = bundle.key
        self.paired = self.key in PAIRED_MODULES
        self.physical = self.key in INPUT_CODES
        self._editable = input_bank is not None
        if self._editable and not self.physical:
            raise ValueError("input bank requires a physical insert")
        self.label = f"{'Input' if self.physical else 'Virtual'} {lane + 1}"
        self.code, self.render_id, self.board_id = 0, 2054, 2054
        if self.key == "1176":
            self._calls = json.loads(checked("startup.json", bundle.startup))
            self._spec = json.loads(checked(SPEC, bundle.spec))
            self._table = load_table(bundle.table, FILES["legacy1176.bin"])
        else:
            import desktop_classics
            if self.physical:
                if (capacity != 4 or type(lane) is not int or lane not in (0, 1)
                        or streaming is not True or not callable(peers)):
                    raise ValueError("input insert requires physical input 1 or 2 on four-lane transport")
                input_files(self.key, bundle.startup)
                if bundle.table or bundle.spec:
                    raise ValueError("unexpected physical input bundle")
                self._calls = json.loads(bundle.startup)
                self.code = INPUT_CODES[self.key]
                self._input_bank(bundle, input_bank)
            else:
                if self.paired:
                    if capacity != 4 or lane not in (0, 2):
                        raise ValueError("paired insert requires aligned four-lane transport")
                    catalog, index = paired_profile(self.key), lane // 2
                else:
                    if self.key in desktop_classics.LIVE_ONLY and (capacity != 4 or streaming is not True):
                        raise ValueError("this insert requires live four-lane transport")
                    if self.key == "reve" and lane:
                        raise ValueError("Rev E diagnostic requires Virtual 1")
                    catalog, index = desktop_classics, self.key
                profile = catalog.PROFILES[index]
                self._calls = catalog.startup(index, bundle.startup)
                self._table = catalog.load_table(index, self._calls, bundle.table)
                self.code, self.render_id = profile.code, profile.render_id
                self.board_id = profile.board_id
        if peers is not None:
            recipe = self._calls[0][1]
            route = [24 + lane, 25 + lane] if self.paired else [0 if self.physical else 24, 32]
            if (self.key == "bx20" or recipe["input_pair"] != route
                    or set(recipe["resources"][5:]) != set(bundle.modules)
                    or len(recipe["resources"]) != len(bundle.modules) + 5):
                raise ValueError("unexpected multi-lane recipe")
        self.render_ids = (self.render_id,)
        self.board_ids = (self.board_id,)
        self._banks = ()
        if additional:
            from desktop_chain import compose
            if self.key in _REVE_ROWS or any(b.key in _REVE_ROWS for b, _ in additional):
                raise ValueError("Rev E requires an isolated input")
            if (not self._editable or len(additional) > 3 or
                    any(b.key.rsplit("-", 1)[-1] != self.key.rsplit("-", 1)[-1] or bank is None
                        for b, bank in additional)):
                raise ValueError("invalid input chain")
            members = [self, *(Host(fd, b, streaming=streaming, lane=lane, peers=peers, capacity=capacity,
                                    input_bank=bank) for b, bank in additional)]
            self._calls, placement, self._route = compose([m._calls for m in members],
                                                          record=self.key.endswith("-rec"))
            self._banks = tuple((pos, m._table, getattr(m, "_spec", None))
                                for m, pos in zip(members, placement))
            self.render_ids = tuple(m.render_id for m in members)
            self.board_ids = tuple(m.board_id for m in members)
        if self.code:
            recipe = self._calls[0][1]
            self.uploads = len(recipe["resources"]) - 5
            self.fills = len(recipe["private_rows"])
            # One transaction per extra module plus memspec, staging,
            # START and DESTROY. SERVICE transactions are counted below.
            self.tx = self.uploads + 4
            self.writes = desktop_classics.write_count(recipe["commands"])
        self._phase = "new"

    def _input_bank(self, bundle, bank):
        base, mode = self.key.rsplit("-", 1)
        if bank is None:
            if base != "1176":
                raise ValueError("physical input requires its matching mono bank")
            return
        if bank.key != base or bank.modules != bundle.modules:
            raise ValueError("physical input and control bank differ")
        if base == "1176":
            from legacy_1176_table import load_input_table

            checked("startup.json", bank.startup)
            self._spec = json.loads(checked(SPEC, bank.spec))
            self._table = load_input_table(bank.table, FILES["legacy1176.bin"])
        else:
            import desktop_classics

            profile = desktop_classics.PROFILES[base]
            self.render_id = profile.render_id
            self.board_id = profile.board_id
            source = desktop_classics.startup(base, bank.startup)
            if base in desktop_classics.NEVE88:
                from neve_table import load_input_table
                self._table = load_input_table(bank.table, profile.controls, key=base,
                                               startup=source, physical=self._calls)
            else:
                from desktop_chain import input_table
                self._table = input_table(base, source, self._calls, bank.table)
        self._route = ((0, 7, 2118), (0, 9, self.render_id),
                       (1, 4, 4 if mode == "mon" else 0), (10, 4, 4 if mode == "rec" else 0))
        if (self._calls[-8] != ["start"] or self._calls[-1] != ["read", 0, 7, [2118]]
                or any(["read", r, o, [w]] not in self._calls[-7:] for r, o, w in self._route)):
            raise ValueError("missing physical input route confirmation")

    def _begin(self, *expected):
        if threading.current_thread() is not self._thread or self._phase not in expected:
            raise RuntimeError(f"incorrect {self.label} lease thread or phase")
        # No operation can be repeated after an uncertain result.
        previous, self._phase = self._phase, "failed"
        return previous

    def _caps(self, instances, operations):
        parser = hardware._PLUGIN_CAPS
        data = fcntl.ioctl(self.fd, hardware.UA_IOCTL_GET_PLUGIN_CAPS, bytes(parser.size))
        if parser.unpack(data) != (parser.size, 0x3A, operations, 2, 3, 0, 3, 0, instances):
            raise RuntimeError(f"unexpected {self.label} DSP ownership or transport")

    def _occupancy(self, present, *, staged=None, stopped=False):
        # The owner serializes all calls. A surviving generation can change
        # while this one is bound, so count peers at each transition.
        peers = self.peers() if self.peers is not None else (0, 0)
        count, occupied = peers
        if present:
            count += 1
            occupied += 2 if self.paired else len(self.render_ids)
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

    def pool_request(self, modules):
        """DSP words from the assembled CREATE and the digest-checked extra modules."""
        recipe = self._calls[0][1]
        if set(recipe["resources"][5:]) != modules.keys() or len(recipe["scratch"]) != 3:
            raise ValueError("incomplete placement data")
        allocations = {}
        for pin, data in modules.items():
            # ua_bill_check maps kind 4 to pool 1. Code is packed in
            # 48-bit instructions. The kernel checks the full record.
            if len(data) < 56 or len(data) % 4:
                raise ValueError("invalid module length")
            magic, _, flags, size, words = struct.unpack_from("<5I", data)
            kind = flags & 255
            if (magic != 0x6c6c6942 or size != len(data) - 20 or kind > 4
                    or not 0 < words <= len(data) // 4 - 13):
                raise ValueError("invalid module allocation")
            if not kind:
                words = words * 2 // 3
                if not words or words % 2:
                    raise ValueError("invalid code allocation")
            allocations[pin] = (1 if kind == 4 else kind, words)
        return allocations, recipe["private_rows"], recipe["scratch"]

    def authorize(self):
        """Check a fresh board answer. Allow the owner to inspect idle state before CREATE."""
        self._begin("new")
        version = hardware.HardwareBackend.get_version(self)
        if not version or version.get("features2") != _FEATURES:
            raise RuntimeError(f"unexpected {self.label} host capabilities")
        self._occupancy(False)
        _, epoch, words = hardware.board_query(self.fd)
        if epoch != 2 or len(words) != plugin_license.BOARD_WORDS:
            raise RuntimeError("unexpected board response")
        self.queries = 1
        allowed = all(plugin_license.decide(words, rid)[0] == plugin_license.AUTHORIZED for rid in self.board_ids)
        self._phase = "authorized" if allowed else "unavailable"
        return allowed

    def service_instance(self, instance, **kwargs):
        """One confirmed transaction. A failed operation never becomes a receipt."""
        if self.physical and "writes" in kwargs:
            raise RuntimeError("physical input controls are unavailable")
        return self._service(instance, **kwargs)

    def _service(self, instance, **kwargs):
        if self._editable and "writes" in kwargs:
            try:
                reply = self._driver.service(instance, live_input=True, **kwargs)
            except OSError as error:
                if error.errno == errno.EADDRINUSE:
                    raise InputWriteDeclined from error
                raise
        else:
            reply = self._driver.service(instance, **kwargs)
        if self.key in _REVE_ROWS and kwargs.get("read") == (_REVE_ROWS[self.key], 153, 9):
            if type(reply) is not tuple or len(reply) != 9:
                raise RuntimeError("short Rev E readback")
            if any(type(w) is not int or not 0 <= w <= 0xffffffff for w in reply):
                raise RuntimeError("invalid Rev E readback")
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
        peers = self._occupancy(False)
        (_, recipe), *steps = self._calls
        reve_row = _REVE_ROWS.get(self.key)
        if reve_row is not None:
            from fet_table import REVE_SETUP
            expected, = (w for r, o, w in self._table.observations if (r, o) == (reve_row, 153))
            if (len(expected) != 9 or expected[-2:] != REVE_SETUP or
                    ["read", reve_row, 153, list(expected)] not in steps[:steps.index(["start"])]):
                raise RuntimeError("invalid Rev E staged block")
        # Override only SYNCH, after validating the original pinned transcript.
        if self.lane and not self.paired:
            recipe = dict(recipe, input_pair=(recipe["input_pair"][0] + self.lane, 32))
        # The kernel independently queries the board again during CREATE.
        try:
            instance = self._driver.create(**dict(recipe, resources=list(map(bytes.fromhex, recipe["resources"]))))
        except OSError as error:
            # A physical route conflict before the kernel board query costs
            # only the authorization query. EDQUOT follows a second grant.
            # Both consume this generation and require unchanged occupancy.
            conflict = self.physical and error.errno == errno.EADDRINUSE
            if self.capacity != 4 or not (conflict or error.errno == errno.EDQUOT):
                raise
            after = self._occupancy(False)
            if self.physical and after != peers:
                raise RuntimeError("changed peers after CREATE refusal")
            self.conflict = conflict
            self.quota = not conflict
            self.queries += int(self.quota)
            self._phase = "unavailable"
            return False
        self.queries += 1
        if (instance.dsp, instance.epoch) != (1, 2):
            raise RuntimeError(f"unexpected {self.label} instance identity")
        self._instance = instance
        self.handle = instance.handle
        if self.streaming:
            self._occupancy(True, staged=12)
        started = False
        if self._editable:
            # Keep Direct interlocked until the entire factory bank matches.
            # The pinned final MIC carrier read completes the route checks.
            _, carrier_row, carrier_offset, carrier_words = steps.pop()
        for action, *args in steps:
            if action == "read":
                row, start, words = args
                actual = self.service_instance(instance, read=(row, start, len(words)))
                if actual != tuple(words):
                    # Report only the location, never private coefficients.
                    index = next((i for i, (a, b) in enumerate(zip(actual, words)) if a != b),
                                 min(len(actual), len(words)))
                    phase = "after START" if started else "before START"
                    raise RuntimeError(f"{self.label} startup readback differs {phase} "
                                       f"at row {row} offset {start + index}")
            elif action == "start":
                peers = self._occupancy(True, staged=268)
                try:
                    self._driver.start(instance)
                except OSError as error:
                    if (error.errno != errno.EBUSY or (self.key != "bx20st" and not self.physical)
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
                started = True
            elif action == "write":
                if not started:
                    if self.key not in ("ampeg", "ampegst", "bx20st"):
                        raise RuntimeError("unexpected staged write")
                    # The module accepts only the pinned pages in order.
                    # No START until the staged readbacks confirm the route.
                    self._occupancy(True, staged=12)
                else:
                    self._occupancy(True)
                self.service_instance(instance, writes=args[0])
            else:
                raise RuntimeError("unexpected startup operation")
        if reve_row is not None:
            if not started:
                raise RuntimeError("Rev E missing START")
            self._verify_reve(instance, reve_row, expected)
        if self.physical:
            # No input socket. Verify factory state before admitting an edit.
            if self._editable:
                from legacy_1176 import Input1176

                self._input_controls = []
                banks = self._banks or ((None, self._table, getattr(self, "_spec", None)),)
                for i, (placement, table, spec) in enumerate(banks):
                    service = self._service
                    label = f"{self.label} {self.key}"
                    if placement is not None:
                        from desktop_chain import service_at
                        service = service_at(service, *placement)
                        label = f"{self.label} effect {i + 1} render {self.render_ids[i]}"
                    control = (Input1176(service, instance, table, spec) if spec is not None
                               else self._classic_controls(service, instance, table, self.render_ids[i]))
                    control.verify(deadline=time.monotonic() + 1, label=label)
                    self._input_controls.append(control)
                self._controls = self._input_controls[0]
                if self._service(instance, read=(carrier_row, carrier_offset, 1)) != tuple(carrier_words):
                    raise RuntimeError(f"{self.label} final MIC carrier differs")
            self._occupancy(True)
            self.bound = True
            self._phase = "bound"
            return True
        if self.code:
            self._controls = self._classic_controls(self.service_instance, instance, self._table, self.render_id)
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

    def _verify_reve(self, instance, row, expected):
        from fet_table import REVE_SETUP, REVE_SYNCH
        # Both routes use the pinned 48 kHz four-lane synchronous transport.
        # Only the two block words may transition at START. All later reads
        # must match the selected pair, even immediately after each edit.
        reads = []
        for _ in range(2):
            self._occupancy(True)
            reads.append(self.service_instance(instance, read=(row, 153, 9)))
        first, second = reads
        status = _reve_block_status(first)
        if first != second or first[:7] != expected[:7] or first[-2:] not in (REVE_SETUP, REVE_SYNCH):
            if first[-2:] != second[-2:]:
                status += f", second {_reve_block_status(second)}"
            changed = [153 + i for i in range(9) if first[i] != expected[i] or second[i] != expected[i]]
            moving = [153 + i for i in range(9) if first[i] != second[i]]
            raise RuntimeError(f"Rev E handle {instance.handle} row {row} {status} after START differs at {changed}, "
                               f"changed between reads at {moving}")
        self._table.bind_reve(first[-2:])
        print(f"Rev E {self.label} after START {status}", file=sys.stderr)

    def input_set(self, ordinal, value, *, effect=0):
        """One UI slot and raw host position. Never retry an uncertain input edit."""
        if (not self._editable or not self.bound or type(effect) is not int
                or not 0 <= effect < len(self.render_ids)):
            raise RuntimeError("unbound physical input controls")
        control = self._input_controls[effect]
        if type(ordinal) is not int or not 0 <= ordinal < len(control.values):
            raise ValueError("unknown physical control slot")
        target = list(control.values)
        target[ordinal] = value
        table = self._banks[effect][1] if self._banks else self._table
        target = table.quantize(tuple(target))
        self._begin("bound")
        self.bound = False
        deadline = time.monotonic() + 0.85
        edited, complete = control.service(target, deadline=deadline)
        if edited is None and not complete:
            # Only the pre-checks were sent. The owner charges their cost
            # and declines this request without retrying it.
            self.bound = True
            self._phase = "bound"
            return None
        if not complete or control.values != target or edited not in (None, ordinal):
            raise RuntimeError("unexpected physical edit receipt")
        if edited is not None:
            # The kernel holds Direct off until all routing words have
            # been observed again. Do not publish a partial receipt.
            for row, offset, expected in self._route:
                if time.monotonic() >= deadline:
                    raise TimeoutError("stale physical route confirmation")
                if self._service(self._instance, read=(row, offset, 1)) != (expected,):
                    raise RuntimeError(f"{self.label} route changed after edit")
            self.edits += 1
        self.bound = True
        self._phase = "bound"
        return control.values[ordinal]

    def _classic_controls(self, service, instance, table, render_id):
        if render_id in self._neve_meters:
            return NeveControls(service, instance, table, render_id, self._neve_meters[render_id],
                                physical=self.physical)
        return VirtualControls(service, instance, table)

    def input_meter(self, *, effect=0):
        """Read a calibrated Legacy needle or a title-specific panel packet."""
        if (not self._editable or not self.bound or type(effect) is not int
                or not 0 <= effect < len(self.render_ids)
                or self.render_ids[effect] not in (2054, *self._neve_meters)):
            raise RuntimeError("no bound physical insert meter")
        self._begin("bound")
        self.bound = False
        _, travel = self._input_controls[effect].meter(deadline=time.monotonic() + 0.85)
        if travel is not None and not 0 <= travel <= 1:
            raise RuntimeError("invalid physical insert meter")
        self.polls += 1
        self.bound = True
        self._phase = "bound"
        return None if travel is None else round(travel * 65536)

    def live(self, control_socket):
        """Bind once to the running duplex transport before advertising the worker."""
        self._begin("started")
        port = ControlPort(control_socket, self._controls, code=self.code)
        self._occupancy(True, staged=None if self.streaming else 8)
        self._controls.verify(deadline=time.monotonic() + 1, label=f"{self.label} {self.key}")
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
        """Retire the lane. False means a live input remains bound after a confirmed conflict."""
        phase = self._begin("started", "live", "bound")
        if (running and not self.streaming) or ((phase == "live" or self.streaming) and not transported):
            raise RuntimeError("lost desktop transport generation")
        peers = self._occupancy(True, stopped=transported and not running)
        if self.physical and running:
            try:
                self._driver.destroy(self._instance, live_input=True)
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
                if self._occupancy(True) != peers:
                    raise RuntimeError("changed peers after DESTROY refusal")
                self._phase = phase
                return False
        else:
            self._driver.destroy(self._instance)
        self._occupancy(False, stopped=not running and bool(transported or self.code))
        self.inserts = 1
        self._phase = "destroyed"

    def invalidate(self):
        self._phase = "closed"
        self._driver.invalidate()
