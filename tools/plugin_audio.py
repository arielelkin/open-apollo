"""Timeline-aligned DAW insert screens. Audio alone cannot establish DSP provenance."""

import math
from array import array
from dataclasses import dataclass
from functools import lru_cache

RATE = 48000
FREQUENCIES = (100, 1500)
WINDOW = RATE // 10
SHORT = RATE // 200
STABILITY_DB = 0.6
OUTPUT_STEP_DB = 7.5
_MS = RATE // 1000
_SOLOS = (500, 900)
_LEVELS = (1400, 2100)
_HITS = (500, 1500, 2500)
_DYNAMICS = ("compression", "drive", "reduction")


@dataclass(frozen=True)
class Case:
    stereo: str
    control: str
    index: int  # zero-based effect position, before the VST3 wrapper offset
    initial: int
    edited: int
    kind: str
    maximum: int = 32768
    setup: tuple[tuple[int, int], ...] = ()

    @property
    def frames(self):
        return RATE * (6 if self.kind in ("delay", "reverb") else 3)


# One A/B case per title, in raw host bank units.
CASES = {
    "1176": Case("lnst", "output", 1, 8192, 4096, "compression", setup=((0, 28672),)),
    "1176se": Case("1176sest", "output", 1, 8192, 4096, "compression", setup=((0, 28672),)),
    "reva": Case("revast", "input", 0, 4424, 12288, "drive", setup=((1, 16384),)),
    "ae": Case("aest", "input", 0, 3769, 12288, "drive", setup=((1, 16384),)),
    "la2": Case("la2st", "peak", 0, 11005, 24576, "reduction"),
    "gray": Case("grayst", "peak", 0, 7602, 24576, "reduction"),
    "silver": Case("silverst", "peak", 0, 9092, 24576, "reduction"),
    "la2a": Case("la2ast", "peak", 0, 11468, 24576, "reduction"),
    "neve88": Case("neve88st", "lf", 0, 16384, 8192, "bass_cut", setup=((4, 1),)),
    "neve88legacy": Case("neve88legst", "lf", 0, 16384, 8192, "bass_cut", setup=((4, 1),)),
    "eqp": Case("eqpst", "lf", 0, 0, 16384, "bass_boost"),
    "pultecpro": Case("pultecprost", "middip", 5, 0, 16384, "mid_cut", setup=((4, 5),)),
    "maag": Case("maagst", "lowmid", 2, 10, 4, "bass_cut", 20),
    "helios": Case("heliosst", "level", 5, 21846, 19456, "gain"),
    "ua610b": Case("ua610bst", "low", 1, 5, 3, "bass_cut", 10),
    "ampeg": Case("ampegst", "bass", 8, 5000, 0, "bass_cut", 10000),
    "raw": Case("rawst", "filter", 1, 0, 32768, "treble_cut"),
    "subsynth": Case("subsynthst", "low", 3, 0, 10000, "subharmonic", 10000),
    "moog": Case("moogst", "cutoff", 0, 32768, 16384, "treble_cut"),
    "moogse": Case("moogsest", "cutoff", 0, 32768, 16384, "treble_cut"),
    "moogxl": Case("moogxlst", "cutoff", 0, 32768, 16384, "treble_cut"),
    "envolution": Case("envolutionst", "transient", 0, 16384, 8192, "transient"),
    "inflator": Case("inflatorst", "effect", 1, 0, 32768, "inflator"),
    "cs1": Case("cs1st", "mix", 0, 16384, 32768, "delay", setup=((3, 0),)),
    "realverb": Case("realverbst", "mix", 0, 0, 32768, "reverb"),
}


def need(ok, why):
    if not ok:
        raise RuntimeError(why)


def _weights(hz):
    radians = [math.tau * hz * i / RATE for i in range(WINDOW)]
    return tuple(map(math.sin, radians)), tuple(map(math.cos, radians))


