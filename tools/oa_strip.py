# SPDX-License-Identifier: GPL-2.0-only
"""Physical insert settings shared by the desktop owner and its local clients."""

from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import tempfile


@dataclass(frozen=True)
class Controls:
    names: tuple
    defaults: tuple
    steps: tuple
    labels: tuple
    maxima: tuple = ()

    def maximum(self, knob):
        return self.maxima[knob] if self.maxima else 32768

    def valid(self, knob, value):
        if type(value) is not int or not 0 <= knob < len(self.names):
            return False
        if self.labels[knob]:
            return 0 <= value < len(self.labels[knob])
        if value == self.defaults[knob]:
            return True
        step = self.steps[knob]
        factory_cell = (self.defaults[knob] + step // 2) // step
        return 0 <= value <= self.maximum(knob) and value % step == 0 and value // step != factory_cell

    def parameters(self):
        params = {}
        for i, name in enumerate(self.names):
            if self.labels[i]:
                params[name] = dict(unit="index", labels=list(self.labels[i]))
            else:
                params[name] = dict(unit="position", min=0, max=self.maximum(i), step=self.steps[i])
                step = self.steps[i]
                if self.defaults[i] % step:
                    cell = (self.defaults[i] + step // 2) // step * step
                    params[name]["substitutions"] = {str(cell): self.defaults[i]}
        return params


COMPRESSOR = Controls(("input", "output", "attack", "release", "ratio"),
                      (16384, 20480, 16384, 21823, 0), (64, 64, 64, 64, 1),
                      ((), (), (), (), ("4", "8", "12", "20", "ALL")))
EQ = Controls(("lf", "lmf", "hmf", "hf", "eq"), (16384, 16384, 16384, 16384, 0),
              (256, 256, 256, 256, 1), ((), (), (), (), ("OUT", "IN")))


def controls(title, catalog, extended):
    if title == "1176":
        return COMPRESSOR
    spec = catalog.get(title)
    if title in ("neve88", "neve88legacy") and (not extended or not spec or "ids" not in spec):
        return EQ
    return Controls(tuple(spec["ids"]), tuple(spec["defaults"]), tuple(spec["strides"]),
                    tuple(spec["steps"]), tuple(spec["maxima"]))


@dataclass(frozen=True)
class Setting:
    """An intended state, independent of temporary DSP slot numbers."""
    key: str
    positions: tuple
    bypassed: bool = False

    @property
    def title(self):
        return self.key.split("-")[0]

    def mode(self, mode):
        return replace(self, key=f"{self.title}-{mode}")


@dataclass
class Insert:
    """One confirmed or bypassed insert. Meter samples never enter presets."""
    key: str
    bypassed: bool
    editor: dict | None
    expires: float = 0.
    next_meter: float = 0.
    shared_until: float = 0.
    issue: tuple = (0., None)

    def setting(self):
        return Setting(self.key, tuple(self.editor["positions"]) if self.editor else (), self.bypassed)

    def clear_meter(self):
        if self.editor:
            self.editor.update(needle=None, sample=0)
        self.expires = self.shared_until = self.next_meter = 0.


def preset_path(index):
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "open-apollo" / f"input-{index+1}.json"


def save(index, settings, specs):
    """Replace one user snapshot atomically. No automatic reactivation."""
    path = preset_path(index)
    data = {"version": 1, "mode": settings[0].key.split("-")[1], "slots": [
        {"title": s.title, "bypassed": s.bypassed,
         "parameters": dict(zip(specs[s.title].names, s.positions, strict=True))}
        for s in settings
    ]}
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as pending:
        json.dump(data, pending, separators=(",", ":"))
    try:
        os.replace(pending.name, path)
    finally:
        Path(pending.name).unlink(missing_ok=True)


def read(index, specs, limit):
    """Treat a missing, partial or incompatible preset as unavailable."""
    try:
        path = preset_path(index)
        if not path.is_file() or path.stat().st_size > 32768:
            return ()
        data = json.loads(path.read_bytes())
        mode = data["mode"]
        if (type(data["version"]) is not int or data["version"] != 1
                or mode not in ("mon", "rec") or not 1 <= len(data["slots"]) <= limit):
            return ()
        result = []
        for slot in data["slots"]:
            title = slot["title"]
            spec = specs[title]
            params = slot["parameters"]
            if type(slot["bypassed"]) is not bool or not isinstance(params, dict) or set(params) != set(spec.names):
                return ()
            positions = tuple(params[n] for n in spec.names)
            if not all(spec.valid(i, v) for i, v in enumerate(positions)):
                return ()
            result.append(Setting(f"{title}-{mode}", positions, slot["bypassed"]))
        return tuple(result)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return ()
