//! Pointer and keyboard helpers that do not need a window: double-click detection, wheel
//! steps on drag controls, and the keyboard shortcut map.

use std::time::{Duration, Instant};

use rack::{Action, ControlId, Hit, HitKind};
use crate::panel::inserts::editor;
use winit::keyboard::{Key, KeyCode, ModifiersState, NamedKey, PhysicalKey};

pub const DOUBLE_CLICK: Duration = Duration::from_millis(400);
/// Value change per wheel line on a knob/fader (Option/Alt + wheel), and with Shift too.
pub const WHEEL_STEP: f64 = 0.01;
pub const WHEEL_STEP_FINE: f64 = 0.001;
/// Touchpad pixels per wheel line.
pub const PIXELS_PER_LINE: f64 = 24.0;
/// MON and HP use half-dB ticks. Bound both a single wheel packet and
/// the movement waiting for dispatch, rather than the whole gesture.
const OUTPUT_TICKS_PER_LINE: f64 = 4.0;
const MAX_WHEEL_LINES: f64 = 3.0;
// Spread three lines across a slow (~350 ms) panel dispatch. This is
// an input rate limit only. No timer can advance a stopped wheel.
const WHEEL_WINDOW: Duration = Duration::from_millis(350);

/// Second press within [`DOUBLE_CLICK`] at (nearly) the same spot.
#[derive(Default)]
pub struct ClickTracker {
    last: Option<(Instant, (f64, f64))>,
    paired: bool,
}

impl ClickTracker {
    /// Guard relay buttons across the entire burst, even if the pointer moves.
    pub fn rapid(&self, now: Instant) -> bool {
        self.last.is_some_and(|(t, _)| now.duration_since(t) < DOUBLE_CLICK)
    }

    /// Also true on a third click where a new menu replaced the previous one.
    pub fn repeated_at(&self, now: Instant, pos: (f64, f64), slop: f64) -> bool {
        self.rapid(now) && self.last.is_some_and(|(_, p)| (p.0 - pos.0).hypot(p.1 - pos.1) <= slop)
    }

    /// Records a press at `pos` (pixels); returns whether it completes a double click.
    /// `slop` is the allowed movement in pixels.
    pub fn press(&mut self, now: Instant, pos: (f64, f64), slop: f64) -> bool {
        let double = !self.paired && self.repeated_at(now, pos, slop);
        // A double click consumes both presses: a third press starts over.
        self.paired = double;
        self.last = Some((now, pos));
        double
    }
}

/// Group a short burst of wheel events into one encoder gesture. Many
/// touchpads deliver fractions of a line. Keep those within the same
/// gesture. A confirmed desktop movement may renew its owner token.
#[derive(Default)]
pub struct Wheel {
    turn: Option<Turn>,
}

struct Turn {
    // Repeats belong to this turn only. Release, cancellation and receipts
    // retire the binding even if a new turn starts on the same knob.
    arrow: Option<(NamedKey, PhysicalKey)>,
    id: ControlId,
    rect: houston::Rect,
    steps: u16,
    position: f64,
    residual: f64,
    pace: WheelPace,
    end: Instant,
}

#[derive(Default)]
struct WheelPace {
    direction: f64,
    startup_lines: f64,
    available: f64,
}

impl WheelPace {
    fn limit(
        &mut self, elapsed: Duration, direction: f64, rate: f64, ticks_per_line: f64, distance: f64, residual: f64,
    ) -> f64 {
        if self.direction != direction || elapsed >= Duration::from_millis(100) {
            *self = Self { direction, ..Self::default() };
        }
        // Let two clicks through immediately. Count emitted ticks in
        // wheel lines so splitting a click into pixels costs the same.
        // A single large packet still consumes only one of the clicks.
        // Shift reduces the ticks per click, not the available dispatch
        // capacity. A slow fine scroll can fit every notch in that budget.
        if self.startup_lines > 0.0 {
            self.available += rate * MAX_WHEEL_LINES * elapsed.div_duration_f64(WHEEL_WINDOW);
        }
        let requested = distance.trunc().abs();
        if self.startup_lines < 2.0 {
            self.startup_lines += (requested / ticks_per_line).min(1.0);
            self.available = self.available.min(1.0);
            return distance;
        }
        // Save at most one tick of elapsed time, never rejected motion.
        // Otherwise a full pending target can release a multi-tick jump.
        let allowed = (self.available + 1e-12).floor().min(rate);
        self.available = (self.available - requested.min(allowed)).clamp(0.0, 1.0);
        // If a pixel packet would complete a tick too early, discard that
        // packet without losing the fraction accumulated before it.
        if requested <= allowed { distance }
        else if allowed == 0.0 { residual }
        else { direction * allowed }
    }
}

impl Wheel {
    pub fn editing_insert(&self) -> bool {
        self.turn.as_ref().is_some_and(|t| editor::belongs(&t.id))
    }

    pub fn active(&self) -> bool {
        self.turn.is_some()
    }

    pub fn deadline(&self) -> Option<Instant> {
        // The first OS repeat can arrive well after wheel momentum stops.
        // A held arrow has a physical release, so it needs no idle timer.
        self.turn.as_ref().filter(|t| t.arrow.is_none()).map(|t| t.end)
    }

    pub fn release_arrow(&mut self, physical: PhysicalKey) -> Option<Action> {
        let (_, held) = self.turn.as_ref()?.arrow?;
        if held != physical { return None; }
        self.finish()
    }

    pub fn finish(&mut self) -> Option<Action> {
        self.turn.take().map(|t| Action::GestureEnd(t.id))
    }

    pub fn finish_if_due(&mut self, now: Instant) -> Option<Action> {
        if self.deadline()? > now { return None; }
        self.finish()
    }

