#!/usr/bin/env python3
"""Artificial recordings exercise measurement logic only. No plug-in or device is used."""

import json
import math
import unittest
from array import array
from pathlib import Path

import plugin_audio as qa
from plugin_audio import RATE


def scaled(samples, gain):
    return array("f", (x * gain for x in samples))


def fake_response(key, side, dry):
    """Known sample mutations for individual verdicts, never a reference DSP."""
    a, b = dry[:], dry[:]
    hot = 2100 * 48
    if key in ("1176", "1176se"):
        a[hot:] = scaled(a[hot:], .5)
        b = scaled(a, 10 ** (-7.5 / 20))
    elif key in ("reva", "ae"):
        b[:hot] = scaled(b[:hot], 2)
    elif key in ("gray", "la2", "la2a", "silver"):
        b[hot:] = scaled(b[hot:], .5)
    elif key == "helios":
        b = scaled(a, .78)
    elif key == "envolution":
        b[hot:hot + 960] = scaled(b[hot:hot + 960], .2)
    elif key == "inflator":
        b = array("f", (2 * x - 8 * x**3 for x in dry))
    elif key == "subsynth":
        for i in range((500 + 400 * side) * 48, (800 + 400 * side) * 48):
            b[i] += .02 * math.cos(math.tau * (30 + 5 * side) * i / RATE)
    elif key in ("cs1", "realverb"):
        b = scaled(a, 0)
        taps = [.5, .25, .125] if key == "cs1" else [
            .02 * math.exp(-i / 4000) * math.cos(.2 * i) for i in range(24000)]
        for i, x in enumerate(dry):
            if x:
                for n, tap in enumerate(taps):
                    b[i + 6000 + n] = x * tap
    else:
        # Change only the selected source bin, keeping the other component.
        hz = 100 + 10 * side
        if key == "ampeg":
            hz = 40 + 10 * side
        if key == "pultecpro":
            hz = 1500 + 130 * side
        if key in ("raw", "moog", "moogse", "moogxl"):
            hz = 4000 + 130 * side
        delta = 1 if key == "eqp" else -.5
        for start, ms in ((500 + 400 * side, 300), (1400, 500), (2100, 500)):
            frame = start * 48
            level = dry[frame] * .5 * delta
            for i in range(ms * 48):
                b[frame + i] += level * math.cos(math.tau * hz * i / RATE)
        if key == "eqp":
            a, b = scaled(a, 1.14), scaled(b, 1.14)
    return a, b


def prints(key, channels=1):
    dry = qa.stimulus(key, channels)
    a, b = zip(*(fake_response(key, i, track) for i, track in enumerate(dry)))
    return dry, a, b


class CaseTests(unittest.TestCase):
    def test_inventory(self):
        self.assertEqual(len(qa.CASES), 25)
        self.assertEqual(len(set(qa.CASES) | {c.stereo for c in qa.CASES.values()}), 50)
        self.assertEqual(qa.CASES["1176"].stereo, "lnst")
        self.assertEqual(qa.CASES["neve88legacy"].stereo, "neve88legst")
        for key in ("reve", "bx20", "pdelay", "pchannel", "preflect", "pdelayl"):
            with self.assertRaises(RuntimeError):
                qa.stimulus(key, 1)
        with self.assertRaises(RuntimeError):
            qa.stimulus("1176", 3)

    def test_catalog_grids(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "vst3/classics.json").read_text())
        qa.validate_catalog(catalog)
        catalog["grayst"]["defaults"][0] = 8192
        with self.assertRaisesRegex(RuntimeError, "unreachable position"):
            qa.validate_catalog(catalog)
        catalog["grayst"]["defaults"][0] = 7602
        catalog["neve88"]["ids"][4] = "gate"
        with self.assertRaisesRegex(RuntimeError, "setup mismatch"):
            qa.validate_catalog(catalog)

    def test_every_title_and_width(self):
        for key, case in qa.CASES.items():
            for width in (1, 2):
                with self.subTest(key=key, width=width):
                    dry, a, b = prints(key, width)
                    result = qa.analyze(key, dry, a, b, dry)
                    self.assertEqual(result["evidence"], "audio_screen")
                    self.assertEqual(result["layout"], case.stereo if width == 2 else key)
                    self.assertEqual(len(result["channels"]), width)
                    json.dumps(result, allow_nan=False)


