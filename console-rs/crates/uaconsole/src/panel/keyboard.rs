//! Keyboard navigation uses the same live hit regions as the pointer.
use engine_model::PanelControl;
use houston::Rect;
use rack::{Action, ControlId, Draw, DrawList, Hit, HitKind};
use winit::keyboard::{NamedKey, PhysicalKey};

#[derive(Default)]
pub struct Keyboard {
    // Persistent focus stores only the control kind.
    focus: Option<PanelControl>,
    tabbed: bool,
    held: Option<HeldArrow>,
}

// The engine preserves the original hit and scale throughout an accepted
// turn, including when a LINE gain moves from zero to the writable range.
struct HeldArrow {
    key: NamedKey,
    physical: PhysicalKey,
    id: ControlId,
    tick: u16,
    steps: u16,
}

pub(super) fn outline(rect: Rect) -> [Rect; 4] {
    let r = rect.inset(-3.0, -3.0, -3.0, -3.0);
    [
        Rect::new(r.x, r.y, r.w, 2.0),
        Rect::new(r.x, r.y + r.h - 2.0, r.w, 2.0),
        Rect::new(r.x, r.y, 2.0, r.h),
        Rect::new(r.x + r.w - 2.0, r.y, 2.0, r.h),
    ]
}

impl Keyboard {
    pub fn clear(&mut self) -> bool {
        self.held = None;
        self.tabbed = false;
        self.focus.take().is_some()
    }

    /// Clicks, drags and wheel bursts all start with a fresh encoder ID.
    /// This selects a local arrow-key target, never the physical selector.
    pub fn follow_gesture(&mut self, actions: &[Action]) {
        if let Some(Action::GestureBegin(id)) = actions.first() {
            let next = PanelControl::from_id(id);
            // A keyboard gesture can span multiple key events. Preserve
            // its Tab indicator, but never leave a box after pointer input.
            self.tabbed &= self.focus == next
                && (self.held.is_some() || matches!(actions.last(), Some(Action::GestureEnd(_))));
            self.focus = next;
        }
    }

    pub fn holding(&self) -> bool {
        self.held.is_some()
    }

    pub fn cancel_hold(&mut self) {
        self.held = None;
    }

    // Check every repaint, even when no repeat arrives during an interruption.
    pub fn drop_missing_hold(&mut self, hits: &[Hit]) -> bool {
        self.held.take_if(|h| !hits.iter().any(|hit| {
            hit.id == h.id && matches!(hit.kind, HitKind::Encoder { steps: 1.., .. })
        })).is_some()
    }

    pub fn release(&mut self, physical: PhysicalKey) -> Option<Action> {
        self.held.take_if(|h| h.physical == physical).map(|h| Action::GestureEnd(h.id))
    }

    pub fn press(
        &mut self, hits: &[Hit], key: NamedKey, physical: PhysicalKey, shift: bool, repeat: bool, desktop: bool,
    ) -> Vec<Action> {
        use NamedKey::*;
        // Starting another gesture here could rebase an upward step on a
        // louder reading while the owner's downward edit is still pending.
        if self.holding() && !repeat { return vec![]; }
        if !desktop || !matches!(key, ArrowUp | ArrowDown) {
            return if repeat { vec![] } else { self.key(hits, key, shift) };
        }
        if repeat {
            self.drop_missing_hold(hits);
        } else {
            let Some(focus) = self.focus else { return vec![] };
            let Some(hit) = hits.iter().find(|h| PanelControl::from_id(&h.id) == Some(focus)) else { return vec![] };
            let HitKind::Encoder { value, steps, .. } = hit.kind else { return vec![] };
            if steps == 0 || hit.id.strip.starts_with("panel-~") { return vec![]; }
            self.held = Some(HeldArrow {
                key, physical, id: hit.id.clone(), steps, tick: (value * f64::from(steps)).round() as u16,
            });
        }
        let Some(h) = &mut self.held else { return vec![] };
        if h.key != key || h.physical != physical { return vec![]; }
        let next = if key == ArrowUp { h.tick.saturating_add(1).min(h.steps) } else { h.tick.saturating_sub(1) };
        if next == h.tick {
            if !repeat { self.held = None; }
            return vec![];
        }
        h.tick = next;
        self.tabbed = true;
        let mut actions = Vec::new();
        if !repeat { actions.push(Action::GestureBegin(h.id.clone())); }
        actions.push(Action::Set(h.id.clone(), f64::from(next) / f64::from(h.steps)));
        actions
    }