class MeasurementFailure(RuntimeError):
    """Keep completed channel measurements when the combined verdict fails."""

    def __init__(self, message, measured):
        super().__init__(message)
        self.measured = measured


class RecallMismatch(MeasurementFailure):
    """Both response checks passed but the sample-null criterion did not."""


class SignalFault(RuntimeError):
    """The recording or signal path is unreliable. Stop before another admission."""


def require_signal(ok, why):
    if not ok:
        raise SignalFault(why)


def _frequencies(key, side):
    kind = CASES[key].kind
    if kind in (*_DYNAMICS, "transient", "inflator"):
        return (1000 + side * 70,)
    if kind == "subharmonic":
        return (60 + side * 10, 1000 + side * 70)
    if kind == "treble_cut":
        return (100 + side * 10, 4000 + side * 130)
    if key == "ampeg":
        return (40 + side * 10, 1000 + side * 70)
    return (110, 1630) if side else FREQUENCIES


def stimulus(key, channels):
    """Return pristine 48 kHz float32 mono or split-stereo source tracks."""
    need(key in CASES and type(channels) is int and channels in (1, 2), "unknown case or layout")
    case = CASES[key]
    tracks = tuple(array("f", [0.]) * case.frames for _ in range(channels))
    for side, track in enumerate(tracks):
        sign = -1 if side else 1
        if case.kind in ("reverb", "delay"):
            track[_HITS[side] * _MS] = sign / 8
            track[_HITS[2] * _MS] = sign / (8 + 8 * side)
            continue
        frequencies = _frequencies(key, side)
        # Repeated 100 ms periods give exact bins and stable samples across all edits.
        wave = [sum(math.cos(math.tau * hz * i / RATE) for hz in frequencies)
                for i in range(WINDOW)]
        hot = case.kind in (*_DYNAMICS, "inflator", "transient", "subharmonic")
        low, high = (1/256, 1/8) if hot else (1/128, 1/32)
        for start, count, level in ((_SOLOS[side], 3, high if case.kind == "subharmonic" else low),
                                    (_LEVELS[0], 5, low), (_LEVELS[1], 5, high)):
            period = array("f", (sign * level * x for x in wave))
            track[start * _MS:start * _MS + count * WINDOW] = period * count
    return tracks


