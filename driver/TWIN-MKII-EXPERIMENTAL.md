# Twin MkII DUO input strip experiment

This follow-up extends the native Thunderbolt 2 bring-up patch. It is an
isolated diagnostic path, disabled by default. It does not enable input
strips for normal desktop applications.

On a MacBookPro11,3 running Ubuntu 24.04.5, kernel 7.0.0-56-generic,
firmware 0x090f8d84, the DUO accepted five locally supplied Mic Input
Strip modules on DSP 1. The cold boot words were 0x00001c03 and
0x00000003. The first run verified start and manual teardown with all
analog cables removed. In a separate cold run with two rear LINE inputs,
ALSA captured 288000 frames at 48 kHz, S32_LE, 16 channels in S/PDIF
mode. Each Mac headphone channel supplied a different sine wave.

| ALSA channel (zero-based) | Input gain | 997 Hz | 1499 Hz |
| --- | ---: | ---: | ---: |
| 0, LINE 1 | 40 dB | -25.3 dBFS | -106.7 dBFS |
| 1, LINE 2 | 42 dB | -118.6 dBFS | -23.1 dBFS |

Levels are single-frequency estimates over the middle second. DMA slots
0, 1, 26 and 27 carried nonzero samples. Both internal monitor returns
contained both input tones. Avoid analog output-to-input loops because of
the feedback risk. The same source reached the front-panel meters in an
earlier warm run without strips, but only the internal playback reference
appeared in DMA then. The cold and warm runs differ in more than one
setting, so the comparison does not isolate a single causal change.

The capture test recorded no xrun, AX fault, PCIe error or timer fallback.
Both runs verified consumption of two stops and five releases before
unloading. No proprietary modules, captures or machine-specific launcher
are included. The test requires an explicit PCI address, a privileged
manual gate with five matching digests and a separate stop request.
The optional mkii_capture_once parameter allows one privileged recording
in this mode. Playback clients, mixer controls and general device ioctls
remain blocked. The test does not establish duplex operation with strips,
other firmware revisions, other clock rates or Thunderbolt adapters.

## Interface and limits

The diagnostic was run with the endpoint isolated from desktop clients.
The administrator selected its complete PCI address with
`mkii_test_bdf`. The driver checks the device type, public type,
subsystem, DSP count, FPGA revision and firmware release. After a cold
start, the host must own both DSPs. Do not force ownership or reuse warm
boot words. A DSP or PCIe fault can hang the computer. Do not use this
experiment as a boot-time service.

The validated recipe uses DSP 1, two analog inputs, mask 3, no virtual
strips, SDK form 1, parameter layout 1, steps 0 and route 0x1ffff.
Phantom resync, the legacy mixer firmware stage, additional plug-ins and
warm DMA reset were disabled. The test used the real 48 kHz rate
acknowledgment and descriptor mapping. It did not change firmware in
flash.

The root-only PCI device attribute `mkii_strips_start` accepts exactly
320 lowercase ASCII hex characters, with no separators or newline. These
are five independently verified SHA-256 digests in recipe order, module
IDs 0eb, 0da, 0a5, 0c2 and 12b. The kernel compares those digests with
the actual modules in the catalog. Matching digests confirm byte identity
with the administrator's reference. They do not authenticate the source.
A successful write schedules one pass. Check both `plugin_host` and
`dsp_state` for ownership, five successful replies, two live strips and
no errors before opening capture.

The capture gate checks LINE on both channels, 48V off, front Hi-Z
disconnected and a gain readback of 28–47 dB per channel. This range
describes the test setup only. ALSA requires a privileged client, 16
channels of S32_LE at 48 kHz, and an 8192-frame buffer. Only channels 0
and 1 are the unmixed LINE inputs. Keep speakers and headphones
disconnected during the experiment. The shared transport enables both
hardware directions even with only a capture client.

After a healthy capture closes, the root-only `mkii_strips_stop`
attribute takes the four bytes `stop` without a newline. Verify the DSP
consumed two stops and five releases, the command and response rings
drained and no transactions or memory allocations remain before unloading.
A failed health check is a reason to stop the experiment. Do not retry
automatically, force a driver unload or reset a stalled PCIe link.
