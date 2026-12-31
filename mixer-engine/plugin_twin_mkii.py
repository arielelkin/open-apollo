"""Single mono insert for an explicitly selected Twin MkII DUO host session.

The regular desktop never registers this backend. The caller owns the session
and serializes PCM transitions with PluginTransactions. CREATE checks the
board's current authorization, including on every reload. No cached license
state, vendor library or mapper runs in the privileged device owner.
"""
from dataclasses import replace
import hashlib
import json
from pathlib import Path

from native_carrier import INPUT_CARRIER, MIC_CARRIER
from native_chain_composer import compose, MON_TAP, RECORD_TAP
from native_profiled_carrier_provider import ProfiledCarrierProvider
from plugin_delay import InputLatency, plan_compensation
from plugin_license import BOARD_BASE, BOARD_WORDS, _licence_id
from plugin_native_chain import CompensationOutcome, NativeChainBackend
from plugin_transactions import ActivateOutcome, Outcome


INPUT = '/devices/0/inputs/0'
SLOT = INPUT + '/effects/0'
# This isolated plan uses the upstream composer's Virtual 1 identity (14,
# DSP input 0x18). The live Twin console indexes Virtual 1 at 12. Never
# register this plan's slot in the live mixer or use it for console routing.
VIRTUAL_INDEX = 14
VIRTUAL_INPUT = f'/devices/0/inputs/{VIRTUAL_INDEX}'
VIRTUAL_SLOT = VIRTUAL_INPUT + '/effects/0'
LEGACY_1176LN = 2054
LEGACY_PULTEC_EQP1A = 2067
VIRTUAL_EFFECTS = (LEGACY_1176LN, LEGACY_PULTEC_EQP1A)


def mono_provider(bundle, bundle_sha256, entry, module_store, *, virtual=False):
    """Resolve one pinned mapper output against its oa-assets DSP entry.

    Run as the ordinary user. A family ID differing from the descriptor
    requires a separate mapping and cannot use this one-ID profile.
    """
    if type(virtual) is not bool or (virtual and entry['render_id'] not in VIRTUAL_EFFECTS):
        raise ValueError('Virtual 1 requires 1176LN Legacy or Pultec EQP-1A Legacy')
    return _mapped_mono(bundle, bundle_sha256, entry, module_store, VIRTUAL_INDEX if virtual else 0)


def _mapped_mono(bundle, bundle_sha256, entry, module_store, input_index):
    """Check mapper identity for both the supported host and the offline transcript."""
    data = _checked_bundle(bundle, bundle_sha256, entry, 'mono', 1)
    return ProfiledCarrierProvider(Path(bundle), input_index,
                                   data=data, module_store=Path(module_store))


def _checked_bundle(bundle, bundle_sha256, entry, layout, channels):
    raw = Path(bundle).read_bytes()
    if hashlib.sha256(raw).hexdigest() != bundle_sha256:
        raise ValueError('runtime bundle changed')
    data = json.loads(raw)
    desc, dll = data['descriptor'], data['dll']
    if (data.get('schema') != 'openapollo-profiled-runtime-bundle/1'
            or data.get('status') != 'pass' or data.get('layout') != layout
            or data.get('carrier_channels') != channels or desc.get('sample_rate') != 48000
            or data['name'] != entry['name'] or desc['plugin'] != entry['name']
            or desc['render_id'] != _licence_id(entry)
            or desc['render_id'] != entry['render_id']
            or desc['plugin_sha256'] != entry['sha256'] or dll['sha256'] != entry['sha256']):
        raise ValueError(f'runtime bundle does not match the selected {layout} effect')
    hashes = {item['sha256'] for item in entry['modules']}
    if not desc['resources'] or any(item['sha256'] not in hashes for item in desc['resources']):
        raise ValueError('descriptor resources differ from the installed effect')
    with Path(dll['path']).open('rb') as handle:
        if hashlib.file_digest(handle, 'sha256').hexdigest() != entry['sha256']:
            raise ValueError('installed effect changed')
    data['_sha256'] = bundle_sha256
    return data


class _VerifiedInsert(NativeChainBackend):
    def activate(self, prepared):
        result = super().activate(prepared)
        if result.status is Outcome.CONFIRMED:
            chain = prepared.token.candidate
            # Headers are immutable here. Do not learn a different routing
            # word as a dynamic parameter or publish an unconfirmed lease.
            watches = self._live_observations(chain.composed)
            words = self._read_spans(chain.native, watches)
            if any(words[row, offset + i] != word for row, offset, expected in watches
                   for i, word in enumerate(expected)):
                return ActivateOutcome(Outcome.FAILED, previous_retained=True)
            self._session()
        return result


