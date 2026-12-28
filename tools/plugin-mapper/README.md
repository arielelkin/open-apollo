# plugin-mapper

Builds the runtime bundles the mixer daemon hosts UA plug-ins with
(`mixer-engine/NATIVE-HOSTING.md`), on the user's machine, from their own UAD install. Setup runs
it when plug-in hosting is ticked (`scripts/setup-plugin-hosting.sh`); by hand:

```sh
python3 -m venv --system-site-packages ~/.local/share/open-apollo/plugin-venv
~/.local/share/open-apollo/plugin-venv/bin/pip install -r requirements.txt
cd tools/plugin-mapper
~/.local/share/open-apollo/plugin-venv/bin/python3 -m plugin_mapper --from /path/to/windows
```

`--from` is the Windows install root. It also needs what setup installed: the DSP modules
(`oa-assets dsp`, `/lib/firmware/universal-audio/plugins`), the panel specs
(`scripts/install-panels.sh`) and, for a few plug-ins whose step lists are preset names, the
texts `oa-assets plugins` imports. Options: `--all` (every installed plug-in with a panel spec,
not only `mixer-engine/device_maps/native_known_good.json`), `--only NAME` (repeatable),
`--workers N` (default: CPU cores - 1, or `OA_PLUGIN_MAP_WORKERS`), `--out DIR` (default
`~/.local/share/open-apollo-plugin-maps`), `--work DIR` (scratch, default
`~/.cache/open-apollo/plugin-mapper`; delete it freely), `--authorized auto|all|FILE` (default
`auto`: only what the Apollo authorizes, asked of the running daemon or else the device; with no
answer every selected plug-in), `--markers` (`::progress` lines for the setup wizard), `--force`
and `--retry-failures`.

`python3 -m plugin_mapper stage --from ROOT --to DIR` copies what mapping reads (the known-good
plug-in DLLs, `UAD2SDK.dll`, the few data files plug-ins open) into DIR, laid out like the
install; setup maps from that copy so mapping can go on after the Windows partition is closed.

`python3 -m plugin_mapper tables [--only NAME ...]` learns emulator-free control tables for mapped
plug-ins (`tables.py`): which words each control writes and which controls they depend on, every
value of them, the formatter texts, checked by a differential gate against the emulator (random
control sequences from freshly loaded plug-ins must give identical events, values and texts).
A passing bundle gets `<bundle>.tables` and the daemon controls it without the emulator; a refused
one gets its reason in `index.json` `tables`. Options: `--changes N` (gate length, default 3000),
`--workers`, `--force`, `--retry-failures`, `--out`. See docs/plugin-mapping.md.

Plug-ins are mapped one per worker, each line on stdout as it starts and ends (`Mapping 12/37:
UAD Pultec EQP-1A (mono, stereo)…`, then `done 41.0 s · ~6 min left`), with `progress.json` and
`index.json` rewritten after each one. A plug-in's maps are reused until its DLL, `UAD2SDK.dll`,
the mapper (`MAPPER_VERSION`) or its known-good entry changes; a plug-in that failed with the
same inputs is not tried again unless `--retry-failures`.

Nothing here loads a DLL into a process or talks to a device or the network: every plug-in
runs inside Unicorn, against the user's own `UAD2SDK.dll`. The output is made from UA's code and
stays on that machine; `tools/check-clean-repo.py` refuses it in the repository.

## Reproduce startup offline

A historical hardware result may use a different implementation. The previous UA 1176LN
Legacy provider used hand-built tables, and the previous AKG BX 20 result used startup
words from a Mac trace. Both titles can be mapped directly from a Windows UAD 12.0.0-602
installation. Their layouts still need live qualification with these maps.

From the repository root, activate the mapper environment and set `WIN` to the absolute
Windows installation path. Use the original installation here because the default `stage`
selection omits these titles. The example uses installed panel specs and Console strip
modules. For a private import, point `SPECS` at the specs and `STRIP` at the directory
containing the five strip `.bill` files. Keep the output outside the checkout.

