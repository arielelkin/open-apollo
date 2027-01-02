"""Synthetic native I/O shared by transaction tests and the loopback daemon."""
import copy
import errno

from plugin_driver import NativeInstance
from plugin_native import ControlPlan
from plugin_publication import LoadedPlugin

SLOT = '/devices/0/inputs/2/effects/0'
FIELD = 'parameters/0/NormalizedValue'


class Driver:
    def __init__(self):
        self.calls = []
        self.word = 50
        self.valid = True
        self.fail = None
        self.mismatch = False

    def invalidate(self):
        self.valid = False

    def create(self, **arguments):
        self.calls.append('create')
        if self.fail == 'create':
            self.invalidate()
            raise OSError(errno.EFAULT, 'synthetic copy failure')
        self.word = 50
        return NativeInstance(7, 1, 23)

    def service(self, native, *, writes=(), read=None):
        if not self.valid:
            raise OSError(errno.ESTALE, 'invalidated')
        self.calls.append('write' if writes else 'read')
        if self.fail == 'service':
            self.invalidate()
            raise OSError(errno.ETIMEDOUT, 'synthetic timeout')
        if writes:
            self.word = writes[-1]
            return ()
        return (self.word + int(self.mismatch),)

    def destroy(self, native):
        self.calls.append('destroy')
        if not self.valid or self.fail == 'destroy':
            self.invalidate()
            raise OSError(errno.ETIMEDOUT, 'synthetic retirement failure')


class Provider:
    slot, name, sample_rate = SLOT, 'synthetic', 48000

    def reset(self):
        self.word = 50

    def observations(self):
        return ((0, 0, (self.word,)),)

    def create_arguments(self):
        return dict(render_id=0x806, resources=(bytes(32),),
                    private_rows=((1, 8, 0xFFFFFFFF, 0),), dsp=1,
                    input_pair=(2, 32), commands=(0x00140004, 0, 0, 50))

    def initial(self, lease):
        return LoadedPlugin(self.name, lease, True, 0, ({'id': 0, 'properties': {
            'type': {'type': 'string', 'value': 'parameter'},
            'Name': {'type': 'string', 'value': 'Synthetic'},
            'NormalizedValue': {'type': 'float', 'value': 0.5},
            'StringValue': {'type': 'string', 'value': '50'},
        }},))

    def plan(self, field, word):
        if field != FIELD:
            raise ValueError('unsupported synthetic control')
        return ControlPlan((0x00140004, 0, 0, word), ((0, 0, (word,)),),
                           {'NormalizedValue': word / 100, 'StringValue': str(word)}, word)

    def snapshot(self, field):
        return self.plan(field, self.word)

    def plan_control(self, field, value):
        return self.plan(field, round(value * 100))

    def plan_restore(self, prior, proposal):
        return copy.deepcopy(prior)

    def accept(self, plan):
        self.word = plan.state


class Coupled(Provider):
    """Two parameters; writing parameter 0 also moves parameter 1 (a Sync-style switch)."""

    def __init__(self):
        self.reset()

    def reset(self):
        super().reset()
        self.words = [50, 10]

    def initial(self, lease):
        loaded = super().initial(lease)
        second = copy.deepcopy(loaded.parameters[0])
        second['id'] = 1
        second['properties']['NormalizedValue']['value'] = 0.1
        second['properties']['StringValue']['value'] = '10'
        return LoadedPlugin(loaded.name, lease, True, 0, loaded.parameters + (second,))

    def _values(self, word):
        return {'NormalizedValue': word / 100, 'StringValue': str(word)}

    def plan(self, field, word, seen=None):
        # the fake driver has one shared word; `seen` is what it reads back for this plan
        return ControlPlan((0x00140004, 0, 0, word), ((0, 0, (word if seen is None else seen,)),),
                           self._values(word), (int(field.split('/')[1]), word))

    def snapshot(self, field):
        index = int(field.split('/')[1])
        return self.plan(field, self.words[index], self.word)

    def accept(self, plan):
        index, word = plan.state
        self.word = word
        self.words[index] = word
        if index == 0:
            self.words[1] = word // 5

    def current_values(self, field):
        return self._values(self.words[int(field.split('/')[1])])