class TwinMonoInsert(_VerifiedInsert):
    """One route per session. Virtual 1 requires an isolated driver and a wet record tap.

    The caller keeps both PCMs closed during transitions and control transactions.
    The driver owns the playback/capture mapping and suppresses physical sends.
    """

    mono_only = True
    virtual_effects = VIRTUAL_EFFECTS
    console_effects = (LEGACY_1176LN,)

    def __init__(self, publisher, driver, provider, *, render_id, session_valid,
                 record=False, virtual=False, console_input=None):
        if type(virtual) is not bool or (virtual and (record is not True or render_id not in self.virtual_effects)):
            raise ValueError('Virtual 1 requires wet 1176LN Legacy or Pultec EQP-1A Legacy')
        # Keep the original analog qualification transcript unchanged. The
        # Console profile also confirms the Mic carrier at both stages.
        self.console_input = console_input
        if console_input is not None:
            if (type(console_input) is not int or console_input not in (0, 1)
                    or virtual or render_id not in self.console_effects):
                raise ValueError('expected 1176LN Legacy on mono input 1 or 2')
            self.input = f'/devices/0/inputs/{console_input}'
            self.slot = self.input + '/effects/0'
            self.channels = (console_input,)
        else:
            self.input = VIRTUAL_INPUT if virtual else INPUT
            self.slot = VIRTUAL_SLOT if virtual else SLOT
            self.channels = (VIRTUAL_INDEX,) if virtual else (0,)
        if (type(record) is not bool or type(render_id) is not int
                or not BOARD_BASE <= render_id < BOARD_BASE + BOARD_WORDS
                or provider.slot != self.slot or self._provider_channels(provider) != self.channels
                or provider.sample_rate != 48000):
            raise ValueError('expected one mono 48 kHz input and a selected effect')
        super().__init__(publisher, driver, provider, composer=compose, max_inserts=1,
                         start_staged=True, session_valid=session_valid, virtual_inputs=virtual)
        self.render_id = render_id
        self.record = record

    def set_record_tap(self, channel, pre):
        return CompensationOutcome(Outcome.FAILED, self.compensation_setting,
                                   detail='The record tap is fixed for this device session')

    def _staged_observations(self, chain):
        # The isolated bench only accepts inline profiles. The offline
        # compiler overrides this for the pinned four-lane rehearsal.
        raise ValueError('one inline mono effect on DSP 1 required')

    def _compose(self, sources, channels, compensation=None, record_pre=None):
        dry = not self.record
        state = self.publisher.state
        if (channels != self.channels or list(sources) != [self.slot] or self._chains
                or state.get_value(self.input + '/Stereo') is not False
                or state.get_value(self.input + '/RecordPreEffects') is not dry):
            raise ValueError('input or recording route differs from the device session')
        # Only the selected carrier changes. Keep the existing record
        # budget and never issue a device-wide delay operation.
        latency = self._latency(sources)
        item = InputLatency(channels, latency, 0 if dry else latency, group=-1)
        delay, = plan_compensation(self.compensation_setting, (item,))
        if delay.overloaded:
            raise ValueError('effect exceeds the existing record delay budget')
        chain, args, order = super()._compose(sources, channels, delay, dry)
        if (chain.render_ids != (self.render_id,) or args['render_id'] != self.render_id
                or args['dsp'] != 1):
            raise ValueError('one inline mono effect on DSP 1 required')
        # The unset input tap in REC comes from zero-filled strip storage.
        # Request both words explicitly before allowing START in either mode.
        taps = chain.record_tap_plan(dry).observations
        effect_row = 6 if self.virtual_inputs else 10
        if (len(taps) != 2 or taps[0] != (*MON_TAP, (RECORD_TAP if dry else 0,))
                or taps[1][:2] != (effect_row, 4)
                or bool(taps[1][2][0] & RECORD_TAP) != self.record):
            raise ValueError('inconsistent record taps')
        strip = ((0, 7, (INPUT_CARRIER,)),) if self.virtual_inputs else ()
        if self.console_input is not None:
            strip = ((0, 7, (MIC_CARRIER,)),)
        extra = self._staged_observations(chain) if chain.needs_staging else ()
        observations = tuple(dict.fromkeys((*chain.observations, *extra, *taps, *strip)))
        args['stage'] = True
        return replace(chain, observations=observations), args, order