    pub fn editor_arrow(
        &mut self,
        hit: &Hit,
        key: NamedKey,
        shift: bool,
        press: Option<(PhysicalKey, bool)>,
    ) -> Option<Vec<Action>> {
        let arrow = press.map(|(physical, _)| (key, physical));
        if matches!(press, Some((_, true))) && !self.turn.as_ref().is_some_and(|t| t.id == hit.id && t.arrow == arrow) {
            return Some(vec![]);
        }
        let delta = if matches!(key, NamedKey::ArrowUp | NamedKey::ArrowRight) { 1. } else { -1. };
        let actions = self.scroll(std::slice::from_ref(hit), hit.rect.center(), delta, shift, false)?;
        if let Some(turn) = self.turn.as_mut().filter(|t| t.id == hit.id) {
            turn.arrow = arrow;
        }
        Some(actions)
    }

    /// The front-panel encoders accept plain wheel. Preserve the mixer's
    /// existing Alt gesture for faders and other controls over scroll areas.
    pub fn scroll(&mut self, hits: &[Hit], pos: (f32, f32), lines: f64, fine: bool, alt: bool) -> Option<Vec<Action>> {
        self.scroll_at(Instant::now(), hits, pos, lines, fine, alt)
    }

    fn scroll_at(&mut self, now: Instant, hits: &[Hit], pos: (f32, f32), lines: f64, fine: bool, alt: bool) -> Option<Vec<Action>> {
        if !lines.is_finite() || lines == 0.0 { return None; }
        let hit = hits.iter().rev().find(|h| h.rect.contains(pos.0, pos.1));
        // Preserve the original knob hit for double-click and drag. For a
        // wheel burst use the same fractional accumulator as panel encoders.
        let encoder = hit.and_then(editor::encoder);
        let hit = encoder.as_ref().or(hit);
        let end = now + Duration::from_millis(120);
        if self.editing_insert() && self.turn.as_ref().is_some_and(|t| !hit.is_some_and(|h| h.id == t.id)) {
            return Some(vec![]);
        }
        // After a physical override or a decline, wait for the wheel to
        // stop before using the replacement grant. The hit may disappear
        // temporarily. Even fractional input or motion against an end
        // stop is part of the original burst.
        if let Some(t) = &mut self.turn {
            let interrupted = match hit {
                Some(Hit { kind: HitKind::Encoder { steps, .. }, id, .. }) if *steps > 0 =>
                    engine_model::PanelControl::replaced_surface_turn(&t.id, id),
                _ => t.rect.contains(pos.0, pos.1),
            };
            if interrupted {
                t.end = end;
                return Some(Vec::new());
            }
        }
        let hit = hit?;
        let id = &hit.id;
        match &hit.kind {
            HitKind::Encoder { value, steps, .. } if *steps > 0 => {
                let mut actions = Vec::new();
                if self.turn.as_ref().is_none_or(|t| t.id != *id) {
                    self.turn = Some(Turn {
                        arrow: None,
                        id: id.clone(), rect: hit.rect, position: *value,
                        steps: *steps, residual: 0.0, pace: WheelPace::default(), end,
                    });
                    actions.push(Action::GestureBegin(id.clone()));
                }
                let turn = self.turn.as_mut().unwrap();
                let elapsed = end.saturating_duration_since(turn.end);
                turn.end = end;
                // The mixer interprets this entire gesture on its initial
                // scale, even if a readback retires a step at the low end.
                let scale = f64::from(turn.steps);
                let low = f64::from(turn.steps.saturating_sub(*steps));
                turn.position = turn.position.max(low / scale);
                let current = (turn.position * scale).round();
                // Do not bank oversize wheel packets or opposing fractions.
                // Apply the same rule to the hardware and plug-in editors.
                let insert = editor::belongs(id);
                let rate = if insert { (scale / 64.).max(1.) }
                    else if id.control == rack::Control::MonitorLevel { OUTPUT_TICKS_PER_LINE }
                    else { 1.0 };
                // On short banks a single step can already mean 5 dB or
                // a new frequency. Never skip settings on one packet.
                let cap = if insert && rate == 1.0 { 1.0 } else { MAX_WHEEL_LINES };
                let ticks_per_line = if fine { 1.0 } else { rate };
                let ticks = lines.clamp(-cap, cap) * ticks_per_line;
                if turn.residual * ticks < 0.0 { turn.residual = 0.0; }
                // Six one-pixel events make one output tick, subject to roundoff.
                let sum = turn.residual + ticks;
                let sum = if (sum - sum.round()).abs() < 1e-12 { sum.round() } else { sum };
                let distance = if insert {
                    // Input effects commit once at the end of the gesture.
                    sum.clamp(low - current, scale - current)
                } else {
                    // Only follow the last dispatch, never an unsent preview.
                    // Keep the original LINE scale after it retires tick zero.
                    let sent = low + (value * f64::from(*steps)).round();
                    let limit = MAX_WHEEL_LINES * rate;
                    let distance = sum.clamp(
                        ((sent - limit).max(low) - current).min(0.0),
                        ((sent + limit).min(scale) - current).max(0.0),
                    );
                    turn.pace.limit(elapsed, ticks.signum(), rate, ticks_per_line, distance, turn.residual)
                };
                turn.residual = distance.fract();
                if distance.abs() >= 1.0 {
                    turn.position = (turn.position + distance.trunc() / scale).clamp(0.0, 1.0);
                    actions.push(Action::Set(id.clone(), turn.position));
                }
                Some(actions)
            }
            // Consume scroll momentum over the editor without activating
            // ratio, EQ In/Out, or dismiss buttons.
            HitKind::Tap if editor::belongs(id) => Some(vec![]),
            HitKind::Drag { value, .. } | HitKind::Knob { value, .. } if alt => {
                let step = if fine { WHEEL_STEP_FINE } else { WHEEL_STEP };
                Some(vec![
                    Action::GestureBegin(id.clone()),
                    Action::Set(id.clone(), (value + lines * step).clamp(0.0, 1.0)),
                    Action::GestureEnd(id.clone()),
                ])
            }
            _ => None,
        }
    }
}

