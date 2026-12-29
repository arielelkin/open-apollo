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
from plugin_twin_mkii import INPUT, SLOT, TwinMonoInsert, mono_provider
from protocol import Command
from test_native_chain_composer import Provider as Carrier, providers  # noqa: F401
from test_plugin_native import FIELD, Provider
from test_plugin_native_chain import Driver, model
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


def fixture(providers, *, record=False):
    state, _, _, original, _ = model()
    state.add_runtime_property(INPUT + '/RecordPreEffects', {'type': 'bool', 'value': not record})
    recipe = providers(1)[0].carrier
    # The shared fake carrier normally uses 0x456, outside the board table.
    recipe._arguments['render_id'] = 0x806
    fx = Effect(recipe, 'Test')
    driver = Memory()
    backend = TwinMonoInsert(original.publisher, driver, fx, render_id=0x806,
                             session_valid=lambda: True, **({'record': True} if record else {}))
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


def test_board_refusal_cannot_become_a_lease(providers):
    driver, backend, tx = fixture(providers)

    def denied(**kwargs):
        raise PermissionError(errno.EACCES, 'board denied CREATE')

    driver.create = denied
    assert not tx.load(SLOT, 'Test').committed
    assert not driver.active and not driver.memory
    assert not backend.publisher.connected


def test_mapper_identity_checked_before_provider_creation(tmp_path):
    effect = tmp_path / 'effect'
    effect.write_bytes(b'synthetic effect')
    sha = hashlib.sha256(effect.read_bytes()).hexdigest()
    entry = dict(name='Test', render_id=0x806, sha256=sha, modules=[dict(sha256=sha)])
    data = dict(schema='openapollo-profiled-runtime-bundle/1', status='pass', name='Test',
                carrier_channels=1, layout='mono', dll=dict(path=str(effect), sha256=sha),
                descriptor=dict(plugin='Test', sample_rate=48000, plugin_sha256=sha,
                                render_id=0x806, resources=entry['modules']))
    path = tmp_path / 'bundle'
    path.write_text(json.dumps(data))
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='bundle changed'):
        mono_provider(path, sha, entry, tmp_path)
    with pytest.raises(ValueError, match='selected mono'):
        mono_provider(path, pin, dict(entry, ua_xml=[dict(renderid=0x807)]), tmp_path)
    with pytest.raises(ValueError, match='resources differ'):
        mono_provider(path, pin, dict(entry, modules=[]), tmp_path)
    effect.write_bytes(b'changed')
    with pytest.raises(ValueError, match='installed effect changed'):
        mono_provider(path, pin, entry, tmp_path)
