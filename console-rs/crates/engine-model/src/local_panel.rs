//! Bound output gestures on the private mixer connection. The display and
//! the generic writer never supply hardware state. Keep at most one edit
//! in flight and retain only the last position of the same continuous turn.

#[cfg(all(feature = "local-socket", target_os = "linux"))]
use super::Control;
use super::{Action, ControlId, EngineMixer, PanelControl, Store};
#[cfg(all(feature = "local-socket", target_os = "linux"))]
use ua_engine::{PanelGesture, PanelOffer, PanelReceipt, PanelRole, PanelValue, PendingPanel, tapers::monitor};

pub(super) struct Controls {
    tree: u64,
    notice: Option<&'static str>,
    turn: Option<Turn>,
    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    pending: Option<Pending>,
}

struct Turn {
    hit: ControlId,
    kind: PanelControl,
    origin: f64,
    sent: f64,
    goal: f64,
    released: bool,
    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    bound: PanelOffer,
    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    latest: Option<PanelGesture>,
}

impl Controls {
    pub(super) fn from_store(_store: &Store) -> Option<Self> {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if _store.connection()?.options().local_socket.is_some() {
            return Some(Self { pending: None, turn: None, notice: None, tree: _store.tree_revision() });
        }
        None
    }

    pub(super) fn poll(&mut self, store: &mut Store, live: bool) -> bool {
        if self.tree != store.tree_revision() {
            self.tree = store.tree_revision();
            self.notice = None;
            self.turn = None;
            #[cfg(all(feature = "local-socket", target_os = "linux"))]
            {
                self.pending = None;
            }
            return true;
        }
        if !live {
            self.turn = None;
        }
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if let Some(p) = &mut self.pending {
            let interrupted = p.request.interrupted(store) && self.turn.take().is_some();
            let Some(result) = p.poll(store) else { return interrupted };
            let preamp = p.request.offer().role().is_preamp();
            self.pending = None;
            self.notice = match result {
                Outcome::Continue(next) => {
                    self.notice = None;
                    if let Some(turn) = &mut self.turn {
                        turn.bound = next;
                    }
                    self.advance(store);
                    return true;
                }
                Outcome::Changed => Some(if preamp { "Input changed again" } else { "Output changed again" }),
                Outcome::Declined => Some("Edit declined"),
                Outcome::Unknown => Some("Edit unconfirmed"),
                Outcome::Done => None,
            };
            self.turn = None;
            return true;
        }
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if self.turn.is_some() {
            return self.advance(store);
        }
        false
    }

    pub(super) fn pending(&self) -> bool {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        return self.pending.is_some();
        #[cfg(not(all(feature = "local-socket", target_os = "linux")))]
        false
    }

    pub(super) fn cancel(&mut self) -> bool {
        self.turn.take().is_some()
    }

    pub(super) fn preview(&self, kind: PanelControl) -> Option<f64> {
        let t = self.turn.as_ref().filter(|t| t.kind == kind)?;
        (t.goal != t.origin || t.sent != t.origin).then_some(t.goal)
    }

    pub(super) fn turning(&self, kind: PanelControl) -> bool {
        self.turn.as_ref().is_some_and(|t| t.kind == kind && !t.released && t.goal != t.origin)
    }

    pub(super) fn encoder_db(&self, kind: PanelControl) -> Option<f64> {
        self.turn.as_ref().filter(|t| t.kind == kind && !t.released).map(|t| t.sent)
    }

    /// The owner empties the grant for every viewer while it checks a
    /// write. Only use the persistent output profile for layout, never hits.
    pub(super) fn output_profile(&self, _store: &Store) -> bool {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        return _store.connection().is_some_and(|c| c.options().allow_panel_outputs)
            && _store.property("/devices/0/PanelControls").is_some_and(|p| {
                p.extra.get("panel_backend").and_then(|v| v.as_str()) == Some("engine-v1")
                    && p.extra.get("panel_control").and_then(|v| v.as_bool()) == Some(true)
                    && !p.extra.contains_key("panel_mute_only")
            });
        #[cfg(not(all(feature = "local-socket", target_os = "linux")))]
        false
    }

    pub(super) fn was_enabled(&self, _kind: PanelControl) -> bool {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        return self.pending.as_ref().is_some_and(|p| role(_kind).is_some_and(|r| p.request.offer().included(r)));
        #[cfg(not(all(feature = "local-socket", target_os = "linux")))]
        false
    }
}

