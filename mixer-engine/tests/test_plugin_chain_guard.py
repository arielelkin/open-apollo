"""Guarded EffectName over real daemon dispatch with synthetic chains only."""
import asyncio
import json
import re
from unittest.mock import Mock

import pytest

from plugin_test_support import MemoryWriter
from test_plugin_native_chain import model, slot, FIELD
from ua_mixer_daemon import MixerClient, MixerDaemon
from ws_protocol import parse_ws_command
from ws_server import WsServer


INPUT = '/devices/0/inputs/2'
ID = INPUT + '/NativeChainId'
PATH = slot(0) + '/EffectName/value'
LOAD = slot(0) + '/PluginLoadId'
STALE = 'openapollo.stale_chain'


def fixture(maximum=4, *, pending=False):
    state, helper, driver, backend, tx = model(maximum)
    def prop(path, value):
        kind = {bool: 'bool', int: 'int', str: 'string'}[type(value)]
        state.add_runtime_property(path, {'type': kind, 'value': value})

    for first in range(4):
        prop(f'/devices/0/inputs/{first}/Active', True)
        prop(f'/devices/0/inputs/{first}/RecordPreEffects', True)
    prop('/SampleRate', 48000)
    prop('/devices/0/DeviceOnline', True)
    for i, name in enumerate(('first', 'second')):
        prop(f'/plugins/{i}/Name', name)
        prop(f'/plugins/{i}/Authorized', True)
    daemon = MixerDaemon(state, None, helper_tree=helper, plugin_hosting=pending,
                         plugin_transactions=None if pending else tx)
    if pending:
        daemon._native_attach = lambda: (backend, tx)
        daemon._publish_native_capabilities()
    return state, helper, driver, backend, tx, daemon, MixerClient(None, MemoryWriter())


def answer(client):
    return json.loads(client.writer.frames[-1].rstrip(b'\0'))


def edit(daemon, client, token, name='first', path=PATH):
    daemon._dispatch(client, f'set {path}?if_chain={token}&func_id=17 "{name}"')
    msg = answer(client)
    assert msg['parameters']['func_id'] == 17
    return msg.get('error')


def replace(token, load, name='second', path=PATH):
    return f'set {path}?if_chain={token}&if_plugin={load}&func_id=18 "{name}"'


def test_replace_requires_exact_slot_load_and_both_capabilities_before_prepare():
    s, h, driver, backend, tx, d, client = fixture()
    assert edit(d, client, s.get_value(ID)) is None
    old, load = s.get_value(ID), s.get_value(LOAD)
    assert edit(d, client, old, path=slot(1) + '/EffectName') is None
    current, other = s.get_value(ID), s.get_value(slot(1) + '/PluginLoadId')
    backend.prepare = Mock()
    before = list(driver.calls)
    d._dispatch(client, f'set {PATH}?if_plugin={load}&func_id=17 "second"')
    assert answer(client)['error'] == 'openapollo.stale_plugin'
    assert edit(d, client, current, 'second') == STALE
    d._dispatch_cmd(client, d._parse_ubjson_command(dict(
        cmd='set', url=f'{PATH}?if_chain={current}&if_plugin={load}',
        parameters=dict(if_plugin=load), data='second')))
    assert answer(client)['error'] == STALE
    for request in (
        replace(old, load), replace(current, other), replace(current, load, 'first'),
        replace(current, load, ''), replace(current, load, 'unknown'),
        replace(current, load, path=slot(2) + '/EffectName/value'),
        replace(current, load, path=PATH.removesuffix('/value')),
        replace(current, load, path=PATH.replace('/effects/', '//effects/')),
        replace(current, load, path=slot(0) + '/' + FIELD + '/value'),
        replace(current, load + '&if_plugin=' + load),
    ):
        d._dispatch(client, request)
        assert answer(client)['error'] == STALE
    for prop in ('/NativeReplacementSupported', '/plugins/1/Authorized', '/plugins/1/NativeLoadSupported'):
        s.get_prop_dict(prop)['value'] = False
        d._dispatch(client, replace(current, load))
        assert answer(client)['error'] == STALE
        s.get_prop_dict(prop)['value'] = True
    backend.replacement = False
    d._dispatch(client, replace(current, load))
    assert answer(client)['error'] == STALE
    backend.replacement = True
    h._resolve(slot(0))['properties']['PluginLoadId']['value'] = other
    d._dispatch(client, replace(current, load))
    assert answer(client)['error'] == STALE
    backend.prepare.assert_not_called()
    assert driver.calls == before and s.get_value(ID) == current