```bash
SPECS=/usr/share/open-apollo/plugin-specs
STRIP=/lib/firmware/universal-audio/dsp
CHECK=$(mktemp -d)
oa-assets dsp --from "$WIN" --out "$CHECK/dsp"
(
  cd tools/plugin-mapper
  python3 -m plugin_mapper --from "$WIN" --specs "$SPECS" --module-store "$CHECK/dsp" \
    --work "$CHECK/work" --out "$CHECK/maps" --workers 1 \
    --only "UAD UA 1176LN Legacy" --only "UAD AKG BX 20"
)
python3 tools/plugin-qualify.py --maps "$CHECK/maps" --specs "$SPECS" --out "$CHECK/checks" \
  offline --verify-startup --strip-dir "$STRIP" \
  --only "UAD UA 1176LN Legacy" --only "UAD AKG BX 20"
```

With `--only`, the mapper selects the named DLLs offline. The qualification tool
checks each indexed layout in a fresh process with a 15-minute timeout. A mono-only
map checks mono only. Inspect the layout names in the output for stereo coverage.
Provider construction exercises startup replay, carrier composition, CREATE and
observation planning. The bundle contains no reference plans to compare. The
emulator checks the DLL and SDK identities and compares startup events, final DSP
words, parameter integers and formatted texts with the map. Cached defaults and
tables are ignored.

Each `$CHECK/checks/startup/<plug-in>-<layout>.json` records the last completed
check for that layout. Check the exit status too. An unreadable bundle can stop
the tool before it replaces an earlier result. `pass` means startup matched, `fail` means a comparison
differed, and `error` means verification could not complete. For setup errors check
the mapper dependencies, original DLLs and SDK, metadata, module store and strip
directory. Ordinary offline checks update only the standard qualification files.
With `--verify-startup`, a missing requested title, indexed mapping failure, failed
panel check, startup difference or verification error returns a nonzero exit status.

Repeat the last command for another cold start. Keep a separate output directory
for each independent build. The metadata path in the profile can differ between
builds. These offline checks leave Console offerings and board authorization
unchanged. Live load, control readback, meters, latency and audio need separate checks.

## How it works

| Stage | Code | What it does |
|---|---|---|
| inventory | `inventory.py` | RTTI and descriptor-producer candidates per DLL (static) |
| discovery | `discovery/run_catalog.py`, `discovery/stages/` | CHyp/JUCE plug-ins: parameter block, program loader, CRT/host context, parent binding, formatter ABI (one worker process per plug-in, static) |
| discovery | `discovery/*_profiles.py` | the hand-profiled families (DSPAudioProcessor, VST2 IUADPlug, BX, relab, VST-main, ParamObj, Sonnox) and Softube's engine, found from the DLL |
| execution | `execution/run_catalog.py`, `executor/` | constructs each plug-in, loads its Console defaults, reads the DSP descriptor, sweeps every control and checks each restore |
| bundle | `carrier/build_bundle.py` | descriptor, startup words, control sweep, parameter metadata and the executed profile |

Parameter names, step labels and Console defaults come from the panel specs, which match the
Console's own values for every live plug-in. Without a Console capture the program loader is
the authority on the default vector it accepts. The mapper prefers the plug-in's reported latency,
then the known-good list, and records 0 with `latency_source: unknown` when neither is available.

`executor/win32-ctype.json` is Wine's Win32 character-type tables (from Wine 11.19's
`sortdefault.nls`, LGPL; `executor/build_win32_tables.py` rebuilds it), which the plug-ins' C
runtime reads.

## Limits

- The DSPAudioProcessor, VST-main, ParamObj and Sonnox profiles pin addresses in the DLLs of
  UAD 11.8.3 and refuse other versions. The others are found from the DLL itself; a different
  `UAD2SDK.dll` is used but recorded (`index.json`, `uad_sdk_sha256`).
- Unison preamps, UADx-only plug-ins and the third-party families other than Softube's are not
  mapped. Softube-engine maps carry data modules the host uploads with a filler pool and then
  overwrites (`carrier/descriptor.py`, `host_filled`), which the native carrier does not send yet.
- 48 kHz only.
