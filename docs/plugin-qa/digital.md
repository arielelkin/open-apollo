# Digital plug-in measurements

Use the Apollo's DAW return to check a licensed insert at 48 kHz. The [case table and analyzer](../../tools/plugin_audio.py) use the Python standard library. The [tests](../../tools/test-plugin-audio.py) exercise the measurements with artificial recordings, including deliberately damaged audio. Run `python3 tools/test-plugin-audio.py` from the repository root. This command never loads a plug-in or contacts a device.

**A measured response alone cannot establish DSP use.** For each layout record the board admission, active instance, applied parameter values, port links, reported delay and resource counts before and after each load. Require a clean release before advancing. Check the [protocol](protocol.md) and [coverage](coverage.md) first. A case definition does not authorize loading an unverified edition.

## Reproducing a case

1. Select the mono key below and a channel count of 1 or 2. Use the paired key for the stereo plug-in. Obtain the split source from `stimulus`. Its sample arrays use native float32 in L, R order. Mono uses a one-element tuple. Save each channel losslessly at 48 kHz. Use a fresh project without physical I/O, automatic normalization, fades, dither or unrelated sends.
2. Start from the factory bank. Set wrapper Send and Return to unity and Mix fully wet. Apply the fixed setup and initial setting with transport stopped. The [catalog](../../vst3/classics.json) defines the grids. The separate [mono 1176LN Legacy](../../vst3/control.h) uses the same five parameter positions as `lnst`. The catalog check verifies the chosen positions, including factory values in their nearest grid cells.
3. Print the dry source, active A, edited B and host bypass separately with compensation enabled. Save B, close the project, confirm DSP release, reopen in a fresh process and print the recalled state without another edit. Preserve the onset and silence on the original timeline. Verify the declared delay separately. Do not realign the samples by correlation.
4. Save the original recordings, hashes, host version, rate, block size, settings, automation and result privately. Use exactly the same channel order and origin for all five inputs to `analyze`. Record missing or held layouts explicitly.

```python
import json
from pathlib import Path
from tools import plugin_audio as audio

audio.validate_catalog(json.loads(Path("vst3/classics.json").read_text()))
key = "neve88legacy"
case = audio.CASES[key]
source = audio.stimulus(key, 2)
print(case.stereo, case.control, case.initial, case.edited, case.setup)

# After recording, pass split float32 arrays from the five prints.
# Read dry from the project too, so a changed source fails.
def measure(dry, initial, edited, bypassed, reopened):
    return audio.analyze(key, dry, initial, edited, bypassed,
                         recall=reopened, software_only=False)
```

A missing recall print leaves `recall_checked` false and cannot pass acceptance. Retain `MeasurementFailure.measured` for a collapsed stereo return. Its subclass `RecallMismatch` carries the same evidence when the response passes but recall exceeds a limit. A `SignalFault` indicates an invalid recording, dropout, source change or broken bypass. Stop hardware testing until the reason is known. Other rejected checks raise `RuntimeError`. Keep the first failure and investigate before retesting.

Use `software_only=True` exclusively with the synthetic transport. Initial gains are ½ left and ¼ right. The edit halves both, including after reopening. Error must stay below 10⁻⁶ at every sample. These known returns verify the host and routing. They provide no evidence for a licensed effect.

## Measurements and limits

Each original source must equal the deterministic float32 stimulus with optional zero padding. Allow different host stop times after the required duration. Reject missing channels, short takes, nonfinite samples, silence and peaks at or above 0.999 full scale. Require wrapper bypass to null below 10⁻⁶ at every original sample including silent sections. Never shift to improve the result. Reopened B must pass the same behavioral checks, including the stereo wet-output test for a delay or reverb.

