"""Generic composite hosting over synthetic physical instances and real transactions."""
import copy
import errno
from types import SimpleNamespace

import pytest

from plugin_native_chain import NativeChainBackend
from plugin_publication import Publisher
from plugin_transactions import PluginTransactions, Outcome
from state_tree import StateTree
from helper_tree import HelperTree
from synthetic_native import FIELD
from synthetic_native_chain import Driver, Source, compose, slot


def model(maximum=4):
    state, helper = StateTree(), HelperTree()
    for first in range(4):
        state.add_runtime_property(f'/devices/0/inputs/{first}/Stereo', {'type': 'bool', 'value': False})
        for index in range(4):
            for name, kind, value in [('EffectName', 'string', ''), ('EffectInstance', 'pointer', 0),
                                      ('Power', 'bool', False), ('Latency', 'int', 0), ('Status', 'string', '')]:
                state.add_runtime_property(slot(index, first)+'/'+name, {'type': kind, 'value': value})
    publisher, driver = Publisher(state, helper, owner='chain-test'), Driver()
    sources = [Source(name, first) for first in (0, 2) for name in ('first', 'second')]
    sources += [Source(name, first, (first, first+1)) for first in (0, 2) for name in ('first', 'second')]
    backend = NativeChainBackend(publisher, driver, sources, composer=compose,
                                 max_instances=maximum, stereo=True, replacement=True)
    return state, helper, driver, backend, PluginTransactions(publisher, backend)


def test_chain_rebuild_preserves_neighbors_identity_parameters_and_real_meter_rows():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    assert tx.control(slot(0), FIELD, .73).committed
    original = tx.current_remote_handle(slot(0))
    old_native = backend._leases[slot(0)].native
    assert tx.load(slot(2), 'second').committed
    assert tx.current_remote_handle(slot(0)) == original
    assert state.get_value(slot(0)+'/'+FIELD) == helper.get_value(slot(0)+'/'+FIELD) == .73
    current = backend._leases[slot(0)]
    assert current.native != old_native and old_native.handle not in driver.memory
    assert current.native == backend._leases[slot(2)].native
    assert len(driver.active) == 1
    query = SimpleNamespace(kind='floats', ids=(45,))
    assert backend.read(slot(0), original, query).words == (73,)
    assert backend.read(slot(2), tx.current_remote_handle(slot(2)), query).words == (50,)
    assert driver.calls[-1][2] == (11, 0, 1)
    assert tx.control(slot(2), FIELD, .22).committed
    assert backend.read(slot(0), original, query).words == (73,)
    assert any(call[:1] == ('swap',) for call in driver.calls)
    assert all(call[3] is True for call in driver.calls if call[0] == 'create')


def test_load_publication_failure_restores_whole_chain_and_original_adapters():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    assert tx.control(slot(0), FIELD, .81).committed
    old = backend._leases[slot(0)]
    old_tree = copy.deepcopy(state.root), copy.deepcopy(helper.root)
    tx.publication_fault = lambda stage: (_ for _ in ()).throw(RuntimeError('injected publication'))
    result = tx.load(slot(1), 'second')
    assert result.error and not result.quarantined and not result.committed
    assert backend._leases[slot(0)] is old and slot(1) not in backend._leases
    assert driver.active == {old.native.handle} and set(driver.memory) == driver.active
    assert (state.root, helper.root) == old_tree
    assert not backend._pending
    tx.publication_fault = None
    assert tx.control(slot(0), FIELD, .41).committed


def test_replacement_new_logical_identity_and_middle_removal_relocate_survivors():
    state, helper, driver, backend, tx = model()
    for index in range(3):
        assert tx.load(slot(index), 'first').committed
        assert tx.control(slot(index), FIELD, .6+index*.1).committed
    identities = [tx.current_remote_handle(slot(i)) for i in range(3)]
    assert tx.load(slot(1), 'second').committed
    assert tx.current_remote_handle(slot(1)) != identities[1]
    assert tx.current_remote_handle(slot(0)) == identities[0]
    assert tx.current_remote_handle(slot(2)) == identities[2]
    assert tx.unload(slot(1)).committed
    assert state.get_value(slot(1)+'/EffectInstance') == 0
    assert backend._leases[slot(2)].provider.base_row == 11
    assert tx.current_remote_handle(slot(2)) == identities[2]
    assert tx.control(slot(2), FIELD, .91).committed
    assert tx.unload(slot(0)).committed
    assert backend._leases[slot(2)].provider.base_row == 10
    assert tx.unload(slot(2)).committed
    assert not driver.active and not driver.memory and not backend._leases and not backend._chains


def test_failed_candidate_readback_retires_only_candidate():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    previous = backend._leases[slot(0)]
    driver.mismatch = True
    result = tx.load(slot(1), 'second')
    assert result.error and not result.quarantined
    assert backend._leases[slot(0)] is previous
    assert set(driver.memory) == driver.active == {previous.native.handle}
    result = tx.unload(slot(0))
    assert result.committed


def test_chain_capacity_counts_physical_layout_and_rejects_unknown_slots():
    state, helper, driver, backend, tx = model(maximum=1)
    for i in range(4):
        assert tx.load(slot(i), 'first').committed
    before = len(driver.calls)
    assert tx.load(slot(0, 0), 'first').error
    assert tx.load(slot(0), 'missing').error
    assert len(driver.calls) == before
    assert len(driver.active) == len(backend._chains) == 1
    assert len(backend._leases) == 4
    assert len(backend.capabilities()[0]['slots']) == 4


def test_logical_identity_does_not_alias_recycled_kernel_handles_or_exceed_double_precision():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    first = tx.current_remote_handle(slot(0))
    assert tx.unload(slot(0)).committed
    driver.sequence = 6
    assert tx.load(slot(0), 'first').committed
    second = tx.current_remote_handle(slot(0))
    assert first.value & 0xffffffff == second.value & 0xffffffff == 7
    assert second != first and int(float(second.value)) == second.value
    with pytest.raises(ValueError):
        backend.read(slot(0), first, SimpleNamespace(kind='floats', ids=(45,)))
    backend._serial = 0x1fffff
    before = len(driver.calls)
    assert tx.load(slot(1), 'first').error
    assert len(driver.calls) == before


def test_stereo_chain_uses_leader_and_shares_one_native_instance():
    state, helper, driver, backend, tx = model()
    for first in (2, 3):
        state.set_value(f'/devices/0/inputs/{first}/Stereo', True)
    assert tx.load(slot(0), 'first').committed
    assert tx.load(slot(3), 'second').committed
    assert len(backend._chains) == len(driver.active) == 1
    assert backend._leases[slot(3)].provider.channels == (2, 3)
    before = len(driver.calls)
    assert tx.load(slot(0, 3), 'first').error
    assert len(driver.calls) == before


@pytest.mark.parametrize('operation', ['create', 'swap', 'destroy'])
def test_unknown_physical_outcomes_quarantine(operation):
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    driver.fail = operation
    result = tx.load(slot(1), 'second')
    assert result.quarantined and not backend.publisher.connected and not driver.valid


