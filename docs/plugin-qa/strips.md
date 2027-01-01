# Channel strips and equalizers

The criteria below refer to UA's DSP plug-ins. Hardware descriptions explain particular controls. They do not establish how a DAW insert behaves or give it control over Apollo's physical inputs. All boxes are open checks. Where controls are missing, record the comparison as blocked.

## What the public implementation establishes

- The [catalog](../../vst3/classics.json) and [VST3 notes](../../vst3/README.md) define selectable positions. Percentages describe travel. A position count gives no calibration in Hz, dB, Q or seconds. Check mono and stereo separately.
- [Catalog tests](../../vst3/tests/catalog.cmake) check ordinals and class pairs. [Host tests](../../vst3/tests/classic.cpp) cover parameter conversion, state and old Neve preset expansion. [Panel tests](../../console-rs/crates/plugin-ui/src/catalog_panel.rs) and [Neve tests](../../console-rs/crates/plugin-ui/tests/neve.rs) include optional installed-art checks. These tests cannot establish wet audio or hardware meter response.
- The [Twin input measurements](../../driver/twin-service/README.md#console-input-inserts) report changes at 48 kHz using 100 Hz and 1.5 kHz tones for every title here except standalone EQP, whose REC wet comparison failed while the MON recording remained dry. Pro used a combined edit. One modern Neve high-pass capture exceeded the dry stability limit. These observations cannot validate individual controls or DAW layouts.
- [ ] Compare each edit on the [VST3 pages and imported face](../../vst3/editor.cpp), host automation and preset reload. Check the [Console editor](../../console-rs/crates/plugin-ui/README.md) separately where provisioned. Verify that controls absent from the bank cannot change other parameters.
- [ ] On both Neves, standalone EQP and Helios, check the [imported power switch](../../console-rs/crates/plugin-ui/src/native_switch.rs) against VST3 aligned bypass and, separately, [physical slot bypass and resume](../../console-rs/crates/uaconsole/src/panel/inserts/editor/power.rs). These are wrapper actions. Check audio alignment, retained settings and lamp state independently. No native DSP unload or section bypass follows from the lamp.
- [ ] Capture matched reference and candidate signals with wrapper gain at unity and mix fully wet. Retain absolute levels before matching loudness. Measure EQ, polarity and gain from the returned audio.
- [ ] On each 88RS edition with the matching meter profile and panel specification installed, compare the [optional meter readings](../console-fx.md) separately. Compressor and gate values are display frames with no dB conversion. Record an unavailable reading as missing, never as zero reduction.

## Neve 88RS Legacy and 88RS

**Hardware scope.** The [48 kHz input check](../../driver/twin-service/README.md#console-input-inserts) verified one output-meter response on the newer 88RS through the CLI. The Legacy meters, gate, compressor, overload lamp, calibration and visual correspondence in both editors remain open.

Use the [UA collection manual, v20250619](https://help.uaudio.com/hc/en-us/articles/33532446950292-Neve-88RS-Channel-Strip-Collection-Manual), especially Signal Flow, Dynamics, EQ and Global Controls.

**Observed.** Legacy (`neve88legacy`, `neve88legst`) has 38 controls. Modern (`neve88`, `neve88st`) adds Level. The [five-control view](../../console-rs/crates/plugin-ui/src/neve.rs) has four gains and EQ In/Out. Extended banks start with EQ Out and offer 129 gain positions, nine frequencies per band and five Q positions per mid band. Legacy compressor Gain and Output have 33 positions each, modern 65. The physical checks covered EQ and high-pass changes. DAW response and dynamics remain open.

- [ ] Sweep high-pass 31.5–315 Hz and low-pass 7.5–18 kHz independently and together. Check 12 dB/octave slopes with EQ out. Engage EQ and measure ±20 dB gain, LF/HF shelf and high-Q combinations, LMF 120 Hz–2 kHz, HMF 800 Hz–9 kHz and HF 1.5–18 kHz. Verify mid Q 0.4–10 at nonzero gain and the zero-gain Q display. UA prints 33 Hz–440 kHz for LF. Resolve that suspect upper unit against the edition's reference before setting a limit.
- [ ] Use rising and falling ramps for gate thresholds −25 to +15 dB and −65 to −25 dB with the shift engaged. Check hysteresis up to 25 dB, minimum switching to 1:2 expansion and return to gating. Check zero to 60 dB attenuation, 500/50 µs attack and 10 ms–3 s release.
- [ ] Measure compression from unity ratio through limiting, both knees, 0–30 dB makeup and threshold ranges −10 to +20 and −30 to 0 dB. Use bursts to compare normal/fast attack (3–7/1–7 ms), 10 ms–3 s release, Auto at maximum and release into silence.
- [ ] Compare default post-dynamics EQ with Pre-Dyn. With EQ and at least one dynamics module on, SC-EQ should remove EQ from the audible path, feed both detectors and override Pre-Dyn. Repeat with each prerequisite off. Test asymmetric stereo bursts. Legacy should link automatically. Modern LINK is absent from the bank, so measure its fixed behavior.
- [ ] Test polarity and its indicator. Compare separate gate and compressor attenuation indicators against isolated bursts. Only modern has an output VU and modeled preamp overload light. Check the one-second hold separately from converter clipping. The optional [Neve meter profile](../../driver/twin-service/README.md#console-input-inserts) has software coverage for frame decoding, rendering and unavailable readings. With an authorized board, compare returned audio, the decoded frames and both editors. Check silence, sustained signal, recovery, bypass, reconnect and a stale reading separately. No detector timing or calibration is verified by simulated frames. Compare modern modeled Level (silence to +10 dB) with clean Output (±20 dB) at matched loudness. Modern input selection, mic gain (+20 to +70 dB), line gain (±15 dB) and mic pad (−20 dB) are unavailable. Unison requires a separate physical test.

## Pultec EQP-1A Legacy and Pultec-Pro Legacy

Use [UA's Pultec Legacy, EQP-1A Insertion Boost and EQ controls](https://help.uaudio.com/hc/en-us/articles/7183176266260-Pultec-Passive-EQ-Collection-Manual) and [UAD v6.1, chapter 47, pp. 475–480](https://media.uaudio.com/support/downloads/UADManual_61.pdf#page=475) for the original combined plug-in.

- [ ] **Standalone** (`eqp`, `eqpst`) exposes LF and HF Boost at 33 positions each and LF at 20/30/60/100 Hz. Measure each LF curve and identify the fixed HF selection by comparison. Legacy has no output trim. Check the approximately +1.13 dB insertion rise at flat settings. UA distinguishes EQ Out, which retains circuitry, from power bypass. Independent EQ Out is missing.
- [ ] **Pro** (`pultecpro`, `pultecprost`) combines EQP and MEQ. Check the same LF choices, HF at 3/4/5/8/10/12/16 kHz and all eleven Dip choices from 200 Hz to 7 kHz. Both boosts, Mid Dip and HM Peak each have nine positions. Sweep Dip against HM Peak to check overlap. Mid Freq selects Dip. High Peak frequency (1.5/2/3/4/5 kHz), Low Peak frequency and gain, and independent section switches are missing.
- [ ] **Both** lack LF attenuation, HF bandwidth, HF attenuation and its 5/10/20 kHz selector. Simultaneous LF boost and cut should produce a shaped response. The exposed boosts alone cannot test that interaction. Check power lamps as state indicators only.

## Helios Type 69 Legacy

Use [UA's Helios collection manual, Legacy and EQ controls](https://help.uaudio.com/hc/en-us/articles/18737805108500-Helios-Type-69-Preamp-EQ-Collection-Manual) alongside [UAD v6.1, chapter 24, pp. 277–278](https://media.uaudio.com/support/downloads/UADManual_61.pdf#page=278) for the original EQ.

- [ ] `helios` and `heliosst` expose eight mid frequencies from 700 Hz to 6 kHz, nine gain positions and Peak/Trough. Measure gain, bandwidth and the 1 dB overall loss in Trough. Both manuals indicate up to +15 dB. The older EQ manual gives 15 dB maximum cut and the collection text gives 9.9 dB. Resolve with a Legacy reference.
- [ ] Check the 10 kHz shelf against the original EQ scale. The catalog matches −6, −3, 0 and +2 through +16 dB in 2 dB steps. The collection's general −16 to +12 dB scale differs. Check phase inversion, 33 Level positions against −20 to +10 dB and LINE lamp versus wrapper bypass.
- [ ] Bass selector and gain, including the Legacy 300 Hz upper choice and fixed 50 Hz cuts, are missing. EqCut should retain circuit coloration independently of LINE but has no control here. Legacy excludes the newer preamp and Unison.

## Mäag EQ4

Use the [UA-hosted UAD-2 EQ4 manual, pp. 1–2](https://media.uaudio.com/support/manuals/dd/Maag%20EQ4%20Manual.pdf), Overall Gain and AIR BAND. This is the standard EQ4 edition.

- [ ] `maag` and `maagst` offer Sub (10 Hz), 40, 160, 650 Hz and 2.5 kHz with labels −5 to +5, and Air Gain 0–10, all in half steps. Check every artwork detent against automation. The renderer accepts missing gain step text. Establish actual gain by measurement.
- [ ] Compare Air Off with 2.5/5/10/20/40 kHz at zero and raised Air Gain. Record sample rate and measure only within the available bandwidth. Compare In/Out with wrapper bypass. Lower all five main bands equally and compare curve shape after normalizing the overall level. The software-only Level Trim is absent. Wrapper Return is a separate stage.

## UA 610-B

Use [UA's 610 collection manual](https://help.uaudio.com/hc/en-us/articles/17475989779860-UA-610-Tube-Preamp-EQ-Collection-Manual), 610-B Gain, EQ, Level, Output and Off.

- [ ] `ua610b` and `ua610bst` expose plug-in Input Gain at −10/−5/0/+5/+10 dB. Compare distortion at matched output and verify polarity by inversion. Check the 33 Output positions against clean attenuation to silence through +12 dB. Test mute separately from explicit Off and wrapper bypass. The bank lacks Off and the separate tube Level stage, limiting drive comparisons.
- [ ] Both shelves expose 0 and ±1.5/3/4.5/6/9 dB. Measure each with the other flat. At zero the band should be inactive. LO 70/100/200 Hz and HI 4.5/7/10 kHz selectors are missing. Identify fixed settings from the reference instead of assuming 610-A frequencies.
- [ ] Line/mic selection, 500 Ω/2 kΩ mic impedance and −15 dB pad are unavailable. The documented DAW control changes plug-in gain only. Verify physical gain stays unchanged and keep Unison hardware mirroring outside the DAW result.
