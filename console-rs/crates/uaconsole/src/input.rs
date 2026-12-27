//! Pointer and keyboard helpers that do not need a window: double-click detection, wheel
//! steps on drag controls, and the keyboard shortcut map.

use std::time::{Duration, Instant};

use rack::{Action, ControlId, Hit, HitKind};
use winit::keyboard::{Key, KeyCode, ModifiersState, NamedKey, PhysicalKey};

pub const DOUBLE_CLICK: Duration = Duration::from_millis(400);
/// Value change per wheel line on a knob/fader (Option/Alt + wheel), and with Shift too.
pub const WHEEL_STEP: f64 = 0.01;
pub const WHEEL_STEP_FINE: f64 = 0.001;
/// Touchpad pixels per wheel line.
pub const PIXELS_PER_LINE: f64 = 24.0;

/// Second press within [`DOUBLE_CLICK`] at (nearly) the same spot.
#[derive(Default)]
pub struct ClickTracker {
    last: Option<(Instant, (f64, f64))>,
}

impl ClickTracker {
    /// Records a press at `pos` (pixels); returns whether it completes a double click.
    /// `slop` is the allowed movement in pixels.
    pub fn press(&mut self, now: Instant, pos: (f64, f64), slop: f64) -> bool {
        let double = self.last.is_some_and(|(t, p)| {
            now.duration_since(t) < DOUBLE_CLICK && (p.0 - pos.0).hypot(p.1 - pos.1) <= slop
        });
        // A double click consumes both presses: a third press starts over.
        self.last = if double { None } else { Some((now, pos)) };
        double
    }
}

/// Group a short burst of wheel events into one encoder gesture. Many
/// touchpads deliver fractions of a line. Keep those within the same
/// control and owner token, never across a change of physical selection.
#[derive(Default)]
pub struct Wheel {
    turn: Option<Turn>,
}

struct Turn {
    id: ControlId,
    position: f64,
    residual: f64,
    end: Instant,
}

impl Wheel {
    pub fn deadline(&self) -> Option<Instant> {
        self.turn.as_ref().map(|t| t.end)
    }

    pub fn finish(&mut self) -> Option<Action> {
        self.turn.take().map(|t| Action::GestureEnd(t.id))
    }

    pub fn finish_if_due(&mut self, now: Instant) -> Option<Action> {
        if self.deadline()? > now { return None; }
        self.finish()
    }

    /// The front-panel encoders accept plain wheel. Preserve the mixer's
    /// existing Alt gesture for faders and other controls over scroll areas.
    pub fn scroll(&mut self, hits: &[Hit], pos: (f32, f32), lines: f64, fine: bool, alt: bool) -> Option<Vec<Action>> {
        if !lines.is_finite() || lines == 0.0 { return None; }
        let hit = hits.iter().rev().find(|h| h.rect.contains(pos.0, pos.1))?;
        let id = &hit.id;
        match &hit.kind {
            HitKind::Encoder { value, steps, .. } if *steps > 0 => {
                let mut actions = Vec::new();
                let end = Instant::now() + Duration::from_millis(120);
                if self.turn.as_ref().is_none_or(|t| t.id != *id) {
                    self.turn = Some(Turn { id: id.clone(), position: *value, residual: 0.0, end });
                    actions.push(Action::GestureBegin(id.clone()));
                }
                let turn = self.turn.as_mut().unwrap();
                turn.end = end;
                let distance = turn.residual + lines;
                turn.residual = distance.fract();
                if distance.abs() >= 1.0 {
                    turn.position = (turn.position + distance.trunc() / f64::from(*steps)).clamp(0.0, 1.0);
                    actions.push(Action::Set(id.clone(), turn.position));
                }
                Some(actions)
            }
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
        Key::Named(k @ (Tab | Enter | Space | ArrowUp | ArrowDown | ArrowLeft | ArrowRight))
            if wheel.deadline().is_none() => Some(*k),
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
    fn encoder_wheel_uses_one_hardware_tick_per_notch() {
        let id = ControlId { strip: "mon".into(), control: Control::MonitorLevel };
        for steps in [55, 192] {
            let hits = [Hit {
                rect: Rect::new(0.0, 0.0, 10.0, 10.0),
                id: id.clone(),
                kind: HitKind::Encoder { value: 0.5, steps, span: 300.0 },
            }];
            for fine in [true, false] {
                for lines in [-1.0, 1.0] {
                    let actions = wheel_actions(&hits, 1.0, 1.0, lines, fine, true).unwrap();
                    assert_eq!(actions, vec![
                        Action::GestureBegin(id.clone()),
                        Action::Set(id.clone(), 0.5 + lines / f64::from(steps)),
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
    fn plain_wheel_accumulates_only_on_the_visible_encoder_and_commits_once() {
        let id = ControlId { strip: "panel-first-hp".into(), control: Control::MonitorLevel };
        let mut hits = vec![Hit {
            rect: Rect::new(0.0, 0.0, 10.0, 10.0), id: id.clone(),
            kind: HitKind::Encoder { value: 0.5, steps: 192, span: 300.0 },
        }];
        let mut wheel = Wheel::default();
        let pos = (5.0, 5.0);
        assert_eq!(wheel.scroll(&hits, pos, 0.25, false, false).unwrap(), [Action::GestureBegin(id.clone())]);
        assert!(wheel.scroll(&hits, pos, 0.5, false, false).unwrap().is_empty());
        assert_eq!(wheel.scroll(&hits, pos, 2.25, false, false).unwrap(), [Action::Set(id.clone(), 0.5 + 3.0/192.0)]);
        assert_eq!(wheel.scroll(&hits, pos, -1.0, false, false).unwrap(), [Action::Set(id.clone(), 0.5 + 2.0/192.0)]);
        let end = wheel.deadline().unwrap();
        // Wayland can finish a touchpad gesture with a zero-delta event.
        assert!(wheel.scroll(&hits, pos, 0.0, false, false).is_none());
        assert!(wheel.finish_if_due(end - Duration::from_millis(1)).is_none());
        assert_eq!(wheel.finish_if_due(end), Some(Action::GestureEnd(id.clone())));
        assert!(wheel.finish_if_due(end).is_none() && wheel.deadline().is_none());
        wheel.scroll(&hits, pos, 0.75, false, false);
        hits[0].id.strip = "panel-second-hp".into();
        assert_eq!(wheel.scroll(&hits, pos, 0.5, false, false).unwrap(),
                   [Action::GestureBegin(hits[0].id.clone())]);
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
