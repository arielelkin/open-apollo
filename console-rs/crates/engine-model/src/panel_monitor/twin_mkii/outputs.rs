//! Duplex Twin output grants. The read-only observer and the command socket
//! advance independently. A later grant alone cannot confirm a command.
use super::super::{PREVIEW_WINDOW, Receipt};
use super::{CONTROLS, EngineMixer, Grant, HP, Input, KEYS, PanelControl, Policy, RuntimeControl};
use PanelControl::{Dim, Level, Mono, Mute};

pub(super) const OUTPUT_BACKEND: &str = "twin-mkii-outputs-v1";
const FIELDS: [PanelControl; 5] = [Level, Mute, HP, Dim, Mono];
const TIMEOUT_NS: i64 = 2_000_000_000;

pub(in super::super) fn boot_ns() -> i64 {
    #[cfg(all(feature = "panel-compat", target_os = "linux"))]
    {
        use rustix::time::{ClockId, clock_gettime};
        let now = clock_gettime(ClockId::Boottime);
        now.tv_sec * 1_000_000_000 + i64::from(now.tv_nsec)
    }
    #[cfg(not(all(feature = "panel-compat", target_os = "linux")))]
    unreachable!("local panel sockets require Linux panel-compat")
}

pub(super) fn deadline() -> i64 {
    boot_ns() + TIMEOUT_NS
}

pub(in super::super) fn fresh_dispatch(deadline: i64) -> bool {
    let age = boot_ns() - (deadline - TIMEOUT_NS);
    (0..PREVIEW_WINDOW.as_nanos() as i64).contains(&age)
}

fn nonce(text: &str) -> Option<[u8; 32]> {
    let bytes: [u8; 32] = text.as_bytes().try_into().ok()?;
    bytes.iter().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')).then_some(bytes)
}

pub(super) fn token(text: &str) -> Option<&str> {
    let token = text.strip_suffix(" outputs level mute hp dim mono")?;
    nonce(token)?;
    Some(token)
}

