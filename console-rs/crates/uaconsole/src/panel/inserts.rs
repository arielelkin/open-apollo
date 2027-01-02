//! The desktop owner publishes the live DSP route. A normal mixer can
//! also publish saved inserts without a host. Show those as settings.
use super::*;
pub mod editor;
use engine_model::{InputFx, InputFxState, SurfaceInsert};
use rack::{Control, ControlId, Hit};

fn fit_label(ui: &mut Ui, rect: Rect, text: &str, size: f32, color: Rgba, align: Align) {
    // Scale longer catalog captions to the available space on small displays.
    let units: f32 = text.chars().map(|c| match c {
        ' ' | 'i' | 'l' | '·' | '.' => 0.36,
        'm' | 'w' | 'M' | 'W' | '%' => 1.,
        c if c.is_uppercase() => 0.8,
        _ => 0.67,
    }).sum();
    // The renderer can also condense glyphs horizontally by up to 30%.
    let size = size.min(rect.h * 0.75).min(rect.w / (0.77 * units).max(1.));
    if size > 0. { label(ui, rect, text, size, color, align); }
}

fn action(revision: &str, name: &str) -> ControlId {
    ControlId { strip: revision.into(), control: Control::Desktop(name.into()) }
}

// The instance check rejects stale handles, saved settings and incomplete
// publications. A power flag alone cannot establish that a load is off.
fn chain_status(first: &SurfaceInsert, slots: &[SurfaceInsert]) -> (String, Rgba) {
    let mut off = Vec::new();
    let mut unknown = Vec::new();
    for fx in slots {
        if fx.name == Some("") && !fx.loading { continue; }
        let number = || fx.slot.index.saturating_add(1).to_string();
        match (fx.instance, fx.power) {
            (Some(_), Some(false)) => off.push(number()),
            (Some(_), Some(true)) => (),
            _ => unknown.push(number()),
        }
    }
    let mut text = policy(first).to_owned();
    if !off.is_empty() { text.push_str(&format!(" · Off {}", off.join(","))); }
    if !unknown.is_empty() {
        if off.is_empty() { text.push_str(" · FX unknown"); }
        else { text.push_str(&format!(" · ? {}", unknown.join(","))); }
    }
    let tint = if first.record_pre_effects == Some(false) { RED }
        else if first.record_pre_effects.is_none() || !unknown.is_empty() || !off.is_empty() { AMBER }
        else { DIM };
    (text, tint)
}

// Keep the menu local. A saved name, power flag or MON/REC selection is
// not evidence for a running processor or a particular recording tap.
pub(super) fn engine_chain(ui: &mut Ui, row: Rect, mixer: &EngineMixer, strip: &InputStrip) {
    let slots = mixer.surface_inserts(strip.index);
    let Some(first) = slots.first() else { return };
    let edit = direct_edit(mixer, strip.index, &slots);
    let menu = row.inset(0., 0., if edit.is_some() { 40. } else { 0. }, 0.);
    let face = menu.inset(6., 0., 6., 0.);
    let (caption, more) = if slots.iter().any(|s| s.loading) {
        ("Loading FX…".into(), 0)
    } else {
        let mut names = slots.iter().filter_map(|s| s.name.filter(|n| !n.is_empty()));
        match (names.next(), names.count()) {
            (None, _) if slots.iter().all(|s| s.name == Some("")) => ("FX  ·  Empty  ▾".into(), 0),
            (None, _) => ("FX  ·  Settings  ▾".into(), 0),
            (Some(first), n) => (format!("FX  ·  {}", first.split_whitespace().collect::<Vec<_>>().join(" ")), n),
        }
    };
    ui.fill(row, BASE);
    let half = Rect { h: face.h / 2., ..face };
    if let Some(message) = input_change(mixer, first) {
        let short = if message.starts_with("Insert result unknown") { "Insert result unknown" }
            else if message.chars().count() > 32 { "Check insert change  ▾" }
            else { message };
        fit_label(ui, half, short, 12., AMBER, Align::Center);
    } else {
        let (status, tint) = chain_status(first, &slots);
        fit_label(ui, half, &status, 12., tint, Align::Center);
    }
    // Let the renderer elide the actual glyphs. A long or wide title
    // must not push the count or policy out of view.
    let title = Rect { y: half.max_y(), ..half };
    if more == 0 {
        label(ui, title, &caption, 12., TEXT, Align::Center);
    } else {
        let w = (title.w / 4.).min(28.);
        label(ui, title.inset(0., 0., w, 0.), &caption, 12., TEXT, Align::Left);
        fit_label(ui, title.inset(title.w - w, 0., 0., 0.), &format!("+{more}"), 12., TEXT, Align::Right);
    }
    ui.hit(menu, chain_anchor(mixer, strip.index, first), HitKind::Tap);
    if let Some(id) = edit {
        let button = row.inset(menu.w, 0., 0., 0.);
        ui.fill(button.inset(1., 2., 2., 2.), CARD);
        label(ui, button, "Edit", 12., GREEN, Align::Center);
        ui.hit(button, id, HitKind::Tap);
    }
}

// A subtree catalogue refresh leaves the physical anchor intact. A new
// connection, tree, unit or linked leader invalidates both menu levels.
fn chain_anchor(mixer: &EngineMixer, input: usize, first: &SurfaceInsert) -> ControlId {
    let store = mixer.store();
    let key = format!("engine-fx {} {:?} {}", first.slot.base,
        store.connection().map(|c| c.generation()), store.tree_revision());
    action(&key, &format!("input-menu {input} chain"))
}

// Store tracks one change per input. The current slot can be unrelated
// and even a reported failure can coexist with a newly committed name.
fn input_change<'a>(mixer: &'a EngineMixer, fx: &SurfaceInsert) -> Option<&'a str> {
    if mixer.store().insert_change_pending(fx.slot) { Some("Changing insert…") }
    else { mixer.store().insert_change_error(fx.slot) }
}

fn policy(fx: &SurfaceInsert) -> &'static str {
    match fx.record_pre_effects {
        Some(true) => "MON selected",
        Some(false) => "REC selected",
        None => "Policy unknown",
    }
}

// Keep the physical card as well as the resolved slot. A right-leg click
// ceases to name its leader's effect after unlink, even if it stays loaded.
fn inspect_key(mixer: &EngineMixer, input: usize, fx: SurfaceInsert<'_>) -> Option<String> {
    let store = mixer.store();
    let load = store.native_plugin_load(fx.slot)?;
    Some(format!("input-inspect {input} {} {} {} {} {} {load:?} {:?}",
        fx.slot.index, fx.slot.base, store.connection()?.generation(), store.tree_revision(), fx.instance?, fx.name?))
}

// The shortcut belongs to the physical card. Rebuild it on dispatch too,
// since another slot can change without invalidating the inspected load.
pub fn direct_edit(mixer: &EngineMixer, input: usize, slots: &[SurfaceInsert]) -> Option<ControlId> {
    if mixer.panel_only() || !mixer.panel_surface().inputs.iter().any(|s| s.index == input)
        || input_change(mixer, slots.first()?).is_some()
        || slots.iter().any(|s| s.loading || s.name.is_none())
    { return None; }
    let mut named = slots.iter().filter(|s| s.name != Some(""));
    let fx = named.next()?;
    if named.next().is_some() { return None; }
    let key = inspect_key(mixer, input, *fx)?;
    Some(action(&fx.slot.base, &format!("input-direct {key}")))
}

pub fn inspect_hit(id: &ControlId) -> Option<(&str, usize, u8, bool)> {
    let Control::Desktop(key) = &id.control else { return None };
    let direct = key.strip_prefix("input-direct ");
    let key = direct.unwrap_or(key);
    let mut parts = key.strip_prefix("input-inspect ")?.split_whitespace();
    let input = parts.next()?.parse().ok()?;
    let slot = parts.next()?.parse().ok()?;
    (parts.next()? == &*id.strip).then_some((key, input, slot, direct.is_some()))
}

pub fn change_key(id: &ControlId) -> Option<&str> {
    let Control::Desktop(key) = &id.control else { return None };
    key.strip_prefix("input-change ")
}

pub fn changes_chain(id: &ControlId) -> bool {
    change_key(id).is_some() || matches!(id.control, Control::BoundRecMon(_))
}

// A dirty redraw can move another title or an entirely different operation
// under the pointer. Require the exact hit that was visible before rebuild.
pub fn guarded_at(hits: &[Hit], x: f32, y: f32) -> Option<&ControlId> {
    let h = hits.iter().rev().find(|h| h.rect.contains(x, y))?;
    (inspect_hit(&h.id).is_some() || changes_chain(&h.id)).then_some(&h.id)
}

// Rebuild the entire key on open, sync and pointer dispatch. Only a
// published physical slot that also resolves to its rack slot can match.
pub fn inspected<'a>(mixer: &'a EngineMixer, key: &str, slot: u8) -> Option<SurfaceInsert<'a>> {
    let input = key.strip_prefix("input-inspect ")?.split_whitespace().next()?.parse().ok()?;
    mixer.surface_inserts(input).into_iter().find(|fx| {
        fx.slot.index == usize::from(slot) && inspect_key(mixer, input, *fx).as_deref() == Some(key)
    })
}

fn inspect_engine_chain(ui: &mut Ui, rect: Rect, area: Rect, mixer: &EngineMixer, input: usize, rejected: bool) {
    let slots = mixer.surface_inserts(input);
    let Some(first) = slots.first() else { return };
    let anchor = chain_anchor(mixer, input, first);
    let browse = first.hosting.is_some();
    let change = input_change(mixer, first)
        .or_else(|| rejected.then_some("Mode change declined. Check the current chain."));
    let start = 1 + usize::from(change.is_some());
    let row = menu_rows(ui, rect, area, &anchor.strip, slots.len() + start, if browse { 446. } else { 352. }, false);
    let heading = format!("Input {}  ·  FX settings", first.leader.saturating_add(1));
    if mixer.store().value("/NativeRecordTapSupported") == Some(&ua_engine::Value::Bool(true))
        && slots.iter().any(|fx| fx.name.is_some_and(|n| !n.is_empty()))
        && let Some(mon) = first.record_pre_effects
    {
        let line = row(0).inset(5., 1., 5., 1.);
        let w = (line.w * 0.305).min(130.);
        fit_label(ui, line.inset(0., 0., 2. * w + 3., 0.), &heading, 13., TEXT, Align::Left);
        let change = mixer.surface_record_key(input);
        for (pre, offset, title) in [(true, 2., "MON · Before FX"), (false, 1., "REC · Print FX")] {
            let button = Rect { x: line.max_x() - offset * w, w: w - 1., ..line };
            ui.fill(button, if mon != pre { BASE } else if pre { GREEN } else { MUTE_FILL });
            let tint = if mon == pre { if pre { BASE } else { Rgba::WHITE } }
                else if change.is_none() { DIM } else { TEXT };
            fit_label(ui, button.inset(3., 0., 3., 0.), title, 12., tint, Align::Center);
            if let Some((_, key)) = change.as_ref().filter(|(target, _)| *target == pre) {
                ui.hit(button, action(&anchor.strip, &format!("input-change {key}")), HitKind::Tap);
            }
        }
    } else {
        let tint = if first.record_pre_effects == Some(false) { RED } else { DIM };
        fit_label(ui, row(0), &format!("{heading}  ·  {}", policy(first)), 13., tint, Align::Center);
    }
    if let Some(message) = change {
        fit_label(ui, row(1), &format!("Input change  ·  {message}"), 12., AMBER, Align::Center);
    }
    for (pos, slot) in slots.iter().enumerate() {
        let name = match slot.name { Some("") => "Empty", None => "Unknown", Some(n) => n };
        let state = if slot.loading { "Loading…" }
            else if let Some(reason) = slot.status.filter(|s| !s.is_empty()) { reason }
            else if slot.name == Some("") { "" }
            else if slot.instance.is_none() { "Unverified" }
            else if slot.power == Some(false) { "Power off" }
            else { "Loaded" };
        let r = row(pos + start).inset(5., 0., 5., 0.);
        let title = format!("{}   {name}", slot.slot.index.saturating_add(1));
        let hint_w = (r.w * 0.32).min(96.);
        let face = Rect { w: r.w - hint_w, ..r };
        let hint = Rect { x: face.max_x(), w: hint_w, ..r };
        let name = if browse {
            let arrow = (face.w * 0.33).min(72.);
            fit_label(ui, face.inset(face.w - arrow, 0., 2., 0.), "Browse  ›", 12., GREEN, Align::Right);
            ui.hit(face, action(&anchor.strip, &format!("input-menu {input} {}", slot.slot.index)), HitKind::Tap);
            face.inset(0., 0., arrow + 4., 0.)
        } else { face };
        fit_label(ui, name, &title, 14., TEXT, Align::Left);
        if let Some(key) = inspect_key(mixer, input, *slot) {
            fit_label(ui, hint, "Parameters  ›", 12., GREEN, Align::Right);
            ui.hit(if browse { hint } else { r }, action(&slot.slot.base, &key), HitKind::Tap);
        } else {
            fit_label(ui, hint, state, 12., DIM, Align::Right);
        }
    }
}

