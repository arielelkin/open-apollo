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
