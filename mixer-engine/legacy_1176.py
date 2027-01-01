"""Non-RT controls for an already loaded UAD UA 1176LN Legacy insert.

Use on the transaction owner's thread, with a session supporting live
controls. Drain the host's latest values here, outside the audio callback.
The coordinator and its current provider own all setters and readbacks.
This adapter neither opens a device nor changes a session's I/O policy.
"""
import math
import struct
import time


EFFECT = 'UAD UA 1176LN Legacy'
CONTROLS = ('Input', 'Output', 'Attack', 'Release', 'Ratio')
RATIOS = ('4:1', '8:1', '12:1', '20:1', 'ALL')
# The panel's VendorSpecific float ID is effect-relative. NativeChainBackend
# resolves it against the current composition, including Virtual inputs.
_METER = 45


def _curve(spec):
    """Use only the installed Legacy panel's simple scalar calibration."""
    try:
        source = spec['meterSources']['meter0']
        points = tuple((x, y) for x, y in source['calibration'])
        if (spec['effectName'] == EFFECT and set(source) == {'vendorSpecificFloat', 'calibration'}
                and source['vendorSpecificFloat'] == _METER and 2 <= len(points) <= 1024
                and all(type(x) in (float, int) and math.isfinite(x)
                        and type(y) in (float, int) and 0 <= y <= 1 for x, y in points)
                and all(a[0] < b[0] for a, b in zip(points, points[1:]))):
            return points
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    raise ValueError('unsupported 1176LN Legacy meter specification')


def _needle(curve, value):
    if value is None or not math.isfinite(value):
        return None
    x, y = curve[0]
    if value <= x:
        return y
    for end, target in curve[1:]:
        if value <= end:
            return y + (target - y) * ((value - x) / (end - x))
        x, y = end, target
    return y


class Legacy1176:
    def __init__(self, transactions, slot, *, spec=None):
        from plugin_remote import PluginRemote
        self._tx = transactions
        self._slot = slot
        self._state = transactions.publisher.state
        self._handle = transactions.current_remote_handle(slot)
        self._pending = {}
        self._accepted = {}
        self._check()
        names = tuple(self._param(i, 'Name') for i in range(7))
        ratio = self._state.get_prop_dict(slot + '/parameters/4/StepValue')
        if (names != (*CONTROLS, 'Meter', 'Power') or not ratio
                or tuple(ratio.get('values', ())) != RATIOS):
            raise ValueError('unexpected 1176LN Legacy control layout')
        self._remote = PluginRemote(self._state, transactions.backend, transactions)
        self._curve = _curve(spec) if spec is not None else None

    def _check(self):
        # A reload can reuse the same numeric handle. PluginTransactions
        # retains a distinct lease object for each successful publication.
        if (self._handle is None or self._tx.current_remote_handle(self._slot) is not self._handle
                or self._state.get_value(self._slot + '/EffectName') != EFFECT):
            raise RuntimeError('no current 1176LN Legacy lease on the owner thread')

    def _param(self, index, field):
        return self._state.get_value(f'{self._slot}/parameters/{index}/{field}')

    def values(self):
        """Published normalized values, including changes made via Console."""
        self._check()
        return tuple(self._param(i, 'NormalizedValue') for i in range(len(CONTROLS)))

    def submit(self, index, value):
        """Replace one pending target without changing its place in line."""
        if (type(index) is not int or not 0 <= index < len(CONTROLS)
                or type(value) not in (int, float) or not 0 <= value <= 1):
            raise ValueError('expected a Legacy control index and a normalized target')
        self._check()
        self._pending[index] = value

    def service(self):
        """Consume at most one target. Return its index, or None when idle."""
        self._check()
        if not self._pending:
            return None
        index = next(iter(self._pending))
        value = self._pending.pop(index)
        current = self._param(index, 'NormalizedValue')
        # A previous identical request may have rounded to the published
        # value. A different Console value must still trigger a fresh edit.
        if value != current and self._accepted.get(index) != (value, current):
            try:
                result = self._tx.control(self._slot, f'parameters/{index}/NormalizedValue', value)
                if not result.committed or result.quarantined:
                    raise RuntimeError(result.error or 'unconfirmed 1176LN Legacy control')
                self._check()
                self._accepted[index] = (value, self._param(index, 'NormalizedValue'))
            except Exception:
                self._pending.clear()
                self._accepted.clear()
                raise
        return index

    def meter_raw(self):
        """One fresh GR-mode vendor float, with no assumption about dB units."""
        from plugin_remote import RemoteResponse
        from plugin_remote_codec import decode_scalar_response
        self._check()
        if (self._state.get_value(self._slot + '/Power') is not True
                or self._param(5, 'StepValue') != 'GR' or self._param(6, 'StepValue') != 'On'):
            return None
        path = self._slot + '/VendorSpecific/value'
        reply = self._remote.handle(path, {'floats': str(_METER)})
        if not isinstance(reply, RemoteResponse):
            return None
        scalar = decode_scalar_response(path, reply.data, reply.parameters, expected_path=path)
        value, = scalar.float_values()
        return value if math.isfinite(value) else None

    def meter(self):
        """Fresh 0..1 GR needle target per Console's MeterSource.calibrate."""
        if self._curve is None:
            return None
        return _needle(self._curve, self.meter_raw())


