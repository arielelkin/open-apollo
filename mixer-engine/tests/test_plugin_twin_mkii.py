"""The Twin profile uses the normal composer and transaction coordinator."""
import copy
from dataclasses import replace
import errno
import hashlib
import json

import pytest

from native_chain_composer import _shadow
from plugin_test_support import MemoryWriter
from plugin_transactions import Outcome, PluginTransactions
from plugin_twin_mkii import (INPUT, SLOT, VIRTUAL_INPUT, VIRTUAL_SLOT,
                              TwinMonoInsert, mono_provider)
from protocol import Command
from test_native_chain_composer import Provider as Carrier, providers  # noqa: F401
from test_plugin_native import FIELD, Provider
from test_plugin_native_chain import Driver, model, virtual_model
from ua_mixer_daemon import MixerClient, MixerDaemon


class Effect(Provider, Carrier):
    slot = SLOT
    descriptor_latency_samples = 31
    current_values = None

    def __deepcopy__(self, memo):
        return copy.copy(self)

    def observations(self):
        return ((10, 5, (self.word,)),)

    def plan(self, field, word):
        return replace(super().plan(field, word), writes=(0x00140004, 10 << 24 | 5, 0, word),
                       observations=((10, 5, (word,)),))


class Memory(Driver):
    """Emulate the shared composer's sparse writes as well as singletons."""

    def service(self, native, *, writes=(), read=None):
        if not writes:
            return super().service(native, read=read)
        self.check('service')
        self.memory[native.handle].update(_shadow(writes))
        self.calls.append(('write', native.handle, tuple(writes)))


def fixture(providers, *, record=False, virtual=False, render_id=2054):
    if virtual:
        state, _, original, _ = virtual_model()
    else:
        state, _, _, original, _ = model()
    source = VIRTUAL_INPUT if virtual else INPUT
    state.add_runtime_property(source + '/RecordPreEffects', {'type': 'bool', 'value': not record})
    recipe = providers(1, 14 if virtual else 0)[0].carrier
    # The shared fake carrier normally uses 0x456, outside the board table.
    recipe._arguments['render_id'] = render_id
    fx = Effect(recipe, 'Test')
    if virtual:
        fx.slot = VIRTUAL_SLOT
    driver = Memory()
    backend = TwinMonoInsert(original.publisher, driver, fx, render_id=render_id,
                             session_valid=lambda: True, virtual=virtual, record=record)
    return driver, backend, PluginTransactions(original.publisher, backend)


@pytest.mark.parametrize('record', [False, True])
def test_staged_chain_and_reload(providers, record):
    driver, backend, tx = fixture(providers, record=record)
    for _ in range(2):
        driver.calls.clear()
        assert tx.load(SLOT, 'Test').committed
        handle, = driver.active
        words = driver.memory[handle]
        assert driver.calls[0] == ('create', handle, True, True)
        start = driver.calls.index(('start', handle))
        for calls in (driver.calls[:start], driver.calls[start+1:]):
            assert ('read', handle, (1, 4, 1)) in calls
            assert ('read', handle, (10, 4, 1)) in calls
        assert (words.get((1, 4), 0), words[10, 4] & 4) == ((0, 4) if record else (4, 0))
        assert words[1, 16] == (169 if record else 200)
        assert words[1, 8] == 0
        assert not tx.load(SLOT, 'Test').committed
        assert backend.set_record_tap(0, record).status is Outcome.FAILED
        assert tx.control(SLOT, FIELD, .73).committed
        assert words[10, 5] == 73
        assert tx.unload(SLOT).committed
        assert not driver.active and not driver.memory


