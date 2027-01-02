# DAW insert client

The client pairs host blocks with returned audio using sample positions.
The common queue carries 256-frame blocks at 48 kHz. A session can have a
different host block size, and the two 48 kHz clocks can drift. The client
uses the same 12,288-frame compensation delay for wet and bypassed audio.
These are properties of this transport. They do not describe an Apollo
model's channel count, DSP capacity or analog latency.

## Run the offline tests

On Linux with CMake 3.19 or later and a C++17 compiler, run from the project root.

```sh
cmake -S vst3 -B build/insert -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build/insert
ctest --test-dir build/insert --output-on-failure
```

The tests use in-memory queues and anonymous local sockets. They cover
separate left and right streams, timing, bypass, mix, controls, missing
returns and state identifiers. No SDK, audio service or hardware is needed.
The default configuration installs nothing.

Console and CMake read the same [insert catalogue](../console-rs/crates/ua-engine/classics.json).
Include this JSON file when packaging the VST3 sources separately. Reading
the catalogue requires no Rust compiler or desktop service.

Keep the class codes and parameter order in `classics.json` stable across
sessions. Titles can share a render ID and still require different controls.
The catalogue describes client identities. It grants no licences and makes
no claim that an effect loads or processes audio on a particular device.
That requires a matching owner, an authorized processor and a measured return.

## Build the optional 1176LN VST3 client

The Linux target builds a mono processor and controller with the host's
generic parameter view. It uses the shared queue and the existing 1176
session protocol. It includes no device owner or DSP implementation.

At 48 kHz, activating the real-time client can connect to a running
compatible owner in the user's session. Bypass keeps the stream connected
and returns full delayed dry audio. With no owner, the wet contribution
is silent. At the default 100% wet setting this means silence. Lowering
Mix lets the delayed dry share through. Installing a bundle cannot enable
hardware processing by itself.

Use CMake 3.25 or newer, Git and a local clean Steinberg VST3 SDK
`v3.8.1_build_84` checkout. Set `VST3_SDK_ROOT` to its absolute path.
Configuration checks the SDK and the `base`, `cmake`, `pluginterfaces`
and `public.sdk` submodule revisions. Nothing is downloaded.

```sh
cmake -S vst3 -B build/1176 -DCMAKE_BUILD_TYPE=Release \
    -DOPEN_APOLLO_1176=ON -DVST3_SDK_ROOT="$VST3_SDK_ROOT" -DBUILD_TESTING=ON
cmake --build build/1176
ctest --test-dir build/1176 --output-on-failure
```

The build leaves `OpenApollo1176.vst3` under `build/1176/VST3/Release`.
It disables SDK plug-in links and post-build module loading. The
`processor-state` test loads that bundle in an SDK host with a private
home and runtime directory. It reserves a unique synthetic peer before
enabling connections and checks automation, latency, queue traffic,
project recall and two inserts in series. It does not test hardware.

For the Open Apollo graphical editor, add `-DOPEN_APOLLO_EDITOR=ON`.
It needs a host with X11 embedding and a VST3 Linux run loop,
Cairo and XCB development files,
and Rust with the locked `console-rs` dependencies cached for offline
builds. To reuse an existing release build, set `OA_PANEL_ARCHIVE` to
the absolute path of its `liblegacy_panel_ffi.a`. The bridge uses the
same panel library as Console. With matching local artwork, the editor
opens in Original. Otherwise it opens in Open Apollo. Switch views in
Options → Appearance. Both use the same device and DSP owner.

The editor build adds scaling checks to `processor-state`. For the X11
interaction checks, run the following with a disposable display. This
uses the built-in panel regardless of installed artwork.

```sh
xvfb-run -a -s '-screen 0 1280x720x24 -nolisten tcp' \
    sh -c 'OA_EDITOR_TEST_DISPLAY="$DISPLAY" ctest --test-dir build/1176 -R processor-state --output-on-failure'
```

The client sources are GPL-2.0-only. The pinned Steinberg SDK components
use the MIT license. Keep [the SDK notice](VST3-SDK-LICENSE.txt) in the
bundle's `Contents/Resources` when distributing builds.

## Select additional clients

The same build can select mono and stereo layouts by their permanent
keys in [classics.json](../console-rs/crates/ua-engine/classics.json). For example, the following
builds the mono Gray compressor, stereo 1176 and mono 88RS with their
graphical editors. The mono 1176 target above is independent.

```sh
cmake -S vst3 -B build/clients -DCMAKE_BUILD_TYPE=Release \
    -DVST3_SDK_ROOT="$VST3_SDK_ROOT" -DBUILD_TESTING=ON \
    -DOPEN_APOLLO_EDITOR=ON '-DOPEN_APOLLO_CLASSICS=gray;lnst;neve88'
cmake --build build/clients
ctest --test-dir build/clients --output-on-failure
```

`OPEN_APOLLO_CLASSICS=ON` selects every buildable client. The Rev E
identifier (`reve`) remains reserved. Use a fresh build directory when
changing the list to avoid picking up bundles from an earlier build.
These targets produce developer bundles for host testing. They do not
run a metadata generator, install a session service, replace existing
plug-ins or enable new titles on a device.

Each selected layout has a host test with a simulated owner. The tests
check controller ranges, state upgrades, identity, channel order, bypass
and return timing. Stereo return tests exchange left and right on purpose
to catch accidental duplication. Passing one proves the client contract
only. Verify each DSP title and channel layout separately using authorized
hardware, including parameter response, metering and tail behaviour.
