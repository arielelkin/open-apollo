//! A single owner-backed insert per physical strip. Only the local menu
//! anchor persists across volume updates. Its actions use the current ID.
use super::*;
pub mod editor;
use engine_model::{InputFx, InputFxState};
use rack::{Control, ControlId, Hit};

fn action(revision: &str, name: &str) -> ControlId {
    ControlId { strip: revision.into(), control: Control::Desktop(name.into()) }
}

pub(super) fn index(id: &ControlId) -> Option<usize> {
    let Control::Desktop(name) = &id.control else { return None };
    name.strip_prefix("input-menu ")?.parse().ok()
}

pub fn dismiss(hit: &Hit) -> bool {
    matches!(&hit.id.control, Control::Desktop(name) if &**name == "input-dismiss")
}

pub(super) fn slot(ui: &mut Ui, r: Rect, anchor: &str, input: usize, fx: &InputFx) {
    let active = fx.choices.iter().find(|&&(key, _)| Some(key) == fx.active)
        .filter(|_| !fx.unknown && fx.state != InputFxState::Pending).map(|&(_, name)| name);
    let (title, tint) = match (fx.unknown, fx.state, active) {
        (true, _, _) => ("Insert state unknown", AMBER),
        (_, InputFxState::Pending, _) => ("Changing insert…", AMBER),
        (_, InputFxState::Declined, Some(_)) => ("Removal declined", AMBER),
        (_, InputFxState::Declined, None) => (fx.reason.unwrap_or("Change declined"), AMBER),
        (_, _, Some(name)) => (name, GREEN),
        _ => ("Audio FX", if fx.reason.is_some() { DIM } else { TEXT }),
    };
    ui.fill(r, if active.is_some() { GREEN } else { LINE });
    ui.fill(r.inset(1.0, 1.0, 1.0, 1.0), BASE);
    // Keep an explicit print/monitor suffix visible even if a long plug-in
    // name needs to be fitted. Never infer the mode from a key or device.
    let text = r.inset(9.0, 0.0, 22.0, 0.0);
    if let Some((name, mode @ ("REC" | "MON"))) = active.and_then(|s| s.rsplit_once(" · ")) {
        let caption = if fx.state == InputFxState::Declined { title } else { name };
        label(ui, text.inset(0.0, 0.0, 36.0, 0.0), caption, 13.0, tint, Align::Left);
        label(ui, text.inset(text.w - 32.0, 0.0, 0.0, 0.0), mode, 11.0,
              if mode == "REC" { RED } else { GREEN }, Align::Right);
    } else {
        label(ui, text, title, 13.0, tint, Align::Left);
    }
    label(ui, r.inset(r.w - 24.0, 0.0, 4.0, 0.0), "▾", 15.0, DIM, Align::Center);
    ui.hit(r, action(anchor, &format!("input-menu {input}")), HitKind::Tap);
}

pub fn popover(ui: &mut Ui, mixer: &EngineMixer, anchor: &ControlId, area: Rect) {
    let Some(input) = index(anchor) else { return };
    let Some(slot) = ui.hit_rect(anchor) else { return };
    let Some(session) = mixer.desktop() else { return };
    let Some(fx) = session.input_fx(input) else { return };
    menu(ui, slot, area, (&session.id(), &anchor.strip), input, &fx);
}

