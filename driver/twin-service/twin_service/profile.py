# SPDX-License-Identifier: GPL-2.0-only
"""The desktop DUO recipe. No host inspection or device selection at import time."""

from pathlib import Path
import re
from types import MappingProxyType
from typing import NamedTuple

ROOT = Path("/usr/lib/open-apollo/twin-service")
SOCKET = Path("/run/open-apollo-twin.sock")
LOCK = Path("/run/open-apollo-twin.lock")
HOLD = Path("/run/open-apollo-twin.active")
RULE = Path("/run/udev/rules.d/72-open-apollo-twin-isolate.rules")
PCI = Path("/sys/bus/pci/devices")
MOD = Path("/sys/module/ua_apollo")
DRIVER = Path("/sys/bus/pci/drivers/ua_apollo")
FW = Path("/lib/firmware/ua_apollo")
MODULE = ROOT / "ua_apollo.ko"
RATE = 48000
# The broker forwards inputCheck (8) to the owner before it replaces a strip.
# A version 2 owner treats that as a bad Virtual-lane operation.
PROTOCOL = "3"
GREETING = f"ready {PROTOCOL}\n".encode("ascii")
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")


class PairedProfile(NamedTuple):
    code: int
    render_id: int
    adapter: str
    modules: int
    table: str | None = None


# Only these pinned classes use the Precision Mix Rack registry family.
# The separate numbers below identify the class and the DSP directory.
PRECISION = MappingProxyType({
    "pchannel": (129, 2062), "pdelay": (130, 2063), "pdelayl": (131, 2063), "preflect": (132, 2061),
    "pchannelst": (133, 2062), "pdelayst": (134, 2063), "pdelaylst": (135, 2063), "preflectst": (136, 2061),
})


# Paired inserts are live-only and never enter the fixed mono catalog.
PAIRED = MappingProxyType({
    "bx20st": PairedProfile(11, 2181, "bx20_stereo.py", 7),
    "eqpst": PairedProfile(12, 2067, "eqp_stereo.py", 7),
    "grayst": PairedProfile(42, 2130, "gray_stereo.py", 10),
    "silverst": PairedProfile(43, 2130, "gray_stereo.py", 10),
    "la2st": PairedProfile(44, 2130, "gray_stereo.py", 10),
    "la2ast": PairedProfile(45, 2075, "gray_stereo.py", 3),
    "1176sest": PairedProfile(46, 2070, "fet_stereo.py", 7),
    "revast": PairedProfile(47, 2120, "fet_stereo.py", 11),
    "aest": PairedProfile(48, 2120, "fet_stereo.py", 11),
    "lnst": PairedProfile(49, 2054, "ln_stereo.py", 3),
    "inflatorst": PairedProfile(50, 2121, "grid_stereo.py", 1, "grid_table.py"),
    "envolutionst": PairedProfile(51, 2204, "grid_stereo.py", 1, "grid_table.py"),
    "neve88legst": PairedProfile(52, 2080, "neve_stereo.py", 8, "neve_table.py"),
    "neve88st": PairedProfile(53, 2190, "neve_stereo.py", 14, "neve_table.py"),
    "maagst": PairedProfile(54, 2153, "grid_stereo.py", 1, "grid_table.py"),
    "pultecprost": PairedProfile(55, 2076, "grid_stereo.py", 7, "grid_table.py"),
    "heliosst": PairedProfile(56, 2077, "grid_stereo.py", 7, "grid_table.py"),
    "realverbst": PairedProfile(57, 2066, "grid_stereo.py", 10, "grid_table.py"),
    "cs1st": PairedProfile(58, 2064, "grid_stereo.py", 15, "grid_table.py"),
    "rawst": PairedProfile(59, 2169, "grid_stereo.py", 2, "grid_table.py"),
    "subsynthst": PairedProfile(60, 2226, "grid_stereo.py", 1, "grid_table.py"),
    "ua610bst": PairedProfile(61, 2122, "grid_stereo.py", 10, "grid_table.py"),
    "moogst": PairedProfile(62, 2091, "grid_stereo.py", 11, "grid_table.py"),
    "moogsest": PairedProfile(63, 2091, "grid_stereo.py", 7, "grid_table.py"),
    "moogxlst": PairedProfile(64, 2222, "grid_stereo.py", 10, "grid_table.py"),
    **{key: PairedProfile(code, rid, "grid_stereo.py", 10 if rid == 2062 else 7, "grid_table.py")
       for key, (code, rid) in PRECISION.items() if key.endswith("st")},
    "ampegst": PairedProfile(128, 2248, "grid_stereo.py", 1, "grid_table.py"),
})
PAIRED_CODES = MappingProxyType({profile.code: key for key, profile in PAIRED.items()})