def test_unload_publication_failure_quarantines_after_real_retirement():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    assert tx.load(slot(1), 'second').committed
    prior = backend._leases[slot(0)].native
    tx.publication_fault = lambda stage: (_ for _ in ()).throw(RuntimeError('injected publication'))
    result = tx.unload(slot(0))
    assert result.quarantined
    assert prior.handle not in driver.memory
    assert slot(0) not in backend._leases
    assert backend._leases[slot(1)].native.handle in driver.active


def test_middle_removal_readback_failure_keeps_every_previous_lease_and_chain():
    state, helper, driver, backend, tx = model()
    for index in range(3):
        assert tx.load(slot(index), 'first').committed
    previous = dict(backend._leases)
    old_tree = copy.deepcopy(state.root), copy.deepcopy(helper.root)
    driver.mismatch = True
    result = tx.unload(slot(1))
    assert result.error and not result.quarantined and not result.committed
    assert backend._leases == previous
    assert (state.root, helper.root) == old_tree
    assert set(driver.memory) == driver.active == {previous[slot(0)].native.handle}


def test_old_control_token_cannot_write_relocated_rows_after_neighbor_rebuild():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(2), 'first').committed
    handle = tx.current_remote_handle(slot(2))
    prepared = backend.prepare_control(slot(2), handle, FIELD, .9).prepared
    assert tx.load(slot(0), 'second').committed
    assert tx.current_remote_handle(slot(2)) == handle
    before = len(driver.calls)
    with pytest.raises(ValueError, match='another lease'):
        backend.apply_control(prepared)
    assert len(driver.calls) == before
    assert tx.control(slot(2), FIELD, .9).committed
    assert backend._leases[slot(2)].provider.base_row == 11


def test_rebuilding_one_input_chain_does_not_move_an_independent_chain():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0, 0), 'first').committed
    untouched = backend._leases[slot(0, 0)]
    assert tx.load(slot(0), 'first').committed
    assert tx.load(slot(1), 'second').committed
    assert backend._leases[slot(0, 0)] is untouched
    assert untouched.native.handle in driver.active
    assert len(driver.active) == len(backend._chains) == 2
    assert tx.control(slot(0, 0), FIELD, .66).committed


def test_composer_identity_mismatch_fails_before_acquiring_hardware():
    state, helper, driver, backend, tx = model()
    real = backend.composer
    def invalid(*args, **kwargs):
        result = real(*args, **kwargs)
        result.effects[0].slot = slot(3)
        return result
    backend.composer = invalid
    result = tx.load(slot(0), 'first')
    assert result.error and not result.quarantined
    assert not driver.calls


def test_retained_controls_survive_add_replace_remove():
    state, helper, driver, backend, tx = model()
    assert backend.native_single_insert is True and backend.chain_supported
    assert tx.load(slot(0), 'first').committed
    assert tx.control(slot(0), FIELD, .73).committed
    handle = tx.current_remote_handle(slot(0))
    for action in (lambda: tx.load(slot(1), 'second'),
                   lambda: tx.load(slot(1), 'first'), lambda: tx.unload(slot(1))):
        assert action().committed
        retained = backend._leases[slot(0)].loaded
        assert retained.handle == handle and retained.power is True
        assert retained.parameters[0]['properties']['NormalizedValue']['value'] == .73
        assert state.get_value(slot(0)+'/Power') is helper.get_value(slot(0)+'/Power') is True


def test_retained_public_encoder_disagreement_rejected_before_create():
    from plugin_publication import ControlReadback
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    handle = tx.current_remote_handle(slot(0))
    backend.publisher.stage_control(slot(0), ControlReadback(handle, FIELD,
        {'NormalizedValue': .91, 'StringValue': '91'})).commit()
    before = list(driver.calls)
    result = tx.load(slot(1), 'second')
    assert result.error and not result.committed and not result.quarantined
    assert driver.calls == before
    assert backend._leases[slot(0)].provider.provider.word == 50


class DelayDriver(Driver):
    def __init__(self):
        super().__init__()
        from plugin_driver import StripDelays
        self.strips = StripDelays(23, 1, (200,)*4, (0,)*4, (256,)*4)
        self.strip_mismatch = False
        self.after_swap_mismatch = False

    def strip_delays(self, previous=None, *, record=None, monitor=None, capacity=None):
        from dataclasses import replace
        self.check('strips')
        if previous is not None:
            assert previous == self.strips
            self.strips = replace(previous, record=record, monitor=monitor, capacity=capacity)
            if self.strip_mismatch:
                self.strip_mismatch = False
                self.strips = replace(self.strips, record=(77,)*4)
        self.calls.append(('strips', previous, self.strips))
        return self.strips

    def swap(self, current, candidate):
        super().swap(current, candidate)
        if self.after_swap_mismatch:
            self.memory[candidate.handle][1, 8] = 999
            self.after_swap_mismatch = False


def delay_compose(providers, *, channels, slots, record_delay_samples,
                  monitor_delay_samples=0, active_capacity=256, record_pre_effects=False):
    result = compose(providers, channels=channels, slots=slots,
                     record_delay_samples=record_delay_samples, record_pre_effects=record_pre_effects)
    observations = ((1, 16, (record_delay_samples,)),
                    (1, 8, (monitor_delay_samples,)), (1, 5, (active_capacity,)))
    result.observations += observations
    original = result.create_arguments
    def arguments():
        args = original()
        args['commands'] += tuple(word for row, offset, (value,) in observations
                                 for word in (0x00140004, row << 24 | offset, 0, value))
        return args
    result.create_arguments = arguments
    return result


def delay_model():
    state, helper, _, prototype, _ = model()
    sources = [Source(name, first) for first in (0, 2) for name in ('first', 'second')]
    for source in sources:
        source.descriptor_latency_samples = 0
    driver = DelayDriver()
    backend = NativeChainBackend(prototype.publisher, driver, sources, composer=delay_compose,
        max_instances=4, stereo=True, replacement=True, compensation_supported=True)
    return state, helper, driver, backend, PluginTransactions(backend.publisher, backend)


def latency_sources(samples):
    return {'insert': SimpleNamespace(descriptor_latency_samples=samples)}


@pytest.mark.parametrize('retained', [(0, 1), (0, 1, 2, 3)])
def test_retained_plan_empty_mon_rec_and_independent_group(retained):
    state, _, driver, backend, _ = delay_model()
    count = len(retained)
    plain = (200,)*count, (0,)*count, (256,)*count
    _, empty = backend._plan_inputs('Medium', {}, retained)
    assert empty == plain
    sources = {(0,): latency_sources(31)}
    for pre, record in [(True, 200), (False, 169)]:
        _, vectors = backend._plan_inputs('Medium', sources, retained, {(0,): pre})
        assert vectors == ((record,) + (200,)*(count-1), (0,) + (31,)*(count-1), (256,)*count)
    state.add_runtime_property('/devices/0/inputs/0/DelayCompGroup', {'type': 'int', 'value': -1})
    _, independent = backend._plan_inputs('Medium', sources, retained, {(0,): True})
    assert independent == plain
    assert not driver.calls


