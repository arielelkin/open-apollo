//! Front-panel view for the mixer and the local observer. Uses the same window, fonts,
//! mixer model and headless driver as the full Console, with no artwork.
use std::sync::Arc;

use engine_model::{EngineMixer, PanelControl, PanelOutput, PanelSurface};
use houston::{Appearance, ImageCache, Rect, Resources, Rgba};
use rack::{Align, Assets, HitKind, MixerModel, Ui, ViewState, WindowLayout};
use ua_engine::{InputStrip, MeterReading, tapers};
#[cfg(test)]
use ua_engine::Value;

use crate::overlay::{OverlayStack, PlaceholderHook};
mod cache;
mod desktop;
pub(crate) mod inserts;
mod keyboard;
mod knob;
mod meters;
mod outputs;
pub(crate) use cache::{PanelBase, PanelCache};
pub use keyboard::Keyboard;
pub use meters::Meters;

const WIDTH: f32 = 960.0;
const HEIGHT: f32 = 508.0;
const SUPERVISED_HEIGHT: f32 = 570.0;
const BASE: Rgba = Rgba::rgb8(17, 22, 28);
const CARD: Rgba = Rgba::rgb8(29, 36, 44);
const LINE: Rgba = Rgba::rgb8(54, 65, 77);
const SELECTED: Rgba = Rgba::rgb8(98, 98, 98);
const TEXT: Rgba = Rgba::rgb8(238, 242, 245);
const DIM: Rgba = Rgba::rgb8(160, 176, 190);
const GREEN: Rgba = Rgba::rgb8(97, 227, 181);
const AMBER: Rgba = Rgba::rgb8(255, 202, 109);
const RED: Rgba = Rgba::rgb8(255, 123, 123);
const MUTE_FILL: Rgba = Rgba::rgb8(194, 45, 62);

pub fn assets() -> Assets {
    // No installation is probed, even for headless frames.
    let resources = Resources { root: "/nonexistent/uaconsole-panel".into(), console_version: None };
    let images = Arc::new(ImageCache::new(resources.clone()));
    Assets::from_parts(resources, Appearance::default(), images)
}

pub fn observer(model: &dyn MixerModel) -> Option<&EngineMixer> {
    model.as_any()?.downcast_ref::<EngineMixer>().filter(|m| m.uses_panel())
}

/// Drop all unsent positions. This never undoes a submitted movement.
pub fn cancel_drag(model: &mut dyn MixerModel, interaction: &mut rack::Interaction) -> bool {
    let panel = model.as_any_mut().and_then(|m| m.downcast_mut::<EngineMixer>());
    let Some(panel) = panel.filter(|m| m.uses_panel() || m.uses_local_controls()) else { return false };
    let dragging = interaction.is_dragging();
    if dragging { interaction.pointer_up(); }
    panel.cancel_surface_drag() || dragging
}

pub fn overlays(assets: &Assets, model: &dyn MixerModel) -> OverlayStack {
    if let Some(mixer) = observer(model) {
        if mixer.panel_only() { return OverlayStack::new(Box::new(PlaceholderHook)); }
        // No spec, installation, web component or preference discovery.
        OverlayStack::new(Box::new(crate::plugin::PluginUiHook::default()))
    } else {
        OverlayStack::new(Box::new(crate::plugin::PluginUiHook::new(&assets.images)))
    }
}

const INPUT_WIDTH: f32 = 220.0;
const OUTPUT_WIDTH: f32 = 232.0;

fn output_width(panel: &PanelSurface) -> f32 {
    // A control room spans two columns to fit its row of switches.
    let switches = panel.outputs.iter().filter(|o| o.report.has_switches()).count();
    let rows = switches.max(usize::from(panel.talkback || panel.alt));
    panel.outputs.len().max(2 * rows) as f32 * OUTPUT_WIDTH
}

fn body_width(panel: &PanelSurface) -> f32 {
    panel.inputs.len() as f32 * INPUT_WIDTH + output_width(panel)
}

pub fn layout(panel: &PanelSurface, desktop: bool) -> WindowLayout {
    let mut l = WindowLayout::new(&ViewState::default(), 0, 0);
    l.width = WIDTH.max(body_width(panel) + 56.0);
    l.height = if desktop { HEIGHT } else { SUPERVISED_HEIGHT };
    l
}

fn input_cards(panel: &PanelSurface, desktop: bool) -> impl Iterator<Item = (&InputStrip, Rect)> {
    let left = (layout(panel, desktop).width - body_width(panel)) * 0.5;
    panel.inputs.iter().enumerate().map(move |(column, strip)| {
        (strip, Rect::new(left + column as f32 * INPUT_WIDTH, 78.0, 206.0, 406.0))
    })
}

/// Only the supervised observer needs the extra row of session controls.
pub fn interactive(mixer: &EngineMixer) -> bool {
    !mixer.panel_only() || mixer.desktop().is_some()
}

fn live(mixer: &EngineMixer) -> bool {
    // A listener on the local port alone does not identify this session.
    mixer.desktop().is_none_or(|s| matches!(s.phase(),
        "observer" | "ready" | "select" | "finish" | "interrupt" | "stopping"))
        && mixer.surface_ready()
}

fn stock_device(mixer: &EngineMixer) -> Option<usize> {
    mixer.surface_device().filter(|&device| !mixer.store().tree().is_panel(device))
}

pub fn input_at(model: &dyn MixerModel, x: f32, y: f32) -> Option<usize> {
    let mixer = observer(model)?;
    if !interactive(mixer) || !live(mixer) { return None; }
    card_at(mixer.panel_surface(), x, y)
}

/// Bind 48V to the hit that was visible before a pending frame rebuild.
pub fn phantom_at(hits: &[rack::Hit], x: f32, y: f32) -> Option<&rack::ControlId> {
    let hit = hits.iter().rev().find(|h| h.rect.contains(x, y))?;
    matches!(PanelControl::from_surface_id(&hit.id), Some(PanelControl::Phantom(_))).then_some(&hit.id)
}

// Only these managed switches retain a visual Tab stop across grant changes.
// 48V always requires fresh focus, and stock and peer hits use surface IDs.
fn managed_switch(id: &rack::ControlId) -> Option<PanelControl> {
    use PanelControl::{Link, MicLine, MicPad};
    PanelControl::from_id(id).filter(|kind| matches!(kind, MicLine(_) | MicPad(_) | Link(_)))
}

// A pump can rebuild hits before the window has presented their new labels.
// In particular MON and REC can occupy exactly the same button.
#[derive(Default)]
pub(super) struct PendingTargets(bool);

impl PendingTargets {
    pub(super) fn guarded(id: &rack::ControlId) -> bool {
        inserts::changes_chain(id)
            || inserts::inspect_hit(id).is_some()
            || (id.strip.starts_with("engine-fx ") && matches!(inserts::picker(id), Some((_, inserts::Picker::Chain))))
            || PanelControl::is_peer_hit(id)
            || managed_switch(id).is_some()
            || matches!(PanelControl::from_surface_id(id), Some(PanelControl::Phantom(_) | PanelControl::Link(_)))
    }

    pub fn rebuilt(&mut self, before: &[rack::Hit], after: &[rack::Hit]) {
        let guard = |h: &&rack::Hit| Self::guarded(&h.id);
        self.0 |= before.iter().filter(guard).ne(after.iter().filter(guard));
    }

