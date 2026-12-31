# Plug-in coverage and deviations

**No edition below has passed complete manual QA.** These are measured subsets and open gaps, not parity claims. The [acceptance criteria](README.md) also apply to every other plug-in in the [upstream inventory](../status/PLUGINS.md). Treat any unlisted title, host, rate, control, combination or model as unassessed. Add its cases before claiming support.

## Reading the evidence

- **Software** covers public source and supervised offline tests. The keyed [VST3 catalog](../../vst3/classics.json) and separate [mono 1176LN](../../vst3/control.h) define the layout and number of exposed effect parameters. Host controls such as Send, Return, blend and aligned bypass are additional. See the linked cases for missing controls and reference ranges. A class can build while held out of the installer.
- **Hardware** refers here to a Twin MkII DUO at 48 kHz. The input observations were made on earlier builds, before the current editor changes. For the 31 December 2026 measurements the same pair of low-level tones fed both LINE inputs. Input 1 used REC, Input 2 was the dry peer. The numbers are changes in their relative levels at **100 Hz / 1.5 kHz**, in dB. Blank coverage is explicit below. Other model results in the upstream pipeline remain separate.
- **Outstanding across the table** are matched UA reference measurements, full parameter and interaction sweeps, every meter's calibration and timing, automation timing, power and bypass equivalence, all preset and session transitions and all channel layouts. No stereo result can be inferred from a mono result. A host-rendered switch proves neither native DSP power semantics nor resource release.

## Current classes

| Title | Mono | Stereo | Controls | Cases and known gaps | Twin hardware observations |
|---|---|---|---:|---|---|
| UA 1176LN Legacy | `1176` | `lnst` | 5 | [Dynamics](dynamics.md) | MON and REC, two inserts in series, mono compression, bypass and recall. Stereo internal sends aligned. Details below. |
| UA 1176SE Legacy | `1176se` | `1176sest` | 5 | [Dynamics](dynamics.md) | Output −3.72 / −3.75 |
| UA 1176 Rev A | `reva` | `revast` | 5 | [Dynamics](dynamics.md) | Output −3.36 / −3.35 |
| UA 1176AE | `ae` | `aest` | 5 | [Dynamics](dynamics.md) | Output −5.46 / −5.52 |
| UA 1176LN Rev E | `reve` | — | 5 | [Dynamics](dynamics.md) | Held. Prior x4 readback problem has no qualified Twin resolution. No stereo class. |
| Teletronix LA-2 | `la2` | `la2st` | 3 | [Dynamics](dynamics.md) | Gain −3.77 / −3.76 |
| Teletronix LA-2A Gray | `gray` | `grayst` | 4 | [Dynamics](dynamics.md) | Gain −3.81 / −3.82. Also a separate mono DAW gain change. |
| Teletronix LA-2A Silver | `silver` | `silverst` | 4 | [Dynamics](dynamics.md) | Gain −2.65 / −2.64 |
| Teletronix LA-2A Legacy | `la2a` | `la2ast` | 3 | [Dynamics](dynamics.md) | Gain −1.97 / −1.96 |
| Oxford Envolution | `envolution` | `envolutionst` | 19 | [Dynamics](dynamics.md) | Return unverified |
| Oxford Inflator | `inflator` | `inflatorst` | 7 | [Dynamics](dynamics.md) | Return unverified |
| Neve 88RS | `neve88` | `neve88st` | 39 | [Strips](strips.md) | EQ low band −3.88 / −1.07. MON, REC and bypass observed after startup correction. A separate high-pass take missed the 0.6 dB dry-reference limit (0.634 dB). |
| Neve 88RS Legacy | `neve88legacy` | `neve88legst` | 38 | [Strips](strips.md) | EQ low band −3.85 / −1.23. Also high-pass and MON concurrent with DAW audio. |
| Pultec EQP-1A Legacy | `eqp` | `eqpst` | 3 | [Strips](strips.md) | Dry MON capture passed. REC wet comparison failed. Equal delay in a stopped stereo pilot does not establish stereo EQ. |
| Pultec-Pro Legacy | `pultecpro` | `pultecprost` | 7 | [Strips](strips.md) | Combined mid-frequency and dip edit −0.01 / −0.65 |
| Maag EQ4 | `maag` | `maagst` | 8 | [Strips](strips.md) | Low Mid −3.47 / −0.69 on completed take. Earlier take interrupted. |
| Helios Type 69 Legacy | `helios` | `heliosst` | 6 | [Strips](strips.md) | Level −2.19 / −2.19 |
| UA 610-B | `ua610b` | `ua610bst` | 5 | [Strips](strips.md) | Low EQ −2.97 / −0.95 |
| Ampeg SVTVR Classic | `ampeg` | `ampegst` | 10 | [Amps](amps.md) | DAW only. Return unverified |
| Raw | `raw` | `rawst` | 5 | [Amps](amps.md) | Return unverified |
| bx_subsynth | `subsynth` | `subsynthst` | 16 | [Amps](amps.md) | Return unverified |
| AKG BX 20 | `bx20` | `bx20st` | 5 | [Reverb](time-and-filters.md) | Held. Stereo startup, dry calibration and release passed in isolation. No verified wet audio or tail. |
| Moog Multimode Filter | `moog` | `moogst` | 16 | [Filters](time-and-filters.md) | Return unverified |
| Moog Multimode Filter SE | `moogse` | `moogsest` | 15 | [Filters](time-and-filters.md) | Return unverified |
| Moog Multimode Filter XL | `moogxl` | `moogxlst` | 22 | [Filters](time-and-filters.md) | Preset verification failed in a multi-insert session just after XL-family START. The original error did not identify the failing instance. Return unverified. |
| RealVerb-Pro | `realverb` | `realverbst` | 5 | [Reverb](time-and-filters.md) | DAW only. Return and tail unverified |
| CS-1 | `cs1` | `cs1st` | 4 | [Delay](time-and-filters.md) | DAW only. Return and tail unverified |

