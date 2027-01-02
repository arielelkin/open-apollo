"""The chain composer's UAD REC / MON record tap, over synthetic carriers (no UA files, no device).

Evidence: HARDWARE-SESSIONS.md "Results, 2026-10-19: record tap flag"; mixer-engine/RECORD-PRE-EFFECTS.md.
"""
import hashlib
import json
from copy import deepcopy

import pytest

import native_carrier
import native_chain_composer as ncc
import native_profiled_carrier_provider as npc
from native_profiled_carrier_provider import ProfiledCarrierProvider
from test_native_bundles import descriptor
from test_plugin_tables import Synthetic, synthetic_bundle


class Provider(ProfiledCarrierProvider):
    """The composer's view of a profiled provider, built on a made-up carrier."""
    remote_reads = {}
    sample_rate = 48000
    state = None

    def __init__(self, carrier, name):
        self.carrier, self.name, self.input_index = carrier, name, carrier.input_index

    def composition_arguments(self):
        return self.carrier.composition_arguments()

    def observations(self):
        return ((10, 5, (7, 9)),)


@pytest.fixture
def providers(tmp_path, monkeypatch):
    strips = tmp_path / 'dsp'
    strips.mkdir()
    for name in native_carrier.STRIP_MODULES:
        (strips / f'{name}.bill').write_bytes(name.encode())
    monkeypatch.setattr(native_carrier, 'DSPDIR', str(strips))

    def make(count, first=0):
        return [Provider(native_carrier.GeneratedOrdinaryCarrier(
            descriptor(tmp_path), {'shadow': {'0x5': 7, '0x6': 9}}, input_index=first,
            module_store=tmp_path), f'Test {i}') for i in range(count)]
    return make


CASES = [(1, (0,), None), (2, (0,), None), (3, (0,), None), (4, (0,), None),
         (2, (0,), (1, 3)), (3, (2,), (0, 2, 3)), (1, (0, 1), None), (4, (2, 3), None)]


def digest(chain):
    # Keep the original command and observation digests. Only these two new
    # reads were absent from the recorded REC recipe.
    added = ((0, 7, (native_carrier.MIC_CARRIER,)), (*ncc.MON_TAP, (0,)))
    assert all(chain.observations.count(o) == 1 for o in added)
    original = tuple(o for o in chain.observations if o not in added)
    return hashlib.sha256(repr((sorted(chain.arguments.items()), original)).encode()).hexdigest()[:16]


# Today's recipe (UAD REC), recorded before the record tap became a parameter.
GOLDEN = ['3d7bf4ffe95125e5', '0c49ecbcc64d7234', 'cd48208029ab71d1', '448561a19991857b',
          '0c49ecbcc64d7234', '4e6e5af21882912d', 'ab79678d05b363e1', 'f6a146fac3bb922f']


@pytest.mark.parametrize('case', range(len(CASES)))
def test_rec_is_todays_recipe(providers, case):
    count, channels, slots = CASES[case]
    chain = ncc.compose(providers(count, channels[0]), channels=channels, slots=slots)
    assert digest(chain) == GOLDEN[case]
    assert digest(ncc.compose(providers(count, channels[0]), channels=channels, slots=slots,
                              record_pre_effects=False)) == GOLDEN[case]


def words(chain):
    return ncc._shadow(chain.arguments['commands'])