For recall, compare every frame the two prints share, including overlapping frames past the specified duration. Check each extension separately against silence. Report the paired maximum absolute difference (`recall_overlap_max_error`) and the two extension peaks (`edited_padding_peak` and `recall_padding_peak`). All three must stay below 10⁻⁵. `recall_max_error` is the largest of the three. A repeatable tail can exceed the silence limit even when the paired samples match. Preserve the recordings and compare signal history and tail length before attributing an excess to lost settings. An otherwise valid response with a recall excess remains unresolved.

Tone cases last three seconds. L alone starts at 500 ms and R alone at 900 ms for 300 ms each. Both play for 500 ms at 1400 and 2100 ms. Mono uses L only. R begins at negative polarity. Cosine amplitudes per bin are 1/128 and 1/32, or 1/256 and 1/8 for dynamics, Oxford and bx_subsynth. The solo uses the lower level except for bx_subsynth. Project sine and cosine over the last 200 ms of each plateau. Record both amplitudes in dBFS and changes in dB. The usual pair is 100 and 1500 Hz on L, 110 and 1630 Hz on R. Distinct bins and the isolated passages expose swapped, summed or missing channels.

- Require a wet onset within eight samples of the isolated hit. Allow 96 for bass cuts, treble cuts and subharmonics where filtering can shift the envelope. These are onset screens. Bypass has no timing allowance.
- Check every 5 ms window at 2.5 ms spacing for a peak above 2% of the final 100 ms RMS and 10⁻⁷ full scale. Apply source frequency and applicable polarity checks to the isolated signal too. Check quiet boundaries before 450 ms and after 2800 ms. Apply the 10⁻⁴ peak limit to the last 5 ms before each subsequent burst at 900, 1400 and 2100 ms. Require solo spill and competing bins during simultaneous audio below 3% of the reference. For subharmonics use the independent upper marker for the solo spill test because the low end may be summed.
- Dynamics use 1000 Hz on L and 1070 Hz on R. Require correct polarity and more than 95% of steady-state energy in the fundamental. Reduction means quiet gain minus loud gain. A clean static gain cannot establish compression.
- A selective cut requires more than 1 dB loss at the target and more than 1 dB additional loss relative to the other bin at both levels. Reverse both signs for boost. The 1 dB screen exceeds the 0.6 dB stability budget. It does not specify a manufacturer's curve.

## Controlled comparisons

Numbers below are **raw host positions**. Setup stays constant through A and B. The table links the manual sections that motivate each comparison. Quantitative limits are preselected engineering screens unless a separate reference is named. Recheck every edition and width independently.

