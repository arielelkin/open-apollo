# SPDX-License-Identifier: GPL-2.0-only
"""Console bindings for the cold Twin MkII DUO profile's decoded samples."""

from hardware import preamp_db_to_tapered
from metering import readback_meter_table


class TwinMkII:
    model = "apollo-twin-mkii"

    @classmethod
    def can_mute(cls, state):
        """Only offer the operation admitted by the native duplex profile."""
        return not state["monitor_mute"] and cls.can_control_outputs(state)

    @staticmethod
    def _ordinary_panel(state):
        return (not state["altmon_selection"] and not state["talkback_active"]
                and not state["preamp_0_hiz"]
                and not state["preamp_0_48v"] and not state["preamp_1_48v"])

    @classmethod
    def _outputs_safe(cls, state):
        return state["direct_monitor"] == "off" and cls._ordinary_panel(state)

    @classmethod
    def possible_send(cls, state):
        """Check reported inputs only. The driver owns send eligibility."""
        return (state["direct_monitor"] in ("off", "input1", "input2", "both")
                and cls._ordinary_panel(state)
                and all(not state[f"preamp_{i}_link"]
                        and 0 <= state[f"preamp_{i}_gain_raw"] <= 56
                        and (state[f"preamp_{i}_gain_raw"] or state[f"preamp_{i}_micline"])
                        for i in range(2)))

    @classmethod
    def can_control_outputs(cls, state):
        return (cls._outputs_safe(state)
                and not state["preamp_0_link"] and not state["preamp_1_link"])

    @classmethod
    def possible_link(cls, state):
        """Physical upper bound for the preamp profile, even during a busy ioctl."""
        return (cls._outputs_safe(state)
                and state["preamp_0_micline"] and state["preamp_1_micline"]
                and 1 <= state["preamp_0_gain_raw"] <= 56
                and all(state[f"preamp_0_{key}"] == state[f"preamp_1_{key}"]
                        for key in ("gain_raw", "pad", "lowcut", "phase", "link")))

    @classmethod
    def possible_relays(cls, state):
        """Upper bound only. Clock, ownership and transition checks live in the driver."""
        if (not cls.can_control_outputs(state) or not state["monitor_mute"]
                or state["monitor_level_raw"] or state["monitor_dim"] or state["monitor_mono"]
                or not all(1 <= state[f"preamp_{i}_gain_raw"] <= 38 for i in (0, 1))):
            return 0
        # Source is independent on each rear input. A stored PAD on LINE
        # is still reported, but the PAD relay may only be edited on MIC.
        return 3 | sum(4 << i for i in (0, 1) if not state[f"preamp_{i}_micline"])

    def __init__(self, topology, state, descriptor):
        # Resolve roles while the map still contains its topology hints.
        mon = topology.monitor_output_index()
        hp = topology.output_index("hp", 0)
        cue = topology.output_index("cue", 0)
        if (descriptor.get("model") != "Apollo Twin MkII"
                or state.get_value("/devices/0/DeviceTypeID/value") != "Apollo Twin MkII"
                or topology.preamp_inputs() != {0, 1} or mon is None or hp is None):
            raise ValueError("unexpected Twin MkII panel map")
        self.inputs = tuple(f"/devices/0/inputs/{i}" for i in sorted(topology.preamp_inputs()))
        # The generic input template also lists Dante. Only the two rear
        # source choices are meaningful here. The jack selects Hi-Z.
        for base in self.inputs:
            state.get_prop_dict(base + "/IOType")["values"] = ["Line", "Mic"]
        self.mon = f"/devices/0/outputs/{mon}"
        self.hp = f"/devices/0/outputs/{hp}"
        self.cue = f"/devices/0/outputs/{cue}" if cue is not None else None

        def add(path, kind, **metadata):
            if state.get_prop_dict(path) is None:
                state.add_runtime_property(path, dict(type=kind, value=None, readonly=True, **metadata))

        add("/devices/0/FrontPanelFocus", "string")
        add("/devices/0/DirectMonitor", "string")
        for base in self.inputs:
            add(base + "/DirectMonitor", "string")
        # A physical HP encoder with no software knob in the device map.
        add(self.hp + "/SelectedOnFront", "bool")
        if self.cue:
            add(self.cue + "/SelectedOnFront", "bool")
        add(self.hp + "/CRMonitorLevel", "float", min=-96.0, max=0.0)

        # The probe exports just two packed words. Each input has one
        # physical lane, even when linked. No HP or surround meters.
        lanes = [row for row in readback_meter_table(descriptor) or () if row[0] in (8, 18)]
        if lanes != [(8, 16, 16, 0x0001), (8, 0, 16, 0x0002),
                     (18, 16, 12, 0x0901), (18, 0, 12, 0x0902)]:
            raise ValueError("unexpected Twin MkII meter layout")
        self.meters = {
            self.inputs[0] + "/meters/0": lanes[0],
            self.inputs[1] + "/meters/0": lanes[1],
            self.mon + "/meters/0": lanes[2],
            self.mon + "/meters/1": lanes[3],
        }

    @staticmethod
    def meter_frame(packed):
        words = [0] * 40
        words[8], words[18] = packed
        invalid = {w for w in (8, 18) if words[w] in (0xf0000000, 0xffffffff)}
        return words, invalid

    def direct_readbacks(self, values):
        route = values["direct_monitor"]
        result = {"/devices/0/DirectMonitor": route}
        for i, base in enumerate(self.inputs, 1):
            send = route
            if route != "unknown":
                send = "on" if route in ("both", f"input{i}") else "off"
            result[base + "/DirectMonitor"] = send
        return result

    def readbacks(self, values):
        """Return only observed properties and direct conversions of them."""
        focus = values["front_panel_focus"]
        selected = f"input{values['front_panel_input'] + 1}" if focus == "unset" else focus
        result = {
            **self.direct_readbacks(values),
            "/TalkbackOn": values["talkback_active"],
            "/devices/0/AltMonSelection": values["altmon_selection"],
            "/devices/0/FrontPanelFocus": selected,
            self.mon + "/Mute": values["monitor_mute"],
            self.mon + "/DimOn": values["monitor_dim"],
            self.mon + "/MixToMono": values["monitor_mono"],
            self.mon + "/CRMonitorLevel": (values["monitor_level_raw"] - 192) / 2.0,
            self.mon + "/CRMonitorLevelTapered": values["monitor_level_tapered"],
            self.mon + "/SelectedOnFront": focus == "monitor",
            self.hp + "/CRMonitorLevel": (values["hp1_level_raw"] - 192) / 2.0,
            self.hp + "/SelectedOnFront": focus == "headphone",
        }
        if self.cue:
            # Console's legacy CUE 1 alias for headphone selection.
            result[self.cue + "/SelectedOnFront"] = focus == "headphone"
        for i, base in enumerate(self.inputs):
            prefix = f"preamp_{i}_"
            number = f"input{i + 1}"
            result[base + "/SelectedOnFront"] = selected == number
            result[base + "/IOType"] = "Line" if values[prefix + "micline"] else "Mic"
            # Preserve the individual link bits, including a disagreement.
            result[base + "/Stereo"] = values[prefix + "link"]
            pre = base + "/preamps/0/"
            gain = values[prefix + "gain"]
            result[pre + "Gain"] = float(gain)
            result[pre + "GainTapered"] = preamp_db_to_tapered(gain)
            for prop, field in (("48V", "48v"), ("Pad", "pad"), ("LowCut", "lowcut"),
                                ("Phase", "phase"), ("HiZ", "hiz")):
                if prefix + field in values:
                    result[pre + prop] = values[prefix + field]
        return result
