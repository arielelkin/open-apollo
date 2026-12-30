//! The desktop owner publishes the live DSP route. Only the picker query
//! and the position of a gesture in flight belong to this window.
use super::*;
pub mod editor;
use engine_model::{InputFx, InputFxState};
use rack::{Control, ControlId, Hit};

fn action(revision: &str, name: &str) -> ControlId {
    ControlId { strip: revision.into(), control: Control::Desktop(name.into()) }
}

pub(crate) fn index(id: &ControlId) -> Option<usize> {
    let Control::Desktop(name) = &id.control else { return None };
    name.strip_prefix("input-menu ")?.parse().ok()
}

pub fn dismiss(hit: &Hit) -> bool {
    matches!(&hit.id.control, Control::Desktop(name) if &**name == "input-dismiss")
}

// Presses carry the current desktop ID. Only the picker and editor use
// a stable anchor so unrelated meter updates don't close an open panel.
pub(super) fn slot(ui: &mut Ui, r: Rect, revision: &str, anchor: &str, input: usize, fx: &InputFx) {
    let pick = action(anchor, &format!("input-menu {input}"));
    let button = |ui: &mut Ui, rect, key: &str| {
        if fx.allows(key) {
            ui.hit(rect, action(revision, &format!("input-fx {input} {key}")), HitKind::Tap);
        }
    };
    let confirmed = !fx.unknown && fx.state != InputFxState::Pending;
    let active = fx.titles().find(|&(key, _)| Some(key) == fx.active);
    let live = confirmed && active.is_some() && !fx.bypassed;
    let tint = if live { GREEN } else { DIM };
    let top = Rect { y: r.y - 29., h: 23., ..r };
    let caption = if fx.bypassed && confirmed { "Bypassed" } else { "Audio FX" };
    label(ui, Rect { w: 70., ..top }, caption, 12., if fx.bypassed { AMBER } else { DIM }, Align::Left);
    ui.fill(r, if live { GREEN } else { LINE });
    ui.fill(r.inset(1., 1., 1., 1.), BASE);
    let arrow = r.inset(r.w - 24., 0., 0., 0.);
    if !confirmed || fx.state == InputFxState::Declined {
        let title = if fx.unknown { "Insert state unknown" }
            else if fx.state == InputFxState::Pending { "Changing insert…" }
            else { fx.reason.unwrap_or("Change declined") };
        label(ui, r.inset(6., 0., 6., 0.), title, 13., AMBER, Align::Center);
    } else if let Some((_, name)) = active {
        let power = Rect { w: 24., ..r };
        let face = r.inset(24., 0., 47., 0.);
        let replace = Rect { x: arrow.x - 23., w: 23., ..r };
        let bypass = if fx.bypassed { "resume" } else { "bypass" };
        // A broken power ring, including on fonts without a power glyph.
        let icon = if fx.allows(bypass) { tint } else { LINE };
        let (cx, cy) = power.center();
        label(ui, power, "○", 17., icon, Align::Center);
        ui.fill(Rect::new(cx - 2.5, cy - 8., 5., 8.), BASE);
        ui.fill(Rect::new(cx - 1., cy - 7., 2., 7.), icon);
        button(ui, power, bypass);
        label(ui, face, name, 12.5, tint, Align::Left);
        if let Some(edit) = fx.editor {
            ui.hit(face, action(anchor, &format!("input-edit {input} {}", edit.generation)), HitKind::Tap);
        } else {
            ui.hit(face, pick.clone(), HitKind::Tap);
        }
        label(ui, replace, "▾", 16., TEXT, Align::Center);
        ui.hit(replace, pick, HitKind::Tap);
        ui.fill(Rect { w: 1., ..arrow.inset(0., 5., 0., 5.) }, LINE);
        label(ui, arrow, "×", 17., if fx.allows("off") { TEXT } else { LINE }, Align::Center);
        button(ui, arrow, "off");
    } else {
        label(ui, r.inset(8., 0., 26., 0.), "+  Add plug-in", 13., if fx.reason.is_some() { DIM } else { TEXT }, Align::Left);
        label(ui, arrow, "▾", 16., DIM, Align::Center);
        ui.hit(r, pick, HitKind::Tap);
    }
    if !confirmed { return; }
    let Some(mode) = fx.mode else {
        // Older readbacks can have an explicit route in the title only.
        if let Some((_, label_mode @ ("REC" | "MON"))) = active.and_then(|(_, s)| s.rsplit_once(" · ")) {
            label(ui, top, label_mode, 12., if label_mode == "REC" { RED } else { GREEN }, Align::Right);
        }
        return;
    };
    for (i, (name, value, key)) in [("MON", "mon", "mode-mon"), ("REC", "rec", "mode-rec")].into_iter().enumerate() {
        let cell = Rect { x: top.max_x() - 104. + i as f32 * 53., w: 51., ..top };
        let (fill, color) = if mode != value {
            (BASE, if fx.allows(key) { DIM } else { LINE })
        } else if value == "mon" {
            (GREEN, BASE)
        } else if live {
            (MUTE_FILL, Rgba::WHITE)
        } else {
            // REC is armed for the next load, but an empty or bypassed
            // strip still records dry. Reserve solid red for actual print.
            (LINE, RED)
        };
        ui.fill(cell, fill);
        label(ui, cell, name, 12., color, Align::Center);
        button(ui, cell, key);
    }
}