| Mono and paired keys | Setup and A → B | Required observation and source |
|---|---|---|
| `1176` / `lnst`, `1176se` / `1176sest` | Lower Output to 8192 before raising Input to 28672. Output 8192 → 4096 | At least 1 dB reduction in both states. Output drops 7.5 ± 1 dB at each level. [1176 Controls](https://help.uaudio.com/hc/en-us/articles/4419447352980-UA-1176-Classic-Limiter-Collection-Manual). The LN step is a hypothesis for SE. |
| `reva` / `revast`, `ae` / `aest` | Output 16384. Input 4424 or 3769 → 12288 | Quiet gain rises over 1 dB and rises over 1 dB more than loud gain. B reduction at least 1 dB. Keep each [1176 edition's](https://help.uaudio.com/hc/en-us/articles/4419447352980-UA-1176-Classic-Limiter-Collection-Manual) factory ratio. |
| `la2` / `la2st`, `gray` / `grayst`, `silver` / `silverst`, `la2a` / `la2ast` | Peak Reduction 11005, 7602, 9092 or 11468 respectively → 24576 | Loud gain drops over 1 dB and drops over 1 dB more than quiet gain. B reduction at least 1 dB. [Leveler controls](https://help.uaudio.com/hc/en-us/articles/4419496124180-Teletronix-LA-2A-Leveler-Collection-Manual). |
| `neve88` / `neve88st`, `neve88legacy` / `neve88legst` | EQ In, LF 16384 → 8192 | Selective low cut using [88RS EQ](https://help.uaudio.com/hc/en-us/articles/33532446950292-Neve-88RS-Channel-Strip-Collection-Manual). |
| `eqp` / `eqpst` | Factory 100 Hz, LF Boost 0 → 16384 | A insertion +1.13 ± 0.6 dB at both bins, then selective low boost. [Insertion Boost and LF Boost](https://help.uaudio.com/hc/en-us/articles/7183176266260-Pultec-Passive-EQ-Collection-Manual). |
| `pultecpro` / `pultecprost` | Mid Freq 5 (1.5 kHz), Mid Dip 0 → 16384 | Selective upper cut. [Dip controls](https://help.uaudio.com/hc/en-us/articles/7183176266260-Pultec-Passive-EQ-Collection-Manual) and [combined Legacy edition, chapter 47](https://media.uaudio.com/support/downloads/UADManual_61.pdf#page=475). |
| `maag` / `maagst` | Low Mid 10 → 4 | Selective low cut. [EQ4 pp. 1–2](https://media.uaudio.com/support/manuals/dd/Maag%20EQ4%20Manual.pdf). |
| `helios` / `heliosst` | Level 21846 → 19456 | Both bins drop 2.19 ± 1 dB, difference below 0.6 dB. The [Legacy Level](https://media.uaudio.com/support/downloads/UADManual_61.pdf#page=278) limit is an engineering check for this step. |
| `ua610b` / `ua610bst` | Low 5 → 3 (0 to −3 dB) | Selective low cut. [610-B EQ](https://help.uaudio.com/hc/en-us/articles/17475989779860-UA-610-Tube-Preamp-EQ-Collection-Manual). |
| `ampeg` / `ampegst` | Bass 5000 → 0 | Selective low cut using 40/1000 Hz and 50/1070 Hz. [Classic Bass, pp. 3–8](https://media.uaudio.com/support/manuals/dd/Ampeg%20SVTVR%20Classic%20Manual.pdf). |
| `raw` / `rawst` | Filter 0 → 32768 | Selective treble cut using 100/4000 Hz and 110/4130 Hz. [Raw Filter](https://help.uaudio.com/hc/en-us/articles/33537175596564-Raw-Distortion-Manual). |
| `moog` / `moogst`, `moogse` / `moogsest`, `moogxl` / `moogxlst` | Factory low-pass mode, Cutoff 32768 → 16384 | Same treble-cut screen as Raw. [Moog filter controls](https://help.uaudio.com/hc/en-us/articles/33194429199764-Moog-Multimode-Filter-Collection-Manual). Observe any XL hardware hold. |
| `subsynth` / `subsynthst` | First band 0 → 10000 | Isolated 60 and 70 Hz inputs with 1000 and 1070 Hz markers. Octave below at 30 and 35 Hz must exceed −60 dBFS and rise over 6 dB. [Band controls, pp. 4–10](https://media.uaudio.com/support/manuals/dd/bx_subsynth%20Manual.pdf). |
| `envolution` / `envolutionst` | Transient 16384 → 8192 | At the dynamics frequencies, the loud hit's first 20 ms RMS relative to steady RMS falls over 1 dB. Steady change below 1 dB in magnitude. [Transient section](https://media.uaudio.com/support/manuals/dd/Oxford%20Envolution%20Manual.pdf). |
| `inflator` / `inflatorst` | IN, Clip on, Split off. Effect 0 → 32768 | At the dynamics frequencies, quiet lift over 0.5 dB. Combined harmonics 2–5 relative to the loud fundamental exceed −80 dBc and rise over 6 dB. [Effect and Curve](https://media.uaudio.com/support/manuals/dd/Oxford%20Inflator%20Manual.pdf). |
| `cs1` / `cs1st` | Depth 0, Delay Mod Mix 16384 → 32768 | Dry center then positive delayed response. [DM-1 L-R Delay and Wet/Dry Mix](https://help.uaudio.com/hc/en-us/articles/35426861699220-CS-1-Channel-Strip-Manual). |
| `realverb` / `realverbst` | Wet/Dry Mix 0 → 32768 | Dry then distributed decaying energy. [Positioning and Wet/Dry Mix](https://help.uaudio.com/hc/en-us/articles/33537278497428-RealVerb-Pro-Manual). |

## Delay and reverb

Use six seconds with a +⅛ L impulse at 0.5 s, a −⅛ R impulse at 1.5 s and both together at 2.5 s with R reduced to −1/16. In mono, play L alone. A must null with a positive scaled dry reference below 10⁻⁴. B must suppress the direct sample by over 20 dB and produce a peak above 10⁻⁴ in the next 900 ms. Inspect the isolated and joint events. Report opposite-side response separately because crossfeed can be intentional. Reject proportional stereo wet outputs with absolute correlation of 0.9999 or higher in either B or reopened B. Record both correlations when both prints were checked.

- CS-1 needs at least three samples above 1% of peak, the first after the input within 300 ms, and a largest tap matching the input polarity. Reject direct dry leakage at the other input’s isolated hit too. Depth is zero for this recall check to remove modulation as a source of variance. The 300 ms ceiling comes from the DM-1 delay mode. The mode itself has no binding.
- RealVerb-Pro needs at least 100 samples above 1% spread over at least 100 ms. At 1.5–2 seconds after the last impulse RMS must fall below one quarter of the first half-second RMS.
- Record the last crossing above −60 dB relative to the last response peak. Require it before 3.25 seconds after the last hit and a final 250 ms below 10⁻⁴ full scale. A longer decay needs a longer capture and reference review. This test cannot establish maximum tail length or prove release.

## Diagnosing a failed return

- **No activation.** Never count a rejected timing pilot as a zero-frame delay. Record which channel failed, each marker's signed projection, correlation and candidate lag when available, and whether the instance was released. Noise alone can produce a nonzero candidate lag. Require both markers to pass the original checks. A host edit after activation cannot correct this stage.
- **Different recalled waveform.** Compare like playback histories. For the Legacy 1176 cases, configure the initial state, then edit and print B before playing any other audio. Print recalled B first after reopening. Keep the warm repeat separate. A match between the two fresh loads leaves any difference on the warm repeat visible.
- **Clipped wet print.** Preserve the failed print. Check dry, bypass, initial, edited and recalled peaks separately. For bx_subsynth, a clean octave in the quieter passage can help identify the effect. It cannot replace an unclipped solo measurement. The [first band](https://media.uaudio.com/support/manuals/dd/bx_subsynth%20Manual.pdf#page=5) responds to both 60 and 70 Hz. Label a lower-drive comparison as a diagnostic and retain the original stress result.
- **Quiet-window failure.** Record the peak and its sample offset from the next edge. Compare both polarities and inspect the first few samples around that edge, the end of the intended recording and the padding separately. Distinguish a repeatable response to a sharp edge from leakage or an alignment error before changing the implementation. Keep the failed score while investigating.

For repeated 100 ms tones at 48 kHz, first confirm the dry and bypass tracks match the source, including zero padding. Locate the largest absolute first difference within 64 frames of each start. For the stop, subtract the preceding 4,800-frame period before locating the jump. Compare first differences of the final 32 samples before the start with those of the corresponding residual before the stop. A strong negative correlation is consistent with a response to opposing transitions. Keep the original gain, alignment, signal and quiet-window limits.

## Remaining work

These measurements do not establish detector timing, all ratio and mode combinations, exact slopes or distortion spectra, stereo link laws, every preset or automation trajectory, calibrated meters, native section bypass, DSP suspension, physical monitoring, live export, or behavior under concurrent load. Use the full [dynamics](dynamics.md), [strip](strips.md), [amp](amps.md) and [time effect](time-and-filters.md) sheets for those gaps. Repeat with the same licensed edition, host settings and signals before treating numerical differences as implementation defects.