@pytest.mark.parametrize('case', range(len(CASES)))
def test_mon_moves_the_tap_to_the_mic_strip(providers, case):
    count, channels, slots = CASES[case]
    rec = ncc.compose(providers(count, channels[0]), channels=channels, slots=slots)
    mon = ncc.compose(providers(count, channels[0]), channels=channels, slots=slots, record_pre_effects=True)
    native_carrier.check(mon.arguments['private_rows'], list(mon.arguments['commands']))
    before, after = words(rec), words(mon)
    bases = [effect.base_row for effect in mon.effects]
    assert before.get(ncc.MON_TAP, 0) == 0 and after[ncc.MON_TAP] == ncc.RECORD_TAP
    assert before[bases[-1], 4] & ncc.RECORD_TAP
    assert all(not after[base, 4] & ncc.RECORD_TAP for base in bases)
    assert {k for k in after if after[k] != before.get(k)} == {ncc.MON_TAP, (bases[-1], 4)}
    assert (*ncc.MON_TAP, (ncc.RECORD_TAP,)) in mon.observations
    assert all((base, 4, (after[base, 4],)) in mon.observations for base in bases)
    assert mon.arguments['private_rows'] == rec.arguments['private_rows']


@pytest.mark.parametrize('pre', [False, True])
@pytest.mark.parametrize('count', [1, 3])
def test_live_plan_writes_the_composed_words_outside_the_directory(providers, pre, count):
    chain = ncc.compose(providers(count), channels=(0,))
    plan = chain.record_tap_plan(pre)
    target = words(ncc.compose(providers(count), channels=(0,), record_pre_effects=pre))
    written = ncc._shadow(plan.writes)
    assert written == {key: target.get(key, 0) for key in written}
    assert set(written) == {ncc.MON_TAP} | {(effect.base_row, 4) for effect in chain.effects}
    native_carrier.check(chain.arguments['private_rows'], list(plan.writes))
    assert all(row != 0 for row, _ in written)   # never the chain head / directory
    assert plan.observations == tuple((row, word, (value,)) for (row, word), value in sorted(written.items()))
    assert plan.values == {'RecordPreEffects': pre}


def test_record_pre_effects_must_be_bool(providers):
    with pytest.raises(ValueError):
        ncc.compose(providers(1), channels=(0,), record_pre_effects=1)


def test_meter_reads_follow_each_effect_into_its_composed_rows(providers):
    effects = providers(2)
    for p in effects:
        p.remote_reads = p.carrier.remote_reads   # the descriptor's one 8-word row
    chain = ncc.compose(effects, channels=(0,))
    assert len({e.base_row for e in chain.effects}) == 2
    for e in chain.effects:
        reads = e.remote_reads
        assert reads.get(('floats', 5)) == reads.get(('ints', 5)) == (e.base_row, 5)
        assert reads.get(('opcode', 519, 6, 2, 1)) == (e.base_row, 6)
        for outside in (('floats', 8), ('floats', 1 << 24 | 5), ('opcode', 519, 6, 3, 1),
                        ('opcode', 519, 6, 0, 1), ('opcode', 519, 6, 1, 0), ('opcode', 518, 6, 1, 1),
                        ('floats', -1), ('floats', '5')):
            assert reads.get(outside) is None


def test_tagged_meter_ids_address_their_row():
    reads = native_carrier.MeterReads((95, 146, 32))
    assert reads.get(('floats', 34)) == (10, 34)                  # untagged: row 0
    assert reads.get(('floats', 0x01000008)) == (11, 8)           # row 1, word 8
    assert reads.get(('opcode', 519, 0x0200001f, 1, 1)) == (12, 31)
    assert reads.get(('floats', 0x03000000)) is None              # no row 3
    assert reads.rebased(20).get(('floats', 0x01000008)) == (21, 8)


@pytest.mark.parametrize('count,channels,pair', [(1, (14,), (0x18, 32)), (3, (17,), (0x1b, 32)),
                                                 (2, (14, 15), (0x18, 0x19)), (1, (16, 17), (0x1a, 0x1b))])
