# Open Apollo 1176LN for Linux

Insert **Open Apollo 1176LN** on a mono track. The licensed 1176LN Legacy
runs on a Virtual channel of the Twin MkII DUO. The plug-in contains no compressor
or vendor binaries. The [optional desktop owner](../driver/twin-service/README.md#optional-1176-for-daws)
starts with Console and shares one pair of PCMs with normal desktop audio.
The [isolated owner](#supervised-hardware-protocol) is for development.
Without an owner a fully wet instance is silent. **Bypass** still returns
the latency-compensated source.

### Change effects with the DAW open

The [live desktop option](../driver/twin-service/README.md#change-the-daw-insert-during-one-desktop-session)
loads an authorized effect when the DAW starts processing it. It keeps
the same stereo playback, inputs and Console session.

Console starts the live host automatically and reserves the virtual
routes at startup. A saved diagnostic Off preference stays off.
The opt-in `--live-direct` profile makes both input monitoring sends
available, initially off.

A standard Ardour track insert leaves the recorded file unchanged.
To keep a dry original, leave the Console input slot empty or choose
**UAD MON**. A [Console input insert](../driver/twin-service/README.md#console-input-inserts)
in **UAD REC** mode processes the signal on the Twin before it reaches
Ardour. Bypassing the VST3 cannot undo processing recorded that way.

Insert a VST3 that matches the track width. Open **Options** in the
editor and choose **Deactivate** beneath the DSP status, or remove the plug-in to free its lane.
You can then insert another title without restarting Console or the audio
streams. Each mono instance uses one lane. A stereo instance uses two aligned lanes.
Pausing and **Bypass** keep the allocation.
A new waiting instance plays latency-compensated dry audio and takes
the lane when it becomes free. If the DAW reconnects a
previously wet processor, its wet part stays silent until the DSP returns.
Use **Bypass** to hear the untrimmed source.
The plug-in blends into processed audio over one 256-frame block after
the first confirmed preset arrives.

With the optional `--live-lanes 2` service profile, use Virtual 1 and 2
on separate mono tracks, including two copies of the same title.
Each instance has independent controls and delay measurement. Replacing
one leaves the other loaded. A DSP fault or an isolation failure
disables both lanes. The service can keep ordinary stereo audio running
when the placement and hardware state are still known.

**For a clean edit, stop the transport before inserting or deleting an effect.**
Use the plug-in's **Bypass** to compare wet and dry during playback.
Ardour 8.4 recorded 96 ms of silence on the edited track when the insert
was deleted during playback. Its dry source then resumed at the correct
sample. The other track showed no interruption in the 5 ms windows
measured across both removals. The same edited-track gap appeared
with a simulated DSP.

On a Twin MkII DUO at 48 kHz, Ardour ran two licensed 1176LN Legacy
instances. Each Output edit changed only its own return by about −7.5 dB.
After removing the first during playback, we inserted LA-2A Gray between
passes while the second 1176 stayed loaded. Gray's Gain edit changed its
return by about −3.4 dB. Removing the second 1176 during playback left Gray
playing. All four recorded onsets aligned with the sources after delay
compensation. The same desktop streams ran throughout. These measurements
use internal mono tracks. They do not establish gapless replacement on an
edited track, sustained load limits or continuity at the analog outputs.
Two Grays together and recall of the mixed pair have only been exercised
with a simulated DSP.

The opt-in four-channel profile uses the Twin's remaining Virtual 3/4
pair. The PCM tests check the captured channel map and reject writes
outside the selected outputs. Simulated DAW clients check independent
automation, delay alignment, a stalled client, a fifth waiting processor
and reuse of a middle slot. On the Twin all four paths calibrated,
and 1176LN Legacy and Gray started. The four-lane tests below cover
two serial mono inserts and a stereo bus alongside a monitored input.
The largest combination measured here used three of the four units.

### Reading the editor

The initial size follows the host scale and is capped against the
available screen area when attached. Use **Options** for a different
zoom. Escape ends an active gesture or closes Options when the host
forwards the key. Ardour 9.8 on Linux handles Escape itself. Use Ctrl+W
to close its floating editor.

The label beside Options stays visible when the insert is inactive.
An amber **No available processing channels** means a mono lane or
an aligned stereo pair is unavailable. **DSP capacity exceeded** means
the owner reported a resource limit. A calibration failure and a
disconnected DSP have separate fault messages. **Plug-in deactivated**
indicates that the instance has released its DSP. Waiting preserves
settings. Watch the route alongside the message. **Dry** means delayed
input, **Dry component only** means only the dry share of the mix is
present, and **Silent** means there is no contribution. A signal in
transition can be unknown. Wait for live processing before exporting.

Both Neve 88RS versions use the same meter frames as Console when the
service has the matching [local specifications](../driver/twin-service/README.md#console-input-inserts).
An unavailable or inactive meter returns to rest. The frame mappings
and simulated reads have been tested. The Twin's meter response has
not yet been verified.

### More than one effect on a track

Use the DAW's processor box to add, move, remove or bypass each effect.
Each mono VST3 uses its own Virtual lane. The DAW saves their order,
automation and per-instance settings. Use a mono track for two mono
inserts in sequence. A stereo host may ask for two mono instances per
insert. Check the instance count before allocating the remaining lanes.

Leave delay compensation on for playback. Each 1176LN Legacy reports
12,288 frames at 48 kHz. Two in series report 24,576 frames (512 ms).
Compensation aligns playback and prints. For live tracking, use the
Twin's direct send and leave software monitoring off for that input.

Ardour 8.4 ran two mono 1176LN Legacy inserts in series on a Twin MkII
DUO at 48 kHz with 512-frame blocks. Both bypassed, the real-time track
print matched the source sample for sample. The first alone reduced
the test tone by 2.49 dB, the second by 6.24 dB and both by 8.73 dB.
After saving and reopening, the processed print matched the first
across all 417,792 samples. These low-level tones checked independent
Output settings and bypass. A separate software test used different
simulated returns to check that reversing the order changed the sound.

CS-1 and RealVerb-Pro require a quiet return before reuse. Removing
an insert disconnects its audible return immediately. The service keeps
the lane or pair reserved until the tail settles. Other strips can still
be edited. A mono replacement can wait to reuse the same pair and
preserve an empty stereo pair. A return that fails to settle stays
reserved until stopped retirement.

### Stereo spring return

**Stereo separation is still open.** The [Twin MkII DUO trial](../driver/twin-service/README.md#bx-20-diagnosis)
confirmed a stopped stereo load, equal dry pilot delay on both channels
and clean release after restoring cold tank initialization. A separate
Ardour 9.8 run produced a spring tail and a 50 ms predelay shift, but the
wet outputs were identical at the captured pan settings. The default
installation excludes both BX 20 layouts, 1176LN Rev E and the Precision family.
There is a [separate opt-in for three mono time effects](#precision-mix-rack-diagnostic-classes).
A fixed preference for an excluded title stays unavailable. Use the
spring workflow below only for offline rehearsal.

The [paired service profile](../driver/twin-service/README.md#change-the-daw-insert-during-one-desktop-session)
adds a distinct stereo BX 20 VST3 with one set of parameters. Use the
matching service, bridge and plug-in build together. The stereo control
protocol now includes a sixth parameter. The bridge and VST3 must agree
on the message length. The receiver rejects a mismatched version.
Older five-parameter sessions reopen at **Linked Pan → Center**,
including those that had released their DSP. The mono class is unchanged.

On a stereo bus send both tracks to **Spring**, insert the stereo BX 20,
set **Wet Mix** in **Options** to 100% and select **Linked Pan → Wide**
on the second page. Keep each track's dry path to Master. This diagnostic
requires a four-lane session with no other inserts. It occupies Virtual 1/2
and the service calibrates both channels before admitting audio. The return respects the wet mix while
waiting, so a fully wet bus starts silent. Mute the bus to compare with
the dry mix. The insert's own Bypass passes delayed dry audio and would
add a second copy of the source.

Keep the transport rolling beyond the last region until the reverb
decays. Include that time in real-time exports. The VST3 reports an open
tail and continues receiving both channels through digital silence.
Deleting the plug-in removes its audible return. The service drains
both channels before reuse and keeps the pair reserved until shutdown
if it cannot confirm silence.

For an Ardour mix, route each track to Master and add a post-fader
internal aux send to Spring. Leave automatic compensation on. In Ardour
9.8 a stereo bus with a disconnected Master could be 12,288 frames
late even with the correct VST3 latency. Internal sends to a shared bus
or routing Master to a real sink restored alignment. With a simulated
stereo 1176 return, bypass, processing and real-time Master export
after reopening all aligned. The BX 20 still needs a stereo recall test.

### Stereo DAW inserts

Choose the **Stereo** entry for a stereo track, bus or Master. Each
uses one DSP instance with one set of parameters on Virtual 1/2 or 3/4.
With the [four-lane service](../driver/twin-service/README.md#stereo-effects),
two stereo instances can request the two pairs. A stereo and up to two
mono instances can share the four lanes, subject to DSP capacity and
other active inserts. The owner calibrates both returns and checks that
their delays match before activation. Stop transport and wait for
**DSP connected** and **Synced** before playback or printing.

The table lists the eligible paired mono and stereo DAW layouts. Use the stereo key to [generate its private profile](../mixer-engine/NATIVE-HOSTING.md#building-stereo-daw-profiles-offline).
Each width has its own VST3 class ID. The mono projects keep their
existing IDs and automation mappings.

| Effects | Stereo keys |
|---|---|
| 1176LN Legacy, 1176SE Legacy, 1176 Rev A, 1176AE | `lnst`, `1176sest`, `revast`, `aest` |
| Teletronix LA-2A Gray, Silver, Legacy and LA-2 | `grayst`, `silverst`, `la2ast`, `la2st` |
| Neve 88RS Legacy and Neve 88RS | `neve88legst`, `neve88st` |
| Pultec EQP-1A Legacy, Pultec-Pro Legacy, Helios Type 69 Legacy, Maag EQ4 | `eqpst`, `pultecprost`, `heliosst`, `maagst` |
| Oxford Inflator and Envolution | `inflatorst`, `envolutionst` |
| RealVerb-Pro and CS-1 | `realverbst`, `cs1st` |
| Raw, bx_subsynth, UA 610-B | `rawst`, `subsynthst`, `ua610bst` |
| Moog Multimode Filter, SE and XL | `moogst`, `moogsest`, `moogxlst` |
| Ampeg SVTVR Classic | `ampegst` |

Either stereo Neve exposes filters and dynamics directly on the imported
strip. In the built-in editor, use the page button in **Options** to
reach them. Shift-click to go back. For RealVerb-Pro or CS-1 on a stereo
bus, allow the tail to decay before stopping a real-time print. Both
channels must settle before the service can reuse the pair.

On one Twin MkII DUO at 48 kHz, Ardour 8.4 synchronized mono 1176LN
Legacy on Virtual 1 and stereo Pultec EQP-1A Legacy on Virtual 3/4.
Internal pilots measured 3,827 frames on both EQ channels. Both
inserts retired and the pools returned to their initial usage while the
same desktop streams continued. Transport stayed stopped. This trial
covered routing, calibration and release. EQ response on program
material, automation and stereo export still need device tests.

**For a parallel effect in Ardour, use internal aux sends.** Route
the source tracks and the return bus to the same stereo Master.
Add a post-fader internal send on each source to the return bus.
To print the effect alone, record the return bus outputs onto a new
stereo track. Leave the print track's outputs disconnected during the
pass to avoid doubling the return. Keep automatic delay compensation
enabled. Keep Master connected to its listening destination even when
printing silently. Mute the physical monitors for silent work.

In [Ardour 9.8](https://github.com/Ardour/ardour/blob/9.8/libs/ardour/route.cc#L4063-L4109)
the downstream route matters for latency compensation. In a direct
track-to-bus print with a disconnected Master, both channels landed
12,288 samples late, even in bypass. Connecting Master to a destination
removed the entire offset. The internal sends above also aligned with
Master disconnected. Leave the plug-in delay unchanged. Manually
subtracting it would shift a correctly compensated recording.

With internal sends, the stereo 1176LN Legacy on a Twin MkII DUO
changed the two test tones by −2.49 dB each. Both bypassed and
processed onsets aligned with their sources on both channels. The
same timing held while a physical Neve 88RS Legacy input was monitored
in MON. These were real-time bus recordings in Ardour 8.4 at 48 kHz.
A separate test used Ardour 9.8, the stereo VST3 and simulated DSP
returns with distinct left and right gains. Bypass, processed playback,
reopening and a ten-second real-time Master export all aligned to the
source on both channels. The reloaded bus print matched the original
exactly. A full stereo export on the Twin and audio through other
stereo effects still need hardware checks.

### Printing the mix

For a real-time export wait for **DSP connected** and **Synced**, and
keep both throughout the pass. A waiting instance can print dry audio.
A failure before the first wet return leaves the delayed dry signal.
After that, an interruption loses the wet contribution, which can mean
silence at 100% Mix. Stop the export if the connection changes.
The plug-in's Bypass always delays the original by the same amount.

To print a vocal chain, export just the processed track in real time.
Reimport the WAV at the same session position, routed to the original
destination and without doubling any gain, sends or effects included
in the print. Compare the two tracks one at a time.

**Free DSP after printing**

1. Mute the source track and start playing the print. Open each original
   insert and choose **Deactivate** in **Options**. Keep the track muted
   while the return drains. A host that suspends the track needs to process
   another block before the request can complete.
2. Wait for **DSP inactive** before reusing the capacity. Save the project.
   The insert stays in place with its settings, automation and latency.
   Its wet contribution is silent. **Bypass** still returns delayed dry
   audio. A released editor keeps one of the broker's 16 connections.
3. To edit again, mute the print. While the source is still muted, choose
   **Activate** in **Options** on its inserts. Wait for **DSP connected**
   and **Synced** on each one before listening. An unconfirmed release or
   stalled tail can keep the lane reserved.

A host that identifies a VST3 preset can change the controls without
taking or returning DSP capacity. Project snapshots remember the release
choice. Hosts that omit the stream type also recall that choice when
loading presets.

This workflow needs the matching live broker and native editor.
**Deactivate** and **Activate** have software coverage. The hardware
recall test above reopened active inserts. Saving a released insert and
resuming it after reopening still needs a Twin check.
Use inserts matching the track width. Some hosts replicate a mono
plug-in on stereo tracks and show only one instance's editor.

For a reverb bus, save a snapshot and print the effect alone.
Select the reverb bus as the only source under **Channels**, select **RT**
for the range and export a stereo WAV from the session start through
the end of the tail. In the offline BX 20 rehearsal in Ardour 8.4 this export matched
the captured simulated stereo return sample for sample. Import it at the same
start on a stereo track feeding Master, mute the original bus and compare.
After verifying the print, release the bus insert as above. Wait for
both channels to drain before assigning another effect.
Keep the original tracks feeding Master, with their sends to the reverb bus off.

**Earlier fixed-profile validation.** In Ardour 8.4 on a Twin MkII DUO at
48 kHz, the desktop recorded a dry mono vocal with Console open. Inserting
the authorized 1176LN Legacy on that track allowed live edits and playback
through headphones. Bypass aligned with the dry take to the sample. With
levels matched, the RMS difference between two vocal phrases fell from
8.1 dB to 1.8 dB. The saved project reopened with the same settings.
The wet render differed by 0.03% RMS after reopening in this run.

The [live measurements](#live-controls-in-ardour) cover all five
settings before playback, Output automation and gain-reduction readings.
Ardour restored the project settings while the same DSP instance stayed
loaded. Both graphical presentations were exercised separately in
Ardour with a simulated device. In a separate GUI check with a simulated
return, both the wet and bypassed real-time WAV exports aligned to the
source at zero sample offset. Fast export lost the wet signal.

## Record, compress and export in Ardour

1. With the Twin off, open Console. Live installations enable DAW effects
   automatically. On a [fixed 1176 installation](../driver/twin-service/README.md#optional-1176-for-daws),
   enable **1176 for DAWs** or select **1176LN Legacy** from the fixed titles.
   Start on the internal clock at 48 kHz with phantom, ALT and talkback
   off. The live host preserves MON and HP levels. For a fixed insert,
   mute MON and turn both MON and HP down to minimum before starting.
   Keep speakers off until the mixer and routes are ready. Check the
   Console header for the sample rate and DAW status.
2. Select the Apollo input and output in the OS. Start Ardour normally
   with JACK on PipeWire, a 48 kHz session and a 512-frame buffer.
   Feed a mono audio track from Apollo capture 1, select MIC on input 1
   for a dynamic XLR microphone and record a phrase with a second of quiet at
   each end. Leave the master clear of other sources. Keep live microphone
   monitoring out of speakers. Leave the Console input slot empty for this take.
3. Stop, disarm and switch the track to **Disk**. Leave outputs unplugged
   for the first check and inspect the exports afterward. On a verified
   listening setup, start at minimum and raise the listening level slowly.
   [Insert the effect](#in-ardour) when ready for a short pass. With a
   separate PipeWire clock, [drift can accumulate even while stopped](#host-limits).
   Wait for **DSP connected** and **Synced**. Use **Mix** at 100% and
   start at 4:1. For a strong effect, lower Output to −36 before raising
   Input toward −6. Check the gain-reduction needle on louder syllables.
   Match playback level by ear and compare with the editor's **Bypass**.
   Leave the original take in place. Save the session.
4. Confirm **DSP connected** and **Synced** again, with **Bypass** off.
   Use **Session → Export → Export to Audio File(s)…** (Alt+E).
   Under **Time Span**, click **RT** in each selected range's row on every
   export. Pause other players and wait for encoding to finish. In
   Ardour 8.4 the global check alone left a silent wet render
   in this test. Choose only the Master under **Channels** and export WAV at
   48 kHz. Check the entire file before sharing. **Quick Export**, region export
   and other offline renders cannot produce the hardware return.
   Alternatively, [print to a second audio track](#print-a-processed-copy)
   in real time, then export that recording.
5. Close the Ardour session first. Switch any powered speakers off before
   quitting Console.

Each playback insert has 256 ms of compensated delay. In the fixed-title
profile, switch the DAW option off or select **Tracking only** while
disconnected to track directly. A matching `--live-direct` service
provides direct monitoring during DAW use. Enable **Input monitoring**
on the input strip in Console and turn off software monitoring for that
input in Ardour. The insert processes disk playback. See the [direct
monitoring setup](../driver/twin-service/README.md#change-the-daw-insert-during-one-desktop-session)
before enabling the send.

Keep Console open while the project uses the effect.
If Console shows the DAW service as stopped or unavailable, stereo can
continue without DSP inserts. Stop the export, save and close the project, switch any
speakers off and quit Console. After clean shutdown, start a fresh cold
session before reopening the project. If one insert stays interrupted
while the owner remains available, reopen the project.

## Measured on one Twin MkII DUO

The board authorized the effect on DSP 1 for two fixed-preset runs with all analog
jacks empty. Each began with direct 1 kHz probes before Ardour connected.
The table gives gain in the last 200 ms of each successive 500 ms tone.

| Direct probe at 4:1 | −48.16 dBFS | −30.10 dBFS | −18.06 dBFS |
|---|---:|---:|---:|
| Factory Input and Output | +1.26 dB | +1.26 dB | +1.26 dB |
| Higher drive | +1.19 dB | −3.75 dB | −13.44 dB |
| Higher drive, Output lowered again | −7.10 dB | −11.57 dB | −21.06 dB |

For higher drive the owner lowered Output from 0.625 to 0.25 before
raising Input from 0.5 to 0.875. The underlying gain changes of −22.5 and
+22.5 dB would cancel without compression. Reducing Output again to 0.125
changed the return by 7.62–8.29 dB. Gain was still evolving during the
tones. Power off restored unity within 0.001 dB in both runs.

Ardour 8.4 ran through its Lua session executable with PipeWire JACK at
512 frames, 100% Mix and −3 dB Return. The second run (higher drive) gave the
following RMS gains after removing the Return trim.

| Successive 300 ms sections | First | Second | Third | Fourth |
|---|---:|---:|---:|---:|
| Peak input (dBFS) | −30.10 | −18.06 | −36.12 | −24.08 |
| First playback (dB) | −3.16 | −12.57 | −7.44 | −8.85 |
| Reopened project (dB) | −3.21 | −12.59 | −7.48 | −8.86 |

Gain recovered from −11.87 to −5.08 dB across the first and last 50 ms
of the third section. These readings include attack and release. Ardour
recalled its saved controls and reconnected to the same configured DSP
instance. Reloading the hardware preset after a cold start was not tested.

Measured send-to-capture lag across ten PCM starts was 3,817–3,830
frames (79.5–79.8 ms). The worker recalibrated each time. Ardour reported
12,288 frames including queues. Dry, wet, reopened and bypass audio all
began at frame 12,001. In both runs the source file checksum stayed
unchanged and all 72,000 compared bypass samples matched the source.

Both runs released the effect and the strip cleanly. The digital monitor
return stayed silent. These short tests did not exercise analog listening,
long sessions, or simultaneous operation with Console.
The GUI picker and the Steinberg validator were tested separately in software.

### Live controls in Ardour

Two more runs used Ardour 8.4's Lua host at 48 kHz mono and 512 frames.
Each kept one authorized instance loaded across three Ardour launches.
With both PCM streams running, the owner set Input, Output, Attack,
Release and Ratio before rolling. Only **Output** moved during playback.
Ardour saved the five settings (including 8:1) and the Output lane.
Both reopens used the existing DSP settings. Recall onto a newly loaded
effect remains untested.

Each run had five initial edits and six automated Output changes. The
owner checked 71 of 82 coefficient destinations before and after each
edit. Service time including readback was 39.1–50.4 ms per edit. We
measured the audio response to Output. The four other controls still
need individual audio measurements. All 114 host GR values per run
matched the sequence of DSP values converted through the panel's meter
curve (299 and 272 polls respectively). The host could skip readings
and repeat the last one. Every play reached the bottom of the meter
curve, where the needle stops distinguishing deeper reductions.

We required less than 2% RMS difference relative to the first processed
take in each section. At each Output change we excluded the short span
between that change in the two takes plus one 1 kHz cycle on each side.
A separate check found no silent 5 ms blocks across the tones, including
those spans.

| Comparison | Before Output drop | Lowered | Restored |
|---|---:|---:|---:|
| New insert vs first reopen | 0.476% | 3.363% | 2.339% |
| Two reopens after a bypass play | 1.200% | 0.519% | 0.018% |

The first run failed in the middle and last sections. The louder tone
starting at 0.85 s accounted for over 99% of the squared error. Bypass
still feeds the compressor, so we played it first in the second run.
This gave both processed plays a project reload immediately after the
same signal. Both reopens agreed within the limit. Compressor history
could explain the difference. The first-play failure remains unresolved.

Bypass matched all 72,000 source samples (1.5 s) in each run. The file
checksum stayed unchanged. Both runs reported zero worker and plug-in
faults and released the effect and strip. These measurements cover
the digital return only.

## In Ardour

1. Scan for new plug-ins in Ardour's Plugin Manager if necessary. Start
   the matching Console session before opening a project with the effect.
2. In the mixer, double-click the empty processor area on a mono track.
   Search for `1176`, double-click **Open Apollo 1176LN** (VST3, 1/1),
   then choose **Insert Plugin(s)**.
3. Double-click the inserted processor and open **Options**. With a live
   control owner, wait for **DSP connected** and **Synced**. **Applying** means
   the device is catching up. **Fixed preset** means the owner can process
   audio with a fixed set of hardware settings. The five face controls still
   save their values in the project.
4. Close **Options** to edit the face. Drag **Input**, **Output**, **Attack**
   or **Release** or scroll over them. Hold Shift for fine changes. Click a
   ratio from 4:1 through **ALL**. Ctrl-click resets a dial. The GR needle uses the installed
   panel's calibration. It shows needle travel, with no numerical dB
   estimate. Missing data hides the needle.
5. In **Options**, **Send** trims the signal before processing. **Return**
   trims the processed signal. **Mix** sets the wet percentage. **Bypass**
   selects the time-aligned original. Use the DAW's preset, project and automation
   controls. Edits leave the original recording untouched.

**Input** and **Output** show Legacy dial positions. **Send** and
**Return** show trim in dB. For example, an Output lane change from
−37.5 to −40.5 produced a 3.75 dB drop on the Twin. Restoring it raised
the level by 3.00–3.18 dB while the compressor was still responding.

### Editor and artwork

The editor opens on the imported face for supported titles when the matching spec
and images are usable. Otherwise it uses the [built-in editor](../console-rs/crates/plugin-ui/README.md).
Click **Options** at the bottom left to open the drawer below the face.
**Appearance** switches between **Original** and **Open Apollo** without
changing the plug-in, parameters, automation or DSP allocation. **Original**
is unavailable if the matching local assets cannot be loaded.

The drawer shows DSP connection and sync status. Use **Deactivate** or
**Activate** just below the status to [manage the DSP allocation](#printing-the-mix).
**Send**, **Return**, **Wet Mix** and aligned **Bypass** stay in the drawer.

Drag or scroll a dial and hold Shift for finer changes. Click switches and
visible choices. The wheel also moves through scrolling selectors. On supported
faces, the panel's Power or Bypass switch operates the same aligned VST3 Bypass
as **Options**. On supported 1176 panels, **OFF** engages Bypass and **GR**
re-enables processing.

The host can supply the initial VST3 scale. The editor uses each panel's
dimensions and the display work area. If the space below the editor is too
short or the host declines to expand, the panel and drawer fit together
inside the current viewport. Controls, pointer input and repaints share
the same transform. In **Options**, click the percentage to zoom in or
Shift-click to zoom out. Both presentations use the same scale.
Hosts without X11 embedding and a VST3 Linux run loop can use their generic editor.
To import the 1176LN Legacy artwork, use the matching
`PluginSpec_ua_1176ln_legacy.json` and recipes from the open-apollo panel
data, then run the importer against your own installation.

```sh
oa-assets plugins --from "$UA_ROOT" --spec ua_1176ln_legacy --verify
```

The standard locations under `$XDG_DATA_HOME/open-apollo` are
`plugin-specs` and `generated/Images`. The defaults use `~/.local/share`.
For another location, set `OA_PLUGIN_SPECS` to the spec directory and
`OA_PLUGIN_ART` to the directory containing `Images` before launching
the host. See the [artwork notes](../console-rs/crates/plugin-ui/README.md#local-panel-coverage)
for title-specific limits. The current Legacy recipe uses resized and composed artwork
from the user's plug-in. Keep those files private.

### Automation and recall

The host can automate all nine settings. The first four IDs and the
plug-in class ID are stable. Older four-value sessions recall the
driven 4:1 profile. New instances start at the Legacy factory settings.
Neither version embeds authorization data or vendor code.

The plug-in handles Send, Return, Mix and Bypass at the supplied sample
offsets. The hardware path takes positions from 256-frame audio blocks.
It uses 513 positions per dial and five ratios. A busy owner finishes one
edit at a time and takes the newest demand. Give multi-knob presets a
short silent lead-in. **Preset too late** means program audio reached the
deadline before the initial target was confirmed. That run remains silent
on the wet path. Save and close the project, check the worker is ready,
then reopen the project. Allow silence before the first sound and wait
for **Synced**. Bypass plays the delayed original without restarting the
connection.

**Ardour 8.4 timing.** The [route](https://github.com/Ardour/ardour/blob/8.4/libs/ardour/route.cc#L545-L571)
passes the processor's output time to [automation](https://github.com/Ardour/ardour/blob/8.4/libs/ardour/plugin_insert.cc#L956-L1002).
In a 48 kHz mono session a Mix change reached the recorded audio 12,288
frames after the lane point, even with no worker. To target an input
event on that route, draw the change 256 ms early. Leave audio delay
compensation enabled. Use the initial preset for changes at the very
start. With the lane drawn 256 ms early and a 512-frame buffer, all
eight Output transitions across four processed plays on the Twin
landed 11–16 ms **before** their targets. We measured the midpoint of
each level change to 1 ms resolution. The residual depends on the
host, queue timing and device. Avoid assuming a fixed correction.

### Print a processed copy

For a separate processed take, route the source track's output to a
second mono track and record that track in real time. Leave the source
disarmed. In the Ardour tests, the second track's own outputs were
disconnected. Do not route it back to the source. Mute one track before
listening to the other. To keep the dry track playable without the
worker, engage **Bypass** and save the project. In a separate Ardour
check without a worker, saving and reopening this way preserved all
72,000 dry samples exactly.

Avoid fast export and ordinary offline Freeze. Ardour 8.4 can freeze
tracks in 8,192-frame blocks, beyond the processor's 2,048-frame limit.
The physical DSP also needs a running real-time clock.
If the host requests offline processing at startup, the plug-in reports
state 4 and produces no wet signal.

Ardour 8.4 shows the **DSP** connection state as a number. A connection
alone does not demonstrate hardware processing.

| DSP | Meaning |
|---|---|
| 0 | Disconnected |
| 1 | Buffering |
| 2 | Connected |
| 3 | Interrupted |
| 4 | Requires real-time playback |
| 5 | Requires a 48 kHz session |
| 6 | Simulation, connected to a test fixture |
| 7 | Host block exceeds 2,048 frames |
| 8 | Initial preset missed its audio deadline |
| 9 | Loading DSP |
| 10 | DSP busy, waiting for a slot |
| 11 | DSP denied |
| 12 | DSP fault |
| 13 | Applying preset |
| 14 | Releasing DSP |
| 15 | DSP released |

**Controls** is separate from **DSP**. Its values are 0 unavailable,
1 fixed preset, 2 applying and 3 synced.

## Build and test offline

Use Git, CMake 3.25+, a C++17 toolchain, pkg-config and ALSA development
headers. The default editor also requires the Console Rust toolchain,
Cairo with XCB and the XCB development headers. To build for the host's
generic editor alone, configure with `-DOPEN_APOLLO_EDITOR=OFF`.
From the repository root, with the SDK outside the source tree, run
the following commands.

```sh
git clone --branch v3.8.1_build_84 --depth 1 https://github.com/steinbergmedia/vst3sdk.git ../vst3sdk
git -C ../vst3sdk submodule update --init base cmake pluginterfaces public.sdk
(
export OPEN_APOLLO_1176_SESSION="validator-$$"
cmake -S vst3 -B build-vst3 -DCMAKE_BUILD_TYPE=Release -DVST3_SDK_ROOT="$PWD/../vst3sdk"
cmake --build build-vst3 --target OpenApollo1176 oa-insert-test oa-processor-test oa-1176-owner oa-1176-desktop oa-desktop-test
ctest --test-dir build-vst3 -R '^(sample-positions|processor-state|desktop-insert)$' --output-on-failure
build-vst3/bin/Release/validator build-vst3/VST3/Release/OpenApollo1176.vst3
python3 mixer-engine/tests/audio/virtual_pcm.py
)
```

CMake checks the SDK and four required Git revisions at configuration.
Use a clean checkout. The insert sources are GPL-2.0-only. The pinned
Steinberg SDK components use MIT. Keep [the SDK notice](VST3-SDK-LICENSE.txt)
in the bundle's `Contents/Resources` when distributing builds.

For a **synthetic test only**, launch a real-time host and
`oa-insert-test --serve 60` with the same unique
`OPEN_APOLLO_1176_SESSION` beginning with `test-`. Wait for `TEST READY`
before activating the insert. This test server simulates a 3,019-frame
delay and 0.375 gain for 60 seconds without opening ALSA. With an
inherited test supervisor socket it also applies a linear fader on
confirmed Output changes. Neither case demonstrates compression or
hardware timing.

## Host limits

Use one 48 kHz mono instance, 32-bit float, real-time playback and a
small host block (e.g. 512 frames). The plug-in reports 12,288 frames
(256 ms) of latency including buffering. Bypass and dry mix follow the
same delay. Bypass still sends audio during real-time operation. The
processor tells the host it cannot prefetch. Prefetch and offline render
callbacks produce only the delayed dry contribution. Missing or late wet audio silences
the wet contribution and interrupts the run. To reconnect, save and
close the project, restore the worker, then reopen the project. Changing
Bypass or stopping the transport alone does not reopen the connection.
Use matching builds at both ends.

The desktop owner interleaves stereo playback, stereo capture and DAW
audio in the same 256-frame hardware periods. Even at nominal 48 kHz, a
100 ppm difference between the DAW and Apollo clocks adds up to 4.8
frames per second. Ardour can keep processing while transport is stopped.

The **live desktop** worker divides the remaining delay after calibration
between the send and return queues. On each non-reverb lane it learns
the normal queue depth, then corrects sustained drift by up to 500 ppm.
It maps the return through the same timing history so that wet audio,
dry mix and bypass keep their original delay. The worker can hold an
established digital silence during a graph change. Missing program audio
still interrupts the insert. Each release reports DAW-side failures.

If a DAW callback gap exhausts an established mono insert's send queue,
the plug-in counts the interruption and tries one fresh run on its next
callback. This requires the same live lease and excludes reverb. The
wet path stays silent while the processor refills its queues and checks
the preset. The wet signal fades back over 256 frames. Dry mix and
bypass keep their original delay. Another such restart requires a fresh
wet return. A missing reply or invalid queue leaves the insert interrupted.
This includes a burst of catch-up callbacks that outruns the new return.
Repeat any export affected by a gap.

Recovery has been tested with simulated audio only. It requires both
an updated live worker and an updated plug-in. With either older component
the connection still works, but an exhausted send remains interrupted.

Shutdown reports each lane's peak correction, minimum and final buffered
blocks, drained queues, late presets and invalid queues across all leases.
`clipped` counts samples clamped in the final 24-bit conversion. Check the
DAW meters separately for overload before conversion. A drained queue can
also mean the DAW stopped calling the plug-in. `fault_phase=-1` means the
PCM loop saw no slot failure.

Headroom varies with the measured lag and DAW block size. At a 6,144-frame
lag and 2,048-frame callbacks, losing eight periods to an edit can leave
just one block. Before correction starts, the worker can keep copying
that block exactly until a clock difference or another stall exhausts
it. Active correction needs lookahead and a single block can already
be too little. The initial
learning period is about 22 seconds of processed audio. Correction at
the maximum rate takes about 11 seconds to regain one 256-frame block.

In software, two independently timed streams and simulated DSP replies
exercised this correction. Single-lane tests covered 30 minutes at matched
rates and ±100 ppm with 64- and 2,048-frame callbacks. Bypass was exact.
The tests do not establish drift limits on a real device.

The **fixed desktop** and **isolated** workers and the BX 20 still need
matched clocks for long sessions. Allow **2–3 minutes** from activation
for an initial check. The fixed worker logs `QUEUE periods=N send_blocks=N`
about every five seconds. With 2,048-frame callbacks a late preset can
leave as little as 512 frames of return headroom, under two minutes at
100 ppm. A sustained trend toward empty or rising occupancy can precede
a failure. A scheduling stall can interrupt any configuration.

## Additional mono inserts

These opt-in VST3 classes have their own X11 panels and share the
[editor options](#editor-and-artwork) with 1176LN Legacy. For titles with more
than five controls, choose **Pages** in **Options** to enter the built-in
parameter pages from the imported face. Click the page number to advance
or Shift-click to go back.

Neve 88RS and 88RS Legacy automatically use their original artwork with the matching
specs and imported images. Include `--spec neve_88rs --spec neve_88rs_legacy` in the
[artwork import](#editor-and-artwork). The full imported strip gives direct
access to the class's control bank, including gate, compressor, filters,
EQ and routing. The built-in pages provide the same controls.

The live Twin desktop has run 1176LN Legacy and LA-2A Gray on hardware.
The mono Pultec EQP-1A Legacy Virtual 1 path has passed offline tests.
Its wet return and EQ response still need hardware verification. Rev E
failed its post-start check on the Twin. See the [coverage table](../docs/plugin-qa/coverage.md)
for current holds and measured subsets.

| Class key | Effect | Hardware controls and positions |
|---|---|---|
| `la2a` | Teletronix LA-2A Legacy | Peak Reduction and Gain at 513 positions each, plus Compress/Limit |
| `gray`, `silver` | Teletronix LA-2A Gray and Silver | Peak Reduction, Gain and Emphasis at 513 positions each, plus Compress/Limit |
| `la2` | Teletronix LA-2 | Peak Reduction, Gain and Emphasis at 513 positions each |
| `1176se` | 1176SE Legacy | Input, Output, Attack and Release at 513 positions each, plus five Ratio settings |
| `reva`, `ae` | 1176 Rev A and 1176AE | Input and Output at 33 positions each, Attack and Release at five each, plus 11 Ratio settings |
| `reve` | 1176LN Rev E | Offline grid of 33 Input and Output positions each, five Attack and Release positions each, and 11 Ratio settings |
| `bx20` | AKG BX 20 | Low Cut (Off or 80 Hz), Bass and Treble at 33 positions each, Predelay and Decay 1 at 513 each |
| `bx20st` | AKG BX 20 stereo | The five mono controls plus Linked Pan at Center or Wide |
| `eqp` | Pultec EQP-1A Legacy | LF Boost and HF Boost at 33 positions each, with Low Freq at 20, 30, 60 or 100 Hz |
| `maag` | Maag EQ4 | Sub, 40 Hz, 160 Hz, 650 Hz, 2.5 kHz and Air Gain at 21 positions each, Air Band and In/Out |
| `helios` | Helios Type 69 Legacy | Mid Freq, Mid Gain at nine positions, Mid Type, Hi Shelf Gain, Phase and Level at 33 positions |
| `pultecpro` | Pultec-Pro Legacy | LF Boost, HF Boost, Mid Dip and HM Peak at nine positions each, Low Freq, High Freq and Mid Freq |
| `ua610b` | UA 610-B | Input Gain, Lo and Hi EQ Gain, Polarity and Output at 33 positions |
| `ampeg` | Ampeg SVTVR Classic | Input, Power Soak and Volume at 21 positions each, Treble and Bass at 11 each, Recording Chain, Input Type, Ultra High, Ultra Low and Amp Bypass |
| `neve88legacy`, `neve88` | Neve 88RS Legacy, Neve 88RS | 38 Legacy or 39 modern controls, including gate, compressor, filters and four-band EQ |

These classes share Send, Return, Mix and aligned Bypass. The two 88RS
editions support optional meter frames on the live profile. The fixed profile selects one title per cold
connection. The [live profile](#change-effects-with-the-daw-open) allocates
mono instances on demand within its configured lane and DSP limits. Each VST3 looks for its own
`$XDG_RUNTIME_DIR/open-apollo/<key>.active` when activated. Titles with
a shared board licence still require their own matching owner and profile.

### Precision Mix Rack diagnostic classes

These four DSP editions have separate browser entries for mono and stereo.
The [opt-in DAW profile](../driver/twin-service/README.md#isolated-diagnostic-profiles)
exposes mono Delay Mod, Delay Mod L and Reflection Engine. One effect
runs at a time. Each occupies Virtual 1 and reserves all lanes until
release. The Twin tests covered DSP Mix, effect response, host bypass
and release. Level, filters, Recirc and recall remain unverified. Channel
Strip, all stereo editions and Console input inserts remain held. See [manual checks and known gaps](../docs/plugin-qa/time-and-filters.md#precision-mix-rack).

| Effect | Mono | Stereo | Built-in control bank |
|---|---|---|---|
| Precision Channel Strip | `pchannel` | `pchannelst` | Five EQ gains, Attack, Release, Dyn Lvl at 33 positions each |
| Precision Delay Mod | `pdelay` | `pdelayst` | DSP Mix and Level at 5 positions, Hi Pass and Lo Pass at 17 |
| Precision Delay Mod L | `pdelayl` | `pdelaylst` | Same bank as Delay Mod, separate factory Mix and state |
| Precision Reflection Engine | `preflect` | `preflectst` | DSP Mix and Level at 5 positions, Recirc and Lo Pass at 17 |

On the strip, open **Options** and click the page number to move between
EQ and dynamics. The percentages show normalized control positions.
**DSP Mix** edits the effect. **Wet Mix** blends the complete return with
the aligned source. The return can already include dry audio. In Reflection
Engine the top Mix position recalls the factory value (30310/32768).
The three time effects report an open tail and require quiet returns for
reuse. Their useful decay times remain unmeasured.

### Build and stage the desktop packages

First [generate the private profile offline](../mixer-engine/NATIVE-HOSTING.md#building-additional-mono-profiles-offline).
For Gray, use the SDK and prerequisites from [Build and test offline](#build-and-test-offline).
Build the Legacy pair and the matching Gray pair in the same directory
and configuration.

```sh
cmake -S vst3 -B build-vst3 -DCMAKE_BUILD_TYPE=Release \
  -DVST3_SDK_ROOT="$PWD/../vst3sdk" -DOPEN_APOLLO_CLASSICS=gray
cmake --build build-vst3 --target OpenApollo1176 oa-1176-desktop OpenApolloGRAY oa-gray-desktop
```

Set `OPEN_APOLLO_CLASSICS` to a quoted semicolon-separated list of keys
for multiple titles, or `ON` for every class in the catalog. The catalog
codes and control order are persistent project and automation identifiers.
Use the [service installation steps](../driver/twin-service/README.md#optional-1176-for-daws)
with one `--classic` option per additional profile directory.

For a stereo example, configure with `-DOPEN_APOLLO_CLASSICS=eqpst`
and build `OpenApolloEQPST`, `oa-live-desktop`, `OpenApollo1176` and
`oa-1176-desktop` together. Stage the matching service with
`--live-inserts --live-lanes 4 --classic eqpst="$WORK/eqpst"` before
running the Console installer below. Stereo classes use the shared live
helper. A broad `ON` build includes the offline classes for testing.
The Console installer skips those classes.

For EQP-1A Legacy, use `-DOPEN_APOLLO_CLASSICS=eqp` and build
`OpenApolloEQP` and `oa-eqp-desktop` alongside the Legacy 1176 pair.
Pass `--classic "$WORK/eqp"` to the service installer alongside
`--legacy1176 "$WORK/plugin"`. Then run the same desktop installer
for all staged titles.

```sh
scripts/install-uaconsole.sh --desktop-audio --legacy1176 build-vst3/bin/Release/oa-1176-desktop
```

It stages each marked title's matching helper and VST3. On a fixed
profile, select the title in Console while disconnected. On a live
profile, add the insert from the DAW's plug-in browser.

For the four mono classes `maag`, `helios`, `pultecpro` and `ua610b`,
use the live four-lane service. Each class occupies one Virtual lane.
The 610-B Input Gain adjusts the plug-in, leaving the physical preamp
unchanged. The remaining controls on each effect stay at their factory
settings. These profiles have offline checks only. Wet processing and
timing still require verification on a Twin.

Both Ampeg layouts use imported artwork when available. In the compact
editor, the first page covers Input through Ultra High and the second
includes Amp Bypass. Amp Bypass controls the amp separately from the
DAW's aligned Bypass. Build `OpenApolloAMPEG` or `OpenApolloAMPEGST`
with `oa-live-desktop`. Discovery requires the
[matching four-lane service profile](../driver/twin-service/README.md#additional-daw-inserts).
Only offline tests have run for this title.

For both Neves use `-DOPEN_APOLLO_CLASSICS='neve88legacy;neve88'` and
build the 1176 pair plus `OpenApolloNEVE88LEGACY`, `oa-neve88legacy-desktop`,
`OpenApolloNEVE88` and `oa-neve88-desktop`. Use the live four-lane
service with a separate `--classic` for each private profile. Each mono
class requires its own board authorization. EQ starts **Out**. Select
**In** to hear the four gain controls. Each has 129 positions with
0% at the centre. Negative positions cut and positive positions boost.
The other dials show 0–100% of knob travel. The four frequency selectors
have nine positions and the two mid-band Q controls have five. Most
remaining dials have 65 positions. Legacy Output and compressor Gain
have 33 each. The factory cell always restores the original position.

Enable Gate or Compressor separately. Gate hysteresis at minimum selects
expansion. Compressor release at maximum selects Auto. HP and LP have
independent switches. EQ Sidechain and EQ Pre-Dyn select the native
dynamics routing. Both editions have Phase and Output. The newer class
also exposes Level. These mono presets keep native Power on. Use VST3
Bypass for a dry comparison. Input Select, Line Gain, Mic Gain, Pad and
SC-Link are unavailable in the newer class. Neither edition controls
Unison relays or links independent mono instances. For the limits of
the optional dynamics indicators, see [Reading the editor](#reading-the-editor).

Regenerate both private banks using `mixer-engine/tools/compile_neve.py`
after `build_virtual.py`. Use a matching owner, service and driver with
`mkii_neve88=3`. Rebuild all VST3 bundles with the PCM worker because the
shared audio queues now carry up to 64 positions. The original Neve host
parameter IDs and five-control presets remain readable. Expanding a preset
applies factory values for the additional controls.

Offline sweeps compare the emitted words, marker order, readbacks and
position vectors to the native mono setters. Both [physical input
profiles](../driver/twin-service/README.md#console-input-inserts) produced
measurable EQ and high-pass changes. DAW audio, the gate's expander
latch and the other dynamics and routing controls still need hardware
validation.

### BX 20 startup and tails

The worker measures transport lag while the effect is dry. After wet
restoration and control readback, the service sends `W` to start the
quiet-return check. The worker clears the measured lag and requires
500 ms of consecutive quiet on Virtual 1 at about −120 dBFS peak.
Only after the worker replies `Q` does the DAW locator become available.
If the return fails to settle within ten seconds of measured audio, the
insert stays unavailable for that connection and stereo desktop audio
can continue. Keep the DAW stopped until the insert is ready.

The first measured spring response used centered returns. Separation,
wet isolation, the full decay range and recall still need validation.
The host sees 12,288 frames of transport latency at 48 kHz and an
infinite tail. Predelay and the spring response add wet timing beyond
transport compensation. Allow the return to decay before closing the
DAW or ending a real-time print.

## Supervised hardware protocol

These steps apply only to `oa-1176-owner`. The desktop path manages
discovery and teardown itself. Only use the isolated Release worker under a supervisor with an
isolated Virtual 1 lease, muted monitoring and verified teardown.
For ordinary DAW launches, the desktop user can call
[`published_session(runtime, session, peer_uid)`](../mixer-engine/vst3_1176.py)
once the worker is ready. Keep that context open while accepting clients.
It publishes `$XDG_RUNTIME_DIR/open-apollo/1176.active` atomically and
removes its own file on exit. Closing the context stops discovery. Shut
down the worker separately to close an existing connection.

The locator is a regular file owned by the desktop user with permissions
`0600`. It holds the worker UID, one space, `insert-` followed by 24 lowercase
hex digits matching the worker's session name, and a newline. Test fixtures
use `test-`. A stale or malformed locator blocks connection. The plug-in
consults the file on activation only.

Alternatively, set a matching `OPEN_APOLLO_1176_SESSION` in worker and
host. Explicit session or peer settings skip the locator. Each side
expects its own UID unless `OPEN_APOLLO_1176_PEER_UID` names the other
side's numeric UID. Keep stdin open as a control pipe, continuously
drain stderr, and redirect stdout to a private binary file. It can contain
all 16 capture lanes (interleaved S32_LE), including unrelated inputs.

1. Run `oa-1176-owner --probe CARD_NUMBER` on the plain Virtual strip
   before loading the effect. Establish unity gain, alignment and
   isolation, then close both PCMs. Repeat with the authorized insert
   and compare Output and Power changes, closing the PCMs for each edit.
   Restore and verify the preset before serving. Require exit
   zero, `monitor_peak` below 0.001 and matching positive pilots at
   1,536–6,144 frames. The 0.64 squared correlation threshold may reject
   fractional delays or filtered returns. Inverted pilots also fail.
   Stop on `LAG 0` and inspect the capture. A valid lag alone can indicate
   dry loopback. Check lane 4 (zero-based) for decreasing gain across the
   approximately −48, −30 and −18 dBFS tones. Constant gain is inconclusive.
2. After verified cleanup, `oa-1176-owner --serve CARD_NUMBER` measures
   its own lag. Wait for `LAG N` and `READY` before activating the host
   instance. For live controls, pass the optional inherited Unix
   `SOCK_SEQPACKET` descriptor after `CARD_NUMBER`. Run the
   [control adapter](../mixer-engine/NATIVE-HOSTING.md) on the lease
   thread after binding to the active streams and checking the preset.
   Keep PCM running until the end of the session. After closing both
   streams the only allowed operation on the bound instance is DESTROY.
   Record the source output on a separate track at 100% Mix.
   Check that DSP stays Connected after buffering. Serve saves only the
   initial 24,576 calibration frames.
3. Close the Ardour project and send a single `S` byte on stdin. Require
   exit zero, `STOP 0`, a nonzero connection and period count, and both
   `faults=0` and `plugin_failures=0` in the summary. Reject any
   `PRESET_MISSES`. Verify a non-silent,
   aligned recording with gain reduction. Confirm device closure and
   restoration through the supervisor. On any failure stop, preserve
   diagnostics and verify cleanup before another attempt.