# These are standard mono Virtual inserts, available only with the
# four-lane driver. Neither title programs the hardware preamp.
NEVE88 = frozenset(("neve88legacy", "neve88"))
# Local calibration only. Both layouts of each title share the same face.
NEVE_METER_SPECS = {
    2080: (("neve88legacy", "neve88legst"), "PluginSpec_neve_88rs_legacy.json",
           "1deb32e820327263d698f3df45a82ff9543557b43791db95afcbc174d3e993c7"),
    2190: (("neve88", "neve88st"), "PluginSpec_neve_88rs.json",
           "11f01d0452f13023524a380392d7d003f939ed1d5cc2b4548abaebd83578ee5d"),
}


# Physical strip profiles are available only in the live Console session.
INPUT_FX = MappingProxyType({
    "1176-rec": 13, "1176-mon": 14,
    "neve88legacy-rec": 17, "neve88legacy-mon": 18,
    "neve88-rec": 19, "neve88-mon": 20,
    "gray-rec": 65, "gray-mon": 66,
    "maag-rec": 67, "maag-mon": 68,
    "eqp-rec": 69, "eqp-mon": 70,
    "silver-rec": 71, "silver-mon": 72,
    "la2-rec": 73, "la2-mon": 74,
    "la2a-rec": 75, "la2a-mon": 76,
    "1176se-rec": 77, "1176se-mon": 78,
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
    "reve-rec": 103, "reve-mon": 104,
    "pchannel-rec": 105, "pchannel-mon": 106,
    "pdelay-rec": 107, "pdelay-mon": 108,
    "pdelayl-rec": 109, "pdelayl-mon": 110,
    "preflect-rec": 111, "preflect-mon": 112,
})
INPUT_FX_CODES = MappingProxyType({code: key for key, code in INPUT_FX.items()})
PRECISION_INPUT = frozenset(code for key, code in INPUT_FX.items() if key.split("-")[0] in PRECISION)
PRECISION_DAW = frozenset(code for code, _ in PRECISION.values())
PHYSICAL_CLASSICS = frozenset(key.split("-")[0] for key, code in INPUT_FX.items() if code >= 65)
# Effect words in CREATE and samples of printed latency.
_INPUT_LIMITS = {
    "1176": (217, 0), "neve88legacy": (253, 0), "neve88": (639, 55),
    "gray": (448, 56), "maag": (523, 0), "eqp": (114, 31), "silver": (448, 56),
    "la2": (448, 56), "la2a": (258, 0), "1176se": (114, 0), "reva": (448, 55),
    "ae": (448, 55), "helios": (136, 31), "pultecpro": (168, 31), "ua610b": (546, 55),
    "inflator": (104, 0), "envolution": (158, 22), "raw": (194, 44), "subsynth": (887, 0),
    "moogxl": (483, 55), "moogse": (164, 0), "moog": (236, 55),
    "reve": (450, 55),
    "pchannel": (189, 0), "pdelay": (111, 0), "pdelayl": (111, 0), "preflect": (422, 0),
}