    pub fn needs_draw(&self) -> bool { self.0 }
    pub fn blocks(&self, id: &rack::ControlId) -> bool { self.0 && Self::guarded(id) }
    pub fn blocks_action(&self, action: &rack::Action) -> bool {
        // A redraw can change other bindings before the mouse is released.
        // Set and End never start a peer gesture. The model accepts them
        // only for the turn it already captured, with exactly the same ID.
        self.blocks(action.id()) && !(PanelControl::is_peer_hit(action.id())
            && matches!(action, rack::Action::Set(..) | rack::Action::GestureEnd(_)))
    }

    pub fn presented(&mut self) { self.0 = false; }
}

fn card_at(panel: &PanelSurface, x: f32, y: f32) -> Option<usize> {
    input_cards(panel, true).find_map(|(strip, rect)| rect.contains(x, y).then_some(strip.index))
}

fn label(ui: &mut Ui, r: Rect, text: &str, size: f32, color: Rgba, align: Align) {
    let style = Ui::plain_style("DejaVu Sans", size, size >= 19.0 || size <= 12.0, color);
    ui.text(text, style, r, align);
}

fn meter(ui: &mut Ui, area: Rect, sample: Option<MeterReading>) {
    let Rect { x, y, w, h } = area;
    let r = sample.unwrap_or_default();
    let text = if sample.is_none() {
        "N/A".to_owned()
    } else if r.clip {
        "CLIP".to_owned()
    } else if r.level_db > MeterReading::FLOOR {
        format!("{:.1}", r.level_db)
    } else {
        "—".to_owned()
    };
    let n = ((w - 58.0) / 5.0).floor() as i32;
    for i in 0..n {
        let db = -60.0 + 60.0 * (i + 1) as f32 / n as f32;
        let color = if db > -1.0 { RED } else if db > -12.0 { AMBER } else { GREEN };
        let lit = r.level_db >= db || (r.peak_db >= db && r.peak_db < db + 60.0 / n as f32);
        ui.fill(Rect::new(x + 5.0 * i as f32, y + 3.0, 3.0, h - 6.0), if lit { color } else { LINE });
    }
    label(ui, Rect::new(x + w - 56.0, y, 56.0, h), &text, 14.0,
          if r.clip { RED } else { TEXT }, Align::Right);
}

use rack::model::SwitchBinding as Button;

fn muted_label(button: &Button, mixer: &EngineMixer, mute_only: bool) -> &'static str {
    if mute_only || (button.id.is_none() && stock_device(mixer).is_some()) { "MUTED" } else { "UNMUTE" }
}

// Keep the full row as the pointer and keyboard target, including any
// caption to the left. Only a confirmed state can name the next action.
fn mute_button(ui: &mut Ui, row: Rect, caption_width: f32, muted: Option<bool>,
               Button { id, available }: Button, muted_label: &str) {
    let button = row.inset(caption_width, 0.0, 0.0, 0.0);
    let Some(muted) = muted else {
        label(ui, button, "—", 12.0, DIM, Align::Center);
        return;
    };
    let (title, fill, text) = if muted {
        (muted_label, MUTE_FILL, Rgba::WHITE)
    } else {
        ("MUTE", BASE, if available { TEXT } else { DIM })
    };
    ui.fill(button, if !muted && available { LINE } else { fill });
    label(ui, button, title, 12.0, text, Align::Center);
    if let Some(id) = id { ui.hit(row, id, HitKind::Tap); }
}

// Only a confirmed true state gets the active fill. Missing readback
// must stay distinct from a confirmed inactive switch.
fn switch(ui: &mut Ui, r: Rect, name: &str, state: Option<bool>, on: Rgba, Button { id, available }: Button) {
    let (fill, tint) = match state {
        Some(true) => (on, BASE),
        Some(false) if available => (LINE, TEXT),
        _ => (BASE, DIM),
    };
    ui.fill(r, fill);
    let unknown = format!("{name}  —");
    label(ui, r, if state.is_some() { name } else { &unknown }, 13.0, tint, Align::Center);
    if let (Some(id), Some(_)) = (id, state) { ui.hit(r, id, HitKind::Tap); }
}

fn input_mix(ui: &mut Ui, monitor_row: Rect, mute_row: Rect, mix: rack::model::InputMonitorMix,
             peer: bool, chain: bool) {
    // Keep the measured send outside both switch targets. A withdrawn
    // grant can leave the user's choices intact while the route is unknown.
    let mute_row = if peer {
        let color = match mix.effective {
            Some(on) if on == (mix.monitoring && !mix.muted) => if on { GREEN } else { TEXT },
            _ => AMBER,
        };
        label(ui, Rect { w: 100., ..mute_row }, mix.send_label(), 12., color, Align::Left);
        mute_row.inset(104., 0., 0., 0.)
    } else {
        mute_row
    };
    switch(ui, monitor_row, if chain { "Monitor" } else { "Input monitoring" },
           Some(mix.monitoring), GREEN, mix.monitor);
    let muted = if peer && !mix.mute.available { "MUTED" } else { "UNMUTE" };
    mute_button(ui, mute_row, 0.0, Some(mix.muted), mix.mute, muted);
}

#[derive(Clone, Copy, PartialEq)]
struct Hint {
    control: PanelControl,
    // Both physical cards can refer to the same Link control.
    device: usize,
    input: usize,
    tree: u64,
    preamp: u64,
}

fn shared_hint(mixer: &EngineMixer, keyboard: &mut Keyboard) -> Option<&'static str> {
    let (_, hint) = keyboard.hint?;
    // The disabled regions were just rebuilt. An available or missing switch
    // has no region, and a source change, new offer or tree advances revision.
    if !keyboard.disabled.iter().any(|&(_, current)| current == hint) {
        keyboard.hint = None;
        return None;
    }
    let strip = mixer.panel_surface().inputs.iter().find(|s| s.device == hint.device && s.index == hint.input)?;
    Some(match hint.control {
        PanelControl::Phantom(_) if strip.preamp.as_ref().and_then(|p| mixer.surface_flag(&p.phantom())).is_some() =>
            "48V shows the stored MIC setting. Voltage is unmeasured.",
        PanelControl::MicPad(_) if mixer.surface_source(strip).as_deref() == Some("LINE") => "Pad applies only to MIC.",
        _ => "This control is currently unavailable.",
    })
}