def test_replace_refusal_preserves_ids_and_original_load_then_rotates_both_on_commit():
    s, h, driver, backend, tx, d, client = fixture(maximum=1)
    assert edit(d, client, s.get_value(ID)) is None
    before, load = s.get_value(ID), s.get_value(LOAD)
    prior = backend._leases[slot(0)]
    driver.mismatch = True
    d._dispatch(client, replace(before, load))
    assert answer(client)['error'] == 'openapollo.plugin_transaction_failed'
    assert not tx.quarantined and backend._leases[slot(0)] is prior
    assert set(driver.memory) == driver.active == {prior.native.handle}
    assert s.get_value(ID) == before and s.get_value(LOAD) == h.get_value(LOAD) == load
    assert s.get_value(PATH) == h.get_value(PATH) == 'first'
    driver.mismatch = False
    d._dispatch(client, replace(before, load))
    assert answer(client) == dict(path=PATH, data='second',
                                  parameters=dict(if_chain=before, if_plugin=load, func_id=18))
    assert s.get_value(PATH) == h.get_value(PATH) == 'second'
    assert s.get_value(ID) and s.get_value(ID) != before
    assert s.get_value(LOAD) and s.get_value(LOAD) == h.get_value(LOAD) != load
    assert set(driver.memory) == driver.active and len(driver.active) == 1
    d._dispatch(client, replace(s.get_value(ID), load, 'first'))
    assert answer(client)['error'] == STALE


def test_worker_rechecks_replace_and_fences_other_clients_queued_edits():
    s, h, driver, backend, tx, d, a = fixture()
    b = MixerClient(None, MemoryWriter())
    assert edit(d, a, s.get_value(ID)) is None
    assert edit(d, a, s.get_value(ID), path=slot(1) + '/EffectName') is None
    request = replace(s.get_value(ID), s.get_value(LOAD))
    neighbor = s.get_value(slot(1) + '/PluginLoadId')
    before = list(driver.calls)

    async def drain():
        while d._native_busy:
            await asyncio.sleep(.001)

    async def race():
        d._dispatch(a, request)
        assert d._native_busy
        s.get_prop_dict('/NativeReplacementSupported')['value'] = False
        await drain()
        assert answer(a)['error'] == STALE and driver.calls == before
        s.get_prop_dict('/NativeReplacementSupported')['value'] = True
        d._dispatch(a, request)
        assert d._native_busy
        d._dispatch(b, request)
        d._dispatch(b, f'set {slot(0)}/{FIELD}?if_plugin={s.get_value(LOAD)}&func_id=19 0.6')
        d._dispatch(b, f'set {slot(1)}/{FIELD}?if_plugin={neighbor}&func_id=20 0.7')
        await drain()
        assert answer(a)['data'] == 'second'
        replies = [json.loads(frame.rstrip(b'\0')) for frame in b.writer.frames]
        assert [r.get('error') for r in replies] == [STALE, 'openapollo.stale_plugin', None]
        assert s.get_value(slot(0) + '/' + FIELD) == .5
        assert s.get_value(slot(1) + '/' + FIELD) == .7
        assert s.get_value(slot(1) + '/PluginLoadId') == neighbor

    try:
        asyncio.run(asyncio.wait_for(race(), 5))
    finally:
        if d._native_executor:
            d._native_executor.shutdown()


@pytest.mark.parametrize('path', [
    '/Snapshot', '/Snapshot/value', '//Snapshot//values',
    INPUT + '/RecordPreEffects/values', INPUT + '//RecordPreEffects/value',
    INPUT.lstrip('/') + '/RecordPreEffects', INPUT + '/RecordPreEffects/',
])
def test_native_recall_and_aliases_cannot_move_a_tap_without_its_transaction(path):
    s, _, driver, _, _, daemon, client = fixture()
    s.add_runtime_property('/Snapshot', {'type': 'string', 'value': ''})
    assert edit(daemon, client, s.get_value(ID)) is None
    tap = INPUT + '/RecordPreEffects/value'
    assert daemon.commands._snapshot_values()[tap] is True
    daemon.commands._snapshots = lambda: {'snapshots': {'wet': {'values': {tap: False}}}}
    token, before = s.get_value(ID), list(driver.calls)
    value = '"wet"' if 'Snapshot' in path else 'false'
    daemon._dispatch(client, f'set {path}?func_id=17 {value}')
    assert answer(client)['error'] == 'openapollo.native_operation_unsupported'
    assert s.get_value(tap) is True and s.get_value('/Snapshot') == ''
    assert s.get_value(ID) == token and driver.calls == before