@pytest.mark.parametrize('retained', [(0, 1), (0, 1, 2, 3)])
def test_linked_inputs_align_to_virtual_chain_without_virtual_strip_writes(retained):
    _, _, driver, backend, _ = delay_model()
    sources = {(14, 15): latency_sources(231), (0, 1): latency_sources(31)}
    inputs, vectors = backend._plan_inputs('Medium', sources, retained, {(0, 1): True})
    assert [item.channels for item in inputs] == [(14, 15), (0, 1)] + [(c,) for c in retained[2:]]
    assert inputs[0].overloaded and inputs[0].required == 231
    assert vectors == ((200,)*len(retained), (169, 169) + (200,)*(len(retained)-2), (256,)*len(retained))
    off, vectors = backend._plan_inputs('Off', sources, retained)
    assert not any(item.overloaded for item in off)
    assert vectors == ((0,)*len(retained),)*3
    assert not driver.calls


@pytest.mark.parametrize('retained', [(), [0, 1], (False, 1), (0, 1.0), (1, 0), (0, 2), (0, 1, 2), (0, 1, 2, 2)])
def test_retained_plan_rejects_ambiguous_layout(retained):
    _, _, driver, backend, _ = delay_model()
    with pytest.raises(ValueError):
        backend._plan_inputs('Medium', {}, retained)
    assert not driver.calls


def test_retained_plan_rejects_absent_overlapping_missing_or_duplicate_inputs():
    _, _, driver, backend, _ = delay_model()
    for layouts in [((2,),), ((0, 1), (1,))]:
        with pytest.raises(ValueError):
            backend._plan_inputs('Medium', {key: latency_sources(0) for key in layouts}, (0, 1))
    inputs, _ = backend._plan_inputs('Medium', {}, (0, 1))
    for malformed in (inputs[:1], inputs + inputs[:1]):
        with pytest.raises(ValueError):
            backend._strip_vectors(malformed, (0, 1))
    assert not driver.calls


def test_compensation_rebuilds_all_chains_and_plain_strips_preserving_ids_and_controls():
    state, helper, driver, backend, tx = delay_model()
    for first in (0, 2):
        assert tx.load(slot(0, first), 'first').committed
        assert tx.control(slot(0, first), FIELD, .71).committed
    old = dict(backend._leases)
    for setting, record, capacity in [('Off', 0, 0), ('Short', 100, 256),
                                      ('Long', 1000, 2048), ('Medium', 200, 256)]:
        outcome = backend.set_compensation(setting)
        assert outcome.status is Outcome.CONFIRMED
        assert driver.strips.record == (record,)*4
        assert driver.strips.monitor == (0,)*4
        assert driver.strips.capacity == (capacity,)*4
        assert backend.compensation_setting == setting
        for path, lease in backend._leases.items():
            assert lease.loaded.handle == old[path].loaded.handle
            assert lease.loaded.parameters[0]['properties']['NormalizedValue']['value'] == .71
            assert driver.memory[lease.native.handle][1, 16] == record
            assert driver.memory[lease.native.handle][1, 8] == 0
            assert driver.memory[lease.native.handle][1, 5] == capacity
            assert lease.native != old[path].native
        assert not backend._compensating and len(driver.memory) == len(driver.active) == 2
    assert tx.load(slot(1), 'second').committed
    assert tx.unload(slot(0)).committed
    assert driver.memory[backend._leases[slot(1)].native.handle][1,16] == 200


@pytest.mark.parametrize('failure', ['candidate_read', 'strip_read', 'activated_read'])
def test_compensation_known_mismatch_restores_whole_previous_graph(failure):
    state, helper, driver, backend, tx = delay_model()
    for first in (0, 2):
        assert tx.load(slot(0, first), 'first').committed
    old, strips = dict(backend._leases), driver.strips
    active = tx.current_remote_handle(slot(0, 0))
    assert active is not None
    if failure == 'candidate_read': driver.mismatch = True
    if failure == 'strip_read': driver.strip_mismatch = True
    if failure == 'activated_read': driver.after_swap_mismatch = True
    outcome = backend.set_compensation('Long')
    assert outcome.status is Outcome.FAILED
    assert backend._leases == old and driver.strips == strips
    assert tx.current_remote_handle(slot(0, 0)) is active
    assert set(driver.memory) == driver.active == {lease.native.handle for lease in old.values()}
    assert backend.compensation_setting == 'Medium' and not backend._compensating


@pytest.mark.parametrize('operation', ['strips', 'create', 'swap', 'destroy'])
def test_compensation_uncertain_device_call_invalidates(operation):
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0), 'first').committed
    driver.fail = operation
    assert backend.set_compensation('Off').status is Outcome.INDETERMINATE
    assert not driver.valid and backend._compensating


def test_compensation_groups_nonzero_descriptors_and_subsequent_topology():
    state, helper, driver, backend, tx = delay_model()
    for first in (0, 2):
        assert tx.load(slot(0, first), 'first').committed
    # Model authoritative descriptors before exercising setting and topology.
    backend._chains[(0,)].sources[slot(0, 0)].descriptor_latency_samples = 120
    backend._chains[(2,)].sources[slot(0, 2)].descriptor_latency_samples = 31
    result = backend.set_compensation('Short')
    assert result.status is Outcome.CONFIRMED
    plans = {item.channels: item for item in result.inputs}
    assert (plans[(0,)].record, plans[(0,)].monitor) == (0, 0)
    assert (plans[(2,)].record, plans[(2,)].monitor) == (69, 69)
    assert plans[(0,)].overloaded and plans[(0,)].suggested == 'Medium'
    assert plans[(1,)].monitor == plans[(3,)].monitor == 100
    assert tx.load(slot(1), 'second').committed
    assert tx.unload(slot(0)).committed
    assert driver.memory[backend._leases[slot(1)].native.handle][1,8] == 100
    assert tx.unload(slot(0, 0)).committed
    assert driver.strips.monitor == (0,)*4
    assert driver.memory[backend._leases[slot(1)].native.handle][1,8] == 0


def test_compensation_invalid_metadata_and_settings_fail_before_io():
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0), 'first').committed
    calls = list(driver.calls)
    assert backend.set_compensation('invalid').status is Outcome.FAILED
    state.add_runtime_property('/devices/0/inputs/2/DelayCompGroup', {'type':'int','value':32})
    assert backend.set_compensation('Long').status is Outcome.FAILED
    assert driver.calls == calls


def test_nonzero_insert_realigns_neighbor_and_plain_inputs_then_removal_restores():
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0, 0), 'first').committed
    assert tx.control(slot(0, 0), FIELD, .83).committed
    strips = driver.strips
    neighbor = backend._leases[slot(0, 0)]
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0), 'second').committed
    rebuilt = backend._leases[slot(0, 0)]
    assert rebuilt.loaded.handle == neighbor.loaded.handle and rebuilt.native != neighbor.native
    assert rebuilt.loaded.parameters[0]['properties']['NormalizedValue']['value'] == .83
    assert driver.memory[rebuilt.native.handle][1,8] == 31
    assert driver.memory[backend._leases[slot(0)].native.handle][1,16] == 169
    assert driver.strips.monitor == (31,31,0,31)
    assert driver.strips.record == (200,200,169,200)
    assert tx.unload(slot(0)).committed
    final = backend._leases[slot(0,0)]
    assert final.loaded.handle == neighbor.loaded.handle
    assert driver.memory[final.native.handle][1,8] == 0
    assert driver.strips == strips
    assert state.get_value(slot(0, 0)+'/'+FIELD) == helper.get_value(slot(0, 0)+'/'+FIELD) == .83
    assert tx.control(slot(0, 0), FIELD, .42).committed
    assert len(driver.active) == len(driver.memory) == 1


