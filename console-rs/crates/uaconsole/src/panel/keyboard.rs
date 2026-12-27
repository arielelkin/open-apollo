//! Keyboard navigation uses the same live hit regions as the pointer.
use engine_model::PanelControl;
use houston::Rect;
use rack::{Action, Draw, DrawList, Hit, HitKind};
use winit::keyboard::NamedKey;

#[derive(Default)]
pub struct Keyboard {
    // Keep only the control kind. Never retain a token or a proposed target.
    focus: Option<PanelControl>,
}

impl Keyboard {
    pub fn clear(&mut self) -> bool {
        self.focus.take().is_some()
    }

    /// Clicks, drags and wheel bursts all start with a fresh encoder ID.
    /// This selects a local arrow-key target, never the physical selector.
    pub fn follow_gesture(&mut self, actions: &[Action]) {
        if let Some(Action::GestureBegin(id)) = actions.first() {
            self.focus = PanelControl::from_id(id);
        }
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
                // Arrow keys always move by one hardware tick.
                crate::input::wheel_actions(std::slice::from_ref(hit), hit.rect.x + 1.0, hit.rect.y + 1.0,
                                            lines, true, false).unwrap_or_default()
            }
            _ => vec![],
        }
    }

    pub fn draw(&self, hits: &[Hit], list: &mut DrawList) {
        let Some(focus) = self.focus else { return };
        for hit in hits.iter().filter(|h| PanelControl::from_id(&h.id) == Some(focus)) {
            let r = hit.rect.inset(-3.0, -3.0, -3.0, -3.0);
            for rect in [
                Rect::new(r.x, r.y, r.w, 2.0),
                Rect::new(r.x, r.y + r.h - 2.0, r.w, 2.0),
                Rect::new(r.x, r.y, 2.0, r.h),
                Rect::new(r.x + r.w - 2.0, r.y, 2.0, r.h),
            ] {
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

    fn hit(name: &str, kind: HitKind) -> Hit {
        Hit {
            id: ControlId { strip: name.into(), control: Control::MonitorLevel },
            rect: Rect::new(1.0, 1.0, 30.0, 30.0), kind,
        }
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
        assert!(keyboard.key(&[other], ArrowUp, false).is_empty());
        let actions = keyboard.key(std::slice::from_ref(&next), ArrowUp, false);
        assert_eq!(actions.first(), Some(&Action::GestureBegin(next.id.clone())));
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