@pytest.mark.parametrize('path', [
    '//NativePluginHosting', '/NativeChainSupported/value',
    '/plugins/0/NativeLoadSupported/values', '/InputDelayCompWarning/values',
    '/devices/0/DeviceOnline/value',
])
def test_native_capabilities_remain_owner_published_on_both_transports(path):
    s, _, driver, _, _, daemon, client = fixture()
    ws = WsServer(s, None, commands=daemon.commands, allow_change=daemon.ws_allows_change)
    assert edit(daemon, client, s.get_value(ID)) is None
    before = s.get_value(ID), s.get_value(path), list(driver.calls), dict(s._dirty)
    daemon._dispatch(client, f'set {path}?func_id=17 false')
    assert answer(client)['error'] == 'openapollo.read_only'
    reply = ws._dispatch(client, parse_ws_command(f'set {path} false'))
    assert json.loads(reply[0])['error'] == 'openapollo.native_operation_unsupported'
    assert before == (s.get_value(ID), s.get_value(path), driver.calls, s._dirty)


def test_state_only_transport_respects_current_native_ownership():
    s, _, driver, _, _, daemon, client = fixture()
    s.add_runtime_property(INPUT + '/Mute', {'type': 'bool', 'value': False})
    tap = INPUT + '/RecordPreEffects'
    ws = WsServer(s, None, commands=daemon.commands, allow_change=daemon.ws_allows_change)
    assert edit(daemon, client, s.get_value(ID)) is None
    token, before = s.get_value(ID), list(driver.calls)
    for msg in (f'set {tap} false', f'set {tap}/values false', 'set /Snapshot "wet"',
                f'set {PATH} ""', 'post /NewSession {}'):
        reply = ws._dispatch(client, parse_ws_command(msg))
        assert json.loads(reply[0])['error'] == 'openapollo.native_operation_unsupported'
    assert s.get_value(tap) is True and s.get_value(ID) == token and driver.calls == before
    ws._dispatch(client, parse_ws_command(f'set {INPUT}/Mute/value true'))
    assert s.get_value(INPUT + '/Mute') is True
    assert edit(daemon, client, token, '') is None
    daemon._native_plugin_backend = None
    ws._dispatch(client, parse_ws_command(f'set {tap} false'))
    assert s.get_value(tap) is False


def test_ambiguous_chain_titles_are_unavailable_until_catalogue_is_unique():
    s, _, driver, _, _, daemon, client = fixture()
    s.add_runtime_property('/plugins/2/Name', {'type': 'string', 'value': 'first'})
    daemon._publish_native_capabilities()
    assert edit(daemon, client, s.get_value(ID)) == STALE
    for i in (0, 2):
        assert s.get_value(f'/plugins/{i}/NativeLoadSupported') is False
        assert 'name' in s.get_value(f'/plugins/{i}/NativeLoadHint')
    assert s.get_value('/plugins/1/NativeLoadSupported') is True
    assert not driver.calls
    s.add_runtime_property('/plugins/2/Name', {'type': 'string', 'value': 'other'})
    daemon._publish_native_capabilities()
    assert edit(daemon, client, s.get_value(ID)) is None


def test_guarded_add_remove_preserves_survivor_and_excludes_runtime_ids():
    s, h, driver, backend, tx, d, client = fixture(maximum=1)
    token = s.get_value(ID)
    assert re.fullmatch('[a-f0-9]{32}', token) and s.is_readonly(ID)
    assert edit(d, client, token, '') == STALE
    assert edit(d, client, token) is None
    load = s.get_value(slot(0) + '/PluginLoadId')
    current = s.get_value(ID)
    before = list(driver.calls)
    assert current != token and edit(d, client, current, 'second') == STALE
    assert edit(d, client, current, '', slot(0, 0) + '/EffectName') == STALE
    assert edit(d, client, s.get_value('/devices/0/inputs/0/NativeChainId'),
                'second', slot(0, 0) + '/EffectName') == STALE
    assert driver.calls == before
    d._dispatch(client, f'set {slot(0)}/{FIELD}?if_plugin={load}&func_id=12 0.73')
    assert s.get_value(ID) == current
    assert edit(d, client, current, 'second', slot(2) + '/EffectName') is None
    assert edit(d, client, current, '') == STALE
    assert edit(d, client, s.get_value(ID), '', slot(2) + '/EffectName') is None
    assert s.get_value(slot(0) + '/PluginLoadId') == load
    assert s.get_value(slot(0) + '/' + FIELD) == .73
    h._resolve(slot(0))['properties']['PluginLoadId']['value'] = '0' * 32
    before = list(driver.calls)
    assert edit(d, client, s.get_value(ID), '') == STALE and driver.calls == before
    h._resolve(slot(0))['properties']['PluginLoadId']['value'] = load
    assert edit(d, client, s.get_value(ID), '') is None and not driver.active
    assert ID + '/value' not in s._dirty and ID not in d.console.history.snapshot()
    assert ID + '/value' not in d.commands._snapshot_values()
    assert b'NativeChainId' not in d.console.sessions.xml_bytes()