// Opening a browser is a read. Let ViewState handle the local menu
// transition as usual, including clearing a previous search.
pub fn refresh_catalog(model: &mut dyn MixerModel, anchor: Option<&ControlId>, id: &ControlId) {
    let Some((input, Picker::Slot(k))) = picker(id) else { return };
    let Some(parent) = anchor.filter(|a| picker(a) == Some((input, Picker::Chain)) && a.strip == id.strip)
        else { return };
    let Some(mixer) = model.as_any_mut().and_then(|m| m.downcast_mut::<EngineMixer>()) else { return };
    if mixer.panel_only() { return; }
    mixer.pump();
    let slots = mixer.surface_inserts(input);
    if slots.first().is_some_and(|s| s.hosting.is_some() && chain_anchor(mixer, input, s) == *parent)
        && slots.iter().any(|s| s.slot.index == k)
        && mixer.surface_live()
    {
        mixer.store_mut().refresh("/plugins");
    }
}

fn catalog_menu(ui: &mut Ui, rect: Rect, area: Rect, mixer: &EngineMixer, input: usize, k: usize,
                parent: ControlId, query: &str, page: usize, rejected: bool) {
    let Some(fx) = mixer.surface_inserts(input).into_iter().find(|f| f.slot.index == k && f.hosting.is_some())
        else { return };
    let mut titles = if fx.name.is_some_and(|name| !name.is_empty()) {
        mixer.surface_replace_catalog(input, k)
    } else {
        mixer.surface_insert_catalog(input, k)
    };
    let per_page = page_size(area, 4, titles.len());
    let empty = titles.is_empty();
    let filter = query.trim().to_lowercase();
    titles.retain(|p| matches_filter(&p.entry.name, &filter));
    let pages = titles.len().div_ceil(per_page).max(1);
    let page = page.min(pages - 1);
    let row = menu_rows(ui, rect, area, &parent.strip, per_page + 4, 480., titles.len() > 1);
    let back = Rect { w: row(0).w.min(62.), ..row(0) };
    fit_label(ui, back, "‹  Slots", 13., GREEN, Align::Center);
    ui.hit(back, parent.clone(), HitKind::Tap);
    let title = format!("Input {}  ·  Slot {}  ·  {}", fx.leader.saturating_add(1), k.saturating_add(1), policy(&fx));
    let rec = fx.record_pre_effects == Some(false);
    fit_label(ui, row(0).inset(back.w, 0., 4., 0.), &title, 13., if rec { RED } else { TEXT }, Align::Center);
    let state = match fx.name {
        _ if fx.loading => "Loading…",
        Some("") => "Empty",
        Some(name) => name,
        None => "Unknown slot",
    };
    let banner = mixer.plugin_hosting_banner();
    let change = input_change(mixer, &fx);
    let (status, tint) = if let Some(message) = change {
        (format!("Input change  ·  {message}"), AMBER)
    } else if rejected && mixer.surface_live() {
        ("State changed, try again".into(), AMBER)
    } else {
        let hint = if !mixer.surface_live() { "Offline settings" }
            else if fx.hosting != Some(true) { banner.first().map_or("Hosting off", String::as_str) }
            else { mixer.plugin_notice().or_else(|| banner.first().map(String::as_str)).unwrap_or("Host decides on load") };
        (hint.to_owned(), DIM)
    };
    fit_label(ui, row(1), &format!("{state}  ·  {status}"), 12., tint, Align::Center);
    search(ui, row(2), query);
    if titles.is_empty() {
        let message = if empty { "No catalogue published" } else { "No matching plug-ins" };
        fit_label(ui, row(3), message, 13., DIM, Align::Center);
    }
    for (i, title) in titles.iter().skip(page * per_page).take(per_page).enumerate() {
        let r = row(i + 3);
        if i % 2 == 1 { ui.fill(r, BASE.with_alpha(0.35)); }
        let width = r.w * 0.41;
        let here = fx.name == Some(title.entry.name.as_str()) && !title.entry.name.is_empty();
        let name = if title.entry.name.trim().is_empty() { "Unnamed plug-in" } else { &title.entry.name };
        fit_label(ui, r.inset(6., 0., width + 4., 0.), name, 14., if here { GREEN } else { TEXT }, Align::Left);
        let button = r.inset(r.w - width, 2., 4., 2.);
        if let Some(key) = title.add_key.as_ref().or(title.replace_key.as_ref()) {
            ui.fill(button, if rec { MUTE_FILL } else { GREEN });
            let verb = if title.replace_key.is_some() { "Replace" } else { "Add" };
            let (policy, color) = if rec { ("REC prints FX", Rgba::WHITE) } else { ("MON only", BASE) };
            fit_label(ui, button.inset(4., 0., 4., 0.), &format!("{verb}  ·  {policy}"), 13., color, Align::Center);
            ui.hit(button, action(&parent.strip, &format!("input-change {key}")), HitKind::Tap);
        } else {
            let reason = title.refusal.as_deref().unwrap_or("Matches host map");
            fit_label(ui, button, reason, 12., if title.refusal.is_some() { DIM } else { GREEN }, Align::Right);
        }
    }
    let footer = row(per_page + 3);
    ui.fill(Rect { h: 1., ..footer }, LINE);
    let nav = if pages > 1 { footer.w.min(300.) * 0.41 } else { 0. };
    let info = footer.inset(6., 2., nav + 4., 2.);
    if filter.is_empty() && let Some(key) = mixer.surface_remove_key(input, k) {
        let remove = format!("Remove  ·  {}", fx.name.unwrap_or_default());
        ui.fill(info, BASE);
        fit_label(ui, info.inset(4., 0., 4., 0.), &remove, 13., RED, Align::Center);
        ui.hit(info, action(&parent.strip, &format!("input-change {key}")), HitKind::Tap);
    } else {
        let help = if titles.iter().any(|p| p.add_key.is_some() || p.replace_key.is_some()) {
            if rec { "REC prints enabled effects" } else { "MON records dry" }
        } else { "Browse only" };
        fit_label(ui, info, help, 12., if rec { RED } else { DIM }, Align::Left);
    }
    pagination(ui, footer, &parent.strip, page, pages, nav);
}

pub const PARAM_HEADER: f32 = 36.;

pub fn fits_parameter_row(width: f32, height: f32) -> bool {
    width >= 240. && height >= PARAM_HEADER + plugin_ui::generic::ROW_H
}

