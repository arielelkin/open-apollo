# Twin MkII DUO standalone ALSA session

The opt-in driver profile targets one cold Twin MkII DUO on native Thunderbolt 2, internal 48 kHz, S/PDIF layout, firmware 0x090f8d84 and FPGA 0x9c0c852b. It registers an ALSA PCM with 16 inputs and 10 outputs. It needs no desktop service, mixer daemon, GUI or licensed effect. Two DSP input strips are required for live analog recording. The target must already enumerate with the expected PCI identity.

The [hardware check](#hardware-check) exercised capture-first duplex on a related build on one DUO with 512-frame periods and an 8192-frame buffer. Keep speakers and headphones disconnected during bring-up. Other DSP counts, firmware, adapter paths, rates, digital modes and suspend are outside this profile.

## Basis for the profile

One DUO on a native TB2 Mac running Linux 7.0.0-56 supplied these observations. Addresses and serial numbers are omitted.

| Stage | Register or command sequence |
| --- | --- |
| Identity | PCI `1a00:0002`, subsystem `1a00:000d`, public type `0x12`. Cold DSP boot words `0x1c03 / 0x03`, connected `0x81c0b / 0x8000b`. Reject inherited DSPs. |
| Rate | Internal source `0x0c`, index 2, `NOTIF_RATE_INFO=0x201`, 48000 Hz acknowledgment queued to both DSPs. |
| Connect | Preserve the upstream cold preamp exclusions. This profile also leaves S1 and S18–22 alone. The unknown S1 low byte and first custom preamp bank need no connect write. |
| Capture | Five Mic Input Strip modules on DSP 1, two analog instances, synchronizers 0 and 1. For each, set both control-room weights (parameter 0) to zero on DSP 1 and DSP 0. Set DSP 0's route with `{0x001e0004, bus, 7, 0x1ffff}`. Wait for consumption on both command rings. |
| Transport | `DMA_CTRL` goes from 1 to 7, `AX_CONTROL` from arm 1 to start `0x0f`. The second stream joins the existing transport. Capture slots 0/1 carry analog inputs and 26/27 carry internal MON. Playback slots 0/1 feed MON. |
| Release | Two strip stops and five module releases consumed on DSP 1. No warm reuse. |

Earlier integration builds produced a six-second LINE capture separating 997 and 1499 Hz on channels 0 and 1 at −25.3 and −23.1 dBFS. The opposite tone was below −106 dBFS. Two 120-second runs tested both open orders with 116 seconds of overlap each. Both period counters advanced with no fallbacks. The recordings contained 11,328,000 frames in total.

The shared transport can move while one client is still preparing. The callback keeps queued playback in host memory until START, maps both directions from their own start positions and silences stopped playback. The playback worker budgets 48 frames for the first copy and eight more for fetch lead, keeping a 64-frame arc clear until it can publish the tail. A missed window reports an XRUN. The host fixtures in `driver/tests/test_twin_mkii_{duplex,stop}.py` exercise starts, wrap, deadlines and cancellation.

## Admission and recovery

The driver checks all 16 capture and 10 playback channel IDs and DMA slots against the measured S/PDIF layout. At cold strip admission and before each new DSP payload, it requires a panel sample less than 200 ms old. The driver measures age from the previous readback request so a delayed service pass cannot make an old sample look fresh. It skips the first untimed sample. An unreadable readback status resets both timestamps. Keep MON muted at minimum, HP at minimum and DIM, MONO, ALT and talkback off throughout provisioning.

Once the DSP consumes a strip, the driver finishes muting both sides on both DSPs even if the panel moves or the sample ages. Link, ownership, deadline and ring checks still apply. A failed check can leave the route unconfirmed. Keep outputs isolated. PCM open and prepare require the DSP service to be running. A delay in panel updates alone does not block a second direction from joining. Neither direction selects an input source or enables phantom power.

The driver queues a 48 kHz acknowledgment on each DSP command ring. The first subsequent `NOTIF_RATE_INFO=0x201` confirms clock lock. An unlocked sample while the clock settles prevents admission until lock is observed. Repeating the acknowledgment at the same rate keeps loss detection armed. A partial send after lock blocks further starts on this probe. The command ring positions separately show whether the DSPs consumed the commands.

After lock confirmation, a rate or lock failure observed during service or admission blocks further starts for this probe, including a previously prepared peer. Unreadable service notification status or a DSP fault detected as a peer joins also blocks starts. A later valid sample cannot clear this failure. While the DUO transport runs, a service poll that sees a lost AX enable, peer clock mode or either AX fault bit also blocks further starts and output edits. This applies even if the poll has no new panel page and the next poll is healthy. A running stream may continue. Close the clients and follow the removal checks below. A stale panel alone cannot prevent a verified strip stop after the streams close.

These additional admission checks have host coverage only. The hardware results below cover the shared transport.

On the DUO profile, compare `mkii_mute_stopped` in `/proc/asound/cardN/period_irq` before and after a pre-START DROP. A DROP that never reaches the driver's STOP handler leaves the latch unchanged. The first PCM STOP on either stream sets it to 1 and disables further optional CARD writes for this probe, even if `stops` stays zero. Link loss or teardown can also set it. A value of 0 alone grants no writes.

## Hardware check

The test module used the driver sources at `b071dd2`, which adds panel freshness checks and guards for an optional idle clock change. The DUO locked at 48 kHz on attachment, so the clock change itself still has only host coverage in this series. The earlier revision `61ce2dd` uses the same PCM transport logic and lacks the additional readiness and clock checks. It passed 193 host tests and had no separate hardware run.

Capture ran while playback was prepared, cancelled, started and stopped. LINE 1 and 2 retained distinct 997 Hz and 1499 Hz tones throughout the 13.26-second test interval. The internal MON channels and a Zoom H5 on MON L/R agreed on the stereo markers.

- Cancelling a full 8192-frame prefill before START produced no marker.
- Immediate starts and a start after a one-second hold preserved the first marker on each side. Internal MON matched from stimulus frame zero.
- DROP with over 7000 frames queued at the preceding delay query produced no sustained marker continuation. Playback restarted with the new marker. The driver reported zero XRUN stops, two strip stops and five module releases.

The H5 had different input trims and captured short decays after DROP. The recordings showed the expected marker order and continuity in this run. The test used a single buffer configuration and opened capture first. Playback-first operation on this build, absolute latency, analog gain matching, the 48-frame copy and eight-frame fetch margins and missed-window handling remain unverified on hardware.

## Optional one-way MON mute

`mkii_mute_on=1` is a separate, unverified opt-in for this cold duplex
profile. The module must already be using the specific `mkii_duplex_bdf`
and the normal mailbox setting. Other models and the default profile
expose no new control. The hardware check above left the option out.

With the option enabled, a process holding an ALSA element lock can set
the volatile, write-only CARD element `Twin MkII MON Mute ON`. Its four
INTEGER64 fields are setting 2, mute value 1, the offered panel generation
and an absolute CLOCK_BOOTTIME deadline in nanoseconds within two seconds.
It cannot unmute MON or control headphones. The driver accepts the first
uninterrupted duplex transport only. STOP, suspend or device removal retires
this path. No setting is saved or replayed by ALSA.

The optional `mute since` row in `mixer_state` reports the generation
where the current unchanged duplex panel state began. It can predate
worker readiness. Zero withdraws the offer. Use the current sampled
generation for a new action.
This hint requires no extra device read. Each request still checks the
live PCM, clock, mailbox and panel before publishing only the mute mask.
Success requires consumption of the masked command and its clearing pass,
then two advancing mute observations. A refusal before publication has
no effect. An ambiguous post-publication result blocks further writes.
Check the physical panel and end the session without retrying.

Offline tests exercise the real put and service code against a simulated
device. Physical validation still needs an isolated, attended cold start
with speakers and headphones disconnected. Verify physical mute and a
quiet monitor output separately. Keep the module opt-in until then.

## Optional MON and HP1 outputs

`mkii_outputs=1` is a separate, **off-by-default, host-tested only** profile.
It requires `mkii_duplex_bdf`. Module initialization rejects combining it
with `mkii_mute_on=1`. The available range includes full-scale raises,
unmute and DIM removal at any level. There is no learned volume ceiling.
Keep speakers and headphones disconnected.

The owner must lock the single volatile, write-only CARD element
`Twin MkII Outputs`. Its four INTEGER64 fields are the operation, absolute
target, current panel generation and absolute CLOCK_BOOTTIME deadline in
nanoseconds, at most two seconds ahead. Both level fields use half-dB
steps from −96 dB to 0 dB. The driver selects the setting 2 mask.

| Operation | ID | Target | Mask |
| --- | --- | --- | --- |
| MON level | 1 | 0–192 | `0x000000ff` |
| MON mute | 2 | 0 or 1 | `0x00010000` |
| HP1 level | 5 | 0–192 | `0x0000ff00` |
| DIM | 6 | 0 or 1 | `0x80000000` |
| MONO | 7 | 0 or 1 | `0x00020000` |

This profile replaces the `mute since` row in `mixer_state` with
`outputs since N manual M`. A positive N is the earliest generation of
the current unchanged eligible panel state, including when MON is muted.
Zero withdraws eligibility immediately, including while a request is
busy. M records the last independent panel change or new baseline and
remains visible during withdrawal. Changes to words 0, 2, 3 or 6 count
even if reversed before the next poll. Only the posted field reaching its
exact target is exempt from advancing M. Discard any queued gesture if M
passes the generation on which the request was based.

The first uninterrupted duplex run, both live strips, zero direct sends,
valid input and clock state, fresh observations and both mailbox
acknowledgements are still required. A no-op is refused. After publication,
independent physical changes can coexist with verification of the addressed
field. A third value or reversal before confirmation retires writes for
this probe. Two advancing target samples armed after the idle fence are
required. A later manual adjustment can supersede a verified result.
Never retry an uncertain request.

Hardware verification still requires a separate attended cold run with
independent recordings of MON and HP1, including mute isolation, DIM
attenuation, mono fold, physical override, duplex continuity and clean
release. Park the outputs manually before ending duplex. The first STOP
of either stream retires writes even if it restarts. Closing the owner
does not restore levels. The streaming check below leaves all write
options disabled.

## Optional preamp controls

`mkii_preamps=1` extends `mkii_outputs=1` on the same cold DUO profile.
It defaults off and module initialization rejects it without the output
profile. The owner must lock the single CARD element `Twin MkII Preamps`.
It retains the five output operations, four INTEGER64 fields, original
deadline and first uninterrupted duplex requirement. Stereo LINK addresses
the pair. The other input operations each set an absolute value on one
physical input. The encoder can point elsewhere
and HP1 can be at any valid level. Gain, LowCut and Phase work on the
current MIC or LINE source at any valid MON setting. Source and PAD have
additional restrictions below. All cold provisioning checks still apply.

| Operation | Input 1 ID | Input 2 ID | Target |
| --- | --- | --- | --- |
| Gain | 8 | 9 | Integer 10–65 dB |
| LowCut | 12 | 13 | 0 off, 1 on |
| Phase | 14 | 15 | 0 normal polarity, 1 inverted |
| Source | 16 | 17 | 0 MIC, 1 LINE |
| MIC PAD | 18 | 19 | 0 off, 1 on |

Only this profile adds three rows after `outputs since N manual M` in
`mixer_state`. For example, `gains mask 3 raw 28 29` reports both inputs
eligible with GainC codes for 37 and 38 dB from the same locked page.
Bit 0 covers input 1 and bit 1 covers input 2 for Gain, LowCut and Phase.
N equal to zero withdraws both masks and LINK permission. Codes 1–56 map to 10–65 dB.
Code 0 reads as zero and is an eligible starting point only on LINE.
Codes 57–63 display as 65 dB and never qualify. Always use the mask and
raw evidence together.

Phantom power or a front Hi-Z connection excludes the session from edits.
Either relay transition withholds both preamps. Custom or Unison ownership
withholds the affected input. Source or eligibility changes invalidate
the previous generation even if the state changes back. The driver never
restores preamp settings. 48V and retired IDs 10 and 11 remain unavailable.

### Stereo LINK

**Verify unlink before stopping either stream.** The first STOP permanently
retires writes for this probe. If the pair stays linked after STOP or a
fault, unlink physically before another PCM open or prepare. Cold setup,
peer join and reprepare always require independent inputs. There is no
automatic unlink on owner exit, close, STOP or removal. Normal strip
teardown remains available with a linked pair.

Use operation 20 with absolute target 1 to link or 0 to unlink. Require
a positive output grant and `link eligible 1` immediately after the
`relays mask` row. A missing row or zero withholds permission, including
while busy. Read both physical LINK flags from the `switches` rows.
Use a fresh grant and explicit gesture after reacquiring the lease.

Both rear inputs must be LINE with equal raw GainC codes in 1–56, equal
stored PAD, LowCut and Phase and equal LINK bits. Require both stored 48V
flags clear, the front jack empty, neither relay in transition, no custom,
Unison or plug-in ownership, native internal 48 kHz and both direct sends
confirmed off. MON and HP1 can be at any valid setting. A valid linked
pair retains the five output controls and unlink. Both independent masks
are zero. LINK leaves routing and both capture lanes intact.

The driver writes setting 0 once with mask `0x104`, then its zero pass.
After both acknowledgements, two advancing samples armed after the idle
fence must show both target bits. A selector change or valid gain movement
advances the manual marker. Both gains must remain matched until unlink
clears both bits. They may diverge on that first clear sample, which
withdraws the next LINK permission. A split pair, reversal, lost ownership
or LINK edge during a different published operation retires writes.
Never retry an uncertain edit. This build has only simulated host coverage
for LINK.

### Gain, LowCut and Phase

For gain the waiter stages C, A and B together in settings 3, 17 and 16.
At 65 dB the codes are 56, 55 and 55. Only GainC has physical readback.
Each switch uses one bit in setting 0. LowCut uses bits 4 and 10 and
Phase uses bits 5 and 11 for inputs 1 and 2 respectively. The corresponding
word 0 bits appear in the `switches` rows of `mixer_state`.

The waiter requires consumption of the complete batch and its zero pass,
then two advancing samples armed after both acknowledgements showing the
exact GainC code or switch bit. Independent panel movement retires
continuation. A different addressed source, lost eligibility, a third code
or a reversal after publication retires all writes for this probe. Keep
outputs isolated and follow the same abort procedure for any uncertainty.
This extension has only simulated host coverage. Physical response and
channel isolation on this build remain unverified.

### Source and MIC PAD relays

The `relays mask` row grants source changes on inputs 1 and 2 with bits
0 and 1, and PAD changes on MIC inputs 1 and 2 with bits 2 and 3. For
example, `relays mask 11` permits both source selectors and PAD on input 2.
Require a positive grant for the requested operation. A stored PAD on LINE
remains visible and cannot be changed there. Either peer source is valid.
Source uses setting 0 bit 0 or 6 and PAD uses bit 1 or 7. A request
leaves the other bits alone.

Require native internal 48 kHz, both rear inputs unlinked and free of
custom or Unison ownership, both stored 48V bits off and both GainC codes
in 1–38 (10–47 dB). Both direct sends must be off. MON must be muted at
raw zero with DIM, MONO, ALT and talkback off. The driver never parks
outputs for the caller. Any movement before publication expires the click.

Both word 3 transition bits must start clear. After publication the
addressed input can pulse bit 12 or 13 once while changing from the old
state to the target. A pulse alone does not advance the manual marker.
Valid HP1 and focus changes still advance it and can coexist with relay
verification. Other changes to words 0, 2, 3 or 6, an early falling edge,
a late or repeated pulse, a pulse on the other input or reversal retire writes. The
old value may lag both mailbox acknowledgements. Confirmation needs two
newer samples armed after the idle fence showing the target with both
transition bits clear. The original deadline still applies. An uncertain
write may have physically taken effect. Never retry. This path has only
host simulation coverage on this build.

## Native input monitoring under development

The additional `mkii_direct` profile is disabled by default. It requires
the cold DUO, output and preamp profiles and replaces their CARD element
with `Twin MkII Mixer`. The ALSA owner must hold the element lock. IDs
3 and 4 address the direct send on the corresponding analog input. Both
start off. The routing change updates both control room sides on both
DSPs and leaves the capture path unchanged. The driver reports a
confirmed route only after both rings consume the expected entries.
This proves neither signal at the outputs nor silence after withdrawal.

The issuing process owns a bounded lease. ID 23 renews the exact nonzero
mask with a new measured generation and an absolute boot-clock deadline
up to two seconds away. It cannot start a send. IDs 21 and 22 remain
unavailable. The kernel cannot identify the exact instant the process
closes a CARD descriptor. An orderly owner must clear its sends before
closing. Expiry, invalid panel evidence or the first PCM STOP retire
authorization and queue a single withdrawal while transport is valid.
The cleanup budget includes queued time. It gives no real-time guarantee
of silence. Uncertain delivery blocks further publication. Do not retry
or assume silence on an unknown route.

With either or both sends active, the same issuing process can adjust
MON level, mute, HP, DIM, MONO, gain, low cut and phase. Require a fresh
offer after a route change. While idle, `outputs since` can be positive
alongside `gains mask 3` and `sends revision N eligible 1`. Source, PAD
and LINK require confirmed zero sends. IDs 10 and 11 stay retired.
An edit temporarily withholds both offers and never renews the lease.

If retirement interrupts a posted edit, the writer can finish only its
exact zero pass. Both mailbox acknowledgements must be proven before
the DSP sends can be withdrawn. This uses the same two-second cleanup
budget, including time queued. Loss of mailbox proof blocks withdrawal.
Treat the route as unresolved and physically disconnect.

This checkpoint has no hardware validation. Do not use it as the daily
driver. Keep the existing profiles for the procedure below.

## Inspect a standalone PipeWire route offline

The normal setup script discovers a Pro Audio profile. The standalone
DUO procedure requires local policy to keep desktop audio services from
claiming the card at startup. For a graph that supplies its own two
standard ALSA adapters, the same script can
render the two stereo loopbacks using saved files only. Run from the
repository root. Substitute the card index and node names from the capture.

```sh
bash configs/pipewire/setup-apollo-io.sh --render-from graph.json \
    --io-map io_map.txt --card "$N" --pcm-pair "$source" "$sink"
```

Use an idle snapshot taken before linking clients, with 48 kHz S32LE
capture and playback on device 0, independent AUX ports and no card
profile. The map and graph must agree on both channel counts. Input 1+2
and MON L/R must each occupy the first two channels and slots. The output
is a configuration fragment on stdout. It leaves the running graph alone.

Adapter properties describe a requested PCM. Verify the actual card,
driver, clock, access mode and exclusive ownership separately. These
checks cannot establish how a session manager will handle a disappearing
target or how often it will prepare and stop the PCMs. Keep this offline
preview separate from the ALSA procedure below.

## Build and test

From the repository root with kernel headers installed, run as an ordinary user.

```sh
make -C "/lib/modules/$(uname -r)/build" M="$PWD/driver" modules
python3 -m pytest driver/tests -q
```

## Before binding

Use an attended, isolated host. A DSP or PCIe fault can hang it. Disconnect speakers and headphones, leave MON muted at minimum, HP at minimum, DIM, MONO, ALT and talkback off. Set both rear inputs to unlinked LINE with phantom off, front Hi-Z empty. Avoid output loops. Keep the outputs isolated through removal. The panel selects the input source. The PCM does not force LINE. A strip can pass sound before muting completes.

1. Before cold power-on check `modprobe -c`, local udev and service configuration, and `/sys/module/ua_apollo`. Exclude automatic driver loads, desktop Twin services, raw control tools and sound servers that could claim this card. If an existing installation manages the device, a driver is loaded or another operator owns a session, stop here. Do not remove an existing driver, alter other cards or share a service-managed session.
2. With the Twin freshly powered and enumerated, use `lspci -Dnnk -d 1a00:`. Require exactly one UA function. Set `BDF` to its full lowercase domain:bus:slot.function and `dev=/sys/bus/pci/devices/${BDF:?}` in an administrator shell. Verify `$dev/uevent` has the same slot, PCI_ID=1A00:0002 and PCI_SUBSYS_ID=1A00:000D. Require no driver link, enable 0 and translated DMA isolation. Record the endpoint identity and start following fresh kernel messages for it and its upstream bridges. Check PCI config with `lspci -Dvv -s "$BDF"` for no errors or bus mastering. Never reuse a previous address without rediscovery.
3. Before binding ensure local device policy restricts this endpoint's sound and raw nodes to root. On udev systems use rules scoped by the exact parent BDF, removing uaccess, setting root mode 0600 and marking sound devices ACP_IGNORE=1 and PULSE_IGNORE=1. Verify the resulting permissions and ACLs after binding. Use an account separate from desktop audio services for the client.

## Private strip files

Use your own licensed UAD 12.0.0.602 installation and the repository's `oa-assets firmware` tooling. Keep all proprietary bytes local. The driver looks for each complete Bill record in `/lib/firmware/universal-audio/dsp/<id>.bill`, then `/lib/firmware/ua_apollo/dsp/<id>.bill` only if missing. Check for custom firmware search paths, overrides and conflicting copies. Do not replace existing assets. Use one trusted root-managed directory containing all five.

Save this as a reviewed administrator-owned helper outside the source tree. Run it from a trusted checkout as `python3 -I /absolute/path/to/helper.py` before loading. For the legacy directory alone, adjust `folder`. The public manifest supplies the expected digests independently of the files. Matching bytes alone cannot establish provenance.

```python
import hashlib, json, os, re, sys
from pathlib import Path

folder = Path('/lib/firmware/universal-audio/dsp')
manifest = Path('console-rs/crates/oa-assets/data/firmware-pins.json')
rows = json.loads(manifest.read_bytes())['dsp_modules']
pins = []
for key in ('0eb', '0da', '0a5', '0c2', '12b'):
    row, = [r for r in rows if r['id'] == key]
    pin, = [p for p in row['known'] if p['uad'] == '12.0.0.602']
    data = (folder / (key + '.bill')).read_bytes()
    if len(data) != pin['length'] or hashlib.sha256(data).hexdigest() != pin['sha256']:
        raise SystemExit('Wrong Bill record ' + key)
    pins.append(pin['sha256'])
payload = ''.join(pins).encode('ascii')
if len(sys.argv) == 1:
    print('Five records match')
else:
    _, bdf = sys.argv
    if not re.fullmatch(r'[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]', bdf):
        raise SystemExit('Invalid BDF')
    device = Path('/sys/bus/pci/devices') / bdf
    if (Path('/sys/module/ua_apollo/parameters/mkii_duplex_bdf').read_text().strip() != bdf
            or (device / 'driver').resolve(strict=True) != Path('/sys/bus/pci/drivers/ua_apollo')):
        raise SystemExit('Wrong binding')
    fd = os.open(device / 'mkii_strips_start', os.O_WRONLY)
    try:
        if os.write(fd, payload) != 320:
            raise SystemExit('Short write, do not repeat')
    finally:
        os.close(fd)
```

## Load once and inspect

Use the reviewed module built for this kernel with its dependencies already available. Check `modinfo -p ./driver/ua_apollo.ko` and `modinfo -F depends ./driver/ua_apollo.ko`. From the repository root as administrator, after rechecking the endpoint, use this complete profile. Leave all other settings at build defaults.

```sh
insmod ./driver/ua_apollo.ko mkii_duplex_bdf="${BDF:?}" input_strips=1 dsp_status_check=2 \
  kext_connect=1 dma_per_dsp=1 dma64_audio=0 io_map=1 no_plugins=1 plugin_host=0 \
  input_strips_dsp=1 input_strips_mask=3 input_strips_inputs=0 input_strips_virtual=0 \
  input_strips_route=131071 input_strips_form=1 input_strips_params=1 input_strips_steps=0 \
  input_strips_phantom=0 mixer_fw_stage=0 pcie_tuning=0 full_shutdown=0 warm_dma_reset=0 \
  dsp_ready_wait=1 rate_ack_real=1 post_start_clock=1 rate_change=0 ax_control_ext=0 \
  period_irq=0 mixer_mailbox=1 pcm_live_start=1
```

Module insertion can succeed without binding. Verify `$dev/driver` resolves to `/sys/bus/pci/drivers/ua_apollo`, both strip attributes exist and `/sys/module/ua_apollo/parameters/` matches the profile (booleans Y/N). Confirm memory and bus mastering enabled with no PCI errors. Take N from the single `$dev/sound/cardN`. Set `N` to that number and `card=/proc/asound/card${N:?}`. Check the following files under that card. Recheck the applicable fields after each transition.

- On a native 48 kHz start, `clock` must show source 0x0c, locked 48000 Hz index 2, firmware 0x00000201, one rate acknowledgment at 48000 Hz and `mkii_clock new confirmed 1 pcm_failed 0`. The count records a send. Check consumption in `dsp_state` below. Stop on warm ownership. Leave the clock alone on this path.
- `io_map` must show 16 capture and 10 playback channels, respectively 34 and 46 DMA slots. In `mixer_state` require valid advancing readback, both inputs line 1, phantom 0, hiz1 0, link 0 and the parked outputs above.
- `plugin_host` must show active, both DSPs owned with cold words 0x00001c03 and 0x00000003, five catalog entries, no quarantine, held, awaiting or leaked transactions, bad replies or timeouts. Initially no uploads or allocations.
- `dsp_state` must show two connected DSPs, no errors and initially idle SDK strips with mask 0x3, virtual 0 and zero passes. For each live command and response ring require sw write, WRITE_PTR, DOORBELL and POSITION equal and below 1024 once settled. Reject unreadable registers or faults.
- Require both `pcm0c/sub0/status` and `pcm0p/sub0/status` closed, `period_irq` transport 0, both owners idle, irq_dead 0 and no fallbacks. Initially transport_gen and the stop count are both 0. Check module refcnt 0 and no open control, PCM or raw nodes.

### Optional cold start at 44.1 kHz

The shared driver has **software coverage only** for this transition. Keep
the initial native 48 kHz hardware check separate. The transport still
supports only 48 kHz. Nothing in probe, PCM open or Console requests a
conversion.

On a separately approved cold run, a DUO can arrive locked to its internal
clock at 44.1 kHz while the host is set to 48 kHz. Require all other idle
checks above before considering a change. The firmware sample must be
`0x101` with exactly one acknowledgment at 44100 Hz consumed on both rings.
The host must have no strip pass, open PCM, previous transport, plug-in or
pending mixer operation. Keep both inputs on LINE with phantom off, MON
muted at minimum and HP at minimum. Keep the outputs disconnected.

Only the administrator can submit the five bytes `48000` without a newline
to the matched device's `mkii_clock_48k` attribute. This is a separate
one-shot operation before strip provisioning. Keep the device connected
and wait for the request to finish. Cancellation cannot recall a command.

Require a five-byte result. Read the diagnostics again after the request
returns. Require `mkii_clock verified confirmed 1 pcm_failed 0`, two rate
acknowledgments with the last at 48000 Hz, firmware `0x201`, both rings
drained and every other admission check above. The driver also waits for
fresh panel and descriptor evidence and holds the stopped transport for
1.5 seconds after the second acknowledgment. Ring progress proves delivery
to the device only. MIC/LINE, MIC PAD, LINK and direct-send edits remain
limited to native starts.

On a refusal, interrupted request or uncertain completion, keep the card
isolated and preserve its diagnostics. Never retry or infer success from
a later lock. A never-started session has no strip teardown receipt.
Do not issue strip commands to recover it.

## Start and use ALSA

Recheck identity and run `python3 -I /absolute/path/to/helper.py "$BDF"` **once** as administrator. This schedules one pass. Allow a few seconds for the worker and inspect the same files without repeating the request. Require DSP 1 uploads 5 (replies ok 5, bad 0), all five resident there, zero stops/releases, DSP 0 uploads 0. Require one completed 48000 Hz pass, failures 0, both individual strips live and `direct monitor off` in `mixer_state`. This indicates consumed zero sends. It cannot verify analog silence or DAW monitoring.

Grant the dedicated ordinary user temporary read/write ACLs only on this card's `/dev/snd/controlCN`, `pcmCND0c` and `pcmCND0p`. Keep the raw node private. For a silent overlap check, set N in both user terminals. Start capture first, then playback while capture runs.

```sh
arecord -D "hw:${N:?},0" -t raw -f S32_LE -r 48000 -c 16 --buffer-size=8192 --period-size=512 --fatal-errors -d 30 > /dev/null
```

```sh
aplay -D "hw:${N:?},0" -t raw -f S32_LE -r 48000 -c 10 --buffer-size=8192 --period-size=512 --fatal-errors -d 10 < /dev/zero
```

Use the same interleaved settings in an application. For the LINE setup, capture channels 0/1 carry LINE 1/2 and playback 0/1 feed MON L/R. Keep other outputs silent and software monitoring off. During overlap check both hrtimer elapsed counters advance in `period_irq`, transport 1 and transport_gen 1. This exercise checks streaming only.

## Close and remove

Let both clients finish normally. Prevent reopening, revoke the temporary ACLs and confirm both handles closed, owners idle, transport 0 and refcnt 0. Repeat all live checks including sends off and clean logs. As administrator issue `printf '%s' stop > "${dev:?}/mkii_strips_stop"` once. Require success and the target's ordered kernel messages `queued 2 stops and 5 releases (manual stop)` then `DSP 1 teardown consumed: 2 stops, 5 releases since probe`.

Require idle strips, one teardown, zero failures, DSP 1 stops 2 and releases 5, both DSPs' pools at zero used, allocations and holds, no resident modules or outstanding transactions and drained rings. Direct monitor returns to unknown. With only this endpoint bound and refcnt zero, use `rmmod ua_apollo`. Require `ua_remove: surprise=0`, module and driver link gone, same endpoint still present, enable 0, PCI command 0 or 2 with bus mastering off, no PCI status errors (mask 0xf900) and no new bridge or endpoint faults. Retire only session-specific isolation after clean removal.

**If any check fails**, keep outputs isolated, close clients normally and retain logs. Never repeat an uncertain command, force unloading, reset the link or unplug a live device. A missing receipt leaves cleanup unverified. If communication is lost, stop device access and use supervised host recovery.