def test_nonzero_load_publication_failure_restores_neighbors_strips_and_identity():
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0,0), 'first').committed
    old, strips = dict(backend._leases), driver.strips
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    tx.publication_fault = lambda stage: (_ for _ in ()).throw(RuntimeError('publication'))
    result = tx.load(slot(0), 'second')
    assert result.error and not result.quarantined and not result.committed
    assert backend._leases == old and driver.strips == strips
    assert set(driver.memory) == driver.active == {lease.native.handle for lease in old.values()}
    assert not backend._pending


@pytest.mark.parametrize('failure', ['candidate_read', 'strip_read', 'activated_read'])
def test_nonzero_topology_known_failure_restores_all_neighbors(failure):
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0,0), 'first').committed
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert tx.control(slot(0, 0), FIELD, .83).committed
    trees = copy.deepcopy(state.root), copy.deepcopy(helper.root)
    old, strips = dict(backend._leases), driver.strips
    active = tx.current_remote_handle(slot(0, 0))
    assert active is not None
    if failure == 'candidate_read': driver.mismatch = True
    if failure == 'strip_read': driver.strip_mismatch = True
    if failure == 'activated_read': driver.after_swap_mismatch = True
    result = tx.load(slot(0), 'second')
    assert result.error and not result.committed and not result.quarantined
    assert backend._leases == old and driver.strips == strips
    assert tx.current_remote_handle(slot(0, 0)) is active
    assert set(driver.memory) == driver.active == {lease.native.handle for lease in old.values()}
    assert not backend._pending
    assert (state.root, helper.root) == trees
    assert tx.control(slot(0, 0), FIELD, .42).committed


def test_failed_peer_strip_restoration_quarantines():
    _, _, driver, backend, tx = delay_model()
    assert tx.load(slot(0, 0), 'first').committed
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    original = driver.strip_delays
    before = driver.strips

    def mismatch_on_restore(previous=None, **kwargs):
        if previous is not None and previous != before:
            driver.strip_mismatch = True
        return original(previous, **kwargs)

    driver.strip_delays = mismatch_on_restore
    driver.after_swap_mismatch = True
    result = tx.load(slot(0), 'second')
    assert result.error and result.quarantined and not result.committed
    assert driver.strips.record == (77,)*4 and not driver.valid


def test_nonzero_middle_removal_realigns_remaining_effects_and_independent_chain():
    state, helper, driver, backend, tx = delay_model()
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0,0), 'first').committed
    assert tx.load(slot(0), 'first').committed
    assert tx.load(slot(1), 'second').committed
    assert tx.load(slot(2), 'first').committed
    identities = {path: lease.loaded.handle for path, lease in backend._leases.items()}
    assert tx.unload(slot(1)).committed
    for path, lease in backend._leases.items():
        assert lease.loaded.handle == identities[path]
        assert driver.memory[lease.native.handle][1,8] == 0
    assert backend._leases[slot(2)].provider.base_row == 11
    assert driver.strips.monitor == (0,)*4 and driver.strips.record == (200,)*4


def test_nonzero_replacement_can_reduce_group_maximum_and_keeps_other_ids():
    state, helper, driver, backend, tx = delay_model()
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0,0), 'first').committed
    assert tx.load(slot(0), 'second').committed
    old = {path: lease.loaded.handle for path, lease in backend._leases.items()}
    assert tx.load(slot(0), 'first').committed
    assert backend._leases[slot(0,0)].loaded.handle == old[slot(0,0)]
    assert backend._leases[slot(0)].loaded.handle != old[slot(0)]
    assert driver.strips.monitor == (0,)*4


@pytest.mark.parametrize('operation', ['strips', 'create', 'swap', 'destroy'])
def test_nonzero_topology_unknown_device_operation_quarantines(operation):
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0,0), 'first').committed
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    driver.fail = operation
    result = tx.load(slot(0), 'second')
    assert result.error and result.quarantined
    assert not driver.valid


def test_nonzero_removal_readback_failure_preserves_previous_graph():
    state, helper, driver, backend, tx = delay_model()
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0,0), 'first').committed
    assert tx.load(slot(0), 'second').committed
    before, strips = dict(backend._leases), driver.strips
    driver.after_swap_mismatch = True
    result = tx.unload(slot(0))
    assert result.error and not result.committed and not result.quarantined
    assert backend._leases == before and driver.strips == strips
    assert set(driver.memory) == driver.active == {lease.native.handle for lease in before.values()}


def test_compensation_disabled_rejects_nonzero_provider_before_io():
    state, helper, driver, backend, tx = model()
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert not tx.load(slot(0), 'second').committed
    assert not driver.calls


@pytest.mark.parametrize('group', [1, -1])
def test_plain_input_nondefault_group_is_preserved_in_topology_and_setting(group):
    state, helper, driver, backend, tx = delay_model()
    state.add_runtime_property('/devices/0/inputs/1/DelayCompGroup', {'type':'int','value':group})
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0), 'second').committed
    assert driver.strips.monitor == (31,0,0,31)
    assert backend.set_compensation('Long').status is Outcome.CONFIRMED
    assert driver.strips.monitor == (31,0,0,31)
    assert tx.unload(slot(0)).committed
    assert driver.strips.monitor == (0,)*4


def test_plain_input_rejoins_its_configured_group_when_last_effect_removed():
    state, helper, driver, backend, tx = delay_model()
    for channel in (0, 2):
        state.add_runtime_property(f'/devices/0/inputs/{channel}/DelayCompGroup', {'type':'int','value':1})
    backend.providers[(slot(0), 'second', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0,0), 'first').committed
    assert tx.load(slot(0), 'second').committed
    assert driver.strips.monitor == (31,0,0,0)
    assert tx.unload(slot(0,0)).committed
    assert driver.strips.monitor == (31,0,0,0)
    assert tx.unload(slot(0)).committed
    assert driver.strips.monitor == (0,)*4



def staged_model(start_staged, compensation=False, *, inline_stage=None):
    from native_chain_composer import ComposedChain

    state, helper, driver, backend, tx = delay_model() if compensation else model()
    original = backend.composer

    def staged(providers, **kwargs):
        composed = original(providers, **kwargs)
        if not any(p.name == 'second' for p in providers):
            return composed
        arguments = composed.create_arguments()
        if inline_stage is not None:
            arguments['stage'] = inline_stage
            return ComposedChain(arguments, composed.effects, (), composed.observations)
        # Exercise the real page splitter. CREATE and the first SERVICE each fill
        # a page, with the retained controls and delays only in the final SERVICE.
        pages = tuple(word for value in (1, 2) for _ in range(254)
                      for word in (0x00140004, 10 << 24 | 7, 0, value))
        arguments['commands'] = pages + arguments['commands']
        return ComposedChain(arguments, composed.effects, (), composed.observations + ((10, 7, (2,)),))

    backend.composer = staged
    backend.start_staged = start_staged
    return state, helper, driver, backend, tx