fn input<'a>(ui: &mut Ui<'a>, bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
             strip: &InputStrip, card: Rect, focus: bool, selected: bool, meters: &mut Meters,
             disabled: &mut Vec<(Rect, Hint)>) {
    let index = strip.index;
    // Keep an explanation visible through unrelated meter and control updates.
    let store = mixer.store();
    let preamp = store.path_revision(&strip.io_type_path())
        .max(store.path_revision(&format!("/devices/{}/PanelControls", strip.device)))
        .max(strip.preamp.as_ref().filter(|p| p.has_hi_z).map_or(0, |p| store.path_revision(&p.hi_z())));
    let hint = |control| Hint { control, device: strip.device, input: index, tree: store.tree_revision(), preamp };
    let x = card.x + 14.0;
    let w = card.w - 28.0;
    if selected {
        ui.fill(card, SELECTED);
        ui.fill(card.inset(1.0, 1.0, 1.0, 1.0), CARD);
    } else {
        ui.fill(card, CARD);
    }
    if focus { ui.fill(Rect { h: 3.0, ..card }, GREEN); }
    let title = format!("INPUT  {}", index.saturating_add(1));
    label(ui, Rect::new(x, 92.0, w, 24.0), &title, 12.0, if focus { GREEN } else { DIM }, Align::Left);
    let flag = |path: &str| mixer.surface_flag(path);
    let source = mixer.surface_source(strip).unwrap_or_else(|| "—".into());
    // Reserve the same rows across strips, even when a switch is absent.
    // Register the source before gain to preserve the keyboard tab order.
    let inserts = mixer.desktop().filter(|s| s.has_input_fx());
    let effects = inserts.and_then(|s| s.input_fx(index));
    let chain = effects.as_ref().is_some_and(|fx| fx.slots.is_some());
    let (start, step, height) = if chain { (239., 26., 23.) }
        else if inserts.is_some() { (277., 27., 23.) } else { (277., 32., 27.) };
    let row = |j| Rect::new(x, start + step * j as f32, w, height);
    if strip.preamp.as_ref().is_some_and(|p| p.has_hi_z) || mixer.surface_has(&strip.io_type_path()) {
        let selector = row(0);
        let mic_line = strip.preamp.is_some() && ["Mic", "Line"].into_iter()
            .all(|kind| strip.io_type_choices.iter().any(|choice| choice == kind));
        if mic_line && matches!(source.as_str(), "MIC" | "LINE") {
            // A MicLine grant changes the current source. Only its opposite
            // segment may consume it, including via keyboard navigation.
            let target = mixer.surface_switch(PanelControl::MicLine(index));
            let half = (selector.w - 4.0) * 0.5;
            for (dx, name) in [(0.0, "MIC"), (half + 4.0, "LINE")] {
                let r = Rect::new(selector.x + dx, selector.y, half, selector.h);
                let active = source == name;
                let id = if active { Button::default() } else { target.clone() };
                if !active && id.id.is_none() {
                    disabled.push((r, hint(PanelControl::MicLine(index))));
                }
                switch(ui, r, name, Some(active), GREEN, id);
            }
        } else {
            label(ui, selector, &source, 16.0, TEXT, Align::Center);
        }
    }
    if let Some(p) = strip.preamp.as_ref().filter(|p| {
        mixer.surface_has(&p.gain_db()) || mixer.surface_gain_custom_text(index).is_some()
    }) {
        let gain = mixer.surface_number(&p.gain_db());
        let dial = if chain { Rect::new(x + 47., 112., 84., 84.) } else { Rect::new(x + 33., 120., 112., 112.) };
        knob::draw(ui, mixer, PanelControl::Gain(index), dial, gain, focus);
    } else {
        label(ui, Rect::new(x, 155.0, w, 34.0), &strip.name, 17.0, TEXT, Align::Center);
    }
    let meter_ui = bars.unwrap_or(ui);
    for (i, path) in strip.meters.iter().enumerate() {
        let (y, h) = if strip.is_stereo() { (234.0 + 21.0 * i as f32, 19.0) } else { (239.0, 24.0) };
        let y = if chain { y - 37. } else { y };
        meter(meter_ui, Rect::new(x, y, w, h), meters.read(mixer, path));
    }
    // Compact the input switches only for owners offering inserts.
    let compact = inserts.is_some();
    let phantom = if compact { Rect { w: 42., ..row(1) } } else { row(1) };
    let link = if compact { Rect { x: x + 46., w: 80., ..row(1) } } else { Rect { w: 92., ..row(2) } };
    let phase = if compact { Rect { x: x + 130., w: 48., ..row(1) } } else { Rect { x: x + 98., w: 80., ..row(2) } };
    // Stored phantom state remains visible when the source is LINE or HI-Z.
    if let Some(p) = strip.preamp.as_ref().filter(|p| mixer.surface_has(&p.phantom())) {
        let button = mixer.surface_switch(PanelControl::Phantom(index));
        if button.id.is_none() { disabled.push((phantom, hint(PanelControl::Phantom(index)))); }
        let title = if !mixer.panel_only() && matches!(source.as_str(), "LINE" | "HI-Z") { "Mic 48V" } else { "48V" };
        switch(ui, phantom, title, flag(&p.phantom()), AMBER, button);
    }
    let cell = |i| Rect { x: x + 98.0 * i as f32, w: if i == 0 { 92.0 } else { 80.0 }, ..row(if compact { 2 } else { 3 }) };
    let stereo = strip.stereo();
    let stock = stock_device(mixer).and_then(|device| mixer.store().topology_for_device(device));
    let linked = stock.is_some_and(|topology| topology.all_inputs.iter().any(|leader| {
        leader.right_index.is_some_and(|right| index == leader.index || index == right)
    }));
    if linked || mixer.surface_has(&stereo) {
        // The conventional mixer folds a pair using the leader. The observer
        // instead reports and draws each physical link bit independently.
        let state = if linked { Some(true) } else { flag(&stereo).map(|value| stock.is_none() && value) };
        let pair = PanelControl::Link(index & !1);
        let button = strip.preamp.as_ref().map(|_| mixer.surface_switch(pair)).unwrap_or_default();
        if button.id.is_none() { disabled.push((link, hint(pair))); }
        switch(ui, link, "Stereo link", state, GREEN, button);
    }
    if let Some(p) = &strip.preamp {
        if mixer.surface_has(&p.phase()) {
            switch(ui, phase, "Ø Inv", flag(&p.phase()), GREEN, mixer.surface_switch(PanelControl::Phase(index)));
        }
        if mixer.surface_has(&p.low_cut()) {
            switch(ui, cell(0), "Low cut", flag(&p.low_cut()), GREEN, mixer.surface_switch(PanelControl::LowCut(index)));
        }
        if mixer.surface_has(&p.pad()) {
            let mic = source == "MIC";
            let pad = mic.then(|| mixer.surface_switch(PanelControl::MicPad(index))).unwrap_or_default();
            if pad.id.is_none() { disabled.push((cell(1), hint(PanelControl::MicPad(index)))); }
            switch(ui, cell(1), if mic { "Pad" } else { "Mic pad" }, flag(&p.pad()), GREEN, pad);
        }
    }
    let (monitor_row, mute_row) = if let Some(session) = inserts {
        if let Some(fx) = effects {
            let slot = if chain { Rect::new(x, 344., w, 24.) } else { Rect::new(x, 387., w, 27.) };
            inserts::slot(ui, slot, &session.id(), &session.input_menu_id(), index, &fx);
        }
        if chain {
            (Rect::new(x, 453., 102., 23.), Rect::new(x + 106., 453., 72., 23.))
        } else {
            (Rect::new(x, 421., w, 25.), Rect::new(x, 451., w, 25.))
        }
    } else {
        (Rect::new(x, 406.0, w, 32.0), Rect::new(x, 444.0, w, 32.0))
    };
    // Both launch styles can attach to an observer. The reported controls
    // decide whether this row displays a physical send or the mixer chain.
    let direct = mixer.surface_has(&format!("{}/DirectMonitor", strip.base));
    if !direct && !mixer.panel_only() {
        inserts::engine_chain(ui, monitor_row, mixer, strip);
        // A stock strip mute is not an independent hardware monitor send.
        if let Some(muted) = mixer.surface_input_mute(index) {
            let button = mixer.surface_switch(PanelControl::InputMute(index));
            let muted_label = muted_label(&button, mixer, false);
            mute_button(ui, mute_row, 0.0, Some(muted), button, muted_label);
        }
        return;
    }
    if !direct { return; }
    if let Some(mix) = mixer.surface_input_mix(index) {
        input_mix(ui, monitor_row, mute_row, mix, mixer.uses_local_controls(), chain);
        return;
    }
    let active = mixer.panel_input_monitor(index);
    let id = mixer.panel_input_action(index);
    let row = if chain { Rect { w, ..monitor_row } } else { Rect::new(x, 422., w, 42.) };
    switch(ui, row, "Input monitoring", active, GREEN,
           Button { available: id.is_some() || mixer.panel_was_enabled(PanelControl::Direct(index)), id });
}