pub fn popover(ui: &mut Ui, mixer: &EngineMixer, anchor: &ControlId, area: Rect, query: &str) {
    let Some(input) = index(anchor) else { return };
    let Some(slot) = ui.hit_rect(anchor) else { return };
    let Some(session) = mixer.desktop() else { return };
    let Some(fx) = session.input_fx(input) else { return };
    menu(ui, slot, area, &session.id(), input, &fx, query);
}

fn menu(ui: &mut Ui, slot: Rect, area: Rect, revision: &str, input: usize, fx: &InputFx, query: &str) {
    // Keep the search box stationary while the results narrow.
    let count = fx.titles().count().max(1) + 2;
    let step = ((area.h - 20.) / count as f32).clamp(18., 31.);
    let w = 274.0_f32.min(area.w - 8.).max(0.);
    let h = count as f32 * step + 12.;
    let x = slot.x.min(area.max_x() - w - 4.).max(area.x + 4.);
    let y = (slot.y - h - 4.).max(area.y + 4.).min(area.max_y() - h - 4.);
    let body = Rect::new(x, y, w, h);
    ui.hits.clear();
    ui.hit(area, action(revision, "input-dismiss"), HitKind::Tap);
    ui.hit(body, action(revision, "input-search"), HitKind::Tap);
    ui.fill(body.inset(-2., -1., -2., -3.), BASE);
    ui.fill(body, LINE);
    ui.fill(body.inset(1., 1., 1., 1.), CARD);
    let row = |i: usize| Rect::new(x + 6., y + 6. + i as f32 * step, w - 12., step);
    let search = row(0);
    ui.fill(search, BASE);
    ui.fill(Rect { y: search.max_y() - 1., h: 1., ..search }, GREEN);
    let field = search.inset(9., 0., 9., 0.);
    if query.is_empty() {
        label(ui, field, "Search plug-ins…", 14., DIM, Align::Left);
    } else {
        label(ui, field, query, 14., TEXT, Align::Left);
    }
    let query = query.to_lowercase();
    let mut matched = 0;
    for (key, title) in fx.titles() {
        let lower = title.to_lowercase();
        if !query.split_whitespace().all(|term| lower.contains(term)) { continue; }
        matched += 1;
        let r = row(matched);
        let selected = !fx.unknown && fx.state != InputFxState::Pending && fx.active == Some(key);
        let tint = if selected { GREEN } else if fx.allows(key) { TEXT } else { DIM };
        if selected {
            label(ui, Rect { w: 26., ..r }, "✓", 14., GREEN, Align::Center);
        }
        label(ui, r.inset(27., 0., 8., 0.), title, 14., tint, Align::Left);
        if fx.allows(key) {
            ui.hit(r, action(revision, &format!("input-fx {input} {key}")), HitKind::Tap);
        }
    }
    if matched == 0 {
        label(ui, row(1), "No matching plug-ins", 13., DIM, Align::Center);
    }
    let footer = row(count - 1);
    ui.fill(Rect { h: 1., ..footer }, LINE);
    let info = match (fx.bypassed, fx.mode) {
        (true, _) => "Bypassed · Recording dry",
        (_, Some("rec")) => "Print effects into the recording",
        (_, Some("mon")) => "Keep the recording dry",
        _ => "REC prints effects · MON records dry",
    };
    let reason = fx.reason.or(fx.placement_reason);
    label(ui, footer.inset(6., 0., 6., 0.), reason.unwrap_or(info), 12.,
          if reason.is_some() { AMBER } else if !fx.bypassed && fx.mode == Some("rec") { RED } else { DIM }, Align::Left);
}

#[cfg(test)]
mod tests {
    use super::*;
    use rack::{Action, Draw, Effect, Interaction, PreviewMixer};
    use winit::keyboard::NamedKey;