# Physical and DAW operations have separate namespaces. The original
# single-title packets remain byte-identical. Additional positions refer
# to the ordered active effects, skipping empty or bypassed slots.
def valid_chain(codes):
    if not 1 <= len(codes) <= 4 or any(type(c) is not int or c not in INPUT_FX_CODES for c in codes):
        return False
    keys = [INPUT_FX_CODES[c].split("-") for c in codes]
    if len(keys) > 1 and any(key == "reve" or key in PRECISION for key, _ in keys):
        return False
    if len({mode for _, mode in keys}) != 1:
        return False
    # One Mic initializer (79 words for REC, 83 for MON), an extra
    # directory ID per additional title and the intact effect blocks.
    record = keys[0][1] == "rec"
    words = (79 if record else 83) + len(keys) - 1
    latency = 0
    for key, _ in keys:
        size, delay = _INPUT_LIMITS[key]
        words += size
        latency += delay
    return words <= 1016 and (not record or latency <= 200)


def pack_input(index, codes):
    if type(index) is not int or index not in (0, 1) or not valid_chain(codes):
        raise ValueError("invalid input chain")
    if len(codes) == 1:
        return index << 16 | codes[0]
    return 1 << 31 | index << 28 | sum(c << (7 * i) for i, c in enumerate(codes))


def unpack_input(value):
    if value & (1 << 31):
        index = (value >> 28) & 1
        codes = tuple(c for i in range(4) if (c := (value >> (7 * i)) & 127))
    else:
        index, code = divmod(value, 1 << 16)
        codes = (code,)
    if pack_input(index, codes) != value:
        raise ValueError("noncanonical input chain")
    return index, codes


def pack_control(index, code, ordinal, knob, raw):
    if (type(index) is not int or index not in (0, 1) or type(code) is not int or code not in INPUT_FX_CODES
            or type(ordinal) is not int or not 0 <= ordinal < 4 or type(knob) is not int or not 0 <= knob < 64
            or type(raw) is not int or not 0 <= raw <= 32768):
        raise ValueError("invalid input control")
    return (knob >> 3) << 29 | ordinal << 27 | code << 20 | index << 19 | (knob & 7) << 16 | raw


def unpack_control(value):
    return ((value >> 19) & 1, (value >> 20) & 127, (value >> 27) & 3,
            (value >> 29) << 3 | (value >> 16) & 7, value & 0xffff)


def input_profiles(titles):
    """Offer both recording modes for each installed bank."""
    return tuple(key for key in INPUT_FX if key.split("-")[0] in titles)


def need(ok, why):
    if not ok:
        raise RuntimeError(why)


def arrival(properties):
    """Monotonic udev initialization time on this boot. None if ambiguous."""
    stamps = re.findall(r"^USEC_INITIALIZED=([1-9][0-9]*)$", properties, re.M)
    return int(stamps[0]) if len(stamps) == 1 else None


def absent(*paths):
    # Require readable parent directories. A broken symlink still counts as present.
    return all(p not in p.parent.iterdir() for p in paths)


def check_bdf(bdf):
    need(BDF.fullmatch(bdf), "invalid PCI slot")


def property_value(event, name):
    prefix = name + "="
    values = [row[len(prefix):] for row in event.splitlines() if row.startswith(prefix)]
    need(len(values) == 1, "missing or ambiguous " + name)
    return values[0]


def check_endpoint(path, event):
    check_bdf(path.name)
    need(
        property_value(event, "PCI_ID") == "1A00:0002"
        and property_value(event, "PCI_SUBSYS_ID") == "1A00:000D"
        and property_value(event, "PCI_SLOT_NAME") == path.name,
        "unexpected PCI endpoint",
    )


def discover():
    """Reject ambiguous setups, including another UA model in a different slot."""
    selected = None
    for path in PCI.iterdir():
        event = (path / "uevent").read_text()
        pci_id = property_value(event, "PCI_ID")
        need(re.fullmatch("[0-9A-F]{4}:[0-9A-F]{4}", pci_id), "invalid PCI identity")
        if pci_id.startswith("1A00:"):
            need(selected is None, "multiple UA PCI devices")
            check_endpoint(path, event)
            selected = path
    need(selected is not None, "no Twin MkII DUO detected")
    return selected