fn strips<'a>(ui: &mut Ui<'a>, mut bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
              panel: &PanelSurface, meters: &mut Meters, keyboard: &mut Keyboard) {
    let hardware = mixer.surface_selection();
    let desktop = interactive(mixer);
    let selected = if desktop {
        keyboard.sync_input(panel, hardware, mixer.uses_local_controls())
    } else {
        None
    };
    if mixer.desktop().is_none() && keyboard.hint.is_some_and(|(_, hint)| selected != Some(hint.input)) {
        keyboard.hint = None;
    }
    meters.begin(mixer.store().tree_revision(), std::time::Instant::now());
    let width = layout(panel, desktop).width;
    let output_x = (width - body_width(panel)) * 0.5 + panel.inputs.len() as f32 * INPUT_WIDTH;
    keyboard.disabled.clear();
    for (strip, card) in input_cards(panel, desktop) {
        let focused = hardware == Some(strip.base.as_str());
        input(ui, bars.as_deref_mut(), mixer, strip, card, focused, selected == Some(strip.index), meters,
              &mut keyboard.disabled);
    }
    outputs::draw(ui, bars, mixer, panel, output_x, hardware, meters);
}

fn mark(ui: &mut Ui, x: f32, y: f32, scale: f32, color: Rgba) {
    for (i, h) in [12.0, 28.0, 20.0, 34.0, 14.0].iter().enumerate() {
        ui.fill(Rect::new(x + i as f32 * 6.0 * scale, y - h * scale * 0.5,
                          3.0 * scale, *h * scale), color);
    }
}