@pytest.mark.parametrize('pre', [False, True])
def test_a_virtual_input_chain_carries_the_input_strip(providers, count, channels, pair, pre):
    """Virtual 1-4: head word 7 is the Input Strip (0x83E), rows 1-5 its m0 and commons, the
    effects follow at row 6, and the driver gets DSP inputs 0x18-0x1b."""
    chain = ncc.compose(providers(count, channels[0]), channels=channels, record_pre_effects=pre)
    analog = ncc.compose(providers(count, 0), channels=(0,) if len(channels) == 1 else (0, 1),
                         record_pre_effects=pre)
    rows, commands = chain.arguments['private_rows'], list(chain.arguments['commands'])
    native_carrier.check(rows, commands)
    assert chain.arguments['input_pair'] == pair
    assert rows[1:6] == tuple(native_carrier.input_strip_rows())
    assert len(rows) == len(analog.arguments['private_rows']) - 4
    assert [e.base_row for e in chain.effects] == [e.base_row - 4 for e in analog.effects]
    assert rows[6][2] == native_carrier.L(0, 8)                     # first effect root -> head[8]
    w, a = words(chain), words(analog)
    assert w[0, 7] == native_carrier.INPUT_CARRIER and a[0, 7] == native_carrier.MIC_CARRIER
    for composed, image in ((chain, w), (analog, a)):
        assert (0, 7, (image[0, 7],)) in composed.observations
        taps = composed.record_tap_plan(pre).observations
        assert len(taps) == count + 1 and all(o in composed.observations for o in taps)
        assert all(image.get((row, word), 0) == value for row, word, (value,) in taps)
    assert {(r, k): v for (r, k), v in w.items() if r == 1} == {
        (1, 0): 0x40000000, (1, 1): len(channels), (1, 2): len(channels), (1, 5): 256,
        (1, 8): 0, (1, 16): 200, (1, 22): 0x3a888889, (1, 25): 0x3b83126f,
        **({ncc.MON_TAP: ncc.RECORD_TAP} if pre else {})}
    # each effect's words are the analog chain's, four rows down
    assert {(r - 4, k): v for (r, k), v in a.items() if r >= 10} == {k: v for k, v in w.items() if k[0] >= 6}
    assert [e.slot for e in chain.effects] == [f'/devices/0/inputs/{channels[0]}/effects/{i}' for i in range(count)]


@pytest.mark.parametrize('channels', [(15, 16), (18,), (4,), (13, 14), (1, 2)])
def test_inputs_without_a_native_strip_or_pair_are_refused(providers, channels):
    with pytest.raises(ValueError):
        ncc.compose(providers(1, 0), channels=channels)


def _writes_reference(words):
    """The original per-group re-sort: the output _writes must keep."""
    result = []
    for row in sorted({r for r, _ in words}):
        pending = {w: v for (r, w), v in words.items() if r == row}
        while pending:
            first = min(pending)
            group = {w: pending.pop(w) for w in sorted(pending) if w <= first + 32}
            result.extend(native_carrier.write(row, group))
    return tuple(result)


@pytest.mark.parametrize('seed', range(20))
def test_writes_groups_words_as_before(seed):
    import random
    rng = random.Random(seed)
    words = {(rng.randrange(10, 14), rng.randrange(0, 400)): rng.randrange(1 << 32) for _ in range(rng.randrange(1, 300))}
    assert ncc._writes(words) == _writes_reference(words)