impl EngineMixer {
    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    pub fn connect_local(path: std::path::PathBuf, writes: bool) -> Self {
        let options = ua_engine::Options {
            local_socket: Some(path),
            allow_panel_mute: writes,
            allow_panel_outputs: writes,
            allow_panel_preamps: writes,
            send_identity: false,
            ..Default::default()
        };
        // The socket path replaces the TCP endpoint, even during reconnect.
        Self::connect_with(ua_engine::Endpoint::new("127.0.0.1", 0), options, false)
    }

    /// Both presentations must cancel held controls on focus or view changes.
    pub fn uses_local_controls(&self) -> bool {
        self.local_panel.is_some()
    }

    pub fn local_panel_status(&self) -> Option<&'static str> {
        let peer = self.local_panel.as_ref()?;
        if peer.notice.is_some() {
            return peer.notice;
        }
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if !peer.pending()
            && let Some(profile) = self.store.panel_offer(PanelRole::Mute)
        {
            return Some(if profile.mute_only() {
                "MON mute only"
            } else if profile.has_preamps() {
                "Mixer controls"
            } else {
                "Output controls"
            });
        }
        None
    }

    pub(super) fn bound_encoder(&self, _kind: PanelControl) -> Option<rack::model::KnobBinding> {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        {
            let kind = _kind;
            let controls = self.local_panel.as_ref()?;
            if !self.panel_live() {
                return None;
            }
            let (id, db) = if let Some(t) = controls.turn.as_ref().filter(|t| t.kind == kind && !t.released) {
                (t.hit.clone(), t.sent)
            } else {
                if controls.pending() {
                    return None;
                }
                let (id, offer) = binding(&self.store, kind)?;
                let PanelValue::Db(db) = offer.current() else { return None };
                (id, db)
            };
            let (position, steps) = kind.encoder(db);
            Some(rack::model::KnobBinding::Encoder { id, position, steps })
        }
        #[cfg(not(all(feature = "local-socket", target_os = "linux")))]
        None
    }

    pub(super) fn local_control(&self, kind: PanelControl) -> Option<ControlId> {
        let peer = self.local_panel.as_ref()?;
        if !self.panel_live() {
            return None;
        }
        if let Some(t) = peer.turn.as_ref().filter(|t| t.kind == kind && !t.released) {
            return Some(t.hit.clone());
        }
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if !peer.pending() {
            return binding(&self.store, kind).map(|(id, _)| id);
        }
        None
    }

    pub(super) fn apply_local(&mut self, _action: &Action) {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        {
            let gesture = PanelGesture::begin();
            let id = _action.id();
            let Some(kind) = PanelControl::from_surface_id(id) else { return };
            // Coalesce before pumping: a reply may authorize the next step
            // during that pump. Never send an intermediate pointer position.
            if let Some(peer) = &mut self.local_panel
                && let Some(t) = &mut peer.turn
                && !t.released
                && t.hit == *id
            {
                match _action {
                    Action::Set(_, position) if (0.0..=1.0).contains(position) => {
                        let Some(goal) = db_at(t.kind, t.origin, t.sent, *position) else { return };
                        t.goal = goal;
                        t.latest = Some(gesture);
                        self.pump();
                        return;
                    }
                    Action::GestureEnd(_) => {
                        t.released = true;
                        self.pump();
                        return;
                    }
                    _ => (),
                }
            }
            if !matches!(_action, Action::GestureBegin(_) | Action::Tap(_) | Action::Toggle(_)) {
                return;
            }
            if let Some(peer) = &mut self.local_panel {
                peer.cancel();
            }
            self.pump();
            if !self.panel_live() {
                return;
            }
            let Some(peer) = &mut self.local_panel else { return };
            if peer.pending() {
                return;
            }
            let Some((current, bound)) = binding(&self.store, kind) else { return };
            if current != *id {
                return;
            }
            match (_action, bound.current()) {
                (Action::GestureBegin(_), PanelValue::Db(origin)) => {
                    peer.turn = Some(Turn {
                        hit: current,
                        kind,
                        bound,
                        origin,
                        sent: origin,
                        goal: origin,
                        released: false,
                        latest: None,
                    });
                }
                (Action::Tap(_) | Action::Toggle(_), PanelValue::Bool(on)) => {
                    peer.issue(&mut self.store, bound, PanelValue::Bool(!on), gesture);
                }
                (Action::Tap(_), source @ (PanelValue::Mic | PanelValue::Line)) => {
                    let target = if source == PanelValue::Mic { PanelValue::Line } else { PanelValue::Mic };
                    peer.issue(&mut self.store, bound, target, gesture);
                }
                _ => (),
            }
        }
    }
}