@pytest.mark.parametrize('compensation', [False, True])
def test_staged_rebuild_initializes_every_page_before_readback_and_swap(compensation):
    _, _, driver, backend, tx = staged_model(False, compensation)
    assert tx.load(slot(0), 'first').committed
    assert tx.load(slot(1), 'second').committed
    assert tx.control(slot(1), FIELD, .71).committed
    old = backend._leases[slot(1)]
    driver.calls.clear()
    if compensation:
        assert backend.set_compensation('Long').status is Outcome.CONFIRMED
        assert driver.strips.record == (1000,)*4
    else:
        assert tx.unload(slot(0)).committed
    new = backend._leases[slot(1)]
    native = new.native.handle
    assert new.loaded.handle == old.loaded.handle
    assert set(driver.memory) == driver.active == {native}
    assert driver.memory[native][new.provider.base_row, 0] == 71
    calls = [call for call in driver.calls if call[0] != 'strips']
    assert calls[0] == ('create', native, True, True)
    assert [call[0] for call in calls[1:5]] == ['write', 'write', 'write', 'read']
    assert [call[2][3] for call in calls[1:3]] == [1, 2]
    assert ('swap', old.native.handle, native) in calls
    assert calls[-1] == ('destroy', old.native.handle)


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('uncertain', [False, True])
def test_staged_rebuild_handles_missing_or_unconfirmed_last_write(compensation, uncertain):
    _, _, driver, backend, tx = staged_model(False, compensation)
    if compensation:
        assert tx.load(slot(0, 0), 'first').committed  # another candidate precedes the staged one
    assert tx.load(slot(0), 'first').committed
    assert tx.load(slot(1), 'second').committed
    previous, active = dict(backend._leases), set(driver.active)
    driver.calls.clear()
    service, interrupted = driver.service, []

    def interrupt_last_page(native, *, writes=(), read=None):
        if writes and driver.memory[native.handle].get((10, 7)) == 2:
            interrupted.append(native.handle)
            if uncertain:
                raise OSError(errno.EIO, 'unconfirmed final page')
            return ()  # reported success but the values will be missing at readback
        return service(native, writes=writes, read=read)

    driver.service = interrupt_last_page
    if compensation:
        result = backend.set_compensation('Long')
        assert result.status is (Outcome.INDETERMINATE if uncertain else Outcome.FAILED)
        assert backend.compensation_setting == 'Medium' and driver.strips.record == (200,)*4
    else:
        result = tx.unload(slot(0))
        assert not result.committed and result.quarantined is uncertain
    assert len(interrupted) == 1 and not active.intersection(interrupted)
    assert driver.active == active and backend._leases == previous
    assert not any(c[0] in ('swap', 'start') for c in driver.calls)
    if uncertain:
        assert not driver.valid and not backend.publisher.connected
        assert not any(c[0] == 'destroy' for c in driver.calls)
    else:
        assert driver.valid and set(driver.memory) == active
        assert not backend._pending and not backend._compensating


def test_malformed_late_page_rejects_entire_compensation_plan_before_io(monkeypatch):
    from native_chain_composer import ComposedChain

    _, _, driver, backend, tx = staged_model(True, compensation=True)
    assert tx.load(slot(0, 0), 'first').committed
    assert tx.load(slot(0), 'second').committed
    stage = ComposedChain.stage_bundle

    def truncated(chain):
        bundle = stage(chain)
        bundle['initialize_chunks'] += ((0x00140005, 10 << 24, 0, 1),)
        return bundle

    monkeypatch.setattr(ComposedChain, 'stage_bundle', truncated)
    driver.calls.clear()
    assert backend.set_compensation('Long').status is Outcome.FAILED
    assert not driver.calls and driver.valid and not backend._compensating


@pytest.mark.parametrize('compensation', [False, True])
def test_a_staged_chain_on_an_empty_input_is_started_by_the_driver(monkeypatch, compensation):
    from native_chain_composer import ComposedChain

    stage, bundles = ComposedChain.stage_bundle, []

    def record_bundle(chain):
        bundles.append(chain)
        return stage(chain)

    monkeypatch.setattr(ComposedChain, 'stage_bundle', record_bundle)
    state, helper, driver, backend, tx = staged_model(True, compensation)
    assert tx.load(slot(0), 'second').committed
    assert len(bundles) == 1
    create = next(c for c in driver.calls if c[0] == 'create')
    assert create[2] is True and create[3] is True            # staged, and still a chain
    assert ('start', create[1]) in driver.calls and create[1] in driver.active


@pytest.mark.parametrize('compensation', [False, True])
def test_inline_stage_starts_once_between_startup_and_live_readback(compensation):
    _, _, driver, backend, tx = staged_model(True, compensation, inline_stage=True)
    assert tx.load(slot(0), 'second').committed
    native = backend._leases[slot(0)].native.handle
    assert driver.active == {native}
    calls = [c[0] for c in driver.calls if c[0] != 'strips']
    assert calls[:3] == ['create', 'write', 'read']
    assert calls.count('write') == calls.count('start') == 1
    assert calls[calls.index('start') + 1] == 'read'


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('fault', ['refused', 'lost_reply'])
def test_inline_start_error_rolls_back_or_quarantines(compensation, fault):
    state, helper, driver, backend, tx = staged_model(True, compensation, inline_stage=True)
    before = copy.deepcopy((state.root, helper.root))
    start, attempts = driver.start, []

    def fail_start(native):
        attempts.append(native.handle)
        if fault == 'refused':
            raise OSError(errno.EBUSY, 'START refused')
        start(native)
        raise OSError(errno.EIO, 'START reply lost')

    driver.start = fail_start
    result = tx.load(slot(0), 'second')
    assert not result.committed and not result.events and not backend._leases
    assert (state.root, helper.root) == before
    assert attempts == [driver.sequence]
    if fault == 'refused':
        assert not result.quarantined and not backend._pending and driver.valid
        assert not driver.memory and not driver.active
        assert driver.calls[-1] == ('destroy', driver.sequence)
        if compensation:
            strips = [c for c in driver.calls if c[0] == 'strips']
            assert len(strips) == 3 and driver.strips == strips[0][2]
        assert tx.load(slot(0), 'first').committed
    else:
        assert result.quarantined and tx.unresolved and not driver.valid
        assert set(driver.memory) == driver.active == {driver.sequence}
        calls = list(driver.calls)
        assert tx.load(slot(0), 'second').quarantined and driver.calls == calls
        assert attempts == [driver.sequence]


@pytest.mark.parametrize('compensation', [False, True])
def test_inline_stage_requires_boolean_before_allocation(compensation):
    _, _, driver, _, tx = staged_model(True, compensation, inline_stage=1)
    result = tx.load(slot(0), 'second')
    assert not result.committed and not result.quarantined
    assert not driver.calls


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('inline_stage', [None, True])
def test_an_old_driver_refuses_a_staged_load_instead_of_a_silent_plugin(compensation, inline_stage):
    state, helper, driver, backend, tx = staged_model(False, compensation, inline_stage=inline_stage)
    result = tx.load(slot(0), 'second')
    assert not result.committed and not result.quarantined and 'update the driver' in result.detail
    assert not driver.active and not any(c[0] == 'create' for c in driver.calls)
    assert tx.load(slot(0), 'first').committed
    assert tx.load(slot(1), 'second').committed
    assert driver.active == {backend._leases[slot(1)].native.handle}
    assert [c[0] for c in driver.calls if c[0] in ('swap', 'start')] == ['swap']


