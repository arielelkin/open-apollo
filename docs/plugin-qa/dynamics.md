# Dynamics plug-in checks

These are **open checks** against the named software editions. Vintage units explain some design choices. The reference for a licensed Apollo DSP return is the matching UAD plug-in, version and channel layout. No live comparisons were run for this review.

## Reading the public evidence

- The [catalog](../../vst3/classics.json) and [mono 1176LN definition](../../vst3/control.h) specify positions. Quantization reserves the nearest grid cell for the exact factory value. The [VST3 controller](../../vst3/plugin.cpp) reports continuous catalog controls as percentages here. Record actual reference readouts at the ends, midpoint, default and adjacent cells before assigning physical units.
- Check every available mono and stereo class separately. Compare host automation, [built-in pages and imported faces](../../vst3/editor.cpp), then save and reopen. Check both channels with unequal inputs. Keep wrapper Send and Return at unity, Mix fully wet and Bypass off when measuring the effect. Test those wrapper controls separately from a plug-in's own mix, bypass or DSP power.
- [Catalog tests](../../vst3/tests/catalog.cmake) check ordinals and pairs. [Class tests](../../vst3/tests/classic.cpp) exercise host behavior. The [catalog panel tests](../../console-rs/crates/plugin-ui/src/catalog_panel.rs) include an ignored, asset-dependent FET frame test. These cannot establish an audio response. The [reported Twin sessions](../../vst3/README.md) include mono LN Legacy and a Gray Gain edit. Keep those observations scoped to the tested paths.

## UA 1176

Use UA's [1176 Classic Limiter Collection Manual](https://help.uaudio.com/hc/en-us/articles/4419447352980-UA-1176-Classic-Limiter-Collection-Manual), 2 April 2025, model descriptions and 1176 Controls.

| Edition | Public VST3 surface | Check against the reference |
| --- | --- | --- |
| LN Legacy | `1176`, `lnst`. Four 513-position dials, 4:1, 8:1, 12:1, 20:1 and ALL. Mono host shows −48 to 0 for I/O and 1–7 for timing. | Compare the mono panel's −∞ endpoint with host zero position and measured signal. UA's I/O markings do not guarantee calibrated gain or silence. |
| SE Legacy | `1176se`, `1176sest`. Same grid and ratios. | Compare nominal and high drive separately. UA describes a lower-DSP algorithm that can diverge from LN at extremes. Neither Legacy edition calls for other multi-button combinations. |
| Rev A | `reva`, `revast`. 33 positions each for I/O, five each for Attack and Release. None, four standard ratios and six pairs. | UA's Attack OFF click leaves amplifiers active like None. No dedicated Attack OFF action in the bank. Verify None with gain changes and compare against full bypass. |
| AE | `ae`, `aest`. Same grid, singles 2:1, 4:1, 8:1, 20:1 plus None and six pairs. | Verify fixed 10 ms SLO at minimum Attack against the next cell. No named SLO step establishes that mapping. |
| LN Rev E | `reve` has the Rev A grid and labels. [Excluded from live use](../../vst3/README.md), no stereo catalog entry. | The first Twin trial matched before START. Two words changed afterward and prevented activation. Require matching block size and reciprocal in two stable post-start reads and after every edit. Capture the actual pair before inferring which block size is in use. Check gain reduction, ratio recall and the missing Attack OFF gesture. |

- [ ] Sweep Input on stepped tones, then change Output at constant drive. Expect more reduction with more Input and stable reduction with Output. Use bursts after silence and sustained signals to compare clockwise-fast Attack (nominal 20–800 µs) and Release (50–1100 ms). Record model, ratio and signal history.
- [ ] Compare all ratio choices with UA's shift-click behavior. The imported catalog editor adds a row of choices. UA engages intervening buttons too. Verify that 4+20 on A/E and 2+20 on AE actually recall and sound like ALL, including the unusual multi-button GR indication.
- [ ] A, AE and E lack dedicated Headroom (4–28 dB in 4 dB steps, default 16), Mix (0–100%, default wet) and detector tilt (3 dB/octave). These are software additions absent on Legacy and the original hardware. Check reference defaults and flag comparisons that need unavailable settings.
- [ ] Compare GR and +4/+8 output VU modes and OFF. Only mono LN publishes a GR needle here. Check loss of readings and recovery. Supported imported OFF/GR buttons switch aligned bypass. They do not demonstrate output metering or DSP release.

## Teletronix levelers

