# SPDX-License-Identifier: GPL-2.0-only
"""Console FX commands against a fake broker and private user runtime."""

import asyncio
from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from hardware import monitor_hw_to_tapered
from panel_fixture import running, wait

ROOT = Path(__file__).resolve().parents[2]
CONSOLE = os.environ.get("OA_TEST_UACONSOLE")
sys.path.insert(0, str(ROOT / "tools"))
import oa_console as console
import oa_console_twin as twin
import oa_fx


@unittest.skipIf(os.geteuid() == 0, "desktop account only")
class TestFx(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.runtime = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.directory = self.runtime / "open-apollo"
        self.directory.mkdir(mode=0o700)
        self.path = self.directory / oa_fx.NAME
        stack.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.runtime / "config")))
        stack.enter_context(patch.object(twin.InputFx, "installed", side_effect=lambda name: name != "live-neve" and not name.startswith("input-")))
        stack.enter_context(patch.object(twin, "input_profile", return_value=True))
        owner, self.peer = [stack.enter_context(s) for s in socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)]
        self.peer.setblocking(False)
        self.fx = twin.InputFx(owner)
        self.fx.blocked = [None, None]
        self.endpoint = stack.enter_context(oa_fx.serve(self.directory, self.fx))
        self.assertIsNotNone(self.endpoint)
        self.calls = []

    def connect(self):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(client.close)
        client.settimeout(.5)
        client.connect(str(self.path))
        self.endpoint.poll(True)
        return client

    def request(self, command):
        client = self.connect()
        revision = json.loads(client.recv(8192))["revision"]
        client.send(f"{revision} {command}".encode())
        self.endpoint.poll(True)
        return client

    def packaged_cli(self):
        cli = self.runtime / "oa-daemon-client"
        subprocess.run(["bash", "-ec", 'source "$1/scripts/oa-cli.sh"; ok() { :; }; info() { :; }; '
                        'oa_install_cli "$2" "$1"', "test", ROOT, cli], check=True,
                       env=dict(PATH=os.environ["PATH"], HOME=str(self.runtime), XDG_RUNTIME_DIR=str(self.runtime)))
        return cli

    def test_packaged_session_status_reports_owner_changes_and_distinguishes_eof(self):
        cli = self.packaged_cli()
        env = dict(PATH=os.environ["PATH"], HOME=str(self.runtime), XDG_RUNTIME_DIR=str(self.runtime))
        window = console.Window(Mock())
        first = dict(phase="ready", rate=48000, output_selected=True, daw="live", active=True)
        changed = dict(first, output_selected=False)
        for mode in ("status", "timed", "normal", "lost"):
            flags = {"status": ["--status"], "timed": ["--watch", "--for", ".1"]}.get(mode, ["--watch"])
            with self.subTest(mode=mode), window.reporting(self.directory), subprocess.Popen(
                    [cli, "session", *flags], env=env, cwd=self.runtime, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True) as proc:
                try:
                    window.show(**first, input_fx=[dict(needle=0)])
                    self.assertTrue(select.select([window.status_listener], [], [], 3)[0])
                    window.accept_reader()
                    window.show(**first, input_fx=[dict(needle=1)])
                    if mode == "normal":
                        window.show(**changed)
                        window.show("stopping")
                        window.show("closed")
                    elif mode == "lost":
                        window.readers.pop().close()
                    out, err = proc.communicate(timeout=3)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                frames = [json.loads(line) for line in out.splitlines()]
                self.assertEqual(proc.returncode, int(mode == "lost"), err)
                if mode == "normal":
                    self.assertEqual(frames, [first, changed, dict(phase="stopping"), dict(phase="closed")])
                elif mode == "lost":
                    self.assertEqual([frame["phase"] for frame in frames], ["ready", "unknown"])
                else:
                    self.assertEqual(frames, [first])

    def test_closed_output_keeps_the_edit_outcome_on_stderr(self):
        args = Mock(operation="set", json=True)
        for result in ("confirmed", "unchanged", "updated"):
            with self.subTest(result=result), patch.object(oa_fx, "emit_event", return_value=False), \
                    patch.object(oa_fx, "control_diagnostic") as tell:
                self.assertEqual(oa_fx.report(args, dict(result=result)), 1)
                tell.assert_called_once_with(f"FX {result}, but the output reader closed. Do not retry.")

    def test_piped_subscriber_exit_does_not_report_owner_failure(self):
        cli = self.packaged_cli()
        env = dict(PATH=os.environ["PATH"], HOME=str(self.runtime), XDG_RUNTIME_DIR=str(self.runtime))
        window = console.Window(Mock())
        with window.reporting(self.directory), ExitStack() as stack:
            proc = stack.enter_context(subprocess.Popen(
                [cli, "session", "--watch"], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            stack.callback(proc.kill)
            self.assertTrue(select.select([window.status_listener], [], [], 3)[0])
            window.show("ready")
            window.accept_reader()
            self.assertEqual(json.loads(proc.stdout.readline()), dict(phase="ready"))
            proc.stdout.close()  # A consumer such as head -1 has finished.
            window.show("ready", input_selected=True)
            self.assertEqual(proc.wait(timeout=3), 1)
            self.assertEqual(proc.stderr.read(), "")
            self.assertFalse(window.quitting)

    def test_packaged_commands(self):
        cli = self.packaged_cli()

        def run(*args, result="confirmed"):
            with subprocess.Popen([cli, "fx", "--json", *args], cwd=self.runtime,
                                  env=dict(PATH=os.environ["PATH"], HOME=str(self.runtime),
                                           XDG_RUNTIME_DIR=str(self.runtime)),
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                deadline = time.monotonic() + 4
                while proc.poll() is None:
                    if time.monotonic() > deadline:
                        proc.kill()
                        self.fail("CLI stalled")
                    self.fx.poll()
                    self.fx.advance()
                    self.endpoint.poll(True)
                    if result in ("closed", "unknown") and self.endpoint.watchers:
                        if result == "closed":
                            self.endpoint.end_subscriptions()
                        self.endpoint.close()
                        self.endpoint.watchers.clear()
                    try:
                        op, seq, value = self.fx.packet.unpack(self.peer.recv(16))
                    except BlockingIOError:
                        time.sleep(.002)
                        continue
                    self.calls.append((op, seq, value))
                    reply = self.fx.confirmed + (value & 65535) if op == 6 else 0
                    if op == 7:
                        reply = self.fx.confirmed + 32768
                    self.peer.send(self.fx.packet.pack(0x80000000 | op, seq, reply))
                out, err = proc.communicate()
                self.assertEqual(proc.returncode, int(result not in ("confirmed", "status", "unchanged", "updated", "closed")), err)
                if args[0] == "watch":
                    frames = [json.loads(line) for line in out.splitlines()]
                    self.assertEqual(frames[-1]["result"], result)
                    return frames
                answer = json.loads(out)
                self.assertEqual(answer["result"], result)
                return answer

        run("load", "1", "mode-rec", result="invalid")
        initial = run("list", result="status")
        self.assertEqual(initial["inputs"][0]["mode"], "mon")
        specs = initial["capabilities"]
        self.assertEqual(specs["1176"]["parameters"]["release"]["substitutions"], {"21824": 21823})
        self.assertEqual(specs["1176"]["parameters"]["ratio"]["labels"][-1], "ALL")
        self.assertEqual(specs["neve88"]["parameters"]["lf"]["step"], 256)
        self.assertEqual(specs["neve88"]["meters"], [])
        self.assertEqual(specs["neve88"]["name"], "Neve 88RS")
        self.assertEqual(specs["neve88legacy"]["name"], "Neve 88RS Legacy")
        self.assertEqual(run("watch", "--for", ".05", result="status"), [initial])
        self.assertFalse(self.calls)
        self.assertIn("1176-mon", [c["id"] for c in initial["inputs"][0]["choices"]])
        loaded = run("--expect", initial["revision"], "load", "1", "1176-mon")
        self.assertEqual(loaded["inputs"][0]["active"], "1176-mon")
        invalid = run("set", "1", "1176-mon", "output", "16385", result="declined")
        self.assertIn("parameter", invalid["message"])
        edited = run("set", "1", "1176-mon", "output", "16384")
        self.assertEqual(edited["inputs"][0]["editor"]["positions"]["output"], 16384)
        run("clear", "1", "1176-rec", result="declined")
        run("clear", "1", "1176-mon")
        run("load", "1", "1176-mon")
        run("--expect", edited["revision"], "clear", "1", "1176-mon", result="stale")
        run("load", "2", "neve88-rec")
        run("set", "2", "neve88-rec", "lf", "16640")
        run("set", "2", "neve88-rec", "eq", "1")
        run("set", "2", "neve88-rec", "eq", "1", result="unchanged")
        self.assertEqual(self.calls, [(4, 1, 14), (6, 2, 14 << 20 | 1 << 16 | 16384),
                                      (5, 3, 14), (4, 4, 14), (4, 5, 1 << 16 | 19),
                                      (6, 6, 19 << 20 | 1 << 19 | 16640),
                                      (6, 7, 19 << 20 | 1 << 19 | 4 << 16 | 1)])

        before = len(self.calls)
        bypass = run("bypass", "2", "neve88-rec")["inputs"][1]
        self.assertTrue(bypass["bypassed"])
        self.assertEqual(bypass["editor"]["reason"], "Bypassed")
        run("set", "2", "neve88-rec", "lf", "16896", result="declined")
        run("mode", "2", "neve88-rec", "mon", result="updated")
        resumed = run("resume", "2", "neve88-mon")["inputs"][1]
        self.assertEqual(resumed["editor"]["positions"], bypass["editor"]["positions"])
        self.assertFalse(resumed["bypassed"])
        self.assertEqual(self.calls[before:], [(5, 8, 1 << 16 | 19), (4, 9, 1 << 16 | 20),
                                             (6, 10, 20 << 20 | 1 << 19 | 16640),
                                             (6, 11, 20 << 20 | 1 << 19 | 4 << 16 | 1)])
        run("replace", "2", "neve88-mon", "1176-rec", result="declined")
        run("replace", "2", "neve88-mon", "1176-mon")
        run("mode", "2", "1176-mon", "rec")
        run("bypass", "2", "1176-rec")
        cleared = run("clear", "2", "1176-rec", result="updated")["inputs"][1]
        self.assertEqual((cleared["active"], cleared["mode"], cleared["bypassed"]), (None, "mon", False))
        run("mode", "2", "empty", "rec", result="updated")
        self.assertEqual(self.calls[-6:], [(8, 12, 1 << 16 | 14), (5, 13, 1 << 16 | 20),
                                           (4, 14, 1 << 16 | 14), (5, 15, 1 << 16 | 14),
                                           (4, 16, 1 << 16 | 13), (5, 17, 1 << 16 | 13)])

        run("clear", "1", "1176-mon")
        run("load", "1", "1176-mon")
        frames = run("watch", "--meters", "--for", ".12", result="status")
        self.assertEqual(frames[0]["meters"], [None, None])
        self.assertEqual(frames[1]["meters"][0]["gain_reduction"], .5)
        self.assertEqual(frames[1]["meters"][0]["unit"], "needle_travel")
        self.assertEqual(frames[0]["revision"], frames[1]["revision"])
        run("load", "1", "neve88legacy-mon", "--slot", "2")
        run("set", "1", "neve88legacy-mon", "eq", "1", "--slot", "2")
        run("set", "1", "neve88legacy-mon", "lf", "8192", "--slot", "2")
        run("insert", "1", "1176-mon", "--slot", "2")
        run("set", "1", "1176-mon", "output", "16384", "--slot", "2")
        stale = run("bypass", "1", "1176-mon")
        chain = run("move", "1", "neve88legacy-mon", "1", "--slot", "3")["inputs"][0]["slots"]
        self.assertEqual([s["active"] for s in chain], ["neve88legacy-mon", "1176-mon", "1176-mon"])
        self.assertEqual([s["bypassed"] for s in chain], [False, True, False])
        self.assertEqual(chain[0]["editor"]["positions"]["lf"], 8192)
        self.assertEqual(chain[2]["editor"]["positions"]["output"], 16384)
        run("--expect", stale["revision"], "resume", "1", "1176-mon", "--slot", "2", result="stale")
        run("mode", "1", "neve88legacy-mon", "rec")
        run("save", "1", result="updated")
        run("clear", "1", "1176-rec", "--slot", "2", result="updated")
        run("clear", "1", "neve88legacy-rec")
        run("clear", "1", "1176-rec")
        dry = run("recall", "1")["inputs"][0]
        self.assertEqual(dry["saved"], "rec")
        self.assertEqual([s["active"] for s in dry["slots"]], [s["active"] for s in chain])
        self.assertTrue(dry["slots"][1]["bypassed"])
        self.assertEqual(dry["slots"][2]["editor"]["positions"]["output"], 16384)
        wet = run("recall", "1", "--print")["inputs"][0]
        self.assertEqual([s["active"] for s in wet["slots"]], ["neve88legacy-rec", "1176-rec", "1176-rec"])
        frames = run("watch", "--meters", "--for", ".12", result="status")
        self.assertEqual(frames[1]["slot_meters"][0][:2], [None, None])
        self.assertEqual(frames[1]["slot_meters"][0][2]["gain_reduction"], .5)
        frames = run("watch", result="closed")
        self.assertEqual([frame["result"] for frame in frames], ["status", "closed"])
        frames = run("watch", result="unknown")
        self.assertEqual([frame["result"] for frame in frames], ["status", "unknown"])
        self.assertIn("message", frames[-1])

    @unittest.skipUnless(CONSOLE and sys.platform == "linux", "set OA_TEST_UACONSOLE to the built Linux Console")
    def test_packaged_cli_and_open_editor_share_dsp_owner(self):
        self.check_cli_and_editor(headless=False)

    @unittest.skipUnless(CONSOLE and sys.platform == "linux", "set OA_TEST_UACONSOLE to the built Linux Console")
    def test_packaged_cli_and_attached_editor_share_dsp_owner(self):
        self.check_cli_and_editor(headless=True)

    def check_cli_and_editor(self, *, headless):
        self.panel()
        cli = self.packaged_cli()
        effect = "neve88legacy-mon"
        env = dict(PATH=os.environ["PATH"], HOME=str(self.runtime), XDG_RUNTIME_DIR=str(self.runtime),
                   OA_PLUGIN_SPECS=str(ROOT / "console-rs/tools/drive/fixtures/specs"),
                   CONSOLE_RESOURCES=str(self.runtime / "absent"))
        script = self.runtime / "fx.drive"
        lines = ["await text CLI session"] if headless else []
        lines += [
            # Open the occupied first row of the chain, above the Add plug-in row.
            "await text Neve 88RS Legacy", "click @90,355", "text Input 1", "text Slot 1 UAD MON · Record dry",
            "text 0%", "click physical-insert/eq-legacy/0/1:PluginStep(4,1)",
            "await text +12.5%",
        ]
        if headless:
            lines += [
                'click physical-insert/eq-legacy/0/1:Desktop("input-dismiss")',
                "await controls ready", "click @700,321", "controls pending",
                "close", "controls idle", "monitor false false -INF",
            ]
        else:
            lines.append("close")
        script.write_text("\n".join(lines) + "\n")

        def broker_check():
            try:
                op, seq, value = self.fx.packet.unpack(self.peer.recv(16))
            except BlockingIOError:
                return
            reply = self.fx.confirmed + (value & 65535) if op == 6 else 0
            self.peer.send(self.fx.packet.pack(0x80000000 | op, seq, reply))
            self.fx.poll()
            self.calls.append((op, seq, value))

        async def run_cli(*args):
            result = await asyncio.to_thread(subprocess.run, [cli, "fx", "--json", *args],
                                             cwd=self.runtime, env=env, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            return json.loads(result.stdout)

        async def load():
            loaded = await run_cli("load", "1", effect)
            self.assertEqual(loaded["inputs"][0]["active"], effect)
            route = await asyncio.to_thread(subprocess.run, [cli, "session", "--status"],
                                            cwd=self.runtime, env=env, capture_output=True, timeout=5)
            self.assertEqual(route.returncode, 0, (route.stdout, route.stderr))
            status = json.loads(route.stdout)
            self.assertEqual(status["phase"], "ready")
            self.assertEqual(status["rate"], 48000)
            self.assertTrue(status["input_selected"] and status["output_selected"] and status["active"])
            self.assertNotIn("input_fx", status)

        async def exercise():
            with patch.object(twin, "identity", return_value=None):
                audio = twin.Twin(None)
            audio.insert_key, audio.input_fx, audio.publication = "live", self.fx, object()
            audio.check = broker_check
            audio.controls = lambda: nullcontext(self.endpoint)
            route = dict(volume=[65536, 65536], elsewhere=False, selected=True, muted=False)
            device = Mock()
            device.check.return_value = dict(source=route, sink=route)
            monitor_path = self.directory / "m-123456789abc.sock" if headless else None
            async with running(runtime=headless, managed=headless, desktop3=headless,
                               socket_path=monitor_path) as (session, panel, port):
                if headless:
                    def delayed_write(change):
                        time.sleep(.25)
                        panel.write(change)

                    session.write = delayed_write
                with ExitStack() as cleanup:
                    gui = owner = window = None
                    peer = subprocess.PIPE
                    monitor = session.path
                    try:
                        if headless:
                            events = cleanup.enter_context(tempfile.TemporaryFile())
                            window = console.Headless(events.fileno())
                            cleanup.enter_context(window.listening(session.path))
                            cleanup.enter_context(window.reporting(self.directory))
                            owner = asyncio.create_task(asyncio.to_thread(console.interact, window, device, audio))
                            await load()
                            attachment = await asyncio.to_thread(console.attach, self.directory)
                            self.assertIsNotNone(attachment)
                            peer, monitor = attachment
                            cleanup.enter_context(peer)
                            self.assertEqual(monitor, session.path)
                        gui = cleanup.enter_context(subprocess.Popen(
                            [Path(CONSOLE).resolve(strict=True), "--panel", "--desktop-session",
                             "--engine", f"127.0.0.1:{port}", "--monitor-socket", monitor, "--drive", script],
                            cwd=self.runtime, env=env, stdin=peer, stdout=peer, stderr=subprocess.PIPE))
                        if headless:
                            peer.close()
                        else:
                            window = console.Window(gui)
                            cleanup.enter_context(window.reporting(self.directory))
                            owner = asyncio.create_task(asyncio.to_thread(console.interact, window, device, audio))
                            await load()
                        await wait(lambda: len(self.calls) >= 2 or gui.poll() is not None)
                        if gui.poll() is not None:
                            self.fail(gui.stderr.read().decode())
                        positions = (await run_cli("list"))["inputs"][0]["editor"]["positions"]
                        self.assertEqual((positions["eq"], positions["lf"]), (1, 16384))
                        edited = await run_cli("set", "1", effect, "lf", "18432")
                        self.assertEqual(edited["result"], "confirmed")
                        if not headless:
                            await asyncio.wait_for(asyncio.shield(owner), 8)
                        self.assertEqual(await asyncio.to_thread(gui.wait, 8), 0, gui.stderr.read())
                        if headless:
                            self.assertEqual(panel.state, (0, False))
                            self.assertFalse(session.invalid)
                            self.assertFalse(owner.done())
                            edited = await run_cli("set", "1", effect, "lf", "16384")
                            self.assertEqual(edited["result"], "confirmed")
                            positions = edited["inputs"][0]["editor"]["positions"]
                            self.assertEqual((positions["eq"], positions["lf"]), (1, 16384))
                    finally:
                        if window is not None:
                            window.quitting = True
                        if gui is not None and gui.poll() is None:
                            gui.kill()
                        if owner is not None:
                            await owner
            code = self.fx.codes[effect]
            expected = [(4, 1, code), (6, 2, code << 20 | 4 << 16 | 1), (6, 3, code << 20 | 18432)]
            if headless:
                expected.append((6, 4, code << 20 | 16384))
            self.assertEqual(self.calls, expected)

        asyncio.run(exercise())

    def subscribe(self, meters=False):
        client = self.connect()
        client.recv(8192)
        client.send(b"watch meters" if meters else b"watch")
        self.endpoint.poll(True)
        initial = json.loads(client.recv(8192))
        client.send(b"ack")
        self.endpoint.poll(True)
        return client, initial

    def test_watch_coalesces_gui_changes_without_blocking_writes_and_ends_on_disconnect(self):
        slow, initial = self.subscribe()
        self.assertNotIn("meters", initial)
        self.fx.request("input-fx 0 mode-rec")
        self.endpoint.poll(True)
        self.assertEqual(json.loads(slow.recv(8192))["inputs"][0]["mode"], "rec")
        self.fx.request("input-fx 0 mode-mon")
        self.endpoint.poll(True)
        writer = self.request("load 1 1176-mon")
        self.confirm(4, 14)
        final = json.loads(writer.recv(8192))
        slow.send(b"ack")
        self.endpoint.poll(True)
        self.assertEqual(json.loads(slow.recv(8192)), dict(final, result="status"))
        slow.send(b"ack")
        self.endpoint.poll(True)
        self.assertIsNone(self.fx.pending)
        self.endpoint.poll(False)
        self.assertEqual(json.loads(slow.recv(8192))["result"], "unknown")
        self.assertEqual(slow.recv(1), b"")
        self.assertFalse(self.endpoint.watchers)

    def test_unconfirmed_write_never_gets_a_clean_subscription_end(self):
        watcher, _ = self.subscribe()
        self.fx.request("input-fx 0 1176-mon")
        self.assertIsNotNone(self.fx.pending)
        self.endpoint.end_subscriptions()
        self.endpoint.close()
        self.assertEqual(watcher.recv(8192), b"")

    def test_owner_exit_with_the_last_ack_still_queued(self):
        # Exercise the actual service exit before reading the terminal
        # packet. Linux can report a reset first when the ack is unread.
        directory = self.directory / "r"
        directory.mkdir(mode=0o700)
        for normal in (True, False):
            with self.subTest(normal=normal), ExitStack() as context, \
                    socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                endpoint = context.enter_context(oa_fx.serve(directory, self.fx))
                peer.settimeout(.5)
                peer.connect(str(directory / oa_fx.NAME))
                endpoint.poll(True)
                peer.recv(8192)
                peer.send(b"watch")
                endpoint.poll(True)
                stream = oa_fx.local_events(peer, None)
                self.assertEqual(next(stream)["result"], "status")
                peer.send(b"ack")
                if normal:
                    context.close()
                    self.assertEqual(next(stream), {"result": "closed"})
                else:
                    context.__exit__(RuntimeError, RuntimeError("session lost"), None)
                    with self.assertRaises((OSError, EOFError)):
                        next(stream)

    def test_new_watch_receives_snapshot_while_dsp_meter_read_is_outstanding(self):
        self.compressor()
        self.fx.watch_meter()
        self.assertEqual(self.fx.pending[0], 7)
        plain_socket, plain = self.subscribe()
        meter_socket, metered = self.subscribe(meters=True)
        self.assertEqual(plain["revision"], metered["revision"])
        self.assertEqual(metered["meters"], [None, None])
        self.assertEqual(self.fx.pending[0], 7)
        self.endpoint.end_subscriptions()
        self.assertEqual(json.loads(meter_socket.recv(8192)), {"result": "closed"})
        self.assertEqual(json.loads(plain_socket.recv(8192)), {"result": "closed"})

    def test_expired_reader_allows_watch_and_drops_abandoned_edit(self):
        self.compressor()
        with patch.object(oa_fx.time, "monotonic", return_value=100.) as clock:
            self.fx.watch_meter()
            client = self.request("set 1 1176-mon output 16448")
            client.close()
            clock.return_value += 1
            self.endpoint.poll(True)
            self.assertIsNone(self.endpoint.reader)
            self.assertIsNone(self.endpoint.writer)
            watch = self.connect()
            watch.recv(8192)
            watch.send(b"watch")
            clock.return_value += 1
            self.endpoint.poll(True)
            self.assertEqual(json.loads(watch.recv(8192))["result"], "status")
            self.confirm(7, 14 << 20, self.fx.confirmed)
            with self.assertRaises(BlockingIOError):
                self.peer.recv(16)

    def test_edit_waiting_for_meter_expires_with_busy_receipt(self):
        self.compressor()
        with patch.object(oa_fx.time, "monotonic", return_value=100.) as clock:
            for meter_still_pending in (True, False):
                with self.subTest(meter_still_pending=meter_still_pending):
                    self.fx.watch_meter()
                    self.assertEqual(self.fx.pending[0], 7)
                    sequence = self.fx.sequence
                    client = self.request("set 1 1176-mon output 16448")
                    client.setblocking(False)
                    with self.assertRaises(BlockingIOError):
                        client.recv(8192)
                    clock.return_value += 1
                    if not meter_still_pending:
                        self.confirm(7, 14 << 20, self.fx.confirmed)
                    else:
                        self.endpoint.poll(True)
                    self.assertEqual(json.loads(client.recv(8192))["result"], "busy")
                    self.assertEqual(client.recv(1), b"")
                    if meter_still_pending:
                        self.confirm(7, 14 << 20, self.fx.confirmed)
                    self.assertIsNone(self.fx.queued)
                    self.assertEqual(self.fx.sequence, sequence)
                    with self.assertRaises(BlockingIOError):
                        self.peer.recv(16)

    def test_watch_shares_meter_with_gui_preserves_revision_and_yields_to_writer(self):
        self.compressor()
        plain, _ = self.subscribe()
        with patch.object(oa_fx.time, "monotonic", return_value=100.) as clock:
            stream, initial = self.subscribe(meters=True)
            self.confirm(7, 14 << 20, self.fx.confirmed + 65536)
            frame = json.loads(stream.recv(8192))
            self.assertEqual(frame["revision"], initial["revision"])
            self.assertEqual(frame["meters"][0]["gain_reduction"], 1.)
            self.assertIsNone(frame["meters"][1])
            plain.setblocking(False)
            with self.assertRaises(BlockingIOError):
                plain.recv(8192)
            stream.send(b"ack")
            self.fx.request("input-control 0 1 meter")
            self.endpoint.poll(True)
            self.assertIsNone(self.fx.pending)
            clock.return_value += .21
            self.fx.request("input-control 0 1 meter")
            self.confirm(7, 14 << 20, self.fx.confirmed)
            self.assertEqual(json.loads(stream.recv(8192))["meters"][0]["gain_reduction"], 0.)
            self.assertIsNone(self.fx.pending)
            clock.return_value += .76
            self.endpoint.poll(True)
            self.assertIsNone(self.fx.pending)  # stalled subscriber
            stream.send(b"ack")
            self.endpoint.poll(True)
            expired = json.loads(stream.recv(8192))
            self.assertEqual(expired["meters"], [None, None])
            self.assertEqual(expired["revision"], initial["revision"])
            writer = self.request("set 1 1176-mon output 16448")
            self.confirm(7, 14 << 20, 1)
            self.confirm(6, 14 << 20 | 1 << 16 | 16448)
            self.assertEqual(json.loads(writer.recv(8192))["result"], "confirmed")
            stream.close()
            clock.return_value += 1
            self.endpoint.poll(True)
            self.assertIsNone(self.fx.pending)

    def test_neve_frame_packets_are_distinct_from_1176_and_do_not_change_revision(self):
        for title in sorted(twin.profile.NEVE88):
            with self.subTest(title=title), patch.object(twin.InputFx, "installed", return_value=True):
                owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with owner, peer:
                    fx = twin.InputFx(owner)
                    fx.blocked[0] = None
                    endpoint = oa_fx.Endpoint(None, fx)
                    self.assertEqual(endpoint.capabilities[title]["meters"], ["neve_frames"])
                    fx.request(f"input-fx 0 {title}-mon")
                    code = fx.codes[title + "-mon"]
                    self.assertEqual(peer.recv(16), fx.packet.pack(4, 1, code))
                    peer.send(fx.packet.pack(0x80000004, 1, 0))
                    fx.poll()
                    fx.advance()
                    rev = endpoint.snapshot(True)["revision"]
                    legacy = title == "neve88legacy"
                    levels = 721 if legacy else 721 + (14 << 10) + (1 << 15)
                    for seq, packet in enumerate((levels, 0, 29, 1, 1025 if legacy else 65536), 2):
                        fx.request("input-control 0 1 meter")
                        self.assertEqual(peer.recv(16), fx.packet.pack(7, seq, code << 20))
                        peer.send(fx.packet.pack(0x80000007, seq, fx.confirmed + packet))
                        fx.poll()
                        self.assertEqual(endpoint.snapshot(True)["revision"], rev)
                        meter = endpoint.meters["meters"][0]
                        if packet in (levels, 1):
                            self.assertEqual(meter["neve_frames"], packet)
                            expected = {"compressor": 16, "gate": 22}
                            if not legacy:
                                expected.update(output=14, lamp=1)
                            self.assertEqual(meter["frames"], expected if packet == levels else dict.fromkeys(expected, 0))
                            self.assertNotIn("gain_reduction", meter)
                        else:
                            self.assertIsNone(meter)

    def test_meter_skips_bypassed_and_eq_slots(self):
        self.compressor()
        self.fx.request("input-fx 0 bypass")
        self.confirm(5, 14)
        self.fx.request("input-fx 1 neve88-rec")
        self.confirm(4, 1 << 16 | 19)
        _, initial = self.subscribe(meters=True)
        self.assertEqual(initial["meters"], [None, None])
        self.assertIsNone(self.fx.pending)

    def test_competing_gui_edit_and_unconfirmed_receipt(self):
        client = self.connect()
        revision = json.loads(client.recv(8192))["revision"]
        self.fx.request("input-fx 0 1176-mon")
        client.send(f"{revision} load 2 1176-rec".encode())
        self.endpoint.poll(True)
        self.assertEqual(json.loads(client.recv(8192))["result"], "stale")
        other = self.request("load 2 1176-rec")
        self.assertEqual(json.loads(other.recv(8192))["result"], "busy")
        self.assertIsNone(self.fx.queued)
        self.peer.recv(16)
        self.peer.send(self.fx.packet.pack(0x80000004, 1, 0))
        self.fx.poll()
        self.fx.advance()
        writer = self.request("set 1 1176-mon output 16384")
        self.assertEqual(self.fx.packet.unpack(self.peer.recv(16))[:2], (6, 2))
        writer.setblocking(False)
        with self.assertRaises(BlockingIOError):
            writer.recv(8192, socket.MSG_DONTWAIT)
        self.peer.send(self.fx.packet.pack(0x80000006, 1, self.fx.confirmed + 16384))
        self.fx.poll()
        self.endpoint.poll(True)
        state = json.loads(writer.recv(8192))
        self.assertEqual(state["result"], "unknown")
        self.assertTrue(state["inputs"][0]["unknown"])
        self.assertEqual(state["inputs"][0]["alert"], "DSP disconnected")
        self.assertEqual(state["inputs"][0]["signal"], "Signal unknown")
        self.assertEqual(self.peer.recv(16), b"")

    def test_unavailable_listener_and_malformed_or_abandoned_requests(self):
        with oa_fx.serve(self.directory, None) as endpoint:
            self.assertIsNone(endpoint)
        wrong = self.directory / "fixture"
        wrong.mkdir()
        (wrong / oa_fx.NAME).write_text("keep")
        with oa_fx.serve(wrong, self.fx) as endpoint:
            self.assertIsNone(endpoint)
        self.assertEqual((wrong / oa_fx.NAME).read_text(), "keep")
        with patch.object(oa_fx, "same_user", return_value=False):
            self.assertEqual(self.connect().recv(1), b"")
        for data in (b"\xff", b"stop", b"x" * 129):
            client = self.connect()
            client.recv(8192)
            client.send(data)
            self.endpoint.poll(True)
            client.close()
        idle = self.connect()
        idle.recv(8192)
        with patch.object(oa_fx.time, "monotonic", return_value=float("inf")):
            self.endpoint.poll(True)
        self.assertEqual(idle.recv(1), b"")
        self.assertEqual(self.fx.sequence, 0)
        writer = self.request("load 1 1176-rec")
        writer.close()
        self.peer.recv(16)
        self.peer.send(self.fx.packet.pack(0x80000004, 1, 3))
        self.fx.poll()
        self.endpoint.poll(True)
        self.assertIsNone(self.fx.slot(0, True)["active"])
        self.assertIsNone(self.endpoint.writer)

    def test_passive_meter_preserves_offer_and_declined_edit_keeps_confirmed_value(self):
        self.fx.request("input-fx 0 1176-mon")
        self.peer.recv(16)
        self.peer.send(self.fx.packet.pack(0x80000004, 1, 0))
        self.fx.poll()
        self.fx.advance()
        for command in ("set 1 1176-mon", "set 1 1176-mon output", "clear 1 1176-mon output 0",
                        "set 1 1176-mon output 0\nstop", "set 1 1176-mon output -1"):
            self.assertEqual(json.loads(self.request(command).recv(8192))["result"], "invalid")
        self.fx.request("input-control 0 1 meter")
        self.peer.recv(16)
        writer = self.request("set 1 1176-mon output 16384")
        self.assertIsNone(self.fx.queued)
        self.assertEqual(self.fx.sequence, 2)
        self.peer.send(self.fx.packet.pack(0x80000007, 2, self.fx.confirmed + 32))
        self.fx.poll()
        self.endpoint.poll(True)
        self.assertEqual(self.fx.packet.unpack(self.peer.recv(16))[:2], (6, 3))
        self.peer.send(self.fx.packet.pack(0x80000006, 3, 1))
        self.fx.poll()
        self.endpoint.poll(True)
        state = json.loads(writer.recv(8192))
        self.assertEqual(state["result"], "declined")
        self.assertEqual(state["inputs"][0]["editor"]["positions"]["output"], 20480)

    def test_complete_invalid_viewer_edits_do_not_reach_the_broker_or_end_audio(self):
        self.panel()
        with patch.object(twin, "identity", return_value=None):
            audio = twin.Twin(None)
        audio.insert_key, audio.input_fx, audio.publication = "live", self.fx, object()
        audio.controls = lambda: nullcontext(self.endpoint)
        audio.input_action = Mock(wraps=audio.input_action)
        device = Mock()
        route = dict(volume=[65536, 65536], elsewhere=False, selected=True, muted=False)
        device.check.return_value = dict(source=route, sink=route)
        with tempfile.TemporaryFile() as events:
            owner = console.Headless(events.fileno())
            owner.viewer, renderer = socket.socketpair()
            self.addCleanup(owner.detach)
            with renderer:
                renderer.sendall(b"desktop-1 input-fx 99 x\ndesktop-1 input-control 0\n"
                                 b"desktop-1 input-control 0 1 set 0 bad\n\n")

                def check():
                    if audio.check.call_count == 4:
                        self.assertFalse(owner.quitting)
                        owner.quitting = True

                audio.check = Mock(side_effect=check)
                console.interact(owner, device, audio)
        self.assertEqual(audio.input_action.call_count, 3)
        self.assertEqual(self.fx.sequence, 0)

    def test_console_serves_snapshot_and_stop_preempts_a_command(self):
        audio = Mock(rate=48000, daw_status=dict(active=True, input_fx=[]))
        audio.controls.return_value = nullcontext(self.endpoint)
        window = Mock(quitting=False)
        window.buffered_stop.return_value = False
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(.5)
            client.connect(str(self.path))

            def actions():
                yield None
                revision = json.loads(client.recv(8192))["revision"]
                client.send(f"{revision} load 1 1176-rec".encode())
                yield "stop"

            window.read.side_effect = actions()
            with patch.object(console, "ready"):
                console.interact(window, Mock(), audio)
        self.assertEqual(self.fx.sequence, 0)

    def panel(self, controls="controls attempted 0 published 0 verified 0 busy 0 invalid 0", *,
              generation=None, **changes):
        values = dict(direct_monitor="off", preamp_0_micline="line", preamp_1_micline="line",
                      preamp_0_link=False, preamp_1_link=False, preamp_0_hiz=False)
        self.fx.update({**values, **changes}, controls, generation=generation)

    def test_only_healthy_knob_transactions_preserve_slot_appearance(self):
        for published in (0, 1):
            self.panel(f"controls attempted 1 published {published} verified 0 busy 1 invalid 0")
            for index in (0, 1):
                slot = self.fx.slot(index, True)
                self.assertTrue(slot["adjusting"])
                self.assertEqual(slot["reason"], "Panel busy")
                self.assertNotIn("adjusting", self.fx.slot(index, False))
            self.fx.request("input-fx 0 0 1176-mon")
            self.assertEqual(self.fx.sequence, 0)
        with patch.object(twin.time, "monotonic", return_value=self.fx.panel_write[1]):
            self.panel("controls attempted 1 published 1 verified 0 busy 1 invalid 0")
            self.assertNotIn("adjusting", self.fx.slot(0, True))
            self.assertEqual(self.fx.slot(0, True)["reason"], "Panel busy")
        for text in ("", "controls attempted 1 published 1 verified 0 busy 1 invalid 1",
                     "controls attempted 2 published 1 verified 0 busy 1 invalid 0"):
            self.panel(text)
            self.assertNotIn("adjusting", self.fx.slot(0, True))
        self.panel()
        self.fx.pending = (6, 0, 0, 0, 64)
        for index in (0, 1):
            slot = self.fx.slot(index, True)
            self.assertTrue(slot["adjusting"])
            self.assertEqual(slot["reason"], "Adjusting effect…")
        self.panel(preamp_0_hiz=True)
        self.assertNotIn("adjusting", self.fx.slot(0, True))
        self.assertEqual(self.fx.slot(0, True)["reason"], "Hi-Z active")
        self.fx.pending = None
        self.panel()
        self.assertIsNone(self.fx.slot(0, True)["reason"])
        self.assertNotIn("adjusting", self.fx.slot(0, True))

    def confirm(self, op, value, result=None, *, advance=True):
        actual, seq, encoded = self.fx.packet.unpack(self.peer.recv(16))
        self.assertEqual((actual, encoded), (op, value))
        if result is None:
            result = self.fx.confirmed + (value & 65535) if op == 6 else 0
        self.peer.send(self.fx.packet.pack(op | 0x80000000, seq, result))
        self.fx.poll()
        if advance:
            self.fx.advance()
        self.endpoint.poll(True)

    def compressor(self):
        self.panel()
        self.fx.request("input-fx 0 1176-mon")
        self.confirm(4, 14)
        for knob, target in [(0, 17408), (1, 16384)]:
            self.fx.request(f"input-control 0 1 set {knob} {target}")
            self.confirm(6, 14 << 20 | knob << 16 | target)

    def test_restore_cuts_levels_and_switches_eq_out_before_applying_boosts(self):
        catalog = twin.classic_catalog()
        specs = {k: twin.oa_strip.controls(k, catalog, True) for k in ("maag", "helios")}
        chain = []
        target = []
        for key, edits in (("maag", {"sub": 20, "eq": 0}), ("helios", {"shelf": 10, "level": 0})):
            values = list(specs[key].defaults)
            chain.append(twin.oa_strip.Insert(key + "-rec", False, {"positions": values.copy()}))
            for name, value in edits.items():
                values[specs[key].names.index(name)] = value
            target.append(twin.oa_strip.Setting(key + "-rec", tuple(values)))
        restore = twin.Rebind(1, 0, tuple(target), "restore")
        order = []
        while edit := restore.next_setting(chain, specs):
            slot, knob, value = edit
            chain[slot].editor["positions"][knob] = value
            order.append(specs[target[slot].title].names[knob])
        self.assertEqual(order, ["level", "eq", "sub", "shelf"])

    def test_monitored_chain_waits_for_both_panel_receipts(self):
        from panel_fixture import cli

        async def run():
            async with running(runtime=True, managed=True, desktop3=True) as (session, source, port):
                source.input_fx = ("none", "none")
                session.insert_key, session.live_direct = "live", True
                self.fx.monitor = (session.path, os.getpid())
                for channel in (1, 2):
                    await wait(lambda: f"monitor{channel}" in session.options)
                    result = await cli(session, port, "--socket", session.path, str(channel),
                                       "monitor", "on", verb="input")
                    self.assertEqual(result[0], 0, result)

                def poll():
                    self.fx.update(source.current, "controls attempted 0 published 0 verified 0 busy 0 invalid 0",
                                   generation=source.generation)
                    self.endpoint.poll(True)
                    return self.fx.pending or self.fx.rebind is None

                poll()
                self.assertEqual(source.direct, "on")
                load = self.request("load 1 1176-mon")
                self.assertEqual(self.fx.sequence, 0)
                self.assertEqual(self.fx.slot(0, True)["state"], "pending")
                with self.assertRaises(BlockingIOError):
                    self.peer.recv(16)
                await wait(poll)
                self.assertEqual(source.direct, "input2")
                self.assertNotIn("imute1", session.options)
                self.assertFalse({"monitor2", "imute2", "direct2"}.intersection(session.options))
                self.assertTrue({"hp", "level", "mute", "gain2"} <= set(session.options))
                # A physical HP turn doesn't invalidate the owner's
                # reservation or alter either send.
                source.applied["hp1_level_raw"] = 147
                source.applied["hp1_level_tapered"] = monitor_hw_to_tapered(147)
                session.observer.refresh_panel()
                self.assertFalse(session.fx_interrupted)
                self.assertEqual(session._mix_state(session.observer.profile.inputs[0]), (True, True))
                source.input_fx = ("mon", "none")
                self.confirm(4, 14)
                self.assertFalse(select.select([load], [], [], 0)[0])
                await wait(poll)
                self.assertEqual(json.loads(load.recv(8192))["result"], "confirmed")
                self.assertEqual(source.direct, "on")
                self.assertEqual(source.current["hp1_level_raw"], 147)
                self.assertIn("monitor2", session.options)
                self.assertEqual(session._mix_state(session.observer.profile.inputs[0]), (True, False))
                await wait(lambda: "monitor1" in session.options)
                # A pre-publication refusal may restore the unchanged send.
                bypass = self.request("bypass 1 1176-mon")
                await wait(poll)
                self.confirm(5, 14, 1)
                await wait(poll)
                self.assertEqual(json.loads(bypass.recv(8192))["result"], "declined")
                self.assertEqual(source.direct, "on")
                self.fx.declined[0] = (0, None)
                await wait(lambda: "monitor1" in session.options)
                mode = self.request("mode 1 1176-mon rec")
                await wait(poll)
                self.confirm(5, 14)
                source.input_fx = ("rec", "none")
                self.confirm(4, 13)
                await wait(poll)
                switched = json.loads(mode.recv(8192))
                self.assertEqual(switched["result"], "confirmed")
                self.assertEqual(switched["inputs"][0]["active"], "1176-rec")
                self.assertEqual(source.direct, "on")
                await wait(lambda: "monitor1" in session.options)
                # Check the DSP budget before interrupting the existing send.
                rebind = self.request("replace 1 1176-rec neve88-rec")
                self.confirm(8, 19)
                self.assertEqual(source.direct, "on")
                await wait(poll)
                self.assertEqual(source.direct, "input2")
                self.confirm(5, 13)
                source.input_fx = ("none", "none")
                self.confirm(4, 19, 1)
                result = json.loads(rebind.recv(8192))
                self.assertEqual(result["result"], "partial")
                self.assertTrue(result["inputs"][0]["bypassed"])
                self.assertIn("Recording dry", result["inputs"][0]["reason"])
                await wait(lambda: session.fx_hold is None)
                self.assertEqual(source.direct, "input2")
                self.assertEqual(session._mix_state(session.observer.profile.inputs[0]), (True, True))
        with patch.object(os, "getppid", return_value=os.getpid()):
            asyncio.run(run())

    def test_disconnect_releases_monitor_hold_and_source_reservation(self):
        guard = self.runtime / "line-controls"
        guard.touch()
        self.fx.relay_guard = twin.reserve_source(guard)
        hold = Mock()
        self.fx.rebind = twin.Rebind(1, 0, (), "release", hold=hold, monitored=True)
        self.fx.disconnect()
        hold.peer.close.assert_called_once()
        hold.resume.assert_not_called()
        self.assertLess(self.fx.peer.fileno(), 0)
        self.assertIsNone(self.fx.relay_guard)
        with twin.reserve_source(guard):
            self.assertEqual(self.fx.slot(0, False)["alert"], "DSP disconnected")

    def test_monitored_last_removal_waits_for_unrelated_knob_before_release_and_resume(self):
        self.fx.monitor = (self.directory / "unused", os.getpid())
        self.compressor()
        self.panel(direct_monitor="input1")
        hold = Mock(expected=b"", resuming=False)
        hold.confirmed.return_value = True
        with patch.object(twin, "MonitorHold", return_value=hold):
            self.fx.request("input-fx 0 off")

        def knob(generation):
            self.panel("controls attempted 1 published 1 verified 0 busy 1 invalid 0", generation=generation)
            self.panel(generation=generation + 1)
            hold.resume.assert_not_called()
            self.assertIsNone(self.fx.pending)
            self.panel(generation=generation + 2)

        knob(12)
        self.confirm(5, 14, advance=False)
        knob(15)
        hold.resume.assert_called_once_with("none")
        hold.resuming = True
        self.panel(direct_monitor="input1")
        self.assertEqual(self.fx.receipt[1], "confirmed")
        self.assertIsNone(self.fx.rebind)
        self.assertFalse(self.fx.settings(0))

    def test_only_explicit_live_edit_capability_permits_monitored_parameter_writes(self):
        self.fx.monitor = (self.directory / "unused", os.getpid())
        self.compressor()
        line = "controls attempted 0 published 0 verified 0 busy 0 invalid 0"
        marker = "\ninput_fx_live_edit 1"
        for extra in ("", marker * 2, "\ninput_fx_live_edit 0"):
            self.panel(line + extra, direct_monitor="input1")
            self.fx.request("input-control 0 1 set 1 16448")
            self.assertIsNone(self.fx.pending)
        self.panel(line + marker, direct_monitor="input1")
        self.fx.request("input-control 0 1 set 1 16448")
        self.confirm(6, 14 << 20 | 1 << 16 | 16448)
        self.assertIsNone(self.fx.rebind)

    def test_queued_change_cannot_hold_a_newly_enabled_send(self):
        self.fx.monitor = (self.directory / "unused", os.getpid())
        self.compressor()
        self.fx.request("input-control 0 1 meter")
        self.fx.request("input-fx 0 off")
        self.assertIsNotNone(self.fx.queued)
        with patch.object(twin, "MonitorHold") as hold:
            self.panel(direct_monitor="input1")
            self.confirm(7, 14 << 20, self.fx.confirmed)
            hold.assert_not_called()
        self.assertIsNone(self.fx.queued)
        self.assertIsNone(self.fx.pending)
        self.assertEqual(self.fx.slot(0, True)["active"], "1176-mon")

    def test_restore_cuts_input_drive_before_other_strips_gain_or_enables(self):
        for neve in ("neve88", "neve88legacy"):
            specs = {k: twin.oa_strip.controls(k, twin.classic_catalog(), True)
                     for k in (neve, "1176", "maag")}
            names = specs[neve].names
            self.assertEqual([names[i] for i in (4, 5, 12, 20, 22)], ["eq", "gate", "comp", "hp", "lp"])
            for neighbor, pos in (((neve, 4, 1), 1), (("maag", 0, 20), 0)):
                chain, saved = [], []
                actions = [neighbor]
                actions.insert(pos, ("1176", 0, 8192))
                for key, knob, value in actions:
                    now = list(specs[key].defaults)
                    chain.append(twin.oa_strip.Insert(key + "-mon", False, {"positions": now.copy()}))
                    now[knob] = value
                    saved.append(twin.oa_strip.Setting(key + "-mon", tuple(now)))
                restore = twin.Rebind(1, 0, tuple(saved), "restore")
                self.assertEqual(restore.next_setting(chain, specs), (pos, 0, 8192))

    def test_non_binary_grid_uses_catalog_range_in_cli_and_stored_state(self):
        spec = twin.oa_strip.controls("subsynth", twin.classic_catalog(), False)
        self.assertEqual(spec.parameters()["blend"]["max"], 10000)
        self.assertTrue(spec.valid(0, 10000))
        self.assertFalse(spec.valid(0, 10100))

    @patch.object(twin.InputFx, "installed", return_value=True)
    def test_diagnostic_release_and_exclusive_routes(self, installed):
        codes = {"reve": 103, "pchannel": 105, "pdelay": 107, "pdelayl": 109, "preflect": 111}
        # A complete diagnostic installation never opts physical slots into DAW titles.
        current = twin.InputFx(self.fx.peer)
        self.assertTrue(codes.keys().isdisjoint(oa_fx.capabilities(current)))
        self.assertFalse(any(key.split("-")[0] in codes for key in current.keys))
        self.assertTrue(all(not current.title_enabled(title) for title in codes))
        with patch.object(twin, "classic_keys", return_value=tuple(codes)):
            installed.side_effect = lambda marker: marker != "precision"
            self.assertEqual(codes.keys() & oa_fx.capabilities(twin.InputFx(self.fx.peer)).keys(), {"reve"})
            installed.side_effect = None
            for title, code in codes.items():
                with self.subTest(title=title):
                    fx = twin.InputFx(self.fx.peer)
                    fx.blocked = [None, None]
                    endpoint = oa_fx.Endpoint(None, fx)
                    self.assertEqual(fx.codes[title + "-mon"], code + 1)

                    def dispatch(command):
                        state = endpoint.snapshot(True)
                        endpoint.offer = state["revision"]
                        return endpoint.dispatch(f"{endpoint.offer} {command}", state, expired=False)

                    key = title + "-rec"
                    self.assertIsNone(dispatch(f"load 2 {key}"))
                    self.assertEqual(self.peer.recv(16), fx.packet.pack(4, 1, 65536 + code))
                    self.peer.send(fx.packet.pack(0x80000004, 1, 0))
                    fx.poll()
                    fx.advance()
                    name = fx.specs[title].names[0]
                    self.assertEqual(dispatch(f"set 2 {title}-mon {name} 0"), "declined")
                    self.assertIsNone(dispatch(f"set 2 {key} {name} 0"))
                    op, seq, packed = fx.packet.unpack(self.peer.recv(16))
                    self.assertEqual((op, twin.profile.unpack_control(packed)), (6, (1, code, 0, 0, 0)))
                    self.peer.send(fx.packet.pack(0x80000006, seq, fx.confirmed))
                    fx.poll()
                    self.assertEqual(dispatch("load 1 1176-mon"), "declined")
                    self.assertEqual(dispatch("insert 2.2 1176-rec"), "declined")
                    with self.assertRaises(BlockingIOError):
                        self.peer.recv(16)

    @patch.object(twin, "classic_keys", new=twin.classic_catalog)
    def test_optional_profiles_offer_both_modes_and_address_every_control(self):
        titles = twin.profile.PHYSICAL_CLASSICS
        self.assertTrue(titles.isdisjoint(self.fx.specs))
        for title in sorted(titles):
            with self.subTest(title=title), patch.object(twin.InputFx, "installed", return_value=True) as installed:
                owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with owner, peer:
                    fx = twin.InputFx(owner)
                    fx.blocked = [None, None]
                    endpoint = oa_fx.Endpoint(None, fx)
                    offered = oa_fx.capabilities(fx)[title]
                    self.assertEqual(set(offered["modes"]), {"mon", "rec"})
                    spec = fx.specs[title]
                    self.assertEqual(list(offered["parameters"]), list(spec.names))
                    fx.request(f"input-fx 0 {title}-mon")
                    op, seq, packed = fx.packet.unpack(peer.recv(16, socket.MSG_DONTWAIT))
                    code = fx.codes[title + "-mon"]
                    self.assertEqual((op, packed), (4, code))
                    peer.send(fx.packet.pack(0x80000004, seq, 0))
                    fx.poll()
                    fx.advance()
                    # One projected edit per knob. The kernel suite separately
                    # checks the complete contents of the private setter banks.
                    editor = endpoint.snapshot(True)["inputs"][0]["editor"]
                    gen = editor["generation"]
                    for i, key in enumerate(spec.names):
                        self.assertTrue(spec.valid(i, spec.defaults[i]))
                        val = 0 if spec.valid(i, 0) and spec.defaults[i] else spec.steps[i]
                        self.assertTrue(spec.valid(i, val))
                        fx.request(f"input-control 0 {gen} set {i} {val}")
                        op, seq, packed = fx.packet.unpack(peer.recv(16, socket.MSG_DONTWAIT))
                        self.assertEqual((op, twin.profile.unpack_control(packed)), (6, (0, code, 0, i, val)))
                        peer.send(fx.packet.pack(0x80000006, seq, fx.confirmed + val))
                        fx.poll()
                        self.assertEqual(endpoint.snapshot(True)["inputs"][0]["editor"]["positions"][key], val)
                    installed.side_effect = lambda name: name != "input-" + title
                    self.assertFalse(fx.granted([fx.chains[0][0].setting()]))
                    fx.request(f"input-control 0 {gen} set 0 {spec.defaults[0]}")
                    with self.assertRaises(BlockingIOError):
                        peer.recv(16, socket.MSG_DONTWAIT)

    def test_full_neve_banks_and_extended_position_receipts(self):
        with patch.object(twin.InputFx, "installed", return_value=True):
            owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with owner, peer:
                fx = twin.InputFx(owner)
                fx.blocked = [None, None]
                endpoint = oa_fx.Endpoint(None, fx)
                for index, key in enumerate(("neve88legacy", "neve88")):
                    fx.request(f"input-fx {index} {key}-mon")
                    op, seq, _ = fx.packet.unpack(peer.recv(16, socket.MSG_DONTWAIT))
                    peer.send(fx.packet.pack(0x80000000 | op, seq, 0))
                    fx.poll()
                    fx.advance()
                    spec = fx.specs[key]
                    self.assertGreater(len(spec.names), 15)
                    for i, p in enumerate(spec.defaults):
                        self.assertTrue(spec.valid(i, p))
                    info = endpoint.snapshot(True)["inputs"][index]["editor"]
                    self.assertIn("gate", info["positions"])
                    self.assertIn("comp", info["positions"])
                    identity = info["generation"]
                    for knob in [spec.names.index("comp"), len(spec.names) - 1]:
                        value = 0 if spec.defaults[knob] else spec.steps[knob]
                        fx.request(f"input-control {index} {identity} set {knob} {value}")
                        op, seq, packed = fx.packet.unpack(peer.recv(16, socket.MSG_DONTWAIT))
                        self.assertEqual(op, 6)
                        self.assertEqual(twin.profile.unpack_control(packed),
                                         (index, fx.codes[key + "-mon"], 0, knob, value))
                        peer.send(fx.packet.pack(0x80000006, seq, fx.confirmed + value))
                        fx.poll()
                        new = endpoint.snapshot(True)["inputs"][index]["editor"]
                        self.assertEqual(new["positions"][spec.names[knob]], value)
                oa_fx.send(owner, endpoint.snapshot(True), "status")
                state = json.loads(peer.recv(oa_fx.MAX_STATUS, socket.MSG_DONTWAIT))
                self.assertEqual(len(state["inputs"]), 2)

    def test_second_compressor_targets_dense_ordinal_and_first_bypass_preserves_it(self):
        self.panel()
        self.fx.request("input-fx 0 1176-mon")
        self.confirm(4, 14)
        old = self.fx.slot(0, True)["editor"]["generation"]
        packed = twin.profile.pack_input(0, [14, 14])
        writer = self.request("load 1.2 1176-mon")
        self.confirm(8, packed)
        self.confirm(5, 14)
        self.confirm(4, packed)
        slots = json.loads(writer.recv(8192))["inputs"][0]["slots"]
        self.assertEqual(len(slots), 2)
        self.assertEqual(len({old, *(s["editor"]["generation"] for s in slots)}), 3)
        self.fx.request(f"input-control 0 {old} set 0 64")
        self.assertIsNone(self.fx.pending)
        write = self.request("set 1.2 1176-mon output 16384")
        self.confirm(6, (1 << 27) | (14 << 20) | (1 << 16) | 16384)
        slots = json.loads(write.recv(8192))["inputs"][0]["slots"]
        self.assertEqual([s["editor"]["positions"]["output"] for s in slots], [20480, 16384])
        self.fx.request("input-fx 0 0 bypass")
        self.confirm(8, 14)
        self.confirm(5, packed)
        self.confirm(4, 14)
        self.confirm(6, (14 << 20) | (1 << 16) | 16384)
        self.fx.watch_meter()
        self.confirm(7, 14 << 20, self.fx.confirmed + 448)
        slots = self.fx.slot(0, True)["slots"]
        self.assertTrue(slots[0]["bypassed"])
        self.assertIsNone(slots[0]["editor"]["needle"])
        self.assertEqual(slots[1]["editor"]["needle"], 448)

    def test_bypassed_slot_shares_live_rec_route_without_a_strip_alert(self):
        self.panel()
        self.fx.request("input-fx 0 1176-rec")
        self.confirm(4, 13)
        packed = twin.profile.pack_input(0, [13, 13])
        self.fx.request("input-fx 0 1 1176-rec")
        self.confirm(8, packed)
        self.confirm(5, 13)
        self.confirm(4, packed)
        self.fx.request("input-fx 0 0 bypass")
        self.confirm(8, 13)
        self.confirm(5, packed)
        self.confirm(4, 13)
        for route, direct in (("off", "silent"), ("input1", "FX"), ("changing", "changing")):
            self.panel(direct_monitor=route)
            state = self.endpoint.snapshot(True)
            strip = state["inputs"][0]
            self.assertEqual([s["bypassed"] for s in strip["slots"]], [True, False])
            self.assertNotIn("alert", strip)
            self.assertEqual(strip["signal"], f"Direct {direct} · REC prints FX")
            with patch("builtins.print") as out:
                oa_fx.display(Mock(json=False, operation="status"), dict(result="status", **state))
            out.assert_any_call(f"Input 1  Direct {direct} · REC prints FX")

    def test_refused_resume_keeps_settings_and_capacity_across_local_mode_change(self):
        self.compressor()
        self.fx.request("input-fx 0 bypass")
        self.confirm(5, 14)
        self.fx.request("input-fx 0 resume")
        self.confirm(4, 14, 3)
        self.fx.declined[0] = (0, None)
        self.assertEqual(self.fx.request("input-fx 0 mode-rec"), "updated")
        strip = self.fx.slot(0, True)
        self.assertTrue(strip["bypassed"])
        self.assertEqual(strip["alert"], "DSP capacity exceeded")
        self.assertEqual(strip["signal"], "Direct silent · Record dry")
        self.assertEqual(strip["editor"]["positions"][:2], [17408, 16384])
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)
        self.fx.request("input-fx 0 resume")
        self.confirm(4, 13)
        self.confirm(6, 13 << 20 | 1 << 16 | 16384)
        self.confirm(6, 13 << 20 | 17408)
        strip = self.fx.slot(0, True)
        self.assertNotIn("alert", strip)
        self.assertFalse(strip["bypassed"])
        self.assertEqual(strip["editor"]["positions"][:2], [17408, 16384])

    def test_capacity_notice_tracks_direct_and_record_routes_until_confirmed_change(self):
        self.panel()
        self.fx.request("input-fx 0 1176-rec")
        self.confirm(4, 13)
        self.fx.request("input-fx 0 0 neve88-rec")
        self.confirm(8, 19, 3)
        self.fx.declined[0] = (0, None)
        self.panel(direct_monitor="input1")
        current = self.fx.slot(0, True)
        self.assertEqual(current["active"], "1176-rec")
        self.assertEqual(current["signal"], "Prior FX · Direct FX · REC prints FX")
        self.panel()
        self.fx.request("input-fx 0 0 bypass")
        self.confirm(5, 13)
        self.panel(direct_monitor="input1")
        dry = self.fx.slot(0, True)
        self.assertEqual(dry["alert"], "Plug-in deactivated")
        self.assertEqual(dry["signal"], "Direct dry · Record dry")
        self.panel()
        self.fx.request("input-fx 0 0 resume")
        self.confirm(4, 13)
        self.assertNotIn("alert", self.fx.slot(0, True))
        self.assertIsNone(self.fx.pending)

    def test_chain_budget_and_preflight_refusal_preserve_working_effect(self):
        self.panel()
        self.fx.request("input-fx 0 neve88-mon")
        self.confirm(4, 20)
        writer = self.request("load 1.2 1176-mon")
        self.confirm(8, twin.profile.pack_input(0, (20, 14)), 3)
        declined = json.loads(writer.recv(8192))
        self.assertEqual(declined["result"], "declined")
        self.assertEqual(declined["inputs"][0]["reason"], "Insufficient DSP capacity")
        self.fx.declined[0] = (0, None)
        strip = self.fx.slot(0, True)
        self.assertEqual(strip["alert"], "DSP capacity exceeded")
        self.assertEqual(strip["signal"], "Prior FX · Direct silent · Record dry")
        self.assertIsNone(strip["editor"]["reason"])
        single = self.request("replace 1.1 neve88-mon 1176-mon")
        self.confirm(8, 14, 3)
        self.assertEqual(json.loads(single.recv(8192))["result"], "declined")
        self.fx.declined[0] = (0, None)
        invalid = self.request("load 1.2 neve88-mon")
        self.assertEqual(json.loads(invalid.recv(8192))["result"], "declined")
        self.assertEqual(self.fx.settings(0)[0].key, "neve88-mon")
        self.assertFalse(self.fx.settings(0)[0].bypassed)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_interrupted_preflight_and_declined_release_never_start_new_chain(self):
        self.panel()
        self.fx.request("input-fx 0 1176-mon")
        self.confirm(4, 14)
        for inter in (False, True):
            with self.subTest(inter=inter):
                self.fx.declined[0] = (0, None)
                writer = self.request("load 1.2 1176-mon")
                if inter:
                    self.panel(preamp_0_micline="mic")
                self.confirm(8, twin.profile.pack_input(0, (14, 14)))
                if not inter:
                    self.confirm(5, 14, 1)
                result = json.loads(writer.recv(8192))
                self.assertEqual(result["result"], "declined")
                self.assertFalse(result["inputs"][0]["bypassed"])
                self.assertEqual(len(result["inputs"][0]["slots"]), 1)
                with self.assertRaises(BlockingIOError):
                    self.peer.recv(16)

    def test_recall_from_disk_requires_explicit_rec_and_rejects_malformed_optional_state(self):
        self.panel()
        self.fx.request("input-fx 0 1176-rec")
        self.confirm(4, 13)
        self.fx.request("input-control 0 1 set 0 32768")
        self.confirm(6, 13 << 20 | 32768)
        self.assertEqual(self.fx.request("input-fx 0 save"), "updated")
        new, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with new, peer:
            restored = twin.InputFx(new)
            restored.blocked = [None, None]
            view = restored.slot(0, True)
            self.assertEqual((view["active"], view["mode"], view["saved"]), (None, "mon", "rec"))
            with self.assertRaises(BlockingIOError):
                peer.recv(16, socket.MSG_DONTWAIT)
            restored.request("input-fx 0 recall")
            self.assertEqual(restored.packet.unpack(peer.recv(16, socket.MSG_DONTWAIT)), (4, 1, 14))
        path = twin.oa_strip.preset_path(0)
        data = json.loads(path.read_text())
        data["slots"][0]["parameters"]["output"] = 123
        path.write_text(json.dumps(data))
        self.assertFalse(twin.oa_strip.read(0, self.fx.specs, 4))
        path.write_text("not a preset")
        self.assertFalse(twin.oa_strip.read(0, self.fx.specs, 4))

    def test_replacing_saved_chain_in_same_mode_invalidates_cli_and_window_recall(self):
        self.panel()
        compressor = twin.oa_strip.Setting("1176-rec", self.fx.specs["1176"].defaults)
        bypassed = twin.oa_strip.Setting("1176-rec", (8192, 20480, 16384, 21823, 0), True)
        eq = twin.oa_strip.Setting("neve88legacy-rec", self.fx.specs["neve88legacy"].defaults)
        last = twin.oa_strip.Setting("1176-rec", (16384, 16384, 16384, 21823, 0))
        saved = (compressor, bypassed, eq, last)
        twin.oa_strip.save(0, saved, self.fx.specs)
        self.fx.saved[0] = twin.oa_strip.read(0, self.fx.specs, self.fx.limit)
        self.fx.request("input-fx 0 recall-rec")
        self.confirm(4, twin.profile.pack_input(0, (13, 17, 13)))
        self.confirm(6, twin.profile.pack_control(0, 13, 2, 1, 16384))
        self.assertEqual(self.fx.settings(0), saved)
        # Moving the bypassed insert leaves the three live instances alone.
        self.assertEqual(self.fx.request("input-fx 0 1 move-3"), "updated")
        window = console.Window(Mock())
        window.show("ready", input_fx=[self.fx.slot(0, True)])
        click = f"desktop-{window.revision} input-fx 0 recall".encode()
        client = self.connect()
        revision = json.loads(client.recv(oa_fx.MAX_STATUS))["revision"]
        self.assertEqual(self.fx.request("input-fx 0 save"), "updated")
        self.assertEqual(twin.oa_strip.read(0, self.fx.specs, 4), (compressor, eq, last, bypassed))
        window.show("ready", input_fx=[self.fx.slot(0, True)])
        self.assertIsNone(window.parse(click))
        client.send(f"{revision} recall 1 strip".encode())
        self.endpoint.poll(True)
        reply = json.loads(client.recv(oa_fx.MAX_STATUS))
        self.assertEqual(reply["result"], "stale")
        self.assertEqual(reply["inputs"][0]["saved"], "rec")
        # Saving identical contents leaves the pending recall target intact.
        same = json.loads(self.request("save 1 strip").recv(oa_fx.MAX_STATUS))
        self.assertEqual(same["result"], "updated")
        self.assertEqual(same["revision"], reply["revision"])
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_releasing_a_stale_chain_retains_other_slots_dry(self):
        for changed in (dict(preamp_0_micline="mic"), dict(preamp_0_link=True), dict(preamp_0_hiz=True)):
            for pos in (0, 1):
                for command in ("off", "bypass"):
                    with self.subTest(changed=changed, pos=pos, command=command):
                        self.panel()
                        self.fx.request("input-fx 0 1176-rec")
                        self.confirm(4, 13)
                        packed = twin.profile.pack_input(0, [13, 17])
                        self.fx.request("input-fx 0 1 neve88legacy-rec")
                        self.confirm(8, packed)
                        self.confirm(5, 13)
                        self.confirm(4, packed)
                        # The fallback below is never appropriate for a
                        # monitored input. A partial removal would resume
                        # the changed source with every effect bypassed.
                        self.fx.monitor = (self.directory / "unused", os.getpid())
                        self.panel(direct_monitor="input1", **changed)
                        self.assertIn("Input changed", self.fx.slot(0, True)["reason"])
                        with patch.object(twin, "MonitorHold") as hold:
                            self.fx.request(f"input-fx 0 {pos} {command}")
                            hold.assert_not_called()
                        self.assertIsNone(self.fx.pending)
                        self.assertEqual(len(self.fx.live(self.fx.settings(0))), 2)
                        self.panel(**changed)
                        self.fx.request(f"input-fx 0 {pos} {command}")
                        self.confirm(5, packed)
                        retained = self.fx.settings(0)
                        self.assertEqual(len(retained), 1 if command == "off" else 2)
                        self.assertTrue(all(s.bypassed for s in retained))
                        with self.assertRaises(BlockingIOError):
                            self.peer.recv(16)
                        for _ in retained:
                            self.assertEqual(self.fx.request("input-fx 0 off"), "updated")

    def test_partial_restore_is_visible_until_explicit_completion(self):
        self.compressor()
        self.assertEqual(self.fx.request("input-fx 0 save"), "updated")
        writer = self.request("load 1.2 1176-mon")
        packed = twin.profile.pack_input(0, [14, 14])
        self.confirm(8, packed)
        self.confirm(5, 14)
        self.confirm(4, packed)
        self.confirm(6, 14 << 20 | 1 << 16 | 16384)
        self.confirm(6, 14 << 20 | 17408, 1)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "partial")
        self.fx.declined[0] = (0, None)
        self.assertTrue(self.fx.slot(0, True)["incomplete"])
        self.assertEqual(json.loads(self.request("save 1 strip").recv(8192))["result"], "declined")
        self.assertEqual(len(self.fx.saved[0]), 1)
        unrelated = self.request("set 1.1 1176-mon attack 1024")
        self.confirm(6, 14 << 20 | 2 << 16 | 1024)
        after = json.loads(unrelated.recv(8192))
        self.assertTrue(after["inputs"][0]["incomplete"])
        self.assertEqual(after["inputs"][0]["alert"], "Settings incomplete")
        self.assertEqual(after["inputs"][0]["signal"], "Direct silent · Record dry")
        with patch("builtins.print") as out:
            oa_fx.display(Mock(json=False, operation="status"), after)
        out.assert_any_call("Input 1  Settings incomplete · Direct silent · Record dry")
        out.assert_any_call("Use fx restore 1 to finish.")
        self.assertEqual(json.loads(self.request("save 1 strip").recv(8192))["result"], "declined")
        resume = self.request("restore 1 strip")
        self.confirm(6, 14 << 20 | 17408)
        reply = json.loads(resume.recv(8192))
        self.assertEqual(reply["result"], "confirmed")
        self.assertNotIn("incomplete", reply["inputs"][0])
        self.assertNotIn("alert", reply["inputs"][0])
        self.assertEqual(reply["inputs"][0]["editor"]["positions"]["input"], 17408)
        self.assertEqual(reply["inputs"][0]["editor"]["positions"]["attack"], 1024)
        self.assertIsNone(self.fx.pending)

    def partial_compressor(self):
        self.compressor()
        self.assertEqual(self.fx.request("input-fx 0 save"), "updated")
        self.fx.request("input-fx 0 bypass")
        self.confirm(5, 14)
        self.fx.request("input-fx 0 resume")
        self.confirm(4, 14)
        self.confirm(6, 14 << 20 | 1 << 16 | 16384)
        self.confirm(6, 14 << 20 | 17408, 1)
        self.fx.declined[0] = (0, None)
        self.assertIsNotNone(self.fx.incomplete[0])

    def test_repeat_recall_finishes_missing_edit_only(self):
        self.partial_compressor()
        writer = self.request("recall 1 strip")
        self.confirm(6, 14 << 20 | 17408)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "confirmed")
        self.assertIsNone(self.fx.incomplete[0])

    def test_keep_actual_value_during_partial_recall(self):
        self.partial_compressor()
        level = self.fx.settings(0)[0].positions[0]
        self.assertNotEqual(level, 17408)
        for expected in ("updated", "unchanged"):
            reply = json.loads(self.request(f"set 1 1176-mon input {level}").recv(8192))
            self.assertEqual(reply["result"], expected)
            self.assertNotIn("incomplete", reply["inputs"][0])
            self.assertNotIn("alert", reply["inputs"][0])
            self.assertIsNone(self.fx.pending)

    def test_restore_survives_meter_read(self):
        self.partial_compressor()
        generation = self.fx.chains[0][0].editor["generation"]
        self.fx.request(f"input-control 0 {generation} meter")
        self.fx.request("input-fx 0 restore")
        self.assertIsNotNone(self.fx.queued)
        self.confirm(7, 14 << 20, self.fx.confirmed)
        self.confirm(6, 14 << 20 | 17408)
        self.assertIsNone(self.fx.incomplete[0])

    def test_interrupted_settings_follow_a_bypass_and_resume(self):
        self.compressor()
        self.fx.request("input-fx 0 mode-rec")
        self.confirm(5, 14)
        self.confirm(4, 13)
        self.confirm(6, 13 << 20 | 1 << 16 | 16384, 1)
        self.fx.declined[0] = (0, None)
        self.panel(preamp_0_micline="mic")
        self.fx.request("input-fx 0 bypass")
        self.confirm(5, 13)
        self.assertEqual(self.fx.settings(0)[0].positions[:2], (17408, 16384))
        self.panel()
        self.fx.request("input-fx 0 resume")
        self.confirm(4, 13)
        self.confirm(6, 13 << 20 | 1 << 16 | 16384)
        self.confirm(6, 13 << 20 | 17408)
        self.assertIsNone(self.fx.incomplete[0])

    def test_mode_confirmed_only_after_last_position_and_new_generation(self):
        self.compressor()
        writer = self.request("mode 1 1176-mon rec")
        writer.setblocking(False)
        for op, value in [(5, 14), (4, 13), (6, 13 << 20 | 1 << 16 | 16384)]:
            self.confirm(op, value)
            self.assertEqual(self.fx.slot(0, True)["state"], "pending")
            with self.assertRaises(BlockingIOError):
                writer.recv(8192)
            self.fx.request("input-control 0 1 set 1 32768")
            self.fx.request("input-fx 1 1176-mon")
            self.assertIsNone(self.fx.queued)
        self.confirm(6, 13 << 20 | 17408)
        reply = json.loads(writer.recv(8192))
        slot = reply["inputs"][0]
        self.assertEqual((reply["result"], slot["active"], slot["mode"]), ("confirmed", "1176-rec", "rec"))
        self.assertEqual(slot["editor"]["generation"], 5)
        self.assertEqual(slot["editor"]["positions"]["output"], 16384)
        self.fx.request("input-control 0 1 set 1 32768")
        self.assertIsNone(self.fx.pending)

    def test_release_refusal_leaves_live_instance_and_stops(self):
        self.compressor()
        writer = self.request("replace 1 1176-mon neve88-mon")
        self.confirm(8, 20)
        self.confirm(5, 14, 1)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "declined")
        slot = reply["inputs"][0]
        self.assertFalse(slot["bypassed"])
        self.assertEqual(slot["active"], "1176-mon")
        self.assertEqual(slot["editor"]["generation"], 1)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_failed_placement_retains_bypassed_settings_without_meter(self):
        self.compressor()
        writer = self.request("replace 1 1176-mon neve88-mon")
        self.confirm(8, 20)
        self.confirm(5, 14)
        self.confirm(4, 20, 3)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "partial")
        slot = reply["inputs"][0]
        self.assertEqual((slot["bypassed"], slot["active"]), (True, "1176-mon"))
        self.assertEqual(slot["alert"], "DSP capacity exceeded")
        self.assertEqual(slot["signal"], "Direct silent · Record dry")
        self.assertEqual(slot["editor"]["positions"]["input"], 17408)
        self.fx.declined[0] = (0, None)
        self.fx.request("input-control 0 1 meter")
        self.fx.request("input-control 0 1 set 0 32768")
        self.assertEqual(self.fx.slot(0, True)["editor"]["sample"], 0)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_first_restore_refusal_reports_actual_live_values_and_no_boost(self):
        self.compressor()
        writer = self.request("mode 1 1176-mon rec")
        self.confirm(5, 14)
        self.confirm(4, 13)
        self.confirm(6, 13 << 20 | 1 << 16 | 16384, 1)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "partial")
        slot = reply["inputs"][0]
        self.assertEqual(slot["active"], "1176-rec")
        self.assertFalse(slot["bypassed"])
        self.assertEqual(slot["editor"]["positions"]["input"], 16384)
        self.assertEqual(slot["editor"]["positions"]["output"], 20480)
        self.fx.declined[0] = (0, None)
        self.panel(direct_monitor="input1")
        strip = self.fx.slot(0, True)
        self.assertEqual(strip["alert"], "Settings incomplete")
        self.assertEqual(strip["signal"], "Direct FX · REC prints FX")
        # A later capacity check must report its refusal without losing
        # the unfinished first restore or changing the live chain.
        self.panel(direct_monitor="off")
        writer = self.request("load 1.2 1176-rec")
        self.confirm(8, twin.profile.pack_input(0, [13, 13]), 3)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "declined")
        self.fx.declined[0] = (0, None)
        strip = self.fx.slot(0, True)
        self.assertTrue(strip["incomplete"])
        self.assertEqual(strip["alert"], "DSP capacity exceeded")
        self.assertEqual(strip["signal"], "Prior FX · Direct silent · REC prints FX")
        self.assertEqual(len(strip["slots"]), 1)
        # A restore edits the already-live settings. A refused parameter
        # here is not a second capacity failure.
        writer = self.request("restore 1 strip")
        self.confirm(6, 13 << 20 | 1 << 16 | 16384, 1)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "partial")
        strip = reply["inputs"][0]
        self.assertTrue(strip["incomplete"])
        self.assertEqual(strip["alert"], "Settings incomplete")
        self.assertEqual(strip["signal"], "Direct silent · REC prints FX")
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_busy_panel_holds_restore_until_fresh_idle_readback(self):
        self.compressor()
        writer = self.request("mode 1 1176-mon rec")
        self.confirm(5, 14)
        self.confirm(4, 13, advance=False)
        for published in (0, 1):
            self.panel(f"controls attempted 1 published {published} verified 0 busy 1 invalid 0",
                       generation=75 + published)
            self.assertEqual(self.fx.slot(0, True)["state"], "pending")
            with self.assertRaises(BlockingIOError):
                self.peer.recv(16)
        idle = "controls attempted 1 published 1 verified 1 busy 0 invalid 0"
        self.panel(idle, generation=77)
        self.panel(idle, generation=77)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)
        self.panel(idle, generation=78)
        self.confirm(6, 13 << 20 | 1 << 16 | 16384)
        self.confirm(6, 13 << 20 | 17408)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "confirmed")
        self.assertEqual(reply["inputs"][0]["editor"]["positions"]["output"], 16384)

    def test_load_replace_and_mode_wait_for_busy_panel(self):
        self.panel()
        for action, op, value, following in (("load 1 1176-mon", 4, 14, None),
                                             ("replace 1 1176-mon neve88-mon", 5, 14, 20),
                                             ("mode 1 neve88-mon rec", 5, 20, 19)):
            with self.subTest(action=action):
                writer = self.request(action)
                if action.startswith("replace"):
                    self.confirm(8, following)
                self.confirm(op, value, advance=False)
                self.panel("controls attempted 1 published 0 verified 0 busy 1 invalid 0", generation=20)
                self.panel(generation=21)
                self.assertEqual(self.fx.slot(0, True)["state"], "pending")
                with self.assertRaises(BlockingIOError):
                    self.peer.recv(16)
                self.panel(generation=22)
                if following:
                    self.confirm(4, following)
                self.endpoint.poll(True)
                self.assertEqual(json.loads(writer.recv(8192))["result"], "confirmed")

    def test_busy_mode_without_live_controls(self):
        self.fx.editable = False
        self.panel()
        self.fx.request("input-fx 0 1176-mon")
        self.confirm(4, 14)
        writer = self.request("mode 1 1176-mon rec")
        self.confirm(5, 14, advance=False)
        self.panel("controls attempted 1 published 1 verified 0 busy 1 invalid 0", generation=3)
        idle = "controls attempted 1 published 1 verified 1 busy 0 invalid 0"
        self.panel(idle, generation=4)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)
        self.panel(idle, generation=5)
        self.confirm(4, 13)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "confirmed")

    def test_busy_panel_does_not_hide_changes_or_unhealthy_counters(self):
        self.compressor()
        busy = "controls attempted 1 published 1 verified 0 busy 1 invalid 0"
        for controls, changes in (
                (busy, dict(preamp_0_micline="mic")), (busy, dict(preamp_0_link=True)),
                (busy, dict(preamp_0_hiz=True)), (busy, dict(direct_monitor="input1")),
                (busy, dict(direct_monitor="changing")), (busy.replace("invalid 0", "invalid 1"), {}),
                (busy.replace("published 1", "published 2"), {}), (busy + "\n" + busy, {})):
            with self.subTest(controls=controls, changes=changes):
                self.fx.rebind = twin.Rebind(999, 0, self.fx.settings(0), "restore", changed=True)
                self.fx.receipt = (0, "")
                self.panel(controls, generation=70, **changes)
                self.panel(generation=71)
                self.assertEqual(self.fx.receipt, (999, "partial"))
                with self.assertRaises(BlockingIOError):
                    self.peer.recv(16)

    def test_busy_deadline_does_not_slide_or_dispatch_on_late_idle(self):
        self.compressor()
        writer = self.request("mode 1 1176-mon rec")
        self.confirm(5, 14, advance=False)
        busy = "controls attempted 1 published 1 verified 0 busy 1 invalid 0"
        with patch.object(twin.time, "clock_gettime", side_effect=[10., 12., 13.]):
            self.panel(busy, generation=70)
            self.panel(busy, generation=71)
            self.panel("controls attempted 1 published 1 verified 1 busy 0 invalid 0", generation=72)
        self.endpoint.poll(True)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "partial")
        self.assertTrue(self.fx.slot(0, True)["bypassed"])
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_interrupted_change_never_advances_even_if_route_recovers(self):
        self.compressor()
        writer = self.request("mode 1 1176-mon rec")
        self.panel(direct_monitor="input1")
        self.panel()
        self.confirm(5, 14)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "partial")
        self.assertTrue(self.fx.slot(0, True)["bypassed"])
        self.fx.declined[0] = (0, None)
        for changes in (dict(preamp_0_micline="mic"), dict(preamp_1_link=True), dict(preamp_0_hiz=True)):
            self.panel(**changes)
            self.fx.request("input-fx 0 resume")
            self.assertIsNone(self.fx.pending)
        self.fx.request("input-fx 0 off")
        self.assertIsNone(self.fx.slot(0, True)["active"])
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_stop_after_release_prevents_reload(self):
        self.compressor()
        self.fx.request("input-fx 0 mode-rec")
        self.confirm(5, 14, advance=False)
        audio = Mock(rate=48000, daw_status=dict(active=True, input_fx=[]), advance_input=self.fx.advance)
        audio.controls.return_value = nullcontext(self.endpoint)
        window = Mock(quitting=False)
        window.read.return_value = "stop"
        with patch.object(console, "ready"):
            console.interact(window, Mock(), audio)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_lost_release_receipt_stops_replacement(self):
        self.compressor()
        writer = self.request("replace 1 1176-mon neve88-mon")
        self.confirm(8, 20)
        self.assertEqual(self.fx.packet.unpack(self.peer.recv(16)), (5, 5, 14))
        self.peer.send(self.fx.packet.pack(0x80000005, 4, 0))
        self.panel()
        self.endpoint.poll(True)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "unknown")
        self.assertTrue(reply["inputs"][0]["unknown"])
        self.assertEqual(self.peer.recv(16), b"")

    def test_revoked_grant_after_release_prevents_reload(self):
        self.compressor()
        writer = self.request("mode 1 1176-mon rec")
        with patch.object(self.fx, "installed", return_value=False):
            self.confirm(5, 14)
        self.panel()
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "partial")
        self.assertTrue(reply["inputs"][0]["bypassed"])
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_buffered_stop_after_meter_preempts_reload_and_endpoint(self):
        self.compressor()
        self.fx.request("input-fx 0 mode-rec")
        self.confirm(5, 14, advance=False)
        endpoint = Mock()
        audio = Mock(rate=48000, daw_status=dict(active=True, input_fx=[]), advance_input=self.fx.advance)
        audio.controls.return_value = nullcontext(endpoint)
        window = console.Window(Mock())
        window.show("starting")
        window.show("ready")
        window.buffer = b"desktop-2 input-control 0 1 meter\ndesktop-1 stop\n"
        with patch.object(console, "ready"):
            console.interact(window, Mock(), audio)
        endpoint.poll.assert_not_called()
        audio.input_action.assert_not_called()
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)
        window.show("closed")
        window.show("starting")
        window.show("ready")
        window.buffer = b"desktop-2 stop\ndesktop-6 stop\nother-5 stop\ndesktop-5 stop"
        self.assertFalse(window.buffered_stop())
        window.buffer += b"\n"
        self.assertTrue(window.buffered_stop())

    def test_delayed_gui_knob_cannot_replace_a_cli_edit(self):
        self.compressor()
        window = console.Window(Mock())
        window.show("starting")

        def display(volume):
            window.show("ready", volume=volume, input_fx=[self.fx.slot(i, True) for i in range(2)])

        display(50)
        gesture = f"desktop-{window.revision} input-control 0 1 set 1 16448".encode()
        # Meter traffic and OS volume changes do not invalidate a drag.
        self.fx.request("input-control 0 1 meter")
        self.confirm(7, 14 << 20, self.fx.confirmed + 10)
        display(60)
        self.assertEqual(window.parse(gesture), "input-control 0 1 set 1 16448")
        writer = self.request("set 1 1176-mon output 20480")
        display(60)
        self.assertIsNone(window.parse(gesture))
        self.confirm(6, 14 << 20 | 1 << 16 | 20480)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "confirmed")
        display(60)
        self.assertIsNone(window.parse(gesture))
        self.assertEqual(self.fx.slot(0, True)["editor"]["positions"][1], 20480)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_cli_receipt_between_gui_read_and_dispatch_wins(self):
        self.compressor()
        writer = self.request("set 1 1176-mon output 20480")
        audio = Mock(rate=48000, advance_input=self.fx.advance)
        audio.controls.return_value = nullcontext(self.endpoint)
        audio.daw_status = dict(active=True, input_fx=[self.fx.slot(0, True)])

        def finish():
            if self.fx.pending:
                self.confirm(6, 14 << 20 | 1 << 16 | 20480)
                audio.daw_status = dict(active=True, input_fx=[self.fx.slot(0, True)])

        audio.check.side_effect = finish
        window = console.Window(Mock())
        window.show("ready", **audio.daw_status)
        window.read = Mock(side_effect=["input-control 0 1 set 1 16448", "stop"])
        with patch.object(console, "ready"):
            console.interact(window, Mock(), audio)
        self.assertEqual(json.loads(writer.recv(8192))["result"], "confirmed")
        audio.input_action.assert_not_called()

    def test_relay_reservation_survives_queue_and_expires_the_old_offer(self):
        guard = self.runtime / "line-controls"
        state = self.runtime / "mixer_state"
        guard.touch()
        state.write_text("controls attempted 0 published 0 verified 0 busy 0 invalid 0")
        self.fx.relay_paths = guard, state
        self.panel()
        command = "input-fx 0 1176-mon"
        with twin.reserve_source(guard):
            self.assertEqual(self.fx.request(command), "busy")
            state.write_text("controls attempted 1 published 1 verified 1 busy 0 invalid 0")
        self.assertEqual(self.fx.request(command), "declined")
        self.assertEqual(self.fx.sequence, 0)
        self.panel(state.read_text())
        self.fx.request(command)
        self.assertIsNone(twin.reserve_source(guard))
        self.confirm(4, 14)
        self.panel(state.read_text())
        with twin.reserve_source(guard):
            self.assertEqual(self.fx.request("input-control 0 1 set 1 17408"), "busy")
        self.fx.request("input-control 0 1 set 1 17408")
        self.assertIsNone(twin.reserve_source(guard))
        self.confirm(6, 14 << 20 | 1 << 16 | 17408)
        self.panel(state.read_text())
        self.assertIsNone(self.fx.relay_guard)

    def test_verified_input_relay_keeps_fx_parameters_and_expires_old_gestures(self):
        self.panel(preamp_0_micline=True)
        self.fx.request("input-fx 0 1176-rec")
        self.confirm(4, 13)
        self.fx.request("input-control 0 1 set 1 17408")
        self.confirm(6, 13 << 20 | 1 << 16 | 17408)
        old = self.fx.settings(0)
        text = ("readback generation 40\ndirect monitor off\n"
                "controls attempted 1 published 1 verified 1 busy 0 invalid 0\n"
                "relay_mode parked_pair\ninput_fx_live_edit 1\n"
                "switches 1 pad 0 lowcut 0 phase 0 link 0\ninput 1 line 0 phantom 0 gain 22 hiz1 0\n"
                "switches 2 pad 0 lowcut 0 phase 0 link 0\ninput 2 line 1 phantom 0 gain 22 hiz1 0\n"
                "input_fx 1 rec\ninput_fx 2 none\ninput_fx_source 1 mic\ninput_fx_source 2 none\n")
        for rejected in (text.replace("1 mic", "1 line"), text.replace("1 mic", "1 unknown"),
                         text.replace("1 rec", "1 mon"), text.replace("busy 0", "busy 1"),
                         text.replace("invalid 0", "invalid 1"), text.replace("1 mic", "1 none")):
            self.panel(rejected, preamp_0_micline=False)
            self.assertIs(self.fx.loaded_source[0], True)
        self.panel(text, preamp_0_micline=False)
        self.assertIs(self.fx.loaded_source[0], False)
        self.assertEqual(self.fx.settings(0), old)
        self.assertEqual(self.fx.sequence, 2)
        self.assertIsNone(self.fx.slot(0, True)["editor"]["reason"])
        self.fx.request("input-control 0 1 set 1 16384")
        self.assertIsNone(self.fx.pending)
        generation = self.fx.slot(0, True)["editor"]["generation"]
        self.fx.request(f"input-control 0 {generation} set 1 16384")
        self.confirm(6, 13 << 20 | 1 << 16 | 16384)

    def test_bypassed_mode_follows_console_after_physical_source_change(self):
        self.panel()
        self.compressor()
        self.fx.request("input-fx 0 bypass")
        self.confirm(5, 14)
        self.panel(preamp_0_micline="mic")
        for action in ("mode 1 1176-mon rec", "resume 1 1176-mon"):
            answer = json.loads(self.request(action).recv(8192))
            self.assertEqual(answer["result"], "declined")
            self.assertEqual(answer["inputs"][0]["placement_reason"], "Input source changed")
        cleared = json.loads(self.request("clear 1 1176-mon").recv(8192))
        self.assertEqual(cleared["result"], "updated")
        self.assertIsNone(self.fx.pending)

    def test_replacing_retained_rec_title_is_local_and_changes_editor_identity(self):
        self.compressor()
        self.fx.request("input-fx 0 bypass")
        self.confirm(5, 14)
        self.fx.request("input-fx 0 mode-rec")
        previous = "1176-rec"
        generations = [1]
        for title in ("neve88-rec", "neve88legacy-rec", "neve88-rec"):
            reply = json.loads(self.request(f"replace 1 {previous} {title}").recv(8192))
            self.assertEqual(reply["result"], "updated")
            slot = self.fx.slot(0, True)
            self.assertTrue(slot["bypassed"])
            self.assertEqual((slot["active"], slot["mode"]), (title, "rec"))
            self.assertEqual(slot["editor"]["positions"], [16384] * 4 + [0])
            self.assertEqual(slot["editor"]["reason"], "Bypassed")
            generations.append(slot["editor"]["generation"])
            previous = title
        self.assertEqual(self.fx.sequence, 4)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)
        self.fx.request("input-fx 0 resume")
        self.confirm(4, 19)
        self.assertEqual(self.fx.sequence, 5)
        generations.append(self.fx.slot(0, True)["editor"]["generation"])
        self.assertEqual(generations, sorted(set(generations)))
        for stale in generations[:-1]:
            self.fx.request(f"input-control 0 {stale} set 0 32768")
        self.assertIsNone(self.fx.pending)

    def test_active_topology_change_blocks_setting_but_allows_queued_rec_removal(self):
        self.panel()
        self.fx.request("input-fx 0 1176-rec")
        self.confirm(4, 13)
        for changes, reason in ((dict(preamp_1_link=True), "Unlink inputs first"),
                                (dict(preamp_0_micline="mic"), "Input source changed"),
                                (dict(preamp_0_hiz=True), "Hi-Z active")):
            self.panel(**changes)
            slot = self.fx.slot(0, True)
            self.assertIsNone(slot["reason"])
            self.assertEqual(slot["placement_reason"], reason)
            self.assertEqual(slot["editor"]["reason"], reason)
            self.fx.request("input-control 0 1 set 0 32768")
            self.fx.request("input-fx 0 mode-mon")
            self.assertIsNone(self.fx.pending)
            reply = json.loads(self.request("set 1 1176-rec output 0").recv(8192))
            self.assertEqual(reply["result"], "declined")
        self.fx.request("input-control 0 1 meter")
        self.assertEqual(self.fx.packet.unpack(self.peer.recv(16)), (7, 2, 13 << 20))
        self.fx.request("input-fx 0 off")
        self.peer.send(self.fx.packet.pack(0x80000007, 2, self.fx.confirmed))
        self.panel(preamp_0_hiz=True, preamp_1_micline="mic")
        self.confirm(5, 13)
        self.assertIsNone(self.fx.slot(0, True)["active"])

    def test_closed_client_cannot_initiate_load(self):
        client = self.connect()
        revision = json.loads(client.recv(8192))["revision"]
        client.send(f"{revision} load 1 1176-rec".encode())
        client.close()
        self.endpoint.poll(True)
        self.assertEqual(self.fx.sequence, 0)
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)

    def test_source_change_during_factory_load_reports_partial(self):
        self.panel()
        self.fx.request("input-fx 0 1176-mon")
        self.confirm(4, 14)
        writer = self.request("mode 1 1176-mon rec")
        self.confirm(5, 14)
        self.panel(preamp_0_micline="mic")
        self.confirm(4, 13)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "partial")
        slot = reply["inputs"][0]
        self.assertEqual(slot["active"], "1176-rec")
        self.assertEqual(slot["editor"]["reason"], "Input source changed")
        self.assertIsNone(self.fx.pending)

    def test_source_change_with_initial_rec_receipt_reports_partial(self):
        self.panel()
        writer = self.request("load 1 1176-rec")
        self.assertEqual(self.fx.packet.unpack(self.peer.recv(16)), (4, 1, 13))
        self.peer.send(self.fx.packet.pack(0x80000004, 1, 0))
        self.panel(preamp_0_micline="mic")
        self.endpoint.poll(True)
        reply = json.loads(writer.recv(8192))
        self.assertEqual(reply["result"], "partial")
        slot = reply["inputs"][0]
        self.assertEqual((slot["active"], slot["bypassed"]), ("1176-rec", False))
        self.assertEqual(slot["editor"]["reason"], "Input source changed")
        with self.assertRaises(BlockingIOError):
            self.peer.recv(16)
