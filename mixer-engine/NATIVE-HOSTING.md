# Experimental native plug-in hosting

Experimental and off by default (driver `plugin_host=1 input_strips=1`, daemon
`--native-plugin-bundles`). It connects the daemon's insert transactions to the kernel INSTANCE
API. open-apollo ships no vendor recipes, coefficient pages, plug-in binaries or art: the runtime
bundles are built on the user's machine from their own UAD install. Users turn it on in setup
(docs/install.md, "Running plug-ins on the Apollo"); by hand:

```sh
python3 -m plugin_mapper --from /path/to/windows      # in tools/plugin-mapper; see its README
python3 mixer-engine/ua_mixer_daemon.py \
  --native-plugin-bundles ~/.local/share/open-apollo-plugin-maps \
  --preserve-hardware --require-hardware
```

## Bundles

`tools/plugin-mapper` runs each Powered plug-in DLL under Unicorn: static discovery finds its
parameter block, program loader and descriptor; execution constructs it with the user's own
`UAD2SDK.dll`, loads its Console defaults, reads the DSP descriptor, and sweeps every control
(0, middle, maximum) recording the DSP words each change writes. Parameter names, step labels
and defaults come from the installed panel specs. Every plug-in runs twice, once answering the
plug-in's channel-count query (parent 0x518/0x520) as a mono host and once as a stereo host,
because the plug-in builds a different state for each: `<plug-in>-mono-runtime-bundle.json`
and, when its descriptor is 2-in/2-out, `<plug-in>-stereo-runtime-bundle.json`, plus
`index.json` (what was built, which plug-ins are mono only, what failed and why).

`profiled_bundle_registry.py` offers each layout from its own bundle: a
`ProfiledCarrierProvider` per input for mono, a `StereoProfiledCarrierProvider` per linked
pair (1/2, 3/4) for stereo, and the chain composer (`native_chain_composer.py`). The daemon
publishes `NativeMonoSlots` and `NativeStereoSlots` per `/plugins/N`. Console normally
requires both lists to be nonempty. A host that explicitly reports `/NativeMonoOnly`
can list supported mono effects with an advertised mono slot. Assignment still checks
the exact destination, layout and rate. The board decides authorization at load time.
`native_carrier.py` builds the CREATE recipe: chain head,
Mic Input Strip (the words `driver/ua_strips.c` writes for a plain strip), then the plug-in's
rows and startup words. Control changes are planned by running the plug-in's own setter in the
emulator, so the daemon needs the mapper's Python packages and the DLL it was mapped from
(setup copies the DLLs next to the maps, `source/`). A bundle with emulator-free tables
(`<bundle>.tables`, `python3 -m plugin_mapper tables`, docs/plugin-mapping.md) is planned from
them instead: `_capture` returns a `TableCapture` (`executor/table_capture.py`, standard library
only) with the same calls, so that plug-in needs no venv, DLL or emulator worker. The daemon uses a
tables file only when its gate record passed and it names the bundle's SHA-256; otherwise the
emulator plans as before.

The emulators run in worker processes (`emulator_worker.py`; `--emulator-workers N`, default 2,
0 runs them in the daemon; plug-ins with tables use none). Building one parses the plug-in's DLL and runs its constructor,
seconds of pure Python: in the daemon's process that held the GIL and stalled the event loop for
every client (14.7 s after a load). The daemon keeps a `RemoteCapture` with the calls the
provider makes; a plug-in's emulators always use the same worker, a worker that exits is
restarted and its emulators rebuilt at their last values. Event-loop stalls over 1 s are logged
with every thread's stack.

The daemon may start before any map exists: `BundleWatcher` rereads `index.json` (the mapper
rewrites it after each plug-in) every few seconds between transactions, hands the backend the
new providers (`add_providers`) and republishes the advertisement, so a plug-in shows up in the
browser as soon as its maps land. The mapper's `progress.json` is published as
`/NativePluginMapsState`, `/NativePluginMapsDone`, `/NativePluginMapsTotal` and
`/NativePluginMapsStatus` ("Mapping plug-ins 12/37 · ~4 min left"). Each licence answer that
authorizes a plug-in without maps, and Settings > Plug-Ins > RESCAN, start the
`open-apollo-plugin-maps` user service; the mapper maps only what is authorized and not current.

Only the layouts `device_maps/native_known_good.json` lists for a plug-in are offered unless
`--advertise-all-plugins` is given. That list holds names, the live-gated layouts, the discovery family, Console latency
(samples at 48 kHz, for delay compensation) and the positions of DSP-owned words the daemon must
not verify, nothing else; it is the plug-ins that went live on an Apollo x4. Bundles,
receipts, captures and disassembly never enter the repository (`tools/check-clean-repo.py`,
rule `plugin-bundle`).

A lower-level `--native-plugin-provider FILE` loads an explicitly trusted Python provider
instead (development). It exposes `create_provider()` or `create_providers()`; the latter may
return a tuple subclass with an explicit `composer` callable. Device licensing remains
authoritative. Catalog visibility and a configured loader do not prove successful device
admission or hardware qualification.

## Hosting contract

Providers declare exact names, inputs, channel layouts and sample rates. Driver
feature bits select supported operations; an older driver never silently gains
stereo, replacement, multiple chains or compensation support.

- Independent analog input chains support mono and genuine stereo layouts.
- With CHAIN and SWAP support, a private composer can host up to four logical
  inserts per input chain. Each retains a stable public identity and its own
  controls when neighboring inserts are added, replaced or removed.
- Candidates are initialized and read back before routing changes. Replacement
  stages a candidate, swaps routing, publishes the accepted state, then retires
  the old allocation. Confirmed failures can reverse the swap; uncertain I/O
  quarantines the native session instead of claiming restoration.
- Every effect in a chain is authorized by a fresh device license query before
  allocation. Immutable chain directories cannot be rewritten through SERVICE.
- Parameter plans contain writes, exact expected observations, display values
  and proposed provider state. State is accepted only after hardware readback.