    pub fn key(&mut self, hits: &[Hit], key: NamedKey, shift: bool) -> Vec<Action> {
        use NamedKey::*;
        if key == Tab {
            // The two link indicators share one operation and one tab stop.
            let mut order = Vec::new();
            for kind in hits.iter().filter_map(|h| PanelControl::from_id(&h.id)) {
                if !order.contains(&kind) { order.push(kind); }
            }
            if shift { order.reverse(); }
            self.focus = order.iter().position(|k| Some(*k) == self.focus)
                .and_then(|i| order.get(i + 1)).or(order.first()).copied();
            self.tabbed = true;
            return vec![];
        }
        let Some(focus) = self.focus else { return vec![] };
        let Some(hit) = hits.iter().find(|h| PanelControl::from_id(&h.id) == Some(focus)) else {
            return vec![];
        };
        match (&hit.kind, key) {
            (HitKind::Tap, Enter | Space) => vec![Action::Tap(hit.id.clone())],
            (HitKind::Encoder { .. }, ArrowUp | ArrowRight | ArrowDown | ArrowLeft) => {
                let lines = if matches!(key, ArrowUp | ArrowRight) { 1.0 } else { -1.0 };
                self.tabbed = true;
                // Arrow keys always move by one hardware tick.
                crate::input::wheel_actions(std::slice::from_ref(hit), hit.rect.x + 1.0, hit.rect.y + 1.0,
                                            lines, true, false).unwrap_or_default()
            }
            _ => vec![],
        }
    }

