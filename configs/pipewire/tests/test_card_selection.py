"""Exercise setup-apollo-io.sh with synthetic PipeWire metadata, entirely offline."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


def apollo(label, device, card=None, widths=(16, 10), *, profiles=None):
    def obj(kind, props):
        props["alsa.driver_name"] = "ua_apollo"
        return {"type": "PipeWire:Interface:" + kind, "info": {"props": props}}

    dev = obj("Device", {} if card is None else {"api.alsa.card": card})
    dev["id"] = device
    if profiles is not None:
        dev["info"]["params"] = {"EnumProfile": [
            {"index": index, "name": name} for index, name in profiles
        ]}
    result = [dev]
    for direction, width in zip(("input", "output"), widths):
        props = {"node.name": f"alsa_{direction}.{label}.pro-{direction}-0", "audio.channels": width}
        if card is not None:
            props.update({"api.alsa.pcm.card": str(card), "device.id": device})
        result.append(obj("Node", props))
    return result


class CardSelection(unittest.TestCase):
    def setup_map(self, objects, *, expected=None, model="twin-mkii", card="2", rate="48k",
                  delay=False, status=" 99. Apollo Twin MkII [alsa]", restart=None,
                  restart_error=None, switching=False, omit_model=False, dsp_state=None,
                  profile_calls=None):
        # Restrict PATH to the tools used for file processing. Neither the
        # desktop nor the service manager can be contacted from this test.
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            for name in ("awk", "cat", "grep", "mkdir", "python3"):
                (home / name).symlink_to(shutil.which(name))
            stubs = """
