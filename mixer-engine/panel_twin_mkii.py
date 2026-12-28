# SPDX-License-Identifier: GPL-2.0-only
"""Console bindings for the isolated Twin MkII DUO probe's decoded samples."""

from hardware import (MONITOR_READBACK_FLAGS, PREAMP_READBACK_FLAGS,
                      monitor_hw_to_db, preamp_db_to_tapered, preamp_io_type)
from metering import readback_meter_table


class TwinMkII:
    model = "apollo-twin-mkii"
    control_backend = "twin-mkii-v1"

    def __init__(self, topology, state, descriptor):
        # Resolve roles while the map still contains its topology hints.
        mon = topology.monitor_output_index()
        hp = topology.output_index("hp", 0)
        cue = topology.output_index("cue", 0)
        if (state.get_value("/devices/0/DeviceTypeID/value") != "Apollo Twin MkII"
                or topology.preamp_inputs() != {0, 1} or mon is None or hp is None):
            raise ValueError("unexpected Twin MkII panel map")
        self.inputs = tuple(f"/devices/0/inputs/{i}" for i in sorted(topology.preamp_inputs()))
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
        if [row[3] for row in lanes] != [0x0001, 0x0002, 0x0901, 0x0902]:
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
        # Both lanes may be full scale. The kernel checks snapshot
        # validity separately, using the readback check words.
        return words

    def readbacks(self, values):
        """Return only observed properties and direct conversions of them."""
        focus = values["front_panel_focus"]
        selected = f"input{values['front_panel_input'] + 1}" if focus == "unset" else focus
        route = values["direct_monitor"]
        result = {
            "/TalkbackOn": values["talkback_active"],
            "/devices/0/AltMonSelection": values["altmon_selection"],
            "/devices/0/DirectMonitor": route,
            "/devices/0/FrontPanelFocus": selected,
            **{f"{self.mon}/{prop}": values[key] for prop, key in MONITOR_READBACK_FLAGS},
            self.mon + "/CRMonitorLevel": monitor_hw_to_db(values["monitor_level_raw"]),
            self.mon + "/CRMonitorLevelTapered": values["monitor_level_tapered"],
            self.mon + "/SelectedOnFront": focus == "monitor",
            self.hp + "/CRMonitorLevel": monitor_hw_to_db(values["hp1_level_raw"]),
            self.hp + "/SelectedOnFront": focus == "headphone",
        }
        if self.cue:
            # Console's legacy CUE 1 alias for headphone selection.
            result[self.cue + "/SelectedOnFront"] = focus == "headphone"
        for i, base in enumerate(self.inputs):
            prefix = f"preamp_{i}_"
            number = f"input{i + 1}"
            result[base + "/SelectedOnFront"] = selected == number
            send = route
            if route in ("input1", "input2"):
                send = "on" if route == number else "off"
            result[base + "/DirectMonitor"] = send
            result[base + "/IOType"] = preamp_io_type(values[prefix + "micline"])
            # Preserve the individual link bits, including a disagreement.
            result[base + "/Stereo"] = values[prefix + "link"]
            pre = base + "/preamps/0/"
            gain = values[prefix + "gain"]
            result[pre + "Gain"] = float(gain)
            result[pre + "GainTapered"] = preamp_db_to_tapered(gain)
            for prop, field in PREAMP_READBACK_FLAGS:
                if prefix + field in values:
                    result[pre + prop] = values[prefix + field]
        return result