@pytest.mark.parametrize('path,value', [
    ('/NativePluginHosting', False), ('/NativeChainSupported', False),
    ('/devices/0/DeviceOnline', False), ('/SampleRate', 44100),
    ('/plugins/0/NativeMonoSlots', ''), ('/plugins/0/Authorized', False),
    ('/plugins/0/NativeLoadSupported', False), ('/plugins/0/NativeLoadSlots', ''),
    ('/plugins/0/NativeSampleRate', 96000), (slot(0) + '/Status', 'Loading'),
    (slot(0) + '/EffectName', 'other'), (slot(0) + '/EffectInstance', False),
    (INPUT + '/Active', False), (INPUT + '/Stereo', True), (INPUT + '/RecordPreEffects', False),
])
def test_preflight_even_when_a_tree_change_was_not_notified(path, value):
    s, h, driver, backend, tx, d, client = fixture()
    token = s.get_value(ID)
    s.get_prop_dict(path)['value'] = value
    backend.prepare = Mock()
    assert edit(d, client, token) == STALE
    backend.prepare.assert_not_called()
    assert not driver.calls


def test_link_and_policy_invalidate_even_after_return_to_same_state():
    s, h, driver, backend, tx, d, client = fixture()
    mono = s.get_value(ID)
    for pre in (False, True):
        s.set_value(INPUT + '/RecordPreEffects', pre)
    assert s.get_value(ID) != mono and edit(d, client, mono) == STALE
    s.set_value(INPUT + '/Stereo', True)
    assert s.get_value(ID) == ''
    s.set_value('/devices/0/inputs/3/Stereo', True)
    s.set_value('/devices/0/inputs/3/Active', False)
    linked = s.get_value(ID)
    assert linked and edit(d, client, linked, path=slot(0, 3) + '/EffectName') == STALE
    assert not driver.calls and edit(d, client, linked) is None
    assert set(backend._chains) == {(2, 3)}


def test_malformed_conditions_and_unsupported_transports_never_fall_back():
    s, h, driver, backend, tx, d, client = fixture()
    token = s.get_value(ID)
    for condition in ('if_chain', 'if_chain=bad', 'if_chains=abc',
                      f'if_chain={token}&if_chain={token}', f'if_chain={token}&if_plugin={token}'):
        d._dispatch(client, f'set {PATH}?{condition}&func_id=1 "first"')
        assert answer(client)['error'] == STALE
    for target in ('/Sleep', '/devices/0/inputs/2/RecordPreEffects',
                   PATH.replace('/devices/0/', '/devices/1/'), PATH.replace('/effects/', '/preamps/0/effects/')):
        assert edit(d, client, token, path=target) == STALE
    for guard in (token, None):
        d._dispatch_cmd(client, d._parse_ubjson_command(dict(
            cmd='set', url=f'{PATH}?if_chain={token}', parameters=dict(if_chain=guard), data='first')))
        assert answer(client)['error'] == STALE
    ws = WsServer(s, None)
    cmd = parse_ws_command(f'set {PATH}?if_chain={token} "first"')
    assert json.loads(ws._handle_set(client, cmd)[0])['error'] == STALE
    assert not driver.calls and not s._dirty
    s.get_prop_dict(PATH)['readonly'] = True
    assert edit(d, client, token) == STALE and not driver.calls