@pytest.mark.parametrize('record', [False, True])
def test_console_insert_keeps_session_tap(providers, record):
    driver, backend, tx = fixture(providers, record=record)
    state, helper = backend.publisher.state, backend.publisher.helper
    for i, name in enumerate(('Test', 'No provider')):
        state.add_runtime_property(f'/plugins/{i}/Name', {'type': 'string', 'value': name})
    daemon = MixerDaemon(state, None, helper_tree=helper, plugin_transactions=tx, plugin_hosting=True)
    assert state.get_value('/NativePluginHosting') is True
    assert state.get_value('/NativeMonoOnly') is True
    assert state.get_value('/plugins/0/NativeLoadSupported') is True
    assert state.get_value('/plugins/0/NativeMonoSlots') == SLOT
    assert state.get_value('/plugins/0/NativeStereoSlots') == ''
    assert state.get_value('/plugins/1/NativeLoadSupported') is False
    # Publishing a loader is independent from board authorization.
    assert state.get_value('/plugins/0/Authorized') is None
    writer = MemoryWriter()
    client = MixerClient(None, writer)

    def send(path, value):
        writer.frames.clear()
        daemon._handle_set(client, Command('set', path, value, raw_params={'func_id': '1'}))
        return [json.loads(frame.rstrip(b'\0')) for frame in writer.frames]

    def accepted(path, value):
        reply, = send(path, value)
        assert reply == {'path': path, 'data': value, 'parameters': {'func_id': 1}}

    name = SLOT + '/EffectName/value'
    accepted(name, 'Test')
    handle, = driver.active
    assert state.get_value(SLOT + '/EffectName') == 'Test'
    accepted(SLOT + '/' + FIELD + '/value', 0.73)
    assert driver.memory[handle][10, 5] == 73
    assert state.get_value(SLOT + '/' + FIELD) == 0.73
    assert helper.get_value(SLOT + '/parameters/0/StringValue') == '73'

    # This synthetic provider has no bypass plan. Preserve the published Power.
    before = list(driver.calls)
    power = SLOT + '/Power/value'
    error, = send(power, False)
    assert error['path'] == power and error['error'] == 'openapollo.plugin_transaction_failed'
    assert state.get_value(power) is helper.get_value(SLOT + '/Power') is True
    assert driver.calls == before

    tap = INPUT + '/RecordPreEffects/value'
    error, correction = send(tap, record)
    assert error['path'] == tap and error['error'] == 'openapollo.plugin_transaction_failed'
    assert correction == {'path': tap, 'data': not record}
    assert state.get_value(tap) is (not record)
    assert driver.calls == before

    accepted(name, '')
    assert state.get_value(SLOT + '/EffectInstance') == 0
    assert not driver.active and not driver.memory


@pytest.mark.parametrize('fault', ['render', 'route', 'overload', 'oversize'])
def test_reject_before_create(providers, fault):
    driver, backend, tx = fixture(providers)
    if fault == 'render':
        backend.render_id += 1
    elif fault == 'route':
        backend.publisher.state.set_value(INPUT + '/RecordPreEffects', False)
    elif fault == 'overload':
        next(iter(backend.providers.values())).descriptor_latency_samples = 201
    else:
        compose = backend.composer

        def huge(*args, **kwargs):
            chain = compose(*args, **kwargs)
            chain.arguments['commands'] *= 24
            return chain

        backend.composer = huge
    assert not tx.load(SLOT, 'Test').committed
    assert not driver.calls


def test_unconfirmed_tap_never_publishes(providers):
    driver, backend, tx = fixture(providers)
    start = driver.start

    def change_tap(native):
        start(native)
        driver.memory[native.handle][1, 4] = 0

    driver.start = change_tap
    assert not tx.load(SLOT, 'Test').committed
    assert any(call[0] == 'start' for call in driver.calls)
    assert not driver.active and not driver.memory
    assert backend.publisher.state.get_value(SLOT + '/EffectName') == ''


def test_recycled_handle_does_not_inherit_moving_words(providers):
    driver, backend, tx = fixture(providers)
    assert tx.load(SLOT, 'Test').committed
    handle, = driver.active
    backend._dynamic[handle].add((10, 5))
    assert tx.unload(SLOT).committed
    driver.sequence = handle - 1
    create = driver.create

    def stale(**args):
        native = create(**args)
        driver.memory[native.handle][10, 5] += 1
        return native

    driver.create = stale
    driver.calls.clear()
    assert not tx.load(SLOT, 'Test').committed
    assert not any(call[0] == 'start' for call in driver.calls)
    assert not driver.memory