pw-cli() { return 0; }
pw-dump() {
    if [ -s "$HOME/switching" ]; then
        : > "$HOME/switching"
        old=${DUMP//pro-input-0/multichannel-input}
        echo "${old//pro-output-0/multichannel-output}"
    else
        echo "$DUMP"
    fi
}
wpctl() {
    if [ "$1" = status ]; then echo "$STATUS"; fi
    if [ "$1" = set-profile ]; then
        echo "$2 $3" >> "$HOME/profiles"
        printf '%s' "$SWITCHING" > "$HOME/switching"
    fi
}
systemctl() {
    [ -n "$RESTART" ] || return 1
    if [ "$2" = restart ]; then DUMP="$RESTART"; fi
}
sleep() { :; }
source "$@"
"""
            fixture = HERE / f"{model}-io_map-{rate}.txt"
            if omit_model:
                lines = fixture.read_text().splitlines(keepends=True)
                fixture = home / "io_map"
                fixture.write_text("".join(line for line in lines if not line.startswith("model")))
            args = ["bash", "-c", stubs, "mock", str(HERE.parent / "setup-apollo-io.sh"),
                    "--io-map", str(fixture)]
            args += ["--dsp-state", str(dsp_state)] if dsp_state else ["--virtual"]
            if delay:
                args += ["--output-delay", "apollo_monitor=12"]
            if card:
                args += ["--card", card]
            result = subprocess.run(args, env={"PATH": folder, "HOME": folder,
                                               "DUMP": json.dumps(objects), "STATUS": status,
                                               "SWITCHING": "1" if switching else "",
                                               "RESTART": "" if restart is None else json.dumps(restart)},
                                    executable=shutil.which("bash"), text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            config = home / ".config/pipewire/pipewire.conf.d/apollo-io-map.conf"
            profiles = home / "profiles"
            calls = profiles.read_text().splitlines() if profiles.exists() else []
            if profile_calls is not None:
                self.assertEqual(calls, profile_calls, result.stdout)
            if restart_error:
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(restart_error, result.stdout)
                self.assertTrue(config.is_file())
                self.assertIn(f"Unverified config remains at {config}", result.stdout)
                self.assertIn("may already be active", result.stdout)
                self.assertNotIn("Setup complete!", result.stdout)
                return
            if expected is None:
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(config.exists())
                if omit_model:
                    self.assertFalse((home / "profiles").exists())
                self.assertIn("[apollo-io] ERROR:", result.stdout)
                return
            device, name = expected
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn(f"Found Apollo device ID: {device}\n", result.stdout)
            self.assertNotIn("Unverified config", result.stdout)
            generated = config.read_text()
            if delay:
                self.assertIn("libpipewire-module-filter-chain", generated)
            for module in generated.split("{ name = libpipewire-module-")[1:]:
                self.assertEqual(module.count("node.target"), 1)
                props = module.split("node.target")[1].split("}")[0]
                self.assertIn("node.dont-fallback  = true", props)
                self.assertIn("node.linger         = true", props)
                self.assertNotIn("node.dont-reconnect", module)
            targets = {line.split('"')[1] for line in generated.splitlines()
                       if "node.target" in line}
            self.assertEqual(targets, {f"alsa_input.{name}.pro-input-0",
                                       f"alsa_output.{name}.pro-output-0"})
            if profile_calls is None:
                self.assertEqual(calls, [f"{device} 1"] + (["52 1"] if restart else []))
            return generated

    def test_duo_model_matches_captured_alsa_order(self):
        root = HERE.parents[2]
        generated = subprocess.check_output(
            [sys.executable, root / "tools/gen-io-map-fixture.py",
             root / "devices/apollo-twin-mkii.json", "--mode", "spdif"], text=True)
        captured = (HERE / "twin-mkii-io_map-48k.txt").read_text()
        # Synthesized DMA slots are placeholders. Compare only the ALSA
        # indices and channel IDs that determine PipeWire positions.

        def rows(source, direction):
            section = source.split(direction + ": ")[1].split(direction + " descriptor:")[0]
            return re.findall(r"^ +ch +(\d+) +slot +\d+ +(0x\w+)", section, re.M)

        for direction, width in (("record", 16), ("playback", 10)):
            self.assertEqual(len(rows(captured, direction)), width)
            self.assertEqual(rows(generated, direction), rows(captured, direction))

    def render(self, objects, *options, success=False, card="2", use_map=True, files=None, graph_arg=True):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            for name in ("awk", "python3", "tr"):
                (home / name).symlink_to(shutil.which(name))
            for name, content in (files or {}).items():
                (home / name).write_text(content)
            graph = home / "graph=saved"
            graph.write_text(json.dumps(objects) if not isinstance(objects, str) else objects)
            stubs = """
unexpected() { echo "$@" >> "$HOME/calls"; exit 99; }
pw-cli() { unexpected pw-cli; }
pw-dump() { unexpected pw-dump; }
wpctl() { unexpected wpctl; }
systemctl() { unexpected systemctl; }
sleep() { unexpected sleep; }
mkdir() { unexpected mkdir; }
awk() {
    case "$*" in */proc/*) unexpected awk "$@" ;; esac
    command awk "$@"
}
source "$@"
"""
            args = ["bash", "-c", stubs, "mock", str(HERE.parent / "setup-apollo-io.sh")]
            if graph_arg:
                args += ["--render-from", graph.name]
            if card:
                args += ["--card", card]
            if use_map:
                args += ["--io-map", str(HERE / "twin-mkii-io_map-48k.txt")]
            before = set(home.iterdir())
            result = subprocess.run([*args, *options], env={"HOME": folder, "PATH": folder},
                                    executable=shutil.which("bash"), text=True,
                                    capture_output=True, timeout=5, cwd=home, input="")
            self.assertEqual(set(home.iterdir()), before, result.stderr)
            if success:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                return result.stdout
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertEqual(result.stdout, "")
            self.assertIn("[apollo-io] ERROR:", result.stderr)

    @staticmethod
    def saved_duo():
        graph = apollo("duo", 12, 2, profiles=[(1, "off"), (4, "pro-audio")])
        graph[0]["info"]["params"]["Profile"] = [{"index": 4}]
        return graph

    @staticmethod
    def adapters(widths=(16, 10)):
        # A private graph can create standard ALSA adapters without ACP
        # or a Device object. Identity must be checked outside that graph.
        graph = []
        for i, (name, role, stream, width) in enumerate(zip(
                ("raw.in", "raw.out"), ("Source", "Sink"), ("capture", "playback"), widths), 1):
            props = {"node.name": name, "media.class": "Audio/" + role,
                     "factory.name": "api.alsa.pcm." + role.lower(), "api.alsa.path": "hw:2,0",
                     "api.alsa.pcm.card": 2, "api.alsa.pcm.device": 0, "api.alsa.pcm.subdevice": 0,
                     "api.alsa.pcm.stream": stream, "audio.rate": 48000, "audio.format": "S32LE",
                     "audio.channels": width, "audio.position": [f"AUX{n}" for n in range(width)]}
            count = "n-output-ports" if i == 1 else "n-input-ports"
            graph.append({"type": "PipeWire:Interface:Node", "id": i, "info": {count: width, "props": props}})
        for i, width in enumerate(widths, 1):
            for n in range(width):
                props = {"node.id": i, "port.direction": "out" if i == 1 else "in",
                         "port.id": n, "audio.channel": f"AUX{n}", "port.physical": True}
                graph.append({"type": "PipeWire:Interface:Port", "info": {
                    "direction": "output" if i == 1 else "input", "props": props}})
        return graph

    def test_explicit_pcm_pair_renders_only_input_12_and_mon(self):
        opts = ("--pcm-pair", "raw.in", "raw.out")
        for width, card in [((16, 10), "twin-mkii"), ((22, 24), "x4")]:
            with self.subTest(model=card):
                graph = self.adapters(width)
                graph[2]["info"]["props"]["node.id"] = "1"
                graph.append({"type": "PipeWire:Interface:Port", "info": {"props": {
                    "node.id": 2, "port.direction": "out", "port.monitor": True,
                    "port.id": 0, "audio.channel": "AUX0"}}})
                config = self.render(graph, *opts, "--io-map", str(HERE / f"{card}-io_map-48k.txt"),
                                     use_map=False, success=True)
                self.assertEqual(re.findall(r'node\.name\s*=\s*"([^"]+)"', config),
                                 ["apollo_mic_stereo", "apollo_monitor"])
                self.assertEqual(re.findall(r'node\.target\s*=\s*"([^"]+)"', config), list(opts[1:]))
                self.assertEqual(config.count("AUX0 AUX1"), 2)
                self.assertEqual(config.count("FL FR"), 2)
                for flag in ("node.dont-fallback", "node.dont-reconnect"):
                    self.assertEqual(len(re.findall(rf"{re.escape(flag)}\s*=\s*true", config)), 2)
        self.render(self.adapters())  # never claim a Pro Audio match
        self.render(self.adapters(), *opts, graph_arg=False)
        self.render(self.adapters(), *opts, use_map=False)
        self.render(self.adapters(), *opts, card="")
        self.render(self.saved_duo(), *opts)
        self.render(self.adapters(), "--pcm-pair", "raw.out", "raw.in")
        self.render(self.adapters(), "--pcm-pair", "raw.out", "raw.out")
        self.render(self.adapters(), *opts, "--virtual")
        self.render(self.adapters(), *opts, "--extra")
        self.render(self.adapters(), *opts, "--output-delay-file", "/dev/null")

    def test_explicit_pcm_pair_rejects_stale_or_inconsistent_saved_maps(self):
        raw = (HERE / "twin-mkii-io_map-48k.txt").read_text()
        for old, new in [("layout)", "layout), stale: streams re-prepare"),
                         ("playback descriptor:", "playback descriptor: last read not usable (00000000), "
                                                  "last valid one below\nplayback descriptor:"),
                         ("record: 16", "record: 8"), ("playback: 10", "playback: 12"),
                         ("48000 Hz", "44100 Hz"), ("0x0902  MON R", "0x0903  MON R")]:
            with self.subTest(case=new):
                self.assertIn(old, raw)
                self.render(self.adapters(), "--pcm-pair", "raw.in", "raw.out", "--io-map", "changed",
                            use_map=False, files={"changed": raw.replace(old, new)})

    def test_explicit_pcm_pair_rejects_conflicting_port_evidence(self):
        for index, key, value in [(0, "n-output-ports", 20), (1, "n-input-ports", 6),
                                  (2, "direction", "input"), (-1, "direction", "output")]:
            with self.subTest(field=key):
                graph = self.adapters()
                graph[index]["info"][key] = value
                self.render(graph, "--pcm-pair", "raw.in", "raw.out")
        self.render(self.adapters() + [{"type": "PipeWire:Interface:Link",
                    "info": {"output-node-id": "30", "input-node-id": "2"}}], "--pcm-pair", "raw.in", "raw.out")

    def test_explicit_pcm_pair_requires_the_named_pcm_layout(self):
        opts = ("--pcm-pair", "raw.in", "raw.out")
        for key, value in [("api.alsa.pcm.card", "1"), ("api.alsa.path", "hw:2,1"),
                           ("api.alsa.pcm.device", 1), ("api.alsa.pcm.subdevice", 1),
                           ("api.alsa.pcm.stream", "capture"), ("alsa.card", 8),
                           ("audio.channels", 16), ("audio.format", "S16LE"), ("audio.rate", 44100),
                           ("audio.position", None), ("audio.position", ["AUX1", "AUX0"]),
                           ("factory.name", "support.null-audio-sink"), ("device.id", 8),
                           ("alsa.driver_name", "other")]:
            with self.subTest(key=key):
                graph = self.adapters()
                graph[1]["info"]["props"][key] = value
                self.render(graph, *opts)
        self.render(self.adapters() + self.adapters()[:1], *opts)
        self.render(self.adapters()[:1], *opts)
        self.render(self.adapters()[:-1], *opts)
        swapped = self.adapters()
        swapped[2]["info"]["props"]["audio.channel"] = "AUX1"
        swapped[3]["info"]["props"]["audio.channel"] = "AUX0"
        self.render(swapped, *opts)
        self.render(self.adapters() + [{"type": "PipeWire:Interface:Link",
                    "info": {"output-node-id": 1, "input-node-id": 2}}], *opts)
        self.render("bad JSON", *opts)

    def test_render_requires_offline_inputs(self):
        graph = self.saved_duo()
        self.render(graph, card="")
        self.render(graph, card="-2")
        self.render(graph, use_map=False)
        self.render(graph, "--dry-run")
        self.render(graph, "--render-from", "missing")
        self.render(graph, "-v")
        self.render(graph, "--dsp-state", "missing")
        self.render(graph, "--io-map", str(HERE / "twin-mkii-dsp_state-analog.txt"))
        self.render("bad JSON")

    def test_render_reads_saved_operands_literally(self):
        for state in ("state=duo", "-"):
            with self.subTest(state=state):
                files = {"map=duo": (HERE / "twin-mkii-io_map-48k.txt").read_text(),
                         state: "strip 2: Virtual 1 live\nstrip 3: Virtual 2 live\n",
                         "delay=duo": "apollo_monitor=12\n"}
                result = self.render(self.saved_duo(), "--io-map", "map=duo", "--dsp-state",
                                     state, "--output-delay-file", "delay=duo", files=files,
                                     success=True, use_map=False)
                self.assertIn('"apollo_virtual_in_12"', result)
                self.assertIn('"apollo_virtual_out_12"', result)
                self.assertIn("libpipewire-module-filter-chain", result)

    def test_render_selected_x4_at_192k(self):
        x4 = apollo("x4", 11, 1, (22, 24))
        x4[0]["info"]["params"] = {"Profile": [{"name": "pro-audio"}]}
        graph = self.saved_duo() + x4
        fixture = HERE / "x4-io_map-192k.txt"
        rendered = self.render(graph, "--io-map", str(fixture), "--virtual",
                               success=True, card="1", use_map=False)
        self.assertEqual(rendered, self.setup_map(graph, expected=(11, "x4"),
                                                  card="1", model="x4", rate="192k"))
        self.assertIn("2 channel(s) have no DMA slot at the current rate (silent)", rendered)
        legacy = re.sub(r"0x[0-9a-fA-F]{4}", "0x0000", fixture.read_text())
        self.render(graph, "--io-map", "legacy", files={"legacy": legacy}, card="1", use_map=False)

    def test_render_requires_active_profile(self):
        graph = self.saved_duo()
        params = graph[0]["info"]["params"]
        for profiles in ([], [{}], [{"index": 1}], [{"name": "off"}],
                         [{"index": 4}, {"index": 4}]):
            params["Profile"] = profiles
            self.render(graph)
        del params["EnumProfile"]
        params["Profile"] = [{"index": 1}]
        self.render(graph)
        params["Profile"] = [{"name": "pro-audio"}]
        rendered = self.render(graph, "--output-delay", "apollo_monitor=12", success=True)
        self.assertIn("libpipewire-module-filter-chain", rendered)
        self.assertIn('node.target         = "alsa_output.duo.pro-output-0"', rendered)

    def test_render_requires_identifiable_pair(self):
        graph = self.saved_duo()
        self.render(graph, card="1")
        self.render(graph[1:])
        self.render(graph[:-1])
        self.render(graph + apollo("other", 13, 2))
        self.render(graph + apollo("duo", 13, 1))
        self.render(graph + apollo("extra", 12, 2)[1:2])
        for index, key, value in ((1, "audio.channels", None), (2, "audio.channels", 24),
                                  (1, "device.id", None), (2, "device.id", 13),
                                  (2, "api.alsa.pcm.card", "1"),
                                  (1, "audio.position", ["AUX1", "AUX0"]),
                                  (2, "node.name", 'bad".pro-output-0'),
                                  (1, "node.name", "bad\n.pro-input-0")):
            with self.subTest(key=key, value=value):
                pair = self.saved_duo()
                props = pair[index]["info"]["props"]
                if value is None:
                    del props[key]
                else:
                    props[key] = value
                self.render(pair)
        for obj in graph:
            props = obj["info"]["props"]
            props.pop("api.alsa.card", None)
            props.pop("api.alsa.pcm.card", None)
        self.render(graph)

    def test_duo_analog_only_loopbacks(self):
        other = apollo("x4", 11, 1, (22, 24))
        config = self.setup_map(other + apollo("duo", 12, 2), expected=(12, "duo"),
                                restart=apollo("duo", 52, 2) + other,
                                dsp_state=HERE / "twin-mkii-dsp_state-analog.txt")
        rendered = self.render(other + self.saved_duo(), "--dsp-state",
                               str(HERE / "twin-mkii-dsp_state-analog.txt"), success=True)
        self.assertEqual(rendered, config)
        # Default setup must not publish the four unprovisioned Virtual
        # channels, even though they are present in both PCM directions.
        paths = []
        for module in config.split("{ name = libpipewire-module-loopback")[1:]:
            name, = re.findall(r'node\.name\s*=\s*"([^"]+)"', module)
            target, = re.findall(r'node\.target\s*=\s*"([^"]+)"', module)
            positions = re.findall(r"audio\.position\s*=\s*\[ (.*?) \]", module)
            paths.append((name, target, positions))
        source = "alsa_input.duo.pro-input-0"
        self.assertCountEqual(paths, [
            ("apollo_mic_1", source, ["AUX0", "MONO"]),
            ("apollo_mic_2", source, ["AUX1", "MONO"]),
            ("apollo_mic_stereo", source, ["AUX0 AUX1", "FL FR"]),
            ("apollo_spdif_in", source, ["AUX8 AUX9", "FL FR"]),
            ("apollo_monitor", "alsa_output.duo.pro-output-0", ["FL FR", "AUX0 AUX1"]),
        ])

    def test_restart_reselects_the_same_card(self):
        old = apollo("mkii", 12, 2)
        other = apollo("x4", 12, 1, (22, 24))
        self.setup_map(old, expected=(12, "mkii"), restart=other + apollo("mkii", 52, 2))
        self.setup_map(old, restart=other, restart_error="did not return", profile_calls=["12 1"])
        self.setup_map(old, restart=apollo("changed", 52, 2), restart_error="node names changed",
                       profile_calls=["12 1", "52 1"])

    def test_device_profile_index_reselected_after_restart(self):
        other = apollo("x4", 11, 1, (22, 24), profiles=[(1, "pro-audio")])
        old = apollo("mkii", 12, 2, profiles=[(1, "multichannel"), (4, "pro-audio")])
        restarted = apollo("mkii", 52, 2, profiles=[(1, "multichannel"), (7, "pro-audio")])
        self.setup_map(other + old, expected=(12, "mkii"), restart=restarted + other,
                       profile_calls=["12 4", "52 7"])

    def test_empty_profile_list_preserves_legacy_fallback(self):
        self.setup_map(apollo("mkii", 12, 2, profiles=[]), expected=(12, "mkii"),
                       profile_calls=["12 1"])

    def test_device_profile_conflicts_prevent_profile_switch(self):
        for profiles in ([(1, "multichannel")],
                         [("4", "pro-audio")],
                         [(True, "pro-audio")],
                         [(-1, "pro-audio")],
                         [(4, "pro-audio"), (7, "pro-audio")],
                         [(4, "pro-audio"), (4, "multichannel")]):
            with self.subTest(profiles=profiles):
                self.setup_map(apollo("mkii", 12, 2, profiles=profiles), profile_calls=[])

    def test_profile_conflict_after_restart_leaves_config_unverified(self):
        old = apollo("mkii", 12, 2, profiles=[(4, "pro-audio")])
        restarted = apollo("mkii", 52, 2, profiles=[(7, "pro-audio"), (7, "multichannel")])
        self.setup_map(old, restart=restarted, restart_error="one pro-audio profile index",
                       profile_calls=["12 4"])

    def test_profile_switch_before_and_after_restart(self):
        self.setup_map(apollo("mkii", 12, 2), expected=(12, "mkii"), switching=True,
                       restart=apollo("mkii", 52, 2))

    def test_profile_metadata_overrides_name(self):
        pair = apollo("mkii", 12, 2)
        props = pair[1]["info"]["props"]
        props["device.profile.name"] = "pro-input-0"
        self.setup_map(pair, expected=(12, "mkii"))
        props["device.profile.name"] = "multichannel-input"
        self.setup_map(pair)
        del props["device.profile.name"]
        props["node.name"] = "alsa_input.mkii.multichannel-input"
        self.setup_map(pair)

    def test_declared_pcm_layout(self):
        pair = apollo("duo", 12, 2)
        source, sink = (obj["info"]["props"] for obj in pair[1:])
        source.update({"media.class": "Audio/Source", "api.alsa.pcm.stream": "capture",
                       "api.alsa.pcm.device": 0, "audio.position": [f"AUX{i}" for i in range(16)]})
        sink.update({"media.class": "Audio/Sink", "api.alsa.pcm.stream": "playback",
                     "api.alsa.pcm.device": "0",
                     "audio.position": "[ " + ", ".join(f"AUX{i}" for i in range(10)) + " ]"})
        del source["audio.channels"]
        self.setup_map(pair, expected=(12, "duo"))

    def test_conflicting_pcm_identity(self):
        for index, key, value in (
                (1, "media.class", "Audio/Sink"),
                (2, "media.class", "Stream/Output/Audio"),
                (1, "api.alsa.pcm.stream", "playback"),
                (2, "api.alsa.pcm.stream", "capture"),
                (1, "api.alsa.pcm.device", 1),
                (2, "api.alsa.pcm.device", "1")):
            with self.subTest(key=key, value=value):
                pair = apollo("duo", 12, 2)
                pair[index]["info"]["props"][key] = value
                self.setup_map(pair, profile_calls=["12 1"])

    def test_mkii_positions_must_match_channel_indices(self):
        positions = [f"AUX{i}" for i in range(16)]
        for order in (["AUX1", "AUX0"] + positions[2:], ["AUX1"] + positions[1:],
                      positions[:-1], positions + ["AUX16"]):
            with self.subTest(order=order):
                pair = apollo("duo", 12, 2)
                props = pair[1]["info"]["props"]
                del props["audio.channels"]
                props["audio.position"] = order
                self.setup_map(pair, profile_calls=["12 1"])

        restarted = apollo("duo", 52, 2)
        restarted[2]["info"]["props"]["audio.position"] = " ".join(reversed(positions[:10]))
        self.setup_map(apollo("duo", 12, 2), restart=restarted,
                       restart_error="Cannot verify the selected Apollo",
                       profile_calls=["12 1", "52 1"])

    def test_mkii_positions_are_not_inferred_from_width(self):
        pair = apollo("other", 12, 2)
        pair[1]["info"]["props"]["audio.position"] = [f"AUX{i}" for i in reversed(range(16))]
        self.setup_map(pair, model="twin-x", expected=(12, "other"))
        self.setup_map(pair, omit_model=True, expected=(12, "other"))

    def test_active_profile_index_cannot_be_a_boolean(self):
        pair = apollo("duo", 12, 2, profiles=[(1, "pro-audio")])
        pair[0]["info"]["params"]["Profile"] = [{"index": True}]
        self.setup_map(pair, profile_calls=["12 1"])

    def test_stale_active_profile(self):
        pair = apollo("duo", 12, 2, profiles=[(1, "multichannel"), (4, "pro-audio")])
        params = pair[0]["info"]["params"]
        for active in ({"name": "multichannel"}, {"index": 1}):
            with self.subTest(active=active):
                params["Profile"] = [active]
                self.setup_map(pair, profile_calls=["12 4"])
        params["Profile"] = [{"name": "pro-audio", "index": 4}]
        other = apollo("other", 11, 1)
        other[0]["info"]["params"] = {"Profile": [{"name": "off"}]}
        self.setup_map(other + pair, expected=(12, "duo"), profile_calls=["12 4"])

        restarted = apollo("duo", 52, 2)
        restarted[0]["info"]["params"] = {"Profile": [{"name": "off"}]}
        self.setup_map(pair, restart=restarted, restart_error="Cannot verify the selected Apollo",
                       profile_calls=["12 4", "52 1"])

    def test_x4_at_192k(self):
        # Both captured maps expose 22/24 ALSA channels. Only DMA slots shrink.
        self.setup_map(apollo("x4", 11, 2, (22, 24)), expected=(11, "x4"),
                       model="x4", rate="192k", restart=apollo("x4", 52, 2, (22, 24)))
        self.setup_map(apollo("x4", 11, 2, (20, 20)), model="x4", rate="192k")

    def test_delayed_sink_target(self):
        self.setup_map(apollo("mkii", 12, 2), expected=(12, "mkii"), delay=True)

    def test_target_name_collision_across_cards(self):
        self.setup_map(apollo("same", 11, 1) + apollo("same", 12, 2))

    def test_select_each_card(self):
        devices = apollo("x4", 11, 1, (22, 24)) + apollo("mkii", 12, 2)
        self.setup_map(devices, expected=(12, "mkii"))
        self.setup_map(devices[::-1], expected=(11, "x4"), model="x4", card="1")
        self.setup_map(devices, card="")

    def test_missing_numbers(self):
        old = apollo("old", 11)
        self.setup_map(old, expected=(11, "old"))
        self.setup_map(old + apollo("new", 12, 2), expected=(12, "new"))
        self.setup_map(old + apollo("other", 12))
        self.setup_map(old + apollo("other", 12, 1)[1:])

    def test_text_fallback(self):
        nodes = apollo("old", 99)[1:]
        self.setup_map(nodes, expected=(99, "old"), card="")
        self.setup_map(nodes, card="", status=" 99. Apollo Twin MkII [alsa]\n 100. Apollo Twin MkII [alsa]")
        self.setup_map([], card="", omit_model=True, status=" 99. Apollo USB [alsa]")

    def test_card_on_device_only(self):
        pair = apollo("other", 11, 1) + apollo("mkii", 12, 2)
        for obj in pair:
            p = obj["info"]["props"]
            if "api.alsa.card" in p:
                p["alsa.card"] = p.pop("api.alsa.card")
            else:
                del p["api.alsa.pcm.card"]
        self.setup_map(pair, expected=(12, "mkii"))
        for obj in pair:
            obj["info"]["props"].pop("device.id", None)
        self.setup_map(pair)

    def test_node_only_numbers(self):
        pair = apollo("other", 11, 1) + apollo("mkii", 12, 2)
        for dev in pair[::3]:
            del dev["info"]["props"]["api.alsa.card"]
        self.setup_map(pair, expected=(12, "mkii"))

    def test_incomplete_or_conflicting(self):
        self.setup_map(apollo("other", 11, 1))
        self.setup_map(apollo("duplicate", 11, 2) + apollo("mkii", 12, 2))
        self.setup_map(apollo("mkii", 12, 2, (16, 24)))
        self.setup_map(apollo("mkii", 12, 2, (22, 10)))
        self.setup_map(apollo("other", 11, 1) + apollo("mkii", 12, 2)[:-1])
        conflict = apollo("mkii", 12, 2)
        conflict[1]["info"]["props"]["alsa.card"] = 1
        self.setup_map(conflict)


if __name__ == "__main__":
    unittest.main()
