"""Synthetic chain I/O shared by transaction tests and the loopback daemon."""
import copy
import errno
import os

from native_carrier import input_pair
from plugin_driver import NativeInstance
from plugin_native import ControlPlan
from plugin_publication import LoadedPlugin
from synthetic_native import Provider


def slot(index, first=2):
    return f'/devices/0/inputs/{first}/effects/{index}'


class Source(Provider):
    def __init__(self, name='first', first=2, channels=None):
        self.name, self.input_index = name, first
        self.slot = slot(0, first)
        self.channels = (first,) if channels is None else channels
        self.reset()

    def initial(self, handle):
        result = super().initial(handle)
        parameter = copy.deepcopy(result.parameters[0])
        parameter['properties']['NormalizedValue']['value'] = self.word / 100
        parameter['properties']['StringValue']['value'] = str(self.word)
        return LoadedPlugin(self.name, handle, True, 0, (parameter,))


class View:
    def __init__(self, provider, index, row, channels):
        self.provider, self.base_row, self.channels = provider, row, channels
        self.slot, self.name, self.sample_rate = slot(index, channels[0]), provider.name, 48000
        self.remote_reads = {('floats', 45): (row, 0)}

    def initial(self, handle):
        return self.provider.initial(handle)

    def observations(self):
        return ((self.base_row, 0, (self.provider.word,)),)

    def plan(self, source):
        return ControlPlan((0x00140004, self.base_row << 24, 0, source.state),
                           ((self.base_row, 0, (source.state,)),), source.values, source)

    def snapshot(self, field):
        return self.plan(self.provider.snapshot(field))

    def plan_control(self, field, value):
        return self.plan(self.provider.plan_control(field, value))

    def plan_restore(self, prior, proposal):
        return self.plan(self.provider.plan_restore(prior.state, proposal.state))

    def accept(self, plan):
        self.provider.accept(plan.state)


class Composition:
    needs_staging = False  # fake startups stay under the single-CREATE command bound

    def __init__(self, providers, channels, slots, record_pre_effects=False):
        self.effects = tuple(View(p, index, 10+position, channels)
                             for position, (p, index) in enumerate(zip(providers, slots)))
        self.taps = self.record_tap_plan(record_pre_effects).observations if record_pre_effects else ()
        self.observations = tuple(o for view in self.effects for o in view.observations()) + self.taps
        self.channels = channels

    def create_arguments(self):
        return dict(render_id=0x806, dsp=1, input_pair=input_pair(self.channels),
            commands=tuple(w for view in self.effects for w in (0x00140004, view.base_row << 24, 0, view.provider.word))
                     + tuple(w for row, word, (value,) in self.taps for w in (0x00140004, row << 24 | word, 0, value)))

    def record_tap_plan(self, pre):
        words = {(1, 4): 4 if pre else 0, (self.effects[-1].base_row, 4): 0 if pre else 4}
        observations = tuple((row, word, (value,)) for (row, word), value in words.items())
        return ControlPlan(tuple(w for row, word, (value,) in observations
                                 for w in (0x00140004, row << 24 | word, 0, value)),
                           observations, {'RecordPreEffects': pre}, None)


def compose(providers, *, channels, slots, record_delay_samples, record_pre_effects=False):
    return Composition(providers, channels, slots, record_pre_effects)


class Driver:
    def __init__(self):
        self.calls, self.memory, self.active = [], {}, set()
        self.sequence, self.valid, self.fail, self.mismatch = 6, True, None, False

    def invalidate(self):
        self.valid = False

    def check(self, operation):
        if not self.valid or self.fail == operation:
            raise OSError(errno.EIO, 'synthetic device failure')

    def create(self, **arguments):
        self.check('create')
        self.pairs = getattr(self, 'pairs', []) + [arguments['input_pair']]
        self.sequence += 1
        native = NativeInstance(self.sequence, 1, 23)
        self.calls.append(('create', native.handle, arguments.get('stage', False), arguments.get('chain', False)))
        self.memory[native.handle] = {}
        self.service(native, writes=arguments['commands'])
        if not arguments.get('stage'):
            self.active.add(native.handle)
        return native

    def service(self, native, *, writes=(), read=None):
        self.check('service')
        if writes:
            for i in range(0, len(writes), 4):
                self.memory[native.handle][writes[i+1] >> 24, writes[i+1] & 0xffffff] = writes[i+3]
            self.calls.append(('write', native.handle, tuple(writes)))
            return ()
        self.calls.append(('read', native.handle, read))
        row, offset, count = read
        return tuple(self.memory[native.handle].get((row, offset+i), 0) + int(self.mismatch) for i in range(count))

    def start(self, native):
        self.check('start')
        assert native.handle not in self.active
        self.active.add(native.handle)
        self.calls.append(('start', native.handle))

    def swap(self, current, candidate):
        self.check('swap')
        if getattr(self, 'refuse_swap', None):
            raise OSError(self.refuse_swap, os.strerror(self.refuse_swap))
        assert current.handle in self.active and candidate.handle not in self.active
        self.active.remove(current.handle)
        self.active.add(candidate.handle)
        self.calls.append(('swap', current.handle, candidate.handle))

    def destroy(self, native):
        self.check('destroy')
        self.active.discard(native.handle)
        del self.memory[native.handle]
        self.calls.append(('destroy', native.handle))
