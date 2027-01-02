//! A single modal editor for the owner's confirmed physical input insert.
use super::*;
use engine_model::{InputEditor, InputEffect, InputPositions};
mod catalog;
mod neve;
mod options;
mod power;
use plugin_ui::legacy::{LegacyEditor, SIZE};
use plugin_ui::catalog_panel::CatalogPanel;
use plugin_ui::{ParamSnapshot, ParamSource};
use rack::{Action, Draw};
use std::time::{Duration, Instant};

const HEADER: f32 = 34.;

// Reclaim vertical space for the controls on short displays.
fn margin(area: Rect) -> f32 {
    ((area.h - 200.) * 0.1).clamp(4., 12.)
}

fn face_height(area: Rect) -> f32 {
    (area.h - 2. * margin(area) - HEADER - options::FOOTER - 1.).max(0.)
}

#[derive(Default)]
pub struct Overlay {
    pub pages: Pages,
    editor: Option<Editor>,
    session: Option<u64>,
    power: Option<power::Change>,
    last_poll: Option<Instant>,
    pub revision: u64,
}

struct Editor {
    options: options::Options,
    input: usize,
    generation: u32,
    target: Arc<str>,
    effect: InputEffect,
    legacy: Option<(LegacyEditor, ParamSnapshot)>,
    neve: Option<plugin_ui::neve::NevePanel>,
    artwork: Option<CatalogPanel>,
    strip: Option<plugin_ui::neve::NeveStripPanel>,
    positions: InputPositions,
    last_bypassed: Option<bool>,
    drag: Option<(usize, u32)>,
    // Keep an accepted gesture on screen across a stale frame or a meter
    // update. It must never become the baseline for another DSP command.
    submitted: Option<(usize, u32, Instant)>,
    enabled: bool,
    can_meter: bool,
    sample: Option<(Option<u32>, u32, Instant)>,
}

pub fn belongs(id: &ControlId) -> bool {
    id.strip.starts_with("physical-insert/")
}

fn identity(anchor: &ControlId) -> Option<(usize, u32)> {
    let Control::Desktop(name) = &anchor.control else { return None };
    let (input, generation) = name.strip_prefix("input-edit ")?.split_once(' ')?;
    Some((input.parse().ok()?, generation.parse().ok()?))
}

fn current(mixer: &EngineMixer, input: usize, generation: u32) -> Option<InputEditor<'_>> {
    let desktop = mixer.desktop()?;
    if !mixer.panel_live() || desktop.recording() { return None; }
    desktop.input_fx(input)?.editor_for(generation)
}

impl Overlay {
    pub fn build(&mut self, ui: &mut Ui, mixer: &EngineMixer, anchor: Option<&ControlId>, area: Rect) {
        let slot = anchor.and_then(|anchor| {
            if let Some(preview) = self.preview(anchor, mixer) { return Some(preview); }
            let (i, g) = identity(anchor)?;
            let desktop = mixer.desktop()?;
            // A lost broker invalidates every hit. Keep only the face already
            // open in this session, using its last confirmed positions.
            if let Some(session) = self.session
                && desktop.control_session() == Some(session)
                && let Some(e) = self.editor.as_ref()
                && (e.input, e.generation) == (i, g)
                && let Some(bank) = desktop.input_fx(i)
                && bank.unknown && matches!(bank.alert, Some(("DSP disconnected", _)))
            {
                return Some((i, e.disconnected()));
            }
            if *anchor.strip != desktop.input_menu_id() {
                return None;
            }
            // The strip must still be physically present, even if a stale
            // desktop status survives longer than the panel's input list.
            ui.hit_rect(anchor)?;
            current(mixer, i, g).map(|fx| (i, fx))
        });
        let Some((input, fx)) = slot else {
            self.editor = None;
            self.revision = 0;
            return;
        };
        if self.editor.as_ref().is_none_or(|e| (e.input, e.generation, e.effect) != (input, fx.generation, fx.effect)) {
            self.editor = Some(Editor::new(input, fx));
        }
        self.session = mixer.desktop().and_then(|d| d.control_session());
        let switching = self.switching();
        let editor = self.editor.as_mut().unwrap();
        editor.options.bind_power(&ui.hits, input, fx);
        let start = ui.list.len();
        editor.draw_state(ui, area, fx, switching);
        if self.power.is_some() {
            ui.hits.retain(|hit| matches!(hit.id.control, Control::Desktop(_)));
        }
        self.revision = Self::revision(ui, start);
    }

    fn revision(ui: &Ui, start: usize) -> u64 {
        // All runtime rasters share a monotonic revision counter. A changed
        // knob can precede many unchanged images, including static artwork.
        ui.list.items[start..].iter().filter_map(|d| match d {
            Draw::Image { key, .. } => Some(ui.assets.images.runtime_revision(key)),
            _ => None,
        }).max().unwrap_or(0)
    }

    pub fn turning(&self) -> bool {
        self.editor.as_ref().is_some_and(|e| e.drag.is_some())
    }

    pub fn cancel(&mut self) {
        if let Some(e) = &mut self.editor {
            e.drag = None;
        }
    }

    fn meter_due(&self, now: Instant) -> Option<(usize, u32)> {
        let e = self.editor.as_ref()?;
        let due = self.last_poll.is_none_or(|last| now.duration_since(last) >= Duration::from_millis(200));
        (due && e.can_meter).then_some((e.input, e.generation))
    }

    pub fn poll(&mut self, model: &dyn MixerModel, now: Instant) {
        let Some((input, generation)) = self.meter_due(now) else { return };
        let Some(mixer) = observer(model) else { return };
        if current(mixer, input, generation).is_some_and(|fx| fx.can_meter()) {
            self.last_poll = Some(now);
            mixer.desktop().unwrap().request_input_control(input, generation, None);
        }
    }

    pub fn route(&mut self, model: &mut dyn MixerModel, anchor: Option<&ControlId>, action: &Action) -> bool {
        if self.pages.route(anchor, action) { return true; }
        if !belongs(action.id()) {
            return false;
        }
        if matches!(&action.id().control, Control::Desktop(name) if &**name == "input-dismiss") {
            return false;
        }
        let Some(e) = &mut self.editor else { return true };
        if e.target != action.id().strip || anchor.and_then(identity) != Some((e.input, e.generation)) {
            return true;
        }
        if let Action::Tap(id) = action
            && let Some(power) = e.options.power.as_ref()
            && *id == options::power_id(&e.target, power)
            && let Some(anchor) = anchor
        {
            model.pump();
            self.power = power::Change::begin(model, e, power, anchor);
            if self.power.is_some() {
                model.apply(&Action::Tap(power.clone()));
                e.options.open = false;
                e.options.power = None;
                e.enabled = false;
                e.drag = None;
            }
            return true;
        }
        if e.option(action) {
            return true;
        }
        let Some(edit) = e.edit(action) else { return true };
        // Drain queued receipts before committing. A newer meter/volume revision
        // is harmless, but never rebase the gesture on a changed position.
        model.pump();
        if let Some(mixer) = observer(model)
            && let Some(desktop) = mixer.desktop()
            && anchor.is_some_and(|id| *id.strip == desktop.input_menu_id())
            && let Some(fx) = current(mixer, e.input, e.generation)
            && fx.effect == e.effect
            && e.positions == fx.positions
            && fx.enabled()
            && desktop.request_input_control(e.input, e.generation, Some(edit))
        {
            e.submitted = Some((edit.0, edit.1, Instant::now()));
            e.enabled = false;
        }
        true
    }
}

impl Editor {
    fn new(input: usize, fx: InputEditor) -> Self {
        let panel = match fx.effect {
            InputEffect::Legacy1176 => "1176",
            InputEffect::Neve88 => "eq",
            InputEffect::Neve88Legacy => "eq-legacy",
            InputEffect::Catalog(key) => key,
        };
        let target: Arc<str> = format!("physical-insert/{panel}/{input}/{}", fx.generation).into();
        Self {
            options: Default::default(),
            input,
            generation: fx.generation,
            effect: fx.effect,
            legacy: (fx.effect == InputEffect::Legacy1176)
                .then(|| (LegacyEditor::for_input(target.clone()), ParamSnapshot::capture(&LegacyEditor::preview()))),
            neve: if fx.effect.is_neve() && fx.positions.len() == 5 {
                plugin_ui::neve::NevePanel::locate(fx.effect == InputEffect::Neve88Legacy)
            } else { None },
            strip: if fx.effect.is_neve() && fx.positions.len() > 5 {
                plugin_ui::neve::NeveStripPanel::locate(fx.effect == InputEffect::Neve88Legacy)
            } else { None },
            artwork: match fx.effect {
                InputEffect::Catalog(key) => CatalogPanel::locate(key).filter(|panel| panel.control_count() == fx.positions.len()),
                _ => None,
            },
            target,
            positions: fx.positions,
            last_bypassed: None,
            drag: None,
            submitted: None,
            enabled: fx.enabled(),
            can_meter: fx.can_meter(),
            sample: None,
        }
    }