#[cfg(all(feature = "panel-compat", target_os = "linux"))]
pub(in super::super) fn output_receipt(reply: &[u8], message: &str) -> Receipt {
    let Some(prefix) =
        std::str::from_utf8(reply).ok().and_then(|s| s.strip_suffix('\n')?.strip_suffix(message)?.strip_suffix(' '))
    else {
        return Receipt::Unknown;
    };
    match prefix {
        "declined" => Receipt::Declined,
        "changed" => Receipt::Changed,
        _ => prefix
            .strip_prefix("applied ")
            .and_then(nonce)
            .filter(|next| !message.as_bytes().starts_with(next))
            .map_or(Receipt::Unknown, Receipt::Applied),
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct OutputState {
    roles: [usize; 2],
    inputs: [Input; 2],
    focus: u8,
    values: [u8; 5],
}

#[derive(Debug)]
pub(in super::super) struct OutputRequest {
    pub(in super::super) deadline: i64,
    pub(in super::super) conflict: bool,
    before: OutputState,
    pub(super) expected: OutputState,
    seen: bool,
    next: Option<[u8; 32]>,
    matched: Option<i64>,
}

impl OutputRequest {
    pub(super) fn new(before: OutputState, kind: PanelControl, value: u8, deadline: i64) -> Self {
        let mut expected = before;
        expected.values[FIELDS.iter().position(|k| *k == kind).unwrap()] = value;
        Self { deadline, before, expected, seen: false, next: None, matched: None, conflict: false }
    }

    fn observe(&mut self, state: OutputState, grant: &str, used: &str, pulse: i64, receipt: Option<Receipt>) -> bool {
        // Old -> withdrawn -> successor is normal. Once seen, neither the
        // successor nor the target may disappear and then come back.
        self.seen |= state == self.expected;
        self.conflict |= state != self.expected && (self.seen || state != self.before);
        let next = token(grant).filter(|token| *token != used).and_then(nonce);
        self.conflict |= self.next.is_some() && self.next != next;
        self.next = next;
        let Some(Receipt::Applied(wanted)) = receipt else { return false };
        self.conflict |= next.is_some_and(|n| n != wanted);
        if self.conflict || !self.seen || next != Some(wanted) {
            return false;
        }
        // At least one strictly advancing sample after both the receipt
        // and a matching observation, even if the TCP grant arrived first.
        let first = *self.matched.get_or_insert(pulse);
        self.conflict |= pulse < first;
        pulse > first
    }
}

impl EngineMixer {
    pub(super) fn output_backend(&self) -> bool {
        self.store.property(CONTROLS).and_then(|p| p.extra.get("panel_backend")).is_some_and(|v| v == OUTPUT_BACKEND)
    }

    fn output_state(&self) -> Option<OutputState> {
        let tree = self.store.tree();
        let topology = self.store.topology_for_device(0)?;
        let mon = topology.monitor.as_ref()?;
        let [hp] = topology.headphones.as_slice() else { return None };
        if !self.panel_live()
            || self.store.meters().last_panel_progress()?.elapsed() >= PREVIEW_WINDOW
            || self.panel_flag("/TalkbackOn")?
            || self.panel_alt_selection()? != 0
            || self.panel_value("/devices/0/DirectMonitor")?.as_str()? != "off"
        {
            return None;
        }
        let focus = self.panel_value("/devices/0/FrontPanelFocus")?.as_str()?;
        let focus = ["monitor", "headphone", "input1", "input2"].iter().position(|s| *s == focus)? as u8;
        let inputs = [Input::read(self, 0, 65)?, Input::read(self, 1, 65)?];
        for (i, input) in inputs.iter().enumerate() {
            if input.linked
                || self.panel_input_monitor(i)?
                || tree.children(&format!("/devices/0/inputs/{i}/preamps")) != ["0"]
            {
                return None;
            }
        }
        let typed = |path: &str, ty| {
            self.store.property(path).is_some_and(|p| p.meta.readonly && p.meta.ty.as_deref() == Some(ty))
        };
        // Require unique explicit roles, even on rows with no measured
        // level. The ordinary and legacy observers can use name aliases.
        for index in tree.children("/devices/0/outputs") {
            let base = format!("/devices/0/outputs/{index}");
            let path = format!("{base}/IOType");
            let role = self.str_at(&path);
            if (role == Some("Monitor")) != (base == mon.base)
                || (role == Some("Headphone")) != (base == hp.base)
                || ((base == mon.base || base == hp.base) && !typed(&path, "string"))
            {
                return None;
            }
        }
        if !typed(&mon.level_db(), "float")
            || !typed(&mon.level(), "float")
            || !typed(self.panel_headphone_level(1)?, "float")
            || ![mon.mute(), mon.dim(), mon.mono()].iter().all(|path| typed(path, "bool"))
            || !(0.0..=1.0).contains(&self.panel_number(&mon.level())?)
        {
            return None;
        }
        let (level, muted) = self.panel_mon()?;
        Some(OutputState {
            roles: [mon.index, hp.index],
            inputs,
            focus,
            values: [level, u8::from(muted), HP.value(self)?, Dim.value(self)?, Mono.value(self)?],
        })
    }

    pub(super) fn output_control<'a>(&self, kind: PanelControl, text: &'a str) -> Option<RuntimeControl<'a>> {
        let index = FIELDS.iter().position(|k| *k == kind)?;
        let token = token(text)?;
        let state = self.output_state()?;
        let key = KEYS.iter().find(|(_, k)| *k == kind)?.0;
        let grant = Grant {
            token,
            key,
            policy: Policy::Outputs(state),
            mic_edit: false,
            parked_pad: false,
            parked_pair: false,
            hp_max: None,
            line_max: None,
        };
        let current = state.values[index];
        let focus = self.panel_value("/devices/0/FrontPanelFocus")?.as_str()?;
        Some(RuntimeControl { id: kind.id(&grant, focus, current), grant, current, attenuate_only: false })
    }

    pub(in super::super) fn poll_readback(&mut self) -> bool {
        let Some(p) = self.monitor_client.as_ref().and_then(|c| c.pending.as_ref()) else { return true };
        if p.offer.outputs.is_none() {
            return self.runtime_confirmed(&p.offer);
        }
        let observation = self
            .runtime_property()
            .filter(|_| self.output_backend())
            .and_then(|text| Some((self.output_state()?, text.to_owned(), self.store.meters().pulse())));
        let p = self.monitor_client.as_mut().unwrap().pending.as_mut().unwrap();
        let output = p.offer.outputs.as_mut().unwrap();
        let Some((state, grant, pulse)) = observation else {
            output.conflict = true;
            return false;
        };
        let used = p.offer.message.split_once(' ').unwrap().0;
        output.observe(state, &grant, used, pulse, p.received)
    }
}