Use UA's [LA-2A Leveler Collection Manual](https://help.uaudio.com/hc/en-us/articles/4419496124180-Teletronix-LA-2A-Leveler-Collection-Manual), 5 November 2025, model descriptions, Reference Level and LA-2A Controls.

| Edition | Public bank, 513 positions per dial | Reference distinction to verify |
| --- | --- | --- |
| Legacy `la2a`, `la2ast` | Peak Reduction, Gain, Compress/Limit | No Emphasis expected. Keep first-generation presets separate. |
| Gray `gray`, `grayst` | Adds Emphasis to those controls | Medium response |
| Silver `silver`, `silverst` | Same controls as Gray, different defaults | Faster response |
| LA-2 `la2`, `la2st` | Peak Reduction, Gain, Emphasis | Slowest response, fixed Limit. UA added Emphasis to this model. The documented LA-2 Mix (0–100%, default wet) has no dedicated binding. |

- [ ] Sweep Peak Reduction (threshold 0 to −40 dB) independently of Gain (up to +40 dB). Panel 0–100 markings are arbitrary. Minimum reduction should retain amplifier behavior. Compare Compress and Limit on level ramps at two frequencies. Approximate 3:1 and limiting behavior vary with frequency and level.
- [ ] Compare matched bursts and sustained tones after consistent recovery intervals. Measure the multi-stage decay. Test Emphasis fully clockwise (flat default) then counterclockwise for less low-frequency triggering. Separate detector effects from changes to the audio spectrum at minimum reduction.
- [ ] Compare reference GR and +4/+10 output VU readings and Power. The catalog VST3 path has no live VU selector or needle. Check aligned bypass separately from the reference Power switch and any DSP usage change.

## Sonnox Oxford Envolution

Use the UA-hosted [Oxford Envolution guide](https://media.uaudio.com/support/manuals/dd/Oxford%20Envolution%20Manual.pdf), 26-page edition, overview figure and §§2–9. `envolution` and `envolutionst` expose 19 controls, with 65 positions per continuous control. Both Oxford mono entries carry `live_only`. Original shows both Tilt banks together. Eleven Focus strips, eight page backgrounds and four display-selection strips remain deferred. Live scope and meter feeds are unavailable in these host editors.

- [ ] Calibrate Transient (−24 to +24 dB), Sustain (−48 to +24 dB) and Output (−24 to +12 dB) independently. Verify each neutral point. Alternate loud and quiet hits with tails, bypass each section separately, then vary Sensitivity and each Attack, Hold and Release. Timing is adaptive. Sustain Release returns toward unity on a new hit.
- [ ] Check each Tilt at −100%, zero and +100% with low and high bursts. Compare the exposed 6 and 12 dB/octave choices with the installed edition. The guide identifies 6 as default. Focus band-pass and notch controls are absent.
- [ ] Compare master Mix at dry, half and wet. Compare DIFF with the aligned difference between input and processed signal. Changing Warmth should leave DIFF unchanged. In normal mode test peak handling with Warmth at 100%. Record reference envelope traces, freeze and bar sync as missing display functions.
- [ ] In Original, check the Transient and Sustain masks separately and together at dry Mix. Check the global Power frame and overlay through host bypass. Confirm the inactive page and Focus regions send no edit.

## Sonnox Oxford Inflator

Use the UA-hosted [Oxford Inflator User Guide](https://media.uaudio.com/support/manuals/dd/Oxford%20Inflator%20Manual.pdf), 16-page edition, §§2–3. `inflator` and `inflatorst` expose seven controls, with 257 positions per fader. Both editor appearances report normalized values. Verify the Input and Output limits and Curve scale against the same edition. The input meter's upper scale is not a fader limit.

- [ ] Start with Clip 0dB on, Band Split off and IN active. Sweep Effect from 0 to 100% and compare Curve extremes at matched output loudness. Compare IN/OUT with wrapper bypass while trims differ from unity.
- [ ] Increase drive through full scale with output attenuated. Compare the 0 dB input ceiling with Clip on and the additional drive range up to +6 dBr with Clip off. Compare full-band and three-band processing on a bass-heavy transient. Check for higher output peaks with Band Split.
- [ ] Compare input drive, average effect activity and channel output meters, including overload hold (2 s, 5 s or indefinite). These displays and hold settings are absent from the VST3 bank and pages. Log host overs separately because the thresholds may differ.
- [ ] In Original, toggle Effect IN/OUT and global Power in both orders. Verify each switch follows its own state and redraws its own mask. The Power edit must target host bypass. Confirm the fader positions survive both changes.