pub fn draw<'a>(ui: &mut Ui<'a>, bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
                panel: &PanelSurface, meters: &mut Meters, keyboard: &mut Keyboard) {
    keyboard.expire_hint(std::time::Instant::now());
    let session = mixer.desktop();
    let window = layout(panel, interactive(mixer));
    let width = window.width;
    ui.fill(Rect::new(0.0, 0.0, width, window.height), BASE);
    let control = mixer.panel_monitor_status();
    let warning = (mixer.panel_phantom_warning() || session.is_some_and(|s| s.phantom_warning()))
        .then_some("48V may be on. Check the Apollo front panel before changing XLR cables.");
    let ready = live(mixer);
    keyboard.sync_stock(mixer, ready);
    if !ready {
        if session.is_none() { keyboard.hint = None; }
        meters.reset();
        let center = window.height * 0.5;
        let state = session.map(|s| desktop::status(s, false))
            .or(control).unwrap_or("No Apollo connected");
        if let Some(message) = warning {
            label(ui, Rect::new(28., center - 116., width - 56., 24.), message, 16., AMBER, Align::Center);
        }
        mark(ui, width * 0.5 - 27.0, center - 44.0, 2.0, GREEN);
        label(ui, Rect::new(28.0, center + 14.0, width - 56.0, 45.0), state, 23.0, TEXT, Align::Center);
        if let Some(s) = session {
            if s.direct_warning() {
                label(ui, Rect::new(28.0, center + 65.0, width - 56.0, 30.0),
                      "Couldn’t verify input monitoring. Lower MON and headphone levels on the Apollo.",
                      16.0, AMBER, Align::Center);
            }
            if s.phase() == "hold" {
                let y = center + if s.direct_warning() { 98.0 } else { 65.0 };
                label(ui, Rect::new(28.0, y, width - 56.0, 30.0),
                      "Switch off speakers before restarting the Apollo to reconnect.",
                      16.0, DIM, Align::Center);
            }
            desktop::preference(ui, s, width, center);
            // Keep route status and orderly shutdown available if telemetry stops.
            desktop::system_audio(ui, s, width);
            desktop::confirmation(ui, s, width);
        }
        return;
    }
    mark(ui, 28.0, 39.0, 1.0, GREEN);
    let name = panel.name.as_deref().filter(|name| !name.is_empty())
        .unwrap_or("Open Apollo Console");
    let defaults = mixer.os_defaults();
    let shared = session.is_none() && (defaults.input || defaults.output);
    let name_rect = if session.is_some() || shared { Rect::new(73.0, 10.0, 290.0, 33.0) }
                    else { Rect::new(73.0, 19.0, 340.0, 40.0) };
    label(ui, name_rect, name, 23.0, TEXT, Align::Left);
    if let Some(s) = session {
        desktop::header(ui, s, control);
        desktop::system_audio(ui, s, width);
    } else {
        let (mode, size, tint) = if mixer.panel_only() {
            let mode = if mixer.panel_runtime() { "LIVE    /    LOCAL" }
                else if control.is_some() { "LIVE    /    SUPERVISED" } else { "LIVE    /    READ ONLY" };
            (mode, 12.0, GREEN)
        } else {
            let mode = if let Some(status) = mixer.local_panel_status() { status }
                else if !mixer.surface_live() { "Snapshot" }
                else if !mixer.store().writer().writes_enabled { "Read only" }
                else { "" };
            (mode, 13.0, DIM)
        };
        if shared {
            label(ui, Rect::new(73.0, 42.0, 380.0, 21.0), mode, size, tint, Align::Left);
            desktop::shared_audio(ui, defaults, width);
        } else {
            label(ui, Rect::new(width - 276.0, 22.0, 246.0, 34.0), mode, size, tint, Align::Right);
        }
    }
    strips(ui, bars, mixer, panel, meters, keyboard);
    if let Some(s) = session {
        if let Some(message) = warning {
            label(ui, Rect::new(28., 484., width - 56., 24.), message, 14., AMBER, Align::Left);
        } else if let Some((_, hint)) = keyboard.hint
            && s.phase() == "ready"
        {
            let color = if matches!(hint.control, PanelControl::Phantom(_)) { TEXT } else { AMBER };
            if let Some(message) = mixer.panel_preamp_hint(hint.control) {
                label(ui, Rect::new(28., 484., width - 56., 24.), &message, 14., color, Align::Left);
            }
        }
        desktop::confirmation(ui, s, width);
    } else if !mixer.panel_only() {
        if let Some(message) = warning.or(control).or_else(|| shared_hint(mixer, keyboard)) {
            let color = if warning.is_some() { AMBER } else { TEXT };
            label(ui, Rect::new(28., 484., width - 56., 24.), message, 14., color, Align::Left);
        }
    } else if let Some(status) = warning.or(control) {
        label(ui, Rect::new(28.0, 508.0, 548.0, 32.0), status, 15.0, TEXT, Align::Left);
        if let Some((id, action)) = mixer.panel_monitor_action() {
            let r = Rect::new(604.0, 501.0, 328.0, 46.0);
            ui.fill(r, GREEN);
            label(ui, r, action, 16.0, BASE, Align::Center);
            ui.hit(r, id, HitKind::Tap);
        }
    } else {
        label(ui, Rect::new(28.0, 508.0, width - 56.0, 32.0),
              "Meters in dBFS",
              14.0, DIM, Align::Left);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rack::{Control, ControlId, Draw};

    #[test]
    fn shared_defaults_fit_the_header_without_controls_or_unverified_claims() {
        let assets = assets();
        for input in [true, false] {
            let mut ui = Ui::new(&assets);
            desktop::shared_audio(&mut ui, rack::model::OsDefaults { input, output: !input }, WIDTH);
            assert!(ui.hits.is_empty());
            let labels: Vec<&str> = ui.list.items.iter().filter_map(|draw| match draw {
                Draw::Text { text, rect, .. } => {
                    assert!(rect.x >= 453.0 && rect.max_x() <= WIDTH - 28.0 && rect.max_y() < 78.0);
                    Some(text.as_str())
                }
                _ => None,
            }).collect();
            assert_eq!(labels, ["OS default input", if input { "Apollo" } else { "—" },
                                "OS default output", if input { "—" } else { "Apollo" }]);
        }
    }

    #[test]
    fn a_rebuilt_rec_button_must_be_presented_before_accepting_a_press() {
        let hit = |policy: &str| rack::Hit {
            id: ControlId { strip: "input".into(), control: Control::Desktop(format!("input-change {policy}").into()) },
            rect: Rect::new(0., 0., 100., 22.), kind: rack::HitKind::Tap,
        };
        let mon = [hit("MON")];
        let rec = [hit("REC")];
        let mut pending = PendingTargets::default();
        pending.rebuilt(&mon, &rec);
        assert!(pending.needs_draw() && pending.blocks(&rec[0].id));
        pending.rebuilt(&rec, &rec); // another pump after a failed surface acquisition
        assert!(pending.blocks(&rec[0].id));
        pending.presented();
        pending.rebuilt(&rec, &rec);
        assert!(!pending.needs_draw() && !pending.blocks(&rec[0].id));
        pending.rebuilt(&rec, &[hit("REC with another chain")]);
        assert!(pending.needs_draw());
    }

    #[test]
    fn the_artwork_record_switch_cannot_flip_under_a_click() {
        let hit = |key: &str| rack::Hit {
            id: ControlId { strip: "input".into(), control: Control::BoundRecMon(key.into()) },
            rect: Rect::new(0., 0., 42., 22.), kind: rack::HitKind::Tap,
        };
        let mon = [hit("MON")];
        let rec = [hit("REC")];
        let guarded = inserts::guarded_at(&rec, 20., 10.).unwrap();
        assert_ne!(inserts::guarded_at(&mon, 20., 10.), Some(guarded));
        assert!(inserts::changes_chain(guarded));
        let press = rack::Action::Toggle(guarded.clone());
        let mut pending = PendingTargets::default();
        pending.rebuilt(&mon, &rec);
        pending.rebuilt(&rec, &rec);
        assert!(pending.blocks_action(&press));
        pending.presented();
        assert!(!pending.blocks_action(&press));
    }

    #[test]
    fn a_rebound_pair_needs_presentation_before_a_new_link_click() {
        let button = |strip: &'static str| rack::Hit {
            id: ControlId { strip: strip.into(), control: Control::Menu(rack::menu::MenuCmd::Link) },
            rect: Rect::new(0., 0., 80., 24.), kind: rack::HitKind::Tap,
        };
        let before = [button("surface/0/old")];
        let after = [button("surface/0/new")];
        let mut pending = PendingTargets::default();
        pending.rebuilt(&before, &after);
        assert!(pending.blocks(&after[0].id));
        pending.presented();
        assert!(!pending.blocks(&after[0].id));
    }

    #[test]
    fn a_redraw_can_block_new_gestures_but_must_deliver_the_captured_tail() {
        use rack::Action;
        for strip in ["surface/0/peer/mon", "surface/1/peer/hp"] {
            let id = ControlId { strip: strip.into(), control: Control::MonitorLevel };
            let hit = rack::Hit {
                id: id.clone(), rect: Rect::new(0., 0., 36., 36.),
                kind: rack::HitKind::Encoder { value: 0.1, steps: 192, span: 300.0 },
            };
            let mut pending = PendingTargets::default();
            pending.rebuilt(&[], &[hit]);
            assert!(pending.blocks_action(&Action::GestureBegin(id.clone())));
            assert!(pending.blocks_action(&Action::Tap(id.clone())));
            assert!(pending.blocks_action(&Action::Toggle(id.clone())));
            assert!(!pending.blocks_action(&Action::Set(id.clone(), 0.4)));
            assert!(!pending.blocks_action(&Action::Set(id.clone(), 0.05)));
            assert!(!pending.blocks_action(&Action::GestureEnd(id.clone())));
            pending.presented();
            assert!(!pending.blocks_action(&Action::GestureBegin(id)));
        }
    }

    #[test]
    fn a_replacement_monitor_hit_needs_its_own_presentation() {
        let hit = |name: &'static str| rack::Hit {
            id: ControlId { strip: name.into(), control: Control::MonitorMute },
            rect: Rect::new(0., 0., 36., 36.), kind: rack::HitKind::Toggle,
        };
        let old = [hit("surface/0/peer/first")];
        let new = [hit("surface/0/peer/second")];
        let mut pending = PendingTargets::default();
        pending.rebuilt(&old, &new);
        assert!(pending.blocks(&new[0].id));
        assert!(!pending.blocks(&hit("monitor").id));
        pending.rebuilt(&new, &new);
        assert!(pending.blocks(&new[0].id));
        pending.presented();
        assert!(!pending.blocks(&new[0].id));
    }

    #[test]
    fn unavailable_meter_is_unlit_and_distinct_from_measured_silence() {
        let assets = assets();
        let area = Rect::new(0.0, 0.0, 175.0, 22.0);
        let clipped = MeterReading { level_db: 0.0, peak_db: 0.0, clip: true, updates: 1 };
        for (sample, caption, lit) in [
            (Some(clipped), "CLIP", true),
            (None, "N/A", false),
            (Some(MeterReading::SILENT), "—", false),
            (Some(MeterReading { level_db: -12.0, ..MeterReading::SILENT }), "-12.0", true),
        ] {
            let mut ui = Ui::new(&assets);
            meter(&mut ui, area, sample);
            assert_eq!(ui.list.text_in(area).as_deref(), Some(caption));
            assert_eq!(ui.list.items.iter().any(|d| matches!(d, Draw::Fill { color, .. } if *color != LINE)), lit);
        }
    }

    #[test]
    fn stereo_meters_fit_between_gain_and_switches() {
        use ua_engine::{MeterPaths, Property, Snapshot, Store, Tree};
        let assets = assets();
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        let mut report = Property::with_value(Value::Null);
        report.extra.insert("panel_readback".into(), true.into());
        let base = "/devices/0/inputs/0";
        for key in ["IOType", "Stereo", "preamps/0/Gain", "preamps/0/48V", "preamps/0/Phase",
                    "preamps/0/LowCut", "preamps/0/Pad", "meters/0/MeterLevel", "meters/1/MeterLevel"] {
            tree.set_property(&format!("{base}/{key}"), report.clone());
        }
        let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        // A backend with a single gain for the pair. The Twin itself keeps
        // the two physical preamp strips separate even while linked.
        let mut strip = mixer.panel_surface().inputs[0].clone();
        strip.right_index = Some(1);
        strip.meters.push(MeterPaths::new(format!("{base}/meters/1")));
        let mut ui = Ui::new(&assets);
        let mut bars = Ui::new(&assets);
        let card = Rect::new(28.0, 78.0, 206.0, 406.0);
        let mut keyboard = Keyboard::default();
        input(&mut ui, Some(&mut bars), &mixer, &strip, card, false, false, &mut Meters::default(), &mut keyboard.disabled);
        // A missing source reading occupies the same row as MIC/LINE.
        let caption = |name: &str| ui.list.items.iter().find_map(|draw| match draw {
            Draw::Text { text, rect, .. } if rect.y >= 232.0 && text.starts_with(name) => Some(*rect),
            _ => None,
        }).unwrap();
        let source = caption("—");
        let phantom = caption("48V  —");
        let (x, y) = phantom.center();
        assert!(keyboard.click_input(strip.index, x, y));
        assert!(matches!(keyboard.hint, Some((_, Hint { control: PanelControl::Phantom(0), .. }))));
        let (link, phase) = (caption("Stereo link"), caption("Ø Inv"));
        let (cut, pad) = (caption("Low cut"), caption("Mic pad"));
        assert!(source.max_y() < phantom.y && phantom.max_y() < link.y);
        assert!(link.y == phase.y && link.max_x() < phase.x);
        assert!(cut.y == pad.y && cut.max_x() < pad.x);
        assert!(link.max_y() < cut.y && cut.max_y() < 406.0);
        assert!(ui.hits.is_empty());
        let mut lanes = Vec::new();
        for item in &bars.list.items {
            let rect = match item {
                Draw::Text { rect, .. } => { lanes.push(*rect); rect }
                Draw::Fill { rect, .. } => rect,
                _ => continue,
            };
            assert!(rect.y >= 232.0 && rect.max_y() < source.y, "{rect:?}");
        }
        assert_eq!(lanes.len(), 2);
        assert!(lanes[0].max_y() <= lanes[1].y);
    }

    #[test]
    fn strip_layout_tracks_physical_indices_and_individual_capabilities() {
        use ua_engine::{Property, Snapshot, Store, Tree};

        let assets = assets();
        for (indices, monitor, headphones) in [
            (&[0, 1][..], true, 1),
            (&[0, 2, 4, 6, 8, 10, 12, 14][..], true, 2),
            (&[4][..], false, 0),
            (&[][..], true, 0),
            (&[][..], false, 2),
        ] {
            let mut tree = Tree::new();
            tree.set_value("/devices/0/PanelReadOnly", true.into());
            let mut report = Property::with_value(Value::Null);
            report.extra.insert("panel_readback".into(), true.into());
            for &n in indices {
                let base = format!("/devices/0/inputs/{n}");
                tree.set_property(&format!("{base}/preamps/0/Gain"), report.clone());
                tree.set_property(&format!("{base}/meters/0/MeterLevel"), report.clone());
                tree.set_value(&format!("{base}/preamps/0/Phase"), true.into());
                if n == 4 { tree.set_property(&format!("{base}/preamps/0/LowCut"), report.clone()); }
            }
            if monitor {
                tree.set_value("/devices/0/outputs/21/CRMonitorLevelTapered", 0.5.into());
                for key in ["CRMonitorLevel", "Mute", "meters/0/MeterLevel", "meters/1/MeterLevel"] {
                    tree.set_property(&format!("/devices/0/outputs/21/{key}"), report.clone());
                }
            }
            for n in 0..headphones {
                let base = format!("/devices/0/outputs/{}", 22 + n);
                tree.set_value(&format!("{base}/IOType"), "Headphone".into());
                tree.set_property(&format!("{base}/CRMonitorLevel"), report.clone());
            }
            let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
            let panel = mixer.panel_surface();
            let width = layout(panel, true).size().0;
            for (strip, card) in input_cards(panel, true) {
                for (x, y) in [card.center(), (card.x, card.y), (card.x + 1.0, card.max_y() - 1.0)] {
                    assert_eq!(card_at(panel, x, y), Some(strip.index));
                }
                assert_eq!(card_at(panel, card.max_x(), card.y), None);
                assert_eq!(card_at(panel, card.x, card.max_y()), None);
                assert_eq!(card_at(panel, card.x, card.y - 1.0), None);
            }
            let mut ui = Ui::new(&assets);
            strips(&mut ui, None, &mixer, panel, &mut Meters::default(), &mut Keyboard::default());
            assert!(ui.hits.is_empty());
            let mut titles = Vec::new();
            let mut knobs = Vec::new();
            for draw in &ui.list.items {
                let rect = match draw {
                    Draw::Text { text, rect, .. } => { titles.push(text.as_str()); rect }
                    Draw::Image { dst, .. } => { knobs.push(*dst); dst }
                    Draw::Fill { rect, .. } => rect,
                    _ => continue,
                };
                assert!(rect.x >= 0.0 && rect.max_x() <= width && rect.max_y() <= HEIGHT, "{rect:?}");
            }
            assert_eq!(knobs.len(), indices.len() + headphones + usize::from(monitor));
            for (i, a) in knobs.iter().enumerate() {
                for b in &knobs[i + 1..] {
                    assert!(a.max_x() <= b.x || a.max_y() <= b.y, "{a:?} overlaps {b:?}");
                }
            }
            for n in indices { assert!(titles.contains(&format!("INPUT  {}", n + 1).as_str())); }
            assert_eq!(titles.contains(&"MONITOR  L / R"), monitor);
            assert_eq!(titles.contains(&"HEADPHONES 2"), headphones == 2);
            assert_eq!(titles.contains(&"Low cut  —"), indices.contains(&4));
            for absent in ["Ø Inv", "Stereo link", "Talkback", "Dim", "Mono", "Speakers / ALT"] {
                assert!(!titles.iter().any(|title| title.starts_with(absent)));
            }
            if indices.len() == 2 {
                assert_eq!(width, 960.0);
                assert_eq!([knobs[0].x, knobs[1].x], [75.0, 295.0]);
                let (mon, hp) = (knobs[2], knobs[3]);
                assert_eq!(mon.center().0, 700.0);
                assert!(mon.w > hp.w && mon.max_y() <= hp.y);
                assert!(mon.contains(700.0, 190.0) && hp.contains(846.0, 423.0));
            }
        }
    }

    #[test]
    fn desktop_card_selection_keeps_the_physical_indicator_separate() {
        use ua_engine::{Property, Snapshot, Store, Tree};
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        let mut report = Property::with_value(Value::Null);
        report.extra.insert("panel_readback".into(), true.into());
        for index in 0..2 {
            tree.set_property(&format!("/devices/0/inputs/{index}/preamps/0/Gain"), report.clone());
        }
        let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        let assets = assets();
        let mut ui = Ui::new(&assets);
        let mut meters = Meters::default();
        for (strip, card) in input_cards(mixer.panel_surface(), true) {
            input(&mut ui, None, &mixer, strip, card, strip.index == 0, strip.index == 1, &mut meters, &mut vec![]);
            let fill = |area, tint| ui.list.items.iter().any(|draw| matches!(draw,
                Draw::Fill { rect, color } if *rect == area && *color == tint));
            assert_eq!(fill(card, SELECTED), strip.index == 1);
            assert_eq!(fill(Rect { h: 3.0, ..card }, GREEN), strip.index == 0);
        }
        assert!(ui.hits.is_empty());
    }

    #[test]
    fn control_room_groups_reported_status_and_stays_clear_of_headphones() {
        use ua_engine::{Property, Snapshot, Store, Tree};
        let assets = assets();
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/outputs/21/CRMonitorLevelTapered", 0.5.into());
        tree.set_value("/devices/0/outputs/22/IOType", "Headphone".into());
        let mut report = Property::with_value(Value::Null);
        report.extra.insert("panel_readback".into(), true.into());
        for path in ["/devices/0/outputs/21/CRMonitorLevel", "/devices/0/outputs/22/CRMonitorLevel",
                     "/devices/0/outputs/21/Mute", "/devices/0/outputs/21/DimOn",
                     "/devices/0/outputs/21/MixToMono",
                     "/devices/0/AltMonSelection", "/TalkbackOn"] {
            tree.set_property(path, report.clone());
        }
        let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        let mut ui = Ui::new(&assets);
        strips(&mut ui, None, &mixer, mixer.panel_surface(), &mut Meters::default(), &mut Keyboard::default());
        assert!(ui.hits.is_empty());
        let caption = |name: &str| ui.list.items.iter().find_map(|draw| match draw {
            Draw::Text { text, rect, .. } if text.starts_with(name) => Some(*rect),
            _ => None,
        }).unwrap();
        let header = caption("Control room");
        let speakers = caption("Speakers / ALT");
        let hp = caption("HEADPHONES");
        assert!(header.max_y() <= speakers.y && header.max_x() <= hp.x);
        for name in ["Dim", "Talkback", "Mono"] {
            let button = caption(name);
            assert!(button.x >= header.x && button.max_x() <= header.max_x());
            assert!(speakers.max_y() <= button.y && button.max_y() <= 476.0);
        }
    }

    #[test]
    fn shared_hint_snapshot_uses_the_physical_input_and_expires_without_actions() {
        use ua_engine::{Property, Snapshot, Store, Tree};
        use winit::keyboard::NamedKey;
        let assets = assets();
        let mut tree = Tree::new();
        tree.set_value("/devices/7/DeviceTypeID", "Apollo x4".into());
        for index in [4, 5] {
            let base = format!("/devices/7/inputs/{index}");
            let mut io = Property::with_value(if index == 4 { "Mic" } else { "Line" }.into());
            io.meta.values = Some(vec!["Mic", "Line"].into());
            tree.set_property(&format!("{base}/IOType"), io);
            tree.set_value(&format!("{base}/Stereo"), false.into());
            tree.set_value(&format!("{base}/preamps/0/Gain"), 24.0.into());
            tree.set_value(&format!("{base}/preamps/0/48V"), true.into());
            tree.set_value(&format!("{base}/preamps/0/Pad"), false.into());
            tree.set_value(&format!("{base}/preamps/0/HiZ"), false.into());
        }
        let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree.clone(), Default::default())));
        mixer.select_panel_device(7);
        let mut keyboard = Keyboard::default();
        let render = |mixer: &EngineMixer, keyboard: &mut Keyboard| {
            let mut ui = Ui::new(&assets);
            draw(&mut ui, None, mixer, mixer.panel_surface(), &mut Meters::default(), keyboard);
            assert!(ui.hits.is_empty());
            ui.list.text_in(Rect::new(0., 484., WIDTH, HEIGHT - 484.))
        };
        let click = |keyboard: &mut Keyboard, control| {
            let (r, _) = keyboard.disabled.iter().find(|(_, h)| h.input == 5 && h.control == control).unwrap();
            let (x, y) = r.center();
            assert!(keyboard.click_input(5, x, y));
        };
        assert_eq!(render(&mixer, &mut keyboard), None);
        let revision = mixer.store().revision();
        for (control, text) in [
            (PanelControl::Phantom(5), "48V shows the stored MIC setting. Voltage is unmeasured."),
            (PanelControl::MicPad(5), "Pad applies only to MIC."),
            (PanelControl::MicLine(5), "This control is currently unavailable."),
            (PanelControl::Link(4), "This control is currently unavailable."),
        ] {
            click(&mut keyboard, control);
            assert_eq!(render(&mixer, &mut keyboard).as_deref(), Some(text));
            let deadline = keyboard.hint_deadline().unwrap();
            assert!(!keyboard.expire_hint(deadline - std::time::Duration::from_millis(1)));
            assert!(keyboard.expire_hint(deadline));
            assert!(keyboard.hint_deadline().is_none());
            assert_eq!(render(&mixer, &mut keyboard), None);
        }
        assert!(keyboard.key(&[], NamedKey::Tab, false).is_empty());
        assert!(keyboard.key(&[], NamedKey::Enter, false).is_empty());
        assert_eq!(mixer.store().revision(), revision);

        click(&mut keyboard, PanelControl::MicPad(5));
        keyboard.select_input(4);
        assert_eq!(render(&mixer, &mut keyboard), None);
        click(&mut keyboard, PanelControl::MicPad(5));
        let jack = "/devices/7/inputs/5/preamps/0/HiZ";
        mixer.store_mut().apply([(jack.into(), true.into())]);
        mixer.pump();
        assert_eq!(render(&mixer, &mut keyboard), None);
        mixer.store_mut().apply([(jack.into(), false.into())]);
        mixer.pump();
        assert_eq!(render(&mixer, &mut keyboard), None);
        click(&mut keyboard, PanelControl::MicPad(5));
        mixer.store_mut().apply([("/devices/7/inputs/5/IOType".into(), "Mic".into())]);
        mixer.pump();
        assert_eq!(render(&mixer, &mut keyboard), None);
        click(&mut keyboard, PanelControl::Phantom(5));
        mixer.store_mut().load(Snapshot::new(tree, Default::default()));
        mixer.pump();
        assert_eq!(render(&mixer, &mut keyboard), None);
    }

    #[test]
    fn shared_hint_drops_on_withdrawn_offer_or_when_the_clicked_control_becomes_available() {
        use ua_engine::{Property, Snapshot, Store, Tree};
        let assets = assets();
        let mut tree = Tree::new();
        tree.set_value("/devices/0/DeviceTypeID", "Apollo Twin MkII".into());
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/PanelControls", "offered".into());
        for index in 0..2 {
            let mut report = Property::with_value(false.into());
            report.extra.insert("panel_readback".into(), true.into());
            tree.set_property(&format!("/devices/0/inputs/{index}/Stereo"), report);
        }
        let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        let mut keyboard = Keyboard::default();
        // An offline observer has descriptors but no live readbacks. Exercise
        // the card renderer directly, without connecting to a peer.
        let rebuild = |mixer: &EngineMixer, keyboard: &mut Keyboard| {
            let mut ui = Ui::new(&assets);
            strips(&mut ui, None, mixer, mixer.panel_surface(), &mut Meters::default(), keyboard);
            assert!(ui.hits.is_empty());
        };
        let click = |keyboard: &mut Keyboard| {
            let (r, _) = keyboard.disabled.iter().find(|(_, h)| h.input == 1).unwrap();
            let (x, y) = r.center();
            assert!(keyboard.click_input(1, x, y));
        };
        rebuild(&mixer, &mut keyboard);
        click(&mut keyboard);
        assert_eq!(shared_hint(&mixer, &mut keyboard), Some("This control is currently unavailable."));
        // A live observer continues to publish unrelated changes while
        // the user reads the explanation for a disabled control.
        mixer.store_mut().apply([("/devices/0/outputs/4/DimOn".into(), true.into())]);
        rebuild(&mixer, &mut keyboard);
        assert_eq!(shared_hint(&mixer, &mut keyboard), Some("This control is currently unavailable."));
        mixer.store_mut().apply([("/devices/0/PanelControls".into(), Value::Null)]);
        rebuild(&mixer, &mut keyboard);
        assert_eq!(shared_hint(&mixer, &mut keyboard), None);
        click(&mut keyboard);
        // Model the next region list with a newly enabled right-hand switch.
        // The left card still has the same pair ID.
        keyboard.disabled.retain(|(_, h)| h.input == 0);
        assert_eq!(keyboard.disabled.len(), 1);
        assert_eq!(shared_hint(&mixer, &mut keyboard), None);
        assert!(keyboard.hint.is_none());
    }

    #[test]
    fn stock_link_follows_the_mixer_pair_on_both_physical_cards() {
        use ua_engine::{Snapshot, Store, Tree};
        let assets = assets();
        let mut tree = Tree::new();
        tree.set_value("/devices/7/DeviceTypeID", "Apollo x4".into());
        for index in 4..8 {
            let base = format!("/devices/7/inputs/{index}");
            tree.set_value(&format!("{base}/IOType"), "Mic".into());
            tree.set_value(&format!("{base}/preamps/0/Gain"), (20.0 + index as f64).into());
            tree.set_value(&format!("{base}/preamps/0/Phase"), (index == 5).into());
            if index >= 6 { tree.set_value(&format!("{base}/Stereo"), false.into()); }
        }
        let left = "/devices/7/inputs/4/Stereo";
        let right = "/devices/7/inputs/5/Stereo";
        for (leader, follower) in [(true, Some(false)), (true, None), (false, Some(true))] {
            let mut tree = tree.clone();
            tree.set_value(left, leader.into());
            if let Some(value) = follower { tree.set_value(right, value.into()); }
            let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
            mixer.select_panel_device(7);
            assert_eq!(mixer.surface_flag(right), follower);
            assert_eq!(mixer.panel_surface().inputs.len(), 4);
            let mut ui = Ui::new(&assets);
            for (strip, card) in input_cards(mixer.panel_surface(), true) {
                input(&mut ui, None, &mixer, strip, card, false, false, &mut Meters::default(), &mut vec![]);
                let active = |caption: &str| {
                    let rect = ui.list.items.iter().find_map(|draw| match draw {
                        Draw::Text { text, rect, .. } if text == caption && card.contains(rect.center().0, rect.center().1) => Some(*rect),
                        _ => None,
                    }).unwrap_or_else(|| panic!("missing {caption} on input {}", strip.index));
                    ui.list.items.iter().any(|draw| matches!(draw, Draw::Fill { rect: fill, color } if *fill == rect && *color == GREEN))
                };
                let gain = Rect::new(card.x + 14.0, 130.0, card.w - 28.0, 95.0);
                assert_eq!(ui.list.text_in(gain), Some(format!("{} dB", strip.index + 20)));
                assert_eq!(active("Ø Inv"), strip.index == 5);
                assert_eq!(active("Stereo link"), leader && strip.index < 6);
            }
            assert!(ui.hits.is_empty());
        }
    }

    #[test]
    fn stock_snapshot_mute_displays_readback_without_a_pointer_or_keyboard_action() {
        use ua_engine::{Snapshot, Store, Tree};
        use winit::keyboard::NamedKey;
        let assets = assets();
        let mut tree = Tree::new();
        for device in [2, 7] {
            let unit = format!("/devices/{device}");
            tree.set_value(&format!("{unit}/DeviceTypeID"), "Apollo x4".into());
            let mon = format!("{unit}/outputs/9");
            tree.set_value(&format!("{mon}/CRMonitorLevelTapered"), 0.5.into());
            tree.set_value(&format!("{mon}/Mute"), (device == 7).into());
        }
        let input = "/devices/7/inputs/4";
        tree.set_value(&format!("{input}/IOType"), "Mic".into());
        tree.set_value(&format!("{input}/preamps/0/Gain"), 24.0.into());
        tree.set_value(&format!("{input}/Mute"), true.into());
        let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        mixer.select_panel_device(7);
        for writes in [false, true] {
            mixer.store_mut().set_engine_writes(writes);
            let mut ui = Ui::new(&assets);
            let mut keyboard = Keyboard::default();
            draw(&mut ui, None, &mixer, mixer.panel_surface(), &mut Meters::default(), &mut keyboard);
            let red_mutes: Vec<_> = ui.list.items.iter().filter_map(|draw| match draw {
                Draw::Fill { rect, color } if *color == MUTE_FILL => ui.list.text_in(*rect),
                _ => None,
            }).collect();
            assert_eq!(red_mutes, ["MUTED", "MUTED"]);
            assert!(ui.hits.is_empty());
            assert!(keyboard.key(&ui.hits, NamedKey::Tab, false).is_empty());
            assert!(keyboard.key(&ui.hits, NamedKey::Enter, false).is_empty());
        }
    }

    #[test]
    fn peer_send_is_measured_separately_and_never_toggles_mute() {
        let assets = assets();
        let monitor = Rect::new(0., 0., 178., 32.);
        let mute = Rect::new(0., 38., 178., 32.);
        for (effective, send) in [(None, "Send unknown"), (Some(true), "Send on"), (Some(false), "Send off")] {
            for (bound, available, caption) in [(true, true, "UNMUTE"), (false, true, "UNMUTE"), (false, false, "MUTED")] {
                let mut ui = Ui::new(&assets);
                let id = ControlId { strip: "surface/0/peer/test".into(), control: Control::Mute };
                let mix = rack::model::InputMonitorMix {
                    monitoring: true, muted: true, effective, monitor: Button::default(),
                    mute: Button { id: bound.then(|| id.clone()), available },
                };
                input_mix(&mut ui, monitor, mute, mix, true, false);
                let button = mute.inset(104., 0., 0., 0.);
                assert_eq!(ui.list.text_in(Rect { w: 100., ..mute }).as_deref(), Some(send));
                assert_eq!(ui.list.text_in(button).as_deref(), Some(caption));
                assert_eq!(ui.hit_rect(&id), bound.then_some(button));
                assert_eq!(ui.hits.len(), usize::from(bound));
            }
        }
    }

    #[test]
    fn mute_caption_preserves_interactive_and_observer_grant_states() {
        use ua_engine::{Snapshot, Store, Tree};
        let assets = assets();
        let row = Rect::new(42.0, 422.0, 178.0, 42.0);
        let id = ControlId { strip: "panel".into(), control: Control::MonitorMute };
        for observer in [false, true] {
            let mut tree = Tree::new();
            tree.set_value("/devices/0/DeviceTypeID", "Apollo Twin MkII".into());
            if observer { tree.set_value("/devices/0/PanelReadOnly", true.into()); }
            let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
            if !observer { mixer.select_panel_device(0); }
            for (has_action, available, mute_only, muted_title) in [
                (true, true, false, "UNMUTE"),
                (false, true, false, if observer { "UNMUTE" } else { "MUTED" }),
                (false, false, false, if observer { "UNMUTE" } else { "MUTED" }),
                (false, false, true, "MUTED"),
            ] {
                for (muted, title) in [(None, "—"), (Some(false), "MUTE"), (Some(true), muted_title)] {
                    let mut ui = Ui::new(&assets);
                    let button = Button { id: has_action.then(|| id.clone()), available };
                    let muted_label = muted_label(&button, &mixer, mute_only);
                    mute_button(&mut ui, row, 78.0, muted, button, muted_label);
                    assert_eq!(ui.list.text_in(row).as_deref(), Some(title));
                    assert_eq!(ui.hit_rect(&id), (has_action && muted.is_some()).then_some(row));
                    let red = ui.list.items.iter().any(|d| matches!(d, Draw::Fill { color, .. } if *color == MUTE_FILL));
                    assert_eq!(red, muted == Some(true));
                }
            }
        }
    }
}
