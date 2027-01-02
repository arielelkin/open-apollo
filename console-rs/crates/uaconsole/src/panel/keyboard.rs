//! Keyboard navigation uses the same live hit regions as the pointer.
use engine_model::{PanelControl, PanelSurface};
use houston::Rect;
use rack::{Action, Control, ControlId, Draw, DrawList, Hit, HitKind};
use winit::keyboard::{NamedKey, PhysicalKey};
use super::{Hint, inserts};

fn rows(hits: &[Hit]) -> &[Hit] {
    // Both overlays start with a backdrop and an inert body. Neither is
    // a keyboard action or a search result.
    hits.get(2..).unwrap_or_default()
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Focus {
    Control(PanelControl),
    Insert(usize, inserts::Picker),
    Editor(usize, u32),
    DirectEdit(usize),
    Mode(usize, bool),
    Power(usize, usize),
    Remove(usize),
}

impl Focus {
    fn pins_grant(self, id: &ControlId) -> bool {
        use PanelControl::{InputMonitoring, InputMute, Link, MicLine, MicPad, Phantom};
        matches!(self, Self::DirectEdit(_) | Self::Control(Link(_) | MicLine(_) | MicPad(_) | Phantom(_)))
            || (PanelControl::is_peer_hit(id) && matches!(self, Self::Control(InputMonitoring(_) | InputMute(_))))
    }
}

fn target(id: &ControlId) -> Option<Focus> {
    if let Some(control) = PanelControl::from_surface_id(id) { return Some(Focus::Control(control)); }
    if let Some((index, kind)) = inserts::picker(id) { return Some(Focus::Insert(index, kind)); }
    if let Some((_, input, _, true)) = inserts::inspect_hit(id) { return Some(Focus::DirectEdit(input)); }
    let rack::Control::Desktop(name) = &id.control else { return None };
    let mut parts = name.split_whitespace();
    let command = parts.next()?;
    let index = parts.next()?.parse().ok()?;
    match (command, parts.next()?) {
        ("input-edit", generation) => Some(Focus::Editor(index, generation.parse().ok()?)),
        ("input-fx", mode @ ("mode-mon" | "mode-rec")) => Some(Focus::Mode(index, mode == "mode-rec")),
        ("input-fx", "bypass" | "resume") => Some(Focus::Power(index, 0)),
        ("input-fx", pos) if matches!(parts.next(), Some("bypass" | "resume")) =>
            Some(Focus::Power(index, pos.parse().ok()?)),
        ("input-fx", "off") => Some(Focus::Remove(index)),
        _ => None,
    }
}

// A replacement can publish the same device paths and input indices.
#[derive(PartialEq)]
struct StockIdentity {
    device: usize,
    generation: Option<u64>,
    tree: u64,
    unit_revision: u64,
}

#[derive(Default)]
pub struct Keyboard {
    focus: Option<Focus>,
    // Pin relay, peer input mix and insert editor actions to the exact grant captured by Tab.
    relay_tab: Option<ControlId>,
    selected_input: Option<usize>,
    stock: Option<StockIdentity>,
    // Informational regions stay outside the action and Tab lists.
    pub(super) disabled: Vec<(Rect, Hint)>,
    pub(super) hint: Option<(std::time::Instant, Hint)>,
    hardware_focus: Option<String>,
    menu_focus: Option<MenuFocus>,
    modal: Option<ControlId>,
    editor_rows: usize,
    tabbed: bool,
    held: Option<HeldArrow>,
}

enum MenuFocus {
    Search,
    Hover(usize, Control),
    Navigation(usize, Control),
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
    pub fn hint_deadline(&self) -> Option<std::time::Instant> {
        self.hint.map(|(at, _)| at + std::time::Duration::from_secs(6))
    }

    pub fn expire_hint(&mut self, now: std::time::Instant) -> bool {
        if self.hint_deadline().is_some_and(|end| now >= end) {
            self.hint = None;
            return true;
        }
        false
    }

    pub fn click_input(&mut self, index: usize, x: f32, y: f32) -> bool {
        self.hint = self.disabled.iter().find(|(rect, _)| rect.contains(x, y))
            .map(|&(_, hint)| (std::time::Instant::now(), hint));
        self.select_input(index) || self.hint.is_some()
    }

    pub fn select_input(&mut self, index: usize) -> bool {
        let gain = Focus::Control(PanelControl::Gain(index));
        let changed = self.focus.replace(gain) != Some(gain);
        self.selected_input.replace(index) != Some(index) || changed
    }

    pub(super) fn sync_stock(&mut self, mixer: &engine_model::EngineMixer, ready: bool) {
        let next = super::stock_device(mixer).filter(|_| ready).map(|device| StockIdentity {
            device,
            generation: mixer.store().connection().map(|c| c.generation()),
            tree: mixer.store().tree_revision(),
            // The same tree may deliver an offline/online pair between frames.
            // Track the unit properties also watched by stock_binding.
            unit_revision: ["DeviceOnline", "DeviceTypeID", "DeviceHwID"].into_iter()
                .map(|field| mixer.store().path_revision(&format!("/devices/{device}/{field}")))
                .max().unwrap_or_default(),
        });
        if self.stock != next {
            self.clear();
            self.selected_input = None;
            self.hardware_focus = None;
            self.disabled.clear();
            self.stock = next;
        }
    }

    pub(super) fn sync_input(&mut self, panel: &PanelSurface, hardware: Option<&str>, local: bool) -> Option<usize> {
        self.selected_input = self.selected_input.filter(|&index| panel.inputs.iter().any(|strip| strip.index == index));
        // Stock and local panels already mark physical focus in green.
        // Keep the user's card selection independent of the front selector.
        if self.stock.is_some() {
            if let Some(Focus::Control(PanelControl::Gain(index))) = self.focus
                && !panel.inputs.iter().any(|strip| strip.index == index)
            {
                self.clear();
            }
            return self.selected_input;
        }
        if local { return self.selected_input; }
        let Some(hardware) = hardware else { return self.selected_input };
        // A missing sample or first readback must not take over a clicked input.
        let previous = self.hardware_focus.as_deref();
        let changed = previous.is_some_and(|path| path != hardware);
        if previous != Some(hardware) {
            self.hardware_focus = Some(hardware.into());
        }
        if (changed || self.selected_input.is_none())
            && let Some(strip) = panel.inputs.iter().find(|strip| strip.base == hardware)
        {
            // A hardware change can move the selection while a keyboard target is active.
            if !self.tabbed && self.held.is_none()
                && self.selected_input.is_some_and(|index| self.focus == Some(Focus::Control(PanelControl::Gain(index))))
            {
                self.select_input(strip.index);
            } else {
                self.selected_input = Some(strip.index);
            }
        }
        self.selected_input
    }

    /// The picker takes text immediately, without a second click. None
    /// is Backspace. Never carry a highlighted row across a changed query.
    pub fn filter(&mut self, view: &mut rack::ViewState, text: Option<&str>) -> bool {
        if view.input_menu.as_ref().and_then(inserts::index).is_none() {
            return false;
        }
        let query = &mut view.input_filter;
        match text {
            Some(s) => query.extend(s.chars().filter(|c| !c.is_control()).take(64usize.saturating_sub(query.chars().count()))),
            None => { query.pop(); }
        }
        self.modal.clone_from(&view.input_menu);
        self.menu_focus = (!query.trim().is_empty()).then_some(MenuFocus::Search);
        true
    }

    fn menu_index(&self, hits: &[Hit]) -> Option<usize> {
        let rows = rows(hits);
        match self.menu_focus.as_ref()? {
            MenuFocus::Search => {
                if &*hits.get(1)?.id.strip == inserts::MULTIPLE_RESULTS { return None; }
                rows.iter().position(|hit| !inserts::explicit_choice(hit))
            }
            MenuFocus::Hover(index, control) | MenuFocus::Navigation(index, control) => {
                // Keep focus on the same toggle parameter as its next value changes.
                rows.get(*index).filter(|hit| match (&hit.id.control, control) {
                    (Control::PluginStep(a, _), Control::PluginStep(b, _)) => a == b,
                    (Control::Desktop(a), Control::Desktop(b)) if a.starts_with("power ") && b.starts_with("power ") => true,
                    (current, focused) => current == focused,
                }).map(|_| *index)
            }
        }
    }

    fn sync_relay(&mut self, hits: &[Hit]) {
        let Some(id) = &self.relay_tab else { return };
        if hits.iter().any(|h| &h.id == id) { return; }
        // The owner temporarily withdraws all switches during a write.
        // Keep the position through that gap, never its activation grant.
        // Losing the panel itself still clears all focus in the app.
        if super::managed_switch(id).is_some() {
            self.relay_tab = None;
        } else {
            self.clear();
        }
    }

    /// A menu row is only meaningful while its original menu is visible.
    /// Preserve the underlying strip's Tab stop on dismissal or expiry.
    pub fn sync_menu(&mut self, view: &mut rack::ViewState, hits: &[Hit]) {
        self.sync_relay(hits);
        if !hits.first().is_some_and(inserts::dismiss) { view.input_menu = None; }
        if view.input_menu.is_none() { view.input_filter.clear(); }
        // If access returns, don't let a focused dismissal turn the knob
        // now in its place. A momentary loss of the separate power action
        // while a parameter write settles must not clear parameter focus.
        let editor_rows = if hits.first().is_some_and(|h| inserts::editor::belongs(&h.id)) {
            rows(hits).iter().filter(|h| matches!(h.id.control, Control::PluginParam(_) | Control::PluginStep(..))).count()
        } else { 0 };
        if view.input_menu.is_none() || self.modal != view.input_menu || self.editor_rows != editor_rows {
            self.menu_focus = None;
            self.editor_rows = editor_rows;
            self.modal.clone_from(&view.input_menu);
        }
    }

    pub fn escape(&mut self, view: &mut rack::ViewState) -> bool {
        self.menu_focus = None;
        view.input_filter.clear();
        view.input_menu.take().is_some() || self.clear()
    }

    pub fn clear(&mut self) -> bool {
        self.relay_tab = None;
        let hinted = self.hint.take().is_some();
        self.held = None;
        self.tabbed = false;
        self.menu_focus = None;
        self.focus.take().is_some() || hinted
    }

    /// Clicks, drags and wheel bursts all start with a fresh encoder ID.
    /// This selects a local arrow-key target, never the physical selector.
    pub fn follow_gesture(&mut self, actions: &[Action]) {
        if let Some(Action::GestureBegin(id)) = actions.first() {
            let next = target(id);
            // A pointer gesture owns its own target, even before a
            // fractional scroll advances the first encoder step.
            self.relay_tab = None;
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

    pub fn hover(&mut self, hits: &[Hit], x: f32, y: f32) -> bool {
        // The opening press can be followed by motion before the next frame.
        if !hits.first().is_some_and(inserts::dismiss) { return false; }
        let rows = rows(hits);
        let next = rows.iter().position(|h| h.rect.contains(x, y));
        if self.menu_index(hits) == next { return false; }
        self.menu_focus = next.map(|i| MenuFocus::Hover(i, rows[i].id.control.clone()));
        true
    }

    pub fn follow_editor_click(&mut self, hits: &[Hit], actions: &[Action], x: f32, y: f32) {
        let [Action::Tap(id)] = actions else { return };
        if !matches!(id.control, Control::PluginStep(..)) || !inserts::editor::belongs(id) { return; }
        // Use the clicked row even when artwork and named controls share an ID.
        if let Some(index) = rows(hits).iter().rposition(|hit| hit.id == *id && hit.rect.contains(x, y)) {
            self.menu_focus = Some(MenuFocus::Hover(index, id.control.clone()));
        }
    }

    pub fn press(
        &mut self, hits: &[Hit], key: NamedKey, physical: PhysicalKey, shift: bool, repeat: bool, desktop: bool,
    ) -> Vec<Action> {
        use NamedKey::*;
        // Starting another gesture here could rebase an upward step on a
        // louder reading while the owner's downward edit is still pending.
        if self.holding() && !repeat { return vec![]; }
        if !desktop || !matches!(key, ArrowUp | ArrowDown) || hits.first().is_some_and(inserts::dismiss) {
            return if repeat { vec![] } else { self.key(hits, key, shift) };
        }
        if repeat {
            self.drop_missing_hold(hits);
        } else {
            let Some(focus) = self.focus else { return vec![] };
            let Some(hit) = hits.iter().find(|h| target(&h.id) == Some(focus)) else { return vec![] };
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

    /// Repeated arrows and wheel notches share a single pending turn.
    pub fn editor_arrow(
        &self,
        hits: &[Hit],
        key: NamedKey,
        shift: bool,
        press: Option<(PhysicalKey, bool)>,
        wheel: &mut crate::input::Wheel,
    ) -> Option<Vec<Action>> {
        use NamedKey::*;
        if !matches!(key, ArrowDown | ArrowLeft | ArrowUp | ArrowRight)
            || !hits.first().is_some_and(|h| inserts::editor::belongs(&h.id)) {
            return None;
        }
        let rows = rows(hits);
        let Some(hit) = self.menu_index(hits).map(|i| &rows[i]) else { return Some(vec![]) };
        // Leave discrete buttons to key(), where auto-repeat is suppressed.
        if !matches!(hit.kind, HitKind::Knob { .. } | HitKind::Horizontal { .. }) {
            return wheel.editing_insert().then(Vec::new);
        }
        wheel.editor_arrow(hit, key, shift, press)
    }

    pub fn key(&mut self, hits: &[Hit], key: NamedKey, shift: bool) -> Vec<Action> {
        use NamedKey::*;
        if let Some(dismiss) = hits.first().filter(|h| inserts::dismiss(h)) {
            let rows = rows(hits);
            let editor = inserts::editor::belongs(&dismiss.id);
            // The headless driver treats each scripted key as one complete gesture.
            let mut wheel = crate::input::Wheel::default();
            if let Some(mut actions) = self.editor_arrow(hits, key, shift, None, &mut wheel) {
                actions.extend(wheel.finish());
                return actions;
            }
            if editor && matches!(key, ArrowDown | ArrowLeft | ArrowUp | ArrowRight) {
                let Some(hit) = self.menu_index(hits).map(|i| &rows[i]) else { return vec![] };
                return inserts::editor::step_button(hit, matches!(key, ArrowUp | ArrowRight));
            }
            if matches!(key, Enter | Space) {
                let hit = match self.menu_index(hits) {
                    Some(i) => &rows[i],
                    None if editor => dismiss,
                    None => return vec![],
                };
                let navigated = matches!(self.menu_focus, Some(MenuFocus::Navigation(..)));
                if !editor && !navigated && (matches!(self.menu_focus, Some(MenuFocus::Hover(..)))
                    || inserts::explicit_choice(hit)) { return vec![]; }
                if !editor || inserts::dismiss(hit) { self.menu_focus = None; }
                if !matches!(hit.kind, HitKind::Tap) { return vec![]; }
                return vec![Action::Tap(hit.id.clone())];
            }
            if !rows.is_empty() && matches!(key, Tab | ArrowDown | ArrowUp) {
                let n = rows.len();
                let reverse = key == ArrowUp || (key == Tab && shift);
                let advance = |i| if reverse { (i + n - 1) % n } else { (i + 1) % n };
                let mut next = advance(self.menu_index(hits).unwrap_or(if reverse { 0 } else { n - 1 }));
                // Full strips have both artwork and larger named controls.
                // Tab through each parameter once, in the named controls' order.
                if editor {
                    while rows[next + 1..].iter().any(|other| {
                        other.id == rows[next].id || matches!((&rows[next].id.control, &other.id.control),
                            (rack::Control::PluginStep(i, _), rack::Control::PluginParam(j)) if i == j)
                    }) {
                        next = advance(next);
                    }
                }
                self.menu_focus = Some(MenuFocus::Navigation(next, rows[next].id.control.clone()));
            }
            return vec![];
        }
        if key == Tab {
            // The two link indicators share one operation and one tab stop.
            let mut order = Vec::new();
            for kind in hits.iter().filter_map(|h| target(&h.id)) {
                if !order.contains(&kind) { order.push(kind); }
            }
            if shift { order.reverse(); }
            self.focus = order.iter().position(|k| Some(*k) == self.focus)
                .and_then(|i| order.get(i + 1)).or(order.first()).copied();
            self.relay_tab = self.focus.and_then(|focus| {
                hits.iter().find(|h| target(&h.id) == Some(focus))
                    .filter(|h| focus.pins_grant(&h.id)).map(|h| h.id.clone())
            });
            self.tabbed = true;
            return vec![];
        }
        self.sync_relay(hits);
        let Some(focus) = self.focus else { return vec![] };
        let Some(hit) = hits.iter().find(|h| target(&h.id) == Some(focus)) else {
            return vec![];
        };
        match (&hit.kind, key) {
            (HitKind::Tap, Enter | Space) => {
                if focus.pins_grant(&hit.id) {
                    // Consume this exact grant once. Keep the visual Tab
                    // position for a switch, never a new editor at this input.
                    if self.relay_tab.take().as_ref() != Some(&hit.id) {
                        if super::managed_switch(&hit.id).is_none() { self.clear(); }
                        return vec![];
                    }
                    if matches!(focus, Focus::DirectEdit(_)) { self.clear(); }
                }
                vec![Action::Tap(hit.id.clone())]
            }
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
        if let Some(dismiss) = hits.first().filter(|h| inserts::dismiss(h)) {
            let rows = rows(hits);
            if let Some(hit) = self.menu_index(hits).map(|i| &rows[i]) {
                let rect = hit.rect;
                list.push(Draw::Fill { rect, color: houston::Rgba { a: 0.14, ..super::GREEN } });
                if !matches!(self.menu_focus, Some(MenuFocus::Hover(..))) || inserts::editor::belongs(&dismiss.id) {
                    list.push(Draw::Fill { rect: Rect { w: 2.0, ..rect }, color: super::GREEN });
                }
            }
            return;
        }
        let Some(focus) = self.focus else { return };
        // Pointer input on a stock encoder also chooses the next arrow
        // target. Mark that target without leaving a control outline.
        if !self.tabbed && self.stock.is_none() { return; }
        for hit in hits.iter().filter(|h| target(&h.id) == Some(focus)) {
            if matches!(hit.kind, HitKind::Encoder { .. }) {
                let r = hit.rect;
                let rect = Rect::new(r.x + r.w * 0.35, r.y + r.h - 3.0, r.w * 0.3, 2.0);
                let color = if self.tabbed { super::AMBER } else { super::DIM };
                list.push(Draw::Fill { rect, color });
                continue;
            }
            if !self.tabbed { continue; }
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
    fn phantom_tab_cannot_reactivate_on_repeat_or_follow_a_new_grant() {
        for key in [Enter, Space] {
            let hits = [hit("panel-old.monitor.1-phantom1", HitKind::Tap)];
            let next = [hit("panel-new.monitor.0-phantom1", HitKind::Tap)];
            let mut kb = Keyboard::default();
            kb.key(&hits, Tab, false);
            assert!(kb.press(&next, key, physical(key), false, false, true).is_empty());
            kb.key(&hits, Tab, false);
            kb.sync_menu(&mut rack::ViewState::default(), &[]);
            assert!(kb.key(&hits, key, false).is_empty());
            kb.key(&hits, Tab, false);
            assert!(kb.press(&hits, key, physical(key), false, true, true).is_empty());
            assert_eq!(kb.press(&hits, key, physical(key), false, false, true), vec![Action::Tap(hits[0].id.clone())]);
            for repeat in [true, false] {
                assert!(kb.press(&next, key, physical(key), false, repeat, true).is_empty());
            }
        }
    }

    #[test]
    fn managed_relay_refresh_keeps_navigation_but_retires_the_grant() {
        for name in ["micline1", "micpad2", "link"] {
            let frame = |grant: &str| [
                hit("panel-live-level", HitKind::Tap),
                hit(&format!("panel-{grant}-{name}"), HitKind::Tap),
                hit("panel-live-hp", HitKind::Tap),
            ];
            let old = frame("old.monitor.0");
            for next in [frame("new.monitor.0"), frame("old.input2.0"), frame("old.monitor.0.mic")] {
                let mut pending = crate::panel::PendingTargets::default();
                pending.rebuilt(&old, &next);
                let mut kb = Keyboard::default();
                kb.key(&old, Tab, false);
                kb.key(&old, Tab, false);
                kb.sync_menu(&mut rack::ViewState::default(), &next);
                let mut marks = DrawList::default();
                kb.draw(&next, &mut marks);
                assert_eq!(marks.len(), 4, "{name} lost its outline");
                assert!(kb.key(&next, Enter, false).is_empty());
                assert!(kb.key(&old, Space, false).is_empty());
                kb.key(&next, Tab, false);
                assert_eq!(kb.focus, target(&next[2].id));
                kb.key(&next, Tab, true);
                let tap = Action::Tap(next[1].id.clone());
                let actions = kb.key(&next, Enter, false);
                assert_eq!(actions, [tap.clone()]);
                assert!(pending.blocks_action(&actions[0]));
                pending.presented();
                assert!(kb.key(&next, Enter, false).is_empty());
                kb.key(&next, Tab, false);
                kb.key(&next, Tab, true);
                assert!(!pending.blocks_action(&tap));
                assert_eq!(kb.key(&next, Space, false), [tap]);
                assert!(kb.key(&next, Enter, false).is_empty());
            }
        }
    }

    #[test]
    fn busy_managed_strip_remembers_its_tab_stop_only() {
        for name in ["micline2", "micpad1", "link"] {
            for grant in ["old", "new"] {
                let frame = |id: &str| [
                    hit("panel-live-level", HitKind::Tap),
                    hit(&format!("panel-{id}.input1.0-{name}"), HitKind::Tap),
                    hit("panel-live-hp", HitKind::Tap),
                ];
                let old = frame("old");
                let next = frame(grant);
                let mut kb = Keyboard::default();
                kb.key(&old, Tab, false);
                kb.key(&old, Tab, false);
                kb.sync_menu(&mut rack::ViewState::default(), &[]);
                kb.sync_menu(&mut rack::ViewState::default(), &next);
                assert_eq!(kb.focus, target(&next[1].id));
                assert!(kb.key(&next, Space, false).is_empty());
                assert!(kb.key(&next, Enter, false).is_empty());
                kb.key(&next, Tab, false);
                assert_eq!(kb.focus, target(&next[2].id));
            }
        }
    }

    #[test]
    fn peer_monitor_and_mute_follow_distinct_tab_stops_on_the_same_input() {
        let frame = |grant: &str, on: bool| {
            let mut monitor = hit(&format!("surface/4/peer/{grant}/InputMonitoring"), HitKind::Tap);
            monitor.id.control = Control::DirectMonitor(!on);
            let mut mute = hit(&format!("surface/4/peer/{grant}/MonitorMute"), HitKind::Tap);
            mute.id.control = Control::Mute;
            [monitor, mute]
        };
        let first = frame("first", false);
        let next = frame("next", true);
        let mut kb = Keyboard::default();
        kb.key(&first, Tab, false);
        assert_eq!(kb.focus, Some(Focus::Control(PanelControl::InputMonitoring(4))));
        assert_eq!(kb.key(&first, Space, false), [Action::Tap(first[0].id.clone())]);
        assert!(kb.key(&[], Space, false).is_empty());
        kb.key(&next, Tab, false);
        assert_eq!(kb.focus, Some(Focus::Control(PanelControl::InputMute(4))));
        assert_eq!(kb.key(&next, Enter, false), [Action::Tap(next[1].id.clone())]);
        kb.key(&next, Tab, true);
        assert_eq!(kb.key(&next, Enter, false), [Action::Tap(next[0].id.clone())]);
    }

    #[test]
    fn tabbed_relay_or_peer_mix_cannot_follow_a_source_or_owner_change() {
        for key in [Enter, Space] {
            for (control, new_control) in [
                (Control::DirectMonitor(false), Control::DirectMonitor(true)),
                (Control::Mute, Control::Mute),
                (Control::InputSource(1), Control::InputSource(0)),
                (Control::Preamp("pad".into()), Control::Preamp("pad".into())),
                (Control::Preamp("link".into()), Control::Preamp("link".into())),
            ] {
                let mut hits = [hit("surface/0/peer/old", HitKind::Tap)];
                hits[0].id.control = control;
                let mut next = [hit("surface/0/peer/new", HitKind::Tap)];
                next[0].id.control = new_control;
                let mut kb = Keyboard::default();
                kb.key(&hits, Tab, false);
                assert!(kb.key(&next, key, false).is_empty());
                kb.key(&hits, Tab, false);
                kb.sync_menu(&mut rack::ViewState::default(), &[]);
                assert!(kb.key(&hits, key, false).is_empty());
                kb.key(&hits, Tab, false);
                assert_eq!(kb.key(&hits, key, false), [Action::Tap(hits[0].id.clone())]);
                assert!(kb.key(&hits, key, false).is_empty());
            }
        }
    }

    #[test]
    fn retiring_a_previous_phantom_tab_cannot_drop_a_held_gain_gesture() {
        let hits = [hit("panel-old.monitor.1-phantom1", HitKind::Tap),
                    hit("panel-live-gain1", HitKind::Encoder { value: 0.4, steps: 55, span: 300. })];
        let mut kb = Keyboard::default();
        kb.key(&hits, Tab, false);
        assert!(kb.relay_tab.is_some());
        let id = hits[1].id.clone();
        kb.follow_gesture(&[Action::GestureBegin(id.clone())]);
        let start = kb.press(&hits, ArrowUp, physical(ArrowUp), false, false, true);
        assert_eq!(start.first(), Some(&Action::GestureBegin(id.clone())));
        kb.sync_menu(&mut rack::ViewState::default(), &hits[1..]);
        assert_eq!(kb.release(physical(ArrowUp)), Some(Action::GestureEnd(id)));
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

    fn stock_mixer() -> engine_model::EngineMixer {
        use ua_engine::{Snapshot, Store, Tree};
        let mut tree = Tree::new();
        tree.set_value("/devices/7/DeviceTypeID", "Apollo x4".into());
        tree.set_value("/devices/7/DeviceOnline", true.into());
        tree.set_value("/devices/7/DeviceHwID", "original".into());
        tree.set_value("/devices/7/inputs/0/SelectedOnFront", false.into());
        for index in 0..2 {
            let base = format!("/devices/7/inputs/{index}");
            tree.set_value(&format!("{base}/IOType"), "Mic".into());
            tree.set_value(&format!("{base}/Stereo"), false.into());
            tree.set_value(&format!("{base}/preamps/0/Gain"), 24.0.into());
        }
        let mut mixer = engine_model::EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        mixer.select_panel_device(7);
        mixer
    }

    fn stock_gain(index: usize) -> Hit {
        let mut gain = hit(&format!("surface/{index}/live"), HitKind::Encoder { value: 0.5, steps: 56, span: 300.0 });
        gain.id.control = Control::Preamp("preamp_gain".into());
        gain.rect.x += 50.0 * index as f32;
        gain
    }

    #[test]
    fn stock_card_and_arrow_target_stay_visible_across_front_selection() {
        let mixer = stock_mixer();
        let panel = mixer.panel_surface();
        let first = Some(panel.inputs[0].base.as_str());
        let second = Some(panel.inputs[1].base.as_str());
        let mut mon = hit("surface/0/live", HitKind::Encoder { value: 0.5, steps: 192, span: 300.0 });
        mon.rect.x = 101.0;
        let hits = [stock_gain(0), stock_gain(1), mon];
        let marked = |kb: &Keyboard, i: usize| {
            let mut list = DrawList::default();
            kb.draw(&hits, &mut list);
            assert!(matches!(list.items.as_slice(), [Draw::Fill { rect, color }]
                if *color == super::super::DIM && rect.h == 2.0 && hits[i].rect.contains(rect.x, rect.y)));
        };
        let mut kb = Keyboard::default();
        kb.sync_stock(&mixer, true);
        assert_eq!(kb.sync_input(panel, second, false), None);
        assert!(kb.click_input(0, 0.0, 0.0));
        marked(&kb, 0);
        let mut wheel = crate::input::Wheel::default();
        let actions = wheel.scroll(&hits, hits[1].rect.center(), 0.125, false, false).unwrap();
        assert_eq!(actions, [Action::GestureBegin(hits[1].id.clone())]);
        kb.follow_gesture(&actions);
        kb.follow_gesture(wheel.finish().as_slice());
        assert_eq!(kb.sync_input(panel, first, false), Some(0));
        marked(&kb, 1);
        kb.follow_gesture(&[Action::GestureBegin(hits[2].id.clone())]);
        marked(&kb, 2);
        kb.clear();
        assert!(kb.click_input(0, 0.0, 0.0));
        marked(&kb, 0);
        let start = kb.press(&hits, ArrowUp, physical(ArrowUp), false, false, true);
        assert_eq!(start.first(), Some(&Action::GestureBegin(hits[0].id.clone())));
        for hardware in [second, None, Some("/devices/7/outputs/21"), first, second] {
            kb.sync_stock(&mixer, true);
            assert_eq!(kb.sync_input(panel, hardware, false), Some(0));
            let repeat = kb.press(&hits, ArrowUp, physical(ArrowUp), false, true, true);
            assert!(matches!(repeat.as_slice(), [Action::Set(id, _)] if id == &hits[0].id));
        }
        assert_eq!(kb.release(physical(ArrowUp)), Some(Action::GestureEnd(hits[0].id.clone())));
    }

    #[test]
    fn stock_disconnect_or_replacement_retires_selection_and_held_arrow() {
        let mut mixer = stock_mixer();
        let hits = [stock_gain(1)];
        let mut kb = Keyboard::default();
        kb.sync_stock(&mixer, true);
        for disconnect in [true, false] {
            kb.select_input(1);
            assert_eq!(kb.press(&hits, ArrowUp, physical(ArrowUp), false, false, true).len(), 2);
            if disconnect {
                kb.sync_stock(&mixer, false);
            } else {
                let snapshot = mixer.store().snapshot(false);
                mixer.store_mut().load(snapshot);
                mixer.pump();
            }
            kb.sync_stock(&mixer, true);
            assert_eq!(kb.sync_input(mixer.panel_surface(), None, false), None);
            assert!(!kb.holding());
            for repeat in [true, false] {
                assert!(kb.press(&hits, ArrowUp, physical(ArrowUp), false, repeat, true).is_empty());
            }
        }
    }

    #[test]
    fn stock_unit_changes_between_ready_frames_require_explicit_refocus() {
        let mut mixer = stock_mixer();
        let hits = [stock_gain(1)];
        let mut kb = Keyboard::default();
        kb.sync_stock(&mixer, true);
        kb.select_input(1);
        mixer.store_mut().apply([("/devices/7/inputs/0/SelectedOnFront".into(), true.into())]);
        mixer.pump();
        kb.sync_stock(&mixer, true);
        for changes in [
            vec![("/devices/7/DeviceHwID".into(), "replacement".into())],
            vec![("/devices/7/DeviceTypeID".into(), "Apollo x8".into())],
            vec![("/devices/7/DeviceOnline".into(), false.into()), ("/devices/7/DeviceOnline".into(), true.into())],
        ] {
            assert_eq!(kb.press(&hits, ArrowUp, physical(ArrowUp), false, false, true).len(), 2);
            mixer.store_mut().apply(changes);
            mixer.pump();
            assert!(mixer.surface_ready());
            kb.sync_stock(&mixer, true);
            assert_eq!(kb.sync_input(mixer.panel_surface(), mixer.surface_selection(), false), None);
            assert!(kb.press(&hits, ArrowUp, physical(ArrowUp), false, true, true).is_empty());
            assert!(kb.release(physical(ArrowUp)).is_none());
            assert!(kb.press(&hits, ArrowUp, physical(ArrowUp), false, false, true).is_empty());
            assert!(kb.select_input(1));
        }
    }

    #[test]
    fn clearing_stock_focus_for_an_editor_preserves_only_the_card() {
        let mixer = stock_mixer();
        let hits = [stock_gain(1)];
        let mut kb = Keyboard::default();
        kb.sync_stock(&mixer, true);
        assert!(kb.click_input(1, 0.0, 0.0));
        assert!(kb.clear());
        kb.sync_stock(&mixer, true);
        assert_eq!(kb.sync_input(mixer.panel_surface(), None, false), Some(1));
        assert!(kb.press(&hits, ArrowDown, physical(ArrowDown), false, false, true).is_empty());
        assert!(kb.key(&hits, ArrowDown, false).is_empty());
        assert!(kb.click_input(1, 0.0, 0.0));
        assert_eq!(kb.key(&hits, ArrowDown, false).first(), Some(&Action::GestureBegin(hits[0].id.clone())));
    }

    #[test]
    fn clicked_input_survives_polling_and_arrows_use_its_live_gain() {
        use ua_engine::{Property, Snapshot, Store, Tree, Value};
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        let mut report = Property::with_value(Value::Null);
        report.extra.insert("panel_readback".into(), true.into());
        for index in 0..2 {
            tree.set_property(&format!("/devices/0/inputs/{index}/preamps/0/Gain"), report.clone());
        }
        let mixer = engine_model::EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        let panel = mixer.panel_surface();
        let first = Some(panel.inputs[0].base.as_str());
        let second = Some(panel.inputs[1].base.as_str());
        let monitor = Some("/devices/0/outputs/21");
        let mut kb = Keyboard::default();
        assert_eq!(kb.sync_input(panel, first, false), Some(0));
        assert!(kb.select_input(1));
        for hardware in [first, None, first, monitor] {
            assert_eq!(kb.sync_input(panel, hardware, false), Some(1));
        }
        let gain = HitKind::Encoder { value: 0.5, steps: 56, span: 300.0 };
        let hits = [hit("panel-new-gain1", gain.clone()), hit("panel-new-gain2", gain)];
        assert!(kb.press(&hits[..1], ArrowUp, physical(ArrowUp), false, false, true).is_empty());
        assert_eq!(kb.sync_input(panel, first, false), Some(0));
        let actions = kb.press(&hits, ArrowUp, physical(ArrowUp), false, false, true);
        assert_eq!(actions.first(), Some(&Action::GestureBegin(hits[0].id.clone())));
        assert_eq!(kb.sync_input(panel, second, false), Some(1));
        assert_eq!(kb.release(physical(ArrowUp)), Some(Action::GestureEnd(hits[0].id.clone())));
        assert_eq!(kb.key(&hits, ArrowRight, false).first(), Some(&Action::GestureBegin(hits[0].id.clone())));

        let mut kb = Keyboard::default();
        assert!(kb.select_input(1));
        assert_eq!(kb.sync_input(panel, first, false), Some(1));
        let actions = kb.press(&hits, ArrowDown, physical(ArrowDown), false, false, true);
        assert_eq!(actions.first(), Some(&Action::GestureBegin(hits[1].id.clone())));
        let mut peer = Keyboard::default();
        assert_eq!(peer.sync_input(panel, monitor, true), None);
        peer.select_input(1);
        assert_eq!(peer.sync_input(panel, first, true), Some(1));
        let actions = peer.press(&hits, ArrowUp, physical(ArrowUp), false, false, true);
        assert_eq!(actions.first(), Some(&Action::GestureBegin(hits[1].id.clone())));

        assert_eq!(kb.sync_input(&PanelSurface::default(), None, false), None);
        assert_eq!(kb.sync_input(panel, first, false), Some(0));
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
        assert_eq!(keyboard.focus, Some(Focus::Control(PanelControl::Gain(1))));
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
        assert_eq!(keyboard.focus, Some(Focus::Control(PanelControl::Link(0))));
        keyboard.key(&hits, Tab, true);
        assert_eq!(keyboard.focus, Some(Focus::Control(PanelControl::Headphones(1))));
        assert!(keyboard.clear());
        assert!(keyboard.key(&hits, ArrowUp, false).is_empty());
    }
}