#[cfg(all(test, feature = "panel-compat", target_os = "linux"))]
mod tests {
    use super::*;
    use crate::panel_monitor::{Protocol, read_receipt, send_request};
    use rack::{Action, MixerModel};
    use serde_json::json;
    use std::io::Write;
    use std::os::unix::net::UnixStream;
    use std::time::{Duration, Instant};
    use ua_engine::{MockEngine, MockOptions, Property, Tree, Value};

    const USED: &str = "0123456789abcdef0123456789abcdef";
    const NEXT: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    const OTHER: &str = "cccccccccccccccccccccccccccccccc";
    const HP_LEVEL: &str = "/devices/0/outputs/5/CRMonitorLevel";

    fn grant(nonce: &str) -> String {
        format!("{nonce} outputs level mute hp dim mono")
    }

    fn panel() -> Tree {
        let mut tree = Tree::new();
        tree.set_value("/MeterPulse", 1.0.into());
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/DeviceOnline", true.into());
        tree.set_value("/devices/0/DeviceTypeID", "Apollo Twin MkII".into());
        tree.set_property(
            CONTROLS,
            Property::from_json(&json!({
                "type":"string", "readonly":true, "value":grant(USED),
                "panel_control":true, "panel_backend":OUTPUT_BACKEND
            })),
        );
        for (index, role) in [(4, "Monitor"), (5, "Headphone")] {
            tree.set_property(
                &format!("/devices/0/outputs/{index}/IOType"),
                Property::from_json(&json!({
                    "type":"string", "readonly":true, "value":role
                })),
            );
        }
        let mut report = |path: &str, ty: &str, value| {
            tree.set_property(
                path,
                Property::from_json(&json!({
                    "type":ty, "readonly":true, "panel_readback":true, "value":value
                })),
            );
        };
        report("/TalkbackOn", "bool", json!(false));
        report("/devices/0/AltMonSelection", "int", json!(0));
        report("/devices/0/FrontPanelFocus", "string", json!("input1"));
        report("/devices/0/DirectMonitor", "string", json!("off"));
        report("/devices/0/outputs/4/CRMonitorLevel", "float", json!(0));
        report("/devices/0/outputs/4/CRMonitorLevelTapered", "float", json!(1));
        report(HP_LEVEL, "float", json!(-96));
        for key in ["Mute", "DimOn", "MixToMono"] {
            report(&format!("/devices/0/outputs/4/{key}"), "bool", json!(true));
        }
        for i in 0..2 {
            let input = format!("/devices/0/inputs/{i}");
            report(&format!("{input}/IOType"), "string", json!("Mic"));
            report(&format!("{input}/Stereo"), "bool", json!(false));
            report(&format!("{input}/DirectMonitor"), "string", json!("off"));
            report(&format!("{input}/preamps/0/Gain"), "float", json!(65));
            for key in ["48V", "HiZ", "Pad", "LowCut", "Phase"] {
                report(&format!("{input}/preamps/0/{key}"), "bool", json!(false));
            }
        }
        tree
    }

    fn until(mixer: &mut EngineMixer, ready: impl Fn(&EngineMixer) -> bool) {
        let limit = Instant::now() + Duration::from_secs(5);
        loop {
            mixer.pump();
            if ready(mixer) {
                return;
            }
            assert!(Instant::now() < limit, "{:?}", mixer.panel_monitor_status());
            std::thread::sleep(Duration::from_millis(1));
        }
    }

    fn live() -> (MockEngine, EngineMixer) {
        let server = MockEngine::start(panel(), MockOptions::default()).unwrap();
        let mut mixer = EngineMixer::connect_panel(server.endpoint()).with_monitor_socket(Some("/unused".into()));
        until(&mut mixer, |m| m.store.meters().pulse() == 1);
        server.push("/MeterPulse", 2.0);
        until(&mut mixer, |m| m.panel_controls_ready());
        (server, mixer)
    }

