"""Native logical inserts backed by explicit, transactionally swapped DSP chains.

The injected private composer owns effect recipes. This adapter owns real physical
instances and maps each stable logical identity to its current instance and rows.
"""
import copy

from dataclasses import dataclass, field
import logging
import re

from plugin_driver import START_REFUSALS, SWAP_REFUSALS
from native_carrier import DSP_INPUTS, MAX_COMMAND_WORDS, VIRTUAL_INPUTS, blocks, input_pair
from plugin_native import NativePluginBackend, _Lease
from plugin_delay import InputLatency, plan_compensation
from plugin_publication import LoadedPlugin, OwnedHandle
from plugin_transactions import (
    ActivateOutcome, FinalizeOutcome, Outcome, PreparedPlugin, PrepareOutcome,
    RetireOutcome, RollbackOutcome,
)

log = logging.getLogger(__name__)

# The live strip delay ioctl always addresses all four Mic inputs.
_RETAINED_INPUTS = (0, 1, 2, 3)


class _UnconfirmedDeviceOperation(RuntimeError):
    pass


@dataclass(frozen=True)
class CompensationOutcome:
    status: Outcome
    setting: str
    inputs: tuple = ()
    detail: str = ''


@dataclass
class _Chain:
    channels: tuple
    native: object
    leases: dict
    sources: dict
    composed: object = None
    route: tuple = ()


@dataclass(frozen=True)
class _Startup:
    arguments: dict
    chunks: tuple
    start_staged: bool


@dataclass
class _Change:
    slot: str
    previous: _Chain | None
    candidate: _Chain
    activated: bool = False
    swapped: bool = False
    start_staged: bool = False


@dataclass
class _BatchChange:
    slot: str
    channels: tuple
    previous: dict
    recipes: dict
    inputs: tuple
    strip_vectors: tuple
    candidates: dict = field(default_factory=dict)
    swapped: list = field(default_factory=list)
    strips_before: object = None
    strips_after: object = None
    activated: bool = False