def isolation_rules(bdf):
    check_bdf(bdf)
    return (
        f'SUBSYSTEM=="sound", KERNELS=="{bdf}", ENV{{ACP_IGNORE}}="1", '
        'ENV{PULSE_IGNORE}="1", TAG-="uaccess", MODE:="0600", OWNER:="root"\n'
        f'KERNEL=="ua_apollo[0-9]*", KERNELS=="{bdf}", TAG-="uaccess", '
        'MODE:="0600", OWNER:="root"\n'
    ).encode()


# The gate takes five digests in this order, independent of the order in
# oa-assets/data/firmware-pins.json. The offline test verifies every pin.
PINS = MappingProxyType(
    {
        "0eb": "2b879e0824970650f4ae0de110bb4bdb22897d0833d85156dd36f51986c15ea7",
        "0da": "37cd9c2df53ec742d61353437ad7f7212633e27801f1cf1f57e3818cbe47dd06",
        "0a5": "1fe90428f88b7f8c0a35b01ea0cfca3937d4b365b7c6ef427d24cfee65ee6c81",
        "0c2": "ad0946b371df47c9a7d459c7b5b288d58aad9690b6a9a39a6c5895ac36720a2f",
        "12b": "ff60952444ae492aa1a8b85dae686ad8445b9971260174202ad1ce13c73ba02d",
    }
)

FIXED = MappingProxyType(
    {
        "dsp_status_check": 2,
        "dma_per_dsp": "Y",
        "dma64_audio": "N",
        "kext_connect": "Y",
        "io_map": 1,
        "no_plugins": "Y",
        "input_strips": "Y",
        "input_strips_dsp": 1,
        "input_strips_mask": 3,
        "input_strips_inputs": 0,
        "input_strips_virtual": 0,
        "input_strips_route": 131071,
        "input_strips_form": 1,
        "input_strips_params": 1,
        "input_strips_steps": 0,
        "input_strips_phantom": "N",
        "plugin_host": "N",
        "mixer_fw_stage": "N",
        "pcie_tuning": "N",
        "full_shutdown": "N",
        "warm_dma_reset": "N",
        "warm_only": "N",
        "dsp_ready_wait": 1,
        "rate_ack_real": "Y",
        "mkii_duplex": "Y",
        "mkii_capture_once": "N",
        "capture_slot_trace": "N",
        "post_start_clock": "Y",
        "rate_change": 0,
        "ax_control_ext": "N",
        "period_irq": "N",
        "mkii_panel_test": "N",
        "mkii_monitor_test": "N",
        "mkii_controls": 3,
        "mkii_mic_controls": "N",
        "mkii_source_switch": "N",
        "mixer_mailbox": "Y",
        "pcm_live_start": "Y",
    }
)


INSERT = MappingProxyType({
    "mkii_desktop_insert": "Y",
    "mkii_insert_virtual": "Y",
    "mkii_insert_record": "Y",  # Wet Virtual 1 return only. Both physical inputs stay dry.
    "mkii_insert_render_id": 2054,
    "plugin_host": "Y",
    "input_strips_virtual": 1,
})


def parameters(bdf, *, mic_gain=None, preamp_edits=None, preamp_relays=False, insert=False):
    check_bdf(bdf)
    params = {**FIXED, "mkii_test_bdf": bdf}
    if mic_gain is not None:
        params["mkii_mic_gain"] = "Y" if mic_gain else "N"
    if preamp_edits is not None:
        params["mkii_preamp_edits"] = "Y" if preamp_edits else "N"
    if preamp_relays:
        params.update(mkii_preamp_edits="Y", mkii_source_switch="Y", mkii_mic_controls="Y",
                      mkii_mic_gain="N")
    if insert:
        need(preamp_relays, "1176 requires the desktop preamp profile")
        params.update(INSERT)
    return MappingProxyType(params)