// The shared editor without the artwork layout's assignment, preset,
// power and licensing controls. Keep the Close hit in read-only mode.
pub fn parameters(ui: &mut Ui, rect: Rect, window: &plugin_ui::PluginWindow,
                  params: &plugin_ui::ParamSnapshot, editable: bool) {
    let plugin_ui::Content::Generic(panel) = &window.content else { return };
    let header = Rect { h: PARAM_HEADER, ..rect };
    let close = header.inset((header.w - 60.).max(0.), 4., 4., 4.);
    ui.fill(header, CARD);
    let note_width = if header.w >= 360. { 148. } else if !editable { 64. } else { 0. };
    fit_label(ui, header.inset(12., 0., 75. + note_width, 0.), &window.chrome.title, 15., TEXT, Align::Left);
    if note_width > 0. {
        let note = if editable { "Drag or Tab + arrows" } else { "Read only" };
        let r = header.inset((header.w - 72. - note_width).max(0.), 0., 72., 0.);
        label(ui, r, note, 12., DIM, Align::Right);
    }
    ui.fill(close, LINE);
    label(ui, close, "Close", 12., TEXT, Align::Center);
    let control = Control::PluginWindow(rack::PluginWindowButton::Close);
    ui.hit(close, ControlId { strip: window.slot.clone(), control }, HitKind::Tap);
    if !fits_parameter_row(rect.w, rect.h) { return; }
    let first = ui.hits.len();
    let body = rect.inset(0., PARAM_HEADER, 0., 0.);
    panel.build(ui, body, params);
    if !editable { ui.hits.truncate(first); }
    let full = panel.size(params).1;
    if full > body.h {
        let scale = body.h / full;
        ui.fill(Rect::new(body.max_x() - 5., body.y + panel.scroll * scale, 4., body.h * scale), DIM);
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub(crate) enum Picker {
    Single,
    Slot(usize),
    Chain,
}

pub(crate) fn picker(id: &ControlId) -> Option<(usize, Picker)> {
    let Control::Desktop(name) = &id.control else { return None };
    let mut parts = name.strip_prefix("input-menu ")?.split(' ');
    let input = parts.next()?.parse().ok()?;
    let picker = match parts.next() {
        None => Picker::Single,
        Some("chain") => Picker::Chain,
        Some(value) => Picker::Slot(value.parse().ok()?),
    };
    parts.next().is_none().then_some((input, picker))
}

pub(crate) fn index(id: &ControlId) -> Option<usize> {
    let (index, kind) = picker(id)?;
    (kind != Picker::Chain).then_some(index)
}

pub fn dismiss(hit: &Hit) -> bool {
    matches!(&hit.id.control, Control::Desktop(name) if &**name == "input-dismiss")
}

pub(super) fn explicit_choice(hit: &Hit) -> bool {
    let Control::Desktop(name) = &hit.id.control else { return false };
    if name.starts_with("input-page ") || name.starts_with("input-menu ") || change_key(&hit.id).is_some() {
        return true;
    }
    let Some((_, command)) = name.strip_prefix("input-fx ").and_then(|action| action.split_once(' '))
        else { return false };
    let command = command.split_once(' ').map_or(command, |(_, command)| command);
    matches!(command, "off" | "recall-rec") || command.starts_with("insert-") || command.starts_with("move-")
}

fn alert_tint(message: &str) -> Rgba {
    match message {
        "DSP disconnected" | "Settings incomplete" | "Change declined" => RED,
        _ => AMBER,
    }
}

// A refusal describes this input, never a new active slot. Keep it
// visible on the add row (or the occupied face when there is no space).
fn notice(ui: &mut Ui, rect: Rect, fx: &InputFx) -> bool {
    let Some((message, signal)) = fx.alert else { return false };
    let tint = alert_tint(message);
    // A capacity notice can outlive a failed monitored replacement. During
    // the refusal show what to check, keeping the actual route on line two.
    let title = match message {
        "DSP disconnected" => message,
        _ if fx.state == InputFxState::Declined => fx.reason.unwrap_or(message),
        "Plug-in deactivated" => fx.reason.or(fx.placement_reason).unwrap_or(message),
        _ => message,
    };
    let half = Rect { h: rect.h / 2., ..rect };
    fit_label(ui, half, title, 12., tint, Align::Center);
    fit_label(ui, Rect { y: half.max_y(), ..half }, signal, 11., TEXT, Align::Center);
    true
}

// Presses carry the current desktop ID. Only the picker and editor use
// a stable anchor so unrelated meter updates don't close an open panel.
pub(super) fn slot(ui: &mut Ui, r: Rect, revision: &str, anchor: &str, input: usize, fx: &InputFx) {
    if let Some(slots) = &fx.slots {
        chain(ui, r, revision, anchor, input, fx, slots);
        return;
    }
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
    let caption = if fx.alert.is_some() && confirmed {
        active.map_or("Audio FX", |(_, title)| title)
    } else if fx.bypassed && confirmed { "Bypassed" } else { "Audio FX" };
    fit_label(ui, Rect { w: 70., ..top }, caption, 12., if fx.bypassed { AMBER } else { DIM }, Align::Left);
    ui.fill(r, if live { GREEN } else { LINE });
    ui.fill(r.inset(1., 1., 1., 1.), BASE);
    let arrow = r.inset(r.w - 24., 0., 0., 0.);
    if !confirmed || fx.state == InputFxState::Declined {
        let title = if fx.unknown { "Insert state unknown" }
            else if fx.state == InputFxState::Pending { "Changing insert…" }
            else { fx.reason.unwrap_or("Change declined") };
        if !notice(ui, r, fx) {
            label(ui, r.inset(6., 0., 6., 0.), title, 13., AMBER, Align::Center);
        }
    } else if let Some((_, name)) = active {
        let power = Rect { w: 24., ..r };
        let face = r.inset(24., 0., 47., 0.);
        let replace = Rect { x: arrow.x - 23., w: 23., ..r };
        let bypass = if fx.bypassed { "resume" } else { "bypass" };
        power_icon(ui, power, if fx.available(bypass) { tint } else { LINE });
        button(ui, power, bypass);
        if !notice(ui, face, fx) {
            label(ui, face, name, 12.5, tint, Align::Left);
        }
        if let Some(edit) = fx.editor {
            ui.hit(face, action(anchor, &format!("input-edit {input} {}", edit.generation)), HitKind::Tap);
        } else {
            ui.hit(face, pick.clone(), HitKind::Tap);
        }
        label(ui, replace, "▾", 16., TEXT, Align::Center);
        ui.hit(replace, pick, HitKind::Tap);
        ui.fill(Rect { w: 1., ..arrow.inset(0., 5., 0., 5.) }, LINE);
        label(ui, arrow, "×", 17., if fx.available("off") { TEXT } else { LINE }, Align::Center);
        button(ui, arrow, "off");
    } else {
        let face = r.inset(4., 0., 24., 0.);
        if !notice(ui, face, fx) {
            label(ui, face, "+  Add plug-in", 13., if fx.reason.is_some() { DIM } else { TEXT }, Align::Left);
        }
        label(ui, arrow, "▾", 16., DIM, Align::Center);
        ui.hit(r, pick, HitKind::Tap);
    }
    if !confirmed { return; }
    if fx.mode.is_none() {
        // Older readbacks can have an explicit route in the title only.
        if let Some((_, label_mode @ ("REC" | "MON"))) = active.and_then(|(_, s)| s.rsplit_once(" · ")) {
            label(ui, top, label_mode, 12., if label_mode == "REC" { RED } else { GREEN }, Align::Right);
        }
        return;
    }
    mode_buttons(ui, top, revision, input, fx, live);
}

fn chain(ui: &mut Ui, r: Rect, revision: &str, anchor: &str, input: usize, fx: &InputFx,
         slots: &[engine_model::InputSlot]) {
    let confirmed = !fx.unknown && fx.state != InputFxState::Pending;
    let live = confirmed && slots.iter().any(|slot| !slot.bypassed);
    let top = Rect { y: r.y - 27., h: 23., ..r };
    let open = Rect { w: 70., ..top };
    let caption = if fx.incomplete { "Restore ▾" } else { "Audio FX ▾" };
    label(ui, open, caption, 11.5, if fx.incomplete { AMBER } else { TEXT }, Align::Left);
    if confirmed {
        if fx.state == InputFxState::Idle {
            ui.hit(open, action(anchor, &format!("input-menu {input} chain")), HitKind::Tap);
        }
        mode_buttons(ui, top, revision, input, fx, live);
    }
    if !confirmed || fx.state == InputFxState::Declined {
        if !notice(ui, r, fx) {
            label(ui, r, fx.reason.unwrap_or("Change declined"), 13., AMBER, Align::Center);
        }
        return;
    }
    // A full chain has no add row for the message. Keep all four titles.
    let r = if slots.len() == 4 && fx.alert.is_some() {
        notice(ui, Rect { y: r.y + 3. * (r.h + 3.), ..r }, fx);
        Rect { h: (3. * r.h - 3.) / 4., ..r }
    } else { r };
    for pos in 0..(slots.len() + 1).min(4) {
        let row = Rect { y: r.y + pos as f32 * (r.h + 3.), ..r };
        let pick = action(anchor, &format!("input-menu {input} {pos}"));
        let Some(slot) = slots.get(pos) else {
            ui.fill(row, BASE);
            let caption = fx.reason.or(fx.placement_reason).unwrap_or("+  Add plug-in");
            let enabled = fx.titles().any(|(key, _)| fx.available(&format!("{pos} {key}")));
            if notice(ui, row.inset(2., 0., 18., 0.), fx) {
                if enabled { label(ui, row.inset(row.w - 18., 0., 0., 0.), "+", 15., TEXT, Align::Center); }
            } else {
                label(ui, row.inset(8., 0., 4., 0.), caption, 13., if enabled { TEXT } else { DIM }, Align::Left);
            }
            if enabled {
                ui.hit(row, pick, HitKind::Tap);
            }
            break;
        };
        let tint = if slot.bypassed { DIM } else { GREEN };
        ui.fill(row, if slot.bypassed { LINE } else { GREEN.with_alpha(0.55) });
        ui.fill(row.inset(1., 1., 1., 1.), BASE);
        let power = Rect { w: 25., ..row };
        let op = if slot.bypassed { "resume" } else { "bypass" };
        let key = format!("{pos} {op}");
        power_icon(ui, power, if fx.available(&key) { tint } else { LINE });
        if fx.allows(&key) {
            ui.hit(power, action(revision, &format!("input-fx {input} {key}")), HitKind::Tap);
        }
        let face = row.inset(25., 0., 24., 0.);
        let title = fx.titles().find(|&(key, _)| key == slot.active).unwrap().1;
        fit_label(ui, face, title, 12.5, tint, Align::Left);
        let arrow = row.inset(row.w - 24., 0., 0., 0.);
        label(ui, arrow, "▾", 16., TEXT, Align::Center);
        if let Some(edit) = slot.editor {
            ui.hit(face, action(anchor, &format!("input-edit {input} {}", edit.generation)), HitKind::Tap);
            ui.hit(arrow, pick, HitKind::Tap);
        } else {
            ui.hit(row.inset(25., 0., 0., 0.), pick, HitKind::Tap);
        }
    }
}

fn power_icon(ui: &mut Ui, power: Rect, icon: Rgba) {
    // A broken power ring, including on fonts without a power glyph.
    let (cx, cy) = power.center();
    label(ui, power, "○", 17., icon, Align::Center);
    ui.fill(Rect::new(cx - 2.5, cy - 8., 5., 8.), BASE);
    ui.fill(Rect::new(cx - 1., cy - 7., 2., 7.), icon);
}

fn mode_buttons(ui: &mut Ui, top: Rect, revision: &str, input: usize, fx: &InputFx, live: bool) {
    let Some(mode) = fx.mode else { return };
    for (i, (name, value, key)) in [("MON", "mon", "mode-mon"), ("REC", "rec", "mode-rec")].into_iter().enumerate() {
        let cell = Rect { x: top.max_x() - 104. + i as f32 * 53., w: 51., ..top };
        let (fill, color) = if mode != value {
            (BASE, if fx.available(key) { DIM } else { LINE })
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
        if fx.allows(key) {
            ui.hit(cell, action(revision, &format!("input-fx {input} {key}")), HitKind::Tap);
        }
    }
}

#[derive(Default)]
pub struct Pages {
    anchor: Option<ControlId>,
    query: String,
    page: usize,
    rejected: bool,
}

impl Pages {
    pub fn route_change(&mut self, model: &mut dyn MixerModel, view: &mut ViewState, id: &ControlId) -> bool {
        let Some(key) = change_key(id) else { return false };
        if let Some(anchor) = view.input_menu.as_ref().filter(|a| a.strip == id.strip)
            && let Some((input, page)) = picker(anchor)
            && let Some(mixer) = model.as_any_mut().and_then(|m| m.downcast_mut::<EngineMixer>())
            && !mixer.panel_only()
        {
            self.rejected = !match page {
                Picker::Chain => mixer.surface_change_record_tap(input, key),
                Picker::Slot(k) => mixer.surface_change_insert(input, k, key),
                Picker::Single => false,
            };
            if !self.rejected { view.input_filter.clear(); }
        }
        true
    }

    // Navigation is local to the same visible picker. It must never reach
    // the owner as an insert operation or close the search field.
    fn route(&mut self, anchor: Option<&ControlId>, event: &rack::Action) -> bool {
        let rack::Action::Tap(ControlId { control: Control::Desktop(name), .. }) = event else { return false };
        let Some(index) = name.strip_prefix("input-page ") else { return false };
        if anchor.is_some() && self.anchor.as_ref() == anchor {
            self.page = index.parse().unwrap_or_default();
            self.rejected = false;
        }
        true
    }

    pub fn build(&mut self, ui: &mut Ui, mixer: &EngineMixer, view: &ViewState, area: Rect) {
        if self.anchor != view.input_menu || self.query != view.input_filter {
            self.anchor.clone_from(&view.input_menu);
            self.query.clone_from(&view.input_filter);
            self.page = 0;
            self.rejected = false;
        }
        let Some(anchor) = &self.anchor else { return };
        let Some((input, kind)) = picker(anchor) else { return };
        if !mixer.panel_only() {
            let parent = action(&anchor.strip, &format!("input-menu {input} chain"));
            let Some(rect) = ui.hit_rect(&parent) else { return };
            return match kind {
                Picker::Chain => inspect_engine_chain(ui, rect, area, mixer, input, self.rejected),
                Picker::Slot(k) => catalog_menu(ui, rect, area, mixer, input, k, parent, &self.query, self.page, self.rejected),
                Picker::Single => (),
            };
        }
        let Some(slot) = ui.hit_rect(anchor) else { return };
        let Some(session) = mixer.desktop() else { return };
        let Some(fx) = session.input_fx(input) else { return };
        menu(ui, slot, area, &session.id(), input, &fx, kind, &self.query, self.page);
    }
}

// The inert search body records ambiguity even when one match is the
// loaded title and therefore has no enabled action in a full chain.
pub(super) const MULTIPLE_RESULTS: &str = "input-search-multiple";

fn menu_rows(ui: &mut Ui, slot: Rect, area: Rect, revision: &str, count: usize, width: f32, multiple: bool)
    -> impl Fn(usize) -> Rect + use<>
{
    // Keep the search box stationary while the results narrow.
    let step = ((area.h - 20.) / count as f32).clamp(0., 31.);
    let w = width.min(area.w - 8.).max(0.);
    let h = count as f32 * step + 12.;
    let x = slot.x.min(area.max_x() - w - 4.).max(area.x + 4.);
    let y = (slot.y - h - 4.).max(area.y + 4.).min(area.max_y() - h - 4.);
    let body = Rect::new(x, y, w, h);
    ui.hits.clear();
    ui.hit(area, action(revision, "input-dismiss"), HitKind::Tap);
    ui.hit(body, action(if multiple { MULTIPLE_RESULTS } else { revision }, "input-search"), HitKind::Tap);
    ui.fill(body.inset(-2., -1., -2., -3.), BASE);
    ui.fill(body, LINE);
    ui.fill(body.inset(1., 1., 1., 1.), CARD);
    move |i: usize| Rect::new(x + 6., y + 6. + i as f32 * step, w - 12., step)
}

fn search(ui: &mut Ui, search: Rect, query: &str) {
    ui.fill(search, BASE);
    ui.fill(Rect { y: search.max_y() - 1., h: 1., ..search }, GREEN);
    let field = search.inset(9., 0., 9., 0.);
    if query.is_empty() {
        label(ui, field, "Search plug-ins…", 14., DIM, Align::Left);
    } else {
        fit_label(ui, field, query, 14., TEXT, Align::Left);
    }
}

fn menu(ui: &mut Ui, rect: Rect, area: Rect, revision: &str, input: usize, fx: &InputFx, kind: Picker, query: &str, page: usize) {
    let draw = |ui: &mut Ui, row: Rect, key: &str, text: &str, tint| {
        fit_label(ui, row.inset(7., 0., 7., 0.), text, 14., if fx.available(key) { tint } else { DIM }, Align::Left);
        if fx.allows(key) {
            ui.hit(row, action(revision, &format!("input-fx {input} {key}")), HitKind::Tap);
        }
    };
    if kind == Picker::Chain {
        let row = menu_rows(ui, rect, area, revision, 5, 314., false);
        let title = format!("INPUT {}   ·   AUDIO FX", input + 1);
        label(ui, row(0).inset(9., 0., 0., 0.), &title, 12., GREEN, Align::Left);
        if fx.incomplete {
            draw(ui, row(1), "restore", "Finish restoring settings", AMBER);
        } else {
            draw(ui, row(1), "save", "Save chain", TEXT);
        }
        draw(ui, row(2), "recall", "Recall in MON  ·  Record dry", TEXT);
        draw(ui, row(3), "recall-rec", "Recall in REC  ·  Print effects", RED);
        let hint = match fx.saved {
            None => "No saved chain for this input",
            Some("rec") => "Saved in REC  ·  Recall replaces the chain",
            _ => "Saved in MON  ·  Recall replaces the chain",
        };
        label(ui, row(4).inset(9., 0., 0., 0.), fx.reason.or(fx.placement_reason).unwrap_or(hint), 12., DIM, Align::Left);
        return;
    }
    let chain = match kind {
        Picker::Slot(pos) => {
            let Some(slots) = fx.slots.as_deref() else { return };
            Some((pos, slots))
        }
        _ => None,
    };
    let current = chain.and_then(|(pos, slots)| slots.get(pos));
    let insert = current.is_some() && chain.is_some_and(|(_, slots)| slots.len() < 4);
    // Reserve fixed rows for header, search, footer and slot actions. Keep
    // the search field stationary even as the last page becomes shorter.
    let top = 1 + usize::from(chain.is_some());
    let reserved = top + 1 + usize::from(current.is_some());
    let per_page = page_size(area, reserved, fx.titles().count());
    let count = reserved + per_page;
    let width = if chain.is_some() { 454. } else { 340. };
    let filter = query.trim().to_lowercase();
    let matches: Vec<_> = fx.titles().filter(|(_, title)| matches_filter(title, &filter)).collect();
    let row = menu_rows(ui, rect, area, revision, count, width, matches.len() > 1);
    if let Some((pos, _)) = chain {
        let title = if let Some(slot) = current {
            let name = fx.titles().find(|&(key, _)| key == slot.active).unwrap().1;
            format!("{}   ·   {name}{}", pos + 1, if slot.bypassed { "  ·  Bypassed" } else { "" })
        } else {
            format!("INPUT {}   ·   SLOT {}", input + 1, pos + 1)
        };
        fit_label(ui, row(0).inset(9., 0., 9., 0.), &title, 12., GREEN, Align::Left);
    }
    search(ui, row(top - 1), query);
    let pages = matches.len().div_ceil(per_page).max(1);
    let page = page.min(pages - 1);
    for (i, &(key, title)) in matches.iter().skip(page * per_page).take(per_page).enumerate() {
        let r = row(top + i);
        if i % 2 == 1 { ui.fill(r, BASE.with_alpha(0.35)); }
        let Some((pos, _)) = chain else {
            let selected = !fx.unknown && fx.state != InputFxState::Pending && fx.active == Some(key);
            let tint = if selected { GREEN } else if fx.available(key) { TEXT } else { DIM };
            if selected { label(ui, Rect { w: 26., ..r }, "✓", 14., GREEN, Align::Center); }
            fit_label(ui, r.inset(27., 0., 8., 0.), title, 14., tint, Align::Left);
            if fx.allows(key) {
                ui.hit(r, action(revision, &format!("input-fx {input} {key}")), HitKind::Tap);
            }
            continue;
        };
        if current.is_none() {
            draw(ui, r, &format!("{pos} {key}"), title, TEXT);
            continue;
        }
        // Keep the title inert on occupied slots. Only clearly labelled,
        // disjoint actions can replace or insert before an existing effect.
        let selected = current.is_some_and(|s| s.active == key);
        let unit = (r.w * 0.21).min(88.);
        let right = if insert { unit * 1.35 } else { 0. };
        fit_label(ui, r.inset(8., 0., unit + right + 5., 0.), title, 14.,
                  if selected { GREEN } else { TEXT }, Align::Left);
        let replace = r.inset(r.w - unit - right, 1., right, 1.);
        if selected {
            fit_label(ui, replace, "✓ Loaded", 12., GREEN, Align::Center);
        } else {
            ui.fill(replace, LINE);
            draw(ui, replace, &format!("{pos} {key}"), "Replace", TEXT);
        }
        if insert {
            let before = r.inset(r.w - right + 2., 1., 0., 1.);
            ui.fill(before, LINE);
            draw(ui, before, &format!("{pos} insert-{key}"), "Insert before", TEXT);
        }
    }
    if matches.is_empty() {
        label(ui, row(top), "No matching plug-ins", 13., DIM, Align::Center);
    }
    if filter.is_empty() && current.is_some() && let Some((pos, slots)) = chain {
        let actions = row(count - 2);
        ui.fill(Rect { h: 1., ..actions }, LINE);
        let w = actions.w / slots.len() as f32;
        let button = |i: usize| Rect { x: actions.x + i as f32 * w, w, ..actions };
        for (i, dest) in (0..slots.len()).filter(|&dest| dest != pos).enumerate() {
            draw(ui, button(i), &format!("{pos} move-{dest}"), &format!("Move to {}", dest + 1), TEXT);
        }
        draw(ui, button(slots.len() - 1), &format!("{pos} off"), "Remove", RED);
    }
    let footer = row(count - 1);
    ui.fill(Rect { h: 1., ..footer }, LINE);
    let info = match (chain.is_some(), fx.bypassed, fx.mode) {
        (true, _, Some("rec")) => "REC prints enabled effects",
        (true, _, _) => "MON keeps the recording dry",
        (_, true, _) => "Bypassed · Recording dry",
        (_, _, Some("rec")) => "Print effects into the recording",
        (_, _, Some("mon")) => "Keep the recording dry",
        _ => "REC prints effects · MON records dry",
    };
    let reason = fx.reason.or(fx.placement_reason);
    let nav = if pages > 1 { footer.w.min(300.) * 0.41 } else { 0. };
    let printing = fx.mode == Some("rec") && (chain.is_some() || !fx.bypassed);
    fit_label(ui, footer.inset(6., 0., 6. + nav, 0.), reason.unwrap_or(info), 12.,
              if reason.is_some() { AMBER } else if printing { RED } else { DIM }, Align::Left);
    pagination(ui, footer, revision, page, pages, nav);
}

fn page_size(area: Rect, reserved: usize, total: usize) -> usize {
    let capacity = ((area.h - 20.) / 26.).floor() as usize;
    capacity.saturating_sub(reserved).max(1).min(total.max(1))
}

fn matches_filter(title: &str, filter: &str) -> bool {
    let title = title.to_lowercase();
    filter.split_whitespace().all(|term| title.contains(term))
}

fn pagination(ui: &mut Ui, footer: Rect, revision: &str, page: usize, pages: usize, nav: f32) {
    if pages > 1 {
        let bar = footer.inset(footer.w - nav, 0., 0., 0.);
        let width = bar.w * 0.3;
        let counter = format!("{} / {pages}", page + 1);
        fit_label(ui, bar.inset(width, 0., width, 0.), &counter, 12., TEXT, Align::Center);
        for (x, text, dest) in [(bar.x, "‹", page.checked_sub(1)),
                                (bar.max_x() - width, "›", (page + 1 < pages).then_some(page + 1))] {
            let button = Rect { x, w: width, ..bar };
            if let Some(dest) = dest {
                ui.fill(button.inset(1., 1., 1., 1.), LINE);
                ui.hit(button, action(revision, &format!("input-page {dest}")), HitKind::Tap);
            }
            label(ui, button, text, 19., if dest.is_some() { TEXT } else { DIM }, Align::Center);
        }
    }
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
            alert: None,
            choices: vec![
                ("1176-rec", "1176LN Legacy · REC"), ("1176-mon", "1176LN Legacy · MON"),
                ("neve88-rec", "Neve 88RS · REC"), ("neve88-mon", "Neve 88RS · MON"),
                ("neve88legacy-rec", "Neve 88RS Legacy · REC"), ("neve88legacy-mon", "Neve 88RS Legacy · MON"),
            ],
            slots: None, saved: None, incomplete: false,
            editor: None, active: None, mode: Some("mon"), bypassed: false,
            reason: None, adjusting: false, placement_reason: None, unknown: false, state: InputFxState::Idle,
        }
    }

    pub(super) fn labels<'a>(ui: &'a Ui) -> Vec<&'a str> {
        ui.list.items.iter().filter_map(|draw| match draw {
            Draw::Text { text, .. } => Some(text.as_str()), _ => None,
        }).collect()
    }

    #[test]
    fn saved_engine_chain_is_inspectable_without_claiming_processing_or_exposing_edits() {
        use ua_engine::{Snapshot, Store, Tree};
        let mut tree = Tree::new();
        let strip = "/devices/3/inputs/2";
        tree.set_value("/devices/3/DeviceTypeID", "Apollo x4".into());
        tree.set_value(&format!("{strip}/IOType"), "Mic".into());
        tree.set_value(&format!("{strip}/preamps/0/Gain"), 12.0.into());
        tree.set_value(&format!("{strip}/RecordPreEffects"), false.into());
        tree.set_value(&format!("{strip}/effects/2/Power"), false.into());
        for (i, title) in [(0, "Compressor"), (2, "EQ")] {
            tree.set_value(&format!("{strip}/effects/{i}/EffectName"), title.into());
        }
        let mut m = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        m.select_panel_device(3);
        let assets = assets();
        let mut ui = Ui::new(&assets);
        engine_chain(&mut ui, SLOT, &m, &m.panel_surface().inputs[0]);
        assert_eq!(labels(&ui), ["REC selected · FX unknown", "FX  ·  Compressor", "+1"]);
        let id = chain_anchor(&m, 2, &m.surface_inserts(2)[0]);
        assert_eq!(ui.hit_rect(&id), Some(SLOT));
        let mut view = ViewState::default();
        assert!(view.route(Action::Tap(id), &m).is_empty());
        Pages::default().build(&mut ui, &m, &view, AREA);
        let words = labels(&ui);
        assert!(words.contains(&"Input 3  ·  FX settings  ·  REC selected"));
        assert!(words.contains(&"1   Compressor") && words.contains(&"3   EQ"));
        assert_eq!(words.iter().filter(|s| **s == "Unverified").count(), 2);
        assert!(ui.hits.iter().all(|h| dismiss(h) ||
            matches!(&h.id.control, Control::Desktop(c) if &**c == "input-search")));
    }

    #[test]
    fn empty_strip_browses_locally_and_loses_the_subpage_on_tree_replacement() {
        use ua_engine::{Snapshot, Store, Tree};
        let mut tree = Tree::new();
        tree.set_value("/NativePluginHosting", true.into());
        tree.set_value("/devices/3/DeviceTypeID", "Apollo x4".into());
        let strip = "/devices/3/inputs/2";
        tree.set_value(&format!("{strip}/IOType"), "Mic".into());
        tree.set_value(&format!("{strip}/preamps/0/Gain"), 12.0.into());
        tree.set_value(&format!("{strip}/RecordPreEffects"), true.into());
        tree.set_value(&format!("{strip}/effects/0/EffectName"), "".into());
        for i in 0..22 {
            tree.set_value(&format!("/plugins/{i}/Name"), format!("Studio EQ {i}").into());
            tree.set_value(&format!("/plugins/{i}/NativeLoadSupported"), false.into());
        }
        let mut m = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree.clone(), Default::default())));
        m.select_panel_device(3);
        let assets = assets();
        let mut view = ViewState::default();
        let mut keyboard = Keyboard::default();
        let mut pages = Pages::default();
        let area = Rect::new(150., 82., 308., 245.);
        let render = |pages: &mut Pages, m: &EngineMixer, view: &ViewState| {
            let mut ui = Ui::new(&assets);
            engine_chain(&mut ui, SLOT, m, &m.panel_surface().inputs[0]);
            pages.build(&mut ui, m, view, area);
            ui
        };
        let row = render(&mut pages, &m, &view);
        assert_eq!(labels(&row), ["MON selected", "FX  ·  Empty  ▾"]);
        let chain = row.hits[0].id.clone();
        assert!(view.route(Action::Tap(chain.clone()), &m).is_empty());
        let slots = render(&mut pages, &m, &view);
        assert!(labels(&slots).contains(&"1   Empty"));
        keyboard.sync_menu(&mut view, &slots.hits);
        keyboard.key(&slots.hits, NamedKey::Tab, false);
        let (x, y) = slots.hits[2].rect.center();
        let browse = keyboard.key(&slots.hits, NamedKey::Enter, false);
        assert_eq!(browse, Interaction::default().pointer_down(&slots.hits, x, y, false));
        assert!(view.route(browse[0].clone(), &m).is_empty());
        let first = render(&mut pages, &m, &view);
        keyboard.sync_menu(&mut view, &first.hits);
        assert!(labels(&first).contains(&"Input 3  ·  Slot 1  ·  MON selected"));
        assert!(labels(&first).contains(&"No native loader"));
        assert!(labels(&first).contains(&"Browse only"));
        assert!(first.hits.iter().all(|h| area.contains(h.rect.center().0, h.rect.center().1)));
        assert_eq!(first.hits.len(), 4); // backdrop, body, Back, Next
        keyboard.key(&first.hits, NamedKey::Tab, true);
        let next = keyboard.key(&first.hits, NamedKey::Enter, false);
        assert!(pages.route(view.input_menu.as_ref(), &next[0]));
        let second = render(&mut pages, &m, &view);
        assert!(!labels(&second).contains(&"Studio EQ 0"));
        assert!(keyboard.filter(&mut view, Some("21 studio")));
        let only = render(&mut pages, &m, &view);
        assert!(labels(&only).contains(&"Studio EQ 21"));
        assert!(keyboard.key(&only.hits, NamedKey::Enter, false).is_empty());
        keyboard.key(&only.hits, NamedKey::ArrowDown, false);
        assert_eq!(keyboard.key(&only.hits, NamedKey::Enter, false), [Action::Tap(chain)]);
        m.store_mut().load(Snapshot::new(tree, Default::default()));
        m.pump();
        let stale = render(&mut pages, &m, &view);
        keyboard.sync_menu(&mut view, &stale.hits);
        assert!(view.input_menu.is_none() && view.input_filter.is_empty());
    }

    #[test]
    fn ordinary_changes_require_a_current_explicit_choice_on_the_physical_card() {
        use std::time::{Duration, Instant};
        use ua_engine::{MockEngine, MockOptions, Property, Tree};
        use winit::keyboard::NamedKey::*;

        let assets = assets();
        let strip = "/devices/0/inputs/2";
        let slot = format!("{strip}/effects/0");
        let chain = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        let load = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
        for loaded in [false, true] {
            let mut tree = Tree::new();
            tree.set_value("/NativePluginHosting", true.into());
            tree.set_value("/NativeMaxInstances", 2.into());
            tree.set_value("/NativeMaxInserts", 4.into());
            tree.set_value("/NativeChainSupported", true.into());
            tree.set_value("/SampleRate", 48000.into());
            tree.set_value("/devices/0/DeviceTypeID", "Apollo x4".into());
            tree.set_value("/devices/0/DeviceOnline", true.into());
            for i in [2, 3] {
                let input = format!("/devices/0/inputs/{i}");
                tree.set_value(&format!("{input}/IOType"), "Mic".into());
                tree.set_value(&format!("{input}/preamps/0/Gain"), 12.0.into());
                tree.set_value(&format!("{input}/Stereo"), (i == 2).into());
                tree.set_value(&format!("{input}/Active"), true.into());
            }
            tree.set_value(&format!("{strip}/RecordPreEffects"), false.into());
            tree.set_value("/plugins/7/Name", "Stereo EQ".into());
            tree.set_value("/plugins/7/NativeSampleRate", 48000.into());
            tree.set_value("/plugins/7/NativeLoadSupported", true.into());
            tree.set_value("/plugins/7/NativeStereoSlots", slot.clone().into());
            tree.set_value("/plugins/7/Authorized", true.into());
            if loaded {
                tree.set_value("/NativeReplacementSupported", false.into());
                tree.set_value("/plugins/8/Name", "Other EQ".into());
                tree.set_value("/plugins/8/NativeSampleRate", 48000.into());
                tree.set_value("/plugins/8/NativeLoadSupported", true.into());
                tree.set_value("/plugins/8/NativeStereoSlots", slot.clone().into());
                tree.set_value("/plugins/8/Authorized", true.into());
            }
            tree.set_value(&format!("{strip}/effects/1/EffectName"), "".into());
            tree.set_value(&format!("{slot}/Status"), "".into());
            tree.set_value(&format!("{slot}/Power"), false.into());
            tree.set_value(&format!("{slot}/Latency"), 0.into());
            tree.set_value(&format!("{slot}/EffectInstance"), (if loaded { 41 } else { 0 }).into());
            let name = if loaded { "Stereo EQ" } else { "" };
            for (path, value, readonly) in [
                (format!("{strip}/NativeChainId"), chain, true),
                (format!("{slot}/PluginLoadId"), if loaded { load } else { "" }, true),
                (format!("{slot}/EffectName"), name, false),
            ] {
                let json = format!(r#"{{"type":"string","readonly":{readonly},"value":"{value}"}}"#);
                tree.set_property(&path, Property::from_json(&json.parse().unwrap()));
            }
            let server = MockEngine::start(tree, MockOptions::default()).unwrap();
            let mut m = EngineMixer::connect(server.endpoint(), true);
            m.select_panel_device(0);
            let deadline = Instant::now() + Duration::from_secs(10);
            let render = |m: &EngineMixer, query| {
                let mut ui = Ui::new(&assets);
                if let Some(first) = m.surface_inserts(3).first() {
                    catalog_menu(&mut ui, SLOT, AREA, m, 3, 0, chain_anchor(m, 3, first), query, 0, false);
                }
                ui
            };
            let query = if loaded { "" } else { "eq" };
            let ui = loop {
                m.pump();
                let ui = render(&m, query);
                if ui.hits.iter().any(|h| change_key(&h.id).is_some()) { break ui; }
                assert!(Instant::now() < deadline, "no enabled action {:?}", labels(&ui));
                std::thread::sleep(Duration::from_millis(5));
            };
            let changes: Vec<_> = ui.hits.iter().filter(|h| change_key(&h.id).is_some()).collect();
            assert_eq!(changes.len(), 1);
            let hit = changes[0];
            let choose = |ui: &Ui, query: &str, hit: &Hit| {
                let mut view = ViewState::default();
                view.input_menu = Some(action(&hit.id.strip, "input-menu 3 0"));
                let mut keyboard = Keyboard::default();
                keyboard.filter(&mut view, Some(query));
                keyboard.sync_menu(&mut view, &ui.hits);
                assert!(keyboard.key(&ui.hits, Enter, false).is_empty());
                let (x, y) = hit.rect.center();
                assert_eq!(guarded_at(&ui.hits, x, y), Some(&hit.id));
                keyboard.hover(&ui.hits, x, y);
                assert!(keyboard.key(&ui.hits, Enter, false).is_empty());
                keyboard.clear();
                keyboard.key(&ui.hits, ArrowUp, false);
                let press = keyboard.key(&ui.hits, Enter, false);
                assert_eq!(press, Interaction::default().pointer_down(&ui.hits, x, y, false));
                assert_eq!(press, [Action::Tap(hit.id.clone())]);
                (view, press, x, y)
            };
            if loaded {
                server.push("/NativeReplacementSupported", true);
                while m.store().value("/NativeReplacementSupported") != Some(&ua_engine::Value::Bool(true)) {
                    assert!(Instant::now() < deadline);
                    m.pump();
                    std::thread::sleep(Duration::from_millis(5));
                }
                let choices = render(&m, "");
                assert!(labels(&choices).contains(&"Replace  ·  REC prints FX"));
                let names: Vec<_> = choices.hits.iter().filter(|h| change_key(&h.id).is_some())
                    .map(|h| crate::drive::name(&h.id)).collect();
                assert_eq!(names, [format!("{slot}:replace(3,Other%20EQ)"), format!("{slot}:remove(3,Stereo%20EQ)")]);
                let filtered = render(&m, "other");
                let mut hits = filtered.hits.iter().filter(|h| change_key(&h.id).is_some());
                let replace = hits.next().unwrap();
                assert!(hits.next().is_none());
                let _ = choose(&filtered, "other", replace);
            }
            assert!(labels(&ui).contains(&if loaded { "Remove  ·  Stereo EQ" } else { "Add  ·  REC prints FX" }));
            let (mut view, press, x, y) = choose(&ui, query, hit);
            let key = change_key(&hit.id).unwrap();
            assert!(!m.surface_change_insert(2, 0, key));
            m.store_mut().set_writes_enabled(false);
            assert!(!m.surface_change_insert(3, 0, key));
            m.store_mut().set_writes_enabled(true);
            let mut stack = overlays(&assets, &m);
            let page = |pages: &mut Pages, m: &EngineMixer, view: &ViewState| {
                let mut ui = Ui::new(&assets);
                ui.hit(SLOT, chain_anchor(m, 3, &m.surface_inserts(3)[0]), HitKind::Tap);
                pages.build(&mut ui, m, view, AREA);
                ui
            };
            page(&mut stack.input_editor.pages, &m, &view);
            m.store_mut().apply([(format!("{strip}/RecordPreEffects"), true.into())]);
            assert!(stack.route_panel(&mut m, &mut view, &mut Keyboard::default(), &press[0]));
            let mon = page(&mut stack.input_editor.pages, &m, &view);
            assert!(labels(&mon).iter().any(|s| s.contains("State changed, try again")));
            if loaded { assert!(labels(&mon).contains(&"Replace  ·  MON only"), "{:?}", labels(&mon)); }
            let current = guarded_at(&mon.hits, x, y).unwrap();
            assert_ne!(current, &hit.id);
            let (path, replacement) = if loaded {
                (format!("{strip}/NativeChainId"), "cccccccccccccccccccccccccccccccc")
            } else { ("/plugins/7/Name".into(), "Another EQ") };
            if loaded {
                let mut next = server.current_tree();
                next.set_value(&path, replacement.into());
                next.set_value(&format!("{strip}/RecordPreEffects"), true.into());
                server.set_node(&strip, &next.node_json(&strip));
            }
            m.store_mut().apply([(path, replacement.into())]);
            assert!(!m.surface_change_insert(3, 0, change_key(current).unwrap()));
            assert!(server.raw_write_commands().is_empty());
            if loaded {
                // A token arriving ahead of its slot must never offer a
                // removal until both have been read in a single snapshot.
                assert!(guarded_at(&render(&m, query).hits, x, y).is_none());
                while m.surface_remove_key(3, 0).is_none() {
                    m.pump();
                    assert!(Instant::now() < deadline);
                    std::thread::sleep(Duration::from_millis(5));
                }
            }
            if !loaded { server.refuse(&format!("{slot}/EffectName"), replacement); }
            let fresh = render(&m, query);
            let command = Action::Tap(guarded_at(&fresh.hits, x, y).unwrap().clone());
            assert!(stack.route_panel(&mut m, &mut view, &mut Keyboard::default(), &command));
            let busy = render(&m, "");
            assert!(labels(&busy).iter().any(|s| s.contains("Changing insert")));
            assert!(busy.hits.iter().all(|h| change_key(&h.id).is_none()));
            view.input_menu = None;
            let closed = |m: &EngineMixer| {
                let mut ui = Ui::new(&assets);
                engine_chain(&mut ui, SLOT, m, &m.panel_surface().inputs[0]);
                Pages::default().build(&mut ui, m, &view, AREA);
                ui
            };
            let pending = closed(&m);
            assert_eq!(labels(&pending).len(), 2);
            assert_eq!(labels(&pending)[0], "Changing insert…");
            while server.raw_write_commands().is_empty() {
                assert!(Instant::now() < deadline);
                std::thread::sleep(Duration::from_millis(5));
            }
            let writes = server.raw_write_commands();
            assert_eq!(writes.len(), 1);
            let expected = if loaded { replacement } else { chain };
            assert!(writes[0].starts_with(&format!("set {slot}/EffectName/value?if_chain={expected}&func_id=")));
            assert!(writes[0].ends_with(if loaded { r#" """# } else { r#" "Another EQ""# }));
            if !loaded {
                // A retirement failure can follow a committed Add. The host
                // publishes the new name and REC policy on readback.
                let mut next = server.current_tree();
                next.set_value(&format!("{strip}/NativeChainId"), "cccccccccccccccccccccccccccccccc".into());
                next.set_value(&format!("{slot}/EffectName"), replacement.into());
                next.set_value(&format!("{slot}/EffectInstance"), 41.into());
                next.set_value(&format!("{slot}/PluginLoadId"), load.into());
                next.set_value(&format!("{slot}/Power"), true.into());
                server.set_node(strip, &next.node_json(strip));
                while m.store().insert_change_pending(m.surface_inserts(3)[0].slot) {
                    m.pump();
                    assert!(Instant::now() < deadline);
                    std::thread::sleep(Duration::from_millis(5));
                }
                let row = closed(&m);
                assert_eq!(labels(&row).len(), 2);
                assert!(labels(&row).contains(&"Unable to set value."));
                assert!(labels(&row).contains(&"FX  ·  Another EQ"), "{:?}", labels(&row));
                let mut slots = Ui::new(&assets);
                inspect_engine_chain(&mut slots, SLOT, AREA, &m, 3, false);
                assert!(labels(&slots).contains(&"Input 3  ·  FX settings  ·  REC selected"));
                assert!(labels(&slots).contains(&"Input change  ·  Unable to set value."));
                assert!(labels(&slots).contains(&"1   Another EQ"));
                // The change error takes priority over Edit on the card.
                assert!(labels(&slots).contains(&"Parameters  ›"));
                view.input_menu = Some(action(&hit.id.strip, "input-menu 3 1"));
                let other = page(&mut stack.input_editor.pages, &m, &view);
                assert!(labels(&other).contains(&"Empty  ·  Input change  ·  Unable to set value."));
                assert_eq!(server.raw_write_commands().len(), 1);
            }
        }
    }

    #[test]
    fn native_fx_card_shows_linked_policy_and_verified_power_without_writes() {
        use std::time::{Duration, Instant};
        use ua_engine::{MockEngine, MockOptions, Tree};

        let mut tree = Tree::new();
        tree.set_value("/NativePluginHosting", true.into());
        tree.set_value("/devices/3/DeviceTypeID", "Apollo x4".into());
        tree.set_value("/devices/3/DeviceOnline", true.into());
        for i in [2, 3] {
            let input = format!("/devices/3/inputs/{i}");
            tree.set_value(&format!("{input}/IOType"), "Mic".into());
            tree.set_value(&format!("{input}/preamps/0/Gain"), 12.0.into());
            tree.set_value(&format!("{input}/Stereo"), (i == 2).into());
            tree.set_value(&format!("{input}/Active"), true.into());
            tree.set_value(&format!("{input}/RecordPreEffects"), (i == 3).into());
        }
        let strip = "/devices/3/inputs/2";
        for (i, name) in ["Wide Écho @@@@Ж ".repeat(20), String::new(), "EQ".into()].into_iter().enumerate() {
            let base = format!("{strip}/effects/{i}");
            tree.set_value(&format!("{base}/EffectName"), name.into());
            tree.set_value(&format!("{base}/Power"), false.into());
            tree.set_value(&format!("{base}/Latency"), 0.into());
            tree.set_value(&format!("{base}/Status"), "".into());
            tree.set_value(&format!("{base}/EffectInstance"), (41 + i as u32).into());
        }
        let server = MockEngine::start(tree, MockOptions::default()).unwrap();
        let mut m = EngineMixer::connect(server.endpoint(), false);
        m.select_panel_device(3);
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            m.pump();
            if m.surface_inserts(3).iter().filter(|s| s.instance.is_some()).count() == 2 { break; }
            assert!(Instant::now() < deadline, "no live slots");
            std::thread::sleep(Duration::from_millis(5));
        }
        let assets = assets();
        let row = Rect::new(262., 406., 178., 32.);
        let render = |m: &EngineMixer, input| {
            let mut ui = Ui::new(&assets);
            let strip = m.panel_surface().inputs.iter().find(|s| s.index == input).unwrap();
            engine_chain(&mut ui, row, m, strip);
            assert_eq!(ui.hits.len(), 1);
            assert_eq!(ui.hit_rect(&chain_anchor(m, input, &m.surface_inserts(input)[0])), Some(row));
            let words = labels(&ui);
            assert_eq!(words.len(), 3, "{words:?}");
            assert!(words[1].starts_with("FX  ·  Wide"));
            assert_eq!(words[2], "+1");
            let boxes: Vec<_> = ui.list.items.iter().filter_map(|draw| {
                let Draw::Text { rect, style, .. } = draw else { return None };
                assert!(style.size >= 11.);
                Some(*rect)
            }).collect();
            assert_eq!(boxes[0], Rect::new(row.x + 6., row.y, 166., 16.));
            assert_eq!(boxes[1].max_x(), boxes[2].x);
            assert_eq!(boxes[2], Rect::new(row.max_x() - 34., row.y + 16., 28., 16.));
            words[0].to_owned()
        };
        for input in [2, 3] {
            assert_eq!(render(&m, input), "REC selected · Off 1,3");
        }
        m.store_mut().apply([(format!("{strip}/effects/0/Power"), true.into())]);
        assert_eq!(render(&m, 3), "REC selected · Off 3");
        m.store_mut().apply([(format!("{strip}/effects/2/Status"), "Unavailable".into())]);
        assert_eq!(render(&m, 3), "REC selected · FX unknown");
        m.store_mut().apply([(format!("{strip}/effects/0/Power"), false.into())]);
        assert_eq!(render(&m, 3), "REC selected · Off 1 · ? 3");
        m.store_mut().apply([(format!("{strip}/RecordPreEffects"), ua_engine::Value::Null)]);
        assert_eq!(render(&m, 3), "Policy unknown · Off 1 · ? 3");
        // A single named but unverified load leaves the entire row for the picker.
        m.store_mut().apply([(format!("{strip}/effects/0/EffectName"), "".into())]);
        let mut ui = Ui::new(&assets);
        engine_chain(&mut ui, row, &m, m.panel_surface().inputs.iter().find(|s| s.index == 3).unwrap());
        assert_eq!(labels(&ui), ["Policy unknown · FX unknown", "FX  ·  EQ"]);
        assert_eq!(ui.hit_rect(&chain_anchor(&m, 3, &m.surface_inserts(3)[0])), Some(row));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn ordinary_editor_follows_the_linked_leader_and_drops_stale_gestures() {
        use crate::overlay::{PointerEvent, Routed};
        use std::time::{Duration, Instant};
        use ua_engine::{MockEngine, MockOptions, Property, Tree};

        let mut tree = Tree::new();
        tree.set_value("/NativePluginHosting", true.into());
        tree.set_value("/devices/3/DeviceTypeID", "Apollo x4".into());
        tree.set_value("/devices/3/DeviceOnline", true.into());
        for i in [2, 3] {
            let input = format!("/devices/3/inputs/{i}");
            tree.set_value(&format!("{input}/IOType"), "Mic".into());
            tree.set_value(&format!("{input}/preamps/0/Gain"), 12.0.into());
            tree.set_value(&format!("{input}/Stereo"), (i == 2).into());
            tree.set_value(&format!("{input}/Active"), true.into());
        }
        let base = "/devices/3/inputs/2/effects/0";
        let other = "/devices/3/inputs/2/effects/1/EffectName";
        tree.set_value(other, "".into());
        tree.set_value(&format!("{base}/EffectName"), "Compressor".into());
        tree.set_value(&format!("{base}/Power"), true.into());
        tree.set_value(&format!("{base}/Latency"), 24.0.into());
        tree.set_value(&format!("{base}/Status"), "".into());
        tree.set_value(&format!("{base}/EffectInstance"), 41.0.into());
        tree.set_property(&format!("{base}/PluginLoadId"), Property::from_json(
            &r#"{"type":"string","readonly":true,"value":"0123456789abcdef0123456789abcdef"}"#.parse().unwrap()));
        tree.set_value(&format!("{base}/parameters/4/Name"), "Drive".into());
        tree.set_property(&format!("{base}/parameters/4/NormalizedValue"), Property::from_json(
            &r#"{"type":"float","value":0.4}"#.parse().unwrap()));

        let server = MockEngine::start(tree, MockOptions::default()).unwrap();
        let mut m = EngineMixer::connect(server.endpoint(), true);
        m.select_panel_device(3);
        let deadline = Instant::now() + Duration::from_secs(10);
        let assets = assets();
        let mut stack = overlays(&assets, &m);
        let mut view = ViewState::default();
        let menu = action("/devices/3/inputs/3", "input-menu 3 chain");
        let hit = loop {
            m.pump();
            let mut ui = Ui::new(&assets);
            inspect_engine_chain(&mut ui, SLOT, AREA, &m, 3, false);
            if let Some(h) = ui.hits.iter().find(|h| inspect_hit(&h.id).is_some()) {
                let browse = ui.hits.iter().find(|h| picker(&h.id) == Some((3, Picker::Slot(0)))).unwrap();
                assert!(browse.rect.max_x() <= h.rect.x);
                break h.id.clone();
            }
            assert!(Instant::now() < deadline, "no live slot");
            std::thread::sleep(Duration::from_millis(5));
        };
        assert_eq!(&*hit.strip, base);
        let card = |m: &EngineMixer| {
            let mut ui = Ui::new(&assets);
            let strip = m.panel_surface().inputs.iter().find(|s| s.index == 3).unwrap();
            engine_chain(&mut ui, SLOT, m, strip);
            ui
        };
        let row = card(&m);
        assert_eq!(labels(&row), ["Policy unknown", "FX  ·  Compressor", "Edit"]);
        assert_eq!(row.hits.len(), 2);
        let (chain, edit) = (&row.hits[0], &row.hits[1]);
        assert_eq!(picker(&chain.id), Some((3, Picker::Chain)));
        assert!(crate::panel::PendingTargets::guarded(&chain.id));
        assert!(!crate::panel::PendingTargets::guarded(&action("desktop", "input-menu 3 chain")));
        assert!(chain.rect.max_x() <= edit.rect.x && edit.rect.max_x() <= SLOT.max_x());
        let (ex, ey) = edit.rect.center();
        assert_eq!(guarded_at(&row.hits, ex, ey), Some(&edit.id));
        let direct = Action::Tap(edit.id.clone());
        let open = Action::Tap(hit);
        assert_ne!(direct, open);
        let mut kb = Keyboard::default();
        kb.key(&row.hits, NamedKey::Tab, true);
        assert_eq!(kb.key(&row.hits, NamedKey::Enter, false), [direct.clone()]);
        // Opening an editor must not leave the focus ring on an expired
        // target when the modal closes or a different load takes its place.
        kb.sync_menu(&mut view, &[]);
        let mut focus = rack::DrawList::default();
        kb.draw(&row.hits, &mut focus);
        assert!(focus.items.is_empty());
        assert!(kb.key(&row.hits, NamedKey::Enter, false).is_empty());
        assert_eq!(Interaction::default().pointer_down(&row.hits, ex, ey, false), [direct.clone()]);
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &open));
        assert!(!stack.modal(), "Parameters still requires the chain picker");
        view.input_menu = Some(menu.clone());
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &direct));
        assert!(!stack.modal() && view.input_menu.is_some());
        view.input_menu = None;

        // Publish the change at the peer. Opening pumps incoming responses
        // and must see the same power/slot state as a real subscription.
        let publish = |m: &mut EngineMixer, path: &str, value: ua_engine::Value| {
            server.push(path, value.clone());
            while m.store().value(path) != Some(&value) {
                m.pump();
                assert!(Instant::now() < deadline, "no update for {path}");
                std::thread::sleep(Duration::from_millis(5));
            }
        };
        // The original load remains inspectable when another name arrives,
        // but the single-load shortcut is no longer on the card.
        publish(&mut m, other, "EQ".into());
        let two = card(&m);
        assert_eq!(two.hit_rect(&chain.id), Some(SLOT));
        assert!(guarded_at(&two.hits, ex, ey).is_none());
        let mut pending = crate::panel::PendingTargets::default();
        pending.rebuilt(&row.hits, &two.hits);
        assert!(pending.blocks_action(&Action::Tap(chain.id.clone())));
        pending.presented();
        assert!(!pending.blocks_action(&Action::Tap(chain.id.clone())));
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &direct));
        assert!(!stack.modal());
        publish(&mut m, other, "".into());

        // A bypassed native instance retains its identity but has no
        // parameter editor until the engine reports it as powered.
        publish(&mut m, &format!("{base}/Power"), false.into());
        let mut off = Ui::new(&assets);
        inspect_engine_chain(&mut off, SLOT, AREA, &m, 3, false);
        assert!(labels(&off).contains(&"Power off"));
        assert!(off.hits.iter().all(|h| inspect_hit(&h.id).is_none()));
        assert_eq!(card(&m).hit_rect(&chain.id), Some(SLOT));
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &direct));
        assert!(!stack.modal());
        publish(&mut m, &format!("{base}/Power"), true.into());
        view.input_menu = Some(menu.clone());
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &open));
        assert!(view.input_menu.is_none() && stack.modal());
        assert_eq!(stack.pointer(PointerEvent::Down { x: 1., y: 1., double: true }, &mut m), Routed::Consumed);
        assert!(stack.modal(), "the second press before the first frame closed the editor");
        let (x, y) = loop {
            m.pump();
            stack.sync(&mut m);
            let mut ui = Ui::new(&assets);
            stack.build(&mut ui, AREA);
            if let Some(h) = stack.top_hits().iter().find(|h| h.id.control == Control::PluginParam(4)) {
                assert!(labels(&ui).contains(&"Drive"));
                assert_eq!(stack.top_hits().len(), 2); // Only Drive and Close.
                break h.rect.center();
            }
            assert!(Instant::now() < deadline, "no editable control");
            std::thread::sleep(Duration::from_millis(5));
        };
        m.store_mut().set_writes_enabled(false);
        stack.sync(&mut m);
        let mut ui = Ui::new(&assets);
        stack.build(&mut ui, AREA);
        assert!(labels(&ui).contains(&"Read only"));
        assert_eq!(stack.top_hits().len(), 1);
        let (cx, cy) = stack.top_hits()[0].rect.center();
        m.store_mut().set_writes_enabled(true);
        // Close still works if the write gate or the readback has changed
        // between the displayed frame and dispatch.
        m.store_mut().apply([(format!("{base}/parameters/4/NormalizedValue"), 0.6.into())]);
        assert_eq!(stack.pointer(PointerEvent::Down { x: cx, y: cy, double: false }, &mut m), Routed::Changed);
        assert!(!stack.modal());
        assert_eq!(m.store().retained_subscriptions().count(), 0);

        // Reusing the name and instance must not transfer a Tab or click.
        kb.key(&row.hits, NamedKey::Tab, false);
        kb.key(&row.hits, NamedKey::Tab, false);
        let replacement = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        let mut next = server.current_tree();
        next.set_value(&format!("{base}/PluginLoadId"), replacement.into());
        server.set_node(base, &next.node_json(base));
        assert!(m.store_mut().refresh(base));
        while m.store().native_plugin_load(&ua_engine::InsertPaths::from_slot(base)) != Some(replacement) {
            m.pump();
            assert!(Instant::now() < deadline, "no replacement load");
            std::thread::sleep(Duration::from_millis(5));
        }
        let changed = card(&m);
        let current = guarded_at(&changed.hits, ex, ey).unwrap();
        assert_ne!(current, &edit.id);
        pending.rebuilt(&row.hits, &changed.hits);
        assert!(pending.blocks_action(&Action::Tap(current.clone())));
        pending.presented();
        assert!(!pending.blocks_action(&Action::Tap(current.clone())));
        assert!(kb.key(&changed.hits, NamedKey::Enter, false).is_empty());
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &direct));
        assert!(!stack.modal());
        let direct = Action::Tap(current.clone());
        let open = Action::Tap(action(base, inspect_hit(current).unwrap().0));
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &direct));
        assert!(stack.modal() && server.raw_write_commands().is_empty());
        stack.sync(&mut m);
        stack.build(&mut Ui::new(&assets), AREA);
        // A double-click opening the editor must not start a new gesture.
        assert_eq!(stack.pointer(PointerEvent::Down { x, y, double: true }, &mut m), Routed::Consumed);
        stack.pointer(PointerEvent::Move { x, y: y - 10., fine: false }, &mut m);
        stack.pointer(PointerEvent::Up { x, y: y - 10. }, &mut m);
        assert_eq!(m.store().pending_plugin_value(&ua_engine::InsertPaths::from_slot(base),
            replacement, 4), None);
        assert_eq!(stack.pointer(PointerEvent::Down { x, y, double: false }, &mut m), Routed::Changed);
        // Unlink between down and motion, before the next frame.
        m.store_mut().apply([("/devices/3/inputs/2/Stereo".into(), false.into())]);
        assert_eq!(stack.pointer(PointerEvent::Move { x, y: y - 25., fine: false }, &mut m), Routed::Changed);
        assert!(!stack.modal());
        assert_eq!(m.store().retained_subscriptions().count(), 0);
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &direct));
        assert!(!stack.modal());
        view.input_menu = Some(menu);
        assert!(stack.route_panel(&mut m, &mut view, &mut kb, &open));
        assert!(!stack.modal());
        assert!(server.write_commands().is_empty());
    }

    #[test]
    fn every_title_has_disjoint_reachable_actions_even_on_small_pages() {
        let assets = assets();
        let routes = (0..34).flat_map(|i| ["mon", "rec"].map(|mode| {
            (format!("fx{i}-{mode}"), format!("Teletronix LA-2A Legacy {i} · {}", mode.to_uppercase()))
        })).collect::<Vec<_>>();
        let mut fx = insert();
        fx.choices = routes.iter().map(|(key, name)| (key.as_str(), name.as_str())).collect();
        fx.slots = Some(vec![engine_model::InputSlot { active: "fx0-mon", bypassed: false, editor: None }]);
        let anchor = action(ANCHOR, "input-menu 1 0");
        for area in [AREA, Rect::new(75., 58., 308., 245.)] {
            let mut pages = Pages { anchor: Some(anchor.clone()), ..Pages::default() };
            let mut seen = std::collections::HashSet::new();
            let mut keyboard = Keyboard::default();
            for page in 0..34 {
                assert_eq!(pages.page, page);
                let mut ui = Ui::new(&assets);
                menu(&mut ui, SLOT, area, REV, 1, &fx, Picker::Slot(0), "", pages.page);
                assert!(keyboard.key(&ui.hits, NamedKey::Enter, false).is_empty());
                let mut next = None;
                for hit in &ui.hits[2..] {
                    let r = hit.rect;
                    assert!(r.x >= area.x && r.max_x() <= area.max_x());
                    assert!(r.y >= area.y && r.max_y() <= area.max_y());
                    assert!(r.h >= 22.);
                    let (x, y) = r.center();
                    let tap = Action::Tap(hit.id.clone());
                    let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                    assert_eq!(click, [tap.clone()]);
                    keyboard.key(&ui.hits, NamedKey::Tab, false);
                    if hit.id == action(REV, &format!("input-page {}", page + 1)) {
                        next = Some(tap);
                        break;
                    }
                    seen.insert(hit.id.clone());
                }
                let Some(next) = next else { break };
                let enter = keyboard.key(&ui.hits, NamedKey::Enter, false);
                assert_eq!(enter, [next]);
                assert!(pages.route(Some(&anchor), &enter[0]));
            }
            for i in 0..34 {
                assert!(seen.contains(&action(REV, &format!("input-fx 1 0 insert-fx{i}-mon"))));
                assert_eq!(seen.contains(&action(REV, &format!("input-fx 1 0 fx{i}-mon"))), i != 0);
            }
            let mut filtered = Ui::new(&assets);
            menu(&mut filtered, SLOT, area, REV, 1, &fx, Picker::Slot(0), "legacy 33", 0);
            assert_eq!(filtered.hits.len(), 4);
            assert!(filtered.hit_rect(&action(REV, "input-fx 1 0 fx33-mon")).is_some());
        }
    }

    #[test]
    fn stack_has_distinct_keyboard_targets_and_search_never_selects_a_destructive_action() {
        use engine_model::InputSlot;
        let assets = assets();
        let mut ui = Ui::new(&assets);
        let mut fx = insert();
        fx.mode = Some("rec");
        fx.saved = Some("rec");
        fx.slots = Some(vec![
            InputSlot { active: "1176-rec", bypassed: true, editor: None },
            InputSlot { active: "neve88-rec", bypassed: false, editor: None },
        ]);
        let start = Rect::new(SLOT.x, 344., 178., 24.);
        slot(&mut ui, start, REV, ANCHOR, 1, &fx);
        assert!(ui.list.items.iter().any(|d| matches!(d, Draw::Fill { color, .. } if *color == MUTE_FILL)));
        let mut keyboard = Keyboard::default();
        for id in [
            action(ANCHOR, "input-menu 1 chain"), action(REV, "input-fx 1 mode-mon"),
            action(REV, "input-fx 1 0 resume"), action(ANCHOR, "input-menu 1 0"),
            action(REV, "input-fx 1 1 bypass"), action(ANCHOR, "input-menu 1 1"),
            action(ANCHOR, "input-menu 1 2"),
        ] {
            keyboard.key(&ui.hits, NamedKey::Tab, false);
            let (x, y) = ui.hit_rect(&id).unwrap().center();
            let press = Interaction::default().pointer_down(&ui.hits, x, y, false);
            assert_eq!(keyboard.key(&ui.hits, NamedKey::Enter, false), press);
            assert_eq!(press, [Action::Tap(id)]);
        }
        let has = |ui: &Ui, cmd: &str| ui.hit_rect(&action(REV, &format!("input-fx 1 {cmd}"))).is_some();
        menu(&mut ui, start, AREA, REV, 1, &fx, Picker::Slot(1), "", 0);
        for cmd in ["1 move-0", "1 off", "1 1176-rec", "1 insert-neve88-rec"] {
            assert!(has(&ui, cmd));
        }
        assert!(!has(&ui, "1 neve88-rec"));
        let (x, y) = ui.hit_rect(&action(REV, "input-fx 1 1 off")).unwrap().center();
        assert!(keyboard.hover(&ui.hits, x, y));
        assert!(keyboard.key(&ui.hits, NamedKey::Enter, false).is_empty());
        menu(&mut ui, start, AREA, REV, 1, &fx, Picker::Slot(1), "Unknown", 0);
        assert_eq!(ui.hits.len(), 2);
        menu(&mut ui, start, AREA, REV, 1, &fx, Picker::Slot(2), "legacy neve", 0);
        assert_eq!(ui.hits.len(), 3);
        assert!(has(&ui, "2 neve88legacy-rec"));
        menu(&mut ui, start, AREA, REV, 1, &fx, Picker::Chain, "", 0);
        assert!(has(&ui, "save") && has(&ui, "recall") && has(&ui, "recall-rec"));
        let rec = action(REV, "input-fx 1 recall-rec");
        let (x, y) = ui.hit_rect(&rec).unwrap().center();
        assert!(keyboard.hover(&ui.hits, x, y));
        assert!(keyboard.key(&ui.hits, NamedKey::Enter, false).is_empty());
        keyboard.key(&ui.hits, NamedKey::Tab, true);
        assert_eq!(keyboard.key(&ui.hits, NamedKey::Enter, false), [Action::Tap(action(REV, "input-fx 1 recall"))]);
        keyboard.key(&ui.hits, NamedKey::Tab, true);
        assert_eq!(keyboard.key(&ui.hits, NamedKey::Enter, false), [Action::Tap(rec)]);
        fx.saved = Some("mon");
        fx.incomplete = true;
        let mut chain_ui = Ui::new(&assets);
        menu(&mut chain_ui, start, AREA, REV, 1, &fx, Picker::Chain, "", 0);
        assert!(has(&chain_ui, "restore") && has(&chain_ui, "recall"));
        assert!(!has(&chain_ui, "save") && !has(&chain_ui, "recall-rec"));
        let mut view = ViewState::default();
        view.route(Action::Tap(action(ANCHOR, "input-menu 1 chain")), &PreviewMixer::default());
        keyboard.sync_menu(&mut view, &chain_ui.hits);
        assert!(!keyboard.filter(&mut view, Some("1176")));
        assert!(!keyboard.filter(&mut view, None));
        assert!(view.input_filter.is_empty());
        assert!(!labels(&chain_ui).contains(&"Search plug-ins…"));
        assert!(keyboard.key(&chain_ui.hits, NamedKey::Enter, false).is_empty());
        keyboard.key(&chain_ui.hits, NamedKey::ArrowDown, false);
        assert_eq!(keyboard.key(&chain_ui.hits, NamedKey::Enter, false), [Action::Tap(action(REV, "input-fx 1 restore"))]);
        fx.saved = None;
        fx.incomplete = false;
        fx.slots = Some(vec![InputSlot { active: "1176-rec", bypassed: true, editor: None }; 4]);
        let mut full = Ui::new(&assets);
        slot(&mut full, start, REV, ANCHOR, 1, &fx);
        assert!(!labels(&full).contains(&"+  Add plug-in"));
        assert!(!full.list.items.iter().any(|d| matches!(d, Draw::Fill { color, .. } if *color == MUTE_FILL)));
        assert!(full.hits.iter().all(|h| h.rect.max_y() < 453.));
        menu(&mut full, start, AREA, REV, 1, &fx, Picker::Slot(3), "", 0);
        assert!(!has(&full, "3 insert-neve88-rec"));
        assert!(has(&full, "3 move-0"));
    }

    #[test]
    fn slot_search_requires_explicit_navigation_or_click_to_insert_before() {
        use engine_model::InputSlot;
        use NamedKey::*;

        let assets = assets();
        let mut view = ViewState::default();
        let model = PreviewMixer::default();
        let mut keyboard = Keyboard::default();
        let mut fx = insert();
        fx.slots = Some(vec![InputSlot { active: "1176-mon", bypassed: false, editor: None }]);
        let build = |fx: &InputFx<'_>, kind, query: &str| {
            let mut ui = Ui::new(&assets);
            menu(&mut ui, SLOT, AREA, REV, 1, fx, kind, query, 0);
            ui
        };
        view.route(Action::Tap(action(ANCHOR, "input-menu 1 0")), &model);
        let before = action(REV, "input-fx 1 0 insert-1176-mon");
        assert!(keyboard.filter(&mut view, Some("1176")));
        let ui = build(&fx, Picker::Slot(0), &view.input_filter);
        keyboard.sync_menu(&mut view, &ui.hits);
        assert!(keyboard.key(&ui.hits, Enter, false).is_empty());

        let (x, y) = ui.hit_rect(&before).unwrap().center();
        assert_eq!(Interaction::default().pointer_down(&ui.hits, x, y, false), [Action::Tap(before.clone())]);
        keyboard.hover(&ui.hits, x, y);
        assert!(keyboard.key(&ui.hits, Enter, false).is_empty());
        for key in [Tab, ArrowDown, ArrowUp] {
            keyboard.filter(&mut view, None);
            keyboard.filter(&mut view, Some("6"));
            keyboard.key(&ui.hits, key, false);
            assert_eq!(keyboard.key(&ui.hits, Enter, false), [Action::Tap(before.clone())]);
        }
        keyboard.key(&ui.hits, Tab, false);
        fx.slots.as_mut().unwrap()[0].active = "neve88-mon";
        let changed = build(&fx, Picker::Slot(0), &view.input_filter);
        keyboard.sync_menu(&mut view, &changed.hits);
        assert!(keyboard.key(&changed.hits, Enter, false).is_empty());

        view.input_filter.clear();
        keyboard.filter(&mut view, Some("legacy"));
        let wide = build(&fx, Picker::Slot(0), &view.input_filter);
        assert!(keyboard.key(&wide.hits, Enter, false).is_empty());
        let (x, y) = wide.hit_rect(&action(REV, "input-fx 1 0 1176-mon")).unwrap().center();
        keyboard.hover(&wide.hits, x, y);
        assert!(keyboard.key(&wide.hits, Enter, false).is_empty());
        let mut marks = rack::DrawList::default();
        keyboard.draw(&wide.hits, &mut marks);
        assert_eq!(marks.len(), 1);

        let mut full = insert();
        full.slots = Some(vec![engine_model::InputSlot { active: "1176-mon", bypassed: false, editor: None }; 4]);
        let ambiguous = build(&full, Picker::Slot(0), &view.input_filter);
        assert_eq!(ambiguous.hits.len(), 3);
        keyboard.filter(&mut view, Some(" "));
        assert!(keyboard.key(&ambiguous.hits, Enter, false).is_empty());

        view.input_filter.clear();
        keyboard.filter(&mut view, Some("Neve 88RS"));
        let ambiguous = build(&fx, Picker::Slot(1), &view.input_filter);
        assert!(keyboard.key(&ambiguous.hits, Enter, false).is_empty());
        assert_eq!(view.input_filter, "Neve 88RS");
        keyboard.key(&ambiguous.hits, Tab, false);
        assert_eq!(keyboard.key(&ambiguous.hits, Enter, false), [Action::Tap(action(REV, "input-fx 1 1 neve88-mon"))]);

        view.input_filter.clear();
        keyboard.filter(&mut view, Some("neve 88rs legacy"));
        let ui = build(&fx, Picker::Slot(0), &view.input_filter);
        assert_eq!(keyboard.key(&ui.hits, Enter, false), [Action::Tap(action(REV, "input-fx 1 0 neve88legacy-mon"))]);

        view.route(Action::Tap(action(ANCHOR, "input-menu 1 1")), &model);
        keyboard.filter(&mut view, Some("1176"));
        let ui = build(&fx, Picker::Slot(1), &view.input_filter);
        assert_eq!(keyboard.key(&ui.hits, Enter, false), [Action::Tap(action(REV, "input-fx 1 1 1176-mon"))]);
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
        menu(&mut ui, SLOT, AREA, REV, 1, &fx, Picker::Single, "", 0);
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
            menu(&mut ui, SLOT, AREA, REV, 1, &fx, Picker::Single, text, 0);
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
        assert!(keyboard.key(&none.hits, NamedKey::Enter, false).is_empty());
        assert_eq!(view.input_filter, "88rS LegX");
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
        assert!(keyboard.key(&full.hits, NamedKey::Enter, false).is_empty());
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
            menu(&mut ui, SLOT, area, REV, 1, &fx, Picker::Single, "", 0);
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
    fn knob_writes_keep_both_fx_strips_identical_without_authorising_another_edit() {
        let assets = assets();
        for chain in [false, true] {
            for active in [Some("1176-mon"), None] {
                let mut fx = InputFx { active, ..insert() };
                if chain {
                    fx.slots = Some(active.into_iter().map(|active| {
                        engine_model::InputSlot { active, bypassed: false, editor: None }
                    }).collect());
                }
                let paint = |fx: &InputFx| {
                    let mut ui = Ui::new(&assets);
                    slot(&mut ui, SLOT, REV, ANCHOR, 0, fx);
                    let pick = if chain { Picker::Slot(0) } else { Picker::Single };
                    menu(&mut ui, SLOT, AREA, REV, 0, fx, pick, "", 0);
                    let commands = ui.hits.iter().filter(|h| matches!(
                        &h.id.control, Control::Desktop(c) if c.starts_with("input-fx ")
                    )).count();
                    (ui.list.items, commands)
                };
                let (idle, commands) = paint(&fx);
                assert!(commands > 0);
                fx.adjusting = true;
                let (pending, commands) = paint(&fx);
                assert_eq!(commands, 0);
                assert_eq!(idle, pending);
                fx.adjusting = false;
                assert_eq!(idle, paint(&fx).0);
            }
        }
    }

    #[test]
    fn interrupted_monitored_replacement_keeps_the_warning_and_actual_route() {
        let assets = assets();
        for slots in [None, Some(vec![])] {
            let mut fx = InputFx {
                slots, mode: Some("rec"), state: InputFxState::Declined,
                reason: Some("Recording dry · check input mute"),
                alert: Some(("DSP capacity exceeded", "Direct silent · Record dry")), ..insert()
            };
            let mut ui = Ui::new(&assets);
            slot(&mut ui, SLOT, REV, ANCHOR, 1, &fx);
            assert!(labels(&ui).contains(&"Recording dry · check input mute"));
            assert!(labels(&ui).contains(&"Direct silent · Record dry"));
            fx.state = InputFxState::Idle;
            fx.reason = None;
            let mut ui = Ui::new(&assets);
            slot(&mut ui, SLOT, REV, ANCHOR, 1, &fx);
            assert!(labels(&ui).contains(&"DSP capacity exceeded"));
            fx.alert = Some(("Plug-in deactivated", "Direct silent · Record dry"));
            fx.placement_reason = Some("Unlink inputs first");
            let mut ui = Ui::new(&assets);
            slot(&mut ui, SLOT, REV, ANCHOR, 1, &fx);
            assert!(labels(&ui).contains(&"Unlink inputs first"));
        }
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
                menu(&mut ui, SLOT, AREA, REV, 1, &fx, Picker::Single, "", 0);
                assert_eq!(labels(&ui).contains(&"✓"), confirmed && active.is_some());
                assert_eq!(ui.hits.len(), 2);
                assert!(dismiss(&ui.hits[0]));
            }
        }
    }
}
