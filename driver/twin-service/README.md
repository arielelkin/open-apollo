# Twin MkII DUO desktop service

This optional systemd socket handles one desktop user's cold Twin session.
The socket listens at boot. Only an explicit client request can load the
module. Installation leaves PCI, audio devices and the running kernel alone.
For the per-user launcher and audio tools, see
[Console desktop audio](../../console-rs/README.md#desktop-audio-on-linux).

The [driver limits](../TWIN-MKII.md#duplex-mode) apply. This profile needs a
single Twin MkII DUO on PCI, a translated IOMMU domain, the supported firmware
revision, 48 kHz internal clock and the S/PDIF layout. The [desktop
profile](../TWIN-MKII.md#desktop-session) preserves physical settings.
The worker checks the panel format, transport and monitoring routes.
It does not set levels, mute, change sources or enable phantom power.
Keep sources quiet during cold startup. An analog strip can pass audio
briefly before the DSP receives its zero monitor weights.
Keep powered speakers off until the clock and audio routes are stable.
Switch them off before shutdown or a clock change. A recorder on MON L/R
picked up brief pulses at power-up and during a 44.1 to 48 kHz change
even with MON muted at minimum.

## One-time setup

Use a trusted checkout on a systemd desktop with logind, udev, kernel headers,
Python 3.9 or later, kmod and the ACL tools. The module must be loadable under
the host's signing policy. Review the checkout and build before installation.
The administrator is trusting both the installer and the local kernel code.

Build for the running kernel using [the build guide](../BUILDING.md). Use
only the build step. The general PCI installer, DKMS and `make install` enable
automatic binding and conflict with this service. An existing worker,
overlapping PCI rules, auto-loadable module or competing firmware directory
will also block setup. The installer leaves existing installations in place.

Supply the directory containing your own `0eb.bill`, `0da.bill`, `0a5.bill`,
`0c2.bill` and `12b.bill`. Only these five files are copied. The
[public catalog](../../console-rs/crates/oa-assets/data/firmware-pins.json)
lists their known SHA-256 digests. The files are never distributed here.

From the repository root, as the intended desktop user, run

```sh
make -C driver
sudo scripts/install-twin-service.sh --uid "$(id -u)" --firmware-dir /path/to/your/dsp
```

The installer pins the local `driver/ua_apollo.ko` and checks its name,
running kernel release and required parameters. The module and firmware stay
in root-only files under `/usr/lib/open-apollo/twin-service`. The two system
units go into `/etc/systemd/system`. Only `open-apollo-twin.socket` is enabled.
The public `protocol` file in the service directory identifies version 3.
Install the matching app, broker and service together while idle. The app
checks both the installed version and the worker greeting before loading.
A version 2 worker cannot check the shared memory budget for a proposed
input chain and would close the insert control channel on that request.
The default desktop profile keeps software MIC/LINE switching and MIC preamp
edits disabled. Select MIC or LINE and set MIC gain on the front panel.
Recording and playback remain available in the same session.
Remove older services using their original installer before switching versions.
The worker checks the connecting UID and requires that account to be active
on the local seat at startup and when granting access.

After a kernel change, remove the idle installation with its original
checkout and repeat setup with a freshly built module. Removal refuses a
busy driver, an unresolved session, unexpected files, hard links or changed
units.

```sh
sudo scripts/install-twin-service.sh --uid "$(id -u)" --remove
```

If socket activation fails, the installer tries to disable and stop the
socket before removing its files. If that stop fails, the installation
stays in place. Resolve the systemd error and retry `--remove` while idle.
If only the final daemon reload fails, the files are already gone. Run
`sudo systemctl daemon-reload` when systemd is available or repeat setup.

To inspect a private copy without privileges, append `--stage NEW_DIRECTORY`
to the install command and omit `sudo`. This still requires the module and
all five firmware files. Keep the staged tree private. Staging skips host
conflict checks and never contacts systemd.

### Optional MIC gain

For gain control on inputs already set to MIC, append `--allow-mic-gain` to the
installation command. This requires a build with `mkii_mic_gain`. Older
builds still work without this option. The private `mic-gain` file pins the
reviewed module digest. The worker checks it at `prepare` and `load` before
passing `mkii_mic_gain=Y`. The client cannot request this permission.
The separate `--allow-idle-clock` option can be used alongside it.

Select MIC on the front panel. Software can adjust either eligible input
from 10 to 65 dB regardless of which control the physical encoder selects.
The inputs must be unlinked, with phantom off and no plug-in ownership on
the addressed input. The front Hi-Z jack overrides input 1 only.
`mkii_mic_controls=N` and `mkii_source_switch=N` keep MIC low cut, polarity,
PAD and source changes unavailable in software. Isolate outputs and disable
input monitoring during testing. Gain changes can reach headphones even
when MON is muted.

### Optional preamp edits

Update the mixer, Console and CLI together before enabling this option.
Older clients can reject the entire control list when it contains a new
combination of permissions.

Append `--allow-preamp-edits` to enable MIC gain, low cut and polarity on
inputs already set to MIC, plus link and unlink for a matched pair of rear
LINE inputs. This requires a build with `mkii_preamp_edits`. Choose one preamp
option per installation. Each can be combined with `--allow-idle-clock`.

The private `preamp-edits` file pins the reviewed module digest. The worker
checks it at `prepare` and `load` before passing `mkii_preamp_edits=Y`.
`mkii_mic_gain`, `mkii_mic_controls` and `mkii_source_switch` stay disabled.
Use the front panel to change input source, MIC PAD or phantom power.

The MIC edits use the same per-input conditions as the gain-only option.
For LINE link and unlink, both rear inputs must be set to LINE with matching
gain, PAD, low cut and polarity. Keep phantom off on both inputs and the
front Hi-Z jack empty. Both inputs must be free of plug-in ownership.

### Optional guarded preamp relays

Append `--allow-preamp-relays` to enable guarded MIC/LINE source and MIC PAD
switching on both inputs, in addition to the preamp edits above. Choose this
option by itself or with `--allow-idle-clock`. Use matching mixer, Console and
CLI builds.

Staging, installation, `prepare` and `load` require a module that reports
`mkii_relay_profile=1` through `modinfo` and has all required parameters.
The single private `preamp-relays` file pins the module digest. The worker
verifies it before loading with `mkii_controls=3`, `mkii_preamp_edits=Y`,
`mkii_source_switch=Y`, `mkii_mic_controls=Y` and `mkii_mic_gain=N`.

The four MIC/LINE and PAD writes require a native 48 kHz start. The
[live plug-in owner](twin_service/worker.py) requires this even with
empty insert slots. Only a session without an insert owner can use the
optional idle clock conversion. After conversion the stream runs at 48 kHz
but the [driver](../ua_mkii_controls.h) withholds MIC/LINE and PAD for
the entire session. Changing HP level or selecting PREAMP cannot enable
them. Gain, low cut, polarity and LINK remain available under the
preamp edit conditions above.

At startup the live insert profile still requires both outputs at minimum
and MON muted. During use the `relay_mode parked_pair` profile accepts
MIC/LINE and MIC PAD on either strip at any valid HP level and with any
physical selector position. Either peer can remain on MIC. A confirmed
input chain can stay in place. Mute MON at minimum, switch off both direct
sends and stored 48 V supplies, unplug Hi-Z and clear LINK, DIM, MONO,
ALT and talkback. Both gains must be 10–47 dB. Let the change settle
before the next edit. LINK still requires matching LINE strips without FX.

The 48V indicator reports the stored MIC setting, including when LINE
is selected. The relay permission alone keeps it read-only. The
[cold-start phantom resync](../ua_strips.c) still excludes the Twin MkII.

Earlier drivers require HP at minimum, an unoccupied input, a LINE peer
and MON selection unless `relay_focus monitor input1 input2` also permits
PREAMP. Separate [parked pair checks](../TWIN-MKII.md#micline-selection)
covered a MIC peer with empty slots and a loaded MON effect with HP
one step above minimum. Both sends were off.

On one Twin MkII DUO at native 48 kHz, the CLI verified MIC/LINE and
PAD on both inputs and matched LINE linking with the earlier combined
permissions. After upgrading the service, the installed Console exercised
the [guarded profile](../TWIN-MKII.md#micline-selection) on the same unit.
The CLI showed both source and PAD changes and four link and unlink cycles.

### Optional manual 48V

**Software checks only.** Leave this off for ordinary installations pending
physical validation. For an attended check, add `--allow-manual-phantom`
to a matching `--allow-preamp-relays` installation with live input inserts
(`--live-inputs`). The installer requires the module's `mkii_manual_phantom=1`
capability and pins its digest in `manual-phantom`. The worker checks the pin
before load and grant. Change permissions between sessions. Removing the
marker does not revoke a running session.

The worker never turns 48V on or off. Only an explicit, addressed
[Console or CLI edit](../../mixer-engine/PANEL-MONITOR.md#manual-48v)
can request a change. The [driver](../TWIN-MKII.md#manual-mic-phantom-power)
checks each request. Clear the input inserts and direct sends before
switching 48V. After confirmation you can use inserts and monitoring with
a powered microphone. The stored flag cannot prove voltage at the XLR.
Turn phantom off before connecting or disconnecting XLR as described in the
[Twin MkII manual, page 23](https://media.uaudio.com/support/manuals/hardware/Apollo%20Twin%20MkII%20Hardware%20Manual.pdf#page=23).
Check both flags are off before quitting. A powered flag can persist across
shutdown and block the next live session. Use the physical panel if needed.
Warnings about an unconfirmed change belong to the running session.
If the owner exits, check the physical switches before changing XLR cables.

### Optional cold clock change

Some cold starts report an internal 44.1 kHz firmware clock while the host
requests 48 kHz. By default, the worker refuses this start. If two checks
confirm a parked, never-started Twin, it unloads the idle driver and requires
a normal removal record before releasing the lease.

For a build with the `mkii_clock_48k` kernel gate, the administrator can append
`--allow-idle-clock` to the installation command. This opt-in setting
records the module digest in the private `idle-clock` file. It applies to each
fresh cold session of that installation. The desktop protocol stays the same.

Before starting from 44.1 kHz, mute the monitor at minimum, turn headphones
to minimum and switch off dim, mono, talk and both phantom supplies. The
worker checks private, closed PCM devices, idle sends, empty strip pools,
and one 44.1 kHz DSP acknowledgment. On `start` it can then request 48 kHz
once with transport stopped. It requires the clock acknowledgment, a locked
48 kHz firmware reading, delivery to both DSPs and a verified kernel record
before starting strips. Any observed loss and return of lock must be confined
to this change. A failed clock request leaves the driver isolated with the
lease held. The worker never retries. Native 48 kHz starts skip this step
and preserve physical settings.

### Optional 1176 for DAWs

The [desktop insert](../TWIN-MKII.md#desktop-virtual-1-with-dry-inputs)
keeps normal stereo playback and dry recording alongside one mono
1176LN Legacy. It needs an authorized board, the matching VST3,
Python 3.10+ and the [private runtime bundle](../../mixer-engine/NATIVE-HOSTING.md#building-the-private-1176ln-bundle).
On a Twin MkII DUO the combined profile recorded a dry vocal in Ardour
while hosting the licensed insert, then played the track through headphones.
See the [export and recall results](../../vst3/README.md#record-compress-and-export-in-ardour).

On a fresh system, follow the [Console prerequisites](../../console-rs/README.md#desktop-audio-on-linux)
and [build the VST3 and desktop worker](../../vst3/README.md#build-and-test-offline).
For this configuration use the following installation steps in place of
the basic service and launcher commands. Back up any existing installation
and use its normal removal procedure first.

```sh
make -C driver
sudo scripts/install-twin-service.sh --uid "$(id -u)" --firmware-dir "$WORK/firmware/dsp" \
    --allow-preamp-relays --legacy1176 "$WORK/plugin"
scripts/install-uaconsole.sh --desktop-audio --legacy1176 build-vst3/bin/Release/oa-1176-desktop
```

This installation adds `CAP_SYS_ADMIN` to the service's capability
bounding set for the driver's plug-in ioctls. The service verifies the
module and bundle digests, queries board authorization and holds the raw
device. It stages the three private modules only around instance creation.
The unprivileged audio worker gets a dedicated control connection for the
five Legacy controls and meter. Neither Console nor the DAW receives the
raw descriptor. Keep the bundle, extracted artwork and packages containing
them private.

The Console installer copies the matching VST3 into `~/.vst3` (or
`DIR/.vst3` for `--prefix DIR`). Move a different manually installed
copy outside that search path first. Rerun the same command after
an interrupted installation. Reinstalling without `--legacy1176`
removes the managed VST3 and helper, so keep that option for projects
using the insert. With both packages provisioned in the fixed-title configuration, Console requests
`prepare-1176` by default.
An explicit **1176 for DAWs** choice persists across launches. Turn it
off while disconnected for ordinary tracking with direct input monitoring.
Even with `--allow-idle-clock` installed, the insert requires
native 48 kHz. A failed clock, licensing or placement check cannot fall
back to an unprocessed signal. See the [Ardour workflow](../../vst3/README.md#record-compress-and-export-in-ardour).

On shutdown the owner withdraws discovery and quiesces parameter and
meter work, then drains the duplex process before releasing the DSP
instance and strips. Leave the hardware connected if teardown cannot
be verified and follow the [interrupted session guidance](#interrupted-sessions).

### Additional DAW inserts

The [mono profiles](../../vst3/README.md#additional-mono-inserts) use the
same transport and service. Each requires a matching worker, VST3 and
private directory generated from a licensed installation. Pass one
`--classic "$WORK/gray"` per additional directory to the service installer
alongside the Legacy options above. Only recompiled, pinned data goes
into the system service. Keep the mapper and vendor libraries outside it.
The Console installer automatically pairs the additional service markers
with complete builds. A marker alone never grants authorization.

Ampeg SVTVR Classic is a staged mono DAW profile for offline validation.
It requires an explicitly supplied, reviewed `ampeg` directory, the
four-lane live service and a driver reporting both `mkii_grid=1` and
`mkii_ampeg=1`. The service checks the driver when copying it and again
before loading it. Each placement still requires the matching
`desktop-ampeg` pin and board authorization. There is no fixed session
or physical input profile for this title. Wet audio and latency remain
unverified.

For Pultec EQP-1A Legacy, add `--classic "$WORK/eqp"`. The installer
selects the pinned startup, control bank and seven additional modules.
For a fixed EQP session, the service supplies both `mkii_classic=10` and
`mkii_insert_render_id=2067` to the matching driver. The mono Virtual 1
path has only been tested offline. Hardware wet response is unverified.

Without `--live-inserts`, select one installed title in Console while disconnected. On connection,
the service checks the board for that title's family and the driver checks
again before creating the exact selected program. The cold probe admits
one instance. A second title needs another probe. To remove an installation
with `--remove`, use the matching checkout before changing the profile pins.
Recovery can identify a complete staged set of modules. If an interruption
left only a subset, preserve it for inspection and follow the interrupted
session guidance. Never force release of a live instance.

The Console installer and desktop catalog hold both AKG BX 20 layouts,
1176LN Rev E and all Precision Mix Rack layouts out of ordinary user
staging. A matched opt-in can add the three measured mono time effects
to the DAW catalog. See the [isolated
diagnostic profiles](#isolated-diagnostic-profiles) and the [paired BX 20
diagnosis](#bx-20-diagnosis).

### Change the DAW insert during one desktop session

This opt-in mode targets the Twin MkII DUO at native 48 kHz. It keeps both
inputs and stereo playback on the same duplex transport. By default
one effect uses the mono Virtual 1 lane.

Build `oa-live-desktop` alongside the existing VST3 and helper targets in
the same configuration. Add `--live-inserts` to the service installation
above, keeping `--legacy1176` and `--allow-preamp-relays`. Include each
additional licensed profile with `--classic`. Use the same Console installer
command as above. The installer checks the driver's live feature and
binds the `desktop-live` permission to that exact module. Console starts the
live host automatically. Choose the VST3 in the DAW. Remove the instance to
free its lane. Bypass leaves the instance loaded.

The live profile has no plug-in switch in the mixer. For diagnostics the
existing `open-apollo/desktop-1176` file in the user's XDG configuration
directory still accepts `off` followed by a newline. This also disables
Console input inserts for the next connection. Remove that preference, or
set it to `on` with a newline, to restore automatic loading. A previous
fixed-title selection also enables the live host.

For **two simultaneous mono instances**, add `--live-lanes 2` alongside
`--live-inserts`. This option requires driver metadata
`mkii_live_lanes=2` and binds the extra `desktop-live-2` permission to the
same module. It reserves both Virtual 1 and Virtual 2 on DSP 1, each
with its own control socket. It excludes BX 20. Both instances can use
the same licensed title. The second instance still requires fresh
authorization. Shared effect modules upload once and release on the last
reference. A zero-release retirement still requires a confirmed fence.

The separately gated `--live-lanes 4` profile reserves all four Virtual
channels. It requires `mkii_live_four=1` in the module metadata and the
`desktop-live-4` permission. The service passes `mkii_live_lanes=4` with
Virtual mask 15. Two analog and four Virtual strips remain present even
when the DAW releases every effect. Only one placement can be pending.
A full set leaves the next processor waiting. A pending mono insert
passes latency-aligned dry audio. A pending fully wet reverb sends
silence so the dry path stays at its original level. Stop transport
and wait for admission before exporting.

The four-lane profile supports mono and [stereo DAW inserts](#stereo-effects).
Placement depends on aligned free lanes, available DSP memory and board
authorization. Software tests cover allocation, reuse and simulated
audio. A Twin trial also verified one stereo Pultec alongside a mono
1176LN Legacy with transport stopped. The two-lane session has measured
simultaneous mono effect audio during playback. On the four-lane
profile, Ardour recorded [two serial mono inserts and a stereo
bus](../../vst3/README.md#more-than-one-effect-on-a-track) in separate passes.

#### Why this profile places inserts on DSP 1

The Twin uses DSP 0 for board authorization and mixer commands. The
live profile checks for empty plug-in pools there. Analog and Virtual
strips, their insert carriers and the return taps are on DSP 1. A recorded
DUO session showed 1.20% utilization on DSP 0 and 14.59% on DSP 1, with
all 14 loaded modules on DSP 1. These are one session's readings.
They do not measure how many more instances would run.

A second placement target needs a confirmed audio route to and from
DSP 0, compatible addressing, resource accounting and teardown that
protects the mixer. No such route has been verified on this Twin.
Changing only the destination DSP or removing the pool check cannot
supply it. The four Virtual lanes are a separate constraint of the
current duplex map. A mono DAW effect needs one lane and a stereo
effect needs an aligned pair. Physical effects share DSP resources
but use the input strip's taps.

#### Direct monitoring

**Direct monitoring during live inserts** is disabled by default.
Add `--live-direct` alongside `--live-inserts` to offer it with a
matching driver and Console.
The installer pins `desktop-live-direct` to the module digest. The worker
sets `mkii_live_direct=Y` only for a live session. Fixed inserts retain
their existing restrictions.

Both sends start off. With outputs isolated and headphones at minimum,
enable **Input monitoring** on the desired physical input in Console.
Leave DAW software monitoring off for that input to avoid an echo.
The physical sends are centered and feed MON and headphones. Switching
a send on or off leaves the recording tap unchanged. MON mute alone
does not silence headphones. All Virtual
monitor sends must stay at zero. Console withdraws plug-in access before
clearing active sends and requires confirmation before stopping audio.
If shutdown cannot confirm silence, lower the headphone and monitor
levels on the Apollo immediately. A partial write can leave one side
audible even if the cached gain reads zero. PCM stop and strip removal
do not issue direct gain writes. After an interrupted shutdown, treat
both paths as live until the unit is powered down. An unconfirmed DSP send
quarantines both DSPs for this profile until a cold start. Follow the
[interrupted session guidance](#interrupted-sessions) before reconnecting.

#### Console input inserts

The optional Twin MkII DUO profile supports up to four serial **Audio FX**
on each unlinked MIC or LINE input. The ordinary catalog defines 44
physical input profiles for 22 mono titles, one REC and one MON per title. Both
inputs start empty in **MON**, with input monitoring off. Click the empty slot and type to filter
the list. Pick a title to load it. The [CLI](../../docs/console-fx.md)
can operate the same slots without opening a window.

| Choice | What reaches the recorder | What direct monitoring plays |
|---|---|---|
| Empty or bypassed | Dry input | Dry input |
| UAD REC · Print FX | Processed input | Processed input |
| UAD MON · Record dry | Dry input | Processed input |

The **MON** or **REC** setting applies to the whole strip. MON records
before the first effect. REC prints after the last active effect
to every application recording that input. Removing an effect later
cannot undo processing in existing takes. A DAW track insert works on
the audio the DAW received.

Click the name to edit, the arrow to replace, or × to remove. The power
icon bypasses the slot by releasing the effect and retaining its settings.
Changing the order, adding, removing, bypassing, resuming or changing
the recording mode rebuilds the active chain on that strip. This can
briefly expose the dry input and restarts the processors. Check the
reported active effects and restored settings after a refusal.
With `input_fx_live_edit 1`, leave **Input monitoring** enabled.
Parameter edits apply live. A chain rebuild briefly silences the affected
send and restores it only after confirming the chain and the input.
If the source changed or the operation stopped partway through, check
the send, mode and effect settings before continuing. Make structural
changes between takes, especially when printing REC. Older combinations
require turning the send off first. A physical MIC/LINE change can leave
a stale source binding. Restore the original selection or silence the
send and remove the old chain before reloading.

The editor uses locally imported
artwork when available. It previews gestures until the DSP confirms or
declines the change. A missing meter sample blanks the needle.

| Mono effect | Console controls |
|---|---|
| 1176LN Legacy | Input, Output, Attack, Release, Ratio and gain reduction |
| Neve 88RS Legacy and Neve 88RS | EQ, gate, compressor, filters, polarity, routing and output on the extended banks |
| Other explicitly provisioned input effects | The installed parameter bank, listed by `oa-daemon-client fx --json status` |

Both Neves load with EQ **Out**. Select **In** to hear the bands.
The extended bank has 38 parameters on Legacy and 39 on the newer
edition. An older installation can still expose just the five EQ
controls. An insert leaves the physical preamp and Unison alone.

**88RS meter diagnostics are off by default.** For an attended check,
`--neve-meter-specs DIR` selects the local panel specifications for the
installed Neve profiles. It requires a driver with `mkii_neve_meters=1`.
The installer checks each spec digest and binds the `desktop-neve-meters`
permission to the module. The worker verifies both before enabling reads.
Each poll reads one contiguous block on the running effect's first private
row. Legacy reads words 183–184 for compressor and gate. The newer strip
reads 139–144 for the lamp, stereo compressor and gate, and output. The
owner applies the local curves and takes the larger calibrated reading
of each stereo pair. Console and VST3 receive the resulting artwork frame
indices. On one Twin at 48 kHz, the newer 88RS in MON on LINE 1 reported
output frames 1 → 4 → 1 through the CLI as a two-tone signal started and
stopped. At 62 dB LINE gain the recorded components were each near
−33 dBFS. A separate pass at 37 dB gain, with each component near
−58 dBFS, returned fresh zeroes throughout. Neither result
establishes a dB scale, detector behavior or VST3 meter response.

Use Save to retain the order, bypass states and confirmed parameters for
an input. Recall starts in MON, even for a saved REC strip. Printing that
strip again requires an explicit choice. DAW presets and automation
belong to the separate VST3s.

The four processing units are shared across both inputs and the DAW.
Two active mono effects on input 1 leave at most two units for the DAW.
A stereo DAW insert needs an aligned pair of free lanes. Bypassed
Console effects use no DSP capacity. A chain must also fit a single
1,016-word startup, the record tap delay and available DSP memory.
For example, four 1176LN Legacy inserts fit the startup limit. Two
modern 88RS inserts on one strip exceed it. Before replacing a working
strip, the broker and service check the proposed chain against the other
tracks. The service uses the same pinned recipes as LOAD. This check
reserves no capacity. Another track may acquire resources before LOAD,
so check the actual receipt after changing a chain. Update the service
and the desktop helper together.

Each chain uses one driver handle. The service checks every title's
authorization and confirms the recording taps and directory IDs before
and after starting the chain, then again after each edit.

To prepare private startup data, run `mixer-engine/tools/build_input_1176.py`
twice as the desktop user with `--bundle` pointing to the mono mapper JSON,
`--module-store` to the extracted DSP module store and `--dsp` to the
strip Bills directory. Use `--mode rec --out "$INPUTS/rec"` and
`--mode mon --out "$INPUTS/mon"` in separate runs. Use the same licensed
1176 resources as the Virtual profile. Keep all generated data private.
Add `--live-inputs "$INPUTS"` to the service install with `--legacy1176`,
`--allow-preamp-relays`, `--live-inserts --live-lanes 4` and `--live-direct`.
To include either 88RS edition, also generate its [mono profile and
matching input bundles](../../mixer-engine/NATIVE-HOSTING.md#neve-88rs-on-a-twin-input).
Add `--classic "$WORK/neve88legacy"` or `--classic "$WORK/neve88"`, or
both. Each selected edition needs both input modes when `--live-inputs`
is present. Install the matching bridge, service and Console together.
The service requires a driver with `mkii_input_chains=1` for live inputs.
The installer publishes `desktop-live-chains` after staging the input data.

Additional input titles require a matching driver with
`mkii_input_classics=1`. Build the authorized mono Virtual profile first.
For a title listed in `build_input_1176.py --help`, use the same source
bundle, module store and DSP directory as for its Virtual profile.
Supply `--key "$KEY" --virtual "$WORK/$KEY"` and generate both
`--mode mon --out "$INPUTS/$KEY-mon"` and
`--mode rec --out "$INPUTS/$KEY-rec"` in separate runs. Add
`--classic "$WORK/$KEY"` to the service install. Both filesets must
match the approved start and parameter bank. Omitting both input
directories keeps the title DAW-only. Presence of an authorization
alone does not qualify a title on either path.

**Input measurements on one Twin MkII DUO at 48 kHz**

- With input monitoring enabled on LINE 1, the CLI loaded a 1176LN
  Legacy, changed Output, bypassed and resumed the effect, replaced it
  with Neve 88RS and cleared the slot. The send returned active after
  each change. The two dry input channels matched within 0.02 dB at
  100 Hz and 1.5 kHz in each settled MON take. Each monitor output was
  compared with its level before the first insert. Both dropped by
  2.42–2.51 dB with the Output edit, returned within 0.2 dB of the
  reference on bypass and dropped by 2.29–2.41 dB on resume.
  The default Neve and empty slot were within 0.31 dB of the reference.
  A separate REC take printed a 2.49–2.58 dB cut on input 1 relative to
  input 2. Edits occurred between takes. We did not measure how long
  the send paused during a rebuild.
- With two 1176LN Legacy inserts on LINE 1, an external recorder measured
  about 8.8 dB of attenuation at MON while the input recording stayed dry.
  Bypassing each insert separately left the other cut measurable. The CLI
  moved the second slot first, selected REC and printed a similar cut
  on LINE 1. After clearing and recalling the saved REC chain the strip
  returned in MON, with the wet monitor signal and dry recording restored.
  The two gain cuts alone cannot distinguish signal order.
- Both Neve 88RS editions changed the recorded EQ and high-pass response.
  A previous 88RS (2190) startup accepted edits without changing audio.
  The corrected profile printed EQ and bypass restored dry audio.
  With 88RS Legacy in MON, the external recording captured the EQ while
  the two input recordings matched within 0.01 dB at both test frequencies.
  A stereo 1176LN Legacy was processing a separate Ardour bus at the same
  time. This used three effect units.
- Short REC comparisons also measured changes with 1176SE Legacy,
  1176 Rev A, 1176AE, LA-2A Gray, Silver, LA-2, LA-2A Legacy, Maag EQ4,
  Helios Type 69 Legacy, Pultec-Pro Legacy and UA 610-B. Each cleared
  back to dry. Pultec-Pro used a combined frequency and dip edit.
  The separate EQP-1A Legacy wet response remains unverified.

These comparisons used 100 Hz and 1.5 kHz tones. One 88RS high-pass
capture exceeded the dry reference stability limit at 100 Hz
(0.634 dB spread against 0.6 dB). Its roughly 20 dB differential cut is
indicative. The tests do not establish dynamics curves, every control,
the corresponding DAW layouts or reliable operation at maximum capacity.

Separate preamp measurements used a steady 440 Hz microphone signal
and a matched LINE pair. At 32 dB MIC gain, input 1 PAD reduced the
recorded tone by 21.0 dB. With PAD off, lowering gain one step reduced
it by 1.04 dB. On LINE 1 the low cut attenuated 50 Hz by 9.16 dB relative
to LINE 2 and left 1.5 kHz within 0.02 dB. Polarity reversed both tones
by approximately 180° relative to LINE 2. Disabling each control restored
the reference. These measurements cover the tested points only.

#### Isolated diagnostic profiles

The service can admit a privately staged, pinned Rev E or Precision Mix
Rack profile on the four-lane live transport. Each must run as the sole
insert, including across DAW and physical inputs. Rev E has a mono DAW
profile on Virtual 1 and separate mono REC and MON profiles on either
physical input. The service requires `mkii_reve=1` and additionally
`mkii_input_reve=1` for the physical profiles.

Precision Channel Strip, Delay Mod, Delay Mod L and Reflection Engine
each have mono Virtual 1, stereo Virtual 1/2 and mono physical REC and
MON diagnostic profiles. The service installer uses `--precision` to
bind the opt-in to a driver with `mkii_precision=2` and grid support.
Revision 2 pins the Channel Strip startup with EQ active and first edit
sequence 112. Revision 1 drivers reject those plans at CREATE.
Admission also requires the matching profile marker. Physical use needs
its own marker and the matching mono bank. The service and driver query the
board independently for a current Precision Mix Rack grant (2064)
after checking the selected profile. The DSP directory and placement
receipt keep the selected effect's render ID. Delay Mod and Delay Mod L
share a render ID and require distinct pinned startups and banks.

To offer the three measured mono effects to DAWs, stage only the
desired subset of `pdelay`, `pdelayl` and `preflect` from the Precision
family. Use `--precision --live-inserts --live-lanes 4`, adding
`--classic "$WORK/precision/pdelay"` and the corresponding
arguments for other titles. Keep physical Precision profiles out of
this installation. Other families can stay installed. The installer
writes `desktop-precision-daw-v2` for discovery only. A matching
`oa-live-desktop --list-titles` must include every selected VST3.
Rebuild the VST3s and helper together before updating. An older
diagnostic marker cannot enroll titles on its own.

Admission checks the pinned startup and readbacks. Parameter changes
require a matching readback before the service confirms them. A physical
edit also rechecks the recording and monitoring routes. The Precision
DAW delay and reflection returns require a quiet return at activation
and before lane reuse. A return that stays active holds its lane or pair
until stopped retirement. Software tests check denial, edit and release
paths. On the Twin the [three mono time effects](../../docs/plugin-qa/coverage.md#isolated-daw-results-31-december-2026)
responded to DSP Mix, passed aligned host bypass and released cleanly.
Other parameters, repeated load, recall, stereo and physical input use
remain unverified. Channel Strip and Rev E need a new hardware pass. See the [offline plan checks](../../mixer-engine/NATIVE-HOSTING.md#precision-mix-rack-diagnostic-plans).

#### Stereo effects

The [ordinary DAW catalog](../../vst3/README.md#stereo-daw-inserts) has 25
eligible mono layouts and 25 eligible stereo layouts. For each stereo title, generate
the [private paired profile](../../mixer-engine/NATIVE-HOSTING.md#building-stereo-daw-profiles-offline).
Build the matching VST3 and shared live helper. Add
`--live-inserts --live-lanes 4 --classic eqpst="$WORK/eqpst"` to the service
installation, substituting the selected stereo key and its directory.
Repeat `--classic` for additional titles. Each directory must have both
`12` and `34`, with the startup and control bank for that pair and
identical effect module files across the two directories.

Every four-lane installation needs driver metadata `mkii_live_four=1`
and `mkii_bx20st=1`. The latter covers allocation rollback. Each stereo
title also needs its own driver marker, such as `mkii_eqpst=1` for
`eqpst`. Grid-based profiles need `mkii_grid=1`. Each CREATE checks a
current board grant for the exact title.

A stereo instance has one handle and one set of controls across Virtual
1/2 or 3/4. Both channels must calibrate at matching delay before
activation. RealVerb-Pro and CS-1 also wait for a quiet return at startup
and before lane reuse, on both channels for a stereo instance. If a tail
fails to settle, the affected pair stays reserved until stopped retirement.
The [stereo EQP-1A Legacy trial](../../vst3/README.md#stereo-daw-inserts)
verified routing, calibration and release on a Twin with transport stopped.
The [stereo 1176LN Legacy](../../vst3/README.md#stereo-daw-inserts)
also processed an Ardour bus during playback. The other eligible stereo
profiles have software coverage.

##### BX 20 diagnosis

The Console installer and desktop catalog exclude both AKG BX 20 classes,
even if a service marker remains from an earlier test.
The [paired BX 20 data](../../mixer-engine/NATIVE-HOSTING.md#rehearsing-a-paired-bx-20-offline)
remain available for offline diagnosis.

On the Twin MkII DUO the first paired BX 20 START on Virtual 3/4 ended
with `-ESTALE` after the two mono inserts had started. Do not retry
that session. The command queue had advanced through all nine entries.
START requests no reply, so the queue position alone cannot identify
the active input routes. DSP 1 owns both analog strips, all four
Virtual strips and the inserts. Resetting that DSP would interrupt
all of them.

A second run with only the stereo BX 20 on Virtual 1/2 completed the
staged checks and submitted START. The first running route read timed
out. The earlier capture covered control changes after Resume and omitted
the cold tank initialization. A third, isolated build restored the ordered
initialization and passed this read. Other differences between runs
prevent attributing the timeout to any single missing store.

In that stopped Ardour 9.8 check on a Twin MkII DUO at 48 kHz, the board
authorized one instance on Virtual 1/2. Left and right each measured
4,629 frames on the dry calibration signal. The service confirmed the
quiet return, retired the instance and returned all four memory pools
to their previous usage. DSP 1
completed 1,263 transactions before strip teardown, with 6,256 writes,
7 module releases and no timeouts. Neither audio stream stopped during
the test. This establishes startup and release only.

A second session measured a [spring response, bypass and predelay change](../../docs/plugin-qa/coverage.md#isolated-daw-results-31-december-2026).
The active channels were identical at the centered pan settings. Keep
both BX 20 layouts out of everyday installations until separation, tail
handling and recall have been verified.

The diagnostic requires an explicit `UA_BX20_DIAGNOSTIC` module build
with an ordered private digest table generated by
[`bx20_pins.py`](../bx20_pins.py). The module accepts only the pinned
stereo startup on the first pair with no peer. It checks every staged
page and sampled reply before START. The manager refuses that bank if
the diagnostic module marker is absent. A normal build contains no
private bank or digest table.

Use the same revision of the VST3, helper, service and driver for the
linked pan check. Both `mkii_bx20_cold=1` and `mkii_bx20_pan=1` must be
present. The sixth control switches between Center and Wide. The helper
identifies this layout on LOAD with class field `0x060b` (six settings,
class 11). ACTIVATE and RELEASE still use 11. The new owner declines
the old untagged LOAD. An old owner can end the connection on the new
tag. Neither combination should stage an incompatible effect. Confirm
separate wet channels and a fresh session recall before considering a
shared arrangement.

An "unproven" transaction and quarantine identify an uncertain write.
Neither `-ESTALE` alone nor a missing log proves nonpublication. The
owner can also lose its epoch after a successful transaction. For a live
START that goes stale inside `ua_xact_run()` after publication, check
`phase=poll` or `phase=retired` and `check=` in the kernel log. A rejected
register check also records the original sample. A clean later snapshot
cannot verify a prior route change. Keep the affected DSP quarantined
after an uncertain write. A refused, unpublished START still owns its
staged resources until verified retirement.

On the four-channel profile, if the stereo BX 20 START returns `EBUSY`,
the owner checks that the same pair is still staged and that its peers
are unchanged. Only then can it retire the pair once, confirm the
remaining occupancy and report the insert as denied. It never retries
START. This local cancellation has been tested with simulated failures
only. Any uncertain outcome still stops live use.

One class 11 instance occupies Virtual 1/2 at lane index 0 in an empty
four-lane session. Virtual 3/4 and peer placement tests run offline only.
The owner confirms the stereo matrix and prepares dry calibration on both
channels. After restoring Wet Solo the owner sends `W` on that socket
and waits for the audio worker to confirm both channels quiet with `Q`.
The broker serializes LOAD through the final ACTIVATE reply. A DAW
cancellation during the quiet check completes the W/Q exchange before
RELEASE. Before ACTIVATE, a LOAD overlapping either reserved channel
receives a clean refusal. If the pair still carries signal at the
ten-second limit, the audio worker reports `T` during activation or
closes the pair's edit socket during drain. The pair stays silent and
reserved for stopped retirement. Other inserts can keep playing.
During W/Q, a lifecycle packet, early spring edit, loss of the worker
or invalid reply ends insert access for the connection. The owner
retains all DSP handles until stopped retirement. Console quiesce
takes priority over queued replies.

The audio worker allows ten seconds for both returns to settle. The
owner must process Q within fifteen seconds of W. The broker retains
its 30 second RPC timeout.

Separately, offline memory calculations exclude two simultaneous BX 20
instances and a BX 20 together with both an optical model (Gray, Silver
or LA-2) and a FET model (Rev A or AE). Fitting that budget does not
grant a second insert on the diagnostic profile.

##### Placement and release

A replacement can run out of contiguous space after the board
grants CREATE. Only the live four-lane driver signals a complete
pre-upload rollback with `EDQUOT`. The owner checks that the original
instance count and capabilities remain intact and retires the failed
request. The receipt includes two board queries and one admission.
There is no new handle, placement log entry or DSP 1 transaction.
Other CREATE errors, including `ENOSPC`, end the session. Physical
return and tail validation remain outstanding.

In the [two-track Ardour check](../../vst3/README.md#change-effects-with-the-daw-open)
on one Twin MkII DUO, the board admitted three instances across two
passes on one transport. Both 1176LN Legacy instances shared modules.
After the first retired, LA-2A Gray took its place. The three retirements
freed 0, 2 and 10 modules respectively. After the last retirement, with
both streams still running, the DSP memory pools and resident modules
matched the snapshot taken before the first insert. DSP 1 load
samples were 8.97% with the four strips alone, 16.72% with both 1176s
and 28.14% with Gray and an 1176. These samples describe this run only.
The other track showed no gap in the 5 ms windows measured across the
two removals during playback. Stop transport before editing the chain
to avoid a gap on the edited track.

Console requests `prepare-live`. The service opens one private raw
descriptor before PCM starts and passes a lifecycle socket to the audio
worker at `grant`. After `revoke` and `activate`, the worker may send
12-byte packets containing three native-endian unsigned 32-bit integers.
The fields are operation, sequence and class word. The upper 16 bits
of the class word contain the zero-based lane index and the lower 16
contain the title code. All lanes share one increasing LOAD sequence.
ACTIVATE and RELEASE repeat the sequence and class word for that lane.
When both are active, `ping` lists the keys in lane order, for example
`active 1176,gray`. A reply to a lifecycle packet sets bit 31
of the operation, echoes the sequence and replaces the code with the
result. Result 0 confirms success, 1 declines a LOAD with no remaining
ownership for that request, and 2 disables the insert. A lost reply
never permits a retry. The service
declines a LOAD if the local seat is inactive, the title is absent or
unauthorized, its bundle fails validation, or staging fails and cleans
up successfully. Any completed board query still counts.

1. `LOAD` (1) requires a silent lane. The sequence starts at one and
   increases for every request, including denials. The service rechecks
   the title marker and data, queries the board and stages only the
   required modules. The kernel checks authorization again at CREATE.
   A successful reply carries a new private control socket.
2. `ACTIVATE` (2) uses the same sequence and class after the worker
   measures the new path. For BX 20 the service restores wet processing
   and waits for the quiet-return acknowledgement while still servicing
   Console heartbeats and shutdown. A successful `ping` reports
   `active <key>` only after activation completes.
3. `RELEASE` (3) follows isolation of the old lane. It also retires a
   canceled LOAD before activation. The service closes the control
   socket and verifies DESTROY before accepting another LOAD.

A failed initial calibration, an unsettled BX 20 return after confirmed
wet writes, or a lost reply after a confirmed operation disables the
insert while stereo continues. On `quiesce` the service closes the worker
sockets. Any remaining healthy effect is retired after both streams close.
The service checks each placement, START and cumulative release receipt
in order, along with board-query and DSP totals. Lost device identity,
failed staging cleanup and uncertain DSP operations end insert service
and require verified physical removal.

## Session contract

The worker discovers the single UA PCI function from its kernel events. It
requires vendor and device `1A00:0002`, subsystem `1A00:000D` and a matching
full PCI slot. It rechecks these before loading the module with the selected
slot and fixed desktop options, including `mkii_controls=3`. The kernel
checks the precise model, DSP ownership, firmware and cold boot words.

One authenticated connection to `/run/open-apollo-twin.sock` receives
`ready 3` and keeps the lease until teardown. Each line contains a single
verb and normally receives `ok` followed by a space and that verb. Insert
status replies can also report `active <key>`, `inactive` or `fault`. No operation
accepts arguments. A rejected request closes the connection.

1. `prepare` verifies the installed files, stages the five private firmware
   files and installs a temporary udev rule for the selected slot. `load`
   loads the module's dependencies, rechecks the endpoint, marks the lease
   active, loads the module once and removes staged firmware.
2. Send `isolate` to check the ALSA control, capture and playback nodes.
   It clears the desktop user's exact ACL wherever present, leaves private
   nodes alone and rejects unfamiliar permissions. `start` requires private
   nodes, idle ALSA and a valid panel snapshot. It sends the ordered digests to
   the kernel gate.
3. After the strips settle, `grant` checks the live DSPs and temporarily
   shares all three nodes with the entire desktop UID. The owner opens
   its handles and sends `revoke` within 15 seconds. Existing descriptors
   stay open, but the ACLs return to private. The raw device
   remains private. `ping` is valid after revocation.
4. For normal shutdown, disable both direct sends and close
   **all ALSA handles, including control**, before `stop`. Send `remove`
   after the DSPs settle. The worker requires idle streams, confirmed
   controls, healthy transport
   and completion of two stops and five releases before unloading. With
   one or two Virtual lanes enabled, three or four strips stop and effect releases are counted
   in addition to the five shared modules.
5. On physical loss after revocation, close all handles and use `detach`
   alone. The worker requires matching registration and surprise removal
   messages, disappearance of the original nodes and an empty driver.
   It leaves a returning device unbound.

The supported desktop session has one duplex transport generation with
periods in both directions and zero xrun stops. A stop before transport
starts requires no earlier mailbox controls. Repeated starts, a partial
stream or failed health checks block normal teardown. The worker waits
briefly for journal evidence of registration, DSP completion and removal.
It checks PCI link faults on the Twin's route and DMA faults on the Twin.

## Interrupted sessions

Losing the connection never commands a live device. After a successful
`revoke`, if the owner disconnects between requests, the worker keeps the
exclusive lock and watches only for disappearance of the original device
nodes. After they vanish it attempts the same verified `detach` once.
It does not stop strips, reset PCI, bind a returning Twin or restart audio.
While the Twin remains present, no new session can take over.

On failure the worker tries to revoke temporary access and remove its staged
firmware. If `/run/open-apollo-twin.active` remains, keep speakers off and
leave isolation and the driver intact. Inspect the worker's system journal.
Avoid automatic retries, forced unloads and manual deletion of the lease.

After a crash and reboot, `prepare` and `--remove` can clear a complete
leftover stage under `/lib/firmware/ua_apollo` while holding the lock.
This requires no module, lease or isolation rule, the private root-owned
tree, the stage marker matching the installed module pin and exactly five
verified firmware files. Incomplete or unrecognized trees block cleanup.
An administrator should identify who owns the files. If confirmed to be
an interrupted stage, with the socket disabled and no worker, module,
lease or rule present, rename the whole directory to a private, unused
backup location on the same filesystem. Retain the backup for inspection
or restoration. Leave unrelated firmware in place.

## Offline tests

```sh
python3 -B -m unittest discover -s driver/twin-service/tests
```

These tests use generated files and simulated commands. They do not load a
module, access hardware or require an installed service.
