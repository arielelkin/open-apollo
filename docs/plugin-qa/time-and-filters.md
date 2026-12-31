# Reverb, delay and filter checks

These are open acceptance cases for the Apollo DSP editions. [Host parameter definitions](../../vst3/classics.json) establish selectable positions. [Return tests](../../vst3/tests/dual.cpp) can verify silence, lane reuse and a simulated tail. Neither measures the impulse response of a licensed instance. Apply the [common checks](README.md) to each layout.

## AKG BX 20

**Held on the Twin.** No working wet return has been established. After two failures, a [stopped stereo trial](../../driver/twin-service/README.md#bx-20-diagnosis) confirmed cold startup, dry calibration and release on a Twin MkII DUO. Its muted returns do not establish reverb, editing, wet isolation, bypass or decay. Keep both layouts out of ordinary sessions. The source definitions cover Low Cut, Bass, Treble, Predelay and Decay 1. Input mode, Tank, Direct, native Dry/Wet, Wet Solo, Link, Decay 2, channel volumes and pans, power and the update lamp remain outside this bank. The host blend cannot prove that the return contains only wet signal.

Use the [UA BX 20 manual](https://help.uaudio.com/hc/en-us/articles/28320595155988-AKG-BX20-Spring-Reverb-Manual), especially *Load Time*, *Automation Limitations*, *Latency*, *Dry/Wet* and *Decay*.

- After routing and release are confirmed, use left-only, right-only and dual impulses. Check A, B and A/B, mono summing, channel order, stereo separation, panning and linked changes to both channels. Check for duplicate dry audio with Direct, wet-only sends and during preset recall with Wet Solo engaged.
- Check low cut at 80 Hz, bass around 150 Hz (±8 dB), treble around 5 kHz (±4 dB), a 0–250 ms predelay with 50 ms at noon, and both decay controls from 2–4.5 s. Preserve the natural onset after compensating the host transport. Compare the energy decay in successive time and frequency windows against the reference.
- Wait for tank or decay updates before comparing. Record the lamp's busy/ready transitions and delayed response. UA discourages automation of these controls. Do not infer completion from an accepted edit. Compare the last audible tail after stop, real-time export and reopen. A removed return must never leak into a replacement. A reported infinite tail is a host policy, not a measured decay.

## RealVerb-Pro and CS-1

- [RealVerb-Pro](https://help.uaudio.com/hc/en-us/articles/33537278497428-RealVerb-Pro-Manual) exposes Wet/Dry Mix, Distance, Diffusion and LF/HF gain. Room shapes, materials, other resonance controls, reflection levels/times, decay, positioning, morph, wet solo and full level displays remain open. Check Distance separately from mix, diffusion against echo density, frequency-selective changes and true wet-only operation. Compare independent early and late levels (−80 to 0 dB), late predelay (1–300 ms) and decay (0.10–96 s) when mapped. Check that morph restricts incompatible controls and survives recall.
- [CS-1](https://help.uaudio.com/hc/en-us/articles/35426861699220-CS-1-Channel-Strip-Manual) exposes four Delay Mod controls only. Check both polarities of Mix against a pulse, separate Output from Mix, then measure Rate and Depth on sustained material. Verify that native delay polarity is preserved even when the host blend is 100%. Mode changes, independent delays, waveform and phase, feedback, filters, module ordering and bypass, EQ, compressor, reflection controls and meters require separate implementation and checks. Do not infer the long-delay edition from this bank.

Neither title currently has a Twin physical input insert. Use built-in controls where the imported face is incomplete. Measure both channel tails and make sure old audio cannot reach a new occupant of the pair.

## Moog Multimode Filter, SE and XL

Compare the exact edition in the [Moog collection manual](https://help.uaudio.com/hc/en-us/articles/33194429199764-Moog-Multimode-Filter-Collection-Manual), especially *Input Controls*, *Sequencer*, and the original filter's *Effect/Bypass* and *Power* sections.

- Original and SE have 16 and 15 mapped controls respectively. Test 2- and 4-pole slopes (12 and 24 dB/octave), all three modes, envelope speed and amount, tracking, spacing, all waveforms, LFO rate and stereo phase. Check 0 to +40 dB Drive or Gain, the original's +20 dB Boost and ±20 dB Output separately. Compare level-dependent harmonics between the original and SE. A shared board identifier does not establish a shared response.
- Native **Effect/Bypass** keeps Drive/Gain and Output active. In Free mode re-engaging the filter resets LFO phase. This switch is unavailable. Test it against Mix zero when implemented. **Power** on a supported imported face controls the host's whole-insert bypass and must never edit Mix. Test its separate off image and verify the host's dry result. Verify 0.03–25 Hz free modulation, offset through ±180° and tempo changes separately. Free/Sync switching, full tempo behavior, LEDs and exact hardware power semantics remain open.
- XL has a distinct 22-control bank. Check all four slopes, LP/BP/HP/Notch, smoothing, Boost, envelope destination combinations and Mod A/B waves, high ranges, balance and width. Its sequencer, lane operations, full modulation routing and rates, native bypass/power, complete artwork and meter displays are unavailable. Compare stereo output summing, tempo and sequence restart on play, loop and reopen when implemented. Tests of the original and SE do not qualify XL.

## Precision Mix Rack

These four editions have no Twin DAW or physical input class. Mapping alone has not established a repeatable DSP update on every tested parameter. Preserve independent startup and reset checks for each edition.

- [Precision Channel Strip](https://help.uaudio.com/hc/en-us/articles/33536331318804-Precision-Channel-Strip-Manual) needs EQ sweeps (20 Hz to 20 kHz and ±18 dB), dynamics, section order, peak hold, gain reduction and I/O meter switching.
- [Precision Delay Mod and L](https://help.uaudio.com/hc/en-us/articles/33536359160212-Precision-Delay-Modulation-Manual) need separate linked and unlinked times, feedback stability, mode and sync transitions. Check the 0.14 ms minimum and mode-specific maxima, including 1 s versus 3 s in Dual Delay. Preserve distinct defaults on recall.
- [Precision Reflection Engine](https://help.uaudio.com/hc/en-us/articles/33537160710548-Precision-Reflection-Engine-Manual) needs a stereo reset check, 0–300 ms free predelay, synced predelay, size (1–99 m), mix and output (−25 to +15 dB). Compare the reflection pattern on each side before and after recall.
