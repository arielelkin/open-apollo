# SPDX-License-Identifier: GPL-2.0-only
"""A synthetic Twin MkII DUO card and its cached ALSA panel records."""
import pytest

import panel_readback as panel


TEXT = """headphone_focus unset
selected_input 0
altmon_select	0
readback generation 41
direct monitor off
monitor raw 84 mute 1 dim 0 mono 1
headphone raw 44 talk 0
meter words 80004000 04000200
switches 1 pad 1 lowcut 0 phase 0 link 0
input 1 line 1 phantom 1 gain 38 hiz1 0
switches 2 pad 0 lowcut 1 phase 1 link 0
input 2 line 1 phantom 0 gain 39 hiz1 0
"""


@pytest.fixture
def source(tmp_path, monkeypatch, request):
    address = getattr(request, "param", "0000:01:00.0")
    device = tmp_path / address
    device.mkdir()
    driver = tmp_path / "ua_apollo"
    driver.mkdir()
    (device / "driver").symlink_to(driver)
    card = tmp_path / "card4"
    card.mkdir()
    (card / "device").symlink_to(device)
    bdf = tmp_path / "mkii_duplex_bdf"
    bdf.write_text(address)
    monkeypatch.setattr(panel.hardware, "PANEL_BDF", bdf)
    monkeypatch.setattr(panel, "ASOUND", tmp_path)
    monkeypatch.setattr(panel, "SOUND", tmp_path)
    (card / "mixer_state").write_text(TEXT)
    return panel.Panel(4)