#[cfg(all(feature = "local-socket", target_os = "linux"))]
use live::{Outcome, Pending, binding, db_at, role};

#[cfg(all(feature = "local-socket", target_os = "linux"))]
mod live {
    use super::*;

    pub(super) fn db_at(kind: PanelControl, origin: f64, sent: f64, position: f64) -> Option<f64> {
        if matches!(kind, PanelControl::Gain(_)) {
            let code = kind.encoder_target(origin as u8, position)?;
            let floor = if sent > 0.0 { ua_engine::tapers::preamp::MIN_DB } else { 0.0 };
            Some(f64::from(code).max(floor))
        } else {
            Some(monitor::db_from_hw(kind.encoder_target(monitor::hw_from_db_exact(origin)?, position)?))
        }
    }

    pub(super) fn role(kind: PanelControl) -> Option<PanelRole> {
        Some(match kind {
            PanelControl::Level => PanelRole::Level,
            PanelControl::Headphones(1) => PanelRole::Hp,
            PanelControl::Mute => PanelRole::Mute,
            PanelControl::Dim => PanelRole::Dim,
            PanelControl::Mono => PanelRole::Mono,
            PanelControl::InputMonitoring(index) => PanelRole::InputMonitoring(index),
            PanelControl::InputMute(index) => PanelRole::InputMute(index),
            PanelControl::Gain(index) => PanelRole::Gain(index),
            PanelControl::LowCut(index) => PanelRole::LowCut(index),
            PanelControl::Phase(index) => PanelRole::Phase(index),
            PanelControl::MicLine(index) => PanelRole::Source(index),
            PanelControl::MicPad(index) => PanelRole::Pad(index),
            PanelControl::Link(index) => PanelRole::Link(index),
            _ => return None,
        })
    }

    pub(super) fn binding(store: &Store, kind: PanelControl) -> Option<(ControlId, PanelOffer)> {
        let offer = store.panel_offer(role(kind)?)?;
        let (index, control) = match offer.role() {
            PanelRole::Level => (0, Control::MonitorLevel),
            PanelRole::Hp => (1, Control::MonitorLevel),
            PanelRole::Mute => (0, Control::MonitorMute),
            PanelRole::Dim => (0, Control::MonitorDim),
            PanelRole::Mono => (0, Control::MonitorMono),
            PanelRole::InputMonitoring(index) => {
                let PanelValue::Bool(on) = offer.current() else { return None };
                (index, Control::DirectMonitor(!on))
            }
            PanelRole::InputMute(index) => (index, Control::Mute),
            PanelRole::Gain(index) => (index, Control::Preamp("preamp_gain".into())),
            PanelRole::LowCut(index) => (index, Control::Preamp("low_cut".into())),
            PanelRole::Phase(index) => (index, Control::Preamp("phase".into())),
            PanelRole::Pad(index) => (index, Control::Preamp("pad".into())),
            PanelRole::Link(index) => (index, Control::Preamp("link".into())),
            PanelRole::Source(index) => {
                let strip = store.topology_for_device(0)?.input(index)?;
                let target = match offer.current() {
                    PanelValue::Mic => "Line",
                    PanelValue::Line => "Mic",
                    _ => return None,
                };
                let n = strip.io_type_choices.iter().position(|name| name == target)?;
                (index, Control::InputSource(n.try_into().ok()?))
            }
        };
        let strip = format!(
            "surface/{index}/peer/{}/{}/{}/{}/{}/{}/{}",
            offer.connection_id(),
            offer.generation(),
            offer.tree_revision(),
            offer.revision(),
            offer.movement(),
            offer.nonce(),
            offer.property()
        );
        Some((ControlId { strip: strip.into(), control }, offer))
    }

    pub(super) struct Pending {
        pub(super) request: PendingPanel,
        next: Option<String>,
        sample: Option<i64>,
    }