class NativeChainBackend(NativePluginBackend):
    """One physical chain per input layout, with up to four logical inserts."""

    # Legacy native-mode discovery marker; chain_supported selects chain behavior.
    native_single_insert = True
    chain_supported = True

    def __init__(self, publisher, driver, provider, *, composer, max_inserts=4,
                 record_delay_samples=200, compensation_supported=False,
                 compensation_setting='Medium', start_staged=False, **kwargs):
        super().__init__(publisher, driver, provider, **kwargs)
        # The driver can route a staged chain with no anchor to swap from (UA_PLUGIN_INST_START).
        # Without it a chain whose startup is over one command page cannot go live on an
        # empty input, and such a load is refused instead of showing a silent plug-in.
        self.start_staged = bool(start_staged)
        if not callable(composer) or type(max_inserts) is not int or not 1 <= max_inserts <= 4:
            raise ValueError('explicit composer and bounded insert count required')
        if type(record_delay_samples) is not int or not 0 <= record_delay_samples < 2048:
            raise ValueError('bounded explicit carrier delay required')
        self.composer, self.max_inserts = composer, max_inserts
        self.record_delay_samples = record_delay_samples
        self._chains = {}
        self._serial = 0
        if type(compensation_supported) is not bool:
            raise ValueError('explicit compensation capability required')
        plan_compensation(compensation_setting, ())
        self.compensation_supported = compensation_supported
        self.compensation_setting = compensation_setting
        self.compensation_inputs = ()
        self._compensating = False
        self._compensation_transition = None

    @staticmethod
    def _compensation_io(operation, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except Exception as error:
            raise _UnconfirmedDeviceOperation('device operation unconfirmed') from error

    @staticmethod
    def _live_observations(composed):
        """Only the chain directory and the strip and effect widths and taps stay fixed.
        Other startup words can become delay pointers, LFO phases or other DSP state."""
        heads = {getattr(effect, 'base_row', None) for effect in composed.effects} | {1}
        return tuple(o for o in composed.observations if o[0] == 0
                     or (o[0] in heads and o[1] in (1, 4)))

    def _verify_route(self, native, observations):
        # A moving routing word is a mismatch even if the handle was previously
        # used by an effect that owned a dynamic word at the same address.
        self._validate_observations(observations)
        self._session()
        for row, offset, expected in observations:
            # A stereo provider can repeat a width already in the directory.
            # Compare each span before a later read can overwrite its result.
            words = self._read_spans(native, ((row, offset, expected),))
            for i, value in enumerate(expected):
                if words[row, offset + i] != value:
                    raise ValueError(f'native route differs at row {row} word {offset + i}')
        self._session()

    def _verify_startup(self, chain):
        observations = chain.composed.observations
        if chain.route:
            self._verify_route(chain.native, chain.route)
            route = {(row, offset) for row, offset, _ in chain.route}
            observations = tuple(o for o in observations if (o[0], o[1]) not in route)
        if observations:
            self._observe(chain.native, observations)

    def _verify_live(self, chain):
        if chain.route:
            self._verify_route(chain.native, chain.route)
        else:
            # Preserve the readback contract for composers without header observations.
            self._observe(chain.native, chain.composed.observations)

    def _restore_swap(self, previous, candidate):
        self._session()
        self._swap(candidate.native, previous.native)
        if previous.route:
            self._verify_route(previous.native, previous.route)

    def _start(self, candidate):
        try:
            return self.driver.start(candidate)
        except OSError as error:
            if error.errno in START_REFUSALS:
                raise ValueError(f'driver refused to start the staged chain: {error.strerror}') from error
            raise _UnconfirmedDeviceOperation('device operation unconfirmed') from error
        except ValueError:
            raise
        except Exception as error:
            raise _UnconfirmedDeviceOperation('device operation unconfirmed') from error

    def _swap(self, current, candidate):
        """Route `candidate` in place of `current`. A swap the driver refused before acting
        (plugin_driver.SWAP_REFUSALS) changed nothing: a ValueError, so the change rolls back
        normally instead of leaving every slot quarantined."""
        try:
            return self.driver.swap(current, candidate)
        except OSError as error:
            if error.errno in SWAP_REFUSALS:
                raise ValueError(f'driver refused the swap: {error.strerror}') from error
            raise _UnconfirmedDeviceOperation('device operation unconfirmed') from error
        except ValueError:
            raise
        except Exception as error:
            raise _UnconfirmedDeviceOperation('device operation unconfirmed') from error

    def _group(self, channels):
        groups = []
        for channel in channels:
            path = f'/devices/0/inputs/{channel}/DelayCompGroup'
            value = self.publisher.state.get_value(path) if self.publisher.state.path_exists(path) else 0
            if type(value) is not int or not -1 <= value < 32:
                raise ValueError('invalid input compensation group')
            groups.append(value)
        if len(set(groups)) != 1:
            raise ValueError('linked inputs have different compensation groups')
        return groups[0]

    @staticmethod
    def _latency(sources):
        values = [getattr(source, 'descriptor_latency_samples', None) for source in sources.values()]
        if any(type(value) is not int or not 0 <= value <= 0x7fffffff for value in values):
            raise ValueError('authoritative descriptor latency required')
        return sum(values)

    def _record_pre(self, channels, override=None):
        """UAD MON (True) or REC for a chain: its first input's RecordPreEffects, as published
        (Console writes both inputs of a pair). `override` maps channels to a proposed value."""
        if override and channels in override:
            return override[channels]
        path = f'/devices/0/inputs/{channels[0]}/RecordPreEffects'
        state = self.publisher.state
        # Older maps without a tap have the composer's fixed REC behavior.
        if not state.path_exists(path):
            return False
        pre = state.get_value(path)
        if type(pre) is not bool:
            raise ValueError('unknown recording policy on the native chain')
        return pre

    def _input_latency(self, channels, sources, record_pre=None):
        latency = self._latency(sources)
        # UAD MON records ahead of the inserts: no plug-in latency on the record path.
        record = 0 if self._record_pre(channels, record_pre) else latency
        return InputLatency(channels, latency, record, self._group(channels))

    def _compensation_plan(self, setting, record_pre=None):
        sources = {}
        for channels, chain in self._chains.items():
            self._current(chain)
            sources[channels] = chain.sources
        return self._plan_inputs(setting, sources, _RETAINED_INPUTS, record_pre)

    def _plan_inputs(self, setting, sources, retained_inputs, record_pre=None):
        if (type(retained_inputs) is not tuple or any(type(c) is not int for c in retained_inputs)
                or retained_inputs not in ((0, 1), _RETAINED_INPUTS)):
            raise ValueError('unsupported retained input layout')
        inputs, occupied = [], set()
        for channels, providers in sources.items():
            if any(c not in retained_inputs and c not in VIRTUAL_INPUTS for c in channels):
                raise ValueError('chain targets an absent input')
            inputs.append(self._input_latency(channels, providers, record_pre))
            occupied.update(channels)
        inputs.extend(InputLatency((channel,), 0, 0, self._group((channel,)))
                      for channel in retained_inputs if channel not in occupied)
        planned = plan_compensation(setting, inputs)
        return planned, self._strip_vectors(planned, retained_inputs)

    def _strip_vectors(self, inputs, retained_inputs):
        """Virtual chains participate in alignment but carry their own delays."""
        values = {}
        for item in inputs:
            for channel in item.channels:
                if channel in VIRTUAL_INPUTS:
                    continue
                if channel in values:
                    raise ValueError('duplicate retained input delay')
                values[channel] = self._delay_values(item)
        if values.keys() != set(retained_inputs):
            raise ValueError('retained input delays differ from layout')
        return tuple(zip(*(values[channel] for channel in retained_inputs)))

    def set_compensation(self, setting):
        """Rebuild every chain and retained strip under one validated policy.

        Caller must serialize this with plugin transactions and publish the setting
        only after CONFIRMED. Indeterminate results require session quarantine.
        """
        if not self.compensation_supported or self._pending or self._compensating:
            return CompensationOutcome(Outcome.FAILED, setting, detail='Compensation transaction unavailable')
        prepared = []
        try:
            self._session()
            inputs, expected = self._compensation_plan(setting)
            by_channels = {item.channels: item for item in inputs}
            # All recipe/metadata checks happen before any device operation.
            for channels, previous in self._chains.items():
                sources = self._candidate_sources(previous.sources)
                composed, startup, ordered = self._compose(sources, channels, by_channels[channels])
                retained = self._retained(composed, ordered, previous, None)
                prepared.append((previous, sources, composed, startup, ordered, retained))
        except Exception:
            log.exception('native chain: compensation policy %r refused', setting)
            return CompensationOutcome(Outcome.FAILED, setting, detail='Compensation policy validation failed')
        self._compensating = True
        candidates, swapped, strips_before, strips_after = [], [], None, None
        self._compensation_transition = candidates
        try:
            strips_before = self._compensation_io(self.driver.strip_delays)
            for previous, sources, composed, startup, ordered, retained in prepared:
                candidate = self._compensation_io(self._create_candidate, startup, composed, sources,
                                                  ordered, previous, None, 0, retained)
                candidates.append((previous, candidate))
                self._verify_startup(candidate)
            strips_after = self._compensation_io(self.driver.strip_delays, strips_before, record=expected[0],
                                                    monitor=expected[1], capacity=expected[2])
            if (strips_after.record, strips_after.monitor, strips_after.capacity) != expected:
                raise ValueError('retained strip compensation readback differs')
            for previous, candidate in candidates:
                self._current(previous)
                self._swap(previous.native, candidate.native)
                swapped.append((previous, candidate))
            # Observe after activation as well, before replacing any row adapters.
            for _, candidate in candidates:
                self._verify_live(candidate)
        except ValueError as error:
            # A confirmed readback/validation failure is reversible. Driver I/O
            # exceptions are handled separately because their effect is unknown.
            log.warning('native chain: compensation %r refused: %s', setting, error)
            try:
                self._session()
                for previous, candidate in reversed(swapped):
                    self._restore_swap(previous, candidate)
                if strips_after is not None:
                    restored = self._compensation_io(self.driver.strip_delays, strips_after, record=strips_before.record,
                        monitor=strips_before.monitor, capacity=strips_before.capacity)
                    if (restored.record, restored.monitor, restored.capacity) != (
                            strips_before.record, strips_before.monitor, strips_before.capacity):
                        raise ValueError('retained strip restoration differs')
                for _, candidate in reversed(candidates):
                    self._compensation_io(self.driver.destroy, candidate.native)
            except Exception:
                self.invalidate()
                return CompensationOutcome(Outcome.INDETERMINATE, setting, inputs,
                    'Compensation restoration unconfirmed')
            self._compensating = False
            self._compensation_transition = None
            return CompensationOutcome(Outcome.FAILED, setting, inputs, 'Previous compensation restored')
        except Exception:
            log.exception('native chain: compensation %r device operation raised', setting)
            self.invalidate()
            return CompensationOutcome(Outcome.INDETERMINATE, setting, inputs,
                'Compensation device operation unconfirmed')
        # The new graph is authoritative only once all swaps and reads succeeded.
        for previous, candidate in candidates:
            self._install(previous, candidate)
        self.compensation_setting = setting
        self.compensation_inputs = inputs
        try:
            for previous, _ in candidates:
                self._compensation_io(self.driver.destroy, previous.native)
        except Exception:
            self.invalidate()
            return CompensationOutcome(Outcome.INDETERMINATE, setting, inputs,
                'Previous compensation chain retirement unconfirmed')
        self._compensating = False
        self._compensation_transition = None
        return CompensationOutcome(Outcome.CONFIRMED, setting, inputs)

    @staticmethod
    def _delay_values(item):
        return item.record, item.monitor, item.capacity

    def _plan_batch(self, slot, channels, sources, record_pre=None):
        current, _ = self._compensation_plan(self.compensation_setting)
        old_plan = {item.channels: item for item in current}
        prospective = {key: chain.sources for key, chain in self._chains.items() if key != channels}
        if sources:
            prospective[channels] = sources
        inputs, vectors = self._plan_inputs(self.compensation_setting, prospective, _RETAINED_INPUTS, record_pre)
        planned = {item.channels: item for item in inputs}
        affected = [channels] + [key for key in self._chains if key != channels
            and self._delay_values(old_plan[key]) != self._delay_values(planned[key])]
        previous = {key: self._chains.get(key) for key in affected}
        recipes = {}
        for key in affected:
            if key not in prospective:
                continue
            providers = self._candidate_sources(prospective[key])
            composed, startup, ordered = self._compose(providers, key, planned[key],
                                                       self._record_pre(key, record_pre))
            retained = self._retained(composed, ordered, previous[key], slot if key == channels else None)
            recipes[key] = providers, composed, startup, ordered, retained
        return _BatchChange(slot, channels, previous, recipes, inputs, vectors)

    def _allocate_batch(self, change, serial):
        self._pending[change.channels] = change
        try:
            change.strips_before = self._compensation_io(self.driver.strip_delays)
            for key, (sources, composed, startup, ordered, retained) in change.recipes.items():
                candidate = self._compensation_io(self._create_candidate, startup, composed, sources, ordered,
                    change.previous[key], change.slot if key == change.channels else None, serial, retained)
                change.candidates[key] = candidate
                self._verify_startup(candidate)
        except ValueError as error:
            log.warning('native chain: allocation refused on %s: %s', change.slot, error)
            return Outcome.FAILED
        except Exception:
            log.exception('native chain: allocation on %s raised', change.slot)
            self.invalidate()
            return Outcome.INDETERMINATE
        return Outcome.CONFIRMED

    def _activate_batch(self, change):
        try:
            self._session()
            for previous in change.previous.values():
                if previous:
                    self._current(previous)
            expected = change.strip_vectors
            change.strips_after = self._compensation_io(self.driver.strip_delays,
                change.strips_before, record=expected[0], monitor=expected[1], capacity=expected[2])
            if (change.strips_after.record, change.strips_after.monitor, change.strips_after.capacity) != expected:
                raise ValueError('topology strip compensation differs')
            for key, candidate in change.candidates.items():
                previous = change.previous[key]
                if previous:
                    self._swap(previous.native, candidate.native)
                    change.swapped.append(key)
                elif change.recipes[key][2].start_staged:
                    # Nothing to swap from: route the staged chain itself.
                    self._start(candidate.native)
            for candidate in change.candidates.values():
                self._verify_live(candidate)
            change.activated = True
        except ValueError as error:
            log.warning('native chain: activation on %s refused: %s', change.slot, error)
            return ActivateOutcome(Outcome.FAILED, previous_retained=True)
        except Exception:
            log.exception('native chain: activation on %s raised', change.slot)
            self.invalidate()
            return ActivateOutcome(Outcome.INDETERMINATE)
        return ActivateOutcome(Outcome.CONFIRMED, previous_retained=True)

    def _rollback_batch(self, change):
        try:
            self._session()
            for key in reversed(change.swapped):
                self._restore_swap(change.previous[key], change.candidates[key])
            if change.strips_after is not None:
                before = change.strips_before
                restored = self._compensation_io(self.driver.strip_delays, change.strips_after,
                    record=before.record, monitor=before.monitor, capacity=before.capacity)
                if (restored.record, restored.monitor, restored.capacity) != (
                        before.record, before.monitor, before.capacity):
                    raise ValueError('topology strip restoration differs')
            for candidate in reversed(tuple(change.candidates.values())):
                self._compensation_io(self.driver.destroy, candidate.native)
        except Exception:
            log.exception('native chain: rollback on %s failed', change.slot)
            self.invalidate()
            return RollbackOutcome(Outcome.INDETERMINATE)
        del self._pending[change.channels]
        return RollbackOutcome(Outcome.CONFIRMED, True, True)

    def _commit_batch(self, change):
        try:
            for key, previous in change.previous.items():
                self._install(previous, change.candidates.get(key))
            self.compensation_inputs = change.inputs
            for previous in change.previous.values():
                if previous:
                    self._compensation_io(self.driver.destroy, previous.native)
        except Exception:
            log.exception('native chain: commit on %s failed', change.slot)
            self.invalidate()
            return Outcome.INDETERMINATE
        del self._pending[change.channels]
        return Outcome.CONFIRMED

    def _prepare_compensated(self, slot, channels, sources, old):
        try:
            change = self._plan_batch(slot, channels, sources)
        except Exception as error:
            log.exception('native chain: compensation plan refused a load on %s', slot)
            return PrepareOutcome(Outcome.FAILED, detail='Prospective compensation validation failed'
                                  + (f': {error}' if isinstance(error, ValueError) else ''))
        self._serial += 1
        status = self._allocate_batch(change, self._serial)
        candidate = change.candidates.get(channels)
        prepared = (PreparedPlugin(change, candidate.leases[slot].loaded,
                    old.loaded.handle if old else None) if candidate else None)
        if status is Outcome.FAILED and prepared is None:
            if self._rollback_batch(change).status is not Outcome.CONFIRMED:
                status = Outcome.INDETERMINATE
        return PrepareOutcome(status, prepared, '' if status is Outcome.CONFIRMED else
                              'Prospective chain allocation/readback failed')

    def _retire_compensated(self, slot, handle, previous):
        try:
            sources = {path: source for path, source in previous.sources.items() if path != slot}
            change = self._plan_batch(slot, previous.channels, sources)
        except Exception:
            log.exception('native chain: compensation plan refused a removal on %s', slot)
            return RetireOutcome(Outcome.FAILED, handle, previous_retained=True,
                                 detail='Surviving compensation validation failed')
        status = self._allocate_batch(change, 0)
        if status is Outcome.CONFIRMED:
            status = self._activate_batch(change).status
        if status is Outcome.FAILED:
            rollback = self._rollback_batch(change)
            if rollback.status is Outcome.CONFIRMED:
                return RetireOutcome(Outcome.FAILED, handle, previous_retained=True)
            status = Outcome.INDETERMINATE
        if status is Outcome.CONFIRMED:
            status = self._commit_batch(change)
        return RetireOutcome(status, handle, retired=status is Outcome.CONFIRMED)

    def set_record_tap(self, channel, pre):
        """UAD REC (False) / MON (True) on the chain whose first input is `channel`.

        Caller must serialize this with plugin transactions and publish RecordPreEffects only
        after CONFIRMED; INDETERMINATE requires session quarantine. With no such chain nothing
        changes on the device: a chain composed later reads the published value."""
        def outcome(status, detail=''):
            return CompensationOutcome(status, self.compensation_setting, self.compensation_inputs, detail)
        chain = next((chain for key, chain in self._chains.items() if key[0] == channel), None)
        if type(pre) is not bool:
            return outcome(Outcome.FAILED, 'Record tap must be true or false')
        if chain is None:
            return outcome(Outcome.CONFIRMED)
        if self._pending or self._compensating:
            return outcome(Outcome.FAILED, 'A native chain transition is pending')
        try:
            self._current(chain)
            if self.compensation_supported:
                def delays(override):
                    inputs, _ = self._compensation_plan(self.compensation_setting, override)
                    return [self._delay_values(item) for item in inputs]
                if delays(None) != delays({chain.channels: pre}):
                    return outcome(*self._rebuild_record_tap(chain, pre))
            tap = chain.composed.record_tap_plan(pre)
            restore = chain.composed.record_tap_plan(self._record_pre(chain.channels))
        except Exception:
            log.exception('native chain: record tap on input %d refused', channel)
            return outcome(Outcome.FAILED, 'Record tap validation failed')
        try:
            self._apply_tap(chain.native, tap)
        except ValueError as error:
            log.warning('native chain: record tap on input %d refused: %s', channel, error)
            try:
                self._apply_tap(chain.native, restore)
            except Exception:
                self.invalidate()
                return outcome(Outcome.INDETERMINATE, 'Record tap restoration unconfirmed')
            return outcome(Outcome.FAILED, 'Previous record tap restored')
        except Exception:
            log.exception('native chain: record tap on input %d raised', channel)
            self.invalidate()
            return outcome(Outcome.INDETERMINATE, 'Record tap device operation unconfirmed')
        # A later reversal must check the last confirmed live tap, which may
        # have changed since this chain was composed.
        updates = {(row, offset): values for row, offset, values in tap.observations}
        chain.route = tuple((row, offset, updates.get((row, offset), values))
                            for row, offset, values in chain.route)
        return outcome(Outcome.CONFIRMED)

    def _apply_tap(self, native, plan):
        self._session()
        self._compensation_io(self.driver.service, native, writes=plan.writes)
        self._verify_route(native, plan.observations)

    def _rebuild_record_tap(self, chain, pre):
        """The record delay moves with the tap: a new chain through the topology batch."""
        label = f'/devices/0/inputs/{chain.channels[0]}/RecordPreEffects'
        try:
            change = self._plan_batch(label, chain.channels, chain.sources, {chain.channels: pre})
        except Exception:
            log.exception('native chain: record tap compensation refused on %s', label)
            return Outcome.FAILED, 'Record tap compensation validation failed'
        status = self._allocate_batch(change, 0)
        if status is Outcome.CONFIRMED:
            status = self._activate_batch(change).status
        if status is Outcome.FAILED:
            if self._rollback_batch(change).status is Outcome.CONFIRMED:
                return Outcome.FAILED, 'Previous record tap restored'
            status = Outcome.INDETERMINATE
        if status is Outcome.CONFIRMED:
            status = self._commit_batch(change)
        return status, '' if status is Outcome.CONFIRMED else 'Record tap rebuild unconfirmed'

    def capabilities(self, *, inputs=None):
        return [entry | {'slots': (entry['slots'] if '/preamps/' in entry['slots'][0]
                                  else [entry['slots'][0].rsplit('/', 1)[0] + '/' + str(i)
                                        for i in range(self.max_inserts)])}
                for entry in super().capabilities(inputs=inputs)]

    def chain_snapshot(self, first, leases):
        """Stable logical identities only. Recomposition keeps surviving loads."""
        p = self.publisher
        get = p.state.get_value
        base = f'/devices/0/inputs/{first}'
        channels = self._channels(base + '/effects/0')
        rate, pre = get('/SampleRate'), get(base + '/RecordPreEffects')
        linked = len(channels) == 2
        if (not channels or type(rate) is not int or type(pre) is not bool
                or get(base + '/Active') is not True or get('/NativePluginHosting') is not True
                or get('/NativeChainSupported') is not True
                or get(base + '/Stereo') is not linked
                or get(f'/devices/0/inputs/{first ^ 1}/Stereo') is not linked
                or linked and (not self.stereo or get(f'/devices/0/inputs/{first + 1}/Active') is not False)):
            return None
        if not any(slot == base + '/effects/0' and layout == channels and provider.sample_rate == rate
                   for (slot, _, layout), provider in self.providers.items()):
            return None
        chain = self._chains.get(channels)
        # An owned chain must remain addressable for exact unload.
        if not chain and not self.mapped_inputs().issuperset(channels):
            return None
        if any(set(channels).intersection(other) for other in self._chains if other != channels):
            return None
        current = chain.leases if chain else {}
        if current.keys() != {k for k in leases if k.startswith(base + '/')}:
            return None
        if chain:
            self._check_chain_views(chain)
        identities = []
        for slot, lease in current.items():
            handle, load_id = leases[slot]
            if (lease.loaded.handle != handle or not load_id
                    or any(v.get_value(slot + '/PluginLoadId') != load_id for v in (p.state, p.helper))):
                return None
            identities.append((slot, handle, load_id))
        # Bind vacancies as well, including sparse chains. An untouched
        # helper tree has UUID paths only, a numeric mirror must agree.
        for index in range(self.max_inserts):
            slot = f'{base}/effects/{index}'
            if slot in current or not p.state.path_exists(slot):
                continue
            for view in (p.state, p.helper):
                if view is p.helper and not p.helper.path_exists(slot):
                    continue
                instance = view.get_value(slot + '/EffectInstance')
                if (view.get_value(slot + '/EffectName') != '' or type(instance) is not int or instance != 0
                        or view.get_value(slot + '/PluginLoadId') not in (None, '')):
                    return None
            identities.append((slot, None, None))
        return self, p.generation, channels, rate, pre, tuple(sorted(identities))

    def accepts_record_tap(self, first, pre):
        """A guarded tap moves an existing leader's inserts. It never arms an empty input."""
        state, helper = self.publisher.state, self.publisher.helper
        base = f'/devices/0/inputs/{first}'
        path = base + '/RecordPreEffects'
        prop = state.get_prop_dict(path) or {}
        current = prop.get('value')
        if (self._pending or self._compensating or type(pre) is not bool or type(current) is not bool
                or current is pre or state.is_readonly(path) or prop.get('enabled') is False
                or prop.get('type') not in ('bool', None)):
            return False
        chain = self._chains.get(self._channels(base + '/effects/0'))
        if not chain or chain.channels[0] != first or not any(
                slot.startswith(base + '/effects/') for slot in chain.leases):
            return False
        # Loading is visible before a new lease exists. Even a synchronous
        # subscriber running on that notification must see the chain as busy.
        for index in range(self.max_inserts):
            slot = f'{base}/effects/{index}'
            if not state.path_exists(slot) and slot not in chain.leases:
                continue
            if state.get_value(slot + '/Status') != '' or helper.get_value(slot + '/Status') not in (None, ''):
                return False
        path += '/value'  # The helper may expose a property or a child node.
        access = helper.set_value(path, pre, check_only=True)
        return access == 'not_found' or (access == 'ok' and helper.get_value(path) is current)

    def accepts_chain_edit(self, slot, name, status, *, if_plugin=None):
        """Only an explicit prior load ID can authorize replacement."""
        state, helper = self.publisher.state, self.publisher.helper
        get = state.get_value
        mirror = (helper._resolve(slot) or {}).get('properties', {}).get('EffectName', {})
        if (self._pending or self._compensating or state.is_readonly(slot + '/EffectName')
                or isinstance(mirror, dict) and (mirror.get('read_only') or mirror.get('readonly'))
                or get(slot + '/Status') != status or helper.get_value(slot + '/Status') not in (None, '')
                or int(slot.rsplit('/', 1)[1]) >= self.max_inserts
                or get('/NativeMaxInserts') != self.max_inserts
                or get('/NativeMaxInstances') != self.max_instances):
            return False
        channels = self._channels(slot)
        occupied = channels in self._chains and slot in self._chains[channels].leases
        if if_plugin is not None:
            # chain_snapshot already bound both mirrors to the coordinator's lease.
            if (not occupied or not name or name == get(slot + '/EffectName')
                    or self.replacement is not True or get('/NativeReplacementSupported') is not True
                    or if_plugin != get(slot + '/PluginLoadId')):
                return False
        elif not name:
            return occupied
        elif slot in self._leases or channels not in self._chains and len(self._chains) >= self.max_instances:
            return False
        provider = self.providers.get((slot.rsplit('/', 1)[0] + '/0', name, channels))
        if provider is None or provider.sample_rate != get('/SampleRate'):
            return False
        if not self.mapped_inputs().issuperset(channels):
            return False
        plugins, _ = state._resolve_path('/plugins')
        matches = [f'/plugins/{i}' for i in (plugins or {}).get('children', {})
                   if i.isdecimal() and get(f'/plugins/{i}/Name') == name]
        if len(matches) != 1:
            return False
        base = matches[0]
        layout = '/NativeStereoSlots' if len(channels) == 2 else '/NativeMonoSlots'
        return (get(base + '/NativeLoadSupported') is True
                and (get(base + '/Authorized') is True or get(base + '/Demoing') is True)
                and get(base + '/NativeSampleRate') == provider.sample_rate
                and all(isinstance(paths, str) and slot in paths.split(',')
                        for paths in (get(base + '/NativeLoadSlots'), get(base + layout))))

    def _owned(self, slot, handle):
        if self._pending or self._compensating:
            raise ValueError('physical chain transition is pending')
        return super()._owned(slot, handle)

    def _current(self, chain):
        self._session()
        self._check_chain_views(chain)

    def _check_chain_views(self, chain):
        if self._chains.get(chain.channels) is not chain:
            raise ValueError('physical chain ownership changed')
        for slot, lease in chain.leases.items():
            if self._leases.get(slot) is not lease:
                raise ValueError('logical row adapter changed')
            self.publisher.snapshot_control(slot, lease.loaded.handle, 'Power')
            if self.publisher.state.get_value(slot + '/EffectName') != lease.loaded.name:
                raise ValueError('logical effect name changed')
            if self._channels(slot) != chain.channels:
                raise ValueError('input layout changed while a chain was live')

    def _candidate_sources(self, sources):
        # Transactions serialize edits and _owned fences pending swaps. A read-only
        # composer can keep each survivor's exact setter (including lazy switches
        # and counters). Other composers still get isolated candidate providers.
        if getattr(self.composer, 'read_only_sources', False) is True:
            return dict(sources)
        return copy.deepcopy(sources)

    def _compose(self, sources, channels, compensation=None, record_pre=None):
        def index(slot):
            return -1 if '/preamps/0/effects/' in slot else int(slot.rsplit('/', 1)[1])
        ordered = sorted(sources, key=index)
        delay = {'record_delay_samples': self.record_delay_samples}
        if compensation is None and any(getattr(source, 'descriptor_latency_samples', 0)
                                        for source in sources.values()):
            raise ValueError('nonzero descriptor latency requires compensation support')
        if compensation is not None:
            delay = dict(record_delay_samples=compensation.record,
                monitor_delay_samples=compensation.monitor, active_capacity=compensation.capacity)
        if record_pre is None:
            record_pre = self._record_pre(channels)
        # UAD REC is every composer's default; only MON is passed.
        mon = {'record_pre_effects': True} if record_pre else {}
        composed = self.composer([sources[slot] for slot in ordered], channels=channels, **delay,
            slots=tuple(index(slot) for slot in ordered), **mon)
        if len(composed.effects) != len(ordered):
            raise ValueError('composer effect count differs')
        for slot, view in zip(ordered, composed.effects):
            if (view.slot != slot or tuple(view.channels) != channels
                    or view.name != sources[slot].name):
                raise ValueError('composer logical effect differs')
            self.publisher.validate(view.initial(OwnedHandle(
                1, self.publisher.owner, self.publisher.generation)))
        self._validate_observations(composed.observations)
        # Keep CREATE and every later page from one bundle. Plan the entire
        # startup before any chain in a batch can reach the driver.
        chunks = ()
        if composed.needs_staging:
            stage = composed.stage_bundle()
            arguments = dict(stage['create_arguments'])
            if arguments.get('stage') is not True:
                raise ValueError('inactive staged creation required')
            arguments['commands'] = tuple(arguments['commands'])
            chunks = tuple(tuple(chunk) for chunk in stage['initialize_chunks'])
            for page in (arguments['commands'], *chunks):
                if (not 4 <= len(page) <= MAX_COMMAND_WORDS
                        or any(type(word) is not int or not 0 <= word <= 0xffffffff
                               for block in blocks(page) for word in block)):
                    raise ValueError('bounded staged WRITE page required')
        else:
            arguments = composed.create_arguments()
            if type(arguments.get('stage', False)) is not bool:
                raise ValueError('boolean CREATE stage flag required')
            if channels in self._chains:
                arguments['stage'] = True
        # A single CREATE can also request inactive allocation.
        start_staged = arguments.get('stage', False) and channels not in self._chains
        if start_staged and not self.start_staged:
            raise ValueError('this chain needs a driver that can start a staged chain '
                             '(UA_FEAT2_PLUGIN_START_STAGED): update the driver')
        if (tuple(arguments.get('input_pair', ())) != input_pair(channels)
                or type(arguments.get('dsp')) is not int or not 0 <= arguments['dsp'] < 8):
            raise ValueError('composer physical layout differs')
        arguments['chain'] = True
        if any(index(slot) == -1 for slot in ordered):
            if not self.unison:
                raise ValueError('Unison header is unsupported')
            arguments['unison'] = True
        return composed, _Startup(arguments, chunks, start_staged), ordered

    def _retained(self, composed, ordered, previous, changed_slot):
        """Check regenerated encoder metadata against both current public views."""
        retained = {}
        if previous is None:
            return retained
        for slot, view in zip(ordered, composed.effects):
            if slot == changed_slot or slot not in previous.leases:
                continue
            handle = previous.leases[slot].loaded.handle
            fresh = view.initial(handle)
            power = self.publisher.snapshot_control(slot, handle, 'Power').values['Power']
            node, _ = self.publisher.state._resolve_path(slot + '/parameters')
            children = node.get('children', {}) if node else {}
            if set(children) != {str(p['id']) for p in fresh.parameters}:
                raise ValueError('regenerated parameter identities differ')
            for parameter in fresh.parameters:
                ident = str(parameter['id'])
                self.publisher.snapshot_control(slot, handle,
                    'parameters/' + ident + '/NormalizedValue')
                if children[ident]['properties'] != parameter['properties']:
                    raise ValueError('regenerated controls differ from retained public values')
            latency = self.publisher.state.get_value(slot + '/Latency')
            if latency != self.publisher.helper.get_value(slot + '/Latency') or latency != fresh.latency:
                raise ValueError('retained latency differs from regenerated metadata')
            loaded = LoadedPlugin(fresh.name, handle, power, latency, copy.deepcopy(fresh.parameters))
            self.publisher.validate(loaded)
            retained[slot] = loaded
        return retained

    def _create_candidate(self, startup, composed, sources, ordered, previous, changed_slot, serial, retained):
        native = self.driver.create(**startup.arguments)
        if type(native.handle) is not int or not 0 < native.handle <= 0xffffffff:
            raise ValueError('bounded native instance identity required')
        for writes in startup.chunks:
            self.driver.service(native, writes=writes)
        leases = {}
        for slot, view in zip(ordered, composed.effects):
            if previous and slot in previous.leases and slot != changed_slot:
                handle = previous.leases[slot].loaded.handle
            else:
                # Logical identity, not a kernel handle. The monotonic upper part
                # prevents recycled kernel handles from aliasing old panels. This
                # stays <=2^53-1 for exact JSON/JavaScript numeric transport.
                handle = OwnedHandle(serial << 32 | native.handle,
                                     self.publisher.owner, self.publisher.generation)
            loaded = retained[slot] if slot in retained else view.initial(handle)
            self.publisher.validate(loaded)
            leases[slot] = _Lease(native, loaded, view)
        return _Chain(tuple(composed.effects[0].channels), native, leases, sources, composed,
                      self._live_observations(composed))

    def _install(self, previous, candidate):
        if previous:
            for slot in previous.leases:
                self._leases.pop(slot, None)
            self._chains.pop(previous.channels, None)
        if candidate:
            self._chains[candidate.channels] = candidate
            self._leases.update(candidate.leases)

    def prepare(self, slot, name):
        match = re.fullmatch(r'/devices/0/inputs/(\d+)/(preamps/0/)?effects/([0-3])', slot)
        if (not match or int(match[1]) not in DSP_INPUTS
                or (int(match[1]) in VIRTUAL_INPUTS and (not self.virtual_inputs or match[2]))
                or (match[2] and (not self.unison or match[3] != '0'))
                or (not match[2] and int(match[3]) >= self.max_inserts)):
            return PrepareOutcome(Outcome.FAILED, detail='No native chain recipe for this slot')
        channels = self._channels(slot)
        if not channels or (len(channels) == 2 and not self.stereo):
            return PrepareOutcome(Outcome.FAILED, detail='Native input layout is unsupported')
        if not self.mapped_inputs().issuperset(channels):
            return PrepareOutcome(Outcome.FAILED, detail='Input route does not match the device map')
        template_slot = slot.rsplit('/', 1)[0] + '/0'
        template = self.providers.get((template_slot, name, channels))
        if template is None:
            return PrepareOutcome(Outcome.FAILED, detail=self._layout_refusal(template_slot, name, channels)
                                  or 'No native chain recipe for this effect')
        previous = self._chains.get(channels)
        old = previous.leases.get(slot) if previous else None
        if self._pending or self._compensating:
            return PrepareOutcome(Outcome.FAILED, detail='A native chain transition is pending')
        if old and not self.replacement:
            return PrepareOutcome(Outcome.FAILED, detail='Native replacement is unsupported')
        if previous is None and len(self._chains) >= self.max_instances:
            return PrepareOutcome(Outcome.FAILED, detail='Native DSP chain limit reached')
        if any(set(channels).intersection(other) for other in self._chains if other != channels):
            return PrepareOutcome(Outcome.FAILED, detail='Inputs already belong to another native chain')
        try:
            self._session()
            if previous:
                self._current(previous)
            if old is None and (self.publisher.state.get_value(slot + '/EffectName') != ''
                                or self.publisher.state.get_value(slot + '/EffectInstance') != 0):
                raise ValueError('slot ownership is unknown')
            if self._serial >= 0x1fffff:
                raise ValueError('exact logical identity range exhausted')
            source = copy.deepcopy(template)
            source.reset()
            sources = self._candidate_sources(previous.sources) if previous else {}
            sources[slot] = source
            if self.compensation_supported:
                return self._prepare_compensated(slot, channels, sources, old)
            composed, startup, ordered = self._compose(sources, channels)
            retained = self._retained(composed, ordered, previous, slot)
            self._serial += 1
        except Exception as error:
            log.warning('native chain: load on %s refused: %s', slot, error)
            return PrepareOutcome(Outcome.FAILED, detail='Native chain validation failed'
                                  + (f': {error}' if isinstance(error, ValueError) else ''))
        try:
            candidate = self._create_candidate(startup, composed, sources, ordered, previous,
                                               slot, self._serial, retained)
        except Exception:
            self.invalidate()
            return PrepareOutcome(Outcome.INDETERMINATE, detail='Native chain CREATE unconfirmed')
        change = _Change(slot, previous, candidate, start_staged=startup.start_staged)
        self._pending[channels] = change
        prepared = PreparedPlugin(change, candidate.leases[slot].loaded,
                                  old.loaded.handle if old else None)
        try:
            self._verify_startup(candidate)
        except Exception:
            return PrepareOutcome(Outcome.FAILED, prepared, 'Native chain initial readback unconfirmed')
        return PrepareOutcome(Outcome.CONFIRMED, prepared)

    def activate(self, prepared):
        change = prepared.token
        if isinstance(change, _BatchChange):
            if self._pending.get(change.channels) is not change:
                return ActivateOutcome(Outcome.FAILED)
            return self._activate_batch(change)
        if self._pending.get(change.candidate.channels) is not change:
            return ActivateOutcome(Outcome.FAILED)
        return self._activate_change(change)

    def _activate_change(self, change):
        try:
            self._session()
            if change.previous:
                self._current(change.previous)
                self._swap(change.previous.native, change.candidate.native)
                change.swapped = True  # a failed readback still needs a reverse swap
            elif change.start_staged:
                self._start(change.candidate.native)
            self._verify_live(change.candidate)
            change.activated = True
        except ValueError as error:
            log.warning('native chain: activation on %s refused: %s', change.slot, error)
            return ActivateOutcome(Outcome.FAILED, previous_retained=True)
        except Exception:
            log.exception('native chain: activation on %s raised', change.slot)
            self.invalidate()
            return ActivateOutcome(Outcome.INDETERMINATE)
        # Keep old adapters until the coordinator commits publication. Its busy
        # fence and _owned above prevent reads through an in-flight topology.
        return ActivateOutcome(Outcome.CONFIRMED, previous_retained=True)

    def rollback(self, prepared):
        change = prepared.token
        if isinstance(change, _BatchChange):
            if self._pending.get(change.channels) is not change:
                return RollbackOutcome(Outcome.INDETERMINATE)
            return self._rollback_batch(change)
        if self._pending.get(change.candidate.channels) is not change:
            return RollbackOutcome(Outcome.INDETERMINATE)
        return self._rollback_change(change)

    def _rollback_change(self, change):
        try:
            self._session()
            if change.swapped:
                self._restore_swap(change.previous, change.candidate)
            self.driver.destroy(change.candidate.native)
        except Exception:
            self.invalidate()
            return RollbackOutcome(Outcome.INDETERMINATE)
        del self._pending[change.candidate.channels]
        return RollbackOutcome(Outcome.CONFIRMED, True, True)

    def finalize(self, prepared):
        change = prepared.token
        if isinstance(change, _BatchChange):
            if self._pending.get(change.channels) is not change or not change.activated:
                return FinalizeOutcome(Outcome.INDETERMINATE)
            try:
                self._session()
                self.publisher.snapshot_control(change.slot, prepared.loaded.handle, 'Power')
            except Exception:
                self.invalidate()
                return FinalizeOutcome(Outcome.INDETERMINATE)
            return FinalizeOutcome(self._commit_batch(change))
        if self._pending.get(change.candidate.channels) is not change or not change.activated:
            return FinalizeOutcome(Outcome.INDETERMINATE)
        try:
            self._session()
            self.publisher.snapshot_control(change.slot, prepared.loaded.handle, 'Power')
            self._install(change.previous, change.candidate)
            if change.previous:
                self.driver.destroy(change.previous.native)
        except Exception:
            self.invalidate()
            return FinalizeOutcome(Outcome.INDETERMINATE)
        del self._pending[change.candidate.channels]
        return FinalizeOutcome(Outcome.CONFIRMED)

    def retire(self, slot, handle):
        lease = self._owned(slot, handle)
        previous = self._chains[self._provider_channels(lease.provider)]
        self._current(previous)
        if self.compensation_supported:
            return self._retire_compensated(slot, handle, previous)
        if len(previous.leases) == 1:
            try:
                self.driver.destroy(previous.native)
            except Exception:
                self.invalidate()
                return RetireOutcome(Outcome.INDETERMINATE, handle)
            self._install(previous, None)
            return RetireOutcome(Outcome.CONFIRMED, handle, retired=True)
        try:
            sources = self._candidate_sources({p: source for p, source in previous.sources.items() if p != slot})
            composed, startup, ordered = self._compose(sources, previous.channels)
            retained = self._retained(composed, ordered, previous, None)
        except Exception:
            return RetireOutcome(Outcome.FAILED, handle, previous_retained=True,
                                 detail='Surviving chain validation failed')
        try:
            candidate = self._create_candidate(startup, composed, sources, ordered, previous, None, 0, retained)
        except Exception:
            self.invalidate()
            return RetireOutcome(Outcome.INDETERMINATE, handle)
        change = _Change(slot, previous, candidate)
        self._pending[previous.channels] = change
        try:
            self._verify_startup(candidate)
        except Exception:
            status = Outcome.FAILED
        else:
            status = self._activate_change(change).status
        if status is Outcome.FAILED:
            if self._rollback_change(change).status is Outcome.CONFIRMED:
                return RetireOutcome(Outcome.FAILED, handle, previous_retained=True,
                                     detail='Surviving chain activation or readback failed')
            status = Outcome.INDETERMINATE
        if status is not Outcome.CONFIRMED:
            return RetireOutcome(Outcome.INDETERMINATE, handle)
        try:
            self._install(previous, candidate)
            self.driver.destroy(previous.native)
        except Exception:
            self.invalidate()
            return RetireOutcome(Outcome.INDETERMINATE, handle)
        del self._pending[previous.channels]
        # Existing coordinator contract: terminal physical retirement precedes
        # empty publication. A later publication failure must quarantine, never
        # falsely claim rollback to this now destroyed allocation.
        return RetireOutcome(Outcome.CONFIRMED, handle, retired=True)