@pytest.mark.parametrize('virtual', [False, True])
def test_board_refusal_cannot_become_a_lease(providers, virtual):
    driver, backend, tx = fixture(providers, virtual=virtual, record=virtual)

    def denied(**kwargs):
        raise PermissionError(errno.EACCES, 'board denied CREATE')

    driver.create = denied
    assert not tx.load(VIRTUAL_SLOT if virtual else SLOT, 'Test').committed
    assert not driver.active and not driver.memory
    assert not backend.publisher.connected


@pytest.mark.parametrize('render_id', [2054, 2067])
def test_mapper_identity_checked_before_provider_creation(tmp_path, monkeypatch, render_id):
    effect = tmp_path / 'effect'
    effect.write_bytes(b'synthetic effect')
    sha = hashlib.sha256(effect.read_bytes()).hexdigest()
    entry = dict(name='Test', render_id=render_id, sha256=sha, modules=[dict(sha256=sha)])
    data = dict(schema='openapollo-profiled-runtime-bundle/1', status='pass', name='Test',
                carrier_channels=1, layout='mono', dll=dict(path=str(effect), sha256=sha),
                descriptor=dict(plugin='Test', sample_rate=48000, plugin_sha256=sha,
                                render_id=render_id, resources=entry['modules']))
    path = tmp_path / 'bundle'
    path.write_text(json.dumps(data))
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='bundle changed'):
        mono_provider(path, sha, entry, tmp_path)
    with pytest.raises(ValueError, match='selected mono'):
        mono_provider(path, pin, dict(entry, ua_xml=[dict(renderid=0x807)]), tmp_path)
    with pytest.raises(ValueError, match='resources differ'):
        mono_provider(path, pin, dict(entry, modules=[]), tmp_path)
    with pytest.raises(ValueError, match='Virtual 1'):
        mono_provider(path, pin, dict(entry, render_id=2068), tmp_path, virtual=True)
    monkeypatch.setattr('plugin_twin_mkii.ProfiledCarrierProvider',
                        lambda bundle, index, **kwargs: index)
    assert mono_provider(path, pin, entry, tmp_path) == 0
    assert mono_provider(path, pin, entry, tmp_path, virtual=True) == 14
    effect.write_bytes(b'changed')
    with pytest.raises(ValueError, match='installed effect changed'):
        mono_provider(path, pin, entry, tmp_path)


@pytest.mark.parametrize('render_id', [2054, 2067])
def test_virtual_wet_chain_and_reload(providers, render_id):
    driver, backend, tx = fixture(providers, record=True, virtual=True, render_id=render_id)
    state = backend.publisher.state
    assert not tx.load(SLOT, 'Test').committed
    assert not driver.calls
    for _ in range(2):
        driver.calls.clear()
        assert tx.load(VIRTUAL_SLOT, 'Test').committed
        handle, = driver.active
        words = driver.memory[handle]
        assert driver.pairs[-1] == (24, 32)
        assert driver.calls[0] == ('create', handle, True, True)
        start = driver.calls.index(('start', handle))
        for calls in (driver.calls[:start], driver.calls[start+1:]):
            for word in ((0, 7), (1, 4), (6, 4)):
                assert ('read', handle, (*word, 1)) in calls
        assert words[0, 7] == 0x83e and words[0, 9] == render_id
        assert words.get((1, 4), 0) == 0 and words[6, 4] & 4
        assert (words[1, 8], words[1, 16]) == (0, 169)
        assert backend.set_record_tap(14, True).status is Outcome.FAILED
        before = words.copy()
        assert tx.control(VIRTUAL_SLOT, FIELD, .73).committed
        assert words == {**before, (6, 5): 73}
        assert state.get_value(SLOT + '/EffectName') == ''
        assert tx.unload(VIRTUAL_SLOT).committed
        assert not driver.active and not driver.memory


@pytest.mark.parametrize('virtual,record,render', [
    (True, False, 2054), (True, False, 2067), (True, True, 2068), (False, True, 2054), (1, True, 2054)])