def test_a_swap_the_driver_refuses_rolls_back_without_quarantine():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    kept = backend._leases[slot(0)].native
    driver.refuse_swap = errno.EINVAL
    result = tx.load(slot(2), 'second')                         # rebuilds input 1's chain: a swap
    assert not result.committed and not result.quarantined and not tx.quarantined
    assert driver.valid and backend._leases[slot(0)].native == kept and kept.handle in driver.active
    driver.refuse_swap = None
    assert tx.load(slot(2), 'second').committed


# UAD REC / MON (RecordPreEffects): the record tap moves between the last insert and the Mic strip.

def publish_record_pre(state, channel, pre):
    state.add_runtime_property(f'/devices/0/inputs/{channel}/RecordPreEffects', {'type': 'bool', 'value': pre})


def test_record_tap_without_a_chain_does_no_device_io():
    state, helper, driver, backend, tx = model()
    assert backend.set_record_tap(2, True).status is Outcome.CONFIRMED
    state.add_runtime_property('/devices/0/inputs/0/Stereo', {'type': 'bool', 'value': True})
    assert tx.load(slot(0, 0), 'first').committed
    calls = list(driver.calls)
    # The second input of a pair follows the first: nothing to move for it.
    assert backend.set_record_tap(1, True).status is Outcome.CONFIRMED
    assert backend.set_record_tap(9, False).status is Outcome.CONFIRMED
    assert driver.calls == calls


def test_record_tap_flips_live_with_one_service_and_readback():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    native = backend._leases[slot(0)].native
    memory = driver.memory[native.handle]
    assert memory.get((1, 4), 0) == 0
    for pre, mic, effect in [(True, 4, 0), (False, 0, 4)]:
        calls = len(driver.calls)
        outcome = backend.set_record_tap(2, pre)
        assert outcome.status is Outcome.CONFIRMED
        new = driver.calls[calls:]
        assert [call[0] for call in new] == ['write', 'read', 'read']
        assert (memory[1, 4], memory[10, 4]) == (mic, effect)
        assert backend._leases[slot(0)].native is native
        publish_record_pre(state, 2, pre)


def test_record_tap_write_that_does_not_land_restores_the_previous_tap():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    assert backend.set_record_tap(2, False).status is Outcome.CONFIRMED
    service, dropped = driver.service, []

    def drop_first_write(native, *, writes=(), read=None):
        if writes and not dropped:
            dropped.append(writes)
            return ()
        return service(native, writes=writes, read=read)
    driver.service = drop_first_write
    outcome = backend.set_record_tap(2, True)
    assert outcome.status is Outcome.FAILED and outcome.detail == 'Previous record tap restored'
    memory = driver.memory[backend._leases[slot(0)].native.handle]
    assert (memory[1, 4], memory[10, 4]) == (0, 4) and driver.valid


def test_record_tap_device_error_is_indeterminate():
    state, helper, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    driver.fail = 'service'
    assert backend.set_record_tap(2, True).status is Outcome.INDETERMINATE
    assert not driver.valid


@pytest.mark.parametrize('first,channels', [(2, (2,)), (0, (0, 1))])
def test_chain_composed_in_mon_starts_with_the_mic_strip_tap(first, channels):
    state, helper, driver, backend, tx = model()
    state.add_runtime_property(f'/devices/0/inputs/{first}/Stereo', {'type': 'bool', 'value': len(channels) == 2})
    publish_record_pre(state, first, True)
    assert tx.load(slot(0, first), 'first').committed
    memory = driver.memory[backend._leases[slot(0, first)].native.handle]
    assert memory[1, 4] == 4 and memory.get((10, 4), 0) == 0


def test_record_tap_with_compensation_rebuilds_when_the_record_delay_moves():
    state, helper, driver, backend, tx = delay_model()
    backend.providers[(slot(0), 'first', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0), 'first').committed
    assert tx.control(slot(0), FIELD, .71).committed
    old = backend._leases[slot(0)]
    assert driver.memory[old.native.handle][1, 16] == 169 and driver.strips.record[2] == 169
    outcome = backend.set_record_tap(2, True)
    assert outcome.status is Outcome.CONFIRMED
    new = backend._leases[slot(0)]
    assert new.native != old.native and new.loaded.handle == old.loaded.handle
    assert new.loaded.parameters[0]['properties']['NormalizedValue']['value'] == .71
    memory = driver.memory[new.native.handle]
    assert memory[1, 16] == 200 and memory[1, 4] == 4 and driver.strips.record[2] == 200
    assert {item.channels: item.record for item in backend.compensation_inputs}[(2,)] == 200
    assert len(driver.memory) == len(driver.active) == 1 and not backend._pending
    publish_record_pre(state, 2, True)
    assert backend.set_record_tap(2, False).status is Outcome.CONFIRMED
    assert driver.memory[backend._leases[slot(0)].native.handle][1, 16] == 169


def test_record_tap_with_compensation_flips_live_when_the_delay_stays():
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0), 'first').committed
    calls = len(driver.calls)
    assert backend.set_record_tap(2, True).status is Outcome.CONFIRMED
    assert [call[0] for call in driver.calls[calls:]] == ['write', 'read', 'read']


@pytest.mark.parametrize('failure', ['candidate_read', 'strip_read'])
def test_record_tap_rebuild_readback_failure_restores_the_previous_chain(failure):
    state, helper, driver, backend, tx = delay_model()
    backend.providers[(slot(0), 'first', (2,))].descriptor_latency_samples = 31
    assert tx.load(slot(0), 'first').committed
    old, strips = dict(backend._leases), driver.strips
    driver.mismatch = failure == 'candidate_read'
    driver.strip_mismatch = failure == 'strip_read'
    outcome = backend.set_record_tap(2, True)
    assert outcome.status is Outcome.FAILED and outcome.detail == 'Previous record tap restored'
    assert backend._leases == old and driver.strips == strips and not backend._pending
    assert set(driver.memory) == driver.active == {old[slot(0)].native.handle}


def test_refused_candidate_readback_fails_only_that_load():
    # The driver refusing a readback of a load's candidate (EPROTO: a reply that does not
    # match the read) fails that load and retires the candidate; hosting stays up.
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0), 'first').committed
    previous = backend._leases[slot(0)]
    service = driver.service
    refused = []

    def refuse_reads(native, *, writes=(), read=None):
        if read is not None and not writes and native.handle != previous.native.handle and not refused:
            refused.append(read)
            raise OSError(errno.EPROTO, 'synthetic reply mismatch')
        return service(native, writes=writes, read=read)

    driver.service = refuse_reads
    result = tx.load(slot(1), 'second')
    assert refused and result.error and not result.quarantined and not tx.quarantined
    assert backend._leases[slot(0)] is previous
    assert set(driver.memory) == driver.active == {previous.native.handle}
    assert tx.load(slot(1), 'second').committed
    assert tx.control(slot(1), FIELD, .4).committed