def test_inline_rechecks_at_transaction_admission_and_preserves_known_rollback():
    s, h, driver, backend, tx, d, client = fixture()
    token = s.get_value(ID)
    def change_policy(check):
        s.set_value(INPUT + '/RecordPreEffects', False)
        return check()
    tx.publish_on = change_policy
    assert edit(d, client, token) == STALE and not driver.calls
    tx.publish_on = lambda check: check()
    token = s.get_value(ID)
    driver.mismatch = True
    assert edit(d, client, token) and s.get_value(ID) == token and not tx.quarantined
    driver.mismatch = False
    assert edit(d, client, token) is None
    driver.fail = 'destroy'
    assert edit(d, client, s.get_value(ID), 'second', slot(1) + '/EffectName')
    assert s.get_value(slot(1) + '/EffectName') == 'second'
    assert tx.quarantined and s.get_value(ID) == '' and s.get_value('/NativePluginHosting') is False


@pytest.mark.parametrize('worker', [False, True])
def test_replacement_publishes_chain_id_after_both_views_before_reply(worker):
    s, h, driver, backend, tx, d, client = fixture()
    assert edit(d, client, s.get_value(ID)) is None
    old = s.get_value(ID)
    instance = slot(0) + '/EffectInstance/value'
    events = []
    client.writer.frames.clear()

    def observe(path, value):
        if path == PATH:
            # Even a synchronous refresh inside the burst must wait.
            d._refresh_chain_ids()
            events.append((value, d._chain_admits(PATH, '', old)))
        elif value:
            events.append((value, len(client.writer.frames)))

    s.register_callback('watch', observe)
    s.subscribe('watch', PATH)
    s.subscribe('watch', ID + '/value')
    h.register_callback('watch', lambda path, value: events.append((path, value)))
    h.subscribe('watch', instance)
    replace = f'set {PATH}?func_id=2 "second"'

    async def run():
        d._dispatch(client, replace)
        assert d._native_busy
        d._set_hw_paused(True)
        d._set_hw_paused(False)
        assert not s.get_value(ID)
        while d._native_busy:
            await asyncio.sleep(.001)

    if worker:
        try:
            asyncio.run(asyncio.wait_for(run(), 5))
        finally:
            if d._native_executor:
                d._native_executor.shutdown()
    else:
        d._dispatch(client, replace)
    current = s.get_value(ID)
    assert current and current != old and answer(client)['data'] == 'second'
    assert events == [('second', False), (instance, s.get_value(instance)), (current, 0)]


def test_worker_queued_vacancy_race_same_name_replacement_and_changed_policy():
    s, h, driver, backend, tx, d, a = fixture()
    b = MixerClient(None, MemoryWriter())
    observed = []
    s.register_callback('watch', lambda path, value: observed.append(value))
    s.subscribe('watch', slot(0) + '/Status/value')

    async def drain():
        while d._native_busy:
            await asyncio.sleep(.001)

    async def race():
        empty = s.get_value(ID)
        for client in (a, b):
            d._dispatch(client, f'set {PATH}?if_chain={empty}&func_id=1 "first"')
        await asyncio.wait_for(drain(), 5)
        assert answer(a)['data'] == 'first' and answer(b)['error'] == STALE
        assert observed.count('Loading') == 1
        loaded = s.get_value(ID)
        d._dispatch(a, f'set {PATH}?func_id=2 "first"')
        d._dispatch(b, f'set {PATH}?if_chain={loaded}&func_id=3 ""')
        await asyncio.wait_for(drain(), 5)
        assert answer(b)['error'] == STALE and s.get_value(ID) != loaded
        assert s.get_value(PATH) == 'first'
        before = list(driver.calls)
        d._dispatch(b, f'set {PATH}?if_chain={s.get_value(ID)}&func_id=4 ""')
        s.set_value(INPUT + '/RecordPreEffects', False)
        await asyncio.wait_for(drain(), 5)
        assert answer(b)['error'] == STALE and driver.calls == before
        assert s.get_value(ID)

    try:
        asyncio.run(race())
    finally:
        if d._native_executor:
            d._native_executor.shutdown()


def test_foreign_mirror_and_reissued_session_are_not_the_advertised_vacancy():
    s, h, driver, backend, tx, d, client = fixture()
    token = s.get_value(ID)
    # The helper's first numeric mirror must be a complete explicit vacancy.
    h.root = tx.publisher.stage(slot(0)).helper_root
    h._resolve(slot(0))['properties']['EffectInstance']['value'] = False
    assert edit(d, client, token) == STALE
    h._resolve(slot(0))['properties']['EffectInstance']['value'] = 0
    tx.publisher.disconnect()
    assert edit(d, client, token) == STALE and not driver.calls


