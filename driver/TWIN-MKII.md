# Twin MkII DUO standalone ALSA session

The opt-in driver profile targets one cold Twin MkII DUO on native Thunderbolt 2, internal 48 kHz, S/PDIF layout, firmware 0x090f8d84 and FPGA 0x9c0c852b. It registers an ALSA PCM with 16 inputs and 10 outputs. It needs no desktop service, mixer daemon, GUI or licensed effect. Two DSP input strips are required for live analog recording. The target must already enumerate with the expected PCI identity.

The [hardware check](#hardware-check) exercised capture-first duplex on one DUO with 512-frame periods and an 8192-frame buffer. Keep speakers and headphones disconnected during bring-up. Other DSP counts, firmware, adapter paths, rates, digital modes and suspend are outside this profile.

## Basis for the profile

One DUO on a native TB2 Mac running Linux 7.0.0-56 supplied these observations. Addresses and serial numbers are omitted.

| Stage | Register or command sequence |
| --- | --- |
| Identity | PCI `1a00:0002`, subsystem `1a00:000d`, public type `0x12`. Cold DSP boot words `0x1c03 / 0x03`, connected `0x81c0b / 0x8000b`. Reject inherited DSPs. |
| Rate | Internal source `0x0c`, index 2, `NOTIF_RATE_INFO=0x201`, acknowledged 48000 Hz. |
| Connect | Preserve the upstream cold preamp exclusions. This profile also leaves S1 and S18–22 alone. The unknown S1 low byte and first custom preamp bank need no connect write. |
| Capture | Five Mic Input Strip modules on DSP 1, two analog instances, synchronizers 0 and 1. For each, set both control-room weights (parameter 0) to zero on DSP 1 and DSP 0. Set DSP 0's route with `{0x001e0004, bus, 7, 0x1ffff}`. Wait for consumption on both command rings. |
| Transport | `DMA_CTRL` goes from 1 to 7, `AX_CONTROL` from arm 1 to start `0x0f`. The second stream joins the existing transport. Capture slots 0/1 carry analog inputs and 26/27 carry internal MON. Playback slots 0/1 feed MON. |
| Release | Two strip stops and five module releases consumed on DSP 1. No warm reuse. |

Earlier integration builds produced a six-second LINE capture separating 997 and 1499 Hz on channels 0 and 1 at −25.3 and −23.1 dBFS. The opposite tone was below −106 dBFS. Two 120-second runs tested both open orders with 116 seconds of overlap each. Both period counters advanced with no fallbacks. The recordings contained 11,328,000 frames in total.

The shared transport can move while one client is still preparing. The callback keeps queued playback in host memory until START, maps both directions from their own start positions and silences stopped playback. The playback worker budgets 48 frames for the first copy and eight more for fetch lead, keeping a 64-frame arc clear until it can publish the tail. A missed window reports an XRUN. The host fixtures in `driver/tests/test_twin_mkii_{duplex,stop}.py` exercise starts, wrap, deadlines and cancellation.

## Hardware check

The test module used the driver sources at `b071dd2`, which adds panel freshness checks and guards for an optional idle clock change. The DUO locked at 48 kHz on attachment, so the clock change itself still has only host coverage in this series. The earlier revision `61ce2dd` uses the same PCM transport logic and lacks the additional readiness and clock checks. It passed 193 host tests and had no separate hardware run.

Capture ran while playback was prepared, cancelled, started and stopped. LINE 1 and 2 retained distinct 997 Hz and 1499 Hz tones throughout the 13.26-second test interval. The internal MON channels and a Zoom H5 on MON L/R agreed on the stereo markers.

- Cancelling a full 8192-frame prefill before START produced no marker.
- Immediate starts and a start after a one-second hold preserved the first marker on each side. Internal MON matched from stimulus frame zero.
- DROP with over 7000 frames queued at the preceding delay query produced no sustained marker continuation. Playback restarted with the new marker. The driver reported zero XRUN stops, two strip stops and five module releases.

The H5 had different input trims and captured short decays after DROP. The recordings showed the expected marker order and continuity in this run. The test used a single buffer configuration and opened capture first. Playback-first operation on this build, absolute latency, analog gain matching, the 48-frame copy and eight-frame fetch margins and missed-window handling remain unverified on hardware.

## Build and test

From the repository root with kernel headers installed, run as an ordinary user.

```sh
make -C "/lib/modules/$(uname -r)/build" M="$PWD/driver" modules
python3 -m pytest driver/tests -q
```

## Before binding

Use an attended, isolated host. A DSP or PCIe fault can hang it. Disconnect speakers and headphones, leave MON muted at minimum, HP at minimum, DIM, MONO and talkback off. Set both rear inputs to unlinked LINE with phantom off, front Hi-Z empty. Avoid output loops. Keep the outputs isolated through removal. The panel selects the input source. The PCM does not force LINE. A strip can pass sound before muting completes.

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

- `clock` must show source 0x0c, locked 48000 Hz index 2, firmware 0x00000201 and a real 48000 Hz DSP acknowledgment before starting strips. A fresh 44.1 kHz connection has one explicit idle option below. Stop on warm ownership.
- `io_map` must show 16 capture and 10 playback channels, respectively 34 and 46 DMA slots. In `mixer_state` require valid advancing readback, both inputs line 1, phantom 0, hiz1 0, link 0 and the parked outputs above.
- `plugin_host` must show active, both DSPs owned with cold words 0x00001c03 and 0x00000003, five catalog entries, no quarantine, held, awaiting or leaked transactions, bad replies or timeouts. Initially no uploads or allocations.
- `dsp_state` must show two connected DSPs, no errors and initially idle SDK strips with mask 0x3, virtual 0 and zero passes. For each live command and response ring require sw write, WRITE_PTR, DOORBELL and POSITION equal and below 1024 once settled. Reject unreadable registers or faults.
- Require both `pcm0c/sub0/status` and `pcm0p/sub0/status` closed, `period_irq` transport 0, both owners idle, irq_dead 0 and no fallbacks. Initially transport_gen and the stop count are both 0. Check module refcnt 0 and no open control, PCM or raw nodes.

### Only for a fresh internal 44.1 kHz connection

Skip this step if the DSPs already acknowledged 48000 Hz. One integration
build observed `NOTIF_RATE_INFO=0x101` and an acknowledgment at 44100 Hz
despite a 48000 Hz host target. A stopped clock request for `0x20c` led to
loss and return of lock, `0x201`, then a second DSP acknowledgment at
48000 Hz. This branch follows that sequence with the shared clock writer.
The isolated version has been tested with simulated registers.

After all other idle checks above and before loading strips, require a
stable `0x101` with exactly one 44100 Hz acknowledgment. Verify MON muted
at minimum, HP minimum, DIM and MONO off and both stored phantom flags
off. Keep all outputs isolated and leave the controls untouched. As
administrator on the verified endpoint, issue at most one request.

```sh
printf '%s' 48000 > "${dev:?}/mkii_clock_48k"
```

Require a successful write, the device log `MkII idle clock verified at
48000 Hz`, the 48 kHz readbacks above, two acknowledgments in total and
the same descriptor layout. On any failure stop here. Do not retry the
request or start strips. A partial transition can leave the clock and
DSPs at different rates. A preflight failure can consume the request.
Never reload to retry. After supervised shutdown, power-cycle the interface
before a later probe. This option never switches a running stream.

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

## Optional duplex mixer controls

The default profile exposes no write controls. Adding `mkii_controls=3`
at load enables one volatile ALSA CARD request on the original duplex
run. Leave it disabled for standalone PCM tests. The earlier integration
build demonstrated the operations below. The reduced controller still
needs hardware validation.

| Request | Command and confirmation |
| --- | --- |
| MON and HP levels | Use the shared monitor encoder for setting 2, respectively bits 0–7 and 8–15. Each level runs from 0 to 192 in half-dB steps. |
| MON mute | Write only the mute mask in setting 2, leaving mono untouched. The integration build played through HP while MON was muted. |
| Input 1 and 2 sends | Set both parameter 0 weights on each strip owner and DSP 0 to zero or `0x3f3504f3` (center). The H5 recorded separate and combined LINE signals while ALSA capture remained available with sends off. |

The write-only tuple carries operation, absolute value, panel generation
and a CLOCK_BOOTTIME deadline in nanoseconds. The driver requires an
unchanged newer page before publishing a mailbox edit or enabling a send.
After the mailbox clears, three new pages must confirm the addressed
field. Send receipts check DSP queue consumption and the driver's cached
weights. Only a separate recording can verify the physical output.

Opening PCM with the sends off follows the panel's input choices. It
does not change source or phantom power. New direct sends also require
link, phantom and Hi-Z off. End the controller while both streams are
still running and verify sends off. An ambiguous write, clock change or
stopped stream ends control access and can leave a send active. In that
case isolate outputs and preserve the session for supervised recovery.

## Close and remove

Let both clients finish normally. Prevent reopening, revoke the temporary ACLs and confirm both handles closed, owners idle, transport 0 and refcnt 0. Repeat all live checks including sends off and clean logs. As administrator issue `printf '%s' stop > "${dev:?}/mkii_strips_stop"` once. Require success and the target's ordered kernel messages `queued 2 stops and 5 releases (manual stop)` then `DSP 1 teardown consumed: 2 stops, 5 releases since probe`.

Require idle strips, one teardown, zero failures, DSP 1 stops 2 and releases 5, both DSPs' pools at zero used, allocations and holds, no resident modules or outstanding transactions and drained rings. Direct monitor returns to unknown. With only this endpoint bound and refcnt zero, use `rmmod ua_apollo`. Require `ua_remove: surprise=0`, module and driver link gone, same endpoint still present, enable 0, PCI command 0 or 2 with bus mastering off, no PCI status errors (mask 0xf900) and no new bridge or endpoint faults. Retire only session-specific isolation after clean removal.

**If any check fails**, keep outputs isolated, close clients normally and retain logs. Never repeat an uncertain command, force unloading, reset the link or unplug a live device. A missing receipt leaves cleanup unverified. If communication is lost, stop device access and use supervised host recovery.