def virtual_model(virtual_inputs=True, compensation=False):
    """model() plus Virtual 1-4 (tree inputs 14-17) with mono and Virtual 1/2 stereo sources."""
    state, helper, _, prototype, _ = model()
    for first in (14, 15, 16, 17):
        state.add_runtime_property(f'/devices/0/inputs/{first}/Stereo', {'type': 'bool', 'value': False})
        for index in range(4):
            for name, kind, value in [('EffectName', 'string', ''), ('EffectInstance', 'pointer', 0),
                                      ('Power', 'bool', False), ('Latency', 'int', 0), ('Status', 'string', '')]:
                state.add_runtime_property(slot(index, first)+'/'+name, {'type': kind, 'value': value})
    sources = [Source(name, first) for first in (0, 14, 15) for name in ('first', 'second')]
    sources += [Source('first', 14, (14, 15))]
    for source in sources:
        source.descriptor_latency_samples = 0
    driver = DelayDriver() if compensation else Driver()
    backend = NativeChainBackend(prototype.publisher, driver, sources, max_instances=4,
                                 composer=delay_compose if compensation else compose,
                                 compensation_supported=compensation,
                                 stereo=True, replacement=True, virtual_inputs=virtual_inputs,
                                 mapped_native_buses=lambda: {0: 0, 14: 0x18, 15: 0x19, 16: 0x1a, 17: 0x1b})
    return state, driver, backend, PluginTransactions(backend.publisher, backend)


def test_virtual_inputs_take_chains_on_their_own_dsp_inputs():
    """Virtual 1 is tree input 14 and DSP input 0x18; its chain is independent of analog 1's."""
    state, driver, backend, tx = virtual_model()
    assert tx.load(slot(0, 14), 'first').committed
    assert tx.load(slot(1, 14), 'second').committed
    assert tx.load(slot(0, 0), 'first').committed
    assert tx.load(slot(0, 15), 'first').committed
    assert set(backend._chains) == {(14,), (0,), (15,)}
    assert driver.pairs[0] == (0x18, 32) and (0, 32) in driver.pairs and (0x19, 32) in driver.pairs
    assert tx.load(slot(2, 14), 'nothing').error
    assert backend.prepare('/devices/0/inputs/14/preamps/0/effects/0', 'first').status is Outcome.FAILED
    assert backend.prepare('/devices/0/inputs/18/effects/0', 'first').status is Outcome.FAILED
    for path in list(backend._leases):
        assert tx.unload(path).committed
    for first in (14, 15):
        state.set_value(f'/devices/0/inputs/{first}/Stereo', True)
    assert tx.load(slot(0, 14), 'first').committed
    assert backend._leases[slot(0, 14)].provider.channels == (14, 15) and driver.pairs[-1] == (0x18, 0x19)


def test_an_old_driver_offers_no_virtual_slot():
    _, driver, backend, tx = virtual_model(virtual_inputs=False)
    assert {p.slot for p in backend.providers.values()} == {slot(0, 0)}
    assert all('/inputs/0/' in s for c in backend.capabilities() for s in c['slots'])
    assert tx.load(slot(0, 14), 'first').error and not driver.calls


def test_a_virtual_chain_carries_its_own_delays_and_leaves_the_analog_strips():
    """Only analog 1-4 have retained Mic strip delay lines (ua_strips_delay); a Virtual chain's
    record and monitor delays are in its own m0, from the same compensation plan."""
    _, driver, backend, tx = virtual_model(compensation=True)
    assert backend.set_compensation('Medium').status is Outcome.CONFIRMED
    strips = driver.strips
    assert tx.load(slot(0, 14), 'first').committed
    assert driver.strips.record == strips.record and len(driver.strips.record) == 4
    assert driver.memory[backend._leases[slot(0, 14)].native.handle][1, 16] == 200
    assert backend.set_compensation('Short').status is Outcome.CONFIRMED
    assert driver.memory[backend._leases[slot(0, 14)].native.handle][1, 16] == 100
    assert driver.strips.record == (100,)*4


def profiled_virtual_model(tmp_path, monkeypatch, compensation, *, staged=False):
    """Run the real routing recipe on a synthetic bundle and in-memory DSP."""
    import native_chain_composer as composer

    state, driver, backend, tx = virtual_model(compensation=compensation)
    source = synthetic_profile(tmp_path, monkeypatch, driver, 14)
    backend.add_providers([source])
    backend.composer = composer.compose
    if staged:
        # Exercise START even with this tiny test recipe.
        monkeypatch.setattr(composer.ComposedChain, 'needs_staging', property(lambda self: True))
        backend.start_staged = True
    return state, driver, backend, tx, source.name


def synthetic_profile(tmp_path, monkeypatch, driver, channel, **descriptor):
    import json
    import native_chain_composer as composer
    import native_profiled_carrier_provider as profiled
    from test_plugin_tables import Synthetic, synthetic_bundle

    monkeypatch.setattr(profiled, '_emulator', lambda: Synthetic)
    monkeypatch.setattr(profiled.ProfiledCarrierProvider, 'warm', lambda self: None)
    bundle = synthetic_bundle(tmp_path, monkeypatch)
    if descriptor:
        data = json.loads(bundle.read_text())
        data['descriptor'].update(descriptor)
        bundle.write_text(json.dumps(data))

    service = driver.service

    def masked_writes(native, *, writes=(), read=None):
        if writes:
            driver.check('service')
            driver.calls.append(('write', native.handle, tuple(writes)))
            driver.memory[native.handle].update(composer._shadow(writes))
            return ()
        return service(native, read=read)

    driver.service = masked_writes
    return profiled.ProfiledCarrierProvider(bundle, channel, module_store=tmp_path)


def corrupt_route(driver, fault, *, active=True):
    """Corrupt just the next chain, leaving the old allocation untouched."""
    service = driver.service
    target = driver.sequence + 1
    injected = []

    def read_route(native, *, writes=(), read=None):
        values = service(native, writes=writes, read=read)
        if read and native.handle == target and (target in driver.active) == active:
            memory = driver.memory[target]
            row, word, _ = read
            if fault == 'moving' and row == word == 0:
                # The generic parameter verifier would learn this on its second read.
                injected.append((row, word))
                memory[0, 0] += 1
                return (memory[0, 0], *values[1:])
            if fault == 'last':
                # The synthetic descriptor has a single private row per effect.
                address = max(r for r, _ in memory), 4
            else:
                address = fault
            if (row, word) == address:
                injected.append(address)
                return (values[0] ^ 4, *values[1:])
        return values

    driver.service = read_route
    return injected


@pytest.mark.parametrize('fault', [(0, 7), 'moving', (1, 4), 'last'])
def test_virtual_route_mismatch_in_staging_prevents_start(tmp_path, monkeypatch, fault):
    _, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, False, staged=True)
    corrupt_route(driver, fault, active=False)
    result = tx.load(slot(0, 14), name)
    assert not result.committed and not result.quarantined
    assert not any(c[0] == 'start' for c in driver.calls)
    assert not driver.active and not driver.memory and not backend._leases