def validate_catalog(catalog):
    """Check all used positions against a loaded vst3/classics.json, including factory cells."""
    setup_names = {"compression": "input", "drive": "output", "bass_cut": "eq",
                   "mid_cut": "midfreq", "delay": "depth"}
    for key, case in CASES.items():
        need(case.stereo in catalog and (key == "1176" or key in catalog),
             f"missing catalog entry for {key} or {case.stereo}")
        mono = catalog[case.stereo if key == "1176" else key]  # dedicated mono in control.h
        for channels, alias in enumerate((key, case.stereo), 1):
            if alias == "1176":
                continue
            entry = catalog[alias]
            need(entry.get("channels", 1) == channels and entry["title"] == mono["title"]
                 and entry["ids"][case.index] == case.control
                 and entry["maxima"][case.index] == case.maximum, f"{alias} bank mismatch")
            for index, _ in case.setup:
                need(entry["ids"][index] == setup_names[case.kind], f"{alias} setup mismatch")
            for index, value in (*case.setup, (case.index, case.initial), (case.index, case.edited)):
                stride, default = entry["strides"][index], entry["defaults"][index]
                snapped = (value + stride // 2) // stride
                factory = (default + stride // 2) // stride
                expected = default if snapped == factory else snapped * stride
                need(0 <= value <= entry["maxima"][index] and value == expected,
                     f"{alias} unreachable position {index}={value}")
            need(all(entry[field] == mono[field] for field in ("ids", "maxima", "strides", "defaults")),
                 f"{alias} differs from mono bank")


def _peak(values):
    return max(map(abs, values))


def _null(reference, samples, factor=1.):
    """Include excess recorded frames, expecting silence after the reference."""
    return max(max(abs(x * factor - y) for x, y in zip(reference, samples)),
               max(map(abs, samples[len(reference):]), default=0.))


def compare_prints(left, right, frames):
    """Compare every shared frame and report each post-duration peak separately."""
    overlap = max(abs(x - y) for x, y in zip(left, right))
    return overlap, max(map(abs, left[frames:]), default=0.), max(map(abs, right[frames:]), default=0.)


def validate_print(key, name, take, channels):
    """Check capture integrity on every lane before grading an effect response."""
    case = CASES[key]
    require_signal(len(take) == channels and len({len(track) for track in take}) == 1,
                   f"{name} layout mismatch")
    for side, samples in enumerate(take):
        label = f"{key} {name} {'LR'[side]}"
        require_signal(len(samples) >= case.frames and all(map(math.isfinite, samples))
                       and 1e-6 < _peak(samples) < .999, f"{label} short, nonfinite, silent or clipped")
        if name == "bypass":
            continue
        if case.kind in ("delay", "reverb"):
            require_signal(_peak(samples[:_HITS[0] * _MS]) < 1.e-5, f"{label} premature return")
            continue
        require_signal(_rms(_window(samples, _SOLOS[side] + 100)) > 1e-5, f"{label} missing solo")
        for start_ms, duration in ((_SOLOS[side], 300), (_LEVELS[0], 500), (_LEVELS[1], 500)):
            first, end = start_ms * _MS, (start_ms + duration) * _MS
            floor = _rms(samples[end - WINDOW:end]) * .02
            for i in range(first, end - SHORT + 1, SHORT // 2):
                reason = "missing wet onset" if i == first else "dropout"
                require_signal(_peak(samples[i:i + SHORT]) > max(floor, 1.e-7), f"{label} {reason} at {i}")


def analyze(key, source, initial, edited, bypass, *, recall=None, software_only=False):
    """Check split-channel prints at the original session frames. Never time-shift to fit.

    Caller checks host, route, declared delay, edit receipts, state and release.
    None of those facts, or even the identity of the processor, follow from samples.
    """
    need(type(software_only) is bool, "choose simulator or measured response")
    channels = len(source)
    expected = stimulus(key, channels)
    case = CASES[key]
    takes = dict(initial=initial, edited=edited, bypass=bypass)
    if recall is not None:
        takes["recall"] = recall
    validate_print(key, "bypass", bypass, channels)
    bypass_errors = []
    for side, dry in enumerate(expected):
        label = f"{key} {'LR'[side]}"
        require_signal(source[side][:case.frames] == dry and not any(source[side][case.frames:]),
                       f"{label} source changed")
        error = _null(dry, bypass[side])
        require_signal(error < 1e-6, f"{label} bypass mismatch at compensated timeline ({error:.3g})")
        bypass_errors.append(error)

    for name, take in takes.items():
        if name != "bypass":
            validate_print(key, name, take, channels)
    if case.kind in ("delay", "reverb"):
        for side, dry in enumerate(expected):
            solo = _HITS[side] * _MS
            factor = initial[side][solo] / dry[solo]
            require_signal(factor > .01 and _null(dry, initial[side], factor) < 1.e-4,
                           f"{key} {'LR'[side]} dry Mix residual")

    results = []
    for side, (dry, error) in enumerate(zip(expected, bypass_errors)):
        label = f"{key} {'LR'[side]}"
        result = dict(bypass_max_error=error, peak={k: _peak(t[side]) for k, t in takes.items()})
        if software_only:
            # Distinct known gains from the test peer. Demand the expected samples
            # even on sparse impulses and throughout the silent part of each print.
            errors = {}
            for name, take in takes.items():
                if name != "bypass":
                    scale = (.5 if name == "initial" else .25) / (1 + side)
                    errors[name] = _null(dry, take[side], scale)
                    need(errors[name] < 1e-6, f"{label} {name} simulator mismatch")
            result["simulator_max_error"] = errors
        else:
            test = _tail if case.kind in ("delay", "reverb") else _tones
            result["response"] = test(key, side, dry, initial[side], edited[side], channels, "edited")
            if recall is not None:
                result["recall_response"] = test(key, side, dry, initial[side], recall[side], channels, "recall")
                # Require silence on both extensions even if the same tail repeats.
                overlap, end_b, end_r = compare_prints(edited[side], recall[side], case.frames)
                result.update(recall_overlap_max_error=overlap, edited_padding_peak=end_b,
                              recall_padding_peak=end_r, recall_max_error=max(overlap, end_b, end_r))
        results.append(result)
    measured = dict(key=key, layout=key if channels == 1 else case.stereo, rate=RATE,
                    software_only=software_only, frames=case.frames, channels=results,
                    evidence="simulated_transport" if software_only else "audio_screen",
                    control=case.control, initial=case.initial, edited=case.edited, kind=case.kind,
                    setup=case.setup, recall_checked=recall is not None)
    if not software_only and channels == 2 and case.kind in ("reverb", "delay"):
        measured["wet_correlation"] = {}
        for name in ("edited", "recall"):
            if name not in takes:
                continue
            left, right = takes[name]
            correlation = sum(x*y for x, y in zip(left, right)) / (len(left) * _rms(left) * _rms(right))
            measured["wet_correlation"][name] = correlation
        for name, correlation in measured["wet_correlation"].items():
            if not abs(correlation) < .9999:
                raise MeasurementFailure(f"{key} collapsed wet outputs on {name}", measured)
    if not software_only and recall is not None:
        errors = [row["recall_max_error"] for row in results]
        if max(errors) >= 1e-5:
            raise RecallMismatch(f"{key} recall diverged or padding exceeded limit {errors}. "
                                 "Check both padding peaks and compare matched histories", measured)
    return measured


def _db(ratio):
    return 20 * math.log10(max(1.e-9, ratio))


def _rms(samples):
    return math.sqrt(sum(x * x for x in samples) / len(samples))


@lru_cache(maxsize=32)
def _basis(hz):
    # A second 100 ms period flips polarity for the 35 Hz right-hand octave probe.
    sign = -1 if hz % 10 else 1
    return tuple(first + tuple(sign * x for x in first) for first in _weights(hz))


def _level(samples, hz):
    projections = [sum(x * w for x, w in zip(samples, weights, strict=True))
                   for weights in _basis(hz)]
    return math.hypot(*projections) / WINDOW


def _window(signal, start_ms):
    start = start_ms * _MS
    return signal[start:start + 2 * WINDOW]


def _tone_print(key, side, samples, channels, name):
    """Measure without normalizing gain or searching for a better alignment."""
    label = f"{key} {name} {'LR'[side]}"
    kind = CASES[key].kind
    frequencies = _frequencies(key, side)
    solo = _window(samples, _SOLOS[side] + 100)
    level = _rms(solo)
    # Mid bass synthesis may legitimately spill to both outputs.
    start = _SOLOS[side] * _MS
    search = start - 10 * _MS if kind == "subharmonic" else 0
    onset = next((i for i in range(search, start + WINDOW) if abs(samples[i]) > level * .1), None)
    limit = 2 * _MS if kind in ("treble_cut", "bass_cut", "subharmonic") else 8
    need(onset is not None and abs(onset - start) <= limit, f"{label} wet onset {onset}")
    end = CASES[key].frames
    early, late = _peak(samples[:450 * _MS]), _peak(samples[2800 * _MS:end])
    extension = max(map(abs, samples[end:]), default=0.)
    need(early < 1e-5 and max(late, extension) < 1e-4,
         f"{label} stray return (leading peak {early:.5g}, late peak {late:.5g}, extension peak {extension:.5g})")
    # Apply the same quiet limit between bursts. Allow the filter to settle
    # first, and inspect the last 5 ms before each subsequent burst.
    gap_peak, edge, offset = max((abs(samples[t * _MS - i]), t, i)
                                 for t in (900, *_LEVELS) for i in range(1, SHORT + 1))
    need(gap_peak < 1e-4, f"{label} stray return between bursts "
                         f"(peak {gap_peak:.5g}, frame -{offset} relative to {edge} ms)")
    result = dict(onset_offset_frames=onset - start, gap_peak=gap_peak)
    if channels == 2:
        other = _window(samples, _SOLOS[1 - side] + 100)
        if kind == "subharmonic":
            spill = _level(other, _frequencies(key, 1 - side)[1]) / level
        else:
            spill = _rms(other) / level
        need(spill < .03, f"{label} solo spill {spill:.4f}")
        result["solo_spill_ratio"] = spill
    steady = [_window(samples, t + 300) for t in _LEVELS]
    windows = [solo, *steady]
    rows = [[_level(piece, hz) for hz in frequencies] for piece in windows]
    levels = rows[1:]
    need(all(row[0] > 1.e-5 and max(row) > .25 * _rms(piece)
             for row, piece in zip(rows, windows)), f"{label} missing or unrelated tone")
    if kind != "treble_cut":
        need(min(map(min, rows)) > 1.e-6, f"{label} missing second tone")
    if channels == 2:
        other_hz = _frequencies(key, 1 - side)
        leakage = max(_level(piece, hz) / max(row)
                      for piece, row in zip(steady, levels) for hz in other_hz)
        need(leakage < .03, f"{label} dual-tone leakage {leakage:.4f}")
        result["other_tone_ratio"] = leakage
    if kind in (*_DYNAMICS, "inflator", "transient", "gain"):
        # A low-frequency magnitude alone cannot rule out a polarity reversal.
        expected = 1 if side == 0 else -1
        for piece, row in zip(windows, rows):
            dot = sum(x * w for x, w in zip(piece, _basis(frequencies[0])[1]))
            need(dot * expected > .3 * len(piece) * _rms(piece), f"{label} polarity or phase")
            if kind in _DYNAMICS:
                need(row[0]**2 > .95 * 2 * _rms(piece)**2, f"{label} distorted dynamics tone")
    if kind == "transient":
        hit = _LEVELS[1] * _MS
        result["attack_to_steady_db"] = _db(_rms(samples[hit:hit + 20 * _MS]) / _rms(steady[1]))
    if kind == "subharmonic":
        result["octave_dbfs"] = _db(_level(solo, frequencies[0] // 2))
    if kind == "inflator":
        harmonics = [_level(steady[1], n * frequencies[0]) for n in (2, 3, 4, 5)]
        result["harmonics_dbc"] = _db(math.hypot(*harmonics) / levels[1][0])
    result["levels_dbfs"] = [[_db(a) for a in row] for row in levels]
    return result


def _tones(key, side, dry, initial, edited, channels, name):
    kind = CASES[key].kind
    a = _tone_print(key, side, initial, channels, "initial")
    b = _tone_print(key, side, edited, channels, name)
    changes = [[y - x for x, y in zip(left, right)]
               for left, right in zip(a["levels_dbfs"], b["levels_dbfs"])]
    result = dict(frequencies_hz=_frequencies(key, side), initial=a, edited=b, change_db=changes)
    quiet, loud = (row[0] for row in changes)
    label = f"{key} {name} {'LR'[side]}"

    if key == "eqp":
        insertion = [level - _db(abs(dry[t * _MS]) / 2)
                     for t, row in zip(_LEVELS, a["levels_dbfs"]) for level in row]
        result["insertion_db"] = insertion
        need(max(abs(db - 1.13) for db in insertion) <= STABILITY_DB,
             f"{label} unexpected flat insertion {insertion}")
    if kind == "treble_cut":
        need(min(row[1] for row in a["levels_dbfs"]) > -90, f"{label} missing initial treble")
    if kind in _DYNAMICS:
        step = _db(abs(dry[_LEVELS[1] * _MS] / dry[_LEVELS[0] * _MS]))
        reductions = [step + x["levels_dbfs"][0][0] - x["levels_dbfs"][1][0] for x in (a, b)]
        result["gain_reduction_between_levels_db"] = reductions
        need(reductions[1] >= 1, f"{label} no compression {reductions}")
        if kind == "compression":
            need(reductions[0] >= 1 and max(abs(x + OUTPUT_STEP_DB) for x in (quiet, loud)) <= 1,
                 f"{label} driven Output step {changes}")
        elif kind == "drive":
            need(quiet > 1 and quiet - loud > 1, f"{label} drive response {changes}")
        else:
            need(loud < -1 and quiet - loud > 1, f"{label} Peak Reduction response {changes}")
    elif kind == "subharmonic":
        need(b["octave_dbfs"] > max(a["octave_dbfs"] + 6, -60), f"{label} no octave below")
    elif kind == "inflator":
        need(quiet > .5 and b["harmonics_dbc"] > max(-80, a["harmonics_dbc"] + 6),
             f"{label} no Effect lift or harmonic growth")
    elif kind == "transient":
        need(b["attack_to_steady_db"] < a["attack_to_steady_db"] - 1 and abs(loud) < 1,
             f"{label} no selective transient reduction")
    else:
        for bass, upper in changes:
            if kind == "gain":
                ok = (max(abs(x + 2.19) for x in (bass, upper)) <= 1
                      and abs(bass - upper) < STABILITY_DB)
            elif kind == "bass_cut":
                ok = bass < -1 and bass - upper < -1
            elif kind == "bass_boost":
                ok = bass > 1 and bass - upper > 1
            else:
                need(kind in ("mid_cut", "treble_cut"), f"unsupported test {kind}")
                ok = upper < -1 and upper - bass < -1
            need(ok, f"{label} {kind} response {changes}")
    return result


def _tail(key, side, dry, initial, edited, channels, name):
    """Check dry DSP Mix first. Preserve native delay on the compensated timeline."""
    label = f"{key} {name} {'LR'[side]}"
    solo, both = (_HITS[i] * _MS for i in (side, 2))
    factor = initial[solo] / dry[solo]
    hits = []
    for frame in (solo, both):
        need(abs(edited[frame]) < .1 * abs(initial[frame]), f"{label} direct signal at wet Mix")
        window = edited[frame:frame + 900 * _MS]
        peak = _peak(window)
        need(peak > 1.e-4, f"{label} missing response")
        arrivals = [n for n, x in enumerate(window) if abs(x) > peak * .01]
        first, last = arrivals[0], arrivals[-1]
        largest = max(arrivals, key=lambda n: abs(window[n]))
        if key == "cs1":
            need(0 < first <= 300 * _MS and len(arrivals) >= 3 and window[largest] * dry[frame] > 0,
                 f"{label} missing positive delayed response")
        else:
            need(len(arrivals) >= 100 and last - first >= 100 * _MS, f"{label} sparse reverb")
        hits.append(dict(peak=peak, first_frame=first, peak_frame=largest, last_frame=last,
                         samples_above_one_percent=len(arrivals)))
    tail = edited[both:]
    last = max(n for n, x in enumerate(tail) if abs(x) > hits[-1]["peak"] * .001)
    need(_peak(tail[3250 * _MS:]) < 1.e-4 and last < 3250 * _MS, f"{label} unfinished tail")
    if key == "realverb":
        early = _rms(tail[:500 * _MS])
        late = _rms(tail[1500 * _MS:2000 * _MS])
        need(late < .25 * early, f"{label} no decay")
    result = dict(dry_gain_db=_db(factor), hits=hits, last_frame_above_minus60_db=last)
    if channels == 2:
        other = _HITS[1 - side] * _MS
        # Delayed crossfeed can be intentional. A dry impulse at the other
        # input's exact frame is not. Both isolated hits have amplitude 1/8.
        need(abs(edited[other]) < .1 * abs(initial[solo]), f"{label} direct opposite input at wet Mix")
        result["opposite_hit_peak"] = _peak(edited[other:other + 900 * _MS])
    return result