    #[test]
    fn exact_metadata_and_output_only_capability() {
        let accepts = |tree| {
            let mut mixer =
                EngineMixer::new(ua_engine::Store::from_snapshot(ua_engine::Snapshot::new(tree, Default::default())));
            mixer.panel_only = true;
            mixer.runtime_property().is_some()
        };
        let view = EngineMixer::new(ua_engine::Store::from_snapshot(ua_engine::Snapshot::new(panel(), Default::default())));
        assert!(view.panel_mute_status_only(false));
        assert!(!view.panel_mute_status_only(true));
        assert!(accepts(panel()));
        for (key, bad) in [
            ("panel_mute_only", json!(false)),
            ("panel_mute_only", json!(true)),
            ("panel_control", json!(1)),
            ("readonly", json!(false)),
            ("type", json!("float")),
            ("value", json!(format!("{USED} desktop3 level mute hp dim mono"))),
            ("value", json!(format!("{USED} outputs level mute hp dim"))),
            ("value", json!(format!("{} direct1", grant(USED)))),
            ("value", json!(grant(&USED.to_uppercase()))),
        ] {
            let mut tree = panel();
            let mut prop = tree.property(CONTROLS).unwrap().to_json();
            prop[key] = bad;
            tree.set_property(CONTROLS, Property::from_json(&prop));
            assert!(!accepts(tree), "{key}");
        }
        assert!(super::super::capability(&grant(USED), Level, false).is_none());
    }

    #[test]
    fn all_five_controls_require_a_live_matching_grant_and_exact_values() {
        let (server, mut mixer) = live();
        for &(key, kind) in KEYS {
            let hit = mixer.surface_control(kind);
            assert_eq!(hit.is_some(), FIELDS.contains(&kind), "{key}");
            if let Some(id) = hit {
                let control = mixer.runtime_control(kind).unwrap();
                if kind.knob() {
                    for raw in 0..=192 {
                        assert_eq!(control.grant.target(kind, control.current, f64::from(raw) / 192.0), Some(raw));
                    }
                } else {
                    let before = deadline();
                    let offer = mixer.runtime_offer(&Action::Tap(id)).unwrap();
                    let end = offer.outputs.unwrap().deadline;
                    assert!((before..=deadline()).contains(&end));
                    assert_eq!(offer.message, format!("{USED} {key} 1 0 {end}"));
                }
            }
        }
        let stale = mixer.panel_control(Mute).unwrap();
        mixer.store_mut().apply([(CONTROLS.into(), grant(NEXT).into())]);
        assert!(mixer.runtime_offer(&Action::Tap(stale)).is_none());
        for (path, bad) in [
            (HP_LEVEL, Value::Number(-95.25)),
            ("/devices/0/outputs/4/MixToMono", 1.0.into()),
            ("/devices/0/outputs/4/CRMonitorLevelTapered", Value::Null),
            ("/devices/0/outputs/5/IOType", "Cue".into()),
            ("/devices/0/inputs/0/preamps/0/48V", true.into()),
            ("/devices/0/inputs/1/DirectMonitor", "on".into()),
            ("/devices/0/FrontPanelFocus", "unset".into()),
            ("/devices/0/DirectMonitor", "unknown".into()),
            ("/TalkbackOn", true.into()),
        ] {
            let good = mixer.store.value(path).unwrap().clone();
            mixer.store_mut().apply([(path.into(), bad)]);
            assert!(!mixer.panel_controls_ready(), "{path}");
            mixer.store_mut().apply([(path.into(), good)]);
            assert!(mixer.panel_controls_ready(), "{path}");
        }
        assert!(server.write_commands().is_empty());
    }

    #[test]
    fn missing_output_socket_cannot_have_dispatched() {
        let absent = std::path::Path::new("/dev/null/monitor.sock");
        let result = crate::panel_monitor::request(absent, "unused", Protocol::Outputs(deadline()), Instant::now());
        assert_eq!(result.unwrap(), Receipt::NotSent);

        // Once write_all is attempted, conservatively keep even a broken
        // pipe in the transport-error (unknown) class.
        let (client, peer) = UnixStream::pair().unwrap();
        drop(peer);
        assert!(send_request(client, "unused", Protocol::Outputs(deadline()), Instant::now()).is_err());
    }

