"""Non-RT Legacy controls with synthetic metadata and socket-free native I/O."""
from dataclasses import replace
import errno
import struct

import pytest

from legacy_1176 import CONTROLS, EFFECT, RATIOS, Legacy1176
from test_plugin_native import FIELD, SLOT, Provider, model


SPEC = {'effectName': EFFECT, 'meterSources': {'meter0': {
    'vendorSpecificFloat': 45, 'calibration': [[0, 0], [1, .2], [3, 1]]}}}


class Panel(Provider):
    name = EFFECT
    remote_reads = {('floats', 45): (8, 45)}

    def initial(self, lease):
        base = super().initial(lease)
        params = []
        steps = {4: list(RATIOS), 5: ['OFF', 'GR'], 6: ['Off', 'On']}
        for i, name in enumerate((*CONTROLS, 'Meter', 'Power')):
            props = super().initial(lease).parameters[0]['properties']
            props['Name']['value'] = name
            if i in steps:
                props['StepValue'] = {'type': 'string', 'values': steps[i],
                                      'value': steps[i][2 if i == 4 else 1]}
            params.append({'id': i, 'properties': props})
        return replace(base, parameters=tuple(params))

    def plan(self, field, word):
        plan = super().plan(FIELD, word)
        if field == 'parameters/4/NormalizedValue':
            plan.values['StepValue'] = RATIOS[round(word / 25)]
        return plan


@pytest.fixture
def loaded():
    state, helper, driver, provider, backend, tx = model(provider_class=Panel)
    assert tx.load(SLOT, EFFECT).committed
    return tx, driver, Legacy1176(tx, SLOT, spec=SPEC)


@pytest.mark.parametrize('index', range(5))
def test_coalesces_to_one_native_edit_and_returns_published_value(loaded, index):
    tx, driver, controls = loaded
    for _ in range(100):
        controls.submit(index, .25)
    controls.submit(index, .75 if index == 4 else .751)
    assert controls.values()[index] == .5 and 'write' not in driver.calls
    assert controls.service() == index
    assert controls.values()[index] == .75 and driver.calls.count('write') == 1
    assert controls.service() is None
    if index == 4:
        assert tx.publisher.helper.get_value(SLOT + '/parameters/4/StepValue') == '20:1'


def test_hot_knob_cannot_starve_other_targets(loaded):
    tx, driver, controls = loaded
    for i in range(5):
        controls.submit(i, .5)
    for i in range(5):
        controls.submit(0, .5)
        assert controls.service() == i
    assert 'write' not in driver.calls


def test_rejects_bad_targets_and_recycled_handles(loaded):
    tx, driver, controls = loaded
    for i, v in [(True, .5), (5, .5), (-1, 0), (0, True), (1, float('nan')), (2, 1.01)]:
        with pytest.raises(ValueError):
            controls.submit(i, v)
    controls.submit(0, .7)
    assert tx.unload(SLOT).committed and tx.load(SLOT, EFFECT).committed
    with pytest.raises(RuntimeError):
        controls.service()
    assert 'write' not in driver.calls


def test_failed_edit_discards_later_changes(loaded):
    tx, driver, controls = loaded
    controls.submit(0, .75)
    controls.submit(1, .75)
    def refused(*args, **kwargs):
        raise OSError(errno.EBUSY, 'synthetic read refusal')

    driver.service = refused
    with pytest.raises(RuntimeError):
        controls.service()
    assert 'write' not in driver.calls
    assert tx.publisher.state.get_value(SLOT + '/' + FIELD) == .5
    assert controls.service() is None


def test_meter_requires_fresh_gr_read_and_installed_curve(loaded):
    tx, driver, controls = loaded
    def read(instance, *, read):
        assert read == (8, 45, 1)
        return (struct.unpack('<I', struct.pack('<f', next(samples)))[0],)

    samples = iter((2, 4, float('nan')))
    driver.service = read
    assert Legacy1176(tx, SLOT).meter() is None
    assert controls.meter() == pytest.approx(.6)
    assert controls.meter() == 1
    assert controls.meter() is None
    assert controls.meter() is None  # failed fresh read, never reuse the last sample
    with pytest.raises(ValueError):
        Legacy1176(tx, SLOT, spec=dict(SPEC, effectName='another effect'))


@pytest.mark.parametrize('param, value', [(5, 'OFF'), (6, 'Off')])
def test_meter_skips_other_modes_and_power_off(loaded, param, value):
    tx, driver, controls = loaded
    tx.publisher.state.get_prop_dict(f'{SLOT}/parameters/{param}/StepValue')['value'] = value
    before = list(driver.calls)
    assert controls.meter_raw() is None
    assert driver.calls == before


def test_unexpected_error_drops_pending_controls(loaded, monkeypatch):
    tx, driver, controls = loaded
    controls.submit(1, .2)
    controls.submit(2, .4)

    def interrupted(*args):
        raise OSError('synthetic fault')

    monkeypatch.setattr(tx, 'control', interrupted)
    with pytest.raises(OSError):
        controls.service()
    assert controls.service() is None


def test_repeated_rounded_value_and_external_edit(loaded):
    tx, driver, controls = loaded
    for _ in range(2):
        controls.submit(0, .751)
        assert controls.service() == 0
    assert driver.calls.count('write') == 1
    assert tx.control(SLOT, FIELD, .4).committed
    controls.submit(0, .751)
    assert controls.service() == 0
    assert controls.values()[0] == .75 and driver.calls.count('write') == 3


def test_unconfirmed_write_and_restore_quarantine_controls(loaded):
    tx, driver, controls = loaded
    original = driver.service

    def service(native, *, writes=(), read=None):
        if writes:
            driver.mismatch = True
        return original(native, writes=writes, read=read)

    driver.service = service
    controls.submit(0, .75)
    controls.submit(1, .2)
    with pytest.raises(RuntimeError):
        controls.service()
    assert tx.quarantined
    calls = list(driver.calls)
    with pytest.raises(RuntimeError):
        controls.service()
    assert driver.calls == calls