def test_repeated_framed_keys_and_misplaced_guards_do_not_downgrade():
    from ubjson_codec import decode, encode

    s, h, driver, backend, tx, d, client = fixture()
    token = s.get_value(ID)
    fields = encode({'cmd': 'set', 'url': PATH, 'data': 'first'})[4:]
    key = b'i\x08if_chain'
    for params in (b'{' + 2 * (key + b'T') + b'}', b'{#i\x02' + 2 * (key + b'T'),
                   b'{$T#i\x02' + 2 * key, b'{' + 2 * (key + encode(token)) + b'}'):
        packet = b'{' + fields + b'i\x0aparameters' + params + b'}'
        d._dispatch_cmd(client, d._parse_ubjson_command(decode(packet)[0]))
        assert answer(client)['error'] == STALE
    for extra in (b'i\x03url' + encode(PATH + '?%69f_chain=' + token),
                  b'i\x0aparameters' + encode({'if_chain': token})):
        packet = b'{' + extra + fields + b'i\x0aparameters' + encode({}) + b'}'
        d._dispatch_cmd(client, d._parse_ubjson_command(decode(packet)[0]))
        assert answer(client)['error'] == STALE
    d._dispatch_cmd(client, d._parse_ubjson_command(dict(
        cmd='set', url=PATH, data='first', if_chain=token)))
    assert answer(client)['error'] == STALE and not driver.calls


def test_repeated_legacy_ubjson_fields_still_take_the_last_value():
    from ubjson_codec import decode, encode

    for verb in ('get', 'set'):
        fields = encode({'cmd': verb, 'url': PATH, 'data': 'first'})[4:]
        packet = (b'{i\x03url' + encode('/old') + fields + b'i\x0aparameters'
                  b'{i\x07func_idTi\x07func_idi\x03}}')
        cmd = MixerDaemon._parse_ubjson_command(decode(packet)[0])
        assert cmd.verb == verb and cmd.path == PATH and cmd.raw_params == {'func_id': '3'}
    assert decode(b'{i\x04data{i\x01aTi\x01aF}}')[0] == {'data': {'a': False}}


def test_worker_guarded_add_remove_with_live_mirror_and_queued_record_policy():
    s, h, driver, backend, tx, d, client = fixture()
    status = slot(0) + '/Status'

    async def drain():
        while d._native_busy:
            await asyncio.sleep(.001)

    async def run():
        for name in ('first', '') * 2:
            before = s.get_value(ID)
            d._dispatch(client, f'set {PATH}?if_chain={before}&func_id=1 "{name}"')
            assert d._native_busy
            if name:
                assert s.get_value(status) == 'Loading'
            await asyncio.wait_for(drain(), 5)
            assert answer(client)['data'] == name
            assert s.get_value(PATH) == h.get_value(PATH) == name
            assert s.get_value(status) == h.get_value(status) == ''
            assert s.get_value(ID) and s.get_value(ID) != before
            if name and s.get_value(INPUT + '/RecordPreEffects'):
                loaded = s.get_value(ID)
                d._dispatch(client, f'set {slot(0)}/{FIELD}?func_id=2 0.7')
                assert d._native_busy
                d._dispatch(client, f'set {INPUT}/RecordPreEffects/value?func_id=3 false')
                await asyncio.wait_for(drain(), 5)
                assert answer(client)['data'] is False
                assert s.get_value(ID) and s.get_value(ID) != loaded

    try:
        asyncio.run(run())
    finally:
        if d._native_executor:
            d._native_executor.shutdown()
    assert not driver.active


def test_late_attach_preannounces_empty_revision_and_recovers_after_rebuild():
    s, h, driver, backend, tx, d, client = fixture(pending=True)
    assert s.get_value('/NativePluginHosting') is False
    assert s.get_prop_dict(ID) == {'value': '', 'type': 'string', 'readonly': True}
    seen = []
    s.register_callback('watch', lambda path, value: seen.append(value))
    s.subscribe('watch', ID + '/value')
    providers = tuple(backend.providers.values())
    backend.providers.clear()
    d.attach_native(backend, tx)
    assert s.get_value(ID) == '' and not seen
    backend.add_providers(providers)
    d._publish_native_capabilities()
    token = s.get_value(ID)
    assert token and seen == [token] and not driver.calls
    node, _ = s._resolve_path(INPUT)
    del node['properties']['NativeChainId']
    d._publish_native_capabilities()
    assert s.get_value(ID) == token and seen == [token, token] and s.is_readonly(ID)
    d._set_hw_paused(True)
    assert not s.get_value(ID)
    d._set_hw_paused(False)
    assert s.get_value(ID) and edit(d, client, token) == STALE and not driver.calls