    #[test]
    fn output_receipts_pin_the_full_line_and_require_a_distinct_successor_and_eof() {
        let end = deadline();
        assert!(fresh_dispatch(end));
        assert!(!fresh_dispatch(end - 500_000_000));
        let message = format!("{USED} level 191 192 {end}");
        let applied = format!("applied {NEXT} {message}\n");
        for (reply, result) in [
            (applied.clone(), Receipt::Applied([b'b'; 32])),
            (format!("declined {message}\n"), Receipt::Declined),
            (format!("changed {message}\n"), Receipt::Changed),
            (format!("applied {message}\n"), Receipt::Unknown),
            (applied.replace(NEXT, USED), Receipt::Unknown),
            (applied.replace(NEXT, &NEXT.to_uppercase()), Receipt::Unknown),
            (applied.replace("191 192", "192 191"), Receipt::Unknown),
            (applied.replace(&end.to_string(), "23"), Receipt::Unknown),
            (applied.repeat(2), Receipt::Unknown),
        ] {
            let (client, mut server) = UnixStream::pair().unwrap();
            server.write_all(reply.as_bytes()).unwrap();
            drop(server);
            assert_eq!(
                read_receipt(client, &message, Protocol::Outputs(end), Instant::now(), Duration::from_secs(1)).unwrap(),
                result
            );
        }
    }

    #[test]
    fn pre_send_expiry_is_provably_unsent_but_late_wire_eof_is_unknown() {
        use std::io::Read;
        let (client, mut server) = UnixStream::pair().unwrap();
        let stale = deadline() - 500_000_000;
        let message = format!("{USED} hp 0 192 {stale}");
        assert_eq!(send_request(client, &message, Protocol::Outputs(stale), Instant::now()).unwrap(), Receipt::NotSent);
        assert_eq!(server.read(&mut [0]).unwrap(), 0);

        let (client, mut server) = UnixStream::pair().unwrap();
        let expired = boot_ns() - 1;
        let message = format!("{USED} hp 0 192 {expired}");
        writeln!(server, "applied {NEXT} {message}").unwrap();
        drop(server);
        assert_eq!(
            read_receipt(client, &message, Protocol::Outputs(expired), Instant::now(), Duration::from_secs(1)).unwrap(),
            Receipt::Unknown
        );
    }

    // Hold the worker result until the gesture has queued another position.
    fn held(mixer: &mut EngineMixer) -> (rack::ControlId, std::sync::mpsc::Sender<Receipt>) {
        mixer.monitor_client.as_mut().unwrap().request = |_, _, _, _| Ok(Receipt::Unknown);
        let id = mixer.panel_control(HP).unwrap();
        mixer.apply(&Action::GestureBegin(id.clone()));
        mixer.apply(&Action::Set(id.clone(), 1.0));
        let (sender, receiver) = std::sync::mpsc::channel();
        mixer.monitor_client.as_mut().unwrap().pending.as_mut().unwrap().result = receiver;
        mixer.apply(&Action::Set(id.clone(), 0.25));
        (id, sender)
    }

    #[test]
    fn applied_then_physical_movement_requires_a_new_press_without_locking_the_owner() {
        let (_server, mut mixer) = live();
        let (id, sender) = held(&mut mixer);
        sender.send(Receipt::Applied([b'b'; 32])).unwrap();
        mixer.store_mut().apply([(HP_LEVEL.into(), 0.0.into()), (CONTROLS.into(), grant(NEXT).into())]);
        mixer.pump();
        mixer.pump();
        assert!(mixer.panel_change_pending());
        mixer.store_mut().apply([
            ("/devices/0/outputs/4/CRMonitorLevel".into(), (-1.0).into()),
            (CONTROLS.into(), grant(OTHER).into()),
        ]);
        mixer.store.meters().ingest("/MeterPulse/value", &3.0.into());
        mixer.pump();
        assert_eq!(mixer.panel_monitor_status(), Some("Setting changed again"));
        assert_eq!(mixer.monitor_client.as_ref().unwrap().consumed, Some((USED.into(), Receipt::Changed)));
        assert!(mixer.panel_control(HP).unwrap().strip.contains(OTHER));
        mixer.apply(&Action::Set(id.clone(), 0.5));
        mixer.apply(&Action::GestureEnd(id));
        assert!(mixer.panel_controls_ready());
        assert!(mixer.panel_preview(HP).is_none());
    }

