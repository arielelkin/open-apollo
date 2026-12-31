# Reverb, delay and filter checks

These are open acceptance cases for the Apollo DSP editions. [Host parameter definitions](../../vst3/classics.json) establish selectable positions. [Return tests](../../vst3/tests/dual.cpp) can verify silence, lane reuse and a simulated tail. Neither measures the impulse response of a licensed instance. Apply the [common checks](README.md) to each layout.

## AKG BX 20

**Held on the Twin.** A [stopped stereo trial](../../driver/twin-service/README.md#bx-20-diagnosis) confirmed cold startup, dry calibration and release. A separate Ardour 9.8 run measured reverb and a predelay change. Both wet outputs carried the same samples. Verify channel separation with opposite pans before qualification. Both layouts expose Low Cut, Bass, Treble, Predelay and Decay 1. Stereo also offers Linked Pan at Center and Wide. Check the two positions and their transitions during playback and recall. Input mode, Tank, Direct, native Dry/Wet, Wet Solo, independent Link, Decay 2, channel volumes, independent pans, power and the update lamp remain outside this bank. The host blend cannot prove that the return contains only wet signal.

Use the [UA BX 20 manual](https://help.uaudio.com/hc/en-us/articles/28320595155988-AKG-BX20-Spring-Reverb-Manual), especially *Load Time*, *Automation Limitations*, *Latency*, *Dry/Wet* and *Decay*.

- After routing and release are confirmed, use left-only, right-only and dual impulses. Check A, B and A/B, mono summing, channel order, stereo separation, panning and linked changes to both channels. Check for duplicate dry audio with Direct, wet-only sends and during preset recall with Wet Solo engaged.
- Check low cut at 80 Hz, bass around 150 Hz (±8 dB), treble around 5 kHz (±4 dB), a 0–250 ms predelay with 50 ms at noon, and both decay controls from 2–4.5 s. Preserve the natural onset after compensating the host transport. Compare the energy decay in successive time and frequency windows against the reference.
- Wait for tank or decay updates before comparing. Record the lamp's busy/ready transitions and delayed response. UA discourages automation of these controls. Do not infer completion from an accepted edit. Compare the last audible tail after stop, real-time export and reopen. A removed return must never leak into a replacement. A reported infinite tail is a host policy, not a measured decay.

## RealVerb-Pro and CS-1

- [RealVerb-Pro](https://help.uaudio.com/hc/en-us/articles/33537278497428-RealVerb-Pro-Manual) exposes Wet/Dry Mix, Distance, Diffusion and LF/HF gain. In the Original mono and stereo plates, check both horizontal tracks and their vertical readout drags. Check one Diffusion marker across the full 54-point travel while the scale stays fixed. The face has no native power hit. Use host Bypass in Options. Room shapes, materials, other resonance controls, reflection levels/times, decay, additional positioning controls, morph, wet solo and full level displays remain open. Check Distance separately from mix, diffusion against echo density, frequency-selective changes and true wet-only operation. Compare independent early and late levels (−80 to 0 dB), late predelay (1–300 ms) and decay (0.10–96 s) when mapped. Check that morph restricts incompatible controls and survives recall.
- [CS-1](https://help.uaudio.com/hc/en-us/articles/35426861699220-CS-1-Channel-Strip-Manual) exposes four Delay Mod controls only. Check both polarities of Mix against a pulse, separate Output from Mix, then measure Rate and Depth on sustained material. Verify that native delay polarity is preserved even when the host blend is 100%. Mode changes, independent delays, waveform and phase, feedback, filters, module ordering and bypass, EQ, compressor, reflection controls and meters require separate implementation and checks. Do not infer the long-delay edition from this bank.

Both titles are currently DAW-only on the Twin. Measure both channel tails and make sure old audio cannot reach a new occupant of the pair.

## Moog Multimode Filter, SE and XL

Compare the exact edition in the [Moog collection manual](https://help.uaudio.com/hc/en-us/articles/33194429199764-Moog-Multimode-Filter-Collection-Manual), especially *Input Controls*, *Sequencer*, and the original filter's *Effect/Bypass* and *Power* sections.

- Original and SE have 16 and 15 mapped controls respectively. Test 2- and 4-pole slopes (12 and 24 dB/octave), all three modes, envelope speed and amount, tracking, spacing, all waveforms, LFO rate and stereo phase. Check 0 to +40 dB Drive or Gain, the original's +20 dB Boost and ±20 dB Output separately. Compare level-dependent harmonics between the original and SE. A shared board identifier does not establish a shared response.
- Native **Effect/Bypass** keeps Drive/Gain and Output active. In Free mode re-engaging the filter resets LFO phase. This switch is unavailable. Test it against Mix zero when implemented. **Power** on a supported imported face controls the host's whole-insert bypass and must never edit Mix. Test its separate off image and verify the host's dry result. Verify 0.03–25 Hz free modulation, offset through ±180° and tempo changes separately. Free/Sync switching, full tempo behavior, LEDs and exact hardware power semantics remain open.
- XL has a distinct 22-control bank on the Original filter face. Check all four slopes by cycling and by selecting the individual lamps. Verify the envelope destination lamp combinations, LP/BP/HP/Notch, smoothing, Boost, Mod A/B waves, high ranges, balance and width. Confirm Power operates host bypass and the sequencer footer accepts no edits. Sequencer and lane operations, full modulation routing and rates, native Effect/Bypass, DSP power semantics and meter displays remain open. Compare stereo output summing, tempo and sequence restart on play, loop and reopen when implemented. Tests of the original and SE do not qualify XL.

## Precision Mix Rack

UA lists [four separate DSP plug-ins](https://help.uaudio.com/hc/en-us/articles/209060646-Precision-Mix-Rack-Collection-Explained). Use the exact title, version and layout as a reference. The default installation excludes all eight classes. A [matched DAW installation](../../driver/twin-service/README.md#isolated-diagnostic-profiles) can opt into mono Delay Mod, Delay Mod L and Reflection Engine. Only DSP Mix, effect response, host bypass and release have Twin evidence for those three. The [coverage table](coverage.md) distinguishes offline checks and isolated Twin measurements. Require matching authorized profiles, repeatable on-device edits and resets, validated audio and clean release before installation. Earlier mapping did not establish reliable changes for every parameter. Treat each omitted control as unavailable. The built-in panels expose only the listed banks. There is no imported Precision face, native power switch, UA toolbar, legacy preset migration, meter feed or UA label shortcut here.

### Precision Channel Strip

Compare the [UA manual](https://help.uaudio.com/hc/en-us/articles/33536331318804-Precision-Channel-Strip-Manual) sections *Gain*, *Attack*, *Release*, *Dynamics Level* and *Output*.

- Page one offers five band gains, page two Attack, Release and Dynamics Level. For each of the 33 positions compare the readback and the actual response. Sweep each band alone and then overlapping, checking ±18 dB and the zero detent. Use input steps at 48 kHz to compare attack (0.05–100 ms), release (25–2500 ms) and dynamics output (−25 to +15 dB). Verify compression is actually engaged before timing it.
- Missing controls include individual band enables, Q (0.03–32), filters and frequency (20 Hz–20 kHz), EQ level, both section enables, threshold, ratio, Auto Gain and Dynamics Pre EQ. When mapped, check gain availability in cut modes, compare both routing orders, and measure makeup independently. Check the three-second peak holds on GR and L/R, meter source switching, overload and clearing against the reference.

### Precision Delay Mod and Delay Mod L

Use [UA's Delay Modulation manual](https://help.uaudio.com/hc/en-us/articles/33536359160212-Precision-Delay-Modulation-Manual), especially *Delay A, B*, *High Pass*, *Low Pass*, *Mix* and *Wet Solo*. Run the complete case twice. Check that the normal and long editions reject one another's states even though both use render ID 2063.

- DSP Mix and Level have five positions each. Hi Pass and Lo Pass have 17 each. Use impulses of both polarities and a swept sine. The wet signal alone should follow the high-pass and low-pass filters (12 and 6 dB/octave respectively, 20 Hz–22 kHz), including their off endpoints. Compare the output range of −25 to +15 dB. Check the dry component separately at matching gain.
- Time, mute, link, mode, recirculation, modulation rate/depth, waveform, phase and sync are unavailable. Check A/B independently, then linked, feedback polarity and stability, the 0.14 ms minimum and each mode's maximum. Compare the 1 s and 3 s limits for Dual, Crossover and Ping Pong. Both editions should stop at 125 ms in Chorus and 45 ms in Flanger. Check a change to a shorter mode, then back, for loss of the old delay. Exercise the six LFO choices and 0–30 Hz free rate before switching to tempo sync.

### Precision Reflection Engine

Use [UA's manual](https://help.uaudio.com/hc/en-us/articles/33537160710548-Precision-Reflection-Engine-Manual), especially *Predelay/Size Interaction*, *Recirculation*, *Low Pass* and *Mix*. DSP Mix and Level have five positions each, Recirc and Lo Pass have 17 each. Compare the logarithmic Mix response, −25 to +15 dB level, both signs of feedback and 6 dB/octave damping with isolated impulses. Compare individual reflection times, polarity, spectral decay and reset on each side.

Shape, Size, Predelay and Sync are unavailable. When implemented check all 19 shapes, predelay of 0–300 ms, size of 1–99 m and tempo changes. Maximize size and predelay in both orders. The shared delay budget can reduce the earlier setting.

### Common time-effect cases

- Keep host Mix at 100% while sweeping DSP Mix. Verify dry center and both wet polarities by subtraction against the reference. The displayed percentages are normalized knob positions. In Reflection Engine the final cell recalls 30310/32768, so full clockwise travel cannot select the physical endpoint. Wet Solo, stereo A/B pan, Pan Link and mono A/B gains are unavailable. Verify that Solo overrides Mix and mono has no link once implemented.
- Send left-only, right-only and dual impulses. At 48 kHz align by the declared transport delay, then measure onset, crosstalk and decay over repeated runs. Require an exact routing match. Set audio tolerances from matched reference repeatability before evaluating the candidate. Keep a second track running through bypass, release and replacement. Check quiet detection on both channels and listen for leakage into the next instance. An infinite host tail declaration gives no measured decay length.