    pub fn draw(&self, hits: &[Hit], list: &mut DrawList) {
        if !self.tabbed { return; }
        let Some(focus) = self.focus else { return };
        for hit in hits.iter().filter(|h| PanelControl::from_id(&h.id) == Some(focus)) {
            if matches!(hit.kind, HitKind::Encoder { .. }) {
                let r = hit.rect;
                let rect = Rect::new(r.x + r.w * 0.35, r.y + r.h - 3.0, r.w * 0.3, 2.0);
                list.push(Draw::Fill { rect, color: super::AMBER });
                continue;
            }
            for rect in outline(hit.rect) {
                list.push(Draw::Fill { rect, color: super::AMBER });
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rack::{Control, ControlId};
    use NamedKey::*;

    fn physical(key: NamedKey) -> PhysicalKey {
        use winit::keyboard::KeyCode;
        PhysicalKey::Code(match key {
            ArrowUp => KeyCode::ArrowUp,
            ArrowDown => KeyCode::ArrowDown,
            ArrowRight => KeyCode::ArrowRight,
            ArrowLeft => KeyCode::ArrowLeft,
            Tab => KeyCode::Tab,
            Space => KeyCode::Space,
            Enter => KeyCode::Enter,
            _ => unreachable!(),
        })
    }

    fn hit(name: &str, kind: HitKind) -> Hit {
        Hit {
            id: ControlId { strip: name.into(), control: Control::MonitorLevel },
            rect: Rect::new(1.0, 1.0, 30.0, 30.0), kind,
        }
    }

    #[test]
    fn held_arrows_step_one_live_gesture_until_release_or_limit() {
        for (name, steps) in [("gain1", 55), ("gain2", 55), ("level", 192), ("hp", 192)] {
            for (key, start, end) in [(ArrowUp, steps - 2, steps), (ArrowDown, 2, 0)] {
                let position = |tick: u16| f64::from(tick) / f64::from(steps);
                let hits = [hit(&format!("panel-live-{name}"), HitKind::Encoder {
                    value: position(start), steps, span: 300.0,
                })];
                let id = hits[0].id.clone();
                let mut kb = Keyboard::default();
                kb.key(&hits, Tab, false);
                assert!(kb.press(&hits, key, physical(key), false, true, true).is_empty());
                let first = kb.press(&hits, key, physical(key), false, false, true);
                assert_eq!(first, [Action::GestureBegin(id.clone()), Action::Set(id.clone(), position((start + end) / 2))]);
                kb.follow_gesture(&first);
                assert!(kb.tabbed);
                assert!(kb.release(physical(Tab)).is_none());
                for other in [Enter, Space, Tab, ArrowLeft, ArrowRight] {
                    assert!(kb.press(&hits, other, physical(other), false, true, true).is_empty());
                }
                assert_eq!(kb.press(&hits, key, physical(key), true, true, true), [Action::Set(id.clone(), position(end))]);
                assert!(kb.press(&hits, key, physical(key), false, true, true).is_empty());
                assert_eq!(kb.release(physical(key)), Some(Action::GestureEnd(id)));
                assert!(kb.press(&hits, key, physical(key), false, true, true).is_empty());
                assert!(kb.release(physical(key)).is_none());
            }
        }
    }

    #[test]
    fn held_arrow_keeps_line_scale_and_never_resumes_after_interruption() {
        let line = hit("panel-live-gain2", HitKind::Encoder { value: 0.0, steps: 56, span: 300.0 });
        let hits = std::slice::from_ref(&line);
        let mut kb = Keyboard::default();
        kb.key(hits, Tab, false);
        assert!(kb.press(hits, ArrowDown, physical(ArrowDown), false, false, true).is_empty());
        assert!(!kb.holding());
        let next = hit("panel-live-gain2", HitKind::Encoder { value: 0.0, steps: 55, span: 300.0 });
        let replaced = hit("panel-other-gain2", next.kind.clone());
        for interruption in [&[][..], std::slice::from_ref(&replaced)] {
            assert_eq!(kb.press(hits, ArrowUp, physical(ArrowUp), false, false, true),
                [Action::GestureBegin(line.id.clone()), Action::Set(line.id.clone(), 1.0 / 56.0)]);
            assert_eq!(kb.press(std::slice::from_ref(&next), ArrowUp, physical(ArrowUp), false, true, true),
                [Action::Set(line.id.clone(), 2.0 / 56.0)]);
            assert!(kb.press(interruption, ArrowUp, physical(ArrowUp), false, true, true).is_empty());
            assert!(kb.press(hits, ArrowUp, physical(ArrowUp), false, true, true).is_empty());
            assert!(kb.release(physical(ArrowUp)).is_none());
        }
        kb.press(hits, ArrowUp, physical(ArrowUp), false, false, true);
        assert!(kb.drop_missing_hold(&[]));
        assert!(!kb.drop_missing_hold(hits));
        assert!(kb.press(hits, ArrowUp, physical(ArrowUp), false, true, true).is_empty());
        let busy = hit("panel-~wait-gain2", line.kind.clone());
        assert!(kb.press(&[busy], ArrowUp, physical(ArrowUp), false, false, true).is_empty());
        assert!(kb.press(hits, ArrowUp, physical(ArrowUp), false, true, true).is_empty());
        assert_eq!(kb.press(hits, ArrowUp, physical(ArrowUp), false, false, false).len(), 3);
        assert!(kb.press(hits, ArrowUp, physical(ArrowUp), false, true, false).is_empty());
        kb.press(hits, ArrowUp, physical(ArrowUp), false, false, true);
        kb.clear();
        kb.key(hits, Tab, false);
        assert!(kb.press(hits, ArrowUp, physical(ArrowUp), false, true, true).is_empty());
    }

    #[test]
    fn knob_focus_follows_the_gesture_but_never_carries_forward_a_grant() {
        let mut keyboard = Keyboard::default();
        let gain = HitKind::Encoder { value: 0.5, steps: 55, span: 300.0 };
        let first = hit("panel-old-gain2", gain.clone());
        let other = hit("panel-new-gain1", gain.clone());
        let next = hit("panel-new-gain2", gain);
        keyboard.follow_gesture(&[Action::GestureBegin(first.id.clone())]);
        keyboard.follow_gesture(&[Action::Set(first.id.clone(), 0.5)]);
        keyboard.follow_gesture(&[Action::GestureEnd(first.id)]);
        assert_eq!(keyboard.focus, Some(PanelControl::Gain(1)));
        let mut list = DrawList::default();
        keyboard.draw(std::slice::from_ref(&next), &mut list);
        assert_eq!(list.len(), 0);
        assert!(keyboard.key(&[other], ArrowUp, false).is_empty());
        let actions = keyboard.key(std::slice::from_ref(&next), ArrowUp, false);
        assert_eq!(actions.first(), Some(&Action::GestureBegin(next.id.clone())));
        keyboard.follow_gesture(&actions);
        keyboard.draw(std::slice::from_ref(&next), &mut list);
        assert_eq!(list.len(), 1);
        assert!(keyboard.clear());
        assert!(keyboard.key(&[next], ArrowUp, false).is_empty());
    }

    #[test]
    fn tab_skips_non_runtime_hits_and_duplicates_and_only_uses_current_ids() {
        let mut keyboard = Keyboard::default();
        let hp = HitKind::Encoder { value: 0.5, steps: 192, span: 300.0 };
        let hits = [hit("desktop-1", HitKind::Tap), hit("panel-old-link", HitKind::Tap),
                    hit("panel-old-link", HitKind::Tap), hit("panel-old-hp", hp.clone())];
        assert!(keyboard.key(&hits, Enter, false).is_empty());
        assert!(keyboard.key(&hits, Tab, false).is_empty());
        assert_eq!(keyboard.key(&hits, Space, false), vec![Action::Tap(hits[1].id.clone())]);
        let mut list = DrawList::default();
        keyboard.draw(&hits, &mut list);
        assert_eq!(list.len(), 8);
        assert!(keyboard.key(&hits, ArrowUp, false).is_empty());
        keyboard.key(&hits, Tab, false);
        let mut marks = DrawList::default();
        keyboard.draw(&hits, &mut marks);
        assert_eq!(marks.len(), 1, "knob keyboard focus is an underline");
        assert!(keyboard.key(&hits, Enter, false).is_empty());
        assert!(keyboard.key(&hits[..3], ArrowUp, false).is_empty());
        let next = hit("panel-new-hp", hp);
        for (key, step) in [(ArrowUp, 1.0), (ArrowDown, -1.0)] {
            let id = next.id.clone();
            assert_eq!(keyboard.key(std::slice::from_ref(&next), key, false),
                [Action::GestureBegin(id.clone()), Action::Set(id.clone(), 0.5 + step / 192.0),
                 Action::GestureEnd(id)]);
        }
        keyboard.key(&hits, Tab, true);
        assert_eq!(keyboard.focus, Some(PanelControl::Link));
        keyboard.key(&hits, Tab, true);
        assert_eq!(keyboard.focus, Some(PanelControl::Headphones(1)));
        assert!(keyboard.clear());
        assert!(keyboard.key(&hits, ArrowUp, false).is_empty());
    }
}