def test_a_large_startup_composes_in_linear_time():
    """ENGL E765 RT has 530k startup words; the old per-group re-sort took minutes."""
    import time
    words = {(10 + r, w): w & 0xffff for r in range(3) for w in range(0, 530000 // 3 * 3, 3)}
    start = time.monotonic()
    commands = ncc._writes(words)
    assert time.monotonic() - start < 5
    assert len(ncc._shadow(commands)) == len(words)


@pytest.mark.parametrize('channels', [(0,), (0, 1), (14,), (14, 15)])
def test_retained_profiled_edits_follow_the_slot_through_rebuilds(tmp_path, monkeypatch, channels):
    """The actual profiled provider, its accepted state and a made-up setter."""
    bundle = synthetic_bundle(tmp_path, monkeypatch)
    monkeypatch.setattr(npc, '_emulator', lambda: Synthetic)
    data = json.loads(bundle.read_text())
    kind = ProfiledCarrierProvider
    if len(channels) == 2:
        kind = npc.StereoProfiledCarrierProvider
        data.update(layout='stereo', carrier_channels=2)
        data['descriptor'].update(io=[2, 2], configured_input_channels=2)
    data['hardware_observation_overrides'] = [dict(row=10, offset=0x301,
                                                   source_values=[75], observed_values=[76])]
    data['dynamic_observation_refs'] = [[10, 0x101]]
    source = kind(bundle, channels[0], data=data, module_store=tmp_path)
    source.reset()
    neighbor = deepcopy(source)
    effect, = ncc.compose([source], channels=channels, slots=(2,)).effects
    # Host bypass is a separate, unsupported operation on a profiled insert.
    with pytest.raises(ValueError, match='captured parameter field required'):
        effect.snapshot('Power')
    with pytest.raises(ValueError, match='captured parameter field required'):
        effect.plan_control('Power', False)
    live = {}
    for index, value in [(1, 0.25), (5, 0.0)]:
        field = f'parameters/{index}/NormalizedValue'
        prior = effect.snapshot(field)
        proposal = effect.plan_control(field, value)
        effect.plan_restore(prior, proposal)
        effect.accept(proposal)
        live.update(ncc._shadow(proposal.writes))
    initial = effect.initial(None)
    assert initial.power is True
    assert initial.parameters[1]['properties']['NormalizedValue']['value'] == 0.25
    assert initial.parameters[5]['properties']['StringValue']['value'] == 'Off'
    accepted = source.state.shadow_dict()
    assert live == {(effect.base_row, w): v for w, v in accepted.items()}
    assert accepted[0x301] == 75 and accepted[0x305] == 0
    for preceding, slots in [([neighbor], (0, 2)), ([], (2,))]:
        source = deepcopy(source)
        chain = ncc.compose([*preceding, source], channels=channels, slots=slots)
        retained = chain.effects[-1]
        assert retained.initial(None) == initial
        assert source.cap is None
        row = retained.base_row
        assert row == effect.base_row + len(preceding)
        image = words(chain)
        if preceding:
            assert image[effect.base_row, 0x10] == 6 and (effect.base_row, 0x301) not in image
        written = {w: v for (r, w), v in image.items() if r == row and w not in (0, 1, 2, 4)}
        checked = {offset+i: v for r, offset, values in chain.observations if r == row
                   for i, v in enumerate(values) if offset+i not in (0, 1, 2, 4)}
        assert written == accepted
        assert checked == {w: (76 if w == 0x301 else v) for w, v in accepted.items() if w != 0x101}


def test_composition_keeps_calibration_out_of_startup_writes(tmp_path, monkeypatch):
    bundle = synthetic_bundle(tmp_path, monkeypatch)
    data = json.loads(bundle.read_text())
    data['hardware_observation_overrides'] = [dict(row=10, offset=0x10,
                                                   source_values=[6], observed_values=[8])]
    source = ProfiledCarrierProvider(bundle, data=data, module_store=tmp_path)
    chain = ncc.compose([source], channels=(0,))
    assert (10, 0x10, (8,)) in chain.observations
    assert words(chain)[10, 0x10] == 6


def test_retained_switch_keeps_its_private_row_readback(tmp_path, monkeypatch):
    class Switch(Synthetic):
        def set_control(self, index, value):
            if index != 5:
                return super().set_control(index, value)
            self.values[index] = value
            self.events.append(['write', 0x01000000, [value]])

    bundle = synthetic_bundle(tmp_path, monkeypatch)
    monkeypatch.setattr(npc, '_emulator', lambda: Switch)
    data = json.loads(bundle.read_text())
    data['descriptor']['rows'].append([2, 2, 0x310, 0])
    source = ProfiledCarrierProvider(bundle, data=data, module_store=tmp_path)
    source.reset()
    neighbor = deepcopy(source)
    for index, value in [(5, 0.0), (1, 0.25)]:
        plan = source.plan_control(f'parameters/{index}/NormalizedValue', value)
        if index == 5:
            assert plan.observations == ((11, 0, (0,)),)
        source.accept(plan)
    chain = ncc.compose([neighbor, deepcopy(source)], channels=(0,))
    row = chain.effects[1].base_row
    assert words(chain)[row+1, 0] == 0
    assert (row+1, 0, (0,)) in chain.observations
    assert (row, 0x310) not in words(chain)


def _profiled_transactions(tmp_path, monkeypatch, tables):
    from plugin_native_chain import NativeChainBackend
    from plugin_transactions import PluginTransactions
    from profiled_bundle_registry import LazyProvider, ProfiledProviders, _Bundle
    from test_plugin_native_chain import DelayDriver, model, slot
    from test_plugin_tables import learn, table_capture

    class Driver(DelayDriver):
        def service(self, native, *, writes=(), read=None):
            if writes:  # profiled commands include masked multi-word writes
                self.memory[native.handle].update(ncc._shadow(writes))
                return ()
            return super().service(native, read=read)

    bundle = synthetic_bundle(tmp_path, monkeypatch)
    if tables:
        header, data = learn()
        table_capture.write(table_capture.sidecar_path(bundle),
                            dict(header, bundle_sha256=npc._bundle_sha256(bundle)), data)
        monkeypatch.setattr(npc, '_emulator', lambda: pytest.fail('passing tables bypass the emulator'))
    else:
        monkeypatch.setattr(npc, '_emulator', lambda: Synthetic)
    monkeypatch.setattr(ProfiledCarrierProvider, 'warm', lambda self: None)
    template = LazyProvider(_Bundle(bundle, 'UAD Synthetic', 'mono'), ProfiledCarrierProvider, 2, tmp_path)
    offered = ProfiledProviders([template])
    path = slot(2)
    power, output = 'parameters/5/NormalizedValue', 'parameters/4/NormalizedValue'

    def load(compensation, power_edits=()):
        publisher = model()[3].publisher
        backend = NativeChainBackend(publisher, Driver(), offered, composer=offered.composer,
                                     replacement=True, compensation_supported=compensation)
        tx = PluginTransactions(publisher, backend)
        assert tx.load(path, template.name).committed
        for value in power_edits:
            assert tx.control(path, power, value).committed
        return backend, tx

    return load, template.name, path, power, output


@pytest.mark.parametrize('tables', [False, True])
def test_read_refusal_leaves_lazy_setter_untouched(tmp_path, monkeypatch, tables):
    import errno
    from test_plugin_native_chain import slot

    load, name, path, power, output = _profiled_transactions(tmp_path, monkeypatch, tables)
    backend, tx = load(False)
    with monkeypatch.context() as fault:
        def refuse_read(native, *, read, **kwargs):
            assert read
            raise OSError(errno.EAGAIN, 'read unavailable')
        fault.setattr(backend.driver, 'service', refuse_read)
        result = tx.control(path, power, 1.0)
        assert result.error and not result.quarantined
    assert tx.load(slot(0), name).committed
    assert tx.control(path, output, 0.5).committed
    lease = backend._leases[path]
    memory = backend.driver.memory[lease.native.handle]
    assert tuple(memory[lease.provider.base_row, w] for w in (0x200, 0x201, 0x10, 0x20)) == (
        0, 0x3f800000, 7, 7)


@pytest.mark.parametrize('tables', [False, True])
@pytest.mark.parametrize('target', [1., 0.])
def test_failed_publication_cannot_claim_an_unproved_restore(tmp_path, monkeypatch, tables, target):
    from test_plugin_native_chain import slot

    load, name, path, power, output = _profiled_transactions(tmp_path, monkeypatch, tables)
    backend, tx = load(False)
    # Power displays On before its first write latches a hidden gate.
    # On gives an empty inverse. Off then On would restore the wrong gain.
    if not target:
        assert tx.control(path, output, .5).committed
    tx.publication_fault = lambda stage: (_ for _ in ()).throw(RuntimeError('injected'))
    result = tx.control(path, power, target)
    assert result.error and result.quarantined
    tx.publication_fault = None
    assert not tx.load(slot(0), name).committed


@pytest.mark.parametrize('tables', [False, True])
def test_confirmed_inverse_preserves_other_setters_and_counter(tmp_path, monkeypatch, tables):
    from test_plugin_native_chain import slot

    load, name, path, _, output = _profiled_transactions(tmp_path, monkeypatch, tables)
    backend, tx = load(False, (1.,))
    mic = 'parameters/1/NormalizedValue'
    assert tx.control(path, output, .5).committed
    assert tx.control(path, mic, .3).committed
    assert tx.control(path, 'parameters/3/NormalizedValue', 1.).committed
    tx.publication_fault = lambda stage: (_ for _ in ()).throw(RuntimeError('injected'))
    result = tx.control(path, mic, .2)
    assert result.error and not result.quarantined
    tx.publication_fault = None
    before = backend.driver.memory[backend._leases[path].native.handle][10, 0x10]
    assert tx.load(slot(0), name).committed
    assert tx.control(path, output, .25).committed
    memory = backend.driver.memory[backend._leases[path].native.handle]
    assert (memory[11, 0x200], memory[11, 0x201]) == (0x3f400000, 0)
    assert memory[11, 0x10] == memory[11, 0x20] > before


@pytest.mark.parametrize('compensation', [False, True])
@pytest.mark.parametrize('power_edits', [(0.0, 1.0), (1.0,)])
@pytest.mark.parametrize('tables', [False, True])
def test_next_control_matches_uninterrupted_profiled_insert(tmp_path, monkeypatch, compensation, power_edits, tables):
    from plugin_transactions import Outcome
    from test_plugin_native_chain import slot
    from test_plugin_tables import table_capture

    load, name, path, _, output = _profiled_transactions(tmp_path, monkeypatch, tables)

    def change(pair, value):
        backend, tx = pair
        assert tx.control(path, output, value).committed
        lease = backend._leases[path]
        memory = backend.driver.memory[lease.native.handle]
        return tuple(memory[lease.provider.base_row, w] for w in (0x200, 0x201, 0x10, 0x20))

    reference, rebuilt = load(compensation, power_edits), load(compensation, power_edits)
    backend, tx = rebuilt
    handle = tx.current_remote_handle(path)
    assert tx.load(slot(0), name).committed
    assert backend._leases[path].provider.base_row == 11
    expected = change(reference, 0.5)
    assert expected[:2] == (0x3fc00000, 0)
    assert change(rebuilt, 0.5) == expected

    # A rejected publication rolls back a physical swap. The original setter
    # must keep running, including its atomic counters, through later rebuilds.
    before = backend._leases[path]
    tx.publication_fault = lambda stage: (_ for _ in ()).throw(RuntimeError('injected'))
    failed = tx.load(slot(0), name)
    assert failed.error and not failed.quarantined and backend._leases[path] is before
    assert backend.driver.active == {before.native.handle}
    tx.publication_fault = None
    assert change(rebuilt, 0.25) == change(reference, 0.25)
    with monkeypatch.context() as guard:
        guard.setattr(table_capture.TableCapture if tables else Synthetic, 'format_parameter',
                      lambda *args: pytest.fail('chain validation must use accepted formatter texts'))
        if compensation:
            assert backend.set_compensation('Long').status is Outcome.CONFIRMED
        assert tx.unload(slot(0)).committed
    assert backend._leases[path].provider.base_row == 10
    assert tx.current_remote_handle(path) == handle
    assert change(rebuilt, 0.75) == change(reference, 0.75)

    # Replacing even with the same bundle gets a fresh, untouched Power latch.
    assert tx.load(path, name).committed
    assert tx.current_remote_handle(path) != handle
    assert change(rebuilt, 0.5)[:2] == (0, 0x3f800000)