    fn disconnected(&self) -> InputEditor<'static> {
        InputEditor {
            effect: self.effect, generation: self.generation, positions: self.positions,
            mode: "", slot: None, pending: true, reason: Some("DSP disconnected"),
            alert: Some(("DSP disconnected", "Signal unknown")), bypassed: self.last_bypassed.unwrap_or(false),
            neve_meter: false, needle: None, sample: None,
        }
    }

    fn button(&self, k: usize) -> bool {
        self.effect.maximum(k) == 1 || (self.effect == InputEffect::Legacy1176 && k == 4)
    }

    // A bank of ratio buttons shares a parameter with the full selector.
    // Keep the latter draggable even when individual ratios can be tapped.
    fn can_step(&self, k: usize) -> bool {
        self.button(k) || (self.artwork.is_some() && self.effect.catalog()["steps"][k]
            .as_array().is_some_and(|steps| steps.len() == self.effect.maximum(k) as usize + 1))
    }

    fn edit(&mut self, action: &Action) -> Option<(usize, u32)> {
        if !self.enabled {
            return None;
        }
        if let Action::Tap(ControlId { control: Control::Desktop(name), .. }) = action {
            let (direction, param) = name.split_once(' ')?;
            let k = param.parse::<usize>().ok()?;
            let step = *self.positions.get(k)?;
            let last = self.effect.maximum(k);
            return match direction {
                "step-up" if self.can_step(k) && step < last => Some((k, step + 1)),
                "step-down" if self.can_step(k) && step > 0 => Some((k, step - 1)),
                _ => None,
            };
        }
        if let Action::Tap(ControlId { control: Control::PluginStep(k, step), .. }) = action {
            let (k, step) = (*k as usize, u32::from(*step));
            let current = *self.positions.get(k)?;
            let last = self.effect.maximum(k);
            return (self.can_step(k) && step <= last && step != current).then_some((k, step));
        }
        let Control::PluginParam(k) = action.id().control else { return None };
        let k = k as usize;
        if k >= self.positions.len() || self.button(k) { return None; }
        match action {
            Action::GestureBegin(_) => self.drag = Some((k, self.positions[k])),
            Action::Reset(_, value) if self.drag.is_none() && value.is_finite() => {
                let target = self.effect.quantize(k, *value);
                return (target != self.positions[k]).then_some((k, target));
            }
            Action::Set(_, value) | Action::Reset(_, value) if value.is_finite() => {
                if let Some((i, pos)) = &mut self.drag
                    && *i == k
                {
                    *pos = self.effect.quantize(k, *value);
                }
            }
            Action::GestureEnd(_) => return self.drag.take().filter(|&(i, pos)| i == k && pos != self.positions[i]),
            _ => (),
        }
        None
    }

    fn meter(&mut self, fx: InputEditor, now: Instant) -> Option<u32> {
        let Some(n) = fx.needle else {
            self.sample = None;
            return None;
        };
        if self.sample.is_none_or(|(s, v, _)| (s, v) != (fx.sample, n)) {
            self.sample = Some((fx.sample, n, now));
        }
        (!fx.bypassed && now.duration_since(self.sample.unwrap().2) < Duration::from_secs(1)).then_some(n)
    }

    fn display_positions(&mut self, fx: InputEditor, now: Instant) -> InputPositions {
        if self.positions != fx.positions || !fx.enabled() {
            self.drag = None;
        }
        // A changed position, refusal or lost authority wins at once. If
        // a superseded revision never reached the owner, expire the preview.
        if self.positions != fx.positions || fx.bypassed || fx.reason.is_some()
            || self.submitted.is_some_and(|(_, _, start)| !fx.pending && now.duration_since(start) >= Duration::from_secs(2)) {
            self.submitted = None;
        }
        self.enabled = fx.enabled() && self.submitted.is_none();
        self.can_meter = fx.can_meter() && self.submitted.is_none();
        self.positions = fx.positions;
        let mut positions = fx.positions;
        if let Some((k, value)) = self.drag.or(self.submitted.map(|(i, v, _)| (i, v))) {
            positions[k] = value;
        }
        positions
    }

    #[cfg(test)]
    fn draw(&mut self, ui: &mut Ui, area: Rect, fx: InputEditor) {
        self.draw_state(ui, area, fx, false);
    }

    fn draw_state(&mut self, ui: &mut Ui, area: Rect, fx: InputEditor, switching: bool) {
        // A disconnect freezes the last confirmed settings. A missing
        // signal report is never evidence that the insert was bypassed.
        let uncertain = fx.reason == Some("DSP disconnected")
            || matches!(fx.alert, Some(("DSP disconnected", _) | (_, "Signal unknown")));
        if !uncertain && !switching {
            self.last_bypassed = Some(fx.bypassed);
        }
        let positions = self.display_positions(fx, Instant::now());
        let meter = self.meter(fx, Instant::now());
        let extended = fx.effect.is_neve() && positions.len() > 5;
        let generic = matches!(fx.effect, InputEffect::Catalog(_));
        let native = self.original();
        let extra = self.options_height();
        let bounds = area.inset(0., 0., 0., extra);
        let strip = self.strip.as_ref().filter(|_| native);
        let neve = self.neve.as_ref().filter(|_| native);
        let art = self.artwork.as_ref().filter(|_| native);
        let supplemental = art.filter(|_| self.options.supplemental)
            .and_then(|panel| catalog::artwork_size(panel, fx, bounds));
        // A resize or the drawer can temporarily crowd out the extra rows.
        // Keep the selected appearance and restore the rows once they fit.
        let art_only = native && (!self.options.supplemental || (art.is_some() && supplemental.is_none()));
        let artwork = art.and_then(|panel| {
            if art_only {
                let (w, h) = panel.size();
                let width = (bounds.w - 24.).clamp(0., w as f32);
                let height = face_height(bounds).min(h as f32 * width / w as f32);
                Some((panel, (width, height)))
            } else {
                supplemental.map(|size| (panel, size))
            }
        });
        if switching || !power::editable(fx) || self.submitted.is_some() {
            self.options.power = None;
        }
        let (width, height) = if generic {
            catalog::size(positions.len(), bounds)
        } else if extended {
            strip.filter(|_| art_only).map_or(neve::STRIP_SIZE, |p| p.size())
        } else {
            neve.map_or(SIZE, |panel| panel.size())
        };
        // The channel strip has text rows which can use the full height of
        // a narrow window. Its optional artwork handles its own aspect ratio.
        let (w, h) = if let Some((_, size)) = artwork {
            size
        } else if extended {
            ((bounds.w - 24.).clamp(0., width as f32), face_height(bounds).min(height as f32))
        } else {
            let scale = ((bounds.w - 24.) / width as f32).min(face_height(bounds) / height as f32).clamp(0., 1.);
            (width as f32 * scale, height as f32 * scale)
        };
        let (cx, cy) = area.center();
        // Grow down from the disclosure. Move the face only if the
        // expanded panel would otherwise run past the bottom margin.
        let bottom = options::FOOTER + 1.;
        let y = (cy + (HEADER - bottom - h) / 2.).min(bounds.max_y() - margin(bounds) - h - bottom);
        let face = Rect::new(cx - w / 2., y, w, h);
        let frame_w = w.max(284_f32.min((area.w - 24.).max(0.)));
        let footer = Rect::new(cx - frame_w / 2., face.max_y(), frame_w, options::FOOTER + extra);
        let body = footer.inset(-1., -HEADER - h, -1., -1.);
        ui.hits.clear();
        ui.fill(area, crate::overlay::DIM);
        ui.hit(area, action(&self.target, "input-dismiss"), HitKind::Tap);
        ui.fill(body, LINE);
        ui.fill(body.inset(1., 1., 1., 1.), CARD);
        ui.hit(body, action(&self.target, "input-body"), HitKind::Tap);
        let header = Rect::new(footer.x + 12., body.y, frame_w - 55., HEADER);
        let input = match fx.slot {
            Some(pos) => format!("Input {}  ·  Slot {}", self.input + 1, pos + 1),
            None => format!("Input {}", self.input + 1),
        };
        let title = extended || artwork.is_some();
        let stacked = title && header.w < if artwork.is_some() { 520. } else { 420. };
        let header = if stacked {
            fit_label(ui, Rect { h: 17., ..header }, fx.effect.title(), 13., TEXT, Align::Left);
            header.inset(0., 17., 0., 0.)
        } else { header };
        let narrow = header.w < 325.;
        let offset = if narrow { header.w * 0.47 } else if fx.slot.is_some() { 142. } else { 74. };
        fit_label(ui, Rect { w: offset, ..header }, &input, 15., TEXT, Align::Left);
        let (mode, tint) =
            if uncertain && self.last_bypassed.is_none() { ("Insert state unknown", RED) }
            else if uncertain && self.last_bypassed == Some(true) { ("Last confirmed · Bypassed", RED) }
            else if uncertain { ("Last confirmed settings", RED) }
            else if switching { ("Changing insert…", AMBER) }
            // Other live slots can still print effects. Let the owner's
            // signal line describe the route unless it explicitly says dry.
            else if fx.bypassed && fx.alert.is_some_and(|(_, signal)| {
                !signal.is_empty() && !signal.ends_with(" · Record dry")
            }) { ("Bypassed", AMBER) }
            else if fx.bypassed && fx.mode == "REC" && fx.slot.is_some() { ("Bypassed · Strip in REC", AMBER) }
            else if fx.bypassed { ("Bypassed · Record dry", AMBER) }
            else if fx.mode == "REC" { ("UAD REC · Print FX", RED) }
            else { ("UAD MON · Record dry", GREEN) };
        fit_label(ui, header.inset(offset, 0., 0., 0.), mode, 13., tint, Align::Left);
        if title && !stacked {
            fit_label(ui, header.inset(offset + 160., 0., 0., 0.), fx.effect.title(), 16., TEXT, Align::Right);
        }
        let chrome = ui.hits.len();
        let power;
        if let Some((panel, params)) = &mut self.legacy {
            for (i, pos) in positions.iter().copied().enumerate() {
                params.set(i as u16, pos as f64 / if i == 4 { 4. } else { 32768. });
            }
            let needle = meter.map_or(f32::NAN, |n| n as f32 / 65536.);
            panel.build_with_needle(ui, face, params, !fx.bypassed, needle);
            power = panel.power_rect(face, !fx.bypassed);
        } else if generic {
            power = catalog::draw(ui, face, &self.target, fx, positions, self.drag.map(|(i, _)| i), artwork.map(|(panel, _)| panel), art_only);
        } else if extended {
            let packet = if fx.neve_meter { meter.unwrap_or(0) } else { 0 };
            power = neve::strip(ui, face, &self.target, fx, packet, positions, self.drag.map(|(i, _)| i), strip, art_only);
        } else {
            neve::draw(ui, face, &self.target, fx, positions[..].try_into().unwrap(), self.drag.map(|(i, _)| i), neve);
            power = neve.and_then(|p| p.power_rect(face));
        }
        if fx.bypassed || fx.reason.is_some() {
            ui.hits.truncate(chrome);
            ui.fill(face, BASE.with_alpha(0.44));
        }
        if let (Some(rect), Some(id)) = (power, &self.options.power) {
            ui.hit(rect, options::power_id(&self.target, id), HitKind::Tap);
        }
        let close = Rect::new(footer.max_x() - 33., body.y + 3., 29., 27.);
        label(ui, close, "×", 21., TEXT, Align::Center);

        if !fx.bypassed && !switching && let Some(reason) = fx.reason && reason != "DSP disconnected" {
            let width = (reason.chars().count() as f32 * 8. + 28.).min(w);
            let banner = Rect::new(cx - width * 0.5, face.center().1 - 14., width, 28.);
            ui.fill(banner, BASE);
            fit_label(ui, banner.inset(6., 0., 6., 0.), reason, 13., AMBER, Align::Center);
        }
        self.draw_options(ui, area, footer, fx, switching || uncertain);
        ui.hit(close, action(&self.target, "input-dismiss"), HitKind::Tap);
    }
}

pub fn encoder(hit: &Hit) -> Option<Hit> {
    let (HitKind::Knob { value, span, .. } | HitKind::Horizontal { value, span, .. }) = hit.kind else { return None };
    if !belongs(&hit.id) {
        return None;
    }
    let Control::PluginParam(k) = hit.id.control else { return None };
    let effect = match hit.id.strip.split('/').nth(1)? {
        "eq" => InputEffect::Neve88,
        "eq-legacy" => InputEffect::Neve88Legacy,
        key => InputEffect::lookup(key)?,
    };
    let k = k as usize;
    if k >= effect.count() || effect.maximum(k) == 1 || (effect == InputEffect::Legacy1176 && k == 4) {
        return None;
    }
    let steps = u16::try_from(effect.maximum(k) / effect.stride(k)).ok()?;
    // Wheel ticks move between grid cells, even from a substituted factory default.
    let value = (value * f64::from(steps)).round() / f64::from(steps);
    Some(Hit { kind: HitKind::Encoder { value, span, steps }, ..hit.clone() })
}

pub fn step_button(hit: &Hit, up: bool) -> Vec<Action> {
    let Control::PluginStep(k, _) = hit.id.control else { return vec![] };
    let direction = if up { "step-up" } else { "step-down" };
    vec![Action::Tap(action(&hit.id.strip, &format!("{direction} {k}")))]
}

#[cfg(test)]
mod tests {
    use super::*;
    use rack::Interaction;
    use winit::keyboard::NamedKey;