class InputWriteDeclined(Exception):
    """The owner confirmed a physical input WRITE was never submitted."""


class VirtualControls:
    """Consume compiled transactions on the owner thread of one active mono lease.

    The supervisor owns authorization, admits the exact Virtual 1
    recipe and keeps PCM running. Only the declared host ordinals can vary.
    The existing mapper defines the observation spans. A discrepancy ends
    this session's edits even if the driver would still accept a command.
    """
    def __init__(self, service, instance, table, *, first=0):
        if instance.dsp != 1 or not table.observations:
            raise ValueError('missing Virtual 1 preset or DSP')
        self._service = service
        self._instance = instance
        self._table = table
        self._next = first
        self._retired = False

    def _io(self, deadline, **args):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('stale Virtual 1 control request')
        return self._service(self._instance, **args)

    def _readback(self, spans, deadline):
        return tuple((row, start, self._io(deadline, read=(row, start, len(wanted))))
                     for row, start, wanted in spans)

    @property
    def values(self):
        return self._table.values

    def verify(self, *, deadline=None, label='Virtual 1'):
        """Bind the first online transaction by reading the approved idle preset.

        Check that both streams remain live and only SERVICE is available
        after this returns, before opening the control port to any edits.
        """
        if self._retired:
            raise RuntimeError('retired Virtual 1 controls')
        self._retired = True
        expected = self._table.observations
        actual = self._readback(expected, deadline)
        if actual != expected:
            # Report only the first differing location, never coefficient values.
            reason = f'{label} live preset differs'
            for (row, start, wanted), (_, _, reply) in zip(expected, actual):
                if reply != wanted:
                    if isinstance(reply, tuple):
                        index = next((i for i, (a, b) in enumerate(zip(reply, wanted)) if a != b),
                                     min(len(reply), len(wanted)))
                        reason += f' at row {row} offset {start + index}'
                    break
            raise RuntimeError(reason)
        self._retired = False

    def _apply(self, edit, deadline):
        if self._readback(edit.before, deadline) != edit.before:
            raise RuntimeError('Virtual 1 prior coefficients differ')
        try:
            self._io(deadline, writes=edit.words)
        except InputWriteDeclined:
            self._table.cancel_unpublished(edit)
            return False
        self._table.commit(edit, self._readback(edit.after, deadline))
        return True

    def calibration(self, *, wet, deadline):
        """Only for an effect with a separate dry delay-measurement preset."""
        if self._retired:
            raise RuntimeError('retired Virtual 1 controls')
        self._retired = True
        for edit in self._table.calibration(wet=wet):
            self._apply(edit, deadline)
        self._retired = False

    def service(self, positions, *, deadline=None):
        """One confirmed edit per turn. Return (changed ordinal or None, caught up)."""
        if self._retired:
            raise RuntimeError('retired Virtual 1 controls')
        target = self._table.quantize(positions)
        for offset in range(len(target)):
            k = (self._next + offset) % len(target)
            if self.values[k] != target[k]:
                break
        else:
            return None, True
        values = list(self.values)
        values[k] = target[k]
        self._retired = True
        if not self._apply(self._table.plan(tuple(values)), deadline):
            self._retired = False
            return None, False
        self._next = (k + 1) % len(target)
        self._retired = False
        return k, self.values == target

    meter = None