For titles without a class see the [Precision](time-and-filters.md#precision-mix-rack) and [amp](amps.md#titles-outside-the-twin-vst3-catalog) gaps. Other unlisted titles have no Twin VST3 support here. Unison, licensed UADx host execution and proprietary preset browsers are outside this integration.

## Cross-cutting limitations

- The [1176LN series test](../../vst3/README.md) compared a bypass print to the original and a reopened print to the active one over 417,792 samples. Both matched exactly. A separate gain-reduction trace stayed static at the stimulus used. Movement in another run leaves full calibration open.
- In the earlier stereo test, dry tracks feeding a dedicated bus with a disconnected Master arrived 12,288 frames late. The internal-send route through a common Master aligned both channels. A stock Ardour 9.8 run with a simulated return also checked bypass, re-open and real-time export. The 9.8 export still needs a Twin comparison.
- Two 1176 input slots in MON lowered both monitor channels while the LINE recordings stayed within 0.01 dB of one another. Bypassing either slot retained the other cut. In REC the relative cuts were 8.87 and 8.73 dB. Console recall deliberately returns to MON until printing is explicitly requested. Test this separately from DAW session recall.
- The [CLI](../console-fx.md) and Console share physical input state. Controls can be unavailable during an input reconfiguration or recording. Only provisioned titles can be inserted. The gain-reduction display reports needle travel where supplied. It cannot replace a calibrated dB reading.
- Authentic panels depend on compatible, privately imported assets. Missing artwork falls back to the built-in editor. Moog XL, RealVerb-Pro, Oxford Envolution and Oxford Inflator lack a complete imported face here. Edition-specific gaps are listed in the case sheets. Generic percentages and reduced grids do not establish original physical units or fine resolution.
- The [DAW path](../../vst3/README.md) requires real-time playback and export. Verify tails and PDC separately. Faster-than-real-time processing, independent headphone cue content, arbitrary sample rates and unlimited simultaneous instances are unsupported.