    const AREA: Rect = Rect::new(0., 0., 960., 570.);
    pub(super) const FX: InputEditor<'static> = InputEditor {
        effect: InputEffect::Legacy1176,
        bypassed: false,
        generation: 17,
        slot: None,
        positions: InputPositions::new([16384, 20480, 16384, 21823, 0]),
        sample: Some(31),
        alert: None,
        neve_meter: false,
        needle: Some(49152),
        pending: false,
        reason: None,
        mode: "MON",
    };

    fn extended(effect: InputEffect) -> InputEditor<'static> {
        let mut positions = match effect {
            InputEffect::Neve88 => InputPositions::new([0; 39]),
            InputEffect::Neve88Legacy => InputPositions::new([0; 38]),
            _ => unreachable!(),
        };
        for (k, pos) in positions.iter_mut().enumerate() {
            *pos = effect.default_position(k);
        }
        InputEditor { effect, slot: Some(2), positions, mode: "REC", ..FX }
    }

    fn bank<const N: usize>(key: &str) -> InputEditor<'static> {
        let effect = InputEffect::lookup(key).unwrap();
        assert_eq!(effect.count(), N);
        let positions = InputPositions::new(std::array::from_fn::<_, N, _>(|i| effect.default_position(i)));
        InputEditor { effect, positions, slot: Some(1), ..FX }
    }

    #[test]
    fn only_a_changed_knob_gets_a_new_revision_even_before_other_images() {
        let assets = assets();
        let mut fx = bank::<5>("1176se");
        let mut editor = Editor::new(0, fx);
        editor.artwork = None;
        let mut draw = |fx| {
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, AREA, fx);
            let images = ui.list.items.iter().filter_map(|draw| match draw {
                Draw::Image { key, .. } => Some(assets.images.runtime_revision(key)),
                _ => None,
            }).collect::<Vec<_>>();
            (Overlay::revision(&ui, 0), images)
        };
        let old = draw(fx);
        assert!(old.1.len() > 1);
        assert_eq!(draw(fx), old);
        fx.positions[0] = if fx.positions[0] == 0 { 32768 } else { 0 };
        let new = draw(fx);
        assert!(new.0 > old.0);
        assert_ne!(old.1[0], new.1[0]);
        assert_eq!(old.1[1..], new.1[1..]);
        assert_eq!(draw(InputEditor { pending: true, ..fx }), new);
    }

    #[test]
    fn appearance_without_artwork_stays_on_open_apollo_below_the_face() {
        let assets = assets();
        let fx = bank::<22>("moogxl");
        let mut editor = Editor::new(0, fx);
        editor.artwork = None;
        for area in [AREA, Rect::new(75., 58., 308., 245.)] {
            let mut closed = Ui::new(&assets);
            editor.draw(&mut closed, area, fx);
            let mut keyboard = Keyboard::default();
            keyboard.key(&closed.hits, NamedKey::Tab, true);
            keyboard.key(&closed.hits, NamedKey::Tab, true);
            assert!(editor.option(&keyboard.key(&closed.hits, NamedKey::Enter, false)[0]));
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, area, fx);
            let labels = super::super::tests::labels(&ui);
            for name in ["Appearance", "Original", "Open Apollo"] {
                assert!(labels.contains(&name));
            }
            let rect = |name| ui.hit_rect(&action(&editor.target, name));
            let body = rect("input-body").unwrap();
            let button = rect("options").unwrap();
            let selected = rect("open-apollo").unwrap();
            assert!(rect("original").is_none());
            assert!(body.y >= area.y && body.max_y() <= area.max_y());
            assert!(button.x < body.x + 10. && button.max_y() <= selected.y);
            assert!(selected.max_y() <= body.max_y() && selected.max_x() <= body.max_x());
            assert!(ui.list.items.iter().any(|d| matches!(d,
                Draw::Fill { rect, color } if *color == GREEN && *rect == selected.inset(1., 1., 1., 1.)
            )));
            for hit in &ui.hits[2..2 + fx.positions.len()] {
                assert!(hit.rect.max_y() <= button.y);
                let (x, y) = hit.rect.center();
                let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                assert_eq!(click[0].id(), &hit.id);
            }
            keyboard.key(&ui.hits, NamedKey::Tab, false);
            let select = keyboard.key(&ui.hits, NamedKey::Space, false);
            assert_eq!(select[0].id(), &action(&editor.target, "open-apollo"));
            assert!(editor.option(&select[0]));
            assert!(editor.options.open && !editor.original());
            assert!(editor.option(&Action::Tap(action(&editor.target, "input-body"))));
            assert!(!editor.options.open);
        }
    }

    #[test]
    fn options_use_only_the_current_slots_power_hit_and_leave_knobs_accessible() {
        let assets = assets();
        let fx = bank::<5>("1176se");
        let mut editor = Editor::new(0, fx);
        editor.artwork = None;
        let mut ui = Ui::new(&assets);
        let id = action("desktop-17", "input-fx 0 1 bypass");
        for hit in [action("desktop-17", "input-fx 0 0 bypass"), id.clone()] {
            ui.hit(AREA, hit, HitKind::Tap);
        }
        editor.options.bind_power(&ui.hits, 0, fx);
        assert_eq!(editor.options.power.as_ref(), Some(&id));
        editor.draw(&mut ui, AREA, fx);
        assert!(!super::super::tests::labels(&ui).contains(&"Bypass"));
        let (x, y) = ui.hit_rect(&action(&editor.target, "options")).unwrap().center();
        let open = Interaction::default().pointer_down(&ui.hits, x, y, false);
        assert!(editor.option(&open[0]));
        let mut menu = Ui::new(&assets);
        editor.draw(&mut menu, AREA, fx);
        let knob = menu.hits.iter().find(|h| matches!(h.id.control, Control::PluginParam(_))).unwrap();
        let power = options::power_id(&editor.target, &id);
        let (x, y) = menu.hit_rect(&power).unwrap().center();
        assert_eq!(crate::input::wheel_actions(&menu.hits, x, y, 1., false, false), Some(vec![]));

        let mut overlay = Overlay { editor: Some(editor), ..Default::default() };
        let mut model = rack::PreviewMixer::default();
        let anchor = action("input-menu-7", "input-edit 0 17");
        assert!(overlay.route(&mut model, Some(&anchor), &Action::GestureBegin(knob.id.clone())));
        assert!(overlay.turning());
        let mut busy = Ui::new(&assets);
        overlay.editor.as_mut().unwrap().draw(&mut busy, AREA, InputEditor { pending: true, ..fx });
        assert!(!overlay.turning());
        assert!(busy.hit_rect(&power).is_none());
        assert!(overlay.close_options());
        assert!(!overlay.close_options());
    }

    #[test]
    fn editor_body_and_power_taps_stay_local_even_when_the_owner_is_gone() {
        let assets = assets();
        let mut editor = Editor::new(0, FX);
        let mut ui = Ui::new(&assets);
        let strip = action("desktop-17", "input-fx 0 bypass");
        editor.options.power = Some(strip.clone());
        editor.options.show_power = true;
        let mut overlay = Overlay::default();
        let anchor = action("input-menu-7", "input-edit 0 17");
        let mut model = rack::PreviewMixer::default();
        let body = action(&editor.target, "input-body");
        let power = options::power_id(&editor.target, &strip);
        editor.draw(&mut ui, AREA, FX);
        overlay.editor = Some(editor);
        let rect = ui.hit_rect(&body).unwrap();
        let body_tap = Interaction::default().pointer_down(&ui.hits, rect.x + 5., rect.y + 5., false);
        assert_eq!(body_tap, [Action::Tap(body)]);
        assert!(overlay.route(&mut model, Some(&anchor), &body_tap[0]));
        let editor = overlay.editor.as_mut().unwrap();
        editor.options.open = true;
        let mut menu = Ui::new(&assets);
        editor.draw(&mut menu, AREA, FX);
        let (x, y) = menu.hit_rect(&power).unwrap().center();
        let taps = Interaction::default().pointer_down(&menu.hits, x, y, false);
        assert_eq!(taps, [Action::Tap(power)]);
        assert!(overlay.route(&mut model, Some(&anchor), &taps[0]));
        assert!(overlay.editor.is_some() && !overlay.switching());
    }

    #[test]
    fn bypass_reason_allows_only_the_current_strips_resume_hit() {
        let assets = assets();
        let fx = InputEditor { bypassed: true, reason: Some("Bypassed"), slot: Some(1), ..FX };
        let mut editor = Editor::new(0, fx);
        let id = action("desktop-17", "input-fx 0 1 resume");
        let hit = options::power_id(&editor.target, &id);
        for allowed in [true, false] {
            let mut ui = Ui::new(&assets);
            ui.hit(AREA, action("desktop-17", "input-fx 0 0 resume"), HitKind::Tap);
            if allowed { ui.hit(AREA, id.clone(), HitKind::Tap); }
            editor.options.bind_power(&ui.hits, 0, fx);
            editor.options.open = true;
            editor.draw(&mut ui, AREA, fx);
            assert_eq!(ui.hit_rect(&hit).is_some(), allowed);
            assert!(!editor.enabled);
            assert!(ui.hits.iter().all(|h| matches!(h.id.control, Control::Desktop(_))));
        }
        assert!(!power::editable(InputEditor { bypassed: false, ..fx }));
        assert!(!power::editable(InputEditor { pending: true, ..fx }));
        assert!(!power::editable(InputEditor { reason: Some("Read only"), ..fx }));
    }

    #[test]
    fn pending_parameter_keeps_the_same_layout_and_no_shortcut_bar() {
        let assets = assets();
        for fx in [
            FX,
            InputEditor { effect: InputEffect::Neve88, ..FX },
            extended(InputEffect::Neve88Legacy),
        ] {
            let mut editor = Editor::new(0, fx);
            editor.options.custom = true;
            let mut idle = Ui::new(&assets);
            editor.draw_state(&mut idle, AREA, fx, false);
            let mut waiting = Ui::new(&assets);
            editor.draw_state(&mut waiting, AREA, InputEditor { pending: true, ..fx }, false);
            assert!(!editor.enabled);
            assert_eq!(idle.list.items, waiting.list.items);
            let body = idle.hit_rect(&action(&editor.target, "input-body")).unwrap();
            assert!((body.center().1 - AREA.center().1).abs() < 0.1);
            let labels = super::super::tests::labels(&idle);
            assert!(labels.iter().all(|l| !l.contains("Drag or scroll") && !l.contains("Tab and arrows")));
            let mut refused = Ui::new(&assets);
            editor.draw(&mut refused, AREA, InputEditor { reason: Some("Change declined"), ..fx });
            assert!(super::super::tests::labels(&refused).contains(&"Change declined"));
        }
    }

    #[test]
    fn pending_power_never_promises_a_dry_or_processed_recording() {
        let assets = assets();
        for bypassed in [false, true] {
            let fx = InputEditor { mode: "REC", pending: true, bypassed, ..FX };
            let mut editor = Editor::new(0, fx);
            let mut ui = Ui::new(&assets);
            editor.draw_state(&mut ui, AREA, fx, true);
            let labels = super::super::tests::labels(&ui);
            assert!(labels.contains(&"Changing insert…"));
            assert!(!labels.contains(&"Waiting for confirmation…"));
            assert!(!labels.contains(&"Plug-in deactivated"));
            assert!(!labels.iter().any(|label| label.contains("Record dry") || label.contains("Print FX")));
        }
    }

    #[test]
    #[ignore = "requires locally imported 1176 artwork"]
    fn installed_1176_meter_off_and_gr_use_only_confirmed_strip_actions() {
        let assets = assets();
        let mut editor = Editor::new(0, FX);
        assert!(editor.available_art());
        let mut previous = None;
        for (bypassed, command) in [(false, "bypass"), (true, "resume")] {
            let fx = InputEditor { bypassed, reason: bypassed.then_some("Bypassed"), ..FX };
            let mut ui = Ui::new(&assets);
            let strip = action("desktop-17", &format!("input-fx 0 {command}"));
            ui.hit(AREA, strip.clone(), HitKind::Tap);
            editor.options.bind_power(&ui.hits, 0, fx);
            editor.draw(&mut ui, AREA, fx);
            let power = options::power_id(&editor.target, &strip);
            let rect = ui.hit_rect(&power).unwrap();
            assert_ne!(previous, Some(rect));
            previous = Some(rect);
            let (x, y) = rect.center();
            assert_eq!(Interaction::default().pointer_down(&ui.hits, x, y, false), [Action::Tap(power.clone())]);
            if bypassed {
                assert!(ui.hits.iter().all(|h| matches!(h.id.control, Control::Desktop(_))));
            }
            let mut locked = Ui::new(&assets);
            editor.draw(&mut locked, AREA, InputEditor { reason: Some("Read only"), ..fx });
            assert!(locked.hit_rect(&power).is_none());
        }
    }

    #[test]
    #[ignore = "requires locally imported optical collection"]
    fn installed_optical_controls_follow_the_selected_slot() {
        for fx in [
            bank::<4>("gray"), bank::<4>("grayst"), bank::<4>("silver"),
            bank::<4>("silverst"), bank::<3>("la2"), bank::<3>("la2st"),
            bank::<3>("la2a"), bank::<3>("la2ast"),
        ] {
            check_installed_controls(fx, None);
        }
    }

    #[test]
    #[ignore = "requires locally imported Rev A, AE and SE"]
    fn installed_fet_controls_follow_the_selected_slot() {
        for fx in [
            bank::<5>("reva"), bank::<5>("revast"), bank::<5>("ae"), bank::<5>("aest"),
            bank::<5>("1176se"), bank::<5>("1176sest"),
        ] {
            check_installed_controls(fx, None);
        }
    }

    #[test]
    #[ignore = "requires locally imported Raw artwork"]
    fn installed_pedal_uses_the_same_power_control_at_both_switches() {
        for key in ["raw", "rawst"] {
            check_installed_controls(bank::<5>(key), Some((520, 440)));
        }
    }

    #[test]
    #[ignore = "requires locally imported filter, preamp and bass artwork"]
    fn installed_filter_and_bass_clicks_respect_the_selected_slot() {
        let assets = assets();
        for mut fx in [bank::<16>("moog"), bank::<15>("moogse"), bank::<5>("ua610b"), bank::<16>("subsynth")] {
            let effect = fx.effect;
            let mut editor = Editor::new(1, fx);
            editor.options.supplemental = true;
            assert!(editor.artwork.is_some(), "{effect:?}");
            for area in [AREA, Rect::new(42., 15., 480., 340.)] {
                let mut ui = Ui::new(&assets);
                editor.draw(&mut ui, area, fx);
                let hits = &ui.hits[2..ui.hits.len() - 2];
                let (regions, cells) = hits.split_at(hits.len() - effect.count());
                assert!(!regions.is_empty(), "{effect:?}");
                let mut seen = vec![false; cells.len()];
                for hit in regions {
                    assert_eq!(hit.id.strip, editor.target);
                    let (x, y) = hit.rect.center();
                    let index = match hit.id.control {
                        Control::PluginStep(i, value) => {
                            let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                            assert_eq!(editor.edit(&click[0]), Some((i as usize, u32::from(value))));
                            i as usize
                        }
                        Control::PluginParam(i) => {
                            assert_eq!(hit.id, cells[i as usize].id);
                            i as usize
                        }
                        _ => panic!("unexpected filter hit"),
                    };
                    assert!(area.contains(x, y));
                    seen[index] = true;
                }
                assert!(seen.iter().all(|visible| *visible), "{effect:?}");
                if effect == InputEffect::Catalog("subsynth") {
                    let solo = regions.iter().find(|h| h.id.control == Control::PluginStep(8, 2)).unwrap();
                    let (x, y) = solo.rect.center();
                    fx.positions[8] = 2;
                    let mut updated = Ui::new(&assets);
                    editor.draw(&mut updated, area, fx);
                    let click = Interaction::default().pointer_down(&updated.hits, x, y, false);
                    assert_eq!(editor.edit(&click[0]), Some((8, 0)));
                    fx.positions[8] = 0;
                }
            }
        }
    }

    #[test]
    #[ignore = "requires locally imported EQ artwork"]
    fn installed_eq_controls_follow_the_selected_slot() {
        for (fx, size) in [
            (bank::<3>("eqp"), (950, 264)),
            (bank::<7>("pultecpro"), (950, 454)),
            (bank::<8>("maag"), (545, 136)),
            (bank::<6>("helios"), (545, 110)),
        ] {
            check_installed_controls(fx, Some(size));
        }
    }

    fn check_reverb_slider(editor: &mut Editor, hits: &[Hit], hit: &Hit, i: usize, span: f32) {
        let (x, y) = hit.rect.center();
        let mut mouse = Interaction::default();
        let mut actions = mouse.pointer_down(hits, x, y, false);
        assert!(mouse.is_dragging_horizontal());
        actions.extend(mouse.pointer_move(x, y - 100., false));
        actions.extend(mouse.pointer_up());
        assert!(actions.iter().all(|a| editor.edit(a).is_none()));

        // Shift affects only the second quarter-track, even with vertical drift.
        let mut actions = mouse.pointer_down(hits, x, y, false);
        actions.extend(mouse.pointer_move(x + span * 0.25, y, false));
        actions.extend(mouse.pointer_move(x + span * 0.50, y + 100., true));
        actions.extend(mouse.pointer_up());
        assert_eq!(actions.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [(i, [12288, 8192][i])]);

        mouse.mods.alt = true;
        let reset = mouse.pointer_down(hits, x, y, false);
        assert!(matches!(&reset[..], [Action::GestureBegin(_), Action::Reset(id, value), Action::GestureEnd(_)]
            if *id == hit.id && *value == editor.positions[i] as f64 / 32768.));

        let mut keyboard = Keyboard::default();
        assert!(keyboard.hover(hits, x, y));
        for fine in [false, true] {
            let wheel = crate::input::wheel_actions(hits, x, y, 1., fine, false).unwrap();
            let arrow = keyboard.key(hits, NamedKey::ArrowRight, fine);
            assert_eq!(arrow, wheel);
            assert_eq!(wheel.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [(i, [8192, 4096][i])]);
        }
    }

    // Exercise the common editor on synthetic host banks. A bank here
    // doesn't imply that a physical input route is available for that title.
    #[test]
    #[ignore = "requires imported XL, Oxford and RealVerb-Pro panels"]
    fn installed_filter_oxford_and_reverb_faces_edit_only_their_host_bank() {
        let assets = assets();
        for fx in [
            bank::<22>("moogxl"), bank::<22>("moogxlst"), bank::<7>("inflator"), bank::<7>("inflatorst"),
            bank::<19>("envolution"), bank::<19>("envolutionst"), bank::<5>("realverb"), bank::<5>("realverbst"),
        ] {
            let effect = fx.effect;
            let mut editor = Editor::new(1, fx);
            assert!(editor.original(), "{effect:?}");
            for area in [AREA, Rect::new(20., 15., 480., 340.)] {
                editor.options.open = true;
                let mut ui = Ui::new(&assets);
                editor.draw(&mut ui, area, fx);
                let mut seen = vec![false; effect.count()];
                let mut sliders = Vec::new();
                let footer = ui.hit_rect(&action(&editor.target, "options")).unwrap();
                for hit in &ui.hits {
                    let i = match hit.id.control {
                        Control::PluginStep(i, _) | Control::PluginParam(i) => i as usize,
                        _ => continue,
                    };
                    let (x, y) = hit.rect.center();
                    assert!(area.contains(x, y) && hit.rect.max_y() <= footer.y);
                    let mut mouse = Interaction::default();
                    let mut actions = mouse.pointer_down(&ui.hits, x, y, false);
                    assert_eq!(actions[0].id(), &hit.id, "{effect:?} {i}");
                    let current = fx.positions[i];
                    let direction = if current < effect.maximum(i) / 2 { 1. } else { -1. };
                    if let HitKind::Horizontal { span, .. } = hit.kind {
                        sliders.push(i);
                        check_reverb_slider(&mut editor, &ui.hits, hit, i, span);
                        actions.extend(mouse.pointer_move(x + hit.rect.w * 0.25 * direction, y, false));
                    } else {
                        actions.extend(mouse.pointer_move(x, y - 100. * direction, false));
                    }
                    actions.extend(mouse.pointer_up());
                    let edits = actions.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>();
                    if let Control::PluginStep(_, step) = hit.id.control && u32::from(step) == current {
                        assert!(edits.is_empty());
                    } else {
                        assert_eq!(edits.len(), 1, "{effect:?} {i} {actions:?}");
                        assert_eq!(edits[0].0, i);
                        assert_ne!(edits[0].1, current);
                        if matches!(hit.kind, HitKind::Horizontal { .. }) {
                            assert!(edits[0].1.abs_diff(current) > effect.maximum(i) / 5);
                        }
                        seen[i] = true;
                    }
                }
                assert!(seen.iter().all(|v| *v), "{effect:?} {seen:?}");
                if matches!(effect, InputEffect::Catalog("realverb" | "realverbst")) {
                    assert_eq!(sliders, [0, 1]);
                }
                for name in ["open-apollo", "original"] {
                    let id = action(&editor.target, name);
                    let (x, y) = ui.hit_rect(&id).unwrap().center();
                    let disclosure = ui.hit_rect(&action(&editor.target, "options")).unwrap();
                    assert!(y > disclosure.max_y());
                    let press = Interaction::default().pointer_down(&ui.hits, x, y, false);
                    assert!(editor.option(&press[0]));
                    assert_eq!(editor.original(), name == "original");
                    assert_eq!(editor.positions, fx.positions);
                    ui = Ui::new(&assets);
                    editor.draw(&mut ui, area, fx);
                }
            }
        }
    }

    #[test]
    #[ignore = "requires imported Moog XL artwork"]
    fn installed_compact_xl_keeps_original_artwork_while_options_hide_the_extra_rows() {
        let assets = assets();
        let area = Rect::new(20., 15., 480., 340.);
        for fx in [bank::<22>("moogxl"), bank::<22>("moogxlst")] {
            let mut editor = Editor::new(1, fx);
            let tiny = Rect::new(0., 0., 320., 200.);
            editor.options.open = true;
            let mut menu = Ui::new(&assets);
            editor.draw(&mut menu, tiny, fx);
            assert!(menu.hit_rect(&action(&editor.target, "supplemental")).is_none());
            assert!(menu.hit_rect(&action(&editor.target, "open-apollo")).is_some());
            editor.options.open = false;
            editor.options.supplemental = true;
            for (bounds, rows) in [(tiny, false), (tiny, false), (area, true), (area, false), (area, true)] {
                let mut ui = Ui::new(&assets);
                editor.draw(&mut ui, bounds, fx);
                assert!(ui.list.items.iter().any(|draw| matches!(draw, Draw::Image { .. })));
                assert_eq!(super::super::tests::labels(&ui).contains(&"Filt Cutoff"), rows);
                let (x, y) = ui.hit_rect(&action(&editor.target, "options")).unwrap().center();
                let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                assert!(editor.option(&click[0]));
            }
        }
    }

    fn check_installed_controls(mut fx: InputEditor, size: Option<(u32, u32)>) {
        let assets = assets();
        let effect = fx.effect;
        let mut editor = Editor::new(1, fx);
        let panel = editor.artwork.as_ref().unwrap_or_else(|| panic!("missing artwork for {effect:?}"));
        if let Some(size) = size {
            assert_eq!(panel.size(), size);
        }
        assert!(!editor.can_meter);
        let InputEffect::Catalog(key) = effect else { unreachable!() };
        assert_eq!(&*editor.target, format!("physical-insert/{key}/1/17"));
        let mut native = Ui::new(&assets);
        editor.draw(&mut native, AREA, fx);
        let labels = super::super::tests::labels(&native);
        assert!(labels.contains(&"Options ▾") && !labels.contains(&"Show controls"));
        assert!(!labels.contains(&effect.catalog()["labels"][0].as_str().unwrap()));
        let mut keyboard = Keyboard::default();
        keyboard.key(&native.hits, NamedKey::Tab, true);
        keyboard.key(&native.hits, NamedKey::Tab, true);
        assert!(editor.option(&keyboard.key(&native.hits, NamedKey::Enter, false)[0]));
        let mut menu = Ui::new(&assets);
        editor.draw(&mut menu, AREA, fx);
        assert!(super::super::tests::labels(&menu).contains(&"Show controls"));
        assert!(menu.hits.iter().any(|hit| matches!(hit.id.control, Control::PluginParam(_))));
        for name in ["original", "open-apollo", "open-apollo", "original"] {
            let id = action(&editor.target, name);
            let (x, y) = menu.hit_rect(&id).unwrap().center();
            let click = Interaction::default().pointer_down(&menu.hits, x, y, false);
            assert_eq!(click[0].id(), &id);
            assert!(editor.option(&click[0]));
            assert_eq!(editor.original(), name == "original");
            assert!(editor.options.open);
            menu = Ui::new(&assets);
            editor.draw(&mut menu, AREA, fx);
            assert_eq!(menu.hit_rect(&action(&editor.target, "supplemental")).is_some(), editor.original());
        }
        assert!(editor.option(&Action::Tap(action(&editor.target, "supplemental"))));
        assert!(editor.options.supplemental && !editor.options.open);
        for area in [AREA, Rect::new(42., 15., 480., 340.), Rect::new(75., 58., 308., 245.)] {
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, area, fx);
            let labels = super::super::tests::labels(&ui);
            assert!(labels.contains(&effect.title()) && labels.contains(&"Input 2  ·  Slot 2"));
            let hits = &ui.hits[2..ui.hits.len() - 2];
            let (regions, cells) = hits.split_at(hits.len() - effect.count());
            let art = ui.list.items.iter().find_map(|draw| match draw {
                Draw::Image { dst, .. } => Some(*dst),
                _ => None,
            }).expect("artwork image");
            if let Some((w, h)) = size {
                assert!((art.w / art.h - w as f32 / h as f32).abs() < 0.001);
            }
            assert!(art.y >= area.y && art.max_y() <= cells[0].rect.y);
            assert!(art.x >= area.x && art.max_x() <= area.max_x());
            let mut keyboard = Keyboard::default();
            for (i, cell) in cells.iter().enumerate() {
                let name = effect.catalog()["labels"][i].as_str().unwrap();
                assert!(ui.list.items.iter().any(|draw| matches!(draw,
                    Draw::Text { text, style, rect, .. } if text == name && (size.is_none() || style.size >= 10.) && {
                        let (x, y) = rect.center();
                        cell.rect.contains(x, y)
                    }
                )), "{name} in {area:?}");
                assert!(cell.rect.h >= 40.);
                keyboard.key(&ui.hits, NamedKey::Tab, false);
                let up = fx.positions[i] < effect.maximum(i);
                let key = if up { NamedKey::ArrowUp } else { NamedKey::ArrowDown };
                let edits = keyboard.key(&ui.hits, key, true);
                let changes = edits.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>();
                assert_eq!(changes.len(), 1);
                assert_eq!(changes[0].0, i);
            }
            keyboard.key(&ui.hits, NamedKey::Tab, false);
            keyboard.key(&ui.hits, NamedKey::Tab, false);
            assert_eq!(keyboard.key(&ui.hits, NamedKey::Enter, false)[0].id(), &ui.hits.last().unwrap().id);
            if matches!(key, "reva" | "revast" | "ae" | "aest" | "1176se" | "1176sest") {
                let last = effect.maximum(4);
                let se = last == 4;
                assert_eq!(regions.len(), if se { 9 } else { 8 });
                if se { assert!(labels.contains(&"ALL")); }
                for step in u16::from(!se)..=4 {
                    assert!(regions.iter().any(|h| h.id.control == Control::PluginStep(4, step)));
                }
                let id = &cells[4].id;
                for step in 0..=last {
                    editor.edit(&Action::GestureBegin(id.clone()));
                    editor.edit(&Action::Set(id.clone(), step as f64 / last as f64));
                    let edit = editor.edit(&Action::GestureEnd(id.clone()));
                    assert_eq!(edit, (step != fx.positions[4]).then_some((4, step)));
                }
            } else {
                assert_eq!(regions.len(), effect.count() + usize::from(matches!(key, "raw" | "rawst")));
            }
            for (index, hit) in regions.iter().enumerate() {
                // Raw's momentary footswitch and its power toggle share one parameter.
                let index = if matches!(key, "raw" | "rawst") && index == 5 { 4 } else { index };
                assert_eq!(hit.id.strip, editor.target);
                let (x, y) = hit.rect.center();
                assert!(area.contains(x, y));
                match hit.id.control {
                    Control::PluginStep(k, step) => {
                        if size.is_some() {
                            assert_eq!(k as usize, index);
                            assert_eq!(effect.maximum(index), 1);
                            assert_eq!(step, 1 - fx.positions[index] as u16);
                        }
                        let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                        let change = (k as usize, u32::from(step));
                        assert_eq!(editor.edit(&click[0]), (fx.positions[change.0] != change.1).then_some(change));
                        if size.is_some() {
                            let mut confirmed = fx;
                            confirmed.positions[index] = change.1;
                            let mut updated = Ui::new(&assets);
                            editor.draw(&mut updated, area, confirmed);
                            let click = Interaction::default().pointer_down(&updated.hits, x, y, false);
                            assert_eq!(editor.edit(&click[0]), Some((index, fx.positions[index])));
                            editor.draw(&mut Ui::new(&assets), area, fx);
                        }
                    }
                    Control::PluginParam(k) => {
                        let i = k as usize;
                        if size.is_some() { assert_eq!(i, index); }
                        assert!(effect.maximum(i) > 1);
                        assert_eq!(hit.id, cells[i].id);
                        let stride = effect.stride(i);
                        let cell = (fx.positions[i] + stride / 2) / stride;
                        let up = cell < effect.maximum(i) / stride;
                        let delta = if up { 1. } else { -1. };
                        let wheel = crate::input::wheel_actions(&ui.hits, x, y, delta, true, false).unwrap();
                        let edits = wheel.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>();
                        assert_eq!(edits.len(), 1);
                        assert_eq!(edits[0].0, i);
                        if size.is_some() {
                            assert_eq!(edits[0].1, stride * if up { cell + 1 } else { cell - 1 });
                        }
                    }
                    _ => panic!("unexpected artwork control"),
                }
            }
        }
        // One 64px readout and the minimum 48px artwork now fit at
        // 181px. Taller readouts wait for more space, keeping the face.
        for height in [180., 182.] {
            let area = Rect::new(42., 15., 480., height);
            let mut short = Ui::new(&assets);
            editor.draw(&mut short, area, fx);
            let art = short.list.items.iter().find_map(|draw| match draw {
                Draw::Image { dst, .. } => Some(*dst),
                _ => None,
            }).expect("Original must survive a short window");
            let rows = super::super::tests::labels(&short).contains(&effect.catalog()["labels"][0].as_str().unwrap());
            assert!(art.y >= area.y && art.max_y() <= area.max_y());
            if key == "eqp" {
                assert_eq!(rows, height == 182.);
            }
            if rows {
                assert_eq!(height, 182.);
                assert!(short.hits.len() > effect.count() + 4);
            } else {
                assert_eq!(short.hits.len(), native.hits.len());
            }
        }
        fx.bypassed = true;
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, fx);
        assert_eq!(ui.hits.len(), 4);
    }

    #[test]
    fn catalog_editors_show_named_positions_and_edit_the_confirmed_grid() {
        let assets = assets();
        for fx in [
            bank::<3>("eqp"), bank::<3>("la2"), bank::<3>("la2st"),
            bank::<4>("gray"), bank::<4>("grayst"), bank::<4>("silver"), bank::<4>("silverst"),
            bank::<5>("1176se"), bank::<5>("reva"), bank::<5>("revast"), bank::<5>("ae"), bank::<5>("aest"),
            bank::<5>("reve"), bank::<8>("pchannel"), bank::<4>("pdelay"), bank::<4>("pdelayl"), bank::<4>("preflect"),
            bank::<5>("raw"), bank::<6>("helios"), bank::<7>("pultecpro"), bank::<8>("maag"),
            bank::<16>("subsynth"), bank::<22>("moogxl"),
        ] {
            let effect = fx.effect;
            let mut editor = Editor::new(1, fx);
            editor.artwork = None; // exercise the self-contained grid even with installed art
            assert!(editor.legacy.is_none() && editor.neve.is_none() && editor.strip.is_none());
            assert!(!editor.can_meter);
            for (area, min_height) in [(AREA, 16.), (Rect::new(42., 15., 480., 340.), 16.), (Rect::new(75., 58., 308., 245.), 10.)] {
                let mut ui = Ui::new(&assets);
                editor.draw(&mut ui, area, fx);
                let labels = super::super::tests::labels(&ui);
                assert!(labels.contains(&effect.title()));
                assert_eq!(ui.hits.len(), fx.positions.len() + 4);
                let mut keyboard = Keyboard::default();
                for (i, &v) in fx.positions.iter().enumerate() {
                    let hit = &ui.hits[i + 2];
                    let r = hit.rect;
                    assert!(r.x >= area.x && r.max_x() <= area.max_x());
                    assert!(r.y >= area.y && r.max_y() <= area.max_y());
                    assert!(r.h > min_height && r.w > 64.);
                    assert!(labels.contains(&effect.catalog()["labels"][i].as_str().unwrap()));
                    if let Some(step) = effect.catalog()["steps"][i][v as usize].as_str() {
                        assert!(labels.contains(&step));
                    }
                    keyboard.key(&ui.hits, NamedKey::Tab, false);
                    let (x, y) = r.center();
                    let stride = effect.stride(i);
                    let cell = (v + stride / 2) / stride;
                    let up = cell < effect.maximum(i) / stride;
                    let key = if up { NamedKey::ArrowUp } else { NamedKey::ArrowDown };
                    let next = if up { cell + 1 } else { cell - 1 };
                    let change = (i, next * stride);
                    let keys = keyboard.key(&ui.hits, key, true);
                    assert_eq!(keys.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [change], "{effect:?} {i}");
                    if effect.maximum(i) == 1 {
                        let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                        assert_eq!(editor.edit(&click[0]), Some(change));
                    } else {
                        let wheel = crate::input::wheel_actions(&ui.hits, x, y, if up { 1. } else { -1. }, true, false).unwrap();
                        assert_eq!(wheel.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [change]);
                        editor.positions[i] = change.1;
                        let reset = Interaction::default().pointer_down(&ui.hits, x, y, true);
                        assert_eq!(reset.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [(i, v)]);
                        editor.positions[i] = v;
                    }
                }
            }
        }
    }

    #[test]
    fn catalog_toggle_retains_keyboard_focus_through_pending_and_confirmed_redraws() {
        use NamedKey::*;
        let assets = assets();
        let effect = InputEffect::lookup("maag").unwrap();
        let positions = InputPositions::new(std::array::from_fn::<_, 8, _>(|i| effect.default_position(i)));
        let i = (0..positions.len()).find(|&i| effect.maximum(i) == 1).unwrap();
        let initial = positions[i];
        let next = 1 - initial;
        for pointer in [false, true] {
            let mut fx = InputEditor { effect, positions, ..FX };
            let mut editor = Editor::new(0, fx);
            editor.artwork = None;
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, AREA, fx);
            let mut keyboard = Keyboard::default();
            let mut view = ViewState::default();
            view.input_menu = Some(action("input-menu-8", "input-edit 0 17"));
            keyboard.sync_menu(&mut view, &ui.hits);
            let first = if pointer {
                let (x, y) = ui.hits[i + 2].rect.center();
                keyboard.hover(&ui.hits, x, y);
                keyboard.clear();
                let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                keyboard.follow_editor_click(&ui.hits, &click, x, y);
                click
            } else {
                for _ in 0..=i {
                    keyboard.key(&ui.hits, Tab, false);
                }
                keyboard.key(&ui.hits, Enter, false)
            };
            assert_eq!(editor.edit(&first[0]), Some((i, next)));
            editor.submitted = Some((i, next, Instant::now()));
            fx.pending = true;
            editor.draw(&mut ui, AREA, fx);
            keyboard.sync_menu(&mut view, &ui.hits);
            let reverse = Action::Tap(ui.hits[i + 2].id.clone());
            assert_ne!(first, [reverse.clone()]);
            assert_eq!(keyboard.key(&ui.hits, Enter, false), [reverse.clone()]);
            assert!(editor.edit(&reverse).is_none());
            fx.pending = false;
            fx.positions[i] = next;
            editor.draw(&mut ui, AREA, fx);
            keyboard.sync_menu(&mut view, &ui.hits);
            let mut marks = rack::DrawList::default();
            keyboard.draw(&ui.hits, &mut marks);
            assert_eq!(marks.len(), 2);
            let arrow = if initial == 1 { ArrowUp } else { ArrowDown };
            let steps = keyboard.key(&ui.hits, arrow, false);
            assert_eq!(editor.edit(&steps[0]), Some((i, initial)));
            assert_eq!(keyboard.key(&ui.hits, Space, false), [reverse.clone()]);
            assert_eq!(editor.edit(&reverse), Some((i, initial)));
        }
    }

    #[test]
    fn neve_fallback_uses_only_available_detector_frames() {
        let assets = assets();
        for effect in [InputEffect::Neve88Legacy, InputEffect::Neve88] {
            let fx = InputEditor { neve_meter: true, needle: Some(721), ..extended(effect) };
            let mut editor = Editor::new(0, fx);
            editor.strip = None;
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, AREA, fx);
            let labels = super::super::tests::labels(&ui);
            assert!(labels.contains(&"Comp") && labels.contains(&"Gate"));
            let mut stale = Ui::new(&assets);
            editor.draw(&mut stale, AREA, InputEditor { needle: None, ..fx });
            assert!(super::super::tests::labels(&stale).contains(&"Meters unavailable"));
            assert_eq!(ui.hits.len(), stale.hits.len());
        }
    }

    #[test]
    fn both_extended_strips_offer_every_confirmed_control_and_reset_to_exact_defaults() {
        let assets = assets();
        for effect in [InputEffect::Neve88Legacy, InputEffect::Neve88] {
            let fx = extended(effect);
            let mut editor = Editor::new(0, fx);
            editor.strip = None;
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, Rect::new(0., 0., 960., 508.), fx);
            assert_eq!(ui.hits.len(), fx.positions.len() + 4);
            let titles = super::super::tests::labels(&ui);
            assert!(titles.contains(&"Input 1  ·  Slot 3"));
            for (i, &v) in fx.positions.iter().enumerate() {
                let name = effect.catalog()["labels"][i].as_str().unwrap();
                assert!(titles.contains(&name), "{name}");
                let hit = ui.hits.iter().find(|h| matches!(h.id.control,
                    Control::PluginStep(k, _) | Control::PluginParam(k) if k as usize == i)).unwrap();
                let (x, y) = hit.rect.center();
                assert!(x > 0. && x < 960. && y > 0. && y < 508.);
                if effect.maximum(i) == 1 {
                    let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                    assert_eq!(editor.edit(&click[0]), Some((i, 1 - v)));
                    assert_eq!(editor.edit(&step_button(hit, v == 0)[0]), Some((i, 1 - v)));
                    assert!(editor.edit(&step_button(hit, v == 1)[0]).is_none());
                } else {
                    let sign = if v == 32768 { -1. } else { 1. };
                    let wheel = crate::input::wheel_actions(&ui.hits, x, y, sign, true, false).unwrap();
                    let changes = wheel.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>();
                    let stride = effect.stride(i);
                    let cell = (v + stride / 2) / stride;
                    let next = if sign < 0. { cell - 1 } else { cell + 1 };
                    assert_eq!(changes, [(i, next * stride)], "{name}");
                    editor.positions[i] = next * stride;
                    let reset = Interaction::default().pointer_down(&ui.hits, x, y, true);
                    assert_eq!(reset.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [(i, v)]);
                    editor.positions[i] = v;
                }
            }
            let mut small = Ui::new(&assets);
            editor.draw(&mut small, Rect::new(75., 58., 308., 245.), fx);
            let labels = super::super::tests::labels(&small);
            assert!(labels.contains(&effect.title()) && labels.contains(&"UAD REC · Print FX"));
            assert_eq!(small.hits.len(), fx.positions.len() + 4);
            for hit in &small.hits[2..small.hits.len() - 2] {
                assert!(hit.rect.h >= 9.);
                let (x, y) = hit.rect.center();
                let click = Interaction::default().pointer_down(&small.hits, x, y, false);
                assert_eq!(click[0].id(), &hit.id);
            }
            let mut locked = Ui::new(&assets);
            editor.draw(&mut locked, AREA, InputEditor { bypassed: true, ..fx });
            assert_eq!(locked.hits.len(), 4);
            assert!(super::super::tests::labels(&locked).contains(&"Bypassed · Strip in REC"));
        }
    }

    #[test]
    #[ignore = "requires both locally imported Neve editions"]
    fn installed_extended_neve_maps_only_the_catalog_and_tracks_visible_controls() {
        let frames = |ui: &Ui| ui.list.items.iter().filter_map(|d| {
            if let Draw::Image { frame: Some(f), .. } = d { Some(f.index) } else { None }
        }).collect::<Vec<_>>();
        let assets = assets();
        for effect in [InputEffect::Neve88Legacy, InputEffect::Neve88] {
            let fx = extended(effect);
            let mut editor = Editor::new(0, fx);
            assert!(editor.strip.is_some());
            let mut native = Ui::new(&assets);
            editor.draw(&mut native, AREA, fx);
            assert!(!super::super::tests::labels(&native).contains(&"DYNAMICS"));
            assert!(native.hits.len() >= effect.count() + 4);
            editor.options.supplemental = true;
            for (area, min_text_size, min_row_height) in [
                (AREA, 11., 23.),
                (Rect::new(75., 58., 308., 245.), 6., 9.),
            ] {
                let mut changed = fx;
                changed.positions[12] = 1;
                changed.positions[15] = 32768;
                changed.positions[26] = 1;
                let mut frame_sets = Vec::new();
                for state in [fx, changed] {
                    let mut ui = Ui::new(&assets);
                    editor.draw(&mut ui, area, state);
                    let text = |name| ui.list.items.iter().find_map(|draw| match draw {
                        Draw::Text { text, rect, style, .. } if text == name => Some((*rect, style.size)),
                        _ => None,
                    }).unwrap_or_else(|| panic!("{effect:?} {area:?}: missing {name}"));
                    for title in [effect.title(), "Input 1  ·  Slot 3", "UAD REC · Print FX"] {
                        assert!(text(title).1 >= min_text_size, "{effect:?} {area:?}: {title}");
                    }
                    let columns = ["DYNAMICS", "EQUALIZER", "FILTERS & ROUTING"].map(|title| {
                        let (rect, size) = text(title);
                        assert!(size >= min_text_size, "{effect:?} {area:?}: {title} ({size})");
                        rect.x
                    });
                    assert!(columns.windows(2).all(|pair| pair[0] < pair[1]));
                    let hits = &ui.hits[2..ui.hits.len() - 2];
                    let art_count = hits.len() - effect.count();
                    let mut mapped = vec![false; effect.count()];
                    let mut rows = vec![false; effect.count()];
                    for (i, hit) in hits.iter().enumerate() {
                        assert_eq!(hit.id.strip, editor.target);
                        let k = match hit.id.control {
                            Control::PluginParam(k) | Control::PluginStep(k, _) => k as usize,
                            _ => panic!("unexpected vendor action"),
                        };
                        assert!(k < effect.count(), "{effect:?}: unknown control {k}");
                        let value = state.positions[k];
                        let max = effect.maximum(k);
                        if let Control::PluginStep(_, next) = hit.id.control {
                            assert_eq!(u32::from(next), 1 - value);
                        } else {
                            assert!(matches!(hit.kind, HitKind::Knob { value: v, .. } if v == f64::from(value) / f64::from(max)));
                        }
                        if i < art_count {
                            assert!(hit.rect.max_x() <= columns[0]);
                            mapped[k] = true;
                        } else {
                            assert!(!rows[k], "{effect:?}: duplicate named row {k}");
                            rows[k] = true;
                            let name = effect.catalog()["labels"][k].as_str().unwrap();
                            let (caption, size) = text(name);
                            assert!(size >= min_text_size, "{effect:?} {area:?}: {name} ({size})");
                            assert!(hit.rect.h >= min_row_height);
                            assert!(hit.rect.contains(caption.x, caption.y));
                            let expected = if max == 1 {
                                effect.catalog()["steps"][k][value as usize].as_str().unwrap().to_string()
                            } else {
                                format!("{:.1}%", value as f32 / max as f32 * 100.)
                            };
                            assert!(ui.list.items.iter().any(|draw| matches!(draw,
                                Draw::Text { text, rect, style, align: Align::Right }
                                    if *text == expected && rect.x + 0.01 >= caption.max_x()
                                    && hit.rect.contains(rect.x, rect.y) && style.size >= min_text_size
                            )), "{effect:?} {area:?}: {name} needs a readable {expected} readout");
                            let (x, y) = hit.rect.center();
                            let click = Interaction::default().pointer_down(&ui.hits, x, y, false);
                            assert_eq!(click[0].id(), &hit.id);
                            if max == 1 {
                                assert_eq!(editor.edit(&click[0]), Some((k, 1 - value)));
                            }
                        }
                    }
                    let missing: Vec<_> = (0..effect.count()).filter(|&k| !mapped[k] || !rows[k]).collect();
                    assert!(missing.is_empty(), "{effect:?} {area:?}: {missing:?}");
                    let mut keyboard = Keyboard::default();
                    for _ in 0..=effect.count() + 1 {
                        keyboard.key(&ui.hits, NamedKey::Tab, false);
                    }
                    assert_eq!(keyboard.key(&ui.hits, NamedKey::Enter, false),
                               [Action::Tap(ui.hits.last().unwrap().id.clone())]);
                    frame_sets.push(frames(&ui));
                }
                assert_ne!(frame_sets[0], frame_sets[1]);
                let mut bypassed = Ui::new(&assets);
                editor.draw(&mut bypassed, area, InputEditor { bypassed: true, ..changed });
                let labels = super::super::tests::labels(&bypassed);
                assert!(labels.contains(&"Bypassed · Strip in REC"));
                assert!(!labels.contains(&"UAD REC · Print FX"));
                assert_eq!(bypassed.hits.len(), 4);
            }
        }
    }

    #[test]
    fn both_88rs_editions_use_the_same_eq_controls_and_keep_print_mode_visible() {
        let assets = assets();
        for (effect, mode) in [(InputEffect::Neve88Legacy, "REC"), (InputEffect::Neve88, "MON")] {
            let fx = InputEditor { effect, mode, positions: InputPositions::new([16384, 16384, 16384, 16384, 0]), needle: None, ..FX };
            let mut editor = Editor::new(0, fx);
            editor.neve = None; // exercise the fallback even with local artwork installed
            assert!(editor.legacy.is_none());
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, AREA, fx);
            let titles: Vec<_> = ui
                .list
                .items
                .iter()
                .filter_map(|d| match d {
                    Draw::Text { text, .. } => Some(text.as_str()),
                    _ => None,
                })
                .collect();
            for label in [
                effect.title(),
                "LF",
                "147 Hz",
                "LMF",
                "691 Hz",
                "HMF",
                "2.90 kHz",
                "HF",
                "6.98 kHz",
                "OUT",
                "IN",
                "0%",
                if mode == "REC" { "UAD REC · Print FX" } else { "UAD MON · Record dry" },
            ] {
                assert!(titles.contains(&label));
            }
            assert_eq!(ui.hits.len(), 10);
            for k in 0..4 {
                let (x, y) = ui.hits[k + 2].rect.center();
                let one = crate::input::wheel_actions(&ui.hits, x, y, 1., true, false).unwrap();
                assert_eq!(one.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [(k, 16640)]);
            }
            let mut mouse = Interaction::default();
            let (x, y) = ui.hits[7].rect.center();
            assert_eq!(editor.edit(&mouse.pointer_down(&ui.hits, x, y, false)[0]), Some((4, 1)));
            let previous = ui.hits[7].id.clone();
            editor.draw(&mut Ui::new(&assets), AREA, InputEditor { reason: Some("Read only"), ..fx });
            assert!(editor.edit(&Action::Tap(previous)).is_none());
        }
    }

    #[test]
    fn bypassed_or_read_only_panels_have_no_parameter_actions() {
        let assets = assets();
        for effect in [InputEffect::Legacy1176, InputEffect::Neve88, InputEffect::Neve88Legacy] {
            for fx in [InputEditor { effect, bypassed: true, ..FX },
                       InputEditor { effect, reason: Some("Source changed"), ..FX }] {
                let mut editor = Editor::new(0, fx);
                let mut ui = Ui::new(&assets);
                editor.draw(&mut ui, AREA, fx);
                assert_eq!(ui.hits.len(), 4);
                assert!(dismiss(&ui.hits[0]) && dismiss(ui.hits.last().unwrap()));
                assert!(ui.hits.iter().all(|hit| matches!(hit.id.control, Control::Desktop(_))));
            }
        }
    }

    #[test]
    fn focus_on_close_never_migrates_to_an_encoder_when_edits_resume() {
        let assets = assets();
        let mut editor = Editor::new(0, FX);
        let mut keyboard = Keyboard::default();
        let mut view = ViewState::default();
        view.input_menu = Some(action("input-menu-8", "input-edit 0 17"));
        let mut locked = Ui::new(&assets);
        editor.draw(&mut locked, AREA, InputEditor { reason: Some("Change declined"), ..FX });
        keyboard.sync_menu(&mut view, &locked.hits);
        keyboard.key(&locked.hits, NamedKey::Tab, false);
        let mut ready = Ui::new(&assets);
        editor.draw(&mut ready, AREA, FX);
        keyboard.sync_menu(&mut view, &ready.hits);
        assert!(keyboard.key(&ready.hits, NamedKey::ArrowUp, false).is_empty());
        keyboard.key(&ready.hits, NamedKey::Tab, false);
        assert!(!keyboard.key(&ready.hits, NamedKey::ArrowUp, false).is_empty());
    }

    #[test]
    fn swipe_momentum_never_activates_buttons_even_across_receipts() {
        let assets = assets();
        for effect in [InputEffect::Legacy1176, InputEffect::Neve88, InputEffect::Neve88Legacy] {
            let mut fx = InputEditor { effect, mode: "REC", positions: InputPositions::new([16384, 16384, 16384, 16384, 0]), ..FX };
            let mut editor = Editor::new(1, fx);
            let mut wheel = crate::input::Wheel::default();
            for (pending, selected) in [(false, 0), (true, 0), (false, 1)] {
                fx.pending = pending;
                fx.positions[4] = selected;
                let mut ui = Ui::new(&assets);
                editor.draw(&mut ui, AREA, fx);
                for button in ui.hits.iter().filter(|h| matches!(h.id.control, Control::PluginStep(4, _))) {
                    for lines in [0.0625, 0.0625, -0.0625, -1., 2., 0.0625] {
                        assert!(wheel.scroll(&ui.hits, button.rect.center(), lines, false, false).unwrap().is_empty());
                    }
                }
                assert!(wheel.finish().is_none());
            }
        }
    }

    #[test]
    fn neve_out_retains_focus_while_pending_and_arrows_require_a_fresh_press() {
        use winit::keyboard::{KeyCode, PhysicalKey};
        let assets = assets();
        let mut fx = InputEditor { effect: InputEffect::Neve88, positions: InputPositions::new([16384, 16384, 16384, 16384, 1]), ..FX };
        let mut editor = Editor::new(0, fx);
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, fx);
        let mut keyboard = Keyboard::default();
        let mut view = ViewState::default();
        view.input_menu = Some(action("input-menu-8", "input-edit 0 17"));
        keyboard.sync_menu(&mut view, &ui.hits);
        for _ in 0..5 {
            keyboard.key(&ui.hits, NamedKey::Tab, false);
        }
        let out = keyboard.key(&ui.hits, NamedKey::Enter, false);
        assert_eq!(editor.edit(&out[0]), Some((4, 0)));
        fx.pending = true;
        let mut busy = Ui::new(&assets);
        editor.draw(&mut busy, AREA, fx);
        keyboard.sync_menu(&mut view, &busy.hits);
        assert_eq!(keyboard.key(&busy.hits, NamedKey::Enter, false), out);
        assert_eq!(keyboard.key(&busy.hits, NamedKey::Space, false), out);
        assert!(editor.edit(&out[0]).is_none());
        fx.pending = false;
        fx.positions[4] = 0;
        let mut confirmed = Ui::new(&assets);
        editor.draw(&mut confirmed, AREA, fx);
        keyboard.sync_menu(&mut view, &confirmed.hits);
        let mut arrow = |repeat| {
            keyboard.press(&confirmed.hits, NamedKey::ArrowUp, PhysicalKey::Code(KeyCode::ArrowUp), false, repeat, true)
        };
        assert!(arrow(true).is_empty());
        assert_eq!(editor.edit(&arrow(false)[0]), Some((4, 1)));
        // A change to the artwork toggle's next action must not move,
        // duplicate or skip the named OUT and IN keyboard targets.
        keyboard.key(&confirmed.hits, NamedKey::Tab, false);
        let on = keyboard.key(&confirmed.hits, NamedKey::Enter, false);
        assert_eq!(editor.edit(&on[0]), Some((4, 1)));
        keyboard.key(&confirmed.hits, NamedKey::Tab, true);
        assert_eq!(keyboard.key(&confirmed.hits, NamedKey::Enter, false), out);
        assert!(view.input_menu.is_some());
    }

    #[test]
    fn occupied_title_opens_directly_and_outside_click_returns_to_the_strip() {
        let assets = assets();
        let mut ui = Ui::new(&assets);
        let mut mouse = Interaction::default();
        let mut view = ViewState::default();
        let model = rack::PreviewMixer::default();
        let fx = InputFx {
            alert: None,
            choices: vec![("1176-mon", "1176LN Legacy · MON")],
            active: Some("1176-mon"),
            bypassed: false,
            mode: Some("mon"),
            placement_reason: None,
            adjusting: false,
            reason: None,
            state: InputFxState::Idle,
            unknown: false,
            editor: Some(FX),
            slots: None, saved: None, incomplete: false,
        };
        slot(&mut ui, Rect::new(200., 420., 190., 27.), "desktop-8", "input-menu-7", 1, &fx);
        assert!(ui.list.items.iter().any(|d| matches!(d,Draw::Text{text,..} if text == "1176LN Legacy")));
        let (x, y) = ui.hit_rect(&action("input-menu-7", "input-edit 1 17")).unwrap().center();
        let mut keyboard = Keyboard::default();
        keyboard.sync_menu(&mut view, &ui.hits);
        assert!(!keyboard.hover(&ui.hits, x, y));
        let open = mouse.pointer_down(&ui.hits, x, y, false);
        assert!(view.route(open[0].clone(), &model).is_empty());
        assert_eq!(view.input_menu.as_ref().and_then(identity), Some((1, 17)));
        let mut editor = Editor::new(1, FX);
        editor.draw(&mut ui, AREA, FX);
        keyboard.sync_menu(&mut view, &ui.hits);
        assert!(keyboard.key(&ui.hits, NamedKey::ArrowUp, false).is_empty());
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        assert!(!keyboard.key(&ui.hits, NamedKey::ArrowUp, false).is_empty());
        let close = mouse.pointer_down(&ui.hits, 5., 5., false);
        assert!(view.route(close[0].clone(), &model).is_empty());
        assert!(view.input_menu.is_none());
        let ordinary = Action::Tap(action("desktop-9", "stop"));
        assert!(!belongs(ordinary.id()));
        assert_eq!(view.route(ordinary.clone(), &model), vec![rack::Effect::Model(ordinary)]);
    }

    #[test]
    fn committed_knob_stays_put_across_stale_frame_meter_update_and_delayed_receipt() {
        let now = Instant::now();
        for effect in [InputEffect::Legacy1176, InputEffect::Neve88Legacy, InputEffect::Neve88] {
            let fx = InputEditor { effect, ..FX };
            let mut editor = Editor::new(0, fx);
            let changed = 24576;
            editor.submitted = Some((0, changed, now));
            for pending in [false, true] {
                let stale = InputEditor { pending, sample: Some(44), ..fx };
                assert_eq!(editor.display_positions(stale, now)[0], changed);
                assert_eq!(editor.positions, fx.positions);
                assert!(!editor.enabled);
            }
            let mut receipt = fx;
            receipt.positions[0] = changed;
            assert_eq!(editor.display_positions(receipt, now)[0], changed);
            assert!(editor.submitted.is_none() && editor.enabled);
            editor.submitted = Some((1, 0, now));
            let declined = InputEditor { reason: Some("Change declined"), ..receipt };
            assert_eq!(editor.display_positions(declined, now), receipt.positions);
            assert!(editor.submitted.is_none());
            editor.submitted = Some((0, 0, now));
            assert_eq!(editor.display_positions(fx, now), fx.positions);
            assert!(editor.submitted.is_none());
            editor.submitted = Some((0, 0, now));
            assert_eq!(editor.display_positions(fx, now + Duration::from_secs(3)), fx.positions);
            assert!(editor.submitted.is_none() && editor.enabled);
        }
    }

    #[test]
    fn double_click_and_standalone_reset_commit_each_factory_cell_once() {
        let assets = assets();
        let mut mouse = Interaction::default();
        for (effect, expected) in [(InputEffect::Legacy1176, 21823), (InputEffect::Neve88, 16384)] {
            let fx = InputEditor { effect, positions: InputPositions::new([16384, 16384, 16384, 0, 0]), ..FX };
            let mut editor = Editor::new(0, fx);
            let mut ui = Ui::new(&assets);
            editor.draw(&mut ui, AREA, fx);
            let (x, y) = ui.hits[5].rect.center();
            let reset = mouse.pointer_down(&ui.hits, x, y, true);
            assert!(matches!(reset.as_slice(), [Action::GestureBegin(_), Action::Reset(_, _), Action::GestureEnd(_)]));
            assert_eq!(reset.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [(3, expected)]);
            assert_eq!(editor.edit(&reset[1]), Some((3, expected)));
            assert!(mouse.pointer_up().is_empty());
        }
    }

    #[test]
    fn rec_eq_arrow_repeats_cannot_start_or_switch_turns() {
        use crate::input::Wheel;
        use winit::keyboard::{KeyCode, PhysicalKey};
        let assets = assets();
        let mut fx = InputEditor {
            effect: InputEffect::Neve88,
            mode: "REC",
            positions: InputPositions::new([16384, 16384, 16384, 16384, 1]),
            ..FX
        };
        let mut editor = Editor::new(0, fx);
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, fx);
        let mut keyboard = Keyboard::default();
        let mut wheel = Wheel::default();
        let up = PhysicalKey::Code(KeyCode::ArrowUp);
        let arrow = |keyboard: &Keyboard, hits: &[Hit], wheel: &mut Wheel, physical, repeat| {
            keyboard.editor_arrow(hits, NamedKey::ArrowUp, false, Some((physical, repeat)), wheel).unwrap()
        };
        // A press in empty space cannot acquire a target by hovering later.
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, up, false).is_empty());
        let (x, y) = ui.hits[2].rect.center();
        assert!(keyboard.hover(&ui.hits, x, y));
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, up, true).is_empty());
        for repeat in [false, true, true] {
            assert!(wheel.finish_if_due(Instant::now() + Duration::from_millis(500)).is_none());
            let actions = arrow(&keyboard, &ui.hits, &mut wheel, up, repeat);
            assert!(matches!(actions.last(), Some(Action::Set(..))));
            for a in actions {
                assert!(editor.edit(&a).is_none());
            }
        }
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, PhysicalKey::Code(KeyCode::ArrowRight), true).is_empty());
        let (x, y) = ui.hits[3].rect.center();
        assert!(keyboard.hover(&ui.hits, x, y));
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, up, true).is_empty());
        assert!(wheel.deadline().is_none());
        assert!(crate::input::panel_key(&winit::keyboard::Key::Named(NamedKey::Tab), &wheel).is_none());
        assert!(wheel.release_arrow(PhysicalKey::Code(KeyCode::ArrowRight)).is_none());
        let end = wheel.release_arrow(up).unwrap();
        assert!(wheel.release_arrow(up).is_none());
        let (index, value) = editor.edit(&end).unwrap();
        assert_eq!((index, value), (0, 16384 + 3 * 512));
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, up, true).is_empty());
        fx.positions[index] = value;
        editor.draw(&mut ui, AREA, fx);
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, up, true).is_empty());
        assert!(!wheel.active());
        for a in wheel.scroll(&ui.hits, (x, y), 1., false, false).unwrap() {
            assert!(editor.edit(&a).is_none());
        }
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, up, true).is_empty());
        let fresh = arrow(&keyboard, &ui.hits, &mut wheel, up, false);
        assert!(matches!(fresh.as_slice(), [Action::Set(id, _)] if id == &ui.hits[3].id));
        // A receipt that invalidates a turn cannot revive it on the same control.
        assert!(editor.edit(&fresh[0]).is_none());
        assert!(editor.drag.is_some());
        fx.positions[1] += 256;
        editor.draw(&mut ui, AREA, fx);
        assert!(editor.drag.is_none());
        wheel.finish();
        assert!(arrow(&keyboard, &ui.hits, &mut wheel, up, true).is_empty());
        assert!(wheel.release_arrow(up).is_none());
        let fresh = arrow(&keyboard, &ui.hits, &mut wheel, up, false);
        assert!(matches!(fresh.as_slice(), [Action::GestureBegin(_), Action::Set(_, _)]));
        assert_eq!(wheel.release_arrow(up), Some(Action::GestureEnd(ui.hits[3].id.clone())));
    }

    #[test]
    fn large_wheel_packets_cannot_max_out_an_effect_and_reversal_is_immediate() {
        let assets = assets();
        let mut editor = Editor::new(0, FX);
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, FX);
        let pos = ui.hits[2].rect.center();
        let mut wheel = crate::input::Wheel::default();
        for lines in [f64::MAX, 1., 0.0625, -1.] {
            for a in wheel.scroll(&ui.hits, pos, lines, false, false).unwrap() {
                assert!(editor.edit(&a).is_none());
            }
        }
        // Three net notches at eight steps per notch, 64 units per step.
        assert_eq!(editor.edit(&wheel.finish().unwrap()), Some((0, 16384 + 3 * 8 * 64)));
    }

    #[test]
    fn wheel_and_arrows_share_one_idle_commit_and_drop_invalidated_previews() {
        use crate::input::Wheel;
        let assets = assets();
        let mut editor = Editor::new(0, FX);
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, FX);
        let pos = ui.hits[2].rect.center();
        let mut wheel = Wheel::default();
        let mut keyboard = Keyboard::default();
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        for amount in [2., 0.0625, 0.4375] {
            for a in wheel.scroll(&ui.hits, pos, amount, false, false).unwrap() {
                assert!(editor.edit(&a).is_none());
            }
        }
        assert!(wheel.editing_insert());
        for (key, fine) in [(NamedKey::ArrowUp, false), (NamedKey::ArrowDown, true)] {
            for a in keyboard.editor_arrow(&ui.hits, key, fine, None, &mut wheel).unwrap() {
                assert!(editor.edit(&a).is_none());
            }
        }
        let deadline = wheel.deadline().unwrap();
        assert!(wheel.finish_if_due(deadline - Duration::from_millis(1)).is_none());
        assert_eq!(editor.edit(&wheel.finish_if_due(deadline).unwrap()), Some((0, 18112)));
        assert!(wheel.finish().is_none());
        for blocked in [InputEditor { pending: true, ..FX }, InputEditor { reason: Some("Busy"), ..FX }] {
            for a in wheel.scroll(&ui.hits, pos, 1., false, false).unwrap() {
                editor.edit(&a);
            }
            editor.draw(&mut Ui::new(&assets), AREA, blocked);
            editor.draw(&mut Ui::new(&assets), AREA, FX);
            assert!(editor.edit(&wheel.finish().unwrap()).is_none());
        }
        let mut overlay = Overlay { editor: Some(editor), ..Default::default() };
        let mut model = rack::PreviewMixer::default();
        let anchor = action("input-menu-7", "input-edit 0 17");
        for a in wheel.scroll(&ui.hits, pos, 1., false, false).unwrap() {
            assert!(overlay.route(&mut model, Some(&anchor), &a));
        }
        assert!(overlay.turning());
        overlay.cancel();
        assert!(!overlay.turning());
        let end = wheel.finish().unwrap();
        assert!(overlay.route(&mut model, None, &end));
        overlay.editor = Some(Editor::new(0, InputEditor { generation: 18, ..FX }));
        assert!(overlay.route(&mut model, Some(&action("input-menu-8", "input-edit 0 18")), &end));
        assert!(!overlay.turning());
    }

    #[test]
    fn drag_commits_once_even_as_the_needle_changes_and_busy_cancels_the_preview() {
        let assets = assets();
        let mut editor = Editor::new(1, FX);
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, FX);
        let mut mouse = Interaction::default();
        let (x, y) = ui.hits[2].rect.center();
        for a in mouse.pointer_down(&ui.hits, x, y, false).into_iter().chain(mouse.pointer_move(x, y - 22., false)) {
            assert!(editor.edit(&a).is_none());
        }
        let mut updated = Ui::new(&assets);
        editor.draw(&mut updated, AREA, InputEditor { needle: Some(42000), ..FX });
        let preview = editor.drag.unwrap();
        assert_eq!(preview.0, 0);
        assert!(preview.1 > 16384);
        assert_eq!(preview.1 % 64, 0);
        let release = &mouse.pointer_up()[0];
        assert_eq!(editor.edit(release), Some(preview));
        assert_eq!(editor.edit(release), None);
        assert_eq!(editor.positions, FX.positions);
        for a in mouse.pointer_down(&ui.hits, x, y, false).into_iter().chain(mouse.pointer_move(x, y + 15., false)) {
            assert!(editor.edit(&a).is_none());
        }
        editor.draw(&mut Ui::new(&assets), AREA, InputEditor { pending: true, ..FX });
        assert_eq!(editor.edit(&mouse.pointer_up()[0]), None);
        assert!(editor.drag.is_none());
    }

    #[test]
    fn editor_focus_wheel_ratio_and_dismissal_use_shared_hits() {
        let assets = assets();
        let mut editor = Editor::new(1, FX);
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, FX);
        assert!(dismiss(&ui.hits[0]));
        assert!(dismiss(ui.hits.last().unwrap()));
        assert!(ui.list.items.iter().any(|d| matches!(d,Draw::Text{text,..} if text == "UAD MON · Record dry")));
        let mut keyboard = Keyboard::default();
        keyboard.key(&ui.hits, NamedKey::Tab, false);
        let up = keyboard.key(&ui.hits, NamedKey::ArrowUp, false);
        let (x, y) = ui.hits[2].rect.center();
        assert_eq!(crate::input::wheel_actions(&ui.hits, x, y, 1., false, false).unwrap(), up);
        assert_eq!(up.iter().filter_map(|a| editor.edit(a)).collect::<Vec<_>>(), [(0, 16896)]);
        for _ in 0..8 {
            keyboard.key(&ui.hits, NamedKey::Tab, false);
        }
        let all = keyboard.key(&ui.hits, NamedKey::Enter, false);
        assert_eq!(editor.edit(&all[0]), Some((4, 4)));
        assert_eq!(editor.edit(&keyboard.key(&ui.hits, NamedKey::ArrowUp, false)[0]), Some((4, 1)));
        assert_eq!(FX.effect.quantize(3, 21824. / 32768.), 21823);
        let mut view = ViewState::default();
        view.input_menu = Some(action("desktop-14", "input-edit 1 17"));
        assert!(keyboard.escape(&mut view));
        assert!(view.input_menu.is_none());
        assert!(keyboard.key(&[], NamedKey::ArrowUp, false).is_empty());
    }

    #[test]
    fn only_a_visible_ready_compressor_polls_and_only_five_times_per_second() {
        let now = Instant::now();
        let mut overlay = Overlay::default();
        assert_eq!(overlay.meter_due(now), None);
        overlay.editor = Some(Editor::new(1, FX));
        assert_eq!(overlay.meter_due(now), Some((1, 17)));
        overlay.last_poll = Some(now);
        assert_eq!(overlay.meter_due(now + Duration::from_millis(199)), None);
        let later = now + Duration::from_millis(200);
        assert_eq!(overlay.meter_due(later), Some((1, 17)));
        let assets = assets();
        let read_only = InputEditor { reason: Some("Turn input monitoring off first"), ..FX };
        let editor = overlay.editor.as_mut().unwrap();
        editor.draw(&mut Ui::new(&assets), AREA, read_only);
        assert!(!editor.enabled);
        assert_eq!(overlay.meter_due(later), Some((1, 17)));
        overlay.editor.as_mut().unwrap().draw(&mut Ui::new(&assets), AREA, InputEditor { pending: true, ..FX });
        assert_eq!(overlay.meter_due(later), None);
        for effect in [InputEffect::Neve88, InputEffect::Neve88Legacy] {
            overlay.editor = Some(Editor::new(1, InputEditor { effect, ..FX }));
            assert_eq!(overlay.meter_due(later), None);
        }
        overlay.editor = None;
        assert_eq!(overlay.meter_due(later), None);
    }

    #[test]
    fn status_preserves_controls_on_capacity_and_disconnects_read_only() {
        let assets = assets();
        let mut editor = Editor::new(1, FX);
        let mut ui = Ui::new(&assets);
        let refused = InputEditor { alert: Some(("DSP capacity exceeded", "Prior FX · Direct FX · Record dry")), ..FX };
        editor.draw(&mut ui, AREA, refused);
        let labels = super::super::tests::labels(&ui);
        assert!(labels.contains(&"DSP capacity exceeded") && labels.contains(&"Options ▾"));
        assert!(editor.enabled);
        let mut lost = Ui::new(&assets);
        let stale = editor.disconnected();
        editor.draw(&mut lost, AREA, stale);
        let labels = super::super::tests::labels(&lost);
        assert!(labels.contains(&"DSP disconnected") && labels.contains(&"Signal unknown"));
        assert!(labels.contains(&"Last confirmed settings"));
        assert!(!labels.iter().any(|label| label.contains("Bypassed") || label.contains("Record dry")));
        assert!(!editor.enabled && !editor.can_meter && editor.positions == FX.positions);
        assert!(lost.hits.iter().all(|h| matches!(h.id.control, Control::Desktop(_))));
    }

    #[test]
    fn bypass_keeps_capacity_and_signal_visible_with_options_closed() {
        let assets = assets();
        let mut editor = Editor::new(1, FX);
        for (slot, mode) in [(Some(0), "REC"), (Some(0), "MON"), (None, "REC"), (None, "MON")] {
            for signal in ["Prior FX · Direct FX · REC prints FX", "Prior FX · Direct FX · Record FX"] {
                let mut ui = Ui::new(&assets);
                let refused = InputEditor {
                    bypassed: true, slot, mode, reason: Some("Bypassed"),
                    alert: Some(("DSP capacity exceeded", signal)), ..FX
                };
                editor.draw(&mut ui, AREA, refused);
                let labels = super::super::tests::labels(&ui);
                for label in ["Options ▾", "Bypassed", "DSP capacity exceeded", signal] {
                    assert!(labels.contains(&label), "{label}");
                }
                assert!(!labels.iter().any(|label| label.contains("Record dry")));
            }
        }
        let mut dry = Ui::new(&assets);
        editor.draw(&mut dry, AREA, InputEditor {
            bypassed: true, reason: Some("Bypassed"), mode: "REC",
            alert: Some(("DSP capacity exceeded", "Direct dry · Record dry")), ..FX
        });
        assert!(super::super::tests::labels(&dry).contains(&"Bypassed · Record dry"));
        let mut lost = Ui::new(&assets);
        let stale = editor.disconnected();
        editor.draw(&mut lost, AREA, stale);
        let labels = super::super::tests::labels(&lost);
        assert!(labels.contains(&"Last confirmed · Bypassed"));
        assert!(labels.contains(&"DSP disconnected") && labels.contains(&"Signal unknown"));
        assert!(!labels.iter().any(|label| label.contains("Record") || label.contains("Print FX")));
    }

    #[test]
    fn disconnect_without_history_or_alert_never_claims_confirmed_bypass() {
        let assets = assets();
        let fx = InputEditor { bypassed: true, reason: Some("DSP disconnected"), ..FX };
        let mut editor = Editor::new(1, fx);
        let mut ui = Ui::new(&assets);
        editor.draw(&mut ui, AREA, fx);
        let labels = super::super::tests::labels(&ui);
        assert!(labels.contains(&"DSP disconnected") && labels.contains(&"Signal unknown"));
        assert!(labels.contains(&"Insert state unknown"));
        assert!(!labels.iter().any(|label| label.contains("confirmed") || label.contains("Bypassed")));
    }

    #[test]
    fn meter_preserves_packed_frames_and_expires_without_a_fresh_sample() {
        let now = Instant::now();
        let mut editor = Editor::new(1, FX);
        assert_eq!(editor.meter(FX, now), Some(49152));
        let later = now + Duration::from_secs(1);
        assert!(editor.meter(FX, later).is_none());
        assert_eq!(editor.meter(InputEditor { sample: Some(32), ..FX }, later), Some(49152));
        assert!(editor.meter(InputEditor { needle: None, ..FX }, later).is_none());
    }
}