TAP = INPUT + '/RecordPreEffects/value'


def tap(d, c, token, pre, path=TAP):
    start = len(c.writer.frames)
    d._dispatch(c, f'set {path}?if_chain={token}&func_id=27 {json.dumps(pre)}')
    reply, = (msg for frame in c.writer.frames[start:]
              if (msg := json.loads(frame.rstrip(b'\0'))).get('parameters', {}).get('func_id') == 27)
    assert reply['parameters']['if_chain'] == token
    return reply


def test_guarded_tap_updates_both_views_before_publishing_one_new_revision():
    s, h, driver, native, tx, d, c = fixture()
    assert s.get_value('/NativeRecordTapSupported') is True
    assert edit(d, c, s.get_value(ID), path=slot(2) + '/EffectName/value') is None
    assert edit(d, c, s.get_value(ID)) is None
    loads = [s.get_value(slot(k) + '/PluginLoadId') for k in (0, 2)]
    host = native._leases[slot(2)].native
    h._resolve(INPUT).setdefault('properties', {})['RecordPreEffects'] = {'value': True}
    updates = []
    s.register_callback('watch', lambda path, token: updates.append((token, s.get_value(TAP), h.get_value(TAP))))
    s.subscribe('watch', ID + '/value')
    for pre in (False, True):
        last, before = s.get_value(ID), len(driver.calls)
        reply = tap(d, c, last, pre)
        assert reply == {'path': TAP, 'parameters': {'func_id': 27, 'if_chain': last}, 'data': pre}
        assert s.get_value(ID) and s.get_value(ID) != last
        assert updates == [(s.get_value(ID), pre, pre)]
        updates.clear()
        assert [x[0] for x in driver.calls[before:]] == ['write', 'read', 'read']
        assert native._leases[slot(2)].native is host
        assert [s.get_value(slot(k) + '/PluginLoadId') for k in (0, 2)] == loads
        assert not tx.quarantined


@pytest.mark.parametrize('bad', [
    'empty', 'stale', 'same', 'missing', 'capability', 'other_load', 'active', 'readonly', 'helper',
    'busy', 'status', 'bool', 'publication', 'offline', 'quarantined', 'mutating', 'child', 'neighbor',
])
def test_guarded_tap_refuses_unknown_or_stale_destinations_without_io_or_queue(bad):
    s, h, driver, native, tx, d, c = fixture()
    if bad != 'empty':
        assert edit(d, c, s.get_value(ID)) is None
    token = s.get_value(ID)
    assert token
    if bad == 'stale':
        assert edit(d, c, token, 'second', slot(2) + '/EffectName/value') is None
    elif bad == 'missing':
        s.get_prop_dict(TAP)['value'] = None
    elif bad == 'capability':
        s.set_value('/NativeRecordTapSupported', False)
    elif bad == 'other_load':
        s.set_value(LOAD, 'a'*32)
    elif bad == 'active':
        s.set_value(INPUT + '/Active', False)
    elif bad == 'readonly':
        s.get_prop_dict(TAP)['readonly'] = True
    elif bad == 'helper':
        h._resolve(INPUT).setdefault('properties', {})['RecordPreEffects'] = {'value': False}
    elif bad == 'child':
        h._resolve(INPUT).setdefault('children', []).append(
            {'path': 'RecordPreEffects', 'properties': {'value': {'value': False}}})
    elif bad == 'neighbor':
        s.set_value(slot(1) + '/Status', 'Loading')
    elif bad == 'busy':
        d._native_busy = True
    elif bad == 'status':
        s.set_value(slot(0) + '/Status', 'Loading')
    elif bad == 'publication':
        d._plugin_publication_active = True
    elif bad == 'offline':
        s.set_value('/devices/0/DeviceOnline', False)
    elif bad == 'quarantined':
        tx.quarantined = True
    elif bad == 'mutating':
        native._compensating = True
    before = list(driver.calls)
    assert tap(d, c, token, 0 if bad == 'bool' else bad == 'same')['error'] == STALE
    assert not d._native_waiting and driver.calls == before


def test_guarded_tap_follows_linked_leader_and_leaves_the_followers_policy_alone():
    s, _, driver, native, _, d, c = fixture()
    s.set_value(INPUT + '/Stereo', True)
    s.set_value('/devices/0/inputs/3/Stereo', True)
    s.set_value('/devices/0/inputs/3/Active', False)
    assert edit(d, c, s.get_value(ID)) is None
    before = list(driver.calls)
    follower = TAP.replace('/inputs/2', '/inputs/3')
    assert tap(d, c, s.get_value(ID), False, follower)['error'] == STALE
    assert driver.calls == before
    assert tap(d, c, s.get_value(ID), False)['data'] is False
    assert set(native._chains) == {(2, 3)}
    assert s.get_value(TAP) is False and s.get_value(follower) is True