    const SLOT: Rect = Rect::new(262., 387., 178., 27.);
    const AREA: Rect = Rect::new(0., 0., 960., 508.);
    const REV: &str = "desktop-12";
    const ANCHOR: &str = "input-menu-4";

    fn insert() -> InputFx<'static> {
        InputFx {
            choices: vec![
                ("1176-rec", "1176LN Legacy · REC"), ("1176-mon", "1176LN Legacy · MON"),
                ("neve88-rec", "Neve 88RS · REC"), ("neve88-mon", "Neve 88RS · MON"),
                ("neve88legacy-rec", "Neve 88RS Legacy · REC"), ("neve88legacy-mon", "Neve 88RS Legacy · MON"),
            ],
            editor: None, active: None, mode: Some("mon"), bypassed: false,
            reason: None, placement_reason: None, unknown: false, state: InputFxState::Idle,
        }
    }

    fn labels<'a>(ui: &'a Ui) -> Vec<&'a str> {
        ui.list.items.iter().filter_map(|draw| match draw {
            Draw::Text { text, .. } => Some(text.as_str()), _ => None,
        }).collect()
    }

    #[test]
    fn strip_menu_routes_only_the_selected_physical_input_and_consumes_outside_clicks() {
        let assets = assets();
        let mut ui = Ui::new(&assets);
        let mut view = ViewState::default();
        let model = PreviewMixer::default();
        let mut mouse = Interaction::default();
        let fx = insert();
        slot(&mut ui, SLOT, REV, ANCHOR, 1, &fx);
        let mut keyboard = Keyboard::default();
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        let open = keyboard.key(&ui.hits, NamedKey::Enter, false);
        assert_eq!(open, mouse.pointer_down(&ui.hits, 280., 390., false));
        assert!(view.route(open[0].clone(), &model).is_empty());
        assert_eq!(view.input_menu, Some(action(ANCHOR, "input-menu 1")));
        ui.hit(AREA, action(REV, "stop"), HitKind::Tap);
        menu(&mut ui, SLOT, AREA, REV, 1, &fx, "");
        assert_eq!(ui.hits.len(), 5);
        let outside = mouse.pointer_down(&ui.hits, 300., 456., false);
        assert!(view.route(outside[0].clone(), &model).is_empty());
        assert!(view.input_menu.is_none());
        view.route(open[0].clone(), &model);
        let (x, _) = ui.hits[1].rect.center();
        let header = mouse.pointer_down(&ui.hits, x, ui.hits[1].rect.y + 12., false);
        assert!(view.route(header[0].clone(), &model).is_empty());
        assert!(view.input_menu.is_some());
        assert!(keyboard.key(&ui.hits, NamedKey::ArrowDown, false).is_empty());
        let choose = keyboard.key(&ui.hits, NamedKey::Enter, false);
        let (x, y) = ui.hits[2].rect.center();
        assert_eq!(choose, mouse.pointer_down(&ui.hits, x, y, false));
        let target = action(REV, "input-fx 1 1176-mon");
        assert_eq!(view.route(choose[0].clone(), &model), vec![Effect::Model(Action::Tap(target))]);
        assert!(view.input_menu.is_none());
    }

    #[test]
    fn search_filters_live_without_carrying_a_previous_choice_to_another_slot() {
        let assets = assets();
        let mut view = ViewState::default();
        let model = PreviewMixer::default();
        let mut keyboard = Keyboard::default();
        let mut fx = insert();
        fx.mode = Some("rec");
        let open = Action::Tap(action(ANCHOR, "input-menu 1"));
        view.route(open.clone(), &model);
        let build = |text: &str| {
            let mut ui = Ui::new(&assets);
            menu(&mut ui, SLOT, AREA, REV, 1, &fx, text);
            ui
        };
        let full = build("");
        keyboard.sync_menu(&mut view, &full.hits);
        assert_eq!(&labels(&full)[1..4], ["1176LN Legacy", "Neve 88RS", "Neve 88RS Legacy"]);
        assert!(keyboard.filter(&mut view, Some("88rS ")));
        let neve = build(&view.input_filter);
        assert_eq!(neve.hits.len(), 4);
        assert!(keyboard.filter(&mut view, Some("LegX")));
        let none = build(&view.input_filter);
        assert!(labels(&none).contains(&"No matching plug-ins"));
        assert_eq!(none.hits.len(), 2);
        assert!(keyboard.filter(&mut view, None));
        let legacy = build(&view.input_filter);
        assert_eq!(legacy.hits.len(), 3);
        assert_eq!(legacy.hits[1].rect, full.hits[1].rect);
        let choose = keyboard.key(&legacy.hits, NamedKey::Enter, false);
        assert_eq!(choose, [Action::Tap(action(REV, "input-fx 1 neve88legacy-rec"))]);
        view.route(choose[0].clone(), &model);
        assert!(view.input_filter.is_empty());
        assert!(!keyboard.filter(&mut view, Some("x")));
        view.route(open, &model);
        keyboard.sync_menu(&mut view, &full.hits);
        assert_eq!(keyboard.key(&full.hits, NamedKey::Enter, false), [Action::Tap(action(REV, "input-dismiss"))]);
        assert!(keyboard.filter(&mut view, Some("irrelevant")));
        assert!(keyboard.escape(&mut view));
        assert!(view.input_filter.is_empty());
    }

    #[test]
    fn inline_actions_and_bypass_never_imply_a_wet_take_when_the_dsp_is_released() {
        let assets = assets();
        for bypassed in [false, true] {
            let fx = InputFx { active: Some("neve88-rec"), mode: Some("rec"), bypassed, ..insert() };
            let mut ui = Ui::new(&assets);
            slot(&mut ui, SLOT, REV, ANCHOR, 1, &fx);
            for name in [if bypassed { "resume" } else { "bypass" }, "mode-mon", "off"] {
                let id = action(REV, &format!("input-fx 1 {name}"));
                let (x, y) = ui.hit_rect(&id).unwrap().center();
                assert_eq!(Interaction::default().pointer_down(&ui.hits, x, y, false), [Action::Tap(id)]);
            }
            assert_eq!(labels(&ui).contains(&"Bypassed"), bypassed);
            let red = ui.list.items.iter().any(|d| matches!(d, Draw::Fill { color, .. } if *color == MUTE_FILL));
            assert_eq!(red, !bypassed);
            let area = Rect::new(150.25, 82.5, 308.5, 345.25);
            menu(&mut ui, SLOT, area, REV, 1, &fx, "");
            assert!(dismiss(&ui.hits[0]));
            assert!(labels(&ui).contains(&"✓"));
            assert_eq!(labels(&ui).contains(&"Bypassed · Recording dry"), bypassed);
            assert_eq!(labels(&ui).contains(&"Print effects into the recording"), !bypassed);
            assert_eq!(ui.hits[2].id, action(REV, "input-fx 1 1176-rec"));
            assert_eq!(ui.hits[3].id, action(REV, "input-fx 1 neve88legacy-rec"));
            assert_eq!(ui.hits.len(), 4);
            for d in &ui.list.items {
                if let Draw::Text { rect, .. } = d {
                    assert!(rect.x >= area.x && rect.max_x() <= area.max_x());
                    assert!(rect.y >= area.y && rect.max_y() <= area.max_y());
                }
            }
        }
    }

    #[test]
    fn changing_rec_from_the_cli_does_not_transfer_keyboard_focus() {
        let assets = assets();
        let mut ui = Ui::new(&assets);
        slot(&mut ui, SLOT, REV, ANCHOR, 0, &insert());
        let mut keyboard = Keyboard::default();
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        assert_eq!(keyboard.key(&ui.hits, NamedKey::Enter, false), [Action::Tap(action(REV, "input-fx 0 mode-rec"))]);
        let mut next = Ui::new(&assets);
        let fx = InputFx { mode: Some("rec"), ..insert() };
        slot(&mut next, SLOT, "desktop-13", "input-menu-5", 0, &fx);
        assert!(keyboard.key(&next.hits, NamedKey::Enter, false).is_empty());
    }

    #[test]
    fn pending_lost_and_declined_changes_never_offer_writes() {
        let assets = assets();
        for (state, unknown, expected) in [
            (InputFxState::Pending, false, "Changing insert…"),
            (InputFxState::Declined, false, "Change declined"),
            (InputFxState::Idle, true, "Insert state unknown"),
        ] {
            for active in [Some("1176-rec"), None] {
                let fx = InputFx { active, mode: Some("rec"), state, unknown, ..insert() };
                let mut ui = Ui::new(&assets);
                slot(&mut ui, SLOT, REV, ANCHOR, 1, &fx);
                assert!(ui.hits.is_empty());
                assert!(labels(&ui).contains(&expected));
                let confirmed = state == InputFxState::Declined;
                assert_eq!(labels(&ui).contains(&"REC"), confirmed);
                menu(&mut ui, SLOT, AREA, REV, 1, &fx, "");
                assert_eq!(labels(&ui).contains(&"✓"), confirmed && active.is_some());
                assert_eq!(ui.hits.len(), 2);
                assert!(dismiss(&ui.hits[0]));
            }
        }
    }
}
