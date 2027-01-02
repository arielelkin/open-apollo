//! Continuous desktop and duplex output turns. Keep one hardware operation in flight and
//! one replaceable pointer position. Only a confirmed edit may hand the
//! gesture to a fresh grant. Never send a backlog of intermediate levels.
use super::{Action, ControlId, EngineMixer, Grant, Offer, PREVIEW_WINDOW, PanelControl, Policy, RuntimeControl};
use super::super::Receipt;
use std::time::Instant;

pub(crate) struct Turn {
    pub(super) id: ControlId,
    kind: PanelControl,
    focus: String,
    key: &'static str,
    mic: bool,
    policy: Policy,
    // Stamp a replacement goal when the user moves, before any wait for
    // the previous operation or the socket worker.
    deadline: Option<i64>,
    pub(super) origin: u8,
    pub(super) goal: u8,
    sent: u8,
    // None between dispatch and the first matching new grant.
    bound: Option<ControlId>,
    moved: Instant,
    pub(in super::super) released: bool,
}

enum Step {
    Hold,
    Send(Offer),
}

impl Turn {
    // LINE can start below the first writable gain. A nonzero starting
    // gain or a dispatched edit excludes that position for this turn.
    fn gain_engaged(&self) -> bool {
        matches!(self.kind, PanelControl::Gain(_)) && self.sent != 0
    }

    pub(super) fn new(kind: PanelControl, control: RuntimeControl<'_>, focus: &str) -> Self {
        let RuntimeControl { current, grant, id, .. } = control;
        Self {
            bound: Some(id.clone()), id, kind, focus: focus.to_owned(), key: grant.key, mic: grant.mic_edit,
            policy: grant.policy, deadline: None,
            origin: current, goal: current, sent: current, moved: Instant::now(), released: false,
        }
    }

    fn step(&mut self, mixer: &EngineMixer) -> Option<Step> {
        let client = mixer.monitor_client.as_ref()?;
        if client.failed || client.ended || !mixer.panel_live()
            || mixer.panel_value("/devices/0/FrontPanelFocus")?.as_str()? != self.focus
            || (self.sent != self.goal && (self.moved.elapsed() >= PREVIEW_WINDOW
                || self.deadline.is_some_and(|d| !super::outputs::fresh_dispatch(d))))
        {
            return None;
        }
        let live = self.kind.value(mixer)?;
        if let Some(p) = &client.pending {
            // A physical turn to a third value always takes precedence.
            return (self.bound.is_none() && p.offer.runtime == Some((self.kind, self.sent))
                && !p.offer.outputs.as_ref().is_some_and(|o| o.conflict)
                && (live == self.sent || Some(live) == p.offer.preview_from)).then_some(Step::Hold);
        }
        if live != self.sent { return None; }
        if self.bound.is_none() {
            let (used, receipt) = client.consumed.as_ref()?;
            let text = mixer.runtime_property()?;
            match (self.policy, receipt) {
                (Policy::Outputs(_), Receipt::Applied(next))
                    if super::outputs::token(text)?.as_bytes() == next => (),
                (Policy::Desktop, Receipt::Confirmed) => {
                    // The desktop grant subscription can lag the receipt and readback.
                    if text.is_empty() || text.split_once(' ')?.0 == used { return Some(Step::Hold); }
                }
                _ => return None,
            }
        }
        let control = mixer.runtime_control(self.kind)?;
        if control.grant.policy != self.policy || control.grant.key != self.key
            || control.grant.mic_edit != self.mic || self.bound.as_ref().is_some_and(|id| id != &control.id)
        {
            return None;
        }
        if self.sent == self.goal {
            self.bound = Some(control.id);
            return Some(Step::Hold);
        }
        self.sent = self.goal;
        self.bound = None;
        let offer = control.offer_at(self.kind, self.goal, mixer.panel_mon()?, self.deadline);
        if let Some(output) = &offer.outputs {
            self.policy = Policy::Outputs(output.expected);
        }
        Some(Step::Send(offer))
    }
}

impl EngineMixer {
    /// During a turn, bound further wheel motion relative to the last
    /// dispatch. Readback can still be one operation behind on reversal,
    /// and the unsent goal must never advance the limit.
    pub fn panel_encoder(&self, kind: PanelControl, db: f64) -> (f64, u16) {
        let Some(turn) = self.turn_for(kind).filter(|t| !t.released) else { return kind.encoder(db) };
        kind.encoder(match kind {
            PanelControl::Gain(_) => f64::from(turn.sent),
            _ => ua_engine::tapers::monitor::db_from_hw(turn.sent),
        })
    }