- Meter requests are explicit allowlists: scalar IDs or exact read-only opcode
  519 tuples. Arbitrary DSP locations and vendor writes are not exposed.
  User-built bundles answer them with `MeterReads`: a meter ID is the original's
  packed reference (row << 24 | word, row 0 untagged) inside the effect's own
  rows, so only IDs the descriptor's rows hold are read. Every metered panel
  spec's IDs fit its bundle's rows this way; Neve 33609's IDs land on the words
  the load gate saw the DSP change.
- Unload and owning-fd close restore retained plain input strips. Allocation
  ownership and scratch requirements include surviving and staged instances.
- Device/rate changes require a new native session. Saved slot properties never
  recreate DSP leases automatically.
- Bulk scenes, presets, undo, clock changes and link changes remain guarded.
  Slot Power needs its own provider contract; an effect's Power parameter does
  not implicitly implement slot Power.

## Virtual inputs

Native chains also go on Virtual 1-4 (tree inputs 14-17, DSP inputs 0x18-0x1b), where the
driver runs the plain Input Strip (pluginId 0x83E) instead of the Mic Input Strip. The chain
head then names 0x83E as its first member and carries that strip's m0 and four delay commons
(rows 1-5), so every effect sits four rows lower than on an analog input
(`native_chain_composer.compose`, `native_carrier.input_strip_rows`). The driver accepts it
only with `UA_FEAT2_PLUGIN_VIRTUAL_INPUTS` and only on an input whose strip is that kind;
the daemon offers the Virtual slots only then. A Virtual chain carries its own record and
monitor delays from the same compensation plan; only analog 1-4 have retained strip delay
lines. Unison stays analog. Virtual 1/2 and 3/4 link as stereo pairs; their link is refused
only while a plug-in sits on that pair.

Why: a Virtual input is a digital loopback (playback VIRTUAL n in, record VIRTUAL n out),
so a plug-in's sound, bypass and latency can be measured with no cable
(`tools/virtual-loopback.py`). The 0x83E head is inferred from the plain strip and the Mic
chain, not captured from UA; HARDWARE-SESSIONS.md session 6 is its first hardware run.

## Input delay compensation

The recovered settings are Off, Short, Medium, Medium-Long and Long, with budgets
0, 100, 200, 300 and 1000 samples. This is an adjustable input setting, not a fixed
plug-in latency. Authoritative effect latency is summed once per chain, including
stereo chains. Original group policy determines record and monitor delays.

With DELAY_COMP support, a setting change stages affected native chains, updates
and verifies all retained plain strips, swaps the chains and preserves logical
controls. Insertion/removal also recalculates affected group members. The strip
API pins the current hardware epoch and construction generation. Uncertain
outcomes quarantine the session.

A chain exceeding the selected nonzero budget publishes
`InputDelayCompOverloaded` and `InputDelayCompWarning`. Rust Console shows the
warning and a shortcut to Hardware settings. Unsupported drivers keep the
adjustment disabled. Group editing remains guarded. Retained-strip record delay is physically measured at all five budgets. Pultec
chains verify nonzero-latency record alignment and overload behavior. Monitor delay
readback passes; physical monitor-output timing remains a separate gate.

## Capability metadata

Native mode publishes `NativePluginHosting`, `NativeMaxInstances`,
`NativeReplacementSupported`, `NativeMaxInserts`, `NativeChainSupported` and
`NativeDelayCompSupported`. Each `/plugins/N` entry adds:

- `NativeLoadSupported`: an explicitly configured provider exists.
- `NativeLoadSlots`, `NativeMonoSlots`, `NativeStereoSlots`: exact available paths.
- `NativeSampleRate`: configured rate, or zero when unavailable.
- `NativeLoadHint`: a readable support limitation.

These runtime properties never change authorization or demo state. Rust Console
checks source and destination capabilities, rate, layout and occupied slots before
assignment; the backend remains authoritative if state changes concurrently.
Engines without these extensions retain their existing behavior.

## Measured development coverage

Apollo x4 at 48 kHz:

- 1176LN Legacy, 1176SE Legacy and LA-2A Legacy pass mono load/control/audio/meter
  checks, plus genuine stereo on inputs 3/4 with distinct left/right tones.
- Simultaneous stereo chains on inputs 1/2 and 3/4 pass, including removing the
  older allocation while the surviving chain continues processing correctly.
- Cross-type and same-type stereo replacement pass, including control response
  and final dry-signal restoration.
- A four-insert stereo chain of 1176LN, 1176SE, LA-2A and LA-3A passes insertion,
  control retention, middle/first removal, LA-3A gain and dry restoration.
- LN/SE/LA-2A live raw meter samples pass original display-function comparisons
  and Rust headless image checks. LA-3A's corrected original meter curve passes
  offline numeric/image checks; its live meter source remains under diagnosis.