class NegativeTests(unittest.TestCase):
    def test_solo_must_contain_the_tone(self):
        for key in ("1176", "gray", "helios", "moog"):
            dry, a, b = prints(key)
            b[0][24000:38400] = array("f", [.1]) * 14400
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "unrelated tone"):
                qa.analyze(key, dry, a, b, dry, recall=b)

    def test_wet_mix_must_not_pass_the_opposite_dry_hit(self):
        for key in ("cs1", "realverb"):
            dry, a, b = prints(key, 2)
            b[0][72000], b[1][24000] = -.125, .125
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "opposite input"):
                qa.analyze(key, dry, a, b, dry, recall=b)

    def test_simulator_cannot_pass_effect_evaluation(self):
        for key in ("1176", "ae", "gray", "neve88", "eqp", "pultecpro", "helios",
                    "moogxl", "envolution", "inflator", "subsynth", "cs1", "realverb"):
            with self.subTest(key=key):
                dry = qa.stimulus(key, 1)
                a, b = (scaled(dry[0], .5),), (scaled(dry[0], .25),)
                measured = qa.analyze(key, dry, a, b, dry, software_only=True)
                self.assertEqual(measured["evidence"], "simulated_transport")
                self.assertNotIn("response", measured["channels"][0])
                with self.assertRaises(RuntimeError):
                    qa.analyze(key, dry, a, b, dry)

    def test_pdc_and_recall(self):
        key = "1176"
        dry, a, b = prints(key)
        shifted = (array("f", [0.]) + dry[0][:-1],)
        result = qa.analyze(key, dry, a, b, dry, recall=b)
        row = result["channels"][0]
        self.assertEqual(row["recall_max_error"], 0)
        self.assertAlmostEqual(row["response"]["change_db"][1][0], -7.5, places=4)
        with self.assertRaisesRegex(qa.SignalFault, "bypass mismatch"):
            qa.analyze(key, dry, a, b, shifted)
        with self.assertRaisesRegex(qa.SignalFault, "source changed"):
            qa.analyze(key, shifted, a, b, shifted)
        with self.assertRaisesRegex(RuntimeError, "wet onset"):
            qa.analyze(key, dry, a, (array("f", [0.]) * 12288 + b[0][:-12288],), dry)
        with self.assertRaisesRegex(RuntimeError, "recall diverged"):
            qa.analyze(key, dry, a, b, dry, recall=(scaled(b[0], .99),))
        with self.assertRaisesRegex(RuntimeError, "no compression"):
            qa.analyze(key, dry, dry, (scaled(dry[0], 10 ** (-7.5/20)),), dry)
        with self.assertRaisesRegex(RuntimeError, "Output step"):
            qa.analyze(key, dry, a, (scaled(a[0], .5),), dry)

    def test_recall_accepts_unequal_silent_padding(self):
        key = "1176"
        dry, a, b = prints(key)
        edited = (b[0] + array("f", [0.] * 2),)
        recall = (b[0] + array("f", [0.] * 5),)
        result = qa.analyze(key, dry, a, edited, dry, recall=recall)
        row = result["channels"][0]
        for field in ("recall_max_error", "recall_overlap_max_error",
                      "edited_padding_peak", "recall_padding_peak"):
            with self.subTest(field=field):
                self.assertEqual(row[field], 0.)

    def test_recall_rejects_nonsilent_padding_or_divergent_overlap(self):
        key = "1176"
        dry, a, b = prints(key)
        for name, edited_padding, recall_padding, overlap, strict in (
            ("edited only", [2e-5], [], 0., 2e-5),
            ("recall only", [], [2e-5], 0., 2e-5),
            ("identical", [2e-5], [2e-5], 0., 2e-5),
            ("opposite", [6e-6], [-6e-6], 1.2e-5, 1.2e-5),
        ):
            with self.subTest(padding=name):
                edited = (b[0] + array("f", edited_padding),)
                recall = (b[0] + array("f", recall_padding),)
                with self.assertRaisesRegex(qa.RecallMismatch, "recall diverged") as caught:
                    qa.analyze(key, dry, a, edited, dry, recall=recall)
                row = caught.exception.measured["channels"][0]
                self.assertAlmostEqual(row["recall_max_error"], strict, places=11)
                self.assertAlmostEqual(row["recall_overlap_max_error"], overlap, places=11)
                self.assertAlmostEqual(row["edited_padding_peak"],
                                       max(map(abs, edited_padding), default=0.), places=11)
                self.assertAlmostEqual(row["recall_padding_peak"],
                                       max(map(abs, recall_padding), default=0.), places=11)

    def test_recall_rejects_collapsed_stereo_reverb(self):
        dry, a, b = prints("realverb", 2)
        mono = array("f", (x+y for x, y in zip(*b)))
        recall = (mono, scaled(mono, .5))
        with self.assertRaisesRegex(qa.MeasurementFailure, "collapsed wet outputs on recall") as caught:
            qa.analyze("realverb", dry, a, b, dry, recall=recall)
        self.assertNotIsInstance(caught.exception, qa.RecallMismatch)
        measured = caught.exception.measured
        self.assertAlmostEqual(measured["wet_correlation"]["recall"], 1.)
        self.assertLess(abs(measured["wet_correlation"]["edited"]), .9999)
        self.assertGreater(measured["channels"][0]["recall_overlap_max_error"], 1e-5)
        json.dumps(measured, allow_nan=False)

    def test_corrupt_audio(self):
        dry, a, b = prints("la2")
        for ms in (900, 1400, 2100):
            dirty = a[0][:]
            dirty[ms * 48 - 1] = .125
            with self.assertRaisesRegex(RuntimeError, rf"between bursts .*0\.125, frame -1 relative to {ms} ms"):
                qa.analyze("la2", dry, (dirty,), b, dry)
        dirty = a[0][:]
        dirty[2800 * 48] = -.125
        with self.assertRaisesRegex(RuntimeError, r"initial L stray return .*late peak 0\.125"):
            qa.analyze("la2", dry, (dirty,), b, dry)
        extension = a[0] + array("f", [.125])
        with self.assertRaisesRegex(RuntimeError, r"recall L stray return .*late peak 0, extension peak 0\.125"):
            qa.analyze("la2", dry, a, b, dry, recall=(extension,))
        for value in (float("nan"), float("inf"), -.9999, 0.):
            with self.subTest(value=value), self.assertRaises(qa.SignalFault):
                broken = b[0][:]
                broken[110000:110512] = array("f", [value]) * 512
                qa.analyze("la2", dry, a, (broken,), dry)
        with self.assertRaisesRegex(RuntimeError, "short"):
            qa.analyze("la2", dry, a, (b[0][:-1],), dry)
        with self.assertRaisesRegex(RuntimeError, "polarity"):
            qa.analyze("la2", dry, a, (scaled(b[0], -1),), dry)

    def test_bad_effect_cannot_mask_signal_faults_on_later_channels_or_prints(self):
        dry, _, b = prints("1176", 2)
        # A is dry, which fails the compression screen on L. R must still
        # be checked, and the error must prevent the next hardware load.
        bad_right = (dry[0], scaled(dry[1], .75))
        with self.assertRaisesRegex(qa.SignalFault, "R bypass mismatch"):
            qa.analyze("1176", dry, dry, b, bad_right, recall=b)
        with self.assertRaisesRegex(qa.SignalFault, "R source changed"):
            qa.analyze("1176", bad_right, dry, b, dry, recall=b)
        broken = b[1][:]
        broken[110000:110512] = array("f", [0.]) * 512
        for edit, recall in ((b, (b[0], broken)), ((b[0], broken), b)):
            with self.assertRaisesRegex(qa.SignalFault, "R dropout"):
                qa.analyze("1176", dry, dry, edit, dry, recall=recall)

    def test_tail_dry_and_premature_audio_are_fatal(self):
        for key in ("cs1", "realverb"):
            dry, a, b = prints(key, 2)
            a[1][65000] = .125
            with self.assertRaisesRegex(qa.SignalFault, "dry Mix residual"):
                qa.analyze(key, dry, a, b, dry)
            a[1][65000] = 0.
            b[1][17000] = .125
            with self.assertRaisesRegex(qa.SignalFault, "premature return"):
                qa.analyze(key, dry, a, b, dry)

    def test_selective_eq_not_gain(self):
        dry, a, b = prints("eqp")
        with self.assertRaisesRegex(RuntimeError, "flat insertion"):
            qa.analyze("eqp", dry, dry, b, dry)
        with self.assertRaisesRegex(RuntimeError, "bass_boost"):
            qa.analyze("eqp", dry, a, (scaled(a[0], 2),), dry)

    def test_stereo_link_errors(self):
        dry, a, b = prints("maag", 2)
        for takes in ((b[0],), b[::-1], (b[0], b[0]), (b[0], a[1])):
            with self.subTest(width=len(takes)), self.assertRaises(RuntimeError):
                qa.analyze("maag", dry, a, takes, dry)
        bleed = b[0][:]
        for i in range(1400 * 48, 1900 * 48):
            bleed[i] += .2 * b[1][i]
        with self.assertRaisesRegex(RuntimeError, "leakage"):
            qa.analyze("maag", dry, a, (bleed, b[1]), dry)

    def test_padded_simulation_with_distinct_channel_gains(self):
        dry = qa.stimulus("realverb", 2)
        a = tuple(scaled(x, gain) for x, gain in zip(dry, (.5, .25)))
        b = tuple(scaled(x, gain) + array("f", [0.]) * 512 for x, gain in zip(a, (.5, .5)))
        qa.analyze("realverb", dry, a, b, dry, recall=b, software_only=True)
        for wrong in (a, b[::-1]):
            with self.assertRaisesRegex(RuntimeError, "simulator"):
                qa.analyze("realverb", dry, a, b, dry, recall=wrong, software_only=True)
        b[1][-1] = .01
        with self.assertRaisesRegex(RuntimeError, "simulator"):
            qa.analyze("realverb", dry, a, b, dry, software_only=True)

    def test_timing_and_tail_faults(self):
        dry, a, b = prints("cs1")
        with self.assertRaisesRegex(RuntimeError, "positive delayed"):
            qa.analyze("cs1", dry, a, (scaled(b[0], -1),), dry)
        with self.assertRaisesRegex(RuntimeError, "positive delayed"):
            qa.analyze("cs1", dry, a, (array("f", [0.]) * 6000 + dry[0][:-6000],), dry)
        with self.assertRaisesRegex(RuntimeError, "sparse reverb"):
            qa.analyze("realverb", dry, a, b, dry)
        dry, a, b = prints("realverb")
        b[0][-1] = .01
        with self.assertRaisesRegex(RuntimeError, "edited L unfinished tail"):
            qa.analyze("realverb", dry, a, b, dry)
        dry, a, b = prints("realverb", 2)
        mono = array("f", (x+y for x, y in zip(*b)))
        with self.assertRaisesRegex(qa.MeasurementFailure, "collapsed wet outputs on edited") as caught:
            qa.analyze("realverb", dry, a, (mono, scaled(mono, .5)), dry, recall=b)
        correlations = caught.exception.measured["wet_correlation"]
        self.assertAlmostEqual(correlations["edited"], 1.)
        self.assertLess(abs(correlations["recall"]), .9999)


if __name__ == "__main__":
    unittest.main()