    #[test]
    fn delayed_ui_honours_a_queued_result_but_never_continues_the_drag() {
        for (result, notice, consumed) in [
            (Some(Receipt::NotSent), "Change not sent", None),
            (Some(Receipt::Declined), "Change declined", Some(Receipt::Declined)),
            (Some(Receipt::Applied([b'b'; 32])), "Setting changed again", Some(Receipt::Changed)),
            (None, "Change unconfirmed", None),
        ] {
            let (_server, mut mixer) = live();
            let (id, sender) = held(&mut mixer);
            if let Some(receipt) = result {
                sender.send(receipt).unwrap();
            }
            let p = mixer.monitor_client.as_mut().unwrap().pending.as_mut().unwrap();
            p.offer.outputs.as_mut().unwrap().deadline = boot_ns() - 1;
            mixer.pump();
            let client = mixer.monitor_client.as_ref().unwrap();
            assert_eq!(client.consumed, consumed.map(|r| (USED.into(), r)));
            assert_eq!(client.failed, result.is_none());
            assert!(client.turn.is_none() && client.pending.is_none());
            assert_eq!(mixer.panel_monitor_status(), Some(notice));
            assert_eq!(mixer.panel_control(HP).is_some(), result == Some(Receipt::NotSent));
            mixer.apply(&Action::Set(id.clone(), 0.75));
            mixer.apply(&Action::GestureEnd(id));
            assert!(!mixer.panel_change_pending());
            mixer.store_mut().apply([(CONTROLS.into(), grant(NEXT).into())]);
            mixer.pump();
            assert_eq!(mixer.panel_controls_ready(), result.is_some());
        }
    }

    #[test]
    fn a_reversed_goal_waits_for_the_exact_successor_reading_and_advancing_pulse() {
        let (server, mut mixer) = live();
        mixer.monitor_client.as_mut().unwrap().request = |_, message, _, _| {
            Ok(if message.starts_with(USED) { Receipt::Applied([b'b'; 32]) } else { Receipt::Declined })
        };
        let id = mixer.panel_control(HP).unwrap();
        mixer.apply(&Action::GestureBegin(id.clone()));
        mixer.apply(&Action::Set(id.clone(), 1.0));
        assert!(mixer.panel_was_enabled(Mute));
        assert!(mixer.panel_control(Mute).is_none());
        mixer.apply(&Action::Set(id.clone(), 0.75));
        let before = deadline();
        mixer.apply(&Action::Set(id.clone(), 0.0));
        let after = deadline();
        mixer.apply(&Action::GestureEnd(id));
        let pending = |m: &EngineMixer| m.monitor_client.as_ref().unwrap().pending.as_ref().unwrap().received;
        until(&mut mixer, |m| pending(m).is_some());
        assert_eq!(mixer.panel_preview(HP), Some(-96.0));
        mixer.store_mut().apply([(CONTROLS.into(), grant(NEXT).into())]);
        mixer.pump();
        mixer.store_mut().apply([(HP_LEVEL.into(), 0.0.into())]);
        mixer.pump();
        mixer.pump();
        let first = &mixer.monitor_client.as_ref().unwrap().pending.as_ref().unwrap().offer;
        assert!(first.message.starts_with(&format!("{USED} hp 0 192 ")));
        mixer.store.meters().ingest("/MeterPulse/value", &3.0.into());
        mixer.pump();
        let second = &mixer.monitor_client.as_ref().unwrap().pending.as_ref().unwrap().offer;
        let end = second.outputs.as_ref().unwrap().deadline;
        assert!((before..=after).contains(&end));
        assert_eq!(second.message, format!("{NEXT} hp 192 0 {end}"));
        until(&mut mixer, |m| !m.panel_change_pending());
        assert_eq!(mixer.panel_monitor_status(), Some("Change declined"));
        assert!(mixer.panel_control(HP).is_none());
        assert!(mixer.panel_preview(HP).is_none());
        assert!(server.write_commands().is_empty());
    }

    #[test]
    fn a_competing_nonce_or_setting_cannot_be_undone_by_returning_to_the_expected_value() {
        let (_server, mixer) = live();
        let state = mixer.output_state().unwrap();
        let receipt = Some(Receipt::Applied([b'b'; 32]));
        for (field, token) in [(0, NEXT), (2, NEXT), (4, NEXT), (2, OTHER)] {
            let mut request = OutputRequest::new(state, HP, 192, deadline());
            let expected = request.expected;
            assert!(!request.observe(expected, "", USED, 2, None));
            let mut changed = expected;
            if token == NEXT {
                changed.values[field] = 0;
            }
            assert!(!request.observe(changed, &grant(token), USED, 3, None));
            for pulse in 4..=6 {
                assert!(!request.observe(expected, &grant(NEXT), USED, pulse, receipt));
            }
            assert!(request.conflict);
        }
    }
}
