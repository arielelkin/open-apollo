"""Daemon framing and persistence with injected control attestations, no DSP."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import test_plugin_control_transactions as fixtures
from plugin_test_support import MemoryWriter
from protocol import Command
from ua_mixer_daemon import MixerDaemon, MixerClient
from ubjson_codec import decode_frame
from plugin_transactions import Outcome


class ControlProtocolTests(unittest.TestCase):
    def model(self, binary):
        f, s, h, p, b, c = fixtures.Controls().model()
        s.add_runtime_property("/Dirty", {"type": "bool", "value": False})
        h.root.setdefault("properties", {})["Dirty"] = {
            "type": "bool",
            "value": False,
        }
        d = MixerDaemon(s, None, helper_tree=h, plugin_transactions=c)
        d._session_ready = True
        writer = MemoryWriter()
        client = MixerClient(None, writer, ubjson=binary)
        client.ubjson = binary
        client.helper = binary
        s.on_set = Mock()
        s._schedule_save = Mock()
        return f, s, h, b, c, d, writer, client

    def messages(self, writer, binary):
        return [
            decode_frame(frame)[0]
            if binary
            else json.loads(frame.rstrip(b"\0"))
            for frame in writer.frames
        ]

    def test_quantized_values_notify_coherently_and_persist_actual_readback(
        self,
    ):
        for binary in (False, True):
            f, s, h, b, c, d, w, client = self.model(binary)
            seen = []

            def observe(path, value):
                self.assertEqual(s.get_value(f.slot + "/EffectInstance"), 42)
                self.assertEqual(h.get_value(f.slot + "/EffectInstance"), 42)
                self.assertEqual(
                    s.get_value(f.slot + "/parameters/0/NormalizedValue"), 0.75
                )
                self.assertEqual(
                    h.get_value(f.slot + "/parameters/0/StringValue"),
                    "confirmed",
                )
                seen.append((path, value))

            s.register_callback("watch", observe)
            for field in ("NormalizedValue", "StringValue", "StepValue"):
                s.subscribe(
                    "watch", f.slot + "/parameters/0/" + field + "/value"
                )
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "session.json"
                s.enable_persistence(path)
                d._handle_set(
                    client,
                    Command(
                        "set",
                        f.slot + "/parameters/0/NormalizedValue/value",
                        0.8,
                        raw_params={"func_id": "72"},
                    ),
                )
                self.assertEqual(len(seen), 3)
                self.assertEqual(b.calls, ["prepare_control", "apply_control"])
                self.assertTrue(s.get_value("/Dirty"))
                self.assertTrue(h.get_value("/Dirty"))
                s.on_set.assert_not_called()
                s.save_now()
                saved = json.loads(path.read_text())
                self.assertEqual(
                    saved[f.slot + "/parameters/0/NormalizedValue/value"], 0.75
                )
                # Existing protocol acknowledges the request. Only notifications
                # and published tree values are authoritative readback here.
                response = self.messages(w, binary)[-1]
                self.assertNotIn("error", response)
                self.assertAlmostEqual(response["data"], 0.8, places=6)

    def test_failed_control_does_not_dirty_or_persist(self):
        for binary in (False, True):
            f, s, h, b, c, d, w, client = self.model(binary)
            b.apply_status = Outcome.INDETERMINATE
            d._handle_set(
                client, Command("set", f.slot + "/Power/value", False)
            )
            self.assertTrue(s.get_value(f.slot + "/Power"))
            self.assertFalse(s.get_value("/Dirty"))
            s._schedule_save.assert_not_called()
            self.assertIn("error", self.messages(w, binary)[-1])

    def test_guarded_set_requires_a_single_live_native_load(self):
        from test_plugin_native import model, SLOT, FIELD, Coupled
        from ws_protocol import parse_ws_command
        from ws_server import WsServer

        s, h, driver, provider, backend, tx = model(provider_class=Coupled)
        d = MixerDaemon(s, None, helper_tree=h, plugin_transactions=tx)
        self.assertTrue(tx.load(SLOT, provider.name).committed)
        w = MemoryWriter()
        client = MixerClient(None, w)
        load_id = s.get_value(SLOT + "/PluginLoadId")
        path = f"{SLOT}/{FIELD}/value"
        backend.prepare_control = Mock(wraps=backend.prepare_control)
        before = dict(s._dirty)
        # A framed path/data message identifies a client. Only cmd/url is a SET.
        d._dispatch_cmd(client, d._parse_ubjson_command({
            "path": path, "data": .6, "parameters": {"if_plugin": load_id},
        }))
        for target in [
            f"{path}?if_plugin", f"{path}?if_plugin=wrong",
            f"{path}?if_plugin={load_id}&if_plugin={load_id}",
        ]:
            d._dispatch(client, f"set {target}&func_id=1 0.6")
        for target in (f"{SLOT}/Power/value", "/Sleep"):
            d._dispatch(client, f"set {target}?if_plugin={load_id}&func_id=1 false")
        for params in ({"if_plugin": load_id}, {"if_plugin": None}):
            cmd = d._parse_ubjson_command({
                "cmd": "set", "url": f"{path}?if_plugin={load_id}&func_id=1",
                "parameters": params, "data": .6,
            })
            d._dispatch_cmd(client, cmd)
        ws = WsServer(s, None)
        self.assertIn("error", json.loads(ws._handle_set(
            client, parse_ws_command(f"set {path}?if_plugin= 0.6"))[0]))
        d._publish_license("/NativePluginHosting", False, "bool")
        d._dispatch(client, f"set {path}?if_plugin={load_id}&func_id=1 0.6")
        self.assertEqual(len(w.frames), 8)
        for response in self.messages(w, False):
            self.assertEqual(response["error"], "openapollo.stale_plugin")
            self.assertEqual(response["parameters"]["func_id"], 1)
        backend.prepare_control.assert_not_called()
        self.assertEqual(s._dirty, before)

        d._publish_license("/NativePluginHosting", True, "bool")
        observed = []
        s.register_callback("mirror", lambda _, value: observed.append((
            value, h.get_value(SLOT + "/parameters/1/NormalizedValue"),
            h.get_value(SLOT + "/PluginLoadId"))))
        s.subscribe("mirror", path)
        d._dispatch(client, f"set {path}?if_plugin={load_id}&func_id=2 0.701")
        response = self.messages(w, False)[-1]
        self.assertEqual(response["data"], .701)
        self.assertEqual(response["parameters"], {"func_id": 2, "if_plugin": load_id})
        self.assertEqual(s.get_value(path), .7)
        self.assertEqual(h.get_value(SLOT + "/parameters/1/NormalizedValue"), .14)
        self.assertEqual(s._dirty[path], .7)
        self.assertNotIn(SLOT + "/PluginLoadId/value", s._dirty)
        self.assertNotIn(SLOT + "/PluginLoadId", d.console.history.snapshot())
        self.assertNotIn(b"PluginLoadId", d.console.sessions.xml_bytes())
        self.assertNotIn(SLOT + "/PluginLoadId/value", d.commands._snapshot_values())
        s._schedule_save = Mock()
        d._dispatch(client, f"set {path}?if_plugin={load_id}&func_id=3 0.7")
        self.assertEqual(self.messages(w, False)[-1]["data"], .7)
        self.assertEqual(observed, [(.7, .14, load_id)])
        s._schedule_save.assert_not_called()

    def test_confirmed_unchanged_control_does_not_dirty_or_persist(self):
        for binary in (False, True):
            f, s, h, b, c, d, w, client = self.model(binary)
            d._handle_set(
                client,
                Command(
                    "set",
                    f.slot + "/Power/value",
                    True,
                    raw_params={"func_id": "73"},
                ),
            )
            self.assertEqual(b.calls, ["prepare_control", "apply_control"])
            self.assertFalse(s.get_value("/Dirty"))
            s._schedule_save.assert_not_called()
            self.assertNotIn("error", self.messages(w, binary)[-1])

    def test_notification_reentry_cannot_apply_second_control(self):
        for binary in (False, True):
            f, s, h, b, c, d, w, client = self.model(binary)

            def reenter(path, value):
                d._handle_set(
                    client, Command("set", f.slot + "/Power/value", True)
                )

            s.register_callback("reenter", reenter)
            s.subscribe("reenter", f.slot + "/Power/value")
            d._handle_set(
                client, Command("set", f.slot + "/Power/value", False)
            )
            self.assertEqual(b.calls, ["prepare_control", "apply_control"])
            self.assertFalse(s.get_value(f.slot + "/Power"))
            errors = [
                response["error"]
                for response in self.messages(w, binary)
                if "error" in response
            ]
            self.assertEqual(
                errors, ["openapollo.plugin_transaction_reentrant"]
            )


if __name__ == "__main__":
    unittest.main()
