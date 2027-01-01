# Plug-in coverage and deviations

**No edition below has passed complete manual QA.** These are measured subsets and open gaps, not parity claims. The [acceptance criteria](README.md) also apply to every other plug-in in the [upstream inventory](../status/PLUGINS.md). Treat any unlisted title, host, rate, control, combination or model as unassessed. Add its cases before claiming support.

## Reading the evidence

- **Software** covers public source and supervised offline tests. The keyed [VST3 catalog](../../vst3/classics.json) and separate [mono 1176LN](../../vst3/control.h) define the layout and number of exposed effect parameters. Host controls such as Send, Return, blend and aligned bypass are additional. See the linked cases for missing controls and reference ranges. A class can build while held out of the installer.
- **Hardware** refers here to a Twin MkII DUO at 48 kHz. The input observations were made on earlier builds, before the current editor changes. For the 31 December 2026 LINE measurements the same pair of low-level tones fed both inputs. Input 1 used REC, Input 2 was the dry peer. The numbers are changes in their relative levels at **100 Hz / 1.5 kHz**, in dB. Blank coverage is explicit below. Other model results in the upstream pipeline remain separate.
- **Outstanding across the table** are matched UA reference measurements, full parameter and interaction sweeps, every meter's calibration and timing, automation timing, power and bypass equivalence, all preset and session transitions and all channel layouts. No stereo result can be inferred from a mono result. A host-rendered switch proves neither native DSP power semantics nor resource release.

## Digital acceptance on one Twin MkII DUO, 1 January 2027

**14 of 50 installed layouts passed the selected digital checks.** Ardour 9.8 ran the layouts sequentially, with one insert at a time at 48 kHz and 512-frame blocks. The [digital procedure](digital.md) used compensated internal track recordings, a saved project and a fresh instance on reopen. Each title below covers mono and stereo unless specified. The counts exclude the 11 additional classes outside this installation. Each layout appears once by test outcome. A failed layout may also be restricted from further use.

These application and digital results apply to the installed `fe8898a` editor release with the `5076a61` service and PCM helper. The simulations used the same installed Console and VST3 binaries. Later source changes and the separate diagnostic helper have no hardware credit from this run.

- **14 passed.** 1176LN Legacy, 1176SE Legacy, LA-2A Legacy, Neve 88RS Legacy, Mäag EQ4, Oxford Envolution and Oxford Inflator passed the selected control, return, timing, bypass, recall and release checks.
- **19 failed after playback.** Rev A, 1176AE, LA-2, LA-2A Gray and Silver, Neve 88RS, Pultec EQP-1A Legacy, Pultec-Pro Legacy and Helios Type 69 Legacy exceeded the quiet-window limit before a tone edge. Gray and Silver also exceeded the late limit. The mono bx_subsynth edited and recalled prints clipped.
- **5 failed before playback.** CS-1 stereo timed out on a DSP read after START and required power-off recovery. UA 610-B, Ampeg, Raw and Moog Multimode Filter failed mono return calibration and released without activating.
- **12 held without an attempt in this sweep.** The opposite widths of those five startup failures and stereo bx_subsynth await diagnosis. RealVerb-Pro shares modules with CS-1. Moog SE shares the Moog render ID and initial filter setting. The two XL layouts remain on hold after an earlier preset mismatch in a separate multi-insert session. None of these holds establishes failure on the untested layout.

Host bypass reproduced the source exactly on all 33 layouts with completed prints. The reported 12,288 frames describe insert compensation. They do not measure analog round-trip latency. The four Legacy 1176 passes apply to matching first-play history. Playing B first on both loads gave zero measured recall error. Earlier warm versus cold comparisons exceeded the recall limit with differences up to 0.000834 full scale. Those results remain on record. Repeating B on the same mono 1176LN Legacy changed the waveform by up to 0.00099. Only that layout had a separate audible Output automation check.