def test_live_readback_excludes_running_effect_data(tmp_path, monkeypatch):
    _, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, False, staged=True)
    start = driver.start

    def move_private_word(native):
        start(native)
        memory = driver.memory[native.handle]
        memory[max(row for row, _ in memory), 0x10] += 1

    driver.start = move_private_word
    path = slot(0, 14)
    assert tx.load(path, name).committed
    row = backend._leases[path].provider.base_row
    calls = driver.calls[driver.calls.index(('start', driver.sequence)) + 1:]
    assert ('read', driver.sequence, (row, 4, 1)) in calls
    assert not any(c[0] == 'read' and c[2][:2] == (row, 0x10) for c in calls)


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('pre', [False, True])
@pytest.mark.parametrize('fault', [(0, 7), 'moving', (1, 4), 'last'])
def test_virtual_route_mismatch_at_start_never_publishes(tmp_path, monkeypatch, compensation, pre, fault):
    state, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, compensation, staged=True)
    publish_record_pre(state, 14, pre)
    corrupt_route(driver, fault)
    result = tx.load(slot(0, 14), name)
    assert not result.committed and not result.quarantined
    assert state.get_value(slot(0, 14) + '/EffectName') == ''
    assert ('start', driver.sequence) in driver.calls
    assert driver.calls[-1] == ('destroy', driver.sequence)
    assert not driver.active and not driver.memory and not backend._leases and not backend._pending


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('operation', ['add', 'remove'])
@pytest.mark.parametrize('fault', [(0, 7), 'moving', (1, 4), 'last'])
def test_virtual_route_mismatch_after_swap_restores_previous_chain(
        tmp_path, monkeypatch, compensation, operation, fault):
    state, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, compensation)
    neighbor, path = slot(0, 14), slot(3, 14)
    assert tx.load(path, name).committed
    if operation == 'remove':
        assert tx.load(neighbor, name).committed
        # A reversal must verify the live MON setting, even though the old recipe was REC.
        assert backend.set_record_tap(14, True).status is Outcome.CONFIRMED
        publish_record_pre(state, 14, True)
    previous = backend._chains[(14,)]
    old = previous.native.handle
    before = copy.deepcopy(state.root), copy.deepcopy(backend.publisher.helper.root)
    driver.calls.clear()
    corrupt_route(driver, fault)
    result = tx.unload(neighbor) if operation == 'remove' else tx.load(neighbor, name)
    assert not result.committed and not result.quarantined
    assert (state.root, backend.publisher.helper.root) == before
    assert backend._chains[(14,)] is previous and backend._leases == previous.leases
    assert set(driver.memory) == driver.active == {old}
    new = driver.sequence
    assert [c for c in driver.calls if c[0] == 'swap'] == [('swap', old, new), ('swap', new, old)]
    assert ('read', old, (0, 7, 1)) in driver.calls
    assert driver.calls[-1] == ('destroy', new)
    assert not backend._pending


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('fault', ['refused', 'io', 'session'])
def test_virtual_exception_after_start_retires_or_quarantines(tmp_path, monkeypatch, compensation, fault):
    state, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, compensation, staged=True)
    service = driver.service

    def fail_live_read(native, *, writes=(), read=None):
        if read and native.handle in driver.active and fault != 'session':
            raise OSError(errno.EBUSY if fault == 'refused' else errno.EIO, 'read failed')
        return service(native, writes=writes, read=read)

    driver.service = fail_live_read
    backend.session_valid = lambda: fault != 'session' or not driver.active
    path = slot(0, 14)
    result = tx.load(path, name)
    assert not result.committed and not backend._leases and state.get_value(path + '/EffectName') == ''
    assert ('start', driver.sequence) in driver.calls
    if fault == 'refused':
        assert not result.quarantined and not driver.memory and not driver.active and driver.valid
    else:
        assert result.quarantined and tx.unresolved and not driver.valid
        assert set(driver.memory) == driver.active == {driver.sequence}
        calls = list(driver.calls)
        assert tx.load(path, name).quarantined and driver.calls == calls


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('fault', ['refused', 'wrong_route'])
def test_unconfirmed_reverse_swap_quarantines(tmp_path, monkeypatch, compensation, fault):
    _, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, compensation)
    path = slot(0, 14)
    assert tx.load(path, name).committed
    old = backend._leases[path]
    corrupt_route(driver, (0, 7))
    swap = driver.swap

    def bad_reverse(current, candidate):
        if candidate == old.native and fault == 'refused':
            raise OSError(errno.EINVAL, 'reverse swap refused')
        swap(current, candidate)
        if candidate == old.native:
            driver.memory[candidate.handle][0, 7] = 0

    driver.swap = bad_reverse
    result = tx.load(slot(2, 14), name)
    assert not result.committed and result.quarantined and not driver.valid
    assert len(driver.memory) == 2 and backend._leases == {path: old}
    calls = list(driver.calls)
    assert tx.unload(path).quarantined and driver.calls == calls


def test_moving_route_during_compensation_change_restores_previous_graph(tmp_path, monkeypatch):
    _, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, True)
    path = slot(0, 14)
    assert tx.load(path, name).committed
    previous, strips = backend._leases[path], driver.strips
    corrupt_route(driver, 'moving')
    assert backend.set_compensation('Long').status is Outcome.FAILED
    assert backend.compensation_setting == 'Medium' and driver.strips == strips
    assert backend._leases[path] is previous
    assert set(driver.memory) == driver.active == {previous.native.handle}


def test_live_tap_readback_cannot_learn_a_transient_mismatch():
    _, _, driver, backend, tx = model()
    assert tx.load(slot(0), 'first').committed
    service = driver.service
    failed = []

    def change_first_tap(native, *, writes=(), read=None):
        values = service(native, writes=writes, read=read)
        if read == (1, 4, 1) and not failed:
            failed.append(read)
            return (0,)
        return values

    driver.service = change_first_tap
    assert backend.set_record_tap(2, True).status is Outcome.FAILED
    memory = driver.memory[backend._leases[slot(0)].native.handle]
    assert (memory[1, 4], memory[10, 4]) == (0, 4) and driver.valid


@pytest.mark.parametrize('compensation', [False, True])
def test_board_refusal_cannot_become_a_lease(tmp_path, monkeypatch, compensation):
    state, driver, backend, tx, name = profiled_virtual_model(tmp_path, monkeypatch, compensation)

    def deny(**kwargs):
        raise PermissionError(errno.EACCES, 'board denied CREATE')

    driver.create = deny
    path = slot(0, 14)
    result = tx.load(path, name)
    assert not result.committed and result.quarantined and not backend.publisher.connected
    assert state.get_value(path + '/EffectName') == ''
    assert not driver.memory and not driver.active and not backend._leases


@pytest.mark.parametrize('setup', [model, delay_model])
def test_session_loss_during_destroy_of_previous_chain(setup):
    _, _, driver, backend, tx = setup()
    assert tx.load(slot(0), 'first').committed
    old = backend._leases[slot(0)].native
    destroy = driver.destroy

    def lose_session(native):
        destroy(native)
        backend.session_valid = lambda: False

    driver.destroy = lose_session
    result = tx.load(slot(1), 'second')
    assert result.committed and result.quarantined and not result.events
    assert not driver.valid and not backend.publisher.connected
    assert [c for c in driver.calls if c[0] == 'destroy'] == [('destroy', old.handle)]


def test_stale_destroy_during_compensated_removal_preserves_publication():
    state, helper, driver, backend, tx = delay_model()
    assert tx.load(slot(0), 'first').committed
    before = copy.deepcopy((state.root, helper.root))
    old = backend._leases[slot(0)].native
    attempts = []

    def stale(native):
        attempts.append(native)
        raise OSError(errno.ESTALE, 'lost instance')

    driver.destroy = stale
    result = tx.unload(slot(0))
    assert result.quarantined and not result.committed and not result.events
    assert (state.root, helper.root) == before
    assert not driver.valid and not backend.publisher.connected
    assert tx.unload(slot(0)).quarantined
    assert attempts == [old]