/// A key press or one scripted wheel command is a complete gesture.
pub fn wheel_actions(hits: &[Hit], x: f32, y: f32, lines: f64, fine: bool, alt: bool) -> Option<Vec<Action>> {
    let mut wheel = Wheel::default();
    let mut actions = wheel.scroll(hits, (x, y), lines, fine, alt)?;
    actions.extend(wheel.finish());
    Some(actions)
}

/// Cancelling a downward wheel preview on Up would step from the old,
/// louder reading. Leave the gesture intact until it finishes or Esc.
pub fn panel_key(key: &Key, wheel: &Wheel) -> Option<NamedKey> {
    use NamedKey::*;
    match key {
        Key::Named(k @ (ArrowUp | ArrowDown | ArrowLeft | ArrowRight)) if wheel.editing_insert() => Some(*k),
        Key::Named(k @ (Tab | Enter | Space | ArrowUp | ArrowDown | ArrowLeft | ArrowRight))
            if !wheel.active() => Some(*k),
        _ => None,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Command {
    Quit,
    ToggleFullscreen,
    ZoomReset,
    ZoomIn,
    ZoomOut,
    ToggleViewMode,
    ToggleCompact,
    ToggleStats,
    Escape,
}

impl Command {
    pub fn panel_shortcut(self) -> bool {
        matches!(self, Self::Quit | Self::ToggleFullscreen | Self::ZoomReset |
                 Self::ZoomIn | Self::ZoomOut | Self::ToggleViewMode | Self::ToggleStats)
    }
}

#[test]
fn panel_shortcuts_leave_mixer_layout_alone() {
    assert!(Command::Quit.panel_shortcut());
    assert!(Command::ToggleFullscreen.panel_shortcut());
    assert!(!Command::ToggleCompact.panel_shortcut());
    assert!(!Command::Escape.panel_shortcut());
}

/// Route close to the window that received the key, before popup keys are forwarded
/// to the mixer. Some window managers intercept Alt+F4 and send CloseRequested directly.
pub fn close_window(key: &Key, physical: PhysicalKey, mods: ModifiersState) -> bool {
    if mods == ModifiersState::ALT {
        return *key == Key::Named(NamedKey::F4);
    }
    if mods != ModifiersState::CONTROL && mods != ModifiersState::SUPER {
        return false;
    }
    match key {
        Key::Character(s) if s.is_ascii() => s.eq_ignore_ascii_case("w"),
        _ => physical == PhysicalKey::Code(KeyCode::KeyW),
    }
}

/// Keyboard shortcuts. Characters are matched on the logical key (layout aware); the physical
/// key is the fallback for layouts whose keys produce non-ASCII characters.
pub fn shortcut(key: &Key, physical: PhysicalKey, mods: ModifiersState) -> Option<Command> {
    let ctrl = mods.control_key() || mods.super_key();
    match key {
        Key::Named(NamedKey::Escape) => return Some(Command::Escape),
        Key::Named(NamedKey::F1) => return Some(Command::ToggleStats),
        Key::Named(NamedKey::F11) => return Some(Command::ToggleFullscreen),
        Key::Named(NamedKey::Tab) if !ctrl && !mods.alt_key() => {
            return Some(Command::ToggleCompact);
        }
        _ => {}
    }
    if !ctrl {
        return None;
    }
    let ch = match key {
        Key::Character(s) if s.is_ascii() => s.to_ascii_lowercase(),
        _ => match physical {
            PhysicalKey::Code(KeyCode::KeyQ) => "q".into(),
            PhysicalKey::Code(KeyCode::Digit0 | KeyCode::Numpad0) => "0".into(),
            PhysicalKey::Code(KeyCode::Digit1 | KeyCode::Numpad1) => "1".into(),
            PhysicalKey::Code(KeyCode::Equal | KeyCode::NumpadAdd) => "=".into(),
            PhysicalKey::Code(KeyCode::Minus | KeyCode::NumpadSubtract) => "-".into(),
            _ => return None,
        },
    };
    match ch.as_str() {
        "q" if mods == ModifiersState::CONTROL || mods == ModifiersState::SUPER => Some(Command::Quit),
        "0" | ")" => Some(Command::ZoomReset),
        "1" | "!" => Some(Command::ToggleViewMode),
        "=" | "+" => Some(Command::ZoomIn),
        "-" | "_" => Some(Command::ZoomOut),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use houston::Rect;
    use rack::Control;

    #[test]
    fn rapid_presses_include_the_third_click_and_pointer_drift() {
        let mut c = ClickTracker::default();
        let start = Instant::now();
        for n in 0..5 {
            let time = start + Duration::from_millis(n * 300);
            assert_eq!(c.rapid(time), n > 0);
            c.press(time, (if n < 2 { 10.0 } else { 22.0 }, 10.0), 4.0);
        }
        assert!(!c.rapid(start + Duration::from_millis(1600)));
    }

    #[test]
    fn picker_clicks_cannot_reach_an_insert_action_under_the_same_pointer() {
        let mut c = ClickTracker::default();
        let start = Instant::now();
        let mut eligible = vec![];
        for (ms, x) in [(0, 300.), (150, 300.), (300, 301.), (450, 302.), (500, 60.), (950, 60.)] {
            let time = start + Duration::from_millis(ms);
            if !c.repeated_at(time, (x, 145.5), 4.) { eligible.push(ms); }
            c.press(time, (x, 145.5), 4.);
        }
        assert_eq!(eligible, [0, 500, 950]);
    }

    #[test]
    fn double_click() {
        let mut c = ClickTracker::default();
        let t = Instant::now();
        assert!(!c.press(t, (10.0, 10.0), 4.0));
        assert!(c.press(t + Duration::from_millis(200), (12.0, 11.0), 4.0));
        assert!(
            !c.press(t + Duration::from_millis(300), (12.0, 11.0), 4.0),
            "third press starts over"
        );
        assert!(
            !c.press(t + Duration::from_millis(900), (12.0, 11.0), 4.0),
            "too slow"
        );
        assert!(
            !c.press(t + Duration::from_millis(1000), (40.0, 11.0), 4.0),
            "moved"
        );
    }

    #[test]
    fn encoder_wheel_uses_four_ticks_for_outputs_and_one_for_gain_or_shift() {
        for (name, control, steps, ticks) in [
            ("panel-test-gain1", Control::Preamp("preamp_gain".into()), 55, 1.0),
            ("panel-test-level", Control::MonitorLevel, 192, 4.0),
            ("panel-test-hp", Control::MonitorLevel, 192, 4.0),
        ] {
            let id = ControlId { strip: name.into(), control };
            let hits = [Hit {
                rect: Rect::new(0.0, 0.0, 10.0, 10.0),
                id: id.clone(),
                kind: HitKind::Encoder { value: 0.5, steps, span: 300.0 },
            }];
            for fine in [true, false] {
                let per_line = if fine { 1.0 } else { ticks };
                for lines in [-1.0, 1.0] {
                    let actions = wheel_actions(&hits, 1.0, 1.0, lines, fine, true).unwrap();
                    assert_eq!(actions, vec![
                        Action::GestureBegin(id.clone()),
                        Action::Set(id.clone(), 0.5 + lines * per_line / f64::from(steps)),
                        Action::GestureEnd(id.clone()),
                    ]);
                }
            }
            for lines in [0.0, f64::NAN, f64::INFINITY] {
                assert!(wheel_actions(&hits, 1.0, 1.0, lines, false, true).is_none());
            }
        }
    }

    #[test]
    fn gain_wheel_keeps_the_gesture_scale_when_line_leaves_zero() {
        let id = ControlId { strip: "panel-test-gain1".into(), control: Control::Preamp("preamp_gain".into()) };
        let mut wheel = Wheel::default();
        let mut scroll = |live_db, lines| {
            let (value, steps) = engine_model::PanelControl::Gain(0).encoder(live_db);
            let hits = [Hit {
                rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
                kind: HitKind::Encoder { value, steps, span: 300.0 },
            }];
            let actions = wheel.scroll(&hits, (5.0, 5.0), lines, false, false).unwrap();
            actions.into_iter().find_map(|action| match action {
                Action::Set(_, v) => Some((v * 56.0).round() as i32),
                _ => None,
            })
        };
        // The owner interprets the entire gesture relative to the first
        // reading, even after it has confirmed the first writable gain.
        assert_eq!(scroll(0.0, 1.0), Some(1));
        assert_eq!(scroll(10.0, -0.75), None);
        assert_eq!(scroll(10.0, 28.0), Some(4));
        assert_eq!(scroll(13.0, 3.0), Some(7));
        assert_eq!(scroll(13.0, -50.0), Some(4));
        assert_eq!(scroll(13.0, -3.0), Some(1));
        assert_eq!(scroll(10.0, -1.0), None);
        assert_eq!(scroll(10.0, 1.0), Some(2));
        // A reversal on an old hit may locally reach tick zero. The
        // mixer's new floor must apply before the next upward notch.
        assert_eq!(scroll(0.0, -2.0), Some(0));
        assert_eq!(scroll(10.0, 1.0), Some(2));
    }

    #[test]
    fn short_plugin_wheels_advance_one_setting_per_packet_and_keep_scrolling() {
        let id = ControlId { strip: "physical-insert/eqp/0".into(), control: Control::PluginParam(1) };
        let hits = [Hit {
            rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
            kind: HitKind::Encoder { value: 0.0, steps: 3, span: 300.0 },
        }];
        let mut wheel = Wheel::default();
        for (lines, step) in [(25.0, 1), (3.0, 2), (f64::MAX, 3), (-50.0, 2)] {
            let actions = wheel.scroll(&hits, (5., 5.), lines, false, false).unwrap();
            let Some(Action::Set(knob, value)) = actions.last() else { panic!("{actions:?}") };
            assert_eq!(knob, &id);
            assert!((value * 3.0 - f64::from(step)).abs() < 1e-12);
        }
    }

    #[test]
    fn gain_wheel_discards_outward_motion_at_both_stops() {
        for db in [0.0, 10.0, 65.0] {
            let mut wheel = Wheel::default();
            let id = ControlId { strip: "panel-test-gain1".into(), control: Control::Preamp("preamp_gain".into()) };
            let (value, steps) = engine_model::PanelControl::Gain(0).encoder(db);
            let hits = [Hit {
                rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
                kind: HitKind::Encoder { value, steps, span: 300.0 },
            }];
            let outward = if db == 65.0 { 1.0 } else { -1.0 };
            let mut scroll = |lines| wheel.scroll(&hits, (5.0, 5.0), lines, false, false).unwrap();
            assert_eq!(scroll(outward * 0.75), [Action::GestureBegin(id.clone())]);
            assert_eq!(scroll(-outward), [Action::Set(id, value - outward / f64::from(steps))]);
        }
    }

    #[test]
    fn output_scroll_limits_each_event_and_the_unsent_target_and_reverses_at_either_stop() {
        let id = ControlId { strip: "panel-test-level".into(), control: Control::MonitorLevel };
        for start in [1.0_f64, 96.0, 190.0] {
            let hits = [Hit {
                rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
                kind: HitKind::Encoder { value: start / 192.0, steps: 192, span: 300.0 },
            }];
            let mut wheel = Wheel::default();
            let mut scroll = |lines, fine| wheel.scroll(&hits, (5.0, 5.0), lines, fine, false).unwrap();
            let high = (start + 12.0).min(192.0);
            let low = (start - 12.0).max(0.0);
            assert_eq!(scroll(0.125, false), [Action::GestureBegin(id.clone())]);
            let reversed = (high - 1.0 - 12.0).max(low);
            for (lines, fine, expected) in [(0.5, true, start + 1.0), (100.0, false, high),
                                            (-1.0, true, high - 1.0), (-100.0, false, reversed),
                                            (1.0, false, reversed + 4.0)] {
                let actions = scroll(lines, fine);
                let [Action::Set(_, value)] = actions.as_slice() else { panic!("{actions:?}") };
                assert!((value * 192.0 - expected).abs() < 1e-9);
                if expected == high { assert!(scroll(20.0, false).is_empty()); }
            }
            assert_eq!(wheel.finish(), Some(Action::GestureEnd(id.clone())));
        }
    }

    #[test]
    fn sustained_shift_scroll_keeps_each_tick_within_the_output_budget() {
        for name in ["level", "hp"] {
            let id = ControlId { strip: format!("panel-first-{name}").into(), control: Control::MonitorLevel };
            let hits = [Hit {
                rect: Rect::new(0., 0., 10., 10.), id: id.clone(),
                kind: HitKind::Encoder { value: 0.5, steps: 192, span: 300. },
            }];
            for sign in [-1., 1.] {
                let mut wheel = Wheel::default();
                let start = Instant::now();
                for n in 0..12 {
                    let now = start + Duration::from_millis(n * 50);
                    let actions = wheel.scroll_at(now, &hits, (5., 5.), sign, true, false).unwrap();
                    let Some(Action::Set(owner, v)) = actions.last() else { panic!("{name} lost tick {n}") };
                    assert_eq!(owner, &id);
                    assert_eq!((v * 192.).round(), 96. + (n + 1) as f64 * sign);
                }
                // With no further dispatch the next tick must still be held.
                let now = start + Duration::from_millis(600);
                assert!(wheel.scroll_at(now, &hits, (5., 5.), sign, true, false).unwrap().is_empty());
                assert_eq!(wheel.finish(), Some(Action::GestureEnd(id.clone())));
            }
        }
    }

    #[test]
    fn fractional_output_clicks_match_whole_lines_before_pacing() {
        for name in ["level", "hp"] {
            let id = ControlId { strip: format!("panel-first-{name}").into(), control: Control::MonitorLevel };
            let hits = [Hit {
                rect: Rect::new(0., 0., 10., 10.), id: id.clone(),
                kind: HitKind::Encoder { value: 0.5, steps: 192, span: 300. },
            }];
            for (packets, interval) in [(4, 8), (24, 2)] {
                for (fine, ticks) in [(false, 4), (true, 1)] {
                    for sign in [-1.0, 1.0] {
                        let start = Instant::now();
                        let mut wheel = Wheel::default();
                        let mut current = 96.0;
                        for packet in 1..=2 * packets {
                            let now = start + Duration::from_millis(packet * interval);
                            let lines = sign / packets as f64;
                            let actions = wheel.scroll_at(now, &hits, (5., 5.), lines, fine, false).unwrap();
                            if let Some(Action::Set(owner, v)) = actions.last() {
                                assert_eq!(owner, &id);
                                current = (v * 192.).round();
                            }
                            let expected = 96.0 + sign * (packet * ticks / packets) as f64;
                            assert_eq!(current, expected, "{name} fine={fine} packet={packet}/{packets}");
                        }
                        assert_eq!(wheel.finish(), Some(Action::GestureEnd(id.clone())));
                    }
                }
            }
        }
    }

    #[test]
    fn sustained_panel_wheel_spreads_steps_across_slow_dispatches() {
        for (control, steps, rate) in [
            (Control::Preamp("preamp_gain".into()), 55, 1),
            (Control::MonitorLevel, 192, 4),
        ] {
            let id = ControlId { strip: "panel-first-gain1".into(), control };
            for (period, lines, ack) in [
                (25, 1.0, 280), (25, 1.0, 350), (25, -0.5, 350), (25, 0.25, 350), (50, -1.0, 350),
            ] {
                let mut wheel = Wheel::default();
                let start = Instant::now();
                let mut current = f64::from(steps / 2);
                let mut sent = current;
                let mut dispatch = None;
                let mut moves = Vec::new();
                for packet in 0..=1750 / period {
                    let ms = packet * period;
                    if let Some(due) = dispatch && ms >= due {
                        sent = current;
                        dispatch = Some(due + ack);
                    }
                    let hit = Hit {
                        rect: Rect::new(0., 0., 10., 10.), id: id.clone(),
                        kind: HitKind::Encoder { value: sent / f64::from(steps), steps, span: 300. },
                    };
                    let now = start + Duration::from_millis(ms);
                    let actions = wheel.scroll_at(now, &[hit], (5., 5.), lines, false, false).unwrap();
                    if let Some(Action::Set(owner, v)) = actions.last() {
                        assert_eq!(owner, &id);
                        let next = (v * f64::from(steps)).round();
                        assert!((next - current) * lines > 0.0);
                        assert!((next - sent).abs() <= 3.0 * f64::from(rate));
                        if rate == 4 && period == 25 && lines == 1.0 && moves.len() >= 2 {
                            assert_eq!(next - current, 1.0, "jump at {ms} ms");
                        }
                        current = next;
                        if dispatch.is_none() {
                            sent = current;
                            dispatch = Some(ms + ack);
                        }
                        moves.push(ms);
                    }
                }
                assert!(moves.len() >= 14, "{moves:?}");
                let max_gap = if period == 25 { 125 } else { 150 };
                assert!(moves.windows(2).all(|pair| pair[1] - pair[0] <= max_gap), "{moves:?}");
                if rate == 1 && period == 50 {
                    assert_eq!(&moves[..6], &[0, 50, 150, 250, 350, 500]);
                }
                assert_eq!(wheel.finish_if_due(wheel.deadline().unwrap()), Some(Action::GestureEnd(id.clone())));
                assert!(!wheel.active());
            }
        }
    }

    #[test]
    fn paced_wheel_reverses_immediately_and_respects_slow_clicks() {
        let id = ControlId { strip: "panel-first-gain1".into(), control: Control::Preamp("preamp_gain".into()) };
        let hits = [Hit {
            rect: Rect::new(0., 0., 10., 10.), id: id.clone(),
            kind: HitKind::Encoder { value: 20. / 55., steps: 55, span: 300. },
        }];
        let mut wheel = Wheel::default();
        let start = Instant::now();
        let mut scroll = |ms, lines| {
            let now = start + Duration::from_millis(ms);
            let actions = wheel.scroll_at(now, &hits, (5., 5.), lines, false, false).unwrap();
            match actions.last() {
                Some(Action::Set(_, v)) => Some((v * 55.).round() as i32),
                _ => None,
            }
        };
        assert_eq!(scroll(0, 1.), Some(21));
        assert_eq!(scroll(25, 1.), Some(22));
        assert_eq!(scroll(50, 1.), None);
        assert_eq!(scroll(75, -1.), Some(21));
        assert_eq!(scroll(175, -1.), Some(20));
        assert_eq!(scroll(275, -1.), Some(19));
        assert_eq!(scroll(375, -1.), Some(18));
    }

    #[test]
    fn continuous_wheel_follows_dispatch_without_banking_motion_while_busy() {
        for (name, control, steps, initial, rate) in [
            ("level", Control::MonitorLevel, 192, 96, 4),
            ("hp", Control::MonitorLevel, 192, 96, 4),
            ("gain1", Control::Preamp("preamp_gain".into()), 55, 24, 1),
        ] {
            let id = ControlId { strip: format!("panel-first-{name}").into(), control };
            for sign in [1, -1] {
                let mut wheel = Wheel::default();
                let mut now = Instant::now();
                let mut scroll = |sent: i32, lines: f64| {
                    let hit = Hit {
                        rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
                        kind: HitKind::Encoder { value: f64::from(sent) / f64::from(steps), steps, span: 300.0 },
                    };
                    // Start each pair at a slow click interval within the
                    // gesture. Pile up the busy packets at touchpad speed.
                    now += Duration::from_millis(if lines == 2.0 { 119 } else { 5 });
                    let actions = wheel.scroll_at(now, &[hit], (5.0, 5.0), f64::from(sign) * lines, false, false).unwrap();
                    match actions.as_slice() {
                        [] | [Action::GestureBegin(_)] => None,
                        [Action::Set(_, v)] | [Action::GestureBegin(_), Action::Set(_, v)] =>
                            Some((v * f64::from(steps)).round() as i32),
                        _ => panic!("{actions:?}"),
                    }
                };
                let mut sent = initial;
                for _ in 0..3 {
                    // Two notches together, then an oversized packet. Only
                    // one more notch fits while this operation is pending.
                    assert_eq!(scroll(sent, 2.0), Some(sent + sign * rate * 2));
                    let next = sent + sign * rate * 3;
                    assert_eq!(scroll(sent, f64::MAX), Some(next));
                    for _ in 0..30 { assert_eq!(scroll(sent, 1.125), None); }
                    sent = next;
                }
                // After a dispatch only new movement counts. The first
                // opposite tick cancels an unfinished forward fraction.
                let pixels = 24 / rate;
                for _ in 1..pixels { assert_eq!(scroll(sent, 1.0 / PIXELS_PER_LINE), None); }
                assert_eq!(scroll(sent, 1.0 / PIXELS_PER_LINE), Some(sent + sign));
                assert_eq!(scroll(sent, 1.0 / PIXELS_PER_LINE), None);
                assert_eq!(scroll(sent, -1.0 / f64::from(rate)), Some(sent));
                assert_eq!(wheel.finish_if_due(wheel.deadline().unwrap()), Some(Action::GestureEnd(id.clone())));
                assert!(!wheel.active());
            }
        }
    }

    #[test]
    fn wheel_at_a_stop_cannot_oppose_a_physical_level_change() {
        for (key, control, steps) in [
            ("level", Control::MonitorLevel, 192),
            ("hp", Control::MonitorLevel, 192),
            ("gain1", Control::Preamp("preamp_gain".into()), 55),
        ] {
            for (start, direction) in [(0.0, -1.0), (1.0, 1.0)] {
                let mut wheel = Wheel::default();
                let pos = (5.0, 5.0);
                let id = ControlId { strip: format!("panel-first-{key}").into(), control: control.clone() };
                let mut hits = [Hit {
                    rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
                    kind: HitKind::Encoder { value: start, steps, span: 300.0 },
                }];
                for _ in 0..4 { wheel.scroll(&hits, pos, direction * 0.125, false, false).unwrap(); }
                hits[0].id.strip = format!("panel-override-{key}").into();
                hits[0].kind = HitKind::Encoder { value: 0.5, steps, span: 300.0 };
                assert!(wheel.scroll(&hits, pos, direction, false, false).unwrap().is_empty());
                assert_eq!(wheel.finish_if_due(wheel.deadline().unwrap()), Some(Action::GestureEnd(id)));
                assert!(matches!(wheel.scroll(&hits, pos, direction, false, false).unwrap().as_slice(),
                                 [Action::GestureBegin(new), Action::Set(_, _)] if new == &hits[0].id));
            }
        }
    }

    #[test]
    fn wheel_reversal_and_missing_hits_do_not_rearm_an_interrupted_burst() {
        let mut wheel = Wheel::default();
        let pos = (5.0, 5.0);
        let id = ControlId { strip: "panel-first.monitor.96-level".into(), control: Control::MonitorLevel };
        let mut hits = [Hit {
            rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
            kind: HitKind::Encoder { value: 0.5, steps: 192, span: 300.0 },
        }];
        wheel.scroll(&hits, pos, 3.0, false, false).unwrap();
        assert_eq!(wheel.scroll(&hits, pos, -3.0, false, false).unwrap(), [Action::Set(id.clone(), 0.5)]);
        let before = Instant::now();
        wheel.turn.as_mut().unwrap().end = before;
        assert!(wheel.scroll(&[], pos, 1.0, false, false).unwrap().is_empty());
        assert!(wheel.finish_if_due(before).is_none());
        for token in ["panel-~wait.monitor.96-level", "panel-fresh.monitor.96-level"] {
            hits[0].id.strip = token.into();
            assert!(wheel.scroll(&hits, pos, 1.0, false, false).unwrap().is_empty());
        }
        assert_eq!(wheel.finish(), Some(Action::GestureEnd(id)));
    }

    #[test]
    fn wheel_momentum_stops_after_an_override_until_the_burst_ends() {
        let mut wheel = Wheel::default();
        let pos = (5.0, 5.0);
        let id = ControlId { strip: "panel-first.monitor.96-level".into(), control: Control::MonitorLevel };
        let mut hits = [Hit {
            rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
            kind: HitKind::Encoder { value: 0.5, steps: 192, span: 300.0 },
        }];
        assert_eq!(wheel.scroll(&hits, pos, 20.0, false, false).unwrap(),
                   [Action::GestureBegin(id.clone()), Action::Set(id.clone(), 108.0 / 192.0)]);
        for token in ["panel-changed.monitor.48-level", "panel-next.monitor.48-level"] {
            hits[0].id.strip = token.into();
            hits[0].kind = HitKind::Encoder { value: 0.25, steps: 192, span: 300.0 };
            assert!(wheel.scroll(&hits, pos, 1.0, false, false).unwrap().is_empty());
        }
        assert_eq!(wheel.finish_if_due(wheel.deadline().unwrap()), Some(Action::GestureEnd(id)));
        let next = &hits[0].id;
        assert_eq!(wheel.scroll(&hits, pos, 1.0, false, false).unwrap(),
                   [Action::GestureBegin(next.clone()), Action::Set(next.clone(), 52.0 / 192.0)]);
        hits[0].id.strip = "panel-next.monitor.96-hp".into();
        assert_eq!(wheel.scroll(&hits, pos, 0.1, false, false).unwrap(),
                   [Action::GestureBegin(hits[0].id.clone())]);
    }

    #[test]
    fn pending_wheel_timer_cannot_finish_a_fresh_gesture_or_carry_over_ticks() {
        let preview = ControlId { strip: "panel-~new.monitor.96-level".into(), control: Control::MonitorLevel };
        let ready = ControlId { strip: "panel-new.monitor.96-level".into(), control: Control::MonitorLevel };
        let pos = (5.0, 5.0);
        for another_notch in [false, true] {
            let mut wheel = Wheel::default();
            let mut hits = [Hit {
                rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: preview.clone(),
                kind: HitKind::Encoder { value: 0.5, steps: 192, span: 300.0 },
            }];
            wheel.scroll(&hits, pos, 1.125, false, false).unwrap();
            hits[0].id = ready.clone();
            if another_notch {
                // Discard both the four pending ticks and the fractional remainder.
                assert_eq!(wheel.scroll(&hits, pos, 0.125, false, false).unwrap(),
                           [Action::GestureBegin(ready.clone())]);
                assert_eq!(wheel.scroll(&hits, pos, 0.125, false, false).unwrap(),
                           [Action::Set(ready.clone(), 0.5 + 1.0 / 192.0)]);
            }
            let end = wheel.deadline().unwrap();
            let id = if another_notch { &ready } else { &preview };
            assert_eq!(wheel.finish_if_due(end), Some(Action::GestureEnd(id.clone())));
            assert!(wheel.finish_if_due(end).is_none());
        }
    }

    #[test]
    fn plain_wheel_accumulates_only_on_the_visible_encoder_and_commits_once() {
        let id = ControlId { strip: "panel-first-hp".into(), control: Control::MonitorLevel };
        let mut hits = vec![Hit {
            rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
            kind: HitKind::Encoder { value: 0.5, steps: 192, span: 300.0 },
        }];
        let mut wheel = Wheel::default();
        let pos = (5.0, 5.0);
        assert_eq!(wheel.scroll(&hits, pos, 0.125, false, false).unwrap(), [Action::GestureBegin(id.clone())]);
        assert!(wheel.scroll(&hits, pos, 0.0625, false, false).unwrap().is_empty());
        assert_eq!(wheel.scroll(&hits, pos, 0.5625, false, false).unwrap(), [Action::Set(id.clone(), 0.5 + 3.0/192.0)]);
        assert_eq!(wheel.scroll(&hits, pos, -0.25, false, false).unwrap(), [Action::Set(id.clone(), 0.5 + 2.0/192.0)]);
        let end = wheel.deadline().unwrap();
        // Wayland can finish a touchpad gesture with a zero-delta event.
        assert!(wheel.scroll(&hits, pos, 0.0, false, false).is_none());
        assert!(wheel.finish_if_due(end - Duration::from_millis(1)).is_none());
        assert_eq!(wheel.finish_if_due(end), Some(Action::GestureEnd(id.clone())));
        assert!(wheel.finish_if_due(end).is_none() && wheel.deadline().is_none());
        wheel.scroll(&hits, pos, 0.125, false, false);
        hits[0].id.strip = "panel-second-hp".into();
        // A replaced grant cancels even a fractional first movement.
        assert!(wheel.scroll(&hits, pos, 0.125, false, false).unwrap().is_empty());
        let cancelled = wheel.deadline().unwrap();
        wheel.finish(); // On focus loss the application discards the end.
        assert!(wheel.finish_if_due(cancelled).is_none());
        wheel.scroll(&hits, pos, -3.0, false, false);
        let end = wheel.deadline().unwrap();
        let up = Key::Named(NamedKey::ArrowUp);
        assert_eq!(panel_key(&up, &wheel), None);
        assert_eq!(wheel.finish_if_due(end), Some(Action::GestureEnd(hits[0].id.clone())));
        assert_eq!(panel_key(&up, &wheel), Some(NamedKey::ArrowUp));
        hits.push(Hit { rect: hits[0].rect, id, kind: HitKind::Tap });
        assert!(wheel.scroll(&hits, pos, 1.0, false, false).is_none());
        assert!(wheel.scroll(&hits, pos, 1.0, false, true).is_none());
    }

    #[test]
    fn wheel_steps_drag_controls() {
        let id = ControlId {
            strip: "in0".into(),
            control: Control::Fader,
        };
        let hits = vec![
            Hit {
                rect: Rect::new(0.0, 0.0, 50.0, 300.0),
                id: id.clone(),
                kind: HitKind::Drag {
                    value: 0.5,
                    span: 200.0,
                    reset: None,
                },
            },
            Hit {
                rect: Rect::new(0.0, 0.0, 50.0, 20.0),
                id: ControlId {
                    strip: "in0".into(),
                    control: Control::Mute,
                },
                kind: HitKind::Toggle,
            },
        ];
        let set = |a: Vec<Action>| match &a[..] {
            [
                Action::GestureBegin(_),
                Action::Set(i, v),
                Action::GestureEnd(_),
            ] if *i == id => *v,
            other => panic!("{other:?}"),
        };
        assert!(wheel_actions(&hits, 10.0, 100.0, 1.0, false, false).is_none());
        assert!((set(wheel_actions(&hits, 10.0, 100.0, 2.0, false, true).unwrap()) - 0.52).abs() < 1e-9);
        assert!((set(wheel_actions(&hits, 10.0, 100.0, -1.0, true, true).unwrap()) - 0.499).abs() < 1e-9);
        assert!(
            wheel_actions(&hits, 10.0, 10.0, 1.0, false, true).is_none(),
            "toggle on top"
        );
        assert!(wheel_actions(&hits, 100.0, 10.0, 1.0, false, true).is_none());
    }

    #[test]
    fn close_shortcuts() {
        let ctrl = ModifiersState::CONTROL;
        let alt = ModifiersState::ALT;
        let w = PhysicalKey::Code(KeyCode::KeyW);
        let ch = |s: &str| Key::Character(s.into());
        assert!(close_window(&ch("w"), w, ctrl));
        assert!(close_window(&ch("W"), w, ModifiersState::SUPER));
        assert!(close_window(&ch("ц"), w, ctrl));
        assert!(!close_window(&ch("z"), w, ctrl));
        assert!(close_window(&Key::Named(NamedKey::F4), PhysicalKey::Code(KeyCode::F4), alt));
        for mods in [ModifiersState::empty(), ctrl | ModifiersState::SHIFT, ctrl | alt] {
            assert!(!close_window(&ch("w"), w, mods));
            assert_eq!(shortcut(&ch("q"), PhysicalKey::Code(KeyCode::KeyQ), mods), None);
        }
    }

    #[test]
    fn shortcuts() {
        let ctrl = ModifiersState::CONTROL;
        let none = ModifiersState::empty();
        let ch = |s: &str| Key::Character(s.into());
        let unid = PhysicalKey::Code(KeyCode::KeyA);
        assert_eq!(shortcut(&ch("q"), unid, ctrl), Some(Command::Quit));
        assert_eq!(shortcut(&ch("q"), unid, none), None);
        assert_eq!(
            shortcut(&ch("+"), unid, ctrl | ModifiersState::SHIFT),
            Some(Command::ZoomIn)
        );
        assert_eq!(shortcut(&ch("-"), unid, ctrl), Some(Command::ZoomOut));
        assert_eq!(shortcut(&ch("0"), unid, ctrl), Some(Command::ZoomReset));
        assert_eq!(
            shortcut(&ch("й"), PhysicalKey::Code(KeyCode::KeyQ), ctrl),
            Some(Command::Quit)
        );
        assert_eq!(
            shortcut(&ch("a"), PhysicalKey::Code(KeyCode::KeyQ), ctrl),
            None,
            "AZERTY: logical key wins"
        );
        assert_eq!(
            shortcut(&Key::Named(NamedKey::Tab), unid, none),
            Some(Command::ToggleCompact)
        );
        assert_eq!(
            shortcut(&Key::Named(NamedKey::F1), unid, none),
            Some(Command::ToggleStats)
        );
        assert_eq!(
            shortcut(&Key::Named(NamedKey::F11), unid, none),
            Some(Command::ToggleFullscreen)
        );
        assert_eq!(
            shortcut(&Key::Named(NamedKey::Escape), unid, none),
            Some(Command::Escape)
        );
    }
}