**[Oxford measurements](digital.md).** Lowering Envolution Transient from 16384 to 8192 reduced the loud tone’s first 20 ms RMS relative to its sustained level by 9.00–9.01 dB. The sustained level was essentially unchanged. Raising Inflator Effect from 0 to 32768 lifted the quiet and loud tones by 3.52 and 3.46 dB respectively. The loud tone’s combined second through fifth harmonics rose from between −132.4 and −131.1 dBc to −54.4 dBc. Both effects gave zero onset offset and reproduced the edited print exactly after reopening on all tested channels. All eight instances released. Each layout had one edited play before saving and one after reopening. Repeated plays of the same setting within an instance remain untested for these titles.

**Separate CS-1 startup diagnostic, excluded from the count.** A temporary build completed one cold stereo load on Virtual 1/2. With Ardour stopped, the calibration markers returned at 3,825 frames on both lanes. The DSP pools and resident module set returned to baseline on release. The failed run on the installed build followed two 1176 retirements. The initialization handler, generated plan, read spans and load history all differed, leaving the cause open. The original service was restored. Both widths of CS-1 and RealVerb-Pro remain restricted. This diagnostic tested no program audio, parameter changes, bypass or recall.

On the 18 layouts with early signal, the largest local jump fell on the intended sample at all 243 [tone starts and all 243 stops](digital.md#diagnosing-a-failed-return) in the wet channels. The preceding oscillation reversed at the end of each burst. This suggests pre-ringing and argues against a constant timing offset. On all 27 Envolution starts, the preceding 192 frames were silent despite a nominal 22-sample effect delay. Delay alone cannot explain the earlier signal. The quiet-window failures stand. A matched reference from UA's own host would help establish whether that response is expected.

**Software evidence.** The installed VST3s passed all 50 layout checks in Ardour against deterministic simulated returns. The installed Console passed representative edits and owner resets on 22 input editors using a simulated device. A visual sweep checked 1176LN needle movement, stale sample expiry and recovery. Hardware meter calibration, full manual behavior, simultaneous loads and real-time file export remain outside these results.

## Current classes

| Title | Mono | Stereo | Controls | Cases and known gaps | Twin hardware observations |
|---|---|---|---:|---|---|
| UA 1176LN Legacy | `1176` | `lnst` | 5 | [Dynamics](dynamics.md) | MON and REC, two inserts in series, mono compression, bypass and recall. Stereo internal sends aligned. Details below. |
| UA 1176SE Legacy | `1176se` | `1176sest` | 5 | [Dynamics](dynamics.md) | Output −3.72 / −3.75 |
| UA 1176 Rev A | `reva` | `revast` | 5 | [Dynamics](dynamics.md) | Output −3.36 / −3.35 |
| UA 1176AE | `ae` | `aest` | 5 | [Dynamics](dynamics.md) | Output −5.46 / −5.52 |
| UA 1176LN Rev E | `reve` | — | 5 | [Dynamics](dynamics.md) | Held. Twin readback mismatch after START, before audio. No stereo class. |
| Teletronix LA-2 | `la2` | `la2st` | 3 | [Dynamics](dynamics.md) | Gain −3.77 / −3.76 |
| Teletronix LA-2A Gray | `gray` | `grayst` | 4 | [Dynamics](dynamics.md) | Gain −3.81 / −3.82. Also a separate mono DAW gain change. |
| Teletronix LA-2A Silver | `silver` | `silverst` | 4 | [Dynamics](dynamics.md) | Gain −2.65 / −2.64 |
| Teletronix LA-2A Legacy | `la2a` | `la2ast` | 3 | [Dynamics](dynamics.md) | Gain −1.97 / −1.96 |
| Oxford Envolution | `envolution` | `envolutionst` | 19 | [Dynamics](dynamics.md) | DAW mono and stereo Transient response, host bypass and recall measured. |
| Oxford Inflator | `inflator` | `inflatorst` | 7 | [Dynamics](dynamics.md) | DAW mono and stereo Effect response, host bypass and recall measured. |
| Neve 88RS | `neve88` | `neve88st` | 39 | [Strips](strips.md) | EQ low band −3.88 / −1.07. MON, REC and bypass observed after startup correction. A separate high-pass take missed the 0.6 dB dry-reference limit (0.634 dB). |
| Neve 88RS Legacy | `neve88legacy` | `neve88legst` | 38 | [Strips](strips.md) | EQ low band −3.85 / −1.23. Also high-pass and MON concurrent with DAW audio. |
| Pultec EQP-1A Legacy | `eqp` | `eqpst` | 3 | [Strips](strips.md) | Dry MON capture passed. REC wet comparison failed. Equal delay in a stopped stereo pilot does not establish stereo EQ. |
| Pultec-Pro Legacy | `pultecpro` | `pultecprost` | 7 | [Strips](strips.md) | Combined mid-frequency and dip edit −0.01 / −0.65 |
| Maag EQ4 | `maag` | `maagst` | 8 | [Strips](strips.md) | Low Mid −3.47 / −0.69 on completed take. Earlier take interrupted. |
| Helios Type 69 Legacy | `helios` | `heliosst` | 6 | [Strips](strips.md) | Level −2.19 / −2.19 |
| UA 610-B | `ua610b` | `ua610bst` | 5 | [Strips](strips.md) | Input Low EQ −2.97 / −0.95. Mono DAW calibration failed. Stereo held. |
| Ampeg SVTVR Classic | `ampeg` | `ampegst` | 10 | [Amps](amps.md) | DAW only. Mono calibration failed. Stereo held. |
| Raw | `raw` | `rawst` | 5 | [Amps](amps.md) | Mono calibration failed. Stereo held. |
| bx_subsynth | `subsynth` | `subsynthst` | 16 | [Amps](amps.md) | Mono octave response measured in the quiet passage. Louder edited and recalled returns clipped. Stereo held. |
| AKG BX 20 | `bx20` | — | 5 | [Reverb](time-and-filters.md) | Held. No validated mono response. |
| AKG BX 20 | — | `bx20st` | 6 | [Reverb](time-and-filters.md) | Held. Spring response, predelay, aligned bypass and release measured at center. Identical wet outputs. Wide and stereo recall unverified. |
| Moog Multimode Filter | `moog` | `moogst` | 16 | [Filters](time-and-filters.md) | Mono calibration failed. Stereo held. |
| Moog Multimode Filter SE | `moogse` | `moogsest` | 15 | [Filters](time-and-filters.md) | Both widths held. No failure established on SE. |
| Moog Multimode Filter XL | `moogxl` | `moogxlst` | 22 | [Filters](time-and-filters.md) | Preset verification failed in a multi-insert session just after XL-family START. The original error did not identify the failing instance. Return unverified. |
| RealVerb-Pro | `realverb` | `realverbst` | 5 | [Reverb](time-and-filters.md) | DAW only. Return and tail unverified |
| CS-1 | `cs1` | `cs1st` | 4 | [Delay](time-and-filters.md) | DAW only. Stereo failed before playback. Mono held without an attempt. A separate build passed one stopped stereo load, calibration and release. Audio and tail unverified. |
| Precision Channel Strip | `pchannel` | `pchannelst` | 8 | [Strip](time-and-filters.md#precision-channel-strip) | Held. LF1 Gain read back but the two mono audio prints matched. Timing unverified. |
| Precision Delay Mod | `pdelay` | `pdelayst` | 4 | [Delay](time-and-filters.md#precision-delay-mod-and-delay-mod-l) | Mono Mix, delayed response, aligned bypass and release measured. Stereo and full tail open. |
| Precision Delay Mod L | `pdelayl` | `pdelaylst` | 4 | [Long delay](time-and-filters.md#precision-delay-mod-and-delay-mod-l) | Mono Mix, long delays, aligned bypass and release measured. Stereo and full tail open. |
| Precision Reflection Engine | `preflect` | `preflectst` | 4 | [Ambience](time-and-filters.md#precision-reflection-engine) | Mono Mix, reflections, aligned bypass and release measured. Stereo and decay open. |

For amps without a class see the [remaining titles](amps.md#titles-outside-the-twin-vst3-catalog). Other unlisted titles have no Twin VST3 support here. Unison, licensed UADx host execution and proprietary preset browsers are outside this integration.

## Original editor coverage

All 25 titles in the local panel inventory have Original adapters in the VST3 and Console editor code. The local import recipes cover complete raw-spec sprite sets for 24 titles. Oxford Envolution displays the exposed 19 controls with 23 raw-spec sprites deferred. The deferred set contains 11 Focus strips, eight page backgrounds and four display-selection strips. Compatible specs and artwork are required for Original. The importer takes artwork from the owner's DLLs, including sprites resized or derived from that source. The adapters draw runtime labels and readouts.

- **Moog Multimode Filter XL** The main filter face binds 22 controls, including slope and envelope destination lamps. The sequencer footer is inactive. Power uses host bypass.
- **Oxford Envolution** Transient and Sustain Tilt and slope controls are both visible. Section bypass, Mix and global host bypass drive distinct visual states. Live meter and scope feeds remain unavailable.
- **Oxford Inflator** Four faders and three effect switches retain the seven-control bank. Effect IN/OUT and global host bypass use separate overlays. The shared input and VST3 adapters have no live meter feed.
- **RealVerb-Pro** Uses separate mono and stereo plates for five controls. Mix and Distance have horizontal sliders and draggable readouts. Diffusion moves one marker along the original scale. RealVerb-Pro has no native power hit and is DAW-only.

Both editor paths place **Appearance** in the **Options** area below the face. The same host bank backs **Original** and **Open Apollo**. The [isolated checks](README.md#running-the-checks) cover both layouts, private import and fallback, hit routing, controls and visual states. The hardware observations in this record predate these editor changes.

## DSP changes after the isolated trials

The following changes need fresh audio checks on the Twin. Keep the failed results below as the baseline.

- **BX 20 stereo** adds a two-position Linked Pan control. The original setter changes the four output matrix coefficients together. Older states load at Center. Repeat the isolated impulses at Wide, verify a distinct response on each side, then reopen and repeat without resending the edit.
- **1176LN Rev E** now identifies the two changing words as block size and its reciprocal. The mapped setup uses 64 frames. The alternative 32-frame value comes from the synchronous path and is a hypothesis. Confirm both raw words after START before counting a single audio test.
- **Precision Channel Strip** now runs all five EQ initializers and restores EQ In. Offline readback changes from the bypass route to the active one. Repeat the same LF1 Gain comparison, including the dry bypass print.
- **The three mono Precision time effects** can be enrolled together for DAW discovery in a [matching opt-in installation](../../driver/twin-service/README.md#isolated-diagnostic-profiles). Only one runs at a time. Enrollment does not extend the Mix measurements to other controls or to Console input strips.

## Precision software checks, 31 December 2026

**Software pass for the exposed host subset.** The Precision changes on base `36d93f8` passed 13 isolated Linux Release tests with the built-in editor and VST3 SDK 3.8.1 build 84. Repeat the [offline build](README.md#running-the-checks) and select the catalog, eight processor and four synthetic stereo desktop tests with the following command.

```sh
ctest --test-dir build-vst3 --output-on-failure --no-tests=error \
  -R '^(classic-identities|(processor|desktop)-p(channel|delay|delayl|reflect)(st)?)$'
```

- [Processor tests](../../vst3/tests/classic.cpp) used 48 kHz, 256-frame blocks, independent channel data, automation and saved state. They checked class identity, mono/stereo arrangement, all 32,769 raw inputs per control against the exact grid including factory exceptions, readback text at cell boundaries and padded wire messages. Each editor page had to redraw a changed column pixel-for-pixel at 50%, 100% and 150%. The initial test reused an edited value across scales. Resetting the test fixture before each comparison corrected five failures.
- All four additional state rejection checks passed. To repeat them, run the Release `oa-<key>-test` executable with the full paths to its bundle and the other delay bundle, followed by the other key in uppercase. Test `pdelay` against `pdelayl` in both orders, then repeat with both stereo keys. Each must reject the other edition's state.
- [Stereo owner tests](../../vst3/tests/dual.cpp) exercised paired routing with two neighboring mono tracks and synthetic returns. The time effects had to restart the half-second quiet interval after a right-only reflection. Stereo Precision remains software-only. The isolated mono tests below do not qualify physical input processing.

## Isolated DAW results, 31 December 2026

On a Twin MkII DUO at 48 kHz, Ardour 9.8 ran one insert at a time with all analog ports disconnected. The VST3 reported 12,288 frames. The source and recording stayed on the Ardour timeline. These checks cover host bypass and the listed DSP edits. They do not test physical Console inserts or establish complete manual behavior.

- **BX 20 stereo.** Send two mono sources to one stereo aux. Use an impulse on each side alone and then both together. Bypass preserved each side within 7.46 × 10⁻⁹. The active return had a decaying tail. Moving Predelay from zero to noon moved the first percentile of early energy by 2,398 and 2,397 frames on the isolated hits. Both wet channels were identical over all 456,192 frames at each setting. The captured output pans were centered. Release returned the pools to baseline. The separation check failed and recall was skipped.
- **1176LN Rev E.** The preset passed before START. Two consecutive reads afterward differed from the initial state at row 6, words 160 and 161. Both reads agreed with each other. The session stopped before playback. The remaining instance required physical removal and a fresh cold start. No claim of processing, bypass or normal unloading.
- **Precision Channel Strip.** Compare 25 Hz and 1 kHz at LF1 Gain positions 25% and 75%. Both edits confirmed. Both outputs had the same +0.270 dB gain at both frequencies and the prints were identical. The EQ response failed.
- **Precision Delay Mod, Delay Mod L and Reflection Engine.** Use opposite-polarity impulses and change DSP Mix from center to the positive end for the delays, or to the negative end for reflections. Each center setting passed the impulse through. At the second setting the largest peaks for each hit arrived at 126.2 and 201.3 ms, 1,000.0 and 1,500.0 ms, and 60.7 ms on both hits respectively. The reflections above 5% of peak spanned 7,799 frames on each hit. All four mono Precision bypass prints, including Channel Strip, matched their sources exactly over 168,448 frames. The four instances released 31 modules in total. The same capture and playback streams remained active. Additional controls, repeatability, recall, simultaneous use and stereo remain open.

## Cross-cutting limitations

- The [1176LN series test](../../vst3/README.md) compared a bypass print to the original and a reopened print to the active one over 417,792 samples. Both matched exactly. A separate gain-reduction trace stayed static at the stimulus used. Movement in another run leaves full calibration open.
- In the earlier stereo test, dry tracks feeding a dedicated bus with a disconnected Master arrived 12,288 frames late. The internal-send route through a common Master aligned both channels. A stock Ardour 9.8 run with a simulated return also checked bypass, re-open and real-time export. The 9.8 export still needs a Twin comparison.
- Two 1176 input slots in MON lowered both monitor channels while the LINE recordings stayed within 0.01 dB of one another. Bypassing either slot retained the other cut. In REC the relative cuts were 8.87 and 8.73 dB. Console recall deliberately returns to MON until printing is explicitly requested. Test this separately from DAW session recall.
- The [CLI](../console-fx.md) and Console share physical input state. Controls can be unavailable during an input reconfiguration or recording. Only provisioned titles can be inserted. The gain-reduction display reports needle travel where supplied. It cannot replace a calibrated dB reading.
- Missing or incompatible artwork falls back to Open Apollo. Edition-specific control and meter gaps are listed in the case sheets. Generic percentages and reduced grids do not establish original physical units or fine resolution.
- The [DAW path](../../vst3/README.md) requires real-time playback and export. Verify tails and PDC separately. Faster-than-real-time processing, independent headphone cue content, arbitrary sample rates and unlimited simultaneous instances are unsupported.