class NeveControls(VirtualControls):
    """One read per poll. The lease owner supplies a digest-checked local panel spec."""

    def __init__(self, service, instance, table, render_id, spec, *, physical):
        super().__init__(service, instance, table)
        if render_id == 2080 and spec["effectName"] == "UAD Neve 88RS Legacy":
            first, names = 183, ("meter0", "meter1")
        elif render_id == 2190 and spec["effectName"] == "UAD Neve 88RS":
            first, names = 139, ("meter0", "lc_l", "lc_r", "gate_l", "gate_r", "meter3")
        else:
            raise ValueError("wrong 88RS meter profile")
        sources = spec["meterSources"]
        if any(sources[name]["vendorSpecificFloat"] != first + i for i, name in enumerate(names)):
            raise ValueError("wrong 88RS meter span")
        self._span = (10 if physical else 6, first, len(names))
        self._curves = tuple(sources[name]["calibration"] for name in names)

    def meter(self, *, deadline=None):
        """Return the raw floats and a normalized frame packet for the existing control wire."""
        if self._retired:
            raise RuntimeError("retired 88RS controls")
        self._retired = True
        words = self._io(deadline, read=self._span)
        n = len(self._curves)
        raw = struct.unpack(f"<{n}f", struct.pack(f"<{n}I", *words))
        self._retired = False
        if not all(map(math.isfinite, raw)):
            return None, None
        levels = [_needle(curve, value) for curve, value in zip(self._curves, raw)]
        if n == 2:
            comp, gate = levels
            lamp = output = 0
        else:
            # MeterFeed combines calibrated channels, before frame rounding.
            lamp, cl, cr, gl, gr, output = levels
            comp, gate = max(cl, cr), max(gl, gr)
        # Match PluginPanel::frame's positive midpoint rounding. One-based
        # frames leave zero for a missing reading on the host side.
        frames = [int(level * 27 + .5) for level in (comp, gate, output)]
        packet = 1 + frames[0] + (frames[1] << 5) + (frames[2] << 10) + (int(lamp + .5) << 15)
        return raw, packet / 65536


class _LegacyControls(VirtualControls):
    """The Legacy panel uses output-first edits and a separate GR read."""

    def __init__(self, service, instance, table, spec):
        super().__init__(service, instance, table, first=1)
        self._curve = _curve(spec)

    def meter(self, *, deadline=None):
        """Return the raw vendor float and calibrated needle travel, never a dB estimate."""
        if self._retired:
            raise RuntimeError('retired 1176LN Legacy controls')
        self._retired = True
        word, = self._io(deadline, read=(self._meter_row, _METER, 1))
        value, = struct.unpack('<f', struct.pack('<I', word))
        self._retired = False
        return (value, _needle(self._curve, value)) if math.isfinite(value) else (None, None)


class Virtual1176(_LegacyControls):
    """The driven 1176LN preset has its own GR observation and output-first edit order."""

    _meter_row = 6

    def __init__(self, driver, instance, table, spec, *, seed, observations):
        if table.words != tuple(seed) or table.observations != tuple(observations):
            raise ValueError('Legacy controls do not match the loaded preset')
        super().__init__(driver.service, instance, table, spec)


class Input1176(_LegacyControls):
    """The owner admits a pinned REC or MON CREATE, then calls verify()."""

    _meter_row = 10

    def __init__(self, service, instance, table, spec):
        from legacy_1176_table import is_factory_input

        if not is_factory_input(table):
            raise ValueError('expected factory input Legacy table')
        super().__init__(service, instance, table, spec)