def test_virtual_provider_requires_explicit_wet_legacy_session(providers, virtual, record, render):
    driver, backend, _ = fixture(providers, record=True, virtual=True)
    provider, = backend.providers.values()
    with pytest.raises(ValueError):
        TwinMonoInsert(backend.publisher, driver, provider, session_valid=lambda: True,
                       virtual=virtual, record=record, render_id=render)
    assert not driver.calls


@pytest.mark.parametrize('setting', ['Stereo', 'RecordPreEffects'])
def test_virtual_route_mismatch_refused_before_create(providers, setting):
    driver, backend, tx = fixture(providers, record=True, virtual=True)
    backend.publisher.state.set_value(VIRTUAL_INPUT + '/' + setting, True)
    assert not tx.load(VIRTUAL_SLOT, 'Test').committed
    assert not driver.calls


@pytest.mark.parametrize('word', [(0, 1), (0, 7), (1, 4), (6, 4)])
def test_virtual_route_mismatch_at_start_never_publishes(providers, word):
    driver, backend, tx = fixture(providers, record=True, virtual=True)
    start = driver.start

    def change_route(native):
        start(native)
        words = driver.memory[native.handle]
        words[word] = words.get(word, 0) ^ 4

    driver.start = change_route
    result = tx.load(VIRTUAL_SLOT, 'Test')
    assert not result.committed and not result.quarantined
    assert_virtual_rollback(driver)
    assert backend.publisher.state.get_value(VIRTUAL_SLOT + '/EffectName') == ''


def assert_virtual_rollback(driver):
    handle = driver.calls[0][1]
    start = driver.calls.index(('start', handle))
    assert all(call[0] == 'read' for call in driver.calls[start + 1:-1])
    assert driver.calls[-1] == ('destroy', handle)
    assert not driver.active and not driver.memory


@pytest.mark.parametrize('fault', ['refused', 'io', 'session'])
def test_virtual_exception_after_start_retires_or_quarantines(providers, fault):
    driver, backend, tx = fixture(providers, record=True, virtual=True)
    service = driver.service

    def fail_live_read(native, *, writes=(), read=None):
        if native.handle in driver.active and read and fault != 'session':
            raise OSError(errno.EBUSY if fault == 'refused' else errno.EIO, 'read failed')
        return service(native, writes=writes, read=read)

    driver.service = fail_live_read
    backend.session_valid = lambda: fault != 'session' or not driver.active
    result = tx.load(VIRTUAL_SLOT, 'Test')
    assert not result.committed
    assert backend.publisher.state.get_value(VIRTUAL_SLOT + '/EffectName') == ''
    if fault == 'refused':
        assert not result.quarantined
        assert_virtual_rollback(driver)
    else:
        # Invalidation fences DESTROY too. Retain the unresolved lease and
        # refuse further transactions until the owner closes the session.
        assert result.quarantined and tx.quarantined and not driver.valid
        prepared, = tx.unresolved
        handle, = driver.active
        assert prepared.token.candidate.native.handle == handle
        start = driver.calls.index(('start', handle))
        assert all(call[0] == 'read' for call in driver.calls[start + 1:])
        before = list(driver.calls)
        assert tx.load(VIRTUAL_SLOT, 'Test').quarantined
        assert driver.calls == before


def test_long_bx20_compensation_is_only_available_to_rehearsal(providers):
    from tools.build_virtual import Rehearsal, offline_session

    recipe = providers(1, 14)[0].carrier
    recipe._arguments['render_id'] = 2181
    fx = Effect(recipe, 'Test')
    fx.slot = VIRTUAL_SLOT
    fx.descriptor_latency_samples = 974
    with pytest.raises(ValueError, match='Virtual 1'):
        offline_session(fx, 2181, TwinMonoInsert)
    with pytest.raises(ValueError, match='offline transcript'):
        Rehearsal(None, Memory(), fx, render_id=2181)
    _, driver, tx, confirm = offline_session(fx, 2181, Rehearsal)
    assert driver.memory[1, 5] == 2048
    assert driver.memory[1, 8] == 0
    assert driver.memory[1, 16] == 26
    assert driver.memory[0, 9] == 2181
    confirm(tx.unload(VIRTUAL_SLOT))
    assert driver.instance is None