def test_guarded_tap_rejects_repeated_or_conflicting_destinations():
    from ubjson_codec import decode, encode

    s, _, driver, _, _, d, c = fixture()
    assert edit(d, c, s.get_value(ID)) is None
    token, before = s.get_value(ID), list(driver.calls)
    guarded = {'cmd': 'set', 'url': TAP, 'parameters': {'if_chain': token, 'func_id': 27}, 'data': False}
    for key, old in ((b'url', INPUT + '/Mute/value'), (b'cmd', 'get')):
        packet = b'{i\x03' + key + encode(old) + encode(guarded)[4:]
        d._dispatch_cmd(c, d._parse_ubjson_command(decode(packet)[0]))
        assert answer(c)['error'] == STALE
        assert driver.calls == before and s.get_value(TAP) is True
    for key in ('data', 'value'):
        msg = {'cmd': 'set', 'url': f'{TAP}?if_chain={token}&func_id=27', key: False}
        duplicate = decode(b'{i' + bytes([len(key)]) + key.encode() + b'T' + encode(msg)[4:])[0]
        for request in (duplicate, {**msg, 'data': True, 'value': False}):
            d._dispatch_cmd(c, d._parse_ubjson_command(request))
            assert answer(c)['error'] == STALE
            assert driver.calls == before and s.get_value(TAP) is True


@pytest.mark.parametrize('closed', [True, False])
def test_guarded_tap_does_not_print_for_departed_clients(closed):
    s, _, driver, _, _, d, c = fixture()
    assert edit(d, c, s.get_value(ID)) is None
    token, before = s.get_value(ID), list(driver.calls)
    c.closed = closed
    c.writer.is_closing = lambda: not closed
    d._dispatch(c, f'set {TAP}?if_chain={token}&func_id=27 false')
    assert driver.calls == before and s.get_value(TAP) is True


def test_guarded_tap_indeterminate_quarantines_without_publishing_rec():
    s, _, driver, _, tx, d, c = fixture()
    assert edit(d, c, s.get_value(ID)) is None
    driver.fail = 'service'
    assert tap(d, c, s.get_value(ID), False)['error'] == 'openapollo.plugin_transaction_indeterminate'
    assert s.get_value(TAP) is True and not s.get_value(ID)
    assert tx.quarantined and not driver.valid


@pytest.mark.parametrize('path', [TAP, TAP.removesuffix('/value')])
def test_live_tap_mirrors_helper_child_for_both_path_spellings(path):
    s, h, _, _, _, d, c = fixture()
    assert edit(d, c, s.get_value(ID)) is None
    h._resolve(INPUT).setdefault('children', []).append(
        {'path': 'RecordPreEffects', 'properties': {'value': {'value': True}}})
    d._dispatch(c, f'set {path}?func_id=27 false')
    assert answer(c)['data'] is False
    assert s.get_value(TAP) is False and h.get_value(TAP) is False


def test_missing_recording_policy_keeps_legacy_rec_but_malformed_values_are_never_rec():
    s, _, driver, backend, _ = model()
    assert backend._record_pre((2,)) is False
    s.add_runtime_property(INPUT + '/RecordPreEffects', {'type': 'bool', 'value': 0})
    with pytest.raises(ValueError, match='unknown recording policy'):
        backend._record_pre((2,))
    assert not driver.calls


def test_guarded_tap_known_failure_keeps_audio_and_existing_policy():
    s, _, driver, native, tx, d, c = fixture()
    assert edit(d, c, s.get_value(ID)) is None
    load, token = s.get_value(LOAD), s.get_value(ID)
    service, dropped = driver.service, []

    def drop_one(host, *, writes=(), read=None):
        if writes and not dropped:
            dropped.append(writes)
            return ()
        return service(host, writes=writes, read=read)

    driver.service = drop_one
    assert tap(d, c, token, False)['error'] == 'openapollo.plugin_transaction_failed'
    assert dropped and driver.valid and not tx.quarantined
    assert s.get_value(TAP) is True and s.get_value(ID) == token and s.get_value(LOAD) == load
    assert slot(0) in native._leases