    pub(super) fn turn_for(&self, kind: PanelControl) -> Option<&Turn> {
        self.monitor_client.as_ref()?.turn.as_ref().filter(|t| t.kind == kind)
    }

    pub(crate) fn update_turn(&mut self, action: &Action) -> bool {
        let Some(client) = self.monitor_client.as_mut() else { return false };
        let Some(turn) = client.turn.as_mut() else { return false };
        if matches!(turn.policy, Policy::Outputs(_))
            && matches!(action, Action::GestureBegin(_) | Action::Tap(_)) {
            client.turn = None;
            return false;
        }
        if turn.released || turn.id != *action.id() { return false; }
        match action {
            Action::Set(_, position) => {
                if let Some(goal) = Grant::desktop_target(turn.kind, turn.origin, *position) {
                    turn.goal = if turn.gain_engaged() {
                        goal.max(ua_engine::tapers::preamp::MIN_DB as u8)
                    } else { goal };
                    turn.moved = Instant::now();
                    if matches!(turn.policy, Policy::Outputs(_)) {
                        turn.deadline = Some(super::outputs::deadline());
                    }
                }
            }
            Action::GestureEnd(_) => turn.released = true,
            _ => return false,
        }
        true
    }

    pub(in super::super) fn advance_turn(&mut self) -> bool {
        let Some(mut turn) = self.monitor_client.as_mut().and_then(|c| c.turn.take()) else { return false };
        if turn.released && turn.goal == turn.sent { return true; }
        let Some(step) = turn.step(self) else { return true };
        let send = matches!(step, Step::Send(_));
        if let Step::Send(offer) = step { self.dispatch_monitor(offer); }
        if !(send && turn.released) {
            self.monitor_client.as_mut().unwrap().turn = Some(turn);
        }
        send
    }
}

#[test]
#[cfg(all(feature = "panel-compat", target_os = "linux"))]
fn wheel_limit_follows_dispatch_even_with_old_readback_and_a_reversed_goal() {
    let mut mixer = EngineMixer::new(ua_engine::Store::new());
    mixer.panel_only = true;
    let mut mixer = mixer.with_monitor_socket(Some("/unused".into()));
    let kind = PanelControl::Level;
    let text = "0123456789abcdef0123456789abcdef desktop3 level";
    let grant = super::capability(text, kind, true).unwrap();
    let id = kind.id(&grant, "monitor", 96);
    let control = RuntimeControl { grant, current: 96, id: id.clone(), attenuate_only: false };
    let mut turn = Turn::new(kind, control, "monitor");
    turn.sent = 108;
    mixer.monitor_client.as_mut().unwrap().turn = Some(turn);
    for goal in [120.0, 96.0] {
        assert!(mixer.update_turn(&Action::Set(id.clone(), goal / 192.0)));
        assert_eq!(mixer.panel_encoder(kind, -48.0), (108.0 / 192.0, 192));
    }
    assert!(mixer.update_turn(&Action::GestureEnd(id)));
    assert_eq!(mixer.panel_encoder(kind, -48.0), (0.5, 192));
}

#[test]
#[cfg(all(feature = "panel-compat", target_os = "linux"))]
fn line_zero_retires_on_dispatch_even_before_the_owner_replies() {
    let mut mixer = EngineMixer::new(ua_engine::Store::new());
    mixer.panel_only = true;
    let mut mixer = mixer.with_monitor_socket(Some("/unused".into()));
    let kind = PanelControl::Gain(1);
    let text = "0123456789abcdef0123456789abcdef desktop3 gain2";
    let grant = super::capability(text, kind, true).unwrap();
    let id = kind.id(&grant, "monitor", 0);
    let control = RuntimeControl { grant, current: 0, id: id.clone(), attenuate_only: false };
    mixer.monitor_client.as_mut().unwrap().turn = Some(Turn::new(kind, control, "monitor"));
    let step = 1.0 / 56.0;
    assert!(mixer.update_turn(&Action::Set(id.clone(), step)));
    assert_eq!(mixer.turn_for(kind).unwrap().goal, 10);
    assert_eq!(mixer.panel_encoder(kind, 0.0), (0.0, 56));
    mixer.monitor_client.as_mut().unwrap().turn.as_mut().unwrap().sent = 10;
    assert_eq!(mixer.panel_encoder(kind, 0.0), (0.0, 55));
    assert_eq!(mixer.panel_encoder(PanelControl::Gain(0), 0.0), (0.0, 56));
    for (pos, expected) in [(0.0, 10), (2.0 * step, 11)] {
        assert!(mixer.update_turn(&Action::Set(id.clone(), pos)));
        assert_eq!(mixer.turn_for(kind).unwrap().goal, expected);
    }
}