    pub(super) enum Outcome {
        Continue(PanelOffer),
        Changed,
        Declined,
        Unknown,
        Done,
    }

    impl Pending {
        pub(super) fn poll(&mut self, store: &Store) -> Option<Outcome> {
            if self.request.expired() {
                return Some(Outcome::Unknown);
            }
            if self.next.is_none() {
                match self.request.try_take()? {
                    PanelReceipt::Confirmed => return Some(Outcome::Done),
                    PanelReceipt::Changed => return Some(Outcome::Changed),
                    PanelReceipt::Declined => return Some(Outcome::Declined),
                    PanelReceipt::Unknown => return Some(Outcome::Unknown),
                    PanelReceipt::Applied(next) => self.next = Some(next),
                }
            }

            // A receipt proves this step, not ownership of the next one.
            // Observe its exact successor across a fresh panel sample. A
            // second writer or physical movement ends the gesture.
            let before = self.request.offer();
            let after = store.panel_offer(before.role())?;
            if !after.continues(before, self.request.target(), self.next.as_ref()?) {
                return Some(Outcome::Changed);
            }
            let pulse = store.panel_pulse()?;
            let first = *self.sample.get_or_insert(pulse);
            match pulse.cmp(&first) {
                std::cmp::Ordering::Less => Some(Outcome::Unknown),
                std::cmp::Ordering::Equal => None,
                std::cmp::Ordering::Greater => Some(Outcome::Continue(after)),
            }
        }
    }

    impl Controls {
        pub(super) fn issue(
            &mut self,
            store: &mut Store,
            before: PanelOffer,
            target: PanelValue,
            gesture: PanelGesture,
        ) {
            match store.request_panel(&before, target, gesture) {
                Ok(request) => {
                    self.pending = Some(Pending { request, next: None, sample: None });
                    self.notice = Some(if before.role().is_preamp() { "Checking input" } else { "Checking output" });
                }
                Err(_) => {
                    self.turn = None;
                    self.notice = Some("Edit unavailable");
                }
            }
        }

        pub(super) fn advance(&mut self, store: &mut Store) -> bool {
            let Some(turn) = self.turn.as_mut() else { return false };
            if store.panel_offer(turn.bound.role()).as_ref() != Some(&turn.bound) {
                return self.cancel();
            }
            if turn.goal == turn.sent {
                turn.latest = None;
                return turn.released && self.cancel();
            }
            let Some(gesture) = turn.latest.take() else { return false };
            turn.sent = turn.goal;
            let target = PanelValue::Db(turn.goal);
            let before = turn.bound.clone();
            self.issue(store, before, target, gesture);
            true
        }
    }
}

#[cfg(all(test, feature = "local-socket", target_os = "linux"))]
mod tests {
    use super::*;

    #[test]
    fn gain_never_rises_on_a_downward_turn_or_writes_zero_when_reversing() {
        let kind = PanelControl::Gain(3);
        assert_eq!(db_at(kind, 0.0, 0.0, 0.0), Some(0.0));
        assert_eq!(db_at(kind, 0.0, 0.0, 1.0 / 56.0), Some(10.0));
        assert_eq!(db_at(kind, 0.0, 10.0, 0.0), Some(10.0));
        for db in 10..=65 {
            let db = f64::from(db);
            let (origin, steps) = kind.encoder(db);
            assert_eq!(db_at(kind, db, db, origin), Some(db));
            let lower = (origin - 1.0 / f64::from(steps)).max(0.0);
            assert_eq!(db_at(kind, db, db, lower), Some((db - 1.0).max(10.0)));
        }
    }

    #[test]
    fn both_layouts_start_at_the_measured_code_and_decrease_without_a_taper_round_trip() {
        for kind in [PanelControl::Level, PanelControl::Headphones(1)] {
            for code in 0..=monitor::MAX_HW {
                let db = monitor::db_from_hw(code);
                let (position, steps) = kind.encoder(db);
                let decrement = 1.0 / f64::from(steps);
                let db_at = |p| db_at(kind, db, db, p).unwrap();
                assert_eq!(db_at(position), db);
                assert_eq!(db_at((position - decrement).max(0.0)), monitor::db_from_hw(code.saturating_sub(1)));
                assert_eq!(db_at((position - decrement) + decrement), db);
            }
        }
    }
}