- Pultec Legacy passes mono load, all ten controls and restoration, LF/HF EQ and
  bypass response on input 3. One/four-instance captures verify approximately
  31/124 samples with compensation Off; Short leaves about 24 samples for four
  instances, and Medium aligns the record paths. The real daemon warning suggests
  Medium and clears after adjustment. This is mono Console input coverage.
  See the [paired DAW profile](#rehearsing-a-paired-pultec-eqp-1a-legacy-offline)
  for stereo Virtual-pair coverage.
- Resource selection includes every required architecture-0/2 entry. Kind-2 data
  uses pool 2 and the original DATA upload/release contract; omitting those data
  dependencies caused the first Pultec recipe to be incomplete.

Pultec-Pro Legacy also passes mono input-3 hosting at 48 kHz: all 17 controls, measured EQ and both plugin power responses, four-insert control retention, overload warnings and physical record-delay compensation. Original-backed pure runtime math and pinned finite scalar data require no DLL/Wine runtime. Its private panel renders with all 17 parameter ordinals. The [stereo DAW profile](#rehearsing-stereo-grid-profiles-offline) uses its own Virtual startup and control bank. Physical input measurements are limited to input 3 at 48 kHz.

These results do not qualify all catalog plugins, other sample rates, absolute
analog voltage calibration, transient meter ballistics, automatic reconnect or
release-ready recipe generation. Private run artifacts retain failures separately
from passing acceptance evidence. Tests contain synthetic I/O and no vendor pages.

### Twin MkII DUO at 48 kHz

The [isolated DUO profile](../driver/TWIN-MKII.md#optional-dsp-host-on-a-cold-duo)
uses one mono insert on input 1, DSP 1, with the recording tap set at
attachment. `TwinMonoInsert` uses the shared native chain composer and
transaction engine. The device owner checks board authorization and both
tap words before starting. Close both PCM handles for edits and unload.
The standard analog desktop profile leaves hosting disabled. When a caller supplies this backend to
the mixer, it advertises mono capability to the shared Console browser. The browser,
load, control and unload paths have software coverage with simulated devices. The
hardware observations below used an isolated owner. The 1176 Power comparison used
the effect's own parameter, independent of the slot's generic Power switch.

The [Virtual 1 profile](../driver/TWIN-MKII.md#isolated-virtual-1-variant)
uses the same `TwinMonoInsert` with `virtual=True` and `record=True`.
It sends the processed signal back to a [mono DAW insert](../vst3/README.md).
The record tap belongs to the Virtual strip. This profile creates no
analog input strips and requires exclusive use of the Twin.
The [hardware measurements](../vst3/README.md#measured-on-one-twin-mkii-duo)
cover direct gain and Power probes, then nondestructive Ardour playback,
project reopen with the effect still loaded and delay-compensated bypass.

For an active Virtual 1 session, the device owner can additionally accept
Input, Output, Attack, Release and Ratio. On one Twin, [Ardour's live
sessions](../vst3/README.md#live-controls-in-ardour) confirmed all five
settings with duplex PCM running before playback. During playback,
only Output was automated. It changed the digital return and the host
received gain-reduction readings through the panel's meter curve.
The host sends positions only. It never supplies a recipe or a DSP address.

* `Legacy1176` uses the same slot, panel metadata, parameter setters and
  transaction checks as Console. `legacy_1176_table.build_table` runs that
  path offline with a private runtime and the driven mono preset. It checks
  every table entry against the provider, including Attack/Ratio pairs
  and transitions from different previous settings. Keep the table local.
* `Virtual1176` binds those results to the exact authorized instance and
  verifies the starting coefficients while duplex PCM runs. The driver
  restricts the batch layout. For each edit the owner checks the provider's
  13 observation spans before and after the write. They cover 71 of 82
  destinations. Offline comparison covers the emitted batch, including
  the 11 words outside these spans. A discrepancy retires the adapter.
* `vst3_1176.ControlPort` services one request at a time on the owner
  thread. The VST3 audio callback never waits for the device. The owner
  uses the installed meter specification for calibrated needle travel.
  The digital insert and Console cannot own this board simultaneously.

On one DUO over native Thunderbolt 2, an isolated owner replayed a checked
sequence generated by the shared plug-in backend using local runtime data.
The Console GUI was closed and all analog outputs were disconnected.

* **1176LN Legacy controls.** With both PCMs closed, Ratio changed from
  4:1 to 8:1 and back. Power changed to Off and back to On. All requested
  reads matched. Two load and unload cycles completed.
* **1176LN Legacy recording.** A separate run explicitly selected the
  processed tap. Five two-second takes compared LINE 1 with untreated
  LINE 2, both fed the same 100 Hz and 1.5 kHz tones. Measurements
  average 100 ms windows over the middle 1.5 seconds of each take.
  Changing Output from 0.625 to 0.5 reduced both tones by 7.50 dB
  relative to LINE 2.
  With Power off the same change made less than 0.002 dB difference.
  Restoring Power and Output brought both relative levels back within
  0.002 dB of the first take. Both instances released cleanly.

  The original check expected 5–7 dB from the displayed Output values
  and failed. On reanalysis the gain coefficients in the precomputed
  DSP plan predicted 7.50 dB. The original run remains recorded as
  failed. The reanalysis covers gain and bypass at two frequencies
  and one input level. Compression remains untested.
* **Pultec EQP-1A Legacy.** Both the dry and processed recording profiles
  completed two load and unload cycles. Each recorded three two-second
  takes with 100 Hz and 1.5 kHz on both LINE inputs. Input 2 served as an
  unaffected reference. With the default dry tap, both tones on both
  channels stayed within 0.6 dB across flat, low boost and EQ Out.
* **Pultec recording remains unresolved.** With recording through
  the Pultec explicitly selected, the flat and low boost takes differed
  by 1.015 dB at 100 Hz and 0.904 dB at 1.5 kHz relative to input 2.
  The upper tone on input 1 varied by 2.40 dB across the three takes,
  above the 0.6 dB limit. These measurements do not establish the
  intended bass response. EQ Out and plug-in Power Off are separate settings.

Input sends stayed off throughout. These tests leave processed listening,
audible bypass and interactive desktop hosting unverified.

The [combined desktop variant](../driver/TWIN-MKII.md#desktop-virtual-1-with-dry-inputs)
keeps the two physical strips dry. The service uses the same mono
provider, control table and board authorization. One user audio process
handles both stereo I/O and the mono VST3 return. See the
[installation and permissions](../driver/twin-service/README.md#optional-1176-for-daws).

### Building the private 1176LN bundle

Use your own UAD 12.0.0.602 Windows tree, the [mapper's Python
environment](../tools/plugin-mapper/README.md) with Python 3.11 or newer,
`oa-assets` and the matching Legacy panel spec. Run from the repository
root as the desktop user. Set `WIN` and `SPECS` to absolute paths for
the Windows tree and the directory containing the panel specs. Keep
the working directory outside the checkout.

```bash
umask 077
WORK=$(mktemp -d)
oa-assets firmware --from "$WIN" --out "$WORK/firmware"
oa-assets dsp --from "$WIN" --out "$WORK/plugins"
(
  cd tools/plugin-mapper
  python3 -m plugin_mapper --from "$WIN" --specs "$SPECS" \
    --module-store "$WORK/plugins" --work "$WORK/work" --out "$WORK/maps" \
    --only "UAD UA 1176LN Legacy"
)
python3 -B mixer-engine/tools/build_1176.py \
  --bundle "$WORK/maps/ua-1176ln-legacy-mono-runtime-bundle.json" \
  --sdk "$WIN/Windows/System32/UAD2SDK.dll" \
  --spec "$SPECS/PluginSpec_ua_1176ln_legacy.json" \
  --module-store "$WORK/plugins" --dsp "$WORK/firmware/dsp" \
  --out "$WORK/plugin"
```

The builder runs the mapper's setters offline, lowers Output to 0.25,
raises Input to 0.875 and checks the full control sweep. It requires the
approved hashes for the startup sequence, control table, meter spec and
three additional DSP modules. A different release or map can fail these
checks. Keep the six files in `$WORK/plugin` private. The five common
strip modules stay in `$WORK/firmware/dsp`. Only these data directories
are needed from this build at service installation.

The service loads its installed copy with `desktop_1176.load_bundle`.
The lease thread checks the board for render ID 2054 on every cold start.
CREATE independently checks authorization again. Demo or unknown status
cannot start the insert. No board answer is saved in the bundle.

### Building additional mono profiles offline

Use the same licensed UAD 12.0.0.602 installation, mapper environment
and absolute `WIN`, `SPECS` and `WORK` paths as above. The example
reuses the extracted `$WORK/plugins` and `$WORK/firmware/dsp`. Run
from the repository root as the desktop user. The mapper's explicit
`--only` selection runs offline.

```bash
(
set -e
key=gray
title=$(python3 -c 'import json, sys
print(json.load(open("vst3/classics.json"))[sys.argv[1]]["title"])' "$key")
maps="$WORK/maps-$key"
(
  cd tools/plugin-mapper
  python3 -m plugin_mapper --from "$WIN" --specs "$SPECS" \
    --module-store "$WORK/plugins" --work "$WORK/work-$key" --out "$maps" \
    --only "$title"
)
bundle=$(python3 - "$maps" "$title" <<'PY'
import json
from pathlib import Path
import sys

directory = Path(sys.argv[1])
index = json.loads((directory / "index.json").read_text())
matches = [entry["file"] for entry in index["bundles"]
           if entry["name"] == sys.argv[2] and entry["layout"] == "mono"]
if len(matches) != 1:
    sys.exit(f"Expected one mono bundle for {sys.argv[2]}. Check index.json.")
print(directory / matches[0])
PY
)
inputs=(--key "$key" --bundle "$bundle" --module-store "$WORK/plugins"
        --sdk "$WIN/Windows/System32/UAD2SDK.dll" --dsp "$WORK/firmware/dsp")
python3 -B mixer-engine/tools/build_virtual.py "${inputs[@]}" --out "$WORK/$key"
case "$key" in
  la2a|gray|silver|la2) compiler=compile_classic ;;
  1176se|reva|ae|reve) compiler=compile_fet ;;
  bx20) compiler=compile_bx20 ;;
  eqp) compiler=compile_eqp ;;
  maag|helios|pultecpro|ua610b|ampeg|inflator|envolution|realverb|cs1|raw|subsynth|moog|moogse|moogxl)
    compiler=compile_grid ;;
  neve88|neve88legacy) compiler=compile_neve ;;
esac
python3 -B "mixer-engine/tools/$compiler.py" "${inputs[@]}" --plan "$WORK/$key"
)
```

For Gray, the catalog title is `UAD Teletronix LA-2A Gray` and the
indexed file is `teletronix-la-2a-gray-mono-runtime-bundle.json`.
Change `key` to build another class. Choose a fresh profile directory
for each build. The compiler verifies the ordered startup and control
transactions offline and adds `controls.bin`. Keep the generated files
outside the checkout. The installer checks the pinned startup, control
table and selected effect modules for the exact class. The service and
driver check board authorization at cold start.

Rev E (`reve`) stays out of ordinary user staging. The isolated Twin
diagnostic uses a pinned Virtual 1 startup and separate physical REC
and MON startups. The mono DAW plan checks the full nine-word readback
before START. After START it requires two identical reads. The seven
preset words stay exact. The last two words must hold either the mapped
64-frame block and reciprocal or their 32-frame synchronous equivalents.
The host pins that pair for later reads on the same lease. This rule
changes no command data. The physical
plans verify their own factory observations and route, using the
matching mono control bank at relocated addresses. A previous x4
load failed readback. The first Twin load matched before START but
changed the last two words. Neither raw value was recorded. Confirm
the actual pair before inferring the cause. Twin processing remains open.

For Ampeg SVTVR Classic, use `key=ampeg` and the mono Virtual profile
(code 38, board ID 2248). This is an opt-in four-lane DAW profile for
hardware qualification. The descriptor reports zero latency. Round-trip
delay, readback and audio on the Twin still need physical verification.

The offline builder preserves all 2,559 initializer words. The owner
replays a 994-word CREATE and two SERVICE pages of 1,008 and 557 words.
The driver pins CREATE and both pages independently and accepts the two
pages in order on the same unrouted handle. The last block repeats the
mono widths and wet tap. Only then can readbacks confirm the route for
START. The owner checks the startup observations, including the three
scalar destinations at row 13, and checks both taps and IDs again after
START. The control grid covers ten setters. The recording chain's fixed
all-ones word at row 10 offset 213 is part of the pinned write and is
excluded from the floating-point grid and readback.

For Pultec EQP-1A Legacy, set `key=eqp` to generate `$WORK/eqp`.
LF Boost, Low Freq and HF Boost change one shared set of 16 coefficients.
The compiler checks all 4,356 combinations against the user's mapper and replays
mixed changes and restoration. The other seven settings stay at their
startup values, including the 4 kHz high boost frequency. The service
accepts the pinned mono startup and bank for attended validation. Twin
desktop audio and wet response remain untested on hardware.

The mono `maag`, `helios`, `pultecpro` and `ua610b` profiles require the
four-lane live owner. The grid compiler sweeps every combination within
each group of interacting controls. It then mixes changes across groups,
restores the factory preset and compares the complete ordered edits and
readbacks to the mapper. For example, Pultec-Pro Legacy uses 2,268 EQP
combinations and 891 MEQ combinations. Each section retains its last
confirmed coefficients while the other changes. These checks use a
memory transcript. They provide no measurement of audio on the device.

Follow the [additional VST3 staging instructions](../vst3/README.md#additional-mono-inserts)
to build the matching desktop worker and DAW module.

### Precision Mix Rack diagnostic plans

`mixer-engine/tools/build_precision.py` checks the exact licensed title
and layout when compiling a private Virtual profile. Precision Channel
Strip (`pchannel`), Delay Mod (`pdelay`), Delay Mod L (`pdelayl`) and
Reflection Engine (`preflect`) have distinct banks. Each stereo build
compiles both pairs and checks that their control responses agree. The
service diagnostic admits only Virtual 1/2 for stereo and Virtual 1 for
mono. The physical builder, `mixer-engine/tools/build_input_1176.py`,
uses the corresponding mono bank with separate REC and MON startup
plans and checks the relocated observations. Delay Mod and Delay Mod L
share a DSP render ID and use different initial states and setter
sequences.

The Channel Strip's main parameter block resumes dynamics. Its five EQ
blocks need their own Resume calls, followed by the original EQ Ena setter
at its stored On value. The compiler checks the original getter routes and
replays those calls without changing the preset. Sequence 111 closes startup.
The first live gain edit uses sequence 112. Rebuild all Channel Strip
startups and banks together, including both physical taps.

Use the [offline mapper setup](#building-additional-mono-profiles-offline)
above with `key=pchannel` through the mapper command. Given both layouts
in `$WORK/maps-pchannel`, generate private plans in a fresh directory.

```bash
(
set -e
umask 077
plans="$WORK/precision"
mkdir -p "$plans"
base="$WORK/maps-pchannel/precision-channel-strip"
inputs=(--module-store "$WORK/plugins" --dsp "$WORK/firmware/dsp"
        --sdk "$WIN/Windows/System32/UAD2SDK.dll")
python3 -B mixer-engine/tools/build_precision.py "${inputs[@]}" --key pchannel \
  --bundle "$base-mono-runtime-bundle.json" --out "$plans/pchannel"
python3 -B mixer-engine/tools/build_precision.py "${inputs[@]}" --key pchannelst \
  --bundle "$base-stereo-runtime-bundle.json" --out "$plans/pchannelst"
for tap in rec mon; do
  python3 -B mixer-engine/tools/build_input_1176.py "${inputs[@]}" --key pchannel \
    --bundle "$base-mono-runtime-bundle.json" --virtual "$plans/pchannel" \
    --mode "$tap" --capture "$plans/pchannel-$tap.jsonl" --out "$plans/pchannel-$tap"
done
)
```

With the other three mono and stereo plans in the same private directory,
run `mkdir -p "$WORK/precision-include"` and
`python3 -B driver/precision_pins.py "$WORK/precision" "$WORK/precision-include"`.
Compare the printed digest with `UA_PRECISION_TABLE_SHA256` in
`driver/ua_mkii_precision.h` before using that private include.

The host and driver validate a fresh board grant for the collection
(2064) while preserving the individual effect's DSP directory ID.
The driver checks the exact ordered setter and its sequence. The host
confirms readback before publishing the new parameter state and checks
occupancy after release. Software replay exercises edits, factory
restoration and resource cleanup. The [Twin trial](../docs/plugin-qa/coverage.md#isolated-daw-results-31-december-2026)
measured mono DSP Mix and aligned bypass on both delays and the
reflection effect. The original Channel Strip EQ test failed. The new
initialization still needs the two-tone comparison. The [manual checks and
known control gaps](../docs/plugin-qa/time-and-filters.md#precision-mix-rack)
describe the exposed parameter subset.

### Neve 88RS on a Twin input

The 88RS Legacy (`neve88legacy`, 2080) and 88RS (`neve88`, 2190) are
separately licensed mono effects. Each uses the four-lane live host.
The [mono build](#building-additional-mono-profiles-offline) above is
sufficient for a DAW insert. Run it separately with `key=neve88legacy`
(38 controls) and `key=neve88` (39 controls). Rebuild `controls.bin`
for each extended profile in a fresh directory, even if you already
have the matching startup from a five-control build. The compiler
sweeps interacting controls together and checks the resulting bank
against full mapper transactions. Both editions include the gate,
compressor, filters, routing and four-band EQ. The factory band
frequencies are 147 Hz, 691 Hz, 2.90 kHz and 6.98 kHz. EQ loads **Out**.

For [Console input inserts](../driver/twin-service/README.md#console-input-inserts),
use the same private `INPUTS` directory that contains the 1176LN Legacy
`rec` and `mon` folders. Inside the subshell above, immediately after
the control compiler, run the following for each selected 88RS key.

```bash
mkdir -p "$INPUTS"
for mode in rec mon; do
  python3 -B mixer-engine/tools/build_input_1176.py --key "$key" \
    --bundle "$bundle" --module-store "$WORK/plugins" --dsp "$WORK/firmware/dsp" \
    --virtual "$WORK/$key" --mode "$mode" --out "$INPUTS/$key-$mode"
done
```

The input and Virtual instances use different DSP addresses. The input
adapter checks the relocated startup and reuses the same control bank.
For 2190 the composer skips a duplicate restore only if every target
word already holds its expected value. This fits the startup into the
existing command limit. The effect's 55 samples and the remaining 145
samples of record delay add up to the strip's 200 samples in REC.
The owner also checks the EQ switch directly after a change.

For independent offline verification, choose the following layout **before**
building either edition. Create the private directories once.

```bash
mkdir -p "$WORK/profiles" "$WORK/inputs" "$WORK/captures"
```

Use `"$WORK/profiles/$key"` for the Virtual builder's `--out` and the
control compiler's `--plan`. Inside the same subshell, replace the
input loop above with this one. The `inputs` array includes the SDK.
Each capture requires a new file.

```bash
for mode in rec mon; do
  python3 -B mixer-engine/tools/build_input_1176.py "${inputs[@]}" \
    --virtual "$WORK/profiles/$key" --mode "$mode" \
    --out "$WORK/inputs/$key-$mode" --capture "$WORK/captures/$key-$mode.jsonl"
done
```

After building both editions, check the pinned startup, bank and effect
module hashes and replay the Virtual examples and all four input captures.

```bash
OA_TEST_NEVE="$WORK/profiles" python3 -m pytest mixer-engine/tests/test_neve_table.py
```

The check does not access the device.

## Building stereo DAW profiles offline

The ordinary Twin MkII DUO desktop catalog has 25 eligible layouts at
each DAW width. Its 44 Console input profiles are separate mono REC and
MON recipes. For the DAW, generate a title's 2-in/2-out runtime bundle from
your licensed installation at 48 kHz. Keep the matching mono profile
where the builder uses its verified bank. Each stereo output contains two
private directories, `12` and `34`, for Virtual 1/2 and Virtual 3/4.
Each contains an independent startup and control bank. Use a fresh
output directory for every build. The service checks the pair and board
grant before loading one instance across its two channels.

Use the builder for the title group below. [Stage the matching VST3,
live helper and service](../driver/twin-service/README.md#stereo-effects)
together. Default staging excludes Rev E, both BX 20 layouts
and all Precision Mix Rack layouts. The [opt-in profile](../driver/twin-service/README.md#isolated-diagnostic-profiles)
can publish three mono Precision time effects for DAWs.

### Rehearsing a paired Neve 88RS offline

Build the [extended mono profiles](#neve-88rs-on-a-twin-input) first.
Use each verified coefficient bank with the **stereo** map from the
same licensed installation. For 2190, rerun the mapper to include the
original Power On setter after Resume. Older stereo maps can report
Power On while the mix still passes dry. The compiler rejects those
maps. If you used the optional verification layout, change the mono
path below to `"$WORK/profiles/$key"`.

```bash
(
  set -e
  umask 077
  for key in neve88legacy neve88; do
    case "$key" in
      neve88legacy) paired=neve88legst; title=neve-88rs-legacy ;;
      neve88) paired=neve88st; title=neve-88rs ;;
    esac
    python3 -B mixer-engine/tools/build_neve_stereo.py --key "$paired" \
      --mono "$WORK/$key" --bundle "$WORK/maps-$key/$title-stereo-runtime-bundle.json" \
      --module-store "$WORK/plugins" --dsp "$WORK/firmware/dsp" \
      --sdk "$WIN/Windows/System32/UAD2SDK.dll" --out "$WORK/$paired"
  done
  cd mixer-engine
  OA_TEST_NEVEST="$WORK" python3 -B -m pytest -q tests/test_neve_stereo.py
)
```

| Edition | Class | Board ID | Controls | Edits per pair | Latency / record delay |
| --- | --- | --- | --- | --- | --- |
| 88RS Legacy | 52 | 2080 | 38 | 230 | 0 / 200 samples |
| 88RS | 53 | 2190 | 39 | 234 | 55 / 145 samples |

The compiler checks ordered writes, observations and preset recall.
Keep the resulting `12` and `34` directories private. Each contains
a separate startup and control bank for one aligned Virtual pair.
Each CREATE requires a fresh board grant. Offline replay cannot verify
linked dynamics, audio routing or actual timing.

### Rehearsing a paired BX 20 offline

Use the same mapper environment, licensed Windows installation, panel
specs and private extraction directories as above. Keep the two outputs
outside the checkout. Run these commands from the repository root.

```bash
(
  set -e
  umask 077
  (
    cd tools/plugin-mapper
    python3 -m plugin_mapper --from "$WIN" --specs "$SPECS" \
      --module-store "$WORK/plugins" --work "$WORK/work-bx20st" \
      --out "$WORK/maps-bx20st" --only "UAD AKG BX 20"
  )
  python3 -B mixer-engine/tools/build_bx20_stereo.py --key bx20st \
    --bundle "$WORK/maps-bx20st/akg-bx-20-stereo-runtime-bundle.json" \
    --sdk "$WIN/Windows/System32/UAD2SDK.dll" --dsp "$WORK/firmware/dsp" \
    --module-store "$WORK/plugins" --out "$WORK/bx20st"
  cd mixer-engine
  OA_TEST_BX20ST="$WORK/bx20st" python3 -B -m pytest -q tests/test_bx20_stereo.py
)
```

Each directory contains one staged startup, one matching control bank
and seven additional DSP modules. The caller selects the pair before
validating the data. A pair uses one instance, with one control state
and a shared sample clock for the two channels.

| Directory | Pair index | Virtual inputs | DSP inputs |
| --- | --- | --- | --- |
| `12` | 0 | 1/2 | 24, 25 |
| `34` | 1 | 3/4 | 26, 27 |

The 48 kHz stereo descriptor starts with Input Sel set to Mono. The
compiler selects Stereo and verifies the identity matrix after START.
It keeps the factory tank B and linked decays. It sweeps Low Cut, all
33 × 33 Bass and Treble combinations, and 513 positions each for
Predelay and Decay 1. It repeats calibration and the first edits through
the second pair's mapper, then checks every edit against both startups.
The stereo bank adds two linked output pan positions. Center preserves
the original four equal coefficients. Wide sets pan 1 hard left and pan 2
hard right using the linked setter. Read all four coefficients back on
each change. This output matrix is independent of the Stereo input
selector. Class 11 (`bx20st`) and mono class 9 (`bx20`) require different data.
Both require a fresh board grant for render ID 2181 on each CREATE.

Rebuild the map from the installed DLL if it predates the cold capture.
The stereo profile stages 1,145 ordered write pages and 22 reads before
START. Preserve all 1,144 full tank blocks, including overlapping stores.
A final memory image cannot reconstruct their order. The three sampled
tank words do not verify every cell. Keep the runtime and generated
page digests private.

This rehearsal uses sparse memory. It cannot establish real return
routing, DSP capacity or acoustic behavior. Before audio admission,
isolate both channels and confirm Wet Solo off and Dry/Wet zero.
Probe left and right separately. Require matched dry transport lag,
correct polarity and no marker on the opposite channel or other buses.
The descriptor's 974 samples describe the effect alone. Restore the
original Dry/Wet setting and Wet Solo, then discard the measured lag.
Require both returns simultaneously quiet for 500 ms at approximately
−120 dBFS peak. A late reflection on either channel restarts the window.
Keep both channels unavailable if they fail to settle within ten seconds.
Drain both before reuse and verify separate wet impulses and tails on
hardware. Predelay and spring decay remain part of the wet signal.

### Rehearsing a paired Pultec EQP-1A Legacy offline

Use the stereo runtime bundle from the same Pultec mapping as the mono
version. The two versions share a board ID but have different startup
recipes. The stereo version requires an aligned pair of Virtual channels.

```bash
(
  set -e
  umask 077
  python3 -B mixer-engine/tools/build_eqp_stereo.py --key eqpst \
    --bundle "$WORK/maps-eqp/pultec-eqp-1a-legacy-stereo-runtime-bundle.json" \
    --sdk "$WIN/Windows/System32/UAD2SDK.dll" --dsp "$WORK/firmware/dsp" \
    --module-store "$WORK/plugins" --out "$WORK/eqpst"
  cd mixer-engine
  OA_TEST_EQPST="$WORK/eqpst" python3 -B -m pytest -q tests/test_eqp_stereo.py
)
```

The compiler checks both startups, compares the initial 35 setter
transactions across pairs, and replays all 4,356 LF Boost, Low Freq and
HF Boost combinations against each plan. These checks cover staging and parameter mapping. The [Twin trial](../vst3/README.md#stereo-daw-inserts)
also verified routing, delay and release with transport stopped. Stereo
separation on program material, audible response, automation and DSP
load still need device tests.

### Rehearsing a paired 1176LN Legacy offline

Use the stereo map and private `$WORK/plugin/legacy1176.bin` from the
1176LN Legacy build above. Run from the repository root as the same
desktop user. The compiler checks the bank digest and both 48 kHz
stereo startup transcripts before writing `12` and `34` directories.

```bash
(
  set -e
  umask 077
  python3 -B mixer-engine/tools/build_ln_stereo.py --key lnst \
    --mono "$WORK/plugin" --bundle "$WORK/maps/ua-1176ln-legacy-stereo-runtime-bundle.json" \
    --sdk "$WIN/Windows/System32/UAD2SDK.dll" --dsp "$WORK/firmware/dsp" \
    --module-store "$WORK/plugins" --out "$WORK/lnst"
  cd mixer-engine
  OA_TEST_LNST="$WORK/lnst" python3 -B -m pytest -q tests/test_ln_stereo.py
)
```

Class 49 uses board ID 2054, a 200-sample recording delay and the
factory preset. The paired startup omits both mono drive edits.
Each pair has its own startup digest and shares the same coefficient
bank. Both sequence words start at 16, change to 17 on the first edit
and then advance by three. Stereo metering is unavailable.

The compiler compares 20 native setter transactions per pair, including
all 178 write words and the 13 read spans before and after each change.
Those spans cover 71 of the 82 destinations. The optional test replays
4,540 edits per pair in sparse memory. Keep the outputs private. Each
device CREATE still requires a fresh board grant. Audio, detector
linking, timing and DSP capacity need hardware verification.

### Rehearsing a paired 1176SE Legacy, Rev A or AE offline

Run the mono compiler above for each title you want to test, including
the `compile_fet` step. Keep that title's stereo runtime bundle from
the same mapping run. The paired compiler verifies the mono bank and
reuses its coefficient data. It builds each 48 kHz startup directly
from the stereo mapper and binds the bank to that title and pair.

| Title | Key | Class | Board ID | Effect latency | Recording delay |
| --- | --- | --- | --- | --- | --- |
| 1176SE Legacy | `1176sest` | 46 | 2070 | 0 samples | 200 samples |
| 1176 Rev A | `revast` | 47 | 2120 | 55 samples | 145 samples |
| 1176AE | `aest` | 48 | 2120 | 55 samples | 145 samples |

```bash
(
  set -e
  umask 077
  for key in 1176se reva ae; do
    case "$key" in
      1176se) title=ua-1176se-legacy ;;
      reva) title=ua-1176-rev-a ;;
      ae) title=ua-1176ae ;;
    esac
    python3 -B mixer-engine/tools/build_fet_stereo.py --key "${key}st" \
      --mono "$WORK/$key" --bundle "$WORK/maps-$key/$title-stereo-runtime-bundle.json" \
      --sdk "$WIN/Windows/System32/UAD2SDK.dll" --dsp "$WORK/firmware/dsp" \
      --module-store "$WORK/plugins" --out "$WORK/${key}st"
  done
  cd mixer-engine
  OA_TEST_FETST="$WORK" python3 -B -m pytest -q tests/test_fet_stereo.py
)
```

Each `12` or `34` directory describes one stereo instance on one aligned
Virtual pair. Keep these files private. Each CREATE requires a fresh
board grant. Rev A and AE have separate startup and control digests
despite sharing ID 2120. Both retain the factory Release position of
21,822 in the grid cell nearest 24,576.

The compiler compares 20 mapper edits per pair for SE and 27 for each
Collection title, covering all five controls and every ratio. It checks
the ordered writes and the observations before and after each edit.
The optional test uses all three outputs for a larger sparse memory
replay. Neither check measures audio, hardware capacity or timing.
Confirm channel separation, linked gain reduction and return delay
on the device before relying on these profiles.

### Rehearsing stereo grid profiles offline

Use the stereo runtime bundle from the [mapping step](#building-additional-mono-profiles-offline).
The grid builder takes the exact mapped title, SDK and DSP files from that
same installation. Select a row below and set `key` and `paired` in the
example. The mapper's `index.json` supplies the filename.

| Title | Mono mapping key | Paired key | Effect latency (samples) |
| --- | --- | --- | ---: |
| Oxford Inflator | `inflator` | `inflatorst` | 0 |
| Oxford Envolution | `envolution` | `envolutionst` | 22 |
| Maag EQ4 | `maag` | `maagst` | 0 |
| Pultec-Pro Legacy | `pultecpro` | `pultecprost` | 31 |
| Helios Type 69 Legacy | `helios` | `heliosst` | 31 |
| RealVerb-Pro | `realverb` | `realverbst` | 0 |
| CS-1 | `cs1` | `cs1st` | 0 |
| Raw | `raw` | `rawst` | 44 |
| bx_subsynth | `subsynth` | `subsynthst` | 0 |
| UA 610-B | `ua610b` | `ua610bst` | 55 |
| Moog Multimode Filter | `moog` | `moogst` | 55 |
| Moog Multimode Filter SE | `moogse` | `moogsest` | 0 |
| Moog Multimode Filter XL | `moogxl` | `moogxlst` | 55 |
| Ampeg SVTVR Classic | `ampeg` | `ampegst` | 0 |

```bash
(
  set -e
  umask 077
  key=pultecpro
  paired=pultecprost
  bundle=$(python3 - "$WORK/maps-$key" "$key" <<'PYCODE'
import json
from pathlib import Path
import sys

directory = Path(sys.argv[1])
title = json.loads(Path("vst3/classics.json").read_text())[sys.argv[2]]["title"]
index = json.loads((directory / "index.json").read_text())
matches = [entry["file"] for entry in index["bundles"]
           if entry["name"] == title and entry["layout"] == "stereo"]
if len(matches) != 1:
    sys.exit(f"Expected one stereo bundle for {title}. Check index.json.")
print(directory / matches[0])
PYCODE
)
  python3 -B mixer-engine/tools/build_grid_stereo.py --key "$paired" \
    --bundle "$bundle" --sdk "$WIN/Windows/System32/UAD2SDK.dll" \
    --dsp "$WORK/firmware/dsp" --module-store "$WORK/plugins" --out "$WORK/$paired"
  cd mixer-engine
  env "OA_TEST_${paired^^}=$WORK/$paired" python3 -B -m pytest -q tests/test_grid_stereo.py
)
```

The compiler checks ordered writes and readbacks on both pairs. Maag EQ4
includes the joint Air Gain and Air Band grid. Pultec-Pro Legacy
checks the EQP and MEQ sections separately, including the stereo EQP
read spans. The Moog profiles set Stereo before START, with separate
delay values for the standard, SE and XL editions. Ampeg requires both
ordered setup pages before START. Software tests cover these routes and
tail handling for RealVerb-Pro and CS-1. Audio separation, linked
processing, actual device delay and DSP capacity still need hardware
verification.

#### CS-1 cold initialization

The pinned CS-1 mapper runs the original parent callback once after
loading the program. It resumes the five EQ bands, dynamics, delay and
reflections. Resuming just the selected delay block omits 63 distinct
startup words in both layouts. Resuming delay again also advances the
two delay sequence markers past 27, invalidating the first Mix edit.

The mapper invalidates cached CS-1 profiles. Regenerate both widths
from the matching installation. This candidate replaces the desktop
and driver pins together and permits ten additional read spans before
START only. It rejects the earlier incomplete plan, which timed out on
the first read after stereo START. Post-START readbacks, live edits,
licensing and release requirements are unchanged.

The host verifies 35 CS-1 spans before START, plus the shared route,
strip and width checks. The provider omits sentinel and header positions
from readback. Offline command replay covers all 306 mapped words. It
does not establish the running DSP state.

Keep CS-1 out of ordinary sessions pending a reviewed, isolated load
with DAW playback stopped. The driver requires running, silent, 48 kHz
four-lane duplex audio during this check. Do not mix the generations or
relax readback checks.

### Stereo Teletronix optical compressors

Use the stereo bundle from each title's mapping. The initial descriptors
alone cannot distinguish mono and stereo. The compiler checks the host
request, both tap widths, recording delay, load and effect-specific bank.
Each plan uses one instance on Virtual 1/2 or 3/4. The four-lane DAW
profile checks the board grant again at CREATE.

| Key | Bundle stem after `teletronix-` | Board ID | Delay in samples | Load | Edits per pair |
|---|---|---|---|---|---|
| `grayst` | `la-2a-gray` | 2130 | 56 | 2,172 | 1,867 |
| `silverst` | `la-2a-silver` | 2130 | 56 | 2,172 | 1,867 |
| `la2st` | `la-2` | 2130 | 56 | 2,172 | 1,901 |
| `la2ast` | `la-2a-legacy` | 2075 | 0 | 323 | 1,854 |

```bash
(
  set -e
  umask 077
  for key in gray silver la2 la2a; do
    case "$key" in
      gray|silver) stem="la-2a-$key" ;;
      la2) stem=la-2 ;;
      la2a) stem=la-2a-legacy ;;
    esac
    python3 -B mixer-engine/tools/build_gray_stereo.py --key "${key}st" \
      --bundle "$WORK/maps-$key/teletronix-$stem-stereo-runtime-bundle.json" \
      --sdk "$WIN/Windows/System32/UAD2SDK.dll" --dsp "$WORK/firmware/dsp" \
      --module-store "$WORK/plugins" --out "$WORK/${key}st"
  done
  cd mixer-engine
  OA_TEST_GRAYST="$WORK/grayst" OA_TEST_SILVERST="$WORK/silverst" \
    OA_TEST_LA2ST="$WORK/la2st" OA_TEST_LA2AST="$WORK/la2ast" \
    python3 -B -m pytest -q tests/test_gray_stereo.py
)
```

The compiler independently captures each pair's edits and requires
identical writes and observations. Each bank is bound to the exact
startup and input pair. Keep both directories private. The offline checks
cover the stereo request, routing and controls. Hardware qualification
still needs separate left and right probes, a one-sided transient to
check linked gain reduction, measured transport delay and DSP load.
