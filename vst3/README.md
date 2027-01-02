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

Keep the class codes and parameter order in `classics.json` stable across
sessions. Titles can share a render ID and still require different controls.
The catalogue describes client identities. It grants no licences and makes
no claim that an effect loads or processes audio on a particular device.
That requires a matching owner, an authorized processor and a measured return.

## Build the optional 1176LN VST3 client

The Linux target builds a mono processor and controller for the host's
generic parameter view. It uses the shared queue and the existing 1176
session protocol. It includes no device owner, DSP implementation or
custom editor.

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

The client sources are GPL-2.0-only. The pinned Steinberg SDK components
use the MIT license. Keep [the SDK notice](VST3-SDK-LICENSE.txt) in the
bundle's `Contents/Resources` when distributing builds.