fn menu(ui: &mut Ui, slot: Rect, area: Rect, (revision, anchor): (&str, &str), input: usize, fx: &InputFx) {
    let reason = fx.reason.or(fx.active.filter(|_| fx.editor.is_none()).map(|_| "Remove current insert first"));
    // Keep each choice under the pointer if a panel edit changes its availability.
    let count = fx.choices.len() + 2 + usize::from(fx.editor.is_some());
    let step = ((area.h - 16.0) / count as f32).clamp(18.0, 29.0);
    let w = 350.0_f32.min(area.w - 8.0).max(0.0);
    let h = count as f32 * step + 8.0;
    let x = slot.x.min(area.max_x() - w - 4.0).max(area.x + 4.0);
    let y = (slot.y - h - 4.0).max(area.y + 4.0).min(area.max_y() - h - 4.0);
    let body = Rect::new(x, y, w, h);
    // Take all hits, including wheel targets. A click anywhere else can
    // only dismiss the menu, even if a preamp switch is underneath.
    ui.hits.clear();
    ui.hit(area, action(revision, "input-dismiss"), HitKind::Tap);
    ui.fill(body.inset(-2.0, -1.0, -2.0, -3.0), BASE);
    ui.fill(body, DIM);
    ui.fill(body.inset(1.0, 1.0, 1.0, 1.0), CARD);
    let row = |i: usize| Rect::new(x + 4.0, y + 4.0 + i as f32 * step, w - 8.0, step);
    let header = row(0);
    let caption = format!("Input {} · Audio FX", input + 1);
    label(ui, header.inset(8.0, 0.0, 8.0, 0.0), reason.unwrap_or(&caption), 13.0,
          if reason.is_some() { AMBER } else { DIM }, Align::Left);
    ui.fill(Rect { y: header.max_y() - 1.0, h: 1.0, ..header }, LINE);
    if let Some(editor) = fx.editor {
        let r = row(1);
        label(ui, r.inset(27.0, 0.0, 8.0, 0.0), &format!("Edit {}", editor.effect.title()), 14.0, AMBER, Align::Left);
        ui.hit(r, action(anchor, &format!("input-edit {input} {}", editor.generation)), HitKind::Tap);
    }
    let choices = std::iter::once(("off", "No Plug-in")).chain(fx.choices.iter().copied());
    for (i, (key, title)) in choices.enumerate() {
        let r = row(i + 1 + usize::from(fx.editor.is_some()));
        let selected = !fx.unknown && fx.state != InputFxState::Pending && fx.active.unwrap_or("off") == key;
        let tint = if selected { GREEN } else if fx.allows(key) { TEXT } else { DIM };
        if selected {
            label(ui, Rect { w: 26.0, ..r }, "✓", 14.0, GREEN, Align::Center);
        }
        let text = r.inset(27.0, 0.0, 8.0, 0.0);
        if let Some((name, mode @ ("REC" | "MON"))) = title.rsplit_once(" · ") {
            let (detail, color) = if mode == "REC" {
                ("UAD REC · Print FX", RED)
            } else {
                ("UAD MON · Record dry", GREEN)
            };
            let split = (text.w * 0.47).max(0.0);
            label(ui, Rect { w: split, ..text }, name, 13.0, tint, Align::Left);
            label(ui, text.inset(split, 0.0, 0.0, 0.0), detail, 11.0,
                  if fx.allows(key) || selected { color } else { DIM }, Align::Right);
        } else {
            label(ui, text, title, 14.0, tint, Align::Left);
        }
        if fx.allows(key) {
            ui.hit(r, action(revision, &format!("input-fx {input} {key}")), HitKind::Tap);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rack::{Action, Draw, Effect, Interaction, PreviewMixer};
    use winit::keyboard::{KeyCode, NamedKey, PhysicalKey};

    const SLOT: Rect = Rect::new(262.0, 387.0, 178.0, 27.0);
    const AREA: Rect = Rect::new(0.0, 0.0, 960.0, 508.0);
    const REV: &str = "desktop-12";

    fn insert() -> InputFx<'static> {
        InputFx {
            choices: vec![("1176-rec", "1176LN Legacy · REC"), ("1176-mon", "1176LN Legacy · MON")],
            editor: None, active: None, reason: None, unknown: false, state: InputFxState::Idle,
        }
    }

    #[test]
    fn strip_menu_routes_only_the_selected_physical_input_and_consumes_outside_clicks() {
        let assets = assets();
        let mut ui = Ui::new(&assets);
        let mut view = ViewState::default();
        let model = PreviewMixer::default();
        let mut mouse = Interaction::default();
        let fx = insert();
        slot(&mut ui, SLOT, REV, 1, &fx);
        let mut keyboard = Keyboard::default();
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        let open = keyboard.key(&ui.hits, NamedKey::Enter, false);
        assert_eq!(open, mouse.pointer_down(&ui.hits, 280.0, 390.0, false));
        assert!(view.route(open[0].clone(), &model).is_empty());
        assert_eq!(view.input_menu, Some(action(REV, "input-menu 1")));
        ui.hit(AREA, action(REV, "stop"), HitKind::Tap);
        menu(&mut ui, SLOT, AREA, (REV, REV), 1, &fx);
        assert_eq!(ui.hits.len(), 3);
        let outside = mouse.pointer_down(&ui.hits, 300.0, 456.0, false);
        assert!(view.route(outside[0].clone(), &model).is_empty());
        assert!(view.input_menu.is_none());
        view.route(open[0].clone(), &model);
        let mut key = |k| keyboard.press(&ui.hits, k, PhysicalKey::Code(KeyCode::Enter), false, false, true);
        assert!(key(NamedKey::ArrowDown).is_empty());
        let choose = key(NamedKey::Enter);
        let (x, y) = ui.hits[1].rect.center();
        assert_eq!(choose, mouse.pointer_down(&ui.hits, x, y, false));
        let target = action(REV, "input-fx 1 1176-rec");
        assert_eq!(view.route(choose[0].clone(), &model), vec![Effect::Model(Action::Tap(target))]);
        assert!(view.input_menu.is_none());
    }

    #[test]
    fn hover_on_remove_never_selects_rec_after_reopening_and_escape_retains_focus() {
        let assets = assets();
        let mut view = ViewState::default();
        let model = PreviewMixer::default();
        let mut keyboard = Keyboard::default();
        let mut fx = insert();
        fx.active = Some("1176-rec");
        let mut ui = Ui::new(&assets);
        slot(&mut ui, SLOT, REV, 1, &fx);
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        let open = keyboard.key(&ui.hits, NamedKey::Enter, false);
        view.route(open[0].clone(), &model);
        menu(&mut ui, SLOT, AREA, (REV, REV), 1, &fx);
        let (x, y) = ui.hits[1].rect.center();
        assert!(keyboard.hover(&ui.hits, x, y));
        let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
        assert_eq!(click, [Action::Tap(action(REV, "input-fx 1 off"))]);
        view.route(click[0].clone(), &model);
        fx.active = None;
        let mut next = Ui::new(&assets);
        slot(&mut next, SLOT, "new", 1, &fx);
        keyboard.sync_menu(&mut view, &next.hits);
        let reopen = keyboard.key(&next.hits, NamedKey::Enter, false);
        assert_eq!(reopen, [Action::Tap(action("new", "input-menu 1"))]);
        view.route(reopen[0].clone(), &model);
        let mut popup = Ui::new(&assets);
        menu(&mut popup, SLOT, AREA, ("desktop-13", REV), 1, &fx);
        for key in [NamedKey::Enter, NamedKey::Space] {
            assert_eq!(keyboard.key(&popup.hits, key, false), [Action::Tap(action("desktop-13", "input-dismiss"))]);
        }
        keyboard.key(&popup.hits, NamedKey::ArrowDown, false);
        assert!(keyboard.escape(&mut view));
        assert!(view.input_menu.is_none());
        assert_eq!(keyboard.key(&next.hits, NamedKey::Enter, false), reopen);
        assert_eq!(keyboard.key(&popup.hits, NamedKey::Enter, false), [Action::Tap(action("desktop-13", "input-dismiss"))]);
    }

    #[test]
    fn pending_hides_previous_state_and_declined_removal_keeps_confirmed_mode() {
        let assets = assets();
        for (state, active, expected, mode) in [
            (InputFxState::Pending, None, "Changing insert…", None),
            (InputFxState::Pending, Some("1176-rec"), "Changing insert…", None),
            (InputFxState::Declined, None, "Change declined", None),
            (InputFxState::Declined, Some("1176-rec"), "Removal declined", Some("REC")),
            (InputFxState::Declined, Some("1176-mon"), "Removal declined", Some("MON")),
        ] {
            let fx = InputFx { active, state, ..insert() };
            let mut ui = Ui::new(&assets);
            slot(&mut ui, SLOT, REV, 1, &fx);
            menu(&mut ui, SLOT, AREA, (REV, REV), 1, &fx);
            let labels: Vec<_> = ui.list.items.iter().filter_map(|draw| match draw {
                Draw::Text { text, .. } => Some(text.as_str()),
                _ => None,
            }).collect();
            assert!(labels.contains(&expected));
            assert!(!labels.contains(&"Audio FX"));
            assert_eq!(labels.contains(&"✓"), state == InputFxState::Declined);
            for name in ["REC", "MON"] { assert_eq!(labels.contains(&name), Some(name) == mode); }
            assert_eq!(ui.hits.len(), 1);
        }
    }

    #[test]
    fn no_false_dry_or_wet_claim_on_a_lost_receipt() {
        let assets = assets();
        let mut fx = insert();
        fx.unknown = true;
        fx.reason = Some("Insert state unknown");
        for last in [None, Some("1176-rec")] {
            fx.active = last;
            let mut ui = Ui::new(&assets);
            slot(&mut ui, SLOT, REV, 1, &fx);
            menu(&mut ui, SLOT, AREA, (REV, REV), 1, &fx);
            assert_eq!(ui.hits.len(), 1);
            assert!(dismiss(&ui.hits[0]));
            for draw in &ui.list.items {
                if let Draw::Text { text, .. } = draw {
                    assert!(!matches!(text.as_str(), "✓" | "REC" | "Audio FX"));
                }
            }
        }
    }

    #[test]
    fn confirmed_print_mode_and_locked_choices_fit_the_visible_area() {
        let assets = assets();
        let mut fx = insert();
        fx.active = Some("1176-rec");
        for reason in [None, Some("Recording in progress")] {
            fx.reason = reason;
            let mut ui = Ui::new(&assets);
            slot(&mut ui, SLOT, REV, 1, &fx);
            let area = Rect::new(150.25, 82.5, 308.5, 345.25);
            menu(&mut ui, SLOT, area, (REV, REV), 1, &fx);
            assert!(dismiss(&ui.hits[0]));
            assert_eq!(ui.hits.len(), if reason.is_some() { 1 } else { 2 });
            if reason.is_none() { assert_eq!(ui.hits[1].id, action(REV, "input-fx 1 off")); }
            let mut labels = vec![];
            for draw in &ui.list.items {
                if let Draw::Text { text, rect, .. } = draw {
                    labels.push(text.as_str());
                    assert!(rect.x >= area.x && rect.max_x() <= area.max_x());
                    assert!(rect.y >= area.y && rect.max_y() <= area.max_y());
                }
            }
            for title in ["1176LN Legacy", "REC", "✓", "No Plug-in", "UAD REC · Print FX",
                          "UAD MON · Record dry", reason.unwrap_or("Remove current insert first")] {
                assert!(labels.contains(&title));
            }
        }
    }
}
