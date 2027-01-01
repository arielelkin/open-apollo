# SPDX-License-Identifier: GPL-2.0-only
from hashlib import sha256
import importlib.util
import json
import os
import shutil
import stat
import subprocess as sp
import sys
from unittest.mock import Mock, patch

from twin_fakes import HERE, Offline, profile, trusted, worker

spec = importlib.util.spec_from_file_location("twin_install", HERE / "install.py")
install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install)


class Install(Offline):
    def setUp(self):
        super().setUp()
        self.stage = self.base / "stage"
        self.root = self.stage / install.ROOT.relative_to("/")
        self.units = self.stage / install.UNIT.relative_to("/")
        self.checkout = self.base / "driver" / "twin-service"
        self.checkout.mkdir(parents=True)
        for directory in ("systemd", "twin_service"):
            shutil.copytree(HERE / directory, self.checkout / directory)
        shutil.copyfile(HERE / "serve", self.checkout / "serve")
        self.module = self.checkout.parent / profile.MODULE.name
        self.module.write_bytes(b"synthetic module")
        self.firmware = self.base / "assets"
        self.firmware.mkdir()
        pins = {}
        for key in profile.PINS:
            (self.firmware / (key + ".bill")).write_bytes(key.encode())
            pins[key] = sha256(key.encode()).hexdigest()
        (self.firmware / "extra.bill").write_bytes(b"ignored")
        self.use(patch.multiple(install, HERE=self.checkout, PINS=pins))
        self.info = {
            "name": "ua_apollo",
            "depends": "snd-pcm,snd",
            "vermagic": os.uname().release + " SMP",
            "parm": "\n".join(f"{key}:option" for key in (*profile.FIXED, "mkii_test_bdf")),
            "mkii_relay_profile": "",
        }
        self.use(patch.object(trusted, "run", side_effect=self.modinfo))

    def modinfo(self, program, flag, field, module):
        self.assertEqual((program, flag), ("/usr/sbin/modinfo", "-F"))
        self.assertEqual(module, self.root / profile.MODULE.name)
        return self.info[field]

    def simulated_host(self):
        self.units.mkdir(parents=True)
        self.root.parent.parent.mkdir(parents=True)
        self.use(patch.multiple(
            install, ROOT=self.root, MODULE=self.root / profile.MODULE.name, UNIT=self.units,
            OTHER_UNIT_DIRS=(), SOCKET=self.base / "socket", FW=self.base / "firmware",
        ))
        for name in ("check_tools", "check_conflicts", "trusted", "clear_staging"):
            self.use(patch.object(install, name))
        self.use(patch.object(install.pwd, "getpwuid"))
        self.commands = []
        self.link = self.units / "sockets.target.wants" / install.NAME
        self.link.parent.mkdir()
        self.failures = set()

        def systemctl(program, action, *args):
            self.assertEqual(program, install.SYSTEMCTL)
            self.commands.append(action)
            if action == "daemon-reload":
                self.assertEqual(args, ())
            else:
                self.assertIn(action, ("enable", "disable"))
                self.assertEqual(args, ("--now", install.NAME))
                if action == "enable":
                    self.link.symlink_to(self.units / install.NAME)
            if action in self.failures:
                raise sp.CalledProcessError(1, [program, action, *args])
            if action == "disable":
                self.link.unlink()

        self.use(patch.object(install, "run", side_effect=systemctl))

    def test_named_profiles_are_individually_provisioned(self):
        engine = self.base / "mixer-engine"
        engine.mkdir()
        for file in (*install.HOST, *install.CLASSIC_HOST):
            (engine / file).touch()
        folders = [self.base / name for name in ("ln", "gray", "silver", "eqp")]
        for folder in folders:
            folder.mkdir()
            (folder / "processor.bill").write_bytes(folder.name.encode())
            (folder / "other.dll").write_bytes(b"private")

        def assets(path):
            key = path.name.removeprefix("classic-")
            return {"processor.bill": sha256(key.encode()).hexdigest()}

        self.use(patch.object(install, "insert_assets", return_value=assets(folders[0])))
        self.use(patch.object(install, "classic_assets", side_effect=assets))
        self.info.update(mkii_relay_profile="1", mkii_desktop_insert="1")
        for name in (*profile.INSERT, "mkii_mic_gain", "mkii_preamp_edits"):
            self.info["parm"] += f"\n{name}:option"
        self.simulated_host()
        opts = dict(allow_preamp_relays=True, legacy1176=folders[0], classics=folders[1:])
        with self.assertRaisesRegex(RuntimeError, "missing additional"):
            install.write_tree(21, self.firmware, **opts)
        self.info["parm"] += "\nmkii_classic:selector"
        with self.assertRaisesRegex(RuntimeError, "one directory"):
            install.payload(21, self.firmware, **dict(opts, classics=folders[1:]*2))
        with self.assertRaisesRegex(RuntimeError, "require --legacy1176"):
            install.payload(21, self.firmware, live_inserts=True)
        with self.assertRaisesRegex(RuntimeError, "live insert driver"):
            install.write_tree(21, self.firmware, live_inserts=True, **opts)
        self.info["parm"] += "\nmkii_live_insert:enabled"
        self.info["mkii_live_insert"] = "0"
        with self.assertRaisesRegex(RuntimeError, "live insert driver"):
            install.write_tree(21, self.firmware, live_inserts=True, **opts)
        self.info["mkii_live_insert"] = "1"
        live = install.write_tree(21, self.firmware, live_inserts=True, **opts)
        self.assertEqual(live.keys(), install.installed_files(21).keys())
        self.assertEqual((self.root / "desktop-live").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        install.discard(live)
        legacy_only = install.write_tree(21, self.firmware, live_inserts=True,
                                         allow_preamp_relays=True, legacy1176=folders[0])
        self.assertEqual(legacy_only.keys(), install.installed_files(21).keys())
        self.assertIn(self.root / "desktop_classics.py", legacy_only)
        self.assertFalse((self.root / "desktop-gray").exists())
        install.discard(legacy_only)
        with self.assertRaisesRegex(RuntimeError, "require --live-inserts"):
            install.payload(21, self.firmware, live_lanes=2, **opts)
        with self.assertRaisesRegex(RuntimeError, "require --live-inserts"):
            install.payload(21, self.firmware, live_direct=True, **opts)
        direct = dict(opts, live_inserts=True, live_direct=True)
        with self.assertRaisesRegex(RuntimeError, "unsupported live direct driver"):
            install.write_tree(21, self.firmware, **direct)
        self.info["parm"] += "\nmkii_live_direct:enabled"
        self.info["mkii_live_direct"] = "0"
        with self.assertRaisesRegex(RuntimeError, "unsupported live direct driver"):
            install.write_tree(21, self.firmware, **direct)
        self.info["mkii_live_direct"] = "1"
        installed = install.write_tree(21, self.firmware, **direct)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())
        self.assertEqual((self.root / "desktop-live-direct").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        install.discard(installed)
        self.info["mkii_live_lanes"] = ""
        with self.assertRaisesRegex(RuntimeError, "unsupported dual insert driver"):
            install.write_tree(21, self.firmware, live_inserts=True, live_lanes=2, **opts)
        self.info["mkii_live_lanes"] = "2"
        dual = install.write_tree(21, self.firmware, live_inserts=True, live_lanes=2, **opts)
        self.assertNotIn(self.root / install.LOAD_STATUS_MARKER, dual)
        self.assertFalse((self.root / "desktop-live-direct").exists())
        self.assertEqual(dual.keys(), install.installed_files(21).keys())
        self.assertEqual((self.root / "desktop-live-2").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        install.discard(dual)
        self.info["mkii_live_four"] = "1"
        with self.assertRaisesRegex(RuntimeError, "unsupported four-lane insert driver"):
            install.write_tree(21, self.firmware, live_inserts=True, live_lanes=4, **opts)
        self.info["parm"] += "\nmkii_live_lanes:virtual channels"
        self.info["mkii_bx20st"] = ""
        with self.assertRaisesRegex(RuntimeError, "four-lane inserts require"):
            install.write_tree(21, self.firmware, live_inserts=True, live_lanes=4, **opts)
        self.info["mkii_bx20st"] = "1"
        four = install.write_tree(21, self.firmware, live_lanes=4, **direct)
        self.assertEqual(four.keys(), install.installed_files(21).keys())
        self.assertEqual((self.root / "desktop-live-direct").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        self.assertEqual((self.root / "desktop-live-4").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        self.assertNotIn(self.root / "desktop-live-inputs", four)
        marker = self.root / install.LOAD_STATUS_MARKER
        self.assertEqual(marker.read_bytes(), (self.root / "ua_apollo.ko.sha256").read_bytes())
        marker.unlink()
        del four[marker]
        self.assertEqual(four.keys(), install.installed_files(21).keys())  # Earlier service.
        install.discard(four)
        # Additional replay grids belong only to a matching live owner.
        (engine / "grid_table.py").touch()
        extra = self.base / "maag"
        extra.mkdir()
        (extra / "processor.bill").write_bytes(b"maag")
        grid = dict(direct, classics=[extra])
        with self.assertRaisesRegex(RuntimeError, "maag requires"):
            install.payload(21, self.firmware, live_lanes=2, **grid)
        self.info["mkii_grid"] = ""
        with self.assertRaisesRegex(RuntimeError, "mkii_grid=1"):
            install.write_tree(21, self.firmware, live_lanes=4, **grid)
        self.info["mkii_grid"] = "1"
        installed = install.write_tree(21, self.firmware, live_lanes=4, **grid)
        self.assertIn(self.root / "grid_table.py", installed)
        self.assertIn(self.root / "desktop-maag", installed)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())
        self.assertNotIn(self.root / "desktop-ampeg", installed)
        install.discard(installed)

        amp = self.base / "ampeg"
        amp.mkdir()
        (amp / "processor.bill").write_bytes(b"ampeg")
        staged = dict(opts, classics=[amp], live_inserts=True)
        with self.assertRaisesRegex(RuntimeError, "ampeg requires"):
            install.payload(21, self.firmware, live_lanes=2, **staged)
        self.info["mkii_ampeg"] = ""
        with self.assertRaisesRegex(RuntimeError, "mkii_ampeg=1"):
            install.write_tree(21, self.firmware, live_lanes=4, **staged)
        self.assertFalse(self.root.exists())
        self.info["mkii_ampeg"] = "1"
        installed = install.write_tree(21, self.firmware, live_lanes=4, **staged)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())
        self.assertEqual((self.root / "desktop-ampeg").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        self.assertNotIn("ampeg", profile.PHYSICAL_CLASSICS)
        self.assertNotIn(self.root / "desktop-input-ampeg", installed)
        install.discard(installed)
        rev = self.base / "reve"
        rev.mkdir()
        (rev / "processor.bill").write_bytes(b"reve")
        staged = dict(opts, classics=[rev], live_inserts=True)
        with self.assertRaisesRegex(RuntimeError, "reve requires"):
            install.payload(21, self.firmware, live_lanes=2, **staged)
        self.info["mkii_reve"] = ""
        with self.assertRaisesRegex(RuntimeError, "mkii_reve=1"):
            install.write_tree(21, self.firmware, live_lanes=4, **staged)
        self.assertFalse(self.root.exists())
        self.info["mkii_reve"] = "1"
        installed = install.write_tree(21, self.firmware, live_lanes=4, **staged)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())
        self.assertEqual((self.root / "desktop-reve").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        self.assertIn("reve", profile.PHYSICAL_CLASSICS)
        self.assertNotIn(self.root / "desktop-input-reve", installed)
        install.discard(installed)
        created = install.write_tree(21, self.firmware, **opts)
        self.assertNotIn(self.root / "grid_table.py", created)
        self.assertFalse((self.root / "desktop-live").exists())
        self.assertEqual(created.keys(), install.installed_files(21).keys())
        self.assertIn(self.root / "eqp_table.py", created)
        for key in ("gray", "silver", "eqp"):
            folder = self.root / ("classic-" + key)
            self.assertEqual({p.name for p in folder.iterdir()}, {"processor.bill"})
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            self.assertEqual((self.root / ("desktop-" + key)).read_bytes(),
                             (self.root / "ua_apollo.ko.sha256").read_bytes())
        (folders[1] / "processor.bill").write_bytes(b"silver")
        with self.assertRaisesRegex(RuntimeError, "wrong gray digest"):
            install.payload(21, self.firmware, **opts)

    def live_input_host(self):
        engine = self.base / "mixer-engine"
        engine.mkdir()
        for name in (*install.HOST, *install.CLASSIC_HOST, *install.CHAIN_HOST):
            (engine / name).touch()
        self.use(patch.object(install, "insert_assets", return_value={}))
        self.info.update(mkii_relay_profile="1", mkii_desktop_insert="1", mkii_live_insert="1",
                         mkii_live_four="1", mkii_bx20st="1", mkii_live_direct="1")
        for name in (*profile.INSERT, "mkii_mic_gain", "mkii_preamp_edits", "mkii_live_insert",
                     "mkii_classic", "mkii_live_lanes", "mkii_live_direct"):
            self.info["parm"] += f"\n{name}:option"
        self.simulated_host()
        return engine

    def test_precision_requires_explicit_diagnostic_and_matched_module(self):
        engine = self.live_input_host()
        (engine / "grid_table.py").touch()
        self.info.update(mkii_grid="1", mkii_precision="")
        folder = self.base / "pdelay"
        folder.mkdir()
        (folder / "processor.bill").write_bytes(b"synthetic")
        self.use(patch.object(install, "classic_assets", return_value={"processor.bill": sha256(b"synthetic").hexdigest()}))
        options = dict(allow_preamp_relays=True, legacy1176=engine, live_inserts=True,
                       live_lanes=4, classics=[folder])
        with self.assertRaisesRegex(RuntimeError, "--precision"):
            install.payload(21, self.firmware, **options)
        options["precision"] = True
        with self.assertRaisesRegex(RuntimeError, "matching --classic"):
            install.payload(21, self.firmware, **dict(options, classics=[]))
        with self.assertRaisesRegex(RuntimeError, "live-lanes 4"):
            install.payload(21, self.firmware, **dict(options, live_lanes=2))
        for version in ("", "1", "3"):
            with self.subTest(version=version):
                self.info["mkii_precision"] = version
                with self.assertRaisesRegex(RuntimeError, "mkii_precision=2"):
                    install.write_tree(21, self.firmware, **options)
                self.assertFalse(self.root.exists())
        self.info["mkii_precision"] = "2"
        install.install(21, self.firmware, **options)
        installed = install.installed_files(21)
        self.assertEqual((self.root / "desktop-precision").read_bytes(),
                         (self.root / "ua_apollo.ko.sha256").read_bytes())
        self.assertIn(self.root / "desktop-pdelay", installed)
        self.assertNotIn(self.root / "desktop-input-pdelay", installed)
        self.assertNotIn(self.root / "desktop-pdelayl", installed)
        marker = self.root / "desktop-precision-daw-v2"
        pin = (self.root / "ua_apollo.ko.sha256").read_bytes()
        self.assertEqual(marker.read_bytes(), pin)
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        marker.write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError, "changed desktop-precision-daw-v2"):
            install.remove(21)
        # A previous installation had only the diagnostic and title markers.
        marker.unlink()
        old = {p: p.read_bytes() for p in install.installed_files(21) if p.is_file()}
        install.remove(21)
        self.assertFalse(self.root.exists())
        install.install(21, self.firmware, **options)
        upgraded = install.installed_files(21)
        self.assertEqual({p: p.read_bytes() for p in upgraded if p.is_file()}, {**old, marker: pin})
        install.remove(21)
        self.assertFalse(self.root.exists())

    def test_precision_daw_discovery_excludes_other_layouts_and_physical_precision(self):
        engine = self.live_input_host()
        (engine / "grid_table.py").touch()
        self.info.update(mkii_grid="1", mkii_precision="2", mkii_live_inputs="1",
                         mkii_input_controls="1", mkii_input_chains="1", mkii_input_classics="1")
        self.info["parm"] += "\nmkii_live_inputs:enabled"
        inputs = self.base / "inputs"
        self.use(patch.object(install, "classic_assets", return_value={}))
        self.use(patch.object(install, "input_assets", side_effect=lambda key, folder: {
            "startup.json": sha256(key.encode()).hexdigest()}))
        titles = {"pdelay", "pdelayl", "preflect", "gray"}
        opts = dict(allow_preamp_relays=True, legacy1176=engine, live_inserts=True, precision=True,
                    live_lanes=4, live_direct=True, live_inputs=inputs)
        marker = self.root / "desktop-precision-daw-v2"
        for key in ("pchannel", "pdelayst", "pdelaylst", "preflectst", "pchannelst"):
            self.assertFalse(install.precision_daw_eligible({"desktop-pdelay", "desktop-" + key}))
        for physical in ({"1176", "gray"}, {"1176", "gray", "preflect"}):
            for key in profile.input_profiles(physical):
                folder = inputs / key.removeprefix("1176-")
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "startup.json").write_bytes(key.encode())
            install.install(21, self.firmware, classics=[self.base / k for k in titles], **opts)
            created = install.installed_files(21)
            self.assertIn(self.root / "desktop-precision", created)
            self.assertIn(self.root / "desktop-input-gray", created)
            self.assertEqual(marker in created, "preflect" not in physical)
            if "preflect" in physical:
                self.assertIn(self.root / "desktop-input-preflect", created)
                marker.write_bytes((self.root / "ua_apollo.ko.sha256").read_bytes())
                with self.assertRaisesRegex(RuntimeError, "unexpected Precision DAW"):
                    install.installed_files(21)
                marker.unlink()
            install.remove(21)

    def live_input_device(self):
        self.use(patch.multiple(worker, ROOT=self.root, MODULE=install.MODULE, trusted=Mock()))
        device = worker.Device(21)
        device.dev = self.root / "0000:01:00.0"
        device.insert = Mock(dynamic=True, lanes=4, key="live", code=0)
        _, device.params, device.relay_module_digest = device.verify_files()
        device.bound = device.private = device.active_seat = Mock()
        device.raw_id = 1
        device.phase = "revoke"
        return device

    def live_input_options(self):
        engine = self.live_input_host()
        inputs = self.base / "inputs"
        for leaf in ("rec", "mon"):
            folder = inputs / leaf
            folder.mkdir(parents=True)
            (folder / "startup.json").write_bytes(leaf.encode())
        self.use(patch.object(install, "input_assets", side_effect=lambda key, folder: {
            "startup.json": sha256(key.removeprefix("1176-").encode()).hexdigest()}))
        return dict(allow_preamp_relays=True, legacy1176=engine, live_inserts=True,
                    live_lanes=4, live_direct=True, live_inputs=inputs)

    def test_manual_phantom_cli_requires_live_inputs(self):
        argv = ["install.py", "--uid", "42", "--allow-manual-phantom", "--allow-preamp-relays",
                "--firmware-dir", str(self.firmware), "--stage", str(self.stage)]
        with patch.object(install.sys, "argv", argv), patch.object(install.os, "umask"), \
                patch.object(install.os, "geteuid", return_value=42):
            with self.assertRaisesRegex(RuntimeError, "manual phantom requires"):
                install.main()
        self.assertFalse(self.stage.exists())

    def test_manual_phantom_is_pinned_and_only_enabled_for_live_inputs(self):
        opts = self.live_input_options()
        self.info["parm"] += "\nmkii_live_inputs:enabled"
        self.info.update(mkii_live_inputs="1", mkii_input_controls="1", mkii_input_chains="1",
                         mkii_manual_phantom="1")
        for override in (dict(allow_preamp_relays=False), dict(live_inputs=None)):
            with self.assertRaisesRegex(RuntimeError, "manual phantom requires"):
                install.payload(21, self.firmware, allow_manual_phantom=True, **dict(opts, **override))
        with self.assertRaisesRegex(RuntimeError, "unsupported manual phantom"):
            install.write_tree(21, self.firmware, allow_manual_phantom=True, **opts)
        self.info["parm"] += "\nmkii_manual_phantom:enabled"
        with patch.dict(self.info, mkii_manual_phantom="0"):
            with self.assertRaisesRegex(RuntimeError, "unsupported manual phantom"):
                install.write_tree(21, self.firmware, allow_manual_phantom=True, **opts)
        marker = self.root / "manual-phantom"
        install.install(21, self.firmware, **opts)
        self.assertFalse(marker.exists())
        self.assertEqual(self.live_input_device().params["mkii_manual_phantom"], "N")
        install.remove(21)

        install.install(21, self.firmware, allow_manual_phantom=True, **opts)
        self.assertIn(marker, install.installed_files(21))
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        self.assertEqual(marker.read_text(), trusted.digest(self.module))
        device = self.live_input_device()
        self.assertEqual(device.params["mkii_manual_phantom"], "Y")
        self.assertEqual(device.params["input_strips_phantom"], "N")
        with patch.object(device, "insert", None):
            params = device.verify_files()[1]
            self.assertEqual(params["mkii_manual_phantom"], "N")
            self.assertEqual(params["input_strips_phantom"], "N")
        with patch.dict(self.info, mkii_manual_phantom=""):
            with self.assertRaisesRegex(RuntimeError, "unsupported manual phantom"):
                device.verify_files()
        marker.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "invalid manual phantom authorization"):
            device.verify_files()
        with self.assertRaisesRegex(RuntimeError, "changed manual-phantom authorization"):
            install.installed_files(21)
        marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "driver profile changed"):
            device.load()
        with patch.object(device, "check"), self.assertRaisesRegex(RuntimeError, "permission revoked"):
            device.grant()
        device.insert.start.assert_not_called()
        marker.write_text(trusted.digest(self.module))
        marker.chmod(0o600)
        install.remove(21)
        self.assertFalse(marker.exists())

    def test_live_input_package_and_current_grants(self):
        opts = self.live_input_options()
        inputs = opts["live_inputs"]
        for override in (dict(live_direct=False), dict(live_lanes=2), dict(legacy1176=None),
                         dict(allow_preamp_relays=False)):
            with self.assertRaises(RuntimeError):
                install.payload(21, self.firmware, **dict(opts, **override))
        with self.assertRaisesRegex(RuntimeError, "unsupported live input"):
            install.write_tree(21, self.firmware, **opts)
        self.info["parm"] += "\nmkii_live_inputs:enabled"
        self.info["mkii_live_inputs"] = "0"
        with self.assertRaisesRegex(RuntimeError, "unsupported live input"):
            install.write_tree(21, self.firmware, **opts)
        self.info["mkii_live_inputs"] = "1"
        self.info["mkii_input_controls"] = "1"
        with patch.dict(self.info, mkii_input_chains=""):
            with self.assertRaisesRegex(RuntimeError, "unsupported live input"):
                install.write_tree(21, self.firmware, **opts)
        self.info["mkii_input_chains"] = "1"
        created = install.write_tree(21, self.firmware, **opts)
        self.assertEqual(created.keys(), install.installed_files(21).keys())
        device = self.live_input_device()
        self.assertEqual(device.params["mkii_live_inputs"], "Y")
        self.assertNotIn("mkii_manual_phantom", device.params)
        for key in profile.input_profiles({"1176"}):
            self.assertTrue(device.live_title(key))
            self.assertIn(self.root / ("classic-" + key) / "startup.json", created)
        base = self.root / "desktop-1176"
        base.rename(self.root / "temp")
        self.assertFalse(device.live_title("1176-rec"))
        (self.root / "temp").rename(base)
        marker = self.root / "desktop-live-inputs"
        marker.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "invalid live inputs"):
            device.live_title("1176-mon")
        marker.unlink()
        self.assertFalse(device.live_title("1176-mon"))
        self.assertNotIn("mkii_live_inputs", device.verify_files()[1])
        with self.assertRaisesRegex(RuntimeError, "unexpected files"):
            install.installed_files(21)
        (inputs / "mon" / "startup.json").write_bytes(b"rec")
        with self.assertRaisesRegex(RuntimeError, "wrong 1176-mon"):
            install.payload(21, self.firmware, **opts)

    def neve_input_bundles(self, *, gray=False, reve=False):
        engine = self.live_input_host()
        (engine / "neve_table.py").touch()
        with patch.object(sys, "path", [str(HERE.parents[1] / "mixer-engine"), *sys.path]):
            import desktop_1176
            import desktop_classics

        inputs = self.base / "inputs"
        titles = {"neve88legacy": (15, 2080), "neve88": (16, 2190)}
        physical_codes = {"neve88legacy-rec": 17, "neve88legacy-mon": 18,
                          "neve88-rec": 19, "neve88-mon": 20}
        if reve:
            titles["reve"] = (8, 2120)
            physical_codes.update({"reve-rec": 103, "reve-mon": 104})
        if gray:
            titles["gray"] = (2, 2130)
            physical_codes.update({"gray-rec": 65, "gray-mon": 66})
        self.assertEqual({key: profile.INPUT_FX[key] for key in physical_codes}, physical_codes)
        # Both 1176 modes share the same three effect modules.
        fet_modules = ("fet", "meter", "bypass")
        pins = {}
        for key in ("1176-rec", "1176-mon", *physical_codes):
            folder = inputs / key.removeprefix("1176-")
            folder.mkdir(parents=True)
            resources = ["strip"] * 5
            for name in fet_modules if key.startswith("1176-") else (key,):
                data = name.encode()
                digest = sha256(data).hexdigest()
                (folder / (digest + ".bill")).write_bytes(data)
                resources.append(digest)
            startup = json.dumps([[key, {"resources": resources}]]).encode()
            (folder / "startup.json").write_bytes(startup)
            pins[key] = sha256(startup).hexdigest()
        self.use(patch.dict(desktop_1176.INPUT_STARTUPS, pins))
        self.use(patch.object(desktop_1176, "MODULES",
                              tuple(sha256(name.encode()).hexdigest() for name in fet_modules)))

        classic_pins = {}
        for key, (code, render_id) in titles.items():
            folder = self.base / key
            folder.mkdir()
            startup = json.dumps([[key, {"render_id": render_id, "resources": ["strip"] * 5}]]).encode()
            (folder / "startup.json").write_bytes(startup)
            (folder / "controls.bin").write_bytes(key.encode())
            original = desktop_classics.PROFILES[key]
            self.assertEqual((original.code, original.render_id), (code, render_id))
            classic_pins[key] = original._replace(startup=sha256(startup).hexdigest(),
                                                   controls=sha256(key.encode()).hexdigest())
        self.use(patch.dict(desktop_classics.PROFILES, classic_pins))
        self.info["parm"] += "\nmkii_live_inputs:enabled"
        self.info.update(mkii_input_chains="1", mkii_live_inputs="1", mkii_input_controls="1", mkii_neve88="3")
        opts = dict(allow_preamp_relays=True, legacy1176=engine, live_inserts=True,
                    live_lanes=4, live_direct=True, live_inputs=inputs,
                    classics=[self.base / key for key in titles])
        return opts, desktop_1176, physical_codes

    def test_optional_physical_title_needs_both_starts_virtual_bundle_and_driver(self):
        opts, _, _ = self.neve_input_bundles(gray=True)
        without_gray = [d for d in opts["classics"] if d.name != "gray"]
        with self.assertRaisesRegex(RuntimeError, "matching --classic"):
            install.payload(21, self.firmware, **dict(opts, classics=without_gray))
        self.info["mkii_input_classics"] = ""
        with self.assertRaisesRegex(RuntimeError, "mkii_input_classics"):
            install.write_tree(21, self.firmware, **opts)
        self.info["mkii_input_classics"] = "1"
        installed = install.write_tree(21, self.firmware, **opts)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())
        device = self.live_input_device()
        self.assertTrue(device.live_title("gray-rec"))
        self.assertTrue(device.live_title("gray-mon"))
        with patch.dict(self.info, mkii_input_classics=""):
            with self.assertRaisesRegex(RuntimeError, "mkii_input_classics"):
                device.verify_files()
        marker = self.root / "desktop-input-gray"
        pin = marker.read_bytes()
        marker.rename(self.base / "marker")
        self.assertTrue(device.live_title("gray"))
        self.assertFalse(device.live_title("gray-rec"))
        with self.assertRaisesRegex(RuntimeError, "unexpected files"):
            install.installed_files(21)
        (self.base / "marker").rename(marker)
        self.assertEqual(marker.read_bytes(), pin)
        install.discard(installed)

        # A legacy --live-inputs directory alongside a DAW-only Gray
        # bundle remains valid, a half-present pair does not.
        for mode in ("rec", "mon"):
            if mode == "mon":
                with self.assertRaisesRegex(RuntimeError, "missing input profile gray-rec"):
                    install.payload(21, self.firmware, **opts)
            (opts["live_inputs"] / ("gray-" + mode)).rename(self.base / mode)
        self.info["mkii_input_classics"] = ""
        installed = install.write_tree(21, self.firmware, **opts)
        self.assertNotIn(marker, installed)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())

    def test_physical_reve_requires_separate_capability_and_current_grant(self):
        opts, _, _ = self.neve_input_bundles(reve=True)
        self.info.update(mkii_reve="1", mkii_input_classics="1", mkii_input_reve="")
        with self.assertRaisesRegex(RuntimeError, "mkii_input_reve=1"):
            install.write_tree(21, self.firmware, **opts)
        self.assertFalse(self.root.exists())
        self.info["mkii_input_reve"] = "1"
        installed = install.write_tree(21, self.firmware, **opts)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())
        device = self.live_input_device()
        with patch.dict(self.info, mkii_input_reve=""):
            with self.assertRaisesRegex(RuntimeError, "mkii_input_reve=1"):
                device.verify_files()
        for key in ("reve-rec", "reve-mon"):
            self.assertTrue(device.live_title(key))
            with patch.object(device.insert, "input_reve", False):
                self.assertFalse(device.live_title(key))
            for name in ("desktop-reve", "desktop-input-reve"):
                marker = self.root / name
                marker.rename(self.base / "marker")
                self.assertFalse(device.live_title(key))
                self.assertEqual(device.live_title("reve"), name == "desktop-input-reve")
                (self.base / "marker").rename(marker)
        install.discard(installed)

    def test_neve_installer_rejects_mismatched_requirements_and_pins(self):
        opts, desktop, physical_codes = self.neve_input_bundles()
        for override, error in (
                (dict(live_inputs=None, live_lanes=2), "neve88legacy requires"),
                (dict(live_direct=False), "input inserts require"),
                (dict(allow_preamp_relays=False), "requires --allow-preamp-relays")):
            with self.subTest(override=override), self.assertRaisesRegex(RuntimeError, error):
                install.payload(21, self.firmware, **dict(opts, **override))
        for field, error in (("mkii_input_controls", "unsupported live input insert driver"),
                             ("mkii_neve88", "mkii_neve88 support")):
            with self.subTest(field=field), patch.dict(self.info, {field: ""}):
                with self.assertRaisesRegex(RuntimeError, error):
                    install.write_tree(21, self.firmware, **opts)
                self.assertFalse(self.root.exists())
        for revision in ("1", "2"):
            with patch.dict(self.info, mkii_neve88=revision), self.assertRaisesRegex(RuntimeError, "mkii_neve88=3"):
                install.write_tree(21, self.firmware, **opts)
            self.assertFalse(self.root.exists())
            legacy_only = dict(opts, live_inputs=None, classics=[self.base / "neve88legacy"])
            with patch.dict(self.info, mkii_neve88=revision), self.assertRaisesRegex(RuntimeError, "mkii_neve88=3"):
                install.write_tree(21, self.firmware, **legacy_only)
            self.assertFalse(self.root.exists())
        with patch.dict(desktop.INPUT_CODES, {"neve88-rec": physical_codes["neve88-mon"]}):
            with self.assertRaisesRegex(RuntimeError, "inconsistent input profiles"):
                install.payload(21, self.firmware, **opts)
        modern = opts["live_inputs"] / "neve88-rec"
        legacy = opts["live_inputs"] / "neve88legacy-rec"
        startup = modern / "startup.json"
        original = startup.read_bytes()
        startup.write_bytes((legacy / startup.name).read_bytes())
        with self.assertRaisesRegex(ValueError, "unsupported physical input startup"):
            install.payload(21, self.firmware, **opts)
        startup.write_bytes(original)
        (modern / (sha256(b"neve88-rec").hexdigest() + ".bill")).write_bytes(b"neve88-mon")
        with self.assertRaisesRegex(RuntimeError, "wrong neve88-rec digest"):
            install.payload(21, self.firmware, **opts)
        (self.base / "neve88" / "controls.bin").write_bytes(b"neve88legacy")
        with self.assertRaisesRegex(RuntimeError, "wrong neve88 digest for controls.bin"):
            install.payload(21, self.firmware, **dict(opts, live_inputs=None))

    def test_neve_meter_spec_and_driver_are_independently_pinned(self):
        opts, _, _ = self.neve_input_bundles()
        marker = self.root / "desktop-neve-meters"
        self.assertNotIn(marker, install.payload(21, self.firmware, **opts))
        opts["neve_meter_specs"] = self.base
        specs = {}
        for rid, (keys, name, _) in profile.NEVE_METER_SPECS.items():
            contents = json.dumps({"render": rid}).encode()
            (self.base / name).write_bytes(contents)
            specs[rid] = (keys, name, sha256(contents).hexdigest())
        with self.assertRaisesRegex(RuntimeError, "wrong 88RS meter digest"):
            install.payload(21, self.firmware, **opts)
        with patch.dict(profile.NEVE_METER_SPECS, specs):
            self.info["mkii_neve_meters"] = ""
            with self.assertRaisesRegex(RuntimeError, "mkii_neve_meters=1"):
                install.write_tree(21, self.firmware, **opts)
            self.info["mkii_neve_meters"] = "1"
            files = install.write_tree(21, self.firmware, **opts)
            self.assertIn(marker, files)
            self.assertEqual(files.keys(), install.installed_files(21).keys())
            device = self.live_input_device()
            self.assertEqual(device.insert.neve_meters, {k: {"render": k} for k in specs})
            (self.root / specs[2080][1]).write_bytes(b"{}")
            with self.assertRaisesRegex(RuntimeError, "changed 88RS meter"):
                device.verify_files()

    def test_neve_runtime_rechecks_control_and_title_grants(self):
        opts, _, physical_codes = self.neve_input_bundles()
        with patch.dict(self.info, {"mkii_input_controls": ""}):
            virtual = install.write_tree(21, self.firmware, **dict(opts, live_inputs=None))
        self.assertEqual(virtual.keys(), install.installed_files(21).keys())
        self.assertNotIn(self.root / "desktop-live-controls", virtual)
        self.assertNotIn(self.root / "classic-neve88-rec", virtual)
        self.assertNotIn(self.root / "desktop-live-neve", virtual)
        marker = self.root / "desktop-neve88"
        pin = marker.read_bytes()
        marker.write_bytes(b"0" * 64)
        with self.assertRaisesRegex(RuntimeError, "changed desktop-neve88 authorization"):
            install.installed_files(21)
        marker.write_bytes(pin)
        install.discard(virtual)

        created = install.write_tree(21, self.firmware, **opts)
        self.assertEqual(created.keys(), install.installed_files(21).keys())
        self.assertIn(self.root / "neve_table.py", created)
        self.assertIn(self.root / "desktop-live-neve", created)
        device = self.live_input_device()
        self.assertIs(device.insert.input_controls, True)
        for key in (*physical_codes, "neve88legacy", "neve88"):
            self.assertTrue(device.live_title(key))
            self.assertIn(self.root / ("classic-" + key) / "startup.json", created)

        marker = self.root / "desktop-live-controls"
        pin = (self.root / "ua_apollo.ko.sha256").read_bytes()
        self.assertEqual(marker.read_bytes(), pin)
        marker.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "invalid input controls authorization"):
            device.live_title("neve88-rec")
        marker.chmod(0o600)
        marker.write_bytes(b"0" * 64)
        with self.assertRaisesRegex(RuntimeError, "invalid input controls authorization"):
            device.live_title("neve88-rec")
        marker.write_bytes(pin)

        revoked = self.root / "revoked"
        marker.rename(revoked)
        for key in physical_codes:
            self.assertFalse(device.live_title(key))
        self.assertTrue(device.live_title("neve88"))
        self.assertTrue(device.live_title("neve88legacy"))
        resumed = self.live_input_device()
        self.assertIs(resumed.insert.input_controls, False)
        self.assertFalse(resumed.live_title("neve88-rec"))
        self.assertTrue(resumed.live_title("1176-rec"))
        revoked.rename(marker)
        for title, other in (("neve88legacy", "neve88"), ("neve88", "neve88legacy")):
            with self.subTest(title=title):
                grant = self.root / ("desktop-" + title)
                grant.write_bytes(b"0" * 64)
                with self.assertRaisesRegex(RuntimeError, "invalid desktop insert authorization"):
                    device.live_title(title + "-rec")
                grant.write_bytes(pin)
                grant.rename(revoked)
                for key in (title, title + "-rec", title + "-mon"):
                    self.assertFalse(device.live_title(key))
                self.assertTrue(device.live_title(other))
                self.assertTrue(device.live_title(other + "-mon"))
                revoked.rename(grant)

    def test_bx20_stereo_requires_two_pinned_pairs_and_driver_support(self):
        self.check_stereo_install("bx20st", "bx20_stereo.py")

    def test_eqp_stereo_requires_two_pinned_pairs_and_driver_support(self):
        self.check_stereo_install("eqpst", "eqp_stereo.py")

    def test_gray_stereo_requires_two_pinned_pairs_and_driver_support(self):
        self.check_stereo_install("grayst", "gray_stereo.py")

    def test_legacy_optical_pair_uses_its_own_smaller_module_set(self):
        self.check_stereo_install("la2ast", "gray_stereo.py")

    def test_collection_fet_pair_uses_pinned_stereo_bank(self):
        self.check_stereo_install("revast", "fet_stereo.py")

    def test_ln_stereo_uses_its_factory_bank(self):
        self.check_stereo_install("lnst", "ln_stereo.py")

    def test_stereo_dynamics_use_the_paired_grid_adapter(self):
        self.check_stereo_install("inflatorst", "grid_stereo.py")

    def test_paired_neve_uses_its_own_adapter(self):
        self.check_stereo_install("neve88legst", "neve_stereo.py")

    def check_stereo_install(self, key, adapter):
        modules = profile.PAIRED[key].modules
        engine = self.base / "mixer-engine"
        engine.mkdir()
        if table := profile.PAIRED[key].table:
            (engine / table).touch()
            self.info.update(mkii_grid="1", mkii_neve88="3")
        for file in (*install.HOST, *install.CLASSIC_HOST, adapter):
            (engine / file).touch()
        legacy = self.base / "ln"
        legacy.mkdir()
        (legacy / "ln.bill").write_bytes(b"ln")
        self.use(patch.object(install, "insert_assets", return_value={"ln.bill": sha256(b"ln").hexdigest()}))
        folder = self.base / key
        self.assertEqual(install.classic_path(key + "=" + str(folder)), folder)
        folder.mkdir()
        for leaf in ("12", "34"):
            (folder / leaf).mkdir()
            (folder / leaf / "startup.json").write_bytes(leaf.encode())
            for i in range(modules):
                (folder / leaf / f"{i}.bill").write_bytes(bytes([i]))

        def assets(path, *, pair):
            return {"startup.json": sha256((b"12", b"34")[pair]).hexdigest(),
                    **{f"{i}.bill": sha256(bytes([i])).hexdigest() for i in range(modules)}}

        self.use(patch.object(install, "classic_assets", side_effect=assets))
        self.info.update(mkii_relay_profile="1", mkii_desktop_insert="1", mkii_live_insert="1",
                         mkii_live_four="1", mkii_bx20st="")
        for name in (*profile.INSERT, "mkii_mic_gain", "mkii_preamp_edits", "mkii_live_insert",
                     "mkii_classic", "mkii_live_lanes"):
            self.info["parm"] += f"\n{name}:option"
        self.simulated_host()
        opts = dict(allow_preamp_relays=True, legacy1176=legacy, live_inserts=True, classics=[folder])
        for count in (1, 2):
            with self.assertRaisesRegex(RuntimeError, key + " requires"):
                install.payload(21, self.firmware, live_lanes=count, **opts)
        with self.assertRaisesRegex(RuntimeError, "four-lane inserts require"):
            install.write_tree(21, self.firmware, live_lanes=4, **opts)
        self.info["mkii_bx20st"] = "1"
        if key == "bx20st":
            self.info["mkii_bx20_cold"] = ""
            with self.assertRaisesRegex(RuntimeError, "cold tank driver"):
                install.write_tree(21, self.firmware, live_lanes=4, **opts)
            self.info["mkii_bx20_cold"] = "1"
            self.info["mkii_bx20_pan"] = ""
            with self.assertRaisesRegex(RuntimeError, "linked pan support"):
                install.write_tree(21, self.firmware, live_lanes=4, **opts)
            self.info["mkii_bx20_pan"] = "1"
        else:
            self.info["mkii_" + key] = ""
            with self.assertRaisesRegex(RuntimeError, f"mkii_{key}=1"):
                install.write_tree(21, self.firmware, live_lanes=4, **opts)
            self.info["mkii_" + key] = "1"
        installed = install.write_tree(21, self.firmware, live_lanes=4, **opts)
        self.assertEqual(installed.keys(), install.installed_files(21).keys())
        self.assertIn(self.root / adapter, installed)
        if table:
            self.assertIn(self.root / table, installed)
        self.assertEqual((self.root / ("desktop-" + key)).read_bytes(), sha256(self.module.read_bytes()).hexdigest().encode())
        for leaf in ("12", "34"):
            data = self.root / ("classic-" + key) / leaf / "startup.json"
            self.assertEqual(data.read_bytes(), leaf.encode())
            self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(data.parent.stat().st_mode), 0o700)
        install.discard(installed)
        with patch.object(install, "classic_assets", side_effect=[
                assets(folder, pair=0), {**assets(folder, pair=1), "6.bill": "changed"}]):
            with self.assertRaisesRegex(RuntimeError, "pair modules"):
                install.payload(21, self.firmware, live_lanes=4, **opts)
        (folder / "34" / "startup.json").write_bytes(b"12")
        with self.assertRaisesRegex(RuntimeError, f"wrong {key} digest"):
            install.payload(21, self.firmware, live_lanes=4, **opts)
        shutil.rmtree(folder / "34")
        with self.assertRaisesRegex(RuntimeError, f"both {key}"):
            install.payload(21, self.firmware, live_lanes=4, **opts)

    def test_1176_requires_a_matching_module_and_installs_only_the_pinned_data(self):
        folder = self.base / "plugin"
        folder.mkdir()
        assets = {"example.bill": sha256(b"example").hexdigest()}
        (folder / "example.bill").write_bytes(b"example")
        (folder / "unknown.py").write_text("raise AssertionError()")
        engine = self.base / "mixer-engine"
        engine.mkdir()
        for file in install.HOST:
            (engine / file).touch()
        self.use(patch.object(install, "insert_assets", return_value=assets))
        self.info["mkii_relay_profile"] = "1"
        self.info["mkii_desktop_insert"] = ""
        for name in (*profile.INSERT, "mkii_mic_gain", "mkii_preamp_edits"):
            self.info["parm"] += f"\n{name}:option"
        self.simulated_host()
        with self.assertRaisesRegex(RuntimeError, "desktop insert driver"):
            install.write_tree(21, self.firmware, allow_preamp_relays=True, legacy1176=folder)
        self.info["mkii_desktop_insert"] = "1"
        created = install.write_tree(21, self.firmware, allow_preamp_relays=True, legacy1176=folder)
        self.assertEqual(created.keys(), install.installed_files(21).keys())
        self.assertEqual({p.name for p in (self.root / "legacy1176").iterdir()}, set(assets))
        self.assertEqual(stat.S_IMODE((self.root / "legacy1176").stat().st_mode), 0o700)
        self.assertIn(b"CAP_SYS_ADMIN", (self.units / install.UNITS[1]).read_bytes())
        self.assertNotIn(b"CAP_SYS_ADMIN", install.unit_bytes(install.UNITS[1], 21))
        (folder / "example.bill").write_bytes(b"modified")
        with self.assertRaisesRegex(RuntimeError, "wrong 1176 digest"):
            install.payload(21, self.firmware, allow_preamp_relays=True, legacy1176=folder)

    def test_failed_reload_or_partial_enable_allows_fresh_install(self):
        self.simulated_host()
        for failure, expected in (
            ("daemon-reload", ["daemon-reload"]),
            ("enable", ["daemon-reload", "enable", "disable", "daemon-reload"]),
        ):
            self.commands.clear()
            self.failures = {failure}
            with self.assertRaises(sp.CalledProcessError):
                install.install(42, self.firmware)
            self.assertEqual(self.commands, expected)
            self.assertFalse(self.root.exists())
            self.assertFalse(self.link.is_symlink())
            self.assertFalse(any((self.units / name).exists() for name in install.UNITS))
        self.failures.clear()
        install.install(42, self.firmware)
        self.assertTrue(self.link.is_file())

    def test_unconfirmed_stop_keeps_installation_and_final_reload_cannot_strand_it(self):
        self.simulated_host()
        self.failures = {"enable", "disable"}
        with self.assertRaises(sp.CalledProcessError):
            install.install(42, self.firmware)
        self.assertTrue(self.link.is_file())
        self.assertTrue(install.MODULE.is_file())
        self.failures = {"daemon-reload"}
        with self.assertRaises(sp.CalledProcessError):
            install.remove(42)
        self.assertFalse(self.root.exists())
        self.assertFalse(self.link.is_symlink())
        self.failures.clear()
        install.install(42, self.firmware)
        self.assertTrue(self.link.is_file())

    def test_hard_links_and_files_added_during_disable_survive(self):
        self.simulated_host()
        install.install(42, self.firmware)
        for path in (self.units / install.NAME, install.MODULE, self.root / "dsp" / "0da.bill"):
            other = self.base / "other"
            os.link(path, other)
            with self.assertRaisesRegex(RuntimeError, "unsafe file"):
                install.remove(42)
            self.assertTrue(path.samefile(other))
            other.unlink()
        self.assertEqual(self.commands, ["daemon-reload", "enable"])
        extra = self.root / "dsp" / "unrelated"
        with patch.object(install, "run", side_effect=lambda *args: extra.touch()):
            with self.assertRaisesRegex(RuntimeError, "unexpected files"):
                install.remove(42)
        self.assertTrue(extra.exists())
        self.assertTrue(install.MODULE.is_file())
        self.assertTrue(self.link.is_file())

    def test_failed_activation_preserves_a_replaced_file(self):
        self.simulated_host()
        systemctl = install.run.side_effect

        def replace_module(program, action, *args):
            if action == "enable":
                install.MODULE.rename(self.base / "original")
                install.MODULE.write_bytes(b"replacement")
            return systemctl(program, action, *args)

        install.run.side_effect = replace_module
        self.failures.add("enable")
        with self.assertRaisesRegex(RuntimeError, "replaced file"):
            install.install(42, self.firmware)
        self.assertEqual(install.MODULE.read_bytes(), b"replacement")
        self.assertTrue((self.units / install.NAME).is_file())

    def test_non_root_staging_uses_only_fixed_files_and_modes(self):
        install.write_tree(42, self.firmware, self.stage)
        self.assertFalse((self.root / "idle-clock").exists())
        self.assertFalse((self.root / "mic-gain").exists())
        self.assertFalse((self.root / "preamp-edits").exists())
        self.assertFalse((self.root / "preamp-relays").exists())
        module = self.root / profile.MODULE.name
        self.assertEqual(trusted.digest(module), (self.root / "ua_apollo.ko.sha256").read_text())
        self.assertEqual((self.root / "uid").read_text(), "42")
        self.assertEqual((self.root / "protocol").read_text(), profile.PROTOCOL)
        self.assertEqual(stat.S_IMODE((self.root / "protocol").stat().st_mode), 0o644)
        files = set((self.root / "dsp").iterdir())
        self.assertEqual({p.stem for p in files}, profile.PINS.keys())
        for path in (module, *files):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.stage.stat().st_mode), 0o700)
        self.assertEqual({p.name for p in self.units.iterdir()}, set(install.UNITS))
        sock = (self.units / install.NAME).read_text()
        self.assertIn("SocketUser=42\nSocketMode=0600", sock)
        service = (self.units / install.UNITS[1]).read_text()
        self.assertIn(f"ExecStart=/usr/bin/python3 -I -S -B {install.ROOT}/serve", service)
        self.assertIn("ProtectHome=yes", service)
        self.assertFalse((self.stage / "lib/modules").exists())
        with self.assertRaises(FileExistsError):
            install.write_tree(42, self.firmware, self.stage)

    def test_idle_clock_requires_explicit_module_pin_and_can_be_removed(self):
        self.simulated_host()
        install.install(42, self.firmware, allow_idle_clock=True)
        self.assertFalse((self.root / "mic-gain").exists())
        marker = self.root / "idle-clock"
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        self.assertEqual(marker.read_text(), trusted.digest(install.MODULE))
        install.remove(42)
        self.assertFalse(self.root.exists())

    def test_gain_requires_support_only_when_requested(self):
        self.simulated_host()
        with self.assertRaisesRegex(RuntimeError, "missing mkii_mic_gain"):
            install.install(42, self.firmware, allow_mic_gain=True)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.commands, [])
        self.info["parm"] += "\nmkii_mic_gain:option"
        self.assertIs(trusted.check_module(install.MODULE)[1], False)
        self.assertIs(trusted.check_module(install.MODULE, allow_mic_gain=True)[1], True)
        for clock in (False, True):
            install.install(42, self.firmware, allow_mic_gain=True, allow_idle_clock=clock)
            self.assertEqual((self.root / "idle-clock").exists(), clock)
            marker = self.root / "mic-gain"
            self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
            pin = trusted.digest(install.MODULE)
            self.assertEqual(marker.read_text(), pin)
            marker.write_text("changed")
            with self.assertRaisesRegex(RuntimeError, "changed mic-gain authorization"):
                install.remove(42)
            marker.write_text(pin)
            install.remove(42)
            self.assertFalse(self.root.exists())

    def test_gain_flag_is_an_installation_option(self):
        argv = ["install.py", "--uid", "42", "--allow-mic-gain"]
        with patch.multiple(install.sys, argv=[*argv, "--remove"], stderr=None):
            with self.assertRaises(SystemExit) as exc:
                install.main()
            self.assertEqual(exc.exception.code, 2)
        self.info["parm"] += "\nmkii_mic_gain:option"
        argv.extend(("--firmware-dir", str(self.firmware), "--stage", str(self.stage)))
        with patch.object(install.sys, "argv", argv), patch.object(install.os, "umask"):
            with patch.object(install.os, "geteuid", return_value=42):
                install.main()
        self.assertEqual((self.root / "mic-gain").read_text(), trusted.digest(self.module))
        self.assertFalse((self.root / "idle-clock").exists())

    def test_preamp_edits_require_driver_support_and_have_a_separate_pin(self):
        self.simulated_host()
        self.info["parm"] += "\nmkii_mic_gain:option"
        with self.assertRaisesRegex(RuntimeError, "missing mkii_preamp_edits"):
            install.install(42, self.firmware, allow_preamp_edits=True)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.commands, [])
        self.info["parm"] += "\nmkii_preamp_edits:option"
        install.install(42, self.firmware, allow_preamp_edits=True, allow_idle_clock=True)
        self.assertTrue((self.root / "idle-clock").exists())
        self.assertFalse((self.root / "mic-gain").exists())
        marker = self.root / "preamp-edits"
        pin = trusted.digest(install.MODULE)
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        self.assertEqual(marker.read_text(), pin)
        marker.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "changed preamp-edits authorization"):
            install.remove(42)
        marker.write_text(pin)
        install.remove(42)
        self.assertFalse(self.root.exists())

    def test_preamp_edits_cli_conflicts_and_unprivileged_stage(self):
        argv = ["install.py", "--uid", "42", "--allow-preamp-edits"]
        stage = ["--firmware-dir", str(self.firmware), "--stage", str(self.stage)]
        for invalid in (["--remove"], ["--allow-mic-gain", *stage]):
            with patch.multiple(install.sys, argv=[*argv, *invalid], stderr=None):
                with self.assertRaises(SystemExit) as exc:
                    install.main()
                self.assertEqual(exc.exception.code, 2)
        self.assertFalse(self.stage.exists())
        self.info["parm"] += "\nmkii_mic_gain:option\nmkii_preamp_edits:option"
        with patch.object(install.sys, "argv", [*argv, *stage]), \
                patch.object(install.os, "umask"), patch.object(install.os, "geteuid", return_value=42):
            install.main()
        self.assertEqual((self.root / "preamp-edits").read_text(), trusted.digest(self.module))
        self.assertFalse((self.root / "mic-gain").exists())

    def test_preamp_relays_require_matching_module_metadata_and_parameters(self):
        self.simulated_host()
        self.info["parm"] += "\nmkii_preamp_edits:option"
        with self.assertRaisesRegex(RuntimeError, "missing mkii_mic_gain"):
            install.install(42, self.firmware, allow_preamp_relays=True)
        self.info["parm"] += "\nmkii_mic_gain:option"
        for value in ("", "2", "1\n1"):
            self.info["mkii_relay_profile"] = value
            with self.assertRaisesRegex(RuntimeError, "unsupported mkii_relay_profile"):
                install.install(42, self.firmware, allow_preamp_relays=True)
            self.assertFalse(self.root.exists())
        self.assertEqual(self.commands, [])
        self.info["mkii_relay_profile"] = " 1\n"
        install.install(42, self.firmware, allow_idle_clock=True, allow_preamp_relays=True)
        self.assertTrue((self.root / "idle-clock").exists())
        self.assertFalse((self.root / "mic-gain").exists())
        self.assertFalse((self.root / "preamp-edits").exists())
        marker = self.root / "preamp-relays"
        pin = trusted.digest(install.MODULE)
        self.assertEqual(marker.read_text(), pin)
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        marker.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "changed preamp-relays authorization"):
            install.remove(42)
        marker.write_text(pin)
        install.remove(42)
        self.assertFalse(self.root.exists())

    def test_preamp_relays_cli_conflicts_and_unprivileged_stage(self):
        argv = ["install.py", "--uid", "42", "--allow-preamp-relays"]
        stage = ["--firmware-dir", str(self.firmware), "--stage", str(self.stage)]
        for invalid in (["--remove"], ["--allow-mic-gain", *stage], ["--allow-preamp-edits", *stage]):
            with patch.multiple(install.sys, argv=[*argv, *invalid], stderr=None):
                with self.assertRaises(SystemExit) as exc:
                    install.main()
                self.assertEqual(exc.exception.code, 2)
        self.assertFalse(self.stage.exists())
        self.info["parm"] += "\nmkii_mic_gain:option\nmkii_preamp_edits:option"
        with patch.object(install.sys, "argv", [*argv, *stage]), \
                patch.object(install.os, "umask"), patch.object(install.os, "geteuid", return_value=42):
            with self.assertRaisesRegex(RuntimeError, "unsupported mkii_relay_profile"):
                install.main()
            self.assertFalse(self.root.exists())
            shutil.rmtree(self.stage)
            self.info["mkii_relay_profile"] = "1"
            install.main()
        self.assertEqual((self.root / "preamp-relays").read_text(), trusted.digest(self.module))

    def test_wrong_payload_and_symlink_are_rejected(self):
        path = self.firmware / "0eb.bill"
        path.write_bytes(b"wrong")
        with self.assertRaisesRegex(RuntimeError, "digest"):
            install.write_tree(42, self.firmware, self.stage)
        self.assertFalse(self.stage.exists())
        path.unlink()
        path.symlink_to(self.module)
        with self.assertRaises(OSError):
            install.write_tree(42, self.firmware, self.stage)
        self.assertFalse(self.stage.exists())

    def test_dependencies_are_module_names_only(self):
        module = self.root / profile.MODULE.name
        self.assertEqual(trusted.check_module(module), (["snd-pcm", "snd"], None, None, None))
        for unsafe in ("--option", "dir/module", "ua-apollo", "snd,"):
            self.info["depends"] = unsafe
            with self.assertRaisesRegex(RuntimeError, "dependency"):
                trusted.check_module(module)

    def test_missing_tool_blocks_install_before_any_changes(self):
        with patch.object(trusted.Path, "is_file", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "missing tool"):
                install.install(42, self.firmware)

    def test_kernel_mismatch_or_missing_slot_parameter_undo_new_files(self):
        self.info["vermagic"] = "other"
        with self.assertRaisesRegex(RuntimeError, "kernel mismatch"):
            install.write_tree(42, self.firmware, self.stage)
        self.assertFalse(self.root.exists())
        self.assertEqual(list(self.units.iterdir()), [])
        self.info["vermagic"] = os.uname().release
        self.info["parm"] = self.info["parm"].replace("mkii_test_bdf", "missing")
        with self.assertRaisesRegex(RuntimeError, "missing driver parameters"):
            trusted.check_module(self.root / profile.MODULE.name)

    def test_existing_driver_installer_or_unit_is_never_overwritten(self):
        with patch.object(trusted, "run", return_value="some-module"):
            with self.assertRaisesRegex(RuntimeError, "auto-loadable"):
                trusted.check_conflicts()
        self.units.mkdir(parents=True)
        path = self.units / install.NAME
        path.write_text("existing")
        with patch.multiple(install, ROOT=self.root, UNIT=self.units,
                            SOCKET=self.base / "socket", FW=self.base / "firmware"), \
                patch.object(install, "check_conflicts"), patch.object(install, "trusted"), \
                patch.object(install, "check_tools"):
            with self.assertRaisesRegex(RuntimeError, "existing systemd unit"):
                install.install(42, self.firmware)
        self.assertEqual(path.read_text(), "existing")

    def test_ownership_check_rejects_non_root_or_writable_paths(self):
        with self.assertRaises(RuntimeError):
            trusted.trusted(self.module)
        self.module.chmod(0o666)
        with self.assertRaises(RuntimeError):
            trusted.trusted(self.module)

    def test_removal_requires_same_uid_unmodified_units_and_known_files(self):
        install.write_tree(42, self.firmware, self.stage)
        with patch.multiple(install, ROOT=self.root, UNIT=self.units), \
                patch.object(install, "trusted"), patch.object(install, "run") as command:
            with self.assertRaisesRegex(RuntimeError, "different service owner"):
                install.remove(43)
            unit = self.units / install.NAME
            original = unit.read_bytes()
            unit.write_bytes(b"modified")
            with self.assertRaisesRegex(RuntimeError, "modified unit"):
                install.remove(42)
            unit.write_bytes(original)
            other = self.root / "other"
            other.touch()
            with self.assertRaisesRegex(RuntimeError, "unexpected files"):
                install.remove(42)
            command.assert_not_called()
            self.assertTrue(other.is_file())
            other.unlink()
            install.remove(42)
            self.assertEqual(command.call_count, 2)
            self.assertFalse(self.root.exists())
            self.assertEqual(list(self.units.iterdir()), [])
